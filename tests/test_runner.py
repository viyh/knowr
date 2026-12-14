"""The host runner (scripts/knowr-runner): config, key, route, commands, limits, and logs, with sh as the model."""

import json
import os
import select
import socket
import stat
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from knowr import models

RUNNER = Path(__file__).resolve().parents[1] / "scripts" / "knowr-runner"
BACKENDS = {
    "echo": ["sh", "-c", "cat"],
    "system": ["sh", "-c", 'printf "%s|" "$1"; cat', "sh", "{system}"],
    "where": ["sh", "-c", 'pwd; ls -A | wc -l | tr -d " "'],
    "failing": ["sh", "-c", "echo model crashed >&2; exit 3"],
    "slow": ["sh", "-c", "sleep 30"],
    "missing": ["/nonexistent/model"],
    "big": ["sh", "-c", "head -c 1000001 /dev/zero | tr '\\0' x"],
}


class Runner:
    def __init__(self, folder: Path, listen: str = "127.0.0.1:0", backends: dict | None = None, timeout: int = 2):
        self.folder = folder
        self.key_file = folder / "store" / "runner.key"
        self.key_file.parent.mkdir(exist_ok=True)
        self.config = folder / "runner.yaml"
        self.config.write_text(json.dumps({"version": 0, "listen": listen, "key_file": str(self.key_file), "timeout": timeout, "backends": {
            name: {"command": command} for name, command in (backends or BACKENDS).items()
        }}))  # fmt: skip
        self.lines: list[str] = []

    def start(self) -> "Runner":
        self.process = subprocess.Popen([sys.executable, str(RUNNER), "--config", str(self.config)], stderr=subprocess.PIPE, text=True)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            ready, _, _ = select.select([self.process.stderr], [], [], 0.5)
            if ready:
                line = self.process.stderr.readline()
                self.lines.append(line)
                if " listening on " in line:
                    self.url = "http://" + line.split(" listening on ")[1].split(" for ")[0]
                    threading.Thread(target=self._read, daemon=True).start()
                    self.key = self.key_file.read_text().strip()
                    return self
            if self.process.poll() is not None:
                break
        raise AssertionError("the runner didn't start: " + "".join(self.lines) + self.process.stderr.read())

    def _read(self) -> None:
        for line in self.process.stderr:
            self.lines.append(line)

    def stop(self) -> None:
        self.process.terminate()
        self.process.wait(10)

    def post(self, body: dict | bytes, key: str | None = None, path: str = "/v1/chat/completions") -> tuple[int, dict]:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers = {"Content-Type": "application/json", "Authorization": f"Bearer {self.key if key is None else key}"}
        request = urllib.request.Request(self.url + path, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, json.loads(response.read())
        except urllib.error.HTTPError as error:
            return error.code, json.loads(error.read())


@pytest.fixture
def runner(tmp_path):
    started = Runner(tmp_path).start()
    yield started
    started.stop()


def chat(model: str, *messages: tuple[str, str]) -> dict:
    return {"model": model, "messages": [{"role": role, "content": content} for role, content in messages], "max_tokens": 100}


def text(answer: dict) -> str:
    return answer["choices"][0]["message"]["content"]


def test_the_runner_makes_a_private_key_once(runner):
    assert stat.S_IMODE(runner.key_file.stat().st_mode) == 0o600 and len(runner.key) == 64
    runner.stop()
    again = Runner(runner.folder).start()
    try:
        assert again.key == runner.key
    finally:
        again.stop()


def test_requests_need_the_key(runner):
    for key in ("", "wrong", runner.key + "x"):
        assert runner.post(chat("echo", ("user", "hi")), key=key) == (401, {"error": {"message": "a wrong or missing key"}})
    assert runner.post(chat("echo", ("user", "hi")))[0] == 200


def test_only_the_chat_route_is_answered(runner):
    status, body = runner.post(chat("echo", ("user", "hi")), path="/v1/models")
    assert status == 404 and "only POST /v1/chat/completions" in body["error"]["message"]
    with pytest.raises(urllib.error.HTTPError) as caught:
        urllib.request.urlopen(runner.url + "/v1/chat/completions", timeout=5)
    assert caught.value.code == 404


def test_bad_requests_are_refused(runner):
    assert runner.post(chat("nothing", ("user", "hi"))) == (404, {"error": {"message": "no backend named 'nothing' in the runner's config"}})
    assert runner.post(b"not json")[0] == 400
    assert runner.post(b"[1]")[0] == 400
    for messages in ([], [{"role": "tool", "content": "x"}], [{"role": "user", "content": 3}]):
        assert runner.post({"model": "echo", "messages": messages})[0] == 400
    host, port = runner.url.removeprefix("http://").rsplit(":", 1)
    with socket.create_connection((host, int(port)), timeout=10) as connection:
        connection.sendall(f"POST /v1/chat/completions HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {runner.key}\r\nContent-Length: 4000001\r\n\r\n".encode())
        assert connection.recv(100).startswith(b"HTTP/1.0 413 ")


def test_the_prompt_goes_on_standard_input(runner):
    assert text(runner.post(chat("echo", ("user", "only this")))[1]) == "only this"
    both = text(runner.post(chat("echo", ("system", "the guide"), ("user", "the worksheet")))[1])
    assert both == "<system>\nthe guide\n</system>\n\n<user>\nthe worksheet\n</user>\n\nAnswer the last user message."
    retry = text(runner.post(chat("system", ("system", "the guide"), ("user", "w"), ("assistant", "a1"), ("user", "fix it")))[1])
    assert retry == "the guide|<user>\nw\n</user>\n\n<assistant>\na1\n</assistant>\n\n<user>\nfix it\n</user>\n\nAnswer the last user message."
    assert text(runner.post(chat("system", ("system", "the guide"), ("user", "w")))[1]) == "the guide|w"


def test_each_command_runs_in_an_empty_folder(runner):
    folder, count = text(runner.post(chat("where", ("user", "hi")))[1]).split()
    assert Path(folder).name.startswith("knowr-runner-") and count == "0" and not Path(folder).exists()


def test_failures_say_why(runner):
    assert runner.post(chat("failing", ("user", "hi"))) == (502, {"error": {"message": "failing: the command exited with 3: model crashed"}})
    assert runner.post(chat("missing", ("user", "hi"))) == (502, {"error": {"message": "missing: can't run /nonexistent/model"}})
    assert runner.post(chat("big", ("user", "hi"))) == (502, {"error": {"message": "big: the answer is larger than 1000000 bytes"}})
    started = time.monotonic()
    assert runner.post(chat("slow", ("user", "hi"))) == (504, {"error": {"message": "slow: no answer within 2 seconds"}})
    assert time.monotonic() - started < 10
    assert runner.post(chat("echo", ("user", "still here")))[1]["choices"][0]["message"]["content"] == "still here"


def test_each_request_is_logged_without_the_prompt_or_key(runner):
    runner.post(chat("echo", ("system", "secret guide"), ("user", "private worksheet")))
    runner.post(chat("echo", ("user", "hi")), key="guess")
    time.sleep(0.5)
    logged = "".join(runner.lines)
    assert " echo 200 " in logged and " characters" in logged and " - 401 " in logged
    assert "secret guide" not in logged and "private worksheet" not in logged and runner.key not in logged and "guess" not in logged


def test_knowrs_openai_adapter_reaches_the_runner_with_a_key_file(runner, tmp_path):
    path = tmp_path / "models.yaml"
    path.write_text(f"version: 0\nmodels:\n  host:\n    adapter: openai\n    url: {runner.url}/v1\n    model: echo\n    api_key_file: store/runner.key\n")
    entry = models.load_file(path)["host"]
    reply = models.backend("host", entry)([{"role": "user", "content": "from knowr"}])
    assert reply.text == "from knowr" and not reply.stopped


@pytest.mark.parametrize(("listen", "message"), [
    ("0.0.0.0:0", "listen must be a loopback address, such as 127.0.0.1:8766, not 0.0.0.0:0"),
    ("192.168.1.2:8766", "listen must be a loopback address"),
    ("localhost:8766", "listen must be an address and port"),
])  # fmt: skip
def test_the_runner_listens_only_on_loopback(tmp_path, listen, message):
    config = Runner(tmp_path, listen=listen).config
    done = subprocess.run([sys.executable, str(RUNNER), "--config", str(config)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 1 and message in done.stderr


def test_ipv6_loopback_works(tmp_path):
    try:
        started = Runner(tmp_path, listen="[::1]:0").start()
    except AssertionError as error:
        pytest.skip(f"no IPv6 loopback here: {error}")
    try:
        assert started.url.startswith("http://::1:") or started.url.startswith("http://[::1]:")
    finally:
        started.stop()


def test_a_key_others_can_read_is_refused(tmp_path):
    runner = Runner(tmp_path)
    runner.key_file.write_text("k" * 64 + "\n")
    os.chmod(runner.key_file, 0o644)
    done = subprocess.run([sys.executable, str(RUNNER), "--config", str(runner.config)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 1 and f"others can read the key file {runner.key_file}; run chmod 600 on it" in done.stderr
    os.chmod(runner.key_file, 0o600)
    runner.key_file.write_text("short\n")
    done = subprocess.run([sys.executable, str(RUNNER), "--config", str(runner.config)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 1 and "must hold one key of at least 32 characters" in done.stderr


@pytest.mark.parametrize(("config", "message"), [
    ("version: 1\n", "must be a mapping with version: 0"),
    ("version: 0\nkey_file: k\nbackends: {}\n", "backends must name at least one backend"),
    ("version: 0\nkey_file: k\nbackends: {a: {command: []}}\n", "backend a needs a command"),
    ("version: 0\nkey_file: k\nbackends: {a: {command: [x], args: [y]}}\n", "backend a takes only command"),
    ("version: 0\nkey_file: k\nbackends: {A: {command: [x]}}\n", "'A' isn't a backend name"),
    ("version: 0\nkey_file: k\ntimeout: 0\nbackends: {a: {command: [x]}}\n", "timeout must be a number of seconds"),
    ("version: 0\nbackends: {a: {command: [x]}}\n", "key_file must name the file"),
    ("version: 0\nkey_file: k\nport: 1\nbackends: {a: {command: [x]}}\n", "unknown fields: port"),
])  # fmt: skip
def test_a_bad_config_is_reported(tmp_path, config, message):
    path = tmp_path / "runner.yaml"
    path.write_text(config)
    done = subprocess.run([sys.executable, str(RUNNER), "--config", str(path)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 1 and message in done.stderr
