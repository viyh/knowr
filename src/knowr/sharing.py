"""What each device shares with each shared space: the pages that its user picked in the device's own space, and which of
their claims go there. The space gets them word for word, and follows them."""

import hashlib
import json
import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import cached_property, partial
from pathlib import Path

from knowr import personal, secrets
from knowr.index import Index
from knowr.instance import Space
from knowr.list_file import ListFile
from knowr.pages import claim_kind, page_kind
from knowr.words import plain

FILE = "sharing.yaml"
HEADER = "# The pages that each device shares with each shared space, how, and what was kept back. Manage it with knowr sharing.\n"
AUTOMATIC, ASK_FIRST, OFF = "automatic", "ask_first", "off"
MODES = {AUTOMATIC: "Automatic", ASK_FIRST: "Ask first", OFF: "Off"}
"""What happens to what a device learns about the pages it shares, and what each way is called."""
REDACTED = ("email", "phone")
"""The kinds of personal data that no shared space gets."""
MARKER = re.compile(r"\[(redacted [a-z ]+)\]")
"""What's in a line in place of personal data."""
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
SELECT v.claim_id, v.page, v.text, v.recorded_from, v.valid_from, v.valid_until, coalesce(v.moved_from, []), v.commit, CASE WHEN v.recorded_to IS NULL THEN v.replaced_by END
FROM fact_claim_version v JOIN line ON v.claim_id = line.id ORDER BY v.recorded_from, v.recorded_to NULLS LAST
"""
WENT = """
SELECT DISTINCT page FROM current_claim WHERE claim_id IN (SELECT claim_id FROM fact_claim_version WHERE len(list_filter(list_append(coalesce(moved_from, []), page), lambda one: one = ? OR starts_with(one, ?))) > 0) ORDER BY page
"""


class SharingError(Exception):
    """A change to what's shared that's refused, with its HTTP status and, when a person can confirm it, what it would do."""

    def __init__(self, status: int, message: str, confirm: list[str] | None = None):
        self.status, self.confirm = status, confirm
        super().__init__(message)


@dataclass(frozen=True)
class Got:
    """What a shared space got of a claim: the SHA-256 of its line, and the page, title, and headings that it's under there."""

    sha256: str
    page: str
    title: str
    section: tuple[str, ...] = ()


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
        return line(self.text, self.valid_from, self.valid_until)

    @cached_property
    def got(self) -> Got:
        """What the space gets of it."""
        return Got(line_sha256(self.line), redacted_path(self.page), redacted(self.title), tuple(map(redacted, self.section)))

    @property
    def sha256(self) -> str:
        """What tells whether it's as a person saw it: its line, and the page, title, and headings that it's under."""
        got = self.got
        return hashlib.sha256(json.dumps([got.sha256, got.page, got.title, got.section], ensure_ascii=False).encode()).hexdigest()


@dataclass(frozen=True)
class Version:
    """What a claim said for a while, the commit that it said it from, and the pages that it was on."""

    claim: Shared
    commit: str = ""
    pages: tuple[str, ...] = ()


@dataclass(frozen=True)
class Decided:
    """What was decided about a device and a space: the pages it shares there, what the space got of each claim that's
    shared, and the claims kept back, by their IDs. mode is what happens to what's learned later, or None for the default.
    moved has the path that each renamed page still has in the space, with the one it has now. term is the one that a
    linked knowr that keeps the space gave the device when the pages were picked. asked has those that the device
    asked for in its place since, one each time something was taken out, so a device that's restored from before that has
    another one. lost has the pages that were picked before the device couldn't share there for a while, until they're
    picked again or taken off."""

    mode: str | None = None
    pages: tuple[str, ...] = ()
    shared: Mapping[str, Got] = field(default_factory=dict)
    kept: frozenset[str] = frozenset()
    moved: Mapping[str, str] = field(default_factory=dict)
    term: str | None = None
    asked: tuple[str, ...] = ()
    lost: tuple[str, ...] = ()

    def has_term(self, term: str | None) -> bool:
        """Whether a term that a linked knowr gives is this device's, by what it was given or asked for."""
        return term in (self.term, *self.asked)

    def there(self, pages: Iterable[str]) -> list[str]:
        """The paths that these pages have, or still have, in the space."""
        pages = list(pages)
        return [redacted_path(page) for page in (*pages, *(before for before, now in self.moved.items() if holds(pages, now)))]

    def still(self) -> dict[str, Got]:
        """What the space got of the claims on pages that are still shared, without those that are kept back."""
        shared = self.there(self.pages)
        return {claim: got for claim, got in self.shared.items() if claim not in self.kept and holds(shared, got.page)}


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
    each, the oldest first, and of what it replaced, or what was merged into it, and which claims those are. The last
    version of one that was replaced is from when it was. secret and rules count the claims left out since something in them
    looks like a secret, and since they're standing rules. clean leaves those out of what was shared before, too."""

    pages: tuple[str, ...] = ()
    claims: list[Shared] = field(default_factory=list)
    versions: Mapping[str, list[Version]] = field(default_factory=dict)
    replaced: Mapping[str, list[str]] = field(default_factory=dict)
    secret: int = 0
    rules: int = 0
    clean: Callable[[list[Shared]], list[Shared]] = list

    def sorted(self, mode: str, decided: Decided) -> Sorted:
        """What happens to each claim. One that replaced a claim that was kept back is kept back as well, unless it's been
        shared since. One with something in it from a page that isn't shared waits, whatever the mode. While a change waits,
        the space keeps what was shared before it, where it was, unless that looks like a secret now. A page has its new
        title there once any claim is shared under it."""
        shared: dict[str, Shared] = {}
        waiting, kept = [], []
        titles = {claim.got.page: claim.got.title for claim in self.claims if mode == AUTOMATIC or (got := decided.shared.get(claim.id)) and (got.page, got.title) == (claim.got.page, claim.got.title)}
        decided = replace(decided, shared={claim: replace(got, title=titles.get(got.page, got.title)) for claim, got in decided.shared.items()})
        for claim in self.claims:
            if self._kept(claim.id, decided, set()):
                kept.append(claim)
            elif decided.shared.get(claim.id) == claim.got or (mode == AUTOMATIC and not self._from_elsewhere(claim.id, decided, set())):
                shared[claim.id] = claim
            else:
                before = [replace(one, strength=claim.strength) for one in self.clean(self._before(claim.id, decided, set()))]
                shared |= {one.id: one for one in before}
                if mode != OFF:
                    waiting.append((claim, before))
        return Sorted(list(shared.values()), waiting, kept)

    def _kept(self, claim: str, decided: Decided, seen: set[str]) -> bool:
        seen.add(claim)
        if claim in decided.kept:
            return True
        at = self._last_shared(claim, decided)
        if at == len(self.versions[claim]) - 1:
            return False
        return any(self._kept(one, decided, seen) for one in self._joined(claim, at) if one not in seen)

    def _from_elsewhere(self, claim: str, decided: Decided, seen: set[str]) -> bool:
        """Whether a claim, or one it replaced or that was merged into it, was on a page that isn't shared, going by what
        happened since it was last shared."""
        seen.add(claim)
        at = self._last_shared(claim, decided)
        if not all(holds(self.pages, page) for version in self.versions[claim][at + 1 :] for page in version.pages):
            return True
        return any(self._from_elsewhere(one, decided, seen) for one in self._joined(claim, at) if one not in seen)

    def _before(self, claim: str, decided: Decided, seen: set[str]) -> list[Shared]:
        """What was shared last of a claim, and of those it replaced or that were merged into it since, where they are in the
        space."""
        seen.add(claim)
        at = self._last_shared(claim, decided)
        found = []
        if at >= 0:
            got = decided.shared[claim]
            found = [replace(self.versions[claim][at].claim, page=got.page, title=got.title, section=got.section)]
        return found + [version for one in self._joined(claim, at) if one not in seen for version in self._before(one, decided, seen)]

    def _last_shared(self, claim: str, decided: Decided) -> int:
        """Which version of a claim was shared last, or -1 if none was."""
        got = decided.shared.get(claim)
        return max((at for at, version in enumerate(self.versions[claim]) if got and version.claim.got.sha256 == got.sha256), default=-1)

    def _joined(self, claim: str, at: int) -> list[str]:
        """The claims that a claim replaced, or that were merged into it, since this version of it."""
        joined = self.replaced.get(claim, [])
        if at < 0:
            return joined
        *_, version = held = self.versions[claim][: at + 1]
        ends, commits = {one: self.versions[one][-1] for one in joined}, {one.commit for one in held}
        return [one for one in joined if ends[one].commit not in commits and ends[one].claim.recorded >= version.claim.recorded]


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

    def set_mode(self, device: str, space: str, mode: str | None, ask: str | None = None) -> None:
        """Has what a device learns go to a space this way, or with None, as by default. ask is a term to ask for."""
        self._change(device, space, lambda held: _asking(replace(held, mode=mode), ask))

    def add(self, device: str, space: str, pages: Iterable[str], share: Iterable[Shared], keep: Collection[str], term: Callable[[], str | None] = lambda: None) -> None:
        """Shares pages with a space, with these claims on them, and keeps the others back. term says which one a linked
        knowr that keeps the space gives the device now. Pages picked for another one are lost first."""
        pages = tuple(pages)

        def added(held: Decided) -> Decided:
            if not held.has_term(now := term()):
                held = replace(_lost(held) if held.pages or held.asked else held, term=now)
            return _with(replace(held, pages=_topmost((*held.pages, *pages)), lost=tuple(page for page in held.lost if not holds(pages, page))), share, keep)

        self._change(device, space, added)

    def take(self, device: str, space: str, pages: Collection[str], ask: str | None = None) -> None:
        """Stops sharing pages with a space, or takes them off those to pick again. ask is a term to ask for."""
        self._change(device, space, lambda held: _asking(_following(replace(held, pages=tuple(page for page in held.pages if page not in pages), lost=tuple(page for page in held.lost if page not in pages))), ask))

    def moved(self, device: str, space: str, page: str, to: str) -> None:
        """Shares a page by the path that it has now."""
        self._change(device, space, lambda held: _following(replace(held, pages=tuple(dict.fromkeys(to if one == page else one for one in held.pages)), moved={**{before: to if now == page else now for before, now in held.moved.items()}, page: to})))

    def decide(self, device: str, space: str, share: Iterable[Shared], keep: Collection[str], ask: str | None = None) -> None:
        """Shares claims, and keeps others back, by their IDs. ask is a term to ask for."""
        self._change(device, space, lambda held: _asking(_with(held, share, keep), ask))

    def ask(self, device: str, space: str, term: str) -> None:
        """Has a device ask for another term, since it shares less by default."""
        self._change(device, space, lambda held: _asking(held, term))

    def given(self, device: str, space: str, term: str) -> None:
        """Notes that a linked knowr gave the device a term that it asked for."""

        def noted(held: Decided) -> Decided:
            if term not in held.asked:
                return held
            left = held.asked[held.asked.index(term) + 1 :]
            return replace(held, term=term if held.pages or left else None, asked=left)

        self._change(device, space, noted)

    def sent(self, device: str, space: str, claims: Iterable[Shared], seen: Decided) -> None:
        """Notes the claims that the space got, which leaves what was decided since seen as it is."""

        def noted(held: Decided) -> Decided:
            if not held.pages:
                return replace(held, shared={}, moved={})
            since = {claim: got for claim, got in held.shared.items() if seen.shared.get(claim) != got}
            return _following(replace(held, shared={**{claim.id: claim.got for claim in claims if claim.id not in held.kept}, **since}))

        self._change(device, space, noted)

    def lose(self, device: str, space: str) -> None:
        """Forgets the pages that a device shares with a space, which it can't now, until they're picked again. The mode
        and what's kept back stay."""
        self._change(device, space, _lost)

    def relocate(self, device: str, space: str, where: Callable[[Sequence[str]], list[str]]) -> None:
        """Has the pages to pick again be where what was on them is now, as where gives it, without those that are shared."""
        self._change(device, space, lambda held: replace(held, lost=tuple(page for page in where(held.lost) if not holds(held.pages, page))) if held.lost else held)

    def forget(self, device: str, space: str) -> None:
        """Drops all that was decided about a device and a space."""
        self._change(device, space, lambda _: Decided())

    def forget_claims(self, device: str, space: str, known: Callable[[Collection[str]], Collection[str]]) -> None:
        """Drops what was decided about claims that a device's own space has nothing of any more, going by those that known
        returns of the ones it's given."""
        decided = self.decided(device, space)
        claims = decided.kept.union(decided.shared)
        if claims and (gone := claims.difference(known(claims))):
            self._change(device, space, lambda held: replace(held, kept=held.kept - gone, shared={claim: got for claim, got in held.shared.items() if claim not in gone}))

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


def _asking(held: Decided, term: str | None) -> Decided:
    """What was decided, with another term to ask for, if a linked knowr gave one."""
    return replace(held, asked=(*held.asked, term)) if term and held.term else held


def _lost(held: Decided) -> Decided:
    """What's left of what was decided once a device can't share with a space."""
    return Decided(held.mode, kept=held.kept, lost=tuple(dict.fromkeys((*held.pages, *held.lost))))


def _following(held: Decided) -> Decided:
    """What was decided, with only the renamed pages that are still shared and still have a claim under their old path."""
    return replace(held, moved={before: now for before, now in held.moved.items() if holds(held.pages, now) and any(holds([redacted_path(before)], got.page) for got in held.shared.values())})


def _with(held: Decided, share: Iterable[Shared], keep: Collection[str]) -> Decided:
    given = {claim.id: claim.got for claim in share}
    shared = {claim: got for claim, got in {**held.shared, **given}.items() if claim not in keep}
    return replace(held, shared=shared, kept=held.kept.difference(given).union(keep))


def _decided(entry: dict) -> Decided:
    shared = {one["claim"]: Got(one["sha256"], one["page"], one["title"], tuple(one.get("section") or ())) for one in entry.get("shared") or () if "page" in one}
    return Decided(entry.get("mode"), tuple(entry.get("pages") or ()), shared, frozenset(entry.get("kept_back") or ()), {one["from"]: one["to"] for one in entry.get("moved") or ()}, entry.get("term"), tuple(entry.get("asked") or ()), tuple(entry.get("lost") or ()))


def _entry(device: str, space: str, decided: Decided) -> dict:
    shared = [{"claim": claim, "sha256": got.sha256, "page": got.page, "title": got.title, **({"section": list(got.section)} if got.section else {})} for claim, got in sorted(decided.shared.items())]
    found = {"device": device, "space": space, "mode": decided.mode, "pages": list(decided.pages), "shared": shared, "kept_back": sorted(decided.kept), "moved": [{"from": before, "to": now} for before, now in sorted(decided.moved.items())], "term": decided.term, "asked": list(decided.asked), "lost": list(decided.lost)}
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
    versions: dict[str, list[Version]] = {}
    replaced: dict[str, list[str]] = {}
    for claim, page, text, recorded, valid_from, valid_until, before, commit, by in found:
        versions.setdefault(claim, []).append(Version(Shared(claim, page, text, recorded, valid_from, valid_until), commit, (page, *before)))
        if by:
            replaced.setdefault(by, []).append(claim)
    clean = _without_secrets(space, claims)
    return Found(tuple(pages), clean, versions, replaced, len(claims) - len(clean), len(rows) - len(claims), partial(_without_secrets, space))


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


def now(index: Index, pages: Sequence[str]) -> list[str]:
    """The pages that what was on these is on now: themselves, those it went to, or none if it's all gone."""
    left = gone(index, pages)
    return list(dict.fromkeys(to for page in pages for to in left.get(page, [page])))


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


def line(text: str, valid_from: str | None, valid_until: str | None) -> str:
    """A claim's text and dates as a shared space gets them, and as a person sees them before."""
    when = ", ".join(f"{word} {day}" for word, day in (("from", valid_from), ("until", valid_until)) if day)
    return redacted(text) + (f" ({when})" if when else "")


def line_sha256(line: str) -> str:
    return hashlib.sha256(line.encode()).hexdigest()


def redacted(text: str) -> str:
    """A line without the personal data that no shared space gets, or what a terminal acts on."""
    return plain(personal.redact(text, [hit for hit in personal.find(text) if hit.kind in REDACTED]))


def redacted_path(path: str) -> str:
    """A page's path without that personal data."""
    return MARKER.sub(lambda marker: marker[1].replace(" ", "-"), redacted(path.removesuffix(".md"))) + ".md"


def without(pages: Iterable[dict], decided: Decided) -> list[dict]:
    """The pages that a shared space got, as listed() has them, without those that aren't shared any more and the claims
    that are kept back."""
    shared = decided.there(decided.pages)
    return only((page for page in pages if holds(shared, page["path"])), lambda claim: claim not in decided.kept)


def older(there: list[dict], version: list[dict]) -> list[dict]:
    """What a space keeps of the pages that a device shared, once that shares an older version of them: the older one, if
    all it does is take something out, or else what's there of each claim that's in both."""
    has, had = _each(there), _each(version)
    return version if all(has.get(claim) == one for claim, one in had.items()) else only(there, had.__contains__)


def _each(pages: Iterable[dict]) -> dict[str, tuple]:
    """Each claim on pages as listed() has them, with where it is, by its ID."""
    return {claim["id"]: (page["path"], page["title"], section["path"], claim) for page in pages for section in page["sections"] for claim in section["claims"]}


def only(pages: Iterable[dict], wanted: Callable[[str], bool]) -> list[dict]:
    """The pages with only the claims that are wanted, by their IDs."""
    found = [{**page, "sections": [{**section, "claims": claims} for section in page["sections"] if (claims := [claim for claim in section["claims"] if wanted(claim["id"])])]} for page in pages]
    return [page for page in found if page["sections"]]


def listed(claims: Iterable[Shared]) -> list[dict]:
    """The pages with these claims, as a shared space gets them: their paths, titles, and headings, and each claim's ID, text,
    strength, and dates."""
    pages: dict[str, dict] = {}
    places: dict[tuple[str, tuple[str, ...]], list[dict]] = {}
    for claim in claims:
        recorded, got = claim.recorded.isoformat(timespec="seconds"), claim.got
        page = pages.setdefault(got.page, {"path": got.page, "title": got.title, "changed": recorded, "sections": []})
        page["changed"] = max(page["changed"], recorded)
        if (got.page, got.section) not in places:
            places[got.page, got.section] = []
            page["sections"].append({"path": list(got.section), "claims": places[got.page, got.section]})
        when = {name: value for name, value in (("from", claim.valid_from), ("until", claim.valid_until)) if value}
        places[got.page, got.section].append({"id": claim.id, "text": redacted(claim.text), "strength": claim.strength, "recorded": recorded, **when})
    return list(pages.values())
