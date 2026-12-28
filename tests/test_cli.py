import os
import time

import pytest

from knowr import __version__, cli, screen
from knowr.client import Unreachable


def test_version(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"knowr {__version__}\n"


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 2
    assert "usage: knowr" in capsys.readouterr().err


def test_mcp_runs_the_server_with_its_arguments(monkeypatch):
    calls = []

    def fake_execvp(file, args):
        calls.append((file, args))
        raise SystemExit(0)

    monkeypatch.setattr(cli.os, "execvp", fake_execvp)
    with pytest.raises(SystemExit):
        cli.main(["mcp", "--version"])
    assert calls == [("knowr-mcp", ["knowr-mcp", "--version"])]


def test_mcp_without_the_server(monkeypatch, capsys):
    def missing(file, args):
        raise FileNotFoundError(file)

    monkeypatch.setattr(cli.os, "execvp", missing)
    assert cli.main(["mcp"]) == 1
    assert "knowr-mcp" in capsys.readouterr().err


def test_cli_constants_match_the_core():
    from knowr import api, service

    assert cli.DEFAULT_SPACE == service.DEFAULT_PATH_SPACE
    assert cli.SCHEMAS == api.SCHEMAS


def test_making_a_token_needs_no_service(monkeypatch, tmp_path, capsys):
    from knowr.clients import TOKEN

    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "missing.sock"))
    assert cli.main(["client", "generate"]) == 0
    assert TOKEN.fullmatch(capsys.readouterr().out.strip())


def test_an_unreachable_service(monkeypatch, tmp_path, capsys):
    path = tmp_path / "missing.sock"
    monkeypatch.setenv("KNOWR_SOCKET", str(path))
    assert cli.main(["ask", "anything"]) == 1
    assert capsys.readouterr().err == f"knowr: can't reach the knowr service at {path}; is it running?\n"


def test_tell_reads_only_utf8_files(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "missing.sock"))
    binary = tmp_path / "source.md"
    binary.write_bytes(b"caf\xe9\n")
    assert cli.main(["tell", str(binary)]) == 1
    assert capsys.readouterr().err == "knowr: the source isn't UTF-8 text\n"
    assert cli.main(["tell", str(tmp_path / "none.md")]) == 1
    assert capsys.readouterr().err == f"knowr: can't read {tmp_path / 'none.md'}: No such file or directory\n"


def test_tell_wont_wait_on_a_terminal(monkeypatch, capsys):
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    assert cli.main(["tell"]) == 1
    assert capsys.readouterr().err == "knowr: give a file, or - to read standard input\n"


def test_index_needs_rebuild(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["index"])
    assert exited.value.code == 2
    assert "--rebuild" in capsys.readouterr().err


def test_the_review_screen_shows_why_where_from_and_changes_by_page(monkeypatch):
    def entry(path, text, origin=None, redacted=False):
        return {"path": path, "channel": "vacuum" if origin else "cli", "client": None, "trust": "imported", "note": None, "origin": origin,
                "redacted": redacted, "previous": (origin or {}).get("previous"), "text": text}  # fmt: skip

    long = "".join(f"line {number}\n" for number in range(1, 21))
    origin = {"preset": "claude-code", "path": "~/.claude/CLAUDE.md", "previous": "raw/old.md"}
    claims = [
        {"change": "replaced", "section": "Steps", "text": "New.", "sources": [{"path": "raw/a.md", "from": 2, "to": 3}, {"path": "raw/b.md", "from": 1, "to": 1}],
         "was": ["Old."], "reason": "Changed.", "valid_from": "2026-12-12", "valid_until": None},
        {"change": "removed", "section": "Steps", "text": "Gone.", "sources": [], "was": [], "reason": "No longer.", "valid_from": None, "valid_until": None},
    ]  # fmt: skip
    shown = {
        "change": "c1", "status": "waiting", "behind": 2, "message": "Two sources", "summary": "Two sources",
        "sources": [entry("raw/a.md", long, origin, redacted=True), entry("raw/b.md", "one\n")],
        "reasons": ["the config sends what the vacuum collects to review (tell.vacuum_action)", "the rules review pages/procedure/x.md (procedure)"],
        "notes": ["Skipped raw/a.md#L3-3 as secret", "Skipped raw/a.md#L1-2 as not_durable: Heading.", "Skipped raw/b.md#L1-1 as not_durable: Blank.", "Left out add_claim pages/procedure/x.md",
                  "Missed raw/a.md#L4-5: neither cited nor skipped"],
        "pages": [{"page": "pages/procedure/x.md", "status": "changed", "kind": "procedure", "title": "X", "keywords": [], "notes": [], "claims": claims}],
    }  # fmt: skip
    monkeypatch.setenv("NO_COLOR", "1")
    out = screen.render(shown, 2, 5, screen.Look())
    assert "CHANGE 2 of 5 · c1 · waiting" in out and "    • the config sends what the vacuum collects to review (tell.vacuum_action)" in out and "Main has 2 newer commits" in out
    assert "    Source 1: ~/.claude/CLAUDE.md (claude-code, vacuum)" in out and "secret lines hidden" in out and "newer version of raw/old.md" in out
    assert "    1 changed page, 1 replaced, 1 removed.\n" in out and "    • Skipped source 1 line 3 as a secret\n" in out
    assert "    • Skipped as not durable: lines 1:1-2, 2:1\n" in out and "    • Left out add_claim pages/procedure/x.md\n" in out
    assert "    • Missed source 1 lines 4-5: neither cited nor skipped\n" in out
    assert "Main has 1 newer commit;" in screen.render({**shown, "behind": 1}, 2, 5, screen.Look())
    assert "  SOURCE 1 (claims cite these line numbers)" in out and "  15  line 15" in out and "line 16" not in out
    assert "  … 5 more lines: type f to see them all" in out and "  SOURCE 2 (claims" in out and "  1  one" in out
    assert "  pages/procedure/x.md  (changed)\n    Steps\n      ~ New. [1:2-3, 2:1] (from 2026-12-12)\n        was: Old.\n        why: Changed.\n      - Gone.\n" in out
    assert screen.folded(shown) and "  20  line 20" in "\n".join(screen.source_lines(shown, screen.Look(), full=True))
    monkeypatch.delenv("NO_COLOR")
    out = screen.render(shown, 2, 5, screen.Look())
    assert "\033[1m  CHANGE 2 of 5" in out and "\033[33m      ~ New." in out and "\033[31m      - Gone." in out


def test_times_are_shown_in_the_local_time_zone(pacific):
    assert screen.local_minute("2026-12-16T05:09:00Z") == "2026-12-15 21:09"
    assert screen.local_minute("2026-12-15T21:09:30-08:00") == "2026-12-15 21:09"


class Answers:
    """A client whose service gives one answer to every GET."""

    def __init__(self, answer):
        self.answer = answer

    def get(self, *path):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_a_watcher_takes_the_services_time_zone_unless_tz_is_set(monkeypatch):
    monkeypatch.setenv("TZ", "")
    try:
        cli._service_timezone(Answers(Unreachable("knowr isn't running")))
        assert os.environ["TZ"] == ""
        cli._service_timezone(Answers({"timezone": "America/Los_Angeles"}))
        assert os.environ["TZ"] == "America/Los_Angeles"
        assert screen.local_minute("2026-12-16T05:09:00Z") == "2026-12-15 21:09"
        cli._service_timezone(Answers({"timezone": "Europe/Berlin"}))
        assert os.environ["TZ"] == "America/Los_Angeles"
    finally:
        monkeypatch.undo()
        time.tzset()


def test_a_citation_says_when_it_is_for_something_kept():
    sources = [{"path": "raw/new.md", "from": 1, "to": 2, "kept": False}, {"path": "raw/old.md", "from": 3, "to": 3, "kept": True}]
    assert screen.cite(sources, {"raw/new.md": 1}, False) == " [1-2, kept from raw/old.md#L3]"


def test_a_kept_token_is_printed_again_only_while_it_works(served):
    served.cli("space", "create", "garden")
    add = lambda held="", *more: served.cli("client", "add", "knowr-vacuum", "--type", "vacuum", "--device", "Desk.example", "--number", "--kept", *more, input=held)
    first = add()
    assert first.returncode == 0 and "added knowr-vacuum-desk (c_" in first.stderr
    again = add(first.stdout)
    assert (again.stdout, again.stderr) == (first.stdout, "")
    only = add("", "--space", "device")
    assert served.cli("device", "set", "desk", "--space", "garden", "--allow", "ask", "--allow", "tell").returncode == 0
    assert add(first.stdout, "--space", "garden").stdout == first.stdout, "it has every space that its device gets"
    for held, more in (("knowr_made-up", []), (only.stdout, ["--space", "garden"])):
        other = add(held, *more)
        assert other.returncode == 0 and other.stdout not in ("", first.stdout, only.stdout) and "added knowr-vacuum-desk-" in other.stderr


def test_a_kept_token_for_every_space_gets_every_space(serve):
    served = serve().start()
    add = lambda held="", *more: served.cli("client", "add", "knowr-distill", "--type", "distill", "--number", "--kept", *more, input=held)
    listed = lambda: [client["every_space"] for client in served.local("GET", "/v0/admin/clients").body["clients"]]
    one = add("", "--space", "me").stdout
    signed_in = served.env.pop("KNOWR_SIGN_IN")
    kept = add(one, "--every-space")
    assert kept.stdout == one and listed() == [[]] and add("", "--every-space").returncode == 1, "nobody is signed in"
    served.env["KNOWR_SIGN_IN"] = signed_in
    [client] = served.local("GET", "/v0/admin/clients").body["clients"]
    assert f"knowr-distill ({client['id']}) still works only in me," in kept.stderr and f"knowr login, then knowr client set {client['id']} --every-space" in kept.stderr
    again = add(one, "--every-space")
    assert (again.stdout, again.stderr) == (one, "") and listed() == [["distill"]]
    served.cli("space", "create", "garden")
    assert add(one, "--every-space").stdout == add(one, "--space", "garden").stdout == one and listed() == [["distill"]]


def test_client_set_changes_what_a_client_can_do(served):
    served.cli("client", "add", "changes")
    changed = served.cli("client", "set", "changes", "--every-space", "--allow", "ask", "--allow", "distill")
    assert (changed.returncode, changed.stdout) == (0, "changes can ask, distill in every space.\n")
    assert all("say where: --space, --no-space, or --every-space" in served.cli("client", "set", "changes", *more).stderr for more in ((), ("--allow", "ask")))
    before = served.local("GET", "/v0/admin/clients").body["clients"]
    for more in (("--no-space", "me"), ("--no-every-space",)):
        assert "--allow goes with --space or --every-space" in served.cli("client", "set", "changes", *more, "--allow", "tell").stderr
    assert served.local("GET", "/v0/admin/clients").body["clients"] == before
    served.cli("client", "add", "distills", "--type", "distill", "--every-space")
    assert next(line for line in served.cli("client", "list").stdout.splitlines() if " distills " in line).split()[4:9] == ["-", "distill", "in", "every", "space"]
    assert served.cli("client", "set", "distills", "--space", "me", "--no-every-space").stdout == "distills can distill in me.\n"
    assert served.cli("client", "set", "distills", "--every-space").stdout == "distills can distill in every space.\n"
    assert "can't have" in served.cli("client", "set", served.local("POST", "/v0/admin/clients", {"name": "fixed", "type": "vacuum"}).body["client"]["id"], "--every-space", "--allow", "ask").stderr


def test_an_agents_client_is_named_after_it_and_its_device(served):
    for name in ("claude-code-desk", "claude-code-desk-2"):
        assert f"added {name} (c_" in served.cli("client", "add", "--agent", "claude-code", "--device", "Desk.example", "--number").stderr
    assert "added antigravity-client (c_" in served.cli("client", "add", "--agent", "agy").stderr
    assert "added mine-desk (c_" in served.cli("client", "add", "mine", "--agent", "my-agent", "--device", "desk").stderr
    kept = {client["name"]: (client["agent"], client["device"]) for client in served.local("GET", "/v0/admin/clients").body["clients"]}
    assert kept["claude-code-desk"] == kept["claude-code-desk-2"] == ("claude-code", "desk")
    assert (kept["antigravity-client"], kept["mine-desk"]) == (("agy", "knowr's own device"), ("my-agent", "desk"))
    assert "say which agent it is with --agent" in served.cli("client", "add").stderr
    assert "isn't a name knowr can use" in served.cli("client", "add", "odd", "--agent", "Not A Name").stderr
