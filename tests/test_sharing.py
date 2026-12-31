"""Shared spaces: the pages that a device's user picks go there, stay up to date, and go from it again."""

import re
import threading
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from knowr import archive, changes, defrag, distill, intake, review
from knowr.callers import Caller
from knowr.instance import SpaceError
from knowr.operations import Base
from knowr.permissions import IN_SPACE
from knowr.service import StartError
from knowr.shared import together
from knowr.sharing import Decided, Found, Shared, SharingError, Version, holds, redacted, redacted_path
from tests.conftest import serving
from tests.test_activity import soon
from tests.test_index import commit
from tests.test_operations import skip_rest

SPACE = "Studio Notes"
PAGE = "pages/reference/kiln-app.md"
WHEEL = "pages/reference/wheel-app.md"
CONES = "pages/reference/kiln-app/cones.md"
FERN = "pages/reference/ferns.md"
SQLITE = "The kiln app keeps glazes in SQLite."
POSTGRES = "The kiln app keeps glazes in Postgres."
RANGE = "The kiln app lists cones from 022 to 10."
FERNS = "The ferns by the door get water on Sundays."
HERE = "knowr's own device"


class Sharing:
    """A knowr with a shared space, and laptop2, whose own space is here too."""

    def __init__(self, service):
        self.service = service
        self.owner = Caller(service.users.owner(), local=True)
        self.laptop = service.devices.made(self.owner.user, "laptop2")
        service.devices.set_up(self.laptop.id, service.instance.create_space("laptop2").id)
        self.space = self.create(SPACE, laptop2=IN_SPACE)

    @property
    def exchange(self):
        return self.service.exchange

    @property
    def here(self):
        return self.service.devices.here()

    def create(self, name: str, **devices):
        made = self.exchange.create(name, None, devices, self.service.users.owner())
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

    def move(self, space, page: str, *claims: str, section: str = "Setup") -> None:
        """Moves claims to a page, which goes from where they were if nothing is left there, as defrag does."""
        start = [] if (space.root / page).exists() else [{"op": "create_page", "page": page, "kind": "reference", "title": "Wheel app", "sections": [section], "keywords": None}]
        self.defrag(space, *start, {"op": "move_claims", "claims": list(claims), "page": page, "section": section})

    def merge(self, space, text: str, *claims: str) -> None:
        """Merges claims into the first of them, as defrag does."""
        self.defrag(space, {"op": "merge_claims", "claims": list(claims), "text": text})

    def defrag(self, space, *operations: dict) -> None:
        repo = space.repo
        with repo.write_lock():
            main = repo.resolve(changes.MAIN)
            applied = defrag.apply(Base.load(repo, main), list(operations))
            files = {path: text.encode() for path, text in applied.texts.items()} | dict.fromkeys(applied.gone)
            review.fast_forward(space, repo.make_commit(main, files, "Moved claims\n\nKnowr-Decision: auto\n", datetime.now().astimezone().replace(microsecond=0).isoformat()))
        self.service.refresh(space)

    def rewrite(self, space, page: str, old: str, new: str) -> None:
        """Changes a page's own words, such as its title or a heading."""
        path = space.root / page
        text = path.read_text()
        assert old in text
        commit(space, {page: text.replace(old, new)})
        self.service.refresh(space)

    def drop(self, space, claim: str) -> None:
        archive.archive(space, claim, "owner")
        self.service.refresh(space)

    def pick(self, *pages: str, device=None, keep=()) -> dict:
        """Shares pages with the space, once their claims were seen."""
        device = device or self.here
        seen = self.exchange.preview(device, pages, self.space.id)
        claims = {claim["claim"]: claim["sha256"] for page in seen["pages"] for claim in page["claims"]}
        return self.exchange.add(device, self.space.id, pages, {claim: sha256 for claim, sha256 in claims.items() if claim not in keep}, keep)

    def share(self) -> None:
        self.exchange.gather()

    def mode(self, mode: str | None, confirmed: bool = True) -> None:
        """Sets how knowr's own device shares with the space."""
        self.exchange.set_mode(self.here, self.space.id, mode, confirmed)

    def state(self, device: str = "here") -> dict:
        found = self.exchange.shown(self.service.users.owner())["sharing"]
        return next(one for one in found if one["space_id"] == self.space.id and (one["here"] if device == "here" else one["device"] == device))

    def approve(self, *claims: str) -> None:
        there = {claim["claim"]: claim["sha256"] for claim in self.state()["waiting"] + self.state()["kept_back"]}
        self.exchange.decide(self.here, self.space.id, {claim: there[claim] for claim in claims}, [])

    def keep(self, *claims: str) -> None:
        self.exchange.decide(self.here, self.space.id, {}, claims)

    def agent(self, every_space=("ask", "tell"), **spaces) -> Caller:
        """An agent on the device that knowr runs on."""
        user = self.service.users.owner()
        client, _ = self.service.add_client("codex", "agent", user, spaces, every_space)
        return Caller(user, client, device=self.service.devices.of(client.id))

    def finds(self, caller: Caller, query: str, which: str = "_", **more) -> list[tuple[str, str]]:
        """The space and text of each thing that a caller's question finds."""
        answer = self.service.ask(self.service.asked(which, caller), query, None, False, None, device=caller.device, **more)
        names = self.service.names() | {copy.index.space.id: copy.index.space.name for copy in self.service.links.copies()}
        return [(names[item.space], item.text.removeprefix("- ")) for item in answer.shown]

    def said(self, space=None) -> set[str]:
        """What a shared space says, or another space of this knowr's."""
        index = self.service.index(space) if space else self.service.shared.index(self.space.id)
        with index.reading() as snapshot:
            return {text for (text,) in snapshot.con.execute("SELECT text FROM current_claim").fetchall()}

    def pages(self) -> dict[str, list[str]]:
        [space] = [one for one in self.exchange.shown(self.service.users.owner())["spaces"] if one["id"] == self.space.id]
        return {page["path"]: page["devices"] for page in space["pages"]}


def cite(line: int) -> dict:
    return {"source": "s1", "from": line, "to": line}


def adds(text: str, line: int, page: str = PAGE, section: str = "Setup") -> dict:
    return {"op": "add_claim", "page": page, "section": section, "text": text, "sources": [cite(line)], "valid_from": None, "valid_until": None}


@pytest.fixture
def sharing(instance):
    service = serving(instance)
    yield Sharing(service)
    service.close()


def texts(claims: list[dict]) -> list[str]:
    return [claim["text"] for claim in claims]


# What goes


def test_only_the_picked_pages_go_with_their_subpages(sharing):
    own = sharing.own()
    sharing.learn(own, SQLITE)
    sharing.learn(own, RANGE, page=CONES)
    sharing.learn(own, FERNS, page=FERN)
    sharing.learn(own, "The other kiln app fires bricks.", page="pages/reference/kiln-app-2.md")
    sharing.share()
    assert sharing.said() == set(), "a page goes nowhere before it's picked"
    found = sharing.pick(PAGE)
    assert sharing.said() == {SQLITE, RANGE} and set(texts(found["shared"])) == {SQLITE, RANGE}
    assert sharing.pages() == {PAGE: [HERE], CONES: [HERE]}


def test_a_page_can_be_in_several_spaces_and_a_name_shares_nothing(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    first, sharing.space = sharing.space, sharing.create("Kiln app")
    sharing.share()
    assert sharing.said() == set(), "a space with a page's name gets nothing by itself"
    sharing.pick(PAGE)
    assert sharing.said() == {SQLITE}
    sharing.space = first
    sharing.exchange.take(sharing.here, first.id, [PAGE])
    assert sharing.said() == set() and SQLITE in sharing.said(sharing.own())


def test_what_a_device_learns_later_follows(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.pick(PAGE)
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.learn(sharing.own(), "The kiln app runs in Docker.")
    sharing.share()
    assert sharing.said() == {POSTGRES, RANGE, "The kiln app runs in Docker."}
    sharing.drop(sharing.own(), postgres)
    sharing.share()
    assert sharing.said() == {RANGE, "The kiln app runs in Docker."}


def test_nothing_that_left_the_space_is_in_its_files(sharing):
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    service = sharing.service
    files = lambda: [path for folder in (service.shared.folder, service.shared.cache) for path in folder.rglob("*") if path.is_file()]
    assert any(b"SQLite" in path.read_bytes() for path in files())
    sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.share()
    assert files() and not any(b"SQLite" in path.read_bytes() for path in files())


def test_two_devices_share_the_same_page(sharing):
    sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.learn(sharing.own("laptop2"), "The kiln app has nine screens.")
    sharing.pick(PAGE)
    sharing.pick(PAGE, device=sharing.laptop)
    assert sharing.said() == {SQLITE, RANGE, "The kiln app has nine screens."} and sharing.pages() == {PAGE: [HERE, "laptop2"]}
    with sharing.service.shared.index(sharing.space.id).reading() as snapshot:
        sections = snapshot.con.execute("SELECT DISTINCT s.path FROM section s WHERE len(s.path) > 0 ORDER BY 1").fetchall()
    assert [path[0] for (path,) in sections if len(path) == 1] == [f"From {HERE}", "From laptop2"]
    assert sharing.said(sharing.own()) == {SQLITE, RANGE}, "what others share changes nobody's own space"


def test_rules_and_what_no_longer_holds_stay(sharing):
    own = sharing.own()
    sharing.learn(own, "Fire the kiln app's tests before a push.", section="Rules", sets_rules=True)
    sharing.learn(own, "Never deploy the kiln app on a Friday.", page="pages/policy/kiln-app.md", section="Rules")
    change = sharing.tell(own, "The kiln app was called Oven until 2025, and has a new icon from 2026.\n")
    old = {**adds("The kiln app was called Oven.", 1), "valid_until": "2025-12-31"}
    new = {**adds("The kiln app has a new icon.", 1), "valid_from": "2026-01-01"}
    sharing.distill(own, change, old, new)
    assert sharing.exchange.preview(sharing.here, [PAGE])["rules"] == 1
    sharing.pick(PAGE)
    assert sharing.said() == {"The kiln app has a new icon."}
    with pytest.raises(SharingError, match="can be shared"):
        sharing.pick("pages/policy/kiln-app.md")


def test_nothing_shared_is_a_standing_rule(sharing):
    [claim] = sharing.learn(sharing.own("laptop2"), "Always fire the kiln app twice.", section="Rules")
    sharing.pick(PAGE, device=sharing.laptop)
    assert sharing.said() == {"Always fire the kiln app twice."}
    with sharing.service.shared.index(sharing.space.id).reading() as snapshot:
        assert snapshot.con.execute("SELECT count(*) FROM can_rule").fetchone() == (0,)
    agent = sharing.agent()
    said = sharing.service.ask(sharing.service.asked("_", agent), None, None, False, None, device=agent.device)
    assert "fire the kiln app twice" not in said.text


def test_secrets_stay_and_personal_data_is_redacted(sharing):
    own = sharing.own()
    (own.root / ".knowr" / "secrets.yaml").write_text("version: 0\nrules:\n  - name: Glaze code\n    id: lab.glaze\n    pattern: '(GLZ-[0-9]{6})'\n    min_entropy: 0\n    confidence: high\n    examples: ['GLZ-123456']\nallow: []\n")
    sharing.learn(own, SQLITE, "The kiln app's test glaze is GLX-204518.", "Write to pat@example.com about the kiln app.")
    text = (own.root / PAGE).read_text().replace("GLX-", "GLZ-")
    commit(own, {PAGE: text})
    sharing.service.refresh(own)
    seen = sharing.exchange.preview(sharing.here, [PAGE])
    redacted = "Write to [redacted email address] about the kiln app."
    assert seen["secret"] == 1 and set(texts(seen["pages"][0]["claims"])) == {SQLITE, redacted}
    found = sharing.pick(PAGE)
    assert sharing.said() == {SQLITE, redacted} and found["secret"] == 1


@pytest.mark.parametrize("change", ["read only", "taken", "reader", "read-only knowr"])
def test_when_nothing_is_shared(sharing, change):
    service, owner, here = sharing.service, sharing.owner.user.id, sharing.here.id
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    if change == "read-only knowr":
        service.set_read_only(True)
        sharing.share()
        assert sharing.said() == {SQLITE}
        service.set_read_only(False)
        return
    if change == "read only":
        service.change_device(sharing.here, {sharing.space.id: ("ask",)})
    elif change == "taken":
        service.change_device(sharing.here, {sharing.space.id: ()})
    else:
        service.users.give(owner, sharing.space.id, "reader")
        sharing.share()
    assert sharing.said() == set()
    with pytest.raises((SharingError, SpaceError)):
        sharing.pick(PAGE)


def test_a_removed_device_takes_its_pages_along(sharing):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.pick(PAGE, device=sharing.laptop)
    assert sharing.said() == {SQLITE}
    sharing.service.devices.remove(sharing.laptop.id)
    sharing.share()
    assert sharing.said() == set() and sharing.service.sharing.pairs() == []


# Deciding


def test_what_isnt_as_it_was_seen_isnt_shared(sharing):
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    seen = {claim["claim"]: claim["sha256"] for claim in sharing.exchange.preview(sharing.here, [PAGE])["pages"][0]["claims"]}
    add = lambda share, keep=(): sharing.exchange.add(sharing.here, SPACE, [PAGE], share, keep)
    for share in ({}, {sqlite: "0" * 64}, {**seen, "k000000": "0" * 64}):
        with pytest.raises(SharingError, match="look again") as error:
            add(share)
        assert error.value.status == 409
    sharing.learn(sharing.own(), RANGE)
    with pytest.raises(SharingError, match="look again"):
        add(seen)
    assert sharing.said() == set() and sharing.state()["pages"] == []


def test_a_kept_claim_stays_back_and_so_does_what_replaces_it(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.pick(PAGE, keep=[sqlite])
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.share()
    assert sharing.said() == {RANGE} and texts(sharing.state()["kept_back"]) == [POSTGRES]
    sharing.approve(postgres)
    assert sharing.said() == {RANGE, POSTGRES}
    sharing.keep(postgres)
    assert sharing.said() == {RANGE}


def test_what_replaced_a_kept_claim_is_shown_as_kept_back_when_its_page_is_added_again(sharing):
    marked = lambda: {claim["text"]: claim["kept_back"] for page in sharing.exchange.preview(sharing.here, [PAGE], SPACE)["pages"] for claim in page["claims"]}
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.pick(PAGE, keep=[sqlite])
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    assert marked() == {POSTGRES: True, RANGE: False}
    sharing.approve(postgres)
    assert marked() == {POSTGRES: False, RANGE: False}


def test_a_claim_shared_in_place_of_a_kept_one_stays_shared_as_it_changes(sharing):
    [sqlite, ferns] = sharing.learn(sharing.own(), SQLITE, FERNS)
    sharing.pick(PAGE, keep=[sqlite, ferns])
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.approve(postgres)
    [more] = sharing.learn(sharing.own(), "It has been Postgres since May.")
    since = "The kiln app keeps glazes in Postgres since May."
    sharing.merge(sharing.own(), since, postgres, more)
    sharing.share()
    assert sharing.said() == {since} and texts(sharing.state()["kept_back"]) == [FERNS]
    sharing.merge(sharing.own(), "The kiln app keeps glazes in Postgres, and the ferns get water on Sundays.", postgres, ferns)
    sharing.share()
    assert sharing.said() == set(), "what's kept back stays back when it's merged into a shared claim"


def test_a_space_that_fails_doesnt_keep_others_from_a_round(sharing, monkeypatch):
    other = sharing.create("Another Space")
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    seen = {claim["claim"]: claim["sha256"] for page in sharing.exchange.preview(sharing.here, [PAGE], other.id)["pages"] for claim in page["claims"]}
    sharing.exchange.add(sharing.here, other.id, [PAGE], seen, [])
    sharing.learn(sharing.own(), RANGE)
    gather, tried = sharing.service.shared.gather, []

    def failing(space, *more):
        tried.append(space.id)
        if len(tried) == 1:
            raise ValueError("it can't be read")
        return gather(space, *more)

    monkeypatch.setattr(sharing.service.shared, "gather", failing)
    sharing.share()
    assert set(tried) == {sharing.space.id, other.id}
    sharing.space = other if tried[0] == sharing.space.id else sharing.space
    assert sharing.said() == {SQLITE, RANGE}


def test_pages_that_a_space_cant_take_in_arent_kept(sharing, monkeypatch):
    service, space = sharing.service, sharing.space
    client, _ = service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    service.devices.answer(sharing.laptop.id, space.id, "accepted")
    sharing.share()
    laptop = service.devices.get("laptop2")
    pages = lambda text: [{"path": PAGE, "title": "Kiln app", "changed": "2026-03-04T08:00:00", "sections": [{"path": [], "claims": [{"id": "k222222", "text": text, "strength": "agent", "recorded": "2026-03-04T08:00:00"}]}]}]
    fails = lambda *_, **__: (_ for _ in ()).throw(ValueError("it can't be read"))
    receive = lambda text: sharing.exchange.receive(laptop, space.id, pages(text), "2026-03-04T08:00:00+00:00", laptop.terms[space.id])
    with monkeypatch.context() as patched, pytest.raises(ValueError):
        patched.setattr(service.shared, "gather", fails)
        receive(SQLITE)
    assert service.shared.parts(space.id) == {}
    receive(SQLITE)
    before = service.shared.parts(space.id)
    with monkeypatch.context() as patched, pytest.raises(ValueError):
        patched.setattr(service.shared, "gather", fails)
        receive(POSTGRES)
    assert service.shared.parts(space.id) == before
    sharing.share()
    assert sharing.said() == {SQLITE}


def test_a_links_old_token_is_gone_before_its_answers_are(sharing, monkeypatch):
    service = sharing.service
    client, token = service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    known, unanswered = [], sharing.exchange.unanswered
    monkeypatch.setattr(sharing.exchange, "unanswered", lambda device: (known.append(service.clients.verify(token)), unanswered(device)))
    new = service.regenerate(client)
    assert known == [None] and service.clients.verify(new).id == client.id


@pytest.mark.parametrize("answer", ["accepted", "declined"])
def test_an_answer_that_came_with_an_old_token_doesnt_count(sharing, answer):
    service, space = sharing.service, sharing.space.id
    link, _ = service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    before = service.clients.get(link.id)
    device = service.devices.get("laptop2")
    service.regenerate(before)
    with pytest.raises(SharingError, match="another token"):
        sharing.exchange.answer(device, before, space, answer)
    assert service.devices.get("laptop2").answers == {}
    sharing.exchange.answer(device, service.clients.get(link.id), space, "accepted")
    assert service.devices.get("laptop2").accepted(space)


PAGE_THERE = '{"path": "pages/reference/a.md", "title": "A", "changed": "2026-03-04T08:00:00", "sections": %s}'


@pytest.mark.parametrize(
    "found",
    ["[]", "7", "null", "{}", '{"as_of": null}', '{"as_of": 7, "pages": []}', '{"as_of": "soon", "pages": []}', '{"as_of": null, "pages": {}}', '{"as_of": null, "pages": [7]}']
    + [f'{{"as_of": null, "pages": [{PAGE_THERE % sections}]}}' for sections in ("null", '[{"path": [], "claims": [{"id": "k111111"}]}]', '[{"path": 7, "claims": []}]')],
)  # fmt: skip
def test_a_file_there_that_isnt_right_counts_as_none(sharing, found):
    service, space = sharing.service, sharing.space
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    file = service.shared.folder / space.id / f"{sharing.laptop.id}-linked.json"
    file.write_text(found)
    assert set(service.shared.parts(space.id)) == {sharing.here.id}
    assert sharing.exchange.has(service.devices.get("laptop2"), space)["has"] is None
    sharing.exchange.change(space, "Other Notes", None)
    assert sharing.exchange.copy(space, None)["pages"] and sharing.said() == {SQLITE}
    sharing.share()
    assert not file.exists(), "nothing accepted shares it"


def test_a_link_can_be_added_during_a_round(sharing):
    service = sharing.service
    adding = threading.Thread(target=lambda: service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2"), daemon=True)

    def share() -> None:
        with sharing.exchange._round:
            adding.start()
            adding.join(0.5)
            service.index(sharing.own())

    during = threading.Thread(target=share, daemon=True)
    during.start()
    during.join(10)
    adding.join(10)
    assert not during.is_alive() and not adding.is_alive()


def test_claims_shared_without_their_page_arent_shared_any_more(instance):
    device, space = "d_abcdefghijkl", "s_abcdefghijkl"
    (instance.root / "sharing.yaml").write_text(f"version: 0\nsharing:\n- device: {device}\n  space: {space}\n  mode: ask_first\n  agreed: kiln-app\n  shared:\n  - claim: k111111\n    sha256: {'0' * 64}\n  kept_back:\n  - k222222\n")
    service = serving(instance)
    service.close()
    assert service.sharing.decided(device, space) == Decided("ask_first", kept=frozenset({"k222222"}))


def test_a_space_is_offered_only_while_the_user_has_a_role_there(sharing):
    service, space = sharing.service, sharing.space.id
    robin = service.users.add("robin", spaces={space: "reader"})
    service.add_client("link", "link", robin, {}, ["copy", "share"], device="desk")
    service.devices.give(service.devices.find(robin, "desk").id, {space: IN_SPACE})
    desk = service.devices.find(robin, "desk")
    link = next(client for client in service.clients.all() if client.id in desk.clients)
    [offer] = sharing.exchange.offered(desk, link)
    assert offer["id"] == space and offer["permissions"] == ["ask"], "a reader can't add to it"
    assert sharing.exchange.offered(desk, replace(link, spaces={space: ()})) == []
    service.users.change(robin.id, spaces={})
    assert sharing.exchange.offered(desk, link) == []
    with pytest.raises(SpaceError):
        sharing.exchange.answer(desk, link, space, "accepted")


def test_a_shared_space_is_read_by_a_new_search_model(sharing, monkeypatch):
    read = []
    monkeypatch.setattr(type(sharing.service.shared.index(sharing.space.id)), "refresh", lambda index: read.append(index.space.id))
    sharing.service.read_again()
    assert soon(lambda: read == [sharing.space.id])


def test_with_ask_first_each_claim_waits(sharing):
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    sharing.mode("ask_first")
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    [cones] = sharing.learn(sharing.own(), RANGE)
    sharing.share()
    assert sharing.said() == {SQLITE}, "until then the space keeps what was shared before"
    assert {claim["claim"]: [before["text"] for before in claim["before"]] for claim in sharing.state()["waiting"]} == {postgres: [SQLITE], cones: []}
    sharing.approve(postgres)
    assert sharing.said() == {POSTGRES} and texts(sharing.state()["waiting"]) == [RANGE]
    sharing.mode(None)
    assert sharing.said() == {POSTGRES, RANGE} and not sharing.state()["set"]


def test_when_its_off_nothing_more_goes(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    sharing.mode("off")
    sharing.learn(sharing.own(), RANGE)
    sharing.share()
    assert sharing.said() == {SQLITE} and sharing.state()["waiting"] == []


def test_what_moves_in_from_another_page_waits(sharing):
    sharing.learn(sharing.own(), SQLITE)
    [ferns] = sharing.learn(sharing.own(), FERNS, page=FERN)
    sharing.pick(PAGE)
    sharing.move(sharing.own(), PAGE, ferns)
    sharing.share()
    assert sharing.said() == {SQLITE} and texts(sharing.state()["waiting"]) == [FERNS], "it was on a page that no one shared"
    sharing.approve(ferns)
    assert sharing.said() == {SQLITE, FERNS}


@pytest.mark.parametrize("mode", ["automatic", "ask_first", "off"])
def test_whats_merged_in_from_another_page_waits(sharing, mode):
    [sqlite, cones] = sharing.learn(sharing.own(), SQLITE, RANGE)
    [ferns] = sharing.learn(sharing.own(), FERNS, page=FERN)
    sharing.pick(PAGE)
    sharing.mode(mode)
    both = "The kiln app keeps glazes in SQLite, and the ferns by the door get water on Sundays."
    sharing.merge(sharing.own(), both, sqlite, ferns)
    sharing.share()
    assert sharing.said() == {SQLITE, RANGE}, "part of it was on a page that no one shared"
    assert texts(sharing.state()["waiting"]) == ([] if mode == "off" else [both])
    if mode == "automatic":
        sharing.approve(sqlite)
        assert sharing.said() == {both, RANGE}
        [later] = sharing.replace(sharing.own(), sqlite, POSTGRES)
        sharing.share()
        assert sharing.said() == {POSTGRES, RANGE}, "what was merged in was seen, so what comes later goes by itself"
        sharing.merge(sharing.own(), "The kiln app keeps glazes and cones in Postgres.", later, cones)
        sharing.share()
        assert sharing.said() == {"The kiln app keeps glazes and cones in Postgres."}, "both were shared"


def test_what_changed_on_another_page_waits(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.learn(sharing.own(), FERNS, page=FERN)
    sharing.pick(PAGE)
    sharing.move(sharing.own(), FERN, sqlite)
    [postgres] = sharing.replace(sharing.own(), sqlite, POSTGRES)
    sharing.move(sharing.own(), PAGE, postgres)
    sharing.share()
    assert sharing.said() == {SQLITE, RANGE} and texts(sharing.state()["waiting"]) == [POSTGRES]


def places(sharing) -> dict[str, tuple]:
    """The page, title, and headings that each claim is under in the space."""
    with sharing.service.shared.index(sharing.space.id).reading() as snapshot:
        rows = snapshot.con.execute("SELECT v.text, v.page, p.title, v.section FROM current_claim v JOIN page p ON p.path = v.page").fetchall()
    return {text: (page, title, *section) for text, page, title, section in rows}


@pytest.mark.parametrize("mode", ["ask_first", "off"])
def test_titles_headings_and_subpages_wait_too(sharing, mode):
    own = sharing.own()
    [sqlite, cones] = sharing.learn(own, SQLITE, RANGE)
    sharing.pick(PAGE)
    sharing.mode(mode)
    before = {SQLITE: (PAGE, "Kiln app", "Setup"), RANGE: (PAGE, "Kiln app", "Setup")}
    assert places(sharing) == before
    sharing.rewrite(own, PAGE, "title: Kiln app\n", "title: Kiln app of the north shed\n")
    sharing.rewrite(own, PAGE, "## Setup\n", "## Setup for Robin\n")
    sharing.move(own, "pages/reference/kiln-app/robins-cones.md", cones, section="Cones")
    sharing.share()
    assert places(sharing) == before
    waiting = {claim["claim"]: claim for claim in sharing.state()["waiting"]}
    assert set(waiting) == (set() if mode == "off" else {sqlite, cones})
    if mode == "ask_first":
        assert waiting[sqlite]["at"] == {"page": PAGE, "title": "Kiln app of the north shed", "section": ["Setup for Robin"]}
        assert waiting[sqlite]["before"] == [{"text": SQLITE, "at": {"page": PAGE, "title": "Kiln app", "section": ["Setup"]}}]
        sharing.approve(sqlite)
        assert places(sharing) == {SQLITE: (PAGE, "Kiln app of the north shed", "Setup for Robin"), RANGE: (PAGE, "Kiln app of the north shed", "Setup")}
        sharing.approve(cones)
        assert places(sharing)[RANGE] == ("pages/reference/kiln-app/robins-cones.md", "Wheel app", "Cones")


def test_a_new_title_goes_by_itself_or_waits_once(sharing):
    own = sharing.own()
    [sqlite, _] = sharing.learn(own, SQLITE, RANGE)
    sharing.pick(PAGE)
    sharing.rewrite(own, PAGE, "title: Kiln app\n", "title: Oven\n")
    sharing.share()
    assert {place[1] for place in places(sharing).values()} == {"Oven"}
    sharing.mode("ask_first")
    sharing.rewrite(own, PAGE, "title: Oven\n", "title: Forge\n")
    assert len(sharing.state()["waiting"]) == 2
    sharing.approve(sqlite)
    assert sharing.state()["waiting"] == [] and {place[1] for place in places(sharing).values()} == {"Forge"}


@pytest.mark.parametrize("mode", ["ask_first", "off"])
def test_what_was_held_back_is_listed_before_it_goes(sharing, mode):
    sharing.learn(sharing.own(), SQLITE)
    [_, ferns] = sharing.learn(sharing.own(), "The wheel app is slow.", FERNS, page=FERN)
    sharing.pick(PAGE)
    sharing.mode(mode)
    sharing.learn(sharing.own(), RANGE)
    sharing.move(sharing.own(), PAGE, ferns)
    with pytest.raises(SharingError) as error:
        sharing.mode("automatic", confirmed=False)
    assert error.value.status == 409 and error.value.confirm == [f"{SPACE} gets this from {HERE} now:", f"Kiln app > Setup: {RANGE}"]
    with pytest.raises(SharingError):
        sharing.mode(None, confirmed=False)
    assert sharing.state()["mode"] == mode and sharing.said() == {SQLITE}
    sharing.mode("automatic")
    assert sharing.said() == {SQLITE, RANGE} and texts(sharing.state()["waiting"]) == [FERNS]
    sharing.mode(mode, confirmed=False)
    sharing.mode("automatic", confirmed=False)


def test_a_default_of_automatic_lists_only_what_the_user_has(sharing):
    users, exchange = sharing.service.users, sharing.exchange
    sharing.learn(sharing.own(), RANGE)
    sharing.pick(PAGE)
    sharing.service.sharing.default = lambda: "ask_first"
    sharing.mode("ask_first")
    sharing.learn(sharing.own(), SQLITE)
    robin = users.add("robin")

    def held(user, confirmed: bool = False) -> list[str]:
        with exchange.automatic_by_default(user, confirmed) as lines:
            return lines

    assert held(sharing.service.users.owner()) == [], "it has a mode of its own"
    exchange.set_mode(sharing.here, sharing.space.id, None)
    assert held(robin) == []
    assert held(sharing.service.users.owner()) == [f"{SPACE} gets this from {HERE} now:", f"Kiln app > Setup: {SQLITE}"]
    with pytest.raises(ValueError), exchange.automatic_by_default(robin, confirmed=True):
        assert sharing.state()["set"]
        raise ValueError
    assert not sharing.state()["set"], "a default that wasn't saved changes nobody's mode"
    assert held(robin, confirmed=True) == [] and sharing.state()["mode"] == "ask_first" and sharing.state()["set"]
    sharing.service.sharing.default = lambda: "automatic"
    sharing.share()
    assert sharing.said() == {RANGE} and sharing.state()["mode"] == "ask_first", "the default isn't for what someone else holds back"


def test_personal_data_in_a_path_is_redacted(sharing):
    path = "pages/reference/kiln-app/call-503-555-0147.md"
    sharing.learn(sharing.own(), SQLITE, page=path)
    [seen] = sharing.exchange.preview(sharing.here, [path])["pages"]
    sharing.pick(path)
    assert [*sharing.pages()] == [seen["path"]] == ["pages/reference/kiln-app/call-redacted-phone-number.md"]
    [page] = sharing.state()["pages"]
    assert (page["path"], page["there"]) == (path, seen["path"])
    assert redacted_path("pages/reference/robin@example.com/kiln.md") == "pages/reference/redacted-email-address/kiln.md"


def test_a_page_thats_renamed_is_followed(sharing):
    claims = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.pick(PAGE)
    sharing.move(sharing.own(), WHEEL, *claims)
    sharing.share()
    assert [page["path"] for page in sharing.state()["pages"]] == [WHEEL] and sharing.said() == {SQLITE, RANGE}


def test_a_page_that_joins_another_isnt_followed(sharing):
    [ferns] = sharing.learn(sharing.own(), FERNS, page=FERN)
    [sqlite] = sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    sharing.move(sharing.own(), FERN, sqlite)
    sharing.share()
    [page] = sharing.state()["pages"]
    assert page["gone"] and [to["path"] for to in page["went"]] == [FERN] and FERNS not in sharing.said()


def test_a_subpage_is_taken_out_with_its_page(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.learn(sharing.own(), RANGE, page=CONES)
    sharing.pick(CONES)
    sharing.pick(PAGE)
    assert [page["path"] for page in sharing.state()["pages"]] == [PAGE]
    with pytest.raises(SharingError, match="as a subpage of"):
        sharing.exchange.take(sharing.here, SPACE, [CONES])
    with pytest.raises(SharingError, match="doesn't share"):
        sharing.exchange.take(sharing.here, SPACE, [FERN])


def test_moved_claims_wait_until_shared():
    """A claim that came from a page that isn't shared, or that replaced one from there."""
    when = datetime(2026, 1, 2)
    old, new = Shared("k1", FERN, "a", when), Shared("k2", PAGE, "b", when)
    found = Found((PAGE,), [new], {"k1": [Version(old, "c1", (FERN,))], "k2": [Version(new, "c2", (PAGE,))]}, {"k2": ["k1"]})
    assert [claim.id for claim, _ in found.sorted("automatic", Decided()).waiting] == ["k2"]
    assert found.sorted("automatic", Decided(shared={"k2": new.got})).shared == [new]
    assert holds([PAGE], CONES) and not holds([PAGE], "pages/reference/kiln-app-2.md")


# When something can't be read


@pytest.mark.parametrize("broken", ["secrets", "folder"])
def test_a_device_space_that_cant_be_read_stops_no_one_else(sharing, broken):
    learnt, laptops = sharing.own(), sharing.own("laptop2")
    sharing.learn(learnt, SQLITE)
    [ferns] = sharing.learn(laptops, FERNS, page=FERN)
    [cones] = sharing.learn(laptops, RANGE, page=CONES)
    sharing.pick(PAGE)
    sharing.pick(FERN, device=sharing.laptop)
    sharing.pick(CONES, device=sharing.laptop)
    if broken == "secrets":
        (laptops.root / ".knowr").mkdir(exist_ok=True)
        (laptops.root / ".knowr" / "secrets.yaml").write_text("rules: 7\n")
    else:
        laptops.root.rename(laptops.root.with_name("elsewhere"))
    sharing.learn(learnt, POSTGRES)
    sharing.share()
    assert sharing.said() == {SQLITE, POSTGRES, FERNS, RANGE}, "it keeps what it had"
    state = sharing.state("laptop2")
    assert "can't be read" in state["problem"] and not state["current"] and [page["path"] for page in state["pages"]] == [FERN, CONES]
    assert sharing.state()["problem"] is None and any("laptop2" in problem and SPACE in problem for problem in sharing.exchange.problems())
    sharing.exchange.take(sharing.laptop, SPACE, [FERN])
    assert sharing.said() == {SQLITE, POSTGRES, RANGE}, "what's taken out goes all the same"
    if broken == "secrets":
        (laptops.root / ".knowr" / "secrets.yaml").unlink()
        sharing.share()
        assert sharing.exchange.problems() == [] and sharing.state("laptop2")["current"]


def test_a_renamed_page_that_waits_stays_while_its_device_cant_be_read(sharing):
    own = sharing.own()
    claims = sharing.learn(own, SQLITE, RANGE)
    sharing.pick(PAGE)
    sharing.mode("ask_first")
    sharing.move(own, WHEEL, *claims)
    sharing.share()
    assert [page["path"] for page in sharing.state()["pages"]] == [WHEEL] and sharing.pages() == {PAGE: [HERE]}
    (own.root / ".knowr").mkdir(exist_ok=True)
    (own.root / ".knowr" / "secrets.yaml").write_text("rules: 7\n")
    sharing.share()
    assert sharing.said() == {SQLITE, RANGE}
    sharing.exchange.take(sharing.here, SPACE, [WHEEL])
    assert sharing.said() == set(), "it goes by the path it has now"


def test_a_problem_goes_once_the_device_no_longer_shares(sharing):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.pick(PAGE, device=sharing.laptop)
    own = sharing.own("laptop2").root
    (own / ".knowr").mkdir(exist_ok=True)
    (own / ".knowr" / "secrets.yaml").write_text("rules: 7\n")
    sharing.share()
    assert len(sharing.exchange.problems()) == 1
    sharing.service.change_device(sharing.laptop, {SPACE: ["ask"]})
    assert sharing.exchange.problems() == [] and sharing.said() == set()


def test_a_space_with_broken_settings_stops_nothing_else(serve):
    from tests.test_links import write

    served = serve().start()
    for name in ("barn", "crew"):
        assert served.cli("space", "create", name).returncode == 0
    write(served, "crew", "kiln", "k111111", SQLITE)
    (served.root / "data" / "spaces" / "barn" / ".knowr" / "config.yaml").write_text("tell: 7\n")
    listed = served.local("GET", "/v0/admin/spaces")
    assert listed.status == 200 and {space["name"] for space in listed.body["spaces"]} == {"me", "barn", "crew"}
    rebuilt = served.cli("index", "--rebuild")
    assert "space crew" in rebuilt.stdout and "space me" in rebuilt.stdout and (rebuilt.returncode == 1) == ("barn" in rebuilt.stderr)
    problems = served.local("GET", "/v0/admin/health").body["problems"]
    assert any(problem.startswith("spaces/barn/.knowr/config.yaml") for problem in problems), problems


def test_a_role_taken_and_given_back_at_once_forgets_the_picks(serve):
    from tests.test_links import write

    served = serve().start()
    owner = {"Authorization": f"Bearer {served.key}"}
    assert served.cli("sharing", "create", SPACE).returncode == 0
    space = next(one["id"] for one in served.local("GET", "/v0/admin/spaces").body["spaces"] if one["name"] == SPACE)
    served.local("POST", "/v0/admin/users", {"name": "robin", "password": "a long password for robin", "spaces": {SPACE: "contributor"}}, headers=owner)
    robin = {"Authorization": f"Bearer {served.local('POST', '/v0/sign-in', {'name': 'robin', 'password': 'a long password for robin'}).body['key']}"}
    assert served.local("POST", "/v0/admin/clients", {"name": "codex", "device": "barn", "every_space": ["ask"]}, headers=robin).status == 200
    device = next(one for one in served.local("GET", "/v0/admin/devices", headers=robin).body["devices"] if one["name"] == "barn")
    assert served.local("POST", f"/v0/admin/devices/{device['id']}", {"spaces": {SPACE: ["ask", "tell"]}}, headers=robin).status == 200
    write(served, device["space"], "kiln", "k111111", SQLITE)
    page = "pages/reference/kiln.md"
    seen = served.local("GET", f"/v0/admin/sharing/preview?page={page}&device=barn", headers=robin).body
    share = {claim["claim"]: claim["sha256"] for one in seen["pages"] for claim in one["claims"]}
    assert served.local("POST", "/v0/admin/sharing", {"device": "barn", "space": SPACE, "add": [page], "share": share}, headers=robin).status == 200
    shared = lambda: list((served.root / "data" / "shared" / space).glob("d_*.json"))
    assert len(shared()) == 1
    for spaces in ({}, {SPACE: "contributor"}):
        assert served.local("POST", "/v0/admin/users/robin", {"spaces": spaces}, headers=owner).status == 200
        assert shared() == []
    assert served.local("POST", "/v0/admin/sharing", {"device": "barn", "space": SPACE, "add": [page], "share": share}, headers=robin).status == 200
    assert len(shared()) == 1
    assert served.local("DELETE", "/v0/admin/users/robin", headers=owner).status == 200
    assert shared() == [] and "device:" not in (served.root / "data" / "sharing.yaml").read_text(), "all of it goes with the user"


def device_change(*permissions):
    return lambda sharing: sharing.service.change_device(sharing.service.devices.get("laptop2"), {SPACE: list(permissions)})


def role_lost(sharing):
    for spaces in ({}, {sharing.space.id: "manager"}):
        sharing.service.users.change(sharing.owner.user.id, spaces=spaces)
        sharing.share()


def broken_rules(sharing):
    rules = sharing.own("laptop2").root / ".knowr" / "secrets.yaml"
    rules.parent.mkdir(exist_ok=True)
    rules.write_text("rules: 7\n")
    sharing.share()
    assert sharing.said() == {SQLITE}
    rules.unlink()


def cut_off(sharing):
    (sharing.service.shared.folder / sharing.space.id / f"{sharing.laptop.id}.json").write_bytes(b'{"as_of": null, "pages": [{"path": "caf\xc3')


@pytest.mark.parametrize(
    ("events", "picked", "decided"),
    [
        ([device_change("ask"), device_change("ask", "tell")], False, True), ([device_change(), device_change("ask", "tell")], False, True), ([role_lost], False, True),
        ([lambda sharing: sharing.exchange.delete(sharing.space)], False, False), ([lambda sharing: sharing.service.remove_device(sharing.laptop)], False, False),
        ([broken_rules], True, True), ([cut_off], True, True), ([lambda sharing: None], True, True),
    ],
    ids=["read only", "taken", "role", "deleted", "device removed", "unreadable", "cut off", "nothing"],
)  # fmt: skip
def test_what_each_event_does_to_what_was_decided(sharing, events, picked, decided):
    """picked says whether the pages are still shared after it, and decided whether the mode and what's kept back stay."""
    laptop, space = sharing.laptop.id, sharing.space.id
    [_, kept] = sharing.learn(sharing.own("laptop2"), SQLITE, RANGE)
    sharing.pick(PAGE, device=sharing.laptop, keep=[kept])
    sharing.exchange.set_mode(sharing.laptop, SPACE, "ask_first", True)
    for event in events:
        event(sharing)
    sharing.learn(sharing.own("laptop2"), POSTGRES)
    sharing.share()
    found = sharing.service.sharing.decided(laptop, space)
    assert (found.pages == (PAGE,), found.mode == "ask_first", kept in found.kept) == (picked, decided, decided)
    assert found.lost == ((PAGE,) if decided and not picked else ())
    if not decided:
        assert sharing.service.sharing.pairs() == []
        return
    assert sharing.said() == ({SQLITE} if picked else set())
    device = sharing.service.devices.get("laptop2")
    if not picked:
        [page] = sharing.exchange.preview(device, [PAGE], SPACE)["pages"]
        assert [claim["text"] for claim in page["claims"] if claim["kept_back"]] == [RANGE] and [page["path"] for page in sharing.state("laptop2")["lost"]] == [PAGE]
        sharing.pick(PAGE, device=device, keep=[kept])
        assert sharing.said() == {SQLITE, POSTGRES} and sharing.state("laptop2")["lost"] == []
    sharing.learn(sharing.own("laptop2"), FERNS)
    sharing.share()
    assert FERNS not in sharing.said(), "it still asks first"


def test_the_pages_to_pick_again_follow_and_can_be_taken_off(sharing):
    own = sharing.own("laptop2")
    claims = sharing.learn(own, SQLITE)
    [ferns] = sharing.learn(own, FERNS, page=FERN)
    [cones] = sharing.learn(own, RANGE, page=CONES)
    sharing.pick(PAGE, device=sharing.laptop)
    sharing.pick(FERN, device=sharing.laptop, keep=[ferns])
    device_change("ask")(sharing)
    lost = lambda: [page["path"] for page in sharing.state("laptop2")["lost"]]
    assert lost() == [PAGE, FERN]
    sharing.move(own, WHEEL, *claims, cones)
    assert lost() == [WHEEL, FERN]
    sharing.share()
    assert sharing.service.sharing.decided(sharing.laptop.id, sharing.space.id).lost == (WHEEL, FERN)
    device_change("ask", "tell")(sharing)
    sharing.exchange.take(sharing.service.devices.get("laptop2"), SPACE, [WHEEL])
    assert lost() == [FERN] and sharing.said() == set()
    with pytest.raises(SharingError, match="doesn't share"):
        sharing.exchange.take(sharing.service.devices.get("laptop2"), SPACE, [WHEEL])


def test_a_page_to_pick_again_can_be_taken_off_right_after_it_moved(sharing):
    own = sharing.own("laptop2")
    claims = sharing.learn(own, SQLITE)
    sharing.pick(PAGE, device=sharing.laptop)
    for change in (device_change("ask"), device_change("ask", "tell")):
        change(sharing)
    sharing.move(own, WHEEL, *claims)
    assert [page["path"] for page in sharing.state("laptop2")["lost"]] == [WHEEL]
    sharing.exchange.take(sharing.service.devices.get("laptop2"), SPACE, [WHEEL])
    assert sharing.state("laptop2")["lost"] == []


def test_a_page_to_pick_again_isnt_one_thats_shared(sharing):
    own = sharing.own("laptop2")
    claims = sharing.learn(own, SQLITE)
    sharing.learn(own, FERNS, page=FERN)
    sharing.pick(PAGE, device=sharing.laptop)
    for change in (device_change("ask"), device_change("ask", "tell")):
        change(sharing)
    sharing.pick(FERN, device=sharing.service.devices.get("laptop2"))
    sharing.move(own, FERN, *claims)
    assert sharing.state("laptop2")["lost"] == []
    sharing.share()
    decided = sharing.service.sharing.decided(sharing.laptop.id, sharing.space.id)
    assert (decided.pages, decided.lost) == ((FERN,), ()) and FERNS in sharing.said()


def test_nothing_is_kept_of_whats_erased_while_access_is_lost(sharing, monkeypatch):
    from knowr import sharing as module

    [ferns] = sharing.learn(sharing.own("laptop2"), FERNS, page=FERN)
    sharing.pick(FERN, device=sharing.laptop, keep=[ferns])
    device_change("ask")(sharing)
    assert sharing.service.sharing.pairs() != []
    monkeypatch.setattr(module, "known", lambda index, claims: set())
    monkeypatch.setattr(module, "gone", lambda index, pages: {page: [] for page in pages})
    sharing.share()
    assert sharing.service.sharing.pairs() == []


def test_a_claim_can_be_kept_back_while_its_space_cant_be_read(sharing):
    [sqlite, _] = sharing.learn(sharing.own(), SQLITE, RANGE)
    sharing.pick(PAGE)
    (sharing.own().root / ".knowr").mkdir(exist_ok=True)
    (sharing.own().root / ".knowr" / "secrets.yaml").write_text("rules: 7\n")
    kept = sharing.exchange.decide(sharing.here, SPACE, {}, [sqlite])
    assert sharing.said() == {RANGE} and not kept["still_there"]


def test_a_settings_file_that_cant_be_opened_is_a_problem(sharing, monkeypatch):
    path = sharing.own().root / ".knowr" / "config.yaml"
    given = Path.read_text
    monkeypatch.setattr(Path, "read_text", lambda self, *more, **others: (_ for _ in ()).throw(PermissionError(13, "Permission denied")) if self == path else given(self, *more, **others))
    assert "spaces/me/.knowr/config.yaml: can't be opened: Permission denied" in sharing.service.space_problems()
    assert {space["name"] for space in sharing.service.spaces(sharing.owner)} >= {"me"}
    monkeypatch.undo()
    path.unlink()
    assert any(problem.startswith("spaces/me") for problem in sharing.service.space_problems())


def test_a_link_that_goes_takes_its_pages_from_every_space(sharing, monkeypatch):
    service, other = sharing.service, sharing.create("Another Space", laptop2=IN_SPACE)
    service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    for space in (sharing.space, other):
        service.devices.answer(sharing.laptop.id, space.id, "accepted")
        sharing.share()
        sharing.exchange.receive(service.devices.get("laptop2"), space.id, linked_page(SQLITE), "2026-03-04T08:00:00+00:00", service.devices.get("laptop2").terms[space.id])
    monkeypatch.setattr(service.shared, "gather", lambda *_: (_ for _ in ()).throw(ValueError("it can't be read")))
    sharing.exchange.unanswered(sharing.laptop.id)
    assert [service.shared.parts(space.id) for space in (sharing.space, other)] == [{}, {}]


def test_spaces_with_only_shared_pages_have_no_queue_to_distill(serve):
    from knowr import cli

    served = serve().start()
    assert served.cli("sharing", "create", SPACE).returncode == 0
    listed = served.local("GET", "/v0/admin/spaces").body
    assert SPACE in {space["name"] for space in listed["spaces"]} and set(cli._with_queues(listed).values()) == {"me"}
    rebuilt = served.cli("index", "--rebuild")
    assert rebuilt.returncode == 0 and "space me" in rebuilt.stdout, rebuilt.stderr


# What's shared stays right


def linked_page(text: str, claim: str = "k222222", path: str = PAGE) -> list[dict]:
    return [{"path": path, "title": "Kiln app", "changed": "2026-03-04T08:00:00", "sections": [{"path": ["Setup"], "claims": [{"id": claim, "text": text, "strength": "agent", "recorded": "2026-03-04T08:00:00"}]}]}]


def test_a_device_cant_change_what_another_one_shares(sharing):
    def put_together(**texts: str) -> list[tuple[str, str]]:
        parts = {key.replace("_", "-"): {"as_of": None, "pages": linked_page(text)} for key, text in texts.items()}
        copy = together(sharing.space, parts, sharing.here, {})
        return [(claim["id"], claim["text"]) for page in copy["pages"] for section in page["sections"] for claim in section["claims"]]

    assert put_together(d_aaaaaaaaaaaa=SQLITE, d_bbbbbbbbbbbb=SQLITE) == [("k222222", SQLITE)]
    ours, theirs = put_together(**{"d-aaaaaaaaaaaa_linked": POSTGRES, "d_bbbbbbbbbbbb": SQLITE})
    assert ours == ("k222222", SQLITE) and theirs[1] == POSTGRES and theirs[0] != "k222222"
    assert re.fullmatch(r"k[0-9a-hjkmnp-tv-z]{6}", theirs[0])


def test_what_was_shared_before_goes_once_it_looks_like_a_secret(sharing):
    own = sharing.own()
    [code] = sharing.learn(own, "The glaze is GLZ-123456.")
    sharing.pick(PAGE)
    sharing.mode("ask_first")
    sharing.replace(own, code, "The glaze has another number.")
    sharing.share()
    assert sharing.said() == {"The glaze is GLZ-123456."}
    (own.root / ".knowr").mkdir(exist_ok=True)
    (own.root / ".knowr" / "secrets.yaml").write_text("version: 0\nrules:\n  - name: Glaze code\n    id: lab.glaze\n    pattern: '(GLZ-[0-9]{6})'\n    min_entropy: 0\n    confidence: high\n    examples: ['GLZ-123456']\nallow: []\n")
    sharing.share()
    assert sharing.said() == set() and "GLZ" not in str(sharing.state())


def test_nothing_is_kept_of_an_erased_claim(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    file = sharing.service.instance.root / "sharing.yaml"
    assert "sha256" in file.read_text()
    sharing.service.sharing.forget_claims(sharing.here.id, sharing.space.id, lambda claims: set())
    assert "sha256" not in file.read_text() and PAGE in file.read_text()


@pytest.mark.parametrize("permissions", [[], ["ask"]])
def test_a_space_given_back_gets_nothing_until_its_picked_again(sharing, permissions):
    sharing.learn(sharing.own("laptop2"), SQLITE)
    sharing.pick(PAGE, device=sharing.laptop)
    sharing.service.change_device(sharing.laptop, {SPACE: permissions})
    assert sharing.said() == set()
    sharing.learn(sharing.own("laptop2"), RANGE)
    sharing.laptop = sharing.service.change_device(sharing.service.devices.get("laptop2"), {SPACE: None})
    sharing.share()
    assert sharing.said() == set() and sharing.state("laptop2")["pages"] == []


def test_a_role_given_back_gets_nothing_until_its_picked_again(sharing):
    service, space = sharing.service, sharing.space.id
    robin = service.users.add("robin", spaces={space: "contributor"})
    device = service.devices.made(robin, "barn")
    service.devices.set_up(device.id, service.instance.create_space("barn").id)
    service.devices.give(device.id, {space: IN_SPACE})
    device = service.devices.get("barn")
    sharing.learn(service.instance.space(device.space), SQLITE)
    sharing.pick(PAGE, device=device)
    assert sharing.said() == {SQLITE}
    for spaces in ({}, {space: "contributor"}):
        service.users.change(robin.id, spaces=spaces)
        sharing.share()
        assert sharing.said() == set()


def test_what_a_terminal_acts_on_isnt_shared(sharing):
    assert redacted("one\x1b[2Ktwo\u2028three\x9bfour") == "one [2Ktwo three four"


def test_pages_that_arrive_after_access_was_taken_away_are_refused(sharing):
    service = sharing.service
    service.add_client("link", "link", sharing.owner.user, {}, ["copy", "share"], device="laptop2")
    service.devices.answer(sharing.laptop.id, sharing.space.id, "accepted")
    sharing.share()
    before = service.devices.get("laptop2")
    service.change_device(before, {SPACE: []})
    with pytest.raises(SharingError, match="nothing is shared"):
        sharing.exchange.receive(before, sharing.space.id, linked_page(SQLITE), "2026-03-04T08:00:00+00:00", before.terms.get(sharing.space.id))
    assert sharing.said() == set()


# Spaces


def test_names_that_a_shared_space_cant_have(sharing):
    for name in ("me", "Me", "user", "device", "laptop2", SPACE.lower(), "", "a/b", "x" * 60, " - ", "_", "__", "_ _"):
        with pytest.raises(SpaceError):
            sharing.create(name)
    for name in ("Me", "laptop2"):
        with pytest.raises(SpaceError):
            sharing.service.shared.change(sharing.space.id, name)
    assert sharing.service.shared.change(sharing.space.id, "studio notes").name == "studio notes"
    sharing.create("Trip")
    with pytest.raises(SpaceError):
        sharing.service.create_space("trip", None, False, sharing.owner)


def test_a_deleted_space_leaves_the_pages(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    sharing.exchange.delete(sharing.space)
    service = sharing.service
    assert service.shared.all() == [] and service.sharing.pairs() == [] and sharing.space.id not in service.devices.here().spaces and sharing.space.id not in service.users.owner().spaces
    assert not [path for folder in (service.shared.folder, service.shared.cache) for path in folder.rglob("*") if path.is_file()]
    assert sharing.said(sharing.own()) == {SQLITE}


def test_it_all_comes_back_after_a_restart(sharing, instance):
    sharing.learn(sharing.own(), SQLITE)
    sharing.pick(PAGE)
    sharing.service.close()
    sharing.service = serving(instance)
    agent = sharing.agent()
    assert sharing.finds(agent, "glazes", which=SPACE) == [(SPACE, SQLITE)]


# Asking and telling


def test_an_answer_names_each_claim_once(sharing):
    sharing.learn(sharing.own(), SQLITE)
    sharing.learn(sharing.own("laptop2"), "The kiln app keeps glazes in a drawer.")
    sharing.pick(PAGE)
    sharing.pick(PAGE, device=sharing.laptop)
    agent = sharing.agent()
    assert sorted(sharing.finds(agent, "kiln app glazes")) == [(SPACE, "The kiln app keeps glazes in a drawer."), ("me", SQLITE)]
    assert len(sharing.finds(agent, "kiln app glazes", which=SPACE)) == 2, "asked by name, it has all of it"
    assert sharing.finds(Caller(sharing.service.users.owner(), local=True), "kiln app glazes", which=SPACE)


def test_whats_told_to_a_shared_space_stays_in_the_devices_own(sharing):
    agent = sharing.agent()
    space, about = sharing.service.told(SPACE, agent)
    assert (space.name, about.name) == ("me", SPACE)


def test_me_is_the_callers_own_space(sharing):
    agent = sharing.agent()
    assert sharing.service.asked("me", agent)[0].name == "me"
    with pytest.raises(SpaceError):
        sharing.service.rename_space(sharing.own("laptop2"), "me")


def test_a_damaged_file_stops_the_start(sharing):
    from knowr.service import check_files

    service = sharing.service
    for name in ("sharing.yaml", "shared.yaml"):
        path = service.instance.root / name
        before = path.read_text() if path.exists() else None
        path.write_text("version: 0\nsomething: else\n")
        with pytest.raises(StartError, match=name):
            check_files(service.instance, service.users, service.clients, service.devices)
        path.unlink() if before is None else path.write_text(before)


# The commands and the routes


def test_the_commands_share_a_page(served):
    from tests.test_links import write

    write(served, "me", "kiln", "k111111", SQLITE)
    page = "pages/reference/kiln.md"
    refused = served.cli("sharing", "create", "Studio Notes", "--page", page)
    assert refused.returncode != 0 and SQLITE in refused.stdout and "--yes" in refused.stderr
    assert "no shared spaces" in served.cli("sharing").stdout, "nothing is made before a yes"
    made = served.cli("sharing", "create", "Studio Notes", "--page", page, "--yes")
    assert made.returncode == 0 and "shares pages/reference/kiln.md there." in made.stdout, made.stderr
    listed = served.cli("sharing").stdout
    assert "Studio Notes" in listed and page in listed
    assert SQLITE in served.cli("ask", "kiln", "--space", "Studio Notes").stdout
    kept = served.cli("sharing", "keep", "studio notes", "k111111")
    assert kept.returncode == 0 and "Kept back" in served.cli("sharing").stdout, kept.stderr
    assert served.cli("sharing", "approve", "Studio Notes", "k111111").returncode == 0
    assert "Ask first" in served.cli("sharing", "set", "ask_first", "--space", "Studio Notes").stdout
    served.cli("sharing", "keep", "Studio Notes", "k111111")
    refused = served.cli("sharing", "add", "Studio Notes", page)
    assert refused.returncode != 0 and f"Kept back: {SQLITE}" in refused.stdout
    assert served.cli("sharing", "add", "Studio Notes", page, "--yes").returncode == 0
    assert SQLITE not in served.cli("ask", "kiln", "--space", "Studio Notes").stdout, "what was kept back before stays back"
    assert served.cli("sharing", "approve", "Studio Notes", "k111111").returncode == 0
    write(served, "me", "kiln", "k333333", RANGE)
    refused = served.cli("sharing", "set", "automatic", "--space", "Studio Notes")
    assert refused.returncode != 0 and RANGE in refused.stdout and "--yes" in refused.stderr
    assert "Ask first" in served.cli("sharing").stdout
    assert "Automatic" in served.cli("sharing", "set", "automatic", "--space", "Studio Notes", "--yes").stdout
    assert served.cli("sharing", "set", "default", "--space", "Studio Notes").returncode == 0
    assert served.cli("sharing", "set", "off").returncode == 0
    write(served, "me", "kiln", "k444444", POSTGRES)
    refused = served.cli("sharing", "set", "automatic")
    assert refused.returncode != 0 and POSTGRES in refused.stdout and "--yes" in refused.stderr
    assert POSTGRES not in served.cli("ask", "kiln", "--space", "Studio Notes").stdout
    assert served.cli("sharing", "set", "automatic", "--yes").returncode == 0
    assert "no longer shares" in served.cli("sharing", "remove", "Studio Notes", page).stdout
    assert served.cli("sharing", "add", "Studio Notes", page, "--yes").returncode == 0
    refused = served.cli("tell", "--space", "Studio Notes", "x")
    assert refused.returncode != 0
    assert "Deleted" in served.cli("sharing", "delete", "Studio Notes", "--yes").stdout


def test_a_shared_space_is_read_and_searched_like_any_other(served):
    from tests.test_links import write

    write(served, "me", "glazes", "k222222", SQLITE)
    owner = {"Authorization": f"Bearer {served.key}"}
    get = lambda path: served.local("GET", path, headers=owner)
    assert served.cli("sharing", "create", "Studio Notes", "--page", "pages/reference/glazes.md", "--yes").returncode == 0
    space = served.local("GET", "/v0/admin/sharing", headers=owner).body["spaces"][0]["id"]
    listed = {one["name"]: one for one in get("/v0/spaces").body["spaces"]}
    assert listed["Studio Notes"]["pages_only"] and not listed["me"]["pages_only"]
    base = f"/v0/admin/s/{space}/browse"
    assert [page["path"] for page in get(base).body["pages"]] == ["pages/reference/glazes.md"]
    assert SQLITE in str(get(f"{base}/page?path=pages/reference/glazes.md").body)
    assert get(f"{base}/claims/k222222").body["sources"][0]["label"] == HERE
    assert SQLITE in str(get(f"{base}/search?q=glazes").body)
    for path in (f"/v0/admin/s/{space}/changes", f"/v0/admin/s/{space}/settings"):
        assert get(path).status == 403 and "only read" in get(path).body["error"], path


def test_a_space_can_be_made_while_pages_go_to_spaces(sharing):
    done, failed = threading.Event(), []

    def rounds():
        while not done.is_set():
            sharing.service.exchange.gather()

    turns = threading.Thread(target=rounds)
    turns.start()
    try:
        for number in range(12):
            try:
                sharing.create(f"Boat Plans {number}")
            except Exception as error:
                failed.append(error)
    finally:
        done.set()
        turns.join()
    assert not failed
