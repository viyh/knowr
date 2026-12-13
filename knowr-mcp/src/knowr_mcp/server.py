"""The MCP server: ask and tell over stdio, each one call to knowr's API on the local socket."""

import json
import time
from typing import Annotated, Any

import anyio
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations
from pydantic import Field

from knowr_mcp import __version__
from knowr_mcp.client import Client, ServiceError, Unreachable

DEFAULT_SPACE = "me"

ASK = (
    "Search the knowledge base. With a query, returns the best-matching claims, page text, and unreviewed inputs, "
    "grouped by page, each with its source and dates, within a token budget; put synonyms and related terms in the "
    "query. With no query, returns the space's topic map: its folders, pages, sections, keywords, and unreviewed "
    "inputs. With map and a query, returns only the map entries that match. With page, returns that page or raw "
    "input whole."
)
TELL = (
    "Push text into the knowledge base: a fact, decision, preference, procedure, or change in status worth keeping. "
    "knowr stores it as an unreviewed input, which ask finds at once, and returns a receipt. knowr rejects text that "
    "holds a secret. Telling the same text again returns the earlier receipt."
)

Space = Annotated[str, Field(description="the space to use")]


def build(client: Client, instructions: str) -> MCPServer:
    """An MCP server whose tools call the API through the client."""
    server = MCPServer("knowr", instructions=instructions, version=__version__, log_level="WARNING")

    @server.tool(description=ASK, annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False), structured_output=False)
    async def ask(
        query: Annotated[str | None, Field(description="what to look for; leave it out for the topic map")] = None,
        page: Annotated[str | None, Field(description="a page or raw input to return whole, such as pages/ssh.md")] = None,
        map: Annotated[bool, Field(description="with a query, return only the topic map entries that match")] = False,
        budget: Annotated[int | None, Field(description="the most tokens to return", ge=1, le=100_000)] = None,
        space: Space = DEFAULT_SPACE,
    ) -> str:
        body = {"query": query, "page": page, "map": map or None, "budget": budget}
        result = await _call(client, ("s", space, "ask"), {key: value for key, value in body.items() if value is not None})
        return result["text"]

    @server.tool(
        description=TELL,
        annotations=ToolAnnotations(read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def tell(
        input: Annotated[str, Field(description="the text to keep, as Markdown")],
        ctx: Context,
        note: Annotated[str | None, Field(description="a short note on where the text came from")] = None,
        space: Space = DEFAULT_SPACE,
    ) -> str:
        body: dict[str, Any] = {"input": input, "channel": "mcp"}
        if note is not None:
            body["note"] = note
        name = client_name(ctx)
        if name:
            body["client"] = name
        return json.dumps(await _call(client, ("s", space, "tell"), body), indent=2)

    return server


def connect(client: Client, wait: float) -> str:
    """Fetches the server instructions, waiting up to `wait` seconds for the service to start."""
    deadline = time.monotonic() + wait
    while True:
        try:
            return client.get("instructions")["instructions"]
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


async def _call(client: Client, parts: tuple[str, ...], body: dict) -> Any:
    try:
        return await anyio.to_thread.run_sync(lambda: client.request("POST", parts, body))
    except (ServiceError, Unreachable) as error:
        raise ToolError(str(error)) from None
