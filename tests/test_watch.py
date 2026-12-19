"""knowr digest --watch: which pending proposals the watcher digests, when it waits, and when it stops."""

import io
import json
import os
import threading
from datetime import datetime

import pytest

from knowr import models
from knowr.client import Unreachable
from knowr.models import STALE_EXIT, ModelError, Outcome

ENTRY = {"adapter": "command", "command": ["true"], "daily_limit": None}
NOON = datetime(2026, 12, 13, 12).timestamp()


class FakeClient:
    """The proposals listing and the schema calls, with each pending proposal's head."""

    def __init__(self, **pending: str):
        self.pending = dict(pending)
        self.down = False

    def get(self, *parts):
        if parts[0] == "schema":
            return {"text": "the guide"} if parts[1] == "instructions" else {"type": "object"}
        if self.down:
            raise Unreachable("can't reach knowr at /run/knowr/knowr.sock")
        return {"proposals": [{"proposal": proposal, "head": head, "status": "pending"} for proposal, head in self.pending.items()]}


@pytest.fixture
def digests(monkeypatch):
    """Replaces the digest of one proposal: each proposal's answer comes from a table, and every call is recorded."""
    calls, table = [], {}

    def digest(client, space, name, entry, proposal, guide, schema, before_call=None):
        calls.append(proposal)
        answer = table.get(proposal, {})
        for _ in range(answer.get("requests", 1)):
            before_call()
        if callable(answer.get("then")):
            answer["then"]()
        if "error" in answer:
            raise ModelError(answer["error"])
        status = answer.get("status", "held")
        if status != "pending":
            client.pending.pop(proposal, None)
        detail = "held (review)" if status == "held" else "not checked"
        return Outcome(proposal, status, 1, 0 if status == "pending" else 2, 0.5, detail, answer.get("replies", []), answer.get("submissions", []))

    monkeypatch.setattr(models, "digest", digest)
    return calls, table


def run(client, entry=ENTRY, **options):
    out = io.StringIO()
    options.setdefault("sleep", lambda seconds: None)
    code = models.watch(client, "me", "m", entry, out, **options)
    return code, out.getvalue()


def test_a_proposal_whose_tries_run_out_waits_until_it_changes(digests):
    calls, table = digests
    client = FakeClient(p1="h1", p2="h2")
    table["p2"] = {"status": "pending"}
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            client.pending["p2"] = "h3"

    code, out = run(client, sleep=sleep, cycles=3, interval=30)
    assert code == 0 and calls == ["p1", "p2", "p2"] and sleeps == [30, 30]
    assert "p1: held by m in 1 try, 2 operations, 0.5s: held (review)" in out
    assert out.count("p2: still pending after 1 try by m, 0.5s; it waits until it changes: not checked") == 2
    assert "every 30s" in out.splitlines()[0]


def test_a_failing_backend_ends_the_round_and_is_logged_once(digests):
    calls, table = digests
    client = FakeClient(p1="h1")
    table["p1"] = {"error": "m: can't reach http://host.docker.internal:8766/v1: Connection refused"}
    code, out = run(client, cycles=3)
    assert calls == ["p1", "p1", "p1"]
    assert out.count("p1: still pending: m: can't reach") == 1


def test_a_proposal_the_backend_failed_on_goes_last(digests):
    calls, table = digests
    client = FakeClient(p1="h1", p2="h2")
    table["p1"] = {"error": "m: the command exited with 1"}
    run(client, cycles=2)
    assert calls == ["p1", "p2", "p1"]


def test_the_daily_limit_counts_requests_and_starts_again_the_next_day(digests):
    calls, table = digests
    client = FakeClient(p1="h1", p2="h2", p3="h3")
    for proposal in ("p1", "p2", "p3"):
        table[proposal] = {"requests": 2}
    times = iter([NOON, NOON + 600, NOON + 86400])
    code, out = run(client, {**ENTRY, "daily_limit": 3}, clock=lambda: next(times), cycles=3)
    assert calls == ["p1", "p2", "p2", "p3"]
    assert "at most 3 requests a day" in out.splitlines()[0]
    assert out.count("m has had its 3 requests for today; the rest wait until tomorrow") == 2
    assert list(client.pending) == ["p3"]


def test_losing_knowr_keeps_what_the_watcher_remembers(digests):
    calls, table = digests
    client = FakeClient(p1="h1")
    table["p1"] = {"status": "pending"}
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        client.down = len(sleeps) == 1

    code, out = run(client, sleep=sleep, cycles=3)
    assert calls == ["p1"]
    assert out.count("can't list the proposals: can't reach knowr") == 1


def test_a_changed_models_file_stops_the_watcher_so_docker_starts_it_again(digests):
    calls, _ = digests
    checks = iter([False, True])
    code, out = run(FakeClient(p1="h1", p2="h2"), changed=lambda: next(checks), cycles=5)
    assert code == STALE_EXIT and calls == ["p1", "p2"]
    assert "models.yaml changed; stopping so Docker starts the watcher with it" in out


def test_stopping_waits_for_the_proposal_in_progress(digests):
    calls, table = digests
    stop = threading.Event()
    table["p1"] = {"then": stop.set}
    code, out = run(FakeClient(p1="h1", p2="h2"), stop=stop)
    assert code == 0 and calls == ["p1"]
    assert "p1: held by m" in out and out.rstrip().endswith("stopping on request")


def test_a_failed_digest_is_saved_for_a_person_and_removed_once_it_digests(digests, tmp_path):
    calls, table = digests
    client = FakeClient(p1234abcd="h1", p5678efgh="h2")
    reply = {"part": 0, "stopped": True, "tokens": 16384, "text": '{"operations": ['}
    problems = [{"index": 3, "field": "text", "message": "not in the cited lines"}]
    table["p1234abcd"] = {"status": "pending", "replies": [reply], "submissions": [{"operations": 4, "problems": problems}]}
    code, out = run(client, cycles=1, keep=tmp_path, clock=lambda: NOON)
    assert code == 0 and sorted(path.name for path in tmp_path.iterdir()) == ["p1234abcd.json"]
    saved = tmp_path / "p1234abcd.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    record = json.loads(saved.read_text())
    assert (record["space"], record["proposal"], record["model"], record["detail"]) == ("me", "p1234abcd", "m", "not checked")
    assert record["replies"] == [reply] and record["submissions"] == [{"operations": 4, "problems": problems}]
    assert record["finished"].startswith("2026-12-13T12:00:00")
    assert '{"operations": [' not in out
    table["p1234abcd"] = {}
    client.pending["p1234abcd"] = "h3"
    run(client, cycles=1, keep=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_only_the_newest_failed_digests_are_kept(digests, tmp_path, monkeypatch):
    calls, table = digests
    monkeypatch.setattr(models, "KEEP_FAILED", 2)
    for name, age in (("paaaaaaaa.json", 2000), ("pbbbbbbbb.json", 1000)):
        (tmp_path / name).write_text("{}")
        os.utime(tmp_path / name, (NOON - age, NOON - age))
    (tmp_path / "notes.txt").write_text("mine")
    table["p1234abcd"] = {"status": "pending"}
    run(FakeClient(p1234abcd="h1"), cycles=1, keep=tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["notes.txt", "p1234abcd.json", "pbbbbbbbb.json"]


def test_a_proposal_that_isnt_a_proposal_id_is_never_saved(tmp_path):
    outcome = Outcome("../escape", "pending", 1, 0, 0.5, "not checked")
    models.save_failed(tmp_path / "failed", "me", "m", outcome, datetime.fromtimestamp(NOON))
    models.forget_failed(tmp_path, "../escape")
    assert list(tmp_path.iterdir()) == []


def test_a_folder_it_cant_write_is_logged_and_the_watcher_goes_on(digests, tmp_path):
    calls, table = digests
    table["p1234abcd"] = {"status": "pending"}
    code, out = run(FakeClient(p1234abcd="h1", p5678efgh="h2"), cycles=1, keep=tmp_path / "missing")
    assert code == 0 and calls == ["p1234abcd", "p5678efgh"]
    assert f"p1234abcd: can't save or remove its failed replies in {tmp_path / 'missing'}: No such file or directory" in out


def test_with_spaces_each_round_covers_every_space(monkeypatch):
    pending = {"me": {"pa1": "h1"}, "crew": {"pa1": "h2", "pb2": "h3"}}
    calls = []

    class SpacesClient:
        def get(self, *parts):
            if parts[0] == "schema":
                return {"text": "the guide"} if parts[1] == "instructions" else {"type": "object"}
            return {"proposals": [{"proposal": proposal, "head": head, "status": "pending"} for proposal, head in pending[parts[2]].items()]}

    def digest(client, space, name, entry, proposal, guide, schema, before_call=None):
        calls.append(f"{space}/{proposal}")
        pending[space].pop(proposal)
        return Outcome(proposal, "merged", 1, 1, 0.5, "merged (auto)", [], [])

    monkeypatch.setattr(models, "digest", digest)
    out = io.StringIO()
    code = models.watch(SpacesClient(), "me", "m", ENTRY, out, sleep=lambda seconds: None, cycles=2, spaces=lambda: ["crew", "me"])
    assert code == 0 and sorted(calls) == ["crew/pa1", "crew/pb2", "me/pa1"]
    lines = out.getvalue().splitlines()
    assert lines[0].endswith("digesting pending proposals in every space with m every 60s")
    assert any(line.endswith("crew/pb2: merged by m in 1 try, 1 operation, 0.5s: merged (auto)") for line in lines)


def test_an_unexpected_error_fails_one_proposal_and_the_watcher_goes_on(digests):
    calls, table = digests
    client = FakeClient(pa1="h1", pb2="h2")

    def broken():
        raise KeyError("status")

    table["pa1"] = {"then": broken}
    code, out = run(client, cycles=1)
    assert code == 0 and "pb2" in calls and "pb2" not in client.pending
    assert "pa1: still pending after an unexpected error, KeyError: 'status'; the watcher goes on" in out
    assert "Traceback" in out
