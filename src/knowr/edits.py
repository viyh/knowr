"""Changing pages: each operation knowr applies, as an edit to a page's text.

An edit changes only the lines its operation names, and the same edit always gives
the same text.
"""

import re
import secrets
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import replace

import yaml

from knowr.pages import CLAIM, FENCE, HEADING, Claim, Footnote, Page, Section, Source, parse_page

ID_ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
LIST_ITEM = re.compile(r"^[ \t]*(?:[-*+]|[0-9]{1,9}[.)])(?:[ \t]|$)")
ANY_DEFINITION = re.compile(r"^\[\^[^\]\s]+\]:")


class EditError(Exception):
    """An operation that can't be applied to the page as it stands."""


def new_claim_id(taken: set[str]) -> str:
    """Draws a random claim ID that isn't in taken, and adds it there."""
    while True:
        claim_id = "k" + "".join(secrets.choice(ID_ALPHABET) for _ in range(6))
        if claim_id not in taken:
            taken.add(claim_id)
            return claim_id


def section_path(section: str) -> tuple[str, ...]:
    """Splits a section path such as "Keys > Rotation" into its headings."""
    parts = tuple(part.strip() for part in section.split(">"))
    if not all(parts):
        raise EditError(f"{section!r} isn't a section path such as 'Keys' or 'Keys > Rotation'")
    return parts


def format_source(source: Source) -> str:
    lines = f"L{source.start}" if source.end == source.start else f"L{source.start}-{source.end}"
    return f"{source.path}#{lines}"


def format_footnote(claim_id: str, footnote: Footnote) -> str:
    """The footnote definition line for a claim."""
    if not footnote.sources:
        raise EditError(f"claim {claim_id} needs at least one source")
    fields = [", ".join(format_source(source) for source in footnote.sources)]
    if footnote.valid_from:
        fields.append(f"from {footnote.valid_from}")
    if footnote.valid_until:
        fields.append(f"until {footnote.valid_until}")
    if footnote.archived:
        fields.append(f"archived {footnote.archived}")
    if footnote.keeps:
        fields.append("keeps " + ", ".join(format_source(source) for source in footnote.keeps))
    if footnote.disputes:
        fields.append(f"disputes {','.join(footnote.disputes)}")
    if footnote.replaces:
        fields.append(f"replaces {','.join(footnote.replaces)}: {footnote.reason}")
    return f"[^{claim_id}]: " + " | ".join(fields)


def create_page(title: str, sections: Sequence[str], keywords: Sequence[str] | None = None) -> str:
    """A new page's text: frontmatter, the title, and an H2 heading for each section."""
    frontmatter: dict = {"title": title}
    if keywords:
        frontmatter["keywords"] = list(keywords)
    text = "---\n" + yaml.safe_dump(frontmatter, sort_keys=False, allow_unicode=True, width=1_000_000) + f"---\n# {title}\n"
    for section in sections:
        text += f"\n## {section}\n"
    return text


def add_claim(
    text: str,
    path: str,
    section: str,
    claim_id: str,
    claim_text: str,
    sources: Sequence[Source],
    valid_from: str | None = None,
    valid_until: str | None = None,
    disputes: Sequence[str] = (),
    keeps: Sequence[Source] = (),
) -> str:
    """Adds a claim after the section's last list item, creating the section if it's missing."""
    _one_line(claim_text)
    page, lines, newline = _open(text, path)
    if claim_id in page.footnote_lines or any(claim.id == claim_id for claim in page.claims):
        raise EditError(f"{path} already has a claim {claim_id}")
    wanted = section_path(section)
    body_end = _body_end(lines)
    item = f"- {claim_text}[^{claim_id}]"

    found = _section(page, wanted, section)
    if found is not None:
        assert found.heading_line is not None
        list_end = _list_end(lines, found.heading_line + 1, min(found.end, body_end))
        if list_end is not None:
            lines.insert(list_end, item)
        else:
            _insert(lines, found.heading_line, [item])
    else:
        depth, after, level = 0, body_end, 2
        for size in range(len(wanted) - 1, 0, -1):
            parent = _section(page, wanted[:size], " > ".join(wanted[:size]))
            if parent is not None:
                assert parent.heading_line is not None
                subtree_end = max(other.end for other in page.sections if other.path[:size] == wanted[:size])
                depth, after = size, _last_content_line(lines, parent.heading_line, min(subtree_end, body_end))
                level = _heading_level(lines[parent.heading_line - 1]) + 1
                break
        block: list[str] = []
        for offset, name in enumerate(wanted[depth:]):
            block += ["#" * min(level + offset, 6) + " " + name, ""]
        _insert(lines, after, block + [item])

    footnote = Footnote(tuple(sources), valid_from, valid_until, disputes=tuple(disputes), keeps=tuple(keeps))
    return _add_definition(newline.join(lines), path, claim_id, footnote)


def add_source(text: str, path: str, claim_id: str, sources: Sequence[Source]) -> str:
    """Adds sources to a claim's footnote; a source it already cites is left out."""
    page, lines, newline = _open(text, path)
    _claim(page, path, claim_id)
    if claim_id not in page.footnote_lines:
        return _add_definition(text, path, claim_id, Footnote(tuple(sources)))
    number = page.footnote_lines[claim_id]
    line = lines[number - 1]
    body_start = line.index(":") + 1
    cited, separator, fields = line[body_start:].partition(" | ")
    present = {item.strip() for item in cited.split(",")}
    added = []
    for source in sources:
        formatted = format_source(source)
        if formatted not in present:
            present.add(formatted)
            added.append(formatted)
    if not added:
        return text
    lines[number - 1] = line[:body_start] + cited.rstrip() + ", " + ", ".join(added) + separator + fields
    return newline.join(lines)


def replace_claim(
    text: str,
    path: str,
    claim_id: str,
    new_id: str,
    claim_text: str,
    sources: Sequence[Source],
    reason: str,
    valid_from: str | None = None,
    valid_until: str | None = None,
    keeps: Sequence[Source] = (),
) -> str:
    """Replaces a claim in place with a new one whose footnote names the claim it replaces, and the sources of what it
    keeps from it."""
    _one_line(claim_text)
    _one_line(reason)
    page, lines, newline = _open(text, path)
    claim = _claim(page, path, claim_id)
    old = lines[claim.line - 1]
    match = CLAIM.match(old)
    assert match is not None
    lines[claim.line - 1] = old[: match.start("text")] + claim_text + f"[^{new_id}]"
    footnote = Footnote(tuple(sources), valid_from, valid_until, (claim_id,), reason, keeps=tuple(keeps))
    if claim_id in page.footnote_lines:
        lines[page.footnote_lines[claim_id] - 1] = format_footnote(new_id, footnote)
        return newline.join(lines)
    return _add_definition(newline.join(lines), path, new_id, footnote)


def merge_claims(text: str, path: str, claim_id: str, claim_text: str, others: Sequence[Claim], reason: str) -> str:
    """Makes a claim say what it and others say: it keeps its place and ID, gets the new text and all their sources, holds
    from the earliest date any of them gives, and names the others as replaced."""
    _one_line(claim_text)
    page, lines, newline = _open(text, path)
    claim = _claim(page, path, claim_id)
    notes = [other.footnote for other in others if other.footnote]
    if claim.footnote is None or claim_id not in page.footnote_lines:
        raise EditError(f"claim {claim_id} in {path} has no footnote to add sources to")
    match = CLAIM.match(lines[claim.line - 1])
    assert match is not None
    lines[claim.line - 1] = lines[claim.line - 1][: match.start("text")] + claim_text + f"[^{claim_id}]"
    sources = tuple(dict.fromkeys(source for note in (claim.footnote, *notes) for source in note.sources))
    keeps = tuple(dict.fromkeys(source for note in (claim.footnote, *notes) for source in note.keeps if source not in sources))
    footnote = replace(
        claim.footnote,
        sources=sources,
        keeps=keeps,
        valid_from=min(filter(None, (note.valid_from for note in (claim.footnote, *notes))), default=None),
        replaces=(*claim.footnote.replaces, *(other.id for other in others)),
        reason=f"{claim.footnote.reason}; {reason}" if claim.footnote.reason and not claim.footnote.reason.endswith(reason) else reason,
    )
    lines[page.footnote_lines[claim_id] - 1] = format_footnote(claim_id, footnote)
    return newline.join(lines)


def set_disputes(text: str, path: str, claim_id: str, disputes: Sequence[str]) -> str:
    """Sets the claims a claim disputes, rewriting its footnote; an empty list ends its dispute."""
    page, lines, newline = _open(text, path)
    claim = _claim(page, path, claim_id)
    if claim.footnote is None or claim_id not in page.footnote_lines:
        raise EditError(f"claim {claim_id} in {path} has no footnote to mark")
    lines[page.footnote_lines[claim_id] - 1] = format_footnote(claim_id, replace(claim.footnote, disputes=tuple(disputes)))
    return newline.join(lines)


def set_archived(text: str, path: str, claim_ids: Iterable[str], day: str | None) -> str:
    """Marks claims as archived on a day, rewriting their footnotes; None brings them back."""
    page, lines, newline = _open(text, path)
    for claim_id in claim_ids:
        claim = _claim(page, path, claim_id)
        if claim.footnote is None or claim_id not in page.footnote_lines:
            raise EditError(f"claim {claim_id} in {path} has no footnote to mark")
        lines[page.footnote_lines[claim_id] - 1] = format_footnote(claim_id, replace(claim.footnote, archived=day))
    return newline.join(lines)


def without_archived(text: str, path: str) -> str:
    """The page's text without its archived claims, their footnotes, and the sections that hold nothing else."""
    page, lines, newline = _open(text, path)
    hidden = [claim for claim in page.claims if claim.archived]
    if not hidden:
        return text
    for number in sorted({number for claim in hidden for number in (claim.line, page.footnote_lines[claim.id])}, reverse=True):
        _remove(lines, number - 1)
    return drop_empty_sections(newline.join(lines), path, {claim.section[:size] for claim in hidden for size in range(1, len(claim.section) + 1)})


def remove_claim(text: str, path: str, claim_id: str) -> str:
    """Removes a claim and its footnote."""
    page, lines, newline = _open(text, path)
    claim = _claim(page, path, claim_id)
    for number in sorted({claim.line, page.footnote_lines.get(claim_id, claim.line)}, reverse=True):
        _remove(lines, number - 1)
    return newline.join(lines)


def remove_lines(lines: list[str], numbers: Iterable[int]) -> None:
    """Removes lines by number, counted from 1, with one of the two blank lines that would then meet at each."""
    for number in sorted(set(numbers), reverse=True):
        _remove(lines, number - 1)


def drop_empty_sections(text: str, path: str, wanted: Iterable[tuple[str, ...]]) -> str:
    """Removes the heading of each of these sections that has nothing under it: no text and no subsection.
    Subsections go first, so a section whose subsections all go goes too."""
    for heading in sorted(set(wanted), key=len, reverse=True):
        page, lines, newline = _open(text, path)
        found = page.section(heading)
        if len(found) != 1 or found[0].heading_line is None:
            continue
        section = found[0]
        if any(other.path[: len(heading)] == heading and len(other.path) > len(heading) for other in page.sections):
            continue
        under = lines[section.heading_line : section.end]
        if any(line.strip() and not ANY_DEFINITION.match(line) for line in under):
            continue
        _remove(lines, section.heading_line - 1)
        text = newline.join(lines)
    return text


def put_back(text: str, path: str, claim_id: str, item: str, footnote: str | None) -> str:
    """Puts back a claim as it was: item replaces claim_id's list item, and footnote (a whole definition
    line, or None for none) replaces claim_id's footnote."""
    page, lines, newline = _open(text, path)
    claim = _claim(page, path, claim_id)
    lines[claim.line - 1] = item
    if claim_id in page.footnote_lines:
        number = page.footnote_lines[claim_id]
        if footnote is None:
            _remove(lines, number - 1)
        else:
            lines[number - 1] = footnote
        return newline.join(lines)
    if footnote is None:
        return newline.join(lines)
    parsed = parse_page(newline.join(lines), path)
    end = max([number for number in parsed.footnote_lines.values()], default=0)
    if end:
        lines.insert(end, footnote)
    else:
        last = len(lines)
        while last and not lines[last - 1].strip():
            last -= 1
        lines[last:last] = ["", footnote]
    return newline.join(lines)


def _open(text: str, path: str) -> tuple[Page, list[str], str]:
    newline = "\r\n" if "\r\n" in text else "\n"
    return parse_page(text, path), text.replace("\r\n", "\n").split("\n"), newline


def _one_line(value: str) -> None:
    if "\n" in value or "\r" in value:
        raise EditError(f"{value[:40]!r} must be on one line")


def _claim(page: Page, path: str, claim_id: str) -> Claim:
    found = [claim for claim in page.claims if claim.id == claim_id]
    if not found:
        raise EditError(f"{path} has no claim {claim_id}")
    if len(found) > 1:
        raise EditError(f"{path} has claim {claim_id} more than once")
    return found[0]


def _section(page: Page, wanted: tuple[str, ...], name: str) -> Section | None:
    found = page.section(wanted)
    if len(found) > 1:
        raise EditError(f"section {name!r} appears more than once in {page.path}")
    return found[0] if found else None


def _heading_level(line: str) -> int:
    match = HEADING.match(line)
    assert match is not None
    return len(match.group(1))


def _body_end(lines: list[str]) -> int:
    """The number of the last line before the footnote block at the end of the page."""
    end = len(lines)
    while end and (not lines[end - 1].strip() or ANY_DEFINITION.match(lines[end - 1])):
        end -= 1
    return end


def _last_content_line(lines: list[str], first: int, last: int) -> int:
    for number in range(last, first - 1, -1):
        if lines[number - 1].strip():
            return number
    return first


def _unfenced(lines: list[str], first: int, last: int) -> Iterator[int]:
    """The numbers of lines first to last that aren't inside a code fence."""
    fence: str | None = None
    for number in range(first, last + 1):
        line = lines[number - 1]
        if fence is not None:
            if line.lstrip(" ").startswith(fence) and set(line.strip()) == {fence[0]}:
                fence = None
        elif opened := FENCE.match(line):
            fence = opened.group(1)
        else:
            yield number


def _list_end(lines: list[str], first: int, last: int) -> int | None:
    """The number of the last line of the last list item in lines first to last, if there is one."""
    item = None
    for number in _unfenced(lines, first, last):
        if LIST_ITEM.match(lines[number - 1]):
            item = number
    if item is None:
        return None
    end = item
    while end < last and lines[end].strip() and not (LIST_ITEM.match(lines[end]) or HEADING.match(lines[end]) or ANY_DEFINITION.match(lines[end])):
        end += 1
    return end


def _insert(lines: list[str], after: int, block: list[str]) -> None:
    """Inserts a block after line number after, with a blank line on each side."""
    if after > 0 and lines[after - 1].strip():
        block = [""] + block
    if after < len(lines) and lines[after].strip():
        block = block + [""]
    lines[after:after] = block


def _remove(lines: list[str], index: int) -> None:
    """Removes a line, and one of the two blank lines that would then meet."""
    del lines[index]
    if 0 < index < len(lines) and not lines[index - 1].strip() and not lines[index].strip():
        del lines[index]


def _add_definition(text: str, path: str, claim_id: str, footnote: Footnote) -> str:
    """Adds a claim's footnote among the others, in the order the claims appear."""
    page, lines, newline = _open(text, path)
    definition = format_footnote(claim_id, footnote)
    order = [claim.id for claim in page.claims]
    index = order.index(claim_id)
    for earlier in reversed(order[:index]):
        if earlier in page.footnote_lines:
            lines.insert(page.footnote_lines[earlier], definition)
            return newline.join(lines)
    for later in order[index + 1 :]:
        if later in page.footnote_lines:
            lines.insert(page.footnote_lines[later] - 1, definition)
            return newline.join(lines)
    end = len(lines)
    while end and not lines[end - 1].strip():
        end -= 1
    lines[end:end] = ["", definition]
    return newline.join(lines)
