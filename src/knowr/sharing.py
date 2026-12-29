"""Shared spaces that fill themselves. A shared space is for the project it's named for, and what a device's own space says
on that project's page goes there as one source, whose versions follow the page."""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime

from knowr import __version__, secrets
from knowr.index import Index, local_time
from knowr.instance import Space
from knowr.intake import Item
from knowr.pages import claim_kind, page_kind

PRESET, LABEL, PATH = "sharing", "project-page", "project page"
"""Where a shared page says it came from. There's one for each device in a space."""
CLIENT = f"knowr sharing {__version__}"
ON_PAGE = """
SELECT v.claim_id, v.page, v.section, v.text, v.recorded_from, v.valid_from, v.valid_until, v.claim_id IN (SELECT claim_id FROM can_rule)
FROM current_claim v JOIN page p ON p.path = v.page
WHERE regexp_matches(v.page, '^pages/[^/]+/' || ? || '(\\.md$|/)') ORDER BY v.recorded_from, v.claim_id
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


def on_page(index: Index, project: str, today: date | None = None) -> list[Shared]:
    """The claims on a project's page and its subpages, in the order they were recorded. Standing rules, what's on policy
    pages, and what no longer holds stay out."""
    now = (today or datetime.now().astimezone().date()).isoformat()
    with index.reading() as snapshot:
        rows = snapshot.con.execute(ON_PAGE, [project]).fetchall()
    return [
        Shared(claim_id, page, text, local_time(recorded), valid_from, valid_until)
        for claim_id, page, section, text, recorded, valid_from, valid_until, can_rule in rows
        if page_kind(page) != "policy" and not (can_rule and claim_kind(page_kind(page), section) == "policy") and not (valid_until and valid_until < now)
    ]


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


def source(claims: Sequence[Shared]) -> Item:
    """The page as a source, or a record that nothing is on it any more."""
    origin = {"preset": PRESET, "label": LABEL, "path": PATH}
    if not claims:
        return Item("Nothing is on the project's page any more.\n", "text/plain", None, {**origin, "deleted": True})
    changed = max(claim.recorded for claim in claims).isoformat(timespec="seconds")
    return Item(written(claims), "text/markdown", None, {**origin, "modified_at": changed})
