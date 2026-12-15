"""knowr digest --watch: which pending proposals the watcher digests, when it waits, and when it stops."""

import io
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
        return Outcome(proposal, status, 1, 0 if status == "pending" else 2, 0.5, "held (review)" if status == "held" else "not checked")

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
