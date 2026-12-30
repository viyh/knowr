"""What knowr serves: the instance, its users and clients, and one index per space, shared by the local socket and the port."""

import contextlib
import logging
import os
import re
import threading
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from knowr import __version__, access, changes, choice, connect, defrag, distill, erase, files, follow, intake, links, models, personal, places, review, searching, settings, settle, sharing, starting, vacuum
from knowr.activity import Activity
from knowr.allowance import Allowance
from knowr.ask import Answer, answer, summary
from knowr.callers import ADMIN, Caller, Callers
from knowr.client import ServiceError
from knowr.clients import Client, Clients, on_device
from knowr.connecting import Approved, Request, Requests, Wanted, shown
from knowr.devices import Device, DeviceError, Devices, called, check_name
from knowr.gate import Gate, ReadOnly
from knowr.git import GitError
from knowr.health import Health, load_paused
from knowr.index import Index
from knowr.instance import RESERVED, Instance, Space, SpaceError, configured_timezone, seconds
from knowr.links import Copy, Links, Offer, Send
from knowr.passwords import Checker
from knowr.permissions import ASK, CLIENT_TYPES, DISTILL, IN_SPACE, TELL, VACUUM, VIEW, in_space, needed
from knowr.places import Place
from knowr.secrets import ScanError, scanner
from knowr.sign_ins import SignIns
from knowr.users import User, Users
from knowr.words import plural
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
        self.allowance = Allowance()
        self.requests = Requests()
        self._indexes: dict[str, Index] = {}
        self.search = searching.Search(instance)
        self.links = Links(instance.root, instance.cache, self.search.model, instance.spaces, self._send)
        self.sharing = sharing.Sharing(instance.root, self._shares_by_default)
        devices.only_asks = lambda device, space: self.sharing.mode(device, space) != sharing.AUTOMATIC
        self._lock = threading.Lock()
        self._collecting = threading.Lock()
        self.worksheets = Worksheets()
        self._runs: dict[str, defrag.Runs] = {}
        """How each space's defrag runs stand."""
        self._defragging = threading.Lock()
        """Held while a run starts or goes on, so its changes open once."""
        self._followed: dict[str, tuple] = {}
        """What each space had when there was last nothing left to follow in it."""
        self._following = threading.Lock()
        """Held while a space is followed up, so its checks open once."""
        self._shared: dict[tuple[str, str, str], tuple] = {}
        """What each device's page about each shared space's project last said, with what there was of it in that space, by
        their IDs and where the page is."""
        self._refused: dict[tuple[str, str], str] = {}
        """Why a space didn't take what a device's page says."""
        self._sharing = threading.Lock()
        """Held during a round of sharing."""
        self.container, self.agent_port = connect.own_container(), connect.own_port()
        self.restarting = False
        self.stop: Any = None
        self._settings: tuple[tuple | None, dict | None] | None = None
        self.logs = access.Log(instance.logs_dir, self.log_settings, self.no_secret)
        self.activity = Activity(self.logs, instance.logged_as)
        self.health = Health(instance.root, instance.paused_file, chosen=self.chosen, folders=lambda: settings.vacuum_version(instance), interval=lambda: self.time("distill", "interval"), record=self.logs.did)
        self.gate = Gate(self.health.read_only)
        """What everything that writes to the data folder goes through."""
        self._switching = threading.Lock()

    def set_read_only(self, on: bool) -> bool:
        """Turns read-only mode on or off, and returns whether it's on. When it's on, what was being written has finished,
        and nothing more starts."""
        with self._switching:
            before = self.health.read_only
            if on:
                self.gate.close()
            try:
                self.health.set_read_only(on)
            except BaseException:
                if not before:
                    self.gate.open()
                raise
            if not on:
                self.gate.open()
        return self.gate.wait()

    def chosen(self) -> str | None:
        """The model that distills, or None if there's none or config.yaml can't be read."""
        try:
            return choice.chosen(self.instance)
        except files.FileError:
            return None

    def picked(self) -> list[str] | None:
        """The IDs of the only spaces that the model that distills is sent, if it's a hosted one."""
        try:
            return choice.spaces(self.instance)
        except (files.FileError, models.ModelError):
            return None

    def distills(self, space: str) -> bool:
        """Whether a model distills what this space is told."""
        picked = self.picked()
        return self.chosen() is not None and "distill" not in self.health.paused and not self.health.read_only and (picked is None or space in picked)

    def use_model(self, name: str, spaces: Iterable[str]) -> dict:
        """Makes a model the one that distills, and has a hosted one sent only these spaces."""
        used = choice.use(self.instance, name, [self.instance.space(which).id for which in spaces])
        picked, names = self.picked(), self.instance.spaces()
        return used | {"spaces": None if picked is None else [names[space] for space in picked]}

    def left_out(self, space: str, caller: Caller) -> str | None:
        """What to say of a space, by its ID or the name a new one will have, that the model that distills isn't sent, since
        it's hosted and no one picked it."""
        model, picked, names = self.chosen(), self.picked(), self.instance.spaces()
        if picked is None or space in picked:
            return None
        name = lambda one: names.get(one, one)
        more = f"To have it distill that too: knowr model use {model} {' '.join(f'--space {name(one)}' for one in (*picked, space))}" if caller.may(ADMIN) else "An administrator can pick it"
        return f"{model} is a hosted model, so it isn't sent what's in {name(space)}. {more}"

    def time(self, section: str, key: str) -> int:
        """A time from config.yaml, in seconds, or its default if the file can't be read."""
        try:
            found = self.instance.settings()
        except files.FileError:
            found = files.check({"version": 0}, "instance", "config.yaml")
        return seconds(found[section][key])

    def _read_settings(self) -> dict | None:
        """config.yaml, read again when the file changes, or None if it can't be read."""
        try:
            status = os.stat(self.instance.config_file)
            seen = (status.st_ino, status.st_mtime_ns, status.st_size)
        except OSError:
            seen = None
        if self._settings is None or self._settings[0] != seen:
            try:
                self._settings = (seen, self.instance.settings())
            except files.FileError:
                self._settings = (seen, None)
        return self._settings[1]

    def log_settings(self) -> dict:
        """The logs section of config.yaml, or the defaults if it can't be read."""
        return (self._read_settings() or files.check({"version": 0}, "instance", "config.yaml"))["logs"]

    def _shares_by_default(self) -> str:
        """How a device shares with a space that nobody set it for. Not at all while config.yaml can't be read."""
        found = self._read_settings()
        return found["sharing"]["mode"] if found else sharing.OFF

    def no_secret(self, space: str | None, text: str) -> bool:
        """Whether a text can go in the debug log: a scan finds no secret in it, with the space's rules if it's one of
        this knowr's."""
        rules = self.instance.space(space).secret_rules if space in self.instance.spaces() else {"rules": [], "allow": []}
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
        on = {client: device for device in self.devices.all() for client in device.clients}
        return [
            self._shown(client, on.get(client.id), spaces) | {"user": names.get(client.user or "", client.user), "last_used": last.get(client.id, client.last_used), "expired": client.expired(now)}
            for client in self.clients.all() if user is None or client.user == user
        ]  # fmt: skip

    def shown(self, client: Client) -> dict:
        """What others can see of a client."""
        return self._shown(client, self.devices.of(client.id), self.instance.spaces())

    def _shown(self, client: Client, device: Device | None, spaces: Mapping[str, str]) -> dict:
        """What others can see of a client, with its device's name."""
        return client.shown(spaces) | {"device": device.label if device else None}

    def add_client(self, name: str, kind: str, user: User, spaces: Mapping[str, Sequence[str]], every_space: Sequence[str] = (), device: str | None = None, number: bool = False, **more: Any) -> tuple[Client, str]:
        """Adds a client to the user's device with this name, which goes in front of the client's, with these
        permissions in each of these spaces of the device's, and in every other it gets, and returns it with its token.
        A device that there isn't yet is made, and gets the spaces named that the client can use. With number, a name
        that's taken gets a number after it."""
        with self._lock:
            found = self.devices.find(user, device)
            name = on_device(name, found.name if found else device or called(user))
            name = self.clients.free_name(name, user.id) if number else name
            self.clients.check(name, kind, user.id, spaces, every_space, **more)
            given = dict(zip(self._named(user, spaces), spaces.values(), strict=True))
            others = {space: permissions for space, permissions in given.items() if space}
            if found:
                self._gotten(found, others)
            else:
                self._shareable(None, others)
                found = self.devices.made(user, device)
                self.devices.give(found.id, {space: in_space(permissions) for space, permissions in others.items() if permissions and space not in found.spaces})
            places.make_own(self.instance, self.users, self.devices)
            found = self.devices.get(found.id)
            client, token = self.clients.add(name, kind, user.id, {space or found.space: permissions for space, permissions in given.items()}, every_space, **more)
            self.devices.put(client.id, found.id)
        return client, token

    def asked_for(self, request: Request, user: User, name: str | None = None) -> dict:
        """What someone sees of a request to connect, under the name its device gives itself or another: the ID of the
        device with that name, if it's there already, what each of its clients may do and replaces, or the
        several it could be, and what the device can do in which spaces. taken says why it needs another name, if it does."""
        name = name or request.device
        device = self.devices.find(user, name)
        taken = _taken(device)
        device = None if taken else device
        clients = [(wanted, self._replaced(device, wanted, request, name), [client.name for client in self._could_be(device, wanted, request, name)]) for wanted in request.wanted]
        own, names = self.devices.user_space(user.id), self.instance.spaces()
        spaces = {space: [permission for permission in permissions if user.may(permission, space)] for space, permissions in (device.spaces if device else {own: (ASK,)} if own else {}).items()}
        return {
            "code": shown(request.code), "name": name, "calls_itself": request.device, "taken": taken, "device": device.id if device else None,
            "clients": [{"label": wanted.label, "type": wanted.type, "replaces": client.name if client else None, "several": [] if client else could_be, "permissions": list(client.permissions if client else CLIENT_TYPES[wanted.type].given)} for wanted, client, could_be in clients],
            "space": names.get(device.space or "") if device else places.own_name(self.instance, user, name), "spaces": {names[space]: permissions for space, permissions in spaces.items() if permissions and space in names},
        }  # fmt: skip

    def approve(self, request: Request, user: User, name: str | None, seen: str | None) -> Device | None:
        """Approves a request, as this user's, and returns the device if it's there already, which has to be the one they
        saw, by its ID, or none. A new one gets a space of its own, and can ask the user's. Nothing is made until the device
        picks up its tokens."""
        name = name or request.device
        device = self.devices.find(user, name)
        if taken := _taken(device):
            raise DeviceError(taken)
        if (device.id if device else None) != seen:
            raise DeviceError(f"{name} was {'connected' if device else 'removed'} since you looked at this request; look at it again")
        check_name(name)
        for wanted in request.wanted:
            if self._replaced(device, wanted, request, name) is None:
                self.clients.check(self.clients.free_name(wanted.called(name), user.id), wanted.type, user.id, every_space=CLIENT_TYPES[wanted.type].given, agent=wanted.agent)
        request.approval = Approved(user.id, name, device.id if device else None)
        return device

    def _join(self, request: Request, approval: Approved) -> tuple[Device, list[tuple[Wanted, str]]]:
        """Makes what someone approved, and returns the device, and each client's token. A client that's there already keeps
        its spaces and permissions, and gets a new token."""
        with self._lock:
            user = self.users.needed(approval.user)
            device = self.devices.find(user, approval.name)
            if taken := _taken(device):
                raise DeviceError(taken)
            if (device.id if device else None) != approval.device:
                raise DeviceError(f"{approval.name} was {'connected' if device else 'removed'} since this was approved")
            device = device or self.devices.made(user, approval.name)
            places.make_own(self.instance, self.users, self.devices)
            device, tokens = self.devices.get(device.id), []
            for wanted in request.wanted:
                if client := self._replaced(device, wanted, request, approval.name):
                    token = self.clients.regenerate(client.id)
                else:
                    client, token = self.clients.add(self.clients.free_name(wanted.called(approval.name), user.id), wanted.type, user.id, every_space=CLIENT_TYPES[wanted.type].given, agent=wanted.agent)
                    self.devices.put(client.id, device.id)
                tokens.append((wanted, token))
        return device, tokens

    def _replaced(self, device: Device | None, wanted: Wanted, request: Request, name: str) -> Client | None:
        """The client on a device that is what one wants to connect, or None if there's none, or it could be several."""
        found = self._could_be(device, wanted, request, name)
        return found[0] if len(found) == 1 else None

    def _could_be(self, device: Device | None, wanted: Wanted, request: Request, name: str) -> list[Client]:
        """The clients on a device that could be what one wants to connect: the one with its usual name, or else those
        with a number after it, but none that has the usual name of something else in the request."""
        usual, others = wanted.called(name), {one.called(name) for one in request.wanted}
        there = [client for client in self.clients.all() if device and client.id in device.clients and (client.type, client.agent) == (wanted.type, wanted.agent)]
        return [client for client in there if client.name == usual] or [client for client in there if re.fullmatch(rf"{re.escape(usual)}-\d+", client.name) and client.name not in others]

    def picked_up(self, secret: str) -> tuple[dict, Device | None]:
        """What the device with this secret is told: that it waits, that it was refused, or once, its clients' tokens. Then
        the device, if it's connected."""
        request = self.requests.collect(secret)
        if request.approval is None:
            return {"status": "refused" if request.refused else "waiting"}, None
        device, made = self._join(request, request.approval)
        tokens = [{"type": wanted.type, "agent": wanted.agent, "name": wanted.name, "token": token} for wanted, token in made]
        return {"status": "connected", "device": device.label, "tokens": tokens}, device

    def change_client(self, client: Client, user: User, spaces: Mapping[str, Sequence[str]], every_space: Sequence[str] | None = None, reset: bool = False) -> Client:
        """Gives a client that's on a device these permissions in each of these spaces of the device's, as Clients.change
        does. If any of it can't be, nothing changes."""
        device, given = self.devices.of(client.id), dict(zip(self._named(user, spaces), spaces.values(), strict=True))
        if device is None:
            raise ApiError(409, f"{client.name} isn't on a device; remove it, and add it again")
        self._gotten(device, [space for space in given if space])
        return self.clients.change(client.id, {space or device.space: permissions for space, permissions in given.items()}, every_space, device.gets(), reset)

    def change_device(self, device: Device, spaces: Mapping[str, Sequence[str] | None], public_folders: Sequence[str] | None = None, confirmed: bool = False, by: User | None = None) -> Device:
        """Gives a device these permissions in each of these spaces that its user can use, or with an empty list, takes
        the space from it. None stands for what a device starts with there: ask and tell in a shared space, and ask in
        its user's own. The device's own stays as it is, and no other device's can be given. public_folders replaces the
        ones it has. If by, who wants it, is the device's user, that's a yes to sharing by itself where it can tell now, and
        unless it's confirmed, a change that would share something is refused, with what."""
        user = self.users.needed(device.user)
        changed = dict(zip(self._named(user, spaces), spaces.values(), strict=True))
        self._shareable(device, [space or device.space for space in changed])
        changed = {space: (IN_SPACE if self.devices.kind(space) == "shared" else (ASK,)) if permissions is None else permissions for space, permissions in changed.items()}
        given = {space: tuple(permission for permission in IN_SPACE if permission in permissions) for space, permissions in changed.items() if permissions}
        taken = [space for space in changed if space not in given]
        self._gotten(device, taken)
        new = [self.instance.space(space) for space in given if TELL in given[space] and TELL not in device.spaces.get(space, ())] if by and by.id == device.user else []
        if not confirmed:
            then = replace(device, spaces={**device.spaces, **given})
            _confirm([(then, space.name, self._would_share(then, space, space.name)) for space in new])
        if public_folders is not None:
            self.devices.publish(device.id, public_folders)
        if taken:
            self.devices.take(device.id, taken)
        if given:
            self.devices.give(device.id, given)
        changed_device = self.devices.get(device.id)
        for space in new:
            self._agree(changed_device, space)
        return changed_device

    def check_rename(self, device: Device, name: str) -> None:
        """Raises unless a device can have this name, and its clients too."""
        self.devices.check_rename(device, name)
        starting.new_names(self.clients, device, name)

    def rename_device(self, device: Device, name: str) -> Device:
        """Gives a device another name, and its clients whose names start with it, so that connecting it again finds
        them."""
        with self._lock:
            starting.finish_renames(self.clients, self.devices)
            device = self.devices.get(device.id)
            self.devices.rename(device.id, name, starting.new_names(self.clients, device, name))
            starting.finish_renames(self.clients, self.devices)
            return self.devices.get(device.id)

    def _named(self, user: User, spaces: Iterable[str]) -> list[str | None]:
        """The IDs of spaces that a user can use, from their names or IDs, or user for their own. None stands for a
        device's own, which is device, or _."""
        names, found = self.instance.spaces(), []
        for which in spaces:
            if which in (DEFAULT_PATH_SPACE, "device"):
                found.append(None)
                continue
            space = self.devices.user_space(user.id) if which == "user" else next((space for space, name in names.items() if which in (space, name)), None)
            if space not in names or space not in user.spaces:
                raise SpaceError(f"{user.name} has no space {'of their own' if which == 'user' else f'named {which!r}'}")
            found.append(space)
        return found

    def _gotten(self, device: Device, spaces: Collection[str]) -> None:
        """Raises unless a device gets all of these spaces."""
        names = self.instance.spaces()
        if missing := [names[space] for space in spaces if space not in device.gets()]:
            raise DeviceError(f"{device.label} doesn't get the space {', '.join(missing)}; knowr device set {device.name or device.id} --space {missing[0]} gives it one")

    def _shareable(self, device: Device | None, spaces: Collection[str]) -> None:
        """Raises if one of these spaces is a device's own, since it stays with that one."""
        for space in spaces:
            if owner := self.devices.of_space(space):
                name = self.instance.space(space).name
                own = device is not None and owner.id == device.id
                raise DeviceError(f"{name} is the own space of {owner.label}, which can always ask and tell it" if own else f"{name} is only for {owner.label}; for what devices share, make a space with knowr space create")

    def shown_device(self, device: Device) -> dict:
        """What others can see of a device, with the names of its user, its clients, and its spaces. spaces has its
        permissions in each that its user has a role in, and can_have those that the user's role lets it use, there and in
        each space it could get."""
        names, user = self.instance.spaces(), self.users.get(device.user)
        return {
            "id": device.id, "name": device.label, "user": user.name if user else device.user, "here": device.here, "created": device.created,
            "clients": [client.name for client in self.clients.all() if client.id in device.clients],
            "space": names.get(device.space or ""), "spaces": {names[space]: list(permissions) for space, permissions in device.spaces.items() if user and space in user.spaces and space in names},
            "can_have": {names[space]: [permission for permission in IN_SPACE if user.may(permission, space)] for space in self._offers(user)} if user else {},
            "public_folders": list(device.public_folders),
        }  # fmt: skip

    def _offers(self, user: User) -> list[str]:
        """The spaces a user can give their devices, their own first: those they have a role in, but no device's own."""
        own, names = self.devices.user_space(user.id), self.instance.spaces()
        return sorted((space for space in user.spaces if space in names and not self.devices.of_space(space)), key=lambda space: (space != own, names[space]))

    def remove_clients(self, clients: Collection[str]) -> None:
        """Removes clients, by their IDs, so their tokens stop working at the next request."""
        self.clients.remove(*clients)
        self.devices.forget(*clients)
        self.health.forget(*clients)

    def list_devices(self, user: str | None = None) -> list[dict]:
        """Every device, or a user's."""
        return [self.shown_device(device) for device in self.devices.all() if user in (None, device.user)]

    def remove_device(self, device: Device) -> list[str]:
        """Removes a device after its clients, and returns their names. What they sent stays."""
        device.check_remove()
        names = [client.name for client in self.clients.all() if client.id in device.clients]
        self.remove_clients(device.clients)
        self.devices.remove(device.id)
        return names

    def distilling(self) -> dict:
        """The models that can distill and the chosen one, and by name, whether it's sent each space. One whose key the
        running watcher doesn't have can't be switched to from here."""
        found = choice.listing(self.instance)
        locked, picked = self.health.locked(), found["spaces"]
        found["spaces"] = {name: picked is None or space in picked for space, name in self.instance.spaces().items()}
        for item in found["models"]:
            if item["problem"] is None and item["name"] in locked:
                item["problem"] = LOCKED
        return found

    def searching(self) -> dict:
        """The search models and the chosen one, and how many claims it has read."""
        with self._lock:
            progress = [index.progress for index in self._indexes.values()] + [copy.index.progress for copy in self.links.copies()]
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
            for copy in self.links.copies():
                copy.index.refresh()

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
            for copy in self.links.copies():
                try:
                    copy.index.reread()
                except Exception:
                    log.exception("reindexing the copy of space %s failed", copy.index.space.name)

        threading.Thread(target=reread, name="reindex", daemon=True).start()

    def space(self, which: str, caller: Caller, need: str) -> Space:
        """The space with this name or ID, if the caller has what's needed in it; one it can't reach looks like one that
        doesn't exist. _ is the caller's default space, and device and user are its device's own and its user's own."""
        space = self.instance.space(self._meant(which, caller))
        if not caller.reaches(space.id):
            raise SpaceError(f"there's no space named {which!r}")
        if caller.may(need, space.id):
            return space
        if caller.device and not caller.device_may(need, space.id) and need in caller.given(space.id):
            raise ApiError(403, _lacking(caller.device, space, need))
        raise ApiError(403, f"{'this client' if caller.client else 'you'} can't do this in space {space.name}: it needs {need}")

    def told(self, which: str, caller: Caller) -> tuple[Space, Space | Place | None]:
        """Where what a caller tells a space goes, and the space it named, if that's another: what a client tells a shared
        space that its device doesn't share with by itself, or that's kept on another device, goes in the device's own."""
        device = caller.device
        try:
            space = self.instance.space(self._meant(which, caller))
        except SpaceError:
            copy = self.copy(which, caller) if caller.client and device else None
            if copy is None or copy.kind != "shared":
                raise
            return self._own_space(caller, copy.name), copy
        if caller.client and device and space.id in device.only_asks and TELL in device.spaces[space.id] and TELL in caller.given(space.id):
            return self._own_space(caller, space.name), space
        return self.space(which, caller, TELL), None

    def _own_space(self, caller: Caller, named: str) -> Space:
        """The own space of a client's device, for what the client tells a shared space with this name."""
        try:
            return self.space("device", caller, TELL)
        except (SpaceError, ApiError):
            raise ApiError(403, f"what's told to {named} from this device goes in the device's own space first, and this client can't tell that one") from None

    def asked(self, which: str, caller: Caller) -> list[Place]:
        """Where a question is asked: the space, or the copy of one, with this name or ID, or for _, every one that the
        caller reads."""
        found = places.reads(self, caller) if which == DEFAULT_PATH_SPACE else []
        if found:
            return found
        try:
            return [places.place(self, self.space(which, caller, ASK))]
        except SpaceError:
            copy = self.copy(which, caller)
            if copy is None:
                raise
            return [copy]

    def _meant(self, which: str, caller: Caller) -> str:
        """The space that a request means by a name, for the names that mean another for each caller."""
        if which == DEFAULT_PATH_SPACE:
            return self.default_space(caller)
        if which not in RESERVED:
            return which
        space = self.own_spaces(caller)[which]
        if space is None:
            raise SpaceError(f"there's no space of this {which}'s own")
        return space

    def own_spaces(self, caller: Caller) -> dict[str, str | None]:
        """The IDs of the caller's own two spaces: its device's, which for a user who signed in is the one that knowr runs
        on if it's theirs, and its user's."""
        if caller.user is None:
            return dict.fromkeys(RESERVED)
        device = caller.device or (self.devices.here() if caller.client is None else None)
        return {"device": device.space if device and device.user == caller.user.id else None, "user": self.devices.user_space(caller.user.id)}

    def claims(self, asked: Iterable[Place], ids: list[str]) -> list[dict]:
        """The current text of each claim named that one of these spaces has, with the first that has it, in the order
        asked."""
        found: dict[str, dict] = {}
        for place in asked:
            with place.index.reading() as snapshot:
                rows = snapshot.con.execute(
                    "SELECT claim_id, page, text FROM current_claim WHERE list_contains(?, claim_id)",
                    [ids],
                ).fetchall()
            for claim, page, text in rows:
                found.setdefault(claim, {"claim": claim, "space": place.name, "page": page, "text": text})
        return [found[claim] for claim in ids if claim in found]

    def default_space(self, caller: Caller) -> str:
        """The ID of the space a request that names none uses: a device's own for what's on it, the one that a user chose
        for someone who signed in, and otherwise the only one it can reach."""
        spaces = {space: name for space, name in self.instance.spaces().items() if caller.reaches(space)}
        chosen = caller.device.space if caller.device else caller.user.default_space if caller.user and not caller.client else None
        if chosen in spaces:
            return chosen
        if len(spaces) == 1:
            return next(iter(spaces))
        raise ApiError(400, f"name a space: {', '.join(spaces.values()) or 'there are none you can use'}")

    def create_space(self, name: str, description: str | None, team: bool, caller: Caller, own: bool = False, devices: Sequence[str] = (), confirmed: bool = False) -> Space:
        """Makes a space, which whoever made it manages. With own, it's their own, which all of their devices can ask.
        Any other is shared, and these devices of theirs get it, by name or ID, with the one that knowr runs on unless
        it's a team's. That's a yes to sharing with it by itself, so unless it's confirmed, one that would get something is
        refused, with what."""
        if own and self.devices.user_space(caller.user.id):
            raise DeviceError("you have a space of your own already")
        if own and devices:
            raise DeviceError("all of your devices get a space of your own, so leave out which")
        given = [self.devices.get(which, caller.user.id) for which in devices]
        here = self.devices.here()
        if here and caller.user and here.user == caller.user.id and not own and not team:
            given.append(here)
        given = list({device.id: device for device in given}.values())
        self.instance.new_root(name)
        if not (confirmed or own or team) and self._shares_by_default() == sharing.AUTOMATIC:
            _confirm([(device, name, sharing.on_page(self.index(self.instance.space(device.space)), name).claims) for device in given if device.space])
        with self._lock:
            space = self.instance.create_space(name, description, team, shared=not own)
        if own:
            self.devices.give_user(caller.user.id, space.id)
        elif caller.user:
            self.users.give(caller.user.id, space.id, "manager")
        for device in given:
            self.devices.give(device.id, {space.id: IN_SPACE})
            self._agree(self.devices.get(device.id), space)
        return space

    def getting(self, space: str) -> list[str]:
        """The devices that get a space, besides one whose own it is."""
        return [device.label for device in self.devices.all() if space in device.spaces]

    def rename_space(self, space: Space, name: str, confirmed: bool = False, by: User | None = None) -> Space:
        """Gives a space another name, once what's writing to it is done. What names it by its ID goes on as before. A shared
        one is for the project with its new name from then on. For the devices of by, who wants it, that's a yes to sharing
        with it by itself, so unless it's confirmed, one that would get more is refused, with what. Any other device asks first."""
        self.instance.new_root(name)
        own = [device for device in self.devices.all() if space.id in device.spaces and by and by.id == device.user]
        if not confirmed:
            _confirm([(device, name, self._would_share(device, space, name)) for device in own])
        with space.repo.write_lock():
            with self._lock:
                settings.vacuum_by_id(self.instance, space)
                renamed = self.instance.rename_space(space, name)
                index = self._indexes.get(space.id)
            if index:
                index.move(renamed)
        for device in own:
            self._agree(device, renamed)
        return renamed

    def choose_default_space(self, which: str, caller: Caller) -> Space:
        """Has a user who signed in use this space when they name none."""
        space = self.instance.space(self._meant(which, caller))
        if caller.user is None or not caller.reaches(space.id):
            raise SpaceError(f"there's no space named {which!r}")
        self.users.change(caller.user.id, default_space=space.id)
        return space

    def copies(self, caller: Caller) -> list[Copy]:
        """The copies of other knowrs' spaces that a caller can ask. They're for the device that knowr runs on: its user,
        when signed in, and each client on it that can ask spaces that aren't set for it."""
        here = self.devices.here()
        if here is None or caller.user is None or caller.user.id != here.user:
            return []
        if caller.client and not (caller.device and caller.device.id == here.id and ASK in caller.client.every_space):
            return []
        return self.links.copies()

    def copy(self, which: str, caller: Caller) -> Place | None:
        """The copy with this name or ID that a caller can ask, or with user, the one of the user's own space."""
        found = map(places.copied, self.copies(caller))
        return next((space for space in found if which in (space.id, space.name) or (which, space.kind) == ("user", "user")), None)

    def index(self, space: Space) -> Index:
        with self._lock:
            index = self._indexes.get(space.id)
            if index is None:
                index = self._indexes[space.id] = Index(space, self.search.model)
            return index

    def ask(
        self,
        asked: list[Place],
        query: str | None,
        page: str | None,
        map: bool,
        budget: int | None,
        min_terms: int = 1,
        as_of: str | None = None,
        folder: str | None = None,
        archived: bool = False,
        agent: str | None = None,
        hook: str | None = None,
        device: Device | None = None,
    ) -> Answer:
        """Answers from these spaces, and says whether what a search found is close to what was asked. In a public folder
        on the device, a hook brings only what belongs there."""
        here = None if device is None or device.here else device.id
        public = device.public(folder) if hook and device and folder else None
        found = answer(asked, query, page=page, map=map, budget=budget, min_terms=min_terms, as_of=as_of, folder=folder, archived=archived, agent=agent, device=here, public=public)
        if hook or not query or page is not None or map:
            return found
        close = found if as_of or min_terms > 1 else answer(asked, query, min_terms=CLOSE_TERMS, folder=folder, archived=archived)
        return replace(found, close=bool(close.found))

    def origins(self, space: Space, preset: str, applied: bool = False, device: str | None = None) -> dict[str, dict]:
        """The latest source from each origin path of a preset, by origin path: the one no later source names as previous.
        They're the files on one device, by its ID, or on the one that knowr runs on.
        Of two received at the same time, it's the one still waiting, since older waiting versions are dropped, and then
        the one that isn't a record of a deletion. With applied, it's the latest of those on main."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute(
                f"""
                SELECT r.origin_path, r.sha256, r.path, r.status, r.received_at, r.origin_label, r.origin_project, r.origin_deleted, r.origin_as_of
                FROM raw_source r LEFT JOIN (SELECT DISTINCT origin_previous FROM raw_source) n ON n.origin_previous = r.path
                WHERE r.origin_preset = ? AND r.origin_device IS NOT DISTINCT FROM ? AND r.origin_path IS NOT NULL {"AND r.status = 'applied'" if applied else ""}
                QUALIFY row_number() OVER (
                    PARTITION BY r.origin_path ORDER BY n.origin_previous IS NOT NULL, CAST(r.received_at AS TIMESTAMPTZ) DESC, r.status = 'applied', coalesce(r.origin_deleted, false), r.path DESC
                ) = 1
                ORDER BY r.origin_path
                """,
                [preset, device],
            ).fetchall()
        return {
            row[0]: {
                "path": row[0], "sha256": row[1], "source": row[2], "status": row[3], "received_at": row[4],
                "label": row[5], "project": row[6], "deleted": row[7], **({"as_of": row[8]} if row[8] else {}),
            }  # fmt: skip
            for row in rows
        }

    def batch(self, space: Space, items: list[intake.Item], client: str | None, sent_by: Mapping[str, str], device: str | None = None, rule_presets: Collection[str] = ()) -> dict:
        """Stores a batch from the vacuum, pointing each changed file's origin at its latest version on main (none
        when that records its deletion), drops older versions that are still waiting, then applies records of
        deleted files. device has the ID of the one they're on, unless knowr runs on it. rule_presets has
        the presets whose files, such as an agent's memory, can set rules. A file that another device sends to the same
        space is refused, unless the space is a device's own."""
        refused = self._sent_elsewhere(space, items, device)
        if refused:
            taken = [item for at, item in enumerate(items) if at not in refused]
            result = self.batch(space, taken, client, sent_by, device, rule_presets) if taken else {"changes": [], "results": []}
            rest = iter(result["results"])
            return {**result, "results": [refused[at] if at in refused else next(rest) for at in range(len(items))]}
        latest: dict[tuple[str, str], str] = {}
        newest: dict[tuple[str, str], str] = {}
        for preset in sorted({item.origin["preset"] for item in items if item.origin}):
            newest |= {(preset, path): row["source"] for path, row in self.origins(space, preset, device=device).items()}
            for path, row in self.origins(space, preset, applied=True, device=device).items():
                if not row["deleted"]:
                    latest[(preset, path)] = row["source"]
        where = {"device": device} if device else {}
        items = [
            intake.Item(item.text, item.media_type, item.note, {**item.origin, **where, "previous": latest.get((item.origin["preset"], item.origin["path"]))})
            if item.origin
            else item
            for item in items
        ]
        budget = space.config["tell"]["worksheet_budget"]
        result = intake.tell_batch(space, items, channel="vacuum", budget=budget, client=client, sent_by=sent_by, gone=self.gone(space), newest=newest, rule_presets=rule_presets)
        self.close_replaced(space, frozenset(entry["receipt"]["source"] for entry in result["results"] if entry and entry["status"] == "stored"))
        return result

    def share(self) -> None:
        """One round of sharing: what each device's own space says about a shared space's project goes there, if it changed,
        as far as the device shares it."""
        with self._sharing:
            try:
                with self.gate:
                    self._forget_decided()
                for device in self.devices.all():
                    for space in device.spaces:
                        if self.not_shared(device, space) is None:
                            with self.gate:
                                self._share(device, self.instance.space(space))
            except ReadOnly:
                return
            except Exception:
                log.exception("sharing failed")

    def _forget_decided(self) -> None:
        """Drops what was decided about claims, and for devices, that are gone."""
        devices = {device.id: device for device in self.devices.all()}
        for device in self.sharing.devices():
            if device not in devices:
                self.sharing.forget(device, None)
            elif own := devices[device].space:
                self.sharing.forget(device, lambda claims, own=own: sharing.known(self.index(self.instance.space(own)), claims))

    def not_shared(self, device: Device, space: str) -> str | None:
        """Why what a device knows doesn't go to a shared space however it's set to share with it, or None if it does."""
        if offer := self._offered(device).get(space):
            return offer.refused
        user, name = self.users.get(device.user), self.instance.spaces().get(space)
        if user is None or name is None or device.space is None or self.devices.kind(space) != "shared":
            return "it isn't a shared space of this device's"
        if TELL not in device.spaces.get(space, ()):
            return f"{device.label} can't tell in {name}"
        if not user.may(TELL, space):
            return f"{user.name} can't tell in {name}"
        if self.instance.space(space).team:
            return f"{name} is a team's space"
        if any(space in other.spaces for other in self.users.all() if other.id != user.id):
            return f"other people have a role in {name}"
        return None

    def _share(self, device: Device, space: Space) -> None:
        mode, decided = self.sharing.applies(device.id, space.id, space.name), self.sharing.decided(device.id, space.id)
        if mode == sharing.OFF:
            return
        found = sharing.without_secrets(space, self.on_page(device, space).sorted(mode, decided).shared)
        error = self.shared(device, space, sharing.source(sharing.written(found), sharing.changed(found)))
        self._noted(device, space, error)
        if error is None:
            self.sharing.sent(device.id, space.id, found, decided)

    def _send(self, offer: Offer, send: Send) -> None:
        """Shares what the device that knowr runs on knows with a space that a linked knowr keeps, if that isn't there yet.
        What the other knowr can't take now is sent again later."""
        here = self.devices.here()
        if here is None or here.space is None or offer.refused:
            return
        try:
            self.gate.check()
            mode, decided = self.sharing.applies(here.id, offer.id, offer.name), self.sharing.decided(here.id, offer.id)
            if mode == sharing.OFF:
                return
            own = self.instance.space(here.space)
            found = self.on_page(here, offer).sorted(mode, decided).shared
            text = sharing.written(found)
            text = personal.redact(text, [hit for hit in personal.find(text) if hit.kind in offer.redact])
            if not text and offer.has is None:
                return
            as_of = own.repo.run("log", "-1", "--format=%cI", changes.MAIN).strip()
            key, refused = (here.id, offer.id, sharing.LINKED), self._refused.get((here.id, offer.id))
            if self._shared.get(key) == (text, offer.has, refused and as_of):
                return
            try:
                send({"text": text, "modified_at": sharing.changed(found), "as_of": as_of})
                error = None
            except ServiceError as answer:
                if answer.status == 429 or answer.status >= 500:
                    return
                error = str(answer)
            with self.gate:
                self._noted(here, offer, error)
                if error is None:
                    self.sharing.sent(here.id, offer.id, found, decided)
                self._shared[key] = (text, offer.has, error and as_of)
        except (ReadOnly, files.FileError):
            return

    def receive(self, device: Device, space: Space, text: str, modified: str | None, as_of: str) -> None:
        """Takes in what a device with a knowr of its own shares with a space. as_of says when its own space last changed: a
        version from before the one that's there, such as from a restored backup, is refused."""
        with self._sharing:
            if why := self.not_shared(device, space.id):
                raise ApiError(403, f"nothing is shared with {space.name}, since {why}")
            before = self.origins(space, sharing.PRESET, device=None if device.here else device.id).get(sharing.LINKED)
            if before and datetime.fromisoformat(as_of) < datetime.fromisoformat(before["as_of"]):
                raise ApiError(409, f"{device.label} shared something newer with {space.name} already; if it was restored from a backup, it's shared again once its own space changes")
            if error := self.shared(device, space, sharing.source(text, modified, path=sharing.LINKED, as_of=as_of)):
                raise ApiError(409, error)

    def _noted(self, device: Device, space: Space | Offer, error: str | None) -> None:
        """Keeps why a space didn't take what a device's page says, or that it did."""
        if error is None:
            self._refused.pop((device.id, space.id), None)
        elif self._refused.get((device.id, space.id)) != error:
            log.warning("sharing with space %s: %s", space.name, error)
            self._refused[device.id, space.id] = error

    def sharing_problems(self) -> list[str]:
        """What keeps devices from sharing, for the Health page. What a person rejected isn't a problem."""
        names = self.instance.spaces() | {offer.id: offer.name for offer in self.links.offers()}
        return [f"Sharing with {names[space]}: {error}" for (_, space), error in list(self._refused.items()) if space in names and error != intake.DECLINED]

    def on_page(self, device: Device, space: Space | Offer, project: str | None = None) -> sharing.Page:
        """What a device's own space says about a shared space's project, or another, less what looks like a secret there, or
        for a space that a linked knowr keeps, here."""
        own = self.instance.space(device.space)
        page = sharing.on_page(self.index(own), project or space.name)
        return replace(page, claims=sharing.without_secrets(space if isinstance(space, Space) else own, page.claims))

    def _would_share(self, device: Device, space: Space, name: str) -> list[sharing.Shared]:
        """What a device would share by itself with a space that had this name once its user says yes, and hasn't yet."""
        if self.sharing.mode(device.id, space.id) != sharing.AUTOMATIC or self.not_shared(device, space.id) is not None:
            return []
        return self._unshared(device, space, name)

    def _agree(self, device: Device, space: Space | Offer) -> None:
        """Takes what a device's user did as a yes to sharing with a space by itself, if that's how it shares, and it can."""
        if self.sharing.mode(device.id, space.id) == sharing.AUTOMATIC and self.not_shared(device, space.id) is None:
            self.sharing.agree(device.id, space.id, space.name)

    def _offered(self, device: Device) -> dict[str, Offer]:
        """The shared spaces that linked knowrs give a device, by ID, which only the one that knowr runs on has."""
        return {offer.id: offer for offer in self.links.offers()} if device.here else {}

    def _unshared(self, device: Device, space: Space | Offer, name: str) -> list[sharing.Shared]:
        """What on a device's page about a project, by its name, a space would get by itself, and hasn't yet."""
        decided = self.sharing.decided(device.id, space.id)
        return [claim for claim in self.on_page(device, space, name).sorted(sharing.AUTOMATIC, decided).shared if decided.shared.get(claim.id) != claim.sha256]

    def sharing_with(self, user: User) -> dict:
        """How each of a user's devices shares with each shared space that it gets: what's shared, what waits for them, and
        what's kept back."""
        names, found = self.instance.spaces(), []
        for device in self.devices.all():
            for space in device.spaces if device.user == user.id else ():
                if space in names and self.devices.kind(space) == "shared":
                    found.append(self._sharing_with(device, self.instance.space(space)))
            if device.user == user.id:
                found += [self._sharing_with(device, offer) for offer in self._offered(device).values()]
        return {"default": self._shares_by_default(), "sharing": sorted(found, key=lambda one: (one["space"], one["device"]))}

    def _sharing_with(self, device: Device, space: Space | Offer) -> dict:
        mode, decided, why = self.sharing.mode(device.id, space.id), self.sharing.decided(device.id, space.id), self.not_shared(device, space.id)
        applies = self.sharing.applies(device.id, space.id, space.name)
        page = self.on_page(device, space).sorted(applies, decided) if why is None else sharing.Sorted([], [], [])
        shown = lambda claim: {"claim": claim.id, "page": claim.page, "text": claim.line.removeprefix("- "), "sha256": claim.sha256}
        return {
            "device": device.label, "device_id": device.id, "here": device.here, "space": space.name, "space_id": space.id, "kept_on": space.kept_on if isinstance(space, Offer) else None, "linked": self._has_link(device), "mode": mode, "set": decided.mode is not None, "asks_once": applies != mode, "not_shared": why,
            "problem": self._refused.get((device.id, space.id)), "shared": [shown(claim) for claim in page.shared],
            "waiting": [{**shown(claim), "before": [one.line.removeprefix("- ") for one in before]} for claim, before in page.waiting], "kept_back": [shown(claim) for claim in page.kept],
        }  # fmt: skip

    def set_sharing(self, device: Device, which: str, mode: str | None, confirmed: bool) -> dict:
        """Has a device share with a shared space of its this way, or with no mode, as by default. Setting it to share by
        itself is a yes to that, so unless it's confirmed, one that would share more is refused, with what."""
        space = self._shares_with(device, which)
        before, after = self.sharing.applies(device.id, space.id, space.name), mode or self._shares_by_default()
        if after == sharing.AUTOMATIC != before and not confirmed and self.not_shared(device, space.id) is None:
            _confirm([(device, space.name, self._unshared(device, space, space.name))])
        self.sharing.set_mode(device.id, space.id, mode)
        self._agree(device, space)
        return self._sharing_with(device, space)

    def decide_sharing(self, device: Device, which: str, share: Mapping[str, str], keep: Collection[str]) -> dict:
        """Shares claims on a device's page about a space's project, by their IDs, each with the SHA-256 of what the person
        saw, or keeps them back. Sharing the last of what waits is a yes to sharing with the space by itself, if that's how
        the device shares."""
        space = self._shares_with(device, which)
        page = self.on_page(device, space)
        there = {claim.id: claim.sha256 for claim in page.claims}
        for claim in (*share, *keep):
            if claim not in there:
                raise ApiError(404, f"{device.label} has no claim {claim} about {space.name}")
        if changed := [claim for claim, sha256 in share.items() if there[claim] != sha256]:
            raise ApiError(409, f"{', '.join(changed)} changed since you looked; look again")
        waits = lambda: {claim.id for claim, _ in page.sorted(self.sharing.applies(device.id, space.id, space.name), self.sharing.decided(device.id, space.id)).waiting}
        waited = waits()
        self.sharing.share(device.id, space.id, share)
        self.sharing.keep(device.id, space.id, keep)
        if waited & share.keys() and not waits():
            self._agree(device, space)
        return self._sharing_with(device, space)

    def _shares_with(self, device: Device, which: str) -> Space | Offer:
        """The shared space with this name or ID that a device gets. One that's kept here comes first."""
        names = self.instance.spaces()
        space = next((space for space in device.spaces if which in (space, names.get(space)) and self.devices.kind(space) == "shared"), None)
        if space:
            return self.instance.space(space)
        offer = next((offer for offer in self._offered(device).values() if which in (offer.id, offer.name)), None)
        if offer is None:
            raise SpaceError(f"{device.label} gets no shared space named {which!r}")
        return offer

    def shared(self, device: Device, space: Space, item: intake.Item) -> str | None:
        """Takes in what a device's page about a space's project says now, unless that's what's there already, or a person
        rejected it since then. Returns why the space doesn't have it, or None if it does."""
        at, path = None if device.here else device.id, item.origin["path"]
        file, key = (sharing.PRESET, path), (device.id, space.id, path)
        before = self.origins(space, sharing.PRESET, device=at).get(path)
        state = (item.text, before and before["source"], str(space.approvals.get("personal_data")))
        if self._shared.get(key) == state or (item.origin.get("deleted") and (before is None or before["deleted"])):
            return None
        applied = self.origins(space, sharing.PRESET, applied=True, device=at).get(path)
        origin = {**item.origin, **({"device": at} if at else {}), "previous": applied["source"] if applied and not applied["deleted"] else None}
        since = datetime.fromisoformat(before["received_at"]) if before else None
        declined = {text for text, when in changes.rejected(space.repo, (*file, at or "")).items() if since is None or datetime.fromisoformat(when) >= since}
        result = intake.tell_batch(
            space, [replace(item, origin=origin)], channel="share", budget=space.config["tell"]["worksheet_budget"], client=sharing.CLIENT,
            sent_by={"user_id": device.user, "device_id": device.id}, newest={file: before["source"] if before else ""}, declined=declined,
        )  # fmt: skip
        [found] = result["results"]
        if found["status"] == "stored":
            self.close_replaced(space, frozenset([found["receipt"]["source"]]))
            self.refresh(space)
            self.logs.did("share", space=space, sources=[found["receipt"]["source"]], changes=result["changes"], targets=[device.id, device.label])
        if found["status"] == "rejected":
            return found["error"]
        self._shared[key] = state
        return None

    def keep_sharing(self, stop: threading.Event, interval: float = links.EVERY) -> None:
        """Shares what changed and brings the copies of other knowrs' spaces up to date, now and then every interval, until
        stop is set."""
        while True:
            self.share()
            self.links.update()
            if stop.wait(interval):
                return

    def _sent_elsewhere(self, space: Space, items: list[intake.Item], device: str | None) -> dict[int, dict]:
        """The refusal for each file that another device already sends to a user's or shared space, by its place among
        the items. A record that a file is gone is never refused."""
        if self.devices.kind(space.id) == "device":
            return {}
        others = [other for other in self.devices.all() if (None if other.here else other.id) != device]
        found: dict[int, dict] = {}
        for preset in {item.origin["preset"] for item in items if item.origin}:
            for other in others:
                rows = self.origins(space, preset, device=None if other.here else other.id)
                for at, item in enumerate(items):
                    if item.origin and item.origin["preset"] == preset and not item.origin.get("deleted") and (row := rows.get(item.origin["path"])) and not row["deleted"]:
                        error = f"{other.label} already sends {row['path']} to {space.name}, where a file comes from one device"
                        found[at] = {"status": "rejected", "reason": vacuum.OTHER_DEVICE, "error": error, "problems": []}
        return found

    def gone(self, space: Space) -> frozenset[str]:
        """The stored sources from files whose latest source records that they're gone."""
        with self.index(space).reading() as snapshot:
            places = snapshot.con.execute("SELECT DISTINCT origin_preset, origin_device FROM raw_source WHERE origin_deleted").fetchall()
            rows = snapshot.con.execute("SELECT path, origin_preset, origin_path, origin_device FROM raw_source WHERE origin_path IS NOT NULL").fetchall()
        found = {(preset, path, device) for preset, device in places for path, row in self.origins(space, preset, device=device).items() if row["deleted"]}
        return frozenset(source for source, *file in rows if tuple(file) in found)

    def check_collected(self) -> int:
        """When the vacuum's list has changed, records each file it had and no longer has, or that it gives another
        space, as deleted, and removes the claims that came only from them, unless the space keeps them. Returns how many
        claims that removed. A list that names a space it can't send to changes nothing until it's fixed."""
        with self._collecting:
            change = settings.vacuum_change(self.instance)
            if change is None:
                return 0
            before, now, text = change
            if self.unsendable(now):
                return 0
            removed = sum(self._uncollect(space, left) for space, left in self.leaving(before, now))
            settings.vacuum_known(self.instance, text)
            return removed

    def leaving(self, before: vacuum.VacuumFile, now: vacuum.VacuumFile) -> list[tuple[Space, list[dict]]]:
        """The origins of the files that go from each space when the vacuum's list changes, once for a space that the list
        names in two ways."""
        found: dict[str, tuple[Space, list[dict]]] = {}
        for given in dict.fromkeys(["", *(name for folder in before.folders for name, _ in folder.spaces)]):
            space = self.vacuum_space(given or before.space) if before.folders else None
            left = [
                {**row, "preset": preset}
                for preset in sorted({folder.origin_preset for folder in before.folders} if space else ())
                for path, row in self.origins(space, preset).items()
                if vacuum.goes_to(before.folders, preset, path) == given and not self._stays(space, vacuum.goes_to(now.folders, preset, path), now.space)
            ]
            if space and left:
                found.setdefault(space.id, (space, []))[1].extend(left)
        return list(found.values())

    def losing(self, before: vacuum.VacuumFile, now: vacuum.VacuumFile) -> list[str]:
        """How many claims go from each space when the vacuum's list changes, for the page that changes it."""
        found = []
        for space, left in self.leaving(before, now):
            count = self._backed_only_by(space, left) if space.config["tell"]["uncollected"] == "remove" else 0
            if count:
                found.append(f"{plural(count, 'claim')} in {space.name} will be removed, since the files {'it' if count == 1 else 'they'} came from won't go there anymore. You can undo that in Recent.")
        return found

    def _backed_only_by(self, space: Space, left: list[dict]) -> int:
        """How many claims have only sources from files that are gone, or that leave now, with at least one of those."""
        files, gone = {(row["preset"], row["path"]) for row in left}, self.gone(space)
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute("SELECT path, origin_preset, origin_path FROM raw_source WHERE origin_device IS NULL AND origin_path IS NOT NULL").fetchall()
            leaving = [source for source, *file in rows if tuple(file) in files]
            [found] = snapshot.con.execute(
                "SELECT count(*) FROM (SELECT claim_id FROM claim_source GROUP BY claim_id HAVING bool_and(list_contains(?, raw_path)) AND bool_or(list_contains(?, raw_path)))",
                [[*gone, *leaving], leaving],
            ).fetchone()
        return found

    def _stays(self, space: Space, now: str | None, rest: str | None) -> bool:
        """Whether a file stays in the space it's in, when the vacuum's list now gives it this one, or None if it's no
        longer read. rest is the space of the files that the list gives no other."""
        if now is None:
            return False
        other = self.vacuum_space(now or rest)
        return other is not None and other.id == space.id

    def vacuum_space(self, which: str | None) -> Space | None:
        """The space that a vacuum.yaml names, or if it names none, the own space of the device that knowr runs on. None if
        there's no such space."""
        here = self.devices.here()
        own = {"device": here.space, "user": self.devices.user_space(here.user)} if here else {}
        with contextlib.suppress(SpaceError):
            return self.instance.space(own.get(which or "device", which) or "")
        return None

    def vacuum_sends(self) -> list[str]:
        """The names of the spaces that the vacuum on knowr's own device can send to."""
        return [name for space, name in self.instance.spaces().items() if self._sends(space)]

    def _sends(self, space: str) -> bool:
        """Whether that vacuum can send to a space: its device, its client if it has one, and its user all can."""
        here = self.devices.here()
        if here is None:
            return True
        user = self.users.get(here.user)
        clients = [client for client in self.clients.all() if client.type == VACUUM and client.id in here.clients]
        return user is not None and user.may(VACUUM, space) and TELL in here.gets().get(space, ()) and (not clients or any(VACUUM in client.given(space) for client in clients))

    def unsendable(self, listed: vacuum.VacuumFile) -> str | None:
        """Why the vacuum can't send to one of the spaces that its list names, or None if it can send to all of them."""
        named = [listed.space, *(name for folder in listed.folders for name, _ in folder.spaces)] if listed.folders else []
        for which in named:
            space = self.vacuum_space(which)
            if space is None:
                return f"there's no space named {which!r}" if which else "choose the space it sends to"
            if not self._sends(space.id):
                here = self.devices.here()
                lacking = here and TELL not in here.gets().get(space.id, ())
                return _lacking(here, space, VACUUM) if lacking else f"the vacuum on {here.label if here else 'this device'} can't send to {space.name}"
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

    def close_gone(self, space: Space) -> None:
        """Closes the queued defrags and checks whose claims or pages have gone since."""
        if closed := defrag.close_gone(space, self.index(space)):
            log.info("closed: space %s: %s: nothing left to look at", space.name, ", ".join(closed))
            self.logs.did("clean", "gone", space=space, changes=closed)
            self.refresh(space)

    def worksheet(self, space: Space, change: str | None) -> dict:
        if change is not None:
            self.close_gone(space)
        sheet = distill.worksheet(self.index(space), self.worksheets, change, self.shared_projects(space))
        if sheet is None:
            return {"schema": "knowr.distill/0", "status": "idle", "queued": 0}
        return sheet.document

    def shared_projects(self, space: Space) -> list[str]:
        """The projects that a device's own space shares what it knows about, by the names of the shared spaces."""
        device = self.devices.of_space(space.id)
        if device is None:
            return []
        names = {found: name for found, name in self.instance.spaces().items() if self.not_shared(device, found) is None} | {offer.id: offer.name for offer in self._offered(device).values()}
        return sorted({name for found, name in names.items() if self.sharing.mode(device.id, found) != sharing.OFF})

    def submit(self, space: Space, submission: dict, agent: str | None) -> dict:
        worksheet_id = submission.get("worksheet")
        if not isinstance(worksheet_id, str):
            raise ApiError(400, "worksheet is required, as the worksheet's ID")
        result = distill.submit(space, self.index(space), self.worksheets, worksheet_id, submission, agent)
        if self.runs(space).stage is not None and result["status"] != "invalid":
            try:
                self.defrag(space, wait=True)
            except Exception:
                log.exception("going on with the defrag of space %s failed", space.name)
        return result

    def erase(self, space: Space, source: str, key: str, name: str) -> dict:
        """Erases a source for good, as erase.preview() showed it."""
        if self.health.distilling(space.id):
            raise ApiError(409, "a change is being distilled, and what the model answers can quote its source; pause distilling or wait for it to finish, then try again")
        result = erase.erase(space, source, key, name, self.index(space).rebuild, self.instance.failed_runs, self.not_shared_now(space))
        self.worksheets.forget(space.id)
        return result

    def not_shared_now(self, space: Space) -> list[changes.File]:
        """The devices' pages that a space has and that aren't shared with it any more. What a device's own knowr shares is
        set there, so that's over only once the device can't share here, or has no link."""
        with self.index(space).reading() as snapshot:
            rows = snapshot.con.execute("SELECT DISTINCT origin_path, origin_device FROM raw_source WHERE origin_preset = ?", [sharing.PRESET]).fetchall()
        here, found = self.devices.here(), []
        for path, at in rows:
            device = next((one for one in self.devices.all() if one.id == at), None) if at else here
            shares = device is not None and self.not_shared(device, space.id) is None and (self._has_link(device) if path == sharing.LINKED else self.sharing.mode(device.id, space.id) != sharing.OFF)
            if not shares:
                found.append((sharing.PRESET, path, at or ""))
        return found

    def _has_link(self, device: Device) -> bool:
        """Whether a knowr on this device links to this one."""
        return any(client.type == "link" and client.id in device.clients for client in self.clients.all())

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
            try:
                with self.gate:
                    self.finish_erasing(space)
                    self.close_replaced(space)
            except ReadOnly:
                pass
            except Exception:
                log.exception("dropping replaced sources in space %s failed", space.name)
            self.refresh(space)
        self.activity.catch_up()
        self.search.wake()

    def instructions(self, caller: Caller, spaces: bool = True) -> str:
        """The MCP server instructions for what the caller may do, then one summary line for each space it can read,
        and each copy, unless `spaces` is off."""
        lines, found = [], []
        if spaces:
            found = [(name, lambda name=name: self.index(self.instance.space(name))) for space, name in self.instance.spaces().items() if caller.may(ASK, space) or caller.may(VIEW, space)]
            found += [(copy.index.space.name, lambda copy=copy: copy.index) for copy in self.copies(caller)]
        for name, index in found:
            try:
                line = summary(index())
            except Exception:
                log.exception("summarizing space %s failed", name)
                continue
            if line:
                lines.append(line)
        text = " ".join([INSTRUCTIONS, *(more for need, more in MORE.items() if caller.may_somewhere(need))])
        return text + ("\n\n" + "\n".join(lines) if lines else "")

    def spaces(self, caller: Caller) -> list[dict]:
        """The spaces the caller can reach, each with its kind, and the device whose own it is."""
        result = []
        for space, name in self.instance.spaces().items():
            if caller.reaches(space):
                config = self.instance.space(space).config
                device = self.devices.of_space(space)
                result.append({"id": space, "name": name, "description": " ".join(config["description"].split()), "kind": self.devices.kind(space), "device": device.label if device else None})
                if caller.client and caller.client.type == "link" and caller.device and result[-1]["kind"] == "shared":
                    result[-1]["sharing"] = self._offer(caller.device, self.instance.space(space))
        return result

    def _offer(self, device: Device, space: Space) -> dict:
        """What a device with a knowr of its own needs to know to share with a space: why it can't, if so, the kinds of
        personal data that are redacted there, and the SHA-256 of what the space has from it."""
        chosen = space.approvals.get("personal_data") or {}
        last = self.origins(space, sharing.PRESET, device=None if device.here else device.id).get(sharing.LINKED)
        return {"refused": self.not_shared(device, space.id), "redact": [kind for kind in personal.KINDS if personal.mode(chosen, kind) != "allow"], "has": last["sha256"] if last and not last["deleted"] else None}

    def queued(self, state: dict, spaces: Iterable[str] | None = None) -> int:
        """How many changes a distill watcher has left, by what it reported: the queued ones in its space, or in every
        space it's sent, without the one it's on and those it gave up on. spaces, by ID, counts only the ones in those."""
        aside = {(item.get("space"), item.get("change")) for item in [state.get("working"), *(state.get("failures") or [])] if isinstance(item, dict)}
        count, picked = 0, self.picked()
        for space in self.instance.spaces():
            if state.get("space") in (None, space) and all(some is None or space in some for some in (spaces, picked)):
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
        are too old, and adds up the days of the access log that aren't yet. In read-only mode, only the last of these."""
        self.search.wake()
        with contextlib.suppress(ReadOnly), self.gate:
            self._keep_files()
        self.activity.catch_up()
        with contextlib.suppress(ReadOnly):
            for name in self.instance.space_names():
                with self.gate:
                    self._keep_space(name)

    def _keep_files(self) -> None:
        """Upkeep of what isn't in one space: old log files, new spaces' IDs, and what the vacuum no longer collects."""
        try:
            self.logs.expire()
        except OSError:
            log.exception("deleting old log files failed")
        self.instance.identify()
        try:
            self.check_collected()
        except Exception:
            log.exception("checking what the vacuum no longer collects failed")

    def _keep_space(self, name: str) -> None:
        """Upkeep of one space."""
        try:
            space = self.instance.space(name)
            self.finish_erasing(space)
            done = settle.upkeep(space, self.index(space))
        except Exception:
            log.exception("upkeep in space %s failed", name)
            return
        try:
            self.close_gone(space)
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
            if not checks["enabled"] or not self.distills(space.id):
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

    def runs(self, space: Space) -> defrag.Runs:
        return self._runs.setdefault(space.id, defrag.Runs())

    def fragmentation(self, space: Space) -> defrag.State:
        """The space's fragmentation and what a run would look at, worked out again when its index or settings change."""
        index = self.index(space)
        aside = self.health.set_aside(space.id)
        key = (self._stands(space)[0], aside)
        runs = self.runs(space)
        looked = runs.looked
        if looked is None or looked[0] != key:
            looked = runs.looked = (key, defrag.look(space, index, aside))
        return looked[1]

    def defragging(self, space: Space) -> dict:
        """The space's state, whether a run is under way, between stages included, and how many of the stage's changes are done."""
        state, runs = self.fragmentation(space), self.runs(space)
        return {**state.as_dict(), "running": state.open > 0 or runs.stage is not None, "done": max(0, runs.opened - state.open) if state.open else 0}

    def defrag(self, space: Space, wait: bool = False) -> list[dict]:
        """Opens changes for the next stage of a run that has any, and returns their receipts; with wait, a new run only
        starts when it's time."""
        with self._defragging:
            now = datetime.now().astimezone()
            if joined := distill.join_pages(space, self.index(space), self.worksheets):
                self.logs.did("distill", "submit", space=space, changes=joined)
                self.refresh(space)
            runs = self.runs(space)
            if wait:
                if not self.distills(space.id):
                    return []
                state = self.fragmentation(space)
                unread = state.fragmentation is None and state.claims > 1 and self.index(space).model() is not None
                if unread or state.open or (runs.stage is None and not defrag.due(state, runs.ran, now)):
                    return []
            receipts, runs.stage = defrag.run(space, self.index(space), runs.stage or 0, aside=self.health.set_aside(space.id))
            runs.ran = now
            if receipts:
                runs.opened = len(receipts)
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
        self.links.close()
        with self._lock:
            for index in self._indexes.values():
                index.close()
            self._indexes.clear()


def _with_spaces(state: dict, spaces: Mapping[str, str]) -> dict:
    """A watcher's report, with each space it names put as spaces says."""

    def put(item: Any) -> Any:
        return {**item, "space": spaces.get(item["space"], item["space"])} if isinstance(item, dict) and isinstance(item.get("space"), str) else item

    return {name: [put(item) for item in value] if name in ("failures", "runs") and isinstance(value, list) else put(value) for name, value in put(state).items()}


def _confirm(found: Iterable[tuple[Device, str, Sequence[sharing.Shared]]]) -> None:
    """Refuses a change until it's confirmed if devices of whoever wants it would share these claims with spaces of these
    names by themselves."""
    lines = []
    for device, name, claims in found:
        if claims:
            many = "1 claim that isn't shared yet goes" if len(claims) == 1 else f"{len(claims)} claims that aren't shared yet go"
            lines += [f"{many} from {device.label} to {name}, and what's added later goes there without asking you:", *(claim.line for claim in claims)]
    if lines:
        raise settings.SettingsError(409, "confirm this change first", lines)


def _lacking(device: Device, space: Space, permission: str) -> str:
    """What a device can't do in a space that it has, which a permission needs, and the command that lets it."""
    has, needs = device.gets().get(space.id, ()), needed(permission)
    if space.id in device.only_asks and set(needs) <= set(device.spaces[space.id]):
        return f"{device.label} doesn't share with {space.name} by itself, so what's on it can only ask there; to change that, run knowr sharing set automatic --device {device.name or device.id} --space {space.name}"
    allow = " ".join(f"--allow {one}" for one in IN_SPACE if one in (*has, *needs))
    return f"{device.label} can't {' or '.join(one for one in needs if one not in has)} in {space.name}; to let it, run knowr device set {device.name or device.id} --space {space.name} {allow}"


def _taken(device: Device | None) -> str | None:
    """Why no other device can connect as this one, if it's the one that knowr runs on."""
    return f"{device.name} is the device that knowr runs on, so this one needs another name" if device and device.here else None


def check_files(instance: Instance, users: Users, clients: Clients, devices: Devices) -> None:
    """Reads the files knowr needs to start."""
    try:
        users.all()
        clients.all()
        devices.all()
        links.check(instance.root)
        sharing.check(instance.root)
        load_paused(instance.paused_file)
        configured_timezone(instance)
    except files.FileError as error:
        raise StartError(str(error)) from None
