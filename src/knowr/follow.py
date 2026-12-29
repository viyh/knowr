"""Following what people and agents write, so claims change with it: a claim whose lines a person took out of their own
files goes, and claims that are close in meaning are checked against each other when one is new, so an outdated one
doesn't stay beside it."""

import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from knowr import __version__, approvals, changes, close, defrag, intake, projects, review
from knowr.changes import File
from knowr.claims import claim_info
from knowr.close import Group
from knowr.defrag import disputed, earlier, lost_words, past
from knowr.index import Index
from knowr.instance import Space
from knowr.lines import split
from knowr.meaning import Unavailable
from knowr.operations import Base
from knowr.pages import page_kind
from knowr.resolve import RULES, project_page
from knowr.sharing import PRESET as SHARED
from knowr.words import plural
from knowr.worksheets import CHECK, DEFRAG

log = logging.getLogger("knowr.follow")

TAKEN_OUT = "you took it out of "
"""How the reason starts for a claim that went because a person's file no longer says it."""
NO_LONGER = "the device it came from no longer has it"
"""The reason for a claim that went because no page that a device shares says it any more."""
GONE_CLAIMS = 8
"""The most claims checked against text a person took out."""
TOOK_OUT = "SELECT text, max(recorded_from) FROM fact_claim_version WHERE status = 'removed' AND recorded_to IS NULL AND starts_with(reason, ?) GROUP BY text ORDER BY text"
"""The claims a person took out and hasn't brought back, each with when it went."""
MARK = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+|^\s*#{1,6}\s+|^\s*>\s?")
HEADING = re.compile(r"\s*#{1,6}\s")


@dataclass(frozen=True)
class Cited:
    """One source of a claim: where it's from, the lines it cites, and whether a person wrote it."""

    raw: str
    start: int
    end: int
    file: File | None
    yours: bool
    kept: bool
    project: str | None = None
    """The project whose own file it is."""
    shared: bool = False
    """Whether it's a page that a device shares."""


@dataclass
class Standing:
    """What the newest version of each file says, next to what claims cite."""

    cited: dict[str, list[Cited]] = field(default_factory=dict)
    """Each current claim's sources."""
    claims: dict[str, tuple[str, str]] = field(default_factory=dict)
    """Each current claim's page and text."""
    lines: dict[str, list[str]] = field(default_factory=dict)
    """The lines of each cited source."""
    says: dict[File, str] = field(default_factory=dict)
    """What each file's newest version says, as plain() has it; nothing for one that's gone."""
    open: set[File] = field(default_factory=set)
    """Files with a version that isn't distilled yet, or that the vacuum's list no longer has."""
    yours: dict[File, str | None] = field(default_factory=dict)
    """The files a person writes, each with the project whose own file it is, or None."""
    shared: set[File] = field(default_factory=set)
    """The pages that devices share, each as one file."""
    back: set[str] = field(default_factory=set)
    """Claims that went for this before and that a person brought back, and those they wrote on the page themselves."""

    def followed(self, claim_id: str) -> list[Cited]:
        """The sources that a claim goes with: what a person wrote, or if it's only from pages that devices share, those."""
        cited = self.cited.get(claim_id, [])
        return [source for source in cited if source.yours] or (cited if all(source.shared for source in cited) else [])

    def written(self, claim_id: str) -> tuple[list[tuple[Cited, str, set[str | None]]], list[tuple[Cited, str]]]:
        """The lines that a claim cites from the sources it goes with, as plain() has them: those still there, each with
        where, by said(), and those taken out. Headings count only when there's nothing else."""
        lines = [(source, line) for source in self.followed(claim_id) for line in self.lines.get(source.raw, [])[source.start - 1 : source.end] if plain(line)]
        lines = [(source, line) for source, line in lines if not HEADING.match(line)] or lines
        still = {source: self.said(source, " ".join(plain(line) for one, line in lines if one == source)) for source, _ in lines}
        left, missing = [], []
        for source, line in lines:
            if where := still[source] or self.said(source, plain(line)):
                left.append((source, plain(line), where))
            else:
                missing.append((source, plain(line)))
        return left, missing

    def said(self, source: Cited, text: str) -> set[str | None]:
        """Where a person still says something from one of their files: the projects whose own files do, and None for
        everywhere. Another project's file doesn't count for a project's. For a page that a device shares, those of the
        others count too."""
        if source.file is None or source.file in self.open or _within(text, self.says.get(source.file, "")):
            return {source.project}
        files = self.yours | (dict.fromkeys(self.shared) if source.shared else {})
        return {project for file, project in files.items() if (source.project is None or project in (None, source.project)) and _within(text, self.says.get(file, ""))}

    def places(self, claim_id: str) -> set[File]:
        """The files whose newest version still says a claim."""
        return {
            source.file for source in self.cited.get(claim_id, ())
            if source.file and not source.kept and any(self.said_there(source, plain(line)) for line in self.lines.get(source.raw, [])[source.start - 1 : source.end])
        }  # fmt: skip

    def said_there(self, source: Cited, line: str) -> bool:
        assert source.file is not None
        return source.file in self.open or _within(line, self.says.get(source.file, ""))


def plain(text: str) -> str:
    """Text as compared between versions: without a list, heading, or quote mark, in lowercase, with single spaces."""
    return " ".join(MARK.sub("", text).lower().split())


def _within(line: str, text: str) -> bool:
    """Whether text has a line's words in a row, as whole words."""
    return bool(line) and re.search(rf"(?<!\w){re.escape(line)}(?!\w)", text) is not None


def look(space: Space, index: Index) -> Standing:
    """What claims cite, and what the files they cite say now."""
    labels = set(approvals.user_files(space.approvals))
    found = Standing()
    with index.reading() as snapshot:
        con = snapshot.con
        found.claims = {row[0]: row[1:] for row in con.execute("SELECT claim_id, page, text FROM current_claim WHERE valid_until IS NULL").fetchall()}
        rows = con.execute(
            "SELECT path, blob, trust, origin_preset, origin_path, origin_label, origin_previous, origin_deleted, origin_uncollected, received_at, status, origin_project, origin_device FROM raw_source"
        ).fetchall()
        cited = con.execute("SELECT claim_id, raw_path, line_from, line_to, kept FROM claim_source").fetchall()
        found.back = {row[0] for row in con.execute("SELECT DISTINCT claim_id FROM fact_claim_version WHERE status = 'removed' AND (starts_with(reason, ?) OR reason = ?) OR edited IS NOT NULL AND recorded_to IS NULL", [TAKEN_OUT, NO_LONGER]).fetchall()}
        older = {row[6] for row in rows if row[6]}
        of: dict[str, tuple[File | None, bool, str | None, bool]] = {}
        newest: dict[File, tuple] = {}
        for path, blob, trust, preset, origin, label, _, deleted, uncollected, received, status, project, device in rows:
            file = (preset or "", origin, device or "") if origin else None
            of[path] = (file, trust == "user" or label in labels, project if preset == approvals.PROJECTS else None, preset == SHARED)
            if file is None:
                continue
            if label in labels:
                found.yours[file] = project if preset == approvals.PROJECTS else None
            if preset == SHARED:
                found.shared.add(file)
            if status != "applied":
                found.open.add(file)
                continue
            order = (path not in older, datetime.fromisoformat(received), not deleted, path)
            if file not in newest or order > newest[file][0]:
                newest[file] = (order, blob, deleted, uncollected)
        found.open |= {file for file, (_, _, _, uncollected) in newest.items() if uncollected}
        blobs = {row[0]: row[1] for row in rows}
        for claim_id, raw, start, end, kept in cited:
            if claim_id in found.claims and start is not None:
                file, yours, project, shared = of.get(raw, (None, False, None, False))
                found.cited.setdefault(claim_id, []).append(Cited(raw, start, end, file, yours, kept, project, shared))
        wanted = {source.raw for sources in found.cited.values() for source in sources}
        data = snapshot.repo.read_blobs({blobs[raw] for raw in wanted if raw in blobs} | {blob for _, blob, deleted, _ in newest.values() if not deleted})
    found.lines = {raw: split(data[blobs[raw]].decode("utf-8", "replace")) for raw in wanted if raw in blobs}
    found.says = {file: " ".join(plain(line) for line in split(data[blob].decode("utf-8", "replace"))) for file, (_, blob, deleted, _) in newest.items() if not deleted}
    return found


# What a person took out of their files


def taken_out(standing: Standing) -> tuple[dict[str, str], dict[str, tuple[tuple[str, ...], tuple[str, ...]]]]:
    """The claims with none of their lines left in a person's files, each with why they go; and the claims
    that say more than the lines still there, each with the lines that are gone and those still there, only the ones that
    share a word with it if any do. What an agent noted doesn't keep a claim a person took back. A claim that's only from
    pages that devices share goes the same way, once none of them says it."""
    gone: dict[str, str] = {}
    partly: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {}
    for claim_id in standing.cited:
        left, missing = standing.written(claim_id)
        if not missing or claim_id in standing.back:
            continue
        if not left:
            gone[claim_id] = next(NO_LONGER if source.shared else f"{TAKEN_OUT}{source.file[1]}" for source, _ in missing if source.file)
            continue
        words = set(lost_words("", [standing.claims[claim_id][1]]))
        lines_left = tuple(dict.fromkeys(line for _, line, _ in left))
        still = tuple(line for line in lines_left if set(lost_words(line, words)) < words) or lines_left
        text = " ".join(still)
        over = set(lost_words(text, words))
        if lines := tuple(dict.fromkeys(line for _, line in missing if over & set(lost_words(text, [line])))):
            partly[claim_id] = (lines, still)
    return gone, partly


def withdraw(space: Space, index: Index, now: datetime | None = None) -> dict | None:
    """Removes the claims whose lines a person took out of their own files, or that no device shares any more, as a change of its own on main, unless the
    space keeps them; None if there's none. A claim brought back by an undo stays. A general rule that only a project's
    own file still has moves to that project's page."""
    if space.config["tell"]["deleted"] != "remove":
        return None
    standing = look(space, index)
    gone, _ = taken_out(standing)
    narrower = _narrower(standing, gone)
    if not gone and not narrower:
        return None
    repo = space.repo
    with repo.write_lock():
        main = repo.resolve(changes.MAIN)
        assert main is not None
        base = Base.load(repo, main)
        same = {claim.id for page in base.pages.values() for claim in page.active().claims if claim.id in standing.claims and claim.text == standing.claims[claim.id][1]}
        operations: list[dict] = [{"op": "remove_claim", "claim": claim_id, "reason": gone[claim_id]} for claim_id in gone if claim_id in same]
        removed = [operation["claim"] for operation in operations]
        created: set[str] = set()
        for claim_id, project in narrower.items():
            if claim_id in same:
                page = project_page(project, base, created, operations)
                operations.append({"op": "move_claims", "claims": [claim_id], "page": page, "section": RULES})
        if not operations:
            return None
        applied = defrag.apply(base, operations)
        change = changes.new_id(repo)
        places = sorted({gone[claim_id].removeprefix(TAKEN_OUT) for claim_id in removed} - {NO_LONGER})
        left = sum(gone[claim_id] == NO_LONGER for claim_id in removed)
        counts = Counter(operation["op"] for operation in operations)
        parts = [f"Removed {plural(len(removed) - left, 'claim')} you took out of {places[0] if len(places) == 1 else plural(len(places), 'file')}"] if places else []
        parts += [f"{'removed' if parts else 'Removed'} {plural(left, 'claim')} that no device shares any more"] if left else []
        parts += [f"{'moved' if parts else 'Moved'} {plural(counts['move_claims'], 'rule')} that only a project still has to its page"] if counts["move_claims"] else []
        trailers = [f"Knowr-Change: {change}", "Knowr-Ops: " + ", ".join(f"{op}={count}" for op, count in sorted(counts.items()))]
        trailers += [f"Knowr-Remove: {claim_id}: {reason}" for claim_id, reason in applied.removed.items()]
        files: dict[str, bytes | None] = {path: text.encode("utf-8") for path, text in applied.texts.items()} | dict.fromkeys(applied.gone)
        when = (now or datetime.now().astimezone()).replace(microsecond=0).isoformat()
        summary = ", and ".join(parts)
        commit = repo.make_commit(main, files, summary + "\n\n" + "\n".join([*trailers, changes.AUTO_DECISION]) + "\n", when)
        review.fast_forward(space, commit)
    log.info("follow: space %s: removed %d claim(s) whose sources no longer say them", space.name, len(removed))
    return {"change": change, "removed": removed, "pages": sorted({*applied.texts, *applied.gone}), "summary": summary}


def _narrower(standing: Standing, gone: Mapping[str, str]) -> dict[str, str]:
    """The rules on policy pages that a person took out of the files for every project and that one project's own file
    still has, each with the project."""
    found = {}
    for claim_id in standing.cited:
        if claim_id in gone or claim_id in standing.back or page_kind(standing.claims[claim_id][0]) != "policy":
            continue
        left, _ = standing.written(claim_id)
        where = {project for _, _, places in left for project in places}
        if len(where) == 1 and None not in where and any(source.yours and source.project is None for source in standing.cited[claim_id]):
            found[claim_id] = str(where.pop())
    return found


# Checking claims against each other


@dataclass(frozen=True)
class Before:
    """What earlier checks and merges looked at."""

    pairs: frozenset[frozenset[str]]
    gone: frozenset[tuple[str, str]]
    """Claims, each with a text it was checked against that a person took out."""


def before(space: Space, con) -> Before:
    looked = [group for group in past(space, earlier(con, (CHECK, DEFRAG))).groups if group.kind in ("check", "similar")]
    pairs = {frozenset((first, other)) for group in looked if not group.gone for first in group.claims for other in group.claims if first != other}
    return Before(frozenset(pairs), frozenset((claim_id, text) for group in looked for claim_id in group.claims for text in group.gone))


def groups(rows: Sequence[tuple], standing: Standing, looked: Before, settings: Mapping, skip: Collection[str] = (), rules: Mapping[str, str] | None = None, dates: Mapping[str, str] | None = None) -> list[Group]:
    """Claims to check against each other: each group has one claim and those closest to it that it hasn't been checked
    against. A claim can have more than one row, with what it said before. settings has how close two must be, and two on
    the same page. Claims that the newest version of one file both says aren't checked against each other, unless dates,
    which has the day each of an agent's notes is from, has a different one for each. Neither are rules for different
    places."""
    import numpy

    rows = [row for row in rows if row[3] is not None and row[0] in standing.claims and row[0] not in skip]
    if len(rows) < 2:
        return []
    places, dates = {row[0]: standing.places(row[0]) for row in rows}, dates or {}
    vectors = numpy.array([row[3] for row in rows], dtype=numpy.float32)
    pages = numpy.array([row[1] for row in rows])
    due: dict[str, dict[str, float]] = {}
    for start in range(0, len(rows), close.ROWS):
        scores = vectors[start : start + close.ROWS] @ vectors.T
        together = pages[start : start + close.ROWS, None] == pages
        for first, second in zip(*numpy.nonzero(scores >= numpy.where(together, settings["same_page"], settings["similar"]))):
            number = int(first) + start
            if number >= second:
                continue
            one, other = rows[number][0], rows[int(second)][0]
            both_said = places[one] & places[other] and not (one in dates and other in dates and dates[one] != dates[other])
            if one == other or both_said or defrag.apart(rules or {}, one, other) or frozenset((one, other)) in looked.pairs:
                continue
            score = max(float(scores[first, second]), due.get(one, {}).get(other, 0.0))
            due.setdefault(one, {})[other] = due.setdefault(other, {})[one] = score
    found = []
    while due:
        lead = max(due, key=lambda claim_id: (len(due[claim_id]), claim_id))
        near = sorted(due[lead], key=lambda claim_id: (-due[lead][claim_id], claim_id))[: close.CHECK_CLAIMS - 1]
        together = (lead, *near)
        found.append((max(due[lead].values()), Group("check", together)))
        for one in together:
            for other in together:
                due.get(one, {}).pop(other, None)
        due = {claim_id: others for claim_id, others in due.items() if others}
    return [group for _, group in sorted(found, key=lambda item: -item[0])]


def to_check(space: Space, index: Index) -> list[Group]:
    """Every group of claims that hasn't been checked, closest first, after the claims that say more than a person's
    files do now, or what a person took out."""
    standing = look(space, index)
    with index.reading() as snapshot:
        facts = claim_info(snapshot.con, space.approvals, space.senders)
        yours, dates = {claim_id for claim_id, info in facts.items() if info.yours}, {claim_id: info.since for claim_id, info in facts.items() if not info.yours}
        rows, skip, looked = close.claims(snapshot.con) + close.reworded(snapshot.con, yours), disputed(snapshot.con), before(space, snapshot.con)
        settings, rules = snapshot.config, projects.rules(snapshot.con, approvals.user_files(space.approvals))
    _, partly = taken_out(standing)
    found = [
        Group("check", (claim_id,), gone=new, still=still)
        for claim_id, (lines, still) in partly.items()
        if claim_id not in skip and (new := tuple(line for line in lines if (claim_id, line) not in looked.gone))
    ]
    if settings["tell"]["deleted"] == "remove":
        found += repeats(space, index)
    else:
        found = []
    return found + groups(rows, standing, looked, settings["check"], skip, rules, dates)


def repeats(space: Space, index: Index) -> list[Group]:
    """The claims from agents' notes that may still say what a person took out, by what they took out. A claim noted
    since then stays."""
    model = index.model()
    if model is None:
        return []
    with index.reading() as snapshot:
        rows = snapshot.con.execute(TOOK_OUT, [TAKEN_OUT]).fetchall()
    if not rows:
        return []
    texts = {" ".join(text.split()): when for text, when in rows}
    try:
        vectors = model.passages(list(texts))
    except Unavailable:
        return []
    found = []
    with index.reading() as snapshot:
        facts = claim_info(snapshot.con, space.approvals, space.senders)
        recorded = dict(snapshot.con.execute("SELECT claim_id, recorded_from FROM current_claim").fetchall())
        looked, skip = before(space, snapshot.con), disputed(snapshot.con)
        cutoff = min(snapshot.config["check"][key] for key in ("similar", "same_page"))
        for (text, when), vector in zip(texts.items(), vectors):
            near = [
                claim_id for claim_id in close.to_texts(snapshot.con, [vector], cutoff)
                if claim_id in facts and claim_id not in skip and not facts[claim_id].yours and recorded[claim_id] <= when and (claim_id, text) not in looked.gone
            ]  # fmt: skip
            if near:
                found.append(Group("check", tuple(near[:GONE_CLAIMS]), gone=(text,)))
    return found


def open_checks(space: Space, found: Iterable[Group], now: datetime | None = None) -> list[dict]:
    """Opens a queued change for each group, and returns their receipts."""
    return [intake.tell(space, group.text(), channel=CHECK, client=f"knowr check {__version__}", now=now) for group in found]


def as_applied(operations: Sequence[Mapping], claims: Mapping[str, approvals.ClaimInfo], apart: Callable[[str, str], bool]) -> tuple[list[dict], list[str]]:
    """The operations a check proposes, as they apply: what a person wrote never yields to an agent's note, and rules for
    different places, as apart says, stay side by side."""
    made: list[dict] = []
    notes: list[str] = []
    for operation in operations:
        claim_id, by = operation["claim"], operation["by"]
        if by and apart(claim_id, by):
            notes.append(f"kept {claim_id} and {by}, which are rules for different places")
        elif by and claims[claim_id].yours and not claims[by].yours:
            notes.append(f"kept {claim_id}, which you wrote")
        elif by and claims[by].yours and not claims[claim_id].yours and operation["op"] == "remove_claim":
            made.append({**operation, "reason": f"you wrote {by}, which says otherwise"})
        else:
            made.append(dict(operation))
    return made, notes
