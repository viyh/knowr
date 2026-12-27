"""The web UI's server. The page and its files are open to anyone; everything else needs a session.

A sign-in link from `knowr ui` carries a code. The page trades the code for a session key, keeps the key in the
browser's storage for this address, and sends it with each request. Requests go on to knowr's local socket, and only
the ones in ROUTES.
"""

import contextlib
import hashlib
import html
import http.client
import json
import logging
import os
import re
import secrets
import socket
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from knowr_ui import __version__

log = logging.getLogger("knowr_ui")
SOCKET = "/run/knowr/knowr.sock"
STATIC = Path(__file__).parent / "static"
LOCAL_HOSTS = ("localhost", "127.0.0.1", "[::1]")
MAX_BODY = 4 * 1024 * 1024
TIMEOUT = 120.0

SPACE = r"s/[^/]+"
ROUTES = [
    ("GET", re.compile(r"spaces|health|connect|log(/[^/]+)?")),
    ("POST", re.compile(r"health/(pause|resume|restart|disconnect|again)")),
    ("POST", re.compile(r"model|search-model(/reindex)?|restart")),
    ("DELETE", re.compile(r"(tokens|models)/[^/]+")),
    ("GET", re.compile(r"models|vacuum")),
    ("POST", re.compile(r"models/[^/]+|vacuum")),
    ("GET", re.compile(rf"{SPACE}/settings")),
    ("POST", re.compile(rf"{SPACE}/settings")),
    ("GET", re.compile(rf"{SPACE}/browse(/(page|source|search|disputes)|/claims/[^/]+)?")),
    ("GET", re.compile(rf"{SPACE}/(recent|used|defrag|erase)")),
    ("GET", re.compile(rf"{SPACE}/changes(/[^/]+)?")),
    ("POST", re.compile(rf"{SPACE}/changes/[^/]+/(approve|reject|redo|undo)")),
    ("POST", re.compile(rf"{SPACE}/disputes/[^/]+")),
    ("POST", re.compile(rf"{SPACE}/(tell|keywords|defrag|archive|erase)")),
]
"""The administration requests a signed-in browser can make, by method and path under /v0/admin."""

HEADERS = {
    "Content-Security-Policy": (
        "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
        "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
    ),
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


class Sessions:
    """Signed-in browsers, by the hash of their session key, until each one's time runs out. A file keeps them, so
    they outlive a restart."""

    def __init__(self, path: Path):
        self._path = path
        self._lock = threading.Lock()
        self._held: dict[str, float] = {}
        try:
            held = json.loads(path.read_text(encoding="utf-8"))["sessions"]
            self._held = {str(key): float(expires) for key, expires in held.items()}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            log.warning("can't read %s, so every browser has to sign in again", path)

    def create(self, lasts: float) -> str:
        key = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            self._save({held: expires for held, expires in self._held.items() if expires > now} | {_hash(key): now + lasts})
        return key

    def valid(self, key: str) -> bool:
        with self._lock:
            return self._held.get(_hash(key), 0.0) > time.time()

    def end(self, key: str) -> None:
        with self._lock:
            if _hash(key) in self._held:
                self._save({held: expires for held, expires in self._held.items() if held != _hash(key)})

    def end_all(self) -> None:
        with self._lock:
            self._save({})

    def _save(self, held: dict[str, float]) -> None:
        self._held = held
        try:
            descriptor, temporary = tempfile.mkstemp(dir=self._path.parent, prefix=".sessions-")
        except OSError as error:
            log.warning("can't save %s: %s", self._path, error.strerror)
            return
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                json.dump({"version": 0, "sessions": held}, handle, indent=1)
            os.replace(temporary, self._path)
        except OSError as error:
            log.warning("can't save %s: %s", self._path, error.strerror)
            with contextlib.suppress(OSError):
                os.unlink(temporary)


def _hash(key: str) -> str:
    return hashlib.sha256(key.encode("utf-8", "replace")).hexdigest()


class Checks:
    """Checks Host, then Origin, on every request, and adds HEADERS to every response."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return

        async def with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                names = {name.lower().encode() for name in HEADERS}
                kept = [(name, value) for name, value in message.get("headers", []) if name.lower() not in names]
                message = {**message, "headers": kept + [(name.lower().encode(), value.encode()) for name, value in HEADERS.items()]}
            await send(message)

        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or re.sub(r":\d+$", "", hosts[0].lower()) not in LOCAL_HOSTS:
            return await _error(403, "this Host isn't allowed")(scope, receive, with_headers)
        if any(origin.lower() != f"http://{hosts[0].lower()}" for origin in headers.getlist("origin")):
            return await _error(403, "requests from other sites aren't allowed")(scope, receive, with_headers)
        await self.app(scope, receive, with_headers)


async def index(request: Request) -> Response:
    """The page, with the name of knowr's container for the commands it shows."""
    page = (STATIC / "index.html").read_text(encoding="utf-8")
    return HTMLResponse(page.replace("{container}", html.escape(os.environ.get("KNOWR_CONTAINER") or "knowr")))


async def sign_in(request: Request) -> Response:
    body = await _body(request)
    if body is None:
        return _error(413, "the request is too large")
    status, data = await run_in_threadpool(_call, "POST", "ui/sign-in", "", body)
    if status != 200:
        return Response(data, status, media_type="application/json")
    return JSONResponse({"session": request.app.state.sessions.create(json.loads(data)["lasts"])})


async def sign_out(request: Request) -> Response:
    request.app.state.sessions.end(_key(request))
    return JSONResponse({"signed_out": True})


async def sign_out_all(request: Request) -> Response:
    if not request.app.state.sessions.valid(_key(request)):
        return _error(401, "sign in with a link from knowr ui")
    await run_in_threadpool(request.app.state.sessions.end_all)
    return JSONResponse({"signed_out": True})


async def api(request: Request) -> Response:
    if not request.app.state.sessions.valid(_key(request)):
        return _error(401, "sign in with a link from knowr ui")
    path = request.path_params["path"]
    if not any(request.method == method and pattern.fullmatch(path) for method, pattern in ROUTES):
        return _error(404, "the web UI has no such request")
    body = await _body(request)
    if body is None:
        return _error(413, "the request is too large")
    status, data = await run_in_threadpool(_call, request.method, path, urlencode(request.query_params.multi_items()), body)
    return Response(data, status, media_type="application/json")


def _key(request: Request) -> str:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


async def _body(request: Request) -> bytes | None:
    """The request's body, or None if it's over MAX_BODY."""
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_BODY:
            return None
    return data


class _Connection(http.client.HTTPConnection):
    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(os.environ.get("KNOWR_SOCKET", SOCKET))


def _call(method: str, path: str, query: str, body: bytes) -> tuple[int, bytes]:
    """One administration request to the service, and its status and JSON answer."""
    connection = _Connection("localhost", timeout=TIMEOUT)
    url = "/v0/admin/" + quote(path, safe="/") + (f"?{query}" if query else "")
    headers = {"User-Agent": f"knowr-ui/{__version__}", **({"Content-Type": "application/json"} if method == "POST" else {})}
    try:
        connection.request(method, url, body=(body or b"{}") if method == "POST" else None, headers=headers)
        response = connection.getresponse()
        return response.status, response.read()
    except (OSError, http.client.HTTPException):
        return 502, b'{"error": "the knowr service didn\'t answer"}'
    finally:
        connection.close()


def _error(status: int, message: str) -> JSONResponse:
    return JSONResponse({"error": message}, status)


def build_app(sessions: Path) -> ASGIApp:
    app = Starlette(
        routes=[
            Route("/", index),
            Route("/sign-in", sign_in, methods=["POST"]),
            Route("/sign-out", sign_out, methods=["POST"]),
            Route("/sign-out-all", sign_out_all, methods=["POST"]),
            Route("/api/{path:path}", api, methods=["GET", "POST", "DELETE"]),
            Mount("/static", StaticFiles(directory=STATIC)),
        ]
    )
    app.state.sessions = Sessions(sessions)
    return Checks(app)
