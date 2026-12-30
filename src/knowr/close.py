"""How close claims are in meaning, from the vectors the search model makes: what distilling shows a model, how
fragmented a space is, and which claims and pages may belong together."""

import re
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass, field
from urllib.parse import unquote

from knowr.pages import CLAIM_ID, main_page

CLOSEST = 5
"""How many of a claim's closest claims count toward the subject it may belong to."""
STRAY = 4
"""How many of those must be on one other subject's pages for a claim to be a stray."""
NEAR_SHARE = 0.1
"""How much of a page's closest claims must be on another subject's pages for the page's outline to name it."""
NEAR = 3
"""The most subjects a page's outline names."""
SIMILAR_CLAIMS = 6
"""The most claims in a group of similar ones."""
PAGE_CLAIMS = 150
"""The most claims of a big page in a group."""
CHECK_CLAIMS = 8
"""The most claims checked against each other at a time."""
CHANNELS = ("defrag", "check")
"""The channels of sources that name claims to look at."""
ROWS = 1000


@dataclass(frozen=True)
class Group:
    """What one defrag change looks at. kind is one of:

    - gather: pages, to find the ones about the same subject
    - join: pages whose claims go to the page into, which gets title when it's new
    - strays: claims on other pages that may belong on the page into
    - similar: claims that may say the same
    - organize: the claims of a big page
    - check: claims that one of them may make outdated, or that may still say what's in gone"""

    kind: str
    claims: tuple[str, ...] = ()
    page: str = ""
    into: str = ""
    pages: tuple[str, ...] = ()
    title: str = ""
    gone: tuple[str, ...] = ()
    """Lines that a person took out of their files."""
    still: tuple[str, ...] = ()
    """Lines that they still have, and that say some of a claim whose other lines are gone."""

    def text(self) -> str:
        """The group as a defrag's source says it."""
        ids, pages, page, into = ", ".join(self.claims), ", ".join(map(_quoted, self.pages)), _quoted(self.page), _quoted(self.into)
        return {
            "gather": f"Defrag pages: {pages}",
            "join": f"Defrag {pages} into {into}" + (f", a new page: {self.title}" if self.title else ""),
            "strays": f"Defrag stray claims into {into}: {ids}",
            "similar": f"Defrag similar claims: {ids}",
            "organize": f"Defrag {page}: {ids}",
            "check": f"Check claims: {ids}" + "".join(f"\nTaken out: {line}" for line in self.gone) + "".join(f"\nStill there: {line}" for line in self.still),
        }[self.kind] + "\n"

    def enough(self, present: Collection[str]) -> bool:
        """Whether enough of its pages or claims are among these to look at: two claims to compare, or else one."""
        named = self.pages if self.kind in ("gather", "join") else self.claims
        compares = self.kind == "similar" or (self.kind == "check" and not self.gone)
        return sum(name in present for name in named) >= (2 if compares else 1)

    def name(self) -> str:
        """The group in a few words, for a list of changes."""

        def short(path: str) -> str:
            return path.removeprefix("pages/").partition("/")[2].removesuffix(".md") or path

        return {
            "gather": f"Gather {len(self.pages)} pages by subject",
            "join": f"Gather {len(self.pages)} page{'' if len(self.pages) == 1 else 's'} into {self.title or short(self.into)}",
            "strays": f"Look at {len(self.claims)} stray claim{'' if len(self.claims) == 1 else 's'} for {short(self.into)}",
            "similar": f"Merge {len(self.claims)} similar claims",
            "organize": f"Organize {short(self.page)}",
            "check": f"Check {len(self.claims)} claim{'' if len(self.claims) == 1 else 's'} against " + ("what you took out" if self.gone else "each other"),
        }[self.kind]


def _quoted(path: str) -> str:
    """A page's path with the marks that end one in a source written as in a URL."""
    return path.replace("%", "%25").replace(",", "%2C").replace(":", "%3A")


PAGE = r"\S[^,:]*?\.md"
SOURCES = {
    "gather": re.compile(rf"Defrag pages: (?P<pages>{PAGE}(?:, {PAGE})*)"),
    "strays": re.compile(rf"Defrag stray claims into (?P<into>{PAGE}): (?P<claims>[^:]+)"),
    "similar": re.compile(r"Defrag similar claims: (?P<claims>[^:]+)"),
    "join": re.compile(rf"Defrag (?P<pages>{PAGE}(?:, {PAGE})*) into (?P<into>{PAGE})(?:, a new page: (?P<title>.+))?"),
    "organize": re.compile(rf"Defrag (?P<page>{PAGE}): (?P<claims>[^:]+)"),
}


MERGED = "says the same"
"""How the reason ends when a claim was merged into another."""
CHECKED = re.compile(r"Check claims: (?P<claims>[^:\n]+)(?P<gone>(?:\nTaken out: .+)*)(?P<still>(?:\nStill there: .+)*)")


def read(text: str) -> Group | None:
    """The group a defrag's source names."""
    if match := CHECKED.fullmatch(text.strip()):
        gone, still = re.findall(r"^Taken out: (.+)$", match["gone"], re.M), re.findall(r"^Still there: (.+)$", match["still"], re.M)
        return Group("check", tuple(re.findall(rf"\b{CLAIM_ID}\b", match["claims"])), gone=tuple(gone), still=tuple(still))
    for kind, pattern in SOURCES.items():
        if match := pattern.fullmatch(text.strip()):
            found = match.groupdict()
            claims = tuple(re.findall(rf"\b{CLAIM_ID}\b", found.get("claims") or ""))
            pages = tuple(map(unquote, (found.get("pages") or "").split(", "))) if found.get("pages") else ()
            return Group(kind, claims, unquote(found.get("page") or ""), unquote(found.get("into") or ""), pages, found.get("title") or "")
    return None


@dataclass(frozen=True)
class Study:
    """How a space's current claims lie. A main page and its subpages are one subject."""

    pages: dict[str, tuple[str, ...]]
    """Each page's claims, in order."""
    fragmentation: float | None = None
    """The share of claims most of whose closest claims are about one other subject; None without vectors for them all."""
    pairs: tuple[tuple[str, str, float], ...] = ()
    """Claims that may say the same, closest first."""
    near: dict[str, tuple[tuple[str, float], ...]] = field(default_factory=dict)
    """The main pages of the subjects that each page's claims are closest to, with the share of them."""
    strays: dict[str, str] = field(default_factory=dict)
    """Claims at least STRAY of whose closest claims are about one other subject, with its main page."""
    recorded: dict[str, float] = field(default_factory=dict)
    """When each claim was first recorded, in seconds."""
    typical: dict[str, tuple[str, ...]] = field(default_factory=dict)
    """Each page's claims, the ones most like the rest of the page first."""


def claims(con) -> list[tuple]:
    """Every current claim, in the order of the pages: its ID, page, text, vector, and when it was first recorded."""
    return con.execute(
        """
        SELECT d.claim_id, d.page, d.text, v.v, f.first
        FROM doc d LEFT JOIN vector v ON v.passage = d.text
        LEFT JOIN (SELECT claim_id, epoch(min(recorded_from)) AS first FROM fact_claim_version GROUP BY claim_id) f ON f.claim_id = d.claim_id
        WHERE d.kind = 'claim' ORDER BY d.page, d.line_from
        """
    ).fetchall()


def reworded(con, yours: Collection[str] = ()) -> list[tuple]:
    """What claims said before they changed, as claims() has them, newest first, each under the ID of the claim there
    now. A claim merged into another counts for none, and neither does one that a check trimmed since, unless it's in
    yours, the claims a person wrote: a newer fact outdated its words, and other claims may still say how it was."""
    rows = con.execute(
        "SELECT f.claim_id, f.replaced_by, f.page, f.text, v.v, f.reason, f.trimmed FROM fact_claim_version f LEFT JOIN vector v ON v.passage = f.text "
        "WHERE f.status = 'replaced' AND f.recorded_to IS NULL AND f.replaced_by IS NOT NULL ORDER BY f.recorded_from DESC, f.claim_id"
    ).fetchall()
    after = {row[0]: row[1] for row in rows}
    trims = {row[0] for row in rows if row[6]}
    found = []
    for claim_id, by, page, text, vector, reason, _ in rows:
        if not (reason or "").endswith(MERGED):
            seen = {claim_id}
            while by in after and by not in seen:
                seen.add(by)
                by = after[by]
            if by in yours or not seen & trims:
                found.append((by, page, text, vector, None))
    return found


def study(rows: list[tuple], similar: float) -> Study:
    """Compares every one of these claims with every other. similar is how close two must be to count as a pair."""
    pages: dict[str, list[str]] = {}
    same: dict[str, list[str]] = {}
    for claim_id, page, text, _, _ in rows:
        pages.setdefault(page, []).append(claim_id)
        same.setdefault(" ".join(text.lower().split()).rstrip("."), []).append(claim_id)
    pairs = {(first, other): 1.0 for ids in same.values() for number, first in enumerate(ids) for other in ids[number + 1 :]}
    share, near, strays, typical = None, {}, {}, {}
    if len(rows) > 1 and all(row[3] is not None for row in rows):
        share, near, strays, typical = _compare(rows, pages, pairs, similar)
    found = sorted(((first, other, score) for (first, other), score in pairs.items()), key=lambda pair: (-pair[2], pair[:2]))
    return Study({page: tuple(ids) for page, ids in pages.items()}, share, tuple(found), near, strays, {row[0]: row[4] or 0.0 for row in rows}, typical)


def _compare(rows: list[tuple], pages: dict[str, list[str]], pairs: dict[tuple[str, str], float], similar: float) -> tuple[float, dict, dict, dict]:
    """Adds the pairs that are close enough, and returns the rest of what a study has from the claims' vectors."""
    import numpy

    vectors = numpy.array([row[3] for row in rows], dtype=numpy.float32)
    mains = {page: main_page(page, pages) for page in pages}
    where = [mains[row[1]] for row in rows]
    elsewhere = 0
    votes: dict[str, Counter[str]] = {page: Counter() for page in pages}
    strays: dict[str, str] = {}
    count = min(CLOSEST, len(rows) - 1)
    for start in range(0, len(rows), ROWS):
        scores = vectors[start : start + ROWS] @ vectors.T
        for offset, line in enumerate(scores):
            number = start + offset
            line[number] = -1
            for other in numpy.flatnonzero(line[number + 1 :] >= similar) + number + 1:
                pairs.setdefault((rows[number][0], rows[other][0]), float(line[other]))
            closest = numpy.argpartition(-line, count - 1)[:count]
            others = Counter(where[other] for other in closest if where[other] != where[number])
            votes[rows[number][1]].update(others)
            if not others:
                continue
            subject, most = max(others.items(), key=lambda item: (item[1], item[0]))
            elsewhere += most > count / 2
            if most >= STRAY:
                strays[rows[number][0]] = subject
    near = {}
    for page, counted in votes.items():
        shares = [(main, votes_for / (count * len(pages[page]))) for main, votes_for in sorted(counted.items(), key=lambda item: (-item[1], item[0]))[:NEAR]]
        near[page] = tuple(item for item in shares if item[1] >= NEAR_SHARE)
    places: dict[str, list[int]] = {}
    for number, row in enumerate(rows):
        places.setdefault(row[1], []).append(number)
    typical = {}
    for page, numbers in places.items():
        own = vectors[numbers]
        typical[page] = tuple(rows[numbers[place]][0] for place in numpy.argsort(-(own @ own.mean(axis=0)), kind="stable"))
    return elsewhere / len(rows), near, strays, typical


def to_texts(con, vectors: Sequence[Sequence[float]], cutoff: float) -> dict[str, float]:
    """Each claim at least this close to one of the vectors, with how close it is to the closest of them, closest first."""
    if not vectors:
        return {}
    rows = con.execute(
        """
        SELECT d.claim_id, max(list_inner_product(v.v, q.v)) AS score
        FROM doc d JOIN vector v ON v.passage = d.passage, (SELECT unnest(?::FLOAT[][]) AS v) q
        WHERE d.kind = 'claim' AND len(v.v) = len(q.v) GROUP BY d.claim_id HAVING score >= ? ORDER BY score DESC, d.claim_id
        """,
        [[list(vector) for vector in vectors], cutoff],
    )
    return dict(rows.fetchall())
