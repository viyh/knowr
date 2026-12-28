"""Models: knowr distill --model against a fake OpenAI-compatible server and a fake command."""

import http.client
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
import yaml

from knowr import answers, choice, distill_watch
from knowr import models as backends
from knowr.client import Client, ServiceError
from knowr.files import FileError
from knowr.answers import _parse, prompt
from knowr.models import Reply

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
    """Writes models.yaml with a fake openai model and fake commands."""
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
    for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]:
        served.local("POST", f"/v0/admin/s/me/changes/{item['change']}/reject", {"reason": "test cleanup"})


def tell(served, text):
    answer = served.local("POST", "/v0/s/me/tell", {"source": text})
    assert answer.status == 200, answer.body
    return answer.body["change"]


def ops(page, lead="The NAS", time="04:00", worksheet=None):
    document = {
        "summary": "Storage pool",
        "operations": [
            {"op": "create_page", "page": page, "kind": "procedure", "title": "Storage", "sections": ["Pools"], "keywords": None},
            {"op": "add_claim", "page": page, "section": "Pools", "text": f"{lead} scrubs the tank pool every Sunday at {time}.",
             "sources": [{"source": "s1", "from": 1, "to": 2}], "valid_from": None, "valid_until": None},
        ],
        "skipped": [{"source": "s1", "from": 3, "to": 3, "reason": "not_durable", "note": None}],
    }  # fmt: skip
    if worksheet:
        document["worksheet"] = worksheet
    return json.dumps(document)


def distill(served, *args):
    return served.cli("distill", "--model", *args)


def test_the_watcher_says_why_tries_failed(served, fake, models, monkeypatch):
    monkeypatch.setenv("FAKE_MODEL_KEY", "k")
    change = tell(served, STORAGE + "Model case 35.\n")
    good = json.loads(ops("pages/reference/model-35.md"))["operations"][1]
    fake.answers += [ops("pages/reference/model-35.md", time="03:00"), json.dumps({"fixes": [{"index": 1, "operation": good}]})]
    entry = backends.load(served.root / "data")["fake"]
    monkeypatch.setenv("KNOWR_SIGN_IN", served.key)
    out, state = io.StringIO(), {}
    assert distill_watch.watch(Client(str(served.socket)), "me", "fake", entry, out, sleep=lambda seconds: None, cycles=1, report=lambda **values: state.update(values)) == 0
    assert f"{change}: waiting by fake in 2 tries (1 not in the cited lines), 2 operations, " in out.getvalue()
    assert state["totals"]["failed"] == {"ungrounded": 1} == state["runs"][0]["failed"]


def test_a_good_answer_is_submitted_with_the_model_as_agent(served, fake, models):
    change = tell(served, STORAGE + "Model case 1.\n")
    fake.answers.append(ops("pages/reference/model-one.md"))
    served.env["FAKE_MODEL_KEY"] = "test-key-value"
    try:
        result = distill(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 1 try, 2 operations, ")
    assert result.stdout.rstrip().endswith("waiting (the rules review pages/procedure/model-one.md (procedure))")
    [request] = fake.requests
    assert request["path"] == "/v1/chat/completions" and request["auth"] == "Bearer test-key-value"
    body = request["body"]
    assert (body["model"], body["max_tokens"], body["response_format"]) == ("fake-1", 1000, {"type": "json_object"})
    assert (body["temperature"], body["reasoning_effort"], body["keep_alive"]) == (0, "none", 0)
    system, user = body["messages"]
    assert system["content"].startswith("You turn a source into changes") and '"knowr.operations/0"' in system["content"]
    assert user["content"].startswith("The worksheet:\n\n") and "1: The NAS keeps everything" in user["content"]
    shown = served.local("GET", f"/v0/admin/s/me/changes/{change}").body
    assert "Knowr-Agent: fake (fake-1)" in shown["message"]


def test_bad_answers_are_sent_back_until_one_passes(served, fake, models):
    change = tell(served, STORAGE + "Model case 2.\n")
    fake.answers += ["not json at all", ops("pages/reference/model-two.md", time="03:00"), "```json\n" + ops("pages/reference/model-two.md") + "\n```"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert f"{change}: waiting by fake in 2 tries" in result.stdout
    sent = [request["body"]["messages"] for request in fake.requests[-3:]]
    assert [len(messages) for messages in sent] == [2, 4, 4]
    assert all(messages[:2] == sent[0] for messages in sent)
    assert [messages[2]["content"] for messages in sent[1:]] == ["not json at all", ops("pages/reference/model-two.md", time="03:00")]
    feedback = [messages[3]["content"] for messages in sent[1:]]
    assert feedback[0].startswith("That answer wasn't JSON (")
    assert feedback[1].startswith("knowr checked that answer and found these problems:") and "03:00" in feedback[1]


def test_an_answer_cut_off_at_the_limit_has_its_lines_split_in_two(served, fake, models):
    change = tell(served, STORAGE + "Model case 33.\n")
    first = json.loads(ops("pages/reference/model-33.md"))
    first["operations"][1].update(text="The NAS keeps everything on a ZFS pool called tank.", sources=[{"source": "s1", "from": 1, "to": 1}])
    first["skipped"] = []
    second = json.loads(ops("pages/reference/model-33.md"))
    second["operations"] = second["operations"][1:]
    fake.answers += [(ops("pages/reference/model-33.md")[:40], "length"), json.dumps(first), json.dumps(second)]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 1 try, 3 operations, ")
    sent = [request["body"]["messages"] for request in fake.requests]
    assert [len(messages) for messages in sent] == [2, 2, 2]
    assert "This is part" not in sent[0][1]["content"]
    assert "split into 2 parts" in sent[1][1]["content"] and "This is part 1: s1 lines 1 to 1." in sent[1][1]["content"]
    assert "2: It scrubs" not in sent[1][1]["content"]
    assert "This is part 2: s1 lines 2 to 3." in sent[2][1]["content"] and "1: The NAS" not in sent[2][1]["content"]


def test_a_single_line_cut_off_at_the_limit_is_asked_for_again_more_tersely(monkeypatch):
    sheet = {
        "schema": "knowr.worksheet/0", "worksheet": "w00000000", "space": "me: Home.", "instructions": "interpret/0.11", "today": "2026-12-14",
        "sources": [{"ref": "s1", "raw": "raw/x.md", "origin": "tell via cli", "note": None, "text": "1: The pool is tank.\n"}],
        "pages": [], "claims": [], "truncated": False,
    }  # fmt: skip
    good = {"summary": "Pool", "operations": [], "skipped": [{"source": "s1", "from": 1, "to": 1, "reason": "not_durable", "note": None}]}
    replies = [Reply('{"operations": [', True, 16384), Reply(json.dumps(good), False, 10)]
    sent = []

    def complete(messages):
        sent.append(messages)
        return replies[len(sent) - 1]

    class Service:
        def post(self, *path, body):
            return sheet if "change" in body else {"status": "waiting", "approvals": "waiting (review)"}

    monkeypatch.setattr(answers, "asker", lambda name, entry: complete)
    outcome = answers.distill(Service(), "me", "fake", {"adapter": "command", "max_tokens": 16384}, "p1", "Guide.", {"type": "object"})
    assert (outcome.status, outcome.tries) == ("waiting", 1)
    assert [len(messages) for messages in sent] == [2, 4] and sent[1][3]["content"].startswith("That answer stopped at the output limit")


def test_answers_that_keep_failing_leave_the_change_queued(served, fake, models):
    change = tell(served, STORAGE + "Model case 3.\n")
    fake.answers += [ops("pages/reference/model-three.md", time="03:00")] * 3
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 1
    assert result.stdout.startswith(f"{change}: still queued after 3 tries by fake") and "03:00" in result.stdout
    feedback = [request["body"]["messages"][-1]["content"] for request in fake.requests[1:3]]
    assert ["This is the last try" in text for text in feedback] == [False, True]
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]] == ["queued"]
    fake.answers += ["nope", "nope", "nope"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert "still queued after 0 tries" in result.stdout and "wasn't JSON" in result.stdout


def test_retries_ask_for_only_the_fixes(served, fake, models):
    change = tell(served, STORAGE + "Model case 6.\n")
    good = json.loads(ops("pages/reference/model-six.md"))["operations"][1]
    unusable = '{"fixes": [{"index": "1", "operation": null}]}'
    fake.answers += [ops("pages/reference/model-six.md", time="03:00"), unusable, json.dumps({"fixes": [{"index": 1, "operation": good}]})]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 2 tries, 2 operations, ")
    sent = [request["body"]["messages"] for request in fake.requests]
    assert [len(messages) for messages in sent] == [2, 4, 6]
    assert sent[1][3]["content"].endswith(answers.FIXES)
    assert sent[2][:4] == sent[1] and sent[2][4]["content"] == unusable
    assert sent[2][5]["content"] == "fixes[0] needs the index of an operation in the last answer, 0 to 1. Answer again with only the JSON object."
    shown = served.local("GET", f"/v0/admin/s/me/changes/{change}").body
    assert "Knowr-Ops: create_page=1, add_claim=1" in shown["message"]


def test_a_claim_that_is_too_long_is_split_on_a_retry(served, fake, models):
    change = tell(served, STORAGE + "Model case 7.\n")
    long = json.loads(ops("pages/reference/model-seven.md"))
    good = long["operations"][1]
    long["operations"][1] = {**good, "text": " ".join([good["text"]] * 40)}
    other = {**good, "text": "The backup has a time."}
    fake.answers += [json.dumps(long), json.dumps({"fixes": [{"index": 1, "operation": good}], "add": [other]})]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0 and ": waiting by fake in 2 tries, 3 operations, " in result.stdout, result.stdout + result.stderr
    asked = fake.requests[1]["body"]["messages"][3]["content"]
    assert "put each of the others in an add_claim of its own" in asked and asked.endswith(answers.SPLIT)


def test_a_retry_asks_for_missed_lines_and_adds_what_comes_back(served, fake, models):
    change = tell(served, STORAGE + "The pool has 4 disks.\nModel case 34.\n")
    first = json.loads(ops("pages/reference/model-34.md"))
    first["skipped"] = []
    disks = {**first["operations"][1], "text": "The tank pool has 4 disks.", "sources": [{"source": "s1", "from": 1, "to": 3}]}
    more = {"fixes": [], "add": [disks], "skip": [{"source": "s1", "from": 4, "to": 4, "reason": "not_durable"}]}
    fake.answers += [json.dumps(first), json.dumps(more)]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 2 tries, 3 operations, ")
    assert "failed" not in fake.requests[1]["body"]["messages"][3]["content"]
    feedback = fake.requests[1]["body"]["messages"][3]["content"]
    assert '"s1#L3-4"' in feedback and feedback.endswith(answers.ADDITIONS)
    message = served.local("GET", f"/v0/admin/s/me/changes/{change}").body["message"]
    assert "Knowr-Ops: create_page=1, add_claim=2" in message and "#L4-4 as not_durable" in message and "Missed" not in message


def test_additions_go_after_the_last_answers_own():
    first, second = {"op": "add_claim", "text": "One."}, {"op": "add_claim", "text": "Two."}
    old, new = {"source": "s1", "from": 9, "to": 9, "note": "Old."}, {"source": "s1", "from": 4, "to": 4}
    current = {"summary": "Old", "operations": [first], "skipped": [old]}
    assert answers._combine(current, {"add": [second], "skip": [new]}) == ({"summary": "Old", "operations": [first, second], "skipped": [old, {**new, "note": None}]}, "")
    assert answers._combine(current, {"fixes": [{"index": 0, "operation": None}], "add": [second]})[0]["operations"] == [second]
    assert answers._combine(current, {"add": second}) == (None, '"add" needs a list of operations.')
    assert answers._combine(current, {"fixes": [], "skip": ["s1"]}) == (None, '"skip" needs a list of lines to skip.')


def test_missed_lines_go_to_the_parts_theyre_in():
    parts = [[{"source": "s1", "from": 1, "to": 10}], [{"source": "s1", "from": 11, "to": 20}, {"source": "s2", "from": 1, "to": 5}]]
    problems = [{"index": None, "field": "s1#L9-12", "message": "m"}, {"index": None, "field": "s2#L2-2", "message": "m"}]
    grouped = answers._by_part(problems, [{"operations": []}, {"operations": []}], parts)
    assert {number: [problem["field"] for problem in found] for number, found in grouped.items()} == {0: ["s1#L9-10"], 1: ["s1#L11-12", "s2#L2-2"]}


def test_a_skipped_list_or_summary_inside_fixes_counts_as_beside_them():
    first, second = {"op": "add_claim", "text": "One."}, {"op": "add_claim", "text": "Two."}
    current = {"summary": "Old", "operations": [first, second], "skipped": [{"source": "s1", "from": 9, "to": 9}]}
    better = {**second, "text": "Two, corrected."}
    for entry in ({"skipped": []}, {"index": None, "skipped": []}, {"index": None, "operation": None, "skipped": []}):
        assert answers._combine(current, {"fixes": [{"index": 1, "operation": better}, entry]}) == ({"summary": "Old", "operations": [first, better], "skipped": []}, "")
    both = {"fixes": [{"summary": "Inside", "skipped": []}], "summary": "Beside"}
    assert answers._combine(current, both) == ({"summary": "Beside", "operations": [first, second], "skipped": []}, "")
    for entry in ({"index": None, "operation": better}, {"index": None, "operation": better, "skipped": []}, {"index": None}):
        assert answers._combine(current, {"fixes": [entry]})[0] is None


def three_ops(page):
    """A create_page, a claim that passes, and a claim whose time isn't in the source."""
    document = json.loads(ops(page))
    document["operations"].append(json.loads(ops(page, lead="It", time="03:00"))["operations"][1])
    return json.dumps(document)


def test_a_fix_for_an_operation_that_isnt_there_is_left_out(served, fake, models):
    change = tell(served, STORAGE + "Model case 31.\n")
    fake.answers += [three_ops("pages/reference/model-twelve.md"), json.dumps({"fixes": [{"index": 7, "operation": None}, {"index": 2, "operation": None}]})]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 2 tries, 2 operations, ")
    assert len(fake.requests) == 2


def test_unusable_fixes_send_the_last_answer_again_so_the_last_try_keeps_what_passes(served, fake, models):
    change = tell(served, STORAGE + "Model case 32.\n")
    fake.answers += [three_ops("pages/reference/model-thirteen.md"), "nope", "nope", "nope", "nope"]
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", change)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by fake in 3 tries, 2 operations, ")
    assert "waiting (left out 1 operation that failed its checks; " in result.stdout
    assert fake.answers == [] and len(fake.requests) == 5


def test_a_command_model_gets_the_messages_on_standard_input(served, models):
    change = tell(served, STORAGE + "Model case 4.\n")
    (models / "answer.json").write_text(ops("pages/reference/model-four.md"))
    result = distill(served, "script")
    assert result.returncode == 0, result.stderr
    assert result.stdout.startswith(f"{change}: waiting by script in 1 try")
    sent = json.loads((models / "stdin.json").read_text())
    assert sent["max_tokens"] == 16384 and [message["role"] for message in sent["messages"]] == ["system", "user"]
    shown = served.local("GET", f"/v0/admin/s/me/changes/{change}").body
    assert "Knowr-Agent: script\n" in shown["message"]


def test_models_that_fail_say_why_and_leave_the_change_queued(served, fake, models):
    first = tell(served, STORAGE + "Model case 5.\n")
    second = tell(served, STORAGE + "Model case 6.\n")
    for name, message in (
        ("failing", "the command exited with 3: model crashed"),
        ("hanging", "no answer within 1 seconds"),
        ("down", "can't reach http://127.0.0.1:9/v1: [Errno 111] Connection refused"),
        ("fake", "the environment variable FAKE_MODEL_KEY isn't set"),
    ):
        result = distill(served, name, "--all")
        assert result.returncode == 1, name
        assert sorted(result.stdout.splitlines()) == sorted([f"{first}: still queued: {name}: {message}", f"{second}: still queued: {name}: {message}"])
    fake.answers.append(503)
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake", "--change", first)
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.stdout == f'{first}: still queued: fake: {fake.url} answered 503: {{"error": "overloaded"}}\n'
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]] == ["queued", "queued"]


def keyed(served, fake, **fields):
    """Adds a model named keyed, which reaches the fake server with a key from a file, to models.yaml."""
    lines = "".join(f"    {name}: {value}\n" for name, value in fields.items())
    path = served.root / "data" / "models.yaml"
    path.write_text(path.read_text() + f"  keyed:\n    adapter: openai\n    url: {fake.url}\n    model: fake-1\n    max_tokens: 1000\n{lines}")


def test_an_answer_that_stops_in_the_middle_is_a_problem_to_report(monkeypatch):
    def cut_off(*_, **__):
        raise http.client.IncompleteRead(b"{")

    monkeypatch.setattr("urllib.request.urlopen", cut_off)
    with pytest.raises(backends.ModelError, match="stopped in the middle of its answer"):
        backends.post("m", {"url": "http://127.0.0.1:1/v1", "api_key_env": None, "api_key_file": None}, "/chat", {}, 1)


def test_a_key_file_is_read_for_each_request(served, fake, models):
    keyed(served, fake, api_key_file="keys/fake.key")
    key = served.root / "data" / "keys" / "fake.key"
    key.parent.mkdir()
    key.write_text("first-key\n")
    first = tell(served, STORAGE + "Model case 9.\n")
    fake.answers.append(ops("pages/reference/model-nine.md"))
    assert distill(served, "keyed", "--change", first).returncode == 0
    key.write_text("  second-key  \n")
    second = tell(served, STORAGE + "Model case 10.\n")
    fake.answers.append(ops("pages/reference/model-ten.md"))
    assert distill(served, "keyed", "--change", second).returncode == 0
    assert [request["auth"] for request in fake.requests[-2:]] == ["Bearer first-key", "Bearer second-key"]
    listed = served.cli("model", "list").stdout
    assert f"{key} (found)" in listed and "first-key" not in listed and "second-key" not in listed


def test_a_bad_key_file_fails_without_showing_it(served, fake, models):
    keyed(served, fake, api_key_file="missing.key")
    change = tell(served, STORAGE + "Model case 11.\n")
    path = served.root / "data" / "missing.key"
    result = distill(served, "keyed", "--change", change)
    assert result.returncode == 1
    assert result.stdout == f"{change}: still queued: keyed: can't read the key file {path}: No such file or directory\n"
    assert f"{path} (missing)" in served.cli("model", "list").stdout
    for content in ("two\nlines\n", "a key with spaces\n", "\n", "x" * 5000):
        path.write_text(content)
        result = distill(served, "keyed", "--change", change)
        assert result.stdout == f"{change}: still queued: keyed: the key file {path} must hold one key, on one line, of at most 4096 bytes\n"
    assert fake.requests == [] and [item["status"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]] == ["queued"]


def test_a_model_takes_a_key_from_one_place(served, fake, models):
    keyed(served, fake, api_key_env="FAKE_MODEL_KEY", api_key_file="fake.key")
    result = served.cli("model", "list")
    assert result.returncode == 1 and "keyed in models.yaml: set api_key_env or api_key_file, not both" in result.stderr


def test_distill_with_a_model_checks_its_arguments(served, models):
    for args, error in (
        (["nothing"], "models.yaml has no model named 'nothing'; it has down, failing, fake, hanging, script"),
        (["fake", "--all", "--change", "c00000000"], "give one of --change or --all"),
        (["fake", "--watch"], "take no --model; choose one with knowr model use NAME"),
        (["fake", "--interval", "5m"], "--interval, --keep-failed, and --every-space go with --watch"),
        (["fake", "--keep-failed", "/tmp"], "--interval, --keep-failed, and --every-space go with --watch"),
        (["fake", "--worksheet", "w1"], "leave out --worksheet and --ops"),
    ):
        result = distill(served, *args)
        assert result.returncode == 1 and error in result.stderr, (args, result.stderr)
    assert "--all needs --model" in served.cli("distill", "--all").stderr
    for args, error in (
        (["--watch", "--all"], "--watch, --mounts, and --check each go alone"),
        (["--interval", "5m"], "--interval, --keep-failed, and --every-space go with --watch"),
        (["--watch", "--keep-failed", "/nowhere/at/all"], "--keep-failed needs a folder that exists: /nowhere/at/all"),
        (["--watch", "--interval", "soon"], "isn't a duration such as 90s, 5m, or 1h"),
        (["--watch", "--interval", "0"], "--interval must be more than 0"),
    ):
        assert error in served.cli("distill", *args).stderr, args
    assert distill(served, "fake").stdout == "Nothing is queued in space me.\n"


def test_the_watcher_distills_with_a_model_and_logs_no_content(served, fake, models, monkeypatch):
    monkeypatch.setenv("FAKE_MODEL_KEY", "k")
    change = tell(served, STORAGE + "Model case 12.\n")
    fake.answers.append(ops("pages/reference/model-twelve.md"))
    entry = backends.load(served.root / "data")["fake"]
    monkeypatch.setenv("KNOWR_SIGN_IN", served.key)
    out = io.StringIO()
    assert distill_watch.watch(Client(str(served.socket)), "me", "fake", entry, out, sleep=lambda seconds: None, cycles=2) == 0
    lines = out.getvalue().splitlines()
    assert len(fake.requests) == 1 and len(lines) == 2
    assert lines[1].split(" ", 1)[1].startswith(f"{change}: waiting by fake in 1 try, 2 operations, ")
    assert not any(word in out.getvalue() for word in ("NAS", "tank", "ZFS", "Sunday"))


@pytest.fixture
def unchosen(served):
    """Leaves config.yaml as it was."""
    path = served.root / "data" / "config.yaml"
    before = path.read_text()
    yield path
    path.write_text(before)


def test_choosing_a_model_changes_only_that_setting(served, models, unchosen):
    none = served.cli("model", "use")
    assert none.returncode == 1 and "no model is chosen to distill; choose one with knowr model use NAME" in none.stderr
    assert "no model is chosen" in served.cli("distill", "--watch").stderr
    unchosen.write_text("# Mine.\nversion: 0\ntimezone: UTC  # keep this\n")
    assert served.cli("model", "use", "down").stdout == "Distilling uses down (nothing).\n"
    first = unchosen.read_text()
    assert first == f"# Mine.\nversion: 0\ntimezone: UTC  # keep this\n\n{choice.COMMENT}\ndistill:\n  model: down\n"
    unchosen.write_text(first.replace("model: down", "model: 'down' # for now"))
    assert "If down is working on a change, it finishes that first." in served.cli("model", "use", "script").stdout
    assert unchosen.read_text() == first.replace("model: down", "model: script # for now")
    assert served.cli("model", "use").stdout == "script\n"
    [row] = [line for line in served.cli("model", "list").stdout.splitlines() if line.endswith("distilling")]
    assert row.startswith("script")
    assert ["distill.model", "script"] in [item["targets"] for item in served.local("GET", "/v0/admin/log?action=model").body["records"]]


def test_a_model_that_cant_distill_isnt_chosen(served, fake, models, unchosen):
    before = unchosen.read_text()
    keyed(served, fake, api_key_file="absent.key")
    for name, error in (
        ("nothing", "models.yaml has no model named 'nothing'; it has "),
        ("fake", "fake can't distill yet: it takes its key from an environment variable"),
        ("keyed", "absent.key is missing"),
    ):
        result = served.cli("model", "use", name)
        assert result.returncode == 1 and error in result.stderr
    unchosen.write_text("{version: 0}\n")
    result = served.cli("model", "use", "script")
    assert result.returncode == 1 and "set distill: model: script in it by hand" in result.stderr
    assert unchosen.read_text() == "{version: 0}\n"
    unchosen.write_text(before)


def test_the_health_page_lists_the_models_and_whats_wrong_with_the_choice(served, models, unchosen):
    path = served.root / "data" / "models.yaml"
    path.write_text(path.read_text() + "  sonnet:\n    adapter: claude-code\n    model: claude-sonnet-5-6\n    daily_limit: 20\n")
    key = served.root / "data" / "runner.key"
    key.write_text("k" * 40 + "\n")
    try:
        assert served.cli("model", "use", "sonnet", "--space", "me").returncode == 0
        found = served.local("GET", "/v0/admin/health").body
        shown = {item["name"]: item for item in found["distilling"]["models"]}
        assert found["distilling"]["model"] == "sonnet" and found["distilling"]["problem"] is None
        assert (shown["sonnet"]["leaves"], shown["sonnet"]["limit"], shown["down"]["leaves"], shown["script"]["leaves"]) == (True, 20, False, False)
        report = {"id": "00000000000000bb", "part": "distill", "every": 5, "state": {"name": "down", "locked": ["sonnet"]}, "usage": None}
        assert served.local("POST", "/v0/reports", report).body["restart"] is True
        assert "run knowr start" in served.local("POST", "/v0/admin/model", {"model": "sonnet"}).body["note"]
        served.local("POST", "/v0/reports", report | {"ending": True})
        key.unlink()
        assert "Distilling can't use sonnet: start the runner with scripts/knowr-runner, which makes its key" in served.local("GET", "/v0/admin/health").body["problems"]
        path.write_text("version: 0\n")
        assert "Distilling uses sonnet, which isn't in models.yaml; choose another model" in served.local("GET", "/v0/admin/health").body["problems"]
    finally:
        key.unlink(missing_ok=True)


@pytest.mark.parametrize(("url", "leaves"), [("http://host.docker.internal:11434/v1", False), ("http://127.0.0.1:9/v1", False), ("http://192.0.2.7:11434/v1", True), ("https://api.example.com/v1", True)])
def test_a_model_beyond_this_computer_says_so(url, leaves):
    assert choice.leaves({"adapter": "openai", "url": url}) is leaves


@pytest.mark.parametrize(("entry", "hosted"), [
    *(({"adapter": "openai", "url": f"{url}/v1"}, False) for url in ("http://host.docker.internal:11434", "http://10.0.0.7:11434", "http://[fd00::7]:11434", "http://den:11434", "http://den.local:11434", "http://den.home.arpa")),
    *(({"adapter": "openai", "url": f"{url}/v1"}, True) for url in ("https://api.example.com", "http://8.8.8.8:11434", "https://den.local.example.com")),
    ({"adapter": "claude-code"}, True), ({"adapter": "command", "command": ["answer"]}, False),
])
def test_a_model_beyond_this_network_is_hosted(entry, hosted):
    assert choice.hosted(entry) is hosted


@pytest.fixture
def hosted(served, models, unchosen):
    """A hosted model that can be chosen, and a second space."""
    path, key = served.root / "data" / "models.yaml", served.root / "data" / "far.key"
    path.write_text(path.read_text() + "  far:\n    adapter: openai\n    url: https://api.example.com/v1\n    model: far-1\n    api_key_file: far.key\n")
    key.write_text("k" * 40 + "\n")
    if "crew" not in served.cli("space", "list").stdout:
        served.cli("space", "create", "crew")
    yield unchosen
    key.unlink()


def test_a_hosted_model_is_sent_only_the_spaces_picked_for_it(served, hosted):
    before, ids = hosted.read_text(), {space: served.space_id(space) for space in ("me", "crew")}
    refused = served.cli("model", "use", "far")
    assert refused.returncode == 1 and "is sent to api.example.com. Pick the spaces it's sent: knowr model use far --space NAME" in refused.stderr and "crew, me" in refused.stderr
    assert "isn't a hosted model" in served.cli("model", "use", "script", "--space", "me").stderr and "nowhere" in served.cli("model", "use", "far", "--space", "nowhere").stderr
    assert hosted.read_text() == before

    used = served.cli("model", "use", "far", "--space", "crew").stdout
    assert "It's sent what's in crew, and in no other space, new ones included.\nIt has no limit on requests a day; " in used
    assert yaml.safe_load(hosted.read_text())["distill"] == {"model": "far", "spaces": [ids["crew"]]}
    assert served.local("GET", "/v0/model").body == {"model": "far", "spaces": [ids["crew"]]}
    shown = served.local("GET", "/v0/admin/health").body["distilling"]
    [far] = [item for item in shown["models"] if item["name"] == "far"]
    assert (far["hosted"], far["to"], shown["problem"]) == (True, "api.example.com", None) and (shown["spaces"]["me"], shown["spaces"]["crew"]) == (False, True)
    assert "distilling crew" in served.cli("model", "list").stdout

    assert served.cli("model", "use", "far").returncode == 0, "it keeps what was picked"
    assert served.local("GET", "/v0/model").body["spaces"] == [ids["crew"]]
    assert served.cli("model", "use", "far", "--space", "me", "--space", "crew").returncode == 0
    assert served.local("GET", "/v0/model").body["spaces"] == [ids["me"], ids["crew"]]
    assert served.cli("model", "use", "script").returncode == 0
    assert "spaces" not in yaml.safe_load(hosted.read_text())["distill"] and served.local("GET", "/v0/model").body == {"model": "script", "spaces": None}
    assert served.cli("model", "use", "far").returncode == 1, "a switch away forgets them"


def test_a_hosted_model_is_sent_no_other_space_by_hand(served, hosted):
    tell(served, STORAGE + "Model case 36.\n")
    for used in ((), ("crew",)):
        if used:
            assert served.cli("model", "use", "far", "--space", *used).returncode == 0
        refused = distill(served, "far", "--all")
        assert refused.returncode == 1 and "me isn't one of the spaces picked for it, so nothing was sent. To pick the ones it's sent: knowr model use far --space me" in refused.stderr
    assert served.cli("model", "use", "far", "--space", "crew").returncode == 0
    assert "Nothing is queued in space crew" in distill(served, "far", "--space", "crew").stdout


def test_a_new_space_isnt_sent_to_a_hosted_model_and_says_so(served, hosted):
    assert "hosted" not in served.cli("space", "create", "before").stdout
    assert served.cli("model", "use", "far", "--space", "crew").returncode == 0
    made = served.cli("space", "create", "after").stdout
    assert "far is a hosted model, so it isn't sent what's in after. To have it distill that too: knowr model use far --space crew --space after." in made
    assert served.local("GET", "/v0/model").body["spaces"] == [served.space_id("crew")]
    added = served.cli("client", "add", "far-codex", "--tool", "codex", "--device", "far-laptop")
    assert "isn't sent what's in far-laptop" in added.stderr and added.stdout.startswith("knowr_")


def test_a_hosted_model_with_no_space_picked_distills_nothing(served, hosted):
    hosted.write_text("version: 0\ndistill:\n  model: far\n")
    assert served.local("GET", "/v0/model").body == {"model": "far", "spaces": []}
    assert any("no space is picked for it, so nothing is distilled" in problem for problem in served.local("GET", "/v0/admin/health").body["problems"])
    hosted.write_text("version: 0\ndistill:\n  model: far\n  spaces: [s_000000000000]\n")
    assert served.local("GET", "/v0/model").body["spaces"] == [], "a space that's gone counts for nothing"


def test_the_watcher_switches_models(served, models, unchosen):
    """It stops for the new choice, and the one that starts next, as Docker would start it, uses it."""
    assert served.cli("model", "use", "script").returncode == 0
    command = [KNOWR, "distill", "--watch", "--interval", "1"]
    process = subprocess.Popen(command, env=served.env, stdout=subprocess.PIPE, text=True)
    try:
        assert "with script every 1s" in process.stdout.readline()
        assert served.cli("model", "use", "failing").returncode == 0
        assert process.wait(timeout=20) == distill_watch.STALE_EXIT
        process.stdout.close()
        process = subprocess.Popen(command, env=served.env, stdout=subprocess.PIPE, text=True)
        assert "with failing every 1s" in process.stdout.readline()
    finally:
        process.kill()
        process.stdout.close()


def test_the_watcher_runs_until_asked_to_stop(served, models, unchosen):
    assert served.cli("model", "use", "script").returncode == 0
    process = subprocess.Popen([KNOWR, "distill", "--watch", "--interval", "1"], env=served.env, stdout=subprocess.PIPE, text=True)
    try:
        first = process.stdout.readline()
        assert "distilling queued changes in space me with script every 1s" in first
        process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=10) == 0
        assert process.stdout.read().rstrip().endswith("stopping on request")
    finally:
        process.kill()
        process.stdout.close()


def test_mounts_lists_the_files_knowr_distill_needs(served, fake, models):
    assert served.cli("distill", "--mounts").stdout == "models.yaml\n"
    keyed(served, fake, api_key_file="keys/../keys/fake.key")
    assert served.cli("distill", "--mounts").stdout == "models.yaml\nkeys/fake.key\n"
    path = served.root / "data" / "models.yaml"
    path.write_text(path.read_text().replace("keys/../keys/fake.key", "/etc/fake.key"))
    assert served.cli("distill", "--mounts").stdout == "models.yaml\n"
    refused = served.cli("model", "use", "keyed")
    assert refused.returncode == 1 and "key file /etc/fake.key isn't in the data folder" in refused.stderr


def test_model_list_never_shows_a_key(served, models):
    served.env["FAKE_MODEL_KEY"] = "secret-looking-value"
    try:
        result = served.cli("model", "list")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["NAME", "ADAPTER", "MODEL", "WHERE", "KEY", "USED", "FOR"]
    assert "FAKE_MODEL_KEY (set)" in result.stdout and "secret-looking-value" not in result.stdout
    assert any(line.startswith("script") and "answer.sh" in line for line in lines)


def test_a_tool_needs_only_an_adapter_and_a_model(served, models):
    path = served.root / "data" / "models.yaml"
    path.write_text("version: 0\nmodels:\n  sonnet:\n    adapter: claude-code\n    model: claude-sonnet-5-6\n    daily_limit: 200\n")
    entry = backends.load_file(path)["sonnet"]
    assert (entry["url"], entry["api_key_file"], entry["daily_limit"], entry["timeout"]) == ("http://host.docker.internal:8766/v1", str(path.parent / "runner.key"), 200, 900)
    [_, _, row] = served.cli("model", "list").stdout.splitlines()
    assert row.split()[:4] == ["sonnet", "claude-code", "claude-sonnet-5-6", "http://host.docker.internal:8766/v1"] and row.endswith("runner.key (missing)")
    assert served.cli("distill", "--mounts").stdout == "models.yaml\nrunner.key\n"
    refused = served.cli("model", "use", "sonnet")
    assert refused.returncode == 1 and "sonnet can't distill yet: start the runner with scripts/knowr-runner" in refused.stderr


@pytest.mark.parametrize(("lines", "error"), [
    ("adapter: claude-code\n    model: m\n    url: http://x/v1", "url"),
    ("adapter: claude-code\n    model: --bad", "a model name"),
    ("adapter: claude-code", "model"),
    ("adapter: openai\n    model: m", "url"),
])  # fmt: skip
def test_a_mistake_in_a_model_entry_is_named(tmp_path, lines, error):
    path = tmp_path / "models.yaml"
    path.write_text(f"version: 0\nmodels:\n  bad:\n    {lines}\n")
    with pytest.raises(FileError) as caught:
        backends.load_file(path)
    assert error in caught.value.message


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


def test_work_lines_are_a_parts_lines_or_each_sources_changed_lines():
    text = "1: # Storage\n2: The pool is tank.\n3: \n4: It scrubs on Sundays.\n"
    sheet = {"sources": [{"ref": "s1", "text": text}, {"ref": "s2", "text": "1: Old.\n2: New: yes.\n", "changed": [[2, 2]]}]}
    whole = [("s1", 1, "# Storage"), ("s1", 2, "The pool is tank."), ("s1", 3, ""), ("s1", 4, "It scrubs on Sundays."), ("s2", 2, "New: yes.")]
    assert answers.work_lines(sheet, None) == whole
    assert answers.work_lines(sheet, [{"source": "s1", "from": 3, "to": 4}]) == [("s1", 3, ""), ("s1", 4, "It scrubs on Sundays.")]


def test_a_split_worksheet_is_asked_for_a_part_at_a_time(monkeypatch):
    text = "1: # Storage\n2: The pool is tank.\n3: ## Scrubs\n4: It scrubs on Sundays.\n"
    sheet = {
        "schema": "knowr.worksheet/0", "worksheet": "w00000000", "space": "me: Home.", "instructions": "interpret/0.11", "today": "2026-12-14",
        "sources": [{"ref": "s1", "raw": "raw/x.md", "origin": "tell via cli", "note": None, "text": text}],
        "pages": [], "claims": [], "truncated": False,
        "parts": [[{"source": "s1", "from": 1, "to": 2}], [{"source": "s1", "from": 3, "to": 4}]],
    }  # fmt: skip
    page = {"op": "create_page", "page": "pages/reference/storage.md", "kind": "reference", "title": "Storage", "sections": ["Pools"], "keywords": None}

    def claim(words, line):
        return {"op": "add_claim", "page": "pages/reference/storage.md", "section": "Pools", "text": words,
                "sources": [{"source": "s1", "from": line, "to": line}], "valid_from": None, "valid_until": None}  # fmt: skip

    skip = {"source": "s1", "from": 3, "to": 3, "reason": "not_durable", "note": "x"}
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
            return {"status": "waiting", "approvals": "waiting (review)"}

    monkeypatch.setattr(answers, "asker", lambda name, entry: complete)
    service = Service()
    outcome = answers.distill(service, "me", "fake", {"adapter": "command"}, "p1", "Guide.", {"type": "object"})
    assert (outcome.status, outcome.tries, outcome.operations) == ("waiting", 2, 3)
    assert [len(messages) for messages in sent] == [2, 4, 2, 4]
    assert sent[1][3]["content"] == 'That answer had no "operations" list. Answer again with only the JSON object.'
    first, second = sent[0][1]["content"], sent[2][1]["content"]
    assert "2: The pool is tank." in first and "3: ## Scrubs" not in first and "This is part 1: s1 lines 1 to 2." in first
    assert "3: ## Scrubs" in second and "1: # Storage" not in second and "This is part 2: s1 lines 3 to 4." in second
    assert '"path": "pages/reference/storage.md"' in second and "earlier parts create" in second
    assert sent[3][:3] == [*sent[2], {"role": "assistant", "content": json.dumps(replies[2])}]
    shown = json.loads(sent[3][3]["content"].split("\n", 1)[1].rsplit("\n", 1)[0])
    assert shown == [{"index": 0, "field": "text", "message": "vague"}, {"index": None, "field": "skipped[0].note", "message": "no note"}]
    joined, fixed = service.bodies[1], service.bodies[2]
    assert (joined["summary"], len(joined["operations"]), joined["skipped"], joined["worksheet"]) == ("Storage pool", 3, [skip], "w00000000")
    assert fixed["operations"][2]["text"] == "The pool scrubs on Sundays." and fixed["skipped"] == []


def test_a_model_on_this_computer_that_cant_be_found_says_how_to_reach_it(tmp_path, monkeypatch):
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
def test_answers_without_operations_leave_the_change_queued_without_crashing(served, fake, models, answer):
    change = tell(served, STORAGE + f"Model case shapes {len(answer)}.\n")
    fake.answers += [json.dumps(answer)] * 12
    served.env["FAKE_MODEL_KEY"] = "x"
    try:
        result = distill(served, "fake")
    finally:
        del served.env["FAKE_MODEL_KEY"]
    assert result.returncode == 1 and "Traceback" not in result.stderr, result.stderr
    assert result.stdout.startswith(f"{change}: still queued")
    assert [item["status"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"]] == ["queued"]


def test_a_body_with_a_worksheet_is_a_submission_even_without_operations(served):
    change = tell(served, STORAGE + "Model case no operations.\n")
    sheet = served.local("POST", "/v0/s/me/distill", {"change": change}).body
    answer = served.local("POST", "/v0/s/me/distill", {"worksheet": sheet["worksheet"], "summary": "x", "skipped": []})
    assert answer.status == 200 and answer.body["status"] == "invalid"
    assert any("operations" in problem["message"] or problem["field"] == "operations" for problem in answer.body["problems"])


@pytest.mark.parametrize("loaded,found", [
    ([], {"memory": 0, "gpu": 0, "disk": 800}),
    ([{"model": "other:1b", "size": 5, "size_vram": 5}], {"memory": 0, "gpu": 0, "disk": 800}),
    ([{"model": "small:latest", "size": 900, "size_vram": 600}, {"model": "other:1b", "size": 5, "size_vram": 5}], {"memory": 900, "gpu": 600, "disk": 800}),
    ([{"model": "small", "size": 900}], {"memory": 900, "gpu": 0, "disk": 800}),
])  # fmt: skip
def test_ollama_says_how_much_memory_and_disk_a_model_uses(monkeypatch, loaded, found):
    answers = {"ps": loaded, "tags": [{"model": "small:latest", "size": 800}, {"model": "other:1b", "size": 4}]}
    asked = []

    def urlopen(url, timeout):
        asked.append(url)
        return io.BytesIO(json.dumps({"models": answers[url.rpartition("/")[2]]}).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    assert backends.memory({"url": "http://localhost:11434/v1", "model": "small"}) == found
    assert asked == ["http://localhost:11434/api/ps", "http://localhost:11434/api/tags"]


def test_the_time_spent_waiting_for_models_counts_the_answer_in_progress():
    now = [100.0]
    waited = backends.Waited(lambda: now[0])
    assert waited() == 0
    with waited.waiting():
        now[0] += 4
        assert waited() == 4
    now[0] += 50
    assert waited() == 4
    with pytest.raises(backends.ModelError), waited.waiting():
        now[0] += 2
        raise backends.ModelError("no answer")
    assert waited() == 6


@pytest.mark.parametrize("answer", [b"<html>", b"[]", b"{}", 404])
def test_a_server_that_isnt_ollama_is_told_apart_from_one_that_doesnt_answer(monkeypatch, answer):
    def fail(error):
        def urlopen(url, timeout):
            raise error

        return urlopen

    refused = urllib.error.HTTPError("http://localhost:9/api/ps", 404, "Not Found", None, None)
    monkeypatch.setattr(urllib.request, "urlopen", fail(refused) if answer == 404 else lambda url, timeout: io.BytesIO(answer))
    entry = {"url": "http://localhost:9/v1", "model": "small"}
    with pytest.raises(backends.ModelError, match="isn't Ollama"):
        backends.memory(entry)
    for error in (urllib.error.URLError("refused"), TimeoutError(), urllib.error.HTTPError("http://localhost:9/api/ps", 503, "Busy", None, None)):
        monkeypatch.setattr(urllib.request, "urlopen", fail(error))
        assert backends.memory(entry) is None


def test_the_watcher_defrags_after_everything_else(monkeypatch):
    class Listing:
        def get(self, *path, **options):
            return {"text": "", "changes": [{"change": change, "head": "h", "status": "queued", "origins": [origin]} for change, origin in (("c1", "told via defrag"), ("c2", "told via mcp"))]}

    seen = []

    def record(client, space, name, entry, change, *rest, **options):
        seen.append(change)
        raise ServiceError(500, "not now")

    monkeypatch.setattr(distill_watch, "distill", record)
    distill_watch.watch(Listing(), "me", "script", {"adapter": "command", "command": ["true"]}, io.StringIO(), sleep=lambda seconds: None, cycles=1)
    assert seen == ["c2", "c1"]
