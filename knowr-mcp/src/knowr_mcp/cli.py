"""The knowr-mcp command line."""

import argparse
import os
import socket
import sys

from knowr_mcp import __version__

WAIT = 10.0
PORT = 8765


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="knowr-mcp",
        description="Serves knowr's API to MCP clients over stdio, through the service's local socket (KNOWR_SOCKET), with the client's token (KNOWR_TOKEN).",
    )
    parser.add_argument("--version", action="version", version=f"knowr-mcp {__version__}")
    parser.add_argument(
        "--http",
        metavar="SOCKET",
        help="serve MCP over HTTP on this Unix socket instead, for knowr serve to pass /mcp to; tools call the port (KNOWR_PORT) with each request's token",
    )
    args = parser.parse_args(argv)

    from knowr_mcp.client import Client, ServiceError, Unreachable
    from knowr_mcp.server import Presence, build, connect, http_app

    token = os.environ.pop("KNOWR_TOKEN", "").strip() or None
    client = Client(token=token)
    try:
        setup = connect(client, WAIT, own=args.http is None)
    except (Unreachable, ServiceError) as error:
        print(f"knowr-mcp: {error}", file=sys.stderr)
        return 1
    if args.http is None:
        presence = Presence(Client(timeout=5, token=token))
        server = build(client, setup, presence.id)
        with presence:
            server.middleware.append(presence.note)
            server.run("stdio")
        return 0
    import uvicorn

    port = int(os.environ.get("KNOWR_PORT", PORT))
    app = http_app(Client(port=("127.0.0.1", port)), setup)
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        listener.bind(args.http)
    finally:
        os.umask(old)
    listener.listen()
    uvicorn.run(app, fd=listener.fileno(), log_level="warning", access_log=False, proxy_headers=False, server_header=False, ws="none")
    return 0
