"""Passwords: kept only as Argon2id hashes, and checked one at a time, more slowly after wrong ones."""

import os
import threading
import time
import unicodedata
from collections.abc import Callable

from cryptography.exceptions import InvalidKey
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

SHORTEST = 15
LONGEST = 1024
FREE_TRIES = 5
"""Wrong passwords for one name before the next one has to wait."""
LONGEST_WAIT = 60.0
COST = {"length": 32, "iterations": 3, "lanes": 4, "memory_cost": 64 * 1024}
"""Argon2id's second recommended setting in RFC 9106: 64 MiB, and 3 passes."""


class PasswordError(Exception):
    """A password that can't be used, or too many wrong ones."""


class Wait(PasswordError):
    """Too many wrong passwords, or codes, for a name, so the next try has to wait."""

    def __init__(self, seconds: float, what: str):
        self.seconds, self.what = max(1, round(seconds)), what
        super().__init__(f"too many wrong {what}; try again in {self.seconds} seconds")


class Tries:
    """Counts the wrong tries in a row for each name. After FREE_TRIES, each further one has to wait, twice as long each
    time, up to LONGEST_WAIT. what says what's tried."""

    def __init__(self, what: str, clock: Callable[[], float] = time.monotonic):
        self._what = what
        self._clock = clock
        self._wrong: dict[str, tuple[int, float]] = {}
        """For each name, how many wrong tries, and when the last one was."""

    def check(self, name: str) -> None:
        """Raises if the next try for this name has to wait."""
        now = self._clock()
        self._wrong = {held: (count, last) for held, (count, last) in self._wrong.items() if now - last < 15 * LONGEST_WAIT}
        count, last = self._wrong.get(name, (0, 0.0))
        if count >= FREE_TRIES and (left := last + min(2.0 ** (count - FREE_TRIES), LONGEST_WAIT) - now) > 0:
            raise Wait(left, self._what)

    def wrong(self, name: str) -> None:
        self._wrong[name] = (self._wrong.get(name, (0, 0.0))[0] + 1, self._clock())

    def right(self, name: str) -> None:
        self._wrong.pop(name, None)


def hashed(password: str) -> str:
    """The password's Argon2id hash, with its salt and cost."""
    if len(password) < SHORTEST:
        raise PasswordError(f"use at least {SHORTEST} characters")
    if len(password) > LONGEST:
        raise PasswordError(f"use at most {LONGEST:,} characters")
    return Argon2id(salt=os.urandom(16), **COST).derive_phc_encoded(_bytes(password))


def _bytes(password: str) -> bytes:
    """The same bytes for a password however the keyboard composed its characters."""
    return unicodedata.normalize("NFC", password).encode("utf-8", "replace")


class Checker:
    """Checks passwords, one at a time, with a wait after too many wrong ones for a name. A name nobody has takes as long
    to refuse as a wrong password."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._lock = threading.Lock()
        self._tries = Tries("passwords", clock)
        self._nobody = hashed(os.urandom(32).hex())

    def check(self, name: str, password: str, wanted: str | None) -> bool:
        with self._lock:
            self._tries.check(name)
            try:
                Argon2id.verify_phc_encoded(_bytes(password[: LONGEST + 1]), wanted or self._nobody)
                right = wanted is not None
            except InvalidKey:
                right = False
            (self._tries.right if right else self._tries.wrong)(name)
            return right
