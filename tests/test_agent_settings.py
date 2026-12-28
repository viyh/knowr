"""knowr connect AGENT --apply: what it changes in an agent's settings, and that everything else in them stays."""

import json
import os
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

from knowr.agent_settings import PLACE, PROGRAMS, SettingsError, hooks, insert, old, tools
from knowr.cli import main
from knowr.agents import AGENTS, WITH_HOOKS
from knowr.connect import FOLDERS, command_line, hooks_config, old_hook, server_entry, toml_table

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "knowr"
SECRET = "sk-made-up-value"
TOKEN = "knowr_" + "a" * 52
HERE = "http://127.0.0.1:8765"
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
    return json.loads(hooks_config(agent, HERE))


def there(agent: str, server: dict) -> str:
    """An agent's settings with this as knowr's MCP server."""
    if agent == "codex":
        return "[mcp_servers.knowr]\n" + "".join(f"{name} = {json.dumps(value)}\n" for name, value in server.items()) if "http_headers" not in server else toml_table("knowr", server)
    return json.dumps({"mcpServers": {"knowr": server}})


@pytest.mark.parametrize("agent", WITH_HOOKS)
@pytest.mark.parametrize("text", ["", "\n", "{}", "{ }\n"])
def test_hooks_go_in_an_empty_file(agent, text):
    new, say = hooks(agent, "knowr", HERE, False, text, "a file")
    assert json.loads(new) == ours(agent)
    assert new.rstrip() == hooks_config(agent, HERE).rstrip() and hooks_config(agent, HERE) in say


def test_hooks_go_after_the_ones_that_are_there():
    new, say = hooks("claude-code", "knowr", HERE, False, CLAUDE, "a file")
    was, now = json.loads(CLAUDE), json.loads(new)
    assert now["hooks"]["SessionStart"] == was["hooks"]["SessionStart"] + ours("claude-code")["hooks"]["SessionStart"]
    assert now["hooks"]["UserPromptSubmit"] == ours("claude-code")["hooks"]["UserPromptSubmit"]
    assert {**now, "hooks": None} == {**was, "hooks": None} and now["hooks"]["Stop"] == []
    lines = iter(new.splitlines())
    assert all(any(line.rstrip(",") == kept.rstrip(",") for kept in lines) for line in CLAUDE.splitlines())
    assert SECRET not in say and "date" not in say


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_hooks_that_are_there_are_left_alone(agent):
    new, _ = hooks(agent, "knowr", HERE, False, "", "a file")
    assert hooks(agent, "knowr", HERE, False, new, "a file") == (None, "knowr's hooks are in a file already.\n")
    own = new.replace(f"/hook/{agent}", f"/hook/{agent}?budget=900")
    unchanged, say = hooks(agent, "knowr", HERE, False, own, "a file")
    assert unchanged is None and "set up another way" in say


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_hooks_from_before_tokens_get_the_new_command_in_place(agent):
    before = hooks_config(agent, HERE).replace(json.dumps(ours_command(agent)), json.dumps(old_hook(agent, "knowr")))
    text = before.replace("{", '{\n  "note": "' + SECRET + '",', 1)
    new, say = hooks(agent, "knowr", HERE, False, text, "a file")
    assert json.loads(new) == {"note": SECRET, **ours(agent)} and "docker exec" not in new
    assert "becomes their command" in say and SECRET not in say
    other = before.replace("exec -i knowr", "exec -i kb")
    assert hooks(agent, "knowr", HERE, False, other, "a file")[0] is None


def ours_command(agent: str) -> str:
    found = json.dumps(ours(agent))
    return json.loads(found[found.index('"curl') :].split('", "timeout')[0] + '"')


def test_a_hook_that_is_missing_is_added():
    half = json.dumps({"hooks": {"SessionStart": ours("codex")["hooks"]["SessionStart"]}})
    new, say = hooks("codex", "knowr", HERE, False, half, "a file")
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
        hooks("claude-code", "knowr", HERE, False, text, "a file")


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_tools_go_in_and_are_left_alone_once_theyre_there(agent):
    new, say = tools(agent, "knowr", HERE, True, "", "a file")
    entry = server_entry(agent, HERE, token=PLACE)
    if agent == "claude-code":
        assert new.startswith("claude mcp add-json --scope user knowr ") and new in say and PLACE not in new
    else:
        assert (tomllib.loads(new)["mcp_servers"] if agent == "codex" else json.loads(new)["mcpServers"]) == {"knowr": entry}
        assert "Bearer TOKEN" in say and PLACE not in say
    held = there(agent, server_entry(agent, HERE, token=TOKEN))
    assert tools(agent, "knowr", HERE, False, held, "a file") == (None, "knowr's tools are in a file already.\n")
    unchanged, say = tools(agent, "knowr", HERE, False, there(agent, {"command": "knowr-mcp", "args": []}), "a file")
    assert unchanged is None and " mcp remove " in say and "set up another way" in say
    with pytest.raises(SettingsError, match="isn't valid"):
        tools(agent, "knowr", HERE, True, "{", "a file")


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_tools_from_before_tokens_or_with_an_old_token_are_taken_out_first(agent):
    remove = command_line(*PROGRAMS[agent], "knowr")
    before = there(agent, STDIO)
    assert old(agent, "knowr", HERE, False, before, "")[0] == remove and old(agent, "kb", HERE, False, before, "")[0] is None
    new, say = tools(agent, "knowr", HERE, True, before, "a file")
    assert remove in say and (new is None) == (agent != "claude-code")
    held = there(agent, server_entry(agent, HERE, token=TOKEN))
    assert old(agent, "knowr", HERE, False, held, "")[0] is None and old(agent, "knowr", HERE, True, held, "")[0] == (None if agent == "claude-code" else remove)
    assert TOKEN not in tools(agent, "knowr", HERE, True, held, "a file")[1]
    assert old(agent, "knowr", HERE, True, "", "")[0] is None


def test_codexs_own_settings_stay_as_they_are():
    text = f'# mine\nmodel   = "large"\n\n[env]\nAPI_KEY = "{SECRET}"\n'
    new, say = tools("codex", "knowr", HERE, True, text, "a file")
    assert new.startswith(text) and SECRET not in say and tomllib.loads(new)["env"] == {"API_KEY": SECRET}
    with pytest.raises(SettingsError, match="can't tell where its tools go"):
        tools("codex", "knowr", HERE, True, 'mcp_servers = { other = { command = "x" } }\n', "a file")


DOCKER = '''#!/bin/sh
echo "docker $(echo "$*" | tr '\\n' ' ')" >>"$CALLS"
case $1 in
    inspect) case $* in *knowr.options*) echo "${OPTIONS:-}" ;; *Config.Image*) echo two ;; *NetworkMode*) echo "${NETWORK:-bridge}" ;; *PortBindings*) echo "$PORT" ;; *) echo "$IMAGE" ;; esac ;;
    image) [ "$3" != gone ] ;;
    exec)
        case $* in
            *KNOWR_PORT*) echo 8765 ;;
            *"knowr link"*) cat >/dev/null; exit "${LINKS:-0}" ;;
            *"client add"*) [ -n "${REFUSED:-}" ] && exit 1; echo "$TOKEN" ;;
            *--dry-run*) case " ${LISTED:-claude-code codex agy} " in *" $5 "*) ;; *) echo "What $5 keeps." ;; esac ;;
            *" cat "*) echo 'echo "The vacuum is running"; echo "$0 $*" >>"$CALLS"' ;;
        esac ;;
    run)
        case $* in *" cat "*) echo 'echo "$0 $*"'; exit ;; esac
        while [ "$1" != python ] && [ "$1" != knowr ]; do shift; done
        [ "$1" = python ] || exec "$PYTHON" -c 'import sys; from knowr.cli import main; sys.exit(main())' $(shift; echo "$@")
        shift
        exec "$PYTHON" "$@" ;;
esac
'''
AGENT = '''#!/bin/sh
echo "${0##*/} $*" >>"$CALLS"
[ "$2" != remove ] || rm -f "$REMOVES"
exit "${FAILS:-0}"
'''
CURL = '''#!/bin/sh
case $* in
    */v0/health*) exit "${HEALTH:-0}" ;;
    */v0/connect) cat >>"$SENT"; echo "${ASKED:-{\\"code\\":\\"WDJB-MJHT\\",\\"secret\\":\\"a-secret\\",\\"seconds\\":600,\\"every\\":3\\}}"; exit ;;
    */v0/connect/tokens) cat >>"$SENT"; if [ -e "$SENT.again" ]; then echo "$ANSWER"; else touch "$SENT.again"; echo '{"status":"waiting"}'; fi; exit ;;
    *'-H @- '*) read -r header && [ "$header" = "Authorization: Bearer $GOOD" ] && exit ;;
esac
[ -n "${WORKS:-}" ]
'''


def connected(*tokens: str) -> str:
    """What knowr answers a device that's approved."""
    return json.dumps({"status": "connected", "device": "laptop2", "tokens": [{"type": "agent", "agent": "codex", "name": None, "token": token} for token in tokens]}, separators=(",", ":"))


class Computer:
    """A home folder, with a docker that runs the image's code here and gives TOKEN to a new client, and agents that only
    note how they were run, and drop the file named in REMOVES when they take a server out."""

    def __init__(self, folder: Path) -> None:
        self.home, self.bin, self.calls, self.sent = folder / "home", folder / "bin", folder / "calls", folder / "sent"
        self.home.mkdir()
        self.bin.mkdir()
        for name in ("docker", "curl", "sleep", "claude", "codex", "agy", "copilot"):
            (self.bin / name).write_text({"docker": DOCKER, "curl": CURL, "sleep": "#!/bin/sh\n"}.get(name, AGENT))
            (self.bin / name).chmod(0o755)

    def connect(self, *args: str, answer: str = "y\n", **env: str) -> subprocess.CompletedProcess:
        return self.knowr("connect", *args, answer=answer, **env)

    def knowr(self, *args: str, answer: str = "", **env: str) -> subprocess.CompletedProcess:
        self.calls.write_text("")
        self.sent.write_text("")
        self.sent.with_name("sent.again").unlink(missing_ok=True)
        kept = {name: value for name, value in os.environ.items() if name not in ("CLAUDE_CONFIG_DIR", "CODEX_HOME", "COPILOT_HOME")}
        env = kept | {"PATH": f"{self.bin}:/usr/bin:/bin", "HOME": str(self.home), "KNOWR_CONTAINER": "knowr", "CALLS": str(self.calls), "SENT": str(self.sent), "ANSWER": connected(TOKEN), "IMAGE": "one", "PORT": "8765", "TOKEN": TOKEN, "REMOVES": "/nonexistent", "PYTHON": sys.executable} | env
        return subprocess.run(["sh", str(SCRIPT), *args], input=answer, capture_output=True, text=True, env=env, timeout=60, cwd=self.home)

    def ran(self) -> list[str]:
        return [line for line in self.calls.read_text().splitlines() if not line.startswith("docker ")]

    def files(self) -> dict[str, str]:
        return {str(path.relative_to(self.home)): path.read_text() for path in self.home.rglob("*") if path.is_file()}


@pytest.fixture
def computer(tmp_path):
    return Computer(tmp_path)


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_apply_connects_an_agent(computer, agent):
    result = computer.connect(agent, "--apply")
    assert result.returncode == 0, result.stderr
    path, kept = AGENTS[agent].hooks, f"~/.config/knowr/{agent}"
    assert path in result.stderr and TOKEN not in result.stdout + result.stderr + computer.calls.read_text()
    last = "Start Codex, run /hooks, and trust knowr's hooks. Codex skips them until you do." if agent == "codex" else "Start a new session to use it."
    assert result.stdout == f"{agent} gets a token of its own, which goes in {kept}.\nMake these changes? [y/N] knowr's tools are added\nknowr's hooks are in {path}\n{last}\n"
    assert [line.partition(" {")[0] for line in computer.ran()] == (["claude mcp add-json --scope user knowr"] if agent == "claude-code" else [])
    files = computer.files()
    assert files.pop(kept.removeprefix("~/")) == f"Authorization: Bearer {TOKEN}\n"
    assert (computer.home / kept.removeprefix("~/")).stat().st_mode & 0o777 == 0o600
    assert json.loads(files.pop(path.removeprefix("~/"))) == ours(agent)
    if agent != "claude-code":
        settings = AGENTS[agent].settings.removeprefix("~/")
        assert files.pop(settings) == there_whole(agent) and (computer.home / settings).stat().st_mode & 0o077 == 0
    assert files == {}
    assert f"client add --number --agent {agent} \n" in computer.calls.read_text()
    runs = [line for line in computer.calls.read_text().splitlines() if line.startswith("docker run")]
    assert len(runs) == 3 and all("--network none --read-only" in line and str(computer.home) not in line for line in runs)


def there_whole(agent: str) -> str:
    """The settings of an agent that had none, with knowr's tools."""
    return tools(agent, "knowr", HERE, True, "", "")[0].replace(PLACE, TOKEN)


AWAY = "https://knowr.example.com"


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_apply_connects_an_agent_to_a_knowr_on_another_computer(computer, agent):
    result = computer.connect(agent, "--url", f"{AWAY}/", "--apply", IMAGE="")
    assert result.returncode == 0, result.stderr
    asked, *collected = computer.sent.read_text().replace("}{", "}\n{").splitlines()
    assert json.loads(asked)["clients"] == [{"agent": agent}] and [json.loads(one) for one in collected] == [{"secret": "a-secret"}] * 2
    assert "\n    WDJB-MJHT\n" in result.stdout and "knowr device approve WDJB-MJHT" in result.stdout and "within 10 minutes" in result.stdout
    assert not [one for one in (TOKEN, "a-secret") if one in result.stdout + result.stderr + computer.calls.read_text()]
    files = computer.files()
    assert files.pop(f".config/knowr/{agent}") == f"Authorization: Bearer {TOKEN}\n"
    assert json.loads(files.pop(AGENTS[agent].hooks.removeprefix("~/"))) == json.loads(hooks_config(agent, AWAY))
    if agent != "claude-code":
        assert files.pop(AGENTS[agent].settings.removeprefix("~/")) == tools(agent, "knowr", AWAY, True, "", "")[0].replace(PLACE, TOKEN)
    assert files == {} and "docker exec" not in computer.calls.read_text()
    if agent != "claude-code":
        again = computer.connect(agent, "--url", AWAY, "--apply", answer="", IMAGE="", WORKS="1")
        assert again.returncode == 0 and "There's nothing to change" in again.stdout


def test_apply_puts_a_second_knowr_next_to_the_main_one(computer):
    assert computer.connect("codex", "--apply").returncode == 0
    before, second = computer.files(), TOKEN.replace("a", "b")
    refused = computer.connect("codex", "--url", AWAY, "--apply", ANSWER=connected(second))
    assert refused.returncode == 1 and "add --name knowr-team" in refused.stderr and computer.files() == before
    result = computer.connect("codex", "--url", AWAY, "--name", "knowr-team", "--apply", ANSWER=connected(second))
    assert result.returncode == 0, result.stderr
    after = computer.files()
    assert after.pop(".config/knowr/knowr-team-codex") == f"Authorization: Bearer {second}\n"
    servers = tomllib.loads(after.pop(".codex/config.toml"))["mcp_servers"]
    assert servers == {"knowr": server_entry("codex", HERE, token=TOKEN), "knowr-team": server_entry("codex", AWAY, "knowr-team", second)}
    assert after == {name: text for name, text in before.items() if name != ".codex/config.toml"}, "the hooks still ask the main one"


@pytest.mark.parametrize(
    ("args", "env", "error"),
    [
        (["--token-file", "/etc/hosts"], {}, "doesn't take the token in /etc/hosts, so nothing changed"),
        (["--token-file", "/nowhere"], {}, "can't read /nowhere"),
        (["claude-code", "--token-file", "/etc/hosts"], {}, "--token-file goes with one agent"),
        ([], {"ANSWER": '{"status":"refused"}'}, "it was refused there, so nothing changed"),
        ([], {"ANSWER": '{"error":"this request to connect has ended"}'}, "this request to connect has ended, so nothing changed"),
        ([], {"ANSWER": ""}, "nobody entered the device setup code in time, so nothing changed"),
        ([], {"ASKED": '{"error":"too many requests to connect are waiting; try again in a few minutes"}'}, "didn't take the request: too many requests to connect are waiting; try again in a few minutes; nothing changed"),
        ([], {"ASKED": "<html>"}, "didn't take the request; nothing changed"),
        ([], {"HEALTH": "60"}, "the certificate of https://knowr.example.com isn't trusted here"),
        ([], {"HEALTH": "7"}, "can't reach a knowr at https://knowr.example.com (curl error 7)"),
        (["--name", "a b"], {}, "--name takes up to 32 letters"),
        (["--url", "http://knowr.example.com"], {}, "use https for a knowr beyond loopback"),
        (["--url", "https://knowr.example.com/$(touch x)"], {}, "isn't a plain http or https URL"),
    ],
)
def test_apply_changes_nothing_if_it_cant_use_the_other_knowr(computer, args, env, error):
    result = computer.connect("codex", "--url", AWAY, *args, "--apply", IMAGE="", GOOD="another", **env)
    assert result.returncode == 1 and error in result.stderr and "Traceback" not in result.stderr and computer.files() == {}


def test_one_code_connects_several_agents_each_with_its_own_token(computer):
    second = TOKEN.replace("a", "b")
    result = computer.connect("claude-code", "codex", "claude-code", "--url", AWAY, "--apply", IMAGE="", ANSWER=connected(TOKEN, second))
    assert result.returncode == 0, result.stderr
    assert json.loads(computer.sent.read_text().partition("}{")[0] + "}")["clients"] == [{"agent": "claude-code"}, {"agent": "codex"}] and result.stdout.count("WDJB-MJHT") == 2
    files = computer.files()
    assert [files[f".config/knowr/{agent}"] for agent in ("claude-code", "codex")] == [f"Authorization: Bearer {token}\n" for token in (TOKEN, second)]
    assert tomllib.loads(files[".codex/config.toml"])["mcp_servers"]["knowr"] == server_entry("codex", AWAY, token=second)
    assert result.stdout.count("[y/N]") == 1 and result.stdout.endswith("Start a new session of each to use it.\nIn Codex, run /hooks, and trust knowr's hooks. Codex skips them until you do.\n")


def test_several_agents_connect_next_to_knowr_too(computer):
    assert computer.connect("codex", "--apply").returncode == 0
    result = computer.connect("codex", "copilot", "--apply", GOOD=TOKEN)
    assert result.returncode == 0 and "There's nothing to change for codex" in result.stdout and "knowr's tools are added to copilot" in result.stdout, result.stderr
    assert "client add --number --agent copilot" in computer.calls.read_text() and "--agent codex" not in computer.calls.read_text()


def test_a_token_from_a_file_needs_no_code(computer):
    (computer.home / "token").write_text(f"{TOKEN}\n")
    result = computer.connect("codex", "--url", AWAY, "--token-file", "token", "--apply", IMAGE="", GOOD=TOKEN)
    assert result.returncode == 0 and "WDJB" not in result.stdout and computer.sent.read_text() == "", result.stderr
    assert computer.files()[".config/knowr/codex"] == f"Authorization: Bearer {TOKEN}\n"


def test_settings_that_change_while_it_waits_stay_as_they_are(computer):
    settings = computer.home / ".codex" / "config.toml"
    settings.parent.mkdir()
    settings.write_text('model = "one"\n')
    (computer.bin / "sleep").write_text(f"#!/bin/sh\necho 'model = \"two\"' >{settings}\n")
    result = computer.connect("codex", "--url", AWAY, "--apply", IMAGE="")
    assert result.returncode == 1 and "changed in the meantime, so they stay as they are; run this again; its token is kept" in result.stderr
    assert settings.read_text() == 'model = "two"\n' and computer.files()[".config/knowr/codex"] == f"Authorization: Bearer {TOKEN}\n"


def test_a_link_gets_its_token_with_a_code(computer):
    result = computer.knowr("link", f"{AWAY}/", "--rules", ANSWER=connected(TOKEN))
    assert result.returncode == 0 and "WDJB-MJHT" in result.stdout, result.stderr
    assert json.loads(computer.sent.read_text().partition("}{")[0] + "}")["clients"] == [{"type": "copy"}]
    made = [line.strip() for line in computer.calls.read_text().splitlines() if "knowr link" in line]
    assert len(made) == 2 and made[1].endswith(f"knowr link {AWAY} --rules") and TOKEN not in computer.calls.read_text()
    stopped = computer.knowr("link", AWAY, LINKS="1")
    assert stopped.returncode != 0 and "WDJB" not in stopped.stdout and computer.sent.read_text() == "", "it asks for no code if the link can't be made"
    refused = computer.knowr("link", AWAY, ANSWER='{"status":"refused"}')
    assert refused.returncode != 0 and "refused there" in refused.stderr


def test_the_vacuum_gets_a_token_with_a_code_and_keeps_it(computer):
    kept = computer.home / ".config" / "knowr" / "vacuum"
    first = computer.knowr("vacuum", "claude-code", "--watch", "--remote", AWAY, IMAGE="")
    assert first.returncode == 0 and "WDJB-MJHT" in first.stdout, first.stderr
    assert first.stdout.endswith(f"knowr-vacuum claude-code --watch --remote {AWAY} --token-file {kept}\n") and kept.read_text() == f"{TOKEN}\n" and kept.stat().st_mode & 0o777 == 0o600
    assert json.loads(computer.sent.read_text().partition("}{")[0] + "}")["clients"] == [{"type": "vacuum"}]
    again = computer.knowr("vacuum", "claude-code", "--watch", "--remote", AWAY, IMAGE="", GOOD=TOKEN)
    assert again.returncode == 0 and "WDJB" not in again.stdout and computer.sent.read_text() == ""
    assert computer.knowr("vacuum", "claude-code", "--watch", "--remote", AWAY, GOOD=TOKEN).returncode == 0
    runs = [line for line in computer.calls.read_text().splitlines() if line.startswith("docker run")]
    assert runs and all(" one " in line for line in runs), "it uses the image that knowr runs here"
    for args in (["--token-file", "mine"], ["--print"]):
        assert computer.knowr("vacuum", "claude-code", "--remote", AWAY, *args, IMAGE="").stdout == f"knowr-vacuum claude-code --remote {AWAY} {' '.join(args)}\n" and computer.sent.read_text() == ""


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_a_new_address_replaces_the_one_before(agent):
    held = there(agent, server_entry(agent, HERE, token=TOKEN))
    assert old(agent, "knowr", AWAY, True, held, "")[0] == command_line(*PROGRAMS[agent], "knowr")
    new, say = hooks(agent, "knowr", AWAY, True, hooks_config(agent, HERE), "a file")
    assert json.loads(new) == json.loads(hooks_config(agent, AWAY)) and "becomes their command" in say


@pytest.mark.parametrize("agent", WITH_HOOKS)
def test_a_hook_that_doesnt_say_its_folder_gets_the_new_command(agent):
    before = hooks_config(agent, HERE).replace(json.dumps(FOLDERS)[1:-1], "")
    assert before != hooks_config(agent, HERE)
    for url in (HERE, AWAY):
        new, say = hooks(agent, "knowr", url, True, before, "a file")
        assert json.loads(new) == json.loads(hooks_config(agent, url)) and "becomes their command" in say
    assert hooks(agent, "knowr", HERE, True, hooks_config(agent, HERE), "a file")[0] is None


@pytest.mark.parametrize("agent", WITH_HOOKS)
@pytest.mark.parametrize(("args", "url"), [([], "http://knowr:8765"), (["--url", AWAY], AWAY)])
def test_files_sets_up_a_folder_for_an_agent_in_a_container(computer, agent, args, url):
    (computer.bin / PROGRAMS[agent][0]).unlink()
    result = computer.connect(agent, *args, "--files", "./dev/agent/", NETWORK="agents", CODEX_HOME="/nowhere")
    assert result.returncode == 0, result.stderr
    added = f'{{"agent": "{agent}", "name": "agent-{AGENTS[agent].calls_itself}"}}' if args else f"client add agent-{AGENTS[agent].calls_itself} --number --agent {agent} \n"
    assert added in (computer.sent if args else computer.calls).read_text()
    assert f"~/dev/agent is set up as the home folder of {agent}." in result.stdout and TOKEN not in result.stdout + result.stderr + computer.calls.read_text()
    files = {name.removeprefix("dev/agent/"): text for name, text in computer.files().items()}
    assert files.pop(".gitignore") == "*\n" and (computer.home / "dev" / "agent").stat().st_mode & 0o777 == 0o700
    assert files.pop(f".config/knowr/{agent}") == f"Authorization: Bearer {TOKEN}\n"
    assert json.loads(files.pop(AGENTS[agent].hooks.removeprefix("~/"))) == json.loads(hooks_config(agent, url))
    held = files.pop(AGENTS[agent].settings.removeprefix("~/"))
    assert (tomllib.loads(held)["mcp_servers"] if agent == "codex" else json.loads(held)["mcpServers"]) == {"knowr": server_entry(agent, url, token=TOKEN)}
    assert files == {} and computer.ran() == []
    again = computer.connect(agent, *args, "--files", "dev/agent", answer="", NETWORK="agents", WORKS="1")
    assert again.returncode == 0 and "There's nothing to change" in again.stdout, again.stderr


@pytest.mark.parametrize(
    ("env", "error"),
    [({}, "docker network create agents, then knowr update --network agents"), ({"NETWORK": "agents", "KNOWR_CONTAINER": "my.knowr"}, "containers can't connect to one named my.knowr")],
)
def test_files_needs_a_network_that_containers_share_with_knowr(computer, env, error):
    result = computer.connect("codex", "--files", "agent", **env)
    assert result.returncode == 1 and error in result.stderr and computer.files() == {}


def test_files_leaves_an_older_setup_in_the_folder(computer):
    held = computer.home / "agent" / ".codex" / "config.toml"
    held.parent.mkdir(parents=True)
    held.write_text(there("codex", server_entry("codex", "http://knowr:8765", token=TOKEN)))
    result = computer.connect("codex", "--files", "agent", NETWORK="agents")
    assert result.returncode == 1 and "take it out, or use an empty folder" in result.stderr and list(computer.files()) == ["agent/.codex/config.toml"]


def test_the_steps_need_no_knowr_on_this_computer(computer):
    result = computer.connect("codex", "--url", AWAY, IMAGE="")
    assert result.returncode == 0 and f"{AWAY}/v0/s/_/hook/codex" in result.stdout and computer.files() == {}, result.stderr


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
    assert kept.read_text() == hooks("claude-code", "knowr", HERE, False, CLAUDE.rstrip(), "")[0]
    assert SECRET not in result.stdout + result.stderr
    assert [path.name for path in kept.parent.iterdir()] == ["settings.json"]


def test_apply_says_when_theres_nothing_to_change(computer):
    assert computer.connect("agy", "--apply").returncode == 0
    before = computer.files()
    result = computer.connect("agy", "--apply", answer="", WORKS="1")
    assert result.returncode == 0 and "There's nothing to change" in result.stdout
    assert computer.ran() == [] and computer.files() == before and "client add" not in computer.calls.read_text()


def test_apply_asks_whether_the_vacuum_collects_the_agents_files(computer):
    added = lambda: [line for line in computer.calls.read_text().splitlines() if "--add" in line and "--dry-run" not in line]
    result = computer.connect("claude-code", "codex", "copilot", "--apply", answer="y\nn\ny\n", LISTED="agy", CODEX_HOME=str(computer.home / "two"))
    assert result.returncode == 0, result.stderr
    assert result.stdout.endswith("What claude-code keeps.\nCollect them? [y/N] Not collected. To do it later, run knowr vacuum claude-code --watch\n\nWhat codex keeps.\nCollect them? [y/N] The vacuum is running\n")
    assert added() == ["docker exec --env KNOWR_SIGN_IN knowr knowr vacuum codex --add --host-path ~/two "] and computer.ran()[-1] == "knowr-vacuum --watch"

    again = computer.connect("codex", "--apply", answer="yes\n", LISTED="agy", WORKS="1", OPTIONS="claude-code --path '/srv/my files' --settle 2m", CODEX_HOME=str(computer.home / "two"))
    assert "There's nothing to change" in again.stdout and computer.ran() == ["knowr-vacuum --watch --settle 2m"]
    assert [line.split("vacuum ")[1] for line in added()] == ["codex --add --host-path ~/two ", "claude-code --add --host-path /srv/my files "], "what ran without the list goes in it"


@pytest.mark.parametrize(("env", "asks"), [({}, True), ({"OPTIONS": "codex"}, False), ({"OPTIONS": "agy --space crew"}, False), ({"LISTED": "codex"}, False)])
def test_one_yes_never_starts_the_vacuum(computer, env, asks):
    result = computer.connect("codex", "--apply", **{"LISTED": "agy"} | env)
    assert result.returncode == 0, result.stderr
    assert ("Collect them?" in result.stdout) is asks and "knowr-vacuum" not in " ".join(computer.ran())


@pytest.mark.parametrize("agent", ["codex", "agy", "copilot"])
def test_apply_moves_an_agent_from_the_container_to_its_own_token(computer, agent):
    settings, hooked = (computer.home / path.removeprefix("~/") for path in (AGENTS[agent].settings, AGENTS[agent].hooks))
    for path in (settings, hooked):
        path.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(there(agent, STDIO))
    hooked.write_text(hooks_config(agent, HERE).replace(json.dumps(ours_command(agent)), json.dumps(old_hook(agent, "knowr"))))
    result = computer.connect(agent, "--apply", REMOVES=str(settings))
    assert result.returncode == 0, result.stderr
    assert computer.ran() == [command_line(*PROGRAMS[agent], "knowr")]
    assert settings.read_text() == there_whole(agent) and json.loads(hooked.read_text()) == ours(agent)


def test_apply_replaces_a_token_that_stopped_working(computer):
    assert computer.connect("codex", "--apply").returncode == 0
    settings, newer = computer.home / ".codex" / "config.toml", TOKEN.replace("a", "b")
    again = computer.connect("codex", "--apply", TOKEN=newer, REMOVES=str(settings))
    assert again.returncode == 0, again.stderr
    assert newer in settings.read_text() and TOKEN not in "".join(computer.files().values())


def test_apply_follows_the_folders_and_the_name_that_are_set(computer):
    assert computer.connect("claude-code", "--apply", CLAUDE_CONFIG_DIR=str(computer.home / "one"), KNOWR_CONTAINER="kb", PORT="9000").returncode == 0
    assert computer.connect("codex", "--apply", CODEX_HOME=str(computer.home / "two")).returncode == 0
    assert computer.connect("copilot", "--apply", COPILOT_HOME=str(computer.home / "three")).returncode == 0
    files = {name: text for name, text in computer.files().items() if not name.startswith(".config/")}
    assert set(files) == {"one/settings.json", "two/hooks.json", "two/config.toml", "three/hooks/knowr.json", "three/mcp-config.json"} and "http://127.0.0.1:9000/v0/s/_/hook/claude-code" in files["one/settings.json"]


def test_apply_needs_the_port_agents_connect_to(computer):
    result = computer.connect("codex", "--apply", PORT="")
    assert result.returncode == 1 and "knowr update --agent-port 8765 opens it" in result.stderr and computer.files() == {}


def test_apply_changes_nothing_if_it_cant_add_a_client(computer):
    result = computer.connect("codex", "--apply", REFUSED="1")
    assert result.returncode == 1 and "nothing changed" in result.stderr and computer.files() == {}


def test_apply_uses_the_newer_image_if_the_one_that_runs_is_gone(computer):
    for image, used in (("one", "one"), ("gone", "two")):
        assert computer.connect("codex", "--apply", answer="", IMAGE=image).returncode == 1
        assert f"no-new-privileges {used} python" in computer.calls.read_text()


def test_apply_stops_if_the_agent_cant_add_the_tools(computer):
    failed = computer.connect("claude-code", "--apply", FAILS="1")
    assert failed.returncode == 1 and "claude couldn't add knowr's tools; run this again; its token is kept" in failed.stderr
    assert list(computer.files()) == [".config/knowr/claude-code"]


@pytest.mark.parametrize(
    ("args", "env", "error"),
    [
        (["claude-desktop", "--apply"], {}, "works with claude-code, codex, agy, and copilot"),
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
