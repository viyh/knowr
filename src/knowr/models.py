"""The models in models.yaml, and sending each a request: over HTTP to an OpenAI-compatible server or the runner, or to a command."""

import contextlib
import http.client
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from knowr import files

FILE = "models.yaml"
RUNNER = "http://host.docker.internal:8766"
RUNNER_KEY = "runner.key"
BUILT_IN = "built-in"
"""The name of the search model in knowr's image, and of its adapter."""
SEARCH = ("embeddings", BUILT_IN)
"""The adapters of models that search. The rest distill."""
CHECK_TIMEOUT = 10
MEMORY_TIMEOUT = 2
ERROR_LIMIT = 300
KEY_FILE_LIMIT = 4096


class ModelError(Exception):
    """A backend that can't be used or didn't answer."""


class NoAnswer(ModelError):
    """A backend took the request but didn't answer in time."""


@dataclass(frozen=True)
class Reply:
    text: str
    stopped: bool
    tokens: int | None


class Waited:
    """How many seconds this process has waited for models to answer, counting the answer it's waiting for now."""

    def __init__(self, clock: Callable[[], float] = time.monotonic):
        self.clock = clock
        self._state: tuple[float, float | None] = (0.0, None)

    @contextlib.contextmanager
    def waiting(self) -> Iterator[None]:
        before, started = self._state[0], self.clock()
        self._state = (before, started)
        try:
            yield
        finally:
            self._state = (before + self.clock() - started, None)

    def __call__(self) -> float:
        before, since = self._state
        return before if since is None else before + self.clock() - since


WAITED = Waited()


def load(data: Path) -> dict[str, dict]:
    """The backends named in models.yaml, by name."""
    path = data / FILE
    if not path.exists():
        raise ModelError(f"there's no {FILE} in the data folder; add one to name model backends (see docs/distill.md)")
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


def backend(name: str, entry: dict) -> Callable[[list[dict]], Reply]:
    ask = _command if entry["adapter"] == "command" else _openai

    def complete(messages: list[dict]) -> Reply:
        with WAITED.waiting():
            return ask(name, entry, messages)

    return complete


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
    """The bytes Ollama uses for a backend's model: in memory, how much of that is on the GPU, and on disk. The first two
    are 0 when it isn't loaded. None when Ollama doesn't answer. Raises ModelError if the server isn't Ollama."""
    url = urllib.parse.urlsplit(entry["url"])

    def listed(route: str) -> list[dict]:
        with urllib.request.urlopen(f"{url.scheme}://{url.netloc}/api/{route}", timeout=MEMORY_TIMEOUT) as response:
            return [item for item in json.loads(response.read())["models"] if item["model"] in (entry["model"], f"{entry['model']}:latest")]

    try:
        loaded = listed("ps")
        return {"memory": sum(int(item["size"]) for item in loaded), "gpu": sum(int(item.get("size_vram") or 0) for item in loaded), "disk": sum(int(item["size"]) for item in listed("tags"))}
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
    except http.client.HTTPException:
        raise ModelError(f"{name}: {entry['url']} stopped in the middle of its answer") from None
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
