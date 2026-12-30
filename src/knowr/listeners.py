"""The API's two listeners, with the checks each makes before an endpoint runs.

Both find who sent a request, and ROUTES says what each route needs. The local socket also takes sign-ins, and serves
administration to users who signed in. The port checks Host, then Origin, before anything else, takes only clients'
tokens, and serves no administration at all."""

import asyncio
import functools
import json
import re
import time
from collections.abc import Callable
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from knowr import access, api, browse, choice, connect, distill, files, hooks, intake, models, users, review, settings
from knowr.activity import LogError
from knowr.agents import AGENTS, WITH_HOOKS
from knowr.allowance import TooMuch
from knowr.ask import AskError
from knowr.callers import ADMIN, ANYONE, NOTHING, USER, Caller
from knowr.children import MCPServer, WebUI
from knowr.clients import ClientError
from knowr.connecting import ConnectingError, Full, Gone
from knowr.devices import DeviceError
from knowr.gate import ReadOnly
from knowr.git import Moved
from knowr.health import HealthError
from knowr.index import IndexBuildError
from knowr.instance import SpaceError
from knowr.links import LinkError
from knowr.passwords import PasswordError, Wait
from knowr.permissions import ASK, COPY, VACUUM, DECIDE, DISTILL, ERASE, SETTINGS, SHARE, TELL, VIEW
from knowr.service import ApiError, Service, log
from knowr.sharing import SharingError
from knowr.worksheets import WorksheetError

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_ERROR = 64 * 1024
"""Bytes of an error's response read for its message."""
HOOK = re.compile(r"/v0/s/[^/]+/hook/([a-z-]+)")
MAX_EVENT = 16 * 1024
"""Bytes read of a hook's event that came without a valid token, enough for a session's start."""
EVENT_WAIT = 5
"""Seconds that such an event has to arrive."""


async def _confirmable(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, (settings.SettingsError, SharingError))
    return JSONResponse({"error": str(error)} | ({"confirm": error.confirm} if error.confirm else {}), error.status)


def _error(status: int, message: str, **extra: Any) -> JSONResponse:
    headers = {"WWW-Authenticate": "Bearer"} if status == 401 else None
    return JSONResponse({"error": message, **extra}, status_code=status, headers=headers)


async def _api_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, ApiError)
    return _error(error.status, str(error))


async def _http_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, HTTPException)
    messages = {404: "there's nothing here", 405: "this method isn't allowed here"}
    return _error(error.status_code, messages.get(error.status_code, str(error.detail)))


async def _rejected(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, intake.SourceRejected)
    problems = [{"rule": problem.rule, "line": problem.line, "field": problem.field} for problem in error.problems]
    return _error(422, str(error), reason=error.reason, problems=problems)


async def _status_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, (distill.DistillError, review.ReviewError))
    return _error(error.status, str(error))


async def _conflict(request: Request, error: Exception) -> JSONResponse:
    return _error(409, str(error))


async def _bad_request(request: Request, error: Exception) -> JSONResponse:
    return _error(400, str(error))


async def _too_many(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, Wait)
    answer = _error(429, str(error), reason=f"wrong-{error.what}")
    answer.headers["Retry-After"] = str(error.seconds)
    return answer


async def _too_much(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, TooMuch)
    answer = _error(429, str(error), reason="too-much")
    answer.headers["Retry-After"] = str(error.seconds)
    return answer


async def _read_only(request: Request, error: Exception) -> JSONResponse:
    return _error(503, str(error), reason="read-only")


async def _full(request: Request, error: Exception) -> JSONResponse:
    return _error(429, str(error))


async def _not_found(request: Request, error: Exception) -> JSONResponse:
    return _error(404, str(error))


async def _server_error(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, (IndexBuildError, files.FileError, LogError, models.ModelError)):
        return _error(500, str(error))
    asked = [place.index.space for place in getattr(request.state, "asked", ()) if not place.read_only] or [getattr(request.state, "space", None)]
    for space in filter(None, asked):
        if (isinstance(error, Moved) and len(asked) == 1) or not space.root.exists():
            return _error(409, f"space {space.name} was just renamed; try again")
    return _error(500, "knowr hit an error; the service log has the details")


EXCEPTION_HANDLERS = {
    settings.SettingsError: _confirmable,
    ApiError: _api_error,
    HTTPException: _http_error,
    intake.SourceRejected: _rejected,
    AskError: _bad_request,
    HealthError: _bad_request,
    choice.ChoiceError: _bad_request,
    browse.BrowseError: _not_found,
    ClientError: _bad_request,
    DeviceError: _bad_request,
    LinkError: _bad_request,
    ConnectingError: _bad_request,
    Full: _full,
    ReadOnly: _read_only,
    Gone: _not_found,
    users.UserError: _bad_request,
    Wait: _too_many,
    TooMuch: _too_much,
    PasswordError: _bad_request,
    SpaceError: _not_found,
    distill.DistillError: _status_error,
    review.ReviewError: _status_error,
    SharingError: _confirmable,
    WorksheetError: _conflict,
    Exception: _server_error,
}


class Guard:
    """Finds who sent a request before anything else runs. On the port, Host and then Origin come first. A request from
    no one gets only what needs nothing, or an error that says how to fix that. An agent's hook gets it as a message for
    the person when a session starts."""

    def __init__(self, app: ASGIApp, service: Service, *, local: bool, hosts: tuple[str, ...]):
        self.app = app
        self.service = service
        self.local = local
        self.hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        headers = Headers(scope=scope)
        if not self.local:
            hosts = headers.getlist("host")
            if len(hosts) != 1 or host_name(hosts[0]) not in self.hosts:
                return await _error(403, "this Host isn't allowed")(scope, receive, send)
            if "origin" in headers:
                return await _error(403, "requests from browsers aren't allowed")(scope, receive, send)
        state = scope.setdefault("state", {})
        state["caller"] = None
        if scope["path"] not in (OPEN_ON_SOCKET if self.local else OPEN_ON_PORT):
            scheme, _, value = headers.get("authorization", "").partition(" ")
            presented = value.strip() if scheme.lower() == "bearer" else ""
            try:
                state["caller"] = await run_in_threadpool(self.service.callers.find, presented, self.local)
            except Exception:
                log.exception("finding who sent a request failed")
                return await _error(500, "knowr can't read who may use it; the service log has the details")(scope, receive, send)
            if state["caller"] is None:
                return await (await self._refuse(scope, receive))(scope, receive, send)
        await self.app(scope, receive, send)

    async def _refuse(self, scope: Scope, receive: Receive) -> Response:
        """The answer to a request with no valid token or sign-in."""
        record: access.Record = scope["state"]["record"]
        hook = HOOK.fullmatch(scope["path"])
        agent = hook[1] if hook and hook[1] in WITH_HOOKS else None
        if agent:
            record.client, record.client_version, record.interface = AGENTS[agent].calls_itself, None, "hook"
        why = self._why(record)
        if agent and scope["method"] == "POST" and (event := await _event(receive)) and (said := hooks.refused(agent, event, why)):
            record.action, record.mode, record.outcome, record.reason = "sign-in", "token", "refused", access.REASONS[401]
            record.text.error = why
            return Response(said, media_type="application/json")
        return _error(401, why)

    def _why(self, record: access.Record) -> str:
        """What's wrong, and what fixes it: a new token for an agent, or signing in for a person."""
        agent = hooks.named(record.client)
        if record.interface in ("mcp", "hook") or (agent and not self.local):
            return f"this agent has no valid token; {connect.apply_command(agent or 'AGENT', self.service.container)} gives it one"
        return "sign in with knowr login, or send a valid token" if self.local else "a valid token is required"


async def _event(receive: Receive) -> str | None:
    """A hook's event, or None if it's too long or takes too long to arrive."""
    body, more = b"", True
    try:
        async with asyncio.timeout(EVENT_WAIT):
            while more and len(body) <= MAX_EVENT:
                message = await receive()
                body += message.get("body") or b""
                more = message["type"] == "http.request" and message.get("more_body", False)
    except TimeoutError:
        return None
    return body.decode("utf-8", "replace") if len(body) <= MAX_EVENT else None


def host_name(value: str) -> str:
    """The host in a Host header, without its port, in lowercase; empty if it's malformed."""
    value = value.strip().lower()
    if value.startswith("["):
        end = value.find("]")
        rest = value[end + 1 :]
        if end < 0 or (rest and not (rest.startswith(":") and rest[1:].isdigit())):
            return ""
        return value[1:end]
    name, colon, port = value.partition(":")
    if colon and not port.isdigit():
        return ""
    return name


class AccessLog:
    """Logs each request, but for the Health page's own: listener, method, path, status, and who sent it. Never headers
    or bodies. Then, once it's answered, adds it to the access log if it's an operation, or if a client sent it."""

    def __init__(self, app: ASGIApp, listener: str, service: Service):
        self.app = app
        self.listener = listener
        self.service = service
        self.logs = service.logs

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)
        record = access.Record(**access.caller(headers.get("user-agent"), headers.get("knowr-session")))
        scope.setdefault("state", {})["record"] = record
        status, sent, came, error = 500, 0, 0, b""
        began = ended = time.monotonic()

        async def counted() -> dict:
            nonlocal sent
            message = await receive()
            sent += _characters(message.get("body"))
            return message

        async def capture(message: dict) -> None:
            nonlocal status, came, error, ended
            if message["type"] == "http.response.start":
                status = message["status"]
            else:
                came += _characters(message.get("body"))
                if status >= 400 and len(error) < MAX_ERROR:
                    error += message.get("body") or b""
            await send(message)
            ended = time.monotonic()

        try:
            await self.app(scope, counted, capture)
        finally:
            caller = scope["state"].get("caller")
            if isinstance(caller, Caller):
                access.sent_by(record, caller)
            if status >= 400 or not scope["path"].startswith(("/v0/admin/health", "/v0/reports")):
                log.info("%s %s %s %d %s", self.listener, scope["method"], repr(scope["path"])[1:-1], status, caller.name if isinstance(caller, Caller) else "-")
            if self._names(record, scope, status, caller):
                record.status, record.duration_ms = status, round((ended - began) * 1000)
                record.input_chars = record.input_chars if record.input_chars is not None else sent or None
                record.output_chars = record.output_chars if record.output_chars is not None else came
                if status >= 400:
                    _refused(record, status, error)
                await run_in_threadpool(self.logs.write, record)

    def _names(self, record: access.Record, scope: Scope, status: int, caller: Caller | None) -> bool:
        """Names what a request did, and returns whether the access log records it. One from a client on the port that
        asks for nothing else, such as what an agent reads when it connects, is a connection."""
        endpoint = getattr(scope.get("endpoint"), "__wrapped__", None)
        if operation := getattr(endpoint, "operation", None):
            action, mode = operation
            record.action, record.mode = record.action or action, record.mode or mode
        elif endpoint is api.mcp_endpoint:
            return False
        elif caller and caller.client and self.listener == "port":
            record.action = "connect"
        elif caller is None and status in (401, 403):
            record.action, record.mode = "sign-in", "token"
        return bool(record.action) and (record.recorded or status >= 400)


def _characters(body: bytes | None) -> int:
    return len(body.decode("utf-8", "ignore")) if body else 0


def _refused(record: access.Record, status: int, body: bytes) -> None:
    """Fills in why a request was refused or failed, from its answer."""
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    found = answer if isinstance(answer, dict) else {}
    reason = str(found.get("reason") or "").replace("_", "-")
    record.outcome = "refused" if status < 500 or reason == "read-only" else "failed"
    record.reason = reason if access.REASON.fullmatch(reason) else access.REASONS.get(status, "invalid" if status < 500 else "error")
    record.text.error = str(found["error"]) if found.get("error") else None


ROUTES: list[tuple[str, str, Callable, str]] = [
    ("GET", "/v0/health", api.health, NOTHING),
    ("GET", "/v0/schema/{name}", api.schema, ANYONE),
    ("GET", "/v0/prompts/{name}", api.prompt, ANYONE),
    ("GET", "/v0/instructions", api.instructions, ANYONE),
    ("GET", "/v0/spaces", api.list_spaces, ANYONE),
    ("GET", "/v0/timezone", api.timezone, ANYONE),
    ("POST", "/v0/reports", api.health_report, ANYONE),
    ("GET", "/v0/vacuum", api.vacuum_file, VACUUM),
    ("GET", "/v0/model", api.show_model, DISTILL),
    ("POST", "/v0/s/{space}/ask", api.ask_endpoint, ASK),
    ("POST", "/v0/s/{space}/hook/{agent}", api.hook_endpoint, ASK),
    ("POST", "/v0/s/{space}/claims", api.claims_endpoint, ASK),
    ("POST", "/v0/s/{space}/tell", api.tell_endpoint, TELL),
    ("POST", "/v0/s/{space}/batch", api.batch_endpoint, VACUUM),
    ("GET", "/v0/s/{space}/origins/{preset}", api.origins_endpoint, VACUUM),
    ("GET", "/v0/s/{space}/queue", api.show_queue, DISTILL),
    ("POST", "/v0/s/{space}/distill", api.distill_endpoint, DISTILL),
    ("GET", "/v0/s/{space}/copy", api.copy_endpoint, COPY),
    ("POST", "/v0/s/{space}/share", api.share_endpoint, SHARE),
    ("POST", "/v0/answer", api.answer_offer, ANYONE),
    ("DELETE", "/v0/client", api.end_client, ANYONE),
]
"""What both listeners serve: each route's method, path, and endpoint, and what a request needs for it."""

SIGN_IN_ROUTES: list[tuple[str, str, Callable, str]] = [
    ("POST", "/v0/sign-in", api.sign_in, NOTHING),
    ("POST", "/v0/setup", api.set_up, NOTHING),
]
"""How a person signs in, which only the socket serves."""

ADMIN_ROUTES: list[tuple[str, str, Callable, str]] = [
    ("GET", "/v0/admin/me", api.show_me, USER),
    ("POST", "/v0/admin/sign-out", api.sign_out, USER),
    ("POST", "/v0/admin/sign-out-all", api.sign_out_all, USER),
    ("POST", "/v0/admin/password", api.change_password, USER),
    ("GET", "/v0/admin/clients", api.list_clients, USER),
    ("POST", "/v0/admin/clients", api.add_client, USER),
    ("POST", "/v0/admin/clients/{client}", api.change_client, USER),
    ("POST", "/v0/admin/clients/{client}/token", api.regenerate_token, USER),
    ("DELETE", "/v0/admin/clients/{client}", api.remove_client, USER),
    ("GET", "/v0/admin/devices", api.list_devices, USER),
    ("POST", "/v0/admin/devices/{device}", api.change_device, USER),
    ("DELETE", "/v0/admin/devices/{device}", api.remove_device, USER),
    ("GET", "/v0/admin/sharing", api.show_sharing, USER),
    ("POST", "/v0/admin/sharing", api.change_sharing, USER),
    ("GET", "/v0/admin/sharing/preview", api.preview_sharing, USER),
    ("POST", "/v0/admin/sharing/spaces", api.new_shared_space, USER),
    ("POST", "/v0/admin/sharing/spaces/{shared}", api.change_shared_space, USER),
    ("DELETE", "/v0/admin/sharing/spaces/{shared}", api.remove_shared_space, USER),
    ("POST", "/v0/admin/sharing/answer", api.answer_linked, ADMIN),
    ("GET", "/v0/admin/links", api.list_links, ADMIN),
    ("POST", "/v0/admin/links", api.add_link, ADMIN),
    ("DELETE", "/v0/admin/links/{link}", api.remove_link, ADMIN),
    ("GET", "/v0/admin/requests", api.count_requests, USER),
    ("POST", "/v0/admin/requests", api.look_at_request, USER),
    ("POST", "/v0/admin/requests/approve", api.approve_request, USER),
    ("POST", "/v0/admin/requests/refuse", api.refuse_request, USER),
    ("GET", "/v0/admin/users", api.list_users, ADMIN),
    ("POST", "/v0/admin/users", api.add_user, ADMIN),
    ("POST", "/v0/admin/users/{user}", api.change_user, ADMIN),
    ("DELETE", "/v0/admin/users/{user}", api.remove_user, ADMIN),
    ("GET", "/v0/admin/spaces", api.list_spaces, USER),
    ("POST", "/v0/admin/spaces", api.new_space, USER),
    ("POST", "/v0/admin/default-space", api.choose_default_space, USER),
    ("GET", "/v0/admin/health", api.show_health, USER),
    ("GET", "/v0/admin/log", api.show_log, ADMIN),
    ("GET", "/v0/admin/log/counts", api.count_log, ADMIN),
    ("GET", "/v0/admin/log/{record}", api.show_logged, ADMIN),
    ("POST", "/v0/admin/health/disconnect", api.disconnect_session, ADMIN),
    ("POST", "/v0/admin/health/retry", api.retry_change, ADMIN),
    ("POST", "/v0/admin/health/{action}", api.control_part, ADMIN),
    ("GET", "/v0/admin/connect", api.show_setups, USER),
    ("POST", "/v0/admin/restart", api.restart_server, ADMIN),
    ("POST", "/v0/admin/read-only", api.switch_read_only, ADMIN),
    ("GET", "/v0/admin/models", api.show_models, ADMIN),
    ("POST", "/v0/admin/models/{name}", api.save_model, ADMIN),
    ("DELETE", "/v0/admin/models/{name}", api.remove_model, ADMIN),
    ("GET", "/v0/admin/vacuum", api.show_vacuum, ADMIN),
    ("POST", "/v0/admin/vacuum", api.save_vacuum, ADMIN),
    ("POST", "/v0/admin/model", api.use_model, ADMIN),
    ("GET", "/v0/admin/search-model", api.show_search_model, USER),
    ("POST", "/v0/admin/search-model", api.use_search_model, ADMIN),
    ("POST", "/v0/admin/search-model/reindex", api.reindex, ADMIN),
    ("GET", "/v0/admin/s/{space}/settings", api.show_settings, SETTINGS),
    ("POST", "/v0/admin/s/{space}/settings", api.save_settings, SETTINGS),
    ("POST", "/v0/admin/s/{space}/rename", api.rename_space, SETTINGS),
    ("POST", "/v0/admin/s/{space}/rebuild", api.rebuild, SETTINGS),
    ("GET", "/v0/admin/s/{space}/defrag", api.show_fragmentation, VIEW),
    ("POST", "/v0/admin/s/{space}/defrag", api.start_defrag, DECIDE),
    ("GET", "/v0/admin/s/{space}/lint", api.lint_space, VIEW),
    ("POST", "/v0/admin/s/{space}/lint/worksheets", api.lint_worksheets, DECIDE),
    ("GET", "/v0/admin/s/{space}/changes", api.list_changes, VIEW),
    ("GET", "/v0/admin/s/{space}/changes/{change}", api.show_change, VIEW),
    ("POST", "/v0/admin/s/{space}/changes/{change}/{action}", api.decide_change, DECIDE),
    ("GET", "/v0/admin/s/{space}/recent", api.recent_changes, VIEW),
    ("POST", "/v0/admin/s/{space}/recheck", api.recheck_changes, DECIDE),
    ("GET", "/v0/admin/s/{space}/browse", api.browse_space, VIEW),
    ("GET", "/v0/admin/s/{space}/browse/page", api.browse_page, VIEW),
    ("GET", "/v0/admin/s/{space}/browse/source", api.browse_source, VIEW),
    ("GET", "/v0/admin/s/{space}/browse/claims/{claim}", api.browse_claim, VIEW),
    ("GET", "/v0/admin/s/{space}/browse/search", api.browse_search, VIEW),
    ("GET", "/v0/admin/s/{space}/browse/disputes", api.browse_disputes, VIEW),
    ("GET", "/v0/admin/s/{space}/used", api.show_uses, VIEW),
    ("POST", "/v0/admin/s/{space}/keywords", api.save_keywords, DECIDE),
    ("POST", "/v0/admin/s/{space}/tell", api.ui_tell, TELL),
    ("POST", "/v0/admin/s/{space}/disputes/{claim}", api.decide_dispute, DECIDE),
    ("POST", "/v0/admin/s/{space}/archive", api.set_archived, DECIDE),
    ("GET", "/v0/admin/s/{space}/erase", api.show_erase, ERASE),
    ("POST", "/v0/admin/s/{space}/erase", api.erase_source, ERASE),
]
"""What only the socket serves, and only to someone who signed in, whatever a client was given."""

PORT_ROUTES: list[tuple[str, str, Callable, str]] = [
    *((method, "/mcp", api.mcp_endpoint, ANYONE) for method in ("GET", "POST", "DELETE")),
    ("POST", "/v0/connect", api.ask_to_connect, NOTHING),
    ("POST", "/v0/connect/tokens", api.pick_up_tokens, NOTHING),
]
"""What only the port serves: MCP, and how a device asks to connect and picks up its tokens."""

OPEN_ON_PORT, OPEN_ON_SOCKET = (frozenset(path for _, path, _, need in ROUTES + more if need == NOTHING) for more in (PORT_ROUTES, SIGN_IN_ROUTES))
"""What answers a request from no one, on each listener."""


READING = frozenset({
    ("POST", "/v0/reports"),
    ("POST", "/v0/s/{space}/ask"),
    ("POST", "/v0/s/{space}/hook/{agent}"),
    ("POST", "/v0/s/{space}/claims"),
    ("POST", "/mcp"),
    ("DELETE", "/mcp"),
    ("POST", "/v0/sign-in"),
    ("POST", "/v0/setup"),
    ("POST", "/v0/admin/sign-out"),
    ("POST", "/v0/admin/sign-out-all"),
    ("POST", "/v0/admin/health/disconnect"),
    ("POST", "/v0/admin/restart"),
    ("POST", "/v0/admin/read-only"),
})  # fmt: skip
"""The routes that work in read-only mode, besides every GET: questions, what watchers report, signing in and out, setup
for someone who lost their password, and the mode's own switch. MCP's tools call the other routes."""


def _checked(method: str, path: str, endpoint: Callable, need: str, user: bool) -> Route:
    """A route, whose endpoint runs once the request has what it needs. user leaves out clients. A request that can write
    goes through the service's gate, once all of it has arrived."""
    writes = method != "GET" and (method, path) not in READING

    @functools.wraps(endpoint)
    async def checked(request: Request) -> Response:
        api.check(request, need, user=user)
        if not writes:
            return await endpoint(request)
        gate = request.app.state.service.gate
        gate.check()
        if need != NOTHING:
            await api.receive(request, api.MAX_SHARED if need == SHARE else api.MAX_BODY)
        with gate:
            return await endpoint(request)

    return Route(path, checked, methods=[method])


def build_app(service: Service, *, local: bool, hosts: tuple[str, ...] = LOCAL_HOSTS, mcp: "MCPServer | None" = None, ui: "WebUI | None" = None) -> ASGIApp:
    """The API for one listener."""
    routes = [_checked(*route, user=False) for route in ROUTES + (SIGN_IN_ROUTES if local else PORT_ROUTES)]
    if local:
        routes += [_checked(*route, user=True) for route in ADMIN_ROUTES]
    app = Starlette(routes=routes, exception_handlers=EXCEPTION_HANDLERS)
    app.state.service = service
    app.state.mcp = mcp
    app.state.ui = ui
    return AccessLog(Guard(app, service, local=local, hosts=hosts), "socket" if local else "port", service)
