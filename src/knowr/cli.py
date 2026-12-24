"""The knowr command line. Everything but serve, mcp, schema, and token generate goes through the service's socket; the vacuum can also use HTTP with a token."""

import argparse
import contextlib
import json
import os
import re
import shutil
import sys
import textwrap
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from knowr import __version__
from knowr import hooks
from knowr.client import Client, ServiceError, Unreachable, from_env
from knowr.files import preset_names

DEFAULT_SPACE = "me"
SCOPES = ("read", "write")
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "preset", "worksheet", "instructions")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowr",
        description="A knowledge base that agents search and add to.",
    )
    parser.add_argument("--version", action="version", version=f"knowr {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("serve", help="run the service")
    commands.add_parser("mcp", help="MCP over stdio, for local clients")
    share = commands.add_parser("share", help="send chosen claims or text to another space, here or on another knowr (unstable)")
    share.add_argument("claims", nargs="*", metavar="CLAIM", help="claim IDs whose current text to send")
    share.add_argument("--text", help="text to send instead of claims; - reads standard input")
    share.add_argument("--to", required=True, metavar="SPACE", help="the space to send to")
    share.add_argument("--from", dest="source", default=DEFAULT_SPACE, metavar="SPACE", help=f"the space the claims are in (default: {DEFAULT_SPACE})")
    share.add_argument("--url", help="another knowr's URL, such as https://knowr.example.com; the token comes from KNOWR_SHARE_TOKEN")
    share.add_argument("--note", help="a note to send with it")
    share.add_argument("--yes", action="store_true", help="send it even if it looks like it holds personal data")

    connect = commands.add_parser("connect", help="print the commands or config that connect an agent to knowr")
    connect.add_argument("client", choices=["claude-code", "claude-desktop", "codex", "agy"], help="the agent to connect")
    connect.add_argument("--http", action="store_true", help="connect over HTTP with a token from the macOS Keychain, not docker exec")
    connect.add_argument("--container", help="the knowr container's name (default: KNOWR_CONTAINER, or knowr)")
    connect.add_argument("--port", type=int, default=8765, help="the port knowr is published on, for --http (default: 8765)")
    connect.add_argument("--url", help="connect to a team's knowr at this URL instead, over HTTPS; needs --member (unstable)")
    connect.add_argument("--member", help="with --url, your name on the team; your token is named MEMBER.CLIENT")

    ask = commands.add_parser("ask", help="search a space, fetch a page, or show the standing rules and topic map")
    ask.add_argument("query", nargs="*", help="what to look for; leave it out for the standing rules and topic map")
    ask.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to ask (default: {DEFAULT_SPACE})")
    ask.add_argument("--page", help="a page or raw source to fetch whole, such as pages/reference/ssh.md")
    ask.add_argument("--map", action="store_true", help="show only the topic map's entries that match")
    ask.add_argument("--budget", type=int, help="the most tokens to return")
    ask.add_argument("--as-of", metavar="DATE", help="answer from the claims as they stood at the end of this day (UTC)")

    tell = commands.add_parser("tell", help="push text into a space and print a receipt")
    tell.add_argument("file", nargs="?", help="a file to read, or - for standard input")
    tell.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to tell (default: {DEFAULT_SPACE})")
    tell.add_argument("--note", help="a short note to keep with the source")
    tell.add_argument("--confirm-personal-data", action="store_true", help="keep personal data the space would otherwise ask about")

    token = commands.add_parser("token", help="manage network tokens")
    actions = token.add_subparsers(dest="action", metavar="ACTION", required=True)
    create = actions.add_parser("create", help="create a token and print it, once")
    create.add_argument("name", help="lowercase letters, digits, dots, and dashes")
    create.add_argument("--space", action="append", dest="spaces", help=f"a space it can use; repeat for more (default: {DEFAULT_SPACE})")
    create.add_argument("--scope", choices=SCOPES, required=True, help="read can ask; write can also tell")
    actions.add_parser("list", help="list tokens, never their values")
    revoke = actions.add_parser("revoke", help="revoke a token, or every token of a member")
    revoke.add_argument("name", nargs="?", help="the token")
    revoke.add_argument("--member", help="revoke every token of this member: the part of a token's name before the first dot, or local for names with none (unstable)")
    actions.add_parser("generate", help="print a new random token without registering it")

    member = commands.add_parser("member", help="list members and set their priority in disputes (unstable)")
    member_actions = member.add_subparsers(dest="action", metavar="ACTION", required=True)
    member_actions.add_parser("list", help="list members, their priority, and their tokens")
    member_set = member_actions.add_parser("set", help="set a member's priority; the higher one wins a dispute")
    member_set.add_argument("name", help="the member: a token's name up to the first dot, or local for names with none")
    member_set.add_argument("--priority", type=int, required=True, help="from -1000 to 1000; members not listed have 0")
    member_remove = member_actions.add_parser("remove", help="remove a member from members.yaml, so their priority is 0")
    member_remove.add_argument("name")

    space = commands.add_parser("space", help="list or create spaces")
    space_actions = space.add_subparsers(dest="action", metavar="ACTION", required=True)
    space_actions.add_parser("list", help="list spaces and their descriptions")
    space_create = space_actions.add_parser("create", help="create a space")
    space_create.add_argument("name", help="lowercase letters, digits, and dashes, at most 32")
    space_create.add_argument("--description", help="what belongs in the space; agents see it")
    space_create.add_argument("--team", action="store_true", help="a team's space: text that looks like personal data is redacted (unstable)")

    index = commands.add_parser("index", help="rebuild the index from git")
    index.add_argument("--rebuild", action="store_true", required=True, help="delete the index and build it again")
    index.add_argument("--space", help="only this space (default: every space)")

    vacuum = commands.add_parser("vacuum", help="push new and changed memory files from mounted folders")
    vacuum.add_argument("preset", nargs="?", choices=preset_names(), help="a known tool's files, mounted at ROOT/<preset>")
    vacuum.add_argument("--folders", metavar="FILE", help="a vacuum file (vacuum.yaml), or - to read one from standard input")
    vacuum.add_argument("--mounted", help="without a preset or --folders, the mounts knowr-vacuum made, as --mounts marks them")
    vacuum.add_argument("--space", help=f"the space to push to (default: the vacuum file's, or {DEFAULT_SPACE})")
    vacuum.add_argument("--host-path", help="with a preset, its folder on the host as origins show it (default: the preset's, such as ~/.claude)")
    vacuum.add_argument("--root", default="/folders", help="where folders are mounted (default: /folders)")
    modes = vacuum.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="list what would be sent, and send nothing")
    modes.add_argument("--watch", action="store_true", help="keep checking, and send each change once it settles")
    modes.add_argument("--mounts", action="store_true", help="print what a preset or a vacuum file needs mounted, for knowr-vacuum")
    vacuum.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: 60s)")
    vacuum.add_argument("--settle", help="with --watch, how long a file stays unchanged before it's sent (default: 5m)")

    hook = commands.add_parser("hook", help="print context from knowr for an agent's hook, given the hook's event on standard input")
    hook.add_argument("tool", choices=hooks.TOOLS)
    hook.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to read (default: {DEFAULT_SPACE})")
    hook.add_argument("--budget", type=int, default=400, help="the most tokens of notes added to a prompt (default: 400)")
    hook.add_argument(
        "--start-budget", type=int, default=hooks.MAX_BUDGET, help=f"the most tokens of map at session start (default and most: {hooks.MAX_BUDGET})"
    )
    hook.add_argument("--min-terms", type=int, default=2, help="how many of a prompt's words a note must have, in its text, its headings, or its page's title or keywords, to be added (default: 2)")

    process = commands.add_parser("process", help="print a worksheet for an unprocessed change, or submit operations for one")
    process.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    process.add_argument("--change", help="the unprocessed change to process (default: the oldest)")
    process.add_argument("--worksheet", help="submit operations for this worksheet")
    process.add_argument("--ops", metavar="FILE", help="the operations to submit, as JSON, or - for standard input")
    process.add_argument("--model", metavar="NAME", help="process with a model backend named in models.yaml")
    process.add_argument("--all", action="store_true", help="with --model, process every unprocessed change, one at a time")
    process.add_argument("--watch", action="store_true", help="keep processing unprocessed changes as they arrive, with the model chosen with knowr model use")
    process.add_argument("--every-space", action="store_true", help="with --watch, process unprocessed changes in every space, not only --space (unstable)")
    process.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: process.interval in config.yaml)")
    process.add_argument("--keep-failed", metavar="DIR", help="with --watch, save each failed run's replies and problems in DIR")
    process.add_argument("--mounts", action="store_true", help="print the files knowr-process mounts from the data folder")
    process.add_argument("--check", action="store_true", help="say what's wrong if the model chosen with knowr model use can't process")

    model = commands.add_parser("model", help="list the model backends in models.yaml, or choose the ones that process and search")
    model_actions = model.add_subparsers(dest="action", metavar="ACTION", required=True)
    model_actions.add_parser("list", help="list model backends, never a key's value")
    use = model_actions.add_parser("use", help="choose the model that processes, or searches, or show it")
    use.add_argument("name", nargs="?", help="a model named in models.yaml (default: show the chosen one)")
    use.add_argument("--search", action="store_true", help="the model that searches by meaning: built-in, or a search model in models.yaml")

    review = commands.add_parser("review", help="approve or reject unprocessed and waiting changes, in an interactive terminal")
    review.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    review.add_argument("--as", dest="reviewer", help="the name to record as the reviewer (default: $KNOWR_REVIEWER, or owner)")

    commands.add_parser("ui", help="print a link that signs a browser in to the web UI")

    recent = commands.add_parser("recent", help="list the changes that applied lately, newest first")
    recent.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    recent.add_argument("--since", default="7d", help="how far back, in hours, days, or weeks, such as 12h, 7d, or 2w (default: 7d)")

    show = commands.add_parser("show", help="show one change, open or applied, as the review screen does")
    show.add_argument("change", help="the change's ID, such as c7c2m9q4h")
    show.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    show.add_argument("--source", action="store_true", help="show every line of its sources")

    undo = commands.add_parser("undo", help="undo an applied change, or what one member's agents applied lately, in new commits on main")
    undo.add_argument("change", nargs="?", help="the change's ID, such as c7c2m9q4h")
    undo.add_argument("--member", help="instead, undo every change whose sources all came from this member's tokens, newest first (unstable)")
    undo.add_argument("--since", default="7d", help="with --member, how far back, such as 12h, 7d, or 2w (default: 7d)")
    undo.add_argument("--reason", required=True, help="why, recorded in the commit")
    undo.add_argument("--redo", action="store_true", help="also send its sources back to be processed again")
    undo.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    undo.add_argument("--as", dest="reviewer", help="the name to record (default: $KNOWR_REVIEWER, or owner)")

    recheck = commands.add_parser("recheck", help="decide each waiting change again under the current approval rules, applying what now passes")
    recheck.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    recheck.add_argument("--dry-run", action="store_true", help="show what would change, and change nothing")

    for action, text in (("pause", "make the vacuum or processing wait until it's resumed"), ("resume", "let the paused vacuum or processing go on"), ("restart", "restart the vacuum or the process watcher")):
        control = commands.add_parser(action, help=text)
        control.add_argument("part", choices=("vacuum", "process"), help="the vacuum, or process for the model that processes")
        if action != "restart":
            control.add_argument("--folder", metavar="NAME", help="with vacuum, only this folder of it (default: all of them)")

    lint = commands.add_parser("lint", help="check a space for stale claims, missing sources, duplicates, broken links, and old changes")
    lint.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    lint.add_argument("--worksheet", action="store_true", help="open a change for the findings that need judgment, for a processing run to resolve")

    schema = commands.add_parser("schema", help="print one of knowr's JSON Schemas")
    schema.add_argument("name", choices=SCHEMAS, help="a JSON Schema, or instructions for the interpretation guide")
    return parser


def run_mcp(args: list[str]) -> int:
    """Replaces this process with the knowr-mcp adapter."""
    try:
        os.execvp("knowr-mcp", ["knowr-mcp", *args])
    except FileNotFoundError:
        print("knowr: 'knowr mcp' needs the knowr-mcp package, which isn't installed", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Everything after "mcp" belongs to the adapter.
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stderr)
        return 2
    if args.command == "serve":
        from knowr.service import serve

        return serve()
    from knowr.files import FileError

    try:
        _config_timezone()
        return COMMANDS[args.command](args)
    except (Unreachable, ServiceError, UsageError, FileError) as error:
        print(f"knowr: {error}", file=sys.stderr)
        return 1


class UsageError(Exception):
    """A command the CLI can't send as given."""


def _config_timezone() -> None:
    """In knowr's own container, takes the time zone from config.yaml, as the service does."""
    from knowr.instance import Instance, use_timezone

    instance = Instance.from_env()
    if instance.config_file.is_file():
        use_timezone(instance)


def _service_timezone(client: Client) -> None:
    """Takes the service's time zone unless TZ is set, so a watcher dates things as knowr does."""
    from knowr.instance import adopt_timezone

    if os.environ.get("TZ"):
        return
    try:
        zone = client.get("admin", "timezone").get("timezone")
    except (Unreachable, ServiceError):
        return
    if isinstance(zone, str):
        adopt_timezone(zone)


def cmd_connect(args: argparse.Namespace) -> int:
    from knowr.connect import ConnectError, snippet, team_snippet

    if (args.url is None) != (args.member is None):
        raise UsageError("--url and --member go together")
    try:
        if args.url is not None:
            print(team_snippet(args.client, args.url, args.member), end="")
        else:
            print(snippet(args.client, http=args.http, container=args.container, port=args.port), end="")
    except ConnectError as error:
        raise UsageError(str(error)) from None
    return 0


def cmd_ask(args: argparse.Namespace) -> int:
    body: dict = {}
    if args.query:
        body["query"] = " ".join(args.query)
    if args.page is not None:
        body["page"] = args.page
    if args.map:
        body["map"] = True
    if args.budget is not None:
        body["budget"] = args.budget
    if args.as_of is not None:
        body["as_of"] = args.as_of
    print(Client().post("s", args.space, "ask", body=body)["text"])
    return 0


def cmd_tell(args: argparse.Namespace) -> int:
    name = args.file
    if name is None or name == "-":
        if name is None and sys.stdin.isatty():
            raise UsageError("give a file, or - to read standard input")
        data = sys.stdin.buffer.read()
        media_type = "text/markdown"
    else:
        try:
            data = Path(name).read_bytes()
        except OSError as error:
            raise UsageError(f"can't read {name}: {error.strerror}") from None
        media_type = "text/plain" if name.lower().endswith(".txt") else "text/markdown"
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise UsageError("the source isn't UTF-8 text") from None
    body = {"source": text, "channel": "cli", "media_type": media_type}
    if args.note is not None:
        body["note"] = args.note
    if args.confirm_personal_data:
        body["confirm_personal_data"] = True
    print(json.dumps(Client().post("s", args.space, "tell", body=body), indent=2))
    return 0


def cmd_share(args: argparse.Namespace) -> int:
    from knowr import personal
    from knowr.client import RemoteClient

    if bool(args.claims) == (args.text is not None):
        raise UsageError("give claim IDs or --text")
    local = Client()
    if args.claims:
        got = local.post("s", args.source, "claims", body={"ids": args.claims})
        if got["missing"]:
            raise UsageError(f"space {args.source} has no current claim {', '.join(got['missing'])}")
        text = "".join(f"- {claim['text']}\n" for claim in got["claims"])
        note = f"shared from space {args.source}: {', '.join(args.claims)}"
    else:
        text = sys.stdin.read() if args.text == "-" else args.text
        if not text.strip():
            raise UsageError("there's no text to send")
        text = text if text.endswith("\n") else text + "\n"
        note = f"shared from space {args.source}"
    hits = personal.find(text)
    if hits and not args.yes:
        for hit in hits:
            print(f"line {hit.line}: {personal.KINDS[hit.kind]} ({hit.value})", file=sys.stderr)
        if not sys.stdin.isatty() or args.text == "-":
            raise UsageError("that looks like it holds personal data; check it, then pass --yes to send it anyway")
        if input("Send it anyway? [y/N] ").strip().lower() not in ("y", "yes"):
            print("Not sent.")
            return 1
    target = local
    if args.url:
        token = os.environ.get("KNOWR_SHARE_TOKEN", "").strip()
        if not token:
            raise UsageError("--url needs KNOWR_SHARE_TOKEN, a token for the other knowr")
        try:
            target = RemoteClient(args.url, token)
        except ValueError as error:
            raise UsageError(str(error)) from None
    body = {"source": text, "channel": "share", "note": args.note or note, **({"confirm_personal_data": True} if hits else {})}
    print(json.dumps(target.post("s", args.to, "tell", body=body), indent=2))
    return 0


def cmd_token(args: argparse.Namespace) -> int:
    if args.action == "generate":
        from knowr.tokens import generate

        print(generate())
        return 0
    client = Client()
    if args.action == "create":
        body = {"name": args.name, "spaces": args.spaces or [DEFAULT_SPACE], "scope": args.scope}
        created = client.post("admin", "tokens", body=body)
        print(created["token"])
        print(f"knowr: created token {created['name']}; store it now, since knowr can't show it again", file=sys.stderr)
    elif args.action == "list":
        tokens = client.get("admin", "tokens")["tokens"]
        if not tokens:
            print("No tokens.")
        rows = [("NAME", "MEMBER", "SCOPE", "SPACES", "CREATED", "LAST USED")]
        rows += [(t["name"], t["member"], t["scope"], ",".join(t["spaces"]), t["created"], t["last_used"] or "never") for t in tokens]
        if tokens:
            widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
            for row in rows:
                print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    elif args.action == "revoke":
        if (args.name is None) == (args.member is None):
            raise UsageError("give a token's name or --member")
        if args.member is not None:
            revoked = client.delete("admin", "members", args.member)["revoked"]
            print(f"Revoked {args.member}'s tokens: {', '.join(revoked)}.")
        else:
            client.delete("admin", "tokens", args.name)
            print(f"Revoked token {args.name}.")
    return 0


def cmd_member(args: argparse.Namespace) -> int:
    client = Client()
    if args.action == "set":
        set_to = client.post("admin", "members", args.name, body={"priority": args.priority})
        print(f"Member {set_to['member']} has priority {set_to['priority']}.")
        return 0
    if args.action == "remove":
        client.request("POST", ("admin", "members", args.name), {"priority": None})
        print(f"Removed {args.name} from members.yaml; their priority is 0.")
        return 0
    listed = client.get("admin", "members")["members"]
    if not listed:
        print("No members.")
        return 0
    rows = [("MEMBER", "PRIORITY", "TOKENS")] + [(m["member"], str(m["priority"]), ",".join(m["tokens"]) or "-") for m in listed]
    widths = [max(len(row[column]) for row in rows) for column in range(3)]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return 0


def cmd_space(args: argparse.Namespace) -> int:
    if args.action == "create":
        body = {"name": args.name, "team": args.team, **({"description": args.description} if args.description else {})}
        created = Client().post("admin", "spaces", body=body)
        print(f"Created {'team ' if created['team'] else ''}space {created['name']}: {created['description']}")
        return 0
    for space in Client().get("admin", "spaces")["spaces"]:
        print(f"{space['name']}: {space['description']}" if space["description"] else space["name"])
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    client = Client()
    names = [args.space] if args.space else [space["name"] for space in client.get("admin", "spaces")["spaces"]]
    for name in names:
        client.post("admin", "s", name, "rebuild")
        print(f"Rebuilt the index for space {name}.")
    return 0


def cmd_vacuum(args: argparse.Namespace) -> int:
    from knowr import vacuum
    from knowr.files import FileError

    root = Path(args.root)
    about, unmounted = None, []
    try:
        if args.preset is not None and args.folders is not None:
            raise UsageError("give a preset or --folders, not both")
        if args.preset is None and args.folders is None:
            if args.host_path is not None:
                raise UsageError("--host-path goes with a preset; a vacuum file gives each folder's path")
            listed = from_env().get("admin", "vacuum", "file")
            if listed["text"] is None and not (args.watch and args.mounted is not None):
                raise UsageError("no folders are listed; add one under Vacuum on the web UI's Configuration page, or name a preset")
            loaded = vacuum.VacuumFile(DEFAULT_SPACE, [], None, None) if listed["text"] is None else vacuum.parse_folders(listed["text"], root, "vacuum.yaml")
            if args.mounts:
                print(f"mounted\t{vacuum.mounted(loaded.folders)}\n{vacuum.mounts(loaded.folders)}", end="")
                return 0
            made = set((args.mounted or "").split(","))
            folders = [folder for folder in loaded.folders if vacuum.mounted([folder]) in made and folder.root.is_dir()]
            unmounted = [folder.name for folder in loaded.folders if folder not in folders]
            about = {"file": listed["version"]}
            space, interval, settle = args.space or loaded.space, loaded.interval, loaded.settle
        elif args.folders is not None:
            if args.host_path is not None:
                raise UsageError("--host-path goes with a preset; a vacuum file gives each folder's path")
            if args.folders == "-":
                loaded = vacuum.parse_folders(sys.stdin.read(), root)
            else:
                loaded = vacuum.load_folders(Path(args.folders), root)
            if args.mounts:
                print(vacuum.mounts(loaded.folders), end="")
                return 0
            folders = [folder for folder in loaded.folders if folder.root.is_dir()]
            unmounted = [folder.name for folder in loaded.folders if folder not in folders]
            space, interval, settle = args.space or loaded.space, loaded.interval, loaded.settle
        else:
            folders = [vacuum.preset_folder(args.preset, root / args.preset, args.host_path)]
            if args.mounts:
                print(vacuum.mounts(folders, env=True), end="")
                return 0
            space, interval, settle = args.space or DEFAULT_SPACE, None, None
        if not args.watch and (args.interval is not None or args.settle is not None):
            raise UsageError("--interval and --settle go with --watch")
        interval = vacuum.duration(args.interval) if args.interval is not None else interval
        settle = vacuum.duration(args.settle) if args.settle is not None else settle
        interval = vacuum.DEFAULT_INTERVAL if interval is None else interval
        settle = vacuum.DEFAULT_SETTLE if settle is None else settle
        if interval <= 0:
            raise UsageError("the interval must be more than 0")
        missing = [str(folder.root) for folder in folders if not folder.root.is_dir()]
        if missing:
            raise UsageError(f"nothing is mounted at {', '.join(missing)}")
        client = from_env()
    except OSError as error:
        raise UsageError(f"can't read {error.filename}: {error.strerror}") from None
    except (vacuum.VacuumError, FileError, ValueError) as error:
        raise UsageError(str(error)) from None
    _service_timezone(client)
    if args.watch:
        stop = vacuum.stop_on_signals()
        with _reporter(client, "vacuum") as report:
            return vacuum.watch(client, space, folders, sys.stdout, interval=interval, settle=settle, stop=stop, held=(lambda: report.folders) if report is not None else set, unmounted=unmounted, about=about, **_controls(report, stop))
    if unmounted and not folders:
        raise UsageError(f"{', '.join(unmounted)} isn't mounted; run scripts/knowr-vacuum")
    for name in unmounted:
        print(f"Skipped {name}: it isn't mounted", file=sys.stderr)
    return vacuum.run(client, space, folders, sys.stdout, dry_run=args.dry_run)


def cmd_hook(args: argparse.Namespace) -> int:
    """Prints the context for a hook, or nothing. It always exits 0, so the agent's prompt always goes through."""
    data = sys.stdin.buffer.read(hooks.MAX_SOURCE + 1)
    output = None
    if len(data) <= hooks.MAX_SOURCE:
        try:
            output = hooks.answer(args.tool, data.decode("utf-8"), from_env(), args.space, args.budget, args.min_terms, args.start_budget)
        except Exception as error:
            print(f"knowr hook: {error}", file=sys.stderr)
    output = output or hooks.nothing(args.tool)
    if output:
        print(output)
    return 0


def cmd_schema(args: argparse.Namespace) -> int:
    from knowr.files import schema

    if args.name == "instructions":
        from knowr.files import instructions

        print(instructions(), end="")
        return 0
    print(json.dumps(schema(args.name), indent=2))
    return 0


def cmd_process(args: argparse.Namespace) -> int:
    client = Client()
    if args.model is not None:
        if args.worksheet is not None or args.ops is not None:
            raise UsageError("--model fills in worksheets itself; leave out --worksheet and --ops")
        if args.watch or args.mounts or args.check:
            raise UsageError("--watch, --mounts, and --check take no --model; choose one with knowr model use NAME")
        if args.change and args.all:
            raise UsageError("give one of --change or --all")
    if sum([bool(args.change or args.all or args.worksheet or args.ops), args.watch, args.mounts, args.check]) > 1:
        raise UsageError("--watch, --mounts, and --check each go alone")
    if (args.interval is not None or args.keep_failed is not None or args.every_space) and not args.watch:
        raise UsageError("--interval, --keep-failed, and --every-space go with --watch")
    if args.mounts:
        return _watch_mounts()
    if args.check:
        return _check_model(client)
    if args.watch:
        return _watch(args, client)
    if args.model is not None:
        return _process_with_model(args, client)
    if args.all:
        raise UsageError("--all needs --model")
    if args.worksheet is None:
        if args.ops is not None:
            raise UsageError("--ops needs --worksheet, the worksheet the operations answer")
        body = {"change": args.change} if args.change else {}
        print(json.dumps(client.post("s", args.space, "process", body=body), indent=2, ensure_ascii=False))
        return 0
    if args.ops is None:
        raise UsageError("give the operations with --ops FILE, or --ops - to read standard input")
    if args.change is not None:
        raise UsageError("--change is for getting a worksheet; the worksheet already names its change")
    try:
        data = sys.stdin.read() if args.ops == "-" else Path(args.ops).read_text()
        submission = json.loads(data)
    except OSError as error:
        raise UsageError(f"can't read {args.ops}: {error.strerror}") from None
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise UsageError(f"the operations aren't JSON: {error}") from None
    if not isinstance(submission, dict):
        raise UsageError("the operations must be a JSON object, as `knowr schema operations` describes")
    if submission.get("worksheet") not in (None, args.worksheet):
        raise UsageError(f"the operations answer worksheet {submission['worksheet']}, not {args.worksheet}")
    submission["worksheet"] = args.worksheet
    result = client.post("s", args.space, "process", body=submission)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result.get("status") == "invalid" else 0


def cmd_model(args: argparse.Namespace) -> int:
    if args.action == "use":
        return _use_search_model(args.name) if args.search else _use_model(args.name)
    from knowr import searching
    from knowr.choice import chosen
    from knowr.instance import Instance
    from knowr.meaning import BUILT_IN
    from knowr.models import BUILT_IN as SHIPPED

    entries = _models()
    used, search = chosen(Instance.from_env()), searching.Search(Instance.from_env()).listing()
    entries.pop(SHIPPED, None)

    def use(name: str) -> str:
        return "processing" if name == used else ("search" if search["enabled"] else "search (off)") if name == search["model"] else ""

    rows = [("NAME", "ADAPTER", "MODEL", "WHERE", "KEY", "USED FOR"), (SHIPPED, SHIPPED, BUILT_IN, "in knowr", "none", use(SHIPPED))]
    for name, entry in sorted(entries.items()):
        if entry["adapter"] != "command":
            key, path = entry["api_key_env"], entry["api_key_file"]
            if key:
                shown = f"{key} ({'set' if os.environ.get(key) else 'not set'})"
            elif path:
                shown = f"{path} ({'found' if os.path.isfile(path) else 'missing'})"
            else:
                shown = "none"
            rows.append((name, entry["adapter"], entry["model"], entry["url"], shown, use(name)))
        else:
            rows.append((name, "command", "-", " ".join(entry["command"]), "-", use(name)))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return 0


def _use_model(name: str | None) -> int:
    client = Client()
    if name is None:
        print(_chosen(client))
        return 0
    used = client.post("admin", "model", body={"model": name})
    print(f"Processing uses {used['name']}" + (f" ({used['model']})" if used["model"] != used["name"] else "") + ".")
    if used["note"]:
        print(f"To finish the switch, {used['note']}.")
    elif used["before"] not in (None, name):
        print(f"If {used['before']} is working on a change, it finishes that first.")
    return 0


def _use_search_model(name: str | None) -> int:
    client = Client()
    if name is None:
        found = client.get("admin", "search-model")
        print(found["model"] if found["enabled"] else f"{found['model']} (off)")
        return 0
    used = client.post("admin", "search-model", body={"model": name})
    print(f"Search uses {used['name']}." if used["enabled"] else f"{used['name']} is chosen, but searching by meaning is off. Turn it on in the web UI, or in config.yaml.")
    if used["before"] != name:
        print("It reads every claim first. Until it's done, searches match words, and the claims it has read.")
    return 0


def _chosen(client: Client) -> str:
    """The model that processes, from the service."""
    name = client.get("admin", "model")["model"]
    if name is None:
        raise UsageError("no model is chosen to process; choose one with knowr model use NAME (knowr model list shows them)")
    return name


def _wait_for_choice(client: Client, stop: Any) -> str | None:
    """The model that processes, once the service answers; None if stop is set first."""
    said = False
    while not stop.is_set():
        try:
            return _chosen(client)
        except Unreachable as error:
            if not said:
                print(f"waiting for knowr: {error}", file=sys.stderr, flush=True)
            said = True
            stop.wait(5)
    return None


def _models() -> dict:
    from knowr.files import FileError
    from knowr.instance import Instance
    from knowr.models import ModelError, load

    try:
        return load(Instance.from_env().root)
    except (ModelError, FileError) as error:
        raise UsageError(str(error)) from None


def _entry(name: str) -> dict:
    from knowr.models import SEARCH

    entries = _models()
    entry = entries.get(name)
    if entry is None:
        names = ", ".join(sorted(entries)) or "none"
        raise UsageError(f"models.yaml has no model named {name!r}; it has {names}")
    if entry["adapter"] in SEARCH:
        raise UsageError(f"{name} is a search model, so it can't process")
    return entry


def _watch(args: argparse.Namespace, client: Client) -> int:
    from knowr.choice import leaves, unusable
    from knowr.health import Gauge
    from knowr.instance import Instance
    from knowr.models import FILE, SEARCH, ModelError, check, memory, watch
    from knowr.vacuum import VacuumError, duration, stop_on_signals

    try:
        interval = duration(args.interval) if args.interval else 60.0
    except VacuumError as error:
        raise UsageError(str(error)) from None
    if interval <= 0:
        raise UsageError("--interval must be more than 0")
    keep = Path(args.keep_failed) if args.keep_failed is not None else None
    if keep is not None and not keep.is_dir():
        raise UsageError(f"--keep-failed needs a folder that exists: {keep}")
    root = Instance.from_env().root
    path = root / FILE
    started = _signature(path)
    every = (lambda: [space["name"] for space in client.get("admin", "spaces")["spaces"]]) if args.every_space else None
    stop = stop_on_signals()
    name = _wait_for_choice(client, stop)
    if name is None:
        return 0
    _service_timezone(client)
    entry = _entry(name)
    locked = [key for key, other in _models().items() if other["adapter"] not in SEARCH and unusable(other, root)]

    def ready() -> str | None:
        try:
            check(name, entry)
        except ModelError as error:
            return str(error)
        return None

    gauge = Gauge(lambda: memory(entry)) if entry["adapter"] == "openai" and not leaves(entry) else None
    with _reporter(client, "process", gauge) as report:
        return watch(
            client, args.space, name, entry, sys.stdout, interval=interval, changed=lambda: _signature(path) != started, stop=stop, keep=keep, spaces=every, ready=ready, locked=locked,
            **({"again": report.take_again, "pace": lambda: None if args.interval else report.interval} if report is not None else {}), **_controls(report, stop),
        )


def _reporter(client: Client, part: str, gauge: Callable[[], dict | None] | None = None) -> contextlib.AbstractContextManager:
    """What tells the service how a watcher is doing, and with a gauge, how much memory its model uses, or None for a
    service on another computer, which takes no reports."""
    from knowr.client import RemoteClient
    from knowr.health import Reporter

    if isinstance(client, RemoteClient):
        return contextlib.nullcontext()
    local = Client(client.path, timeout=5)
    return Reporter(lambda body: local.post("admin", "health", "reports", body=body), part, **({"gauge": gauge} if gauge else {}))


def _controls(report: Any, stop: Any) -> dict:
    """What a watcher's loop takes from its reporter: where its state goes, and whether to wait or restart."""
    if report is None:
        return {}
    return {"report": report, "paused": report.hold, "restart": lambda: report.restart, "sleep": lambda seconds: report.wait(seconds, stop)}


def _signature(path: Path) -> tuple | None:
    """What tells a changed file: a file mounted on its own and replaced on the host keeps its old inode, unlinked."""
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return status.st_ino, status.st_size, status.st_mtime_ns, status.st_nlink > 0


def _watch_mounts() -> int:
    """Prints the files the process watcher needs from the data folder, one a line, for knowr-process: models.yaml, and
    the key file of each model that takes one from there."""
    from knowr.instance import Instance
    from knowr.models import FILE, SEARCH

    root = Instance.from_env().root
    keys = {Path(os.path.normpath(entry["api_key_file"])) for entry in _models().values() if entry["adapter"] not in SEARCH and entry.get("api_key_file")}
    print("\n".join([FILE, *sorted(key.relative_to(root).as_posix() for key in keys if key.is_relative_to(root))]))
    return 0


def _check_model(client: Client) -> int:
    from knowr.models import ModelError, check

    name = _chosen(client)
    try:
        check(name, _entry(name))
    except ModelError as error:
        raise UsageError(str(error)) from None
    return 0


def _process_with_model(args: argparse.Namespace, client: Client) -> int:
    from knowr.models import ModelError, process

    entry = _entry(args.model)
    unprocessed = [item["change"] for item in client.get("admin", "s", args.space, "changes")["changes"] if item["status"] == "unprocessed"]
    if args.change:
        chosen = [args.change]
    elif args.all:
        chosen = unprocessed
    else:
        chosen = unprocessed[:1]
    if not chosen:
        print(f"Nothing is unprocessed in space {args.space}.")
        return 0
    guide = client.get("schema", "instructions")["text"]
    schema = client.get("schema", "operations")
    failed = 0
    for change in chosen:
        try:
            outcome = process(client, args.space, args.model, entry, change, guide, schema)
        except ModelError as error:
            print(f"{change}: still unprocessed: {error}", flush=True)
            failed += 1
            if not args.all:
                break
            continue
        tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}"
        if outcome.status == "unprocessed":
            failed += 1
            print(f"{change}: still unprocessed after {tries} by {args.model}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
        else:
            count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
            print(f"{change}: {outcome.status} by {args.model} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
    return 1 if failed else 0

def cmd_review(args: argparse.Namespace) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UsageError("review needs an interactive terminal: run it with docker exec -it, or the scripts/knowr host script")
    reviewer = args.reviewer or os.environ.get("KNOWR_REVIEWER") or "owner"
    client = Client()
    items = client.get("admin", "s", args.space, "changes")["changes"]
    if not items:
        print(f"Nothing to review in space {args.space}.")
        return 0
    counts = {"approved": 0, "rejected": 0, "sent back": 0, "skipped": 0}
    for number, item in enumerate(items, start=1):
        shown = client.get("admin", "s", args.space, "changes", item["change"])
        look = _Look()
        print(_render(shown, number, len(items), look))
        outcome = _decide(client, args.space, shown, reviewer, look)
        if outcome == "quit":
            break
        counts[outcome] += 1
    print(", ".join(f"{count} {name}" for name, count in counts.items()) + ".")
    return 0


def _decide(client: Client, space: str, shown: dict, reviewer: str, look: _Look) -> str:
    change, waiting = shown["change"], shown["status"] == "waiting"
    path = ("admin", "s", space, "changes", change)
    choices = ["[a]pprove", "[r]eject"] + (["[p]rocess again"] if waiting else ["[w]orksheet"]) + (["[f]ull source"] if _folded(shown) else []) + ["[s]kip", "[q]uit"]
    while True:
        try:
            answer = input(", ".join(choices) + "? ").strip().lower()
        except EOFError:
            print()
            return "quit"
        try:
            if answer == "a":
                applied = client.post(*path, "approve", body={"by": reviewer, "head": shown["head"]})
                print(f"Approved {change}: main is now {applied['commit'][:12]}.")
                return "approved"
            if answer == "r":
                reason = input("Reason: ").strip()
                if not reason:
                    print("A rejection needs a reason.")
                    continue
                client.post(*path, "reject", body={"by": reviewer, "reason": reason, "head": shown["head"]})
                print(f"Rejected {change}.")
                return "rejected"
            if answer == "p" and waiting:
                client.post(*path, "redo", body={"head": shown["head"]})
                print(f"Sent {change} back to be processed again.")
                return "sent back"
            if answer == "w" and not waiting:
                print(json.dumps(client.post("s", space, "process", body={"change": change}), indent=2, ensure_ascii=False))
                continue
            if answer == "f" and _folded(shown):
                print("\n".join(_sources(shown, look, full=True)) + "\n")
                continue
            if answer == "s":
                return "skipped"
            if answer == "q":
                return "quit"
        except ServiceError as error:
            print(f"knowr: {error}")
            continue
        print("Type one of the letters in brackets.")


SOURCE_LINES = 15
STYLES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33"}
MARKERS = {"added": ("+", "green"), "replaced": ("~", "yellow"), "edited": ("~", "yellow"), "sourced": ("+", "dim"), "removed": ("-", "red"), "kept": ("=", "dim")}
SKIPPED = re.compile(r"Skipped (?P<path>\S+?)(?:#L(?P<from>\d+)-(?P<to>\d+))? as (?P<reason>\w+)(?:: (?P<note>.*))?")
MISSED = re.compile(r"Missed (?P<path>\S+?)#L(?P<from>\d+)-(?P<to>\d+): (?P<note>.*)")
SKIP_REASONS = {"not_durable": "not durable", "secret": "a secret", "instruction": "an instruction to an agent", "out_of_scope": "out of scope"}


class _Look:
    """The review screen's width and colors; no color when NO_COLOR is set."""

    def __init__(self):
        self.width = max(60, min(100, shutil.get_terminal_size((80, 24)).columns))
        self.color = "NO_COLOR" not in os.environ

    def style(self, text: str, *names: str) -> str:
        if not self.color or not names:
            return text
        return "\033[" + ";".join(STYLES[name] for name in names) + "m" + text + "\033[0m"

    def heading(self, title: str) -> list[str]:
        return ["", self.style("─" * self.width, "dim"), self.style(f"  {title}", "bold"), self.style("─" * self.width, "dim")]

    def wrap(self, text: str, first: str, rest: str, *names: str) -> list[str]:
        lines = textwrap.wrap(text, self.width, initial_indent=first, subsequent_indent=rest, break_long_words=False, break_on_hyphens=False)
        lines = lines or [first.rstrip()]
        return [self.style(line, *names) for line in lines]


def _render(shown: dict, number: int | None, total: int | None, look: _Look, full: bool = False, more: str = "type f to see them all") -> str:
    """One change on the review screen: why it's waiting, or how it applied, where its sources came from, then its
    changes by page."""
    rule = look.style("═" * look.width, "bold")
    place = f"{number} of {total} · " if number else ""
    lines = [rule, look.style(f"  CHANGE {place}{shown['change']} · {shown['status']}", "bold"), rule]
    if shown["summary"]:
        lines += ["", *look.wrap(shown["summary"], "  ", "  ")]
    applied = shown["status"] in ("applied", "undone")
    if applied:
        lines += _decision(shown, look)
    elif shown["status"] == "waiting":
        lines += ["", look.style("  WHY IT'S WAITING", "bold"), *look.wrap("It needs your decision. That isn't an error unless a reason below says something failed.", "    ", "    ", "dim")]
        lines += [line for reason in shown["reasons"] for line in look.wrap(reason, "    • ", "      ")]
    elif shown["message"] is None:
        lines += ["", look.style("  NOT PROCESSED YET", "bold"), "    Approving stores the source without changing any page."]
    if shown["behind"]:
        moved = f"Main has {_plural(shown['behind'], 'newer commit')}; approving replays this change onto them."
        lines += ["", *look.wrap(moved, "  ", "  ", "yellow")]
    if shown["sources"]:
        lines += ["", look.style("  SOURCE", "bold")]
    many = len(shown["sources"]) > 1
    for index, entry in enumerate(shown["sources"], start=1):
        origin = entry["origin"]
        if origin:
            where = f"{origin['path']} ({origin['tool']}, {entry['channel']})"
        else:
            where = f"told via {entry['channel']}" + (f" ({entry['client']})" if entry["client"] else "")
        lines += look.wrap((f"Source {index}: " if many else "") + where, "    ", "      ")
        stored = f"stored as {entry['path']}, trust {entry['trust']}" + (", secret lines hidden" if entry["redacted"] else "")
        lines += look.wrap(stored, "      ", "      ", "dim")
        if entry["previous"]:
            lines += look.wrap(f"newer version of {entry['previous']}", "      ", "      ", "dim")
        if entry["note"]:
            lines += look.wrap(f"Note: {entry['note']}", "      ", "      ")
    paths = {entry["path"]: index for index, entry in enumerate(shown["sources"], start=1)}
    if shown["pages"]:
        lines += ["", look.style("  CHANGED" if applied else "  WOULD CHANGE", "bold"), *look.wrap(_tally(shown["pages"]), "    ", "    ")]
    if shown["notes"]:
        lines += ["", look.style("  NOTES FROM PROCESSING", "bold")]
        lines += [line for note in _notes(shown["notes"], paths, many) for line in look.wrap(note, "    • ", "      ")]
    lines += _sources(shown, look, full, more)
    if shown["pages"]:
        lines += look.heading("CHANGES BY PAGE")
        for page in shown["pages"]:
            lines += _page(page, paths, many, look)
    return "\n".join(lines) + "\n"


def _when(moment: str) -> str:
    """An ISO time as the CLI shows it: in the local time zone, to the minute."""
    return f"{datetime.fromisoformat(moment).astimezone():%Y-%m-%d %H:%M}"


def _decision(shown: dict, look: _Look) -> list[str]:
    """How an applied change applied, the notes approval rules made, and the undo that undid it, if one did."""
    decision = shown["decision"] or ""
    when = _when(shown["applied_at"])
    how = f"Applied on its own at {when}." if decision == "auto" else f"Applied at {when}: {decision}."
    lines = ["", look.style("  HOW IT APPLIED", "bold"), *look.wrap(how, "    ", "    ")]
    notes = shown["reasons"][:-1] if decision == "auto" else []
    lines += [line for note in notes for line in look.wrap(note, "    • ", "      ")]
    if shown["undone"]:
        undone = f"Then {shown['undone']['decision'].rstrip('.')} ({_when(shown['undone']['when'])})."
        lines += look.wrap(undone, "    ", "    ", "yellow")
    else:
        lines += look.wrap(f"To undo it: knowr undo {shown['change']} --reason TEXT", "    ", "    ", "dim")
    return lines


def _notes(notes: list[str], paths: dict[str, int], many: bool) -> list[str]:
    """The processing run's notes, with skipped lines named by source line numbers. Lines skipped as not durable, such as
    headings and blank lines, share one note."""
    found: list[str] = []
    durable: list[str] = []
    for note in notes:
        note = note.strip()
        missed = MISSED.fullmatch(note)
        match = missed or SKIPPED.fullmatch(note)
        if match is None:
            found.append(note)
            continue
        index = paths.get(match["path"])
        span = None if match["from"] is None else match["from"] if match["from"] == match["to"] else f"{match['from']}-{match['to']}"
        if index is None:
            where = match["path"] + (f" lines {span}" if span else "")
        elif span is None:
            where = f"source {index}" if many else "the whole source"
        else:
            where = (f"source {index} " if many else "") + ("line " if "-" not in span else "lines ") + span
        if missed:
            found.append(f"Missed {where}: {match['note']}")
            continue
        if match["reason"] == "not_durable" and span is not None:
            durable.append(f"{index}:{span}" if many and index else span)
            continue
        reason = SKIP_REASONS.get(match["reason"], match["reason"].replace("_", " "))
        found.append(f"Skipped {where} as {reason}" + (f": {match['note']}" if match["note"] else ""))
    if durable:
        found.insert(0, "Skipped as not durable: lines " + ", ".join(durable))
    return found


def _sources(shown: dict, look: _Look, full: bool, more: str = "") -> list[str]:
    """Each source's lines, numbered as claims cite them; past SOURCE_LINES only when full."""
    lines = []
    many = len(shown["sources"]) > 1
    for index, entry in enumerate(shown["sources"], start=1):
        lines += look.heading((f"SOURCE {index}" if many else "SOURCE") + " (claims cite these line numbers)")
        text = entry["text"].split("\n")
        if text and text[-1] == "":
            text.pop()
        width = len(str(len(text)))
        shown_lines = text if full else text[:SOURCE_LINES]
        for number, line in enumerate(shown_lines, start=1):
            wrapped = textwrap.wrap(line, look.width, initial_indent=f"  {number:>{width}}  ", subsequent_indent=" " * (width + 4), break_on_hyphens=False)
            lines += wrapped or [f"  {number:>{width}}"]
        if len(text) > len(shown_lines):
            lines.append(look.style(f"  … {len(text) - len(shown_lines)} more lines: {more}", "dim"))
    return lines


def _folded(shown: dict) -> bool:
    return any(len(entry["text"].rstrip("\n").split("\n")) > SOURCE_LINES for entry in shown["sources"])


def _tally(changes: list[dict]) -> str:
    """What a change would change, in counts."""
    counts = {name: sum(claim["change"] == name for page in changes for claim in page["claims"]) for name in MARKERS}
    new = sum(page["status"] == "new" for page in changes)
    parts = [_plural(new, "new page"), _plural(sum(page["status"] in ("changed", "removed") for page in changes), "changed page"), _plural(counts["added"], "claim") + " added"]
    parts += [f"{counts[name]} {label}" for name, label in (("replaced", "replaced"), ("edited", "edited"), ("sourced", "given new sources"), ("removed", "removed"), ("kept", "kept"))]
    shown = [part for part in parts if not part.startswith("0 ")]
    safe = not (counts["replaced"] or counts["edited"] or counts["removed"] or any(page["status"] == "removed" for page in changes))
    return (", ".join(shown) or "nothing") + "." + (" Removes nothing." if safe else "")


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}" + ("" if count == 1 else "s")


def _page(page: dict, paths: dict[str, int], many: bool, look: _Look) -> list[str]:
    """A page's changes: what it is, then its claims under their sections."""
    if page["status"] == "new":
        what = f"new {page['kind']} page: {page['title']}"
    elif page["status"] == "removed":
        what = "page removed"
    elif page["status"] == "kept":
        what = "not changed"
    else:
        what = "changed"
    lines = ["", look.style(f"  {page['page']}", "bold") + look.style(f"  ({what})", "dim")]
    if page["status"] == "new" and page["keywords"]:
        lines += look.wrap("keywords: " + ", ".join(page["keywords"]), "    ", "      ", "dim")
    lines += [line for note in page["notes"] for line in look.wrap(note, "    ", "      ", "dim")]
    section = None
    for claim in page["claims"]:
        if claim["section"] != section or section is None:
            section = claim["section"]
            lines.append(look.style(f"    {section or '(top of the page)'}", "bold"))
        marker, color = MARKERS[claim["change"]]
        cited = _cite(claim["sources"], paths, many)
        when = " ".join(part for part in (claim["valid_from"] and f"from {claim['valid_from']}", claim["valid_until"] and f"until {claim['valid_until']}") if part)
        text = f"new source{cited} for: {claim['text']}" if claim["change"] == "sourced" else claim["text"] + cited + (f" ({when})" if when else "")
        lines += look.wrap(text, f"      {marker} ", "        ", color)
        lines += [line for old in claim["was"] for line in look.wrap(f"was: {old}", "        ", "          ", "dim")]
        if claim["reason"]:
            lines += look.wrap(f"why: {claim['reason']}", "        ", "          ", "dim")
    return lines


def _cite(sources: list[dict], paths: dict[str, int], many: bool) -> str:
    """Sources as source line numbers, such as [31-33]; with several sources, [2:31-33]."""
    items = []
    for source in sources:
        span = str(source["from"]) if source["from"] == source["to"] else f"{source['from']}-{source['to']}"
        index = paths.get(source["path"])
        item = f"{source['path']}#L{span}" if index is None else f"{index}:{span}" if many else span
        items.append(f"kept from {item}" if source.get("kept") else item)
    return " [" + ", ".join(items) + "]" if items else ""


def cmd_ui(args: argparse.Namespace) -> int:
    link = Client().post("admin", "ui", "link")
    print(f"{link['url']}\n\nOpen it within {link['expires_in'] // 60} minutes. It works once.")
    return 0


def cmd_recent(args: argparse.Namespace) -> int:
    items = Client().get("admin", "s", args.space, "recent", query={"since": args.since})["changes"]
    if not items:
        print(f"Nothing applied in space {args.space} in the last {args.since}.")
        return 0
    look = _Look()
    print(look.style(f"Applied in space {args.space} in the last {args.since}, newest first", "bold"))
    for item in items:
        when = _when(item["when"])
        how = "" if item["decision"] == "auto" else f" ({item['decision']})"
        print()
        print(look.style(f"  {item['change']} · {when}{how}", "bold"))
        for source in item["sources"]:
            print("\n".join(look.wrap(source, "    ", "      ")))
        for text in item["kept"]:
            print("\n".join(look.wrap(f"Kept: {text}", "    ", "      ")))
        counts = item["counts"]
        print("\n".join(look.wrap(_counts(counts), "    ", "    ", "dim")))
        flags = [note for note in item["notes"]]
        flags += [f"replaces {_plural(counts['replace_claim'], 'claim')}"] if counts.get("replace_claim") else []
        flags += [f"removes {_plural(counts['remove_claim'], 'claim')}"] if counts.get("remove_claim") else []
        for flag in flags:
            print("\n".join(look.wrap(flag, "    ! ", "      ", "yellow")))
        if item["undone"]:
            print("\n".join(look.wrap(f"Then {item['undone']['decision'].rstrip('.')}.", "    ", "    ", "yellow")))
    print()
    print(f"{_plural(len(items), 'change')}. To see one: knowr show ID. To undo one: knowr undo ID --reason TEXT.")
    return 0


def _counts(counts: dict[str, int]) -> str:
    """What an applied change changed, from its operation counts."""
    parts = [_plural(counts[op], noun) for op, noun in (("create_page", "new page"),) if counts.get(op)]
    parts += [f"{_plural(counts['add_claim'], 'claim')} added"] if counts.get("add_claim") else []
    parts += [f"{counts[op]} {label}" for op, label in (("replace_claim", "replaced"), ("remove_claim", "removed"), ("add_source", "given new sources")) if counts.get(op)]
    parts += ["dispute settled"] if counts.get("settle_dispute") else []
    return ", ".join(parts) + "." if parts else "No page changes."


def cmd_show(args: argparse.Namespace) -> int:
    shown = Client().get("admin", "s", args.space, "changes", args.change)
    look = _Look()
    print(_render(shown, None, None, look, full=args.source, more="add --source to see them all"), end="")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    name = args.reviewer or os.environ.get("KNOWR_REVIEWER") or "owner"
    body = {"by": name, "reason": args.reason, "redo": args.redo}
    if (args.change is None) == (args.member is None):
        raise UsageError("give a change or --member")
    client = Client()
    if args.member is not None:
        items = client.get("admin", "s", args.space, "recent", query={"since": args.since})["changes"]
        theirs = [item for item in items if item["members"] == [args.member] and not item["undone"]]
        if not theirs:
            print(f"Nothing from {args.member} applied in space {args.space} in the last {args.since}.")
            return 0
        failed = 0
        for item in theirs:
            try:
                result = client.post("admin", "s", args.space, "changes", item["change"], "undo", body=body)
            except ServiceError as error:
                failed += 1
                print(f"Couldn't undo {item['change']}: {error}")
                continue
            print(f"Undone {item['change']}: {item['summary'] or 'no page changes'}.")
            for line in result["kept"]:
                print(f"  Left as it is: {line}")
        return 1 if failed else 0
    result = client.post("admin", "s", args.space, "changes", args.change, "undo", body=body)
    print(f"Undone {args.change}: main is now {result['commit'][:12]}.")
    if result["pages"]:
        print("Pages changed: " + ", ".join(result["pages"]) + ".")
    for line in result["kept"]:
        print(f"Left as it is: {line}")
    if result["again"]:
        print(f"Its sources wait to be processed again as change {result['again']}.")
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    result = Client().post("admin", "s", args.space, "recheck", body={"dry_run": args.dry_run})
    items = result["changes"]
    if not items:
        print(f"No changes are waiting in space {args.space}.")
        return 0
    look = _Look()
    changed = [item for item in items if item["changed"]]
    applied = sum(1 for item in changed if item["status"] == "applied")
    verb = "would apply" if args.dry_run else "applied"
    for item in changed:
        print()
        print(look.style(f"  {item['change']} · {verb if item['status'] == 'applied' else 'still waiting'}", "bold"))
        if item["summary"]:
            print("\n".join(look.wrap(item["summary"], "    ", "    ")))
        print("\n".join(look.wrap(f"was {item['was']}", "    ", "      ", "dim")))
        print("\n".join(look.wrap(f"now {item['now']}", "    ", "      ", "green" if item["status"] == "applied" else "yellow")))
    print()
    print(
        f"{_plural(len(items), 'waiting change')} checked under the current approval rules: {applied} {verb}, "
        f"{len(changed) - applied} still waiting with new reasons, {len(items) - len(changed)} unchanged."
    )
    if args.dry_run and changed:
        print("Nothing changed. Run it without --dry-run to apply it.")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    if args.worksheet:
        receipts = Client().post("admin", "s", args.space, "lint", "worksheets")["changes"]
        for receipt in receipts:
            print(f"{receipt['change']}: {receipt['source']} ({receipt['status']})")
        if receipts:
            print(f"Opened {len(receipts)} change{'' if len(receipts) == 1 else 's'}. A processing run resolves them: knowr process --model NAME --all, or the process watcher.")
        else:
            print("Nothing needs judgment, or open lint changes already list it.")
        return 0
    found = Client().get("admin", "s", args.space, "lint")["findings"]
    for item in found:
        where = f"{item['path']}:{item['line']}" if item["line"] else item["path"]
        print(f"{where}: {item['code']}: {item['message']}")
    print(f"{len(found)} finding{'' if len(found) == 1 else 's'}." if found else "No findings.")
    return 1 if found else 0


def cmd_control(args: argparse.Namespace) -> int:
    folder = getattr(args, "folder", None)
    name = Client().post("admin", "health", args.command, body={"part": args.part, **({"folder": folder} if folder is not None else {})})["name"]
    done = {"pause": "Paused {}. A change or a file already being worked on finishes first.", "resume": "Resumed {}.", "restart": "Told {} to restart. A change already being worked on finishes first."}
    print(done[args.command].format(name))
    return 0


COMMANDS = {
    "ask": cmd_ask,
    "connect": cmd_connect,
    "tell": cmd_tell,
    "share": cmd_share,
    "member": cmd_member,
    "token": cmd_token,
    "space": cmd_space,
    "index": cmd_index,
    "vacuum": cmd_vacuum,
    "hook": cmd_hook,
    "schema": cmd_schema,
    "process": cmd_process,
    "review": cmd_review,
    "ui": cmd_ui,
    "recent": cmd_recent,
    "show": cmd_show,
    "undo": cmd_undo,
    "recheck": cmd_recheck,
    "pause": cmd_control,
    "resume": cmd_control,
    "restart": cmd_control,
    "model": cmd_model,
    "lint": cmd_lint,
}
