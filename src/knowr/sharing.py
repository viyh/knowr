"""Shared spaces that fill themselves. A shared space is for the project it's named for, and what a device's own space says
on that project's page goes there as one source, whose versions follow the page. How a device shares with a space says
whether that happens by itself, once its user says so, or not at all."""

import hashlib
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path

from knowr import __version__, files, secrets
from knowr.index import Index, local_time
from knowr.instance import Space
from knowr.intake import Item
from knowr.list_file import ListFile
from knowr.pages import claim_kind, page_kind

FILE = "sharing.yaml"
HEADER = "# How each device shares with each space, and what was shared and kept back. Manage it with knowr sharing.\n"
AUTOMATIC, ASK_FIRST, OFF = "automatic", "ask_first", "off"
MODES = {AUTOMATIC: "Automatic", ASK_FIRST: "Ask first", OFF: "Off"}
"""How a device shares with a space, and what each way is called."""
PRESET, LABEL, PATH, LINKED = "sharing", "project-page", "project page", "linked project page"
"""Where a shared page says it came from. There's one for each device in a space, and one from each device's own knowr."""
CLIENT = f"knowr sharing {__version__}"
ON_PAGE = """
SELECT v.claim_id, v.page, v.section, v.text, v.recorded_from, v.valid_from, v.valid_until, v.claim_id IN (SELECT claim_id FROM can_rule)
FROM current_claim v JOIN page p ON p.path = v.page
WHERE regexp_matches(v.page, '^pages/[^/]+/' || ? || '(\\.md$|/)') ORDER BY v.recorded_from, v.claim_id
"""
VERSIONS = """
WITH RECURSIVE line(id) AS (
    SELECT unnest(?::VARCHAR[]) UNION SELECT v.claim_id FROM fact_claim_version v JOIN line ON v.replaced_by = line.id WHERE v.recorded_to IS NULL
)
SELECT v.claim_id, v.page, v.text, v.recorded_from, v.valid_from, v.valid_until, CASE WHEN v.recorded_to IS NULL THEN v.replaced_by END
FROM fact_claim_version v JOIN line ON v.claim_id = line.id ORDER BY v.recorded_from, v.recorded_to NULLS LAST
"""


@dataclass(frozen=True)
class Shared:
    """A claim on a project's page, as another space gets it."""

    id: str
    page: str
    text: str
    recorded: datetime
    valid_from: str | None = None
    valid_until: str | None = None

    @property
    def line(self) -> str:
        when = ", ".join(f"{word} {day}" for word, day in (("from", self.valid_from), ("until", self.valid_until)) if day)
        return f"- {self.text}" + (f" ({when})" if when else "")

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.line.encode()).hexdigest()


@dataclass(frozen=True)
class Decided:
    """What was decided about the claims of a device's page for a space: the SHA-256 of each one that's shared, and those
    kept back, by their IDs. mode is how the device shares with the space, or None for the default. agreed is the name the
    space had when the device's user said yes to sharing by itself."""

    mode: str | None = None
    shared: Mapping[str, str] = field(default_factory=dict)
    kept: frozenset[str] = frozenset()
    agreed: str | None = None


@dataclass(frozen=True)
class Sorted:
    """A page's claims by what happens to them: those the space gets, those that wait for the device's user, each with
    what the space has in its place, and those kept back."""

    shared: list[Shared]
    waiting: list[tuple[Shared, list[Shared]]]
    kept: list[Shared]


@dataclass(frozen=True)
class Page:
    """What a device's own space says about a project: the claims on its page and its subpages, in the order they were
    recorded, every version of each, the oldest first, and of what it replaced, and which claims each one replaced."""

    claims: list[Shared]
    versions: Mapping[str, list[Shared]] = field(default_factory=dict)
    replaced: Mapping[str, list[str]] = field(default_factory=dict)

    def sorted(self, mode: str, decided: Decided) -> Sorted:
        """What happens to each claim. One that replaced a claim that was kept back is kept back as well, unless it's been
        shared since. While a change waits, the space keeps what was shared before it."""
        shared: dict[str, Shared] = {}
        waiting, kept = [], []
        for claim in self.claims:
            if self._kept(claim.id, decided, set()):
                kept.append(claim)
            elif mode == AUTOMATIC or decided.shared.get(claim.id) == claim.sha256:
                shared[claim.id] = claim
            elif mode == ASK_FIRST:
                before = self._before(claim.id, decided, set())
                waiting.append((claim, before))
                shared |= {one.id: one for one in before}
        return Sorted(sorted(shared.values(), key=lambda claim: (claim.recorded, claim.id)), waiting, kept)

    def _kept(self, claim: str, decided: Decided, seen: set[str]) -> bool:
        seen.add(claim)
        if claim in decided.kept:
            return True
        if claim in decided.shared and decided.shared[claim] == self.versions[claim][-1].sha256:
            return False
        return any(self._kept(one, decided, seen) for one in self.replaced.get(claim, ()) if one not in seen)

    def _before(self, claim: str, decided: Decided, seen: set[str]) -> list[Shared]:
        """What was shared last of a claim, or else of those it replaced."""
        seen.add(claim)
        if claim in decided.shared:
            return [version for version in self.versions[claim] if version.sha256 == decided.shared[claim]][:1]
        return [version for one in self.replaced.get(claim, ()) if one not in seen for version in self._before(one, decided, seen)]


class Sharing:
    """sharing.yaml: how each device shares with each space, by their IDs, and what was decided there. default says how
    one shares that nobody set. While the file can't be read, nothing is shared."""

    def __init__(self, root: Path, default: Callable[[], str]):
        self.default = default
        self._file = ListFile(root / FILE, "sharing", HEADER)

    def mode(self, device: str, space: str) -> str:
        try:
            return self.decided(device, space).mode or self.default()
        except files.FileError:
            return OFF

    def applies(self, device: str, space: str, name: str) -> str:
        """How a device shares with a space that has this name now. Until its user said yes to that, automatic asks first."""
        mode = self.mode(device, space)
        return ASK_FIRST if mode == AUTOMATIC and self.decided(device, space).agreed != name else mode

    def decided(self, device: str, space: str) -> Decided:
        return next((_decided(entry) for entry in self._file.read() if (entry["device"], entry["space"]) == (device, space)), Decided())

    def set_mode(self, device: str, space: str, mode: str | None) -> None:
        """Has a device share with a space this way, or with None, as by default."""
        self._change(device, space, lambda held: replace(held, mode=mode))

    def agree(self, device: str, space: str, name: str) -> None:
        """Notes that the device's user said yes to sharing by itself with a space of this name."""
        self._change(device, space, lambda held: replace(held, agreed=name))

    def share(self, device: str, space: str, claims: Mapping[str, str]) -> None:
        """Shares claims, by their IDs, each with its SHA-256."""
        self._change(device, space, lambda held: replace(held, shared={**held.shared, **claims}, kept=held.kept.difference(claims)))

    def keep(self, device: str, space: str, claims: Collection[str]) -> None:
        """Keeps claims back."""
        self._change(device, space, lambda held: replace(held, shared={claim: sha256 for claim, sha256 in held.shared.items() if claim not in claims}, kept=held.kept.union(claims)))

    def sent(self, device: str, space: str, claims: Iterable[Shared], seen: Decided) -> None:
        """Notes the claims that the space got, which leaves what was decided since seen as it is."""

        def noted(held: Decided) -> Decided:
            since = {claim: sha256 for claim, sha256 in held.shared.items() if seen.shared.get(claim) != sha256}
            got = {claim.id: claim.sha256 for claim in claims if claim.id not in held.kept}
            return replace(held, shared={**got, **since})

        self._change(device, space, noted)

    def forget(self, device: str, known: Callable[[Collection[str]], Collection[str]] | None) -> None:
        """Drops what was decided about claims that a device's own space has nothing of any more, going by those that known
        returns of the ones it's given. Without known, the device is gone, and so is all about it."""
        for entry in self._file.read():
            if entry["device"] != device:
                continue
            held = _decided(entry)
            named = {*held.shared, *held.kept}
            if known is None:
                self._change(device, entry["space"], lambda _: Decided())
            elif named and (gone := named.difference(known(named))):
                self._change(device, entry["space"], lambda held, gone=gone: replace(held, shared={claim: sha256 for claim, sha256 in held.shared.items() if claim not in gone}, kept=held.kept - gone))

    def devices(self) -> set[str]:
        """The devices that something was decided for."""
        return {entry["device"] for entry in self._file.read()}

    def _change(self, device: str, space: str, change: Callable[[Decided], Decided]) -> None:
        held = self.decided(device, space)
        if change(held) == held:
            return
        with self._file.changing() as entries:
            at = next((at for at, entry in enumerate(entries) if (entry["device"], entry["space"]) == (device, space)), len(entries))
            changed = change(_decided(entries[at]) if at < len(entries) else Decided())
            entries[at : at + 1] = [_entry(device, space, changed)] if changed != Decided() else []


def _decided(entry: dict) -> Decided:
    return Decided(entry.get("mode"), {one["claim"]: one["sha256"] for one in entry.get("shared") or ()}, frozenset(entry.get("kept_back") or ()), entry.get("agreed"))


def _entry(device: str, space: str, decided: Decided) -> dict:
    found = {"device": device, "space": space, "mode": decided.mode, "agreed": decided.agreed, "shared": [{"claim": claim, "sha256": sha256} for claim, sha256 in sorted(decided.shared.items())], "kept_back": sorted(decided.kept)}
    return {name: value for name, value in found.items() if value}


def check(root: Path) -> None:
    """Reads sharing.yaml, which raises if it isn't as it should be."""
    ListFile(root / FILE, "sharing", HEADER).read()


def on_page(index: Index, project: str, today: date | None = None) -> Page:
    """What a space says about a project. Standing rules, what's on policy pages, and what no longer holds stay out."""
    now = (today or datetime.now().astimezone().date()).isoformat()
    with index.reading() as snapshot:
        rows = snapshot.con.execute(ON_PAGE, [project]).fetchall()
        claims = [
            Shared(claim, page, text, local_time(recorded), valid_from, valid_until)
            for claim, page, section, text, recorded, valid_from, valid_until, can_rule in rows
            if page_kind(page) != "policy" and not (can_rule and claim_kind(page_kind(page), section) == "policy") and not (valid_until and valid_until < now)
        ]
        found = snapshot.con.execute(VERSIONS, [[claim.id for claim in claims]]).fetchall() if claims else []
    versions: dict[str, list[Shared]] = {}
    replaced: dict[str, list[str]] = {}
    for claim, page, text, recorded, valid_from, valid_until, by in found:
        versions.setdefault(claim, []).append(Shared(claim, page, text, local_time(recorded), valid_from, valid_until))
        if by:
            replaced.setdefault(by, []).append(claim)
    return Page(claims, versions, replaced)


def known(index: Index, claims: Collection[str]) -> set[str]:
    """Which of these claims a space has now, or had."""
    with index.reading() as snapshot:
        return {claim for (claim,) in snapshot.con.execute("SELECT DISTINCT claim_id FROM fact_claim_version WHERE list_contains(?::VARCHAR[], claim_id)", [list(claims)]).fetchall()}


def without_secrets(space: Space, claims: Sequence[Shared]) -> list[Shared]:
    """The claims in which nothing looks like a secret by the rules of the space they go to."""
    if not claims:
        return []
    assert space.cache is not None
    rules = space.secret_rules
    found = {hit.line for hit in secrets.scanner(space.cache, rules["rules"], rules["allow"]).scan(written(claims))}
    return [claim for number, claim in enumerate(claims, start=1) if number not in found]


def written(claims: Iterable[Shared]) -> str:
    """The claims as a source says them, one on each line."""
    return "".join(f"{claim.line}\n" for claim in claims)


def changed(claims: Iterable[Shared]) -> str | None:
    """When the newest of these claims was recorded, if there are any."""
    newest = max((claim.recorded for claim in claims), default=None)
    return newest and newest.isoformat(timespec="seconds")


def source(text: str, modified: str | None, **origin: str) -> Item:
    """What a page says as a source, or with no text, a record that nothing is on it any more. origin has what else to say
    about where it came from."""
    origin = {"preset": PRESET, "label": LABEL, "path": PATH, **origin}
    if not text:
        return Item("Nothing is on the project's page any more.\n", "text/plain", None, {**origin, "deleted": True})
    return Item(text, "text/markdown", None, {**origin, "modified_at": modified})
