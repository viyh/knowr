"""Worksheets: an unprocessed change's sources, with the pages and claims an agent needs to interpret them."""

import difflib
import json
import re
import secrets
import threading
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from knowr.ask import tokens
from knowr.index import Snapshot
from knowr.lines import carry, kept, touched
from knowr.pages import CLAIM_ID
from knowr.changes import ALPHABET

INSTRUCTIONS = "interpret/0.10"
# Open changes whose sources all record deleted files.
DELETIONS_ONLY = "SELECT change FROM raw_source WHERE change IS NOT NULL GROUP BY change HAVING bool_and(origin_deleted)"
KEPT = 500
NAMED = re.compile(rf"\b{CLAIM_ID}\b")
REFERRED = "Already on main, shown for claims to cite: write no operations for its lines."
CURRENT_CLAIMS = """
    SELECT v.claim_id, v.page, v.section, v.text, v.strength, v.valid_from, v.valid_until,
           CAST(v.recorded_from AS DATE), coalesce(d.line_from, 0), v.disputes
    FROM fact_claim_version v LEFT JOIN doc d ON d.kind = 'claim' AND d.claim_id = v.claim_id AND d.page = v.page
    WHERE v.status = 'current' AND v.recorded_to IS NULL
"""


class WorksheetError(Exception):
    """A worksheet that can't be made, such as one for a change that isn't unprocessed."""


@dataclass
class Worksheet:
    """A worksheet handed out, with what's needed to check the answer against it."""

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


def build(snapshot: Snapshot, worksheet_id: str, change: str | None = None) -> Worksheet | None:
    """A worksheet for an unprocessed change, or the oldest one; None when nothing is unprocessed. A change that only
    records deleted files applies without processing, so it gets none."""
    con = snapshot.con
    if change is None:
        row = con.execute(f"SELECT id, head FROM change WHERE status = 'unprocessed' AND id NOT IN ({DELETIONS_ONLY}) ORDER BY updated, id LIMIT 1").fetchone()
        if row is None:
            return None
    else:
        row = con.execute("SELECT id, head, status FROM change WHERE id = ?", [change]).fetchone()
        if row is None:
            raise WorksheetError(f"space {snapshot.space} has no open change {change}")
        if row[2] != "unprocessed":
            raise WorksheetError(f"change {change} is {row[2]}: it waits for review, not for a processing run")
        if con.execute(f"SELECT count(*) FROM ({DELETIONS_ONLY}) WHERE change = ?", [change]).fetchone()[0]:
            raise WorksheetError(f"change {change} only records deleted files: it applies without processing")
    change_id, head = row[0], row[1]
    base = con.execute("SELECT value FROM meta WHERE key = 'main'").fetchone()[0]

    rows = con.execute(
        """
        SELECT path, blob, received_at, channel, origin_tool, origin_label, origin_path, origin_project, origin_deleted, origin_previous
        FROM raw_source WHERE change = ? ORDER BY path
        """,
        [change_id],
    ).fetchall()
    if not rows:
        raise WorksheetError(f"change {change_id} has no sources")
    earlier = _earlier_versions(con, rows)
    blobs = snapshot.repo.read_blobs([row[1] for row in rows] + [blob for _, blob in earlier.values()])
    listed = snapshot.repo.tree(head, [envelope_path(row[0]) for row in rows])
    data = snapshot.repo.read_blobs(blob for _, blob in listed.values())
    envelopes = {path: json.loads(data[blob]) for path, (_, blob) in listed.items()}

    sources, refs, texts, queries, work = [], {}, [], [], []
    versions: dict[str, tuple[str, list[str], list[str]]] = {}
    for number, (path, blob, received_at, channel, tool, source, origin_path, project, deleted, _) in enumerate(rows, start=1):
        ref = f"s{number}"
        lines = _lines(blobs[blob].decode("utf-8", "replace"))
        envelope = envelopes.get(envelope_path(path), {})
        entry = {
            "ref": ref,
            "raw": path,
            "origin": _origin(channel, envelope.get("client"), tool, source, origin_path, project, deleted),
            "note": envelope.get("note"),
            "text": "".join(f"{line_number}: {line}\n" for line_number, line in enumerate(lines, start=1)),
        }
        query = lines
        if path in earlier:
            earlier_path, earlier_blob = earlier[path]
            old = _lines(blobs[earlier_blob].decode("utf-8", "replace"))
            entry.update(_changes(earlier_path, old, lines))
            versions[path] = (earlier_path, old, lines)
            changed = [lines[number - 1] for start, end in entry["changed"] for number in range(start, end + 1)]
            gone = [old[number - 1] for number in sorted(touched(old, lines))]
            query = (changed + gone) or lines
        sources.append(entry)
        refs[ref] = (path, len(lines))
        texts.append("\n".join(lines))
        queries.append("\n".join(query))
        wanted = {number for start, end in entry["changed"] for number in range(start, end + 1)} if "changed" in entry else None
        work += [(ref, line_number, line) for line_number, line in enumerate(lines, start=1) if wanted is None or line_number in wanted]
    referred = set()
    for path in dict.fromkeys(item for envelope in envelopes.values() for item in envelope.get("refers", [])):
        if path in {entry["raw"] for entry in sources}:
            continue
        found = con.execute(
            "SELECT blob, channel, origin_tool, origin_label, origin_path, origin_project, origin_deleted FROM raw_source WHERE path = ? AND status = 'applied'",
            [path],
        ).fetchone()
        if found is None:
            raise WorksheetError(f"change {change_id} refers to {path}, which isn't on main")
        blob, channel, tool, source, origin_path, project, deleted = found
        lines = _lines(snapshot.repo.read_blobs([blob])[blob].decode("utf-8", "replace"))
        ref = f"s{len(sources) + 1}"
        sources.append({
            "ref": ref,
            "raw": path,
            "origin": _origin(channel, None, tool, source, origin_path, project, deleted),
            "note": REFERRED,
            "text": "".join(f"{line_number}: {line}\n" for line_number, line in enumerate(lines, start=1)),
        })  # fmt: skip
        refs[ref] = (path, len(lines))
        referred.add(ref)
    today = max(row[2] for row in rows)[:10]

    named_pages = any(row[3] != "lint" for row in rows)
    pages, claims, truncated, left_out = _context(snapshot, [row[0] for row in rows], "\n".join(texts), "\n".join(queries), versions, named_pages)
    document = {
        "schema": "knowr.worksheet/0",
        "worksheet": worksheet_id,
        "space": f"{snapshot.space}: {snapshot.config['description']}",
        "instructions": INSTRUCTIONS,
        "today": today,
        "sources": sources,
        "pages": pages,
        "claims": claims,
        "truncated": truncated,
    }
    parts = _parts(work, snapshot.config["tell"]["worksheet_budget"])
    if parts:
        document["parts"] = parts
    lint = frozenset(f"s{number}" for number, row in enumerate(rows, start=1) if row[3] == "lint")
    return Worksheet(worksheet_id, snapshot.space, change_id, base, head, refs, document, left_out=left_out, referred=frozenset(referred), lint=lint)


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
) -> tuple[list[dict], list[dict], bool, int]:
    """Pages and claims in the spec's order, up to the worksheet budget: claims the source names by ID, pages it names, claims that cite
    earlier versions of the same files (those whose cited lines the source changes or removes first, then those
    whose lines were already gone, then the rest, each ranked by BM25), then claims, pages, and headings ranked by
    BM25. The query is the changed and removed lines of a new version of a file, and the whole of any other source.
    Also returns how many claims of the first two kinds the budget left out."""
    con = snapshot.con
    current = {row[0]: row for row in con.execute(CURRENT_CLAIMS + " ORDER BY v.page, 9, v.claim_id").fetchall()}
    page_rows = {row[0]: row for row in con.execute("SELECT path, kind, title FROM page ORDER BY path").fetchall()}
    sections: dict[str, list[str]] = {}
    for page, path in con.execute("SELECT page, path FROM section WHERE len(path) > 0 ORDER BY page, ordinal").fetchall():
        sections.setdefault(page, []).append(" > ".join(path))

    ranked = con.execute(
        """
        SELECT kind, page, claim_id, score FROM (
            SELECT *, fts_main_doc.match_bm25(id, ?) AS score FROM doc WHERE kind IN ('claim', 'title', 'heading', 'keywords')
        ) WHERE score IS NOT NULL
        """,
        [query],
    ).fetchall()
    claim_scores: dict[str, float] = {}
    page_scores: dict[str, float] = {}
    for kind, page, claim_id, score in ranked:
        if kind == "claim":
            claim_scores[claim_id] = max(claim_scores.get(claim_id, 0.0), score)
        else:
            page_scores[page] = max(page_scores.get(page, 0.0), score)

    candidates: list[tuple[str, str]] = [("claim", claim_id) for claim_id in dict.fromkeys(NAMED.findall(text)) if claim_id in current]
    for path in page_rows if named_pages else ():
        if path in text:
            candidates.append(("page", path))
            candidates += [("claim", claim_id) for claim_id, row in current.items() if row[1] == path]

    previous = dict(con.execute("SELECT path, origin_previous FROM raw_source WHERE origin_previous IS NOT NULL").fetchall())
    lineage: dict[str, str] = {}
    for path in raw_paths:
        seen, walk = {path}, path
        while (walk := previous.get(walk)) and walk not in seen:
            seen.add(walk)
            lineage.setdefault(walk, path)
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

    candidates += [("claim", claim_id) for claim_id in sorted(claim_scores, key=lambda key: (-claim_scores[key], key)) if claim_id in current]
    candidates += [("page", path) for path in sorted(page_scores, key=lambda key: (-page_scores[key], key)) if path in page_rows]

    budget = snapshot.config["tell"]["worksheet_budget"]
    used = 0
    truncated = False
    pages: dict[str, dict] = {}
    claims: dict[str, dict] = {}
    for kind, key in candidates:
        if key in (claims if kind == "claim" else pages):
            continue
        adding = []
        page = current[key][1] if kind == "claim" else key
        if page not in pages:
            page_kind, title = page_rows[page][1], page_rows[page][2]
            adding.append(("page", page, {"path": page, "kind": page_kind, "title": title, "sections": sections.get(page, [])}))
        if kind == "claim":
            claim_id, page, section, claim_text, strength, valid_from, valid_until, recorded, _, disputes = current[key]
            adding.append(
                (
                    "claim",
                    claim_id,
                    {
                        "id": claim_id,
                        "page": page,
                        "section": " > ".join(section),
                        "text": claim_text,
                        "strength": strength,
                        "from": valid_from,
                        "until": valid_until,
                        "recorded": recorded.isoformat(),
                        **({"disputes": list(disputes)} if disputes else {}),
                    },
                )
            )
        cost = sum(tokens(json.dumps(entry, ensure_ascii=False)) for _, _, entry in adding)
        if used + cost > budget:
            truncated = True
            break
        used += cost
        for added_kind, added_key, entry in adding:
            (claims if added_kind == "claim" else pages)[added_key] = entry
    return list(pages.values()), list(claims.values()), truncated, len(wanted - set(claims))


def _tiers(
    snapshot: Snapshot, cited: dict[str, list[tuple[str, int | None, int | None]]], lineage: dict[str, str], versions: dict[str, tuple[str, list[str], list[str]]]
) -> dict[str, int]:
    """For each claim citing an earlier version of a source's file: 0 when the source changes or removes a line it
    cites, 1 when a line it cites was already gone from the version before the source, else 2. Cited lines are
    followed from the version a claim cites to the version before the source."""
    paths = sorted({raw_path for sources in cited.values() for raw_path, _, _ in sources})
    stored = dict(snapshot.con.execute("SELECT path, blob FROM raw_source WHERE list_contains(?, path)", [paths]).fetchall())
    data = snapshot.repo.read_blobs(stored.values())
    texts = {path: _lines(data[blob].decode("utf-8", "replace")) for path, blob in stored.items()}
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


def envelope_path(path: str) -> str:
    return str(PurePosixPath(path).with_suffix(".json"))


def _lines(text: str) -> list[str]:
    """A source's lines, numbered as the index numbers them."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def _origin(channel, client, tool, source, path, project, deleted) -> str:
    """Where a source came from, in a line."""
    origin = f"tell via {channel}" if channel != "vacuum" else "vacuum"
    if client:
        origin += f" ({client})"
    if tool:
        origin += f": {tool} {source or ''}".rstrip() + (f" {path}" if path else "")
        if project:
            origin += f", project {project}"
        if deleted:
            origin += ", deleted at its source"
    return origin
