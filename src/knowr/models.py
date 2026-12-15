"""Model backends for knowr digest --model: each one turns the prompt into an answer across a process boundary,
an OpenAI-compatible chat API or a program, so knowr knows no model ecosystem.

The digest loop uses only knowr's HTTP API: it gets a worksheet, sends the prompt, submits the answer, and on
problems sends them back and tries again, as many times as the service allows.
"""

import json
import os
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from knowr import files
from knowr.client import ServiceError, Unreachable

FILE = "models.yaml"
SAFETY_CALLS = 10
LOCAL_TRIES = 3
ERROR_LIMIT = 300
KEY_FILE_LIMIT = 4096


class ModelError(Exception):
    """A backend that can't be used or didn't answer."""


class LimitReached(ModelError):
    """A backend has had its daily_limit of requests for today."""


@dataclass(frozen=True)
class Reply:
    text: str
    stopped: bool
    tokens: int | None


def load(data: Path) -> dict[str, dict]:
    """The backends named in models.yaml, by name."""
    path = data / FILE
    if not path.exists():
        raise ModelError(f"there's no {FILE} in the data folder; add one to name model backends (see the README)")
    return load_file(path)


def load_file(path: Path) -> dict[str, dict]:
    """The backends named in a models file, by name, with defaults filled in."""
    entries = files.load_yaml(path, "models", path.name)["models"]
    for name, entry in entries.items():
        entry.setdefault("max_tokens", 16384)
        entry.setdefault("timeout", 600)
        entry.setdefault("daily_limit", None)
        if entry["adapter"] == "openai":
            entry.setdefault("api_key_env", None)
            entry.setdefault("api_key_file", None)
            entry.setdefault("settings", {})
            if entry["api_key_env"] and entry["api_key_file"]:
                raise ModelError(f"{name} in {path.name}: set api_key_env or api_key_file, not both")
            if entry["api_key_file"]:
                entry["api_key_file"] = str(path.parent / entry["api_key_file"])
    return entries


def prompt(guide: str, schema: dict, worksheet: dict) -> list[dict]:
    """The same prompt for every model: the guide, then the operations schema, then the worksheet."""
    system = (
        guide.rstrip("\n")
        + "\n\nAnswer with one JSON object: an operations document that follows this JSON Schema. Copy the worksheet's ID into "
        "it. Write nothing outside the JSON object.\n\n"
        + json.dumps(schema, separators=(",", ":"))
    )
    return [{"role": "system", "content": system}, {"role": "user", "content": "The worksheet:\n\n" + json.dumps(worksheet, indent=1, ensure_ascii=False)}]


def backend(name: str, entry: dict) -> Callable[[list[dict]], Reply]:
    if entry["adapter"] == "openai":
        return lambda messages: _openai(name, entry, messages)
    return lambda messages: _command(name, entry, messages)


def _key(name: str, entry: dict) -> str | None:
    """The API key from the environment variable or the file the entry names, or None. Errors never show the key."""
    if entry["api_key_env"]:
        key = os.environ.get(entry["api_key_env"])
        if not key:
            raise ModelError(f"{name}: the environment variable {entry['api_key_env']} isn't set")
        return key
    if not entry["api_key_file"]:
        return None
    path = entry["api_key_file"]
    try:
        with open(path, "rb") as handle:
            data = handle.read(KEY_FILE_LIMIT + 1)
    except OSError as error:
        raise ModelError(f"{name}: can't read the key file {path}: {error.strerror}") from None
    key = data.decode("utf-8", "replace").strip()
    if len(data) > KEY_FILE_LIMIT or not re.fullmatch(r"[!-~]+", key):
        raise ModelError(f"{name}: the key file {path} must hold one key, on one line, of at most {KEY_FILE_LIMIT} bytes")
    return key


def _openai(name: str, entry: dict, messages: list[dict]) -> Reply:
    headers = {"Content-Type": "application/json"}
    key = _key(name, entry)
    if key:
        headers["Authorization"] = f"Bearer {key}"
    body = {"model": entry["model"], "max_tokens": entry["max_tokens"], "response_format": {"type": "json_object"}, **entry["settings"]}
    body["messages"] = messages
    request = urllib.request.Request(entry["url"].rstrip("/") + "/chat/completions", data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=entry["timeout"]) as response:
            answer = json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = " ".join(error.read().decode("utf-8", "replace").split())[:ERROR_LIMIT]
        raise ModelError(f"{name}: {entry['url']} answered {error.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError, OSError) as error:
        reason = getattr(error, "reason", error)
        raise ModelError(f"{name}: can't reach {entry['url']}: {reason}") from None
    except ValueError:
        raise ModelError(f"{name}: {entry['url']} didn't answer with JSON") from None
    try:
        choice = answer["choices"][0]
        text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise ModelError(f"{name}: {entry['url']} answered without a message") from None
    usage = answer.get("usage") or {}
    return Reply(text, choice.get("finish_reason") == "length", usage.get("completion_tokens"))


def _command(name: str, entry: dict, messages: list[dict]) -> Reply:
    payload = json.dumps({"messages": messages, "max_tokens": entry["max_tokens"]})
    try:
        result = subprocess.run(entry["command"], input=payload, capture_output=True, text=True, timeout=entry["timeout"])
    except FileNotFoundError:
        raise ModelError(f"{name}: can't run {entry['command'][0]}: not found") from None
    except PermissionError:
        raise ModelError(f"{name}: can't run {entry['command'][0]}: not executable") from None
    except subprocess.TimeoutExpired:
        raise ModelError(f"{name}: no answer within {entry['timeout']} seconds") from None
    if result.returncode != 0:
        last = (result.stderr.strip().splitlines() or [""])[-1][:ERROR_LIMIT]
        raise ModelError(f"{name}: the command exited with {result.returncode}" + (f": {last}" if last else ""))
    return Reply(result.stdout, False, None)


@dataclass
class Outcome:
    proposal: str
    status: str
    tries: int
    operations: int
    seconds: float
    detail: str


def digest(
    client, space: str, name: str, entry: dict, proposal: str, guide: str, schema: dict, before_call: Callable[[], None] | None = None
) -> Outcome:
    """Digests a pending proposal with a backend. A backend whose answers keep failing leaves the proposal pending.

    Each retry sends the prompt with only the last answer and what was wrong with it, so the conversation doesn't
    grow past the model's context on a large worksheet, and asks for only the fixes, which are merged into the last
    answer, so a long answer isn't written again for a few problems. before_call runs before each request to the
    backend, and may raise to stop."""
    sheet = client.post("s", space, "digest", body={"proposal": proposal})
    complete = backend(name, entry)
    base = prompt(guide, schema, sheet)
    messages = base
    agent = name if entry["adapter"] == "command" else f"{name} ({entry['model']})"
    started = time.monotonic()
    tries = unusable = calls = 0
    last = "no answer"
    current: dict | None = None
    while calls < SAFETY_CALLS:
        calls += 1
        if before_call is not None:
            before_call()
        reply = complete(messages)
        submission, problem = _parse(reply, entry)
        shown = reply.text
        if submission is not None and current is not None and "operations" not in submission:
            submission, problem = _merge(current, submission)
            shown = json.dumps(submission, ensure_ascii=False) if submission is not None else reply.text
        if submission is None:
            unusable += 1
            last = problem
            if unusable >= LOCAL_TRIES:
                break
            again = f"{problem} Answer again with only the JSON object."
            messages = [*(base if current is None else messages), {"role": "assistant", "content": reply.text}, {"role": "user", "content": again}]
            continue
        current = {key: value for key, value in submission.items() if key not in ("schema", "worksheet")}
        submission["schema"] = "knowr.operations/0"
        submission["worksheet"] = sheet["worksheet"]
        tries += 1
        result = client.post("s", space, "digest", body={**submission, "agent": agent})
        if result["status"] != "invalid":
            seconds = time.monotonic() - started
            kept = len(submission.get("operations") or []) - len(result.get("dropped") or [])
            return Outcome(proposal, result["status"], tries, kept, seconds, result["policy"])
        last = "; ".join(_problem_line(item) for item in result["problems"][:3])
        if result["tries_left"] <= 0:
            break
        feedback = "knowr checked that answer and found these problems:\n" + json.dumps(result["problems"], indent=1, ensure_ascii=False)
        feedback += "\n" + FIXES
        if result["tries_left"] == 1:
            feedback += " This is the last try: operations that still have problems are left out, and the rest is kept."
        messages = [*base, {"role": "assistant", "content": shown}, {"role": "user", "content": feedback}]
    return Outcome(proposal, "pending", tries, 0, time.monotonic() - started, last)


FIXES = (
    'Answer with only the fixes, as a JSON object like {"fixes": [{"index": 3, "operation": {...}}]}: for each operation '
    "with a problem, its index and the whole corrected operation, or null as the operation to leave it out when no line "
    'of the input supports it. Operations you don\'t list stay as they are. Add "summary" or "skipped" only to replace them.'
)


def _merge(current: dict, answer: dict) -> tuple[dict | None, str]:
    """The last answer with an answer's fixes applied, or None and what's wrong with the fixes."""
    fixes = answer.get("fixes")
    if not isinstance(fixes, list):
        return None, 'That answer had neither "operations" nor a "fixes" list.'
    operations = list(current.get("operations") or [])
    replaced: dict[int, dict | None] = {}
    for number, fix in enumerate(fixes):
        index = fix.get("index") if isinstance(fix, dict) else None
        if not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < len(operations):
            return None, f"fixes[{number}] needs the index of an operation in the last answer, 0 to {len(operations) - 1}."
        if "operation" not in fix or not (fix["operation"] is None or isinstance(fix["operation"], dict)):
            return None, f"fixes[{number}] needs an operation: the whole corrected operation, or null to leave it out."
        replaced[index] = fix["operation"]
    merged = {**current, "operations": [replaced.get(index, operation) for index, operation in enumerate(operations)]}
    merged["operations"] = [operation for operation in merged["operations"] if operation is not None]
    for key in ("summary", "skipped"):
        if key in answer:
            merged[key] = answer[key]
    return merged, ""


def _parse(reply: Reply, entry: dict) -> tuple[dict | None, str]:
    if reply.stopped:
        return None, f"That answer stopped at the output limit ({entry['max_tokens']} tokens) before it was complete. Answer again covering the same input, but more tersely: shorter claim text and notes, and no keywords or sections you don't need."
    text = reply.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    try:
        value: Any = json.loads(text)
    except json.JSONDecodeError as error:
        return None, f"That answer wasn't JSON ({error.msg} at line {error.lineno})."
    if not isinstance(value, dict):
        return None, "That answer was JSON but not an object."
    return value, ""


def _problem_line(problem: dict) -> str:
    where = f"operation {problem['index']}" if problem.get("index") is not None else "submission"
    return f"{where}, {problem['field'] or 'whole'}: {problem['message']}"


# Watching for pending proposals

STALE_EXIT = 75


def watch(
    client,
    space: str,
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
) -> int:
    """Digests each pending proposal in turn with a backend, every interval, until stop is set.

    A proposal whose tries run out isn't tried again until it changes. That's kept in memory, so after a restart it
    gets one more go. A backend that fails ends the round, and the proposal it failed on goes last in the next, so
    one that always fails can't hold up the rest. With daily_limit, the backend gets at most that many requests a
    day, by the local date, counted from when the watcher started.

    Returns STALE_EXIT once changed() says models.yaml changed, so Docker starts the watcher again with it, and 0
    once stop is set, after the proposal in progress.
    """
    stop = threading.Event() if stop is None else stop
    sleep = stop.wait if sleep is None else sleep
    limit = entry.get("daily_limit")
    given_up: dict[str, str] = {}
    failed: set[str] = set()
    day: date | None = None
    used = 0
    said: str | None = None

    def problem(message: str) -> None:
        """Logs a problem once, until something else happens, so a backend that stays down isn't logged each round."""
        nonlocal said
        if message != said:
            said = message
            _say(out, message)

    def spend() -> None:
        nonlocal used
        if limit is not None and used >= limit:
            raise LimitReached(f"{name} has had its {limit} requests for today; the rest wait until tomorrow")
        used += 1

    _say(out, f"digesting pending proposals in space {space} with {name} every {interval:g}s" + (f", at most {limit} requests a day" if limit else ""))
    cycle = 0
    while (cycles is None or cycle < cycles) and not stop.is_set():
        if changed():
            _say(out, f"{FILE} changed; stopping so Docker starts the watcher with it")
            return STALE_EXIT
        today = datetime.fromtimestamp(clock()).date()
        if today != day:
            day, used = today, 0
        try:
            listing = client.get("admin", "s", space, "proposals")["proposals"]
        except (Unreachable, ServiceError) as error:
            problem(f"can't list the proposals: {error}")
            listing = None
        heads: dict[str, str] = {}
        if listing is None:
            queue = []
        else:
            if said is not None and said.startswith("can't list"):
                said = None
            heads = {item["proposal"]: item["head"] for item in listing if item["status"] == "pending"}
            given_up = {proposal: head for proposal, head in given_up.items() if proposal in heads}
            failed &= set(heads)
            queue = sorted((proposal for proposal in heads if given_up.get(proposal) != heads[proposal]), key=lambda proposal: proposal in failed)
        guide: str | None = None
        schema: dict = {}
        for proposal in queue:
            if stop.is_set():
                break
            if limit is not None and used >= limit:
                problem(f"{name} has had its {limit} requests for today; the rest wait until tomorrow")
                break
            try:
                if guide is None:
                    guide, schema = client.get("schema", "instructions")["text"], client.get("schema", "operations")
                outcome = digest(client, space, name, entry, proposal, guide, schema, before_call=spend)
            except LimitReached as error:
                problem(str(error))
                break
            except (ModelError, Unreachable) as error:
                failed.add(proposal)
                problem(f"{proposal}: still pending: {error}")
                break
            except ServiceError as error:
                failed.add(proposal)
                problem(f"{proposal}: still pending: {error}")
                continue
            said = None
            failed.discard(proposal)
            tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}"
            if outcome.status == "pending":
                given_up[proposal] = heads[proposal]
                _say(out, f"{proposal}: still pending after {tries} by {name}, {outcome.seconds:.1f}s; it waits until it changes: {outcome.detail}")
            else:
                count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
                _say(out, f"{proposal}: {outcome.status} by {name} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}")
        cycle += 1
        if cycles is None or cycle < cycles:
            sleep(interval)
    if stop.is_set():
        _say(out, "stopping on request")
    return 0


def _say(out: IO[str], message: str) -> None:
    print(f"{datetime.now().astimezone().replace(microsecond=0).isoformat()} {message}", file=out, flush=True)
