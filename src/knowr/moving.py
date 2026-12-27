"""The first start with users and clients: makes the owner, and gives each token and member from before a place."""

import logging

from knowr import files
from knowr.clients import Clients
from knowr.instance import Instance
from knowr.permissions import ASK, DISTILL, TELL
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
    spaces = instance.space_names()
    ids = {OWNER: users.add(OWNER, admin=True, spaces=dict.fromkeys(spaces, "manager"), priority=members.get(OWNER, {}).get("priority", 0), member=OWNER).id}
    named = {token["name"]: token["name"].split(".", 1)[0] if "." in token["name"] else OWNER for token in tokens}
    for member in sorted((set(members) | set(named.values())) - {OWNER}):
        theirs = [token for token in tokens if named[token["name"]] == member]
        roles = {space: "contributor" if any(token["scope"] == "write" and space in token["spaces"] for token in theirs) else "reader" for token in theirs for space in token["spaces"] if space in spaces}
        ids[member] = users.add(member, spaces=roles, priority=members.get(member, {}).get("priority", 0), member=member).id
    for token in tokens:
        member, name = named[token["name"]], token["name"]
        clients.bring(name if member == OWNER else name.split(".", 1)[1] or name, ids[member], token["sha256"], token["spaces"], GIVEN[token["scope"]], name)
    if tokens or members:
        log.info("brought over %d tokens and %d members; tokens.yaml and members.yaml aren't used any more", len(tokens), len(members))
