"""Intake: checks a source, then stores it byte for byte, with its envelope, on a new change branch.

Checks run in order: size, secrets, then duplicates. A rejected source stores nothing.
Logs and commit messages name sources by hash and change, never by path or content,
since a path's slug comes from the source's first line.
"""

import contextlib
import hashlib
import json
import logging
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from knowr import approvals, personal, changes, secrets
from knowr.files import FileError, check
from knowr.git import GitError
from knowr.instance import Space
from knowr.words import plural

log = logging.getLogger("knowr.intake")

MAX_SOURCE_BYTES = 1_000_000
MAX_NOTE = 2000
EXTENSIONS = {"text/markdown": "md", "text/plain": "txt"}
CHANNELS = ("mcp", "api", "cli", "ui", "vacuum", "lint", "share", "defrag", "check")
OWN_CHANNELS = ("lint", "defrag", "check")
"""The channels of sources knowr writes itself."""
SLUG_LENGTH = 40


@dataclass(frozen=True)
class Problem:
    """Why a source was rejected: a secret's rule and where it is, never its value."""

    rule: str
    line: int | None
    field: str


class SourceRejected(Exception):
    """A source knowr refused. Nothing was stored."""

    def __init__(self, reason: str, message: str, problems: tuple[Problem, ...] = ()):
        self.reason = reason
        self.problems = problems
        super().__init__(message)


def tell(
    space: Space,
    text: str,
    *,
    channel: str,
    client: str | None = None,
    sent_by: Mapping[str, str] | None = None,
    note: str | None = None,
    media_type: str = "text/markdown",
    origin: Mapping | None = None,
    now: datetime | None = None,
    refers: Sequence[str] = (),
    confirm_personal_data: bool = False,
    sets_rules: bool = False,
) -> dict:
    """Stores a source on a new change branch and returns a receipt; returns the earlier receipt for a duplicate.
    sent_by has the IDs of the user and the client that sent it. refers names raw sources on main that its worksheet shows beside it. Text that looks like personal data is kept,
    redacted, or refused until the sender confirms it, as the space's personal_data settings say; lint sources quote
    claims already in the space and aren't checked. A defrag's source is never a duplicate, since it looks at what's
    there now. With sets_rules, what it says can be a standing rule, so it's no duplicate of a source that can't set one."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    text, note, marks = (text, note, {}) if channel in OWN_CHANNELS else _personal(space, text, note, confirm_personal_data, can_ask=channel != "vacuum")
    data = _check(text, media_type, note)
    _scan(space, text, note)

    checksum = hashlib.sha256(data).hexdigest()
    received = _received(now)
    repo = space.repo
    with repo.write_lock():
        stored = changes.stored_sources(repo)
        earlier = None if channel in ("defrag", "check") else _find(repo, stored, checksum, sets_rules)
        if earlier is not None:
            receipt = _receipt(repo, earlier)
            log.info("tell: source sha256:%s is already in space %s (%s)", checksum[:12], space.name, receipt["status"])
            return receipt
        base = repo.resolve(changes.MAIN)
        if base is None:
            raise RuntimeError(f"space {space.name} has no main branch")
        path = source_path(text, checksum, received, origin, EXTENSIONS[media_type], {item.path for item in stored})
        envelope = _envelope(space, checksum, media_type, received, channel, client, sent_by, note, origin, refers, marks, sets_rules)
        change = changes.new_id(repo)
        message = f"knowr: add source\n\nKnowr-Change: {change}\nKnowr-Source: sha256:{checksum}\n"
        files = {path: data, changes.envelope_path(path): (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()}
        changes.start(repo, change, base, files, message, received.isoformat())
        queued = changes.queued(repo)
    log.info("tell: stored source sha256:%s in space %s as change %s", checksum[:12], space.name, change)
    return {"schema": "knowr.receipt/0", "source": path, "change": change, "status": "queued", "queued": queued}


@dataclass(frozen=True)
class Item:
    """One source of a batch."""

    text: str
    media_type: str = "text/markdown"
    note: str | None = None
    origin: Mapping | None = None


DECLINED = "a person rejected this already, so nothing was stored"
"""What a source is refused with that a person rejected before."""


def tell_batch(
    space: Space,
    items: Sequence[Item],
    *,
    channel: str,
    budget: int,
    client: str | None = None,
    sent_by: Mapping[str, str] | None = None,
    now: datetime | None = None,
    gone: Collection[str] = (),
    newest: Mapping[tuple[str, str], str] | None = None,
    rule_presets: Collection[str] = (),
    declined: Collection[str] = (),
) -> dict:
    """Stores several sources as changes of at most `budget` tokens each, checking each source on its own. Records
    of deleted files go in changes of their own. gone names stored sources whose files are gone; one with the same
    text as a new source doesn't make it a duplicate. newest names each collected file's newest source, by preset and
    path: a file with one is a duplicate only of that one, so text that comes back is stored again. A file that a person
    writes is never a duplicate of another file. rule_presets has the presets whose files can set rules; those that a
    person writes always can. declined has the SHA-256 of each text that a person rejected, which is refused.
    Checks run in order: size, duplicates, then secrets, so a source stored before isn't scanned again.
    A rejected source is reported and the others are stored. Returns one result per item, in order.
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    batch = _Batch(space, list(items), _received(now), channel, client, sent_by)
    batch.check(gone, newest or {}, rule_presets, declined)
    created, queued = batch.store(budget)
    results = batch.answers(queued)
    counts = Counter(result["status"] for result in results)
    log.info(
        "tell_batch: space %s, %d stored in changes %s, %d duplicates, %d rejected",
        space.name, counts["stored"], ", ".join(created) or "none", counts["duplicate"], counts["rejected"],
    )  # fmt: skip
    return {"schema": "knowr.batch/0", "changes": created, "results": results, "queued": queued}


def _received(now: datetime | None) -> datetime:
    received = (now or datetime.now().astimezone()).replace(microsecond=0)
    if received.tzinfo is None:
        raise ValueError("now must include a time zone")
    return received


@dataclass
class _New:
    """A source of a batch that passed its checks, to store."""

    position: int
    data: bytes
    checksum: str
    envelope: dict
    path: str = ""


class _Batch:
    """The sources of a batch, and what becomes of each, by its place among them."""

    def __init__(self, space: Space, items: list[Item], received: datetime, channel: str, client: str | None, sent_by: Mapping[str, str] | None):
        self.space, self.repo, self.items, self.received = space, space.repo, items, received
        self.channel, self.client, self.sent_by = channel, client, sent_by
        self.results: list[dict | None] = [None] * len(items)
        self.repeats: dict[int, int] = {}
        """The items that say the same as an earlier one of the batch, with that one."""
        self.first: dict[tuple[str, bool], int] = {}
        """The first item with each text, by its hash and whether it can set rules."""
        self.new: list[_New] = []

    def check(self, gone: Collection[str], newest: Mapping[tuple[str, str], str], rule_presets: Collection[str], declined: Collection[str]) -> None:
        """Checks each item, without the space's lock. The options are tell_batch's."""
        everything = changes.stored_sources(self.repo)
        self.seen = {item.path: item for item in everything}
        """The sources that were stored by then, by path."""
        stored = [item for item in everything if item.path not in gone]
        labels = approvals.user_files(self.space.approvals)
        for position, item in enumerate(self.items):
            origin = item.origin or {}
            place = (origin.get("preset"), origin.get("path"))
            own = None
            if place in newest:
                own = [self.seen[newest[place]]] if newest[place] in self.seen else []
            elif origin.get("label") in labels:
                own = []
            sets_rules = bool(origin) and (origin.get("label") in labels or origin.get("preset") in rule_presets)
            try:
                self._check(position, stored, own, sets_rules, declined)
            except SourceRejected as error:
                self.results[position] = _rejection(error)

    def _check(self, position: int, stored: list[changes.StoredSource], own: list[changes.StoredSource] | None, sets_rules: bool, declined: Collection[str]) -> None:
        """Checks an item. It can be a duplicate of any stored source or of an earlier item, or with own, of only those."""
        item = self.items[position]
        text, note, marks = _personal(self.space, item.text, item.note, False, can_ask=False)
        item = self.items[position] = Item(text, item.media_type, note, item.origin)
        data = _check(item.text, item.media_type, item.note)
        checksum = hashlib.sha256(data).hexdigest()
        if checksum in declined:
            raise SourceRejected("declined", DECLINED)
        if own is None:
            first = self.first.setdefault((checksum, sets_rules), position)
            if first != position:
                self.repeats[position] = first
                return
        with contextlib.suppress(GitError, StopIteration):  # a change that closed meanwhile; it's checked again under the lock
            if (earlier := _find(self.repo, stored, checksum, sets_rules) if own is None else _find(self.repo, own, checksum)) is not None:
                self.results[position] = {"status": "duplicate", "receipt": _receipt(self.repo, earlier)}
                return
        envelope = _envelope(self.space, checksum, item.media_type, self.received, self.channel, self.client, self.sent_by, item.note, item.origin, marks=marks, sets_rules=sets_rules)
        _scan(self.space, item.text, item.note)
        self.new.append(_New(position, data, checksum, envelope))

    def store(self, budget: int) -> tuple[list[str], int]:
        """Stores what passed, in changes of at most budget tokens each. Returns the changes, and how many are queued."""
        with self.repo.write_lock():
            writing = self._to_write()
            base = self.repo.resolve(changes.MAIN) if writing else None
            if writing and base is None:
                raise RuntimeError(f"space {self.space.name} has no main branch")
            deletions = [new for new in writing if (new.envelope.get("origin") or {}).get("deleted") is True]
            others = [new for new in writing if new not in deletions]
            created = [self._start(base, group) for group in _groups(others, budget) + _groups(deletions, budget)]
            return created, changes.queued(self.repo)

    def _to_write(self) -> list[_New]:
        """What passed, each with its path, less what was stored since it was checked."""
        stored = changes.stored_sources(self.repo)
        taken = {item.path for item in stored}
        since = [item for item in stored if item.path not in self.seen]
        writing = []
        for new in self.new:
            if (earlier := _find(self.repo, since, new.checksum, approvals.sets_rules(new.envelope))) is not None:
                self.results[new.position] = {"status": "duplicate", "receipt": _receipt(self.repo, earlier)}
                continue
            item = self.items[new.position]
            new.path = source_path(item.text, new.checksum, self.received, item.origin, EXTENSIONS[item.media_type], taken)
            taken.add(new.path)
            writing.append(new)
        return writing

    def _start(self, base: str, group: list[_New]) -> str:
        """Starts a change with a group of sources, and returns its ID."""
        change = changes.new_id(self.repo)
        files, trailers = {}, ""
        for new in group:
            files[new.path] = new.data
            files[changes.envelope_path(new.path)] = (json.dumps(new.envelope, indent=2, ensure_ascii=False) + "\n").encode()
            trailers += f"Knowr-Source: sha256:{new.checksum}\n"
            self.results[new.position] = {"status": "stored", "receipt": {"schema": "knowr.receipt/0", "source": new.path, "change": change, "status": "queued"}}
        message = f"knowr: add {plural(len(group), 'source')}\n\nKnowr-Change: {change}\n{trailers}"
        changes.start(self.repo, change, base, files, message, self.received.isoformat())
        return change

    def answers(self, queued: int) -> list[dict]:
        """What became of each item, with how many changes are queued now in each receipt."""
        for position, first in self.repeats.items():
            result = self.results[first]
            self.results[position] = {"status": "duplicate", "receipt": result["receipt"]} if "receipt" in result else result
        for result in self.results:
            if "receipt" in result:
                result["receipt"]["queued"] = queued
        return self.results


def _groups(writing: list[_New], budget: int) -> list[list[_New]]:
    """Splits sources, in order, into groups of at most `budget` tokens; a source larger than that goes alone."""
    groups: list[list[_New]] = []
    size = 0
    for new in writing:
        tokens = math.ceil(len(new.data) / 4)
        if groups and size + tokens <= budget:
            groups[-1].append(new)
            size += tokens
        else:
            groups.append([new])
            size = tokens
    return groups


def _rejection(error: SourceRejected) -> dict:
    problems = [{"rule": problem.rule, "line": problem.line, "field": problem.field} for problem in error.problems]
    return {"status": "rejected", "reason": error.reason, "error": str(error), "problems": problems}


def _check(text: str, media_type: str, note: str | None) -> bytes:
    """Checks a source's media type, text, size, and note; returns its UTF-8 bytes."""
    if media_type not in EXTENSIONS:
        raise SourceRejected("media-type", f"the media type must be one of {', '.join(EXTENSIONS)}")
    data = _encode(text, "source")
    if not text.strip():
        raise SourceRejected("empty", "the source is empty")
    if len(data) > MAX_SOURCE_BYTES:
        raise SourceRejected("too-large", f"the source is {len(data):,} bytes; the limit is {MAX_SOURCE_BYTES:,}")
    if note is not None:
        _encode(note, "note")
        if len(note) > MAX_NOTE:
            raise SourceRejected("too-large", f"the note is {len(note):,} characters; the limit is {MAX_NOTE:,}")
    return data


def _envelope(
    space: Space, checksum: str, media_type: str, received: datetime, channel: str, client, sent_by, note, origin, refers: Sequence[str] = (), marks: Mapping | None = None, sets_rules: bool = False
) -> dict:
    """The envelope stored beside a source; an origin that doesn't fit the schema rejects the source."""
    envelope = {
        "schema": "knowr.envelope/0",
        "sha256": checksum,
        "media_type": media_type,
        "received_at": received.isoformat(),
        "channel": channel,
        "client": client[:200] if client else None,
        "token": None,
        "trust": space.config["channels"].get(channel, "agent"),
        "note": note,
        "origin": dict(origin) if origin is not None else None,
        **(sent_by or {}),
    }
    if refers:
        envelope["refers"] = list(refers)
    if marks:
        envelope["personal_data"] = dict(marks)
    if sets_rules or channel == "vacuum":
        envelope["sets_rules"] = sets_rules
    try:
        return check(
            envelope,
            "envelope",
            "envelope",
        )
    except FileError as error:
        if origin is None:
            raise
        raise SourceRejected("origin", f"the origin doesn't fit the envelope schema ({error.message})") from None


def slug(source: str) -> str:
    """Lowercase a-z, 0-9, and dashes, at most 40 characters."""
    plain = unicodedata.normalize("NFKD", source).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:SLUG_LENGTH].rstrip("-") or "source"


def _encode(text: str, field: str) -> bytes:
    if "\0" in text:
        raise SourceRejected("not-text", f"the {field} contains a NUL character, so it isn't text")
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise SourceRejected("not-text", f"the {field} isn't valid Unicode text") from None


def _personal(space: Space, text: str, note: str | None, confirmed: bool, can_ask: bool) -> tuple[str, str | None, dict[str, list[str]]]:
    """Applies the space's personal_data settings to a source and its note: returns them as they're to be stored,
    and the kinds redacted and confirmed. A kind in approve mode refuses the source unless the sender confirmed it;
    with nobody to ask, it's redacted."""
    settings = space.approvals.get("personal_data") or {}
    allow = settings.get("allow") or []
    marks: dict[str, set[str]] = {"redacted": set(), "confirmed": set()}
    asking: list[Problem] = []
    kept: list[str | None] = []
    for field, value in (("source", text), ("note", note)):
        if not value:
            kept.append(value)
            continue
        hits = personal.find(value, allow)
        hidden = []
        for hit in hits:
            chosen = personal.mode(settings, hit.kind)
            if chosen == "approve" and confirmed:
                marks["confirmed"].add(hit.kind)
            elif chosen == "approve" and can_ask:
                asking.append(Problem(hit.kind, hit.line if field == "source" else None, field))
            elif chosen in ("approve", "redact"):
                hidden.append(hit)
                marks["redacted"].add(hit.kind)
        kept.append(personal.redact(value, hidden) if hidden else value)
    if asking:
        where = ", ".join(f"{personal.KINDS[p.rule]} on line {p.line}" if p.line else f"{personal.KINDS[p.rule]} in the note" for p in asking)
        log.info("tell: refused a source in space %s until its sender confirms personal data (%s)", space.name, where)
        message = (
            f"the source looks like it holds personal data ({where}), and this space asks first, so nothing was stored. "
            "If the person it's about agrees to share it here, send it again with confirm_personal_data; otherwise send it without."
        )
        raise SourceRejected("personal_data", message, tuple(asking))
    order = list(personal.KINDS)
    found = {name: sorted(kinds, key=order.index) for name, kinds in marks.items() if kinds}
    if found.get("redacted"):
        log.info("tell: redacted personal data in space %s (%s)", space.name, ", ".join(found["redacted"]))
    return kept[0] or "", kept[1], found


def _scan(space: Space, text: str, note: str | None) -> None:
    if space.cache is None:
        raise RuntimeError("the space has no cache folder for the secret scanner")
    extra = space.secret_rules
    scanner = secrets.scanner(space.cache, extra["rules"], extra["allow"])
    try:
        problems = [Problem(found.rule, found.line, "source") for found in scanner.scan(text)]
        if note:
            problems += [Problem(found.rule, None, "note") for found in scanner.scan(note)]
    except secrets.ScanError:
        log.warning("tell: rejected a source in space %s: the secret scan didn't finish", space.name)
        raise SourceRejected("scan-failed", "the secret scan didn't finish, so nothing was stored") from None
    if problems:
        where = ", ".join(f"{p.rule} on line {p.line}" if p.line else f"{p.rule} in the note" for p in problems)
        log.info("tell: rejected a source in space %s: possible secrets (%s)", space.name, where)
        message = (
            f"the source looks like it contains a secret ({where}), so nothing was stored. "
            "Send it again without the secret; to record where a secret is kept, describe the place, not the value."
        )
        raise SourceRejected("secret", message, tuple(problems))


def _find(repo, stored: list[changes.StoredSource], checksum: str, sets_rules: bool = False) -> changes.StoredSource | None:
    """The stored source with this SHA-256, using the hash in its name to skip the rest. With sets_rules, only one that
    can set rules."""
    for item in stored:
        hex_part = PurePosixPath(item.path).stem.rsplit("-", 1)[-1]
        if len(hex_part) >= 8 and checksum.startswith(hex_part):
            envelope = json.loads(repo.show(item.ref, changes.envelope_path(item.path)))
            if checksum in (envelope.get("sha256"), envelope.get("redacted_from")) and (not sets_rules or approvals.sets_rules(envelope)):
                return item
    return None


def _receipt(repo, item: changes.StoredSource) -> dict:
    open_changes = changes.open_changes(repo)
    if item.ref == changes.MAIN:
        change, status = changes.applied_from(repo, item.path), "applied"
    else:
        change = item.change
        status = next(entry.status for entry in open_changes if entry.id == change)
    queued = sum(1 for entry in open_changes if entry.status == "queued")
    return {"schema": "knowr.receipt/0", "source": item.path, "change": change, "status": status, "queued": queued}


def source_path(text: str, checksum: str, received: datetime, origin: Mapping | None, extension: str, taken: set[str]) -> str:
    if origin is not None:
        source = PurePosixPath(str(origin.get("path", ""))).stem
    else:
        source = next((line for line in text.splitlines() if line.strip()), "")
    day = received.date().isoformat()
    folder = f"raw/{received:%Y}/{received:%m}"
    length = 8
    while True:
        path = f"{folder}/{day}-{slug(source)}-{checksum[:length]}.{extension}"
        if path not in taken:
            return path
        length += 1
