"""Reading pages: frontmatter, sections, and claims with their footnotes.

People edit pages directly, so a problem in one is reported as a finding and the
rest of the page is still read. Only knowr's own files fail outright.
"""

import re
from collections.abc import Container, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import PurePosixPath

from knowr.files import FileError, parse_yaml

CLAIM_ID = r"k[0-9a-hjkmnp-tv-z]{6}"
KINDS = ("reference", "status", "procedure", "policy")
PAGES = "pages"
"""The folder for new pages, with a folder inside it for each kind."""
SECTION_KINDS = {"rules": "policy", "steps": "procedure", "status": "status"}
"""Top sections of a reference page whose claims count as another kind's, so one page can hold everything about its subject."""

FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})")
HEADING = re.compile(r"^ {0,3}(#{1,6})(?:[ \t]+(.*?))?(?:[ \t]+#+)?[ \t]*$")
CLAIM = re.compile(rf"^[ \t]*(?:[-*+]|[0-9]{{1,9}}[.)])[ \t]+(?P<text>.*?)\[\^(?P<id>{CLAIM_ID})\][ \t]*$")
DEFINITION = re.compile(rf"^\[\^(?P<id>{CLAIM_ID})\]:[ \t]*(?P<body>.*)$")
REFERENCE = re.compile(rf"\[\^({CLAIM_ID})\](?!:)")
SOURCE = re.compile(r"(?P<path>raw/[^\s#,|]+)#L(?P<start>[0-9]+)(?:-(?P<end>[0-9]+))?")
DATE = r"[0-9]{4}-[0-9]{2}-[0-9]{2}"


@dataclass(frozen=True)
class Finding:
    """A problem found while reading a page, reported by lint."""

    code: str
    path: str
    line: int | None
    message: str


@dataclass(frozen=True)
class Source:
    path: str
    start: int
    end: int


@dataclass(frozen=True)
class Footnote:
    """A claim's footnote: its sources and valid time, the claims it disputes, what it replaced, and the sources of
    what it keeps from the claim it replaced."""

    sources: tuple[Source, ...]
    valid_from: str | None = None
    valid_until: str | None = None
    replaces: tuple[str, ...] = ()
    reason: str | None = None
    disputes: tuple[str, ...] = ()
    keeps: tuple[Source, ...] = ()
    archived: str | None = None
    """The day a person archived the claim."""

    @property
    def cited(self) -> tuple[Source, ...]:
        """Every source the claim's words come from."""
        return self.sources + self.keeps


@dataclass(frozen=True)
class Claim:
    id: str
    text: str
    section: tuple[str, ...]
    line: int
    footnote: Footnote | None

    @property
    def archived(self) -> bool:
        return self.footnote is not None and self.footnote.archived is not None


@dataclass(frozen=True)
class Section:
    """A heading path and the lines under it, up to the next heading."""

    path: tuple[str, ...]
    heading_line: int | None
    start: int
    end: int


@dataclass
class Page:
    path: str
    kind: str
    title: str
    owner: str | None
    stale_after: str | None
    keywords: tuple[str, ...]
    lines: list[str]
    sections: list[Section] = field(default_factory=list)
    claims: list[Claim] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    text_lines: list[int] = field(default_factory=list)
    footnote_lines: dict[str, int] = field(default_factory=dict)
    archived: bool = False
    """Whether it has claims and every one is archived."""

    def active(self) -> "Page":
        """The page without its archived claims."""
        return replace(self, claims=[claim for claim in self.claims if not claim.archived])

    def hides(self, section: Section) -> bool:
        """Whether all there is in a section and its subsections is archived claims."""
        inside = [part for part in self.sections if part.path[: len(section.path)] == section.path]
        claims = [claim for part in inside for claim in self.claims if part.start <= claim.line <= part.end]
        text = any(part.start <= number <= part.end for part in inside for number in self.text_lines)
        return bool(claims) and not text and all(claim.archived for claim in claims)

    def section(self, path: tuple[str, ...]) -> list[Section]:
        """Returns the sections with this heading path; more than one means it's ambiguous."""
        return [section for section in self.sections if section.path == path]


def page_kind(path: str) -> str:
    """A page's kind: the folder it's in under pages/, or reference for a page anywhere else."""
    parts = path.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == PAGES and parts[1] in KINDS else "reference"


def main_page(path: str, paths: Container[str]) -> str:
    """The main page of a page's subject: for a subpage such as boat/repairs.md, boat.md beside its folder, if there
    is one, or else the page itself."""
    folders = list(PurePosixPath(path).parents)
    return next((f"{folder}.md" for folder in reversed(folders) if f"{folder}.md" in paths), path)


def claim_kind(kind: str, section: Sequence[str]) -> str:
    """What a claim is for: its page's kind, or for a reference page, the one its top section stands for."""
    return SECTION_KINDS.get(section[0].strip().lower(), kind) if kind == "reference" and section else kind


def page_path(name: str, kind: str) -> str:
    """Where a page of this kind goes. name can leave out pages/ and the kind's folder, or have another kind's."""
    first, _, rest = name.removeprefix(f"{PAGES}/").partition("/")
    return f"{PAGES}/{kind}/{rest if rest and first in KINDS else name.removeprefix(f'{PAGES}/')}"


def parse_page(text: str, path: str) -> Page:
    """Parses a page's text; path is relative to the space's root."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    findings: list[Finding] = []
    frontmatter, body_start = _frontmatter(lines, path, findings)

    title_heading: str | None = None
    stack: list[tuple[int, str]] = []
    sections: list[Section] = []
    section_start, section_heading = body_start, None
    claims: list[Claim] = []
    definitions: dict[str, tuple[int, str]] = {}
    fence: str | None = None
    text_lines: list[int] = []

    def close_section(end: int) -> None:
        sections.append(Section(tuple(text for _, text in stack), section_heading, section_start, end))

    for number, line in enumerate(lines[body_start - 1 :], start=body_start):
        if fence is not None:
            text_lines.append(number)
            if line.lstrip(" ").startswith(fence) and set(line.strip()) == {fence[0]}:
                fence = None
            continue
        if opened := FENCE.match(line):
            text_lines.append(number)
            fence = opened.group(1)
            continue
        if heading := HEADING.match(line):
            level, heading_text = len(heading.group(1)), (heading.group(2) or "").strip()
            if title_heading is None and level == 1 and not stack and not claims:
                title_heading = heading_text
                continue
            close_section(number - 1)
            while stack and stack[-1][0] >= level:
                stack.pop()
            stack.append((level, heading_text))
            section_start, section_heading = number, number
            continue
        if definition := DEFINITION.match(line):
            claim_id = definition.group("id")
            if claim_id in definitions:
                findings.append(Finding("claim-syntax", path, number, f"footnote {claim_id} is defined more than once"))
            else:
                definitions[claim_id] = (number, definition.group("body"))
            continue
        if claim := CLAIM.match(line):
            claim_text = claim.group("text").strip()
            if REFERENCE.search(claim_text):
                findings.append(Finding("claim-syntax", path, number, "a claim has more than one knowr footnote reference"))
            section = tuple(text for _, text in stack)
            claims.append(Claim(claim.group("id"), claim_text, section, number, None))
            continue
        for stray in REFERENCE.findall(line):
            findings.append(Finding("claim-syntax", path, number, f"footnote reference {stray} isn't at the end of a single-line list item"))
        if line.strip():
            text_lines.append(number)
    close_section(len(lines))

    resolved = _with_footnotes(claims, definitions, path, findings)
    keywords = frontmatter.get("keywords") or ()
    return Page(
        path=path,
        kind=page_kind(path),
        title=frontmatter.get("title") or title_heading or PurePosixPath(path).stem,
        owner=frontmatter.get("owner"),
        stale_after=frontmatter.get("stale_after"),
        keywords=tuple(keywords),
        lines=lines,
        sections=[section for section in sections if section.path or section.end >= section.start],
        claims=resolved,
        findings=findings,
        text_lines=text_lines,
        footnote_lines={claim_id: line for claim_id, (line, _) in definitions.items()},
        archived=bool(resolved) and all(claim.archived for claim in resolved),
    )


def _with_footnotes(claims: list[Claim], definitions: dict[str, tuple[int, str]], path: str, findings: list[Finding]) -> list[Claim]:
    """The claims with their footnotes, given each footnote's line and text by claim ID. Adds what doesn't match up to findings."""
    resolved: list[Claim] = []
    seen: set[str] = set()
    for claim in claims:
        if claim.id in seen:
            findings.append(Finding("claim-syntax", path, claim.line, f"claim ID {claim.id} is used more than once"))
        seen.add(claim.id)
        footnote = None
        if claim.id in definitions:
            def_line, body = definitions[claim.id]
            footnote, problem = parse_footnote(body)
            if problem:
                findings.append(Finding("claim-syntax", path, def_line, f"footnote {claim.id}: {problem}"))
        else:
            findings.append(Finding("claim-syntax", path, claim.line, f"claim {claim.id} has no footnote definition"))
        resolved.append(Claim(claim.id, claim.text, claim.section, claim.line, footnote))
    for claim_id, (def_line, _) in definitions.items():
        if claim_id not in seen:
            findings.append(Finding("claim-syntax", path, def_line, f"footnote {claim_id} isn't referenced by a claim"))
    return resolved


def parse_footnote(body: str) -> tuple[Footnote | None, str | None]:
    """Parses a footnote body; returns the footnote, or None and what's wrong with it."""
    parts = body.strip().split(" | ")
    sources, problem = _source_list(parts[0])
    if problem:
        return None, problem

    fields: dict[str, str] = {}
    replaces: tuple[str, ...] = ()
    disputes: tuple[str, ...] = ()
    keeps: tuple[Source, ...] = ()
    reason: str | None = None
    for part in parts[1:]:
        if reason is not None and not re.match(r"(from|until|archived|replaces|disputes) |keeps \S+#L", part):
            reason += " | " + part
            continue
        if match := re.fullmatch(rf"(from|until|archived) ({DATE})", part):
            name, value = match.groups()
            if name in fields:
                return None, f"'{name}' appears more than once"
            try:
                date.fromisoformat(value)
            except ValueError:
                return None, f"{value!r} isn't a valid date"
            fields[name] = value
        elif match := re.fullmatch(rf"disputes ({CLAIM_ID}(?:,{CLAIM_ID})*)", part):
            if disputes:
                return None, "'disputes' appears more than once"
            disputes = tuple(match.group(1).split(","))
        elif part.startswith("keeps "):
            if keeps:
                return None, "'keeps' appears more than once"
            keeps, problem = _source_list(part.removeprefix("keeps "))
            if problem:
                return None, problem
        elif match := re.fullmatch(rf"replaces ({CLAIM_ID}(?:,{CLAIM_ID})*): (.+)", part):
            if replaces:
                return None, "'replaces' appears more than once"
            replaces = tuple(match.group(1).split(","))
            reason = match.group(2)
        else:
            return None, f"{part!r} isn't from DATE, until DATE, archived DATE, keeps SOURCE, disputes ID, or replaces ID: reason"
    return Footnote(sources, fields.get("from"), fields.get("until"), replaces, reason, disputes, keeps, fields.get("archived")), None


def _source_list(text: str) -> tuple[tuple[Source, ...], str | None]:
    """The sources in a comma-separated list, or what's wrong with one of them."""
    sources = []
    for item in text.split(", "):
        match = SOURCE.fullmatch(item.strip())
        if not match:
            return (), f"{item.strip()!r} isn't a source such as raw/2026/12/name.md#L3-4"
        start = int(match.group("start"))
        end = int(match.group("end") or start)
        if start < 1 or end < start:
            return (), f"the line range in {item.strip()!r} is backwards or starts below 1"
        sources.append(Source(match.group("path"), start, end))
    return tuple(sources), None


def _frontmatter(lines: list[str], path: str, findings: list[Finding]) -> tuple[dict, int]:
    """Returns the page's frontmatter and the line number where its body starts."""
    if not lines or lines[0].rstrip() != "---":
        return {}, 1
    for index in range(1, len(lines)):
        if lines[index].rstrip() in ("---", "..."):
            text = "\n".join(lines[1:index])
            try:
                data = parse_yaml(text, "frontmatter", f"{path} frontmatter", first_line=2)
            except FileError as error:
                findings.append(Finding("frontmatter", path, error.line, error.message if not error.key else f"{error.key}: {error.message}"))
                return {}, index + 2
            if not isinstance(data, dict):
                findings.append(Finding("frontmatter", path, 2, "frontmatter must be a mapping"))
                return {}, index + 2
            return data, index + 2
    findings.append(Finding("frontmatter", path, 1, "frontmatter starts with --- but never ends"))
    return {}, 1
