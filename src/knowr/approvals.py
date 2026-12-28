"""Approval rules: whether a distilled change applies on its own, and if not, why it waits for a person.

For each page a change touches, the last matching rule with an action wins; across pages, the
strictest action wins. The approval rules' wait section names changes that wait for a person whatever the
rules say; the others apply with a note.
"""

import contextlib
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from knowr.projects import named_for

STRICTNESS = {"auto": 0, "auto-if-additive": 1, "review": 2}
ADDITIVE = ("create_page", "add_claim", "add_source")
RANK = {"imported": 0, "agent": 1, "reviewed": 2, "user": 2}
WAITS = {"conflict": False, "stronger_claim": False, "removal": False, "late_fact": False, "instruction": False, "secret": False, "left_out": False, "truncated": False, "share": False, "merge": True, "project_rules": True}
INSTRUCTION_FILES = ("user-instructions", "user-rules", "auto-memory")
USER_FILES = ("user-instructions", "user-rules", "project-instructions", "project-rules")
"""The labels of files a person writes themself, not an agent."""
UNDATED_SINCE = "source"
CONFLICT = "flags a conflict for a person to decide"
LATE = "an older fact arriving late:"
CONFLICT_NOTE = "flags a conflict with no claim to weigh against it"
SHARE = "shares text from another space"
PROJECTS = "projects"
"""The preset the vacuum names for files it reads in a project's own folder."""
PROJECT_RULES = "changes a policy page from a project's own files:"
OTHER_RULES = "changes rules on a page that isn't the project's own, from its files:"
INSTRUCTION = "skipped lines that read as instructions to an agent"
OWN_INSTRUCTION = "skipped lines that read as instructions to an agent, in your own files"


@dataclass(frozen=True)
class ClaimInfo:
    """What the approval rules need to know about an existing claim."""

    strength: str
    valid_from: str | None
    recorded: str
    sourced: str | None = None
    """The date of its newest source, if knowr knows one."""
    files: frozenset[str] = frozenset()
    """The files its sources are versions of, as the vacuum names them. One on another device has its device's ID and a colon first."""
    origins: frozenset[str] = frozenset()
    """Where each of its sources came from: the file it's a version of, or else the source."""
    projects: frozenset[str] = frozenset()
    """The projects whose own files its sources came from."""
    users: frozenset[str] = frozenset()
    """Who sent its sources."""
    dated: datetime | None = None
    """When its newest source was last modified, or else received, if knowr knows. For one a person wrote, the newest
    of what they wrote."""
    yours: bool = False
    """Whether a person wrote one of its sources, in a file of their own or in the web UI."""
    general: bool = False
    """Whether one of those isn't a project's own file."""
    can_rule: bool = False
    """Whether it can be a standing rule, by the index's can_rule view."""

    @property
    def written(self) -> str:
        """The day of its newest source, or else the day it was recorded."""
        return self.dated.date().isoformat() if self.dated else self.recorded

    @property
    def since(self) -> str:
        """The day it's from: the date it gives itself, or else the day it was written."""
        return self.valid_from or self.written


def reasons_in(trailer: str) -> list[str]:
    """The reasons in a decision's trailer."""
    return [reason for reason in trailer.partition("(")[2].removesuffix(")").split("; ") if reason]


def newest(moments: Iterable[str | None]) -> datetime | None:
    """The latest of some ISO times, passing over any that isn't one."""
    found = []
    for moment in moments:
        with contextlib.suppress(TypeError, ValueError):
            found.append(datetime.fromisoformat(moment).astimezone())  # type: ignore[arg-type]
    return max(found, default=None)


@dataclass(frozen=True)
class Decision:
    apply: bool
    reasons: tuple[str, ...]

    def trailer(self) -> str:
        """The Knowr-Approvals trailer: applied or waiting, with the reasons."""
        return ("applied (" if self.apply else "waiting (") + "; ".join(reason.replace("; ", ", ") for reason in self.reasons) + ")"


def decide(
    approvals: Mapping,
    operations: Sequence[Mapping],
    pages: Mapping[str, str],
    claims: Mapping[str, ClaimInfo],
    trust: str,
    from_vacuum: bool,
    vacuum_action: str,
    skipped: Sequence[Mapping],
    files: Mapping[str, str | None] | None = None,
    origins: Iterable[Mapping | None] = (),
    sections: Collection[tuple[str, str]] = (),
    sourced: Collection[str] = (),
) -> Decision:
    """The decision for a submission. pages maps each page it changes to the page's kind; a skipped entry marked own
    is from one of the user's own files (see own); files maps each source's ref to the file it's a version of. A claim
    replaced from a newer version of a file it came from isn't counted as stronger: the file's author updated it.
    Each removal from a source weaker than reviewed is counted, so it waits or is noted. origins says
    where each source was collected; sections has the pages with changed claims in a section that
    counts as another kind, each with that kind; sourced has the pages that only got sources for what they say."""
    found: list[tuple[str | None, str]] = []
    if any(operation["op"] == "flag_conflict" for operation in operations):
        found.append(("conflict", CONFLICT if waits(approvals)["conflict"] else CONFLICT_NOTE))
    for operation in operations:
        if operation["op"] not in ("replace_claim", "remove_claim"):
            continue
        claim_id = operation["claim"]
        info = claims.get(claim_id)
        if info is None:
            continue
        if operation["op"] == "remove_claim":
            if RANK.get(trust, 0) < RANK["reviewed"]:
                found.append(("removal", f"removes {claim_id} ({info.strength}) with {trust} text"))
            continue
        same_file = any((files or {}).get(source["source"]) in info.files for source in operation.get("sources") or [])
        if RANK.get(info.strength, 0) > RANK.get(trust, 0) and not same_file:
            found.append(("stronger_claim", f"replaces {claim_id} ({info.strength}) with {trust} text"))
        if operation.get("valid_from"):
            since, dated = dated_since(approvals, info)
            if operation["valid_from"] < since:
                found.append(("late_fact", f"{LATE} {claim_id} {dated} {since}, the new claim from {operation['valid_from']}"))
    found += skips(skipped) + project_rules(origins, pages, sections, sourced)
    return conclude(approvals, found, [operation["op"] for operation in operations], pages, from_vacuum, vacuum_action, sections)


def dated_since(approvals: Mapping, info: ClaimInfo) -> tuple[str, str]:
    """The date a claim holds from, and how to say where it came from: its own date, or for a claim with none, the
    date undated_since names, its newest source's or the day it was recorded."""
    if info.valid_from:
        return info.valid_from, "holds from"
    if approvals.get("undated_since", UNDATED_SINCE) == "source" and info.sourced:
        return info.sourced, "has no date of its own; its newest source is from"
    return info.recorded, "has no date of its own and was recorded"


def skips(skipped: Sequence[Mapping]) -> list[tuple[str | None, str]]:
    """What lines skipped as instructions or secrets raise. Lines skipped as instructions only from the
    user's own files (entries marked own) make a note, whatever the wait section says."""
    found: list[tuple[str | None, str]] = []
    instructions = [entry for entry in skipped if entry["reason"] == "instruction"]
    if any(not entry.get("own") for entry in instructions):
        found.append(("instruction", INSTRUCTION))
    elif instructions:
        found.append((None, OWN_INSTRUCTION))
    if any(entry["reason"] == "secret" for entry in skipped):
        found.append(("secret", "redacts a secret"))
    return found


def project_rules(
    origins: Iterable[Mapping | None], pages: Mapping[str, str], sections: Collection[tuple[str, str]] = (), sourced: Collection[str] = ()
) -> list[tuple[str | None, str]]:
    """What a project's own files raise when they change rules that agents outside the project get: a policy page's, or
    the Rules section of a page that isn't named for the project. Pages in sourced only got sources, so what they say is
    the same."""
    folders = [origin.get("project") or "" for origin in origins if origin and origin.get("preset") == PROJECTS]
    if not folders:
        return []
    changed = [path for path, kind in sorted(pages.items()) if kind == "policy" and path not in sourced]
    others = [path for path, kind in sorted(sections) if kind == "policy" and not all(named_for(path, folder) for folder in folders)]
    found: list[tuple[str | None, str]] = [("project_rules", f"{PROJECT_RULES} {', '.join(changed)}")] if changed else []
    return found + ([("project_rules", f"{OTHER_RULES} {', '.join(others)}")] if others else [])


def held(approvals: Mapping, reasons: Iterable[str]) -> bool:
    """Whether a waiting change with these reasons waits for a person however long that is, past apply_after."""
    return waits(approvals)["project_rules"] and any(reason.startswith((PROJECT_RULES, OTHER_RULES)) for reason in reasons)


def own(approvals: Mapping, origin: Mapping | None) -> bool:
    """Whether a source with this origin is one of the user's own files, written as instructions to agents: its
    origin's label is one the approval rules' instruction_files lists."""
    return bool(origin) and origin.get("label") in approvals.get("instruction_files", INSTRUCTION_FILES)


def user_files(approvals: Mapping) -> list[str]:
    """The origin labels of files a person writes themself."""
    return list(approvals.get("user_files", USER_FILES))


def yours(approvals: Mapping, envelope: Mapping) -> bool:
    """Whether a person wrote this source: in one of their own files, or by adding it in the web UI."""
    return envelope.get("trust") == "user" or (envelope.get("origin") or {}).get("label") in user_files(approvals)


def sets_rules(envelope: Mapping) -> bool:
    """Whether what a source says can be a standing rule: a person wrote or added it, or it's from an agent that may set
    rules. A file from the vacuum with no mark can too."""
    return envelope.get("trust") == "user" or envelope.get("sets_rules", envelope.get("channel") == "vacuum")


def conclude(
    approvals: Mapping, found: Sequence[tuple[str | None, str]], operations: Sequence[str], pages: Mapping[str, str], from_vacuum: bool, vacuum_action: str,
    sections: Collection[tuple[str, str]] = (),
) -> Decision:
    """The decision, from the cases found (each a case's name in the wait section, or None for a note, and the reason), the names of the
    operations, and the pages changed, with sections that count as another kind: a case that's on makes the change wait, one that's off becomes a note,
    and then the rules decide."""
    wait = waits(approvals)
    waiting = [reason for kind, reason in found if kind and wait[kind]]
    noted = [reason for kind, reason in found if not (kind and wait[kind])]
    if from_vacuum and vacuum_action == "review":
        waiting.append("the config sends what the vacuum collects to review (tell.vacuum_action)")
    if waiting:
        return Decision(False, (*waiting, *noted))
    if not pages:
        return Decision(True, (*noted, "changes no pages"))

    defaults = approvals.get("defaults") or {}
    strictest, where = "auto", None
    for path, kind in sorted({*pages.items(), *sections}):
        action = defaults.get("action", "review")
        for rule in approvals.get("rules") or []:
            if "action" in rule and _matches(rule, path, kind):
                action = rule["action"]
        if STRICTNESS[action] > STRICTNESS[strictest] or where is None:
            strictest, where = action, (path, kind)
    path, kind = where
    if strictest == "review":
        return Decision(False, (*noted, f"the rules review {path} ({kind})"))
    if strictest == "auto-if-additive" and any(operation not in ADDITIVE for operation in operations):
        return Decision(False, (*noted, f"the rules apply only additions to {path} ({kind})"))
    return Decision(True, (*noted, f"{path} ({kind}) is {strictest}"))


def wait_seconds(text: str) -> float:
    """Seconds from a wait such as 30m, 6h, or 1d."""
    return float(text[:-1]) * {"m": 60, "h": 3600, "d": 86400}[text[-1]]


def waits(approvals: Mapping) -> dict[str, bool]:
    """Which changes wait for a person whatever the rules say: the approval rules' wait section over the defaults."""
    return {**WAITS, **(approvals.get("wait") or {})}


def _matches(rule: Mapping, path: str, kind: str) -> bool:
    kinds = rule.get("kind")
    if kinds is not None and kind not in ([kinds] if isinstance(kinds, str) else kinds):
        return False
    globs = rule.get("path")
    if globs is not None and not any(PurePosixPath(path).full_match(glob) for glob in ([globs] if isinstance(globs, str) else globs)):
        return False
    return True


def stale_after(approvals: Mapping, path: str, kind: str) -> str:
    """How long a claim on this page can go without a new source: the last matching rule that sets it, or the default."""
    found = (approvals.get("defaults") or {}).get("stale_after", "180d")
    for rule in approvals.get("rules") or []:
        if "stale_after" in rule and _matches(rule, path, kind):
            found = rule["stale_after"]
    return found
