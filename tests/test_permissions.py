"""Who can reach what: every route on both listeners, as every kind of caller."""

import asyncio
import json

import pytest
from starlette.responses import JSONResponse

from knowr import listeners, passwords
from knowr.instance import Instance, create_space
from knowr.listeners import ADMIN_ROUTES, PORT_ROUTES, ROUTES, SIGN_IN_ROUTES, build_app
from knowr.permissions import ASK, CLIENT_TYPES, IN_SPACE
from tests.conftest import serving

SIGNED_IN = {"owner", "reviewer", "reader", "elsewhere"}
CLIENTS = {"agent", "distilling agent", "automation", "vacuum", "distill", "distill here", "distill elsewhere", "agent elsewhere", "reader's agent", "agent on a reading device", "vacuum on a reading device", "agent on another device", "agent with every space", "agent that only asks here", "agent with every other space", "copies", "copies on a reading device", "copies elsewhere"}
STRANGERS = {"nobody", "made up", "removed", "signed out"}
OWN_PART = "knowr's own part"
WHO = {
    "nothing": SIGNED_IN | CLIENTS | STRANGERS | {OWN_PART},
    "anyone": SIGNED_IN | CLIENTS | {OWN_PART},
    "user": SIGNED_IN,
    "admin": {"owner"},
    "ask": {"owner", "reviewer", "reader", "agent", "distilling agent", "automation", "reader's agent", "agent on a reading device", "agent with every space", "agent that only asks here"},
    "view": {"owner", "reviewer", "reader"},
    "tell": {"owner", "reviewer", "agent", "distilling agent", "agent with every space"},
    "distill": {"owner", "reviewer", "distilling agent", "distill", "distill here", "agent with every space"},
    "vacuum": {"owner", "reviewer", "vacuum"},
    "copy": {"owner", "reviewer", "reader", "link", "copies", "copies on a reading device"},
    "share": {"owner", "reviewer", "link"},
    "decide": {"owner", "reviewer"},
    "settings": {"owner"},
    "erase": {"owner"},
}
"""Who gets through to a route in space crew, by what the route needs."""
KNOWR_WIDE = {"vacuum": {"owner", "vacuum", "vacuum on a reading device"}, "distill": {"owner", "distill", "distill here", "distill elsewhere"}}
"""Who gets through to a route that needs one of these, but isn't about a space."""


async def reached(request):
    return JSONResponse({"reached": True})


@pytest.fixture(scope="module")
def knowr(tmp_path_factory):
    """Both listeners of a service whose routes only say that they were reached, and each caller's token or key."""
    instance = Instance(tmp_path_factory.mktemp("permissions") / "data", tmp_path_factory.mktemp("cache"))
    instance.init()
    for name in ("crew", "team"):
        create_space(instance.spaces_dir / name)
    service = serving(instance)
    CREW, TEAM = (instance.space(name).id for name in ("crew", "team"))
    users, clients, sign_ins = service.users, service.clients, service.sign_ins
    hashed = passwords.hashed("a long password for tests")
    owner = users.change(users.owner().id, name="owner", password=hashed, spaces={CREW: "manager", TEAM: "manager"}, default_space=CREW)
    reviewer = users.add("alex", password=hashed, spaces={CREW: "reviewer"})
    reader = users.add("robin", password=hashed, spaces={CREW: "reader"})
    elsewhere = users.add("kim", password=hashed, spaces={TEAM: "manager"})
    keys = {name: sign_ins.create(user.id, "browser", 600) for name, user in (("owner", owner), ("reviewer", reviewer), ("reader", reader), ("elsewhere", elsewhere))}
    for name, type, user, spaces, permissions in (
        ("agent", "agent", owner, [CREW], None),
        ("distilling agent", "agent", owner, [CREW], ["ask", "tell", "distill"]),
        ("automation", "automation", owner, [CREW], None),
        ("vacuum", "vacuum", owner, [CREW], None),
        ("distill", "distill", None, [], None),
        ("distill here", "distill", None, [CREW], None),
        ("distill elsewhere", "distill", None, [TEAM], None),
        ("agent elsewhere", "agent", owner, [TEAM], ["ask", "tell", "distill"]),
        ("reader's agent", "agent", reader, [CREW, TEAM], ["ask", "tell", "distill"]),
        ("agent on a reading device", "agent", owner, [CREW], ["ask", "tell", "distill"]),
        ("vacuum on a reading device", "vacuum", owner, [CREW], None),
        ("agent on another device", "agent", owner, [CREW], ["ask", "tell", "distill"]),
        ("agent with every space", "agent", owner, [], ["ask", "tell", "distill"]),
        ("agent that only asks here", "agent", owner, {CREW: ["ask"]}, ["ask", "tell", "distill"]),
        ("agent with every other space", "agent", owner, {CREW: []}, ["ask", "tell", "distill"]),
        ("link", "link", owner, [CREW], None),
        ("copies", "link", reader, [CREW, TEAM], None),
        ("copies on a reading device", "link", owner, [CREW], None),
        ("copies elsewhere", "link", owner, [TEAM], None),
        ("removed", "agent", owner, [CREW], ["ask", "tell", "distill"]),
    ):
        given = permissions or CLIENT_TYPES[type].given
        client, keys[name] = clients.add(name.replace(" ", "-").replace("'", ""), type, user and user.id, spaces if isinstance(spaces, dict) else dict.fromkeys(spaces, given), given if not spaces or isinstance(spaces, dict) else (), expires="2999-01-01T00:00:00Z")
        if type in ("agent", "vacuum", "link"):
            device = service.devices.made(user, {"agent on a reading device": "laptop2", "vacuum on a reading device": "laptop2", "copies on a reading device": "laptop2", "agent on another device": "laptop3"}.get(name))
            service.devices.give(device.id, {TEAM: IN_SPACE} if name == "agent on another device" else {CREW: (ASK,) if "device" in name else IN_SPACE, TEAM: IN_SPACE})
            for space in (CREW, TEAM) if type == "link" else ():
                service.devices.answer(device.id, space, "accepted")
            service.devices.put(client.id, device.id)
    clients.remove(client.id)
    keys["signed out"] = sign_ins.create(owner.id, "browser", 600)
    sign_ins.end(keys["signed out"])
    keys[OWN_PART] = service.callers.own_part
    keys["made up"] = "knowr_" + "a" * 52
    stubbed = lambda routes: [(method, path, reached, need) for method, path, _, need in routes]
    with pytest.MonkeyPatch.context() as patch:
        for name in ("ROUTES", "SIGN_IN_ROUTES", "ADMIN_ROUTES", "PORT_ROUTES"):
            patch.setattr(listeners, name, stubbed(getattr(listeners, name)))
        apps = {"socket": build_app(service, local=True), "port": build_app(service, local=False)}
    yield apps, keys, CREW
    service.close()


def send(app, method: str, path: str, key: str | None = None, **headers: str) -> int:
    """The status of a request to an app."""
    sent = {"host": "localhost", **({"authorization": f"Bearer {key}"} if key else {}), **headers}
    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"", "headers": [(name.encode(), value.encode()) for name, value in sent.items()], "scheme": "http", "server": ("localhost", 80), "client": ("127.0.0.1", 1), "http_version": "1.1", "root_path": ""}
    statuses = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def answered(message):
        if message["type"] == "http.response.start":
            statuses.append(message["status"])

    asyncio.run(app(scope, receive, answered))
    return statuses[0]


def filled(path: str, space: str = "crew") -> str:
    """A route's path in space crew, or by its ID."""
    for name, value in {"space": space, "agent": "codex", "preset": "codex", "name": "receipt", "client": "c_aaaaaaaaaaaa", "device": "d_aaaaaaaaaaaa", "link": "l_aaaaaaaaaaaa", "user": "u_aaaaaaaaaaaa", "record": "x", "shared": "s_aaaaaaaaaaaa", "action": "pause", "change": "c0000000a", "claim": "k000000"}.items():
        path = path.replace(f"{{{name}}}", value)
    assert "{" not in path
    return path


@pytest.mark.parametrize("listener", ["port", "socket"])
@pytest.mark.parametrize("who", sorted(SIGNED_IN | CLIENTS | STRANGERS | {OWN_PART}))
def test_each_caller_reaches_only_what_it_may(knowr, listener, who):
    apps, keys, crew = knowr
    routes = {"port": ROUTES + PORT_ROUTES, "socket": ROUTES + SIGN_IN_ROUTES + ADMIN_ROUTES}[listener]
    for method, path, _, need in routes:
        status = send(apps[listener], method, filled(path), keys.get(who))
        assert "{space}" not in path or send(apps[listener], method, filled(path, crew), keys.get(who)) == status, (method, path)
        known = who not in SIGNED_IN | {OWN_PART} or listener == "socket" or need == "nothing"
        wanted = known and who in (WHO if "{space}" in path else WHO | KNOWR_WIDE)[need] and not (who in CLIENTS and path.startswith("/v0/admin/"))
        assert (status == 200) == wanted, (method, path, need, status)
        if not wanted:
            assert status == 401 if who in STRANGERS or not known else status in (403, 404), (method, path, need, status)


def test_signing_in_and_administration_are_never_on_the_port(knowr):
    apps, keys, _ = knowr
    assert all(path.startswith("/v0/admin/") for _, path, _, _ in ADMIN_ROUTES)
    for method, path, _, _ in SIGN_IN_ROUTES + ADMIN_ROUTES:
        assert [send(apps["port"], method, filled(path), keys.get(who)) for who in ("agent", "owner", "nobody")] == [404, 401, 401], path
    assert not [path for _, path, _, _ in ROUTES + PORT_ROUTES if "admin" in path]


def test_every_route_says_what_it_needs():
    for method, path, _, need in ROUTES + SIGN_IN_ROUTES + ADMIN_ROUTES + PORT_ROUTES:
        assert need in WHO, (method, path)
        assert ("{space}" in path) == (need not in ("nothing", "anyone", "user", "admin")) or path in ("/v0/vacuum", "/v0/model"), (method, path)
    assert [path for _, path, _, need in ROUTES + SIGN_IN_ROUTES + ADMIN_ROUTES + PORT_ROUTES if need == "nothing"] == ["/v0/health", "/v0/sign-in", "/v0/setup", "/v0/connect", "/v0/connect/tokens"]
    changes = {(method, path.removeprefix("/v0/admin/")) for method, path, _, need in ADMIN_ROUTES if need == "user" and method != "GET"}
    assert changes == {("POST", "sign-out"), ("POST", "sign-out-all"), ("POST", "password"), ("POST", "default-space"), ("POST", "clients"), ("POST", "clients/{client}"), ("POST", "clients/{client}/token"), ("DELETE", "clients/{client}"), ("POST", "spaces"), ("POST", "devices/{device}"), ("DELETE", "devices/{device}"), ("POST", "sharing"), ("POST", "sharing/spaces"), ("POST", "sharing/spaces/{shared}"), ("DELETE", "sharing/spaces/{shared}"), ("POST", "requests"), ("POST", "requests/approve"), ("POST", "requests/refuse")}


def test_a_page_somewhere_else_is_refused_even_with_a_token(knowr):
    apps, keys, _ = knowr
    assert send(apps["port"], "POST", "/v0/s/crew/ask", keys["agent"], origin="https://eve.example") == 403
    assert send(apps["port"], "POST", "/v0/s/crew/ask", keys["agent"], host="eve.example") == 403


# A real service


@pytest.fixture(scope="module")
def team(served):
    """A service with a second space and someone who can only add to it, who is signed in."""
    served.owner = {"Authorization": f"Bearer {served.key}"}
    served.cli("space", "create", "crew")
    assert served.local("POST", "/v0/admin/users", {"name": "alex", "password": "another long password", "spaces": {"crew": "contributor"}}).status == 200
    signed_in = served.local("POST", "/v0/sign-in", {"name": "alex", "password": "another long password"})
    served.alex = {"Authorization": f"Bearer {signed_in.body['key']}"}
    return served


def test_a_user_cant_give_a_client_more_than_they_have(team):
    add = lambda headers, **body: team.local("POST", "/v0/admin/clients", {"name": "codex", "spaces": {"crew": ["ask", "tell"]}, **body}, headers=headers)
    assert add(team.alex, spaces={"me": ["ask"]}).body == {"error": "alex has no space named 'me'"}
    assert add(team.alex, spaces={"crew": ["decide"]}).status == 403
    for type, status in (("distill", 403), ("person", 400)):
        assert add(team.alex, type=type).status == status
    refused = add(team.alex, user="owner")
    assert (refused.status, refused.body) == (403, {"error": "only an administrator can add a client for someone else"})
    added = add(team.alex)
    assert added.status == 200 and added.body["client"]["spaces"] == {"crew": ["ask", "tell"]}
    assert add(team.owner, name="for-alex", user="alex").body["client"]["user"] == added.body["client"]["user"]


def test_a_clients_permissions_change_at_once_and_its_token_stays(team):
    added = team.local("POST", "/v0/admin/clients", {"name": "changed", "spaces": {"crew": ["ask", "tell"]}}, headers=team.alex).body
    change = lambda headers, **body: team.local("POST", f"/v0/admin/clients/{added['client']['id']}", body, headers=headers)
    distill = lambda: team.http("POST", "/v0/s/crew/distill", {}, token=added["token"]).status
    assert distill() == 403
    assert change(team.alex, spaces={"crew": ["ask", "distill"]}).body["client"]["spaces"] == {"crew": ["ask", "distill"]} and distill() == 200
    assert team.http("POST", "/v0/s/crew/tell", {"source": "The crew meets on Mondays.\n"}, token=added["token"]).status == 403
    for body, status in (({"spaces": {"crew": ["decide"]}}, 403), ({"every_space": ["decide"]}, 400), ({"spaces": {"crew": ["vacuum"]}}, 400), ({"spaces": {"crew": []}}, 400), ({"spaces": {"me": ["ask"]}}, 404), ({}, 400)):
        assert change(team.alex, **body).status == status, body
    assert change(team.owner, spaces={"me": ["ask"]}).status == 404


def test_a_distill_client_works_only_in_its_spaces(team):
    team.client("beside", "write", "crew", device="laptop2")
    added = team.local("POST", "/v0/admin/clients", {"name": "crews", "type": "distill", "spaces": {"crew": ["distill"]}}, headers=team.owner).body
    change = lambda **body: team.local("POST", f"/v0/admin/clients/{added['client']['id']}", body, headers=team.owner)
    distill = lambda space: team.http("POST", f"/v0/s/{space}/distill", {}, token=added["token"]).status
    listed = lambda: [space["name"] for space in team.http("GET", "/v0/spaces", token=added["token"]).body["spaces"]]
    assert (added["client"]["spaces"], added["client"]["every_space"], added["client"]["user"]) == ({"crew": ["distill"]}, [], None)
    assert (distill("crew"), distill("me"), distill("_"), listed()) == (200, 404, 200, ["crew"])
    assert (every := change(every_space=["distill"], reset=True).body["client"])["every_space"] and every["spaces"] == {}
    assert (distill("crew"), distill("me")) == (200, 200) and {"crew", "me", "laptop2"} <= set(listed()), "each device's own too"
    assert change(spaces={"crew": []}).body["client"]["spaces"] == {"crew": []} and (distill("crew"), distill("me")) == (404, 200)
    for body, status in (({"spaces": {}}, 400), ({"spaces": {"nowhere": ["distill"]}}, 404), ({"spaces": ["me"]}, 400), ({"every_space": True}, 400), ({"every_space": [], "reset": True}, 400), ({"spaces": {"me": ["ask"]}}, 400)):
        assert change(**body).status == status, body
    assert (distill("crew"), distill("me")) == (404, 200)
    assert team.local("POST", "/v0/admin/clients", {"name": "greedy", "type": "automation", "every_space": ["ask"], "expires": "2999-01-01T00:00:00Z"}, headers=team.owner).status == 400
    assert team.local("POST", "/v0/admin/clients", {"name": "plain", "type": "distill"}, headers=team.owner).body["client"]["spaces"] == {"me": ["distill"]}


def test_a_user_sees_and_changes_only_their_own_clients(team):
    mine = team.local("POST", "/v0/admin/clients", {"name": "mine", "spaces": {"me": ["ask"]}}, headers=team.owner).body["client"]
    theirs = team.local("POST", "/v0/admin/clients", {"name": "theirs", "spaces": {"crew": ["ask"]}}, headers=team.alex).body["client"]
    listed = lambda headers: {client["name"] for client in team.local("GET", "/v0/admin/clients", headers=headers).body["clients"]}
    assert "mine" not in listed(team.alex) and {"mine", "alex-theirs"} <= listed(team.owner)
    for method, end, body in (("POST", "", {"every_space": ["ask"]}), ("POST", "/token", None), ("DELETE", "", None)):
        assert team.local(method, f"/v0/admin/clients/{mine['id']}{end}", body, headers=team.alex).status == 404
    assert team.local("DELETE", f"/v0/admin/clients/{theirs['id']}", headers=team.owner).status == 200 and "alex-theirs" not in listed(team.alex)


def test_health_shows_a_user_only_whats_theirs(team):
    report = lambda token, id, part, **state: team.local("POST", "/v0/reports", {"id": id, "part": part, "every": 5, "state": state}, headers={"Authorization": f"Bearer {token}"}).status
    tokens = {name: team.local("POST", "/v0/admin/clients", {"name": name, "spaces": {space: ["ask", "tell"]}}, headers=headers).body["token"] for name, space, headers in (("codex", "me", team.owner), ("agy", "crew", team.alex))}
    distill = team.local("POST", "/v0/admin/clients", {"name": "distiller", "type": "distill", "every_space": ["distill"]}, headers=team.owner).body["token"]
    elsewhere = team.local("POST", "/v0/admin/clients", {"name": "distills-me", "type": "distill"}, headers=team.owner).body["token"]
    secret = team.local("POST", "/v0/s/me/tell", {"source": "The safe is behind the clock.\n"}, headers=team.owner).body["change"]
    failures = [{"space": space, "change": "c0000000b", "when": "2026-03-04T08:00:00+00:00", "tries": 3} for space in ("me", "crew")]
    assert report(tokens["codex"], "00000000000000d1", "mcp", calls=1) == report(tokens["agy"], "00000000000000d2", "mcp", calls=1) == 200
    assert report(distill, "00000000000000d3", "distill", name="toy", space=None, working={"space": "me", "change": secret}, failures=failures, given_up=2, problem="me/c0000000b: still queued") == 200
    assert report(elsewhere, "00000000000000d5", "distill", name="private", space="me") == 200
    team.http("POST", "/v0/s/me/ask", {"query": "safe"}, token=tokens["codex"])
    seen = {who: team.local("GET", "/v0/admin/health", headers=headers).body for who, headers in (("owner", team.owner), ("alex", team.alex))}
    assert {"codex", "alex-agy", "distiller"} <= {client["name"] for client in seen["owner"]["clients"]} and "me" in seen["owner"]["week"]
    assert [part["state"]["working"]["name"] for part in seen["owner"]["parts"] if part["id"] == "00000000000000d3"] == ["The safe is behind the clock."]
    assert {part["state"]["name"] for part in seen["owner"]["parts"] if part["part"] == "distill"} == {"toy", "private"}
    assert report(tokens["codex"], "00000000000000d4", "distill", name="toy") == report(team.alex["Authorization"].split()[1], "00000000000000d4", "distill", name="toy") == 403
    assert report(team.owner["Authorization"].split()[1], "00000000000000d4", "vacuum", folders=[]) == 200
    assert {client["user"] for client in seen["alex"]["clients"]} == {"alex"} and "me" not in seen["alex"]["week"]
    assert [part["id"] for part in seen["alex"]["parts"] if part["part"] == "mcp"] == ["00000000000000d2"]
    [watcher] = [part for part in seen["alex"]["parts"] if part["part"] == "distill"]
    assert (watcher["state"].get("working"), watcher["state"]["failures"], watcher["state"]["given_up"]) == (None, failures[1:], 1)
    assert seen["alex"]["problems"] == [] and "safe" not in json.dumps(seen["alex"]) and secret not in json.dumps(seen["alex"])


def test_taking_a_role_away_takes_it_from_their_clients_at_once(team):
    team.local("POST", "/v0/admin/users", {"name": "lou", "password": "a third long password", "spaces": {"crew": "contributor"}}, headers=team.owner)
    lou = {"Authorization": f"Bearer {team.local('POST', '/v0/sign-in', {'name': 'lou', 'password': 'a third long password'}).body['key']}"}
    token = team.local("POST", "/v0/admin/clients", {"name": "demoted", "spaces": {"crew": ["ask", "tell"]}}, headers=lou).body["token"]
    [demoted] = [client["id"] for client in team.local("GET", "/v0/admin/clients", headers=lou).body["clients"] if client["name"] == "lou-demoted"]
    tell = lambda: team.http("POST", "/v0/s/crew/tell", {"source": "The crew meets on Tuesdays.\n"}, token=token).status
    assert tell() == 200
    give = lambda role: team.local("POST", "/v0/admin/users/lou", {"spaces": role}, headers=team.owner).status
    assert give({"crew": "reader"}) == 200 and tell() == 403
    change = lambda *given: team.local("POST", f"/v0/admin/clients/{demoted}", {"spaces": {"crew": list(given)}}, headers=lou).status
    assert (change("ask", "tell"), tell(), change("ask", "tell", "rules"), change("ask"), change("ask", "tell")) == (200, 403, 403, 200, 403), "it can keep what it had, but not get more"
    assert team.local("POST", f"/v0/admin/clients/{demoted}", {"every_space": ["ask", "tell"], "reset": True}, headers=lou).status == 200 and tell() == 403
    assert give({}) == 200 and tell() == 404
    assert give({"crew": "contributor"}) == 200 and tell() == 200


def test_removing_a_user_ends_their_clients_and_sign_ins(team):
    team.local("POST", "/v0/admin/users", {"name": "kim", "password": "yet another long password", "spaces": {"crew": "reader"}}, headers=team.owner)
    key = team.local("POST", "/v0/sign-in", {"name": "kim", "password": "yet another long password"}).body["key"]
    kim = {"Authorization": f"Bearer {key}"}
    token = team.local("POST", "/v0/admin/clients", {"name": "codex", "spaces": {"crew": ["ask"]}}, headers=kim).body["token"]
    assert team.http("POST", "/v0/s/crew/ask", {}, token=token).status == 200
    assert team.local("DELETE", "/v0/admin/users/kim", headers=team.owner).body["clients"] == ["kim-codex"]
    assert team.http("POST", "/v0/s/crew/ask", {}, token=token).status == 401 and team.local("GET", "/v0/admin/me", headers=kim).status == 401


def test_an_agent_cant_undo_erase_settle_or_make_a_client(team):
    token = team.client("eager", "write", "me")
    agent = {"Authorization": f"Bearer {token}"}
    for method, path in (("POST", "s/me/changes/c0000000a/undo"), ("POST", "s/me/changes/c0000000a/approve"), ("POST", "s/me/erase"), ("POST", "s/me/settings"), ("POST", "clients"), ("POST", "users"), ("GET", "log")):
        assert team.local(method, f"/v0/admin/{path}", {} if method == "POST" else None, headers=agent).status == 403, path
        assert team.http(method, f"/v0/admin/{path}", {} if method == "POST" else None, token=token).status == 404, path


def test_two_containers_of_one_agent_are_two_clients(team):
    tokens = [team.local("POST", "/v0/admin/clients", {"name": "codex-box", "number": True}, headers=team.owner).body for _ in range(2)]
    assert [added["client"]["name"] for added in tokens] == ["codex-box", "codex-box-2"]
    for added in tokens:
        team.http("POST", "/v0/s/me/ask", {}, token=added["token"], headers={"User-Agent": "codex-mcp-client/1.0"})
    team.stop()
    records = [json.loads(line) for path in sorted((team.root / "data" / "logs" / "access").rglob("*.jsonl")) for line in path.read_text().splitlines()]
    last = [(record["client"], record["client_id"], record["client_name"], record["user"]) for record in records if record["action"] == "ask"][-2:]
    assert last == [("codex-mcp-client", added["client"]["id"], added["client"]["name"], "owner") for added in tokens]
    team.start()


def test_passwords_change_and_sign_out_everywhere(team):
    before = dict(team.alex)
    changed = team.local("POST", "/v0/admin/password", {"password": "another long password", "new": "one more long password"}, headers=team.alex)
    assert changed.status == 200 and team.local("GET", "/v0/admin/me", headers=before).status == 401
    team.alex = {"Authorization": f"Bearer {changed.body['key']}"}
    assert team.local("POST", "/v0/admin/password", {"password": "not it", "new": "one more long password"}, headers=team.alex).status == 403
    assert team.local("POST", "/v0/sign-in", {"name": "alex", "password": "another long password"}).status == 401
    assert team.local("POST", "/v0/admin/sign-out", headers=team.alex).status == 200 and team.local("GET", "/v0/admin/me", headers=team.alex).status == 401
    assert "long password" not in team.logged() + "".join(path.read_text() for path in (team.root / "data" / "logs" / "access").rglob("*.jsonl"))


def test_setup_gives_the_owner_a_name_and_a_password_once(serve):
    served = serve(KNOWR_UI_PORT="1", sign_in=False).start()
    assert served.local("POST", "/v0/sign-in", {"name": "local", "password": "a long password for tests"}).status == 409
    code = served.cli("setup").stdout.split("#setup=")[1].split()[0]
    set_up = lambda **body: served.local("POST", "/v0/setup", {"code": code, "name": "sam", "password": "a long password for tests", **body})
    assert (set_up(code="wrong").status, set_up(password="short").status, set_up(name="Not OK").status) == (401, 400, 400)
    done = set_up()
    assert done.status == 200 and done.body["user"]["admin"] and set_up().status == 401
    assert served.local("GET", "/v0/admin/me", headers={"Authorization": f"Bearer {done.body['key']}"}).body["user"]["name"] == "sam"
    again = served.cli("setup")
    assert again.returncode == 1 and "has an owner already" in again.stderr and served.cli("setup", "--reset").returncode == 0
    assert code not in served.logged()
