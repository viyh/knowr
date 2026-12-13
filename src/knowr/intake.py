"""Intake: checks an input, then stores it byte for byte, with its envelope, on a new proposal branch.

Checks run in order: size, secrets, then duplicates. A rejected input stores nothing.
Logs and commit messages name inputs by hash and proposal, never by path or content,
since a path's slug comes from the input's first line.
"""

import hashlib
import json
import logging
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePosixPath

from knowr import proposals, secrets
from knowr.files import check
from knowr.instance import Space

log = logging.getLogger("knowr.intake")

MAX_INPUT_BYTES = 1_000_000
MAX_NOTE = 2000
EXTENSIONS = {"text/markdown": "md", "text/plain": "txt"}
CHANNELS = ("mcp", "http", "cli", "vacuum")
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
) -> dict:
    """Stores an input on a new proposal branch and returns a receipt; returns the earlier receipt for a duplicate."""
    if channel not in CHANNELS:
        raise ValueError(f"unknown channel {channel!r}")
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
        path = _input_path(text, digest, received, origin, EXTENSIONS[media_type], {item.path for item in stored})
        envelope = check(
            {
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
            },
            "envelope",
            "envelope",
        )
        proposal = proposals.new_id(repo)
        message = f"knowr: add input\n\nKnowr-Proposal: {proposal}\nKnowr-Input: sha256:{digest}\n"
        files = {path: data, _envelope_path(path): (json.dumps(envelope, indent=2, ensure_ascii=False) + "\n").encode()}
        repo.commit_files(proposals.PENDING_PREFIX.removeprefix("refs/heads/") + proposal, base, files, message, received.isoformat())
        pending = sum(1 for item in proposals.open_proposals(repo) if item.status == "pending")
    log.info("tell: stored input sha256:%s in space %s as proposal %s", digest[:12], space.name, proposal)
    return {"schema": "knowr.receipt/0", "input": path, "proposal": proposal, "status": "pending", "pending": pending}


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
            if envelope.get("sha256") == digest:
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


def _input_path(text: str, digest: str, received: datetime, origin: Mapping | None, extension: str, taken: set[str]) -> str:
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
