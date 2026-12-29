"""Operations an agent proposes for a worksheet: checking them, and turning them into page edits.

Checks run in the spec's order: schema, limits, references, grounding, secrets, consistency, and
duplicates. A submission that fails the schema gets only those problems, since the rest can't be read.
"""

import copy
import difflib
import re
import string
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, timedelta
from typing import Any

import jsonschema

from knowr import edits
from knowr.edits import EditError
from knowr.files import schema
from knowr.git import Repo
from knowr.index import FILE_MODES
from knowr.instance import is_page_path
from knowr.pages import CLAIM_ID, KINDS, PAGES, Claim, Page, Source, page_path, parse_page
from knowr.secrets import SecretFinding
from knowr.worksheets import Worksheet

SUMMARY_LIMIT = 120
NOTE_LIMIT = 300
KEYWORD_LIMIT = 40
MAX_KEYWORDS = 8
KEPT_RUN = 5
"""Words in a row that a new claim shares with the one it replaces, and its cited lines don't have, for them to count as kept."""
OPS = ("create_page", "add_claim", "add_source", "replace_claim", "remove_claim", "flag_conflict")
CHANGES = ("replace_claim", "remove_claim")
TEXTS = ("add_claim", "replace_claim", "flag_conflict")
"""Operations that can carry a claim's text."""
PUNCTUATION = string.punctuation + "“”‘’«»…"
INSIDE = re.compile(r"[^.\-_/:@][.\-_/:@]+[^.\-_/:@]")
PARTS = re.compile(r"([.\-_/:@]+)")
BACKTICKS = re.compile(r"`([^`]+)`")
NAMED = re.compile(r"(?<=[\w,;] )[A-Z]\w+")
"""A word with a capital letter that doesn't start a sentence, such as a person's name."""
NUMBERS = {
    word: str(number)
    for number, word in enumerate(
        "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen twenty".split()
    )
} | {"thirty": "30", "forty": "40", "fifty": "50", "sixty": "60", "seventy": "70", "eighty": "80", "ninety": "90", "hundred": "100"}
ABBREVIATIONS = {"e.g", "i.e", "a.k.a", "n.b", "p.s"}
YIELDING = ("not_durable", "out_of_scope")
DROPPABLE = (*YIELDING, "other")
"""Reasons whose skip entries only record what wasn't used: secret redacts its lines, and instruction flags them."""
FENCE = re.compile(r"\s*(```|~~~)")
HEADING = re.compile(r"\s*#{1,6}\s")
LABEL_WORDS = 3
MISSED = "neither cited nor skipped"
FAILURES = {
    "length": "too long",
    "missed": "missed",
    "ungrounded": "not in the cited lines",
    "reference": "wrong reference",
    "format": "badly formed",
    "secret": "secret",
    "consistency": "contradictory",
    "lost": "lost words",
    "unlike": "source says something else",
    "added": "added words",
    "misplaced": "misplaced",
    "big": "still too big",
    "duplicate": "duplicate",
    "apply": "couldn't apply",
}
"""The kinds of problems, and how a count of each reads."""


@dataclass(frozen=True)
class Problem:
    """Something wrong with a submission: which operation, which field, and what to change. secret marks a problem
    with a secret value or a line skipped as secret, so the operation's text is never shown elsewhere. kind is one of
    FAILURES."""

    index: int | None
    field: str
    message: str
    secret: bool = False
    kind: str = field(default="", compare=False)

    def as_dict(self) -> dict:
        return {"index": self.index, "field": self.field, "message": self.message}


@dataclass
class Base:
    """The space's pages at one commit, as the worksheet's agent saw them: without their archived claims."""

    texts: dict[str, str]
    pages: dict[str, Page]
    claims: dict[str, str]
    starts: Collection[str] = ()
    """The pages that aren't there yet, which are made with the first claim that goes on them."""

    @classmethod
    def load(cls, repo: Repo, commit: str, starts: Mapping[str, str] | None = None) -> "Base":
        """The pages at a commit, and new ones to start, by their path, each with its title."""
        tree = repo.tree(commit)
        wanted = {path: blob for path, (mode, blob) in tree.items() if mode in FILE_MODES and is_page_path(path)}
        data = repo.read_blobs(wanted.values())
        new = {path: edits.create_page(title, []) for path, title in (starts or {}).items() if path not in wanted}
        texts = {path: data[blob].decode("utf-8", "replace") for path, blob in sorted(wanted.items())} | new
        pages = {path: parse_page(text, path).active() for path, text in texts.items()}
        claims: dict[str, str] = {}
        for path, page in pages.items():
            for claim in page.claims:
                claims.setdefault(claim.id, path)
        return cls(texts, pages, claims, new.keys())


@dataclass
class Applied:
    """The pages a submission changes, with the claims it added, replaced, and removed."""

    texts: dict[str, str] = field(default_factory=dict)
    added: list[str] = field(default_factory=list)
    replaced: dict[str, str] = field(default_factory=dict)
    removed: dict[str, str] = field(default_factory=dict)
    gone: list[str] = field(default_factory=list)
    """The pages that go, with nothing left on them."""


class OperationError(Exception):
    def __init__(self, problem: Problem):
        super().__init__(problem.message)
        self.problem = problem


def apply_operations(base: Base, operations: Sequence[dict], refs: dict[str, tuple[str, int]], new_id: Callable[[], str]) -> Applied:
    """Applies operations in order to the base's pages; raises OperationError for the first that can't be applied."""
    texts = dict(base.texts)
    where = dict(base.claims)
    applied = Applied()
    changed: set[str] = set()
    for index, operation in enumerate(operations):
        op = operation["op"]
        try:
            if op == "create_page":
                if operation["page"] not in texts or (operation["page"] in base.starts and operation["page"] not in changed):
                    texts[operation["page"]] = edits.create_page(operation["title"], operation["sections"], operation["keywords"])
                changed.add(operation["page"])
            elif op == "add_claim":
                page = operation["page"]
                if page not in texts:
                    raise OperationError(Problem(index, "page", f"{page} doesn't exist; create it first with create_page"))
                claim_id = new_id()
                texts[page] = edits.add_claim(
                    texts[page], page, operation["section"], claim_id, operation["text"], _sources(operation["sources"], refs),
                    operation["valid_from"], operation["valid_until"], operation.get("disputes", ()), operation.get("keeps", ()),
                )  # fmt: skip
                where[claim_id] = page
                applied.added.append(claim_id)
                changed.add(page)
            elif op == "dispute_claim":
                claim_id = operation["claim"]
                page = where.get(claim_id)
                if page is None:
                    raise OperationError(Problem(index, "claim", f"there's no current claim {claim_id}"))
                texts[page] = edits.set_disputes(texts[page], page, claim_id, operation["disputes"])
                changed.add(page)
            elif op in ("add_source", "replace_claim", "remove_claim"):
                claim_id = operation["claim"]
                page = where.get(claim_id)
                if page is None:
                    raise OperationError(Problem(index, "claim", f"there's no current claim {claim_id}"))
                sources = _sources(operation["sources"], refs)
                if op == "add_source":
                    texts[page] = edits.add_source(texts[page], page, claim_id, sources)
                elif op == "replace_claim":
                    replacement = new_id()
                    texts[page] = edits.replace_claim(
                        texts[page], page, claim_id, replacement, operation["text"], sources, operation["reason"], operation["valid_from"],
                        operation.get("valid_until"), operation.get("keeps", ()),
                    )
                    del where[claim_id]
                    where[replacement] = page
                    applied.added.append(replacement)
                    applied.replaced[claim_id] = replacement
                else:
                    texts[page] = edits.remove_claim(texts[page], page, claim_id)
                    del where[claim_id]
                    applied.removed[claim_id] = operation["reason"]
                changed.add(page)
        except EditError as error:
            raise OperationError(Problem(index, "op", str(error))) from None
    applied.texts = {path: texts[path] for path in sorted(changed) if texts[path] != base.texts.get(path)}
    return applied


def validate(worksheet: Worksheet, submission: Any, base: Base, config: dict, scan: Callable[[str], list[SecretFinding]]) -> list[Problem]:
    """Every problem with a submission, in the order the checks run; an empty list means it passes."""
    problems = _kind("format", _schema(submission))
    if problems:
        operations = submission.get("operations") if isinstance(submission, dict) else None
        if isinstance(operations, list):
            problems += _kind("format", _count(operations, operation_limit(worksheet, config)))
        return problems
    if submission["worksheet"] != worksheet.id:
        return [Problem(None, "worksheet", f"this answers worksheet {submission['worksheet']}, not {worksheet.id}", kind="reference")]
    operations = submission["operations"]
    problems += _kind("format", _limits(submission, operation_limit(worksheet, config), config["tell"]["max_claim_length"]))
    problems += _kind("reference", _references(submission, worksheet.sources, base))
    secret = _kind("secret", _secrets(submission, scan) + _secret_lines(submission, worksheet))
    flagged = {(problem.index, problem.field) for problem in secret}
    problems += [problem for problem in _kind("ungrounded", _grounding(operations, worksheet, base)) if (problem.index, problem.field) not in flagged]
    problems += secret
    problems += _kind("consistency", _cited_and_skipped(submission, worksheet) + _consistency(operations, base))
    problems += _kind("duplicate", _duplicates(operations, base))
    if not problems:
        taken = set(base.claims)
        try:
            apply_operations(base, operations, worksheet.sources, lambda: edits.new_claim_id(taken))
        except OperationError as error:
            problems += _kind("apply", [error.problem])
    return problems


def _kind(kind: str, problems: list[Problem]) -> list[Problem]:
    """The problems, with the kind for those that have none."""
    return [problem if problem.kind else replace(problem, kind=kind) for problem in problems]


def failures(counts: Mapping[str, int]) -> str:
    """How many problems of each kind, most first, such as \"3 too long, 1 missed\"."""
    return ", ".join(f"{count} {FAILURES.get(kind, kind)}" for kind, count in sorted(counts.items(), key=lambda item: -item[1]))


SUMMARY_LEFT_OUT = "The agent's summary failed its checks and was left out."


def keep_passing(
    worksheet: Worksheet, submission: dict, problems: list[Problem], base: Base, config: dict, scan: Callable[[str], list[SecretFinding]]
) -> tuple[dict, list[tuple[dict, list[Problem]]], int] | None:
    """The submission without the operations that have problems, with the skip notes that have problems cleared, the
    DROPPABLE skip entries that have other problems dropped, and a summary that has problems replaced; then what was
    dropped with its problems, and how many skip entries were cleared or dropped. None when another problem isn't an
    operation's or nothing would be left. Dropping one operation can break another that needs it, such as a claim on
    a page a dropped operation creates, so the rest is checked again until it passes. A new page that nothing left
    adds to is dropped with the claims it was for. A submission that isn't shaped like one
    keeps nothing."""
    if not isinstance(submission, dict) or not isinstance(submission.get("operations"), list) or not isinstance(submission.get("skipped"), list):
        return None
    kept = list(submission["operations"])
    skipped = list(submission["skipped"])
    dropped: list[tuple[dict, list[Problem]]] = []
    cleared = 0
    while problems:
        skips = [match for problem in problems if problem.index is None and (match := re.fullmatch(r"skipped\[(\d+)\](\.note|\.source)?", problem.field))]
        if skips:
            notes = {int(match.group(1)) for match in skips if match.group(2) == ".note"}
            broken = {int(match.group(1)) for match in skips if match.group(2) != ".note"}
            if any(not isinstance(skipped[number], dict) or skipped[number].get("reason") not in DROPPABLE for number in broken):
                return None
            skipped = [{**entry, "note": None} if number in notes else entry for number, entry in enumerate(skipped) if number not in broken]
            cleared += len(notes | broken)
            problems = [problem for problem in problems if problem.index is not None or not re.fullmatch(r"skipped\[\d+\](\.note|\.source)?", problem.field)]
        if any(problem.index is None and problem.field == "summary" for problem in problems):
            submission = {**submission, "summary": SUMMARY_LEFT_OUT}
            problems = [problem for problem in problems if not (problem.index is None and problem.field == "summary")]
        if any(problem.index is None or not 0 <= problem.index < len(kept) for problem in problems):
            return None
        failing: dict[int, list[Problem]] = {}
        for problem in problems:
            failing.setdefault(problem.index, []).append(problem)  # type: ignore[arg-type]
        dropped += [(kept[index], failing[index]) for index in sorted(failing)]
        kept = [operation for index, operation in enumerate(kept) if index not in failing]
        used = {operation["page"] for operation in kept if operation["op"] != "create_page" and operation.get("page")}
        dropped += [(operation, []) for operation in kept if operation["op"] == "create_page" and operation["page"] not in used]
        kept = [operation for operation in kept if operation["op"] != "create_page" or operation["page"] in used]
        if not kept:
            return None
        problems = validate(worksheet, {**submission, "operations": kept, "skipped": skipped}, base, config, scan)
    return {**submission, "operations": kept, "skipped": skipped}, dropped, cleared


def source_lines(worksheet: Worksheet, ref: str) -> list[str]:
    """A source's lines, without the numbers the worksheet shows."""
    entry = next(entry for entry in worksheet.document["sources"] if entry["ref"] == ref)
    return [line.split(": ", 1)[1] if ": " in line else "" for line in entry["text"].split("\n")[:-1]]


def _sources(sources: Sequence[dict], refs: dict[str, tuple[str, int]]) -> list[Source]:
    return [Source(refs[source["source"]][0], source["from"], source["to"]) for source in sources]


def _schema(submission: Any) -> list[Problem]:
    """Schema problems, checking each operation against its own definition so the messages are specific."""
    root = schema("operations")
    top = copy.deepcopy(root)
    top["properties"]["operations"] = {"type": "array"}
    problems = [Problem(None, _path(error.absolute_path), error.message) for error in _errors(top, submission)]
    if problems:
        return problems
    for index, operation in enumerate(submission["operations"]):
        op = operation.get("op") if isinstance(operation, dict) else None
        if op not in OPS:
            problems.append(Problem(index, "op", f"op must be one of {', '.join(OPS)}"))
            continue
        single = {"$defs": root["$defs"], "$ref": f"#/$defs/{op}"}
        problems += [Problem(index, _path(error.absolute_path), error.message) for error in _errors(single, operation)]
    return problems


def _errors(schema_doc: dict, value: Any) -> list[jsonschema.ValidationError]:
    validator = jsonschema.Draft202012Validator(schema_doc)
    return sorted(validator.iter_errors(value), key=lambda error: [str(part) for part in error.absolute_path])


def _path(parts) -> str:
    text = ""
    for part in parts:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def tidy(submission: Any, base: Base, worksheet: Worksheet) -> Any:
    """Puts each new page in its kind's folder, clears the notes on lines skipped as secret, and fixes five harmless
    slips before the checks run. A page path that leaves out pages/ or the kind's folder gets them when only one page
    fits; a new page's keywords past the limit are left out; a name or number in a claim that another line of a cited
    source has gets that line cited (see _cite_missing); lines an operation cites are taken out of entries that skip
    them as not_durable or out_of_scope, since the citation shows the line is used; and a summary over the limit is
    cut at the last word that fits. Anything that isn't shaped like a submission is left to the schema."""
    if not isinstance(submission, dict) or not isinstance(submission.get("operations"), list):
        return submission
    operations = []
    unusable = _unusable(submission.get("skipped"), worksheet)
    for operation in _filed(submission["operations"], base):
        keywords = operation.get("keywords") if isinstance(operation, dict) else None
        if isinstance(keywords, list) and len(keywords) > MAX_KEYWORDS:
            operation = {**operation, "keywords": keywords[:MAX_KEYWORDS]}
        operations.append(_cite_missing(operation, unusable, worksheet, base))
    tidied = {**submission, "operations": operations}
    if isinstance(submission.get("skipped"), list):
        skipped = [{**entry, "note": None} if isinstance(entry, dict) and entry.get("reason") == "secret" else entry for entry in submission["skipped"]]
        tidied["skipped"] = _uncited(skipped, _cited(operations, worksheet), worksheet)
    if isinstance(submission.get("summary"), str):
        tidied["summary"] = _shorten(submission["summary"], SUMMARY_LIMIT)
    return tidied


def _unusable(skipped: Any, worksheet: Worksheet) -> dict[str, set[int]]:
    """The lines of each source that are skipped for a reason that doesn't yield to a citation."""
    return _skipped([entry for entry in skipped if isinstance(entry, dict) and entry.get("reason") not in YIELDING] if isinstance(skipped, list) else [], worksheet)


def _skipped(skipped: Any, worksheet: Worksheet) -> dict[str, set[int]]:
    """The lines of each source that are skipped."""
    lines: dict[str, set[int]] = {}
    for entry in skipped if isinstance(skipped, list) else []:
        ref = entry.get("source") if isinstance(entry, dict) else None
        if not isinstance(ref, str) or ref not in worksheet.sources:
            continue
        count = worksheet.sources[ref][1]
        if _span(entry.get("from"), entry.get("to")):
            lines.setdefault(ref, set()).update(range(max(entry["from"], 1), min(entry["to"], count) + 1))
        else:
            lines.setdefault(ref, set()).update(range(1, count + 1))
    return lines


def _cite_missing(operation: Any, unusable: dict[str, set[int]], worksheet: Worksheet, base: Base) -> Any:
    """The operation, also citing the nearest usable line of its sources that has each checkable token its cited lines
    don't. A token that no such line has is left for the checks."""
    if not isinstance(operation, dict) or operation.get("op") not in TEXTS or not isinstance(operation.get("text"), str):
        return operation
    sources = operation.get("sources")
    if not isinstance(sources, list) or not sources:
        return operation
    if operation["op"] == "replace_claim" and not isinstance(operation.get("claim"), str):
        return operation
    for source in sources:
        ref = source.get("source") if isinstance(source, dict) else None
        if not isinstance(ref, str) or ref not in worksheet.sources or not _span(source.get("from"), source.get("to")) or source["from"] < 1:
            return operation
    added: set[tuple[str, int]] = set()
    for token in dict.fromkeys(_unsupported(operation, worksheet, base)):
        found = [
            (max(source["from"] - number, number - source["to"]), number, source["source"])
            for source in sources
            for number, line in enumerate(source_lines(worksheet, source["source"]), 1)
            if number not in unusable.get(source["source"], ()) and _appears(token, line)
        ]
        if found and not added & {(ref, number) for _, number, ref in found}:
            _, number, ref = min(found)
            added.add((ref, number))
    extra = [{"source": ref, "from": number, "to": number} for ref, number in sorted(added)]
    return {**operation, "sources": [*sources, *extra]} if extra else operation


def _filed(operations: list, base: Base) -> list:
    """The operations with each page path in full: a new page's from its kind, and the rest from the new and existing
    pages they can mean. A path that fits several pages, or none, is left for the checks."""
    named = [isinstance(operation, dict) and isinstance(operation.get("page"), str) and not operation["page"].startswith("/") for operation in operations]
    filed: dict[str, set[str]] = {}
    found = []
    for operation, usable in zip(operations, named, strict=True):
        if usable and operation["page"] and operation.get("op") == "create_page" and operation.get("kind") in KINDS:
            path = page_path(operation["page"], operation["kind"])
            filed.setdefault(operation["page"].removeprefix(f"{PAGES}/"), set()).add(path)
            operation = {**operation, "page": path}
        found.append(operation)
    for number, (operation, usable) in enumerate(zip(found, named, strict=True)):
        if not usable or not operation["page"] or operation.get("op") == "create_page" or operation["page"] in base.pages:
            continue
        name = operation["page"].removeprefix(f"{PAGES}/")
        fits = filed.get(name) or {path for path in (f"{PAGES}/{kind}/{name}" for kind in KINDS) if path in base.pages}
        found[number] = {**operation, "page": next(iter(fits)) if len(fits) == 1 else f"{PAGES}/{name}"}
    return found


def _shorten(text: str, limit: int) -> str:
    """The text cut at the last space that keeps it within the limit, without trailing punctuation; a single word
    longer than the limit is cut at the limit."""
    if len(text) <= limit:
        return text
    cut = text[: limit + 1]
    space = cut.rfind(" ")
    return (cut[:space] if space > 0 else text[:limit]).rstrip(" ,;:-")


def _cited(operations: list, worksheet: Worksheet) -> dict[str, set[int]]:
    cited: dict[str, set[int]] = {}
    for operation in operations:
        sources = operation.get("sources") if isinstance(operation, dict) else None
        for source in sources if isinstance(sources, list) else []:
            ref = source.get("source") if isinstance(source, dict) else None
            if isinstance(ref, str) and ref in worksheet.sources and _span(source.get("from"), source.get("to")):
                cited.setdefault(ref, set()).update(range(max(source["from"], 1), min(source["to"], worksheet.sources[ref][1]) + 1))
    return cited


def _uncited(skipped: list, cited: dict[str, set[int]], worksheet: Worksheet) -> list:
    """Skip entries without the lines that are cited, for the reasons that yield to a citation; a range with cited
    lines inside is split around them, and an entry left with no lines is dropped."""
    kept = []
    for entry in skipped:
        ref = entry.get("source") if isinstance(entry, dict) else None
        lines = cited.get(ref) if isinstance(ref, str) and ref in worksheet.sources else None
        if not lines or entry.get("reason") not in YIELDING:
            kept.append(entry)
            continue
        count = worksheet.sources[ref][1]
        if entry.get("from") is None and entry.get("to") is None:
            start, end = 1, count
        elif _span(entry.get("from"), entry.get("to")) and 1 <= entry["from"] and entry["to"] <= count:
            start, end = entry["from"], entry["to"]
        else:
            kept.append(entry)
            continue
        run: list[int] = []
        for number in [*range(start, end + 1), None]:
            if number is not None and number not in lines:
                run.append(number)
            elif run:
                kept.append({**entry, "from": run[0], "to": run[-1]})
                run = []
    return kept


def _span(start: Any, end: Any) -> bool:
    return type(start) is int and type(end) is int and start <= end


def operation_limit(worksheet: Worksheet, config: dict) -> int:
    """The most operations a submission may have: max_operations for each part of the worksheet."""
    return config["tell"]["max_operations"] * max(1, len(worksheet.document.get("parts", [])))


def _count(operations: list, max_operations: int) -> list[Problem]:
    if len(operations) > max_operations:
        return [Problem(None, "operations", f"{len(operations)} operations is more than the {max_operations} allowed; split the source")]
    return []


def _limits(submission: dict, max_operations: int, claim_limit: int) -> list[Problem]:
    operations = submission["operations"]
    problems = _count(operations, max_operations)
    problems += _text(None, "summary", submission["summary"], SUMMARY_LIMIT)
    for index, operation in enumerate(operations):
        op = operation["op"]
        if op in ("add_claim", "replace_claim"):
            problems += _claim_text(index, operation["text"], claim_limit)
            if "[^" in operation["text"]:
                problems.append(Problem(index, "text", "claim text can't contain footnote markup; knowr adds the footnote"))
        if op in CHANGES and operation["reason"].strip():
            problems += _text(index, "reason", operation["reason"], NOTE_LIMIT)
        if op == "flag_conflict":
            problems += _text(index, "note", operation["note"], NOTE_LIMIT, one_line=False)
            if operation["text"] is not None:
                problems += _text(index, "text", operation["text"], claim_limit)
        if op == "create_page":
            problems += _text(index, "title", operation["title"], SUMMARY_LIMIT)
            for number, section in enumerate(operation["sections"]):
                problems += _text(index, f"sections[{number}]", section, SUMMARY_LIMIT)
                if ">" in section:
                    problems.append(Problem(index, f"sections[{number}]", "a section name can't contain '>', which separates nested sections"))
            keywords = operation["keywords"] or []
            if len(keywords) > MAX_KEYWORDS:
                problems.append(Problem(index, "keywords", f"{len(keywords)} keywords is more than the {MAX_KEYWORDS} allowed"))
            for number, keyword in enumerate(keywords):
                problems += _text(index, f"keywords[{number}]", keyword, KEYWORD_LIMIT)
        if op == "add_claim":
            problems += _text(index, "section", operation["section"], SUMMARY_LIMIT)
    for number, entry in enumerate(submission["skipped"]):
        if entry["note"] is not None:
            problems += _text(None, f"skipped[{number}].note", entry["note"], NOTE_LIMIT, one_line=False)
    return problems


def _claim_text(index: int, text: str, limit: int) -> list[Problem]:
    """What's wrong with a claim's text by itself. Text that's too long is to be split."""
    if len(text) <= limit:
        return _text(index, "text", text, limit)
    message = f"text is {len(text)} characters; the most is {limit}. Keep one fact in it, and put each of the others in an add_claim of its own that cites the same lines"
    return [Problem(index, "text", message, kind="length")]


def _text(index: int | None, name: str, value: str, limit: int, one_line: bool = True) -> list[Problem]:
    if not value.strip():
        return [Problem(index, name, f"{name} can't be empty")]
    if len(value) > limit:
        over = len(value) - limit
        unit = "character" if over == 1 else "characters"
        return [Problem(index, name, f"{name} is {len(value)} characters; the most is {limit}, so rewrite it at least {over} {unit} shorter", kind="length")]
    if one_line and ("\n" in value or "\r" in value):
        return [Problem(index, name, f"{name} must be on one line")]
    return []


def _references(submission: dict, refs: dict[str, tuple[str, int]], base: Base) -> list[Problem]:
    problems = []
    created: set[str] = set()
    claimed = {operation["page"] for operation in submission["operations"] if operation["op"] == "add_claim"}
    for index, operation in enumerate(submission["operations"]):
        op = operation["op"]
        for number, source in enumerate(operation.get("sources") or []):
            problems += _range(index, f"sources[{number}]", source["source"], source["from"], source["to"], refs)
        for name in ("valid_from", "valid_until"):
            if operation.get(name) is not None and not _is_date(operation[name]):
                problems.append(Problem(index, name, f"{operation[name]!r} isn't a date such as 2026-12-12"))
        if "page" in operation:
            path = operation["page"]
            problem = _page_path(path, operation["kind"] if op == "create_page" else None)
            if problem:
                problems.append(Problem(index, "page", problem))
            elif op == "create_page":
                if (path in base.texts and path not in base.starts and not base.pages[path].archived) or path in created:
                    problems.append(Problem(index, "page", f"{path} already exists; add claims to it instead"))
                elif path not in claimed:
                    problems.append(Problem(index, "page", f"{path} is a new page with no claims; add one with add_claim, or leave the page out"))
                created.add(path)
            elif path not in base.texts and path not in created:
                name = path.removeprefix(f"{PAGES}/")
                fits = [full for full in (f"{PAGES}/{kind}/{name}" for kind in KINDS) if full in base.texts or full in created]
                message = f"{path} could be {' or '.join(fits)}; give the full path" if len(fits) > 1 else f"{path} doesn't exist; create it first with create_page"
                problems.append(Problem(index, "page", message))
            elif path in base.pages:
                try:
                    wanted = edits.section_path(operation["section"])
                except EditError as error:
                    problems.append(Problem(index, "section", str(error)))
                else:
                    page = base.pages[path]
                    for size in range(1, len(wanted) + 1):
                        if len(page.section(wanted[:size])) > 1:
                            problems.append(Problem(index, "section", f"{' > '.join(wanted[:size])!r} appears more than once in {path}"))
                            break
        claim_ids = [operation["claim"]] if "claim" in operation else operation.get("claims", [])
        for claim_id in claim_ids:
            if not re.fullmatch(CLAIM_ID, claim_id) or claim_id not in base.claims:
                problems.append(Problem(index, "claim" if "claim" in operation else "claims", f"there's no current claim {claim_id}"))
    for number, entry in enumerate(submission["skipped"]):
        if (entry["from"] is None) != (entry["to"] is None):
            problems.append(Problem(None, f"skipped[{number}]", "give both from and to, or neither for the whole source"))
        elif entry["from"] is None:
            if entry["source"] not in refs:
                problems.append(Problem(None, f"skipped[{number}].source", f"the worksheet has no source {entry['source']}"))
        else:
            problems += _range(None, f"skipped[{number}]", entry["source"], entry["from"], entry["to"], refs)
    return problems


def _range(index: int | None, name: str, ref: str, start: int, end: int, refs: dict[str, tuple[str, int]]) -> list[Problem]:
    if ref not in refs:
        return [Problem(index, f"{name}.source", f"the worksheet has no source {ref}; sources are {', '.join(refs)}")]
    lines = refs[ref][1]
    if not 1 <= start <= end <= lines:
        return [Problem(index, name, f"lines {start} to {end} aren't within {ref}, which has lines 1 to {lines}")]
    return []


def _page_path(path: str, kind: str | None) -> str | None:
    parts = path.split("/")
    if path.startswith("/") or "\\" in path or any(part in ("", ".", "..") for part in parts):
        return f"{path!r} must be a plain relative path such as {PAGES}/reference/topic.md"
    if not path.endswith(".md") or not is_page_path(path):
        return f"{path!r} must end in .md and be outside raw/ and .knowr/"
    if kind and not path.startswith(f"{PAGES}/{kind}/"):
        return f"a new {kind} page goes under {PAGES}/{kind}/"
    return None


def _is_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def _grounding(operations: Sequence[dict], worksheet: Worksheet, base: Base) -> list[Problem]:
    """Every checkable token in a claim must appear in the lines it cites, except that a word of capital letters only,
    such as TV, may appear anywhere in the sources, and a replacement may keep tokens of the claim it replaces (see
    kept). A new source for an existing claim must have the claim's checkable tokens too, apart from dates, which
    often say when the claim was recorded, unless it only repeats part of the claim (see _repeats)."""
    problems = []
    for index, operation in enumerate(operations):
        if operation["op"] == "add_source":
            claim = _claim(base, operation["claim"])
            if claim is None:
                continue
            cited = _cited_text(operation, worksheet)
            missing = [token for token in _missing(claim.text, operation, worksheet) if not WHEN.fullmatch(token)]
            if missing and not _repeats(claim.text, cited):
                listed = "; ".join(_where(token, worksheet) for token in dict.fromkeys(missing))
                hint = "Cite lines that say what the claim says, or use add_claim for what these lines say. Use replace_claim only when they show that the claim is wrong now, and keep the rest of it as worded"
                problems.append(Problem(index, "sources", f"the cited lines don't have the claim's {listed}. {hint}"))
            continue
        if operation["op"] not in TEXTS or operation.get("text") is None:
            continue
        if missing := _unsupported(operation, worksheet, base):
            listed = "; ".join(_where(token, worksheet) for token in dict.fromkeys(missing))
            hint = "Use the source's exact names, numbers, and versions, and cite the lines that have them"
            problems.append(Problem(index, "text", f"not in the cited lines: {listed}. {hint}"))
    return problems


def _unsupported(operation: dict, worksheet: Worksheet, base: Base) -> list[str]:
    """The checkable tokens of an operation's text that its cited lines don't have, and that a replacement doesn't keep
    from its claim."""
    missing = _missing(operation["text"], operation, worksheet)
    if missing and operation["op"] == "replace_claim":
        keeps = kept(_claim(base, operation["claim"]), operation["text"], worksheet, operation)
        missing = [token for token in missing if token not in keeps]
    return missing


def _repeats(claim: str, cited: str) -> bool:
    """Whether lines say part of what a claim says and nothing that differs from it: they share a word of four or more
    letters or a token with a digit, and the claim has every checkable token, name, and number word in them."""
    said, words, tokens = set(_words(claim)), _words(cited), checkable_tokens(cited)
    if not all(_appears(token, claim) for token in [*tokens, *NAMED.findall(cited)]):
        return False
    if not {word for word in words if len(word) > 3} & said and not any(char.isdigit() for token in tokens for char in token):
        return False
    return all(word in said or _appears(NUMBERS[word], claim) for word in words if word in NUMBERS and word != "one")


def _cited_text(operation: dict, worksheet: Worksheet) -> str:
    """The lines an operation cites."""
    return "\n".join(
        "\n".join(source_lines(worksheet, source["source"])[source["from"] - 1 : source["to"]])
        for source in operation["sources"]
        if source["source"] in worksheet.sources
    )


def _missing(text: str, operation: dict, worksheet: Worksheet) -> list[str]:
    """The checkable tokens of a claim's text that the lines an operation cites don't have. The worksheet's date and the
    day before count as present, and so do the agent and folder that a cited source is limited to."""
    names = {worksheet.names.get(source["source"], "") for source in operation["sources"]}
    cited = "\n".join([_cited_text(operation, worksheet), *sorted(names)])
    today = date.fromisoformat(worksheet.document["today"])
    everywhere = "\n".join("\n".join(source_lines(worksheet, ref)) for ref in worksheet.sources)
    return ungrounded(text, cited, everywhere, {today.isoformat(), (today - timedelta(days=1)).isoformat()})


WHEN = re.compile(r"\d{4}-\d{2}-\d{2}")


def _claim(base: Base, claim_id: str) -> Claim | None:
    """An existing claim, or None if the base has no such claim."""
    path = base.claims.get(claim_id)
    page = base.pages.get(path) if path else None
    return next((claim for claim in page.claims if claim.id == claim_id), None) if page else None


def kept(old: Claim | None, text: str, worksheet: Worksheet, operation: dict) -> list[str]:
    """What a replacement keeps from the claim it replaces that its cited lines don't have: checkable tokens, whole or
    with a part changed to theirs, and runs of KEPT_RUN or more words. Nothing when the old claim has no sources to cite
    for it, or when the replacement takes no new word from the cited lines, since it then updates nothing."""
    if old is None or old.footnote is None:
        return []
    cited = _cited_text(operation, worksheet)
    before, after, source = _words(old.text), _words(text), set(_words(cited))
    missing = list(dict.fromkeys(_missing(text, operation, worksheet)))
    changed = {token for token in missing if _part_changed(token, old.text, cited)}
    if not changed and not (set(after) & source) - set(before):
        return []
    found = [token for token in missing if token in changed or _appears(token, old.text)]
    for block in difflib.SequenceMatcher(None, before, after, autojunk=False).get_matching_blocks():
        run = before[block.a : block.a + block.size]
        if block.size >= KEPT_RUN and not set(run) <= source:
            found.append(" ".join(run))
    return found


def _part_changed(token: str, old: str, cited: str) -> bool:
    """Whether a token, such as an address with a port, is one in the old text but for parts of two or more characters
    that the cited lines have. One with no letters, such as a date, isn't."""
    parts = PARTS.split(token.lower())
    if not any(char.isalpha() for char in token):
        return False
    for other in checkable_tokens(old):
        theirs = PARTS.split(other.lower())
        if len(parts) == len(theirs) and parts[1::2] == theirs[1::2]:
            new = [part for part, before in zip(parts[::2], theirs[::2]) if part != before]
            if new and len(new) < len(parts[::2]) and all(len(part) > 1 and _appears(part, cited) for part in new):
                return True
    return False


def _words(text: str) -> list[str]:
    return [word for part in text.lower().replace("`", "").split() if (word := part.strip(PUNCTUATION))]


def keep_sources(operations: Sequence[dict], worksheet: Worksheet, base: Base, repo: Repo) -> list[dict]:
    """The operations, with each replacement that keeps something from its claim given that claim's sources for it, as
    keeps: for each thing kept, the source whose cited lines have the most of its words."""
    out = []
    for operation in operations:
        if operation["op"] == "replace_claim" and (claim := _claim(base, operation["claim"])) is not None:
            if pieces := kept(claim, operation["text"], worksheet, operation):
                operation = {**operation, "keeps": _covering(pieces, claim, worksheet.base, repo)}
        out.append(operation)
    return out


def _covering(pieces: Sequence[str], claim: Claim, commit: str, repo: Repo) -> tuple[Source, ...]:
    """The fewest of a claim's sources that have these pieces of its text, or its own sources when one has none."""
    assert claim.footnote is not None
    stored = {path: blob for path, (_, blob) in repo.tree(commit, sorted({source.path for source in claim.footnote.cited})).items()}
    data = repo.read_blobs(stored.values())
    lines = {
        source: "\n".join(data[stored[source.path]].decode("utf-8", "replace").split("\n")[source.start - 1 : source.end])
        for source in claim.footnote.cited
        if source.path in stored
    }
    chosen: list[Source] = []
    for piece in pieces:
        words = _words(piece)
        scores = {source: 1.0 if _appears(piece, text) else len(set(words) & set(_words(text))) / len(words) for source, text in lines.items()}
        best = max(scores.values(), default=0)
        if best == 0:
            return claim.footnote.sources
        fitting = [source for source, score in scores.items() if score == best]
        if not any(source in chosen for source in fitting):
            chosen.append(fitting[0])
    return tuple(chosen)


def ungrounded(text: str, cited: str, everywhere: str, allowed: set[str]) -> list[str]:
    """The checkable tokens of a claim that its cited lines don't have, leaving out allowed ones and words of capital
    letters only that appear anywhere in the sources."""
    missing = [token for token in checkable_tokens(text) if token.lower() not in allowed and not _appears(token, cited)]
    return [token for token in missing if not (_acronym(token) and _appears(token, everywhere))]


def _acronym(token: str) -> bool:
    return token.isalpha() and token.isupper()


def _where(token: str, worksheet: Worksheet) -> str:
    """A token and up to three source lines that have it, so an agent can fix the citation."""
    found = [
        f"{ref}#L{number}"
        for ref in worksheet.sources
        for number, line in enumerate(source_lines(worksheet, ref), 1)
        if _appears(token, line)
    ]
    if not found:
        return f"{token} (not in any source)"
    return f"{token} (on {', '.join(found[:3])}{', and more' if len(found) > 3 else ''})"


def checkable_tokens(text: str) -> list[str]:
    """The tokens of a claim that grounding checks: anything in backticks, and words with digits,
    inner punctuation such as . - _ / : @, or two or more capital letters, but not abbreviations such as e.g."""
    found = [span.strip() for span in BACKTICKS.findall(text) if span.strip()]
    for word in BACKTICKS.sub(" ", text).split():
        token = word.strip(PUNCTUATION)
        if token.lower() in ABBREVIATIONS:
            continue
        if token and (any(char.isdigit() for char in token) or INSIDE.search(token) or (len(token) >= 2 and token.isupper())):
            found.append(token)
    return found


def _appears(token: str, cited: str) -> bool:
    return re.search(rf"(?<![0-9a-z]){re.escape(token.lower())}(?![0-9a-z])", cited.lower().replace("`", "")) is not None


def _fields(submission: dict) -> list[tuple[int | None, str, str]]:
    """Every free-text field of a submission, as (operation index, field name, value)."""
    fields: list[tuple[int | None, str, str]] = [(None, "summary", submission["summary"])]
    for index, operation in enumerate(submission["operations"]):
        for name in ("text", "title", "reason", "note"):
            if isinstance(operation.get(name), str):
                fields.append((index, name, operation[name]))
        for number, keyword in enumerate(operation.get("keywords") or []):
            fields.append((index, f"keywords[{number}]", keyword))
        for number, section in enumerate(operation.get("sections") or []):
            fields.append((index, f"sections[{number}]", section))
    for number, entry in enumerate(submission["skipped"]):
        if entry["note"]:
            fields.append((None, f"skipped[{number}].note", entry["note"]))
    return fields


def _secrets(submission: dict, scan: Callable[[str], list[SecretFinding]]) -> list[Problem]:
    problems = []
    for index, name, value in _fields(submission):
        rules = sorted({finding.rule for finding in scan(value)})
        if rules:
            problems.append(Problem(index, name, f"looks like it holds a secret ({', '.join(rules)}); never store a secret value, only where it's kept", True))
    return problems


def _secret_lines(submission: dict, worksheet: Worksheet) -> list[Problem]:
    """Lines skipped as secret are redacted, so nothing may cite them or repeat a checkable token found only there."""
    hidden: dict[str, set[int]] = {}
    for entry in submission["skipped"]:
        malformed = (entry["from"] is None) != (entry["to"] is None)
        if entry["reason"] == "secret" and entry["source"] in worksheet.sources and not malformed:
            count = worksheet.sources[entry["source"]][1]
            start, end = (1, count) if entry["from"] is None else (max(entry["from"], 1), min(entry["to"], count))
            hidden.setdefault(entry["source"], set()).update(range(start, end + 1))
    if not hidden:
        return []
    problems = []
    for index, operation in enumerate(submission["operations"]):
        for number, source in enumerate(operation.get("sources") or []):
            lines = sorted(hidden.get(source["source"], set()) & set(range(source["from"], source["to"] + 1)))
            if lines:
                problems.append(Problem(index, f"sources[{number}]", f"cites {source['source']}#L{lines[0]}, which you skipped as secret; cite other lines, or drop this operation if no other line supports it", True))
    kept = "\n".join(
        line for ref in worksheet.sources for number, line in enumerate(source_lines(worksheet, ref), 1) if number not in hidden.get(ref, set())
    )
    tokens = {
        token
        for ref, numbers in hidden.items()
        for number in numbers
        for token in checkable_tokens(source_lines(worksheet, ref)[number - 1])
        if not _appears(token, kept)
    }
    for index, name, value in _fields(submission):
        if any(_appears(token, value) for token in tokens):
            problems.append(Problem(index, name, "repeats a value from a line you skipped as secret; never store a secret value, only where it's kept", True))
    return problems


def _cited_and_skipped(submission: dict, worksheet: Worksheet) -> list[Problem]:
    """A line is either used or skipped: no source may cite a line skipped as instruction or other. Secret is
    covered by _secret_lines, and tidy takes cited lines out of not_durable and out_of_scope skips."""
    skipped: dict[str, dict[int, str]] = {}
    for entry in submission["skipped"]:
        malformed = (entry["from"] is None) != (entry["to"] is None)
        if entry["reason"] not in ("secret", *YIELDING) and entry["source"] in worksheet.sources and not malformed:
            count = worksheet.sources[entry["source"]][1]
            start, end = (1, count) if entry["from"] is None else (max(entry["from"], 1), min(entry["to"], count))
            for number in range(start, end + 1):
                skipped.setdefault(entry["source"], {}).setdefault(number, entry["reason"])
    problems = []
    for index, operation in enumerate(submission["operations"]):
        for number, source in enumerate(operation.get("sources") or []):
            lines = skipped.get(source["source"], {})
            first = next((line for line in range(source["from"], source["to"] + 1) if line in lines), None)
            if first is not None:
                problems.append(
                    Problem(
                        index,
                        f"sources[{number}]",
                        f"cites {source['source']}#L{first}, which you skipped as {lines[first]}; a line is either used or skipped, "
                        "so take it out of skipped if it supports this operation, or drop the operation",
                    )
                )
    return problems


def missed(submission: Any, worksheet: Worksheet, left_out: Sequence[dict] = ()) -> list[Problem]:
    """A problem for each run of lines that the submission neither cites nor skips, its field naming them like s1#L23-24.
    Only the lines to write operations for count, without sources already on main and those knowr lint wrote, and only
    lines that say something (see content_lines). A line that an operation in left_out cites isn't missed."""
    if not isinstance(submission, dict) or not isinstance(submission.get("operations"), list):
        return []
    cited, skipped = _cited([*submission["operations"], *left_out], worksheet), _skipped(submission.get("skipped"), worksheet)
    problems = []
    for entry in worksheet.document["sources"]:
        ref = entry["ref"]
        if ref in worksheet.referred or ref in worksheet.lint:
            continue
        lines = source_lines(worksheet, ref)
        wanted = {line for start, end in entry["changed"] for line in range(start, end + 1)} if "changed" in entry else set(range(1, len(lines) + 1))
        open_lines = wanted - cited.get(ref, set()) - skipped.get(ref, set())
        content = content_lines(lines) & open_lines
        run: list[int] = []
        for number in range(1, len(lines) + 2):
            if number in content:
                run.append(number)
            elif run and number not in open_lines:
                problems.append(Problem(None, f"{ref}#L{run[0]}-{run[-1]}", MISSED, kind="missed"))
                run = []
    return problems


def content_lines(lines: list[str]) -> set[int]:
    """The numbers of the lines that say something on their own: not front matter, a heading, a code fence, a line
    without a letter or digit, or a label of up to LABEL_WORDS words, such as "Why:"."""
    start = 0
    if lines and lines[0].strip() == "---":
        start = next((number for number, line in enumerate(lines[1:], 2) if line.strip() == "---"), 0)
    found = set()
    for number, line in enumerate(lines[start:], start + 1):
        text = line.strip(" \t\r*_->")
        label = text.endswith(":") and len(text.split()) <= LABEL_WORDS
        if any(character.isalnum() for character in text) and not label and not FENCE.match(line) and not HEADING.match(line):
            found.add(number)
    return found


def _consistency(operations: Sequence[dict], base: Base) -> list[Problem]:
    problems = []
    changed: dict[str, int] = {}
    for index, operation in enumerate(operations):
        op = operation["op"]
        if op in CHANGES and not operation["reason"].strip():
            problems.append(Problem(index, "reason", f"{op} needs a reason"))
        if op in ("add_claim", "replace_claim", "remove_claim", "add_source") and not operation["sources"]:
            problems.append(Problem(index, "sources", f"{op} needs at least one source"))
        if op == "flag_conflict":
            named = [claim_id for claim_id in operation["claims"] if claim_id in base.claims]
            if not named and not (operation["text"] and operation["sources"]):
                problems.append(Problem(index, "claims", "flag_conflict needs the claims in conflict, or text and sources"))
        for claim_id in [operation["claim"]] if "claim" in operation else []:
            if claim_id in changed:
                problems.append(Problem(index, "claim", f"claim {claim_id} was already changed by operation {changed[claim_id]}"))
            elif op in CHANGES:
                changed[claim_id] = index
    return problems


def _duplicates(operations: Sequence[dict], base: Base) -> list[Problem]:
    existing: dict[str, str] = {}
    for page in base.pages.values():
        for claim in page.claims:
            existing.setdefault(normalize(claim.text), f"the same claim already exists; use add_source on {claim.id}")
    problems = []
    for index, operation in enumerate(operations):
        if operation["op"] != "add_claim":
            continue
        key = normalize(operation["text"])
        if key in existing:
            problems.append(Problem(index, "text", existing[key]))
        else:
            existing[key] = f"operation {index} adds the same claim"
    return problems


def normalize(text: str) -> str:
    """Claim text as compared for duplicates: case, runs of whitespace, and a final period ignored."""
    return " ".join(text.split()).lower().removesuffix(".")
