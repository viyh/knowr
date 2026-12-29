"""Worksheets: a queued change's sources, with the pages and claims an agent needs to interpret them."""

import difflib
import json
import re
import secrets
import textwrap
import threading
from collections import Counter, OrderedDict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from knowr import changes, close, limits
from knowr.approvals import ClaimInfo
from knowr.ask import MEANING_WEIGHT, RANK_OFFSET, tokens
from knowr.index import Snapshot, local_time
from knowr.lines import carry, kept, split, touched
from knowr.pages import CLAIM_ID, main_page, page_path
from knowr.changes import ALPHABET

PROMPTS = {"distill": "distill/0.11", "defrag": "defrag/0.4"}
"""The version of each prompt."""
DEFRAG = "defrag"
"""The channel of sources that name claims and pages to defrag, instead of text to interpret."""
CHECK = "check"
"""The channel of sources that name claims to check against each other."""
DEFRAG_OPS = {
    "gather": ("join_pages",),
    "join": ("create_page", "move_claims"),
    "strays": ("move_claims",),
    "similar": ("merge_claims", "dispute_claims"),
    "organize": ("create_page", "move_claims"),
    "check": ("remove_claim", "replace_claim"),
}
"""The operations an answer can have, by what the change looks at."""
# Open changes whose sources all record deleted files.
DELETIONS_ONLY = "SELECT change FROM raw_source WHERE change IS NOT NULL GROUP BY change HAVING bool_and(origin_deleted)"
KEPT = 500
OTHER_PAGES = 500
"""The most pages a worksheet lists besides those it shows."""
WAS = 2
"""The most earlier versions a check shows of each claim."""
SAYS = 3
"""The most claims, and files, that a page's outline has."""
SAYS_LIMIT = 160
"""The most characters of each of those claims."""
READ_LINES = 400
"""The most lines of a worksheet's sources that are compared with claims by meaning."""
NAMED = re.compile(rf"\b{CLAIM_ID}\b")
REFERRED = "Already on main, shown for claims to cite: write no operations for its lines."
LIMITED = (
    "Every line holds only {limit}. Name that in each new claim (\"{example}, ...\"). A claim without that limit still holds "
    "everywhere else: if a line says the same, `add_source`, and if it differs, `add_claim`, never `flag_conflict` or `replace_claim`."
)
CURRENT_CLAIMS = """
    SELECT v.claim_id, v.page, v.section, v.text, v.strength, v.valid_from, v.valid_until,
           v.recorded_from, coalesce(d.line_from, 0), v.disputes
    FROM current_claim v LEFT JOIN doc d ON d.kind = 'claim' AND d.claim_id = v.claim_id AND d.page = v.page
"""


class WorksheetError(Exception):
    """A worksheet that can't be made, such as one for a change that isn't queued."""


@dataclass
class Worksheet:
    """A worksheet handed out, with what's needed to check the answer against it. space is the space's ID."""

    id: str
    space: str
    change: str
    base: str
    head: str
    sources: dict[str, tuple[str, int]]
    document: dict
    submissions: int = 0
    left_out: int = 0
    """Claims on pages the sources name, or citing earlier versions of their files, that the budget left out."""
    referred: frozenset[str] = frozenset()
    """The refs of sources already on main that a source refers to, shown for claims to cite."""
    lint: frozenset[str] = frozenset()
    """The refs of sources knowr lint wrote."""
    group: close.Group | None = None
    """For a defrag, the claims to look at."""
    names: dict[str, str] = field(default_factory=dict)
    """By ref, the agent and folder a source is limited to, which its claims may name."""
    starts: dict[str, str] = field(default_factory=dict)
    """The pages it lists that aren't there until a claim goes on them, each with its title."""
    failed: Counter[str] = field(default_factory=Counter)
    """How many problems of each kind its failed submissions had, together."""


class Worksheets:
    """The worksheets handed out, kept in memory; one lost to a restart is simply asked for again."""

    def __init__(self, kept: int = KEPT):
        self._kept = kept
        self._items: OrderedDict[str, Worksheet] = OrderedDict()
        self._lock = threading.Lock()

    def new_id(self) -> str:
        with self._lock:
            while True:
                candidate = "w" + "".join(secrets.choice(ALPHABET) for _ in range(8))
                if candidate not in self._items:
                    return candidate

    def add(self, worksheet: Worksheet) -> None:
        with self._lock:
            self._items[worksheet.id] = worksheet
            while len(self._items) > self._kept:
                self._items.popitem(last=False)

    def get(self, worksheet_id: str) -> Worksheet | None:
        with self._lock:
            return self._items.get(worksheet_id)

    def forget(self, space: str) -> None:
        """Drops a space's worksheets."""
        with self._lock:
            self._items = OrderedDict((name, sheet) for name, sheet in self._items.items() if sheet.space != space)


def passages(document: dict) -> list[str]:
    """The lines of a worksheet that operations are for, each after the heading above it, to compare with claims by meaning."""
    found = []
    for entry in document["sources"]:
        if entry["note"] == REFERRED:
            continue
        wanted = {number for start, end in entry["changed"] for number in range(start, end + 1)} if "changed" in entry else None
        heading = ""
        for number, shown in enumerate(entry["text"].split("\n")[:-1], start=1):
            line = shown.split(": ", 1)[1].strip() if ": " in shown else ""
            if title := re.match(r"#{1,6}\s+(.+)", line):
                heading = title.group(1)
            elif any(character.isalnum() for character in line) and (wanted is None or number in wanted):
                found.append(f"{heading}: {line}" if heading else line)
    return list(dict.fromkeys(found))[:READ_LINES]


def build(
    snapshot: Snapshot, worksheet_id: str, change: str | None = None, vectors: list[list[float]] | None = None, cutoff: float = 0.0,
    facts: Mapping[str, ClaimInfo] | None = None, shared: Iterable[str] = (),
) -> Worksheet | None:
    """A worksheet for a queued change, or the oldest one; None when nothing is queued. A change that only
    records deleted files applies without distilling, so it gets none, and a defrag gets one only when it's named. With vectors, those of its passages, claims at
    least cutoff close to one of them count as matches too. shared names the projects that what the space knows is shared for,
    so a page is listed for each that has none."""
    con = snapshot.con
    found = _queued(snapshot, change)
    if found is None:
        return None
    change_id, head = found
    base = con.execute("SELECT value FROM meta WHERE key = 'main'").fetchone()[0]
    rows = con.execute(
        """
        SELECT path, blob, received_at, channel, origin_preset, origin_label, origin_path, origin_project, origin_deleted, origin_previous
        FROM raw_source WHERE change = ? ORDER BY path
        """,
        [change_id],
    ).fetchall()
    if not rows:
        raise WorksheetError(f"change {change_id} has no sources")
    if rows[0][3] in (DEFRAG, CHECK):
        return _defrag(snapshot, worksheet_id, change_id, base, head, rows[0][0], rows[0][1], rows[0][2][:10], facts or {})
    sources = _sources(snapshot, head, rows)
    referred = _add_referred(snapshot, change_id, sources)

    named_pages = any(row[3] != "lint" for row in rows)
    meant = close.to_texts(con, vectors or [], cutoff)
    pages, claims, truncated, left_out = _context(snapshot, [row[0] for row in rows], "\n".join(sources.texts), "\n".join(sources.queries), sources.versions, named_pages, meant)
    shown = {page["path"] for page in pages}
    starts = {path: title for project in shared for path, title in [_first_page(con, project)] if path}
    others = [f"{path}: {title}" for path, title in starts.items()]
    others += [f"{path}: {title}" for path, title in con.execute("SELECT path, title FROM page ORDER BY path").fetchall() if path not in shown]
    document = {
        "schema": "knowr.worksheet/0",
        "worksheet": worksheet_id,
        "space": f"{snapshot.space.name}: {snapshot.config['description']}",
        "prompt": PROMPTS["distill"],
        "today": max(row[2] for row in rows)[:10],
        "sources": sources.entries,
        "pages": pages,
        "other_pages": others[:OTHER_PAGES],
        "claims": claims,
        "truncated": truncated,
    }
    parts = _parts(sources.work, snapshot.config["tell"]["worksheet_budget"])
    if parts:
        document["parts"] = parts
    lint = frozenset(f"s{number}" for number, row in enumerate(rows, start=1) if row[3] == "lint")
    return Worksheet(worksheet_id, snapshot.space.id, change_id, base, head, sources.refs, document, left_out=left_out, referred=referred, lint=lint, names=sources.names, starts=starts)


def _first_page(con, project: str) -> tuple[str, str]:
    """The path and title of a project's main page, or no path if the project has a page, or had this one."""
    path = page_path(f"{project}.md", "reference")
    there = con.execute("SELECT 1 FROM every_page WHERE path = ? OR (NOT archived AND kind <> 'policy' AND split_part(path, '/', 3) IN (?, ?))", [path, project, f"{project}.md"]).fetchone()
    return ("" if there else path), project


def _queued(snapshot: Snapshot, change: str | None) -> tuple[str, str] | None:
    """The ID and head of a queued change to distill, or of the oldest one; None when nothing is queued."""
    con = snapshot.con
    if change is None:
        return con.execute(
            f"SELECT id, head FROM change WHERE status = 'queued' AND id NOT IN ({DELETIONS_ONLY}) "
            "AND id NOT IN (SELECT change FROM raw_source WHERE change IS NOT NULL AND channel IN (?, ?)) ORDER BY updated, id LIMIT 1",
            [DEFRAG, CHECK],
        ).fetchone()
    row = con.execute("SELECT id, head, status FROM change WHERE id = ?", [change]).fetchone()
    if row is None:
        raise WorksheetError(f"space {snapshot.space.name} has no open change {change}")
    if row[2] != "queued":
        raise WorksheetError(f"change {change} is {row[2]}: it waits for review, not for a distill run")
    if con.execute(f"SELECT count(*) FROM ({DELETIONS_ONLY}) WHERE change = ?", [change]).fetchone()[0]:
        raise WorksheetError(f"change {change} only records deleted files: it applies without distilling")
    return row[0], row[1]


@dataclass
class Sources:
    """A change's sources, as its worksheet shows them, and what's looked up by them."""

    entries: list[dict] = field(default_factory=list)
    refs: dict[str, tuple[str, int]] = field(default_factory=dict)
    """Each source's path and how many lines it has, by its ref."""
    names: dict[str, str] = field(default_factory=dict)
    texts: list[str] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    """The lines of each to look for in claims and pages: for a new version of a file, only those that changed or are gone."""
    versions: dict[str, tuple[str, list[str], list[str]]] = field(default_factory=dict)
    """For each new version of a file, the earlier one's path and lines, and its own lines."""
    work: list[tuple[str, int, str]] = field(default_factory=list)
    """The lines that operations are for, each with its source's ref and its number."""
    refers: list[str] = field(default_factory=list)
    """The sources on main that these say to show beside them."""

    def add(self, path: str, lines: list[str], origin: str, note: str | None, name: str) -> dict:
        ref = f"s{len(self.entries) + 1}"
        entry = {"ref": ref, "raw": path, "origin": origin, "note": note, "text": "".join(f"{number}: {line}\n" for number, line in enumerate(lines, start=1))}
        self.entries.append(entry)
        self.refs[ref] = (path, len(lines))
        self.names[ref] = name
        return entry


def _sources(snapshot: Snapshot, head: str, rows: list[tuple]) -> Sources:
    """A change's own sources, each compared with the earlier version of its file if there's one."""
    repo = snapshot.repo
    earlier = _earlier_versions(snapshot.con, rows)
    blobs = repo.read_blobs([row[1] for row in rows] + [blob for _, blob in earlier.values()])
    listed = repo.tree(head, [changes.envelope_path(row[0]) for row in rows])
    data = repo.read_blobs(blob for _, blob in listed.values())
    envelopes = {path: json.loads(data[blob]) for path, (_, blob) in listed.items()}
    sources = Sources(refers=list(dict.fromkeys(item for envelope in envelopes.values() for item in envelope.get("refers", []))))
    for path, blob, _, channel, preset, label, origin_path, project, deleted, _ in rows:
        lines = split(blobs[blob].decode("utf-8", "replace"))
        envelope = envelopes.get(changes.envelope_path(path), {})
        note = "\n".join(filter(None, [envelope.get("note"), _limited(origin_path, project)])) or None
        entry = sources.add(path, lines, _origin(channel, envelope.get("client"), preset, label, origin_path, project, deleted), note, limits.names(origin_path, project))
        query, wanted = lines, range(1, len(lines) + 1)
        if path in earlier:
            earlier_path, earlier_blob = earlier[path]
            old = split(blobs[earlier_blob].decode("utf-8", "replace"))
            entry.update(_changes(earlier_path, old, lines))
            sources.versions[path] = (earlier_path, old, lines)
            wanted = [number for start, end in entry["changed"] for number in range(start, end + 1)]
            query = [lines[number - 1] for number in wanted] + [old[number - 1] for number in sorted(touched(old, lines))] or lines
        sources.texts.append("\n".join(lines))
        sources.queries.append("\n".join(query))
        sources.work += [(entry["ref"], number, lines[number - 1]) for number in wanted]
    return sources


def _add_referred(snapshot: Snapshot, change_id: str, sources: Sources) -> frozenset[str]:
    """Adds the sources on main that a change's own refer to, and returns their refs."""
    own, referred = {entry["raw"] for entry in sources.entries}, set()
    for path in sources.refers:
        if path in own:
            continue
        found = snapshot.con.execute(
            "SELECT blob, channel, origin_preset, origin_label, origin_path, origin_project, origin_deleted FROM raw_source WHERE path = ? AND status = 'applied'",
            [path],
        ).fetchone()
        if found is None:
            raise WorksheetError(f"change {change_id} refers to {path}, which isn't on main")
        blob, channel, preset, label, origin_path, project, deleted = found
        lines = split(snapshot.repo.read_blobs([blob])[blob].decode("utf-8", "replace"))
        entry = sources.add(path, lines, _origin(channel, None, preset, label, origin_path, project, deleted), REFERRED, limits.names(origin_path, project))
        referred.add(entry["ref"])
    return frozenset(referred)


def _defrag(snapshot: Snapshot, worksheet_id: str, change_id: str, base: str, head: str, path: str, blob: str, today: str, facts: Mapping[str, ClaimInfo]) -> Worksheet:
    """The worksheet for a defrag: the claims its source names that are still there, and the pages they're on or
    may move to, or for a gather, an outline of every page."""
    text = snapshot.repo.read_blobs([blob])[blob].decode("utf-8", "replace")
    group = close.read(text)
    if group is None:
        raise WorksheetError(f"change {change_id} doesn't name what to defrag")
    details = _page_entries(snapshot.con)
    document = {
        "schema": "knowr.worksheet/0",
        "worksheet": worksheet_id,
        "space": f"{snapshot.space.name}: {snapshot.config['description']}",
        "prompt": PROMPTS["defrag"],
        "today": today,
        "answer_with": list(DEFRAG_OPS[group.kind]),
        "sources": [{"ref": "s1", "raw": path, "origin": "knowr", "note": None, "text": "".join(f"{number}: {line}\n" for number, line in enumerate(text.strip().split("\n"), start=1))}],
    }
    if group.kind in ("gather", "join"):
        shown = [page for page in group.pages if page in details]
        if not shown:
            raise WorksheetError(f"change {change_id} has nothing left to defrag: its pages are gone")
        document |= {"pages": _outline(snapshot, shown, details) if group.kind == "gather" else [details[page] for page in shown], "apart": []}
        claims = []
    else:
        current = {row[0]: row for row in snapshot.con.execute(CURRENT_CLAIMS).fetchall()}
        claims = [_claim_entry(current[claim_id]) for claim_id in group.claims if claim_id in current]
        if len(claims) < (2 if group.kind == "similar" or (group.kind == "check" and not group.gone) else 1):
            raise WorksheetError(f"change {change_id} has nothing left to defrag: its claims have changed since")
        about = {main_page(page, details) for page in (*(claim["page"] for claim in claims), group.into) if page}
        shown = [page for page in details if main_page(page, details) in about]
        document["pages"] = [details[page] for page in shown]
    if group.kind == "check":
        was: dict[str, list[str]] = {}
        for claim_id, _, text, _, _ in close.reworded(snapshot.con, {claim_id for claim_id, info in facts.items() if info.yours}):
            was.setdefault(claim_id, []).append(text)
        claims = [_told(entry, facts, was.get(entry["id"], [])[:WAS]) for entry in claims if entry["id"] in facts]
    document |= {
        "other_pages": [f"{page}: {entry['title']}" for page, entry in details.items() if page not in shown][:OTHER_PAGES] if group.kind != "check" else [],
        "claims": claims,
        "truncated": False,
    }
    return Worksheet(worksheet_id, snapshot.space.id, change_id, base, head, {"s1": (path, 1)}, document, lint=frozenset({"s1"}), group=group)


def _outline(snapshot: Snapshot, pages: list[str], details: dict[str, dict]) -> list[dict]:
    """What tells which pages are about the same subject: what each one says most, the files its claims come from, and
    the pages its claims are closest to."""
    study = close.study(close.claims(snapshot.con), snapshot.config["defrag"]["similar"])
    texts = dict(snapshot.con.execute("SELECT claim_id, text FROM doc WHERE kind = 'claim'").fetchall())
    files: dict[str, list[str]] = {}
    for page, origin in snapshot.con.execute(
        """
        SELECT d.page, r.origin_path FROM doc d JOIN claim_source s ON s.claim_id = d.claim_id JOIN raw_source r ON r.path = s.raw_path
        WHERE d.kind = 'claim' AND r.origin_path IS NOT NULL GROUP BY ALL ORDER BY d.page, count(*) DESC, r.origin_path
        """
    ).fetchall():
        files.setdefault(page, []).append("/".join(PurePosixPath(origin).parts[-2:]))
    outline = []
    for page in pages:
        claims = study.pages.get(page, ())
        outline.append({
            **{key: details[page][key] for key in ("path", "title", "sections")},
            "claims": len(claims),
            "says": [textwrap.shorten(texts[claim_id], SAYS_LIMIT, placeholder="...") for claim_id in study.typical.get(page, claims)[:SAYS]],
            "files": list(dict.fromkeys(files.get(page, [])))[:SAYS],
            "near": [f"{main} {share:.0%}" for main, share in study.near.get(page, ())],
        })  # fmt: skip
    return outline


def _page_entries(con) -> dict[str, dict]:
    """Every page as a worksheet shows it, by path."""
    sections: dict[str, list[str]] = {}
    for page, path in con.execute("SELECT page, path FROM section ORDER BY page, ordinal").fetchall():
        if path:
            sections.setdefault(page, []).append(" > ".join(path))
    return {
        path: {"path": path, "kind": kind, "title": title, "sections": sections.get(path, [])}
        for path, kind, title in con.execute("SELECT path, kind, title FROM page ORDER BY path").fetchall()
    }


def _claim_entry(row: tuple) -> dict:
    """A claim as a worksheet shows it, from a row of CURRENT_CLAIMS."""
    claim_id, page, section, text, strength, valid_from, valid_until, recorded, _, disputes = row
    return {
        "id": claim_id,
        "page": page,
        "section": " > ".join(section),
        "text": text,
        "strength": strength,
        "from": valid_from,
        "until": valid_until,
        "recorded": local_time(recorded).date().isoformat(),
        **({"disputes": list(disputes)} if disputes else {}),
    }


def _told(entry: dict, facts: Mapping[str, ClaimInfo], was: list[str]) -> dict:
    """A claim as a check's worksheet shows it: with what it said before, who wrote it, when, and the files that say it."""
    info = facts[entry["id"]]
    return {
        "id": entry["id"],
        "page": entry["page"],
        "section": entry["section"],
        "text": entry["text"],
        **({"was": was} if was else {}),
        "written": info.written,
        "by": "person" if info.yours else "agent",
        "files": sorted("/".join(PurePosixPath(path).parts[-2:]) for path in info.files),
        **({"from": entry["from"]} if entry["from"] else {}),
    }


def _limited(path: str | None, project: str | None) -> str:
    """What a worksheet says of a file that holds for only one agent or folder; empty for any other."""
    limit = limits.limit(path, project)
    return LIMITED.format(limit=limit, example=limit[:1].upper() + limit[1:]) if limit else ""


def _parts(work: list[tuple[str, int, str]], budget: int) -> list[list[dict]]:
    """The lines to write operations for, split into parts of at most the budget when there's more than that; none
    when it all fits. A part ends before a new source, a heading, or after a blank line where it can, and holds at
    least half the budget. A line larger than the budget is a part on its own."""
    sizes = [tokens(f"{number}: {line}\n") for _, number, line in work]
    if sum(sizes) <= budget:
        return []
    parts = []
    start = 0
    while start < len(work):
        end, size = start + 1, sizes[start]
        while end < len(work) and size + sizes[end] <= budget:
            size += sizes[end]
            end += 1
        if end < len(work):
            best, rank, held = end, 0, size
            for cut in range(end, start, -1):
                if held < budget / 2:
                    break
                found = _rank(work, cut)
                if found > rank:
                    best, rank = cut, found
                held -= sizes[cut - 1]
            end = best
        parts.append(_ranges(work[start:end]))
        start = end
    return parts


def halve(work: list[tuple[str, int, str]]) -> list[list[dict]]:
    """The lines to write operations for, as two parts of about half each: cut at the best place in the middle
    third, nearest the middle, or nearest the middle where there's none. None for a single line."""
    if len(work) < 2:
        return []
    sizes = [tokens(f"{number}: {line}\n") for _, number, line in work]
    total, held = sum(sizes), 0
    best, score = 1, None
    for cut in range(1, len(work)):
        held += sizes[cut - 1]
        found = (_rank(work, cut) if total / 3 <= held <= 2 * total / 3 else -1, -abs(held - total / 2))
        if score is None or found > score:
            best, score = cut, found
    return [_ranges(work[:best]), _ranges(work[best:])]


def _rank(work: list[tuple[str, int, str]], cut: int) -> int:
    """How good a place it is to start a new part: before a new source, before a heading, after a blank line."""
    if work[cut][0] != work[cut - 1][0]:
        return 3
    if re.match(r"#{1,6}\s", work[cut][2]):
        return 2
    return 1 if not work[cut - 1][2].strip() else 0


def _ranges(lines: list[tuple[str, int, str]]) -> list[dict]:
    ranges: list[dict] = []
    for ref, number, _ in lines:
        if ranges and ranges[-1]["source"] == ref and ranges[-1]["to"] == number - 1:
            ranges[-1]["to"] = number
        else:
            ranges.append({"source": ref, "from": number, "to": number})
    return ranges


def _earlier_versions(con, rows: list[tuple]) -> dict[str, tuple[str, str]]:
    """For each source that's a new version of a file, the newest earlier version on main, as (path, blob). An
    earlier version still waiting in a change is passed over, since its claims aren't in the space yet; a source
    that records a deletion gets none, since a deleted file's claims stay as they are."""
    known = {row[0]: (row[1], row[2], row[3]) for row in con.execute("SELECT path, origin_previous, status, blob FROM raw_source").fetchall()}
    found = {}
    for path, *_, deleted, previous in rows:
        seen = {path}
        while previous and previous not in seen and previous in known and not deleted:
            seen.add(previous)
            following, status, blob = known[previous]
            if status == "applied":
                found[path] = (previous, blob)
                break
            previous = following
    return found


def _changes(earlier: str, old: list[str], new: list[str]) -> dict:
    """What a source changes in its earlier version: the line ranges that are new or different, and the earlier
    version's lines that are gone, numbered as they were. Blank lines don't count."""
    changed: list[int] = []
    removed: list[str] = []
    for tag, old_from, old_to, new_from, new_to in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "insert"):
            changed += [number for number in range(new_from + 1, new_to + 1) if new[number - 1].strip()]
        if tag in ("replace", "delete"):
            removed += [f"{number}: {old[number - 1]}\n" for number in range(old_from + 1, old_to + 1) if old[number - 1].strip()]
    ranges: list[list[int]] = []
    for number in changed:
        if ranges and ranges[-1][1] == number - 1:
            ranges[-1][1] = number
        else:
            ranges.append([number, number])
    return {"earlier": earlier, "changed": ranges, "removed": "".join(removed)}


def _context(
    snapshot: Snapshot,
    raw_paths: list[str],
    text: str,
    query: str,
    versions: dict[str, tuple[str, list[str], list[str]]],
    named_pages: bool = True,
    meant: dict[str, float] | None = None,
) -> tuple[list[dict], list[dict], bool, int]:
    """Pages and claims in the spec's order, up to the worksheet budget: claims the source names by ID, pages it names, claims that cite
    earlier versions of the same files (those whose cited lines the source changes or removes first, then those
    whose lines were already gone, then the rest, each ranked by BM25), then claims ranked by BM25 and by meaning
    together, as ask ranks them, then pages and headings ranked by BM25. The query is the changed and removed lines
    of a new version of a file, and the whole of any other source. meant has each claim close in meaning, closest first.
    Also returns how many claims of the first two kinds the budget left out."""
    con = snapshot.con
    current = {row[0]: row for row in con.execute(CURRENT_CLAIMS + " ORDER BY v.page, 9, v.claim_id").fetchall()}
    page_rows = _page_entries(con)

    claim_scores, page_scores = _scores(con, query)
    candidates: list[tuple[str, str]] = [("claim", claim_id) for claim_id in dict.fromkeys(NAMED.findall(text)) if claim_id in current]
    for path in page_rows if named_pages else ():
        if path in text:
            candidates.append(("page", path))
            candidates += [("claim", claim_id) for claim_id, row in current.items() if row[1] == path]

    lineage = _lineage(con, raw_paths)
    if lineage:
        cited: dict[str, list[tuple[str, int | None, int | None]]] = {}
        for claim_id, raw_path, line_from, line_to in con.execute(
            "SELECT claim_id, raw_path, line_from, line_to FROM claim_source WHERE list_contains(?, raw_path)", [list(lineage)]
        ).fetchall():
            if claim_id in current:
                cited.setdefault(claim_id, []).append((raw_path, line_from, line_to))
        tiers = _tiers(snapshot, cited, lineage, versions)
        order = {claim_id: number for number, claim_id in enumerate(current)}
        candidates += [("claim", claim_id) for claim_id in sorted(cited, key=lambda key: (tiers[key], -claim_scores.get(key, 0.0), order[key]))]
    wanted = {key for kind, key in candidates if kind == "claim"}

    ranks: dict[str, float] = {}
    for listed, weight in ((sorted(claim_scores, key=lambda key: (-claim_scores[key], key)), 1.0), (list(meant or {}), MEANING_WEIGHT)):
        for rank, claim_id in enumerate(listed, start=1):
            ranks[claim_id] = ranks.get(claim_id, 0.0) + weight / (RANK_OFFSET + rank)
    candidates += [("claim", claim_id) for claim_id in sorted(ranks, key=lambda key: -ranks[key]) if claim_id in current]
    candidates += [("page", path) for path in sorted(page_scores, key=lambda key: (-page_scores[key], key)) if path in page_rows]

    pages, claims, truncated = _fill(candidates, current, page_rows, snapshot.config["tell"]["worksheet_budget"])
    return list(pages.values()), list(claims.values()), truncated, len(wanted - set(claims))


def _scores(con, query: str) -> tuple[dict[str, float], dict[str, float]]:
    """How well each claim matches the query, by ID, and each page, by its title, headings, or keywords."""
    ranked = con.execute(
        """
        SELECT kind, page, claim_id, score FROM (
            SELECT *, fts_main_every_doc.match_bm25(id, ?) AS score FROM doc WHERE kind IN ('claim', 'title', 'heading', 'keywords')
        ) WHERE score IS NOT NULL
        """,
        [query],
    ).fetchall()
    claims: dict[str, float] = {}
    pages: dict[str, float] = {}
    for kind, page, claim_id, score in ranked:
        if kind == "claim":
            claims[claim_id] = max(claims.get(claim_id, 0.0), score)
        else:
            pages[page] = max(pages.get(page, 0.0), score)
    return claims, pages


def _lineage(con, raw_paths: list[str]) -> dict[str, str]:
    """Every earlier version of the sources' files, with the source it leads to."""
    previous = dict(con.execute("SELECT path, origin_previous FROM raw_source WHERE origin_previous IS NOT NULL").fetchall())
    lineage: dict[str, str] = {}
    for path in raw_paths:
        seen, walk = {path}, path
        while (walk := previous.get(walk)) and walk not in seen:
            seen.add(walk)
            lineage.setdefault(walk, path)
    return lineage


def _fill(candidates: list[tuple[str, str]], current: dict[str, tuple], page_rows: dict[str, dict], budget: int) -> tuple[dict[str, dict], dict[str, dict], bool]:
    """The pages and claims to show, in order, each claim with its page, up to the budget, and whether it cut them short."""
    used = 0
    pages: dict[str, dict] = {}
    claims: dict[str, dict] = {}
    for kind, key in candidates:
        if key in (claims if kind == "claim" else pages):
            continue
        adding = []
        page = current[key][1] if kind == "claim" else key
        if page not in pages:
            adding.append((pages, page, page_rows[page]))
        if kind == "claim":
            adding.append((claims, key, _claim_entry(current[key])))
        used += sum(tokens(json.dumps(entry, ensure_ascii=False)) for _, _, entry in adding)
        if used > budget:
            return pages, claims, True
        for shown, name, entry in adding:
            shown[name] = entry
    return pages, claims, False


def _tiers(
    snapshot: Snapshot, cited: dict[str, list[tuple[str, int | None, int | None]]], lineage: dict[str, str], versions: dict[str, tuple[str, list[str], list[str]]]
) -> dict[str, int]:
    """For each claim citing an earlier version of a source's file: 0 when the source changes or removes a line it
    cites, 1 when a line it cites was already gone from the version before the source, else 2. Cited lines are
    followed from the version a claim cites to the version before the source."""
    paths = sorted({raw_path for sources in cited.values() for raw_path, _, _ in sources})
    stored = dict(snapshot.con.execute("SELECT path, blob FROM raw_source WHERE list_contains(?, path)", [paths]).fetchall())
    data = snapshot.repo.read_blobs(stored.values())
    texts = {path: split(data[blob].decode("utf-8", "replace")) for path, blob in stored.items()}
    hit = {path: touched(old, new) for path, (_, old, new) in versions.items()}
    blocks: dict[tuple[str, str], list] = {}
    found: dict[str, int] = {}
    for claim_id, sources in cited.items():
        tier = 2
        for raw_path, start, end in sources:
            following = lineage[raw_path]
            if following not in versions or raw_path not in texts:
                continue
            earlier, old, _ = versions[following]
            start, end = (start, end) if start is not None else (1, len(texts[raw_path]))
            if raw_path == earlier:
                where = (start, end)
            else:
                if (raw_path, earlier) not in blocks:
                    blocks[(raw_path, earlier)] = kept(texts[raw_path], old)
                where = carry(start, end, blocks[(raw_path, earlier)])
            if where is None:
                tier = min(tier, 1)
            elif any(number in hit[following] for number in range(where[0], where[1] + 1)):
                tier = 0
        found[claim_id] = tier
    return found


def _origin(channel, client, preset, source, path, project, deleted) -> str:
    """Where a source came from, in a line."""
    origin = f"tell via {channel}" if channel != "vacuum" else "vacuum"
    if client:
        origin += f" ({client})"
    if preset:
        origin += f": {preset} {source or ''}".rstrip() + (f" {path}" if path else "")
        if project:
            origin += f", project {project}"
        if deleted:
            origin += ", deleted at its source"
    return origin
