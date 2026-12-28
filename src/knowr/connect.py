"""`knowr connect`: what connects an agent to knowr over HTTP, with a token of its own. It prints the steps; with
--apply, the host script makes the changes that agent_settings.py works out."""

import json
import os
import re
import shlex

NAMES = {"claude-code": "Claude Code", "claude-desktop": "Claude Desktop", "codex": "Codex", "agy": "agy", "copilot": "Copilot"}
CLIENTS = tuple(NAMES)
CALLED = {"claude-code": "claude-code", "claude-desktop": "claude-ai", "codex": "codex-mcp-client", "agy": "antigravity-client", "copilot": "copilot-cli"}
"""What each agent calls itself, which its client in knowr is named after."""
LOOPBACK = ("localhost", "127.0.0.1", "::1")
PORT = 8765
NAME = "knowr"
"""The name an agent's main knowr has in its settings. Only that one has hooks; any other gives its tools."""
SERVER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")
ADDRESS = re.compile(r"(?P<scheme>https?)://(?P<host>[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(:[0-9]{1,5})?(/[A-Za-z0-9._~-]+)*/?")
"""A knowr's address. It goes in the command that hooks run, so nothing a shell reads specially can be in it."""
TOKEN = "TOKEN"
"""What stands for the token in what knowr shows."""
FOLDER = ".config/knowr"
"""Where the token files go, in the home folder."""
FALLBACK = (
    "If knowr's tell tool is unavailable or fails, save what you would have told it as a memory file instead; "
    "knowr's vacuum reads memory files."
)
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
DESKTOP_CONFIG = "~/Library/Application Support/Claude/claude_desktop_config.json"
TOOLS = {"claude-code": "~/.claude.json", "codex": "~/.codex/config.toml", "agy": "~/.gemini/config/mcp_config.json", "copilot": "~/.copilot/mcp-config.json"}
"""Where each agent lists its MCP servers."""
HOOKS = {
    "claude-code": ("~/.claude/settings.json", ""),
    "codex": ("~/.codex/hooks.json", " Then run /hooks in Codex and trust them."),
    "agy": ("~/.gemini/config/hooks.json", ""),
    "copilot": ("~/.copilot/hooks/knowr.json", ""),
}
"""Where each agent's hooks go, and what else it needs."""


class ConnectError(Exception):
    """A client that `knowr connect` can't connect as asked."""


def own_container() -> str:
    """The name of knowr's container: KNOWR_CONTAINER, or knowr."""
    name = os.environ.get("KNOWR_CONTAINER") or "knowr"
    if not CONTAINER.fullmatch(name):
        raise ConnectError("KNOWR_CONTAINER must be a container's name: letters, digits, and _.-")
    return name


def own_port() -> int:
    """The port agents connect to on this computer: KNOWR_AGENT_PORT, or 8765."""
    text = os.environ.get("KNOWR_AGENT_PORT") or str(PORT)
    if not text.isdecimal() or not 0 < int(text) < 65536:
        raise ConnectError("KNOWR_AGENT_PORT must be a port number")
    return int(text)


def own_device() -> str | None:
    """The name of the device that knowr runs on: KNOWR_DEVICE, if it's set."""
    return short_name(os.environ.get("KNOWR_DEVICE") or "") or None


def short_name(computer: str) -> str:
    """A device's name as knowr has it, from its host name, without its domain; nothing if no letter or digit is left."""
    return re.sub(r"[^a-z0-9]+", "-", computer.partition(".")[0].lower()).strip("-")[:30].rstrip("-")


def _added(agent: str, container: str) -> str:
    """The command that adds an agent's client, and prints its token."""
    return f'{_named(container)}knowr client add --number --tool {agent}'


def token_file(agent: str, server: str = NAME) -> str:
    """The file in the home folder that holds the agent's token, as the header that carries it."""
    return f"{FOLDER}/{agent if server == NAME else f'{server}-{agent}'}"


def server_entry(agent: str, url: str, server: str = NAME, token: str = TOKEN) -> dict:
    """knowr's MCP server as the agent's settings have it. Claude Code reads the token from its file, and the others
    keep a copy."""
    endpoint, headers = f"{url}/mcp", {"Authorization": f"Bearer {token}"}
    if agent == "claude-code":
        return {"type": "http", "url": endpoint, "headersHelper": f"""sed 's/\\(.*\\): \\(.*\\)/{{"\\1": "\\2"}}/' "$HOME/{token_file(agent, server)}\""""}
    if agent == "codex":
        return {"url": endpoint, "http_headers": headers}
    if agent == "agy":
        return {"serverUrl": endpoint, "headers": headers}
    return {"type": "http", "url": endpoint, "headers": headers, "tools": ["*"]}


def toml_table(server: str, entry: dict) -> str:
    """An MCP server for Codex's settings."""
    headers = ", ".join(f"{name} = {json.dumps(value)}" for name, value in entry["http_headers"].items())
    return f"[mcp_servers.{server}]\nurl = {json.dumps(entry['url'])}\nhttp_headers = {{ {headers} }}\n"


def add_command(entry: dict, server: str = NAME) -> str:
    """The command that adds knowr's MCP server to Claude Code."""
    return command_line("claude", "mcp", "add-json", "--scope", "user", server, json.dumps(entry))


FOLDERS = r''' -H "Knowr-Folder: $(pwd | tr -d '\r\n')" -H "Knowr-Folder: $(pwd -P | tr -d '\r\n')"'''
"""What a hook says of the folder it runs in: its path as it was opened, and its real one, without links. A line break in
one can't start another header."""


def hooks_config(agent: str, url: str) -> str:
    """The JSON that has an agent ask knowr for context when a session starts and at each prompt. If knowr can't be
    reached, the agent carries on without it."""
    otherwise = "echo '{}'" if agent == "agy" else "true"
    command = (
        f'curl -fsS -m 8 -H @"$HOME/{token_file(agent)}" -H "Content-Type: application/json"{FOLDERS} --data-binary @- '
        f"{url}/v0/s/_/hook/{agent} 2>/dev/null || {otherwise}"
    )
    return _hooks(agent, command)


def old_hook(agent: str, container: str) -> str:
    """The command that knowr's hooks ran before agents had tokens."""
    otherwise = "echo '{}'" if agent == "agy" else "true"
    return f"docker exec -i {container} knowr hook {agent} 2>/dev/null || {otherwise}"


def _hooks(agent: str, command: str) -> str:
    if agent == "copilot":
        run = {"type": "command", "bash": command, "timeoutSec": 10}
        return layout({"version": 1, "hooks": {"SessionStart": [run], "UserPromptSubmit": [run]}})
    run = {"type": "command", "command": command, "timeout": 10}
    if agent == "agy":
        return layout({"knowr": {"SessionStart": [run], "PreInvocation": [run]}})
    start = {"matcher": "startup|clear|compact", "hooks": [run]}
    return layout({"hooks": {"SessionStart": [start], "UserPromptSubmit": [{"hooks": [run]}]}})


def layout(value: object, indent: str = "") -> str:
    """JSON with one field per line, and a list's only object opened on the list's own line."""
    if isinstance(value, list) and len(value) == 1:
        return f"[{layout(value[0], indent)}]"
    if not isinstance(value, dict):
        return json.dumps(value)
    inner = indent + "  "
    fields = ",\n".join(f"{inner}{json.dumps(key)}: {layout(item, inner)}" for key, item in value.items())
    return f"{{\n{fields}\n{indent}}}"


def steps(agent: str, url: str, container: str | None, server: str = NAME) -> list[dict]:
    """How to connect an agent by hand, each step with what to do and the text to copy. container is None for a knowr
    on another device. Only an agent's main knowr gets hooks, since one is enough to add notes to each prompt."""
    file = token_file(agent, server)
    if container is not None:
        made = f"$({_added(agent, container)})"
        first = {"say": f"Give {NAMES[agent]} an ID and a token of its own. This keeps the token in a file that only you can read.", "copy": f"(umask 077 && mkdir -p ~/{FOLDER} && printf 'Authorization: Bearer %s\\n' \"{made}\" >~/{file})"}
    else:
        first = {"say": f"Get a token for {NAMES[agent]}: on that knowr's device, run knowr client add --number --tool {agent} --device NAME, with a name for this computer, or ask whoever runs it. Then run this here, and paste the token.", "copy": f"(umask 077 && mkdir -p ~/{FOLDER} && printf 'Token: ' && stty -echo && read -r token; stty echo; printf 'Authorization: Bearer %s\\n' \"$token\" >~/{file})"}
    entry = server_entry(agent, url, server)
    copy = f"Put the token from ~/{file} where it says {TOKEN}."
    if agent == "claude-code":
        tools = {"say": "Add knowr's tools to every project.", "copy": add_command(entry, server)}
    elif agent == "codex":
        tools = {"say": f"Add knowr's tools: put this at the end of {TOOLS[agent]}. {copy}", "copy": toml_table(server, entry).rstrip()}
    else:
        tools = {"say": f"Add knowr's tools: put this in {TOOLS[agent]}. {copy}", "copy": layout({"mcpServers": {server: entry}})}
    found = [first, tools]
    if server == NAME:
        path, then = HOOKS[agent]
        found.append({"say": f"Optional: to start each session with your standing rules and add matching notes to each prompt, put this in {path}. If the file has hooks already, add these to them.{then}", "copy": hooks_config(agent, url)})
    if agent == "claude-code":
        found.append({"say": "Optional: add this line to ~/.claude/CLAUDE.md, so it keeps what it learns while knowr is down.", "copy": FALLBACK})
    return found


def desktop_steps(container: str) -> list[dict]:
    """How to connect Claude Desktop, which only starts programs, so the adapter in knowr's container gets the token."""
    entry = {"command": "docker", "args": ["exec", "-i", "--env", "KNOWR_TOKEN", container, "knowr", "mcp"], "env": {"KNOWR_TOKEN": TOKEN}}
    return [
        {"say": "Give Claude Desktop an ID and a token of its own. knowr shows the token once.", "copy": _added("claude-desktop", container)},
        {"say": f"Add this to {DESKTOP_CONFIG}, with the token where it says {TOKEN}, then quit and reopen it. If it can't find docker, use its full path, from `command -v docker`.", "copy": layout({"mcpServers": {"knowr": entry}})},
    ]


def setups(container: str, port: int = PORT) -> list[dict]:
    """How to connect each agent on this computer, for the web UI: its name, its page in docs/, and its steps."""
    docs = "connecting-agents.md"
    agents = [{"client": agent, "name": NAMES[agent], "docs": docs, "steps": [_apply_step(agent, container), *_by_hand(steps(agent, f"http://127.0.0.1:{port}", container))]} for agent in HOOKS]
    chat = {"say": "Chat with a local model that uses knowr. Run this in a copy of knowr's repository.", "copy": f"{_named(container)}./scripts/knowr-chat muse-glimmer-1.5:30b"}
    return [
        *agents,
        {"client": "claude-desktop", "name": NAMES["claude-desktop"], "docs": docs, "steps": desktop_steps(container)},
        {"client": "ollama", "name": "Ollama", "docs": f"{docs}#chat-with-a-local-model", "steps": [chat]},
    ]


def _by_hand(found: list[dict]) -> list[dict]:
    return [{**found[0], "say": f"Or do it by hand. {found[0]['say']}"}, *found[1:]]


def _apply_step(agent: str, container: str) -> dict:
    also = "" if agent == "copilot" else f" Then it asks whether to collect {NAMES[agent]}'s memory files."
    return {"say": f"Run this in a terminal. It shows what it adds to {NAMES[agent]}'s settings, asks, and then adds it.{also}", "copy": apply_command(agent, container)}


def snippet(agent: str, *, url: str | None = None, name: str | None = None, container: str | None = None, port: int | None = None) -> str:
    """The steps for one agent, to follow in a terminal. url is a knowr's on another device, and name is what the
    agent's settings call it."""
    if agent not in CLIENTS:
        raise ConnectError(f"there's no client named {agent!r}; there are {', '.join(CLIENTS)}")
    port = own_port() if port is None else port
    if not 0 < port < 65536:
        raise ConnectError("the port must be from 1 to 65535")
    container = container or own_container()
    if name is not None and url is None:
        raise ConnectError("--name goes with --url")
    if agent == "claude-desktop":
        if url is not None:
            raise ConnectError("Claude Desktop only starts programs on this computer, so it can't reach another knowr from its settings")
        found, start = desktop_steps(container), ""
    elif url is not None:
        url, name = checked(url), named(name or NAME)
        found, by_itself = steps(agent, url, None, name), command_line("knowr", "connect", agent, "--url", url, *(["--name", name] if name != NAME else []), "--apply")
    else:
        found, by_itself = steps(agent, f"http://127.0.0.1:{port}", container), apply_command(agent, container)
    if agent != "claude-desktop":
        start = f"# To have knowr do all of this, once you've seen the changes: {by_itself}\n\n"
    return start + "\n".join(f"# {number}. {step['say']}\n{step['copy']}\n" for number, step in enumerate(found, start=1))


def checked(url: str) -> str:
    """The address of a knowr, without a slash at its end."""
    match = ADDRESS.fullmatch(url)
    if not match:
        raise ConnectError(f"{url!r} isn't a plain http or https URL")
    if match["scheme"] == "http" and match["host"].strip("[]") not in LOOPBACK:
        raise ConnectError("use https for a knowr beyond loopback")
    return url.rstrip("/")


def named(name: str) -> str:
    """What an agent's settings call a knowr, if it can be used there."""
    if not SERVER.fullmatch(name):
        raise ConnectError("--name takes up to 32 letters, digits, and _-")
    return name


def _named(container: str) -> str:
    """What goes before a command on this computer, if knowr's container has another name."""
    return "" if container == "knowr" else f"KNOWR_CONTAINER={container} "


def apply_command(agent: str, container: str) -> str:
    """The command that connects an agent, and gives it a token."""
    return f"{_named(container)}knowr connect {agent} --apply"


def command_line(*words: str) -> str:
    return " ".join(shlex.quote(word) for word in words)
