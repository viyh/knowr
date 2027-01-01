"""Sharing between two knowrs: nothing goes either way before both have it as accepted, and then the pages of each follow."""

import json
import re
import threading
import time
from types import SimpleNamespace

import pytest

from knowr import cli, exchange, links
from knowr.callers import Caller
from knowr.client import RemoteClient, ServiceError, Unreachable, _checked
from tests.conftest import serving
from tests.test_activity import soon
from tests.test_links import spied, write
from tests.test_sharing import FERNS, PAGE, POSTGRES, RANGE, SPACE, SQLITE, Sharing

KILN = "pages/reference/kiln.md"
SCREENS = "The kiln app has nine screens."


class Laptop(Sharing):
    """A knowr on laptop2, linked to one that keeps a shared space."""

    def __init__(self, service, server):
        self.service, self.server = service, server
        self.owner = Caller(service.users.owner(), local=True)
        self.token = server.client("link", type="link", device="laptop2", permissions=["copy", "share"])
        write(server, "me", "kiln", "k111111", SCREENS)
        made = server.cli("sharing", "create", SPACE, "--with", "laptop2", "--page", KILN, "--yes")
        assert made.returncode == 0 and "laptop2 gets nothing until you accept it there" in made.stdout, made.stderr
        [self.space] = [service.links.offered() for _ in (service.links.add(f"http://127.0.0.1:{server.port}", self.token), service.links.update())][-1]

    def accept(self) -> None:
        self.service.links.answer(self.space.id, True)

    def share(self) -> None:
        self.service.exchange.gather()
        self.service.links.update()

    def there(self) -> dict:
        """The space as the knowr that keeps it shows it."""
        return self.server.local("GET", "/v0/admin/sharing").body["spaces"][0]

    def said(self, space=None) -> set[str]:
        """What the space has where it's kept."""
        if space:
            return super().said(space)
        found = set()
        for page in self.there()["pages"]:
            shown = self.server.local("GET", f"/v0/admin/s/{self.space.id}/browse/page?path={page['path']}").body
            found |= {item["text"] for section in shown["sections"] for item in section["items"] if item["type"] == "claim"}
        return found

    def copied(self) -> set[str]:
        """What this knowr's copy of the space has."""
        [copy] = self.service.links.copies()
        with copy.index.reading() as snapshot:
            return {text for (text,) in snapshot.con.execute("SELECT text FROM current_claim").fetchall()}


@pytest.fixture
def laptop(instance, serve):
    service = serving(instance)
    yield Laptop(service, serve(KNOWR_UPKEEP_INTERVAL="1").start())
    service.close()


def post(laptop, **body) -> tuple[int, str]:
    """What the knowr that keeps the space answers to pages from the laptop."""
    listed = laptop.server.http("GET", "/v0/spaces", token=laptop.token).body["spaces"]
    term = {"term": space["sharing"]["term"] for space in listed if space["id"] == laptop.space.id and space["sharing"]["term"]}
    answer = laptop.server.http("POST", f"/v0/s/{laptop.space.id}/share", {"pages": [], "as_of": "2026-03-04T08:00:00Z", **term, **body}, token=laptop.token)
    return answer.status, answer.body.get("error", "")


def page(text: str, path: str = PAGE, claim: str = "k222222", **more) -> dict:
    return {"path": path, "title": "Kiln app", "changed": "2026-03-04T08:00:00", "sections": [{"path": ["Setup"], "claims": [{"id": claim, "text": text, "strength": "agent", "recorded": "2026-03-04T08:00:00", **more}]}]}


def test_nothing_is_sent_or_received_before_its_accepted(laptop, monkeypatch):
    asked = spied(monkeypatch)
    laptop.learn(laptop.own(), SQLITE)
    for _ in range(2):
        laptop.share()
    assert set(asked) == {("spaces",)} and laptop.service.links.copies() == []
    [offer] = laptop.service.exchange.shown(laptop.owner.user)["offers"]
    assert (offer["name"], offer["pages"], offer["claims"], offer["permissions"]) == (SPACE, 1, 1, ["ask", "tell"])
    offers = laptop.server.http("GET", "/v0/spaces", token=laptop.token).body
    assert SCREENS not in json.dumps(offers) and "Kiln" not in json.dumps(offers)
    assert post(laptop, pages=[page(SQLITE)])[0] in (403, 404)
    assert laptop.server.http("GET", f"/v0/s/{laptop.space.id}/copy", token=laptop.token).status == 404
    assert [device["answer"] for device in laptop.there()["devices"]] == [None, "offered"]
    laptop.accept()
    assert laptop.copied() == {SCREENS} and laptop.said() == {SCREENS}, "accepting shares no page of the laptop's"
    assert [device["answer"] for device in laptop.there()["devices"]] == [None, "accepted"]


def test_pages_go_both_ways_and_follow(laptop):
    laptop.accept()
    [sqlite] = laptop.learn(laptop.own(), SQLITE)
    laptop.learn(laptop.own(), FERNS, page="pages/reference/ferns.md")
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.said() == laptop.copied() == {SCREENS, SQLITE}
    assert {page["path"]: page["devices"] for page in laptop.there()["pages"]}[PAGE] == ["laptop2"]
    laptop.replace(laptop.own(), sqlite, POSTGRES)
    write(laptop.server, "me", "kiln", "k333333", RANGE)
    laptop.share()
    assert soon(lambda: laptop.said() == {POSTGRES, RANGE}), "what changes on its own pages goes there soon"
    laptop.share()
    assert laptop.copied() == {POSTGRES, RANGE}
    laptop.exchange.take(laptop.here, laptop.space.id, [PAGE])
    laptop.share()
    assert laptop.said() == {RANGE}


def test_the_laptop_answers_from_both(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    laptop.share()
    agent = laptop.agent()
    assert sorted(laptop.finds(agent, "kiln app")) == [(SPACE, SCREENS), ("me", SQLITE)], "its own claim is there once"
    space, about = laptop.service.told(SPACE, agent)
    assert (space.name, about.name) == ("me", SPACE)


def test_its_only_sent_when_it_changed(laptop, monkeypatch):
    laptop.accept()
    asked = spied(monkeypatch)
    sent = lambda: [parts for parts in asked if parts[-1] == "share"]
    laptop.share()
    assert sent() == []
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    for _ in range(4):
        laptop.share()
    assert len(sent()) == 1


def test_only_what_was_picked_is_sent_and_redacted(laptop, monkeypatch):
    laptop.accept()
    sent = []
    given = RemoteClient.post
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, **more: sent.append(json.dumps(more["body"])) or given(self, *parts, **more))
    [_, kept] = laptop.learn(laptop.own(), "Ask robin@example.com about the kiln app's cones.", SQLITE)
    laptop.learn(laptop.own(), FERNS, page="pages/reference/ferns.md")
    laptop.pick(PAGE, keep=[kept])
    laptop.share()
    assert len(sent) == 1 and "[redacted email address]" in sent[0]
    assert "example.com" not in sent[0] and SQLITE not in sent[0] and FERNS not in sent[0]


def test_leaving_takes_everything_back(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.service.links.answer(SPACE, False) == (SPACE, True)
    assert laptop.said() == {SCREENS} and laptop.service.links.copies() == [] and laptop.service.sharing.pairs() == []
    laptop.share()
    assert laptop.said() == {SCREENS} and laptop.service.links.copies() == []
    laptop.accept()
    laptop.share()
    assert laptop.said() == {SCREENS} == laptop.copied(), "the pages picked before aren't shared by accepting again"


def test_read_only_takes_the_laptops_pages_out(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.server.cli("device", "set", "laptop2", "--space", SPACE, "--allow", "ask").returncode == 0
    assert laptop.said() == {SCREENS}
    laptop.share()
    assert laptop.copied() == {SCREENS} and "read only" in laptop.state()["not_shared"]
    assert post(laptop, pages=[page(SQLITE)])[0] == 403


def test_a_space_taken_away_goes_from_the_laptop(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.server.cli("device", "set", "laptop2", "--no-space", SPACE).returncode == 0
    laptop.share()
    assert laptop.said() == {SCREENS} and laptop.service.links.copies() == []


def allow(laptop, *permissions: str) -> None:
    """Changes what the laptop can do in the space, where that's kept."""
    given = [word for one in permissions for word in ("--allow", one)] or []
    done = laptop.server.cli("device", "set", "laptop2", *(["--space", SPACE, *given] if permissions else ["--no-space", SPACE]))
    assert done.returncode == 0, done.stderr


def the_link(laptop, *change: str) -> None:
    [link] = [client["name"] for client in laptop.server.local("GET", "/v0/admin/clients").body["clients"] if client["type"] == "link"]
    done = laptop.server.cli("client", *change[:1], link, *change[1:])
    assert done.returncode == 0, done.stderr


def seen(change):
    """Makes a change that the laptop hears of before it's undone."""
    return lambda laptop, patch: [(step(laptop), laptop.share()) for step in change]


def unseen(change):
    """Makes a change that's undone while the laptop is off."""
    return lambda laptop, patch: [step(laptop) for step in change]


READ_ONLY = (lambda laptop: allow(laptop, "ask"), lambda laptop: allow(laptop, "ask", "tell"))
TAKEN = (lambda laptop: allow(laptop), lambda laptop: allow(laptop, "ask", "tell"))
LINK_LOST = (lambda laptop: the_link(laptop, "set", "--no-space", SPACE), lambda laptop: the_link(laptop, "set", "--space", SPACE, "--allow", "copy", "--allow", "share"))


def new_token(laptop, patch):
    the_link(laptop, "regenerate")
    laptop.share()


def joined(laptop, patch):
    laptop.server.client("again", type="link", device="laptop2", permissions=["copy", "share"])


def expired(laptop, patch):
    """The link's token went unused for too long."""
    file = laptop.server.root / "data" / "clients.yaml"
    file.write_text(re.sub("(created|last_used): .*", r"\1: '2020-01-01T00:00:00+00:00'", file.read_text()))
    allow(laptop, "ask", "tell")
    laptop.share()


def new_term(laptop, patch):
    """The knowr that keeps the space was restored from before it last changed what the laptop can do."""
    file = laptop.server.root / "data" / "devices.yaml"
    file.write_text(re.sub("term: t_.*", "term: t_aaaaaaaaaaaa", file.read_text()))


def away(laptop, patch):
    with patch.context() as off:
        off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        laptop.share()


def broken(laptop, patch):
    mend = unreadable(laptop)
    laptop.share()
    mend()


def older(laptop, patch):
    """The laptop was restored, and the space has nothing that it has."""
    assert post(laptop, pages=[page(FERNS, claim="k999999")], as_of="2099-01-01T00:00:00Z")[0] == 200
    file = next((laptop.server.root / "data" / "shared").rglob("*-linked.json"))
    file.write_text(json.dumps(json.loads(file.read_text()) | {"as_of": "2099-01-01T00:00:00+00:00"}))
    laptop.share()
    assert laptop.said() == {SCREENS} and "something newer" in laptop.exchange.problems()[0]


def no_answer(laptop, patch):
    """The other knowr takes in that nothing is shared, but its answer is lost."""
    given = RemoteClient.post

    def lost(self, *parts, **more):
        given(self, *parts, **more)
        raise Unreachable("it went off")

    [shared] = [claim["claim"] for claim in laptop.state()["shared"]]
    with patch.context() as off:
        off.setattr(RemoteClient, "post", lost)
        laptop.keep(shared)
    assert laptop.said() == {SCREENS}
    laptop.approve(shared)


def damaged(laptop, patch):
    next((laptop.server.root / "data" / "shared").rglob("*-linked.json")).write_text('{"as_of": "2026-')
    assert laptop.server.http("GET", "/v0/spaces", token=laptop.token).status == 200


@pytest.mark.parametrize(
    ("event", "picked", "decided"),
    [
        (seen(READ_ONLY), False, True), (unseen(READ_ONLY), False, True), (seen(TAKEN), False, True), (unseen(TAKEN), False, True),
        (seen(LINK_LOST), False, True), (unseen(LINK_LOST), False, True), (new_token, False, True), (joined, False, True), (expired, False, True), (new_term, False, True),
        (lambda laptop, patch: laptop.service.links.answer(SPACE, False), False, False),
        (lambda laptop, patch: laptop.service.links.remove(laptop.service.links.all()[0].id), False, False),
        (away, True, True), (broken, True, True), (older, True, True), (no_answer, True, True), (damaged, True, True),
    ],
    ids=["read only", "read only while off", "taken", "taken while off", "link", "link while off", "new token", "joined", "expired", "restored", "left", "unlinked", "away", "unreadable", "older", "no answer", "damaged"],
)  # fmt: skip
def test_what_each_event_does_to_what_was_decided(laptop, monkeypatch, event, picked, decided):
    """picked says whether the pages are still shared after it, and decided whether the mode and what's kept back stay."""
    laptop.accept()
    [_, kept] = laptop.learn(laptop.own(), SQLITE, RANGE)
    laptop.pick(PAGE, keep=[kept])
    laptop.mode("ask_first")
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE}
    event(laptop, monkeypatch)
    laptop.learn(laptop.own(), POSTGRES)
    for _ in range(3):
        laptop.share()
    found = laptop.service.sharing.decided(laptop.here.id, laptop.space.id)
    assert (found.pages == (PAGE,), found.mode == "ask_first", kept in found.kept) == (picked, decided, decided)
    assert laptop.said() == ({SCREENS, SQLITE} if picked else {SCREENS}) and found.lost == ((PAGE,) if decided and not picked else ())
    if laptop.service.links.offered():
        laptop.accept()
        laptop.share()
        assert laptop.said() == {SCREENS}, "a yes to the space shares nothing"
    if picked or not laptop.service.links.copies():
        return
    assert [page["path"] for page in laptop.state()["lost"]] == ([PAGE] if decided else [])
    marked = [claim["text"] for one in laptop.exchange.preview(laptop.here, [PAGE], SPACE)["pages"] for claim in one["claims"] if claim["kept_back"]]
    assert marked == ([RANGE] if decided else [])
    laptop.pick(PAGE, keep=[kept])
    laptop.learn(laptop.own(), FERNS)
    laptop.share()
    assert (laptop.said() == {SCREENS, SQLITE, POSTGRES}) == decided and laptop.state()["lost"] == []


@pytest.mark.parametrize("stop", ["page", "claim", "mode"])
def test_a_restored_laptop_doesnt_share_again_what_was_stopped(laptop, stop):
    laptop.accept()
    other = "pages/reference/ferns.md"
    [sqlite] = laptop.learn(laptop.own(), SQLITE)
    laptop.learn(laptop.own(), FERNS, page=other)
    laptop.pick(PAGE)
    laptop.pick(other)
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, FERNS}
    file = laptop.service.instance.root / "sharing.yaml"
    backup = file.read_text()
    if stop == "page":
        laptop.exchange.take(laptop.here, SPACE, [PAGE])
    elif stop == "claim":
        laptop.keep(sqlite)
    else:
        laptop.mode("ask_first")
    laptop.share()
    left = {SCREENS, SQLITE, FERNS} if stop == "mode" else {SCREENS, FERNS}
    assert laptop.said() == left and laptop.service.sharing.decided(laptop.here.id, laptop.space.id).asked == ()
    file.write_text(backup)
    laptop.learn(laptop.own(), RANGE)
    for _ in range(2):
        laptop.share()
    assert laptop.said() == {SCREENS} and [page["path"] for page in laptop.state()["lost"]] == [PAGE, other]
    laptop.pick(other)
    laptop.share()
    assert laptop.said() == {SCREENS, FERNS}


@pytest.mark.parametrize("less", ["mode", "claim", "page", "page while off"])
def test_a_page_added_soon_after_sharing_less_leaves_the_others(laptop, monkeypatch, less):
    laptop.accept()
    pages = [PAGE, *(f"pages/reference/{name}.md" for name in ("ferns", "glazes", "wheel"))]
    learnt = [laptop.learn(laptop.own(), text, page=path) for path, text in zip(pages, (SQLITE, FERNS, RANGE, POSTGRES), strict=True)]
    for path in pages[:3]:
        laptop.pick(path)
    laptop.share()
    if less == "mode":
        laptop.mode("ask_first")
    elif less == "claim":
        laptop.keep(*learnt[0])
    elif less == "page":
        laptop.exchange.take(laptop.here, SPACE, [PAGE])
    else:
        with monkeypatch.context() as off:
            off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
            laptop.exchange.take(laptop.here, SPACE, [PAGE])
    if less in ("mode", "page while off"):
        laptop.share()
    laptop.pick(pages[3])
    left = {SCREENS, FERNS, RANGE, POSTGRES} | ({SQLITE} if less == "mode" else set())
    for _ in range(3):
        laptop.share()
        assert laptop.said() == left and laptop.state()["lost"] == []


def test_a_term_that_comes_while_a_page_is_added_leaves_the_others(laptop, monkeypatch):
    laptop.accept()
    pages = [PAGE, "pages/reference/ferns.md", "pages/reference/glazes.md"]
    for path, text in zip(pages, (SQLITE, FERNS, RANGE), strict=True):
        laptop.learn(laptop.own(), text, page=path)
    for path in pages[:2]:
        laptop.pick(path)
    laptop.share()
    laptop.mode("ask_first")
    add = laptop.service.sharing.add

    def later(*given):
        during = threading.Thread(target=laptop.service.links.update, daemon=True)
        during.start()
        during.join(20)
        add(*given)

    with monkeypatch.context() as patched:
        patched.setattr(laptop.service.sharing, "add", later)
        laptop.pick(pages[2])
    for _ in range(2):
        laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, FERNS, RANGE} and laptop.state()["lost"] == []


def test_a_thread_that_cant_start_doesnt_keep_later_stops_from_being_told(laptop, monkeypatch):
    laptop.accept()
    other = "pages/reference/ferns.md"
    laptop.learn(laptop.own(), SQLITE)
    laptop.learn(laptop.own(), FERNS, page=other)
    laptop.pick(PAGE)
    laptop.pick(other)
    laptop.share()
    start = threading.Thread.start

    def full(self):
        if self.name == "link":
            raise RuntimeError("can't start new thread")
        start(self)

    with monkeypatch.context() as patched, pytest.raises(RuntimeError, match="new thread"):
        patched.setattr(threading.Thread, "start", full)
        laptop.exchange.take(laptop.here, SPACE, [PAGE])
    assert not laptop.exchange.take(laptop.here, SPACE, [other])["still_there"] and laptop.said() == {SCREENS}


def test_a_restored_laptop_asks_again_after_the_default_let_less_go(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    root = laptop.service.instance.root
    backup = {root / name: (root / name).read_text() for name in ("sharing.yaml", "config.yaml")}
    laptop.exchange.less_by_default()
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE} and laptop.state()["lost"] == []
    for path, text in backup.items():
        path.write_text(text)
    laptop.learn(laptop.own(), RANGE)
    for _ in range(2):
        laptop.share()
    assert laptop.said() == {SCREENS} and [page["path"] for page in laptop.state()["lost"]] == [PAGE]


def test_changing_the_default_asks_for_other_terms(serve):
    server, away = serve(KNOWR_UPKEEP_INTERVAL="1").start(), serve(KNOWR_UPKEEP_INTERVAL="1").start()
    assert server.cli("sharing", "create", SPACE, "--with", "laptop2").returncode != 0
    token = server.client("link", type="link", device="laptop2", permissions=["copy", "share"])
    assert server.cli("sharing", "create", SPACE, "--with", "laptop2").returncode == 0
    assert away.local("POST", "/v0/admin/links", {"url": f"http://127.0.0.1:{server.port}", "token": token}).status == 200
    assert away.cli("sharing", "accept", SPACE, "--yes").returncode == 0
    write(away, "me", "kiln", "k111111", SQLITE)
    added = away.cli("sharing", "add", SPACE, KILN, "--yes")
    assert added.returncode == 0, added.stderr
    term = lambda served, file: re.search(r"\bterm: (t_\w+)", (served.root / "data" / file).read_text())[1]
    shared = lambda: SQLITE in server.cli("ask", "kiln", "--space", SPACE).stdout
    assert soon(shared)
    before = term(server, "devices.yaml")
    assert term(away, "sharing.yaml") == before
    assert away.cli("sharing", "set", "ask_first").returncode == 0
    assert soon(lambda: term(server, "devices.yaml") == term(away, "sharing.yaml") != before) and shared()


def test_stops_during_a_hang_wait_together(laptop, monkeypatch):
    laptop.accept()
    asked = []
    monkeypatch.setattr(links, "SOON", 0.1)
    monkeypatch.setattr(laptop.service.links, "_bring", lambda link: asked.append(link.id))
    with laptop.service.links._updating:
        before = threading.active_count()
        for _ in range(5):
            laptop.service.links.bring(laptop.space.id)
        assert threading.active_count() == before + 1 and asked == []
    assert soon(lambda: len(asked) == 1)
    monkeypatch.setattr(links, "SOON", 5)
    laptop.service.links.bring(laptop.space.id)
    assert len(asked) == 2


def test_what_stays_shared_does_so_when_the_answer_to_a_stop_is_lost(laptop, monkeypatch):
    laptop.accept()
    pages = [f"pages/reference/{name}.md" for name in ("ferns", "glazes", "wheel")]
    for path, text in zip(pages, (FERNS, RANGE, POSTGRES), strict=True):
        laptop.learn(laptop.own(), text, page=path)
        laptop.pick(path)
    laptop.share()
    given = RemoteClient.post

    def lost(self, *parts, **more):
        given(self, *parts, **more)
        raise Unreachable("it went off")

    with monkeypatch.context() as off:
        off.setattr(RemoteClient, "post", lost)
        laptop.exchange.take(laptop.here, SPACE, pages[:1])
    with monkeypatch.context() as off:
        off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        laptop.exchange.take(laptop.here, SPACE, pages[1:2])
    laptop.share()
    laptop.share()
    assert laptop.said() == {SCREENS, POSTGRES} and laptop.state()["lost"] == []
    assert laptop.service.sharing.decided(laptop.here.id, laptop.space.id).asked == ()


@pytest.mark.parametrize("stop", ["take", "leave"])
def test_a_knowr_that_hangs_holds_up_nothing_here(laptop, monkeypatch, stop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    laptop.share()
    going = threading.Event()
    given = RemoteClient.request

    def hangs(self, *parts, **more):
        going.wait(20)
        return given(self, *parts, **more)

    monkeypatch.setattr(links, "SOON", 0.3)
    monkeypatch.setattr(RemoteClient, "request", hangs)
    stuck = threading.Thread(target=laptop.service.links.update, daemon=True)
    stuck.start()
    began = time.monotonic()
    with laptop.service.gate:
        if stop == "take":
            assert laptop.exchange.take(laptop.here, SPACE, [PAGE])["still_there"]
        else:
            assert laptop.service.links.answer(SPACE, False) == (SPACE, False) and laptop.service.links.copies() == []
    laptop.service.gate.close()
    assert laptop.service.gate.wait() and time.monotonic() - began < 5, "read-only mode doesn't wait for it either"
    laptop.service.gate.open()
    going.set()
    stuck.join(20)
    assert soon(lambda: laptop.said() == {SCREENS})
    laptop.share()
    assert laptop.said() == {SCREENS} and laptop.service.sharing.decided(laptop.here.id, laptop.space.id).pages == ()


def test_a_yes_right_after_leaving_isnt_undone(laptop, monkeypatch):
    laptop.accept()
    said, given = [], RemoteClient.post
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, body: said.append(body.get("answer")) or given(self, *parts, body=body))
    monkeypatch.setattr(links, "SOON", 0.2)
    threads = set(threading.enumerate())
    with laptop.service.links._updating:
        assert laptop.service.links.answer(SPACE, False) == (SPACE, False)
        laptop.service.links._note(laptop.service.links.all()[0].id, laptop.space.id, "accepted")
    for thread in set(threading.enumerate()) - threads:
        thread.join(10)
    assert said == [] and laptop.service.links.accepted() == {laptop.space.id}
    laptop.share()
    assert laptop.copied() == {SCREENS}


def test_picking_a_page_doesnt_bring_back_those_from_before(laptop):
    laptop.accept()
    other = "pages/reference/ferns.md"
    laptop.learn(laptop.own(), SQLITE)
    laptop.learn(laptop.own(), FERNS, page=other)
    laptop.pick(PAGE)
    laptop.share()
    for step in READ_ONLY:
        step(laptop)
    laptop.service.gate.close()
    laptop.service.links.update()
    laptop.service.gate.open()
    laptop.learn(laptop.own(), RANGE)
    laptop.pick(other)
    assert [page["path"] for page in laptop.state()["pages"]] == [other] and [page["path"] for page in laptop.state()["lost"]] == [PAGE]
    laptop.share()
    assert laptop.said() == {SCREENS, FERNS}


@pytest.mark.parametrize("mode", ["automatic", "ask_first"])
@pytest.mark.parametrize("stops", [True, False])
def test_it_says_when_older_text_is_still_there(laptop, monkeypatch, stops, mode):
    laptop.accept()
    [sqlite] = laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.mode(mode)
    laptop.share()
    laptop.share()
    laptop.rewrite(laptop.own(), PAGE, SQLITE, POSTGRES)
    with monkeypatch.context() as off:
        off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        gone = laptop.exchange.take(laptop.here, SPACE, [PAGE]) if stops else laptop.exchange.decide(laptop.here, SPACE, {}, [sqlite])
        assert gone["still_there"] and laptop.said() == {SCREENS, SQLITE}
    laptop.share()
    assert laptop.said() == {SCREENS}


def test_it_says_when_the_text_that_a_kept_claim_replaced_is_still_there(laptop, monkeypatch):
    laptop.accept()
    [sqlite] = laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    laptop.share()
    [postgres] = laptop.replace(laptop.own(), sqlite, POSTGRES)
    with monkeypatch.context() as off:
        off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        assert laptop.exchange.decide(laptop.here, SPACE, {}, [postgres])["still_there"]
    laptop.share()
    assert laptop.said() == {SCREENS}


def test_access_that_changes_while_pages_are_sent_refuses_them(laptop, monkeypatch):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    given = RemoteClient.post

    def slow(self, *parts, **more):
        if parts[-1] == "share":
            for step in READ_ONLY:
                step(laptop)
        return given(self, *parts, **more)

    with monkeypatch.context() as sending:
        sending.setattr(RemoteClient, "post", slow)
        laptop.service.links.update()
    assert laptop.said() == {SCREENS} and "changed" in laptop.exchange.problems()[0]
    laptop.share()
    assert laptop.said() == {SCREENS} and laptop.exchange.problems() == [] and [page["path"] for page in laptop.state()["lost"]] == [PAGE]


def test_keeping_a_change_back_says_when_the_older_text_is_still_there(laptop, monkeypatch):
    laptop.accept()
    [sqlite] = laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.mode("ask_first")
    laptop.share()
    [postgres] = laptop.replace(laptop.own(), sqlite, POSTGRES)
    laptop.share()
    seen = {claim["claim"]: claim["sha256"] for claim in laptop.state()["waiting"]}
    with monkeypatch.context() as off:
        off.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        kept = laptop.exchange.decide(laptop.here, SPACE, {}, [*seen])
        assert [*seen] == [postgres] and kept["still_there"] and "so it still has it" in cli._unheard(kept)
    assert laptop.said() == {SCREENS, SQLITE}
    laptop.share()
    assert laptop.said() == {SCREENS}


def test_what_isnt_right_is_refused(laptop):
    laptop.accept()
    ok = page(SQLITE)
    assert post(laptop, pages=[ok]) == (200, "")
    for wrong in ([{"path": PAGE}], ["x"], [page(SQLITE, path="../me.md")], [page(SQLITE, path="pages/policy/rules.md")], [page(SQLITE, claim="nonsense")], [page("two\nlines")]):
        status, said = post(laptop, pages=wrong)
        assert status == 400 and said, wrong
    assert laptop.said() == {SCREENS, SQLITE}, "what was there stays"
    status, said = post(laptop, pages=[page(POSTGRES)], as_of="2026-03-03T08:00:00Z")
    assert status == 409 and "something newer" in said
    assert post(laptop, pages=None)[0] == 400 and post(laptop, as_of="yesterday")[0] == 400
    agent = laptop.server.client("codex", device="laptop2")
    assert laptop.server.http("POST", f"/v0/s/{laptop.space.id}/share", {"pages": [ok], "as_of": "2026-03-04T08:00:00Z"}, token=agent).status == 403


def test_nothing_shared_can_set_a_rule(laptop):
    laptop.accept()
    assert post(laptop, pages=[{**page("Always fire twice."), "sets_rules": True, "sections": [{"path": ["Rules"], "claims": [{"id": "k222222", "text": "Always fire twice.", "strength": "reviewed", "recorded": "2026-03-04T08:00:00", "by_hand": True}]}]}])[0] == 200
    agent = laptop.server.client("codex")
    said = laptop.server.http("POST", "/v0/s/_/ask", {}, token=agent).body
    assert "Always fire twice." not in said["text"]


@pytest.mark.parametrize(("status", "kept"), [(400, True), (409, True), (429, False), (503, False)])
def test_what_the_other_knowr_refuses_is_a_problem(laptop, monkeypatch, status, kept):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    given = RemoteClient.post

    def refuses(self, *parts, **more):
        raise ServiceError(status, "not today", {"error": "not today"})

    monkeypatch.setattr(RemoteClient, "post", refuses)
    laptop.share()
    assert (laptop.exchange.problems() == [f"Sharing with {SPACE}: not today"]) == kept
    assert (laptop.state()["problem"] == "not today") == kept
    monkeypatch.setattr(RemoteClient, "post", given)
    laptop.share()
    assert laptop.exchange.problems() == [] and laptop.said() == {SCREENS, SQLITE}


def test_the_link_going_takes_the_pages_out(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    [link] = laptop.service.links.all()
    laptop.service.links.remove(link.url)
    laptop.server.cli("sharing", "set", "automatic", "--space", SPACE)
    assert laptop.said() == {SCREENS} and laptop.service.sharing.pairs() == []


def test_a_new_link_has_to_be_accepted_again(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    copy = lambda token: laptop.server.http("GET", f"/v0/s/{laptop.space.id}/copy", token=token).status
    assert copy(laptop.token) == 200
    laptop.service.links.remove(laptop.service.links.all()[0].url)
    laptop.token = laptop.server.client("link", type="link", device="laptop2", permissions=["copy", "share"])
    assert laptop.said() == {SCREENS}, "what it shared before goes, without a new yes"
    assert copy(laptop.token) in (403, 404) and post(laptop, pages=[page(SQLITE)])[0] in (403, 404)
    laptop.service.links.add(f"http://127.0.0.1:{laptop.server.port}", laptop.token)
    laptop.service.links.update()
    [offer] = laptop.service.links.offered()
    assert (offer.pages, offer.claims, offer.permissions, offer.declined) == (1, 1, ("ask", "tell"), False)
    laptop.accept()
    laptop.share()
    assert laptop.copied() == laptop.said() == {SCREENS}


def test_a_new_token_or_second_link_has_to_be_accepted_again(laptop):
    copy = lambda token: laptop.server.http("GET", f"/v0/s/{laptop.space.id}/copy", token=token).status
    laptop.accept()
    second = laptop.server.client("again", type="link", device="laptop2", permissions=["copy", "share"])
    assert copy(second) in (403, 404) and copy(laptop.token) in (403, 404)
    laptop.share()
    assert laptop.service.links.copies() == [] and [offer.name for offer in laptop.service.links.offered()] == [SPACE]
    laptop.accept()
    assert copy(laptop.token) == 200
    made = laptop.server.cli("client", "regenerate", "laptop2-again")
    assert made.returncode == 0 and copy(made.stdout.strip()) in (403, 404), made.stderr


def test_a_restored_device_is_offered_the_space_again(laptop):
    """One restored from a backup from before its yes has the space as not accepted, though the other knowr does."""
    links = laptop.service.instance.root / "links.yaml"
    before = links.read_text()
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE}
    links.write_text(before)
    laptop.service.links.update()
    [offer] = laptop.service.links.offered()
    assert (offer.pages, offer.claims, offer.permissions, offer.declined) == (1, 1, ("ask", "tell"), False)
    assert laptop.said() == {SCREENS} and laptop.service.links.copies() == []
    assert [device["answer"] for device in laptop.there()["devices"]] == [None, "offered"]


@pytest.mark.parametrize(
    "pages",
    [
        [{"path": KILN, "title": "Kiln app", "changed": 5, "sections": []}],
        [{"path": KILN, "title": "Kiln\napp", "changed": "2026-03-04T08:00:00", "sections": []}],
        [page(SQLITE), page(SQLITE, claim="k333333")],
        [page(SQLITE), page(SQLITE, path=KILN)],
        [page(SQLITE, path=[PAGE])],
        [page(SQLITE, claim=["k222222"])],
        [page("The kiln app \ud800.")],
        [page(SQLITE, recorded="2026-13-04T08:00:00")],
        [page(SQLITE, recorded="0001-01-01T00:00:00")],
        [page(SQLITE) | {"changed": "2026-02-30T08:00:00"}],
        [page(SQLITE, **{"from": "2026-02-30"})],
        [page(SQLITE, until="soon")],
    ],
)
def test_pages_that_arent_right_change_nothing(laptop, pages):
    laptop.accept()
    assert post(laptop, pages=[page(SQLITE)])[0] == 200
    assert post(laptop, pages=pages)[0] == 400
    assert laptop.said() == {SCREENS, SQLITE}
    assert laptop.server.http("GET", f"/v0/s/{laptop.space.id}/copy", token=laptop.token).status == 200


def test_many_pages_go_at_once(laptop):
    laptop.accept()
    text = "glaze" * 20000
    pages = [page(text, f"pages/reference/kiln/{number:04}.md", f"k{number:06}") for number in range(90)]
    assert len(json.dumps(pages)) > 8 * 1024 * 1024
    assert post(laptop, pages=pages) == (200, "")


def test_a_copy_goes_in_read_only_mode_too(laptop):
    laptop.accept()
    laptop.share()
    assert laptop.copied() == {SCREENS}
    laptop.service.gate.close()
    taken = laptop.server.local("POST", "/v0/admin/devices/laptop2", {"spaces": {laptop.space.id: []}})
    assert taken.status == 200, taken.body
    laptop.service.links.update()
    assert laptop.service.links.copies() == []
    laptop.service.gate.open()
    laptop.service.links.update()
    assert laptop.service.links.all()[0].accepted == ()


def test_a_name_that_two_knowrs_offer_needs_an_id():
    offers = [{"id": space, "name": SPACE, "kind": "shared", "kept_on": kept_on} for space, kept_on in (("s_aaaaaaaaaaaa", "desk"), ("s_bbbbbbbbbbbb", "barn"))]
    client = SimpleNamespace(get=lambda *_: {"offers": offers})
    with pytest.raises(cli.UsageError, match="use its ID: s_aaaaaaaaaaaa, s_bbbbbbbbbbbb"):
        cli._answer_offer(client, SimpleNamespace(action="accept", space=SPACE, yes=True))


def test_a_space_that_devices_tell_directly_says_why_no_pages_go_there(laptop):
    assert laptop.server.cli("space", "create", "crew", "--device", "laptop2").returncode == 0
    laptop.service.links.update()
    laptop.service.links.answer("crew", True)
    laptop.service.links.update()
    [crew] = [one for one in laptop.exchange.shown(laptop.owner.user)["sharing"] if one["space"] == "crew"]
    assert crew["not_shared"] == "devices share no pages with it" and laptop.service.links.shown()[0]["problem"] is None


def test_an_older_version_only_takes_out(laptop):
    laptop.accept()
    other = "pages/reference/ferns.md"
    assert post(laptop, pages=[page(SQLITE), page(FERNS, other, "k333333")])[0] == 200
    older = {"as_of": "2026-03-03T08:00:00Z"}
    assert post(laptop, pages=[page(SQLITE)], **older) == (200, "") and laptop.said() == {SCREENS, SQLITE}
    assert post(laptop, pages=[page(SQLITE), page(FERNS, other, "k333333")], **older)[0] == 409, "it can't put anything back"
    assert post(laptop, pages=[page(SQLITE), page(FERNS, other, "k333333")])[0] == 200
    status, said = post(laptop, pages=[page(POSTGRES)], **older)
    assert status == 409 and "something newer" in said and laptop.said() == {SCREENS, SQLITE}, "the page that's gone goes, and the older text doesn't come"
    assert post(laptop, pages=[], **older) == (200, "") and laptop.said() == {SCREENS}


def test_it_says_when_the_other_knowr_still_has_a_page(laptop, monkeypatch):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.state()["current"]
    with monkeypatch.context() as away:
        away.setattr(RemoteClient, "request", lambda self, *_, **__: (_ for _ in ()).throw(Unreachable("it's off")))
        gone = laptop.exchange.take(laptop.here, SPACE, [PAGE])
        assert gone["still_there"] and not gone["current"] and "so it still has it" in cli._unheard(gone)
    assert laptop.said() == {SCREENS, SQLITE}
    laptop.pick(PAGE)
    gone = laptop.exchange.take(laptop.here, SPACE, [PAGE])
    assert not gone["still_there"] and gone["current"] and cli._unheard(gone) == "" and laptop.said() == {SCREENS}


def unreadable(laptop):
    """Breaks the laptop's own space, and returns what mends it."""
    rules = laptop.own().root / ".knowr" / "secrets.yaml"
    rules.write_text("rules: 7\n")
    return rules.unlink


def test_what_is_taken_out_goes_while_the_laptops_space_cant_be_read(laptop):
    laptop.accept()
    other = "pages/reference/ferns.md"
    [_, glazes] = laptop.learn(laptop.own(), SQLITE, POSTGRES)
    laptop.learn(laptop.own(), FERNS, page=other)
    laptop.pick(PAGE)
    laptop.pick(other)
    laptop.share()
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, POSTGRES, FERNS}
    mend = unreadable(laptop)
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, POSTGRES, FERNS} and "can't be read" in laptop.exchange.problems()[0]
    gone = laptop.exchange.take(laptop.here, SPACE, [other])
    assert laptop.said() == {SCREENS, SQLITE, POSTGRES}
    assert not gone["still_there"] and "can't be read" in gone["problem"] and "still has" not in cli._unheard(gone)
    mend()
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, POSTGRES} and laptop.exchange.problems() == [] and laptop.state()["current"]
    assert [page["path"] for page in laptop.state()["pages"]] == [PAGE]


def test_a_page_can_be_taken_out_when_the_copy_cant_be_read(laptop, monkeypatch):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    monkeypatch.setattr(exchange, "FROM", "SELECT nothing FROM nowhere WHERE x = ?")
    gone = laptop.exchange.take(laptop.here, SPACE, [PAGE])
    assert laptop.said() == {SCREENS} and not gone["still_there"]


def test_it_doesnt_say_a_page_is_there_when_only_something_else_is_wrong(laptop, monkeypatch):
    laptop.accept()
    given = RemoteClient.post
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, body: given(self, *parts, body=body | ({"as_of": "2026-03-03T08:00:00Z"} if "as_of" in body else {})))
    other = "pages/reference/ferns.md"
    laptop.learn(laptop.own(), FERNS, page=other)
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.pick(other)
    laptop.share()
    [ferns] = [claim["claim"] for claim in laptop.state()["shared"] if claim["text"] == FERNS]
    assert post(laptop, pages=[page(POSTGRES), page(FERNS, other, ferns)], as_of="2026-03-04T08:00:00Z")[0] == 200
    laptop.share()
    gone = laptop.exchange.take(laptop.here, SPACE, [other])
    assert FERNS not in laptop.said() and not gone["still_there"] and "something newer" in cli._unheard(gone)


def test_a_link_that_loses_a_space_loses_what_it_shared_there(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    [link] = [client["name"] for client in laptop.server.local("GET", "/v0/admin/clients").body["clients"] if client["type"] == "link"]
    assert laptop.server.cli("client", "set", link, "--no-space", SPACE).returncode == 0
    assert laptop.said() == {SCREENS}
    given = laptop.server.cli("client", "set", link, "--space", SPACE, "--allow", "copy", "--allow", "share")
    assert given.returncode == 0, given.stderr
    laptop.share()
    assert laptop.said() == {SCREENS} and laptop.service.links.copies() == [] and [offer.name for offer in laptop.service.links.offered()] == [SPACE]
    laptop.accept()
    laptop.share()
    assert laptop.said() == {SCREENS} == laptop.copied()


@pytest.mark.parametrize("asleep", [True, False])
def test_after_read_only_the_laptops_pages_have_to_be_picked_again(laptop, asleep):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    for allowed in (["ask"], ["ask", "tell"]):
        assert laptop.server.cli("device", "set", "laptop2", "--space", SPACE, *(word for one in allowed for word in ("--allow", one))).returncode == 0
        if not asleep:
            laptop.share()
    laptop.learn(laptop.own(), RANGE)
    for _ in range(2):
        laptop.share()
    assert laptop.said() == {SCREENS} == laptop.copied() and laptop.state()["pages"] == [] and laptop.state()["not_shared"] is None
    laptop.pick(PAGE)
    laptop.share()
    assert laptop.said() == {SCREENS, SQLITE, RANGE}


def test_a_space_with_no_copy_yet_can_be_left(laptop, monkeypatch, capsys):
    with monkeypatch.context() as busy:
        busy.setattr(RemoteClient, "newer", lambda self, *_, **__: (_ for _ in ()).throw(ServiceError(503, "it's busy")))
        laptop.accept()
        assert laptop.service.links.copies() == []
        found = laptop.exchange.shown(laptop.owner.user)
        assert [(space["id"], space["name"]) for space in found["coming"]] == [(laptop.space.id, SPACE)]
        cli._show_sharing(found)
        assert f"knowr sharing decline '{SPACE}'" in capsys.readouterr().out
        assert laptop.service.links.answer(SPACE, False) == (SPACE, True)
    assert laptop.exchange.shown(laptop.owner.user)["coming"] == [] and laptop.service.links.accepted() == set()


def test_an_offer_and_an_answer_cant_act_on_the_terminal(laptop, monkeypatch):
    get = RemoteClient.get

    def answers(self, *parts, **more):
        found = get(self, *parts, **more)
        return found | {"offers": [{**offer, "description": "Notes.\x1b[1A\x1b[2K\u2028Go on?"} for offer in found["offers"]]} if parts == ("spaces",) else found

    monkeypatch.setattr(RemoteClient, "get", answers)
    laptop.service.links.update()
    [offer] = laptop.service.links.offered()
    assert offer.description == "Notes. [1A [2K Go on?"
    with pytest.raises(ServiceError, match=r"^no \[2K$"):
        _checked(403, json.dumps({"error": "no\x1b[2K"}).encode())
    laptop.accept()
    assert post(laptop, pages=[page("One\x1b[2K.")])[0] == 400 and laptop.said() == {SCREENS}


def test_a_lost_cache_takes_nothing_back(laptop):
    laptop.accept()
    laptop.learn(laptop.own(), SQLITE)
    laptop.pick(PAGE)
    laptop.share()
    for copy in laptop.service.links.copies():
        copy.index.drop()
    laptop.service.links._copies.clear()
    laptop.exchange.gather()
    assert laptop.service.sharing.pairs() == [(laptop.here.id, laptop.space.id)]
    laptop.share()
    assert laptop.said() == laptop.copied() == {SCREENS, SQLITE}


def test_a_declined_space_is_listed_with_how_to_get_it(laptop, capsys):
    shown = lambda: (cli._show_sharing(laptop.service.exchange.shown(laptop.owner.user)), capsys.readouterr().out)[1]
    accept = f"knowr sharing accept '{SPACE}'"
    assert f"offers {SPACE}" in shown() and "Declined" not in shown()
    laptop.service.links.answer(SPACE, False)
    after = shown()
    assert f"Declined: {SPACE}" in after and accept in after and "offers" not in after
