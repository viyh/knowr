"""knowr distill --watch: distills each queued change as it comes, within a daily limit, and keeps what failed for a person to read."""

import json
import os
import re
import threading
import time
import traceback
from collections import Counter, deque
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from knowr.answers import Outcome, distill
from knowr.changes import CHANGE_ID
from knowr.client import Client, ServiceError, Unreachable
from knowr.health import stamp
from knowr.models import FILE, ModelError, key
from knowr.operations import failures as kinds
from knowr.watching import STALE_EXIT, say


class LimitReached(ModelError):
    """A model has had its daily_limit of requests for today."""


class Replaced(Exception):
    """A change changed or closed while it was distilled."""


KEEP_FAILED = 20
KEEP_RUNS = 20
KEEP_FAILURES = 50
UNPICKED = "no space is picked for this model, so it distills nothing"
REPLACED = "{}: changed or closed while it was distilled, so this run stopped"


Key = tuple[str, str]
"""A change: its space's ID, and its own."""


def watch(client: Client, space: str | None, name: str, entry: dict, out: IO[str], **options: Any) -> int:
    """Distills each queued change in turn with a model, until it's told to stop. The options are Watcher's.

    Returns STALE_EXIT once models.yaml changed, or it's told to restart, so Docker starts it again, and 0 once it's told
    to stop. Each comes after the change in progress."""
    return Watcher(client, space, name, entry, out, **options).run()


@dataclass(kw_only=True)
class Watcher:
    """Distills each queued change in turn with a model, every interval.

    A change whose tries run out isn't tried again until it changes, or until someone asks, which puts it first. That's
    kept in memory, so after a restart it gets one more go. A model that fails ends the round, and the change it failed
    on goes last in the next, so one that always fails can't hold up the rest. Before each request, it checks that the
    change hasn't changed or closed since it was listed, and leaves it when it has. With daily_limit, the model gets at
    most that many requests a day, by the local date, counted from when this started."""

    client: Client = field(kw_only=False)
    space: str | None = field(kw_only=False)
    """The ID of the only space it distills, or None for those that spaces gives. Then a change is named with its space."""
    name: str = field(kw_only=False)
    entry: dict = field(kw_only=False)
    """The model's name in models.yaml, and what's there."""
    out: IO[str] = field(kw_only=False)
    space_name: str | None = None
    spaces: Callable[[], Mapping[str, str]] | None = None
    """The name of each space by its ID, asked for each round."""
    only: Callable[[], Collection[str]] | None = None
    """For a hosted model, the IDs of the spaces picked for it. It leaves the rest, and asks again before each change."""
    locked: Sequence[str] = ()
    """The models whose keys it doesn't have, for the Health page."""
    keep: Path | None = None
    """The folder where each failed run is kept for a person to read, until the change distills (see save_failed)."""
    interval: float = 60.0
    pace: Callable[[], float | None] = lambda: None
    """The interval from now on, if it has changed."""
    ready: Callable[[], str | None] = lambda: None
    """Why the model can't be used. It distills nothing until there's no reason, and asks again each round."""
    changed: Callable[[], bool] = lambda: False
    """Whether models.yaml has changed."""
    paused: Callable[[], bool] = lambda: False
    restart: Callable[[], bool] = lambda: False
    retry: Callable[[], set[Key]] = set
    """The changes that someone asked to have tried again."""
    report: Callable[..., None] = lambda **values: None
    """Is told what the Health page shows, as it changes."""
    stop: threading.Event = field(default_factory=threading.Event)
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], object] | None = None
    cycles: int | None = None
    """How many rounds it goes on for, if not until it's told to stop."""

    def __post_init__(self) -> None:
        self.sleep = self.sleep or self.stop.wait
        self.limit = self.entry.get("daily_limit")
        self.day: date | None = None
        self.used = 0
        self.names: Mapping[str, str] = {}
        self.heads: dict[Key, str] = {}
        """Each queued change's commit, as it was listed."""
        self.prompt: tuple[str, dict] | None = None
        """What the model is told, and the schema of its answer, fetched once a round."""
        self.working: dict | None = None
        self.holding = False
        self.unready: str | None = ""
        self.said: str | None = None
        self.about: Key | None = None
        """The last problem that was logged, and the change it's about."""
        self.given_up: dict[Key, str] = {}
        self.failures: dict[Key, dict] = {}
        """The changes whose tries ran out, each with its commit then, and what the Health page says of it."""
        self.failed: set[Key] = set()
        """The changes that the model failed on, which go last."""
        self.wanted: set[Key] = set()
        """The changes to try again, which go first."""
        self.totals = {"applied": 0, "waiting": 0, "queued": 0, "seconds": 0.0, "tokens": 0, "failed": {}}
        self.runs: list[dict] = []

    def run(self) -> int:
        self._start()
        cycle = 0
        while (self.cycles is None or cycle < self.cycles) and not self.stop.is_set():
            if self.restart():
                self._say("told to restart; stopping so Docker starts the watcher again")
                return STALE_EXIT
            if self.changed():
                self._say(f"{FILE} changed; stopping so Docker starts the watcher with it")
                return STALE_EXIT
            today = datetime.fromtimestamp(self.clock()).date()
            if today != self.day:
                self.day, self.used = today, 0
            queue = self._queue()
            self.report(checked=stamp(), used=self.used)
            self._report_failures()
            if self._can_start():
                self._round(queue)
            cycle += 1
            if self.cycles is None or cycle < self.cycles:
                self._wait()
        if self.stop.is_set():
            self._say("stopping on request")
        return 0

    def _start(self) -> None:
        self.report(
            name=self.name, model=self.entry.get("model") or self.entry["command"][0], interval=self.interval, limit=self.limit, space=None if self.spaces is not None else self.space,
            used=0, given_up=0, failures=[], totals=self.totals, runs=[], locked=list(self.locked),
        )  # fmt: skip
        where = f"space {self.space_name or self.space}" if self.spaces is None else "every space" if self.only is None else "the spaces picked for it"
        self._say(f"distilling queued changes in {where} with {self.name} every {self.interval:g}s" + (f", at most {self.limit} requests a day" if self.limit else ""))

    def _wait(self) -> None:
        if (every := self.pace()) and every != self.interval:
            self.interval = every
            self._say(f"checking every {self.interval:g}s")
        self.report(checked=stamp(), interval=self.interval)
        self.sleep(self.interval)

    def _queue(self) -> deque[Key]:
        """The changes to distill in this round, in order, or none if knowr can't list them."""
        try:
            defrags, missed = self._list()
        except (Unreachable, ServiceError) as error:
            self._problem(f"can't list the changes: {error}")
            return deque()
        said = self.said
        if missed:
            space, error = next(iter(missed.items()))
            self._problem(f"can't list the changes in {self.names[space]}: {error}")
        elif said is not None and (said.startswith("can't list") or (said == UNPICKED and self.names) or (self.about is not None and self.about not in self.heads)):
            self._solved()
        self.given_up = {key: head for key, head in self.given_up.items() if self.heads.get(key) == head or key[0] in missed}
        self.failures = {key: self.failures[key] for key in self.given_up}
        self._take_retries()
        self.failed = {key for key in self.failed if key in self.heads or key[0] in missed}
        self.wanted = {key for key in self.wanted if key in self.heads or key[0] in missed}
        if not self.names and self.only is not None:
            self._problem(UNPICKED)
        return deque(sorted((key for key in self.heads if key not in self.given_up), key=lambda key: (key not in self.wanted, key in self.failed, key in defrags)))

    def _list(self) -> tuple[set[Key], dict[str, ServiceError]]:
        """Lists the spaces, and the changes queued in each. Returns those that are defrags, and why each space that
        couldn't be listed wasn't. Raises if none could."""
        self.names = self.spaces() if self.spaces is not None else {self.space: self.space_name or self.space}
        if self.only is not None:
            picked = self.only()
            self.names = {space: name for space, name in self.names.items() if space in picked}
        self.heads, defrags, missed = {}, set(), {}
        for space in self.names:
            try:
                listing = self.client.get("s", space, "queue")["changes"]
            except ServiceError as error:
                missed[space] = error
                if len(missed) == len(self.names):
                    raise
                continue
            self.heads |= {(space, item["change"]): item["head"] for item in listing if item["status"] == "queued"}
            defrags |= {(space, item["change"]) for item in listing if item.get("origins") == ["told via defrag"]}
        return defrags, missed

    def _can_start(self) -> bool:
        """Whether the model can be used. Once it can, it isn't checked again."""
        if self.unready is None:
            return True
        before, self.unready = self.unready, self.ready()
        if self.unready is not None:
            self._problem(self.unready)
            return False
        if before and self.said == before:
            self._solved()
        return True

    def _round(self, queue: deque[Key]) -> None:
        self.prompt = None
        while queue and not self.stop.is_set() and not self.restart():
            queue.extendleft(self._take_retries())
            if self.paused() != self.holding:
                self.holding = not self.holding
                self._say("paused" if self.holding else "resumed")
            if self.holding:
                return
            if self.limit is not None and self.used >= self.limit:
                self._problem(self._used_up())
                return
            if not self._distill(queue.popleft()):
                return

    def _distill(self, key: Key) -> bool:
        """Distills a change, and returns whether to go on to the next."""
        space, change = key
        label = f"{self.names[space]}/{change}" if self.spaces is not None else change
        self.wanted.discard(key)
        try:
            if self.only is not None and space not in self.only():
                return True
            if self.prompt is None:
                self.prompt = self.client.get("prompts", "distill")["text"], self.client.get("schema", "operations")
            self.working = {"space": space, "change": change, "since": stamp(), "requests": 0}
            self.report(working=dict(self.working))
            outcome = distill(self.client, space, self.name, self.entry, change, *self.prompt, before_call=lambda: self._spend(key))
        except LimitReached as error:
            self._problem(str(error))
            return False
        except Replaced:
            self._say(REPLACED.format(label))
            return True
        except (ModelError, Unreachable) as error:
            self.failed.add(key)
            self._problem(f"{label}: still queued: {error}", key)
            return False
        except ServiceError as error:
            if self._replaced(key):
                self._say(REPLACED.format(label))
                return True
            self.failed.add(key)
            self._problem(f"{label}: still queued: {error}", key)
            return True
        except Exception as error:
            self.failed.add(key)
            self.out.write(traceback.format_exc())
            self._problem(f"{label}: still queued after an unexpected error, {type(error).__name__}: {error}; the watcher goes on", key)
            return True
        finally:
            self.working = None
            self.report(working=None)
        self.said = None
        self.failed.discard(key)
        self._distilled(key, label, outcome)
        return True

    def _spend(self, key: Key) -> None:
        """Counts a request to the model, or raises to stop the run before it."""
        if self._replaced(key):
            raise Replaced
        if self.limit is not None and self.used >= self.limit:
            raise LimitReached(self._used_up())
        self.used += 1
        self.working["requests"] += 1
        self.report(working=dict(self.working), used=self.used)

    def _used_up(self) -> str:
        return f"{self.name} has had its {self.limit} requests for today; the rest wait until tomorrow"

    def _replaced(self, key: Key) -> bool:
        """Whether a change has changed or closed since it was listed. When knowr can't say, it hasn't."""
        space, change = key
        try:
            listing = self.client.get("s", space, "queue")["changes"]
        except (Unreachable, ServiceError):
            return False
        return not any((item["change"], item["head"], item["status"]) == (change, self.heads[key], "queued") for item in listing)

    def _distilled(self, key: Key, label: str, outcome: Outcome) -> None:
        """Logs, reports, and keeps how a run ended."""
        space, change = key
        tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}" + (f" ({kinds(outcome.failed)})" if outcome.failed else "")
        if outcome.status == "queued":
            self.given_up[key] = self.heads[key]
            self.failures[key] = {"space": space, "change": change, "when": stamp(), "tries": outcome.tries, **failing(outcome)}
            self._say(f"{label}: still queued after {tries} by {self.name}, {outcome.seconds:.1f}s; it waits until it changes: {outcome.detail}")
        else:
            count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
            self._say(f"{label}: {outcome.status} by {self.name} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}")
        tokens = sum(reply["tokens"] or 0 for reply in outcome.replies)
        totals = self.totals
        self.totals = {**totals, outcome.status: totals[outcome.status] + 1, "seconds": totals["seconds"] + outcome.seconds, "tokens": totals["tokens"] + tokens, "failed": dict(Counter(totals["failed"]) + Counter(outcome.failed))}
        run = {"space": space, "change": change, "status": outcome.status, "when": stamp(), "tries": outcome.tries, "seconds": round(outcome.seconds, 1), "tokens": tokens, "failed": outcome.failed}
        self.runs = [run, *self.runs][:KEEP_RUNS]
        self.report(totals=self.totals, runs=self.runs, problem=None)
        self._report_failures()
        if self.keep is not None:
            try:
                if outcome.status == "queued":
                    save_failed(self.keep, self.names[space], self.name, outcome, datetime.fromtimestamp(self.clock()).astimezone())
                else:
                    forget_failed(self.keep, change)
            except OSError as error:
                self._problem(f"{label}: can't save or remove its failed replies in {self.keep}: {error.strerror}")

    def _take_retries(self) -> list[Key]:
        """The given-up changes to try again, no longer given up."""
        found = [key for key in self.retry() if self.given_up.pop(key, None) is not None]
        if found:
            self.wanted.update(found)
            self._report_failures()
        return found

    def _report_failures(self) -> None:
        self.report(given_up=len(self.given_up), failures=[self.failures[key] for key in self.given_up][-KEEP_FAILURES:])

    def _problem(self, message: str, key: Key | None = None) -> None:
        """Logs a problem, with the change it's about, once, until something else happens, so a model that stays down isn't logged each round."""
        self.about = key
        if message != self.said:
            self.said = message
            self._say(message)
        self.report(problem=message)

    def _solved(self) -> None:
        self.said = None
        self.report(problem=None)

    def _say(self, message: str) -> None:
        say(self.out, message)


def failing(outcome: Outcome) -> dict:
    """How many operations, skipped entries, and other parts of the last answer had problems. It never holds their text."""
    problems = outcome.submissions[-1]["problems"] if outcome.submissions else []
    skips = {match.group() for problem in problems if (match := re.match(r"skipped\[\d+\]", problem.get("field") or ""))}
    operations = {problem["index"] for problem in problems if problem.get("index") is not None}
    other = sum(1 for problem in problems if problem.get("index") is None and not re.match(r"skipped\[\d+\]", problem.get("field") or ""))
    return {"operations": len(operations), "skipped": len(skips), "other": other}


def save_failed(folder: Path, space: str, name: str, outcome: Outcome, when: datetime) -> None:
    """Writes a failed run to folder/CHANGE.json for a person to read: every reply, by part, and each
    submission's problems. Replies can quote the source, secrets included, so the file is readable only by this user
    and never logged. Only the newest KEEP_FAILED files are kept."""
    if not CHANGE_ID.fullmatch(outcome.change):
        return
    record = {
        "space": space,
        "change": outcome.change,
        "model": name,
        "finished": when.isoformat(timespec="seconds"),
        "tries": outcome.tries,
        "seconds": round(outcome.seconds, 1),
        "detail": outcome.detail,
        "replies": outcome.replies,
        "submissions": outcome.submissions,
    }
    temporary = folder / f".{outcome.change}.tmp"
    descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        json.dump(record, handle, indent=1, ensure_ascii=False)
    os.replace(temporary, folder / f"{outcome.change}.json")
    saved = sorted(folder.glob("c*.json"), key=lambda path: (path.stat().st_mtime, path.name), reverse=True)
    for path in saved[KEEP_FAILED:]:
        path.unlink(missing_ok=True)


def forget_failed(folder: Path, change: str) -> None:
    """Removes a change's saved failure once it distills."""
    if CHANGE_ID.fullmatch(change):
        (folder / f"{change}.json").unlink(missing_ok=True)
