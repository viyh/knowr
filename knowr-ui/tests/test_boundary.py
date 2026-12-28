"""The web UI uses only knowr's API, never its code, so it can move to its own repo."""

import ast
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "src" / "knowr_ui" / "static"


def test_it_imports_no_core():
    for path in (ROOT / "src").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            names = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            assert not {name.partition(".")[0] for name in names} & {"knowr", "knowr_mcp"}, path


def test_it_declares_no_core_dependency():
    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    assert not {re.split(r"[<>=!~;\[ ]", item, maxsplit=1)[0].lower() for item in dependencies} & {"knowr", "knowr-mcp"}


def test_the_page_loads_only_files_it_ships():
    page = (STATIC / "index.html").read_text()
    wanted = set(re.findall(r'(?:src|href)="/static/([^"]+)"', page))
    for script in STATIC.glob("*.js"):
        text = script.read_text()
        wanted |= set(re.findall(r'from "\./([^"]+)"', text)) | set(re.findall(r'"/static/([^"]+)"', text))
    assert wanted and all((STATIC / name).is_file() for name in wanted)
    assert not re.findall(r'(?:src|href)="(?!/static/)', page)


def test_every_explanation_a_view_asks_for_exists():
    terms = set(re.findall(r"^  (\w+): \[", (STATIC / "help.js").read_text(), re.MULTILINE))
    asked = {term for script in STATIC.glob("*.js") for term in re.findall(r'\binfo\("(\w+)"\)', script.read_text())}
    assert asked and asked <= terms and {"policy", "procedure", "status", "reference"} <= terms


def test_scripts_never_build_the_page_from_html_text():
    for script in STATIC.glob("*.js"):
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|\beval\b|new Function", script.read_text()), script.name


def test_scripts_import_what_they_use_and_declare_each_name_once():
    declared = {script.name: re.findall(r"^(export )?(?:async )?(?:const|let|class|function\*?) (\w+)", script.read_text(), re.MULTILINE) for script in STATIC.glob("*.js")}
    offered = {name: {word for exported, word in words if exported} for name, words in declared.items()}
    for script in STATIC.glob("*.js"):
        names = [word for _, word in declared[script.name]]
        for wanted, source in re.findall(r'^import \{ ([^}]+) \} from "\./([^"]+)"', script.read_text(), re.MULTILINE):
            assert set(wanted.split(", ")) <= offered[source], (script.name, source)
            names += wanted.split(", ")
        assert len(names) == len(set(names)), (script.name, {name for name in names if names.count(name) > 1})
        called = set(re.findall(r"(?<![\w.$])(\w+)\(", script.read_text()))
        assert called & offered["dom.js"] <= set(names), script.name


def test_the_configuration_page_shows_every_setting():
    shown = re.findall(r'^      \["((?:config|approvals|secrets|instance)\.[\w.]+)", ', (STATIC / "configure.js").read_text(), re.MULTILINE)
    source = (ROOT.parent / "src" / "knowr" / "settings.py").read_text()
    names = {node.targets[0].id: node.value for node in ast.parse(source).body if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)}
    held = {f"{name.value}.{key.value}" for name, file in zip(names["FILES"].keys, names["FILES"].values) for item in (*file.args, *(word.value for word in file.keywords)) if isinstance(item, ast.Tuple) for key in item.elts}
    assert len(shown) == len(set(shown)) and set(shown) == held


def test_the_activity_page_has_words_for_every_action():
    script = (STATIC / "activity.js").read_text()
    schema = json.loads((ROOT.parent / "src" / "knowr" / "schemas" / "access.schema.json").read_text())["properties"]
    types = dict(re.findall(r'^  (\w+): \{\n(.*?)^  \},', script[script.index("const TYPES = {") : script.index("const ACTIONS =")], re.MULTILINE | re.DOTALL))
    actions = [name for body in types.values() for name in re.findall(r'^    "?([\w-]+)"?: \[', body, re.MULTILINE)]
    assert sorted(types) == sorted(schema["type"]["enum"]) and sorted(actions) == sorted(schema["action"]["enum"])
    assert set(re.findall(r'\["(?:trigger|outcome|type)", "(\w+)"\]', script)) <= {value for name in ("trigger", "outcome", "type") for value in schema[name]["enum"]}


def test_the_activity_page_shows_every_field_by_its_name_in_the_log():
    script = (STATIC / "activity.js").read_text()
    schema = json.loads((ROOT.parent / "src" / "knowr" / "schemas" / "access.schema.json").read_text())["properties"]
    tables = [re.search(rf"^const {table} = \{{\n(.*?)^\}};", script, re.MULTILINE | re.DOTALL)[1] for table in ("GROUPS", "PARTS")]
    shown = {name for table in tables for name in re.findall(r"^ {2,4}([a-z]\w*): ", table, re.MULTILINE)}
    assert schema.keys() - shown == {"version"}


def test_every_icon_a_script_asks_for_is_drawn():
    drawn = set(re.findall(r'^  "?([\w-]+)"?: "M', (STATIC / "dom.js").read_text(), re.MULTILINE))
    asked = {name for script in STATIC.glob("*.js") for name in re.findall(r'\bicon\("([\w-]+)"\)', script.read_text())}
    actions = (STATIC / "activity.js").read_text().partition("const TYPES = {")[2].partition("const ACTIONS =")[0]
    asked |= set(re.findall(r'^    "?[\w-]+"?: \["([\w-]+)"', actions, re.MULTILINE))
    assert asked and asked <= drawn
