"""`knowr connect`: the commands or config that connect an agent to knowr. It prints them and never writes a client's
config; those files are the user's."""

import json
import re
import shlex
from urllib.parse import urlsplit

CLIENTS = ("claude-code", "claude-desktop", "codex", "agy")
KEYCHAIN_SERVICE = "knowr"
LOOPBACK = ("localhost", "127.0.0.1", "::1")
MEMBER = re.compile(r"[a-z0-9][a-z0-9-]{0,40}")


class ConnectError(Exception):
    """A client and transport that `knowr connect` can't print."""


def snippet(client: str, *, http: bool = False, container: str = "knowr", port: int = 8765) -> str:
    """The lines to run or paste for one client: over stdio through `docker exec`, or over HTTP with a token that the
    client reads from the macOS Keychain."""
    if client not in CLIENTS:
        raise ConnectError(f"there's no client named {client!r}; there are {', '.join(CLIENTS)}")
    if not 0 < port < 65536:
        raise ConnectError("the port must be from 1 to 65535")
    stdio = ["docker", "exec", "-i", container, "knowr", "mcp"]
    url = f"http://127.0.0.1:{port}/mcp"
    if client == "claude-code":
        if not http:
            return _lines("Claude Code, in every project:", _command("claude", "mcp", "add", "--scope", "user", "knowr", "--", *stdio))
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
        )
    if client == "claude-desktop":
        if http:
            raise ConnectError("Claude Desktop connects over stdio; leave out --http")
        config = {"mcpServers": {"knowr": {"command": stdio[0], "args": stdio[1:]}}}
        return _lines(
            "Claude Desktop: merge this into ~/Library/Application Support/Claude/claude_desktop_config.json, then quit and reopen it.",
            json.dumps(config, indent=2),
            "If Claude Desktop can't find docker, replace \"docker\" with its full path, from `command -v docker`.",
        )
    if client == "codex":
        if not http:
            return _lines("Codex, in every project:", _command("codex", "mcp", "add", "knowr", "--", *stdio))
        return "\n".join(
            [
                *_token_steps("codex", container),
                "# 3. Add knowr to Codex, which reads the token from KNOWR_TOKEN:",
                _command("codex", "mcp", "add", "knowr", "--url", url, "--bearer-token-env-var", "KNOWR_TOKEN"),
                "# 4. Start Codex with the token from the Keychain:",
                'KNOWR_TOKEN="$(security find-generic-password -s knowr -a codex -w)" codex',
                "",
            ]
        )
    if http:
        raise ConnectError("agy connects over stdio; leave out --http")
    return _lines("agy, in every project:", _command("agy", "mcp", "add", "knowr", "--", *stdio))


def team_snippet(client: str, url: str, member: str) -> str:
    """The lines that connect one member's client to a team's knowr: a token the team's administrator makes, named
    member.client, kept in the Keychain, and an MCP server named knowr-team."""
    if client not in CLIENTS:
        raise ConnectError(f"there's no client named {client!r}; there are {', '.join(CLIENTS)}")
    if client in ("claude-desktop", "agy"):
        raise ConnectError(f"{'Claude Desktop' if client == 'claude-desktop' else 'agy'} connects over stdio, so it can't reach another knowr")
    if not MEMBER.fullmatch(member):
        raise ConnectError("the member name must be lowercase letters, digits, and dashes, without dots")
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname or parts.query or parts.fragment or parts.username:
        raise ConnectError(f"{url!r} isn't a plain http or https URL")
    if parts.scheme == "http" and parts.hostname not in LOOPBACK:
        raise ConnectError("use https for a knowr beyond loopback")
    endpoint = url.rstrip("/") + "/mcp"
    name = f"{member}.{client}"
    account = f"{name}@{parts.hostname}"
    steps = [
        "# 1. The team's administrator makes your token, naming the team's space, and sends it to you safely:",
        f"#    knowr token create {name} --scope write --space SPACE",
        "# 2. Keep it in the Keychain; paste the token at the prompt:",
        _command("security", "add-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"),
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
            _command("codex", "mcp", "add", "knowr-team", "--url", endpoint, "--bearer-token-env-var", "KNOWR_TEAM_TOKEN"),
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
        _command("docker", "exec", container, "knowr", "token", "create", account, "--scope", "write"),
        "# 2. Keep it in the Keychain; paste the token at the prompt:",
        _command("security", "add-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"),
    ]


def _command(*words: str) -> str:
    return " ".join(shlex.quote(word) for word in words)


def _lines(comment: str, body: str, note: str | None = None) -> str:
    return "\n".join([f"# {comment}", body, *([f"# {note}"] if note else []), ""])
