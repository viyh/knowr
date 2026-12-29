"""Erasing a source for good: its text, the claims that came from it, and every trace of them in the space's history.

The space's commits are made again without them, beside the ones there are, and checked. Only then does every branch
move to its new commits, in one step, and the old ones are deleted. A note in the git folder says what's under way, so
an erase that was interrupted after that step is finished later. One interrupted before it changed nothing.
"""

import hashlib
import json
import logging
import os
import re
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import cached_property
from pathlib import Path

from knowr import changes, close, edits, intake, lines, sharing
from knowr.changes import File, file_of
from knowr.follow import NO_LONGER, TAKEN_OUT, plain
from knowr.git import IMPORT_REF, GitError, Repo
from knowr.instance import Space, is_page_path
from knowr.pages import DEFINITION, Footnote, Page, Source, parse_page
from knowr.review import UNCOLLECTED, ReviewError
from knowr.words import one_line, plural

log = logging.getLogger("knowr.erase")

JOURNAL = "knowr-erase.json"
"""The note in the git folder about an erase that isn't finished."""
ERASED = "reason erased"
SUMMARY = "Part of this change was erased"
TELLING = 20
"""The fewest characters in a line for finding it in other sources."""
TRAILER = re.compile(r"(Knowr-[A-Z][A-Za-z-]*): (.*)")
DECIDED = re.compile(r"((?:undone|rejected|settled) by [^:]+): .*")
FILE_MODES = ("100644", "100755")


@dataclass(frozen=True)
class Commit:
    """A commit as git stores it, and the files it changes from its first parent: path to (mode, blob), or None."""

    id: str
    parents: tuple[str, ...]
    author: bytes
    committer: bytes
    encoding: bytes | None
    message: str
    files: dict[str, tuple[str, str] | None]


@dataclass
class History:
    """Every commit that a branch reaches, oldest first, and every version of each page and source."""

    refs: dict[str, str]
    remotes: dict[str, str]
    commits: list[Commit]
    blobs: dict[str, bytes]
    """Pages, sources, and envelopes, by blob ID."""
    raw: dict[str, str]
    """Each source's blob, by path; envelopes too."""
    main: dict[str, tuple[str, str]]

    def text(self, blob: str) -> str:
        return self.blobs[blob].decode("utf-8", "replace")

    def envelope(self, path: str) -> dict:
        return json.loads(self.text(self.raw[changes.envelope_path(path)]))

    @cached_property
    def sources(self) -> dict[str, dict]:
        """Every source's envelope, by the source's path."""
        return {path: self.envelope(path) for path in sorted(self.raw) if not path.endswith(".json") and changes.envelope_path(path) in self.raw}

    @cached_property
    def pages(self) -> dict[tuple[str, str], Page]:
        """Every version of every page, by path and blob."""
        found = {(path, entry[1]) for commit in self.commits for path, entry in commit.files.items() if entry and entry[0] in FILE_MODES and is_page_path(path)}
        return {(path, blob): parse_page(self.text(blob), path) for path, blob in sorted(found)}


@dataclass
class Plan:
    """What an erase takes out and what it keeps."""

    source: str
    versions: list[str]
    kept: str | None
    """The newest version of the file, when it stays."""
    erased: set[str] = field(default_factory=set)
    """The sources that go: the versions, and knowr's own that quote them."""
    claims: set[str] = field(default_factory=set)
    """The claims that go, with everything they said before."""
    gone: set[str] = field(default_factory=set)
    """The lines that no kept version has, as plain() has them."""
    blocks: dict[str, lines.Blocks] = field(default_factory=dict)
    """For each erased version, the runs of lines that the kept one still has."""
    again: list[str] = field(default_factory=list)
    """The sources to distill again."""


def preview(space: Space, source: str, over: Collection[File] = ()) -> dict:
    """What erasing a source would take out. Its key names exactly this, for erase(). over has the devices' pages that
    aren't shared with the space any more, whose newest version can go too."""
    with space.repo.write_lock():
        history, plan = _look(space, source, over)
        return _shown(history, plan)


def erase(space: Space, source: str, key: str, name: str, rebuild: Callable[[], None], failed_runs: Path | None = None, over: Collection[File] = ()) -> dict:
    """Erases a source, as preview() showed it, from every branch, from git's objects, from the index, which rebuild
    makes again, and from the failed runs, which can quote sources."""
    repo = space.repo
    with repo.write_lock():
        history, plan = _look(space, source, over)
        shown = _shown(history, plan)
        if key != shown["key"]:
            raise ReviewError(409, "the space changed since you looked at what this erases; look again")
        _clean(repo)
        rewriting = Rewriting(repo, history, plan)
        moves = rewriting.moves(name, len(shown["claims"]))
        _check(repo, history, plan, rewriting, moves)
        journal = repo.root / ".git" / JOURNAL
        with open(journal, "w") as note:
            json.dump({"new": moves[changes.MAIN]}, note)
            note.flush()
            os.fsync(note.fileno())
        steps = ["start"]
        for ref, old in sorted((history.refs | history.remotes).items()):
            new = moves.get(ref)
            if new != old:
                steps.append(f"update {ref} {new} {old}" if new else f"delete {ref} {old}")
        steps += [f"create {ref} {new}" for ref, new in sorted(moves.items()) if ref not in history.refs]
        try:
            repo.run("update-ref", "--no-deref", "--stdin", input="\n".join([*steps, "prepare", "commit"]) + "\n")
        except GitError:
            journal.unlink(missing_ok=True)
            raise
        _finish(repo, rebuild, failed_runs)
    log.info("erase: space %s: erased %d source(s) and %d claim(s) from history", space.name, len(plan.erased), len(plan.claims))
    return {**shown, "change": rewriting.change, "opened": rewriting.opened}


def pending(space: Space) -> bool:
    """Whether an erase isn't finished."""
    return (space.repo.root / ".git" / JOURNAL).exists()


def finish(space: Space, rebuild: Callable[[], None], failed_runs: Path | None = None) -> None:
    """Goes on with an erase that was interrupted. One whose branches hadn't moved yet changed nothing, so only the
    commits it made go."""
    with space.repo.write_lock():
        if pending(space):
            _finish(space.repo, rebuild, failed_runs)


def _finish(repo: Repo, rebuild: Callable[[], None], failed_runs: Path | None) -> None:
    journal = repo.root / ".git" / JOURNAL
    try:
        new = json.loads(journal.read_text())["new"]
    except ValueError:
        new = None
    if new and repo.is_ancestor(new, changes.MAIN):
        repo.run("read-tree", "--reset", "-u", changes.MAIN)
        for path in failed_runs.glob("*.json") if failed_runs else ():
            path.unlink(missing_ok=True)
        rebuild()
    repo.purge_all()
    journal.unlink()


# What goes


def _look(space: Space, source: str, over: Collection[File]) -> tuple[History, Plan]:
    if pending(space):
        raise ReviewError(409, "an earlier erase isn't finished yet; knowr goes on with it in its upkeep")
    history = _read(space.repo)
    return history, _plan(space, history, source, over)


def _read(repo: Repo) -> History:
    refs: dict[str, str] = {}
    remotes: dict[str, str] = {}
    for line in repo.run("for-each-ref", "--format=%(objecttype) %(objectname) %(refname)").splitlines():
        kind, commit, ref = line.split(" ", 2)
        if ref == IMPORT_REF:
            continue
        if ref.startswith("refs/remotes/"):
            remotes[ref] = commit
        elif kind != "commit" or ref == "refs/stash":
            raise ReviewError(409, f"the space's git repository has {ref}, which an erase can't rewrite; remove it first")
        else:
            refs[ref] = commit
    ids = repo.run("rev-list", "--topo-order", "--reverse", "--stdin", input="".join(f"{commit}\n" for commit in refs.values())).split()
    parsed = {commit: _parse(data) for commit, data in repo.read_blobs(ids).items()}
    asked = "".join(" ".join([commit, *parsed[commit][0][:1]]) + "\n" for commit in ids)
    out = repo.run_bytes("diff-tree", "--stdin", "-r", "--root", "-z", "--raw", "--no-renames", "--no-abbrev", input=asked.encode()).split(b"\0")
    files: dict[str, dict[str, tuple[str, str] | None]] = {commit: {} for commit in ids}
    current, position = "", 0
    while position < len(out) - 1:
        entry = out[position]
        if not entry.startswith(b":"):
            current, position = entry.decode()[:40], position + 1
            continue
        _, mode, _, blob, status = entry[1:].decode().split()
        files[current][out[position + 1].decode("utf-8", "surrogateescape")] = None if status == "D" else (mode, blob)
        position += 2
    commits = [Commit(commit, *parsed[commit], files[commit]) for commit in ids]
    raw = {path: entry[1] for commit in commits for path, entry in commit.files.items() if entry and path.startswith("raw/")}
    wanted = {entry[1] for commit in commits for path, entry in commit.files.items() if entry and entry[0] in FILE_MODES and (path.startswith("raw/") or is_page_path(path))}
    return History(refs, remotes, commits, repo.read_blobs(sorted(wanted)), raw, repo.tree(changes.MAIN))


def _parse(data: bytes) -> tuple[tuple[str, ...], bytes, bytes, bytes | None, str]:
    """A commit's parents, author, committer, encoding, and message."""
    head, _, message = data.partition(b"\n\n")
    fields = [line.split(b" ", 1) for line in head.split(b"\n") if not line.startswith(b" ")]
    named = {name: value for name, value in fields}
    encoding = named.get(b"encoding")
    return tuple(value.decode() for name, value in fields if name == b"parent"), named[b"author"], named[b"committer"], encoding, message.decode("utf-8", "surrogateescape")


def _deleted(envelope: Mapping) -> bool:
    return (envelope.get("origin") or {}).get("deleted") is True


def _versions(history: History, file: File) -> list[str]:
    """A file's versions and the records of its deletion, oldest first."""
    found = {path: envelope for path, envelope in history.sources.items() if file_of(envelope) == file}

    def depth(path: str) -> int:
        seen = set()
        while path in found and path not in seen:
            seen.add(path)
            path = found[path]["origin"].get("previous") or ""
        return len(seen)

    return sorted(found, key=lambda path: (datetime.fromisoformat(found[path]["received_at"]), _deleted(found[path]), depth(path), path))


def _plan(space: Space, history: History, source: str, over: Collection[File]) -> Plan:
    if source not in history.sources:
        raise ReviewError(404, f"there's no source {source}")
    envelope = history.sources[source]
    if envelope["channel"] in intake.OWN_CHANNELS:
        raise ReviewError(409, f"knowr wrote {source} itself; erase the source that its claims came from")
    if _deleted(envelope):
        raise ReviewError(409, f"{source} only records that a file is gone; erase a version of the file")
    file = file_of(envelope)
    versions, kept = [source], None
    if file is not None:
        every = _versions(history, file)
        at = every.index(source)
        versions = [path for path in every[: at + 1] if not _deleted(history.sources[path])]
        waiting = {path for ref in history.refs if ref.startswith(changes.QUEUED_PREFIX) for path in changes.added_sources(space.repo, ref)}
        later = [path for path in every[at + 1 :] if path in history.main or path in waiting]
        if any(path in waiting for path in later):
            raise ReviewError(409, "a newer version of this file waits to be distilled; erase this one once it's done")
        if not later and file not in over:
            if file[0] == sharing.PRESET:
                raise ReviewError(409, "the device this came from still shares it, so it would come back; take it off its page there first, or have the device stop sharing with this space")
            raise ReviewError(409, f"this is the newest version of {file[1]}, so the vacuum would collect it again; delete the file or take the text out of it first")
        kept = next((path for path in reversed(later) if not _deleted(history.sources[path])), None)
    plan = Plan(source, versions, kept, set(versions))
    new = lines.split(history.text(history.raw[kept])) if kept else []
    said = {plain(line) for line in new}
    for path in versions:
        old = lines.split(history.text(history.raw[path]))
        plan.blocks[path] = lines.kept(old, new)
        plan.gone |= {plain(line) for line in old} - said
    plan.gone.discard("")
    _follow(history, plan)
    plan.again = _again(history, plan)
    return plan


def _follow(history: History, plan: Plan) -> None:
    """Adds the claims that rest on what goes, and knowr's own sources that quote it, until there are no more."""
    own = {path: history.text(history.raw[path]) for path, envelope in history.sources.items() if envelope["channel"] in intake.OWN_CHANNELS}
    size = -1
    while size != len(plan.erased) + len(plan.claims):
        size = len(plan.erased) + len(plan.claims)
        words = set(plan.gone)
        for (path, blob), page in history.pages.items():
            for claim in page.claims:
                if claim.id not in plan.claims and _rests(plan, page, claim.id, claim.footnote):
                    plan.claims.add(claim.id)
        for page in history.pages.values():
            words |= {plain(claim.text) for claim in page.claims if claim.id in plan.claims}
        for path, text in own.items():
            if path not in plan.erased and _quotes(text, plan, words, history.sources[path]):
                plan.erased.add(path)


def _rests(plan: Plan, page: Page, claim_id: str, footnote: Footnote | None) -> bool:
    """Whether a claim cites something that goes and that the kept version doesn't still say."""
    if footnote is None:
        number = page.footnote_lines.get(claim_id)
        return number is not None and any(path in page.lines[number - 1] for path in plan.erased)
    return any(source.path in plan.erased and _carried(plan, source) is None for source in footnote.cited)


def _carried(plan: Plan, source: Source) -> Source | None:
    """Where the kept version has the lines a claim cites."""
    if plan.kept is None or source.path not in plan.blocks:
        return None
    found = lines.carry(source.start, source.end, plan.blocks[source.path])
    return Source(plan.kept, *found) if found else None


def _quotes(text: str, plan: Plan, words: Collection[str], envelope: Mapping) -> bool:
    """Whether one of knowr's own sources repeats what goes. One that only names claims by ID doesn't."""
    if set(envelope.get("refers") or ()) & plan.erased:
        return True
    group = close.read(text)
    if group is None:
        return any(claim_id in text for claim_id in plan.claims)
    quoted = {plain(line) for line in (*group.gone, *group.still)}
    return bool(quoted) and (bool(quoted & set(words)) or bool(set(group.claims) & plan.claims))


def _again(history: History, plan: Plan) -> list[str]:
    """The kept sources that current claims to erase cite too, each file by its newest version."""
    found = set()
    for path, (_, blob) in history.main.items():
        page = history.pages.get((path, blob))
        for claim in page.claims if page else ():
            if claim.id in plan.claims and not claim.archived and claim.footnote:
                found |= {source.path for source in claim.footnote.cited if source.path not in plan.erased and source.path in history.main}
    newest = set()
    for path in found:
        file = file_of(history.sources[path])
        versions = [version for version in _versions(history, file) if version in history.main and version not in plan.erased] if file else [path]
        if versions and not _deleted(history.sources[versions[-1]]):
            newest.add(versions[-1])
    return sorted(newest)


def _shown(history: History, plan: Plan) -> dict:
    current = {}
    pointed = 0
    for path, (_, blob) in history.main.items():
        page = history.pages.get((path, blob))
        for claim in page.claims if page else ():
            cited = {source.path for source in claim.footnote.cited} if claim.footnote else set()
            if claim.id in plan.claims:
                current[claim.id] = {"id": claim.id, "page": path, "text": claim.text, "shared": bool(cited - plan.erased)}
            elif cited & plan.erased:
                pointed += 1
    others = [path for path in history.sources if path not in plan.erased and _says(history.text(history.raw[path]), plan)]
    shown = {
        "source": plan.source,
        "versions": plan.versions,
        "kept": plan.kept,
        "claims": [current[claim_id] for claim_id in sorted(current, key=lambda claim_id: (current[claim_id]["page"], claim_id))],
        "earlier": len(plan.claims) - len(current),
        "pointed": pointed,
        "again": plan.again,
        "others": others,
        "pages": sorted(path for path, (_, blob) in history.main.items() if (path, blob) in history.pages and _says(_prose(history.pages[path, blob]), plan)),
        "pushed": bool(history.remotes),
    }
    return {**shown, "key": hashlib.sha256(json.dumps(shown).encode()).hexdigest()}


def _says(text: str, plan: Plan) -> bool:
    """Whether a text has one of the lines that go, when it's long enough to tell."""
    return any(len(line) >= TELLING and line in plan.gone for line in map(plain, lines.split(text)))


def _prose(page: Page) -> str:
    return "\n".join(page.lines[number - 1] for number in page.text_lines)


# Making history again


class Rewriting:
    """The space's commits, made again without what goes. Nothing points at them until erase() moves the branches."""

    def __init__(self, repo: Repo, history: History, plan: Plan):
        self.repo = repo
        self.history = history
        self.plan = plan
        self.files: dict[tuple[str, str], bytes | None | bool] = {}
        self.new: dict[str, str] = {}
        """Each commit's new ID; the same one when nothing before it changed."""
        self.touched: set[str] = set()
        """The commits whose text may tell something of what went."""
        self.change = ""
        self.opened: list[str] = []
        self.hashes = {history.sources[path][key] for path in plan.erased for key in ("sha256", "redacted_from") if history.sources[path].get(key)}
        said = {plain(claim.text) for page in history.pages.values() for claim in page.claims if claim.id in plan.claims}
        self.words = {words for words in said | plan.gone if len(words) >= TELLING}
        self.naming = {
            history.sources[path]["sha256"] for path in history.sources
            if history.sources[path]["channel"] in intake.OWN_CHANNELS and any(claim in history.text(history.raw[path]) for claim in plan.claims)
        }  # fmt: skip
        self._run()

    def file(self, path: str, blob: str) -> bytes | None | bool:
        """What a file becomes: its new content, None when it goes, or True when it stays as it is."""
        if (path, blob) not in self.files:
            self.files[path, blob] = self._file(path, blob)
        return self.files[path, blob]

    def _file(self, path: str, blob: str) -> bytes | None | bool:
        if path.startswith("raw/") and blob in self.history.blobs:
            if path in self.plan.erased or path in {changes.envelope_path(source) for source in self.plan.erased}:
                return None
            return _envelope(self.history.text(blob), self.plan) if path.endswith(".json") else True
        page = self.history.pages.get((path, blob))
        return True if page is None else _page(self.history.text(blob), page, self.plan)

    def _run(self) -> None:
        before: dict[str, dict[str, str]] = {}
        with self.repo.importing() as stream:
            for commit in self.history.commits:
                was = before.get(commit.parents[0], {}) if commit.parents else {}
                now = dict(was)
                changed: dict[str, tuple[str, str | bytes] | None] = {}
                differs = False
                for path, entry in commit.files.items():
                    if entry is None:
                        changed[path] = None
                        now.pop(path, None)
                    else:
                        mode, blob = entry
                        content = self.file(path, blob)
                        changed[path] = None if content is None else (mode, blob if content is True else content)
                        differs |= content is not True
                        now[path] = blob
                before[commit.id] = now
                if self._tells(commit, was):
                    self.touched.add(commit.id)
                message = self._message(commit)
                parents = [self.new[parent] for parent in commit.parents]
                if not differs and message == commit.message and parents == list(commit.parents):
                    self.new[commit.id] = commit.id
                    continue
                self.new[commit.id] = stream.commit(parents, commit.author, commit.committer, commit.encoding, message.encode("utf-8", "surrogateescape"), changed)

    def _tells(self, commit: Commit, was: Mapping[str, str]) -> bool:
        """Whether a commit's message may tell something of what went."""
        for path, entry in commit.files.items():
            if path in self.plan.erased:
                return True
            if is_page_path(path) and self._lines(path, was.get(path)) != self._lines(path, entry[1] if entry else None):
                return True
        message = commit.message
        if any(item in message for item in (*self.plan.erased, *self.plan.claims, *self.hashes, *self.naming)):
            return True
        text = plain(message)
        return any(words in text for words in self.words)

    def _lines(self, path: str, blob: str | None) -> list[str]:
        """The lines of the claims that go, on one version of a page."""
        page = self.history.pages.get((path, blob)) if blob else None
        if page is None:
            return []
        numbers = [number for claim in page.claims if claim.id in self.plan.claims for number in (claim.line, page.footnote_lines.get(claim.id)) if number]
        return [page.lines[number - 1] for number in numbers]

    def _message(self, commit: Commit) -> str:
        """The commit's message, naming new commits, and with only what knowr wrote itself when it may tell something."""
        found = commit.message.rstrip("\n").split("\n")
        start = len(found)
        while start and TRAILER.fullmatch(found[start - 1]):
            start -= 1
        if commit.id not in self.touched:
            named = [f"Knowr-Base: {self.new[line[12:]]}" if line.startswith("Knowr-Base: ") and line[12:] in self.new else line for line in found[start:]]
            return commit.message if named == found[start:] else "\n".join([*found[:start], *named]) + "\n"
        trailers = [line for line in map(self._trailer, found[start:]) if line]
        subject = found[0] if found[0].startswith("knowr: ") else SUMMARY
        return subject + "\n" + ("\n" + "\n".join(trailers) + "\n" if trailers else "")

    def _trailer(self, line: str) -> str | None:
        match = TRAILER.fullmatch(line)
        assert match is not None
        name, value = match.groups()
        if name == "Knowr-Source" and value.removeprefix("sha256:") in self.hashes:
            return None
        if name in ("Knowr-Remove", "Knowr-Settled") and re.split(r"[: ]", value, maxsplit=1)[0] in self.plan.claims:
            return None
        if name == "Knowr-Replaced" and value.split(" by ")[0] in self.plan.erased:
            return None
        if name == "Knowr-Remove":
            claim_id, _, reason = value.partition(": ")
            return line if reason in (UNCOLLECTED, NO_LONGER) or reason.startswith(TAKEN_OUT) else f"{name}: {claim_id}: {ERASED}"
        if name == "Knowr-Decision":
            return f"{name}: " + DECIDED.sub(rf"\1: {ERASED}", value)
        if name == "Knowr-Base":
            return f"{name}: {self.new.get(value, value)}"
        return line

    def moves(self, name: str, count: int) -> dict[str, str]:
        """Where each branch goes: open changes without what went, to be distilled again if they rested on it, and new
        ones for the sources to distill again. A branch that's left out goes. count is how many current claims go."""
        commits = {commit.id: commit for commit in self.history.commits}
        reached = set(self.repo.run("rev-list", changes.MAIN).split())
        moves = {}
        for ref, tip in self.history.refs.items():
            head = tip
            if ref.startswith((changes.QUEUED_PREFIX, changes.REJECTED_PREFIX)):
                branch = []
                at: str | None = tip
                while at is not None and at not in reached:
                    branch.append(commits[at])
                    at = commits[at].parents[0] if commits[at].parents else None
                added = {path for commit in branch for path, entry in commit.files.items() if entry and path in self.history.sources}
                if added and added <= self.plan.erased:
                    continue
                if ref.startswith(changes.QUEUED_PREFIX) and tip in self.touched and "\nKnowr-Ops: " in commits[tip].message:
                    head = commits[tip].parents[0]
            moves[ref] = self.new[head]
        now = datetime.now().astimezone().replace(microsecond=0).isoformat()
        self.change = changes.new_id(self.repo)
        what = [f"erase_source={len(self.plan.versions)}", *([f"erase_claim={count}"] if count else [])]
        summary = f"Erased {plural(len(self.plan.versions), 'source')}" + (f" and {plural(count, 'claim')}" if count else "")
        message = f"{summary}\n\nKnowr-Change: {self.change}\nKnowr-Ops: {', '.join(what)}\nKnowr-Decision: erased by {one_line(name)}\n"
        main = moves[changes.MAIN] = self.repo.make_commit(moves[changes.MAIN], {}, message, now)
        taken = set(self.history.sources)
        for path in self.plan.again:
            change = changes.new_id(self.repo)
            copy, files = self._copy(path, taken, now)
            taken.add(copy)
            note = f"knowr: add source again\n\nKnowr-Change: {change}\nKnowr-Source: sha256:{self.history.sources[path]['sha256']}\n"
            moves[changes.QUEUED_PREFIX + change] = self.repo.make_commit(main, files, note, now)
            self.opened.append(change)
        return moves

    def _copy(self, path: str, taken: set[str], now: str) -> tuple[str, dict[str, bytes | None]]:
        """A kept source again, as if it had just come. What was told keeps its date, and a file says when it was changed."""
        envelope = json.loads(json.dumps(self.history.sources[path]))
        if file_of(envelope):
            envelope["received_at"] = now
            envelope["origin"]["previous"] = None
        envelope.pop("refers", None)
        data = self.history.blobs[self.history.raw[path]]
        checksum = hashlib.sha256(data).hexdigest()
        copy = intake.source_path(data.decode("utf-8"), checksum, datetime.fromisoformat(envelope["received_at"]), envelope.get("origin"), path.rsplit(".", 1)[-1], taken)
        return copy, {copy: data, changes.envelope_path(copy): _json(envelope)}


def _json(envelope: Mapping) -> bytes:
    return (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()


def _envelope(text: str, plan: Plan) -> bytes | bool:
    """An envelope that doesn't point at what goes."""
    try:
        envelope = json.loads(text)
    except ValueError:
        return True
    changed = False
    origin = envelope.get("origin")
    if origin and origin.get("previous") in plan.erased:
        origin["previous"] = None
        changed = True
    if set(envelope.get("refers") or ()) & plan.erased:
        envelope["refers"] = [path for path in envelope["refers"] if path not in plan.erased]
        if not envelope["refers"]:
            del envelope["refers"]
        changed = True
    return _json(envelope) if changed else True


def _page(text: str, page: Page, plan: Plan) -> bytes | None | bool:
    """A page without the claims that go. The others point at the kept version, and don't name what they replaced or
    disputed if it's gone."""
    newline = "\r\n" if "\r\n" in text else "\n"
    kept = text.replace("\r\n", "\n").split("\n")
    changed = False
    for claim in page.claims:
        note = claim.footnote
        if claim.id in plan.claims or note is None:
            continue
        new = _footnote(note, plan)
        if new != note:
            kept[page.footnote_lines[claim.id] - 1] = edits.format_footnote(claim.id, new)
            changed = True
    leaving = [claim for claim in page.claims if claim.id in plan.claims]
    numbers = {claim.line for claim in leaving} | {number for number, line in enumerate(page.lines, start=1) if (match := DEFINITION.match(line)) and match["id"] in plan.claims}
    if not numbers:
        return newline.join(kept).encode("utf-8") if changed else True
    edits.remove_lines(kept, numbers)
    sections: Iterable[tuple[str, ...]] = {claim.section[:size] for claim in leaving for size in range(1, len(claim.section) + 1)}
    result = edits.drop_empty_sections(newline.join(kept), page.path, sections)
    after = parse_page(result, page.path)
    return result.encode("utf-8") if after.claims or after.text_lines else None


def _footnote(note: Footnote, plan: Plan) -> Footnote:
    def pointed(cited: Iterable[Source]) -> tuple[Source, ...]:
        found = [_carried(plan, source) if source.path in plan.erased else source for source in cited]
        return tuple(dict.fromkeys(source for source in found if source))

    sources = pointed(note.sources)
    replaces = tuple(claim_id for claim_id in note.replaces if claim_id not in plan.claims)
    return replace(
        note,
        sources=sources,
        keeps=tuple(source for source in pointed(note.keeps) if source not in sources),
        disputes=tuple(claim_id for claim_id in note.disputes if claim_id not in plan.claims),
        replaces=replaces,
        reason=note.reason if replaces == note.replaces else ERASED if replaces else None,
    )


# Checking it


def _clean(repo: Repo) -> None:
    """Refuses a repository where moving the branches would lose something, or leave the old commits behind."""
    if repo.run("symbolic-ref", "--quiet", "HEAD").strip() != changes.MAIN:
        raise ReviewError(409, "the space's working tree isn't on main; switch it back first")
    if repo.run("status", "--porcelain", "--untracked-files=no").strip():
        raise ReviewError(409, "the space's working tree has local changes; commit or undo them first")
    if len(repo.run("worktree", "list", "--porcelain").split("\n\n")) > 2:
        raise ReviewError(409, "the space's git repository has other worktrees; remove them first")


def _check(repo: Repo, history: History, plan: Plan, rewriting: Rewriting, moves: Mapping[str, str]) -> None:
    """Reads the new history from git, and stops the erase unless what goes is gone and everything else is there."""
    listed = repo.run_bytes("rev-list", "--objects", "--stdin", input="".join(f"{tip}\n" for tip in set(moves.values())).encode())
    names = [line.split(b" ", 1) for line in listed.splitlines()]
    left = {name[0].decode() for name in names}
    paths = {name[1].decode("utf-8", "surrogateescape") for name in names if len(name) > 1}
    # A blob that another path still has, such as a copy of the same file, stays.
    staying = {blob for (_, blob), content in rewriting.files.items() if content is True}
    made = {content for content in rewriting.files.values() if isinstance(content, bytes)}
    going = {blob for (_, blob), content in rewriting.files.items() if content is not True and blob not in staying and history.blobs[blob] not in made}
    if left & going or paths & (plan.erased | {changes.envelope_path(path) for path in plan.erased}):
        raise RuntimeError("the new history still has what was to be erased; nothing changed")
    texts = repo.read_blobs(commit for commit in rewriting.new.values() if commit in left)
    for data in texts.values():
        message = data.partition(b"\n\n")[2].decode("utf-8", "replace")
        text = plain(message)
        if any(path in message for path in plan.erased) or any(words in text for words in rewriting.words):
            raise RuntimeError("a commit in the new history still tells what was to be erased; nothing changed")
    before = {claim.id: claim.text for path, (_, blob) in history.main.items() if (path, blob) in history.pages for claim in history.pages[path, blob].claims if claim.id not in plan.claims}
    tree = {path: blob for path, (mode, blob) in repo.tree(moves[changes.MAIN]).items() if mode in FILE_MODES and is_page_path(path)}
    blobs = repo.read_blobs(tree.values())
    after = {claim.id: claim.text for path, blob in tree.items() for claim in parse_page(blobs[blob].decode("utf-8", "replace"), path).claims}
    if before != after:
        raise RuntimeError("the new history doesn't have the same claims otherwise; nothing changed")
