"""The host scripts, run with sh against a fake docker and a fake ~/.claude."""

import json
import os
import shlex
import subprocess
from pathlib import Path

import pytest

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
DECOYS = ["settings.json", ".credentials.json", "skills", "plugins", ".jsonl", "outside"]


@pytest.fixture(autouse=True)
def docker(tmp_path, monkeypatch):
    """A fake docker on PATH that records each call's arguments, with knowr's socket on a named volume and its image named knowr."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "docker.log"
    fake = bin_dir / "docker"
    fake.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\037' \"$@\" >> '{log}'\n"
        f"printf '\\n' >> '{log}'\n"
        'if [ "$1" = inspect ] && [ "$3" = "{{.Image}}" ]; then [ "${FAKE_IMAGE_STATUS:-0}" != 0 ] || printf "%s\\n" "${FAKE_IMAGE-knowr}"; exit "${FAKE_IMAGE_STATUS:-0}"; fi\n'
        'if [ "$1" = inspect ]; then printf "%b\\n" "${FAKE_INSPECT-volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data}"; exit "${FAKE_INSPECT_STATUS:-0}"; fi\n'
        'for arg do [ "$arg" != --mounts ] || { [ -z "${FAKE_MOUNTS:-}" ] || cat "$FAKE_MOUNTS"; exit "${FAKE_STATUS:-0}"; }; done\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

    def calls():
        if not log.exists():
            return []
        return [line.split("\x1f")[:-1] for line in log.read_text().splitlines()]

    return calls


@pytest.fixture
def claude(tmp_path, monkeypatch):
    """A fake ~/.claude in a fake home folder: memories to read, and decoys that must never be mounted."""
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / ".claude"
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


def test_knowr_runs_the_cli_in_the_container(docker, monkeypatch):
    monkeypatch.setenv("KNOWR_REVIEWER", "Pat Example")
    result = run("knowr", "ask", "ssh key exchange", stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stderr
    assert docker() == [["exec", "-i", "--env", "KNOWR_REVIEWER=Pat Example", "knowr", "knowr", "ask", "ssh key exchange"]]


def test_knowr_container_name_can_change_and_the_reviewer_comes_from_git(docker, monkeypatch, tmp_path):
    monkeypatch.setenv("KNOWR_CONTAINER", "knowr-test")
    monkeypatch.delenv("KNOWR_REVIEWER", raising=False)
    config = tmp_path / "gitconfig"
    config.write_text("[user]\n\tname = Judy Example\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    run("knowr", "--version", stdin=subprocess.DEVNULL, cwd=tmp_path)
    config.write_text("")
    run("knowr", "--version", stdin=subprocess.DEVNULL, cwd=tmp_path)
    assert docker() == [
        ["exec", "-i", "--env", "KNOWR_REVIEWER=Judy Example", "knowr-test", "knowr", "--version"],
        ["exec", "-i", "--env", "KNOWR_REVIEWER=", "knowr-test", "knowr", "--version"],
    ]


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
        assert "readonly" in spec.split(",")
        found[fields.get("src", fields["type"])] = fields["dst"]
    assert found == expected | {"knowr-run": "/run/knowr", "tmpfs": "/var/cache/knowr"}
    assert mounts(args).count("type=tmpfs,dst=/data,readonly") == 1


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
    assert "--volumes-from" not in args
    assert "type=volume,src=knowr-run,dst=/run/knowr,readonly" in mounts(args)
    assert "--read-only" in args
    assert args[-4:] == ["knowr", "knowr", "vacuum", "claude-code"]


def test_the_claude_code_hooks_file_runs_the_hook_and_never_blocks():
    settings = json.loads((SCRIPTS / "claude-code-hooks.json").read_text())
    assert set(settings) == {"hooks"} and set(settings["hooks"]) == {"SessionStart", "UserPromptSubmit"}
    assert settings["hooks"]["SessionStart"][0]["matcher"] == "startup|clear|compact"
    assert "matcher" not in settings["hooks"]["UserPromptSubmit"][0]
    for groups in settings["hooks"].values():
        (hook,) = groups[0]["hooks"]
        assert hook == {"type": "command", "command": "docker exec -i knowr knowr hook claude-code 2>/dev/null || true", "timeout": 10}


def test_the_claude_code_files_match_the_docs():
    settings = json.loads((SCRIPTS / "claude-code-mcp.json").read_text())
    assert settings == {"mcpServers": {"knowr": {"command": "docker", "args": ["exec", "-i", "knowr", "knowr", "mcp"]}}}
    readme = (SCRIPTS.parent / "README.md").read_text()
    assert "claude mcp add --scope user knowr -- docker exec -i knowr knowr mcp" in readme
    hooks = (SCRIPTS.parent / "docs" / "claude-code-hooks.md").read_text()
    assert "--settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json" in hooks


def test_vacuum_takes_knowrs_time_zone(claude, monkeypatch):
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert not any(arg.startswith("TZ=") for arg in args)
    monkeypatch.setenv("FAKE_INSPECT", "volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data\\0037TZ=Europe/Berlin")
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert args[args.index("TZ=Europe/Berlin") - 1] == "-e"
    assert args.index("TZ=Europe/Berlin") < args.index("knowr")


def test_vacuum_mounts_only_what_exists(tmp_path):
    root = tmp_path / "claude"
    (root / "projects" / "alpha" / "memory").mkdir(parents=True)
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(root), "--print").stdout)
    assert [spec.split(",")[1] for spec in mounts(args) if spec.startswith("type=bind")] == [f"src={root.resolve()}/projects/alpha/memory"]


def test_vacuum_with_nothing_to_read(tmp_path):
    result = run("knowr-vacuum", "claude-code", "--path", str(tmp_path), "--print")
    assert result.returncode == 1
    assert "found nothing to read" in result.stderr


def test_vacuum_watch_replaces_a_running_watcher(claude, docker):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--watch")
    assert result.returncode == 0, result.stderr
    image, inspect, removal, started = docker()
    assert image == ["inspect", "--format", "{{.Image}}", "knowr"]
    assert (inspect[0], inspect[-1]) == ("inspect", "knowr")
    assert removal == ["rm", "-f", "knowr-vacuum"]
    assert started[:6] == ["run", "-d", "--name", "knowr-vacuum", "--restart", "unless-stopped"]
    assert "--rm" not in started
    assert started[-1] == "--watch"
    assert "docker run -d --name knowr-vacuum" in result.stderr


def test_vacuum_dry_run(claude, docker):
    assert run("knowr-vacuum", "claude-code", "--path", str(claude), "--dry-run").returncode == 0
    _, _, started = docker()
    assert started[-2:] == ["claude-code", "--dry-run"]


@pytest.mark.parametrize(
    "args",
    [[], ["--print"], ["claude-code", "claude-code"], ["claude-code", "--path"], ["--sources"], ["claude-code", "--interval"], ["other"]],
)
def test_vacuum_usage_errors(args):
    result = run("knowr-vacuum", *args)
    assert result.returncode == 2
    assert "Usage: knowr-vacuum" in result.stderr


def test_vacuum_rejects_dry_run_with_watch(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--dry-run", "--watch")
    assert result.returncode == 1
    assert "can't be combined" in result.stderr


def test_vacuum_names_a_folder_outside_home_by_its_path(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / "home").mkdir()
    root = tmp_path / "elsewhere"
    (root / "rules").mkdir(parents=True)
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(root), "--print").stdout)
    assert args[-6:] == ["knowr", "knowr", "vacuum", "claude-code", "--host-path", str(root.resolve())]
    monkeypatch.setenv("HOME", str(tmp_path))
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(root), "--print").stdout)
    assert args[-2:] == ["--host-path", "~/elsewhere"]


def test_vacuum_skips_a_linked_claude_md(claude, tmp_path):
    (claude / "CLAUDE.md").unlink()
    (claude / "CLAUDE.md").symlink_to(tmp_path / "outside" / "memory" / "private.md")
    result = run("knowr-vacuum", "claude-code", "--print")
    assert result.returncode == 0, result.stderr
    assert "CLAUDE.md (symbolic link)" in result.stderr
    assert not any("CLAUDE.md" in spec for spec in mounts(parse_command(result.stdout)))


def test_vacuum_passes_its_options_on(claude, docker):
    result = run("knowr-vacuum", "claude-code", "--space", "work", "--watch", "--interval", "30s", "--settle", "2m")
    assert result.returncode == 0, result.stderr
    started = docker()[-1]
    assert started[started.index("knowr") :] == ["knowr", "knowr", "vacuum", "claude-code", "--space", "work", "--watch", "--interval", "30s", "--settle", "2m"]


def sources_setup(tmp_path, claude, text="claude\tclaude-code\t~/.claude\nnotes\t-\t~/notes\n"):
    (tmp_path / "notes").mkdir()
    listing = tmp_path / "listing"
    listing.write_text(text)
    sources = tmp_path / "vacuum.yaml"
    sources.write_text("version: 0\n")
    return sources, listing


def test_vacuum_mounts_what_a_sources_file_lists(claude, docker, tmp_path, monkeypatch):
    sources, listing = sources_setup(tmp_path, claude)
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    result = run("knowr-vacuum", "--sources", str(sources), "--dry-run")
    assert result.returncode == 0, result.stderr
    _, query, _, started = docker()
    assert query == ["run", "--rm", "-i", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "knowr", "knowr", "vacuum", "--sources", "-", "--mounts"]
    home = tmp_path.resolve()
    found = {}
    for spec in mounts(started):
        fields = dict(field.partition("=")[::2] for field in spec.split(","))
        assert "readonly" in spec.split(",")
        if fields["type"] == "bind":
            found[fields["src"]] = fields["dst"]
    assert found == {
        f"{home}/.claude/CLAUDE.md": "/sources/claude/CLAUDE.md",
        f"{home}/.claude/rules": "/sources/claude/rules",
        f"{home}/.claude/projects/alpha/memory": "/sources/claude/projects/alpha/memory",
        f"{home}/.claude/projects/beta/memory": "/sources/claude/projects/beta/memory",
        f"{home}/notes": "/sources/notes",
        f"{home}/vacuum.yaml": "/etc/knowr/vacuum.yaml",
    }
    assert started[started.index("knowr") :] == ["knowr", "knowr", "vacuum", "--sources", "/etc/knowr/vacuum.yaml", "--dry-run"]
    assert started[started.index("--network") + 1] == "none"


def test_vacuum_never_mounts_an_excluded_folder(claude, docker, tmp_path, monkeypatch):
    excluded = "\x1f".join(["projects/beta", "rules", "projects/alph"])
    sources, listing = sources_setup(tmp_path, claude, f"claude\tclaude-code\t~/.claude\t{excluded}\nnotes\t-\t~/notes\t\n")
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    result = run("knowr-vacuum", "--sources", str(sources), "--dry-run")
    assert result.returncode == 0, result.stderr
    home = tmp_path.resolve()
    sources_mounted = sorted(
        dict(field.partition("=")[::2] for field in spec.split(","))["src"] for spec in mounts(docker()[-1]) if spec.startswith("type=bind")
    )
    assert sources_mounted == [f"{home}/.claude/CLAUDE.md", f"{home}/.claude/projects/alpha/memory", f"{home}/notes", f"{home}/vacuum.yaml"]


@pytest.mark.parametrize(
    "listing, status, error",
    [
        ("notes\t-\t~/missing\n", 0, "source notes: "),
        ("", 1, "can't use "),
    ],
)
def test_vacuum_refuses_a_sources_file_it_cant_use(claude, docker, tmp_path, monkeypatch, listing, status, error):
    sources, listed = sources_setup(tmp_path, claude, listing)
    monkeypatch.setenv("FAKE_MOUNTS", str(listed))
    monkeypatch.setenv("FAKE_STATUS", str(status))
    result = run("knowr-vacuum", "--sources", str(sources))
    assert result.returncode == 1
    assert error in result.stderr
    assert [call[0] for call in docker()] == ["inspect", "run"]


def test_vacuum_pushes_to_a_remote_service_with_a_token_file(claude, tmp_path):
    token = tmp_path / "token"
    token.write_text("not read by the script\n")
    args = parse_command(run("knowr-vacuum", "claude-code", "--remote", "https://knowr.example", "--token-file", str(token), "--print").stdout)
    assert "--network" not in args and "--volumes-from" not in args
    assert not any("/run/knowr" in spec for spec in mounts(args))
    assert {"type=tmpfs,dst=/data,readonly", "type=tmpfs,dst=/var/cache/knowr,readonly"} <= set(mounts(args))
    assert args[args.index("-e") : args.index("-e") + 4] == ["-e", "KNOWR_URL=https://knowr.example", "-e", "KNOWR_TOKEN_FILE=/run/secrets/knowr-token"]
    assert f"type=bind,src={token.resolve()},dst=/run/secrets/knowr-token,readonly" in mounts(args)
    assert "not read by the script" not in " ".join(args)


@pytest.mark.parametrize(
    "args, error",
    [
        (["claude-code", "--sources", "vacuum.yaml"], "give claude-code or --sources, not both"),
        (["--sources", "vacuum.yaml", "--path", "."], "--path goes with claude-code"),
        (["claude-code", "--interval", "30s"], "--interval and --settle go with --watch"),
        (["claude-code", "--watch", "--interval", "soon"], "--interval needs a time such as 60s"),
        (["claude-code", "--watch", "--interval", "0s"], "--interval must be more than 0"),
        (["claude-code", "--remote", "https://knowr.example"], "--remote needs --token-file"),
        (["claude-code", "--token-file", "token"], "--token-file goes with --remote"),
        (["claude-code", "--remote", "http://knowr.example", "--token-file", "token"], "--remote needs an https:// URL"),
        (["--sources", "missing.yaml"], "missing.yaml isn't a file"),
    ],
)
def test_vacuum_option_mistakes(claude, args, error):
    result = run("knowr-vacuum", *args)
    assert result.returncode == 1
    assert error in result.stderr


def test_vacuum_mounts_a_bind_mounted_socket_folder_read_only(claude, monkeypatch, tmp_path):
    monkeypatch.setenv("FAKE_INSPECT", f"bind\\0037\\0037{tmp_path}/run")
    args = parse_command(run("knowr-vacuum", "claude-code", "--print").stdout)
    assert f"type=bind,src={tmp_path}/run,dst=/run/knowr,readonly" in mounts(args)


@pytest.mark.parametrize(
    "inspect, status, error",
    [
        ("", "0", "the container knowr has no volume at /run/knowr"),
        ("", "1", "can't find the container knowr; is knowr running?"),
    ],
)
def test_vacuum_needs_the_socket_folder(claude, monkeypatch, inspect, status, error):
    monkeypatch.setenv("FAKE_INSPECT", inspect)
    monkeypatch.setenv("FAKE_INSPECT_STATUS", status)
    result = run("knowr-vacuum", "claude-code")
    assert result.returncode == 1
    assert error in result.stderr


def test_vacuum_covers_every_volume_the_image_declares(claude):
    dockerfile = (SCRIPTS.parent / "Dockerfile").read_text()
    (line,) = [line for line in dockerfile.splitlines() if line.startswith("VOLUME ")]
    declared = set(json.loads(line.removeprefix("VOLUME ")))
    args = parse_command(run("knowr-vacuum", "claude-code", "--print").stdout)
    covered = {dict(field.partition("=")[::2] for field in spec.split(","))["dst"] for spec in mounts(args) if not spec.startswith("type=bind")}
    assert covered == declared


@pytest.fixture
def store(tmp_path, monkeypatch):
    """knowr's data folder with models.yaml and a key file, bound at /data in the fake knowr container."""
    data = tmp_path / "store"
    data.mkdir()
    (data / "models.yaml").write_text("version: 0\n")
    (data / "runner.key").write_text("not-a-real-key\n")
    needed = tmp_path / "needed.txt"
    needed.write_text("models.yaml\nrunner.key\n")
    monkeypatch.setenv("FAKE_MOUNTS", str(needed))
    socket = "volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data"
    monkeypatch.setenv("FAKE_INSPECT", f"{socket}\\0037TZ=America/Los_Angeles\\0037bind\\0037{data}")
    return data


def test_digest_watcher_is_isolated_and_sees_only_what_it_needs(store, docker):
    result = run("knowr-digest", "qwen", "--print")
    assert result.returncode == 0, result.stderr
    args = parse_command(result.stdout)
    assert args[:7] == ["docker", "run", "-d", "--name", "knowr-digest", "--restart", "unless-stopped"]
    for option in (["--read-only"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"], ["-e", "TZ=America/Los_Angeles"]):
        assert any(args[i : i + len(option)] == option for i in range(len(args))), option
    assert "--add-host=host.docker.internal:host-gateway" in args and "--network" not in args
    assert mounts(args) == [
        "type=volume,src=knowr-run,dst=/run/knowr,readonly",
        "type=tmpfs,dst=/data,tmpfs-mode=0755",
        f"type=bind,src={store}/models.yaml,dst=/data/models.yaml,readonly",
        f"type=bind,src={store}/runner.key,dst=/data/runner.key,readonly",
        f"type=bind,src={store}/failed-digests,dst=/data/failed-digests",
        "type=tmpfs,dst=/var/cache/knowr,readonly",
    ]
    assert args[-8:] == ["knowr", "knowr", "digest", "--model", "qwen", "--watch", "--keep-failed", "/data/failed-digests"]
    assert not (store / "failed-digests").exists()
    listing = docker()[2]
    assert listing[:2] == ["run", "--rm"] and "--network" in listing and listing[listing.index("--network") + 1] == "none"
    assert f"type=bind,src={store}/models.yaml,dst=/data/models.yaml,readonly" in listing and listing[-4:] == ["digest", "--model", "qwen", "--mounts"]
    assert "not-a-real-key" not in result.stdout + result.stderr


@pytest.mark.parametrize(
    ("env", "image"),
    [
        ({"FAKE_IMAGE": "sha256:0123abcd"}, "sha256:0123abcd"),
        ({"FAKE_IMAGE": "sha256:0123abcd", "KNOWR_IMAGE": "knowr:dev"}, "knowr:dev"),
        ({"FAKE_IMAGE_STATUS": "1"}, "viyh/knowr"),
    ],
)
def test_watchers_run_the_image_the_knowr_container_runs(claude, store, monkeypatch, env, image):
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    result = run("knowr-digest", "qwen", "--print")
    assert result.returncode == 0, result.stderr
    assert parse_command(result.stdout)[-8] == image
    monkeypatch.delenv("FAKE_INSPECT")
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    assert parse_command(result.stdout)[-4:] == [image, "knowr", "vacuum", "claude-code"], result.stderr


def test_digest_watcher_replaces_a_running_one_and_passes_its_options_on(store, docker):
    result = run("knowr-digest", "claude", "--space", "work", "--interval", "2m")
    assert result.returncode == 0, result.stderr
    *_, removal, started = docker()
    assert removal == ["rm", "-f", "knowr-digest"]
    assert started[-8:] == ["claude", "--watch", "--keep-failed", "/data/failed-digests", "--space", "work", "--interval", "2m"] and started[:2] == ["run", "-d"]
    assert (store / "failed-digests").stat().st_mode & 0o777 == 0o700
    assert "docker run -d --name knowr-digest" in result.stderr


def test_digest_watcher_refuses_what_it_shouldnt_mount(store, tmp_path, monkeypatch):
    needed = tmp_path / "needed.txt"
    for listed, error in (
        ("models.yaml\n../secrets\n", "the image named a file outside the data folder: ../secrets"),
        ("models.yaml\n/etc/passwd\n", "the image named a file outside the data folder: /etc/passwd"),
        ("models.yaml\nmissing.key\n", "missing.key isn't a file"),
    ):
        needed.write_text(listed)
        result = run("knowr-digest", "qwen", "--print")
        assert result.returncode == 1 and error in result.stderr, (listed, result.stderr)
    (store / "linked.key").symlink_to(store / "runner.key")
    needed.write_text("models.yaml\nlinked.key\n")
    assert "linked.key isn't a file" in run("knowr-digest", "qwen", "--print").stderr
    needed.write_text("models.yaml\n")
    (store / "failed-digests").symlink_to(store)
    assert "failed-digests is a link" in run("knowr-digest", "qwen", "--print").stderr
    monkeypatch.setenv("FAKE_STATUS", "1")
    assert run("knowr-digest", "qwen", "--print").returncode == 1


def test_digest_watcher_needs_knowrs_data_in_a_host_folder(store, monkeypatch):
    socket = "volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data"
    monkeypatch.setenv("FAKE_INSPECT", f"{socket}\\0037\\0037volume\\0037/var/lib/docker/volumes/knowr-data/_data")
    assert "needs knowr's data folder on this computer, for models.yaml: start knowr with -v ~/knowr:/data" in run("knowr-digest", "qwen", "--print").stderr
    monkeypatch.setenv("FAKE_INSPECT", f"{socket}\\0037\\0037bind\\0037{store / 'nowhere'}")
    assert "there's no models.yaml in" in run("knowr-digest", "qwen", "--print").stderr


@pytest.mark.parametrize("args", [[], ["qwen", "claude"], ["qwen", "--bogus"], ["qwen", "--space"]])
def test_digest_watcher_usage_errors(store, args):
    result = run("knowr-digest", *args)
    assert result.returncode == 2 and "Usage: knowr-digest" in result.stderr


@pytest.mark.parametrize("interval, error", [("soon", "--interval needs a time"), ("0s", "--interval must be more than 0")])
def test_digest_watcher_checks_the_interval(store, interval, error):
    result = run("knowr-digest", "qwen", "--interval", interval, "--print")
    assert result.returncode == 1 and error in result.stderr
