"""The HTTP API's endpoints. Each checks a request, asks the service, and answers with JSON."""

import asyncio
import json
import re
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from knowr import __version__, archive, browse, choice, connect, distill, erase, files, intake, keywords, lint, members, review, settings, settle, waiting
from knowr.access import TYPES, Record, client_id, records
from knowr.activity import MOST, PAGE, USED_DAYS, Filter
from knowr.ask import Narrow
from knowr.children import Adapter
from knowr.instance import DEFAULT_SPACE, Space, SpaceError, SpaceTaken, current_timezone, is_page_path
from knowr.pages import KINDS
from knowr.service import LOCKED, SIGN_IN_WAIT, ApiError, Caller, Service, StartError, check_files, log
from knowr.worksheets import DEFRAG_INSTRUCTIONS, INSTRUCTIONS as INTERPRET

SINCE = re.compile(r"([1-9][0-9]{0,4})([hdw])")
MAX_BODY = 8 * 1024 * 1024
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "preset", "worksheet", "defrag-operations", "instructions", "defrag", "access", "debug")
HOOKS = ("session", "prompt")
"""What a hook asks for: context for a session's start, or for a prompt."""
LOCAL_CHANNELS = ("cli", "mcp", "vacuum", "share")
NETWORK_CHANNELS = ("http", "mcp", "vacuum", "share")
RESTART_WAIT = 0.2
MAX_BATCH = 500
ORIGIN_FIELDS = {
    "tool": (str,),
    "label": (str,),
    "path": (str,),
    "project": (str,),
    "memory": (dict,),
    "modified_at": (str,),
    "kind": (str,),
    "deleted": (bool,),
}


async def health(request: Request) -> JSONResponse:
    return JSONResponse({"status": "ok", "version": __version__})


async def schema(request: Request) -> JSONResponse:
    name = request.path_params["name"]
    if name not in SCHEMAS:
        raise ApiError(404, f"there's no schema named {name!r}; there are {', '.join(SCHEMAS)}")
    if name == "instructions":
        return JSONResponse({"instructions": INTERPRET, "text": files.instructions()})
    if name == "defrag":
        return JSONResponse({"instructions": DEFRAG_INSTRUCTIONS, "text": files.defrag_guide()})
    return JSONResponse(files.schema(name))


async def instructions(request: Request) -> JSONResponse:
    service, caller = _context(request)
    spaces = request.query_params.get("spaces", "all")
    if spaces not in ("all", "none"):
        raise ApiError(400, "spaces must be all or none")
    return JSONResponse({"instructions": await run_in_threadpool(service.instructions, caller, spaces == "all")})


@records("ask")
async def ask_endpoint(request: Request) -> JSONResponse:
    service, _ = _context(request)
    fields = {"query": (str,), "page": (str,), "map": (bool,), "budget": (int,), "min_terms": (int,), "as_of": (str,), "folder": (str,), "archived": (bool,), "tool": (str,), "hook": (str,)}
    body = _fields(await _body(request), fields)
    if body.get("hook") is not None and body["hook"] not in HOOKS:
        raise ApiError(400, f"hook must be one of {', '.join(HOOKS)}")
    record = _record(request)
    query = body.get("query")
    record.trigger = body.get("hook") or record.trigger
    record.mode = "history" if body.get("as_of") else "page" if body.get("page") else "map" if body.get("map") else "search" if query else "start"
    record.input_chars = len(query or "")
    record.text.query = query
    for name in ("folder", "budget", "min_terms", "as_of"):
        setattr(record.text, name, body.get(name))
    space = _space(request)
    found = await run_in_threadpool(
        service.ask,
        space,
        body.get("query"),
        body.get("page"),
        bool(body.get("map")),
        body.get("budget"),
        body.get("min_terms", 1),
        body.get("as_of"),
        body.get("folder"),
        bool(body.get("archived")),
        body.get("tool"),
        body.get("hook"),
    )
    record.found, record.close = found.found, found.close
    record.claims, record.pages, record.sources = found.claims, found.pages, found.sources
    record.output_chars, record.text.answer = len(found.text), found.text
    return JSONResponse({"text": found.text, "found": found.found})


@records("tell")
async def tell_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    fields = {"source": (str,), "note": (str,), "media_type": (str,), "channel": (str,), "client": (str,), "confirm_personal_data": (bool,)}
    body = _fields(await _body(request), fields)
    if body.get("source") is None:
        raise ApiError(400, "source is required")
    record = _record(request)
    record.input_chars = len(body["source"])
    channels = LOCAL_CHANNELS if caller.local else NETWORK_CHANNELS
    channel = body.get("channel") or channels[0]
    if channel not in channels:
        raise ApiError(400, f"channel must be one of {', '.join(channels)}")
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    space = _space(request, write=True)
    receipt = await run_in_threadpool(
        lambda: intake.tell(
            space,
            body["source"],
            channel=channel,
            client=client,
            token=caller.token.name if caller.token else None,
            note=body.get("note"),
            media_type=body.get("media_type") or "text/markdown",
            confirm_personal_data=bool(body.get("confirm_personal_data")),
        )
    )
    record.sources, record.changes = [receipt["source"]], [receipt.get("change")]
    return JSONResponse(receipt, background=BackgroundTask(service.refresh, space))


@records("vacuum")
async def batch_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = _fields(await _body(request), {"sources": (list,), "client": (str,)})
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
            for key in ("tool", "label", "path"):
                if not origin.get(key):
                    raise ApiError(400, f"{where}origin: {key} is required")
        items.append(intake.Item(entry["source"], entry.get("media_type") or "text/markdown", entry.get("note"), origin))
    client = body.get("client") or (None if caller.local else request.headers.get("user-agent"))
    record = _record(request)
    record.input_chars = sum(len(item.text) for item in items)
    space = _space(request, write=True)
    token = caller.token.name if caller.token else None
    result = await run_in_threadpool(service.batch, space, items, client, token)
    record.sources = [entry["receipt"]["source"] for entry in result["results"] if entry and entry["status"] == "stored"]
    record.changes = result["changes"]
    if any(entry and entry["status"] == "rejected" for entry in result["results"]):
        record.reason = "some-refused"
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("distill")
async def distill_endpoint(request: Request) -> JSONResponse:
    service, caller = _context(request)
    body = await _body(request)
    if not isinstance(body, dict):
        raise ApiError(400, "the body must be a JSON object")
    record = _record(request)
    agent = body.pop("agent", None)
    if agent is not None and not isinstance(agent, str):
        raise ApiError(400, "agent must be a string")
    if not caller.local:
        agent = " ".join(part for part in (caller.token.name if caller.token else None, agent) if part) or None
    if "operations" not in body and "worksheet" not in body:
        body = _fields(body, {"change": (str,)})
        record.mode = "worksheet"
        space = _space(request, write=True)
        sheet = await run_in_threadpool(service.worksheet, space, body.get("change"))
        record.sources = [source["raw"] for source in sheet.get("sources", ())]
        return JSONResponse(sheet)
    record.mode = "submit"
    space = _space(request, write=True)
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
    space = _space(request)
    found = await run_in_threadpool(service.claims, space, ids)
    have = {claim["claim"] for claim in found}
    record = _record(request)
    record.claims, record.pages = [claim["claim"] for claim in found], [claim["page"] for claim in found]
    return JSONResponse({"claims": found, "missing": [claim for claim in ids if claim not in have]})


async def origins_endpoint(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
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


@records("space", "create")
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
        raise ApiError(409 if isinstance(error, SpaceTaken) else 400, str(error)) from None
    _record(request).space = space.name
    return JSONResponse({"name": space.name, "description": " ".join(space.config["description"].split()), "team": bool(body.get("team"))})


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
    space = _space(request, write=True)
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
    body = _fields(await _body(request), {"by": (str,), "reason": (str,), "head": (str,), "redo": (bool,)})
    space = _space(request, write=True)
    change, head = request.path_params["change"], body.get("head")
    by = record.person = body.get("by") or "owner"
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
    return JSONResponse({"space": space.name, "since": start.isoformat(), "changes": await run_in_threadpool(review.recent, space.repo, start, limit and int(limit))})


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
    space = _space(request, write=True)
    dry_run = bool(body.get("dry_run"))
    record = _record(request)
    record.mode = "preview" if dry_run else None
    results = await run_in_threadpool(waiting.recheck, space, dry_run)
    record.changes = [item["change"] for item in results if item["changed"]]
    return JSONResponse({"space": space.name, "dry_run": dry_run, "changes": results}, background=BackgroundTask(service.refresh, space))


async def browse_space(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    return JSONResponse(await run_in_threadpool(browse.overview, space, service.index(space)))


@records("view", "page")
async def browse_page(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    shown = await run_in_threadpool(browse.page, service.index(space), request.query_params.get("path") or "")
    record = _record(request)
    record.pages = [shown["path"]]
    record.claims = [item["id"] for section in shown["sections"] for item in section["items"] if item["type"] == "claim"]
    used = await run_in_threadpool(_uses, service, space, page=[shown["path"]])
    return JSONResponse({**shown, "used": used})


async def show_uses(request: Request) -> JSONResponse:
    """When each of a space's pages was last used."""
    service, _ = _context(request)
    return JSONResponse(await run_in_threadpool(_uses, service, _space(request), page=None))


def _uses(service: Service, space: Space, **wanted: list[str] | None) -> dict:
    """When pages or claims were last used, by path or ID, with the day the log starts and the days that uses are counted over."""
    return {"since": service.activity.since(), "days": USED_DAYS, **{f"{kind}s": service.activity.used(space.name, kind, names) for kind, names in wanted.items()}}


@records("keywords")
async def save_keywords(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"path": (str,), "keywords": (list,), "shown": (list,)})
    if not body.get("path") or body.get("keywords") is None or body.get("shown") is None:
        raise ApiError(400, "path, keywords, and shown are required")
    space = _space(request, write=True)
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
    service, _ = _context(request)
    space = _space(request)
    shown = await run_in_threadpool(browse.claim, service.index(space), request.path_params["claim"])
    record = _record(request)
    record.claims, record.pages = [shown["id"]], [shown["page"]]
    return JSONResponse({**shown, "used": await run_in_threadpool(_uses, service, space, claim=[shown["id"]])})


@records("view", "search")
async def browse_search(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    query = " ".join((request.query_params.get("q") or "").split())
    if not query:
        raise ApiError(400, "q is required")
    record = _record(request)
    record.input_chars, record.text.query = len(query), query
    shown = await run_in_threadpool(browse.search, service.index(space), query, _narrowed(request.query_params))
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
    service, _ = _context(request)
    body = _fields(await _body(request), {"source": (str,), "note": (str,), "confirm_personal_data": (bool,)})
    if body.get("source") is None:
        raise ApiError(400, "source is required")
    record = _record(request)
    record.input_chars = len(body["source"])
    space = _space(request, write=True)
    receipt = await run_in_threadpool(
        lambda: intake.tell(space, body["source"], channel="ui", client="knowr-ui", note=body.get("note"), confirm_personal_data=bool(body.get("confirm_personal_data")))
    )
    record.sources, record.changes = [receipt["source"]], [receipt.get("change")]
    return JSONResponse(receipt, background=BackgroundTask(service.refresh, space))


@records("settle")
async def decide_dispute(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"keep": (list,), "remove": (list,), "by": (str,), "reason": (str,)})
    keep, remove = body.get("keep") or [], body.get("remove") or []
    if not (keep or remove) or not all(isinstance(claim, str) for claim in [*keep, *remove]):
        raise ApiError(400, "keep and remove are lists of claim IDs that together name every claim in the dispute")
    space = _space(request, write=True)
    result = await run_in_threadpool(settle.decide, space, service.index(space), request.path_params["claim"], keep, remove, body.get("by") or "owner", body.get("reason") or "")
    record = _record(request)
    record.person, record.changes = body.get("by") or "owner", [result["change"]]
    record.claims, record.pages = [*result["kept"], *result["removed"]], result["pages"]
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("archive")
async def set_archived(request: Request) -> JSONResponse:
    """Archives the claim or page a person names, or brings it back."""
    service, _ = _context(request)
    body = _fields(await _body(request), {"target": (str,), "back": (bool,), "by": (str,)})
    if not body.get("target"):
        raise ApiError(400, "target is required: a claim's ID or a page's path")
    space, name, back = _space(request, write=True), body.get("by") or "owner", bool(body.get("back"))
    record = _record(request)
    record.action, record.person = "unarchive" if back else "archive", name
    result = await run_in_threadpool(archive.archive, space, body["target"], name, back)
    record.claims, record.pages, record.changes = result["ids"], result["pages"], [result["change"]]
    return JSONResponse(result, background=BackgroundTask(service.refresh, space))


@records("erase", "preview")
async def show_erase(request: Request) -> JSONResponse:
    """What erasing a source would take out, and the day the last of the debug log goes, which can quote it."""
    service, _ = _context(request)
    shown = await run_in_threadpool(erase.preview, _space(request), request.query_params.get("source") or "")
    _erased(_record(request), shown)
    return JSONResponse({**shown, "debug_until": await run_in_threadpool(service.logs.debug_until)})


def _erased(record: Record, shown: dict) -> None:
    """Records what erasing takes out, or would."""
    record.claims, record.pages, record.sources = [claim["id"] for claim in shown["claims"]], [claim["page"] for claim in shown["claims"]], shown["versions"]


@records("erase")
async def erase_source(request: Request) -> JSONResponse:
    """Erases the source a person names for good, if that still takes out what they were shown."""
    service, _ = _context(request)
    body = _fields(await _body(request), {"source": (str,), "key": (str,), "by": (str,)})
    if not body.get("source") or not body.get("key"):
        raise ApiError(400, "source and key are required: a source's path, and the key that came with what erasing it takes out")
    record = _record(request)
    record.person = body.get("by") or "owner"
    erased = await run_in_threadpool(service.erase, _space(request, write=True), body["source"], body["key"], record.person)
    _erased(record, erased)
    record.changes = [erased["change"]]
    return JSONResponse(erased)


@records("sign-in", "link")
async def ui_link(request: Request) -> JSONResponse:
    service, _ = _context(request)
    ui = request.app.state.ui
    if ui is None:
        raise ApiError(409, "the web UI is off; set KNOWR_UI_PORT and publish that port on loopback to turn it on")
    await run_in_threadpool(ui.start)
    return JSONResponse({"url": f"http://127.0.0.1:{ui.port}/#code={service.sign_ins.create()}", "expires_in": int(SIGN_IN_WAIT)})


@records("sign-in", "code")
async def ui_sign_in(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"code": (str,)})
    if not service.sign_ins.redeem(body.get("code") or ""):
        raise ApiError(401, "that sign-in link was used already or has expired; run knowr ui for a new one")
    return JSONResponse({"signed_in": True, "lasts": service.time("web_ui", "sign_in_lasts")})


async def show_health(request: Request) -> JSONResponse:
    service, _ = _context(request)
    found = await run_in_threadpool(service.health.snapshot)
    for part in found["parts"]:
        if part["part"] == "distill":
            queue = await run_in_threadpool(service.queued, part["state"])
            part["state"] = {**await run_in_threadpool(service.named, part["state"]), "queue": queue}
    found["container"] = service.container
    found |= await run_in_threadpool(service.used)
    found["debugging"] = service.logs.debugging if service.logs.debug() else None
    found["changed"] = service.logs.changed
    found["problems"] += [problem for problem in (service.logs.problem, service.activity.problem) if problem]
    found["distilling"] = await run_in_threadpool(service.distilling)
    if found["distilling"]["problem"]:
        problem = found["distilling"]["problem"]
        found["problems"].append(problem[:1].upper() + problem[1:])
    found["search"] = await run_in_threadpool(service.searching)
    if found["search"]["problem"]:
        found["problems"].append(f"Searches match words only: {found['search']['problem']}")
    return JSONResponse(found)


async def show_log(request: Request) -> JSONResponse:
    """The access log's newest records that match, a page at a time. The first page has the clients there are to choose
    from, and the day the log starts."""
    service, _ = _context(request)
    asked = request.query_params
    known = files.schema("access")["properties"]
    chosen = {name: asked.getlist(name) for name in ("type", "action", "trigger", "outcome", "client", "space") if name in asked}
    for name, values in chosen.items():
        if wrong := [value for value in values if value not in known[name].get("enum", values)]:
            raise ApiError(400, f"there's no {name} {wrong[0]!r}; there are {', '.join(known[name]['enum'])}")
    limit = asked.get("limit") or str(PAGE)
    if not (limit.isascii() and limit.isdigit() and 0 < int(limit) <= MOST):
        raise ApiError(400, f"limit is a number of records, from 1 to {MOST}")
    wanted = Filter(_moment(asked, "since"), _moment(asked, "until"), chosen, asked.get("search") or "")
    try:
        found = await run_in_threadpool(service.activity.find, wanted, asked.get("after"), int(limit))
    except ValueError as error:
        raise ApiError(400, str(error)) from None
    if "after" not in asked:
        found |= {"clients": await run_in_threadpool(service.activity.clients), "starts": service.activity.since()}
    return JSONResponse(found)


def _moment(asked: Mapping[str, str], name: str) -> datetime | None:
    if not asked.get(name):
        return None
    try:
        moment = datetime.fromisoformat(asked[name])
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
    return JSONResponse({"agents": connect.setups(_context(request)[0].container)})


async def show_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse(await run_in_threadpool(service.distilling))


@records("model", "use")
async def use_model(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"model": (str,)})
    if not body.get("model"):
        raise ApiError(400, "model is required: a name in models.yaml")
    used = await run_in_threadpool(choice.use, service.instance, body["model"])
    name, before = used["name"], used["before"]
    _record(request).targets = ["distill.model", name]
    note = LOCKED if name in service.health.locked() else None
    return JSONResponse({"name": name, "model": used["model"], "before": before, "note": note})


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
    service, _ = _context(request)
    body = _fields(await _body(request), {"id": (str,), "part": (str,), "every": (int, float), "state": (dict,), "usage": (dict,), "loaded": (dict,), "busy": (int, float), "ending": (bool,)})
    record = _record(request)
    sender = {name: getattr(record, name) for name in ("client", "client_version", "interface", "session")} | {"client_id": client_id(record.client, members.LOCAL)}
    return JSONResponse(service.health.report(body, sender))


@records("disconnect")
async def disconnect_session(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"id": (str,)})
    client = service.health.disconnect(body.get("id") or "")
    _record(request).targets = [body["id"]]
    return JSONResponse({"client": client})


@records("retry")
async def try_again(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"space": (str,), "change": (str,)})
    names = service.health.try_again(body.get("space") or "", body.get("change") or "")
    record = _record(request)
    record.space, record.changes, record.targets = body["space"], [body["change"]], names
    return JSONResponse({"names": names})


@records("pause")
async def control_part(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"part": (str,), "folder": (str,)})
    action = request.path_params["action"]
    record = _record(request)
    if action in TYPES:
        record.action = action
    name = await run_in_threadpool(service.health.control, action, body.get("part"), body.get("folder"))
    record.targets = [body["part"] + (f"/{body['folder']}" if body.get("folder") else "")]
    return JSONResponse({"name": name})


async def show_settings(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    return JSONResponse(await run_in_threadpool(settings.show, service.instance, space))


@records("settings")
async def save_settings(request: Request) -> JSONResponse:
    service, _ = _context(request)
    space = _space(request)
    body = _fields(await _body(request), {"settings": (dict,), "versions": (dict,), "confirm": (bool,)})
    found = await run_in_threadpool(settings.save, service.instance, space, body.get("settings") or {}, body.get("versions") or {}, bool(body.get("confirm")))
    _record(request).targets = list(body["settings"])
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
    return JSONResponse(await run_in_threadpool(settings.show_vacuum, service.instance))


@records("settings")
async def save_vacuum(request: Request) -> JSONResponse:
    service, _ = _context(request)
    body = _fields(await _body(request), {"space": (str,), "folders": (list,), "watch": (dict,), "version": (str,)})
    wanted = {key: body[key] for key in ("space", "folders", "watch") if body.get(key) is not None}
    await run_in_threadpool(service.check_collected)
    found = await run_in_threadpool(settings.save_vacuum, service.instance, wanted, body.get("version"))
    _record(request).targets = [f"vacuum.{key}" for key in wanted]
    return JSONResponse({**found, "removed": await run_in_threadpool(service.check_collected)})


async def vacuum_file(request: Request) -> JSONResponse:
    service, _ = _context(request)
    await run_in_threadpool(service.check_collected)
    return JSONResponse(await run_in_threadpool(settings.vacuum_text, service.instance))


@records("restart")
async def restart_server(request: Request) -> JSONResponse:
    """Starts knowr over in the same container, once this answer is sent, if what it reads when it starts is right."""
    service, _ = _context(request)
    if service.stop is None:
        raise ApiError(409, "knowr can't restart now")
    try:
        await run_in_threadpool(check_files, service.instance, service.tokens)
    except StartError as error:
        raise ApiError(409, f"knowr wouldn't start again: {error}") from None
    _record(request).targets = ["knowr"]
    service.restarting = True
    asyncio.get_running_loop().call_later(RESTART_WAIT, service.stop)
    return JSONResponse({"restarting": True}, 202)


async def list_tokens(request: Request) -> JSONResponse:
    service, _ = _context(request)
    return JSONResponse({"tokens": await run_in_threadpool(service.list_tokens)})


@records("token", "create")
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
    _record(request).targets = [name]
    return JSONResponse({"name": name, "token": token, "spaces": sorted(set(spaces)), "scope": scope})


async def list_members(request: Request) -> JSONResponse:
    service, _ = _context(request)
    table = await run_in_threadpool(members.load, service.instance.members_file)
    tokens = await run_in_threadpool(service.tokens.list)
    names = sorted(set(table) | {token["member"] for token in tokens})
    listed = [{"member": name, "priority": table.get(name, 0), "tokens": sorted(t["name"] for t in tokens if t["member"] == name)} for name in names]
    return JSONResponse({"members": listed})


@records("member", "save")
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
    record = _record(request)
    record.mode, record.targets = "save" if body["priority"] is not None else "remove", [name]
    return JSONResponse({"member": name, "priority": body["priority"] or 0})


@records("member", "revoke")
async def revoke_member(request: Request) -> JSONResponse:
    service, _ = _context(request)
    member = request.path_params["member"]
    revoked = await run_in_threadpool(service.tokens.revoke_member, member)
    _record(request).targets = [member, *revoked]
    return JSONResponse({"member": member, "revoked": revoked})


@records("token", "revoke")
async def revoke_token(request: Request) -> JSONResponse:
    service, _ = _context(request)
    name = request.path_params["name"]
    await run_in_threadpool(service.tokens.revoke, name)
    _record(request).targets = [name]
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


def _record(request: Request) -> Record:
    """The request's record for the access log, to add to."""
    return request.state.record


def _space(request: Request, *, write: bool = False) -> Space:
    """The space the request names, if the caller may use it."""
    service, caller = _context(request)
    name, record = request.path_params["space"], _record(request)
    try:
        space = service.space(name, caller, write=write)
    except (ApiError, SpaceError):
        record.space = name if name in service.instance.space_names() else None
        raise
    record.space = space.name
    return space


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
