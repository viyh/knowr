"""What `knowr connect AGENT --apply` changes in an agent's own settings. The host script gives this a settings file on
standard input, in a container with no network:

    python -m knowr.agent_settings KIND AGENT CONTAINER URL TOKEN PATH NAME <FILE

TOKEN is new if the agent gets a new token, so a copy of an old one has to go, and otherwise kept. NAME is
what the settings call this knowr.

It says on standard error what it would change in the file at PATH, and never shows what else is in it. On standard
output, by kind:

    old    the command that takes out knowr's tools as they were set up before, if they need to be replaced
    tools  what adds knowr's tools: a command for Claude Code, and the whole file for the others, with PLACE for the token
    file   the same as tools, but the whole file for Claude Code too, for a folder that has no agent to run a command
    hooks  the whole file with knowr's hooks

Nothing there means that nothing needs to change."""

import copy
import json
import re
import sys
import tomllib
from collections.abc import Iterator

from knowr.connect import ADDRESS, FOLDERS, NAME, add_command, command_line, hooks_config, layout, old_hook, server_entry, toml_table

SPACE = " \t\r\n"
PROGRAMS = {"claude-code": ("claude", "mcp", "remove", "--scope", "user"), "codex": ("codex", "mcp", "remove"), "agy": ("agy", "mcp", "remove"), "copilot": ("copilot", "mcp", "remove")}
"""Each agent's own command to take a server's tools out, before the server's name."""
PLACE = "{knowr-token}"
"""Where the token goes in a file that knowr writes."""


class SettingsError(Exception):
    """A settings file that knowr can't safely add to."""


def old(agent: str, container: str, url: str, fresh: bool, text: str, path: str, name: str = NAME) -> tuple[str | None, str]:
    """The command that takes out knowr's tools, if knowr set them up to start its MCP server in the container or for
    another address, or if they hold a token that a fresh one replaces."""
    server = _servers(agent, text, path).get(name)
    before = ["docker", "exec", "-i", container, "knowr", "mcp"]
    starts = isinstance(server, dict) and [server.get("command"), *(server.get("args") or [])] == before
    holds = fresh and agent != "claude-code" and _bare(server) == _bare(server_entry(agent, url, name))
    return command_line(*PROGRAMS[agent], name) if starts or holds or _elsewhere(agent, server, url, name) else None, ""


def _elsewhere(agent: str, server: object, url: str, name: str) -> bool:
    """Whether a server is one that knowr set up for another address."""
    if not isinstance(server, dict):
        return False
    address = server.get("serverUrl" if agent == "agy" else "url")
    if not isinstance(address, str) or not address.endswith("/mcp") or address == f"{url}/mcp":
        return False
    return _bare(server) == _bare(server_entry(agent, address.removesuffix("/mcp"), name))


def tools(agent: str, container: str, url: str, fresh: bool, text: str, path: str, name: str = NAME) -> tuple[str | None, str]:
    """What adds knowr's tools to an agent with these settings, or None if it has them, and what to say."""
    servers = _servers(agent, text, path)
    entry = server_entry(agent, url, name)
    command = old(agent, container, url, fresh, text, path, name)[0]
    if name in servers and not command:
        if _bare(servers[name]) == _bare(entry):
            return None, f"knowr's tools are in {path} already.\n"
        remove = command_line(*PROGRAMS[agent], name)
        return None, f"{path} has an MCP server named {name} that's set up another way, so it stays as it is. To replace it, run this first:\n\n  {remove}\n"
    first = f"To take out knowr's tools as they were set up before, this runs:\n\n  {command}\n\n" if command else ""
    if agent == "claude-code":
        added = add_command(entry, name)
        return added, f"{first}To add knowr's tools, this runs:\n\n  {added}\n"
    if command:
        return None, first + _adding(agent, entry, path, name)
    return in_file(agent, container, url, fresh, text, path, name)


def in_file(agent: str, container: str, url: str, fresh: bool, text: str, path: str, name: str = NAME) -> tuple[str | None, str]:
    """An agent's settings file with knowr's tools added, or None if it has them, and what to say."""
    if name in _servers(agent, text, path):
        if old(agent, container, url, fresh, text, path, name)[0]:
            raise SettingsError(f"{path} has an MCP server named {name} with another address or an older token; take it out, or use an empty folder")
        return tools(agent, container, url, fresh, text, path, name)
    say, entry = _adding(agent, server_entry(agent, url, name), path, name), server_entry(agent, url, name, PLACE)
    if agent == "codex":
        return _with_table(text, name, entry, path), say
    text = text if text.strip() else "{}\n"
    merged = _read(text, path)
    _merge(merged, ["mcpServers", name], entry)
    new = insert(text, ["mcpServers", name], entry)
    if json.loads(new) != merged:
        raise SettingsError(f"knowr can't tell where its tools go in {path}")
    return new, say


def _adding(agent: str, entry: dict, path: str, name: str) -> str:
    """What to say about a server that goes in a settings file."""
    token = "" if agent == "claude-code" else ", with a token of its own"
    shown = toml_table(name, entry) if agent == "codex" else layout({"mcpServers": {name: entry}}) + "\n"
    return f"To add knowr's tools, this goes in {path}{token}, and the rest of the file stays as it is:\n\n{shown}"


def _servers(agent: str, text: str, path: str) -> dict:
    """The MCP servers in an agent's settings."""
    return _fields(_read(text, path, toml=agent == "codex"), "mcp_servers" if agent == "codex" else "mcpServers", path)


def _bare(server: object) -> object:
    """A server without its token, and without what its agent adds to it on its own."""
    if not isinstance(server, dict):
        return server
    kept = {name: value for name, value in server.items() if name not in ("tools", "disabled", "enabled")}
    return {name: sorted(value) if name in ("headers", "http_headers") and isinstance(value, dict) else value for name, value in kept.items()}


def _with_table(text: str, name: str, entry: dict, path: str) -> str:
    """Codex's settings with knowr's table at their end."""
    table = toml_table(name, entry)
    new = f"{text.rstrip()}\n\n{table}" if text.strip() else table
    wanted = _read(text, path, toml=True)
    wanted.setdefault("mcp_servers", {})[name] = entry
    try:
        same = tomllib.loads(new) == wanted
    except tomllib.TOMLDecodeError:
        same = False
    if not same:
        raise SettingsError(f"knowr can't tell where its tools go in {path}")
    return new


def hooks(agent: str, container: str, url: str, fresh: bool, text: str, path: str, name: str = NAME) -> tuple[str | None, str]:
    """An agent's settings file with knowr's hooks added, or None if it has them, and what to say. Hooks that knowr set
    up to run in the container, for another address, or without their folder get the new command in place."""
    text = text if text.strip() else "{}\n"
    settings = _read(text, path)
    wanted = json.loads(hooks_config(agent, url))
    [command] = set(_commands(wanted))
    anywhere = re.compile(re.escape(command).replace(re.escape(url), ADDRESS.pattern).replace(re.escape(FOLDERS), f"(?:{re.escape(FOLDERS)})?"))
    before = {had for had in _commands(settings) if had == old_hook(agent, container) or had != command and anywhere.fullmatch(had)}
    replaced = [had for had in map(json.dumps, before) if had in text]
    for had in replaced:
        text = text.replace(had, json.dumps(command))
    settings = _read(text, path)
    found = _missing(agent, settings, wanted, path)
    if not found and not replaced:
        same = command in set(_commands(settings))
        return None, f"knowr's hooks are in {path} already{'' if same else ', set up another way, so they stay as they are'}.\n"
    merged, new = copy.deepcopy(settings), text
    for keys, value in found:
        _merge(merged, keys, value)
        new = insert(new, keys, value)
    if json.loads(new) != merged:
        raise SettingsError(f"knowr can't tell where its hooks go in {path}")
    say = f"To update knowr's hooks in {path}, this becomes their command:\n\n  {command}\n" if replaced else ""
    if found:
        shown: dict = {}
        for keys, value in found:
            _merge(shown, keys, value)
        say += f"{chr(10) if say else ''}To add knowr's hooks, this goes in {path}, and the rest of the file stays as it is:\n\n{layout(shown)}\n"
    return new, say


def _missing(agent: str, settings: dict, wanted: dict, path: str) -> list[tuple[list[str], object]]:
    """The hooks that the settings lack: where each goes, and what goes there. A list is added to at its end."""
    ours = re.compile(rf"\bknowr hook {agent}\b|/hook/{agent}\b")
    if agent == "agy":
        there = "knowr" in settings or any(ours.search(command) for command in _commands(settings))
        return [] if there else [([name], value) for name, value in wanted.items()]
    events = _fields(settings, "hooks", path)
    found = []
    for event, entries in wanted["hooks"].items():
        if not isinstance(events.get(event, []), list):
            raise SettingsError(f"hooks.{event} in {path} isn't a list")
        if not any(ours.search(command) for command in _commands(events.get(event))):
            found += [(["hooks", event], entries)]
    others = [([name], value) for name, value in wanted.items() if name != "hooks" and name not in settings]
    return others + found if found else []


def _read(text: str, path: str, *, toml: bool = False) -> dict:
    try:
        settings = tomllib.loads(text) if toml else json.loads(text if text.strip() else "{}")
    except (ValueError, RecursionError):
        raise SettingsError(f"{path} isn't valid {'TOML' if toml else 'JSON'}, so knowr can't tell what's in it") from None
    if not isinstance(settings, dict):
        raise SettingsError(f"{path} doesn't hold an object")
    return settings


def _fields(settings: dict, name: str, path: str) -> dict:
    value = settings.get(name, {})
    if not isinstance(value, dict):
        raise SettingsError(f"{name} in {path} isn't an object")
    return value


def _commands(value: object) -> Iterator[str]:
    """Every command in some hooks, however they're nested."""
    if isinstance(value, list):
        for item in value:
            yield from _commands(item)
    elif isinstance(value, dict):
        for name, item in value.items():
            if name in ("command", "bash") and isinstance(item, str):
                yield item
            else:
                yield from _commands(item)


def _merge(settings: dict, keys: list[str], value: object) -> None:
    for key in keys[:-1]:
        settings = settings.setdefault(key, {})
    if isinstance(value, list):
        settings.setdefault(keys[-1], []).extend(value)
    else:
        settings[keys[-1]] = value


def insert(text: str, keys: list[str], value: object) -> str:
    """JSON text with a value added where the keys lead, and every other character as it was. Keys that aren't there are
    added. If a list is there already, the value is a list of one item, which goes at its end."""
    at = _skip(text, 0)
    unit = _indent(text, at) or "  "
    keys = list(keys)
    while keys:
        found, _, _ = _inside(text, at)
        if keys[0] not in found:
            break
        at = found[keys.pop(0)]
    if keys:
        for key in reversed(keys[1:]):
            value = {key: value}
        lines = layout({keys[0]: value}).split("\n")[1:-1]
    else:
        lines = ["  " + line for line in layout(value[0]).split("\n")]
    found, last, close = _inside(text, at)
    start = text.rfind("\n", 0, at) + 1
    outer = text[start : _skip(text, start)]
    inner = _indent(text, at)
    if inner is None and found:
        body = _shift(lines, outer, unit)
        return f"{text[:last]}, {body.lstrip()}{text[last:]}"
    inner = outer + unit if inner is None else inner
    body = _shift(lines, inner, unit)
    if found:
        return f"{text[:last]},\n{body}{text[last:]}"
    return f"{text[: at + 1]}\n{body}\n{outer}{text[close:]}"


def _shift(lines: list[str], indent: str, unit: str) -> str:
    """Lines that layout indented by two spaces a level, from level one, indented as the file is."""
    moved = []
    for line in lines:
        bare = line.lstrip(" ")
        moved.append(indent + unit * ((len(line) - len(bare)) // 2 - 1) + bare)
    return "\n".join(moved)


def _indent(text: str, at: int) -> str | None:
    """The indent of what's in the object or list that opens at a place, or None if it starts on the same line."""
    before, line, indent = text[at + 1 : _skip(text, at + 1)].rpartition("\n")
    return indent if line and text[_skip(text, at + 1)] not in "]}" else None


def _inside(text: str, at: int) -> tuple[dict, int, int]:
    """What's in the object or list that opens at a place in valid JSON: where each value starts, by its key or number,
    where the last one ends, and where it closes."""
    decode = json.JSONDecoder().raw_decode
    keyed = text[at] == "{"
    found: dict = {}
    last = at + 1
    at = _skip(text, at + 1)
    while text[at] not in "]}":
        key: object = len(found)
        if keyed:
            key, at = decode(text, at)
            at = _skip(text, _skip(text, at) + 1)
        found[key] = at
        _, last = decode(text, at)
        at = _skip(text, last)
        at = _skip(text, at + 1) if text[at] == "," else at
    return found, last, at


def _skip(text: str, at: int) -> int:
    """The first place from here on that isn't space."""
    while at < len(text) and text[at] in SPACE:
        at += 1
    return at


def main() -> int:
    kind, agent, container, url, token, path, name = sys.argv[1:]
    try:
        result, say = {"old": old, "tools": tools, "file": in_file, "hooks": hooks}[kind](agent, container, url, token == "new", sys.stdin.buffer.read().decode("utf-8"), path, name)
    except UnicodeDecodeError:
        print(f"knowr: {path} isn't UTF-8 text", file=sys.stderr)
        return 1
    except SettingsError as error:
        print(f"knowr: {error}; knowr connect {agent} prints what to add by hand", file=sys.stderr)
        return 1
    if say:
        print(say, file=sys.stderr)
    sys.stdout.buffer.write((result or "").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
