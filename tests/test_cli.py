import pytest

from knowr import __version__, cli


def test_version(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"knowr {__version__}\n"


def test_no_command_prints_help(capsys):
    assert cli.main([]) == 2
    assert "usage: knowr" in capsys.readouterr().err


def test_mcp_runs_the_adapter_with_its_arguments(monkeypatch):
    calls = []

    def fake_execvp(file, args):
        calls.append((file, args))
        raise SystemExit(0)

    monkeypatch.setattr(cli.os, "execvp", fake_execvp)
    with pytest.raises(SystemExit):
        cli.main(["mcp", "--version"])
    assert calls == [("knowr-mcp", ["knowr-mcp", "--version"])]


def test_mcp_without_the_adapter(monkeypatch, capsys):
    def missing(file, args):
        raise FileNotFoundError(file)

    monkeypatch.setattr(cli.os, "execvp", missing)
    assert cli.main(["mcp"]) == 1
    assert "knowr-mcp" in capsys.readouterr().err


def test_cli_constants_match_the_core():
    from knowr import instance, service, tokens, vacuum

    assert cli.DEFAULT_SPACE == instance.DEFAULT_SPACE
    assert cli.SCOPES == tokens.SCOPES
    assert cli.SCHEMAS == service.SCHEMAS
    assert cli.PRESETS == vacuum.PRESETS


def test_token_generate_needs_no_service(monkeypatch, tmp_path, capsys):
    from knowr.tokens import TOKEN

    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "missing.sock"))
    assert cli.main(["token", "generate"]) == 0
    assert TOKEN.fullmatch(capsys.readouterr().out.strip())


def test_an_unreachable_service(monkeypatch, tmp_path, capsys):
    path = tmp_path / "missing.sock"
    monkeypatch.setenv("KNOWR_SOCKET", str(path))
    assert cli.main(["ask", "anything"]) == 1
    assert capsys.readouterr().err == f"knowr: can't reach the knowr service at {path}; is it running?\n"


def test_tell_reads_only_utf8_files(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("KNOWR_SOCKET", str(tmp_path / "missing.sock"))
    binary = tmp_path / "input.md"
    binary.write_bytes(b"caf\xe9\n")
    assert cli.main(["tell", str(binary)]) == 1
    assert capsys.readouterr().err == "knowr: the input isn't UTF-8 text\n"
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
