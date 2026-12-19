"""A deterministic check for text that looks like personal data: email addresses, phone numbers, IP addresses, home
paths, and hostnames ending in .local. It catches likely leaks into a shared space; it can't show there are none."""

import ipaddress
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

KINDS = {
    "email": "an email address",
    "phone": "a phone number",
    "ip": "an IP address",
    "home_path": "a home path",
    "local_name": "a .local name",
}

MODES = ("redact", "approve", "allow")

EMAIL = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})(?![\w-])")
PHONE = re.compile(r"(?<![\w+])(?:\+\d{1,3}[ .-]?)?(?:\(\d{3}\) ?|\d{3}[ .-])\d{3}[ .-]\d{4}(?!\w)")
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?!\w|\.\d)")
IPV6 = re.compile(r"(?<![\w:])(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}(?![\w:])")
HOME_PATH = re.compile(r"(?<![\w/])/(?:Users|home)/(?!Shared\b)[A-Za-z0-9._-]+|(?<!\w)[A-Za-z]:\\Users\\[A-Za-z0-9._-]+")
LOCAL_NAME = re.compile(r"(?<![\w/.-])(?:[A-Za-z0-9-]+\.)+local(?![\w-]|\.\w)", re.IGNORECASE)

EXAMPLE_DOMAINS = re.compile(r"(?:^|\.)(?:example\.(?:com|net|org)|example|test|invalid|localhost)$", re.IGNORECASE)
DOCUMENTATION = tuple(
    ipaddress.ip_network(network) for network in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "2001:db8::/32")
)


@dataclass(frozen=True)
class Hit:
    """One match: its kind, the text matched, the line it's on, counted from 1, and where on the line it starts."""

    kind: str
    value: str
    line: int
    start: int = 0


def find(text: str, allow: Sequence[str] = ()) -> list[Hit]:
    """Every likely piece of personal data in the text, in order, except matches an allow pattern matches in full."""
    allowed = [re.compile(pattern) for pattern in allow]
    hits = []
    for number, line in enumerate(text.split("\n"), 1):
        for kind, match in _matches(line):
            if not any(pattern.fullmatch(match.group(0)) for pattern in allowed):
                hits.append(Hit(kind, match.group(0), number, match.start()))
    return hits


def mode(settings: Mapping, kind: str) -> str:
    """The mode a space's personal_data settings give a kind."""
    return (settings.get("kinds") or {}).get(kind) or settings.get("mode") or "allow"


def redact(text: str, hits: Iterable[Hit]) -> str:
    """The text with each hit replaced by a marker naming its kind, such as [redacted email address]. Overlapping
    hits on a line become one marker, for the first of them."""
    by_line: dict[int, list[Hit]] = {}
    for hit in hits:
        by_line.setdefault(hit.line, []).append(hit)
    lines = text.split("\n")
    for number, found in by_line.items():
        line = lines[number - 1]
        spans: list[tuple[int, int, str]] = []
        for hit in sorted(found, key=lambda hit: (hit.start, -len(hit.value))):
            end = hit.start + len(hit.value)
            if spans and hit.start < spans[-1][1]:
                spans[-1] = (spans[-1][0], max(spans[-1][1], end), spans[-1][2])
                continue
            spans.append((hit.start, end, hit.kind))
        for start, end, kind in reversed(spans):
            line = line[:start] + f"[redacted {KINDS[kind].split(' ', 1)[1]}]" + line[end:]
        lines[number - 1] = line
    return "\n".join(lines)


def describe(hits: Iterable[Hit]) -> str:
    """The kinds found, in a fixed order, such as 'an email address and a home path'. Never the values."""
    found = {hit.kind for hit in hits}
    names = [name for kind, name in KINDS.items() if kind in found]
    if len(names) <= 2:
        return " and ".join(names)
    return ", ".join(names[:-1]) + ", and " + names[-1]


def _matches(line: str) -> Iterable[tuple[str, re.Match]]:
    for match in EMAIL.finditer(line):
        if not EXAMPLE_DOMAINS.search(match.group(1)):
            yield "email", match
    for match in PHONE.finditer(line):
        yield "phone", match
    for pattern in (IPV4, IPV6):
        for match in pattern.finditer(line):
            if _personal_address(match.group(0)):
                yield "ip", match
    for match in HOME_PATH.finditer(line):
        yield "home_path", match
    for match in LOCAL_NAME.finditer(line):
        yield "local_name", match


def _personal_address(text: str) -> bool:
    """Whether the text is an IP address that says something about someone's network: not loopback, unspecified, or
    a documentation range."""
    try:
        address = ipaddress.ip_address(text)
    except ValueError:
        return False
    if address.is_loopback or address.is_unspecified:
        return False
    return not any(address in network for network in DOCUMENTATION if network.version == address.version)
