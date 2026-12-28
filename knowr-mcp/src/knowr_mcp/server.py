"""The MCP server: ask, tell, and distill, each one call to knowr's API. Over stdio it calls the local socket. Over
HTTP it listens on a socket of its own, behind the service's port, and calls the port with each request's token."""

import contextlib
import json
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.responses import Response

from knowr_mcp import __version__
from knowr_mcp.client import Client, ServiceError, Unreachable

DEFAULT_SPACE = "_"
FALLBACK = "keep the text in your own memory files instead; knowr's vacuum can pick it up from there"

ASK = (
    "Search the knowledge base, in every space you have unless you name one. With a query, returns the best-matching claims, page text, and queued sources, "
    "grouped by page, each with its source and dates, within a token budget, and names the query's words "
    "that nothing mentions. Ask about one topic a call, in plain words, and call again for another topic. With no query, returns the space's standing rules, the claims on its policy pages, then its topic map: "
    "its folders, pages, sections, keywords, and queued sources. With map and a query, returns only the map entries that match. With page, returns that page or raw "
    "source whole. With as_of, a date, returns the claims as they stood then, and what became of each since. With archived, a query or page also shows what a person archived, which is left out otherwise."
)
TELL = (
    "Push text into the knowledge base: a fact, decision, preference, procedure, or change in status worth keeping. "
    "knowr stores it as a queued source, which ask finds at once, and returns a receipt. knowr rejects text that "
    "holds a secret. Telling the same text again returns the earlier receipt."
)

DISTILL = "Turn queued sources into claims. Call for a worksheet, then again with your answer.\n\n"

Space = Annotated[str, Field(description="the name of a space; leave it out to ask every space you have, or to tell and distill in your own")]


@dataclass(frozen=True)
class Setup:
    """What the server fetches from the service when it starts."""

    instructions: str
    guide: str
    operations: dict
    tools: tuple[str, ...]


TOOLS = ("ask", "tell", "distill")
HELLO = ("initialize", "server/discover")
"""The first message of a connection, in older versions of MCP and in newer ones."""


def build(client: Client, setup: Setup, session: str | None = None) -> MCPServer:
    """An MCP server whose tools call the API through the client. session is the connection's ID, if it has one."""
    server = MCPServer("knowr", instructions=setup.instructions, version=__version__, log_level="WARNING")
    defs = setup.operations.get("$defs", {})
    operation_items = _inline(setup.operations["properties"]["operations"]["items"], defs)
    skipped_items = _inline(setup.operations["properties"]["skipped"]["items"], defs)

    @server.tool(description=ASK, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False), structured_output=False)
    async def ask(
        ctx: Context,
        query: Annotated[str | None, Field(description="what to look for; leave it out for the standing rules and topic map")] = None,
        page: Annotated[str | None, Field(description="a page or raw source to return whole, such as pages/reference/ssh.md")] = None,
        map: Annotated[bool, Field(description="with a query, return only the topic map entries that match")] = False,
        budget: Annotated[int | None, Field(description="the most tokens to return", ge=1, le=100_000)] = None,
        as_of: Annotated[str | None, Field(description="a date such as 2026-12-01: answer from the claims as they stood then")] = None,
        archived: Annotated[bool, Field(description="with a query or page, also show what's archived")] = False,
        space: Space = DEFAULT_SPACE,
    ) -> str:
        body = {"query": query, "page": page, "map": map or None, "budget": budget, "as_of": as_of, "archived": archived or None}
        result = await _call(client, ("s", space, "ask"), {key: value for key, value in body.items() if value is not None}, ctx, session)
        return result["text"]

    @server.tool(
        description=TELL,
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def tell(
        source: Annotated[str, Field(description="the text to keep, as Markdown")],
        ctx: Context,
        note: Annotated[str | None, Field(description="a short note on where the text came from")] = None,
        space: Space = DEFAULT_SPACE,
        confirm_personal_data: Annotated[
            bool,
            Field(description="keep personal data the space asks about; set it only after the person it's about agrees"),
        ] = False,
    ) -> str:
        body: dict[str, Any] = {"source": source, "channel": "mcp"}
        if note is not None:
            body["note"] = note
        if confirm_personal_data:
            body["confirm_personal_data"] = True
        name = client_name(ctx) or _header(ctx, "user-agent")
        if name:
            body["client"] = name
        return json.dumps(await _call(client, ("s", space, "tell"), body, ctx, session, fallback=FALLBACK), indent=2)

    @server.tool(
        description=DISTILL + setup.guide,
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=False),
        structured_output=False,
    )
    async def distill(
        ctx: Context,
        worksheet: Annotated[str | None, Field(description="the worksheet the operations answer; leave it out to get a worksheet")] = None,
        summary: Annotated[str | None, Field(description="one line, used as the commit subject")] = None,
        operations: Annotated[
            list[dict[str, Any]] | None,
            Field(description="the changes to make, in order; an empty list if there are none", json_schema_extra={"items": operation_items}),
        ] = None,
        skipped: Annotated[
            list[dict[str, Any]] | None,
            Field(description="the parts of the sources deliberately not stored", json_schema_extra={"items": skipped_items}),
        ] = None,
        change: Annotated[str | None, Field(description="without a worksheet: the queued change to distill (default: the oldest)")] = None,
        space: Space = DEFAULT_SPACE,
    ) -> str:
        if worksheet is None:
            if operations is not None or summary is not None or skipped is not None:
                raise ToolError("give the worksheet these operations answer; call distill without operations to get one")
            body: dict[str, Any] = {"change": change} if change else {}
        else:
            if change is not None:
                raise ToolError("change is for getting a worksheet; the worksheet already names its change")
            body = {
                "schema": "knowr.operations/0",
                "worksheet": worksheet,
                "summary": summary,
                "operations": operations if operations is not None else [],
                "skipped": skipped if skipped is not None else [],
            }
            name = client_name(ctx)
            if name:
                body["agent"] = name
        return json.dumps(await _call(client, ("s", space, "distill"), body, ctx, session), indent=2, ensure_ascii=False)

    for name in TOOLS:
        if name not in setup.tools:
            server.remove_tool(name)
    return server


class Presence:
    """Tells the service, every EVERY seconds, that a stdio session is open: its client's name and what it has called.
    When the answer says to disconnect, it ends the program once no call is in progress."""

    EVERY = 10.0

    def __init__(self, client: Client):
        self.client = client
        self.id = secrets.token_hex(8)
        self.user_agent = user_agent(None)
        self.state: dict[str, Any] = {"calls": 0}
        self.changed = threading.Event()
        self.ended = False
        self.calls = 0
        self.thread = threading.Thread(target=self._run, name="presence", daemon=True)

    async def note(self, ctx: Any, call_next: Any) -> Any:
        """Middleware that sees each message: it takes the client's name as the client connects, and counts its calls."""
        if ctx.method in HELLO:
            info = client_info(ctx.params or {})
            self.user_agent = user_agent(info.get("name"), info.get("version"))
            self.state = {**self.state, "client": " ".join(str(info[key]) for key in ("name", "version") if info.get(key))[:200] or None}
        elif ctx.method == "tools/call":
            tool = str((ctx.params or {}).get("name"))[:50]
            self.state = {**self.state, "client": self.state.get("client") or client_name(ctx), "calls": self.state["calls"] + 1, "last": tool}
        self.calls += 1
        try:
            return await call_next(ctx)
        finally:
            self.calls -= 1
            if ctx.method in (*HELLO, "tools/call"):
                self.changed.set()

    def __enter__(self) -> "Presence":
        self.thread.start()
        return self

    def __exit__(self, *_: object) -> None:
        self.ended = True
        self.changed.set()
        self.thread.join(timeout=2)
        self._send(ending=True)

    def _run(self) -> None:
        self.changed.wait(self.EVERY)
        while not self.ended:
            self.changed.clear()
            if self._send().get("disconnect") and not self.calls:
                self._send(ending=True)
                os._exit(0)
            self.changed.wait(self.EVERY)

    def _send(self, **extra: Any) -> dict:
        with contextlib.suppress(Exception):
            body = {"id": self.id, "part": "mcp", "every": self.EVERY, "state": self.state, **extra}
            return self.client.request("POST", ("reports",), body, {"User-Agent": self.user_agent, "Knowr-Session": self.id}) or {}
        return {}


def http_app(client: Client, setup: Setup) -> Any:
    """MCP over HTTP at /mcp, stateless and answering in JSON, so it takes only POST: there's no stream to open with GET,
    and no session to end with DELETE. The service's port checks Host, Origin, and the token before passing a request
    on; the tools pass the request's token on to the API, which decides what it may do."""
    server = build(client, setup)
    app = server.streamable_http_app(
        streamable_http_path="/mcp",
        stateless_http=True,
        json_response=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
    )
    posts = ForItsToken(app, client)

    async def only_posts(scope: dict, receive: Any, send: Any) -> None:
        refused = scope["type"] == "http" and scope["method"] != "POST"
        answer = Response(status_code=405, headers={"Allow": "POST"}) if refused else posts
        await answer(scope, receive, send)

    return only_posts


class ForItsToken:
    """Gives a client that connects over HTTP the instructions for its own token: what it may do, then a line for each
    space it can read. If they can't be fetched, the client gets the base text. Of the tools, it lists only those that
    the Knowr-Tools header, which the service sets, says the token may use."""

    def __init__(self, app: Any, client: Client):
        self.app = app
        self.client = client

    async def __call__(self, scope: dict, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        body = b""
        while True:
            message = await receive()
            if message["type"] != "http.request":
                break
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        delivered = False

        async def replay() -> dict:
            nonlocal delivered
            if not delivered:
                delivered = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        message = _message(body)
        if message.get("method") not in (*HELLO, "tools/list"):
            await self.app(scope, replay, send)
            return
        held: list[dict] = []

        async def capture(message: dict) -> None:
            held.append(message)

        await self.app(scope, replay, capture)
        start = next(message for message in held if message["type"] == "http.response.start")
        data = b"".join(message.get("body", b"") for message in held if message["type"] == "http.response.body")
        if start["status"] == 200:
            sent = {name.lower(): value.decode("latin-1") for name, value in scope["headers"]}
            if message["method"] in HELLO:
                info = client_info(message.get("params") or {})
                data = await anyio.to_thread.run_sync(lambda: self._instruct(data, sent.get(b"authorization"), user_agent(info.get("name"), info.get("version"))))
            elif b"knowr-tools" in sent:
                data = _only(data, sent[b"knowr-tools"].split())
        headers = [(name, value) for name, value in start.get("headers", []) if name.lower() != b"content-length"]
        await send({**start, "headers": headers + [(b"content-length", str(len(data)).encode())]})
        await send({"type": "http.response.body", "body": data, "more_body": False})

    def _instruct(self, data: bytes, authorization: str | None, asks_as: str) -> bytes:
        try:
            answer = json.loads(data)
            result = answer["result"]
            if authorization is None or not isinstance(result, dict):
                return data
            result["instructions"] = self.client.request("GET", ("instructions",), headers={"Authorization": authorization, "User-Agent": asks_as})["instructions"]
        except (ValueError, KeyError, TypeError, ServiceError, Unreachable, OSError):
            return data
        return _encoded(answer)


def _only(data: bytes, tools: list[str]) -> bytes:
    """The answer to tools/list with only these tools."""
    answer = json.loads(data)
    if "result" in answer:
        answer["result"]["tools"] = [tool for tool in answer["result"]["tools"] if tool["name"] in tools]
    return _encoded(answer)


def _encoded(answer: dict) -> bytes:
    return json.dumps(answer, ensure_ascii=False, separators=(",", ":")).encode()


def _message(body: bytes) -> dict:
    """The JSON-RPC message in a request, or nothing if it isn't one."""
    try:
        message = json.loads(body)
    except ValueError:
        return {}
    return message if isinstance(message, dict) else {}


def client_info(params: dict) -> dict:
    """The name and version that a client gives as it connects."""
    return params.get("clientInfo") or (params.get("_meta") or {}).get("io.modelcontextprotocol/clientInfo") or {}


def connect(client: Client, wait: float, own: bool = True) -> Setup:
    """Fetches the server instructions, the interpretation guide, and the operations schema, waiting up to `wait` seconds
    for the service to start. own gives the client its own instructions and tools; without it, the server is for every
    client, with each one's own added later."""
    deadline = time.monotonic() + wait
    while True:
        try:
            found = client.get("instructions", query="" if own else "spaces=none")
            tools = tuple(found["tools"]) if own else TOOLS
            return Setup(found["instructions"], client.get("schema", "instructions")["text"], client.get("schema", "operations"), tools)
        except Unreachable:
            if time.monotonic() >= deadline:
                raise
            time.sleep(0.25)


def client_name(ctx: Context) -> str | None:
    """The MCP client's name and version, as it reported them."""
    try:
        info = ctx.session.client_params.client_info
    except AttributeError:
        return None
    return " ".join(part for part in (info.name, info.version) if part)[:200] or None


def _inline(schema: Any, defs: dict) -> Any:
    """The schema with each local $ref replaced by its definition, so it stands alone in a tool's input schema."""
    if isinstance(schema, dict):
        ref = schema.get("$ref")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            return _inline(defs[ref.removeprefix("#/$defs/")], defs)
        return {key: _inline(value, defs) for key, value in schema.items()}
    if isinstance(schema, list):
        return [_inline(item, defs) for item in schema]
    return schema


def user_agent(name: Any, version: Any = None) -> str:
    """The User-Agent of a request to the API: the MCP client and its version, then knowr-mcp, which carries it."""
    client, number = (re.sub(r"[^A-Za-z0-9._+-]+", "-", str(part or ""))[:64] for part in (name, version))
    return " ".join(part for part in (client and (f"{client}/{number}" if number else client), f"knowr-mcp/{__version__}") if part)


def _header(ctx: Context, name: str) -> str | None:
    """A header of the request that called a tool over HTTP; over stdio, None."""
    try:
        return (ctx.headers or {}).get(name)
    except (AttributeError, LookupError, ValueError):
        return None


def forwarded(ctx: Context, session: str | None = None) -> dict[str, str]:
    """The headers to pass on to the API: who asks, with the connection's ID over stdio, and the request's token over
    HTTP (over stdio, the client adds its own). There, a client that gives no name is named by its own User-Agent."""
    try:
        info = ctx.session.client_params.client_info
        asks_as = user_agent(info.name, info.version)
    except AttributeError:
        asks_as = " ".join(part for part in (_header(ctx, "user-agent"), user_agent(None)) if part)
    kept = {"Authorization": _header(ctx, "authorization"), "User-Agent": asks_as, "Knowr-Session": session}
    return {name: value for name, value in kept.items() if value}


async def _call(client: Client, parts: tuple[str, ...], body: dict, ctx: Context, session: str | None = None, *, fallback: str | None = None) -> Any:
    """One API call. With fallback, an error from a service that's down or failing also says what to do instead."""
    headers = forwarded(ctx, session)
    try:
        return await anyio.to_thread.run_sync(lambda: client.request("POST", parts, body, headers))
    except (ServiceError, Unreachable) as error:
        down = isinstance(error, Unreachable) or error.status >= 500
        raise ToolError(f"{error}; {fallback}" if fallback and down else str(error)) from None
