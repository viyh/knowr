"""The host scripts, run with sh against a fake docker and a fake ~/.claude."""

import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from knowr.cli import build_parser
from knowr.agents import WITH_HOOKS
from knowr.connect import hooks_config, server_entry
from knowr.vacuum import FOLDERS_ROOT

SCRIPTS = Path(__file__).resolve().parents[1] / "scripts"
HERE = "http://127.0.0.1:8765"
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
        'for arg do [ "$arg" != --mounts ] || { [ -z "${FAKE_MOUNTS:-}" ] || { cat "$FAKE_MOUNTS"; exit "${FAKE_STATUS:-0}"; }; '
        # Without FAKE_MOUNTS, knowr vacuum's --mounts runs the real command line, so presets come from the package.
        'for word do [ "$word" != vacuum ] || { while [ "$1" != vacuum ]; do shift; done; '
        f'exec "{sys.executable}" -c "import sys; from knowr.cli import main; sys.exit(main())" "$@"; }}; done; '
        'exit "${FAKE_STATUS:-0}"; }; done\n'
        'for arg do [ "$arg" != --kept ] || { [ "${FAKE_CLIENT_STATUS:-0}" = 0 ] || exit 1; kept=$(cat); echo "${kept:-knowr_made-up}"; exit; }; done\n'
        '[ "$1$6$7" != execspaceid ] || echo "s_of$8"\n'
        '[ "$1" != exec ] || exit "${FAKE_EXEC_STATUS:-0}"\n'
        'for arg do [ "$arg" != --check ] || exit "${FAKE_CHECK_STATUS:-0}"; done\n'
    )
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("HOME", str(tmp_path))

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
        "rules/style.md": "Use sentence case.\n",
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
    """What a command mounts, but for its own token."""
    return [args[i + 1] for i, arg in enumerate(args) if arg == "--mount" and "dst=/run/secrets/knowr-token," not in args[i + 1]]


def test_knowr_runs_the_cli_in_the_container(docker):
    result = run("knowr", "ask", "ssh key exchange", stdin=subprocess.DEVNULL)
    assert result.returncode == 0, result.stderr
    assert docker() == [["exec", "-i", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "ask", "ssh key exchange"]]


def test_the_containers_name_can_change(docker, monkeypatch):
    monkeypatch.setenv("KNOWR_CONTAINER", "knowr-test")
    run("knowr", "--version", stdin=subprocess.DEVNULL)
    assert docker() == [["exec", "-i", "--env", "KNOWR_SIGN_IN", "knowr-test", "knowr", "--version"]]


def test_vacuum_mounts_only_the_allowlist_read_only(claude):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    assert result.returncode == 0, result.stderr
    args = parse_command(result.stdout)
    assert args[:3] == ["docker", "run", "--rm"]
    assert "-v" not in args and "--volume" not in args
    root = claude.resolve()
    expected = {
        f"{root}/CLAUDE.md": "/folders/claude-code/CLAUDE.md",
        f"{root}/rules": "/folders/claude-code/rules",
        f"{root}/projects/alpha/memory": "/folders/claude-code/projects/alpha/memory",
        f"{root}/projects/beta/memory": "/folders/claude-code/projects/beta/memory",
    }
    found = {}
    for spec in mounts(args):
        fields = dict(field.partition("=")[::2] for field in spec.split(","))
        assert "readonly" in spec.split(",")
        found[fields.get("src", fields["type"])] = fields["dst"]
    assert found == expected | {"knowr-run": "/run/knowr", "tmpfs": "/var/cache/knowr"}
    assert mounts(args).count("type=tmpfs,dst=/data,readonly") == 1
    assert not [decoy for decoy in DECOYS if decoy in result.stdout]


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
        assert hook["command"].endswith("2>/dev/null || true") and (hook["type"], hook["timeout"]) == ("command", 10)


def test_the_agents_files_match_knowr_connect():
    for agent in WITH_HOOKS:
        assert (SCRIPTS / f"{agent}-hooks.json").read_text() == hooks_config(agent, HERE) + "\n"
    settings = json.loads((SCRIPTS / "claude-code-mcp.json").read_text())
    assert settings == {"mcpServers": {"knowr": server_entry("claude-code", HERE)}}
    readme = (SCRIPTS.parent / "README.md").read_text()
    assert [agent for agent in WITH_HOOKS if f"knowr connect {agent} --apply" not in readme] == []
    hooks = (SCRIPTS.parent / "docs" / "connecting-agents.md").read_text()
    assert "--settings ~/knowr-repo/scripts/claude-code-hooks.json --mcp-config ~/knowr-repo/scripts/claude-code-mcp.json" in hooks


def test_vacuum_takes_knowrs_time_zone(claude, monkeypatch):
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert not any(arg.startswith("TZ=") for arg in args)
    monkeypatch.setenv("FAKE_INSPECT", "volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data\\0037TZ=Europe/Berlin")
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert args[args.index("TZ=Europe/Berlin") - 1] == "-e"
    assert args.index("TZ=Europe/Berlin") < args.index("knowr")


@pytest.mark.parametrize("user", ["knowr", "1000:1000"])
def test_vacuum_runs_as_knowrs_user(claude, monkeypatch, user):
    monkeypatch.setenv("FAKE_INSPECT", f"volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data\\0037\\0037{user}")
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(claude), "--print").stdout)
    assert args[args.index("--user") + 1] == user and args.index("--user") < args.index("knowr")


def test_vacuum_mounts_only_what_exists(tmp_path):
    root = tmp_path / "claude"
    (root / "projects" / "alpha" / "memory").mkdir(parents=True)
    args = parse_command(run("knowr-vacuum", "claude-code", "--path", str(root), "--print").stdout)
    assert [spec.split(",")[1] for spec in mounts(args) if spec.startswith("type=bind")] == [f"src={root.resolve()}/projects/alpha/memory"]


def test_vacuum_mounts_every_projects_folder_only_with_the_option(claude, tmp_path):
    root, listing_file = claude.resolve(), tmp_path / "vacuum.yaml"
    listing_file.write_text(f"version: 0\nfolders:\n  - name: claude-code\n    preset: claude-code\n    path: {root}\n    enable: [new_projects]\n")
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 0, result.stderr
    found = {source: target for source, target in bind_mounts(parse_command(result.stdout)).items() if "/projects" in source}
    assert found == {f"{root}/projects": "/folders/claude-code/projects"}


def test_vacuum_with_nothing_to_read(tmp_path):
    result = run("knowr-vacuum", "claude-code", "--path", str(tmp_path), "--print")
    assert result.returncode == 1
    assert "found nothing to read" in result.stderr


def test_vacuum_watch_replaces_a_running_watcher(claude, docker):
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--watch")
    assert result.returncode == 0, result.stderr
    image, query, client, inspect, removal, started = docker()
    assert image == ["inspect", "--format", "{{.Image}}", "knowr"]
    assert query[-4:] == ["knowr", "vacuum", "claude-code", "--mounts"]
    assert client[:9] == ["exec", "-i", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "client", "add", "knowr-vacuum"] and client[-2:] == ["--number", "--kept"]
    assert (inspect[0], inspect[-1]) == ("inspect", "knowr")
    assert removal == ["rm", "-f", "knowr-vacuum"]
    assert started[:6] == ["run", "-d", "--name", "knowr-vacuum", "--restart", "unless-stopped"]
    assert "--rm" not in started
    assert started[-1] == "--watch"
    assert "docker run -d --name knowr-vacuum" in result.stderr


def test_vacuum_dry_run(claude, docker):
    assert run("knowr-vacuum", "claude-code", "--path", str(claude), "--dry-run").returncode == 0
    started = docker()[-1]
    assert started[-2:] == ["claude-code", "--dry-run"]


@pytest.mark.parametrize(
    "args",
    [["claude-code", "claude-code"], ["claude-code", "--path"], ["--folders"], ["claude-code", "--interval"], ["Other"], ["other_one"]],
)
def test_vacuum_usage_errors(args):
    result = run("knowr-vacuum", *args)
    assert result.returncode == 2
    assert "Usage: knowr vacuum" in result.stderr


def test_vacuum_reads_its_folders_from_knowr(claude, docker, monkeypatch, tmp_path):
    listing = tmp_path / "listed"
    listing.write_text(f"mounted\tclaude=abc123\nspace\tgarden\nfolder\tclaude\t-\t{claude}/rules\t-\t\n")
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    result = run("knowr-vacuum", "--watch")
    assert result.returncode == 0, result.stderr
    calls = docker()
    assert calls[1] == ["exec", "knowr", "knowr", "vacuum", "--mounts"]
    assert calls[-1][-5:] == ["knowr", "vacuum", "--mounted", "claude=abc123", "--watch"]
    [client] = [call for call in calls if "client" in call]
    assert client[client.index("--type") + 1 : client.index("--number")] == ["vacuum"]
    assert bind_mounts(calls[-1]) == {f"{claude}/rules": "/folders/claude"}
    assert run("knowr-vacuum", "--remote", "https://knowr.example", "--token-file", "x").returncode == 1


def test_vacuum_refuses_a_preset_the_image_doesnt_have(claude):
    result = run("knowr-vacuum", "other", "--print")
    assert result.returncode == 1
    assert "can't use the preset other" in result.stderr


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


@pytest.fixture
def codex(tmp_path, monkeypatch):
    """A fake Codex home named by CODEX_HOME: memories to read, and decoys that must never be mounted."""
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / "codex-home"
    monkeypatch.setenv("CODEX_HOME", str(root))
    for name in (
        "AGENTS.md",
        "AGENTS.override.md",
        "memories_v2/MEMORY.md",
        "memories_v2/extensions/ad_hoc/instructions.md",
        "memories_v2/extensions/ad_hoc/database.md",
        "memories_v2/rollout_summaries/2026-01-02T03-04-05-abcd-deploys.md",
        "memories_v2/memory_summary.md",
        "memories_v2/.git/config",
        "auth.json",
        "config.toml",
        "state_5.sqlite",
        "sessions/2026/01/02/rollout.jsonl",
    ):
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(f"{name}\n")
    return root


def bind_mounts(args):
    found = {}
    for spec in mounts(args):
        fields = dict(field.partition("=")[::2] for field in spec.split(","))
        assert "readonly" in spec.split(",")
        if fields["type"] == "bind":
            found[fields["src"]] = fields["dst"]
    return found


def test_vacuum_codex_mounts_only_the_allowlist_from_codex_home(codex, docker):
    result = run("knowr-vacuum", "codex", "--print")
    assert result.returncode == 0, result.stderr
    args = parse_command(result.stdout)
    root = codex.resolve()
    assert bind_mounts(args) == {
        f"{root}/AGENTS.md": "/folders/codex/AGENTS.md",
        f"{root}/AGENTS.override.md": "/folders/codex/AGENTS.override.md",
        f"{root}/memories_v2/MEMORY.md": "/folders/codex/memories_v2/MEMORY.md",
        f"{root}/memories_v2/extensions/ad_hoc": "/folders/codex/memories_v2/extensions/ad_hoc",
    }
    assert args[-6:] == ["knowr", "knowr", "vacuum", "codex", "--host-path", "~/codex-home"]
    assert ["knowr", "vacuum", "codex", "--mounts"] in [call[-4:] for call in docker()]


def test_vacuum_codex_path_wins_over_codex_home(codex, tmp_path):
    other = tmp_path / "other"
    (other / "AGENTS.md").parent.mkdir()
    (other / "AGENTS.md").write_text("# Instructions\n")
    args = parse_command(run("knowr-vacuum", "codex", "--path", str(other), "--print").stdout)
    assert bind_mounts(args) == {f"{other.resolve()}/AGENTS.md": "/folders/codex/AGENTS.md"}


def test_vacuum_codex_session_summaries_need_the_option(codex, docker, tmp_path):
    listing_file = tmp_path / "vacuum.yaml"
    listing_file.write_text("version: 0\nfolders:\n  - name: codex\n    preset: codex\n    path: ~/codex-home\n    enable: [rollout_summaries]\n")
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 0, result.stderr
    root = codex.resolve()
    assert bind_mounts(parse_command(result.stdout)) == {
        f"{root}/AGENTS.md": "/folders/codex/AGENTS.md",
        f"{root}/AGENTS.override.md": "/folders/codex/AGENTS.override.md",
        f"{root}/memories_v2/MEMORY.md": "/folders/codex/memories_v2/MEMORY.md",
        f"{root}/memories_v2/extensions/ad_hoc": "/folders/codex/memories_v2/extensions/ad_hoc",
        f"{root}/memories_v2/rollout_summaries": "/folders/codex/memories_v2/rollout_summaries",
        f"{tmp_path.resolve()}/vacuum.yaml": "/etc/knowr/vacuum.yaml",
    }


@pytest.fixture
def gemini(tmp_path, monkeypatch):
    """A fake ~/.gemini and a project in a fake home folder, with decoys that must never be mounted."""
    monkeypatch.setenv("HOME", str(tmp_path))
    for name in (
        ".gemini/GEMINI.md",
        ".gemini/config/rules/style.md",
        ".gemini/oauth_creds.json",
        ".gemini/settings.json",
        ".gemini/antigravity-cli/history.jsonl",
        ".gemini/extensions/demo/GEMINI.md",
        "Code/orchard/AGENTS.md",
        "Code/orchard/packages/api/AGENTS.md",
        "Code/orchard/packages/api/AGENTS.override.md",
        "Code/orchard/packages/api/CLAUDE.md",
        "Code/orchard/packages/api/CLAUDE.local.md",
        "Code/orchard/packages/api/GEMINI.md",
        "Code/orchard/packages/api/vendor/left/AGENTS.md",
        "Code/orchard/packages/api/vendor/left/CLAUDE.md",
        "Code/orchard/node_modules/right/AGENTS.md",
        "Code/orchard/.git/AGENTS.md",
        "Code/orchard/.agents/rules/imports.md",
        "Code/orchard/.agents/GEMINI.md",
        "Code/orchard/.agents/AGENTS.md",
        "Code/orchard/.agents/workflows/deploy.md",
        "Code/orchard/README.md",
        "Code/orchard/.git/config",
    ):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(f"{name}\n")
    return tmp_path


def test_vacuum_agy_mounts_only_the_global_files(gemini):
    result = run("knowr-vacuum", "agy", "--print")
    assert result.returncode == 0, result.stderr
    home = gemini.resolve()
    assert bind_mounts(parse_command(result.stdout)) == {
        f"{home}/.gemini/GEMINI.md": "/folders/agy/GEMINI.md",
        f"{home}/.gemini/config/rules": "/folders/agy/config/rules",
    }


def test_vacuum_mounts_a_folder_that_holds_projects_whole(gemini):
    listing_file = gemini / "vacuum.yaml"
    listing_file.write_text("version: 0\nfolders:\n  - {name: projects, preset: projects, find: [~/Code, ~/Gone]}\n")
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 0 and "Gone (no such folder)" in result.stderr
    home = gemini.resolve()
    assert bind_mounts(parse_command(result.stdout)) == {f"{home}/Code": "/folders/projects/0", f"{home}/vacuum.yaml": "/etc/knowr/vacuum.yaml"}


def test_vacuum_mounts_the_projects_a_folder_lists(gemini):
    listing_file = gemini / "vacuum.yaml"
    listing_file.write_text("version: 0\nfolders:\n  - name: projects\n    preset: projects\n    projects: [~/Code/orchard]\n")
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 0, result.stderr
    home = gemini.resolve()
    assert bind_mounts(parse_command(result.stdout)) == {
        f"{home}/Code/orchard/AGENTS.md": "/folders/projects/0/AGENTS.md",
        f"{home}/Code/orchard/packages/api/AGENTS.md": "/folders/projects/0/packages/api/AGENTS.md",
        f"{home}/Code/orchard/packages/api/AGENTS.override.md": "/folders/projects/0/packages/api/AGENTS.override.md",
        f"{home}/Code/orchard/packages/api/CLAUDE.md": "/folders/projects/0/packages/api/CLAUDE.md",
        f"{home}/Code/orchard/packages/api/CLAUDE.local.md": "/folders/projects/0/packages/api/CLAUDE.local.md",
        f"{home}/Code/orchard/packages/api/GEMINI.md": "/folders/projects/0/packages/api/GEMINI.md",
        f"{home}/Code/orchard/.agents/AGENTS.md": "/folders/projects/0/.agents/AGENTS.md",
        f"{home}/Code/orchard/.agents/GEMINI.md": "/folders/projects/0/.agents/GEMINI.md",
        f"{home}/Code/orchard/.agents/rules": "/folders/projects/0/.agents/rules",
        f"{home}/vacuum.yaml": "/etc/knowr/vacuum.yaml",
    }
    listing_file.write_text(listing_file.read_text() + "    exclude: ['packages/**']\n")
    left = bind_mounts(parse_command(run("knowr-vacuum", "--folders", str(listing_file), "--print").stdout))
    assert f"{home}/Code/orchard/AGENTS.md" in left and not any("packages" in path for path in left)


def test_vacuum_collects_the_rest_when_folders_are_missing_or_empty(gemini):
    home = gemini.resolve()
    (gemini / ".codex").mkdir()
    (gemini / "Code" / "press").mkdir()
    listing_file = gemini / "vacuum.yaml"
    listing_file.write_text(
        "version: 0\nfolders:\n  - {name: codex, preset: codex}\n  - {name: claude-code, preset: claude-code}\n  - {name: agy, preset: agy}\n"
        "  - {name: notes, path: ~/notes, include: ['*.md']}\n  - {name: projects, preset: projects, projects: [~/Code/gone, ~/Code/press, ~/Code/orchard]}\n"
    )
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 0, result.stderr
    assert result.stderr.splitlines() == [
        f"knowr-vacuum: found nothing to read in {home}/.codex; run this again once there is",
        f"knowr-vacuum: skipped {gemini}/.claude (no such folder)",
        f"knowr-vacuum: skipped {gemini}/notes (no such folder)",
        f"knowr-vacuum: skipped {gemini}/Code/gone (no such folder)",
        f"knowr-vacuum: found nothing to read in {home}/Code/press; run this again once there is",
    ]
    args = parse_command(result.stdout)
    assert [spec for spec in mounts(args) if spec.startswith("type=tmpfs,dst=/folders")] == ["type=tmpfs,dst=/folders/codex,readonly", "type=tmpfs,dst=/folders/projects/1,readonly"]
    placed = set(bind_mounts(args).values())
    assert {"/folders/agy/GEMINI.md", "/folders/projects/2/AGENTS.md"} <= placed and not any(path.startswith(("/folders/claude-code", "/folders/notes", "/folders/projects/0")) for path in placed)


@pytest.mark.parametrize(
    "base, place",
    [(".", "0"), ("~/Code/orchard", "."), ("~/Code/orchard", "x"), ("~/Code/orchard", "0/x"), ("Code/orchard", "0"), ("~/Code/orchard", "../0")],
)
def test_vacuum_refuses_a_mount_line_it_doesnt_know(gemini, monkeypatch, base, place):
    listing = gemini / "listing"
    listing.write_text(f"folder\tagy\tagy\t~/.gemini\t-\t\nmount\tagy\t{base}\t{place}\tfile\tAGENTS.md\n")
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    listing_file = gemini / "vacuum.yaml"
    listing_file.write_text("version: 0\n")
    result = run("knowr-vacuum", "--folders", str(listing_file), "--print")
    assert result.returncode == 1
    assert "the image listed a mount knowr-vacuum doesn't know" in result.stderr


def test_vacuum_mounts_the_file_a_linked_claude_md_leads_to(claude, tmp_path):
    dotfiles = tmp_path / "dotfiles"
    dotfiles.mkdir()
    (claude / "CLAUDE.md").rename(dotfiles / "claude.md")
    (dotfiles / "again.md").symlink_to("claude.md")
    (claude / "CLAUDE.md").symlink_to("../dotfiles/again.md")
    result = run("knowr-vacuum", "claude-code", "--print")
    assert result.returncode == 0, result.stderr
    assert "CLAUDE.md" not in result.stderr
    assert bind_mounts(parse_command(result.stdout))[f"{dotfiles.resolve()}/claude.md"] == "/folders/claude-code/CLAUDE.md"


@pytest.mark.parametrize("target", [".credentials.json", "rules", "gone.md"])
def test_vacuum_skips_a_claude_md_that_leads_to_no_markdown_file(claude, target):
    (claude / "CLAUDE.md").unlink()
    (claude / "CLAUDE.md").symlink_to(target)
    result = run("knowr-vacuum", "claude-code", "--print")
    assert result.returncode == 0, result.stderr
    assert "CLAUDE.md (a link that doesn't lead to a Markdown file)" in result.stderr
    assert not any("CLAUDE.md" in spec or "credentials" in spec for spec in mounts(parse_command(result.stdout)))


def test_vacuum_follows_no_other_link(gemini, tmp_path):
    outside = tmp_path / "outside"
    (outside / "config").mkdir(parents=True)
    for name in ("config/AGENTS.md", "MEMORY.md"):
        (outside / name).write_text("Not for knowr.\n")
    (gemini / ".gemini" / "config").rename(tmp_path / "config")
    (gemini / ".gemini" / "config").symlink_to(outside / "config")
    (gemini / ".codex" / "memories").mkdir(parents=True)
    (gemini / ".codex" / "AGENTS.md").write_text("Use tabs.\n")
    (gemini / ".codex" / "memories" / "MEMORY.md").symlink_to(outside / "MEMORY.md")
    for preset, skipped in (("agy", "config/AGENTS.md"), ("codex", "memories/MEMORY.md")):
        result = run("knowr-vacuum", preset, "--print")
        assert result.returncode == 0, result.stderr
        assert f"{skipped} (symbolic link)" in result.stderr
        assert not any("outside" in spec for spec in mounts(parse_command(result.stdout)))


def test_vacuum_passes_its_options_on(claude, docker):
    result = run("knowr-vacuum", "claude-code", "--space", "work", "--watch", "--interval", "30s", "--settle", "2m")
    assert result.returncode == 0, result.stderr
    started = docker()[-1]
    assert started[started.index("knowr") :] == ["knowr", "knowr", "vacuum", "claude-code", "--space", "s_ofwork", "--watch", "--interval", "30s", "--settle", "2m"]


CLAUDE_LISTING = "mount\tclaude\t.\t.\tfile-or-link\tCLAUDE.md\nmount\tclaude\t.\t.\tfolder\trules\nmount\tclaude\t.\t.\tfolder\tprojects/*/memory\n"


def vacuum_setup(tmp_path, claude, text=f"folder\tclaude\tclaude-code\t~/.claude\t-\n{CLAUDE_LISTING}folder\tnotes\t-\t~/notes\t-\n"):
    (tmp_path / "notes").mkdir()
    listing = tmp_path / "listing"
    listing.write_text(text)
    listing_file = tmp_path / "vacuum.yaml"
    listing_file.write_text("version: 0\n")
    return listing_file, listing


def test_vacuum_mounts_what_a_vacuum_file_lists(claude, docker, tmp_path, monkeypatch):
    listing_file, listing = vacuum_setup(tmp_path, claude)
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    result = run("knowr-vacuum", "--folders", str(listing_file), "--dry-run")
    assert result.returncode == 0, result.stderr
    _, query, _, _, started = docker()
    assert query == ["run", "--rm", "-i", "--network", "none", "--read-only", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "knowr", "knowr", "vacuum", "--folders", "-", "--mounts"]
    home = tmp_path.resolve()
    found = {}
    for spec in mounts(started):
        fields = dict(field.partition("=")[::2] for field in spec.split(","))
        assert "readonly" in spec.split(",")
        if fields["type"] == "bind":
            found[fields["src"]] = fields["dst"]
    assert found == {
        f"{home}/.claude/CLAUDE.md": "/folders/claude/CLAUDE.md",
        f"{home}/.claude/rules": "/folders/claude/rules",
        f"{home}/.claude/projects/alpha/memory": "/folders/claude/projects/alpha/memory",
        f"{home}/.claude/projects/beta/memory": "/folders/claude/projects/beta/memory",
        f"{home}/notes": "/folders/notes",
        f"{home}/vacuum.yaml": "/etc/knowr/vacuum.yaml",
    }
    assert started[started.index("knowr") :] == ["knowr", "knowr", "vacuum", "--folders", "/etc/knowr/vacuum.yaml", "--dry-run"]
    assert started[started.index("--network") + 1] == "none"


def test_vacuum_never_mounts_an_excluded_folder(claude, docker, tmp_path, monkeypatch):
    excluded = "\x1f".join(["projects/beta", "rules", "projects/alph"])
    listing_file, listing = vacuum_setup(tmp_path, claude, f"folder\tclaude\tclaude-code\t~/.claude\t-\t{excluded}\n{CLAUDE_LISTING}folder\tnotes\t-\t~/notes\t-\t\n")
    monkeypatch.setenv("FAKE_MOUNTS", str(listing))
    result = run("knowr-vacuum", "--folders", str(listing_file), "--dry-run")
    assert result.returncode == 0, result.stderr
    home = tmp_path.resolve()
    folders_mounted = sorted(
        dict(field.partition("=")[::2] for field in spec.split(","))["src"] for spec in mounts(docker()[-1]) if spec.startswith("type=bind")
    )
    assert folders_mounted == [f"{home}/.claude/CLAUDE.md", f"{home}/.claude/projects/alpha/memory", f"{home}/notes", f"{home}/vacuum.yaml"]


def test_vacuum_refuses_a_vacuum_file_it_cant_use(claude, docker, tmp_path, monkeypatch):
    listing_file, listed = vacuum_setup(tmp_path, claude, "")
    monkeypatch.setenv("FAKE_MOUNTS", str(listed))
    monkeypatch.setenv("FAKE_STATUS", "1")
    result = run("knowr-vacuum", "--folders", str(listing_file))
    assert result.returncode == 1
    assert "can't use " in result.stderr
    assert [call[0] for call in docker()] == ["inspect", "run"]


def test_vacuum_pushes_to_a_remote_service_with_a_token_file(claude, tmp_path):
    token = tmp_path / "token"
    token.write_text("not read by the script\n")
    args = parse_command(run("knowr-vacuum", "claude-code", "--remote", "https://knowr.example", "--token-file", str(token), "--print").stdout)
    assert "--network" not in args and "--volumes-from" not in args
    assert not any("/run/knowr" in spec for spec in mounts(args))
    assert {"type=tmpfs,dst=/data,readonly", "type=tmpfs,dst=/var/cache/knowr,readonly"} <= set(mounts(args))
    assert args[args.index("-e") : args.index("-e") + 4] == ["-e", "KNOWR_URL=https://knowr.example", "-e", "KNOWR_TOKEN_FILE=/run/secrets/knowr-token"]
    assert f"type=bind,src={token.resolve()},dst=/run/secrets/knowr-token,readonly" in args
    assert "not read by the script" not in " ".join(args)
    assert not any("KNOWR_CA_FILE" in arg for arg in args)
    authority = tmp_path / "authority.pem"
    authority.write_text("a certificate\n")
    args = parse_command(run("knowr-vacuum", "claude-code", "--remote", "https://knowr.example", "--token-file", str(token), "--ca-file", str(authority), "--print").stdout)
    assert "KNOWR_CA_FILE=/etc/knowr/ca.pem" in args and f"type=bind,src={authority.resolve()},dst=/etc/knowr/ca.pem,readonly" in args


@pytest.mark.parametrize(
    "args, error",
    [
        (["claude-code", "--folders", "vacuum.yaml"], "give a preset or --folders, not both"),
        (["--folders", "vacuum.yaml", "--path", "."], "--path goes with a preset"),
        (["claude-code", "--interval", "30s"], "--interval and --settle go with --watch"),
        (["claude-code", "--watch", "--interval", "soon"], "--interval needs a time such as 60s"),
        (["claude-code", "--watch", "--interval", "0s"], "--interval must be more than 0"),
        (["claude-code", "--remote", "https://knowr.example"], "--remote needs --token-file"),
        (["claude-code", "--token-file", "token"], "--token-file goes with --remote"),
        (["claude-code", "--ca-file", "authority.pem"], "--ca-file goes with --remote"),
        (["claude-code", "--remote", "http://knowr.example", "--token-file", "token"], "--remote needs an https:// URL"),
        (["--folders", "missing.yaml"], "missing.yaml isn't a file"),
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


def test_distill_watcher_and_its_checks_run_as_knowrs_user(store, docker, monkeypatch):
    monkeypatch.setenv("FAKE_INSPECT", os.environ["FAKE_INSPECT"] + "\\00371000:1000")
    assert run("knowr-distill", "qwen").returncode == 0
    runs = [call for call in docker() if call[0] == "run"]
    assert len(runs) == 3 and all(call[call.index("--user") + 1] == "1000:1000" for call in runs)


def test_distill_watcher_is_isolated_and_sees_only_what_it_needs(store, docker):
    result = run("knowr-distill", "--print")
    assert result.returncode == 0, result.stderr
    args = parse_command(result.stdout)
    assert args[:7] == ["docker", "run", "-d", "--name", "knowr-distill", "--restart", "unless-stopped"]
    for option in (["--read-only"], ["--cap-drop", "ALL"], ["--security-opt", "no-new-privileges"], ["-e", "TZ=America/Los_Angeles"]):
        assert any(args[i : i + len(option)] == option for i in range(len(args))), option
    assert "--add-host=host.docker.internal:host-gateway" in args and "--network" not in args
    assert mounts(args) == [
        "type=volume,src=knowr-run,dst=/run/knowr,readonly",
        "type=tmpfs,dst=/data,tmpfs-mode=0755",
        f"type=bind,src={store}/models.yaml,dst=/data/models.yaml,readonly",
        f"type=bind,src={store}/runner.key,dst=/data/runner.key,readonly",
        f"type=bind,src={store}/failed-runs,dst=/data/failed-runs",
        "type=tmpfs,dst=/var/cache/knowr,readonly",
    ]
    assert args[-7:] == ["knowr", "knowr", "distill", "--watch", "--keep-failed", "/data/failed-runs", "--every-space"]
    assert not (store / "failed-runs").exists()
    listing = docker()[2]
    assert listing[:2] == ["run", "--rm"] and "--network" in listing and listing[listing.index("--network") + 1] == "none"
    assert f"type=bind,src={store}/models.yaml,dst=/data/models.yaml,readonly" in listing and listing[-2:] == ["distill", "--mounts"]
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
    result = run("knowr-distill", "--print")
    assert result.returncode == 0, result.stderr
    assert parse_command(result.stdout)[-7] == image
    monkeypatch.delenv("FAKE_INSPECT")
    monkeypatch.delenv("FAKE_MOUNTS", raising=False)
    result = run("knowr-vacuum", "claude-code", "--path", str(claude), "--print")
    assert parse_command(result.stdout)[-4:] == [image, "knowr", "vacuum", "claude-code"], result.stderr


def recorded(docker) -> list[str]:
    started = next(call for call in reversed(docker()) if call[:2] == ["run", "-d"])
    return shlex.split(started[started.index("--label") + 1].removeprefix("knowr.options="))


def test_vacuum_records_the_options_it_was_started_with(claude, docker, monkeypatch):
    monkeypatch.chdir(claude.parent)
    assert run("knowr-vacuum", "claude-code", "--path", ".claude", "--space", "me", "--watch", "--interval", "30s").returncode == 0
    assert recorded(docker) == ["claude-code", "--path", f"{claude.parent}/.claude", "--space", "s_ofme", "--interval", "30s"]
    assert run("knowr-vacuum", *recorded(docker), "--watch").returncode == 0
    assert recorded(docker)[4] == "s_ofme" and sum("space" in call for call in docker()) == 1
    assert "--space work" in run("knowr-vacuum", "claude-code", "--space", "work", "--print").stdout
    quiet = run("knowr-vacuum", "claude-code", "--watch", env=os.environ | {"KNOWR_QUIET": "1"})
    assert (quiet.returncode, quiet.stdout) == (0, "The vacuum is running\n") and "docker run" not in quiet.stderr
    assert recorded(docker) == ["claude-code"]


def test_distill_records_its_options_but_not_the_model(store, docker):
    assert run("knowr-distill", "qwen", "--interval", "5m").returncode == 0
    assert recorded(docker) == ["--interval", "5m"]
    client = next(call for call in docker() if "client" in call)
    assert "--every-space" in client and "--space" not in " ".join(client).replace("--every-space", "")
    quiet = run("knowr-distill", env=os.environ | {"KNOWR_QUIET": "1"})
    assert (quiet.returncode, quiet.stderr) == (0, "") and recorded(docker) == []


def test_distill_watcher_replaces_a_running_one_and_passes_its_options_on(store, docker):
    result = run("knowr-distill", "claude", "--space", "work", "--interval", "2m")
    assert result.returncode == 0, result.stderr
    *_, space, chosen, client, check, removal, started = docker()
    assert space == ["exec", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "space", "id", "work"]
    assert chosen == ["exec", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "model", "use", "claude"] and check[-1] == "--check"
    assert client[:11] == ["exec", "-i", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "client", "add", "knowr-distill", "--type", "distill"] and client[11] == "--space=s_ofwork"
    assert removal == ["rm", "-f", "knowr-distill"]
    assert started[-7:] == ["distill", "--watch", "--keep-failed", "/data/failed-runs", "--space=s_ofwork", "--interval", "2m"] and started[:2] == ["run", "-d"]
    assert (store / "failed-runs").stat().st_mode & 0o777 == 0o700
    assert "docker run -d --name knowr-distill" in result.stderr


def test_distill_watcher_refuses_what_it_shouldnt_mount(store, tmp_path, monkeypatch):
    needed = tmp_path / "needed.txt"
    for listed, error in (
        ("models.yaml\n../secrets\n", "the image named a file outside the data folder: ../secrets"),
        ("models.yaml\n/etc/passwd\n", "the image named a file outside the data folder: /etc/passwd"),
    ):
        needed.write_text(listed)
        result = run("knowr-distill", "qwen", "--print")
        assert result.returncode == 1 and error in result.stderr, (listed, result.stderr)
    (store / "linked.key").symlink_to(store / "runner.key")
    needed.write_text("models.yaml\nlinked.key\n")
    assert "linked.key isn't a file" in run("knowr-distill", "qwen", "--print").stderr
    needed.write_text("models.yaml\n")
    (store / "failed-runs").symlink_to(store)
    assert "failed-runs is a link" in run("knowr-distill", "qwen", "--print").stderr
    monkeypatch.setenv("FAKE_STATUS", "1")
    assert run("knowr-distill", "qwen", "--print").returncode == 1


def test_distill_watcher_checks_the_model_and_starts_anyway(store, docker, monkeypatch):
    result = run("knowr-distill", "sonnet")
    assert result.returncode == 0 and "starting the watcher anyway" not in result.stderr
    check = next(call for call in docker() if call[-1] == "--check")
    assert check[:2] == ["run", "--rm"] and "--network" not in check and f"type=bind,src={store}/runner.key,dst=/data/runner.key,readonly" in check
    monkeypatch.setenv("FAKE_CHECK_STATUS", "1")
    result = run("knowr-distill", "sonnet")
    assert result.returncode == 0 and "knowr-distill: starting the watcher anyway; it keeps trying" in result.stderr
    assert docker()[-1][:2] == ["run", "-d"]


def test_distill_watcher_uses_the_model_chosen_before(store, docker, monkeypatch):
    assert run("knowr-distill").returncode == 0
    assert ["exec", "--env", "KNOWR_SIGN_IN", "knowr", "knowr", "model", "use"] in docker()
    monkeypatch.setenv("FAKE_EXEC_STATUS", "1")
    started = len(docker())
    assert run("knowr-distill").returncode == 1
    assert not any(call[0] == "rm" or call[:2] == ["run", "-d"] for call in docker()[started:])


@pytest.mark.parametrize(("command", "watcher"), [(["knowr-vacuum", "claude-code"], "knowr-vacuum"), (["knowr-distill"], "knowr-distill")])
def test_each_watcher_keeps_a_token_of_its_own(claude, store, docker, monkeypatch, command, watcher):
    monkeypatch.delenv("FAKE_INSPECT", raising=False) if watcher == "knowr-vacuum" else None
    monkeypatch.delenv("FAKE_MOUNTS", raising=False) if watcher == "knowr-vacuum" else None
    kept = claude.parent / ".config" / "knowr" / watcher
    monkeypatch.setenv("FAKE_CLIENT_STATUS", "1")
    assert run(*command).returncode == 1 and not kept.exists() and not any(call[:1] == ["rm"] for call in docker())
    monkeypatch.setenv("FAKE_CLIENT_STATUS", "0")
    for held in ("knowr_made-up", "knowr_held"):
        assert run(*command).returncode == 0
        assert kept.read_text() == f"{held}\n" and kept.stat().st_mode & 0o777 == 0o600 and kept.parent.stat().st_mode & 0o777 == 0o700
        kept.write_text("knowr_held\n")
    started = docker()[-1]
    assert f"type=bind,src={kept},dst=/run/secrets/knowr-token,readonly" in started and "KNOWR_TOKEN_FILE=/run/secrets/knowr-token" in started
    assert not any("knowr_" in arg for call in docker() for arg in call if arg != "KNOWR_SIGN_IN")


def test_printing_the_distill_command_chooses_nothing(store, docker):
    result = run("knowr-distill", "sonnet", "--print")
    assert result.stdout.startswith("docker exec knowr knowr model use sonnet\ndocker run -d ")
    assert not any(call[0] == "exec" for call in docker())


def test_distill_watcher_starts_without_a_missing_key_and_says_so(store):
    (store / "runner.key").unlink()
    result = run("knowr-distill", "--print")
    assert result.returncode == 0 and "runner.key" not in result.stdout
    assert f"there is no runner.key in {store}, so models that need it cannot distill" in result.stderr


def test_distill_watcher_needs_knowrs_data_in_a_host_folder(store, monkeypatch):
    socket = "volume\\0037knowr-run\\0037/var/lib/docker/volumes/knowr-run/_data"
    monkeypatch.setenv("FAKE_INSPECT", f"{socket}\\0037\\0037volume\\0037/var/lib/docker/volumes/knowr-data/_data")
    assert "needs knowr's data folder on this computer, for models.yaml: start knowr with -v ~/knowr:/data" in run("knowr-distill", "qwen", "--print").stderr
    monkeypatch.setenv("FAKE_INSPECT", f"{socket}\\0037\\0037bind\\0037{store / 'nowhere'}")
    assert "there's no models.yaml in" in run("knowr-distill", "qwen", "--print").stderr


@pytest.mark.parametrize("args", [["qwen", "claude"], ["qwen", "--bogus"], ["qwen", "--space"]])
def test_distill_watcher_usage_errors(store, args):
    result = run("knowr-distill", *args)
    assert result.returncode == 2 and "Usage: knowr-distill" in result.stderr


@pytest.mark.parametrize("interval, error", [("soon", "--interval needs a time"), ("0s", "--interval must be more than 0")])
def test_distill_watcher_checks_the_interval(store, interval, error):
    result = run("knowr-distill", "qwen", "--interval", interval, "--print")
    assert result.returncode == 1 and error in result.stderr


def test_the_vacuum_reads_where_the_script_mounts():
    root = build_parser().parse_args(["vacuum", "claude-code"]).root
    assert root == str(FOLDERS_ROOT)
    assert f"dst={root}/$name," in (SCRIPTS / "knowr-vacuum").read_text()
