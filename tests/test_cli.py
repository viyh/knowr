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
