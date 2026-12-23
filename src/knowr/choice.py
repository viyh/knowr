"""Which model in models.yaml processes: the choice, kept in config.yaml in the data folder, and what can be chosen."""

import os
import urllib.parse
from pathlib import Path

from knowr import edit, files, models
from knowr.instance import Instance

COMMENT = "# The model in models.yaml that processes. Choose one with knowr model use, or in the web UI."
LOCAL = ("localhost", "127.0.0.1", "::1", "host.docker.internal")


class ChoiceError(Exception):
    """A model that can't be chosen."""


def chosen(instance: Instance) -> str | None:
    """The name of the model that processes, if one is chosen."""
    return (instance.settings().get("process") or {}).get("model")


def unusable(entry: dict, root: Path) -> str | None:
    """Why the process watcher can't use a model, or None if it can. The watcher takes keys only from files in the data
    folder."""
    if entry.get("api_key_env"):
        return "it takes its key from an environment variable, and knowr-process takes a key only from a file, so use api_key_file"
    if not entry.get("api_key_file"):
        return None
    key = Path(os.path.normpath(entry["api_key_file"]))
    if not key.is_relative_to(root):
        return f"its key file {key} isn't in the data folder, and knowr-process mounts files only from there"
    if not key.is_file():
        return "start the runner with scripts/knowr-runner, which makes its key" if models.on_runner(entry) else f"its key file {key} is missing"
    return None


def leaves(entry: dict) -> bool:
    """Whether what a model processes may leave this computer: a tool on the host may send it on, and so does any
    address but this computer's."""
    if entry["adapter"] == "command":
        return False
    return models.on_runner(entry) or urllib.parse.urlsplit(entry["url"]).hostname not in LOCAL


def listing(instance: Instance) -> dict:
    """The chosen model, every model in models.yaml with why it can't be chosen, and what's wrong with the choice."""
    try:
        name = chosen(instance)
        entries = models.load(instance.root) if (instance.root / models.FILE).exists() else {}
    except (models.ModelError, files.FileError) as error:
        return {"model": None, "models": [], "problem": str(error)}
    found = [
        {"name": key, "model": entry.get("model") or entry["command"][0], "limit": entry["daily_limit"], "leaves": leaves(entry), "problem": unusable(entry, instance.root)}
        for key, entry in entries.items()
        if entry["adapter"] not in models.SEARCH
    ]
    problem = None
    if name is not None and name in entries and entries[name]["adapter"] in models.SEARCH:
        problem = f"processing uses {name}, which is a search model; choose another model"
    elif name is not None and name not in entries:
        problem = f"processing uses {name}, which isn't in models.yaml; choose another model"
    elif name is not None and (reason := unusable(entries[name], instance.root)):
        problem = f"processing can't use {name}: {reason}"
    return {"model": name, "models": found, "problem": problem}


def use(instance: Instance, name: str) -> dict:
    """Makes a model the one that processes, and returns its entry and the model it replaces."""
    with edit.LOCK:
        now = listing(instance)
        if not now["models"] and now["problem"]:
            raise ChoiceError(now["problem"])
        if name == models.BUILT_IN or name in searching_names(instance):
            raise ChoiceError(f"{name} is a search model, so it can't process")
        entry = next((item for item in now["models"] if item["name"] == name), None)
        if entry is None:
            raise ChoiceError(f"models.yaml has no model named {name!r}; it has {', '.join(sorted(item['name'] for item in now['models'])) or 'none'}")
        if entry["problem"]:
            raise ChoiceError(f"{name} can't process yet: {entry['problem']}")
        if now["model"] != name:
            write(instance, "process", name, COMMENT)
        return {**entry, "before": now["model"]}


def searching_names(instance: Instance) -> set[str]:
    """The models in models.yaml that search."""
    entries = models.load(instance.root) if (instance.root / models.FILE).exists() else {}
    return {name for name, entry in entries.items() if entry["adapter"] in models.SEARCH}


def write(instance: Instance, section: str, name: str, comment: str) -> None:
    """Changes only one choice in config.yaml: the model of a section."""
    path = instance.config_file
    text = path.read_text(encoding="utf-8") if path.is_file() else "version: 0\n"
    try:
        edit.write(path, edit.rewrite(text, [((section, "model"), name)], {section: comment}))
    except edit.EditError:
        raise ChoiceError(f"knowr can't change {path.name} as it's written; set {section}: model: {name} in it by hand") from None
