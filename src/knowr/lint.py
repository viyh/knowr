"""knowr lint: deterministic checks of a space's main branch. Each finding has a code, a place, and a message.

Pages and raw files are read from git; dates, sources, and open proposals come from the index.
"""

import re
from collections import defaultdict
from datetime import date, timedelta
from pathlib import PurePosixPath

from knowr import policy, proposals
from knowr.index import Index
from knowr.instance import Space, is_page_path
from knowr.operations import checkable_tokens, normalize
from knowr.pages import Finding, Page, parse_page

PENDING_DAYS = 14
LINK = re.compile(r"(?<!!)\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
DAYS = {"d": 1, "w": 7, "y": 365}


def lint(space: Space, index: Index, today: date | None = None) -> list[Finding]:
    """Every finding for the space's main branch, ordered by place."""
    today = today or date.today()
    repo = space.repo
    main = repo.resolve(proposals.MAIN)
    if main is None:
        return []
    present = set(repo.run("ls-tree", "-r", "--name-only", main).splitlines())
    paths = sorted(path for path in present if is_page_path(path))
    blobs = repo.read_blobs(f"{main}:{path}" for path in paths)
    findings: list[Finding] = []
    pages: dict[str, Page] = {}
    for path in paths:
        data = blobs[f"{main}:{path}"]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("utf-8", "replace")
            findings.append(Finding("encoding", path, None, "not valid UTF-8; unreadable bytes are replaced"))
        page = parse_page(text, path)
        pages[path] = page
        findings += page.findings
        findings += _links(page, present)
    with index.reading() as snapshot:
        received = {row[0]: row[1] for row in snapshot.con.execute("SELECT path, received_at FROM raw_input").fetchall()}
        recorded = {
            row[0]: row[1]
            for row in snapshot.con.execute(
                "SELECT claim_id, CAST(recorded_from AS DATE) FROM fact_claim_version WHERE status = 'current' AND recorded_to IS NULL"
            ).fetchall()
        }
        inputs = snapshot.con.execute(
            "SELECT path, origin_tool, origin_path, origin_deleted, received_at, proposal, status FROM raw_input"
        ).fetchall()
    findings += _sources(repo, main, pages, present, received)
    findings += _stale(space.policy, pages, recorded, today)
    findings += _duplicates(pages)
    findings += _deleted_origins(pages, inputs)
    findings += _old_proposals(inputs, today)
    return sorted(findings, key=lambda finding: (finding.path, finding.line or 0, finding.code, finding.message))


def _links(page: Page, present: set[str]) -> list[Finding]:
    """Relative Markdown links to files that aren't on main."""
    found = []
    folder = PurePosixPath(page.path).parent
    for number, line in enumerate(page.lines, start=1):
        for target in LINK.findall(line):
            if re.match(r"^[a-z][a-z0-9+.-]*:", target, re.I) or target.startswith(("#", "/")):
                continue
            relative = target.split("#", 1)[0].split("?", 1)[0]
            if not relative:
                continue
            resolved = _resolve(folder, relative)
            if resolved is None or (resolved not in present and not any(path.startswith(resolved + "/") for path in present)):
                found.append(Finding("broken-link", page.path, number, f"links to {target}, which isn't in the space"))
    return found


def _resolve(folder: PurePosixPath, relative: str) -> str | None:
    parts: list[str] = list(folder.parts) if str(folder) != "." else []
    for part in PurePosixPath(relative).parts:
        if part == "..":
            if not parts:
                return None
            parts.pop()
        elif part != ".":
            parts.append(part)
    return "/".join(parts)


def _sources(repo, main: str, pages: dict[str, Page], present: set[str], received: dict[str, str]) -> list[Finding]:
    """Cited raw files that are missing, line ranges outside them, and claims whose checkable tokens aren't in their sources."""
    cited = sorted({source.path for page in pages.values() for claim in page.claims if claim.footnote for source in claim.footnote.sources})
    blobs = repo.read_blobs(f"{main}:{path}" for path in cited if path in present)
    lines = {path: blobs[f"{main}:{path}"].decode("utf-8", "replace").splitlines() for path in cited if path in present}
    found = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None:
                continue
            quoted, allowed, checkable = [], set(), True
            for source in claim.footnote.sources:
                where = f"{source.path}#L{source.start}" + (f"-{source.end}" if source.end != source.start else "")
                if source.path not in lines:
                    found.append(Finding("source-missing", page.path, claim.line, f"claim {claim.id} cites {source.path}, which isn't on main"))
                    checkable = False
                    continue
                if source.start < 1 or source.end > len(lines[source.path]) or source.start > source.end:
                    found.append(Finding("source-range", page.path, claim.line, f"claim {claim.id} cites {where}, but the file has {len(lines[source.path])} lines"))
                    checkable = False
                    continue
                quoted += lines[source.path][source.start - 1 : source.end]
                day = received.get(source.path, "")[:10]
                if day:
                    allowed |= {day, (date.fromisoformat(day) - timedelta(days=1)).isoformat()}
            if not checkable or not quoted:
                continue
            text = "\n".join(quoted).lower()
            missing = [token for token in checkable_tokens(claim.text) if token.lower() not in allowed and not _appears(token, text)]
            if missing:
                listed = ", ".join(dict.fromkeys(missing))
                found.append(Finding("grounding", page.path, claim.line, f"claim {claim.id} has words its sources don't: {listed}"))
    return found


def _appears(token: str, text: str) -> bool:
    return re.search(rf"(?<![0-9a-z]){re.escape(token.lower())}(?![0-9a-z])", text) is not None


def _stale(rules: dict, pages: dict[str, Page], recorded: dict[str, date], today: date) -> list[Finding]:
    """Current claims unchanged for longer than their page's stale_after. A new source records a new version of a
    claim, so the date its current version was recorded is also when its newest source was added."""
    found = []
    for page in pages.values():
        limit = page.stale_after or policy.stale_after(rules, page.path, page.kind)
        days = int(limit[:-1]) * DAYS[limit[-1]]
        for claim in page.claims:
            if claim.footnote is None or claim.footnote.valid_until is not None or claim.id not in recorded:
                continue
            last = recorded[claim.id]
            if (today - last).days > days:
                found.append(Finding("stale", page.path, claim.line, f"claim {claim.id} has had no new source since {last.isoformat()} ({limit} on this page)"))
    return found


def _duplicates(pages: dict[str, Page]) -> list[Finding]:
    """The same claim text on more than one page; the first place it appears is named in each later one."""
    first: dict[str, tuple[str, str]] = {}
    found = []
    for page in pages.values():
        for claim in page.claims:
            key = normalize(claim.text)
            if key in first and first[key][0] != page.path:
                where, claim_id = first[key]
                found.append(Finding("duplicate", page.path, claim.line, f"claim {claim.id} says the same as {claim_id} on {where}"))
            first.setdefault(key, (page.path, claim.id))
    return found


def _deleted_origins(pages: dict[str, Page], inputs: list[tuple]) -> list[Finding]:
    """Claims citing an input whose source file the vacuum has since reported deleted."""
    latest: dict[tuple[str, str], tuple[str, bool]] = {}
    origin_of: dict[str, tuple[str, str]] = {}
    for path, tool, origin_path, deleted, received_at, _proposal, status in inputs:
        if not origin_path or status != "merged":
            continue
        key = (tool or "", origin_path)
        origin_of[path] = key
        if key not in latest or received_at > latest[key][0]:
            latest[key] = (received_at, bool(deleted))
    gone = {key for key, (_, deleted) in latest.items() if deleted}
    found = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None or claim.footnote.valid_until is not None:
                continue
            for source in claim.footnote.sources:
                key = origin_of.get(source.path)
                if key in gone:
                    found.append(Finding("origin-deleted", page.path, claim.line, f"claim {claim.id} cites {source.path}, and its source {key[1]} was deleted"))
                    break
    return found


def _old_proposals(inputs: list[tuple], today: date) -> list[Finding]:
    """Pending or held proposals whose oldest input arrived more than PENDING_DAYS ago."""
    arrived: dict[str, str] = defaultdict(lambda: "9999")
    for _path, _tool, _origin, _deleted, received_at, proposal, status in inputs:
        if proposal and status != "merged":
            arrived[proposal] = min(arrived[proposal], received_at)
    found = []
    for proposal, when in sorted(arrived.items()):
        age = (today - date.fromisoformat(when[:10])).days
        if age > PENDING_DAYS:
            found.append(Finding("pending-old", f"proposal {proposal}", None, f"open for {age} days, since {when[:10]}; review it or reject it"))
    return found
