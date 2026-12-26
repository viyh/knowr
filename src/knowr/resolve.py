"""Rewrites a distill run's operations so that what would wait for a person settles on its own, before they're applied:
what a person wrote outranks what agents noted, a project's rules stay the project's, a conflict becomes a dispute,
weighted support settles one, a late fact becomes history, and an older source doesn't overwrite a claim from a newer
one. A case whose wait is on is left alone, so its change waits as before."""

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import PurePosixPath

from knowr import members, approvals
from knowr.defrag import lost_words
from knowr.intake import slug
from knowr.operations import Base, normalize
from knowr.approvals import ClaimInfo
from knowr.pages import Claim, claim_kind, main_page, page_kind, page_path
from knowr.projects import named_for

RULES = "Rules"
GENERAL = "general.md"
"""The policy page for a general rule that has no page of its own yet."""


@dataclass
class Resolved:
    """The operations to apply, and a note for each one rewritten."""

    operations: list[dict]
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Side:
    """Who backs one side of a dispute: the members who sent its sources, and whether a person wrote one of them."""

    members: frozenset[str] = frozenset()
    yours: bool = False

    def __or__(self, other: "Side") -> "Side":
        return Side(self.members | other.members, self.yours or other.yours)


def side_of(info: ClaimInfo | None) -> Side:
    """The side an existing claim stands for."""
    if info is None:
        return Side()
    return Side(frozenset(members.member(token or None) for token in info.tokens), info.yours)


def weigh(sides: Sequence[Side], table: Mapping[str, int]) -> list[int]:
    """Each side's support: the summed weight of the members behind it, each counted once, where a member's weight is
    their priority plus 1, and never below 0. When one member is behind every side, as in a personal space, a side has
    support only if a person wrote it, however many agents noted the other."""
    if alone(sides):
        return [int(side.yours) for side in sides]
    return [sum(max(table.get(name, 0) + 1, 0) for name in side.members) for side in sides]


def alone(sides: Sequence[Side]) -> bool:
    """Whether one member is behind every side."""
    return len(set().union(*(side.members for side in sides))) <= 1


def lead(approvals_doc: Mapping, sides: Sequence[Side]) -> int:
    """How far ahead one side's support must be to settle a dispute between these."""
    return 1 if alone(sides) else int((approvals_doc.get("disputes") or {}).get("lead", 1))


def resolve(
    operations: Sequence[dict],
    base: Base,
    claims: Mapping[str, ClaimInfo],
    approvals_doc: Mapping,
    table: Mapping[str, int],
    senders: Mapping[str, str | None],
    origins: Mapping[str, str],
    dates: Mapping[str, datetime | None],
    yours: Collection[str] = (),
    projects: Mapping[str, str | None] | None = None,
) -> Resolved:
    """The operations, rewritten. table gives members' priorities, senders the token that sent each worksheet ref's
    source, origins where each one came from: its file, or else the source, and dates when each was last modified, or else
    received. yours has the refs of sources a person wrote, projects the project of each that's a project's own file.
    A claim that the same operations replace or remove isn't disputed."""
    resolver = _Resolver(base, claims, approvals_doc, table, senders, origins, dates, yours, projects or {})
    out = Resolved([])
    operations, out.notes = resolver.keep_apart(operations)
    for operation in operations:
        made, notes = resolver.one(operation)
        out.operations += made
        out.notes += notes
    gone = {operation["claim"] for operation in out.operations if operation["op"] in ("replace_claim", "remove_claim")}
    out.operations = [
        {**operation, "disputes": [claim_id for claim_id in operation["disputes"] if claim_id not in gone]} if operation.get("disputes") else operation
        for operation in out.operations
    ]
    return out


class _Resolver:
    def __init__(self, base, claims, approvals_doc, table, senders, origins, dates, yours, projects):
        self.dates, self.yours, self.projects = dates, yours, projects
        self.base, self.claims, self.approvals, self.table, self.origins, self.senders = base, claims, approvals_doc, table, origins, senders
        self.wait = approvals.waits(approvals_doc)
        self.lower = (approvals_doc.get("disputes") or {}).get("lower_priority", "dispute")
        self.late = approvals_doc.get("late_facts", "history")
        self.sender = min((table.get(members.member(token), 0) for token in senders.values()), default=0)
        self.disputed: dict[str, set[str]] = {}
        self.marks: dict[str, tuple[str, ...]] = {}
        for page in base.pages.values():
            for claim in page.claims:
                if claim.footnote and claim.footnote.disputes:
                    self.marks[claim.id] = claim.footnote.disputes
                    for other in claim.footnote.disputes:
                        if other in base.claims:
                            self.disputed.setdefault(claim.id, set()).add(other)
                            self.disputed.setdefault(other, set()).add(claim.id)

    def priority(self, claim_id: str) -> int:
        info = self.claims.get(claim_id)
        return members.priority(self.table, [token or None for token in info.tokens]) if info and info.tokens else 0

    def side(self, claim_id: str) -> Side:
        return side_of(self.claims.get(claim_id))

    def new(self, operation: dict) -> Side:
        """The side the operation's own sources stand for."""
        refs = [source["source"] for source in operation["sources"]]
        return Side(frozenset(members.member(self.senders.get(ref)) for ref in refs), any(ref in self.yours for ref in refs))

    def outranked(self, operation: dict) -> bool:
        """Whether a person wrote the claim an operation changes and not the operation, in a space with one member."""
        mine, theirs = self.new(operation), self.side(operation["claim"])
        return alone((mine, theirs)) and theirs.yours and not mine.yours

    # Keeping a project's rules and the general ones apart

    def keep_apart(self, operations: Sequence[dict]) -> tuple[list[dict], list[str]]:
        """The operations, with each rule from a project's own file on that project's page, instead of among the general
        rules or in place of one, and each general rule beside a project's own, instead of in its place. New pages come
        first, so a rule can go on any of them."""
        operations = sorted(operations, key=lambda operation: operation["op"] != "create_page")
        out: list[dict] = []
        notes: list[str] = []
        created = {operation["page"] for operation in operations if operation["op"] == "create_page"}
        said = {normalize(operation["text"]) for operation in operations if operation["op"] in ("add_claim", "replace_claim") and not self.owner(operation.get("claim"))}
        moved: Counter[str] = Counter()
        for operation in operations:
            project, target = self.project(operation), operation.get("claim") or next(iter(operation.get("claims") or ()), None)
            text = operation.get("text")
            if project and operation["op"] == "add_claim" and self.reaches_others(operation, project, operations):
                page = project_page(project, self.base, created, out)
                moved[operation["page"]] += 1
                out.append({**operation, "page": page, "section": RULES})
                notes.append(f"put a rule from {project} on its own page, {page}")
            elif project and operation["op"] in ("replace_claim", "flag_conflict") and target and text and self.belongs(target, project) is False:
                page = project_page(project, self.base, created, out)
                out.append(_adding(operation, page))
                notes.append(f"kept {target}, which isn't {project}'s own rule, and put the project's on {page}")
            elif project and operation["op"] == "remove_claim" and self.belongs(target, project) is False:
                notes.append(f"left out removing {target}, which isn't {project}'s own rule")
            elif project and operation["op"] == "add_source" and self.owner(target) and self.belongs(target, project) is False:
                page = project_page(project, self.base, created, out)
                notes.append(f"kept {target}, {self.owner(target)}'s own rule, and put {project}'s on {page}")
                out.append(_adding({**operation, "text": said_for(self.text(target), self.owner(target), project)}, page))
            elif not project and operation["op"] == "add_source" and self.instructs(operation) and self.owner(target):
                notes.append(f"kept {target}, {self.owner(target)}'s own rule, and added it to the general ones")
                out.append(_adding({**operation, "text": said_for(self.text(target), self.owner(target))}, self.general_rules(operation, created, out)))
            elif not project and operation["op"] in ("replace_claim", "flag_conflict", "remove_claim") and self.instructs(operation) and self.owner(target):
                notes.append(f"kept {target}, {self.owner(target)}'s own rule, beside the general one")
                if text and normalize(text) not in said:
                    said.add(normalize(text))
                    out.append(_adding(operation, self.general_rules(operation, created, out)))
            else:
                out.append(operation)
        used = {operation["page"] for operation in out if operation["op"] == "add_claim"}
        return [operation for operation in out if operation["op"] != "create_page" or not moved[operation["page"]] or operation["page"] in used], notes

    def project(self, operation: dict) -> str | None:
        """The project whose own files are all of an operation's sources, if there's one."""
        refs = {source["source"] for source in operation.get("sources") or ()}
        found = {self.projects.get(ref) for ref in refs}
        return found.pop() if len(found) == 1 else None

    def instructs(self, operation: dict) -> bool:
        """Whether an operation's sources are all files a person wrote for every project."""
        refs = {source["source"] for source in operation["sources"]}
        return all(ref in self.yours and ref not in self.projects and ref in self.origins and not self.origins[ref].startswith("raw/") for ref in refs)

    def rule(self, claim_id: str | None) -> Claim | None:
        page = self.base.claims.get(claim_id or "")
        claim = next((claim for claim in self.base.pages[page].claims if claim.id == claim_id), None) if page else None
        return claim if claim and page and claim_kind(page_kind(page), claim.section) == "policy" else None

    def belongs(self, claim_id: str, project: str) -> bool | None:
        """Whether a rule is this project's own; None for a claim that's no rule. One on a policy page is everyone's."""
        if self.rule(claim_id) is None:
            return None
        if page_kind(self.base.claims[claim_id]) == "policy":
            return False
        info = self.claims.get(claim_id)
        return bool(info and project in info.projects and not info.general) or named_for(self.base.claims[claim_id], project)

    def owner(self, claim_id: str | None) -> str | None:
        """The project whose own rule a claim is, if it's one."""
        info = self.claims.get(claim_id or "")
        if self.rule(claim_id) is None or info is None or info.general or page_kind(self.base.claims[claim_id or ""]) == "policy":
            return None
        return next((project for project in sorted(info.projects) if project), None)

    def reaches_others(self, operation: dict, project: str, operations: Sequence[dict]) -> bool:
        """Whether a claim would be a rule outside its project: on a policy page, or in the rules of a page that isn't
        the project's."""
        page = operation["page"]
        kind = next((other["kind"] for other in operations if other["op"] == "create_page" and other["page"] == page), page_kind(page))
        if kind == "policy":
            return True
        section = [part.strip() for part in str(operation.get("section") or "").split(">")]
        return claim_kind(kind, section) == "policy" and not named_for(page, project) and not named_for(main_page(page, self.base.pages), project)

    def general_rules(self, operation: dict, created: set[str], out: list[dict]) -> str:
        """The policy page with the most claims from the same files, or else one for general rules."""
        files = {self.origins[source["source"]] for source in operation["sources"]}
        pages = Counter(page for claim_id, page in self.base.claims.items() if page_kind(page) == "policy" and claim_id in self.claims and files & self.claims[claim_id].origins)
        return pages.most_common(1)[0][0] if pages else _create(page_path(GENERAL, "policy"), "General rules", "policy", created, out)

    # Settling

    def one(self, operation: dict) -> tuple[list[dict], list[str]]:
        op = operation["op"]
        if op == "flag_conflict" and not self.wait["conflict"]:
            return self.conflict(operation)
        if op == "replace_claim" and operation["claim"] in self.base.claims:
            return self.replace(operation)
        if op == "remove_claim" and operation["claim"] in self.base.claims:
            if self.outranked(operation):
                return [], [f"left out removing {operation['claim']}, which you wrote"]
            if note := self.older(operation, "removing"):
                return [], [note]
        if op == "add_source" and operation["claim"] in self.disputed:
            return self.backs(operation)
        return [operation], []

    def older(self, operation: dict, change: str) -> str:
        """A note when every source of a change to a claim is older than the claim's newest one, unless a person wrote
        only the change; otherwise nothing."""
        info = self.claims.get(operation["claim"])
        if info is not None and self.new(operation).yours and not info.yours:
            return ""
        dates = [self.dates.get(source["source"]) for source in operation["sources"]]
        if info is None or info.dated is None or not dates or None in dates or max(dates) >= info.dated:
            return ""
        return f"left out {change} {operation['claim']}: this source is from {max(dates).date().isoformat()}, and the claim's is newer, from {info.dated.date().isoformat()}"

    def contest(self, operation: dict, named: list[str], reason: str) -> tuple[list[dict], list[str]]:
        """New text against existing claims: the side with enough more support wins at once, and so does the newer of two
        things a person wrote; otherwise it's a dispute."""
        sides = [self.new(operation), _union([self.side(claim_id) for claim_id in named])]
        (mine, theirs), one = weigh(sides, self.table), alone(sides)
        target = named[0]
        dates = [self.claims[claim_id].dated for claim_id in named if claim_id in self.claims and self.claims[claim_id].yours]
        newer = one and sides[0].yours and sides[1].yours and self.dated(operation) is not None and all(date is None or self.dated(operation) >= date for date in dates)  # type: ignore[operator]
        if newer or mine - theirs >= lead(self.approvals, sides):
            replace = {"op": "replace_claim", "claim": target, "text": operation["text"], "sources": operation["sources"],
                       "reason": reason, "valid_from": operation.get("valid_from"), "valid_until": operation.get("valid_until"), "keeps": operation.get("keeps", ())}  # fmt: skip
            others = [{"op": "remove_claim", "claim": claim_id, "sources": operation["sources"], "reason": reason} for claim_id in named[1:]] if one else []
            why = f"the new claim has more support ({mine} to {theirs})" if not one else "you wrote the new one later" if newer else "you wrote the new one"
            return [replace, *others], [f"replaced {', '.join(named) if one else target}: {why}"]
        if theirs - mine >= lead(self.approvals, sides):
            return [], [f"left out a claim disputing {target}, " + ("which you wrote" if one else f"which has more support ({theirs} to {mine})")]
        support = "" if one else f" ({mine} to {theirs})"
        return [self.added(operation, target, disputes=named, valid_until=operation.get("valid_until"))], [f"a new claim disputes {', '.join(named)}{support}"]

    def dated(self, operation: dict) -> datetime | None:
        """When an operation's newest source was last modified, or else received."""
        return max(filter(None, (self.dates.get(source["source"]) for source in operation["sources"])), default=None)

    def conflict(self, operation: dict) -> tuple[list[dict], list[str]]:
        named = [claim_id for claim_id in operation["claims"] if claim_id in self.base.claims]
        reason = " ".join((operation.get("note") or "").split())[:300] or "a source says otherwise"
        if operation.get("text") is not None and named:
            return self.contest(operation, named, reason)
        if operation.get("text") is None and len(named) >= 2:
            sides = [self.side(claim_id) for claim_id in named]
            support = dict(zip(named, weigh(sides, self.table)))
            best = max(named, key=lambda claim_id: support[claim_id])
            rest = [claim_id for claim_id in named if claim_id != best]
            if support[best] - max(support[claim_id] for claim_id in rest) >= lead(self.approvals, sides):
                made = [{"op": "remove_claim", "claim": claim_id, "sources": operation["sources"],
                         "reason": f"you wrote {best}" if alone(sides) else f"{best} has more support ({support[best]} to {support[claim_id]})"} for claim_id in rest]  # fmt: skip
                return made, [f"removed {', '.join(rest)}: " + (f"you wrote {best}" if alone(sides) else f"{best} has more support")]
            newest = max(named, key=lambda claim_id: (self.claims[claim_id].recorded if claim_id in self.claims else "", claim_id))
            others = [claim_id for claim_id in named if claim_id != newest]
            return [{"op": "dispute_claim", "claim": newest, "disputes": sorted({*self.marks.get(newest, ()), *others})}], [f"{newest} disputes {', '.join(others)}"]
        return [operation], []

    def replace(self, operation: dict) -> tuple[list[dict], list[str]]:
        target = operation["claim"]
        info = self.claims.get(target)
        if info is not None and operation.get("valid_from") and not self.wait["late_fact"]:
            since, _ = approvals.dated_since(self.approvals, info)
            if operation["valid_from"] < since:
                if self.late == "history":
                    kept = self.added(operation, target, valid_from=operation["valid_from"], valid_until=since)
                    return [kept], [f"kept an older fact about {target} as history, until {since}"]
                return self.contest(operation, [target], operation["reason"])
        if self.priority(target) > self.sender and self.lower != "replace":
            if self.lower == "note":
                return [], [f"left out a change to {target}, which a member with higher priority backs"]
            return self.contest(operation, [target], operation["reason"])
        if self.outranked(operation):
            if lost_words(operation["text"], [self.text(target)]):
                return [], [f"left out a change to {target}, which you wrote"]
            footnote = next(claim.footnote for claim in self.base.pages[self.base.claims[target]].claims if claim.id == target)
            return [{**operation, "keeps": footnote.cited if footnote else ()}], []
        if note := self.older(operation, "a change to"):
            return self.contest(operation, [target], operation["reason"]) if self.late == "dispute" else ([], [note])
        return [operation], []

    def backs(self, operation: dict) -> tuple[list[dict], list[str]]:
        """A new source for one side of a dispute adds its members to that side, and whether a person wrote it; the side
        settles the dispute once its support is far enough ahead of every rival's. A member already behind the side adds
        nothing."""
        winner = operation["claim"]
        rivals = sorted(self.disputed[winner])
        sides = [self.side(winner) | self.new(operation), *(self.side(rival) for rival in rivals)]
        support = weigh(sides, self.table)
        if support[0] - max(support[1:]) < lead(self.approvals, sides):
            return [operation], []
        made = [operation]
        made += [{"op": "remove_claim", "claim": rival, "sources": operation["sources"],
                  "reason": f"lost a dispute with {winner}, " + ("which you wrote" if alone(sides) else f"which has more support ({support[0]} to {count})")} for rival, count in zip(rivals, support[1:])]  # fmt: skip
        if winner in self.marks:
            made.append({"op": "dispute_claim", "claim": winner, "disputes": [claim_id for claim_id in self.marks[winner] if claim_id not in rivals]})
        return made, [f"settled a dispute: {winner} stays{'' if alone(sides) else ' with more support'}, {', '.join(rivals)} removed"]

    def text(self, claim_id: str) -> str:
        return next(claim.text for claim in self.base.pages[self.base.claims[claim_id]].claims if claim.id == claim_id)

    def added(self, operation: dict, target: str, *, disputes: Sequence[str] = (), valid_from=None, valid_until=None) -> dict:
        page = self.base.claims[target]
        claim = next(claim for claim in self.base.pages[page].claims if claim.id == target)
        return {
            "op": "add_claim",
            "page": page,
            "section": " > ".join(claim.section),
            "text": operation["text"],
            "sources": operation["sources"],
            "valid_from": valid_from if valid_from is not None else operation.get("valid_from"),
            "valid_until": valid_until,
            "disputes": list(disputes),
            "keeps": operation.get("keeps", ()),
        }


def _adding(operation: dict, page: str) -> dict:
    """The text of a replacement or conflict, as a new rule on a page."""
    return {
        "op": "add_claim", "page": page, "section": RULES, "text": operation["text"], "sources": operation["sources"],
        "valid_from": operation.get("valid_from"), "valid_until": operation.get("valid_until"),
    }  # fmt: skip


def said_for(text: str, owner: str, project: str | None = None) -> str:
    """A project's rule as it reads for another project, or for every project."""
    name = rf"(?:the )?{re.escape(PurePosixPath(owner).name)}(?: project| repository| repo)?"
    if project:
        return re.sub(rf"\b(in|for) {name}(?=[,.;:]|$)", rf"\1 the {PurePosixPath(project).name} project", text, flags=re.I)
    text = re.sub(rf"^(?:in|for) {name}[,:] *", "", text, flags=re.I)
    text = re.sub(rf",? (?:in|for) {name}(?=[,.;:]|$)", "", text, flags=re.I)
    return text[:1].upper() + text[1:]


def project_page(project: str, base: Base, created: set[str], out: list[dict]) -> str:
    """The page named for a project, made if there's none."""
    named = sorted(page for page in {*base.pages, *created} if named_for(page, project) and page_kind(page) != "policy")
    if named:
        return min(named, key=lambda page: (page_kind(page) != "reference", page.count("/"), page))
    name = PurePosixPath(project).name
    return _create(page_path(f"{slug(name)}.md", "reference"), name[:1].upper() + name[1:], "reference", created, out)


def _create(page: str, title: str, kind: str, created: set[str], out: list[dict]) -> str:
    """Adds a new page to the operations, unless it's there, and returns its path."""
    if page not in created:
        created.add(page)
        out.append({"op": "create_page", "page": page, "kind": kind, "title": title, "sections": [RULES], "keywords": None})
    return page


def _union(sides: Sequence[Side]) -> Side:
    found = Side()
    for side in sides:
        found = found | side
    return found
