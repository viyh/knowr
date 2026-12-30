"""Devices that ask to connect: the device setup code someone signed in enters, what a device gets, and how it picks up its tokens."""

import json
import re

import pytest

from knowr import connecting
from knowr.connecting import Approved, ConnectingError, Full, Gone, Requests
from knowr.passwords import Wait
from tests.test_activity import soon

CODEX = {"agent": "codex"}
PASSWORD = "another long password"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def kept():
    clock = Clock()
    return Requests(clock), clock


def test_a_code_is_typed_any_way_and_works_until_its_decided(kept):
    asks, clock = kept
    request, secret = asks.ask("laptop2", [CODEX, {"type": "vacuum"}])
    clock.now += connecting.LASTS - 1
    assert re.fullmatch(f"[{connecting.LETTERS}]{{8}}", request.code) and secret not in repr(request) and asks.count() == 1
    assert asks.collect(secret) is request, "it still waits"
    shown = connecting.shown(request.code)
    for typed in (shown, shown.lower(), f" {request.code[:3]} {request.code[3:]} "):
        with asks.typed(typed, "u_1") as found:
            assert found is request
    with asks.typed(shown, "u_1") as found:
        found.approval = Approved("u_1", "laptop2")
    with pytest.raises(Gone), asks.typed(shown, "u_1"):
        pass
    clock.now += connecting.PICK_UP - 1
    assert asks.count() == 0 and asks.collect(secret).approval.name == "laptop2", "there's time to pick up the tokens after a late approval"
    with pytest.raises(Gone):
        asks.collect(secret)


def test_what_fails_while_its_decided_leaves_it_waiting(kept):
    asks, _ = kept
    request, _ = asks.ask("laptop2", [CODEX])
    with pytest.raises(ZeroDivisionError), asks.typed(request.code, "u_1"):
        1 / 0
    with asks.typed(request.code, "u_1") as found:
        assert found is request


def test_a_request_ends_by_itself(kept):
    asks, clock = kept
    request, secret = asks.ask("laptop2", [CODEX])
    clock.now += connecting.LASTS
    with pytest.raises(Gone), asks.typed(request.code, "u_1"):
        pass
    with pytest.raises(Gone):
        asks.collect(secret)
    assert asks.count() == 0


def test_only_so_many_wait_at_once(kept):
    asks, clock = kept
    made = [asks.ask("laptop2", [CODEX])[0] for _ in range(connecting.MOST)]
    assert len({request.code for request in made}) == connecting.MOST
    with pytest.raises(Full):
        asks.ask("laptop3", [CODEX])
    with asks.typed(made[0].code, "u_1") as found:
        found.refused = True
    asks.ask("laptop3", [CODEX])
    clock.now += connecting.LASTS
    asks.ask("laptop4", [CODEX])


def test_wrong_codes_make_only_that_user_wait(kept):
    asks, clock = kept
    request, _ = asks.ask("laptop2", [CODEX])
    for _ in range(5):
        with pytest.raises(Gone), asks.typed("BBBB-BBBB", "u_1"):
            pass
    with pytest.raises(Wait, match="too many wrong codes"), asks.typed(request.code, "u_1"):
        pass
    with asks.typed(request.code, "u_2") as found:
        assert found is request
    clock.now += 60
    with asks.typed(request.code, "u_1") as found:
        assert found is request


@pytest.mark.parametrize(("device", "clients"), [
    ("Laptop 2", [CODEX]), ("", [CODEX]), ("laptop2", []), ("laptop2", [CODEX] * 2), ("laptop2", [{"agent": "codex", "name": f"codex-{at}"} for at in range(9)]),
    ("laptop2", [{"agent": "something"}]), ("laptop2", [{}]), ("laptop2", [{"type": "distill"}]), ("laptop2", [{"type": "vacuum", "agent": "codex"}]), ("laptop2", [{"agent": "codex", "name": "Not A Name"}]), ("laptop2", [{"agent": "codex", "name": "a" * 57}]),
])
def test_a_request_names_only_what_can_be_on_a_device(kept, device, clients):
    with pytest.raises(ConnectingError):
        kept[0].ask(device, clients)


@pytest.fixture(scope="module")
def knowr(served):
    """A knowr whose owner has a space for all of their devices, and a shared one."""
    served.cli("space", "create", "everywhere", "--user")
    served.cli("space", "create", "kiln-app")
    served.asks = lambda device, *clients: served.http("POST", "/v0/connect", {"device": device, "clients": list(clients)}).body
    served.collects = lambda asked: served.http("POST", "/v0/connect/tokens", {"secret": asked["secret"]})
    served.sees = lambda asked, headers=None, **more: served.local("POST", "/v0/admin/requests", {"code": asked["code"], **more}, headers=headers).body
    served.approves = lambda asked, headers=None, **more: served.local("POST", "/v0/admin/requests/approve", {"code": asked["code"], "device": served.sees(asked, headers, **more).get("device"), **more}, headers=headers)
    served.device = lambda name: next((device for device in served.local("GET", "/v0/admin/devices").body["devices"] if device["name"] == name), None)
    served.reads = lambda token: {space["name"] for space in served.http("GET", "/v0/spaces", token=token).body["spaces"]}
    return served


def test_a_new_device_gets_its_tokens_once_its_approved(knowr):
    asked = knowr.asks("laptop2", CODEX, {"type": "vacuum"})
    assert (asked["seconds"], asked["every"]) == (600, 3) and knowr.collects(asked).body == {"status": "waiting"}
    assert knowr.local("GET", "/v0/admin/requests").body["waiting"] >= 1
    seen = knowr.local("POST", "/v0/admin/requests", {"code": asked["code"]}).body
    assert (seen["code"], seen["name"], seen["device"], seen["space"], seen["spaces"]) == (asked["code"], "laptop2", None, "laptop2", {"everywhere": ["ask"]})
    assert [(one["label"], one["replaces"], one["permissions"]) for one in seen["clients"]] == [("Codex", None, ["ask", "tell"]), ("vacuum", None, ["vacuum"])]

    assert knowr.approves(asked).body == {"name": "laptop2", "note": None} and knowr.device("laptop2") is None, "nothing is made until it picks up its tokens"
    found = knowr.collects(asked).body
    assert (found["status"], found["device"]) == ("connected", "laptop2")
    joined = knowr.device("laptop2")
    assert (joined["space"], joined["spaces"], joined["can_have"]) == ("laptop2", {"everywhere": ["ask"]}, {"everywhere": ["ask", "tell"], "kiln-app": ["ask", "tell"]})
    codex, vacuum = (one["token"] for one in found["tokens"])
    assert knowr.reads(codex) == {"laptop2", "everywhere"}
    assert knowr.http("POST", "/v0/s/_/tell", {"source": "The kiln is in the shed.\n"}, token=codex).status == 200 and knowr.http("GET", "/v0/vacuum", token=vacuum).status == 200
    assert knowr.http("POST", "/v0/s/everywhere/tell", {"source": "x\n"}, token=codex).status == 403
    assert knowr.collects(asked).status == 404 and knowr.approves(asked).status == 404


def test_a_device_gets_the_name_its_approved_with(knowr):
    asked = knowr.asks("laptop3", CODEX)
    assert "isn't a name knowr can use" in knowr.approves(asked, name="My Desk").body["error"]
    assert knowr.approves(asked, spaces=["kiln-app"]).status == 400, "what else it gets is changed later"
    seen = knowr.sees(asked, name="desk")
    assert (seen["name"], seen["calls_itself"], seen["space"]) == ("desk", "laptop3", "desk")
    assert "\ndesk, a new device that calls itself laptop3, asks to connect Codex." in "\n" + knowr.cli("device", "approve", asked["code"], "--name", "desk", "--yes").stdout
    [codex] = knowr.collects(asked).body["tokens"]
    assert knowr.device("laptop3") is None and knowr.reads(codex["token"]) == {"desk", "everywhere"}
    [client] = [one for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "desk"]
    assert client["name"] == "desk-codex-mcp-client" and client["every_space"] == ["ask", "tell"]


def test_an_agent_that_asks_again_keeps_its_id_and_gets_a_new_token(knowr):
    first = knowr.asks("laptop4", CODEX)
    knowr.approves(first)
    [old] = knowr.collects(first).body["tokens"]
    ids = lambda: {one["name"]: one["id"] for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "laptop4"}
    before = ids()
    again = knowr.asks("laptop4", CODEX, {"agent": "codex", "name": "codex-box"})
    seen = knowr.local("POST", "/v0/admin/requests", {"code": again["code"]}).body
    assert (seen["device"], seen["space"], seen["spaces"]) == (knowr.device("laptop4")["id"], "laptop4", {"everywhere": ["ask"]}) and [one["replaces"] for one in seen["clients"]] == ["laptop4-codex-mcp-client", None]
    assert knowr.approves(again).status == 200 and knowr.http("GET", "/v0/spaces", token=old["token"]).status == 200, "the old token works until the new one is picked up"
    new = [one["token"] for one in knowr.collects(again).body["tokens"]]
    assert knowr.http("GET", "/v0/spaces", token=old["token"]).status == 401 and all(knowr.http("GET", "/v0/spaces", token=token).status == 200 for token in new)
    assert ids().items() >= before.items() and set(ids()) == {"laptop4-codex-mcp-client", "laptop4-codex-box"}


def test_an_agent_that_asks_again_may_do_what_it_could_before(knowr):
    connect = lambda: (asked := knowr.asks("laptop12", CODEX), knowr.approves(asked), knowr.collects(asked))
    may = lambda: next(one["every_space"] for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "laptop12")
    connect()
    for permissions in (["ask"], ["ask", "tell", "rules"]):
        assert knowr.cli("client", "set", "laptop12-codex-mcp-client", "--every-space", *(word for permission in permissions for word in ("--allow", permission))).returncode == 0
        connect()
        assert may() == permissions


def test_an_agent_keeps_its_limits_when_its_device_was_renamed(knowr):
    clients = lambda name: {one["name"]: (one["id"], one["every_space"]) for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == name}
    wanted = CODEX, {"agent": "codex", "name": "box-codex"}
    first = knowr.asks("laptop21", *wanted)
    knowr.approves(first)
    old = [one["token"] for one in knowr.collects(first).body["tokens"]]
    assert knowr.cli("client", "set", "laptop21-codex-mcp-client", "--every-space", "--allow", "ask").returncode == 0
    before = clients("laptop21")
    assert knowr.cli("device", "rename", "laptop21", "travel").returncode == 0
    assert clients("travel") == {name.replace("laptop21", "travel"): held for name, held in before.items()}
    assert all(knowr.http("GET", "/v0/spaces", token=token).status == 200 for token in old)
    again = knowr.asks("travel", *wanted)
    seen = knowr.local("POST", "/v0/admin/requests", {"code": again["code"]}).body["clients"]
    assert [one["replaces"] for one in seen] == ["travel-codex-mcp-client", "travel-box-codex"]
    knowr.approves(again)
    new = [one["token"] for one in knowr.collects(again).body["tokens"]]
    assert [knowr.http("GET", "/v0/spaces", token=token).status for token in old + new] == [401, 401, 200, 200]
    assert clients("travel") == {"travel-codex-mcp-client": (before["laptop21-codex-mcp-client"][0], ["ask"]), "travel-box-codex": (before["laptop21-box-codex"][0], ["ask", "tell"])}


def test_an_agent_whose_client_has_a_number_keeps_its_limits(knowr):
    listed = lambda: {one["name"]: (one["id"], one["every_space"]) for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "laptop23"}
    sees = lambda asked: [(one["replaces"], one["several"]) for one in knowr.sees(asked)["clients"]]
    connect = lambda *wanted: (asked := knowr.asks("laptop23", *wanted), sees(asked), knowr.approves(asked), knowr.collects(asked))[1]
    usual, numbered = "laptop23-codex-mcp-client", [f"laptop23-codex-mcp-client-{number}" for number in (2, 3, 4)]
    knowr.client(usual.removeprefix("laptop23-"), device="laptop23")
    assert connect(CODEX) == [(None, [])] and set(listed()) == {usual, numbered[0]}
    assert knowr.cli("client", "set", numbered[0], "--every-space", "--allow", "ask").returncode == 0
    before = listed()
    assert connect(CODEX) == [(numbered[0], [])] and listed() == before and before[numbered[0]][1] == ["ask"]
    assert connect(CODEX, {"agent": "codex", "name": "codex-mcp-client-2"}) == [(None, []), (numbered[0], [])], "the one that asks by its name gets it"
    assert set(listed()) == {usual, *numbered[:2]}
    asked = knowr.asks("laptop23", CODEX)
    assert sees(asked) == [(None, numbered[:2])]
    said = knowr.cli("device", "approve", asked["code"], "--yes").stdout
    assert f"Codex: ask, tell. It could be {numbered[0]} and {numbered[1]}, so it's added as another client, and those stay as they are.\n" in said
    held = listed()
    assert knowr.collects(asked).status == 200 and listed() == held | {numbered[2]: listed()[numbered[2]]}


def test_a_device_isnt_renamed_if_a_client_cant_be(knowr):
    knowr.client("codex", device="laptop22")
    knowr.client("studio-codex")
    refused = knowr.cli("device", "rename", "laptop22", "studio")
    assert refused.returncode == 1 and "there's already a client named 'studio-codex'" in refused.stderr
    names = lambda: sorted(knowr.device(name)["clients"] if knowr.device(name) else [] for name in ("laptop22", "studio", "den"))
    assert names() == [[], [], ["laptop22-codex"]]
    assert knowr.cli("device", "rename", "laptop22", "den").returncode == 0 and names() == [[], [], ["den-codex"]]


def test_no_other_computer_connects_as_the_one_that_knowr_runs_on(knowr):
    [own] = [device for device in knowr.local("GET", "/v0/admin/devices").body["devices"] if device["here"]]
    assert knowr.local("POST", f"/v0/admin/devices/{own['id']}", {"name": "laptop1"}).status == 200
    asked = knowr.asks("laptop1", CODEX, {"type": "vacuum"})
    seen = knowr.local("POST", "/v0/admin/requests", {"code": asked["code"]}).body
    assert seen["taken"] == "laptop1 is the device that knowr runs on, so this one needs another name"
    assert seen["device"] is None and [one["replaces"] for one in seen["clients"]] == [None, None]
    assert knowr.approves(asked).body["error"] == seen["taken"] and knowr.collects(asked).body == {"status": "waiting"}
    assert "needs another name; add --name" in knowr.cli("device", "approve", asked["code"], "--yes").stderr
    assert knowr.local("POST", "/v0/admin/requests", {"code": asked["code"], "name": "laptop13"}).body["taken"] is None
    assert knowr.cli("device", "approve", asked["code"], "--name", "laptop13", "--yes").returncode == 0
    codex, _ = knowr.collects(asked).body["tokens"]
    assert knowr.reads(codex["token"]) == {"laptop13", "everywhere"}


def test_a_device_that_never_comes_back_leaves_nothing(knowr):
    asked = knowr.asks("laptop14", CODEX)
    assert knowr.approves(asked).status == 200
    lists = [knowr.cli(kind, "list") for kind in ("device", "client", "space")]
    assert all(one.returncode == 0 and one.stdout and "laptop14" not in one.stdout for one in lists)


def test_only_the_device_that_was_approved_is_connected(knowr):
    first, second = knowr.asks("laptop16", CODEX), knowr.asks("laptop16", CODEX)
    assert knowr.approves(first).status == knowr.approves(second).status == 200, "neither is there yet"
    [codex] = knowr.collects(first).body["tokens"]
    refused = knowr.collects(second)
    assert refused.status == 400 and "laptop16 was connected since this was approved" in refused.body["error"]
    assert knowr.reads(codex["token"]) == {"laptop16", "everywhere"}
    again = knowr.asks("laptop16", CODEX)
    knowr.approves(again)
    knowr.local("DELETE", f"/v0/admin/devices/{knowr.device('laptop16')['id']}")
    assert "was removed" in knowr.collects(again).body["error"] and knowr.device("laptop16") is None


def test_only_the_device_that_was_seen_is_approved(knowr):
    first, second = knowr.asks("laptop17", CODEX), knowr.asks("laptop17", CODEX)
    approve = lambda asked, **more: knowr.local("POST", "/v0/admin/requests/approve", {"code": asked["code"], **more})
    assert approve(first).status == 400 and "device is required" in approve(first).body["error"]
    assert "laptop17 was removed since you looked" in approve(first, device="d_aaaaaaaaaaaa").body["error"]
    assert approve(first, device=None).status == 200 and knowr.collects(first).body["status"] == "connected"
    assert "laptop17 was connected since you looked at this request" in approve(second, device=None).body["error"]
    assert approve(second, device=knowr.device("laptop17")["id"]).status == 200


def test_a_removed_devices_space_is_told_apart_from_a_new_ones(knowr):
    for _ in range(2):
        asked = knowr.asks("laptop15", CODEX)
        knowr.approves(asked)
        knowr.collects(asked)
        last = knowr.device("laptop15")
        assert knowr.local("DELETE", f"/v0/admin/devices/{last['id']}").status == 200
    asked = knowr.asks("laptop15", CODEX)
    knowr.approves(asked)
    knowr.collects(asked)
    owners = {space["name"]: space["device"] for space in knowr.local("GET", "/v0/spaces").body["spaces"] if "laptop15" in space["name"]}
    assert sorted(owners.values()) == ["laptop15", "laptop15 (removed)", "laptop15 (removed)"] and owners[knowr.device("laptop15")["space"]] == "laptop15"
    assert knowr.cli("space", "list").stdout.count("laptop15 (removed)") == 2


def test_a_knowr_of_its_own_only_gets_copies_and_shares(knowr):
    asked = knowr.asks("laptop11", {"type": "link"})
    [seen] = knowr.local("POST", "/v0/admin/requests", {"code": asked["code"]}).body["clients"]
    assert (seen["label"], seen["permissions"]) == ("link", ["copy", "share"])
    said = knowr.cli("device", "approve", asked["code"], "--yes").stdout
    assert "asks to connect link." in said and "\nlink: copy, share\n" in said
    [copy] = knowr.collects(asked).body["tokens"]
    assert knowr.cli("device", "set", "laptop11", "--space", "kiln-app").returncode == 0
    assert knowr.reads(copy["token"]) == set() and knowr.http("GET", "/v0/s/kiln-app/copy", token=copy["token"]).status == 404
    assert knowr.accepts(copy["token"]) == ["everywhere", "kiln-app"]
    assert knowr.reads(copy["token"]) == {"everywhere", "kiln-app"}
    assert knowr.http("GET", "/v0/s/kiln-app/copy", token=copy["token"]).status == 200
    assert knowr.http("POST", "/v0/s/kiln-app/ask", {"query": "kiln"}, token=copy["token"]).status == 403


def test_a_refused_device_is_told_once(knowr):
    asked = knowr.asks("laptop5", CODEX)
    assert knowr.local("POST", "/v0/admin/requests/refuse", {"code": asked["code"]}).body == {"refused": "laptop5"}
    assert knowr.collects(asked).body == {"status": "refused"} and knowr.collects(asked).status == 404
    assert "laptop5" not in knowr.cli("device", "list").stdout


def test_only_someone_signed_in_can_approve(knowr):
    asked, token = knowr.asks("laptop6", CODEX), knowr.client("asker", agent="codex")
    for path in ("", "/approve", "/refuse"):
        assert knowr.http("POST", f"/v0/admin/requests{path}", {"code": asked["code"]}, token=token).status == 404
        for key in (token, "", "knowr_wrong"):
            assert knowr.local("POST", f"/v0/admin/requests{path}", {"code": asked["code"]}, headers={"Authorization": f"Bearer {key}"}).status in (401, 403)
    assert knowr.collects(asked).body == {"status": "waiting"}


def test_a_device_belongs_to_whoever_approves_it(knowr):
    assert knowr.local("POST", "/v0/admin/users", {"name": "bob", "password": PASSWORD, "spaces": {"kiln-app": "contributor"}}).status == 200
    bob = {"Authorization": f"Bearer {knowr.local('POST', '/v0/sign-in', {'name': 'bob', 'password': PASSWORD}).body['key']}"}
    asked = knowr.asks("laptop7", CODEX)
    seen = knowr.local("POST", "/v0/admin/requests", {"code": asked["code"]}, headers=bob).body
    assert (seen["space"], seen["spaces"]) == ("laptop7", {})
    assert knowr.approves(asked, bob).status == 200
    assert "everywhere" not in knowr.reads(knowr.collects(asked).body["tokens"][0]["token"]) and knowr.device("laptop7")["user"] == "bob"


def test_a_request_cant_ask_for_powers_or_be_long(knowr):
    for body in ({"device": "laptop8", "clients": [CODEX], "spaces": ["me"]}, {"device": "laptop8", "clients": [CODEX | {"permissions": ["rules"]}]}, {"device": "laptop8", "clients": ["codex"]}, {"device": "laptop8"}):
        assert knowr.http("POST", "/v0/connect", body).status == 400
    assert knowr.http("POST", "/v0/connect", {"device": "x" * 5000, "clients": [CODEX]}).status == 413
    assert knowr.http("POST", "/v0/connect", {"device": "laptop8", "clients": [CODEX]}, headers={"Origin": "http://example.com"}).status == 403
    assert knowr.local("POST", "/v0/connect", {"device": "laptop8", "clients": [CODEX]}).status in (401, 404)


def test_the_log_says_what_happened_and_never_a_code_or_token(knowr):
    asked = knowr.asks("laptop9", CODEX)
    knowr.collects(asked)
    knowr.approves(asked)
    tokens = knowr.collects(asked).body["tokens"]
    find = lambda: [(row["mode"], row["outcome"]) for row in knowr.local("GET", "/v0/admin/log?action=device").body["records"] if "laptop9" in row["targets"]]
    assert soon(lambda: found if len(found := find()) >= 3 else None) == [("connect", "ok"), ("approve", "ok"), ("request", "ok")]
    data = knowr.root / "data"
    kept = knowr.log.read_text() + "".join(path.read_text(errors="ignore") for path in data.rglob("*") if path.is_file() and path.suffix in (".jsonl", ".yaml", ".json"))
    assert not [secret for secret in (asked["code"], asked["code"].replace("-", ""), asked["secret"], tokens[0]["token"]) if secret in kept]


def test_a_device_is_approved_from_the_command_line(knowr):
    asked = knowr.asks("laptop10", {"agent": "claude-code"}, CODEX)
    assert "needs a terminal, or --yes" in knowr.cli("device", "approve", asked["code"]).stderr
    done = knowr.cli("device", "approve", asked["code"].lower(), "--yes")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["laptop10, a new device, asks to connect Claude Code and Codex.", "It can ask, tell in laptop10; ask in everywhere.", "Claude Code: ask, tell", "Codex: ask, tell", "Approved. laptop10 connects by itself in a few seconds."]
    assert knowr.collects(asked).body["status"] == "connected"
    assert "no request has that device setup code" in knowr.cli("device", "approve", asked["code"], "--yes").stderr
    again = knowr.asks("laptop10", CODEX)
    said = knowr.cli("device", "approve", again["code"], "--yes").stdout
    assert "a device you have already, asks to connect Codex.\nIt can ask, tell in laptop10; ask in everywhere.\nCodex: ask, tell. It's laptop10-codex-mcp-client, which gets a new token." in said
