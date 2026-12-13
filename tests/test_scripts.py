"""The host scripts, run with sh against a fake docker and a fake ~/.claude."""

import os
import shlex
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DECOYS = ["settings.json", ".credentials.json", "skills", "plugins", ".jsonl", "outside"]


@pytest.fixture
def docker(tmp_path, monkeypatch):
    """A fake docker on PATH that records each call's arguments."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_dir / "docker"
    fake.write_text(f"#!/bin/sh\nprintf '%s\\037' \"$@\" >> '{log}'\nprintf '\\n' >> '{log}'\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def calls():
        if not log.exists():
            return []
        return [line.split("\x1f")[:-1] for line in log.read_text().splitlines()]

    return calls


@pytest.fixture
def claude(tmp_path):
    """A fake ~/.claude: memories to read, and decoys that must never be mounted."""
    root = tmp_path / "claude"
    files = {
        "CLAUDE.md": "# Preferences\n",
        "rules/style.md": "Use Oxford commas.\n",
        "projects/alpha/memory/MEMORY.md": "- [Hosts](hosts.md)\n",
        "projects/alpha/memory/hosts.md": "The build box is an arm64 machine.\n",
        "projects/alpha/session.jsonl": "{}\n",
        "projects/beta/memory/notes.md": "Backups run nightly.\n",
        "projects/gamma/session.jsonl": "{}\n",
        "projects/we,ird/memory/x.md": "A path Docker can't mount.\n",
        "settings.json": "{}\n",
        ".credentials.json": '{"token": "not-a-real-token"}\n',
        "skills/demo/SKILL.md": "a skill\n",
        "plugins/demo.json": "{}\n",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    outside = tmp_path / "outside"
    (outside / "memory").mkdir(parents=True)
    (outside / "memory" / "private.md").write_text("Not for knowr.\n")
    (root / "projects" / "delta").mkdir()
    (root / "projects" / "delta" / "memory").symlink_to(outside / "memory")
    (root / "projects" / "linked").symlink_to(outside)
    return root


def run(script, *args, **kwargs):
    return subprocess.run(["sh", str(SCRIPTS / script), *args], capture_output=True, text=True, **kwargs)


def parse_command(text):
    return shlex.split(text.replace("\\\n", " "))


def mounts(args):
    return [args[i + 1] for i, arg in enumerate(args) if arg == "--mount"]


def test_knowr_runs_the_cli_in_the_container(docker):
    result = run("knowr", "ask", "ssh key exchange", stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stderr
    assert docker() == [["exec", "-i", "knowr", "knowr", "ask", "ssh key exchange"]]


def test_knowr_container_name_can_change(docker, monkeypatch):
    monkeypatch.setenv("KNOWR_CONTAINER", "knowr-test")
    run("knowr", "--version", stdin=subprocess.DEVNULL)
    assert docker() == [["exec", "-i", "knowr-test", "knowr", "--version"]]


def test_vacuum_mounts_only_the_allowlist_read_only(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    assert result.returncode == 0, result.stderr
    args = parse_command(result.stdout)
    assert args[:3] == ["docker", "run", "--rm"]
    assert "-v" not in args and "--volume" not in args
    root = claude.resolve()
    expected = {
        f"{root}/CLAUDE.md": "/sources/claude-code/CLAUDE.md",
        f"{root}/rules": "/sources/claude-code/rules",
        f"{root}/projects/alpha/memory": "/sources/claude-code/projects/alpha/memory",
        f"{root}/projects/beta/memory": "/sources/claude-code/projects/beta/memory",
    }
    found = {}
    for spec in mounts(args):
        fields = dict(field.partition("=")[::2] for field in spec.split(","))
        assert fields["type"] == "bind"
        assert "readonly" in spec.split(",")
        found[fields["src"]] = fields["dst"]
    assert found == expected


def test_vacuum_never_mentions_a_decoy(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    for decoy in DECOYS:
        assert decoy not in result.stdout


def test_vacuum_reports_what_it_skips(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    assert "projects/delta/memory (symbolic link)" in result.stderr
    assert "projects/linked/memory (symbolic link)" in result.stderr
    assert "we,ird" in result.stderr


def test_vacuum_is_isolated(claude):
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert args[args.index("--network") + 1] == "none"
    assert args[args.index("--cap-drop") + 1] == "ALL"
    assert args[args.index("--volumes-from") + 1] == "knowr:ro"
    assert "--read-only" in args
    assert args[-4:] == ["knowr:0", "knowr", "vacuum", "claude-code"]


def test_vacuum_mounts_only_what_exists(tmp_path):
    root = tmp_path / "claude"
    (root / "projects" / "alpha" / "memory").mkdir(parents=True)
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(root), "--print").stdout)
    assert [spec.split(",")[1] for spec in mounts(args)] == [f"src={root.resolve()}/projects/alpha/memory"]


def test_vacuum_with_nothing_to_read(tmp_path):
    result = run("knowr-vacuum", "claude-code", "--path", str(tmp_path), "--print")
    assert result.returncode == 1
    assert "found nothing to read" in result.stderr


def test_vacuum_watch_replaces_a_running_watcher(claude, docker):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--watch")
    assert result.returncode == 0, result.stderr
    removal, started = docker()
    assert removal == ["rm", "-f", "knowr-vacuum"]
    assert started[:6] == ["run", "-d", "--name", "knowr-vacuum", "--restart", "unless-stopped"]
    assert "--rm" not in started
    assert started[-1] == "--watch"
    assert "docker run -d --name knowr-vacuum" in result.stderr


def test_vacuum_dry_run(claude, docker):
    assert run("knowr-vacuum", "claude-code", "--path", str(claude), "--dry-run").returncode == 0
    (started,) = docker()
    assert started[-2:] == ["claude-code", "--dry-run"]


@pytest.mark.parametrize(
    "args",
    [[], ["--print"], ["claude-code", "--sources", "vacuum.yaml"], ["claude-code", "--path"]],
)
def test_vacuum_usage_errors(args):
    result = run("knowr-vacuum", *args)
    assert result.returncode == 2
    assert "Usage: knowr-vacuum" in result.stderr


def test_vacuum_rejects_dry_run_with_watch(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--dry-run", "--watch")
    assert result.returncode == 1
    assert "can't be combined" in result.stderr
