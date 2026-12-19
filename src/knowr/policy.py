"""Policy: whether a digested proposal merges on its own, and if not, why it waits for a person.

For each page a proposal touches, the last matching rule with an action wins; across pages, the
strictest action wins. The policy's hold section names changes that wait for a person whatever the
rules say; the others merge with a note.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

STRICTNESS = {"auto": 0, "auto-if-additive": 1, "review": 2}
ADDITIVE = ("create_page", "add_claim", "add_source")
RANK = {"imported": 0, "agent": 1, "reviewed": 2, "owner": 2}
HOLDS = {"conflict": False, "stronger_claim": False, "retraction": False, "late_fact": False, "instruction": False, "secret": False, "left_out": False, "truncated": False, "share": False}
OWN_INSTRUCTIONS = ("user-instructions", "user-rules", "auto-memory")
UNDATED_SINCE = "source"
CONFLICT = "flags a conflict for a person to decide"
LATE = "an older fact arriving late:"
CONFLICT_NOTE = "flags a conflict with no claim to weigh against it"
SHARE = "shares text from another space"
INSTRUCTION = "skipped lines that read as instructions to an agent"
OWN_INSTRUCTION = "skipped lines that read as instructions to an agent, in your own files"


@dataclass(frozen=True)
class ClaimInfo:
    """What policy needs to know about an existing claim."""

    strength: str
    valid_from: str | None
    recorded: str
    sourced: str | None = None
    """The date of its newest source, if knowr knows one."""
    files: frozenset[str] = frozenset()
    """The files its sources are versions of, as the vacuum names them."""
    origins: frozenset[str] = frozenset()
    """Where each of its sources came from: the file it's a version of, or else the input."""
    tokens: frozenset[str] = frozenset()
    """The tokens that sent its sources; an empty string for input sent with none."""


@dataclass(frozen=True)
class Decision:
    merge: bool
    reasons: tuple[str, ...]

    def trailer(self) -> str:
        """The Knowr-Policy trailer: merged or held, with the reasons."""
        return ("merged (" if self.merge else "held (") + "; ".join(self.reasons) + ")"


def decide(
    policy: Mapping,
    operations: Sequence[Mapping],
    pages: Mapping[str, str],
    claims: Mapping[str, ClaimInfo],
    trust: str,
    from_vacuum: bool,
    vacuum_action: str,
    skipped: Sequence[Mapping],
    files: Mapping[str, str | None] | None = None,
) -> Decision:
    """The decision for a submission. pages maps each page it changes to the page's kind; a skipped entry marked own
    is from one of the user's own files (see own); files maps each input's ref to the file it's a version of. A claim
    replaced from a newer version of a file it came from isn't counted as stronger: the file's author updated it.
    Each retraction from input weaker than reviewed is counted, so it's held or noted."""
    found: list[tuple[str | None, str]] = []
    if any(operation["op"] == "flag_conflict" for operation in operations):
        found.append(("conflict", CONFLICT if holds(policy)["conflict"] else CONFLICT_NOTE))
    for operation in operations:
        if operation["op"] not in ("supersede_claim", "retract_claim"):
            continue
        claim_id = operation["claim"]
        info = claims.get(claim_id)
        if info is None:
            continue
        if operation["op"] == "retract_claim":
            if RANK.get(trust, 0) < RANK["reviewed"]:
                found.append(("retraction", f"retracts {claim_id} ({info.strength}) with {trust} input"))
            continue
        same_file = any((files or {}).get(source["input"]) in info.files for source in operation.get("sources") or [])
        if RANK.get(info.strength, 0) > RANK.get(trust, 0) and not same_file:
            found.append(("stronger_claim", f"supersedes {claim_id} ({info.strength}) with {trust} input"))
        if operation.get("valid_from"):
            since, held = _since(policy, info)
            if operation["valid_from"] < since:
                found.append(("late_fact", f"{LATE} {claim_id} {held} {since}, the new claim from {operation['valid_from']}"))
    found += skips(skipped)
    return conclude(policy, found, [operation["op"] for operation in operations], pages, from_vacuum, vacuum_action)


def _since(policy: Mapping, info: ClaimInfo) -> tuple[str, str]:
    """The date a claim holds from, and how to say where it came from: its own date, or for a claim with none, the
    date undated_since names, its newest source's or the day it was recorded."""
    if info.valid_from:
        return info.valid_from, "holds from"
    if policy.get("undated_since", UNDATED_SINCE) == "source" and info.sourced:
        return info.sourced, "has no date of its own; its newest source is from"
    return info.recorded, "has no date of its own and was recorded"


def skips(skipped: Sequence[Mapping]) -> list[tuple[str | None, str]]:
    """The holds that lines skipped as instructions or secrets raise. Lines skipped as instructions only from the
    user's own files (entries marked own) make a note, whatever the hold section says."""
    found: list[tuple[str | None, str]] = []
    instructions = [entry for entry in skipped if entry["reason"] == "instruction"]
    if any(not entry.get("own") for entry in instructions):
        found.append(("instruction", INSTRUCTION))
    elif instructions:
        found.append((None, OWN_INSTRUCTION))
    if any(entry["reason"] == "secret" for entry in skipped):
        found.append(("secret", "redacts a secret"))
    return found


def own(policy: Mapping, origin: Mapping | None) -> bool:
    """Whether an input with this origin is one of the user's own files, written as instructions to agents: its
    origin's source is one the policy's own_instructions lists."""
    return bool(origin) and origin.get("source") in policy.get("own_instructions", OWN_INSTRUCTIONS)


def conclude(
    policy: Mapping, found: Sequence[tuple[str | None, str]], operations: Sequence[str], pages: Mapping[str, str], from_vacuum: bool, vacuum_action: str
) -> Decision:
    """The decision, from the holds found (each a hold's name, or None for a note, and the reason), the names of the
    operations, and the pages changed: a hold that's on holds the proposal, one that's off becomes a note, and then
    the rules decide."""
    hold = holds(policy)
    held = [reason for kind, reason in found if kind and hold[kind]]
    noted = [reason for kind, reason in found if not (kind and hold[kind])]
    if from_vacuum and vacuum_action == "review":
        held.append("the config holds vacuum input for review (tell.vacuum_action)")
    if held:
        return Decision(False, (*held, *noted))
    if not pages:
        return Decision(True, (*noted, "changes no pages"))

    defaults = policy.get("defaults") or {}
    strictest, where = "auto", None
    for path, kind in sorted(pages.items()):
        action = defaults.get("action", "review")
        for rule in policy.get("rules") or []:
            if "action" in rule and _matches(rule, path, kind):
                action = rule["action"]
        if STRICTNESS[action] > STRICTNESS[strictest] or where is None:
            strictest, where = action, (path, kind)
    path, kind = where
    if strictest == "review":
        return Decision(False, (*noted, f"policy reviews {path} ({kind})"))
    if strictest == "auto-if-additive" and any(operation not in ADDITIVE for operation in operations):
        return Decision(False, (*noted, f"policy merges only additions to {path} ({kind})"))
    return Decision(True, (*noted, f"{path} ({kind}) is {strictest}"))


def wait_seconds(text: str) -> float:
    """Seconds from a wait such as 30m, 6h, or 1d."""
    return float(text[:-1]) * {"m": 60, "h": 3600, "d": 86400}[text[-1]]


def holds(policy: Mapping) -> dict[str, bool]:
    """Which changes wait for a person whatever the rules say: the policy's hold section over the defaults."""
    return {**HOLDS, **(policy.get("hold") or {})}


def _matches(rule: Mapping, path: str, kind: str) -> bool:
    kinds = rule.get("kind")
    if kinds is not None and kind not in ([kinds] if isinstance(kinds, str) else kinds):
        return False
    globs = rule.get("path")
    if globs is not None and not any(PurePosixPath(path).full_match(glob) for glob in ([globs] if isinstance(globs, str) else globs)):
        return False
    return True


def stale_after(policy: Mapping, path: str, kind: str) -> str:
    """How long a claim on this page can go without a new source: the last matching rule that sets it, or the default."""
    found = (policy.get("defaults") or {}).get("stale_after", "180d")
    for rule in policy.get("rules") or []:
        if "stale_after" in rule and _matches(rule, path, kind):
            found = rule["stale_after"]
    return found
