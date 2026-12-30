"""knowr distill --watch: which queued changes the watcher distills, when it waits, and when it stops."""

import io
import json
import os
import threading
from datetime import datetime

import pytest

from knowr import distill_watch
from knowr.client import ServiceError, Unreachable
from knowr.answers import Outcome
from knowr.models import ModelError
from knowr.distill_watch import STALE_EXIT

ENTRY = {"adapter": "command", "command": ["true"], "daily_limit": None}
NOON = datetime(2026, 12, 13, 12).timestamp()


class FakeClient:
    """The changes listing and the schema calls, with each queued change's head."""

    def __init__(self, **queued: str):
        self.queued = dict(queued)
        self.down = False

    def get(self, *parts):
        if parts[0] in ("schema", "prompts"):
            return {"text": "the prompt"} if parts[0] == "prompts" else {"type": "object"}
        if self.down:
            raise Unreachable("can't reach knowr at /run/knowr/knowr.sock")
        return {"changes": [{"change": change, "head": head, "status": "queued"} for change, head in self.queued.items()]}


@pytest.fixture
def distills(monkeypatch):
    """Replaces the distill run of one change: each change's answer comes from a table, and every call is recorded."""
    calls, table = [], {}

    def distill(client, space, name, entry, change, prompt, schema, before_call=None):
        calls.append(change)
        answer = table.get(change, {})
        for _ in range(answer.get("requests", 1)):
            before_call()
        if callable(answer.get("then")):
            answer["then"]()
        if answer.get("again"):
            before_call()
        if "refused" in answer:
            raise ServiceError(409, answer["refused"])
        if "error" in answer:
            raise ModelError(answer["error"])
        status = answer.get("status", "waiting")
        if status != "queued":
            client.queued.pop(change, None)
        detail = "waiting (review)" if status == "waiting" else "not checked"
        return Outcome(change, status, 1, 0 if status == "queued" else 2, 0.5, detail, answer.get("replies", []), answer.get("submissions", []), answer.get("failed", {}))

    monkeypatch.setattr(distill_watch, "distill", distill)
    return calls, table


def run(client, entry=ENTRY, **options):
    out = io.StringIO()
    options.setdefault("sleep", lambda seconds: None)
    code = distill_watch.watch(client, "me", "m", entry, out, **options)
    return code, out.getvalue()


def test_it_waits_until_its_model_is_ready(distills):
    calls, _ = distills
    answers = ["m: can't read the key file", "m: can't read the key file", None]
    state = {}
    code, out = run(FakeClient(p1="h1"), cycles=4, ready=lambda: answers.pop(0), report=lambda **values: state.update(values), locked=["other"])
    assert code == 0 and calls == ["p1"] and answers == []
    assert out.count("can't read the key file") == 1 and state["problem"] is None and state["locked"] == ["other"]


def test_a_change_whose_tries_run_out_waits_until_it_changes(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2")
    table["p2"] = {"status": "queued"}
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) == 2:
            client.queued["p2"] = "h3"

    code, out = run(client, sleep=sleep, cycles=3, interval=30)
    assert code == 0 and calls == ["p1", "p2", "p2"] and sleeps == [30, 30]
    assert "p1: waiting by m in 1 try, 2 operations, 0.5s: waiting (review)" in out
    assert out.count("p2: still queued after 1 try by m, 0.5s; it waits until it changes: not checked") == 2
    assert "every 30s" in out.splitlines()[0]


def test_it_reports_what_it_works_on_and_how_each_change_went(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2", p3="h3")
    table["p1"] = {"requests": 2, "replies": [{"tokens": 30}, {"tokens": None}], "failed": {"length": 2}}
    table["p2"] = {"status": "queued", "failed": {"length": 1, "missed": 4}}
    table["p3"] = {"error": "m: the command exited with 1"}
    state, working = {}, []

    def report(**values):
        state.update(values)
        if values.get("working"):
            working.append((values["working"]["change"], values["working"]["requests"]))

    run(client, {**ENTRY, "daily_limit": 9}, report=report, cycles=1)
    assert working == [("p1", 0), ("p1", 1), ("p1", 2), ("p2", 0), ("p2", 1), ("p3", 0), ("p3", 1)]
    assert (state["name"], state["model"], state["space"], state["used"], state["limit"]) == ("m", "true", "me", 4, 9)
    assert state["totals"] == {"applied": 0, "waiting": 1, "queued": 1, "seconds": 1.0, "tokens": 30, "failed": {"length": 3, "missed": 4}}
    assert [(item["change"], item["status"], item["failed"]) for item in state["runs"]] == [("p2", "queued", {"length": 1, "missed": 4}), ("p1", "waiting", {"length": 2})]
    assert state["working"] is None and state["given_up"] == 1
    assert state["problem"] == "p3: still queued: m: the command exited with 1"


def test_a_pause_waits_after_the_change_in_progress_and_a_resume_goes_on(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2")
    state = {"paused": False}
    table["p1"] = {"then": lambda: state.update(paused=True)}
    seen = []

    def sleep(seconds):
        seen.append(list(calls))
        state["paused"] = len(seen) < 2

    code, out = run(client, sleep=sleep, cycles=3, paused=lambda: state["paused"])
    assert seen == [["p1"], ["p1"], ["p1", "p2"]][: len(seen)] and calls == ["p1", "p2"]
    assert [line.split(" ", 1)[1] for line in out.splitlines() if line.endswith(("paused", "resumed"))] == ["paused", "resumed"]


def test_a_change_it_gave_up_on_is_tried_again_first_when_asked(distills):
    calls, table = distills
    client = FakeClient(p1="h1")
    table["p1"] = {"status": "queued"}
    asked, state = [], {}

    def sleep(seconds):
        assert [item["change"] for item in state["failures"]] == ["p1"] and state["given_up"] == 1
        client.queued |= {"p0": "h0", "p2": "h2"}
        client.queued["p1"] = client.queued.pop("p1")
        table["p1"] = {}
        asked.append(("me", "p1"))

    def again():
        found = set(asked)
        asked.clear()
        return found

    run(client, sleep=sleep, cycles=2, retry=again, report=lambda **values: state.update(values))
    assert calls == ["p1", "p1", "p0", "p2"]
    assert (state["given_up"], state["failures"]) == (0, [])


def test_a_change_asked_for_during_a_round_goes_next_and_waits_out_a_pause(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2", p3="h3")
    asked, state = [], {"paused": False}
    table["p1"] = {"status": "queued"}

    def then():
        asked.append(("me", "p1"))
        table["p1"] = {}
        state["paused"] = True

    table["p2"] = {"then": then}

    def again():
        found = set(asked)
        asked.clear()
        return found

    run(client, sleep=lambda seconds: state.update(paused=False), cycles=2, retry=again, paused=lambda: state["paused"])
    assert calls == ["p1", "p2", "p1", "p3"]


def test_what_it_says_about_a_failed_change_is_only_counts(distills):
    calls, table = distills
    problems = [
        {"index": 4, "field": "text", "message": "not in the cited lines: cellar"},
        {"index": 4, "field": "sources[0]", "message": "cellar"},
        {"index": 7, "field": "text", "message": "cellar"},
        {"index": None, "field": "skipped[8]", "message": "lines 15 to 15 aren't within s4"},
        {"index": None, "field": "skipped[8].note", "message": "cellar"},
        {"index": None, "field": "summary", "message": "cellar"},
    ]
    table["p1"] = {"status": "queued", "submissions": [{"operations": 9, "problems": []}, {"operations": 9, "problems": problems}]}
    table["p2"] = {"status": "queued"}
    state = {}
    run(FakeClient(p1="h1", p2="h2"), report=lambda **values: state.update(values), cycles=1)
    first, second = state["failures"]
    assert {key: first[key] for key in ("space", "change", "tries", "operations", "skipped", "other")} == {"space": "me", "change": "p1", "tries": 1, "operations": 2, "skipped": 1, "other": 1}
    assert (second["operations"], second["skipped"], second["other"]) == (0, 0, 0)
    assert "cellar" not in str(state)


def test_a_new_interval_is_used_from_the_next_wait(distills):
    sleeps, state, paces = [], {}, [None, 300, 300, 45]
    _, out = run(FakeClient(), sleep=sleeps.append, cycles=5, interval=60, pace=lambda: paces.pop(0), report=lambda **values: state.update(values))
    assert sleeps == [60, 300, 300, 45] and state["interval"] == 45
    assert out.count("checking every 300s") == 1 and "checking every 45s" in out


def test_a_restart_comes_after_the_change_in_progress(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2")
    told = []
    table["p1"] = {"then": lambda: told.append(True)}
    code, out = run(client, restart=lambda: bool(told))
    assert code == STALE_EXIT and calls == ["p1"] and "told to restart" in out


@pytest.mark.parametrize("how", [{"again": True}, {"refused": "change p1 changed or closed since worksheet w1"}], ids=["before the next request", "after the last answer"])
@pytest.mark.parametrize("now", [{"p2": "h2"}, {"p1": "h9", "p2": "h2"}], ids=["closed", "changed"])
def test_a_change_replaced_while_its_distilled_is_left_and_isnt_a_problem(distills, how, now):
    calls, table = distills
    client = FakeClient(p1="h1")
    table["p1"] = {"then": lambda: (client.queued.clear(), client.queued.update(now), table.pop("p1")), **how}
    state, problems = {}, []

    def report(**values):
        state.update(values)
        problems.append(values.get("problem"))

    code, out = run(client, {**ENTRY, "daily_limit": 9}, report=report, cycles=2)
    assert code == 0 and sorted(calls) == sorted(["p1", *now])
    assert out.count("p1: changed or closed while it was distilled, so this run stopped") == 1
    assert not any(problems) and state["given_up"] == 0 and state["used"] == 1 + len(now)
    assert [run["change"] for run in state["runs"]] == list(reversed(now)) and state["working"] is None


def test_a_refused_change_that_wasnt_replaced_is_a_problem(distills):
    _, table = distills
    table["p1"] = {"refused": "worksheet w1 has had its 3 tries"}
    state = {}
    run(FakeClient(p1="h1"), report=lambda **values: state.update(values), cycles=1)
    assert state["problem"] == "p1: still queued: worksheet w1 has had its 3 tries"


def test_a_problem_with_a_change_ends_when_the_change_is_gone(distills):
    client, reports = FakeClient(p1="a"), []
    distills[1]["p1"] = {"refused": "not now"}
    run(client, cycles=2, sleep=lambda _: client.queued.clear(), report=lambda **values: reports.append(values))
    problems = [report["problem"] for report in reports if "problem" in report]
    assert "not now" in problems[0] and problems[-1] is None


def test_a_failing_model_ends_the_round_and_is_logged_once(distills):
    calls, table = distills
    client = FakeClient(p1="h1")
    table["p1"] = {"error": "m: can't reach http://host.docker.internal:8766/v1: Connection refused"}
    code, out = run(client, cycles=3)
    assert calls == ["p1", "p1", "p1"]
    assert out.count("p1: still queued: m: can't reach") == 1


def test_a_change_the_model_failed_on_goes_last(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2")
    table["p1"] = {"error": "m: the command exited with 1"}
    run(client, cycles=2)
    assert calls == ["p1", "p2", "p1"]


def test_the_daily_limit_counts_requests_and_starts_again_the_next_day(distills):
    calls, table = distills
    client = FakeClient(p1="h1", p2="h2", p3="h3")
    for change in ("p1", "p2", "p3"):
        table[change] = {"requests": 2}
    times = iter([NOON, NOON + 600, NOON + 86400])
    code, out = run(client, {**ENTRY, "daily_limit": 3}, clock=lambda: next(times), cycles=3)
    assert calls == ["p1", "p2", "p2", "p3"]
    assert "at most 3 requests a day" in out.splitlines()[0]
    assert out.count("m has had its 3 requests for today; the rest wait until tomorrow") == 2
    assert list(client.queued) == ["p3"]


def test_losing_knowr_keeps_what_the_watcher_remembers(distills):
    calls, table = distills
    client = FakeClient(p1="h1")
    table["p1"] = {"status": "queued"}
    sleeps = []

    def sleep(seconds):
        sleeps.append(seconds)
        client.down = len(sleeps) == 1

    code, out = run(client, sleep=sleep, cycles=3)
    assert calls == ["p1"]
    assert out.count("can't list the changes: can't reach knowr") == 1


def test_a_changed_models_file_stops_the_watcher_so_docker_starts_it_again(distills):
    calls, _ = distills
    checks = iter([False, True])
    code, out = run(FakeClient(p1="h1", p2="h2"), changed=lambda: next(checks), cycles=5)
    assert code == STALE_EXIT and calls == ["p1", "p2"]
    assert "models.yaml changed; stopping so Docker starts the watcher with it" in out


def test_stopping_waits_for_the_change_in_progress(distills):
    calls, table = distills
    stop = threading.Event()
    table["p1"] = {"then": stop.set}
    code, out = run(FakeClient(p1="h1", p2="h2"), stop=stop)
    assert code == 0 and calls == ["p1"]
    assert "p1: waiting by m" in out and out.rstrip().endswith("stopping on request")


def test_a_failed_distill_is_saved_for_a_person_and_removed_once_it_distills(distills, tmp_path):
    calls, table = distills
    client = FakeClient(c1234abcd="h1", c5678efgh="h2")
    reply = {"part": 0, "stopped": True, "tokens": 16384, "text": '{"operations": ['}
    problems = [{"index": 3, "field": "text", "message": "not in the cited lines"}]
    table["c1234abcd"] = {"status": "queued", "replies": [reply], "submissions": [{"operations": 4, "problems": problems}]}
    code, out = run(client, cycles=1, keep=tmp_path, clock=lambda: NOON)
    assert code == 0 and sorted(path.name for path in tmp_path.iterdir()) == ["c1234abcd.json"]
    saved = tmp_path / "c1234abcd.json"
    assert saved.stat().st_mode & 0o777 == 0o600
    record = json.loads(saved.read_text())
    assert (record["space"], record["change"], record["model"], record["detail"]) == ("me", "c1234abcd", "m", "not checked")
    assert record["replies"] == [reply] and record["submissions"] == [{"operations": 4, "problems": problems}]
    assert record["finished"].startswith("2026-12-13T12:00:00")
    assert '{"operations": [' not in out
    table["c1234abcd"] = {}
    client.queued["c1234abcd"] = "h3"
    run(client, cycles=1, keep=tmp_path)
    assert list(tmp_path.iterdir()) == []


def test_only_the_newest_failed_runs_are_kept(distills, tmp_path, monkeypatch):
    calls, table = distills
    monkeypatch.setattr(distill_watch, "KEEP_FAILED", 2)
    for name, age in (("caaaaaaaa.json", 2000), ("cbbbbbbbb.json", 1000)):
        (tmp_path / name).write_text("{}")
        os.utime(tmp_path / name, (NOON - age, NOON - age))
    (tmp_path / "notes.txt").write_text("mine")
    table["c1234abcd"] = {"status": "queued"}
    run(FakeClient(c1234abcd="h1"), cycles=1, keep=tmp_path)
    assert sorted(path.name for path in tmp_path.iterdir()) == ["c1234abcd.json", "cbbbbbbbb.json", "notes.txt"]


def test_a_change_that_isnt_a_change_id_is_never_saved(tmp_path):
    outcome = Outcome("../escape", "queued", 1, 0, 0.5, "not checked")
    distill_watch.save_failed(tmp_path / "failed", "me", "m", outcome, datetime.fromtimestamp(NOON))
    distill_watch.forget_failed(tmp_path, "../escape")
    assert list(tmp_path.iterdir()) == []


def test_a_folder_it_cant_write_is_logged_and_the_watcher_goes_on(distills, tmp_path):
    calls, table = distills
    table["c1234abcd"] = {"status": "queued"}
    code, out = run(FakeClient(c1234abcd="h1", c5678efgh="h2"), cycles=1, keep=tmp_path / "missing")
    assert code == 0 and calls == ["c1234abcd", "c5678efgh"]
    assert f"c1234abcd: can't save or remove its failed replies in {tmp_path / 'missing'}: No such file or directory" in out


def test_with_spaces_each_round_covers_every_space(monkeypatch):
    queued = {"s_m": {"pa1": "h1"}, "s_c": {"pa1": "h2", "pb2": "h3"}}
    calls = []

    class SpacesClient:
        def get(self, *parts):
            if parts[0] in ("schema", "prompts"):
                return {"text": "the prompt"} if parts[0] == "prompts" else {"type": "object"}
            return {"changes": [{"change": change, "head": head, "status": "queued"} for change, head in queued[parts[1]].items()]}

    def distill(client, space, name, entry, change, prompt, schema, before_call=None):
        calls.append(f"{space}/{change}")
        queued[space].pop(change)
        return Outcome(change, "applied", 1, 1, 0.5, "applied (auto)", [], [])

    monkeypatch.setattr(distill_watch, "distill", distill)
    out = io.StringIO()
    code = distill_watch.watch(SpacesClient(), None, "m", ENTRY, out, sleep=lambda seconds: None, cycles=2, spaces=lambda: {"s_c": "crew", "s_m": "me"})
    assert code == 0 and sorted(calls) == ["s_c/pa1", "s_c/pb2", "s_m/pa1"]
    lines = out.getvalue().splitlines()
    assert lines[0].endswith("distilling queued changes in every space with m every 60s")
    assert any(line.endswith("crew/pb2: applied by m in 1 try, 1 operation, 0.5s: applied (auto)") for line in lines)


def test_a_space_that_cant_be_listed_doesnt_keep_the_others(monkeypatch):
    queued, calls, down = {"s_c": {"pb2": "h3"}}, [], ["s_m"]

    class SpacesClient:
        def get(self, *parts):
            if parts[0] in ("schema", "prompts"):
                return {"text": "the prompt"} if parts[0] == "prompts" else {"type": "object"}
            if parts[1] in down:
                raise ServiceError(403, "not here")
            return {"changes": [{"change": change, "head": head, "status": "queued"} for change, head in queued[parts[1]].items()]}

    def distill(client, space, name, entry, change, prompt, schema, before_call=None):
        calls.append(f"{space}/{change}")
        queued[space].pop(change)
        return Outcome(change, "applied", 1, 1, 0.5, "applied (auto)", [], [])

    monkeypatch.setattr(distill_watch, "distill", distill)
    watch = lambda out: distill_watch.watch(SpacesClient(), None, "m", ENTRY, out, sleep=lambda seconds: None, cycles=1, spaces=lambda: {"s_m": "me", "s_c": "crew"})
    out = io.StringIO()
    assert watch(out) == 0 and calls == ["s_c/pb2"] and "can't list the changes in me: not here" in out.getvalue()
    down.append("s_c")
    out = io.StringIO()
    assert watch(out) == 0 and "can't list the changes: not here" in out.getvalue()


def test_a_space_that_cant_be_listed_for_a_while_keeps_what_was_given_up(monkeypatch):
    calls, down, state = [], set(), {}

    class SpacesClient:
        def get(self, *parts):
            if parts[0] in ("schema", "prompts"):
                return {"text": "the prompt"} if parts[0] == "prompts" else {"type": "object"}
            if parts[1] in down:
                raise ServiceError(500, "not now")
            return {"changes": [{"change": "pa1", "head": "h1", "status": "queued"}] if parts[1] == "s_m" else []}

    def distill(client, space, name, entry, change, prompt, schema, before_call=None):
        calls.append(f"{space}/{change}")
        return Outcome(change, "queued", 1, 1, 0.5, "it can't", [], [])

    def sleep(seconds):
        down.symmetric_difference_update({"s_m"})

    monkeypatch.setattr(distill_watch, "distill", distill)
    watch = lambda cycles: distill_watch.watch(SpacesClient(), None, "m", ENTRY, io.StringIO(), sleep=sleep, cycles=cycles, spaces=lambda: {"s_m": "me", "s_c": "crew"}, report=lambda **values: state.update(values))
    assert watch(5) == 0 and calls == ["s_m/pa1"] and state["given_up"] == 1


def test_a_hosted_model_gets_only_the_spaces_picked_for_it(monkeypatch):
    queued = {"s_m": {"pa1": "h1", "pa2": "h2"}, "s_c": {"pb1": "h3"}}
    calls, listed, picked, said = [], [], [], []

    class SpacesClient:
        def get(self, *parts):
            if parts[0] in ("schema", "prompts"):
                return {"text": "the prompt"} if parts[0] == "prompts" else {"type": "object"}
            listed.append(parts[1])
            return {"changes": [{"change": change, "head": head, "status": "queued"} for change, head in queued[parts[1]].items()]}

    def distill(client, space, name, entry, change, prompt, schema, before_call=None):
        calls.append(f"{space}/{change}")
        queued[space].pop(change)
        picked.clear()
        return Outcome(change, "applied", 1, 1, 0.5, "applied (auto)", [], [])

    def report(**state):
        said.extend(state["problem"] for _ in range("problem" in state))

    monkeypatch.setattr(distill_watch, "distill", distill)
    watch = lambda: distill_watch.watch(SpacesClient(), None, "m", ENTRY, io.StringIO(), sleep=lambda seconds: None, cycles=1, spaces=lambda: {"s_c": "crew", "s_m": "me"}, only=lambda: list(picked), report=report)
    assert watch() == 0 and (calls, listed) == ([], []) and distill_watch.UNPICKED in said
    picked.append("s_m")
    assert watch() == 0 and calls == ["s_m/pa1"] and listed == ["s_m"], "one that's no longer picked is left at once"


def test_an_unexpected_error_fails_one_change_and_the_watcher_goes_on(distills):
    calls, table = distills
    client = FakeClient(pa1="h1", pb2="h2")

    def broken():
        raise KeyError("status")

    table["pa1"] = {"then": broken}
    code, out = run(client, cycles=1)
    assert code == 0 and "pb2" in calls and "pb2" not in client.queued
    assert "pa1: still queued after an unexpected error, KeyError: 'status'; the watcher goes on" in out
    assert "Traceback" in out
