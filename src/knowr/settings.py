"""What the web UI's Configuration page shows and changes: knowr's own settings, a space's, the models, and the folders
the vacuum collects from. The files stay the source of truth: each change edits only the entries that differ, must pass
the file's schema, and is refused when the file has changed since it was shown. Changes to a space's settings are
committed on its main branch."""

import copy
import hashlib
import re
import urllib.parse
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from knowr import changes, choice, edit, files, models, searching, secrets, sharing, vacuum
from knowr.git import GitError
from knowr.instance import RESERVED, Instance, Space, SpaceError, check_timezone, seconds
from knowr.review import ReviewError, fast_forward

VACUUM = "vacuum.yaml"
COLLECTED = "collected.yaml"
"""vacuum.yaml as it was when knowr last checked what it collects."""
KEY_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,80}\.key")
EMPTY = "version: 0\n"


class SettingsError(Exception):
    """A change that's refused, with its HTTP status and, when a person can confirm it, what it would do."""

    def __init__(self, status: int, message: str, confirm: list[str] | None = None):
        self.status = status
        self.confirm = confirm
        super().__init__(message)


@dataclass(frozen=True)
class File:
    """One settings file: its schema, where it is under the data folder or the space, and what it can change."""

    schema: str
    path: str
    keys: tuple[str, ...]
    space: bool = True


FILES = {
    "instance": File("instance", "config.yaml", ("timezone", "distill.interval", "search.enabled", "sharing.mode", "web_ui.sign_in_lasts", "cli.sign_in_lasts", "logs.keep", "logs.debug", "logs.keep_debug"), space=False),
    "config": File(
        "config",
        ".knowr/config.yaml",
        (
            "description", "ask.default_budget", "ask.include_queued", "map.enabled", "map.keywords", "map.summary",
            "tell.worksheet_budget", "tell.max_operations", "tell.max_submissions", "tell.max_claim_length",
            "tell.vacuum_action", "tell.uncollected", "tell.deleted", "lint.old_after",
            "check.enabled", "check.limit", "check.similar", "check.same_page",
            "defrag.enabled", "defrag.interval", "defrag.limit", "defrag.similar", "defrag.page_size",
            "channels.ui", "channels.mcp", "channels.api", "channels.cli", "channels.vacuum", "channels.lint", "channels.share",
        ),
    ),
    "approvals": File(
        "approvals",
        ".knowr/approvals.yaml",
        (
            "defaults.action", "defaults.stale_after", "wait.conflict", "wait.stronger_claim", "wait.removal", "wait.late_fact",
            "wait.instruction", "wait.secret", "wait.left_out", "wait.truncated", "wait.share", "wait.merge", "wait.project_rules", "apply_after", "disputes.lead",
            "disputes.settle_after", "disputes.lower_priority", "late_facts", "undated_since", "instruction_files", "user_files", "personal_data.mode",
            "personal_data.kinds.email", "personal_data.kinds.phone", "personal_data.kinds.ip", "personal_data.kinds.home_path",
            "personal_data.kinds.local_name", "personal_data.allow", "rules",
        ),
    ),
    "secrets": File("secrets", ".knowr/secrets.yaml", ("rules", "allow")),
}  # fmt: skip
SETTINGS = tuple(f"{name}.{key}" for name, file in FILES.items() for key in file.keys)
"""Every setting the page can change, as its file's name here and its path in the file."""
OPTIONAL = {"instance.timezone"} | {name for name in SETTINGS if ".kinds." in name}
"""Settings that can be left unset."""

ACTIONS = ("review", "auto-if-additive", "auto")
PERSONAL = ("redact", "approve", "allow")
TRUST = ("imported", "agent", "user")


# Settings


def show(instance: Instance, space: Space) -> dict:
    """Every setting with its value, default, and what it takes, and each file's version."""
    found: dict[str, dict] = {}
    shown = {}
    for name, file in FILES.items():
        text = _text(instance, space, file)
        data = files.parse_yaml(text, file.schema, file.path)
        shown[name] = {"path": _where(space, file), "version": _version(text)}
        for key in file.keys:
            node, default = _described(file.schema, key)
            found[f"{name}.{key}"] = {"value": _value(data, key), "default": default, **node}
    return {"settings": found, "files": shown}


def save(instance: Instance, space: Space, values: dict[str, Any], versions: dict[str, str], confirmed: bool, more: Sequence[str] = ()) -> dict:
    """Changes settings, all of them or none, and returns what show does. more has what else a person has to confirm."""
    unknown = sorted(set(values) - set(SETTINGS))
    if unknown:
        raise SettingsError(400, f"there's no setting named {unknown[0]!r} to change here")
    if not values:
        raise SettingsError(400, "name a setting to change")
    with space.repo.write_lock(), edit.LOCK:
        texts, warnings, notes = {}, [*more], []
        for name in dict.fromkeys(key.partition(".")[0] for key in values):
            file = FILES[name]
            text = _text(instance, space, file)
            _current(text, versions.get(name), _where(space, file))
            before = files.parse_yaml(text, file.schema, file.path)
            steps = []
            for full, value in values.items():
                key = full.partition(".")[2]
                if full.partition(".")[0] != name or value == _value(before, key):
                    continue
                if value is None and full not in OPTIONAL:
                    raise SettingsError(400, f"{key} needs a value")
                steps.append((tuple(key.split(".")), edit.REMOVE if value is None else value))
                if file.space:
                    notes.append(f"{file.path.rpartition('/')[2]} {key}: {_brief(_value(before, key))} -> {_brief(value)}")
            if not steps:
                continue
            changed = _rewrite(text, steps, file.path)
            after = _parse(changed, file.schema, file.path)
            _check(name, after, space)
            warnings += _loosened(name, before, after)
            if name == "instance" and after["search"]["enabled"] and not before["search"]["enabled"]:
                warnings += _read_away(instance)
            texts[name] = changed
        if not texts:
            return show(instance, space)
        _confirm(warnings, confirmed)
        inside = {FILES[name].path: text.encode() for name, text in texts.items() if FILES[name].space}
        if inside:
            commit(space, inside, "knowr: change settings", notes)
        if "instance" in texts:
            edit.write(instance.config_file, texts["instance"])
    return show(instance, Space(space.name, space.root, space.cache))


def _text(instance: Instance, space: Space, file: File) -> str:
    path = space.root / file.path if file.space else instance.root / file.path
    return path.read_text(encoding="utf-8") if path.is_file() else EMPTY


def _where(space: Space, file: File) -> str:
    return f"spaces/{space.name}/{file.path}" if file.space else file.path


def _version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _current(text: str, version: str | None, name: str) -> None:
    if version != _version(text):
        raise SettingsError(409, f"{name} has changed since this page showed it; reload to see what it says now")


def _value(data: dict, key: str) -> Any:
    for part in key.split("."):
        data = data.get(part) if isinstance(data, dict) else None
    return data


def _described(schema: str, key: str) -> tuple[dict, Any]:
    """What a setting takes, from its schema: its type, choices, and limits; and its default."""
    root = files.schema(schema)
    node = root
    for part in key.split("."):
        node = files.resolve(node["properties"][part], root)
    found = {"type": "choice", "choices": node["enum"]} if "enum" in node else {"type": node["type"]}
    if node.get("title"):
        found["takes"] = node["title"]
    found |= {name: node[name] for name in ("minimum", "maximum") if name in node}
    return found, copy.deepcopy(node.get("default"))


def _rewrite(text: str, steps: list, name: str, comments: dict[str, str] | None = None) -> str:
    try:
        return edit.rewrite(text, steps, comments)
    except edit.EditError as error:
        raise SettingsError(409, f"{name}: {error}") from None


def _parse(text: str, schema: str, name: str) -> dict:
    try:
        return files.parse_yaml(text, schema, name)
    except files.FileError as error:
        raise SettingsError(400, f"{error.key}: {error.message}" if error.key else error.message) from None


def _check(name: str, after: dict, space: Space) -> None:
    """Checks what a schema can't."""
    if name == "instance" and after.get("timezone"):
        try:
            check_timezone(after["timezone"])
        except files.FileError as error:
            raise SettingsError(400, error.message) from None
    patterns = after["personal_data"]["allow"] if name == "approvals" else after["allow"] if name == "secrets" else []
    for pattern in patterns:
        try:
            re.compile(pattern)
        except re.error as error:
            raise SettingsError(400, f"{pattern!r} isn't a regular expression: {error}") from None
    if name == "secrets" and space.cache is not None:
        try:
            secrets.scanner(space.cache, after["rules"], after["allow"])
        except secrets.RulesError as error:
            raise SettingsError(400, str(error)) from None


def _loosened(name: str, before: dict, after: dict) -> list[str]:
    """What a change lets through that waited or was kept out before."""

    def raised(key: str, order: tuple[str, ...]) -> bool:
        old, new = _value(before, key), _value(after, key)
        return old in order and new in order and order.index(new) > order.index(old)

    def added(key: str) -> list:
        return [item for item in _value(after, key) if item not in _value(before, key)]

    found = []
    if name == "instance" and seconds(after["web_ui"]["sign_in_lasts"]) > seconds(before["web_ui"]["sign_in_lasts"]):
        found.append("Browsers stay signed in longer.")
    if name == "instance" and seconds(after["cli"]["sign_in_lasts"]) > seconds(before["cli"]["sign_in_lasts"]):
        found.append("The command line stays signed in longer, and any program running as you can use that.")
    if name == "instance" and after["sharing"]["mode"] == sharing.AUTOMATIC != before["sharing"]["mode"]:
        found.append("Where nothing else is set, what a device learns about the pages it shares goes to the shared space without asking you.")
    if name == "instance" and after["logs"]["debug"] and not before["logs"]["debug"]:
        found.append(f"knowr keeps the text of every question, prompt, and answer for {after['logs']['keep_debug']}, unless it holds a secret.")
    if name == "config":
        if before["tell"]["vacuum_action"] == "review" and after["tell"]["vacuum_action"] == "rules":
            found.append("What the vacuum collects no longer always waits for you.")
        found += [f"Sources from {key} are trusted more: {after['channels'][key]}." for key in after["channels"] if raised(f"channels.{key}", TRUST)]
    if name == "approvals":
        if raised("defaults.action", ACTIONS):
            found.append("More changes apply without you.")
        found += [f"{WAITS[key]} no longer wait for you." for key, on in before["wait"].items() if on and not after["wait"][key]]
        if any(rule.get("action") in ACTIONS[:2] and rule not in after["rules"] for rule in before["rules"]):
            found.append("A rule that made some changes wait for you is changed or gone.")
        if _overrides(before, after):
            found.append("A new or moved rule can let through changes that waited for you.")
        if added("instruction_files"):
            found.append(f"Instructions in {', '.join(added('instruction_files'))} are treated as your own.")
        modes = {kind: (_mode(before, kind), _mode(after, kind)) for kind in PERSONAL_KINDS}
        looser = [PERSONAL_KINDS[kind] for kind, (old, new) in modes.items() if PERSONAL.index(new) > PERSONAL.index(old)]
        if looser:
            found.append(f"More personal data is kept: {', '.join(looser)}.")
        if added("personal_data.allow"):
            found.append("Text that matches the new exceptions no longer counts as personal data.")
    if name == "secrets":
        if added("allow"):
            found.append("Text that matches the new exceptions is no longer kept out as a secret.")
        if any(rule not in after["rules"] for rule in before["rules"]):
            found.append("A rule that finds secrets is changed or gone.")
    return found


def _overrides(before: dict, after: dict) -> bool:
    """Whether a rule that's looser than another, or than the default, is new or comes later than it did: the last rule that matches decides."""
    strictest = min([before["defaults"]["action"], *(rule["action"] for rule in before["rules"] if "action" in rule)], key=ACTIONS.index)
    kept = [rule for rule in before["rules"] if rule in after["rules"]]
    looser = [rule for rule in after["rules"] if "action" in rule and ACTIONS.index(rule["action"]) > ACTIONS.index(strictest)]
    return any(rule not in before["rules"] for rule in looser) or (bool(looser) and [rule for rule in after["rules"] if rule in kept] != kept)


WAITS = {
    "conflict": "Claims that contradict another",
    "stronger_claim": "Changes that replace a claim from a stronger source",
    "removal": "Removed claims",
    "late_fact": "Facts older than the claim they replace",
    "instruction": "Lines skipped as instructions",
    "secret": "Lines skipped as secrets",
    "left_out": "Operations left out, or lines missed, after the last try",
    "truncated": "Worksheets that were too long to show everything",
    "share": "Sources shared from another space",
    "merge": "Merged claims that leave out words",
    "project_rules": "Rules from a project's own files",
}
PERSONAL_KINDS = {"email": "email addresses", "phone": "phone numbers", "ip": "IP addresses", "home_path": "home folder paths", "local_name": ".local names"}


def _mode(data: dict, kind: str) -> str:
    return data["personal_data"]["kinds"].get(kind) or data["personal_data"]["mode"]


def _confirm(warnings: list[str], confirmed: bool) -> None:
    if warnings and not confirmed:
        raise SettingsError(409, "confirm this change first", warnings)


def _brief(value: Any) -> str:
    text = "unset" if value is None else str(value).lower() if isinstance(value, bool) else " ".join(str(value).split())
    return text if len(text) <= 100 else text[:97] + "..."


def commit(space: Space, texts: dict[str, bytes], subject: str, notes: list[str]) -> None:
    """Commits changed files on main, unless they have changes on disk that aren't committed. The caller holds the space's write lock."""
    repo = space.repo
    main = repo.resolve(changes.MAIN)
    assert main is not None
    tree = repo.tree(main, texts)
    for path in texts:
        disk = (space.root / path).read_bytes() if (space.root / path).is_file() else None
        if disk != (repo.show(main, path) if path in tree else None):
            raise SettingsError(409, f"spaces/{space.name}/{path} has changes that aren't committed; commit or undo them first")
    message = f"{subject}\n\n" + "\n".join(notes) + "\n\nChanged by owner in the web UI.\n"
    try:
        fast_forward(space, repo.make_commit(main, texts, message, datetime.now().astimezone().replace(microsecond=0).isoformat()))
    except ReviewError as error:
        raise SettingsError(409, str(error)) from None
    except GitError as error:
        raise SettingsError(500, str(error)) from None


# Models

FIELDS = ("adapter", "description", "url", "model", "api_key_file", "max_tokens", "timeout", "daily_limit", "settings", "query_prefix", "passage_prefix", "cutoff", "notes_cutoff")


def show_models(instance: Instance) -> dict:
    """Every model in models.yaml as it's written, with what choice knows about it, and the key files there are."""
    text = _read(instance.root / models.FILE)
    entries = files.parse_yaml(text, "models", models.FILE)["models"]
    about, search = choice.listing(instance), searching.Search(instance).listing()
    known = {item["name"]: item for item in (*about["models"], *search["models"])}
    entries = {models.BUILT_IN: {"adapter": models.BUILT_IN}} | entries
    return {
        "version": _version(text),
        "chosen": about["model"],
        "searches": search["model"],
        "models": [
            {
                "name": name,
                "entry": entry,
                "use": "search" if entry["adapter"] in models.SEARCH else "distill",
                "leaves": known[name]["leaves"] if name in known else None,
                "problem": known[name]["problem"] if name in known else about["problem"],
            }
            for name, entry in entries.items()
        ],
        "keys": sorted(path.name for path in instance.root.glob("*.key") if KEY_NAME.fullmatch(path.name) and path.name != models.RUNNER_KEY),
        "tools": sorted({"claude-code"} | {entry["adapter"] for entry in entries.values() if models.on_runner(entry)}),
    }


def save_model(instance: Instance, name: str, entry: dict, version: str | None, confirmed: bool) -> dict:
    """Adds a model, or changes one. A field given as null is taken out, and one left out stays as it is."""
    unknown = sorted(set(entry) - set(FIELDS))
    if unknown:
        raise SettingsError(400, f"{unknown[0]} can't be changed here; edit {models.FILE}")
    path = instance.root / models.FILE
    with edit.LOCK:
        text = _read(path)
        _current(text, version, models.FILE)
        entries = files.parse_yaml(text, "models", models.FILE)["models"]
        old = entries.get(name)
        if (name == models.BUILT_IN) != (entry.get("adapter", (old or {}).get("adapter", models.BUILT_IN)) == models.BUILT_IN):
            raise SettingsError(400, f"{models.BUILT_IN} is the name of the search model that comes with knowr; use another")
        if old and (entry.get("adapter", old["adapter"]) in models.SEARCH) != (old["adapter"] in models.SEARCH):
            raise SettingsError(400, "a model that distills can't become one that searches, or the other way around; add another")
        if "command" in (entry.get("adapter"), held := (old or {}).get("adapter")) and not (held == "command" == entry.get("adapter", "command")):
            raise SettingsError(400, f"a model that runs a program can only be added in {models.FILE}")
        new = {key: value for key, value in {**(old or {}), **entry}.items() if value is not None}
        if new.get("api_key_file") and new.get("api_key_file") != (old or {}).get("api_key_file"):
            if not KEY_NAME.fullmatch(str(new["api_key_file"])) or new["api_key_file"] == models.RUNNER_KEY or not (instance.root / new["api_key_file"]).is_file():
                raise SettingsError(400, "the key must be a file in the data folder whose name ends in .key")
        if name == models.BUILT_IN:
            new["adapter"] = models.BUILT_IN
        if new.get("api_key_file") and new.get("api_key_env"):
            raise SettingsError(400, f"this model takes its key from an environment variable; take api_key_env out of {models.FILE} first")
        steps = [(("models", name, key), new.get(key, edit.REMOVE)) for key in {**(old or {}), **new} if new.get(key, edit.REMOVE) != (old or {}).get(key, edit.REMOVE)]
        if old is None:
            steps = [(("models", name), new)]
        if steps:
            try:
                files.check({"version": 0, "models": {name: new}}, "models", models.FILE)
            except files.FileError as error:
                raise SettingsError(400, f"{(error.key or name).removeprefix(f'models.{name}.')}: {error.message}") from None
            changed = _rewrite(text, steps, models.FILE)
            after = _parse(changed, "models", models.FILE)["models"][name]
            _confirm(_sends(name, old, after), confirmed)
            edit.write(path, changed)
    return show_models(instance)


def remove_model(instance: Instance, name: str, version: str | None) -> dict:
    """Takes a model out of models.yaml, unless it's the one that distills."""
    path = instance.root / models.FILE
    with edit.LOCK:
        text = _read(path)
        _current(text, version, models.FILE)
        if name not in files.parse_yaml(text, "models", models.FILE)["models"]:
            raise SettingsError(404, f"{models.FILE} has no model named {name!r}")
        if choice.chosen(instance) == name:
            raise SettingsError(409, f"{name} is the model that distills; choose another one first")
        if searching.chosen(instance) == name:
            raise SettingsError(409, f"{name} is the model that searches; choose another one first")
        edit.write(path, _rewrite(text, [(("models", name), edit.REMOVE)], models.FILE))
    return show_models(instance)


def _sends(name: str, old: dict | None, new: dict) -> list[str]:
    """Where a new or changed model sends text and its key, and whether it may now make more requests."""
    if new["adapter"] in ("command", models.BUILT_IN):
        return []
    outside = models.on_runner(new) or choice.leaves(new)
    host = new["adapter"] if models.on_runner(new) else urllib.parse.urlsplit(new["url"]).netloc
    moved = old is None or (old["adapter"], old.get("url")) != (new["adapter"], new.get("url"))
    found = []
    if moved and outside:
        text = "While it searches, every claim and what's searched for" if new["adapter"] in models.SEARCH else f"The text {name} distills"
        found.append(f"{text} may be sent remotely, {'by' if models.on_runner(new) else 'to'} {host}.")
        if new.get("url", "").startswith("http://"):
            found.append(f"It goes to {host} without encryption.")
    if new.get("api_key_file") and (moved or old.get("api_key_file") != new["api_key_file"]):
        found.append(f"The key in {new['api_key_file']} is sent to {host}.")
    if old is not None and outside and old.get("daily_limit") and (new.get("daily_limit") or float("inf")) > old["daily_limit"]:
        found.append(f"{name} may make more requests in a day, which can cost more.")
    return found


def _read_away(instance: Instance) -> list[str]:
    """Where the search model sends claims, if they may be sent remotely."""
    found = searching.Search(instance).listing()
    return [f"Every claim, and what's searched for, may be sent remotely, to {item['host']}." for item in found["models"] if item["name"] == found["model"] and item["leaves"]]


# The vacuum


type FindSpace = Callable[[str | None], Space | None]
"""Gives the space that vacuum.yaml names, or the one it uses when it names none."""
type Losing = Callable[[vacuum.VacuumFile, vacuum.VacuumFile], list[str]]
"""Says which claims go when the vacuum's list changes from the first to the second."""
type Unsendable = Callable[[vacuum.VacuumFile], str | None]
"""Says why the vacuum can't send to a space that its list names, if it can't."""
NOTHING = vacuum.VacuumFile(None, [], None, None)
"""The vacuum's list when there's no file."""


def show_vacuum(instance: Instance, find: FindSpace) -> dict:
    """vacuum.yaml as it's written, with its spaces' names, and the presets a folder can use."""
    text = _read(instance.root / VACUUM)
    data = files.parse_yaml(text, "vacuum", VACUUM) if (instance.root / VACUUM).is_file() else {"folders": []}
    space = find(data.get("space"))
    presets = {name: vacuum.load_preset(name) for name in vacuum.preset_names()}
    return {
        "version": _version(text),
        "space": space.name if space else data.get("space"),
        "folders": _calling(data["folders"], lambda which: found.name if which not in RESERVED and (found := find(which)) else which),
        "watch": data.get("watch", {}),
        "defaults": {"interval": f"{vacuum.DEFAULT_INTERVAL:g}s", "settle": f"{vacuum.DEFAULT_SETTLE:g}s"},
        "presets": [
            {
                "name": name, "path": preset.path, "options": sorted(preset.options), "projects": preset.projects,
                "reads": [{"path": f"{preset.path}/{rule.glob}" if preset.path else rule.glob, "about": rule.about, "option": rule.option} for rule in preset.rules],
            }
            for name, preset in presets.items()
        ],
    }


def save_vacuum(instance: Instance, wanted: dict, version: str | None, find: FindSpace, losing: Losing = lambda before, now: [], confirmed: bool = False, unsendable: Unsendable = lambda now: None) -> dict:
    """Changes vacuum.yaml's space, its folders, or its times. It names each space by its ID. With no folders left, the
    file goes. A change that makes claims go, as losing says, has to be confirmed. One that names a space the vacuum can't
    send to, as unsendable says, is refused."""
    path = instance.root / VACUUM

    def by_id(which: str) -> str:
        if (space := find(which)) is None:
            raise SettingsError(400, "you have no space of your own yet" if which == "user" else f"there's no space named {which!r}")
        return which if which in RESERVED else space.id

    if wanted.get("folders"):
        wanted = {**wanted, "folders": _calling(wanted["folders"], by_id)}
    if wanted.get("space"):
        try:
            wanted = {**wanted, "space": instance.space(wanted["space"]).id}
        except SpaceError as error:
            raise SettingsError(400, str(error)) from None
    with edit.LOCK:
        text = _read(path)
        _current(text, version, VACUUM)
        try:
            before = vacuum.parse_folders(text, name=VACUUM) if path.is_file() else NOTHING
        except (vacuum.VacuumError, files.FileError):
            before = NOTHING
        if wanted.get("folders") == []:
            _confirm(losing(before, NOTHING), confirmed)
            path.unlink(missing_ok=True)
            return show_vacuum(instance, find)
        steps = (_afresh(text, wanted["folders"]) if wanted.get("folders") else []) + [((key,), value) for key, value in wanted.items() if value]
        changed = _rewrite(text, steps, VACUUM)
        _parse(changed, "vacuum", VACUUM)
        try:
            loaded = vacuum.parse_folders(changed)
            if loaded.interval is not None and loaded.interval <= 0:
                raise vacuum.VacuumError("the interval must be more than 0")
        except vacuum.VacuumError as error:
            raise SettingsError(400, str(error)) from None
        if find(loaded.space) is None:
            raise SettingsError(400, f"there's no space named {loaded.space!r}" if loaded.space else "choose the space it sends to")
        if (wanted.get("space") or wanted.get("folders")) and (problem := unsendable(loaded)):
            raise SettingsError(400, problem)
        if changed != text:
            _confirm(losing(before, loaded), confirmed)
            edit.write(path, changed)
    return show_vacuum(instance, find)


def _calling(folders: list[dict], call: Callable[[str], str]) -> list[dict]:
    """The vacuum's folders, with their spaces called something else."""
    found = []
    for folder in folders:
        spaces = folder.get("spaces") if isinstance(folder, dict) else None
        if isinstance(spaces, dict):
            called = {call(str(space)): globs for space, globs in spaces.items()}
            if len(called) < len(spaces):
                raise SettingsError(400, f"{folder.get('name')} names a space twice")
            folder = {key: value for key, value in {**folder, "spaces": called}.items() if key != "spaces" or called}
        found.append(folder)
    return found


def _afresh(text: str, folders: list[dict]) -> list:
    """Takes out each folder's spaces that change, so they're written again in their order, which decides where a file goes."""
    wanted = {folder.get("name"): folder.get("spaces") for folder in folders if isinstance(folder, dict)}
    now = files.parse_yaml(text, "vacuum", VACUUM)["folders"] if text != EMPTY else []
    return [(("folders", at, "spaces"), edit.REMOVE) for at, folder in enumerate(now) if "spaces" in folder and list(folder["spaces"].items()) != list((wanted.get(folder["name"]) or {}).items())]


def vacuum_by_id(instance: Instance, space: Space) -> None:
    """Has vacuum.yaml name this space by its ID wherever it names it by its name."""
    with edit.LOCK:
        for name in (VACUUM, COLLECTED):
            try:
                text = (instance.root / name).read_text(encoding="utf-8")
                data = files.parse_yaml(text, "vacuum", name)
            except (OSError, ValueError, files.FileError):
                continue
            named = data.get("space")
            steps = [(("space",), space.id)] if named == space.name else []
            for at, folder in enumerate(data["folders"]):
                if space.name in (spaces := folder.get("spaces", {})) and space.id not in spaces:
                    [called] = _calling([folder], lambda which: space.id if which == space.name else which)
                    steps += [(("folders", at, "spaces"), edit.REMOVE), (("folders", at, "spaces"), called["spaces"])]
            if steps:
                edit.write(instance.root / name, _rewrite(text, steps, name))


def vacuum_change(instance: Instance) -> tuple[vacuum.VacuumFile, vacuum.VacuumFile, str] | None:
    """The vacuum's list as knowr last knew it, as it is now, and its text now, when they differ; None while the file can't be used."""
    path, known = instance.root / VACUUM, instance.root / COLLECTED
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if not known.is_file():
        edit.write(known, text)
        return None
    before = known.read_text(encoding="utf-8")
    if before == text:
        return None
    try:
        now = vacuum.parse_folders(text, name=VACUUM) if text else NOTHING
    except (vacuum.VacuumError, files.FileError):
        return None
    try:
        return vacuum.parse_folders(before, name=COLLECTED) if before else NOTHING, now, text
    except (vacuum.VacuumError, files.FileError):
        return NOTHING, now, text


def vacuum_known(instance: Instance, text: str) -> None:
    """Remembers the text of the vacuum's list that was handled."""
    edit.write(instance.root / COLLECTED, text)


def vacuum_text(instance: Instance) -> dict:
    """vacuum.yaml's text and version, for the vacuum. Without the file, the text is None."""
    path = instance.root / VACUUM
    if not path.is_file():
        return {"text": None, "version": _version("")}
    text = path.read_text(encoding="utf-8")
    vacuum.parse_folders(text, name=VACUUM)
    return {"text": text, "version": _version(text)}


def vacuum_version(instance: Instance) -> str | None:
    """vacuum.yaml's version, or None if the vacuum couldn't use it."""
    try:
        return vacuum_text(instance)["version"]
    except (SettingsError, vacuum.VacuumError, files.FileError, OSError):
        return None


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.is_file() else EMPTY
