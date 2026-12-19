"""Rewrites a digest's operations so that what would wait for a person settles on its own, before they're applied:
a conflict becomes a dispute, member priority settles one at once, a late fact becomes history, and a third source
settles a dispute. A case whose hold is on is left alone, so its proposal waits as before."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from knowr import members, policy
from knowr.operations import Base
from knowr.policy import ClaimInfo


@dataclass
class Resolved:
    """The operations to apply, and a note for each one rewritten."""

    operations: list[dict]
    notes: list[str] = field(default_factory=list)


def resolve(
    operations: Sequence[dict],
    base: Base,
    claims: Mapping[str, ClaimInfo],
    policy_doc: Mapping,
    table: Mapping[str, int],
    senders: Mapping[str, str | None],
    origins: Mapping[str, str],
) -> Resolved:
    """The operations, rewritten. table gives members' priorities, senders the token that sent each worksheet ref's
    input, and origins where each one came from: its file, or else the input."""
    resolver = _Resolver(base, claims, policy_doc, table, senders, origins)
    out = Resolved([])
    for operation in operations:
        made, notes = resolver.one(operation)
        out.operations += made
        out.notes += notes
    return out


class _Resolver:
    def __init__(self, base, claims, policy_doc, table, senders, origins):
        self.base, self.claims, self.policy, self.table, self.origins, self.senders = base, claims, policy_doc, table, origins, senders
        self.hold = policy.holds(policy_doc)
        self.lower = (policy_doc.get("disputes") or {}).get("lower_priority", "dispute")
        self.late = policy_doc.get("late_facts", "history")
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

    def one(self, operation: dict) -> tuple[list[dict], list[str]]:
        op = operation["op"]
        if op == "flag_conflict" and not self.hold["conflict"]:
            return self.conflict(operation)
        if op == "supersede_claim" and operation["claim"] in self.base.claims:
            return self.supersede(operation)
        if op == "add_source" and operation["claim"] in self.disputed:
            return self.backs(operation)
        return [operation], []

    def conflict(self, operation: dict) -> tuple[list[dict], list[str]]:
        named = [claim_id for claim_id in operation["claims"] if claim_id in self.base.claims]
        reason = " ".join((operation.get("note") or "").split())[:300] or "an input says otherwise"
        if operation.get("text") is not None and named:
            target = named[0]
            theirs = max(self.priority(claim_id) for claim_id in named)
            if self.sender > theirs:
                replace = {"op": "supersede_claim", "claim": target, "text": operation["text"], "sources": operation["sources"],
                           "reason": reason, "valid_from": None, "valid_until": None}  # fmt: skip
                return [replace], [f"replaced {target}: a member with higher priority says otherwise"]
            if self.sender < theirs:
                return [], [f"left out a claim disputing {target}, which a member with higher priority backs"]
            return [self.added(operation, target, disputes=named)], [f"a new claim disputes {', '.join(named)}"]
        if operation.get("text") is None and len(named) >= 2:
            top = max(self.priority(claim_id) for claim_id in named)
            winners = [claim_id for claim_id in named if self.priority(claim_id) == top]
            losers = [claim_id for claim_id in named if claim_id not in winners]
            made = [{"op": "retract_claim", "claim": claim_id, "sources": operation["sources"],
                     "reason": f"a member with higher priority backs {', '.join(winners)}"} for claim_id in losers]  # fmt: skip
            notes = [f"retracted {', '.join(losers)}: a member with higher priority backs {', '.join(winners)}"] if losers else []
            if len(winners) >= 2:
                newest = max(winners, key=lambda claim_id: (self.claims[claim_id].recorded if claim_id in self.claims else "", claim_id))
                others = [claim_id for claim_id in winners if claim_id != newest]
                made.append({"op": "dispute_claim", "claim": newest, "disputes": sorted({*self.marks.get(newest, ()), *others})})
                notes.append(f"{newest} disputes {', '.join(others)}")
            return made, notes
        return [operation], []

    def supersede(self, operation: dict) -> tuple[list[dict], list[str]]:
        target = operation["claim"]
        info = self.claims.get(target)
        if info is not None and operation.get("valid_from") and not self.hold["late_fact"]:
            since, _ = policy._since(self.policy, info)
            if operation["valid_from"] < since:
                if self.late == "history":
                    kept = self.added(operation, target, valid_from=operation["valid_from"], valid_until=since)
                    return [kept], [f"kept an older fact about {target} as history, until {since}"]
                return [self.added(operation, target, disputes=[target])], [f"an older fact disputes {target}"]
        if self.priority(target) > self.sender and self.lower != "replace":
            if self.lower == "note":
                return [], [f"left out a change to {target}, which a member with higher priority backs"]
            return [self.added(operation, target, disputes=[target])], [f"a change from a member with lower priority disputes {target}"]
        return [operation], []

    def backs(self, operation: dict) -> tuple[list[dict], list[str]]:
        """A new source for one side of a dispute settles it when it comes from somewhere neither side cites. When
        more than one member is involved, it must also come from a member behind neither side, so a member can't
        settle their own dispute by telling knowr again."""
        winner = operation["claim"]
        rivals = sorted(self.disputed[winner])
        cited: set[str] = set()
        behind: set[str] = set()
        for claim_id in [winner, *rivals]:
            if claim_id in self.claims:
                cited |= self.claims[claim_id].origins
                behind |= {members.member(token or None) for token in self.claims[claim_id].tokens}
        refs = [source["input"] for source in operation["sources"]]
        fresh = {self.origins.get(ref) for ref in refs} - cited - {None}
        senders = {members.member(self.senders.get(ref)) for ref in refs}
        if not fresh or (len(behind | senders) > 1 and not senders - behind):
            return [operation], []
        made = [operation]
        made += [{"op": "retract_claim", "claim": rival, "sources": operation["sources"],
                  "reason": f"lost a dispute with {winner}: a third source backs it"} for rival in rivals]  # fmt: skip
        if winner in self.marks:
            made.append({"op": "dispute_claim", "claim": winner, "disputes": [claim_id for claim_id in self.marks[winner] if claim_id not in rivals]})
        return made, [f"a third source settled a dispute: {winner} stays, {', '.join(rivals)} retracted"]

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
        }
