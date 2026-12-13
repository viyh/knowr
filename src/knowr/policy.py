"""Policy: whether a digested proposal merges on its own, and if not, why it waits for a person.

For each page a proposal touches, the last matching rule with an action wins; across pages, the
strictest action wins. Some changes are always held, whatever the rules say.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

STRICTNESS = {"auto": 0, "auto-if-additive": 1, "review": 2}
ADDITIVE = ("create_page", "add_claim", "add_source")
RANK = {"imported": 0, "agent": 1, "reviewed": 2, "owner": 2}


@dataclass(frozen=True)
class ClaimInfo:
    """What policy needs to know about an existing claim."""

    strength: str
    valid_from: str | None
    recorded: str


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
) -> Decision:
    """The decision for a submission. pages maps each page it changes to the page's kind."""
    held = []
    if any(operation["op"] == "flag_conflict" for operation in operations):
        held.append("flags a conflict for a person to decide")
    for operation in operations:
        if operation["op"] not in ("supersede_claim", "retract_claim"):
            continue
        claim_id = operation["claim"]
        info = claims.get(claim_id)
        if info is None:
            continue
        verb = "supersedes" if operation["op"] == "supersede_claim" else "retracts"
        if RANK.get(info.strength, 0) > RANK.get(trust, 0):
            held.append(f"{verb} {claim_id} ({info.strength}) with {trust} input")
        if operation["op"] == "supersede_claim" and operation.get("valid_from"):
            since = info.valid_from or info.recorded
            if operation["valid_from"] < since:
                held.append(f"an older fact arriving late: {claim_id} holds from {since}, the new claim from {operation['valid_from']}")
    if any(entry["reason"] == "secret" for entry in skipped):
        held.append("redacts a secret")
    if from_vacuum and vacuum_action == "review":
        held.append("vacuum input waits for review")
    if held:
        return Decision(False, tuple(held))
    if not pages:
        return Decision(True, ("changes no pages",))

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
        return Decision(False, (f"policy reviews {path} ({kind})",))
    if strictest == "auto-if-additive" and any(operation["op"] not in ADDITIVE for operation in operations):
        return Decision(False, (f"policy merges only additions to {path} ({kind})",))
    return Decision(True, (f"{path} ({kind}) is {strictest}",))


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
