"""Reads the access log: what matches a filter, newest first and a page at a time, or counted over time, when each claim,
page, and client was last used, and what Home and Health add up.

A day's file only grows on its day, so each day is added up once and kept. A search reads the newest files first, and
stops at a full page or after MOST_READ, wherever it is."""

import contextlib
import logging
import re
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Any
from uuid import UUID

import duckdb

from knowr.access import Log, stamp

log = logging.getLogger("knowr.activity")

RECENT_DAYS = 7
"""The days, today included, that recent() covers."""
USED_DAYS = 90
"""The days that used() counts over."""
PAGE = 50
MOST = 200
"""How many records find() returns, and the most it can be asked for."""
READ_AT_ONCE = 4 * 1024 * 1024
MOST_READ = 32 * 1024 * 1024
"""About how many bytes find() and count() read in one query, and in all."""
MAX_WORDS = 10
GROWING = 2
"""How many of the newest days can still get records: an operation is written on the day it began."""
CHECK = "(action = 'connect' AND client = 'curl')"
"""SQL for whether a record is a check that a token works, which isn't a use of its client: agents connect as themselves."""
RECENT = "recent"
"""What recent() notes its problems under; a day's are under its file's name."""
AFTER = re.compile(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z)(?:_([0-9a-f-]{36}))?")
"""Where a page of records starts: after a record, by its time and ID, or before a time."""
ACCESS = {
    "version": "BIGINT", "id": "VARCHAR", "time": "TIMESTAMP", "type": "VARCHAR", "action": "VARCHAR", "mode": "VARCHAR", "trigger": "VARCHAR",
    "outcome": "VARCHAR", "status": "BIGINT", "reason": "VARCHAR", "space": "VARCHAR", "space_id": "VARCHAR", "spaces": "VARCHAR[]", "client": "VARCHAR", "client_version": "VARCHAR", "client_id": "VARCHAR", "client_name": "VARCHAR",
    "interface": "VARCHAR", "session": "VARCHAR", "token": "VARCHAR", "user": "VARCHAR", "user_id": "VARCHAR", "duration_ms": "BIGINT", "input_chars": "BIGINT",
    "output_chars": "BIGINT", "found": "BIGINT", "close": "BOOLEAN", "claims": "VARCHAR[]", "pages": "VARCHAR[]", "sources": "VARCHAR[]",
    "changes": "VARCHAR[]", "targets": "VARCHAR[]",
}  # fmt: skip
DEBUG = {
    "version": "BIGINT", "id": "VARCHAR", "time": "TIMESTAMP", "query": "VARCHAR", "folder": "VARCHAR", "budget": "BIGINT", "min_terms": "BIGINT",
    "as_of": "VARCHAR", "answer": "VARCHAR", "error": "VARCHAR", "redacted": "BOOLEAN",
}  # fmt: skip
"""The columns of each log's records, in order."""
SEARCHED = "lower(concat_ws(' ', a.id, client, client_id, client_name, session, token, a.\"user\", user_id, array_to_string(claims, ' '), array_to_string(pages, ' '), array_to_string(sources, ' '), array_to_string(changes, ' '), array_to_string(targets, ' '), query, folder, answer, error))"
"""What a search looks through: the names in an access record, and the text in its debug record."""


class LogError(Exception):
    """A log can't be read."""


@dataclass(frozen=True)
class Filter:
    """Which records to find: from since up to until, with one of the values given for each field, and with every word of
    search somewhere in what they name, or in their text in the debug log. A client or a space is given by its name or its
    ID."""

    since: datetime | None = None
    until: datetime | None = None
    fields: Mapping[str, Sequence[str]] = field(default_factory=dict)
    search: str = ""


class Activity:
    """What the logs say. logged_as gives the ID of the space that each name is for in records from before spaces had
    IDs, which are read as if they had it."""

    def __init__(self, logs: Log, logged_as: Callable[[], Mapping[str, str]] = dict):
        self.logs = logs
        self.logged_as = logged_as
        self._con: duckdb.DuckDBPyConnection | None = None
        self._lock = threading.RLock()
        """Held for a query at a time, so a long search doesn't keep the others waiting."""
        self._recent: tuple[tuple, dict] | None = None
        self._added: dict[date, int] = {}
        """The days in the uses table, each with the size its file had."""
        self._problems: dict[str, str] = {}

    @property
    def problem(self) -> str | None:
        """What keeps recent use from being added up."""
        return next(iter(list(self._problems.values())), None)

    # Finding and counting records

    def find(self, wanted: Filter, after: str | None = None, limit: int = PAGE) -> dict:
        """The newest records that match, at most limit, and next, where to go on from: after the last of them, or where
        reading stopped, or None at the end. after is the next of an earlier answer."""
        found: list[dict] = []
        for matching, values, stop in self._matching(wanted, after):
            rows = self._run(f"SELECT a.* {matching} ORDER BY a.time DESC, a.id DESC LIMIT ?", [*values, limit + 1 - len(found)])
            found += [_record(ACCESS, row) for row in rows]
            if len(found) > limit:
                return {"records": found[:limit], "next": f"{found[limit - 1]['time']}_{found[limit - 1]['id']}"}
            if stop:
                return {"records": found, "next": stop}
        return {"records": found, "next": None}

    def count(self, wanted: Filter, edges: Sequence[datetime], after: str | None = None) -> dict:
        """How many records match from each of some moments up to the next, and next, as find() has it. The moments go from
        the oldest to the newest, and take the place of since and until."""
        if len(edges) < 2 or any(later <= sooner for sooner, later in pairwise(edges)):
            raise ValueError("counting takes two moments or more, from the oldest to the newest")
        plain = [_plain(edge) for edge in edges]
        counts = dict.fromkeys(plain[:-1], 0)
        for matching, values, stop in self._matching(replace(wanted, since=edges[0], until=edges[-1]), after):
            rows = self._run(f"SELECT edge, count(*) FROM (SELECT a.time {matching}) r ASOF JOIN (SELECT unnest(?::TIMESTAMP[]) AS edge) e ON r.time >= e.edge GROUP BY edge", [*values, plain])
            for edge, number in rows:
                counts[edge] += number
            if stop:
                return {"counts": list(counts.values()), "next": stop}
        return {"counts": list(counts.values()), "next": None}

    def _matching(self, wanted: Filter, after: str | None) -> Iterator[tuple[str, list[Any], str | None]]:
        """SQL for the records that match in a few files at a time, newest first, and its values, and where to go on from
        when reading stops after them, or None."""
        start = _start(after)
        words = wanted.search.lower().split()[:MAX_WORDS]
        access, debug = self.logs.files("access"), self.logs.files("debug") if words else {}
        ends = [moment - datetime.resolution for moment in (wanted.until, start and not start[1] and start[0]) if moment]
        ends += [start[0]] if start else []
        first, last = _day(wanted.since) if wanted.since else date.min, min(map(_day, ends), default=date.max)
        days = [day for day in reversed(access) if first <= day <= last]
        read = 0
        for batch in _batches(days, access, debug):
            read += sum(_size(files[day]) for files in (access, debug) for day in batch if day in files)
            stops = read >= MOST_READ and batch[-1] != days[-1]
            yield *self._where([access[day] for day in batch], [debug[day] for day in batch if day in debug], wanted, words, start), stamp(datetime.combine(batch[-1], time(), UTC)) if stops else None

    def _where(self, access: list[Path], debug: list[Path], wanted: Filter, words: list[str], start: tuple[datetime, str] | None) -> tuple[str, list[Any]]:
        """SQL for the records that match in some files, as a, and its values."""
        clauses, values = [], []
        for clause, moment in (("a.time >= ?", wanted.since), ("a.time < ?", wanted.until)):
            if moment:
                clauses.append(clause)
                values.append(_plain(moment))
        if start:
            clauses.append("(a.time, a.id) < (?, ?)")
            values += [_plain(start[0]), start[1]]
        for name, allowed in wanted.fields.items():
            if name not in ACCESS:
                raise ValueError(f"records have no {name}")
            columns = (name, f"{name}_id") if name in ("client", "space") else (name,)
            either = [f'list_contains(?, a."{column}")' for column in columns] + (["list_has_any(?, a.spaces)"] if name == "space" else [])
            clauses.append(f"({' OR '.join(either)})")
            values += [list(allowed)] * len(either)
        clauses += [f"contains({SEARCHED}, ?)"] * len(words)
        records, paths = self._access(access)
        joined = ""
        if words:
            text, more = _source(DEBUG, debug)
            joined = f"LEFT JOIN ({text}) d ON d.id = a.id"
            paths += more
        return f"FROM ({records}) a {joined} WHERE {' AND '.join(clauses) or 'true'}", [*paths, *values, *words]

    def one(self, record: str) -> dict | None:
        """A record by its ID, and its text if the debug log has it, or None if there's no such record."""
        try:
            made = datetime.fromtimestamp((UUID(record).int >> 80) / 1000, UTC)
        except (ValueError, OverflowError):
            return None
        days = {(made + timedelta(seconds=seconds)).date() for seconds in (-1, 1)}
        found = []
        for name, columns in (("access", ACCESS), ("debug", DEBUG)):
            files = [path for day, path in self.logs.files(name).items() if day in days]
            source, paths = self._access(files) if name == "access" else _source(columns, files)
            rows = self._run(f"SELECT * FROM ({source}) WHERE id = ? LIMIT 1", [*paths, record])
            found.append(_record(columns, rows[0]) if rows else None)
        return {"record": found[0], "text": found[1]} if found[0] else None

    # Uses

    def used(self, space: str, kind: str, names: Sequence[str] | None = None) -> dict[str, dict]:
        """When a space's claims or pages were last given to an agent or a person who asked, how many times in USED_DAYS
        days, and to how many sessions as they started. space is its ID, and kind is claim or page. One with none of that
        is left out."""
        first = _day(self.logs.now()) - timedelta(days=USED_DAYS - 1)
        named, values = ("", []) if names is None else ("AND list_contains(?, name)", [list(names)])
        rows = self._uses(
            f"""
            SELECT name, max(last), coalesce(sum(times) FILTER (day >= ?), 0), coalesce(sum(starts) FILTER (day >= ?), 0)
            FROM uses WHERE space = ? AND kind = ? {named} GROUP BY name
            """,
            [first, first, space, kind, *values],
        )
        return {name: {"last": last and _local(last), "times": int(times), "starts": int(starts)} for name, last, times, starts in rows}

    def used_clients(self) -> dict[str, str]:
        """When each client with an ID of its own was last used, as far back as the log goes. A check of its token isn't a use."""
        return {name: _local(last) for name, last in self._uses("SELECT name, max(last) FROM uses WHERE kind = 'client' AND starts_with(name, 'c_') GROUP BY name HAVING max(last) IS NOT NULL")}

    def clients(self) -> list[dict]:
        """Every client that knowr has answered: its ID, or its program's name where a record has no ID, and what it was
        last called."""
        rows = self._uses("SELECT name, coalesce(arg_max(called, last), any_value(called)) AS named FROM uses WHERE kind = 'client' GROUP BY name ORDER BY lower(named), name")
        return [{"id": name, "name": called} for name, called in rows]

    def since(self) -> str | None:
        """The day the log starts, or None while it's empty."""
        return next((day.isoformat() for day in self.logs.files("access")), None)

    def catch_up(self) -> None:
        """Adds up each day that isn't yet, and the newest ones again if they've grown. A day that can't be read is
        tried again the next time."""
        files = self.logs.files("access")
        newest = list(files)[-GROWING:]
        with self._lock:
            for day in self._added.keys() - files.keys():
                self._run("DELETE FROM uses WHERE day = ?", [day])
                del self._added[day]
            for name in self._problems.keys() - {RECENT, *(path.name for path in files.values())}:
                del self._problems[name]
        for day, path in files.items():
            if day in self._added and day not in newest:
                continue
            with self._lock, self._noting(path.name):
                size = _size(path)
                if self._added.get(day) != size:
                    self._add(day, path)
                    self._added[day] = size

    def _uses(self, sql: str, values: Sequence[Any] = ()) -> list[tuple]:
        self.catch_up()
        return self._run(sql, values)

    def _add(self, day: date, path: Path) -> None:
        """Adds up a day: the claims and pages given to those who asked, and the clients there were."""
        source, paths = self._access([path])
        asked = "action = 'ask' AND outcome = 'ok' AND trigger <> 'auto'"
        self._run("DELETE FROM uses WHERE day = ?", [day])
        self._run(
            f"""
            INSERT INTO uses
            WITH today AS MATERIALIZED ({source})
            SELECT ?, space, kind, name, arg_max(called, time), max(time) FILTER (NOT start), count(*) FILTER (NOT start), count(*) FILTER (start) FROM (
                SELECT space, 'claim' AS kind, unnest(claims) AS name, NULL AS called, time, trigger = 'session' AS start FROM (SELECT * REPLACE (unnest(spaces) AS space) FROM today WHERE {asked})
                UNION ALL SELECT space, 'page', unnest(pages), NULL, time, trigger = 'session' FROM (SELECT * REPLACE (unnest(spaces) AS space) FROM today WHERE {asked})
                UNION ALL SELECT NULL, 'client', coalesce(client_id, client), coalesce(client_name, client), time, {CHECK} FROM today WHERE outcome = 'ok'
            ) GROUP BY ALL
            """,
            [*paths, day],
        )

    # Adding up what's recent

    def recent(self) -> dict:
        """What the log says of the last RECENT_DAYS days: what agents got from each space, by its ID, each client's use, and the
        requests the port refused; and of the last hour, the searches and the files the vacuum sent. It's all nothing
        while a file can't be read."""
        now = self.logs.now()
        key = (self.logs.written, int(now.timestamp() // 60))
        with self._lock:
            if self._recent is None or self._recent[0] != key:
                start = datetime.combine(now.astimezone().date() - timedelta(days=RECENT_DAYS - 1), time()).astimezone()
                paths = [path for day, path in self.logs.files("access").items() if day >= _day(start)]
                self._gather([], start)
                with self._noting(RECENT):
                    self._gather(paths, start)
                self._recent = (key, self._add_up(now))
            return self._recent[1]

    def _gather(self, paths: list[Path], start: datetime) -> None:
        source, values = self._access(paths)
        self._run(f"CREATE OR REPLACE TEMP TABLE recent AS SELECT * FROM ({source}) WHERE time >= ?", [*values, _plain(start)])

    def _add_up(self, now: datetime) -> dict:
        got = "len(claims) + len(pages) + len(sources) > 0"
        week = self._run(
            f"""
            SELECT space, count(*) FILTER (trigger = 'session'), count(*) FILTER (trigger = 'session' AND {got}),
                   count(*) FILTER (trigger = 'prompt'), count(*) FILTER (trigger = 'prompt' AND {got}),
                   count(*) FILTER (trigger = 'call' AND close IS NOT NULL), count(*) FILTER (trigger = 'call' AND NOT close)
            FROM (SELECT * REPLACE (unnest(spaces) AS space) FROM recent WHERE action = 'ask' AND outcome = 'ok') GROUP BY space
            """
        )
        hour = [_plain(now - timedelta(hours=1))]
        [(searches, took)] = self._run("SELECT count(*), avg(duration_ms) FROM recent WHERE action = 'ask' AND outcome = 'ok' AND time > ?", hour)
        [(vacuumed,)] = self._run("SELECT coalesce(sum(len(sources)), 0) FROM recent WHERE action = 'vacuum' AND time > ?", hour)
        [(refused, last)] = self._run("SELECT count(*), max(time) FROM recent WHERE (action = 'sign-in' AND mode = 'token') OR (starts_with(client_id, 'c_') AND status = 403)")
        clients = self._run(
            f"""
            SELECT client_id, program, arg_max(client_version, time) FILTER (client = program), max(time), count(*)
            FROM (SELECT *, arg_max(client, time) OVER (PARTITION BY client_id) AS program FROM recent WHERE starts_with(client_id, 'c_') AND NOT {CHECK})
            GROUP BY client_id, program ORDER BY 4 DESC, 1
            """
        )
        names = ("sessions", "with_rules", "prompts", "with_notes", "searches", "nothing_close")
        return {
            "week": {row[0]: dict(zip(names, row[1:], strict=True)) for row in week},
            "searches": {"hour": searches, "average": None if took is None else round(took / 1000, 3)},
            "vacuumed": {"hour": int(vacuumed)},
            "refused": {"count": refused, "last": last and _local(last)},
            "clients": [{"id": id, "client": client, "version": version, "last": _local(used), "requests": count} for id, client, version, used, count in clients],
        }

    # Reading

    def _access(self, paths: Sequence[Path]) -> tuple[str, list[Any]]:
        """SQL for the access records in some files, and its values, each with its spaces' IDs."""
        source, values = _source(ACCESS, paths)
        names = self.logged_as()
        known = f"SELECT * REPLACE (coalesce(space_id, map(?::VARCHAR[], ?::VARCHAR[])[space]) AS space_id) FROM ({source})"
        return f"SELECT * REPLACE (CASE WHEN len(spaces) > 0 THEN spaces ELSE list_filter([space_id], lambda one: one IS NOT NULL) END AS spaces) FROM ({known})", [list(names), list(names.values()), *values]

    def _run(self, sql: str, values: Sequence[Any] = ()) -> list[tuple]:
        """A query's rows, on a connection that can read the logs and nothing else."""
        with self._lock:
            try:
                if self._con is None:
                    self._con = _connect(self.logs.folder)
                return self._con.execute(sql, list(values)).fetchall()
            except duckdb.Error as error:
                raise LogError(f"knowr can't read its logs: {str(error).splitlines()[0]}") from error

    @contextlib.contextmanager
    def _noting(self, what: str) -> Iterator[None]:
        """Keeps what goes wrong as a problem, until the same thing works."""
        try:
            yield
        except LogError as error:
            if what not in self._problems:
                log.exception("reading the logs failed")
            self._problems[what] = str(error)
        else:
            self._problems.pop(what, None)

    def close(self) -> None:
        with self._lock:
            if self._con is not None:
                self._con.close()
                self._con = None
                self._added.clear()


def _connect(folder: Path) -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"autoinstall_known_extensions": False, "autoload_known_extensions": False, "memory_limit": "256MB", "threads": 2})
    con.execute("SET allowed_directories = [?]", [f"{folder}/"])
    con.execute("SET enable_external_access = false")
    con.execute("SET lock_configuration = true")
    con.execute("CREATE TABLE uses (day DATE, space VARCHAR, kind VARCHAR, name VARCHAR, called VARCHAR, last TIMESTAMP, times BIGINT, starts BIGINT)")
    return con


def _source(columns: Mapping[str, str], paths: Sequence[Path]) -> tuple[str, list[Any]]:
    """SQL for the records in a log's files, and its values. A line that isn't a record is left out.
    Version 1 of the access log called a user a person."""
    if not paths:
        return f"SELECT {', '.join(f'NULL::{kind} AS "{name}"' for name, kind in columns.items())} LIMIT 0", []
    kept = "*"
    if "user" in columns:
        columns, kept = {**columns, "person": "VARCHAR"}, '* EXCLUDE (person) REPLACE (coalesce("user", person) AS "user")'
    kinds = ", ".join(f"\"{name}\": '{kind}'" for name, kind in columns.items())
    return f"SELECT {kept} FROM read_json(?, format = 'newline_delimited', columns = {{{kinds}}}, ignore_errors = true) WHERE id IS NOT NULL AND time IS NOT NULL", [[str(path) for path in paths]]


def _batches(days: Sequence[date], *logs: Mapping[date, Path]) -> Iterator[list[date]]:
    """Days in groups to read at once, by the size of their files."""
    batch, size = [], 0
    for day in days:
        batch.append(day)
        size += sum(_size(files[day]) for files in logs if day in files)
        if size >= READ_AT_ONCE:
            yield batch
            batch, size = [], 0
    if batch:
        yield batch


def _start(after: str | None) -> tuple[datetime, str] | None:
    if after is None:
        return None
    match = AFTER.fullmatch(after)
    if match is None:
        raise ValueError("after is the next of an earlier answer")
    return datetime.fromisoformat(match[1]), match[2] or ""


def _record(columns: Mapping[str, str], row: tuple) -> dict:
    """A row as its line in the log has it."""
    found = dict(zip(columns, row, strict=True))
    return found | {"time": stamp(found["time"].replace(tzinfo=UTC))}


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _day(moment: datetime) -> date:
    """The day whose file has a moment's records."""
    return moment.astimezone(UTC).date()


def _plain(moment: datetime) -> datetime:
    """A moment as the logs' times are read: UTC, without a zone."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def _local(moment: datetime) -> str:
    """A time from a log in knowr's time zone."""
    return moment.replace(tzinfo=UTC).astimezone().isoformat(timespec="seconds")
