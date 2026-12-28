"""The random, permanent IDs of spaces, users, clients, devices, and links."""

import re
import secrets

LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"
SPACE_ID = re.compile(r"s_[a-z0-9]{12}")


def new_id(kind: str) -> str:
    """A random, permanent ID: s_ for a space, u_ for a user, c_ for a client, d_ for a device, l_
    for a link."""
    return f"{kind}_{''.join(secrets.choice(LETTERS) for _ in range(12))}"
