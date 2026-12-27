"""knowr connect: the snippets parse, and the HTTP ones read the token from the Keychain at run time."""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

from knowr.cli import main
from knowr.connect import CLIENTS, FALLBACK, HOOKS, ConnectError, hooks_config, setups, snippet, team_snippet

TOKEN = "knowr_" + "a" * 52


def commands(text: str) -> list[list[str]]:
    """The one-line commands in a snippet, split as a shell would, without comments or the optional hooks."""
    return [shlex.split(line) for line in text.split("# Optional:")[0].splitlines() if line and not line.startswith("#")]


def stub(folder, name: str, body: str) -> None:
    path = folder / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


def test_over_stdio_each_client_runs_docker_exec():
    stdio = ["docker", "exec", "-i", "knowr", "knowr", "mcp"]
    assert commands(snippet("claude-code")) == [["claude", "mcp", "add", "--scope", "user", "knowr", "--", *stdio]]
    assert commands(snippet("codex")) == [["codex", "mcp", "add", "knowr", "--", *stdio]]
    assert commands(snippet("agy")) == [["agy", "mcp", "add", "knowr", "--", *stdio]]
    assert commands(snippet("copilot")) == [["copilot", "mcp", "add", "knowr", "--", *stdio]]
    desktop = snippet("claude-desktop")
    config = json.loads("\n".join(line for line in desktop.splitlines() if not line.startswith("#")))
    assert config == {"mcpServers": {"knowr": {"command": "docker", "args": stdio[1:]}}}
    assert commands(snippet("agy", container="kb"))[0][-3:] == ["kb", "knowr", "mcp"]


def test_the_web_ui_offers_the_same_commands_as_the_cli():
    agents = {agent["client"]: agent for agent in setups("knowr")}
    assert set(agents) == {*CLIENTS, "ollama"}
    for client in HOOKS:
        assert agents[client]["steps"][0]["copy"] == f"knowr connect {client} --apply" and agents[client]["steps"][0]["copy"] in snippet(client)
        assert commands(agents[client]["steps"][1]["copy"]) == commands(snippet(client))
    assert agents["claude-desktop"]["steps"][0]["copy"] in snippet("claude-desktop")
    assert [step["copy"] for step in agents["claude-code"]["steps"][2:]] == [FALLBACK, hooks_config("claude-code", "knowr")]
    for client, (path, _) in HOOKS.items():
        assert path in agents[client]["steps"][-1]["say"] and agents[client]["steps"][-1]["copy"] == hooks_config(client, "knowr")
        assert agents[client]["steps"][-1]["copy"] in snippet(client)
    for agent in agents.values():
        page, _, heading = agent["docs"].partition("#")
        titles = [line.strip("# ").lower().replace(" ", "-") for line in (Path(__file__).parents[1] / "docs" / page).read_text().splitlines() if line.startswith("#")]
        assert not heading or heading in titles


@pytest.mark.parametrize("client", list(HOOKS))
def test_the_hooks_match_the_files_in_scripts_and_use_the_containers_name(client):
    file = Path(__file__).parents[1] / "scripts" / f"{client}-hooks.json"
    assert hooks_config(client, "knowr") + "\n" == file.read_text()
    assert set(json.loads(hooks_config(client, "kb"))) == {"claude-code": {"hooks"}, "codex": {"hooks"}, "agy": {"knowr"}, "copilot": {"version", "hooks"}}[client]
    assert hooks_config(client, "kb").count(f"docker exec -i kb knowr hook {client} ") == 2


def test_commands_use_the_name_in_KNOWR_CONTAINER(monkeypatch):
    monkeypatch.setenv("KNOWR_CONTAINER", "kb")
    assert commands(snippet("agy"))[0][-3:] == ["kb", "knowr", "mcp"]
    assert commands(snippet("agy", container="other"))[0][-3:] == ["other", "knowr", "mcp"]
    assert setups("kb")[0]["steps"][0]["copy"] == "KNOWR_CONTAINER=kb knowr connect claude-code --apply"
    assert setups("kb")[-1]["steps"][0]["copy"].startswith("KNOWR_CONTAINER=kb ./scripts/knowr-chat ")
    monkeypatch.setenv("KNOWR_CONTAINER", "kb; rm")
    with pytest.raises(ConnectError, match="KNOWR_CONTAINER must be"):
        snippet("agy")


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


@pytest.mark.parametrize("http", [False, True])
def test_claude_code_gets_a_line_for_its_own_instructions_on_what_to_do_while_knowr_is_down(http):
    text = snippet("claude-code", http=http)
    assert "# So the agent keeps what it learns while knowr is down, add this line to ~/.claude/CLAUDE.md:" in text
    assert f"# {FALLBACK}" in text and "memory file" in FALLBACK
    assert all(FALLBACK not in snippet(client) for client in ("claude-desktop", "codex", "agy", "copilot"))


@pytest.mark.parametrize("client", ["claude-desktop", "agy", "copilot"])
def test_clients_without_http_say_so(client):
    with pytest.raises(ConnectError, match="connects over stdio; leave out --http"):
        snippet(client, http=True)


def test_the_command_prints_a_snippet_and_refuses_a_bad_port(capsys):
    assert set(CLIENTS) == {"claude-code", "claude-desktop", "codex", "agy", "copilot"}
    assert main(["connect", "agy"]) == 0
    assert capsys.readouterr().out == snippet("agy")
    assert main(["connect", "codex", "--http", "--port", "0"]) == 1
    assert "the port must be from 1 to 65535" in capsys.readouterr().err


def test_a_member_connects_to_a_team_knowr_next_to_their_own(tmp_path):
    text = team_snippet("claude-code", "https://knowr.crew.example/", "alice", "laptop")
    assert "knowr token create alice.claude-code-laptop --scope write --space SPACE" in text
    assert "security add-generic-password -s knowr -a alice.claude-code-laptop@knowr.crew.example -w" in text
    bin_folder = tmp_path / "bin"
    bin_folder.mkdir()
    stub(bin_folder, "security", f'[ "$*" = "find-generic-password -s knowr -a alice.claude-code-laptop@knowr.crew.example -w" ] && echo {TOKEN}')
    stub(bin_folder, "claude", 'for word in "$@"; do printf "%s\\n" "$word"; done')
    env = {**os.environ, "PATH": f"{bin_folder}:{os.environ['PATH']}"}
    words = subprocess.run(["sh", "-c", text[text.index("claude mcp add-json") :]], env=env, capture_output=True, text=True, check=True).stdout.split("\n", 5)
    assert words[:5] == ["mcp", "add-json", "--scope", "user", "knowr-team"]
    server = json.loads(words[5])
    assert server["url"] == "https://knowr.crew.example/mcp"
    printed = subprocess.run(["sh", "-c", server["headersHelper"]], env=env, capture_output=True, text=True, check=True).stdout
    assert json.loads(printed) == {"Authorization": f"Bearer {TOKEN}"}

    codex = team_snippet("codex", "https://knowr.crew.example", "alice", "laptop")
    assert ["codex", "mcp", "add", "knowr-team", "--url", "https://knowr.crew.example/mcp", "--bearer-token-env-var", "KNOWR_TEAM_TOKEN"] in commands(codex)


@pytest.mark.parametrize(
    "client, url, member, computer, message",
    [
        ("claude-code", "http://knowr.crew.example", "alice", "laptop", "use https for a knowr beyond loopback"),
        ("claude-code", "https://knowr.crew.example", "alice.smith", "laptop", "without dots"),
        ("codex", "https://knowr.crew.example", "alice", "Alice's laptop", "the computer's name must be"),
        ("codex", "https://knowr.crew.example", "a" * 30, "b" * 30, "too long for a token's name"),
        ("claude-code", "ftp://knowr.crew.example", "alice", "laptop", "isn't a plain http or https URL"),
        ("copilot", "https://knowr.crew.example", "alice", "laptop", "Copilot connects over stdio, so it can't reach another knowr"),
        ("agy", "https://knowr.crew.example", "alice", "laptop", "agy connects over stdio, so it can't reach another knowr"),
    ],
)
def test_team_snippets_refuse_mistakes(client, url, member, computer, message):
    with pytest.raises(ConnectError, match=message):
        team_snippet(client, url, member, computer)


def test_url_member_and_computer_go_together(capsys):
    for given in ([], ["--member", "bob"], ["--computer", "desk"]):
        assert main(["connect", "codex", "--url", "https://knowr.crew.example", *given]) == 1
        assert "--url, --member, and --computer go together" in capsys.readouterr().err
    assert main(["connect", "codex", "--url", "http://127.0.0.1:9000", "--member", "bob", "--computer", "desk"]) == 0
    assert "bob.codex-desk@127.0.0.1" in capsys.readouterr().out
