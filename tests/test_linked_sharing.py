"""What a device with a knowr of its own shares with a space that another knowr keeps."""

import json
import time

import pytest

from knowr import changes
from knowr.callers import Caller
from knowr.client import RemoteClient, ServiceError
from knowr.instance import Space
from tests.conftest import serving
from tests.test_sharing import FERNS, PAGE, POSTGRES, PROJECT, RANGE, SQLITE, Sharing, texts


class Laptop(Sharing):
    """A knowr on a laptop, linked to one that keeps a shared space for the kiln app."""

    def __init__(self, service, server):
        self.service, self.server = service, server
        self.owner = Caller(service.users.owner(), local=True)
        self.space = Space(PROJECT, server.root / "data" / "spaces" / PROJECT, server.root / "cache")
        self.token = server.client("laptop", type="link", device="laptop2", permissions=["copy", "share"])
        assert server.cli("device", "set", "laptop2", "--space", PROJECT).returncode == 0
        service.links.add(f"http://127.0.0.1:{server.port}", self.token)
        self.share()
        self.unasked = self.state()
        service.set_sharing(self.here, PROJECT, "automatic", True)
        service.set_sharing(self.here, PROJECT, None, True)

    def share(self) -> None:
        self.service.share()
        self.service.links.update()

    def distilled(self, page: str = PAGE) -> None:
        """Has the other knowr make a claim of each line that waits there."""
        [source] = self.queued()
        sheet = json.loads(self.server.cli("distill", "--space", PROJECT).stdout)
        lines = [line.removeprefix("- ") for line in source["text"].splitlines()]
        start = {"op": "create_page", "page": page, "kind": "reference", "title": "Kiln app", "sections": ["Setup"], "keywords": None}
        add = lambda text, line: {"op": "add_claim", "page": start["page"], "section": "Setup", "text": text, "sources": [{"source": "s1", "from": line, "to": line}], "valid_from": None, "valid_until": None}
        made = {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Changes", "operations": [start, *(add(text, line) for line, text in enumerate(lines, start=1))], "skipped": []}
        done = self.server.cli("distill", "--space", PROJECT, "--worksheet", sheet["worksheet"], "--ops", "-", input=json.dumps(made))
        assert done.returncode == 0, done.stderr


@pytest.fixture
def server(serve):
    served = serve(KNOWR_UPKEEP_INTERVAL="1").start()
    assert served.cli("space", "create", PROJECT).returncode == 0
    return served


@pytest.fixture
def laptop(instance, server):
    service = serving(instance)
    yield Laptop(service, server)
    service.close()


def refused(server, token: str, **body) -> tuple[int, str]:
    answer = server.http("POST", f"/v0/s/{PROJECT}/share", {"text": "- x\n", "modified_at": "2026-03-04T08:00:00Z", "as_of": "2026-03-04T08:00:00Z", **body}, token=token)
    return answer.status, answer.body.get("error", "")


def test_a_projects_page_goes_over_the_link_and_comes_back(laptop):
    laptop.learn(laptop.own(), SQLITE)
    laptop.learn(laptop.own(), FERNS, page="pages/reference/ferns.md")
    laptop.share()
    [source] = laptop.queued()
    assert source["text"] == f"- {SQLITE}\n" and FERNS not in json.dumps(source)
    laptop.distilled()
    laptop.share()
    [copy] = laptop.service.links.copies()
    with copy.index.reading() as snapshot:
        assert snapshot.con.execute("SELECT text FROM current_claim").fetchall() == [(SQLITE,)]
    [row] = laptop.service.sharing_with(laptop.owner.user)["sharing"]
    assert (row["space"], row["not_shared"], row["problem"], len(row["shared"])) == (PROJECT, None, None, 1) and row["kept_on"]


def test_a_space_that_another_knowr_names_asks_once(laptop, server):
    """A new one, and one that gets another name, whatever was said for the name before."""
    throws, mixes = "The wheel app logs throws.", "The glaze app mixes glazes."
    assert laptop.unasked["asks_once"] and not laptop.state()["asks_once"]
    laptop.learn(laptop.own(), throws, page="pages/reference/wheel-app.md")
    laptop.learn(laptop.own(), mixes, page="pages/reference/glaze-app.md")
    assert server.cli("space", "create", "wheel-app", "--device", "laptop2").returncode == 0
    assert server.cli("space", "rename", PROJECT, "glaze-app").returncode == 0
    for _ in range(3):
        laptop.share()
    rows = {one["space"]: one for one in laptop.service.sharing_with(laptop.owner.user)["sharing"]}
    assert {name: [claim["text"] for claim in row["waiting"]] for name, row in rows.items()} == {"wheel-app": [throws], "glaze-app": [mixes]}
    assert all(row["asks_once"] and not row["shared"] for row in rows.values())
    assert all(server.local("GET", f"/v0/admin/s/{name}/changes").body["changes"] == [] for name in rows)
    laptop.service.decide_sharing(laptop.here, "wheel-app", {claim["claim"]: claim["sha256"] for claim in rows["wheel-app"]["waiting"]}, [])
    laptop.share()
    assert len(server.local("GET", "/v0/admin/s/wheel-app/changes").body["changes"]) == 1 and server.local("GET", "/v0/admin/s/glaze-app/changes").body["changes"] == []


def test_it_sets_no_rules_and_says_where_it_came_from(laptop, server):
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    [source] = laptop.queued()
    [path] = changes.added_sources(laptop.space.repo, changes.QUEUED_PREFIX + source["change"])
    envelope = json.loads(laptop.space.repo.run("show", f"{changes.QUEUED_PREFIX}{source['change']}:{changes.envelope_path(path)}"))
    assert envelope["channel"] == "share" and not envelope.get("sets_rules") and envelope["origin"]["path"] == "linked project page"
    assert envelope["origin"]["device"] == envelope["device_id"] and envelope["note"] is None


def test_its_only_sent_when_it_changed(laptop, monkeypatch):
    sent = []
    post = RemoteClient.post
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, **more: sent.append(more["body"]["text"]) or post(self, *parts, **more))
    laptop.share()
    assert sent == []
    [claim] = laptop.learn(laptop.own(), SQLITE)
    for _ in range(4):
        laptop.share()
    assert set(sent) == {f"- {SQLITE}\n"} and len(sent) <= 2 and len(laptop.queued()) == 1
    laptop.replace(laptop.own(), claim, POSTGRES)
    laptop.share()
    assert texts(laptop.queued()) == [f"- {POSTGRES}\n"]


def test_personal_data_is_redacted_before_its_sent(laptop, monkeypatch):
    sent = []
    post = RemoteClient.post
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, **more: sent.append(more["body"]["text"]) or post(self, *parts, **more))
    laptop.learn(laptop.own(), "Ask robin@example.com about the kiln app's cones.")
    laptop.share()
    assert "example.com" not in "".join(sent) and "[redacted email address]" in laptop.queued()[0]["text"]


def test_with_ask_first_nothing_is_sent_until_its_shared(laptop):
    laptop.service.set_sharing(laptop.here, PROJECT, "ask_first", True)
    [sqlite, _] = laptop.learn(laptop.own(), SQLITE, RANGE)
    laptop.share()
    assert laptop.queued() == [] and len(laptop.state()["waiting"]) == 2
    laptop.approve(sqlite)
    laptop.share()
    assert texts(laptop.queued()) == [f"- {SQLITE}\n"]


def test_nothing_is_sent_when_its_off_or_read_only(laptop):
    laptop.learn(laptop.own(), SQLITE)
    laptop.service.set_sharing(laptop.here, PROJECT, "off", True)
    laptop.share()
    laptop.service.set_sharing(laptop.here, PROJECT, "automatic", True)
    laptop.service.set_read_only(True)
    laptop.share()
    assert laptop.queued() == []
    laptop.service.set_read_only(False)
    laptop.share()
    assert len(laptop.queued()) == 1


def test_where_the_device_can_only_ask_nothing_is_sent(laptop, server):
    assert server.cli("device", "set", "laptop2", "--space", PROJECT, "--allow", "ask").returncode == 0
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    assert laptop.queued() == [] and "can't tell" in laptop.state()["not_shared"]
    assert refused(server, laptop.token)[0] == 403


def test_what_the_other_knowr_shares_by_itself_doesnt_undo_it(laptop, server):
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    laptop.distilled()
    assert server.cli("sharing", "set", "off", "--space", PROJECT, "--device", "laptop2").returncode == 0
    laptop.learn(laptop.own(), RANGE)
    laptop.share()
    [text] = texts(laptop.queued())
    assert sorted(text.splitlines()) == [f"- {SQLITE}", f"- {RANGE}"]


def test_it_waits_while_the_other_knowr_is_away_or_read_only(laptop, server):
    server.cli("read-only", "on")
    [claim] = laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    assert laptop.state()["problem"] is None and laptop.service.links.shown()[0]["problem"] is None
    server.cli("read-only", "off")
    server.stop()
    laptop.share()
    laptop.replace(laptop.own(), claim, POSTGRES)
    server.start()
    laptop.share()
    assert texts(laptop.queued()) == [f"- {POSTGRES}\n"]


def test_what_goes_from_the_device_goes_from_the_space(laptop):
    [claim] = laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    laptop.distilled()
    laptop.share()
    laptop.drop(laptop.own(), claim)
    laptop.share()
    assert laptop.state()["shared"] == [] and laptop.queued() == []
    spaces = json.loads(json.dumps(laptop.server.http("GET", "/v0/spaces", token=laptop.token).body))["spaces"]
    assert [space["sharing"]["has"] for space in spaces if space["name"] == PROJECT] == [None]
    until = time.monotonic() + 15
    while laptop.said(laptop.space) and time.monotonic() < until:
        time.sleep(0.2)
    assert laptop.said(laptop.space) == set()


def test_an_older_version_is_refused(laptop, server):
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    status, error = refused(server, laptop.token)
    assert status == 409 and "something newer" in error
    assert texts(laptop.queued()) == [f"- {SQLITE}\n"]


@pytest.mark.parametrize("body", [{"text": None}, {"as_of": None}, {"as_of": "yesterday"}, {"as_of": "2026-03-04T08:00:00"}, {"modified_at": None}, {"origin": {"preset": "claude-code"}}])
def test_a_request_says_what_and_when_and_nothing_else(laptop, server, body):
    assert refused(server, laptop.token, **body)[0] == 400


def test_only_a_link_can_share_and_only_where_its_device_can(laptop, server):
    assert server.cli("space", "create", "wheel-app").returncode == 0
    assert server.http("POST", "/v0/s/wheel-app/share", {"text": ""}, token=laptop.token).status == 404
    agent = server.client("codex", "write", PROJECT)
    assert refused(server, agent)[0] == 403
    assert server.local("POST", f"/v0/s/{PROJECT}/share", {"text": "- x\n", "modified_at": "2026-03-04T08:00:00Z", "as_of": "2026-03-04T08:00:00Z"}).status == 403


def test_a_refusal_is_a_problem_until_it_goes(laptop, server, monkeypatch):
    laptop.learn(laptop.own(), SQLITE)
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, **more: (_ for _ in ()).throw(ServiceError(409, "it's too long", {"error": "it's too long"})))
    laptop.share()
    assert laptop.service.sharing_problems() == [f"Sharing with {PROJECT}: it's too long"] and laptop.state()["shared"]
    monkeypatch.undo()
    laptop.service.set_sharing(laptop.here, PROJECT, None, True)
    laptop.learn(laptop.own(), RANGE)
    laptop.share()
    assert laptop.service.sharing_problems() == []


def test_an_error_while_sharing_doesnt_stop_the_copies(laptop, monkeypatch):
    [copy] = laptop.service.links.copies()
    monkeypatch.setattr(laptop.service.links, "_share", lambda offer, send: 1 / 0)
    fetched = []
    monkeypatch.setattr(laptop.service.links, "_fetch", lambda *parts: fetched.append(parts[2]))
    laptop.service.links.update()
    assert copy.index.space.id in fetched
    assert "sharing with kiln-app hit an error" in laptop.service.links.shown()[0]["problem"]


def test_what_an_agent_tells_a_linked_space_stays_in_the_devices_own(laptop):
    client, _ = laptop.service.add_client("codex", "agent", laptop.owner.user, {}, ("ask", "tell"))
    caller = Caller(laptop.owner.user, client, device=laptop.service.devices.of(client.id))
    space, about = laptop.service.told(PROJECT, caller)
    assert (space.id, about.name) == (laptop.own().id, PROJECT)


def test_nothing_is_shared_once_the_link_is_gone(laptop):
    laptop.learn(laptop.own(), SQLITE)
    laptop.service.links.remove(laptop.service.links.all()[0].id)
    laptop.share()
    assert laptop.queued() == [] and laptop.service.sharing_with(laptop.owner.user)["sharing"] == []


def test_what_a_link_shared_is_erased_once_its_gone(laptop, server):
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    [source] = laptop.queued()
    laptop.distilled()
    assert server.cli("sharing", "set", "off", "--space", PROJECT, "--device", "laptop2").returncode == 0
    refused = server.cli("erase", source["path"], "--space", PROJECT, "--dry-run")
    assert refused.returncode != 0 and "still shares it" in refused.stderr
    laptop.service.links.remove(laptop.service.links.all()[0].id)
    assert server.cli("erase", source["path"], "--space", PROJECT, "--dry-run").returncode == 0


def test_a_worksheet_lists_the_page_of_a_linked_project(laptop):
    sheet = laptop.service.worksheet(laptop.own(), laptop.tell(laptop.own(), f"{SQLITE}\n"))
    assert sheet["other_pages"][0] == f"{PAGE}: kiln-app"


def test_a_search_leaves_out_what_came_back_in_a_copy(laptop, server, instance):
    agent, own = laptop.agent(), laptop.own().name
    laptop.learn(laptop.own(), SQLITE)
    laptop.share()
    laptop.distilled()
    assert server.cli("tell", "-", "--space", PROJECT, input=f"{RANGE}\n").returncode == 0
    laptop.distilled("pages/reference/kiln-app/cones.md")
    laptop.share()
    assert sorted(laptop.finds(agent, "kiln app")) == sorted([(own, SQLITE), (PROJECT, RANGE)])
    assert (PROJECT, SQLITE) in laptop.finds(agent, "kiln app", PROJECT)
    server.stop()
    again = serving(instance)
    assert sorted(Sharing.finds(_on(again, laptop), agent, "kiln app")) == sorted([(own, SQLITE), (PROJECT, RANGE)]), "without the other knowr"
    again.close()


def _on(service, laptop) -> Laptop:
    """The same laptop, with its service started again."""
    other = object.__new__(Laptop)
    other.__dict__.update(laptop.__dict__, service=service)
    return other
