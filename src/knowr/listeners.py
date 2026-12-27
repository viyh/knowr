"""The API's two listeners, with the checks each makes before an endpoint runs.

The local socket needs no token and also serves administration. The port checks Host, then Origin, then a token on every
request except /v0/health, and serves no administration at all."""

import json
import time
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from knowr import access, api, browse, choice, distill, files, intake, members, review, settings
from knowr.activity import LogError
from knowr.ask import AskError
from knowr.children import Adapter, WebUI
from knowr.health import HealthError
from knowr.index import IndexBuildError
from knowr.instance import SpaceError
from knowr.service import LOCAL, ApiError, Caller, Service, log
from knowr.tokens import TokenError, TokenStore
from knowr.worksheets import WorksheetError

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
MAX_ERROR = 64 * 1024
"""Bytes of an error's response read for its message."""


async def _settings_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, settings.SettingsError)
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
    return _error(error.status, error.message)


async def _conflict(request: Request, error: Exception) -> JSONResponse:
    return _error(409, str(error))


async def _bad_request(request: Request, error: Exception) -> JSONResponse:
    return _error(400, str(error))


async def _not_found(request: Request, error: Exception) -> JSONResponse:
    return _error(404, str(error))


async def _server_error(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, (IndexBuildError, files.FileError, LogError)):
        return _error(500, str(error))
    return _error(500, "knowr hit an error; the service log has the details")


EXCEPTION_HANDLERS = {
    settings.SettingsError: _settings_error,
    ApiError: _api_error,
    HTTPException: _http_error,
    intake.SourceRejected: _rejected,
    AskError: _bad_request,
    HealthError: _bad_request,
    choice.ChoiceError: _bad_request,
    browse.BrowseError: _not_found,
    TokenError: _bad_request,
    SpaceError: _not_found,
    distill.DistillError: _status_error,
    review.ReviewError: _status_error,
    WorksheetError: _conflict,
    Exception: _server_error,
}


class LocalCaller:
    """Marks every request on the socket as local administration."""

    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            scope.setdefault("state", {})["caller"] = LOCAL
        await self.app(scope, receive, send)


class Guard:
    """The port's checks, in order: Host, then Origin, then the token. Only /v0/health needs no token."""

    def __init__(self, app: ASGIApp, tokens: TokenStore, hosts: tuple[str, ...]):
        self.app = app
        self.tokens = tokens
        self.hosts = hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        if len(hosts) != 1 or host_name(hosts[0]) not in self.hosts:
            return await _error(403, "this Host isn't allowed")(scope, receive, send)
        if "origin" in headers:
            return await _error(403, "requests from browsers aren't allowed")(scope, receive, send)
        if scope["path"] != "/v0/health":
            scheme, _, value = headers.get("authorization", "").partition(" ")
            token = None
            if scheme.lower() == "bearer":
                try:
                    token = await run_in_threadpool(self.tokens.verify, value.strip())
                except Exception:
                    log.exception("checking a token failed")
                    return await _error(500, "knowr can't read its tokens; the service log has the details")(scope, receive, send)
            if token is None:
                return await _error(401, "a valid token is required")(scope, receive, send)
            scope.setdefault("state", {})["caller"] = Caller(token=token)
        await self.app(scope, receive, send)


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
    """Logs each request, but for the Health page's own: listener, method, path, status, and token name. Never headers
    or bodies. Then, once it's answered, adds it to the access log if it's an operation, or if a token sent it."""

    def __init__(self, app: ASGIApp, listener: str, logs: access.Log):
        self.app = app
        self.listener = listener
        self.logs = logs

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
            record.token = caller.token.name if isinstance(caller, Caller) and caller.token else None
            if caller is not None:
                record.client_id = access.client_id(record.client, record.token or members.LOCAL)
            if status >= 400 or not scope["path"].startswith("/v0/admin/health"):
                log.info("%s %s %s %d %s", self.listener, scope["method"], repr(scope["path"])[1:-1], status, record.token or "-")
            if self._names(record, scope, status):
                record.status, record.duration_ms = status, round((ended - began) * 1000)
                record.input_chars = record.input_chars if record.input_chars is not None else sent or None
                record.output_chars = record.output_chars if record.output_chars is not None else came
                if status >= 400:
                    _refused(record, status, error)
                await run_in_threadpool(self.logs.write, record)

    def _names(self, record: access.Record, scope: Scope, status: int) -> bool:
        """Names what a request did, and returns whether the access log records it. One with a token that asks for nothing
        else, such as what an agent reads when it connects, is a connection, so the log has every use of a token."""
        endpoint = scope.get("endpoint")
        if operation := getattr(endpoint, "operation", None):
            action, mode = operation
            record.action, record.mode = record.action or action, record.mode or mode
        elif endpoint is api.mcp_endpoint:
            return False
        elif record.token:
            record.action = "connect"
        elif self.listener == "port" and status in (401, 403):
            record.action, record.mode = "sign-in", "token"
        return bool(record.action)


def _characters(body: bytes | None) -> int:
    return len(body.decode("utf-8", "ignore")) if body else 0


def _refused(record: access.Record, status: int, body: bytes) -> None:
    """Fills in why a request was refused or failed, from its answer."""
    record.outcome = "refused" if status < 500 else "failed"
    try:
        answer = json.loads(body)
    except ValueError:
        answer = None
    found = answer if isinstance(answer, dict) else {}
    reason = str(found.get("reason") or "").replace("_", "-")
    record.reason = reason if access.REASON.fullmatch(reason) else access.REASONS.get(status, "invalid" if status < 500 else "error")
    record.text.error = str(found["error"]) if found.get("error") else None


def build_app(service: Service, *, local: bool, hosts: tuple[str, ...] = LOCAL_HOSTS, adapter: "Adapter | None" = None, ui: "WebUI | None" = None) -> ASGIApp:
    """The API for one listener. Administration routes exist only on the socket's app, and /mcp only on the port's."""
    routes = [
        Route("/v0/health", api.health),
        Route("/v0/schema/{name}", api.schema),
        Route("/v0/instructions", api.instructions),
        Route("/v0/s/{space}/ask", api.ask_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/tell", api.tell_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/batch", api.batch_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/origins/{tool}", api.origins_endpoint),
        Route("/v0/s/{space}/claims", api.claims_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/distill", api.distill_endpoint, methods=["POST"]),
    ]
    if local:
        routes += [
            Route("/v0/admin/spaces", api.list_spaces),
            Route("/v0/admin/spaces", api.new_space, methods=["POST"]),
            Route("/v0/admin/timezone", api.timezone),
            Route("/v0/admin/health", api.show_health),
            Route("/v0/admin/log", api.show_log),
            Route("/v0/admin/log/{record}", api.show_logged),
            Route("/v0/admin/health/reports", api.health_report, methods=["POST"]),
            Route("/v0/admin/health/disconnect", api.disconnect_session, methods=["POST"]),
            Route("/v0/admin/health/again", api.try_again, methods=["POST"]),
            Route("/v0/admin/health/{action}", api.control_part, methods=["POST"]),
            Route("/v0/admin/connect", api.show_setups),
            Route("/v0/admin/restart", api.restart_server, methods=["POST"]),
            Route("/v0/admin/models", api.show_models),
            Route("/v0/admin/models/{name}", api.save_model, methods=["POST"]),
            Route("/v0/admin/models/{name}", api.remove_model, methods=["DELETE"]),
            Route("/v0/admin/vacuum", api.show_vacuum),
            Route("/v0/admin/vacuum", api.save_vacuum, methods=["POST"]),
            Route("/v0/admin/vacuum/file", api.vacuum_file),
            Route("/v0/admin/s/{space}/settings", api.show_settings),
            Route("/v0/admin/s/{space}/settings", api.save_settings, methods=["POST"]),
            Route("/v0/admin/model", api.show_model),
            Route("/v0/admin/model", api.use_model, methods=["POST"]),
            Route("/v0/admin/search-model", api.show_search_model),
            Route("/v0/admin/search-model", api.use_search_model, methods=["POST"]),
            Route("/v0/admin/search-model/reindex", api.reindex, methods=["POST"]),
            Route("/v0/admin/s/{space}/rebuild", api.rebuild, methods=["POST"]),
            Route("/v0/admin/s/{space}/defrag", api.show_fragmentation),
            Route("/v0/admin/s/{space}/defrag", api.start_defrag, methods=["POST"]),
            Route("/v0/admin/s/{space}/lint", api.lint_space),
            Route("/v0/admin/s/{space}/lint/worksheets", api.lint_worksheets, methods=["POST"]),
            Route("/v0/admin/s/{space}/changes", api.list_changes),
            Route("/v0/admin/s/{space}/changes/{change}", api.show_change),
            Route("/v0/admin/s/{space}/changes/{change}/{action}", api.decide_change, methods=["POST"]),
            Route("/v0/admin/s/{space}/recent", api.recent_changes),
            Route("/v0/admin/s/{space}/recheck", api.recheck_changes, methods=["POST"]),
            Route("/v0/admin/s/{space}/browse", api.browse_space),
            Route("/v0/admin/s/{space}/browse/page", api.browse_page),
            Route("/v0/admin/s/{space}/used", api.show_uses),
            Route("/v0/admin/s/{space}/keywords", api.save_keywords, methods=["POST"]),
            Route("/v0/admin/s/{space}/browse/source", api.browse_source),
            Route("/v0/admin/s/{space}/browse/claims/{claim}", api.browse_claim),
            Route("/v0/admin/s/{space}/browse/search", api.browse_search),
            Route("/v0/admin/s/{space}/browse/disputes", api.browse_disputes),
            Route("/v0/admin/s/{space}/tell", api.ui_tell, methods=["POST"]),
            Route("/v0/admin/s/{space}/disputes/{claim}", api.decide_dispute, methods=["POST"]),
            Route("/v0/admin/s/{space}/archive", api.set_archived, methods=["POST"]),
            Route("/v0/admin/s/{space}/erase", api.show_erase),
            Route("/v0/admin/s/{space}/erase", api.erase_source, methods=["POST"]),
            Route("/v0/admin/ui/link", api.ui_link, methods=["POST"]),
            Route("/v0/admin/ui/sign-in", api.ui_sign_in, methods=["POST"]),
            Route("/v0/admin/tokens", api.list_tokens),
            Route("/v0/admin/tokens", api.create_token, methods=["POST"]),
            Route("/v0/admin/tokens/{name}", api.revoke_token, methods=["DELETE"]),
            Route("/v0/admin/members", api.list_members),
            Route("/v0/admin/members/{member}", api.set_member, methods=["POST"]),
            Route("/v0/admin/members/{member}", api.revoke_member, methods=["DELETE"]),
        ]
    else:
        routes.append(Route("/mcp", api.mcp_endpoint, methods=["GET", "POST", "DELETE"]))
    app = Starlette(routes=routes, exception_handlers=EXCEPTION_HANDLERS)
    app.state.service = service
    app.state.adapter = adapter
    app.state.ui = ui
    inner: ASGIApp = LocalCaller(app) if local else Guard(app, service.tokens, hosts)
    return AccessLog(inner, "socket" if local else "port", service.logs)
