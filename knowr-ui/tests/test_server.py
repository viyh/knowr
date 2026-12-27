"""The web UI end to end: a browser's requests go to knowr-ui, run by a real `knowr serve`, and on to its API.

These tests use only knowr's public interface: its executable and its API.
"""

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

KNOWR = str(Path(sys.executable).with_name("knowr"))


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

    def request(self, method, path, body=None, session=None, **headers):
        """A request's status, JSON or text answer, and headers. A header given as None isn't sent."""
        sent = {"Host": f"127.0.0.1:{self.port}", "Content-Type": "application/json"} | ({"Authorization": f"Bearer {session}"} if session else {})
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

    def link(self):
        return re.fullmatch(rf"http://127\.0\.0\.1:{self.port}/#code=(\S+)\n\nOpen it within 10 minutes\. It works once\.\n", self.cli("ui").stdout)[1]

    def sign_in(self):
        code = self.link()
        return code, self.request("POST", "/sign-in", {"code": code})[1]["session"]


@pytest.fixture(scope="module")
def ui(tmp_path_factory):
    running = UI(tmp_path_factory.mktemp("ui")).start()
    yield running
    running.process.terminate()
    assert running.process.wait(timeout=20) == 0
    with pytest.raises(OSError):
        running.request("GET", "/")


@pytest.fixture(scope="module")
def session(ui):
    return ui.sign_in()[1]


def test_the_page_runs_only_its_own_scripts(ui):
    status, page, headers = ui.request("GET", "/")
    assert status == 200 and '<div id="app">' in page
    policy = headers["content-security-policy"]
    assert "default-src 'none'" in policy and "script-src 'self'" in policy and "frame-ancestors 'none'" in policy and "unsafe" not in policy
    assert ui.request("GET", "/static/app.js")[0] == 200
    assert ui.request("GET", "/static/../server.py")[0] == 404


def test_a_link_signs_in_once(ui):
    code, session = ui.sign_in()
    assert ui.request("GET", "/api/spaces", session=session)[1]["spaces"][0]["name"] == "me"
    status, answer, _ = ui.request("POST", "/sign-in", {"code": code})
    assert status == 401 and "used already" in answer["error"]
    assert ui.request("POST", "/sign-out", {}, session=session)[0] == 200
    assert ui.request("GET", "/api/spaces", session=session)[0] == 401


def test_a_sign_in_lasts_as_long_as_the_setting(ui):
    config, kept = ui.root / "data" / "config.yaml", ui.root / "data" / "sessions.json"
    before, known = config.read_text(), set(json.loads(kept.read_text())["sessions"]) if kept.exists() else set()
    try:
        for text, lasts in ((before, 30 * 86400), (before + "web_ui:\n  sign_in_lasts: 12h\n", 12 * 3600), ("not: [valid", 30 * 86400)):
            code = ui.link()
            config.write_text(text)
            assert ui.request("POST", "/sign-in", {"code": code})[0] == 200
            config.write_text(before)
            sessions = json.loads(kept.read_text())["sessions"]
            [new] = set(sessions) - known
            known.add(new)
            assert abs(sessions[new] - time.time() - lasts) < 60
    finally:
        config.write_text(before)


@pytest.mark.parametrize("path", ["/api/spaces", "/api/health", "/api/log", "/api/connect", "/api/s/me/browse", "/api/s/me/used", "/api/s/me/changes", "/api/s/me/recent"])
def test_every_request_needs_a_session(ui, path):
    assert ui.request("GET", path)[0] == 401
    assert ui.request("GET", path, session="wrong")[0] == 401


def test_other_sites_and_hosts_are_refused(ui, session):
    for origin in ("http://evil.example", "http://127.0.0.1:1", "null", f"https://127.0.0.1:{ui.port}"):
        assert ui.request("POST", "/api/s/me/changes/c0000000z/approve", {}, session=session, origin=origin)[0] == 403
    assert ui.request("GET", "/", host="evil.example")[0] == 403
    assert ui.request("GET", "/", host=f"localhost:{ui.port}")[0] == 200


@pytest.mark.parametrize("method,path", [
    ("GET", "/api/tokens"), ("POST", "/api/tokens"), ("GET", "/api/members"), ("POST", "/api/spaces"), ("POST", "/api/s/me/rebuild"),
    ("POST", "/api/health/reports"), ("POST", "/api/health/stop"), ("POST", "/api/ui/link"), ("GET", "/api/s/me/browse/..%2F..%2F..%2Ftokens"), ("POST", "/api/s/me/changes/c0000000z/drop"),
])  # fmt: skip
def test_only_review_and_browsing_get_through(ui, session, method, path):
    status, answer, _ = ui.request(method, path, {} if method == "POST" else None, session=session)
    assert (status, answer["error"]) == (404, "the web UI has no such request")


def test_health_shows_the_sign_in_and_that_the_web_ui_runs(ui, session):
    status, found, _ = ui.request("GET", "/api/health", session=session)
    assert status == 200 and {"name": "The web UI", "running": True} in found["services"]
    [entered] = ui.request("GET", "/api/log?action=sign-in&outcome=ok&limit=1", session=session)[1]["records"]
    assert entered["mode"] == "code" and ui.request("GET", f"/api/log/{entered['id']}", session=session)[1] == {"record": entered, "text": None}
    assert ui.request("GET", "/api/s/me/used", session=session)[1]["days"] == 90
    assert found["problems"] == []
    status, answer, _ = ui.request("POST", "/api/health/pause", {"part": "vacuum"}, session=session)
    assert (status, answer["error"]) == (400, "the vacuum isn't running")
    status, answer, _ = ui.request("POST", "/api/health/again", {"space": "me", "change": "c0000000z"}, session=session)
    assert (status, answer["error"]) == (400, "no running model gave up on that change")


def test_it_shows_how_to_connect_each_agent(ui, session):
    status, found, _ = ui.request("GET", "/api/connect", session=session)
    assert status == 200
    assert [agent["name"] for agent in found["agents"]] == ["Claude Code", "Codex", "agy", "Copilot", "Claude Desktop", "Ollama"]


def test_the_model_that_distills_can_be_chosen_but_not_changed(ui, session):
    (ui.root / "data" / "models.yaml").write_text("version: 0\nmodels:\n  small:\n    adapter: openai\n    url: http://host.docker.internal:9/v1\n    model: small-1\n")
    status, answer, _ = ui.request("POST", "/api/model", {"model": "small"}, session=session)
    assert status == 200 and (answer["name"], answer["before"]) == ("small", None)
    found = ui.request("GET", "/api/health", session=session)[1]["distilling"]
    assert found["model"] == "small" and [item["model"] for item in found["models"]] == ["small-1"]
    assert ui.request("POST", "/api/model", {"model": "other"}, session=session)[0] == 400
    assert ui.request("POST", "/api/model", {"model": "small", "url": "http://example.com"}, session=session)[0] == 400
    assert ui.request("GET", "/api/model", session=session)[0] == 404


def test_a_token_can_be_revoked_but_not_made_or_listed(ui, session):
    assert ui.cli("token", "create", "ui-try", "--scope", "read").returncode == 0
    assert ui.request("DELETE", "/api/tokens/ui-try")[0] == 401
    assert ui.request("DELETE", "/api/tokens/ui-try", session=session)[:2] == (200, {"name": "ui-try", "revoked": True})
    assert "ui-try" not in ui.cli("token", "list").stdout
    assert ui.request("DELETE", "/api/s/me/changes/c0000000z", session=session)[0] == 404
    assert ui.request("POST", "/api/health/disconnect", {"id": "0123456789abcdef"}, session=session)[0] == 400
    assert ui.request("POST", "/api/search-model/reindex", {}, session=session)[0] == 200


def test_browsing_and_deciding(ui, session):
    def ask(method, path, body=None):
        return ui.request(method, f"/api/s/me/{path}", body, session=session)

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
    assert ask("POST", f"changes/{first['change']}/approve", {"by": "owner", "head": "0" * 40})[0] == 409
    assert ask("POST", f"changes/{first['change']}/approve", {"by": "owner", "head": shown["head"]})[1]["status"] == "applied"
    assert ask("POST", f"changes/{second['change']}/reject", {"by": "owner", "reason": "Wrong circuit", "head": second["head"]})[1]["status"] == "rejected"
    assert ask("GET", "changes")[1]["changes"] == []
    assert ask("GET", "recent?since=1d")[1]["changes"][0]["decision"] == "approved by owner"
    status, answer, _ = ask("POST", f"changes/{first['change']}/undo", {"by": "owner", "reason": "Testing"})
    assert status == 409 and "nothing left to undo" in answer["error"]
    assert ask("GET", "browse/page?path=pages/reference/none.md")[0] == 404


def test_erasing_a_source(ui, session):
    source = json.loads(ui.cli("tell", "-", input="The cellar safe opens with marmalade.\n").stdout)["source"]
    refused = ui.cli("erase", source)
    assert refused.returncode != 0 and "interactive terminal" in refused.stderr
    shown = ui.cli("erase", source, "--dry-run")
    assert shown.returncode == 0 and source in shown.stdout and "Nothing changed." in shown.stdout
    status, found, _ = ui.request("GET", f"/api/s/me/erase?source={source}", session=session)
    assert status == 200 and found["versions"] == [source] and found["claims"] == []
    assert ui.request("POST", "/api/s/me/erase", {"source": source}, session=session)[0] == 400
    assert ui.request("POST", "/api/s/me/erase", {"source": source, "key": "0"}, session=session)[0] == 409
    status, done, _ = ui.request("POST", "/api/s/me/erase", {"source": source, "key": found["key"]}, session=session)
    assert status == 200 and done["change"]
    assert ui.request("GET", f"/api/s/me/erase?source={source}", session=session)[0] == 404
    assert ui.request("GET", "/api/s/me/recent?since=1d", session=session)[1]["changes"][0]["decision"] == "erased by owner"


def test_adding_something_new(ui, session):
    def add(text, **fields):
        return ui.request("POST", "/api/s/me/tell", {"source": text, **fields}, session=session)

    status, receipt, _ = add("The well pump is on circuit 9.\n", note="From the panel label")
    assert (status, receipt["status"]) == (200, "queued")
    shown = ui.request("GET", f"/api/s/me/changes/{receipt['change']}", session=session)[1]
    assert (shown["sources"][0]["channel"], shown["sources"][0]["trust"]) == ("ui", "owner")
    assert ui.request("GET", "/api/s/me/browse/search?q=well+pump", session=session)[1]["found"] == 1
    assert add("  ")[0] == 422
    assert add("x", channel="mcp")[0] == 400
    assert ui.request("POST", "/api/s/me/tell", {"source": "x"})[0] == 401
    assert ui.request("POST", f"/api/s/me/changes/{receipt['change']}/reject", {"by": "owner", "reason": "Testing"}, session=session)[0] == 200


def test_settling_a_dispute_reaches_the_service(ui, session):
    status, answer, _ = ui.request("POST", "/api/s/me/disputes/k000000", {"keep": ["k000000"], "by": "owner"}, session=session)
    assert status == 409 and "isn't disputing" in answer["error"]
    for body in ({}, {"keep": [], "remove": []}, {"keep": "k000000"}, {"remove": [1]}):
        assert ui.request("POST", "/api/s/me/disputes/k000000", body, session=session)[0] == 400


def test_undoing_takes_a_claim_back(ui, session):
    def ask(method, path, body=None):
        return ui.request(method, f"/api/s/me/{path}", body, session=session)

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
    assert ask("POST", f"changes/{applied['change']}/undo", {"by": "owner", "reason": "Testing"})[1]["status"] == "undone"
    assert ask("GET", "browse/page?path=pages/reference/kiln.md")[0] == 404


def test_a_large_request_is_refused(ui, session):
    assert ui.request("POST", "/api/s/me/changes/c0000000z/reject", {"reason": "x" * (5 * 1024 * 1024)}, session=session)[0] == 413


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
    assert own.sign_in() and "docker exec -i kb knowr mcp" in own.request("GET", "/api/connect", session=own.sign_in()[1])[1]["agents"][0]["steps"][1]["copy"]


def test_a_restart_keeps_browsers_signed_in_and_signing_out_everywhere_ends_them(own):
    session, other = own.sign_in()[1], own.sign_in()[1]
    kept = own.root / "data" / "sessions.json"
    assert kept.stat().st_mode & 0o777 == 0o600 and session not in kept.read_text()
    assert own.request("POST", "/api/restart", {})[0] == 401
    before = own.request("GET", "/api/health", session=session)[1]["started"]
    (own.root / "data" / "config.yaml").write_text("version: 0\ntimezone: Nowhere/Town\n")
    status, answer, _ = own.request("POST", "/api/restart", {}, session=session)
    assert status == 409 and "Nowhere/Town" in answer["error"]
    (own.root / "data" / "config.yaml").write_text("version: 0\ntimezone: Asia/Tokyo\n")
    assert own.request("POST", "/api/restart", {}, session=session)[0] == 202
    deadline = time.monotonic() + 30
    while True:
        assert time.monotonic() < deadline and own.process.poll() is None, (own.root / "service.log").read_text()
        try:
            status, found, _ = own.request("GET", "/api/health", session=session)
            if status == 200 and found["started"] != before:
                break
        except OSError:
            pass
        time.sleep(0.05)
    assert "time zone Asia/Tokyo" in (own.root / "service.log").read_text()
    assert own.request("POST", "/sign-out-all", {}, session="wrong")[0] == 401
    assert own.request("POST", "/sign-out-all", {}, session=session)[0] == 200
    assert [own.request("GET", "/api/spaces", session=key)[0] for key in (session, other)] == [401, 401]


def test_settings_are_shown_saved_and_guarded(own):
    session = own.sign_in()[1]
    assert own.request("GET", "/api/s/me/settings")[0] == 401
    found = own.request("GET", "/api/s/me/settings", session=session)[1]
    assert found["settings"]["config.ask.default_budget"]["value"] == found["settings"]["config.ask.default_budget"]["default"]

    def save(settings, **more):
        versions = {name: file["version"] for name, file in own.request("GET", "/api/s/me/settings", session=session)[1]["files"].items()}
        return own.request("POST", "/api/s/me/settings", {"settings": settings, "versions": versions, **more}, session=session)[:2]

    assert save({"config.ask.default_budget": 3000, "approvals.wait.removal": True})[0] == 200
    log = subprocess.run(["git", "-C", own.root / "data" / "spaces" / "me", "log", "-1", "--format=%s"], capture_output=True, text=True).stdout
    assert log == "knowr: change settings\n"
    status, answer = save({"approvals.wait.removal": False})
    assert status == 409 and answer["confirm"] == ["Removed claims no longer wait for you."]
    assert save({"approvals.wait.removal": False}, confirm=True)[0] == 200
    assert save({"config.ask.default_budget": 1})[0] == 400 and save({"config.version": 1})[0] == 400
    assert own.request("GET", "/api/s/me/settings", session=session)[1]["settings"]["config.ask.default_budget"]["value"] == 3000
    [first, *_] = own.request("GET", "/api/log?action=settings&outcome=ok", session=session)[1]["records"]
    assert (first["client"], first["interface"], first["targets"]) == ("knowr-ui", "web", ["approvals.wait.removal"])


def test_a_pages_keywords_can_be_changed(own):
    session, root = own.sign_in()[1], own.root / "data" / "spaces" / "me"
    (root / "pages" / "reference").mkdir(parents=True, exist_ok=True)
    (root / "pages" / "reference" / "pump.md").write_text("---\ntitle: Pump\nkeywords: [water]\n---\n# Pump\n\nIt runs at 06:00.\n")
    subprocess.run(["git", "-C", root, "add", "pages"], check=True)
    subprocess.run(["git", "-C", root, "-c", "user.name=Alice", "-c", "user.email=alice@example.com", "commit", "--quiet", "-m", "add a page"], check=True)
    [page] = own.request("GET", "/api/s/me/browse", session=session)[1]["pages"]
    body = {"path": page["path"], "keywords": [*page["keywords"], "made-up topic"], "shown": page["keywords"]}
    assert own.request("POST", "/api/s/me/keywords", body)[0] == 401
    assert own.request("POST", "/api/s/me/keywords", {"path": page["path"]}, session=session)[0] == 400
    status, saved, _ = own.request("POST", "/api/s/me/keywords", body, session=session)
    assert status == 200 and saved["keywords"] == body["keywords"]
    assert own.request("GET", f"/api/s/me/browse/page?path={page['path']}", session=session)[1]["keywords"] == body["keywords"]
    assert own.request("POST", "/api/s/me/keywords", body, session=session)[0] == 409


def test_models_are_added_changed_and_removed(own):
    session = own.sign_in()[1]
    (own.root / "data" / "api.key").write_text("made-up-value\n")

    def ask(method, path="", body=None):
        return own.request(method, f"/api/models{path}", body, session=session)[:2]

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
    session = own.sign_in()[1]
    assert "no folders are listed" in own.cli("vacuum", "--mounts").stderr
    found = own.request("GET", "/api/vacuum", session=session)[1]
    body = {"folders": [{"name": "notes", "path": "~/notes", "include": ["**/*.md"]}], "version": found["version"]}
    status, saved, _ = own.request("POST", "/api/vacuum", body, session=session)
    assert status == 200 and [folder["name"] for folder in saved["folders"]] == ["notes"]
    assert own.request("POST", "/api/vacuum", body, session=session)[0] == 409
    assert own.request("GET", "/api/vacuum/file", session=session)[0] == 404
    printed = own.cli("vacuum", "--mounts").stdout
    assert printed.startswith("mounted\tnotes=") and "~/notes" in printed
    assert "notes isn't mounted" in own.cli("vacuum").stderr


def test_a_vacuum_whose_folders_are_all_removed_waits_for_new_ones(own):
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
