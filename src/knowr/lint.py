"""knowr lint: deterministic checks of a space's main branch. Each finding has a code, a place, and a message.

Pages and raw files are read from git; dates, sources, and open changes come from the index.
"""

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import PurePosixPath

from knowr import __version__, approvals, changes, limits
from knowr.git import Repo
from knowr.index import Index, local_time
from knowr.instance import Space, is_page_path
from knowr.intake import tell
from knowr.lines import Blocks, carry, kept, split
from knowr.operations import normalize, ungrounded
from knowr.pages import CLAIM_ID, KINDS, PAGES, Claim, Finding, Page, Source, claim_kind, parse_page

LINK = re.compile(r"(?<!!)\[[^\]]*\]\(<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\)")
DAYS = {"d": 1, "w": 7, "y": 365}


def lint(space: Space, index: Index, today: date | None = None) -> list[Finding]:
    """Every finding for the space's main branch, ordered by place."""
    today = today or date.today()
    repo = space.repo
    main = repo.resolve(changes.MAIN)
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
        if not page.archived:
            pages[path] = page.active()
        findings += page.findings
        findings += _links(page, present)
        if path.startswith(f"{PAGES}/") and not path.startswith(tuple(f"{PAGES}/{kind}/" for kind in KINDS)):
            findings.append(Finding("page-folder", path, None, f"not in a kind's folder, so it's read as reference; move it under {PAGES}/ in {', '.join(KINDS)}"))
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT path, received_at, origin_path, origin_project FROM raw_source").fetchall()
        received = {row[0]: row[1] for row in rows}
        names = {row[0]: limits.names(row[2], row[3]) for row in rows}
        recorded = {
            row[0]: local_time(row[1]).date()
            for row in snapshot.con.execute(
                "SELECT claim_id, recorded_from FROM current_claim"
            ).fetchall()
        }
        sources = snapshot.con.execute(
            "SELECT path, origin_tool, origin_path, origin_deleted, received_at, change, status FROM raw_source"
        ).fetchall()
    findings += _sources(repo, main, pages, present, received, names)
    files = _files(row[:5] for row in sources if row[6] == "applied")
    findings += _stale(space.approvals, pages, recorded, _refreshed(repo, main, pages, files), today)
    findings += _duplicates(pages)
    findings += _source_changed(repo, main, pages, present, files)
    findings += _deleted_origins(pages, files)
    findings += _old_changes(sources, today, _days(space.config["lint"]["old_after"]))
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


def _sources(repo, main: str, pages: dict[str, Page], present: set[str], received: dict[str, str], names: dict[str, str]) -> list[Finding]:
    """Cited raw files that are missing, line ranges outside them, and claims whose checkable tokens aren't in their
    sources, checked as the distill run checks them, with the files a claim cites as its sources."""
    cited = sorted({source.path for page in pages.values() for claim in page.claims if claim.footnote for source in claim.footnote.cited})
    blobs = repo.read_blobs(f"{main}:{path}" for path in cited if path in present)
    lines = {path: split(blobs[f"{main}:{path}"].decode("utf-8", "replace")) for path in cited if path in present}
    found = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None:
                continue
            quoted, whole, allowed, checkable = [], [], set(), True
            for source in claim.footnote.cited:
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
                quoted.append(names.get(source.path, ""))
                whole += lines[source.path]
                day = (received.get(source.path) or "")[:10]
                if day:
                    allowed |= {day, (date.fromisoformat(day) - timedelta(days=1)).isoformat()}
            if not checkable or not quoted:
                continue
            missing = ungrounded(claim.text, "\n".join(quoted), "\n".join(whole), allowed)
            if missing:
                listed = ", ".join(dict.fromkeys(missing))
                found.append(Finding("grounding", page.path, claim.line, f"claim {claim.id} has words its sources don't: {listed}"))
    return found


def _stale(rules: dict, pages: dict[str, Page], recorded: dict[str, date], refreshed: dict[str, date], today: date) -> list[Finding]:
    """Current claims unchanged for longer than their page's stale_after, or the rules' for what the claim is for.
    A new source records a new version of a claim, so the date its current version was recorded is also when its
    newest source was added. A newer version of a cited file that keeps the cited lines unchanged counts as a new
    source too."""
    found = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None or claim.footnote.valid_until is not None or claim.id not in recorded:
                continue
            limit = page.stale_after or approvals.stale_after(rules, page.path, claim_kind(page.kind, claim.section))
            days = _days(limit)
            last = max(recorded[claim.id], refreshed.get(claim.id, recorded[claim.id]))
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


@dataclass
class Files:
    """The files sources came from, by tool and path, with their versions on main."""

    of: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Each source's file."""
    versions: dict[tuple[str, str], list[tuple[datetime, str, bool]]] = field(default_factory=lambda: defaultdict(list))
    """Each file's sources: when each came in, its path, and whether it records that the file was deleted."""

    def newest(self, file: tuple[str, str]) -> tuple[datetime, str, bool]:
        return max(self.versions[file], key=lambda version: version[0])

    def records(self) -> set[str]:
        """The sources that record that a file was deleted."""
        return {path for versions in self.versions.values() for _, path, deleted in versions if deleted}


def _files(rows: Iterable[tuple]) -> Files:
    """The files of applied sources, from each one's path, its tool, the path it came from, whether it records a deletion, and when it came in."""
    found = Files()
    for path, tool, origin_path, deleted, received_at in rows:
        if origin_path:
            found.of[path] = (tool or "", origin_path)
            found.versions[found.of[path]].append((datetime.fromisoformat(received_at), path, bool(deleted)))
    return found


def _refreshed(repo: Repo, main: str, pages: dict[str, Page], files: Files) -> dict[str, date]:
    """For each claim, the day the newest version of a file it cites arrived on main with the cited lines unchanged,
    when that's later than the cited version. An edit elsewhere in a file leaves the claim's lines confirmed."""
    versions = {file: sorted(((when, path) for when, path, deleted in all_ if not deleted), reverse=True) for file, all_ in files.versions.items()}
    received_at = {path: when for all_ in versions.values() for when, path in all_}
    wanted: list[tuple[str, Source, list[tuple[datetime, str]]]] = []
    for page in pages.values():
        for claim in page.claims:
            for source in claim.footnote.sources if claim.footnote else ():
                if source.path in received_at:
                    later = [version for version in versions[files.of[source.path]] if version[0] > received_at[source.path]]
                    if later:
                        wanted.append((claim.id, source, later))
    if not wanted:
        return {}
    paths = {source.path for _, source, _ in wanted} | {path for _, _, later in wanted for _, path in later}
    blobs = repo.read_blobs(f"{main}:{path}" for path in paths)
    lines = {path: split(blobs[f"{main}:{path}"].decode("utf-8", "replace")) for path in paths}
    blocks: dict[tuple[str, str], Blocks] = {}
    found: dict[str, date] = {}
    for claim_id, source, later in wanted:
        for received, path in later:
            if (source.path, path) not in blocks:
                blocks[(source.path, path)] = kept(lines[source.path], lines[path])
            if carry(source.start, source.end, blocks[(source.path, path)]) is not None:
                found[claim_id] = max(found.get(claim_id, received.date()), received.date())
                break
    return found


def _source_changed(repo: Repo, main: str, pages: dict[str, Page], present: set[str], files: Files) -> list[Finding]:
    """Current claims none of whose cited lines are still in the newest version of their file, for files the vacuum
    sent as versions. A claim that also cites a source with no versions, or a file whose newest version records its
    deletion (origin-deleted covers those), isn't checked."""
    newest = {path: files.newest(file) for path, file in files.of.items()}
    records = files.records()
    wanted: list[tuple[Page, Claim, str]] = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None or claim.footnote.valid_until is not None or not claim.footnote.sources:
                continue
            sources = claim.footnote.sources
            if any(source.path not in newest or source.path in records or source.path not in present for source in sources):
                continue
            latest = [newest[source.path] for source in sources]
            if any(deleted or path == source.path for (_, path, deleted), source in zip(latest, sources)):
                continue
            if any(path not in present for _, path, _ in latest):
                continue
            wanted.append((page, claim, latest[0][1]))
    if not wanted:
        return []
    paths = {source.path for _, claim, _ in wanted for source in claim.footnote.sources}
    paths |= {newest[source.path][1] for _, claim, _ in wanted for source in claim.footnote.sources}
    data = repo.read_blobs(f"{main}:{path}" for path in paths)
    lines = {path: split(data[f"{main}:{path}"].decode("utf-8", "replace")) for path in paths}
    blocks: dict[tuple[str, str], Blocks] = {}
    found = []
    for page, claim, first in wanted:
        survives = False
        for source in claim.footnote.sources:
            latest = newest[source.path][1]
            if (source.path, latest) not in blocks:
                blocks[(source.path, latest)] = kept(lines[source.path], lines[latest])
            if carry(source.start, source.end, blocks[(source.path, latest)]) is not None:
                survives = True
                break
        if not survives:
            origin = files.of[claim.footnote.sources[0].path][1]
            found.append(Finding("source-changed", page.path, claim.line, f"claim {claim.id} cites lines that the newest version of {origin} ({first}) changed or removed"))
    return found


def _deleted_origins(pages: dict[str, Page], files: Files) -> list[Finding]:
    """Claims citing a source whose source file the vacuum has since reported deleted."""
    gone = {file for file in files.versions if files.newest(file)[2]}
    found = []
    for page in pages.values():
        for claim in page.claims:
            if claim.footnote is None or claim.footnote.valid_until is not None:
                continue
            for source in claim.footnote.sources:
                key = files.of.get(source.path)
                if key in gone:
                    found.append(Finding("origin-deleted", page.path, claim.line, f"claim {claim.id} cites {source.path}, and its source {key[1]} was deleted"))
                    break
    return found


def _days(duration: str) -> int:
    return int(duration[:-1]) * DAYS[duration[-1]]


def _old_changes(sources: list[tuple], today: date, limit: int) -> list[Finding]:
    """Queued or waiting changes whose oldest source arrived more than limit days ago."""
    arrived: dict[str, str] = defaultdict(lambda: "9999")
    for _path, _tool, _origin, _deleted, received_at, change, status in sources:
        if change and status != "applied":
            arrived[change] = min(arrived[change], received_at)
    found = []
    for change, when in sorted(arrived.items()):
        age = (today - date.fromisoformat(when[:10])).days
        if age > limit:
            found.append(Finding("queued-old", f"change {change}", None, f"open for {age} days, since {when[:10]}; review it or reject it"))
    return found


# Findings that need judgment, which lint --worksheet hands to a distill run.
JUDGED = ("source-changed", "origin-deleted", "stale", "grounding")
# The most claims one lint change lists, so each stays reviewable and fits a worksheet.
BATCH = 25
NAMED = re.compile(rf"^claim ({CLAIM_ID}) ")


def open_worksheets(space: Space, index: Index, today: date | None = None, now: datetime | None = None) -> list[dict]:
    """Opens a queued change for each file whose claims have findings that need judgment, and one for claims with
    no versioned file, on the lint channel. Each source lists its claims and findings, and refers to the newest
    version of the file they cite, so the worksheet shows it for claims to cite. A file with more than BATCH such
    claims gets a change for each BATCH. Claims an open lint change already lists are left out. Returns the
    receipts."""
    findings = [item for item in lint(space, index, today) if item.code in JUDGED and NAMED.match(item.message)]
    if not findings:
        return []
    with index.reading() as snapshot:
        con = snapshot.con
        texts = dict(con.execute("SELECT claim_id, text FROM current_claim").fetchall())
        cited: dict[str, list[str]] = defaultdict(list)
        for claim_id, raw_path in con.execute("SELECT claim_id, raw_path FROM claim_source WHERE NOT kept ORDER BY claim_id, raw_path").fetchall():
            cited[claim_id].append(raw_path)
        sources = con.execute("SELECT path, origin_tool, origin_path, origin_deleted, received_at, status, channel, blob FROM raw_source").fetchall()
        waiting = [blob for *_, status, channel, blob in sources if status != "applied" and channel == "lint"]
        listed = set()
        for data in snapshot.repo.read_blobs(waiting).values():
            listed |= set(re.findall(rf"\b{CLAIM_ID}\b", data.decode("utf-8", "replace")))
    files = _files(row[:5] for row in sources if row[5] == "applied")
    groups: dict[tuple[str, str] | None, list[Finding]] = defaultdict(list)
    for item in findings:
        claim_id = NAMED.match(item.message).group(1)
        if claim_id in listed:
            continue
        keys = [files.of[path] for path in cited.get(claim_id, []) if path in files.of]
        groups[keys[0] if keys else None].append(item)
    day = (today or date.today()).isoformat()
    receipts = []
    for key in sorted(groups, key=lambda key: (key is None, key or ("", ""))):
        _, newest, deleted = files.newest(key) if key is not None else (None, "", True)
        refers = [] if deleted else [newest]
        for start in range(0, len(groups[key]), BATCH):
            text = _worksheet_text(day, key, refers, groups[key][start : start + BATCH], texts)
            receipts.append(tell(space, text, channel="lint", client=f"knowr lint {__version__}", refers=refers, now=now))
    return receipts


def _worksheet_text(day: str, key: tuple[str, str] | None, refers: list[str], findings: list[Finding], texts: dict[str, str]) -> str:
    """The lint source for one file's claims: what to do with them, then each claim's finding."""
    if key is None:
        head = f"knowr lint, {day}: claims with findings that need judgment and no file the vacuum sent versions of."
        task = "For each claim below, keep it, replace it, or remove it, as its finding suggests."
    elif refers:
        head = f"knowr lint, {day}: claims citing {key[1]}, whose findings need judgment."
        task = (
            f"Source s2 is the newest version of that file ({refers[0]}). For each claim below: give it new sources in s2 "
            "where s2 still says it, or replace it with what s2 says now. Where s2 no longer says it, remove it only if it "
            "was wrong; if it was true and has ended, end it instead, as below."
        )
    else:
        head = f"knowr lint, {day}: claims citing {key[1]}, which the vacuum reported deleted."
        task = "For each claim below, keep it if it still holds, or remove it."
    when = "the date in s2's file name" if refers else "today"
    history = (
        "To end a claim (an earlier setup, a past event, an old procedure): replace_claim with the same text, its line "
        f"in s1 as the source, and valid_until set to when it ended, or {when} if nothing says."
    )
    lines = [head, task, history]
    lines.append("")
    for item in findings:
        claim_id = NAMED.match(item.message).group(1)
        lines.append(f"- {claim_id} on {item.path}: {texts.get(claim_id, '')}")
        lines.append(f"  {item.code}: {NAMED.sub('', item.message, count=1)}")
    return "\n".join(lines) + "\n"
