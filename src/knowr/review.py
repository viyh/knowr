"""Reviewing changes: what a person sees, and approving, rejecting, or sending one back to be distilled again.

Approving replays the change's commits onto main, adds the decision to the last one, and fast-forwards
the space's working tree. Rejecting adds the decision as an empty commit and moves the branch aside.
"""

import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from textwrap import shorten

from knowr import changes, close, edits
from knowr.approvals import reasons_in
from knowr.git import GitError, Repo
from knowr.instance import Space, is_page_path
from knowr.pages import parse_page
from knowr.users import Senders, sender
from knowr.words import one_line, plural

REASON_LIMIT = 300
DELETIONS = "Knowr-Approvals: applied (records deleted files only)\nKnowr-Decision: auto"
UNCOLLECTED = "the vacuum's list no longer has its file"

MARKER = re.compile(r"^(?:#{1,6}|[-*+>]|\d+[.)])\s+")
STARTS_LIMIT = 160


class ReviewError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Applied:
    commit: str
    pages: list[str]


def summary(repo: Repo) -> list[dict]:
    """Open changes, by when their source arrived, each with its sources, where they came from, how the first one starts,
    and, once distilled, its summary and the approval rules."""
    items = changes.open_changes(repo)
    added = {item.id: changes.added_sources(repo, item.head) for item in items}
    blobs = repo.read_blobs(f"{item.head}:{name}" for item in items for path in added[item.id] for name in (path, changes.envelope_path(path)))
    found = []
    for item in items:
        paths = added[item.id]
        text = blobs[f"{item.head}:{paths[0]}"].decode(errors="replace") if paths else ""
        origins = [_origin(json.loads(blobs[f"{item.head}:{changes.envelope_path(path)}"])) for path in paths]
        distilled = _page_commit(repo, item.head)
        found.append({
            "change": item.id,
            "status": item.status,
            "head": item.head,
            "updated": datetime.fromtimestamp(item.updated).astimezone().isoformat(),
            "sources": paths,
            "origins": origins,
            "starts": starts(text, origins in [[f"told via {channel}"] for channel in close.CHANNELS]),
            "summary": repo.run("log", "-1", "--format=%s", item.head).strip() if distilled else None,
            "approvals": _trailer(repo, item.head, "Knowr-Approvals") if distilled else None,
            "arrived": int(repo.run("log", "-1", "--format=%at", f"{item.head}^" if distilled else item.head).strip()),
        })  # fmt: skip
    found.sort(key=lambda entry: (entry["arrived"], entry["change"]))
    return found


def starts(text: str, ours: bool = False) -> str:
    """How a source starts, in one line, or what a defrag's or a check's looks at."""
    group = close.read(text) if ours else None
    return shorten(MARKER.sub("", group.name() if group else changes.first_line(text.splitlines())), STARTS_LIMIT, placeholder="...")


def name(repo: Repo, change_id: str) -> str | None:
    """What an open change is called: how its first source starts."""
    head = repo.resolve(changes.QUEUED_PREFIX + change_id) if changes.CHANGE_ID.fullmatch(change_id) else None
    for path in changes.added_sources(repo, head)[:1] if head else ():
        return starts(repo.show(head, path).decode("utf-8", "replace"), json.loads(repo.show(head, changes.envelope_path(path)))["channel"] in close.CHANNELS)
    return None


def _origin(envelope: dict) -> str:
    """The file a source came from, or how it was told."""
    return (envelope.get("origin") or {}).get("path") or f"told via {envelope['channel']}"


def detail(repo: Repo, change_id: str) -> dict:
    """What a reviewer needs: the sources as stored (redactions shown), the page commit's message, and the
    diff of the pages. A change that has applied is shown as it applied, with its decision."""
    if not changes.CHANGE_ID.fullmatch(change_id) or repo.resolve(changes.QUEUED_PREFIX + change_id):
        head = _head(repo, change_id)
        base = repo.run("merge-base", changes.MAIN, head).strip()
        added = changes.added_sources(repo, head)
        applied = None
    else:
        applied = _applied(repo, change_id)
        head, base = applied["last"], applied["base"]
        added = [path for path in repo.run("diff", "--name-only", "--diff-filter=A", base, head, "--", "raw/").splitlines() if not path.endswith(".json")]
    sources = []
    for path in added:
        envelope = json.loads(repo.show(head, changes.envelope_path(path)))
        sources.append({
            "path": path,
            "channel": envelope["channel"],
            "client": envelope["client"],
            "trust": envelope["trust"],
            "note": envelope["note"],
            "origin": envelope["origin"],
            "redacted": "redacted_from" in envelope,
            "text": repo.show(head, path).decode("utf-8", "replace"),
        })  # fmt: skip
    distilled = _page_commit(repo, head)
    diff, message, pages, notes, reasons = "", None, [], [], []
    if distilled:
        diff = repo.run("diff", "--no-color", "--no-renames", f"{distilled}^", distilled, "--", ".", ":(exclude)raw/")
        message = repo.run("log", "-1", "--format=%B", distilled).strip()
        paragraphs = message.split("\n\n")
        notes = [line for paragraph in paragraphs[1:-1] for line in paragraph.splitlines()]
        approvals = _trailer(repo, distilled, "Knowr-Approvals")
        reasons = reasons_in(approvals)
        removed = {}
        for line in repo.run("log", "-1", "--format=%(trailers:key=Knowr-Remove,valueonly)", distilled).splitlines():
            claim_id, _, reason = line.partition(": ")
            removed[claim_id.strip()] = reason.strip()
        pages = page_changes(repo, f"{distilled}^", distilled, removed, applied["settled"] if applied else {})
    for entry in sources:
        entry["previous"] = (entry["origin"] or {}).get("previous")
    if applied is not None:
        status = "undone" if applied["undone"] else "applied"
    else:
        status = "waiting" if distilled and _trailer(repo, head, "Knowr-Approvals").startswith("waiting") else "queued"
    return {
        "change": change_id,
        "status": status,
        "head": head,
        "base": base,
        "behind": 0 if applied else int(repo.run("rev-list", "--count", f"{base}..{changes.MAIN}").strip()),
        "decision": applied["decision"] if applied else None,
        "applied_at": applied["when"] if applied else None,
        "undone": applied["undone"] if applied else None,
        "settled": bool(applied and "settle_dispute" in applied["ops"]),
        "sources": sources,
        "message": message,
        "summary": message.split("\n\n")[0] if message else None,
        "reasons": reasons,
        "notes": notes,
        "pages": pages,
        "diff": diff,
    }


def page_changes(repo: Repo, before: str, after: str, removed: dict[str, str], stayed: Mapping[str, str]) -> list[dict]:
    """Each file a commit changes, in path order; for a page, its claims that were added, replaced, edited, given
    new sources, moved, merged, archived, brought back, or removed, in page order, with what a replaced or merged claim said, where a moved one
    was, and why one was replaced or removed. The claims that stayed when a dispute settled, each mapped to its page, are shown too, as kept."""
    files = []
    for line in repo.run("diff", "--name-status", "--no-renames", before, after, "--", ".", ":(exclude)raw/").splitlines():
        status, path = line.split("\t", 1)
        old = _page_at(repo, before, path) if status != "A" and is_page_path(path) else None
        new = _page_at(repo, after, path) if status != "D" and is_page_path(path) else None
        files.append((path, {"A": "new", "D": "removed"}.get(status, "changed"), old, new))
    for path in sorted(set(stayed.values()) - {path for path, *_ in files}):
        page = _page_at(repo, after, path)
        files.append((path, "kept", page, page))
    files.sort(key=lambda file: file[0])
    earlier = {claim.id: (path, claim) for path, _, old, _ in files if old for claim in old.claims}
    later = {claim.id for _, _, _, new in files if new for claim in new.claims}
    replaced = {claim_id for _, _, _, new in files if new for claim in new.claims if claim.footnote for claim_id in claim.footnote.replaces} - later
    found = []
    for path, status, old, new in files:
        page = {"page": path, "status": status, "kind": None, "title": None, "keywords": [], "claims": [], "notes": []}
        if old is None and new is None:
            page["notes"].append("not a page")
            found.append(page)
            continue
        shown = new or old
        page.update(kind=shown.kind, title=shown.title, keywords=list(shown.keywords))
        for claim in new.claims if new else []:
            was_on, previous = earlier.get(claim.id, (path, None))
            footnote = claim.footnote
            merged = [other for other in (footnote.replaces if footnote else ()) if other in earlier and previous is not None and other in replaced]
            if claim.id in stayed:
                page["claims"].append(_claim("kept", claim, (), [], None))
            elif previous is None:
                was = [earlier[claim_id][1].text for claim_id in (footnote.replaces if footnote else ()) if claim_id in earlier]
                change = "replaced" if was else "added"
                page["claims"].append(_claim(change, claim, footnote.cited if footnote else (), was, footnote.reason if was and footnote else None))
            elif merged:
                was = [previous.text, *(earlier[other][1].text for other in merged)]
                page["claims"].append(_claim("merged", claim, footnote.cited if footnote else (), was, None))
            elif was_on != path or previous.section != claim.section:
                at = " > ".join(previous.section) if was_on == path else was_on
                page["claims"].append({**_claim("moved", claim, (), [], None), "from": at})
            elif previous.text != claim.text:
                page["claims"].append(_claim("edited", claim, (), [previous.text], None))
            elif previous.archived != claim.archived:
                page["claims"].append(_claim("archived" if claim.archived else "unarchived", claim, (), [], None))
            elif previous.footnote != footnote:
                sources = [source for source in (footnote.sources if footnote else ()) if not previous.footnote or source not in previous.footnote.sources]
                page["claims"].append(_claim("sourced", claim, sources, [], None))
        for claim in old.claims if old else []:
            if claim.id not in later and claim.id not in replaced:
                page["claims"].append(_claim("removed", claim, (), [], removed.get(claim.id)))
        if old and new:
            if old.title != new.title:
                page["notes"].append(f"title: {old.title} -> {new.title}")
            if old.keywords != new.keywords:
                page["notes"].append("keywords: " + ", ".join(new.keywords))
            sections = [" > ".join(section.path) for section in new.sections if section.path and not old.section(section.path)]
            if sections:
                page["notes"].append("new sections: " + ", ".join(sections))
        if status != "changed" or page["claims"] or page["notes"] or not any(claim.id in later for claim in old.claims):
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
        "sources": [{"path": source.path, "from": source.start, "to": source.end, "kept": bool(footnote and source in footnote.keeps)} for source in sources],
        "was": was,
        "reason": reason,
        "valid_from": footnote.valid_from if footnote else None,
        "valid_until": footnote.valid_until if footnote else None,
    }


def _reason(text: str, doing: str) -> str:
    """A person's reason, on one line."""
    text = one_line(text)
    if not text:
        raise ReviewError(400, f"give a reason for {doing}")
    if len(text) > REASON_LIMIT:
        raise ReviewError(400, f"the reason is {len(text)} characters; the most is {REASON_LIMIT}")
    return text


def approve(space: Space, change_id: str, name: str, head: str | None = None) -> Applied:
    """Applies a change into main: its commits are replayed onto main, the last one gets the decision, and
    the working tree is fast-forwarded. Nothing changes if any step fails."""
    repo = space.repo
    with repo.write_lock():
        current = _head(repo, change_id, head)
        return apply(space, change_id, current, f"Knowr-Decision: approved by {one_line(name)}")


def apply(space: Space, change_id: str, head: str, decision: str) -> Applied:
    """Applies the change whose branch is at head, adding the decision trailer; the caller holds the write lock."""
    new, pages = _replay(space.repo, head, decision)
    fast_forward(space, new)
    space.repo.run("update-ref", "-d", changes.QUEUED_PREFIX + change_id, head)
    return Applied(new, pages)


def reject(space: Space, change_id: str, name: str, reason: str, head: str | None = None) -> str:
    """Moves a change to knowr/rejected/<id>, with an empty commit that records who rejected it and why."""
    reason = _reason(reason, "rejecting")
    repo = space.repo
    with repo.write_lock():
        current = _head(repo, change_id, head)
        message = f"knowr: reject\n\nKnowr-Decision: rejected by {one_line(name)}: {reason}\n"
        tree = repo.run("rev-parse", f"{current}^{{tree}}").strip()
        commit = repo.run("commit-tree", tree, "-p", current, input=message).strip()
        repo.update_ref(changes.REJECTED_PREFIX + change_id, commit, "")
        repo.run("update-ref", "-d", changes.QUEUED_PREFIX + change_id, current)
    return commit


def redo(space: Space, change_id: str, head: str | None = None) -> str:
    """Drops a waiting change's page commit, so it's queued again and gets a new worksheet."""
    repo = space.repo
    with repo.write_lock():
        previous = requeue(repo, change_id, _head(repo, change_id, head))
        if previous is None:
            raise ReviewError(409, f"change {change_id} hasn't been distilled yet")
    return previous


def requeue(repo: Repo, change_id: str, head: str) -> str | None:
    """Drops a change's page commit and returns its source commit, or None if it hasn't been distilled. The caller holds the write lock."""
    distilled = _page_commit(repo, head)
    if distilled is None:
        return None
    previous = repo.run("rev-parse", f"{distilled}^").strip()
    repo.update_ref(changes.QUEUED_PREFIX + change_id, previous, head)
    return previous


def applied_changes(repo: Repo) -> list[dict]:
    """Every change that applied into main, oldest first: where it starts and ends there, when it applied, its
    decision, summary, operation counts, and the approval rules, the claims that stayed if it settled a dispute, each
    with its page, the undo that undid it, if one did, and whether it's a check that changed nothing."""
    keys = ("Knowr-Change", "Knowr-Decision", "Knowr-Ops", "Knowr-Approvals", "Knowr-Settled", "Knowr-Undo", "Knowr-Channel")
    fields = "%x1e%H%x1f%cI%x1f%s" + "".join(f"%x1f%(trailers:key={key},valueonly,separator=%x1d)" for key in keys)
    found: list[dict] = []
    by_id: dict[str, dict] = {}
    current, base, previous = None, None, None
    for record in repo.run("log", "--first-parent", "--reverse", f"--format={fields}", changes.MAIN).split("\x1e")[1:]:
        commit, when, subject, change_id, decision, ops, approvals, settled, undone, channel = (part.strip() for part in record.split("\x1f"))
        if undone:
            if undone in by_id:
                by_id[undone]["undone"] = {"commit": commit, "when": when, "decision": decision}
        else:
            if change_id and current is None:
                current, base = change_id, previous
            if decision and current is not None:
                entry = {
                    "change": current, "base": base, "last": commit, "when": when, "decision": decision,
                    "summary": subject if ops else None, "ops": ops, "approvals": approvals, "undone": None,
                    "settled": dict(line.split(" ", 1) for line in settled.split("\x1d") if line),
                    "quiet": ops == "none" and channel.startswith("check"),
                }  # fmt: skip
                found.append(entry)
                by_id[current] = entry
                current = None
        previous = commit
    return found


def _applied(repo: Repo, change_id: str) -> dict:
    if not changes.CHANGE_ID.fullmatch(change_id):
        raise ReviewError(400, f"{change_id!r} isn't a change ID such as c7c2m9q4h")
    for entry in applied_changes(repo):
        if entry["change"] == change_id:
            return entry
    raise ReviewError(404, f"change {change_id} isn't open and didn't apply")


def added(repo: Repo, entries: Sequence[dict]) -> dict[str, list[str]]:
    """The sources each applied change added, by its ID."""
    if not entries:
        return {}
    found: dict[str, list[str]] = {entry["change"]: [] for entry in entries}
    ends = {entry["last"]: entry["change"] for entry in entries}
    pairs = "".join(f"{entry['last']} {entry['base']}\n" for entry in entries)
    change = ""
    for line in repo.run("diff-tree", "--stdin", "-r", "--name-only", "--diff-filter=A", "--", "raw/", input=pairs).splitlines():
        if line in ends:
            change = ends[line]
        elif not line.endswith(".json"):
            found[change].append(line)
    return found


def recent(repo: Repo, senders: Senders, since: datetime, limit: int | None = None) -> list[dict]:
    """Changes that applied since a time, newest first, and at most limit of them: when, the files their sources came
    from, what a defrag's or a check's looked at, counts of what they changed, their decision, the notes approval rules
    made when it applied them on its own, and what the claims that stayed say, for a settled dispute. Checks that
    changed nothing are left out."""
    entries = [entry for entry in applied_changes(repo) if datetime.fromisoformat(entry["when"]) >= since and not entry["quiet"]]
    entries = entries[-limit:] if limit else entries
    sources = added(repo, entries)
    blobs = repo.read_blobs(f"{entry['last']}:{changes.envelope_path(path)}" for entry in entries for path in sources[entry["change"]])
    looked = {
        entry["change"]: f"{entry['last']}:{path}"
        for entry in entries for path in sources[entry["change"]] if json.loads(blobs[f"{entry['last']}:{changes.envelope_path(path)}"])["channel"] in close.CHANNELS
    }  # fmt: skip
    texts = repo.read_blobs(looked.values())
    pages = repo.read_blobs({f"{entry['last']}:{page}" for entry in entries for page in entry["settled"].values()})
    found = []
    for entry in reversed(entries):
        kept = {claim.id: claim.text for page in set(entry["settled"].values()) for claim in parse_page(pages[f"{entry['last']}:{page}"].decode("utf-8", "replace"), page).claims}
        origins = []
        users = set()
        for path in sources[entry["change"]]:
            envelope = json.loads(blobs[f"{entry['last']}:{changes.envelope_path(path)}"])
            origins.append(_origin(envelope))
            users.add(senders.name(sender(envelope)))
        reasons = reasons_in(entry["approvals"])
        found.append({
            "change": entry["change"],
            "when": entry["when"],
            "name": starts(texts[looked[entry["change"]]].decode("utf-8", "replace"), True) if entry["change"] in looked else None,
            "summary": entry["summary"],
            "sources": origins,
            "users": sorted(users),
            "counts": changes.op_counts(entry["ops"]),
            "decision": entry["decision"],
            "notes": reasons[:-1] if entry["decision"] == "auto" else [],
            "kept": [kept[claim_id] for claim_id in entry["settled"] if claim_id in kept],
            "undone": entry["undone"],
        })  # fmt: skip
    return found


def undo(space: Space, change_id: str, name: str, reason: str, redo: bool = False) -> dict:
    """Undoes an applied change in a new commit on main. Claims it added go, claims it replaced, edited, or removed
    come back, and a page it created goes once it has no claims left; a claim changed since is left as it is and
    named. For a settled dispute, the claims it removed come back, no longer in dispute with those that stayed; if it
    kept or removed all of them, the dispute is open again. With redo, its sources move from main to a new change, to be distilled again."""
    reason = _reason(reason, "undoing")
    repo = space.repo
    with repo.write_lock():
        applied = _applied(repo, change_id)
        if applied["undone"]:
            raise ReviewError(409, f"change {change_id} was already undone")
        main = repo.resolve(changes.MAIN)
        assert main is not None
        last = applied["last"]
        files: dict[str, bytes | None] = {}
        removes: dict[str, str] = {}
        kept: list[str] = []
        why = f"undone {change_id}: {reason}"
        stayed = applied["settled"] if "remove_claim" in applied["ops"] else {}
        if _trailer(repo, last, "Knowr-Ops"):
            changed = [path for path in repo.run("diff", "--name-only", "--no-renames", f"{last}^", last).splitlines() if is_page_path(path)]
            onward = _moved_on(repo, changed, f"{last}^", last, main)
            for path in changed:
                text, gone, left = _undo_page(repo, path, f"{last}^", last, main, why, stayed, onward)
                removes.update(gone)
                kept += left
                if text is not False:
                    files[path] = text
            back = {claim.id for path, text in files.items() if isinstance(text, str) and is_page_path(path) for claim in parse_page(text, path).claims}
            removes = {claim_id: text for claim_id, text in removes.items() if claim_id not in back}
        sources = [path for path in repo.run("diff", "--name-only", "--diff-filter=A", applied["base"], last, "--", "raw/").splitlines()]
        if redo and not sources:
            raise ReviewError(409, f"change {change_id} has no sources to distill again; undo it without redo")
        if redo and kept:
            raise ReviewError(409, f"change {change_id} can't go back to be distilled: later changes changed {len(kept)} of its claims; undo it without redo")
        if redo:
            for path in sources:
                files[path] = None
        if not files:
            raise ReviewError(409, f"change {change_id} has nothing left to undo" + (": " + "; ".join(kept) if kept else ""))
        body = "\n".join(f"Left as it is: {line}" for line in kept)
        trailers = [f"Knowr-Undo: {change_id}"]
        trailers += [f"Knowr-Remove: {claim_id}: {one_line(text)}" for claim_id, text in removes.items()]
        trailers.append(f"Knowr-Decision: undone by {one_line(name)}: {reason}")
        message = f"knowr: undo {change_id}\n\n" + (body + "\n\n" if body else "") + "\n".join(trailers) + "\n"
        when = datetime.now().astimezone().replace(microsecond=0).isoformat()
        commit = repo.make_commit(main, {path: (data.encode("utf-8") if isinstance(data, str) else data) for path, data in files.items()}, message, when)
        _check_claims(repo, commit, [path for path in files if is_page_path(path)], "undo the later change first")
        fast_forward(space, commit)
        again = None
        if redo:
            again = changes.new_id(repo)
            saved = {path: repo.show(last, path) for path in sources}
            note = f"knowr: add {plural(len([path for path in sources if not path.endswith('.json')]), 'source')} again\n\nKnowr-Change: {again}\n"
            changes.start(repo, again, commit, saved, note, when)
    return {"change": change_id, "commit": commit, "pages": sorted(path for path in files if is_page_path(path)), "kept": kept, "again": again}


def _moved_on(repo: Repo, paths: Sequence[str], before: str, after: str, main: str) -> set[str]:
    """The claims that a change moved to another page and that have since left that page, or changed there."""

    def places(commit: str) -> dict[str, tuple]:
        listed = repo.tree(commit, paths)
        pages = {path: _page_at(repo, commit, path) for path in paths if path in listed}
        return {claim.id: (path, *_lines(page, claim)) for path, page in pages.items() for claim in page.claims}

    old, new, now = places(before), places(after), places(main)
    return {claim_id for claim_id, place in new.items() if claim_id in old and old[claim_id][0] != place[0] and now.get(claim_id) != place}


def _undo_page(repo: Repo, path: str, before: str, after: str, main: str, why: str, stayed: Collection[str], onward: Collection[str]) -> tuple[str | None | bool, dict[str, str], list[str]]:
    """One page's part of an undo: its new text (None to delete it, False to leave it), the claims that go, and
    a line for each claim left as it is. The claims in stayed won a dispute: they're left alone, and a claim that
    comes back no longer disputes them. The claims in onward have left the page this change moved them to, or changed
    there, so they don't come back to this one."""
    old = _page_at(repo, before, path) if repo.tree(before, [path]) else None
    new = _page_at(repo, after, path) if repo.tree(after, [path]) else None
    if not repo.tree(main, [path]):
        if old is not None and new is None:
            text = repo.show(before, path).decode("utf-8")
            left = [claim for claim in old.claims if claim.id in onward]
            for claim in left:
                text = edits.remove_claim(text, path, claim.id)
            text = edits.drop_empty_sections(text, path, {claim.section[:size] for claim in left for size in range(1, len(claim.section) + 1)})
            back = parse_page(text, path)
            return (text if back.claims or back.text_lines else False), {}, []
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
        if claim_id in stayed:
            continue
        old_claim = old_claims.get(claim_id)
        if old_claim is not None and _lines(old, old_claim) == _lines(new, claim):
            continue
        replaces = [other for other in (claim.footnote.replaces if claim.footnote and old_claim is None else ()) if other in old_claims and other not in new_claims]
        replaced.update(replaces)
        current = now_claims.get(claim_id)
        if current is None:
            kept.append(f"{claim_id} isn't on {path} any more")
            continue
        if _lines(now, current) != _lines(new, claim):
            kept.append(f"{claim_id} on {path} changed since: {one_line(current.text)}")
            continue
        if old_claim is not None:
            text = edits.put_back(text, path, claim_id, *_lines(old, old_claim))
        elif replaces:
            text = edits.put_back(text, path, claim_id, *_lines(old, old_claims[replaces[0]]))
            gone[claim_id] = why
        else:
            text = edits.remove_claim(text, path, claim_id)
            gone[claim_id] = why
        now = parse_page(text, path)
        now_claims = {claim.id: claim for claim in now.claims}
    for claim_id, claim in old_claims.items():
        if claim_id in new_claims or claim_id in replaced or claim_id in onward:
            continue
        if claim_id in now_claims:
            kept.append(f"{claim_id} is back on {path} already")
            continue
        sources = claim.footnote.sources if claim.footnote else ()
        text = edits.add_claim(text, path, " > ".join(claim.section), claim_id, claim.text, sources)
        text = edits.put_back(text, path, claim_id, *_lines(old, claim))
        if claim.footnote and set(claim.footnote.disputes) & set(stayed):
            text = edits.set_disputes(text, path, claim_id, [other for other in claim.footnote.disputes if other not in stayed])
    if stayed and set(old_claims) <= set(new_claims):
        return False, gone, kept
    if old is None and not parse_page(text, path).claims:
        return None, gone, kept
    added = {section.path for section in new.sections if section.path} if new else set()
    added -= {section.path for section in old.sections} if old else set()
    return edits.drop_empty_sections(text, path, added), gone, kept


def _lines(page, claim) -> tuple[str, str | None]:
    """A claim's list item and footnote definition, as they appear on its page."""
    number = page.footnote_lines.get(claim.id)
    return page.lines[claim.line - 1], (page.lines[number - 1] if number else None)


def close_replaced(space: Space, newest: frozenset[str] = frozenset()) -> dict[str, str]:
    """Among open sources from the same origin, only the newest waits to be distilled. An older one is dropped from
    its change, which is distilled again without it; a change left with no sources is closed. Sources in newest,
    the ones that just arrived, count as newer than any other. Returns a line for each change it changed, by its ID."""
    repo = space.repo
    done = {}
    with repo.write_lock():
        found: dict[tuple[str, str], list[tuple[str, str, str]]] = {}
        heads = {item.id: item.head for item in changes.open_changes(repo)}
        paths = {change_id: changes.added_sources(repo, head) for change_id, head in heads.items()}
        names = [f"{heads[change_id]}:{changes.envelope_path(path)}" for change_id, added in paths.items() for path in added]
        blobs = repo.read_blobs(names)
        hashes: dict[str, set[str]] = {}
        for change_id, added in paths.items():
            for path in added:
                envelope = json.loads(blobs[f"{heads[change_id]}:{changes.envelope_path(path)}"])
                hashes[path] = {envelope["sha256"], envelope.get("redacted_from") or envelope["sha256"]}
                origin = envelope.get("origin") or {}
                if origin.get("tool") and origin.get("path"):
                    found.setdefault((origin["tool"], origin["path"]), []).append((envelope["received_at"], path, change_id))
        drop: dict[str, dict[str, str]] = {}
        for versions in found.values():
            versions.sort(key=lambda version: (version[1] in newest, datetime.fromisoformat(version[0]), version[1]))
            _, _, keep = versions[-1]
            for _, path, change_id in versions[:-1]:
                if change_id != keep:
                    drop.setdefault(change_id, {})[path] = keep
        for change_id, dropped in sorted(drop.items()):
            head = heads[change_id]
            newer = ", ".join(sorted(set(dropped.values())))
            if set(paths[change_id]) <= set(dropped):
                message = f"knowr: replaced\n\nKnowr-Decision: replaced by {newer}: newer versions of its sources arrived\n"
                tree = repo.run("rev-parse", f"{head}^{{tree}}").strip()
                commit = repo.run("commit-tree", tree, "-p", head, input=message).strip()
                repo.update_ref(changes.REJECTED_PREFIX + change_id, commit, "")
                repo.run("update-ref", "-d", changes.QUEUED_PREFIX + change_id, head)
                done[change_id] = f"closed change {change_id}: newer versions of its sources are in {newer}"
                continue
            commit = _without_sources(repo, head, dropped, {sha for path in dropped for sha in hashes[path]})
            repo.update_ref(changes.QUEUED_PREFIX + change_id, commit, head)
            done[change_id] = f"dropped {plural(len(dropped), 'source')} from change {change_id}: newer versions are in {newer}"
    return done


def apply_deletions(space: Space) -> tuple[dict[str, str], dict[str, str]]:
    """Applies each queued change whose sources only record deleted files, without distilling, since there's nothing
    in them to distill. For files the vacuum's list no longer has, the claims that came only from them go too, unless
    the space keeps them. Returns a line for each change it applied and for each it couldn't, by its ID."""
    repo = space.repo
    done, failed = {}, {}
    with repo.write_lock():
        for item in changes.open_changes(repo):
            if item.status != "queued":
                continue
            added = changes.added_sources(repo, item.head)
            names = [f"{item.head}:{changes.envelope_path(path)}" for path in added]
            blobs = repo.read_blobs(names)
            origins = [json.loads(blobs[name]).get("origin") or {} for name in names]
            if not added or any(origin.get("deleted") is not True for origin in origins):
                continue
            left = {(origin["tool"], origin["path"]) for origin in origins if origin.get("uncollected")}
            head = _without_claims(repo, item.head, left) if left and space.config["tell"]["uncollected"] == "remove" else None
            branch = changes.QUEUED_PREFIX + item.id
            try:
                if head is None:
                    applied = apply(space, item.id, item.head, DELETIONS)
                else:
                    repo.update_ref(branch, head, item.head)
                    applied = apply(space, item.id, head, "Knowr-Decision: auto")
            except ReviewError as error:
                if head is not None:
                    repo.update_ref(branch, item.head, head)
                failed[item.id] = f"couldn't apply change {item.id}, which only records deleted files: {error.message}"
                continue
            done[item.id] = f"applied change {item.id}, which only records deleted files: main is now {applied.commit[:12]}"
    return done, failed


def _without_claims(repo: Repo, head: str, left: Collection[tuple[str, str]]) -> str | None:
    """The change at head, which only records deleted files, made again on main with a page commit that removes each
    claim whose sources are all from files that are gone, at least one of them in left, by tool and path. None if
    there's no such claim."""
    main = repo.resolve(changes.MAIN)
    assert main is not None
    if repo.run("rev-parse", f"{head}^").strip() != main:
        added = repo.run("diff", "--name-only", "--diff-filter=A", f"{head}^", head).splitlines()
        message, date = repo.run("log", "-1", "--format=%B%x00%aI", head).rsplit("\0", 1)
        head = repo.make_commit(main, {path: repo.show(head, path) for path in added}, message, date.strip())
    paths = repo.run("ls-tree", "-r", "--name-only", head).splitlines()
    pages = [path for path in paths if is_page_path(path)]
    envelopes = [path for path in paths if path.startswith("raw/") and path.endswith(".json")]
    blobs = repo.read_blobs(f"{head}:{path}" for path in pages + envelopes)
    origin_of: dict[str, tuple[str, str]] = {}
    versions: dict[tuple[str, str], list[tuple[str, datetime, bool]]] = {}
    older = set()
    for path in envelopes:
        envelope = json.loads(blobs[f"{head}:{path}"])
        origin = envelope.get("origin") or {}
        if origin.get("tool") and origin.get("path"):
            origin_of[path] = key = (origin["tool"], origin["path"])
            versions.setdefault(key, []).append((path, datetime.fromisoformat(envelope["received_at"]), origin.get("deleted") is True))
            if origin.get("previous"):
                older.add(changes.envelope_path(origin["previous"]))
    gone = {key for key, found in versions.items() if max((received, deleted) for path, received, deleted in found if path not in older)[1]}
    files: dict[str, bytes | None] = {}
    removed = []
    for path in pages:
        text = blobs[f"{head}:{path}"].decode("utf-8", "replace")
        sections = set()
        for claim in parse_page(text, path).claims:
            keys = {origin_of.get(changes.envelope_path(source.path)) for source in (claim.footnote.cited if claim.footnote else ())}
            if keys & set(left) and keys <= gone:
                text = edits.remove_claim(text, path, claim.id)
                sections |= {claim.section[:depth] for depth in range(1, len(claim.section) + 1)}
                removed.append(claim.id)
        if sections:
            page = parse_page(text, path)
            files[path] = edits.drop_empty_sections(text, path, sections).encode("utf-8") if page.claims or page.text_lines else None
    if not removed:
        return None
    trailers = [f"Knowr-Ops: remove_claim={len(removed)}", f"Knowr-Approvals: applied ({UNCOLLECTED})", *(f"Knowr-Remove: {claim_id}: {UNCOLLECTED}" for claim_id in removed)]
    summary = f"Removed {plural(len(removed), 'claim')} from files no longer collected"
    return repo.make_commit(head, files, summary + "\n\n" + "\n".join(trailers) + "\n", datetime.now().astimezone().replace(microsecond=0).isoformat())


def _without_sources(repo: Repo, head: str, dropped: Mapping[str, str], hashes: set[str]) -> str:
    """The change's source commit made again without the dropped sources (each mapped to the change with its newer
    version), keeping its parent, date, and message but the dropped sources' Knowr-Source trailers, and adding a
    Knowr-Replaced trailer for each. A page commit on top is left behind, so the change is distilled again."""
    commit = repo.run("rev-parse", f"{head}^").strip() if _page_commit(repo, head) else head
    parent = repo.run("rev-parse", f"{commit}^").strip()
    message, author_date, committer_date = repo.run("log", "-1", "--format=%B%x00%aI%x00%cI", commit).rsplit("\0", 2)
    gone = {f"Knowr-Source: sha256:{sha}" for sha in hashes}
    lines = [line for line in message.rstrip("\n").splitlines() if line not in gone]
    lines += [f"Knowr-Replaced: {path} by {change}" for path, change in sorted(dropped.items())]
    files: dict[str, bytes | None] = {}
    for path in dropped:
        files[path] = files[changes.envelope_path(path)] = None
    return repo.make_commit(parent, files, "\n".join(lines) + "\n", author_date.strip(), committer_date.strip(), start=commit)


def _head(repo: Repo, change_id: str, expected: str | None = None) -> str:
    if not changes.CHANGE_ID.fullmatch(change_id):
        raise ReviewError(400, f"{change_id!r} isn't a change ID such as c7c2m9q4h")
    head = repo.resolve(changes.QUEUED_PREFIX + change_id)
    if head is None:
        raise ReviewError(404, f"there's no open change {change_id}")
    if expected is not None and head != expected:
        raise ReviewError(409, f"change {change_id} changed since you looked at it; look again")
    return head


def _page_commit(repo: Repo, head: str) -> str | None:
    """The change's page commit, which is its head once it has been distilled."""
    return head if _trailer(repo, head, "Knowr-Ops") else None


def _trailer(repo: Repo, commit: str, key: str) -> str:
    return repo.run("log", "-1", f"--format=%(trailers:key={key},valueonly,separator=%x2C)", commit).strip()


def _replay(repo: Repo, head: str, decision: str) -> tuple[str, list[str]]:
    """Replays the change's commits onto main, as a rebase would; returns the new tip and the pages it changes."""
    main = repo.resolve(changes.MAIN)
    assert main is not None
    commits = repo.run("rev-list", "--reverse", "--first-parent", f"{main}..{head}").split()
    if not commits:
        raise ReviewError(409, "the change has nothing to apply")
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
        raise ReviewError(409, "the change conflicts with changes on main; send it back to be distilled again, or reject it") from None
    return out.splitlines()[0].strip()


def _check_claims(repo: Repo, tip: str, changed: list[str], instead: str = "send the change back to be distilled again") -> None:
    """In a commit made for main, every claim ID on the changed pages must be unique in the space. instead is what to
    do when one isn't."""
    if not changed:
        return
    seen: dict[str, str] = {}
    paths = [path for path in repo.run("ls-tree", "-r", "--name-only", tip).splitlines() if is_page_path(path)]
    blobs = repo.read_blobs(f"{tip}:{path}" for path in paths)
    for path in paths:
        text = blobs[f"{tip}:{path}"].decode("utf-8", "replace")
        for claim in parse_page(text, path).claims:
            if claim.id in seen and (path in changed or seen[claim.id] in changed):
                raise ReviewError(409, f"claim {claim.id} would be on both {seen[claim.id]} and {path}; {instead}")
            seen.setdefault(claim.id, path)


def fast_forward(space: Space, tip: str) -> None:
    """Moves main and the working tree to tip, refusing to overwrite local changes."""
    repo = space.repo
    branch = repo.run("symbolic-ref", "--quiet", "HEAD").strip()
    if branch != changes.MAIN:
        raise ReviewError(409, f"the space's working tree is on {branch.removeprefix('refs/heads/')}, not main; switch it back first")
    try:
        repo.run("merge", "--ff-only", "--quiet", tip)
    except GitError as error:
        detail = str(error).split("failed: ", 1)[-1]
        raise ReviewError(409, f"the space's working tree has local changes in the way; commit or move them first ({detail})") from None
