"""knowr distill --watch: distills each queued change as it comes, within a daily limit, and keeps what failed for a person to read."""

import json
import os
import re
import threading
import time
import traceback
from collections import Counter, deque
from collections.abc import Callable, Collection, Mapping, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import IO

from knowr.answers import Outcome, distill
from knowr.changes import CHANGE_ID
from knowr.client import ServiceError, Unreachable
from knowr.health import stamp
from knowr.models import FILE, ModelError, key
from knowr.operations import failures as kinds


class LimitReached(ModelError):
    """A backend has had its daily_limit of requests for today."""


class Replaced(Exception):
    """A change changed or closed while it was distilled."""


STALE_EXIT = 75
KEEP_FAILED = 20
KEEP_RUNS = 20
KEEP_FAILURES = 50
UNPICKED = "no space is picked for this model, so it distills nothing"
REPLACED = "{}: changed or closed while it was distilled, so this run stopped"


def watch(
    client,
    space: str | None,
    name: str,
    entry: dict,
    out: IO[str],
    *,
    interval: float = 60.0,
    changed: Callable[[], bool] = lambda: False,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], object] | None = None,
    cycles: int | None = None,
    stop: threading.Event | None = None,
    keep: Path | None = None,
    space_name: str | None = None,
    spaces: Callable[[], Mapping[str, str]] | None = None,
    only: Callable[[], Collection[str]] | None = None,
    report: Callable[..., None] | None = None,
    paused: Callable[[], bool] = lambda: False,
    restart: Callable[[], bool] = lambda: False,
    ready: Callable[[], str | None] = lambda: None,
    locked: Sequence[str] = (),
    again: Callable[[], set[tuple[str, str]]] = set,
    pace: Callable[[], float | None] = lambda: None,
) -> int:
    """Distills each queued change in turn with a backend, every interval, until stop is set. When pace() gives a
    number of seconds, that's the interval from then on. space is a space's ID, or without one, spaces gives the name of
    each space by its ID, and each round covers them all. Then a change is named with its space. With only, for a hosted
    model, it leaves every space whose ID that doesn't give, and asks again before each change.

    A change whose tries run out isn't tried again until it changes, or until again() names its space and ID, which
    puts it first. That's kept in memory, so after a restart it gets one more go. A backend that fails ends the
    round, and the change it failed on goes last in the next, so one that always fails can't hold up the rest.
    With daily_limit, the backend gets at most that many requests a day, by the local date, counted from when the
    watcher started. With keep, each failed run's replies and
    problems are saved there for a person to read (see save_failed), and removed once the change distills.
    report is told what the Health page shows, as it changes, with the models in locked, whose keys it doesn't have.
    Until ready() finds no problem, it distills nothing and asks again each round.

    While paused() says so, it distills nothing; it asks before each change. Before each request, it checks that the
    change hasn't changed or closed since it was listed, and leaves it when it has.

    Returns STALE_EXIT once changed() says models.yaml changed, or restart() says to, so Docker starts the watcher
    again, and 0 once stop is set. Each comes after the change in progress.
    """
    stop = threading.Event() if stop is None else stop
    sleep = stop.wait if sleep is None else sleep
    limit = entry.get("daily_limit")
    tell = report or (lambda **values: None)
    totals = {"applied": 0, "waiting": 0, "queued": 0, "seconds": 0.0, "tokens": 0, "failed": {}}
    runs: list[dict] = []
    working: dict | None = None
    given_up: dict[tuple[str, str], str] = {}
    failures: dict[tuple[str, str], dict] = {}
    wanted: set[tuple[str, str]] = set()
    failed: set[tuple[str, str]] = set()
    day: date | None = None
    used = 0
    holding = False
    said: str | None = None
    about: tuple[str, str] | None = None
    unready: str | None = ""

    def problem(message: str, key: tuple[str, str] | None = None) -> None:
        """Logs a problem, with the change it's about, once, until something else happens, so a backend that stays down isn't logged each round."""
        nonlocal said, about
        about = key
        if message != said:
            said = message
            _say(out, message)
        tell(problem=message)

    def replaced() -> bool:
        """Whether the change in progress has changed or closed since it was listed. When knowr can't say, it hasn't."""
        try:
            listing = client.get("s", current, "queue")["changes"]
        except (Unreachable, ServiceError):
            return False
        return not any((item["change"], item["head"], item["status"]) == (change, heads[key], "queued") for item in listing)

    def spend() -> None:
        nonlocal used
        if replaced():
            raise Replaced
        if limit is not None and used >= limit:
            raise LimitReached(f"{name} has had its {limit} requests for today; the rest wait until tomorrow")
        used += 1
        if working is not None:
            working["requests"] += 1
            tell(working=dict(working), used=used)

    def tell_failures() -> None:
        tell(given_up=len(given_up), failures=[failures[key] for key in given_up][-KEEP_FAILURES:])

    def take_again() -> list[tuple[str, str]]:
        """The given-up changes to try again, no longer given up."""
        found = [key for key in again() if given_up.pop(key, None) is not None]
        if found:
            wanted.update(found)
            tell_failures()
        return found

    tell(name=name, model=entry.get("model") or entry["command"][0], interval=interval, limit=limit, space=None if spaces is not None else space, used=0, given_up=0, failures=[], totals=totals, runs=[], locked=list(locked))
    where = f"space {space_name or space}" if spaces is None else "every space" if only is None else "the spaces picked for it"
    _say(out, f"distilling queued changes in {where} with {name} every {interval:g}s" + (f", at most {limit} requests a day" if limit else ""))
    cycle = 0
    while (cycles is None or cycle < cycles) and not stop.is_set():
        if restart():
            _say(out, "told to restart; stopping so Docker starts the watcher again")
            return STALE_EXIT
        if changed():
            _say(out, f"{FILE} changed; stopping so Docker starts the watcher with it")
            return STALE_EXIT
        today = datetime.fromtimestamp(clock()).date()
        if today != day:
            day, used = today, 0
        heads: dict[tuple[str, str], str] = {}
        defrags: set[tuple[str, str]] = set()
        try:
            names = spaces() if spaces is not None else {space: space_name or space}
            if only is not None:
                picked = only()
                names = {each: called for each, called in names.items() if each in picked}
            for current in names:
                listing = client.get("s", current, "queue")["changes"]
                heads |= {(current, item["change"]): item["head"] for item in listing if item["status"] == "queued"}
                defrags |= {(current, item["change"]) for item in listing if item.get("origins") == ["told via defrag"]}
        except (Unreachable, ServiceError) as error:
            problem(f"can't list the changes: {error}")
            queue: deque[tuple[str, str]] = deque()
        else:
            if said is not None and (said.startswith("can't list") or (said == UNPICKED and names) or (about is not None and about not in heads)):
                said = None
                tell(problem=None)
            given_up = {key: head for key, head in given_up.items() if heads.get(key) == head}
            failures = {key: failures[key] for key in given_up}
            take_again()
            failed &= set(heads)
            wanted &= set(heads)
            if not names and only is not None:
                problem(UNPICKED)
            queue = deque(sorted((key for key in heads if key not in given_up), key=lambda key: (key not in wanted, key in failed, key in defrags)))
        tell(checked=stamp(), used=used)
        tell_failures()
        if unready is not None:
            before, unready = unready, ready()
            if unready is not None:
                problem(unready)
                queue.clear()
            elif before and said == before:
                said = None
                tell(problem=None)
        guide: str | None = None
        schema: dict = {}
        while queue:
            if stop.is_set() or restart():
                break
            queue.extendleft(take_again())
            if paused() != holding:
                holding = not holding
                _say(out, "paused" if holding else "resumed")
            if holding:
                break
            if limit is not None and used >= limit:
                problem(f"{name} has had its {limit} requests for today; the rest wait until tomorrow")
                break
            key = queue.popleft()
            current, change = key
            label = f"{names[current]}/{change}" if spaces is not None else change
            wanted.discard(key)
            try:
                if only is not None and current not in only():
                    continue
                if guide is None:
                    guide, schema = client.get("schema", "instructions")["text"], client.get("schema", "operations")
                working = {"space": current, "change": change, "since": stamp(), "requests": 0}
                tell(working=dict(working))
                outcome = distill(client, current, name, entry, change, guide, schema, before_call=spend)
            except LimitReached as error:
                problem(str(error))
                break
            except Replaced:
                _say(out, REPLACED.format(label))
                continue
            except (ModelError, Unreachable) as error:
                failed.add(key)
                problem(f"{label}: still queued: {error}", key)
                break
            except ServiceError as error:
                if replaced():
                    _say(out, REPLACED.format(label))
                    continue
                failed.add(key)
                problem(f"{label}: still queued: {error}", key)
                continue
            except Exception as error:
                failed.add(key)
                out.write(traceback.format_exc())
                problem(f"{label}: still queued after an unexpected error, {type(error).__name__}: {error}; the watcher goes on", key)
                continue
            finally:
                working = None
                tell(working=None)
            said = None
            failed.discard(key)
            tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}" + (f" ({kinds(outcome.failed)})" if outcome.failed else "")
            if outcome.status == "queued":
                given_up[key] = heads[key]
                failures[key] = {"space": current, "change": change, "when": stamp(), "tries": outcome.tries, **failing(outcome)}
                _say(out, f"{label}: still queued after {tries} by {name}, {outcome.seconds:.1f}s; it waits until it changes: {outcome.detail}")
            else:
                count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
                _say(out, f"{label}: {outcome.status} by {name} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}")
            tokens = sum(reply["tokens"] or 0 for reply in outcome.replies)
            totals = {**totals, outcome.status: totals[outcome.status] + 1, "seconds": totals["seconds"] + outcome.seconds, "tokens": totals["tokens"] + tokens, "failed": dict(Counter(totals["failed"]) + Counter(outcome.failed))}
            run = {"space": current, "change": change, "status": outcome.status, "when": stamp(), "tries": outcome.tries, "seconds": round(outcome.seconds, 1), "tokens": tokens, "failed": outcome.failed}
            runs = [run, *runs][:KEEP_RUNS]
            tell(totals=totals, runs=runs, problem=None)
            tell_failures()
            if keep is not None:
                try:
                    if outcome.status == "queued":
                        save_failed(keep, names[current], name, outcome, datetime.fromtimestamp(clock()).astimezone())
                    else:
                        forget_failed(keep, change)
                except OSError as error:
                    problem(f"{label}: can't save or remove its failed replies in {keep}: {error.strerror}")
        cycle += 1
        if cycles is None or cycle < cycles:
            if (every := pace()) and every != interval:
                interval = every
                _say(out, f"checking every {interval:g}s")
            tell(checked=stamp(), interval=interval)
            sleep(interval)
    if stop.is_set():
        _say(out, "stopping on request")
    return 0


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


def _say(out: IO[str], message: str) -> None:
    print(f"{datetime.now().astimezone().replace(microsecond=0).isoformat()} {message}", file=out, flush=True)
