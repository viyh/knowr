"""The knowr-ui command line."""

import argparse
from pathlib import Path

from knowr_ui import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="knowr-ui", description="Serves knowr's web UI, through the service's local socket (KNOWR_SOCKET).")
    parser.add_argument("--version", action="version", version=f"knowr-ui {__version__}")
    parser.add_argument("--port", type=int, required=True, help="the port to listen on")
    parser.add_argument("--sessions", type=Path, required=True, help="the file that holds signed-in browsers")
    args = parser.parse_args(argv)

    import uvicorn

    from knowr_ui.server import build_app

    uvicorn.run(
        build_app(args.sessions), host="0.0.0.0", port=args.port, log_level="warning", access_log=False, proxy_headers=False, server_header=False, ws="none"
    )
    return 0
