"""Changes to YAML files that keep the rest of the file as it was."""

import pytest

from knowr.edit import REMOVE, EditError, rewrite

TEXT = """\
# About this file.
version: 0

ask:
  # The size.
  budget: 2000  # tokens
  deep: {a: 1, b: [x, y]}

list: [one, two]
empty: {}

# The folders.
folders:
  # Notes first.
  - name: notes
    path: ~/notes
    include: ["*.md"]
  - name: code   # second
    path: ~/code

models:
  small:
    url: http://host:1/v1
    model: small-1
  # The large one.
  large:
    model: large-1
    settings:
      heat: 0
"""


@pytest.mark.parametrize("path,value,old,new", [
    (("ask", "budget"), 300, "budget: 2000  # tokens", "budget: 300  # tokens"),
    (("ask", "deep", "a"), REMOVE, "{a: 1, b: [x, y]}", "{b: [x, y]}"),
    (("ask", "deep", "c"), True, "{a: 1, b: [x, y]}", "{a: 1, b: [x, y], c: true}"),
    (("ask", "note"), "a: b # c", "b: [x, y]}\n", 'b: [x, y]}\n  note: "a: b # c"\n'),
    (("list",), ["it's", "a, b"], "[one, two]", '["it\'s", "a, b"]'),
    (("empty", "k"), "v", "empty: {}", "empty:\n  k: v"),
    (("empty",), [{"kind": "x", "path": ["a", "b"]}, {"kind": "y"}], "empty: {}", "empty:\n  - kind: x\n    path: [a, b]\n  - kind: y"),
    (("folders", 0, "path"), "/new place", "path: ~/notes", "path: /new place"),
    (("folders", 1), REMOVE, "  - name: code   # second\n    path: ~/code\n", ""),
    (("folders", 0, "name"), REMOVE, "- name: notes\n    path", "- path"),
    (("folders", 2), {"name": "new", "enable": ["x"]}, "path: ~/code\n", "path: ~/code\n  - name: new\n    enable: [x]\n"),
    (("models", "small"), REMOVE, "  small:\n    url: http://host:1/v1\n    model: small-1\n", ""),
    (("models", "large", "settings"), {"heat": 1, "keep": "10m"}, "heat: 0\n", "heat: 1\n      keep: 10m\n"),
    (("models", "large", "settings"), REMOVE, "    settings:\n      heat: 0\n", ""),
    (("models", "large", "settings", "heat"), REMOVE, "settings:\n      heat: 0\n", "settings: {}\n"),
    (("models", "third"), {"url": "http://h:2/v1", "settings": {"a": None}}, "heat: 0\n", "heat: 0\n  third:\n    url: http://h:2/v1\n    settings:\n      a: null\n"),
    (("fresh", "key"), "v", "heat: 0\n", "heat: 0\n\n# Why.\nfresh:\n  key: v\n"),
    (("version",), 0, "version: 0", "version: 0"),
])  # fmt: skip
def test_only_the_named_entry_changes(path, value, old, new):
    assert TEXT.count(old) >= 1
    index = TEXT.rindex(old) if path[0] == "fresh" else TEXT.index(old)
    assert rewrite(TEXT, [(path, value)], {"fresh": "# Why."}) == TEXT[:index] + new + TEXT[index + len(old) :]


def test_a_list_of_mappings_changes_item_by_item():
    folders = [{"name": "notes", "path": "~/other", "include": ["*.md"]}, {"name": "code", "path": "~/code"}]
    assert rewrite(TEXT, [(("folders",), folders)]) == TEXT.replace("~/notes", "~/other")
    assert rewrite(TEXT, [(("folders",), folders[1:])]).count("name:") == 1


def test_items_are_removed_changed_and_added_together():
    folders = [{"name": "code", "path": "~/src"}, {"name": "third", "path": "~/3"}]
    changed = rewrite(TEXT, [(("folders",), folders)])
    assert "  - name: code   # second\n    path: ~/src\n  - name: third\n    path: ~/3\n" in changed and "notes" not in changed


def test_an_empty_file_takes_a_new_entry():
    assert rewrite("", [(("a", "b"), 1)]) == "a:\n  b: 1\n"
    assert rewrite("version: 0\n", [(("a",), "x")]) == "version: 0\na: x\n"
    assert rewrite("version: 0\nmodels: {}\n", [(("models", "m"), {"model": "x"})]) == "version: 0\nmodels:\n  m:\n    model: x\n"
    assert rewrite("version: 0\nmodels:\n", [(("models", "m"), {"model": "x"})]) == "version: 0\nmodels:\n  m:\n    model: x\n"


@pytest.mark.parametrize("text", ["{version: 0}\n", "- a\n", "a: &x 1\nb: *x\n"])
def test_a_file_it_cant_change_safely_is_refused(text):
    with pytest.raises((EditError, TypeError, KeyError)):
        rewrite(text, [(("a", "b", "c"), 1)])
