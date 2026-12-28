"""The core never imports or depends on the MCP server, so that can move to its own repo."""

import ast
import re
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = {"mcp", "knowr_mcp"}


def top_level_imports(package: Path) -> set[str]:
    names = set()
    for path in package.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(), filename=str(path))):
            if isinstance(node, ast.Import):
                names.update(alias.name.partition(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names.add(node.module.partition(".")[0])
    return names


def test_core_source_imports_no_mcp_server():
    assert top_level_imports(ROOT / "src" / "knowr").isdisjoint(FORBIDDEN)


def test_core_declares_no_mcp_server_dependency():
    dependencies = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    names = {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].lower() for d in dependencies}
    assert names.isdisjoint({"mcp", "knowr-mcp", "knowr_mcp"})


def test_importing_the_core_loads_no_mcp_server():
    code = "import sys, knowr.cli; print(sorted(m for m in sys.modules if m.partition('.')[0] in {'mcp', 'knowr_mcp'}))"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"
