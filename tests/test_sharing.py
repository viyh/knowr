"""Shared spaces that fill themselves: what a device's own space says about a project goes to the shared space with the
project's name, and goes from it again."""

import re

import pytest

from knowr import archive, changes, distill, erase, follow, intake, review
from knowr.callers import Caller
from knowr.service import ApiError
from knowr.settings import SettingsError
from knowr.sharing import Page, Shared
from tests.conftest import serving
from tests.test_index import commit
from tests.test_operations import skip_rest

PROJECT = "kiln-app"
PAGE = "pages/reference/kiln-app.md"
WHEEL = "pages/reference/wheel-app.md"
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
        self.laptop = service.devices.made(self.owner.user, "laptop2")
        service.devices.set_up(self.laptop.id, service.instance.create_space("laptop2").id)
        self.space = self.create(PROJECT)

    @property
    def here(self):
        return self.service.devices.here()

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

    def replace(self, space, claim: str, text: str) -> list[str]:
        change = self.tell(space, f"{text}\n")
        return self.distill(space, change, {"op": "replace_claim", "claim": claim, "text": text, "sources": [cite(1)], "reason": "It moved.", "valid_from": None})["added"]

    def drop(self, space, claim: str) -> None:
        archive.archive(space, claim, "owner")
        self.service.refresh(space)

    def share(self) -> None:
        self.service.share()

    def mode(self, mode: str) -> None:
        """Sets how knowr's own device shares with the space."""
        self.service.set_sharing(self.here, self.space.id, mode, True)

    def state(self) -> dict:
        return next(one for one in self.service.sharing_with(self.owner.user)["sharing"] if one["here"])

    def approve(self, *claims: str) -> None:
        there = {claim["claim"]: claim["sha256"] for claim in self.state()["waiting"] + self.state()["kept_back"]}
        self.service.decide_sharing(self.here, self.space.id, {claim: there[claim] for claim in claims}, [])

    def keep(self, *claims: str) -> None:
        self.service.decide_sharing(self.here, self.space.id, {}, claims)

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

    def agent(self, every_space=("ask", "tell"), **spaces) -> Caller:
        """An agent on the device that knowr runs on."""
        user = self.service.users.owner()
        client, _ = self.service.add_client("codex", "agent", user, spaces, every_space)
        return Caller(user, client, device=self.service.devices.of(client.id))

    def finds(self, caller: Caller, query: str, which: str = "_", **more) -> list[tuple[str, str]]:
        """The space and text of each thing that a caller's question finds."""
        answer = self.service.ask(self.service.asked(which, caller), query, None, False, None, device=caller.device, **more)
        names = self.service.instance.spaces() | {copy.index.space.id: copy.index.space.name for copy in self.service.links.copies()}
        return [(names[item.space], item.text.removeprefix("- ")) for item in answer.shown]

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
    sharing.space = sharing.service.rename_space(sharing.space, "wheel-app", True, sharing.owner.user)
    sharing.share()
    [source] = sharing.queued()
    assert source["text"] == "- The wheel app logs throws.\n" and source["previous"]


def test_what_a_device_still_shares_is_erased_there_first(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    [source] = sharing.queued()
    sharing.arrive()
    with pytest.raises(review.ReviewError, match="still shares it"):
        erase.preview(sharing.space, source["path"], sharing.service.not_shared_now(sharing.space))


@pytest.mark.parametrize("stops", ["off", "ask", "removed"])
def test_what_a_device_doesnt_share_any_more_can_be_erased(sharing, stops):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.share()
    [source] = sharing.queued()
    sharing.arrive()
    if stops == "off":
        sharing.service.set_sharing(sharing.laptop, PROJECT, "off", True)
    elif stops == "ask":
        sharing.service.devices.give(sharing.laptop.id, {sharing.space.id: ("ask",)})
    else:
        sharing.service.devices.remove(sharing.laptop.id)
    over = sharing.service.not_shared_now(sharing.space)
    shown = erase.preview(sharing.space, source["path"], over)
    sharing.service.erase(sharing.space, source["path"], shown["key"], "owner")
    sharing.share()
    assert sharing.said() == set() and sharing.queued() == [] and SQLITE not in sharing.space.repo.run("log", "-p", "--all")


# How a device shares: by itself, once its user says so, or not at all


def waits(found: dict) -> dict[str, list[str]]:
    """What waits, with what the space has in place of each."""
    return {claim["text"]: claim["before"] for claim in found["waiting"]}


def test_with_ask_first_a_claim_waits_until_its_user_shares_it(sharing):
    sharing.mode("ask_first")
    [sqlite, cones] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    assert sharing.queued() == [] and waits(sharing.state()) == {SQLITE: [], RANGE: []}
    sharing.approve(sqlite)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {SQLITE}\n"]
    assert waits(sharing.state()) == {RANGE: []} and len(sharing.state()["shared"]) == 1
    sharing.approve(cones)
    sharing.share()
    assert set(sharing.queued()[0]["text"].splitlines()) == {f"- {SQLITE}", f"- {RANGE}"} and sharing.state()["waiting"] == []


def test_while_a_change_waits_the_space_keeps_what_was_shared(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    sharing.arrive()
    sharing.mode("ask_first")
    assert sharing.state()["waiting"] == [], "what's shared already isn't asked about"
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    [files] = sharing.replace(sharing.own(), postgres, "The kiln app keeps glazes in files.")
    sharing.share()
    assert sharing.queued() == [] and waits(sharing.state()) == {"The kiln app keeps glazes in files.": [SQLITE]}
    sharing.approve(files)
    sharing.share()
    assert set(sharing.queued()[0]["text"].splitlines()) == {"- The kiln app keeps glazes in files.", f"- {RANGE}"}


def test_what_goes_from_the_device_doesnt_wait(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    sharing.arrive()
    sharing.mode("ask_first")
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.share()
    sharing.drop(sharing.own(), postgres)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {RANGE}\n"]


@pytest.mark.parametrize("mode", ["automatic", "ask_first"])
def test_what_replaces_a_claim_that_was_kept_back_is_kept_back(sharing, mode):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    sharing.mode(mode)
    sharing.keep(sqlite)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {RANGE}\n"], "one that was shared goes"
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {RANGE}\n"] and [claim["claim"] for claim in sharing.state()["kept_back"]] == [postgres]
    sharing.approve(postgres)
    sharing.share()
    assert set(sharing.queued()[0]["text"].splitlines()) == {f"- {POSTGRES}", f"- {RANGE}"}


def test_what_a_merge_takes_from_a_claim_that_was_kept_back_is_kept_back(sharing):
    [sqlite, cones] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.keep(sqlite)
    sharing.share()
    page = sharing.service.on_page(sharing.here, sharing.space)
    merged = Shared(cones, PAGE, f"{RANGE} It keeps glazes in SQLite.", page.claims[0].recorded)
    after = Page([merged], {**page.versions, cones: [*page.versions[cones], merged]}, {cones: [sqlite]})
    found = after.sorted("automatic", sharing.service.sharing.decided(sharing.here.id, sharing.space.id))
    assert (found.shared, found.kept) == ([], [merged])


def test_off_sends_nothing_more(sharing):
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    sharing.arrive()
    sharing.mode("off")
    sharing.drop(sharing.own(), sqlite)
    sharing.learn(sharing.own(), RANGE)
    sharing.share()
    assert sharing.queued() == [] and sharing.state()["waiting"] == []
    sharing.mode("ask_first")
    assert waits(sharing.state()) == {RANGE: []}
    sharing.share()
    sharing.followed()
    assert sharing.said() == set(), "what went in the meantime goes then"


def test_more_is_shared_by_itself_only_once_its_confirmed(sharing):
    sharing.mode("ask_first")
    sharing.learn(sharing.own(), SQLITE, RANGE)
    with pytest.raises(SettingsError) as refused:
        sharing.service.set_sharing(sharing.here, PROJECT, "automatic", False)
    assert "2 claims" in refused.value.confirm[0] and sharing.state()["mode"] == "ask_first"
    sharing.mode("automatic")
    sharing.share()
    assert len(sharing.queued()) == 1


def test_a_new_space_says_what_its_devices_would_share(sharing):
    sharing.learn(sharing.own(), "The wheel app counts turns.", page="pages/reference/wheel-app.md")
    sharing.learn(sharing.own("laptop2"), "The wheel app logs its speed.", page="pages/reference/wheel-app.md")
    make = lambda confirmed: sharing.service.create_space("wheel-app", None, False, sharing.owner, devices=["laptop2"], confirmed=confirmed)
    with pytest.raises(SettingsError) as refused:
        make(False)
    assert [line for line in refused.value.confirm if line.startswith("- ")] == ["- The wheel app logs its speed.", "- The wheel app counts turns."]
    assert "wheel-app" not in sharing.service.instance.spaces().values()
    space = make(True)
    sharing.share()
    assert len(sharing.queued(space)) == 2


def test_a_new_space_needs_no_yes_when_nothing_would_be_shared_by_itself(sharing):
    sharing.create("glaze-app")
    sharing.learn(sharing.own(), "The wheel app counts turns.", page="pages/reference/wheel-app.md")
    sharing.create("wheel-team", team=True)
    sharing.service.instance.config_file.write_text("version: 0\nsharing:\n  mode: ask_first\n")
    sharing.create("wheel-app")


def test_a_space_that_a_device_gets_or_whose_name_changes_says_what_would_be_shared(sharing):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.service.change_device(sharing.laptop, {PROJECT: ["ask"]})
    laptop = sharing.service.devices.get("laptop2")
    with pytest.raises(SettingsError) as refused:
        sharing.service.change_device(laptop, {PROJECT: None}, by=sharing.owner.user)
    assert refused.value.confirm[1:] == [f"- {SQLITE}"] and sharing.service.devices.get("laptop2").spaces[sharing.space.id] == ("ask",)
    sharing.service.change_device(laptop, {PROJECT: None}, confirmed=True)
    sharing.learn(sharing.own("laptop2"), "The wheel app logs its speed.", page="pages/reference/wheel-app.md")
    with pytest.raises(SettingsError) as refused:
        sharing.service.rename_space(sharing.space, "wheel-app", by=sharing.owner.user)
    assert refused.value.confirm[1:] == ["- The wheel app logs its speed."] and sharing.service.instance.spaces()[sharing.space.id] == PROJECT


def test_only_a_devices_own_user_can_say_yes_for_it(sharing):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.create("wheel-app")
    sharing.service.change_device(sharing.laptop, {"wheel-app": ["ask"]})
    other = sharing.service.users.add("robin", admin=True)
    sharing.learn(sharing.own("laptop2"), "The wheel app logs throws.", page=WHEEL)
    made = sharing.service.create_space("glaze-app", None, False, sharing.owner)
    sharing.service.change_device(sharing.service.devices.get("laptop2"), {"glaze-app": None}, by=other)
    sharing.learn(sharing.own("laptop2"), "The glaze app mixes glazes.", page="pages/reference/glaze-app.md")
    sharing.share()
    [row] = [one for one in sharing.service.sharing_with(sharing.owner.user)["sharing"] if one["device_id"] == sharing.laptop.id and one["space_id"] == made.id]
    assert sharing.queued(made) == [] and row["asks_once"] and list(waits(row)) == ["The glaze app mixes glazes."]


# One yes for a space and its name, before anything goes by itself


def test_a_device_that_can_tell_a_space_already_asks_once(sharing):
    """As for a space whose devices could tell it before anyone was asked."""
    (sharing.service.instance.root / "sharing.yaml").unlink()
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    assert sharing.queued() == [] and sharing.state()["asks_once"] and set(waits(sharing.state())) == {SQLITE, RANGE}
    sharing.approve(sqlite)
    sharing.share()
    assert texts(sharing.queued()) == [f"- {SQLITE}\n"] and sharing.state()["asks_once"], "one that still waits isn't a yes"
    sharing.approve(*(claim["claim"] for claim in sharing.state()["waiting"]))
    assert not sharing.state()["asks_once"]
    sharing.learn(sharing.own(), "The kiln app sends a message when a firing ends.")
    sharing.share()
    assert "sends a message" in texts(sharing.queued())[0]


def test_keeping_everything_back_isnt_a_yes(sharing):
    (sharing.service.instance.root / "sharing.yaml").unlink()
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.keep(sqlite)
    sharing.learn(sharing.own(), RANGE)
    sharing.share()
    assert sharing.queued() == [] and list(waits(sharing.state())) == [RANGE]


def test_setting_automatic_for_the_space_is_the_yes(sharing):
    (sharing.service.instance.root / "sharing.yaml").unlink()
    sharing.learn(sharing.own(), SQLITE)
    with pytest.raises(SettingsError) as refused:
        sharing.service.set_sharing(sharing.here, PROJECT, "automatic", False)
    assert refused.value.confirm[1:] == [f"- {SQLITE}"]
    sharing.share()
    assert sharing.queued() == []
    sharing.mode("automatic")
    sharing.share()
    assert len(sharing.queued()) == 1


def test_a_name_that_someone_else_gives_a_space_asks_again(sharing):
    sharing.learn(sharing.own(), "The wheel app logs throws.", page=WHEEL)
    sharing.mode("automatic")
    other = sharing.service.users.add("robin", admin=True)
    sharing.space = sharing.service.rename_space(sharing.space, "wheel-app", by=other)
    sharing.share()
    assert sharing.queued() == [] and sharing.state()["asks_once"] and list(waits(sharing.state())) == ["The wheel app logs throws."]


@pytest.mark.parametrize("starts", ["a role that can tell", "nobody else with a role"])
def test_a_device_whose_user_could_not_share_asks_once_when_they_can(sharing, starts):
    service, owner = sharing.service, sharing.owner.user.id
    made = service.create_space("wheel-app", None, False, sharing.owner)
    service.devices.take(sharing.here.id, [made.id])
    (service.instance.root / "sharing.yaml").unlink()
    if starts == "a role that can tell":
        service.users.give(owner, made.id, "reader")
        service.devices.give(sharing.here.id, {made.id: ("ask", "tell")})
    else:
        other = service.users.add("sam", spaces={made.id: "reader"})
        service.change_device(sharing.here, {"wheel-app": None}, by=sharing.owner.user)
    sharing.learn(sharing.own(), "The wheel app logs throws.", page=WHEEL)
    sharing.share()
    assert sharing.queued(made) == []
    if starts == "a role that can tell":
        service.users.give(owner, made.id, "manager")
    else:
        service.users.remove(other.id)
    sharing.share()
    [row] = [one for one in service.sharing_with(service.users.owner())["sharing"] if one["space_id"] == made.id]
    assert sharing.queued(made) == [] and row["asks_once"] and list(waits(row)) == ["The wheel app logs throws."]


def test_a_space_set_to_ask_first_before_the_first_round_has_all_of_it_waiting(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.mode("ask_first")
    sharing.share()
    assert sharing.queued() == [] and waits(sharing.state()) == {SQLITE: []}


def test_the_default_applies_where_nothing_else_is_set(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.learn(sharing.own("laptop2"), RANGE)
    sharing.service.instance.config_file.write_text("version: 0\nsharing:\n  mode: off\n")
    sharing.mode("automatic")
    sharing.share()
    assert texts(sharing.queued()) == [f"- {SQLITE}\n"]
    sharing.service.set_sharing(sharing.here, PROJECT, None, True)
    assert (sharing.state()["mode"], sharing.state()["set"]) == ("off", False)


@pytest.mark.parametrize("broken", ["sharing.yaml", "config.yaml"])
def test_nothing_is_shared_while_a_file_that_says_how_cant_be_read(sharing, broken):
    sharing.learn(sharing.own(), SQLITE)
    (sharing.service.instance.root / broken).write_text("version: 0\nsharing: nonsense\n")
    sharing.share()
    assert sharing.queued() == []
    assert sharing.service.devices.here().gets()[sharing.space.id] == ("ask",)


def test_only_what_the_person_saw_is_shared(sharing):
    sharing.mode("ask_first")
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    with pytest.raises(ApiError, match="changed since you looked"):
        sharing.service.decide_sharing(sharing.here, PROJECT, {sqlite: "0" * 64}, [])
    with pytest.raises(ApiError, match="has no claim"):
        sharing.service.decide_sharing(sharing.here, PROJECT, {}, ["k000000"])


def test_nothing_is_kept_about_claims_and_devices_that_are_gone(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.learn(sharing.own("laptop2"), POSTGRES)
    sharing.keep(sqlite)
    sharing.share()
    kept = lambda: (sharing.service.instance.root / "sharing.yaml").read_text()
    assert sqlite in kept() and sharing.laptop.id in kept()
    sharing.service.sharing.forget(sharing.here.id, lambda claims: set(claims) - {sqlite})
    assert sqlite not in kept()
    sharing.service.remove_device(sharing.laptop)
    sharing.share()
    assert sharing.laptop.id not in kept()


@pytest.mark.parametrize("mode", ["ask_first", "off"])
def test_clients_can_only_ask_a_space_that_their_device_doesnt_share_with_by_itself(served, mode):
    space = f"kiln-{mode.replace('_', '-')}"
    assert served.cli("space", "create", space).returncode == 0
    agent = served.client(space + "-agent", "write", space, "me")
    assert served.cli("sharing", "set", mode, "--space", space).returncode == 0
    told = served.http("POST", f"/v0/s/{space}/tell", {"source": f"Glazes are kept in {mode}.", "note": "From the README."}, token=agent)
    assert told.status == 200 and told.body["kept_in"].startswith("me, this device's own space")
    [queued] = [source for change in served.local("GET", "/v0/admin/s/me/changes").body["changes"] for source in served.local("GET", f"/v0/admin/s/me/changes/{change['change']}").body["sources"] if mode in source["text"]]
    assert queued["note"] == f"About the project {space}. From the README."
    assert served.local("GET", f"/v0/admin/s/{space}/changes").body["changes"] == []
    refused = served.http("POST", f"/v0/s/{space}/distill", {}, token=agent)
    assert refused.status == 403 and "doesn't share" in refused.body["error"]
    assert served.http("POST", f"/v0/s/{space}/ask", {"query": "glazes"}, token=agent).status == 200
    assert served.local("POST", f"/v0/admin/s/{space}/tell", {"source": "A person tells it."}).status == 200
    assert served.http("GET", "/v0/admin/sharing", token=agent).status == 404 and served.local("POST", "/v0/admin/sharing", {"space": space, "mode": "automatic"}, headers={"Authorization": f"Bearer {agent}"}).status == 403


def test_an_agent_that_cant_tell_its_devices_own_space_hears_why(served):
    assert served.cli("space", "create", "kiln-sheds").returncode == 0
    agent = served.client("kiln-sheds-agent", "write", "kiln-sheds")
    assert served.cli("sharing", "set", "off", "--space", "kiln-sheds").returncode == 0
    told = served.http("POST", "/v0/s/kiln-sheds/tell", {"source": "The sheds are dry."}, token=agent)
    assert told.status == 403 and "goes in the device's own space first" in told.body["error"] and "named 'device'" not in told.body["error"]


def test_the_command_shows_and_changes_how_devices_share(served):
    served.cli("space", "create", "wheel-app")
    assert "Where you set nothing else: Automatic." in served.cli("sharing").stdout
    assert re.search(r"^wheel-app +\S+.* Automatic \(default\) +0 +0 +0$", served.cli("sharing").stdout, re.M)
    assert "Ask first" in served.cli("sharing", "set", "ask_first").stdout
    assert re.search(r"^wheel-app .* Ask first \(default\)", served.cli("sharing").stdout, re.M)
    refused = served.cli("sharing", "set", "automatic")
    assert refused.returncode != 0 and "without asking you" in refused.stdout
    assert served.cli("sharing", "set", "automatic", "--yes").returncode == 0
    assert "Off" in served.cli("sharing", "set", "off", "--space", "wheel-app").stdout
    assert "Automatic" in served.cli("sharing", "set", "default", "--space", "wheel-app").stdout
    assert "Nothing waits" in served.cli("sharing", "approve", "wheel-app").stdout
    assert "has no claim" in served.cli("sharing", "keep", "wheel-app", "k000000").stderr


def test_a_search_leaves_out_what_the_device_shared_itself(sharing):
    agent, own = sharing.agent(), sharing.own().name
    sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    assert sharing.finds(agent, "kiln glazes SQLite") == [(own, SQLITE)], "while its page waits"
    sharing.arrive()
    assert sharing.finds(agent, "kiln glazes SQLite") == [(own, SQLITE)]
    assert sharing.finds(agent, "kiln glazes SQLite", min_terms=2) == [(own, SQLITE)]
    assert sharing.finds(agent, "kiln glazes SQLite", PROJECT) == [(PROJECT, SQLITE)], "the space has it when it's named"


def test_a_search_finds_what_another_device_shared(sharing):
    agent = sharing.agent()
    sharing.learn(sharing.own("laptop2"), RANGE)
    sharing.share()
    assert (PROJECT, RANGE) in sharing.finds(agent, "kiln cones")
    sharing.arrive()
    assert sharing.finds(agent, "kiln cones") == [(PROJECT, RANGE)]


def test_a_search_finds_a_shared_claim_that_has_another_source_or_that_a_person_wrote_over(sharing):
    agent = sharing.agent()
    sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.share()
    sharing.arrive()
    with sharing.service.index(sharing.space).reading() as snapshot:
        [(sqlite,)] = snapshot.con.execute("SELECT claim_id FROM current_claim WHERE text = ?", [SQLITE]).fetchall()
    change = sharing.tell(sharing.space, f"{SQLITE}\n")
    sharing.distill(sharing.space, change, {"op": "add_source", "claim": sqlite, "sources": [cite(1)]})
    page = (sharing.space.root / PAGE).read_text()
    commit(sharing.space, {PAGE: page.replace(RANGE, "The kiln app lists cones from 022 to 12.")}, day="2030-01-01")
    sharing.service.refresh(sharing.space)
    found = sharing.finds(agent, "kiln app")
    assert (PROJECT, SQLITE) in found and (PROJECT, "The kiln app lists cones from 022 to 12.") in found


def test_an_agent_that_cant_ask_its_devices_own_space_finds_what_the_shared_one_has(sharing):
    agent = sharing.agent(**{sharing.own().id: ()})
    sharing.learn(sharing.own(), SQLITE)
    sharing.share()
    sharing.arrive()
    assert sharing.finds(agent, "kiln glazes SQLite") == [(PROJECT, SQLITE)]


def listed(sharing, text: str, space=None) -> tuple[str, list[str]]:
    """The worksheet for something told to a device's own space, and the other pages it lists."""
    space = space or sharing.own()
    sheet = sharing.service.worksheet(space, sharing.tell(space, text))
    return sheet["worksheet"], sheet["other_pages"]


def test_a_worksheet_lists_the_page_of_a_shared_project_before_its_there(sharing):
    worksheet, pages = listed(sharing, f"{SQLITE}\n")
    assert pages[0] == f"{PAGE}: kiln-app"
    made = {"schema": "knowr.operations/0", "worksheet": worksheet, "summary": "Changes", "operations": [adds(SQLITE, 1)], "skipped": []}
    assert sharing.service.submit(sharing.own(), made, None)["status"] == "applied"
    page = (sharing.own().root / PAGE).read_text()
    assert page.startswith("---\ntitle: kiln-app\n---\n# kiln-app\n") and SQLITE in page
    sharing.service.refresh(sharing.own())
    sharing.share()
    assert texts(sharing.queued()) == [f"- {SQLITE}\n"]
    assert f"{PAGE}: kiln-app" not in listed(sharing, "The ferns like shade.\n")[1][:1] or (sharing.own().root / PAGE).exists()


def test_a_listed_page_that_nothing_goes_on_isnt_made_and_can_be_made_as_any_other(sharing):
    worksheet, _ = listed(sharing, f"{FERNS}\n")
    ferns = "pages/reference/ferns.md"
    made = {"schema": "knowr.operations/0", "worksheet": worksheet, "summary": "Changes", "operations": [{"op": "create_page", "page": ferns, "kind": "reference", "title": "Ferns", "sections": ["Care"], "keywords": None}, adds(FERNS, 1, ferns, "Care")], "skipped": []}
    assert sharing.service.submit(sharing.own(), made, None)["status"] == "applied"
    assert not (sharing.own().root / PAGE).exists()
    sharing.learn(sharing.own(), SQLITE)
    assert (sharing.own().root / PAGE).exists()


def test_a_listed_page_that_the_answer_makes_is_made_as_it_says(sharing):
    sharing.learn(sharing.own(), SQLITE)
    page = (sharing.own().root / PAGE).read_text()
    assert "# Kiln app" in page and "## Setup" in page


def test_only_the_devices_own_worksheets_list_it_and_only_while_it_shares(sharing):
    sharing.create("wheel-team", team=True)
    assert [page for page in listed(sharing, "The kiln is blue.\n")[1] if "wheel" in page] == []
    assert not any(PAGE in page for page in listed(sharing, "The kiln is blue.\n", sharing.space)[1])
    sharing.mode("off")
    assert not any(PAGE in page for page in listed(sharing, "The kiln is red.\n")[1])
    sharing.mode("ask_first")
    assert any(PAGE in page for page in listed(sharing, "The kiln is green.\n")[1])
    sharing.learn(sharing.own(), "The kiln app is behind.", page="pages/status/kiln-app.md")
    assert not any(PAGE in page for page in listed(sharing, "The kiln is gray.\n")[1])
