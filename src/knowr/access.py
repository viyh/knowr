"""The access log: a record of each operation, as a line of JSON in a file for each UTC day. It says who asked for what,
how it went, and which claims, pages, sources, and changes it touched, never what a question, an answer, or a source
says. The debug log, while it's on, keeps the text behind a record under the same ID.

What Home and Health show about recent use is read from the access log."""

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

import duckdb

from knowr import __version__
from knowr.instance import seconds

log = logging.getLogger("knowr.access")

VERSION = 1
TYPES = {
    **dict.fromkeys(("ask", "view"), "read"),
    **dict.fromkeys(("tell", "vacuum", "distill"), "write"),
    **dict.fromkeys(("approve", "reject", "redo", "undo", "recheck", "apply", "settle", "archive", "unarchive", "erase", "keywords"), "review"),
    **dict.fromkeys(("check", "defrag", "clean", "lint", "rebuild", "reindex"), "upkeep"),
    **dict.fromkeys(("start", "stop", "connect", "disconnect", "sign-in", "pause", "resume", "restart", "retry", "settings", "model", "space", "token", "member"), "admin"),
}
"""Every action, with its type."""
AGENTS = ("claude-code", "codex", "agy", "copilot")
"""How the names of the agents knowr knows start; each is recorded by this name."""
INTERFACES = {"knowr-mcp": "mcp", "knowr-hook": "hook", "knowr-cli": "cli", "knowr-ui": "web", "knowr-vacuum": "internal", "knowr-distill": "internal"}
"""What the last program in a User-Agent says about how a request came; any other is api."""
REASONS = {400: "invalid", 401: "unauthorized", 403: "forbidden", 404: "not-found", 405: "invalid", 409: "conflict", 413: "too-large", 415: "invalid", 422: "invalid"}
PRODUCT = re.compile(r"([!#$%&'*+.^_`|~0-9A-Za-z-]+)(?:/([!#$%&'*+.^_`|~0-9A-Za-z-]+))?")
SESSION = re.compile(r"[A-Za-z0-9._:-]{1,64}")
REASON = re.compile(r"[a-z][a-z0-9-]{0,39}")
MAX_NAME = 64
MAX_PERSON = 200
RECENT_DAYS = 7
"""The days, today included, that recent() covers."""
COLUMNS = {
    "time": "TIMESTAMP", "action": "VARCHAR", "mode": "VARCHAR", "trigger": "VARCHAR", "outcome": "VARCHAR", "status": "BIGINT",
    "space": "VARCHAR", "client": "VARCHAR", "client_version": "VARCHAR", "token": "VARCHAR", "duration_ms": "BIGINT",
    "close": "BOOLEAN", "claims": "VARCHAR[]", "pages": "VARCHAR[]", "sources": "VARCHAR[]",
}  # fmt: skip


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
    client: str = "unknown"
    client_version: str | None = None
    interface: str = "api"
    session: str | None = None
    token: str | None = None
    person: str | None = None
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

    def line(self) -> dict:
        """The access record, as it's written."""
        found: dict[str, Any] = {"version": VERSION}
        for item in fields(self):
            if item.name == "text":
                continue
            if item.name == "action":
                found["type"] = TYPES[self.action]
            found[item.name] = getattr(self, item.name)
        found["person"] = self.person and self.person[:MAX_PERSON]
        found["sources"] = [checksum(path) for path in self.sources]
        for name in ("claims", "pages", "sources", "changes", "targets"):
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
        "client": next((agent for agent in AGENTS if name.startswith(agent)), name),
        "client_version": version or None,
        "interface": interface,
        "session": session if session and SESSION.fullmatch(session) else None,
        "trigger": "auto" if interface == "internal" else "call",
    }


def records(action: str, mode: str | None = None) -> Callable:
    """Marks an endpoint as an operation the access log records."""

    def mark(endpoint: Callable) -> Callable:
        endpoint.operation = (action, mode)  # type: ignore[attr-defined]
        return endpoint

    return mark


class Log:
    """Writes the access and debug logs, deletes the files that are too old, and adds up recent use. settings gives the
    logs section of config.yaml, and safe says whether a question, in the space named, holds no secret."""

    def __init__(self, folder: Path, settings: Callable[[], Mapping], safe: Callable[[str | None, str], bool] = lambda space, text: True, now: Callable[[], datetime] = lambda: datetime.now(UTC)):
        self.folder = folder
        self.settings = settings
        self.safe = safe
        self.now = now
        self._unwritten: str | None = None
        self._unread: str | None = None
        self.debugging: str | None = None
        """When the debug log was found to be on, or None while it's off."""
        self._written = 0
        self._recent: tuple[tuple, dict] | None = None
        self._con: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.Lock()
        self._reading = threading.Lock()

    @property
    def problem(self) -> str | None:
        """What kept the last record from being written, or the log from being read."""
        return self._unwritten or self._unread

    # Writing

    def did(self, action: str, mode: str | None = None, *, began: float | None = None, **values: Any) -> None:
        """Records what knowr did on its own; began is the monotonic time it started."""
        took = 0 if began is None else round((time.monotonic() - began) * 1000)
        self.write(Record(action=action, mode=mode, **{"time": stamp(self.now()), "trigger": "auto", "client": "knowr", "client_version": __version__, "interface": "internal", "duration_ms": took, **values}))

    def write(self, record: Record) -> None:
        """Adds a record to the access log, and its text to the debug log if that's on. It never raises: a problem is
        kept for the Health page."""
        try:
            line = record.line()
            debug = self.debug() and self._text(record)
            with self._lock:
                self._append("access", line)
                if debug:
                    self._append("debug", debug)
                self._written += 1
                self._unwritten = None
        except Exception as error:
            if self._unwritten is None:
                log.exception("writing to the logs failed")
            self._unwritten = f"knowr can't write its logs: {error.strerror if isinstance(error, OSError) and error.strerror else error}"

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
        redacted = text.query is not None and not self.safe(record.space, text.query)
        if redacted:
            found["query"] = found["answer"] = None
        return {"version": VERSION, "id": record.id, "time": record.time, **found, "redacted": redacted}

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

    # Reading

    def recent(self) -> dict:
        """What the log says of the last RECENT_DAYS days: what agents got from each space, each token's use, and the
        requests the port refused; and of the last hour, the searches and the files the vacuum sent."""
        now = self.now()
        key = (self._written, int(now.timestamp() // 60))
        with self._reading:
            if self._recent is None or self._recent[0] != key:
                self._recent = (key, self._add_up(now))
            return self._recent[1]

    def _add_up(self, now: datetime) -> dict:
        start = datetime.combine(now.astimezone().date() - timedelta(days=RECENT_DAYS - 1), datetime.min.time()).astimezone()
        con = self._read(start, "recent")
        got = "len(claims) + len(pages) + len(sources) > 0"
        week = con.execute(
            f"""
            SELECT space, count(*) FILTER (trigger = 'session'), count(*) FILTER (trigger = 'session' AND {got}),
                   count(*) FILTER (trigger = 'prompt'), count(*) FILTER (trigger = 'prompt' AND {got}),
                   count(*) FILTER (trigger = 'call' AND close IS NOT NULL), count(*) FILTER (trigger = 'call' AND NOT close)
            FROM recent WHERE action = 'ask' AND outcome = 'ok' AND space IS NOT NULL GROUP BY space
            """
        ).fetchall()
        hour = [_plain(now - timedelta(hours=1))]
        searches, took = _one(con, "SELECT count(*), avg(duration_ms) FROM recent WHERE action = 'ask' AND outcome = 'ok' AND time > ?", hour)
        (vacuumed,) = _one(con, "SELECT coalesce(sum(len(sources)), 0) FROM recent WHERE action = 'vacuum' AND time > ?", hour)
        refused, last = _one(con, "SELECT count(*), max(time) FROM recent WHERE (action = 'sign-in' AND mode = 'token') OR (token IS NOT NULL AND status = 403)", [])
        tokens = con.execute(
            "SELECT token, arg_max(concat_ws(' ', client, client_version), time), max(time), count(*) FROM recent WHERE token IS NOT NULL GROUP BY token ORDER BY 3 DESC, 1"
        ).fetchall()
        names = ("sessions", "with_rules", "prompts", "with_notes", "searches", "nothing_close")
        return {
            "week": {row[0]: dict(zip(names, row[1:], strict=True)) for row in week},
            "searches": {"hour": searches, "average": None if took is None else round(took / 1000, 3)},
            "vacuumed": {"hour": int(vacuumed)},
            "refused": {"count": refused, "last": last and _local(last)},
            "tokens": [{"token": token, "client": client, "last": _local(used), "requests": count} for token, client, used, count in tokens],
        }

    def tokens(self) -> dict[str, str]:
        """When each token was last used, as far back as the log goes."""
        with self._reading:
            con = self._read(None, "used")
            return {token: _local(last) for token, last in con.execute("SELECT token, max(time) FROM used WHERE token IS NOT NULL GROUP BY token").fetchall()}

    def _read(self, start: datetime | None, table: str) -> duckdb.DuckDBPyConnection:
        """Reads the records since start into a table. A line that isn't a record is left out. If a file can't be read,
        the table is empty, and that's a problem for the Health page."""
        if self._con is None:
            self._con = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False, "memory_limit": "256MB", "threads": 2})
            self._con.execute("SET allowed_directories = [?]", [f"{self.folder}/access/"])
            self._con.execute("SET enable_external_access = false")
            self._con.execute("SET lock_configuration = true")
        first = None if start is None else start.astimezone(UTC).date()
        paths = [str(path) for day, path in self.files("access").items() if first is None or day >= first]
        try:
            self._load(table, paths, start)
            self._unread = None
        except duckdb.Error as error:
            if self._unread is None:
                log.exception("reading the access log failed")
            self._unread = f"knowr can't read its logs: {str(error).splitlines()[0]}"
            self._load(table, [], start)
        return self._con

    def _load(self, table: str, paths: list[str], start: datetime | None) -> None:
        assert self._con is not None
        columns = ", ".join(f"{name}: '{kind}'" for name, kind in COLUMNS.items())
        source = f"read_json(?, format = 'newline_delimited', columns = {{{columns}}}, ignore_errors = true)" if paths else f"(SELECT {', '.join(f'NULL::{kind} AS {name}' for name, kind in COLUMNS.items())} LIMIT 0)"
        since = "" if start is None else " WHERE time >= ?"
        self._con.execute(f"CREATE OR REPLACE TEMP TABLE {table} AS SELECT * FROM {source}{since}", [*([paths] if paths else []), *([] if start is None else [_plain(start)])])

    def close(self) -> None:
        with self._reading:
            if self._con is not None:
                self._con.close()
                self._con = None


def _one(con: duckdb.DuckDBPyConnection, sql: str, values: list) -> tuple:
    row = con.execute(sql, values).fetchone()
    assert row is not None
    return row


def _plain(moment: datetime) -> datetime:
    """A moment as the log's time column has it: UTC, without a zone."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def _local(moment: datetime) -> str:
    """A time from the log in knowr's time zone, as the Health page shows times."""
    return moment.replace(tzinfo=UTC).astimezone().isoformat(timespec="seconds")
