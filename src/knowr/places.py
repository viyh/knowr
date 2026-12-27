"""The spaces that a request gets when it names none: the ones it reads, in the order their rules come, and the one it
adds to. Each device has a space of its own, which is made with it."""

from dataclasses import dataclass
from typing import TYPE_CHECKING

from knowr.callers import Caller
from knowr.clients import Clients
from knowr.devices import Device, Devices
from knowr.index import Index
from knowr.instance import Instance, Space, free_name
from knowr.permissions import TELL
from knowr.users import User, Users

if TYPE_CHECKING:
    from knowr.service import Service

KINDS = ("device", "shared", "user")
"""The kinds of space, in the order their rules come."""


@dataclass(frozen=True)
class Place:
    """A space that a caller reads, or a copy of one. add says whether the caller can add to it, rules whether its rules
    are rules here, and kept_on which device keeps it, for a copy."""

    index: Index
    id: str
    name: str
    kind: str
    add: bool
    rules: bool = True
    kept_on: str | None = None


def reads(service: "Service", caller: Caller) -> list[Place]:
    """What a caller that names no space reads: for a client on a device, every space it gets there, the device's own
    first, then shared ones by name, then the user's own. For anyone else, it's their default."""
    names = service.instance.spaces()
    reached = [space for space in names if caller.reaches(space)] if caller.client and caller.device else []
    found = [_place(service, caller, space, names[space]) for space in reached or [service.default_space(caller)]]
    return sorted(found, key=lambda place: (KINDS.index(place.kind), place.name))


def adds(service: "Service", caller: Caller) -> Place:
    """Where what a caller tells goes when it names no space."""
    space = service.default_space(caller)
    return _place(service, caller, space, service.instance.spaces()[space])


def _place(service: "Service", caller: Caller, space: str, name: str) -> Place:
    return Place(service.index(service.instance.space(space)), space, name, service.devices.kind(space), caller.may(TELL, space))


def make_own(instance: Instance, users: Users, devices: Devices) -> None:
    """Makes a space for each device that has none of its own."""
    for device in devices.all():
        if device.space is None:
            devices.settle(device.id, own_space(instance, users.needed(device.user), device).id)


def own_space(instance: Instance, user: User, device: Device) -> Space:
    """A new space for a device, with its name, or if that's taken, its user's name and its own."""
    names = [device.name, f"{user.name}-{device.name}"] if device.name else [f"{user.name}-device"]
    return instance.create_space(free_name(instance.space_folders(), *names), f"What's only for {device.label}: facts, decisions, procedures, and status.")


def write_down(clients: Clients, devices: Devices) -> None:
    """Has clients.yaml say which spaces each client on a device has, as devices.yaml gives them."""
    clients.match({client: device.gets(client) for device in devices.all() for client in device.clients})
