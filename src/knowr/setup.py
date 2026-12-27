"""The one-time code that lets whoever has the data folder choose the owner's username and password."""

import hmac
import json
import secrets
import time
from pathlib import Path

from knowr import edit
from knowr.clients import digest

LASTS = 3600.0
"""Seconds a code works for."""
MOUNTED_LASTS = 10 * 365 * 86400.0
"""Seconds one from a file works for: until it's used."""
SHORTEST = 20


def create(path: Path, code: str | None = None, lasts: float = LASTS) -> str:
    """Makes a new code in place of any before it. Only its hash is kept."""
    code = code or secrets.token_urlsafe(24)
    edit.write(path, json.dumps({"version": 0, "sha256": digest(code), "until": time.time() + lasts}) + "\n", 0o600)
    return code


def valid(path: Path, code: str) -> bool:
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        return hmac.compare_digest(str(kept["sha256"]), digest(code)) and float(kept["until"]) > time.time()
    except (OSError, ValueError, KeyError, TypeError):
        return False


def used(path: Path) -> bool:
    """Takes the code out, so it can't be used again. False if something else took it first."""
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True
