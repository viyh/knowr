"""Reviewing proposals: what a person sees, and accepting, rejecting, or sending one back to be digested again.

Accepting replays the proposal's commits onto main, adds the decision to the last one, and fast-forwards
the space's working tree. Rejecting adds the decision as an empty commit and moves the branch aside.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

from knowr import edits, members, proposals
from knowr.git import GitError, Repo
from knowr.instance import Space, is_page_path
from knowr.pages import parse_page
from knowr.worksheets import envelope_path

REASON_LIMIT = 300
DELETIONS = "Knowr-Policy: merged (records deleted files only)\nKnowr-Decision: auto"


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
    diff of the pages. A proposal that has merged is shown as it merged, with its decision."""
    if not proposals.PROPOSAL_ID.fullmatch(proposal_id) or repo.resolve(proposals.PENDING_PREFIX + proposal_id):
        head = _head(repo, proposal_id)
        base = repo.run("merge-base", proposals.MAIN, head).strip()
        added = proposals.added_inputs(repo, head)
        merged = None
    else:
        merged = _merged(repo, proposal_id)
        head, base = merged["last"], merged["base"]
        added = [path for path in repo.run("diff", "--name-only", "--diff-filter=A", base, head, "--", "raw/").splitlines() if not path.endswith(".json")]
    inputs = []
    for path in added:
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
    if merged is not None:
        status = "reverted" if merged["reverted"] else "merged"
    else:
        status = "held" if digested and _trailer(repo, head, "Knowr-Policy").startswith("held") else "pending"
    return {
        "proposal": proposal_id,
        "status": status,
        "head": head,
        "base": base,
        "behind": 0 if merged else int(repo.run("rev-list", "--count", f"{base}..{proposals.MAIN}").strip()),
        "decision": merged["decision"] if merged else None,
        "merged_at": merged["when"] if merged else None,
        "reverted": merged["reverted"] if merged else None,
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


def merged_proposals(repo: Repo) -> list[dict]:
    """Every proposal that merged into main, oldest first: where it starts and ends there, when it merged, its
    decision, summary, operation counts, and policy, and the revert that undid it, if one did."""
    keys = ("Knowr-Proposal", "Knowr-Decision", "Knowr-Ops", "Knowr-Policy", "Knowr-Revert")
    fields = "%x1e%H%x1f%cI%x1f%s" + "".join(f"%x1f%(trailers:key={key},valueonly,separator=%x1d)" for key in keys)
    found: list[dict] = []
    by_id: dict[str, dict] = {}
    current, base, previous = None, None, None
    for record in repo.run("log", "--first-parent", "--reverse", f"--format={fields}", proposals.MAIN).split("\x1e")[1:]:
        commit, when, subject, proposal_id, decision, ops, policy, reverted = (part.strip() for part in record.split("\x1f"))
        if reverted:
            if reverted in by_id:
                by_id[reverted]["reverted"] = {"commit": commit, "when": when, "decision": decision}
        else:
            if proposal_id and current is None:
                current, base = proposal_id, previous
            if decision and current is not None:
                entry = {
                    "proposal": current, "base": base, "last": commit, "when": when, "decision": decision,
                    "summary": subject if ops else None, "ops": ops, "policy": policy, "reverted": None,
                }  # fmt: skip
                found.append(entry)
                by_id[current] = entry
                current = None
        previous = commit
    return found


def _merged(repo: Repo, proposal_id: str) -> dict:
    if not proposals.PROPOSAL_ID.fullmatch(proposal_id):
        raise ReviewError(400, f"{proposal_id!r} isn't a proposal ID such as p7c2m9q4h")
    for entry in merged_proposals(repo):
        if entry["proposal"] == proposal_id:
            return entry
    raise ReviewError(404, f"proposal {proposal_id} isn't open and didn't merge")


def recent(repo: Repo, since: datetime) -> list[dict]:
    """Proposals that merged since a time, newest first: when, the files their inputs came from, counts of what
    they changed, their decision, and the notes policy made when it merged them on its own."""
    entries = [entry for entry in merged_proposals(repo) if datetime.fromisoformat(entry["when"]) >= since]
    added = {
        entry["proposal"]: [
            path for path in repo.run("diff", "--name-only", "--diff-filter=A", entry["base"], entry["last"], "--", "raw/").splitlines()
            if not path.endswith(".json")
        ]
        for entry in entries
    }  # fmt: skip
    blobs = repo.read_blobs(f"{entry['last']}:{envelope_path(path)}" for entry in entries for path in added[entry["proposal"]])
    found = []
    for entry in reversed(entries):
        origins = []
        senders = set()
        for path in added[entry["proposal"]]:
            envelope = json.loads(blobs[f"{entry['last']}:{envelope_path(path)}"])
            origin = envelope.get("origin") or {}
            origins.append(origin.get("path") or f"told via {envelope['channel']}")
            senders.add(members.member(envelope.get("token")))
        counts = {}
        for part in entry["ops"].split(", "):
            op, _, count = part.partition("=")
            if count.isdigit():
                counts[op] = int(count)
        reasons = [reason for reason in entry["policy"].partition("(")[2].removesuffix(")").split("; ") if reason]
        found.append({
            "proposal": entry["proposal"],
            "when": entry["when"],
            "summary": entry["summary"],
            "sources": origins,
            "members": sorted(senders),
            "counts": counts,
            "decision": entry["decision"],
            "notes": reasons[:-1] if entry["decision"] == "auto" else [],
            "reverted": entry["reverted"],
        })  # fmt: skip
    return found


def revert(space: Space, proposal_id: str, name: str, reason: str, redo: bool = False) -> dict:
    """Undoes a merged proposal in a new commit on main. Claims it added go, claims it replaced, edited, or removed
    come back, and a page it created goes once it has no claims left; a claim changed since is left as it is and
    named. With redo, its inputs move from main to a new proposal, to be digested again."""
    reason = _one_line(reason)
    if not reason:
        raise ReviewError(400, "give a reason for reverting")
    if len(reason) > REASON_LIMIT:
        raise ReviewError(400, f"the reason is {len(reason)} characters; the most is {REASON_LIMIT}")
    repo = space.repo
    with repo.write_lock():
        merged = _merged(repo, proposal_id)
        if merged["reverted"]:
            raise ReviewError(409, f"proposal {proposal_id} was already reverted")
        main = repo.resolve(proposals.MAIN)
        assert main is not None
        last = merged["last"]
        files: dict[str, bytes | None] = {}
        retracts: dict[str, str] = {}
        kept: list[str] = []
        why = f"reverted {proposal_id}: {reason}"
        if _trailer(repo, last, "Knowr-Ops"):
            changed = [path for path in repo.run("diff", "--name-only", "--no-renames", f"{last}^", last).splitlines() if is_page_path(path)]
            for path in changed:
                text, gone, left = _undo_page(repo, path, f"{last}^", last, main, why)
                retracts.update(gone)
                kept += left
                if text is not False:
                    files[path] = text
        inputs = [path for path in repo.run("diff", "--name-only", "--diff-filter=A", merged["base"], last, "--", "raw/").splitlines()]
        if redo and kept:
            raise ReviewError(409, f"proposal {proposal_id} can't go back to be digested: later proposals changed {len(kept)} of its claims; revert it without redo")
        if redo:
            for path in inputs:
                files[path] = None
        if not files:
            raise ReviewError(409, f"proposal {proposal_id} has nothing left to undo: " + "; ".join(kept))
        body = "\n".join(f"Left as it is: {line}" for line in kept)
        trailers = [f"Knowr-Revert: {proposal_id}"]
        trailers += [f"Knowr-Retract: {claim_id}: {_one_line(text)}" for claim_id, text in retracts.items()]
        trailers.append(f"Knowr-Decision: reverted by {_one_line(name)}: {reason}")
        message = f"knowr: revert {proposal_id}\n\n" + (body + "\n\n" if body else "") + "\n".join(trailers) + "\n"
        when = datetime.now().astimezone().replace(microsecond=0).isoformat()
        commit = repo.make_commit(main, {path: (data.encode("utf-8") if isinstance(data, str) else data) for path, data in files.items()}, message, when)
        _fast_forward(space, commit)
        again = None
        if redo:
            again = proposals.new_id(repo)
            saved = {path: repo.show(last, path) for path in inputs}
            note = f"knowr: add {_plural(len([path for path in inputs if not path.endswith('.json')]), 'input')} again\n\nKnowr-Proposal: {again}\n"
            repo.commit_files(proposals.PENDING_PREFIX.removeprefix("refs/heads/") + again, commit, saved, note, when)
    return {"proposal": proposal_id, "commit": commit, "pages": sorted(path for path in files if is_page_path(path)), "kept": kept, "again": again}


def _undo_page(repo: Repo, path: str, before: str, after: str, main: str, why: str) -> tuple[str | None | bool, dict[str, str], list[str]]:
    """One page's part of a revert: its new text (None to delete it, False to leave it), the claims that go, and
    a line for each claim left as it is."""
    old = _page_at(repo, before, path) if repo.tree(before, [path]) else None
    new = _page_at(repo, after, path) if repo.tree(after, [path]) else None
    if not repo.tree(main, [path]):
        return False, {}, [f"{path} is gone from main"]
    text = repo.show(main, path).decode("utf-8")
    now = parse_page(text, path)
    old_claims = {claim.id: claim for claim in old.claims} if old else {}
    new_claims = {claim.id: claim for claim in new.claims} if new else {}
    now_claims = {claim.id: claim for claim in now.claims}
    gone: dict[str, str] = {}
    kept: list[str] = []
    replaced: set[str] = set()
    for claim_id, claim in new_claims.items():
        old_claim = old_claims.get(claim_id)
        if old_claim is not None and _lines(old, old_claim) == _lines(new, claim):
            continue
        supersedes = [other for other in (claim.footnote.supersedes if claim.footnote else ()) if other in old_claims and other not in new_claims]
        replaced.update(supersedes)
        current = now_claims.get(claim_id)
        if current is None:
            kept.append(f"{claim_id} isn't on {path} any more")
            continue
        if _lines(now, current) != _lines(new, claim):
            kept.append(f"{claim_id} on {path} changed since: {_one_line(current.text)}")
            continue
        if old_claim is not None:
            text = edits.put_back(text, path, claim_id, *_lines(old, old_claim))
        elif supersedes:
            text = edits.put_back(text, path, claim_id, *_lines(old, old_claims[supersedes[0]]))
            gone[claim_id] = why
        else:
            text = edits.retract_claim(text, path, claim_id)
            gone[claim_id] = why
        now = parse_page(text, path)
        now_claims = {claim.id: claim for claim in now.claims}
    for claim_id, claim in old_claims.items():
        if claim_id in new_claims or claim_id in replaced:
            continue
        if claim_id in now_claims:
            kept.append(f"{claim_id} is back on {path} already")
            continue
        sources = claim.footnote.sources if claim.footnote else ()
        text = edits.add_claim(text, path, " > ".join(claim.section), claim_id, claim.text, sources)
        text = edits.put_back(text, path, claim_id, *_lines(old, claim))
    if old is None and not parse_page(text, path).claims:
        return None, gone, kept
    added = {section.path for section in new.sections if section.path} if new else set()
    added -= {section.path for section in old.sections} if old else set()
    return edits.drop_empty_sections(text, path, added), gone, kept


def _lines(page, claim) -> tuple[str, str | None]:
    """A claim's list item and footnote definition, as they appear on its page."""
    number = page.footnote_lines.get(claim.id)
    return page.lines[claim.line - 1], (page.lines[number - 1] if number else None)


def close_superseded(space: Space, newest: frozenset[str] = frozenset()) -> list[str]:
    """Among open inputs from the same origin, only the newest waits to be digested. An older one is dropped from
    its proposal, which is digested again without it; a proposal left with no inputs is closed. Inputs in newest,
    the ones that just arrived, count as newer than any other. Returns a line for each proposal it changed."""
    repo = space.repo
    done = []
    with repo.write_lock():
        found: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        heads = {item.id: item.head for item in proposals.open_proposals(repo)}
        paths = {proposal_id: proposals.added_inputs(repo, head) for proposal_id, head in heads.items()}
        names = [f"{heads[proposal_id]}:{envelope_path(path)}" for proposal_id, added in paths.items() for path in added]
        blobs = repo.read_blobs(names)
        hashes: dict[str, set[str]] = {}
        for proposal_id, added in paths.items():
            for path in added:
                envelope = json.loads(blobs[f"{heads[proposal_id]}:{envelope_path(path)}"])
                hashes[path] = {envelope["sha256"], envelope.get("redacted_from") or envelope["sha256"]}
                origin = envelope.get("origin") or {}
                if origin.get("tool") and origin.get("path"):
                    found.setdefault((origin["tool"], origin["path"]), []).append((envelope["received_at"], path, proposal_id))
        drop: dict[str, dict[str, str]] = {}
        for versions in found.values():
            versions.sort(key=lambda version: (version[1] in newest, datetime.fromisoformat(version[0]), version[1]))
            _, _, keep = versions[-1]
            for _, path, proposal_id in versions[:-1]:
                if proposal_id != keep:
                    drop.setdefault(proposal_id, {})[path] = keep
        for proposal_id, dropped in sorted(drop.items()):
            head = heads[proposal_id]
            newer = ", ".join(sorted(set(dropped.values())))
            if set(paths[proposal_id]) <= set(dropped):
                message = f"knowr: superseded\n\nKnowr-Decision: superseded by {newer}: newer versions of its inputs arrived\n"
                tree = repo.run("rev-parse", f"{head}^{{tree}}").strip()
                commit = repo.run("commit-tree", tree, "-p", head, input=message).strip()
                repo.update_ref(proposals.REJECTED_PREFIX + proposal_id, commit, "")
                repo.run("update-ref", "-d", proposals.PENDING_PREFIX + proposal_id, head)
                done.append(f"closed proposal {proposal_id}: newer versions of its inputs are in {newer}")
                continue
            commit = _without_inputs(repo, head, dropped, {sha for path in dropped for sha in hashes[path]})
            repo.update_ref(proposals.PENDING_PREFIX + proposal_id, commit, head)
            done.append(f"dropped {_plural(len(dropped), 'input')} from proposal {proposal_id}: newer versions are in {newer}")
    return done


def merge_deletions(space: Space) -> list[str]:
    """Merges each pending proposal whose inputs only record deleted files, with no digest, since there's nothing
    in them to digest. Returns a line for each proposal it merged."""
    repo = space.repo
    done = []
    with repo.write_lock():
        for item in proposals.open_proposals(repo):
            if item.status != "pending":
                continue
            added = proposals.added_inputs(repo, item.head)
            names = [f"{item.head}:{envelope_path(path)}" for path in added]
            blobs = repo.read_blobs(names)
            if not added or any((json.loads(blobs[name]).get("origin") or {}).get("deleted") is not True for name in names):
                continue
            try:
                merged = merge(space, item.id, item.head, DELETIONS)
            except ReviewError as error:
                done.append(f"couldn't merge proposal {item.id}, which only records deleted files: {error.message}")
                continue
            done.append(f"merged proposal {item.id}, which only records deleted files: main is now {merged.commit[:12]}")
    return done


def _without_inputs(repo: Repo, head: str, dropped: Mapping[str, str], hashes: set[str]) -> str:
    """The proposal's input commit made again without the dropped inputs (each mapped to the proposal with its newer
    version), keeping its parent, date, and message but the dropped inputs' Knowr-Input trailers, and adding a
    Knowr-Superseded trailer for each. A page commit on top is left behind, so the proposal is digested again."""
    commit = repo.run("rev-parse", f"{head}^").strip() if _page_commit(repo, head) else head
    parent = repo.run("rev-parse", f"{commit}^").strip()
    message, author_date, committer_date = repo.run("log", "-1", "--format=%B%x00%aI%x00%cI", commit).rsplit("\0", 2)
    gone = {f"Knowr-Input: sha256:{sha}" for sha in hashes}
    lines = [line for line in message.rstrip("\n").splitlines() if line not in gone]
    lines += [f"Knowr-Superseded: {path} by {proposal}" for path, proposal in sorted(dropped.items())]
    files: dict[str, bytes | None] = {}
    for path in dropped:
        files[path] = files[envelope_path(path)] = None
    return repo.make_commit(parent, files, "\n".join(lines) + "\n", author_date.strip(), committer_date.strip(), start=commit)


def _plural(count: int, thing: str) -> str:
    return f"{count} {thing}" + ("" if count == 1 else "s")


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
