"""Devices that ask to connect. Each gets a short code to show, and someone who is signed in types it to say what's
connected. A request is kept only in memory, and only its device, with a secret of its own, picks up the tokens, once."""

import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from knowr.clients import NAME, digest, generate
from knowr.connect import CALLED, NAMES
from knowr.instance import SPACE_NAME
from knowr.passwords import Tries

LETTERS = "BCDFGHJKLMNPQRSTVWXZ"
"""What a code is made of: nothing that spells a word, or looks like something else."""
LENGTH = 8
LASTS = 10 * 60
"""Seconds until a request ends by itself."""
EVERY = 3
"""Seconds between a device's questions whether it's connected."""
PICK_UP = 60
"""The least seconds that a device has to pick up what was decided."""
MOST = 20
"""Requests that can wait at once."""
MOST_CLIENTS = 8
OTHERS = {"vacuum": "the vacuum", "copy": "a knowr of its own"}
"""What people call each type of client that isn't an agent."""
TYPES = ("agent", *OTHERS)


class ConnectingError(Exception):
    """A request to connect that can't be made."""


class Full(ConnectingError):
    """Too many requests wait already."""


class Gone(ConnectingError):
    """A code or a secret that no request has, or no longer."""


@dataclass(frozen=True)
class Wanted:
    """Something on the device to connect: an agent, by its tool, or a client of another type, and maybe its name."""

    type: str
    tool: str | None = None
    name: str | None = None

    def called(self, device: str) -> str:
        """What its client on this device is named, unless that's taken."""
        return f"{self.name or CALLED.get(self.tool or '') or self.type}-{device}"

    @property
    def label(self) -> str:
        """What people call it, such as Claude Code, with its name if it has one."""
        return (NAMES.get(self.tool or "") or OTHERS[self.type]) + (f" ({self.name})" if self.name else "")


@dataclass(frozen=True)
class Approval:
    """What someone agreed to: whose device it is, its name, its ID if it was there already, the IDs of the spaces that a
    new one gets to read, and whether its agents can set rules."""

    user: str
    name: str
    device: str | None = None
    spaces: tuple[str, ...] = ()
    rules: bool = False


@dataclass
class Asking:
    """A device that asks: the name it gives itself, and what to connect. approval is there once someone agreed."""

    device: str
    wanted: tuple[Wanted, ...]
    code: str
    sha256: str
    ends: float
    approval: Approval | None = None
    refused: bool = False

    @property
    def decided(self) -> bool:
        return self.refused or self.approval is not None


class Connecting:
    """The requests that wait, are approved and not picked up yet, or were refused."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._asking: list[Asking] = []
        self._tries = Tries("codes", clock)

    def ask(self, device: str, wanted: list[Mapping]) -> tuple[Asking, str]:
        """Keeps a request, and returns it with its secret."""
        if not SPACE_NAME.fullmatch(device):
            raise ConnectingError(f"{device!r} isn't a name for a device: lowercase letters, digits, and dashes, at most 32")
        found = tuple(_wanted(one) for one in wanted)
        names = {one.called(device) for one in found}
        if not 1 <= len(found) <= MOST_CLIENTS or len(names) < len(found):
            raise ConnectingError(f"clients is a list of 1 to {MOST_CLIENTS}, each once")
        if not all(map(NAME.fullmatch, names)):
            raise ConnectingError("a client's name has lowercase letters, digits, dots, and dashes, at most 64 with the device's name after it")
        secret = generate("")
        with self._lock:
            self._sweep()
            if len(self._waiting()) >= MOST:
                raise Full("too many devices are asking to connect; try again in a few minutes")
            taken = {asking.code for asking in self._asking}
            code = next(tried for tried in iter(_code, "") if tried not in taken)
            asking = Asking(device, found, code, digest(secret), self._clock() + LASTS)
            self._asking.append(asking)
        return asking, secret

    def count(self) -> int:
        """How many wait for someone to type their code."""
        with self._lock:
            self._sweep()
            return len(self._waiting())

    @contextmanager
    def typed(self, code: str, user: str) -> Iterator[Asking]:
        """The request with this code, which nothing else decides or picks up in the meantime. After a few wrong codes, a
        user has to wait."""
        wanted = re.sub(r"[\s-]", "", code).upper()
        with self._lock:
            self._sweep()
            self._tries.check(user)
            found = next((asking for asking in self._waiting() if hmac.compare_digest(asking.code.encode(), wanted.encode())), None)
            if found is None:
                self._tries.wrong(user)
                raise Gone("no device is asking with that code. Check it on the device's screen; it works once, for 10 minutes")
            self._tries.right(user)
            yield found
            if found.decided:
                found.ends = max(found.ends, self._clock() + PICK_UP)

    def collect(self, secret: str) -> Asking:
        """The request with this secret. One that's decided is gone after this."""
        with self._lock:
            self._sweep()
            wanted = digest(secret)
            found = next((asking for asking in self._asking if hmac.compare_digest(asking.sha256, wanted)), None)
            if found is None:
                raise Gone("this request to connect has ended")
            if found.decided:
                self._asking.remove(found)
            return found

    def _waiting(self) -> list[Asking]:
        return [asking for asking in self._asking if not asking.decided]

    def _sweep(self) -> None:
        now = self._clock()
        self._asking = [asking for asking in self._asking if asking.ends > now]


def _code() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(LENGTH))


def shown(code: str) -> str:
    """A code as it's shown, in two halves."""
    return f"{code[: LENGTH // 2]}-{code[LENGTH // 2 :]}"


def _wanted(given: Mapping) -> Wanted:
    """What a request names, which can be only an agent that knowr knows, or another type of client for a device."""
    found = Wanted(given.get("type") or "agent", given.get("tool"), given.get("name"))
    if found.type not in TYPES:
        raise ConnectingError(f"a client's type is one of {', '.join(TYPES)}")
    if (found.type == "agent") != (found.tool in CALLED):
        raise ConnectingError(f"an agent's tool is one of {', '.join(CALLED)}, and nothing else has one")
    return found
