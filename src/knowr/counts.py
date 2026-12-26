"""What agents get from knowr: for each day and space, the sessions and prompts that hooks asked for, the searches agents
made, and how often each claim was given to them. Only counts and claim IDs, never what was asked or where."""

import json
import logging
import threading
from collections.abc import Callable, Iterable
from datetime import date, timedelta
from pathlib import Path

from knowr import edit

log = logging.getLogger("knowr.counts")

KEEP_DAYS = 90
HOOKS = {"session": ("sessions", "with_rules"), "prompt": ("prompts", "with_notes")}
"""What a hook asks for: what counts it, and what counts it when it got something."""
SEARCH = ("searches", "nothing_close")
CLOSE_TERMS = 2
"""The min_terms that a search's query must find something with, for what it found to be close."""
NAMES = (*(name for names in HOOKS.values() for name in names), *SEARCH)


class Counts:
    """The counts of the last KEEP_DAYS days, in memory, and in a file whenever they're saved."""

    def __init__(self, path: Path, today: Callable[[], date] = date.today) -> None:
        self.path = path
        self.today = today
        self._lock = threading.Lock()
        self._changed = False
        self._days: dict[str, dict[str, dict]] = _load(path)

    def hook(self, space: str, kind: str, got: bool, claims: Iterable[str]) -> None:
        """Counts what a hook asked for, whether it got rules or notes, and the claims it was given."""
        name, with_something = HOOKS[kind]
        self._add(space, [name, with_something] if got else [name], claims)

    def search(self, space: str, close: bool, claims: Iterable[str]) -> None:
        """Counts an agent's own search, whether it found something close, and the claims it was given."""
        name, nothing = SEARCH
        self._add(space, [name] if close else [name, nothing], claims)

    def _add(self, space: str, names: list[str], claims: Iterable[str]) -> None:
        with self._lock:
            day = self._days.setdefault(self.today().isoformat(), {}).setdefault(space, {"claims": {}})
            for name in names:
                day[name] = day.get(name, 0) + 1
            for claim_id in set(claims):
                day["claims"][claim_id] = day["claims"].get(claim_id, 0) + 1
            self._changed = True

    def last(self, days: int) -> dict[str, dict[str, int]]:
        """Each space's totals for the last days, today included."""
        first = (self.today() - timedelta(days=days - 1)).isoformat()
        found: dict[str, dict[str, int]] = {}
        with self._lock:
            for day, spaces in self._days.items():
                for space, counted in spaces.items() if day >= first else ():
                    totals = found.setdefault(space, dict.fromkeys(NAMES, 0))
                    for name in NAMES:
                        totals[name] += counted.get(name, 0)
        return found

    def save(self) -> None:
        """Writes the file if anything was counted since it was last written, without the days that are too old."""
        with self._lock:
            if not self._changed:
                return
            first = (self.today() - timedelta(days=KEEP_DAYS - 1)).isoformat()
            self._days = {day: spaces for day, spaces in sorted(self._days.items()) if day >= first}
            edit.write(self.path, json.dumps({"version": 0, "days": self._days}, separators=(",", ":")) + "\n", 0o600)
            self._changed = False


def _load(path: Path) -> dict[str, dict[str, dict]]:
    """The file's days. One that can't be read starts over, since nothing depends on the counts."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))
        return {
            date.fromisoformat(day).isoformat(): {space: {**{name: int(counted.get(name, 0)) for name in NAMES}, "claims": {claim_id: int(times) for claim_id, times in counted["claims"].items()}} for space, counted in spaces.items()}
            for day, spaces in found["days"].items()
        }
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        log.warning("%s can't be read, so counting starts over", path.name)
        return {}
