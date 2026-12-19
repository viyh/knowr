"""The knowr service: one HTTP API on two listeners.

The local socket needs no token and also serves administration. The port checks Host, then Origin,
then a token on every request except /v0/health, and serves no administration at all. When the knowr-mcp
package is installed, the port also serves MCP at /mcp, behind the same checks, by passing each request to the
adapter, which runs as a child process on its own socket.
"""

import asyncio
import contextlib
import json
import logging
import http.client
import os
import re
import shutil
import signal
import socket
import stat
import subprocess
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from starlette.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route
from starlette.types import ASGIApp, Receive, Scope, Send

from knowr import __version__, digest, files, intake, lint, members, review, settle
from knowr.ask import Answer, AskError, answer, summary
from knowr.index import Index, IndexBuildError
from knowr.instance import DEFAULT_SPACE, Instance, Space, SpaceError, current_timezone, use_timezone
from knowr.tokens import BOOTSTRAP, TOKEN, Token, TokenError, TokenStore
from knowr.worksheets import INSTRUCTIONS as INTERPRET, WorksheetError, Worksheets

log = logging.getLogger("knowr.service")

SOCKET = "/run/knowr/knowr.sock"
PORT = 8765
SINCE = re.compile(r"([1-9][0-9]{0,4})([hdw])")
MAX_BODY = 8 * 1024 * 1024
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "worksheet", "instructions")
LOCAL_CHANNELS = ("cli", "mcp", "vacuum", "share")
NETWORK_CHANNELS = ("http", "mcp", "vacuum", "share")
DEFAULT_PATH_SPACE = "_"
UPKEEP_INTERVAL = 300.0
MAX_BATCH = 500
ORIGIN_FIELDS = {
    "tool": (str,),
    "source": (str,),
    "path": (str,),
    "project": (str,),
    "memory": (dict,),
    "modified_at": (str,),
    "kind": (str,),
    "deleted": (bool,),
}
INSTRUCTIONS = (
    "knowr is the knowledge base for this space. Call ask before working on a topic, with synonyms and related "
    "terms in the query; call it with no query to see what the space covers. When you learn something durable "
    "(a fact, decision, preference, procedure, or change in status), call tell with the text. To turn pending inputs "
    "into claims, call digest, fill in the worksheet it returns, and call digest again with the operations. People "
    "approve risky changes; agents can't."
)


class StartError(Exception):
    """A reason the service can't start."""


class ApiError(Exception):
    """A request the API refuses, with its HTTP status."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


@dataclass(frozen=True)
class Caller:
    """Who is calling: local administration over the socket, or a verified network token."""

    local: bool = False
    token: Token | None = None

    def can_read(self, space: str) -> bool:
        return self.local or (self.token is not None and self.token.can_read(space))

    def can_write(self, space: str) -> bool:
        return self.local or (self.token is not None and self.token.can_write(space))


LOCAL = Caller(local=True)


class Service:
    """The instance, its token store, and one index per space, shared by both listeners."""

    def __init__(self, instance: Instance, tokens: TokenStore):
        self.instance = instance
        self.tokens = tokens
        self._indexes: dict[str, Index] = {}
        self._lock = threading.Lock()
        self.worksheets = Worksheets()

    def space(self, name: str, caller: Caller, *, write: bool = False) -> Space:
        """The named space, if the caller may use it; a space a token can't read looks like one that doesn't exist.
        _ names the caller's default space."""
        if name == DEFAULT_PATH_SPACE:
            name = self.default_space(caller)
        if not caller.can_read(name):
            raise SpaceError(f"there's no space named {name!r}")
        if write and not caller.can_write(name):
            raise ApiError(403, f"this token can only read space {name}")
        return self.instance.space(name)

    def claims(self, space: Space, ids: list[str]) -> list[dict]:
        """The current text of each claim named that the space has, in the order asked."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute(
                "SELECT claim_id, page, text FROM fact_claim_version WHERE status = 'current' AND recorded_to IS NULL AND list_contains(?, claim_id)",
                [ids],
            ).fetchall()
        found = {row[0]: {"claim": row[0], "page": row[1], "text": row[2]} for row in rows}
        return [found[claim] for claim in ids if claim in found]

    def default_space(self, caller: Caller) -> str:
        """The space a request that names none uses: over the socket, me; for a token, its only space, or me if it
        can read it."""
        if caller.token is None or DEFAULT_SPACE in caller.token.spaces:
            return DEFAULT_SPACE
        if len(caller.token.spaces) == 1:
            return caller.token.spaces[0]
        raise ApiError(400, f"name a space: this token can use {', '.join(caller.token.spaces)}")

    def create_space(self, name: str, description: str | None, team: bool) -> Space:
        with self._lock:
            return self.instance.create_space(name, description, team)

    def index(self, space: Space) -> Index:
        with self._lock:
            index = self._indexes.get(space.name)
            if index is None:
                index = self._indexes[space.name] = Index(space)
            return index

    def ask(
        self, space: Space, query: str | None, page: str | None, map: bool, budget: int | None, min_terms: int = 1, as_of: str | None = None
    ) -> Answer:
        return answer(self.index(space), query, page=page, map=map, budget=budget, min_terms=min_terms, as_of=as_of)

    def origins(self, space: Space, tool: str, merged: bool = False) -> dict[str, dict]:
        """The latest input from each origin path of a tool, by origin path: the one no later input names as previous,
        and of two received at the same time, the one still waiting, since older waiting versions are dropped. With
        merged, the latest of those on main."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute(
                f"""
                SELECT r.origin_path, r.sha256, r.path, r.status, r.received_at, r.origin_source, r.origin_project, r.origin_deleted
                FROM raw_input r LEFT JOIN (SELECT DISTINCT origin_previous FROM raw_input) n ON n.origin_previous = r.path
                WHERE r.origin_tool = ? AND r.origin_path IS NOT NULL {"AND r.status = 'merged'" if merged else ""}
                QUALIFY row_number() OVER (
                    PARTITION BY r.origin_path ORDER BY n.origin_previous IS NOT NULL, CAST(r.received_at AS TIMESTAMPTZ) DESC, r.status = 'merged', r.path DESC
                ) = 1
                ORDER BY r.origin_path
                """,
                [tool],
            ).fetchall()
        return {
            row[0]: {
                "path": row[0], "sha256": row[1], "input": row[2], "status": row[3], "received_at": row[4],
                "source": row[5], "project": row[6], "deleted": row[7],
            }  # fmt: skip
            for row in rows
        }

    def batch(self, space: Space, items: list[intake.Item], client: str | None, token: str | None) -> dict:
        """Stores a batch from the vacuum, pointing each changed file's origin at its latest version on main (none
        when that records its deletion), drops older versions that are still waiting, then merges records of
        deleted files."""
        latest: dict[tuple[str, str], str] = {}
        for tool in sorted({item.origin["tool"] for item in items if item.origin}):
            for path, row in self.origins(space, tool, merged=True).items():
                if not row["deleted"]:
                    latest[(tool, path)] = row["input"]
        items = [
            intake.Item(item.text, item.media_type, item.note, {**item.origin, "previous": latest.get((item.origin["tool"], item.origin["path"]))})
            if item.origin
            else item
            for item in items
        ]
        budget = space.config["tell"]["worksheet_budget"]
        result = intake.tell_batch(space, items, channel="vacuum", budget=budget, client=client, token=token)
        self.close_superseded(space, frozenset(entry["receipt"]["input"] for entry in result["results"] if entry and entry["status"] == "stored"))
        return result

    def close_superseded(self, space: Space, newest: frozenset[str] = frozenset()) -> None:
        """Drops older versions that are still waiting, then merges what only records deleted files."""
        for line in review.close_superseded(space, newest):
            log.info("superseded: space %s: %s", space.name, line)
        for line in review.merge_deletions(space):
            log.info("deletions: space %s: %s", space.name, line)

    def worksheet(self, space: Space, proposal: str | None) -> dict:
        sheet = digest.worksheet(self.index(space), self.worksheets, proposal)
        if sheet is None:
            return {"schema": "knowr.digest/0", "status": "idle", "pending": 0}
        return sheet.document

    def submit(self, space: Space, submission: dict, agent: str | None) -> dict:
        worksheet_id = submission.get("worksheet")
        if not isinstance(worksheet_id, str):
            raise ApiError(400, "worksheet is required, as the worksheet's ID")
        return digest.submit(space, self.index(space), self.worksheets, worksheet_id, submission, agent)

    def refresh(self, space: Space) -> None:
        try:
            self.index(space).refresh()
        except Exception:
            log.exception("refreshing the index for space %s failed", space.name)

    def warm(self) -> None:
        """Drops older versions of inputs that are still waiting, then brings every space's index up to date, so
        the first ask doesn't wait for it."""
        for name in self.instance.space_names():
            try:
                space = self.instance.space(name)
            except SpaceError:
                continue
            try:
                self.close_superseded(space)
            except Exception:
                log.exception("dropping superseded inputs in space %s failed", space.name)
            self.refresh(space)

    def instructions(self, caller: Caller, spaces: bool = True) -> str:
        """The MCP server instructions, then one summary line for each space the caller can read, unless `spaces` is
        off."""
        lines = []
        for name in self.instance.space_names() if spaces else ():
            if not caller.can_read(name):
                continue
            try:
                line = summary(self.index(self.instance.space(name)))
            except Exception:
                log.exception("summarizing space %s failed", name)
                continue
            if line:
                lines.append(line)
        return INSTRUCTIONS + ("\n\n" + "\n".join(lines) if lines else "")

    def spaces(self) -> list[dict]:
        result = []
        for name in self.instance.space_names():
            config = self.instance.space(name).config
            result.append({"name": name, "description": " ".join(config["description"].split())})
        return result

    def upkeep(self) -> None:
        """One round of upkeep in every space: disputes settled by time, and held proposals past hold_expires."""
        for name in self.instance.space_names():
            try:
                space = self.instance.space(name)
                done = settle.upkeep(space, self.index(space))
            except Exception:
                log.exception("upkeep in space %s failed", name)
                continue
            if done["settled"] or done["expired"]:
                self.refresh(space)

    def keep_up(self, stop: threading.Event, interval: float) -> None:
        """Runs upkeep every interval until stop is set."""
        while not stop.wait(interval):
            self.upkeep()

    def close(self) -> None:
        with self._lock:
            for index in self._indexes.values():
                index.close()
            self._indexes.clear()


# Endpoints


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


async def schema(request: Request) -> JSONResponse:
    name = request.path_params["name"]
    if name not in SCHEMAS:
        raise ApiError(404, f"there's no schema named {name!r}; there are {', '.join(SCHEMAS)}")
    if name == "instructions":
        return JSONResponse({"instructions": INTERPRET, "text": files.instructions()})
    return JSONResponse(files.schema(name))


async def instructions(request: Request) -> JSONResponse:
    service, caller = _context(request)
    spaces = request.query_params.get("spaces", "all")
    if spaces not in ("all", "none"):
        raise ApiError(400, "spaces must be all or none")
    return JSONResponse({"instructions": await run_in_threadpool(service.instructions, caller, spaces == "all")})


async def ask_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    fields = {"query": (str,), "page": (str,), "map": (bool,), "budget": (int,), "min_terms": (int,), "as_of": (str,)}
    body = _fields(await _body(request), fields)
    space = service.space(request.path_params["space"], caller)
    found = await run_in_threadpool(
        service.ask, space, body.get("query"), body.get("page"), bool(body.get("map")), body.get("budget"), body.get("min_terms", 1), body.get("as_of")
    )
    return JSONResponse({"text": found.text, "found": found.found})


async def tell_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    fields = {"input": (str,), "note": (str,), "media_type": (str,), "channel": (str,), "client": (str,), "confirm_personal_data": (bool,)}
    body = _fields(await _body(request), fields)
    if body.get("input") is None:
        raise ApiError(400, "input is required")
    channels = LOCAL_CHANNELS if caller.local else NETWORK_CHANNELS
    channel = body.get("channel") or channels[0]
    if channel not in channels:
        raise ApiError(400, f"channel must be one of {', '.join(channels)}")
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    space = service.space(request.path_params["space"], caller, write=True)
    receipt = await run_in_threadpool(
        lambda: intake.tell(
            space,
            body["input"],
            channel=channel,
            client=client,
            token=caller.token.name if caller.token else None,
            note=body.get("note"),
            media_type=body.get("media_type") or "text/markdown",
            confirm_personal_data=bool(body.get("confirm_personal_data")),
        )
    )
    return JSONResponse(receipt, background=BackgroundTask(service.refresh, space))


async def batch_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"inputs": (list,), "client": (str,)})
    inputs = body.get("inputs")
    if not inputs:
        raise ApiError(400, "inputs must be a list of at least one input")
    if len(inputs) > MAX_BATCH:
        raise ApiError(400, f"a batch holds at most {MAX_BATCH} inputs")
    items = []
    for number, entry in enumerate(inputs, start=1):
        where = f"input {number}: "
        entry = _fields(entry, {"input": (str,), "media_type": (str,), "note": (str,), "origin": (dict,)}, where)
        if entry.get("input") is None:
            raise ApiError(400, f"{where}input is required")
        origin = entry.get("origin")
        if origin is not None:
            _fields(origin, ORIGIN_FIELDS, f"{where}origin: ")
            for key in ("tool", "source", "path"):
                if not origin.get(key):
                    raise ApiError(400, f"{where}origin: {key} is required")
        items.append(intake.Item(entry["input"], entry.get("media_type") or "text/markdown", entry.get("note"), origin))
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    space = service.space(request.path_params["space"], caller, write=True)
    token = caller.token.name if caller.token else None
    result = await run_in_threadpool(service.batch, space, items, client, token)
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


async def digest_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = await _body(request)
    if not isinstance(body, dict):
        raise ApiError(400, "the body must be a JSON object")
    agent = body.pop("agent", None)
    if agent is not None and not isinstance(agent, str):
        raise ApiError(400, "agent must be a string")
    if not caller.local:
        agent = " ".join(part for part in (caller.token.name if caller.token else None, agent) if part) or None
    if "operations" not in body and "worksheet" not in body:
        body = _fields(body, {"proposal": (str,)})
        space = service.space(request.path_params["space"], caller, write=True)
        return JSONResponse(await run_in_threadpool(service.worksheet, space, body.get("proposal")))
    space = service.space(request.path_params["space"], caller, write=True)
    result = await run_in_threadpool(service.submit, space, body, agent)
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


async def claims_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"ids": (list,)})
    ids = body.get("ids")
    if not ids or len(ids) > 100 or not all(isinstance(claim, str) for claim in ids):
        raise ApiError(400, "ids must be a list of 1 to 100 claim IDs")
    space = service.space(request.path_params["space"], caller)
    found = await run_in_threadpool(service.claims, space, ids)
    have = {claim["claim"] for claim in found}
    return JSONResponse({"claims": found, "missing": [claim for claim in ids if claim not in have]})


async def origins_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    tool = request.path_params["tool"]
    origins = await run_in_threadpool(service.origins, space, tool)
    return JSONResponse({"tool": tool, "origins": list(origins.values())})


async def timezone(request: Request) -> JSONResponse:
    """The time zone the service uses, so its watchers date things the same way."""
    _context(request)
    return JSONResponse({"timezone": current_timezone()})


async def list_spaces(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse({"spaces": await run_in_threadpool(service.spaces)})


async def new_space(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"name": (str,), "description": (str,), "team": (bool,)})
    if body.get("name") is None:
        raise ApiError(400, "name is required")
    description = body.get("description")
    if description is not None and not 0 < len(description.strip()) <= 500:
        raise ApiError(400, "description must be 1 to 500 characters")
    try:
        space = await run_in_threadpool(service.create_space, body["name"], description, bool(body.get("team")))
    except SpaceError as error:
        raise ApiError(409 if "already" in str(error) else 400, str(error)) from None
    return JSONResponse({"name": space.name, "description": " ".join(space.config["description"].split()), "team": bool(body.get("team"))})


async def rebuild(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    await run_in_threadpool(service.index(space).rebuild)
    return JSONResponse({"space": space.name, "rebuilt": True})


async def lint_space(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    found = await run_in_threadpool(lint.lint, space, service.index(space))
    return JSONResponse({"space": space.name, "findings": [{"code": item.code, "path": item.path, "line": item.line, "message": item.message} for item in found]})


async def lint_worksheets(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    receipts = await run_in_threadpool(lint.open_worksheets, space, service.index(space))
    return JSONResponse({"space": space.name, "proposals": receipts})


async def list_proposals(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    return JSONResponse({"space": space.name, "proposals": await run_in_threadpool(review.summary, space.repo)})


async def show_proposal(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    return JSONResponse(await run_in_threadpool(review.detail, space.repo, request.path_params["proposal"]))


async def decide_proposal(request: Request) -> JSONResponse:
    service, caller = _context(request)
    action = request.path_params["action"]
    body = _fields(await _body(request), {"by": (str,), "reason": (str,), "head": (str,), "redo": (bool,)})
    space = service.space(request.path_params["space"], caller, write=True)
    proposal, head = request.path_params["proposal"], body.get("head")
    by = body.get("by") or "owner"
    if action == "revert":
        result = await run_in_threadpool(review.revert, space, proposal, by, body.get("reason") or "", bool(body.get("redo")))
        result["status"] = "reverted"
    elif action == "accept":
        merged = await run_in_threadpool(review.accept, space, proposal, by, head)
        result = {"proposal": proposal, "status": "merged", "commit": merged.commit, "pages": merged.pages}
    elif action == "reject":
        commit = await run_in_threadpool(review.reject, space, proposal, by, body.get("reason") or "", head)
        result = {"proposal": proposal, "status": "rejected", "commit": commit}
    elif action == "redo":
        await run_in_threadpool(review.redo, space, proposal, head)
        result = {"proposal": proposal, "status": "pending"}
    else:
        raise ApiError(404, "the actions are accept, reject, redo, and revert")
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


async def recent_proposals(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = service.space(request.path_params["space"], caller)
    since = request.query_params.get("since") or "7d"
    match = SINCE.fullmatch(since)
    if match is None:
        raise ApiError(400, "since is a number of hours, days, or weeks, such as 12h, 7d, or 2w")
    hours = int(match[1]) * {"h": 1, "d": 24, "w": 168}[match[2]]
    start = datetime.now().astimezone() - timedelta(hours=hours)
    return JSONResponse({"space": space.name, "since": start.isoformat(), "proposals": await run_in_threadpool(review.recent, space.repo, start)})


async def recheck_proposals(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"dry_run": (bool,)})
    space = service.space(request.path_params["space"], caller, write=True)
    dry_run = bool(body.get("dry_run"))
    results = await run_in_threadpool(digest.recheck, space, dry_run)
    return JSONResponse({"space": space.name, "dry_run": dry_run, "proposals": results}, background=BackgroundTask(service.refresh, space))


async def list_tokens(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse({"tokens": await run_in_threadpool(service.tokens.list)})


async def create_token(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"name": (str,), "spaces": (list,), "scope": (str,)})
    name, scope = body.get("name"), body.get("scope")
    spaces = body.get("spaces") or [DEFAULT_SPACE]
    if name is None or scope is None:
        raise ApiError(400, "name and scope are required")
    if not all(isinstance(space, str) for space in spaces):
        raise ApiError(400, "spaces must be a list of space names")
    for space in spaces:
        service.space(space, caller)
    token = await run_in_threadpool(service.tokens.create, name, spaces, scope)
    return JSONResponse({"name": name, "token": token, "spaces": sorted(set(spaces)), "scope": scope})


async def list_members(request: Request) -> JSONResponse:
    service, _ = _context(request)
    table = await run_in_threadpool(members.load, service.instance.members_file)
    tokens = await run_in_threadpool(service.tokens.list)
    names = sorted(set(table) | {token["member"] for token in tokens})
    listed = [{"member": name, "priority": table.get(name, 0), "tokens": sorted(t["name"] for t in tokens if t["member"] == name)} for name in names]
    return JSONResponse({"members": listed})


async def set_member(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"priority": (int, type(None))})
    if "priority" not in body or isinstance(body["priority"], bool):
        raise ApiError(400, "priority is required: a number, or null to remove the member from members.yaml")
    name = request.path_params["member"]
    try:
        await run_in_threadpool(members.set_priority, service.instance.members_file, name, body["priority"])
    except members.MemberError as error:
        raise ApiError(400, str(error)) from None
    return JSONResponse({"member": name, "priority": body["priority"] or 0})


async def revoke_member(request: Request) -> JSONResponse:
    service, _ = _context(request)
    member = request.path_params["member"]
    revoked = await run_in_threadpool(service.tokens.revoke_member, member)
    return JSONResponse({"member": member, "revoked": revoked})


async def revoke_token(request: Request) -> JSONResponse:
    service, _ = _context(request)
    name = request.path_params["name"]
    await run_in_threadpool(service.tokens.revoke, name)
    return JSONResponse({"name": name, "revoked": True})


MCP_REQUEST_HEADERS = ("authorization", "content-type", "accept", "user-agent", "mcp-session-id", "mcp-protocol-version", "last-event-id")
MCP_RESPONSE_HEADERS = ("content-type", "mcp-session-id", "mcp-protocol-version", "allow")


async def mcp_endpoint(request: Request) -> Response:
    adapter: Adapter | None = request.app.state.adapter
    if adapter is None:
        raise ApiError(404, "MCP over HTTP is off: the knowr-mcp package isn't installed")
    body = await _raw_body(request)
    headers = {name: value for name in MCP_REQUEST_HEADERS if (value := request.headers.get(name)) is not None}
    try:
        status, answer_headers, data = await run_in_threadpool(adapter.forward, request.method, headers, body)
    except OSError:
        log.exception("passing a request to the MCP adapter failed")
        raise ApiError(502, "the MCP adapter isn't answering; the service log has the details") from None
    kept = {name: value for name, value in answer_headers if name.lower() in MCP_RESPONSE_HEADERS}
    return Response(data, status, headers=kept)


def _context(request: Request) -> tuple[Service, Caller]:
    caller = request.state.caller
    if not isinstance(caller, Caller):
        raise RuntimeError("no caller on the request")
    return request.app.state.service, caller


async def _body(request: Request) -> Any:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "send the request body as application/json")
    try:
        return json.loads(await _raw_body(request), parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ApiError(400, "the request body isn't valid JSON") from None


async def _raw_body(request: Request) -> bytes:
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
        raise ApiError(413, f"the request body is larger than {MAX_BODY:,} bytes")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_BODY:
            raise ApiError(413, f"the request body is larger than {MAX_BODY:,} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _no_constant(name: str) -> None:
    raise ValueError(name)


def _fields(body: Any, allowed: dict[str, tuple[type, ...]], where: str = "") -> dict:
    """Checks a JSON object's fields: none unknown, each null or of its type (a boolean isn't a number)."""
    if not isinstance(body, dict):
        raise ApiError(400, f"{where}must be a JSON object" if where else "the request body must be a JSON object")
    for key, value in body.items():
        if key not in allowed:
            raise ApiError(400, f"{where}unknown field {key!r}")
        types = allowed[key]
        if value is not None and (not isinstance(value, types) or (isinstance(value, bool) and bool not in types)):
            raise ApiError(400, f"{where}{key} must be {_type_name(types[0])}")
    return body


def _type_name(kind: type) -> str:
    return {str: "a string", bool: "true or false", int: "a whole number", list: "a list", dict: "a JSON object"}[kind]


# Errors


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
    assert isinstance(error, intake.InputRejected)
    problems = [{"rule": problem.rule, "line": problem.line, "field": problem.field} for problem in error.problems]
    return _error(422, str(error), reason=error.reason, problems=problems)


async def _status_error(request: Request, error: Exception) -> JSONResponse:
    assert isinstance(error, (digest.DigestError, review.ReviewError))
    return _error(error.status, error.message)


async def _conflict(request: Request, error: Exception) -> JSONResponse:
    return _error(409, str(error))


async def _bad_request(request: Request, error: Exception) -> JSONResponse:
    return _error(400, str(error))


async def _not_found(request: Request, error: Exception) -> JSONResponse:
    return _error(404, str(error))


async def _server_error(request: Request, error: Exception) -> JSONResponse:
    if isinstance(error, (IndexBuildError, files.FileError)):
        return _error(500, str(error))
    return _error(500, "knowr hit an error; the service log has the details")


EXCEPTION_HANDLERS = {
    ApiError: _api_error,
    HTTPException: _http_error,
    intake.InputRejected: _rejected,
    AskError: _bad_request,
    TokenError: _bad_request,
    SpaceError: _not_found,
    digest.DigestError: _status_error,
    review.ReviewError: _status_error,
    WorksheetError: _conflict,
    Exception: _server_error,
}


# Middleware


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
    """Logs each request: listener, method, path, status, and token name. Never headers or bodies."""

    def __init__(self, app: ASGIApp, listener: str):
        self.app = app
        self.listener = listener

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        status = 500

        async def capture(message: dict) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, capture)
        finally:
            caller = scope.get("state", {}).get("caller")
            name = caller.token.name if isinstance(caller, Caller) and caller.token else "-"
            log.info("%s %s %s %d %s", self.listener, scope["method"], repr(scope["path"])[1:-1], status, name)


def build_app(service: Service, *, local: bool, hosts: tuple[str, ...] = LOCAL_HOSTS, adapter: "Adapter | None" = None) -> ASGIApp:
    """The API for one listener. Administration routes exist only on the socket's app, and /mcp only on the port's."""
    routes = [
        Route("/v0/health", health),
        Route("/v0/schema/{name}", schema),
        Route("/v0/instructions", instructions),
        Route("/v0/s/{space}/ask", ask_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/tell", tell_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/batch", batch_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/origins/{tool}", origins_endpoint),
        Route("/v0/s/{space}/claims", claims_endpoint, methods=["POST"]),
        Route("/v0/s/{space}/digest", digest_endpoint, methods=["POST"]),
    ]
    if local:
        routes += [
            Route("/v0/admin/spaces", list_spaces),
            Route("/v0/admin/spaces", new_space, methods=["POST"]),
            Route("/v0/admin/timezone", timezone),
            Route("/v0/admin/s/{space}/rebuild", rebuild, methods=["POST"]),
            Route("/v0/admin/s/{space}/lint", lint_space),
            Route("/v0/admin/s/{space}/lint/worksheets", lint_worksheets, methods=["POST"]),
            Route("/v0/admin/s/{space}/proposals", list_proposals),
            Route("/v0/admin/s/{space}/proposals/{proposal}", show_proposal),
            Route("/v0/admin/s/{space}/proposals/{proposal}/{action}", decide_proposal, methods=["POST"]),
            Route("/v0/admin/s/{space}/recent", recent_proposals),
            Route("/v0/admin/s/{space}/recheck", recheck_proposals, methods=["POST"]),
            Route("/v0/admin/tokens", list_tokens),
            Route("/v0/admin/tokens", create_token, methods=["POST"]),
            Route("/v0/admin/tokens/{name}", revoke_token, methods=["DELETE"]),
            Route("/v0/admin/members", list_members),
            Route("/v0/admin/members/{member}", set_member, methods=["POST"]),
            Route("/v0/admin/members/{member}", revoke_member, methods=["DELETE"]),
        ]
    else:
        routes.append(Route("/mcp", mcp_endpoint, methods=["GET", "POST", "DELETE"]))
    app = Starlette(routes=routes, exception_handlers=EXCEPTION_HANDLERS)
    app.state.service = service
    app.state.adapter = adapter
    inner: ASGIApp = LocalCaller(app) if local else Guard(app, service.tokens, hosts)
    return AccessLog(inner, "socket" if local else "port")


# The MCP adapter


class _UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float):
        super().__init__("localhost", timeout=timeout)
        self.socket_path = path

    def connect(self) -> None:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(self.timeout)
        try:
            connection.connect(str(self.socket_path))
        except BaseException:
            connection.close()
            raise
        self.sock = connection


class Adapter:
    """knowr-mcp serving MCP over HTTP on its own socket, as a child process. The port passes /mcp to it after its
    checks, and the adapter's tools call the port with the caller's token. A request that finds it stopped starts it
    again."""

    WAIT = 15.0
    TIMEOUT = 600.0

    def __init__(self, command: str, path: Path, api_socket: Path, port: int):
        self.command = command
        self.path = path
        self.env = {**os.environ, "KNOWR_SOCKET": str(api_socket), "KNOWR_PORT": str(port)}
        self.process: subprocess.Popen | None = None
        self.lock = threading.Lock()

    @classmethod
    def find(cls, path: Path, api_socket: Path, port: int) -> "Adapter | None":
        command = shutil.which("knowr-mcp")
        if command is None:
            log.info("MCP over HTTP is off: the knowr-mcp package isn't installed")
            return None
        return cls(command, path, api_socket, port)

    def start(self) -> None:
        with self.lock:
            if self.process is not None and self.process.poll() is None:
                return
            if self.process is not None:
                log.warning("the MCP adapter stopped with status %s; starting it again", self.process.returncode)
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()
            self.process = subprocess.Popen([self.command, "--http", str(self.path)], env=self.env, stdin=subprocess.DEVNULL)

    def stop(self) -> None:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                return
            self.process.terminate()
            try:
                self.process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
            with contextlib.suppress(FileNotFoundError):
                self.path.unlink()

    def forward(self, method: str, headers: dict[str, str], body: bytes) -> tuple[int, list[tuple[str, str]], bytes]:
        """Passes one request to the adapter and returns its status, headers, and body."""
        self.start()
        deadline = time.monotonic() + self.WAIT
        while not self.path.exists():
            if time.monotonic() >= deadline or (self.process is not None and self.process.poll() is not None):
                raise ConnectionRefusedError(f"the MCP adapter didn't open {self.path}")
            time.sleep(0.05)
        connection = _UnixConnection(self.path, self.TIMEOUT)
        try:
            connection.request(method, "/mcp", body=body or None, headers=headers)
            response = connection.getresponse()
            return response.status, response.getheaders(), response.read()
        finally:
            connection.close()


# Running


class _Server(uvicorn.Server):
    """A uvicorn server that leaves signals to serve(), which stops both servers together."""

    @contextlib.contextmanager
    def capture_signals(self):
        yield


def serve() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("uvicorn.error").setLevel(logging.WARNING)
    try:
        service, unix, tcp, socket_path, hosts = _start()
    except StartError as error:
        log.error("%s", error)
        return 1
    try:
        asyncio.run(_run(service, unix, tcp, hosts))
    finally:
        unix.close()
        tcp.close()
        with contextlib.suppress(FileNotFoundError):
            socket_path.unlink()
        service.close()
    log.info("stopped")
    return 0


def _start() -> tuple[Service, socket.socket, socket.socket, Path, tuple[str, ...]]:
    instance = Instance.from_env()
    created = instance.init()
    try:
        zone = use_timezone(instance)
    except files.FileError as error:
        raise StartError(str(error)) from None
    for item in created:
        log.info("created %s", item)
    if zone in ("UTC", "UTC0", "Etc/UTC"):
        log.info("time zone UTC; set timezone in config.yaml in the data folder to use another")
    else:
        log.info("time zone %s", zone)
    tokens = TokenStore(instance.tokens_file)
    try:
        tokens.list()
    except files.FileError as error:
        raise StartError(str(error)) from None
    bootstrap(tokens)
    port_text = os.environ.get("KNOWR_PORT", str(PORT))
    if not port_text.isdigit() or not 0 < int(port_text) < 65536:
        raise StartError("KNOWR_PORT must be a port number")
    extra = os.environ.get("KNOWR_ALLOWED_HOSTS", "")
    hosts = LOCAL_HOSTS + tuple(host.strip().lower() for host in extra.split(",") if host.strip())
    socket_path = Path(os.environ.get("KNOWR_SOCKET", SOCKET))
    unix = bind_unix(socket_path)
    try:
        tcp = socket.create_server(("0.0.0.0", int(port_text)))
    except OSError as error:
        unix.close()
        socket_path.unlink()
        raise StartError(f"can't listen on port {port_text}: {error.strerror}") from None
    return Service(instance, tokens), unix, tcp, socket_path, hosts


def bootstrap(tokens: TokenStore) -> None:
    """Registers the token in KNOWR_BOOTSTRAP_TOKEN_FILE as a write token for the default space."""
    path = os.environ.get("KNOWR_BOOTSTRAP_TOKEN_FILE")
    if not path:
        return
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError as error:
        raise StartError(f"can't read KNOWR_BOOTSTRAP_TOKEN_FILE: {error.strerror}") from None
    except UnicodeDecodeError:
        raise StartError("KNOWR_BOOTSTRAP_TOKEN_FILE isn't UTF-8 text") from None
    if not TOKEN.fullmatch(value):
        raise StartError("KNOWR_BOOTSTRAP_TOKEN_FILE doesn't hold a knowr token; make one with knowr token generate")
    tokens.register(BOOTSTRAP, value, [DEFAULT_SPACE], "write")


def bind_unix(path: Path) -> socket.socket:
    """Binds the local socket with mode 0600, replacing a stale one but never a live one or another kind of file."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        existing = path.lstat()
    except FileNotFoundError:
        existing = None
    if existing is not None:
        if not stat.S_ISSOCK(existing.st_mode):
            raise StartError(f"{path} exists and isn't a socket")
        probe = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            probe.connect(str(path))
        except ConnectionRefusedError:
            path.unlink()
        else:
            raise StartError(f"another knowr is already serving on {path}")
        finally:
            probe.close()
    unix = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        unix.bind(str(path))
    finally:
        os.umask(old)
    os.chmod(path, 0o600)
    return unix


def _upkeep_interval() -> float:
    """Seconds between rounds of upkeep: KNOWR_UPKEEP_INTERVAL, or 5 minutes."""
    try:
        value = float(os.environ.get("KNOWR_UPKEEP_INTERVAL", UPKEEP_INTERVAL))
    except ValueError:
        value = UPKEEP_INTERVAL
    return value if value > 0 else UPKEEP_INTERVAL


async def _run(service: Service, unix: socket.socket, tcp: socket.socket, hosts: tuple[str, ...]) -> None:
    options: dict[str, Any] = {
        "lifespan": "off",
        "access_log": False,
        "log_config": None,
        "proxy_headers": False,
        "server_header": False,
        "ws": "none",
        "timeout_graceful_shutdown": 10,
    }
    adapter = Adapter.find(Path(unix.getsockname()).parent / "mcp.sock", Path(unix.getsockname()), tcp.getsockname()[1])
    servers = [
        _Server(uvicorn.Config(build_app(service, local=True), **options)),
        _Server(uvicorn.Config(build_app(service, local=False, hosts=hosts, adapter=adapter), **options)),
    ]

    def stop() -> None:
        for server in servers:
            if server.should_exit:
                server.force_exit = True
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop)
    threading.Thread(target=service.warm, name="warm", daemon=True).start()
    stopping = threading.Event()
    threading.Thread(target=service.keep_up, args=(stopping, _upkeep_interval()), name="upkeep", daemon=True).start()
    log.info("knowr %s serving on %s and port %d", __version__, unix.getsockname(), tcp.getsockname()[1])
    if adapter:
        adapter.start()
    try:
        await asyncio.gather(servers[0].serve([unix]), servers[1].serve([tcp]))
    finally:
        stopping.set()
        if adapter:
            adapter.stop()
