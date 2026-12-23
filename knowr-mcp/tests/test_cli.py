import pytest

from knowr_mcp import __version__, cli


def test_version(capsys):
    with pytest.raises(SystemExit) as exited:
        cli.main(["--version"])
    assert exited.value.code == 0
    assert capsys.readouterr().out == f"knowr-mcp {__version__}\n"
