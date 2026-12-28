"""What the vacuum's watcher and the one that distills share: how each stops, and how it logs."""

import signal
import threading
from datetime import datetime
from typing import IO

STALE_EXIT = 75
"""How a watcher exits when Docker should start it again."""


def stop_on_signals() -> threading.Event:
    """An event that SIGTERM or SIGINT sets, so a watcher running as its container's first process, which
    ignores signals it doesn't handle, stops when Docker asks."""
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    return stop


def say(out: IO[str], message: str) -> None:
    print(f"{datetime.now().astimezone().replace(microsecond=0).isoformat()} {message}", file=out, flush=True)
