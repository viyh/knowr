"""knowr install, start, stop, update, and vacuum: the containers and files they leave, whatever goes wrong, run with sh against a fake docker."""

import json
import os
import socket
import subprocess
import sys
from pathlib import Path

import pytest

from knowr import cli
from knowr.container import ContainerError, options

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "knowr"

FAKE = '''#!{python}
import fcntl, json, os, signal, subprocess, sys
from pathlib import Path

if "knowr.container" in sys.argv[-1]:
    sys.stdin.read()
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
        "{{{{.Id}}}}": "id", "{{{{.State.Running}}}} {{{{.State.Restarting}}}}": f"{{str(box['running']).lower()}} false", "{{{{.Image}}}}": box["image"], "{{{{.Config.Image}}}}": box["ref"], "{{{{range .Mounts}}}}{{{{.Destination}}}} {{{{end}}}}": " ".join(box.get("sees", [])),
        '{{{{index .Config.Labels "knowr.options"}}}}': label, '{{{{join .Config.Cmd " "}}}}': box["cmd"],
    }}.get(form, box.get("port", "8765") if "PortBindings" in form else box.get("network", "bridge") if "NetworkMode" in form else f"{{box['image']}} {{box['socket']}}")


if args[0] == "inspect" and args[1] == "--type":
    done(value(there[args[5]], args[4])) if args[5] in there else done("no such container", 1)
if args[0] == "inspect":
    done("[]") if args[2] in images.values() or args[2] in state["untagged"] else done("no such object", 1)
if args[0] == "exec":
    if args[1] == "--env":
        args = [args[0], *args[3:]]
    box = there.get(args[1])
    if not box or not box["running"] or box["image"] in state["broken"]:
        done("not running", 1)
    if args[2] == "cat":
        done(state["script"]) if box["image"] not in state["bare"] else done("no such file", 1)
    if args[2] == "python":
        done(subprocess.run([sys.executable, *args[3:]], capture_output=True, text=True).stdout.strip() if "datetime" in args[4] else "")
    if args[2] == "sh" and "KNOWR_PORT" in args[4]:
        done("8765")
    if args[2] == "sh":
        done("\\n".join(state["keys"]))
    asked = " ".join(args[3:5])
    done(*state["answers"].get(asked, ["", 0]))
if args[0] == "network":
    done() if args[2] == "agents" else done("no such network", 1)
if args[0] == "pull":
    images[args[2]] = state["newest"].get(args[2]) or done("no such image", 1)
    done()
if args[0] == "image":
    if args[1] == "rm":
        state["removed"].append(args[2])
        done()
    if "RepoTags" in args[3]:
        done("".join(f"{{ref if ':' in ref else ref + ':latest'}} " for ref, image in images.items() if image == args[4]))
    found = images.get(args[4]) or (args[4] if args[4] in state["untagged"] else None)
    done({{"{{{{.Id}}}}": found, "{{{{.Created}}}}": "2026-03-10T08:00:00Z"}}[args[3]]) if found else done("no such image", 1)
if args[0] == "run" and "knowr.container" in args[-1]:
    done("--env 'NOTE=two words' -v /srv/knowr:/data") if not state["refuses"] else done(state["refuses"], 1)
if args[0] == "run" and "cat" in args:
    done(state["host"])
if args[0] == "run" and "--entrypoint" in args:
    done("the port is already allocated", 125) if state["taken"] else done()
if args[0] == "run":
    name, ref = args[args.index("--name") + 1], args[-1]
    there[name] = {{"image": images[ref], "ref": ref, "running": images[ref] not in state["broken"], "labels": {{}}, "cmd": "", "socket": "new", "args": args}}
    if state["interrupt"]:
        path.write_text(json.dumps(state))
        os.kill(os.getppid(), signal.SIGTERM)
    done() if not state["taken"] else done("the port is already allocated", 125)
if args[0] == "rename":
    there[args[2]] = there.pop(args[1])
if args[0] in ("start", "stop"):
    for name in args[1:] if args[0] == "start" else args[3:]:
        there[name]["running"] = args[0] == "start"
if args[0] == "rm":
    there.pop(args[-1], None)
done("the end of the log" if args[0] == "logs" else "")
'''
COPIES = "knowr-copies:/var/cache/knowr/copies"
WATCHER = '''docker rm -f "$KNOWR_CONTAINER${0#knowr}" && echo "$0 $*" >> "$STARTED"'''
PLAIN = {"vacuum": "knowr vacuum --mounted notes=1a2b --watch", "distill": "knowr distill --watch --keep-failed /data/failed-runs --every-space"}


class Docker:
    def __init__(self, folder: Path) -> None:
        self.path, self.started, self.bin, self.home = folder / "state.json", folder / "started", folder / "bin", folder / "home"
        self.command = self.home / ".local" / "bin" / "knowr"
        self.bin.mkdir()
        self.home.mkdir()
        (self.bin / "docker").write_text(FAKE.format(python=sys.executable, state=str(self.path)))
        (self.bin / "docker").chmod(0o755)
        self.state = {
            "containers": {}, "images": {"viyh/knowr": "one"}, "newest": {"viyh/knowr": "two"}, "untagged": ["one"], "broken": [], "bare": [], "removed": [], "calls": [],
            "refuses": "", "interrupt": False, "taken": False, "keys": [], "host": SCRIPT.read_text().rstrip(), "script": WATCHER, "answers": {"--version": ["knowr 2.0", 0], "vacuum --mounts": ["knowr: no folders are listed", 1], "model use": ["knowr: no model is chosen", 1], "setup": ["http://127.0.0.1:8767/#setup=a-code", 0]},
        }

    def add(self, name: str, *, options: str = "", cmd: str = "", running: bool = True, image: str = "one") -> None:
        self.state["containers"][name] = {"image": image, "ref": "viyh/knowr", "running": running, "labels": {"knowr.options": options} if options else {}, "cmd": cmd, "socket": "old"}

    def watchers(self) -> None:
        self.add("knowr-vacuum", options="claude-code --path '/srv/my files'")
        self.add("knowr-distill", cmd=PLAIN["distill"])

    def knowr(self, *args: str, piped: str | None = None, **env: str) -> subprocess.CompletedProcess:
        self.path.write_text(json.dumps(self.state))
        env = os.environ | {"PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}", "HOME": str(self.home), "KNOWR_CONTAINER": "knowr", "STARTED": str(self.started), "TZ": "XST-5:30"} | env
        result = subprocess.run(["sh", *([str(SCRIPT), *args] if piped is None else [])], input=piped, capture_output=True, text=True, env=env, timeout=60, cwd=self.home)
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
    assert "knowr is updated: knowr 2.0, built 2026-03-10 13:30" in result.stdout
    assert docker.running() == {"knowr": "two"} and list(docker.state["containers"]) == ["knowr"]
    assert docker.state["containers"]["knowr"]["args"] == ["run", "-d", "--name", "knowr", "-e", f"KNOWR_DEVICE={socket.gethostname()}", "--env", "NOTE=two words", "-v", "/srv/knowr:/data", "-v", COPIES, "viyh/knowr"]
    assert docker.watched() == ["knowr-vacuum --watch claude-code --path /srv/my files", "knowr-distill "]
    assert docker.state["removed"] == ["one"]
    stops = [call for call in docker.state["calls"] if call[0] == "stop"]
    assert stops == [["stop", "-t", "300", "knowr-vacuum", "knowr-distill"], ["stop", "-t", "30", "knowr"]]


@pytest.mark.parametrize(("tags", "removed"), [([], ["one"]), (["knowr-to-keep"], []), (["viyh/knowr:1.0"], [])])
def test_update_removes_the_old_image_unless_it_has_another_tag(docker, tags, removed):
    docker.state["images"] |= dict.fromkeys(tags, "one")
    assert docker.knowr("update").returncode == 0
    assert docker.running() == {"knowr": "two"} and docker.state["removed"] == removed


@pytest.mark.parametrize(("tags", "removed"), [([], ["one"]), (["knowr-to-keep"], [])])
def test_changing_to_another_image_removes_the_one_before_unless_it_has_another_tag(docker, tags, removed):
    docker.state["newest"]["viyh/knowr:develop"] = "two"
    docker.state["images"] |= dict.fromkeys(tags, "one")
    assert docker.knowr("update", "--image", "viyh/knowr:develop").returncode == 0
    assert docker.running() == {"knowr": "two"} and docker.state["removed"] == removed


def test_update_keeps_the_volume_that_copies_are_in(docker):
    docker.state["containers"]["knowr"]["sees"] = ["/data", "/var/cache/knowr", "/var/cache/knowr/copies"]
    assert docker.knowr("update").returncode == 0
    assert COPIES not in docker.state["containers"]["knowr"]["args"], "its own options have it"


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


def test_update_opens_the_port_agents_connect_to(docker):
    docker.state["containers"]["knowr"]["port"] = ""
    assert docker.knowr("update").returncode == 0
    assert docker.state["containers"]["knowr"]["args"][-3:] == ["-p", "127.0.0.1:8765:8765", "viyh/knowr"]


def test_update_opens_another_port_when_asked_even_without_a_newer_image(docker):
    docker.state["newest"]["viyh/knowr"] = "one"
    docker.state["containers"]["knowr"]["port"] = ""
    assert docker.knowr("update", "--agent-port", "9765").returncode == 0
    assert {"127.0.0.1:9765:8765", "KNOWR_AGENT_PORT=9765"} <= set(docker.state["containers"]["knowr"]["args"])


def test_update_leaves_a_port_thats_in_use(docker):
    docker.state["containers"]["knowr"]["port"], docker.state["taken"] = "", True
    refused = docker.knowr("update", "--agent-port", "9765")
    assert refused.returncode == 1 and "port 9765 is in use; nothing changed" in refused.stderr and docker.running() == {"knowr": "one"}
    assert "knowr update --agent-port PORT opens another" in docker.knowr("update").stdout


def test_update_puts_knowr_on_a_network_even_without_a_newer_image(docker):
    docker.state["newest"]["viyh/knowr"] = "one"
    missing = docker.knowr("update", "--network", "nowhere")
    assert missing.returncode == 1 and "docker network create nowhere makes it" in missing.stderr and docker.running() == {"knowr": "one"}
    assert docker.knowr("update", "--network", "agents").returncode == 0
    assert docker.state["containers"]["knowr"]["args"][-3:] == ["--network", "agents", "viyh/knowr"]
    docker.state["containers"]["knowr"]["network"] = "agents"
    assert "knowr is up to date" in docker.knowr("update", "--network", "agents").stdout
    docker.state["containers"]["knowr"]["network"] = "others"
    refused = docker.knowr("update", "--network", "agents")
    assert refused.returncode == 1 and "on a network of its own already" in refused.stderr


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
    docker.add("knowr-distill", cmd=PLAIN["distill"].removesuffix(" --every-space"))
    assert docker.knowr("update").returncode == 0
    assert docker.watched() == ["knowr-vacuum --watch", "knowr-distill "]


def test_update_can_change_to_an_image_thats_here(docker):
    docker.state["images"]["knowr:dev"] = "three"
    assert docker.knowr("update", "--image", "knowr:dev", "--no-pull").returncode == 0
    assert docker.running() == {"knowr": "three"}
    assert not [call for call in docker.state["calls"] if call[0] == "pull"]


@pytest.mark.parametrize(("untagged", "base"), [(["one"], "one"), ([], "two")])
def test_update_works_without_the_image_knowr_runs(docker, untagged, base):
    docker.state["untagged"] = untagged
    result = docker.knowr("update")
    assert result.returncode == 0, result.stderr
    assert docker.running() == {"knowr": "two"}
    assert ["inspect", "knowr", base] in docker.state["calls"]


def test_start_starts_what_is_set_up_and_says_what_isnt(docker):
    docker.state["containers"]["knowr"]["running"] = False
    result = docker.knowr("start")
    assert result.returncode == 0, result.stderr
    assert result.stdout == "knowr is running\nThe vacuum isn't running: no folders are listed\nDistilling isn't running: no model is chosen\n"
    docker.state["answers"] |= {"vacuum --mounts": ["", 0], "model use": ["llama", 0]}
    assert docker.knowr("start").stdout == "knowr is running\nThe vacuum is running\nDistilling is running\n"
    assert docker.watched() == ["knowr-vacuum --watch", "knowr-distill "]


def test_start_starts_distilling_even_if_the_vacuum_fails(docker):
    docker.state["answers"] |= {"vacuum --mounts": ["", 0], "model use": ["llama", 0]}
    docker.state["script"] = f'[ "$0" != knowr-vacuum ] || {{ echo "knowr: it has no folder to read" >&2; exit 1; }}\n{WATCHER}'
    result = docker.knowr("start")
    assert (result.returncode, result.stdout) == (1, "knowr is running\nDistilling is running\n")
    assert result.stderr == "knowr: it has no folder to read\nknowr: the vacuum didn't start\n"
    assert docker.watched() == ["knowr-distill "]


def test_start_leaves_distilling_alone_if_it_matches(docker):
    docker.watchers()
    docker.state["answers"]["model use"] = ["llama", 0]
    assert docker.knowr("start").returncode == 0
    assert docker.watched() == ["knowr-vacuum --watch claude-code --path /srv/my files"]
    docker.state["untagged"].append("two")
    docker.add("knowr", image="two")
    assert docker.knowr("start").returncode == 0
    assert docker.watched()[-1] == "knowr-distill "


def test_start_keeps_the_watchers_it_has_without_the_image_knowr_runs(docker):
    docker.watchers()
    docker.state["containers"]["knowr-vacuum"]["running"] = False
    docker.state["images"]["viyh/knowr"], docker.state["untagged"] = "two", []
    result = docker.knowr("start")
    assert result.returncode == 0, result.stderr
    assert docker.running() == {"knowr": "one", "knowr-vacuum": "one", "knowr-distill": "one"} and docker.watched() == []
    assert "The vacuum is running, as it was set up before\n" in result.stdout and "Run knowr update" in result.stdout
    del docker.state["containers"]["knowr-distill"]
    assert "Distilling isn't running\n" in docker.knowr("start").stdout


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


def test_choosing_a_model_starts_distilling(docker):
    docker.state["answers"]["model use"] = ["Distilling uses llama.", 0]
    result = docker.knowr("model", "use", "far", "--space", "me")
    assert (result.returncode, result.stdout) == (0, "Distilling uses llama.\nDistilling is running\n"), result.stderr
    assert docker.watched() == ["knowr-distill "] and ["exec", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "model", "use", "far", "--space", "me"] in docker.state["calls"]
    docker.add("knowr-distill", cmd=PLAIN["distill"])
    assert docker.knowr("model", "use", "llama").returncode == 0 and len(docker.watched()) == 1, "it goes on undisturbed"
    del docker.state["containers"]["knowr-distill"]
    for args in (["use"], ["use", "--search", "small"], ["use", "--help"], ["list"]):
        docker.knowr("model", *args)
        assert docker.state["calls"][-1][-len(args) - 1 :] == ["model", *args]
    docker.state["answers"]["model use"] = ["knowr: models.yaml has no model named 'far'", 1]
    assert docker.knowr("model", "use", "far").returncode == 1 and len(docker.watched()) == 1


def test_start_restarts_distilling_for_a_new_key(docker):
    docker.add("knowr-distill", cmd=PLAIN["distill"])
    docker.state["containers"]["knowr-distill"]["sees"] = ["/run/knowr", "/data/models.yaml"]
    docker.state["answers"]["model use"] = ["llama", 0]
    docker.state["keys"] = ["/data/models.yaml"]
    assert docker.knowr("start").returncode == 0 and docker.watched() == []
    docker.state["keys"] += ["/data/llama.key"]
    assert docker.knowr("start").returncode == 0 and docker.watched() == ["knowr-distill "]


def test_stop_stops_the_watchers_first(docker):
    docker.watchers()
    assert docker.knowr("stop").returncode == 0
    assert docker.running() == {}
    assert [call[3:] for call in docker.state["calls"] if call[0] == "stop"] == [["knowr-vacuum", "knowr-distill"], ["knowr"]]


def printed(capsys, monkeypatch, *args: str) -> str:
    """The script that the image prints for these options."""
    monkeypatch.setattr(cli, "HOST_SCRIPTS", SCRIPT.parent)
    assert cli.main(["install", *args]) == 0
    return capsys.readouterr().out


def test_install_puts_the_command_in_place_and_starts_knowr(docker, capsys, monkeypatch):
    docker.state["containers"].clear()
    result = docker.knowr(piped=printed(capsys, monkeypatch))
    assert result.returncode == 0, result.stderr
    assert docker.command.read_text() == SCRIPT.read_text() and os.access(docker.command, os.X_OK)
    data, me = docker.home / "knowr", f"{os.getuid()}:{os.getgid()}"
    assert data.stat().st_mode & 0o777 == 0o700
    started = docker.state["containers"]["knowr"]["args"]
    assert started[:14] == ["run", "-d", "--name", "knowr", "--restart", "unless-stopped", "--user", me, "-v", f"{data}:/data", "-p", "127.0.0.1:8767:8767", "-p", "127.0.0.1:8765:8765"]
    assert started[14:] == ["-e", f"KNOWR_DEVICE={socket.gethostname()}", "-v", COPIES, *started[18:-1], "viyh/knowr"] and started.count("-e") == 1
    for line in (f"with its data in {data}", "http://127.0.0.1:8767/#setup=a-code", 'export PATH="$HOME/.local/bin:$PATH"', "knowr connect claude-code"):
        assert line in result.stdout


def test_install_with_data_that_has_an_owner_says_where_to_sign_in(docker):
    docker.state["containers"].clear()
    docker.state["answers"]["setup"] = ["knowr: knowr has an owner already", 1]
    result = docker.knowr("install")
    assert result.returncode == 0 and "To sign in, open http://127.0.0.1:8767\n" in result.stdout and "knowr connect claude-code" in result.stdout


def test_install_takes_a_folder_a_port_and_an_image(docker, capsys, monkeypatch):
    docker.state["containers"].clear()
    docker.state["images"]["viyh/knowr:next"] = "two"
    piped = printed(capsys, monkeypatch, "--data", "my notes", "--port", "9767", "--agent-port", "9765", "--image", "viyh/knowr:next")
    result = docker.knowr(piped=piped, KNOWR_CONTAINER="kb", PATH=f"{docker.bin}{os.pathsep}{docker.command.parent}{os.pathsep}{os.environ['PATH']}")
    assert result.returncode == 0, result.stderr
    started = docker.state["containers"]["kb"]["args"]
    assert f"{docker.home}/my notes:/data" in started and "127.0.0.1:9767:9767" in started and "127.0.0.1:9765:8765" in started and started[-1] == "viyh/knowr:next"
    assert "kb-copies:/var/cache/knowr/copies" in started
    assert [started[at + 1] for at, part in enumerate(started) if part == "-e"] == [f"KNOWR_DEVICE={socket.gethostname()}", "KNOWR_UI_PORT=9767", "KNOWR_AGENT_PORT=9765", "KNOWR_CONTAINER=kb"]
    assert "add its folder to your PATH" not in result.stdout


def test_install_leaves_a_knowr_thats_here_alone(docker):
    before = dict(docker.state["containers"])
    result = docker.knowr("install")
    assert result.returncode == 0 and "knowr is here already" in result.stdout
    assert docker.state["containers"] == before and docker.command.exists() and not (docker.home / "knowr").exists()


def test_install_reads_a_home_folder_the_shell_left_as_is(docker):
    docker.state["containers"].clear()
    assert docker.knowr("install", "--data", "~/notes").returncode == 0
    assert f"{docker.home}/notes:/data" in docker.state["containers"]["knowr"]["args"] and not (docker.home / "~").exists()


@pytest.mark.parametrize("fails", ["taken", "broken"])
def test_an_install_that_fails_leaves_no_container(docker, fails):
    docker.state["containers"].clear()
    docker.state[fails] = ["one"] if fails == "broken" else True
    result = docker.knowr("install")
    assert result.returncode == 1 and "knowr didn't start, so its container is removed" in result.stderr
    assert docker.state["containers"] == {} and ["volume", "rm", "knowr-copies"] in docker.state["calls"]


@pytest.mark.parametrize(("args", "error"), [(["--data", "a:b"], "a colon"), (["--port", "web"], "need a number"), (["--agent-port", "web"], "need a number")])
def test_install_refuses_what_docker_cant_use(docker, args, error):
    docker.state["containers"].clear()
    result = docker.knowr("install", *args)
    assert result.returncode == 1 and error in result.stderr and not docker.command.exists()


def test_the_command_is_updated_only_if_install_put_it_there(docker, tmp_path):
    docker.command.parent.mkdir(parents=True)
    clone = tmp_path / "clone"
    clone.write_text("a copy of the repo has this\n")
    docker.command.symlink_to(clone)
    linked = docker.knowr("update")
    assert linked.returncode == 0 and "update that file too" in linked.stdout and docker.command.is_symlink()
    clone.write_text(SCRIPT.read_text())
    docker.state["script"] = SCRIPT.read_text()
    assert "update that file too" not in docker.knowr("update").stdout
    docker.command.unlink()
    docker.command.write_text("another program\n")
    assert docker.knowr("update").returncode == 0 and docker.command.read_text() == "another program\n"
    refused = docker.knowr("install")
    assert refused.returncode == 1 and "is something else" in refused.stderr
    docker.command.write_text(SCRIPT.read_text() + "# an older one\n")
    assert docker.knowr("update").returncode == 0 and docker.command.read_text() == SCRIPT.read_text()


def test_vacuum_runs_the_images_script(docker):
    docker.state["script"] = 'echo "$0 $*"'
    assert docker.knowr("vacuum", "claude-code", "--path", "my files", "--dry-run").stdout == "knowr-vacuum claude-code --path my files --dry-run\n"
    docker.state["containers"]["knowr"]["running"] = False
    stopped = docker.knowr("vacuum", "claude-code")
    assert stopped.returncode == 1 and "try knowr start" in stopped.stderr


def test_a_watching_vacuum_collects_what_its_list_has(docker):
    listed = lambda: [call[5:] for call in docker.state["calls"] if call[:1] == ["exec"] and "--add" in call and "--dry-run" not in call]
    folder = docker.home / "my files"
    folder.mkdir()
    result = docker.knowr("vacuum", "codex", "--watch", "--interval", "5m", "--path", "my files", "--settle", "0")
    assert result.returncode == 0, result.stderr
    assert listed() == [["vacuum", "codex", "--add", "--host-path", "~/my files"]] and docker.watched() == ["knowr-vacuum --watch --interval 5m --settle 0"]
    docker.add("knowr-vacuum", options="claude-code")
    docker.state["calls"] = []
    assert docker.knowr("vacuum", "agy", "--watch", CLAUDE_CONFIG_DIR="").returncode == 0
    assert [call[1] for call in listed()] == ["agy", "claude-code"], "what ran without the list goes in it"
    docker.add("knowr-vacuum", options="--folders /srv/list.yaml")
    assert "takes the place of the vacuum that was started with --folders /srv/list.yaml\n" in docker.knowr("vacuum", "agy", "--watch").stdout
    for args in (["--space", "crew"], ["--dry-run"], ["--print"]):
        docker.state["calls"] = []
        assert docker.knowr("vacuum", "codex", "--watch", *args).returncode == 0 and listed() == []
        assert docker.watched()[-1] == f"knowr-vacuum codex --watch {' '.join(args)}"
    refused = docker.knowr("vacuum", "codex", "--watch", "--path", "nowhere")
    assert refused.returncode == 1 and "nowhere isn't a folder" in refused.stderr


def test_a_vacuum_isnt_started_if_its_list_cant_change(docker):
    docker.state["answers"]["vacuum codex"] = ["knowr: sign in with knowr login", 1]
    result = docker.knowr("vacuum", "codex", "--watch")
    assert result.returncode == 1 and "sign in with knowr login" in result.stderr and docker.watched() == []


@pytest.mark.parametrize("args", [["start", "now"], ["stop", "--force"], ["update", "--image"], ["update", "now"], ["update", "--agent-port"], ["install", "here"], ["install", "--data"], ["login", "me"], ["logout", "now"]])
def test_usage_errors(docker, args):
    result = docker.knowr(*args)
    assert result.returncode == 2 and result.stderr.startswith("Usage: knowr install")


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


@pytest.fixture
def linking(tmp_path):
    """Runs knowr link against a docker that keeps its words and its input."""
    (tmp_path / "bin").mkdir()
    fake = tmp_path / "bin" / "docker"
    fake.write_text('#!/bin/sh\necho "$*" >"$HOME/words"\ncat >"$HOME/input"\n')
    fake.chmod(0o755)
    (tmp_path / "token").write_text("knowr_abc\n")
    (tmp_path / "ca.crt").write_text("-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n")

    def run(*args: str) -> tuple[subprocess.CompletedProcess, str, str]:
        env = os.environ | {"PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "KNOWR_CONTAINER": "knowr"}
        done = subprocess.run(["sh", str(SCRIPT), "link", *args], input="", capture_output=True, text=True, env=env, timeout=60, cwd=tmp_path)
        return done, *(path.read_text() if (path := tmp_path / name).exists() else "" for name in ("words", "input"))

    return run


def test_link_sends_what_its_files_hold_on_standard_input(linking):
    done, words, given = linking("https://desk.example", "--ca-file", "ca.crt", "--token-file", "token", "--rules")
    assert done.returncode == 0, done.stderr
    assert words.split() == ["exec", "-i", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "link", "https://desk.example", "--rules"]
    assert given == "knowr_abc\n-----BEGIN CERTIFICATE-----\nabc\n-----END CERTIFICATE-----\n"


def test_link_lists_and_removes(linking):
    assert linking()[1].split()[-2:] == ["knowr", "link"]
    assert linking("https://desk.example", "--remove")[1].split()[-2:] == ["https://desk.example", "--remove"]


@pytest.mark.parametrize("args", [["--remove"], ["--rules"], ["https://a.example", "https://b.example"], ["https://a.example", "--token-file", "missing"], ["https://a.example", "--remove", "--rules"], ["--what"]])
def test_link_refuses_what_it_cant_use(linking, args):
    done, words, _ = linking(*args)
    assert done.returncode != 0 and done.stderr and not words
