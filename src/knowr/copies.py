"""Copies of spaces that another knowr keeps: what one holds, and the index that answers from it.

A copy has a space's current claims and what's needed to find and show them. A source's text and path, notes, queued
sources, archived claims, and what claims said before are never in one."""

import hashlib
import json
import logging
import re
import secrets
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from itertools import batched
from pathlib import Path
from typing import Any

import duckdb

from knowr import files, meaning
from knowr.devices import Device
from knowr.index import FTS, READ, SCHEMA_VERSION, VECTOR_BATCH, Copied, Index, IndexBuildError, Snapshot, _add_vectors, _connect, _indexed, _insert_named, _log_of, _model_name, _new, _remove, _size
from knowr.instance import is_page_path
from knowr.pages import Claim, Page, Section, page_kind
from knowr.projects import _dashed, _home, HOME_NAME
from knowr.words import plain

log = logging.getLogger(__name__)

SCHEMA = "knowr.copy/1"
MAX_COPY = 256 * 1024 * 1024
"""The most bytes a copy may have."""


class CopyError(Exception):
    """An answer that isn't a copy of the space asked for."""


class NoCopy(IndexBuildError):
    """There's no copy of the space yet."""


# Making one


def packed(copy: dict) -> tuple[bytes, str]:
    """A copy as it's sent, and its ETag, which is the same for as long as the copy is."""
    body = json.dumps(copy, ensure_ascii=False, separators=(",", ":")).encode()
    return body, f'"{hashlib.sha256(body).hexdigest()}"'


def contents(snapshot: Snapshot, kind: str, name: Callable[[str | None], str], here: Device, made_for: Device | None = None) -> dict:
    """What a copy of a space holds. kind says whether it's a user's own or shared, name what to call who sent a source,
    here which device keeps the space, and made_for which one the copy is for."""
    con, config = snapshot.con, snapshot.config
    rows = con.execute(
        """
        SELECT v.page, d.section, s.path, v.claim_id, v.text, v.strength, v.recorded_from, v.valid_from, v.valid_until, v.edited IS NOT NULL,
            v.disputes
        FROM current_claim v JOIN doc d ON d.kind = 'claim' AND d.claim_id = v.claim_id AND d.page = v.page
        LEFT JOIN section s ON s.page = d.page AND s.ordinal = d.section
        QUALIFY row_number() OVER (PARTITION BY v.claim_id ORDER BY d.line_from) = 1
        ORDER BY v.page, d.section, d.line_from
        """
    ).fetchall()
    sources, cited = _sources(con, [row[3] for row in rows], name, here.id)
    there = {row[3] for row in rows}
    about = {path: (title, keywords, changed) for path, title, keywords, changed in con.execute("SELECT path, title, keywords, changed FROM page").fetchall()}
    pages: dict[str, dict] = {}
    places: dict[tuple[str, int], list[dict]] = {}
    for page, ordinal, path, claim_id, text, strength, recorded, valid_from, valid_until, by_hand, disputes in rows:
        if page not in pages:
            title, keywords, changed = about[page]
            pages[page] = {"path": page, "title": title, "keywords": list(keywords or ()), "changed": _time(changed or recorded), "sections": []}
        if (page, ordinal) not in places:
            places[page, ordinal] = []
            pages[page]["sections"].append({"path": list(path or ()), "claims": places[page, ordinal]})
        own, kept = cited.get(claim_id, ([], []))
        more = {"from": valid_from, "until": valid_until, "by_hand": by_hand, "disputes": sorted(there.intersection(disputes or ())), "keeps": kept}
        places[page, ordinal].append({"id": claim_id, "text": text, "strength": strength, "recorded": _time(recorded), "sources": own, **_given(more)})
    return {
        "schema": SCHEMA,
        "space": {"id": snapshot.space.id, "name": snapshot.space.name, "kind": kind, "description": config["description"]},
        "device": {"id": here.id, "name": here.name},
        **({"for": made_for.id} if made_for else {}),
        "ask": {"default_budget": config["ask"]["default_budget"]},
        "map": {key: config["map"][key] for key in ("enabled", "keywords", "summary")},
        "user_files": sorted(snapshot.user_files),
        "sources": sources,
        "pages": list(pages.values()),
    }


def _sources(con, claims: list[str], name: Callable[[str | None], str], here: str) -> tuple[list[dict], dict[str, tuple[list[int], list[int]]]]:
    """What a copy says of the sources of these claims, and each claim's own sources and the ones it keeps, by their
    place in the list. The places go by the order of the claims, so they say nothing about the sources' names."""
    order = {claim: number for number, claim in enumerate(claims)}
    rows = con.execute(
        """
        SELECT DISTINCT s.claim_id, s.raw_path, s.kept, r.sender, r.origin_preset, r.origin_device, r.origin_label, r.origin_project, r.trust,
            coalesce(r.sets_rules, false), r.received_at, r.origin_modified_at
        FROM claim_source s JOIN raw_source r ON r.path = s.raw_path WHERE list_contains(?, s.claim_id)
        """,
        [claims],
    ).fetchall()
    folder = _folders([project for (project,) in con.execute("SELECT DISTINCT origin_project FROM raw_source WHERE origin_project IS NOT NULL").fetchall()])
    rows.sort(key=lambda row: (order[row[0]], row[10] or "", row[1], row[2]))
    found: list[dict] = []
    places: dict[str, int] = {}
    cited: dict[str, tuple[list[int], list[int]]] = {}
    for claim_id, path, kept, sender, preset, device, label, project, trust, sets_rules, received, modified in rows:
        if path not in places:
            places[path] = len(found)
            more = {"author": name(sender), "preset": preset, "label": label, "project": folder.get(project), "trust": trust, "received": received, "modified": modified}
            found.append({"device": device or here, "sets_rules": sets_rules, **_given(more)})
        cited.setdefault(claim_id, ([], []))[bool(kept)].append(places[path])
    return found, cited


def _given(fields: dict) -> dict:
    """The fields that say something."""
    return {name: value for name, value in fields.items() if value}


def _folders(projects: Iterable[str]) -> dict[str, str]:
    """Each project's folder by its name alone. Claude Code names a project by its whole path with a dash for every
    slash, so where its folder's name starts is known only if a project collected under its path is the same one."""
    projects = list(projects)
    found = {}
    for project in projects:
        if re.search(r"[/\\]", project):
            name = re.split(r"[/\\]", _home(project).rstrip("/\\"))[-1]
            if name not in ("", "~"):
                found[project] = name
        elif not project.startswith(("-", "~")):
            found[project] = project
    known = {_dashed(_home(project)): name for project, name in found.items() if project != name}
    for project in projects:
        if project.startswith("-") and (name := known.get(HOME_NAME.sub("-", project)) or known.get(project)):
            found[project] = name
    return found


def _time(stored: datetime) -> str:
    return stored.isoformat(timespec="seconds")


# Reading one


def opened(body: bytes, space: str) -> dict:
    """The copy of this space that an answer holds, checked, with nothing in it that a terminal acts on."""
    try:
        copy = files.check(json.loads(body), "copy", "the copy")
    except (ValueError, files.FileError) as error:
        raise CopyError(f"what came isn't a copy of a space: {error}") from None
    if copy["space"]["id"] != space:
        raise CopyError(f"what came is a copy of space {copy['space']['id']}, not {space}")
    pages, claims = [page["path"] for page in copy["pages"]], [claim for page in copy["pages"] for section in page["sections"] for claim in section["claims"]]
    ids = [claim["id"] for claim in claims]
    lines = [copy["space"]["name"], copy["device"]["name"] or "", *pages, *(page["title"] for page in copy["pages"]), *(heading for page in copy["pages"] for section in page["sections"] for heading in section["path"]), *(claim["text"] for claim in claims)]
    times = [*(page["changed"] for page in copy["pages"]), *(claim["recorded"] for claim in claims)]
    days = [claim[name] for claim in claims for name in ("from", "until") if name in claim]
    for problem, wrong in (
        ("a page's path that isn't one", not all(is_page_path(path) and path == plain(path) and {"", ".", ".."}.isdisjoint(path.split("/")) for path in pages)),
        ("the same page or claim twice", len(set(pages)) < len(pages) or len(set(ids)) < len(ids)),
        ("a claim, title, or heading with more than one line", any("\n" in line or "\r" in line for line in lines)),
        ("a time or date that isn't one", not all(map(_is_time, times)) or not all(map(_is_day, days))),
        ("a claim from a source that isn't there", any(number >= len(copy["sources"]) for claim in claims for number in claim["sources"] + claim.get("keeps", []))),
    ):
        if wrong:
            raise CopyError(f"the copy has {problem}")
    return _plain(copy)


def _plain(value: Any) -> Any:
    """A part of a copy, with its text as plain() has it."""
    if isinstance(value, dict):
        return {name: _plain(one) for name, one in value.items()}
    return [_plain(one) for one in value] if isinstance(value, list) else plain(value) if isinstance(value, str) else value


def _is_time(when: str) -> bool:
    """Whether there's such a time, in every time zone."""
    try:
        moment = _stored(when)
        return moment - timedelta(days=1) < moment + timedelta(days=1)
    except (ValueError, OverflowError):
        return False


def _is_day(day: str) -> bool:
    try:
        return date.fromisoformat(day).isoformat() == day
    except ValueError:
        return False


class CopyIndex(Index):
    """An index filled from a copy, which reads like a space's own. Each copy makes a new file that takes the place of
    the one before in one step, so nothing that left the space stays in it."""

    repo = None

    def __init__(self, path: Path, space: str, model: Callable[[], meaning.Model | None] = meaning.load):
        self._begin(Copied(space, space), path, model)
        self._new_path = path.with_name(f"{path.stem}.new{path.suffix}")
        _remove(self._new_path)
        if path.exists():
            self._carry_over()
            with self._lock:
                self._known()

    @property
    def etag(self) -> str | None:
        """The ETag of the copy it holds, or None without one."""
        with self._lock:
            return self._known().get("main")

    @property
    def checked(self) -> datetime | None:
        """When the knowr that keeps the space last said that this is what it holds."""
        with self._lock:
            when = self._known().get("checked")
        return datetime.fromisoformat(when) if when else None

    def current(self, when: datetime) -> None:
        """Notes that the copy was still what the space holds at this time."""
        with self._lock:
            con = self._open()
            con.begin()
            con.execute("DELETE FROM meta WHERE key = 'checked'")
            con.execute("INSERT INTO meta VALUES ('checked', ?)", [when.astimezone(UTC).isoformat()])
            con.commit()

    def fill(self, copy: dict, etag: str | None, when: datetime, keep: bool = True) -> None:
        """Puts a copy in place of what the index had. The search model's vectors for claims that stayed are kept, unless
        keep is false, and it reads a few new ones first, or many in the background. Until then, reads get the copy before."""
        model, config = self.model(), _settings(copy)
        self._new_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        con = _new(self._new_path)
        try:
            con.begin()
            self._write(con, copy)
            if keep:
                self._keep_vectors(con, model)
            self._update_vectors(con, model, _model_name(model))
            con.execute(FTS)
            self._update_keywords(con, config["map"])
            meta = {"copy": json.dumps(copy, ensure_ascii=False), "main": etag or "", "name": copy["space"]["name"], "kind": copy["space"]["kind"], "kept_on": copy["device"]["name"] or "another device", "for": copy.get("for", ""), "config": json.dumps(config, sort_keys=True), "user_files": json.dumps(copy["user_files"]), "model": _model_name(model), "checked": when.astimezone(UTC).isoformat()}
            con.executemany("INSERT INTO meta VALUES (?, ?)", list(meta.items()))
            con.commit()
            con.close()
            with self._lock:
                self._dropped += 1
                self._close()
                _log_of(self.path).unlink(missing_ok=True)
                self._new_path.replace(self.path)
                self._unread = None
                self._refresh()
        finally:
            con.close()
            _remove(self._new_path)

    def drop(self) -> None:
        """Deletes the copy, with its index and vectors."""
        with self._lock:
            self._dropped += 1
            self._close()
            _remove(self.path)
            self._config, self._user_files, self._unread, self.progress = {}, (), None, (0, 0)

    def rebuild(self) -> None:
        """Has the search model read the copy again. Its claims come only from the knowr that keeps the space."""
        self.reread()

    def _carry_over(self) -> None:
        """Fills the index again from the copy in it, if an earlier version made its tables."""
        try:
            con = _connect(self.path)
            try:
                meta = dict(con.execute("SELECT key, value FROM meta").fetchall())
            finally:
                con.close()
            if meta.get("schema") == SCHEMA_VERSION or "copy" not in meta:
                return
            copy, etag, when = opened(meta["copy"].encode(), self.space.id), meta["main"], datetime.fromisoformat(meta["checked"])
        except (duckdb.Error, CopyError, KeyError, ValueError) as error:
            log.warning("the copy of space %s can't be used (%s); it will be fetched again", self.space.id, error)
            return
        self.fill(copy, etag, when, keep=False)

    def _known(self) -> dict[str, str]:
        """What the file says of the copy it holds."""
        if self._con is None and not self.path.exists():
            return {}
        meta = dict(self._open().execute("SELECT key, value FROM meta WHERE key <> 'copy'").fetchall())
        if "main" in meta:
            self.space = Copied(self.space.id, meta["name"], meta["kind"], meta["kept_on"], meta.get("for") or None)
        return meta

    def _refresh(self) -> None:
        """Makes the vectors match the search model. The claims change only when a copy comes."""
        meta = self._known()
        if "main" not in meta:
            raise NoCopy(f"there's no copy of space {self.space.name} yet")
        con, model = self._open(), self.model()
        self._config, self._user_files = json.loads(meta["config"]), tuple(json.loads(meta["user_files"]))
        if model and model.dimensions and _size(con) not in (None, model.dimensions):
            meta["model"] = ""
        if meta["model"] != _model_name(model):
            con.begin()
            try:
                self._update_vectors(con, model, meta["model"])
                con.execute("UPDATE meta SET value = ? WHERE key = 'model'", [_model_name(model)])
                con.commit()
            except BaseException:
                self._unread = None
                con.rollback()
                raise
        elif self._unread is None:
            self._count(con, model)
        self._read_on(model)

    def _keep_vectors(self, con, model: meaning.Model | None) -> None:
        """Brings over the vectors this model made for what's still there."""
        if model is None:
            return
        wanted = [passage for (passage,) in con.execute(READ).fetchall()]
        for batch in batched(wanted, VECTOR_BATCH):
            with self._lock:
                if not self._known() or _indexed(self._con) != model.name:
                    return
                rows = self._con.execute("SELECT passage, v FROM vector WHERE list_contains(?, passage)", [list(batch)]).fetchall()
            if rows and (model.dimensions is None or len(rows[0][1]) == model.dimensions):
                _add_vectors(con, [passage for passage, _ in rows], [vector for _, vector in rows])

    def _write(self, con, copy: dict) -> None:
        """Fills a new index's tables. A source gets a random name, which has no meaning anywhere else."""
        names = [f"copied/{secrets.token_hex(16)}" for _ in copy["sources"]]
        _insert_named(con, "raw_source", [
            {
                "path": name, "received_at": source.get("received"), "trust": source.get("trust"), "origin_preset": source.get("preset"),
                "origin_label": source.get("label"), "origin_project": source.get("project"), "origin_modified_at": source.get("modified"),
                "origin_deleted": False, "origin_uncollected": False, "origin_device": source["device"], "status": "applied",
                "sender": source.get("author"), "sets_rules": source["sets_rules"],
            }
            for name, source in zip(names, copy["sources"], strict=True)
        ])  # fmt: skip
        claims = [(page, section, claim) for page in copy["pages"] for section in page["sections"] for claim in section["claims"]]
        _insert_named(con, "fact_claim_version", [
            {
                "claim_id": claim["id"], "page": page["path"], "section": section["path"], "text": claim["text"], "valid_from": claim.get("from"),
                "valid_until": claim.get("until"), "recorded_from": _stored(claim["recorded"]), "said_from": _stored(claim["recorded"]),
                "status": "current", "strength": claim["strength"], "disputes": claim.get("disputes", []), "trimmed": False,
                "edited": _stored(claim["recorded"]) if claim.get("by_hand") else None,
            }
            for page, section, claim in claims
        ])  # fmt: skip
        _insert_named(con, "claim_source", [
            {"claim_id": claim["id"], "raw_path": names[number], "kept": kept}
            for _, _, claim in claims for kept, numbers in ((False, claim["sources"]), (True, claim.get("keeps", []))) for number in numbers
        ])  # fmt: skip
        self._write_pages(con, {page["path"]: laid_out(page) for page in copy["pages"]}, {page["path"]: (None, _stored(page["changed"])) for page in copy["pages"]})


def _settings(copy: dict) -> dict:
    """The space's config as far as answering needs it. A copy has no queued sources."""
    return {"description": copy["space"]["description"], "ask": {**copy["ask"], "include_queued": False}, "map": copy["map"]}


def _stored(when: str) -> datetime:
    return datetime.fromisoformat(when)


def laid_out(entry: dict) -> Page:
    """A copy's page, with its claims under their headings as on the page they came from."""
    lines = [f"# {entry['title']}", ""]
    starts: list[tuple[tuple[str, ...], int | None, int]] = [((), None, 1)]
    claims = []
    before: tuple[str, ...] = ()
    for section in entry["sections"]:
        path = tuple(section["path"])
        shared = next((depth for depth, pair in enumerate(zip(before, path, strict=False)) if pair[0] != pair[1]), min(len(before), len(path)))
        for depth in range(min(shared, len(path) - 1) if path else 0, len(path)):
            lines += [*([""] if lines[-1] else []), f"{'#' * min(depth + 2, 6)} {path[depth]}", ""]
            starts.append((path[: depth + 1], len(lines) - 1, len(lines) - 1))
        for claim in section["claims"]:
            lines.append(f"- {claim['text']}[^{claim['id']}]")
            claims.append(Claim(claim["id"], claim["text"], path, len(lines), None))
        before = path
    ends = [start - 1 for _, _, start in starts[1:]] + [len(lines)]
    sections = [Section(path, heading, start, end) for (path, heading, start), end in zip(starts, ends, strict=True)]
    return Page(entry["path"], page_kind(entry["path"]), entry["title"], None, None, tuple(entry.get("keywords", ())), lines, sections, claims)
