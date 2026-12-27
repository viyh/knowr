"""knowr connect AGENT --apply: what it changes in an agent's settings, and that everything else in them stays."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from knowr.agent_settings import SettingsError, hooks, insert, tools
from knowr.cli import main
from knowr.connect import HOOKS, hooks_config, snippet

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "knowr"
SECRET = "sk-made-up-value"
STDIO = {"command": "docker", "args": ["exec", "-i", "knowr", "knowr", "mcp"]}
CLAUDE = f"""{{
    "env": {{"API_KEY": "{SECRET}"}},
    "hooks": {{
        "SessionStart": [
            {{
                "matcher": "startup",
                "hooks": [{{"type": "command", "command": "date"}}]
            }}
        ],
        "Stop": []
    }},
    "model":   "caf\u00e9"
}}
"""
"""Settings with another tool's hook, a secret, and spacing of their own."""


def ours(agent: str) -> dict:
    return json.loads(hooks_config(agent, "knowr"))


@pytest.mark.parametrize("agent", list(HOOKS))
@pytest.mark.parametrize("text", ["", "\n", "{}", "{ }\n"])
def test_hooks_go_in_an_empty_file(agent, text):
    new, say = hooks(agent, "knowr", text, "a file")
    assert json.loads(new) == ours(agent)
    assert new.rstrip() == hooks_config(agent, "knowr").rstrip() and hooks_config(agent, "knowr") in say


def test_hooks_go_after_the_ones_that_are_there():
    new, say = hooks("claude-code", "knowr", CLAUDE, "a file")
    was, now = json.loads(CLAUDE), json.loads(new)
    assert now["hooks"]["SessionStart"] == was["hooks"]["SessionStart"] + ours("claude-code")["hooks"]["SessionStart"]
    assert now["hooks"]["UserPromptSubmit"] == ours("claude-code")["hooks"]["UserPromptSubmit"]
    assert {**now, "hooks": None} == {**was, "hooks": None} and now["hooks"]["Stop"] == []
    lines = iter(new.splitlines())
    assert all(any(line.rstrip(",") == kept.rstrip(",") for kept in lines) for line in CLAUDE.splitlines())
    assert SECRET not in say and "date" not in say


@pytest.mark.parametrize("agent", list(HOOKS))
def test_hooks_that_are_there_are_left_alone(agent):
    new, _ = hooks(agent, "knowr", "", "a file")
    assert hooks(agent, "knowr", new, "a file") == (None, "knowr's hooks are in a file already.\n")
    own = new.replace(f"knowr hook {agent}", f"knowr hook {agent} --budget 900")
    unchanged, say = hooks(agent, "knowr", own, "a file")
    assert unchanged is None and "set up another way" in say


def test_a_hook_that_is_missing_is_added():
    half = json.dumps({"hooks": {"SessionStart": ours("codex")["hooks"]["SessionStart"]}})
    new, say = hooks("codex", "knowr", half, "a file")
    assert json.loads(new) == ours("codex") and '"SessionStart"' not in say


@pytest.mark.parametrize(
    ("text", "keys", "value", "expected"),
    [
        ('{"a": 1}', ["b"], 2, '{"a": 1, "b": 2}'),
        ('{\n\t"a": {\n\t\t"x": "}"\n\t}\n}', ["a", "b"], {"c": 2}, '{\n\t"a": {\n\t\t"x": "}",\n\t\t"b": {\n\t\t\t"c": 2\n\t\t}\n\t}\n}'),
        ('{\n    "a": []\n}\n', ["a"], [{"b": 1}], '{\n    "a": [\n        {\n            "b": 1\n        }\n    ]\n}\n'),
        ('{"a": [{\n  "b": 1\n}]}', ["a"], [{"c": 2}], '{"a": [{\n  "b": 1\n}, {\n  "c": 2\n}]}'),
        ("{\n  \"a\\\"]\": [1, [2], {}]\n}", ["a\"]"], [{"b": 1}], "{\n  \"a\\\"]\": [1, [2], {}, {\n    \"b\": 1\n  }]\n}"),
    ],
)
def test_inserting_keeps_the_files_own_layout(text, keys, value, expected):
    assert insert(text, keys, value) == expected


@pytest.mark.parametrize(
    ("text", "error"),
    [('{"a": 1,}', "isn't valid JSON"), ("[]", "doesn't hold an object"), ('{"hooks": []}', "hooks in a file isn't an object"), ('{"hooks": {"SessionStart": {}}}', "SessionStart in a file isn't a list")],
)
def test_a_file_it_cant_read_is_refused(text, error):
    with pytest.raises(SettingsError, match=error):
        hooks("claude-code", "knowr", text, "a file")


@pytest.mark.parametrize(
    ("agent", "there", "other"),
    [
        ("claude-code", json.dumps({"mcpServers": {"knowr": {"type": "stdio", **STDIO, "env": {}}}}), '{"mcpServers": {"knowr": {"type": "http", "url": "http://127.0.0.1:8765/mcp"}}}'),
        ("codex", f'[mcp_servers.knowr]\ncommand = "docker"\nargs = {STDIO["args"]}', '[mcp_servers.knowr]\nurl = "http://127.0.0.1:8765/mcp"'),
        ("copilot", json.dumps({"mcpServers": {"knowr": {**STDIO, "type": "local", "tools": ["*"]}}}), '{"mcpServers": {"knowr": {"type": "http", "url": "http://127.0.0.1:8765/mcp"}}}'),
        ("agy", json.dumps({"mcpServers": {"knowr": {**STDIO, "disabled": False}}}), '{"mcpServers": {"knowr": {"command": "docker", "args": ["exec", "-i", "kb", "knowr", "mcp"]}}}'),
    ],
)
def test_tools_are_added_with_the_agents_own_command(agent, there, other):
    command, say = tools(agent, "knowr", "", "a file")
    assert command in snippet(agent) and command in say
    assert tools(agent, "knowr", there, "a file") == (None, "knowr's tools are in a file already.\n")
    unchanged, say = tools(agent, "knowr", other, "a file")
    assert unchanged is None and " mcp remove " in say
    with pytest.raises(SettingsError, match="isn't valid"):
        tools(agent, "knowr", "{", "a file")


DOCKER = '''#!/bin/sh
echo "docker $*" >>"$CALLS"
case $1 in
    inspect) case $* in *Config.Image*) echo two ;; *) echo "$IMAGE" ;; esac ;;
    image) [ "$3" != gone ] ;;
    run)
        while [ "$1" != python ]; do shift; done
        shift
        exec "$PYTHON" "$@" ;;
esac
'''
AGENT = '''#!/bin/sh
echo "${0##*/} $*" >>"$CALLS"
[ -z "${EDIT:-}" ] || echo >>"$EDIT"
exit "${FAILS:-0}"
'''


class Computer:
    """A home folder, with a docker that runs the image's code here, and agents that only note how they were run."""

    def __init__(self, folder: Path) -> None:
        self.home, self.bin, self.calls = folder / "home", folder / "bin", folder / "calls"
        self.home.mkdir()
        self.bin.mkdir()
        for name in ("docker", "claude", "codex", "agy", "copilot"):
            (self.bin / name).write_text(DOCKER if name == "docker" else AGENT)
            (self.bin / name).chmod(0o755)

    def connect(self, *args: str, answer: str = "y\n", **env: str) -> subprocess.CompletedProcess:
        self.calls.write_text("")
        kept = {name: value for name, value in os.environ.items() if name not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")}
        env = kept | {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "KNOWR_CONTAINER": "knowr", "CALLS": str(self.calls), "IMAGE": "one", "PYTHON": sys.executable} | env
        return subprocess.run(["sh", str(SCRIPT), "connect", *args], input=answer, capture_output=True, text=True, env=env, timeout=60, cwd=self.home)

    def ran(self) -> list[str]:
        return [line for line in self.calls.read_text().splitlines() if not line.startswith("docker ")]

    def files(self) -> dict[str, str]:
        return {str(path.relative_to(self.home)): path.read_text() for path in self.home.rglob("*") if path.is_file()}


@pytest.fixture
def computer(tmp_path):
    return Computer(tmp_path)


@pytest.mark.parametrize("agent", list(HOOKS))
def test_apply_connects_an_agent(computer, agent):
    result = computer.connect(agent, "--apply")
    assert result.returncode == 0, result.stderr
    path = HOOKS[agent][0]
    assert path in result.stderr
    last = "Start Codex, run /hooks, and trust knowr's hooks. Codex skips them until you do." if agent == "codex" else "Start a new session to use it."
    assert result.stdout == f"Make these changes? [y/N] knowr's tools are added\nknowr's hooks are added to {path}\n{last}\n"
    assert computer.ran() == [tools(agent, "knowr", "", "")[0]]
    assert {name: json.loads(text) for name, text in computer.files().items()} == {path.removeprefix("~/"): ours(agent)}
    runs = [line for line in computer.calls.read_text().splitlines() if line.startswith("docker run")]
    assert len(runs) == 2 and all("--network none --read-only" in line and str(computer.home) not in line for line in runs)


@pytest.mark.parametrize("answer", ["", "\n", "n\n", "yellow\n"])
def test_apply_changes_nothing_without_a_yes(computer, answer):
    result = computer.connect("claude-code", "--apply", answer=answer)
    assert result.returncode == 1 and "nothing changed" in result.stderr
    assert computer.ran() == [] and computer.files() == {}


def test_apply_keeps_a_files_link_permissions_and_contents(computer):
    kept = computer.home / "dotfiles" / "settings.json"
    kept.parent.mkdir()
    kept.write_text(CLAUDE.rstrip())
    kept.chmod(0o600)
    link = computer.home / ".claude" / "settings.json"
    link.parent.mkdir()
    link.symlink_to(kept)
    result = computer.connect("--apply", "claude-code")
    assert result.returncode == 0, result.stderr
    assert link.is_symlink() and kept.stat().st_mode & 0o777 == 0o600
    assert kept.read_text() == hooks("claude-code", "knowr", CLAUDE.rstrip(), "")[0]
    assert SECRET not in result.stdout + result.stderr
    assert [path.name for path in kept.parent.iterdir()] == ["settings.json"]


def test_apply_says_when_theres_nothing_to_change(computer):
    computer.connect("agy", "--apply")
    (computer.home / ".gemini/config/mcp_config.json").write_text(json.dumps({"mcpServers": {"knowr": STDIO}}))
    before = computer.files()
    result = computer.connect("agy", "--apply", answer="")
    assert result.returncode == 0 and "There's nothing to change" in result.stdout
    assert computer.ran() == [] and computer.files() == before


def test_apply_follows_the_folders_and_the_name_that_are_set(computer):
    assert computer.connect("claude-code", "--apply", CLAUDE_CONFIG_DIR=str(computer.home / "one"), KNOWR_CONTAINER="kb").returncode == 0
    assert computer.connect("codex", "--apply", CODEX_HOME=str(computer.home / "two")).returncode == 0
    assert computer.connect("copilot", "--apply", COPILOT_HOME=str(computer.home / "three")).returncode == 0
    files = computer.files()
    assert set(files) == {"one/settings.json", "two/hooks.json", "three/hooks/knowr.json"} and "docker exec -i kb knowr hook claude-code" in files["one/settings.json"]


def test_apply_uses_the_newer_image_if_the_one_that_runs_is_gone(computer):
    for image, used in (("one", "one"), ("gone", "two")):
        assert computer.connect("codex", "--apply", answer="", IMAGE=image).returncode == 1
        assert f"no-new-privileges {used} python" in computer.calls.read_text()


def test_apply_stops_if_the_agent_cant_add_the_tools_or_the_file_changes(computer):
    failed = computer.connect("codex", "--apply", FAILS="1")
    assert failed.returncode == 1 and "codex couldn't add knowr's tools" in failed.stderr and computer.files() == {}
    path = computer.home / ".codex" / "hooks.json"
    path.parent.mkdir()
    path.write_text("{}")
    raced = computer.connect("codex", "--apply", EDIT=str(path))
    assert raced.returncode == 1 and "changed in the meantime" in raced.stderr and path.read_text() == "{}\n"


@pytest.mark.parametrize(
    ("args", "env", "error"),
    [
        (["claude-desktop", "--apply"], {}, "works with claude-code, codex, agy, and copilot"),
        (["codex", "--apply", "--http"], {}, "leave out --http"),
        (["codex", "--apply"], {"IMAGE": ""}, "there's no container named knowr"),
        (["--apply"], {}, "Usage: knowr install"),
    ],
)
def test_apply_refuses_what_it_cant_do(computer, args, env, error):
    result = computer.connect(*args, **env)
    assert result.returncode in (1, 2) and error in result.stderr and computer.files() == {} and computer.ran() == []


def test_apply_needs_the_agent_and_readable_settings(computer):
    path = computer.home / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text("{ // a comment\n}")
    broken = computer.connect("claude-code", "--apply")
    assert broken.returncode == 1 and "~/.claude/settings.json isn't valid JSON" in broken.stderr
    assert computer.ran() == [] and path.read_text() == "{ // a comment\n}"
    (computer.bin / "claude").unlink()
    assert "there's no claude command here" in computer.connect("claude-code", "--apply").stderr


def test_the_container_says_where_to_run_it(capsys):
    assert main(["connect", "codex", "--apply"]) == 1
    assert "run it with the knowr command" in capsys.readouterr().err
