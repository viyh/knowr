"""Members: the people tokens belong to, and their priority in disputes, kept in /data/members.yaml."""

import re
from collections.abc import Iterable, Mapping
from pathlib import Path

import yaml

from knowr import edit, files

LOCAL = "local"
MEMBER = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
HEADER = "# Members and their priority in disputes. A member who isn't listed has priority 0.\n"


class MemberError(Exception):
    """A member name or priority knowr can't use."""


def member(token: str | None) -> str:
    """The member a source belongs to: its token's name up to the first dot, as alice in alice.claude-code. A token
    with no dot, such as claude-code, and source with no token belong to the instance's owner, local."""
    return token.split(".", 1)[0] if token and "." in token else LOCAL


def load(path: Path) -> dict[str, int]:
    """Each listed member's priority; none when the file doesn't exist."""
    if not path.is_file():
        return {}
    data = files.load_yaml(path, "members")
    return {name: entry["priority"] for name, entry in (data.get("members") or {}).items()}


def priority(table: Mapping[str, int], tokens: Iterable[str | None]) -> int:
    """The highest priority among the members of these tokens; 0 when there are none."""
    return max((table.get(member(token), 0) for token in tokens), default=0)


def set_priority(path: Path, name: str, value: int | None) -> None:
    """Sets a member's priority, or with None removes them from the file. The file is replaced in one step."""
    if not MEMBER.fullmatch(name):
        raise MemberError(f"{name!r} isn't a member name: lowercase letters, digits, and dashes")
    if value is not None and not -1000 <= value <= 1000:
        raise MemberError("the priority must be from -1000 to 1000")
    with edit.LOCK:
        table = load(path)
        if value is None:
            if name not in table:
                raise MemberError(f"member {name!r} isn't listed")
            del table[name]
        else:
            table[name] = value
        text = HEADER + yaml.safe_dump({"version": 0, "members": {key: {"priority": table[key]} for key in sorted(table)}}, sort_keys=False)
        files.parse_yaml(text, "members", path.name)
        edit.write(path, text)
