"""Rewrites a processing run's operations so that what would wait for a person settles on its own, before they're applied:
a conflict becomes a dispute, weighted support settles one, a late fact becomes history, and an older source doesn't
overwrite a claim from a newer one. A case whose wait is on
is left alone, so its change waits as before."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from knowr import members, approvals
from knowr.operations import Base
from knowr.approvals import ClaimInfo


@dataclass
class Resolved:
    """The operations to apply, and a note for each one rewritten."""

    operations: list[dict]
    notes: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Side:
    """Who and what backs one side of a dispute: the members who sent its sources, and where those came from."""

    members: frozenset[str] = frozenset()
    origins: frozenset[str] = frozenset()

    def __or__(self, other: "Side") -> "Side":
        return Side(self.members | other.members, self.origins | other.origins)


def side_of(info: ClaimInfo | None) -> Side:
    """The side an existing claim stands for."""
    if info is None:
        return Side()
    return Side(frozenset(members.member(token or None) for token in info.tokens), frozenset(info.origins))


def weigh(sides: Sequence[Side], table: Mapping[str, int]) -> list[int]:
    """Each side's support: the summed weight of the members behind it, each counted once, where a member's weight is
    their priority plus 1, and never below 0. When one member is behind every side, as in a personal space, a side's
    support is instead how many different places its sources came from."""
    everyone: set[str] = set().union(*(side.members for side in sides))
    if len(everyone) <= 1:
        return [len(side.origins) for side in sides]
    return [sum(max(table.get(name, 0) + 1, 0) for name in side.members) for side in sides]


def lead(approvals_doc: Mapping) -> int:
    """How far ahead one side's support must be to settle a dispute."""
    return int((approvals_doc.get("disputes") or {}).get("lead", 1))


def resolve(
    operations: Sequence[dict],
    base: Base,
    claims: Mapping[str, ClaimInfo],
    approvals_doc: Mapping,
    table: Mapping[str, int],
    senders: Mapping[str, str | None],
    origins: Mapping[str, str],
    dates: Mapping[str, datetime | None],
) -> Resolved:
    """The operations, rewritten. table gives members' priorities, senders the token that sent each worksheet ref's
    source, origins where each one came from: its file, or else the source, and dates when each was last modified, or else
    received. A claim that the same operations replace or remove isn't disputed."""
    resolver = _Resolver(base, claims, approvals_doc, table, senders, origins, dates)
    out = Resolved([])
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
    def __init__(self, base, claims, approvals_doc, table, senders, origins, dates):
        self.dates = dates
        self.base, self.claims, self.approvals, self.table, self.origins, self.senders = base, claims, approvals_doc, table, origins, senders
        self.wait = approvals.waits(approvals_doc)
        self.lower = (approvals_doc.get("disputes") or {}).get("lower_priority", "dispute")
        self.late = approvals_doc.get("late_facts", "history")
        self.lead = lead(approvals_doc)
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
        return Side(frozenset(members.member(self.senders.get(ref)) for ref in refs), frozenset(filter(None, (self.origins.get(ref) for ref in refs))))

    def one(self, operation: dict) -> tuple[list[dict], list[str]]:
        op = operation["op"]
        if op == "flag_conflict" and not self.wait["conflict"]:
            return self.conflict(operation)
        if op == "replace_claim" and operation["claim"] in self.base.claims:
            return self.replace(operation)
        if op == "remove_claim" and (note := self.older(operation, "removing")):
            return [], [note]
        if op == "add_source" and operation["claim"] in self.disputed:
            return self.backs(operation)
        return [operation], []

    def older(self, operation: dict, change: str) -> str:
        """A note when every source of a change to a claim is older than the claim's newest one; otherwise nothing."""
        info = self.claims.get(operation["claim"])
        dates = [self.dates.get(source["source"]) for source in operation["sources"]]
        if info is None or info.dated is None or not dates or None in dates or max(dates) >= info.dated:
            return ""
        return f"left out {change} {operation['claim']}: this source is from {max(dates).date().isoformat()}, and the claim's is newer, from {info.dated.date().isoformat()}"

    def contest(self, operation: dict, named: list[str], reason: str) -> tuple[list[dict], list[str]]:
        """New text against existing claims: the side with enough more support wins at once; otherwise a dispute."""
        mine, theirs = weigh([self.new(operation), _union([self.side(claim_id) for claim_id in named])], self.table)
        target = named[0]
        if mine - theirs >= self.lead:
            replace = {"op": "replace_claim", "claim": target, "text": operation["text"], "sources": operation["sources"],
                       "reason": reason, "valid_from": operation.get("valid_from"), "valid_until": operation.get("valid_until"), "keeps": operation.get("keeps", ())}  # fmt: skip
            return [replace], [f"replaced {target}: the new claim has more support ({mine} to {theirs})"]
        if theirs - mine >= self.lead:
            return [], [f"left out a claim disputing {target}, which has more support ({theirs} to {mine})"]
        return [self.added(operation, target, disputes=named, valid_until=operation.get("valid_until"))], [f"a new claim disputes {', '.join(named)} ({mine} to {theirs})"]

    def conflict(self, operation: dict) -> tuple[list[dict], list[str]]:
        named = [claim_id for claim_id in operation["claims"] if claim_id in self.base.claims]
        reason = " ".join((operation.get("note") or "").split())[:300] or "a source says otherwise"
        if operation.get("text") is not None and named:
            return self.contest(operation, named, reason)
        if operation.get("text") is None and len(named) >= 2:
            support = dict(zip(named, weigh([self.side(claim_id) for claim_id in named], self.table)))
            best = max(named, key=lambda claim_id: support[claim_id])
            rest = [claim_id for claim_id in named if claim_id != best]
            if support[best] - max(support[claim_id] for claim_id in rest) >= self.lead:
                made = [{"op": "remove_claim", "claim": claim_id, "sources": operation["sources"],
                         "reason": f"{best} has more support ({support[best]} to {support[claim_id]})"} for claim_id in rest]  # fmt: skip
                return made, [f"removed {', '.join(rest)}: {best} has more support"]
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
        if note := self.older(operation, "a change to"):
            return self.contest(operation, [target], operation["reason"]) if self.late == "dispute" else ([], [note])
        return [operation], []

    def backs(self, operation: dict) -> tuple[list[dict], list[str]]:
        """A new source for one side of a dispute adds its members and origins to that side; the side settles the
        dispute once its support is far enough ahead of every rival's. A member already behind the side adds nothing."""
        winner = operation["claim"]
        rivals = sorted(self.disputed[winner])
        sides = [self.side(winner) | self.new(operation), *(self.side(rival) for rival in rivals)]
        support = weigh(sides, self.table)
        if support[0] - max(support[1:]) < self.lead:
            return [operation], []
        made = [operation]
        made += [{"op": "remove_claim", "claim": rival, "sources": operation["sources"],
                  "reason": f"lost a dispute with {winner}, which has more support ({support[0]} to {count})"} for rival, count in zip(rivals, support[1:])]  # fmt: skip
        if winner in self.marks:
            made.append({"op": "dispute_claim", "claim": winner, "disputes": [claim_id for claim_id in self.marks[winner] if claim_id not in rivals]})
        return made, [f"settled a dispute: {winner} stays with more support, {', '.join(rivals)} removed"]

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


def _union(sides: Sequence[Side]) -> Side:
    found = Side()
    for side in sides:
        found = found | side
    return found
