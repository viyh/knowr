"""The service end to end: a real `knowr serve`, called over its socket, its port, and the CLI."""

import functools
import itertools
import json
import os
import re
import socket
import stat
import subprocess
import time

import jsonschema
import pytest

from knowr import __version__, files
from knowr import service as service_module
from knowr import serving
from knowr.api import MAX_BODY
from knowr.clients import digest, generate
from knowr.instance import create_space
from knowr.service import INSTRUCTIONS, MORE


NAMES = itertools.count(1)


def make_token(served, name: str | None, scope: str, *spaces: str) -> str:
    return served.client(name or f"client-{next(NAMES)}", scope, *spaces)


def tell(served, text: str, **fields) -> dict:
    answer = served.local("POST", "/v0/s/me/tell", {"source": text, **fields})
    assert answer.status == 200, answer.body
    return answer.body


def test_health_needs_no_token_and_says_little(served):
    answer = served.http("GET", "/v0/health")
    assert answer.status == 200
    assert answer.body == {"status": "ok"}
    assert "server" not in answer.headers


@pytest.mark.parametrize(
    "authorization",
    [None, "Bearer", "Bearer ", "Basic dXNlcjpwYXNz", "Bearer knowr_notatoken", "bearer " + "knowr_" + "a" * 52],
)
def test_the_port_needs_a_valid_token(served, authorization):
    headers = {} if authorization is None else {"Authorization": authorization}
    answer = served.http("POST", "/v0/s/me/ask", {"query": "anything"}, headers=headers)
    assert answer.status == 401
    assert answer.body == {"error": "a valid token is required"}


@pytest.mark.parametrize(
    ("agent", "local", "error"),
    [
        ("claude-code/2.1.0 (cli)", False, "this agent has no valid token; knowr connect claude-code --apply gives it one"),
        ("codex-mcp-client/1.0 knowr-mcp/0.1.0", True, "this agent has no valid token; knowr connect codex --apply gives it one"),
        ("knowr-mcp/0.1.0", True, "this agent has no valid token; knowr connect AGENT --apply gives it one"),
        ("claude-code knowr-cli/0.1.0", True, "sign in with knowr login, or send a valid token"),
        ("curl/8.7.1", True, "sign in with knowr login, or send a valid token"),
        ("knowr-vacuum/0.1.0", False, "a valid token is required"),
    ],
)
def test_the_error_without_a_token_says_what_fixes_it(served, agent, local, error):
    send = served.local if local else served.http
    answer = send("POST", "/v0/s/me/ask", {"query": "anything"}, headers={"User-Agent": agent, "Authorization": "Bearer knowr_wrong"})
    assert (answer.status, answer.body) == (401, {"error": error})
    assert answer.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST:8765", "127.0.0.1:1", "[::1]:8765", "[::1]"])
def test_local_host_names_pass_the_host_check(served, host):
    assert served.http("POST", "/v0/s/me/ask", {}, host=host).status == 401


@pytest.mark.parametrize(
    "host",
    ["", "eve.example", "eve.example:8765", "localhost.eve.example", "localhost:", "localhost:x", "127.0.0.2", "[::1", "[::1]:", "[::1]x", "::1"],
)
def test_other_hosts_are_refused_before_the_token_check(served, host):
    token = make_token(served, None, "read")
    for presented in (None, token):
        answer = served.http("POST", "/v0/s/me/ask", {}, token=presented, host=host)
        assert (answer.status, answer.body) == (403, {"error": "this Host isn't allowed"})
    assert served.http("GET", "/v0/health", host=host).status == 403


@pytest.mark.parametrize("host", [None, ["localhost", "localhost"], ["localhost", "eve.example"]])
def test_a_missing_or_repeated_host_is_refused_by_the_http_layer(served, host):
    assert served.http("POST", "/v0/s/me/ask", {}, host=host).status == 400


@pytest.mark.parametrize("origin", ["http://localhost:8765", "https://eve.example", "null"])
def test_browser_requests_are_refused(served, origin):
    token = make_token(served, None, "read")
    answer = served.http("POST", "/v0/s/me/ask", {"query": "x"}, token=token, headers={"Origin": origin})
    assert answer.status == 403
    assert answer.body == {"error": "requests from browsers aren't allowed"}


def test_a_client_that_can_ask_asks_and_can_be_removed(served):
    token = make_token(served, "laptop", "read")
    text = (served.root / "data" / "clients.yaml").read_text()
    assert token not in text and digest(token) in text
    assert stat.S_IMODE((served.root / "data" / "clients.yaml").stat().st_mode) == 0o600

    answer = served.http("POST", "/v0/s/me/ask", {"query": "anything"}, token=token)
    assert answer.status == 200
    assert answer.body["text"].startswith('ask "anything" (budget 2000, used ')
    refused = served.http("POST", "/v0/s/me/tell", {"source": "a fact"}, token=token)
    assert refused.status == 403
    assert refused.body == {"error": "this client can't do this in space me: it needs tell"}

    listed = served.cli("client", "list")
    row = next(re.split(r"\s{2,}", line) for line in listed.stdout.splitlines() if " laptop " in line)
    assert row[0].startswith("c_") and row[1:6] == ["laptop", "agent", "owner", "knowr's own device", "ask in every space"] and row[6] != "never"

    assert served.cli("client", "remove", "laptop").stdout == "Removed laptop. Its token doesn't work any more.\n"
    assert served.http("POST", "/v0/s/me/ask", {"query": "anything"}, token=token).status == 401
    assert token not in served.logged()


def test_client_commands_refuse_mistakes(served):
    make_token(served, "twice", "read")
    again = served.cli("client", "add", "twice")
    assert (again.returncode, again.stderr) == (1, "knowr: there's already a client named 'twice'\n")
    missing = served.cli("client", "add", "elsewhere", "--space", "nowhere")
    assert (missing.returncode, missing.stderr) == (1, "knowr: owner has no space named 'nowhere'\n")
    unknown = served.cli("client", "remove", "ghost")
    assert (unknown.returncode, unknown.stderr) == (1, "knowr: there's no client 'ghost'\n")


def test_a_client_that_can_tell_tells_over_http(served):
    token = make_token(served, "ci", "write")
    answer = served.http("POST", "/v0/s/me/tell", {"source": "The CI runner moved to the closet box."}, token=token, headers={"User-Agent": "curl/8.17"})
    assert answer.status == 200
    envelope = json.loads(_envelope(served, answer.body["source"]))
    assert (envelope["channel"], envelope["client"], envelope["client_id"], envelope["user_id"], envelope["token"], envelope["trust"]) == ("api", "curl/8.17", *_ids(served, "ci"), None, "agent")
    refused = served.http("POST", "/v0/s/me/tell", {"source": "x", "channel": "cli"}, token=token)
    assert (refused.status, refused.body) == (400, {"error": "channel must be one of api, mcp, share"})
    assert "closet box" not in served.logged()


def test_tell_works_from_the_command_with_a_token_or_as_a_person(served, monkeypatch):
    def stored(text: str) -> tuple:
        told = served.cli("tell", "-", input=text)
        assert told.returncode == 0, told.stderr
        envelope = json.loads(_envelope(served, json.loads(told.stdout)["source"]))
        return envelope["channel"], envelope.get("client_id")

    assert stored("The barn has two doors.") == ("cli", None)
    monkeypatch.setitem(served.env, "KNOWR_TOKEN", make_token(served, "nightly", "write"))
    assert stored("The barn has three doors.") == ("api", _ids(served, "nightly")[0])


def _ids(served, name: str) -> tuple[str, str]:
    """The IDs of a client and of its user."""
    [client] = [client for client in served.local("GET", "/v0/admin/clients").body["clients"] if client["name"] == name]
    return client["id"], next(user["id"] for user in served.local("GET", "/v0/admin/users").body["users"] if user["name"] == client["user"])


def _envelope(served, raw_path: str, space: str = "me") -> str:
    repo = served.root / "data" / "spaces" / space
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list", "knowr/c/*", "--format=%(refname)"], capture_output=True, text=True, check=True)
    for ref in branches.stdout.split():
        shown = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:{raw_path.rsplit('.', 1)[0]}.json"], capture_output=True, text=True)
        if shown.returncode == 0:
            return shown.stdout
    raise AssertionError(f"no envelope for {raw_path}")


def test_clients_reach_only_their_spaces(served):
    assert served.cli("space", "create", "work").returncode == 0
    token = make_token(served, "home", "write", "me")
    for path, body in (("/v0/s/work/ask", {"query": "x"}), ("/v0/s/work/tell", {"source": "x"})):
        answer = served.http("POST", path, body, token=token)
        assert answer.status == 404
        assert answer.body == {"error": "there's no space named 'work'"}
    assert served.local("POST", "/v0/s/work/ask", {"query": "x"}).status == 200
    instructions = served.http("GET", "/v0/instructions", token=token).body["instructions"]
    assert "\nme: " in instructions and "\nwork: " not in instructions
    assert "\nwork: " in served.local("GET", "/v0/instructions").body["instructions"]


def test_the_cli_tells_and_asks(served):
    text = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n"
    told = served.cli("tell", "-", "--note", "from a terminal", input=text)
    assert told.returncode == 0, told.stderr
    receipt = json.loads(told.stdout)
    assert receipt["status"] == "queued"
    assert json.loads(served.cli("tell", input=text).stdout) == receipt

    answer = served.cli("ask", "build", "box", "kex").stdout
    assert answer.startswith('ask "build box kex" (budget 2000, used ')
    assert f"- {receipt['source']} (cli, queued, received " in answer
    page = served.cli("ask", "--page", receipt["source"]).stdout
    assert page.startswith(f"ask --page {receipt['source']} (budget 2000, used ")
    assert "KEX is now mlkem768x25519-sha256." in page
    assert "queued source" in served.cli("ask").stdout
    assert served.cli("ask", "--map", "kex").stdout.startswith('ask --map "kex"')
    assert served.cli("ask", "kex", "--budget", "1").returncode == 0

    note = served.root / "plain.txt"
    note.write_text("A plain text fact about the NAS.\n")
    plain = json.loads(served.cli("tell", str(note)).stdout)
    assert plain["source"].endswith(".txt")


def test_the_cli_reports_refusals(served, fake):
    secret = fake("knowr.token")
    result = served.cli("tell", "-", input=f"line one\ntoken {secret}\n")
    assert result.returncode == 1
    assert result.stderr.startswith("knowr: the source looks like it contains a secret (knowr.token on line 2), so nothing was stored.")
    assert secret not in result.stderr + result.stdout + served.logged()
    bad = served.cli("ask", "x", "--page", "pages/reference/x.md")
    assert (bad.returncode, bad.stderr) == (1, "knowr: ask takes a page or a query, not both\n")
    assert served.cli("ask", "--budget", "0").stderr == "knowr: budget must be a whole number from 1 to 100000\n"
    assert served.cli("ask", "--space", "nowhere").stderr == "knowr: there's no space named 'nowhere'\n"


def test_secrets_are_refused_with_their_rule_and_line(served, fake):
    secret = fake("knowr.token")
    answer = served.local("POST", "/v0/s/me/tell", {"source": f"first line\nthe token is {secret}\n"})
    assert answer.status == 422
    assert answer.body["reason"] == "secret"
    assert answer.body["problems"] == [{"rule": "knowr.token", "line": 2, "field": "source"}]
    assert secret not in json.dumps(answer.body) + served.logged()


@pytest.mark.parametrize(
    ("body", "headers", "status", "error"),
    [
        (b"{}", {"Content-Type": "text/plain"}, 415, "send the request body as application/json"),
        (b"{}", {}, 415, "send the request body as application/json"),
        (b"{not json", {"Content-Type": "application/json"}, 400, "the request body isn't valid JSON"),
        (b'{"budget": NaN}', {"Content-Type": "application/json"}, 400, "the request body isn't valid JSON"),
        ([1, 2], {}, 400, "the request body must be a JSON object"),
        ({"question": "x"}, {}, 400, "unknown field 'question'"),
        ({"since": "2026-12-01"}, {}, 400, "unknown field 'since'"),
        ({"as_of": "2026-12-01", "page": "pages/reference/a.md"}, {}, 400, "as_of works with a query, or alone for every claim then; not with page or map"),
        ({"budget": "100"}, {}, 400, "budget must be a whole number"),
        ({"budget": True}, {}, 400, "budget must be a whole number"),
        ({"budget": 0}, {}, 400, "budget must be a whole number from 1 to 100000"),
        ({"map": "yes"}, {}, 400, "map must be true or false"),
        ({"query": 5}, {}, 400, "query must be a string"),
        ({"query": "x", "page": "pages/reference/a.md"}, {}, 400, "ask takes a page or a query, not both"),
        ({"page": "pages/reference/none.md"}, {}, 400, "space me has no page or source pages/reference/none.md"),
    ],
)
def test_ask_requests_are_checked(served, body, headers, status, error):
    answer = served.local("POST", "/v0/s/me/ask", body, headers=headers)
    assert (answer.status, answer.body) == (status, {"error": error})


def test_tell_requests_are_checked(served):
    assert served.local("POST", "/v0/s/me/tell", {}).body == {"error": "source is required"}
    assert served.local("POST", "/v0/s/me/tell", {"source": "x", "channel": "api"}).body == {"error": "channel must be one of cli, share, mcp"}
    assert served.local("POST", "/v0/s/me/tell", {"source": "x", "origin": {}}).body == {"error": "unknown field 'origin'"}
    empty = served.local("POST", "/v0/s/me/tell", {"source": "  \n"})
    assert (empty.status, empty.body["reason"]) == (422, "empty")
    media = served.local("POST", "/v0/s/me/tell", {"source": "x", "media_type": "text/html"})
    assert (media.status, media.body["reason"]) == (422, "media-type")


def test_large_bodies_are_refused(served):
    declared = served.local("POST", "/v0/s/me/tell", b"{}", headers={"Content-Type": "application/json", "Content-Length": str(MAX_BODY + 1)})
    assert (declared.status, declared.body) == (413, {"error": f"the request body is larger than {MAX_BODY:,} bytes"})
    too_big = served.local("POST", "/v0/s/me/tell", {"source": "x" * (1_000_001)})
    assert (too_big.status, too_big.body["reason"]) == (422, "too-large")


def test_unknown_routes_and_methods(served):
    assert served.local("GET", "/v0/nothing").body == {"error": "there's nothing here"}
    assert served.local("GET", "/v0/s/me/ask").status == 405
    assert served.local("GET", "/v0/s/me/ask").body == {"error": "this method isn't allowed here"}


def test_instructions_end_with_a_line_per_space(served):
    instructions = served.local("GET", "/v0/instructions").body["instructions"]
    assert instructions.startswith(" ".join([INSTRUCTIONS, *MORE.values()]) + "\n\n")
    assert "\nme: Personal knowledge: facts, decisions, preferences, procedures, and status." in instructions
    assert served.local("GET", "/v0/instructions?spaces=none").body["instructions"] == " ".join([INSTRUCTIONS, *MORE.values()])
    assert served.local("GET", "/v0/instructions?spaces=some").status == 400


@pytest.mark.parametrize(("allow", "tools"), [("ask", ["ask"]), ("tell", ["tell"]), ("distill", ["distill"]), ("write", ["ask", "tell", "distill"])])
def test_instructions_name_only_the_tools_a_client_may_use(served, allow, tools):
    found = served.http("GET", "/v0/instructions?spaces=none", token=served.client(f"told-{allow}", allow)).body
    assert found == {"instructions": " ".join([INSTRUCTIONS, *(text for name, text in MORE.items() if name in tools)]), "tools": tools}


@pytest.mark.parametrize(("agent", "program", "has"), [("claude-code", "curl/8", True), (None, "claude-code/2.1 knowr-mcp/1", True), ("codex", "curl/8", False), (None, "curl/8", False)])
def test_ask_puts_the_rules_an_agent_loads_itself_last(told, agent, program, has):
    found = told.http("POST", "/v0/s/me/ask", {}, token=told.client(f"desk-{agent}-{has}".lower(), "ask", agent=agent), headers={"User-Agent": program})
    assert "Indent with tabs." in found.body["text"]
    assert ("the person's instructions that you already have" in found.body["text"]) == has


@pytest.fixture(scope="module")
def told(served):
    """A service with a rule from the instructions a person wrote for Claude Code."""
    origin = {"preset": "claude-code", "label": "user-instructions", "path": "~/.claude/CLAUDE.md"}
    [change] = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "Indent with tabs.\n", "origin": origin}]}).body["changes"]
    sheet = served.local("POST", "/v0/s/me/distill", {"change": change}).body
    assert sheet["sources"][0]["text"] == "1: Indent with tabs.\n"
    page, cited = "pages/policy/style.md", [{"source": "s1", "from": 1, "to": 1}]
    operations = [
        {"op": "create_page", "page": page, "kind": "policy", "title": "Style", "sections": ["Rules"], "keywords": None},
        {"op": "add_claim", "page": page, "section": "Rules", "text": "Indent with tabs.", "sources": cited, "valid_from": None, "valid_until": None},
    ]
    answer = served.local("POST", "/v0/s/me/distill", {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Style", "operations": operations, "skipped": []})
    assert answer.body["status"] == "applied", answer.body
    return served


def test_schemas_are_served(served):
    receipt_schema = served.local("GET", "/v0/schema/receipt").body
    assert receipt_schema == files.schema("receipt")
    receipt = tell(served, "A fact for the schema test.")
    jsonschema.validate(receipt, receipt_schema)
    assert served.local("GET", "/v0/schema/config").status == 404
    assert json.loads(served.cli("schema", "envelope").stdout) == files.schema("envelope")


def test_the_socket_is_private(served):
    assert stat.S_ISSOCK(served.socket.stat().st_mode)
    assert stat.S_IMODE(served.socket.stat().st_mode) == 0o600


def test_space_list_and_rebuild(served):
    assert re.search(r"^me +s_[a-z0-9]{12} +device +knowr's own device +yes +Personal knowledge", served.cli("space", "list").stdout, re.M)
    assert served.cli("index", "--rebuild", "--space", "me").stdout == "Rebuilt the index for space me.\n"
    before = served.cli("ask", "kex").stdout
    (served.root / "cache" / "index" / f"{served.space_id('me')}.duckdb").unlink()
    assert served.cli("index", "--rebuild").returncode == 0
    assert served.cli("ask", "kex").stdout == before


def test_requests_are_logged_without_secrets(served):
    token = make_token(served, "logged", "read")
    served.http("POST", "/v0/s/me/ask", {"query": "kex"}, token=token)
    wanted = [f"knowr.service: port POST /v0/s/me/ask 200 {_ids(served, 'logged')[0]}", "knowr.service: socket POST /v0/admin/clients 200 owner"]
    deadline = time.monotonic() + 10
    while (missing := [end for end in wanted if not any(line.endswith(end) for line in served.logged().splitlines())]) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert missing == []
    assert token not in served.logged()
    assert "Authorization" not in served.logged()


def test_health_shows_reports_and_requests_without_any_text(served):
    token = make_token(served, "health-try", "write")
    served.http("POST", "/v0/s/me/ask", {"query": "kex"}, token=token)
    tell(served, "The cellar door sticks when it rains.\n")
    state = {"name": "qwen", "model": "qwen4", "space": "me"}
    body = {"id": "0123456789abcdef", "part": "distill", "every": 5, "state": state, "usage": None, "busy": 1.5, "loaded": {"memory": 9, "gpu": 9, "disk": 8}}
    assert served.local("POST", "/v0/reports", body).status == 200
    assert served.local("POST", "/v0/reports", body | {"part": "other"}).status == 400
    assert served.local("POST", "/v0/reports", body | {"extra": 1}).status == 400
    found = served.local("GET", "/v0/admin/health").body
    open_changes = [item for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"] if item["status"] == "queued"]
    assert [part["state"] for part in found["parts"] if part["part"] == "distill"] == [state | {"queue": len(open_changes)}]
    assert [found["resources"]["model"][key] for key in ("name", "disk")] == ["qwen", 8]
    assert "health-try" in [item["name"] for item in found["clients"]]
    assert found["searches"]["hour"] >= 1 and found["storage"]["used"] > 0
    assert "cellar" not in json.dumps(found) and token not in json.dumps(found)
    assert "/v0/admin/health 200" not in served.logged()


def test_health_counts_the_queue_as_it_is_now(served):
    body = {"id": "00000000000000ab", "part": "distill", "every": 5, "usage": None}

    def queue(**state) -> int:
        served.local("POST", "/v0/reports", body | {"state": {"name": "counter", **state}})
        return next(part["state"]["queue"] for part in served.local("GET", "/v0/admin/health").body["parts"] if part["id"] == body["id"])

    before = queue(space="me")
    first, second = (tell(served, f"The {name} gate squeaks.\n")["change"] for name in ("north", "south"))
    assert queue(space="me") == queue(space=None) == queue() == before + 2
    assert queue(space="me", working={"space": "me", "change": first}) == before + 1
    assert queue(space="me", working={"space": "me", "change": first}, failures=[{"space": "me", "change": second}]) == before
    assert queue(space="other") == 0
    served.local("POST", f"/v0/admin/s/me/changes/{second}/reject", {"reason": "test cleanup"})
    assert queue(space="me") == before + 1
    served.local("POST", f"/v0/admin/s/me/changes/{first}/reject", {"reason": "test cleanup"})
    served.local("POST", "/v0/reports", body | {"state": {"name": "counter"}, "ending": True})


def test_a_change_a_model_gave_up_on_can_be_tried_again(served):
    state = {"name": "qwen", "failures": [{"space": "me", "change": "c0000000a"}]}
    body = {"id": "00000000000000aa", "part": "distill", "every": 5, "state": state, "usage": None}
    assert served.local("POST", "/v0/reports", body).status == 200
    asked = served.local("POST", "/v0/admin/health/retry", {"space": "me", "change": "c0000000a"})
    assert (asked.status, asked.body) == (200, {"names": ["qwen"]})
    assert served.local("POST", "/v0/reports", body).body["retry"] == [[served.space_id("me"), "c0000000a"]]
    assert served.local("POST", "/v0/admin/health/retry", {"space": "me", "change": "c0000000b"}).status == 400
    served.local("POST", "/v0/reports", body | {"ending": True})


def test_a_removed_client_leaves_the_health_page(served):
    token = make_token(served, "leaving-try", "read")
    served.http("POST", "/v0/s/me/ask", {"query": "kex"}, token=token)
    shown = lambda: [item["name"] for item in served.local("GET", "/v0/admin/health").body["clients"]]
    assert "leaving-try" in shown()
    assert served.local("DELETE", "/v0/admin/clients/leaving-try").status == 200
    assert "leaving-try" not in shown()
    assert served.http("POST", "/v0/s/me/ask", {"query": "kex"}, token=token).status == 401
    assert "leaving-try" not in shown()


def test_the_cli_pauses_one_folder_of_the_vacuum(served):
    body = {"id": "fedcba9876543211", "part": "vacuum", "every": 5, "state": {"folders": [{"name": "notes"}]}}
    served.local("POST", "/v0/reports", body)
    assert served.cli("pause", "vacuum", "--folder", "notes").stdout.startswith("Paused vacuuming notes.")
    assert served.local("POST", "/v0/reports", body).body == {"folders": ["notes"], "paused": False, "restart": False, "retry": []}
    assert served.cli("resume", "vacuum", "--folder", "notes").stdout == "Resumed vacuuming notes.\n"
    assert "unrecognized arguments: --folder" in served.cli("restart", "vacuum", "--folder", "notes").stderr
    served.local("POST", "/v0/reports", body | {"ending": True})


def test_the_cli_pauses_one_computers_vacuum(served):
    tokens = [served.cli("client", "add", name, "--type", "vacuum").stdout.strip() for name in ("vacuum-harbor", "vacuum-attic")]
    bodies = [{"id": f"fedcba987654322{n}", "part": "vacuum", "every": 5, "state": {"folders": [{"name": "notes"}]}} for n in (0, 1)]
    report = lambda: [served.http("POST", "/v0/reports", body, token=token).body["paused"] for body, token in zip(bodies, tokens, strict=True)]
    assert report() == [False, False]
    assert served.cli("pause", "vacuum", "--client", "vacuum-attic").stdout.startswith("Paused the vacuum vacuum-attic.")
    assert report() == [False, True]
    assert "there's no client 'vacuum-cellar'" in served.cli("pause", "vacuum", "--client", "vacuum-cellar").stderr
    for name in ("vacuum-harbor", "vacuum-attic"):
        assert "use knowr client regenerate" in served.cli("client", "remove", name).stdout
    assert not [part for part in served.local("GET", "/v0/admin/health").body["parts"] if part["part"] == "vacuum" and part["client_name"]]


def test_the_cli_pauses_resumes_and_restarts(served):
    body = {"id": "fedcba9876543210", "part": "distill", "every": 5, "state": {"name": "pausing"}}
    served.local("POST", "/v0/reports", body)
    paused = served.cli("pause", "distill")
    assert paused.returncode == 0 and paused.stdout.startswith("Paused distilling.")
    assert served.local("POST", "/v0/reports", body).body == {"paused": True, "restart": False, "retry": [], "interval": 60}
    assert served.cli("resume", "distill").stdout == "Resumed distilling.\n"
    assert served.cli("restart", "distill").returncode == 0
    assert served.local("POST", "/v0/reports", body).body == {"paused": False, "restart": True, "retry": [], "interval": 60}
    refused = served.cli("resume", "vacuum")
    assert refused.returncode != 0 and "the vacuum isn't paused" in refused.stderr
    served.local("POST", "/v0/reports", body | {"ending": True})


# Starting and stopping


def test_a_second_service_refuses_a_live_socket(served, serve):
    second = serve(KNOWR_SOCKET=str(served.socket))
    assert second.run() == 1
    assert f"another knowr is already serving on {served.socket}" in second.logged()
    assert served.local("GET", "/v0/health").status == 200


def test_a_stale_socket_is_replaced_and_removed_at_stop(serve):
    service = serve()
    service.socket.parent.mkdir(parents=True)
    stale = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    stale.bind(str(service.socket))
    stale.close()
    service.start()
    assert service.local("GET", "/v0/health").status == 200
    assert service.stop() == 0
    assert not service.socket.exists()
    assert "stopped" in service.logged()


def test_a_file_in_the_sockets_place_is_left_alone(serve):
    service = serve()
    service.socket.parent.mkdir(parents=True)
    service.socket.write_text("keep me")
    assert service.run() == 1
    assert service.socket.read_text() == "keep me"
    assert "exists and isn't a socket" in service.logged()


def test_a_busy_port_stops_the_start(serve):
    service = serve()
    with socket.create_server(("0.0.0.0", service.port)):
        assert service.run() == 1
    assert f"can't listen on port {service.port}" in service.logged()
    assert not service.socket.exists()


def test_the_bootstrap_token_is_registered_and_rotated(serve, tmp_path):
    secret_file = tmp_path / "token"
    first = generate()
    secret_file.write_text(first + "\n")
    service = serve(KNOWR_BOOTSTRAP_TOKEN_FILE=str(secret_file)).start()
    assert service.http("POST", "/v0/s/me/ask", {"query": "x"}, token=first).status == 200
    assert re.split(r"\s{2,}", service.cli("client", "list").stdout.splitlines()[1])[1:6] == ["bootstrap", "agent", "owner", "knowr's own device", "ask, tell in every space"]
    assert service.stop() == 0

    second = generate()
    secret_file.write_text(second)
    service.start()
    assert service.http("POST", "/v0/s/me/ask", {"query": "x"}, token=first).status == 401
    assert service.http("POST", "/v0/s/me/ask", {"query": "x"}, token=second).status == 200
    assert first not in service.logged() and second not in service.logged()


@pytest.mark.parametrize(("content", "message"), [("not a token", "doesn't hold a knowr token"), (None, "can't read KNOWR_BOOTSTRAP_TOKEN_FILE")])
def test_a_bad_bootstrap_file_stops_the_start(serve, tmp_path, content, message):
    secret_file = tmp_path / "token"
    if content is not None:
        secret_file.write_text(content)
    service = serve(KNOWR_BOOTSTRAP_TOKEN_FILE=str(secret_file))
    assert service.run() == 1
    assert message in service.logged()
    assert "not a token" not in service.logged()


def test_a_broken_clients_file_stops_the_start(serve):
    service = serve()
    (service.root / "data").mkdir()
    (service.root / "data" / "clients.yaml").write_text("version: 0\nclients: [{name: x}]\n")
    assert service.run() == 1
    assert "clients.yaml" in service.logged()


def test_a_broken_paused_file_stops_the_start(serve):
    service = serve()
    (service.root / "data").mkdir()
    (service.root / "data" / "paused.yaml").write_text("version: 0\nvacuum: maybe\n")
    assert service.run() == 1
    assert "paused.yaml" in service.logged()


def test_the_service_says_which_time_zone_it_uses(serve):
    service = serve(TZ="").start()
    assert "created config.yaml" in service.logged()
    assert "time zone UTC; set timezone in config.yaml in the data folder to use another" in service.logged()
    service.stop()
    (service.root / "data" / "config.yaml").write_text("version: 0\ntimezone: America/Los_Angeles\n")
    service.start()
    assert "time zone America/Los_Angeles\n" in service.logged()
    assert service.local("GET", "/v0/timezone").body == {"timezone": "America/Los_Angeles"}
    assert service.http("GET", "/v0/timezone").status == 401


def test_tz_comes_before_the_time_zone_in_config_yaml(serve):
    service = serve(TZ="Europe/Berlin")
    (service.root / "data").mkdir()
    (service.root / "data" / "config.yaml").write_text("version: 0\ntimezone: America/Los_Angeles\n")
    service.start()
    assert service.local("GET", "/v0/timezone").body == {"timezone": "Europe/Berlin"}
    assert service.cli("recent").returncode == 0


def test_a_time_zone_that_doesnt_exist_stops_the_start(serve):
    service = serve(TZ="")
    (service.root / "data").mkdir()
    (service.root / "data" / "config.yaml").write_text("version: 0\ntimezone: Mars/Olympus\n")
    assert service.run() == 1
    assert "config.yaml, timezone: 'Mars/Olympus' isn't a time zone such as America/Los_Angeles" in service.logged()
    assert "knowr: config.yaml" in service.cli("recent").stderr


def test_the_service_creates_a_private_socket_folder(serve):
    service = serve().start()
    assert stat.S_IMODE(os.stat(service.socket.parent).st_mode) == 0o700


# Batches and origins, for the vacuum


def memory_origin(path: str, **fields) -> dict:
    return {"preset": "claude-code", "label": "auto-memory", "path": path, **fields}


def test_a_batch_stores_sources_and_a_change_replaces_the_version_still_waiting(served):
    path = "~/.claude/projects/api/memory/hosts.md"
    first = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The API box runs Debian 13.\n", "origin": memory_origin(path, project="api")}], "client": "test"})
    assert first.status == 200, first.body
    assert first.body["schema"] == "knowr.batch/0"
    (result,) = first.body["results"]
    assert result["status"] == "stored" and result["receipt"]["change"] == first.body["changes"][0]
    envelope = json.loads(_envelope(served, result["receipt"]["source"]))
    assert envelope["origin"] == memory_origin(path, project="api", previous=None)
    assert (envelope["channel"], envelope["trust"], envelope["client"]) == ("vacuum", "imported", "test")
    origins = served.local("GET", "/v0/s/me/origins/claude-code").body["origins"]
    (listed,) = [row for row in origins if row["path"] == path]
    assert listed["source"] == result["receipt"]["source"] and listed["status"] == "queued"
    assert listed["sha256"] == envelope["sha256"]

    second = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The API box runs Debian 14.\n", "origin": memory_origin(path)}]})
    receipt = second.body["results"][0]["receipt"]
    changed = json.loads(_envelope(served, receipt["source"]))
    assert changed["origin"]["previous"] is None
    (latest,) = [row for row in served.local("GET", "/v0/s/me/origins/claude-code").body["origins"] if row["path"] == path]
    assert latest["source"] == receipt["source"]
    waiting = [item["change"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]]
    assert receipt["change"] in waiting and first.body["changes"][0] not in waiting
    assert "closed change " + first.body["changes"][0] in served.logged()

    approved = served.local("POST", f"/v0/admin/s/me/changes/{receipt['change']}/approve", {})
    assert approved.status == 200, approved.body
    third = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The API box runs Debian 15.\n", "origin": memory_origin(path)}]})
    newest = json.loads(_envelope(served, third.body["results"][0]["receipt"]["source"]))
    assert newest["origin"]["previous"] == receipt["source"]
    assert served.local("GET", "/v0/s/me/origins/nothing").body == {"preset": "nothing", "origins": []}


def latest_from(served, path: str) -> dict:
    (row,) = [row for row in served.local("GET", "/v0/s/me/origins/claude-code").body["origins"] if row["path"] == path]
    return row


def test_the_latest_source_follows_previous_and_a_deletion_record_is_marked(served):
    path = "~/.claude/projects/api/memory/zones.md"
    sources = []
    versions = [("The zone file lives in /etc/bind.\n", {}), ("A newer note: zones live in /srv/dns.\n", {}), ("A deleted file.\n", {"deleted": True})]
    for text, fields in versions:
        answer = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": text, "origin": memory_origin(path, project="api", **fields)}]})
        sources.append(answer.body["results"][0]["receipt"]["source"])
        assert latest_from(served, path)["source"] == sources[-1]
    expected = {"path": path, "source": sources[-1], "status": "applied", "label": "auto-memory", "project": "api", "deleted": True}
    assert latest_from(served, path) | {"received_at": None, "sha256": None} == expected | {"received_at": None, "sha256": None}
    refused = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "x\n", "origin": memory_origin(path, deleted="yes")}]})
    assert refused.status == 400


def test_a_deletion_record_applies_with_no_distill_and_a_file_that_comes_back_is_new(served):
    repo = served.root / "data" / "spaces" / "me"
    path = "~/.claude/projects/api/memory/dns.md"
    first = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "Zones live in /srv/dns.\n", "origin": memory_origin(path, project="api")}]})
    other = "~/.claude/projects/api/memory/ports.md"
    batch = [
        {"source": "No longer at its source.\n", "origin": memory_origin(path, project="api", deleted=True)},
        {"source": "The API listens on port 9443.\n", "origin": memory_origin(other, project="api")},
    ]
    answer = served.local("POST", "/v0/s/me/batch", {"sources": batch})
    record, kept = (entry["receipt"] for entry in answer.body["results"])
    assert record["change"] != kept["change"]
    message = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%B", "main"], capture_output=True, text=True, check=True).stdout
    assert f"Knowr-Change: {record['change']}\n" in message
    assert message.rstrip().endswith("Knowr-Approvals: applied (records deleted files only)\nKnowr-Decision: auto")
    assert latest_from(served, other)["status"] == "queued"
    assert first.body["results"][0]["receipt"]["source"] not in {row["source"] for row in served.local("GET", "/v0/s/me/origins/claude-code").body["origins"]}
    assert record["change"] in served.cli("recent").stdout
    back = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "Zones moved to /var/dns.\n", "origin": memory_origin(path, project="api")}]})
    assert json.loads(_envelope(served, back.body["results"][0]["receipt"]["source"]))["origin"]["previous"] is None


def test_the_same_path_on_two_devices_is_two_files(served):
    path = "~/.claude/projects/api/memory/ferns.md"
    assert served.cli("space", "create", "ferns").returncode == 0
    desk, laptop = (served.client(f"{name}-vacuum", "", type="vacuum", device=name) for name in ("desk", "laptop"))
    assert all(served.cli("device", "set", name, "--space", "ferns", "--allow", "ask", "--allow", "tell").returncode == 0 for name in ("desk", "laptop"))
    ways = {None: served.local, desk: functools.partial(served.http, token=desk), laptop: functools.partial(served.http, token=laptop)}
    devices = {device["name"]: device["id"] for device in served.local("GET", "/v0/admin/devices").body["devices"]}
    own = {None: ("me", None), desk: ("desk", devices["desk"]), laptop: ("laptop", devices["laptop"])}

    def push(who: str | None, text: str, space: str, **fields) -> dict:
        answer = ways[who]("POST", f"/v0/s/{space}/batch", {"sources": [{"source": text, "origin": memory_origin(path, **fields)}]})
        assert answer.status == 200, answer.body
        return answer.body["results"][0]

    def latest(who: str | None, space: str) -> dict:
        [row] = [row for row in ways[who]("GET", f"/v0/s/{space}/origins/claude-code").body["origins"] if row["path"] == path]
        return row

    for number, (who, (space, device)) in enumerate(own.items(), start=1):
        source = push(who, f"The ferns are watered on day {number}.\n", space)["receipt"]["source"]
        assert latest(who, space)["source"] == source and json.loads(_envelope(served, source, space))["origin"].get("device") == device
    push(laptop, "No longer in its folder.\n", "laptop", deleted=True)
    assert latest(laptop, "laptop")["deleted"] and not latest(desk, "desk")["deleted"] and not latest(None, "me")["deleted"]

    assert push(desk, "The ferns are watered on day 4.\n", "ferns")["status"] == "stored"
    for who in (laptop, None):
        refused = push(who, "The ferns are watered on day 5.\n", "ferns")
        assert (refused["status"], refused["reason"]) == ("rejected", "other-device") and refused["error"] == f"desk already sends {path} to ferns, where a file comes from one device"
    assert push(desk, "The ferns are watered on day 6.\n", "ferns")["status"] == "stored", "its own newer version is taken"
    assert push(laptop, "No longer in its folder.\n", "ferns", deleted=True)["status"] == "stored" and not latest(desk, "ferns")["deleted"], "one device's file being gone says nothing of another's"
    push(desk, "No longer in its folder.\n", "ferns", deleted=True)
    assert push(laptop, "The ferns are watered on day 7.\n", "ferns")["status"] == "stored" and latest(desk, "ferns")["deleted"]


def test_the_vacuums_list_says_how_many_claims_go_before_it_changes(served):
    folders = [{"name": "sheds", "preset": "projects", "projects": ["~/Code/shed"]}]
    save = lambda folders, **more: served.local("POST", "/v0/admin/vacuum", {"folders": folders, "version": served.local("GET", "/v0/admin/vacuum").body["version"], **more})
    assert save(folders).status == 200
    origin = {"preset": "projects", "label": "project-instructions", "path": "~/Code/shed/AGENTS.md", "project": "~/Code/shed"}
    sent = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The shed key hangs by the door.\n", "origin": origin}]}).body["results"][0]
    sheet = served.local("POST", "/v0/s/me/distill", {"change": sent["receipt"]["change"]}).body
    page = "pages/reference/shed.md"
    operations = [
        {"op": "create_page", "page": page, "kind": "reference", "title": "Shed", "sections": ["Notes"], "keywords": None},
        {"op": "add_claim", "page": page, "section": "Notes", "text": "The shed key hangs by the door.", "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None},
    ]
    done = served.local("POST", "/v0/s/me/distill", {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Shed", "operations": operations, "skipped": []})
    assert done.body["status"] == "applied", done.body
    refused = save([])
    assert (refused.status, refused.body["confirm"]) == (409, ["1 claim in me will be removed, since the files it came from won't go there anymore. You can undo that in Recent."])
    assert served.local("GET", "/v0/admin/vacuum").body["folders"] == folders, "nothing changed"
    assert save([], confirm=True).body["removed"] == 1


def test_a_vacuum_cant_say_which_device_it_is_on(served):
    origin = memory_origin("~/.claude/CLAUDE.md", device="d_aaaaaaaaaaaa")
    answer = served.http("POST", "/v0/s/_/batch", {"sources": [{"source": "x\n", "origin": origin}]}, token=served.client("vacuum-shed", type="vacuum", device="shed"))
    assert answer.status == 400 and "device" in answer.body["error"]


def queued(served) -> int:
    found = re.search(r"(\d+) queued sources?\b", served.cli("ask").stdout)
    return int(found.group(1)) if found else 0


def test_ask_shows_only_the_newest_version_of_a_file(served):
    path = "~/.claude/projects/gateway/memory/ports.md"
    before = queued(served)
    first = served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The gateway listens on port 8443.\n", "origin": memory_origin(path)}]})
    old = first.body["results"][0]["receipt"]["source"]
    served.local("POST", "/v0/s/me/batch", {"sources": [{"source": "The gateway moved to port 9443.\n", "origin": memory_origin(path)}]})
    answer = served.cli("ask", "gateway", "port").stdout
    assert "port 9443" in answer and "port 8443" not in answer
    assert queued(served) == before + 1
    assert "no page or source" in served.cli("ask", "--page", old).stderr
    told = served.cli("tell", "-", input="The gateway's port 8443 is closed now.\n")
    assert told.returncode == 0, told.stderr
    assert "port 8443 is closed" in served.cli("ask", "gateway", "port").stdout


def test_a_batch_reports_each_rejection_and_stores_the_rest(served, fake):
    token = fake("knowr.token")
    sources = [{"source": f"key: {token}\n"}, {"source": "A harmless batch memory.\n"}]
    answer = served.local("POST", "/v0/s/me/batch", {"sources": sources})
    assert answer.status == 200
    rejected, stored = answer.body["results"]
    assert (rejected["status"], rejected["reason"], rejected["problems"]) == ("rejected", "secret", [{"rule": "knowr.token", "line": 1, "field": "source"}])
    assert stored["status"] == "stored"
    assert token not in json.dumps(answer.body) and token not in served.logged()


@pytest.mark.parametrize(
    "body, error",
    [
        ({}, "sources must be a list of at least one source"),
        ({"sources": []}, "sources must be a list of at least one source"),
        ({"sources": "x"}, "sources must be a list"),
        ({"sources": ["x"]}, "source 1: must be a JSON object"),
        ({"sources": [{"text": "x"}]}, "source 1: unknown field 'text'"),
        ({"sources": [{"source": "x"}, {"note": "y"}]}, "source 2: source is required"),
        ({"sources": [{"source": "x", "origin": "~/.claude"}]}, "source 1: origin must be a JSON object"),
        ({"sources": [{"source": "x", "origin": {"preset": "t", "label": "s"}}]}, "source 1: origin: path is required"),
        ({"sources": [{"source": "x", "origin": {"preset": "t", "label": "s", "path": "p", "previous": "raw/x"}}]}, "source 1: origin: unknown field 'previous'"),
        ({"sources": [{"source": "x", "origin": {"preset": "t", "label": "s", "path": "p", "project": 3}}]}, "source 1: origin: project must be a string"),
        ({"sources": [{"source": "x"}], "channel": "cli"}, "unknown field 'channel'"),
        ({"sources": [{"source": "x"}] * 501}, "a batch holds at most 500 sources"),
    ],
)
def test_batch_requests_are_checked(served, body, error):
    answer = served.local("POST", "/v0/s/me/batch", body)
    assert (answer.status, answer.body) == (400, {"error": error})


def test_batches_over_the_port_need_a_vacuum(served):
    reader, writer = make_token(served, None, "write"), served.client("vacuum-box", type="vacuum", device="box")
    body = {"sources": [{"source": "Sent from another device's vacuum.\n", "origin": memory_origin("~/.claude/CLAUDE.md", kind=None)}]}
    assert served.http("POST", "/v0/s/me/batch", body).status == 401
    assert served.http("POST", "/v0/s/me/batch", body, token=reader).status == 403
    assert served.http("GET", "/v0/s/me/origins/claude-code", token=reader).status == 403
    assert served.http("GET", "/v0/s/_/origins/claude-code", token=writer).status == 200
    answer = served.http("POST", "/v0/s/_/batch", body, token=writer, headers={"User-Agent": "knowr vacuum 0"})
    assert answer.status == 200, answer.body
    envelope = json.loads(_envelope(served, answer.body["results"][0]["receipt"]["source"], "box"))
    assert (envelope["client_id"], envelope["client"], envelope["channel"]) == (_ids(served, "vacuum-box")[0], "knowr vacuum 0", "vacuum")


def test_the_web_ui_is_off_unless_its_port_is_set(served):
    result = served.cli("ui")
    assert result.returncode != 0 and result.stdout == ""
    assert "KNOWR_UI_PORT" in result.stderr


@pytest.mark.parametrize("port", ["web", "0", "70000", "same"])
def test_a_bad_web_ui_port_stops_the_start(serve, port):
    service = serve()
    service.env["KNOWR_UI_PORT"] = str(service.port) if port == "same" else port
    assert service.run() == 1
    assert "KNOWR_UI_PORT must be a port number other than KNOWR_PORT" in service.logged()


def test_only_the_web_ui_can_add_as_the_owner(served):
    token = make_token(served, None, "write")
    assert served.local("POST", "/v0/s/me/tell", {"source": "x", "channel": "ui"}).status == 400
    assert served.http("POST", "/v0/s/me/tell", {"source": "x", "channel": "ui"}, token=token).status == 400
    assert served.http("POST", "/v0/admin/s/me/tell", {"source": "x"}, token=token).status == 404


def test_browsing_is_only_on_the_socket(served):
    token = make_token(served, None, "write")
    for method, path in (("GET", "/v0/admin/s/me/browse"), ("GET", "/v0/admin/s/me/browse/search?q=x"), ("GET", "/v0/admin/me"), ("POST", "/v0/admin/sign-out")):
        assert served.http(method, path, {} if method == "POST" else None, token=token).status == 404
    assert served.local("GET", "/v0/admin/s/me/browse").body["space"] == "me"
    assert served.local("GET", "/v0/admin/s/me/browse/page?path=pages/reference/none.md").status == 404
    assert served.local("GET", "/v0/admin/s/none/browse").status == 404


@pytest.mark.parametrize(("container", "own"), [("", ("knowr",)), ("KB", ("kb",)), ("knowr.example.com", ())])
def test_knowr_answers_to_its_containers_name(monkeypatch, container, own):
    monkeypatch.setenv("KNOWR_CONTAINER", container)
    monkeypatch.setenv("KNOWR_ALLOWED_HOSTS", " Notes.example.com ,")
    assert serving.allowed_hosts() == ("localhost", "127.0.0.1", "::1", "notes.example.com", *own)


def test_knowr_does_not_start_as_root(monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    with pytest.raises(serving.StartError, match="doesn't run as root"):
        serving._start()


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_data_folder_knowr_cannot_write_to_stops_the_start(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir(mode=0o500)
    monkeypatch.setenv("KNOWR_DATA", str(data))
    monkeypatch.setenv("KNOWR_CACHE", str(tmp_path / "cache"))
    with pytest.raises(serving.StartError, match=f"user {os.geteuid()} can't write to {data}"):
        serving._start()


def test_a_space_someone_else_owns_stops_the_start(tmp_path, monkeypatch):
    create_space(tmp_path / "data" / "spaces" / "me")
    monkeypatch.setenv("KNOWR_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("KNOWR_CACHE", str(tmp_path / "cache"))
    monkeypatch.setattr(os, "geteuid", lambda: 12345)
    with pytest.raises(serving.StartError, match="spaces/me belongs to user .*, not 12345"):
        serving._start()
