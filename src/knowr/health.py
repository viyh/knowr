"""What the web UI's Health page shows: what each part of knowr reports about itself, the CPU and memory of each
container, and recent activity. All of it is held in memory and starts over with the service.

It also passes on what a person asks of a watcher: to pause, resume, or restart, or to try a change again. The answer
to each report says so, and paused.yaml keeps what's paused.

A watcher or an MCP session sends a report every few seconds through the local socket (Reporter); the service keeps
the latest of each and notices when one stops (Health). Reports and activity never carry a source's or a claim's text.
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
KEEP_EVENTS = 200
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
    """What's paused: distill, vacuum, and each vacuum folder paused on its own, as vacuum/NAME."""
    if not path.is_file():
        return set()
    data = files.load_yaml(path, "paused")
    return {part for part in WATCHERS if data[part]} | {f"vacuum/{name}" for name in data["vacuum_folders"]}


def save_paused(path: Path, paused: set[str]) -> None:
    """Writes paused.yaml atomically."""
    data = {"version": 0, "vacuum": "vacuum" in paused, "vacuum_folders": _folders(paused), "distill": "distill" in paused}
    text = PAUSED_HEADER + yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
    edit.write(path, text)


def _folders(paused: set[str]) -> list[str]:
    """The names of the vacuum folders paused on their own."""
    return sorted(key.removeprefix("vacuum/") for key in paused if key.startswith("vacuum/"))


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
    again: set[tuple[str, str]] = field(default_factory=set)
    samples: Samples = field(default_factory=Samples)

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
    """What the parts of knowr reported, and what happened lately. The clock is monotonic; times shown are wall time.
    chosen gives the name of the model that should distill, if one is chosen, and folders the version of vacuum.yaml
    in the data folder, if the vacuum can use it."""

    def __init__(self, data: Path, paused_file: Path, clock: Callable[[], float] = time.monotonic, chosen: Callable[[], str | None] = lambda: None, folders: Callable[[], str | None] = lambda: None, interval: Callable[[], float | None] = lambda: None):
        self.chosen = chosen
        self.folders = folders
        self.interval = interval
        self.data = data
        self.paused_file = paused_file
        self.paused = load_paused(paused_file)
        self.clock = clock
        self.started = stamp()
        self.samples = Samples()
        self.model: Model | None = None
        self.children: dict[str, Callable[[], bool]] = {}
        self._parts: dict[str, Part] = {}
        self._events: deque = deque(maxlen=KEEP_EVENTS)
        self._tokens: dict[str, dict] = {}
        self._searches: deque = deque(maxlen=1000)
        self._vacuumed: deque = deque(maxlen=1000)
        self._refused = {"count": 0, "last": None}
        self._size: tuple[float, int] | None = None
        self._lock = threading.Lock()

    def event(self, kind: str, text: str, space: str | None = None, change: str | None = None) -> None:
        """Adds a line of activity: its kind, what happened, and the change it links to."""
        with self._lock:
            self._add(kind, text, space, change)

    def _add(self, kind: str, text: str, space: str | None = None, change: str | None = None) -> None:
        self._events.appendleft({"when": stamp(), "kind": kind, "text": text, "space": space, "change": change})

    def vacuumed(self, files: int) -> None:
        """Counts files the vacuum sent that knowr stored."""
        with self._lock:
            self._vacuumed.append((self.clock(), files))

    def control(self, action: str, kind: str, folder: str | None = None) -> str:
        """Pauses, resumes, or restarts the vacuum or distilling, or pauses or resumes one vacuum folder, and returns its
        name. Only a running one can be paused or restarted; a paused one can be resumed whether or not it's running."""
        if action not in ACTIONS:
            raise HealthError("the actions are " + ", ".join(ACTIONS))
        if kind not in WATCHERS:
            raise HealthError("only distill and vacuum can be paused, resumed, or restarted")
        if folder is not None and (kind != "vacuum" or action == "restart"):
            raise HealthError("only the vacuum's folders can be paused or resumed on their own")
        name = "distilling" if kind == "distill" else "the vacuum" if folder is None else f"vacuuming {folder}"
        key = kind if folder is None else f"{kind}/{folder}"
        with self._lock:
            parts = [part for part in self._parts.values() if part.kind == kind and part.status == "running" and (folder is None or folder in part.folders)]
            if action == "resume" and key not in self.paused:
                raise HealthError(f"{name} isn't paused")
            if action != "resume" and not parts:
                raise HealthError(f"{name} isn't running")
            if action == "restart":
                for part in parts:
                    part.restarting = True
            else:
                changed = self.paused | {key} if action == "pause" else self.paused - {key}
                if changed != self.paused:
                    save_paused(self.paused_file, changed)
                    self.paused = changed
            self._add(action, _sentence(f"{name} was {ACTIONS[action]}"))
            return name

    def try_again(self, space: str, change: str) -> list[str]:
        """Has each running model that gave up on a change try it again, and returns their names."""
        with self._lock:
            parts = [part for part in self._parts.values() if part.status == "running" and (space, change) in part.failures]
            if not parts:
                raise HealthError("no running model gave up on that change")
            for part in parts:
                part.again.add((space, change))
            names = sorted(str(part.state.get("name")) for part in parts)
            self._add("again", f"{' and '.join(names)} was told to try a change again" if len(names) == 1 else f"{' and '.join(names)} were told to try a change again", space, change)
            return names

    def set_aside(self, space: str) -> frozenset[str]:
        """The changes in a space that every running model there gave up on and wasn't told to try again."""
        with self._lock:
            parts = [part for part in self._parts.values() if part.kind == "distill" and part.status == "running" and part.state.get("space") in (None, space)]
            found = [{change for name, change in part.failures - part.again if name == space} for part in parts]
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

    def forget(self, tokens: list[str]) -> None:
        """Stops showing tokens that were revoked."""
        with self._lock:
            for token in tokens:
                self._tokens.pop(token, None)

    def report(self, body: dict) -> dict:
        """Takes a part's report, and answers a watcher with whether it should wait or restart and which changes to try
        again, distilling with how often to check, and an MCP session with whether it should disconnect. A watcher whose model is no longer the chosen one,
        or whose vacuum.yaml has changed, restarts. One that starts takes the place of the one that's gone."""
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
                part = self._parts[name] = Part(name, kind, stamp(), state, now, stamp(), float(every))
                for other in [other for other in self._parts.values() if other.status != "running" and other.kind == part.kind]:
                    del self._parts[other.id]
                self._add("part", f"{part.name} connected" if kind == "mcp" else _sentence(f"{part.name} started"))
            elif part.status != "running":
                part.status = "running"
                self._add("part", _sentence(f"{part.name} is reporting again"))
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
            part.again &= part.failures
            held = {"folders": _folders(self.paused)} if kind == "vacuum" else {"interval": interval} if interval else {}
            return {**held, "paused": part.kind in self.paused, "restart": part.restarting, "again": [list(key) for key in sorted(part.again)]}

    def _end(self, part: Part, status: str) -> None:
        if part.kind == "mcp":
            del self._parts[part.id]
            self._add("part", f"{part.name} was disconnected" if part.leaving else f"{part.name} disconnected")
        elif part.status == "running":
            part.status = status
            self._add("part" if status == "stopped" else "problem", _sentence(f"{part.name} {'stopped' if status == 'stopped' else 'stopped reporting'}"))

    def check(self) -> None:
        """Marks parts that stopped reporting, drops those gone for an hour, and samples what this container uses."""
        now = self.clock()
        with self._lock:
            for part in list(self._parts.values()):
                quiet = now - part.seen
                if part.status == "running" and quiet > part.every * MISSED:
                    self._end(part, "lost")
                elif part.status != "running" and quiet > KEEP_GONE:
                    del self._parts[part.id]
        used = usage()
        with self._lock:
            if used is not None:
                self.samples.add(used["cpu"], now, used["memory"])

    def keep_up(self, stop: threading.Event) -> None:
        """Runs check every SAMPLE_EVERY seconds until stop is set."""
        while not stop.wait(SAMPLE_EVERY):
            self.check()

    def request(self, path: str, status: int, seconds: float, token: str | None, client: str | None, port: bool) -> None:
        """Counts a request: searches and how long they took, each token's last use, and the requests the port refused."""
        with self._lock:
            if path.endswith("/ask") and status == 200:
                self._searches.append((self.clock(), seconds))
            if token is not None:
                count = self._tokens[token]["requests"] + 1 if token in self._tokens else 1
                self._tokens[token] = {"token": token, "client": (client or "")[:200] or None, "last": stamp(), "requests": count}
            elif port and status in (401, 403):
                self._refused = {"count": self._refused["count"] + 1, "last": stamp()}

    def snapshot(self) -> dict:
        """Everything the Health page shows, but for what a space holds."""
        now = self.clock()
        if self._size is None or now - self._size[0] > SIZE_EVERY:
            self._size = (now, folder_size(self.data))
        free = shutil.disk_usage(self.data).free
        with self._lock:
            hour = [seconds for moment, seconds in self._searches if now - moment <= 3600]
            parts = [
                {"id": part.id, "part": part.kind, "status": part.status, "started": part.started, "seen": part.seen_at, "state": part.state, "paused": part.kind in self.paused, "held": _folders(self.paused) if part.kind == "vacuum" else [], "restarting": part.restarting, "overdue": _overdue(part, now), "leaving": part.leaving, "again": [list(key) for key in sorted(part.again)]}
                for part in self._parts.values()
            ]
            return {
                "now": stamp(),
                "version": __version__,
                "started": self.started,
                "problems": self._problems(free, now),
                "parts": sorted(parts, key=lambda part: part["started"]),
                "services": [{"name": name, "running": running()} for name, running in self.children.items()],
                "resources": {"parts": self._used(), "model": self._model(now)},
                "tokens": sorted(self._tokens.values(), key=lambda item: item["last"], reverse=True),
                "refused": dict(self._refused),
                "searches": {"hour": len(hour), "average": round(sum(hour) / len(hour), 3) if hour else None},
                "vacuumed": {"hour": sum(files for moment, files in self._vacuumed if now - moment <= 3600)},
                "storage": {"used": self._size[1], "free": free, "low": free < LOW_DISK},
                "events": list(self._events),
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
        containers = [("knowr", self.samples)] + [(part.kind, part.samples) for part in self._parts.values() if part.kind != "mcp" and part.status == "running"]
        return [{"part": name, "points": [list(point) for point in samples.points]} for name, samples in containers if samples.points]

    def _problems(self, free: int, now: float) -> list[str]:
        found = []
        for part in self._parts.values():
            if part.status == "lost":
                found.append(_sentence(f"{part.name} stopped reporting"))
            elif part.status == "stopped" and _overdue(part, now):
                found.append(_sentence(f"{part.name} stopped to restart, and hasn't started again"))
            elif part.status == "running" and part.state.get("problem"):
                found.append(_sentence(f"{part.name}: {part.state['problem']}"))
            if part.kind == "vacuum" and part.status == "running":
                for folder in part.state.get("folders") or []:
                    if asking := folder.get("asking"):
                        found.append(f"{'A project needs' if len(asking) == 1 else f'{len(asking)} projects need'} you to say if {'it is' if len(asking) == 1 else 'they are'} yours, on the Vacuum tab of the Configuration page")
            if part.status == "running" and part.state.get("given_up"):
                count = part.state["given_up"]
                found.append(f"{count} {'change' if count == 1 else 'changes'} failed every try and {'stays' if count == 1 else 'stay'} queued")
        found += [_sentence(f"{name} isn't running") for name, running in self.children.items() if not running()]
        if free < LOW_DISK:
            found.append(f"Less than {LOW_DISK // 1024**3} GB of disk space is free for knowr's data")
        return found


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
        self.again: set[tuple[str, str]] = set()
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

    def take_again(self) -> set[tuple[str, str]]:
        """The changes the service said to try again since the last call."""
        found, self.again = self.again, set()
        return found

    def wait(self, seconds: float, stop: threading.Event) -> None:
        """Waits, but not past stop, a pause or a resume, a restart, a new interval, or a change to try again."""
        paused, folders, interval, end = self.paused, self.folders, self.interval, time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0 and not self.restart and not self.again and self.paused == paused and self.folders == folders and self.interval == interval:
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
                self.again = {(space, change) for space, change in answer.get("again") or []}
