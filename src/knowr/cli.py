"""The knowr command line. Everything but serve, mcp, schema, and token generate goes through the service's socket; the vacuum can also use HTTP with a token."""

import argparse
import json
import os
import sys
from pathlib import Path

from knowr import __version__
from knowr import hooks
from knowr.client import Client, ServiceError, Unreachable, from_env

DEFAULT_SPACE = "me"
SCOPES = ("read", "write")
SCHEMAS = ("envelope", "operations", "receipt", "vacuum")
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

    ask = commands.add_parser("ask", help="search a space, fetch a page, or show the topic map")
    ask.add_argument("query", nargs="*", help="what to look for; leave it out for the topic map")
    ask.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to ask (default: {DEFAULT_SPACE})")
    ask.add_argument("--page", help="a page or raw input to fetch whole, such as pages/ssh.md")
    ask.add_argument("--map", action="store_true", help="show only the topic map's entries that match")
    ask.add_argument("--budget", type=int, help="the most tokens to return")

    tell = commands.add_parser("tell", help="push text into a space and print a receipt")
    tell.add_argument("file", nargs="?", help="a file to read, or - for standard input")
    tell.add_argument("--space", default=DEFAULT_SPACE, help=f"the space to tell (default: {DEFAULT_SPACE})")
    tell.add_argument("--note", help="a short note to keep with the input")

    token = commands.add_parser("token", help="manage network tokens")
    actions = token.add_subparsers(dest="action", metavar="ACTION", required=True)
    create = actions.add_parser("create", help="create a token and print it, once")
    create.add_argument("name", help="lowercase letters, digits, dots, and dashes")
    create.add_argument("--space", action="append", dest="spaces", help=f"a space it can use; repeat for more (default: {DEFAULT_SPACE})")
    create.add_argument("--scope", choices=SCOPES, required=True, help="read can ask; write can also tell")
    actions.add_parser("list", help="list tokens, never their values")
    revoke = actions.add_parser("revoke", help="revoke a token")
    revoke.add_argument("name")
    actions.add_parser("generate", help="print a new random token without registering it")

    space = commands.add_parser("space", help="list spaces")
    space_actions = space.add_subparsers(dest="action", metavar="ACTION", required=True)
    space_actions.add_parser("list", help="list spaces and their descriptions")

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

    schema = commands.add_parser("schema", help="print one of knowr's JSON Schemas")
    schema.add_argument("name", choices=SCHEMAS)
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
    try:
        return COMMANDS[args.command](args)
    except (Unreachable, ServiceError, UsageError) as error:
        print(f"knowr: {error}", file=sys.stderr)
        return 1


class UsageError(Exception):
    """A command the CLI can't send as given."""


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
    print(json.dumps(Client().post("s", args.space, "tell", body=body), indent=2))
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
        rows = [("NAME", "SCOPE", "SPACES", "CREATED", "LAST USED")]
        rows += [(t["name"], t["scope"], ",".join(t["spaces"]), t["created"], t["last_used"] or "never") for t in tokens]
        if tokens:
            widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
            for row in rows:
                print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())
    elif args.action == "revoke":
        client.delete("admin", "tokens", args.name)
        print(f"Revoked token {args.name}.")
    return 0


def cmd_space(args: argparse.Namespace) -> int:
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
    if args.watch:
        return vacuum.watch(client, space, sources, sys.stdout, interval=interval, settle=settle)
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

    print(json.dumps(schema(args.name), indent=2))
    return 0


COMMANDS = {
    "ask": cmd_ask,
    "tell": cmd_tell,
    "token": cmd_token,
    "space": cmd_space,
    "index": cmd_index,
    "vacuum": cmd_vacuum,
    "hook": cmd_hook,
    "schema": cmd_schema,
}
