"""Changes that wait: deciding each again when the approval rules change, and applying those that have waited long enough."""

from collections.abc import Mapping
from datetime import datetime

from knowr import approvals, changes, close, review
from knowr.approvals import Decision
from knowr.git import Repo
from knowr.instance import Space
from knowr.pages import claim_kind
from knowr.changes import AUTO_DECISION
from knowr.distill import TRUNCATED, knowr_wrote, log

CARRIED = (
    ("replaces ", "stronger_claim"),
    ("removes ", "removal"),
    (approvals.LATE, "late_fact"),
    (approvals.SHARE, "share"),
    ("merges ", "merge"),
)
LEFT_OUT = ("left out ", "cleared ", "missed ")


def recheck(space: Space, dry_run: bool = False) -> list[dict]:
    """Decides each waiting change again under the space's approval rules and config as they are now, from what its page
    commit records: the operations' names, the lines skipped, the pages it changes and their kinds, and the
    reasons that depended on claims as they stood. One that now passes applies; one still waiting gets its new
    reasons. With dry_run, nothing changes."""
    repo = space.repo
    results = []
    with repo.write_lock():
        for item in review.summary(repo):
            if item["status"] != "waiting":
                continue
            shown = review.detail(repo, item["change"])
            decision = _redecide(space.approvals, space.config, shown)
            result = {"change": item["change"], "summary": shown["summary"], "was": item["approvals"], "now": decision.trailer(), "status": "waiting"}
            if decision.apply:
                result["status"] = "applied"
            if dry_run or decision.trailer() == item["approvals"]:
                result["changed"] = decision.trailer() != item["approvals"]
                results.append(result)
                continue
            head = _restamp(repo, item["change"], shown["head"], decision)
            if decision.apply:
                try:
                    review.apply(space, item["change"], head, AUTO_DECISION)
                except review.ReviewError as error:
                    failed = Decision(False, (f"applying it automatically failed: {error.message}",))
                    _restamp(repo, item["change"], head, failed)
                    result.update(status="waiting", now=failed.trailer())
            result["changed"] = True
            log.info("recheck: change %s %s (was %s)", item["change"], result["now"], item["approvals"])
            results.append(result)
    return results


def held(space: Space, item: Mapping) -> bool:
    """Whether a waiting change, as review.summary lists it, waits for a person however long that is."""
    return approvals.held(space.approvals, approvals.reasons_in(item["approvals"]))


def expire(space: Space, now: datetime | None = None) -> list[dict]:
    """Applies each waiting change that has waited longer than apply_after, whatever it waited for, with its reasons kept as
    notes, but one that waits for a person however long that is. One whose apply failed, or fails now, goes back to be
    distilled again."""
    setting = space.approvals.get("apply_after", "1d")
    wait = approvals.wait_seconds(setting)
    now = now or datetime.now().astimezone()
    repo = space.repo
    results = []
    with repo.write_lock():
        for item in review.summary(repo):
            if item["status"] != "waiting" or held(space, item) or (now - datetime.fromisoformat(item["updated"])).total_seconds() < wait:
                continue
            shown = review.detail(repo, item["change"])
            result = {"change": item["change"], "summary": shown["summary"], "was": item["approvals"]}
            if not any(reason.startswith("applying it automatically failed") for reason in shown["reasons"]):
                decision = Decision(True, (f"waited past apply_after ({setting})", *shown["reasons"]))
                head = _restamp(repo, item["change"], shown["head"], decision)
                try:
                    review.apply(space, item["change"], head, AUTO_DECISION)
                    results.append({**result, "status": "applied", "now": decision.trailer()})
                    log.info("expire: change %s applied after waiting past apply_after (was %s)", item["change"], item["approvals"])
                    continue
                except review.ReviewError:
                    shown = review.detail(repo, item["change"])
            review.requeue(repo, item["change"], shown["head"])
            results.append({**result, "status": "queued", "now": "queued (waited past apply_after and couldn't apply, so it's distilled again)"})
            log.info("expire: change %s waited past apply_after and couldn't apply; it's queued again", item["change"])
    return results


def _redecide(approvals_doc: Mapping, config: Mapping, shown: dict) -> Decision:
    """The decision for a distilled change under the given approval rules and config, from what its page commit records."""
    stored = shown["message"] or ""
    counts = next((line.removeprefix("Knowr-Ops: ") for line in stored.splitlines() if line.startswith("Knowr-Ops: ")), "")
    operations = list(changes.op_counts(counts))
    left = [("left_out", reason) for reason in shown["reasons"] if reason.startswith(LEFT_OUT)]
    left += [("truncated", reason) for reason in shown["reasons"] if reason.startswith(TRUNCATED)]
    conflict = approvals.CONFLICT if approvals.waits(approvals_doc)["conflict"] else approvals.CONFLICT_NOTE
    found = left + ([("conflict", conflict)] if "flag_conflict" in operations else [])
    found += [(kind, reason) for reason in shown["reasons"] for prefix, kind in CARRIED if reason.startswith(prefix)]
    origins = {entry["path"]: entry["origin"] for entry in shown["sources"]}
    lint = {entry["path"] for entry in shown["sources"] if entry["channel"] == "lint"}
    skipped = []
    for note in shown["notes"]:
        if note.startswith("Skipped ") and " as " in note:
            where, _, rest = note.removeprefix("Skipped ").partition(" as ")
            path = where.split("#", 1)[0]
            entry = {"reason": rest.split(":", 1)[0], "own": approvals.own(approvals_doc, origins.get(path))}
            if not knowr_wrote(entry, path in lint):
                skipped.append(entry)
    found += approvals.skips(skipped)
    pages = {change["page"]: change["kind"] for change in shown["pages"] if change["kind"]}
    sections = {
        (change["page"], claim_kind(change["kind"], [claim["section"].partition(" > ")[0]]))
        for change in shown["pages"] if change["kind"]
        for claim in change["claims"] if claim["change"] not in ("sourced", "kept")
    } - set(pages.items())  # fmt: skip
    sourced = {change["page"] for change in shown["pages"] if change["claims"] and all(claim["change"] in ("sourced", "kept") for claim in change["claims"])}
    found += approvals.project_rules([entry["origin"] for entry in shown["sources"]], pages, sections, sourced)
    if any(entry["channel"] in close.CHANNELS for entry in shown["sources"]):
        found += [("project_rules", reason) for reason in shown["reasons"] if reason.startswith((approvals.PROJECT_RULES, approvals.OTHER_RULES))]
    from_vacuum = any(entry["channel"] == "vacuum" for entry in shown["sources"])
    return approvals.conclude(approvals_doc, found, operations, pages, from_vacuum, config["tell"]["vacuum_action"], sections)


def _restamp(repo: Repo, change_id: str, head: str, decision: Decision) -> str:
    """Replaces the page commit's Knowr-Approvals trailer with the decision, keeping its tree, parent, and date."""
    message, date = repo.run("log", "-1", "--format=%B%x00%aI", head).rsplit("\0", 1)
    lines = [f"Knowr-Approvals: {decision.trailer()}" if line.startswith("Knowr-Approvals: ") else line for line in message.rstrip("\n").splitlines()]
    tree = repo.run("rev-parse", f"{head}^{{tree}}").strip()
    parent = repo.run("rev-parse", f"{head}^").strip()
    commit = repo.run("commit-tree", tree, "-p", parent, input="\n".join(lines) + "\n", env={"GIT_AUTHOR_DATE": date.strip()}).strip()
    repo.update_ref(changes.QUEUED_PREFIX + change_id, commit, head)
    return commit
