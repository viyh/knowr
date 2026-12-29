"""Who sent a request, worked out from its token or sign-in, and whether they may do what it asks."""

import hmac
from dataclasses import dataclass

from knowr.clients import Client, Clients, generate
from knowr.devices import Device, Devices
from knowr.permissions import CLIENT_TYPES, SHARE, needed
from knowr.sign_ins import SignIns
from knowr.users import Users, User

NOTHING, ANYONE, USER, ADMIN = "nothing", "anyone", "user", "admin"
"""What a route can need besides a permission: nothing at all, a token or sign-in of any kind, someone signed in, or
someone signed in who administers knowr."""


@dataclass(frozen=True)
class Caller:
    """A user who signed in, or a client, which acts for its user if it has one, on a device if its type is on one. One
    of knowr's own parts is neither, and can only read what every caller can. local says it came over the socket."""

    user: User | None = None
    client: Client | None = None
    local: bool = False
    device: Device | None = None

    def reaches(self, space: str) -> bool:
        """Whether the space exists as far as the caller can tell."""
        if self.client and not self.given(space):
            return False
        return bool(self.client and self.client.shared) or (self.user is not None and space in self.user.spaces)

    def given(self, space: str) -> tuple[str, ...]:
        """What a client was given in a space. One whose type is on a device has only the spaces that its device gets."""
        if CLIENT_TYPES[self.client.type].on_device and (self.device is None or space not in self.device.gets()):
            return ()
        return self.client.given(space)

    def may(self, need: str, space: str | None = None) -> bool:
        """Whether the caller has what a route needs, in a space if it's about one. What isn't, such as the folders to
        vacuum, is only for administrators, and the type of client that's for it."""
        if need in (NOTHING, ANYONE):
            return True
        if need == USER:
            return self.client is None and self.user is not None
        if need == ADMIN:
            return self.client is None and self.user is not None and self.user.admin
        if self.client and not (need in self.given(space) if space is not None else self.client.type == need):
            return False
        if space and not self.device_may(need, space):
            return False
        if self.client and self.client.shared:
            return True
        return self.user is not None and (self.user.admin if space is None else self.user.may(need, space))

    def device_may(self, need: str, space: str) -> bool:
        """Whether the device it's on, if it's on one, has what this needs in a space. How a device with a knowr of its
        own shares is set there, so what's set here doesn't limit it."""
        if self.device is None:
            return True
        has = self.device.spaces if need == SHARE else self.device.gets()
        return set(needed(need)).issubset(has.get(space, ()))

    def may_somewhere(self, need: str) -> bool:
        """Whether it may do something in any space it can reach."""
        if self.client and self.client.shared:
            return need in CLIENT_TYPES[self.client.type].most and need in self.client.permissions
        return self.user is not None and any(self.may(need, space) for space in self.user.spaces)

    @property
    def name(self) -> str:
        """What to call it in the service log."""
        return self.client.id if self.client else self.user.name if self.user else "-"


class Callers:
    """Finds who has a token or a sign-in. own_part is the token that knowr gives its own parts, for the
    socket, new at each start."""

    def __init__(self, users: Users, clients: Clients, devices: Devices, sign_ins: SignIns):
        self.users, self.clients, self.devices, self.sign_ins = users, clients, devices, sign_ins
        self.own_part = generate()

    def find(self, presented: str, local: bool) -> Caller | None:
        """Who sent this token or sign-in key, or None if it's no one's, or its user is gone. A sign-in key works only
        on the socket. A client that's on a device has only what that device gives it."""
        if local and hmac.compare_digest(presented.encode(), self.own_part.encode()):
            return Caller(local=local)
        if local and (signed_in := self.sign_ins.user(presented)):
            user = self.users.get(signed_in)
            return Caller(user, local=local) if user else None
        client = self.clients.verify(presented)
        if client is None:
            return None
        user = self.users.get(client.user) if client.user else None
        return Caller(user, client, local, self.devices.of(client.id)) if user or client.shared else None


