"""What `knowr connect AGENT --apply` changes in an agent's own settings. The host script gives this a settings file on
standard input, in a container with no network:

    python -m knowr.agent_settings tools|hooks AGENT CONTAINER PATH <FILE

It says on standard error what it would change in the file at PATH, and never shows what else is in it. On standard
output it prints the command that adds knowr's tools, or the whole file with knowr's hooks added. Nothing there means
that nothing needs to change."""

import copy
import json
import re
import sys
import tomllib
from collections.abc import Iterator

from knowr.connect import ADD, adapter, command_line, hooks_config, layout

SPACE = " \t\r\n"
SERVERS = {"claude-code": "mcpServers", "codex": "mcp_servers", "agy": "mcpServers", "copilot": "mcpServers"}
"""Where each agent's settings list its MCP servers."""


class SettingsError(Exception):
    """A settings file that knowr can't safely add to."""


def tools(agent: str, container: str, text: str, path: str) -> tuple[str | None, str]:
    """The command that adds knowr's tools to an agent with these settings, or None if it has them, and what to say."""
    servers = _fields(_read(text, path, toml=agent == "codex"), SERVERS[agent], path)
    server = servers.get("knowr")
    wanted = adapter(container)
    if server is None:
        command = command_line(*ADD[agent], *wanted)
        return command, f"To add knowr's tools, this runs:\n\n  {command}\n"
    if isinstance(server, dict) and [server.get("command"), *(server.get("args") or [])] == wanted:
        return None, f"knowr's tools are in {path} already.\n"
    remove = command_line(*("remove" if word == "add" else word for word in ADD[agent][:-1]))
    return None, f"{path} has an MCP server named knowr that's set up another way, so it stays as it is. To replace it, run this first:\n\n  {remove}\n"


def hooks(agent: str, container: str, text: str, path: str) -> tuple[str | None, str]:
    """An agent's settings file with knowr's hooks added, or None if it has them, and what to say."""
    text = text if text.strip() else "{}\n"
    settings = _read(text, path)
    wanted = json.loads(hooks_config(agent, container))
    found = _missing(agent, settings, wanted, path)
    if not found:
        same = all(command in set(_commands(settings)) for command in _commands(wanted))
        return None, f"knowr's hooks are in {path} already{'' if same else ', set up another way, so they stay as they are'}.\n"
    merged, new = copy.deepcopy(settings), text
    for keys, value in found:
        _merge(merged, keys, value)
        new = insert(new, keys, value)
    if json.loads(new) != merged:
        raise SettingsError(f"knowr can't tell where its hooks go in {path}")
    shown: dict = {}
    for keys, value in found:
        _merge(shown, keys, value)
    return new, f"To add knowr's hooks, this goes in {path}, and the rest of the file stays as it is:\n\n{layout(shown)}\n"


def _missing(agent: str, settings: dict, wanted: dict, path: str) -> list[tuple[list[str], object]]:
    """The hooks that the settings lack: where each goes, and what goes there. A list is added to at its end."""
    ours = re.compile(rf"\bknowr hook {agent}\b")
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
    kind, agent, container, path = sys.argv[1:]
    try:
        result, say = {"tools": tools, "hooks": hooks}[kind](agent, container, sys.stdin.buffer.read().decode("utf-8"), path)
    except UnicodeDecodeError:
        print(f"knowr: {path} isn't UTF-8 text", file=sys.stderr)
        return 1
    except SettingsError as error:
        print(f"knowr: {error}; knowr connect {agent} prints what to add by hand", file=sys.stderr)
        return 1
    print(say, file=sys.stderr)
    sys.stdout.buffer.write((result or "").encode("utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
