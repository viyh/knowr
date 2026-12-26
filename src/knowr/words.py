"""Small pieces of text used everywhere."""


def plural(number: int, noun: str, several: str | None = None) -> str:
    """A number and what it counts, as 1 claim or 3 claims."""
    return f"{number} {noun if number == 1 else several or noun + 's'}"


def one_line(text: str) -> str:
    """The text on one line, with one space between words."""
    return " ".join(text.split())
