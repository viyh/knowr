"""The HTTP API's endpoints. Each checks a request, asks the service, and answers with JSON."""

import asyncio
import contextlib
import json
import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, replace
from datetime import datetime, timedelta
from typing import Any

from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import QueryParams
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from knowr import archive, browse, choice, connect, connecting, copies, erase, files, hooks, intake, keywords, lint, passwords, review, settings, settle, setup, sharing, waiting
from knowr.access import TYPES, Record, records, sent_by
from knowr.activity import MOST, PAGE, USED_DAYS, Filter
from knowr.agents import AGENTS, WITH_HOOKS
from knowr.ask import Narrow
from knowr.callers import ADMIN, NOTHING, Caller
from knowr.children import MCPServer
from knowr.clients import Client, ClientError, on_device
from knowr.devices import ACCEPTED, DECLINED, OFFERED, Device, DeviceError
from knowr.gate import ReadOnly
from knowr.ids import TERM_ID
from knowr.instance import Space, SpaceError, SpaceTaken, current_timezone, is_page_path
from knowr.pages import KINDS
from knowr.permissions import ASK, CLIENT_TYPES, COPY, DISTILL, IN_SPACE, LINK, NEEDS, RULES, SHARE, TELL, VIEW, role_allows
from knowr.places import Place, own_name
from knowr.projects import MAX_FOLDER
from knowr.service import DEFAULT_PATH_SPACE, LOCKED, ApiError, Service, StartError, check_files, log
from knowr.sign_ins import KINDS as SIGN_IN_KINDS
from knowr.users import User, UserError
from knowr.worksheets import PROMPTS

SINCE = re.compile(r"([1-9][0-9]{0,4})([hdw])")
MAX_BODY = 8 * 1024 * 1024
MAX_SHARED = 64 * 1024 * 1024
"""The most bytes of all the pages that a knowr shares with one space."""
MAX_SMALL, SMALL_WAIT = 4096, 5
"""The bytes, and the seconds to arrive, of a request that anyone can send."""
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "preset", "worksheet", "defrag-operations", "access", "debug")
HOOKS = ("session", "prompt")
"""What a hook asks for: context for a session's start, or for a prompt."""
USER_CHANNELS = ("cli", "share", "mcp")
CLIENT_CHANNELS = ("api", "mcp", "share")
"""How a source can say it came, from a user and from a client. The first is what one that doesn't say gets."""
SIGN_INS = {"browser": "web_ui", "terminal": "cli"}
"""The section of config.yaml that says how long each kind of sign-in lasts."""
RESTART_WAIT = 0.2
MAX_BATCH = 500
MOST_EDGES = 400
"""The most moments that the log's records can be counted between."""
MAX_NAME = 64
ORIGIN_FIELDS = {
    "preset": (str,),
    "label": (str,),
    "path": (str,),
    "project": (str,),
    "memory": (dict,),
    "modified_at": (str,),
    "kind": (str,),
    "deleted": (bool,),
    "uncollected": (bool,),
}


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok"})


async def schema(request: Request) -> JSONResponse:
    name = request.path_params["name"]
    if name not in SCHEMAS:
        raise ApiError(404, f"there's no schema named {name!r}; there are {', '.join(SCHEMAS)}")
    return JSONResponse(files.schema(name))


async def prompt(request: Request) -> JSONResponse:
    name = request.path_params["name"]
    if name not in PROMPTS:
        raise ApiError(404, f"there's no prompt named {name!r}; there are {', '.join(PROMPTS)}")
    return JSONResponse({"prompt": PROMPTS[name], "text": files.prompt(name)})


async def instructions(request: Request) -> JSONResponse:
    service, caller = _context(request)
    spaces = request.query_params.get("spaces", "all")
    if spaces not in ("all", "none"):
        raise ApiError(400, "spaces must be all or none")
    return JSONResponse({"instructions": await run_in_threadpool(service.instructions, caller, spaces == "all"), "tools": _tools(caller)})


def _tools(caller: Caller) -> list[str]:
    """The MCP tools the caller may use."""
    return [name for name in (ASK, TELL, DISTILL) if caller.may_somewhere(name)]


@records("ask")
async def ask_endpoint(request: Request) -> JSONResponse:
    service, _ = _context(request)
    fields = {"query": (str,), "page": (str,), "map": (bool,), "budget": (int,), "min_terms": (int,), "as_of": (str,), "folder": (str,), "archived": (bool,), "agent": (str,), "hook": (str,)}
    body = _fields(await _body(request), fields)
    if body.get("hook") is not None and body["hook"] not in HOOKS:
        raise ApiError(400, f"hook must be one of {', '.join(HOOKS)}")
    return JSONResponse(await _answered(request, service, body))


async def _answered(request: Request, service: Service, body: dict) -> dict:
    """What ask finds for a request, which also goes in its record."""
    record = _record(request)
    query = body.get("query")
    record.trigger = body.get("hook") or record.trigger
    record.mode = "history" if body.get("as_of") else "page" if body.get("page") else "map" if body.get("map") else "search" if query else "start"
    record.input_chars = len(query or "")
    record.text.query = query
    for name in ("folder", "budget", "min_terms", "as_of"):
        setattr(record.text, name, body.get(name))
    asked, client = _asked(request), request.state.caller.client
    agent = body.get("agent") or hooks.named(record.client) or (client and client.agent)
    found = await run_in_threadpool(
        service.ask,
        asked,
        body.get("query"),
        body.get("page"),
        bool(body.get("map")),
        body.get("budget"),
        body.get("min_terms", 1),
        body.get("as_of"),
        body.get("folder"),
        bool(body.get("archived")),
        agent,
        body.get("hook"),
        request.state.caller.device,
    )
    _about(request, *(place for place in asked if place.id in found.spaces))
    record.found, record.close = found.found, found.close
    record.claims, record.pages, record.sources = found.claims, found.pages, found.sources
    record.output_chars, record.text.answer = len(found.text), found.text
    return {"text": found.text, "found": found.found}


@records("ask")
async def hook_endpoint(request: Request) -> Response:
    """Answers an agent's hook with what the hook prints, given what the agent sent it. One that asks for nothing isn't
    recorded."""
    service, _ = _context(request)
    agent, record = request.path_params["agent"], _record(request)
    if agent not in WITH_HOOKS:
        raise ApiError(404, f"{agent} has no hooks here")
    given = {name: request.query_params.get(name, "") for name in ("budget", "start_budget", "min_terms")}
    if not all(value == "" or (value.isdecimal() and len(value) < 7) for value in given.values()):
        raise ApiError(400, "budget, start_budget, and min_terms are whole numbers")
    asked = hooks.asked(agent, (await _raw_body(request)).decode("utf-8", "replace"), **{name: int(value) for name, value in given.items() if value})
    if asked is None:
        record.recorded = False
        return Response(hooks.nothing(agent), media_type="application/json")
    event, body = asked
    record.client, record.client_version, record.interface = AGENTS[agent].calls_itself, None, "hook"
    record.session = event.session
    if (device := request.state.caller.device) and (public := next(filter(device.public, _folders(request, body.get("folder"))), None)):
        body["folder"] = public
    found = await _answered(request, service, body)
    return Response(hooks.printed(agent, event, found) or hooks.nothing(agent), media_type="application/json")


def _folders(request: Request, told: str | None) -> list[str]:
    """A session's folder as its agent tells it, then as the hook does, which can be by other paths."""
    said = [value.encode("latin-1").decode("utf-8", "replace") for value in request.headers.getlist("knowr-folder")]
    return [folder for folder in (told, *said) if folder and folder.startswith("/") and len(folder) <= MAX_FOLDER]


@records("tell")
async def tell_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    fields = {"source": (str,), "note": (str,), "media_type": (str,), "channel": (str,), "client": (str,), "confirm_personal_data": (bool,)}
    body = _fields(await _added(request), fields)
    if body.get("source") is None:
        raise ApiError(400, "source is required")
    record = _record(request)
    record.input_chars = len(body["source"])
    channels = CLIENT_CHANNELS if caller.client else USER_CHANNELS
    channel = body.get("channel") or channels[0]
    if channel not in channels:
        raise ApiError(400, f"channel must be one of {', '.join(channels)}")
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    space, about, note = _space(request), request.state.about, body.get("note")
    if about:
        note = " ".join(filter(None, (f"Told to the shared space {about.name}.", note)))
    receipt = await run_in_threadpool(
        lambda: intake.tell(
            space,
            body["source"],
            channel=channel,
            client=client,
            sent_by=_sent_by(caller),
            note=note,
            media_type=body.get("media_type") or "text/markdown",
            confirm_personal_data=bool(body.get("confirm_personal_data")),
            sets_rules=_sets_rules(caller, space, channel),
        )
    )
    record.sources, record.changes = [receipt["source"]], [receipt.get("change")]
    if about:
        receipt["kept_in"] = f"{space.name}, this device's own space; {about.name} gets it only if it's on a page that this device shares there"
    return JSONResponse(receipt, background=BackgroundTask(service.refresh, space))


@records("vacuum")
async def batch_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _added(request), {"sources": (list,), "client": (str,)})
    sources = body.get("sources")
    if not sources:
        raise ApiError(400, "sources must be a list of at least one source")
    if len(sources) > MAX_BATCH:
        raise ApiError(400, f"a batch holds at most {MAX_BATCH} sources")
    items = []
    for number, entry in enumerate(sources, start=1):
        where = f"source {number}: "
        entry = _fields(entry, {"source": (str,), "media_type": (str,), "note": (str,), "origin": (dict,)}, where)
        if entry.get("source") is None:
            raise ApiError(400, f"{where}source is required")
        origin = entry.get("origin")
        if origin is not None:
            _fields(origin, ORIGIN_FIELDS, f"{where}origin: ")
            for key in ("preset", "label", "path"):
                if not origin.get(key):
                    raise ApiError(400, f"{where}origin: {key} is required")
        items.append(intake.Item(entry["source"], entry.get("media_type") or "text/markdown", entry.get("note"), origin))
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    record = _record(request)
    record.input_chars = sum(len(item.text) for item in items)
    space = _space(request)
    result = await run_in_threadpool(service.batch, space, items, client, _sent_by(caller), _device(caller), service.clients.rule_presets(caller.device.clients if caller.device else (), caller.user, space.id))
    record.sources = [entry["receipt"]["source"] for entry in result["results"] if entry and entry["status"] == "stored"]
    record.changes = result["changes"]
    if any(entry and entry["status"] == "rejected" for entry in result["results"]):
        record.reason = "some-refused"
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("distill")
async def distill_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = await _added(request)
    if not isinstance(body, dict):
        raise ApiError(400, "the body must be a JSON object")
    record = _record(request)
    agent = body.pop("agent", None)
    if agent is not None and not isinstance(agent, str):
        raise ApiError(400, "agent must be a string")
    if caller.client:
        agent = " ".join(part for part in (caller.client.name, agent) if part)
    if "operations" not in body and "worksheet" not in body:
        body = _fields(body, {"change": (str,)})
        record.mode = "worksheet"
        space = _space(request)
        sheet = await run_in_threadpool(service.worksheet, space, body.get("change"))
        record.sources = [source["raw"] for source in sheet.get("sources", ())]
        return JSONResponse(sheet)
    record.mode = "submit"
    space = _space(request)
    result = await run_in_threadpool(service.submit, space, body, agent)
    record.changes = [result.get("change"), *result.get("joined", ())]
    if result.get("status") == "invalid":
        record.outcome, record.reason = "refused", "invalid"
    else:
        record.claims, record.pages = [*result["added"], *result["replaced"], *result["removed"]], result["pages"]
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("view", "claim")
async def claims_endpoint(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"ids": (list,)})
    ids = body.get("ids")
    if not ids or len(ids) > 100 or not all(isinstance(claim, str) for claim in ids):
        raise ApiError(400, "ids must be a list of 1 to 100 claim IDs")
    found = await run_in_threadpool(service.claims, _asked(request), ids)
    have = {claim["claim"] for claim in found}
    record = _record(request)
    record.claims, record.pages = [claim["claim"] for claim in found], [claim["page"] for claim in found]
    return JSONResponse({"claims": found, "missing": [claim for claim in ids if claim not in have]})


async def origins_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = _space(request)
    preset = request.path_params["preset"]
    origins = await run_in_threadpool(lambda: service.origins(space, preset, device=_device(caller)))
    return JSONResponse({"preset": preset, "origins": list(origins.values())})


async def timezone(request: Request) -> JSONResponse:
    """The time zone the service uses, so its watchers date things the same way."""
    _context(request)
    return JSONResponse({"timezone": current_timezone()})


async def list_spaces(request: Request) -> JSONResponse:
    """The spaces the caller can reach, the names of the one it uses when it names none, and of the ones it means by
    device and user, for a client, its ID and type and whether it gets new spaces too, and the copies it can ask. For another
    knowr, offers has those that no one there accepted yet, with nothing of what they say."""
    service, caller = _context(request)
    spaces = await run_in_threadpool(service.spaces, caller)
    try:
        default = await run_in_threadpool(service.default_space, caller)
    except ApiError:
        default = None
    names = {space["id"]: space["name"] for space in spaces}
    own = {word: names.get(space or "") for word, space in (await run_in_threadpool(service.own_spaces, caller)).items()}
    client = caller.client and {"id": caller.client.id, "type": caller.client.type, "every_space": list(caller.client.every_space)}
    copied = [copy.shown() for copy in await run_in_threadpool(service.copies, caller)]
    offers = {"offers": await run_in_threadpool(service.exchange.offered, caller.device, caller.client)} if caller.client and caller.client.type == LINK and caller.device else {}
    return JSONResponse({"spaces": spaces, "default_space": names.get(default or ""), "own": own, "client": client, "copies": copied, **offers})


async def show_queue(request: Request) -> JSONResponse:
    """The changes that wait to be distilled."""
    space = _space(request)
    found = await run_in_threadpool(review.summary, space.repo)
    return JSONResponse({"space": space.name, "changes": [item for item in found if item["status"] == "queued"]})


@records("share")
async def share_endpoint(request: Request) -> JSONResponse:
    """Takes the pages that the knowr on a device shares with a space, all of them, in place of those it shared before. Where
    they came from is set here, so they set no rules. Or takes out all of them but the claims in only, which that knowr
    asks for while it can't read them. term is what this one last gave it for the space, and next_term what it wants in
    its place. has tells what the space has of them after that."""
    service, caller = _context(request)
    body = _fields(await _body(request, MAX_SHARED), {"pages": (list,), "as_of": (str,), "only": (list,), "term": (str,), "next_term": (str,)})
    pages, only = body.get("pages"), body.get("only")
    if (pages is None or not body.get("as_of")) if only is None else (pages is not None or not all(isinstance(claim, str) for claim in only)):
        raise ApiError(400, "pages and as_of are required, or only, a list of claims' IDs")
    if body.get("next_term") and not TERM_ID.fullmatch(body["next_term"]):
        raise ApiError(400, "next_term is a term's ID")
    if caller.device is None:
        raise ApiError(403, "only a client on a device can share")
    terms = (body.get("term"), body.get("next_term"))
    record, which = _record(request), _place(request).id
    record.targets = [caller.device.id, caller.device.label]
    if only is not None:
        space = await run_in_threadpool(service.exchange.keep_only, caller.device, which, only, *terms)
    else:
        as_of = min(_time("as_of", body["as_of"]), datetime.now().astimezone()).isoformat(timespec="seconds")
        space = await run_in_threadpool(service.exchange.receive, caller.device, which, pages, as_of, *terms)
    return JSONResponse({"space": space.name, "has": (await run_in_threadpool(service.exchange.has, caller.device, space))["has"]})


@records("link", "answer")
async def answer_offer(request: Request) -> JSONResponse:
    """Takes what the knowr on a device says to being offered a space: whether someone there accepts it, or that nobody has
    answered."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"space": (str,), "answer": (str,)})
    if not body.get("space") or body.get("answer") not in (ACCEPTED, DECLINED, OFFERED):
        raise ApiError(400, f"space is required, and answer is {ACCEPTED}, {DECLINED}, or {OFFERED}")
    if caller.client is None or caller.client.type != LINK or caller.device is None:
        raise ApiError(403, "only another knowr can accept a space")
    name = await run_in_threadpool(service.exchange.answer, caller.device, caller.client, body["space"], body["answer"])
    record = _record(request)
    record.space, record.space_id, record.targets = name, body["space"], [caller.device.id, caller.device.label, body["answer"]]
    return JSONResponse({"space": name, "answer": body["answer"]})


async def copy_endpoint(request: Request) -> Response:
    """A copy of the space, or 304 if it's still the one that If-None-Match names. A device's own space isn't copied."""
    service, place, device = _service(request), _place(request), _context(request)[1].device

    def made() -> tuple[bytes, str]:
        if shared := service.shared.find(place.id):
            return copies.packed(service.exchange.copy(shared, device))
        space = _space(request)
        if owner := service.devices.of_space(space.id):
            raise ApiError(403, f"{space.name} is the own space of {owner.label}, which isn't copied")
        here = service.devices.here()
        assert here is not None
        with service.index(space).reading() as snapshot:
            return copies.packed(copies.contents(snapshot, service.devices.kind(space.id), space.senders.name, here, device))

    body, etag = await run_in_threadpool(made)
    headers = {"ETag": etag, "Cache-Control": "no-store"}
    if etag in {tag.strip().removeprefix("W/") for tag in request.headers.get("if-none-match", "").split(",")}:
        _record(request).recorded = False
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


@records("space", "create")
async def new_space(request: Request) -> JSONResponse:
    """Makes a shared space, which only an administrator can, for these devices of theirs, or with user, one that's the
    user's own."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"name": (str,), "description": (str,), "team": (bool,), "user": (bool,), "devices": (list,)})
    if not all(isinstance(device, str) for device in body.get("devices") or ()):
        raise ApiError(400, "devices is a list of names or IDs")
    if not body.get("user") and not caller.may(ADMIN):
        raise ApiError(403, "only an administrator can make a space for others; for one of your own, use --user")
    if body.get("name") is None:
        raise ApiError(400, "name is required")
    try:
        space = await run_in_threadpool(service.create_space, body["name"], _description(body), bool(body.get("team")), caller, bool(body.get("user")), body.get("devices") or ())
    except SpaceError as error:
        raise ApiError(409 if isinstance(error, SpaceTaken) else 400, str(error)) from None
    _about(request, space)
    return JSONResponse({"id": space.id, "name": space.name, "description": " ".join(space.config["description"].split()), "team": bool(body.get("team")), "devices": await run_in_threadpool(service.getting, space.id), "note": await run_in_threadpool(service.left_out, space.id, caller)})


@records("space", "rename")
async def rename_space(request: Request) -> JSONResponse:
    """Gives a space another name. Its ID stays, and so does who can use it."""
    service = _service(request)
    body = _fields(await _body(request), {"name": (str,)})
    if not body.get("name"):
        raise ApiError(400, "name is required")
    space = _space(request)
    try:
        renamed = await run_in_threadpool(service.rename_space, space, body["name"])
    except SpaceError as error:
        raise ApiError(409 if isinstance(error, SpaceTaken) else 400, str(error)) from None
    _about(request, renamed)
    _record(request).targets = [space.name, renamed.name]
    return JSONResponse({"id": renamed.id, "name": renamed.name, "before": space.name})


@records("space", "default")
async def choose_default_space(request: Request) -> JSONResponse:
    """Chooses the space that the user has when they're signed in and name none."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"space": (str,)})
    if not body.get("space"):
        raise ApiError(400, "space is required")
    space = await run_in_threadpool(service.choose_default_space, body["space"], caller)
    _about(request, space)
    return JSONResponse({"id": space.id, "name": space.name})


@records("rebuild")
async def rebuild(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    await run_in_threadpool(service.index(space).rebuild)
    return JSONResponse({"space": space.name, "rebuilt": True})


@records("lint")
async def lint_space(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    found = await run_in_threadpool(lint.lint, space, service.index(space))
    _record(request).pages = [item.path for item in found if is_page_path(item.path)]
    return JSONResponse({"space": space.name, "findings": [{"code": item.code, "path": item.path, "line": item.line, "message": item.message} for item in found]})


@records("lint")
async def lint_worksheets(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    receipts = await run_in_threadpool(lint.open_worksheets, space, service.index(space))
    record = _record(request)
    record.mode, record.changes = "open" if receipts else None, [receipt["change"] for receipt in receipts]
    return JSONResponse({"space": space.name, "changes": receipts})


async def show_fragmentation(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    return JSONResponse({"space": space.name, **await run_in_threadpool(service.defragging, space)})


@records("defrag")
async def start_defrag(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    receipts = await run_in_threadpool(service.defrag, space)
    record = _record(request)
    record.mode, record.changes = "open" if receipts else None, [receipt["change"] for receipt in receipts]
    return JSONResponse({"space": space.name, "started": len(receipts), **await run_in_threadpool(service.defragging, space)})


async def list_changes(request: Request) -> JSONResponse:
    space = _space(request)
    found = await run_in_threadpool(lambda: [{**item, "held": item["status"] == "waiting" and waiting.held(space, item)} for item in review.summary(space.repo)])
    return JSONResponse({"space": space.name, "changes": found})


@records("view", "change")
async def show_change(request: Request) -> JSONResponse:
    space = _space(request)
    shown = await run_in_threadpool(review.detail, space.repo, request.path_params["change"])
    record = _record(request)
    record.changes = [shown["change"]]
    record.pages = [page["page"] for page in shown["pages"]]
    record.sources = [source["path"] for source in shown["sources"]]
    return JSONResponse(shown)


@records("approve")
async def decide_change(request: Request) -> JSONResponse:
    service, _ = _context(request)
    action = request.path_params["action"]
    if action not in ("approve", "reject", "redo", "undo"):
        raise ApiError(404, "the actions are approve, reject, redo, and undo")
    record = _record(request)
    record.action = action
    body = _fields(await _body(request), {"reason": (str,), "head": (str,), "redo": (bool,)})
    space = _space(request)
    change, head = request.path_params["change"], body.get("head")
    by = _by(request)
    if action == "undo":
        result = await run_in_threadpool(review.undo, space, change, by, body.get("reason") or "", bool(body.get("redo")))
        result["status"] = "undone"
    elif action == "approve":
        applied = await run_in_threadpool(review.approve, space, change, by, head)
        result = {"change": change, "status": "applied", "commit": applied.commit, "pages": applied.pages}
    elif action == "reject":
        commit = await run_in_threadpool(review.reject, space, change, by, body.get("reason") or "", head)
        result = {"change": change, "status": "rejected", "commit": commit}
    else:
        await run_in_threadpool(review.redo, space, change, head)
        result = {"change": change, "status": "queued"}
    record.changes, record.pages = [change, result.get("again")], result.get("pages") or ()
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


async def recent_changes(request: Request) -> JSONResponse:
    space = _space(request)
    start = _since(request.query_params.get("since") or "7d")
    limit = request.query_params.get("limit") or None
    if limit is not None and not (limit.isascii() and limit.isdigit() and int(limit) > 0):
        raise ApiError(400, "limit is a number of changes, from 1")
    return JSONResponse({"space": space.name, "since": start.isoformat(), "changes": await run_in_threadpool(review.recent, space.repo, space.senders, start, limit and int(limit))})


def _since(text: str) -> datetime:
    """The time that long ago."""
    match = SINCE.fullmatch(text)
    if match is None:
        raise ApiError(400, "since is a number of hours, days, or weeks, such as 12h, 7d, or 2w")
    return datetime.now().astimezone() - timedelta(hours=int(match[1]) * {"h": 1, "d": 24, "w": 168}[match[2]])


@records("recheck")
async def recheck_changes(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"dry_run": (bool,)})
    space = _space(request)
    dry_run = bool(body.get("dry_run"))
    record = _record(request)
    record.mode = "preview" if dry_run else None
    results = await run_in_threadpool(waiting.recheck, space, dry_run)
    record.changes = [item["change"] for item in results if item["changed"]]
    return JSONResponse({"space": space.name, "dry_run": dry_run, "changes": results}, background=BackgroundTask(service.refresh, space))


async def browse_space(request: Request) -> JSONResponse:
    return JSONResponse(await run_in_threadpool(browse.overview, request.state.space, _place(request).index))


@records("view", "page")
async def browse_page(request: Request) -> JSONResponse:
    service, space = _service(request), _place(request)
    shown = await run_in_threadpool(browse.page, space.index, request.query_params.get("path") or "")
    record = _record(request)
    record.pages = [shown["path"]]
    record.claims = [item["id"] for section in shown["sections"] for item in section["items"] if item["type"] == "claim"]
    used = await run_in_threadpool(_uses, service, space, page=[shown["path"]])
    return JSONResponse({**shown, "used": used})


async def show_uses(request: Request) -> JSONResponse:
    """When each of a space's pages was last used."""
    return JSONResponse(await run_in_threadpool(_uses, _service(request), _place(request), page=None))


def _uses(service: Service, space: Place, **wanted: list[str] | None) -> dict:
    """When pages or claims were last used, by path or ID, with the day the log starts and the days that uses are counted over."""
    return {"since": service.activity.since(), "days": USED_DAYS, **{f"{kind}s": service.activity.used(space.id, kind, names) for kind, names in wanted.items()}}


@records("keywords")
async def save_keywords(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"path": (str,), "keywords": (list,), "shown": (list,)})
    if not body.get("path") or body.get("keywords") is None or body.get("shown") is None:
        raise ApiError(400, "path, keywords, and shown are required")
    space = _space(request)
    _record(request).pages = [body["path"]] if is_page_path(body["path"]) else ()
    words = await run_in_threadpool(keywords.save, space, service.index(space), body["path"], body["keywords"], body["shown"])
    return JSONResponse({"keywords": words}, background=BackgroundTask(service.refresh, space))


@records("view", "source")
async def browse_source(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    shown = await run_in_threadpool(browse.raw_source, service.index(space), request.query_params.get("path") or "")
    _record(request).sources = [shown["path"]]
    return JSONResponse(shown)


@records("view", "claim")
async def browse_claim(request: Request) -> JSONResponse:
    service, space = _service(request), _place(request)
    shown = await run_in_threadpool(browse.claim, space.index, request.path_params["claim"])
    record = _record(request)
    record.claims, record.pages = [shown["id"]], [shown["page"]]
    return JSONResponse({**shown, "used": await run_in_threadpool(_uses, service, space, claim=[shown["id"]])})


@records("view", "search")
async def browse_search(request: Request) -> JSONResponse:
    query = " ".join((request.query_params.get("q") or "").split())
    if not query:
        raise ApiError(400, "q is required")
    record = _record(request)
    record.input_chars, record.text.query = len(query), query
    shown = await run_in_threadpool(browse.search, _place(request).index, query, _narrowed(request.query_params))
    record.found = shown["found"]
    for name, key in (("claims", "id"), ("pages", "page"), ("sources", "source")):
        setattr(record, name, [item[key] for item in shown["results"] if item.get(key)])
    return JSONResponse(shown)


def _narrowed(asked: Mapping[str, str]) -> Narrow:
    """What a search in the web UI is narrowed to."""
    for name, known in (("show", ("claims", "queued")), ("kind", KINDS), ("exact", ("1",)), ("related", ("0",)), ("archived", ("1",))):
        if asked.get(name) and asked[name] not in known:
            raise ApiError(400, f"{name} must be one of: {', '.join(known)}")
    since = _since(asked["since"]) if asked.get("since") else None
    return Narrow(asked.get("show") or None, asked.get("kind") or None, since, exact=bool(asked.get("exact")), related=not asked.get("related"), archived=bool(asked.get("archived")))


@records("view", "disputes")
async def browse_disputes(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    found = await run_in_threadpool(browse.disputes, space, service.index(space))
    _record(request).claims = [side["id"] for dispute in found for side in dispute["claims"]]
    _record(request).pages = [side["page"] for dispute in found for side in dispute["claims"]]
    return JSONResponse({"space": space.name, "disputes": found})


@records("tell")
async def ui_tell(request: Request) -> JSONResponse:
    """What a person adds in the web UI, on a channel of its own that no other request can name."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"source": (str,), "note": (str,), "confirm_personal_data": (bool,)})
    if body.get("source") is None:
        raise ApiError(400, "source is required")
    record = _record(request)
    record.input_chars = len(body["source"])
    space = _space(request)
    receipt = await run_in_threadpool(
        lambda: intake.tell(space, body["source"], channel="ui", client="knowr-ui", sent_by=_sent_by(caller), note=body.get("note"), confirm_personal_data=bool(body.get("confirm_personal_data")), sets_rules=_sets_rules(caller, space, "ui"))
    )
    record.sources, record.changes = [receipt["source"]], [receipt.get("change")]
    return JSONResponse(receipt, background=BackgroundTask(service.refresh, space))


@records("settle")
async def decide_dispute(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"keep": (list,), "remove": (list,), "reason": (str,)})
    keep, remove = body.get("keep") or [], body.get("remove") or []
    if not (keep or remove) or not all(isinstance(claim, str) for claim in [*keep, *remove]):
        raise ApiError(400, "keep and remove are lists of claim IDs that together name every claim in the dispute")
    space = _space(request)
    result = await run_in_threadpool(settle.decide, space, service.index(space), request.path_params["claim"], keep, remove, _by(request), body.get("reason") or "")
    record = _record(request)
    record.changes = [result["change"]]
    record.claims, record.pages = [*result["kept"], *result["removed"]], result["pages"]
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("archive")
async def set_archived(request: Request) -> JSONResponse:
    """Archives the claim or page a person names, or brings it back."""
    service, _ = _context(request)
    body = _fields(await _body(request), {"target": (str,), "back": (bool,)})
    if not body.get("target"):
        raise ApiError(400, "target is required: a claim's ID or a page's path")
    space, name, back = _space(request), _by(request), bool(body.get("back"))
    record = _record(request)
    record.action = "unarchive" if back else "archive"
    result = await run_in_threadpool(archive.archive, space, body["target"], name, back)
    record.claims, record.pages, record.changes = result["ids"], result["pages"], [result["change"]]
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("erase", "preview")
async def show_erase(request: Request) -> JSONResponse:
    """What erasing a source would take out, and the day the last of the debug log goes, which can quote it."""
    (service, _), space = _context(request), _space(request)
    shown = await run_in_threadpool(erase.preview, space, request.query_params.get("source") or "")
    _erased(_record(request), shown)
    return JSONResponse({**shown, "debug_until": await run_in_threadpool(service.logs.debug_until)})


def _erased(record: Record, shown: dict) -> None:
    """Records what erasing takes out, or would."""
    record.claims, record.pages, record.sources = [claim["id"] for claim in shown["claims"]], [claim["page"] for claim in shown["claims"]], shown["versions"]


@records("erase")
async def erase_source(request: Request) -> JSONResponse:
    """Erases the source a person names for good, if that still takes out what they were shown."""
    service, _ = _context(request)
    body = _fields(await _body(request), {"source": (str,), "key": (str,)})
    if not body.get("source") or not body.get("key"):
        raise ApiError(400, "source and key are required: a source's path, and the key that came with what erasing it takes out")
    record = _record(request)
    erased = await run_in_threadpool(service.erase, _space(request), body["source"], body["key"], _by(request))
    _erased(record, erased)
    record.changes = [erased["change"]]
    return JSONResponse(erased)


@records("sign-in", "password")
async def sign_in(request: Request) -> JSONResponse:
    """Trades a username and password for a sign-in's key."""
    service = _service(request)
    body = _fields(await _body(request), {"name": (str,), "password": (str,), "kind": (str,)})
    name, password, kind = body.get("name") or "", body.get("password") or "", body.get("kind") or SIGN_IN_KINDS[0]
    if kind not in SIGN_IN_KINDS:
        raise ApiError(400, f"kind must be one of {', '.join(SIGN_IN_KINDS)}")
    if not await run_in_threadpool(service.users.ready):
        raise ApiError(409, "knowr has no owner yet; run knowr setup to choose a username and password")
    user = await run_in_threadpool(service.users.get, name)
    if not await run_in_threadpool(service.passwords.check, name[:MAX_NAME], password, user and user.password):
        raise ApiError(401, "incorrect username or password")
    assert user is not None
    return JSONResponse(await run_in_threadpool(_signed_in, request, user, kind))


@records("sign-in", "setup")
async def set_up(request: Request) -> JSONResponse:
    """Gives the owner a username and password, for whoever has the code from knowr setup, and signs them in."""
    service = _service(request)
    body = _fields(await _body(request), {"code": (str,), "name": (str,), "password": (str,)})
    spent = ApiError(401, "that setup code was used already or has expired; run knowr setup for a new one")
    if not setup.valid(service.instance.setup_file, body.get("code") or ""):
        raise spent
    owner = await run_in_threadpool(service.users.owner)
    if owner is None:
        raise ApiError(409, "knowr has no owner to set up")
    hashed = await run_in_threadpool(passwords.hashed, body.get("password") or "")
    name = body.get("name") or owner.name
    await run_in_threadpool(service.users.check, owner.id, name)
    if not setup.used(service.instance.setup_file):
        raise spent
    user = await run_in_threadpool(lambda: service.users.change(owner.id, name=name, password=hashed, admin=True))
    await run_in_threadpool(service.sign_ins.end_all, user.id)
    return JSONResponse(await run_in_threadpool(_signed_in, request, user, SIGN_IN_KINDS[0]))


def _signed_in(request: Request, user: User, kind: str) -> dict:
    """A new sign-in for someone who proved who they are."""
    service = _service(request)
    lasts = service.time(SIGN_INS[kind], "sign_in_lasts")
    record = _record(request)
    record.user, record.user_id = user.name, user.id
    return {"key": service.sign_ins.create(user.id, kind, lasts), "user": user.shown(service.names()), "lasts": lasts}


async def show_me(request: Request) -> JSONResponse:
    """Who is signed in, and what they may do in each space."""
    service, caller = _context(request)
    return JSONResponse({"user": caller.user.shown(await run_in_threadpool(service.instance.spaces)) if caller.user else None})


@records("sign-out")
async def sign_out(request: Request) -> JSONResponse:
    await run_in_threadpool(_service(request).sign_ins.end, _presented(request))
    return JSONResponse({"signed_out": True})


@records("sign-out", "everywhere")
async def sign_out_all(request: Request) -> JSONResponse:
    service, caller = _context(request)
    await run_in_threadpool(service.sign_ins.end_all, _user(caller).id)
    return JSONResponse({"signed_out": True})


@records("password", "save")
async def change_password(request: Request) -> JSONResponse:
    """Changes the password of who is signed in, and signs them out everywhere else."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"password": (str,), "new": (str,)})
    user = _user(caller)
    if not await run_in_threadpool(service.passwords.check, user.name, body.get("password") or "", user.password):
        raise ApiError(403, "incorrect password")
    hashed = await run_in_threadpool(passwords.hashed, body.get("new") or "")
    await run_in_threadpool(lambda: service.users.change(user.id, password=hashed))
    await run_in_threadpool(service.sign_ins.end_all, user.id)
    return JSONResponse(await run_in_threadpool(_signed_in, request, user, SIGN_IN_KINDS[0]))


async def list_clients(request: Request) -> JSONResponse:
    """The user's clients, or everyone's for an administrator."""
    service, caller = _context(request)
    return JSONResponse({"clients": await run_in_threadpool(service.list_clients, None if caller.may(ADMIN) else _user(caller).id)})


@records("client", "create")
async def add_client(request: Request) -> JSONResponse:
    """Adds a client for the user, or for someone else if they administer knowr, with no more than that user may do,
    and returns its token, once. With number, a name that's taken gets a number after it. device names the user's device
    it's on, which goes in front of its name, as knowr's own device does for one that belongs to no user. Without spaces
    or every_space, it gets what its type starts with, in every space its device gets, or for one that isn't on a device,
    in the user's default space."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"name": (str,), "type": (str,), "spaces": (dict,), "every_space": (list,), "expires": (str,), "number": (bool,), "user": (str,), "agent": (str,), "device": (str,)})
    kind, user = body.get("type") or "agent", _user(caller)
    if body.get("user") and body["user"] not in (user.id, user.name):
        if not caller.may(ADMIN):
            raise ApiError(403, "only an administrator can add a client for someone else")
        user = await run_in_threadpool(service.users.needed, body["user"])
    if kind not in CLIENT_TYPES:
        raise ApiError(400, f"a client's type is one of {', '.join(CLIENT_TYPES)}")
    shared = CLIENT_TYPES[kind].shared
    if shared and not caller.may(ADMIN):
        raise ApiError(403, f"only an administrator can add a client of type {kind}")
    spaces, every_space = _given(body)
    if not spaces and every_space is None:
        spaces, every_space = ({}, CLIENT_TYPES[kind].given) if CLIENT_TYPES[kind].on_device else ({DEFAULT_PATH_SPACE: CLIENT_TYPES[kind].given}, ())
    more = {"expires": body.get("expires"), "agent": body.get("agent")}
    owner = None if shared else user.id
    name = body.get("name") or kind
    if CLIENT_TYPES[kind].on_device:
        await run_in_threadpool(_within, service, user, _others(spaces))
        client, token = await run_in_threadpool(lambda: service.add_client(name, kind, user, spaces, every_space or (), body.get("device"), bool(body.get("number")), **more))
    elif body.get("device"):
        raise ApiError(400, f"a client of type {kind} isn't on a device")
    else:
        found = await run_in_threadpool(_within, service, user, spaces, shared)
        name = on_device(name, service.devices.here().name) if shared else name
        name = await run_in_threadpool(service.clients.free_name, name, owner) if body.get("number") else name
        client, token = await run_in_threadpool(lambda: service.clients.add(name, kind, owner, found, every_space or (), **more))
    _record(request).targets = [client.id, client.name]
    device = service.devices.of(client.id)
    note = await run_in_threadpool(service.left_out, device.space, caller) if device and device.space else None
    return JSONResponse({"client": await run_in_threadpool(service.shown, client), "token": token, "note": note})


def _given(body: dict) -> tuple[dict[str, list[str]], list[str] | None]:
    """A client's permissions in each space, and in every other, from a request."""
    spaces, every_space = body.get("spaces") or {}, body.get("every_space")
    if not all(isinstance(given, list) and all(isinstance(one, str) for one in given) for given in (*spaces.values(), every_space or [])):
        raise ApiError(400, "spaces has a list of permissions for each space, and every_space is one")
    return spaces, every_space


def _others(spaces: dict[str, list[str]]) -> dict[str, list[str]]:
    """These spaces without a device's own, where its user can do everything."""
    return {which: given for which, given in spaces.items() if which not in (DEFAULT_PATH_SPACE, "device")}


def _within(service: Service, user: User | None, spaces: dict[str, list[str]], shared: bool = False, held: Client | None = None) -> dict[str, list[str]]:
    """These permissions by the ID of each space, which can be given by name, or as user for the user's own. _ is the
    user's default. Raises unless the user may do all of it, or what the client held has there already, or for a shared
    client, unless they all exist."""
    names, found = service.names(), {}
    for which, given in spaces.items():
        space = service.default_space(Caller(user)) if which == DEFAULT_PATH_SPACE else service.devices.user_space(user.id) if which == "user" else next((space for space, name in names.items() if which in (space, name)), None)
        if shared or user is None:
            if space is None:
                raise SpaceError(f"there's no space named {which!r}")
        elif space not in user.spaces:
            raise SpaceError(f"{user.name} has no space named {which!r}")
        elif missing := [need for need in given if not role_allows(user.spaces[space], need) and not (held and need in held.given(space))]:
            raise ApiError(403, f"{user.name} can't do this in space {names[space]}, so their client can't: {', '.join(missing)}")
        found[space] = given
    return found


@records("client", "save")
async def change_client(request: Request) -> JSONResponse:
    """Changes what a client may do in each of these spaces, to no more than its user may do. every_space changes what it
    may do in new ones, and with reset, in all that spaces doesn't name. It applies from its next request."""
    service, client = await _own_client(request)
    body = _fields(await _body(request), {"spaces": (dict,), "every_space": (list,), "reset": (bool,)})
    (spaces, every_space), reset = _given(body), bool(body.get("reset"))
    if not spaces and every_space is None:
        raise ApiError(400, "say which permissions it gets in which spaces")
    if reset and every_space is None:
        raise ApiError(400, "reset goes with every_space")
    user = await run_in_threadpool(service.users.needed, client.user) if client.user else None
    if CLIENT_TYPES[client.type].on_device:
        await run_in_threadpool(_within, service, user, _others(spaces), False, client)
        changed = await run_in_threadpool(service.change_client, client, user, spaces, every_space, reset)
    else:
        found = await run_in_threadpool(_within, service, user, spaces, client.shared, client)
        changed = await run_in_threadpool(service.clients.change, client.id, found, every_space, service.names() if client.shared else (), reset)
    return JSONResponse({"client": await run_in_threadpool(service.shown, changed)})


@records("client", "regenerate")
async def regenerate_token(request: Request) -> JSONResponse:
    """Gives a client a new token in place of the one it has, which also turns on one that went unused."""
    service, client = await _own_client(request)
    token = await run_in_threadpool(service.regenerate, client)
    return JSONResponse({"client": await run_in_threadpool(service.shown, client), "token": token})


@records("client", "remove")
async def remove_client(request: Request) -> JSONResponse:
    service, client = await _own_client(request)
    shown = await run_in_threadpool(service.shown, client)
    await run_in_threadpool(service.remove_clients, [client.id])
    return JSONResponse({"client": shown, "removed": True})


@records("client", "remove")
async def end_client(request: Request) -> JSONResponse:
    """Removes the client that asks, for a link that's removed on its device. It can name no other, and only one of type
    link can do it."""
    service, caller = _context(request)
    if caller.client is None or caller.client.type != "link":
        raise ApiError(403, "only a client of type link can remove itself")
    _record(request).targets = [caller.client.id, caller.client.name]
    await run_in_threadpool(service.remove_clients, [caller.client.id])
    return JSONResponse({"removed": True})


async def _own_client(request: Request) -> tuple[Service, Client]:
    """The client a request names, if it's the user's or they administer knowr."""
    service, caller = _context(request)
    try:
        client = await run_in_threadpool(service.clients.get, request.path_params["client"], None if caller.may(ADMIN) else _user(caller).id)
    except ClientError as error:
        raise ApiError(404, str(error)) from None
    _record(request).targets = [client.id, client.name]
    return service, client


async def list_devices(request: Request) -> JSONResponse:
    """The user's devices, or everyone's for an administrator, with the most that each type of client can have, and what
    each permission needs of a device, if it isn't the permission itself."""
    service, caller = _context(request)
    devices = await run_in_threadpool(service.list_devices, None if caller.may(ADMIN) else _user(caller).id)
    return JSONResponse({"devices": devices, "client_types": {name: asdict(kind) for name, kind in CLIENT_TYPES.items()}, "needs": NEEDS})


@records("device", "save")
async def change_device(request: Request) -> JSONResponse:
    """Gives a device another name, or permissions in spaces, or takes spaces from it, or replaces its public folders. It
    applies from the next request of each client on it."""
    service, device = await _own_device(request)
    body = _fields(await _body(request), {"name": (str,), "spaces": (dict,), "public_folders": (list,)})
    spaces, folders = body.get("spaces") or {}, body.get("public_folders")
    if not (body.get("name") or spaces) and folders is None:
        raise ApiError(400, "say which name, spaces, or public_folders it gets")
    if not all(permissions is None or (isinstance(permissions, list) and all(permission in IN_SPACE for permission in permissions)) for permissions in spaces.values()):
        raise ApiError(400, f"spaces has a list of permissions for each space, of {' and '.join(IN_SPACE)}, an empty one to take it away, or null for what a device starts with there")
    if not all(isinstance(folder, str) for folder in folders or ()):
        raise ApiError(400, "public_folders is a list of folders")
    changed = device
    if body.get("name"):
        await run_in_threadpool(service.check_rename, device, body["name"])
    if spaces or folders is not None:
        changed = await run_in_threadpool(service.change_device, device, spaces, folders)
    if body.get("name"):
        changed = await run_in_threadpool(service.rename_device, device, body["name"])
        _record(request).mode = "rename"
    return JSONResponse({"device": await run_in_threadpool(service.shown_device, changed), "before": device.label})


async def show_sharing(request: Request) -> JSONResponse:
    """The user's shared spaces, those that linked knowrs offer, what each of the user's devices shares with each, and what
    waits for them."""
    service, caller = _context(request)
    return JSONResponse(await run_in_threadpool(service.exchange.shown, _user(caller)))


@records("sharing", "save")
async def change_sharing(request: Request) -> JSONResponse:
    """Shares pages of one of the user's own devices with a space, or takes them out, or says what happens to what the
    device learns about them, or shares claims on them or keeps them back. A mode that lets go what was held back has to be
    confirmed."""
    service, body = _service(request), _fields(await _body(request), {"device": (str,), "space": (str,), "mode": (str,), "confirm": (bool,), "add": (list,), "take": (list,), "share": (dict,), "keep": (list,)})
    add, take, share, keep = body.get("add") or [], body.get("take") or [], body.get("share") or {}, body.get("keep") or []
    if not body.get("space") or ("mode" in body) + bool(take) + bool(add or share or keep) != 1:
        raise ApiError(400, "say which space, and either a mode, the pages to take out, or the pages to add and which claims to share and to keep")
    if body.get("mode") not in (None, *sharing.MODES):
        raise ApiError(400, f"mode is one of {', '.join(sharing.MODES)}, or null for the default")
    if not all(isinstance(one, str) for one in (*add, *take, *share.values(), *keep)):
        raise ApiError(400, "add and take are lists of pages' paths, share has the SHA-256 of each claim by its ID, and keep is a list of claims' IDs")
    device, record, exchange = await _sharing_device(request, body.get("device")), _record(request), service.exchange
    record.targets = [device.id, device.label]
    record.pages, record.claims = [*add, *take], [*share, *keep]
    if "mode" in body:
        found = await run_in_threadpool(exchange.set_mode, device, body["space"], body["mode"], bool(body.get("confirm")))
    elif take:
        record.mode = "remove"
        found = await run_in_threadpool(exchange.take, device, body["space"], take)
    elif add:
        record.mode = "share"
        found = await run_in_threadpool(exchange.add, device, body["space"], add, share, keep)
    else:
        record.mode = "share" if share else "keep"
        found = await run_in_threadpool(exchange.decide, device, body["space"], share, keep)
    record.space, record.space_id = found["space"], found["space_id"]
    service.share_now()
    return JSONResponse(found)


async def preview_sharing(request: Request) -> JSONResponse:
    """What a shared space would get from pages of one of the user's own devices."""
    asked = request.query_params
    pages = asked.getlist("page")
    if not pages:
        raise ApiError(400, "page is required")
    device = await _sharing_device(request, asked.get("device"))
    return JSONResponse(await run_in_threadpool(_service(request).exchange.preview, device, pages, asked.get("space")))


async def _sharing_device(request: Request, which: str | None) -> Device:
    """One of the user's own devices, or without a name, the one that knowr runs on."""
    service, caller = _context(request)
    user = _user(caller)
    device = await run_in_threadpool(service.devices.get, which, user.id) if which else await run_in_threadpool(service.devices.find, user)
    if device is None:
        raise ApiError(400, "say which device")
    return device


@records("sharing", "create")
async def new_shared_space(request: Request) -> JSONResponse:
    """Makes a shared space, for the device that knowr runs on and these others of the user's, each with its permissions."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"name": (str,), "description": (str,), "devices": (dict,)})
    if not body.get("name"):
        raise ApiError(400, "name is required")
    description, devices = _description(body), body.get("devices") or {}
    if not all(isinstance(permissions, list) and all(isinstance(one, str) for one in permissions) for permissions in devices.values()):
        raise ApiError(400, "devices has a list of permissions for each device")
    try:
        space = await run_in_threadpool(service.exchange.create, body["name"], description, devices, _user(caller))
    except SpaceError as error:
        raise ApiError(409 if isinstance(error, SpaceTaken) else 400, str(error)) from None
    record = _record(request)
    record.space, record.space_id, record.targets = space.name, space.id, [*devices]
    return JSONResponse({"id": space.id, "name": space.name})


@records("sharing", "rename")
async def change_shared_space(request: Request) -> JSONResponse:
    """Gives a shared space another name or description."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"name": (str,), "description": (str,)})
    if not (body.get("name") or body.get("description")):
        raise ApiError(400, "say which name or description it gets")
    space = await run_in_threadpool(service.exchange.managed, request.path_params["shared"], _user(caller))
    try:
        changed = await run_in_threadpool(service.exchange.change, space, body.get("name"), _description(body))
    except SpaceError as error:
        raise ApiError(409 if isinstance(error, SpaceTaken) else 400, str(error)) from None
    record = _record(request)
    record.space, record.space_id, record.targets = changed.name, changed.id, [space.name, changed.name]
    service.share_now()
    return JSONResponse({"id": changed.id, "name": changed.name, "before": space.name})


@records("sharing", "remove")
async def remove_shared_space(request: Request) -> JSONResponse:
    """Deletes a shared space. The pages stay where they came from."""
    service, caller = _context(request)
    space = await run_in_threadpool(service.exchange.managed, request.path_params["shared"], _user(caller))
    record = _record(request)
    record.space, record.space_id = space.name, space.id
    await run_in_threadpool(service.exchange.delete, space)
    return JSONResponse({"id": space.id, "name": space.name})


def _description(body: dict) -> str | None:
    description = body.get("description")
    if description is not None and not 0 < len(description.strip()) <= 500:
        raise ApiError(400, "description must be 1 to 500 characters")
    return description


@records("sharing", "answer")
async def answer_linked(request: Request) -> JSONResponse:
    """Accepts a space that a linked knowr offers this one, or declines it, or leaves one that was accepted. heard says
    whether that knowr knows."""
    service = _service(request)
    body = _fields(await _body(request), {"space": (str,), "accept": (bool,)})
    if not body.get("space") or body.get("accept") is None:
        raise ApiError(400, "space and accept are required")
    name, heard = await run_in_threadpool(service.links.answer, body["space"], body["accept"])
    record = _record(request)
    record.space, record.targets = name, [ACCEPTED if body["accept"] else DECLINED]
    return JSONResponse({"space": name, "accepted": body["accept"], "heard": heard})


@records("device", "remove")
async def remove_device(request: Request) -> JSONResponse:
    """Removes a device, with its clients. What they sent stays."""
    service, device = await _own_device(request)
    shown = await run_in_threadpool(service.shown_device, device)
    clients = await run_in_threadpool(service.remove_device, device)
    return JSONResponse({"device": shown, "clients": clients})


async def _own_device(request: Request) -> tuple[Service, Device]:
    """The device a request names, if it's the user's or they administer knowr."""
    service, caller = _context(request)
    try:
        device = await run_in_threadpool(service.devices.get, request.path_params["device"], None if caller.may(ADMIN) else _user(caller).id)
    except DeviceError as error:
        raise ApiError(404, str(error)) from None
    _record(request).targets = [device.id, device.label]
    return service, device


async def list_links(request: Request) -> JSONResponse:
    """The knowrs on other devices that this one gets copies from, and the copies."""
    return JSONResponse({"links": await run_in_threadpool(_service(request).links.shown)})


@records("link", "create")
async def add_link(request: Request) -> JSONResponse:
    """Links to a knowr on another device, and gets the first copies. With check, it needs no token, and only says whether a
    link could be made."""
    service = _service(request)
    body = _fields(await _body(request), {"url": (str,), "token": (str,), "certificate": (str,), "rules": (bool,), "check": (bool,)})
    if not body.get("url") or not (body.get("token") or body.get("check")):
        raise ApiError(400, "url and token are required")
    if body.get("check"):
        await run_in_threadpool(service.links.check, body["url"], body.get("certificate"))
        _record(request).recorded = False
        return JSONResponse({"link": None})
    link = await run_in_threadpool(service.links.add, body["url"], body["token"], body.get("certificate"), bool(body.get("rules")))
    _record(request).targets = [link.id]
    await run_in_threadpool(service.links.update)
    return JSONResponse({"link": next((shown for shown in await run_in_threadpool(service.links.shown) if shown["id"] == link.id), None)})


@records("link", "remove")
async def remove_link(request: Request) -> JSONResponse:
    """Removes a link, with its token and copies, and says whether its token was ended too."""
    link, ended = await run_in_threadpool(_service(request).links.remove, request.path_params["link"])
    _record(request).targets = [link.id]
    return JSONResponse({"url": link.url, "ended": ended})


@records("device", "request")
async def ask_to_connect(request: Request) -> JSONResponse:
    """Takes a device's request to connect what's on it, from anyone, and returns the device setup code that someone
    signed in has to enter, and the secret that picks up the tokens. It names only the device and what to connect."""
    service, body = _service(request), _fields(await _small(request), {"device": (str,), "clients": (list,)})
    wanted = [_fields(one, {"type": (str,), "agent": (str,), "name": (str,)}, "each of clients: ") for one in body.get("clients") or ()]
    asked, secret = await run_in_threadpool(service.requests.ask, body.get("device") or "", wanted)
    _record(request).targets = [asked.device]
    return JSONResponse({"code": connecting.shown(asked.code), "secret": secret, "seconds": connecting.LASTS, "every": connecting.EVERY})


@records("device", "connect")
async def pick_up_tokens(request: Request) -> JSONResponse:
    """Tells the device with this secret whether its request still waits or was refused, or gives it its tokens, once."""
    service, body = _service(request), _fields(await _small(request), {"secret": (str,)})
    found, device = await run_in_threadpool(service.picked_up, body.get("secret") or "")
    _record(request).recorded = found["status"] != "waiting"
    _record(request).targets = [device.id, device.label] if device else []
    return JSONResponse(found)


async def count_requests(request: Request) -> JSONResponse:
    """How many requests to connect are waiting. What they are is only for someone with the device setup code."""
    service, _ = _context(request)
    return JSONResponse({"waiting": await run_in_threadpool(service.requests.count)})


async def look_at_request(request: Request) -> JSONResponse:
    """What the request with this device setup code asks for, and what its device would get."""
    service, caller, body = await _typed(request, {"name": (str,)})
    look = lambda asked: service.asked_for(asked, _user(caller), body.get("name"))
    return JSONResponse(await run_in_threadpool(_decide, service, caller, body, look))


@records("device", "approve")
async def approve_request(request: Request) -> JSONResponse:
    """Approves the request with this device setup code. The device is the user's, and connected once it picks up its
    tokens. device is the ID of the one they saw, or null for a new one."""
    service, caller, body = await _typed(request, {"name": (str,), "device": (str,)})
    if "device" not in body:
        raise ApiError(400, "device is required: its ID, as POST requests gives it, or null for a new one")

    def approve(asked: connecting.Request) -> tuple[str, Device | None, str | None]:
        device = service.approve(asked, _user(caller), body.get("name"), body["device"])
        name = body.get("name") or asked.device
        return name, device, None if device else service.left_out(own_name(service.instance, _user(caller), name), caller)

    name, device, note = await run_in_threadpool(_decide, service, caller, body, approve)
    _record(request).targets = [device.id, name] if device else [name]
    return JSONResponse({"name": name, "note": note})


@records("device", "refuse")
async def refuse_request(request: Request) -> JSONResponse:
    """Refuses the request with this device setup code, which its device is told."""
    service, caller, body = await _typed(request, {})

    def refuse(asked: connecting.Request) -> str:
        asked.refused = True
        return asked.device

    device = await run_in_threadpool(_decide, service, caller, body, refuse)
    _record(request).targets = [device]
    return JSONResponse({"refused": device})


async def _typed(request: Request, more: dict[str, tuple[type, ...]]) -> tuple[Service, Caller, dict]:
    """The service, who sent this about a request to connect, and its body, which has the device setup code."""
    service, caller = _context(request)
    body = _fields(await _body(request), {"code": (str,), **more})
    if not body.get("code"):
        raise ApiError(400, "code is required: the device setup code that the device shows")
    return service, caller, body


def _decide(service: Service, caller: Caller, body: dict, what: Callable[[connecting.Request], Any]) -> Any:
    """What this does with the request that has the device setup code in the body."""
    with service.requests.typed(body["code"], _user(caller).id) as asked:
        return what(asked)


async def list_users(request: Request) -> JSONResponse:
    service, _ = _context(request)
    names = await run_in_threadpool(service.instance.spaces)
    return JSONResponse({"users": [user.shown(names) for user in await run_in_threadpool(service.users.all)]})


USER_FIELDS = {"name": (str,), "password": (str,), "admin": (bool,), "spaces": (dict,), "priority": (int,)}


@records("user", "create")
async def add_user(request: Request) -> JSONResponse:
    service, _ = _context(request)
    values = await _user_values(request)
    name = values.pop("name", None)
    if not name:
        raise ApiError(400, "name is required")
    user = await run_in_threadpool(lambda: service.users.add(name, **values))
    _record(request).targets = [user.id, user.name]
    return JSONResponse({"user": user.shown(service.names())})


@records("user", "save")
async def change_user(request: Request) -> JSONResponse:
    """Changes what's given of a user. A new password signs them out everywhere."""
    service, _ = _context(request)
    before = await run_in_threadpool(_known_user, request)
    values = await _user_values(request, before)
    user = await run_in_threadpool(lambda: service.users.change(before.id, **values))
    if "password" in values:
        await run_in_threadpool(service.sign_ins.end_all, user.id)
    if "spaces" in values:
        await run_in_threadpool(service.exchange.gather)
    _record(request).targets = [user.id, user.name]
    return JSONResponse({"user": user.shown(service.names())})


@records("user", "remove")
async def remove_user(request: Request) -> JSONResponse:
    """Removes a user, with their clients and devices. What they added stays."""
    service, _ = _context(request)
    before = await run_in_threadpool(_known_user, request)
    user = await run_in_threadpool(service.users.remove, before.id)
    clients = [client for client in await run_in_threadpool(service.clients.all) if client.user == user.id]
    await run_in_threadpool(service.remove_clients, [client.id for client in clients])
    await run_in_threadpool(service.devices.leave, user.id, service.users.owner().id)
    await run_in_threadpool(service.exchange.gather)
    await run_in_threadpool(service.sign_ins.end_all, user.id)
    _record(request).targets = [user.id, user.name, *(client.id for client in clients)]
    return JSONResponse({"user": user.shown(service.names()), "clients": [client.name for client in clients]})


async def _user_values(request: Request, user: User | None = None) -> dict:
    """What a request says of a user, with the password hashed. Only the user has a role in a space that's their own or
    their device's, which isn't kept."""
    values = {name: value for name, value in _fields(await _body(request), USER_FIELDS).items() if value is not None}
    if "spaces" in values:
        ids, owned = {name: space for space, name in _service(request).names().items()}, _service(request).devices.owned()
        roles = {}
        for which, role in values["spaces"].items():
            space = ids.get(which, which)
            if space not in ids.values() or not isinstance(role, str):
                raise ApiError(400, f"spaces gives a role in each space; there's no space named {which!r}" if space not in ids.values() else "a role is a name")
            if space not in owned:
                roles[space] = role
            elif user is None or owned[space] != user.id:
                raise ApiError(400, f"{which} is someone's own space or their device's, so no one else can have a role in it")
        values["spaces"] = roles
    if "password" in values:
        values["password"] = await run_in_threadpool(passwords.hashed, values["password"])
    return values


def _known_user(request: Request) -> User:
    try:
        return _service(request).users.needed(request.path_params["user"])
    except UserError as error:
        raise ApiError(404, str(error)) from None


async def show_health(request: Request) -> JSONResponse:
    """What the Health page shows: all of it for an administrator, and for anyone else, only what's theirs."""
    service, caller = _context(request)
    whole, names = caller.may(ADMIN), await run_in_threadpool(service.instance.spaces)
    found = await run_in_threadpool(service.health.snapshot)
    if not whole:
        found["parts"] = _own_parts(found["parts"], _user(caller), await run_in_threadpool(service.clients.all))
    for part in found["parts"]:
        if part["part"] == "distill":
            part["state"] = {**part["state"], "queue": await run_in_threadpool(service.queued, part["state"], None if whole else _user(caller).spaces)}
        part["state"] = await run_in_threadpool(service.named, part["state"])
        part["retry"] = [[names.get(space, space), change] for space, change in part["retry"]]
    found["container"], found["address"] = service.container, f"http://127.0.0.1:{service.agent_port}"
    found["client_types"] = {name: asdict(kind) for name, kind in CLIENT_TYPES.items()}
    found |= await run_in_threadpool(service.used)
    found["debugging"] = service.logs.debugging if service.logs.debug() else None
    found["changed"] = service.logs.changed
    found["problems"] += [problem for problem in (service.logs.problem, service.activity.problem) if problem] + await run_in_threadpool(service.space_problems if whole else service.instance.space_problems)
    found["distilling"] = await run_in_threadpool(service.distilling)
    if not whole:
        found["distilling"]["spaces"] = {name: sent for name, sent in found["distilling"]["spaces"].items() if name in [names[space] for space in _user(caller).spaces if space in names]}
    if whole:
        found["problems"] += await run_in_threadpool(service.exchange.problems)
    if found["distilling"]["problem"]:
        problem = found["distilling"]["problem"]
        found["problems"].append(problem[:1].upper() + problem[1:])
    found["links"] = await run_in_threadpool(service.links.shown) if whole else []
    found["problems"] += [f"The link to {link['url']}: {link['problem']}" for link in found["links"] if link["problem"]]
    found["search"] = await run_in_threadpool(service.searching)
    if found["search"]["problem"]:
        found["problems"].append(f"Searches match words only: {found['search']['problem']}")
    if not whole:
        user = _user(caller)
        found["clients"] = [client for client in found["clients"] if client["user"] == user.name]
        found["week"] = {space: week for space, week in found["week"].items() if user.may(VIEW, space)}
        found |= {"problems": [], "refused": {"count": 0, "last": None}}
    found["week"] = {names[space]: week for space, week in found["week"].items() if space in names}
    return JSONResponse(found)


def _own_parts(parts: list[dict], user: User, clients: list[Client]) -> list[dict]:
    """The user's own watchers and sessions, and what distills their spaces, with what it did in them."""
    ids = {client.id for client in clients if client.user == user.id}
    elsewhere = {client.id for client in clients if client.shared and not any(map(client.given, user.spaces))}
    sees = lambda item: isinstance(item, dict) and user.may(VIEW, str(item.get("space")))
    own = [part for part in parts if part["client"] in ids]
    for part in parts:
        if part["part"] == "distill" and part["client"] not in elsewhere:
            state = {name: [item for item in value if sees(item)] if name in ("failures", "runs") else value for name, value in part["state"].items() if name != "problem" and (name != "working" or sees(value))}
            own.append({**part, "state": {**state, "given_up": len(state.get("failures") or [])}, "retry": [key for key in part["retry"] if user.may(VIEW, key[0])]})
    return own


async def show_log(request: Request) -> JSONResponse:
    """The access log's newest records that match, a page at a time. The first page has the clients there are to choose
    from, and the day the log starts."""
    service, _ = _context(request)
    asked = request.query_params
    limit = asked.get("limit") or str(PAGE)
    if not (limit.isascii() and limit.isdigit() and 0 < int(limit) <= MOST):
        raise ApiError(400, f"limit is a number of records, from 1 to {MOST}")
    wanted = replace(await _wanted(service, asked), since=_moment(asked, "since"), until=_moment(asked, "until"))
    try:
        found = await run_in_threadpool(service.activity.find, wanted, asked.get("after"), int(limit))
    except ValueError as error:
        raise ApiError(400, str(error)) from None
    if "after" not in asked:
        found |= {"clients": await run_in_threadpool(service.activity.clients), "starts": service.activity.since()}
    return JSONResponse(found)


async def count_log(request: Request) -> JSONResponse:
    """How many of the access log's records match, from each edge up to the next."""
    service, _ = _context(request)
    asked = request.query_params
    edges = [_time("edge", value) for value in asked.getlist("edge")]
    if len(edges) > MOST_EDGES:
        raise ApiError(400, f"there can be {MOST_EDGES} edges at most")
    try:
        return JSONResponse(await run_in_threadpool(service.activity.count, await _wanted(service, asked), edges, asked.get("after")))
    except ValueError as error:
        raise ApiError(400, str(error)) from None


async def _wanted(service: Service, asked: QueryParams) -> Filter:
    """Which of the log's records a request asks for, whenever they were."""
    known = files.schema("access")["properties"]
    chosen = {name: asked.getlist(name) for name in ("type", "action", "trigger", "outcome", "client", "space") if name in asked}
    for name, values in chosen.items():
        if wrong := [value for value in values if value not in known[name].get("enum", values)]:
            raise ApiError(400, f"there's no {name} {wrong[0]!r}; there are {', '.join(known[name]['enum'])}")
    if "space" in chosen:
        ids = {name: space for space, name in (await run_in_threadpool(service.instance.spaces)).items()}
        chosen["space"] = [ids.get(which, which) for which in chosen["space"]]
    return Filter(fields=chosen, search=asked.get("search") or "")


def _moment(asked: Mapping[str, str], name: str) -> datetime | None:
    return _time(name, asked[name]) if asked.get(name) else None


def _time(name: str, value: str) -> datetime:
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None:
        raise ApiError(400, f"{name} is a time with its zone, such as 2026-03-04T08:00:00Z")
    return moment


async def show_logged(request: Request) -> JSONResponse:
    """One record, with its text if the debug log has it. Showing text is recorded, as showing a page is."""
    service, _ = _context(request)
    found = await run_in_threadpool(service.activity.one, request.path_params["record"])
    if found is None:
        raise ApiError(404, "the access log has no such record")
    if found["text"]:
        record = _record(request)
        record.action, record.mode, record.targets = "view", "log", [found["record"]["id"]]
    return JSONResponse(found)


async def show_setups(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse({"agents": connect.setups(service.container, service.agent_port)})


async def show_model(request: Request) -> JSONResponse:
    """The model that distills, and the IDs of the only spaces it's sent, if it's hosted."""
    service, _ = _context(request)
    return JSONResponse({"model": await run_in_threadpool(choice.chosen, service.instance), "spaces": await run_in_threadpool(choice.spaces, service.instance)})


@records("model", "use")
async def use_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"model": (str,), "spaces": (list,)})
    if not body.get("model"):
        raise ApiError(400, "model is required: a name in models.yaml")
    spaces = body.get("spaces") or []
    if not all(isinstance(which, str) for which in spaces):
        raise ApiError(400, "spaces is a list of names")
    used = await run_in_threadpool(service.use_model, body["model"], spaces)
    name, before = used["name"], used["before"]
    _record(request).targets = ["distill.model", name]
    note = LOCKED if name in service.health.locked() else None
    return JSONResponse({"name": name, "model": used["model"], "spaces": used["spaces"], "limit": used["limit"], "before": before, "note": note})


async def show_search_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse(await run_in_threadpool(service.searching))


@records("model", "use")
async def use_search_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"model": (str,)})
    if not body.get("model"):
        raise ApiError(400, "model is required: built-in, or a search model's name in models.yaml")
    name = body["model"]
    before = await run_in_threadpool(service.search.use, name)
    _record(request).targets = ["search.model", name]
    if before != name:
        service.read_again()
    return JSONResponse({"name": name, "before": before, "enabled": service.search.listing()["enabled"]})


@records("reindex")
async def reindex(request: Request) -> JSONResponse:
    service, _ = _context(request)
    await run_in_threadpool(service.reindex)
    return JSONResponse({"started": True})


async def health_report(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"id": (str,), "part": (str,), "every": (int, float), "state": (dict,), "usage": (dict,), "loaded": (dict,), "busy": (int, float), "ending": (bool,)})
    record = _record(request)
    if not caller.may(ADMIN) and not (caller.client and body.get("part") == CLIENT_TYPES[caller.client.type].part):
        raise ApiError(403, f"this caller can't report on {body.get('part')}")
    sent_by(record, caller)
    reported_by = {name: getattr(record, name) for name in ("client", "client_version", "client_id", "client_name", "interface", "session", "user", "user_id")}
    if isinstance(body.get("state"), dict):
        body["state"] = await run_in_threadpool(service.by_id, body["state"], caller)
    return JSONResponse(service.health.report(body, reported_by, caller.device is not None and not caller.device.here))


@records("disconnect")
async def disconnect_session(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"id": (str,)})
    client = service.health.disconnect(body.get("id") or "")
    _record(request).targets = [body["id"]]
    return JSONResponse({"client": client})


@records("retry")
async def retry_change(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"space": (str,), "change": (str,)})
    space = await run_in_threadpool(service.instance.space, body.get("space") or "")
    names = service.health.retry_change(space.id, body.get("change") or "")
    _about(request, space)
    record = _record(request)
    record.changes, record.targets = [body["change"]], names
    return JSONResponse({"names": names})


@records("pause")
async def control_part(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"part": (str,), "folder": (str,), "client": (str,)})
    action = request.path_params["action"]
    record = _record(request)
    if action in TYPES:
        record.action = action
    try:
        client = await run_in_threadpool(service.clients.get, body["client"]) if body.get("client") else None
    except ClientError as error:
        raise ApiError(404, str(error)) from None
    name = await run_in_threadpool(service.health.control, action, body.get("part"), body.get("folder"), client and client.id, client and client.name)
    record.targets = [body["part"] + (f"/{body['folder']}" if body.get("folder") else "")]
    return JSONResponse({"name": name})


async def show_settings(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    return JSONResponse(await run_in_threadpool(settings.show, service.instance, space))


@records("settings")
async def save_settings(request: Request) -> JSONResponse:
    service, caller = _context(request)
    space = _space(request)
    body = _fields(await _body(request), {"settings": (dict,), "versions": (dict,), "confirm": (bool,)})
    if any(key.startswith("instance.") for key in body.get("settings") or {}) and not caller.may(ADMIN):
        raise ApiError(403, "only an administrator can change settings for the whole knowr")
    shares, confirmed = (body.get("settings") or {}).get("instance.sharing.mode") == sharing.AUTOMATIC, bool(body.get("confirm"))

    def saved() -> dict:
        with service.exchange.automatic_by_default(_user(caller), confirmed) if shares else contextlib.nullcontext([]) as held:
            return settings.save(service.instance, space, body.get("settings") or {}, body.get("versions") or {}, confirmed, held)

    found = await run_in_threadpool(saved)
    _record(request).targets = list(body["settings"])
    if (body.get("settings") or {}).get("instance.sharing.mode") in (sharing.ASK_FIRST, sharing.OFF):
        await run_in_threadpool(service.exchange.less_by_default)
        service.share_now()
    if any(key.startswith("instance.search.") for key in body.get("settings") or {}):
        service.read_again()
    return JSONResponse(found)


async def show_models(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse(await run_in_threadpool(settings.show_models, service.instance))


@records("model", "save")
async def save_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    name = request.path_params["name"]
    body = _fields(await _body(request), {"entry": (dict,), "version": (str,), "confirm": (bool,)})
    found = await run_in_threadpool(settings.save_model, service.instance, name, body.get("entry") or {}, body.get("version"), bool(body.get("confirm")))
    _record(request).targets = [name]
    if found["searches"] == name:
        service.read_again()
    return JSONResponse(found)


@records("model", "remove")
async def remove_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    name = request.path_params["name"]
    found = await run_in_threadpool(settings.remove_model, service.instance, name, request.query_params.get("version"))
    _record(request).targets = [name]
    return JSONResponse(found)


async def show_vacuum(request: Request) -> JSONResponse:
    service, _ = _context(request)
    found = await run_in_threadpool(settings.show_vacuum, service.instance, service.vacuum_space)
    return JSONResponse({**found, "sends_to": await run_in_threadpool(service.vacuum_sends)})


@records("settings")
async def save_vacuum(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"space": (str,), "folders": (list,), "watch": (dict,), "version": (str,), "confirm": (bool,)})
    wanted = {key: body[key] for key in ("space", "folders", "watch") if body.get(key) is not None}
    await run_in_threadpool(service.check_collected)
    found = await run_in_threadpool(settings.save_vacuum, service.instance, wanted, body.get("version"), service.vacuum_space, service.losing, bool(body.get("confirm")), service.unsendable)
    _record(request).targets = [f"vacuum.{key}" for key in wanted]
    removed = await run_in_threadpool(service.check_collected)
    return JSONResponse({**found, "sends_to": await run_in_threadpool(service.vacuum_sends), "removed": removed})


async def vacuum_file(request: Request) -> JSONResponse:
    service, _ = _context(request)
    with contextlib.suppress(ReadOnly), service.gate:
        await run_in_threadpool(service.check_collected)
    return JSONResponse(await run_in_threadpool(settings.vacuum_text, service.instance))


@records("restart")
async def restart_server(request: Request) -> JSONResponse:
    """Starts knowr over in the same container, once this answer is sent, if what it reads when it starts is right."""
    service, _ = _context(request)
    if service.stop is None:
        raise ApiError(409, "knowr can't restart now")
    try:
        await run_in_threadpool(check_files, service.instance, service.users, service.clients, service.devices)
    except StartError as error:
        raise ApiError(409, f"knowr wouldn't start again: {error}") from None
    _record(request).targets = ["knowr"]
    service.restarting = True
    asyncio.get_running_loop().call_later(RESTART_WAIT, service.stop)
    return JSONResponse({"restarting": True}, 202)


@records("read-only")
async def switch_read_only(request: Request) -> JSONResponse:
    """Turns read-only mode on or off. The answer that it's on comes once nothing is being written."""
    service, _ = _context(request)
    on = _fields(await _body(request), {"on": (bool,)}).get("on")
    if on is None:
        raise ApiError(400, "on is required: true turns read-only mode on, and false turns it off")
    _record(request).mode = "on" if on else "off"
    return JSONResponse({"read_only": await run_in_threadpool(service.set_read_only, on)})


MCP_REQUEST_HEADERS = ("authorization", "content-type", "accept", "user-agent", "mcp-session-id", "mcp-protocol-version", "last-event-id")
MCP_RESPONSE_HEADERS = ("content-type", "mcp-session-id", "mcp-protocol-version", "allow")


async def mcp_endpoint(request: Request) -> Response:
    mcp: MCPServer | None = request.app.state.mcp
    if mcp is None:
        raise ApiError(404, "MCP over HTTP is off: the knowr-mcp package isn't installed")
    body = await _raw_body(request)
    headers = {name: value for name in MCP_REQUEST_HEADERS if (value := request.headers.get(name)) is not None}
    headers["Knowr-Tools"] = " ".join(_tools(request.state.caller))
    try:
        status, answer_headers, data = await run_in_threadpool(mcp.forward, request.method, headers, body)
    except OSError:
        log.exception("passing a request to the MCP server failed")
        raise ApiError(502, "the MCP server isn't answering; the service log has the details") from None
    kept = {name: value for name, value in answer_headers if name.lower() in MCP_RESPONSE_HEADERS}
    return Response(data, status, headers=kept)


def check(request: Request, need: str, *, user: bool = False) -> None:
    """Refuses a request that lacks what its route needs. For a route about a space, that's in the space it names,
    which _space() then returns, or for a question, _asked(). user refuses every client, whatever it was given."""
    caller: Caller | None = request.state.caller
    if need == NOTHING:
        return
    if caller is None:
        raise ApiError(401, "a valid token is required")
    if user and caller.client:
        raise ApiError(403, "only someone who signed in can do this")
    service, name = _service(request), request.path_params.get("space")
    if name is None:
        if not caller.may(need):
            raise ApiError(403, "only an administrator can do this" if need == ADMIN else f"this needs {need}")
        return
    try:
        if need == ASK:
            request.state.asked = service.asked(name, caller)
            return _about(request, *request.state.asked)
        request.state.about = None
        if need in (VIEW, COPY, SHARE):
            request.state.place = place = service.viewed(name, caller, need)
            request.state.space = None if place.read_only else place.index.space
            return _about(request, place)
        if need == TELL:
            space, request.state.about = service.told(name, caller)
        else:
            space = service.space(name, caller, need)
        request.state.space = space
    except (ApiError, SpaceError) as error:
        if isinstance(error, SpaceError) and (place := service.read_only(name, caller, ASK)):
            _about(request, place)
            raise ApiError(403, _only_read(place)) from None
        with contextlib.suppress(SpaceError):
            _about(request, service.instance.space(name))
        raise
    _about(request, space)


def _service(request: Request) -> Service:
    return request.app.state.service


def _context(request: Request) -> tuple[Service, Caller]:
    caller = request.state.caller
    if not isinstance(caller, Caller):
        raise RuntimeError("no caller on the request")
    return _service(request), caller


def _record(request: Request) -> Record:
    """The request's record for the access log, to add to."""
    return request.state.record


def _about(request: Request, *spaces: Space | Place) -> None:
    """Has the request's record name the space it's about, or list the IDs of several."""
    record, only = _record(request), spaces[0] if len(spaces) == 1 else None
    record.space, record.space_id = (only.name, only.id) if only else (None, None)
    record.spaces = [space.id for space in spaces]


def _space(request: Request) -> Space:
    """The space the request names, which check() has allowed, if it has more than what's shared or copied."""
    if request.state.space is None:
        raise ApiError(403, _only_read(_place(request)))
    return request.state.space


def _place(request: Request) -> Place:
    """The space the request reads, which check() has allowed."""
    return request.state.place


def _only_read(place: Place) -> str:
    """Why nothing here can change a space."""
    if place.kept_on:
        return f"{place.name} is kept on {place.kept_on}, and only read here; what changes it has to be done there"
    return f"{place.name} has pages that devices share, and is only read; a page is changed in the space it's shared from"


def _asked(request: Request) -> list[Place]:
    """The spaces that a question is asked of, which check() has allowed."""
    return request.state.asked


def _user(caller: Caller) -> User:
    if caller.user is None:
        raise ApiError(409, "knowr has no owner yet; run knowr setup")
    return caller.user


def _presented(request: Request) -> str:
    """The token or sign-in key a request came with."""
    return request.headers.get("authorization", "").partition(" ")[2].strip()


def _sent_by(caller: Caller) -> dict[str, str]:
    """The IDs of who a source came from, for its envelope."""
    found = {"user_id": caller.user, "client_id": caller.client, "device_id": caller.device}
    return {name: one.id for name, one in found.items() if one}


def _device(caller: Caller) -> str | None:
    """The device whose files a vacuum sends, by its ID; None for the one that knowr runs on. That one's vacuum uses the
    socket, so over the network, it's another device's that was added without its name."""
    if caller.client is None or caller.local:
        return None
    if caller.device is None or caller.device.here:
        raise ApiError(409, f"{caller.client.name} is on the device that knowr runs on, so it can't send another's files; for this one, add another with knowr client add knowr-vacuum --type vacuum --device NAME")
    return caller.device.id


def _sets_rules(caller: Caller, space: Space, channel: str) -> bool:
    """Whether what this caller tells knowr can be a standing rule: a client needs to be given that, and a person needs
    to have signed in. What comes over MCP is an agent's, whoever signed in."""
    if caller.client:
        return caller.may(RULES, space.id)
    return caller.user is not None and channel != "mcp"


def _by(request: Request) -> str:
    """The name to record a decision under: who signed in."""
    return _user(_context(request)[1]).name


async def _small(request: Request) -> Any:
    """The body of a request that anyone can send, which has to be short and arrive soon."""
    try:
        async with asyncio.timeout(SMALL_WAIT):
            return await _body(request, MAX_SMALL)
    except TimeoutError:
        raise ApiError(408, "the request took too long to arrive") from None


async def _added(request: Request) -> Any:
    """The body of a request that adds something, which counts toward what a client can add in an hour."""
    service, caller = _context(request)
    client = caller.client
    return await _body(request, count=(lambda size: service.allowance.take(client.id, size)) if client else None)


async def _body(request: Request, most: int = MAX_BODY, count: Callable[[int], None] | None = None) -> Any:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        raise ApiError(415, "send the request body as application/json")
    body = await _raw_body(request, most)
    if count:
        count(len(body))
    try:
        return json.loads(body, parse_constant=_no_constant)
    except (ValueError, RecursionError):
        raise ApiError(400, "the request body isn't valid JSON") from None


async def receive(request: Request, most: int = MAX_BODY) -> None:
    """Waits for a request's body, which its endpoint then reads."""
    request.state.body = await _raw_body(request, most)


async def _raw_body(request: Request, most: int = MAX_BODY) -> bytes:
    if (received := getattr(request.state, "body", None)) is not None:
        return received
    length = request.headers.get("content-length")
    if length is not None and (not length.isdigit() or int(length) > most):
        raise ApiError(413, f"the request body is larger than {most:,} bytes")
    chunks, size = [], 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > most:
            raise ApiError(413, f"the request body is larger than {most:,} bytes")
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
