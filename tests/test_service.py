"""The service end to end: a real `knowr serve`, called over its socket, its port, and the CLI."""

import itertools
import json
import os
import socket
import stat
import subprocess

import jsonschema
import pytest

from knowr import __version__, files
from knowr.instance import create_space
from knowr.service import INSTRUCTIONS, MAX_BODY, host_name
from knowr.tokens import TOKEN, digest, generate


NAMES = itertools.count(1)


def make_token(served, name: str | None, scope: str, *spaces: str) -> str:
    name = name or f"token-{next(NAMES)}"
    result = served.cli("token", "create", name, "--scope", scope, *[arg for space in spaces for arg in ("--space", space)])
    assert result.returncode == 0, result.stderr
    token = result.stdout.strip()
    assert TOKEN.fullmatch(token)
    return token


def tell(served, text: str, **fields) -> dict:
    answer = served.local("POST", "/v0/s/me/tell", {"input": text, **fields})
    assert answer.status == 200, answer.body
    return answer.body


def test_health_needs_no_token_and_says_little(served):
    answer = served.http("GET", "/v0/health")
    assert answer.status == 200
    assert answer.body == {"status": "ok", "version": __version__}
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
    assert answer.headers["www-authenticate"] == "Bearer"


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST:8765", "127.0.0.1:1", "[::1]:8765", "[::1]"])
def test_local_host_names_pass_the_host_check(served, host):
    assert served.http("POST", "/v0/s/me/ask", {}, host=host).status == 401


@pytest.mark.parametrize(
    "host",
    ["", "evil.example", "evil.example:8765", "localhost.evil.example", "localhost:", "localhost:x", "127.0.0.2", "[::1", "[::1]x", "::1"],
)
def test_other_hosts_are_refused_before_the_token_check(served, host):
    token = make_token(served, None, "read")
    for presented in (None, token):
        answer = served.http("POST", "/v0/s/me/ask", {}, token=presented, host=host)
        assert (answer.status, answer.body) == (403, {"error": "this Host isn't allowed"})
    assert served.http("GET", "/v0/health", host=host).status == 403


@pytest.mark.parametrize("host", [None, ["localhost", "localhost"], ["localhost", "evil.example"]])
def test_a_missing_or_repeated_host_is_refused_by_the_http_layer(served, host):
    assert served.http("POST", "/v0/s/me/ask", {}, host=host).status == 400


@pytest.mark.parametrize("origin", ["http://localhost:8765", "https://evil.example", "null"])
def test_browser_requests_are_refused(served, origin):
    token = make_token(served, None, "read")
    answer = served.http("POST", "/v0/s/me/ask", {"query": "x"}, token=token, headers={"Origin": origin})
    assert answer.status == 403
    assert answer.body == {"error": "requests from browsers aren't allowed"}


def test_host_name():
    assert host_name("LocalHost:8765") == "localhost"
    assert host_name("[::1]:80") == "::1"
    assert host_name("example.com") == "example.com"
    for bad in ("localhost:", "localhost:80x", "[::1", "[::1]:", "[::1]80"):
        assert host_name(bad) == ""


def test_a_read_token_asks_and_can_be_revoked(served):
    token = make_token(served, "laptop", "read")
    text = (served.root / "data" / "tokens.yaml").read_text()
    assert token not in text and digest(token) in text
    assert stat.S_IMODE((served.root / "data" / "tokens.yaml").stat().st_mode) == 0o600

    answer = served.http("POST", "/v0/s/me/ask", {"query": "anything"}, token=token)
    assert answer.status == 200
    assert answer.body["text"].startswith('ask "anything" (budget 2000, used ')
    refused = served.http("POST", "/v0/s/me/tell", {"input": "a fact"}, token=token)
    assert refused.status == 403
    assert refused.body == {"error": "this token can only read space me"}

    listed = served.cli("token", "list")
    row = next(line for line in listed.stdout.splitlines() if line.startswith("laptop "))
    assert row.split()[:3] == ["laptop", "read", "me"]
    assert "never" not in row

    assert served.cli("token", "revoke", "laptop").stdout == "Revoked token laptop.\n"
    assert served.http("POST", "/v0/s/me/ask", {"query": "anything"}, token=token).status == 401
    assert token not in served.logged()


def test_token_commands_refuse_mistakes(served):
    make_token(served, "twice", "read")
    again = served.cli("token", "create", "twice", "--scope", "read")
    assert (again.returncode, again.stderr) == (1, "knowr: there's already a token named 'twice'\n")
    missing = served.cli("token", "create", "elsewhere", "--scope", "read", "--space", "nowhere")
    assert (missing.returncode, missing.stderr) == (1, "knowr: there's no space named 'nowhere'\n")
    unknown = served.cli("token", "revoke", "ghost")
    assert (unknown.returncode, unknown.stderr) == (1, "knowr: there's no token named 'ghost'\n")


def test_a_write_token_tells_over_http(served):
    token = make_token(served, "ci", "write")
    answer = served.http("POST", "/v0/s/me/tell", {"input": "The CI runner moved to the closet box."}, token=token, headers={"User-Agent": "curl/8.17"})
    assert answer.status == 200
    envelope = json.loads(_envelope(served, answer.body["input"]))
    assert (envelope["channel"], envelope["client"], envelope["token"], envelope["trust"]) == ("http", "curl/8.17", "ci", "agent")
    for channel in ("cli", "mcp"):
        refused = served.http("POST", "/v0/s/me/tell", {"input": "x", "channel": channel}, token=token)
        assert refused.status == 400
        assert refused.body == {"error": "channel must be one of http, vacuum"}
    assert "closet box" not in served.logged()


def _envelope(served, raw_path: str) -> str:
    repo = served.root / "data" / "spaces" / "me"
    branches = subprocess.run(["git", "-C", str(repo), "branch", "--list", "knowr/p/*", "--format=%(refname)"], capture_output=True, text=True, check=True)
    for ref in branches.stdout.split():
        shown = subprocess.run(["git", "-C", str(repo), "show", f"{ref}:{raw_path.rsplit('.', 1)[0]}.json"], capture_output=True, text=True)
        if shown.returncode == 0:
            return shown.stdout
    raise AssertionError(f"no envelope for {raw_path}")


def test_tokens_reach_only_their_spaces(served):
    create_space(served.root / "data" / "spaces" / "work")
    token = make_token(served, "home", "write", "me")
    for path, body in (("/v0/s/work/ask", {"query": "x"}), ("/v0/s/work/tell", {"input": "x"})):
        answer = served.http("POST", path, body, token=token)
        assert answer.status == 404
        assert answer.body == {"error": "there's no space named 'work'"}
    assert served.local("POST", "/v0/s/work/ask", {"query": "x"}).status == 200
    instructions = served.http("GET", "/v0/instructions", token=token).body["instructions"]
    assert "\nme: " in instructions and "\nwork: " not in instructions
    assert "\nwork: " in served.local("GET", "/v0/instructions").body["instructions"]


def test_administration_is_only_on_the_socket(served):
    token = make_token(served, "admin-try", "write")
    for method, path in (("GET", "/v0/admin/tokens"), ("POST", "/v0/admin/tokens"), ("DELETE", "/v0/admin/tokens/admin-try"), ("GET", "/v0/admin/spaces"), ("POST", "/v0/admin/s/me/rebuild")):
        answer = served.http(method, path, {} if method == "POST" else None, token=token)
        assert answer.status == 404, (method, path)
    assert served.local("GET", "/v0/admin/spaces").status == 200


def test_the_cli_tells_and_asks(served):
    text = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n"
    told = served.cli("tell", "-", "--note", "from a terminal", input=text)
    assert told.returncode == 0, told.stderr
    receipt = json.loads(told.stdout)
    assert receipt["status"] == "pending"
    assert json.loads(served.cli("tell", input=text).stdout) == receipt

    answer = served.cli("ask", "build", "box", "kex").stdout
    assert answer.startswith('ask "build box kex" (budget 2000, used ')
    assert f"- {receipt['input']} (cli, pending, received " in answer
    page = served.cli("ask", "--page", receipt["input"]).stdout
    assert page.startswith(f"ask --page {receipt['input']} (budget 2000, used ")
    assert "KEX is now mlkem768x25519-sha256." in page
    assert "unreviewed input" in served.cli("ask").stdout
    assert served.cli("ask", "--map", "kex").stdout.startswith('ask --map "kex"')
    assert served.cli("ask", "kex", "--budget", "1").returncode == 0

    note = served.root / "plain.txt"
    note.write_text("A plain text fact about the NAS.\n")
    plain = json.loads(served.cli("tell", str(note)).stdout)
    assert plain["input"].endswith(".txt")


def test_the_cli_reports_refusals(served, fake):
    secret = fake("knowr.token")
    result = served.cli("tell", "-", input=f"line one\ntoken {secret}\n")
    assert result.returncode == 1
    assert result.stderr.startswith("knowr: the input looks like it contains a secret (knowr.token on line 2), so nothing was stored.")
    assert secret not in result.stderr + result.stdout + served.logged()
    bad = served.cli("ask", "x", "--page", "pages/x.md")
    assert (bad.returncode, bad.stderr) == (1, "knowr: ask takes a page or a query, not both\n")
    assert served.cli("ask", "--budget", "0").stderr == "knowr: budget must be a whole number from 1 to 100000\n"
    assert served.cli("ask", "--space", "nowhere").stderr == "knowr: there's no space named 'nowhere'\n"


def test_secrets_are_refused_with_their_rule_and_line(served, fake):
    secret = fake("knowr.token")
    answer = served.local("POST", "/v0/s/me/tell", {"input": f"first line\nthe token is {secret}\n"})
    assert answer.status == 422
    assert answer.body["reason"] == "secret"
    assert answer.body["problems"] == [{"rule": "knowr.token", "line": 2, "field": "input"}]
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
        ({"as_of": "2026-12-01"}, {}, 400, "unknown field 'as_of'"),
        ({"budget": "100"}, {}, 400, "budget must be a whole number"),
        ({"budget": True}, {}, 400, "budget must be a whole number"),
        ({"budget": 0}, {}, 400, "budget must be a whole number from 1 to 100000"),
        ({"map": "yes"}, {}, 400, "map must be true or false"),
        ({"query": 5}, {}, 400, "query must be a string"),
        ({"query": "x", "page": "pages/a.md"}, {}, 400, "ask takes a page or a query, not both"),
        ({"page": "pages/none.md"}, {}, 400, "space me has no page or input pages/none.md"),
    ],
)
def test_ask_requests_are_checked(served, body, headers, status, error):
    answer = served.local("POST", "/v0/s/me/ask", body, headers=headers)
    assert (answer.status, answer.body) == (status, {"error": error})


def test_tell_requests_are_checked(served):
    assert served.local("POST", "/v0/s/me/tell", {}).body == {"error": "input is required"}
    assert served.local("POST", "/v0/s/me/tell", {"input": "x", "channel": "http"}).body == {"error": "channel must be one of cli, mcp, vacuum"}
    assert served.local("POST", "/v0/s/me/tell", {"input": "x", "origin": {}}).body == {"error": "unknown field 'origin'"}
    empty = served.local("POST", "/v0/s/me/tell", {"input": "  \n"})
    assert (empty.status, empty.body["reason"]) == (422, "empty")
    media = served.local("POST", "/v0/s/me/tell", {"input": "x", "media_type": "text/html"})
    assert (media.status, media.body["reason"]) == (422, "media-type")


def test_large_bodies_are_refused(served):
    declared = served.local("POST", "/v0/s/me/tell", b"{}", headers={"Content-Type": "application/json", "Content-Length": str(MAX_BODY + 1)})
    assert (declared.status, declared.body) == (413, {"error": f"the request body is larger than {MAX_BODY:,} bytes"})
    too_big = served.local("POST", "/v0/s/me/tell", {"input": "x" * (1_000_001)})
    assert (too_big.status, too_big.body["reason"]) == (422, "too-large")


def test_unknown_routes_and_methods(served):
    assert served.local("GET", "/v0/nothing").body == {"error": "there's nothing here"}
    assert served.local("GET", "/v0/s/me/ask").status == 405
    assert served.local("GET", "/v0/s/me/ask").body == {"error": "this method isn't allowed here"}


def test_instructions_end_with_a_line_per_space(served):
    instructions = served.local("GET", "/v0/instructions").body["instructions"]
    assert instructions.startswith(INSTRUCTIONS + "\n\n")
    assert "\nme: Personal knowledge: facts, decisions, preferences, procedures, and status." in instructions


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
    assert "me: Personal knowledge" in served.cli("space", "list").stdout
    assert served.cli("index", "--rebuild", "--space", "me").stdout == "Rebuilt the index for space me.\n"
    before = served.cli("ask", "kex").stdout
    (served.root / "cache" / "index" / "me.duckdb").unlink()
    assert served.cli("index", "--rebuild").returncode == 0
    assert served.cli("ask", "kex").stdout == before


def test_requests_are_logged_without_secrets(served):
    token = make_token(served, "logged", "read")
    served.http("POST", "/v0/s/me/ask", {"query": "kex"}, token=token)
    lines = served.logged().splitlines()
    assert any(line.endswith("knowr.service: port POST /v0/s/me/ask 200 logged") for line in lines)
    assert any(line.endswith("knowr.service: socket POST /v0/admin/tokens 200 -") for line in lines)
    assert token not in served.logged()
    assert "Authorization" not in served.logged()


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
    assert service.cli("token", "list").stdout.splitlines()[1].split()[:3] == ["bootstrap", "write", "me"]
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


def test_a_broken_tokens_file_stops_the_start(serve):
    service = serve()
    (service.root / "data").mkdir()
    (service.root / "data" / "tokens.yaml").write_text("version: 0\ntokens: [{name: x}]\n")
    assert service.run() == 1
    assert "tokens.yaml" in service.logged()


def test_the_service_creates_a_private_socket_folder(serve):
    service = serve().start()
    assert stat.S_IMODE(os.stat(service.socket.parent).st_mode) == 0o700
