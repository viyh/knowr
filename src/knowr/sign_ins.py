"""Signed-in browsers and terminals, by the hash of their key, until each one's time runs out. Kept in
/data/sign-ins.json, so they outlive a restart."""

import json
import logging
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path

from knowr import edit
from knowr.clients import digest, generate

log = logging.getLogger("knowr.sign_ins")
KEY = re.compile(r"knowrs_[a-z2-7]{52}")
KINDS = ("browser", "terminal")
VERSION = 1


class SignIns:
    def __init__(self, path: Path, clock: Callable[[], float] = time.time):
        self._path = path
        self._clock = clock
        self._lock = threading.Lock()
        self._held: dict[str, dict] = {}
        try:
            found = json.loads(path.read_text(encoding="utf-8"))
            if found["version"] == VERSION:
                self._held = {str(key): {"user": str(held["user"]), "kind": str(held["kind"]), "until": float(held["until"])} for key, held in found["sign_ins"].items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("can't read %s, so everyone has to sign in again", path.name)

    def create(self, user: str, kind: str, lasts: float) -> str:
        """A new sign-in's key, which knowr never shows again."""
        key = generate("knowrs_")
        now = self._clock()
        with self._lock:
            self._save({held: sign_in for held, sign_in in self._held.items() if sign_in["until"] > now} | {digest(key): {"user": user, "kind": kind, "until": now + lasts}})
        return key

    def user(self, key: str) -> str | None:
        """The ID of who signed in with this key, or None if it isn't a sign-in's or its time has run out."""
        if not KEY.fullmatch(key):
            return None
        with self._lock:
            sign_in = self._held.get(digest(key))
        return sign_in["user"] if sign_in and sign_in["until"] > self._clock() else None

    def end(self, key: str) -> None:
        with self._lock:
            if digest(key) in self._held:
                self._save({held: sign_in for held, sign_in in self._held.items() if held != digest(key)})

    def end_all(self, user: str) -> None:
        """Signs a user out everywhere."""
        with self._lock:
            self._save({held: sign_in for held, sign_in in self._held.items() if sign_in["user"] != user})

    def _save(self, held: dict[str, dict]) -> None:
        self._held = held
        try:
            edit.write(self._path, json.dumps({"version": VERSION, "sign_ins": held}, indent=1) + "\n", 0o600)
        except OSError as error:
            log.warning("can't save %s: %s", self._path.name, error.strerror)
