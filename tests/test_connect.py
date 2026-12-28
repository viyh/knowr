"""knowr connect: the steps for each agent parse, and the token stays in a file of its own until it's needed."""

import json
import os
import subprocess
import tomllib
from pathlib import Path

import pytest

from knowr.cli import main
from knowr.agents import AGENTS, WITH_HOOKS
from knowr.connect import FALLBACK, ConnectError, hooks_config, setups, short_name, snippet, steps

TOKEN = "knowr_" + "a" * 52
HERE = "http://127.0.0.1:8765"


def stub(folder, name: str, body: str) -> None:
    folder.mkdir(exist_ok=True)
    path = folder / name
    path.write_text("#!/bin/sh\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def shell(tmp_path):
    """Runs a step in a home folder of its own, where knowr makes TOKEN and every other command prints its words."""
    home = tmp_path / "home"
    home.mkdir()
    words = 'for word in "$@"; do printf "%s\\n" "$word"; done'
    stub(tmp_path / "bin", "knowr", f'echo "$*" >"$HOME/asked"; echo {TOKEN}')
    for name in ("claude", "curl"):
        stub(tmp_path / "bin", name, words)

    def run(command: str, **more) -> str:
        env = {**os.environ, "HOME": str(home), "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run(["sh", "-c", command], env=env, capture_output=True, text=True, check=True, **more).stdout

    run.home = home
    return run


@pytest.mark.parametrize("client", WITH_HOOKS)
def test_the_first_step_keeps_the_token_in_a_file_only_its_owner_can_read(shell, client):
    first = steps(client, HERE, "knowr")[0]["copy"]
    assert shell(first) == ""
    kept = shell.home / ".config" / "knowr" / client
    assert kept.read_text() == f"Authorization: Bearer {TOKEN}\n"
    assert kept.stat().st_mode & 0o777 == 0o600 and kept.parent.stat().st_mode & 0o777 == 0o700
    assert (shell.home / "asked").read_text().startswith(f"client add --number --tool {client}")


def test_claude_code_reads_the_token_from_its_file_at_each_connection(shell):
    first, tools, *_ = steps("claude-code", HERE, "knowr")
    shell(first["copy"])
    words = shell(tools["copy"]).split("\n", 5)
    assert words[:5] == ["mcp", "add-json", "--scope", "user", "knowr"]
    server = json.loads(words[5])
    assert (server["type"], server["url"]) == ("http", f"{HERE}/mcp") and TOKEN not in tools["copy"]
    assert json.loads(shell(server["headersHelper"])) == {"Authorization": f"Bearer {TOKEN}"}


def test_the_others_keep_the_token_in_their_settings():
    headers = {"Authorization": "Bearer TOKEN"}
    tools = {client: steps(client, HERE, "knowr")[1]["copy"] for client in ("codex", "agy", "copilot")}
    assert tomllib.loads(tools["codex"]) == {"mcp_servers": {"knowr": {"url": f"{HERE}/mcp", "http_headers": headers}}}
    assert json.loads(tools["agy"]) == {"mcpServers": {"knowr": {"serverUrl": f"{HERE}/mcp", "headers": headers}}}
    assert json.loads(tools["copilot"]) == {"mcpServers": {"knowr": {"type": "http", "url": f"{HERE}/mcp", "headers": headers, "tools": ["*"]}}}


@pytest.mark.parametrize("client", WITH_HOOKS)
def test_the_hooks_send_what_the_agent_says_with_its_token(shell, client):
    shell(steps(client, HERE, "knowr")[0]["copy"])
    found = json.loads(hooks_config(client, HERE))
    assert set(found) == {"claude-code": {"hooks"}, "codex": {"hooks"}, "agy": {"knowr"}, "copilot": {"version", "hooks"}}[client]
    text = json.dumps(found)
    assert text.count(f"{HERE}/v0/s/_/hook/{client} ") == 2 and TOKEN not in text
    key = "bash" if client == "copilot" else "command"
    [command] = {item[key] for item in walk(found) if key in item}
    words = shell(command).splitlines()
    assert f"@{shell.home}/.config/knowr/{client}" in words and words[-1] == f"{HERE}/v0/s/_/hook/{client}" and words[words.index("--data-binary") + 1] == "@-"
    real, link = shell.home / "kiln\napp", shell.home / "work"
    real.mkdir()
    link.symlink_to(real)
    said = [word for word in shell(command, cwd=link).splitlines() if word.startswith("Knowr-Folder: ")]
    assert {f"Knowr-Folder: {shell.home.resolve()}/kilnapp"} <= set(said) and len(said) == 2
    opened = shell(f'cd "{link}" && {command}').splitlines()
    assert f"Knowr-Folder: {link}" in opened and "app" not in opened, "a line break in a folder's name isn't sent"
    stub(shell.home.parent / "bin", "curl", "echo 'no answer' >&2; exit 7")
    assert shell(command) == ("{}\n" if client == "agy" else "")


def walk(value):
    """Every object in a JSON value."""
    if isinstance(value, dict):
        yield value
    for item in value.values() if isinstance(value, dict) else value if isinstance(value, list) else ():
        yield from walk(item)


def test_claude_desktop_starts_the_mcp_server_with_a_token():
    first, second = steps_of("claude-desktop")
    assert first == 'knowr client add --number --tool claude-desktop'
    assert json.loads(second) == {"mcpServers": {"knowr": {"command": "docker", "args": ["exec", "-i", "--env", "KNOWR_TOKEN", "knowr", "knowr", "mcp"], "env": {"KNOWR_TOKEN": "TOKEN"}}}}


def steps_of(client: str) -> list[str]:
    """What the web UI has to copy for an agent."""
    return [step["copy"] for agent in setups("knowr") if agent["client"] == client for step in agent["steps"]]


def test_the_web_ui_offers_the_same_steps_as_the_cli():
    agents = {agent["client"]: agent for agent in setups("knowr")}
    assert set(agents) == {*AGENTS, "ollama"}
    for client in AGENTS:
        assert all(copy in snippet(client) for copy in steps_of(client))
    for client in WITH_HOOKS:
        assert steps_of(client)[0] == f"knowr connect {client} --apply" and hooks_config(client, HERE) in steps_of(client)
        assert any(AGENTS[client].hooks in step["say"] for step in agents[client]["steps"])
    assert steps_of("claude-code")[-1] == FALLBACK and all(FALLBACK not in snippet(client) for client in AGENTS if client != "claude-code")
    for agent in agents.values():
        page, _, heading = agent["docs"].partition("#")
        titles = [line.strip("# ").lower().replace(" ", "-") for line in (Path(__file__).parents[1] / "docs" / page).read_text().splitlines() if line.startswith("#")]
        assert not heading or heading in titles


def test_commands_use_the_name_in_KNOWR_CONTAINER(monkeypatch):
    monkeypatch.setenv("KNOWR_CONTAINER", "kb")
    assert "$(KNOWR_CONTAINER=kb knowr client add " in snippet("agy") and "$(KNOWR_CONTAINER=other knowr client add " in snippet("agy", container="other")
    assert '"KNOWR_TOKEN", "kb", "knowr", "mcp"' in snippet("claude-desktop")
    assert setups("kb")[0]["steps"][0]["copy"] == "KNOWR_CONTAINER=kb knowr connect claude-code --apply"
    assert setups("kb")[-1]["steps"][0]["copy"].startswith("KNOWR_CONTAINER=kb ./scripts/knowr-chat ")
    monkeypatch.setenv("KNOWR_CONTAINER", "kb; rm")
    with pytest.raises(ConnectError, match="KNOWR_CONTAINER must be"):
        snippet("agy")


def test_agents_connect_to_the_port_in_KNOWR_AGENT_PORT(monkeypatch):
    monkeypatch.setenv("KNOWR_AGENT_PORT", "9765")
    assert "http://127.0.0.1:9765/mcp" in snippet("codex") and "http://127.0.0.1:9000/mcp" in snippet("codex", port=9000)
    for agent in setups("knowr", 9765):
        text = " ".join(step["copy"] for step in agent["steps"])
        assert ("127.0.0.1:9765/mcp" in text) == (agent["client"] in WITH_HOOKS) and ":8765" not in text
    for wrong in ("0", "70000", "http"):
        monkeypatch.setenv("KNOWR_AGENT_PORT", wrong)
        with pytest.raises(ConnectError, match="KNOWR_AGENT_PORT must be"):
            snippet("codex")


@pytest.mark.parametrize(
    ("host", "name"),
    [("Harbor.local", "harbor"), ("Robin's Desk", "robin-s-desk"), ("", ""), ("...", ""), ("x" * 90, "x" * 30)],
)
def test_a_device_goes_by_its_short_host_name(host, name):
    assert short_name(host) == name


def test_the_command_prints_the_steps_and_refuses_a_bad_port(capsys):
    assert set(AGENTS) == {"claude-code", "claude-desktop", "codex", "agy", "copilot"}
    assert main(["connect", "agy"]) == 0
    assert capsys.readouterr().out == snippet("agy")
    assert main(["connect", "codex", "--agent-port", "9000"]) == 0
    assert "http://127.0.0.1:9000/mcp" in capsys.readouterr().out
    assert main(["connect", "codex", "--agent-port", "0"]) == 1
    assert "the port must be from 1 to 65535" in capsys.readouterr().err


def test_a_knowr_on_another_computer_is_the_main_one_unless_its_named():
    text = snippet("codex", url="https://knowr.example.com/")
    assert "[mcp_servers.knowr]" in text and "https://knowr.example.com/v0/s/_/hook/codex" in text and "~/.config/knowr/codex" in text
    assert "knowr connect codex --url https://knowr.example.com --apply" in text and "docker" not in text
    text = snippet("codex", url="https://knowr.example.com/", name="knowr-team")
    assert "[mcp_servers.knowr-team]" in text and '"https://knowr.example.com/mcp"' in text and "~/.config/knowr/knowr-team-codex" in text
    assert "hook" not in text and "--name knowr-team --apply" in text
    with pytest.raises(ConnectError, match="--name goes with --url"):
        snippet("codex", name="knowr-team")


@pytest.mark.parametrize(
    ("client", "url", "message"),
    [
        ("claude-code", "http://knowr.example.com", "use https for a knowr beyond loopback"),
        ("agy", "ftp://knowr.example.com", "isn't a plain http or https URL"),
        ("codex", "https://sam:x@knowr.example.com", "isn't a plain http or https URL"),
        ("claude-desktop", "https://knowr.example.com", "can't reach another knowr"),
        ("emacs", None, "there's no agent named 'emacs'"),
    ],
)
def test_it_refuses_what_wouldnt_work(client, url, message):
    with pytest.raises(ConnectError, match=message):
        snippet(client, url=url)
