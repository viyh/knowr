"""What knowr serves: the instance, its users and clients, and one index per space, shared by the local socket and the port."""

import contextlib
import logging
import os
import threading
from collections.abc import Collection, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from knowr import __version__, access, changes, choice, connect, defrag, distill, erase, files, follow, intake, review, searching, settings, settle, vacuum
from knowr.activity import Activity
from knowr.ask import Answer, answer, summary
from knowr.callers import Caller, Callers
from knowr.clients import Client, ClientError, Clients
from knowr.devices import Device, DeviceError, Devices
from knowr.git import GitError
from knowr.health import Health, load_paused
from knowr.index import Index
from knowr.instance import Instance, Space, SpaceError, configured_timezone, seconds
from knowr.passwords import Checker
from knowr.permissions import ASK, CLIENT_TYPES, DISTILL, TELL, VIEW
from knowr.secrets import ScanError, scanner
from knowr.sign_ins import SignIns
from knowr.users import User, Users
from knowr.worksheets import Worksheets

log = logging.getLogger("knowr.service")
DEFAULT_PATH_SPACE = "_"
CLOSE_TERMS = 2
"""The min_terms that a search's query must find something with, for what it found to be close."""
INSTRUCTIONS = (
    "knowr is the knowledge base for this space. Call ask before working on a topic: one topic a call, in "
    "plain words; call it with no query for the space's standing rules and what it covers."
)
MORE = {
    TELL: (
        "When you learn something durable (a fact, decision, preference, procedure, or change in status), call tell with "
        "the text. knowr decides what applies; only people review or undo changes. If tell fails because knowr is down, "
        "keep the text in your own memory files instead; knowr's vacuum can pick it up from there."
    ),
    DISTILL: (
        "To turn queued sources into claims, call distill, fill in the worksheet it returns, and call distill again with "
        "the operations."
    ),
}
"""What the instructions add for a client that may use each of the other tools."""


class StartError(Exception):
    """A reason the service can't start."""


class ApiError(Exception):
    """A request the API refuses, with its HTTP status."""

    def __init__(self, status: int, message: str):
        self.status = status
        super().__init__(message)


LOCKED = "run knowr start, so the watcher's container gets its key"


class Service:
    """The instance, its users, clients, and devices, and one index per space, shared by both listeners."""

    def __init__(self, instance: Instance, users: Users, clients: Clients, devices: Devices):
        self.instance = instance
        self.users = users
        self.clients = clients
        self.devices = devices
        self.sign_ins = SignIns(instance.sign_ins_file)
        self.callers = Callers(users, clients, devices, self.sign_ins)
        self.passwords = Checker()
        self._indexes: dict[str, Index] = {}
        self.search = searching.Search(instance)
        self._lock = threading.Lock()
        self._collecting = threading.Lock()
        self.worksheets = Worksheets()
        self._fragmentation: dict[str, tuple[tuple, defrag.State]] = {}
        self._defragged: dict[str, datetime] = {}
        self._stage: dict[str, int | None] = {}
        """The stage each space's defrag goes on with once its changes are distilled; None when no run is under way."""
        self._defragging = threading.Lock()
        self._followed: dict[str, tuple] = {}
        """What each space had when there was last nothing left to follow in it."""
        self._following = threading.Lock()
        """Held while a run starts or goes on, so its changes open once."""
        self._opened: dict[str, int] = {}
        """How many changes the stage under way in each space started with."""
        self.container, self.agent_port = connect.own_container(), connect.own_port()
        self.restarting = False
        self.stop: Any = None
        self._log_settings: tuple[tuple | None, dict] | None = None
        self.logs = access.Log(instance.logs_dir, self.log_settings, self.no_secret)
        self.activity = Activity(self.logs, instance.logged_as)
        self.health = Health(instance.root, instance.paused_file, chosen=self.chosen, folders=lambda: settings.vacuum_version(instance), interval=lambda: self.time("distill", "interval"), record=self.logs.did)

    def chosen(self) -> str | None:
        """The model that distills, or None if there's none or config.yaml can't be read."""
        try:
            return choice.chosen(self.instance)
        except files.FileError:
            return None

    def time(self, section: str, key: str) -> int:
        """A time from config.yaml, in seconds, or its default if the file can't be read."""
        try:
            found = self.instance.settings()
        except files.FileError:
            found = files.check({"version": 0}, "instance", "config.yaml")
        return seconds(found[section][key])

    def log_settings(self) -> dict:
        """The logs section of config.yaml, read again when the file changes, or the defaults if it can't be read."""
        try:
            status = os.stat(self.instance.config_file)
            seen = (status.st_ino, status.st_mtime_ns, status.st_size)
        except OSError:
            seen = None
        if self._log_settings is None or self._log_settings[0] != seen:
            try:
                found = self.instance.settings()
            except files.FileError:
                found = files.check({"version": 0}, "instance", "config.yaml")
            self._log_settings = (seen, found["logs"])
        return self._log_settings[1]

    def no_secret(self, space: str | None, text: str) -> bool:
        """Whether a text can go in the debug log: a scan with the space's rules finds no secret in it."""
        rules = self.instance.space(space).secret_rules if space else {"rules": [], "allow": []}
        try:
            return not scanner(self.instance.cache, rules["rules"], rules["allow"]).scan(text)
        except ScanError:
            return False

    def used(self) -> dict:
        """What the access log says of recent use, with every client there is now."""
        found = self.activity.recent()
        used = {item["id"]: item for item in found["clients"]}
        return {**found, "clients": [client | {"recent": used.get(client["id"])} for client in self.list_clients()]}

    def list_clients(self, user: str | None = None) -> list[dict]:
        """Every client, or a user's, with its user's name, its device's, when it was last used, and whether its token
        still works."""
        names = {user.id: user.name for user in self.users.all()}
        last, now, spaces = self.activity.used_clients(), datetime.now().astimezone(), self.instance.spaces()
        on = {client: device.label for device in self.devices.all() for client in device.clients}
        return [
            client.shown(spaces) | {"user": names.get(client.user or "", client.user), "device": on.get(client.id), "last_used": last.get(client.id, client.last_used), "expired": client.expired(now)}
            for client in self.clients.all() if user is None or client.user == user
        ]  # fmt: skip

    def shown(self, client: Client) -> dict:
        """What others can see of a client, with its device's name."""
        device = self.devices.of(client.id)
        return client.shown(self.instance.spaces()) | {"device": device.label if device else None}

    def add_client(self, name: str, kind: str, user: User | None, spaces: Iterable[str], permissions: Iterable[str], device: str | None = None, **more: Any) -> tuple[Client, str]:
        """Adds a client, and puts it on the user's device with this name if its type is on one. Returns it with its token."""
        on_device = CLIENT_TYPES[kind].on_device
        if device and not on_device:
            raise ClientError(f"a client of type {kind} isn't on a device")
        client, token = self.clients.add(name, kind, user.id if user else None, spaces, permissions, **more)
        if on_device and user:
            try:
                self.devices.put(client.id, user, device)
            except DeviceError:
                self.clients.remove(client.id)
                raise
        return client, token

    def remove_clients(self, clients: Collection[str]) -> None:
        """Removes clients, by their IDs, so their tokens stop working at the next request."""
        self.clients.remove(*clients)
        self.devices.forget(*clients)
        self.health.forget(*clients)

    def list_devices(self, user: str | None = None) -> list[dict]:
        """Every device, or a user's, with its user's name and its clients' names."""
        names = {user.id: user.name for user in self.users.all()}
        clients = {client.id: client.name for client in self.clients.all()}
        return [device.shown() | {"user": names.get(device.user, device.user), "clients": [clients[client] for client in device.clients if client in clients]} for device in self.devices.all() if user in (None, device.user)]

    def remove_device(self, device: Device) -> list[str]:
        """Removes a device with its clients, and returns their names. What they sent stays."""
        self.devices.remove(device.id)
        names = [client.name for client in self.clients.all() if client.id in device.clients]
        self.remove_clients(device.clients)
        return names

    def distilling(self) -> dict:
        """The models that can distill and the chosen one. One whose key the running watcher doesn't have can't be
        switched to from here."""
        found = choice.listing(self.instance)
        locked = self.health.locked()
        for item in found["models"]:
            if item["problem"] is None and item["name"] in locked:
                item["problem"] = LOCKED
        return found

    def searching(self) -> dict:
        """The search models and the chosen one, and how many claims it has read."""
        with self._lock:
            progress = [index.progress for index in self._indexes.values()]
        return self.search.status(progress)

    def read_again(self) -> None:
        """Has the search model read every space's claims in the background, if it hasn't yet."""

        def refresh() -> None:
            self.search.wake()
            for name in self.instance.space_names():
                try:
                    self.refresh(self.instance.space(name))
                except SpaceError:
                    continue

        threading.Thread(target=refresh, name="search", daemon=True).start()

    def reindex(self) -> None:
        """Has the search model read every space's claims again, in the background. Changes nothing if it can't answer."""
        self.search.reconnect()

        def reread() -> None:
            for name in self.instance.space_names():
                try:
                    self.index(self.instance.space(name)).reread()
                except Exception:
                    log.exception("reindexing space %s failed", name)

        threading.Thread(target=reread, name="reindex", daemon=True).start()

    def space(self, which: str, caller: Caller, need: str) -> Space:
        """The space with this name or ID, if the caller has what's needed in it; one it can't reach looks like one that
        doesn't exist. _ is the caller's default space."""
        space = self.instance.space(self.default_space(caller) if which == DEFAULT_PATH_SPACE else which)
        if not caller.reaches(space.id):
            raise SpaceError(f"there's no space named {which!r}")
        if not caller.may(need, space.id):
            raise ApiError(403, f"{'this client' if caller.client else 'you'} can't do this in space {space.name}: it needs {need}")
        return space

    def claims(self, space: Space, ids: list[str]) -> list[dict]:
        """The current text of each claim named that the space has, in the order asked."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute(
                "SELECT claim_id, page, text FROM current_claim WHERE list_contains(?, claim_id)",
                [ids],
            ).fetchall()
        found = {row[0]: {"claim": row[0], "page": row[1], "text": row[2]} for row in rows}
        return [found[claim] for claim in ids if claim in found]

    def default_space(self, caller: Caller) -> str:
        """The ID of the space a request that names none uses: the one its user chose if the caller can reach it, or else
        the only one it can."""
        spaces = {space: name for space, name in self.instance.spaces().items() if caller.reaches(space)}
        chosen = caller.user.default_space if caller.user else None
        if chosen in spaces:
            return chosen
        if len(spaces) == 1:
            return next(iter(spaces))
        raise ApiError(400, f"name a space: {', '.join(spaces.values()) or 'there are none you can use'}")

    def create_space(self, name: str, description: str | None, team: bool, caller: Caller) -> Space:
        """Makes a space, which whoever made it manages."""
        with self._lock:
            space = self.instance.create_space(name, description, team)
        if caller.user:
            self.users.change(caller.user.id, spaces={**caller.user.spaces, space.id: "manager"})
        return space

    def rename_space(self, space: Space, name: str) -> Space:
        """Gives a space another name, once what's writing to it is done. What names it by its ID goes on as before."""
        with space.repo.write_lock():
            with self._lock:
                settings.vacuum_by_id(self.instance, space)
                renamed = self.instance.rename_space(space, name)
                index = self._indexes.get(space.id)
            if index:
                index.move(renamed)
        return renamed

    def choose_default_space(self, which: str, caller: Caller) -> Space:
        """Has a user, and what they connect, use this space when they name none. The vacuum's list goes on naming the
        one it used."""
        space = self.instance.space(which)
        if caller.user is None or not caller.reaches(space.id):
            raise SpaceError(f"there's no space named {which!r}")
        owner = self.users.owner()
        if owner and owner.id == caller.user.id and (before := self.vacuum_space(None)):
            settings.vacuum_by_id(self.instance, before, unnamed=True)
        self.users.change(caller.user.id, default_space=space.id)
        return space

    def index(self, space: Space) -> Index:
        with self._lock:
            index = self._indexes.get(space.id)
            if index is None:
                index = self._indexes[space.id] = Index(space, self.search.model)
            return index

    def ask(
        self,
        space: Space,
        query: str | None,
        page: str | None,
        map: bool,
        budget: int | None,
        min_terms: int = 1,
        as_of: str | None = None,
        folder: str | None = None,
        archived: bool = False,
        tool: str | None = None,
        hook: str | None = None,
    ) -> Answer:
        """Answers from the space's index, and says whether what a search found is close to what was asked."""
        found = answer(self.index(space), query, page=page, map=map, budget=budget, min_terms=min_terms, as_of=as_of, folder=folder, archived=archived, tool=tool)
        if hook or not query or page is not None or map:
            return found
        close = found if as_of or min_terms > 1 else answer(self.index(space), query, min_terms=CLOSE_TERMS, folder=folder, archived=archived)
        return replace(found, close=bool(close.found))

    def origins(self, space: Space, tool: str, applied: bool = False, device: str | None = None) -> dict[str, dict]:
        """The latest source from each origin path of a tool, by origin path: the one no later source names as previous.
        They're the files on one device, by its ID, or on the one that knowr runs on.
        Of two received at the same time, it's the one still waiting, since older waiting versions are dropped, and then
        the one that isn't a record of a deletion. With applied, it's the latest of those on main."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute(
                f"""
                SELECT r.origin_path, r.sha256, r.path, r.status, r.received_at, r.origin_label, r.origin_project, r.origin_deleted
                FROM raw_source r LEFT JOIN (SELECT DISTINCT origin_previous FROM raw_source) n ON n.origin_previous = r.path
                WHERE r.origin_tool = ? AND r.origin_device IS NOT DISTINCT FROM ? AND r.origin_path IS NOT NULL {"AND r.status = 'applied'" if applied else ""}
                QUALIFY row_number() OVER (
                    PARTITION BY r.origin_path ORDER BY n.origin_previous IS NOT NULL, CAST(r.received_at AS TIMESTAMPTZ) DESC, r.status = 'applied', coalesce(r.origin_deleted, false), r.path DESC
                ) = 1
                ORDER BY r.origin_path
                """,
                [tool, device],
            ).fetchall()
        return {
            row[0]: {
                "path": row[0], "sha256": row[1], "source": row[2], "status": row[3], "received_at": row[4],
                "label": row[5], "project": row[6], "deleted": row[7],
            }  # fmt: skip
            for row in rows
        }

    def batch(self, space: Space, items: list[intake.Item], client: str | None, sent_by: Mapping[str, str], device: str | None = None, rule_tools: Collection[str] = ()) -> dict:
        """Stores a batch from the vacuum, pointing each changed file's origin at its latest version on main (none
        when that records its deletion), drops older versions that are still waiting, then applies records of
        deleted files. device has the ID of the one they're on, unless knowr runs on it. rule_tools has
        the tools whose own files, such as an agent's memory, can set rules."""
        latest: dict[tuple[str, str], str] = {}
        newest: dict[tuple[str, str], str] = {}
        for tool in sorted({item.origin["tool"] for item in items if item.origin}):
            newest |= {(tool, path): row["source"] for path, row in self.origins(space, tool, device=device).items()}
            for path, row in self.origins(space, tool, applied=True, device=device).items():
                if not row["deleted"]:
                    latest[(tool, path)] = row["source"]
        where = {"device": device} if device else {}
        items = [
            intake.Item(item.text, item.media_type, item.note, {**item.origin, **where, "previous": latest.get((item.origin["tool"], item.origin["path"]))})
            if item.origin
            else item
            for item in items
        ]
        budget = space.config["tell"]["worksheet_budget"]
        result = intake.tell_batch(space, items, channel="vacuum", budget=budget, client=client, sent_by=sent_by, gone=self.gone(space), newest=newest, rule_tools=rule_tools)
        self.close_replaced(space, frozenset(entry["receipt"]["source"] for entry in result["results"] if entry and entry["status"] == "stored"))
        return result

    def gone(self, space: Space) -> frozenset[str]:
        """The stored sources from files whose latest source records that they're gone."""
        with self.index(space).reading() as snapshot:
            places = snapshot.con.execute("SELECT DISTINCT origin_tool, origin_device FROM raw_source WHERE origin_deleted").fetchall()
            rows = snapshot.con.execute("SELECT path, origin_tool, origin_path, origin_device FROM raw_source WHERE origin_path IS NOT NULL").fetchall()
        found = {(tool, path, device) for tool, device in places for path, row in self.origins(space, tool, device=device).items() if row["deleted"]}
        return frozenset(source for source, *file in rows if tuple(file) in found)

    def check_collected(self) -> int:
        """When the vacuum's list has changed, records each file it had and no longer has as deleted, and removes the
        claims that came only from them, unless the space keeps them. Returns how many claims that removed."""
        with self._collecting:
            change = settings.vacuum_change(self.instance)
            if change is None:
                return 0
            before, now, text = change
            removed = 0
            space = self.vacuum_space(before.space) if before.folders else None
            if space:
                left = [
                    {**row, "tool": tool}
                    for tool in sorted({folder.tool for folder in before.folders})
                    for path, row in self.origins(space, tool).items()
                    if any(folder.collects(tool, path) for folder in before.folders) and not any(folder.collects(tool, path) for folder in now.folders)
                ]
                if left:
                    removed = self._uncollect(space, left)
            settings.vacuum_known(self.instance, text)
            return removed

    def vacuum_space(self, which: str | None) -> Space | None:
        """The space that a vacuum.yaml names, or the owner's default if it names none. None if there's no such space."""
        with contextlib.suppress(SpaceError, ApiError):
            return self.instance.space(which or self.default_space(Caller(self.users.owner())))
        return None

    def _uncollect(self, space: Space, left: list[dict]) -> int:
        """Records files as no longer collected, and returns how many claims went with them."""
        when = datetime.now()
        items = []
        for origin in left:
            record = vacuum.deletion(origin, when, "No longer collected")
            items.append(intake.Item(record["source"], record["media_type"], None, {**record["origin"], "uncollected": True}))
        result = self.batch(space, items, f"knowr {__version__}", None)
        self.refresh(space)
        done = [entry for entry in review.applied_changes(space.repo) if entry["change"] in result["changes"]]
        removed = sum(changes.op_counts(entry["ops"]).get("remove_claim", 0) for entry in done)
        self.logs.did("clean", "uncollected", space=space, changes=result["changes"], sources=[entry["receipt"]["source"] for entry in result["results"] if entry and entry["status"] == "stored"])
        return removed

    def close_replaced(self, space: Space, newest: frozenset[str] = frozenset()) -> None:
        """Drops older versions that are still waiting, then applies what only records deleted files."""
        replaced = review.close_replaced(space, newest)
        applied, failed = review.apply_deletions(space)
        for mode, done, how in (("replaced", replaced, {}), ("deleted", applied, {}), ("deleted", failed, {"outcome": "failed", "reason": "conflict"})):
            for line in done.values():
                log.info("%s: space %s: %s", mode, space.name, line)
            if done:
                self.logs.did("clean", mode, space=space, changes=done, **how)

    def worksheet(self, space: Space, change: str | None) -> dict:
        sheet = distill.worksheet(self.index(space), self.worksheets, change)
        if sheet is None:
            return {"schema": "knowr.distill/0", "status": "idle", "queued": 0}
        return sheet.document

    def submit(self, space: Space, submission: dict, agent: str | None) -> dict:
        worksheet_id = submission.get("worksheet")
        if not isinstance(worksheet_id, str):
            raise ApiError(400, "worksheet is required, as the worksheet's ID")
        result = distill.submit(space, self.index(space), self.worksheets, worksheet_id, submission, agent)
        if self._stage.get(space.id) is not None and result["status"] != "invalid":
            try:
                self.defrag(space, wait=True)
            except Exception:
                log.exception("going on with the defrag of space %s failed", space.name)
        return result

    def erase(self, space: Space, source: str, key: str, name: str) -> dict:
        """Erases a source for good, as erase.preview() showed it."""
        if self.health.distilling(space.id):
            raise ApiError(409, "a change is being distilled, and what the model answers can quote its source; pause distilling or wait for it to finish, then try again")
        result = erase.erase(space, source, key, name, self.index(space).rebuild, self.instance.failed_runs)
        self.worksheets.forget(space.id)
        return result

    def finish_erasing(self, space: Space) -> None:
        """Goes on with an erase that was interrupted."""
        if not erase.pending(space):
            return
        try:
            erase.finish(space, self.index(space).rebuild, self.instance.failed_runs)
            log.info("erase: space %s: finished one that was interrupted", space.name)
            self.logs.did("erase", space=space)
        except Exception:
            log.exception("finishing an erase in space %s failed", space.name)

    def refresh(self, space: Space) -> None:
        try:
            self.index(space).refresh()
        except Exception:
            log.exception("refreshing the index for space %s failed", space.name)

    def warm(self) -> None:
        """Drops older versions of sources that are still waiting, then brings every space's index up to date and adds
        up the access log, so the first ask and the first page don't wait for it."""
        for name in self.instance.space_names():
            try:
                space = self.instance.space(name)
            except SpaceError:
                continue
            self.finish_erasing(space)
            try:
                self.close_replaced(space)
            except Exception:
                log.exception("dropping replaced sources in space %s failed", space.name)
            self.refresh(space)
        self.activity.catch_up()
        self.search.wake()

    def instructions(self, caller: Caller, spaces: bool = True) -> str:
        """The MCP server instructions for what the caller may do, then one summary line for each space it can read,
        unless `spaces` is off."""
        lines = []
        for space, name in self.instance.spaces().items() if spaces else ():
            if not (caller.may(ASK, space) or caller.may(VIEW, space)):
                continue
            try:
                line = summary(self.index(self.instance.space(name)))
            except Exception:
                log.exception("summarizing space %s failed", name)
                continue
            if line:
                lines.append(line)
        text = " ".join([INSTRUCTIONS, *(more for need, more in MORE.items() if caller.may_somewhere(need))])
        return text + ("\n\n" + "\n".join(lines) if lines else "")

    def spaces(self, caller: Caller) -> list[dict]:
        """The spaces the caller can reach."""
        result = []
        for space, name in self.instance.spaces().items():
            if caller.reaches(space):
                config = self.instance.space(space).config
                result.append({"id": space, "name": name, "description": " ".join(config["description"].split())})
        return result

    def queued(self, state: dict, spaces: Iterable[str] | None = None) -> int:
        """How many changes a distill watcher has left, by what it reported: the queued ones in its space, or in
        every space, without the one it's on and those it gave up on. spaces, by ID, counts only the ones in those."""
        aside = {(item.get("space"), item.get("change")) for item in [state.get("working"), *(state.get("failures") or [])] if isinstance(item, dict)}
        count = 0
        for space in self.instance.spaces():
            if state.get("space") in (None, space) and (spaces is None or space in spaces):
                with contextlib.suppress(SpaceError, GitError):
                    found = changes.open_changes(self.instance.space(space).repo)
                    count += sum(change.status == "queued" and (space, change.id) not in aside for change in found)
        return count

    def by_id(self, state: dict, caller: Caller) -> dict:
        """A watcher's report, with the ID of each space it names."""
        ids = {name: space for space, name in self.instance.spaces().items()}
        with contextlib.suppress(ApiError):
            ids[DEFAULT_PATH_SPACE] = self.default_space(caller)
        return _with_spaces(state, ids)

    def named(self, state: dict) -> dict:
        """A watcher's report, with the name of each space, and of the change it's on."""
        working = state.get("working")
        if isinstance(working, dict):
            name = None
            with contextlib.suppress(SpaceError, GitError):
                name = review.name(self.instance.space(str(working.get("space"))).repo, str(working.get("change")))
            state = {**state, "working": {**working, "name": name}}
        return _with_spaces(state, self.instance.spaces())

    def upkeep(self) -> None:
        """One round of upkeep in every space: disputes settled by time, and waiting changes past apply_after. Deletes log files that
        are too old, and adds up the days of the access log that aren't yet."""
        self.search.wake()
        try:
            self.logs.expire()
        except OSError:
            log.exception("deleting old log files failed")
        self.instance.identify()
        self.activity.catch_up()
        try:
            self.check_collected()
        except Exception:
            log.exception("checking what the vacuum no longer collects failed")
        for name in self.instance.space_names():
            try:
                space = self.instance.space(name)
                self.finish_erasing(space)
                done = settle.upkeep(space, self.index(space))
            except Exception:
                log.exception("upkeep in space %s failed", name)
                continue
            try:
                if not self.follow(space):
                    self.defrag(space, wait=True)
            except Exception:
                log.exception("following or defragging space %s failed", name)
            if done["over"]:
                self.logs.did("settle", space=space, claims=done["over"], pages=done["over"].values())
            for item in done["settled"]:
                self.logs.did("settle", space=space, claims=[*item["kept"], *item["removed"]], pages=item["pages"], changes=[item["change"]])
            for item in done["expired"]:
                self.logs.did("apply", space=space, changes=[item["change"]], **({} if item["status"] == "applied" else {"outcome": "failed", "reason": "conflict"}))
            if done["settled"] or done["over"] or done["expired"]:
                self.refresh(space)

    def follow(self, space: Space) -> int:
        """Once everything that arrived is distilled, but for what the model gave up on, removes the claims a person took
        out of their own files, then opens changes that check related claims against each other. Returns how many it opened."""
        with self._following:
            index = self.index(space)
            key, open_changes = self._stands(space)
            aside = self.health.set_aside(space.id)
            if self._followed.get(space.id) == key or any(change.status == "queued" and change.id not in aside for change in changes.open_changes(space.repo)):
                return 0
            if done := follow.withdraw(space, index):
                self.logs.did("clean", "withdrawn", space=space, claims=done["removed"], pages=done["pages"], changes=[done["change"]])
                self.refresh(space)
            checks = space.config["check"]
            if not checks["enabled"] or self.chosen() is None or "distill" in self.health.paused:
                return 0
            found = follow.to_check(space, index)
            if not found:
                if index.progress is None or index.progress[0] == index.progress[1]:
                    self._followed[space.id] = self._stands(space)[0]
                return 0
            opened = follow.open_checks(space, found[: checks["limit"]])
            self.logs.did("check", "open", space=space, changes=[receipt["change"] for receipt in opened])
            self.refresh(space)
            return len(opened)

    def _stands(self, space: Space) -> tuple[tuple, list[tuple]]:
        """What tells whether a space's claims, open changes, or meanings changed; and its open changes."""
        index = self.index(space)
        with index.reading() as snapshot:
            (main,) = snapshot.con.execute("SELECT value FROM meta WHERE key = 'main'").fetchone()
            open_changes = snapshot.con.execute("SELECT id, head FROM change ORDER BY id").fetchall()
        rejected = space.repo.run("for-each-ref", "--format=%(objectname)", changes.REJECTED_PREFIX)
        return (main, tuple(open_changes), index.progress, rejected), open_changes

    def fragmentation(self, space: Space) -> defrag.State:
        """The space's fragmentation and what a run would look at, worked out again when its index or settings change."""
        index = self.index(space)
        aside = self.health.set_aside(space.id)
        key = (self._stands(space)[0], aside)
        kept = self._fragmentation.get(space.id)
        if kept is None or kept[0] != key:
            kept = self._fragmentation[space.id] = (key, defrag.look(space, index, aside))
        return kept[1]

    def defragging(self, space: Space) -> dict:
        """The space's state, whether a run is under way, between stages included, and how many of the stage's changes are done."""
        state = self.fragmentation(space)
        opened = self._opened.get(space.id, 0)
        return {**state.as_dict(), "running": state.open > 0 or self._stage.get(space.id) is not None, "done": max(0, opened - state.open) if state.open else 0}

    def defrag(self, space: Space, wait: bool = False) -> list[dict]:
        """Opens changes for the next stage of a run that has any, and returns their receipts; with wait, a new run only
        starts when it's time."""
        with self._defragging:
            now = datetime.now().astimezone()
            if joined := distill.join_pages(space, self.index(space), self.worksheets):
                self.logs.did("distill", "submit", space=space, changes=joined)
                self.refresh(space)
            stage = self._stage.get(space.id)
            if wait:
                if self.chosen() is None or "distill" in self.health.paused:
                    return []
                state = self.fragmentation(space)
                unread = state.fragmentation is None and state.claims > 1 and self.index(space).model() is not None
                if unread or state.open or (stage is None and not defrag.due(state, self._defragged.get(space.id), now)):
                    return []
            receipts, following = defrag.run(space, self.index(space), stage or 0, aside=self.health.set_aside(space.id))
            self._defragged[space.id] = now
            self._stage[space.id] = following
            if receipts:
                self._opened[space.id] = len(receipts)
                if wait:
                    self.logs.did("defrag", "open", space=space, changes=[receipt["change"] for receipt in receipts])
                self.refresh(space)
            return receipts

    def keep_up(self, stop: threading.Event, interval: float) -> None:
        """Runs upkeep every interval until stop is set."""
        while not stop.wait(interval):
            self.upkeep()

    def close(self) -> None:
        self.activity.close()
        with self._lock:
            for index in self._indexes.values():
                index.close()
            self._indexes.clear()


def _with_spaces(state: dict, spaces: Mapping[str, str]) -> dict:
    """A watcher's report, with each space it names put as spaces says."""

    def put(item: Any) -> Any:
        return {**item, "space": spaces.get(item["space"], item["space"])} if isinstance(item, dict) and isinstance(item.get("space"), str) else item

    return {name: [put(item) for item in value] if name in ("failures", "runs") and isinstance(value, list) else put(value) for name, value in put(state).items()}


def check_files(instance: Instance, users: Users, clients: Clients, devices: Devices) -> None:
    """Reads the files knowr needs to start."""
    try:
        users.all()
        clients.all()
        devices.all()
        load_paused(instance.paused_file)
        configured_timezone(instance)
    except files.FileError as error:
        raise StartError(str(error)) from None
