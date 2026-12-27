"""The adapter end to end: an MCP client talks to knowr-mcp over stdio, and knowr-mcp to a real `knowr serve`; or
over HTTP to the adapter that `knowr serve` hosts on its port.

These tests use only knowr's public interface: its executable and its API.
"""

import asyncio
import http.client
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest
from mcp import Client
from mcp.client.stdio import StdioServerParameters
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from mcp.types import Implementation

from knowr_mcp import cli, server

BIN = Path(sys.executable).parent
AGENT: dict[Path, str] = {}
"""The token that session() uses with each service."""


@pytest.fixture(scope="module")
def service(tmp_path_factory):
    """A running `knowr serve`: its socket and its port."""
    root = tmp_path_factory.mktemp("adapter")
    path = root / "run" / "knowr.sock"
    if rules := os.environ.get("KNOWR_COMPILED_RULES"):
        shutil.copytree(rules, root / "cache" / "kingfisher")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "KNOWR_DATA": str(root / "data"), "KNOWR_CACHE": str(root / "cache"), "KNOWR_SOCKET": str(path), "KNOWR_PORT": str(port)}
    with open(root / "service.log", "wb") as log:
        process = subprocess.Popen([str(BIN / "knowr"), "serve"], env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 30
    while not (path.exists() and (path.parent / "mcp.sock").exists()):
        assert process.poll() is None and time.monotonic() < deadline, (root / "service.log").read_text()
        time.sleep(0.05)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("KNOWR_SIGN_IN", sign_in(path, root / "data"))
        AGENT[path] = token(path, "tests", "write")
        yield path, port
    process.terminate()
    assert process.wait(timeout=20) == 0


def sign_in(socket_path: Path, data: Path) -> str:
    """Gives the owner a username and password, and returns the key of their sign-in."""
    made = subprocess.run([str(BIN / "knowr"), "setup"], env={**os.environ, "KNOWR_DATA": str(data), "KNOWR_SOCKET": str(socket_path), "KNOWR_UI_PORT": "1"}, capture_output=True, text=True, check=True)
    body = {"code": made.stdout.split("#setup=")[1].split()[0], "name": "sam", "password": "a long password for tests"}
    return send(socket_path, "POST", "/v0/setup", body)["key"]


def send(socket_path: Path, method: str, path: str, body: dict | None = None) -> dict:
    """A request over the socket, from whoever is signed in."""
    connection = http.client.HTTPConnection("localhost")
    connection.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    connection.sock.connect(str(socket_path))
    headers = {"Content-Type": "application/json", "Authorization": f"Bearer {os.environ.get('KNOWR_SIGN_IN', '')}"}
    connection.request(method, path, None if body is None else json.dumps(body), headers)
    return json.loads(connection.getresponse().read())


@pytest.fixture(scope="module")
def socket_path(service):
    return service[0]


def session(socket_path: Path, calls, **env):
    """Runs calls(client) against knowr-mcp started over stdio, and returns what it returns."""
    parameters = StdioServerParameters(command=str(BIN / "knowr-mcp"), env={"KNOWR_SOCKET": str(socket_path), "KNOWR_TOKEN": AGENT[socket_path], **env})

    async def run():
        async with Client(parameters, read_timeout_seconds=60) as client:
            return await calls(client)

    return asyncio.run(run())


def text(result) -> str:
    return "\n".join(item.text for item in result.content)


def test_tools_and_instructions(socket_path):
    async def calls(client):
        return client.instructions, (await client.list_tools()).tools

    instructions, tools = session(socket_path, calls)
    assert instructions.startswith("knowr is the knowledge base for this space. Call ask before working on a topic")
    assert "\nme: Personal knowledge: facts, decisions, preferences, procedures, and status." in instructions
    by_name = {tool.name: tool for tool in tools}
    assert set(by_name) == {"ask", "tell", "distill"}
    assert "call tell with the text" in instructions and "call distill, fill in the worksheet" in instructions
    assert set(by_name["ask"].input_schema["properties"]) == {"query", "page", "map", "budget", "as_of", "archived", "space"}
    assert by_name["ask"].input_schema.get("required", []) == []
    assert set(by_name["tell"].input_schema["properties"]) == {"source", "note", "space", "confirm_personal_data"}
    assert by_name["tell"].input_schema["required"] == ["source"]
    assert by_name["ask"].annotations.read_only_hint is True
    assert by_name["tell"].annotations.read_only_hint is False
    distill = by_name["distill"]
    assert distill.description.startswith("Turn queued sources into claims") and "You turn a source into changes" in distill.description
    assert set(distill.input_schema["properties"]) == {"worksheet", "summary", "operations", "skipped", "change", "space"}
    assert "$ref" not in json.dumps(distill.input_schema)
    kinds = [item["properties"]["op"]["enum"][0] for item in distill.input_schema["properties"]["operations"]["items"]["anyOf"]]
    assert kinds == ["create_page", "add_claim", "add_source", "replace_claim", "remove_claim", "flag_conflict"]
    assert {tool.name: len(tool.description) for tool in tools if len(tool.description) > 4096} == {}


def test_tell_then_ask_and_the_map(socket_path):
    told = "The NAS now backs up to the closet box nightly at 02:00."

    async def calls(client):
        receipt = await client.call_tool("tell", {"source": told, "note": "from a test"})
        found = await client.call_tool("ask", {"query": "nas backup closet"})
        mapped = await client.call_tool("ask", {})
        return receipt, found, mapped

    receipt, found, mapped = session(socket_path, calls)
    assert not receipt.is_error
    stored = json.loads(text(receipt))
    assert stored["schema"] == "knowr.receipt/0" and stored["status"] == "queued"
    assert not found.is_error
    assert f"- {stored['source']} (mcp, queued, received " in text(found)
    assert told in text(found)
    assert "queued source" in text(mapped)

    async def page(client):
        return await client.call_tool("ask", {"page": stored["source"]})

    assert told in text(session(socket_path, page))
    repo = socket_path.parent.parent / "data" / "spaces" / "me"
    envelope_path = stored["source"].rsplit(".", 1)[0] + ".json"
    shown = subprocess.run(["git", "-C", str(repo), "show", f"knowr/c/{stored['change']}:{envelope_path}"], capture_output=True, text=True, check=True)
    envelope = json.loads(shown.stdout)
    assert (envelope["channel"], envelope["token"], envelope["note"]) == ("mcp", None, "from a test")
    assert envelope["client"]


def get(socket_path: Path, name: str) -> dict:
    return send(socket_path, "GET", f"/v0/admin/{name}")


def health(socket_path: Path) -> dict:
    return get(socket_path, "health")


def ended(socket_path: Path) -> tuple[str, str]:
    """The client of the last session that ended, and how it ended in the access log."""
    [last] = get(socket_path, "log?type=admin&limit=1")["records"]
    return f"{last['client']} {last['client_version']}", last["action"]


def test_an_open_session_shows_its_client_until_it_ends(socket_path):
    async def calls(client):
        await client.call_tool("ask", {})
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            parts = health(socket_path)["parts"]
            if parts and parts[-1]["state"]["calls"]:
                return parts
            await asyncio.sleep(0.1)

    [part] = session(socket_path, calls)
    assert part["part"] == "mcp" and part["state"]["client"].startswith("mcp") and part["state"]["last"] == "ask"
    assert health(socket_path)["parts"] == []
    assert ended(socket_path) == (part["state"]["client"], "disconnect")


LEAVER = {"name": "leaver", "version": "1"}


@pytest.mark.parametrize("method, hello", [
    ("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": LEAVER}),
    ("server/discover", {"_meta": {"io.modelcontextprotocol/protocolVersion": "2026-07-28", "io.modelcontextprotocol/clientInfo": LEAVER, "io.modelcontextprotocol/clientCapabilities": {}}}),
])  # fmt: skip
def test_a_disconnected_session_ends_and_can_come_back(socket_path, method, hello):
    often = "from knowr_mcp import cli, server; server.Presence.EVERY = 0.1; cli.main([])"
    process = subprocess.Popen([sys.executable, "-c", often], env={**os.environ, "KNOWR_SOCKET": str(socket_path), "KNOWR_TOKEN": AGENT[socket_path]}, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    process.stdin.write(json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": hello}).encode() + b"\n")
    process.stdin.flush()
    assert json.loads(process.stdout.readline())["id"] == 1
    deadline = time.monotonic() + 10
    while not (found := [part["id"] for part in health(socket_path)["parts"] if part["state"].get("client") == "leaver 1"]):
        assert time.monotonic() < deadline
        time.sleep(0.05)
    assert send(socket_path, "POST", "/v0/admin/health/disconnect", {"id": found[0]}) == {"client": "leaver 1"}
    assert process.wait(timeout=20) == 0
    process.stdin.close()
    process.stdout.close()
    assert ended(socket_path) == ("leaver 1", "disconnect")

    async def calls(client):
        return text(await client.call_tool("ask", {}))

    assert session(socket_path, calls)


def test_errors_reach_the_model_without_secret_values(socket_path):
    secret = "knowr_" + "".join(secrets.choice("abcdefghijklmnopqrstuvwxyz234567") for _ in range(52))

    async def calls(client):
        return (
            await client.call_tool("tell", {"source": f"the token is {secret}"}),
            await client.call_tool("ask", {"query": "x", "space": "nowhere"}),
            await client.call_tool("ask", {"query": "x", "page": "pages/reference/a.md"}),
            await client.call_tool("ask", {"budget": 0}),
        )

    refused, unknown, both, budget = session(socket_path, calls)
    assert refused.is_error and "knowr.token on line 1" in text(refused) and secret not in text(refused)
    assert unknown.is_error and "there's no space named 'nowhere'" in text(unknown)
    assert both.is_error and "ask takes a page or a query, not both" in text(both)
    assert budget.is_error


def test_when_the_service_goes_down_tell_says_to_keep_the_text_in_memory_files(tmp_path, monkeypatch):
    path = tmp_path / "run" / "knowr.sock"
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    env = {**os.environ, "KNOWR_DATA": str(tmp_path / "data"), "KNOWR_CACHE": str(tmp_path / "cache"), "KNOWR_SOCKET": str(path), "KNOWR_PORT": str(port)}
    with open(tmp_path / "service.log", "wb") as log:
        process = subprocess.Popen([str(BIN / "knowr"), "serve"], env=env, stdout=log, stderr=subprocess.STDOUT)
    deadline = time.monotonic() + 30
    while not path.exists():
        assert process.poll() is None and time.monotonic() < deadline, (tmp_path / "service.log").read_text()
        time.sleep(0.05)

    async def calls(client):
        process.terminate()
        assert process.wait(timeout=20) == 0
        return await client.call_tool("tell", {"source": "The NAS backs up nightly."}), await client.call_tool("ask", {"query": "nas"})

    monkeypatch.setenv("KNOWR_SIGN_IN", sign_in(path, tmp_path / "data"))
    AGENT[path] = token(path, "tests", "write")
    told, asked = session(path, calls)
    assert told.is_error and "can't reach the knowr service" in text(told)
    assert "keep the text in your own memory files instead; knowr's vacuum can pick it up from there" in text(told)
    assert asked.is_error and "memory files" not in text(asked)


def test_without_a_service_it_stops_with_a_message(monkeypatch, tmp_path, capsys):
    path = tmp_path / "missing.sock"
    monkeypatch.setenv("KNOWR_SOCKET", str(path))
    monkeypatch.setattr(cli, "WAIT", 0.3)
    assert cli.main([]) == 1
    assert capsys.readouterr().err == f"knowr-mcp: can't reach the knowr service at {path}; is it running?\n"


def test_distill_hands_out_a_worksheet_and_takes_operations(socket_path):
    told = "The closet box runs Debian 13.\n"

    async def first(client):
        receipt = await client.call_tool("tell", {"source": told})
        return receipt, await client.call_tool("distill", {"change": json.loads(text(receipt))["change"]})

    receipt, handed = session(socket_path, first)
    change = json.loads(text(receipt))["change"]
    sheet = json.loads(text(handed))
    assert sheet["schema"] == "knowr.worksheet/0" and sheet["sources"][0]["text"] == "1: The closet box runs Debian 13.\n"
    create = {"op": "create_page", "page": "pages/reference/closet.md", "kind": "procedure", "title": "Closet box", "sections": ["System"], "keywords": None}
    claim = {"op": "add_claim", "page": "pages/reference/closet.md", "section": "System", "text": "The closet box runs Debian 14.",
             "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}  # fmt: skip

    async def answer(client):
        wrong = await client.call_tool("distill", {"worksheet": sheet["worksheet"], "summary": "Closet box OS", "operations": [create, claim]})
        fixed = {**claim, "text": "The closet box runs Debian 13."}
        right = await client.call_tool("distill", {"worksheet": sheet["worksheet"], "summary": "Closet box OS", "operations": [create, fixed]})
        misuse = await client.call_tool("distill", {"operations": []})
        return wrong, right, misuse

    wrong, right, misuse = session(socket_path, answer)
    problems = json.loads(text(wrong))
    assert problems["status"] == "invalid" and "not in the cited lines: 14 (not in any source)." in problems["problems"][0]["message"]
    result = json.loads(text(right))
    assert (result["status"], result["change"]) == ("applied", change)
    assert misuse.is_error and "give the worksheet" in text(misuse)
    repo = socket_path.parent.parent / "data" / "spaces" / "me"
    trailers = subprocess.run(["git", "-C", str(repo), "log", "-1", "--format=%(trailers:key=Knowr-Agent,valueonly)", "main"],
                              capture_output=True, text=True, check=True).stdout  # fmt: skip
    assert trailers.strip()


def test_over_http_a_team_token_sees_its_own_space(service):
    socket_path, port = service
    knowr(socket_path, "space", "create", "crew", "--team")
    alice = token(socket_path, "claude-code", "write", "crew")

    async def as_alice(client):
        told = await client.call_tool("tell", {"source": "The crew deploys on Thursdays."})
        found = await client.call_tool("ask", {"query": "crew deploys thursdays"})
        return client.instructions, told, found

    instructions, told, found = over_http(port, alice, as_alice)
    assert "\ncrew: Team knowledge" in instructions and "\nme: " not in instructions
    assert not told.is_error and "Thursdays" in text(found)


def knowr(socket_path: Path, *args: str) -> str:
    """Runs knowr's own command against the service."""
    result = subprocess.run(
        [str(BIN / "knowr"), *args], env={**os.environ, "KNOWR_SOCKET": str(socket_path)}, capture_output=True, text=True, check=True
    )
    return result.stdout


def token(socket_path: Path, name: str, scope: str, *spaces: str) -> str:
    """A new token, for the default space unless spaces are given, which another device gets, made with knowr's own
    command."""
    result = subprocess.run(
        [
            str(BIN / "knowr"), "client", "add", name,
            *[arg for permission in (("ask",) if scope == "read" else ("ask", "tell", "distill")) for arg in ("--allow", permission)],
            *[arg for space in spaces for arg in ("--device", "laptop2", "--space", space)],
        ],
        env={**os.environ, "KNOWR_SOCKET": str(socket_path)},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def over_http(port: int, secret: str | None, calls):
    """Runs calls(client) against the MCP endpoint on the port, with the token if one is given."""
    headers = {"Authorization": f"Bearer {secret}"} if secret else {}

    async def run():
        transport = streamable_http_client(f"http://127.0.0.1:{port}/mcp", http_client=create_mcp_http_client(headers=headers))
        async with Client(transport, read_timeout_seconds=60) as client:
            return await calls(client)

    return asyncio.run(run())


def bare(port: int, headers: dict[str, str], method: str = "POST") -> tuple[int, dict[str, str]]:
    """The status and headers of a bare request to the MCP endpoint."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        connection.request(method, "/mcp", body=b"{}" if method == "POST" else None, headers={"Content-Type": "application/json", **headers})
        response = connection.getresponse()
        response.read()
        return response.status, {key.lower(): value for key, value in response.getheaders()}
    finally:
        connection.close()


def test_mcp_over_http_needs_a_token_and_a_local_host(service):
    socket_path, port = service
    status, headers = bare(port, {})
    assert status == 401 and headers.get("www-authenticate") == "Bearer"
    assert bare(port, {"Authorization": "Bearer knowr_" + "a" * 52})[0] == 401
    good = token(socket_path, "http-host-check", "read")
    assert bare(port, {"Authorization": f"Bearer {good}", "Host": "eve.example"})[0] == 403
    assert bare(port, {"Authorization": f"Bearer {good}", "Origin": "https://eve.example"})[0] == 403
    assert (socket_path.parent / "mcp.sock").stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("method", ["GET", "DELETE"])
def test_mcp_over_http_takes_only_post(service, method):
    socket_path, port = service
    good = token(socket_path, f"http-{method.lower()}", "read")
    status, headers = bare(port, {"Authorization": f"Bearer {good}", "Accept": "text/event-stream"}, method)
    assert (status, headers.get("allow")) == (405, "POST")
    assert bare(port, {}, method)[0] == 401


def test_mcp_over_http_acts_with_the_callers_token(service):
    socket_path, port = service
    reader, writer = token(socket_path, "http-reader", "read"), token(socket_path, "http-writer", "write")

    async def as_reader(client):
        tools = {tool.name for tool in (await client.list_tools()).tools}
        found = await client.call_tool("ask", {})
        refused = await client.call_tool("tell", {"source": "The http test box runs Debian 13."})
        return client.instructions, tools, found, refused

    instructions, tools, found, refused = over_http(port, reader, as_reader)
    assert instructions.startswith("knowr is the knowledge base for this space.") and tools == {"ask"}
    assert "call tell" not in instructions and "call distill" not in instructions
    assert "\nme: Personal knowledge" in instructions
    assert not found.is_error
    assert refused.is_error and "this client can't do this in space me: it needs tell" in text(refused)

    async def as_writer(client):
        return await client.call_tool("tell", {"source": "The http test box runs Debian 13.", "note": "over HTTP"})

    receipt = over_http(port, writer, as_writer)
    assert not receipt.is_error
    stored = json.loads(text(receipt))
    repo = socket_path.parent.parent / "data" / "spaces" / "me"
    envelope_path = stored["source"].rsplit(".", 1)[0] + ".json"
    shown = subprocess.run(["git", "-C", str(repo), "show", f"knowr/c/{stored['change']}:{envelope_path}"], capture_output=True, text=True, check=True)
    envelope = json.loads(shown.stdout)
    assert (envelope["channel"], envelope["token"], envelope["note"]) == ("mcp", None, "over HTTP")
    assert envelope["client"] and envelope["client_id"].startswith("c_") and envelope["user_id"].startswith("u_")


def test_mcp_over_stdio_acts_with_the_token_its_given(service):
    socket_path, _ = service

    async def tell(client):
        return await client.call_tool("tell", {"source": "The stdio test box runs Debian 13."})

    reader, writer = token(socket_path, "stdio-reader", "read"), token(socket_path, "stdio-writer", "write")
    refused = session(socket_path, tell, KNOWR_TOKEN=reader)
    assert refused.is_error and "Unknown tool: tell" in text(refused)
    stored = json.loads(text(session(socket_path, tell, KNOWR_TOKEN=writer)))
    repo = socket_path.parent.parent / "data" / "spaces" / "me"
    envelope_path = stored["source"].rsplit(".", 1)[0] + ".json"
    shown = subprocess.run(["git", "-C", str(repo), "show", f"knowr/c/{stored['change']}:{envelope_path}"], capture_output=True, text=True, check=True)
    assert json.loads(shown.stdout)["client_id"].startswith("c_")


@pytest.mark.parametrize("given", [{}, {"KNOWR_TOKEN": "knowr_wrong"}])
def test_mcp_over_stdio_without_a_valid_token_says_what_fixes_it(socket_path, given):
    ran = subprocess.run([str(BIN / "knowr-mcp")], env={"KNOWR_SOCKET": str(socket_path), **given}, input="", capture_output=True, text=True, timeout=30)
    assert (ran.returncode, ran.stdout) == (1, "")
    assert ran.stderr == "knowr-mcp: this agent has no valid token; knowr connect AGENT --apply gives it one\n"


def test_ask_says_which_agent_asks(socket_path):
    named = []

    class Service(server.Client):
        def request(self, method, parts, body=None, headers=None, **options):
            if parts[-1] == "ask":
                named.append(headers["User-Agent"].split()[0])
            return super().request(method, parts, body, headers, **options)

    async def run():
        client = Service(str(socket_path), token=AGENT[socket_path])
        async with Client(server.build(client, server.connect(client, 5)), client_info=Implementation(name="codex-mcp-client", version="1")) as session:
            return await session.call_tool("ask", {})

    assert not asyncio.run(run()).is_error
    assert named == ["codex-mcp-client/1"]
