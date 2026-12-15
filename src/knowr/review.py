"""Reviewing proposals: what a person sees, and accepting, rejecting, or sending one back to be digested again.

Accepting replays the proposal's commits onto main, adds the decision to the last one, and fast-forwards
the space's working tree. Rejecting adds the decision as an empty commit and moves the branch aside.
"""

import json
from dataclasses import dataclass
from datetime import datetime

from knowr import proposals
from knowr.git import GitError, Repo
from knowr.instance import Space, is_page_path
from knowr.pages import parse_page
from knowr.worksheets import envelope_path

REASON_LIMIT = 300


class ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Merged:
    commit: str
    pages: list[str]


def summary(repo: Repo) -> list[dict]:
    """Open proposals, by when their input arrived, each with its inputs and, once digested, its summary and policy."""
    found = []
    for item in proposals.open_proposals(repo):
        digested = _page_commit(repo, item.head)
        found.append({
            "proposal": item.id,
            "status": item.status,
            "head": item.head,
            "updated": datetime.fromtimestamp(item.updated).astimezone().isoformat(),
            "inputs": proposals.added_inputs(repo, item.head),
            "summary": repo.run("log", "-1", "--format=%s", item.head).strip() if digested else None,
            "policy": _trailer(repo, item.head, "Knowr-Policy") if digested else None,
            "arrived": int(repo.run("log", "-1", "--format=%at", f"{item.head}^" if digested else item.head).strip()),
        })  # fmt: skip
    found.sort(key=lambda entry: (entry["arrived"], entry["proposal"]))
    return found


def detail(repo: Repo, proposal_id: str) -> dict:
    """What a reviewer needs: the inputs as stored (redactions shown), the page commit's message, and the
    diff of the pages."""
    head = _head(repo, proposal_id)
    base = repo.run("merge-base", proposals.MAIN, head).strip()
    inputs = []
    for path in proposals.added_inputs(repo, head):
        envelope = json.loads(repo.show(head, envelope_path(path)))
        inputs.append({
            "path": path,
            "channel": envelope["channel"],
            "client": envelope["client"],
            "trust": envelope["trust"],
            "note": envelope["note"],
            "origin": envelope["origin"],
            "redacted": "redacted_from" in envelope,
            "text": repo.show(head, path).decode("utf-8", "replace"),
        })  # fmt: skip
    digested = _page_commit(repo, head)
    diff, message, changes, notes, reasons = "", None, [], [], []
    if digested:
        diff = repo.run("diff", "--no-color", "--no-renames", f"{digested}^", digested, "--", ".", ":(exclude)raw/")
        message = repo.run("log", "-1", "--format=%B", digested).strip()
        paragraphs = message.split("\n\n")
        notes = [line for paragraph in paragraphs[1:-1] for line in paragraph.splitlines()]
        policy = _trailer(repo, digested, "Knowr-Policy")
        reasons = [reason for reason in policy.partition("(")[2].removesuffix(")").split("; ") if reason]
        retracted = {}
        for line in repo.run("log", "-1", "--format=%(trailers:key=Knowr-Retract,valueonly)", digested).splitlines():
            claim_id, _, reason = line.partition(": ")
            retracted[claim_id.strip()] = reason.strip()
        changes = page_changes(repo, f"{digested}^", digested, retracted)
    for entry in inputs:
        entry["previous"] = (entry["origin"] or {}).get("previous")
    return {
        "proposal": proposal_id,
        "status": "held" if digested and _trailer(repo, head, "Knowr-Policy").startswith("held") else "pending",
        "head": head,
        "base": base,
        "behind": int(repo.run("rev-list", "--count", f"{base}..{proposals.MAIN}").strip()),
        "inputs": inputs,
        "message": message,
        "summary": message.split("\n\n")[0] if message else None,
        "reasons": reasons,
        "notes": notes,
        "changes": changes,
        "diff": diff,
    }


def page_changes(repo: Repo, before: str, after: str, retracted: dict[str, str]) -> list[dict]:
    """Each file a commit changes, in path order; for a page, its claims that were added, replaced, edited, given
    new sources, or removed, in page order, with what a replaced claim said and why it was replaced or removed."""
    files = []
    for line in repo.run("diff", "--name-status", "--no-renames", before, after, "--", ".", ":(exclude)raw/").splitlines():
        status, path = line.split("\t", 1)
        old = _page_at(repo, before, path) if status != "A" and is_page_path(path) else None
        new = _page_at(repo, after, path) if status != "D" and is_page_path(path) else None
        files.append((path, {"A": "new", "D": "removed"}.get(status, "changed"), old, new))
    earlier = {claim.id: claim for _, _, old, _ in files if old for claim in old.claims}
    replaced = set()
    for _, _, _, new in files:
        for claim in new.claims if new else []:
            if claim.footnote and claim.id not in earlier:
                replaced.update(claim.footnote.supersedes)
    found = []
    for path, status, old, new in files:
        page = {"page": path, "status": status, "kind": None, "title": None, "keywords": [], "claims": [], "notes": []}
        if old is None and new is None:
            page["notes"].append("not a page")
            found.append(page)
            continue
        shown = new or old
        page.update(kind=shown.kind, title=shown.title, keywords=list(shown.keywords))
        before_claims = {claim.id: claim for claim in old.claims} if old else {}
        for claim in new.claims if new else []:
            previous = before_claims.get(claim.id)
            footnote = claim.footnote
            if previous is None:
                was = [earlier[claim_id].text for claim_id in (footnote.supersedes if footnote else ()) if claim_id in earlier]
                change = "replaced" if was else "added"
                page["claims"].append(_claim(change, claim, footnote.sources if footnote else (), was, footnote.reason if was and footnote else None))
            elif previous.text != claim.text:
                page["claims"].append(_claim("edited", claim, (), [previous.text], None))
            elif previous.footnote != footnote:
                sources = [source for source in (footnote.sources if footnote else ()) if not previous.footnote or source not in previous.footnote.sources]
                page["claims"].append(_claim("sourced", claim, sources, [], None))
        after_ids = {claim.id for claim in new.claims} if new else set()
        for claim in old.claims if old else []:
            if claim.id not in after_ids and claim.id not in replaced:
                page["claims"].append(_claim("removed", claim, (), [], retracted.get(claim.id)))
        if old and new:
            if old.title != new.title:
                page["notes"].append(f"title: {old.title} -> {new.title}")
            if old.keywords != new.keywords:
                page["notes"].append("keywords: " + ", ".join(new.keywords))
            sections = [" > ".join(section.path) for section in new.sections if section.path and not old.section(section.path)]
            if sections:
                page["notes"].append("new sections: " + ", ".join(sections))
        found.append(page)
    return found


def _page_at(repo: Repo, commit: str, path: str):
    return parse_page(repo.show(commit, path).decode("utf-8", "replace"), path)


def _claim(change: str, claim, sources, was: list[str], reason: str | None) -> dict:
    footnote = claim.footnote
    return {
        "change": change,
        "section": " > ".join(claim.section),
        "text": claim.text,
        "sources": [{"path": source.path, "from": source.start, "to": source.end} for source in sources],
        "was": was,
        "reason": reason,
        "valid_from": footnote.valid_from if footnote else None,
        "valid_until": footnote.valid_until if footnote else None,
    }


def accept(space: Space, proposal_id: str, name: str, head: str | None = None) -> Merged:
    """Merges a proposal into main: its commits are replayed onto main, the last one gets the decision, and
    the working tree is fast-forwarded. Nothing changes if any step fails."""
    repo = space.repo
    with repo.write_lock():
        current = _head(repo, proposal_id, head)
        return merge(space, proposal_id, current, f"Knowr-Decision: accepted by {_one_line(name)}")


def merge(space: Space, proposal_id: str, head: str, decision: str) -> Merged:
    """Merges the proposal whose branch is at head, adding the decision trailer; the caller holds the write lock."""
    new, pages = _replay(space.repo, head, decision)
    _fast_forward(space, new)
    space.repo.run("update-ref", "-d", proposals.PENDING_PREFIX + proposal_id, head)
    return Merged(new, pages)


def reject(space: Space, proposal_id: str, name: str, reason: str, head: str | None = None) -> str:
    """Moves a proposal to knowr/rejected/<id>, with an empty commit that records who rejected it and why."""
    reason = _one_line(reason)
    if not reason:
        raise ReviewError(400, "give a reason for rejecting")
    if len(reason) > REASON_LIMIT:
        raise ReviewError(400, f"the reason is {len(reason)} characters; the most is {REASON_LIMIT}")
    repo = space.repo
    with repo.write_lock():
        current = _head(repo, proposal_id, head)
        message = f"knowr: reject\n\nKnowr-Decision: rejected by {_one_line(name)}: {reason}\n"
        tree = repo.run("rev-parse", f"{current}^{{tree}}").strip()
        commit = repo.run("commit-tree", tree, "-p", current, input=message).strip()
        repo.update_ref(proposals.REJECTED_PREFIX + proposal_id, commit, "")
        repo.run("update-ref", "-d", proposals.PENDING_PREFIX + proposal_id, current)
    return commit


def redo(space: Space, proposal_id: str, head: str | None = None) -> str:
    """Drops a held proposal's page commit, so it's pending again and gets a new worksheet."""
    repo = space.repo
    with repo.write_lock():
        current = _head(repo, proposal_id, head)
        digested = _page_commit(repo, current)
        if digested is None:
            raise ReviewError(409, f"proposal {proposal_id} hasn't been digested yet")
        previous = repo.run("rev-parse", f"{digested}^").strip()
        repo.update_ref(proposals.PENDING_PREFIX + proposal_id, previous, current)
    return previous


def _head(repo: Repo, proposal_id: str, expected: str | None = None) -> str:
    if not proposals.PROPOSAL_ID.fullmatch(proposal_id):
        raise ReviewError(400, f"{proposal_id!r} isn't a proposal ID such as p7c2m9q4h")
    head = repo.resolve(proposals.PENDING_PREFIX + proposal_id)
    if head is None:
        raise ReviewError(404, f"there's no open proposal {proposal_id}")
    if expected is not None and head != expected:
        raise ReviewError(409, f"proposal {proposal_id} changed since you looked at it; look again")
    return head


def _page_commit(repo: Repo, head: str) -> str | None:
    """The proposal's page commit, which is its head once it has been digested."""
    return head if _trailer(repo, head, "Knowr-Ops") else None


def _trailer(repo: Repo, commit: str, key: str) -> str:
    return repo.run("log", "-1", f"--format=%(trailers:key={key},valueonly,separator=%x2C)", commit).strip()


def _replay(repo: Repo, head: str, decision: str) -> tuple[str, list[str]]:
    """Replays the proposal's commits onto main, as a rebase would; returns the new tip and the pages it changes."""
    main = repo.resolve(proposals.MAIN)
    assert main is not None
    commits = repo.run("rev-list", "--reverse", "--first-parent", f"{main}..{head}").split()
    if not commits:
        raise ReviewError(409, "the proposal has nothing to merge")
    tip = main
    for position, commit in enumerate(commits):
        parent = repo.run("rev-parse", f"{commit}^").strip()
        message, author_date = repo.run("log", "-1", "--format=%B%x00%aI", commit).rsplit("\0", 1)
        last = position == len(commits) - 1
        if parent == tip:
            tree = repo.run("rev-parse", f"{commit}^{{tree}}").strip()
        else:
            tree = _merge_tree(repo, parent, tip, commit)
        if last:
            message = message.rstrip("\n") + "\n" + decision + "\n"
        dates = {"GIT_AUTHOR_DATE": author_date.strip()}
        tip = repo.run("commit-tree", tree, "-p", tip, input=message, env=dates).strip()
    changed = [path for path in repo.run("diff", "--name-only", "--no-renames", main, tip).splitlines() if is_page_path(path)]
    _check_claims(repo, tip, changed)
    return tip, changed


def _merge_tree(repo: Repo, base: str, ours: str, theirs: str) -> str:
    try:
        out = repo.run("merge-tree", "--write-tree", "--name-only", "--no-messages", f"--merge-base={base}", ours, theirs)
    except GitError:
        raise ReviewError(409, "the proposal conflicts with changes on main; send it back to be digested again, or reject it") from None
    return out.splitlines()[0].strip()


def _check_claims(repo: Repo, tip: str, changed: list[str]) -> None:
    """After a replay onto a newer main, every claim ID on the changed pages must still be unique in the space."""
    if not changed:
        return
    seen: dict[str, str] = {}
    paths = [path for path in repo.run("ls-tree", "-r", "--name-only", tip).splitlines() if is_page_path(path)]
    blobs = repo.read_blobs(f"{tip}:{path}" for path in paths)
    for path in paths:
        text = blobs[f"{tip}:{path}"].decode("utf-8", "replace")
        for claim in parse_page(text, path).claims:
            if claim.id in seen and (path in changed or seen[claim.id] in changed):
                raise ReviewError(409, f"claim {claim.id} would be on both {seen[claim.id]} and {path}; send the proposal back to be digested again")
            seen.setdefault(claim.id, path)


def _fast_forward(space: Space, tip: str) -> None:
    """Moves main and the working tree to tip, refusing to overwrite local changes."""
    repo = space.repo
    branch = repo.run("symbolic-ref", "--quiet", "HEAD").strip()
    if branch != proposals.MAIN:
        raise ReviewError(409, f"the space's working tree is on {branch.removeprefix('refs/heads/')}, not main; switch it back first")
    try:
        repo.run("merge", "--ff-only", "--quiet", tip)
    except GitError as error:
        detail = str(error).split("failed: ", 1)[-1]
        raise ReviewError(409, f"the space's working tree has local changes in the way; commit or move them first ({detail})") from None


def _one_line(text: str) -> str:
    return " ".join(text.split())
