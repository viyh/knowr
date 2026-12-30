"""The web UI end to end: a browser's requests go to knowr-ui, run by a real `knowr serve`, and on to its API.

These tests use only knowr's public interface: its executable and its API.
"""

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

KNOWR = str(Path(sys.executable).with_name("knowr"))
PASSWORD = "a long password for tests"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class UI:
    def __init__(self, root: Path):
        self.root = root
        self.port = free_port()
        self.env = {
            **os.environ, "KNOWR_DATA": str(root / "data"), "KNOWR_CACHE": str(root / "cache"), "KNOWR_SOCKET": str(root / "run" / "knowr.sock"),
            "KNOWR_PORT": str(free_port()), "KNOWR_UI_PORT": str(self.port),
        }  # fmt: skip
        if rules := os.environ.get("KNOWR_COMPILED_RULES"):
            shutil.copytree(rules, root / "cache" / "kingfisher")

    def start(self):
        with open(self.root / "service.log", "ab") as log:
            self.process = subprocess.Popen([KNOWR, "serve"], env=self.env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while True:
            assert self.process.poll() is None and time.monotonic() < deadline, (self.root / "service.log").read_text()
            try:
                assert self.request("GET", "/")[0] == 200
                return self
            except OSError:
                time.sleep(0.05)

    def request(self, method, path, body=None, key=None, **headers):
        """A request's status, JSON or text answer, and headers. A header given as None isn't sent."""
        sent = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"} | ({"Authorization": f"Bearer {key}"} if key else {})
        sent |= {name.title(): value for name, value in headers.items()}
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=sent)
            response = connection.getresponse()
            data = response.read().decode()
            answer = json.loads(data) if response.getheader("content-type", "").startswith("application/json") else data
            return response.status, answer, dict(response.getheaders())
        finally:
            connection.close()

    def cli(self, *args, input=None):
        return subprocess.run([KNOWR, *args], env=self.env, input=input, capture_output=True, text=True, timeout=60)

    def setup_code(self, *args):
        return re.match(rf"http://127\.0\.0\.1:{self.port}/#setup=(\S+)\n\nOpen it within an hour", self.cli("setup", *args).stdout)[1]

    def set_up(self):
        """Chooses the owner's username and password, and returns the key of their sign-in."""
        self.env["KNOWR_SIGN_IN"] = self.request("POST", "/setup", {"code": self.setup_code(), "name": "sam", "password": PASSWORD})[1]["key"]
        return self.env["KNOWR_SIGN_IN"]

    def sign_in(self, password=None):
        return self.request("POST", "/sign-in", {"name": "sam", "password": password or PASSWORD})[1]["key"]


@pytest.fixture(scope="module")
def ui(tmp_path_factory):
    running = UI(tmp_path_factory.mktemp("ui")).start()
    yield running
    running.process.terminate()
    assert running.process.wait(timeout=20) == 0
    with pytest.raises(OSError):
        running.request("GET", "/")


@pytest.fixture(scope="module")
def key(ui):
    return ui.set_up()


def test_the_page_runs_only_its_own_scripts(ui):
    status, page, headers = ui.request("GET", "/")
    assert status == 200 and '<div id="app">' in page
    policy = headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src 'self'" in policy and "frame-ancestors 'none'" in policy and "unsafe" not in policy
    assert ui.request("GET", "/static/app.js")[0] == 200
    assert ui.request("GET", "/static/../server.py")[0] == 404


def test_signing_in_needs_the_right_name_and_password(ui, key):
    for name, password in (("sam", "not the password"), ("someone", PASSWORD), ("", "")):
        status, answer, _ = ui.request("POST", "/sign-in", {"name": name, "password": password})
        assert (status, answer["error"]) == (401, "incorrect username or password")
    mine = ui.sign_in()
    assert mine != key and ui.request("GET", "/api/me", key=mine)[1]["user"]["name"] == "sam"
    assert ui.request("GET", "/api/spaces", key=mine)[1]["spaces"][0]["name"] == "me"
    assert ui.request("POST", "/api/sign-out", {}, key=mine)[0] == 200
    assert ui.request("GET", "/api/spaces", key=mine)[0] == 401


def test_a_setup_link_works_once_and_can_reset_a_password(own):
    own.set_up()
    assert own.cli("setup").returncode == 1
    code = own.setup_code("--reset")
    before = own.sign_in()
    assert own.request("POST", "/setup", {"code": code, "name": "sam", "password": "short"})[0] == 400
    assert own.request("POST", "/setup", {"code": code, "name": "sam", "password": PASSWORD})[0] == 200
    status, answer, _ = own.request("POST", "/setup", {"code": code, "name": "sam", "password": PASSWORD})
    assert status == 401 and "used already" in answer["error"]
    assert own.request("GET", "/api/me", key=before)[0] == 401


def test_a_sign_in_lasts_as_long_as_the_setting(own):
    config, kept = own.root / "data" / "config.yaml", own.root / "data" / "sign-ins.json"
    own.set_up()
    before = config.read_text()
    held = lambda: json.loads(kept.read_text())["sign_ins"]
    for text, lasts in ((before, 30 * 86400), (before + "web_ui:\n  sign_in_lasts: 12h\n", 12 * 3600), ("not: [valid", 30 * 86400)):
        known = set(held())
        config.write_text(text)
        assert own.sign_in()
        [new] = set(held()) - known
        assert abs(held()[new]["until"] - time.time() - lasts) < 60 and held()[new]["kind"] == "browser"


@pytest.mark.parametrize("path", ["/api/spaces", "/api/health", "/api/log", "/api/connect", "/api/s/me/browse", "/api/s/me/used", "/api/s/me/changes", "/api/s/me/recent"])
def test_every_request_needs_a_sign_in(ui, path):
    assert ui.request("GET", path)[0] == 401
    assert ui.request("GET", path, key="wrong")[0] == 401
    status, answer, _ = ui.request("GET", path)
    assert (status, answer["error"]) == (401, "sign in first")


def test_other_sites_and_hosts_are_refused(ui, key):
    for origin in ("http://evil.example", "http://127.0.0.1:1", "null", f"https://127.0.0.1:{ui.port}"):
        assert ui.request("POST", "/api/s/me/changes/c0000000z/approve", {}, key=key, origin=origin)[0] == 403
    assert ui.request("GET", "/", host="evil.example")[0] == 403
    assert ui.request("GET", "/", host=f"localhost:{ui.port}")[0] == 200


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/users"), ("POST", "/api/users"), ("GET", "/api/tokens"), ("POST", "/api/spaces"), ("POST", "/api/s/me/rebuild"),
    ("POST", "/api/health/reports"), ("POST", "/api/health/stop"), ("POST", "/api/reports"), ("GET", "/api/s/me/browse/..%2F..%2F..%2Ftokens"), ("POST", "/api/s/me/changes/c0000000z/drop"),
])  # fmt: skip
def test_only_review_and_browsing_get_through(ui, key, method, path):
    status, answer, _ = ui.request(method, path, {} if method == "POST" else None, key=key)
    assert (status, answer["error"]) == (404, "the web UI has no such request")


def test_health_shows_the_sign_in_and_that_the_web_ui_runs(ui, key):
    status, found, _ = ui.request("GET", "/api/health", key=key)
    assert status == 200 and {"name": "web UI", "running": True} in found["services"]
    [entered] = ui.request("GET", "/api/log?action=sign-in&outcome=ok&limit=1", key=key)[1]["records"]
    assert entered["mode"] in ("setup", "password") and entered["user"] == "sam" and ui.request("GET", f"/api/log/{entered['id']}", key=key)[1] == {"record": entered, "text": None}
    assert ui.request("GET", "/api/s/me/used", key=key)[1]["days"] == 90
    assert found["problems"] == []
    status, answer, _ = ui.request("POST", "/api/health/pause", {"part": "vacuum"}, key=key)
    assert (status, answer["error"]) == (400, "the vacuum isn't running")
    status, answer, _ = ui.request("POST", "/api/health/retry", {"space": "me", "change": "c0000000z"}, key=key)
    assert (status, answer["error"]) == (400, "no running model gave up on that change")


def test_read_only_mode_is_turned_on_and_off(ui, key):
    assert ui.request("POST", "/api/read-only", {"on": True})[0] == 401
    assert ui.request("POST", "/api/read-only", {"on": True}, key=key)[:2] == (200, {"read_only": True})
    assert ui.request("GET", "/api/health", key=key)[1]["read_only"] is True
    status, answer, _ = ui.request("POST", "/api/s/me/tell", {"source": "The red boat is moored at the north dock.\n"}, key=key)
    assert (status, answer["reason"]) == (503, "read-only")
    assert ui.request("POST", "/api/read-only", {"on": False}, key=key)[:2] == (200, {"read_only": False})


def test_it_shows_how_to_connect_each_agent(ui, key):
    status, found, _ = ui.request("GET", "/api/connect", key=key)
    assert status == 200
    assert [agent["name"] for agent in found["agents"]] == ["Claude Code", "Codex", "agy", "Copilot", "Claude Desktop", "Ollama"]


def test_the_model_that_distills_can_be_chosen_but_not_changed(ui, key):
    (ui.root / "data" / "models.yaml").write_text("version: 0\nmodels:\n  small:\n    adapter: openai\n    url: http://host.docker.internal:9/v1\n    model: small-1\n")
    status, answer, _ = ui.request("POST", "/api/model", {"model": "small"}, key=key)
    assert status == 200 and (answer["name"], answer["before"]) == ("small", None)
    found = ui.request("GET", "/api/health", key=key)[1]["distilling"]
    assert found["model"] == "small" and [item["model"] for item in found["models"]] == ["small-1"]
    assert ui.request("POST", "/api/model", {"model": "other"}, key=key)[0] == 400
    assert ui.request("POST", "/api/model", {"model": "small", "spaces": ["me"]}, key=key)[0] == 400, "a local model distills every space"
    assert ui.request("POST", "/api/model", {"model": "small", "url": "http://example.com"}, key=key)[0] == 400
    assert ui.request("GET", "/api/model", key=key)[0] == 404


def test_a_client_can_be_added_given_a_new_token_and_removed(ui, key):
    assert ui.request("POST", "/api/clients", {"name": "ui-try"})[0] == 401
    status, added, _ = ui.request("POST", "/api/clients", {"name": "ui-try", "every_space": ["ask"]}, key=key)
    assert status == 200 and (added["client"]["user"], added["client"]["every_space"]) == (ui.request("GET", "/api/me", key=key)[1]["user"]["id"], ["ask"])
    shown = ui.request("GET", "/api/health", key=key)[1]["clients"]
    assert [client["name"] for client in shown if client["id"] == added["client"]["id"]] == ["ui-try"] and added["token"] not in json.dumps(shown)
    changed = ui.request("POST", f"/api/clients/{added['client']['id']}", {"every_space": ["ask", "distill"]}, key=key)[1]["client"]
    assert changed["every_space"] == ["ask", "distill"]
    status, regenerated, _ = ui.request("POST", f"/api/clients/{added['client']['id']}/token", {}, key=key)
    assert status == 200 and regenerated["token"] != added["token"]
    assert ui.request("GET", "/api/me", key=regenerated["token"])[0] == 403
    assert ui.request("DELETE", f"/api/clients/{added['client']['id']}", key=key)[1]["removed"]
    assert ui.request("GET", "/api/me", key=regenerated["token"])[0] == 401


def test_a_device_can_be_connected_by_its_code_changed_and_removed(ui, key):
    def port(path, body):
        connection = http.client.HTTPConnection("127.0.0.1", int(ui.env["KNOWR_PORT"]), timeout=30)
        connection.request("POST", path, json.dumps(body), {"Host": "localhost", "Content-Type": "application/json"})
        found = json.load(connection.getresponse())
        connection.close()
        return found

    asked = port("/v0/connect", {"device": "laptop2", "clients": [{"agent": "codex"}]})
    assert ui.request("GET", "/api/requests", key=key)[1] == {"waiting": 1}
    looked = ui.request("POST", "/api/requests", {"code": asked["code"]}, key=key)[1]
    assert (looked["name"], looked["device"], looked["clients"][0]["label"]) == ("laptop2", None, "Codex")
    assert ui.request("POST", "/api/requests/approve", {"code": asked["code"], "device": None}, key=key)[0] == 200
    assert [one["agent"] for one in port("/v0/connect/tokens", {"secret": asked["secret"]})["tokens"]] == ["codex"]
    [device] = [one for one in ui.request("GET", "/api/devices", key=key)[1]["devices"] if one["name"] == "laptop2"]
    assert (device["space"], device["spaces"], device["clients"]) == ("laptop2", {}, ["laptop2-codex-mcp-client"])
    assert [one["device"] for one in ui.request("GET", "/api/clients", key=key)[1]["clients"] if one["name"] == "laptop2-codex-mcp-client"] == ["laptop2"]
    assert ui.request("POST", f"/api/devices/{device['id']}", {"public_folders": ["~/src/kiln-app"]}, key=key)[1]["device"]["public_folders"] == ["~/src/kiln-app"]
    assert ui.request("DELETE", f"/api/devices/{device['id']}", key=key)[1]["clients"] == ["laptop2-codex-mcp-client"]
    refused = port("/v0/connect", {"device": "laptop3", "clients": [{"type": "vacuum"}]})
    assert ui.request("POST", "/api/requests/refuse", {"code": refused["code"]}, key=key)[1] == {"refused": "laptop3"}
    assert ui.request("POST", "/api/requests/tokens", {"secret": refused["secret"]}, key=key)[0] == 404


def test_pages_are_shared_from_the_web_ui(own):
    key = own.set_up()
    status, made = own.request("POST", "/api/sharing/spaces", {"name": "Boat Club", "devices": {}}, key=key)[:2]
    assert (status, made["name"]) == (200, "Boat Club")
    [space] = own.request("GET", "/api/sharing", key=key)[1]["spaces"]
    assert (space["id"], space["pages"]) == (made["id"], [])
    status, asked = own.request("GET", f"/api/sharing/preview?page=pages/reference/oars.md&space={space['id']}", key=key)[:2]
    assert (status, "oars.md" in asked["error"]) == (404, True)
    assert own.request("POST", f"/api/sharing/spaces/{space['id']}", {"name": "Rowing"}, key=key)[1]["before"] == "Boat Club"
    assert own.request("GET", f"/api/s/{space['id']}/browse", key=key)[1]["space"] == "Rowing"
    status, unknown = own.request("POST", "/api/sharing/answer", {"space": "Sailing", "accept": True}, key=key)[:2]
    assert status == 400 and "Sailing" in unknown["error"]
    assert own.request("DELETE", f"/api/sharing/spaces/{space['id']}", key=key)[0] == 200
    assert own.request("GET", "/api/sharing", key=key)[1]["spaces"] == []

def test_a_password_can_be_changed(own):
    key = own.set_up()
    other = own.sign_in()
    assert own.request("POST", "/api/password", {"password": "not it", "new": "another long password"}, key=key)[0] == 403
    status, changed, _ = own.request("POST", "/api/password", {"password": PASSWORD, "new": "another long password"}, key=key)
    assert status == 200 and [own.request("GET", "/api/me", key=held)[0] for held in (key, other, changed["key"])] == [401, 401, 200]
    assert own.request("POST", "/sign-in", {"name": "sam", "password": PASSWORD})[0] == 401 and own.sign_in("another long password")


def test_only_what_the_web_ui_offers_can_be_changed(ui, key):
    assert ui.request("DELETE", "/api/s/me/changes/c0000000z", key=key)[0] == 404
    assert ui.request("POST", "/api/health/disconnect", {"id": "0123456789abcdef"}, key=key)[0] == 400
    assert ui.request("POST", "/api/search-model/reindex", {}, key=key)[0] == 200


def test_browsing_and_deciding(ui, key):
    def ask(method, path, body=None):
        return ui.request(method, f"/api/s/me/{path}", body, key=key)

    for text in ("The guest network is called Larkspur.\n", "The attic light is on circuit 4.\n"):
        assert ui.cli("tell", "-", input=text).returncode == 0
    first, second = ask("GET", "changes")[1]["changes"]
    assert ask("GET", "browse")[1]["queued"] == 2
    assert ask("GET", "browse/search?q=guest+network")[1]["results"][0]["text"] == "The guest network is called Larkspur."
    assert ask("GET", "browse/search?q=network+is&exact=1&since=1d&show=queued&related=0")[1]["found"] == 1
    assert ask("GET", "browse/search?q=guest&show=claims")[1]["found"] == 0
    for wrong in ("show=all", "kind=other", "since=1m", "exact=yes", "related=1"):
        assert ask("GET", f"browse/search?q=guest&{wrong}")[0] == 400
    shown = ask("GET", f"changes/{first['change']}")[1]
    assert ask("POST", f"changes/{first['change']}/approve", {"head": "0" * 40})[0] == 409
    assert ask("POST", f"changes/{first['change']}/approve", {"head": shown["head"]})[1]["status"] == "applied"
    assert ask("POST", f"changes/{second['change']}/reject", {"reason": "Wrong circuit", "head": second["head"]})[1]["status"] == "rejected"
    assert ask("GET", "changes")[1]["changes"] == []
    assert ask("GET", "recent?since=1d")[1]["changes"][0]["decision"] == "approved by sam"
    status, answer, _ = ask("POST", f"changes/{first['change']}/undo", {"reason": "Testing"})
    assert status == 409 and "nothing left to undo" in answer["error"]
    assert ask("GET", "browse/page?path=pages/reference/none.md")[0] == 404


def test_erasing_a_source(ui, key):
    source = json.loads(ui.cli("tell", "-", input="The cellar safe opens with marmalade.\n").stdout)["source"]
    refused = ui.cli("erase", source)
    assert refused.returncode != 0 and "interactive terminal" in refused.stderr
    shown = ui.cli("erase", source, "--dry-run")
    assert shown.returncode == 0 and source in shown.stdout and "Nothing changed." in shown.stdout
    status, found, _ = ui.request("GET", f"/api/s/me/erase?source={source}", key=key)
    assert status == 200 and found["versions"] == [source] and found["claims"] == []
    assert ui.request("POST", "/api/s/me/erase", {"source": source}, key=key)[0] == 400
    assert ui.request("POST", "/api/s/me/erase", {"source": source, "key": "0"}, key=key)[0] == 409
    status, done, _ = ui.request("POST", "/api/s/me/erase", {"source": source, "key": found["key"]}, key=key)
    assert status == 200 and done["change"]
    assert ui.request("GET", f"/api/s/me/erase?source={source}", key=key)[0] == 404
    assert ui.request("GET", "/api/s/me/recent?since=1d", key=key)[1]["changes"][0]["decision"] == "erased by sam"


def test_adding_something_new(ui, key):
    def add(text, **fields):
        return ui.request("POST", "/api/s/me/tell", {"source": text, **fields}, key=key)

    status, receipt, _ = add("The well pump is on circuit 9.\n", note="From the panel label")
    assert (status, receipt["status"]) == (200, "queued")
    shown = ui.request("GET", f"/api/s/me/changes/{receipt['change']}", key=key)[1]
    assert (shown["sources"][0]["channel"], shown["sources"][0]["trust"]) == ("ui", "user")
    assert ui.request("GET", "/api/s/me/browse/search?q=well+pump", key=key)[1]["found"] == 1
    assert add("  ")[0] == 422
    assert add("x", channel="mcp")[0] == 400
    assert ui.request("POST", "/api/s/me/tell", {"source": "x"})[0] == 401
    assert ui.request("POST", f"/api/s/me/changes/{receipt['change']}/reject", {"reason": "Testing"}, key=key)[0] == 200


def test_settling_a_dispute_reaches_the_service(ui, key):
    status, answer, _ = ui.request("POST", "/api/s/me/disputes/k000000", {"keep": ["k000000"]}, key=key)
    assert status == 409 and "isn't disputing" in answer["error"]
    for body in ({}, {"keep": [], "remove": []}, {"keep": "k000000"}, {"remove": [1]}):
        assert ui.request("POST", "/api/s/me/disputes/k000000", body, key=key)[0] == 400


def test_undoing_takes_a_claim_back(ui, key):
    def ask(method, path, body=None):
        return ui.request(method, f"/api/s/me/{path}", body, key=key)

    assert ui.cli("tell", "-", input="The kiln fires at 1200 C.\n").returncode == 0
    sheet = json.loads(ui.cli("distill").stdout)["worksheet"]
    page = {"op": "create_page", "page": "kiln.md", "kind": "reference", "title": "Kiln", "sections": ["Firing"], "keywords": None}
    claim = {
        "op": "add_claim", "page": "kiln.md", "section": "Firing", "text": "The kiln fires at 1200 C.",
        "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None,
    }  # fmt: skip
    operations = {"schema": "knowr.operations/0", "worksheet": sheet, "summary": "Add the kiln", "operations": [page, claim], "skipped": []}
    submitted = ui.cli("distill", "--worksheet", sheet, "--ops", "-", input=json.dumps(operations))
    assert submitted.returncode == 0, submitted.stdout + submitted.stderr
    assert ask("GET", "browse/page?path=pages/reference/kiln.md")[1]["title"] == "Kiln"
    [applied] = [item for item in ask("GET", "recent?since=1d")[1]["changes"] if item["summary"] == "Add the kiln"]
    assert ask("POST", f"changes/{applied['change']}/undo", {"reason": "Testing"})[1]["status"] == "undone"
    assert ask("GET", "browse/page?path=pages/reference/kiln.md")[0] == 404


def test_a_large_request_is_refused(ui, key):
    assert ui.request("POST", "/api/s/me/changes/c0000000z/reject", {"reason": "x" * (5 * 1024 * 1024)}, key=key)[0] == 413


@pytest.fixture
def own(tmp_path):
    """A web UI for one test, in a container named kb."""
    running = UI(tmp_path)
    running.env["KNOWR_CONTAINER"] = "kb"
    yield running.start()
    running.process.terminate()
    assert running.process.wait(timeout=20) == 0


def test_the_page_names_the_container(own):
    assert '<meta name="knowr-container" content="kb">' in own.request("GET", "/")[1]
    assert "KNOWR_CONTAINER=kb knowr connect claude-code --apply" == own.request("GET", "/api/connect", key=own.set_up())[1]["agents"][0]["steps"][0]["copy"]


def test_a_restart_keeps_browsers_signed_in_and_signing_out_everywhere_ends_them(own):
    key, other = own.set_up(), own.sign_in()
    kept = own.root / "data" / "sign-ins.json"
    assert kept.stat().st_mode & 0o777 == 0o600 and key not in kept.read_text()
    assert own.request("POST", "/api/restart", {})[0] == 401
    before = own.request("GET", "/api/health", key=key)[1]["started"]
    (own.root / "data" / "config.yaml").write_text("version: 0\ntimezone: Nowhere/Town\n")
    status, answer, _ = own.request("POST", "/api/restart", {}, key=key)
    assert status == 409 and "Nowhere/Town" in answer["error"]
    (own.root / "data" / "config.yaml").write_text("version: 0\ntimezone: Asia/Tokyo\n")
    assert own.request("POST", "/api/restart", {}, key=key)[0] == 202
    deadline = time.monotonic() + 30
    while True:
        assert time.monotonic() < deadline and own.process.poll() is None, (own.root / "service.log").read_text()
        try:
            status, found, _ = own.request("GET", "/api/health", key=key)
            if status == 200 and found["started"] != before:
                break
        except OSError:
            pass
        time.sleep(0.05)
    assert "time zone Asia/Tokyo" in (own.root / "service.log").read_text()
    assert own.request("POST", "/api/sign-out-all", {}, key="wrong")[0] == 401
    assert own.request("POST", "/api/sign-out-all", {}, key=key)[0] == 200
    assert [own.request("GET", "/api/spaces", key=held)[0] for held in (key, other)] == [401, 401]


def test_settings_are_shown_saved_and_guarded(own):
    key = own.set_up()
    assert own.request("GET", "/api/s/me/settings")[0] == 401
    found = own.request("GET", "/api/s/me/settings", key=key)[1]
    assert found["settings"]["config.ask.default_budget"]["value"] == found["settings"]["config.ask.default_budget"]["default"]

    def save(settings, **more):
        versions = {name: file["version"] for name, file in own.request("GET", "/api/s/me/settings", key=key)[1]["files"].items()}
        return own.request("POST", "/api/s/me/settings", {"settings": settings, "versions": versions, **more}, key=key)[:2]

    assert save({"config.ask.default_budget": 3000, "approvals.wait.removal": True})[0] == 200
    log = subprocess.run(["git", "-C", own.root / "data" / "spaces" / "me", "log", "-1", "--format=%s"], capture_output=True, text=True).stdout
    assert log == "knowr: change settings\n"
    status, answer = save({"approvals.wait.removal": False})
    assert status == 409 and answer["confirm"] == ["Removed claims no longer wait for you."]
    assert save({"approvals.wait.removal": False}, confirm=True)[0] == 200
    assert save({"config.ask.default_budget": 1})[0] == 400 and save({"config.version": 1})[0] == 400
    assert own.request("GET", "/api/s/me/settings", key=key)[1]["settings"]["config.ask.default_budget"]["value"] == 3000
    [first, *_] = own.request("GET", "/api/log?action=settings&outcome=ok", key=key)[1]["records"]
    assert (first["client"], first["interface"], first["targets"]) == ("knowr-ui", "ui", ["approvals.wait.removal"])


def test_a_pages_keywords_can_be_changed(own):
    key, root = own.set_up(), own.root / "data" / "spaces" / "me"
    (root / "pages" / "reference").mkdir(parents=True, exist_ok=True)
    (root / "pages" / "reference" / "pump.md").write_text("---\ntitle: Pump\nkeywords: [water]\n---\n# Pump\n\nIt runs at 06:00.\n")
    subprocess.run(["git", "-C", root, "add", "pages"], check=True)
    subprocess.run(["git", "-C", root, "-c", "user.name=Alice", "-c", "user.email=alice@example.com", "commit", "--quiet", "-m", "add a page"], check=True)
    [page] = own.request("GET", "/api/s/me/browse", key=key)[1]["pages"]
    body = {"path": page["path"], "keywords": [*page["keywords"], "made-up topic"], "shown": page["keywords"]}
    assert own.request("POST", "/api/s/me/keywords", body)[0] == 401
    assert own.request("POST", "/api/s/me/keywords", {"path": page["path"]}, key=key)[0] == 400
    status, saved, _ = own.request("POST", "/api/s/me/keywords", body, key=key)
    assert status == 200 and saved["keywords"] == body["keywords"]
    assert own.request("GET", f"/api/s/me/browse/page?path={page['path']}", key=key)[1]["keywords"] == body["keywords"]
    assert own.request("POST", "/api/s/me/keywords", body, key=key)[0] == 409


def test_models_are_added_changed_and_removed(own):
    key = own.set_up()
    (own.root / "data" / "api.key").write_text("made-up-value\n")

    def ask(method, path="", body=None):
        return own.request(method, f"/api/models{path}", body, key=key)[:2]

    found = ask("GET")[1]
    assert [model["name"] for model in found["models"]] == ["built-in"] and found["keys"] == ["api.key"]
    entry = {"adapter": "openai", "url": "https://api.example/v1", "model": "big-1", "api_key_file": "api.key"}
    status, answer = ask("POST", "/cloud", {"entry": entry, "version": found["version"]})
    assert status == 409 and any("may be sent remotely" in reason for reason in answer["confirm"])
    status, added = ask("POST", "/cloud", {"entry": entry, "version": found["version"], "confirm": True})
    assert status == 200 and [model["name"] for model in added["models"]] == ["built-in", "cloud"] and "made-up-value" not in json.dumps(added)
    assert ask("POST", "/cloud", {"entry": {"daily_limit": 5}, "version": found["version"]})[0] == 409
    assert ask("POST", "/tool", {"entry": {"adapter": "command", "command": ["sh"]}, "version": added["version"], "confirm": True})[0] == 400
    assert ask("DELETE", f"/cloud?version={added['version']}")[0] == 200 and len(ask("GET")[1]["models"]) == 1


def test_the_vacuums_folders_are_listed_for_it(own):
    key = own.set_up()
    assert "no folders are listed" in own.cli("vacuum", "--mounts").stderr
    found = own.request("GET", "/api/vacuum", key=key)[1]
    body = {"folders": [{"name": "notes", "path": "~/notes", "include": ["**/*.md"]}], "version": found["version"]}
    status, saved, _ = own.request("POST", "/api/vacuum", body, key=key)
    assert status == 200 and [folder["name"] for folder in saved["folders"]] == ["notes"]
    assert own.request("POST", "/api/vacuum", body, key=key)[0] == 409
    assert own.request("GET", "/api/vacuum/file", key=key)[0] == 404
    printed = own.cli("vacuum", "--mounts").stdout
    assert printed.startswith("mounted\tnotes=") and "~/notes" in printed
    assert "notes isn't mounted" in own.cli("vacuum").stderr


def test_the_pages_read_only_fields_that_the_server_sends(own):
    key = own.set_up()
    running = subprocess.Popen([KNOWR, "vacuum", "--watch", "--mounted", "notes=0"], env=own.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 30
        while not (health := own.request("GET", "/api/health", key=key)[1])["parts"]:
            assert time.monotonic() < deadline and running.poll() is None
            time.sleep(0.05)
    finally:
        running.terminate()
        running.wait(timeout=20)
    health["defrag"] = own.request("GET", "/api/s/me/defrag", key=key)[1]
    sent = {"health": health, "part": {**health["parts"][0], "state": None}, "state.overview": own.request("GET", "/api/s/me/browse", key=key)[1]}
    unknown, read = [], 0
    for name, answers in (("health", sent | {"now": health}), ("home", sent), ("views", sent), ("pages", sent), ("app", sent), ("configure", sent)):
        script = own.request("GET", f"/static/{name}.js")[1]
        for root, answer in answers.items():
            found = [(chain, "") for chain in re.findall(rf"(?<![\w./]){re.escape(root)}((?:\??\.\w+)+)", script)]
            found += [(chain, names) for names, chain in re.findall(rf"const {{([^}}]*)}} = {re.escape(root)}((?:\.\w+)*);", script)]
            for chain, names in found:
                here = answer
                for field in filter(None, chain.replace("?", "").split(".")):
                    if isinstance(here, dict):
                        read += 1
                        if field not in here:
                            unknown.append(f"{name}.js: {root}{chain}")
                        here = here.get(field)
                taken = [field.partition(":")[0].strip() for field in names.split(",") if field]
                unknown += [f"{name}.js: {root}{chain}.{field}" for field in taken if isinstance(here, dict) and field not in here]
    assert read > 100 and not unknown


def test_a_vacuum_whose_folders_are_all_removed_waits_for_new_ones(own):
    own.set_up()
    log = own.root / "vacuum.log"
    with open(log, "wb") as out:
        running = subprocess.Popen([KNOWR, "vacuum", "--watch", "--mounted", "notes=0"], env=own.env, stdout=out, stderr=subprocess.STDOUT)
    try:
        deadline = time.monotonic() + 30
        while "watching nothing" not in log.read_text():
            assert time.monotonic() < deadline and running.poll() is None, log.read_text()
            time.sleep(0.05)
    finally:
        running.terminate()
        assert running.wait(timeout=20) == 0
