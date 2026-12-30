"""What a request can need, and the most that each type of client, each device in a space, and each role there can have.

A request is allowed when its client was given what it needs, the client's type can have it, and both the client's device
and its user may do it in that space. A user who signed in needs only the last."""

from collections.abc import Iterable
from dataclasses import dataclass

ASK, VIEW, TELL, DISTILL, DECIDE, SETTINGS, ERASE = "ask", "view", "tell", "distill", "decide", "settings", "erase"
VACUUM = "vacuum"
"""Sending files with where each came from, which only the vacuum does."""
RULES = "rules"
"""Setting rules: what a client with this tells knowr can be a standing rule, which every agent starts with."""
COPY = "copy"
"""Fetching a copy of a space, which only another knowr does."""
SHARE = "share"
"""Sending a shared space the pages that a device shares there, which only another knowr does."""
PERMISSIONS = (ASK, TELL, DISTILL, RULES, VACUUM, COPY, SHARE)
"""What a client can be given, in the order it's shown."""
IN_SPACE = (ASK, TELL)
"""What a device can be given in a space. In its own, it always has both."""
NEEDS = {VIEW: (ASK,), COPY: (ASK,), DISTILL: (ASK, TELL), RULES: (TELL,), VACUUM: (TELL,), SHARE: (TELL,)}
"""What each of the others needs of a client's device and its user in a space."""

ROLES = {
    "reader": frozenset({ASK, VIEW}),
    "contributor": frozenset({ASK, VIEW, TELL, DISTILL}),
    "reviewer": frozenset({ASK, VIEW, TELL, DISTILL, DECIDE}),
    "manager": frozenset({ASK, VIEW, TELL, DISTILL, DECIDE, SETTINGS, ERASE}),
}
"""What a user may do in a space, by their role in it."""


@dataclass(frozen=True)
class ClientType:
    """What a new client of a type gets unless it's told otherwise, and the most it can have, which nothing gives it
    more than. A shared one belongs to no user, so only an administrator adds it, and it can have every space. A dated
    one always has an end date, one on_device runs on one of its user's devices, and part is what it reports on for the
    Health page."""

    given: tuple[str, ...]
    most: tuple[str, ...]
    shared: bool = False
    dated: bool = False
    on_device: bool = False
    part: str | None = None


LINK = "link"
"""The type of client that another knowr is."""
CLIENT_TYPES = {
    "agent": ClientType((ASK, TELL), (ASK, TELL, DISTILL, RULES), on_device=True, part="mcp"),
    "automation": ClientType((ASK,), (ASK, TELL), dated=True),
    "vacuum": ClientType((VACUUM,), (VACUUM,), on_device=True, part="vacuum"),
    "distill": ClientType((DISTILL,), (DISTILL,), shared=True, part="distill"),
    LINK: ClientType((COPY, SHARE), (COPY, SHARE), on_device=True),
}


def needed(permission: str) -> tuple[str, ...]:
    """All that a permission needs of a client's device and its user in a space."""
    return NEEDS.get(permission, (permission,))


def role_allows(role: str | None, permission: str) -> bool:
    """Whether a user with this role in a space may do this there, or have a client do it."""
    return role is not None and ROLES[role].issuperset(needed(permission))


def in_space(permissions: Iterable[str]) -> tuple[str, ...]:
    """What a device is given in a space for a client that may do this: to ask, and to tell if anything needs it."""
    return IN_SPACE if any(TELL in needed(one) for one in permissions) else (ASK,)
