"""The knowr command line."""

import argparse
import os
import sys

from knowr import __version__


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowr",
        description="A knowledge base that agents search and add to.",
    )
    parser.add_argument("--version", action="version", version=f"knowr {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("serve", help="run the service")
    commands.add_parser("mcp", help="MCP over stdio, for local clients")
    return parser


def run_mcp(args: list[str]) -> int:
    """Replaces this process with the knowr-mcp adapter."""
    try:
        os.execvp("knowr-mcp", ["knowr-mcp", *args])
    except FileNotFoundError:
        print("knowr: 'knowr mcp' needs the knowr-mcp package, which isn't installed", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Everything after "mcp" belongs to the adapter.
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command == "serve":
        print("knowr: 'knowr serve' isn't built yet (M1 step 5)", file=sys.stderr)
        return 1
    parser.print_help(sys.stderr)
    return 2
