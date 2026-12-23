"""Network tokens: random values shown once, stored only as SHA-256 hashes in /data/tokens.yaml."""

import base64
import contextlib
import hashlib
import hmac
import logging
import os
import re
import secrets
import tempfile
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from knowr import files, members
from knowr.instance import SPACE_NAME

log = logging.getLogger("knowr.tokens")

TOKEN = re.compile(r"knowr_[a-z2-7]{52}")
NAME = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
SCOPES = ("read", "write")
BOOTSTRAP = "bootstrap"
TOUCH_INTERVAL = timedelta(hours=1)
HEADER = "# Network tokens, stored only as SHA-256 hashes. Manage them with knowr token.\n"


class TokenError(Exception):
    """A token change that can't be made, such as a name already in use."""


@dataclass(frozen=True)
class Token:
    """A verified token: its name, the spaces it can use, and its scope."""

    name: str
    spaces: tuple[str, ...]
    scope: str

    @property
    def member(self) -> str:
        return member(self.name)

    def can_read(self, space: str) -> bool:
        return space in self.spaces

    def can_write(self, space: str) -> bool:
        return self.scope == "write" and space in self.spaces


def member(name: str) -> str:
    """The person a token belongs to: its name up to the first dot, as alice in alice.claude-code, or local, the
    instance's owner, for a name with no dot."""
    return members.member(name)


def generate() -> str:
    """A new token: knowr_ and 52 base32 characters, from 32 random bytes."""
    return "knowr_" + base64.b32encode(secrets.token_bytes(32)).decode().rstrip("=").lower()


def process(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _stamp(moment: datetime) -> str:
    return moment.replace(microsecond=0).isoformat()


class TokenStore:
    """tokens.yaml, read again whenever the file changes, and written atomically with mode 0600."""

    def __init__(self, path: Path, now: Callable[[], datetime] | None = None):
        self.path = path
        self._now = now or (lambda: datetime.now().astimezone())
        self._lock = threading.Lock()
        self._seen: tuple[int, int, int] | None = None
        self._entries: list[dict] = []

    def verify(self, presented: str) -> Token | None:
        """Returns the token's grant, or None. Hashes are compared in constant time, every entry each time."""
        if not TOKEN.fullmatch(presented):
            return None
        wanted = process(presented)
        with self._lock:
            entries = self._load()
            found = None
            for entry in entries:
                if hmac.compare_digest(entry["sha256"], wanted):
                    found = entry
            if found is None:
                return None
            now = self._now()
            last = found.get("last_used")
            if last is None or now - datetime.fromisoformat(last) >= TOUCH_INTERVAL:
                found["last_used"] = _stamp(now)
                self._save(entries)
            return Token(found["name"], tuple(found["spaces"]), found["scope"])

    def create(self, name: str, spaces: Iterable[str], scope: str) -> str:
        """Registers a new token and returns its value, which knowr never shows again."""
        spaces = _check(name, spaces, scope)
        token = generate()
        with self._lock:
            entries = self._load()
            if any(entry["name"] == name for entry in entries):
                raise TokenError(f"there's already a token named {name!r}")
            entries.append(
                {"name": name, "sha256": process(token), "spaces": spaces, "scope": scope, "created": _stamp(self._now()), "last_used": None}
            )
            self._save(entries)
        log.info("token %s created: %s, spaces %s", name, scope, ", ".join(spaces))
        return token

    def register(self, name: str, token: str, spaces: Iterable[str], scope: str) -> bool:
        """Adds a token from its value, or updates the one with that name; returns whether anything changed."""
        spaces = _check(name, spaces, scope)
        if not TOKEN.fullmatch(token):
            raise TokenError("that isn't a knowr token; make one with knowr token generate")
        hashed = process(token)
        with self._lock:
            entries = self._load()
            for entry in entries:
                if entry["name"] == name:
                    if (entry["sha256"], entry["spaces"], entry["scope"]) == (hashed, spaces, scope):
                        return False
                    entry.update(sha256=hashed, spaces=spaces, scope=scope, created=_stamp(self._now()), last_used=None)
                    break
            else:
                entries.append(
                    {"name": name, "sha256": hashed, "spaces": spaces, "scope": scope, "created": _stamp(self._now()), "last_used": None}
                )
            self._save(entries)
        log.info("token %s registered: %s, spaces %s", name, scope, ", ".join(spaces))
        return True

    def revoke(self, name: str) -> None:
        with self._lock:
            entries = self._load()
            kept = [entry for entry in entries if entry["name"] != name]
            if len(kept) == len(entries):
                raise TokenError(f"there's no token named {name!r}")
            self._save(kept)
        log.info("token %s revoked", name)

    def revoke_member(self, person: str) -> list[str]:
        """Revokes every token of a member and returns their names."""
        with self._lock:
            entries = self._load()
            gone = [entry["name"] for entry in entries if member(entry["name"]) == person]
            if not gone:
                raise TokenError(f"member {person!r} has no tokens")
            self._save([entry for entry in entries if member(entry["name"]) != person])
        log.info("member %s's tokens revoked: %s", person, ", ".join(gone))
        return gone

    def list(self) -> list[dict]:
        """Every token's name, member, spaces, scope, and dates; never its hash."""
        with self._lock:
            return [{key: value for key, value in entry.items() if key != "sha256"} | {"member": member(entry["name"])} for entry in self._load()]

    def _load(self) -> list[dict]:
        """A copy of the entries, so a failed save leaves the loaded ones as they were."""
        status = os.stat(self.path)
        seen = (status.st_ino, status.st_mtime_ns, status.st_size)
        if seen != self._seen:
            self._entries = files.load_yaml(self.path, "tokens")["tokens"]
            self._seen = seen
        return [dict(entry) for entry in self._entries]

    def _save(self, entries: list[dict]) -> None:
        text = HEADER + yaml.safe_dump({"version": 0, "tokens": entries}, sort_keys=False, allow_unicode=True)
        descriptor, temporary = tempfile.mkstemp(dir=self.path.parent, prefix=".tokens-", suffix=".yaml")
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.path)
        except BaseException:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
            raise
        status = os.stat(self.path)
        self._seen = (status.st_ino, status.st_mtime_ns, status.st_size)
        self._entries = entries


def _check(name: str, spaces: Iterable[str], scope: str) -> list[str]:
    if not NAME.fullmatch(name):
        raise TokenError(f"{name!r} isn't a token name: lowercase letters, digits, dots, and dashes, at most 64")
    if scope not in SCOPES:
        raise TokenError(f"the scope must be {' or '.join(SCOPES)}")
    spaces = sorted(set(spaces))
    if not spaces:
        raise TokenError("a token needs at least one space")
    for space in spaces:
        if not SPACE_NAME.fullmatch(space):
            raise TokenError(f"{space!r} isn't a space name")
    return spaces
