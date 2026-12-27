"""The knowr-ui command line."""

import argparse

from knowr_ui import __version__


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="knowr-ui", description="Serves knowr's web UI, through the service's local socket (KNOWR_SOCKET).")
    parser.add_argument("--version", action="version", version=f"knowr-ui {__version__}")
    parser.add_argument("--port", type=int, required=True, help="the port to listen on")
    args = parser.parse_args(argv)

    import uvicorn

    from knowr_ui.server import build_app

    uvicorn.run(
        build_app(), host="0.0.0.0", port=args.port, log_level="warning", access_log=False, proxy_headers=False, server_header=False, ws="none"
    )
    return 0
