"""Model backends for knowr process --model: each one turns the prompt into an answer across a process boundary,
an OpenAI-compatible chat API, a program, or a command-line tool that the host runner runs, so knowr knows no model
ecosystem.

The processing run loop uses only knowr's HTTP API: it gets a worksheet, sends the prompt, submits the answer, and on
problems sends them back and tries again, as many times as the service allows.
"""

import contextlib
import http.client
import json
import os
import re
import socket
import subprocess
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import IO, Any

from knowr import files
from knowr.client import ServiceError, Unreachable
from knowr.health import stamp
from knowr.operations import failures as kinds
from knowr.pages import KINDS, page_path
from knowr.worksheets import halve

FILE = "models.yaml"
RUNNER = "http://host.docker.internal:8766"
RUNNER_KEY = "runner.key"
BUILT_IN = "built-in"
"""The name of the search model in knowr's image, and of its adapter."""
SEARCH = ("embeddings", BUILT_IN)
"""The adapters of models that search. The rest process."""
CHECK_TIMEOUT = 10
MEMORY_TIMEOUT = 2
SAFETY_CALLS = 10
LOCAL_TRIES = 3
ERROR_LIMIT = 300
KEY_FILE_LIMIT = 4096


class ModelError(Exception):
    """A backend that can't be used or didn't answer."""


class NoAnswer(ModelError):
    """A backend took the request but didn't answer in time."""


class LimitReached(ModelError):
    """A backend has had its daily_limit of requests for today."""


class Replaced(Exception):
    """A change changed or closed while it was processed."""


@dataclass(frozen=True)
class Reply:
    text: str
    stopped: bool
    tokens: int | None


def load(data: Path) -> dict[str, dict]:
    """The backends named in models.yaml, by name."""
    path = data / FILE
    if not path.exists():
        raise ModelError(f"there's no {FILE} in the data folder; add one to name model backends (see docs/processing.md)")
    return load_file(path)


def load_file(path: Path) -> dict[str, dict]:
    """The backends named in a models file, by name, with defaults filled in. One that names a tool gets the runner's
    address and key file."""
    loaded = files.load_yaml(path, "models", path.name)
    entries, runner = loaded["models"], loaded.get("runner", {}).get("url", RUNNER)
    for name, entry in entries.items():
        if (name == BUILT_IN) != (entry["adapter"] == BUILT_IN):
            raise ModelError(f"{name} in {path.name}: only the model named {BUILT_IN} has the adapter {BUILT_IN}, and it has no other")
        if entry["adapter"] in SEARCH:
            entry.setdefault("cutoff", None)
            entry.setdefault("notes_cutoff", None)
        if entry["adapter"] == BUILT_IN:
            continue
        if entry["adapter"] == "embeddings":
            entry.setdefault("query_prefix", "")
            entry.setdefault("passage_prefix", "")
            entry.setdefault("timeout", 30)
        entry.setdefault("max_tokens", 16384)
        entry.setdefault("timeout", 900 if on_runner(entry) else 600)
        entry.setdefault("daily_limit", None)
        if entry["adapter"] in ("openai", "embeddings"):
            entry.setdefault("api_key_env", None)
            entry.setdefault("api_key_file", None)
            entry.setdefault("settings", {})
            if entry["api_key_env"] and entry["api_key_file"]:
                raise ModelError(f"{name} in {path.name}: set api_key_env or api_key_file, not both")
            if entry["api_key_file"]:
                entry["api_key_file"] = str(path.parent / entry["api_key_file"])
        elif on_runner(entry):
            entry.update(url=runner.rstrip("/") + "/v1", api_key_env=None, api_key_file=str(path.parent / RUNNER_KEY), settings={})
    return entries


def on_runner(entry: dict) -> bool:
    """Whether the host runner answers for this backend: its adapter names a tool."""
    return entry["adapter"] not in ("openai", "command", *SEARCH)


def prompt(guide: str, schema: dict, worksheet: dict, note: str | None = None) -> list[dict]:
    """The same prompt for every model: the guide, then the operations schema, then the worksheet, and for one part
    of a worksheet, a note that says which."""
    system = (
        guide.rstrip("\n")
        + "\n\nAnswer with one JSON object: an operations document that follows this JSON Schema. Copy the worksheet's ID into "
        "it. Write nothing outside the JSON object.\n\n"
        + json.dumps(schema, separators=(",", ":"))
    )
    user = "The worksheet:\n\n" + json.dumps(worksheet, indent=1, ensure_ascii=False) + (f"\n\n{note}" if note else "")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def work_lines(worksheet: dict, part: list[dict] | None) -> list[tuple[str, int, str]]:
    """The lines a part asks for operations on, as (source, line number, text); for None, the whole worksheet's:
    each source's changed lines where it has them, or all its lines."""
    wanted = None if part is None else {(span["source"], line) for span in part for line in range(span["from"], span["to"] + 1)}
    work = []
    for entry in worksheet["sources"]:
        changed = {line for start, end in entry["changed"] for line in range(start, end + 1)} if "changed" in entry else None
        for shown in entry["text"].split("\n")[:-1]:
            number, text = shown.split(": ", 1) if ": " in shown else (shown.rstrip(":"), "")
            line = int(number)
            if (wanted is None and (changed is None or line in changed)) or (wanted is not None and (entry["ref"], line) in wanted):
                work.append((entry["ref"], line, text))
    return work


def part_view(worksheet: dict, parts: list[list[dict]], number: int, earlier: list[dict]) -> tuple[dict, str]:
    """One part of a split worksheet, as the model sees it: the sources with only the part's lines, and the pages
    that earlier parts' answers create; and the note that says which part it is."""
    wanted: dict[str, set[int]] = {}
    for span in parts[number]:
        wanted.setdefault(span["source"], set()).update(range(span["from"], span["to"] + 1))
    sources = []
    for entry in worksheet["sources"]:
        lines = wanted.get(entry["ref"])
        if lines is None:
            continue
        text = "".join(f"{line}\n" for line in entry["text"].split("\n")[:-1] if int(line.split(":", 1)[0]) in lines)
        shown = {**entry, "text": text}
        if "changed" in entry:
            changed = sorted(line for start, end in entry["changed"] for line in range(start, end + 1) if line in lines)
            shown["changed"] = []
            for line in changed:
                if shown["changed"] and shown["changed"][-1][1] == line - 1:
                    shown["changed"][-1][1] = line
                else:
                    shown["changed"].append([line, line])
        sources.append(shown)
    pages = list(worksheet["pages"])
    for answer in earlier:
        for operation in answer["operations"]:
            if isinstance(operation, dict) and operation.get("op") == "create_page" and isinstance(operation.get("page"), str):
                fields = {"kind": operation.get("kind"), "title": operation.get("title"), "sections": operation.get("sections") or []}
                path = page_path(operation["page"], operation["kind"]) if operation.get("kind") in KINDS else operation["page"]
                pages.append({"path": path, **fields})
    view = {key: value for key, value in worksheet.items() if key != "parts"} | {"sources": sources, "pages": pages}
    spans = ", ".join(f"{span['source']} lines {span['from']} to {span['to']}" for span in parts[number])
    note = (
        f"This worksheet is long, so it's split into {len(parts)} parts, each asked for on its own. This is part {number + 1}: "
        f"{spans}. The sources show only those lines. Write operations and skips for them only; the other parts cover the rest."
    )
    if number:
        note += " The pages include those that earlier parts create: add claims to them rather than creating them again."
    return view, note


def backend(name: str, entry: dict) -> Callable[[list[dict]], Reply]:
    if entry["adapter"] == "command":
        return lambda messages: _command(name, entry, messages)
    return lambda messages: _openai(name, entry, messages)


def check(name: str, entry: dict) -> None:
    """Raises ModelError if a backend's key can't be read, or if it needs the runner and that isn't running or doesn't
    allow its adapter and model. A runner that's busy with another request passes."""
    if entry["adapter"] == "command":
        return
    if not on_runner(entry):
        key(name, entry)
        return
    with contextlib.suppress(NoAnswer):
        post(name, entry, "/check", {"adapter": entry["adapter"], "model": entry["model"]}, CHECK_TIMEOUT)


def memory(entry: dict) -> dict | None:
    """The bytes Ollama uses for a backend's model, in all and on the GPU: 0 when it isn't loaded, and None when Ollama
    doesn't answer. Raises ModelError if the server isn't Ollama."""
    url = urllib.parse.urlsplit(entry["url"])
    try:
        with urllib.request.urlopen(f"{url.scheme}://{url.netloc}/api/ps", timeout=MEMORY_TIMEOUT) as response:
            loaded = [item for item in json.loads(response.read())["models"] if item["model"] in (entry["model"], f"{entry['model']}:latest")]
        return {"memory": sum(int(item["size"]) for item in loaded), "gpu": sum(int(item.get("size_vram") or 0) for item in loaded)}
    except urllib.error.HTTPError as error:
        if error.code >= 500:
            return None
        raise ModelError(f"{entry['url']} isn't Ollama") from None
    except OSError:
        return None
    except (ValueError, KeyError, TypeError, http.client.HTTPException):
        raise ModelError(f"{entry['url']} isn't Ollama") from None


def key(name: str, entry: dict) -> str | None:
    """The API key from the environment variable or the file the entry names, or None. Errors never show the key."""
    if entry["api_key_env"]:
        held = os.environ.get(entry["api_key_env"])
        if not held:
            raise ModelError(f"{name}: the environment variable {entry['api_key_env']} isn't set")
        return held
    if not entry["api_key_file"]:
        return None
    path = entry["api_key_file"]
    try:
        with open(path, "rb") as handle:
            data = handle.read(KEY_FILE_LIMIT + 1)
    except OSError as error:
        raise ModelError(f"{name}: can't read the key file {path}: {error.strerror}") from None
    held = data.decode("utf-8", "replace").strip()
    if len(data) > KEY_FILE_LIMIT or not re.fullmatch(r"[!-~]+", held):
        raise ModelError(f"{name}: the key file {path} must hold one key, on one line, of at most {KEY_FILE_LIMIT} bytes")
    return held


def _openai(name: str, entry: dict, messages: list[dict]) -> Reply:
    body = {"model": entry["model"], "max_tokens": entry["max_tokens"], "response_format": {"type": "json_object"}, **entry["settings"]}
    body["messages"] = messages
    if on_runner(entry):
        body["adapter"] = entry["adapter"]
    answer = post(name, entry, "/chat/completions", body, entry["timeout"])
    try:
        choice = answer["choices"][0]
        text = choice["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise ModelError(f"{name}: {entry['url']} answered without a message") from None
    usage = answer.get("usage") or {}
    return Reply(text, choice.get("finish_reason") == "length", usage.get("completion_tokens"))


def post(name: str, entry: dict, route: str, body: dict, timeout: int) -> Any:
    """The JSON answer to a POST to one of the backend's routes, with its key."""
    headers = {"Content-Type": "application/json"}
    held = key(name, entry)
    if held:
        headers["Authorization"] = f"Bearer {held}"
    request = urllib.request.Request(entry["url"].rstrip("/") + route, data=json.dumps(body).encode(), headers=headers, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = " ".join(error.read().decode("utf-8", "replace").split())[:ERROR_LIMIT]
        raise ModelError(f"{name}: {entry['url']} answered {error.code}: {detail}") from None
    except TimeoutError:
        raise NoAnswer(f"{name}: no answer from {entry['url']} within {timeout} seconds") from None
    except (urllib.error.URLError, OSError) as error:
        reason = getattr(error, "reason", error)
        hint = ""
        if isinstance(reason, socket.gaierror) and urllib.parse.urlsplit(entry["url"]).hostname == "host.docker.internal":
            hint = "; start the container with --add-host=host.docker.internal:host-gateway to reach this computer"
        elif on_runner(entry):
            hint = "; start the runner with scripts/knowr-runner"
        raise ModelError(f"{name}: can't reach {entry['url']}: {reason}{hint}") from None
    except ValueError:
        raise ModelError(f"{name}: {entry['url']} didn't answer with JSON") from None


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
    change: str
    status: str
    tries: int
    operations: int
    seconds: float
    detail: str
    replies: list[dict] = field(default_factory=list)
    submissions: list[dict] = field(default_factory=list)
    failed: dict[str, int] = field(default_factory=dict)
    """How many problems of each kind the failed tries had, together."""


def process(
    client, space: str, name: str, entry: dict, change: str, guide: str, schema: dict, before_call: Callable[[], None] | None = None
) -> Outcome:
    """Processes an unprocessed change with a backend. A backend whose answers keep failing leaves the change unprocessed.

    Each retry sends the prompt with only the last answer and what was wrong with it, so the conversation doesn't
    grow past the model's context on a large worksheet, and asks for only the fixes, which are worked into the last
    answer, so a long answer isn't written again for a few problems. A worksheet split into parts is asked for a part
    at a time, and the answers are joined into one submission; a retry goes to each part with problems, with that
    part's answer and its problems. An answer that stops at the output limit has its lines split in two, each asked
    for on its own, until a part is a single line. When a part's fixes stay unusable, its last answer is submitted
    again as it was, so the last try can still keep what passes. The outcome carries every reply and each submission's problems.
    before_call runs before each request to the backend, and may raise to stop."""
    sheet = client.post("s", space, "process", body={"change": change})
    parts: list[list[dict] | None] = list(sheet.get("parts") or [None])
    asking = _Asking(backend(name, entry), entry, before_call, SAFETY_CALLS * len(parts), whole=len(parts) > 1)
    agent = name if entry["adapter"] == "command" else f"{name} ({entry['model']})"
    started = time.monotonic()
    submitted: list[dict] = []
    failed: dict[str, int] = {}

    def outcome(status: str, tries: int, kept: int, detail: str) -> Outcome:
        return Outcome(change, status, tries, kept, time.monotonic() - started, detail, asking.replies, submitted, failed)

    bases: list[list[dict]] = []
    answers: list[dict] = []
    shown: list[str] = []
    while len(answers) < len(parts):
        number = len(answers)
        base = prompt(guide, schema, sheet) if parts == [None] else prompt(guide, schema, *part_view(sheet, parts, number, answers))
        halves = halve(work_lines(sheet, parts[number]))
        answer, text = asking.ask(number, base, None, split=bool(halves))
        if answer is None and asking.capped:
            parts[number : number + 1] = halves
            asking.split(number)
            continue
        if answer is None:
            return outcome("unprocessed", 0, 0, text or "no answer")
        bases.append(base)
        answers.append(answer)
        shown.append(text)
    tries = 0
    while True:
        submission = dict(answers[0]) if len(parts) == 1 else _join(answers)
        submission.setdefault("operations", None)
        submission["schema"] = "knowr.operations/0"
        submission["worksheet"] = sheet["worksheet"]
        tries += 1
        result = client.post("s", space, "process", body={**submission, "agent": agent})
        operations = submission.get("operations")
        submitted.append({"operations": len(operations) if isinstance(operations, list) else None, "problems": result.get("problems") or []})
        status = result.get("status") if isinstance(result, dict) else None
        failed = result.get("failed") or {}
        if status not in ("invalid", "waiting", "applied"):
            return outcome("unprocessed", tries, 0, f"knowr didn't take the answer as a submission (status {status!r})")
        if status != "invalid":
            kept = len(operations if isinstance(operations, list) else []) - len(result.get("dropped") or [])
            return outcome(status, tries, kept, result.get("approvals") or "")
        last = "; ".join(_problem_line(item) for item in result.get("problems", [])[:3])
        if result.get("tries_left", 0) <= 0:
            return outcome("unprocessed", tries, 0, last)
        grouped = {0: result.get("problems", [])} if len(parts) == 1 else _by_part(result.get("problems", []), answers, parts)
        for number, problems in grouped.items():
            feedback = "knowr checked that answer and found these problems:\n" + json.dumps(problems, indent=1, ensure_ascii=False)
            feedback += "\n" + FIXES
            if any(LINES.fullmatch(problem.get("field") or "") for problem in problems):
                feedback += " " + ADDITIONS
            if result.get("tries_left") == 1:
                feedback += " This is the last try: operations that still have problems are left out, and the rest is kept."
            messages = [*bases[number], {"role": "assistant", "content": shown[number]}, {"role": "user", "content": feedback}]
            answer, text = asking.ask(number, messages, answers[number])
            if answer is not None:
                answers[number], shown[number] = answer, text


class _Asking:
    """Asks a backend for usable answers: JSON objects, with fixes worked into the answer they fix. An unusable answer
    is sent back with why, up to LOCAL_TRIES for each part, and the requests stop at a safety limit. For a part of a
    split worksheet (whole), an answer also needs an operations list, since the parts' lists are joined."""

    def __init__(self, complete: Callable[[list[dict]], Reply], entry: dict, before_call: Callable[[], None] | None, calls: int, whole: bool):
        self.complete = complete
        self.entry = entry
        self.before_call = before_call
        self.calls_left = calls
        self.whole = whole
        self.unusable: dict[int, int] = {}
        self.replies: list[dict] = []
        self.capped = False

    def split(self, part: int) -> None:
        """Makes room for a part split in two: its unusable answers start over, and the halves get their requests."""
        self.unusable.pop(part, None)
        self.calls_left += SAFETY_CALLS
        self.whole = True

    def ask(self, part: int, messages: list[dict], current: dict | None, split: bool = False) -> tuple[dict | None, str]:
        """An answer without its schema and worksheet fields, and its text to show in a retry; or None and why the
        last answer was unusable, empty when the requests ran out first. With split, an answer that stops at the
        output limit returns None at once and sets capped, so the part can be split instead of asked again."""
        start = messages
        problem = ""
        self.capped = False
        while self.calls_left > 0:
            self.calls_left -= 1
            if self.before_call is not None:
                self.before_call()
            reply = self.complete(messages)
            self.replies.append({"part": part, "stopped": reply.stopped, "tokens": reply.tokens, "text": reply.text})
            answer, problem = _parse(reply, self.entry)
            if answer is None and split and reply.stopped:
                self.capped = True
                return None, problem
            shown = reply.text
            if answer is not None and current is not None and "operations" not in answer:
                answer, problem = _combine(current, answer)
                shown = json.dumps(answer, ensure_ascii=False) if answer is not None else reply.text
            if answer is not None and self.whole:
                problem = _shape(answer)
                answer = None if problem else answer
            if answer is None:
                self.unusable[part] = self.unusable.get(part, 0) + 1
                if self.unusable[part] >= LOCAL_TRIES:
                    return None, problem
                again = f"{problem} Answer again with only the JSON object."
                messages = [*(start if current is None else messages), {"role": "assistant", "content": reply.text}, {"role": "user", "content": again}]
                continue
            return {key: value for key, value in answer.items() if key not in ("schema", "worksheet")}, shown
        return None, problem


def _shape(answer: dict) -> str:
    if not isinstance(answer.get("operations"), list):
        return 'That answer had no "operations" list.'
    if not isinstance(answer.get("skipped", []), list):
        return 'That answer\'s "skipped" wasn\'t a list.'
    return ""


def _join(answers: list[dict]) -> dict:
    """One submission from the parts' answers: the first summary given, and every part's operations and skips."""
    summaries = [answer["summary"] for answer in answers if isinstance(answer.get("summary"), str) and answer["summary"].strip()]
    listed = [answer.get("operations") for answer in answers]
    skipped = [answer.get("skipped", []) for answer in answers]
    return {
        "summary": summaries[0] if summaries else "",
        "operations": [operation for part in listed for operation in part] if all(isinstance(part, list) for part in listed) else None,
        "skipped": [entry for part in skipped for entry in part] if all(isinstance(part, list) for part in skipped) else None,
    }


LINES = re.compile(r"(s\d+)#L(\d+)-(\d+)")


def _by_part(problems: list[dict], answers: list[dict], parts: list[list[dict]]) -> dict[int, list[dict]]:
    """A joined submission's problems by the part whose answer has them, numbered as in that answer. Missed lines go to
    the parts they're in. A problem with the whole submission goes to the first part, and too many operations to the
    part with the most."""
    grouped: dict[int, list[dict]] = {}
    for problem in problems:
        lines = LINES.fullmatch(problem.get("field") or "")
        if lines:
            ref, first, last = lines.group(1), int(lines.group(2)), int(lines.group(3))
            for number, part in enumerate(parts):
                for span in part:
                    start, end = max(first, span["from"]), min(last, span["to"])
                    if span["source"] == ref and start <= end:
                        grouped.setdefault(number, []).append({**problem, "field": f"{ref}#L{start}-{end}"})
            continue
        number, local = 0, dict(problem)
        index, field = problem.get("index"), problem.get("field") or ""
        skip = re.match(r"skipped\[(\d+)\]", field)
        if isinstance(index, int):
            number, local["index"] = _locate(index, [_size(answer, "operations") for answer in answers])
        elif skip:
            number, position = _locate(int(skip.group(1)), [_size(answer, "skipped") for answer in answers])
            local["field"] = f"skipped[{position}]{field[skip.end():]}"
        elif field in ("operations", "skipped"):
            broken = [part for part, answer in enumerate(answers) if not isinstance(answer.get(field, []), list)]
            number = broken[0] if broken else max(range(len(answers)), key=lambda part: _size(answers[part], field))
        grouped.setdefault(number, []).append(local)
    return grouped


def _size(answer: dict, key: str) -> int:
    """How many entries an answer's list has, or 0 when it isn't a list."""
    value = answer.get(key)
    return len(value) if isinstance(value, list) else 0


def _locate(position: int, sizes: list[int]) -> tuple[int, int]:
    """Which list a position in the joined lists falls in, and its position there."""
    for number, size in enumerate(sizes):
        if position < size:
            return number, position
        position -= size
    return len(sizes) - 1, position + sizes[-1]


FIXES = (
    'Answer with only the fixes, as a JSON object like {"fixes": [{"index": 3, "operation": {...}}]}: for each operation '
    "with a problem, its index and the whole corrected operation, or null as the operation to leave it out when no line "
    'of the source supports it. Operations you don\'t list stay as they are. Add "summary" or "skipped" only to replace them.'
)
ADDITIONS = (
    "A field like s1#L23-24 names lines you neither cited nor skipped. Handle each fact in them now: put new operations in "
    '"add" and lines to skip in "skip", beside "fixes", like {"fixes": [], "add": [{"op": "add_claim", ...}], "skip": '
    '[{"source": "s1", "from": 24, "to": 24, "reason": "not_durable", "note": null}]}. If an operation already says what a '
    "line says, fix that operation to cite the line too."
)


def _combine(current: dict, answer: dict) -> tuple[dict | None, str]:
    """The last answer with an answer's fixes applied, or None and what's wrong with the fixes. A fix for an
    operation the last answer doesn't have is left out, since there's nothing for it to change. A summary or skipped
    list given as an entry in fixes counts as if it were beside them. Operations in add and entries in skip go after
    the last answer's own."""
    more = {key: answer.get(key) or [] for key in ("add", "skip")}
    for key, entries in more.items():
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            return None, f'"{key}" needs a list of {"operations" if key == "add" else "lines to skip"}.'
    fixes = answer.get("fixes", [] if any(more.values()) else None)
    if not isinstance(fixes, list):
        return None, 'That answer had neither "operations" nor a "fixes" list.'
    operations = list(current.get("operations") or [])
    replaced: dict[int, dict | None] = {}
    whole = {key: answer[key] for key in ("summary", "skipped") if key in answer}
    for number, fix in enumerate(fixes):
        if isinstance(fix, dict) and fix.get("index") is None and fix.get("operation") is None and ("summary" in fix or "skipped" in fix):
            whole = {**{key: fix[key] for key in ("summary", "skipped") if key in fix}, **whole}
            continue
        index = fix.get("index") if isinstance(fix, dict) else None
        if not isinstance(index, int) or isinstance(index, bool):
            return None, f"fixes[{number}] needs the index of an operation in the last answer, 0 to {len(operations) - 1}."
        if "operation" not in fix or not (fix["operation"] is None or isinstance(fix["operation"], dict)):
            return None, f"fixes[{number}] needs an operation: the whole corrected operation, or null to leave it out."
        if 0 <= index < len(operations):
            replaced[index] = fix["operation"]
    combined = {**current, "operations": [replaced.get(index, operation) for index, operation in enumerate(operations)]}
    combined["operations"] = [operation for operation in combined["operations"] if operation is not None] + more["add"]
    combined |= whole
    if more["skip"]:
        combined["skipped"] = [*(combined.get("skipped") or []), *({"note": None, **entry} for entry in more["skip"])]
    return combined, ""


def _parse(reply: Reply, entry: dict) -> tuple[dict | None, str]:
    if reply.stopped:
        return None, f"That answer stopped at the output limit ({entry['max_tokens']} tokens) before it was complete. Answer again covering the same source, but more tersely: shorter claim text and notes, and no keywords or sections you don't need."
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


# Watching for unprocessed changes

STALE_EXIT = 75
KEEP_FAILED = 20
KEEP_RUNS = 20
KEEP_FAILURES = 50
REPLACED = "{}: changed or closed while it was processed, so this run stopped"
CHANGE_ID = re.compile(r"c[0-9a-hjkmnp-tv-z]{8}")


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
    keep: Path | None = None,
    spaces: Callable[[], list[str]] | None = None,
    report: Callable[..., None] | None = None,
    paused: Callable[[], bool] = lambda: False,
    restart: Callable[[], bool] = lambda: False,
    ready: Callable[[], str | None] = lambda: None,
    locked: Sequence[str] = (),
    again: Callable[[], set[tuple[str, str]]] = set,
    pace: Callable[[], float | None] = lambda: None,
) -> int:
    """Processes each unprocessed change in turn with a backend, every interval, until stop is set. When pace() gives a
    number of seconds, that's the interval from then on. With spaces, each
    round covers every space it lists, and a change is named with its space.

    A change whose tries run out isn't tried again until it changes, or until again() names its space and ID, which
    puts it first. That's kept in memory, so after a restart it gets one more go. A backend that fails ends the
    round, and the change it failed on goes last in the next, so one that always fails can't hold up the rest. With daily_limit, the backend gets at most that many requests a
    day, by the local date, counted from when the watcher started. With keep, each failed run's replies and
    problems are saved there for a person to read (see save_failed), and removed once the change processes.
    report is told what the Health page shows, as it changes, with the models in locked, whose keys it doesn't have.
    Until ready() finds no problem, it processes nothing and asks again each round.

    While paused() says so, it processes nothing; it asks before each change. Before each request, it checks that the
    change hasn't changed or closed since it was listed, and leaves it when it has.

    Returns STALE_EXIT once changed() says models.yaml changed, or restart() says to, so Docker starts the watcher
    again, and 0 once stop is set. Each comes after the change in progress.
    """
    stop = threading.Event() if stop is None else stop
    sleep = stop.wait if sleep is None else sleep
    limit = entry.get("daily_limit")
    tell = report or (lambda **values: None)
    totals = {"applied": 0, "waiting": 0, "unprocessed": 0, "seconds": 0.0, "tokens": 0, "failed": {}}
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
    unready: str | None = ""

    def problem(message: str) -> None:
        """Logs a problem once, until something else happens, so a backend that stays down isn't logged each round."""
        nonlocal said
        if message != said:
            said = message
            _say(out, message)
        tell(problem=message)

    def replaced() -> bool:
        """Whether the change in progress has changed or closed since it was listed. When knowr can't say, it hasn't."""
        try:
            listing = client.get("admin", "s", current, "changes")["changes"]
        except (Unreachable, ServiceError):
            return False
        return not any((item["change"], item["head"], item["status"]) == (change, heads[key], "unprocessed") for item in listing)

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
    where = "every space" if spaces is not None else f"space {space}"
    _say(out, f"processing unprocessed changes in {where} with {name} every {interval:g}s" + (f", at most {limit} requests a day" if limit else ""))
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
        try:
            names = spaces() if spaces is not None else [space]
            for current in names:
                listing = client.get("admin", "s", current, "changes")["changes"]
                heads |= {(current, item["change"]): item["head"] for item in listing if item["status"] == "unprocessed"}
        except (Unreachable, ServiceError) as error:
            problem(f"can't list the changes: {error}")
            queue: deque[tuple[str, str]] = deque()
        else:
            if said is not None and said.startswith("can't list"):
                said = None
                tell(problem=None)
            given_up = {key: head for key, head in given_up.items() if heads.get(key) == head}
            failures = {key: failures[key] for key in given_up}
            take_again()
            failed &= set(heads)
            wanted &= set(heads)
            queue = deque(sorted((key for key in heads if key not in given_up), key=lambda key: (key not in wanted, key in failed)))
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
            label = f"{current}/{change}" if spaces is not None else change
            wanted.discard(key)
            try:
                if guide is None:
                    guide, schema = client.get("schema", "instructions")["text"], client.get("schema", "operations")
                working = {"space": current, "change": change, "since": stamp(), "requests": 0}
                tell(working=dict(working))
                outcome = process(client, current, name, entry, change, guide, schema, before_call=spend)
            except LimitReached as error:
                problem(str(error))
                break
            except Replaced:
                _say(out, REPLACED.format(label))
                continue
            except (ModelError, Unreachable) as error:
                failed.add(key)
                problem(f"{label}: still unprocessed: {error}")
                break
            except ServiceError as error:
                if replaced():
                    _say(out, REPLACED.format(label))
                    continue
                failed.add(key)
                problem(f"{label}: still unprocessed: {error}")
                continue
            except Exception as error:
                failed.add(key)
                out.write(traceback.format_exc())
                problem(f"{label}: still unprocessed after an unexpected error, {type(error).__name__}: {error}; the watcher goes on")
                continue
            finally:
                working = None
                tell(working=None)
            said = None
            failed.discard(key)
            tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}" + (f" ({kinds(outcome.failed)})" if outcome.failed else "")
            if outcome.status == "unprocessed":
                given_up[key] = heads[key]
                failures[key] = {"space": current, "change": change, "when": stamp(), "tries": outcome.tries, **failing(outcome)}
                _say(out, f"{label}: still unprocessed after {tries} by {name}, {outcome.seconds:.1f}s; it waits until it changes: {outcome.detail}")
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
                    if outcome.status == "unprocessed":
                        save_failed(keep, current, name, outcome, datetime.fromtimestamp(clock()).astimezone())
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
    """Removes a change's saved failure once it processes."""
    if CHANGE_ID.fullmatch(change):
        (folder / f"{change}.json").unlink(missing_ok=True)


def _say(out: IO[str], message: str) -> None:
    print(f"{datetime.now().astimezone().replace(microsecond=0).isoformat()} {message}", file=out, flush=True)
