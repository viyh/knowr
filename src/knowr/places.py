"""The spaces that a question is answered from when it names none, in the order their rules come. Each device has a space
of its own, which is made with it."""

from dataclasses import dataclass, replace
from datetime import datetime
from typing import TYPE_CHECKING

from knowr.callers import Caller
from knowr.copies import CopyIndex
from knowr.devices import Device, Devices
from knowr.index import Index
from knowr.instance import Instance, Space, free_name
from knowr.permissions import ASK
from knowr.users import User, Users

if TYPE_CHECKING:
    from knowr.links import Copy
    from knowr.service import Service
    from knowr.shared import SharedSpace

KINDS = ("device", "shared", "user")
"""The kinds of space, in the order their rules come."""


@dataclass(frozen=True)
class Place:
    """A space that a caller asks, or a copy of one. rules says whether its rules are rules here. For a copy, kept_on says
    which device keeps it, and checked when that one last said it's current. shared_by has the ID that the space's sources
    have for the asking device, when its own space is asked too: what the space has only from there is left out."""

    index: Index
    id: str
    name: str
    kind: str
    rules: bool = True
    kept_on: str | None = None
    checked: datetime | None = None
    shared_by: str | None = None

    @property
    def read_only(self) -> bool:
        """Whether its claims are changed only where they come from: in a shared space, or a copy."""
        return isinstance(self.index, CopyIndex)


def reads(service: "Service", caller: Caller) -> list[Place]:
    """What a client on a device asks when it names no space: every space it may ask there, the device's own first, then
    shared ones by name, then the user's own, with the copies of other knowrs' in their places. Anyone else asks their
    default, so there's none here. What the device shared itself is found in its own space, so it's left out of the rest."""
    if caller.client is None or caller.device is None:
        return []
    found = [place(service, service.instance.space(space)) for space in service.instance.spaces() if caller.may(ASK, space)]
    more = [shared(service, space) for space in service.shared.all() if caller.may(ASK, space.id)] + [copied(copy) for copy in service.copies(caller)]
    if any(one.id == caller.device.space for one in found):
        more = [replace(one, shared_by=one.index.space.copied_for or caller.device.id) for one in more]
    return sorted(found + more, key=lambda one: (KINDS.index(one.kind), one.name))


def place(service: "Service", space: Space) -> Place:
    """A space as it's asked."""
    return Place(service.index(space), space.id, space.name, service.devices.kind(space.id))


def shared(service: "Service", space: "SharedSpace") -> Place:
    """A shared space that this knowr keeps, where nothing is a rule."""
    return Place(service.exchange.index(space), space.id, space.name, "shared", rules=False)


def copied(copy: "Copy") -> Place:
    """A copy of another knowr's space, which nothing here can tell. Only the user's own can have rules."""
    space = copy.index.space
    return Place(copy.index, space.id, space.name, space.kind, copy.link.rules and space.kind == "user", space.kept_on, copy.index.checked)


def make_own(instance: Instance, users: Users, devices: Devices) -> None:
    """Makes a space for each device that has none of its own."""
    for device in devices.all():
        if device.space is None:
            devices.set_up(device.id, own_space(instance, users.needed(device.user), device).id)


def own_name(instance: Instance, user: User, device: str | None) -> str:
    """What a new space for a device is called: the device's name, or if that's taken, its user's name and its own."""
    return free_name(instance.space_folders(), *([device, f"{user.name}-{device}"] if device else [f"{user.name}-device"]))


def own_space(instance: Instance, user: User, device: Device) -> Space:
    """A new space for a device."""
    return instance.create_space(own_name(instance, user, device.name), f"What's only for {device.label}: facts, decisions, procedures, and status.")
