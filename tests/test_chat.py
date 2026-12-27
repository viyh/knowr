"""The Ollama chat (scripts/knowr-chat), against a fake Ollama and a fake docker that answers for knowr."""

import json
import os
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

CHAT = Path(__file__).resolve().parents[1] / "scripts" / "knowr-chat"
MAP = "<knowr-context>\nWhat the user's knowledge base holds.\n\npages/python.md\n</knowr-context>"
NOTES = "<knowr-context>\nNotes that match.\n\n- Always install Python packages with uv. [1]\n</knowr-context>"
FAKE_DOCKER = """\
import json, os, sys
config = json.loads(open(os.environ["FAKE_KNOWR"]).read())
stdin = sys.stdin.read()
with open(os.environ["FAKE_LOG"], "a") as log:
    log.write(json.dumps({"args": sys.argv[1:], "stdin": stdin}) + "\\n")
if config.get("status"):
    print(config.get("error", "Error: No such container: knowr"), file=sys.stderr)
    sys.exit(config["status"])
command = sys.argv[9]
if command == "client":
    print(config.get("token", "knowr_made-up"))
    sys.exit()
if command == "hook":
    event = json.loads(stdin)
    text = config.get("map" if event["hook_event_name"] == "SessionStart" else "notes")
    if text:
        print(json.dumps({"hookSpecificOutput": {"hookEventName": event["hook_event_name"], "additionalContext": text}}))
elif command == "ask":
    print(config.get("ask", "No matches."))
elif command == "tell":
    if config.get("tell_error"):
        print(config["tell_error"], file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"receipt": "r1"}))
"""


class Ollama:
    """A fake Ollama chat route that answers with the replies given, in order, and keeps each request."""

    def __init__(self, replies: list[dict]):
        self.replies = list(replies)
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, **body})
                reply = fake.replies.pop(0) if fake.replies else {"role": "assistant", "content": "done"}
                data = json.dumps({"message": reply}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.host = f"127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def knowr(tmp_path, monkeypatch):
    """A fake docker on PATH that answers knowr's hook, ask, and tell from a config, and logs each call."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text(f"#!{sys.executable}\n{FAKE_DOCKER}")
    fake.chmod(0o755)
    config = tmp_path / "knowr.json"
    log = tmp_path / "docker.log"
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_KNOWR", str(config))
    monkeypatch.setenv("FAKE_LOG", str(log))
    monkeypatch.delenv("KNOWR_CONTAINER", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    class Knowr:
        kept = tmp_path / ".config" / "knowr" / "knowr-chat"

        def set(self, **values):
            config.write_text(json.dumps(values))

        def calls(self):
            return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    knowr = Knowr()
    knowr.set(map=MAP, notes=NOTES, ask="## pages/reference/python.md\n- Always install Python packages with uv. [1]")
    return knowr


@pytest.fixture
def ollama(monkeypatch):
    servers = []

    def start(*replies, host_form="{host}"):
        server = Ollama(list(replies))
        servers.append(server)
        monkeypatch.setenv("OLLAMA_HOST", host_form.format(host=server.host))
        return server

    yield start
    for server in servers:
        server.close()


def run(*args, stdin=None):
    return subprocess.run([sys.executable, str(CHAT), *args], input=stdin or "", capture_output=True, text=True, timeout=60)


def call(name, **arguments):
    return {"role": "assistant", "content": "", "tool_calls": [{"function": {"name": name, "arguments": arguments}}]}


def say(text):
    return {"role": "assistant", "content": text}


@pytest.mark.parametrize("host_form", ["{host}", "http://{host}", "http://{host}/"])
def test_a_question_gets_the_map_the_notes_that_match_and_what_the_model_asks(knowr, ollama, host_form):
    server = ollama(call("knowr_ask", query="python package manager"), say("Run uv add requests."), host_form=host_form)

    result = run("gemma4:26b", "Add", "the", "requests", "package.")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Run uv add requests.\n"
    assert "[knowr ask] python package manager" in result.stderr
    first, second = server.requests
    assert first["path"] == "/api/chat" and first["model"] == "gemma4:26b" and first["stream"] is False
    assert [tool["function"]["name"] for tool in first["tools"]] == ["knowr_ask", "knowr_tell"]
    system, user = first["messages"]
    assert system["role"] == "system" and system["content"].endswith("\n\n" + MAP)
    assert user == {"role": "user", "content": "Add the requests package.\n\n" + NOTES}
    assert second["messages"][-1] == {"role": "tool", "tool_name": "knowr_ask", "content": "## pages/reference/python.md\n- Always install Python packages with uv. [1]"}
    _, *hooks, ask = knowr.calls()
    assert [entry["args"] for entry in hooks] == [["exec", "-i", "-e", "KNOWR_CLIENT=knowr-chat", "-e", "KNOWR_TOKEN", "knowr", "knowr", "hook", "claude-code", "--space", "me"]] * 2
    assert [json.loads(entry["stdin"]) for entry in hooks] == [
        {"hook_event_name": "SessionStart"},
        {"hook_event_name": "UserPromptSubmit", "prompt": "Add the requests package."},
    ]
    assert ask["args"] == ["exec", "-i", "-e", "KNOWR_CLIENT=knowr-chat", "-e", "KNOWR_TOKEN", "knowr", "knowr", "ask", "--space", "me", "--", "python package manager"]


def test_the_chat_keeps_a_token_of_its_own(knowr, ollama):
    ollama(say("Hello."), say("Hello again."))
    assert run("gemma4:26b", "hi", "--space", "garden").returncode == 0
    added = knowr.calls()[0]
    assert added["args"][:10] == ["exec", "-i", "-e", "KNOWR_CLIENT=knowr-chat", "-e", "KNOWR_SIGN_IN", "knowr", "knowr", "client", "add"] and added["stdin"] == ""
    assert "garden" in added["args"] and "--kept" in added["args"]
    assert knowr.kept.read_text() == "knowr_made-up\n" and knowr.kept.stat().st_mode & 0o777 == 0o600 and knowr.kept.parent.stat().st_mode & 0o777 == 0o700
    assert run("gemma4:26b", "hi").returncode == 0
    assert [call["stdin"] for call in knowr.calls() if "client" in call["args"]] == ["", "knowr_made-up"]
    assert not any("knowr_made-up" in call["args"] for call in knowr.calls())


def test_nothing_is_added_when_nothing_matches(knowr, ollama):
    knowr.set()
    server = ollama(say("Hello."))

    result = run("gemma4:26b", "hi")

    assert result.returncode == 0, result.stderr
    system, user = server.requests[0]["messages"]
    assert "<knowr-context>" not in system["content"]
    assert user == {"role": "user", "content": "hi"}
    assert "[knowr]" not in result.stderr


def test_tell_keeps_the_text_with_a_note_naming_the_model(knowr, ollama, monkeypatch):
    monkeypatch.setenv("KNOWR_CONTAINER", "knowr-test")
    server = ollama(call("knowr_tell", text="Never use tabs."), say("Saved."))

    result = run("qwen4", "--space", "team", "Remember: never use tabs.")

    assert result.returncode == 0, result.stderr
    tell = knowr.calls()[-1]
    assert tell["args"] == ["exec", "-i", "-e", "KNOWR_CLIENT=knowr-chat", "-e", "KNOWR_TOKEN", "knowr-test", "knowr", "tell", "-", "--space", "team", "--note", "knowr-chat with qwen4"]
    assert tell["stdin"] == "Never use tabs."
    assert server.requests[1]["messages"][-1] == {"role": "tool", "tool_name": "knowr_tell", "content": '{"receipt": "r1"}'}
    assert "[knowr tell] Never use tabs." in result.stderr


@pytest.mark.parametrize(
    "reply, expected",
    [
        (call("knowr_ask", query=" "), "error: knowr_ask needs a query"),
        (call("knowr_tell"), "error: knowr_tell needs text"),
        (call("run_shell", command="ls"), "error: there's no tool named run_shell"),
        ({"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "knowr_ask", "arguments": '{"query": "uv"}'}}]}, "No matches."),
    ],
)
def test_bad_tool_calls_get_an_error_back(knowr, ollama, reply, expected):
    knowr.set(map=MAP, notes=NOTES)
    server = ollama(reply, say("OK."))

    result = run("gemma4:26b", "question")

    assert result.returncode == 0, result.stderr
    assert server.requests[1]["messages"][-1]["content"] == expected


def test_a_refused_tell_goes_back_to_the_model(knowr, ollama):
    knowr.set(tell_error="knowr: the source holds a secret (an API key on line 1)")
    server = ollama(call("knowr_tell", text="key sk-..."), say("I can't save secrets."))

    result = run("gemma4:26b", "Remember my key.")

    assert result.returncode == 0, result.stderr
    assert server.requests[1]["messages"][-1]["content"] == "error: knowr: the source holds a secret (an API key on line 1)"


def test_the_last_round_has_no_tools(knowr, ollama):
    server = ollama(*[call("knowr_ask", query="uv")] * 5)

    result = run("gemma4:26b", "question")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "done\n"
    assert len(server.requests) == 6
    assert all("tools" in request for request in server.requests[:5])
    assert "tools" not in server.requests[5]
    assert server.requests[5]["messages"][-1]["content"].startswith("No more tool calls.")


def test_the_chat_keeps_the_conversation_until_cleared(knowr, ollama):
    server = ollama(say("One."), say("Two."), say("Three."))

    result = run("gemma4:26b", stdin="first\nsecond\n/clear\nthird\n/bye\nnever sent\n")

    assert result.returncode == 0, result.stderr
    assert "One.\n" in result.stdout and "Two.\n" in result.stdout and "Three.\n" in result.stdout
    assert "Conversation cleared." in result.stdout
    contents = [[message["content"].split("\n\n")[0] for message in request["messages"][1:]] for request in server.requests]
    assert contents == [["first"], ["first", "One.", "second"], ["third"]]


def test_knowr_must_be_running(knowr, ollama):
    knowr.set(status=1)
    server = ollama()

    result = run("gemma4:26b", "question")

    assert result.returncode == 1
    assert "knowr-chat: can't reach knowr: Error: No such container: knowr" in result.stderr
    assert server.requests == []


def test_ollama_must_be_running(knowr, monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:9")

    result = run("gemma4:26b", "question")

    assert result.returncode == 1
    assert "knowr-chat: can't reach Ollama at http://127.0.0.1:9/api/chat" in result.stderr


def test_the_script_needs_only_the_standard_library():
    header = CHAT.read_text().split("# ///")[1]
    assert "dependencies = []" in header
