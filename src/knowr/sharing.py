"""What each device shares with each shared space: the pages that its user picked in the device's own space, and which of
their claims go there. The space gets them word for word, and follows them."""

import hashlib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

from knowr import personal, secrets
from knowr.index import Index
from knowr.instance import Space
from knowr.list_file import ListFile
from knowr.pages import claim_kind, page_kind

FILE = "sharing.yaml"
HEADER = "# The pages that each device shares with each shared space, how, and what was kept back. Manage it with knowr sharing.\n"
AUTOMATIC, ASK_FIRST, OFF = "automatic", "ask_first", "off"
MODES = {AUTOMATIC: "Automatic", ASK_FIRST: "Ask first", OFF: "Off"}
"""What happens to what a device learns about the pages it shares, and what each way is called."""
REDACTED = ("email", "phone")
"""The kinds of personal data that no shared space gets."""
PAGES = "SELECT path, title FROM page WHERE kind <> 'policy' ORDER BY path"
ON_PAGES = """
SELECT v.claim_id, v.page, s.path, v.text, v.strength, v.recorded_from, v.valid_from, v.valid_until, v.claim_id IN (SELECT claim_id FROM can_rule)
FROM current_claim v JOIN doc d ON d.kind = 'claim' AND d.claim_id = v.claim_id AND d.page = v.page
LEFT JOIN section s ON s.page = d.page AND s.ordinal = d.section
WHERE list_contains(?::VARCHAR[], v.page)
QUALIFY row_number() OVER (PARTITION BY v.claim_id ORDER BY d.line_from) = 1 ORDER BY v.page, d.line_from
"""
VERSIONS = """
WITH RECURSIVE line(id) AS (
    SELECT unnest(?::VARCHAR[]) UNION SELECT v.claim_id FROM fact_claim_version v JOIN line ON v.replaced_by = line.id WHERE v.recorded_to IS NULL
)
SELECT v.claim_id, v.page, v.text, v.recorded_from, v.valid_from, v.valid_until, coalesce(v.moved_from, []), CASE WHEN v.recorded_to IS NULL THEN v.replaced_by END
FROM fact_claim_version v JOIN line ON v.claim_id = line.id ORDER BY v.recorded_from, v.recorded_to NULLS LAST
"""
WENT = """
SELECT DISTINCT page FROM current_claim WHERE claim_id IN (SELECT claim_id FROM fact_claim_version WHERE len(list_filter(list_append(coalesce(moved_from, []), page), lambda one: one = ? OR starts_with(one, ?))) > 0) ORDER BY page
"""


class SharingError(Exception):
    """A change to what's shared that's refused, with its HTTP status."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class Shared:
    """A claim on a page that a device shares, as a shared space gets it. recorded is in UTC."""

    id: str
    page: str
    text: str
    recorded: datetime
    valid_from: str | None = None
    valid_until: str | None = None
    title: str = ""
    section: tuple[str, ...] = ()
    strength: str = "agent"

    @property
    def line(self) -> str:
        """What a person sees before it's shared."""
        when = ", ".join(f"{word} {day}" for word, day in (("from", self.valid_from), ("until", self.valid_until)) if day)
        return redacted(self.text) + (f" ({when})" if when else "")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.line.encode()).hexdigest()


@dataclass(frozen=True)
class Decided:
    """What was decided about a device and a space: the pages it shares there, the SHA-256 of each claim that's shared, and
    the claims kept back, by their IDs. mode is what happens to what's learned later, or None for the default."""

    mode: str | None = None
    pages: tuple[str, ...] = ()
    shared: Mapping[str, str] = field(default_factory=dict)
    kept: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Sorted:
    """The claims on a device's pages by what happens to them: those the space gets, those that wait for the device's user,
    each with what the space has in its place, and those kept back."""

    shared: list[Shared]
    waiting: list[tuple[Shared, list[Shared]]]
    kept: list[Shared]


@dataclass(frozen=True)
class Found:
    """What a device's own space has on the pages that it shares: the claims, in the order of the pages, every version of
    each, the oldest first, and of what it replaced, which claims each one replaced, and every page that each was on. secret and rules count the claims
    left out since something in them looks like a secret, and since they're standing rules."""

    pages: tuple[str, ...] = ()
    claims: list[Shared] = field(default_factory=list)
    versions: Mapping[str, list[Shared]] = field(default_factory=dict)
    replaced: Mapping[str, list[str]] = field(default_factory=dict)
    was_on: Mapping[str, set[str]] = field(default_factory=dict)
    secret: int = 0
    rules: int = 0

    def sorted(self, mode: str, decided: Decided) -> Sorted:
        """What happens to each claim. One that replaced a claim that was kept back is kept back as well, unless it's been
        shared since. One that came from a page that isn't shared waits, whatever the mode. While a change waits, the
        space keeps what was shared before it."""
        shared: dict[str, Shared] = {}
        waiting, kept = [], []
        for claim in self.claims:
            if self._kept(claim.id, decided, set()):
                kept.append(claim)
            elif decided.shared.get(claim.id) == claim.sha256 or (mode == AUTOMATIC and not self._from_elsewhere(claim.id, decided, set())):
                shared[claim.id] = claim
            else:
                before = [replace(claim, id=one.id, text=one.text, recorded=one.recorded, valid_from=one.valid_from, valid_until=one.valid_until) for one in self._before(claim.id, decided, set())]
                shared |= {one.id: one for one in before}
                if mode != OFF:
                    waiting.append((claim, before))
        return Sorted(list(shared.values()), waiting, kept)

    def _kept(self, claim: str, decided: Decided, seen: set[str]) -> bool:
        seen.add(claim)
        if claim in decided.kept:
            return True
        if claim in decided.shared and decided.shared[claim] == self.versions[claim][-1].sha256:
            return False
        return any(self._kept(one, decided, seen) for one in self.replaced.get(claim, ()) if one not in seen)

    def _from_elsewhere(self, claim: str, decided: Decided, seen: set[str]) -> bool:
        """Whether a claim, or one it replaced, was on a page that isn't shared, and hasn't been shared since."""
        seen.add(claim)
        if claim in decided.shared:
            return False
        return not all(holds(self.pages, page) for page in self.was_on[claim]) or any(self._from_elsewhere(one, decided, seen) for one in self.replaced.get(claim, ()) if one not in seen)

    def _before(self, claim: str, decided: Decided, seen: set[str]) -> list[Shared]:
        """What was shared last of a claim, or else of those it replaced."""
        seen.add(claim)
        if claim in decided.shared:
            return [version for version in self.versions[claim] if version.sha256 == decided.shared[claim]][:1]
        return [version for one in self.replaced.get(claim, ()) if one not in seen for version in self._before(one, decided, seen)]


class Sharing:
    """sharing.yaml: what each device shares with each space, by their IDs, and what was decided there. default says what
    happens to new claims where nobody set it. While the file can't be read, nothing is shared."""

    def __init__(self, root: Path, default: Callable[[], str]):
        self.default = default
        self._file = ListFile(root / FILE, "sharing", HEADER)

    def mode(self, device: str, space: str) -> str:
        return self.decided(device, space).mode or self.default()

    def decided(self, device: str, space: str) -> Decided:
        return next((_decided(entry) for entry in self._file.read() if (entry["device"], entry["space"]) == (device, space)), Decided())

    def set_mode(self, device: str, space: str, mode: str | None) -> None:
        """Has what a device learns go to a space this way, or with None, as by default."""
        self._change(device, space, lambda held: replace(held, mode=mode))

    def add(self, device: str, space: str, pages: Iterable[str], share: Mapping[str, str], keep: Collection[str]) -> None:
        """Shares pages with a space, with these claims on them, each with its SHA-256, and keeps the others back."""
        self._change(device, space, lambda held: _with(replace(held, pages=_topmost((*held.pages, *pages))), share, keep))

    def take(self, device: str, space: str, pages: Collection[str]) -> None:
        """Stops sharing pages with a space."""
        self._change(device, space, lambda held: replace(held, pages=tuple(page for page in held.pages if page not in pages)))

    def moved(self, device: str, space: str, page: str, to: str) -> None:
        """Shares a page by the path that it has now."""
        self._change(device, space, lambda held: replace(held, pages=tuple(dict.fromkeys(to if one == page else one for one in held.pages))))

    def decide(self, device: str, space: str, share: Mapping[str, str], keep: Collection[str]) -> None:
        """Shares claims, by their IDs, each with its SHA-256, and keeps others back."""
        self._change(device, space, lambda held: _with(held, share, keep))

    def sent(self, device: str, space: str, claims: Iterable[Shared], seen: Decided) -> None:
        """Notes the claims that the space got, which leaves what was decided since seen as it is."""

        def noted(held: Decided) -> Decided:
            since = {claim: sha256 for claim, sha256 in held.shared.items() if seen.shared.get(claim) != sha256}
            got = {claim.id: claim.sha256 for claim in claims if claim.id not in held.kept}
            return replace(held, shared={**got, **since})

        self._change(device, space, noted)

    def forget(self, device: str, space: str) -> None:
        """Drops all that was decided about a device and a space."""
        self._change(device, space, lambda _: Decided())

    def forget_claims(self, device: str, space: str, known: Callable[[Collection[str]], Collection[str]]) -> None:
        """Drops what was kept back that a device's own space has nothing of any more, going by those that known returns of
        the ones it's given."""
        kept = self.decided(device, space).kept
        if kept and (gone := kept.difference(known(kept))):
            self._change(device, space, lambda held: replace(held, kept=held.kept - gone))

    def pairs(self) -> list[tuple[str, str]]:
        """Each device and space that something was decided for."""
        return [(entry["device"], entry["space"]) for entry in self._file.read()]

    def _change(self, device: str, space: str, change: Callable[[Decided], Decided]) -> None:
        held = self.decided(device, space)
        if change(held) == held:
            return
        with self._file.changing() as entries:
            at = next((at for at, entry in enumerate(entries) if (entry["device"], entry["space"]) == (device, space)), len(entries))
            changed = change(_decided(entries[at]) if at < len(entries) else Decided())
            entries[at : at + 1] = [_entry(device, space, changed)] if changed != Decided() else []


def _topmost(pages: Iterable[str]) -> tuple[str, ...]:
    """Pages without those that are subpages of another of them."""
    found = tuple(dict.fromkeys(pages))
    return tuple(page for page in found if not holds((other for other in found if other != page), page))


def _with(held: Decided, share: Mapping[str, str], keep: Collection[str]) -> Decided:
    shared = {claim: sha256 for claim, sha256 in {**held.shared, **share}.items() if claim not in keep}
    return replace(held, shared=shared, kept=held.kept.difference(share).union(keep))


def _decided(entry: dict) -> Decided:
    return Decided(entry.get("mode"), tuple(entry.get("pages") or ()), {one["claim"]: one["sha256"] for one in entry.get("shared") or ()}, frozenset(entry.get("kept_back") or ()))


def _entry(device: str, space: str, decided: Decided) -> dict:
    found = {"device": device, "space": space, "mode": decided.mode, "pages": list(decided.pages), "shared": [{"claim": claim, "sha256": sha256} for claim, sha256 in sorted(decided.shared.items())], "kept_back": sorted(decided.kept)}
    return {name: value for name, value in found.items() if value}


def check(root: Path) -> None:
    """Reads sharing.yaml, which raises if it isn't as it should be."""
    ListFile(root / FILE, "sharing", HEADER).read()


def holds(pages: Iterable[str], page: str) -> bool:
    """Whether a page is one of these, or a subpage of one."""
    return any(page == one or page.startswith(_folder(one)) for one in pages)


def _folder(page: str) -> str:
    """Where a page's subpages are."""
    return page.removesuffix(".md") + "/"


def on_pages(space: Space, index: Index, pages: Sequence[str], today: date | None = None) -> Found:
    """What a device's own space has on these pages and their subpages. Standing rules, what's on policy pages, what no
    longer holds, and what looks like a secret stay out."""
    if not pages:
        return Found()
    now = (today or datetime.now().astimezone().date()).isoformat()
    with index.reading() as snapshot:
        titles = {path: title for path, title in snapshot.con.execute(PAGES).fetchall() if holds(pages, path)}
        rows = [row for row in (snapshot.con.execute(ON_PAGES, [list(titles)]).fetchall() if titles else []) if not (row[7] and row[7] < now)]
        claims = [
            Shared(claim, page, text, recorded, valid_from, valid_until, titles[page], tuple(section or ()), strength)
            for claim, page, section, text, strength, recorded, valid_from, valid_until, can_rule in rows
            if not (can_rule and claim_kind(page_kind(page), section or ()) == "policy")
        ]
        found = snapshot.con.execute(VERSIONS, [[claim.id for claim in claims]]).fetchall() if claims else []
    versions: dict[str, list[Shared]] = {}
    replaced: dict[str, list[str]] = {}
    was_on: dict[str, set[str]] = {}
    for claim, page, text, recorded, valid_from, valid_until, before, by in found:
        was_on.setdefault(claim, set()).update((page, *before))
        versions.setdefault(claim, []).append(Shared(claim, page, text, recorded, valid_from, valid_until))
        if by:
            replaced.setdefault(by, []).append(claim)
    clean = _without_secrets(space, claims)
    return Found(tuple(pages), clean, versions, replaced, was_on, len(claims) - len(clean), len(rows) - len(claims))


def titles(index: Index) -> dict[str, str]:
    """The title of each page that a device's own space could share, by its path."""
    with index.reading() as snapshot:
        return dict(snapshot.con.execute(PAGES).fetchall())


def gone(index: Index, pages: Iterable[str]) -> dict[str, list[str]]:
    """Which of these pages a device's own space has nothing on any more, each with the pages that what was on it is on now."""
    found = {}
    with index.reading() as snapshot:
        paths = [path for path, _ in snapshot.con.execute(PAGES).fetchall()]
        for page in pages:
            if not any(holds([page], path) for path in paths):
                found[page] = [went for (went,) in snapshot.con.execute(WENT, [page, _folder(page)]).fetchall()]
    return found


def known(index: Index, claims: Collection[str]) -> set[str]:
    """Which of these claims a space has now, or had."""
    with index.reading() as snapshot:
        return {claim for (claim,) in snapshot.con.execute("SELECT DISTINCT claim_id FROM fact_claim_version WHERE list_contains(?::VARCHAR[], claim_id)", [list(claims)]).fetchall()}


def _without_secrets(space: Space, claims: list[Shared]) -> list[Shared]:
    """The claims in which nothing, their page's title and headings included, looks like a secret by the space's rules."""
    if not claims:
        return []
    assert space.cache is not None
    rules, lines = space.secret_rules, list(dict.fromkeys(text for claim in claims for text in _said(claim)))
    found = {lines[hit.line - 1] for hit in secrets.scanner(space.cache, rules["rules"], rules["allow"]).scan("".join(f"{line}\n" for line in lines))}
    return [claim for claim in claims if found.isdisjoint(_said(claim))]


def _said(claim: Shared) -> tuple[str, ...]:
    return claim.text, claim.title, *claim.section


def redacted(text: str) -> str:
    """A line without the personal data that no shared space gets."""
    return personal.redact(text, [hit for hit in personal.find(text) if hit.kind in REDACTED])


def listed(claims: Iterable[Shared]) -> list[dict]:
    """The pages with these claims, as a shared space gets them: their paths, titles, and headings, and each claim's ID, text,
    strength, and dates."""
    pages: dict[str, dict] = {}
    places: dict[tuple[str, tuple[str, ...]], list[dict]] = {}
    for claim in claims:
        recorded, section = claim.recorded.isoformat(timespec="seconds"), tuple(map(redacted, claim.section))
        page = pages.setdefault(claim.page, {"path": claim.page, "title": redacted(claim.title), "changed": recorded, "sections": []})
        page["changed"] = max(page["changed"], recorded)
        if (claim.page, section) not in places:
            places[claim.page, section] = []
            page["sections"].append({"path": list(section), "claims": places[claim.page, section]})
        when = {name: value for name, value in (("from", claim.valid_from), ("until", claim.valid_until)) if value}
        places[claim.page, section].append({"id": claim.id, "text": redacted(claim.text), "strength": claim.strength, "recorded": recorded, **when})
    return list(pages.values())
