"""The random, permanent IDs of spaces, users, clients, devices, links, and terms."""

import re
import secrets

LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"
SPACE_ID = re.compile(r"s_[a-z0-9]{12}")
TERM_ID = re.compile(r"t_[a-z0-9]{12}")


def new_id(kind: str) -> str:
    """A random, permanent ID: s_ for a space, u_ for a user, c_ for a client, d_ for a device, l_
    for a link, t_ for a term."""
    return f"{kind}_{''.join(secrets.choice(LETTERS) for _ in range(12))}"
