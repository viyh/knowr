"""Model backends: knowr digest --model against a fake OpenAI-compatible server and a fake command."""

import io
import json
import signal
import socket
import subprocess
import sys
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from knowr import models as backends
from knowr.client import Client
from knowr.models import Reply, _parse, prompt

KNOWR = str(Path(sys.executable).with_name("knowr"))
pytestmark = pytest.mark.usefixtures("reviewing")
STORAGE = "The NAS keeps everything on a ZFS pool called tank.\nIt scrubs every Sunday at 04:00.\n"


class FakeServer:
    """An OpenAI-compatible chat API that answers from a queue and records each request."""

    def __init__(self):
        self.answers: list = []
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                fake.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
                answer = fake.answers.pop(0)
                if isinstance(answer, int):
                    self.send_response(answer)
                    self.end_headers()
                    self.wfile.write(b'{"error": "overloaded"}')
                    return
                content, finish = answer if isinstance(answer, tuple) else (answer, "stop")
                data = json.dumps({"choices": [{"message": {"content": content}, "finish_reason": finish}], "usage": {"completion_tokens": 9}})
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(data.encode())

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()


@pytest.fixture(scope="module")
def fake():
    server = FakeServer()
    yield server
    server.close()


@pytest.fixture
def models(served, fake, tmp_path):
    """Writes models.yaml with a fake openai backend and fake commands."""
    script = tmp_path / "answer.sh"
    script.write_text('#!/bin/sh\ncat > "$(dirname "$0")/stdin.json"\ncat "$(dirname "$0")/answer.json"\n')
    script.chmod(0o755)
    failing = tmp_path / "fail.sh"
    failing.write_text("#!/bin/sh\necho 'model crashed' >&2\nexit 3\n")
    failing.chmod(0o755)
    hanging = tmp_path / "hang.sh"
    hanging.write_text("#!/bin/sh\nexec sleep 30\n")
    hanging.chmod(0o755)
    (served.root / "data" / "models.yaml").write_text(f"""\
version: 0
models:
  fake:
    adapter: openai
    url: {fake.url}
    model: fake-1
    api_key_env: FAKE_MODEL_KEY
    max_tokens: 1000
    settings:
      temperature: 0
      reasoning_effort: none
      keep_alive: 0
  script:
    adapter: command
    command: [{script}]
  failing:
    adapter: command
    command: [{failing}]
  hanging:
    adapter: command
    command: [{hanging}]
    timeout: 1
  down:
    adapter: openai
    url: http://127.0.0.1:9/v1
    model: nothing
""")
    fake.answers.clear()
    fake.requests.clear()
    yield tmp_path
    for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]:
        served.local("POST", f"/v0/admin/s/me/proposals/{item['proposal']}/reject", {"reason": "test cleanup"})


def tell(served, text):
    answer = served.local("POST", "/v0/s/me/tell", {"input": text})
    assert answer.status == 200, answer.body
    return answer.body["proposal"]


def ops(page, lead="The NAS", time="04:00", worksheet=None):
    document = {
        "summary": "Storage pool",
        "operations": [
            {"op": "create_page", "page": page, "kind": "process", "title": "Storage", "sections": ["Pools"], "keywords": None},
            {"op": "add_claim", "page": page, "section": "Pools", "text": f"{lead} scrubs the tank pool every Sunday at {time}.",
             "sources": [{"input": "i1", "from": 1, "to": 2}], "valid_from": None, "valid_until": None},
        ],
        "skipped": [],
    }  # fmt: skip
    if worksheet:
        document["worksheet"] = worksheet
    return json.dumps(document)


def digest(served, *args):
    return served.cli("digest", "--model", *args)


def test_a_good_answer_is_submitted_with_the_model_as_agent(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 1.\n")
    fake.answers.append(ops("pages/model-one.md"))
    served.env["FAKE_MODEL_KEY"] = "test-key-value"
    try:
        result = digest(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by fake in 1 try, 2 operations, ")
    assert result.stdout.rstrip().endswith("held (policy reviews pages/model-one.md (process))")
    [request] = fake.requests
    assert request["path"] == "/v1/chat/completions" and request["auth"] == "Bearer test-key-value"
    body = request["body"]
    assert (body["model"], body["max_tokens"], body["response_format"]) == ("fake-1", 1000, {"type": "json_object"})
    assert (body["temperature"], body["reasoning_effort"], body["keep_alive"]) == (0, "none", 0)
    system, user = body["messages"]
    assert system["content"].startswith("You're turning an input into changes") and '"knowr.operations/0"' in system["content"]
    assert user["content"].startswith("The worksheet:\n\n") and "1: The NAS keeps everything" in user["content"]
    shown = served.local("GET", f"/v0/admin/s/me/proposals/{proposal}").body
    assert "Knowr-Agent: fake (fake-1)" in shown["message"]


def test_bad_answers_are_sent_back_until_one_passes(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 2.\n")
    fake.answers += ["not json at all", ops("pages/model-two.md", time="03:00"), "```json\n" + ops("pages/model-two.md") + "\n```"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", proposal)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert f"{proposal}: held by fake in 2 tries" in result.stdout
    sent = [request["body"]["messages"] for request in fake.requests[-3:]]
    assert [len(messages) for messages in sent] == [2, 4, 4]
    assert all(messages[:2] == sent[0] for messages in sent)
    assert [messages[2]["content"] for messages in sent[1:]] == ["not json at all", ops("pages/model-two.md", time="03:00")]
    feedback = [messages[3]["content"] for messages in sent[1:]]
    assert feedback[0].startswith("That answer wasn't JSON (")
    assert feedback[1].startswith("knowr checked that answer and found these problems:") and "03:00" in feedback[1]


def test_an_answer_cut_off_at_the_limit_has_its_lines_split_in_two(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 33.\n")
    first = json.loads(ops("pages/model-33.md"))
    first["operations"][1].update(text="The NAS keeps everything on a ZFS pool called tank.", sources=[{"input": "i1", "from": 1, "to": 1}])
    second = json.loads(ops("pages/model-33.md"))
    second["operations"] = second["operations"][1:]
    fake.answers += [(ops("pages/model-33.md")[:40], "length"), json.dumps(first), json.dumps(second)]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", proposal)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by fake in 1 try, 3 operations, ")
    sent = [request["body"]["messages"] for request in fake.requests]
    assert [len(messages) for messages in sent] == [2, 2, 2]
    assert "This is part" not in sent[0][1]["content"]
    assert "split into 2 parts" in sent[1][1]["content"] and "This is part 1: i1 lines 1 to 1." in sent[1][1]["content"]
    assert "2: It scrubs" not in sent[1][1]["content"]
    assert "This is part 2: i1 lines 2 to 3." in sent[2][1]["content"] and "1: The NAS" not in sent[2][1]["content"]


def test_a_single_line_cut_off_at_the_limit_is_asked_for_again_more_tersely(monkeypatch):
    sheet = {
        "schema": "knowr.worksheet/0", "worksheet": "w00000000", "space": "me: Home.", "instructions": "interpret/0.4", "today": "2026-12-14",
        "inputs": [{"ref": "i1", "raw": "raw/x.md", "origin": "tell via cli", "note": None, "text": "1: The pool is tank.\n"}],
        "pages": [], "claims": [], "truncated": False,
    }  # fmt: skip
    good = {"summary": "Pool", "operations": [], "skipped": [{"input": "i1", "from": 1, "to": 1, "reason": "not_durable", "note": None}]}
    replies = [Reply('{"operations": [', True, 16384), Reply(json.dumps(good), False, 10)]
    sent = []

    def complete(messages):
        sent.append(messages)
        return replies[len(sent) - 1]

    class Service:
        def post(self, *path, body):
            return sheet if "proposal" in body else {"status": "held", "policy": "held (review)"}

    monkeypatch.setattr(backends, "backend", lambda name, entry: complete)
    outcome = backends.digest(Service(), "me", "fake", {"adapter": "command", "max_tokens": 16384}, "p1", "Guide.", {"type": "object"})
    assert (outcome.status, outcome.tries) == ("held", 1)
    assert [len(messages) for messages in sent] == [2, 4] and sent[1][3]["content"].startswith("That answer stopped at the output limit")


def test_answers_that_keep_failing_leave_the_proposal_pending(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 3.\n")
    fake.answers += [ops("pages/model-three.md", time="03:00")] * 3
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 1
    assert result.stdout.startswith(f"{proposal}: still pending after 3 tries by fake") and "03:00" in result.stdout
    feedback = [request["body"]["messages"][-1]["content"] for request in fake.requests[1:3]]
    assert ["This is the last try" in text for text in feedback] == [False, True]
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]] == ["pending"]
    fake.answers += ["nope", "nope", "nope"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert "still pending after 0 tries" in result.stdout and "wasn't JSON" in result.stdout


def test_retries_ask_for_only_the_fixes(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 6.\n")
    good = json.loads(ops("pages/model-six.md"))["operations"][1]
    unusable = '{"fixes": [{"index": "1", "operation": null}]}'
    fake.answers += [ops("pages/model-six.md", time="03:00"), unusable, json.dumps({"fixes": [{"index": 1, "operation": good}]})]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", proposal)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by fake in 2 tries, 2 operations, ")
    sent = [request["body"]["messages"] for request in fake.requests]
    assert [len(messages) for messages in sent] == [2, 4, 6]
    assert sent[1][3]["content"].endswith(backends.FIXES)
    assert sent[2][:4] == sent[1] and sent[2][4]["content"] == unusable
    assert sent[2][5]["content"] == "fixes[0] needs the index of an operation in the last answer, 0 to 1. Answer again with only the JSON object."
    shown = served.local("GET", f"/v0/admin/s/me/proposals/{proposal}").body
    assert "Knowr-Ops: create_page=1, add_claim=1" in shown["message"]


def three_ops(page):
    """A create_page, a claim that passes, and a claim whose time isn't in the input."""
    document = json.loads(ops(page))
    document["operations"].append(json.loads(ops(page, lead="It", time="03:00"))["operations"][1])
    return json.dumps(document)


def test_a_fix_for_an_operation_that_isnt_there_is_left_out(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 31.\n")
    fake.answers += [three_ops("pages/model-twelve.md"), json.dumps({"fixes": [{"index": 7, "operation": None}, {"index": 2, "operation": None}]})]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", proposal)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by fake in 2 tries, 2 operations, ")
    assert len(fake.requests) == 2


def test_unusable_fixes_send_the_last_answer_again_so_the_last_try_keeps_what_passes(served, fake, models):
    proposal = tell(served, STORAGE + "Model case 32.\n")
    fake.answers += [three_ops("pages/model-thirteen.md"), "nope", "nope", "nope", "nope"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", proposal)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by fake in 3 tries, 2 operations, ")
    assert "held (left out 1 operation that failed its checks; " in result.stdout
    assert fake.answers == [] and len(fake.requests) == 5


def test_a_command_backend_gets_the_messages_on_standard_input(served, models):
    proposal = tell(served, STORAGE + "Model case 4.\n")
    (models / "answer.json").write_text(ops("pages/model-four.md"))
    result = digest(served, "script")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{proposal}: held by script in 1 try")
    sent = json.loads((models / "stdin.json").read_text())
    assert sent["max_tokens"] == 16384 and [message["role"] for message in sent["messages"]] == ["system", "user"]
    shown = served.local("GET", f"/v0/admin/s/me/proposals/{proposal}").body
    assert "Knowr-Agent: script\n" in shown["message"]


def test_backends_that_fail_say_why_and_leave_the_proposal_pending(served, fake, models):
    first = tell(served, STORAGE + "Model case 5.\n")
    second = tell(served, STORAGE + "Model case 6.\n")
    for name, message in (
        ("failing", "the command exited with 3: model crashed"),
        ("hanging", "no answer within 1 seconds"),
        ("down", "can't reach http://127.0.0.1:9/v1: [Errno 111] Connection refused"),
        ("fake", "the environment variable FAKE_MODEL_KEY isn't set"),
    ):
        result = digest(served, name, "--all")
        assert result.returncode == 1, name
        assert sorted(result.stdout.splitlines()) == sorted([f"{first}: still pending: {name}: {message}", f"{second}: still pending: {name}: {message}"])
    fake.answers.append(503)
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake", "--proposal", first)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.stdout == f'{first}: still pending: fake: {fake.url} answered 503: {{"error": "overloaded"}}\n'
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]] == ["pending", "pending"]


def keyed(served, fake, **fields):
    """Adds a backend named keyed, which reaches the fake server with a key from a file, to models.yaml."""
    lines = "".join(f"    {name}: {value}\n" for name, value in fields.items())
    path = served.root / "data" / "models.yaml"
    path.write_text(path.read_text() + f"  keyed:\n    adapter: openai\n    url: {fake.url}\n    model: fake-1\n    max_tokens: 1000\n{lines}")


def test_a_key_file_is_read_for_each_request(served, fake, models):
    keyed(served, fake, api_key_file="keys/fake.key")
    key = served.root / "data" / "keys" / "fake.key"
    key.parent.mkdir()
    key.write_text("first-key\n")
    first = tell(served, STORAGE + "Model case 9.\n")
    fake.answers.append(ops("pages/model-nine.md"))
    assert digest(served, "keyed", "--proposal", first).returncode == 0
    key.write_text("  second-key  \n")
    second = tell(served, STORAGE + "Model case 10.\n")
    fake.answers.append(ops("pages/model-ten.md"))
    assert digest(served, "keyed", "--proposal", second).returncode == 0
    assert [request["auth"] for request in fake.requests[-2:]] == ["Bearer first-key", "Bearer second-key"]
    listed = served.cli("model", "list").stdout
    assert f"{key} (found)" in listed and "first-key" not in listed and "second-key" not in listed


def test_a_bad_key_file_fails_without_showing_it(served, fake, models):
    keyed(served, fake, api_key_file="missing.key")
    proposal = tell(served, STORAGE + "Model case 11.\n")
    path = served.root / "data" / "missing.key"
    result = digest(served, "keyed", "--proposal", proposal)
    assert result.returncode == 1
    assert result.stdout == f"{proposal}: still pending: keyed: can't read the key file {path}: No such file or directory\n"
    assert f"{path} (missing)" in served.cli("model", "list").stdout
    for content in ("two\nlines\n", "a key with spaces\n", "\n", "x" * 5000):
        path.write_text(content)
        result = digest(served, "keyed", "--proposal", proposal)
        assert result.stdout == f"{proposal}: still pending: keyed: the key file {path} must hold one key, on one line, of at most 4096 bytes\n"
    assert fake.requests == [] and [item["status"] for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]] == ["pending"]


def test_a_backend_takes_a_key_from_one_place(served, fake, models):
    keyed(served, fake, api_key_env="FAKE_MODEL_KEY", api_key_file="fake.key")
    result = served.cli("model", "list")
    assert result.returncode == 1 and "keyed in models.yaml: set api_key_env or api_key_file, not both" in result.stderr


def test_digest_with_a_model_checks_its_arguments(served, models):
    for args, error in (
        (["nothing"], "models.yaml has no model named 'nothing'; it has down, failing, fake, hanging, script"),
        (["fake", "--all", "--proposal", "p00000000"], "give one of --proposal, --all, --watch, or --mounts"),
        (["fake", "--watch", "--all"], "give one of --proposal, --all, --watch, or --mounts"),
        (["fake", "--interval", "5m"], "--interval, --keep-failed, and --every-space go with --watch"),
        (["fake", "--keep-failed", "/tmp"], "--interval, --keep-failed, and --every-space go with --watch"),
        (["fake", "--watch", "--keep-failed", "/nowhere/at/all"], "--keep-failed needs a folder that exists: /nowhere/at/all"),
        (["fake", "--watch", "--interval", "soon"], "isn't a duration such as 90s, 5m, or 1h"),
        (["fake", "--watch", "--interval", "0"], "--interval must be more than 0"),
        (["fake", "--worksheet", "w1"], "leave out --worksheet and --ops"),
    ):
        result = digest(served, *args)
        assert result.returncode == 1 and error in result.stderr, (args, result.stderr)
    assert "--all needs --model" in served.cli("digest", "--all").stderr
    assert "--watch, --interval, --keep-failed, --every-space, and --mounts need --model" in served.cli("digest", "--watch").stderr
    assert digest(served, "fake").stdout == "Nothing is pending in space me.\n"


def test_the_watcher_digests_with_a_backend_and_logs_no_content(served, fake, models, monkeypatch):
    monkeypatch.setenv("FAKE_MODEL_KEY", "k")
    proposal = tell(served, STORAGE + "Model case 12.\n")
    fake.answers.append(ops("pages/model-twelve.md"))
    entry = backends.load(served.root / "data")["fake"]
    out = io.StringIO()
    assert backends.watch(Client(str(served.socket)), "me", "fake", entry, out, sleep=lambda seconds: None, cycles=2) == 0
    lines = out.getvalue().splitlines()
    assert len(fake.requests) == 1 and len(lines) == 2
    assert lines[1].split(" ", 1)[1].startswith(f"{proposal}: held by fake in 1 try, 2 operations, ")
    assert not any(word in out.getvalue() for word in ("NAS", "tank", "ZFS", "Sunday"))


def test_the_watcher_runs_until_asked_to_stop(served, models):
    process = subprocess.Popen([KNOWR, "digest", "--model", "script", "--watch", "--interval", "1"], env=served.env, stdout=subprocess.PIPE, text=True)
    try:
        first = process.stdout.readline()
        assert "digesting pending proposals in space me with script every 1s" in first
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
        assert process.stdout.read().rstrip().endswith("stopping on request")
    finally:
        process.kill()
        process.stdout.close()


def test_mounts_lists_the_files_knowr_digest_needs(served, fake, models):
    assert digest(served, "script", "--mounts").stdout == "models.yaml\n"
    result = digest(served, "fake", "--mounts")
    assert result.returncode == 1 and "takes its key from the environment variable FAKE_MODEL_KEY; knowr-digest takes a key only from a file" in result.stderr
    keyed(served, fake, api_key_file="keys/../keys/fake.key")
    assert digest(served, "keyed", "--mounts").stdout == "models.yaml\nkeys/fake.key\n"
    path = served.root / "data" / "models.yaml"
    path.write_text(path.read_text().replace("keys/../keys/fake.key", "/etc/fake.key"))
    result = digest(served, "keyed", "--mounts")
    assert result.returncode == 1 and "key file /etc/fake.key isn't in the data folder" in result.stderr


def test_model_list_never_shows_a_key(served, models):
    served.env["FAKE_MODEL_KEY"] = "secret-looking-value"
    try:
        result = served.cli("model", "list")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["NAME", "ADAPTER", "MODEL", "WHERE", "KEY"]
    assert "FAKE_MODEL_KEY (set)" in result.stdout and "secret-looking-value" not in result.stdout
    assert any(line.startswith("script") and "answer.sh" in line for line in lines)


def test_a_bad_models_file_is_reported(served, models):
    path = served.root / "data" / "models.yaml"
    path.write_text("version: 0\nmodels:\n  bad:\n    adapter: openai\n    url: http://user:pass@example.com/v1\n    model: x\n")
    result = served.cli("model", "list")
    assert result.returncode == 1 and "models.yaml" in result.stderr
    path.unlink()
    assert "there's no models.yaml" in served.cli("model", "list").stderr


def test_parsing_answers():
    entry = {"max_tokens": 100}
    assert _parse(Reply('{"a": 1}', False, None), entry) == ({"a": 1}, "")
    assert _parse(Reply('```json\n{"a": 1}\n```', False, None), entry) == ({"a": 1}, "")
    assert _parse(Reply("[1]", False, None), entry)[1] == "That answer was JSON but not an object."
    assert _parse(Reply('{"a": 1}', True, None), entry)[1].startswith("That answer stopped at the output limit (100 tokens)")
    messages = prompt("Guide.\n", {"type": "object"}, {"worksheet": "w1"})
    assert messages[0]["content"].startswith("Guide.\n\nAnswer with one JSON object") and messages[0]["content"].endswith('{"type":"object"}')


def test_work_lines_are_a_parts_lines_or_each_inputs_changed_lines():
    text = "1: # Storage\n2: The pool is tank.\n3: \n4: It scrubs on Sundays.\n"
    sheet = {"inputs": [{"ref": "i1", "text": text}, {"ref": "i2", "text": "1: Old.\n2: New: yes.\n", "changed": [[2, 2]]}]}
    whole = [("i1", 1, "# Storage"), ("i1", 2, "The pool is tank."), ("i1", 3, ""), ("i1", 4, "It scrubs on Sundays."), ("i2", 2, "New: yes.")]
    assert backends.work_lines(sheet, None) == whole
    assert backends.work_lines(sheet, [{"input": "i1", "from": 3, "to": 4}]) == [("i1", 3, ""), ("i1", 4, "It scrubs on Sundays.")]


def test_a_split_worksheet_is_asked_for_a_part_at_a_time(monkeypatch):
    text = "1: # Storage\n2: The pool is tank.\n3: ## Scrubs\n4: It scrubs on Sundays.\n"
    sheet = {
        "schema": "knowr.worksheet/0", "worksheet": "w00000000", "space": "me: Home.", "instructions": "interpret/0.4", "today": "2026-12-14",
        "inputs": [{"ref": "i1", "raw": "raw/x.md", "origin": "tell via cli", "note": None, "text": text}],
        "pages": [], "claims": [], "truncated": False,
        "parts": [[{"input": "i1", "from": 1, "to": 2}], [{"input": "i1", "from": 3, "to": 4}]],
    }  # fmt: skip
    page = {"op": "create_page", "page": "pages/storage.md", "kind": "knowledge", "title": "Storage", "sections": ["Pools"], "keywords": None}

    def claim(words, line):
        return {"op": "add_claim", "page": "pages/storage.md", "section": "Pools", "text": words,
                "sources": [{"input": "i1", "from": line, "to": line}], "valid_from": None, "valid_until": None}  # fmt: skip

    skip = {"input": "i1", "from": 3, "to": 3, "reason": "not_durable", "note": "x"}
    replies = [
        {"summary": "Storage pool"},
        {"summary": "Storage pool", "operations": [page, claim("The pool is tank.", 2)], "skipped": []},
        {"summary": "Scrubs", "operations": [claim("It scrubs on Sundays.", 4)], "skipped": [skip]},
        {"fixes": [{"index": 0, "operation": claim("The pool scrubs on Sundays.", 4)}], "skipped": []},
    ]
    sent = []

    def complete(messages):
        sent.append(messages)
        return Reply(json.dumps(replies[len(sent) - 1]), False, None)

    class Service:
        bodies: list = []

        def post(self, *path, body):
            self.bodies.append(body)
            if len(self.bodies) == 1:
                return sheet
            if len(self.bodies) == 2:
                problems = [{"index": 2, "field": "text", "message": "vague"}, {"index": None, "field": "skipped[0].note", "message": "no note"}]
                return {"status": "invalid", "problems": problems, "tries_left": 2}
            return {"status": "held", "policy": "held (review)"}

    monkeypatch.setattr(backends, "backend", lambda name, entry: complete)
    service = Service()
    outcome = backends.digest(service, "me", "fake", {"adapter": "command"}, "p1", "Guide.", {"type": "object"})
    assert (outcome.status, outcome.tries, outcome.operations) == ("held", 2, 3)
    assert [len(messages) for messages in sent] == [2, 4, 2, 4]
    assert sent[1][3]["content"] == 'That answer had no "operations" list. Answer again with only the JSON object.'
    first, second = sent[0][1]["content"], sent[2][1]["content"]
    assert "2: The pool is tank." in first and "3: ## Scrubs" not in first and "This is part 1: i1 lines 1 to 2." in first
    assert "3: ## Scrubs" in second and "1: # Storage" not in second and "This is part 2: i1 lines 3 to 4." in second
    assert '"path": "pages/storage.md"' in second and "earlier parts create" in second
    assert sent[3][:3] == [*sent[2], {"role": "assistant", "content": json.dumps(replies[2])}]
    shown = json.loads(sent[3][3]["content"].split("\n", 1)[1].rsplit("\n", 1)[0])
    assert shown == [{"index": 0, "field": "text", "message": "vague"}, {"index": None, "field": "skipped[0].note", "message": "no note"}]
    joined, fixed = service.bodies[1], service.bodies[2]
    assert (joined["summary"], len(joined["operations"]), joined["skipped"], joined["worksheet"]) == ("Storage pool", 3, [skip], "w00000000")
    assert fixed["operations"][2]["text"] == "The pool scrubs on Sundays." and fixed["skipped"] == []


def test_a_backend_on_this_computer_that_cant_be_found_says_how_to_reach_it(tmp_path, monkeypatch):
    (tmp_path / "models.yaml").write_text(
        "version: 0\nmodels:\n  local:\n    adapter: openai\n    url: http://host.docker.internal:11434/v1\n    model: m\n"
        "  remote:\n    adapter: openai\n    url: http://models.example:11434/v1\n    model: m\n"
    )
    entries = backends.load(tmp_path)

    def unknown(request, timeout):
        raise urllib.error.URLError(socket.gaierror(-2, "Name or service not known"))

    monkeypatch.setattr(urllib.request, "urlopen", unknown)
    with pytest.raises(backends.ModelError) as raised:
        backends._openai("local", entries["local"], [])
    assert str(raised.value).endswith("; start the container with --add-host=host.docker.internal:host-gateway to reach this computer")
    with pytest.raises(backends.ModelError) as raised:
        backends._openai("remote", entries["remote"], [])
    assert "--add-host" not in str(raised.value)


@pytest.mark.parametrize("answer", [{"summary": "no operations here"}, {"summary": "s", "operations": "not a list", "skipped": "nor this"}])
def test_answers_without_operations_leave_the_proposal_pending_without_crashing(served, fake, models, answer):
    proposal = tell(served, STORAGE + f"Model case shapes {len(answer)}.\n")
    fake.answers += [json.dumps(answer)] * 12
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = digest(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stderr
    assert result.stdout.startswith(f"{proposal}: still pending")
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]] == ["pending"]


def test_a_body_with_a_worksheet_is_a_submission_even_without_operations(served):
    proposal = tell(served, STORAGE + "Model case no operations.\n")
    sheet = served.local("POST", "/v0/s/me/digest", {"proposal": proposal}).body
    answer = served.local("POST", "/v0/s/me/digest", {"worksheet": sheet["worksheet"], "summary": "x", "skipped": []})
    assert answer.status == 200 and answer.body["status"] == "invalid"
    assert any("operations" in problem["message"] or problem["field"] == "operations" for problem in answer.body["problems"])
