"""Clients: the programs that connect to knowr, each with an ID, a token, and permissions of its own, kept in
/data/clients.yaml. Every client but a distill one belongs to the user who added it."""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from knowr.ids import SPACE_ID, new_id
from knowr.list_file import ListFile
from knowr.permissions import CLIENT_TYPES, PERMISSIONS, RULES
from knowr.users import User

TOKEN = re.compile(r"knowr_[a-z2-7]{52}")
NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
HEADER = "# Programs that connect to knowr. It holds only SHA-256 hashes of their tokens. Manage them with knowr client.\n"
UNUSED = timedelta(days=90)
"""How long a client can go unused before its token stops working."""


class ClientError(Exception):
    """A change to clients that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class Client:
    """A program with a token: its user, and what it was given in which spaces, by their IDs, or in every space there is
    or will be. sender is what its sources were recorded under before clients had IDs. agent is which agent it is, by its
    preset's name, when it's known, and computer the name of the device it was on before devices had IDs."""

    id: str
    name: str
    type: str
    created: str
    sha256: str
    user: str | None = None
    spaces: tuple[str, ...] = ()
    every_space: bool = False
    permissions: tuple[str, ...] = ()
    expires: str | None = None
    last_used: str | None = None
    sender: str | None = None
    agent: str | None = None
    computer: str | None = None

    @property
    def shared(self) -> bool:
        """Whether it belongs to no user."""
        return CLIENT_TYPES[self.type].shared

    def covers(self, space: str) -> bool:
        """Whether this is one of the client's spaces. Only a shared client can have every one."""
        return space in self.spaces or (self.every_space and self.shared)

    def given(self, permission: str, space: str | None = None) -> bool:
        """Whether the client was given this, in this space if one is named, and its type can have it."""
        return permission in self.permissions and permission in CLIENT_TYPES[self.type].most and (space is None or self.covers(space))

    def expired(self, now: datetime) -> bool:
        """Whether the client's token has stopped working: its end date passed, or it went unused for too long."""
        return bool(self.expires and datetime.fromisoformat(self.expires) <= now) or datetime.fromisoformat(self.last_used or self.created) + UNUSED <= now

    def shown(self, names: Mapping[str, str]) -> dict:
        """What others can see of a client; never its token's hash. names has each space's name by its ID."""
        return {"id": self.id, "name": self.name, "type": self.type, "user": self.user, "spaces": sorted(names.get(space, space) for space in self.spaces), "every_space": self.every_space, "permissions": list(self.permissions), "agent": self.agent, "created": self.created, "expires": self.expires, "last_used": self.last_used}


def generate(prefix: str = "knowr_") -> str:
    """A new token: its prefix and 52 base32 characters, from 32 random bytes."""
    return prefix + base64.b32encode(secrets.token_bytes(32)).decode().rstrip("=").lower()


def digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Clients:
    """clients.yaml, read again whenever the file changes, and written in one step with mode 0600."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None):
        self._now = now or (lambda: datetime.now().astimezone())
        self._file = ListFile(path, "clients", HEADER)

    def all(self) -> list[Client]:
        return [_client(entry) for entry in self._file.read()]

    def verify(self, presented: str) -> Client | None:
        """The client with this token, or None if there's none or it has expired. Hashes are compared in
        constant time, every one each time. The day of the last use is kept."""
        if not TOKEN.fullmatch(presented):
            return None
        wanted, found = digest(presented), None
        for client in self.all():
            if hmac.compare_digest(client.sha256, wanted):
                found = client
        now = self._now()
        if found is None or found.expired(now):
            return None
        if found.last_used is None or datetime.fromisoformat(found.last_used).date() < now.date():
            self._use(found.id, now)
        return found

    def _use(self, client: str, now: datetime) -> None:
        with self._file.changing() as entries:
            for entry in entries:
                if entry["id"] == client:
                    entry["last_used"] = _stamp(now)

    def get(self, who: str, user: str | None = None) -> Client:
        """The client with this ID, or this name if only one has it among a user's clients, or everyone's."""
        clients = [client for client in self.all() if user is None or client.user == user]
        found = [client for client in clients if client.id == who] or [client for client in clients if client.name == who]
        if not found:
            raise ClientError(f"there's no client {who!r}")
        if len(found) > 1:
            raise ClientError(f"more than one client is named {who!r}; use its ID: {', '.join(client.id for client in found)}")
        return found[0]

    def add(
        self,
        name: str,
        type: str,
        user: str | None,
        spaces: Iterable[str] = (),
        permissions: Iterable[str] | None = None,
        *,
        every_space: bool = False,
        expires: str | None = None,
        token: str | None = None,
        sender: str | None = None,
        agent: str | None = None,
    ) -> tuple[Client, str]:
        """Adds a client, and returns it with its token, which knowr never shows again. token gives one made before."""
        token = token or generate()
        if not TOKEN.fullmatch(token):
            raise ClientError("that isn't a knowr token; make one with knowr client generate")
        client = Client(
            new_id("c"), name, type, _stamp(self._now()), digest(token), user, tuple(sorted(set(spaces))), every_space,
            _in_order(CLIENT_TYPES[type].given if permissions is None and type in CLIENT_TYPES else permissions or ()), expires, sender=sender, agent=agent,
        )  # fmt: skip
        self._check(client)
        self._check_spaces(client)
        with self._file.changing() as entries:
            self._check_free(client, entries)
            entries.append(_entry(client))
        return client, token

    def check(self, name: str, type: str, user: str | None, permissions: Iterable[str], *, expires: str | None = None, agent: str | None = None, **_: object) -> None:
        """Raises if add() would for this client, whatever its spaces are."""
        client = Client("", name, type, _stamp(self._now()), "", user, permissions=_in_order(permissions), expires=expires, agent=agent)
        self._check(client)
        self._check_free(client, self._file.read())

    def match(self, spaces: Mapping[str, Collection[str]]) -> None:
        """Gives clients these spaces, by their IDs, in place of the ones they have. One that would have none stays."""
        held = {client.id: client.spaces for client in self.all()}
        changed = {client: sorted(found) for client, found in spaces.items() if found and client in held and tuple(sorted(found)) != held[client]}
        if changed:
            with self._file.changing() as entries:
                for entry in entries:
                    entry["spaces"] = changed.get(entry["id"], entry.get("spaces"))
                entries[:] = [_entry(_client(entry)) for entry in entries]

    def rule_presets(self, beside: Collection[str], user: User | None, space: str) -> frozenset[str]:
        """The presets whose files can set rules in a space, when a vacuum of the user's sends them: those of the
        user's agents beside it on its device, by their IDs, that may set rules there."""
        if user is None or not user.may(RULES, space):
            return frozenset()
        now = self._now()
        return frozenset(
            client.agent for client in self.all()
            if client.agent and client.id in beside and client.user == user.id and client.given(RULES, space) and not client.expired(now)
        )  # fmt: skip

    def bring(self, name: str, user: str, sha256: str, spaces: Iterable[str], permissions: Iterable[str], sender: str) -> None:
        """Adds an agent from its token's hash, and what its sources were recorded under."""
        client = Client(new_id("c"), self.free_name(name, user), "agent", _stamp(self._now()), sha256, user, tuple(spaces), permissions=_in_order(permissions), sender=sender)
        self._check(client)
        self._check_spaces(client)
        with self._file.changing() as entries:
            entries.append(_entry(client))

    def free_name(self, name: str, user: str | None) -> str:
        """The name, or with a number after it if a client of this user has it already."""
        taken = {client.name for client in self.all() if client.user == user}
        return next(tried for number in range(1, len(taken) + 2) if (tried := name if number == 1 else f"{name}-{number}") not in taken)

    def has(self, client: str, token: str) -> bool:
        """Whether this is the client's token."""
        return any(held.id == client and hmac.compare_digest(held.sha256, digest(token)) for held in self.all())

    def regenerate(self, client: str, token: str | None = None) -> str:
        """Gives a client a new token in place of the one it has, and returns it. token gives one made before."""
        token = token or generate()
        with self._file.changing() as entries:
            entry = next((entry for entry in entries if entry["id"] == client), None)
            if entry is None:
                raise ClientError(f"there's no client {client!r}")
            entry.update(sha256=digest(token), last_used=_stamp(self._now()))
        return token

    def change(self, client: str, permissions: Iterable[str] | None = None, spaces: Iterable[str] | None = None, every_space: bool = False) -> Client:
        """Gives a client these permissions, or these spaces or every space, in place of the ones it has. Its token stays."""
        with self._file.changing() as entries:
            at = next((at for at, entry in enumerate(entries) if entry["id"] == client), None)
            if at is None:
                raise ClientError(f"there's no client {client!r}")
            changed = _client(entries[at])
            if permissions is not None:
                changed = replace(changed, permissions=_in_order(permissions))
            if spaces is not None or every_space:
                changed = replace(changed, spaces=tuple(sorted(set(spaces or ()))), every_space=every_space)
            self._check(changed)
            self._check_spaces(changed)
            entries[at] = _entry(changed)
        return changed

    def remove(self, *ids: str) -> None:
        """Takes clients out, so their tokens stop working at the next request."""
        with self._file.changing() as entries:
            entries[:] = [entry for entry in entries if entry["id"] not in ids]

    def _check(self, client: Client) -> None:
        if client.type not in CLIENT_TYPES:
            raise ClientError(f"a client's type is one of {', '.join(CLIENT_TYPES)}")
        kind = CLIENT_TYPES[client.type]
        if not NAME.fullmatch(client.name):
            raise ClientError(f"{client.name!r} isn't a name knowr can use: lowercase letters, digits, dots, and dashes, at most 64")
        if client.agent and not NAME.fullmatch(client.agent):
            raise ClientError(f"{client.agent!r} isn't a name knowr can use for an agent: lowercase letters, digits, dots, and dashes, at most 64")
        if extra := [one for one in client.permissions if one not in kind.most]:
            raise ClientError(f"a client of type {client.type} can't have {', '.join(extra)}; it can have {', '.join(kind.most)}")
        if not client.permissions:
            raise ClientError("a client needs at least one permission")
        if kind.shared != (client.user is None):
            raise ClientError(f"a client of type {client.type} {'belongs to no user' if kind.shared else 'needs a user'}")
        if kind.dated and not client.expires:
            raise ClientError(f"a client of type {client.type} needs an end date")
        if client.expires:
            try:
                end = datetime.fromisoformat(client.expires)
            except ValueError:
                end = None
            if end is None or end.tzinfo is None:
                raise ClientError(f"{client.expires!r} isn't a time with its zone, such as 2026-03-04T08:00:00Z")
            if end <= self._now():
                raise ClientError("the end date has passed")

    def _check_spaces(self, client: Client) -> None:
        if client.every_space and not client.shared:
            raise ClientError(f"a client of type {client.type} can't have every space; name the ones it can use")
        if client.every_space and client.spaces:
            raise ClientError("give a client some spaces or every space, not both")
        if not client.every_space and not client.spaces:
            raise ClientError("a client needs at least one space")
        for space in client.spaces:
            if not SPACE_ID.fullmatch(space):
                raise ClientError(f"{space!r} isn't a space's ID")

    def _check_free(self, client: Client, entries: list[dict]) -> None:
        if any((entry["name"], entry.get("user")) == (client.name, client.user) for entry in entries):
            raise ClientError(f"there's already a client named {client.name!r}")


def _client(entry: dict) -> Client:
    return Client(**{**entry, "spaces": tuple(entry.get("spaces") or ()), "permissions": tuple(entry["permissions"])})


def _in_order(permissions: Iterable[str]) -> tuple[str, ...]:
    """The permissions, each once, in the order they're shown, with any that knowr doesn't know last."""
    given = set(permissions)
    return tuple([one for one in PERMISSIONS if one in given] + sorted(given - set(PERMISSIONS)))


def _entry(client: Client) -> dict:
    return {name: list(value) if isinstance(value, tuple) else value for name, value in vars(client).items() if value not in (None, (), False)}


def _stamp(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()
