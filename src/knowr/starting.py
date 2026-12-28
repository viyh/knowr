"""What each start makes sure of: that there's an owner, a device that knowr runs on, and a space for each device, and that
a device that was being renamed has all of its clients' new names."""

import logging

from knowr import settings
from knowr.clients import Clients
from knowr.devices import Devices
from knowr.instance import FIRST_SPACE, RESERVED, Instance, free_name
from knowr.places import make_own
from knowr.users import OWNER, Users

log = logging.getLogger("knowr.starting")


def make_owner(instance: Instance, users: Users) -> None:
    """Makes the owner if there's no one yet, who can sign in once setup gives them a password."""
    if not users.all():
        spaces = {name: space for space, name in instance.spaces().items()}
        users.add(OWNER, admin=True, spaces=dict.fromkeys(spaces.values(), "manager"), default_space=spaces.get(FIRST_SPACE), member=OWNER)


def make_devices(instance: Instance, users: Users, devices: Devices, name: str | None = None) -> None:
    """Makes the device that knowr runs on, with this name if it has none, and gives each device that has no space of its
    own one. For the one that knowr runs on, that's its owner's default space, unless someone else has a role in it."""
    owner = users.owner()
    if owner is None:
        return
    for space in [instance.space(space) for space, called in instance.spaces().items() if called in RESERVED]:
        with space.repo.write_lock():
            settings.vacuum_by_id(instance, space)
            renamed = instance.rename_space(space, free_name(instance.space_folders(), space.name))
        log.warning("renamed the space %s to %s, since %s always means your own %s's space", space.name, renamed.name, space.name, space.name)
    here, default = devices.own(owner.id, name), owner.default_space
    if here.space is None and default in instance.spaces() and default not in devices.owned() and not any(default in user.spaces for user in users.all() if user.id != owner.id):
        devices.set_up(here.id, default)
    make_own(instance, users, devices)


def finish_renames(clients: Clients, devices: Devices) -> None:
    """Gives the clients on each device that was renamed the names they still get."""
    for device in devices.all():
        if device.renaming:
            clients.rename(device.renaming)
            devices.renamed(device.id)
