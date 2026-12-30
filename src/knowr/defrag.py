"""Defrag: gathering what's about one subject, merging claims that say the same, and organizing big pages into a main
page and subpages. It finds what to look at, checks what a model proposes, and turns it into page edits. A claim's
text, sources, dates, and strength survive a move, and a merged claim keeps every source, name, number, and date of
the ones it's made of."""

import contextlib
import logging
import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from itertools import zip_longest
from pathlib import PurePosixPath
from typing import Any

import jsonschema

from knowr import __version__, approvals, changes, close, edits, intake, projects, review
from knowr.close import Group
from knowr.edits import EditError
from knowr.files import schema
from knowr.git import Repo
from knowr.index import Index
from knowr.instance import Space
from knowr.operations import BACKTICKS, MAX_KEYWORDS, NOTE_LIMIT, SUMMARY_LEFT_OUT, SUMMARY_LIMIT, Applied, Base, OperationError, Problem, _appears, _filed, _page_path, _shorten, _text, checkable_tokens
from knowr.pages import KINDS, SECTION_KINDS, Claim, claim_kind, main_page, page_kind, page_path, parse_page
from knowr.secrets import SecretFinding
from knowr.words import plural
from knowr.worksheets import DEFRAG, DEFRAG_OPS, Worksheet

log = logging.getLogger("knowr.defrag")

CHANNEL = DEFRAG
CLOSER = "knowr"
"""Who closes a defrag or check with nothing left to look at."""
STAGES = ("gather", "strays", "similar", "organize")
"""The stages of a run, in order. Each starts once the one before is distilled, since it works on what that left."""
GATHER_PAGES = 150
"""The most pages one gather outlines."""
STRAY_CLAIMS = 40
"""The most claims in a group of strays."""
SUBPAGE = 10
"""A new subpage has more claims than this, and a subpage with no more can go back to its main page."""
SECTIONS = {"policy": "Rules", "procedure": "Steps", "status": "Status"}
"""The section of a main page that claims from each kind of page go to."""
NO_SUBJECT = frozenset({*KINDS, *SECTION_KINDS, *(f"{kind}-pages" for kind in KINDS), "policies", "procedures", "general", "general-policy", "general-policies", "general-rules", "preferences", "notes", "other", "misc"})
"""Names that say what kind of page it is, not what it's about."""
STRENGTHS = {"imported": 0, "agent": 1, "reviewed": 2}
NEW_SHARE = 0.2
"""How much of a page must be new since a defrag looked at it, for it to be looked at again."""
WORD = re.compile(r"[^\W_]+(?:['’][^\W_]+)?")
FILLER = frozenset(
    "a an the is are was were be been being am it its this that these those there here and or of to in on at for with by from as into onto "
    "exist exists has have had having do does did done can could may might will would shall should which who whom whose what when where while then than so "
    "such also too very i you he she we they my your his her our their me him us them".split()
)
"""Words a merged claim can leave out or add."""
LIMITING = frozenset("not no never none nothing nobody only without except unless until neither nor".split())
"""Words that change what a claim means, which a merged claim never loses."""


# Finding what to defrag


@dataclass
class Past:
    """What earlier defrags looked at, and what a person kept apart."""

    groups: list[Group] = field(default_factory=list)
    gathered: dict[str, float] = field(default_factory=dict)
    """When each page was last looked at with all the others, or joined by others, in seconds."""
    organized: set[str] = field(default_factory=set)
    """The claims of pages that were organized. A page made of them needs no look with the others."""
    apart: set[frozenset[str]] = field(default_factory=set)
    """Pairs of pages whose join a person rejected or undid."""
    joined: int = 0
    """How many pages were joined to another."""
    stage: str | None = None
    """What the queued changes of a run look at."""


def earlier(con, channels: Sequence[str] = (CHANNEL,)) -> list[tuple]:
    """The sources of defrags that applied or are still open: each one's blob, when it came in, its status, and its change."""
    return con.execute("SELECT blob, received_at, status, change FROM raw_source WHERE list_contains(?, channel)", [list(channels)]).fetchall()


def past(space: Space, rows: list[tuple], aside: Collection[str] = ()) -> Past:
    """What earlier defrags did, from the rows of those that applied or are still open, and from the rejected ones in git.
    The changes in aside, which no model works on, don't say what stage a run is in."""
    found = Past()
    texts = space.repo.read_blobs({row[0] for row in rows})
    for blob, received, status, change in rows:
        group = close.read(texts[blob].decode("utf-8", "replace"))
        if group is None:
            continue
        found.groups.append(group)
        if status == "queued" and change not in aside:
            found.stage = "gather" if group.kind == "join" else group.kind
        if group.kind in ("gather", "join"):
            at = datetime.fromisoformat(received).timestamp()
            found.gathered |= {page: max(at, found.gathered.get(page, 0.0)) for page in (*group.pages, *filter(None, [group.into]))}
        if group.kind == "organize":
            found.organized.update(group.claims)
        if group.kind == "join" and status == "applied":
            found.joined += len(group.pages)
    rejected = space.repo.run("for-each-ref", "--format=%(objectname) %(contents:trailers:key=Knowr-Decision,valueonly,separator=%x20)", changes.REJECTED_PREFIX)
    rejects = _rejects(space.repo, [line[:40] for line in rejected.splitlines() if line and f"rejected by {CLOSER}:" not in line])
    found.groups += rejects
    undone = [entry for entry in review.applied_changes(space.repo) if entry["undone"]]
    added = review.added(space.repo, undone)
    takebacks = _groups(space.repo, [f"{entry['last']}:{path}" for entry in undone for path in added[entry["change"]]])
    found.joined -= sum(len(group.pages) for group in takebacks if group.kind == "join")
    found.apart |= {frozenset((page, group.into)) for group in (*rejects, *takebacks) if group.kind == "join" for page in group.pages}
    return found


def _rejects(repo: Repo, tips: list[str]) -> list[Group]:
    """The defrags among the sources that branches ending at these commits add to main."""
    if not tips:
        return []
    revisions = "".join(f"{tip}\n" for tip in tips) + f"^{changes.MAIN}\n"
    out = repo.run("log", "--stdin", "--format=%x1e%H", "--name-only", "--diff-filter=A", "--", "raw/", input=revisions)
    records = (record.split("\n") for record in out.split("\x1e")[1:])
    return _groups(repo, [f"{commit}:{path}" for commit, *paths in records for path in paths if path and not path.endswith(".json")])


def _groups(repo: Repo, names: list[str]) -> list[Group]:
    """The defrags among these sources, each by its commit and path."""
    texts = repo.read_blobs(names)
    return [group for name in names if (group := close.read(texts[name].decode("utf-8", "replace"))) is not None]


def groups(study: close.Study, before: Past, settings: Mapping, skip: Iterable[str] = ()) -> dict[str, list[Group]]:
    """What's left to look at in each stage. No claim is in two groups of a stage, so one group's changes don't touch
    another's claims. Claims in skip are left alone."""
    skip = set(skip)
    return {
        "gather": _gather(study, before),
        "strays": _strays(study, before, skip),
        "similar": _similar(study, before, skip),
        "organize": _organize(study, before, settings["page_size"]),
    }


def _gather(study: close.Study, before: Past) -> list[Group]:
    """All the pages, when one of them hasn't been looked at with the others yet, or a fifth of its claims are newer than that."""

    def due(page: str) -> bool:
        at = before.gathered.get(page, before.gathered.get(main_page(page, study.pages)))
        new = [claim_id not in before.organized if at is None else study.recorded.get(claim_id, 0.0) > at for claim_id in study.pages[page]]
        return sum(new) / len(new) >= NEW_SHARE

    pages = sorted(study.pages, key=lambda page: (not due(page), page))
    if len({main_page(page, study.pages) for page in pages}) < 2 or not due(pages[0]):
        return []
    return [Group("gather", pages=tuple(sorted(pages[:GATHER_PAGES])))]


def _strays(study: close.Study, before: Past, skip: set[str]) -> list[Group]:
    """Claims that are closest to another subject's, by that subject. General rules and a subject's own don't trade places."""
    seen = {(claim_id, group.into) for group in before.groups if group.kind == "strays" for claim_id in group.claims}
    into: dict[str, list[str]] = {}
    for page, claims in study.pages.items():
        for claim_id in claims:
            main = study.strays.get(claim_id)
            if main and claim_id not in skip and (claim_id, main) not in seen and "policy" not in (page_kind(page), page_kind(main)):
                into.setdefault(main, []).append(claim_id)
    return [Group("strays", tuple(ids[:STRAY_CLAIMS]), into=main) for main, ids in sorted(into.items(), key=lambda item: (-len(item[1]), item[0]))]


def _similar(study: close.Study, before: Past, skip: set[str]) -> list[Group]:
    together = {frozenset((first, other)) for group in before.groups if group.kind == "similar" for first in group.claims for other in group.claims if first != other}
    sets: dict[str, list[str]] = {}
    for first, other, _ in study.pairs:
        if frozenset((first, other)) in together or first in skip or other in skip:
            continue
        a, b = sets.get(first, [first]), sets.get(other, [other])
        if a is b or len(a) + len(b) > close.SIMILAR_CLAIMS:
            continue
        a += b
        for claim_id in a:
            sets[claim_id] = a
    return [Group("similar", tuple(ids)) for ids in {id(ids): ids for ids in sets.values() if len(ids) > 1}.values()]


def _organize(study: close.Study, before: Past, size: int) -> list[Group]:
    """Pages over the size, while enough of their claims haven't been looked at on them. Policy pages stay whole, since
    every session starts with all of their rules."""
    found = []
    for page, claims in sorted(study.pages.items(), key=lambda item: (-len(item[1]), item[0])):
        seen = {claim_id for group in before.groups if group.kind == "organize" and group.page == page for claim_id in group.claims}
        new = [claim_id for claim_id in claims if claim_id not in seen]
        if page_kind(page) != "policy" and len(claims) > size and len(new) / len(claims) >= NEW_SHARE:
            found.append(Group("organize", tuple(new[: close.PAGE_CLAIMS]), page))
    return found


def disputed(con) -> set[str]:
    """The claims in a dispute, on either side."""
    rows = con.execute("SELECT claim_id, disputes FROM current_claim WHERE len(disputes) > 0").fetchall()
    return {claim_id for first, others in rows for claim_id in (first, *others)}


@dataclass
class State:
    """What the Health page shows for a space: its fragmentation, what a run would look at, and what runs have done."""

    fragmentation: float | None
    found: dict[str, list[Group]]
    claims: int
    pages: int
    open: int
    """Changes from a run that aren't distilled yet."""
    queued: int
    """Changes that aren't from a run and aren't distilled yet."""
    last: str | None
    settings: Mapping = field(default_factory=dict)
    gathered: int = 0
    merged: int = 0
    subpages: int = 0
    stage: str | None = None
    """The stage the queued changes from a run are in."""

    def ahead(self) -> int:
        """How many changes the stages after this one would open, by what there is to look at now."""
        if not self.open or self.stage not in STAGES:
            return 0
        return sum(min(len(self.found[name]), self.settings["limit"]) for name in STAGES[STAGES.index(self.stage) + 1 :])

    def as_dict(self) -> dict:
        return {
            "fragmentation": self.fragmentation,
            "gather": sum(len(group.pages) for group in self.found["gather"]),
            "strays": sum(len(group.claims) for group in self.found["strays"]),
            "similar": len(self.found["similar"]),
            "organize": len(self.found["organize"]),
            "gathered": self.gathered,
            "merged": self.merged,
            "subpages": self.subpages,
            "claims": self.claims,
            "pages": self.pages,
            "open": self.open,
            "ahead": self.ahead(),
            "stage": self.stage,
            "last": self.last,
            "enabled": self.settings["enabled"],
            "interval": self.settings["interval"],
        }


def apart(rules: Mapping[str, str], first: str, other: str) -> bool:
    """Whether two claims are rules for different places, by projects.rules: two projects, one and everywhere,
    or one and just a folder or an agent in it."""
    return first in rules and other in rules and rules[first] != rules[other]


@dataclass
class Runs:
    """How a space's runs stand, for as long as the service is up."""

    looked: tuple[tuple, State] | None = None
    """What the space had when its state was last worked out, and the state, set together since requests share them."""
    ran: datetime | None = None
    """When the last one started or went on."""
    stage: int | None = None
    """The stage that the run goes on with once its changes are distilled; None when none is under way."""
    opened: int = 0
    """How many changes the stage under way started with."""


def look(space: Space, index: Index, aside: Collection[str] = ()) -> State:
    """Works out a space's state from its index, which is only held while its rows are read. The queued changes in aside,
    which no model works on, don't count as open or queued."""
    with index.reading() as snapshot:
        con, settings = snapshot.con, snapshot.config["defrag"]
        claims, sources, disputes = close.claims(con), earlier(con), disputed(con)
        rules = projects.rules(con, approvals.user_files(space.approvals))
        rows = con.execute("SELECT status, channel = ?, change FROM raw_source WHERE change IS NOT NULL", [CHANNEL]).fetchall()
        (last,) = con.execute("SELECT max(received_at) FROM raw_source WHERE channel = ?", [CHANNEL]).fetchone()
        (merged,) = con.execute("SELECT count(DISTINCT claim_id) FROM fact_claim_version WHERE status = 'replaced' AND recorded_to IS NULL AND (reason = ? OR ends_with(reason, ?))", [close.MERGED, f"; {close.MERGED}"]).fetchone()
    study, before = close.study(claims, settings["similar"]), past(space, sources, aside)
    study = replace(study, pairs=tuple(pair for pair in study.pairs if not apart(rules, pair[0], pair[1])))
    waiting = [ours for status, ours, change in rows if status == "queued" and change not in aside]
    return State(
        study.fragmentation, groups(study, before, settings, disputes), sum(map(len, study.pages.values())), len(study.pages), sum(waiting),
        len(waiting) - sum(waiting), last, settings, before.joined, merged, sum(main_page(page, study.pages) != page for page in study.pages), before.stage,
    )  # fmt: skip


def run(space: Space, index: Index, stage: int = 0, now: datetime | None = None, aside: Collection[str] = ()) -> tuple[list[dict], int | None]:
    """Opens a queued change for each group of the first stage, from this one on, that has any, up to the limit.
    Returns their receipts and the stage to go on with once they're distilled, or None when there's nothing left. The
    last stage goes on until then, since a page can have more claims than one change looks at. While changes from
    a run are queued, but for those in aside, it opens none."""
    close_gone(space, index)
    state = look(space, index, aside)
    if state.open:
        return [], stage
    client = f"knowr defrag {__version__}"
    for number, name in list(enumerate(STAGES))[stage:]:
        if found := state.found[name]:
            receipts = [intake.tell(space, group.text(), channel=CHANNEL, client=client, now=now) for group in found[: state.settings["limit"]]]
            log.info("defrag: space %s: %s: %d of %d to look at", space.name, name, len(receipts), len(found))
            return receipts, min(number + 1, len(STAGES) - 1)
    return [], None


def due(state: State, ran: datetime | None, now: datetime) -> bool:
    """Whether it's time for a run on its own: they're on, nothing else waits to be distilled, and the last one, by its
    changes or by when this service last looked, was long enough ago."""
    if not state.settings["enabled"] or state.queued or state.open:
        return False
    times = [ran] if ran else []
    if state.last:
        times.append(datetime.fromisoformat(state.last))
    text = state.settings["interval"]
    return not times or now - max(times) >= timedelta(hours=int(text[:-1]) * {"h": 1, "d": 24, "w": 168}[text[-1]])


def close_gone(space: Space, index: Index) -> list[str]:
    """Closes queued defrags and checks with too few of their claims or pages left to look at, and returns them. One
    that changed meanwhile is left."""
    with index.reading() as snapshot:
        rows = snapshot.con.execute(
            "SELECT r.change, c.head, r.blob FROM raw_source r JOIN change c ON c.id = r.change WHERE list_contains(?, r.channel) AND c.status = 'queued'", [list(close.CHANNELS)]
        ).fetchall()
        if not rows:
            return []
        present = {name for row in snapshot.con.execute("SELECT claim_id, page FROM current_claim").fetchall() for name in row}
        texts = space.repo.read_blobs([blob for *_, blob in rows])
    closed = []
    for change, head, blob in rows:
        group = close.read(texts[blob].decode("utf-8", "replace"))
        if group is None or not group.enough(present):
            with contextlib.suppress(review.ReviewError):
                review.reject(space, change, CLOSER, "its claims have changed since", head)
                closed.append(change)
    return closed


# Checking an answer


def tidy(submission: Any, base: Base, worksheet: Worksheet) -> Any:
    """Files new pages in their kind's folder, cuts a long summary, leaves rules where they are if they'd stop being
    rules, and puts first the claim that stays in a merge: a rule, then the strongest."""
    if not isinstance(submission, dict) or not isinstance(submission.get("operations"), list):
        return submission
    strength = {claim["id"]: STRENGTHS[claim["strength"]] for claim in worksheet.document["claims"] if "strength" in claim}
    operations = []
    paths = _paths(submission["operations"], base)
    for operation in _filed(submission["operations"], base):
        if _shaped(operation):
            operation = _subject(operation, base)
        ids = operation.get("claims") if isinstance(operation, dict) and operation.get("op") == "merge_claims" else None
        if isinstance(ids, list) and all(isinstance(claim_id, str) for claim_id in ids):
            operation = {**operation, "claims": sorted(dict.fromkeys(ids), key=lambda claim_id: (-_rule(claim_id, base), -strength.get(claim_id, 0)))}
        elif ended := _ended(operation, base, paths):
            operation = {**operation, "claims": [claim_id for claim_id in operation["claims"] if claim_id not in ended] or operation["claims"]}
        operations.append(operation)
    tidied = {key: value for key, value in submission.items() if key != "skipped"} | {"operations": operations}
    if isinstance(tidied.get("summary"), str):
        tidied["summary"] = _shorten(tidied["summary"], SUMMARY_LIMIT)
    return tidied


def _rule(claim_id: str, base: Base) -> int:
    """2 for a rule on a policy page, 1 for one in a subject's own rules, and 0 for any other claim."""
    page = base.claims.get(claim_id)
    if page is None:
        return 0
    if page_kind(page) == "policy":
        return 2
    return int(claim_kind(page_kind(page), _claim(base, claim_id).section) == "policy")


def _paths(operations: Iterable[Any], base: Base) -> set[str]:
    """The pages there are, with the ones these operations create."""
    created = {operation.get("page") for operation in _filed(operations, base) if isinstance(operation, dict) and operation.get("op") == "create_page"}
    return {*base.texts, *(path for path in created if isinstance(path, str))}


def _ended(operation: Any, base: Base, paths: set[str]) -> list[str]:
    """The rules among the claims this moves that would stop being rules there: only a policy page's claims, and the
    rules of a main page, start a session."""
    if not isinstance(operation, dict) or operation.get("op") != "move_claims":
        return []
    page, section, ids = (operation.get(name) for name in ("page", "section", "claims"))
    if not isinstance(page, str) or not isinstance(section, str) or not isinstance(ids, list):
        return []
    top = (section.partition(">")[0].strip(),)
    stays = claim_kind(page_kind(page), top) == "policy" and main_page(page, paths) == page
    return [claim_id for claim_id in ids if isinstance(claim_id, str) and (rule := _rule(claim_id, base)) and (not stays or (rule == 2 and page_kind(page) != "policy"))]


def _shaped(operation: Any) -> bool:
    """Whether this names a subject and its pages."""
    if not isinstance(operation, dict) or operation.get("op") != "join_pages":
        return False
    pages = operation.get("pages")
    return isinstance(operation.get("title"), str) and isinstance(pages, list) and bool(pages) and all(isinstance(page, str) for page in pages)


def _subject(operation: dict, base: Base) -> dict:
    """A subject with its pages' paths in full, and its main page as `page`, apart from the `pages` that join it."""

    def full(name: Any) -> Any:
        fits = [path for kind in KINDS if isinstance(name, str) and (path := page_path(name, kind)) in base.texts]
        return name if name in base.texts or len(fits) != 1 else fits[0]

    pages = [full(name) for name in operation["pages"]]
    main = _main_page(operation["title"], pages, base)
    return {**operation, "page": main, "pages": [page for page in dict.fromkeys(pages) if page != main and not _stays(page, main, base)]}


def _main_page(title: str, pages: Sequence[str], base: Base) -> str:
    """The main page of a subject: the page named for it, or a new one. A page alone in its subject is its own."""
    kind = "policy" if {page_kind(page) for page in pages} == {"policy"} else "reference"
    name = intake.slug(title)
    fits = [
        path
        for path, page in base.pages.items()
        if not page.archived and page_kind(path) == kind and main_page(path, base.texts) == path and (PurePosixPath(path).stem == name or page.title.casefold() == title.casefold())
    ]
    if fits:
        return min(fits, key=lambda path: (path not in pages, PurePosixPath(path).stem != name, path))
    return pages[0] if len(pages) == 1 else page_path(f"{name}.md", kind)


def _stays(page: str, main: str, base: Base) -> bool:
    """Whether a page is a subpage of this main page with enough claims to stay one."""
    return page in base.pages and main_page(page, base.texts) == main != page and len(base.pages[page].claims) > SUBPAGE


def check(worksheet: Worksheet, submission: Any, base: Base, config: dict, scan: Callable[[str], list[SecretFinding]]) -> list[Problem]:
    """Every problem with an answer to a defrag worksheet; an empty list means it passes."""
    assert worksheet.group is not None
    kind = worksheet.group.kind
    problems = _shape(submission, DEFRAG_OPS[kind])
    if problems:
        return [replace(problem, kind="format") for problem in problems]
    if submission["worksheet"] != worksheet.id:
        return [Problem(None, "worksheet", f"this answers worksheet {submission['worksheet']}, not {worksheet.id}", kind="reference")]
    operations = submission["operations"]
    problems += _text(None, "summary", submission["summary"], SUMMARY_LIMIT)
    shown = set(base.claims) if kind == "join" else {claim["id"] for claim in worksheet.document["claims"]}
    created = {operation["page"] for operation in operations if operation["op"] == "create_page"}
    used = {operation["page"] for operation in operations if operation["op"] == "move_claims"}
    if kind == "gather":
        return problems + _joins(operations, worksheet, base, scan)
    paths = _paths(operations, base)
    seen: dict[tuple[str, str], int] = {}
    in_dispute = {claim_id for page in base.pages.values() for claim in page.claims if claim.footnote for claim_id in ((claim.id, *claim.footnote.disputes) if claim.footnote.disputes else ())}
    for index, operation in enumerate(operations):
        op, ids = operation["op"], operation.get("claims") or [name for name in (operation.get("claim"),) if name]
        for claim_id in ids:
            if claim_id not in shown or claim_id not in base.claims:
                problems.append(Problem(index, "claims", f"the worksheet has no claim {claim_id}", kind="reference"))
            elif seen.setdefault((op, claim_id), index) != index:
                problems.append(Problem(index, "claims", f"operation {seen[(op, claim_id)]} already has {claim_id}", kind="consistency"))
        if any(problem.index == index for problem in problems):
            continue
        if op in ("move_claims", "create_page"):
            problems += _place(index, operation, base, created, used, scan)
        if op == "move_claims" and kind == "strays" and operation["page"] != worksheet.group.into:
            problems.append(Problem(index, "page", f"these claims can only move to {worksheet.group.into}; leave out the ones that don't belong there", kind="reference"))
        if kind == "organize" and op in ("move_claims", "create_page") and page_kind(operation["page"]) == "policy":
            problems.append(Problem(index, "page", "policy pages are only for rules that apply everywhere; leave this subject's claims on its own pages", kind="reference"))
        if kind != "join" and (ended := _ended(operation, base, paths)):
            problems.append(Problem(index, "claims", f"{', '.join(ended)} would stop being rules there; leave them in the main page's Rules", kind="misplaced"))
        if op == "move_claims" and not ids:
            problems.append(Problem(index, "claims", "name at least one claim", kind="format"))
        if op == "merge_claims":
            problems += _merge(index, operation, base, config["tell"]["max_claim_length"], in_dispute)
        if op in ("remove_claim", "replace_claim"):
            problems += _outdated(index, operation, base, worksheet, config["tell"]["max_claim_length"], in_dispute)
        if op == "dispute_claims":
            problems += _text(index, "note", operation["note"], NOTE_LIMIT, one_line=False)
            if len(ids) != 2 or len(set(ids)) != 2 or set(ids) & in_dispute:
                problems.append(Problem(index, "claims", "name two claims that aren't in a dispute already", kind="format"))
        for name in ("text", "note", "reason"):
            if isinstance(operation.get(name), str) and scan(operation[name]):
                problems.append(Problem(index, name, "looks like it holds a secret", True, "secret"))
    if not problems:
        try:
            applied = apply(base, operations)
        except OperationError as error:
            problems.append(replace(error.problem, kind="apply"))
        else:
            if kind == "organize":
                problems += _layout(operations, base, applied)
    return [problem if problem.kind else replace(problem, kind="format") for problem in problems]


def _joins(operations: Sequence[dict], worksheet: Worksheet, base: Base, scan: Callable[[str], list[SecretFinding]]) -> list[Problem]:
    """Problems with which pages an answer puts together. Every page the worksheet lists has to be in one subject."""
    problems = []
    if unfiled := _unfiled(operations, worksheet, base):
        problems.append(Problem(None, "operations", f"these pages are in no subject yet; add each to the one it's about, or to one of its own: {', '.join(unfiled)}", kind="reference"))
    joining: dict[str, int] = {}
    named: dict[str, int] = {}
    for index, operation in enumerate(operations):
        for page in operation["pages"]:
            joining.setdefault(page, index)
        named.setdefault(intake.slug(operation["title"]), index)
    apart = {frozenset(pair) for pair in worksheet.document["apart"]}
    listed = {entry["path"] for entry in worksheet.document["pages"]}
    for index, operation in enumerate(operations):
        into, title = operation["page"], operation["title"]

        def wrong(name: str, message: str, secret: bool = False) -> None:
            problems.append(Problem(index, name, message, secret, "secret" if secret else "reference"))

        if (first := named[intake.slug(title)]) != index:
            wrong("title", f"operation {first} already has this subject; put all its pages in that one")
            continue
        if operation["pages"] and intake.slug(title) in NO_SUBJECT:
            wrong("title", f"{title} is a kind of page, not a subject; file these pages by what each is about, and a page with rules for one topic on its own")
            continue
        if not operation["pages"]:
            if into not in listed:
                wrong("page", f"the worksheet has no page {into}")
            continue
        for page in operation["pages"]:
            if page not in base.texts or page not in listed:
                wrong("pages", f"the worksheet has no page {page}")
            elif joining[page] != index:
                wrong("pages", f"operation {joining[page]} already joins {page}")
        if into in joining:
            wrong("title", f"{into}, the page named for this subject, is in operation {joining[into]}; put all the pages about the subject in one operation")
        if into not in base.texts:
            problems += _text(index, "title", title, SUMMARY_LIMIT)
            if scan(title):
                wrong("title", "looks like it holds a secret", secret=True)
        for pair in apart:
            if pair <= {*operation["pages"], into}:
                wrong("pages", f"a person kept {' and '.join(sorted(pair))} apart, so leave one of them out")
    return problems


def _unfiled(operations: Iterable[dict], worksheet: Worksheet, base: Base) -> list[str]:
    """The pages the worksheet lists that no operation names. A subpage goes with its main page."""
    named = {page for operation in operations for page in (operation["page"], *operation["pages"])}
    return [path for entry in worksheet.document["pages"] if (path := entry["path"]) not in named and not (main_page(path, base.texts) in named and _stays(path, main_page(path, base.texts), base))]


def _split_names(operations: Sequence[dict]) -> list[Problem]:
    """A problem for each name that pages of different subjects share."""
    named: dict[str, dict[str, int]] = {}
    for index, operation in enumerate(operations):
        for page in (operation["page"], *operation["pages"]):
            named.setdefault(PurePosixPath(page).stem, {})[page] = index
    return [
        Problem(max(pages.values()), "pages", f"{' and '.join(sorted(pages))} have one name but are in different subjects; if they're about the same thing, put them in one", kind="misplaced")
        for pages in named.values()
        if len(set(pages.values())) > 1
    ]


def _layout(operations: Sequence[dict], base: Base, applied: Applied) -> list[Problem]:
    """Problems with how a page's claims are spread over a main page and subpages."""
    problems = []
    paths = {path for path in {*base.texts, *applied.texts} if path not in applied.gone}
    new = {operation["page"]: index for index, operation in enumerate(operations) if operation["op"] == "create_page"}
    for index, operation in enumerate(operations):
        path = operation["page"]
        main = main_page(path, {*paths, *applied.gone})
        if main == path:
            continue
        if main in applied.gone:
            problems.append(Problem(index, "page", f"this leaves nothing on the main page, {main}; keep its rules, status, and overview there", kind="misplaced"))
        elif new.get(path) == index:
            count = len(parse_page(applied.texts[path], path).claims)
            if PurePosixPath(path).parent != PurePosixPath(main).with_suffix(""):
                problems.append(Problem(index, "page", f"a subpage goes right in its main page's folder, {main.removesuffix('.md')}/", kind="reference"))
            elif count <= SUBPAGE:
                problems.append(Problem(index, "page", f"{path} would have {count} claims, too few for a subpage; join topics into one of more than {SUBPAGE}, or keep them in a section of {main}", kind="misplaced"))
        elif operation["op"] == "move_claims" and claim_kind("reference", edits.section_path(operation["section"])) == "policy":
            problems.append(Problem(index, "section", f"rules stay on the main page, {main}", kind="misplaced"))
    return problems


def _shape(submission: Any, ops: Sequence[str]) -> list[Problem]:
    """Schema problems, checking each operation against its own definition so the messages are specific."""
    root = schema("defrag-operations")
    top = {**root, "properties": {**root["properties"], "operations": {"type": "array"}}}

    def errors(document: dict, value: Any) -> list[tuple[str, str]]:
        return [(".".join(map(str, error.absolute_path)), error.message) for error in jsonschema.Draft202012Validator(document).iter_errors(value)]

    problems = [Problem(None, where, message) for where, message in errors(top, submission)]
    if problems:
        return problems
    for index, operation in enumerate(submission["operations"]):
        op = operation.get("op") if isinstance(operation, dict) else None
        if op not in ops:
            problems.append(Problem(index, "op", f"op must be {' or '.join(ops)}"))
            continue
        sent = {key: value for key, value in operation.items() if (op, key) != ("join_pages", "page")}
        problems += [Problem(index, where, message) for where, message in errors({"$defs": root["$defs"], "$ref": f"#/$defs/{op}"}, sent)]
        if op == "join_pages" and "page" not in operation:
            problems.append(Problem(index, "pages", "name at least one page"))
    return problems


def _place(index: int, operation: dict, base: Base, created: set[str], used: set[str], scan: Callable[[str], list[SecretFinding]]) -> list[Problem]:
    """Problems with where claims move to, or with a new page."""
    path = operation["page"]
    if operation["op"] == "create_page":
        problems = _text(index, "title", operation["title"], SUMMARY_LIMIT)
        for name in (*operation["sections"], *(operation["keywords"] or [])):
            problems += _text(index, "sections", name, SUMMARY_LIMIT)
        if any(scan(text) for text in (operation["title"], *operation["sections"], *(operation["keywords"] or []))):
            problems.append(Problem(index, "title", "looks like it holds a secret", True, "secret"))
        if wrong := _page_path(path, operation["kind"]):
            problems.append(Problem(index, "page", wrong, kind="reference"))
        elif path in base.texts and not base.pages[path].archived:
            problems.append(Problem(index, "page", f"{path} already exists; move claims to it instead", kind="reference"))
        elif path not in used:
            problems.append(Problem(index, "page", f"nothing moves to {path}; move claims there, or leave the page out", kind="reference"))
        return problems
    problems = _text(index, "section", operation["section"], SUMMARY_LIMIT)
    if scan(operation["section"]):
        problems.append(Problem(index, "section", "looks like it holds a secret", True, "secret"))
    if path not in base.texts and path not in created:
        fits = [full for full in (f"pages/{kind}/{path.removeprefix('pages/')}" for kind in KINDS) if full in base.texts]
        problems.append(Problem(index, "page", f"{path} doesn't exist" + (f"; there's {' and '.join(fits)}" if fits else "; create it first with create_page"), kind="reference"))
    return problems


def _merge(index: int, operation: dict, base: Base, limit: int, in_dispute: set[str]) -> list[Problem]:
    """Problems with a merge: claims that can't be one, or a text that loses or adds something that matters."""
    ids, text = operation["claims"], operation["text"]
    problems = _text(index, "text", text, limit)
    if "[^" in text:
        problems.append(Problem(index, "text", "claim text can't contain footnote markup"))
    if len(set(ids)) < 2:
        return [*problems, Problem(index, "claims", "name at least two claims to merge")]
    if contested := sorted(set(ids) & in_dispute):
        problems.append(Problem(index, "claims", f"{contested[0]} is in a dispute, so leave it as it is", kind="consistency"))
    claims = [_claim(base, claim_id) for claim_id in ids]
    if any(claim.footnote is None for claim in claims):
        return [*problems, Problem(index, "claims", "one of these has no sources, so leave them as they are", kind="consistency")]
    if len({claim.footnote.valid_until for claim in claims if claim.footnote}) > 1:
        problems.append(Problem(index, "claims", "these end on different dates, so they aren't the same; leave them as they are", kind="consistency"))
    needed = dict.fromkeys(token for claim in claims for token in checkable_tokens(claim.text) if not _appears(token, text))
    limiting = [word for word in lost_words(text, [claim.text for claim in claims]) if word in LIMITING]
    if needed or limiting:
        left = ", ".join([*needed, *(word for word in limiting if word not in needed)])
        problems.append(Problem(index, "text", f"leaves out {left}; keep everything the claims say, or don't merge them", kind="lost"))
    if added := lost_words("\n".join(claim.text for claim in claims), [text]):
        problems.append(Problem(index, "text", f"adds {', '.join(added)}, which none of the claims say", kind="added"))
    return problems


def _outdated(index: int, operation: dict, base: Base, worksheet: Worksheet, limit: int, in_dispute: set[str]) -> list[Problem]:
    """What's wrong with removing or rewriting a claim that a check says is outdated. A newer claim outdates an older
    one, and what a person wrote outdates an agent's note, never the other way around. Two of an agent's notes that
    both have a date of their own go by it, and any others by when they were written. A general rule outdates a claim
    about one subject only when what goes is mostly what the rule said before it changed. The text left of a claim has
    only words it had, and its commands whole."""
    assert worksheet.group is not None
    problems = _text(index, "reason", operation["reason"], NOTE_LIMIT, one_line=False)
    claim_id, by = operation["claim"], operation["by"]
    shown = {claim["id"] for claim in worksheet.document["claims"]}
    if by is None and not worksheet.group.gone:
        problems.append(Problem(index, "by", "name the claim that makes this one outdated", kind="format"))
    if by is not None and (by not in shown or by not in base.claims or by == claim_id):
        problems.append(Problem(index, "by", f"the worksheet has no other claim {by}", kind="reference"))
    if {claim_id, by} & in_dispute:
        problems.append(Problem(index, "claim", f"{claim_id} or {by} is in a dispute already", kind="format"))
    if by is not None and not problems:
        mine, theirs = (next(claim for claim in worksheet.document["claims"] if claim["id"] == name) for name in (claim_id, by))
        day = "from" if mine["by"] == theirs["by"] == "agent" and "from" in mine and "from" in theirs else "written"
        why = f"the person wrote {claim_id}" if (mine["by"], theirs["by"]) == ("person", "agent") else f"{claim_id} is newer" if mine["by"] == theirs["by"] and mine[day] > theirs[day] else ""
        if why:
            problems.append(Problem(index, "claim", f"{why}, so {by} doesn't make it outdated. If only one of them can hold, change {by} instead, with {claim_id} in by. If both can, leave both", kind="consistency"))
        elif page_kind(theirs["page"]) == "policy" and page_kind(mine["page"]) != "policy":
            gone = lost_words(operation.get("text") or "", [mine["text"]])
            if 2 * len(lost_words(" ".join(theirs.get("was", ())), gone)) > len(gone):
                problems.append(Problem(index, "claim", f"{by} is a general rule, so it doesn't make what {claim_id} says about its own subject outdated. Leave both", kind="consistency"))
    if operation["op"] == "remove_claim" and worksheet.group.still and not problems:
        words = lost_words("", [_claim(base, claim_id).text])
        if 2 * len(lost_words(" ".join(worksheet.group.still), words)) <= len(words):
            problems.append(Problem(index, "claim", f"the person's file still says some of {claim_id}: {' / '.join(worksheet.group.still)}. Use replace_claim to take out only the rest, or leave it if that says the same", kind="consistency"))
    if operation["op"] == "replace_claim" and not problems:
        problems += _text(index, "text", operation["text"], limit)
        whole = BACKTICKS.findall(_claim(base, claim_id).text)
        if cut := [span for span in BACKTICKS.findall(operation["text"]) if span not in whole]:
            problems.append(Problem(index, "text", f"cuts a command short: {cut[0]}. Keep each command whole, or leave it out", kind="added"))
        words = [_claim(base, claim_id).text]
        if added := lost_words(" ".join(words), [operation["text"]]):
            problems.append(Problem(index, "text", f"has words that {claim_id} doesn't: {', '.join(added)}. Take out only what's outdated, and keep the rest as it is", kind="added"))
        elif " ".join(operation["text"].split()) == " ".join(words[0].split()):
            problems.append(Problem(index, "text", f"is what {claim_id} says already", kind="duplicate"))
    return problems


def _claim(base: Base, claim_id: str) -> Claim:
    return next(claim for claim in base.pages[base.claims[claim_id]].claims if claim.id == claim_id)


def _root(word: str) -> str:
    """A word without its common endings, so "backups" and "backup" count as the same."""
    word = "not" if word.endswith(("n't", "n’t")) else word.partition("'")[0].partition("’")[0]
    for ending in ("ing", "ies", "ed", "es", "s", "e", "y"):
        if word.endswith(ending) and len(word) - len(ending) >= 3:
            return word.removesuffix(ending)
    return word


def lost_words(text: str, claims: Iterable[str]) -> list[str]:
    """The words of these claims that text doesn't have in any form, without filler, in order."""
    have = {_root(word) for word in WORD.findall(text.lower())}
    found = []
    for claim in claims:
        for word in WORD.findall(claim.lower()):
            word = "not" if word.endswith(("n't", "n’t")) else word
            if word not in FILLER and _root(word) not in have:
                found.append(word)
    return list(dict.fromkeys(found))


def _says_more(operations: Sequence[dict], base: Base, worksheet: Worksheet) -> list[Problem]:
    """The claims a check removes that have something checkable, such as a path or a number, that what outdates them
    doesn't."""
    found = []
    for index, operation in enumerate(operations):
        if operation["op"] == "remove_claim":
            claim_id, by = operation["claim"], operation["by"]
            text, said = _claim(base, claim_id).text, _claim(base, by).text if by else " ".join(worksheet.group.gone)
            if not all(_appears(token, said) for token in checkable_tokens(text)):
                message = f"{claim_id} also says: {', '.join(lost_words(said, [text]))}. If that has a fact of its own that still holds, use replace_claim and keep only that fact, in the claim's own words. If it's just the rest of the outdated sentence, keep this"
                found.append(Problem(index, "claim", message, kind="lost"))
    return found


def second_look(operations: Sequence[dict], base: Base, worksheet: Worksheet, size: int) -> list[Problem]:
    """What a first try is sent back for once, though it can stay as it is: pages of one name in different subjects,
    merges that leave out words, a page that stays over the size with topics big enough for a subpage, and an outdated
    claim that also says something else."""
    if worksheet.group.kind == "check":
        return _says_more(operations, base, worksheet)
    if worksheet.group.kind == "gather":
        return _split_names(operations)
    if worksheet.group.kind == "organize":
        return _still_big(operations, base, worksheet, size)
    found = []
    for index, operation in enumerate(operations):
        if operation["op"] == "merge_claims" and (words := lost_words(operation["text"], [_claim(base, claim_id).text for claim_id in operation["claims"]])):
            found.append(Problem(index, "text", f"leaves out: {', '.join(words)}. Put these words back in, unless the text says the same with others", kind="lost"))
    return found


def _still_big(operations: Sequence[dict], base: Base, worksheet: Worksheet, size: int) -> list[Problem]:
    """A problem when the page a worksheet is about stays over the size, with its topics of more than SUBPAGE claims."""
    page = worksheet.group.page
    claims = _left(operations, base, page)
    if len(claims) <= size:
        return []
    listed = {claim["id"] for claim in worksheet.document["claims"]}
    topics = Counter(claim.section[:2] if claim.section[0] in SECTIONS.values() else claim.section[:1] for claim in claims if claim.id in listed and claim.section)
    big = [f"{' > '.join(topic)} ({count})" for topic, count in topics.most_common() if count > SUBPAGE and topic[0] != SECTIONS["policy"]]
    if operations and not big:
        return []
    named = f" Its biggest topics: {', '.join(big)}." if big else ""
    return [Problem(None, "operations", f"{page} would still have {len(claims)} claims, over {size}.{named} Send the whole answer again, with subpages for the topics someone would look up on their own, unless the page is one topic all through", kind="big")]


def _left(operations: Sequence[dict], base: Base, page: str) -> Sequence[Claim]:
    """The claims these operations leave on a page."""
    applied = apply(base, operations)
    return [] if page in applied.gone else parse_page(applied.texts.get(page, base.texts[page]), page).active().claims


def spread(submission: dict, base: Base, worksheet: Worksheet, size: int) -> dict:
    """An answer about a page it leaves over the size, with the page's biggest topics moved to subpages until it isn't.
    Rules, steps, status, and topics that name no subject stay where they are, and so does a page's only topic."""
    operations, page = list(submission["operations"]), worksheet.group.page
    claims = _left(operations, base, page)
    paths = _paths(operations, base)
    folder, left = main_page(page, paths).removesuffix(".md"), len(claims)
    topics: dict[str, list[Claim]] = {}
    for claim in claims:
        if claim.footnote and claim.section and intake.slug(claim.section[0]) not in NO_SUBJECT:
            topics.setdefault(claim.section[0], []).append(claim)
    moved = []
    for title, inside in sorted(topics.items(), key=lambda topic: -len(topic[1])):
        path = f"{folder}/{intake.slug(title)}.md"
        if left <= size or len(inside) <= SUBPAGE:
            break
        if len(inside) == left or path == page:
            continue
        if path not in paths:
            paths.add(path)
            operations.append(_created(path, title))
        operations += _moves(((claim.id, claim.section[1:]) for claim in inside), path)
        moved.append(title)
        left -= len(inside)
    try:
        apply(base, operations)
    except OperationError:
        moved = []
    if not moved:
        return submission
    summary = submission["summary"] if submission["operations"] else _shorten(f"Move to subpages: {', '.join(moved)}", SUMMARY_LIMIT)
    return {**submission, "operations": operations, "summary": summary}


def losses(operations: Iterable[dict], base: Base) -> list[str]:
    """A reason for each merge whose text leaves out words of the claims it's made of."""
    found = []
    for operation in operations:
        if operation["op"] == "merge_claims":
            words = lost_words(operation["text"], [_claim(base, claim_id).text for claim_id in operation["claims"]])
            if words:
                first, *others = operation["claims"]
                found.append(f"merges {', '.join(others)} into {first} without the words: {', '.join(words)}")
    return found


def keep_passing(
    worksheet: Worksheet, submission: Any, problems: list[Problem], base: Base, config: dict, scan: Callable[[str], list[SecretFinding]]
) -> tuple[dict, list[tuple[dict, list[Problem]]], int]:
    """The answer without the operations that have problems, and those with their problems. With nothing left, the
    claims stay as they are."""
    listed = submission.get("operations") if isinstance(submission, dict) else None
    kept = list(listed) if isinstance(listed, list) else []
    summary = submission.get("summary") if isinstance(submission, dict) else None
    dropped: list[tuple[dict, list[Problem]]] = []
    if isinstance(listed, list) and worksheet.group is not None and worksheet.group.kind == "gather":
        problems = [problem for problem in problems if problem.field != "operations"]
    while problems:
        failing: dict[int, list[Problem]] = {}
        for problem in problems:
            if problem.index is None:
                summary = SUMMARY_LEFT_OUT
            else:
                failing.setdefault(problem.index, []).append(problem)
        if not failing and any(problem.field != "summary" for problem in problems):
            failing = {index: [problem for problem in problems if problem.index is None] for index in range(len(kept))}
        dropped += [(kept[index], failing[index]) for index in sorted(failing)]
        kept = [operation for index, operation in enumerate(kept) if index not in failing]
        submission = {"schema": "knowr.operations/0", "worksheet": worksheet.id, "summary": summary or SUMMARY_LEFT_OUT, "operations": kept}
        problems = [problem for problem in check(worksheet, submission, base, config, scan) if problem.field != "operations" or worksheet.group.kind != "gather"]
    if not kept:
        submission["summary"] = "No changes."
    return submission, dropped, 0


# Applying it


def join_answer(worksheet: Worksheet, base: Base) -> dict:
    """The answer for a join, which needs no model."""
    group = worksheet.group
    title = base.pages[group.into].title if group.into in base.pages else group.title
    summary = _shorten(f"Gather {plural(len(group.pages), 'page')} into {title}", SUMMARY_LIMIT)
    return {"schema": "knowr.operations/0", "worksheet": worksheet.id, "summary": summary, "operations": joined(group, base)}


def joined(group: Group, base: Base) -> list[dict]:
    """The operations that join pages to their main page: every claim moves as it is, its page's kind and title become
    its section, and a joined page's subpages become the main page's."""
    into, folder = group.into, group.into.removesuffix(".md")
    operations: list[dict] = []
    created: set[str] = set()

    def create(path: str, title: str, keywords: Sequence[str]) -> None:
        if path not in base.texts and path not in created:
            created.add(path)
            operations.append(_created(path, title, keywords))

    pages = [page for page in group.pages if page in base.pages and page != into]
    words = [base.pages[page].keywords for page in pages]
    create(into, group.title, list(dict.fromkeys(word for turn in zip_longest(*words) for word in turn if word)))
    title = base.pages[into].title if into in base.pages else group.title
    for page in pages:
        for path in [page, *sorted(path for path in base.pages if path not in pages and path != into and path != page and main_page(path, base.texts) == page)]:
            parsed, whole = base.pages[path], path != page and (page_kind(path) != "policy" or page_kind(into) == "policy")
            claims = [claim for claim in parsed.claims if claim.footnote]
            target = f"{folder}/{PurePosixPath(path).name}" if whole else into
            if claims and whole:
                create(target, parsed.title, parsed.keywords)
            if target != path:
                operations += _moves(((claim.id, claim.section if whole else _section_for(claim.section, parsed.title, page_kind(path), title, page_kind(into))) for claim in claims), target)
    return operations


def _created(path: str, title: str, keywords: Sequence[str] = ()) -> dict:
    words = [word for word in keywords if len(word) <= SUMMARY_LIMIT][:MAX_KEYWORDS]
    return {"op": "create_page", "page": path, "kind": page_kind(path), "title": _shorten(title, SUMMARY_LIMIT), "sections": [], "keywords": words or None}


def _moves(claims: Iterable[tuple[str, Sequence[str]]], page: str) -> list[dict]:
    """The operations that move claims to a page, each to its own section, without the lowest headings of one that's too long."""
    sections: dict[str, list[str]] = {}
    for claim_id, section in claims:
        names = [name.replace(">", "-") for name in section] or ["Notes"]
        while len(names) > 1 and len(" > ".join(names)) > SUMMARY_LIMIT:
            names.pop()
        sections.setdefault(_shorten(" > ".join(names), SUMMARY_LIMIT), []).append(claim_id)
    return [{"op": "move_claims", "claims": ids, "page": page, "section": section} for section, ids in sections.items()]


def _section_for(section: tuple[str, ...], title: str, kind: str, main: str, main_kind: str) -> tuple[str, ...]:
    """The section of a main page for a claim from a page that joins it."""
    top = section[0].strip().lower() if section else ""
    if kind == main_kind == "policy":
        found = (title, *section)
    elif kind in SECTIONS:
        found = (SECTIONS[kind], title, *section)
    elif top in SECTION_KINDS:
        found = (SECTIONS[SECTION_KINDS[top]], title, *section[1:])
    else:
        found = (title, *section)
    kept: list[str] = []
    for name in found:
        if name.strip().lower() not in {main.strip().lower(), *(other.strip().lower() for other in kept)}:
            kept.append(name)
    return tuple(kept[:3])


def apply(base: Base, operations: Sequence[dict], new_id: Callable[[], str] | None = None) -> Applied:
    """Applies checked operations in order to the base's pages. A page left with nothing on it goes, as None. new_id makes
    the ID of a claim that's rewritten."""
    new_id = new_id or (lambda: edits.new_claim_id(set(base.claims)))
    texts: dict[str, str] = dict(base.texts)
    where = dict(base.claims)
    left: dict[str, set[tuple[str, ...]]] = {}
    applied = Applied()

    def take(claim_id: str, index: int) -> tuple[Claim, str]:
        """A claim and its footnote's line, off its page."""
        page = where.pop(claim_id, None)
        if page is None:
            raise OperationError(Problem(index, "claims", f"{claim_id} is already part of another claim"))
        parsed = parse_page(texts[page], page)
        claim = next(claim for claim in parsed.claims if claim.id == claim_id)
        number = parsed.footnote_lines.get(claim_id)
        texts[page] = edits.remove_claim(texts[page], page, claim_id)
        left.setdefault(page, set()).add(claim.section)
        return claim, parsed.lines[number - 1] if number else ""

    for index, operation in enumerate(operations):
        op = operation["op"]
        try:
            if op == "create_page":
                if operation["page"] not in texts:
                    texts[operation["page"]] = edits.create_page(operation["title"], operation["sections"], operation["keywords"])
            elif op == "move_claims":
                page = operation["page"]
                if page not in texts:
                    raise OperationError(Problem(index, "page", f"{page} doesn't exist; create it before moving claims there"))
                for claim_id in dict.fromkeys(operation["claims"]):
                    claim, footnote = take(claim_id, index)
                    if claim.footnote is None:
                        raise OperationError(Problem(index, "claims", f"{claim_id} has no sources, so leave it where it is"))
                    texts[page] = edits.add_claim(texts[page], page, operation["section"], claim_id, claim.text, claim.footnote.sources)
                    texts[page] = edits.put_back(texts[page], page, claim_id, f"- {claim.text}[^{claim_id}]", footnote)
                    where[claim_id] = page
            elif op == "merge_claims":
                first, *others = operation["claims"]
                taken = [take(claim_id, index)[0] for claim_id in others]
                texts[where[first]] = edits.merge_claims(texts[where[first]], where[first], first, operation["text"], taken, close.MERGED)
                applied.replaced |= dict.fromkeys(others, first)
            elif op == "remove_claim":
                take(operation["claim"], index)
                applied.removed[operation["claim"]] = operation["reason"]
            elif op == "replace_claim":
                old, new = operation["claim"], new_id()
                page = where.pop(old)
                claim = next(claim for claim in parse_page(texts[page], page).claims if claim.id == old)
                if claim.footnote is None:
                    raise OperationError(Problem(index, "claim", f"{old} has no sources, so leave it as it is"))
                texts[page] = edits.replace_claim(
                    texts[page], page, old, new, operation["text"], claim.footnote.sources, operation["reason"], claim.footnote.valid_from, claim.footnote.valid_until, claim.footnote.keeps
                )  # fmt: skip
                where[new] = page
                applied.added.append(new)
                applied.replaced[old] = new
            else:
                first, other = operation["claims"]
                texts[where[first]] = edits.set_disputes(texts[where[first]], where[first], first, [other])
        except KeyError:
            raise OperationError(Problem(index, "claims", "one of these claims is already part of another")) from None
        except EditError as error:
            raise OperationError(Problem(index, "op", str(error))) from None
    for page, sections in left.items():
        texts[page] = edits.drop_empty_sections(texts[page], page, {section[:size] for section in sections for size in range(1, len(section) + 1)})
        parsed = parse_page(texts[page], page)
        if not parsed.claims and not parsed.text_lines:
            applied.gone.append(page)
    applied.texts = {path: text for path, text in sorted(texts.items()) if text != base.texts.get(path) and path not in applied.gone}
    return applied
