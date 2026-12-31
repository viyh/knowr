"""Devices: the laptops, servers, and other computers that each user's agents and vacuums are on, kept in
/data/devices.yaml."""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any

from knowr.ids import new_id
from knowr.instance import SPACE_NAME
from knowr.list_file import ListFile
from knowr.permissions import ASK, IN_SPACE
from knowr.projects import HOME, MAX_FOLDER, alike, within
from knowr.users import User

ACCEPTED, DECLINED, OFFERED = "accepted", "declined", "offered"
"""What the knowr on a device can say to being offered a space: yes, no, or that nobody there has answered."""
HEADER = "# The devices whose agents and vacuums connect to knowr. Manage them with knowr device.\n"


class DeviceError(Exception):
    """A change to devices that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class Device:
    """A user's device: its own space, the others it gets and its permissions in each, and the clients on it, all by their
    IDs. answers has what the knowr on it, if there's one, said to being offered each of those, and terms an ID for each
    that it can share with now, which is another one once it can again. public_folders are those
    whose files other people can read. here says that knowr runs on it. That one has no name until something on it connects.
    renaming has the names that clients on it still get, by their IDs, while it's being renamed. A removed one keeps its
    name and its space."""

    id: str
    user: str
    created: str
    name: str | None = None
    here: bool = False
    space: str | None = None
    spaces: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    answers: Mapping[str, str] = field(default_factory=dict)
    terms: Mapping[str, str] = field(default_factory=dict)
    clients: tuple[str, ...] = ()
    public_folders: tuple[str, ...] = ()
    renaming: Mapping[str, str] = field(default_factory=dict)
    removed: str | None = None

    @property
    def label(self) -> str:
        """What to call it."""
        return (self.name or "knowr's own device") + (" (removed)" if self.removed else "")

    def gets(self) -> dict[str, tuple[str, ...]]:
        """The spaces it has, its own first, with its permissions in each."""
        return {**({self.space: IN_SPACE} if self.space else {}), **self.spaces}

    def accepted(self, space: str) -> bool:
        """Whether the knowr on it accepted a space, so it can get it and share there."""
        return self.answers.get(space) == ACCEPTED

    def check_remove(self) -> None:
        """Raises unless the device can be removed."""
        if self.here:
            raise DeviceError("knowr runs on this device, so it can't be removed")

    def public(self, folder: str) -> str | None:
        """The public folder that a folder is or is in, however it's typed, the outermost if several hold it, or None."""
        return min((marked for marked in self.public_folders if within(folder, marked)), key=len, default=None)


class Devices:
    """devices.yaml, which also has the space that's each user's own, read again whenever the file changes, and written in
    one step with mode 0600."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None):
        self._now = now or (lambda: datetime.now().astimezone())
        self._file = ListFile(path, "devices", HEADER, "users")

    def all(self, removed: bool = False) -> list[Device]:
        """Every device, with those that were removed if asked."""
        return [device for device in map(_device, self._file.read()) if removed or not device.removed]

    def get(self, who: str, user: str | None = None) -> Device:
        """The device with this ID, or this name if only one has it among a user's devices, or everyone's."""
        devices = [device for device in self.all() if user is None or device.user == user]
        found = [device for device in devices if device.id == who] or [device for device in devices if device.name == who]
        if not found:
            raise DeviceError(f"there's no device {who!r}")
        if len(found) > 1:
            raise DeviceError(f"more than one device is named {who!r}; use its ID: {', '.join(device.id for device in found)}")
        return found[0]

    def of(self, client: str) -> Device | None:
        """The device a client is on."""
        return next((device for device in self.all() if client in device.clients), None)

    def find(self, user: User, name: str | None = None) -> Device | None:
        """The user's device with this name, or with none, the one that made() would return."""
        devices = self.all()
        here = next((device for device in devices if name is None and device.here and device.user == user.id), None)
        at = _named(devices, user.id, name or called(user))
        return here or (None if at is None else devices[at])

    def here(self) -> Device | None:
        """The device that knowr runs on."""
        return next((device for device in self.all() if device.here), None)

    def user_space(self, user: str) -> str | None:
        """The space that's a user's own, which their devices get."""
        return next((entry["space"] for entry in self._file.read("users") if entry["id"] == user), None)

    def owned(self) -> dict[str, str]:
        """Who each space that's a user's own or a device's belongs to. Any other is shared."""
        found = {entry["space"]: entry["id"] for entry in self._file.read("users")}
        return found | {device.space: device.user for device in self.all(removed=True) if device.space}

    def kind(self, space: str) -> str:
        """Whether a space is a device's own, a user's own, or shared."""
        return "device" if self.of_space(space) else "user" if space in self.owned() else "shared"

    def of_space(self, space: str) -> Device | None:
        """The device whose own space this is."""
        return next((device for device in self.all(removed=True) if device.space == space), None)

    def own(self, user: str) -> Device:
        """The device that knowr runs on, made if there's none, as this user's."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = next((at for at, device in enumerate(devices) if device.here), len(devices))
            device = replace(devices[at], user=user) if at < len(devices) else Device(new_id("d"), user, self._stamp(), here=True)
            entries[at:] = [_entry(device), *entries[at + 1 :]]
        return device

    def made(self, user: User, name: str | None = None) -> Device:
        """The user's device with this name, made if there's none, which can ask their own space. With no name, it's the
        one that knowr runs on, or for someone who doesn't have that one, a device named after them."""
        if (found := self.find(user, name)) is None:
            name = name or called(user)
            check_name(name)
            own = self.user_space(user.id)
            found = Device(new_id("d"), user.id, self._stamp(), name, spaces={own: (ASK,)} if own else {})
            with self._file.changing() as entries:
                entries.append(_entry(found))
        return found

    def put(self, client: str, device: str) -> None:
        """Puts a client on a device."""
        self._change(device, lambda held: replace(held, clients=(*held.clients, client)))

    def forget(self, *clients: str) -> None:
        """Takes clients that are gone off their devices."""
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                entries[at] = _entry(replace(held, clients=tuple(one for one in held.clients if one not in clients)))

    def set_up(self, device: str, space: str) -> Device:
        """Gives a device its own space."""
        return self._change(device, lambda held: replace(held, space=space))

    def give(self, device: str, spaces: Mapping[str, tuple[str, ...]]) -> Device:
        """Gives a device spaces, with its permissions in each."""
        return self._change(device, lambda held: replace(held, spaces={**held.spaces, **spaces}))

    def take(self, device: str, spaces: Collection[str]) -> Device:
        """Takes spaces from a device."""
        return self._change(device, lambda held: replace(held, spaces=_without(held.spaces, spaces), answers=_without(held.answers, spaces), terms=_without(held.terms, spaces)))

    def answer(self, device: str, space: str, answer: str) -> Device:
        """Keeps what the knowr on a device said to being offered a space."""
        return self._change(device, lambda held: replace(held, answers={**_without(held.answers, [space]), **({space: answer} if answer != OFFERED else {})}, terms=held.terms if answer == ACCEPTED else _without(held.terms, [space])) if space in held.spaces else held)

    def unanswered(self, device: str) -> Device:
        """Forgets what the knowr on a device said to being offered spaces, so it's offered each again."""
        return self._change(device, lambda held: replace(held, answers={}, terms={}))

    def renew(self, device: str, space: str, term: str) -> Device:
        """Has a device's term for a space be this one, which the knowr on it asked for."""
        return self._change(device, lambda held: replace(held, terms={**held.terms, space: term}) if space in held.terms else held)

    def shares(self, device: str, spaces: Collection[str]) -> Device:
        """Notes the spaces that the knowr on a device can share with now. Each that it couldn't before gets a new term."""
        return self._change(device, lambda held: replace(held, terms={space: held.terms.get(space) or new_id("t") for space in spaces}))

    def publish(self, device: str, folders: Iterable[str]) -> Device:
        """Has these folders on a device be its public ones, in place of those it had."""
        kept: dict[str, str] = {}
        for folder in map(_folder, folders):
            kept.setdefault(alike(folder), folder)
        return self._change(device, lambda held: replace(held, public_folders=tuple(kept.values())))

    def give_user(self, user: str, space: str) -> None:
        """Makes a space a user's own, which their devices can ask, unless they have it already. The one that knowr runs
        on can tell it too."""
        with self._file.changing("users") as entries:
            if any(entry["id"] == user for entry in entries):
                raise DeviceError("they have a space of their own already")
            entries.append({"id": user, "space": space})
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                if held.user == user and not held.removed and space not in held.spaces:
                    entries[at] = _entry(replace(held, spaces={**held.spaces, space: IN_SPACE if held.here else (ASK,)}))

    def rename(self, device: str, name: str, clients: Mapping[str, str] | None = None) -> Device:
        """Gives a device another name, and keeps the ones its clients get, by their IDs, until renamed()."""
        def named(held: Device) -> Device:
            self.check_rename(held, name)
            return replace(held, name=name, renaming=clients or {})

        return self._change(device, named)

    def renamed(self, device: str) -> None:
        """Says that the clients on a device have their new names."""
        self._change(device, lambda held: replace(held, renaming={}))

    def check_rename(self, held: Device, name: str) -> None:
        """Raises unless a device can have this name."""
        check_name(name)
        devices = self.all()
        at = _named(devices, held.user, name)
        if at is not None and devices[at].id != held.id:
            raise DeviceError(f"there's already a device named {name!r}")

    def leave(self, user: str, owner: str) -> None:
        """Marks the devices of a user who is gone as removed. The one that knowr runs on is its owner's from then on, and
        the other spaces that were theirs belong to no one."""
        self.remove(*(device.id for device in self.all() if device.user == user and not device.here))
        self.own(owner)
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                entries[at] = _entry(replace(held, space=None) if held.user == user else held)
        with self._file.changing("users") as entries:
            entries[:] = [entry for entry in entries if entry["id"] != user]

    def remove(self, *ids: str) -> None:
        """Marks devices as removed. They have no clients any more, and their names are free for others."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            for at in [_find(devices, device) for device in ids]:
                devices[at].check_remove()
                entries[at] = _entry(replace(devices[at], spaces={}, answers={}, terms={}, clients=(), renaming={}, removed=self._stamp()))

    def _change(self, device: str, change: Callable[[Device], Device]) -> Device:
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = _find(devices, device)
            changed = change(devices[at])
            entries[at] = _entry(changed)
        return changed

    def _stamp(self) -> str:
        return self._now().replace(microsecond=0).isoformat()


def _device(entry: dict) -> Device:
    spaces = {space["id"]: tuple(space["permissions"]) for space in entry.get("spaces") or ()}
    answers = {space["id"]: space["answer"] for space in entry.get("spaces") or () if "answer" in space}
    terms = {space["id"]: space["term"] for space in entry.get("spaces") or () if "term" in space}
    renaming = {client["id"]: client["name"] for client in entry.get("renaming") or ()}
    return Device(**{**entry, "spaces": spaces, "answers": answers, "terms": terms, "renaming": renaming, "clients": tuple(entry.get("clients") or ()), "public_folders": tuple(entry.get("public_folders") or ())})


def _entry(device: Device) -> dict:
    kept = {name: value for name, value in vars(device).items() if name not in ("answers", "terms") and value not in (None, False, {}, ())}
    if device.spaces:
        kept["spaces"] = [{"id": space, "permissions": list(permissions), **({"answer": device.answers[space]} if space in device.answers else {}), **({"term": device.terms[space]} if space in device.terms else {})} for space, permissions in device.spaces.items()]
    if device.clients:
        kept["clients"] = list(device.clients)
    if device.public_folders:
        kept["public_folders"] = list(device.public_folders)
    if device.renaming:
        kept["renaming"] = [{"id": client, "name": name} for client, name in device.renaming.items()]
    return kept


def _without(of: Mapping[str, Any], spaces: Collection[str]) -> dict[str, Any]:
    return {space: value for space, value in of.items() if space not in spaces}


def _folder(path: str) -> str:
    """A folder's path as it's kept: with ~ for a home folder, and nothing in it that points elsewhere."""
    kept = HOME.sub("~", path)
    if not (kept.startswith(("/", "~/")) and len(kept) <= MAX_FOLDER and kept.isprintable()) or ".." in PurePosixPath(kept).parts or PurePosixPath(kept) in map(PurePosixPath, ("/", "~")):
        raise DeviceError(f"{path!r} isn't a folder knowr can use: give its whole path, such as ~/src/kiln-app")
    return str(PurePosixPath(kept))


def called(user: User) -> str:
    """What the device of someone who doesn't have the one that knowr runs on is named, unless they say."""
    return user.name[:32].rstrip("-")


def _find(devices: list[Device], device: str) -> int:
    at = next((at for at, held in enumerate(devices) if held.id == device), None)
    if at is None:
        raise DeviceError(f"there's no device {device!r}")
    return at


def _named(devices: list[Device], user: str, name: str) -> int | None:
    """Where a user's device with this name is in the list."""
    return next((at for at, device in enumerate(devices) if (device.user, device.name) == (user, name) and not device.removed), None)


def check_name(name: str) -> None:
    """Raises unless a device can have this name."""
    if not SPACE_NAME.fullmatch(name):
        raise DeviceError(f"{name!r} isn't a name knowr can use for a device: lowercase letters, digits, and dashes, at most 32")
