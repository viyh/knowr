"""Who sent a request, worked out from its token or sign-in, and whether they may do what it asks."""

import hmac
from dataclasses import dataclass

from knowr.clients import Client, Clients, generate
from knowr.sign_ins import SignIns
from knowr.users import Users, User

NOTHING, ANYONE, USER, ADMIN = "nothing", "anyone", "user", "admin"
"""What a route can need besides a permission: nothing at all, a token or sign-in of any kind, someone signed in, or
someone signed in who administers knowr."""


@dataclass(frozen=True)
class Caller:
    """A user who signed in, or a client, which acts for its user if it has one. One of knowr's own parts is neither,
    and can only read what every caller can. local says it came over the socket, and no_token that it came there with
    neither a token nor a sign-in, as the owner."""

    user: User | None = None
    client: Client | None = None
    local: bool = False
    no_token: bool = False

    def reaches(self, space: str) -> bool:
        """Whether the space exists as far as the caller can tell."""
        if self.no_token:
            return True
        if self.client and not self.client.covers(space):
            return False
        return bool(self.client and self.client.shared) or (self.user is not None and space in self.user.spaces)

    def may(self, need: str, space: str | None = None) -> bool:
        """Whether the caller has what a route needs, in a space if it's about one. What isn't, such as the folders to
        vacuum, is only for administrators, and the type of client that's for it."""
        if need in (NOTHING, ANYONE) or self.no_token:
            return True
        if need == USER:
            return self.client is None and self.user is not None
        if need == ADMIN:
            return self.client is None and self.user is not None and self.user.admin
        if self.client and not (self.client.given(need, space) and (space is not None or self.client.type == need)):
            return False
        if self.client and self.client.shared:
            return True
        return self.user is not None and (self.user.admin if space is None else self.user.may(need, space))

    @property
    def spaces(self) -> tuple[str, ...]:
        """The spaces it can reach, for one that doesn't have every space."""
        if self.client and self.client.shared:
            return self.client.spaces
        roles = tuple(self.user.spaces) if self.user else ()
        return tuple(space for space in self.client.spaces if space in roles) if self.client else roles

    def may_somewhere(self, need: str) -> bool:
        """Whether it may do something in any space it can reach."""
        if self.client and self.client.shared:
            return self.client.given(need)
        return any(self.may(need, space) for space in self.spaces)

    @property
    def name(self) -> str:
        """What to call it in the service log."""
        return self.client.id if self.client else self.user.name if self.user and not self.no_token else "-"


class Callers:
    """Finds who has a token or a sign-in. own_part is the token that knowr gives its own parts, for the
    socket, new at each start."""

    def __init__(self, users: Users, clients: Clients, sign_ins: SignIns):
        self.users, self.clients, self.sign_ins = users, clients, sign_ins
        self.own_part = generate()

    def find(self, presented: str, local: bool) -> Caller | None:
        """Who sent this token or sign-in key, or None if it's no one's, or its user is gone. A sign-in key works only
        on the socket."""
        if local and hmac.compare_digest(presented.encode(), self.own_part.encode()):
            return Caller(local=local)
        if local and (signed_in := self.sign_ins.user(presented)):
            user = self.users.get(signed_in)
            return Caller(user, local=local) if user else None
        client = self.clients.verify(presented)
        if client is None:
            return None
        user = self.users.get(client.user) if client.user else None
        return Caller(user, client, local) if user or client.shared else None

    def owner(self) -> Caller:
        """Whoever is on the socket with neither, for as long as it answers them."""
        return Caller(self.users.owner(), local=True, no_token=True)


