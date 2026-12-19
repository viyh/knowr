"""The knowr command line. Everything but serve, mcp, schema, and token generate goes through the service's socket; the vacuum can also use HTTP with a token."""

import argparse
import json
import os
import re
import shutil
import sys
import textwrap
from datetime import datetime
from pathlib import Path

from knowr import __version__
from knowr import hooks
from knowr.client import Client, ServiceError, Unreachable, from_env

DEFAULT_SPACE = "me"
SCOPES = ("read", "write")
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "worksheet", "instructions")
PRESETS = ("claude-code",)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowr",
        description="A knowledge base that agents search and add to.",
    )
    parser.add_argument("--version", action="version", version=f"knowr {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("serve", help="run the service")
    commands.add_parser("mcp", help="MCP over stdio, for local clients")
    share = commands.add_parser("share", help="send chosen claims or text to another space, here or on another knowr")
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
    connect.add_argument("--container", default="knowr", help="the knowr container's name (default: knowr)")
    connect.add_argument("--port", type=int, default=8765, help="the port knowr is published on, for --http (default: 8765)")
    connect.add_argument("--url", help="connect to a team's knowr at this URL instead, over HTTPS; needs --member")
    connect.add_argument("--member", help="with --url, your name on the team; your token is named MEMBER.CLIENT")

    ask = commands.add_parser("ask", help="search a space, fetch a page, or show the topic map")
    ask.add_argument("query", nargs="*", help="what to look for; leave it out for the topic map")
    ask.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to ask (default: {DEFAULT_SPACE})")
    ask.add_argument("--page", help="a page or raw input to fetch whole, such as pages/ssh.md")
    ask.add_argument("--map", action="store_true", help="show only the topic map's entries that match")
    ask.add_argument("--budget", type=int, help="the most tokens to return")
    ask.add_argument("--as-of", metavar="DATE", help="answer from the claims as they stood at the end of this day (UTC)")

    tell = commands.add_parser("tell", help="push text into a space and print a receipt")
    tell.add_argument("file", nargs="?", help="a file to read, or - for standard input")
    tell.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to tell (default: {DEFAULT_SPACE})")
    tell.add_argument("--note", help="a short note to keep with the input")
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
    revoke.add_argument("--member", help="revoke every token of this member: the part of a token's name before the first dot")
    actions.add_parser("generate", help="print a new random token without registering it")

    member = commands.add_parser("member", help="list members and set their priority in disputes")
    member_actions = member.add_subparsers(dest="action", metavar="ACTION", required=True)
    member_actions.add_parser("list", help="list members, their priority, and their tokens")
    member_set = member_actions.add_parser("set", help="set a member's priority; the higher one wins a dispute")
    member_set.add_argument("name", help="the member: a token's name up to the first dot")
    member_set.add_argument("--priority", type=int, required=True, help="from -1000 to 1000; members not listed have 0")
    member_remove = member_actions.add_parser("remove", help="remove a member from members.yaml, so their priority is 0")
    member_remove.add_argument("name")

    space = commands.add_parser("space", help="list or create spaces")
    space_actions = space.add_subparsers(dest="action", metavar="ACTION", required=True)
    space_actions.add_parser("list", help="list spaces and their descriptions")
    space_create = space_actions.add_parser("create", help="create a space")
    space_create.add_argument("name", help="lowercase letters, digits, and dashes, at most 32")
    space_create.add_argument("--description", help="what belongs in the space; agents see it")
    space_create.add_argument("--team", action="store_true", help="a team's space: text that looks like personal data waits for review")

    index = commands.add_parser("index", help="rebuild the index from git")
    index.add_argument("--rebuild", action="store_true", required=True, help="delete the index and build it again")
    index.add_argument("--space", help="only this space (default: every space)")

    vacuum = commands.add_parser("vacuum", help="push new and changed memory files from mounted sources")
    vacuum.add_argument("preset", nargs="?", choices=PRESETS, help="a known tool's files, mounted at ROOT/<preset>")
    vacuum.add_argument("--sources", metavar="FILE", help="a sources file (vacuum.yaml), or - to read one from standard input")
    vacuum.add_argument("--space", help=f"the space to push to (default: the sources file's, or {DEFAULT_SPACE})")
    vacuum.add_argument("--host-path", help="with a preset, its folder on the host as origins show it (default: ~/.claude)")
    vacuum.add_argument("--root", default="/sources", help="where sources are mounted (default: /sources)")
    modes = vacuum.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="list what would be sent, and send nothing")
    modes.add_argument("--watch", action="store_true", help="keep checking, and send each change once it settles")
    modes.add_argument("--mounts", action="store_true", help="print what a sources file needs mounted, for knowr-vacuum")
    vacuum.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: 60s)")
    vacuum.add_argument("--settle", help="with --watch, how long a file stays unchanged before it's sent (default: 5m)")

    hook = commands.add_parser("hook", help="print context from knowr for an agent's hook, given the hook's event on standard input")
    hook.add_argument("tool", choices=hooks.TOOLS)
    hook.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to read (default: {DEFAULT_SPACE})")
    hook.add_argument("--budget", type=int, default=400, help="the most tokens of notes added to a prompt (default: 400)")
    hook.add_argument(
        "--start-budget", type=int, default=hooks.MAX_BUDGET, help=f"the most tokens of map at session start (default and most: {hooks.MAX_BUDGET})"
    )
    hook.add_argument("--min-terms", type=int, default=2, help="how many of a prompt's words a note must contain to be added (default: 2)")

    digest = commands.add_parser("digest", help="print a worksheet for a pending proposal, or submit operations for one")
    digest.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    digest.add_argument("--proposal", help="the pending proposal to digest (default: the oldest)")
    digest.add_argument("--worksheet", help="submit operations for this worksheet")
    digest.add_argument("--ops", metavar="FILE", help="the operations to submit, as JSON, or - for standard input")
    digest.add_argument("--model", metavar="NAME", help="digest with a model backend named in models.yaml")
    digest.add_argument("--all", action="store_true", help="with --model, digest every pending proposal, one at a time")
    digest.add_argument("--watch", action="store_true", help="with --model, keep digesting pending proposals as they arrive")
    digest.add_argument("--every-space", action="store_true", help="with --watch, digest pending proposals in every space, not only --space")
    digest.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: 60s)")
    digest.add_argument("--keep-failed", metavar="DIR", help="with --watch, save each failed digest's replies and problems in DIR")
    digest.add_argument("--mounts", action="store_true", help="with --model, print the files knowr-digest mounts from the data folder")

    model = commands.add_parser("model", help="list the model backends in models.yaml")
    model_actions = model.add_subparsers(dest="action", metavar="ACTION", required=True)
    model_actions.add_parser("list", help="list model backends, never a key's value")

    review = commands.add_parser("review", help="accept or reject pending and held proposals, in an interactive terminal")
    review.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    review.add_argument("--as", dest="reviewer", help="the name to record as the reviewer (default: $KNOWR_REVIEWER, or owner)")

    recent = commands.add_parser("recent", help="list the proposals that merged lately, newest first")
    recent.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    recent.add_argument("--since", default="7d", help="how far back, in hours, days, or weeks, such as 12h, 7d, or 2w (default: 7d)")

    show = commands.add_parser("show", help="show one proposal, open or merged, as the review screen does")
    show.add_argument("proposal", help="the proposal's ID, such as p7c2m9q4h")
    show.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    show.add_argument("--input", action="store_true", help="show every line of its inputs")

    revert = commands.add_parser("revert", help="undo a merged proposal, or what one member's agents merged lately, in new commits on main")
    revert.add_argument("proposal", nargs="?", help="the proposal's ID, such as p7c2m9q4h")
    revert.add_argument("--member", help="instead, undo every proposal whose inputs all came from this member's tokens, newest first")
    revert.add_argument("--since", default="7d", help="with --member, how far back, such as 12h, 7d, or 2w (default: 7d)")
    revert.add_argument("--reason", required=True, help="why, recorded in the commit")
    revert.add_argument("--redo", action="store_true", help="also send its inputs back to be digested again")
    revert.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    revert.add_argument("--as", dest="reviewer", help="the name to record (default: $KNOWR_REVIEWER, or owner)")

    recheck = commands.add_parser("recheck", help="decide each held proposal again under the current policy, merging what now passes")
    recheck.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    recheck.add_argument("--dry-run", action="store_true", help="show what would change, and change nothing")

    lint = commands.add_parser("lint", help="check a space for stale claims, missing sources, duplicates, broken links, and old proposals")
    lint.add_argument("--space", default=DEFAULT_SPACE, help=f"the space (default: {DEFAULT_SPACE})")
    lint.add_argument("--worksheet", action="store_true", help="open a proposal for the findings that need judgment, for a digest to resolve")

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
        raise UsageError("the input isn't UTF-8 text") from None
    body = {"input": text, "channel": "cli", "media_type": media_type}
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
    body = {"input": text, "channel": "share", "note": args.note or note, **({"confirm_personal_data": True} if hits else {})}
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
    try:
        if (args.preset is None) == (args.sources is None):
            raise UsageError("give a preset or --sources")
        if args.sources is not None:
            if args.host_path is not None:
                raise UsageError("--host-path goes with a preset; a sources file gives each source's path")
            if args.sources == "-":
                loaded = vacuum.parse_sources(sys.stdin.read(), root)
            else:
                loaded = vacuum.load_sources(Path(args.sources), root)
            if args.mounts:
                print(vacuum.mounts(loaded), end="")
                return 0
            sources, space, interval, settle = loaded.sources, args.space or loaded.space, loaded.interval, loaded.settle
        else:
            if args.mounts:
                raise UsageError("--mounts goes with --sources")
            sources = [vacuum.preset_source(args.preset, root / args.preset, args.host_path)]
            space, interval, settle = args.space or DEFAULT_SPACE, None, None
        if not args.watch and (args.interval is not None or args.settle is not None):
            raise UsageError("--interval and --settle go with --watch")
        interval = vacuum.duration(args.interval) if args.interval is not None else interval
        settle = vacuum.duration(args.settle) if args.settle is not None else settle
        interval = vacuum.DEFAULT_INTERVAL if interval is None else interval
        settle = vacuum.DEFAULT_SETTLE if settle is None else settle
        if interval <= 0:
            raise UsageError("the interval must be more than 0")
        missing = [str(source.root) for source in sources if not source.root.is_dir()]
        if missing:
            raise UsageError(f"nothing is mounted at {', '.join(missing)}")
        client = from_env()
    except OSError as error:
        raise UsageError(f"can't read {error.filename}: {error.strerror}") from None
    except (vacuum.VacuumError, FileError, ValueError) as error:
        raise UsageError(str(error)) from None
    _service_timezone(client)
    if args.watch:
        return vacuum.watch(client, space, sources, sys.stdout, interval=interval, settle=settle, stop=vacuum.stop_on_signals())
    return vacuum.run(client, space, sources, sys.stdout, dry_run=args.dry_run)


def cmd_hook(args: argparse.Namespace) -> int:
    """Prints the context for a hook, or nothing. It always exits 0, so the agent's prompt always goes through."""
    data = sys.stdin.buffer.read(hooks.MAX_INPUT + 1)
    if len(data) > hooks.MAX_INPUT:
        return 0
    try:
        output = hooks.claude_code(data.decode("utf-8"), from_env(), args.space, args.budget, args.min_terms, args.start_budget)
    except Exception as error:
        print(f"knowr hook: {error}", file=sys.stderr)
        return 0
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


def cmd_digest(args: argparse.Namespace) -> int:
    client = Client()
    if args.model is not None:
        if args.worksheet is not None or args.ops is not None:
            raise UsageError("--model fills in worksheets itself; leave out --worksheet and --ops")
        if sum([bool(args.proposal), args.all, args.watch, args.mounts]) > 1:
            raise UsageError("give one of --proposal, --all, --watch, or --mounts")
        if (args.interval is not None or args.keep_failed is not None or args.every_space) and not args.watch:
            raise UsageError("--interval, --keep-failed, and --every-space go with --watch")
        if args.mounts:
            return _watch_mounts(args.model)
        if args.watch:
            return _watch(args, client)
        return _digest_with_model(args, client)
    if args.watch or args.mounts or args.interval is not None or args.keep_failed is not None or args.every_space:
        raise UsageError("--watch, --interval, --keep-failed, --every-space, and --mounts need --model")
    if args.all:
        raise UsageError("--all needs --model")
    if args.worksheet is None:
        if args.ops is not None:
            raise UsageError("--ops needs --worksheet, the worksheet the operations answer")
        body = {"proposal": args.proposal} if args.proposal else {}
        print(json.dumps(client.post("s", args.space, "digest", body=body), indent=2, ensure_ascii=False))
        return 0
    if args.ops is None:
        raise UsageError("give the operations with --ops FILE, or --ops - to read standard input")
    if args.proposal is not None:
        raise UsageError("--proposal is for getting a worksheet; the worksheet already names its proposal")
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
    result = client.post("s", args.space, "digest", body=submission)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result.get("status") == "invalid" else 0


def cmd_model(args: argparse.Namespace) -> int:
    entries = _models()
    if not entries:
        print("No models in models.yaml.")
        return 0
    rows = [("NAME", "ADAPTER", "MODEL", "WHERE", "KEY")]
    for name, entry in sorted(entries.items()):
        if entry["adapter"] == "openai":
            key, path = entry["api_key_env"], entry["api_key_file"]
            if key:
                shown = f"{key} ({'set' if os.environ.get(key) else 'not set'})"
            elif path:
                shown = f"{path} ({'found' if os.path.isfile(path) else 'missing'})"
            else:
                shown = "none"
            rows.append((name, "openai", entry["model"], entry["url"], shown))
        else:
            rows.append((name, "command", "-", " ".join(entry["command"]), "-"))
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    return 0


def _models() -> dict:
    from knowr.files import FileError
    from knowr.instance import Instance
    from knowr.models import ModelError, load

    try:
        return load(Instance.from_env().root)
    except (ModelError, FileError) as error:
        raise UsageError(str(error)) from None

def _entry(name: str) -> dict:
    entries = _models()
    entry = entries.get(name)
    if entry is None:
        names = ", ".join(sorted(entries)) or "none"
        raise UsageError(f"models.yaml has no model named {name!r}; it has {names}")
    return entry


def _watch(args: argparse.Namespace, client: Client) -> int:
    from knowr.instance import Instance
    from knowr.models import FILE, watch
    from knowr.vacuum import VacuumError, duration, stop_on_signals

    _service_timezone(client)
    entry = _entry(args.model)
    try:
        interval = duration(args.interval) if args.interval else 60.0
    except VacuumError as error:
        raise UsageError(str(error)) from None
    if interval <= 0:
        raise UsageError("--interval must be more than 0")
    keep = Path(args.keep_failed) if args.keep_failed is not None else None
    if keep is not None and not keep.is_dir():
        raise UsageError(f"--keep-failed needs a folder that exists: {keep}")
    path = Instance.from_env().root / FILE
    started = _signature(path)
    every = (lambda: [space["name"] for space in client.get("admin", "spaces")["spaces"]]) if args.every_space else None
    return watch(
        client, args.space, args.model, entry, sys.stdout, interval=interval, changed=lambda: _signature(path) != started, stop=stop_on_signals(), keep=keep, spaces=every
    )


def _signature(path: Path) -> tuple | None:
    """What tells a changed file: a file mounted on its own and replaced on the host keeps its old inode, unlinked."""
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return status.st_ino, status.st_size, status.st_mtime_ns, status.st_nlink > 0


def _watch_mounts(name: str) -> int:
    """Prints the files a watcher for this backend needs from the data folder, one a line, for knowr-digest."""
    from knowr.instance import Instance
    from knowr.models import FILE

    entry = _entry(name)
    if entry.get("api_key_env"):
        raise UsageError(f"{name} takes its key from the environment variable {entry['api_key_env']}; knowr-digest takes a key only from a file, so use api_key_file")
    needed = [FILE]
    if entry.get("api_key_file"):
        root = Instance.from_env().root
        key = Path(os.path.normpath(entry["api_key_file"]))
        if not key.is_relative_to(root):
            raise UsageError(f"{name}'s key file {key} isn't in the data folder, and knowr-digest mounts files only from there")
        needed.append(key.relative_to(root).as_posix())
    print("\n".join(needed))
    return 0


def _digest_with_model(args: argparse.Namespace, client: Client) -> int:
    from knowr.models import ModelError, digest

    entry = _entry(args.model)
    pending = [item["proposal"] for item in client.get("admin", "s", args.space, "proposals")["proposals"] if item["status"] == "pending"]
    if args.proposal:
        chosen = [args.proposal]
    elif args.all:
        chosen = pending
    else:
        chosen = pending[:1]
    if not chosen:
        print(f"Nothing is pending in space {args.space}.")
        return 0
    guide = client.get("schema", "instructions")["text"]
    schema = client.get("schema", "operations")
    failed = 0
    for proposal in chosen:
        try:
            outcome = digest(client, args.space, args.model, entry, proposal, guide, schema)
        except ModelError as error:
            print(f"{proposal}: still pending: {error}", flush=True)
            failed += 1
            if not args.all:
                break
            continue
        tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}"
        if outcome.status == "pending":
            failed += 1
            print(f"{proposal}: still pending after {tries} by {args.model}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
        else:
            count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
            print(f"{proposal}: {outcome.status} by {args.model} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
    return 1 if failed else 0

def cmd_review(args: argparse.Namespace) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UsageError("review needs an interactive terminal: run it with docker exec -it, or the scripts/knowr host script")
    reviewer = args.reviewer or os.environ.get("KNOWR_REVIEWER") or "owner"
    client = Client()
    items = client.get("admin", "s", args.space, "proposals")["proposals"]
    if not items:
        print(f"Nothing to review in space {args.space}.")
        return 0
    counts = {"accepted": 0, "rejected": 0, "sent back": 0, "skipped": 0}
    for number, item in enumerate(items, start=1):
        shown = client.get("admin", "s", args.space, "proposals", item["proposal"])
        look = _Look()
        print(_render(shown, number, len(items), look))
        outcome = _decide(client, args.space, shown, reviewer, look)
        if outcome == "quit":
            break
        counts[outcome] += 1
    print(", ".join(f"{count} {name}" for name, count in counts.items()) + ".")
    return 0


def _decide(client: Client, space: str, shown: dict, reviewer: str, look: _Look) -> str:
    proposal, held = shown["proposal"], shown["status"] == "held"
    path = ("admin", "s", space, "proposals", proposal)
    choices = ["[a]ccept", "[r]eject"] + (["[d]igest again"] if held else ["[w]orksheet"]) + (["[i]nput"] if _folded(shown) else []) + ["[s]kip", "[q]uit"]
    while True:
        try:
            answer = input(", ".join(choices) + "? ").strip().lower()
        except EOFError:
            print()
            return "quit"
        try:
            if answer == "a":
                merged = client.post(*path, "accept", body={"by": reviewer, "head": shown["head"]})
                print(f"Accepted {proposal}: main is now {merged['commit'][:12]}.")
                return "accepted"
            if answer == "r":
                reason = input("Reason: ").strip()
                if not reason:
                    print("A rejection needs a reason.")
                    continue
                client.post(*path, "reject", body={"by": reviewer, "reason": reason, "head": shown["head"]})
                print(f"Rejected {proposal}.")
                return "rejected"
            if answer == "d" and held:
                client.post(*path, "redo", body={"head": shown["head"]})
                print(f"Sent {proposal} back to be digested again.")
                return "sent back"
            if answer == "w" and not held:
                print(json.dumps(client.post("s", space, "digest", body={"proposal": proposal}), indent=2, ensure_ascii=False))
                continue
            if answer == "i" and _folded(shown):
                print("\n".join(_inputs(shown, look, full=True)) + "\n")
                continue
            if answer == "s":
                return "skipped"
            if answer == "q":
                return "quit"
        except ServiceError as error:
            print(f"knowr: {error}")
            continue
        print("Type one of the letters in brackets.")


INPUT_LINES = 15
STYLES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33"}
MARKERS = {"added": ("+", "green"), "replaced": ("~", "yellow"), "edited": ("~", "yellow"), "sourced": ("+", "dim"), "removed": ("-", "red")}
OLD_REASONS = {"vacuum input waits for review": "the config holds vacuum input for review (tell.vacuum_action)"}
SKIPPED = re.compile(r"Skipped (?P<path>\S+?)(?:#L(?P<from>\d+)-(?P<to>\d+))? as (?P<reason>\w+)(?:: (?P<note>.*))?")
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


def _render(shown: dict, number: int | None, total: int | None, look: _Look, full: bool = False, more: str = "type i to see them all") -> str:
    """One proposal on the review screen: why it's held, or how it merged, its sources and inputs, then its
    changes by page."""
    rule = look.style("═" * look.width, "bold")
    place = f"{number} of {total} · " if number else ""
    lines = [rule, look.style(f"  PROPOSAL {place}{shown['proposal']} · {shown['status']}", "bold"), rule]
    if shown["summary"]:
        lines += ["", *look.wrap(shown["summary"], "  ", "  ")]
    merged = shown["status"] in ("merged", "reverted")
    if merged:
        lines += _decision(shown, look)
    elif shown["status"] == "held":
        lines += ["", look.style("  WHY IT'S HELD", "bold"), *look.wrap("Held means it waits for your decision. It isn't an error unless a reason below says something failed.", "    ", "    ", "dim")]
        lines += [line for reason in shown["reasons"] for line in look.wrap(_plain(reason), "    • ", "      ")]
    elif shown["message"] is None:
        lines += ["", look.style("  NOT DIGESTED YET", "bold"), "    Accepting stores the input without changing any page."]
    if shown["behind"]:
        moved = f"Main has {_plural(shown['behind'], 'newer commit')}; accepting replays this proposal onto them."
        lines += ["", *look.wrap(moved, "  ", "  ", "yellow")]
    lines += ["", look.style("  SOURCE", "bold")]
    many = len(shown["inputs"]) > 1
    for index, entry in enumerate(shown["inputs"], start=1):
        origin = entry["origin"]
        if origin:
            where = f"{origin['path']} ({origin['tool']}, {entry['channel']})"
        else:
            where = f"told via {entry['channel']}" + (f" ({entry['client']})" if entry["client"] else "")
        lines += look.wrap((f"Input {index}: " if many else "") + where, "    ", "      ")
        stored = f"stored as {entry['path']}, trust {entry['trust']}" + (", secret lines hidden" if entry["redacted"] else "")
        lines += look.wrap(stored, "      ", "      ", "dim")
        if entry["previous"]:
            lines += look.wrap(f"newer version of {entry['previous']}", "      ", "      ", "dim")
        if entry["note"]:
            lines += look.wrap(f"Note: {entry['note']}", "      ", "      ")
    paths = {entry["path"]: index for index, entry in enumerate(shown["inputs"], start=1)}
    if shown["changes"]:
        lines += ["", look.style("  CHANGED" if merged else "  WOULD CHANGE", "bold"), *look.wrap(_tally(shown["changes"]), "    ", "    ")]
    if shown["notes"]:
        lines += ["", look.style("  NOTES FROM THE DIGEST", "bold")]
        lines += [line for note in _notes(shown["notes"], paths, many) for line in look.wrap(note, "    • ", "      ")]
    lines += _inputs(shown, look, full, more)
    if shown["changes"]:
        lines += look.heading("CHANGES BY PAGE")
        for page in shown["changes"]:
            lines += _page(page, paths, many, look)
    return "\n".join(lines) + "\n"


def _when(moment: str) -> str:
    """An ISO time as the CLI shows it: in the local time zone, to the minute."""
    return f"{datetime.fromisoformat(moment).astimezone():%Y-%m-%d %H:%M}"


def _plain(reason: str) -> str:
    """A policy reason as the review screen shows it, for reasons recorded in older wording."""
    return OLD_REASONS.get(reason, reason)


def _decision(shown: dict, look: _Look) -> list[str]:
    """How a merged proposal merged, the notes policy made, and the revert that undid it, if one did."""
    decision = shown["decision"] or ""
    when = _when(shown["merged_at"])
    how = f"Merged on its own at {when}." if decision == "auto" else f"Merged at {when}: {decision}."
    lines = ["", look.style("  HOW IT MERGED", "bold"), *look.wrap(how, "    ", "    ")]
    notes = shown["reasons"][:-1] if decision == "auto" else []
    lines += [line for note in notes for line in look.wrap(_plain(note), "    • ", "      ")]
    if shown["reverted"]:
        undone = f"Then {shown['reverted']['decision'].rstrip('.')} ({_when(shown['reverted']['when'])})."
        lines += look.wrap(undone, "    ", "    ", "yellow")
    else:
        lines += look.wrap(f"To undo it: knowr revert {shown['proposal']} --reason TEXT", "    ", "    ", "dim")
    return lines


def _notes(notes: list[str], paths: dict[str, int], many: bool) -> list[str]:
    """The digest's notes, with skipped lines named by input line numbers. Lines skipped as not durable, such as
    headings and blank lines, share one note."""
    found: list[str] = []
    durable: list[str] = []
    for note in notes:
        note = note.strip()
        match = SKIPPED.fullmatch(note)
        if match is None:
            found.append(note)
            continue
        index = paths.get(match["path"])
        span = None if match["from"] is None else match["from"] if match["from"] == match["to"] else f"{match['from']}-{match['to']}"
        if index is None:
            where = match["path"] + (f" lines {span}" if span else "")
        elif span is None:
            where = f"input {index}" if many else "the whole input"
        else:
            where = (f"input {index} " if many else "") + ("line " if "-" not in span else "lines ") + span
        if match["reason"] == "not_durable" and span is not None:
            durable.append(f"{index}:{span}" if many and index else span)
            continue
        reason = SKIP_REASONS.get(match["reason"], match["reason"].replace("_", " "))
        found.append(f"Skipped {where} as {reason}" + (f": {match['note']}" if match["note"] else ""))
    if durable:
        found.insert(0, "Skipped as not durable: lines " + ", ".join(durable))
    return found


def _inputs(shown: dict, look: _Look, full: bool, more: str = "") -> list[str]:
    """Each input's lines, numbered as claims cite them; past INPUT_LINES only when full."""
    lines = []
    many = len(shown["inputs"]) > 1
    for index, entry in enumerate(shown["inputs"], start=1):
        lines += look.heading((f"INPUT {index}" if many else "INPUT") + " (claims cite these line numbers)")
        text = entry["text"].split("\n")
        if text and text[-1] == "":
            text.pop()
        width = len(str(len(text)))
        shown_lines = text if full else text[:INPUT_LINES]
        for number, line in enumerate(shown_lines, start=1):
            wrapped = textwrap.wrap(line, look.width, initial_indent=f"  {number:>{width}}  ", subsequent_indent=" " * (width + 4), break_on_hyphens=False)
            lines += wrapped or [f"  {number:>{width}}"]
        if len(text) > len(shown_lines):
            lines.append(look.style(f"  … {len(text) - len(shown_lines)} more lines: {more}", "dim"))
    return lines


def _folded(shown: dict) -> bool:
    return any(len(entry["text"].rstrip("\n").split("\n")) > INPUT_LINES for entry in shown["inputs"])


def _tally(changes: list[dict]) -> str:
    """What a proposal would change, in counts."""
    counts = {name: sum(claim["change"] == name for page in changes for claim in page["claims"]) for name in MARKERS}
    new = sum(page["status"] == "new" for page in changes)
    parts = [_plural(new, "new page"), _plural(len(changes) - new, "changed page"), _plural(counts["added"], "claim") + " added"]
    parts += [f"{counts[name]} {label}" for name, label in (("replaced", "replaced"), ("edited", "edited"), ("sourced", "given new sources"), ("removed", "removed"))]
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
    """Sources as input line numbers, such as [31-33]; with several inputs, [2:31-33]."""
    items = []
    for source in sources:
        span = str(source["from"]) if source["from"] == source["to"] else f"{source['from']}-{source['to']}"
        index = paths.get(source["path"])
        items.append(f"{source['path']}#L{span}" if index is None else f"{index}:{span}" if many else span)
    return " [" + ", ".join(items) + "]" if items else ""


def cmd_recent(args: argparse.Namespace) -> int:
    items = Client().get("admin", "s", args.space, "recent", query={"since": args.since})["proposals"]
    if not items:
        print(f"Nothing merged in space {args.space} in the last {args.since}.")
        return 0
    look = _Look()
    print(look.style(f"Merged in space {args.space} in the last {args.since}, newest first", "bold"))
    for item in items:
        when = _when(item["when"])
        how = "" if item["decision"] == "auto" else f" ({item['decision']})"
        print()
        print(look.style(f"  {item['proposal']} · {when}{how}", "bold"))
        for source in item["sources"]:
            print("\n".join(look.wrap(source, "    ", "      ")))
        counts = item["counts"]
        print("\n".join(look.wrap(_counts(counts), "    ", "    ", "dim")))
        flags = [_plain(note) for note in item["notes"]]
        flags += [f"replaces {_plural(counts['supersede_claim'], 'claim')}"] if counts.get("supersede_claim") else []
        flags += [f"removes {_plural(counts['retract_claim'], 'claim')}"] if counts.get("retract_claim") else []
        for flag in flags:
            print("\n".join(look.wrap(flag, "    ! ", "      ", "yellow")))
        if item["reverted"]:
            print("\n".join(look.wrap(f"Then {item['reverted']['decision'].rstrip('.')}.", "    ", "    ", "yellow")))
    print()
    print(f"{_plural(len(items), 'proposal')}. To see one: knowr show ID. To undo one: knowr revert ID --reason TEXT.")
    return 0


def _counts(counts: dict[str, int]) -> str:
    """What a merged proposal changed, from its operation counts."""
    parts = [_plural(counts[op], noun) for op, noun in (("create_page", "new page"),) if counts.get(op)]
    parts += [f"{_plural(counts['add_claim'], 'claim')} added"] if counts.get("add_claim") else []
    parts += [f"{counts[op]} {label}" for op, label in (("supersede_claim", "replaced"), ("retract_claim", "removed"), ("add_source", "given new sources")) if counts.get(op)]
    return ", ".join(parts) + "." if parts else "No page changes."


def cmd_show(args: argparse.Namespace) -> int:
    shown = Client().get("admin", "s", args.space, "proposals", args.proposal)
    look = _Look()
    print(_render(shown, None, None, look, full=args.input, more="add --input to see them all"), end="")
    return 0


def cmd_revert(args: argparse.Namespace) -> int:
    name = args.reviewer or os.environ.get("KNOWR_REVIEWER") or "owner"
    body = {"by": name, "reason": args.reason, "redo": args.redo}
    if (args.proposal is None) == (args.member is None):
        raise UsageError("give a proposal or --member")
    client = Client()
    if args.member is not None:
        items = client.get("admin", "s", args.space, "recent", query={"since": args.since})["proposals"]
        theirs = [item for item in items if item["members"] == [args.member] and not item["reverted"]]
        if not theirs:
            print(f"Nothing from {args.member} merged in space {args.space} in the last {args.since}.")
            return 0
        failed = 0
        for item in theirs:
            try:
                result = client.post("admin", "s", args.space, "proposals", item["proposal"], "revert", body=body)
            except ServiceError as error:
                failed += 1
                print(f"Couldn't revert {item['proposal']}: {error}")
                continue
            print(f"Reverted {item['proposal']}: {item['summary'] or 'no page changes'}.")
            for line in result["kept"]:
                print(f"  Left as it is: {line}")
        return 1 if failed else 0
    result = client.post("admin", "s", args.space, "proposals", args.proposal, "revert", body=body)
    print(f"Reverted {args.proposal}: main is now {result['commit'][:12]}.")
    if result["pages"]:
        print("Pages changed: " + ", ".join(result["pages"]) + ".")
    for line in result["kept"]:
        print(f"Left as it is: {line}")
    if result["again"]:
        print(f"Its inputs wait to be digested again as proposal {result['again']}.")
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    result = Client().post("admin", "s", args.space, "recheck", body={"dry_run": args.dry_run})
    items = result["proposals"]
    if not items:
        print(f"No proposals are held in space {args.space}.")
        return 0
    look = _Look()
    changed = [item for item in items if item["changed"]]
    merged = sum(1 for item in changed if item["status"] == "merged")
    verb = "would merge" if args.dry_run else "merged"
    for item in changed:
        print()
        print(look.style(f"  {item['proposal']} · {verb if item['status'] == 'merged' else 'still held'}", "bold"))
        if item["summary"]:
            print("\n".join(look.wrap(item["summary"], "    ", "    ")))
        print("\n".join(look.wrap(f"was {item['was']}", "    ", "      ", "dim")))
        print("\n".join(look.wrap(f"now {item['now']}", "    ", "      ", "green" if item["status"] == "merged" else "yellow")))
    print()
    print(
        f"{_plural(len(items), 'held proposal')} checked under the current policy: {merged} {verb}, "
        f"{len(changed) - merged} still held with new reasons, {len(items) - len(changed)} unchanged."
    )
    if args.dry_run and changed:
        print("Nothing changed. Run it without --dry-run to apply it.")
    return 0


def cmd_lint(args: argparse.Namespace) -> int:
    if args.worksheet:
        receipts = Client().post("admin", "s", args.space, "lint", "worksheets")["proposals"]
        for receipt in receipts:
            print(f"{receipt['proposal']}: {receipt['input']} ({receipt['status']})")
        if receipts:
            print(f"Opened {len(receipts)} proposal{'' if len(receipts) == 1 else 's'}. A digest resolves them: knowr digest --model NAME --all, or the digest watcher.")
        else:
            print("Nothing needs judgment, or open lint proposals already list it.")
        return 0
    found = Client().get("admin", "s", args.space, "lint")["findings"]
    for item in found:
        where = f"{item['path']}:{item['line']}" if item["line"] else item["path"]
        print(f"{where}: {item['code']}: {item['message']}")
    print(f"{len(found)} finding{'' if len(found) == 1 else 's'}." if found else "No findings.")
    return 1 if found else 0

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
    "digest": cmd_digest,
    "review": cmd_review,
    "recent": cmd_recent,
    "show": cmd_show,
    "revert": cmd_revert,
    "recheck": cmd_recheck,
    "model": cmd_model,
    "lint": cmd_lint,
}
