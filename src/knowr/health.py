"""What the web UI's Health page shows: what each part of knowr reports about itself, the CPU and memory of each
container. All of it is held in memory and starts over with the service.

It also passes on what a person asks of a watcher: to pause, resume, or restart, or to try a change again. The answer
to each report says so, and paused.yaml keeps what's paused.

A watcher or an MCP session sends a report every few seconds through the local socket (Reporter); the service keeps
the latest of each and notices when one stops (Health). Reports never carry a source's or a claim's text.
"""

import contextlib
import json
import os
import re
import secrets
import shutil
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from knowr import __version__, edit, files

PARTS = ("distill", "vacuum", "mcp")
WATCHERS = ("distill", "vacuum")
ACTIONS = {"pause": "paused", "resume": "resumed", "restart": "told to restart"}
PAUSED_HEADER = "# The watchers that wait until someone resumes them, with knowr resume or in the web UI.\n"
READ_ONLY = "read-only"
"""What's in the set of what's paused while read-only mode is on."""
RESTART_TIME = 60.0
"""Seconds a watcher told to restart has to report again before it's a problem."""
REPORT_EVERY = 5.0
SAMPLE_EVERY = 10.0
SIZE_EVERY = 60.0
MISSED = 4
"""Reports a part can miss before it counts as gone."""
KEEP_GONE = 3600.0
KEEP_SAMPLES = 360
MODEL_QUIET = 45.0
"""Seconds without the model's memory before Ollama counts as not answering."""
MAX_PARTS = 200
MAX_STATE = 64 * 1024
LOW_DISK = 1024**3
CGROUP = Path("/sys/fs/cgroup")
REPORT_ID = re.compile(r"[0-9a-f]{16}")


class HealthError(Exception):
    """A report the service doesn't take, or an action that fits no watcher."""


def stamp(moment: float | None = None) -> str:
    """A moment, or now, as an ISO time in knowr's time zone."""
    return datetime.fromtimestamp(time.time() if moment is None else moment).astimezone().isoformat(timespec="seconds")


def usage(root: Path = CGROUP) -> dict | None:
    """This container's CPU seconds since it started and the memory it uses, without the file cache; None where they
    can't be read, as outside a container."""
    try:
        cpu = dict(line.split() for line in (root / "cpu.stat").read_text().splitlines())
        memory = dict(line.split() for line in (root / "memory.stat").read_text().splitlines())
        used = int((root / "memory.current").read_text()) - int(memory.get("inactive_file", 0))
        limit = (root / "memory.max").read_text().strip()
        return {"cpu": int(cpu["usage_usec"]) / 1e6, "memory": max(0, used), "limit": int(limit) if limit.isdigit() else _total_memory()}
    except (OSError, ValueError, KeyError):
        return None


def _total_memory() -> int | None:
    try:
        return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (OSError, ValueError):
        return None


def load_paused(path: Path) -> set[str]:
    """What's paused, as _key names it."""
    if not path.is_file():
        return set()
    data = files.load_yaml(path, "paused")
    found = {part for part in WATCHERS if data[part]} | ({READ_ONLY} if data["read_only"] else set()) | {_key(folder=name) for name in data["vacuum_folders"]}
    for client, held in data["vacuums"].items():
        found |= ({_key(client)} if held.get("paused") else set()) | {_key(client, name) for name in held.get("folders") or []}
    return found


def save_paused(path: Path, paused: set[str]) -> None:
    """Writes paused.yaml atomically."""
    clients = sorted({client for client, _ in map(_split, paused) if client})
    vacuums = {client: {"paused": _key(client) in paused, "folders": _folders(paused, client)} for client in clients}
    data = {"version": 0, "vacuum": "vacuum" in paused, "vacuum_folders": _folders(paused), "vacuums": vacuums, "distill": "distill" in paused, **({"read_only": True} if READ_ONLY in paused else {})}
    text = PAUSED_HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    edit.write(path, text)


def _key(client: str | None = None, folder: str | None = None) -> str:
    """What's paused of the vacuum: all of it or one folder, for one client by its ID, or for every one."""
    return "vacuum" + (f"@{client}" if client else "") + (f"/{folder}" if folder is not None else "")


def _split(key: str) -> tuple[str | None, str | None]:
    """The client and the folder in a key."""
    who, slash, folder = key.partition("/")
    return who.partition("@")[2] or None, folder if slash else None


def _folders(paused: set[str], client: str | None = None) -> list[str]:
    """The names of the vacuum folders paused on their own, for one client or for every one."""
    return sorted(folder for owner, folder in map(_split, paused) if folder is not None and owner == client)


def folder_size(folder: Path) -> int:
    """The bytes the files in a folder hold, links not followed."""
    total = 0
    for path, _, names in os.walk(folder):
        for name in names:
            with contextlib.suppress(OSError):
                total += os.lstat(os.path.join(path, name)).st_size
    return total


@dataclass
class Samples:
    """The last hour of a container or a model: when, how much of the time it worked, as a percentage, and a container's
    memory. For a container, 100% is one full core."""

    points: deque = field(default_factory=lambda: deque(maxlen=KEEP_SAMPLES))
    last: tuple[float, float] | None = None

    def add(self, worked: float, now: float, memory: float | None = None) -> None:
        """Takes the seconds it has worked since it started."""
        if self.last is not None and now - self.last[0] < SAMPLE_EVERY * 0.9:
            return
        if self.last is not None and worked >= self.last[1]:
            self.points.append((round(time.time()), round(100 * (worked - self.last[1]) / (now - self.last[0]), 1), memory))
        self.last = (now, worked)


@dataclass
class Model:
    """What the model that distills uses: how much of the time it works, and if its server says, its memory over the last
    hour, in all and on the GPU, and its size on disk."""

    name: str
    busy: Samples = field(default_factory=Samples)
    seen: float | None = None
    memory: deque = field(default_factory=lambda: deque(maxlen=KEEP_SAMPLES))
    disk: int | None = None


@dataclass
class Part:
    """The latest report from one watcher or MCP session."""

    id: str
    kind: str
    started: str
    state: dict
    seen: float
    seen_at: str
    every: float
    status: str = "running"
    restarting: bool = False
    leaving: bool = False
    retry: set[tuple[str, str]] = field(default_factory=set)
    samples: Samples = field(default_factory=Samples)
    caller: dict = field(default_factory=dict)
    away: bool = False
    """Whether it's on another device than knowr."""

    @property
    def client(self) -> str | None:
        """The ID of the client it reports as."""
        return self.caller.get("client_id")

    @property
    def failures(self) -> set[tuple[str, str]]:
        """The changes a model's watcher gave up on, each as its space and ID."""
        found = self.state.get("failures") if self.kind == "distill" else None
        return {(str(item.get("space")), str(item.get("change"))) for item in found if isinstance(item, dict)} if isinstance(found, list) else set()

    @property
    def folders(self) -> set[str]:
        """The names of the folders a vacuum watches."""
        found = self.state.get("folders") if self.kind == "vacuum" else None
        return {str(item.get("name")) for item in found if isinstance(item, dict)} if isinstance(found, list) else set()

    @property
    def name(self) -> str:
        if self.kind == "distill":
            return f"distilling with {self.state.get('name') or 'a model'}"
        if self.kind == "vacuum":
            return "the vacuum"
        return str(self.state.get("client") or "an MCP client")


class Health:
    """What the parts of knowr reported. The clock is monotonic; times shown are wall time.
    chosen gives the name of the model that should distill, if one is chosen, and folders the version of vacuum.yaml
    in the data folder, if the vacuum can use it. record adds a part that starts or stops to the access log."""

    def __init__(self, data: Path, paused_file: Path, clock: Callable[[], float] = time.monotonic, chosen: Callable[[], str | None] = lambda: None, folders: Callable[[], str | None] = lambda: None, interval: Callable[[], float | None] = lambda: None, record: Callable[..., None] = lambda *_, **__: None):
        self.chosen = chosen
        self.folders = folders
        self.interval = interval
        self.record = record
        self.data = data
        self.paused_file = paused_file
        self.paused = load_paused(paused_file)
        self.clock = clock
        self.started = stamp()
        self.samples = Samples()
        self.model: Model | None = None
        self.children: dict[str, Callable[[], bool]] = {}
        self._parts: dict[str, Part] = {}
        self._size: tuple[float, int] | None = None
        self._lock = threading.Lock()

    def control(self, action: str, kind: str, folder: str | None = None, client: str | None = None, called: str | None = None) -> str:
        """Pauses, resumes, or restarts the vacuum or distilling, or pauses or resumes one vacuum folder, and returns its
        name. client is the ID of the only vacuum it's for, and called its name; without it, it's for every one. Only a
        running one can be paused or restarted; a paused one can be resumed whether or not it's running."""
        if action not in ACTIONS:
            raise HealthError("the actions are " + ", ".join(ACTIONS))
        if kind not in WATCHERS:
            raise HealthError("only distill and vacuum can be paused, resumed, or restarted")
        if folder is not None and (kind != "vacuum" or action == "restart"):
            raise HealthError("only the vacuum's folders can be paused or resumed on their own")
        if client is not None and kind != "vacuum":
            raise HealthError("only a vacuum can be paused, resumed, or restarted by its client")
        name = "distilling" if kind == "distill" else _vacuum(called or client) if folder is None else f"vacuuming {folder}" + (f" for {called or client}" if client else "")
        with self._lock:
            parts = [part for part in self._parts.values() if part.kind == kind and part.status == "running" and (folder is None or folder in part.folders) and client in (None, part.client)]
            if kind == "distill":
                keys = {"distill"} & self.paused if action == "resume" else {"distill"}
            elif action == "resume":
                keys = {key for key in self.paused - {"distill", READ_ONLY} if _split(key)[1] == folder and (client is None or _split(key)[0] in (None, client))}
            else:
                keys = {_key(part.client, folder) for part in parts}
            if action == "resume" and not keys:
                raise HealthError(f"{name} isn't paused")
            if action != "resume" and not parts:
                raise HealthError(f"{name} isn't running")
            if action == "restart":
                for part in parts:
                    part.restarting = True
            else:
                changed = self.paused | keys if action == "pause" else self.paused - keys
                if changed != self.paused:
                    save_paused(self.paused_file, changed)
                    self.paused = changed
            return name

    @property
    def read_only(self) -> bool:
        """Whether read-only mode is on, which has every watcher wait."""
        return READ_ONLY in self.paused

    def set_read_only(self, on: bool) -> None:
        """Keeps whether read-only mode is on. What's paused stays as it is."""
        with self._lock:
            changed = self.paused | {READ_ONLY} if on else self.paused - {READ_ONLY}
            if changed != self.paused:
                save_paused(self.paused_file, changed)
                self.paused = changed

    def retry_change(self, space: str, change: str) -> list[str]:
        """Has each running model that gave up on a change try it again, and returns their names."""
        with self._lock:
            parts = [part for part in self._parts.values() if part.status == "running" and (space, change) in part.failures]
            if not parts:
                raise HealthError("no running model gave up on that change")
            for part in parts:
                part.retry.add((space, change))
            names = sorted(str(part.state.get("name")) for part in parts)
            return names

    def set_aside(self, space: str) -> frozenset[str]:
        """The changes in a space that every running model there gave up on and wasn't told to try again."""
        with self._lock:
            parts = [part for part in self._parts.values() if part.kind == "distill" and part.status == "running" and part.state.get("space") in (None, space)]
            found = [{change for name, change in part.failures - part.retry if name == space} for part in parts]
        return frozenset(set.intersection(*found)) if found else frozenset()

    def distilling(self, space: str) -> bool:
        """Whether a distill watcher is on one of a space's changes."""
        with self._lock:
            working = [part.state.get("working") for part in self._parts.values() if part.kind == "distill" and part.status == "running"]
        return any(isinstance(item, dict) and item.get("space") == space for item in working)

    def locked(self) -> set[str]:
        """The models whose keys the running distill watcher doesn't have."""
        with self._lock:
            return {str(name) for part in self._parts.values() if part.kind == "distill" and part.status == "running" for name in part.state.get("locked") or []}

    def disconnect(self, name: str) -> str:
        """Has an open MCP session end with its next report, and returns its client's name. Its client can connect again."""
        with self._lock:
            part = self._parts.get(name)
            if part is None or part.kind != "mcp":
                raise HealthError("that session isn't open")
            part.leaving = True
            return part.name

    def forget(self, *clients: str) -> None:
        """Drops the watchers of clients that were removed, and what was paused of them."""
        with self._lock:
            for part in [part for part in self._parts.values() if part.kind in WATCHERS and part.client in clients]:
                del self._parts[part.id]
            changed = {key for key in self.paused if _split(key)[0] not in clients}
            if changed != self.paused:
                save_paused(self.paused_file, changed)
                self.paused = changed

    def report(self, body: dict, caller: dict | None = None, away: bool = False) -> dict:
        """Takes a part's report, and answers a watcher with whether it should wait or restart and which changes to try
        again, distilling with how often to check, and an MCP session with whether it should disconnect. A watcher whose model is no longer the chosen one,
        or whose vacuum.yaml has changed, restarts. One that starts takes the place of the one that's gone, for a vacuum
        the one with the same client. A running one with the same client is hidden, unless it reports again. caller is who sent the report, as the access log names it, and away whether they're
        on another device."""
        name, kind, every = body.get("id"), body.get("part"), body.get("every")
        state, used, loaded, busy = body.get("state"), body.get("usage"), body.get("loaded"), body.get("busy")
        if not isinstance(name, str) or not REPORT_ID.fullmatch(name) or kind not in PARTS:
            raise HealthError("a report needs an id of 16 hex digits and a part: " + ", ".join(PARTS))
        if not isinstance(state, dict) or isinstance(every, bool) or not isinstance(every, int | float) or not 0 < every <= 300:
            raise HealthError("a report needs its state and how many seconds pass between reports, at most 300")
        if len(json.dumps(state)) > MAX_STATE:
            raise HealthError(f"a report's state is at most {MAX_STATE:,} characters")
        if used is not None and not (isinstance(used, dict) and all(_number(used.get(key)) for key in ("cpu", "memory"))):
            raise HealthError("usage needs cpu and memory as numbers")
        if loaded is not None and not (kind == "distill" and isinstance(loaded, dict) and all(_number(loaded.get(key)) for key in ("memory", "gpu", "disk"))):
            raise HealthError("loaded is for distilling, and needs memory, gpu, and disk as numbers")
        if busy is not None and not (kind == "distill" and _number(busy)):
            raise HealthError("busy is for distilling, and is a number of seconds")
        now = self.clock()
        chosen = self.chosen() if kind == "distill" else None
        interval = self.interval() if kind == "distill" else None
        listed = self.folders() if kind == "vacuum" and state.get("file") else None
        with self._lock:
            part = self._parts.get(name)
            if body.get("ending"):
                if part is not None:
                    self._end(part, "stopped")
                return {}
            if part is None:
                if len(self._parts) >= MAX_PARTS:
                    raise HealthError(f"knowr keeps reports from at most {MAX_PARTS} parts")
                part = self._parts[name] = Part(name, kind, stamp(), state, now, stamp(), float(every), caller=caller or {}, away=away)
                for other in [other for other in self._parts.values() if other.status != "running" and other.kind == part.kind and (kind != "vacuum" or other.client == part.client)]:
                    del self._parts[other.id]
                for other in self._parts.values():
                    if other is not part and kind in WATCHERS and part.client and other.status == "running" and (other.kind, other.client) == (kind, part.client):
                        self._end(other, "replaced")
                self._began(part)
            elif part.status != "running":
                part.status = "running"
                self._began(part)
            part.state, part.seen, part.seen_at, part.every = state, now, stamp(), float(every)
            if used is not None:
                part.samples.add(used["cpu"], now, used["memory"])
            if loaded is not None or busy is not None:
                name = str(state.get("name"))
                if self.model is None or self.model.name != name:
                    self.model = Model(name)
                if busy is not None:
                    self.model.busy.add(busy, now)
                if loaded is not None:
                    self.model.seen, self.model.disk = now, loaded["disk"]
                    self.model.memory.append((round(time.time()), loaded["memory"], loaded["gpu"]))
            if kind == "mcp":
                return {"disconnect": part.leaving}
            if (chosen is not None and state.get("name") != chosen) or (listed is not None and state["file"] != listed):
                part.restarting = True
            part.retry &= part.failures
            held = {"folders": self._held(part)} if kind == "vacuum" else {"interval": interval} if interval else {}
            return {**held, "paused": self._waits(part), "restart": part.restarting, "retry": [list(key) for key in sorted(part.retry)]}

    def _waits(self, part: Part) -> bool:
        """Whether a part has to wait: it's paused as a whole, or read-only mode is on."""
        return self.read_only or part.kind in self.paused or (part.kind == "vacuum" and _key(part.client) in self.paused)

    def _held(self, part: Part) -> list[str]:
        """The folders of a vacuum that are paused on their own."""
        return sorted({*_folders(self.paused), *_folders(self.paused, part.client)}) if part.kind == "vacuum" else []

    def _named(self, part: Part) -> str:
        """What a part is called: a vacuum also by its client, if there's more than one."""
        several = part.kind == "vacuum" and len({other.client for other in self._parts.values() if other.kind == "vacuum" and other.status != "replaced"}) > 1
        return _vacuum(part.caller.get("client_name")) if several else part.name

    def _began(self, part: Part) -> None:
        self._log(part, "connect" if part.kind == "mcp" else "start")

    def _log(self, part: Part, action: str, **values: Any) -> None:
        """Adds a part that began or ended to the access log."""
        self.record(action, **{**part.caller, "trigger": "session" if part.kind == "mcp" else "auto"}, targets=[] if part.kind == "mcp" else [part.kind], **values)

    def _end(self, part: Part, status: str) -> None:
        if part.kind == "mcp" or part.status == "running":
            self._log(part, "disconnect" if part.kind == "mcp" else "stop", **({"outcome": "failed", "reason": "lost"} if status == "lost" else {}))
        if part.kind == "mcp":
            del self._parts[part.id]
        elif part.status == "running":
            part.status = status

    def check(self) -> None:
        """Marks parts that stopped reporting, drops those gone for an hour, and samples what this container uses."""
        now = self.clock()
        with self._lock:
            for part in list(self._parts.values()):
                quiet = now - part.seen
                if part.status == "running" and quiet > part.every * MISSED:
                    self._end(part, "lost")
                elif part.status != "running" and quiet > (part.every * MISSED if part.status == "replaced" else KEEP_GONE):
                    del self._parts[part.id]
        used = usage()
        with self._lock:
            if used is not None:
                self.samples.add(used["cpu"], now, used["memory"])

    def keep_up(self, stop: threading.Event) -> None:
        """Runs check every SAMPLE_EVERY seconds until stop is set."""
        while not stop.wait(SAMPLE_EVERY):
            self.check()

    def snapshot(self) -> dict:
        """Everything the Health page shows, but for what a space holds."""
        now = self.clock()
        if self._size is None or now - self._size[0] > SIZE_EVERY:
            self._size = (now, folder_size(self.data))
        free = shutil.disk_usage(self.data).free
        with self._lock:
            parts = [
                {"id": part.id, "part": part.kind, "status": part.status, "started": part.started, "seen": part.seen_at, "state": part.state, "paused": self._waits(part), "held": self._held(part), "away": part.away, "restarting": part.restarting, "overdue": _overdue(part, now), "leaving": part.leaving, "client": part.client, "client_name": part.caller.get("client_name"), "version": part.caller.get("client_version"), "retry": [list(key) for key in sorted(part.retry)]}
                for part in self._parts.values()
                if part.status != "replaced"
            ]
            return {
                "now": stamp(),
                "version": __version__,
                "started": self.started,
                "read_only": self.read_only,
                "problems": self._problems(free, now),
                "parts": sorted(parts, key=lambda part: part["started"]),
                "services": [{"name": name, "running": running()} for name, running in self.children.items()],
                "resources": {"parts": self._used(), "model": self._model(now)},
                "storage": {"used": self._size[1], "free": free, "low": free < LOW_DISK},
            }

    def _model(self, now: float) -> dict | None:
        """What the model that distills uses. Its memory and disk are there if Ollama runs it on this computer."""
        names = {str(part.state.get("name")) for part in self._parts.values() if part.kind == "distill" and part.status == "running"}
        model = self.model
        if model is None or model.name not in names:
            return None
        answering = None if model.seen is None else now - model.seen <= MODEL_QUIET
        return {"name": model.name, "busy": [list(point[:2]) for point in model.busy.points], "answering": answering, "memory": [list(point) for point in model.memory], "disk": model.disk}

    def _used(self) -> list[dict]:
        """The CPU and memory of each of knowr's containers that has been measured."""
        containers = [("knowr", None, self.samples)] + [(part.kind, part.caller.get("client_name"), part.samples) for part in self._parts.values() if part.kind != "mcp" and part.status == "running"]
        return [{"part": name, "client_name": client, "points": [list(point) for point in samples.points]} for name, client, samples in containers if samples.points]

    def _problems(self, free: int, now: float) -> list[str]:
        found = []
        for part in self._parts.values():
            if part.status == "lost" and not part.away:
                found.append(_sentence(f"{self._named(part)} stopped reporting"))
            elif part.status == "stopped" and _overdue(part, now):
                found.append(_sentence(f"{self._named(part)} stopped to restart, and hasn't started again"))
            elif part.status == "running" and part.state.get("problem"):
                found.append(_sentence(f"{self._named(part)}: {part.state['problem']}"))
            if part.kind == "vacuum" and part.status == "running":
                for folder in part.state.get("folders") or []:
                    if asking := folder.get("asking"):
                        found.append(f"{'A project needs' if len(asking) == 1 else f'{len(asking)} projects need'} you to say if {'it is' if len(asking) == 1 else 'they are'} yours, on the Vacuum tab of the Configuration page")
            if part.status == "running" and part.state.get("given_up"):
                count = part.state["given_up"]
                found.append(f"{count} {'change' if count == 1 else 'changes'} failed every try and {'stays' if count == 1 else 'stay'} queued")
        found += [f"The {name} isn't running" for name, running in self.children.items() if not running()]
        if free < LOW_DISK:
            found.append(f"Less than {LOW_DISK // 1024**3} GB of disk space is free for knowr's data")
        return found


def _vacuum(client: str | None) -> str:
    return f"the vacuum {client}" if client else "the vacuum"


def _overdue(part: Part, now: float) -> bool:
    """Whether a part told to restart has been gone too long."""
    return part.restarting and now - part.seen > RESTART_TIME


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _number(value: Any) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


class Gauge:
    """Asks what a model uses, at most every SAMPLE_EVERY seconds, until its server turns out not to say."""

    def __init__(self, ask: Callable[[], dict | None], clock: Callable[[], float] = time.monotonic):
        self.ask = ask
        self.clock = clock
        self.asked: float | None = None
        self.silent = False

    def __call__(self) -> dict | None:
        """The answer, or None when it isn't time to ask, or there's no answer."""
        now = self.clock()
        if self.silent or (self.asked is not None and now - self.asked < SAMPLE_EVERY * 0.9):
            return None
        self.asked = now
        try:
            return self.ask()
        except Exception:
            self.silent = True
            return None


class Reporter:
    """Sends a part's state to the service every few seconds, and at once when it changes, from the first time it has
    any. A report that doesn't get
    through is dropped, and the next one carries everything."""

    def __init__(self, send: Callable[[dict], object], part: str, every: float = REPORT_EVERY, gauge: Callable[[], dict | None] = lambda: None, busy: Callable[[], float] | None = None):
        self.send = send
        self.gauge = gauge
        self.busy = busy
        self.part = part
        self.every = every
        self.id = secrets.token_hex(8)
        self.state: dict = {}
        self.paused = False
        self.folders: set[str] = set()
        self.restart = False
        self.interval: float | None = None
        self.retry: set[tuple[str, str]] = set()
        self._lock = threading.Lock()
        self._sending = threading.Lock()
        self._changed = threading.Event()
        self._stopping = False
        self._thread = threading.Thread(target=self._run, name="health", daemon=True)

    def __call__(self, **values: Any) -> None:
        """Updates the state."""
        with self._lock:
            self.state.update(values)
        self._changed.set()

    def hold(self) -> bool:
        """Asks the service now whether to wait, and returns its last answer if it can't be reached."""
        self._post()
        return self.paused

    def take_retries(self) -> set[tuple[str, str]]:
        """The changes the service said to try again since the last call."""
        found, self.retry = self.retry, set()
        return found

    def wait(self, seconds: float, stop: threading.Event) -> None:
        """Waits, but not past stop, a pause or a resume, a restart, a new interval, or a change to try again."""
        paused, folders, interval, end = self.paused, self.folders, self.interval, time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0 and not self.restart and not self.retry and self.paused == paused and self.folders == folders and self.interval == interval:
            if stop.wait(min(1.0, left)):
                return

    def __enter__(self) -> "Reporter":
        self._thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self._stopping = True
        self._changed.set()
        self._thread.join(timeout=self.every)
        if self.state:
            self._post(ending=True)

    def _run(self) -> None:
        self._changed.wait()
        while not self._stopping:
            self._changed.clear()
            self._post()
            self._changed.wait(self.every)

    def _post(self, **extra: Any) -> None:
        with self._sending, contextlib.suppress(Exception):
            with self._lock:
                state = dict(self.state)
            loaded = None if extra else self.gauge()
            if loaded is not None:
                extra["loaded"] = loaded
            if self.busy is not None:
                extra["busy"] = self.busy()
            answer = self.send({"id": self.id, "part": self.part, "every": self.every, "state": state, "usage": usage(), **extra})
            if isinstance(answer, dict):
                self.paused, self.restart = bool(answer.get("paused")), bool(answer.get("restart"))
                self.folders = set(answer.get("folders") or [])
                self.interval = answer.get("interval")
                self.retry = {(space, change) for space, change in answer.get("retry") or []}
