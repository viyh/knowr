"""Read-only mode: what works while it's on, what's refused, what waits, and that the data folder stays as it is."""

import hashlib
import json
import shutil
import socket
import subprocess
import threading
import time
from datetime import timedelta
from pathlib import Path

import pytest

from knowr import intake
from knowr.gate import READ_ONLY, Gate, ReadOnly
from knowr.health import load_paused
from knowr.listeners import ADMIN_ROUTES, PORT_ROUTES, READING, ROUTES, SIGN_IN_ROUTES
from tests.conftest import PASSWORD, serving
from tests.test_permissions import filled

MOVES = ("logs/", "sign-ins.json", "clients.yaml", "paused.yaml")
"""What changes in the data folder while the mode is on."""
WATCHER = {"id": "00000000000000aa", "part": "distill", "every": 5, "state": {"name": "small"}}


def kept(data: Path, *but: str) -> dict[str, str]:
    """The checksum of each file in the data folder, but for those that may change."""
    paths = {path.relative_to(data).as_posix(): path for path in data.rglob("*") if path.is_file()}
    return {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in paths.items() if not name.startswith(but or MOVES)}


def switch(served, on: bool):
    answer = served.local("POST", "/v0/admin/read-only", {"on": on})
    assert (answer.status, answer.body) == (200, {"read_only": on})


@pytest.fixture
def service(instance):
    made = serving(instance)
    yield made
    made.close()


@pytest.fixture(scope="module")
def holding(served):
    """The shared service, which holds a source, and a client of each type."""
    told = served.local("POST", "/v0/s/me/tell", {"source": "The red boat is moored at the north dock.\n"})
    assert told.status == 200
    served.change = told.body["change"]
    served.tokens = {name: served.client(name, "write", "me", **more) for name, more in {
        "agent": {}, "automation": {"type": "automation", "expires": "2999-01-01T00:00:00Z", "permissions": ("ask", "tell")}, "vacuum": {"type": "vacuum"}, "distill": {"type": "distill"},
    }.items()}  # fmt: skip
    return served


def test_a_closed_gate_lets_nothing_in_and_waits_for_whats_inside():
    gate, order = Gate(), []
    inside, leave = threading.Event(), threading.Event()

    def write():
        with gate:
            inside.set()
            leave.wait(10)
            order.append("written")

    def close():
        gate.close()
        order.append(gate.wait())

    threads = [threading.Thread(target=run) for run in (write, close)]
    threads[0].start()
    assert inside.wait(10)
    threads[1].start()
    with pytest.raises(ReadOnly, match="read-only mode"):
        while True:
            gate.check()
            time.sleep(0.01)
    with pytest.raises(ReadOnly), gate:
        order.append("let in")
    assert order == []
    leave.set()
    for thread in threads:
        thread.join(10)
    assert order == ["written", True]
    gate.open()
    with gate:
        pass


def test_opening_the_gate_ends_the_wait():
    gate, found = Gate(closed=False), []
    with gate:
        gate.close()
        waiting = threading.Thread(target=lambda: found.append(gate.wait()))
        waiting.start()
        gate.open()
        waiting.join(10)
    assert found == [False]


def test_every_route_leaves_the_data_folder_as_it_is(holding):
    data = holding.root / "data"
    switch(holding, True)
    try:
        before = kept(data)
        for listener, routes in ((holding.local, ROUTES + SIGN_IN_ROUTES + ADMIN_ROUTES), (holding.http, ROUTES + PORT_ROUTES)):
            for method, path, _, _ in routes:
                if path in ("/v0/admin/restart", "/v0/admin/sign-out", "/v0/admin/sign-out-all"):
                    continue
                url = filled(path, "me").replace("c0000000a", holding.change)
                body = None if method in ("GET", "DELETE") else {}
                asked = [None] if listener == holding.local else list(holding.tokens.values())
                for token in asked:
                    answer = listener(method, url, body, **({"token": token} if token else {}))
                    refused = answer.status == 503 and answer.body == {"error": READ_ONLY, "reason": "read-only"}
                    if method == "GET" or (method, path) in READING:
                        assert not refused, (method, path)
                    else:
                        assert refused or (token and answer.status in (403, 404)), (method, path, answer.status, answer.body)
        assert kept(data) == before
    finally:
        switch(holding, False)
    assert holding.local("POST", "/v0/s/me/tell", {"source": "The blue boat is moored at the south dock.\n"}).status == 200
    assert kept(data) != before


def test_what_works_without_writing(holding):
    switch(holding, True)
    try:
        asked = holding.http("POST", "/v0/s/me/ask", {"query": "red boat"}, token=holding.tokens["agent"])
        assert asked.status == 200 and "north dock" in json.dumps(asked.body)
        found = holding.local("POST", "/v0/sign-in", {"name": "owner", "password": PASSWORD})
        mine = {"Authorization": f"Bearer {found.body['key']}"}
        assert holding.local("GET", "/v0/admin/health", headers=mine).body["read_only"] is True
        assert holding.local("POST", "/v0/admin/sign-out", {}, headers=mine).status == 200
        assert holding.local("GET", "/v0/admin/me", headers=mine).status == 401
        refused = holding.cli("tell", input="The green boat is moored at the east dock.\n")
        assert refused.returncode == 1 and READ_ONLY in refused.stderr
    finally:
        switch(holding, False)


def test_a_refused_request_is_in_the_access_log_and_takes_nothing_from_what_a_client_can_add(holding):
    switch(holding, True)
    try:
        for _ in range(4):
            assert holding.http("POST", "/v0/s/me/tell", {"source": "x" * 7_000_000}, token=holding.tokens["agent"]).status == 503
        found = holding.local("GET", "/v0/admin/log?action=tell&outcome=refused&limit=1").body["records"]
        assert [(one["reason"], one["status"], one["client_name"]) for one in found] == [("read-only", 503, "agent")]
    finally:
        switch(holding, False)
    assert holding.http("POST", "/v0/s/me/tell", {"source": "The agent's boat is moored at the west dock.\n"}, token=holding.tokens["agent"]).status == 200
    switched = holding.local("GET", "/v0/admin/log?action=read-only&limit=2").body["records"]
    assert [(one["type"], one["mode"], one["user"]) for one in switched] == [("admin", "off", "owner"), ("admin", "on", "owner")]


def test_only_an_administrator_can_switch_it(holding):
    assert holding.cli("space", "create", "crew").returncode == 0
    assert holding.local("POST", "/v0/admin/users", {"name": "alex", "password": PASSWORD, "spaces": {"crew": "manager"}}).status == 200
    alex = {"Authorization": f"Bearer {holding.local('POST', '/v0/sign-in', {'name': 'alex', 'password': PASSWORD}).body['key']}"}
    assert holding.local("POST", "/v0/admin/read-only", {"on": True}, headers=alex).status == 403
    assert holding.http("POST", "/v0/admin/read-only", {"on": True}, token=holding.tokens["agent"]).status == 404
    assert holding.local("POST", "/v0/admin/read-only", {}).status == holding.local("POST", "/v0/admin/read-only", {"on": "yes"}).status == 400
    assert holding.local("GET", "/v0/admin/health", headers=alex).body["read_only"] is False


def test_turning_it_on_waits_for_a_write_and_not_for_a_request_still_arriving(service):
    turned = []
    turn = threading.Thread(target=lambda: turned.append(service.set_read_only(True)))
    with service.gate:
        turn.start()
        turn.join(0.3)
        assert turn.is_alive() and service.health.read_only, "it's on, and waits for the write"
    turn.join(10)
    assert turned == [True]
    with pytest.raises(ReadOnly), service.gate:
        pass
    assert service.set_read_only(False) is False


def test_a_request_still_arriving_doesnt_hold_it_up(holding):
    token = holding.tokens["agent"]
    with socket.create_connection(("127.0.0.1", holding.port), timeout=10) as slow:
        slow.sendall(f"POST /v0/s/me/tell HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {token}\r\nContent-Type: application/json\r\nContent-Length: 60\r\n\r\n{{".encode())
        time.sleep(0.3)
        switch(holding, True)
        switch(holding, False)


def test_a_switch_that_cant_be_kept_leaves_knowr_as_it_was(service, monkeypatch):
    def full(*_):
        raise OSError("no space left")

    with monkeypatch.context() as patch:
        patch.setattr("knowr.health.save_paused", full)
        with pytest.raises(OSError):
            service.set_read_only(True)
    with service.gate:
        pass
    service.set_read_only(True)
    with monkeypatch.context() as patch:
        patch.setattr("knowr.health.save_paused", full)
        with pytest.raises(OSError):
            service.set_read_only(False)
    with pytest.raises(ReadOnly), service.gate:
        pass


def test_upkeep_waits_and_then_does_what_waited(service, monkeypatch):
    space = service.instance.space("me")
    origin = {"preset": "projects", "label": "project-instructions", "path": "~/Code/orchard/AGENTS.md", "project": "~/Code/orchard"}
    listed = "version: 0\nfolders:\n  - {name: projects, preset: projects, projects: [~/Code/orchard]}\n"
    (service.instance.root / "vacuum.yaml").write_text(listed)
    service.check_collected()
    service.batch(space, [intake.Item("Every orchard helper wears purple gloves.\n", "text/markdown", None, origin)], "test", None)
    (service.instance.root / "vacuum.yaml").write_text(listed.replace("orchard", "press"))
    new = service.instance.create_space("barn", "About the barn.")
    (new.root / ".knowr" / "space.yaml").unlink()
    old = service.logs.now() - timedelta(days=900)
    log = service.instance.logs_dir / "access" / f"{old:%Y/%m}" / f"{old:%Y-%m-%d}.jsonl"
    log.parent.mkdir(parents=True)
    log.write_text("")
    service.set_read_only(True)
    before = kept(service.instance.root, "paused.yaml")
    service.upkeep()
    service.warm()
    assert kept(service.instance.root, "paused.yaml") == before and log.exists()
    service.set_read_only(False)
    service.upkeep()
    assert not log.exists() and (new.root / ".knowr" / "space.yaml").exists()
    assert service.origins(space, "projects")["~/Code/orchard/AGENTS.md"]["deleted"]


def test_the_vacuums_list_can_be_read_and_removes_nothing(holding):
    vacuum = holding.root / "data" / "vacuum.yaml"
    vacuum.write_text("version: 0\nfolders:\n  - {name: projects, preset: projects, projects: [~/Code/orchard]}\n")
    known = holding.root / "data" / "collected.yaml"
    switch(holding, True)
    try:
        before = known.exists() and known.read_bytes()
        assert holding.http("GET", "/v0/vacuum", token=holding.tokens["vacuum"]).status == 200
        assert (known.exists() and known.read_bytes()) == before
    finally:
        switch(holding, False)
    assert holding.http("GET", "/v0/vacuum", token=holding.tokens["vacuum"]).status == 200
    assert known.read_bytes() != before
    vacuum.unlink()


def test_watchers_wait_and_earlier_pauses_stay(service, monkeypatch):
    monkeypatch.setattr(service, "chosen", lambda: None)
    vacuum = {"id": "00000000000000bb", "part": "vacuum", "every": 5, "state": {"folders": [{"name": "notes"}]}}
    waits = lambda: (service.health.report(WATCHER)["paused"], service.health.report(vacuum)["paused"])
    assert waits() == (False, False)
    service.health.control("pause", "distill")
    service.set_read_only(True)
    assert waits() == (True, True) and load_paused(service.instance.paused_file) == {"distill", "read-only"}
    service.set_read_only(False)
    assert waits() == (True, False) and "read_only" not in service.instance.paused_file.read_text()
    monkeypatch.setattr(service, "chosen", lambda: "small")
    service.health.control("resume", "distill")
    assert service.distills("s_aaaaaaaaaaaa")
    service.set_read_only(True)
    assert not service.distills("s_aaaaaaaaaaaa")


def test_resuming_the_vacuum_leaves_it_on(service):
    service.health.report({"id": "00000000000000bb", "part": "vacuum", "every": 5, "state": {"folders": []}})
    service.health.control("pause", "vacuum")
    service.set_read_only(True)
    service.health.control("resume", "vacuum")
    assert service.health.read_only and load_paused(service.instance.paused_file) == {"read-only"}


def test_a_change_being_distilled_stays_queued_and_can_be_distilled_after(holding):
    token = holding.tokens["agent"]
    sheet = holding.http("POST", "/v0/s/me/distill", {"change": holding.change}, token=token).body
    answer = {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Boats", "operations": [], "skipped": [{"source": "s1", "from": 1, "to": 1, "reason": "not_durable", "note": None}]}
    submit = lambda: holding.http("POST", "/v0/s/me/distill", answer, token=token)
    queued = lambda: [item["change"] for item in holding.http("GET", "/v0/s/me/queue", token=token).body["changes"] if item["status"] == "queued"]
    switch(holding, True)
    assert submit().status == 503 and holding.change in queued()
    switch(holding, False)
    done = submit()
    assert done.status == 200 and done.body["status"] == "applied", done.body
    assert holding.change not in queued()


def test_it_outlives_a_restart_and_a_lost_password(serve):
    served = serve(KNOWR_UI_PORT="1").start()
    on = served.cli("read-only", "on")
    assert on.returncode == 0 and on.stdout.startswith("knowr is in read-only mode. Questions work, but nothing can be added or changed")
    assert served.stop() == 0
    served.start()
    assert served.local("GET", "/v0/admin/health").body["read_only"] is True
    assert served.local("POST", "/v0/s/me/tell", {"source": "The red boat is moored at the north dock.\n"}).status == 503
    code = served.cli("setup", "--reset").stdout.split("#setup=")[1].split()[0]
    back = served.local("POST", "/v0/setup", {"code": code, "name": "owner", "password": "another long password for tests"})
    assert back.status == 200
    served.key = served.env["KNOWR_SIGN_IN"] = back.body["key"]
    assert served.cli("read-only", "off").stdout == "Read-only mode is off.\n"
    assert served.local("POST", "/v0/s/me/tell", {"source": "The red boat is moored at the north dock.\n"}).status == 200


def test_a_copy_made_while_it_answers_starts_and_gives_the_same_answers(serve):
    served = serve().start()
    for color, dock in (("red", "north"), ("blue", "south"), ("green", "east")):
        assert served.local("POST", "/v0/s/me/tell", {"source": f"The {color} boat is moored at the {dock} dock.\n"}).status == 200
    ask = lambda one: json.dumps(one.local("POST", "/v0/s/me/ask", {"query": "blue boat dock"}).body, sort_keys=True)
    switch(served, True)
    answers, stop = [], threading.Event()

    def asking():
        while not stop.is_set():
            answers.append(ask(served))

    asker = threading.Thread(target=asking)
    asker.start()
    other = serve(sign_in=False)
    try:
        shutil.copytree(served.root / "data", other.root / "data", symlinks=True)
    finally:
        stop.set()
        asker.join(30)
    assert answers and "south dock" in answers[0]
    assert "error" not in subprocess.run(["git", "-C", str(other.root / "data" / "spaces" / "me"), "fsck", "--full", "--strict"], check=True, capture_output=True, text=True).stderr
    other.key = served.key
    other.start()
    assert other.local("GET", "/v0/admin/health").body["read_only"] is True
    assert ask(other) == ask(served)


def test_gits_maintenance_ends_with_the_command_that_starts_it(space, tmp_path):
    trace = tmp_path / "trace"
    (space.root / "notes.txt").write_text("Boats\n")
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "test: add notes", env={"GIT_TRACE": str(trace)})
    started = [line for line in trace.read_text().splitlines() if "maintenance run" in line]
    assert started and not [line for line in started if " --detach" in line]
