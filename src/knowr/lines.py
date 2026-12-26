"""Following cited lines from one version of a file to a later one."""

import difflib

Blocks = list[tuple[int, int, int]]


def split(text: str) -> list[str]:
    """A source's lines, as claims cite them: only a line feed ends one, and nothing follows the last."""
    lines = [line.removesuffix("\r") for line in text.split("\n")]
    if lines[-1] == "":
        lines.pop()
    return lines


def kept(old: list[str], new: list[str]) -> Blocks:
    """The runs of lines the new version keeps unchanged, as (start in old, start in new, length), counted from 0."""
    return [(a, b, size) for a, b, size in difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks() if size]


def carry(start: int, end: int, blocks: Blocks) -> tuple[int, int] | None:
    """Where lines start to end (counted from 1) of the old version are in the new one, or None when any of them
    changed or is gone."""
    for a, b, size in blocks:
        if a < start and end <= a + size:
            return start - a + b, end - a + b
    return None


def touched(old: list[str], new: list[str]) -> set[int]:
    """The old version's lines (counted from 1) that the new one changes or removes."""
    found: set[int] = set()
    for tag, old_from, old_to, _, _ in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag in ("replace", "delete"):
            found.update(range(old_from + 1, old_to + 1))
    return found
