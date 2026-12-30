"""Spaces in a running knowr: renaming one while it's used, who can use it afterward, and each user's default."""

import asyncio
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from knowr import listeners
from knowr.git import Moved, Repo

KNOWR = str(Path(sys.executable).with_name("knowr"))
PASSWORD = "another long password"


@pytest.fixture
def knowr(serve):
    """A knowr with a second space, and alex, who can add to it and is signed in."""
    served = serve().start()
    served.owner = {"Authorization": f"Bearer {served.key}"}
    served.cli("space", "create", "work")
    assert served.local("POST", "/v0/admin/users", {"name": "alex", "password": PASSWORD, "spaces": {"work": "contributor"}}).status == 200
    served.alex = {"Authorization": f"Bearer {served.local('POST', '/v0/sign-in', {'name': 'alex', 'password': PASSWORD}).body['key']}"}
    return served


def rename(served, space: str, name: str, headers=None):
    return served.local("POST", f"/v0/admin/s/{space}/rename", {"name": name}, headers=headers or served.owner)


def tell(served, space: str, text: str, token: str):
    return served.http("POST", f"/v0/s/{space}/tell", {"source": text}, token=token)


def finds(served, space: str, words: str, token: str) -> int:
    answer = served.http("POST", f"/v0/s/{space}/ask", {"query": words}, token=token)
    return answer.body["found"] if answer.status == 200 else -answer.status


def names(served, headers=None) -> list[str]:
    return [space["name"] for space in served.local("GET", "/v0/spaces", headers=headers or served.owner).body["spaces"]]


def test_a_renamed_space_keeps_its_id_and_who_can_use_it(knowr):
    work = knowr.space_id("work")
    token = knowr.client("codex", "write", "work", user="alex")
    assert tell(knowr, "work", "The kiln is serviced in May.\n", token).status == 200
    renamed = knowr.cli("space", "rename", "work", "pottery")
    assert (renamed.stdout, renamed.stderr) == (f"Renamed space work to pottery. Its ID is still {work}.\n", "")
    assert finds(knowr, "pottery", "kiln", token) > 0 and finds(knowr, work, "kiln", token) > 0 and finds(knowr, "_", "kiln", token) > 0
    assert finds(knowr, "work", "kiln", token) == -404 and names(knowr, knowr.alex) == ["alex", "pottery"]
    [alex] = [user for user in knowr.local("GET", "/v0/admin/users").body["users"] if user["name"] == "alex"]
    [codex] = knowr.local("GET", "/v0/admin/clients", headers=knowr.alex).body["clients"]
    assert (alex["spaces"], codex["spaces"]) == ({"pottery": "contributor", "alex": "manager"}, {"pottery": ["ask", "tell", "distill"]})
    shown = knowr.cli("space", "list").stdout.splitlines()
    assert [re.split(r"\s{2,}", line)[:5] for line in shown] == [["NAME", "ID", "KIND", "DEVICE", "DEFAULT"], ["me", knowr.space_id("me"), "device", "knowr's own device", "yes"], ["pottery", work, "shared", "-", "-"]]
    assert knowr.cli("space", "id", "pottery").stdout == knowr.cli("space", "id", work).stdout == f"{work}\n"

    knowr.stop()
    knowr.start()
    assert finds(knowr, "pottery", "kiln", token) > 0 and names(knowr) == ["me", "pottery"]


def test_a_new_space_with_an_old_name_is_another_space(knowr):
    token = knowr.client("codex", "write", "work", user="alex")
    tell(knowr, "work", "The kiln is serviced in May.\n", token)
    assert rename(knowr, "work", "pottery").status == 200
    assert knowr.cli("space", "create", "work").returncode == 0 and knowr.space_id("work") != knowr.space_id("pottery")
    assert tell(knowr, "work", "The desk is by the window.\n", token).status == finds(knowr, "work", "kiln", token) * -1 == 404
    assert names(knowr, knowr.alex) == ["alex", "pottery"] and names(knowr) == ["me", "pottery", "work"]
    owners = knowr.client("owners", "read", "work")
    assert finds(knowr, "work", "kiln", owners) == 0 and finds(knowr, "pottery", "kiln", owners) == -404


def test_only_a_manager_renames_a_space(knowr):
    assert rename(knowr, "work", "pottery", knowr.alex).status == 403
    token = knowr.client("codex", "write", "work")
    assert knowr.local("POST", "/v0/admin/s/work/rename", {"name": "pottery"}, headers={"Authorization": f"Bearer {token}"}).status == 403
    for name, status in (("me", 409), ("Pottery", 400), ("", 400), ("a" * 33, 400), ("..", 400), (None, 400)):
        assert rename(knowr, "work", name).status == status, name
    assert rename(knowr, "nowhere", "pottery").status == 404 and names(knowr) == ["me", "work"]
    taken = knowr.cli("space", "rename", "work", "me")
    assert (taken.returncode, taken.stderr) == (1, "knowr: there's already a space named 'me'\n")


def test_what_goes_on_during_a_rename_is_kept_or_refused_but_never_lost(knowr):
    work = knowr.space_id("work")
    token = knowr.client("codex", "write", "work")
    root = knowr.root / "data" / "spaces"
    with ThreadPoolExecutor(4) as pool:
        told = [pool.submit(tell, knowr, work, f"Shelf {number} holds glaze {number}.\n", token) for number in range(24)]
        asked = [pool.submit(knowr.http, "POST", f"/v0/s/{work}/ask", {"query": "glaze"}, token=token) for _ in range(12)]
        for name, new in (("work", "pottery"), ("pottery", "kiln"), ("kiln", "work")):
            assert rename(knowr, name, new).status == 200
    answers = [answer.result() for answer in told]
    assert {answer.status for answer in answers + [answer.result() for answer in asked]} <= {200, 404, 409}
    kept = {answer.body["change"] for answer in answers if answer.status == 200}
    held = subprocess.run(["git", "-C", str(root / "work"), "for-each-ref", "--format=%(refname:lstrip=4)", "refs/heads/knowr/c"], capture_output=True, text=True, check=True).stdout.split()
    assert kept and set(held) == kept and sorted(path.name for path in root.iterdir()) == ["me", "work"]
    assert finds(knowr, "work", "glaze", token) > 0


def test_a_write_that_waited_through_a_rename_stops(instance):
    space = instance.create_space("work")
    waiting = Repo(space.root)
    instance.rename_space(space, "pottery")
    instance.create_space("work")
    with waiting.write_lock():
        pass
    lock = instance.spaces_dir / "work" / ".git" / "knowr.lock"
    with ThreadPoolExecutor(1) as pool:
        with waiting.write_lock():
            held = pool.submit(lambda: waiting.write_lock().__enter__())
            time.sleep(0.2)
            instance.rename_space(instance.space("work"), "crew")
            instance.create_space("work")
            lock.touch()
        with pytest.raises(Moved, match="work was renamed"):
            held.result(timeout=10)


def test_watchers_go_on_through_a_rename(knowr, tmp_path):
    work, notes = knowr.space_id("work"), tmp_path / "mounts" / "notes"
    notes.mkdir(parents=True)
    (notes / "kiln.md").write_text("The kiln is serviced in May.\n")
    listed = tmp_path / "vacuum.yaml"
    listed.write_text("version: 0\nfolders:\n  - {name: notes, path: ~/notes, include: ['*.md']}\n")
    (knowr.root / "data" / "models.yaml").write_text("version: 0\nmodels:\n  toy: {adapter: command, command: ['true']}\n")
    assert knowr.cli("model", "use", "toy").returncode == 0
    logs = {name: tmp_path / f"{name}.log" for name in ("vacuum", "distill")}
    commands = {"vacuum": ["vacuum", "--folders", str(listed), "--root", str(tmp_path / "mounts"), "--settle", "0"], "distill": ["distill"]}
    running = []

    def says(name: str, words: str, times: int = 1) -> list[str]:
        """The last word of each line with these words, once there are this many."""
        deadline = time.monotonic() + 20
        while len(found := [line.split()[-1] for line in logs[name].read_text().splitlines() if words in line]) < times:
            assert time.monotonic() < deadline, logs[name].read_text()
            time.sleep(0.1)
        return found

    try:
        for name, command in commands.items():
            with open(logs[name], "w") as log:
                running.append(subprocess.Popen([KNOWR, *command, "--space", work if name == "vacuum" else "work", "--watch", "--interval", "1"], env=knowr.env, stdout=log, stderr=subprocess.STDOUT))
        [first] = says("vacuum", "1 source in change")
        assert says("distill", "distilling queued changes in space work with toy") and says("distill", first)
        assert rename(knowr, "work", "pottery").status == 200
        (notes / "glaze.md").write_text("The blue glaze is on the top shelf.\n")
        _, second = says("vacuum", "1 source in change", 2)
        assert {item["change"] for item in knowr.local("GET", "/v0/s/pottery/queue", headers=knowr.owner).body["changes"]} == {first, second} and says("distill", second)
        assert [process.poll() for process in running] == [None, None]
        parts = {part["part"]: part["state"] for part in knowr.local("GET", "/v0/admin/health", headers=knowr.owner).body["parts"]}
        assert parts["distill"]["space"] == "pottery"
    finally:
        for process in running:
            process.kill()
            process.wait()


def test_each_user_chooses_a_default_space(knowr):
    mine = knowr.client("mine", "write", "me", "work")
    knowr.cli("space", "create", "choir")
    default = lambda headers: knowr.local("GET", "/v0/spaces", headers=headers).body["default_space"]
    assert (default(knowr.owner), default(knowr.alex)) == ("me", "work")
    agents = lambda: knowr.http("GET", "/v0/spaces", token=mine).body["default_space"]
    tell(knowr, "work", "The kiln is serviced in May.\n", mine)
    assert agents() == "me" and "kiln" not in knowr.cli("ask", "kiln").stdout.split("\n", 1)[1]
    chosen = knowr.cli("space", "default", "work")
    assert (chosen.stdout, knowr.cli("space", "default").stdout) == ("Your default space is work.\n", "work\n")
    assert agents() == "me" and "kiln" in knowr.cli("ask", "kiln").stdout.split("\n", 1)[1]
    assert rename(knowr, "work", "pottery").status == 200 and default(knowr.owner) == "pottery"
    refused = knowr.local("POST", "/v0/admin/default-space", {"space": "me"}, headers=knowr.alex)
    assert (refused.status, refused.body) == (404, {"error": "there's no space named 'me'"})
    assert knowr.local("POST", "/v0/admin/users/alex", {"spaces": {"pottery": "reader", "choir": "reader"}}, headers=knowr.owner).status == 200
    assert default(knowr.alex) is None
    asked = knowr.local("POST", "/v0/s/_/ask", {"query": "kiln"}, headers=knowr.alex)
    assert (asked.status, asked.body) == (400, {"error": "name a space: choir, pottery"})
    assert knowr.local("POST", "/v0/admin/default-space", {"space": "pottery"}, headers=knowr.alex).body["name"] == "pottery" and default(knowr.alex) == "pottery"
    assert default(knowr.owner) == "pottery"


def test_the_vacuum_goes_on_collecting_into_the_same_space(knowr):
    folders = [{"name": "notes", "path": "~/notes", "include": ["*.md"]}]
    version = knowr.local("GET", "/v0/admin/vacuum").body["version"]
    assert knowr.local("POST", "/v0/admin/vacuum", {"folders": folders, "version": version}).body["space"] == "me"
    assert knowr.cli("space", "default", "work").returncode == 0
    assert rename(knowr, "me", "notes").status == 200
    assert knowr.local("GET", "/v0/admin/vacuum").body["space"] == "notes"
    assert "space" not in yaml.safe_load((knowr.root / "data" / "vacuum.yaml").read_text()), "it's the device's own"


def test_health_says_which_folder_isnt_used(knowr):
    root = knowr.root / "data" / "spaces"
    shutil.copytree(root / "work", root / "copy")
    problems = knowr.local("GET", "/v0/admin/health", headers=knowr.owner).body["problems"]
    assert [problem for problem in problems if "spaces/copy has the same ID as the space work" in problem]
    assert names(knowr) == ["me", "work"] and rename(knowr, "copy", "other").status == 404
    assert not any("spaces/" in problem for problem in knowr.local("GET", "/v0/admin/health", headers=knowr.alex).body["problems"])


def test_a_rename_during_a_question_says_to_try_again(tmp_path):
    here, gone = (SimpleNamespace(name=name, root=tmp_path / name) for name in ("me", "work"))
    here.root.mkdir()
    places = [SimpleNamespace(index=SimpleNamespace(space=space), read_only=False) for space in (here, gone)]
    said = lambda **state: asyncio.run(listeners._server_error(SimpleNamespace(state=SimpleNamespace(**state)), OSError()))
    answers = [said(asked=places), said(space=gone), said(asked=places[:1]), said(space=here), said()]
    assert [answer.status_code for answer in answers] == [409, 409, 500, 500, 500] and b"space work was just renamed" in answers[0].body
