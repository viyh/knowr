"""Changes to knowr's YAML files that keep everything else in them, comments included, as it was."""

import json
import os
import re
import tempfile
import threading
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

REMOVE = object()
"""In a change, takes the entry out."""
LOCK = threading.Lock()
"""Held while a file in the data folder is read, changed, and written."""
PLAIN = re.compile(r"[A-Za-z0-9/~](?:[A-Za-z0-9 _./~@+-]*[A-Za-z0-9_/])?|https?://[A-Za-z0-9._~/:@+-]*[A-Za-z0-9/]")

type Path_ = tuple[str | int, ...]


class EditError(Exception):
    """A file written in a way knowr can't change safely."""


def rewrite(text: str, changes: Sequence[tuple[Path_, Any]], comments: Mapping[str, str] | None = None) -> str:
    """The text with each path set to a value, or taken out with REMOVE. A mapping is compared with what's there, and
    only what differs changes. A new top-level entry goes at the end, under its comment if it has one."""
    wanted = _raw(text)
    for path, value in changes:
        value = value if value is REMOVE else _plain(value)
        for step, item in _steps(_get(wanted, path), value, path):
            text = _change(text, step, item, comments or {})
            _put(wanted, step, item)
    try:
        same = _raw(text) == wanted
    except yaml.YAMLError:
        same = False
    if not same:
        raise EditError("knowr can't change this file as it's written; change it by hand")
    return text


def write(path: Path, text: str, mode: int = 0o644) -> None:
    """Replaces a file in one step, once the new text is on disk."""
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=path.suffix)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def _raw(text: str) -> Any:
    """The text's data with every value as text."""
    found = yaml.load(text, Loader=yaml.BaseLoader)
    return {} if found in (None, "") else found


def _plain(value: Any) -> Any:
    """A value as _raw reads it."""
    if isinstance(value, dict):
        return {str(key): _plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_plain(item) for item in value]
    return "null" if value is None else str(value).lower() if isinstance(value, bool) else str(value)


def _get(data: Any, path: Path_) -> Any:
    for part in path:
        if isinstance(data, dict) and part in data or isinstance(data, list) and isinstance(part, int) and part < len(data):
            data = data[part]
        else:
            return REMOVE
    return data


def _put(data: Any, path: Path_, value: Any) -> None:
    for part, following in zip(path, path[1:]):
        if isinstance(data, dict) and not isinstance(data.get(part), (dict, list)):
            data[part] = [] if isinstance(following, int) else {}
        data = data[part]
    if value is REMOVE:
        del data[path[-1]]
    elif isinstance(data, list) and path[-1] == len(data):
        data.append(value)
    else:
        data[path[-1]] = value


def _steps(old: Any, new: Any, path: Path_) -> list[tuple[Path_, Any]]:
    """The smallest changes that turn old into new."""
    if old is new or old == new:
        return []
    if old is REMOVE or new is REMOVE or type(old) is not type(new) or not old or not new:
        return [(path, new)]
    if isinstance(old, dict):
        found = [step for key in old if key in new for step in _steps(old[key], new[key], (*path, key))]
        found += [((*path, key), new[key]) for key in new if key not in old]
        return found + [((*path, key), REMOVE) for key in old if key not in new]
    if isinstance(old, list) and all(isinstance(item, dict) for item in (*old, *new)):
        names = [item.get("name", item.get("id")) for item in new]
        gone = [index for index, item in enumerate(old) if item not in new and item.get("name", item.get("id")) not in names]
        kept = [item for index, item in enumerate(old) if index not in gone]
        if kept and len(new) >= len(kept):
            found = [((*path, index), REMOVE) for index in reversed(gone)]
            found += [step for index, item in enumerate(kept) for step in _steps(item, new[index], (*path, index))]
            return found + [((*path, index), new[index]) for index in range(len(kept), len(new))]
    return [(path, new)]


def _change(text: str, path: Path_, value: Any, comments: Mapping[str, str]) -> str:
    root = yaml.compose(text, Loader=yaml.BaseLoader)
    if root is None:
        value = _under(path, value)
        return f"{text.rstrip()}\n{_block(value, 0)}\n".lstrip("\n")
    if not isinstance(root, yaml.MappingNode) or root.flow_style and root.value:
        raise EditError("knowr can't change this file as it's written; change it by hand")
    chain: list[tuple[yaml.Node | None, yaml.Node]] = [(None, root)]
    for part in path:
        entry = _entry(chain[-1][1], part)
        if entry is None:
            break
        chain.append(entry)
    depth = len(chain) - 1
    if depth == len(path):
        return _remove(text, chain, path) if value is REMOVE else _replace(text, chain, value)
    return _add(text, chain, path[depth], _under(path[depth + 1 :], value), comments)


def _under(path: Path_, value: Any) -> Any:
    """The value inside the mappings and lists a path names."""
    for part in reversed(path):
        value = [value] if isinstance(part, int) else {part: value}
    return value


def _entry(node: yaml.Node, part: str | int) -> tuple[yaml.Node | None, yaml.Node] | None:
    """The key and value nodes of one entry of a mapping, or a list's item."""
    if isinstance(node, yaml.MappingNode):
        return next(((key, value) for key, value in node.value if key.value == part), None)
    if isinstance(node, yaml.SequenceNode) and isinstance(part, int) and part < len(node.value):
        return None, node.value[part]
    return None


def _replace(text: str, chain: list, value: Any) -> str:
    key, node = chain[-1]
    start, end = node.start_mark.index, _end(text, node)
    if not _nested(value):
        if key is not None and _in_block(node):
            start = _colon(text, key)
            return f"{text[:start]} {_inline(value)}{text[end:]}"
        return text[:start] + _inline(value) + text[end:]
    if chain[-2][1].flow_style:
        return text[:start] + _inline(value) + text[end:]
    if key is None:
        return text[:start] + _block(value, node.start_mark.column).lstrip() + text[end:]
    return f"{text[: _colon(text, key)]}\n{_block(value, key.start_mark.column + 2)}{text[end:]}"


def _add(text: str, chain: list, part: str | int, value: Any, comments: Mapping[str, str]) -> str:
    parent = chain[-1][1]
    item: Any = [value] if isinstance(part, int) else {part: value}
    if len(chain) == 1:
        note = f"{comments[part]}\n" if part in comments else ""
        if not parent.value:
            return f"{note}{_block(item, 0)}\n"
        return f"{text.rstrip()}\n{'\n' if note else ''}{note}{_block(item, 0)}\n"
    if not isinstance(parent, (yaml.MappingNode, yaml.SequenceNode)) or parent.flow_style or not parent.value:
        held = _raw(text[parent.start_mark.index : _end(text, parent)]) if parent.start_mark.index < parent.end_mark.index else {}
        both = [*held, value] if isinstance(part, int) else {**(held if isinstance(held, dict) else {}), part: value}
        if parent.value and isinstance(parent, (yaml.MappingNode, yaml.SequenceNode)):
            return text[: parent.start_mark.index] + _inline(both) + text[_end(text, parent) :]
        return _replace(text, chain, both)
    column = parent.value[0][0].start_mark.column if isinstance(parent, yaml.MappingNode) else parent.start_mark.column
    at = _line_end(text, _end(text, parent))
    return f"{text[:at]}\n{_block(item, column)}{text[at:]}"


def _remove(text: str, chain: list, path: Path_) -> str:
    parent, (key, node) = chain[-2][1], chain[-1]
    if parent.flow_style:
        held = _raw(text[parent.start_mark.index : _end(text, parent)])
        del held[path[-1]]
        return text[: parent.start_mark.index] + _inline(held) + text[_end(text, parent) :]
    first = key or node
    start = text.rfind("\n", 0, first.start_mark.index) + 1
    end = min(_line_end(text, _end(text, node)) + 1, len(text))
    before = text[start : first.start_mark.index]
    if len(parent.value) == 1:
        if len(chain) == 2:
            return text[:start] + text[end:]
        above = chain[-2][0]
        if above is None:
            raise EditError("knowr can't change this file as it's written; change it by hand")
        at = _colon(text, above)
        return f"{text[:at]} {'[]' if isinstance(parent, yaml.SequenceNode) else '{}'}{text[at:start]}{text[end:]}"
    if key is not None and before.strip():
        following = parent.value[1][0]
        return text[: key.start_mark.index] + text[following.start_mark.index :]
    return text[:start] + text[end:]


def _in_block(node: yaml.Node) -> bool:
    return not isinstance(node, yaml.ScalarNode) and not node.flow_style and bool(node.value)


def _end(text: str, node: yaml.Node) -> int:
    """Where a node's own text ends, before any comments or blank lines after it."""
    if _in_block(node):
        last = node.value[-1]
        return _end(text, last[1] if isinstance(node, yaml.MappingNode) else last)
    start = node.start_mark.index
    return start + len(text[start : node.end_mark.index].rstrip())


def _line_end(text: str, index: int) -> int:
    found = text.find("\n", index)
    return len(text) if found < 0 else found


def _colon(text: str, key: yaml.Node) -> int:
    """Just after the colon that follows a key."""
    return text.index(":", key.end_mark.index) + 1


def _nested(value: Any) -> bool:
    return isinstance(value, dict) and bool(value) or isinstance(value, list) and any(isinstance(item, dict) for item in value)


def _block(value: Any, indent: int) -> str:
    """A mapping, or a list of mappings, over several lines."""
    pad = " " * indent
    if isinstance(value, dict):
        return "\n".join(
            f"{pad}{_scalar(key)}:\n{_block(item, indent + 2)}" if _nested(item) else f"{pad}{_scalar(key)}: {_inline(item)}" for key, item in value.items()
        )
    return "\n".join(f"{pad}- {_block(item, indent + 2).lstrip()}" if _nested(item) else f"{pad}- {_inline(item)}" for item in value)


def _inline(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ", ".join(f"{_scalar(key)}: {_inline(item)}" for key, item in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(_inline(item) for item in value) + "]"
    return _scalar(value)


def _scalar(value: str) -> str:
    return value if PLAIN.fullmatch(value) else json.dumps(value, ensure_ascii=False)
