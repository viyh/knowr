"""The knowr-mcp command line."""

import argparse
import sys

from knowr_mcp import __version__

WAIT = 10.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="knowr-mcp",
        description="Serves knowr's API to MCP clients over stdio, through the service's local socket (KNOWR_SOCKET).",
    )
    parser.add_argument("--version", action="version", version=f"knowr-mcp {__version__}")
    parser.parse_args(argv)

    from knowr_mcp.client import Client, ServiceError, Unreachable
    from knowr_mcp.server import build, connect

    client = Client()
    try:
        instructions = connect(client, WAIT)
    except (Unreachable, ServiceError) as error:
        print(f"knowr-mcp: {error}", file=sys.stderr)
        return 1
    build(client, instructions).run("stdio")
    return 0
