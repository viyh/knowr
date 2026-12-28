"""Clients: the programs that connect to knowr, each with an ID, a token, and permissions of its own, kept in
/data/clients.yaml. Every client but a distill one belongs to the user who added it."""

import base64
import hashlib
import hmac
import re
import secrets
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path

from knowr.ids import new_id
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
    """A program with a token: its user, and what it was given in each space, by its ID. every_space is what it was given
    in the spaces that aren't in spaces, new ones too. agent is which agent it is, by its preset's
    name, when it's known."""

    id: str
    name: str
    type: str
    created: str
    sha256: str
    user: str | None = None
    spaces: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    every_space: tuple[str, ...] = ()
    expires: str | None = None
    last_used: str | None = None
    agent: str | None = None

    @property
    def shared(self) -> bool:
        """Whether it belongs to no user."""
        return CLIENT_TYPES[self.type].shared

    @property
    def permissions(self) -> tuple[str, ...]:
        """All that it was given in any space."""
        return _in_order(one for given in (*self.spaces.values(), self.every_space) for one in given)

    def given(self, space: str) -> tuple[str, ...]:
        """What the client was given in a space, as far as its type can have it."""
        return tuple(one for one in self.spaces.get(space, self.every_space) if one in CLIENT_TYPES[self.type].most)

    def expired(self, now: datetime) -> bool:
        """Whether the client's token has stopped working: its end date passed, or it went unused for too long."""
        return bool(self.expires and datetime.fromisoformat(self.expires) <= now) or datetime.fromisoformat(self.last_used or self.created) + UNUSED <= now

    def shown(self, names: Mapping[str, str]) -> dict:
        """What others can see of a client; never its token's hash. names has each space's name by its ID."""
        return {"id": self.id, "name": self.name, "type": self.type, "user": self.user, "spaces": {names[space]: list(given) for space, given in sorted(self.spaces.items(), key=lambda one: names.get(one[0], "")) if space in names}, "every_space": list(self.every_space), "agent": self.agent, "created": self.created, "expires": self.expires, "last_used": self.last_used}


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
        spaces: Mapping[str, Iterable[str]] | None = None,
        every_space: Iterable[str] = (),
        *,
        expires: str | None = None,
        token: str | None = None,
        agent: str | None = None,
    ) -> tuple[Client, str]:
        """Adds a client, and returns it with its token, which knowr never shows again. token gives one made before."""
        token = token or generate()
        if not TOKEN.fullmatch(token):
            raise ClientError("that isn't a knowr token; make one with knowr client generate")
        client = Client(
            new_id("c"), name, type, _stamp(self._now()), digest(token), user,
            _each(spaces or {}), _in_order(every_space), expires, agent=agent,
        )  # fmt: skip
        self._check(client)
        with self._file.changing() as entries:
            self._check_free(client, entries)
            entries.append(_entry(client))
        return client, token

    def check(self, name: str, type: str, user: str | None, spaces: Mapping[str, Iterable[str]] | None = None, every_space: Iterable[str] = (), *, expires: str | None = None, agent: str | None = None, **_: object) -> None:
        """Raises if add() would for this client. Its spaces can be named in any way."""
        client = Client("", name, type, _stamp(self._now()), "", user, _each(spaces or {}), _in_order(every_space), expires=expires, agent=agent)
        self._check(client)
        self._check_free(client, self._file.read())

    def rule_presets(self, beside: Collection[str], user: User | None, space: str) -> frozenset[str]:
        """The presets whose files can set rules in a space, when a vacuum of the user's sends them: those of the
        user's agents beside it on its device, by their IDs, that may set rules there."""
        if user is None or not user.may(RULES, space):
            return frozenset()
        now = self._now()
        return frozenset(
            client.agent for client in self.all()
            if client.agent and client.id in beside and client.user == user.id and RULES in client.given(space) and not client.expired(now)
        )  # fmt: skip

    def free_name(self, name: str, user: str | None) -> str:
        """The name, or with a number after it if a client of this user has it already, cut to what a name can have."""
        taken = {client.name for client in self.all() if client.user == user}
        tried = [name[:64].rstrip("-."), *(f"{name[:59].rstrip('-.')}-{number}" for number in range(2, len(taken) + 3))]
        return next(name for name in tried if name not in taken)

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

    def change(self, client: str, spaces: Mapping[str, Iterable[str]], every_space: Iterable[str] | None = None, now: Iterable[str] = (), reset: bool = False) -> Client:
        """Gives a client these permissions in each of these spaces, and leaves the others. every_space is what it gets in
        the spaces that aren't set. The ones there are now keep what it has there. With reset, it loses what was set for
        each first. Its token stays."""
        with self._file.changing() as entries:
            at = next((at for at, entry in enumerate(entries) if entry["id"] == client), None)
            if at is None:
                raise ClientError(f"there's no client {client!r}")
            held = _client(entries[at])
            kept = {} if reset else held.spaces if every_space is None else {**dict.fromkeys(now, held.every_space), **held.spaces}
            changed = replace(held, spaces={**kept, **_each(spaces)}, every_space=held.every_space if every_space is None else _in_order(every_space))
            self._check(changed)
            entries[at] = _entry(changed)
        return changed

    def renamed(self, ids: Collection[str], before: str | None, after: str) -> dict[str, str]:
        """The names that these clients get when their device's name changes, by their IDs: those that start with it, or
        all if it had none. Raises if one can't have its new name."""
        clients = self.all()
        found = {client.id: on_device(client.name.removeprefix(f"{before}-"), after) for client in clients if client.id in ids and (before is None or client.name.startswith(f"{before}-"))}
        users, taken = {client.id: client.user for client in clients}, {(client.user, client.name) for client in clients if client.id not in found}
        for client, name in found.items():
            _check_name(name)
            if (users[client], name) in taken:
                raise ClientError(f"there's already a client named {name!r}")
        return found

    def rename(self, names: Mapping[str, str]) -> None:
        """Gives clients these names, by their IDs."""
        with self._file.changing() as entries:
            for entry in entries:
                entry["name"] = names.get(entry["id"], entry["name"])

    def remove(self, *ids: str) -> None:
        """Takes clients out, so their tokens stop working at the next request."""
        with self._file.changing() as entries:
            entries[:] = [entry for entry in entries if entry["id"] not in ids]

    def _check(self, client: Client) -> None:
        if client.type not in CLIENT_TYPES:
            raise ClientError(f"a client's type is one of {', '.join(CLIENT_TYPES)}")
        kind = CLIENT_TYPES[client.type]
        _check_name(client.name)
        if client.agent and not NAME.fullmatch(client.agent):
            raise ClientError(f"{client.agent!r} isn't a name knowr can use for an agent: lowercase letters, digits, dots, and dashes, at most 64")
        if extra := [one for one in client.permissions if one not in kind.most]:
            raise ClientError(f"a client of type {client.type} can't have {', '.join(extra)}; it can have {', '.join(kind.most)}")
        if not client.permissions:
            raise ClientError("a client needs at least one permission in a space")
        if client.every_space and not (kind.shared or kind.on_device):
            raise ClientError(f"a client of type {client.type} can't have every space; name the ones it can use")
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

    def _check_free(self, client: Client, entries: list[dict]) -> None:
        if any((entry["name"], entry.get("user")) == (client.name, client.user) for entry in entries):
            raise ClientError(f"there's already a client named {client.name!r}")


def on_device(name: str, device: str | None) -> str:
    """What a client is named: its device's name, if that has one, then its own."""
    return f"{device}-{name}" if device else name


def _check_name(name: str) -> None:
    if not NAME.fullmatch(name):
        raise ClientError(f"{name!r} isn't a name knowr can use: lowercase letters, digits, dots, and dashes, at most 64")


def _client(entry: dict) -> Client:
    spaces = {space["id"]: tuple(space["permissions"]) for space in entry.get("spaces") or ()}
    return Client(**{**entry, "spaces": spaces, "every_space": tuple(entry.get("every_space") or ())})


def _each(spaces: Mapping[str, Iterable[str]]) -> dict[str, tuple[str, ...]]:
    return {space: _in_order(permissions) for space, permissions in spaces.items()}


def _in_order(permissions: Iterable[str]) -> tuple[str, ...]:
    """The permissions, each once, in the order they're shown, with any that knowr doesn't know last."""
    given = set(permissions)
    return tuple([one for one in PERMISSIONS if one in given] + sorted(given - set(PERMISSIONS)))


def _entry(client: Client) -> dict:
    kept = {name: list(value) if isinstance(value, tuple) else value for name, value in vars(client).items() if value not in (None, (), {})}
    if client.spaces:
        kept["spaces"] = [{"id": space, "permissions": list(permissions)} for space, permissions in client.spaces.items()]
    return kept


def _stamp(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()
