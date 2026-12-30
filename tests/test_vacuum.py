"""The vacuum against a generated fake ~/.claude: what it reads, sends, and skips, and that it changes nothing."""

import dataclasses
import hashlib
import io
import json
import os
import secrets
import shutil
import signal
import ssl
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

import pytest

from knowr import vacuum, vacuum_watch
from knowr.cli import main
from knowr.client import Client, RemoteClient, ServiceError, Unreachable, from_env
from knowr.projects import unread
from knowr.watching import STALE_EXIT, stop_on_signals

MARKER = "DECOY-" + secrets.token_hex(8)
ALPHA = "-Users-alice-Code-alpha"
CLAUDE_MOUNTS = "mount\tclaude\t.\t.\tfile-or-link\tCLAUDE.md\nmount\tclaude\t.\t.\tfolder\trules\nmount\tclaude\t.\t.\tfolder\tprojects/*/memory\n"
WATCHED: list[tuple[str, str]] | None = None


def _audit(event: str, args: tuple) -> None:
    if WATCHED is not None and event in ("open", "os.scandir", "os.listdir"):
        path = args[0]
        if isinstance(path, (str, bytes, os.PathLike)):
            WATCHED.append((event, os.fsdecode(path)))


sys.addaudithook(_audit)


@pytest.fixture
def watched():
    """What the test opens and lists while the fixture is active."""
    global WATCHED
    WATCHED = []
    yield WATCHED
    WATCHED = None


@pytest.fixture
def tree(tmp_path, fake):
    """A fake ~/.claude mounted as the vacuum would see it, and decoys that must never be read."""
    root = tmp_path / "folders" / "claude-code"
    token = fake("betterleaks.github-pat")
    files = {
        "CLAUDE.md": "# Preferences\n\n- Be concise.\n",
        "rules/style.md": "- Use sentence case.\n",
        "rules/hosts/debian.md": "- Servers run Debian 13.\n",
        f"projects/{ALPHA}/memory/hosts.md": "---\nname: hosts\ndescription: Build hosts\nmetadata:\n  type: project\n---\n\nThe build box is an arm64 machine.\n",
        f"projects/{ALPHA}/memory/backup.md": "---\nname: backup\ntype: reference\n---\n\nBackups run nightly at 02:00.\n",
        "projects/beta/memory/ok.md": "The beta API listens on port 8443.\n",
        "projects/beta/memory/leak.md": f"Deploy notes.\nUse {token} for the registry.\n",
    }
    decoys = [
        "settings.json",
        ".credentials.json",
        "CLAUDE.md.bak",
        "skills/demo/SKILL.md",
        "plugins/demo/plugin.md",
        "rules/readme.txt",
        f"projects/{ALPHA}/session.jsonl",
        f"projects/{ALPHA}/notes.md",
        f"projects/{ALPHA}/memory/MEMORY.md",
        f"projects/{ALPHA}/memory/draft.txt",
        "projects/gamma/session.jsonl",
    ]
    for name in files:
        _write(root / name, files[name])
    for name in decoys:
        _write(root / name, f"{MARKER} {name}\n")
    outside = tmp_path / "outside"
    _write(outside / "private.md", f"{MARKER} outside\n")
    _write(outside / "memory" / "private.md", f"{MARKER} outside memory\n")
    (root / f"projects/{ALPHA}/memory/link.md").symlink_to(outside / "private.md")
    (root / "projects" / "delta").mkdir()
    (root / "projects" / "delta" / "memory").symlink_to(outside / "memory")
    (root / "projects" / "linked").symlink_to(outside)
    (root / "rules" / "outside.md").symlink_to(outside / "private.md")
    return Tree(root, outside, token, files)


class Tree:
    def __init__(self, root: Path, outside: Path, token: str, files: dict[str, str]):
        self.root = root
        self.outside = outside
        self.token = token
        self.files = files

    @property
    def mounts(self) -> Path:
        return self.root.parent

    def hashes(self) -> dict[str, tuple]:
        """Every file and link under the tree and outside it, with its hash, mode, and modification time."""
        found = {}
        for top in (self.root, self.outside):
            for folder, names, file_names in os.walk(top):
                for name in names + file_names:
                    path = Path(folder) / name
                    status = path.lstat()
                    if not (path.is_symlink() or path.is_file()):
                        continue
                    data = os.readlink(path).encode() if path.is_symlink() else path.read_bytes()
                    found[str(path)] = (hashlib.sha256(data).hexdigest(), status.st_mode, status.st_mtime_ns)
        return found


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def vacuum_cli(tree: Tree, *args: str) -> int:
    return main(["vacuum", "claude-code", "--root", str(tree.mounts), *args])


def git(served, *args: str, space: str = "me") -> str:
    return subprocess.run(["git", "-C", str(served.root / "data" / "spaces" / space), *args], capture_output=True, text=True, check=True).stdout


def stored(served, space: str = "me") -> dict[str, list[dict]]:
    """Each change's envelopes in a space, by change id."""
    found = {}
    for ref in git(served, "for-each-ref", "--format=%(refname)", "refs/heads/knowr/c/", space=space).split():
        names = git(served, "diff", "--name-only", f"main...{ref}", space=space).split()
        sources = {name.rsplit(".", 1)[0]: name for name in names if not name.endswith(".json")}
        found[ref.rsplit("/", 1)[1]] = [
            json.loads(git(served, "show", f"{ref}:{name}", space=space)) | {"source": sources[name.removesuffix(".json")]} for name in names if name.endswith(".json")
        ]
    return found


@pytest.fixture
def service(serve, monkeypatch):
    served = serve().start()
    monkeypatch.setenv("KNOWR_SOCKET", str(served.socket))
    monkeypatch.setenv("KNOWR_SIGN_IN", served.key)
    monkeypatch.delenv("KNOWR_URL", raising=False)
    return served


def applied_deletions(served) -> list[dict]:
    """The envelopes on main that record deleted files."""
    names = git(served, "ls-tree", "-r", "--name-only", "main", "raw/").split()
    sources = {name.rsplit(".", 1)[0]: name for name in names if not name.endswith(".json")}
    envelopes = [json.loads(git(served, "show", f"main:{name}")) | {"source": sources[name.removesuffix(".json")]} for name in names if name.endswith(".json")]
    return [envelope for envelope in envelopes if (envelope.get("origin") or {}).get("deleted")]


def by_path(envelopes) -> dict[str, dict]:
    return {envelope["origin"]["path"]: envelope for envelope in envelopes}


def test_a_run_sends_the_allowlist_in_batches_and_reads_nothing_else(service, tree, watched, capsys):
    before = tree.hashes()
    watched.clear()
    assert vacuum_cli(tree) == 0
    seen = list(watched)
    lines = capsys.readouterr().out.splitlines()
    changes = stored(service)

    assert lines[0] == "vacuum: 7 files in claude-code: 7 new, 0 changed, 0 unchanged"
    batches = {line.split(":")[0]: line for line in lines if line.startswith("Sent ")}
    assert set(batches) == {"Sent user files", f"Sent project {ALPHA}", "Sent project beta"}
    assert "3 sources in change" in batches["Sent user files"] and "1 source in change" in batches["Sent project beta"]
    (rejected,) = [line for line in lines if line.startswith("Rejected ")]
    assert rejected.startswith("Rejected ~/.claude/projects/beta/memory/leak.md: the source looks like it contains a secret (")
    assert "betterleaks.github-pat" in rejected and "line 2" in rejected
    assert lines[-1] == f"Skipped ~/.claude/projects/{ALPHA}/memory/link.md: symbolic link"
    assert len(changes) == 3
    groups = sorted(sorted(by_path(envelopes)) for envelopes in changes.values())
    assert groups == sorted([
        [f"~/.claude/projects/{ALPHA}/memory/backup.md", f"~/.claude/projects/{ALPHA}/memory/hosts.md"],
        ["~/.claude/CLAUDE.md", "~/.claude/rules/hosts/debian.md", "~/.claude/rules/style.md"],
        ["~/.claude/projects/beta/memory/ok.md"],
    ])
    envelopes = by_path(envelope for group in changes.values() for envelope in group)
    hosts = envelopes[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]
    modified = datetime.fromtimestamp(os.stat(tree.root / f"projects/{ALPHA}/memory/hosts.md").st_mtime).astimezone().replace(microsecond=0)
    assert hosts["origin"] == {
        "preset": "claude-code",
        "label": "auto-memory",
        "path": f"~/.claude/projects/{ALPHA}/memory/hosts.md",
        "project": ALPHA,
        "memory": {"name": "hosts", "description": "Build hosts", "type": "project"},
        "modified_at": modified.isoformat(),
        "previous": None,
    }
    assert (hosts["channel"], hosts["trust"], hosts["client"]) == ("vacuum", "imported", vacuum.CLIENT)
    assert envelopes[f"~/.claude/projects/{ALPHA}/memory/backup.md"]["origin"]["memory"] == {"name": "backup", "type": "reference"}
    claude = envelopes["~/.claude/CLAUDE.md"]["origin"]
    assert (claude["label"], claude["project"], claude["memory"]) == ("user-instructions", None, None)
    assert envelopes["~/.claude/rules/style.md"]["origin"]["label"] == "user-rules"
    for path, envelope in envelopes.items():
        relative = path.removeprefix("~/.claude/")
        assert git(service, "show", f"knowr/c/{_change(changes, path)}:{envelope['source']}") == tree.files[relative]

    history = git(service, "log", "--all", "-p")
    assert MARKER not in history and tree.token not in history
    assert MARKER not in service.logged() and tree.token not in service.logged()
    assert tree.token not in "\n".join(lines)

    top = str(tree.root.parent.parent)
    opened = {path for event, path in seen if event == "open" and path.startswith(top)}
    assert opened == {str(tree.root / name) for name in tree.files}
    listed = {path for event, path in seen if event != "open" and path.startswith(top)}
    assert listed == {str(tree.root / name) for name in ("rules", "rules/hosts", "projects", f"projects/{ALPHA}/memory", "projects/beta/memory")}
    assert tree.hashes() == before


def _change(changes: dict[str, list[dict]], path: str) -> str:
    return next(change for change, envelopes in changes.items() if path in by_path(envelopes))


def test_a_second_run_sends_only_changes_and_reports_deletions(service, tree, capsys):
    vacuum_cli(tree)
    first = by_path(envelope for group in stored(service).values() for envelope in group)
    (tree.root / f"projects/{ALPHA}/memory/hosts.md").write_text("The build box is now an amd64 machine.\n")
    (tree.root / "projects/beta/memory/ok.md").unlink()
    _write(tree.root / "projects/beta/memory/new.md", "The beta API moved to port 9443.\n")
    capsys.readouterr()
    assert vacuum_cli(tree) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "vacuum: 7 files in claude-code: 2 new, 1 changed, 4 unchanged"
    assert "Recorded as deleted: ~/.claude/projects/beta/memory/ok.md" in lines
    assert any(line.startswith("Rejected ~/.claude/projects/beta/memory/leak.md") for line in lines)
    second = [envelope for group in stored(service).values() for envelope in group if envelope["source"] not in {e["source"] for e in first.values()}]
    changed = by_path(envelope for envelope in second if not envelope["origin"].get("deleted"))
    assert sorted(changed) == [f"~/.claude/projects/{ALPHA}/memory/hosts.md", "~/.claude/projects/beta/memory/new.md"]
    assert changed[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]["origin"]["previous"] is None
    waiting = {envelope["source"] for group in stored(service).values() for envelope in group}
    assert first[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]["source"] not in waiting and first[OK]["source"] not in waiting
    assert changed["~/.claude/projects/beta/memory/new.md"]["origin"]["previous"] is None
    assert changed[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]["origin"]["memory"] is None


OK = "~/.claude/projects/beta/memory/ok.md"


def asked(query: str | None = None) -> str:
    return Client().post("s", "me", "ask", body={"query": query} if query else {})["text"]


def test_a_deleted_file_is_hidden_until_it_comes_back(service, tree, capsys):
    vacuum_cli(tree)
    first = by_path(envelope for group in stored(service).values() for envelope in group)[OK]
    assert "8443" in asked("beta API port") and "8443" in asked()
    (tree.root / "projects/beta/memory/ok.md").unlink()
    capsys.readouterr()
    assert vacuum_cli(tree, "--dry-run") == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"Would record as deleted: {OK}"
    assert vacuum_cli(tree) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"Recorded as deleted: {OK}"
    assert not [envelope for group in stored(service).values() for envelope in group if envelope["origin"].get("deleted")]
    (record,) = applied_deletions(service)
    expected = {"preset": "claude-code", "label": "auto-memory", "path": OK, "project": "beta", "deleted": True, "previous": None}
    assert {key: record["origin"].get(key) for key in expected} == expected
    assert record["media_type"] == "text/plain"
    assert "8443" not in asked("beta API port") and "8443" not in asked() and "No longer at its folder" not in asked("folder beta")
    assert vacuum_cli(tree) == 0
    third = capsys.readouterr().out.splitlines()
    assert not any("deleted" in line for line in third), third
    _write(tree.root / "projects/beta/memory/ok.md", "The beta API listens on port 8443 again.\n")
    assert vacuum_cli(tree) == 0
    assert capsys.readouterr().out.splitlines()[0] == "vacuum: 7 files in claude-code: 2 new, 0 changed, 5 unchanged"
    later = [envelope for group in stored(service).values() for envelope in group if envelope["origin"]["path"] == OK]
    (back,) = [envelope for envelope in later if envelope["source"] not in (first["source"], record["source"])]
    assert back["origin"]["previous"] is None and record["source"] not in {envelope["source"] for envelope in later}
    assert "8443 again" in asked("beta API port")
    (tree.root / "projects/beta/memory/ok.md").unlink()
    assert vacuum_cli(tree) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"Recorded as deleted: {OK}"
    assert "8443" not in asked("beta API port")


def test_a_deletion_record_names_the_last_version():
    when = datetime(2026, 12, 13, 8, 54, 9).astimezone()
    origin = {"preset": "claude-code", "label": "auto-memory", "path": OK, "project": "beta", "source": "raw/a.md", "status": "queued"}
    record = vacuum.deletion(origin, when)
    assert record == {
        "source": f"No longer in its folder: {OK}\nLast version: raw/a.md\nNoticed: {when.isoformat()}\n",
        "media_type": "text/plain",
        "origin": {"preset": "claude-code", "label": "auto-memory", "path": OK, "deleted": True, "project": "beta"},
    }
    assert vacuum.deletion(origin | {"source": "raw/b.md"}, when)["source"] != record["source"]


def test_a_dry_run_sends_nothing(service, tree, capsys):
    before = tree.hashes()
    assert vacuum_cli(tree, "--dry-run") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "vacuum (dry run): 7 files in claude-code: 7 new, 0 changed, 0 unchanged"
    assert lines[1] == "Would send user files: ~/.claude/CLAUDE.md (new, 29 bytes), ~/.claude/rules/hosts/debian.md (new, 25 bytes), ~/.claude/rules/style.md (new, 21 bytes)"
    assert stored(service) == {}
    assert tree.hashes() == before


def test_the_host_path_names_the_origin(service, tree, capsys):
    assert vacuum_cli(tree, "--host-path", "/home/pat/.claude/", "--dry-run") == 0
    assert "/home/pat/.claude/CLAUDE.md (new, 29 bytes)" in capsys.readouterr().out


# Watching


class Recorder(Client):
    """The socket client, recording each batch it sends, and failing on request."""

    def __init__(self):
        super().__init__()
        self.sent: list[list[str]] = []
        self.fail = 0

    def post(self, *parts, body=None):
        if parts[-1] == "batch":
            if self.fail:
                self.fail -= 1
                raise Unreachable("can't reach the knowr service at the test socket; is it running?")
            self.sent.append([item["origin"]["path"].rsplit("/", 1)[1] for item in body["sources"]])
        return super().post(*parts, body=body)


class Clock:
    """A clock that a step function moves along at each sleep, so cycles take no real time."""

    def __init__(self, steps):
        self.now = datetime.now().timestamp()
        self.steps = steps
        self.cycle = 0

    def time(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        self.cycle += 1
        self.steps(self.cycle, self.now)


def watch(service, tree, steps, cycles, client=None, **options):
    clock = Clock(steps)
    out = Output()
    folder = vacuum.preset_folder("claude-code", tree.root, None)
    client = client or Recorder()
    code = vacuum_watch.watch(client, "me", [folder], out, interval=60, settle=300, clock=clock.time, sleep=clock.sleep, cycles=cycles, **options)
    return code, client, out


class Output:
    def __init__(self):
        self.lines: list[str] = []

    def write(self, text: str) -> None:
        self.lines += [line.split(" ", 1)[1] for line in text.splitlines() if line]

    def flush(self) -> None:
        pass


def test_watching_sends_each_change_once_after_it_settles(service, tree):
    memory = tree.root / f"projects/{ALPHA}/memory"
    before_others = {path: value for path, value in tree.hashes().items() if "memory/hosts.md" not in path and "memory/fresh.md" not in path}

    def steps(cycle, now):
        if cycle == 6:
            (memory / "hosts.md").write_text("Edit one.\n")
        if cycle == 8:
            (memory / "hosts.md").write_text("Edit two, longer.\n")
        if cycle == 14:
            replacement = memory / ".hosts.md.tmp"
            replacement.write_text("Replaced by rename.\n")
            os.replace(replacement, memory / "hosts.md")
        if cycle == 15:
            _write(memory / "fresh.md", "A memory written during the watch.\n")
            os.utime(memory / "fresh.md", (now, now))

    code, client, out = watch(service, tree, steps, cycles=26)
    assert code == 0
    assert client.sent[:3] == [["CLAUDE.md", "debian.md", "style.md"], ["backup.md", "hosts.md"], ["leak.md", "ok.md"]]
    assert client.sent[3:] == [["hosts.md"], ["hosts.md"], ["fresh.md"]]
    changes = stored(service)
    texts = sorted(git(service, "show", f"knowr/c/{change}:{e['source']}") for change, group in changes.items() for e in group if e["origin"]["path"].endswith("hosts.md"))
    assert texts == ["Replaced by rename.\n"]
    assert any(line.startswith("Rejected ~/.claude/projects/beta/memory/leak.md") for line in out.lines)
    after = {path: value for path, value in tree.hashes().items() if path in before_others}
    assert after == before_others


def test_watching_catches_an_edit_that_keeps_size_inode_and_time(service, tree):
    hosts = tree.root / f"projects/{ALPHA}/memory/hosts.md"
    kept = {}

    def steps(cycle, now):
        if cycle == 6:
            hosts.write_text("Edit one.\n")
            kept["mtime"] = hosts.stat().st_mtime_ns
        if cycle == 7:
            with open(hosts, "r+") as handle:
                handle.write("Edit two.\n")
            os.utime(hosts, ns=(kept["mtime"], kept["mtime"]))

    code, client, _ = watch(service, tree, steps, cycles=13)
    assert client.sent[3:] == [["hosts.md"]]
    texts = [git(service, "show", f"knowr/c/{p}:{e['source']}") for p, group in stored(service).items() for e in group if e["origin"]["path"].endswith("hosts.md")]
    assert "Edit two.\n" in texts and "Edit one.\n" not in texts


def test_watching_starts_from_what_knowr_already_has(service, tree, capsys):
    """Only the rejected file goes again, since knowr keeps no record of a rejection."""
    vacuum_cli(tree)
    code, client, _ = watch(service, tree, lambda cycle, now: None, cycles=7)
    assert client.sent == [["leak.md"]]


def test_watching_reports_what_it_sent_and_what_went_wrong(service, tree):
    client = Recorder()
    client.fail = 1
    state, problems = {}, []

    def report(**values):
        state.update(values)
        if values.get("problem"):
            problems.append(values["problem"])

    watch(service, tree, lambda cycle, now: None, cycles=8, client=client, report=report)
    assert client.sent == [["CLAUDE.md", "debian.md", "style.md"], ["backup.md", "hosts.md"], ["leak.md", "ok.md"]]
    assert problems and problems[0].startswith("couldn't send 7 files, will try again")
    [folder] = state["folders"]
    assert state["problem"] is None and folder["problem"] is None and folder["sent"] == 7 and folder["last_sent"]["files"] == 7
    assert (folder["name"], folder["files"], folder["skipped"], folder["settling"]) == ("claude-code", 7, 2, 0)


def test_watching_reports_a_folder_that_isnt_mounted_and_watches_the_rest(service, tree):
    state = {}
    code, client, out = watch(service, tree, lambda cycle, now: None, cycles=8, report=lambda **values: state.update(values), unmounted=["notes"], about={"file": "one"})
    assert "notes isn't mounted; run knowr start, so the vacuum can see it" in out.lines
    assert [(folder["name"], folder["sent"], folder["problem"]) for folder in state["folders"]] == [("claude-code", 7, None), ("notes", 0, "notes isn't mounted yet")]
    assert state["file"] == "one" and state["problem"] == "notes isn't mounted yet"


def test_a_paused_vacuum_sends_nothing_until_its_resumed(service, tree):
    client = Recorder()
    state = {"paused": True}
    sent = []

    def steps(cycle, now):
        sent.append(len(client.sent))
        state["paused"] = cycle < 8

    code, client, out = watch(service, tree, steps, cycles=10, client=client, paused=lambda: state["paused"])
    assert code == 0 and sent[:8] == [0] * 8 and len(client.sent) == 3
    assert [line for line in out.lines if line in ("paused", "resumed")] == ["paused", "resumed"]


def test_one_folder_waits_while_the_rest_are_sent(service, tree, tmp_path):
    """A paused folder is still checked, records no deletion, and catches up; each folder has its own counts."""
    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "wells.md").write_text("The well pump is on circuit 9.\n")
    (notes / "old.md").write_text("The gate code changes in May.\n")
    folders = [vacuum.preset_folder("claude-code", tree.root, None), vacuum.Folder("notes", notes, "~/notes", include=("*.md",))]
    client, out, held, seen = Recorder(), Output(), {"notes"}, {}

    def steps(cycle, now):
        if cycle == 8:
            seen["paused"] = {row["name"]: (row["files"], row["settling"], row["sent"]) for row in state["folders"]}
            seen["sent"] = [name for batch in client.sent for name in batch]
            held.clear()
        if cycle == 10:
            held.add("notes")
            (notes / "old.md").unlink()
        if cycle == 18:
            seen["deleted"] = len(client.sent)
            held.clear()

    state = {}
    clock = Clock(steps)
    code = vacuum_watch.watch(client, "me", folders, out, clock=clock.time, sleep=clock.sleep, cycles=20, held=lambda: held, report=lambda **values: state.update(values))
    assert code == 0 and seen["paused"] == {"claude-code": (7, 0, 7), "notes": (2, 2, 0)} and "wells.md" not in seen["sent"]
    assert [line for line in out.lines if line.startswith(("paused", "resumed"))] == ["paused notes", "resumed notes", "paused notes", "resumed notes"]
    assert {row["name"]: (row["files"], row["settling"], row["sent"]) for row in state["folders"]} == {"claude-code": (7, 0, 7), "notes": (1, 0, 2)}
    assert ["old.md", "wells.md"] in client.sent and any("~/notes/old.md" in line and "deleted" in line for line in out.lines)


def test_a_vacuum_told_to_restart_stops_for_docker(service, tree):
    code, client, _ = watch(service, tree, lambda cycle, now: None, cycles=5, client=Recorder(), restart=lambda: True)
    assert code == STALE_EXIT and client.sent == []


class Refusing(Recorder):
    """A client whose batches get an error status from the service."""

    def __init__(self, status: int):
        super().__init__()
        self.status = status
        self.refused = 0

    def post(self, *parts, body=None):
        if parts[-1] == "batch" and self.refused < 2:
            self.refused += 1
            raise ServiceError(self.status, f"refused with {self.status}")
        return super().post(*parts, body=body)


def test_watching_retries_a_server_error_but_stops_on_a_refusal(service, tree):
    code, client, out = watch(service, tree, lambda cycle, now: None, cycles=9, client=Refusing(503))
    assert out.lines.count("couldn't send 7 files, will try again: refused with 503") == 2
    assert len(client.sent) == 3
    with pytest.raises(ServiceError, match="refused with 403"):
        watch(service, tree, lambda cycle, now: None, cycles=9, client=Refusing(403))


def test_watching_goes_on_after_sending_all_it_could_for_now(service, tree):
    _, client, out = watch(service, tree, lambda cycle, now: None, cycles=9, client=Refusing(429))
    assert out.lines.count("couldn't send 7 files, will try again: refused with 429") == 2 and len(client.sent) == 3


def test_watching_stops_when_a_file_mounted_alone_goes_stale(service, tree):
    code, _, out = watch(service, tree, lambda cycle, now: cycle == 2 and (tree.root / "CLAUDE.md").unlink(), cycles=10)
    assert code == STALE_EXIT
    assert out.lines[-1] == "CLAUDE.md was replaced or removed; stopping so Docker mounts it again"


def test_watching_stops_after_the_check_in_progress_when_asked(service, tree):
    stop = threading.Event()
    clock = Clock(lambda cycle, now: cycle == 3 and stop.set())
    code = vacuum_watch.watch(Recorder(), "me", [vacuum.preset_folder("claude-code", tree.root, None)], Output(), clock=clock.time, sleep=clock.sleep, cycles=50, stop=stop)
    assert code == 0 and clock.cycle == 3


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_a_stop_signal_sets_the_watchers_stop_event(number):
    previous = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGINT)}
    try:
        stop = stop_on_signals()
        assert not stop.is_set()
        signal.raise_signal(number)
        assert stop.wait(1)
    finally:
        for each, handler in previous.items():
            signal.signal(each, handler)


def test_watching_records_a_deletion_once_it_settles_and_skips_once(service, tree):
    shown = {}

    def steps(cycle, now):
        if cycle == 6:
            (tree.root / "projects/beta/memory/ok.md").unlink()
            (tree.root / "rules/style.md").write_bytes(b"\xff\xfe not text\n")
        if cycle == 11:
            shown["while settling"] = "8443" in asked("beta API port")

    code, client, out = watch(service, tree, steps, cycles=20)
    assert shown["while settling"]
    assert out.lines.count(f"Recorded as deleted: {OK}") == 1
    assert out.lines.count("Skipped ~/.claude/rules/style.md: not UTF-8 text") == 1
    assert client.sent[-1] == ["ok.md"] and "8443" not in asked("beta API port")


def test_watching_leaves_a_file_that_comes_back_before_it_settles(service, tree):
    ok = tree.root / "projects/beta/memory/ok.md"
    text = ok.read_text()

    def steps(cycle, now):
        if cycle == 6:
            ok.unlink()
        if cycle == 9:
            ok.write_text(text)

    code, client, out = watch(service, tree, steps, cycles=16)
    assert not any("deleted" in line for line in out.lines)
    assert sum(batch.count("ok.md") for batch in client.sent) == 1


def test_watching_records_what_was_deleted_while_it_was_stopped(service, tree, capsys):
    vacuum_cli(tree)
    (tree.root / "projects/beta/memory/ok.md").unlink()
    client = Recorder()
    client.fail = 1
    code, client, out = watch(service, tree, lambda cycle, now: None, cycles=2, client=client)
    assert [line for line in out.lines if "delet" in line] == [
        "couldn't record 1 deletion, will try again: can't reach the knowr service at the test socket; is it running?",
        f"Recorded as deleted: {OK}",
    ]
    assert client.sent == [["ok.md"]]


# Reading


def test_reading_refuses_links_and_files_that_are_not_text(tmp_path):
    folder = vacuum.Folder("t", tmp_path, "~/t")
    target = tmp_path / "target.md"
    target.write_text("text\n")
    (tmp_path / "link.md").symlink_to(target)
    os.mkfifo(tmp_path / "pipe.md")
    (tmp_path / "big.md").write_text("x" * (vacuum.MAX_SOURCE_BYTES + 1))
    (tmp_path / "binary.md").write_bytes(b"\x80\x81\n")
    (tmp_path / "empty.md").write_text(" \n")

    def read(name):
        return vacuum.read(vacuum.Candidate(folder, name, "t", "t"))

    assert read("link.md").reason.startswith("can't open it")
    assert read("pipe.md").reason == "not a regular file"
    assert read("big.md").reason == "larger than 1,000,000 bytes"
    assert read("binary.md").reason == "not UTF-8 text"
    assert read("empty.md").reason == "empty"
    assert read("gone.md") is None
    assert read("target.md").text == "text\n"


@pytest.mark.parametrize(
    "text, expected",
    [
        ("---\nname: a\ndescription: b\ntype: user\n---\nbody\n", {"name": "a", "description": "b", "type": "user"}),
        ("---\nname: a\nmetadata:\n  type: feedback\n---\nbody\n", {"name": "a", "type": "feedback"}),
        ("---\nname: [a, b]\ntype: x\n---\n", {"type": "x"}),
        ("---\nname: a\n", None),
        ("---\n: [\n---\n", None),
        ("---\n- a\n---\n", None),
        ("no frontmatter\n", None),
        ("---\nname: !!python/object x\n---\n", {"name": "x"}),
    ],
)
def test_memory_frontmatter(text, expected):
    assert vacuum.memory(text) == expected


# Vacuum files

FOLDERS = """\
version: 0
space: notes
folders:
  - name: claude
    preset: claude-code
  - name: notes
    path: ~/notes
    include: ["**/*.md"]
    exclude: ["drafts/**"]
    kind: reference
watch: {interval: 90s, settle: 2m}
"""


def test_a_vacuum_file_lists_its_folders_and_mounts(tmp_path):
    loaded = vacuum.parse_folders(FOLDERS, tmp_path)
    assert (loaded.space, loaded.interval, loaded.settle) == ("notes", 90, 120)
    claude, notes = loaded.folders
    assert (claude.root, claude.display, claude.origin_preset) == (tmp_path / "claude", "~/.claude", "claude-code")
    assert (notes.display, notes.origin_preset, notes.include, notes.exclude, notes.kind) == ("~/notes", "files", ("**/*.md",), ("drafts/**",), "reference")
    assert vacuum.mounts(loaded.folders) == f"folder\tclaude\tclaude-code\t~/.claude\t-\t\n{CLAUDE_MOUNTS}folder\tnotes\t-\t~/notes\t-\t\n"


def test_a_preset_folder_leaves_out_what_it_excludes(tree, tmp_path):
    excludes = ["projects/beta/**", f"projects/{ALPHA}/memory/backup.md", "rules/**/*.md", "projects/x*/**", "CLAUDE.md"]
    loaded = vacuum.parse_folders(f"version: 0\nfolders:\n  - name: claude\n    preset: claude-code\n    exclude: {json.dumps(excludes)}\n", tmp_path)
    assert vacuum.mounts(loaded.folders) == f"folder\tclaude\tclaude-code\t~/.claude\t-\tprojects/beta\n{CLAUDE_MOUNTS}"
    folder = vacuum.Folder("claude", tree.root, "~/.claude", "claude-code", (), tuple(excludes))
    assert [candidate.relative for candidate in vacuum.candidates(folder)] == [f"projects/{ALPHA}/memory/hosts.md", f"projects/{ALPHA}/memory/link.md"]
    whole = vacuum.Folder("claude", tree.root, "~/.claude", "claude-code", (), ("projects/**", "rules/**"))
    assert vacuum.unmounted(whole) == ["projects", "rules"]
    assert [candidate.relative for candidate in vacuum.candidates(whole)] == ["CLAUDE.md"]
    assert vacuum.unmounted(vacuum.Folder("notes", tmp_path, "~/notes", None, ("*.md",), ("drafts/**",))) == []


def test_a_memory_folders_subfolders_are_read_and_links_reported(service, tmp_path, capsys):
    memory = tmp_path / "claude" / "projects" / "p" / "memory"
    _write(memory / "a.md", "The NAS scrubs monthly.\n")
    _write(memory / "finance" / "b.md", "The budget is reviewed in January.\n")
    _write(memory / "finance" / "MEMORY.md", "A nested index is a memory like any other.\n")
    _write(memory / "notes.txt", "Not a memory.\n")
    _write(tmp_path / "elsewhere" / "c.md", "Outside the memory folder.\n")
    (memory / "link.md").symlink_to(memory / "a.md")
    (memory / "finance" / "deep-link.md").symlink_to(memory / "a.md")
    (memory / "linked").symlink_to(tmp_path / "elsewhere")
    folder = vacuum.Folder("claude-code", tmp_path / "claude", "~/.claude", "claude-code")
    assert [candidate.relative for candidate in vacuum.candidates(folder) if not candidate.skip] == [
        "projects/p/memory/a.md",
        "projects/p/memory/finance/MEMORY.md",
        "projects/p/memory/finance/b.md",
    ]
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "~/.claude/projects/p/memory/a.md (new" in out
    assert "~/.claude/projects/p/memory/finance/b.md (new" in out
    assert "Skipped ~/.claude/projects/p/memory/link.md: symbolic link" in out
    assert "Skipped ~/.claude/projects/p/memory/finance/deep-link.md: symbolic link" in out
    assert "Skipped ~/.claude/projects/p/memory/linked: symbolic link" in out
    assert "notes.txt" not in out and "c.md" not in out


def test_a_folder_without_a_preset_matches_its_globs(service, tmp_path, capsys):
    root = tmp_path / "notes"
    for name in ("top.md", "deep/a/b.md", "drafts/wip.md", "image.png", "deep/c.txt"):
        _write(root / name, f"Note {name}.\n")
    folder = vacuum.Folder("notes", root, "~/notes", None, ("**/*.md", "**/*.txt"), ("drafts/**",), "reference")
    assert [candidate.relative for candidate in vacuum.candidates(folder)] == ["deep/a/b.md", "deep/c.txt", "top.md"]
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    assert "Sent notes: 3 sources in change" in capsys.readouterr().out
    envelopes = by_path(next(iter(stored(service).values())))
    assert envelopes["~/notes/deep/c.txt"]["media_type"] == "text/plain"
    assert envelopes["~/notes/top.md"]["origin"] == {
        "preset": "files",
        "label": "notes",
        "path": "~/notes/top.md",
        "project": None,
        "memory": None,
        "modified_at": envelopes["~/notes/top.md"]["origin"]["modified_at"],
        "kind": "reference",
        "previous": None,
    }


def test_a_file_another_folder_reads_isnt_recorded_as_deleted(service, tmp_path, capsys):
    root = tmp_path / "notes"
    for name in ("top.md", "work/plan.md"):
        _write(root / name, f"Overlapping note {name}.\n")
    folders = [
        vacuum.Folder("notes", root, "~/overlap", None, ("*.md",), (), "reference"),
        vacuum.Folder("work", root / "work", "~/overlap/work", None, ("**/*.md",), (), "reference"),
    ]
    assert vacuum.run(Client(), "me", folders, sys.stdout) == 0
    assert vacuum.run(Client(), "me", folders, sys.stdout) == 0
    assert "Recorded as deleted" not in capsys.readouterr().out
    (root / "work/plan.md").unlink()
    assert vacuum.run(Client(), "me", folders, sys.stdout) == 0
    assert capsys.readouterr().out.count("Recorded as deleted: ~/overlap/work/plan.md") == 1


@pytest.mark.parametrize(
    "text, error",
    [
        ("version: 0\nfolders: []\n", "folders"),
        ("version: 0\nfolders:\n  - name: a\n    path: ~/a\n", "folder 'a' needs include, or a preset"),
        ("version: 0\nfolders:\n  - name: a\n    include: ['*.md']\n", "folder 'a' needs a path"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code}\n  - {name: a, preset: claude-code}\n", "two folders are named 'a'"),
        ("version: 0\nfolders:\n  - {name: a, path: ~/a, include: ['../*.md']}\n", "include"),
        ("version: 0\nfolders:\n  - {name: a, path: relative, include: ['*.md']}\n", "path"),
        ("version: 0\nfolders:\n  - {name: a, preset: other}\n", "preset"),
        ("version: 0\nfolders:\n  - {name: A, preset: claude-code}\n", "name"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code, extra: 1}\n", "extra"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code, include: ['*.md']}\n", "folder 'a' has a preset, which decides what to read; use exclude"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code}\nwatch: {interval: soon}\n", "interval"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code, spaces: {Kiln: ['*.md']}}\n", "spaces"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code, spaces: {kiln-app: []}}\n", "spaces"),
        ("version: 0\nfolders:\n  - {name: a, preset: claude-code, spaces: {kiln-app: ['../*.md']}}\n", "spaces"),
    ],
)
def test_vacuum_file_mistakes(text, error):
    with pytest.raises((vacuum.VacuumError, vacuum.files.FileError), match=error):
        vacuum.parse_folders(text)


@pytest.mark.parametrize("text, seconds", [("90", 90), ("90s", 90), ("1.5m", 90), ("2h", 7200)])
def test_durations(text, seconds):
    assert vacuum.duration(text) == seconds


def test_the_cli_adds_an_agent_to_the_vacuums_list(service):
    path = service.root / "data" / "vacuum.yaml"
    add = lambda *args: service.cli("vacuum", *args, "--add")
    said = add("codex", "--dry-run").stdout
    assert "  ~/.codex/AGENTS.md: Your instructions for every project\n" in said and "rollout_summaries" not in said and "sent to" not in said and not path.exists()
    path.write_text("# Mine.\nversion: 0\nfolders:\n  - name: notes\n    path: ~/notes\n    include: ['*.md']\n")
    assert add("codex", "--host-path", "~/two").stdout == "The vacuum's list has codex now\n" and add("claude-code", "--host-path", "~/.claude").returncode == 0
    text = path.read_text()
    assert text.startswith("# Mine.\n") and [(folder.name, folder.display) for folder in vacuum.parse_folders(text).folders] == [("notes", "~/notes"), ("codex", "~/two"), ("claude-code", "~/.claude")]
    assert text.count("path:") == 2, "the usual folder isn't written"
    assert [(one.returncode, one.stdout) for one in (add("codex"), add("codex", "--dry-run"))] == [(0, "")] * 2
    for args, error in ((["codex", "--host-path", "~/three"], "collects codex from ~/two"), (["projects"], "list the projects"), ([], "--add goes with a preset"), (["codex", "--watch"], "--add goes with a preset")):
        assert (refused := add(*args)).returncode == 1 and error in refused.stderr
    assert path.read_text() == text


def test_adding_an_agent_says_where_a_model_sends_its_files(service):
    service.root.joinpath("data", "models.yaml").write_text("version: 0\nmodels:\n  far:\n    adapter: openai\n    url: https://api.example.com/v1\n    model: far-1\n")
    service.cli("space", "create", "crew")
    for picked, sent in (("crew", False), ("me", True)):
        assert service.cli("model", "use", "far", "--space", picked).returncode == 0
        assert ("far distills what they say, so it's sent to api.example.com." in service.cli("vacuum", "codex", "--add", "--dry-run").stdout) is sent


def test_the_cli_reads_a_vacuum_file(service, tree, tmp_path, monkeypatch, capsys):
    path = tmp_path / "vacuum.yaml"
    path.write_text("version: 0\nfolders:\n  - name: claude-code\n    preset: claude-code\n    path: /home/pat/.claude\n")
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main(["vacuum", "--folders", "-", "--mounts"]) == 0
    assert capsys.readouterr().out == "space\t_\nfolder\tclaude-code\tclaude-code\t/home/pat/.claude\t-\t\n" + CLAUDE_MOUNTS.replace("\tclaude\t", "\tclaude-code\t")
    assert main(["vacuum", "claude-code", "--mounts"]) == 0
    assert capsys.readouterr().out == "folder\tclaude-code\tclaude-code\t~/.claude\t-\t\n" + CLAUDE_MOUNTS.replace("\tclaude\t", "\tclaude-code\t")
    assert main(["vacuum", "--folders", str(path), "--root", str(tree.mounts), "--dry-run"]) == 0
    assert "/home/pat/.claude/CLAUDE.md (new, 29 bytes)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args, error",
    [
        (["vacuum"], "can't reach the knowr service"),
        (["vacuum", "claude-code", "--folders", "x.yaml"], "give a preset or --folders, not both"),
        (["vacuum", "claude-code", "--interval", "5s"], "--interval and --settle go with --watch"),
        (["vacuum", "claude-code", "--watch", "--interval", "0"], "the interval must be more than 0"),
        (["vacuum", "claude-code", "--watch", "--settle", "soon"], "isn't a duration"),
        (["vacuum", "claude-code", "--root", "/nonexistent"], "nothing is mounted at /nonexistent/claude-code"),
        (["vacuum", "--folders", "/nonexistent/vacuum.yaml"], "vacuum.yaml"),
    ],
)
def test_vacuum_command_mistakes(args, error, capsys):
    assert main(args) == 1
    assert error in capsys.readouterr().err


# Codex

SUMMARY = "memories_v2/rollout_summaries/2026-01-02T03-04-05-abcd-orchard_deploys.md"
CODEX_MOUNTS = (
    "mount\tcodex\t.\t.\tfile-or-link\tAGENTS.md\n"
    "mount\tcodex\t.\t.\tfile-or-link\tAGENTS.override.md\n"
    "mount\tcodex\t.\t.\tfile\tmemories_v2/MEMORY.md\n"
    "mount\tcodex\t.\t.\tfolder\tmemories_v2/extensions/ad_hoc\n"
    "mount\tcodex\t.\t.\tfile\tmemories/MEMORY.md\n"
    "mount\tcodex\t.\t.\tfolder\tmemories/extensions/ad_hoc\n"
)
CODEX_SUMMARY_MOUNTS = "mount\tcodex\t.\t.\tfolder\tmemories_v2/rollout_summaries\nmount\tcodex\t.\t.\tfolder\tmemories/rollout_summaries\n"


@pytest.fixture
def codex(tmp_path):
    """A fake ~/.codex mounted as the vacuum would see it, and decoys that must never be read."""
    root = tmp_path / "folders" / "codex"
    files = {
        "AGENTS.md": "# Instructions\n\n- Sign every commit.\n",
        "AGENTS.override.md": "# Instructions\n\n- Sign every tag.\n",
        "memories_v2/MEMORY.md": "# Memory\n\n- The orchard service deploys with Docker Compose on press-02.\n",
        "memories_v2/extensions/ad_hoc/database.md": "The orchard service uses PostgreSQL 17.\n",
        "memories_v2/extensions/ad_hoc/team/owners.md": "Bob owns the nightly imports.\n",
        "memories/MEMORY.md": "# Memory\n\n- Nightly imports run from systemd timers.\n",
        SUMMARY: "thread_id: 11111111-2222-3333-4444-555555555555\nupdated_at: 2026-01-02T03:04:06+00:00\ncwd: /home/alice/orchard\n\nThe user deploys the orchard service on press-02.\n",
    }
    decoys = [
        "auth.json",
        "config.toml",
        "history.jsonl",
        "session_index.jsonl",
        "state_5.sqlite",
        "memories_v2_1.sqlite",
        "sessions/2026/01/02/rollout-2026-01-02T03-04-05-11111111.jsonl",
        "memories_v2/memory_summary.md",
        "memories_v2/raw_memories.md",
        "memories_v2/phase2_workspace_diff.md",
        "memories_v2/.git/config",
        "memories_v2/extensions/ad_hoc/instructions.md",
        "memories_v2/extensions/ad_hoc/notes.txt",
        "memories_v2/extensions/other/notes.md",
        "memories_v2/rollout_summaries/deeper/old.md",
        "memories/extensions/ad_hoc/instructions.md",
        "skills/demo/SKILL.md",
    ]
    for name in files:
        _write(root / name, files[name])
    for name in decoys:
        _write(root / name, f"{MARKER} {name}\n")
    outside = tmp_path / "outside"
    _write(outside / "private.md", f"{MARKER} outside\n")
    (root / "memories_v2/extensions/ad_hoc/link.md").symlink_to(outside / "private.md")
    return Tree(root, outside, "", files)


def test_codex_sends_its_memories_and_reads_nothing_else(service, codex, watched, capsys):
    before = codex.hashes()
    watched.clear()
    assert main(["vacuum", "codex", "--root", str(codex.mounts)]) == 0
    seen = list(watched)
    lines = capsys.readouterr().out.splitlines()

    sent = sorted(name for name in codex.files if name != SUMMARY)
    assert lines[0] == f"vacuum: {len(sent)} files in codex: {len(sent)} new, 0 changed, 0 unchanged"
    assert [line.split(":")[0] for line in lines if line.startswith("Sent ")] == ["Sent user files"]
    assert lines[-1] == "Skipped ~/.codex/memories_v2/extensions/ad_hoc/link.md: symbolic link"
    (envelopes,) = stored(service).values()
    envelopes = by_path(envelopes)
    assert sorted(envelopes) == [f"~/.codex/{name}" for name in sent]
    folders = {path.removeprefix("~/.codex/"): envelope["origin"]["label"] for path, envelope in envelopes.items()}
    assert folders == {
        "AGENTS.md": "user-instructions",
        "AGENTS.override.md": "user-instructions",
        "memories/MEMORY.md": "memory",
        "memories_v2/MEMORY.md": "memory",
        "memories_v2/extensions/ad_hoc/database.md": "ad-hoc-note",
        "memories_v2/extensions/ad_hoc/team/owners.md": "ad-hoc-note",
    }
    origin = envelopes["~/.codex/memories_v2/MEMORY.md"]["origin"]
    assert (origin["preset"], origin["project"], origin["memory"]) == ("codex", None, None)

    history = git(service, "log", "--all", "-p")
    assert MARKER not in history and MARKER not in service.logged()
    top = str(codex.root.parent.parent)
    opened = {path for event, path in seen if event == "open" and path.startswith(top)}
    assert opened == {str(codex.root / name) for name in sent}
    listed = {path for event, path in seen if event != "open" and path.startswith(top)}
    assert listed == {str(codex.root / name) for name in ("memories_v2/extensions/ad_hoc", "memories_v2/extensions/ad_hoc/team", "memories/extensions/ad_hoc")}
    assert codex.hashes() == before


def test_codex_session_summaries_are_an_option(codex, tmp_path):
    text = "version: 0\nfolders:\n  - name: codex\n    preset: codex\n"
    (plain,) = vacuum.parse_folders(text, codex.mounts).folders
    assert vacuum.mounts([plain]) == "folder\tcodex\tcodex\t~/.codex\t-\t\n" + CODEX_MOUNTS
    assert SUMMARY not in [candidate.relative for candidate in vacuum.candidates(plain)]

    (summaries,) = vacuum.parse_folders(text + "    enable: [rollout_summaries]\n", codex.mounts).folders
    listed = vacuum.mounts([summaries])
    assert listed.startswith("folder\tcodex\tcodex\t~/.codex\t-\t\n")
    assert sorted(listed.splitlines()[1:]) == sorted((CODEX_MOUNTS + CODEX_SUMMARY_MOUNTS).splitlines())
    found = {candidate.relative: candidate for candidate in vacuum.candidates(summaries) if not candidate.skip}
    assert found[SUMMARY].origin_label == "session-summary"
    assert "memories_v2/rollout_summaries/deeper/old.md" not in found


def test_new_projects_is_an_option_that_reads_nothing_more(tree):
    text = "version: 0\nfolders:\n  - name: claude-code\n    preset: claude-code\n"
    (plain,) = vacuum.parse_folders(text, tree.mounts).folders
    (whole,) = vacuum.parse_folders(text + "    enable: [new_projects]\n", tree.mounts).folders
    assert vacuum.mounts([plain]).splitlines()[-1].endswith("folder\tprojects/*/memory") and vacuum.mounts([whole]).splitlines()[-1].endswith("folder\tprojects")
    assert vacuum.mounted([plain]) != vacuum.mounted([whole])
    assert [candidate.relative for candidate in vacuum.candidates(whole)] == [candidate.relative for candidate in vacuum.candidates(plain)]
    _write(tree.root / "projects/-home-rowan-Code-garden/memory/water.md", "Water at dawn.\n")
    _write(tree.root / "projects/-home-rowan-Code-garden/session.jsonl", "{}\n")
    found = [candidate.relative for candidate in vacuum.candidates(whole) if "garden" in candidate.relative]
    assert found == ["projects/-home-rowan-Code-garden/memory/water.md"]


@pytest.mark.parametrize(
    "folder, error",
    [
        ("{name: a, preset: codex, enable: [summaries]}", "folder 'a': preset codex has no option named summaries"),
        ("{name: a, preset: claude-code, enable: [rollout_summaries]}", "preset claude-code has no option named rollout_summaries"),
        ("{name: a, path: ~/a, include: ['*.md'], enable: [rollout_summaries]}", "folder 'a' turns on options, which only a preset has"),
    ],
)
def test_option_mistakes(folder, error):
    with pytest.raises(vacuum.VacuumError, match=error):
        vacuum.parse_folders(f"version: 0\nfolders:\n  - {folder}\n")


# agy and projects

ORCHARD = "~/Code/orchard"
PRESS = "/srv/press"
PROJECTS = f"version: 0\nfolders:\n  - name: projects\n    preset: projects\n    projects: [{ORCHARD}, {PRESS}]\n"


@pytest.fixture
def agy(tmp_path):
    """A fake ~/.gemini, mounted as the vacuum would see it, and decoys that must never be read."""
    root = tmp_path / "folders" / "agy"
    files = {
        "GEMINI.md": "# Preferences\n\n- Answer in British English.\n",
        "config/AGENTS.md": "- Prefer PostgreSQL over SQLite.\n",
        "config/rules/style.md": "- No emoji in commit messages.\n",
    }
    decoys = [
        "oauth_creds.json",
        "google_accounts.json",
        "settings.json",
        "antigravity-cli/brain/aaaaaaaa/transcript.md",
        "antigravity-cli/conversations/aaaaaaaa.db",
        "antigravity-cli/history.jsonl",
        "extensions/demo/GEMINI.md",
        "skills/demo/SKILL.md",
        "config/rules/readme.txt",
        "config/plugins/demo/rules/x.md",
    ]
    return _laid_out(root, files, decoys, tmp_path / "outside")


@pytest.fixture
def projects(tmp_path):
    """Two projects, mounted as the vacuum would see them, and decoys that must never be read."""
    root = tmp_path / "folders" / "projects"
    files = {
        "0/AGENTS.md": "# Orchard\n\n- Deploy with Docker Compose on press-02.\n",
        "0/packages/api/AGENTS.md": "- The API listens on port 8443.\n",
        "0/packages/api/AGENTS.override.md": "- The API logs to standard error.\n",
        "0/packages/api/CLAUDE.md": "- Name each route for its crop.\n",
        "0/packages/api/CLAUDE.local.md": "- The test basket is under the bench.\n",
        "0/CLAUDE.md": "- Run the tests before a commit.\n",
        "0/CLAUDE.local.md": "- The shears hang by the door.\n",
        "0/.claude/CLAUDE.md": "- Water the seedlings first.\n",
        "0/.claude/rules/ladders.md": "- Fold every ladder.\n",
        "0/.agents/AGENTS.md": "- The orchard gate opens at dawn.\n",
        "0/.agents/rules/imports.md": "- Nightly imports run from systemd timers.\n",
        "1/GEMINI.md": "# Press\n\n- press-01 is retired.\n",
        "1/notes/GEMINI.md": "- Notes are in English.\n",
    }
    decoys = [
        "0/README.md",
        "0/src/main.md",
        "0/.agents/workflows/deploy.md",
        "0/.claude/settings.local.json",
        "0/.claude/agents/pruner.md",
        "0/.claude/skills/graft/SKILL.md",
        "0/.git/config",
        "0/.git/AGENTS.md",
        "0/node_modules/left/AGENTS.md",
        "0/packages/api/vendor/right/AGENTS.md",
        "0/packages/api/vendor/right/CLAUDE.md",
        "0/node_modules/left/GEMINI.md",
        "0/.git/AGENTS.override.md",
        "0/.git/CLAUDE.md",
        "1/notes/CLAUDE.md.bak",
    ]
    made = _laid_out(root, files, decoys, tmp_path / "outside")
    (root / "0/.agents/rules/link.md").symlink_to(made.outside / "private.md")
    (root / "0/linked").symlink_to(made.outside)
    return made


def _laid_out(root: Path, files: dict[str, str], decoys: list[str], outside: Path) -> Tree:
    for name in files:
        _write(root / name, files[name])
    for name in decoys:
        _write(root / name, f"{MARKER} {name}\n")
    _write(outside / "private.md", f"{MARKER} outside\n")
    _write(outside / "AGENTS.md", f"{MARKER} outside\n")
    return Tree(root, outside, "", files)


def _project_path(relative: str) -> str:
    number, rest = relative.split("/", 1)
    return f"{(ORCHARD, PRESS)[int(number)]}/{rest}"


def test_agy_sends_its_global_files_and_reads_nothing_else(service, agy, watched, capsys):
    watched.clear()
    assert main(["vacuum", "agy", "--root", str(agy.mounts)]) == 0
    opened = {path for event, path in list(watched) if event == "open" and path.startswith(str(agy.mounts))}
    assert opened == {str(agy.root / name) for name in agy.files}
    assert capsys.readouterr().out.splitlines()[0] == "vacuum: 3 files in agy: 3 new, 0 changed, 0 unchanged"
    origins = {path: (e["origin"]["preset"], e["origin"]["label"], e["origin"]["project"]) for path, e in by_path(envelope for group in stored(service).values() for envelope in group).items()}
    assert origins == {
        "~/.gemini/GEMINI.md": ("agy", "user-instructions", None),
        "~/.gemini/config/AGENTS.md": ("agy", "user-instructions", None),
        "~/.gemini/config/rules/style.md": ("agy", "user-rules", None),
    }
    assert MARKER not in git(service, "log", "--all", "-p")


def test_projects_send_their_agent_files_and_read_nothing_else(service, projects, watched, capsys, monkeypatch):
    monkeypatch.setattr(sys, "stdin", io.StringIO(PROJECTS))
    before = projects.hashes()
    watched.clear()
    assert main(["vacuum", "--folders", "-", "--root", str(projects.mounts)]) == 0
    seen = list(watched)
    lines = capsys.readouterr().out.splitlines()

    assert lines[0] == "vacuum: 13 files in projects: 13 new, 0 changed, 0 unchanged"
    assert sorted(line.split(":")[0] for line in lines if line.startswith("Sent ")) == [f"Sent project {PRESS}", f"Sent project {ORCHARD}"]
    assert lines[-1] == f"Skipped {ORCHARD}/.agents/rules/link.md: symbolic link"
    origins = {path: (e["origin"]["preset"], e["origin"]["label"], e["origin"]["project"]) for path, e in by_path(envelope for group in stored(service).values() for envelope in group).items()}
    assert origins == {
        f"{ORCHARD}/AGENTS.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/packages/api/AGENTS.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/packages/api/AGENTS.override.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/packages/api/CLAUDE.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/packages/api/CLAUDE.local.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/CLAUDE.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/CLAUDE.local.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/.claude/CLAUDE.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/.claude/rules/ladders.md": ("projects", "project-rules", ORCHARD),
        f"{ORCHARD}/.agents/AGENTS.md": ("projects", "project-instructions", ORCHARD),
        f"{ORCHARD}/.agents/rules/imports.md": ("projects", "project-rules", ORCHARD),
        f"{PRESS}/GEMINI.md": ("projects", "project-instructions", PRESS),
        f"{PRESS}/notes/GEMINI.md": ("projects", "project-instructions", PRESS),
    }
    assert MARKER not in git(service, "log", "--all", "-p") and MARKER not in service.logged()
    opened = {path for event, path in seen if event == "open" and path.startswith(str(projects.mounts))}
    assert opened == {str(projects.root / name) for name in projects.files}
    assert projects.hashes() == before


def test_what_a_projects_folder_mounts_and_leaves_out(projects):
    (listed,) = vacuum.parse_folders(PROJECTS, projects.mounts).folders
    kinds = [("file", "**/AGENTS.md"), ("file", "**/AGENTS.override.md"), ("file", "**/CLAUDE.md"), ("file", "**/CLAUDE.local.md"), ("file", ".claude/CLAUDE.md"), ("folder", ".claude/rules"), ("file", "**/GEMINI.md"), ("file", ".agents/AGENTS.md"), ("file", ".agents/GEMINI.md"), ("folder", ".agents/rules")]
    assert vacuum.mounts([listed]) == "folder\tprojects\tprojects\t-\t-\t\n" + "".join(
        f"mount\tprojects\t{place}\t{number}\t{kind}\t{pattern}\n" for number, place in enumerate((ORCHARD, PRESS)) for kind, pattern in kinds
    )
    assert vacuum.single_files(listed) == [projects.root / name for name in ("0/AGENTS.md", "0/packages/api/AGENTS.md", "0/packages/api/AGENTS.override.md", "0/CLAUDE.md", "0/packages/api/CLAUDE.md", "0/CLAUDE.local.md", "0/packages/api/CLAUDE.local.md", "0/.claude/CLAUDE.md", "0/.agents/AGENTS.md", "1/GEMINI.md", "1/notes/GEMINI.md")]
    excluded = vacuum.Folder("projects", projects.root, None, "projects", exclude=("packages/**",), projects=(ORCHARD,))
    assert [candidate.display for candidate in vacuum.candidates(excluded) if not candidate.skip] == [f"{ORCHARD}/{name}" for name in ("AGENTS.md", "CLAUDE.md", "CLAUDE.local.md", ".claude/CLAUDE.md", ".claude/rules/ladders.md", ".agents/AGENTS.md", ".agents/rules/imports.md")]


def test_what_a_folder_collects_is_known_from_the_path_alone(projects):
    (listed,) = vacuum.parse_folders(PROJECTS, projects.mounts).folders
    found = {candidate.display for candidate in vacuum.candidates(listed) if not candidate.skip}
    everything = [_project_path(path.relative_to(projects.root).as_posix()) for path in projects.root.rglob("*") if path.is_file() and not path.is_symlink() and ".git/" not in str(path)]
    assert {path for path in everything if listed.collects("projects", path)} == found
    assert not listed.collects("agy", f"{ORCHARD}/AGENTS.md") and not listed.collects("projects", "~/Code/orchard-2/AGENTS.md")
    (codex,) = vacuum.parse_folders("version: 0\nfolders:\n  - {name: codex, preset: codex}\n").folders
    assert codex.collects("codex", "~/.codex/memories_v2/MEMORY.md") and not codex.collects("codex", "~/.codex/memories_v2/rollout_summaries/a.md")
    (notes,) = vacuum.parse_folders("version: 0\nfolders:\n  - {name: notes, path: ~/notes, include: ['**/*.md'], exclude: ['drafts/**']}\n").folders
    assert notes.collects("files", "~/notes/a/b.md") and not notes.collects("files", "~/notes/drafts/b.md")


FINDING = "version: 0\nfolders:\n  - {name: projects, preset: projects, find: [~/Code], owners: [git.example.org/rowan]%s}\n"


@pytest.fixture
def code(tmp_path):
    """A folder of projects, mounted whole: ones that are the person's, one that isn't, and folders that are neither."""
    root = tmp_path / "folders" / "projects" / "0"
    remotes = {
        "orchard": None,
        "press": "git@git.example.org:rowan/press.git",
        "kiln": "https://token:x@git.example.org/Rowan/kiln.git",
        "widgets": "https://git.example.org/widget-foundation/widgets.git",
    }
    for name, url in remotes.items():
        _write(root / name / "AGENTS.md", f"- Rules for {name}.\n")
        _write(root / name / ".git" / "config", "[core]\n\tbare = false\n" + (f'[remote "origin"]\n\turl = {url}\n\tfetch = +refs/heads/*:refs/remotes/origin/*\n' if url else ""))
    _write(root / "plain" / "CLAUDE.md", "- Rules for plain.\n")
    _write(root / "press-copy" / "AGENTS.md", "- Rules for press.\n")
    _write(root / "press-copy" / ".git", "gitdir: /home/rowan/Code/press/.git/worktrees/press-copy\n")
    _write(root / "orchard" / "tools" / "borrowed" / "AGENTS.md", "- Someone else's rules.\n")
    _write(root / "orchard" / "tools" / "borrowed" / ".git" / "HEAD", "ref: refs/heads/main\n")
    _write(root / "photos" / "readme.txt", "No rules here.\n")
    _write(root / ".hidden" / "AGENTS.md", "- Hidden rules.\n")
    (root / "linked").symlink_to(root / "orchard")
    return root


def finding(code, more: str = "") -> vacuum.Folder:
    (folder,) = vacuum.parse_folders(FINDING % more, code.parent.parent).folders
    return folder


def test_projects_are_found_in_a_folder_that_holds_them(code):
    found = {project.path: (project.owner, project.mine) for project in vacuum.found_projects(finding(code))}
    assert found == {
        "~/Code/kiln": ("git.example.org/Rowan", True),
        "~/Code/orchard": (None, True),
        "~/Code/plain": (None, True),
        "~/Code/press": ("git.example.org/rowan", True),
        "~/Code/widgets": ("git.example.org/widget-foundation", False),
    }
    read = [(candidate.display, candidate.project) for candidate in vacuum.candidates(finding(code))]
    assert read == [(f"~/Code/{name}/{file}", f"~/Code/{name}") for name, file in (("kiln", "AGENTS.md"), ("orchard", "AGENTS.md"), ("plain", "CLAUDE.md"), ("press", "AGENTS.md"))]
    _write(code / "later" / "AGENTS.md", "- Rules for later.\n")
    assert "~/Code/later" in {project.path for project in vacuum.found_projects(finding(code)) if project.mine}


def test_a_person_says_whose_a_project_is_once(code):
    def read(more: str) -> set[str | None]:
        return {candidate.project for candidate in vacuum.candidates(finding(code, more))}

    assert "~/Code/widgets" in read(", mine: [~/Code/widgets]")
    left = finding(code, ", not_mine: [~/Code/widgets, ~/Code/kiln]")
    assert {project.path for project in vacuum.found_projects(left)} == {"~/Code/orchard", "~/Code/plain", "~/Code/press"}
    assert not left.collects("projects", "~/Code/kiln/AGENTS.md") and left.collects("projects", "~/Code/orchard/packages/api/AGENTS.md")
    assert not left.collects("projects", "~/Code/orchard/README.md") and not left.collects("projects", "~/Code/AGENTS.md")
    assert vacuum.mounts([left]) == "folder\tprojects\tprojects\t-\t-\t\nmount\tprojects\t~/Code\t0\tfolder\t.\n" == vacuum.mounts([finding(code)])
    assert vacuum.single_files(left) == []


def test_a_project_knowr_already_reads_stays_when_its_repository_moves(service, code, capsys):
    folder = finding(code)
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    (code / "orchard" / ".git" / "config").write_text('[remote "origin"]\n\turl = https://git.example.org/guild/orchard.git\n')
    capsys.readouterr()
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "4 files in projects: 0 new, 0 changed, 4 unchanged" in out and "deleted" not in out


def test_a_deleted_project_is_recorded_but_an_empty_folder_of_projects_isnt(service, code, capsys):
    folder = finding(code)
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    shutil.rmtree(code / "plain")
    capsys.readouterr()
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    assert "Would record as deleted: ~/Code/plain/CLAUDE.md" in capsys.readouterr().out
    for path in list(code.iterdir()):
        path.unlink() if path.is_symlink() else shutil.rmtree(path)
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    assert "deleted" not in capsys.readouterr().out
    out = io.StringIO()
    vacuum_watch.watch(Client(), "me", [folder], out, cycles=2, settle=0, sleep=lambda _: None)
    assert "deleted" not in out.getvalue()


def test_the_health_page_hears_which_projects_wait_for_an_answer(service, code):
    told = []
    vacuum_watch.watch(Client(), "me", [finding(code)], io.StringIO(), cycles=1, sleep=lambda _: None, report=lambda **values: told.append(values))
    assert told[-1]["folders"][0]["asking"] == [{"project": "~/Code/widgets", "owner": "git.example.org/widget-foundation"}]


def test_projects_known_only_from_notes_are_counted():
    noted = ["-home-rowan-Code-orchard", "-Users-rowan-Code-press-api", "-home-rowan-Work-kiln", "-home-rowan", "-root-lamp"]
    assert unread(noted, [], []) == 4
    assert unread(noted, ["~/Code/orchard", "~/Code/press"], []) == 2
    assert unread(noted, ["~/lamp"], ["~/Code"]) == 1


@pytest.mark.parametrize("entry, problem", [
    ("{name: projects, preset: projects, projects: [~/Code/orchard], owners: [git.example.org/rowan]}", "which goes with find"),
    ("{name: codex, preset: codex, find: [~/Code]}", "which only the projects preset takes"),
])  # fmt: skip
def test_what_finding_projects_needs(entry, problem):
    with pytest.raises(vacuum.VacuumError, match=problem):
        vacuum.parse_folders(f"version: 0\nfolders:\n  - {entry}\n")


def test_a_file_deleted_from_a_project_is_recorded(service, projects, capsys):
    (folder,) = vacuum.parse_folders(PROJECTS, projects.mounts).folders
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    (projects.root / "0/AGENTS.md").unlink()
    capsys.readouterr()
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    out = capsys.readouterr().out
    assert f"Would record as deleted: {ORCHARD}/AGENTS.md" in out
    assert out.count("Would record as deleted") == 1


def test_a_missing_project_or_folder_loses_nothing_and_an_empty_one_does(service, projects, tree, capsys, monkeypatch):
    listing = PROJECTS + "  - {name: claude-code, preset: claude-code}\n"

    def vacuumed(*args):
        monkeypatch.setattr(sys, "stdin", io.StringIO(listing))
        assert main(["vacuum", "--folders", "-", "--root", str(projects.mounts), *args]) == 0
        return capsys.readouterr()

    vacuumed()
    away = projects.mounts.parent / "away"
    away.mkdir()
    (projects.root / "1").rename(away / "press")
    tree.root.rename(away / "claude-code")
    found = vacuumed("--dry-run")
    assert "Skipped claude-code: it isn't mounted" in found.err and "Would record as deleted" not in found.out
    (projects.root / "1").mkdir()
    assert f"Would record as deleted: {PRESS}/GEMINI.md" in vacuumed("--dry-run").out


def test_the_docs_list_what_each_preset_reads():
    """docs/vacuum.md's table has every file each preset reads, with what the preset says it is, and no others."""
    text = (Path(__file__).resolve().parent.parent / "docs" / "vacuum.md").read_text()
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in text.splitlines() if line.startswith("| ")]
    listed, name = {}, ""
    for row in rows:
        name = row[0].strip("*") or name
        listed.setdefault(name, []).append((row[1].strip("`"), row[2]))
    names = {"claude-code": "Claude Code", "codex": "Codex", "agy": "agy", "projects": "Project files"}
    assert sorted(names) == sorted(vacuum.preset_names())
    for preset, title in names.items():
        loaded = vacuum.load_preset(preset)
        reads = [(f"{loaded.path}/{rule.glob}" if loaded.path else rule.glob, rule.about + (", if you turn them on" if rule.option else "")) for rule in loaded.rules]
        assert listed[title] == reads


def test_each_folder_is_its_own_batch_in_a_run_with_several(service, codex, projects, capsys):
    loaded = vacuum.parse_folders(f"{PROJECTS}  - name: codex\n    preset: codex\n", projects.mounts)
    assert vacuum.run(Client(), "me", loaded.folders, sys.stdout, dry_run=True) == 0
    assert [line.split(":")[0] for line in capsys.readouterr().out.splitlines() if line.startswith("Would send ")] == [
        "Would send codex user files",
        f"Would send projects project {PRESS}",
        f"Would send projects project {ORCHARD}",
    ]
    assert vacuum.run(Client(), "me", loaded.folders, sys.stdout) == 0
    assert [line.split(":")[0] for line in capsys.readouterr().out.splitlines() if line.startswith("Sent ")] == [
        "Sent codex user files",
        f"Sent projects project {PRESS}",
        f"Sent projects project {ORCHARD}",
    ]
    tools = sorted(tuple(sorted({envelope["origin"]["preset"] for envelope in group})) for group in stored(service).values())
    assert tools == [("codex",), ("projects",), ("projects",)]


def test_watching_several_folders_names_each_batch(service, codex, projects):
    loaded = vacuum.parse_folders(f"{PROJECTS}  - name: codex\n    preset: codex\n", projects.mounts)
    clock = Clock(lambda cycle, now: None)
    out = Output()
    assert vacuum_watch.watch(Recorder(), "me", loaded.folders, out, interval=60, settle=300, clock=clock.time, sleep=clock.sleep, cycles=8) == 0
    assert sorted(line.split(":")[0] for line in out.lines if line.startswith("Sent ")) == [
        "Sent codex user files",
        f"Sent projects project {PRESS}",
        f"Sent projects project {ORCHARD}",
    ]


@pytest.mark.parametrize(
    "folder, error",
    [
        ("{name: a, preset: claude-code, projects: [~/x]}", "folder 'a' lists projects, which only the projects preset takes"),
        ("{name: a, path: ~/a, include: ['*.md'], projects: [~/x]}", "folder 'a' lists projects"),
        ("{name: a, preset: projects}", "folder 'a' needs find"),
        ("{name: a, preset: projects, path: ~/x, projects: [~/x]}", "takes no path"),
        ("{name: a, preset: projects, projects: [x]}", "projects"),
        ("{name: a, preset: projects, projects: [~/x/]}", "projects"),
        ("{name: a, preset: projects, projects: [~/x, ~/x]}", "projects"),
    ],
)
def test_project_mistakes(folder, error):
    with pytest.raises((vacuum.VacuumError, vacuum.files.FileError), match=error):
        vacuum.parse_folders(f"version: 0\nfolders:\n  - {folder}\n")


def test_projects_cant_be_read_without_a_list():
    with pytest.raises(vacuum.VacuumError, match="list the projects to read"):
        vacuum.preset_folder("projects", None, None)


@pytest.mark.parametrize(
    "top, error",
    [
        ("mount: [{file: AGENTS.md}]\nread: [{glob: AGENTS.md, label: x}]", "either path or projects"),
        ("path: ~/.demo\nprojects: true\nmount: [{file: AGENTS.md}]\nread: [{glob: AGENTS.md, label: x}]", "either path or projects"),
        ("projects: true\nmount: [{folder: '*'}]\nread: [{glob: '{project}/AGENTS.md', label: x}]", "can't use \\{project\\}"),
        ("path: ~/.demo\nmount: [{file: '**/AGENTS.md'}]\nread: [{glob: '**/AGENTS.md', label: x}]", "files at any depth"),
    ],
)
def test_preset_project_mistakes(monkeypatch, top, error):
    monkeypatch.setattr(vacuum.files, "preset_names", lambda: ("demo",))
    monkeypatch.setattr(vacuum.files, "preset_text", lambda name: f"version: 0\n{top}\n")
    vacuum.load_preset.cache_clear()
    try:
        with pytest.raises(vacuum.VacuumError, match=error):
            vacuum.load_preset("demo")
    finally:
        vacuum.load_preset.cache_clear()


# Remote


def test_the_vacuum_pushes_over_http_with_a_token(service, tree, tmp_path, monkeypatch, capsys):
    token = service.client("laptop", type="vacuum", device="laptop")
    token_file = tmp_path / "token"
    token_file.write_text(token + "\n")
    token_file.chmod(0o600)
    monkeypatch.setenv("KNOWR_URL", f"http://127.0.0.1:{service.port}")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "no-socket"))
    assert vacuum_cli(tree) == 0
    envelopes = [envelope for group in stored(service, "laptop").values() for envelope in group]
    assert len(envelopes) == 6
    assert {(e["client_id"], e["channel"], e["client"]) for e in envelopes} == {(service.local("GET", "/v0/admin/clients").body["clients"][0]["id"], "vacuum", vacuum.CLIENT)}
    assert token not in capsys.readouterr().out + service.logged()


def test_an_agents_token_cant_push(service, tree, tmp_path, monkeypatch, capsys):
    token_file = tmp_path / "token"
    token_file.write_text(service.client("reader"))
    monkeypatch.setenv("KNOWR_URL", f"http://localhost:{service.port}/")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(token_file))
    assert vacuum_cli(tree) == 1
    assert capsys.readouterr().err == "knowr: this client can't do this in space me: it needs vacuum\n"


def test_remote_addresses_and_token_files(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="use https"):
        RemoteClient("http://knowr.example:8765", "knowr_x")
    with pytest.raises(ValueError, match="isn't an http or https URL"):
        RemoteClient("ftp://knowr.example", "knowr_x")
    with pytest.raises(ValueError, match="query"):
        RemoteClient("https://knowr.example/?a=b", "knowr_x")
    connection = RemoteClient("https://knowr.example:8443/knowr", "knowr_x")._connection()
    assert connection._context.minimum_version == ssl.TLSVersion.TLSv1_3
    assert connection._context.verify_mode == ssl.CERT_REQUIRED and connection._context.check_hostname
    authority = tmp_path / "authority.pem"
    authority.write_text("not a certificate\n")
    for path in (authority, tmp_path / "missing"):
        monkeypatch.setenv("KNOWR_CA_FILE", str(path))
        with pytest.raises(ValueError, match="KNOWR_CA_FILE isn't a file of PEM certificates"):
            RemoteClient("https://knowr.example", "knowr_x")
    monkeypatch.delenv("KNOWR_CA_FILE")
    monkeypatch.setenv("KNOWR_URL", "https://knowr.example")
    monkeypatch.delenv("KNOWR_TOKEN_FILE", raising=False)
    with pytest.raises(ValueError, match="needs KNOWR_TOKEN_FILE"):
        from_env()
    secret = tmp_path / "token"
    secret.write_text("password123 not a token\n")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(secret))
    with pytest.raises(ValueError, match="doesn't hold a knowr token") as raised:
        from_env()
    assert "password123" not in str(raised.value)
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(tmp_path / "missing"))
    with pytest.raises(ValueError, match="can't read KNOWR_TOKEN_FILE"):
        from_env()
    monkeypatch.delenv("KNOWR_URL")
    secret.write_text("knowr_x\n")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(secret))
    here = from_env()
    assert type(here) is Client and here.key == "knowr_x"


# Spaces


GIVEN = (("user", ("CLAUDE.md", "rules/**")),)
OWN_FILES = {"~/.claude/CLAUDE.md", "~/.claude/rules/style.md", "~/.claude/rules/hosts/debian.md"}


@pytest.fixture
def spaces(service):
    """The service with a space that's its owner's own, alice, and one they share, kiln-app."""
    client = Client()
    client.post("admin", "spaces", body={"name": "alice", "team": False, "user": True})
    client.post("admin", "spaces", body={"name": "kiln-app", "team": True, "user": False})
    return service


def claude(tree, *given, **more) -> vacuum.Folder:
    """The fake ~/.claude, without the file that's never taken, and with some of its files given to other spaces."""
    return dataclasses.replace(vacuum.preset_folder("claude-code", tree.root, None), spaces=given, exclude=("**/leak.md",), **more)


def held(served, space: str) -> set[str]:
    """The paths of the files that a space has and that aren't gone."""
    return {row["path"] for row in Client().get("s", space, "origins", "claude-code")["origins"] if not row["deleted"]}


def watching(tree, folder, cycles: int = 1, steps=lambda cycle, now: None, client=None):
    """Watches a folder, and returns what it wrote and the last problem it reported for the folder."""
    clock, out, told = Clock(steps), Output(), []
    vacuum_watch.watch(client or Recorder(), "me", [folder], out, interval=60, settle=0, clock=clock.time, sleep=clock.sleep, cycles=cycles, report=lambda **values: told.append(values))
    return out.lines, told[-1]["folders"][0]["problem"]


def test_each_file_goes_to_the_first_space_that_matches_it():
    text = "version: 0\nfolders:\n  - {name: a, preset: projects, projects: [~/src/kiln], spaces: {kiln-app: [AGENTS.md], user: ['**']}}\n  - {name: b, path: ~/notes, include: ['*.md']}\n"
    folders = vacuum.parse_folders(text).folders
    found = {path: vacuum.goes_to(folders, preset, path) for preset, path in (("projects", "~/src/kiln/AGENTS.md"), ("projects", "~/src/kiln/web/AGENTS.md"), ("projects", "~/src/barn/AGENTS.md"), ("files", "~/notes/a.md"))}
    assert found == {"~/src/kiln/AGENTS.md": "kiln-app", "~/src/kiln/web/AGENTS.md": "user", "~/src/barn/AGENTS.md": None, "~/notes/a.md": ""}


def test_a_run_sends_each_file_to_its_space(spaces, tree, capsys):
    folder = claude(tree, *GIVEN)
    assert vacuum.run(Client(), "me", [folder], sys.stdout, dry_run=True) == 0
    planned = capsys.readouterr().out
    assert "Would send user files to alice: ~/.claude/CLAUDE.md" in planned and f"Would send project {ALPHA} to me: " in planned
    assert held(spaces, "alice") == set()
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    assert "Sent user files to alice: 3 sources" in capsys.readouterr().out
    assert held(spaces, "alice") == OWN_FILES and held(spaces, "me") and not held(spaces, "me") & OWN_FILES
    assert vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    again = capsys.readouterr().out
    assert "Sent" not in again and "Recorded" not in again


def test_a_file_given_another_space_leaves_the_one_it_was_in(spaces, tree, capsys):
    for given, where, left in (((), "me", None), (GIVEN, "alice", "me"), ((("user", ("rules/**",)),), "me", "alice")):
        assert vacuum.run(Client(), "me", [claude(tree, *given)], sys.stdout) == 0
        assert "~/.claude/CLAUDE.md" in held(spaces, where)
        if left:
            assert "~/.claude/CLAUDE.md" not in held(spaces, left) and f"Recorded as no longer in {left}: ~/.claude/CLAUDE.md" in capsys.readouterr().out
    [record] = [envelope["origin"] for envelope in applied_deletions(spaces) if envelope["origin"]["path"] == "~/.claude/CLAUDE.md"]
    assert record["uncollected"] is True


def test_a_watched_file_leaves_its_old_space_only_once_the_new_one_has_it(spaces, tree):
    assert watching(tree, claude(tree))[1] is None
    old = held(spaces, "me")
    client = Recorder()
    client.fail = 1
    lines, problem = watching(tree, claude(tree, *GIVEN), client=client)
    assert held(spaces, "me") == old and "couldn't send 3 files to alice, will try again" in problem and not any("no longer in" in line for line in lines)
    lines, problem = watching(tree, claude(tree, *GIVEN))
    assert held(spaces, "alice") == OWN_FILES and held(spaces, "me") == old - OWN_FILES and problem is None
    assert sum("Recorded as no longer in me" in line for line in lines) == 3


def test_a_file_deleted_from_disk_goes_from_the_space_it_is_in(spaces, tree):
    def steps(cycle, now):
        (tree.root / "rules/style.md").unlink(missing_ok=True)

    lines, _ = watching(tree, claude(tree, *GIVEN), 3, steps)
    assert "Recorded as deleted: ~/.claude/rules/style.md" in lines and held(spaces, "alice") == OWN_FILES - {"~/.claude/rules/style.md"}


def test_files_for_a_space_the_vacuum_doesnt_have_wait_and_the_rest_go(spaces, tree, capsys):
    folder = claude(tree, ("barn", ("CLAUDE.md",)))
    lines, problem = watching(tree, folder)
    assert problem == "this vacuum has no space 'barn'"
    assert held(spaces, "me") and "~/.claude/CLAUDE.md" not in held(spaces, "me")
    assert vacuum.run(Client(), "me", [claude(tree)], sys.stdout) == vacuum.run(Client(), "me", [folder], sys.stdout) == 0
    assert "Skipped ~/.claude/CLAUDE.md: this vacuum has no space 'barn'" in capsys.readouterr().out and "~/.claude/CLAUDE.md" in held(spaces, "me")


def test_files_for_a_space_the_vacuum_doesnt_have_dont_stop_it_while_knowr_is_away(spaces, tree):
    class Away(Recorder):
        asked = 0

        def get(self, *parts, **more):
            self.asked += parts == ("spaces",)
            if parts == ("spaces",) and self.asked == 2:
                raise Unreachable("can't reach the knowr service at the test socket; is it running?")
            return super().get(*parts, **more)

    client = Away()
    lines, problem = watching(tree, claude(tree, ("barn", ("CLAUDE.md",))), 4, client=client)
    assert client.asked == 4 and problem == "this vacuum has no space 'barn'"


def test_a_file_that_another_device_sends_is_refused_and_named(spaces, tree):
    token = Client().post("admin", "clients", body={"name": "vacuum", "type": "vacuum", "device": "laptop2", "spaces": {"kiln-app": ["vacuum"]}})["token"]
    file = {"source": "- Label every jar.\n", "origin": {"preset": "claude-code", "label": "user-instructions", "path": "~/.claude/CLAUDE.md"}}
    sent = spaces.http("POST", "/v0/s/kiln-app/batch", {"sources": [file]}, token=token)
    assert sent.status == 200 and sent.body["results"][0]["status"] == "stored", sent.body
    lines, problem = watching(tree, claude(tree, ("kiln-app", ("CLAUDE.md", "rules/style.md"))), 2)
    assert problem == "laptop2 already sends ~/.claude/CLAUDE.md to kiln-app, where a file comes from one device"
    assert held(spaces, "kiln-app") == {"~/.claude/rules/style.md"}
    assert watching(tree, claude(tree))[1] is None and "~/.claude/CLAUDE.md" in held(spaces, "me"), "in a device's own space, each has its own"


def test_files_for_a_space_the_device_can_only_read_wait_until_it_can_add(spaces, tree):
    token = Client().post("admin", "clients", body={"name": "vacuum", "type": "vacuum", "device": "laptop2"})["token"]
    laptop = lambda: RemoteClient(f"http://localhost:{spaces.port}/", token)
    out = Output()

    def steps(cycle, now):
        if cycle == 2:
            Client().post("admin", "devices", "laptop2", body={"spaces": {"alice": ["ask", "tell"]}})

    def watched(cycles):
        told = []
        clock = Clock(steps)
        code = vacuum_watch.watch(laptop(), "_", [claude(tree, *GIVEN)], out, settle=0, clock=clock.time, sleep=clock.sleep, cycles=cycles, report=lambda **values: told.append(values))
        return code, told[-1]["folders"][0]["problem"]

    code, problem = watched(9)
    assert code == STALE_EXIT and problem == "this device can't tell in alice; to let it, run knowr device set DEVICE --space alice --allow ask --allow tell"
    known = laptop().get("s", "laptop2", "origins", "claude-code")["origins"]
    assert known and not {row["path"] for row in known} & OWN_FILES
    assert watched(1) == (0, None)
    assert {row["path"] for row in laptop().get("s", "alice", "origins", "claude-code")["origins"]} == OWN_FILES


def test_a_named_space_that_fails_doesnt_stop_the_rest(monkeypatch):
    from knowr.client import ServiceError

    class SpacesClient:
        def get(self, *parts, **more):
            return {"spaces": [{"id": f"s_{name}", "name": name} for name in ("me", "barn", "crew")], "default_space": "me", "own": {}}

    def known(client, space, folders):
        if space == "s_barn":
            raise ServiceError(500, "its settings can't be read")
        return {}

    monkeypatch.setattr(vacuum, "known_origins", known)
    folder = SimpleNamespace(spaces=(("barn", ()), ("crew", ())))
    spaces, _ = vacuum.find_spaces(SpacesClient(), "me", [folder])
    assert spaces.ids == {"": "s_me", "crew": "s_crew"} and spaces.problems == {"barn": "barn can't be used now: its settings can't be read"}
