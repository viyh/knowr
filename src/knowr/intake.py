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
CHANNELS = ("mcp", "http", "cli", "ui", "vacuum", "lint", "share", "defrag", "check")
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
    received = (now or datetime.now().astimezone()).replace(microsecond=0)
    if received.tzinfo is None:
        raise ValueError("now must include a time zone")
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
    rule_tools: Collection[str] = (),
) -> dict:
    """Stores several sources as changes of at most `budget` tokens each, checking each source on its own. Records
    of deleted files go in changes of their own. gone names stored sources whose files are gone; one with the same
    text as a new source doesn't make it a duplicate. newest names each collected file's newest source, by tool and
    path: a file with one is a duplicate only of that one, so text that comes back is stored again. A file that a person
    writes is never a duplicate of another file. rule_tools has the tools whose own files can set rules; those that a
    person writes always can.
    Checks run in order: size, duplicates, then secrets, so a source stored before isn't scanned again.
    A rejected source is reported and the others are stored. Returns one result per item, in order.
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    received = (now or datetime.now().astimezone()).replace(microsecond=0)
    if received.tzinfo is None:
        raise ValueError("now must include a time zone")
    items = list(items)
    results: list[dict | None] = [None] * len(items)
    repeats: dict[int, int] = {}
    first: dict[tuple[str, bool], int] = {}
    fresh: list[tuple[int, bytes, str, dict]] = []
    repo = space.repo
    everything = changes.stored_sources(repo)
    stored = [item for item in everything if item.path not in gone]
    places = {item.path: item for item in everything}
    labels = approvals.your_files(space.approvals)

    def rivals(origin: Mapping | None) -> list[changes.StoredSource] | None:
        """The stored sources that a file can be a duplicate of; None for all of them, and those in this batch."""
        key = (origin.get("tool"), origin.get("path")) if origin else None
        if newest is not None and key in newest:
            return [places[newest[key]]] if newest[key] in places else []
        return [] if origin and origin.get("label") in labels else None

    for position, item in enumerate(items):
        try:
            text, note, marks = _personal(space, item.text, item.note, False, can_ask=False)
            item = items[position] = Item(text, item.media_type, note, item.origin)
            data = _check(item.text, item.media_type, item.note)
            checksum = hashlib.sha256(data).hexdigest()
            among = rivals(item.origin)
            able = bool(item.origin) and (item.origin.get("label") in labels or item.origin.get("tool") in rule_tools)
            if among is None:
                if (checksum, able) in first:
                    repeats[position] = first[checksum, able]
                    continue
                first[checksum, able] = position
            with contextlib.suppress(GitError, StopIteration):  # a change that closed meanwhile; it's checked again under the lock
                if (earlier := _find(repo, stored, checksum, able) if among is None else _find(repo, among, checksum)) is not None:
                    results[position] = {"status": "duplicate", "receipt": _receipt(repo, earlier)}
                    continue
            envelope = _envelope(space, checksum, item.media_type, received, channel, client, sent_by, item.note, item.origin, marks=marks, sets_rules=able)
            _scan(space, item.text, item.note)
        except SourceRejected as error:
            results[position] = _rejection(error)
            continue
        fresh.append((position, data, checksum, envelope))

    created = []
    with repo.write_lock():
        stored = changes.stored_sources(repo)
        taken = {item.path for item in stored}
        stored = [item for item in stored if item.path not in places]
        writing = []
        for position, data, checksum, envelope in fresh:
            earlier = _find(repo, stored, checksum, approvals.sets_rules(envelope))
            if earlier is not None:
                results[position] = {"status": "duplicate", "receipt": _receipt(repo, earlier)}
                continue
            item = items[position]
            path = source_path(item.text, checksum, received, item.origin, EXTENSIONS[item.media_type], taken)
            taken.add(path)
            writing.append((position, path, data, checksum, envelope))
        base = repo.resolve(changes.MAIN) if writing else None
        if writing and base is None:
            raise RuntimeError(f"space {space.name} has no main branch")
        deletions = [entry for entry in writing if (entry[4].get("origin") or {}).get("deleted") is True]
        others = [entry for entry in writing if entry not in deletions]
        for group in _groups(others, budget) + _groups(deletions, budget):
            change = changes.new_id(repo)
            files = {}
            trailers = ""
            for position, path, data, checksum, envelope in group:
                files[path] = data
                files[changes.envelope_path(path)] = (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()
                trailers += f"Knowr-Source: sha256:{checksum}\n"
                results[position] = {"status": "stored", "receipt": {"schema": "knowr.receipt/0", "source": path, "change": change, "status": "queued"}}
            message = f"knowr: add {plural(len(group), 'source')}\n\nKnowr-Change: {change}\n{trailers}"
            changes.start(repo, change, base, files, message, received.isoformat())
            created.append(change)
        queued = changes.queued(repo)
    for position, original in repeats.items():
        result = results[original]
        results[position] = {"status": "duplicate", "receipt": result["receipt"]} if result and "receipt" in result else result
    for result in results:
        if result and "receipt" in result:
            result["receipt"]["queued"] = queued
    counts = {status: sum(1 for result in results if result and result["status"] == status) for status in ("stored", "duplicate", "rejected")}
    log.info(
        "tell_batch: space %s, %d stored in changes %s, %d duplicates, %d rejected",
        space.name, counts["stored"], ", ".join(created) or "none", counts["duplicate"], counts["rejected"],
    )  # fmt: skip
    return {"schema": "knowr.batch/0", "changes": created, "results": results, "queued": queued}


def _groups(writing: list[tuple], budget: int) -> list[list[tuple]]:
    """Splits sources, in order, into groups of at most `budget` tokens; a source larger than that goes alone."""
    groups: list[list[tuple]] = []
    size = 0
    for entry in writing:
        tokens = math.ceil(len(entry[2]) / 4)
        if groups and size + tokens <= budget:
            groups[-1].append(entry)
            size += tokens
        else:
            groups.append([entry])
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
