"""The first start with users, clients, and devices: makes the owner, and gives each token, member, and client from
before a place."""

import logging

from knowr import files, settings
from knowr.clients import Clients
from knowr.connect import short_name
from knowr.devices import Devices
from knowr.instance import FIRST_SPACE, RESERVED, Instance, free_name
from knowr.permissions import ASK, CLIENT_TYPES, DISTILL, TELL, in_space
from knowr.places import own_space
from knowr.users import OWNER, Users

log = logging.getLogger("knowr.moving")
GIVEN = {"read": (ASK,), "write": (ASK, TELL, DISTILL)}


def start(instance: Instance, users: Users, clients: Clients) -> None:
    """Makes the owner if there's no one yet, who can sign in once setup gives them a password. A token from tokens.yaml
    becomes a client with what it could do, and a member from members.yaml or a token's name becomes a user. The old
    files stay as they are, and aren't read again."""
    if users.all():
        return
    tokens = files.load_yaml(instance.tokens_file, "tokens")["tokens"] if instance.tokens_file.is_file() else []
    members = (files.load_yaml(instance.members_file, "members")["members"] or {}) if instance.members_file.is_file() else {}
    spaces = {name: space for space, name in instance.spaces().items()}
    ids = {OWNER: users.add(OWNER, admin=True, spaces=dict.fromkeys(spaces.values(), "manager"), default_space=spaces.get(FIRST_SPACE), priority=members.get(OWNER, {}).get("priority", 0), member=OWNER).id}
    named = {token["name"]: token["name"].split(".", 1)[0] if "." in token["name"] else OWNER for token in tokens}
    for member in sorted((set(members) | set(named.values())) - {OWNER}):
        theirs = [token for token in tokens if named[token["name"]] == member]
        roles = {spaces[space]: "contributor" if any(token["scope"] == "write" and space in token["spaces"] for token in theirs) else "reader" for token in theirs for space in token["spaces"] if space in spaces}
        ids[member] = users.add(member, spaces=roles, priority=members.get(member, {}).get("priority", 0), member=member).id
    brought = 0
    for token in tokens:
        member, name = named[token["name"]], token["name"]
        if given := [spaces[space] for space in token["spaces"] if space in spaces]:
            clients.bring(name if member == OWNER else name.split(".", 1)[1] or name, ids[member], token["sha256"], dict.fromkeys(given, GIVEN[token["scope"]]), name)
            brought += 1
        else:
            log.warning("left out the token %s, since its spaces are gone", name)
    if tokens or members:
        log.info("brought over %d tokens and %d members; tokens.yaml and members.yaml aren't used any more", brought, len(members))


def place(instance: Instance, users: Users, clients: Clients, devices: Devices, name: str | None = None) -> None:
    """Makes the device that knowr runs on, with this name, and puts each client that isn't on a device on one: its
    user's with the name of the computer it was on, or if that's not known, the one that knowr runs on. The first time,
    with no name, knowr's own is the only computer that the owner's clients were on. Then each device that has no space
    of its own gets one."""
    everyone, owner = {user.id: user for user in users.all()}, users.owner()
    if owner is None:
        return
    for space in [instance.space(space) for space, called in instance.spaces().items() if called in RESERVED]:
        with space.repo.write_lock():
            settings.vacuum_by_id(instance, space)
            renamed = instance.rename_space(space, free_name(instance.space_folders(), space.name))
        log.warning("renamed the space %s to %s, since %s always means your own %s's space", space.name, renamed.name, space.name, space.name)
    placed = {client for device in devices.all() for client in device.clients}
    waiting = [client for client in clients.all() if CLIENT_TYPES[client.type].on_device and client.id not in placed and client.user in everyone]
    computers = {short_name(client.computer or "") for client in waiting if client.user == owner.id} - {""}
    if name is None and len(computers) == 1 and not devices.all(removed=True):
        [name] = computers
    devices.own(owner.id, name)
    for client in waiting:
        devices.put(client.id, devices.made(everyone[client.user], short_name(client.computer or "") or None).id)
    _share(instance, users, clients, devices)


def _share(instance: Instance, users: Users, clients: Clients, devices: Devices) -> None:
    """Gives each device that has no space of its own one, and the others that the clients on it had, with what they could
    do there. The owner's default space becomes the own space of the device that knowr runs on. If others have it
    too, it's shared, and if only their own other devices do, it's the owner's own. That device is the last, so this
    starts over if it's stopped."""
    names, held, owner = instance.spaces(), {client.id: client for client in clients.all()}, users.owner()
    waiting = sorted((device for device in devices.all() if device.space is None), key=lambda device: device.here)
    had = {device.id: {client: [space for space in held[client].spaces if space in names] for client in device.clients if client in held} for device in waiting}
    own = None
    if waiting and waiting[-1].here:
        own = default = owner.default_space if owner.default_space in names else next(iter(names)) if len(names) == 1 else None
        if any(default in user.spaces for user in users.all() if user.id != owner.id):
            own = None
        elif default in devices.owned() or any(default in spaces for device in waiting[:-1] for spaces in had[device.id].values()):
            own = None
            if devices.user_space(owner.id) is None:
                devices.give_user(owner.id, default)
        if default and own is None:
            settings.vacuum_by_id(instance, instance.space(default), unnamed=True)
    for device in waiting:
        gets: dict[str, tuple[str, ...]] = {}
        for client, spaces in had[device.id].items():
            for space in spaces:
                if space == own or devices.of_space(space) is None:
                    gets[space] = max(gets.get(space, ()), in_space(held[client].spaces[space]), key=len)
        space = own if device.here and own else own_space(instance, users.needed(device.user), device).id
        everything = {*gets, own} if space == own else set(gets)
        devices.set_up(device.id, space, {given: permissions for given, permissions in gets.items() if given != space})
        for client in [client for client, spaces in had[device.id].items() if everything <= set(spaces)]:
            clients.change(client, {}, held[client].permissions, reset=True)
