"""Loading knowr's YAML and JSON files: plain data only, checked against a schema.

YAML is read without implicit typing, so every scalar starts as a string. Each
file's schema then converts values to the types it declares, so `no`, `01:00`,
and `2026-12-12` stay strings unless the schema asks for something else.
"""

import copy
import json
import re
from collections.abc import Mapping
from functools import cache
from importlib.resources import files
from pathlib import Path
from typing import Any

import jsonschema
import yaml

NULLS = {"null", "~", ""}
TYPE_NAMES = {
    "integer": "a whole number",
    "number": "a number",
    "boolean": "true or false",
    "string": "text",
    "array": "a list",
    "object": "a mapping",
    "null": "nothing",
}

type KeyPath = tuple[str | int, ...]


class FileError(Exception):
    """A file that can't be read or doesn't match its schema."""

    def __init__(self, name: str, message: str, line: int | None = None, key: str | None = None):
        self.name = name
        self.message = message
        self.line = line
        self.key = key
        where = name + (f", line {line}" if line else "") + (f", {key}" if key else "")
        super().__init__(f"{where}: {message}")


def preset_names() -> tuple[str, ...]:
    """The names of the vacuum presets in the package, from presets/<name>.yaml."""
    return tuple(sorted(entry.name.removesuffix(".yaml") for entry in files("knowr").joinpath("presets").iterdir() if entry.name.endswith(".yaml")))


def preset_text(name: str) -> str:
    """A vacuum preset's YAML text."""
    return files("knowr").joinpath("presets", f"{name}.yaml").read_text(encoding="utf-8")


@cache
def schema(name: str) -> dict:
    """Returns one of knowr's JSON Schemas by name, such as "config"."""
    text = files("knowr").joinpath("schemas", f"{name}.schema.json").read_text()
    loaded = json.loads(text)
    jsonschema.Draft202012Validator.check_schema(loaded)
    return loaded


def load_yaml(path: Path, schema_name: str, name: str | None = None) -> Any:
    """Reads a YAML file and returns its data, converted and checked by the schema."""
    name = name or path.name
    return parse_yaml(_text(path, name), schema_name, name)


def _text(path: Path, name: str) -> str:
    """A file's text. One that isn't there raises FileNotFoundError."""
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise FileError(name, "not valid UTF-8 text") from None
    except FileNotFoundError:
        raise
    except OSError as error:
        raise FileError(name, f"can't be opened: {error.strerror}") from None


def parse_yaml(text: str, schema_name: str, name: str, first_line: int = 1) -> Any:
    """Parses YAML text; first_line is the line number of the text's first line in its file."""
    try:
        for token in yaml.scan(text, Loader=yaml.BaseLoader):
            if isinstance(token, (yaml.AnchorToken, yaml.AliasToken)):
                raise FileError(name, "anchors and aliases aren't allowed", token.start_mark.line + first_line)
            if isinstance(token, yaml.TagToken):
                raise FileError(name, "tags aren't allowed", token.start_mark.line + first_line)
        node = yaml.compose(text, Loader=yaml.BaseLoader)
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        problem = getattr(error, "problem", None) or str(error)
        line = mark.line + first_line if mark else None
        raise FileError(name, f"not valid YAML: {problem}", line) from None
    lines: dict[KeyPath, int] = {}
    data = {} if node is None else _build(node, name, (), lines, first_line)
    return _check(data, schema_name, name, lines)


def load_json(path: Path, schema_name: str, name: str | None = None) -> Any:
    """Reads a JSON file and returns its data, checked by the schema."""
    name = name or path.name
    try:
        data = json.loads(_text(path, name), object_pairs_hook=_unique_pairs)
    except json.JSONDecodeError as error:
        raise FileError(name, f"not valid JSON: {error.msg}", error.lineno) from None
    except _DuplicateKey as error:
        raise FileError(name, f"the key {error.key!r} appears more than once") from None
    return check(data, schema_name, name)


def check(data: Any, schema_name: str, name: str) -> Any:
    """Checks data that already has JSON types against a schema, and fills in defaults."""
    return _check(data, schema_name, name, {}, convert=False)


class _DuplicateKey(Exception):
    def __init__(self, key: str):
        self.key = key


def _unique_pairs(pairs: list[tuple[str, Any]]) -> dict:
    result = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(key)
        result[key] = value
    return result


def _build(node: yaml.Node, name: str, path: KeyPath, lines: dict, first_line: int) -> Any:
    """Turns a composed YAML node into plain data, recording each value's line."""
    lines[path] = node.start_mark.line + first_line
    if isinstance(node, yaml.ScalarNode):
        return node.value
    if isinstance(node, yaml.SequenceNode):
        return [_build(item, name, (*path, i), lines, first_line) for i, item in enumerate(node.value)]
    result: dict[str, Any] = {}
    for key_node, value_node in node.value:
        key_line = key_node.start_mark.line + first_line
        if not isinstance(key_node, yaml.ScalarNode):
            raise FileError(name, "keys must be plain text", key_line, _key(path))
        key = key_node.value
        if key in result:
            raise FileError(name, f"the key {key!r} appears more than once", key_line, _key(path))
        result[key] = _build(value_node, name, (*path, key), lines, first_line)
        lines[(*path, key, "\0key")] = key_line
    return result


def _check(data: Any, schema_name: str, name: str, lines: dict, convert: bool = True) -> Any:
    root = schema(schema_name)
    if convert:
        data = _convert(data, root, root)
    validator = jsonschema.Draft202012Validator(root, format_checker=jsonschema.Draft202012Validator.FORMAT_CHECKER)
    error = jsonschema.exceptions.best_match(_nearest(error) for error in validator.iter_errors(data))
    if error is not None:
        path = tuple(error.absolute_path)
        message, path = _describe(error, path)
        raise FileError(name, message, _line(lines, path), _key(path))
    return _defaults(data, root, root)


def _nearest(error: jsonschema.ValidationError) -> jsonschema.ValidationError:
    """For a value that fits none of several forms, the error in the one form whose fixed values it matches."""
    if error.validator != "anyOf":
        return error
    forms: dict[Any, list] = {}
    for inner in error.context:
        forms.setdefault(inner.schema_path[0], []).append(inner)
    near = [errors for errors in forms.values() if not any(inner.validator in ("const", "not") for inner in errors)]
    return jsonschema.exceptions.best_match(near[0]) if len(near) == 1 else error


def resolve(node: dict, root: dict) -> dict:
    """A schema node with its $ref followed."""
    while "$ref" in node:
        ref = node["$ref"]
        if not ref.startswith("#/"):
            raise ValueError(f"unsupported $ref {ref}")
        target = root
        for part in ref[2:].split("/"):
            target = target[part]
        node = {**target, **{k: v for k, v in node.items() if k != "$ref"}}
    return node


def _types(node: dict) -> set[str]:
    declared = node.get("type")
    if isinstance(declared, str):
        return {declared}
    if isinstance(declared, list):
        return set(declared)
    if "enum" in node or "const" in node:
        values = node.get("enum", [node.get("const")])
        return {_json_type(value) for value in values}
    return set()


def _json_type(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    return "object"


def _convert(value: Any, node: dict, root: dict) -> Any:
    """Converts strings to the types the schema declares, where they fit. A branch that only says which fields are
    required declares none."""
    node = resolve(node, root)
    for key in ("anyOf", "oneOf"):
        if key in node:
            for branch in node[key]:
                if branch.keys() == {"required"}:
                    continue
                converted = _convert(value, branch, root)
                if jsonschema.Draft202012Validator(resolve(branch, root) | {"$defs": root.get("$defs", {})}).is_valid(converted):
                    return converted
    types = _types(node)
    if isinstance(value, str):
        if "null" in types and value in NULLS:
            return None
        if "string" in types:
            return value
        if "integer" in types and re.fullmatch(r"[-+]?[0-9]+", value):
            return int(value)
        if "number" in types and re.fullmatch(r"[-+]?([0-9]+\.?[0-9]*|\.[0-9]+)([eE][-+]?[0-9]+)?", value):
            return float(value)
        if "boolean" in types and value in ("true", "false"):
            return value == "true"
        return value
    if isinstance(value, dict):
        properties = node.get("properties", {})
        extra = node.get("additionalProperties")
        return {
            key: _convert(item, properties[key], root)
            if key in properties
            else _convert(item, extra, root)
            if isinstance(extra, dict)
            else item
            for key, item in value.items()
        }
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_convert(item, node["items"], root) for item in value]
    return value


def _defaults(value: Any, node: dict, root: dict) -> Any:
    """Fills in defaults for missing keys, recursively."""
    node = resolve(node, root)
    if isinstance(value, dict):
        properties = node.get("properties", {})
        result = dict(value)
        for key, sub in properties.items():
            sub = resolve(sub, root)
            if key not in result and "default" in sub:
                result[key] = copy.deepcopy(sub["default"])
            if key in result:
                result[key] = _defaults(result[key], sub, root)
        return result
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        return [_defaults(item, node["items"], root) for item in value]
    return value


def _describe(error: jsonschema.ValidationError, path: KeyPath) -> tuple[str, KeyPath]:
    """Returns a readable message for a validation error, and the path it's about."""
    value = error.instance
    shown = _show(value)
    match error.validator:
        case "type":
            expected = error.validator_value
            expected = [expected] if isinstance(expected, str) else expected
            return f"expected {' or '.join(TYPE_NAMES.get(t, t) for t in expected)}, got {shown}", path
        case "enum":
            return f"expected one of {', '.join(map(str, error.validator_value))}; got {shown}", path
        case "const":
            return f"expected {error.validator_value!r}, got {shown}", path
        case "required":
            missing = [key for key in error.validator_value if key not in value]
            return f"missing {', '.join(missing)}", path
        case "additionalProperties":
            allowed = set(error.schema.get("properties", {}))
            extra = sorted(key for key in value if key not in allowed)
            return f"unknown key {extra[0]!r}", (*path, extra[0], "\0key")
        case "pattern":
            title = error.schema.get("title")
            return (f"expected {title}, got {shown}" if title else f"{shown} isn't in the expected format"), path
        case "maxItems":
            return f"at most {error.validator_value} items allowed, got {len(value)}", path
        case "maxLength":
            return f"at most {error.validator_value} characters allowed, got {len(value)}", path
        case "format":
            return f"{shown} isn't a valid {error.validator_value}", path
        case "minimum" | "maximum":
            word = "at least" if error.validator == "minimum" else "at most"
            return f"expected {word} {error.validator_value}, got {shown}", path
        case _:
            return error.message, path


def _show(value: Any) -> str:
    text = repr(value) if not isinstance(value, (dict, list)) else type(value).__name__
    return text if len(text) <= 60 else text[:57] + "..."


def _key(path: KeyPath) -> str | None:
    parts = [part for part in path if part != "\0key"]
    if not parts:
        return None
    text = ""
    for part in parts:
        text += f"[{part}]" if isinstance(part, int) else (f".{part}" if text else str(part))
    return text


def _line(lines: Mapping[KeyPath, int], path: KeyPath) -> int | None:
    while True:
        if path in lines:
            return lines[path]
        if not path:
            return None
        path = path[:-1]


def prompt(name: str) -> str:
    """What a model or an agent is told to do with a worksheet: distill, for turning sources into claims, or defrag."""
    return files("knowr").joinpath("prompts", f"{name}.md").read_text(encoding="utf-8")
