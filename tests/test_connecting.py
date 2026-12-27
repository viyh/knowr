"""Devices that ask to connect: the code someone signed in types, what a device gets, and how it picks up its tokens."""

import json
import re

import pytest

from knowr import connecting
from knowr.connecting import Approval, Connecting, ConnectingError, Full, Gone
from knowr.passwords import Wait
from tests.test_activity import soon

CODEX = {"tool": "codex"}
PASSWORD = "another long password"


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def kept():
    clock = Clock()
    return Connecting(clock), clock


def test_a_code_is_typed_any_way_and_works_until_its_decided(kept):
    asks, clock = kept
    asking, secret = asks.ask("laptop2", [CODEX, {"type": "vacuum"}])
    clock.now += connecting.LASTS - 1
    assert re.fullmatch(f"[{connecting.LETTERS}]{{8}}", asking.code) and secret not in repr(asking) and asks.count() == 1
    assert asks.collect(secret) is asking, "it still waits"
    shown = connecting.shown(asking.code)
    for typed in (shown, shown.lower(), f" {asking.code[:3]} {asking.code[3:]} "):
        with asks.typed(typed, "u_1") as found:
            assert found is asking
    with asks.typed(shown, "u_1") as found:
        found.approval = Approval("u_1", "laptop2")
    with pytest.raises(Gone), asks.typed(shown, "u_1"):
        pass
    clock.now += connecting.PICK_UP - 1
    assert asks.count() == 0 and asks.collect(secret).approval.name == "laptop2", "there's time to pick up the tokens after a late approval"
    with pytest.raises(Gone):
        asks.collect(secret)


def test_what_fails_while_its_decided_leaves_it_waiting(kept):
    asks, _ = kept
    asking, _ = asks.ask("laptop2", [CODEX])
    with pytest.raises(ZeroDivisionError), asks.typed(asking.code, "u_1"):
        1 / 0
    with asks.typed(asking.code, "u_1") as found:
        assert found is asking


def test_a_request_ends_by_itself(kept):
    asks, clock = kept
    asking, secret = asks.ask("laptop2", [CODEX])
    clock.now += connecting.LASTS
    with pytest.raises(Gone), asks.typed(asking.code, "u_1"):
        pass
    with pytest.raises(Gone):
        asks.collect(secret)
    assert asks.count() == 0


def test_only_so_many_wait_at_once(kept):
    asks, clock = kept
    made = [asks.ask("laptop2", [CODEX])[0] for _ in range(connecting.MOST)]
    assert len({asking.code for asking in made}) == connecting.MOST
    with pytest.raises(Full):
        asks.ask("laptop3", [CODEX])
    with asks.typed(made[0].code, "u_1") as found:
        found.refused = True
    asks.ask("laptop3", [CODEX])
    clock.now += connecting.LASTS
    asks.ask("laptop4", [CODEX])


def test_wrong_codes_make_only_that_user_wait(kept):
    asks, clock = kept
    asking, _ = asks.ask("laptop2", [CODEX])
    for _ in range(5):
        with pytest.raises(Gone), asks.typed("BBBB-BBBB", "u_1"):
            pass
    with pytest.raises(Wait, match="too many wrong codes"), asks.typed(asking.code, "u_1"):
        pass
    with asks.typed(asking.code, "u_2") as found:
        assert found is asking
    clock.now += 60
    with asks.typed(asking.code, "u_1") as found:
        assert found is asking


@pytest.mark.parametrize(("device", "clients"), [
    ("Laptop 2", [CODEX]), ("", [CODEX]), ("laptop2", []), ("laptop2", [CODEX] * 2), ("laptop2", [{"tool": "codex", "name": f"codex-{at}"} for at in range(9)]),
    ("laptop2", [{"tool": "something"}]), ("laptop2", [{}]), ("laptop2", [{"type": "distill"}]), ("laptop2", [{"type": "vacuum", "tool": "codex"}]), ("laptop2", [{"tool": "codex", "name": "Not A Name"}]), ("laptop2", [{"tool": "codex", "name": "a" * 57}]),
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
    served.approves = lambda asked, **more: served.local("POST", "/v0/admin/asking/approve", {"code": asked["code"], **more})
    served.device = lambda name: next((device for device in served.local("GET", "/v0/admin/devices").body["devices"] if device["name"] == name), None)
    served.reads = lambda token: {space["name"] for space in served.http("GET", "/v0/spaces", token=token).body["spaces"]}
    return served


def test_a_new_device_gets_its_tokens_once_its_approved(knowr):
    asked = knowr.asks("laptop2", CODEX, {"type": "vacuum"})
    assert (asked["seconds"], asked["every"]) == (600, 3) and knowr.collects(asked).body == {"status": "waiting"}
    assert knowr.local("GET", "/v0/admin/asking").body["waiting"] >= 1
    seen = knowr.local("POST", "/v0/admin/asking", {"code": asked["code"]}).body
    assert (seen["code"], seen["name"], seen["device"]) == (asked["code"], "laptop2", None) and seen["spaces"] == {"everywhere": True, "kiln-app": False}
    assert [(one["label"], one["replaces"], one["permissions"]) for one in seen["clients"]] == [("Codex", None, ["ask", "tell"]), ("the vacuum", None, ["vacuum"])]

    assert knowr.approves(asked).body == {"name": "laptop2", "note": None} and knowr.device("laptop2") is None, "nothing is made until it picks up its tokens"
    found = knowr.collects(asked).body
    assert (found["status"], found["device"]) == ("connected", "laptop2")
    joined = knowr.device("laptop2")
    assert (joined["space"], joined["spaces"], joined["more"]) == ("laptop2", {"everywhere": "read"}, ["kiln-app"])
    codex, vacuum = (one["token"] for one in found["tokens"])
    assert knowr.reads(codex) == {"laptop2", "everywhere"}
    assert knowr.http("POST", "/v0/s/_/tell", {"source": "The kiln is in the shed.\n"}, token=codex).status == 200 and knowr.http("GET", "/v0/vacuum", token=vacuum).status == 200
    assert knowr.http("POST", "/v0/s/everywhere/tell", {"source": "x\n"}, token=codex).status == 403
    assert knowr.collects(asked).status == 404 and knowr.approves(asked).status == 404


def test_a_device_gets_the_spaces_picked_for_it_and_no_others(knowr):
    asked = knowr.asks("laptop3", CODEX)
    for spaces, said in ((["nowhere"], "nowhere"), (["me"], "me is only for"), ([7], "a list of names")):
        refused = knowr.approves(asked, spaces=spaces)
        assert refused.status in (400, 404) and said in refused.body["error"]
    assert "isn't a name knowr can use" in knowr.approves(asked, name="My Desk").body["error"]
    assert knowr.approves(asked, name="desk", spaces=["kiln-app"], rules=True).body["name"] == "desk"
    [codex] = knowr.collects(asked).body["tokens"]
    assert knowr.device("desk")["spaces"] == {"kiln-app": "read"} and knowr.device("laptop3") is None
    assert knowr.reads(codex["token"]) == {"desk", "kiln-app"}
    [client] = [one for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "desk"]
    assert client["name"] == "codex-mcp-client-desk" and client["permissions"] == ["ask", "tell", "rules"]


def test_an_agent_that_asks_again_keeps_its_id_and_gets_a_new_token(knowr):
    first = knowr.asks("laptop4", CODEX)
    knowr.approves(first)
    [old] = knowr.collects(first).body["tokens"]
    ids = lambda: {one["name"]: one["id"] for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "laptop4"}
    before = ids()
    again = knowr.asks("laptop4", CODEX, {"tool": "codex", "name": "codex-box"})
    seen = knowr.local("POST", "/v0/admin/asking", {"code": again["code"]}).body
    assert seen["device"]["name"] == "laptop4" and seen["spaces"] is None and [one["replaces"] for one in seen["clients"]] == ["codex-mcp-client-laptop4", None]
    assert "keeps the spaces it gets" in knowr.approves(again, spaces=["kiln-app"]).body["error"]
    assert knowr.approves(again).status == 200 and knowr.http("GET", "/v0/spaces", token=old["token"]).status == 200, "the old token works until the new one is picked up"
    new = [one["token"] for one in knowr.collects(again).body["tokens"]]
    assert knowr.http("GET", "/v0/spaces", token=old["token"]).status == 401 and all(knowr.http("GET", "/v0/spaces", token=token).status == 200 for token in new)
    assert ids().items() >= before.items() and set(ids()) == {"codex-mcp-client-laptop4", "codex-box-laptop4"}


def test_an_agent_that_asks_again_may_do_what_it_could_before(knowr):
    connect = lambda **more: (asked := knowr.asks("laptop12", CODEX), knowr.approves(asked, **more), knowr.collects(asked))
    may = lambda: next(one["permissions"] for one in knowr.local("GET", "/v0/admin/clients").body["clients"] if one["device"] == "laptop12")
    connect()
    assert knowr.cli("client", "set", "codex-mcp-client-laptop12", "--allow", "ask").returncode == 0
    connect()
    assert may() == ["ask"]
    assert knowr.cli("client", "set", "codex-mcp-client-laptop12", "--allow", "ask", "--allow", "tell").returncode == 0
    connect(rules=True)
    assert may() == ["ask", "tell", "rules"]


def test_no_other_computer_connects_as_the_one_that_knowr_runs_on(knowr):
    [own] = [device for device in knowr.local("GET", "/v0/admin/devices").body["devices"] if device["here"]]
    assert knowr.local("POST", f"/v0/admin/devices/{own['id']}", {"name": "laptop1"}).status == 200
    asked = knowr.asks("laptop1", CODEX, {"type": "vacuum"})
    seen = knowr.local("POST", "/v0/admin/asking", {"code": asked["code"]}).body
    assert seen["taken"] == "laptop1 is the device that knowr runs on, so this one needs another name"
    assert seen["device"] is None and [one["replaces"] for one in seen["clients"]] == [None, None] and "everywhere" in seen["spaces"]
    assert knowr.approves(asked).body["error"] == seen["taken"] and knowr.collects(asked).body == {"status": "waiting"}
    assert "needs another name; add --name" in knowr.cli("device", "approve", asked["code"], "--yes").stderr
    assert knowr.local("POST", "/v0/admin/asking", {"code": asked["code"], "name": "laptop13"}).body["taken"] is None
    assert knowr.cli("device", "approve", asked["code"], "--name", "laptop13", "--yes").returncode == 0
    codex, _ = knowr.collects(asked).body["tokens"]
    assert knowr.reads(codex["token"]) == {"laptop13", "everywhere"}


def test_a_device_that_never_comes_back_leaves_nothing(knowr):
    asked = knowr.asks("laptop14", CODEX)
    assert knowr.approves(asked).status == 200
    everything = "".join(knowr.cli(*command).stdout for command in (("device", "list"), ("client", "list"), ("space", "list")))
    assert "laptop2" in everything and "laptop14" not in everything


def test_only_the_device_that_was_approved_is_connected(knowr):
    first, second = knowr.asks("laptop16", CODEX), knowr.asks("laptop16", CODEX)
    assert knowr.approves(first).status == knowr.approves(second, spaces=["kiln-app"]).status == 200, "neither is there yet"
    [codex] = knowr.collects(first).body["tokens"]
    refused = knowr.collects(second)
    assert refused.status == 400 and "laptop16 was connected since this was approved" in refused.body["error"]
    assert knowr.reads(codex["token"]) == {"laptop16", "everywhere"}
    again = knowr.asks("laptop16", CODEX)
    knowr.approves(again)
    knowr.local("DELETE", f"/v0/admin/devices/{knowr.device('laptop16')['id']}")
    assert "was removed" in knowr.collects(again).body["error"] and knowr.device("laptop16") is None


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


def test_a_knowr_of_its_own_gets_only_copies(knowr):
    asked = knowr.asks("laptop11", {"type": "copy"})
    [seen] = knowr.local("POST", "/v0/admin/asking", {"code": asked["code"]}).body["clients"]
    assert (seen["label"], seen["permissions"], seen["can_have"]) == ("a knowr of its own", ["copy"], ["copy"])
    said = knowr.cli("device", "approve", asked["code"], "--space", "kiln-app", "--rules", "--yes").stdout
    assert "asks to connect a knowr of its own." in said and "keeps a copy of each space that it can read here" in said and "set rules" not in said
    [copy] = knowr.collects(asked).body["tokens"]
    assert knowr.reads(copy["token"]) == {"laptop11", "kiln-app"}
    assert knowr.http("GET", "/v0/s/kiln-app/copy", token=copy["token"]).status == 200
    assert knowr.http("POST", "/v0/s/kiln-app/ask", {"query": "kiln"}, token=copy["token"]).status == 403


def test_a_refused_device_is_told_once(knowr):
    asked = knowr.asks("laptop5", CODEX)
    assert knowr.local("POST", "/v0/admin/asking/refuse", {"code": asked["code"]}).body == {"refused": "laptop5"}
    assert knowr.collects(asked).body == {"status": "refused"} and knowr.collects(asked).status == 404
    assert "laptop5" not in knowr.cli("device", "list").stdout


def test_only_someone_signed_in_can_approve(knowr):
    asked, token = knowr.asks("laptop6", CODEX), knowr.client("asker", tool="codex")
    for path in ("", "/approve", "/refuse"):
        assert knowr.http("POST", f"/v0/admin/asking{path}", {"code": asked["code"]}, token=token).status == 404
        for key in (token, "", "knowr_wrong"):
            assert knowr.local("POST", f"/v0/admin/asking{path}", {"code": asked["code"]}, headers={"Authorization": f"Bearer {key}"}).status in (401, 403)
    assert knowr.collects(asked).body == {"status": "waiting"}


def test_a_device_belongs_to_whoever_approves_it(knowr):
    assert knowr.local("POST", "/v0/admin/users", {"name": "bob", "password": PASSWORD, "spaces": {"kiln-app": "contributor"}}).status == 200
    bob = {"Authorization": f"Bearer {knowr.local('POST', '/v0/sign-in', {'name': 'bob', 'password': PASSWORD}).body['key']}"}
    asked = knowr.asks("laptop7", CODEX)
    seen = knowr.local("POST", "/v0/admin/asking", {"code": asked["code"]}, headers=bob).body
    assert seen["spaces"] == {"kiln-app": False}
    refused = knowr.local("POST", "/v0/admin/asking/approve", {"code": asked["code"], "spaces": ["everywhere"]}, headers=bob)
    assert refused.status == 404 and "bob has no space" in refused.body["error"]
    assert knowr.local("POST", "/v0/admin/asking/approve", {"code": asked["code"]}, headers=bob).status == 200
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
    asked = knowr.asks("laptop10", {"tool": "claude-code"}, CODEX)
    assert "needs a terminal, or --yes" in knowr.cli("device", "approve", asked["code"]).stderr
    done = knowr.cli("device", "approve", asked["code"].lower(), "--space", "kiln-app", "--space", "user", "--yes")
    assert done.returncode == 0, done.stderr
    assert done.stdout.splitlines() == ["laptop10, a new device, asks to connect Claude Code and Codex.", "It gets a space of its own, and can read kiln-app, everywhere.", "laptop10 can connect now. It finishes by itself in a few seconds."]
    assert knowr.collects(asked).body["status"] == "connected"
    assert "no device is asking with that code" in knowr.cli("device", "approve", asked["code"], "--yes").stderr
    again = knowr.asks("laptop10", CODEX)
    said = knowr.cli("device", "approve", again["code"], "--yes").stdout
    assert "a device you have already, asks to connect Codex." in said and "codex-mcp-client-laptop10 keeps its spaces and permissions, with a new token." in said and "It gets laptop10, everywhere (read only), kiln-app (read only)." in said
