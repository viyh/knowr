"""knowr start, stop, and update: the containers they leave, whatever goes wrong, run with sh against a fake docker."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from knowr.container import ContainerError, options

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "knowr"

FAKE = '''#!{python}
import fcntl, json, os, signal, sys
from pathlib import Path

path = Path({state!r})
lock = open({state!r} + ".lock", "w")
fcntl.flock(lock, fcntl.LOCK_EX)
state = json.loads(path.read_text())
there, images, args = state["containers"], state["images"], sys.argv[1:]
state["calls"].append(args)


def done(text="", code=0):
    path.write_text(json.dumps(state))
    if text:
        print(text, file=sys.stderr if code else sys.stdout)
    sys.exit(code)


def value(box, form):
    label = box["labels"].get("knowr.options", "")
    return {{
        "{{{{.Id}}}}": "id", "{{{{.State.Running}}}} {{{{.State.Restarting}}}}": f"{{str(box['running']).lower()}} false", "{{{{.Image}}}}": box["image"], "{{{{.Config.Image}}}}": box["ref"],
        '{{{{index .Config.Labels "knowr.options"}}}}': label, '{{{{join .Config.Cmd " "}}}}': box["cmd"],
    }}.get(form, f"{{box['image']}} {{box['socket']}}")


if args[0] == "inspect" and args[1] == "--type":
    done(value(there[args[5]], args[4])) if args[5] in there else done("no such container", 1)
if args[0] == "inspect":
    done("[]")
if args[0] == "exec":
    box = there.get(args[1])
    if not box or not box["running"] or box["image"] in state["broken"]:
        done("not running", 1)
    if args[2] == "cat":
        done(state["script"]) if box["image"] not in state["bare"] else done("no such file", 1)
    if args[2] == "python":
        done()
    asked = " ".join(args[3:5])
    done(*state["answers"].get(asked, ["", 0]))
if args[0] == "pull":
    images[args[2]] = state["newest"].get(args[2]) or done("no such image", 1)
    done()
if args[0] == "image":
    if args[1] == "rm":
        state["removed"].append(args[2])
        done()
    done({{"{{{{.Id}}}}": images[args[4]], "{{{{.Created}}}}": "2026-03-10T08:00:00Z"}}[args[3]]) if args[4] in images else done("no such image", 1)
if args[0] == "run" and "knowr.container" in args[-1]:
    done("--env 'NOTE=two words' -v /srv/knowr:/data") if not state["refuses"] else done(state["refuses"], 1)
if args[0] == "run":
    name, ref = args[args.index("--name") + 1], args[-1]
    there[name] = {{"image": images[ref], "ref": ref, "running": images[ref] not in state["broken"], "labels": {{}}, "cmd": "", "socket": "new", "args": args}}
    if state["interrupt"]:
        path.write_text(json.dumps(state))
        os.kill(os.getppid(), signal.SIGTERM)
    done()
if args[0] == "rename":
    there[args[2]] = there.pop(args[1])
if args[0] in ("start", "stop"):
    for name in args[1:] if args[0] == "start" else args[3:]:
        there[name]["running"] = args[0] == "start"
if args[0] == "rm":
    there.pop(args[-1], None)
done("the end of the log" if args[0] == "logs" else "")
'''
WATCHER = '''docker rm -f "$KNOWR_CONTAINER${0#knowr}" && echo "$0 $*" >> "$STARTED"'''
PLAIN = {"vacuum": "knowr vacuum --mounted notes=1a2b --watch", "distill": "knowr distill --watch --keep-failed /data/failed-runs"}


class Docker:
    def __init__(self, folder: Path) -> None:
        self.path, self.started, self.bin = folder / "state.json", folder / "started", folder / "bin"
        self.bin.mkdir()
        (self.bin / "docker").write_text(FAKE.format(python=sys.executable, state=str(self.path)))
        (self.bin / "docker").chmod(0o755)
        self.state = {
            "containers": {}, "images": {"viyh/knowr": "one"}, "newest": {"viyh/knowr": "two"}, "broken": [], "bare": [], "removed": [], "calls": [],
            "refuses": "", "interrupt": False, "script": WATCHER, "answers": {"--version": ["knowr 2.0", 0], "vacuum --mounts": ["knowr: no folders are listed", 1], "model use": ["knowr: no model is chosen", 1]},
        }

    def add(self, name: str, *, options: str = "", cmd: str = "", running: bool = True, image: str = "one") -> None:
        self.state["containers"][name] = {"image": image, "ref": "viyh/knowr", "running": running, "labels": {"knowr.options": options} if options else {}, "cmd": cmd, "socket": "old"}

    def watchers(self) -> None:
        self.add("knowr-vacuum", options="claude-code --path '/srv/my files'")
        self.add("knowr-distill", cmd=PLAIN["distill"])

    def knowr(self, *args: str) -> subprocess.CompletedProcess:
        self.path.write_text(json.dumps(self.state))
        env = os.environ | {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "KNOWR_CONTAINER": "knowr", "STARTED": str(self.started)}
        result = subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=60)
        self.state = json.loads(self.path.read_text())
        return result

    def running(self) -> dict[str, str]:
        return {name: box["image"] for name, box in self.state["containers"].items() if box["running"]}

    def watched(self) -> list[str]:
        return self.started.read_text().splitlines() if self.started.exists() else []


@pytest.fixture
def docker(tmp_path):
    fake = Docker(tmp_path)
    fake.add("knowr")
    return fake


def test_update_starts_the_new_version_as_the_old_one_was(docker):
    docker.watchers()
    result = docker.knowr("update")
    assert result.returncode == 0, result.stderr
    assert "knowr is updated: knowr 2.0, built 2026-03-10" in result.stdout
    assert docker.running() == {"knowr": "two"} and list(docker.state["containers"]) == ["knowr"]
    assert docker.state["containers"]["knowr"]["args"] == ["run", "-d", "--name", "knowr", "--env", "NOTE=two words", "-v", "/srv/knowr:/data", "viyh/knowr"]
    assert docker.watched() == ["knowr-vacuum --watch claude-code --path /srv/my files", "knowr-distill "]
    assert docker.state["removed"] == ["one"]
    stops = [call for call in docker.state["calls"] if call[0] == "stop"]
    assert stops == [["stop", "-t", "300", "knowr-vacuum", "knowr-distill"], ["stop", "-t", "30", "knowr"]]


def test_update_leaves_a_stopped_watcher_stopped(docker):
    docker.watchers()
    docker.state["containers"]["knowr-vacuum"]["running"] = False
    assert docker.knowr("update").returncode == 0
    assert docker.watched() == ["knowr-distill "]


def test_update_does_nothing_without_a_newer_image(docker):
    docker.state["newest"]["viyh/knowr"] = "one"
    result = docker.knowr("update")
    assert (result.returncode, result.stdout) == (0, "Getting viyh/knowr\nknowr is up to date\n")
    assert not [call for call in docker.state["calls"] if call[0] in ("stop", "rename", "rm")]


@pytest.mark.parametrize("fails", ["broken", "interrupt"])
def test_an_update_that_fails_goes_back(docker, fails):
    docker.watchers()
    docker.state[fails] = ["two"] if fails == "broken" else True
    result = docker.knowr("update")
    assert result.returncode == 1
    assert "the end of the log" in result.stderr + result.stdout and "so the version before is running again" in result.stderr
    assert docker.running() == {"knowr": "one", "knowr-vacuum": "one", "knowr-distill": "one"}
    assert "knowr-old" not in docker.state["containers"] and docker.state["removed"] == [] and docker.watched() == []


@pytest.mark.parametrize(
    ("change", "error"),
    [
        (lambda docker: docker.state.update(refuses="it can't be repeated"), "it can't be repeated\nknowr: nothing changed"),
        (lambda docker: docker.state["newest"].clear(), "couldn't get viyh/knowr; nothing changed"),
        (lambda docker: docker.add("knowr-old", running=False), "the last update didn't finish"),
        (lambda docker: docker.add("knowr-vacuum", cmd="knowr vacuum claude-code --watch"), "started by an older script"),
        (lambda docker: docker.add("knowr-vacuum", cmd=PLAIN["vacuum"].replace("--watch", "--space crew --watch")), "started by an older script"),
        (lambda docker: docker.state["containers"].clear(), "there's no container named knowr"),
    ],
)
def test_update_refuses_before_it_changes_anything(docker, change, error):
    change(docker)
    before = {name: dict(box) for name, box in docker.state["containers"].items()}
    result = docker.knowr("update")
    assert result.returncode == 1 and error in result.stderr
    assert docker.state["containers"] == before


def test_update_takes_an_older_scripts_watchers_when_they_had_no_options(docker):
    docker.add("knowr-vacuum", cmd=PLAIN["vacuum"])
    assert docker.knowr("update").returncode == 0
    assert docker.watched() == ["knowr-vacuum --watch"]


def test_update_can_change_to_an_image_thats_here(docker):
    docker.state["images"]["knowr:dev"] = "three"
    assert docker.knowr("update", "--image", "knowr:dev", "--no-pull").returncode == 0
    assert docker.running() == {"knowr": "three"}
    assert not [call for call in docker.state["calls"] if call[0] == "pull"]


def test_start_starts_what_is_set_up_and_says_what_isnt(docker):
    docker.state["containers"]["knowr"]["running"] = False
    result = docker.knowr("start")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "knowr is running\nThe vacuum isn't running: no folders are listed\nDistilling isn't running: no model is chosen\n"
    docker.state["answers"] |= {"vacuum --mounts": ["", 0], "model use": ["llama", 0]}
    assert docker.knowr("start").stdout == "knowr is running\nThe vacuum is running\nDistilling is running\n"
    assert docker.watched() == ["knowr-vacuum --watch", "knowr-distill "]


def test_start_leaves_distilling_alone_if_it_matches(docker):
    docker.watchers()
    docker.state["answers"]["model use"] = ["llama", 0]
    assert docker.knowr("start").returncode == 0
    assert docker.watched() == ["knowr-vacuum --watch claude-code --path /srv/my files"]
    docker.add("knowr", image="two")
    assert docker.knowr("start").returncode == 0
    assert docker.watched()[-1] == "knowr-distill "


def test_start_goes_back_after_an_update_that_was_cut_off(docker):
    docker.state["containers"] = {"knowr-old": docker.state["containers"]["knowr"] | {"running": False}}
    result = docker.knowr("start")
    assert result.returncode == 0 and "The last update didn't finish" in result.stdout
    assert docker.running() == {"knowr": "one"}


def test_start_needs_an_image_with_the_scripts(docker):
    docker.state["answers"]["vacuum --mounts"] = ["", 0]
    docker.state["bare"] = ["one"]
    result = docker.knowr("start")
    assert result.returncode == 1 and "run knowr update" in result.stderr


def test_stop_stops_the_watchers_first(docker):
    docker.watchers()
    assert docker.knowr("stop").returncode == 0
    assert docker.running() == {}
    assert [call[3:] for call in docker.state["calls"] if call[0] == "stop"] == [["knowr-vacuum", "knowr-distill"], ["knowr"]]


@pytest.mark.parametrize("args", [["start", "now"], ["stop", "--force"], ["update", "--image"], ["update", "now"]])
def test_usage_errors(docker, args):
    result = docker.knowr(*args)
    assert result.returncode == 2 and result.stderr.startswith("Usage: knowr start")


IMAGE = {"Config": {"Env": ["PATH=/opt/knowr/bin", "KNOWR_UI_PORT=8767"], "Cmd": ["knowr", "serve"], "User": "knowr", "Labels": None}}


def described(host: dict | None = None, config: dict | None = None, mounts: list | None = None, networks: tuple = ("bridge",)) -> dict:
    """What docker inspect says about a container, with Docker's own values for what isn't given."""
    usual = {
        "Binds": ["/srv/knowr:/data"], "NetworkMode": "bridge", "RestartPolicy": {"Name": "no", "MaximumRetryCount": 0}, "LogConfig": {"Type": "json-file", "Config": {}}, "PortBindings": {},
        "IpcMode": "private", "CgroupnsMode": "private", "Runtime": "runc", "ShmSize": 67108864, "ConsoleSize": [0, 0], "MaskedPaths": ["/proc/kcore"], "ReadonlyPaths": ["/proc/bus"], "Memory": 0, "CapAdd": None,
    }
    return {
        "Id": "8b74f4c9edd2aa", "Config": IMAGE["Config"] | {"Hostname": "8b74f4c9edd2", "Domainname": ""} | (config or {}), "HostConfig": usual | (host or {}),
        "Mounts": mounts or [{"Type": "bind", "Destination": "/data"}, {"Type": "volume", "Name": "f00d", "Destination": "/run/knowr"}], "NetworkSettings": {"Networks": dict.fromkeys(networks, {})},
    }


@pytest.mark.parametrize(
    ("host", "config", "expected"),
    [
        ({}, {}, []),
        ({"PortBindings": {"8767/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8767"}, {"HostIp": "::1", "HostPort": "8767"}], "8765/tcp": [{"HostIp": "", "HostPort": "80"}]}}, {}, ["--publish", "127.0.0.1:8767:8767/tcp", "--publish", "[::1]:8767:8767/tcp", "--publish", "80:8765/tcp"]),
        ({"RestartPolicy": {"Name": "on-failure", "MaximumRetryCount": 3}}, {}, ["--restart", "on-failure:3"]),
        ({}, {"User": "1200:1200", "Env": [*IMAGE["Config"]["Env"][:1], "KNOWR_UI_PORT=", "TZ=Europe/Oslo"]}, ["--env", "KNOWR_UI_PORT=", "--env", "TZ=Europe/Oslo"]),
        ({"Memory": 1073741824, "NanoCpus": 1500000000, "ReadonlyRootfs": True, "CapDrop": ["ALL"]}, {}, ["--read-only", "--memory", "1073741824", "--cap-drop", "ALL", "--cpus", "1.5"]),
        ({"LogConfig": {"Type": "json-file", "Config": {"max-size": "10m"}}}, {"Hostname": "library", "Labels": {"shelf": "two"}}, ["--hostname", "library", "--label", "shelf=two", "--log-driver", "json-file", "--log-opt", "max-size=10m"]),
        ({"Mounts": [{"Type": "volume", "Source": "cache", "Target": "/var/cache/knowr", "ReadOnly": True}], "Tmpfs": {"/tmp": ""}}, {}, ["--mount", "type=volume,src=cache,dst=/var/cache/knowr,readonly", "--tmpfs", "/tmp"]),
    ],
)
def test_options_are_read_back(host, config, expected):
    found = options(described(host, config), IMAGE)
    start = ["--user", config.get("User", "knowr")]
    assert found[:2] == start
    rest = found[2:]
    at = rest.index("--volume")
    assert rest[at : at + 2] == ["--volume", "/srv/knowr:/data"]
    assert sorted(rest[:at] + rest[at + 2 :]) == sorted(expected)


@pytest.mark.parametrize(
    ("container", "error"),
    [
        (described({"Ulimits": [{"Name": "nofile"}], "Privileged": True}), "can't repeat: Privileged and Ulimits"),
        (described({"AutoRemove": True}), "AutoRemove"),
        (described(config={"Cmd": ["sleep", "9"]}), "Cmd"),
        (described(config={"Labels": {"com.docker.compose.project": "crew"}}), "Docker Compose runs it"),
        (described({"Binds": None}, mounts=[{"Type": "volume", "Name": "f00d", "Destination": "/data"}]), "would be left behind"),
        (described({"Mounts": [{"Type": "bind", "Source": "/srv/a,b", "Target": "/b"}]}), "/srv/a,b"),
        (described({"Mounts": [{"Type": "bind", "Source": "/srv", "Target": "/b", "BindOptions": {"Propagation": "shared"}}]}), "Mounts.BindOptions"),
        (described(networks=("bridge", "crew")), "more than one network"),
    ],
)
def test_a_container_that_cant_be_repeated_is_refused(container, error):
    with pytest.raises(ContainerError, match=error):
        options(container, IMAGE)


def test_a_named_volume_for_the_data_is_kept():
    container = described({"Binds": ["knowr:/data"]}, mounts=[{"Type": "volume", "Name": "knowr", "Destination": "/data"}])
    assert "knowr:/data" in options(container, IMAGE)
