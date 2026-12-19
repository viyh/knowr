"""The vacuum against a generated fake ~/.claude: what it reads, sends, and skips, and that it changes nothing."""

import hashlib
import io
import json
import os
import secrets
import signal
import ssl
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

import pytest

from knowr import vacuum
from knowr.cli import main
from knowr.client import Client, RemoteClient, ServiceError, Unreachable, from_env

MARKER = "DECOY-" + secrets.token_hex(8)
ALPHA = "-Users-alice-Code-alpha"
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
    root = tmp_path / "sources" / "claude-code"
    token = fake("betterleaks.github-pat")
    files = {
        "CLAUDE.md": "# Preferences\n\n- Be concise.\n",
        "rules/style.md": "- Use Oxford commas.\n",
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


def git(served, *args: str) -> str:
    return subprocess.run(["git", "-C", str(served.root / "data" / "spaces" / "me"), *args], capture_output=True, text=True, check=True).stdout


def stored(served) -> dict[str, list[dict]]:
    """Each proposal's envelopes, by proposal id."""
    found = {}
    for ref in git(served, "for-each-ref", "--format=%(refname)", "refs/heads/knowr/p/").split():
        names = git(served, "diff", "--name-only", f"main...{ref}").split()
        inputs = {name.rsplit(".", 1)[0]: name for name in names if not name.endswith(".json")}
        found[ref.rsplit("/", 1)[1]] = [
            json.loads(git(served, "show", f"{ref}:{name}")) | {"input": inputs[name.removesuffix(".json")]} for name in names if name.endswith(".json")
        ]
    return found


@pytest.fixture
def service(serve, monkeypatch):
    served = serve().start()
    monkeypatch.setenv("KNOWR_SOCKET", str(served.socket))
    monkeypatch.delenv("KNOWR_URL", raising=False)
    return served


def merged_deletions(served) -> list[dict]:
    """The envelopes on main that record deleted files."""
    names = git(served, "ls-tree", "-r", "--name-only", "main", "raw/").split()
    inputs = {name.rsplit(".", 1)[0]: name for name in names if not name.endswith(".json")}
    envelopes = [json.loads(git(served, "show", f"main:{name}")) | {"input": inputs[name.removesuffix(".json")]} for name in names if name.endswith(".json")]
    return [envelope for envelope in envelopes if (envelope.get("origin") or {}).get("deleted")]


def by_path(envelopes) -> dict[str, dict]:
    return {envelope["origin"]["path"]: envelope for envelope in envelopes}


def test_a_run_sends_the_allowlist_in_batches_and_reads_nothing_else(service, tree, watched, capsys):
    before = tree.hashes()
    watched.clear()
    assert vacuum_cli(tree) == 0
    seen = list(watched)
    lines = capsys.readouterr().out.splitlines()
    proposals = stored(service)

    assert lines[0] == "vacuum: 7 files in claude-code: 7 new, 0 changed, 0 unchanged"
    batches = {line.split(":")[0]: line for line in lines if line.startswith("Sent ")}
    assert set(batches) == {"Sent user files", f"Sent project {ALPHA}", "Sent project beta"}
    assert "3 inputs in proposal" in batches["Sent user files"] and "1 input in proposal" in batches["Sent project beta"]
    (rejected,) = [line for line in lines if line.startswith("Rejected ")]
    assert rejected.startswith("Rejected ~/.claude/projects/beta/memory/leak.md: the input looks like it contains a secret (")
    assert "betterleaks.github-pat" in rejected and "line 2" in rejected
    assert lines[-1] == f"Skipped ~/.claude/projects/{ALPHA}/memory/link.md: symbolic link"
    assert len(proposals) == 3
    groups = sorted(sorted(by_path(envelopes)) for envelopes in proposals.values())
    assert groups == sorted([
        [f"~/.claude/projects/{ALPHA}/memory/backup.md", f"~/.claude/projects/{ALPHA}/memory/hosts.md"],
        ["~/.claude/CLAUDE.md", "~/.claude/rules/hosts/debian.md", "~/.claude/rules/style.md"],
        ["~/.claude/projects/beta/memory/ok.md"],
    ])
    envelopes = by_path(envelope for group in proposals.values() for envelope in group)
    hosts = envelopes[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]
    modified = datetime.fromtimestamp(os.stat(tree.root / f"projects/{ALPHA}/memory/hosts.md").st_mtime).astimezone().replace(microsecond=0)
    assert hosts["origin"] == {
        "tool": "claude-code",
        "source": "auto-memory",
        "path": f"~/.claude/projects/{ALPHA}/memory/hosts.md",
        "project": ALPHA,
        "memory": {"name": "hosts", "description": "Build hosts", "type": "project"},
        "modified_at": modified.isoformat(),
        "previous": None,
    }
    assert (hosts["channel"], hosts["trust"], hosts["client"]) == ("vacuum", "imported", vacuum.CLIENT)
    assert envelopes[f"~/.claude/projects/{ALPHA}/memory/backup.md"]["origin"]["memory"] == {"name": "backup", "type": "reference"}
    claude = envelopes["~/.claude/CLAUDE.md"]["origin"]
    assert (claude["source"], claude["project"], claude["memory"]) == ("user-instructions", None, None)
    assert envelopes["~/.claude/rules/style.md"]["origin"]["source"] == "user-rules"
    for path, envelope in envelopes.items():
        relative = path.removeprefix("~/.claude/")
        assert git(service, "show", f"knowr/p/{_proposal(proposals, path)}:{envelope['input']}") == tree.files[relative]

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


def _proposal(proposals: dict[str, list[dict]], path: str) -> str:
    return next(proposal for proposal, envelopes in proposals.items() if path in by_path(envelopes))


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
    second = [envelope for group in stored(service).values() for envelope in group if envelope["input"] not in {e["input"] for e in first.values()}]
    changed = by_path(envelope for envelope in second if not envelope["origin"].get("deleted"))
    assert sorted(changed) == [f"~/.claude/projects/{ALPHA}/memory/hosts.md", "~/.claude/projects/beta/memory/new.md"]
    assert changed[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]["origin"]["previous"] is None
    waiting = {envelope["input"] for group in stored(service).values() for envelope in group}
    assert first[f"~/.claude/projects/{ALPHA}/memory/hosts.md"]["input"] not in waiting and first[OK]["input"] not in waiting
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
    (record,) = merged_deletions(service)
    expected = {"tool": "claude-code", "source": "auto-memory", "path": OK, "project": "beta", "deleted": True, "previous": None}
    assert {key: record["origin"].get(key) for key in expected} == expected
    assert record["media_type"] == "text/plain"
    assert "8443" not in asked("beta API port") and "8443" not in asked() and "No longer at its source" not in asked("source beta")
    assert vacuum_cli(tree) == 0
    third = capsys.readouterr().out.splitlines()
    assert not any("deleted" in line for line in third), third
    _write(tree.root / "projects/beta/memory/ok.md", "The beta API listens on port 8443 again.\n")
    assert vacuum_cli(tree) == 0
    assert capsys.readouterr().out.splitlines()[0] == "vacuum: 7 files in claude-code: 2 new, 0 changed, 5 unchanged"
    later = [envelope for group in stored(service).values() for envelope in group if envelope["origin"]["path"] == OK]
    (back,) = [envelope for envelope in later if envelope["input"] not in (first["input"], record["input"])]
    assert back["origin"]["previous"] is None and record["input"] not in {envelope["input"] for envelope in later}
    assert "8443 again" in asked("beta API port")
    (tree.root / "projects/beta/memory/ok.md").unlink()
    assert vacuum_cli(tree) == 0
    assert capsys.readouterr().out.splitlines()[-1] == f"Recorded as deleted: {OK}"
    assert "8443" not in asked("beta API port")


def test_a_deletion_record_names_the_last_version():
    when = datetime(2026, 12, 13, 8, 54, 9).astimezone()
    origin = {"tool": "claude-code", "source": "auto-memory", "path": OK, "project": "beta", "input": "raw/a.md", "status": "pending"}
    record = vacuum.deletion(origin, when)
    assert record == {
        "input": f"No longer at its source: {OK}\nLast version: raw/a.md\nNoticed: {when.isoformat()}\n",
        "media_type": "text/plain",
        "origin": {"tool": "claude-code", "source": "auto-memory", "path": OK, "deleted": True, "project": "beta"},
    }
    assert vacuum.deletion(origin | {"input": "raw/b.md"}, when)["input"] != record["input"]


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
            self.sent.append([item["origin"]["path"].rsplit("/", 1)[1] for item in body["inputs"]])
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
    source = vacuum.preset_source("claude-code", tree.root, None)
    client = client or Recorder()
    code = vacuum.watch(client, "me", [source], out, interval=60, settle=300, clock=clock.time, sleep=clock.sleep, cycles=cycles, **options)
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
    proposals = stored(service)
    texts = sorted(git(service, "show", f"knowr/p/{proposal}:{e['input']}") for proposal, group in proposals.items() for e in group if e["origin"]["path"].endswith("hosts.md"))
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
    texts = [git(service, "show", f"knowr/p/{p}:{e['input']}") for p, group in stored(service).items() for e in group if e["origin"]["path"].endswith("hosts.md")]
    assert "Edit two.\n" in texts and "Edit one.\n" not in texts


def test_watching_starts_from_what_knowr_already_has(service, tree, capsys):
    """Only the rejected file goes again, since knowr keeps no record of a rejection."""
    vacuum_cli(tree)
    code, client, _ = watch(service, tree, lambda cycle, now: None, cycles=7)
    assert client.sent == [["leak.md"]]


def test_watching_tries_again_when_knowr_is_unreachable(service, tree):
    client = Recorder()
    client.fail = 1
    code, client, out = watch(service, tree, lambda cycle, now: None, cycles=8, client=client)
    assert client.sent == [["CLAUDE.md", "debian.md", "style.md"], ["backup.md", "hosts.md"], ["leak.md", "ok.md"]]
    assert any(line.startswith("couldn't send 7 files, will try again") for line in out.lines)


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


def test_watching_stops_when_a_file_mounted_alone_goes_stale(service, tree):
    code, _, out = watch(service, tree, lambda cycle, now: cycle == 2 and (tree.root / "CLAUDE.md").unlink(), cycles=10)
    assert code == vacuum.STALE_EXIT
    assert out.lines[-1] == "CLAUDE.md was replaced or removed; stopping so Docker mounts it again"


def test_watching_stops_after_the_check_in_progress_when_asked(service, tree):
    stop = threading.Event()
    clock = Clock(lambda cycle, now: cycle == 3 and stop.set())
    code = vacuum.watch(Recorder(), "me", [vacuum.preset_source("claude-code", tree.root, None)], Output(), clock=clock.time, sleep=clock.sleep, cycles=50, stop=stop)
    assert code == 0 and clock.cycle == 3


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT], ids=["SIGTERM", "SIGINT"])
def test_a_stop_signal_sets_the_watchers_stop_event(number):
    previous = {each: signal.getsignal(each) for each in (signal.SIGTERM, signal.SIGINT)}
    try:
        stop = vacuum.stop_on_signals()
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
    source = vacuum.Source("t", tmp_path, "~/t")
    target = tmp_path / "target.md"
    target.write_text("text\n")
    (tmp_path / "link.md").symlink_to(target)
    os.mkfifo(tmp_path / "pipe.md")
    (tmp_path / "big.md").write_text("x" * (vacuum.MAX_BYTES + 1))
    (tmp_path / "binary.md").write_bytes(b"\x80\x81\n")
    (tmp_path / "empty.md").write_text(" \n")

    def read(name):
        return vacuum.read(vacuum.Candidate(source, name, "t", "t"))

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


# Sources files

SOURCES = """\
version: 0
space: notes
sources:
  - name: claude
    preset: claude-code
  - name: notes
    path: ~/notes
    include: ["**/*.md"]
    exclude: ["drafts/**"]
    kind: knowledge
watch: {interval: 90s, settle: 2m}
"""


def test_a_sources_file_lists_its_sources_and_mounts(tmp_path):
    loaded = vacuum.parse_sources(SOURCES, tmp_path)
    assert (loaded.space, loaded.interval, loaded.settle) == ("notes", 90, 120)
    claude, notes = loaded.sources
    assert (claude.root, claude.display, claude.tool) == (tmp_path / "claude", "~/.claude", "claude-code")
    assert (notes.display, notes.tool, notes.include, notes.exclude, notes.kind) == ("~/notes", "files", ("**/*.md",), ("drafts/**",), "knowledge")
    assert vacuum.mounts(loaded) == "claude\tclaude-code\t~/.claude\t\nnotes\t-\t~/notes\t\n"


def test_a_preset_source_leaves_out_what_it_excludes(tree, tmp_path):
    excludes = ["projects/beta/**", f"projects/{ALPHA}/memory/backup.md", "rules/**/*.md", "projects/x*/**", "CLAUDE.md"]
    loaded = vacuum.parse_sources(f"version: 0\nsources:\n  - name: claude\n    preset: claude-code\n    exclude: {json.dumps(excludes)}\n", tmp_path)
    assert vacuum.mounts(loaded) == "claude\tclaude-code\t~/.claude\tprojects/beta\n"
    source = vacuum.Source("claude", tree.root, "~/.claude", "claude-code", (), tuple(excludes))
    assert [candidate.relative for candidate in vacuum.candidates(source)] == [f"projects/{ALPHA}/memory/hosts.md", f"projects/{ALPHA}/memory/link.md"]
    whole = vacuum.Source("claude", tree.root, "~/.claude", "claude-code", (), ("projects/**", "rules/**"))
    assert vacuum.unmounted(whole) == ["projects", "rules"]
    assert [candidate.relative for candidate in vacuum.candidates(whole)] == ["CLAUDE.md"]
    assert vacuum.unmounted(vacuum.Source("notes", tmp_path, "~/notes", None, ("*.md",), ("drafts/**",))) == []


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
    source = vacuum.Source("claude-code", tmp_path / "claude", "~/.claude", "claude-code")
    assert [candidate.relative for candidate in vacuum.candidates(source) if not candidate.skip] == [
        "projects/p/memory/a.md",
        "projects/p/memory/finance/MEMORY.md",
        "projects/p/memory/finance/b.md",
    ]
    assert vacuum.run(Client(), "me", [source], sys.stdout, dry_run=True) == 0
    out = capsys.readouterr().out
    assert "~/.claude/projects/p/memory/a.md (new" in out
    assert "~/.claude/projects/p/memory/finance/b.md (new" in out
    assert "Skipped ~/.claude/projects/p/memory/link.md: symbolic link" in out
    assert "Skipped ~/.claude/projects/p/memory/finance/deep-link.md: symbolic link" in out
    assert "Skipped ~/.claude/projects/p/memory/linked: symbolic link" in out
    assert "notes.txt" not in out and "c.md" not in out


def test_a_source_without_a_preset_matches_its_globs(service, tmp_path, capsys):
    root = tmp_path / "notes"
    for name in ("top.md", "deep/a/b.md", "drafts/wip.md", "image.png", "deep/c.txt"):
        _write(root / name, f"Note {name}.\n")
    source = vacuum.Source("notes", root, "~/notes", None, ("**/*.md", "**/*.txt"), ("drafts/**",), "knowledge")
    assert [candidate.relative for candidate in vacuum.candidates(source)] == ["deep/a/b.md", "deep/c.txt", "top.md"]
    assert vacuum.run(Client(), "me", [source], sys.stdout) == 0
    assert "Sent notes: 3 inputs in proposal" in capsys.readouterr().out
    envelopes = by_path(next(iter(stored(service).values())))
    assert envelopes["~/notes/deep/c.txt"]["media_type"] == "text/plain"
    assert envelopes["~/notes/top.md"]["origin"] == {
        "tool": "files",
        "source": "notes",
        "path": "~/notes/top.md",
        "project": None,
        "memory": None,
        "modified_at": envelopes["~/notes/top.md"]["origin"]["modified_at"],
        "kind": "knowledge",
        "previous": None,
    }


@pytest.mark.parametrize(
    "text, error",
    [
        ("version: 0\nsources: []\n", "sources"),
        ("version: 0\nsources:\n  - name: a\n    path: ~/a\n", "source 'a' needs include, or a preset"),
        ("version: 0\nsources:\n  - name: a\n    include: ['*.md']\n", "source 'a' needs a path"),
        ("version: 0\nsources:\n  - {name: a, preset: claude-code}\n  - {name: a, preset: claude-code}\n", "two sources are named 'a'"),
        ("version: 0\nsources:\n  - {name: a, path: ~/a, include: ['../*.md']}\n", "include"),
        ("version: 0\nsources:\n  - {name: a, path: relative, include: ['*.md']}\n", "path"),
        ("version: 0\nsources:\n  - {name: a, preset: other}\n", "preset"),
        ("version: 0\nsources:\n  - {name: A, preset: claude-code}\n", "name"),
        ("version: 0\nsources:\n  - {name: a, preset: claude-code, extra: 1}\n", "extra"),
        ("version: 0\nsources:\n  - {name: a, preset: claude-code, include: ['*.md']}\n", "source 'a' has a preset, which decides what to read; use exclude"),
        ("version: 0\nsources:\n  - {name: a, preset: claude-code}\nwatch: {interval: soon}\n", "interval"),
    ],
)
def test_sources_file_mistakes(text, error):
    with pytest.raises((vacuum.VacuumError, vacuum.files.FileError), match=error):
        vacuum.parse_sources(text)


@pytest.mark.parametrize("text, seconds", [("90", 90), ("90s", 90), ("1.5m", 90), ("2h", 7200)])
def test_durations(text, seconds):
    assert vacuum.duration(text) == seconds


def test_the_cli_reads_a_sources_file(service, tree, tmp_path, monkeypatch, capsys):
    path = tmp_path / "vacuum.yaml"
    path.write_text("version: 0\nsources:\n  - name: claude-code\n    preset: claude-code\n    path: /home/pat/.claude\n")
    monkeypatch.setattr(sys, "stdin", io.StringIO(path.read_text()))
    assert main(["vacuum", "--sources", "-", "--mounts"]) == 0
    assert capsys.readouterr().out == "claude-code\tclaude-code\t/home/pat/.claude\t\n"
    assert main(["vacuum", "--sources", str(path), "--root", str(tree.mounts), "--dry-run"]) == 0
    assert "/home/pat/.claude/CLAUDE.md (new, 29 bytes)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args, error",
    [
        (["vacuum"], "give a preset or --sources"),
        (["vacuum", "claude-code", "--sources", "x.yaml"], "give a preset or --sources"),
        (["vacuum", "claude-code", "--interval", "5s"], "--interval and --settle go with --watch"),
        (["vacuum", "claude-code", "--mounts"], "--mounts goes with --sources"),
        (["vacuum", "claude-code", "--watch", "--interval", "0"], "the interval must be more than 0"),
        (["vacuum", "claude-code", "--watch", "--settle", "soon"], "isn't a duration"),
        (["vacuum", "claude-code", "--root", "/nonexistent"], "nothing is mounted at /nonexistent/claude-code"),
        (["vacuum", "--sources", "/nonexistent/vacuum.yaml"], "vacuum.yaml"),
    ],
)
def test_vacuum_command_mistakes(args, error, capsys):
    assert main(args) == 1
    assert error in capsys.readouterr().err


# Remote


def test_the_vacuum_pushes_over_http_with_a_token(service, tree, tmp_path, monkeypatch, capsys):
    created = service.cli("token", "create", "laptop", "--scope", "write")
    token_file = tmp_path / "token"
    token_file.write_text(created.stdout)
    token_file.chmod(0o600)
    monkeypatch.setenv("KNOWR_URL", f"http://127.0.0.1:{service.port}")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(token_file))
    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "no-socket"))
    assert vacuum_cli(tree) == 0
    envelopes = [envelope for group in stored(service).values() for envelope in group]
    assert len(envelopes) == 6
    assert {(e["token"], e["channel"], e["client"]) for e in envelopes} == {("laptop", "vacuum", vacuum.CLIENT)}
    assert created.stdout.strip() not in capsys.readouterr().out + service.logged()


def test_a_read_token_cant_push(service, tree, tmp_path, monkeypatch, capsys):
    token_file = tmp_path / "token"
    token_file.write_text(service.cli("token", "create", "reader", "--scope", "read").stdout)
    monkeypatch.setenv("KNOWR_URL", f"http://localhost:{service.port}/")
    monkeypatch.setenv("KNOWR_TOKEN_FILE", str(token_file))
    assert vacuum_cli(tree) == 1
    assert capsys.readouterr().err == "knowr: this token can only read space me\n"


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
    assert type(from_env()) is Client
