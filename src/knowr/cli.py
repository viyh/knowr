"""knowr's command line. Everything but serve, mcp, setup, ui, schema, prompt, and client generate goes through the service's socket; the vacuum can also use HTTP with a token."""

import argparse
import contextlib
import json
import os
import shlex
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from knowr import __version__, hooks
from knowr.agents import AGENTS, WITH_HOOKS
from knowr.client import Client, ServiceError, Unreachable, from_env, sign_in_file, user_agent
from knowr.files import preset_names
from knowr.permissions import ASK, CLIENT_TYPES, IN_SPACE, PERMISSIONS
from knowr.projects import alike
from knowr.screen import Look, op_counts, folded, render, source_lines, local_minute
from knowr.words import plural

if TYPE_CHECKING:
    from knowr.vacuum import Folder, VacuumFile

DEFAULT_SPACE = "_"
"""The space of whoever runs a command that names none, as knowr space default shows it."""
HOST_SCRIPTS = Path("/opt/knowr/share/scripts")
"""Where the image keeps the scripts that run on the host."""
SCHEMAS = ("envelope", "operations", "receipt", "vacuum", "preset", "worksheet", "defrag-operations", "access", "debug")
PROMPTS = ("distill", "defrag")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="knowr",
        description="A knowledge base that agents search and add to.",
        epilog="On your computer, the knowr command also has start, stop, update, and vacuum: knowr update --help lists them.",
    )
    parser.add_argument("--version", action="version", version=f"knowr {__version__}")
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    commands.add_parser("serve", help="run the service")
    _install_options(commands)
    commands.add_parser("mcp", help="MCP over stdio, for local clients")
    _share_options(commands)
    _connect_options(commands)
    _ask_options(commands)
    _tell_options(commands)
    _setup_options(commands)
    _login_options(commands)
    commands.add_parser("logout", help="sign out")
    commands.add_parser("password", help="change your password, which signs you out everywhere")
    _client_options(commands)
    _device_options(commands)
    _link_options(commands)
    _sharing_options(commands)
    _user_options(commands)
    _space_options(commands)
    _index_options(commands)
    _vacuum_options(commands)
    _hook_options(commands)
    _distill_options(commands)
    _model_options(commands)
    _review_options(commands)
    commands.add_parser("ui", help="print the web UI's address")
    _recent_options(commands)
    _show_options(commands)
    _undo_options(commands)
    _archive_options(commands)
    _erase_options(commands)
    _recheck_options(commands)
    _pause_options(commands)
    _read_only_options(commands)
    _lint_options(commands)
    _defrag_options(commands)
    _schema_options(commands)
    _prompt_options(commands)
    return parser


def _install_options(commands: Any) -> None:
    install = commands.add_parser("install", help="print a script that installs knowr on this computer, to pipe to sh")
    install.add_argument("--data", metavar="DIR", help="the folder for knowr's data (default: ~/knowr)")
    install.add_argument("--port", help="the web UI's port (default: 8767)")
    install.add_argument("--agent-port", help="the port agents connect to (default: 8765)")
    install.add_argument("--image", help="the image to run (default: viyh/knowr)")
    install.add_argument("--command-only", action="store_true", help="install only the knowr command, to use a knowr on another device")


def _share_options(commands: Any) -> None:
    share = commands.add_parser("share", help="send chosen claims or text to another space, here or on another knowr (unstable)")
    share.add_argument("claims", nargs="*", metavar="CLAIM", help="claim IDs whose current text to send")
    share.add_argument("--text", help="text to send instead of claims; - reads standard input")
    share.add_argument("--to", required=True, metavar="SPACE", help="the space to send to")
    share.add_argument("--from", dest="source", default=DEFAULT_SPACE, metavar="SPACE", help="the space the claims are in (default: your default space)")
    share.add_argument("--url", help="another knowr's URL, such as https://knowr.example.com; the token comes from KNOWR_SHARE_TOKEN")
    share.add_argument("--note", help="a note to send with it")
    share.add_argument("--yes", action="store_true", help="send it even if it looks like it holds personal data")


def _connect_options(commands: Any) -> None:
    connect = commands.add_parser("connect", help="connect an agent to knowr: print the commands or config, or make the changes")
    connect.add_argument("client", choices=AGENTS, help="the agent to connect")
    connect.add_argument("--apply", action="store_true", help="show what changes in the agent's settings, ask, and then change them (claude-code, codex, agy, or copilot)")
    connect.add_argument("--files", metavar="FOLDER", help="put the agent's settings in this folder, laid out as its home folder, for an agent in a container")
    connect.add_argument("--container", help="the knowr container's name (default: KNOWR_CONTAINER, or knowr)")
    connect.add_argument("--agent-port", type=int, help="the port agents connect to (default: KNOWR_AGENT_PORT, or 8765)")
    connect.add_argument("--url", help="the address of a knowr on another device, such as https://knowr.example.com")
    connect.add_argument("--name", help="with --url, what the agent's settings call that knowr (default: knowr); one with another name gives its tools only, so it can go next to the agent's main knowr")


def _ask_options(commands: Any) -> None:
    ask = commands.add_parser("ask", help="search a space, fetch a page, or show the standing rules and topic map")
    ask.add_argument("query", nargs="*", help="what to look for; leave it out for the standing rules and topic map")
    ask.add_argument("--space", default=DEFAULT_SPACE, help="the space to ask (default: your default space)")
    ask.add_argument("--page", help="a page or raw source to fetch whole, such as pages/reference/ssh.md")
    ask.add_argument("--map", action="store_true", help="show only the topic map's entries that match")
    ask.add_argument("--budget", type=int, help="the most tokens to return")
    ask.add_argument("--archived", action="store_true", help="with a query or --page, also show what's archived")
    ask.add_argument("--as-of", metavar="DATE", help="answer from the claims as they stood at the end of this day")


def _tell_options(commands: Any) -> None:
    tell = commands.add_parser("tell", help="push text into a space and print a receipt")
    tell.add_argument("file", nargs="?", help="a file to read, or - for standard input")
    tell.add_argument("--space", default=DEFAULT_SPACE, help="the space to tell (default: your default space)")
    tell.add_argument("--note", help="a short note to keep with the source")
    tell.add_argument("--confirm-personal-data", action="store_true", help="keep personal data the space would otherwise ask about")


def _setup_options(commands: Any) -> None:
    setup = commands.add_parser("setup", help="print a link to choose the owner's username and password, for whoever can read knowr's data")
    setup.add_argument("--reset", action="store_true", help="when the owner has a password already, let them choose another")


def _login_options(commands: Any) -> None:
    login = commands.add_parser("login", help="sign in with your username and password, so commands can do what you may do")
    login.add_argument("--print", action="store_true", dest="printed", help="read a username and a password from standard input, a line each, and print its key")


def _client_options(commands: Any) -> None:
    client = commands.add_parser("client", help="manage the programs that connect to knowr, each with its own ID, token, and permissions")
    actions = client.add_subparsers(dest="action", metavar="ACTION", required=True)
    actions.add_parser("list", help="list clients, never their tokens")
    create = actions.add_parser("add", help="add a client and print its token, once")
    create.add_argument("name", nargs="?", help="lowercase letters, digits, dots, and dashes (default: what the agent that --agent names calls itself)")
    create.add_argument("--type", choices=CLIENT_TYPES, default="agent", help="what it is, which limits what it can be allowed (default: agent)")
    create.add_argument("--space", action="append", dest="spaces", help="a space it can use; repeat for more (default: every one its device gets, or for automation and distill, your default space)")
    create.add_argument("--every-space", action="store_true", default=None, help="every space there is with --type distill, or that its device gets, new ones too")
    create.add_argument("--allow", action="append", choices=PERMISSIONS, help="what it can do in these spaces; repeat for more (default for an agent: ask and tell)")
    create.add_argument("--expires", metavar="TIME", help="when it stops working, such as 2026-03-04T08:00:00Z; automation needs one")
    create.add_argument("--agent", help="which agent it is, such as claude-code, so that rules covers its memory files too")
    create.add_argument("--device", metavar="NAME", help="your device that it's on, whose name goes in front of its own (default: the one that knowr runs on)")
    create.add_argument("--number", action="store_true", help="if the name is taken, add a number to it")
    create.add_argument("--kept", action="store_true", help="if the token on standard input still works in these spaces, print it again and add nothing")
    create.add_argument("--user", help="whose client it is, if you administer knowr (default: yours)")
    changed = actions.add_parser("set", help="change what a client can do in a space, from its next request; its token stays")
    changed.add_argument("client", help="its name or ID")
    changed.add_argument("--allow", action="append", choices=PERMISSIONS, help="what it can do in these spaces, in place of what it could; repeat for more (default: what its type starts with)")
    changed.add_argument("--space", action="append", dest="spaces", help="a space it can use, or user for your own; repeat for more")
    changed.add_argument("--no-space", action="append", default=[], metavar="SPACE", dest="taken", help="a space it can't use any more; repeat for more")
    changed.add_argument("--every-space", action=argparse.BooleanOptionalAction, help="every space its device gets, or with type distill, every one there is, new ones too, in place of what you set for each; with --no-every-space, only the ones that --space names")
    regenerate = actions.add_parser("regenerate", help="give a client a new token in place of its old one, and print it, once")
    regenerate.add_argument("client", help="its name or ID")
    gone = actions.add_parser("remove", help="remove a client, so its token stops working at its next request")
    gone.add_argument("client", help="its name or ID")
    actions.add_parser("generate", help="print a new random token without adding a client")


def _device_options(commands: Any) -> None:
    device = commands.add_parser("device", help="manage your devices, and what each one can do in which spaces")
    device_actions = device.add_subparsers(dest="action", metavar="ACTION", required=True)
    device_actions.add_parser("list", help="list devices, with the spaces that each can ask and tell, and the clients on it")
    approved = device_actions.add_parser("approve", help="approve a device's request to connect, by the device setup code on its screen")
    approved.add_argument("code", help="such as WDJB-MJHT")
    approved.add_argument("--name", help="call it this, in place of the name it gives itself")
    approved.add_argument("--yes", action="store_true", help="don't ask first")
    placed = device_actions.add_parser("set", help="change what a device can do in a space, or its public folders, from the next request of the clients on it")
    placed.add_argument("device", help="its name or ID")
    placed.add_argument("--space", action="append", default=[], dest="spaces", help="a space it gets, or user for your own; repeat for more")
    placed.add_argument("--allow", action="append", choices=IN_SPACE, help="what it can do in these spaces, in place of what it could; repeat for both (default: both in a shared space, and ask in your own)")
    placed.add_argument("--no-space", action="append", default=[], metavar="SPACE", dest="taken", help="a space it doesn't get any more; repeat for more")
    placed.add_argument("--public-folder", action="append", default=[], metavar="FOLDER", dest="public", help="a folder whose files other people can read, such as a public repository, so the hooks bring only its own notes there; repeat for more")
    placed.add_argument("--no-public-folder", action="append", default=[], metavar="FOLDER", dest="private", help="a folder that isn't public any more; repeat for more")
    renamed = device_actions.add_parser("rename", help="give a device another name")
    renamed.add_argument("device", help="its name or ID")
    renamed.add_argument("name", help="lowercase letters, digits, and dashes, at most 32")
    gone = device_actions.add_parser("remove", help="remove a device and its clients, so their tokens stop working at their next request")
    gone.add_argument("device", help="its name or ID")


def _link_options(commands: Any) -> None:
    link = commands.add_parser("link", help="get copies of the spaces that this device can ask on another device's knowr, or list where they come from")
    link.add_argument("url", nargs="?", metavar="URL", help="that knowr's address; leave it out to list the links and their copies")
    link.add_argument("--ca-file", metavar="FILE", help="trust the certificate authority in this file for it, as well as the usual ones")
    link.add_argument("--token-file", metavar="FILE", help="read the token from this file, instead of asking for it")
    link.add_argument("--rules", action="store_true", help="take rules in its copies as rules here too")
    link.add_argument("--remove", action="store_true", help="remove the link, with its token and copies")


def _sharing_options(commands: Any) -> None:
    sharing = commands.add_parser("sharing", help="show or change what your devices share: pages, in shared spaces that you name")
    actions = sharing.add_subparsers(dest="action", metavar="ACTION")
    create = actions.add_parser("create", help="make a shared space, with pages of yours and the devices that get it")
    create.add_argument("name", help="what it's called, such as Trip Plans")
    create.add_argument("--description", help="what it's for; agents see it")
    create.add_argument("--page", action="append", default=[], dest="pages", metavar="PAGE", help="a page to share there, with its subpages; repeat for more")
    create.add_argument("--with", action="append", default=[], dest="devices", metavar="DEVICE", help="another device of yours that gets it; repeat for more")
    create.add_argument("--read-only", action="store_true", help="have those devices only read it (default: they can add pages of theirs)")
    add = actions.add_parser("add", help="share pages with a shared space")
    add.add_argument("space", help="its name or ID")
    add.add_argument("pages", nargs="+", metavar="PAGE", help="a page's path; its subpages go with it")
    for action in (create, add):
        action.add_argument("--keep", action="append", default=[], metavar="CLAIM", help="a claim on those pages to keep back; repeat for more")
    remove = actions.add_parser("remove", help="stop sharing pages with a shared space")
    remove.add_argument("space", help="its name or ID")
    remove.add_argument("pages", nargs="+", metavar="PAGE", help="a page's path")
    accept = actions.add_parser("accept", help="accept a space that knowr on another device offers this one")
    decline = actions.add_parser("decline", help="decline one, or leave one that you accepted")
    for action in (accept, decline):
        action.add_argument("space", help="its name or ID")
    change = actions.add_parser("set", help="choose what happens to what a device learns about the pages it shares")
    change.add_argument("mode", choices=("automatic", "ask_first", "off", "default"), help="automatic: it goes to the space by itself; ask_first: each claim waits until you share it; off: nothing more goes; default: as for spaces that you set nothing for")
    change.add_argument("--space", help="only for this space, by name or ID (default: every one that you set nothing for)")
    approve = actions.add_parser("approve", help="share what waits for you, or what you kept back")
    keep = actions.add_parser("keep", help="keep claims back, and whatever replaces them")
    for action, several in ((approve, "*"), (keep, "+")):
        action.add_argument("space", help="its name or ID")
        action.add_argument("claims", nargs=several, metavar="CLAIM", help="a claim's ID" + (" (default: all that wait)" if several == "*" else ""))
    delete = actions.add_parser("delete", help="delete a shared space; the pages stay where they came from")
    delete.add_argument("space", help="its name or ID")
    for action in (create, add, change, accept, delete):
        action.add_argument("--yes", action="store_true", help="don't ask first")
    for action in (add, remove, change, approve, keep):
        action.add_argument("--device", help="one of your devices, by name or ID (default: the one that knowr runs on)")


def _user_options(commands: Any) -> None:
    user = commands.add_parser("user", help="manage the users who can sign in (unstable)")
    user_actions = user.add_subparsers(dest="action", metavar="ACTION", required=True)
    user_actions.add_parser("list", help="list users, their roles, and their priority in disputes")
    for action, text in (("add", "add a user, and ask for their first password"), ("set", "change a user")):
        change = user_actions.add_parser(action, help=text)
        change.add_argument("name", help="lowercase letters, digits, and dashes")
        change.add_argument("--role", action="append", metavar="SPACE=ROLE", help="their role in a space: reader, contributor, reviewer, or manager; repeat for more" + ("; it replaces the roles they have" if action == "set" else ""))
        change.add_argument("--priority", type=int, help="from -1000 to 1000; the higher one wins a dispute (default: 0)")
        change.add_argument("--admin", action=argparse.BooleanOptionalAction, help="whether they administer knowr")
        if action == "set":
            change.add_argument("--password", action="store_true", help="ask for a new password, which signs them out everywhere")
    user_remove = user_actions.add_parser("remove", help="remove a user and their clients; what they added stays")
    user_remove.add_argument("name")


def _space_options(commands: Any) -> None:
    space = commands.add_parser("space", help="list, create, or rename spaces, or choose your default")
    space_actions = space.add_subparsers(dest="action", metavar="ACTION", required=True)
    space_actions.add_parser("list", help="list spaces, their IDs, and their descriptions")
    space_create = space_actions.add_parser("create", help="create a space")
    space_create.add_argument("name", help="lowercase letters, digits, and dashes, at most 32")
    space_create.add_argument("--description", help="what belongs in the space; agents see it")
    space_create.add_argument("--device", action="append", default=[], dest="devices", metavar="DEVICE", help="a device that gets it, besides the one that knowr runs on; repeat for more")
    space_create.add_argument("--user", action="store_true", help="make it your user space, which all of your devices can ask (default: a shared one that the devices you pick tell; to share pages instead, use knowr sharing create)")
    space_create.add_argument("--team", action="store_true", help="a team's space: text that looks like personal data is redacted (unstable)")
    space_rename = space_actions.add_parser("rename", help="give a space another name; its ID, and who can use it, stay")
    space_rename.add_argument("space", help="its name or ID")
    space_rename.add_argument("name", help="lowercase letters, digits, and dashes, at most 32")
    space_default = space_actions.add_parser("default", help="show or choose the space that you, and what you connect, use when you name none")
    space_default.add_argument("space", nargs="?", help="its name or ID (default: show the chosen one)")
    space_id = space_actions.add_parser("id", help="print a space's ID, which stays when it's renamed")
    space_id.add_argument("space", nargs="?", default=DEFAULT_SPACE, help="its name (default: your default space)")


def _index_options(commands: Any) -> None:
    index = commands.add_parser("index", help="rebuild the index from git")
    index.add_argument("--rebuild", action="store_true", required=True, help="delete the index and build it again")
    index.add_argument("--space", help="only this space (default: every space)")


def _vacuum_options(commands: Any) -> None:
    vacuum = commands.add_parser("vacuum", help="push new and changed memory files from mounted folders")
    vacuum.add_argument("preset", nargs="?", choices=preset_names(), help="an agent's files, mounted at ROOT/<preset>")
    vacuum.add_argument("--folders", metavar="FILE", help="a vacuum file (vacuum.yaml), or - to read one from standard input")
    vacuum.add_argument("--mounted", help="without a preset or --folders, the mounts knowr-vacuum made, as --mounts marks them")
    vacuum.add_argument("--space", help="the space to push to (default: the vacuum file's, or its device's own)")
    vacuum.add_argument("--host-path", help="with a preset, its folder on the host as origins show it (default: the preset's, such as ~/.claude)")
    vacuum.add_argument("--root", default="/folders", help="where folders are mounted (default: /folders)")
    modes = vacuum.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="list what would be sent, and send nothing")
    modes.add_argument("--watch", action="store_true", help="keep checking, and send each change once it settles")
    modes.add_argument("--mounts", action="store_true", help="print what a preset or a vacuum file needs mounted, for knowr-vacuum")
    vacuum.add_argument("--add", action="store_true", help="put a preset in vacuum.yaml, the list of what the vacuum collects, or with --dry-run, say what that would collect")
    vacuum.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: 60s)")
    vacuum.add_argument("--settle", help="with --watch, how long a file stays unchanged before it's sent (default: 5m)")


def _hook_options(commands: Any) -> None:
    hook = commands.add_parser("hook", help="print context from knowr for an agent's hook, given the hook's event on standard input")
    hook.add_argument("agent", choices=WITH_HOOKS)
    hook.add_argument("--space", default=DEFAULT_SPACE, help="the space to read (default: your default space)")
    hook.add_argument("--budget", type=int, default=hooks.BUDGET, help=f"the most tokens of notes added to a prompt (default: {hooks.BUDGET})")
    hook.add_argument(
        "--start-budget", type=int, default=hooks.MAX_BUDGET, help=f"the most tokens of map at session start (default and most: {hooks.MAX_BUDGET})"
    )
    hook.add_argument("--min-terms", type=int, default=hooks.MIN_TERMS, help=f"how many of a prompt's words a note must have, in its text, its headings, or its page's title or keywords, to be added (default: {hooks.MIN_TERMS})")


def _distill_options(commands: Any) -> None:
    distill = commands.add_parser("distill", help="print a worksheet for a queued change, or submit operations for one")
    distill.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    distill.add_argument("--change", help="the queued change to distill (default: the oldest)")
    distill.add_argument("--worksheet", help="submit operations for this worksheet")
    distill.add_argument("--ops", metavar="FILE", help="the operations to submit, as JSON, or - for standard input")
    distill.add_argument("--model", metavar="NAME", help="distill with a model named in models.yaml")
    distill.add_argument("--all", action="store_true", help="with --model, distill every queued change, one at a time")
    distill.add_argument("--watch", action="store_true", help="keep distilling queued changes as they arrive, with the model chosen with knowr model use")
    distill.add_argument("--every-space", action="store_true", help="with --watch, distill queued changes in every space, not only --space")
    distill.add_argument("--interval", help="with --watch, how often to check, such as 60s (default: distill.interval in config.yaml)")
    distill.add_argument("--keep-failed", metavar="DIR", help="with --watch, save each failed run's replies and problems in DIR")
    distill.add_argument("--mounts", action="store_true", help="print the files knowr-distill mounts from the data folder")
    distill.add_argument("--check", action="store_true", help="say what's wrong if the model chosen with knowr model use can't distill")


def _model_options(commands: Any) -> None:
    model = commands.add_parser("model", help="list the models in models.yaml, or choose the ones that distill and search")
    model_actions = model.add_subparsers(dest="action", metavar="ACTION", required=True)
    model_actions.add_parser("list", help="list models, never a key's value")
    use = model_actions.add_parser("use", help="choose the model that distills, or searches, or show it")
    use.add_argument("name", nargs="?", help="a model named in models.yaml (default: show the chosen one)")
    use.add_argument("--space", action="append", default=[], metavar="S", dest="spaces", help="a space to send a hosted model, and no other but the ones named; repeat for more")
    use.add_argument("--search", action="store_true", help="the model that searches by meaning: built-in, or a search model in models.yaml")


def _review_options(commands: Any) -> None:
    review = commands.add_parser("review", help="approve or reject queued and waiting changes, in an interactive terminal")
    review.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")


def _recent_options(commands: Any) -> None:
    recent = commands.add_parser("recent", help="list the changes that applied lately, newest first")
    recent.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    recent.add_argument("--since", default="7d", help="how far back, in hours, days, or weeks, such as 12h, 7d, or 2w (default: 7d)")


def _show_options(commands: Any) -> None:
    show = commands.add_parser("show", help="show one change, open or applied, as the review screen does")
    show.add_argument("change", help="the change's ID, such as c7c2m9q4h")
    show.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    show.add_argument("--source", action="store_true", help="show every line of its sources")


def _undo_options(commands: Any) -> None:
    undo = commands.add_parser("undo", help="undo an applied change, or what one user's agents applied lately, in new commits on main")
    undo.add_argument("change", nargs="?", help="the change's ID, such as c7c2m9q4h")
    undo.add_argument("--user", help="instead, undo every change whose sources all came from this user, newest first (unstable)")
    undo.add_argument("--since", default="7d", help="with --user, how far back, such as 12h, 7d, or 2w (default: 7d)")
    undo.add_argument("--reason", required=True, help="why, recorded in the commit")
    undo.add_argument("--redo", action="store_true", help="also send its sources back to be distilled again")
    undo.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")


def _archive_options(commands: Any) -> None:
    for command, text in (("archive", "set a claim, or a page and its subpages, aside: searches and agents leave it out"), ("unarchive", "bring back an archived claim, or a page and its subpages")):
        aside = commands.add_parser(command, help=text)
        aside.add_argument("target", help="a claim's ID, such as kq7m2xa, or a page, such as pages/reference/boat.md")
        aside.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")


def _erase_options(commands: Any) -> None:
    gone = commands.add_parser("erase", help="erase a source for good, with its claims and every trace in the space's history; this can't be undone")
    gone.add_argument("source", help="the source's path, such as raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md")
    gone.add_argument("--dry-run", action="store_true", help="only show what would go")
    gone.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")


def _recheck_options(commands: Any) -> None:
    recheck = commands.add_parser("recheck", help="decide each waiting change again under the current approval rules, applying what now passes")
    recheck.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    recheck.add_argument("--dry-run", action="store_true", help="show what would change, and change nothing")


def _pause_options(commands: Any) -> None:
    for action, text in (("pause", "make the vacuum or distilling wait until it's resumed"), ("resume", "let the paused vacuum or distilling go on"), ("restart", "restart the vacuum or the distill watcher")):
        control = commands.add_parser(action, help=text)
        control.add_argument("part", choices=("vacuum", "distill"), help="the vacuum, or distill for the model that distills")
        if action != "restart":
            control.add_argument("--folder", metavar="NAME", help="with vacuum, only this folder of it (default: all of them)")
        control.add_argument("--client", metavar="NAME", help="with vacuum, only the one with this client, such as another device's (default: every one)")


def _read_only_options(commands: Any) -> None:
    read_only = commands.add_parser("read-only", help="keep anything from being added or changed, while questions still work")
    read_only.add_argument("switch", choices=("on", "off"), help="on returns once nothing is being written; it stays on, through restarts too, until you turn it off")


def _lint_options(commands: Any) -> None:
    lint = commands.add_parser("lint", help="check a space for stale claims, missing sources, duplicates, broken links, and old changes")
    lint.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    lint.add_argument("--worksheet", action="store_true", help="open a change for the findings that need judgment, for a distill run to resolve")


def _defrag_options(commands: Any) -> None:
    defrag = commands.add_parser("defrag", help="merge claims that say the same, and move scattered ones to their subject's page")
    defrag.add_argument("--space", default=DEFAULT_SPACE, help="the space (default: your default space)")
    defrag.add_argument("--dry-run", action="store_true", help="only show how fragmented the space is and what there is to look at")


def _schema_options(commands: Any) -> None:
    schema = commands.add_parser("schema", help="print one of knowr's JSON Schemas")
    schema.add_argument("name", choices=SCHEMAS, help="what it describes")


def _prompt_options(commands: Any) -> None:
    prompt = commands.add_parser("prompt", help="print what a model that distills or defrags is told to do")
    prompt.add_argument("name", choices=PROMPTS, help="distill, for turning sources into claims, or defrag")


def run_mcp(args: list[str]) -> int:
    """Replaces this process with the knowr-mcp server."""
    try:
        os.execvp("knowr-mcp", ["knowr-mcp", *args])
    except FileNotFoundError:
        print("knowr: 'knowr mcp' needs the knowr-mcp package, which isn't installed", file=sys.stderr)
        return 1


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    # Everything after "mcp" belongs to knowr-mcp.
    if argv[:1] == ["mcp"]:
        return run_mcp(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command is None:
        parser.print_help(sys.stderr)
        return 2
    if args.command == "serve":
        from knowr.serving import serve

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
        zone = client.get("timezone").get("timezone")
    except (Unreachable, ServiceError):
        return
    if isinstance(zone, str):
        adopt_timezone(zone)


def cmd_install(args: argparse.Namespace) -> int:
    """Prints the host's knowr script with its install command filled in."""
    script = (HOST_SCRIPTS / "knowr").read_text(encoding="utf-8")
    given = [part for name in ("data", "port", "agent-port", "image") if (value := getattr(args, name.replace("-", "_"))) for part in (f"--{name}", value)] + ["--command-only"] * args.command_only
    print(f"#!/bin/sh\n# Installs knowr. The last lines run what this sets.\nset -- {shlex.join(['install', *given])}\n\n{script.partition(chr(10))[2]}", end="")
    return 0


def cmd_connect(args: argparse.Namespace) -> int:
    from knowr.connect import ConnectError, snippet

    if args.apply or args.files:
        raise UsageError(f"{'--apply' if args.apply else '--files'} changes files on your computer, which the container can't see; run it with the knowr command that knowr install puts there")
    try:
        print(snippet(args.client, url=args.url, name=args.name, container=args.container, port=args.agent_port), end="")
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
    if args.archived:
        body["archived"] = True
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
    body = {"source": text, "media_type": media_type}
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
        source = _known_space(local, args.source)["name"]
        got = local.post("s", args.source, "claims", body={"ids": args.claims})
        if got["missing"]:
            raise UsageError(f"space {source} has no current claim {', '.join(got['missing'])}")
        text = "".join(f"- {claim['text']}\n" for claim in got["claims"])
    else:
        text = sys.stdin.read() if args.text == "-" else args.text
        if not text.strip():
            raise UsageError("there's no text to send")
        text = text if text.endswith("\n") else text + "\n"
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
    body = {"source": text, "channel": "share", "note": args.note or "shared", **({"confirm_personal_data": True} if hits else {})}
    print(json.dumps(target.post("s", args.to, "tell", body=body), indent=2))
    return 0


def _table(rows: list[tuple[str, ...]]) -> None:
    widths = [max(len(row[column]) for row in rows) for column in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def _new_password(name: str | None = None) -> str:
    from getpass import getpass

    if not sys.stdin.isatty():
        raise UsageError("choosing a password needs a terminal")
    password = getpass(f"New password for {name}: " if name else "New password: ")
    if getpass("Confirm new password: ") != password:
        raise UsageError("passwords don't match")
    return password


def _web_ui() -> str:
    port = os.environ.get("KNOWR_UI_PORT")
    if not port:
        raise UsageError("the web UI is off; set KNOWR_UI_PORT and publish that port on loopback to turn it on")
    return f"http://127.0.0.1:{port}/"


def cmd_setup(args: argparse.Namespace) -> int:
    from knowr import setup
    from knowr.instance import Instance
    from knowr.users import Users

    instance = Instance.from_env()
    if not instance.users_file.is_file():
        raise UsageError("there's no knowr data here; run this in knowr's container, once it has started")
    if Users(instance.users_file).ready() and not args.reset:
        raise UsageError("knowr has an owner already; sign in with knowr login, or use --reset if the password is lost")
    address = _web_ui()
    print(f"{address}#setup={setup.create(instance.setup_file)}\n\nOpen it within an hour to choose your username and password. It works once.")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    from getpass import getpass

    if args.printed:
        name, password = (sys.stdin.readline().rstrip("\n") for _ in range(2))
    elif sys.stdin.isatty():
        name, password = input("Username: ").strip(), getpass("Password: ")
    else:
        raise UsageError("signing in needs a terminal, or --print")
    client = Client()
    client.key = None
    found = client.post("sign-in", body={"name": name, "password": password, "kind": "terminal"})
    if args.printed:
        print(found["key"])
        print(f"Signed in as {found['user']['name']}, for {_lasting(found['lasts'])}.", file=sys.stderr)
        return 0
    path = sign_in_file()
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.unlink(missing_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as handle:
            handle.write(found["key"] + "\n")
    except OSError as error:
        raise UsageError(f"can't keep the sign-in in {path}: {error.strerror}") from None
    print(f"Signed in as {found['user']['name']}, for {_lasting(found['lasts'])}.")
    return 0


def _lasting(seconds: float) -> str:
    hours = round(seconds / 3600)
    return plural(hours, "hour") if hours < 48 else plural(round(hours / 24), "day")


def cmd_logout(args: argparse.Namespace) -> int:
    client = Client()
    if client.key:
        with contextlib.suppress(ServiceError):
            client.post("admin", "sign-out")
    sign_in_file().unlink(missing_ok=True)
    print("Signed out.")
    return 0


def cmd_password(args: argparse.Namespace) -> int:
    from getpass import getpass

    if not sys.stdin.isatty():
        raise UsageError("changing a password needs a terminal")
    now = getpass("Current password: ")
    Client().post("admin", "password", body={"password": now, "new": _new_password()})
    print("Your password is changed. You're signed out everywhere, so sign in again with knowr login.")
    return 0


def cmd_client(args: argparse.Namespace) -> int:
    if args.action == "generate":
        from knowr.clients import generate

        print(generate())
        return 0
    client = Client()
    if args.action == "add":
        named = args.spaces or ([] if args.every_space or CLIENT_TYPES[args.type].on_device else [DEFAULT_SPACE])
        if args.kept and (token := _kept(sys.stdin.read(200).strip(), named, client, args)):
            print(token)
            return 0
        from knowr.connect import short_name

        if not (args.name or args.agent):
            raise UsageError("give the client a name, or say which agent it is with --agent")
        device = short_name(args.device or "")
        name = args.name or (AGENTS[args.agent].calls_itself if args.agent in AGENTS else args.agent)
        body = {"name": name, "agent": args.agent, "device": device, "type": args.type, **_wanted(args, args.type), "expires": args.expires, "number": args.number, "user": args.user}
        added = client.post("admin", "clients", body={name: value for name, value in body.items() if value})
        print(added["token"])
        if added["note"]:
            print(f"knowr: {added['note']}", file=sys.stderr)
        print(f"knowr: added {added['client']['name']} ({added['client']['id']}){"; keep its token now, since knowr can't show it again" if sys.stdout.isatty() else ''}", file=sys.stderr)
    elif args.action == "set":
        if not (args.spaces or args.taken) and args.every_space is None:
            raise UsageError("say where: --space, --no-space, or --every-space")
        if args.allow and not (args.spaces or args.every_space):
            raise UsageError("--allow goes with --space or --every-space")
        held = next((one for one in client.get("admin", "clients")["clients"] if args.client in (one["id"], one["name"])), None)
        body = _wanted(args, held["type"] if held else "agent")
        body["spaces"] = body.get("spaces", {}) | dict.fromkeys(args.taken, [])
        body["reset"] = args.every_space is not None
        changed = client.post("admin", "clients", args.client, body=body)["client"]
        print(f"{changed['name']} can {_does(changed)}.")
    elif args.action == "regenerate":
        regenerated = client.post("admin", "clients", args.client, "token")
        print(regenerated["token"])
        print(f"knowr: {regenerated['client']['name']} has a new token, and its old one doesn't work any more", file=sys.stderr)
    elif args.action == "remove":
        removed = client.delete("admin", "clients", args.client)["client"]
        print(f"Removed {removed['name']}. Its token doesn't work any more.")
        if removed["type"] == "vacuum":
            print("What it sent stays, and a vacuum you add for the same device goes on from there. To only change a token, use knowr client regenerate.")
    else:
        found = client.get("admin", "clients")["clients"]
        if not found:
            print("No clients.")
            return 0
        rows = [("ID", "NAME", "TYPE", "USER", "DEVICE", "PERMISSIONS", "LAST USED")]
        _table(rows + [(c["id"], c["name"], c["type"], c["user"] or "-", c["device"] or "-", _does(c), f"{c['last_used'] or 'never'}{' (expired)' if c['expired'] else ''}") for c in found])
    return 0


def cmd_device(args: argparse.Namespace) -> int:
    client = Client()
    if args.action == "rename":
        renamed = client.post("admin", "devices", args.device, body={"name": args.name})
        print(f"{renamed['before']} is now named {renamed['device']['name']}.")
    elif args.action == "approve":
        return _approve_device(client, args)
    elif args.action == "set":
        if args.allow and not args.spaces:
            raise UsageError("--allow goes with --space")
        body: dict[str, Any] = {"spaces": dict.fromkeys(args.spaces, args.allow) | dict.fromkeys(args.taken, [])} if args.spaces or args.taken else {}
        if args.public or args.private:
            body["public_folders"] = _public_folders(client, args)
        if not body:
            raise UsageError("say what to change: --space, --no-space, --public-folder, or --no-public-folder")
        changed = client.post("admin", "devices", args.device, body=body)["device"]
        print(f"{changed['name']} can {_can(changed)}." + (f" Its public folders: {', '.join(changed['public_folders'])}." if changed["public_folders"] else ""))
    elif args.action == "remove":
        removed = client.delete("admin", "devices", args.device)
        gone = f" and its clients: {', '.join(removed['clients'])}. Their tokens don't work any more" if removed["clients"] else ""
        print(f"Removed {removed['device']['name']}{gone}. What was sent from it stays.")
    else:
        found = client.get("admin", "devices")["devices"]
        _table([("ID", "NAME", "USER", *map(str.upper, IN_SPACE), "CLIENTS", "PUBLIC FOLDERS"), *((device["id"], device["name"], device["user"], *(_with(permission, device) for permission in IN_SPACE), ", ".join(device["clients"]) or "-", ", ".join(device["public_folders"]) or "-") for device in found)])
    return 0


def _wanted(args: argparse.Namespace, type: str) -> dict:
    """The permissions that a command gives a client of this type in each space it names, and in every space."""
    given = args.allow or list(CLIENT_TYPES[type].given)
    if args.allow and not (args.spaces or args.every_space or args.action == "set"):
        return {"every_space": given} if CLIENT_TYPES[type].on_device else {"spaces": {DEFAULT_SPACE: given}}
    return ({"spaces": dict.fromkeys(args.spaces, given)} if args.spaces else {}) | ({"every_space": given if args.every_space else []} if args.every_space is not None else {})


def _does(client: dict) -> str:
    """What a client can do in which spaces."""
    by: dict[tuple[str, ...], list[str]] = {}
    for space, permissions in client["spaces"].items():
        by.setdefault(tuple(permissions), []).append(space)
    if client["every_space"]:
        by.setdefault(tuple(client["every_space"]), []).append(f"every {'other ' if client['spaces'] else ''}space")
    return "; ".join(f"{', '.join(permissions) or 'nothing'} in {', '.join(spaces)}" for permissions, spaces in sorted(by.items(), key=lambda one: not one[0])) or "nothing"


def _approve_device(client: Client, args: argparse.Namespace) -> int:
    if not args.yes and not sys.stdin.isatty():
        raise UsageError("approving a device needs a terminal, or --yes")
    named = {"name": args.name} if args.name else {}
    found = client.post("admin", "requests", body={"code": args.code, **named})
    if found["taken"]:
        raise UsageError(f"{found['taken']}; add --name and one")
    wanted = [one["label"] for one in found["clients"]]
    itself = f" that calls itself {found['calls_itself']}" if found["name"] != found["calls_itself"] else ""
    print(f"{found['name']}, {'a device you have already' if found['device'] else 'a new device'}{itself}, asks to connect {_joined(wanted)}.")
    print(f"It can {_can(found)}.")
    for one in found["clients"]:
        print(f"{one['label']}: {', '.join(one['permissions'])}" + (f". It's {one['replaces']}, which gets a new token. The old one stops working." if one["replaces"] else f". It could be {_joined(one['several'])}, so it's added as another client, and those stay as they are." if one["several"] else ""))
    if not args.yes:
        print("Approve it only if you started this, and the device setup code is on that device's screen now.")
        if input("Approve it? [y/N] ").strip().lower() not in ("y", "yes"):
            client.post("admin", "requests", "refuse", body={"code": args.code})
            print("Refused.")
            return 1
    approved = client.post("admin", "requests", "approve", body={"code": args.code, "device": found["device"], **named})
    print(f"Approved. {approved['name']} connects by itself in a few seconds.")
    if approved["note"]:
        print(f"{approved['note']}.")
    return 0


def _joined(names: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))


def _can(device: dict) -> str:
    """What a device can do in which spaces, its own first, as far as its user's roles let it."""
    by: dict[tuple[str, ...], list[str]] = {IN_SPACE: [device["space"]] if device["space"] else []}
    for space, permissions in _applying(device).items():
        by.setdefault(tuple(permissions), []).append(space)
    return "; ".join(f"{', '.join(permissions)} in {', '.join(spaces)}" for permissions, spaces in by.items() if spaces)


def _applying(device: dict) -> dict[str, list[str]]:
    """A device's permissions in each space but its own, without those that its user's role there doesn't have."""
    allowed = device.get("can_have", device["spaces"])
    applying = {space: [permission for permission in permissions if permission in allowed[space]] for space, permissions in device["spaces"].items() if space in allowed}
    return {space: permissions for space, permissions in applying.items() if permissions}


def _with(permission: str, device: dict) -> str:
    """The spaces where a device can do something, its own first."""
    return ", ".join([*filter(None, [device["space"]]), *(space for space, permissions in _applying(device).items() if permission in permissions)]) or "-"


def _public_folders(client: Client, args: argparse.Namespace) -> list[str]:
    """The public folders a device has after a command, from those it has now."""
    held = next((device["public_folders"] for device in client.get("admin", "devices")["devices"] if args.device in (device["id"], device["name"])), [])
    kept = {alike(folder): folder for folder in held}
    for folder in args.private:
        if kept.pop(alike(folder.rstrip("/")), None) is None:
            raise UsageError(f"{args.device} has no public folder {folder}")
    return [*kept.values(), *args.public]


def _kept(token: str, spaces: list[str], client: Client, args: argparse.Namespace) -> str | None:
    """The token, if it still works, with what its client can do left as it is. Raises if the client can't use one of
    these spaces, and says so if it was to have every space and doesn't get new ones."""
    held = Client()
    held.key = token
    try:
        listed = held.get("spaces") if token else None
    except ServiceError:
        listed = None
    if listed is None or listed["client"] is None:
        return None
    id = listed["client"]["id"]
    called = f"{args.name or args.agent or 'the client'} ({id})"
    for space in spaces:
        try:
            _known_space(held, _space_id(client, space))
        except UsageError:
            raise UsageError(f"{called} can't use {space}, so nothing changed. To let it: knowr client set {id} --space {space}") from None
    if args.every_space and not listed["client"]["every_space"]:
        print(f"knowr: {called} works only in {', '.join(space['name'] for space in listed['spaces']) or 'no space'}. To give it every space: knowr client set {id} --every-space", file=sys.stderr)
    return token


def _space_id(client: Client, space: str) -> str:
    """The ID of a space for whoever is signed in, or the space as given when nobody is, or if it's a device's or user's own."""
    from knowr.instance import RESERVED

    try:
        return space if space in RESERVED else _known_space(client, space)["id"]
    except ServiceError:
        return space


def _known_space(client: Client, which: str) -> dict:
    """A space by its name or ID, or the default one, with its ID, name, and description."""
    found = client.get("spaces")
    if which in found["own"] and found["own"][which] is None:
        raise UsageError(f"there's no space of this {which}'s own")
    which = found["default_space"] if which == DEFAULT_SPACE else found["own"].get(which, which)
    if which is None:
        raise UsageError(f"name a space: {', '.join(space['name'] for space in found['spaces']) or 'there are none you can use'}")
    for space in found["spaces"]:
        if which in (space["id"], space["name"]):
            return space
    raise UsageError(f"there's no space named {which!r}")


def cmd_user(args: argparse.Namespace) -> int:
    client = Client()
    if args.action == "list":
        found = client.get("admin", "users")["users"]
        rows = [("NAME", "ID", "ADMIN", "ROLES", "PRIORITY", "CAN SIGN IN")]
        _table(rows + [(p["name"], p["id"], "yes" if p["admin"] else "-", ",".join(f"{space}={role}" for space, role in p["spaces"].items()) or "-", str(p["priority"]), "yes" if p["can_sign_in"] else "-") for p in found])
        return 0
    if args.action == "remove":
        gone = client.delete("admin", "users", args.name)
        print(f"Removed {gone['user']['name']}" + (f", with {', '.join(gone['clients'])}." if gone["clients"] else "."))
        return 0
    body: dict[str, Any] = {} if args.role is None else {"spaces": dict(_role(text) for text in args.role)}
    body |= {name: value for name, value in (("priority", args.priority), ("admin", args.admin)) if value is not None}
    if args.action == "add" or args.password:
        body["password"] = _new_password(args.name)
    if args.action == "add":
        print(f"Added {client.post('admin', 'users', body={**body, 'name': args.name})['user']['name']}.")
    elif not body:
        raise UsageError("say what to change, such as --role or --priority")
    else:
        print(f"Changed {client.post('admin', 'users', args.name, body=body)['user']['name']}.")
    return 0


def _role(text: str) -> tuple[str, str]:
    space, equals, role = text.partition("=")
    if not (space and equals and role):
        raise UsageError("a role is written SPACE=ROLE, such as team=reviewer")
    return space, role


def cmd_space(args: argparse.Namespace) -> int:
    if args.action == "create":
        body = {"name": args.name, "team": args.team, "user": args.user, "devices": args.devices, **({"description": args.description} if args.description else {})}
        created = Client().post("admin", "spaces", body=body)
        print(f"Created {'team ' if created['team'] else ''}space {created['name']}: {created['description']}")
        if created["note"]:
            print(f"{created['note']}.")
        print(f"All of your devices can ask it, and only knowr's own can tell it. To let another: knowr device set DEVICE --space {created['name']} --allow ask --allow tell" if args.user else f"{_joined(created['devices']) + ' can ask it and tell it' if created['devices'] else 'No device gets it yet'}. To give it to another: knowr device set DEVICE --space {created['name']}")
    elif args.action == "rename":
        renamed = Client().post("admin", "s", args.space, "rename", body={"name": args.name})
        print(f"Renamed space {renamed['before']} to {renamed['name']}. Its ID is still {renamed['id']}.")
    elif args.action == "default":
        if args.space is None:
            print(_known_space(Client(), DEFAULT_SPACE)["name"])
        else:
            print(f"Your default space is {Client().post('admin', 'default-space', body={'space': args.space})['name']}.")
    elif args.action == "id":
        print(_known_space(Client(), args.space)["id"])
    else:
        found = Client().get("admin", "spaces")
        rows = [("NAME", "ID", "KIND", "DEVICE", "DEFAULT", "DESCRIPTION")]
        _table(rows + [(space["name"], space["id"], space["kind"], space["device"] or "-", "yes" if space["name"] == found["default_space"] else "-", space["description"]) for space in found["spaces"]])
    return 0


def _with_queues(listed: dict) -> dict[str, str]:
    """The names of the spaces that have claims of their own, by ID: all but those with only pages that devices share."""
    return {space["id"]: space["name"] for space in listed["spaces"] if not space.get("pages_only")}


def cmd_index(args: argparse.Namespace) -> int:
    client = Client()
    names, failed = [args.space] if args.space else list(_with_queues(client.get("admin", "spaces")).values()), 0
    for name in names:
        try:
            client.post("admin", "s", name, "rebuild")
        except ServiceError as error:
            if args.space or error.status == 401:
                raise
            print(f"knowr: the index for space {name} can't be rebuilt: {error}", file=sys.stderr)
            failed = 1
        else:
            print(f"Rebuilt the index for space {name}.")
    return failed


def _listed_folders() -> dict:
    """vacuum.yaml from the data folder, for knowr-vacuum, which runs this in knowr's container."""
    from knowr.instance import Instance
    from knowr.settings import SettingsError, vacuum_text

    try:
        return vacuum_text(Instance.from_env())
    except SettingsError as error:
        raise UsageError(str(error)) from None


def _add_folder(args: argparse.Namespace) -> int:
    """Adds a preset to vacuum.yaml, or with --dry-run, says what that would collect, and where it's sent if the model that
    distills it isn't on this computer. One that's listed already stays as it is, and a dry run says nothing about it."""
    from knowr import choice, vacuum
    from knowr.files import FileError
    from knowr.instance import Instance

    if args.preset is None or args.folders or args.mounted or args.space or args.watch or args.mounts:
        raise UsageError("--add goes with a preset, and --host-path or --dry-run")
    try:
        folder = vacuum.preset_folder(args.preset, None, args.host_path)
        text = _listed_folders()["text"]
        listed = vacuum.parse_folders(text, name="vacuum.yaml") if text else vacuum.VacuumFile(None, [], None, None)
    except (vacuum.VacuumError, FileError) as error:
        raise UsageError(str(error)) from None
    there = next((one for one in listed.folders if one.preset == args.preset), None)
    if args.dry_run:
        if there is None:
            print("The vacuum can copy these files into knowr, and send them again when they change:")
            for rule in vacuum.load_preset(args.preset).rules:
                if rule.option is None:
                    print(f"  {folder.display}/{rule.glob}: {rule.about}")
            if sent := choice.sent_to(Instance.from_env(), listed.space):
                print("{} distills what they say, so it's sent to {}.".format(*sent))
        return 0
    if there is not None:
        if args.host_path is not None and there.display != folder.display:
            raise UsageError(f"the vacuum collects {there.name} from {there.display}; to change that, use Vacuum on the web UI's Configuration page")
        return 0
    client = Client()
    found = client.get("admin", "vacuum")
    added = {"name": args.preset, "preset": args.preset, **({"path": folder.display} if folder.display != vacuum.load_preset(args.preset).path else {})}
    client.post("admin", "vacuum", body={"folders": [*found["folders"], added], "version": found["version"]})
    print(f"The vacuum's list has {args.preset} now")
    return 0


def cmd_vacuum(args: argparse.Namespace) -> int:
    from knowr import vacuum, vacuum_watch
    from knowr.files import FileError
    from knowr.watching import stop_on_signals

    if args.add:
        return _add_folder(args)
    try:
        wanted, version = _wanted_folders(args)
        if args.mounts:
            _print_mounts(args, wanted)
            return 0
        if not args.watch and (args.interval is not None or args.settle is not None):
            raise UsageError("--interval and --settle go with --watch")
        interval = _seconds(args.interval, wanted.interval, vacuum.DEFAULT_INTERVAL)
        settle = _seconds(args.settle, wanted.settle, vacuum.DEFAULT_SETTLE)
        if interval <= 0:
            raise UsageError("the interval must be more than 0")
        folders = _mounted_folders(args, wanted)
        client = from_env()
    except OSError as error:
        raise UsageError(f"can't read {error.filename}: {error.strerror}") from None
    except (vacuum.VacuumError, FileError, ValueError) as error:
        raise UsageError(str(error)) from None
    space = args.space or wanted.space or DEFAULT_SPACE
    unmounted = [folder.name for folder in wanted.folders if folder not in folders]
    client.user_agent = user_agent("knowr-vacuum") if args.watch else user_agent("knowr-cli", "knowr-vacuum")
    _service_timezone(client)
    if args.watch:
        stop = stop_on_signals()
        with _reporter(client, "vacuum") as report:
            return vacuum_watch.watch(client, space, folders, sys.stdout, interval=interval, settle=settle, stop=stop, held=lambda: report.folders, unmounted=unmounted, about=version, **_controls(report, stop))
    if unmounted and not folders:
        raise UsageError(f"{', '.join(unmounted)} isn't mounted; run knowr vacuum on your computer, outside the container")
    for name in unmounted:
        print(f"Skipped {name}: it isn't mounted", file=sys.stderr)
    return vacuum.run(client, space, folders, sys.stdout, dry_run=args.dry_run)


def _wanted_folders(args: argparse.Namespace) -> tuple["VacuumFile", dict | None]:
    """What the preset, --folders, or else vacuum.yaml says to collect, and for vacuum.yaml, its version for the Health page."""
    from knowr import vacuum

    root = Path(args.root)
    if args.preset is not None:
        if args.folders is not None:
            raise UsageError("give a preset or --folders, not both")
        return vacuum.VacuumFile(None, [vacuum.preset_folder(args.preset, root / args.preset, args.host_path)], None, None), None
    if args.host_path is not None:
        raise UsageError("--host-path goes with a preset; a vacuum file gives each folder's path")
    if args.folders == "-":
        return vacuum.parse_folders(sys.stdin.read(), root), None
    if args.folders is not None:
        return vacuum.load_folders(Path(args.folders), root), None
    listed = _listed_folders() if args.mounts else from_env().get("vacuum")
    if listed["text"] is not None:
        return vacuum.parse_folders(listed["text"], root, "vacuum.yaml"), {"file": listed["version"]}
    if args.watch and args.mounted is not None:
        return vacuum.VacuumFile(None, [], None, None), {"file": listed["version"]}
    raise UsageError("no folders are listed; add one under Vacuum on the web UI's Configuration page, or name a preset")


def _print_mounts(args: argparse.Namespace, wanted: "VacuumFile") -> None:
    from knowr import vacuum

    if args.preset is None and args.folders is None:
        print(f"mounted\t{vacuum.mounted(wanted.folders)}")
    if args.preset is None:
        print(f"space\t{wanted.space or DEFAULT_SPACE}")
    print(vacuum.mounts(wanted.folders, env=args.preset is not None), end="")


def _mounted_folders(args: argparse.Namespace, wanted: "VacuumFile") -> list["Folder"]:
    """The folders that are mounted. A preset's has to be, and one in vacuum.yaml counts only as knowr-vacuum mounted it."""
    from knowr import vacuum

    there = [folder for folder in wanted.folders if folder.root.is_dir()]
    if args.preset is not None and not there:
        raise UsageError(f"nothing is mounted at {wanted.folders[0].root}")
    if args.preset is not None or args.folders is not None:
        return there
    made = set((args.mounted or "").split(","))
    return [folder for folder in there if vacuum.mounted([folder]) in made]


def _seconds(option: str | None, listed: float | None, default: float) -> float:
    """How long an option says, or else the vacuum file, or else the default."""
    from knowr.vacuum import duration

    if option is not None:
        return duration(option)
    return default if listed is None else listed


def cmd_hook(args: argparse.Namespace) -> int:
    """Prints the context for a hook, or nothing. It always exits 0, so the agent's prompt always goes through."""
    data = sys.stdin.buffer.read(hooks.MAX_SOURCE + 1)
    output = None
    if len(data) <= hooks.MAX_SOURCE:
        try:
            output = hooks.answer(args.agent, data.decode("utf-8"), from_env(), args.space, args.budget, args.min_terms, args.start_budget)
        except Exception as error:
            print(f"knowr hook: {error}", file=sys.stderr)
            if isinstance(error, ServiceError) and error.status == 401:
                output = hooks.refused(args.agent, data.decode("utf-8"), str(error))
    output = output or hooks.nothing(args.agent)
    if output:
        print(output)
    return 0


def cmd_schema(args: argparse.Namespace) -> int:
    from knowr.files import schema

    print(json.dumps(schema(args.name), indent=2))
    return 0


def cmd_prompt(args: argparse.Namespace) -> int:
    from knowr.files import prompt

    print(prompt(args.name), end="")
    return 0


def cmd_distill(args: argparse.Namespace) -> int:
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
        return _distill_with_model(args, client)
    if args.all:
        raise UsageError("--all needs --model")
    if args.worksheet is None:
        if args.ops is not None:
            raise UsageError("--ops needs --worksheet, the worksheet the operations answer")
        body = {"change": args.change} if args.change else {}
        print(json.dumps(client.post("s", args.space, "distill", body=body), indent=2, ensure_ascii=False))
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
    result = client.post("s", args.space, "distill", body=submission)
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 1 if result.get("status") == "invalid" else 0


def cmd_model(args: argparse.Namespace) -> int:
    if args.action == "use":
        if args.spaces and (args.search or args.name is None):
            raise UsageError("--space goes with a hosted model that distills: knowr model use NAME --space S")
        return _use_search_model(args.name) if args.search else _use_model(args.name, args.spaces)
    from knowr import searching
    from knowr.choice import chosen, spaces
    from knowr.instance import Instance
    from knowr.meaning import BUILT_IN
    from knowr.models import BUILT_IN as SHIPPED

    entries = _models()
    used, search = chosen(Instance.from_env()), searching.Search(Instance.from_env()).listing()
    entries.pop(SHIPPED, None)
    picked, names = spaces(Instance.from_env()), Instance.from_env().spaces()
    sent = "" if picked is None else f" {', '.join(names[space] for space in picked) or 'no space yet'}"

    def use(name: str) -> str:
        return f"distilling{sent}" if name == used else ("search" if search["enabled"] else "search (off)") if name == search["model"] else ""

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


def _use_model(name: str | None, spaces: list[str]) -> int:
    if name is None:
        from knowr.choice import chosen
        from knowr.instance import Instance

        print(_needed(chosen(Instance.from_env())))
        return 0
    used = Client().post("admin", "model", body={"model": name, **({"spaces": spaces} if spaces else {})})
    print(f"Distilling uses {used['name']}" + (f" ({used['model']})" if used["model"] != used["name"] else "") + ".")
    if used["spaces"]:
        print(f"It's sent what's in {', '.join(used['spaces'])}, and in no other space, new ones included.")
        if used["limit"] is None:
            print("It has no limit on requests a day; set daily_limit in models.yaml to give it one.")
    if used["before"] not in (None, name) and not used["note"]:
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
    """The model that distills, from the service."""
    return _needed(client.get("model")["model"])


def _needed(name: str | None) -> str:
    if name is None:
        raise UsageError("no model is chosen to distill; choose one with knowr model use NAME (knowr model list shows them)")
    return name


def _wait_for_choice(client: Client, stop: Any) -> str | None:
    """The model that distills, once the service answers; None if stop is set first."""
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
        raise UsageError(f"{name} is a search model, so it can't distill")
    return entry


def _watch(args: argparse.Namespace, client: Client) -> int:
    from knowr.choice import hosted, leaves, unusable
    from knowr.distill_watch import watch
    from knowr.health import Gauge
    from knowr.instance import Instance
    from knowr.models import FILE, SEARCH, WAITED, ModelError, check, memory
    from knowr.vacuum import VacuumError, duration
    from knowr.watching import stop_on_signals

    try:
        interval = duration(args.interval) if args.interval else 60.0
    except VacuumError as error:
        raise UsageError(str(error)) from None
    if interval <= 0:
        raise UsageError("--interval must be more than 0")
    keep = Path(args.keep_failed) if args.keep_failed is not None else None
    if keep is not None and not keep.is_dir():
        raise UsageError(f"--keep-failed needs a folder that exists: {keep}")
    client.user_agent = user_agent("knowr-distill")
    root = Instance.from_env().root
    path = root / FILE
    started = _signature(path)
    every = (lambda: _with_queues(client.get("spaces"))) if args.every_space else None
    stop = stop_on_signals()
    name = _wait_for_choice(client, stop)
    if name is None:
        return 0
    _service_timezone(client)
    entry = _entry(name)
    space = None if args.every_space else _known_space(client, args.space)
    locked = [key for key, other in _models().items() if other["adapter"] not in SEARCH and unusable(other, root)]

    def ready() -> str | None:
        try:
            check(name, entry)
        except ModelError as error:
            return str(error)
        return None

    def only() -> list[str]:
        found = client.get("model")
        return (found["spaces"] or []) if found["model"] == name else []

    gauge = Gauge(lambda: memory(entry)) if entry["adapter"] == "openai" and not leaves(entry) else None
    with _reporter(client, "distill", gauge, WAITED) as report:
        return watch(
            client, space and space["id"], name, entry, sys.stdout, interval=interval, space_name=space and space["name"], changed=lambda: _signature(path) != started, stop=stop, keep=keep, spaces=every, only=only if hosted(entry) else None, ready=ready, locked=locked,
            retry=report.take_retries, pace=lambda: None if args.interval else report.interval, **_controls(report, stop),
        )


def _reporter(client: Client, part: str, gauge: Callable[[], dict | None] | None = None, busy: Callable[[], float] | None = None) -> contextlib.AbstractContextManager:
    """What tells the service how a watcher is doing, and with a gauge and busy, what its model uses and how long it has
    worked."""
    from copy import copy

    from knowr.health import Reporter

    reporting = copy(client)
    reporting.timeout = 5
    return Reporter(lambda body: reporting.post("reports", body=body), part, busy=busy, **({"gauge": gauge} if gauge else {}))


def _controls(report: Any, stop: Any) -> dict:
    """What a watcher's loop takes from its reporter: where its state goes, and whether to wait or restart."""
    return {"report": report, "paused": report.hold, "restart": lambda: report.restart, "sleep": lambda seconds: report.wait(seconds, stop)}


def _signature(path: Path) -> tuple | None:
    """What tells a changed file: a file mounted on its own and replaced on the host keeps its old inode, unlinked."""
    try:
        status = path.stat()
    except FileNotFoundError:
        return None
    return status.st_ino, status.st_size, status.st_mtime_ns, status.st_nlink > 0


def _watch_mounts() -> int:
    """Prints the files the distill watcher needs from the data folder, one a line, for knowr-distill: models.yaml, and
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


def _distill_with_model(args: argparse.Namespace, client: Client) -> int:
    from knowr.answers import distill
    from knowr.choice import hosted
    from knowr.models import ModelError

    client.user_agent = user_agent("knowr-cli", "knowr-distill")
    entry = _entry(args.model)
    if hosted(entry):
        space, picked = _known_space(client, args.space), client.get("model")
        if picked["model"] != args.model or space["id"] not in (picked["spaces"] or ()):
            raise UsageError(f"{args.model} is a hosted model, and {space['name']} isn't one of the spaces picked for it, so nothing was sent. To pick the ones it's sent: knowr model use {args.model} --space {space['name']}, with --space once for each")
    found = client.get("s", args.space, "queue")
    queued = [item["change"] for item in found["changes"]]
    if args.change:
        chosen = [args.change]
    elif args.all:
        chosen = queued
    else:
        chosen = queued[:1]
    if not chosen:
        print(f"Nothing is queued in space {found['space']}.")
        return 0
    prompt = client.get("prompts", "distill")["text"]
    schema = client.get("schema", "operations")
    failed = 0
    for change in chosen:
        try:
            outcome = distill(client, args.space, args.model, entry, change, prompt, schema)
        except ModelError as error:
            print(f"{change}: still queued: {error}", flush=True)
            failed += 1
            if not args.all:
                break
            continue
        tries = f"{outcome.tries} {'try' if outcome.tries == 1 else 'tries'}"
        if outcome.status == "queued":
            failed += 1
            print(f"{change}: still queued after {tries} by {args.model}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
        else:
            count = f"{outcome.operations} {'operation' if outcome.operations == 1 else 'operations'}"
            print(f"{change}: {outcome.status} by {args.model} in {tries}, {count}, {outcome.seconds:.1f}s: {outcome.detail}", flush=True)
    return 1 if failed else 0


def cmd_review(args: argparse.Namespace) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UsageError("review needs an interactive terminal: run it with docker exec -it, or with the knowr command on your computer")
    client = Client()
    found = client.get("admin", "s", args.space, "changes")
    items = found["changes"]
    if not items:
        print(f"Nothing to review in space {found['space']}.")
        return 0
    counts = {"approved": 0, "rejected": 0, "sent back": 0, "skipped": 0}
    for number, item in enumerate(items, start=1):
        shown = client.get("admin", "s", args.space, "changes", item["change"])
        look = Look()
        print(render(shown, number, len(items), look))
        outcome = _decide(client, args.space, shown, look)
        if outcome == "quit":
            break
        counts[outcome] += 1
    print(", ".join(f"{count} {name}" for name, count in counts.items()) + ".")
    return 0


def _decide(client: Client, space: str, shown: dict, look: Look) -> str:
    change, waiting = shown["change"], shown["status"] == "waiting"
    path = ("admin", "s", space, "changes", change)
    choices = ["[a]pprove", "[r]eject"] + (["[d]istill again"] if waiting else ["[w]orksheet"]) + (["[f]ull source"] if folded(shown) else []) + ["[s]kip", "[q]uit"]
    while True:
        try:
            answer = input(", ".join(choices) + "? ").strip().lower()
        except EOFError:
            print()
            return "quit"
        try:
            if answer == "a":
                applied = client.post(*path, "approve", body={"head": shown["head"]})
                print(f"Approved {change}: main is now {applied['commit'][:12]}.")
                return "approved"
            if answer == "r":
                reason = input("Reason: ").strip()
                if not reason:
                    print("A rejection needs a reason.")
                    continue
                client.post(*path, "reject", body={"reason": reason, "head": shown["head"]})
                print(f"Rejected {change}.")
                return "rejected"
            if answer == "d" and waiting:
                client.post(*path, "redo", body={"head": shown["head"]})
                print(f"Sent {change} back to be distilled again.")
                return "sent back"
            if answer == "w" and not waiting:
                print(json.dumps(client.post("s", space, "distill", body={"change": change}), indent=2, ensure_ascii=False))
                continue
            if answer == "f" and folded(shown):
                print("\n".join(source_lines(shown, look, full=True)) + "\n")
                continue
            if answer == "s":
                return "skipped"
            if answer == "q":
                return "quit"
        except ServiceError as error:
            print(f"knowr: {error}")
            continue
        print("Type one of the letters in brackets.")


def cmd_ui(args: argparse.Namespace) -> int:
    print(_web_ui())
    return 0


def cmd_recent(args: argparse.Namespace) -> int:
    found = Client().get("admin", "s", args.space, "recent", query={"since": args.since})
    items = found["changes"]
    if not items:
        print(f"Nothing applied in space {found['space']} in the last {args.since}.")
        return 0
    look = Look()
    print(look.style(f"Applied in space {found['space']} in the last {args.since}, newest first", "bold"))
    for item in items:
        when = local_minute(item["when"])
        how = "" if item["decision"] == "auto" else f" ({item['decision']})"
        print()
        print(look.style(f"  {item['change']} · {when}{how}", "bold"))
        for source in item["sources"]:
            print("\n".join(look.wrap(source, "    ", "      ")))
        for text in item["kept"]:
            print("\n".join(look.wrap(f"Kept: {text}", "    ", "      ")))
        counts = item["counts"]
        print("\n".join(look.wrap(op_counts(counts), "    ", "    ", "dim")))
        flags = [note for note in item["notes"]]
        flags += [f"replaces {plural(counts['replace_claim'], 'claim')}"] if counts.get("replace_claim") else []
        flags += [f"removes {plural(counts['remove_claim'], 'claim')}"] if counts.get("remove_claim") else []
        for flag in flags:
            print("\n".join(look.wrap(flag, "    ! ", "      ", "yellow")))
        if item["undone"]:
            print("\n".join(look.wrap(f"Then {item['undone']['decision'].rstrip('.')}.", "    ", "    ", "yellow")))
    print()
    print(f"{plural(len(items), 'change')}. To see one: knowr show ID. To undo one: knowr undo ID --reason TEXT.")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    shown = Client().get("admin", "s", args.space, "changes", args.change)
    look = Look()
    print(render(shown, None, None, look, full=args.source, more="add --source to see them all"), end="")
    return 0


def cmd_undo(args: argparse.Namespace) -> int:
    body = {"reason": args.reason, "redo": args.redo}
    if (args.change is None) == (args.user is None):
        raise UsageError("give a change or --user")
    client = Client()
    if args.user is not None:
        found = client.get("admin", "s", args.space, "recent", query={"since": args.since})
        theirs = [item for item in found["changes"] if item["users"] == [args.user] and not item["undone"]]
        if not theirs:
            print(f"Nothing from {args.user} applied in space {found['space']} in the last {args.since}.")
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
        print(f"Its sources wait to be distilled again as change {result['again']}.")
    return 0


def cmd_archive(args: argparse.Namespace) -> int:
    back = args.command == "unarchive"
    result = Client().post("admin", "s", args.space, "archive", body={"target": args.target, "back": back})
    print(f"{'Brought back' if back else 'Archived'} {plural(result['claims'], 'claim')} on {', '.join(result['pages'])}. To undo it: knowr undo {result['change']} --reason TEXT.")
    return 0


def cmd_erase(args: argparse.Namespace) -> int:
    if not args.dry_run and not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise UsageError("erase needs an interactive terminal, since only a person can confirm it; --dry-run shows what would go")
    client = Client()
    found = client.get("admin", "s", args.space, "erase", query={"source": args.source})
    look = Look()

    def listed(title: str, items: list[str]) -> None:
        if items:
            print(look.style(title, "bold"))
            for item in items:
                print("\n".join(look.wrap(item, "  ", "    ")))

    listed("Sources to erase:", found["versions"])
    listed("Claims to erase:", [f"{claim['text']} ({claim['page']})" for claim in found["claims"]])
    if found["earlier"]:
        print(f"{plural(found['earlier'], 'claim')} from before, which no page has now, {'goes' if found['earlier'] == 1 else 'go'} too.")
    if found["pointed"]:
        print(f"{plural(found['pointed'], 'claim')} {'stays' if found['pointed'] == 1 else 'stay'}, since {found['kept']} still says the same.")
    listed("Sources to distill again, since a claim to erase came from them too:", found["again"])
    listed("Not erased, though they have some of the same lines:", [*found["others"], *found["pages"]])
    if found["pushed"]:
        print("This space was pushed to another git repository, which keeps its copy.")
    if found["debug_until"]:
        print(f"The debug log can quote it until {found['debug_until']}, when the last of it goes. Delete logs/debug in the data folder to be rid of it now.")
    print("Erasing can't be undone. It doesn't reach backups, copies of its folder, other spaces, or what a model's provider was sent.")
    if args.dry_run:
        print("Nothing changed.")
        return 0
    if input("Type erase to go on: ").strip().lower() != "erase":
        print("Nothing changed.")
        return 1
    client.post("admin", "s", args.space, "erase", body={"source": args.source, "key": found["key"]})
    print(f"Erased {plural(len(found['versions']), 'source')} and {plural(len(found['claims']), 'claim')}.")
    return 0


def cmd_recheck(args: argparse.Namespace) -> int:
    result = Client().post("admin", "s", args.space, "recheck", body={"dry_run": args.dry_run})
    items = result["changes"]
    if not items:
        print(f"No changes are waiting in space {result['space']}.")
        return 0
    look = Look()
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
        f"{plural(len(items), 'waiting change')} checked under the current approval rules: {applied} {verb}, "
        f"{len(changed) - applied} still waiting with new reasons, {len(items) - len(changed)} unchanged."
    )
    if args.dry_run and changed:
        print("Nothing changed. Run it without --dry-run to apply it.")
    return 0


def cmd_defrag(args: argparse.Namespace) -> int:
    path = ("admin", "s", args.space, "defrag")
    found = Client().get(*path) if args.dry_run else Client().post(*path)
    share = found["fragmentation"]
    kinds = (("gather", "page", "to gather by subject"), ("strays", "claim", "that may belong on another page"), ("similar", "group", "of similar claims"), ("organize", "big page", "to organize"))
    left = [f"{plural(found[key], noun)} {rest}" for key, noun, rest in kinds if found[key]]
    print("To look at: " + (", ".join(left) or "nothing"))
    print("Fragmentation: " + ("not known yet" if share is None else f"{share:.0%}") + f" of {plural(found['claims'], 'claim')}, on {plural(found['pages'], 'page')}")
    done = f"{plural(found['gathered'], 'page')} gathered, {plural(found['merged'], 'claim')} merged"
    print(f"So far: {done}, and {plural(found['subpages'], 'subpage')} now")
    if not args.dry_run:
        if found["started"]:
            print(f"Opened {plural(found['started'], 'change')}. A distill run works through them: knowr distill --model NAME --all, or the distill watcher.")
        elif found["open"]:
            print(f"{plural(found['open'], 'change')} from an earlier run {'is' if found['open'] == 1 else 'are'} still open, so none were added.")
    return 0


def cmd_link(args: argparse.Namespace) -> int:
    client = Client()
    if args.ca_file or args.token_file:
        raise UsageError(f"{'--ca-file' if args.ca_file else '--token-file'} names a file on your computer, which the container can't see; run it with the knowr command that knowr install puts there")
    if args.remove:
        if not args.url or args.rules:
            raise UsageError("--remove goes with only the URL of a link")
        found = next((link for link in client.get("admin", "links")["links"] if args.url.rstrip("/") in (link["id"], link["url"])), None)
        if found is None:
            raise UsageError(f"there's no link to {args.url}")
        removed = client.delete("admin", "links", found["id"])
        print(f"Removed the link to {removed['url']}, with its token and copies.")
        if not removed["ended"]:
            print("That knowr didn't answer, or couldn't end the token, so it may still work there. On its computer, find the client of type link for this device with knowr client list, and end it with knowr client remove NAME.")
    elif args.url:
        if sys.stdin.isatty():
            raise UsageError("give the token on standard input, with a certificate authority after it if it needs one; the knowr command that knowr install puts on your computer gets one with a device setup code")
        token, _, certificate = sys.stdin.read().partition("\n")
        body = {"url": args.url, "rules": args.rules, **({"certificate": certificate} if certificate.strip() else {})}
        if not token.strip():
            client.post("admin", "links", body={**body, "check": True})
            return 0
        made = client.post("admin", "links", body={**body, "token": token})["link"]
        names = ", ".join(copy["name"] for copy in made["copies"])
        print(f"Linked to {made['url']}." + (f" Copied {names}." if names else ""))
        offers = [offer for offer in client.get("admin", "sharing")["offers"] if not offer["declined"]]
        for offer in offers:
            print(f"It offers {offer['name']}. To get it: knowr sharing accept {shlex.quote(offer['name'])}")
        if not (names or offers):
            print("It gives no space to copy yet.")
        if made["problem"] or made["away"]:
            print(f"knowr: {made['problem'] or made['away']}", file=sys.stderr)
    elif args.rules:
        raise UsageError("--rules goes with a URL")
    else:
        links = client.get("admin", "links")["links"]
        if not links:
            print("No links. knowr link URL gets copies of what knowr on another device gives this one.")
            return 0
        _table([("ID", "URL", "COPIES", "RULES", "LAST ANSWERED"), *((link["id"], link["url"], ", ".join(copy["name"] for copy in link["copies"]) or "-", "yes" if link["rules"] else "no", link["answered"] or "never") for link in links)])
        for link in links:
            if link["problem"] or link["away"]:
                print(f"{link['url']}: {link['problem'] or link['away']}")
    return 0


def cmd_sharing(args: argparse.Namespace) -> int:
    client = Client()
    if args.action is None:
        return _show_sharing(client.get("admin", "sharing"))
    if args.action == "set" and not args.space:
        if args.device or args.mode == "default":
            raise UsageError(f"{'--device' if args.device else 'default'} goes with --space")
        file = client.get("admin", "s", DEFAULT_SPACE, "settings")["files"]["instance"]
        _confirmed(client, args.yes, "admin", "s", DEFAULT_SPACE, "settings", body={"settings": {"instance.sharing.mode": args.mode}, "versions": {"instance": file["version"]}})
        print(f"Where you set nothing else, sharing is {_mode_name(args.mode)}.")
        return 0
    if args.action == "create":
        return _create_shared(client, args)
    if args.action in ("accept", "decline"):
        return _answer_offer(client, args)
    if args.action == "delete":
        _sure(args.yes, f"Every device loses {args.space}. The pages in it stay where they came from.")
        print(f"Deleted {client.delete('admin', 'sharing', 'spaces', args.space)['name']}.")
        return 0
    body: dict[str, Any] = {"space": args.space, **({"device": args.device} if args.device else {})}
    if args.action == "add":
        share, keep = _to_share(client, args, args.space, args.device)
        found = client.post("admin", "sharing", body={**body, "add": args.pages, "share": share, "keep": keep})
        print(f"{found['device']} shares {_joined(args.pages)} with {found['space']}." + _later(found))
    elif args.action == "remove":
        found = client.post("admin", "sharing", body={**body, "take": args.pages})
        print(f"{found['device']} no longer shares {_joined(args.pages)} with {found['space']}.{_unheard(found)}")
    elif args.action == "set":
        found = _confirmed(client, args.yes, "admin", "sharing", body={**body, "mode": None if args.mode == "default" else args.mode})
        print(f"{found['device']} shares with {found['space']}: {_mode_name(found['mode'])}." + (f" Nothing goes there now, since {found['not_shared']}." if found["not_shared"] else f" Waiting for you: {len(found['waiting'])}." if found["waiting"] else ""))
    elif args.action == "keep":
        found = client.post("admin", "sharing", body={**body, "keep": args.claims})
        print(f"Kept {_joined(args.claims)} back from {found['space']}.{_unheard(found)}")
    else:
        return _approve_sharing(client, args, body)
    return 0


def _unheard(sharing: dict) -> str:
    """What to know when a space still has what a device just took out, or something else that isn't right."""
    why = sharing["problem"]
    if sharing["still_there"]:
        return f" It still has that, since {why}." if why else " The knowr that keeps it hasn't heard of that yet, so it still has it. It's told again every minute."
    return f" The rest of what {sharing['device']} shares there may be out of date: {why}." if why else ""


def _later(sharing: dict) -> str:
    return {"automatic": " What it learns about them later goes there too.", "ask_first": " What it learns about them later waits for you.", "off": " What it learns about them later stays."}[sharing["mode"]]


def _to_share(client: Client, args: argparse.Namespace, space: str | None, device: str | None) -> tuple[dict[str, str], list[str]]:
    """The claims to share on the pages that a command names, once the person has seen what goes, and those kept back,
    now or before."""
    asked = [("page", page) for page in args.pages] + ([("space", space)] if space else []) + ([("device", device)] if device else [])
    found = client.get("admin", "sharing", "preview", query=asked)
    claims = {claim["claim"]: claim for page in found["pages"] for claim in page["claims"]}
    if missing := [claim for claim in args.keep if claim not in claims]:
        raise UsageError(f"{_joined(missing)} {'is' if len(missing) == 1 else 'are'} on none of those pages")
    keep = [claim for claim, shown in claims.items() if claim in args.keep or shown["kept_back"]]
    if not args.yes:
        for page in found["pages"]:
            print(f"{page['title']} ({page['path']})")
            for claim in page["claims"]:
                print(f"  {claim['claim']}  {'Kept back: ' if claim['claim'] in keep else ''}{claim['text']}")
        if left := [plural(found[name], words) for name, words in (("rules", "standing rule"), ("secret", "claim that looks like it holds a secret")) if found[name]]:
            print(f"Left out: {_joined(left)}.")
    _sure(args.yes, f"This is what {space or args.name} gets from {found['device']}. Nothing else goes there now.")
    return {claim: shown["sha256"] for claim, shown in claims.items() if claim not in keep}, keep


def _create_shared(client: Client, args: argparse.Namespace) -> int:
    if args.keep and not args.pages:
        raise UsageError("--keep goes with --page")
    share, keep = _to_share(client, args, None, None) if args.pages else ({}, [])
    given = ["ask"] if args.read_only else ["ask", "tell"]
    made = client.post("admin", "sharing", "spaces", body={"name": args.name, "devices": dict.fromkeys(args.devices, given), **({"description": args.description} if args.description else {})})
    print(f"Made the shared space {made['name']}.")
    if args.pages:
        found = client.post("admin", "sharing", body={"space": made["id"], "add": args.pages, "share": share, "keep": keep})
        print(f"{found['device']} shares {_joined(args.pages)} there." + _later(found))
    else:
        print(f"Nothing is in it yet. To share a page: knowr sharing add {shlex.quote(made['name'])} PAGE")
    if args.devices:
        space = next(space for space in client.get("admin", "sharing")["spaces"] if space["id"] == made["id"])
        waiting = [device["name"] for device in space["devices"] if device["answer"] == "offered"]
        if waiting:
            print(f"{_joined(waiting)} gets nothing until you accept it there, on the Shared page, or with: knowr sharing accept {shlex.quote(made['name'])}")
    return 0


def _answer_offer(client: Client, args: argparse.Namespace) -> int:
    accept, which = args.action == "accept", args.space
    if accept:
        offers = client.get("admin", "sharing")["offers"]
        found = [one for one in offers if args.space == one["id"]] or [one for one in offers if args.space.casefold() == one["name"].casefold()]
        if not found:
            raise UsageError(f"no linked knowr offers a space named {args.space}")
        if len(found) > 1:
            raise UsageError(f"more than one linked knowr offers {args.space}; use its ID: {', '.join(one['id'] for one in found)}")
        [offer] = found
        which = offer["id"]
        shares = offer["kind"] == "shared" and "tell" in offer["permissions"]
        _sure(args.yes, f"{offer['kept_on'] or 'Another device'} offers {offer['name']}: {offer['description']} It has {plural(offer['pages'], 'page')} and {plural(offer['claims'], 'claim')}. This device keeps a copy that its agents can ask{', and can share pages there once you pick them' if shares else ''}.")
    answered = client.post("admin", "sharing", "answer", body={"space": which, "accept": accept})
    print(f"Accepted {answered['space']}. This device gets it now, and keeps it up to date." if accept else f"This device no longer gets {answered['space']}, and shares nothing with it.")
    if not answered["heard"]:
        print("The knowr that keeps it didn't answer, so it hears of this once it does.")
    return 0


def _approve_sharing(client: Client, args: argparse.Namespace, body: dict) -> int:
    found = [one for one in client.get("admin", "sharing")["sharing"] if args.space == one["space_id"] or args.space.casefold() == one["space"].casefold()]
    found = [one for one in found if (args.device in (one["device"], one["device_id"]) if args.device else one["here"])]
    if not found:
        raise UsageError(f"{args.device or 'this device'} gets no shared space named {args.space}")
    there = {claim["claim"]: claim["sha256"] for claim in found[0]["waiting"] + (found[0]["kept_back"] if args.claims else [])}
    if missing := [claim for claim in args.claims if claim not in there]:
        raise UsageError(f"{_joined(missing)} {'is' if len(missing) == 1 else 'are'} neither waiting nor kept back")
    if not there:
        print("Nothing waits for you.")
        return 0
    client.post("admin", "sharing", body={**body, "share": {claim: there[claim] for claim in args.claims or there}})
    print(f"Shared {plural(len(args.claims or there), 'claim')} with {found[0]['space']}.")
    return 0


def _show_sharing(found: dict) -> int:
    for offer in found["offers"]:
        if not offer["declined"]:
            print(f"{offer['kept_on'] or 'A linked knowr'} offers {offer['name']}: {plural(offer['pages'], 'page')}, {plural(offer['claims'], 'claim')}. To get it: knowr sharing accept {shlex.quote(offer['name'])}\n")
    for space in found["coming"]:
        print(f"Accepted {space['name']} over the link to {space['url']}, and it has no copy yet. To leave it: knowr sharing decline {shlex.quote(space['name'])}\n")
    shared = [space for space in found["spaces"] if space["kind"] == "shared"]
    if not shared:
        print("You have no shared spaces. knowr sharing create NAME --page PAGE --with DEVICE makes one.")
        _show_declined(found["offers"])
        return 0
    _table([("SPACE", "KEPT ON", "PAGES", "CLAIMS", "DEVICES"), *((space["name"], space["kept_on"] or "this device", str(len(space["pages"])), str(space["claims"]), ", ".join(_gets(device) for device in space["devices"]) or "-") for space in shared)])
    for one in found["sharing"]:
        if one["pages"] or one["waiting"] or one["problem"]:
            print(f"\n{one['device']} shares with {one['space']} ({_mode_name(one['mode'])}{'' if one['set'] else ', the default'}):")
        for page in one["pages"]:
            print(f"  {page['path']}" + (f": no longer there; what was on it is on {_joined([to['path'] for to in page['went']])}" if page["went"] else ": no longer there" if page["gone"] else ""))
        if one["problem"] or one["pages"] and one["not_shared"]:
            print(f"  Nothing goes there now: {one['problem'] or one['not_shared']}.")
        for words, claims in (("Waiting for you", one["waiting"]), ("Kept back", one["kept_back"])):
            if claims:
                print(f"  {words}:")
            for claim in claims:
                print(f"    {claim['claim']}  {claim['text']}" + "".join(f"\n             Shared before{'' if before['at'] == claim['at'] else f' ({_placed(before)})'}: {before['text']}" for before in claim.get("before", ())))
    for one in found["sharing"]:
        if one["lost"] and not one["not_shared"]:
            again = shlex.join(["knowr", "sharing", "add", one["space"], *(page["path"] for page in one["lost"]), *([] if one["here"] else ["--device", one["device"]])])
            print(f"\nThese pages of {one['device']}'s aren't shared in {one['space']} now, since what it may do there changed, or it was restored from a backup. To share them again: {again}\nTo leave one out: knowr sharing remove SPACE PAGE")
    if any(one["waiting"] for one in found["sharing"]):
        print("\nTo share what waits: knowr sharing approve SPACE [CLAIM...]. To keep one back: knowr sharing keep SPACE CLAIM.")
    _show_declined(found["offers"])
    return 0


def _placed(claim: dict) -> str:
    """The page and headings that a claim is under in a shared space."""
    return " > ".join((claim["at"]["title"], *claim["at"]["section"])) + f", {claim['at']['page']}"


def _show_declined(offers: list[dict]) -> None:
    for offer in offers:
        if offer["declined"]:
            print(f"\nDeclined: {offer['name']}, kept on {offer['kept_on'] or 'a linked knowr'}. To get it after all: knowr sharing accept {shlex.quote(offer['name'])}")


def _gets(device: dict) -> str:
    """A device that gets a shared space, and what's to know about how."""
    notes = [*(["read only"] if "tell" not in device["permissions"] else []), *({"offered": ["not accepted yet"], "declined": ["declined"]}.get(device["answer"], []))]
    return device["name"] + (f" ({', '.join(notes)})" if notes else "")


def _sure(yes: bool, words: str) -> None:
    """Goes on once the person says yes to this."""
    if yes:
        return
    print(words)
    if not sys.stdin.isatty():
        raise UsageError("this needs a terminal, or --yes")
    if input("Go on? [y/N] ").strip().lower() not in ("y", "yes"):
        raise UsageError("nothing changed")


def _mode_name(mode: str) -> str:
    return {"automatic": "Automatic", "ask_first": "Ask first", "off": "Off"}[mode]


def _confirmed(client: Client, yes: bool, *parts: str, body: dict) -> Any:
    """Sends a change, and once more if it needs a yes that the person then gives."""
    try:
        return client.post(*parts, body={**body, **({"confirm": True} if yes else {})})
    except ServiceError as error:
        if not error.body.get("confirm"):
            raise
        for line in error.body["confirm"]:
            print(line)
    if not sys.stdin.isatty():
        raise UsageError("this needs a terminal, or --yes")
    if input("Go on? [y/N] ").strip().lower() not in ("y", "yes"):
        raise UsageError("nothing changed")
    return client.post(*parts, body={**body, "confirm": True})


def cmd_lint(args: argparse.Namespace) -> int:
    if args.worksheet:
        receipts = Client().post("admin", "s", args.space, "lint", "worksheets")["changes"]
        for receipt in receipts:
            print(f"{receipt['change']}: {receipt['source']} ({receipt['status']})")
        if receipts:
            print(f"Opened {len(receipts)} change{'' if len(receipts) == 1 else 's'}. A distill run resolves them: knowr distill --model NAME --all, or the distill watcher.")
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
    name = Client().post("admin", "health", args.command, body={"part": args.part, **({"folder": folder} if folder is not None else {}), **({"client": args.client} if args.client else {})})["name"]
    done = {"pause": "Paused {}. A change or a file already being worked on finishes first.", "resume": "Resumed {}.", "restart": "Told {} to restart. A change already being worked on finishes first."}
    print(done[args.command].format(name))
    return 0


def cmd_read_only(args: argparse.Namespace) -> int:
    on = Client().post("admin", "read-only", body={"on": args.switch == "on"})["read_only"]
    print("knowr is in read-only mode. Questions work, but nothing can be added or changed until you run knowr read-only off." if on else "Read-only mode is off.")
    return 0


COMMANDS = {
    "ask": cmd_ask,
    "install": cmd_install,
    "connect": cmd_connect,
    "tell": cmd_tell,
    "share": cmd_share,
    "setup": cmd_setup,
    "login": cmd_login,
    "logout": cmd_logout,
    "password": cmd_password,
    "client": cmd_client,
    "device": cmd_device,
    "link": cmd_link,
    "sharing": cmd_sharing,
    "user": cmd_user,
    "space": cmd_space,
    "index": cmd_index,
    "vacuum": cmd_vacuum,
    "hook": cmd_hook,
    "schema": cmd_schema,
    "prompt": cmd_prompt,
    "distill": cmd_distill,
    "review": cmd_review,
    "ui": cmd_ui,
    "recent": cmd_recent,
    "show": cmd_show,
    "undo": cmd_undo,
    "archive": cmd_archive,
    "unarchive": cmd_archive,
    "erase": cmd_erase,
    "recheck": cmd_recheck,
    "pause": cmd_control,
    "resume": cmd_control,
    "restart": cmd_control,
    "read-only": cmd_read_only,
    "model": cmd_model,
    "lint": cmd_lint,
    "defrag": cmd_defrag,
}
