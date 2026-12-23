"""Loading knowr's own YAML and JSON files: plain data, typed by the schema, with useful errors."""

import pytest

from knowr.files import FileError, load_json, load_yaml, parse_yaml, schema
from knowr.instance import DEFAULT_CONFIG, DEFAULT_APPROVALS, DEFAULT_TOKENS

SHA = "0" * 64


def config(text: str) -> dict:
    return parse_yaml(text, "config", "config.yaml")


def error(text: str, schema_name: str = "config") -> FileError:
    with pytest.raises(FileError) as caught:
        parse_yaml(text, schema_name, f"{schema_name}.yaml")
    return caught.value


@pytest.mark.parametrize("name", ["config", "approvals", "tokens", "frontmatter", "envelope"])
def test_schemas_are_valid(name):
    assert schema(name)["$id"] == f"urn:knowr:schema:{name}:0"


def test_default_files_match_the_schema_defaults():
    assert config("version: 0\n") == config(DEFAULT_CONFIG) | {"description": ""}
    approvals = parse_yaml(DEFAULT_APPROVALS, "approvals", "approvals.yaml")
    assert parse_yaml("version: 0\n", "approvals", "approvals.yaml")["defaults"] == approvals["defaults"]
    assert approvals["rules"][2] == {"kind": ["procedure", "policy"], "stale_after": "365d"}
    assert parse_yaml("version: 0\n", "approvals", "approvals.yaml")["wait"] == approvals["wait"]
    assert parse_yaml(DEFAULT_TOKENS, "tokens", "tokens.yaml") == {"version": 0, "tokens": []}


def test_values_take_the_types_the_schema_declares():
    data = config("version: 0\nask:\n  default_budget: 500\n  include_unprocessed: false\n")
    assert data["version"] == 0
    assert data["ask"] == {"default_budget": 500, "include_unprocessed": False, "by_meaning": True}


@pytest.mark.parametrize("value", ["2026-12-12", "no", "01:00", "1e3", "null"])
def test_strings_stay_strings(value):
    assert config(f"version: 0\ndescription: {value}\n")["description"] == value


@pytest.mark.parametrize("value", ["no", "yes", "off", "False", "1"])
def test_only_true_and_false_are_booleans(value):
    problem = error(f"version: 0\nmap:\n  enabled: {value}\n")
    assert str(problem) == f"config.yaml, line 3, map.enabled: expected true or false, got {value!r}"


def test_nulls_are_read_where_the_schema_allows_them():
    text = f"version: 0\ntokens:\n  - name: laptop\n    sha256: {SHA}\n    spaces: [me]\n    scope: read\n    created: 2026-12-12T10:00:00Z\n    last_used: ~\n"
    token = parse_yaml(text, "tokens", "tokens.yaml")["tokens"][0]
    assert token["last_used"] is None
    assert token["created"] == "2026-12-12T10:00:00Z"


@pytest.mark.parametrize(
    "text, line",
    [
        ("version: !!python/object/apply:os.system [echo hi]\n", 1),
        ("version: 0\nask: !!map\n  default_budget: 500\n", 2),
        ("version: 0\ndescription: !custom hello\n", 2),
    ],
)
def test_tags_are_refused(text, line):
    problem = error(text)
    assert (problem.message, problem.line) == ("tags aren't allowed", line)


def test_anchors_and_aliases_are_refused():
    problem = error("version: 0\nask: &shared\n  default_budget: 500\nmap: *shared\n")
    assert (problem.message, problem.line) == ("anchors and aliases aren't allowed", 2)
    problem = error("version: 0\nmap:\n  <<: *shared\n")
    assert (problem.message, problem.line) == ("anchors and aliases aren't allowed", 3)


def test_duplicate_keys_are_refused():
    problem = error("version: 0\nask:\n  default_budget: 500\n  default_budget: 600\n")
    assert str(problem) == "config.yaml, line 4, ask: the key 'default_budget' appears more than once"


def test_unknown_keys_point_at_the_key():
    assert str(error("version: 0\nask:\n  budget: 500\n")) == "config.yaml, line 3, ask.budget: unknown key 'budget'"


def test_errors_name_the_file_line_and_key():
    assert str(error("version: 0\nask:\n  default_budget: 5\n")) == "config.yaml, line 3, ask.default_budget: expected at least 100, got 5"
    assert str(error("description: hi\n")) == "config.yaml, line 1: missing version"
    assert str(error("version: 1\n")) == "config.yaml, line 1, version: expected 0, got 1"
    assert str(error("version: 0\npages_root: notes\n")) == "config.yaml, line 2, pages_root: unknown key 'pages_root'"


def test_list_items_are_named_by_index():
    problem = error("version: 0\nrules:\n  - kind: status\n  - kind: status\n    action: sometimes\n", "approvals")
    assert str(problem) == "approvals.yaml, line 5, rules[1].action: expected one of auto, auto-if-additive, review; got 'sometimes'"


def test_patterns_are_explained_by_their_titles():
    problem = error("version: 0\ndefaults:\n  stale_after: 6 months\n", "approvals")
    assert str(problem) == "approvals.yaml, line 3, defaults.stale_after: expected a duration such as 30d, 12w, or 1y, got '6 months'"


def test_yaml_syntax_errors_have_a_line():
    problem = error("version: 0\nask:\n  default_budget: [1, 2\n")
    assert problem.message.startswith("not valid YAML")
    assert problem.line == 4


def test_a_list_where_a_mapping_belongs_is_an_error():
    assert str(error("- version: 0\n")) == "config.yaml, line 1: expected a mapping, got list"


def test_an_empty_file_is_an_empty_mapping():
    assert str(error("")) == "config.yaml: missing version"


def test_frontmatter_lines_count_from_its_place_in_the_page():
    with pytest.raises(FileError) as caught:
        parse_yaml("keywords: recipe\n", "frontmatter", "page.md frontmatter", first_line=2)
    assert caught.value.line == 2


def test_yaml_files_must_be_utf8(tmp_path):
    path = tmp_path / "config.yaml"
    path.write_bytes(b"version: 0\ndescription: caf\xe9\n")
    with pytest.raises(FileError, match="not valid UTF-8"):
        load_yaml(path, "config")


def test_json_duplicate_keys_are_refused(tmp_path):
    path = tmp_path / "envelope.json"
    path.write_text('{"schema": "knowr.envelope/0", "schema": "other"}')
    with pytest.raises(FileError, match="the key 'schema' appears more than once"):
        load_json(path, "envelope")


def test_json_syntax_errors_have_a_line(tmp_path):
    path = tmp_path / "envelope.json"
    path.write_text('{\n  "schema": "knowr.envelope/0"\n  "sha256": "x"\n}\n')
    with pytest.raises(FileError) as caught:
        load_json(path, "envelope")
    assert caught.value.line == 3
