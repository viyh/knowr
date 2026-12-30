"""What the web UI shows, as data: a space's pages, claims with their history, sources, disputes, and search results."""

from dataclasses import replace
from datetime import datetime, timedelta

from knowr import approvals
from knowr.ask import HIDDEN, AskError, Narrow, answer
from knowr.index import Index, Snapshot, local_time
from knowr.instance import Space
from knowr.intake import MAX_NOTE
from knowr.operations import KEYWORD_LIMIT, MAX_KEYWORDS
from knowr.pages import parse_page
from knowr.review import REASON_LIMIT

SEARCH_BUDGET = 6000
MAX_HISTORY = 50
QUOTES = "\"\u201c\u201d"
WAITING = f"status IN ('queued', 'waiting') AND path NOT IN ({HIDDEN})"


class BrowseError(Exception):
    """Something the space doesn't have."""


def overview(space: Space | None, index: Index) -> dict:
    """The space's description, its counts, how many seconds a waiting change waits, its pages, by path, its archived pages, and the
    limits on what a person can type: keywords for a page, and the characters in a keyword, a reason, and a source's note.
    A shared space or a copy, which has nothing to change here, comes without space, and nothing waits in it."""
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT path, title, kind, claims, changed, keywords FROM page ORDER BY path").fetchall()
        set_aside = snapshot.con.execute(
            """
            SELECT p.path, p.title, p.kind, count(DISTINCT c.claim_id), p.changed, p.keywords
            FROM every_page p JOIN kept_claim c ON c.page = p.path WHERE p.archived GROUP BY ALL ORDER BY p.path
            """
        ).fetchall()
        (sources,) = snapshot.con.execute(f"SELECT count(*) FROM raw_source WHERE {WAITING}").fetchone()
        (disputed,) = snapshot.con.execute("SELECT count(*) FROM current_claim WHERE list_has_any(disputes, (SELECT list(claim_id) FROM current_claim))").fetchone()
        description = " ".join(snapshot.config["description"].split())
    pages, archived = ([_listed(row) for row in found] for found in (rows, set_aside))
    return {
        "space": index.space.name,
        "description": description,
        "pages": pages,
        "archived": archived,
        "claims": sum(page["claims"] for page in pages),
        "queued": sources,
        "disputes": disputed,
        "apply_after": approvals.wait_seconds(space.approvals.get("apply_after", "1d")) if space else None,
        "limits": {"keywords": MAX_KEYWORDS, "keyword": KEYWORD_LIMIT, "reason": REASON_LIMIT, "note": MAX_NOTE},
    }


def _listed(row: tuple) -> dict:
    """A page as lists of pages show it."""
    path, title, kind, claims, changed, keywords = row
    return {"path": path, "title": title, "kind": kind, "claims": claims, "changed": _iso(changed), "keywords": list(keywords or ())}


def page(index: Index, path: str) -> dict:
    """A page in reading order: its sections, each a list of claims and blocks of other text, and then its archived claims.
    raw is its Markdown file as it's stored."""
    with index.reading() as snapshot:
        row = snapshot.con.execute("SELECT text, changed FROM every_page WHERE path = ?", [path]).fetchone()
        if row is None:
            raise BrowseError(f"there's no page {path}")
        parsed = parse_page(row[0], path)
        claims = _claims(snapshot, [claim.id for claim in parsed.claims])
    by_line = {claim.line: claim for claim in parsed.claims}
    archived = []
    text_lines = set(parsed.text_lines)
    sections = []
    for section in parsed.sections:
        items: list[dict] = []
        block: list[str] = []
        first = section.start if section.heading_line is None else section.heading_line + 1
        for number in range(first, section.end + 1):
            claim = by_line.get(number)
            line = parsed.lines[number - 1]
            if claim is None and (number in text_lines or (block and not line.strip())):
                block.append(line)
                continue
            _close(items, block)
            if claim is not None:
                (archived if claim.archived else items).append({"type": "claim", "id": claim.id, "text": claim.text, **claims.get(claim.id, {})})
        _close(items, block)
        if items or (section.path and not parsed.hides(section)):
            sections.append({"path": list(section.path), "items": items})
    return {
        "path": path,
        "title": parsed.title,
        "kind": parsed.kind,
        "keywords": list(parsed.keywords),
        "changed": _iso(row[1]),
        "sections": sections,
        "archived": archived,
        "is_archived": parsed.archived,
        "raw": row[0],
    }


def _close(items: list[dict], block: list[str]) -> None:
    text = "\n".join(block).strip("\n")
    if text.strip():
        items.append({"type": "text", "text": text})
    block.clear()


def claim(index: Index, claim_id: str) -> dict:
    """A claim's versions, newest first, back through the claims it replaced, with its sources and disputes."""
    with index.reading() as snapshot:
        con = snapshot.con
        rows = con.execute(
            """
            WITH RECURSIVE line(claim_id, depth) AS (
                SELECT ?::VARCHAR, 0
                UNION
                SELECT v.claim_id, depth + 1 FROM fact_claim_version v JOIN line ON v.replaced_by = line.claim_id WHERE depth < ?
            ), nearest AS (SELECT claim_id, min(depth) AS depth FROM line GROUP BY claim_id)
            SELECT claim_id, page, section, text, valid_from, valid_until, said_from, recorded_to, status, replaced_by, reason, strength, reviewer, recorded_from
            FROM fact_claim_version JOIN nearest USING (claim_id)
            ORDER BY depth, claim_id, recorded_from DESC, recorded_to IS NULL DESC LIMIT ?
            """,
            [claim_id, MAX_HISTORY, MAX_HISTORY],
        ).fetchall()
        own = [row for row in rows if row[0] == claim_id]
        if not own:
            raise BrowseError(f"there's no claim {claim_id}")
        sources = _sources(snapshot, claim_id)
        rivals = _claims(snapshot, [claim_id]).get(claim_id, {}).get("disputes", [])
        disputed = [{"id": rival, **found} for rival, found in _claims(snapshot, rivals).items() if not found["archived"]]
    versions = [
        {
            "id": row[0], "text": row[3], "valid_from": row[4], "valid_until": row[5], "recorded": _iso(row[6]), "ended": _iso(row[7]),
            "status": row[8], "replaced_by": row[9], "reason": row[10], "strength": row[11], "reviewer": row[12],
            "archived": _iso(row[13]) if row[8] == "archived" else None,
        }
        for row in rows
    ]  # fmt: skip
    return {"id": claim_id, "page": own[0][1], "section": list(own[0][2] or ()), "versions": _joined(versions), "sources": sources, "disputes": disputed}


def _joined(versions: list[dict]) -> list[dict]:
    """Versions, newest first, with those of one claim that say the same thing joined: recorded when the first was,
    ended when the last was or when what replaced it was recorded."""
    found: list[dict] = []
    for version in versions:
        last = found[-1] if found else None
        if last is None or (last["id"], last["text"]) != (version["id"], version["text"]):
            found.append(dict(version))
        elif last["status"] != "current" or last["ended"]:
            last.update(recorded=version["recorded"], ended=last["ended"] or version["ended"], reason=last["reason"] or version["reason"])
    return found


def _sources(snapshot: Snapshot, claim_id: str) -> list[dict]:
    """Where a claim came from: each source, its origin, and the lines cited. A shared space or a copy knows only the device
    or file that a source is from, and who sent it."""
    rows = snapshot.con.execute(
        """
        SELECT s.raw_path, s.line_from, s.line_to, r.blob, r.origin_preset, r.origin_path, r.channel, r.received_at, s.kept, r.origin_label, r.sender
        FROM claim_source s LEFT JOIN raw_source r ON r.path = s.raw_path
        WHERE s.claim_id = ? ORDER BY s.kept, r.received_at DESC, s.raw_path, s.line_from
        """,
        [claim_id],
    ).fetchall()
    if snapshot.repo is None:
        return [{"path": None, "preset": row[4], "label": row[9], "author": row[10], "received": row[7], "kept": row[8]} for row in rows]
    blobs = snapshot.repo.read_blobs(row[3] for row in rows if row[3])
    found = []
    for path, first, last, blob, preset, origin, channel, received, kept, _, _ in rows:
        lines = blobs[blob].decode("utf-8", "replace").split("\n") if blob else []
        quote = "\n".join(lines[first - 1 : last])
        found.append({"path": path, "from": first, "to": last, "quote": quote, "preset": preset, "origin": origin, "channel": channel, "received": received, "kept": kept})
    return found


def raw_source(index: Index, path: str) -> dict:
    """A source as stored, with where it came from and the current claims that cite its lines."""
    with index.reading() as snapshot:
        row = snapshot.con.execute(
            """
            SELECT blob, channel, trust, origin_preset, origin_label, origin_path, origin_project, received_at, status, change
            FROM raw_source WHERE path = ?
            """,
            [path],
        ).fetchone()
        if row is None or snapshot.repo is None:
            raise BrowseError(f"there's no source {path}")
        text = snapshot.repo.read_blobs([row[0]])[row[0]].decode("utf-8", "replace")
        cited = snapshot.con.execute(
            """
            SELECT s.line_from, s.line_to, v.claim_id, v.page, v.text FROM claim_source s
            JOIN current_claim v ON v.claim_id = s.claim_id
            WHERE s.raw_path = ? ORDER BY s.line_from, v.claim_id
            """,
            [path],
        ).fetchall()
    names = ("channel", "trust", "preset", "label", "origin", "project", "received", "status", "change")
    return {
        "path": path,
        "text": text,
        **dict(zip(names, row[1:], strict=True)),
        "claims": [{"from": first, "to": last, "id": claim_id, "page": page, "text": text} for first, last, claim_id, page, text in cited],
    }


def search(index: Index, query: str, narrow: Narrow | None = None) -> dict:
    """What ask finds for a query, best first, and the words in it that match the query's. A query in quotes is
    searched for as written."""
    narrow = narrow or Narrow()
    if len(query) > 2 and query[0] in QUOTES and query[-1] in QUOTES:
        query, narrow = query[1:-1].strip(), replace(narrow, exact=True)
    try:
        found = answer(index, query, budget=SEARCH_BUDGET, narrow=narrow)
    except AskError as error:
        raise BrowseError(str(error)) from None
    with index.reading() as snapshot:
        claims = _claims(snapshot, [item.claim_id for item in found.shown if item.claim_id])
        titles = dict(snapshot.con.execute("SELECT path, title FROM every_page").fetchall())
        changed = dict(snapshot.con.execute("SELECT path, changed FROM every_page").fetchall())
        received = dict(snapshot.con.execute("SELECT path, received_at FROM raw_source").fetchall())
        words = _matching(snapshot, query, [item.text for item in found.shown])
    results = []
    for item in found.shown:
        entry = {"type": item.kind, "page": item.page, "title": titles.get(item.page), "source": item.raw_path, "line": item.line, "text": item.text, "by_meaning": item.by_meaning}
        if item.claim_id:
            entry.update(claims.get(item.claim_id, {}), id=item.claim_id, text=item.text)
        entry["when"] = entry.get("recorded") or received.get(item.raw_path) or _iso(changed.get(item.page))
        results.append(entry)
    return {"query": query, "exact": narrow.exact, "related": index.model() is not None, "found": found.found, "words": words, "results": results}


def _matching(snapshot: Snapshot, query: str, texts: list[str]) -> list[str]:
    """The words in the texts that search takes for one of the query's, in lowercase and without accents."""
    split = "SELECT raw_term, term FROM fts_main_every_doc.analyze_text(?)"
    stems = {stem for _, stem in snapshot.con.execute(split, [query]).fetchall()}
    return sorted({word for word, stem in snapshot.con.execute(split, ["\n".join(texts)]).fetchall() if stem in stems})


def disputes(space: Space, index: Index) -> list[dict]:
    """Each open dispute, oldest first: the claim that disputes others, the claims it disputes, and when time settles it.
    One whose other claims are all gone is left out."""
    wait = timedelta(seconds=approvals.wait_seconds((space.approvals.get("disputes") or {}).get("settle_after", "1d")))
    with index.reading() as snapshot:
        rows = snapshot.con.execute(
            "SELECT claim_id, recorded_from, disputes FROM current_claim WHERE len(disputes) > 0 ORDER BY recorded_from, claim_id"
        ).fetchall()
        ids = [claim_id for row in rows for claim_id in (row[0], *row[2])]
        claims = _claims(snapshot, ids)
        sources = {claim_id: _sources(snapshot, claim_id) for claim_id in claims}
    return [
        {
            "since": _iso(since),
            "settles": (local_time(since) + wait).isoformat(),
            "claims": [{"id": side, **claims[side], "sources": sources[side]} for side in (claim_id, *rivals) if side in claims],
        }
        for claim_id, since, rivals in rows
        if any(rival in claims for rival in rivals)
    ]


def _claims(snapshot: Snapshot, ids: list[str]) -> dict[str, dict]:
    """Current and archived claims by ID: page, section, text, strength, dates, and the claims each is in dispute with."""
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    rows = snapshot.con.execute(
        """
        SELECT claim_id, page, section, text, strength, valid_from, valid_until, recorded_from, disputes, reviewer, status = 'archived'
        FROM kept_claim WHERE list_contains(?, claim_id)
        """,
        [wanted],
    ).fetchall()
    against: dict[str, set[str]] = {row[0]: set(row[8] or ()) for row in rows}
    for claim_id, rivals in snapshot.con.execute(
        "SELECT claim_id, disputes FROM current_claim WHERE len(disputes) > 0"
    ).fetchall():
        for rival in rivals:
            if rival in against:
                against[rival].add(claim_id)
    found = {
        row[0]: {
            "page": row[1], "section": list(row[2] or ()), "text": row[3], "strength": row[4], "reviewer": row[9], "valid_from": row[5], "valid_until": row[6],
            "recorded": _iso(row[7]), "disputes": sorted(against[row[0]]), "archived": row[10],
        }
        for row in rows
    }  # fmt: skip
    return {claim_id: found[claim_id] for claim_id in wanted if claim_id in found}


def _iso(stored: datetime | None) -> str | None:
    return local_time(stored).isoformat() if stored else None
