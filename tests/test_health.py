"""The Health page's data: reports from the watchers and MCP sessions, parts that stop, samples, activity, and who can read it."""

import json
import threading
import time

import pytest

from knowr import health
from knowr.health import Gauge, Health, HealthError, Reporter


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def kept(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(health, "usage", lambda: None)
    made = Health(tmp_path, tmp_path / "paused.yaml", clock, record=lambda action, **values: made.did.insert(0, action if values.get("outcome", "ok") == "ok" else f"{action} {values['reason']}"))
    made.did = []
    return made


def report(number=1, part="distill", state=None, **extra):
    return {"id": f"{number:016x}", "part": part, "every": 5, "state": {"name": "qwen"} if state is None else state, **extra}


def test_a_part_shows_its_latest_report(kept):
    kept.report(report(state={"name": "qwen", "queue": 3}))
    kept.report(report(state={"name": "qwen", "queue": 2}))
    [part] = kept.snapshot()["parts"]
    assert part["state"]["queue"] == 2 and part["status"] == "running"
    assert kept.did == ["start"]


def test_a_watcher_that_goes_quiet_is_a_problem_until_it_reports_again(kept, clock):
    kept.report(report())
    clock.now += 19
    kept.check()
    assert kept.snapshot()["problems"] == []
    clock.now += 2
    kept.check()
    assert kept.snapshot()["problems"] == ["Distilling with qwen stopped reporting"]
    kept.report(report())
    assert kept.snapshot()["problems"] == []
    assert kept.did == ["start", "stop lost", "start"]


def test_a_watcher_that_stops_or_starts_over_is_no_problem(kept, clock):
    kept.report(report(1))
    kept.report(report(1, ending=True))
    assert kept.snapshot()["problems"] == [] and kept.snapshot()["parts"][0]["status"] == "stopped"
    kept.report(report(2))
    assert [part["id"] for part in kept.snapshot()["parts"]] == [f"{2:016x}"]
    kept.report(report(2, ending=True))
    clock.now += health.KEEP_GONE + 1
    kept.check()
    assert kept.snapshot()["parts"] == []


def test_a_session_that_ends_or_goes_quiet_is_gone(kept, clock):
    for number in (1, 2):
        kept.report(report(number, "mcp", {"client": f"client {number}", "calls": 0}))
    kept.report(report(1, "mcp", {}, ending=True))
    clock.now += 60
    kept.check()
    found = kept.snapshot()
    assert found["parts"] == [] and found["problems"] == []
    assert kept.did == ["disconnect lost", "disconnect", "connect", "connect"]


def test_what_a_part_says_is_wrong_is_a_problem(kept):
    kept.report(report(1, state={"name": "qwen", "problem": "can't reach the model", "given_up": 1}))
    kept.report(report(2, "vacuum", {"problem": None}))
    kept.children["The web UI"] = lambda: False
    assert kept.snapshot()["problems"] == [
        "Distilling with qwen: can't reach the model",
        "1 change failed every try and stays queued",
        "The web UI isn't running",
    ]


@pytest.mark.parametrize(
    "body",
    [
        report() | {"id": "../x"},
        report() | {"part": "other"},
        report() | {"every": 0},
        report() | {"every": True},
        report() | {"state": None},
        report(usage={"cpu": "1", "memory": 1}),
        report(loaded={"memory": 1, "gpu": 1}),
        report(part="vacuum", loaded={"memory": 1, "gpu": 1, "disk": 1}),
        report(busy="1"),
        report(part="vacuum", busy=1.0),
        report(state={"text": "x" * health.MAX_STATE}),
    ],
)
def test_a_report_that_isnt_one_is_refused(kept, body):
    with pytest.raises(HealthError):
        kept.report(body)
    assert kept.snapshot()["parts"] == []


def test_only_so_many_parts_are_kept(kept, monkeypatch):
    monkeypatch.setattr(health, "MAX_PARTS", 2)
    for number in (1, 2):
        kept.report(report(number, "mcp", {}))
    with pytest.raises(HealthError, match="at most 2 parts"):
        kept.report(report(3, "mcp", {}))


def used(kept):
    """The CPU and memory of each sample, without its time, by part."""
    return {part["part"]: [point[1:] for point in part["points"]] for part in kept.snapshot()["resources"]["parts"]}


def test_cpu_is_the_share_of_a_core_between_samples(kept, clock):
    for seconds, cpu in ((0, 50.0), (5, 51.0), (10, 55.0), (20, 55.0), (30, 1.0), (40, 3.0)):
        clock.now = 1000 + seconds
        kept.report(report(usage={"cpu": cpu, "memory": 2048, "limit": 4096}))
    assert used(kept) == {"distill": [[50.0, 2048], [0.0, 2048], [20.0, 2048]]}


def test_each_container_has_its_own_numbers_while_it_runs(kept, clock, monkeypatch):
    own = {"cpu": 0.0, "memory": 100, "limit": None}
    monkeypatch.setattr(health, "usage", lambda: own)
    for step in range(3):
        clock.now = 1000 + 10 * step
        own["cpu"] = float(step)
        kept.report(report(1, usage={"cpu": 2.0 * step, "memory": 20}))
        kept.report(report(2, "vacuum", {}, usage={"cpu": 0.5 * step, "memory": 3}))
        kept.report(report(3, "mcp", {}, usage={"cpu": 9.0 * step, "memory": 5000}))
        kept.check()
    assert used(kept) == {"knowr": [[10.0, 100]] * 2, "distill": [[20.0, 20]] * 2, "vacuum": [[5.0, 3]] * 2}
    kept.report(report(1, ending=True))
    assert list(used(kept)) == ["knowr", "vacuum"]


def test_the_models_memory_and_disk_show_while_its_watcher_runs(kept, clock):
    assert kept.snapshot()["resources"] == {"parts": [], "model": None}
    kept.report(report(1, loaded={"memory": 0, "gpu": 0, "disk": 800}))
    kept.report(report(1, loaded={"memory": 900, "gpu": 600, "disk": 800}))
    kept.report(report(1))
    model = kept.snapshot()["resources"]["model"]
    assert model["name"] == "qwen" and model["answering"] is True and model["disk"] == 800 and model["busy"] == []
    assert [point[1:] for point in model["memory"]] == [[0, 0], [900, 600]]
    clock.now += health.MODEL_QUIET + 1
    kept.report(report(1))
    assert kept.snapshot()["resources"]["model"]["answering"] is False
    kept.report(report(1, ending=True))
    assert kept.snapshot()["resources"]["model"] is None
    kept.report(report(2, state={"name": "claude"}))
    assert kept.snapshot()["resources"]["model"] is None
    kept.report(report(2, state={"name": "small"}, loaded={"memory": 5, "gpu": 5, "disk": 4}))
    assert [point[1:] for point in kept.snapshot()["resources"]["model"]["memory"]] == [[5, 5]]


def test_a_models_load_is_how_much_of_the_time_it_worked(kept, clock):
    for step, busy in enumerate((0.0, 10.0, 12.5, 12.5)):
        clock.now = 1000 + 10 * step
        kept.report(report(busy=busy))
    model = kept.snapshot()["resources"]["model"]
    assert [point[1] for point in model["busy"]] == [100.0, 25.0, 0.0]
    assert model["memory"] == [] and model["disk"] is None and model["answering"] is None


def test_a_gauge_asks_now_and_then_until_the_server_doesnt_say(clock):
    answers = [{"memory": 1, "gpu": 1}, None, {"memory": 2, "gpu": 2}, ValueError(), {"memory": 3, "gpu": 3}]

    def ask():
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    gauge, found = Gauge(ask, clock), []
    for _ in range(10):
        found.append(gauge())
        clock.now += 5
    assert found == [{"memory": 1, "gpu": 1}, None, None, None, {"memory": 2, "gpu": 2}, None, None, None, None, None]
    assert answers == [{"memory": 3, "gpu": 3}]


def test_a_reporter_sends_what_the_model_uses_but_not_its_memory_as_it_ends():
    sent = []
    with Reporter(sent.append, "distill", every=30, gauge=lambda: {"memory": 7, "gpu": 7, "disk": 6}, busy=lambda: 2.5) as tell:
        tell(name="qwen")
        tell.hold()
    assert sent[0]["loaded"] == {"memory": 7, "gpu": 7, "disk": 6} and sent[0]["busy"] == 2.5
    assert "loaded" not in sent[-1] and sent[-1]["ending"] is True


def test_usage_reads_the_containers_own_numbers(tmp_path):
    (tmp_path / "cpu.stat").write_text("usage_usec 2500000\nuser_usec 1\n")
    (tmp_path / "memory.stat").write_text("anon 5\ninactive_file 300\n")
    (tmp_path / "memory.current").write_text("1000\n")
    (tmp_path / "memory.max").write_text("4000\n")
    assert health.usage(tmp_path) == {"cpu": 2.5, "memory": 700, "limit": 4000}
    (tmp_path / "memory.max").write_text("max\n")
    assert health.usage(tmp_path)["limit"] > 4000
    assert health.usage(tmp_path / "none") is None


def test_a_part_that_starts_or_ends_is_recorded(tmp_path, clock):
    found = []
    kept = Health(tmp_path, tmp_path / "paused.yaml", clock, record=lambda action, **values: found.append((action, values)))
    kept.report(report(), {"client": "knowr-distill"})
    kept.report(report(), {"client": "knowr-distill"})
    clock.now += 1000
    kept.check()
    [(began, first), (ended, last)] = found
    assert (began, first["client"], first["trigger"], first["targets"]) == ("start", "knowr-distill", "auto", ["distill"])
    assert (ended, last["outcome"], last["reason"]) == ("stop", "failed", "lost")


def test_a_pause_reaches_its_watcher_and_outlives_a_restart_and_a_switch(kept, tmp_path):
    kept.report(report(1))
    assert kept.control("pause", "distill") == "distilling"
    assert kept.report(report(1)) == {"paused": True, "restart": False, "retry": []}
    assert kept.snapshot()["problems"] == [] and [part["paused"] for part in kept.snapshot()["parts"]] == [True]
    again = Health(tmp_path, tmp_path / "paused.yaml")
    assert again.report(report(3, state={"name": "claude"}))["paused"] is True
    assert again.control("resume", "distill") == "distilling"
    assert again.report(report(3, state={"name": "claude"}))["paused"] is False
    assert health.load_paused(tmp_path / "paused.yaml") == set()


def test_a_watcher_restarts_when_another_model_is_chosen(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(health, "usage", lambda: None)
    choice = {"model": None}
    kept = Health(tmp_path, tmp_path / "paused.yaml", clock, chosen=lambda: choice["model"])
    assert kept.report(report(1))["restart"] is False
    choice["model"] = "qwen"
    assert kept.report(report(1))["restart"] is False
    choice["model"] = "claude"
    assert kept.report(report(1))["restart"] is True
    kept.report(report(1, ending=True))
    assert kept.report(report(2, state={"name": "claude"}))["restart"] is False
    assert [part["state"]["name"] for part in kept.snapshot()["parts"]] == ["claude"] and kept.snapshot()["problems"] == []


def test_the_vacuum_restarts_when_its_list_changes(tmp_path, clock, monkeypatch):
    monkeypatch.setattr(health, "usage", lambda: None)
    listed = {"version": "one"}
    kept = Health(tmp_path, tmp_path / "paused.yaml", clock, folders=lambda: listed["version"])
    watching = report(1, "vacuum", {"folders": [], "file": "one"})
    assert kept.report(watching)["restart"] is False
    listed["version"] = None
    assert kept.report(watching)["restart"] is False
    listed["version"] = "two"
    assert kept.report(watching)["restart"] is True
    kept.report(report(1, "vacuum", ending=True))
    assert kept.report(report(2, "vacuum", {"folders": []}))["restart"] is False


def test_a_session_told_to_disconnect_hears_it_with_its_next_report(kept):
    kept.report(report(1))
    assert kept.report(report(2, "mcp", {"client": "claude-code"})) == {"disconnect": False}
    assert kept.disconnect(f"{2:016x}") == "claude-code"
    assert kept.report(report(2, "mcp", {"client": "claude-code"})) == {"disconnect": True}
    kept.report(report(2, "mcp", {}, ending=True))
    assert kept.did[0] == "disconnect"
    for name in (f"{2:016x}", f"{1:016x}"):
        with pytest.raises(HealthError, match="isn't open"):
            kept.disconnect(name)


def test_pausing_one_folder_of_the_vacuum(kept, tmp_path):
    state = {"folders": [{"name": "notes"}, {"name": "codex"}]}
    kept.report(report(1, "vacuum", state))
    assert kept.control("pause", "vacuum", "notes") == "vacuuming notes"
    assert kept.report(report(1, "vacuum", state)) == {"folders": ["notes"], "paused": False, "restart": False, "retry": []}
    [part] = kept.snapshot()["parts"]
    assert part["paused"] is False and part["held"] == ["notes"]
    kept.control("pause", "vacuum")
    kept.control("resume", "vacuum")
    again = Health(tmp_path, tmp_path / "paused.yaml")
    assert again.report(report(2, "vacuum", state))["folders"] == ["notes"]
    assert again.control("resume", "vacuum", "notes") == "vacuuming notes" and health.load_paused(again.paused_file) == set()
    for action, kind, folder, error in (
        ("pause", "vacuum", "other", "vacuuming other isn't running"),
        ("resume", "vacuum", "notes", "vacuuming notes isn't paused"),
        ("restart", "vacuum", "notes", "only the vacuum's folders can be paused or resumed on their own"),
        ("pause", "distill", "notes", "only the vacuum's folders can be paused or resumed on their own"),
    ):
        with pytest.raises(HealthError, match=error):
            again.control(action, kind, folder)


FOLDERS = {"folders": [{"name": "claude-code"}, {"name": "notes"}]}
HARBOR = {"client_id": "c_aaaaaaaaaaaa", "client_name": "vacuum-harbor"}
ATTIC = {"client_id": "c_bbbbbbbbbbbb", "client_name": "vacuum-attic"}


def vacuums(kept) -> dict[str, dict]:
    return {part["client_name"]: part for part in kept.snapshot()["parts"]}


def test_each_computers_vacuum_has_a_pause_of_its_own(kept, tmp_path):
    kept.report(report(1, "vacuum", FOLDERS), HARBOR)
    kept.report(report(2, "vacuum", FOLDERS), ATTIC, away=True)
    assert kept.control("pause", "vacuum", None, ATTIC["client_id"], "vacuum-attic") == "the vacuum vacuum-attic"
    assert kept.control("pause", "vacuum", "notes", HARBOR["client_id"], "vacuum-harbor") == "vacuuming notes for vacuum-harbor"
    kept = Health(tmp_path, tmp_path / "paused.yaml")
    harbor, attic = kept.report(report(3, "vacuum", FOLDERS), HARBOR), kept.report(report(4, "vacuum", FOLDERS), ATTIC, away=True)
    assert (harbor["paused"], harbor["folders"], attic["paused"], attic["folders"]) == (False, ["notes"], True, [])
    assert [(part["paused"], part["held"], part["away"]) for part in vacuums(kept).values()] == [(False, ["notes"], False), (True, [], True)]
    with pytest.raises(HealthError, match="the vacuum vacuum-harbor isn't paused"):
        kept.control("resume", "vacuum", None, HARBOR["client_id"], "vacuum-harbor")
    with pytest.raises(HealthError, match="only a vacuum can be"):
        kept.control("pause", "distill", None, HARBOR["client_id"], "vacuum-harbor")
    kept.control("restart", "vacuum", None, ATTIC["client_id"], "vacuum-attic")
    assert [part["restarting"] for part in vacuums(kept).values()] == [False, True]
    kept.control("pause", "vacuum")
    assert all(part["paused"] for part in vacuums(kept).values())
    kept.control("resume", "vacuum")
    assert not any(part["paused"] for part in vacuums(kept).values()) and vacuums(kept)["vacuum-harbor"]["held"] == ["notes"]


def test_a_pause_from_before_vacuums_had_their_own_covers_every_one(tmp_path):
    (tmp_path / "paused.yaml").write_text("version: 0\nvacuum: true\nvacuum_folders: [notes]\n")
    kept = Health(tmp_path, tmp_path / "paused.yaml")
    assert [kept.report(report(n, "vacuum", FOLDERS), who)["paused"] for n, who in ((1, HARBOR), (2, ATTIC))] == [True, True]
    kept.control("resume", "vacuum", None, HARBOR["client_id"], "vacuum-harbor")
    assert [(part["paused"], part["held"]) for part in vacuums(kept).values()] == [(False, ["notes"])] * 2


def test_a_new_vacuum_takes_the_place_of_its_own_clients_last_one_only(kept, clock):
    kept.report(report(1, "vacuum", FOLDERS), HARBOR)
    kept.report(report(2, "vacuum", FOLDERS), ATTIC)
    kept.report(report(2, "vacuum", FOLDERS, ending=True), ATTIC)
    kept.report(report(3, "vacuum", FOLDERS), HARBOR)
    shown = lambda: [(part["client_name"], part["status"]) for part in kept.snapshot()["parts"]]
    assert shown() == [("vacuum-attic", "stopped"), ("vacuum-harbor", "running")]
    kept.report(report(1, "vacuum", FOLDERS), HARBOR)
    assert sorted(shown()) == [("vacuum-attic", "stopped"), ("vacuum-harbor", "running"), ("vacuum-harbor", "running")], "two that share a client both show"
    kept.report(report(4, "vacuum", FOLDERS), HARBOR)
    clock.now += 25
    kept.check()
    assert len(kept._parts) == 2 and kept.snapshot()["problems"] == ["The vacuum vacuum-harbor stopped reporting"]


def test_a_vacuum_thats_away_is_no_problem_and_one_thats_here_is(kept, clock):
    kept.report(report(1, "vacuum", FOLDERS), HARBOR)
    kept.report(report(2, "vacuum", FOLDERS), ATTIC, away=True)
    clock.now += 30
    kept.check()
    assert {part["status"] for part in kept.snapshot()["parts"]} == {"lost"} and kept.snapshot()["problems"] == ["The vacuum vacuum-harbor stopped reporting"]


def test_a_removed_client_leaves_no_vacuum_behind(kept):
    kept.report(report(1, "vacuum", FOLDERS), HARBOR)
    kept.report(report(2, "vacuum", FOLDERS), ATTIC)
    kept.control("pause", "vacuum")
    kept.forget(ATTIC["client_id"])
    assert list(vacuums(kept)) == ["vacuum-harbor"] and health.load_paused(kept.paused_file) == {"vacuum@c_aaaaaaaaaaaa"}


def test_a_reporter_hears_which_folders_wait():
    with Reporter(lambda body: {"folders": ["notes"], "paused": False, "restart": False, "retry": []}, "vacuum", every=30) as tell:
        tell(files=1)
        assert tell.hold() is False and tell.folders == {"notes"}


def test_pausing_distilling_and_the_vacuum(kept):
    kept.report(report(1))
    kept.report(report(3, "vacuum", {"files": 1}))
    assert kept.control("pause", "distill") == "distilling" and kept.control("pause", "vacuum") == "the vacuum"
    assert kept.report(report(3, "vacuum", {}))["paused"] is True and kept.report(report(1))["paused"] is True
    kept.control("resume", "vacuum")
    assert health.load_paused(kept.paused_file) == {"distill"}


def test_a_restart_is_a_problem_only_if_the_watcher_doesnt_come_back(kept, clock):
    kept.report(report(1))
    kept.control("restart", "distill")
    assert kept.report(report(1)) == {"paused": False, "restart": True, "retry": []}
    kept.report(report(1, ending=True))
    assert kept.snapshot()["problems"] == [] and kept.snapshot()["parts"][0]["overdue"] is False
    clock.now += health.RESTART_TIME + 1
    assert kept.snapshot()["parts"][0]["overdue"] is True
    assert kept.snapshot()["problems"] == ["Distilling with qwen stopped to restart, and hasn't started again"]
    assert kept.report(report(2)) == {"paused": False, "restart": False, "retry": []}
    assert kept.snapshot()["problems"] == []


@pytest.mark.parametrize(
    "action,part,error",
    [
        ("stop", "vacuum", "the actions are"),
        ("pause", "mcp", "only distill and vacuum"),
        ("pause", None, "only distill and vacuum"),
        ("pause", "vacuum", "the vacuum isn't running"),
        ("resume", "distill", "distilling isn't paused"),
        ("resume", "vacuum", "the vacuum isn't paused"),
    ],
)
def test_an_action_that_fits_no_watcher_is_refused(kept, action, part, error):
    kept.report(report())
    with pytest.raises(HealthError, match=error):
        kept.control(action, part)
    assert not kept.paused_file.exists()


def test_a_change_is_set_aside_once_every_model_there_gave_up_on_it(kept):
    def gave_up(*names: str, **state) -> dict:
        return {"name": "qwen", "failures": [{"space": "me", "change": name} for name in names], **state}

    assert kept.set_aside("me") == set()
    kept.report(report(1, state=gave_up("c0000000a", "c0000000b")))
    assert kept.set_aside("me") == {"c0000000a", "c0000000b"} and kept.set_aside("other") == set()
    kept.report(report(2, state=gave_up("c0000000b")))
    kept.report(report(3, state=gave_up(space="other")))
    assert kept.set_aside("me") == {"c0000000b"}
    kept.retry_change("me", "c0000000b")
    assert kept.set_aside("me") == set()


def test_trying_a_change_again_reaches_the_model_that_gave_up_on_it(kept):
    stuck = {"name": "qwen", "failures": [{"space": "me", "change": "c0000000a"}, {"space": "me", "change": "c0000000b"}]}
    kept.report(report(1, state=stuck))
    kept.report(report(2, state={"name": "claude", "failures": []}))
    assert kept.retry_change("me", "c0000000a") == ["qwen"]
    assert kept.report(report(1, state=stuck))["retry"] == [["me", "c0000000a"]]
    assert kept.report(report(2, state={"name": "claude"}))["retry"] == []
    assert [part["retry"] for part in kept.snapshot()["parts"]] == [[["me", "c0000000a"]], []]
    assert kept.report(report(1, state={"name": "qwen", "failures": stuck["failures"][1:]}))["retry"] == []
    for space, change in (("me", "c0000000a"), ("other", "c0000000b")):
        with pytest.raises(HealthError, match="no running model gave up on that change"):
            kept.retry_change(space, change)


def test_a_reporter_hands_over_changes_to_try_again_once_and_they_end_its_wait():
    answer = {"retry": [["me", "c0000000a"]]}
    with Reporter(lambda body: answer, "distill", every=30) as tell:
        tell(name="qwen")
        tell.wait(30, threading.Event())
        answer["retry"] = []
        assert tell.take_retries() == {("me", "c0000000a")} and tell.take_retries() == set()


def test_a_reporter_takes_its_answers_and_a_pause_or_restart_ends_its_wait():
    answer = {"paused": True, "restart": False}
    with Reporter(lambda body: answer, "distill", every=0.05) as tell:
        tell(name="qwen")
        assert tell.hold() is True
        threading.Timer(0.1, answer.update, [{"paused": False}]).start()
        tell.wait(30, threading.Event())
        assert tell.hold() is False
        threading.Timer(0.1, answer.update, [{"restart": True}]).start()
        tell.wait(30, threading.Event())
        assert tell.restart


def test_a_new_interval_ends_a_reporters_wait():
    answer = {"interval": 3600}
    with Reporter(lambda body: answer, "distill", every=0.05) as tell:
        tell(name="qwen")
        tell.hold()
        assert tell.interval == 3600
        threading.Timer(0.1, answer.update, [{"interval": 30}]).start()
        started = time.monotonic()
        tell.wait(20, threading.Event())
        assert tell.interval == 30 and time.monotonic() - started < 10


def test_a_reporter_sends_changes_at_once_and_says_when_it_ends():
    sent, arrived = [], threading.Event()

    def send(body):
        sent.append(json.loads(json.dumps(body)))
        if body["state"].get("queue") == 2:
            arrived.set()

    with Reporter(send, "distill", every=30) as tell:
        tell(name="qwen", queue=2)
        assert arrived.wait(5)
    assert sent[-1]["ending"] is True and sent[-1]["state"] == {"name": "qwen", "queue": 2}
    assert len({body["id"] for body in sent}) == 1
    assert all(body["state"] for body in sent)


def test_a_reporter_outlives_a_service_thats_down():
    calls = []

    def send(body):
        calls.append(body)
        raise OSError("down")

    with Reporter(send, "vacuum", every=0.01) as tell:
        while len(calls) < 3:
            tell(files=len(calls))
    assert len(calls) >= 4


@pytest.mark.parametrize("spare, low", [(1, False), (-1, True)])
def test_little_disk_space_is_a_problem(kept, monkeypatch, spare, low):
    free = health.LOW_DISK + spare
    monkeypatch.setattr(health.shutil, "disk_usage", lambda path: type("Usage", (), {"free": free}))
    found = kept.snapshot()
    assert found["storage"]["low"] is low and found["storage"]["free"] == free
    assert found["problems"] == (["Less than 1 GB of disk space is free for knowr's data"] if low else [])
