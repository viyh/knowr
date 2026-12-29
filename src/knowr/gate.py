"""Read-only mode: the gate that everything which writes to the data folder goes through, and that closes while the mode is on."""

import threading
from types import TracebackType

READ_ONLY = "knowr is in read-only mode, so nothing can be added or changed right now. An administrator can turn it off on the Health page, or with knowr read-only off."


class ReadOnly(Exception):
    """Something would write while read-only mode is on."""

    def __init__(self) -> None:
        super().__init__(READ_ONLY)


class Gate:
    """Counts what's writing. While it's closed, nothing more can start: entering it raises ReadOnly."""

    def __init__(self, closed: bool = False):
        self._closed = closed
        self._inside = 0
        self._changed = threading.Condition()

    def __enter__(self) -> None:
        with self._changed:
            self.check()
            self._inside += 1

    def __exit__(self, kind: type[BaseException] | None, error: BaseException | None, trace: TracebackType | None) -> None:
        with self._changed:
            self._inside -= 1
            self._changed.notify_all()

    def check(self) -> None:
        """Raises ReadOnly if it's closed."""
        if self._closed:
            raise ReadOnly

    def close(self) -> None:
        """Lets nothing more in. What's inside goes on."""
        with self._changed:
            self._closed = True

    def open(self) -> None:
        with self._changed:
            self._closed = False
            self._changed.notify_all()

    def wait(self) -> bool:
        """Waits until nothing is inside, or it's open again, and returns whether it's closed."""
        with self._changed:
            self._changed.wait_for(lambda: not self._closed or not self._inside)
            return self._closed
