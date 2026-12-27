"""Devices: the laptops, servers, and other computers that each user's agents and vacuums are on, kept in
/data/devices.yaml."""

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path

from knowr.instance import SPACE_NAME, new_id
from knowr.users import Kept, User

HEADER = "# The devices whose agents and vacuums connect to knowr. Manage them with knowr device.\n"


class DeviceError(Exception):
    """A change to devices that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class Device:
    """A user's device: the clients on it, by their IDs, and whether knowr itself runs on it. One that knowr runs on has
    no name until something on it connects. A removed one keeps its name."""

    id: str
    user: str
    created: str
    name: str | None = None
    here: bool = False
    clients: tuple[str, ...] = ()
    removed: str | None = None

    @property
    def label(self) -> str:
        """What to call it."""
        return self.name or "knowr's own device"

    def shown(self) -> dict:
        return {"id": self.id, "name": self.label, "user": self.user, "here": self.here, "clients": list(self.clients), "created": self.created}


class Devices:
    """devices.yaml, read again whenever the file changes, and written in one step with mode 0600."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None):
        self._now = now or (lambda: datetime.now().astimezone())
        self._file = Kept(path, "devices", HEADER)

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

    def own(self, user: str, name: str | None = None) -> Device:
        """The device that knowr runs on, made if there's none, as this user's. It takes the name if it has none yet, and
        none of their other devices has it."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = next((at for at, device in enumerate(devices) if device.here), len(devices))
            device = replace(devices[at], user=user) if at < len(devices) else Device(new_id("d"), user, self._stamp(), here=True)
            if name and not device.name and _named(devices, user, name) is None:
                _check(name)
                device = replace(device, name=name)
            entries[at:] = [_entry(device), *entries[at + 1 :]]
        return device

    def put(self, client: str, user: User, name: str | None = None) -> Device:
        """Puts a client on its user's device with this name, which is made if there's none. With no name, it's the one
        that knowr runs on, or for someone who doesn't have that one, a device named after them."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = next((at for at, device in enumerate(devices) if name is None and device.here and device.user == user.id), None)
            if at is None:
                name = name or user.name[:32].rstrip("-")
                _check(name)
                at = _named(devices, user.id, name)
            if at is None:
                at = len(devices)
                devices.append(Device(new_id("d"), user.id, self._stamp(), name))
            devices[at] = replace(devices[at], clients=(*devices[at].clients, client))
            entries[:] = [_entry(device) for device in devices]
        return devices[at]

    def forget(self, *clients: str) -> None:
        """Takes clients that are gone off their devices."""
        with self._file.changing() as entries:
            for at, held in enumerate(map(_device, entries)):
                entries[at] = _entry(replace(held, clients=tuple(one for one in held.clients if one not in clients)))

    def rename(self, device: str, name: str) -> Device:
        _check(name)
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            at = _find(devices, device)
            if _named(devices, devices[at].user, name) not in (None, at):
                raise DeviceError(f"there's already a device named {name!r}")
            devices[at] = replace(devices[at], name=name)
            entries[at] = _entry(devices[at])
        return devices[at]

    def leave(self, user: str, owner: str) -> None:
        """Marks the devices of a user who is gone as removed. The one that knowr runs on is its owner's from then on."""
        self.remove(*(device.id for device in self.all() if device.user == user and not device.here))
        self.own(owner)

    def remove(self, *ids: str) -> None:
        """Marks devices as removed. They have no clients any more, and their names are free for others."""
        with self._file.changing() as entries:
            devices = [_device(entry) for entry in entries]
            for at in [_find(devices, device) for device in ids]:
                if devices[at].here:
                    raise DeviceError("knowr runs on this device, so it can't be removed")
                entries[at] = _entry(replace(devices[at], clients=(), removed=self._stamp()))

    def _stamp(self) -> str:
        return self._now().replace(microsecond=0).isoformat()


def _device(entry: dict) -> Device:
    return Device(**{**entry, "clients": tuple(client["id"] for client in entry.get("clients") or ())})


def _entry(device: Device) -> dict:
    kept = {name: value for name, value in vars(device).items() if value not in (None, (), False)}
    return {**kept, "clients": [{"id": client} for client in device.clients]} if device.clients else kept


def _find(devices: list[Device], device: str) -> int:
    at = next((at for at, held in enumerate(devices) if held.id == device), None)
    if at is None:
        raise DeviceError(f"there's no device {device!r}")
    return at


def _named(devices: list[Device], user: str, name: str) -> int | None:
    """Where a user's device with this name is in the list."""
    return next((at for at, device in enumerate(devices) if (device.user, device.name) == (user, name) and not device.removed), None)


def _check(name: str) -> None:
    if not SPACE_NAME.fullmatch(name):
        raise DeviceError(f"{name!r} isn't a name knowr can use for a device: lowercase letters, digits, and dashes, at most 32")
