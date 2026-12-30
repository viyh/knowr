"""Small pieces of text used everywhere."""

import re
from collections.abc import Sequence

ACTS = re.compile(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]")
"""What a terminal acts on, or what ends a line."""


def plural(number: int, noun: str, several: str | None = None) -> str:
    """A number and what it counts, as 1 claim or 3 claims."""
    return f"{number} {noun if number == 1 else several or noun + 's'}"


def series(items: Sequence[str]) -> str:
    """The items in a sentence, as a, b, and c."""
    return " and ".join(items) if len(items) < 3 else f"{', '.join(items[:-1])}, and {items[-1]}"


def plain(text: str) -> str:
    """The text with a space in place of each character that a terminal acts on, or that ends a line."""
    return ACTS.sub(" ", text)


def one_line(text: str) -> str:
    """The text on one line, with one space between words."""
    return " ".join(text.split())
