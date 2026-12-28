"""What the Configuration page changes: the entries it names and nothing else, checked, confirmed, and committed."""

import re
from pathlib import Path

import pytest

from knowr import choice, files, settings, vacuum
from knowr.instance import Instance
from knowr.settings import SettingsError

MODELS = """\
version: 0
models:
  # Runs on this computer.
  small:
    adapter: openai
    url: http://host.docker.internal:1234/v1
    model: small-1
    settings:
      temperature: 0
  far:
    adapter: openai
    url: https://api.example/v1
    model: far-1
    api_key_file: far.key
    daily_limit: 50
  own:
    adapter: command
    command: [answer]
"""


@pytest.fixture
def instance(tmp_path):
    made = Instance(tmp_path / "data", tmp_path / "cache")
    made.init()
    return made


def save(instance, values, confirmed=False, versions=None):
    space = instance.space("me")
    versions = versions or {name: file["version"] for name, file in settings.show(instance, space)["files"].items()}
    return settings.save(instance, space, values, versions, confirmed)


def refused(status, call, *args, **options):
    with pytest.raises(SettingsError) as caught:
        call(*args, **options)
    assert caught.value.status == status
    return caught.value


def test_every_setting_shows_its_value_default_and_what_it_takes(instance):
    found = settings.show(instance, instance.space("me"))["settings"]
    assert tuple(found) == settings.SETTINGS
    assert found["config.ask.default_budget"] == {"value": 2000, "default": 2000, "type": "integer", "minimum": 100, "maximum": 100000}
    assert found["approvals.defaults.action"]["choices"] == ["auto", "auto-if-additive", "review"]
    assert found["approvals.personal_data.kinds.email"]["value"] is None and found["instance.timezone"]["value"] is None
    assert all(item["type"] in ("choice", "integer", "number", "boolean", "string", "array") for item in found.values())


def test_every_setting_in_the_schemas_is_on_the_page_or_kept_off_it():
    def leaves(node, root, path=""):
        node = files.resolve(node, root)
        if "properties" not in node:
            return [path]
        return [leaf for key, value in node["properties"].items() for leaf in leaves(value, root, f"{path}.{key}" if path else key)]

    every = {f"{name}.{leaf}" for name, file in settings.FILES.items() for leaf in leaves(files.schema(file.schema), files.schema(file.schema))}
    assert every - set(settings.SETTINGS) == {*(f"{name}.version" for name in settings.FILES), "instance.distill.model", "instance.distill.spaces", "instance.search.model"}
    assert set(settings.SETTINGS) <= every


def test_a_change_is_one_commit_that_keeps_the_rest_of_the_file(instance):
    space = instance.space("me")
    before = {name: (space.root / ".knowr" / f"{name}.yaml").read_text() for name in ("config", "approvals")}
    found = save(instance, {"config.ask.default_budget": 3000, "approvals.wait.removal": True, "approvals.rules": [{"kind": "status", "action": "review"}]})
    assert found["settings"]["config.ask.default_budget"]["value"] == 3000 and found["settings"]["approvals.wait.removal"]["value"] is True
    after = {name: (space.root / ".knowr" / f"{name}.yaml").read_text() for name in before}
    assert after["config"] == before["config"].replace("default_budget: 2000", "default_budget: 3000")
    assert "  removal: true\n" in after["approvals"] and after["approvals"].count("#") == before["approvals"].count("#")
    assert space.repo.run("log", "-1", "--format=%B").splitlines()[:3] == ["knowr: change settings", "", "config.yaml ask.default_budget: 2000 -> 3000"]
    assert space.repo.run("rev-list", "--count", "main").strip() == "2" and space.repo.run("status", "--porcelain") == ""


def test_a_file_that_isnt_there_yet_is_made(instance):
    save(instance, {"secrets.rules": [{"id": "acme.token", "name": "Acme token", "pattern": "acme_[a-z]{20}"}]})
    assert instance.space("me").secret_rules["rules"][0]["id"] == "acme.token"


def test_the_time_zone_changes_outside_the_space(instance):
    save(instance, {"instance.timezone": "Asia/Tokyo"})
    assert instance.settings()["timezone"] == "Asia/Tokyo" and "# The time zone" in instance.config_file.read_text()
    assert instance.space("me").repo.run("rev-list", "--count", "main").strip() == "1"
    save(instance, {"instance.timezone": None})
    assert "timezone" not in instance.settings()


def test_how_often_distilling_checks_keeps_the_chosen_model(instance):
    instance.config_file.write_text("version: 0\ndistill:\n  model: small\n")
    found = save(instance, {"instance.distill.interval": "5m", "instance.web_ui.sign_in_lasts": "12h"})["settings"]
    assert found["instance.distill.interval"]["default"] == "60s" and found["instance.web_ui.sign_in_lasts"]["default"] == "30d"
    assert instance.config_file.read_text() == "version: 0\ndistill:\n  model: small\n  interval: 5m\nweb_ui:\n  sign_in_lasts: 12h\n"
    assert choice.chosen(instance) == "small"


@pytest.mark.parametrize("values,message", [
    ({"config.ask.default_budget": 5}, "at least 100"),
    ({"config.ask.default_budget": None}, "needs a value"),
    ({"config.channels.mcp": "user"}, "expected one of"),
    ({"approvals.apply_after": "soon"}, "a wait such as"),
    ({"approvals.personal_data.allow": ["("]}, "isn't a regular expression"),
    ({"secrets.rules": [{"id": "x", "name": "x", "pattern": "("}]}, "compile"),
    ({"instance.timezone": "Nowhere/Town"}, "isn't a time zone"),
    ({"instance.distill.interval": "0s"}, "a time such as 30s"),
    ({"instance.web_ui.sign_in_lasts": "30m"}, "a time such as 12h"),
    ({"instance.logs.keep": "12h"}, "a time such as 90d"),
    ({"instance.distill": {"model": "x"}}, "no setting named"),
    ({"approvals.version": 1}, "no setting named"),
    ({}, "name a setting"),
])  # fmt: skip
def test_a_wrong_value_changes_nothing(instance, values, message):
    error = refused(400, save, instance, {"config.map.keywords": 3} | values if values else values, confirmed=True)
    assert message in str(error)
    assert instance.space("me").config["map"]["keywords"] == 8


@pytest.mark.parametrize("first,values,words", [
    ({"approvals.defaults.action": "review"}, {"approvals.defaults.action": "auto"}, "apply without you"),
    ({"approvals.wait.secret": True}, {"approvals.wait.secret": False}, "skipped as secrets no longer wait"),
    ({"approvals.personal_data.mode": "redact"}, {"approvals.personal_data.kinds.phone": "allow"}, "kept: phone numbers."),
    ({"approvals.personal_data.mode": "redact"}, {"approvals.personal_data.allow": [".*"]}, "no longer counts as personal data"),
    ({"config.tell.vacuum_action": "review"}, {"config.tell.vacuum_action": "rules"}, "vacuum collects no longer"),
    ({"config.channels.mcp": "imported"}, {"config.channels.mcp": "agent"}, "Sources from mcp are trusted more"),
    ({"approvals.rules": [{"kind": "policy", "action": "review"}]}, {"approvals.rules": []}, "changed or gone"),
    ({"approvals.rules": [{"kind": "policy", "action": "review"}]}, {"approvals.rules": [{"kind": "policy", "action": "review"}, {"kind": "policy", "action": "auto"}]}, "let through changes"),
    ({"approvals.rules": [{"kind": "policy", "action": "auto"}, {"kind": "policy", "action": "review"}]}, {"approvals.rules": [{"kind": "policy", "action": "review"}, {"kind": "policy", "action": "auto"}]}, "let through changes"),
    ({"instance.web_ui.sign_in_lasts": "12h"}, {"instance.web_ui.sign_in_lasts": "1d"}, "signed in longer"),
    ({"instance.logs.keep_debug": "3d"}, {"instance.logs.debug": True}, "every question, prompt, and answer for 3d"),
    ({"config.map.keywords": 3}, {"secrets.allow": ["x+"]}, "no longer kept out as a secret"),
    ({"config.map.keywords": 3}, {"approvals.instruction_files": ["user-instructions", "user-rules", "auto-memory", "team"]}, "team are treated as your own"),
])  # fmt: skip
def test_loosening_a_check_needs_confirming_and_tightening_doesnt(instance, first, values, words):
    save(instance, first)
    error = refused(409, save, instance, values)
    assert len(error.confirm) == 1 and words in error.confirm[0]
    found = save(instance, values, confirmed=True)["settings"]
    assert all(found[key]["value"] == value for key, value in values.items())


def test_a_file_changed_since_it_was_shown_is_refused(instance):
    space = instance.space("me")
    versions = {name: file["version"] for name, file in settings.show(instance, space)["files"].items()}
    save(instance, {"config.map.keywords": 3})
    assert "has changed since" in str(refused(409, save, instance, {"config.map.keywords": 4}, versions=versions))
    path = space.root / ".knowr" / "config.yaml"
    path.write_text(path.read_text().replace("keywords: 3", "keywords: 5"))
    assert "aren't committed" in str(refused(409, save, instance, {"config.map.keywords": 4}))
    assert "keywords: 5" in path.read_text()


# Models


@pytest.fixture
def modeled(instance):
    (instance.root / "models.yaml").write_text(MODELS)
    (instance.root / "far.key").write_text("k\n")
    (instance.root / "runner.key").write_text("k\n")
    return instance


def keep(instance, name, entry, confirmed=False):
    return settings.save_model(instance, name, entry, settings.show_models(instance)["version"], confirmed)


def test_models_show_as_written_without_keys(modeled):
    found = settings.show_models(modeled)
    assert [item["name"] for item in found["models"]] == ["built-in", "small", "far", "own"]
    assert found["keys"] == ["far.key"] and found["tools"] == ["claude-code"]
    assert [item["leaves"] for item in found["models"]] == [False, False, True, False]


def test_changing_a_model_keeps_the_rest_of_the_file(modeled):
    keep(modeled, "small", {"model": "small-2", "daily_limit": None, "settings": {"temperature": 0, "keep_alive": "10m"}})
    assert (modeled.root / "models.yaml").read_text() == MODELS.replace("small-1", "small-2").replace("temperature: 0\n", "temperature: 0\n      keep_alive: 10m\n")
    keep(modeled, "own", {"timeout": 30})
    assert files.load_yaml(modeled.root / "models.yaml", "models")["models"]["own"]["command"] == ["answer"]


def test_a_model_that_sends_text_away_needs_confirming(modeled):
    keep(modeled, "near", {"adapter": "openai", "url": "http://localhost:9/v1", "model": "n"})
    error = refused(409, keep, modeled, "cloud", {"adapter": "openai", "url": "http://api.example/v1", "model": "c", "api_key_file": "far.key"})
    assert [re.sub(r"\s+", " ", line) for line in error.confirm] == [
        "The text cloud distills may be sent remotely, to api.example.",
        "It goes to api.example without encryption.",
        "The key in far.key is sent to api.example.",
    ]
    assert "The key in far.key is sent to other.example." in refused(409, keep, modeled, "far", {"url": "https://other.example/v1"}).confirm
    assert "more requests" in refused(409, keep, modeled, "far", {"daily_limit": None}).confirm[0]
    assert refused(409, keep, modeled, "sonnet", {"adapter": "claude-code", "model": "s"}).confirm[0] == "The text sonnet distills may be sent remotely, by claude-code."
    keep(modeled, "far", {"daily_limit": 20})
    keep(modeled, "far", {"daily_limit": 90}, confirmed=True)


@pytest.mark.parametrize("name,entry,message", [
    ("new", {"adapter": "command", "command": ["rm"]}, "command can't be changed here"),
    ("new", {"adapter": "command"}, "only be added in models.yaml"),
    ("own", {"adapter": "openai", "url": "http://localhost:1/v1", "model": "x"}, "only be added in models.yaml"),
    ("small", {"adapter": "command"}, "only be added in models.yaml"),
    ("small", {"api_key_env": "SECRET"}, "api_key_env can't be changed here"),
    ("small", {"api_key_file": "tokens.yaml"}, "ends in .key"),
    ("small", {"api_key_file": "runner.key"}, "ends in .key"),
    ("small", {"api_key_file": "../far.key"}, "ends in .key"),
    ("small", {"api_key_file": "none.key"}, "ends in .key"),
    ("small", {"timeout": 0}, "at least 1"),
    ("Bad Name", {"adapter": "openai", "url": "http://localhost:1/v1", "model": "x"}, "Bad Name"),
])  # fmt: skip
def test_what_a_model_cant_be_changed_to(modeled, name, entry, message):
    assert message in str(refused(400, keep, modeled, name, entry, confirmed=True))
    assert (modeled.root / "models.yaml").read_text() == MODELS


def test_removing_a_model_but_not_the_one_that_distills(modeled):
    choice.use(modeled, "small")
    version = settings.show_models(modeled)["version"]
    assert "choose another one first" in str(refused(409, settings.remove_model, modeled, "small", version))
    refused(409, settings.remove_model, modeled, "far", "old")
    assert [item["name"] for item in settings.remove_model(modeled, "far", version)["models"]] == ["built-in", "small", "own"]


def test_the_first_model_makes_the_file(instance):
    keep(instance, "small", {"adapter": "openai", "url": "http://host.docker.internal:1/v1", "model": "s"})
    assert (instance.root / "models.yaml").read_text().startswith("version: 0\nmodels:\n  small:\n")


# The vacuum


def collect(instance, **wanted):
    find = finds(instance)
    return settings.save_vacuum(instance, wanted, settings.show_vacuum(instance, find)["version"], find)


def finds(instance):
    """The space that vacuum.yaml names, or me if it names none, as the service finds it."""
    return lambda which: instance.space(which or "me") if (which or "me") in {*instance.spaces(), *instance.space_names()} else None


def test_the_vacuums_folders_and_times(instance):
    assert settings.show_vacuum(instance, finds(instance))["folders"] == [] and settings.vacuum_text(instance) == {"text": None, "version": settings.vacuum_version(instance)}
    collect(instance, folders=[{"name": "notes", "path": "~/notes", "include": ["*.md"]}])
    path = instance.root / "vacuum.yaml"
    path.write_text(path.read_text().replace("  - name", "  # Mine.\n  - name"))
    found = collect(instance, folders=[{"name": "notes", "path": "~/notes", "include": ["**/*.md"]}, {"name": "codex", "preset": "codex", "enable": ["rollout_summaries"]}], watch={"interval": "2m"})
    assert "# Mine." in path.read_text() and found["watch"] == {"interval": "2m"} and len(found["folders"]) == 2
    assert settings.vacuum_version(instance) == found["version"]
    collect(instance, folders=[])
    assert not path.exists()


def test_the_vacuums_space_is_kept_by_its_id_and_shown_by_its_name(instance):
    path, me, folders = instance.root / "vacuum.yaml", instance.space("me"), [{"name": "codex", "preset": "codex"}]
    assert collect(instance, folders=folders)["space"] == "me" and "space" not in path.read_text()
    assert collect(instance, space="me")["space"] == "me" and f"space: {me.id}\n" in path.read_text()
    for before, unnamed, after in (("me", False, me.id), ("work", False, "work"), (None, False, None), (None, True, me.id), ("work", True, "work")):
        for name in ("vacuum.yaml", "collected.yaml"):
            (instance.root / name).write_text("# Mine.\nversion: 0\n" + (f"space: {before}\n" if before else "") + "folders: [{name: codex, preset: codex}]\n")
        settings.vacuum_by_id(instance, me, unnamed)
        for name in ("vacuum.yaml", "collected.yaml"):
            text = (instance.root / name).read_text()
            assert vacuum.parse_folders(text).space == after and text.startswith("# Mine.\n")


def test_a_list_that_cant_be_used_can_be_saved_over(instance):
    path = instance.root / "vacuum.yaml"
    path.write_text("version: 0\nfolders:\n  - {name: notes, preset: nothing-has-this-name}\n")
    with pytest.raises(vacuum.VacuumError):
        vacuum.parse_folders(path.read_text())
    collect(instance, folders=[{"name": "notes", "path": "~/notes", "include": ["*.md"]}])
    assert [folder.name for folder in vacuum.parse_folders(path.read_text()).folders] == ["notes"]


def test_the_spaces_of_a_folders_files_keep_their_order_and_follow_a_rename(instance):
    kiln, shed = (instance.create_space(name, "Pots.") for name in ("kiln-app", "shed"))
    path = instance.root / "vacuum.yaml"

    def given(*names: str) -> list[str]:
        """Saves which spaces the files go to, and returns them as they're written."""
        spaces = {name: ["AGENTS.md"] if name == names[0] else ["**"] for name in names}
        shown = collect(instance, folders=[{"name": "codex", "preset": "codex", **({"spaces": spaces} if spaces else {})}])["folders"][0].get("spaces", {})
        assert list(shown) == list(names) and shown == spaces
        return [space for space, _ in vacuum.parse_folders(path.read_text()).folders[0].spaces]

    assert given("kiln-app", "shed") == [kiln.id, shed.id]
    assert given("shed", "kiln-app") == [shed.id, kiln.id]
    collect(instance, watch={"interval": "2m"})
    assert [space for space, _ in vacuum.parse_folders(path.read_text()).folders[0].spaces] == [shed.id, kiln.id]
    assert given() == []
    text = "# Mine.\nversion: 0\nfolders:\n  - name: codex\n    preset: codex\n    spaces:\n      shed: [AGENTS.md]\n      kiln-app: ['**']\n"
    path.write_text(text)
    settings.vacuum_by_id(instance, shed)
    assert path.read_text().startswith("# Mine.\n") and vacuum.parse_folders(path.read_text()).folders[0].spaces == ((shed.id, ("AGENTS.md",)), ("kiln-app", ("**",)))


@pytest.mark.parametrize("wanted,message", [
    ({"folders": [{"name": "a", "preset": "codex", "spaces": {"gone": ["*"]}}]}, "no space named 'gone'"),
    ({"folders": [{"name": "a", "preset": "codex", "spaces": {"user": ["*"]}}]}, "you have no space of your own yet"),
    ({"folders": [{"name": "a", "preset": "nope"}]}, "no preset named"),
    ({"folders": [{"name": "a", "preset": "codex"}, {"name": "a", "preset": "agy"}]}, "two folders"),
    ({"folders": [{"name": "a", "path": "~/x"}]}, "needs include"),
    ({"folders": [{"name": "a", "path": "x", "include": ["*"]}]}, "a folder on the host"),
    ({"folders": [{"name": "a", "preset": "codex"}], "space": "gone"}, "no space named"),
    ({"folders": [{"name": "a", "preset": "codex"}], "watch": {"interval": "0s"}}, "more than 0"),
])  # fmt: skip
def test_folders_the_vacuum_couldnt_use_are_refused(instance, wanted, message):
    assert message in str(refused(400, collect, instance, **wanted))
    assert not (instance.root / "vacuum.yaml").exists()


def test_a_folders_mark_changes_with_what_it_needs_mounted():
    def mark(text):
        return vacuum.mounted(vacuum.parse_folders(f"version: 0\nfolders:\n  - {text}\n").folders)

    plain = mark("{name: a, path: ~/x, include: ['*.md']}")
    assert plain == mark("{name: a, path: ~/x, include: ['*.txt']}") != mark("{name: a, path: ~/y, include: ['*.md']}")
    assert mark("{name: c, preset: codex}") != mark("{name: c, preset: codex, enable: [rollout_summaries]}")
