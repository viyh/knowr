"""knowr connect: the snippets parse, and the HTTP ones read the token from the Keychain at run time."""

import json
import os
import shlex
import subprocess

import pytest

from knowr.cli import main
from knowr.connect import CLIENTS, ConnectError, snippet, team_snippet

TOKEN = "knowr_" + "a" * 52


def commands(text: str) -> list[list[str]]:
    """The one-line commands in a snippet, split as a shell would, without comments."""
    return [shlex.split(line) for line in text.splitlines() if line and not line.startswith("#")]


def stub(folder, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def test_over_stdio_each_client_runs_docker_exec():
    stdio = ["docker", "exec", "-i", "knowr", "knowr", "mcp"]
    assert commands(snippet("claude-code")) == [["claude", "mcp", "add", "--scope", "user", "knowr", "--", *stdio]]
    assert commands(snippet("codex")) == [["codex", "mcp", "add", "knowr", "--", *stdio]]
    assert commands(snippet("agy")) == [["agy", "mcp", "add", "knowr", "--", *stdio]]
    desktop = snippet("claude-desktop")
    config = json.loads("\n".join(line for line in desktop.splitlines() if not line.startswith("#")))
    assert config == {"mcpServers": {"knowr": {"command": "docker", "args": stdio[1:]}}}
    assert commands(snippet("agy", container="kb"))[0][-3:] == ["kb", "knowr", "mcp"]


def test_claude_code_over_http_reads_the_token_from_the_keychain_at_each_connection(tmp_path):
    text = snippet("claude-code", http=True, port=9000)
    assert TOKEN not in text and "knowr token create claude-code --scope write" in text
    assert "security add-generic-password -s knowr -a claude-code -w" in text
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    stub(bin_folder, "security", f'[ "$*" = "find-generic-password -s knowr -a claude-code -w" ] && echo {TOKEN}')
    stub(bin_folder, "claude", 'for word in "$@"; do printf "%s\\n" "$word"; done')
    step = text[text.index("claude mcp add-json") :]
    env = {**os.environ, "PATH": f"{bin_folder}:{os.environ['PATH']}"}
    words = subprocess.run(["sh", "-c", step], env=env, capture_output=True, text=True, check=True).stdout.split("\n", 5)
    assert words[:5] == ["mcp", "add-json", "--scope", "user", "knowr"]
    server = json.loads(words[5])
    assert (server["type"], server["url"]) == ("http", "http://127.0.0.1:9000/mcp")
    printed = subprocess.run(["sh", "-c", server["headersHelper"]], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(printed) == {"Authorization": f"Bearer {TOKEN}"}


def test_codex_over_http_reads_the_token_from_an_environment_variable():
    text = snippet("codex", http=True)
    assert ["codex", "mcp", "add", "knowr", "--url", "http://127.0.0.1:8765/mcp", "--bearer-token-env-var", "KNOWR_TOKEN"] in commands(text)
    assert 'KNOWR_TOKEN="$(security find-generic-password -s knowr -a codex -w)" codex' in text


@pytest.mark.parametrize("client", ["claude-desktop", "agy"])
def test_clients_without_http_say_so(client):
    with pytest.raises(ConnectError, match="connects over stdio; leave out --http"):
        snippet(client, http=True)


def test_the_command_prints_a_snippet_and_refuses_a_bad_port(capsys):
    assert set(CLIENTS) == {"claude-code", "claude-desktop", "codex", "agy"}
    assert main(["connect", "agy"]) == 0
    assert capsys.readouterr().out == snippet("agy")
    assert main(["connect", "codex", "--http", "--port", "0"]) == 1
    assert "the port must be from 1 to 65535" in capsys.readouterr().err


def test_a_member_connects_to_a_team_knowr_next_to_their_own(tmp_path):
    text = team_snippet("claude-code", "https://knowr.crew.example/", "alice")
    assert "knowr token create alice.claude-code --scope write --space SPACE" in text
    assert "security add-generic-password -s knowr -a alice.claude-code@knowr.crew.example -w" in text
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    stub(bin_folder, "security", f'[ "$*" = "find-generic-password -s knowr -a alice.claude-code@knowr.crew.example -w" ] && echo {TOKEN}')
    stub(bin_folder, "claude", 'for word in "$@"; do printf "%s\\n" "$word"; done')
    env = {**os.environ, "PATH": f"{bin_folder}:{os.environ['PATH']}"}
    words = subprocess.run(["sh", "-c", text[text.index("claude mcp add-json") :]], env=env, capture_output=True, text=True, check=True).stdout.split("\n", 5)
    assert words[:5] == ["mcp", "add-json", "--scope", "user", "knowr-team"]
    server = json.loads(words[5])
    assert server["url"] == "https://knowr.crew.example/mcp"
    printed = subprocess.run(["sh", "-c", server["headersHelper"]], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(printed) == {"Authorization": f"Bearer {TOKEN}"}

    codex = team_snippet("codex", "https://knowr.crew.example", "alice")
    assert ["codex", "mcp", "add", "knowr-team", "--url", "https://knowr.crew.example/mcp", "--bearer-token-env-var", "KNOWR_TEAM_TOKEN"] in commands(codex)


@pytest.mark.parametrize(
    "client, url, member, message",
    [
        ("claude-code", "http://knowr.crew.example", "alice", "use https for a knowr beyond loopback"),
        ("claude-code", "https://knowr.crew.example", "alice.smith", "without dots"),
        ("claude-code", "ftp://knowr.crew.example", "alice", "isn't a plain http or https URL"),
        ("agy", "https://knowr.crew.example", "alice", "agy connects over stdio, so it can't reach another knowr"),
    ],
)
def test_team_snippets_refuse_mistakes(client, url, member, message):
    with pytest.raises(ConnectError, match=message):
        team_snippet(client, url, member)


def test_url_and_member_go_together(capsys):
    assert main(["connect", "codex", "--url", "https://knowr.crew.example"]) == 1
    assert "--url and --member go together" in capsys.readouterr().err
    assert main(["connect", "codex", "--url", "http://127.0.0.1:9000", "--member", "bob"]) == 0
    assert "bob.codex@127.0.0.1" in capsys.readouterr().out
