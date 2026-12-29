"""The access log: a record of each operation, as a line of JSON in a file for each UTC day. It says who asked for what,
how it went, and which claims, pages, sources, and changes it touched, never what a question, an answer, or a source
says. The debug log, while it's on, keeps the text behind a record under the same ID."""

import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields
from datetime import UTC, date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from knowr import __version__
from knowr.callers import Caller
from knowr.instance import Space, seconds

log = logging.getLogger("knowr.access")

VERSIONS = {"access": 2, "debug": 1}
TYPES = {
    **dict.fromkeys(("ask", "view"), "read"),
    **dict.fromkeys(("tell", "vacuum", "distill", "share"), "write"),
    **dict.fromkeys(("approve", "reject", "redo", "undo", "recheck", "apply", "settle", "archive", "unarchive", "erase", "keywords"), "review"),
    **dict.fromkeys(("check", "defrag", "clean", "lint", "rebuild", "reindex"), "upkeep"),
    **dict.fromkeys(("start", "stop", "connect", "disconnect", "sign-in", "sign-out", "pause", "resume", "restart", "read-only", "retry", "settings", "model", "space", "client", "device", "link", "sharing", "user", "password", "token", "member"), "admin"),
}
"""Every action, with its type."""
INTERFACES = {"knowr-mcp": "mcp", "knowr-hook": "hook", "knowr-cli": "cli", "knowr-ui": "ui", "knowr-vacuum": "internal", "knowr-distill": "internal"}
"""What the last program in a User-Agent says about how a request came; any other is api."""
REASONS = {400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not-found", 405: "invalid", 409: "conflict", 413: "too-large", 415: "invalid", 422: "invalid"}
PRODUCT = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+)(?:/([!#$%&'*+.^_`|~0-9A-Za-z-]+))?")
SESSION = re.compile(r"[A-Za-z0-9._:-]{1,64}")
REASON = re.compile(r"[a-z][a-z0-9-]{0,39}")
MAX_NAME = 64
MAX_USER = 200


@dataclass
class Text:
    """What the debug log keeps of an operation."""

    query: str | None = None
    folder: str | None = None
    budget: int | None = None
    min_terms: int | None = None
    as_of: str | None = None
    answer: str | None = None
    error: str | None = None


@dataclass
class Record:
    """One operation. Its fields, but for text, are the access record's, in order."""

    id: str = field(default_factory=lambda: str(uuid.uuid7()))
    time: str = field(default_factory=lambda: stamp(datetime.now(UTC)))
    action: str = ""
    mode: str | None = None
    trigger: str = "call"
    outcome: str = "ok"
    status: int | None = None
    reason: str | None = None
    space: str | None = None
    space_id: str | None = None
    spaces: Iterable[str] = ()
    """The IDs of the spaces it's about, when it's about more than the one that space and space_id name."""
    client: str = "unknown"
    client_version: str | None = None
    client_id: str | None = None
    client_name: str | None = None
    interface: str = "api"
    session: str | None = None
    token: str | None = None
    user: str | None = None
    user_id: str | None = None
    duration_ms: int = 0
    input_chars: int | None = None
    output_chars: int | None = None
    found: int | None = None
    close: bool | None = None
    claims: Iterable[str] = ()
    pages: Iterable[str] = ()
    sources: Iterable[str] = ()
    """Paths of raw sources, recorded by their checksums."""
    changes: Iterable[str | None] = ()
    targets: Iterable[str] = ()
    text: Text = field(default_factory=Text)
    recorded: bool = True
    """Whether the log takes it at all."""

    def line(self) -> dict:
        """The access record, as it's written."""
        found: dict[str, Any] = {"version": VERSIONS["access"]}
        for item in fields(self):
            if item.name in ("text", "recorded"):
                continue
            if item.name == "action":
                found["type"] = TYPES[self.action]
            found[item.name] = getattr(self, item.name)
        found["user"] = self.user and self.user[:MAX_USER]
        found["sources"] = [checksum(path) for path in self.sources]
        found["spaces"] = self.spaces or [self.space_id]
        for name in ("spaces", "claims", "pages", "sources", "changes", "targets"):
            found[name] = [value for value in dict.fromkeys(found[name]) if value]
        return found


def stamp(moment: datetime) -> str:
    """A moment in UTC, with milliseconds."""
    return moment.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def checksum(path: str) -> str:
    """The checksum at the end of a raw source's file name. The rest of the name can quote the source."""
    return PurePosixPath(path).stem.rpartition("-")[2]


def product(name: str, version: str | None = None) -> str:
    """A program's name and version as a User-Agent has them."""
    name = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._")[:MAX_NAME] or "unknown"
    version = re.sub(r"[^A-Za-z0-9.+_-]+", "-", version or "").strip("-")[:MAX_NAME]
    return f"{name}/{version}" if version else name


def caller(user_agent: str | None, session: str | None) -> dict:
    """Who sent a request, by its own word: the first program its User-Agent names, and how it came, by the last."""
    named = [PRODUCT.fullmatch(part) for part in re.sub(r"\([^)]*\)", " ", (user_agent or "")[:1000]).split()]
    programs = [match for match in named if match]
    if not programs:
        return {"client": "unknown", "client_version": None, "interface": "api", "session": None}
    name, _, version = product(programs[0][1], programs[0][2]).partition("/")
    interface = INTERFACES.get(programs[-1][1].lower(), "api")
    if name.startswith("knowr-"):
        version = version or programs[-1][2]
    return {
        "client": name,
        "client_version": version or None,
        "interface": interface,
        "session": session if session and SESSION.fullmatch(session) else None,
        "trigger": "auto" if interface == "internal" else "call",
    }


def sent_by(record: "Record", caller: Caller) -> None:
    """Adds who sent a request: the user, and the client's ID and own name."""
    if caller.user:
        record.user, record.user_id = caller.user.name, caller.user.id
    if caller.client:
        record.client_id, record.client_name = caller.client.id, caller.client.name


def records(action: str, mode: str | None = None) -> Callable:
    """Marks an endpoint as an operation the access log records."""

    def mark(endpoint: Callable) -> Callable:
        endpoint.operation = (action, mode)  # type: ignore[attr-defined]
        return endpoint

    return mark


class Log:
    """Writes the access and debug logs, and deletes the files that are too old. settings gives the
    logs section of config.yaml, and safe says whether a question, in the space named, holds no secret."""

    def __init__(self, folder: Path, settings: Callable[[], Mapping], safe: Callable[[str | None, str], bool] = lambda space, text: True, now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.folder = folder
        self.settings = settings
        self.safe = safe
        self.now = now
        self.debugging: str | None = None
        """When the debug log was found to be on, or None while it's off."""
        self.problem: str | None = None
        """What kept the last record from being written."""
        self.written = 0
        """How many records were written since knowr started."""
        self.changed: str | None = None
        """The ID of the last one that was more than a look at something."""
        self._lock = threading.Lock()

    # Writing

    def did(self, action: str, mode: str | None = None, *, space: Space | None = None, began: float | None = None, **values: Any) -> None:
        """Records what knowr did on its own, in a space if it was in one; began is the monotonic time it started."""
        took = 0 if began is None else round((time.monotonic() - began) * 1000)
        if space:
            values |= {"space": space.name, "space_id": space.id}
        self.write(Record(action=action, mode=mode, **{"time": stamp(self.now()), "trigger": "auto", "client": "knowr", "client_version": __version__, "interface": "internal", "duration_ms": took, **values}))

    def write(self, record: Record) -> None:
        """Adds a record to the access log, and then its text to the debug log if that's on. It never raises: a problem
        with either is kept for the Health page, and one with the debug log takes nothing from the access log."""
        problems = [self._tried(add, record) for add in (self._add, self._add_text)]
        self.problem = next(filter(None, problems), None)

    def _tried(self, add: Callable[[Record], None], record: Record) -> str | None:
        """Adds to a log, and returns what went wrong, if anything did."""
        try:
            add(record)
        except Exception as error:
            if self.problem is None:
                log.exception("writing to the logs failed")
            return f"knowr can't write its logs: {error.strerror if isinstance(error, OSError) and error.strerror else error}"
        return None

    def _add(self, record: Record) -> None:
        line = record.line()
        with self._lock:
            self._append("access", line)
            self.written += 1
            if line["type"] != "read":
                self.changed = line["id"]

    def _add_text(self, record: Record) -> None:
        if self.debug() and (found := self._text(record)):
            with self._lock:
                self._append("debug", found)

    def debug(self) -> bool:
        """Whether the debug log is on."""
        on = bool(self.settings()["debug"])
        if on != (self.debugging is not None):
            self.debugging = stamp(self.now()) if on else None
        return on

    def _text(self, record: Record) -> dict | None:
        """The debug record, or None when there's no text to keep. A question that holds a secret is left out, with its
        answer, which can repeat it."""
        text = record.text
        if text.query is None and text.answer is None and text.error is None:
            return None
        found = {item.name: getattr(text, item.name) for item in fields(text)}
        redacted = text.query is not None and not all(self.safe(space, text.query) for space in record.spaces or [record.space_id])
        if redacted:
            found["query"] = found["answer"] = None
        return {"version": VERSIONS["debug"], "id": record.id, "time": record.time, **found, "redacted": redacted}

    def _append(self, name: str, line: dict) -> None:
        """Adds a line to its day's file, on a line of its own even if the last one was cut short."""
        day = line["time"][:10]
        path = self.folder / name / day[:4] / day[5:7] / f"{day}.jsonl"
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.touch(0o600)
        with open(path, "r+b") as file:
            if file.seek(0, 2):
                file.seek(-1, 2)
                torn = file.read(1) != b"\n"
            else:
                torn = False
            file.write((b"\n" if torn else b"") + json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace") + b"\n")

    # Keeping

    def files(self, name: str) -> dict[date, Path]:
        """A log's files, by day, oldest first."""
        found = {}
        for path in (self.folder / name).glob("*/*/*.jsonl"):
            try:
                found[date.fromisoformat(path.stem)] = path
            except ValueError:
                continue
        return dict(sorted(found.items()))

    def expire(self) -> None:
        """Deletes each file that's older than its log keeps."""
        gone = []
        for name, setting in (("access", "keep"), ("debug", "keep_debug")):
            first = self.now().date() - self._keeps(setting)
            for day, path in self.files(name).items():
                if day < first:
                    path.unlink(missing_ok=True)
                    gone.append(f"{name}/{day}")
                    for folder in (path.parent, path.parent.parent):
                        if not any(folder.iterdir()):
                            folder.rmdir()
        if gone:
            self.did("clean", "logs", targets=gone)

    def _keeps(self, setting: str) -> timedelta:
        return timedelta(seconds=seconds(self.settings()[setting]))

    def debug_until(self) -> str | None:
        """The day the last of the debug log's files goes, or None if there are none."""
        days = list(self.files("debug"))
        return (days[-1] + self._keeps("keep_debug") + timedelta(days=1)).isoformat() if days else None
