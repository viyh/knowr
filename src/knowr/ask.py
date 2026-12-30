"""ask: passages, the topic map, and whole pages from the index of one space or several, within a token budget."""

import math
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, time, timedelta
from itertools import zip_longest
from pathlib import PurePosixPath
from typing import TYPE_CHECKING

from knowr import edits, projects
from knowr.changes import first_line
from knowr.index import Index, Snapshot, local_time, stored_time
from knowr.instance import is_page_path
from knowr.meaning import Model, Unavailable
from knowr.pages import CLAIM, claim_kind, main_page
from knowr.shared import PRESET
from knowr.words import plural, series

if TYPE_CHECKING:
    from knowr.places import Place

MAX_BUDGET = 100_000
MAX_ITEMS = 2000
MAX_MIN_TERMS = 10
LINE_LIMIT = 300
SOURCE_LINE_LIMIT = 120
SOURCE_HEAD_LINES = 40
MORE_SOURCES = 8
MORE_LIMIT = 10
SUMMARY_LIMIT = 400
RULES_SHARE = 0.5
"""The share of a no-query answer's budget the standing rules may use; the table of contents gets the rest."""
RULES = ("this project's own page", "the person's own instructions", "the space's policy pages", "the person's instructions that you already have")
"""Where standing rules come from, in the order they're shown."""
KEYWORD_WEIGHT = 2.0
PROJECT_WEIGHT = 1.25
"""How much more what belongs to the session's project scores."""
MEANING_TOP = 20
"""The most claims a query finds by meaning."""
MEANING_WEIGHT = 8.0
"""How much a claim's rank by meaning counts, next to its rank by words."""
CLOSE_SHARE = 0.7
"""How close to the query's meaning a claim must be, as a share of the closest one."""
GAPS_LIMIT = 10
"""The most words an answer lists as found nowhere."""
RANK_OFFSET = 60
"""Added to each rank before taking its reciprocal."""
PROJECT_PAGES = 10
"""The most pages of the session's project a table of contents lists when it has no room for every page."""
OLD = timedelta(days=7)
"""How long ago a copy was last known to be current for an answer from it to say so."""
CONTRACTION = re.compile(r"\b\w+n['’]t\b|['’](?:ll|ve)\b", re.I)
"""Everyday words whose pieces, such as the don of don't, would count as words of a query."""
SOURCES = "queued sources"
# Sources a newer source from the same origin replaces; ask shows only the newest.
HIDDEN = (
    "SELECT origin_previous FROM raw_source WHERE origin_previous IS NOT NULL UNION ALL SELECT path FROM raw_source WHERE origin_deleted"
)
MAP_OFF = "The topic map is off for this space. Ask with a query, or fetch a page."
POOL = ThreadPoolExecutor(8, "ask")
"""Searches several spaces at the same time."""


class AskError(Exception):
    """A request ask can't answer, such as an unknown page."""


def tokens(text: str) -> int:
    """Estimated tokens: characters divided by 4."""
    return math.ceil(len(text) / 4)


def ask(places: "Index | Sequence[Place]", query: str | None = None, *, page: str | None = None, map: bool = False, budget: int | None = None) -> str:
    """Answers from the index: passages for a query, the map with no query or with map, or a whole page."""
    return answer(places, query, page=page, map=map, budget=budget).text


@dataclass(frozen=True)
class Answer:
    """ask's text, and how much it found: for a query, the items that matched; for the map, pages plus queued sources.
    shown lists the items the text shows: for a query, best first; with no query, the standing rules in page order.
    claims, pages, and sources name what it shows, but for what a map only lists, and close says whether a search found
    anything close to what was asked, if that was checked. spaces has the IDs of the spaces it's from, or of all that were
    asked when it shows nothing."""

    text: str
    found: int | None
    shown: tuple["Item", ...] = ()
    claims: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    close: bool | None = None
    spaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Read:
    """A space that an answer is from, as it is now, and the session's project there."""

    snapshot: Snapshot
    id: str
    name: str
    kind: str
    rules: bool
    kept_on: str | None
    checked: datetime | None = None
    shared_by: str | None = None
    project: projects.Project | None = None

    @property
    def current(self) -> bool:
        """Whether it has only what holds now, with no history or sources: a shared space, or a copy."""
        return bool(self.kept_on) or self.snapshot.repo is None


@contextmanager
def _reading(places: "Index | Sequence[Place]") -> Iterator[list[Read]]:
    """Every place, in its order, read at the same moment. Indexes are locked in the order of their spaces' IDs, so two
    answers never wait for each other."""
    if isinstance(places, Index):
        with places.reading() as snapshot:
            yield [Read(snapshot, places.space.id, places.space.name, "device", True, None)]
        return
    with ExitStack() as stack:
        found = {place.id: stack.enter_context(place.index.reading()) for place in sorted(places, key=lambda place: place.id)}
        yield [Read(found[place.id], place.id, place.name, place.kind, place.rules, place.kept_on, place.checked, place.shared_by) for place in places]


def _labels(reads: list[Read]) -> dict[str, str]:
    """What goes before a page's path in each space: the space's name, if there are several."""
    return {read.id: f"{read.name}: " if len(reads) > 1 else "" for read in reads}


@dataclass(frozen=True)
class Narrow:
    """What a search keeps of what it finds: everything, unless something is set."""

    show: str | None = None
    """claims, or queued for sources that aren't claims yet."""
    kind: str | None = None
    """What the page is for, such as policy."""
    since: datetime | None = None
    """When a claim was recorded, a page's text changed, or a source arrived, at the earliest."""
    exact: bool = False
    """Only text that has the query in it as written."""
    related: bool = True
    """Whether to also search by meaning."""
    archived: bool = False
    """Whether to also search what's archived."""


def answer(
    places: "Index | Sequence[Place]",
    query: str | None = None,
    *,
    page: str | None = None,
    map: bool = False,
    budget: int | None = None,
    min_terms: int = 1,
    as_of: str | None = None,
    folder: str | None = None,
    narrow: Narrow | None = None,
    archived: bool = False,
    agent: str | None = None,
    device: str | None = None,
    public: str | None = None,
) -> Answer:
    """ask, with a count of what it found. With min_terms, a query matches only items that have that many of its words,
    in their text, their headings, or their page's title or keywords, or claims close to it in meaning; when only one
    word counts, it must be what the page or queued source is about, and when none does, nothing matches. With as_of, a
    date, it answers from the claims as they stood then. With folder, the one an agent's session is in, what belongs to
    that project ranks higher. With narrow, a query keeps only some of what it finds. With archived, a query also
    finds archived claims, and a page is shown with them. agent names the session's agent, such as codex, and
    device has the ID of the one it's on, unless knowr runs there, so the standing rules it loads itself come last.
    places are the spaces to answer from, in the order their rules come. public is the folder that the session's is
    in whose files other people can read, if there's one. Only what belongs to its project is found there, beside the
    standing rules."""
    query = " ".join((query or "").split())
    if page is not None and (query or map):
        raise AskError("ask takes a page or a query, not both")
    day = _day(as_of, page is not None or map)
    _check_options(query, page, map, day, folder, archived, budget, min_terms)
    found = None
    shown: tuple[Item, ...] = ()
    named: tuple[list[str], list[str], list[str]] | None = None
    narrow = narrow or Narrow(archived=archived)
    by_meaning = query and not map and day is None and narrow.related and not narrow.exact
    model, vector = _vector(places, query) if by_meaning else (None, None)
    with _reading(places) as reads:
        if folder:
            own = projects.find([read.snapshot.con for read in reads], folder, public)
            reads = [replace(read, project=project) for read, project in zip(reads, own, strict=True)]
        budget = budget or reads[0].snapshot.config["ask"]["default_budget"]
        spaces = [read.id for read in reads]
        old = {} if day else _old(reads)
        room = max(1, budget - tokens("\n\n".join(["", *old.values()]))) if old else budget
        if day is not None:
            header = f'ask "{query}" --as-of {day}' if query else f"ask --as-of {day}"
            body, found, then = _as_of(reads, query, day, room)
            named = [row[0] for _, row in then], [row[1] for _, row in then], []
            spaces = [space for space, _ in then] or spaces
        elif page is not None:
            header = f"ask --page {page}"
            read = _having(reads, page)
            body, claims = _whole_page(read, _labels(reads)[read.id], page, room, archived)
            named = (claims, [page], []) if is_page_path(page) else ([], [], [page])
            spaces = [read.id]
        elif not query:
            header = "ask"
            body, found, shown = _start(reads, room, agent, device, bool(public))
        elif map:
            header, body = f'ask --map "{query}"', _map(reads, query, room)
        else:
            body, found, shown = _search(reads, query, room, min_terms, narrow, model, vector, bool(public))
            header = f'ask "{query}"'
            spaces = [item.space for item in shown] or spaces
        body = "\n\n".join([body, *(old[space] for space in dict.fromkeys(spaces) if space in old)])
    if named is None:
        named = [item.claim_id for item in shown if item.claim_id], [item.page for item in shown if item.page], [item.raw_path for item in shown if item.raw_path]
    claims, pages, sources = (tuple(dict.fromkeys(names)) for names in named)
    return Answer(f"{header} (budget {budget}, used {tokens(body)})\n\n{body}", found, shown, claims, pages, sources, spaces=tuple(dict.fromkeys(spaces)))


def _day(as_of: str | None, whole: bool) -> date | None:
    """The day that as_of names. whole says whether a page or the map was asked for, which it doesn't go with."""
    if as_of is None:
        return None
    if whole:
        raise AskError("as_of works with a query, or alone for every claim then; not with page or map")
    with suppress(ValueError):
        if len(as_of) == 10:
            return date.fromisoformat(as_of)
    raise AskError(f"as_of must be a date such as 2026-12-01, not {as_of!r}")


def _check_options(query: str, page: str | None, map: bool, day: date | None, folder: str | None, archived: bool, budget: int | None, min_terms: int) -> None:
    if folder is not None:
        if page is not None or map or day is not None:
            raise AskError("folder works with a query, or alone; not with page, map, or as_of")
        if not folder.startswith("/") or len(folder) > projects.MAX_FOLDER:
            raise AskError(f"folder must be an absolute path of at most {projects.MAX_FOLDER} characters")
    if archived and (map or day is not None or not (query or page is not None)):
        raise AskError("archived works with a query or a page; not alone, or with map or as_of")
    if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or not 1 <= budget <= MAX_BUDGET):
        raise AskError(f"budget must be a whole number from 1 to {MAX_BUDGET}")
    if isinstance(min_terms, bool) or not isinstance(min_terms, int) or not 1 <= min_terms <= MAX_MIN_TERMS:
        raise AskError(f"min_terms must be a whole number from 1 to {MAX_MIN_TERMS}")


def _as_of(reads: list[Read], query: str, day: date, budget: int) -> tuple[str, int, list[tuple[str, tuple]]]:
    """Claims as they stood at the end of a day (local time), from each index's history, with what has become of each
    since, how many there are, and the rows it shows, each with its space. The full-text index holds only the present, so
    claims are ranked by how many of the query's words they contain. A copy has no history, so it's left out."""
    end = stored_time(datetime.combine(day + timedelta(days=1), time()))
    found: list[tuple[int, str, tuple]] = []
    titles: dict[tuple[str, str], str] = {}
    for read in reads:
        if read.current:
            continue
        con = read.snapshot.con
        rows = con.execute(
            """
            SELECT v.claim_id, v.page, v.section, v.text, v.strength, v.valid_from, v.valid_until, v.said_from,
                   now.status, now.replaced_by, now.recorded_from, now.text
            FROM fact_claim_version v
            LEFT JOIN fact_claim_version now ON now.claim_id = v.claim_id AND now.recorded_to IS NULL
            WHERE v.status = 'current' AND v.recorded_from < ? AND (v.recorded_to IS NULL OR v.recorded_to >= ?)
            ORDER BY v.page, v.section, v.recorded_from, v.claim_id
            """,
            [end, end],
        ).fetchall()
        scores = [0] * len(rows)
        if query:
            stems = {term for _, term in con.execute("SELECT raw_term, term FROM fts_main_every_doc.analyze_text(?)", [query]).fetchall()}
            scores = [len(words) for words in _words(con, [row[3] for row in rows], stems)]
        found += [(score, read.id, row) for score, row in zip(scores, rows, strict=True) if score or not query]
        titles |= {(read.id, path): title for path, title in con.execute("SELECT path, title FROM every_page").fetchall()}
    found.sort(key=lambda entry: -entry[0])
    rows = [(space, row) for _, space, row in found]
    left_out = _copies(reads, "past claims")
    if not rows:
        return "\n\n".join(["No claims matched then." if query else "No claims then.", *left_out]), 0, []
    labels = _labels(reads)

    def render(count: int) -> str:
        shown = rows[:count]
        blocks = []
        for place in dict.fromkeys((space, row[1]) for space, row in shown):
            space, page = place
            lines = [f"## {labels[space]}{page}: {titles[place]}" if place in titles else f"## {labels[space]}{page}"]
            current = None
            for row in sorted((row for other, row in shown if (other, row[1]) == place), key=lambda row: (row[2], row[7], row[0])):
                if row[2] and tuple(row[2]) != current:
                    lines.append(f"### {' > '.join(row[2])}")
                current = tuple(row[2])
                lines.append(f"- {_clip(row[3])} {_then_tag(row)}")
            blocks.append("\n".join(lines))
        if count < len(rows):
            blocks.append(f"More: {plural(len(rows) - count, 'claim')}")
        return "\n\n".join(blocks + left_out)

    count = _fit_count(render, len(rows), budget)
    return render(count), len(rows), rows[:count]


def _copies(reads: list[Read], lacks: str) -> list[str]:
    """A line for each shared space and copy among them, naming what it lacks."""
    return [f"{read.name} is a copy without {lacks}; {read.kept_on} keeps the space." if read.kept_on else f"{read.name} is a shared space, without {lacks}." for read in reads if read.current]


def _old(reads: list[Read]) -> dict[str, str]:
    """By space, a line for each copy that hasn't been known to be current for a while, with its age."""
    now = datetime.now(UTC)
    return {
        read.id: f"{read.name} is a copy from {plural((now - read.checked).days, 'day')} ago; {read.kept_on} keeps the space."
        for read in reads
        if read.kept_on and read.checked and now - read.checked >= OLD
    }


def _then_tag(row: tuple) -> str:
    claim_id, _, _, text, strength, valid_from, valid_until, recorded, status, by, changed, now_text = row
    parts = [claim_id, strength]
    if valid_from:
        parts.append(f"from {valid_from}")
    if valid_until:
        parts.append(f"until {valid_until}")
    if not valid_from:
        parts.append(f"recorded {local_time(recorded):%Y-%m-%d}")
    tag = ", ".join(parts)
    if status == "replaced":
        tag += f"; replaced by {by} on {local_time(changed):%Y-%m-%d}"
    elif status == "removed":
        tag += f"; {status} on {local_time(changed):%Y-%m-%d}"
    elif status == "archived":
        tag += f"; archived on {local_time(changed):%Y-%m-%d}"
    elif now_text != text:
        tag += f"; reworded on {local_time(changed):%Y-%m-%d}"
    return f"[{tag}]"

def summary(index: Index) -> str | None:
    """One line about the space for the MCP server instructions: its description and largest folders."""
    with index.reading() as snapshot:
        settings = snapshot.config["map"]
        if not (settings["enabled"] and settings["summary"]):
            return None
        folders: dict[str, int] = {}
        for (path,) in snapshot.con.execute("SELECT path FROM page").fetchall():
            folders[_folder(path)] = folders.get(_folder(path), 0) + 1
        description = _clip(" ".join(snapshot.config["description"].split()))
        line = f"{snapshot.space.name}: {description}" if description else f"{snapshot.space.name}:"
        listed = []
        for folder, count in sorted(folders.items(), key=lambda item: (-item[1], item[0])):
            candidate = listed + [f"{folder} ({plural(count, 'page')})"]
            if len(f"{line} Largest folders: {', '.join(candidate)}.") > SUMMARY_LIMIT:
                break
            listed = candidate
        return f"{line} Largest folders: {', '.join(listed)}." if listed else line


@dataclass
class Item:
    """Something ask can show: a claim, a section's uncited text, or a line of a queued source."""

    kind: str
    page: str | None
    section: int | None
    claim_id: str | None
    raw_path: str | None
    line: int
    text: str
    score: float
    has_all: bool = False
    """Whether it has every word of the query."""
    by_meaning: bool = False
    """Whether it was found by meaning alone."""
    space: str = ""
    """The ID of the space it's in."""


@dataclass
class Match:
    """Everything a query matched, scored, with pages ranked by their best item."""

    items: list[Item]
    pages: dict[str, float]
    page_words: dict[str, set[str]]
    section_words: dict[tuple[str, int], set[str]]
    section_scores: dict[tuple[str, int], float]
    terms: list[tuple[str, str]]


@dataclass
class Look:
    """What a search finds in one space."""

    match: Match
    near: list[Item] | None = None
    """The claims closest in meaning, closest first; None when it wasn't searched by meaning."""
    close: dict[str, float] = field(default_factory=dict)
    """How close in meaning each claim is."""
    asked: projects.Project | None = None
    """The session's project, if the query can be about it."""
    gaps: list[str] = field(default_factory=list)


def _search(
    reads: list[Read], query: str, budget: int, min_terms: int, narrow: Narrow, model: Model | None, vector: list[float] | None, public: bool
) -> tuple[str, int, tuple[Item, ...]]:
    """What a query finds in every space, as text, how much there is, and the items the text shows, best first."""
    notes = min_terms > 1

    def look(read: Read) -> Look:
        return _look(read, query, min_terms, narrow, model, vector, public)

    looks = list(POOL.map(look, reads)) if len(reads) > 1 else [look(reads[0])]
    items = _together(reads, looks, model.cutoff(notes) if model else 0.0, notes)
    gaps = [] if public else [word for word in looks[0].gaps if all(word in look.gaps for look in looks)]
    left_out = _copies(reads, "archived claims") if narrow.archived else []
    body, shown = _passages(reads, items, looks[0].match.terms, budget - tokens("\n\n".join(left_out)), gaps)
    return "\n\n".join([body, *left_out]), len(items), shown


def _look(read: Read, query: str, min_terms: int, narrow: Narrow, model: Model | None, vector: list[float] | None, public: bool) -> Look:
    """What one space has for a query. With public, that's only what belongs to the session's project."""
    snapshot, project, notes = read.snapshot, read.project, min_terms > 1
    sources = snapshot.config["ask"]["include_queued"] or narrow.show == "queued"
    look = Look((_exact if narrow.exact else _match)(snapshot, query, sources, narrow.archived), asked=project if project and project.asked(query) else None)
    match, narrowed, own = look.match, _keeps(snapshot, narrow), _from_here(read)

    def keeps(item: Item) -> bool:
        return narrowed(item) and (item.claim_id or item.raw_path) not in own and (not public or bool(project and project.holds(item.page, item.claim_id, item.raw_path)))

    match.items = [item for item in match.items if keeps(item)]
    if look.asked:
        _favor(match, look.asked)
    _keep_enough_terms(snapshot, match, min_terms)
    if model and vector and snapshot.vectors == model.name and (match.terms or not notes):
        look.near = _near(snapshot, vector, model.cutoff(notes), keeps, narrow.archived)
        look.close = _closeness(snapshot, vector, [*match.items, *look.near])
    if not notes and not narrow.exact:
        look.gaps = _gaps(snapshot, match, narrow.archived)
    for item in [*match.items, *(look.near or [])]:
        item.space = read.id
    return look


def _from_here(read: Read) -> set[str]:
    """The claims and queued sources that a space has only because the asking device shared them, so its own space has them
    too. A claim that a person wrote over, or that disputes another, isn't one."""
    if not read.shared_by:
        return set()
    rows = read.snapshot.con.execute(
        """
        WITH shared AS (SELECT path, status FROM raw_source WHERE origin_preset = ? AND origin_device = ?)
        SELECT claim_id FROM claim_source JOIN kept_claim USING (claim_id) WHERE edited IS NULL AND len(coalesce(disputes, [])) = 0
        GROUP BY claim_id HAVING bool_and(raw_path IN (SELECT path FROM shared))
        UNION ALL SELECT path FROM shared WHERE status <> 'applied'
        """,
        [PRESET, read.shared_by],
    ).fetchall()
    return {name for (name,) in rows}


def _together(reads: list[Read], looks: list[Look], cutoff: float, notes: bool) -> list[Item]:
    """What every space has for a query, best first. How well words match can't be compared between spaces, so their lists
    are merged by rank, and by meaning where ranks are equal. How close a meaning is can be."""
    spaces = {read.id: (order, look) for order, (read, look) in enumerate(zip(reads, looks, strict=True))}

    def raised(item: Item, score: float) -> float:
        asked = spaces[item.space][1].asked
        return score * PROJECT_WEIGHT if asked and asked.holds(item.page, item.claim_id, item.raw_path) else score

    def place(entry: tuple[int, Item]) -> tuple:
        rank, item = entry
        order, look = spaces[item.space]
        return rank, -raised(item, look.close.get(item.claim_id, 0.0)), -item.score, order

    items = [item for _, item in sorted(((rank, item) for look in looks for rank, item in enumerate(look.match.items)), key=place)]
    if all(look.near is None for look in looks):
        return items
    near = sorted((item for look in looks for item in look.near or []), key=lambda item: -item.score)[:MEANING_TOP]
    for item in near:
        item.score = raised(item, item.score)
    close = {(space, claim): score for space, (_, look) in spaces.items() for claim, score in look.close.items()}
    return _strong(_merged(items, sorted(near, key=lambda item: -item.score)), close, cutoff, notes)


def _match(snapshot: Snapshot, query: str, with_sources: bool = False, archived: bool = False) -> Match:
    con = snapshot.con
    query = CONTRACTION.sub(" ", query)
    terms = list(dict.fromkeys(con.execute("SELECT raw_term, term FROM fts_main_every_doc.analyze_text(?)", [query]).fetchall()))
    hits = con.execute(
        f"""
        SELECT id, kind, page, section, raw_path, line_from, text, score FROM (
            SELECT *, fts_main_every_doc.match_bm25(id, ?) AS score FROM {_docs(archived)}
        ) WHERE score IS NOT NULL AND (kind <> 'source' OR raw_path NOT IN ({HIDDEN}))
        """,
        [query],
    ).fetchall()
    page_hits = [hit for hit in hits if hit[1] != "source"]
    pages = sorted({hit[2] for hit in page_hits})
    paths = _section_paths(con, pages)
    found = _words(con, [hit[6] for hit in page_hits], {term for _, term in terms})
    own: dict[int, float] = {}
    page_scores: dict[str, float] = {}
    heading_scores: dict[tuple[str, int], float] = {}
    page_words: dict[str, set[str]] = {page: set() for page in pages}
    section_words: dict[tuple[str, int], set[str]] = {}
    for (doc_id, kind, page, section, _, _, _, score), words in zip(page_hits, found, strict=True):
        if kind == "title":
            page_scores[page] = page_scores.get(page, 0.0) + score
        elif kind == "keywords":
            page_scores[page] = page_scores.get(page, 0.0) + KEYWORD_WEIGHT * score
        elif kind == "heading":
            heading_scores[(page, section)] = score
        else:
            own[doc_id] = score
        if kind in ("title", "keywords") or not paths.get((page, section)):
            page_words[page] |= words
        else:
            section_words.setdefault((page, section), set()).update(words)
    context = _context(paths, page_scores, heading_scores)
    items: list[Item] = []
    if pages:
        rows = con.execute(
            f"SELECT id, kind, page, section, claim_id, line_from, text FROM {_docs(archived)} WHERE kind IN ('claim', 'prose') AND list_contains(?, page)",
            [pages],
        ).fetchall()
        for doc_id, kind, page, section, claim_id, line, text in rows:
            score = round(own.get(doc_id, 0.0) + context.get((page, section), page_scores.get(page, 0.0)), 6)
            if score > 0:
                items.append(Item(kind, page, section, claim_id, None, line, text, score))
    best: dict[tuple[str, int], float] = {}
    for item in items:
        key = (item.page, item.section)
        best[key] = max(best.get(key, 0.0), item.score)
    page_rank = {page: round(page_scores.get(page, 0.0), 6) for page in pages}
    for key, score in list(best.items()) + [(key, round(value, 6)) for key, value in context.items()]:
        page_rank[key[0]] = max(page_rank.get(key[0], 0.0), score)
    section_scores = {key: max(best.get(key, 0.0), round(context.get(key, 0.0), 6)) for key in section_words}
    sources = []
    if with_sources:
        sources = [Item("source", None, None, None, raw_path, line, text, round(score, 6))
                  for _, kind, _, _, raw_path, line, text, score in hits if kind == "source"]  # fmt: skip
    items.sort(key=lambda item: (-item.score, item.page or "", item.section or 0, item.line))
    sources.sort(key=lambda item: (-item.score, item.raw_path or "", item.line))
    return Match(_ranked(items, sources), page_rank, page_words, section_words, section_scores, terms)


def _docs(archived: bool) -> str:
    """The table a search reads: with what's archived, or without."""
    return "every_doc" if archived else "doc"


def _ranked(items: list[Item], sources: list[Item]) -> list[Item]:
    """Page items and source lines in one ranking, page items first on equal scores."""
    ranked = [(item.score, 0, index, item) for index, item in enumerate(items)]
    ranked += [(item.score, 1, index, item) for index, item in enumerate(sources)]
    ranked.sort(key=lambda entry: (-entry[0], entry[1], entry[2]))
    return [entry[3] for entry in ranked]


def _section_paths(con, pages: list[str]) -> dict[tuple[str, int], tuple[str, ...]]:
    if not pages:
        return {}
    rows = con.execute("SELECT page, ordinal, path FROM section WHERE list_contains(?, page) ORDER BY page, ordinal", [pages])
    return {(page, ordinal): tuple(path) for page, ordinal, path in rows.fetchall()}


def _context(paths, page_scores, heading_scores) -> dict[tuple[str, int], float]:
    """Each section's share of its page's title and keyword scores and of its own and enclosing headings."""
    context: dict[tuple[str, int], float] = {}
    last: dict[tuple[str, tuple[str, ...]], int] = {}
    for (page, ordinal), path in paths.items():
        last[(page, path)] = ordinal
        score = page_scores.get(page, 0.0)
        for depth in range(1, len(path) + 1):
            enclosing = last.get((page, path[:depth]))
            if enclosing is not None:
                score += heading_scores.get((page, enclosing), 0.0)
        context[(page, ordinal)] = score
    return context


def _words(con, texts: list[str], stems: set[str]) -> list[set[str]]:
    """The query stems each text contains."""
    if not texts:
        return []
    rows = con.execute(
        """
        SELECT i, list(stem(word, 'porter')) FROM (
            SELECT i, unnest(fts_main_every_doc.tokenize(t)) AS word
            FROM (SELECT unnest(?::VARCHAR[]) AS t, generate_subscripts(?::VARCHAR[], 1) AS i)
        ) WHERE word <> '' GROUP BY i
        """,
        [texts, texts],
    ).fetchall()
    found = {i: set(words) & stems for i, words in rows}
    return [found.get(i, set()) for i in range(1, len(texts) + 1)]


def _exact(snapshot: Snapshot, query: str, with_sources: bool, archived: bool = False) -> Match:
    """What has the query's text in it as written, ignoring case and line breaks."""
    con = snapshot.con
    rows = con.execute(
        f"""
        SELECT kind, page, section, claim_id, raw_path, line_from, text, coalesce(fts_main_every_doc.match_bm25(id, ?), 0) AS score FROM {_docs(archived)}
        WHERE kind IN ('claim', 'prose', 'source') AND contains(lower(regexp_replace(text, '\\s+', ' ', 'g')), lower(?))
            AND (kind <> 'source' OR raw_path NOT IN ({HIDDEN}))
        ORDER BY score DESC, page, section, raw_path, line_from
        """,
        [query, query],
    ).fetchall()
    found = [Item(*row) for row in rows if row[0] != "source" or with_sources]
    terms = list(dict.fromkeys(con.execute("SELECT raw_term, term FROM fts_main_every_doc.analyze_text(?)", [query]).fetchall()))
    return Match(_ranked([item for item in found if item.kind != "source"], [item for item in found if item.kind == "source"]), {}, {}, {}, {}, terms)


def _keeps(snapshot: Snapshot, narrow: Narrow) -> Callable[[Item], bool]:
    """Whether an item is among what the search is narrowed to."""

    def those(query: str, value: str | datetime) -> set[str]:
        return {name for (name,) in snapshot.con.execute(query, [value]).fetchall()}

    kinds = {"claims": ("claim",), "queued": ("source",)}.get(narrow.show or "", ("claim", "prose", "source"))
    pages = those("SELECT path FROM every_page WHERE kind = ?", narrow.kind) if narrow.kind else None
    recent: dict[str, set[str]] = {}
    if narrow.since:
        since = stored_time(narrow.since)
        recent = {
            "claim": those("SELECT claim_id FROM kept_claim WHERE recorded_from >= ?", since),
            "prose": those("SELECT path FROM every_page WHERE changed >= ?", since),
            "source": those("SELECT path FROM raw_source WHERE CAST(received_at AS TIMESTAMPTZ) >= CAST(? AS TIMESTAMPTZ)", narrow.since.isoformat()),
        }

    def keeps(item: Item) -> bool:
        if item.kind not in kinds or (pages is not None and item.page not in pages):
            return False
        return not recent or {"claim": item.claim_id, "prose": item.page, "source": item.raw_path}[item.kind] in recent[item.kind]

    return keeps


def _keep_enough_terms(snapshot: Snapshot, match: Match, min_terms: int) -> None:
    """Drops items with fewer of the query's words than min_terms, or than the query has if that's fewer, and marks
    those with every word. A page's title and frontmatter keywords count for everything on it, and a heading for
    everything under it. With min_terms, a word that's alone counts only where it's the subject: in a page's title or
    keywords, or in what a queued source starts with."""
    stems = {term for _, term in match.terms}
    needed = min(min_terms, len(stems))
    if len(stems) <= 1:
        if min_terms > 1:
            pages, sources = (sorted({name for item in match.items if (name := getattr(item, key))}) for key in ("page", "raw_path"))
            subjects = {**_subjects(snapshot, pages), **_starts(snapshot.con, sources)}
            about = {name for name, words in zip(subjects, _words(snapshot.con, list(subjects.values()), stems), strict=True) if words}
            match.items = [item for item in match.items if (item.page or item.raw_path) in about]
        for item in match.items:
            item.has_all = True
        return
    if needed <= 1 and not snapshot.vectors:
        return
    places = list(dict.fromkeys((item.page, item.section) for item in match.items if item.page))
    pages = list(dict.fromkeys(page for page, _ in places))
    paths = _section_paths(snapshot.con, pages)
    subjects = _subjects(snapshot, pages)
    around = [" ".join([subjects.get(page, ""), *paths.get((page, section), ())]) for page, section in places]
    context = dict(zip(places, _words(snapshot.con, around, stems), strict=True))
    found = _words(snapshot.con, [item.text for item in match.items], stems)
    kept = []
    for item, words in zip(match.items, found, strict=True):
        count = len(words | context.get((item.page, item.section), set()))
        item.has_all = count == len(stems)
        if count >= needed:
            kept.append(item)
    match.items = kept


def _subjects(snapshot: Snapshot, pages: list[str]) -> dict[str, str]:
    """Each page's title and frontmatter keywords."""
    rows = snapshot.con.execute("SELECT path, title, keywords FROM every_page WHERE list_contains(?, path)", [pages]).fetchall() if pages else []
    return {page: " ".join([title or "", *(keywords or [])]) for page, title, keywords in rows}


def _favor(match: Match, project: projects.Project) -> None:
    """Raises the score of what belongs to the project, and puts the items in order again."""
    for item in match.items:
        if project.holds(item.page, item.claim_id, item.raw_path):
            item.score = round(item.score * PROJECT_WEIGHT, 6)
    match.items.sort(key=lambda item: -item.score)


def _vector(places: "Index | Sequence[Place]", query: str) -> tuple[Model | None, list[float] | None]:
    """The search model, which every space has the same one of, and the query's vector, or None for each without a model
    that answers."""
    model = (places if isinstance(places, Index) else places[0].index).model()
    try:
        return (model, model.question(query)) if model else (None, None)
    except Unavailable:
        return None, None


def _near(snapshot: Snapshot, vector: list[float], cutoff: float, keeps: Callable[[Item], bool], archived: bool) -> list[Item]:
    """The claims closest to the query in meaning, closest first."""
    rows = snapshot.con.execute(
        f"""
        SELECT * FROM (
            SELECT d.page, d.section, d.claim_id, d.line_from, d.text, list_inner_product(v.v, ?::FLOAT[]) AS score
            FROM {_docs(archived)} d JOIN vector v ON v.passage = d.passage AND len(v.v) = ?
        ) WHERE score >= ? ORDER BY score DESC, page, line_from
        """,
        [vector, len(vector), cutoff],
    ).fetchall()
    items = [Item("claim", page, section, claim_id, None, line, text, score, by_meaning=True) for page, section, claim_id, line, text, score in rows]
    return [item for item in items if keeps(item)][:MEANING_TOP]


def _merged(items: list[Item], near: list[Item]) -> list[Item]:
    """Items with every word of the query, in order, then the rest by reciprocal rank in both lists."""
    found: dict[tuple, Item] = {}
    ranks: dict[tuple, float] = {}
    for ranked, weight in ((items, 1.0), (near, MEANING_WEIGHT)):
        for rank, item in enumerate(ranked, start=1):
            place = (item.space, item.claim_id, item.page, item.raw_path, item.line)
            found.setdefault(place, item)
            ranks[place] = ranks.get(place, 0.0) + weight / (RANK_OFFSET + rank)
    rest = sorted((place for place, item in found.items() if not item.has_all), key=lambda place: -ranks[place])
    return [item for item in items if item.has_all] + [found[place] for place in rest]


def _closeness(snapshot: Snapshot, vector: list[float], items: list[Item]) -> dict[str, float]:
    """How close to the query in meaning each claim among the items is, for those the search model has read."""
    claims = list({item.claim_id for item in items if item.claim_id})
    rows = snapshot.con.execute(
        """
        SELECT d.claim_id, max(list_inner_product(v.v, ?::FLOAT[])) FROM every_doc d JOIN vector v ON v.passage = d.passage AND len(v.v) = ?
        WHERE d.kind = 'claim' AND list_contains(?, d.claim_id) GROUP BY d.claim_id
        """,
        [vector, len(vector), claims],
    )
    return dict(rows.fetchall())


def _strong(items: list[Item], close: dict[tuple[str, str], float], cutoff: float, notes: bool) -> list[Item]:
    """The items without the claims that are much further from the query's meaning than the closest one. A claim with
    every word of the query stays, unless it's for notes on a prompt, and so do claims the search model hasn't read yet
    and text that isn't a claim."""
    least = CLOSE_SHARE * max([cutoff, *close.values()])
    return [item for item in items if (item.has_all and not notes) or close.get((item.space, item.claim_id or ""), least) >= least]


def _gaps(snapshot: Snapshot, match: Match, archived: bool = False) -> list[str]:
    """The query's words that nothing it searches has, in the query's order. A claim's ID isn't one."""
    words, stems = [word for word, _ in match.terms], [term for _, term in match.terms]
    known = {
        term
        for (term,) in snapshot.con.execute(
            f"""
            SELECT DISTINCT dict.term FROM fts_main_every_doc.dict
            JOIN fts_main_every_doc.terms USING (termid)
            JOIN fts_main_every_doc.docs USING (docid)
            JOIN {_docs(archived)} d ON d.id = docs.name
            WHERE list_contains(?, dict.term)
            """,
            [stems],
        ).fetchall()
    }
    claims = {claim for (claim,) in snapshot.con.execute("SELECT claim_id FROM fact_claim_version WHERE list_contains(?, claim_id)", [words]).fetchall()}
    return [word for word, term in match.terms if term not in known and word not in claims]


def _size(snapshot: Snapshot) -> int:
    """Pages plus queued sources: what the map lists."""
    (pages,) = snapshot.con.execute("SELECT count(*) FROM page").fetchone()
    (sources,) = snapshot.con.execute(f"SELECT count(*) FROM raw_source WHERE status IN ('queued', 'waiting') AND path NOT IN ({HIDDEN})").fetchone()
    return pages + sources


def _passages(reads: list[Read], items: list[Item], terms: list[tuple[str, str]], budget: int, gaps: list[str]) -> tuple[str, tuple[Item, ...]]:
    """The best-scoring items that fit in the budget, as text, and those items, best first."""
    candidates = items[:MAX_ITEMS]
    if not candidates:
        return "No matches.", ()
    view = _PassageView(reads, items, terms, gaps)
    count = _fit_count(view.render, len(candidates), budget)
    return view.render(count), tuple(candidates[:count])


class _Facts:
    """What a space has about the items it gives an answer: their claims, pages, and sources."""

    def __init__(self, snapshot: Snapshot, items: list[Item], stems: set[str]):
        con = snapshot.con
        claim_ids = sorted({item.claim_id for item in items if item.claim_id})
        self.claims = {
            row[0]: row[1:]
            for row in con.execute(
                """
                SELECT claim_id, strength, valid_from, valid_until, recorded_from, disputes, status = 'archived' FROM kept_claim
                WHERE list_contains(?, claim_id)
                """,
                [claim_ids],
            ).fetchall()
        }
        self.disputed: dict[str, list[str]] = {}
        for claim_id, disputes in con.execute(
            "SELECT claim_id, disputes FROM current_claim WHERE len(disputes) > 0"
        ).fetchall():
            for other in disputes:
                self.disputed.setdefault(other, []).append(claim_id)
        pages = sorted({item.page for item in items if item.page})
        self.pages = {
            row[0]: row[1:] for row in con.execute("SELECT path, title, kind || if(archived, ', archived', '') FROM every_page WHERE list_contains(?, path)", [pages]).fetchall()
        }
        self.paths = _section_paths(con, pages)
        raw_paths = sorted({item.raw_path for item in items if item.raw_path})
        self.sources = {
            row[0]: _source_label(*row[1:])
            for row in con.execute(
                "SELECT path, channel, origin_preset, origin_label, status, received_at FROM raw_source WHERE list_contains(?, path)",
                [raw_paths],
            ).fetchall()
        }
        prose = [item for item in items if item.kind == "prose"]
        lines = [line for item in prose for line in item.text.split("\n")]
        found = iter(_words(con, lines, stems))
        self.prose_lines: dict[int, list[str]] = {}
        for item in prose:
            text_lines = item.text.split("\n")
            matched = [line for line in text_lines if next(found)]
            self.prose_lines[id(item)] = [_clip(line.strip()) for line in (matched or text_lines[:1])]

    def page(self, label: str, page: str, items: list[Item]) -> str:
        """The items on a page, in page order, under its title and their headings."""
        title, kind = self.pages.get(page, (page, "reference"))
        lines = [f"## {label}{page}: {title} ({kind})"]
        current = None
        for item in sorted(items, key=lambda item: (item.section or 0, item.line)):
            path = self.paths.get((page, item.section), ())
            if path and item.section != current:
                lines.append(f"### {' > '.join(path)}")
            current = item.section
            if item.kind == "claim":
                lines.append(f"- {item.text} {self._tag(item.claim_id, item.by_meaning)}")
            else:
                lines.extend(self.prose_lines[id(item)])
        return "\n".join(lines)

    def queued(self, label: str, items: list[Item]) -> str:
        """The lines of queued sources, by source."""
        lines = [f"## {label}Queued sources"]
        for raw_path in dict.fromkeys(item.raw_path for item in items):
            numbers = sorted({item.line: item.text for item in items if item.raw_path == raw_path}.items())
            spans = []
            for run in _runs(numbers):
                span = f"line {run[0][0]}" if len(run) == 1 else f"lines {run[0][0]}-{run[-1][0]}"
                text = " / ".join(_clip(line.strip()) for _, line in run)
                spans.append(f'{span}: "{text}"')
            lines.append(f"- {raw_path} ({self.sources.get(raw_path, 'unknown')}), {'; '.join(spans)}")
        return "\n".join(lines)

    def _tag(self, claim_id: str | None, by_meaning: bool) -> str:
        found = self.claims.get(claim_id)
        if found is None:
            return f"[{claim_id}]"
        strength, valid_from, valid_until, recorded, disputes, archived = found
        parts = [claim_id, strength]
        if valid_from:
            parts.append(f"from {valid_from}")
        if valid_until:
            parts.append(f"until {valid_until}")
        if not valid_from:
            parts.append(f"recorded {local_time(recorded):%Y-%m-%d}")
        rivals = sorted({*(disputes or ()), *self.disputed.get(claim_id, ())})
        if rivals:
            parts.append(f"disputed with {', '.join(rivals)}")
        if archived:
            parts.append("archived")
        if by_meaning:
            parts.append("by meaning")
        return f"[{', '.join(parts)}]"


class _PassageView:
    """Renders the best-scoring items, grouped by page, with a More line for the rest and a line for words found nowhere."""

    def __init__(self, reads: list[Read], items: list[Item], terms: list[tuple[str, str]], gaps: list[str] | None = None):
        self.items, self.gaps, self.labels = items, gaps or [], _labels(reads)
        stems, candidates = {term for _, term in terms}, items[:MAX_ITEMS]
        self.facts = {read.id: _Facts(read.snapshot, own, stems) for read in reads if (own := [item for item in candidates if item.space == read.id])}

    def render(self, count: int) -> str:
        shown, rest = self.items[:count], self.items[count:]
        on: dict[tuple[str, str], list[Item]] = {}
        queued: dict[str, list[Item]] = {}
        for item in shown:
            (on.setdefault((item.space, item.page), []) if item.page else queued.setdefault(item.space, [])).append(item)
        blocks = [self.facts[space].page(self.labels[space], page, items) for (space, page), items in on.items()]
        blocks += [self.facts[space].queued(self.labels[space], items) for space, items in queued.items()]
        more = self._more(rest, {self._place(item) for item in shown})
        if more:
            blocks.append(more)
        if self.gaps:
            extra = len(self.gaps) - GAPS_LIMIT
            blocks.append("Not mentioned anywhere: " + ", ".join(self.gaps[:GAPS_LIMIT]) + (f", and {extra} more" if extra > 0 else ""))
        return "\n\n".join(blocks)

    def _place(self, item: Item) -> str:
        """The page an item is on, or that it's from a queued source."""
        return self.labels[item.space] + (item.page or SOURCES)

    def _more(self, rest: list[Item], shown: set[str]) -> str:
        if not rest:
            return ""
        entries = [
            f"{key} ({plural(count, 'more match', 'more matches') if key in shown else plural(count, 'match', 'matches')})"
            for key, count in Counter(map(self._place, rest)).items()
        ]
        return _more_line(entries)


def _map(reads: list[Read], query: str, budget: int) -> str:
    """The pages and sections that match, best first. Several spaces' pages are merged by their rank in each."""
    mapped = [read for read in reads if read.snapshot.config["map"]["enabled"]]
    if not mapped:
        return MAP_OFF
    labels = _labels(reads)
    found = [_map_entries(read, labels[read.id], query) for read in mapped]
    entries = [entry for ranked in zip_longest(*(entries for entries, _ in found)) for entry in ranked if entry]
    sources = sum(count for _, count in found)
    if not entries and not sources:
        return "No matches."
    tail = f"Queued sources: {plural(sources, 'match', 'matches')}" if sources else ""

    def render(count: int) -> str:
        blocks = ["\n".join(text for _, text in entries[:count])] if count else []
        if count < len(entries):
            blocks.append(_more_line([page for page, _ in entries[count:]]))
        if tail:
            blocks.append(tail)
        return "\n\n".join(blocks)

    return _fit(render, len(entries), budget)


def _map_entries(read: Read, label: str, query: str) -> tuple[list[tuple[str, str]], int]:
    """A space's matching pages, best first, each with its entry in the map, and how many queued sources match."""
    snapshot = read.snapshot
    match = _match(snapshot, query, snapshot.config["ask"]["include_queued"])
    words = {term: word for word, term in reversed(match.terms)}
    order = [word for word, _ in match.terms]
    ranked = sorted(match.pages, key=lambda page: (-match.pages[page], page))
    details = _page_details(snapshot.con, ranked)
    entries = []
    for page in ranked:
        lines = [label + _page_line(details[page]) + _matched(match.page_words.get(page, set()), words, order)]
        if details[page]["keywords"]:
            lines.append(f"  keywords: {', '.join(details[page]['keywords'])}")
        sections = [key for key in match.section_scores if key[0] == page and key in match.section_words and key[1] in details[page]["sections"]]
        for key in sorted(sections, key=lambda key: (-match.section_scores[key], key[1])):
            path, claims, _ = details[page]["sections"][key[1]]
            lines.append(f"  - {' > '.join(path)} ({plural(claims, 'claim')})" + _matched(match.section_words[key], words, order))
        entries.append((label + page, "\n".join(lines)))
    return entries, len({item.raw_path for item in match.items if item.kind == "source"})


def _matched(found: set[str], words: dict[str, str], order: list[str]) -> str:
    shown = [word for word in order if any(words.get(term) == word for term in found)]
    return f", matched: {', '.join(dict.fromkeys(shown))}" if shown else ""


def _start(reads: list[Read], budget: int, agent: str | None, device: str | None, public: bool) -> tuple[str, int, tuple[Item, ...]]:
    """The standing rules, then each space's table of contents, how much there is, and the rules it shows. With public,
    only the pages of the session's project come after the rules."""
    rules, shown = _rules(reads, math.floor(budget * RULES_SHARE), agent, device)
    rest = budget - tokens(rules) - 1 if rules else budget
    if public:
        pages = [label + _page_line(detail) for read, label in zip(reads, _labels(reads).values(), strict=True) for detail in _own_pages(read)]
        contents = _fit(lambda count: "\n".join([f"Pages about {_project_name(reads)}, the project this session is in:", *pages[:count]]) if count else "", len(pages), rest)
        return "\n\n".join(filter(None, [rules, contents])) or "No matches.", len(shown) + len(pages), shown
    mapped = [read for read in reads if read.snapshot.config["map"]["enabled"]]
    contents = _every_contents(mapped, rest) if mapped else MAP_OFF
    found = sum(_size(read.snapshot) for read in mapped) if mapped else len(shown)
    return f"{rules}\n\n{contents}" if rules else contents, found, shown


def _project_name(reads: list[Read]) -> str:
    return next((read.project.name for read in reads if read.project), "")


def _own_pages(read: Read) -> list[dict]:
    """What the table of contents says about each page of the session's project."""
    pages = _project_pages(read.snapshot.con, read.project)[:PROJECT_PAGES] if read.project else []
    details = _page_details(read.snapshot.con, pages)
    return [details[page] for page in pages]


def _every_contents(reads: list[Read], budget: int) -> str:
    """Each space's table of contents, in order. They share the budget, and what a small one leaves goes to the others."""
    texts, left = {}, budget
    for done, read in enumerate(sorted(reads, key=lambda read: _size(read.snapshot))):
        texts[read.id] = _contents(read.snapshot, left // (len(reads) - done), read.project)
        left -= tokens(texts[read.id]) + 1
    return "\n\n".join(texts[read.id] for read in reads)


def rules_head(ranks: Collection[int], first: str = "") -> str:
    """The line above the standing rules. ranks has the place in RULES of each kind there are, and first says which hold
    where two disagree."""
    return f"Standing rules, from {series([RULES[rank] for rank in sorted(ranks)])}{first}:"


def _first(reads: list[Read]) -> str:
    """Which space's rules hold where two disagree, for spaces of more than one kind."""
    kinds: dict[str, list[str]] = {}
    for read in reads:
        kinds.setdefault(read.kind, []).append(f"{read.name}'s")
    if len(kinds) < 2:
        return ""
    first, second, *last = (series(names) for names in kinds.values())
    return f". Where two disagree, {first} hold over {second}" + "".join(f", and those over {names}" for names in last)


def _rules(reads: list[Read], budget: int, agent: str | None = None, device: str | None = None) -> tuple[str, tuple[Item, ...]]:
    """The rules that fit in the budget, as text, and those claims; nothing if none fit. They come in the order of RULES,
    and within each kind in the order of the spaces, then in page order."""
    ranked = [(place, order, item) for order, read in enumerate(reads) if read.rules for place, item in _space_rules(read, agent, device)]
    ranked.sort(key=lambda entry: entry[:2])
    items = [item for *_, item in ranked]
    if not items:
        return "", ()
    view = _RulesView(reads, items, [])
    view.head = rules_head({place for place, *_ in ranked}, _first([read for read in reads if read.id in view.facts]))
    count = _fit_count(view.render, len(items), budget)
    if count == 0 and tokens(view.render(0)) > budget:
        return "", ()
    return view.render(count), tuple(items[:count])


def _space_rules(read: Read, agent: str | None, device: str | None) -> list[tuple[int, Item]]:
    """A space's rules in page order, each with its place in RULES: the project's own, from Rules sections; what a person
    wrote in the project's own files or for every project, on any page, or told knowr as a rule; the rest of the policy
    pages; and what the person wrote in the instructions that the session's agent loads itself on this device. What only
    clients that can't set rules said isn't one."""
    snapshot, project = read.snapshot, read.project
    rows = snapshot.con.execute(
        """
        SELECT d.page, d.section, d.claim_id, d.line_from, d.text, p.kind, s.path FROM doc d JOIN page p ON p.path = d.page
        LEFT JOIN section s ON s.page = d.page AND s.ordinal = d.section
        WHERE d.kind = 'claim' AND d.claim_id IN (SELECT claim_id FROM can_rule) ORDER BY d.page, d.section, d.line_from
        """
    ).fetchall()
    wrote = projects.wrote(snapshot.con, snapshot.user_files, project, agent, device)

    def rank(row: tuple) -> int | None:
        where, policy = wrote.get(row[2]), row[5] == "policy"
        if not policy and project and claim_kind(row[5], row[6] or ()) == "policy" and project.rules(row[0], row[2]):
            return 0
        if where == projects.LOADED:
            return 3
        if where == projects.INSTRUCTED or (where == projects.TOLD and policy):
            return 1
        return 2 if policy else None

    return [
        (place, Item("claim", page, section, claim_id, None, line, text, 0.0, space=read.id))
        for page, section, claim_id, line, text, *more in rows
        if (place := rank((page, section, claim_id, line, text, *more))) is not None
    ]


class _RulesView(_PassageView):
    """Renders standing rules, grouped by page, with a More line counting the rules left out."""

    head = ""

    def render(self, count: int) -> str:
        return f"{self.head}\n\n{super().render(count)}"

    def _more(self, rest: list[Item], shown: set[str]) -> str:
        if not rest:
            return ""
        counts = Counter(map(self._place, rest))
        return _more_line([f"{page} ({plural(count, 'more rule' if page in shown else 'rule')})" for page, count in counts.items()])


def _contents(snapshot: Snapshot, budget: int, project: projects.Project | None = None) -> str:
    """The table of contents, then as many queued sources as the rest of the budget holds."""
    text = _page_contents(snapshot, budget, project)
    sources = _queued(snapshot.con)
    if not sources:
        return text

    def with_sources(count: int) -> str:
        return f"{text}\n\n{_sources_block(sources, count)}"

    if tokens(with_sources(0)) > budget:
        return text
    return _fit(with_sources, len(sources), budget)


def _queued(con) -> list[tuple]:
    """Queued sources that nothing hides, newest first: path, label, the project or folder or channel it came from, and a summary line."""
    rows = con.execute(
        f"""
        SELECT path, channel, origin_preset, origin_label, origin_path, origin_project, status, received_at FROM raw_source
        WHERE status IN ('queued', 'waiting') AND path NOT IN ({HIDDEN})
        ORDER BY CAST(received_at AS TIMESTAMPTZ) DESC NULLS LAST, path DESC
        """
    ).fetchall()
    starts = _starts(con, [row[0] for row in rows])
    return [
        (
            path,
            _source_label(channel, preset, source, status, received),
            _group(origin_path, project, preset or channel),
            starts.get(path, ""),
        )
        for path, channel, preset, source, origin_path, project, status, received in rows
    ]


def _starts(con, paths: list[str]) -> dict[str, str]:
    """What each queued source starts with: its description, or else its first line."""
    lines: dict[str, list[str]] = {}
    query = f"SELECT raw_path, text FROM doc WHERE kind = 'source' AND line_from <= {SOURCE_HEAD_LINES} AND list_contains(?, raw_path)"
    for path, text in con.execute(query + " ORDER BY raw_path, line_from", [paths]).fetchall():
        lines.setdefault(path, []).append(text)
    return {path: first_line(found) for path, found in lines.items()}


def _group(origin_path: str | None, project: str | None, fallback: str | None) -> str:
    """Where a source came from, for counting: its project, else its folder, else its preset or channel."""
    if project:
        return project
    if origin_path and "/" in origin_path:
        return str(PurePosixPath(origin_path).parent)
    return origin_path or fallback or "unknown"


def _sources_block(sources: list[tuple], count: int) -> str:
    """The first count sources, one line each, and the rest counted by where they came from."""
    lines = ["## Queued sources"]
    for path, label, _, first in sources[:count]:
        if len(first) > SOURCE_LINE_LIMIT:
            first = first[: SOURCE_LINE_LIMIT - 3] + "..."
        lines.append(f'- {path} ({label}): "{first}"' if first else f"- {path} ({label})")
    rest = sources[count:]
    if rest:
        sources: dict[str, int] = {}
        for _, _, source, _ in rest:
            sources[source] = sources.get(source, 0) + 1
        ranked = sorted(sources.items(), key=lambda item: (-item[1], item[0]))
        named = ", ".join(f"{source} ({number})" for source, number in ranked[:MORE_SOURCES])
        others = f", and {plural(len(ranked) - MORE_SOURCES, 'other source')}" if len(ranked) > MORE_SOURCES else ""
        lines.append(f"More: {plural(len(rest), 'more queued source')}, from {named}{others}")
    return "\n".join(lines)


def _page_contents(snapshot: Snapshot, budget: int, project: projects.Project | None) -> str:
    """The table of contents, dropping sections, then pages, until it fits. The project's pages are the last to go."""
    con = snapshot.con
    paths = [row[0] for row in con.execute("SELECT path FROM page ORDER BY path").fetchall()]
    details = _page_details(con, paths)
    claims = sum(detail["claims"] for detail in details.values())
    (queued,) = con.execute(f"SELECT count(*) FROM raw_source WHERE status IN ('queued', 'waiting') AND path NOT IN ({HIDDEN})").fetchone()
    description = snapshot.config["description"].strip()
    head = [f"{snapshot.space.name}: {description}" if description else f"{snapshot.space.name}:"]
    counts = f"{plural(len(paths), 'page')}, {plural(claims, 'claim')}"
    head.append(counts + (f", {plural(queued, 'queued source')}" if queued else ""))
    intro = "\n".join(head)
    folders: dict[str, list[str]] = {}
    for path in paths:
        folders.setdefault(_folder(path), []).append(path)
    folder_lines = {folder: _folder_line(folder, [details[path] for path in pages]) for folder, pages in folders.items()}

    def detailed(with_sections: bool) -> str:
        blocks = [intro]
        for folder, pages in folders.items():
            lines = [folder_lines[folder]]
            for path in pages:
                detail = details[path]
                lines.append(_page_line(detail))
                if detail["keywords"]:
                    lines.append(f"  keywords: {', '.join(detail['keywords'])}")
                if with_sections:
                    for path_parts, section_claims, keywords in detail["sections"].values():
                        if path_parts:
                            extra = f", keywords: {', '.join(keywords)}" if keywords else ""
                            lines.append(f"  - {' > '.join(path_parts)} ({plural(section_claims, 'claim')}){extra}")
            blocks.append("\n".join(lines))
        return "\n\n".join(blocks)

    for with_sections in (True, False):
        text = detailed(with_sections)
        if tokens(text) <= budget:
            return text
    names = list(folder_lines)
    own = _project_pages(con, project)[:PROJECT_PAGES] if project else []

    def summarized(count: int) -> str:
        blocks = [intro]
        if count > len(names):
            lines = [_page_line(details[path]) for path in own[: count - len(names)]]
            blocks.append("\n".join([f"Pages about {project.name}, the project this session is in:", *lines]))
        if count:
            blocks.append("\n".join(folder_lines[name] for name in names[:count]))
        if count < len(names):
            blocks.append(f"More: {plural(len(names) - count, 'folder')}")
        return "\n\n".join(blocks)

    return _fit(summarized, len(names) + len(own), budget)


def _project_pages(con, project: projects.Project) -> list[str]:
    """The project's pages: those named for it, then those with the most claims collected from it."""
    rows = con.execute(
        """
        SELECT page, count(*) FROM current_claim
        WHERE list_contains(?, claim_id) GROUP BY page
        """,
        [sorted(project.claims)],
    ).fetchall()
    counts = dict(rows)
    return sorted(project.pages | counts.keys(), key=lambda page: (page not in project.pages, -counts.get(page, 0), page))


def _page_details(con, paths: list[str]) -> dict[str, dict]:
    if not paths:
        return {}
    details: dict[str, dict] = {}
    rows = con.execute(
        "SELECT path, title, kind, claims, changed, keywords FROM page WHERE list_contains(?, path) ORDER BY path", [paths]
    ).fetchall()
    for path, title, kind, claims, changed, frontmatter in rows:
        details[path] = {"path": path, "title": title, "kind": kind, "claims": claims, "changed": changed and local_time(changed),
                         "keywords": list(frontmatter), "sections": {}}  # fmt: skip
    sections = con.execute(
        """
        SELECT s.page, s.ordinal, s.path, s.claims, EXISTS (SELECT 1 FROM doc d WHERE d.page = s.page AND d.section = s.ordinal AND d.kind = 'prose')
        FROM section s WHERE list_contains(?, s.page) ORDER BY s.page, s.ordinal
        """,
        [paths],
    ).fetchall()
    computed: dict[tuple[str, int | None], list[str]] = {}
    for page, section, term in con.execute(
        "SELECT page, section, term FROM keyword WHERE source = 'computed' AND list_contains(?, page) ORDER BY page, section, rank",
        [paths],
    ).fetchall():
        computed.setdefault((page, section), []).append(term)
    for page, ordinal, path, claims, has_text in sections:
        if claims or has_text:
            details[page]["sections"][ordinal] = (tuple(path), claims, computed.get((page, ordinal), []))
    for path, detail in details.items():
        detail["keywords"] += computed.get((path, None), [])
    return details


def _page_line(detail: dict) -> str:
    changed = f", changed {detail['changed']:%Y-%m-%d}" if detail["changed"] else ""
    return f"{detail['path']}: {detail['title']} ({detail['kind']}, {plural(detail['claims'], 'claim')}{changed})"


def _folder_line(folder: str, details: list[dict]) -> str:
    claims = sum(detail["claims"] for detail in details)
    dates = [detail["changed"] for detail in details if detail["changed"]]
    changed = f", changed {max(dates):%Y-%m-%d}" if dates else ""
    return f"{folder} ({plural(len(details), 'page')}, {plural(claims, 'claim')}{changed})"


def _having(reads: list[Read], path: str) -> Read:
    """The one space that has a page or raw source."""
    having = [read for read in reads if read.snapshot.con.execute("SELECT 1 FROM every_page WHERE path = ? UNION ALL SELECT 1 FROM raw_source WHERE path = ?", [path, path]).fetchone()]
    if len(having) > 1:
        raise AskError(f"{series([read.name for read in having])} each have {path}; ask again with one of them as the space")
    if not having:
        raise AskError(f"space {reads[0].name} has no page or source {path}" if len(reads) == 1 else f"no page or source {path} in {series([read.name for read in reads])}")
    return having[0]


def _whole_page(read: Read, label: str, path: str, budget: int, archived: bool) -> tuple[str, list[str]]:
    """A page or raw source, as many of its lines as fit, and the claims on them."""
    snapshot, con = read.snapshot, read.snapshot.con
    row = con.execute("SELECT text, title, kind, archived FROM every_page WHERE path = ?", [path]).fetchone()
    if row is not None and row[3]:
        if not archived:
            raise AskError(f"{path} is archived; ask for it with archived to read it")
        head, text = f"{label}{path}: {row[1]} ({row[2]}, archived)", row[0]
    elif row is not None:
        head = label + _page_line(_page_details(con, [path])[path]) + _around(con, path)
        text = row[0] if archived else edits.without_archived(row[0], path)
    elif read.kept_on:
        raise AskError(f"{read.name} is a copy, which has no sources; {read.kept_on} keeps the space")
    elif snapshot.repo is None:
        raise AskError(f"{read.name} is a shared space, which has no sources")
    else:
        blob, *about = con.execute("SELECT blob, channel, origin_preset, origin_label, status, received_at FROM raw_source WHERE path = ?", [path]).fetchone()
        head = f"{label}{path} ({_source_label(*about)})"
        text = snapshot.repo.read_blobs([blob])[blob].decode("utf-8", "replace")
    lines = text.rstrip("\n").split("\n")

    def render(count: int) -> str:
        blocks = [head, "\n".join(lines[:count]).rstrip()] if count else [head]
        if count < len(lines):
            blocks.append(f"More: lines {count + 1}-{len(lines)} not shown; ask with a larger budget.")
        return "\n\n".join(blocks)

    count = _fit_count(render, len(lines), budget)
    return render(count), [match["id"] for line in lines[:count] if row is not None and (match := CLAIM.match(line))]


def _around(con, path: str) -> str:
    """The rest of a page's subject: its subpages, or for a subpage, its main page."""
    paths = [row[0] for row in con.execute("SELECT path FROM page ORDER BY path").fetchall()]
    main = main_page(path, paths)
    beside = [main] if main != path else [other for other in paths if other != path and main_page(other, paths) == path]
    if not beside:
        return ""
    lines = [_page_line(detail) for detail in _page_details(con, beside).values()]
    return "\n" + "\n".join(["Part of:" if main != path else "Subpages:", *(f"- {line}" for line in lines)])


def _fit(render, total: int, budget: int) -> str:
    """The longest render(count) within the budget, searching count from 0 to total."""
    return render(_fit_count(render, total, budget))


def _fit_count(render, total: int, budget: int) -> int:
    """The largest count from 0 to total whose render(count) fits in the budget."""
    if tokens(render(total)) <= budget:
        return total
    low, high = 0, total
    while low < high:
        middle = (low + high + 1) // 2
        if tokens(render(middle)) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


def _more_line(entries: list[str]) -> str:
    shown = entries[:MORE_LIMIT]
    extra = len(entries) - len(shown)
    return "More: " + ", ".join(shown) + (f", and {extra} more" if extra else "")


def _runs(numbered: list[tuple[int, str]]) -> list[list[tuple[int, str]]]:
    runs: list[list[tuple[int, str]]] = []
    for number, text in numbered:
        if runs and runs[-1][-1][0] == number - 1:
            runs[-1].append((number, text))
        else:
            runs.append([(number, text)])
    return runs


def _source_label(channel, preset, source, status, received_at) -> str:
    origin = f"{preset} {source}" if preset and source else (preset or channel or "unknown")
    parts = [origin, status]
    if received_at:
        parts.append(f"received {received_at[:10]}")
    return ", ".join(parts)


def _folder(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "./" if parent == "." else parent + "/"


def _clip(text: str) -> str:
    return text if len(text) <= LINE_LIMIT else text[: LINE_LIMIT - 3] + "..."
