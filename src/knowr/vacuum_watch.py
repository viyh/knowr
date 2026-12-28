"""knowr vacuum --watch: checks the vacuum's folders, sends each file once it has stopped changing, and records those that are gone."""

import os
import threading
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import IO, Any

from knowr import vacuum
from knowr.client import Client, ServiceError, Unreachable
from knowr.health import stamp
from knowr.vacuum import DEFAULT_INTERVAL, DEFAULT_SETTLE, OTHER_DEVICE, Candidate, Folder, Found, Sent, Skipped, find_spaces, read, shown
from knowr.watching import STALE_EXIT, say
from knowr.words import plural

REFUSALS = 3
"""The most refused files that a problem names."""

Place = tuple[str, str]
"""Where knowr has a file: the space, and the file's path."""


@dataclass
class Tracked:
    """A file as it was last read, since when it has been that way, and the hash of what knowr has of it."""

    signature: tuple[int, int, int]
    sha256: str
    stable_since: float
    sent: str | None


def watch(client: Client, space: str, folders: list[Folder], out: IO[str], **options: Any) -> int:
    """Checks the folders until it's told to stop. The options are Watcher's.

    Returns STALE_EXIT when a file mounted on its own was replaced or removed, a space that files wait for can be used,
    or it's told to restart, so Docker restarts the container with the new file mounted, and 0 once it's told to stop.
    Each comes after the check in progress."""
    return Watcher(client, space, folders, out, **options).run()


@dataclass(kw_only=True)
class Watcher:
    """Checks the folders every interval, and sends each changed file once it has stayed unchanged for settle.

    A file knowr shows that has been gone from its folder for settle is recorded as deleted, at once for one that was
    already gone at the start. One that goes to another space than it's in is recorded as no longer collected in that
    one, once the other has it."""

    client: Client = field(kw_only=False)
    space: str = field(kw_only=False)
    folders: list[Folder] = field(kw_only=False)
    out: IO[str] = field(kw_only=False)
    interval: float = DEFAULT_INTERVAL
    settle: float = DEFAULT_SETTLE
    paused: Callable[[], bool] = lambda: False
    """Whether to keep checking, but send and record nothing. It asks before it does either."""
    held: Callable[[], Collection[str]] = set
    """The names of the folders that are paused on their own."""
    restart: Callable[[], bool] = lambda: False
    unmounted: Collection[str] = ()
    """Folders that are listed but not mounted, which it only reports."""
    about: dict | None = None
    report: Callable[..., None] = lambda **values: None
    """Is told what the Health page shows, as it changes, and first, what about has."""
    stop: threading.Event = field(default_factory=threading.Event)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], object] | None = None
    cycles: int | None = None
    """How many checks it makes, if it doesn't go on until it's told to stop."""

    def __post_init__(self) -> None:
        self.sleep = self.sleep or self.stop.wait
        self.named = {folder.name: folder for folder in self.folders}
        self.rows = {folder.name: _row(folder.name) for folder in self.folders}
        """What the Health page shows of each folder."""
        self.singles = [path for folder in self.folders for path in vacuum.single_files(folder)]
        self.holding: set[str] = set()
        self.tracked: dict[str, Tracked] = {}
        self.skipped: dict[str, str] = {}
        self.refused: dict[str, str] = {}
        """Why each file wasn't read, or wasn't taken since another device sends it, by its path."""
        self.present: set[str] = set()
        self.goes: dict[str, str | None] = {}
        """The space that each file goes to, or None for one the vacuum can't use."""
        self.missing: dict[Place, float] = {}
        """Since when each file that knowr shows has been gone."""

    def run(self) -> int:
        self._start()
        cycle = 0
        while (self.cycles is None or cycle < self.cycles) and not self.stop.is_set():
            if why := self._outdated(first=not cycle):
                self._say(why)
                return STALE_EXIT
            now = self.clock()
            ready = self._check(now)
            gone = self._gone(now, first=not cycle)
            if ready or gone or self._left():
                self._hold()
            for name in self.rows:
                self._handle(name, ready, gone, now)
            self._report(checked=stamp(), unread=vacuum.unread_projects(self.folders, self.stored.values()))
            cycle += 1
            if self.cycles is None or cycle < self.cycles:
                self.sleep(self.interval)
        if self.stop.is_set():
            self._say("stopping on request")
        return 0

    def _start(self) -> None:
        """Finds the spaces, and what each has from the folders."""
        self.spaces, self.known = find_spaces(self.client, self.space, self.folders)
        self.stored = {place: origin for folder in self.folders for place, origin in shown(self.known, folder).items()}
        self.owner = {path: folder.name for folder in self.folders for _, path in shown(self.known, folder)}
        for name in self.unmounted:
            self._say(f"{name} isn't mounted; run knowr start, so the vacuum can see it")
        self._say(f"watching {', '.join(folder.name for folder in self.folders) or 'nothing'} every {self.interval:g}s, sending changes after {self.settle:g}s")
        self._report(space=self.space, interval=self.interval, settle=self.settle, **(self.about or {}))

    def _outdated(self, first: bool) -> str | None:
        """Why the container has to start again, if it does."""
        if self.restart():
            return "told to restart; stopping so Docker starts the vacuum again"
        if not first and self.spaces.problems and self._spaces_changed():
            return "the spaces it can use have changed; stopping so Docker starts the vacuum again"
        for path in self.singles:
            if _stale(path):
                return f"{path.name} was replaced or removed; stopping so Docker mounts it again"
        return None

    def _spaces_changed(self) -> bool:
        """Whether the spaces that the vacuum can't use have changed. While knowr doesn't answer, they haven't."""
        try:
            return find_spaces(self.client, self.space, self.folders)[0].problems != self.spaces.problems
        except Unreachable:
            return False
        except ServiceError as error:
            if not error.passes:
                raise
            return False

    def _check(self, now: float) -> list[Candidate]:
        """Looks at every file there is, and returns those to send."""
        ready, self.present = [], set()
        for folder in self.folders:
            projects = vacuum.found_projects(folder, vacuum.collected(self.stored.values()))
            if folder.find:
                self.rows[folder.name]["asking"] = [{"project": project.path, "owner": project.owner} for project in projects if not project.mine]
            for candidate in vacuum.candidates(folder, projects):
                key = candidate.display
                if key in self.present:
                    continue
                self.owner[key], self.goes[key] = folder.name, self.spaces.ids.get(candidate.space)
                entry = self._look(candidate, now)
                if entry and self.goes[key] and entry.sha256 != entry.sent and now - entry.stable_since >= self.settle:
                    ready.append(candidate)
        for key in sorted(set(self.tracked) - self.present - {path for _, path in self.stored}):
            self._say(f"Gone before it was sent: {key}")
            del self.tracked[key]
        return ready

    def _look(self, candidate: Candidate, now: float) -> Tracked | None:
        """What's known of a file that's there, which is read again if it changed, or None if it isn't there or can't be read."""
        key = candidate.display
        try:
            status = candidate.path.lstat()
        except FileNotFoundError:
            return None
        self.present.add(key)
        entry = self.tracked.get(key)
        if entry and entry.signature == (status.st_ino, status.st_size, status.st_mtime_ns):
            return entry
        found = read(candidate)
        if not isinstance(found, Found):
            if isinstance(found, Skipped) and self.skipped.get(key) != found.reason:
                self.skipped[key] = found.reason
                self._say(f"Skipped {key}: {found.reason}")
            return None
        self.skipped.pop(key, None)
        if entry is None:
            space = self.goes[key]
            latest = self.known[space][candidate.folder.origin_preset].get(key) if space else None
            sent = latest["sha256"] if latest and not latest.get("deleted") else None
            entry = self.tracked[key] = Tracked(found.signature, found.sha256, found.modified, sent)
        elif found.sha256 != entry.sha256:
            entry.signature, entry.sha256, entry.stable_since = found.signature, found.sha256, now
        else:
            entry.signature = found.signature
        return entry

    def _gone(self, now: float, first: bool) -> list[Place]:
        """The files knowr shows that have been gone for long enough. Those in a folder that isn't there now aren't."""
        away = tuple(f"{parent}/" for folder in self.folders for parent in vacuum.empty_parents(folder))
        gone = []
        for place in sorted(self.stored):
            if place[1] in self.present or place[1].startswith(away):
                self.missing.pop(place, None)
            elif now - self.missing.setdefault(place, now - self.settle if first else now) >= self.settle:
                gone.append(place)
        return gone

    def _left(self) -> list[Place]:
        """The files that are still in a space they no longer go to, and in the one they do."""
        return sorted((space, path) for space, path in self.stored if path in self.present and self.goes[path] not in (None, space) and (self.goes[path], path) in self.stored)

    def _hold(self) -> None:
        """Asks which folders are paused, and logs those that weren't, and those that were."""
        everything = set(self.rows)
        before, self.holding = self.holding, everything if self.paused() else everything & set(self.held())
        for word, names in (("paused", self.holding - before), ("resumed", before - self.holding)):
            if names:
                self._say(word if names == everything else f"{word} {', '.join(sorted(names))}")

    def _handle(self, name: str, ready: list[Candidate], gone: list[Place], now: float) -> None:
        """Sends what's ready in a folder and records what's gone, unless it's paused, and works out what the Health page shows."""
        row, problem = self.rows[name], None
        row["problem"] = None
        if name not in self.holding:
            if sending := [candidate for candidate in ready if candidate.folder.name == name]:
                count, problem = self._send(sending, now)
                if count:
                    row["sent"] += count
                    row["last_sent"] = {"when": stamp(), "files": count}
                    self._report()
            if going := [place for place in gone if self.owner[place[1]] == name]:
                self._record_gone(going, now)
                for place in going:
                    if place not in self.stored:
                        self.tracked.pop(place[1], None)
                        self.refused.pop(place[1], None)
            if left := [place for place in self._left() if self.owner[place[1]] == name]:
                self._record_gone(left, now, moved=True)
        others = [self.spaces.problems[given] for given, _ in self.named[name].spaces if given in self.spaces.problems]
        mine = {path for path, owner in self.owner.items() if owner == name}
        row["problem"] = "; ".join(filter(None, [problem, *others, _refusals([self.refused[key] for key in sorted(self.present & self.refused.keys() & mine)])])) or None
        row["files"] = len(self.present & self.tracked.keys() & mine)
        row["settling"] = sum(1 for key in self.tracked.keys() & mine if self.tracked[key].sha256 != self.tracked[key].sent)
        row["skipped"] = len(self.present & self.skipped.keys() & mine)

    def _send(self, ready: list[Candidate], now: float) -> tuple[int, str | None]:
        """Sends files, and returns how many got through and what kept the rest from it. A space that turns the vacuum
        down keeps only its own files waiting, unless it's the one that the rest go to."""
        found = []
        for candidate in ready:
            item = read(candidate)
            entry = self.tracked[candidate.display]
            if isinstance(item, Found) and item.sha256 == entry.sha256:
                found.append(item)
            elif isinstance(item, Found):
                entry.signature, entry.sha256, entry.stable_since = item.signature, item.sha256, now
        count, problems = 0, []
        for space, where, files in vacuum.by_space(found, self.spaces):
            sent: list[Sent] = []
            try:
                for _, items in vacuum.by_batch(files):
                    for batch in vacuum.send(self.client, space, items, len(self.folders) > 1):
                        sent.append(batch)
                        for item, result in batch.results:
                            self._sent(space, item, result)
            except (Unreachable, ServiceError) as error:
                if isinstance(error, ServiceError) and not error.passes and space == self.spaces.ids[""]:
                    raise
                unsent = len(files) - sum(len(batch.results) for batch in sent)
                problems.append(f"couldn't send {plural(unsent, 'file')}{where}, will try again: {error}")
                self._say(problems[-1])
            for line in vacuum.summary(sent, where):
                self._say(line)
            count += sum(len(batch.results) for batch in sent)
        return count, "; ".join(problems) or None

    def _sent(self, space: str, item: Found, result: dict) -> None:
        """Remembers what knowr said of a file."""
        candidate = item.candidate
        key = candidate.display
        self.tracked[key].sent = item.sha256
        self.refused.pop(key, None)
        if result["status"] != "rejected":
            self.stored[space, key] = {
                "preset": candidate.folder.origin_preset, "path": key, "label": candidate.origin_label, "project": candidate.project, "source": result.get("receipt", {}).get("source"), "space": space,
            }  # fmt: skip
        elif result.get("reason") == OTHER_DEVICE:
            self.refused[key] = result["error"]

    def _record_gone(self, places: list[Place], now: float, moved: bool = False) -> None:
        try:
            lines = vacuum.record_deletions(self.client, [self.stored[place] for place in places], datetime.fromtimestamp(now), self.spaces, moved)
        except (Unreachable, ServiceError) as error:
            if isinstance(error, ServiceError) and not error.passes:
                raise
            self._say(f"couldn't record {plural(len(places), 'deletion')}, will try again: {error}")
            return
        for place in places:
            self.stored.pop(place, None)
            self.missing.pop(place, None)
        for line in lines:
            self._say(line)

    def _report(self, **values: object) -> None:
        rows = [dict(row) for row in self.rows.values()] + [_row(name, f"{name} isn't mounted yet") for name in self.unmounted]
        self.report(folders=rows, problem="; ".join(row["problem"] for row in rows if row["problem"]) or None, **values)

    def _say(self, message: str) -> None:
        say(self.out, message)


def _row(name: str, problem: str | None = None) -> dict:
    return {"name": name, "files": 0, "settling": 0, "skipped": 0, "sent": 0, "last_sent": None, "problem": problem}


def _refusals(errors: list[str]) -> str | None:
    """What to say about files that another device sends, naming the first few."""
    more = len(errors) - REFUSALS
    return "; ".join(errors[:REFUSALS] + ([f"{plural(more, 'other file')} refused the same way"] if more > 0 else [])) or None


def _stale(path: Path) -> bool:
    """Whether a file mounted on its own is gone, or was unlinked on the host (replaced by rename)."""
    try:
        return os.stat(path).st_nlink == 0
    except FileNotFoundError:
        return True
