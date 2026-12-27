"""Devices: the laptops, servers, and other computers that each user's agents and vacuums are on, kept in
/data/devices.yaml."""

from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path, PurePosixPath

from knowr.instance import SPACE_NAME, new_id
from knowr.projects import HOME, MAX_FOLDER, alike, within
from knowr.users import Kept, User

HEADER = "# The devices whose agents and vacuums connect to knowr. Manage them with knowr device.\n"


class DeviceError(Exception):
    """A change to devices that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class Device:
    """A user's device: its own space, the others it gets and whether what's on it can add to each, and the clients on
    it, each with the spaces it has of those, or None for every one, all by their IDs. public_folders are those whose
    files other people can read. here says that knowr runs on it. That one has no name until something on it connects. A
    removed one keeps its name and its space."""

    id: str
    user: str
    created: str
    name: str | None = None
    here: bool = False
    space: str | None = None
    spaces: Mapping[str, bool] = field(default_factory=dict)
    clients: Mapping[str, tuple[str, ...] | None] = field(default_factory=dict)
    public_folders: tuple[str, ...] = ()
    removed: str | None = None

    @property
    def label(self) -> str:
        """What to call it."""
        return (self.name or "knowr's own device") + (" (removed)" if self.removed else "")

    def gets(self, client: str | None = None) -> dict[str, bool]:
        """The spaces it has, its own first, or those that a client on it has, and whether each can be added to."""
        found = {**({self.space: True} if self.space else {}), **self.spaces}
        listed = None if client is None else self.clients.get(client, ())
        return found if listed is None else {space: add for space, add in found.items() if space in listed}

    def public(self, folder: str) -> str | None:
        """The public folder that a folder is or is in, however it's typed, the outermost if several hold it, or None."""
        return min((marked for marked in self.public_folders if within(folder, marked)), key=len, default=None)


class Devices:
    """devices.yaml, which also has the space that's each user's own, read again whenever the file changes, and written in
    one step with mode 0600."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None):
        self._now = now or (lambda: datetime.now().astimezone())
        self._file = Kept(path, "devices", HEADER, "users")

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
        at = _named(devices, user.id, name or _called(user))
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

    def own(self, user: str, name: str | None = None) -> Device:
        """The device that knowr runs on, made if there's none, as this user's. It takes the name if it has none yet, and
        none of their other devices has it."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = next((at for at, device in enumerate(devices) if device.here), len(devices))
            device = replace(devices[at], user=user) if at < len(devices) else Device(new_id("d"), user, self._stamp(), here=True)
            if name and not device.name and _named(devices, user, name) is None:
                check_name(name)
                device = replace(device, name=name)
            entries[at:] = [_entry(device), *entries[at + 1 :]]
        return device

    def made(self, user: User, name: str | None = None) -> Device:
        """The user's device with this name, made if there's none, which gets their own space to read. With no name, it's
        the one that knowr runs on, or for someone who doesn't have that one, a device named after them."""
        if (found := self.find(user, name)) is None:
            name = name or _called(user)
            check_name(name)
            own = self.user_space(user.id)
            found = Device(new_id("d"), user.id, self._stamp(), name, spaces={own: False} if own else {})
            with self._file.changing() as entries:
                entries.append(_entry(found))
        return found

    def put(self, client: str, device: str, spaces: Iterable[str] | None = None) -> None:
        """Puts a client on a device, with these of its spaces, or every one it has or will have."""
        listed = None if spaces is None else tuple(spaces)
        self._change(device, lambda held: replace(held, clients={**held.clients, client: listed}))

    def forget(self, *clients: str) -> None:
        """Takes clients that are gone off their devices."""
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                entries[at] = _entry(replace(held, clients={one: spaces for one, spaces in held.clients.items() if one not in clients}))

    def settle(self, device: str, space: str, spaces: Mapping[str, bool] | None = None, clients: Mapping[str, tuple[str, ...] | None] | None = None) -> Device:
        """Gives a device its own space, and the others it gets and what each client has of them, unless they stay."""
        more = {name: value for name, value in (("spaces", spaces), ("clients", clients)) if value is not None}
        return self._change(device, lambda held: replace(held, space=space, **more))

    def give(self, device: str, spaces: Mapping[str, bool]) -> Device:
        """Gives a device spaces, each with whether what's on it can add to it."""
        return self._change(device, lambda held: replace(held, spaces={**held.spaces, **spaces}))

    def take(self, device: str, spaces: Collection[str]) -> Device:
        """Takes spaces from a device and what's on it. A client needs one that's left."""

        def without(held: Device) -> Device:
            if only := [client for client, listed in held.clients.items() if listed and set(listed) <= set(spaces)]:
                raise DeviceError(f"{', '.join(only)} would have no space left; give it another with knowr client set, or remove it, first")
            clients = {client: listed and tuple(space for space in listed if space not in spaces) for client, listed in held.clients.items()}
            return replace(held, spaces={space: add for space, add in held.spaces.items() if space not in spaces}, clients=clients)

        return self._change(device, without)

    def publish(self, device: str, folders: Iterable[str], undo: Iterable[str] = ()) -> Device:
        """Marks folders on a device as public, or with undo, as not public any more."""
        marked, unmarked = ([_folder(folder) for folder in listed] for listed in (folders, undo))

        def changed(held: Device) -> Device:
            kept = {alike(folder): folder for folder in held.public_folders}
            for folder in marked:
                kept.setdefault(alike(folder), folder)
            if missing := [folder for folder in unmarked if alike(folder) not in kept]:
                raise DeviceError(f"{held.label} has no public folder {missing[0]}")
            for folder in unmarked:
                kept.pop(alike(folder), None)
            return replace(held, public_folders=tuple(kept.values()))

        return self._change(device, changed)

    def give_user(self, user: str, space: str) -> None:
        """Makes a space a user's own, which their devices get to read, unless they have it already. The one that knowr
        runs on can add to it too."""
        with self._file.changing("users") as entries:
            if any(entry["id"] == user for entry in entries):
                raise DeviceError("they have a space of their own already")
            entries.append({"id": user, "space": space})
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                if held.user == user and not held.removed and space not in held.spaces:
                    entries[at] = _entry(replace(held, spaces={**held.spaces, space: held.here}))

    def rename(self, device: str, name: str) -> Device:
        check_name(name)

        def named(held: Device) -> Device:
            devices = self.all()
            at = _named(devices, held.user, name)
            if at is not None and devices[at].id != held.id:
                raise DeviceError(f"there's already a device named {name!r}")
            return replace(held, name=name)

        return self._change(device, named)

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
                if devices[at].here:
                    raise DeviceError("knowr runs on this device, so it can't be removed")
                entries[at] = _entry(replace(devices[at], spaces={}, clients={}, removed=self._stamp()))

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
    """A device from its entry. A client that has neither a list nor every space has none."""
    clients = {client["id"]: None if client.get("every_space") else tuple(client.get("spaces") or ()) for client in entry.get("clients") or ()}
    spaces = {space["id"]: space.get("add", False) for space in entry.get("spaces") or ()}
    return Device(**{**entry, "spaces": spaces, "clients": clients, "public_folders": tuple(entry.get("public_folders") or ())})


def _entry(device: Device) -> dict:
    kept = {name: value for name, value in vars(device).items() if value not in (None, False, {}, ())}
    if device.spaces:
        kept["spaces"] = [{"id": space, **({"add": True} if add else {})} for space, add in device.spaces.items()]
    if device.clients:
        kept["clients"] = [{"id": client, **({"every_space": True} if spaces is None else {"spaces": list(spaces)})} for client, spaces in device.clients.items()]
    if device.public_folders:
        kept["public_folders"] = list(device.public_folders)
    return kept


def _folder(path: str) -> str:
    """A folder's path as it's kept: with ~ for a home folder, and nothing in it that points elsewhere."""
    kept = HOME.sub("~", path)
    if not (kept.startswith(("/", "~/")) and len(kept) <= MAX_FOLDER and kept.isprintable()) or ".." in PurePosixPath(kept).parts or PurePosixPath(kept) in map(PurePosixPath, ("/", "~")):
        raise DeviceError(f"{path!r} isn't a folder knowr can use: give its whole path, such as ~/src/kiln-app")
    return str(PurePosixPath(kept))


def _called(user: User) -> str:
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
