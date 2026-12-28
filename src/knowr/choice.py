"""Which model in models.yaml distills: the choice, kept in config.yaml in the data folder, what can be chosen, and which
spaces a hosted one is sent."""

import contextlib
import ipaddress
import os
import urllib.parse
from collections.abc import Collection
from pathlib import Path
from typing import Any

from knowr import edit, files, models
from knowr.devices import Devices
from knowr.instance import Instance, SpaceError

COMMENT = "# The model in models.yaml that distills. Choose one with knowr model use, or in the web UI."
LOCAL = ("localhost", "127.0.0.1", "::1", "host.docker.internal")
NEARBY = (".local", ".lan", ".home.arpa")
"""How names on a network of one's own end."""


class ChoiceError(Exception):
    """A model that can't be chosen."""


def chosen(instance: Instance) -> str | None:
    """The name of the model that distills, if one is chosen."""
    return (instance.settings().get("distill") or {}).get("model")


def unusable(entry: dict, root: Path) -> str | None:
    """Why the distill watcher can't use a model, or None if it can. The watcher takes keys only from files in the data
    folder."""
    if entry.get("api_key_env"):
        return "it takes its key from an environment variable, and knowr-distill takes a key only from a file, so use api_key_file"
    if not entry.get("api_key_file"):
        return None
    key = Path(os.path.normpath(entry["api_key_file"]))
    if not key.is_relative_to(root):
        return f"its key file {key} isn't in the data folder, and knowr-distill mounts files only from there"
    if not key.is_file():
        return "start the runner with scripts/knowr-runner, which makes its key" if models.on_runner(entry) else f"its key file {key} is missing"
    return None


def leaves(entry: dict) -> bool:
    """Whether what a model distills may leave this computer: a command-line tool on the host may send it on, and so does any
    address but this computer's."""
    if entry["adapter"] == "command":
        return False
    return models.on_runner(entry) or urllib.parse.urlsplit(entry["url"]).hostname not in LOCAL


def hosted(entry: dict) -> bool:
    """Whether a model runs beyond this computer and the network it's on, so it's sent only the spaces picked for it. A
    tool on the host counts, since it may send text on."""
    if not leaves(entry):
        return False
    if models.on_runner(entry):
        return True
    host = urllib.parse.urlsplit(entry["url"]).hostname or ""
    try:
        return not ipaddress.ip_address(host).is_private
    except ValueError:
        return "." in host and not host.endswith(NEARBY)


def spaces(instance: Instance) -> list[str] | None:
    """The IDs of the spaces picked for the model that distills, if it's a hosted one, or None when it distills every space."""
    settings = instance.settings().get("distill") or {}
    entries = models.load(instance.root) if (instance.root / models.FILE).exists() else {}
    entry = entries.get(settings.get("model"))
    if entry is None or entry["adapter"] in models.SEARCH or not hosted(entry):
        return None
    return [space for space in settings.get("spaces") or () if space in instance.spaces()]


def listing(instance: Instance) -> dict:
    """The chosen model, every model in models.yaml with why it can't be chosen, the IDs of the only spaces that the chosen
    one is sent, if it's hosted, and what's wrong with the choice."""
    try:
        name = chosen(instance)
        entries, picked = models.load(instance.root) if (instance.root / models.FILE).exists() else {}, spaces(instance)
    except (models.ModelError, files.FileError) as error:
        return {"model": None, "models": [], "spaces": None, "problem": str(error)}
    found = [
        {"name": key, "model": entry.get("model") or entry["command"][0], "limit": entry["daily_limit"], "leaves": leaves(entry), "hosted": hosted(entry), "to": _to(entry), "problem": unusable(entry, instance.root)}
        for key, entry in entries.items()
        if entry["adapter"] not in models.SEARCH
    ]
    problem = None
    if name is not None and name in entries and entries[name]["adapter"] in models.SEARCH:
        problem = f"distilling uses {name}, which is a search model; choose another model"
    elif name is not None and name not in entries:
        problem = f"distilling uses {name}, which isn't in models.yaml; choose another model"
    elif name is not None and (reason := unusable(entries[name], instance.root)):
        problem = f"distilling can't use {name}: {reason}"
    elif picked == []:
        problem = f"distilling uses {name}, a hosted model, and no space is picked for it, so nothing is distilled; pick the spaces it's sent with knowr model use {name} --space NAME"
    return {"model": name, "models": found, "spaces": picked, "problem": problem}


def sent_to(instance: Instance, space: str | None) -> tuple[str, str] | None:
    """The model that distills, and where it's sent what's in the space that a vacuum.yaml names, or if it names none, the
    own space of the device that knowr runs on. None if that stays on this computer, or isn't distilled."""
    found = listing(instance)
    entry = next((item for item in found["models"] if item["name"] == found["model"]), None)
    if entry is None or not entry["to"]:
        return None
    if found["spaces"] is not None:
        devices = Devices(instance.devices_file)
        here = devices.here()
        own = {"device": here.space, "user": devices.user_space(here.user)} if here else {}
        with contextlib.suppress(SpaceError):
            if instance.find(own.get(space or "device", space) or "")[0] not in found["spaces"]:
                return None
    return entry["name"], entry["to"]


def _to(entry: dict) -> str | None:
    """Where a model that isn't on this computer gets its text: a server, or a command-line tool on the host."""
    if not leaves(entry):
        return None
    return entry["adapter"] if models.on_runner(entry) else urllib.parse.urlsplit(entry["url"]).netloc


def use(instance: Instance, name: str, picked: Collection[str] = ()) -> dict:
    """Makes a model the one that distills, and returns its entry and the model it replaces. A hosted one is sent only the
    spaces picked, by their IDs, and needs some, unless it's in use already with ones picked before."""
    with edit.LOCK:
        now = listing(instance)
        if not now["models"] and now["problem"]:
            raise ChoiceError(now["problem"])
        if name == models.BUILT_IN or name in searching_names(instance):
            raise ChoiceError(f"{name} is a search model, so it can't distill")
        entry = next((item for item in now["models"] if item["name"] == name), None)
        if entry is None:
            raise ChoiceError(f"models.yaml has no model named {name!r}; it has {', '.join(sorted(item['name'] for item in now['models'])) or 'none'}")
        if entry["problem"]:
            raise ChoiceError(f"{name} can't distill yet: {entry['problem']}")
        if picked and not entry["hosted"]:
            raise ChoiceError(f"{name} isn't a hosted model, so it distills every space")
        kept = list(dict.fromkeys(picked)) or (now["spaces"] if now["model"] == name else None)
        if entry["hosted"] and not kept:
            raise ChoiceError(
                f"{name} is a hosted model: what it distills is sent to {entry['to']}. Pick the spaces it's sent: knowr model use {name} --space NAME, with --space once for each. "
                f"There {'are' if len(instance.spaces()) > 1 else 'is'} {', '.join(instance.space_names())}"
            )
        if now["model"] != name or kept != now["spaces"]:
            write(instance, "distill", name, COMMENT, spaces=kept or edit.REMOVE)
        return {**entry, "before": now["model"]}


def searching_names(instance: Instance) -> set[str]:
    """The models in models.yaml that search."""
    entries = models.load(instance.root) if (instance.root / models.FILE).exists() else {}
    return {name for name, entry in entries.items() if entry["adapter"] in models.SEARCH}


def write(instance: Instance, section: str, name: str, comment: str, **more: Any) -> None:
    """Changes only one choice in config.yaml: the model of a section, with any other settings that go with it."""
    path = instance.config_file
    text = path.read_text(encoding="utf-8") if path.is_file() else "version: 0\n"
    try:
        edit.write(path, edit.rewrite(text, [((section, "model"), name), *(((section, key), value) for key, value in more.items())], {section: comment}))
    except edit.EditError:
        raise ChoiceError(f"knowr can't change {path.name} as it's written; set {section}: model: {name} in it by hand") from None
