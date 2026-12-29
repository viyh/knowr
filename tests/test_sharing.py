"""Shared spaces that fill themselves: what a device's own space says about a project goes to the shared space with the
project's name, and goes from it again."""

import pytest

from knowr import archive, changes, distill, erase, follow, intake, review
from knowr.callers import Caller
from tests.conftest import serving
from tests.test_operations import skip_rest

PROJECT = "kiln-app"
PAGE = "pages/reference/kiln-app.md"
CONES = "pages/reference/kiln-app/cones.md"
SQLITE = "The kiln app keeps glazes in SQLite."
POSTGRES = "The kiln app keeps glazes in Postgres."
RANGE = "The kiln app lists cones from 022 to 10."
FERNS = "The ferns by the door get water on Sundays."


class Sharing:
    """A knowr with a shared space for the kiln app, and laptop2, whose own space is here too."""

    def __init__(self, service):
        self.service = service
        self.owner = Caller(service.users.owner(), local=True)
        self.here = service.devices.here()
        self.laptop = service.devices.made(self.owner.user, "laptop2")
        service.devices.set_up(self.laptop.id, service.instance.create_space("laptop2").id)
        self.space = self.create(PROJECT)

    def create(self, name: str, team: bool = False):
        made = self.service.create_space(name, None, team, Caller(self.service.users.owner(), local=True), devices=["laptop2"])
        self.laptop = self.service.devices.get("laptop2")
        return made

    def own(self, device: str = "here"):
        return self.service.instance.space(self.service.devices.here().space if device == "here" else self.laptop.space)

    def tell(self, space, text: str, **more) -> str:
        return intake.tell(space, text, channel="cli", sent_by={"user_id": self.owner.user.id}, **more)["change"]

    def distill(self, space, change: str | None, *operations: dict) -> dict:
        index = self.service.index(space)
        self.service.refresh(space)
        sheet = distill.worksheet(index, self.service.worksheets, change)
        made = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": list(operations), "skipped": []}
        result = distill.submit(space, index, self.service.worksheets, sheet.id, skip_rest(sheet, made))
        self.service.refresh(space)
        assert result["status"] == "applied", result
        return result

    def learn(self, space, *texts: str, page: str = PAGE, section: str = "Setup", **more) -> list[str]:
        """Has a space know these, each as a claim on a page."""
        start = [] if (space.root / page).exists() else [{"op": "create_page", "page": page, "kind": page.split("/")[1], "title": "Kiln app", "sections": [section], "keywords": None}]
        change = self.tell(space, "".join(f"{text}\n" for text in texts), **more)
        return self.distill(space, change, *start, *(adds(text, line, page, section) for line, text in enumerate(texts, start=1)))["added"]

    def replace(self, space, claim: str, text: str) -> None:
        change = self.tell(space, f"{text}\n")
        self.distill(space, change, {"op": "replace_claim", "claim": claim, "text": text, "sources": [cite(1)], "reason": "It moved.", "valid_from": None})

    def drop(self, space, claim: str) -> None:
        archive.archive(space, claim, "owner")
        self.service.refresh(space)

    def share(self) -> None:
        self.service.share()

    def queued(self, space=None) -> list[dict]:
        """What waits to be distilled in the shared space, or another, with the change it's in."""
        repo = (space or self.space).repo
        return [{**source, "change": item.id} for item in changes.open_changes(repo) for source in review.detail(repo, item.id)["sources"]]

    def arrive(self, *operations: dict, space=None) -> list[str]:
        """Has a shared space distill the page that waits there, with a claim for each line unless told otherwise."""
        space = space or self.space
        [source] = self.queued(space)
        lines = [line.removeprefix("- ") for line in source["text"].splitlines()]
        return self.learn_from(space, source["change"], lines) if not operations else self.distill(space, source["change"], *operations)["added"]

    def learn_from(self, space, change: str, lines: list[str]) -> list[str]:
        start = [] if (space.root / PAGE).exists() else [{"op": "create_page", "page": PAGE, "kind": "reference", "title": "Kiln app", "sections": ["Setup"], "keywords": None}]
        return self.distill(space, change, *start, *(adds(text, line) for line, text in enumerate(lines, start=1)))["added"]

    def said(self, space=None) -> set[str]:
        with self.service.index(space or self.space).reading() as snapshot:
            return {text for (text,) in snapshot.con.execute("SELECT text FROM current_claim").fetchall()}

    def followed(self) -> dict | None:
        done = follow.withdraw(self.space, self.service.index(self.space))
        self.service.refresh(self.space)
        return done


def cite(line: int) -> dict:
    return {"source": "s1", "from": line, "to": line}


def adds(text: str, line: int, page: str = PAGE, section: str = "Setup") -> dict:
    return {"op": "add_claim", "page": page, "section": section, "text": text, "sources": [cite(line)], "valid_from": None, "valid_until": None}


@pytest.fixture
def sharing(instance):
    service = serving(instance)
    yield Sharing(service)
    service.close()


def texts(found: list[dict]) -> list[str]:
    return [source["text"] for source in found]


def test_a_projects_page_goes_to_its_space_and_nothing_else_does(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.learn(sharing.own(), RANGE, page=CONES)
    sharing.learn(sharing.own(), FERNS, page="pages/reference/ferns.md")
    sharing.learn(sharing.own(), "The other kiln app fires bricks.", page="pages/reference/kiln-app-2.md")
    sharing.learn(sharing.own("laptop2"), POSTGRES)
    sharing.share()
    found = {source["origin"].get("device"): source for source in sharing.queued()}
    assert {device: set(source["text"].splitlines()) for device, source in found.items()} == {None: {f"- {SQLITE}", f"- {RANGE}"}, sharing.laptop.id: {f"- {POSTGRES}"}}
    assert all((source["channel"], source["trust"], source["note"]) == ("share", "agent", None) for source in found.values())
    assert sharing.queued(sharing.own()) == [], "nothing comes back to where it's from"
    sharing.share()
    sharing.service._shared.clear()
    sharing.share()
    assert len(sharing.queued()) == 2, "what hasn't changed is sent once, also after a restart"


def test_a_change_is_a_new_version_of_the_same_source(sharing):
    [claim, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    [first] = sharing.queued()
    sharing.arrive()
    sharing.replace(sharing.own(), claim, POSTGRES)
    sharing.share()
    [second] = sharing.queued()
    assert (second["previous"], sorted(second["text"].splitlines())) == (first["path"], [f"- {POSTGRES}", f"- {RANGE}"])
    sharing.learn(sharing.own(), "The kiln app runs in Docker.")
    sharing.share()
    [third] = sharing.queued()
    assert third["previous"] == first["path"] and "Docker" in third["text"], "a version that still waits gives way to a newer one"


def test_what_a_device_no_longer_has_goes_from_the_space(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    sharing.arrive()
    assert sharing.followed() is None
    sharing.drop(sharing.own(), sqlite)
    sharing.share()
    assert sharing.followed() is None and sharing.said() == {SQLITE, RANGE}, "not before the new version is in"
    [source] = sharing.queued()
    sharing.distill(sharing.space, source["change"])
    done = sharing.followed()
    assert sharing.said() == {RANGE} and done["summary"] == "Removed 1 claim that no device shares any more"
    review.undo(sharing.space, done["change"], "owner", "Keep it.")
    sharing.service.refresh(sharing.space)
    assert sharing.followed() is None and sharing.said() == {SQLITE, RANGE}, "what a person brings back stays"


def test_a_claim_stays_while_anything_else_says_it(sharing):
    [mine] = sharing.learn(sharing.own(), SQLITE)
    [theirs] = sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.share()
    first, second = sharing.queued()
    [claim] = sharing.learn_from(sharing.space, first["change"], [SQLITE])
    sharing.distill(sharing.space, second["change"], {"op": "add_source", "claim": claim, "sources": [cite(1)]})
    sharing.drop(sharing.own(), mine)
    sharing.share()
    assert sharing.queued() == [] and sharing.followed() is None and sharing.said() == {SQLITE}, "the other device still says it"
    sharing.drop(sharing.own("laptop2"), theirs)
    sharing.share()
    assert sharing.followed()["removed"] == [claim] and sharing.said() == set()


def test_what_the_space_was_told_directly_stays(sharing):
    [claim] = sharing.learn(sharing.own(), SQLITE)
    [there] = sharing.learn(sharing.space, SQLITE)
    sharing.share()
    [source] = sharing.queued()
    sharing.distill(sharing.space, source["change"], {"op": "add_source", "claim": there, "sources": [cite(1)]})
    sharing.drop(sharing.own(), claim)
    sharing.share()
    assert sharing.followed() is None and sharing.said() == {SQLITE}


def test_a_page_that_ends_and_comes_back(sharing):
    sharing.share()
    assert sharing.queued() == [], "a project that a device knows nothing about sends nothing"
    [claim] = sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    sharing.arrive()
    sharing.drop(sharing.own(), claim)
    sharing.share()
    assert sharing.queued() == [] and sharing.followed()["removed"] and sharing.said() == set()
    archive.archive(sharing.own(), claim, "owner", back=True)
    sharing.service.refresh(sharing.own())
    sharing.share()
    assert texts(sharing.queued()) == [f"- {SQLITE}\n"]


def test_rules_and_what_no_longer_holds_stay(sharing):
    own = sharing.own()
    sharing.learn(own, "Fire the kiln app's tests before a push.", section="Rules", sets_rules=True)
    sharing.learn(own, "Never deploy the kiln app on a Friday.", page="pages/policy/kiln-app.md", section="Rules")
    change = sharing.tell(own, "The kiln app was called Oven until 2025, and has a new icon from 2026.\n")
    old = {**adds("The kiln app was called Oven.", 1), "valid_until": "2025-12-31"}
    new = {**adds("The kiln app has a new icon.", 1), "valid_from": "2026-01-01"}
    sharing.distill(own, change, old, new)
    sharing.share()
    assert texts(sharing.queued()) == ["- The kiln app has a new icon. (from 2026-01-01)\n"]


def test_nothing_shared_is_a_standing_rule(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    [source] = sharing.queued()
    sharing.distill(sharing.space, source["change"], {"op": "create_page", "page": PAGE, "kind": "reference", "title": "Kiln app", "sections": ["Rules"], "keywords": None}, adds(SQLITE, 1, section="Rules"))
    with sharing.service.index(sharing.space).reading() as snapshot:
        assert snapshot.con.execute("SELECT count(*) FROM can_rule").fetchone() == (0,)


def test_what_a_person_rejects_isnt_sent_again_until_it_changes(sharing):
    [claim] = sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    [source] = sharing.queued()
    review.reject(sharing.space, source["change"], "owner", "Not this.")
    sharing.service.refresh(sharing.space)
    for _ in range(2):
        sharing.share()
        sharing.service._shared.clear()
    assert sharing.queued() == []
    sharing.replace(sharing.own(), claim, POSTGRES)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {POSTGRES}\n"]


@pytest.mark.parametrize("change", ["ask only", "taken", "reader", "someone else", "team", "read-only"])
def test_when_nothing_is_shared(sharing, change):
    service, owner = sharing.service, sharing.owner.user.id
    here, project = sharing.here.id, sharing.space.id
    if change == "ask only":
        service.devices.give(here, {project: ("ask",)})
    elif change == "taken":
        service.devices.take(here, [project])
    elif change == "reader":
        service.users.give(owner, project, "reader")
    elif change == "someone else":
        service.users.add("sam", spaces={project: "reader"})
    elif change == "team":
        sharing.space = sharing.create("kiln-crew", team=True)
        service.devices.give(here, {sharing.space.id: ("ask", "tell")})
    sharing.learn(sharing.own(), SQLITE, page=f"pages/reference/{sharing.space.name}.md")
    if change == "read-only":
        service.set_read_only(True)
    sharing.share()
    assert sharing.queued() == []
    if change == "read-only":
        service.set_read_only(False)
        sharing.share()
        assert len(sharing.queued()) == 1


def test_a_users_own_space_gets_no_page(sharing):
    own = sharing.service.create_space("everywhere", None, False, sharing.owner, own=True)
    sharing.learn(sharing.own(), "Everywhere is a space.", page="pages/reference/everywhere.md")
    sharing.share()
    assert sharing.queued(own) == []


def test_secrets_stay_and_personal_data_is_redacted(sharing, fake):
    folder = sharing.space.root / ".knowr"
    (folder / "secrets.yaml").write_text("version: 0\nrules:\n  - name: Glaze code\n    id: lab.glaze\n    pattern: '(GLZ-[0-9]{6})'\n    min_entropy: 0\n    confidence: high\n    examples: ['GLZ-123456']\nallow: []\n")
    sharing.space.repo.commit_all("test: a secret rule")
    sharing.learn(sharing.own(), SQLITE, "The kiln app's test glaze is GLZ-204518.", "Write to pat@example.com about the kiln app.")
    sharing.space = sharing.service.instance.space(PROJECT)
    sharing.share()
    [source] = sharing.queued()
    assert set(source["text"].splitlines()) == {f"- {SQLITE}", "- Write to [redacted email address] about the kiln app."}


def test_a_renamed_space_is_for_the_project_with_that_name(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.learn(sharing.own(), "The wheel app logs throws.", page="pages/reference/wheel-app.md")
    sharing.share()
    sharing.arrive()
    sharing.space = sharing.service.rename_space(sharing.space, "wheel-app")
    sharing.share()
    [source] = sharing.queued()
    assert source["text"] == "- The wheel app logs throws.\n" and source["previous"]


def test_what_a_device_still_shares_is_erased_there_first(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    [source] = sharing.queued()
    sharing.arrive()
    with pytest.raises(review.ReviewError, match="still shares it"):
        erase.preview(sharing.space, source["path"])
