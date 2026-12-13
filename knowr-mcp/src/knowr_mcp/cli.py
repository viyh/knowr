"""The knowr-mcp command line."""

import argparse
import sys

from knowr_mcp import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="knowr-mcp",
        description="Serves knowr's API to MCP clients over stdio.",
    )
    parser.add_argument("--version", action="version", version=f"knowr-mcp {__version__}")
    parser.parse_args(argv)
    print("knowr-mcp: the MCP server isn't built yet (M1 step 5)", file=sys.stderr)
    return 1
