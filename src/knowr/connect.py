"""`knowr connect`: the commands or config that connect an agent to knowr. It prints them; with --apply, the host script
makes the changes that agent_settings.py works out."""

import json
import os
import re
import shlex
from urllib.parse import urlsplit

from knowr.tokens import NAME

NAMES = {"claude-code": "Claude Code", "claude-desktop": "Claude Desktop", "codex": "Codex", "agy": "agy", "copilot": "Copilot"}
CLIENTS = tuple(NAMES)
KEYCHAIN_SERVICE = "knowr"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
MEMBER = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")
FALLBACK = (
    "If knowr's tell tool is unavailable or fails, save what you would have told it as a memory file instead; "
    "knowr's vacuum reads memory files."
)
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
DESKTOP_CONFIG = "~/Library/Application Support/Claude/claude_desktop_config.json"
ADD = {
    "claude-code": ("claude", "mcp", "add", "--scope", "user", "knowr", "--"),
    "codex": ("codex", "mcp", "add", "knowr", "--"),
    "agy": ("agy", "mcp", "add", "knowr", "--"),
    "copilot": ("copilot", "mcp", "add", "knowr", "--"),
}
"""The start of the command that adds knowr to each agent over stdio; the command that starts knowr's adapter follows."""


HOOKS = {
    "claude-code": ("~/.claude/settings.json", ""),
    "codex": ("~/.codex/hooks.json", " Then run /hooks in Codex and trust them."),
    "agy": ("~/.gemini/config/hooks.json", ""),
    "copilot": ("~/.copilot/hooks/knowr.json", ""),
}
"""Where each agent's hooks go, and what else it needs."""


class ConnectError(Exception):
    """A client and transport that `knowr connect` can't print."""


def own_container() -> str:
    """The name of knowr's container: KNOWR_CONTAINER, or knowr."""
    name = os.environ.get("KNOWR_CONTAINER") or "knowr"
    if not CONTAINER.fullmatch(name):
        raise ConnectError("KNOWR_CONTAINER must be a container's name: letters, digits, and _.-")
    return name


def setups(container: str) -> list[dict]:
    """How to connect each agent on this computer, for the web UI: its name, its page in docs/, and its steps, each with
    what to do and the text to copy."""
    stdio = adapter(container)
    terminal = "Or do it by hand. Run this in a terminal, to add knowr to every project:"
    return [
        {
            "client": "claude-code",
            "name": "Claude Code",
            "docs": "connecting-agents.md",
            "steps": [
                _apply_step("claude-code", "Claude Code", container),
                {"say": terminal, "copy": command_line(*ADD["claude-code"], *stdio)},
                {"say": "Optional: add this line to ~/.claude/CLAUDE.md, so it keeps what it learns while knowr is down.", "copy": FALLBACK},
                _hooks_step("claude-code", container),
            ],
        },
        {"client": "codex", "name": "Codex", "docs": "connecting-agents.md", "steps": [_apply_step("codex", "Codex", container), {"say": terminal, "copy": command_line(*ADD["codex"], *stdio)}, _hooks_step("codex", container)]},
        {"client": "agy", "name": "agy", "docs": "connecting-agents.md", "steps": [_apply_step("agy", "agy", container), {"say": terminal, "copy": command_line(*ADD["agy"], *stdio)}, _hooks_step("agy", container)]},
        {"client": "copilot", "name": "Copilot", "docs": "connecting-agents.md", "steps": [_apply_step("copilot", "Copilot", container), {"say": terminal, "copy": command_line(*ADD["copilot"], *stdio)}, _hooks_step("copilot", container)]},
        {
            "client": "claude-desktop",
            "name": "Claude Desktop",
            "docs": "connecting-agents.md",
            "steps": [{"say": f"Add this to {DESKTOP_CONFIG}, then quit and reopen it.", "copy": _desktop(stdio)}],
        },
        {
            "client": "ollama",
            "name": "Ollama",
            "docs": "connecting-agents.md#chat-with-a-local-model",
            "steps": [{"say": "Chat with a local model that uses knowr. Run this in a copy of knowr's repository.", "copy": f"{_named(container)}./scripts/knowr-chat muse-glimmer-1.5:30b"}],
        },
    ]


def snippet(client: str, *, http: bool = False, container: str | None = None, port: int = 8765) -> str:
    """The lines to run or paste for one client: over stdio through `docker exec`, or over HTTP with a token that the
    client reads from the macOS Keychain."""
    if client not in CLIENTS:
        raise ConnectError(f"there's no client named {client!r}; there are {', '.join(CLIENTS)}")
    if not 0 < port < 65536:
        raise ConnectError("the port must be from 1 to 65535")
    container = container or own_container()
    stdio = adapter(container)
    url = f"http://127.0.0.1:{port}/mcp"
    if client == "claude-code":
        if not http:
            added = _apply_line(client, container) + _lines("Claude Code, in every project:", command_line(*ADD["claude-code"], *stdio))
            return added + _fallback("~/.claude/CLAUDE.md") + _hooks_lines(client, container)
        server = {"type": "http", "url": url, "headersHelper": headers_helper("claude-code")}
        return "\n".join(
            [
                *_token_steps("claude-code", container),
                "# 3. Add knowr to Claude Code in every project. Claude Code reads the token from the Keychain at each connection:",
                "claude mcp add-json --scope user knowr \"$(cat <<'JSON'",
                json.dumps(server),
                "JSON",
                ')"',
                "",
            ]
        ) + _fallback("~/.claude/CLAUDE.md")
    if client == "claude-desktop":
        if http:
            raise ConnectError("Claude Desktop connects over stdio; leave out --http")
        return _lines(
            f"Claude Desktop: apply this into {DESKTOP_CONFIG}, then quit and reopen it.",
            _desktop(stdio),
            "If Claude Desktop can't find docker, replace \"docker\" with its full path, from `command -v docker`.",
        )
    if client == "codex":
        if not http:
            return _apply_line(client, container) + _lines("Codex, in every project:", command_line(*ADD["codex"], *stdio)) + _hooks_lines(client, container)
        return "\n".join(
            [
                *_token_steps("codex", container),
                "# 3. Add knowr to Codex, which reads the token from KNOWR_TOKEN:",
                command_line("codex", "mcp", "add", "knowr", "--url", url, "--bearer-token-env-var", "KNOWR_TOKEN"),
                "# 4. Start Codex with the token from the Keychain:",
                'KNOWR_TOKEN="$(security find-generic-password -s knowr -a codex -w)" codex',
                "",
            ]
        )
    if http:
        raise ConnectError(f"{NAMES[client]} connects over stdio; leave out --http")
    return _apply_line(client, container) + _lines(f"{NAMES[client]}, in every project:", command_line(*ADD[client], *stdio)) + _hooks_lines(client, container)


def hooks_config(client: str, container: str) -> str:
    """The JSON that has an agent run `knowr hook` when a session starts and at each prompt. If knowr can't be reached,
    the agent carries on without it."""
    otherwise = "echo '{}'" if client == "agy" else "true"
    command = f"docker exec -i {container} knowr hook {client} 2>/dev/null || {otherwise}"
    if client == "copilot":
        run = {"type": "command", "bash": command, "timeoutSec": 10}
        return layout({"version": 1, "hooks": {"SessionStart": [run], "UserPromptSubmit": [run]}})
    run = {"type": "command", "command": command, "timeout": 10}
    if client == "agy":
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


def _named(container: str) -> str:
    """What goes before a command on this computer, if knowr's container has another name."""
    return "" if container == "knowr" else f"KNOWR_CONTAINER={container} "


def _apply(client: str, container: str) -> str:
    return f"{_named(container)}knowr connect {client} --apply"


def _apply_step(client: str, name: str, container: str) -> dict:
    return {"say": f"Run this in a terminal. It shows what it adds to {name}'s settings, asks, and then adds it.", "copy": _apply(client, container)}


def _apply_line(client: str, container: str) -> str:
    return f"# To have knowr add its tools and hooks, once you've seen the changes: {_apply(client, container)}\n"


def _hooks_say(client: str) -> str:
    path, then = HOOKS[client]
    return f"Optional: to start each session with your standing rules and add matching notes to each prompt, put this in {path}. If the file has hooks already, add these to them.{then}"


def _hooks_step(client: str, container: str) -> dict:
    return {"say": _hooks_say(client), "copy": hooks_config(client, container)}


def _hooks_lines(client: str, container: str) -> str:
    return _lines(_hooks_say(client), hooks_config(client, container))


def team_snippet(client: str, url: str, member: str, computer: str) -> str:
    """The lines that connect one member's client to a team's knowr: a token the team's administrator makes, named
    member.client-computer, kept in the Keychain, and an MCP server named knowr-team."""
    if client not in CLIENTS:
        raise ConnectError(f"there's no client named {client!r}; there are {', '.join(CLIENTS)}")
    if client in ("claude-desktop", "agy", "copilot"):
        raise ConnectError(f"{NAMES[client]} connects over stdio, so it can't reach another knowr")
    if not MEMBER.fullmatch(member):
        raise ConnectError("the member name must be lowercase letters, digits, and dashes, without dots")
    if not MEMBER.fullmatch(computer):
        raise ConnectError("the computer's name must be lowercase letters, digits, and dashes, without dots")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise ConnectError(f"{url!r} isn't a plain http or https URL")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise ConnectError("use https for a knowr beyond loopback")
    endpoint = url.rstrip("/") + "/mcp"
    name = f"{member}.{client}-{computer}"
    if not NAME.fullmatch(name):
        raise ConnectError(f"{name!r} is too long for a token's name, so give the computer a shorter one")
    account = f"{name}@{parts.hostname}"
    steps = [
        "# 1. The team's administrator makes your token, naming the team's space, and sends it to you safely:",
        f"#    knowr token create {name} --scope write --space SPACE",
        "# 2. Keep it in the Keychain; paste the token at the prompt:",
        command_line("security", "add-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"),
    ]
    if client == "claude-code":
        server = {"type": "http", "url": endpoint, "headersHelper": headers_helper(account)}
        return "\n".join(
            [
                *steps,
                "# 3. Add the team's knowr to Claude Code in every project, next to your own:",
                "claude mcp add-json --scope user knowr-team \"$(cat <<'JSON'",
                json.dumps(server),
                "JSON",
                ')"',
                "",
            ]
        )
    lookup = f"security find-generic-password -s {KEYCHAIN_SERVICE} -a {shlex.quote(account)} -w"
    return "\n".join(
        [
            *steps,
            "# 3. Add the team's knowr to Codex, which reads the token from KNOWR_TEAM_TOKEN:",
            command_line("codex", "mcp", "add", "knowr-team", "--url", endpoint, "--bearer-token-env-var", "KNOWR_TEAM_TOKEN"),
            "# 4. Start Codex with the token from the Keychain:",
            f'KNOWR_TEAM_TOKEN="$({lookup})" codex',
            "",
        ]
    )


def headers_helper(account: str) -> str:
    """A shell command that prints the Authorization header as JSON, with the token from the Keychain."""
    lookup = f"security find-generic-password -s {KEYCHAIN_SERVICE} -a {shlex.quote(account)} -w"
    return 'printf \'{"Authorization": "Bearer %s"}\' "$(' + lookup + ')"'


def _token_steps(account: str, container: str) -> list[str]:
    return [
        "# 1. Make a token for it. knowr shows it once:",
        command_line("docker", "exec", container, "knowr", "token", "create", account, "--scope", "write"),
        "# 2. Keep it in the Keychain; paste the token at the prompt:",
        command_line("security", "add-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"),
    ]


def adapter(container: str) -> list[str]:
    """The command that starts knowr's MCP server."""
    return ["docker", "exec", "-i", container, "knowr", "mcp"]


def _desktop(stdio: list[str]) -> str:
    return json.dumps({"mcpServers": {"knowr": {"command": stdio[0], "args": stdio[1:]}}}, indent=2)


def command_line(*words: str) -> str:
    return " ".join(shlex.quote(word) for word in words)


def _fallback(instructions: str) -> str:
    """Comment lines that say what to add to a client's own instructions, so it keeps what it learns while knowr is
    down."""
    return f"# So the agent keeps what it learns while knowr is down, add this line to {instructions}:\n# {FALLBACK}\n"


def _lines(comment: str, body: str, note: str | None = None) -> str:
    return "\n".join([f"# {comment}", body, *([f"# {note}"] if note else []), ""])
