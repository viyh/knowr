"""ask: passages, the topic map, and whole pages from the index, within a token budget."""

import math
import re
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import PurePosixPath

from knowr import edits, projects
from knowr.changes import first_line
from knowr.index import Index, Snapshot, local_time, stored_time
from knowr.instance import is_page_path
from knowr.meaning import Model, Unavailable
from knowr.pages import CLAIM, claim_kind, main_page
from knowr.words import plural, series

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
CONTRACTION = re.compile(r"\b\w+n['’]t\b|['’](?:ll|ve)\b", re.I)
"""Everyday words whose pieces, such as the don of don't, would count as words of a query."""
SOURCES = "queued sources"
# Sources a newer source from the same origin replaces; ask shows only the newest.
HIDDEN = (
    "SELECT origin_previous FROM raw_source WHERE origin_previous IS NOT NULL UNION ALL SELECT path FROM raw_source WHERE origin_deleted"
)
MAP_OFF = "The topic map is off for this space. Ask with a query, or fetch a page."


class AskError(Exception):
    """A request ask can't answer, such as an unknown page."""


def tokens(text: str) -> int:
    """Estimated tokens: characters divided by 4."""
    return math.ceil(len(text) / 4)


def ask(index: Index, query: str | None = None, *, page: str | None = None, map: bool = False, budget: int | None = None) -> str:
    """Answers from the index: passages for a query, the map with no query or with map, or a whole page."""
    return answer(index, query, page=page, map=map, budget=budget).text


@dataclass(frozen=True)
class Answer:
    """ask's text, and how much it found: for a query, the items that matched; for the map, pages plus queued sources.
    shown lists the items the text shows: for a query, best first; with no query, the standing rules in page order.
    claims, pages, and sources name what it shows, but for what a map only lists, and close says whether a search found
    anything close to what was asked, if that was checked."""

    text: str
    found: int | None
    shown: tuple["Item", ...] = ()
    claims: tuple[str, ...] = ()
    pages: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    close: bool | None = None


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
    index: Index,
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
    tool: str | None = None,
    device: str | None = None,
) -> Answer:
    """ask, with a count of what it found. With min_terms, a query matches only items that have that many of its words,
    in their text, their headings, or their page's title or keywords, or claims close to it in meaning; when only one
    word counts, it must be what the page or queued source is about, and when none does, nothing matches. With as_of, a
    date, it answers from the claims as they stood then. With folder, the one an agent's session is in, what belongs to
    that project ranks higher. With narrow, a query keeps only some of what it finds. With archived, a query also
    finds archived claims, and a page is shown with them. tool names the session's agent, such as codex, and
    device has the ID of the one it's on, unless knowr runs there, so the standing rules it loads itself come last."""
    query = " ".join((query or "").split())
    if page is not None and (query or map):
        raise AskError("ask takes a page or a query, not both")
    day = None
    if as_of is not None:
        if page is not None or map:
            raise AskError("as_of works with a query, or alone for every claim then; not with page or map")
        try:
            day = date.fromisoformat(as_of) if len(as_of) == 10 else None
        except ValueError:
            day = None
        if day is None:
            raise AskError(f"as_of must be a date such as 2026-12-01, not {as_of!r}")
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
    found = None
    shown: tuple[Item, ...] = ()
    named: tuple[list[str], list[str], list[str]] | None = None
    narrow = narrow or Narrow(archived=archived)
    by_meaning = query and not map and day is None and narrow.related and not narrow.exact
    model, vector = _vector(index, query) if by_meaning else (None, None)
    with index.reading() as snapshot:
        budget = budget or snapshot.config["ask"]["default_budget"]
        map_on = snapshot.config["map"]["enabled"]
        project = projects.find(snapshot.con, folder) if folder else None
        if day is not None:
            header = f'ask "{query}" --as-of {day}' if query else f"ask --as-of {day}"
            body, found, then = _as_of(snapshot, query, day, budget)
            named = [row[0] for row in then], [row[1] for row in then], []
        elif page is not None:
            header = f"ask --page {page}"
            body, claims = _whole_page(snapshot, page, budget, archived)
            named = (claims, [page], []) if is_page_path(page) else ([], [], [page])
        elif not query:
            rules, shown = _rules(snapshot, math.floor(budget * RULES_SHARE), project, tool, device)
            rest = budget - tokens(rules) - 1 if rules else budget
            contents = _contents(snapshot, rest, project) if map_on else MAP_OFF
            header, body = "ask", f"{rules}\n\n{contents}" if rules else contents
            found = _size(snapshot) if map_on else len(shown)
        elif map:
            header, body = f'ask --map "{query}"', _map(snapshot, query, budget) if map_on else MAP_OFF
        else:
            sources = snapshot.config["ask"]["include_queued"] or narrow.show == "queued"
            match = (_exact if narrow.exact else _match)(snapshot, query, sources, narrow.archived)
            keeps = _keeps(snapshot, narrow)
            match.items = [item for item in match.items if keeps(item)]
            asked = project if project and project.asked(query) else None
            if asked:
                _favor(match, asked)
            _keep_enough_terms(snapshot, match, min_terms)
            notes = min_terms > 1
            if model and vector and snapshot.vectors == model.name and (match.terms or not notes):
                near = _near(snapshot, vector, model.cutoff(notes), asked, keeps, narrow.archived)
                match.items = _merged(match.items, near)
                _drop_weak(snapshot, match, vector, model.cutoff(notes), notes)
            gaps = _gaps(snapshot, match, narrow.archived) if min_terms == 1 and not narrow.exact else []
            body, shown = _passages(snapshot, match, budget, gaps)
            header, found = f'ask "{query}"', len(match.items)
    if named is None:
        named = [item.claim_id for item in shown if item.claim_id], [item.page for item in shown if item.page], [item.raw_path for item in shown if item.raw_path]
    return Answer(f"{header} (budget {budget}, used {tokens(body)})\n\n{body}", found, shown, *(tuple(dict.fromkeys(names)) for names in named))


def _as_of(snapshot: Snapshot, query: str, day: date, budget: int) -> tuple[str, int, list[tuple]]:
    """Claims as they stood at the end of a day (local time), from the index's history, with what has become of each
    since, how many there are, and the rows it shows. The full-text index holds only the present, so claims are ranked
    by how many of the query's words they contain."""
    con = snapshot.con
    end = stored_time(datetime.combine(day + timedelta(days=1), time()))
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
    if query:
        stems = {term for _, term in con.execute("SELECT raw_term, term FROM fts_main_every_doc.analyze_text(?)", [query]).fetchall()}
        matched = _words(con, [row[3] for row in rows], stems)
        scored = [(len(words), row) for words, row in zip(matched, rows, strict=True) if words]
        scored.sort(key=lambda entry: -entry[0])
        rows = [row for _, row in scored]
    if not rows:
        return ("No claims matched then." if query else "No claims then."), 0, []
    titles = dict(con.execute("SELECT path, title FROM every_page").fetchall())

    def render(count: int) -> str:
        shown = rows[:count]
        blocks = []
        for page in dict.fromkeys(row[1] for row in shown):
            lines = [f"## {page}: {titles[page]}" if page in titles else f"## {page}"]
            current = None
            for row in sorted((row for row in shown if row[1] == page), key=lambda row: (row[2], row[7], row[0])):
                if row[2] and tuple(row[2]) != current:
                    lines.append(f"### {' > '.join(row[2])}")
                current = tuple(row[2])
                lines.append(f"- {_clip(row[3])} {_then_tag(row)}")
            blocks.append("\n".join(lines))
        if count < len(rows):
            blocks.append(f"More: {plural(len(rows) - count, 'claim')}")
        return "\n\n".join(blocks)

    count = _fit_count(render, len(rows), budget)
    return render(count), len(rows), rows[:count]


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


@dataclass
class Match:
    """Everything a query matched, scored, with pages ranked by their best item."""

    items: list[Item]
    pages: dict[str, float]
    page_words: dict[str, set[str]]
    section_words: dict[tuple[str, int], set[str]]
    section_scores: dict[tuple[str, int], float]
    terms: list[tuple[str, str]]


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


def _vector(index: Index, query: str) -> tuple[Model | None, list[float] | None]:
    """The search model and the query's vector, or None for each without a model that answers."""
    model = index.model()
    try:
        return (model, model.question(query)) if model else (None, None)
    except Unavailable:
        return None, None


def _near(snapshot: Snapshot, vector: list[float], cutoff: float, project: projects.Project | None, keeps: Callable[[Item], bool], archived: bool) -> list[Item]:
    """The claims closest to the query in meaning, closest first, with those that belong to the project raised. The
    cutoff applies to how close they are, not to what the project adds."""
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
    items = [item for item in items if keeps(item)][:MEANING_TOP]
    for item in items:
        if project and project.holds(item.page, item.claim_id, None):
            item.score *= PROJECT_WEIGHT
    return sorted(items, key=lambda item: -item.score)


def _merged(items: list[Item], near: list[Item]) -> list[Item]:
    """Items with every word of the query, in order, then the rest by reciprocal rank in both lists."""
    found: dict[tuple, Item] = {}
    ranks: dict[tuple, float] = {}
    for ranked, weight in ((items, 1.0), (near, MEANING_WEIGHT)):
        for rank, item in enumerate(ranked, start=1):
            place = (item.claim_id, item.page, item.raw_path, item.line)
            found.setdefault(place, item)
            ranks[place] = ranks.get(place, 0.0) + weight / (RANK_OFFSET + rank)
    rest = sorted((place for place, item in found.items() if not item.has_all), key=lambda place: -ranks[place])
    return [item for item in items if item.has_all] + [found[place] for place in rest]


def _drop_weak(snapshot: Snapshot, match: Match, vector: list[float], cutoff: float, notes: bool) -> None:
    """Drops claims much further from the query's meaning than the closest one. A claim with every word of the query
    stays, unless it's for notes on a prompt, and so do claims the search model hasn't read yet and text that isn't a
    claim."""
    claims = list({item.claim_id for item in match.items if item.claim_id})
    close = dict(
        snapshot.con.execute(
            """
            SELECT d.claim_id, max(list_inner_product(v.v, ?::FLOAT[])) FROM every_doc d JOIN vector v ON v.passage = d.passage AND len(v.v) = ?
            WHERE d.kind = 'claim' AND list_contains(?, d.claim_id) GROUP BY d.claim_id
            """,
            [vector, len(vector), claims],
        ).fetchall()
    )
    least = CLOSE_SHARE * max([cutoff, *close.values()])
    match.items = [item for item in match.items if (item.has_all and not notes) or close.get(item.claim_id, least) >= least]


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


def _passages(snapshot: Snapshot, match: Match, budget: int, gaps: list[str]) -> tuple[str, tuple[Item, ...]]:
    """The best-scoring items that fit in the budget, as text, and those items, best first."""
    candidates = match.items[:MAX_ITEMS]
    if not candidates:
        return "No matches.", ()
    view = _PassageView(snapshot, match, candidates, gaps)
    count = _fit_count(view.render, len(candidates), budget)
    return view.render(count), tuple(candidates[:count])


class _PassageView:
    """Renders the best-scoring items, grouped by page, with a More line for the rest and a line for words found nowhere."""

    def __init__(self, snapshot: Snapshot, match: Match, candidates: list[Item], gaps: list[str] | None = None):
        self.match = match
        self.gaps = gaps or []
        self.candidates = candidates
        con = snapshot.con
        claim_ids = sorted({item.claim_id for item in candidates if item.claim_id})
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
        pages = sorted({item.page for item in candidates if item.page})
        self.pages = {
            row[0]: row[1:] for row in con.execute("SELECT path, title, kind || if(archived, ', archived', '') FROM every_page WHERE list_contains(?, path)", [pages]).fetchall()
        }
        self.paths = _section_paths(con, pages)
        raw_paths = sorted({item.raw_path for item in candidates if item.raw_path})
        self.sources = {
            row[0]: _source_label(*row[1:])
            for row in con.execute(
                "SELECT path, channel, origin_tool, origin_label, status, received_at FROM raw_source WHERE list_contains(?, path)",
                [raw_paths],
            ).fetchall()
        }
        stems = {term for _, term in match.terms}
        prose = [item for item in candidates if item.kind == "prose"]
        lines = [line for item in prose for line in item.text.split("\n")]
        found = iter(_words(con, lines, stems))
        self.prose_lines: dict[int, list[str]] = {}
        for item in prose:
            text_lines = item.text.split("\n")
            matched = [line for line in text_lines if next(found)]
            self.prose_lines[id(item)] = [_clip(line.strip()) for line in (matched or text_lines[:1])]

    def render(self, count: int) -> str:
        shown, rest = self.candidates[:count], self.match.items[count:]
        blocks = []
        page_order = list(dict.fromkeys(item.page for item in shown if item.page))
        for page in page_order:
            title, kind = self.pages.get(page, (page, "reference"))
            lines = [f"## {page}: {title} ({kind})"]
            current = None
            for item in sorted((item for item in shown if item.page == page), key=lambda item: (item.section or 0, item.line)):
                path = self.paths.get((page, item.section), ())
                if path and item.section != current:
                    lines.append(f"### {' > '.join(path)}")
                current = item.section
                if item.kind == "claim":
                    lines.append(f"- {item.text} {self._tag(item.claim_id, item.by_meaning)}")
                else:
                    lines.extend(self.prose_lines[id(item)])
            blocks.append("\n".join(lines))
        sources = [item for item in shown if item.kind == "source"]
        if sources:
            lines = ["## Queued sources"]
            for raw_path in dict.fromkeys(item.raw_path for item in sources):
                numbers = sorted({item.line: item.text for item in sources if item.raw_path == raw_path}.items())
                spans = []
                for run in _runs(numbers):
                    span = f"line {run[0][0]}" if len(run) == 1 else f"lines {run[0][0]}-{run[-1][0]}"
                    text = " / ".join(_clip(line.strip()) for _, line in run)
                    spans.append(f'{span}: "{text}"')
                lines.append(f"- {raw_path} ({self.sources.get(raw_path, 'unknown')}), {'; '.join(spans)}")
            blocks.append("\n".join(lines))
        more = self._more(rest, {item.page or SOURCES for item in shown})
        if more:
            blocks.append(more)
        if self.gaps:
            extra = len(self.gaps) - GAPS_LIMIT
            blocks.append("Not mentioned anywhere: " + ", ".join(self.gaps[:GAPS_LIMIT]) + (f", and {extra} more" if extra > 0 else ""))
        return "\n\n".join(blocks)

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

    def _more(self, rest: list[Item], shown: set[str]) -> str:
        if not rest:
            return ""
        counts: dict[str, int] = {}
        for item in rest:
            key = item.page or SOURCES
            counts[key] = counts.get(key, 0) + 1
        entries = [
            f"{key} ({plural(count, 'more match', 'more matches') if key in shown else plural(count, 'match', 'matches')})"
            for key, count in counts.items()
        ]
        return _more_line(entries)


def _map(snapshot: Snapshot, query: str, budget: int) -> str:
    match = _match(snapshot, query, snapshot.config["ask"]["include_queued"])
    words = {term: word for word, term in reversed(match.terms)}
    order = [word for word, _ in match.terms]
    ranked = sorted(match.pages, key=lambda page: (-match.pages[page], page))
    sources = len({item.raw_path for item in match.items if item.kind == "source"})
    if not ranked and not sources:
        return "No matches."
    con = snapshot.con
    details = _page_details(con, ranked)
    entries = []
    for page in ranked:
        lines = [_page_line(details[page]) + _matched(match.page_words.get(page, set()), words, order)]
        if details[page]["keywords"]:
            lines.append(f"  keywords: {', '.join(details[page]['keywords'])}")
        sections = [key for key in match.section_scores if key[0] == page and key in match.section_words and key[1] in details[page]["sections"]]
        for key in sorted(sections, key=lambda key: (-match.section_scores[key], key[1])):
            path, claims, _ = details[page]["sections"][key[1]]
            lines.append(f"  - {' > '.join(path)} ({plural(claims, 'claim')})" + _matched(match.section_words[key], words, order))
        entries.append("\n".join(lines))
    tail = f"Queued sources: {plural(sources, 'match', 'matches')}" if sources else ""

    def render(count: int) -> str:
        blocks = ["\n".join(entries[:count])] if count else []
        if count < len(entries):
            blocks.append(_more_line(ranked[count:]))
        if tail:
            blocks.append(tail)
        return "\n\n".join(blocks)

    return _fit(render, len(entries), budget)


def _matched(found: set[str], words: dict[str, str], order: list[str]) -> str:
    shown = [word for word in order if any(words.get(term) == word for term in found)]
    return f", matched: {', '.join(dict.fromkeys(shown))}" if shown else ""


def rules_head(ranks: Collection[int]) -> str:
    """The line above the standing rules. ranks has the place in RULES of each kind there are."""
    return f"Standing rules, from {series([RULES[rank] for rank in sorted(ranks)])}:"


def _rules(snapshot: Snapshot, budget: int, project: projects.Project | None = None, tool: str | None = None, device: str | None = None) -> tuple[str, tuple[Item, ...]]:
    """The rules that fit in the budget, as text, and those claims; nothing if none fit. They come in the order of RULES,
    each kind in page order: the project's own, from Rules sections; what a person wrote in the project's own files or
    for every project, on any page, or told knowr as a rule; the rest of the policy pages; and what the person wrote in
    the instructions that the session's tool loads itself on this device. What only clients that can't set rules said isn't one."""
    rows = snapshot.con.execute(
        """
        SELECT d.page, d.section, d.claim_id, d.line_from, d.text, p.kind, s.path FROM doc d JOIN page p ON p.path = d.page
        LEFT JOIN section s ON s.page = d.page AND s.ordinal = d.section
        WHERE d.kind = 'claim' AND d.claim_id IN (SELECT claim_id FROM can_rule) ORDER BY d.page, d.section, d.line_from
        """
    ).fetchall()
    wrote = projects.wrote(snapshot.con, snapshot.your_files, project, tool, device)

    def rank(row: tuple) -> int | None:
        where, policy = wrote.get(row[2]), row[5] == "policy"
        if not policy and project and claim_kind(row[5], row[6] or ()) == "policy" and project.rules(row[0], row[2]):
            return 0
        if where == projects.LOADED:
            return 3
        if where == projects.INSTRUCTED or (where == projects.TOLD and policy):
            return 1
        return 2 if policy else None

    ranked = sorted(((place, row) for row in rows if (place := rank(row)) is not None), key=lambda item: item[0])
    items = [Item("claim", page, section, claim_id, None, line, text, 0.0) for _, (page, section, claim_id, line, text, *_) in ranked]
    if not items:
        return "", ()
    view = _RulesView(snapshot, Match(items, {}, {}, {}, {}, []), items)
    view.head = rules_head({place for place, _ in ranked})
    count = _fit_count(view.render, len(items), budget)
    if count == 0 and tokens(view.render(0)) > budget:
        return "", ()
    return view.render(count), tuple(items[:count])


class _RulesView(_PassageView):
    """Renders standing rules, grouped by page, with a More line counting the rules left out."""

    head = ""

    def render(self, count: int) -> str:
        return f"{self.head}\n\n{super().render(count)}"

    def _more(self, rest: list[Item], shown: set[str]) -> str:
        if not rest:
            return ""
        counts: dict[str, int] = {}
        for item in rest:
            counts[item.page] = counts.get(item.page, 0) + 1
        entries = [f"{page} ({plural(count, 'more rule' if page in shown else 'rule')})" for page, count in counts.items()]
        return _more_line(entries)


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
        SELECT path, channel, origin_tool, origin_label, origin_path, origin_project, status, received_at FROM raw_source
        WHERE status IN ('queued', 'waiting') AND path NOT IN ({HIDDEN})
        ORDER BY CAST(received_at AS TIMESTAMPTZ) DESC NULLS LAST, path DESC
        """
    ).fetchall()
    starts = _starts(con, [row[0] for row in rows])
    return [
        (
            path,
            _source_label(channel, tool, source, status, received),
            _group(origin_path, project, tool or channel),
            starts.get(path, ""),
        )
        for path, channel, tool, source, origin_path, project, status, received in rows
    ]


def _starts(con, paths: list[str]) -> dict[str, str]:
    """What each queued source starts with: its description, or else its first line."""
    lines: dict[str, list[str]] = {}
    query = f"SELECT raw_path, text FROM doc WHERE kind = 'source' AND line_from <= {SOURCE_HEAD_LINES} AND list_contains(?, raw_path)"
    for path, text in con.execute(query + " ORDER BY raw_path, line_from", [paths]).fetchall():
        lines.setdefault(path, []).append(text)
    return {path: first_line(found) for path, found in lines.items()}


def _group(origin_path: str | None, project: str | None, fallback: str | None) -> str:
    """Where a source came from, for counting: its project, else its folder, else its tool or channel."""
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


def _whole_page(snapshot: Snapshot, path: str, budget: int, archived: bool) -> tuple[str, list[str]]:
    """A page or raw source, as many of its lines as fit, and the claims on them."""
    con = snapshot.con
    row = con.execute("SELECT text, title, kind, archived FROM every_page WHERE path = ?", [path]).fetchone()
    if row is not None and row[3]:
        if not archived:
            raise AskError(f"{path} is archived; ask for it with archived to read it")
        head, text = f"{path}: {row[1]} ({row[2]}, archived)", row[0]
    elif row is not None:
        head = _page_line(_page_details(con, [path])[path]) + _around(con, path)
        text = row[0] if archived else edits.without_archived(row[0], path)
    else:
        found = con.execute(
            "SELECT blob, channel, origin_tool, origin_label, status, received_at FROM raw_source WHERE path = ?", [path]
        ).fetchone()
        if found is None:
            raise AskError(f"space {snapshot.space.name} has no page or source {path}")
        head = f"{path} ({_source_label(*found[1:])})"
        text = snapshot.repo.read_blobs([found[0]])[found[0]].decode("utf-8", "replace")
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


def _source_label(channel, tool, source, status, received_at) -> str:
    origin = f"{tool} {source}" if tool and source else (tool or channel or "unknown")
    parts = [origin, status]
    if received_at:
        parts.append(f"received {received_at[:10]}")
    return ", ".join(parts)


def _folder(path: str) -> str:
    parent = PurePosixPath(path).parent.as_posix()
    return "./" if parent == "." else parent + "/"


def _clip(text: str) -> str:
    return text if len(text) <= LINE_LIMIT else text[: LINE_LIMIT - 3] + "..."
