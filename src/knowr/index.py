"""The index: one DuckDB file per space, built from git and brought up to date before each read."""

import json
import logging
import math
import os
import threading
from collections import Counter
from collections.abc import Callable, Container, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from itertools import batched
from pathlib import Path

import duckdb

from knowr import approvals, changes, files, meaning
from knowr.git import Repo
from knowr.instance import Space, is_page_path
from knowr.pages import Page, parse_page
from knowr.users import sender

log = logging.getLogger(__name__)

SCHEMA_VERSION = "22"
FILE_MODES = ("100644", "100755")
VECTOR_BATCH = 64
QUICK = 256
"""The most passages a quick model reads while a search waits. More are read in the background."""
TRUST_STRENGTH = {"user": "reviewed", "agent": "agent", "imported": "imported"}
FTS = (
    "PRAGMA create_fts_index('every_doc', 'id', 'text', stemmer = 'porter', stopwords = 'english', "
    "ignore = '[^a-z0-9]+', strip_accents = 1, lower = 1, overwrite = 1)"
)
TABLES = """
CREATE TABLE meta (key VARCHAR, value VARCHAR);
CREATE TABLE every_page (path VARCHAR, kind VARCHAR, title VARCHAR, owner VARCHAR, stale_after VARCHAR,
    keywords VARCHAR[], claims INTEGER, text VARCHAR, commit VARCHAR, changed TIMESTAMP, archived BOOLEAN);
CREATE VIEW page AS SELECT * EXCLUDE (archived) FROM every_page WHERE NOT archived;
CREATE TABLE section (page VARCHAR, ordinal INTEGER, path VARCHAR[], heading_line INTEGER,
    start_line INTEGER, end_line INTEGER, claims INTEGER);
CREATE TABLE keyword (page VARCHAR, section INTEGER, term VARCHAR, weight DOUBLE, source VARCHAR, rank INTEGER);
CREATE TABLE fact_claim_version (claim_id VARCHAR, page VARCHAR, section VARCHAR[], text VARCHAR,
    valid_from VARCHAR, valid_until VARCHAR, recorded_from TIMESTAMP, recorded_to TIMESTAMP, status VARCHAR,
    replaced_by VARCHAR, reason VARCHAR, strength VARCHAR, reviewer VARCHAR, commit VARCHAR, disputes VARCHAR[], said_from TIMESTAMP,
    edited TIMESTAMP, trimmed BOOLEAN, moved_from VARCHAR[]);
CREATE VIEW current_claim AS SELECT * REPLACE (said_from AS recorded_from) FROM fact_claim_version WHERE status = 'current' AND recorded_to IS NULL;
CREATE VIEW kept_claim AS SELECT * REPLACE (said_from AS recorded_from) FROM fact_claim_version WHERE status IN ('current', 'archived') AND recorded_to IS NULL;
CREATE TABLE claim_source (claim_id VARCHAR, raw_path VARCHAR, line_from INTEGER, line_to INTEGER, kept BOOLEAN);
CREATE TABLE raw_source (path VARCHAR, blob VARCHAR, sha256 VARCHAR, received_at VARCHAR, channel VARCHAR,
    trust VARCHAR, origin_preset VARCHAR, origin_label VARCHAR, origin_path VARCHAR, origin_previous VARCHAR, origin_project VARCHAR,
    origin_modified_at VARCHAR, origin_as_of VARCHAR,
    origin_deleted BOOLEAN, origin_uncollected BOOLEAN, origin_device VARCHAR, change VARCHAR, status VARCHAR, sender VARCHAR, sets_rules BOOLEAN, device_id VARCHAR);
CREATE VIEW can_rule AS SELECT claim_id FROM current_claim v WHERE strength = 'reviewed' OR edited IS NOT NULL
    OR EXISTS (SELECT 1 FROM claim_source s JOIN raw_source r ON r.path = s.raw_path WHERE s.claim_id = v.claim_id AND NOT s.kept AND r.sets_rules);
CREATE TABLE change (id VARCHAR, head VARCHAR, status VARCHAR, updated TIMESTAMP);
CREATE TABLE every_doc (id BIGINT NOT NULL, kind VARCHAR, page VARCHAR, section INTEGER, claim_id VARCHAR,
    raw_path VARCHAR, line_from INTEGER, line_to INTEGER, text VARCHAR, passage VARCHAR, archived BOOLEAN);
CREATE VIEW doc AS SELECT * EXCLUDE (archived) FROM every_doc WHERE NOT archived;
CREATE SEQUENCE doc_id;
CREATE TABLE vector (passage VARCHAR, v FLOAT[]);
"""


READ = "SELECT passage FROM every_doc WHERE passage IS NOT NULL UNION SELECT text FROM every_doc WHERE kind = 'claim' UNION SELECT text FROM fact_claim_version WHERE status = 'replaced' AND recorded_to IS NULL"
"""What the search model reads of each claim: its passage, for searches, and its text alone and what it said before, to
compare claims with each other."""


class IndexBuildError(Exception):
    """The index can't be built from the space."""


@dataclass(frozen=True)
class ClaimState:
    """What a page says about a claim; a change to any of it is a new version."""

    section: tuple[str, ...]
    text: str
    valid_from: str | None
    valid_until: str | None
    replaces: tuple[str, ...]
    reason: str | None
    sources: tuple[tuple[str, int, int, bool], ...]
    """Each source's path and lines, and whether it's for what the claim keeps from the one it replaced."""
    disputes: tuple[str, ...] = ()
    archived: str | None = None


KEPT = ("current", "archived")
"""The statuses of claims that are still on a page."""


@dataclass
class Version:
    claim_id: str
    page: str
    section: tuple[str, ...]
    text: str
    valid_from: str | None
    valid_until: str | None
    recorded_from: datetime
    status: str
    strength: str
    reviewer: str | None
    commit: str
    state: ClaimState | None = None
    recorded_to: datetime | None = None
    replaced_by: str | None = None
    reason: str | None = None
    said_from: datetime | None = None
    """When it was recorded, not counting times it was archived or brought back."""
    edited: datetime | None = None
    """When a person wrote its text on the page themselves, if they did."""
    trimmed: bool = False
    """Whether a check replaced it, with the part of it that still holds."""
    moved_from: tuple[str, ...] = ()
    """The pages that it was on before, with nothing else about it changed."""

    def row(self, archived: Container[str] = ()) -> tuple:
        """The version as the index holds it. A dispute with an archived claim is left out."""
        return (
            self.claim_id, self.page, list(self.section), self.text, self.valid_from, self.valid_until,
            self.recorded_from, self.recorded_to, self.status, self.replaced_by, self.reason, self.strength, self.reviewer, self.commit,
            [other for other in self.state.disputes if other not in archived] if self.state else [],
            self.said_from or self.recorded_from, self.edited, self.trimmed, list(self.moved_from),
        )  # fmt: skip


@dataclass(frozen=True)
class Commit:
    id: str
    parent: str
    time: datetime
    decision: str
    trust: str
    removes: dict[str, str]
    changes: tuple[tuple[str, str | None], ...]
    channel: str = ""


@dataclass
class History:
    """Main's claims as of one commit, replayed forward one commit at a time."""

    pages: dict[str, dict[str, ClaimState]] = field(default_factory=dict)
    open: dict[str, Version] = field(default_factory=dict)
    closed: list[Version] = field(default_factory=list)
    changed: dict[str, tuple[str, datetime]] = field(default_factory=dict)

    def __post_init__(self):
        self.where: dict[str, set[str]] = {}
        for page, claims in self.pages.items():
            for claim_id in claims:
                self.where.setdefault(claim_id, set()).add(page)

    def apply(self, commit: Commit, parsed: dict[str, dict[str, ClaimState]]) -> None:
        affected: set[str] = set()
        for path, blob in commit.changes:
            old = self.pages.pop(path, {})
            new = parsed[blob] if blob else {}
            if new:
                self.pages[path] = new
            for claim_id in old:
                self.where[claim_id].discard(path)
            for claim_id in new:
                self.where.setdefault(claim_id, set()).add(path)
            affected |= old.keys() | new.keys()
            if blob:
                self.changed[path] = (commit.id, commit.time)
            else:
                self.changed.pop(path, None)
        present = sorted(claim_id for claim_id in affected if self.where.get(claim_id))
        for claim_id in present:
            page = min(self.where[claim_id])
            state = self.pages[page][claim_id]
            current = self.open.get(claim_id)
            if current is not None and current.status in KEPT:
                if current.state is not None and replace(current.state, section=state.section) == state:
                    if page != current.page:
                        current.moved_from = tuple(dict.fromkeys((*current.moved_from, current.page)))
                    current.page, current.section, current.state = page, state.section, state
                    continue
                strength, reviewer = current.strength, current.reviewer
            elif current is not None and commit.decision.startswith("undone by "):
                strength, reviewer = current.strength, current.reviewer
            else:
                strength, reviewer = commit_strength(commit), commit_reviewer(commit)
            version = _version(claim_id, page, state, commit, "archived" if state.archived else "current", strength, reviewer)
            if current is not None and current.text == state.text:
                version.edited = current.edited
            elif not commit.decision:
                version.edited = commit.time
            if current is not None:
                if current.status in KEPT and current.state and replace(current.state, section=state.section, archived=state.archived) == state:
                    version.said_from = current.said_from or current.recorded_from
                current.recorded_to = commit.time
                self.closed.append(current)
            self.open[claim_id] = version
        for claim_id in sorted(affected.difference(present)):
            current = self.open.get(claim_id)
            if current is None or current.status not in KEPT:
                continue
            current.recorded_to = commit.time
            self.closed.append(current)
            status, by, reason = self._ending(claim_id, commit)
            ended = _version(claim_id, current.page, current.state, commit, status, current.strength, current.reviewer)
            ended.replaced_by, ended.reason, ended.trimmed = by, reason, by is not None and commit.channel == "check"
            self.open[claim_id] = ended

    def _ending(self, claim_id: str, commit: Commit) -> tuple[str, str | None, str | None]:
        """Why a claim left main: removed, replaced by a current claim, or removed by an edit."""
        if claim_id in commit.removes:
            return "removed", None, commit.removes[claim_id]
        for other in sorted(self.open):
            version = self.open[other]
            if version.status in KEPT and version.state and claim_id in version.state.replaces:
                return "replaced", other, version.state.reason
        return "removed", None, None


def local_time(stored: datetime) -> datetime:
    """A time as the index stores it (UTC, with no zone), in the local time zone."""
    return stored.replace(tzinfo=UTC).astimezone()


def stored_time(moment: datetime) -> datetime:
    """A time as the index stores it: UTC, with no zone. A time with no zone is taken as local."""
    return moment.astimezone(UTC).replace(tzinfo=None)


def commit_strength(commit: Commit) -> str:
    """The strength a new claim gets from the commit that added it. Commits without a decision are people's own edits."""
    if not commit.decision or commit.decision.startswith("approved by "):
        return "reviewed"
    if commit.decision == "auto":
        return TRUST_STRENGTH.get(commit.trust, "imported")
    return "imported"


def commit_reviewer(commit: Commit) -> str | None:
    """Who approved the change a commit applied; None when nobody did."""
    name = commit.decision.removeprefix("approved by ")
    return name if name != commit.decision else None


def _version(claim_id: str, page: str, state: ClaimState, commit: Commit, status: str, strength: str, reviewer: str | None) -> Version:
    return Version(
        claim_id, page, state.section, state.text, state.valid_from, state.valid_until,
        commit.time, status, strength, reviewer, commit.id, state,
    )  # fmt: skip


def claim_states(page: Page) -> dict[str, ClaimState]:
    """Each claim on a page, by ID; a repeated ID keeps its first line."""
    states: dict[str, ClaimState] = {}
    for claim in page.claims:
        if claim.id in states:
            continue
        note = claim.footnote
        states[claim.id] = ClaimState(
            claim.section,
            claim.text,
            note.valid_from if note else None,
            note.valid_until if note else None,
            note.replaces if note else (),
            note.reason if note else None,
            tuple((source.path, source.start, source.end, number >= len(note.sources)) for number, source in enumerate(note.cited)) if note else (),
            note.disputes if note else (),
            note.archived if note else None,
        )
    return states


@dataclass(frozen=True)
class Copied:
    """A space that another knowr keeps, as far as an index of a copy needs it. kept_on names that knowr's device,
    and copied_for has the ID there of the one that the copy is for."""

    id: str
    name: str
    kind: str = "shared"
    kept_on: str = ""
    copied_for: str | None = None


@dataclass(frozen=True)
class Snapshot:
    """The index as of one refresh, for reading under the index's lock."""

    con: duckdb.DuckDBPyConnection
    space: Space | Copied
    config: dict
    repo: Repo | None
    """The space's git repo, or None for a copy."""
    vectors: str = ""
    """The name of the search model the index's vectors come from; empty without one."""
    user_files: tuple[str, ...] = ()
    """The origin labels of the files a person writes, by the approval rules on main."""


class OwnLock:
    """A lock that raises an error when the thread that has it takes it again, which would wait forever."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._holder: int | None = None

    def __enter__(self) -> None:
        if self._holder == threading.get_ident():
            raise RuntimeError("this thread already has the space's index open")
        self._lock.acquire()
        self._holder = threading.get_ident()

    def __exit__(self, *_: object) -> None:
        self._holder = None
        self._lock.release()


class Index:
    """A space's index in the cache folder. Each read first brings it up to date with git. The search model reads new
    claims in the background when there are many, or when a server runs it, and searches use the vectors there are."""

    def __init__(self, space: Space, model: Callable[[], meaning.Model | None] = meaning.load):
        if space.cache is None:
            raise IndexBuildError("the space has no cache folder for its index")
        self.repo: Repo = space.repo
        self._begin(space, space.cache / "index" / f"{space.id}.duckdb", model)

    def _begin(self, space: Space | Copied, path: Path, model: Callable[[], meaning.Model | None]) -> None:
        self.space = space
        self.path = path
        self._lock = OwnLock()
        self._con: duckdb.DuckDBPyConnection | None = None
        self._config: dict = {}
        self._user_files: tuple[str, ...] = ()
        self.model = model
        """The search model to use now, or None."""
        self._reading = False
        self._dropped = 0
        """How many times the vectors were dropped. Ones asked for before that aren't added after it."""
        self._unread: int | None = None
        self.progress = (0, 0)
        """How many claims have a vector, and how many claims there are. Claims with the same passage count once."""

    @contextmanager
    def reading(self) -> Iterator[Snapshot]:
        with self._lock:
            self._refresh()
            assert self._con is not None
            yield self._snapshot()

    def _snapshot(self) -> Snapshot:
        return Snapshot(self._con, self.space, self._config, self.repo, _indexed(self._con), self._user_files)

    def refresh(self) -> None:
        with self._lock:
            self._refresh()

    def rebuild(self) -> None:
        """Deletes the index file and builds it again from git."""
        with self._lock:
            self._dropped += 1
            self._close()
            _remove(self.path)
            self._refresh()

    def reread(self) -> None:
        """Drops every vector, and has the search model read every claim again. Searches match words meanwhile."""
        with self._lock:
            self._refresh()
            assert self._con is not None
            self._dropped += 1
            self._con.execute("DELETE FROM vector")
            model = self.model()
            self._count(self._con, model)
            self._read_on(model)

    def move(self, space: Space) -> None:
        """Goes on with a space that was renamed."""
        with self._lock:
            self.space, self.repo = space, space.repo

    def close(self) -> None:
        with self._lock:
            self._close()

    def _close(self) -> None:
        if self._con is not None:
            self._con.close()
            self._con = None

    def _open(self) -> duckdb.DuckDBPyConnection:
        if self._con is not None:
            return self._con
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        existed = self.path.exists()
        con = None
        try:
            con = _connect(self.path)
            version = con.execute("SELECT value FROM meta WHERE key = 'schema'").fetchone()
            if version != (SCHEMA_VERSION,):
                raise duckdb.Error("schema version changed")
        except duckdb.Error as error:
            if existed:
                log.warning("index for space %s can't be used (%s); rebuilding it", self.space.name, error)
            if con is not None:
                con.close()
            con = _new(self.path)
        self._con = con
        return con

    def _refresh(self) -> None:
        con = self._open()
        model = self.model()
        main = self.repo.resolve(changes.MAIN)
        if main is None:
            raise IndexBuildError(f"space {self.space.name} has no main branch")
        open_changes = changes.open_changes(self.repo)
        changes_key = ",".join(f"{item.id}:{item.head}:{item.status}" for item in sorted(open_changes, key=lambda p: p.id))
        meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
        if model and model.dimensions and _size(con) not in (None, model.dimensions):
            meta["model"] = None
        if meta.get("main") == main:
            self._config, self._user_files = json.loads(meta["config"]), tuple(json.loads(meta["user_files"]))
            if meta.get("changes") == changes_key and meta["model"] == _model_name(model):
                if self._unread is None:
                    self._count(con, model)
                self._read_on(model)
                return
        con.begin()
        try:
            if meta.get("main") != main:
                self._config = self._update_main(con, meta.get("main"), main)
            self._update_vectors(con, model, meta.get("model"))
            if meta.get("changes") != changes_key:
                self._update_changes(con, open_changes)
            con.execute(FTS)
            if meta.get("main") != main:
                self._update_keywords(con, self._config["map"])
            con.execute("DELETE FROM meta WHERE key IN ('main', 'changes', 'config', 'user_files', 'model')")
            con.executemany(
                "INSERT INTO meta VALUES (?, ?)",
                [
                    ("main", main), ("changes", changes_key), ("config", json.dumps(self._config, sort_keys=True)),
                    ("user_files", json.dumps(self._user_files)), ("model", _model_name(model)),
                ],
            )
            con.commit()
        except BaseException:
            self._unread = None
            con.rollback()
            raise
        self._read_on(model)

    def _update_main(self, con: duckdb.DuckDBPyConnection, old: str | None, new: str) -> dict:
        tree = self.repo.tree(new)
        config = self._read_file(tree, "config")
        self._user_files = tuple(approvals.user_files(self._read_file(tree, "approvals")))
        history = None
        if old and self.repo.is_ancestor(old, new):
            commits = self._log([f"{old}..{new}"])
            if commits and commits[0].parent == old:
                history = self._history_at(con, old)
        if history is None:
            history, commits = History(), self._log([new])
            con.execute("DELETE FROM fact_claim_version")
        self._replay(history, commits)
        con.execute("DELETE FROM fact_claim_version WHERE recorded_to IS NULL")
        archived = {claim_id for claim_id, version in history.open.items() if version.status == "archived"}
        rows = [version.row() for version in history.closed] + [history.open[key].row(archived) for key in sorted(history.open)]
        _insert(con, "fact_claim_version", rows)
        con.execute("DELETE FROM claim_source")
        sources = [
            (claim_id, path, start, end, kept)
            for claim_id, version in sorted(history.open.items())
            if version.status in KEPT and version.state
            for path, start, end, kept in version.state.sources
        ]
        _insert(con, "claim_source", sources)
        self._update_pages(con, tree, config, history.changed)
        self._update_applied_sources(con, tree)
        return config

    def _read_file(self, tree: dict[str, tuple[str, str]], kind: str) -> dict:
        name = f"{self.space.name}/.knowr/{kind}.yaml"
        entry = tree.get(f".knowr/{kind}.yaml")
        if entry is None:
            raise IndexBuildError(f"{name} is missing on main")
        text = self.repo.read_blobs([entry[1]])[entry[1]].decode("utf-8", "replace")
        return files.parse_yaml(text, kind, name)

    def _history_at(self, con: duckdb.DuckDBPyConnection, commit: str) -> History | None:
        """Main's claims at an indexed commit, from its pages and the open versions; None if they disagree."""
        pages = {path: claim_states(page) for path, page in self._read_pages(self.repo.tree(commit)).items()}
        pages = {path: claims for path, claims in pages.items() if claims}
        history = History(pages=pages)
        columns = "claim_id, page, section, text, valid_from, valid_until, recorded_from, status, strength, reviewer, commit, replaced_by, reason, said_from, edited, trimmed, moved_from"
        for row in con.execute(f"SELECT {columns} FROM fact_claim_version WHERE recorded_to IS NULL").fetchall():
            claim_id, page, section, text, valid_from, valid_until, recorded, status, strength, reviewer, made, by, reason, said, edited, trimmed, moved = row
            version = Version(claim_id, page, tuple(section), text, valid_from, valid_until, recorded, status, strength, reviewer, made)
            version.replaced_by, version.reason, version.said_from, version.edited, version.trimmed, version.moved_from = by, reason, said, edited, trimmed, tuple(moved or ())
            if status in KEPT:
                version.state = pages.get(page, {}).get(claim_id)
                if version.state is None:
                    return None
            history.open[claim_id] = version
        current = {claim_id for claim_id, version in history.open.items() if version.status in KEPT}
        if current != {claim_id for claim_id, places in history.where.items() if places}:
            return None
        for path, made, changed in con.execute("SELECT path, commit, changed FROM every_page").fetchall():
            history.changed[path] = (made, changed)
        return history

    def _replay(self, history: History, commits: list[Commit]) -> None:
        blobs = {blob: path for commit in commits for path, blob in commit.changes if blob}
        parsed: dict[str, dict[str, ClaimState]] = {}
        for blob, data in self.repo.read_blobs(blobs).items():
            parsed[blob] = claim_states(parse_page(data.decode("utf-8", "replace"), blobs[blob]))
        for commit in commits:
            history.apply(commit, parsed)

    def _log(self, revs: list[str]) -> list[Commit]:
        fields = [
            "%H", "%P", "%ct",
            "%(trailers:key=Knowr-Decision,valueonly,separator=%x1d)",
            "%(trailers:key=Knowr-Trust,valueonly,separator=%x1d)",
            "%(trailers:key=Knowr-Remove,valueonly,separator=%x1d)",
            "%(trailers:key=Knowr-Channel,valueonly,separator=%x1d)",
        ]  # fmt: skip
        out = self.repo.run_bytes(
            "log", "--first-parent", "--reverse", "--root", "--diff-merges=first-parent", "--no-renames",
            "-z", "--raw", "--no-abbrev", "--format=%x1e" + "%x1f".join(fields) + "%x1f", *revs, "--",
        ).decode("utf-8", "replace")  # fmt: skip
        commits = []
        for chunk in out.split("\x1e")[1:]:
            head, _, rest = chunk.partition("\x1f\0")
            commit_id, parents, seconds, decision, trust, remove, channel = head.split("\x1f")[:7]
            tokens = rest.lstrip("\n").split("\0")
            changes = []
            position = 0
            while position < len(tokens) - 1:
                meta = tokens[position]
                if not meta.startswith(":"):
                    position += 1
                    continue
                path = tokens[position + 1]
                position += 2
                _, new_mode, _, new_blob, status = meta[1:].split()
                if is_page_path(path):
                    keep = status != "D" and new_mode in FILE_MODES
                    changes.append((path, new_blob if keep else None))
            removes = {}
            for value in remove.split("\x1d"):
                claim_id, _, reason = value.partition(":")
                if claim_id.strip():
                    removes[claim_id.strip()] = reason.strip()
            commits.append(
                Commit(
                    commit_id,
                    parents.split(" ")[0],
                    datetime.fromtimestamp(int(seconds), UTC).replace(tzinfo=None),
                    decision.split("\x1d")[0].strip(),
                    trust.split("\x1d")[0].strip(),
                    removes,
                    tuple(changes),
                    channel.split(" ")[0].strip(),
                )
            )
        return commits

    def _read_pages(self, tree: dict[str, tuple[str, str]]) -> dict[str, Page]:
        wanted = {path: blob for path, (mode, blob) in tree.items() if mode in FILE_MODES and is_page_path(path)}
        data = self.repo.read_blobs(wanted.values())
        return {path: parse_page(data[blob].decode("utf-8", "replace"), path) for path, blob in sorted(wanted.items())}

    def _update_pages(self, con, tree, config, changed: dict[str, tuple[str, datetime]]) -> None:
        self._write_pages(con, self._read_pages(tree), changed)

    def _write_pages(self, con, pages: dict[str, Page], changed: dict[str, tuple[str | None, datetime]]) -> None:
        for table in ("every_page", "section"):
            con.execute(f"DELETE FROM {table}")
        con.execute("DELETE FROM every_doc WHERE kind <> 'source'")
        page_rows, section_rows, docs = [], [], []
        for path, page in pages.items():
            made, when = changed.get(path, (None, None))
            claim_ids = {claim.id for claim in page.claims if not claim.archived}
            page_rows.append((path, page.kind, page.title, page.owner, page.stale_after, list(page.keywords),
                              len(claim_ids), "\n".join(page.lines), made, when, page.archived))  # fmt: skip
            docs.append(("title", path, None, None, None, None, None, page.title, None, page.archived))
            if page.keywords:
                docs.append(("keywords", path, None, None, None, None, None, ", ".join(page.keywords), None, page.archived))
            for ordinal, section in enumerate(page.sections):
                inside = [claim for claim in page.claims if section.start <= claim.line <= section.end]
                section_rows.append((path, ordinal, list(section.path), section.heading_line, section.start,
                                     section.end, len({claim.id for claim in inside if not claim.archived})))  # fmt: skip
                if section.heading_line is not None and section.path and section.path[-1]:
                    line = section.heading_line
                    docs.append(("heading", path, ordinal, None, None, line, line, section.path[-1], None, page.archived or page.hides(section)))
                text_lines = [number for number in page.text_lines if section.start <= number <= section.end]
                if text_lines:
                    text = "\n".join(page.lines[number - 1] for number in text_lines)
                    docs.append(("prose", path, ordinal, None, None, text_lines[0], text_lines[-1], text, None, page.archived))
                for claim in inside:
                    docs.append(("claim", path, ordinal, claim.id, None, claim.line, claim.line, claim.text, _passage(page.title, section.path, claim.text), claim.archived))
        _insert(con, "every_page", page_rows)
        _insert(con, "section", section_rows)
        _insert(con, "every_doc", docs)

    def _update_applied_sources(self, con, tree: dict[str, tuple[str, str]]) -> None:
        con.execute("DELETE FROM raw_source WHERE status = 'applied'")
        sources = {
            path: blob
            for path, (mode, blob) in tree.items()
            if path.startswith("raw/") and not path.endswith(".json") and mode in FILE_MODES
        }
        envelopes = {path: tree.get(changes.envelope_path(path), ("", None))[1] for path in sources}
        data = self.repo.read_blobs(blob for blob in envelopes.values() if blob)
        rows = [_source_row(path, blob, data.get(envelopes[path] or ""), None, "applied") for path, blob in sorted(sources.items())]
        _insert(con, "raw_source", rows)

    def _update_changes(self, con, open_changes: list[changes.Change]) -> None:
        """Re-reads changes whose head moved (status comes from the tip, so it moves too) and drops closed ones."""
        indexed = dict(con.execute("SELECT id, head FROM change").fetchall())
        wanted = {item.id: item.head for item in open_changes}
        for change_id, head in indexed.items():
            if wanted.get(change_id) != head:
                paths = [row[0] for row in con.execute("SELECT path FROM raw_source WHERE change = ?", [change_id]).fetchall()]
                con.execute("DELETE FROM raw_source WHERE change = ?", [change_id])
                if paths:
                    con.execute("DELETE FROM every_doc WHERE kind = 'source' AND list_contains(?, raw_path)", [paths])
                con.execute("DELETE FROM change WHERE id = ?", [change_id])
        for item in open_changes:
            if indexed.get(item.id) == item.head:
                continue
            updated = datetime.fromtimestamp(item.updated, UTC).replace(tzinfo=None)
            con.execute("INSERT INTO change VALUES (?, ?, ?, ?)", [item.id, item.head, item.status, updated])
            paths = changes.added_sources(self.repo, item.head)
            if not paths:
                continue
            listed = self.repo.tree(item.head, [*paths, *map(changes.envelope_path, paths)])
            blobs = {path: blob for path, (_, blob) in listed.items()}
            data = self.repo.read_blobs(blobs.values())
            rows, docs = [], []
            for path in sorted(paths):
                envelope = data.get(blobs.get(changes.envelope_path(path), ""))
                rows.append(_source_row(path, blobs[path], envelope, item.id, item.status))
                if rows[-1][4] in ("defrag", "check"):
                    continue
                text = data[blobs[path]].decode("utf-8", "replace")
                for number, line in enumerate(text.split("\n"), start=1):
                    line = line.removesuffix("\r")
                    if line.strip():
                        docs.append(("source", None, None, None, path, number, number, line, None, False))
            _insert(con, "raw_source", rows)
            _insert(con, "every_doc", docs)

    def _update_vectors(self, con, model: meaning.Model | None, indexed: str | None) -> None:
        """Drops the vectors that no claim has or that another model made, and has a quick model read a few new claims."""
        if model is None or model.name != indexed:
            con.execute("DELETE FROM vector")
        con.execute("DELETE FROM vector WHERE passage NOT IN (" + READ + ")")
        self._count(con, model)
        if model and model.quick and self._unread and self._unread <= QUICK:
            for batch in batched(_unread(con), VECTOR_BATCH):
                _add_vectors(con, batch, model.passages(batch))
            self._count(con, model)

    def _count(self, con, model: meaning.Model | None) -> None:
        """Counts the claims, and those the model has read in full."""
        claims, read = con.execute(
            "SELECT count(DISTINCT passage), count(DISTINCT passage) FILTER (WHERE passage IN (SELECT passage FROM vector) AND text IN (SELECT passage FROM vector)) "
            "FROM every_doc WHERE kind = 'claim'"
        ).fetchone()
        self.progress = read, claims
        self._unread = claims - read if model else 0

    def _read_on(self, model: meaning.Model | None) -> None:
        """Starts reading the claims without a vector in the background, unless that's going on already."""
        if model and self._unread and model.ready() and not self._reading:
            self._reading = True
            threading.Thread(target=self._read_claims, name=f"search-{self.space.name}", daemon=True).start()

    def _read_claims(self) -> None:
        """Gives each claim without a vector one, a batch at a time, until they all have one or the model can't answer.
        The index is only locked between batches."""
        batch: list[str] = []
        vectors: list[list[float]] = []
        model, dropped = None, self._dropped
        try:
            while True:
                with self._lock:
                    indexed = _indexed(self._con) if self._con else None
                    if self._con and model and vectors and indexed == model.name and dropped == self._dropped:
                        _add_vectors(self._con, batch, vectors)
                    model, dropped = self.model(), self._dropped
                    if self._con is None or model is None or indexed != model.name:
                        self._reading = False
                        return
                    self._count(self._con, model)
                    batch = _unread(self._con, VECTOR_BATCH)
                    if not batch:
                        self._reading = False
                        return
                vectors = model.passages(batch)
        except meaning.Unavailable:
            self._reading = False
        except BaseException:
            self._reading = False
            raise

    def _update_keywords(self, con, settings: dict) -> None:
        con.execute("DELETE FROM keyword")
        if not settings["enabled"]:
            return
        rows = [
            (path, None, keyword, None, "frontmatter", rank)
            for path, keywords in con.execute("SELECT path, keywords FROM page ORDER BY path").fetchall()
            for rank, keyword in enumerate(keywords, start=1)
        ]
        if settings["keywords"] > 0:
            rows += computed_keywords(con, settings["keywords"])
        _insert(con, "keyword", rows)


def computed_keywords(con, limit: int) -> list[tuple]:
    """The words most particular to each page and section (TF-IDF), skipping the words of its own title or heading."""
    words = con.execute(
        """
        SELECT page, section, kind, word, stem(word, 'porter') FROM (
            SELECT page, section, kind, unnest(fts_main_every_doc.tokenize(text)) AS word
            FROM doc WHERE kind IN ('title', 'keywords', 'heading', 'prose', 'claim')
        )
        WHERE word <> '' AND word NOT IN (SELECT sw FROM fts_main_every_doc.stopwords)
        """
    ).fetchall()
    units: dict[tuple, Counter] = {}
    shown: dict[tuple, dict[str, Counter]] = {}
    skipped: dict[tuple, set[str]] = {}
    for page, section, kind, word, term in words:
        if kind in ("title", "keywords"):
            skipped.setdefault((page, None), set()).add(term)
            continue
        if kind == "heading":
            skipped.setdefault((page, section), set()).add(term)
        if len(word) < 2 or word.isdigit():
            continue
        for unit in ((page, None), (page, section)):
            units.setdefault(unit, Counter())[term] += 1
            shown.setdefault(unit, {}).setdefault(term, Counter())[word] += 1
    rows = []
    for level in ("page", "section"):
        level_units = {unit: counts for unit, counts in units.items() if (unit[1] is None) == (level == "page")}
        frequency = Counter(term for counts in level_units.values() for term in counts)
        total = len(level_units)
        for unit in sorted(level_units, key=lambda unit: (unit[0], -1 if unit[1] is None else unit[1])):
            scored = []
            for term, count in level_units[unit].items():
                if term in skipped.get(unit, ()):
                    continue
                word = min(shown[unit][term].items(), key=lambda item: (-item[1], item[0]))[0]
                scored.append((round(count * math.log(1 + total / frequency[term]), 6), word))
            scored.sort(key=lambda item: (-item[0], item[1]))
            for rank, (weight, word) in enumerate(scored[:limit], start=1):
                rows.append((unit[0], unit[1], word, weight, "computed", rank))
    return rows


def _connect(path: Path) -> duckdb.DuckDBPyConnection:
    config: dict = {"autoinstall_known_extensions": False, "autoload_known_extensions": False}
    if extensions := os.environ.get("KNOWR_DUCKDB_EXTENSIONS"):
        config["extension_directory"] = extensions
    con = duckdb.connect(str(path), config=config)
    con.execute("LOAD fts")
    if con.execute("SELECT current_setting('enable_external_access')").fetchone()[0]:
        con.execute("SET enable_external_access = false")
        con.execute("SET lock_configuration = true")
    return con


def _new(path: Path) -> duckdb.DuckDBPyConnection:
    """An index with nothing in it, in place of what the file had."""
    _remove(path)
    con = _connect(path)
    con.begin()
    con.execute(TABLES)
    con.execute("INSERT INTO meta VALUES ('schema', ?)", [SCHEMA_VERSION])
    con.execute(FTS)
    con.commit()
    return con


def _remove(path: Path) -> None:
    for candidate in (path, _log_of(path)):
        candidate.unlink(missing_ok=True)


def _log_of(path: Path) -> Path:
    """Where DuckDB keeps what isn't in an index's file yet."""
    return path.with_name(path.name + ".wal")


def _insert(con, table: str, rows: list[tuple]) -> None:
    """Adds rows in one statement. Rows of every_doc come without their ID."""
    if not rows:
        return
    types = [row[2] for row in con.execute(f"PRAGMA table_info('{table}')").fetchall()]
    number = "nextval('doc_id'), " if table == "every_doc" else ""
    columns = ", ".join(f"unnest(?::{kind}[])" for kind in (types[1:] if number else types))
    con.execute(f"INSERT INTO {table} SELECT {number}* FROM (SELECT {columns})", [list(column) for column in zip(*rows, strict=True)])


def _insert_named(con, table: str, rows: list[dict]) -> None:
    """Adds rows that name their columns; the columns that no row names are null."""
    names = [name for _, name, *_ in con.execute(f"PRAGMA table_info('{table}')").fetchall()]
    if unknown := {name for row in rows for name in row}.difference(names):
        raise ValueError(f"{table} has no {', '.join(sorted(unknown))}")
    _insert(con, table, [tuple(row.get(name) for name in names) for row in rows])


def _passage(title: str, headings: tuple[str, ...], text: str) -> str:
    """What the search model reads for a claim: its page's title, its headings, and its text."""
    return f"{' > '.join(dict.fromkeys([title, *headings]))}: {text}"


def _model_name(model: meaning.Model | None) -> str:
    return model.name if model else ""


def _indexed(con) -> str:
    """The name of the search model the vectors come from."""
    found = con.execute("SELECT value FROM meta WHERE key = 'model'").fetchone()
    return found[0] if found else ""


def _size(con) -> int | None:
    """The size of the index's vectors, or None without any."""
    found = con.execute("SELECT len(v) FROM vector LIMIT 1").fetchone()
    return found[0] if found else None


def _unread(con, limit: int | None = None) -> list[str]:
    """Passages without a vector."""
    rows = con.execute(
        f"SELECT passage FROM ({READ}) WHERE passage NOT IN (SELECT passage FROM vector) ORDER BY passage"
        + (f" LIMIT {limit}" if limit else "")
    ).fetchall()
    return [passage for (passage,) in rows]


def _add_vectors(con, passages: Iterable[str], vectors: list[list[float]]) -> None:
    con.execute(
        "INSERT INTO vector SELECT p, v FROM (SELECT unnest(?::VARCHAR[]) AS p, unnest(?::FLOAT[][]) AS v) WHERE p NOT IN (SELECT passage FROM vector)",
        [list(passages), vectors],
    )


def _source_row(path: str, blob: str, envelope: bytes | None, change: str | None, status: str) -> tuple:
    fields: dict = {}
    if envelope:
        try:
            fields = json.loads(envelope)
        except ValueError:
            fields = {}
    origin = fields.get("origin") if isinstance(fields.get("origin"), dict) else {}
    return (
        path, blob, fields.get("sha256"), fields.get("received_at"), fields.get("channel"), fields.get("trust"),
        origin.get("preset"), origin.get("label"), origin.get("path"), origin.get("previous"), origin.get("project"), origin.get("modified_at"), origin.get("as_of"),
        origin.get("deleted") is True, origin.get("uncollected") is True, origin.get("device"), change, status, sender(fields), approvals.sets_rules(fields), fields.get("device_id"),
    )  # fmt: skip
