"""How much a client can add in an hour, so that no agent or lost token can fill knowr."""

import time
from collections.abc import Callable

MOST = 20_000_000
"""Bytes that a client can add at once, and again over each hour."""


class TooMuch(Exception):
    """A client has added all it can for now."""

    def __init__(self, seconds: float):
        self.seconds = max(1, round(seconds))
        minutes = max(1, round(seconds / 60))
        super().__init__(f"this client has sent all it can for now; try again in {minutes} minute{'s' if minutes > 1 else ''}")


class Allowance:
    """Counts what each client adds. The count goes down steadily, by MOST in an hour."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._counts: dict[str, tuple[float, float]] = {}
        """For each client's ID, its count, and when that was."""

    def take(self, client: str, size: int) -> None:
        """Counts what a client adds, or raises if it's too much for now."""
        now = self._clock()
        count, since = self._counts.get(client, (0.0, now))
        count = max(0.0, count - (now - since) * MOST / 3600) + size
        if count > MOST:
            raise TooMuch((count - MOST) * 3600 / MOST)
        self._counts[client] = count, now
