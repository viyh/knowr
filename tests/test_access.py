"""The access and debug logs: what a record holds, who a request says it's from, what's written and kept, and what a
real service records."""

import json
import time
from datetime import UTC, datetime, timedelta

import jsonschema
import pytest

from knowr import __version__, access, files, listeners
from knowr.access import Log, Record

NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
CHECKS = {name: jsonschema.Draft202012Validator(files.schema(name)) for name in ("access", "debug")}


class Clock:
    def __init__(self):
        self.now = NOON


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def settings():
    return {"keep": "365d", "debug": False, "keep_debug": "7d"}


@pytest.fixture
def log(tmp_path, clock, settings):
    return Log(tmp_path / "logs", lambda: settings, lambda space, text: "swordfish" not in text, lambda: clock.now)


def lines(folder, name: str) -> list[dict]:
    """A log's records, each checked against its schema."""
    found = [json.loads(line) for path in sorted((folder / name).glob("*/*/*.jsonl")) for line in path.read_text().splitlines()]
    for record in found:
        CHECKS[name].validate(record)
        assert list(record) == files.schema(name)["required"]
    return found


def record(clock, action: str = "ask", **values) -> Record:
    return Record(action=action, time=access.stamp(clock.now), **{"space": "me", "client": "codex", "interface": "mcp", "status": 200, **values})


@pytest.mark.parametrize("agent,client,version,interface,trigger", [
    ("claude-code/2.1.0 knowr-mcp/1.0", "claude-code", "2.1.0", "mcp", "call"),
    ("codex-mcp-client/0.50 knowr-mcp/1.0", "codex-mcp-client", "0.50", "mcp", "call"),
    ("antigravity-client knowr-hook/1.0", "antigravity-client", None, "hook", "call"),
    ("copilot-cli/1.5.0 knowr-mcp/1.0", "copilot-cli", "1.5.0", "mcp", "call"),
    ("knowr-cli/1.0", "knowr-cli", "1.0", "cli", "call"),
    ("knowr-chat knowr-cli/1.0", "knowr-chat", "1.0", "cli", "call"),
    ("knowr-vacuum/1.0", "knowr-vacuum", "1.0", "internal", "auto"),
    ("knowr-vacuum knowr-cli/1.0", "knowr-vacuum", "1.0", "cli", "call"),
    ("Mozilla/5.0 (Macintosh; knowr-ui/1.0) Gecko/1", "mozilla", "5.0", "api", "call"),
    ("curl/8.17", "curl", "8.17", "api", "call"),
    ("\x00 ()", "unknown", None, "api", "call"),
    (None, "unknown", None, "api", "call"),
])  # fmt: skip
def test_a_user_agent_says_who_asks_and_how(agent, client, version, interface, trigger):
    found = access.caller(agent, "s-1")
    assert (found["client"], found["client_version"], found["interface"], found.get("trigger", "call")) == (client, version, interface, trigger)


def test_a_session_that_isnt_an_id_is_left_out():
    assert access.caller("agy knowr-hook/1", "s-1")["session"] == "s-1"
    assert access.caller("agy knowr-hook/1", "two words")["session"] is access.caller("agy", "x" * 65)["session"] is None


def test_a_record_names_what_it_touched_once_and_never_a_sources_text(log, clock, tmp_path):
    log.write(record(clock, claims=["k111111", "k222222", "k111111"], pages=["pages/boats.md"], sources=["raw/2026/03/2026-03-10-the-red-boat-0a1b2c3d.md"], changes=["c11111111", None]))
    [found] = lines(tmp_path / "logs", "access")
    assert (found["type"], found["claims"], found["sources"], found["changes"]) == ("read", ["k111111", "k222222"], ["0a1b2c3d"], ["c11111111"])
    [path] = (tmp_path / "logs" / "access").glob("*/*/*")
    assert path.relative_to(tmp_path / "logs" / "access").as_posix() == "2026/03/2026-03-10.jsonl" and path.stat().st_mode & 0o777 == 0o600


def test_every_action_has_the_type_the_schema_allows():
    allowed = files.schema("access")["properties"]
    assert set(access.TYPES) == set(allowed["action"]["enum"]) and set(access.TYPES.values()) == set(allowed["type"]["enum"])
    operations = {operation for _, _, endpoint, _ in listeners.ROUTES + listeners.SIGN_IN_ROUTES + listeners.ADMIN_ROUTES if (operation := getattr(endpoint, "operation", None))}
    assert len(operations) > 40 and {action for action, _ in operations} <= set(access.TYPES)
    assert {mode for _, mode in operations} <= set(allowed["mode"]["enum"])


def test_a_line_cut_short_stays_and_the_next_starts_its_own(log, clock, tmp_path):
    log.write(record(clock))
    [path] = (tmp_path / "logs" / "access").glob("*/*/*")
    with open(path, "a") as file:
        file.write('{"version":1,"id":"')
    log.write(record(clock))
    first, cut, last = path.read_text().splitlines()
    assert json.loads(first)["id"] != json.loads(last)["id"] and cut == '{"version":1,"id":"'


def test_the_debug_log_holds_text_only_while_its_on(log, clock, settings, tmp_path):
    asked = lambda query: record(clock, text=access.Text(query=query, answer=f"About {query}"))
    log.write(asked("sails"))
    assert not (tmp_path / "logs" / "debug").exists() and log.debugging is None
    settings["debug"] = True
    log.write(asked("ropes"))
    log.write(asked("the password is swordfish"))
    log.write(record(clock, "tell", outcome="refused", text=access.Text(error="it holds a secret")))
    log.write(record(clock, "approve"))
    ropes, hidden, refused = lines(tmp_path / "logs", "debug")
    assert (ropes["query"], ropes["answer"], ropes["redacted"]) == ("ropes", "About ropes", False)
    assert (hidden["query"], hidden["answer"], hidden["redacted"]) == (None, None, True)
    assert (refused["query"], refused["error"]) == (None, "it holds a secret")
    kept = lines(tmp_path / "logs", "access")
    assert [item["id"] for item in kept[1:4]] == [ropes["id"], hidden["id"], refused["id"]] and "ropes" not in json.dumps(kept)
    assert log.debugging == access.stamp(NOON)


def test_a_problem_with_the_debug_log_leaves_the_access_log_its_line(log, clock, settings, tmp_path, monkeypatch):
    settings["debug"] = True
    monkeypatch.setattr(log, "safe", lambda space, text: 1 / 0)
    log.write(record(clock, text=access.Text(query="sails")))
    assert len(lines(tmp_path / "logs", "access")) == 1 == log.written and "division by zero" in log.problem
    log.write(record(clock, "approve"))
    assert log.problem is None and len(lines(tmp_path / "logs", "access")) == 2


def test_a_problem_writing_is_kept_until_it_works_again(log, clock, tmp_path):
    (tmp_path / "logs").write_text("in the way")
    log.write(record(clock))
    assert "can't write its logs" in log.problem
    (tmp_path / "logs").unlink()
    log.write(record(clock))
    assert log.problem is None


def test_old_files_go_and_that_is_recorded(log, clock, settings, tmp_path):
    settings.update(debug=True, keep="30d")
    asked = lambda: record(clock, text=access.Text(query="sails"))
    for days in (31, 30, 8, 7, 0):
        clock.now = NOON - timedelta(days=days)
        log.write(asked())
    (tmp_path / "logs" / "access" / "2026" / "03" / "notes.jsonl").write_text("mine")
    clock.now = NOON
    assert log.debug_until() == "2026-03-18"
    log.expire()
    assert [day.isoformat() for day in log.files("access")] == ["2026-02-08", "2026-03-02", "2026-03-03", "2026-03-10"]
    assert [day.isoformat() for day in log.files("debug")] == ["2026-03-03", "2026-03-10"]
    assert not (tmp_path / "logs" / "debug" / "2026" / "02").exists()
    last = [json.loads(line) for path in log.files("access").values() for line in path.read_text().splitlines() if '"clean"' in line][-1]
    assert (last["mode"], last["targets"]) == ("logs", ["access/2026-02-07", "debug/2026-02-07", "debug/2026-02-08", "debug/2026-03-02"])
    log.expire()
    assert sum(path.read_text().count('"clean"') for path in log.files("access").values()) == 1


# A real service


def logged(served, after: int = 0, count: int = 1, name: str = "access") -> list[dict]:
    """The records after the first ones, once there are as many as expected: each is written once its answer is sent."""
    deadline = time.monotonic() + 10
    while len(found := lines(served.root / "data" / "logs", name)[after:]) < count and time.monotonic() < deadline:
        time.sleep(0.05)
    return found


def new(served, do, count: int = 1) -> list[dict]:
    before = len(lines(served.root / "data" / "logs", "access"))
    do()
    return logged(served, before, count)


def pick(found: dict, *names: str) -> tuple:
    return tuple(found[name] for name in names)


def test_an_operation_is_recorded_with_who_asked_and_what_it_touched(served):
    [started] = logged(served)[:1]
    assert pick(started, "type", "action", "trigger", "client", "client_version", "interface", "status") == ("admin", "start", "auto", "knowr", __version__, "internal", None)
    [told] = new(served, lambda: served.cli("tell", "-", input="The dinghy is stored behind the shed.\n"))
    assert pick(told, "type", "action", "client", "client_version", "interface", "space", "outcome", "status") == ("write", "tell", "knowr-cli", __version__, "cli", "me", "ok", 200)
    assert told["input_chars"] == 38 and len(told["sources"]) == len(told["changes"]) == 1
    asking = {"session_id": "s-1", "cwd": "/work", "hook_event_name": "UserPromptSubmit", "prompt": "Where is the dinghy stored?"}
    [prompted] = new(served, lambda: served.cli("hook", "claude-code", input=json.dumps(asking)))
    assert pick(prompted, "action", "mode", "trigger", "client", "interface", "session", "found", "close") == ("ask", "search", "prompt", "claude-code", "hook", "s-1", 1, None)
    assert prompted["sources"] == told["sources"] and prompted["input_chars"] == 27 and prompted["output_chars"] > 0
    [searched] = new(served, lambda: served.cli("ask", "dinghy"))
    assert pick(searched, "mode", "trigger", "found", "close", "sources") == ("search", "call", 1, True, told["sources"])
    [began] = new(served, lambda: served.cli("hook", "codex", input=json.dumps({"session_id": "s-2", "hook_event_name": "SessionStart"})))
    assert pick(began, "mode", "trigger", "client", "session") == ("start", "session", "codex-mcp-client", "s-2")
    assert "dinghy" not in json.dumps([told, prompted, searched, began])


def test_what_is_refused_says_why(served, fake):
    [told] = new(served, lambda: served.local("POST", "/v0/s/me/tell", {"source": f"The key is {fake('knowr.token')}\n"}))
    assert pick(told, "outcome", "status", "reason", "sources", "client", "interface") == ("refused", 422, "secret", [], "unknown", "api")
    [asked] = new(served, lambda: served.local("POST", "/v0/s/me/ask", {"page": "pages/none.md"}, headers={"User-Agent": "curl/8.17"}))
    assert pick(asked, "mode", "outcome", "status", "reason", "client") == ("page", "refused", 400, "invalid", "curl")
    [lost] = new(served, lambda: served.local("POST", "/v0/s/nowhere/ask", {}))
    assert pick(lost, "space", "status", "reason") == (None, 404, "not-found")


def test_the_same_agent_with_two_tokens_has_two_ids(served):
    tokens = {name: served.client(name, "read") for name in ("codex-barn", "codex-boat")}
    ids = {client["name"]: client["id"] for client in served.local("GET", "/v0/admin/clients").body["clients"]}
    headers = {"User-Agent": "codex-mcp-client/0.5 knowr-mcp/1.0"}
    ask = lambda token: served.http("POST", "/v0/s/me/ask", {}, token=token, headers=headers)
    found = [pick(new(served, lambda token=token: ask(token))[0], "client", "client_id", "client_name", "user") for token in tokens.values()]
    assert found == [("codex-mcp-client", ids[name], name, "owner") for name in tokens]
    [here] = new(served, lambda: served.local("POST", "/v0/s/me/ask", {}, headers=headers))
    [hooked] = new(served, lambda: served.cli("hook", "codex", input=json.dumps({"hook_event_name": "SessionStart"})))
    assert [pick(found, "client_id", "user") for found in (here, hooked)] == [(None, "owner")] * 2
    [stranger] = new(served, lambda: ask("knowr_wrong"))
    assert (stranger["client"], stranger["client_id"]) == ("codex-mcp-client", None)
    assert pick(logged(served)[0], "client", "client_id") == ("knowr", None)


def test_every_use_of_a_token_is_recorded(served):
    token = served.client("deck", "read")
    listed = lambda: [client for client in served.local("GET", "/v0/admin/clients").body["clients"] if client["name"] == "deck"]
    [never] = listed()
    assert never["last_used"] is None
    [connected] = new(served, lambda: served.http("GET", "/v0/instructions", token=token))
    assert pick(connected, "type", "action", "client_name", "status") == ("admin", "connect", "deck", 200)
    [refused] = new(served, lambda: served.http("POST", "/v0/s/me/tell", {"source": "x"}, token=token))
    assert pick(refused, "action", "space", "client_id", "status", "reason") == ("tell", "me", never["id"], 403, "forbidden")
    [stranger] = new(served, lambda: served.http("GET", "/v0/instructions"))
    assert pick(stranger, "action", "mode", "client_id", "outcome", "reason") == ("sign-in", "token", None, "refused", "unauthorized")
    assert listed()[0]["last_used"]
    assert token not in json.dumps([connected, refused, stranger])


def test_each_decision_is_recorded_as_what_it_was(served):
    [told] = new(served, lambda: served.cli("tell", "-", input="The mast is in the rafters.\n"))
    [change] = told["changes"]
    decide = lambda action, **body: served.local("POST", f"/v0/admin/s/me/changes/{change}/{action}", body)
    assert [pick(found, "type", "action", "user", "changes", "outcome") for found in new(served, lambda: decide("reject", reason="not needed"))] == [("review", "reject", "owner", [change], "ok")]
    assert [pick(found, "action", "outcome") for found in new(served, lambda: decide("undo", reason="again"))] == [("undo", "refused")]
    for back, action in ((False, "archive"), (True, "unarchive")):
        assert [found["action"] for found in new(served, lambda: served.local("POST", "/v0/admin/s/me/archive", {"target": "pages/none.md", "back": back}))] == [action]
    for action in ("pause", "resume", "restart"):
        [none] = new(served, lambda: served.local("POST", f"/v0/admin/health/{action}", {"part": "distill"}))
        assert pick(none, "type", "action", "targets", "outcome") == ("admin", action, [], "refused")
    [unknown] = new(served, lambda: served.local("POST", "/v0/admin/health/explode", {"part": "distill"}))
    assert pick(unknown, "outcome", "status") == ("refused", 400) and served.local("GET", "/v0/admin/health").body["problems"] == []
    report = {"id": "00000000000000ef", "part": "distill", "every": 5, "state": {"name": "qwen"}, "usage": None}
    [began] = new(served, lambda: served.local("POST", "/v0/reports", report, headers={"User-Agent": "knowr-distill/1.0"}))
    assert pick(began, "action", "client", "interface", "trigger", "targets") == ("start", "knowr-distill", "internal", "auto", ["distill"])
    for action in ("pause", "resume"):
        [done] = new(served, lambda: served.local("POST", f"/v0/admin/health/{action}", {"part": "distill"}))
        assert pick(done, "action", "targets", "outcome") == (action, ["distill"], "ok")
    [ended] = new(served, lambda: served.local("POST", "/v0/reports", report | {"ending": True}))
    assert pick(ended, "action", "client", "outcome") == ("stop", "knowr-distill", "ok")
    for path in ("defrag", "lint/worksheets"):
        [looked] = new(served, lambda: served.local("POST", f"/v0/admin/s/me/{path}", {}))
        assert pick(looked, "type", "action", "mode", "changes") == ("upkeep", path.partition("/")[0], None, [])


def test_what_changes_nothing_and_shows_nothing_isnt_recorded(served):
    before = len(logged(served))
    for path in ("/v0/health", "/v0/admin/health", "/v0/admin/clients", "/v0/admin/me", "/v0/admin/s/me/changes", "/v0/admin/s/me/browse", "/v0/schema/receipt", "/v0/nothing"):
        served.local("GET", path)
    assert [item["action"] for item in new(served, lambda: served.cli("ask"))] == ["ask"] and len(logged(served)) == before + 1


def test_an_agents_connection_is_recorded_as_it_opens_and_ends(served):
    report = {"id": "00000000000000cd", "part": "mcp", "every": 5, "state": {"calls": 0}, "usage": None}
    headers = {"User-Agent": "codex-mcp-client/0.5 knowr-mcp/1.0", "Knowr-Session": report["id"]}
    send = lambda **extra: served.local("POST", "/v0/reports", report | extra, headers=headers)
    [opened] = new(served, send)
    assert pick(opened, "action", "client", "client_version", "interface", "trigger", "session") == ("connect", "codex-mcp-client", "0.5", "mcp", "session", report["id"])
    send()
    [part] = [part for part in served.local("GET", "/v0/admin/health").body["parts"] if part["id"] == report["id"]]
    assert (part["client"], part["version"]) == (None, "0.5")
    [ended] = new(served, lambda: send(ending=True))
    assert pick(ended, "action", "session", "outcome", "client_id") == ("disconnect", report["id"], "ok", None)


def test_an_agents_connection_is_recorded_under_its_client_and_user(served):
    headers = {"User-Agent": "codex-mcp-client/0.5 knowr-mcp/1.0", "Authorization": f"Bearer {served.client('codex-shed', 'read')}"}
    [client] = [client for client in served.local("GET", "/v0/admin/clients").body["clients"] if client["name"] == "codex-shed"]
    [user] = served.local("GET", "/v0/admin/users").body["users"]
    report = {"id": "00000000000000ce", "part": "mcp", "every": 5, "state": {"calls": 0}, "usage": None}
    for extra, action in (({}, "connect"), ({"ending": True}, "disconnect")):
        [found] = new(served, lambda: served.local("POST", "/v0/reports", report | extra, headers=headers))
        assert pick(found, "action", "client_id", "client_name", "user", "user_id") == (action, client["id"], "codex-shed", user["name"], user["id"])


def test_the_debug_log_is_turned_on_by_a_confirmed_setting(served, fake):
    path = "/v0/admin/s/me/settings"
    shown = served.local("GET", path).body
    change = {"settings": {"instance.logs.debug": True}, "versions": {name: file["version"] for name, file in shown["files"].items()}}
    asked = served.local("POST", path, change)
    assert asked.status == 409 and "text of every question" in asked.body["confirm"][0]
    assert served.local("GET", "/v0/admin/health").body["debugging"] is None
    [changed] = new(served, lambda: served.local("POST", path, change | {"confirm": True}))
    assert pick(changed, "type", "action", "targets") == ("admin", "settings", ["instance.logs.debug"])
    assert served.local("GET", "/v0/admin/health").body["debugging"]
    [plain] = new(served, lambda: served.local("POST", "/v0/s/me/ask", {"query": "dinghy", "folder": "/work"}))
    [secret] = new(served, lambda: served.local("POST", "/v0/s/me/ask", {"query": f"what is {fake('knowr.token')} for"}))
    first, second = logged(served, name="debug", count=2)
    assert pick(first, "id", "query", "folder", "redacted") == (plain["id"], "dinghy", "/work", False) and "dinghy" in first["answer"]
    assert pick(second, "id", "query", "answer", "redacted") == (secret["id"], None, None, True)
    source = served.local("POST", "/v0/s/me/tell", {"source": "The oars are in the loft.\n"}).body["source"]
    shown = served.local("GET", f"/v0/admin/s/me/erase?source={source}")
    [day] = Log(served.root / "data" / "logs", lambda: {"keep_debug": "7d"}).files("debug")
    assert (shown.status, shown.body["debug_until"]) == (200, (day + timedelta(days=8)).isoformat())
