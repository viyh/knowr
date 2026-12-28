"""Devices that ask to connect. Each gets a device setup code to show, and someone who is signed in enters it to say
what's connected. A request is kept only in memory, and only its device, with a secret of its own, picks up the tokens, once."""

import hmac
import re
import secrets
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass

from knowr.agents import AGENTS, Agent
from knowr.clients import NAME, digest, generate, on_device
from knowr.instance import SPACE_NAME
from knowr.passwords import Tries

LETTERS = "BCDFGHJKLMNPQRSTVWXZ"
"""What a device setup code is made of: nothing that spells a word, or looks like something else."""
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
TYPES = ("agent", "vacuum", "copy")
"""What can be connected."""


class ConnectingError(Exception):
    """A request to connect that can't be made."""


class Full(ConnectingError):
    """Too many requests wait already."""


class Gone(ConnectingError):
    """A code or a secret that no request has, or no longer."""


@dataclass(frozen=True)
class Wanted:
    """Something on the device to connect: an agent, by its name in AGENTS, or a client of another type, and maybe its name."""

    type: str
    agent: str | None = None
    name: str | None = None

    @property
    def known(self) -> Agent | None:
        return AGENTS.get(self.agent or "")

    def called(self, device: str) -> str:
        """What its client on this device is named, unless that's taken."""
        return on_device(self.name or (self.known.calls_itself if self.known else self.type), device)

    @property
    def label(self) -> str:
        """What to call it: the agent, such as Claude Code, or its type, with its name if it has one."""
        return (self.known.title if self.known else self.type) + (f" ({self.name})" if self.name else "")


@dataclass(frozen=True)
class Approved:
    """What someone approved: whose device it is, its name, and its ID if it was there already."""

    user: str
    name: str
    device: str | None = None


@dataclass
class Request:
    """A device's request to connect: the name it gives itself, and what to connect. approval is there once someone
    approved it."""

    device: str
    wanted: tuple[Wanted, ...]
    code: str
    sha256: str
    ends: float
    approval: Approved | None = None
    refused: bool = False

    @property
    def decided(self) -> bool:
        return self.refused or self.approval is not None


class Requests:
    """The requests that wait, are approved and not picked up yet, or were refused."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._lock = threading.Lock()
        self._requests: list[Request] = []
        self._tries = Tries("codes", clock)

    def ask(self, device: str, wanted: list[Mapping]) -> tuple[Request, str]:
        """Keeps a request, and returns it with its secret."""
        if not SPACE_NAME.fullmatch(device):
            raise ConnectingError(f"{device!r} isn't a name for a device: lowercase letters, digits, and dashes, at most 32")
        found = tuple(_wanted(one) for one in wanted)
        names = {one.called(device) for one in found}
        if not 1 <= len(found) <= MOST_CLIENTS or len(names) < len(found):
            raise ConnectingError(f"clients is a list of 1 to {MOST_CLIENTS}, each once")
        if not all(map(NAME.fullmatch, names)):
            raise ConnectingError("a client's name has lowercase letters, digits, dots, and dashes, at most 64 with the device's name before it")
        secret = generate("")
        with self._lock:
            self._sweep()
            if len(self._waiting()) >= MOST:
                raise Full("too many requests to connect are waiting; try again in a few minutes")
            taken = {request.code for request in self._requests}
            code = next(tried for tried in iter(_code, "") if tried not in taken)
            request = Request(device, found, code, digest(secret), self._clock() + LASTS)
            self._requests.append(request)
        return request, secret

    def count(self) -> int:
        """How many wait for someone to enter their device setup code."""
        with self._lock:
            self._sweep()
            return len(self._waiting())

    @contextmanager
    def typed(self, code: str, user: str) -> Iterator[Request]:
        """The request with this device setup code, which nothing else decides or picks up in the meantime. After a few
        wrong ones, a user has to wait."""
        wanted = re.sub(r"[\s-]", "", code).upper()
        with self._lock:
            self._sweep()
            self._tries.check(user)
            found = next((request for request in self._waiting() if hmac.compare_digest(request.code.encode(), wanted.encode())), None)
            if found is None:
                self._tries.wrong(user)
                raise Gone("no request has that device setup code. Check it on the device's screen; it works once, for 10 minutes")
            self._tries.right(user)
            yield found
            if found.decided:
                found.ends = max(found.ends, self._clock() + PICK_UP)

    def collect(self, secret: str) -> Request:
        """The request with this secret. One that's decided is gone after this."""
        with self._lock:
            self._sweep()
            wanted = digest(secret)
            found = next((request for request in self._requests if hmac.compare_digest(request.sha256, wanted)), None)
            if found is None:
                raise Gone("this request to connect has ended")
            if found.decided:
                self._requests.remove(found)
            return found

    def _waiting(self) -> list[Request]:
        return [request for request in self._requests if not request.decided]

    def _sweep(self) -> None:
        now = self._clock()
        self._requests = [request for request in self._requests if request.ends > now]


def _code() -> str:
    return "".join(secrets.choice(LETTERS) for _ in range(LENGTH))


def shown(code: str) -> str:
    """A device setup code as it's shown, in two halves."""
    return f"{code[: LENGTH // 2]}-{code[LENGTH // 2 :]}"


def _wanted(given: Mapping) -> Wanted:
    """What a request names, which can be only an agent that knowr knows, or another type of client for a device."""
    found = Wanted(given.get("type") or "agent", given.get("agent"), given.get("name"))
    if found.type not in TYPES:
        raise ConnectingError(f"a client's type is one of {', '.join(TYPES)}")
    if (found.type == "agent") != (found.agent in AGENTS):
        raise ConnectingError(f"an agent is one of {', '.join(AGENTS)}, and no other type of client names one")
    return found
