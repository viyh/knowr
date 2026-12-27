"""Users: who can sign in, and what each may do, kept in /data/users.yaml."""

import re
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

import yaml

from knowr import edit, files
from knowr.instance import SPACE_ID, new_id
from knowr.permissions import ROLES, role_allows

NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,63}")
HEADER = "# Users who can sign in to knowr. Manage them with knowr user.\n"
MOST = 1000
OWNER = "local"
"""The owner's first name in knowr, and who a source belongs to if nothing says who sent it."""


class UserError(Exception):
    """A change to users that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class User:
    """Someone who can sign in: whether they administer knowr, their role in each space, by its ID, the space they use
    when they name none, and the weight they add in a dispute. member is what their sources were recorded under before
    users had IDs."""

    id: str
    name: str
    created: str
    password: str | None = None
    admin: bool = False
    spaces: dict[str, str] = field(default_factory=dict)
    default_space: str | None = None
    priority: int = 0
    member: str | None = None

    def may(self, permission: str, space: str) -> bool:
        return role_allows(self.spaces.get(space), permission)

    def shown(self, names: Mapping[str, str]) -> dict:
        """What others can see of a user; never the password's hash. names has each space's name by its ID."""
        spaces = {names.get(space, space): role for space, role in self.spaces.items()}
        return {
            "id": self.id, "name": self.name, "admin": self.admin, "spaces": spaces, "default_space": self.default_space and names.get(self.default_space, self.default_space),
            "priority": self.priority, "created": self.created, "can_sign_in": self.password is not None,
        }  # fmt: skip


class Users:
    """users.yaml, read again whenever the file changes, and written in one step with mode 0600. owned gives whose each
    space that's a user's own or a device's is, by their IDs."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None, owned: Callable[[], Mapping[str, str]] = dict):
        self._now = now or (lambda: datetime.now().astimezone())
        self._file = Kept(path, "users", HEADER)
        self._owned = owned

    def all(self) -> list[User]:
        """Every user, each with their roles: manager of the spaces that are their own or their devices', which no one
        else has a role in, and what they were given in others."""
        owned = self._owned()
        return [_with_own(User(**entry), owned) for entry in self._file.read()]

    def get(self, who: str | None) -> User | None:
        """The user with this ID or name."""
        return next((user for user in self.all() if who in (user.id, user.name)), None)

    def owner(self) -> User | None:
        """Whoever has had knowr from its start, or else its first administrator."""
        everyone = self.all()
        return next((user for user in everyone if user.member == OWNER), None) or next((user for user in everyone if user.admin), None)

    def ready(self) -> bool:
        """Whether someone can sign in and administer knowr."""
        return _ready(self._file.read())

    def needed(self, who: str) -> User:
        user = self.get(who)
        if user is None:
            raise UserError(f"there's no one named {who!r}")
        return user

    def add(self, name: str, *, password: str | None = None, admin: bool = False, spaces: dict[str, str] | None = None, default_space: str | None = None, priority: int = 0, member: str | None = None) -> User:
        """Adds a user. password is its hash."""
        user = User(new_id("u"), name, self._now().replace(microsecond=0).isoformat(), password, admin, dict(spaces or {}), default_space, priority, member)
        with self._file.changing() as entries:
            _check(user, entries)
            entries.append(_entry(user))
        return user

    def check(self, who: str, name: str) -> None:
        """Raises unless this user can have this name."""
        entries = self._file.read()
        at = _find(entries, who)
        _check(User(**{**entries[at], "name": name}), entries[:at] + entries[at + 1 :])

    def give(self, who: str, space: str, role: str) -> None:
        """Gives a user a role in a space, beside the ones they have."""
        with self._file.changing() as entries:
            entry = entries[_find(entries, who)]
            entry["spaces"] = {**entry.get("spaces", {}), space: role}

    def change(self, who: str, **values: object) -> User:
        """Changes some of what's kept of a user, and returns them as they are now."""
        with self._file.changing() as entries:
            at = _find(entries, who)
            user = User(**{**entries[at], **values})
            others = entries[:at] + entries[at + 1 :]
            _check(user, others)
            _keep_one(entries, [*others, _entry(user)])
            entries[at] = _entry(user)
        return _with_own(user, self._owned())

    def remove(self, who: str) -> User:
        with self._file.changing() as entries:
            at = _find(entries, who)
            if entries[at].get("member") == OWNER and not _ready(entries):
                raise UserError("the owner can't be removed before knowr is set up")
            _keep_one(entries, entries[:at] + entries[at + 1 :])
            gone = User(**entries.pop(at))
        return gone


def _with_own(user: User, owned: Mapping[str, str]) -> User:
    given = {space: role for space, role in user.spaces.items() if space not in owned}
    return replace(user, spaces=given | {space: "manager" for space, owner in owned.items() if owner == user.id})


def _ready(entries: list[dict]) -> bool:
    return any(entry.get("admin") and entry.get("password") for entry in entries)


def _keep_one(before: list[dict], after: list[dict]) -> None:
    if _ready(before) and not _ready(after):
        raise UserError("knowr needs someone who can sign in and administer it; give someone else that first")


def _entry(user: User) -> dict:
    return {name: value for name, value in vars(user).items() if value not in (None, False, 0, {})}


def _find(entries: list[dict], who: str) -> int:
    for at, entry in enumerate(entries):
        if who in (entry["id"], entry["name"]):
            return at
    raise UserError(f"there's no one named {who!r}")


def _check(user: User, others: list[dict]) -> None:
    if not NAME.fullmatch(user.name):
        raise UserError(f"{user.name!r} isn't a name knowr can use: lowercase letters, digits, and dashes, at most 64")
    if any(entry["name"] == user.name for entry in others):
        raise UserError(f"there's already someone named {user.name!r}")
    if not -MOST <= user.priority <= MOST:
        raise UserError(f"the priority must be from -{MOST} to {MOST}")
    for space, role in user.spaces.items():
        if not SPACE_ID.fullmatch(space):
            raise UserError(f"{space!r} isn't a space's ID")
        if role not in ROLES:
            raise UserError(f"a role is one of {', '.join(ROLES)}")


class Kept:
    """A YAML file that holds a list, or more than one, read again whenever it changes, and written in one step with mode
    0600. The first list has the file's name, and is the one meant when none is named."""

    def __init__(self, path: Path, name: str, header: str, *more: str):
        self.path = path
        self._names = (name, *more)
        self._name = name
        self._header = header
        self._lock = threading.RLock()
        self._seen: tuple[int, int, int] | None = None
        self._lists: dict[str, list[dict]] = {}

    def read(self, name: str | None = None) -> list[dict]:
        """A copy of the entries, or none if there's no file."""
        with self._lock:
            try:
                status = self.path.stat()
            except FileNotFoundError:
                self._seen, self._lists = None, {}
                return []
            seen = (status.st_ino, status.st_mtime_ns, status.st_size)
            if seen != self._seen:
                found = files.load_yaml(self.path, self._name)
                self._lists = {name: found[name] for name in self._names}
                self._seen = seen
            return [dict(entry) for entry in self._lists.get(name or self._name, [])]

    def changing(self, name: str | None = None) -> "_Change":
        """A list's entries, to change in place in a with block. They're saved when it ends, unless it raises."""
        return _Change(self, name or self._name)

    def save(self, name: str, entries: list[dict]) -> None:
        lists = {self._name: [], **self._lists, name: entries}
        kept = {name: lists[name] for name in self._names if lists.get(name) or name == self._name}
        text = self._header + yaml.safe_dump({"version": 0, **kept}, sort_keys=False, allow_unicode=True)
        files.parse_yaml(text, self._name, self.path.name)
        edit.write(self.path, text, 0o600)
        self._seen = None


class _Change:
    def __init__(self, kept: Kept, name: str):
        self._kept, self._name = kept, name

    def __enter__(self) -> list[dict]:
        self._kept._lock.acquire()
        try:
            self._entries = self._kept.read(self._name)
        except BaseException:
            self._kept._lock.release()
            raise
        return self._entries

    def __exit__(self, kind: type | None, error: object, trace: object) -> None:
        try:
            if kind is None:
                self._kept.save(self._name, self._entries)
        finally:
            self._kept._lock.release()


class Senders:
    """Who sent each source, and the weight each user adds in a dispute. A source names its user by ID. One from
    before users had IDs has only its token's name, which belongs to the member before the first dot, as alice in
    alice.laptop, or to the owner if it has no dot, or no token at all."""

    def __init__(self, users: list[User]):
        self._ids = {user.member: user.id for user in users if user.member}
        self._names = {user.id: user.name for user in users}
        self.priorities = {user.id: user.priority for user in users}

    def who(self, sender: str | None) -> str:
        if sender and sender.startswith("u_"):
            return sender
        member = sender.split(".", 1)[0] if sender and "." in sender else OWNER
        return self._ids.get(member, member)

    def name(self, sender: str | None) -> str:
        """What to call who sent a source. Someone who is gone keeps the ID or name they had."""
        who = self.who(sender)
        return self._names.get(who, who)


def sender(envelope: Mapping) -> str | None:
    """What says who sent a source: the user's ID, or the name of the token it came with before users had IDs."""
    return envelope.get("user_id") or envelope.get("token")
