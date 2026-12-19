"""Intake: checks an input, then stores it byte for byte, with its envelope, on a new proposal branch.

Checks run in order: size, secrets, then duplicates. A rejected input stores nothing.
Logs and commit messages name inputs by hash and proposal, never by path or content,
since a path's slug comes from the input's first line.
"""

import hashlib
import json
import logging
import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from knowr import personal, proposals, secrets
from knowr.files import FileError, check
from knowr.instance import Space

log = logging.getLogger("knowr.intake")

MAX_INPUT_BYTES = 1_000_000
MAX_NOTE = 2000
EXTENSIONS = {"text/markdown": "md", "text/plain": "txt"}
CHANNELS = ("mcp", "http", "cli", "vacuum", "lint", "share")
SLUG_LENGTH = 40


@dataclass(frozen=True)
class Problem:
    """Why an input was rejected: a secret's rule and where it is, never its value."""

    rule: str
    line: int | None
    field: str


class InputRejected(Exception):
    """An input knowr refused. Nothing was stored."""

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
    token: str | None = None,
    note: str | None = None,
    media_type: str = "text/markdown",
    origin: Mapping | None = None,
    now: datetime | None = None,
    refers: Sequence[str] = (),
    confirm_personal_data: bool = False,
) -> dict:
    """Stores an input on a new proposal branch and returns a receipt; returns the earlier receipt for a duplicate.
    refers names raw inputs on main that its worksheet shows beside it. Text that looks like personal data is kept,
    redacted, or refused until the sender confirms it, as the space's personal_data settings say; lint inputs quote
    claims already in the space and aren't checked."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    text, note, marks = (text, note, {}) if channel == "lint" else _personal(space, text, note, confirm_personal_data, can_ask=channel != "vacuum")
    data = _check(text, media_type, note)
    _scan(space, text, note)

    digest = hashlib.sha256(data).hexdigest()
    received = (now or datetime.now().astimezone()).replace(microsecond=0)
    if received.tzinfo is None:
        raise ValueError("now must include a time zone")
    repo = space.repo
    with repo.write_lock():
        stored = proposals.stored_inputs(repo)
        earlier = _find(repo, stored, digest)
        if earlier is not None:
            receipt = _receipt(repo, earlier)
            log.info("tell: input sha256:%s is already in space %s (%s)", digest[:12], space.name, receipt["status"])
            return receipt
        base = repo.resolve(proposals.MAIN)
        if base is None:
            raise RuntimeError(f"space {space.name} has no main branch")
        path = input_path(text, digest, received, origin, EXTENSIONS[media_type], {item.path for item in stored})
        envelope = _envelope(space, digest, media_type, received, channel, client, token, note, origin, refers, marks)
        proposal = proposals.new_id(repo)
        message = f"knowr: add input\n\nKnowr-Proposal: {proposal}\nKnowr-Input: sha256:{digest}\n"
        files = {path: data, _envelope_path(path): (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()}
        repo.commit_files(proposals.PENDING_PREFIX.removeprefix("refs/heads/") + proposal, base, files, message, received.isoformat())
        pending = sum(1 for item in proposals.open_proposals(repo) if item.status == "pending")
    log.info("tell: stored input sha256:%s in space %s as proposal %s", digest[:12], space.name, proposal)
    return {"schema": "knowr.receipt/0", "input": path, "proposal": proposal, "status": "pending", "pending": pending}


@dataclass(frozen=True)
class Item:
    """One input of a batch."""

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
    token: str | None = None,
    now: datetime | None = None,
) -> dict:
    """Stores several inputs as proposals of at most `budget` tokens each, checking each input on its own. Records
    of deleted files go in proposals of their own.

    Checks run in order: size, duplicates, then secrets, so an input stored before isn't scanned again.
    A rejected input is reported and the others are stored. Returns one result per item, in order.
    """
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
    received = (now or datetime.now().astimezone()).replace(microsecond=0)
    if received.tzinfo is None:
        raise ValueError("now must include a time zone")
    items = list(items)
    results: list[dict | None] = [None] * len(items)
    repeats: dict[int, int] = {}
    first: dict[str, int] = {}
    fresh: list[tuple[int, bytes, str, dict]] = []
    repo = space.repo
    stored = proposals.stored_inputs(repo)
    for position, item in enumerate(items):
        try:
            text, note, marks = _personal(space, item.text, item.note, False, can_ask=False)
            item = items[position] = Item(text, item.media_type, note, item.origin)
            data = _check(item.text, item.media_type, item.note)
            digest = hashlib.sha256(data).hexdigest()
            if digest in first:
                repeats[position] = first[digest]
                continue
            first[digest] = position
            earlier = _find(repo, stored, digest)
            if earlier is not None:
                results[position] = {"status": "duplicate", "receipt": _receipt(repo, earlier)}
                continue
            envelope = _envelope(space, digest, item.media_type, received, channel, client, token, item.note, item.origin, marks=marks)
            _scan(space, item.text, item.note)
        except InputRejected as error:
            results[position] = _rejection(error)
            continue
        fresh.append((position, data, digest, envelope))

    created = []
    with repo.write_lock():
        stored = proposals.stored_inputs(repo)
        taken = {item.path for item in stored}
        writing = []
        for position, data, digest, envelope in fresh:
            earlier = _find(repo, stored, digest)
            if earlier is not None:
                results[position] = {"status": "duplicate", "receipt": _receipt(repo, earlier)}
                continue
            item = items[position]
            path = input_path(item.text, digest, received, item.origin, EXTENSIONS[item.media_type], taken)
            taken.add(path)
            writing.append((position, path, data, digest, envelope))
        base = repo.resolve(proposals.MAIN) if writing else None
        if writing and base is None:
            raise RuntimeError(f"space {space.name} has no main branch")
        deletions = [entry for entry in writing if (entry[4].get("origin") or {}).get("deleted") is True]
        others = [entry for entry in writing if entry not in deletions]
        for group in _groups(others, budget) + _groups(deletions, budget):
            proposal = proposals.new_id(repo)
            files = {}
            trailers = ""
            for position, path, data, digest, envelope in group:
                files[path] = data
                files[_envelope_path(path)] = (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()
                trailers += f"Knowr-Input: sha256:{digest}\n"
                results[position] = {"status": "stored", "receipt": {"schema": "knowr.receipt/0", "input": path, "proposal": proposal, "status": "pending"}}
            message = f"knowr: add {_count(len(group))}\n\nKnowr-Proposal: {proposal}\n{trailers}"
            repo.commit_files(proposals.PENDING_PREFIX.removeprefix("refs/heads/") + proposal, base, files, message, received.isoformat())
            created.append(proposal)
        pending = sum(1 for item in proposals.open_proposals(repo) if item.status == "pending")
    for position, original in repeats.items():
        result = results[original]
        results[position] = {"status": "duplicate", "receipt": result["receipt"]} if result and "receipt" in result else result
    for result in results:
        if result and "receipt" in result:
            result["receipt"]["pending"] = pending
    counts = {status: sum(1 for result in results if result and result["status"] == status) for status in ("stored", "duplicate", "rejected")}
    log.info(
        "tell_batch: space %s, %d stored in proposals %s, %d duplicates, %d rejected",
        space.name, counts["stored"], ", ".join(created) or "none", counts["duplicate"], counts["rejected"],
    )  # fmt: skip
    return {"schema": "knowr.batch/0", "proposals": created, "results": results, "pending": pending}


def _groups(writing: list[tuple], budget: int) -> list[list[tuple]]:
    """Splits inputs, in order, into groups of at most `budget` tokens; an input larger than that goes alone."""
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


def _count(number: int) -> str:
    return f"{number} input" if number == 1 else f"{number} inputs"


def _rejection(error: InputRejected) -> dict:
    problems = [{"rule": problem.rule, "line": problem.line, "field": problem.field} for problem in error.problems]
    return {"status": "rejected", "reason": error.reason, "error": str(error), "problems": problems}


def _check(text: str, media_type: str, note: str | None) -> bytes:
    """Checks an input's media type, text, size, and note; returns its UTF-8 bytes."""
    if media_type not in EXTENSIONS:
        raise InputRejected("media-type", f"the media type must be one of {', '.join(EXTENSIONS)}")
    data = _encode(text, "input")
    if not text.strip():
        raise InputRejected("empty", "the input is empty")
    if len(data) > MAX_INPUT_BYTES:
        raise InputRejected("too-large", f"the input is {len(data):,} bytes; the limit is {MAX_INPUT_BYTES:,}")
    if note is not None:
        _encode(note, "note")
        if len(note) > MAX_NOTE:
            raise InputRejected("too-large", f"the note is {len(note):,} characters; the limit is {MAX_NOTE:,}")
    return data


def _envelope(
    space: Space, digest: str, media_type: str, received: datetime, channel: str, client, token, note, origin, refers: Sequence[str] = (), marks: Mapping | None = None
) -> dict:
    """The envelope stored beside an input; an origin that doesn't fit the schema rejects the input."""
    envelope = {
        "schema": "knowr.envelope/0",
        "sha256": digest,
        "media_type": media_type,
        "received_at": received.isoformat(),
        "channel": channel,
        "client": client[:200] if client else None,
        "token": token,
        "trust": space.config["channels"][channel],
        "note": note,
        "origin": dict(origin) if origin is not None else None,
    }
    if refers:
        envelope["refers"] = list(refers)
    if marks:
        envelope["personal_data"] = dict(marks)
    try:
        return check(
            envelope,
            "envelope",
            "envelope",
        )
    except FileError as error:
        if origin is None:
            raise
        raise InputRejected("origin", f"the origin doesn't fit the envelope schema ({error.message})") from None


def slug(source: str) -> str:
    """Lowercase a-z, 0-9, and dashes, at most 40 characters."""
    plain = unicodedata.normalize("NFKD", source).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:SLUG_LENGTH].rstrip("-") or "input"


def _encode(text: str, field: str) -> bytes:
    if "\0" in text:
        raise InputRejected("not-text", f"the {field} contains a NUL character, so it isn't text")
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise InputRejected("not-text", f"the {field} isn't valid Unicode text") from None


def _personal(space: Space, text: str, note: str | None, confirmed: bool, can_ask: bool) -> tuple[str, str | None, dict[str, list[str]]]:
    """Applies the space's personal_data settings to an input and its note: returns them as they're to be stored,
    and the kinds redacted and confirmed. A kind in approve mode refuses the input unless the sender confirmed it;
    with nobody to ask, it's redacted."""
    settings = space.policy.get("personal_data") or {}
    allow = settings.get("allow") or []
    marks: dict[str, set[str]] = {"redacted": set(), "confirmed": set()}
    asking: list[Problem] = []
    kept: list[str | None] = []
    for field, value in (("input", text), ("note", note)):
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
                asking.append(Problem(hit.kind, hit.line if field == "input" else None, field))
            elif chosen in ("approve", "redact"):
                hidden.append(hit)
                marks["redacted"].add(hit.kind)
        kept.append(personal.redact(value, hidden) if hidden else value)
    if asking:
        where = ", ".join(f"{personal.KINDS[p.rule]} on line {p.line}" if p.line else f"{personal.KINDS[p.rule]} in the note" for p in asking)
        log.info("tell: refused an input in space %s until its sender confirms personal data (%s)", space.name, where)
        message = (
            f"the input looks like it holds personal data ({where}), and this space asks first, so nothing was stored. "
            "If the person it's about agrees to share it here, send it again with confirm_personal_data; otherwise send it without."
        )
        raise InputRejected("personal_data", message, tuple(asking))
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
        problems = [Problem(found.rule, found.line, "input") for found in scanner.scan(text)]
        if note:
            problems += [Problem(found.rule, None, "note") for found in scanner.scan(note)]
    except secrets.ScanError:
        log.warning("tell: rejected an input in space %s: the secret scan didn't finish", space.name)
        raise InputRejected("scan-failed", "the secret scan didn't finish, so nothing was stored") from None
    if problems:
        where = ", ".join(f"{p.rule} on line {p.line}" if p.line else f"{p.rule} in the note" for p in problems)
        log.info("tell: rejected an input in space %s: possible secrets (%s)", space.name, where)
        message = (
            f"the input looks like it contains a secret ({where}), so nothing was stored. "
            "Send it again without the secret; to record where a secret is kept, describe the place, not the value."
        )
        raise InputRejected("secret", message, tuple(problems))


def _find(repo, stored: list[proposals.StoredInput], digest: str) -> proposals.StoredInput | None:
    """The stored input with this SHA-256, using the hash in its name to skip the rest."""
    for item in stored:
        hex_part = PurePosixPath(item.path).stem.rsplit("-", 1)[-1]
        if len(hex_part) >= 8 and digest.startswith(hex_part):
            envelope = json.loads(repo.show(item.ref, _envelope_path(item.path)))
            if digest in (envelope.get("sha256"), envelope.get("redacted_from")):
                return item
    return None


def _receipt(repo, item: proposals.StoredInput) -> dict:
    open_proposals = proposals.open_proposals(repo)
    if item.ref == proposals.MAIN:
        proposal, status = proposals.merged_from(repo, item.path), "merged"
    else:
        proposal = item.proposal
        status = next(entry.status for entry in open_proposals if entry.id == proposal)
    pending = sum(1 for entry in open_proposals if entry.status == "pending")
    return {"schema": "knowr.receipt/0", "input": item.path, "proposal": proposal, "status": status, "pending": pending}


def input_path(text: str, digest: str, received: datetime, origin: Mapping | None, extension: str, taken: set[str]) -> str:
    if origin is not None:
        source = PurePosixPath(str(origin.get("path", ""))).stem
    else:
        source = next((line for line in text.splitlines() if line.strip()), "")
    day = received.date().isoformat()
    folder = f"raw/{received:%Y}/{received:%m}"
    length = 8
    while True:
        path = f"{folder}/{day}-{slug(source)}-{digest[:length]}.{extension}"
        if path not in taken:
            return path
        length += 1


def _envelope_path(path: str) -> str:
    return str(PurePosixPath(path).with_suffix(".json"))
