"""What devices share with each other: the pages that go from a device's own space to a shared one, here or on a linked
knowr, who gets each shared space, and what the web UI and the commands show of it."""

import contextlib
import logging
import threading
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from datetime import datetime
from functools import partial
from typing import TYPE_CHECKING

from knowr import changes, files, sharing
from knowr.client import ServiceError
from knowr.clients import Client
from knowr.copies import CopyError, CopyIndex
from knowr.devices import ACCEPTED, DECLINED, OFFERED, Device
from knowr.gate import ReadOnly
from knowr.ids import new_id
from knowr.index import Index, local_time
from knowr.instance import Space, SpaceError
from knowr.links import Remote, Send
from knowr.permissions import ASK, IN_SPACE, LINK, SHARE, TELL
from knowr.shared import LINKED, PRESET, SharedSpace, digest, received
from knowr.sharing import AUTOMATIC, SharingError
from knowr.users import User

if TYPE_CHECKING:
    from knowr.service import Service

log = logging.getLogger("knowr.sharing")

KEPT = 64
"""How many devices' pages are kept in memory as they were last read."""
PAGES = """
SELECT p.path, p.title, p.kind, p.claims, p.changed, coalesce(list(DISTINCT r.origin_label) FILTER (r.origin_label IS NOT NULL), [])
FROM page p LEFT JOIN current_claim c ON c.page = p.path LEFT JOIN claim_source s ON s.claim_id = c.claim_id
LEFT JOIN raw_source r ON r.path = s.raw_path AND r.origin_preset = ? GROUP BY ALL ORDER BY p.path
"""


FROM = """
SELECT DISTINCT c.claim_id, c.page, c.text, c.valid_from, c.valid_until FROM current_claim c JOIN claim_source s ON s.claim_id = c.claim_id JOIN raw_source r ON r.path = s.raw_path
WHERE r.origin_device = ?
"""
UNREAD = "the device's own space can't be read; the service log says why"


class Exchange:
    """The pages that this knowr's devices share, and the shared spaces that they go to."""

    def __init__(self, service: "Service"):
        self._service = service
        self._refused: dict[tuple[str, str], str] = {}
        """Why a space doesn't have what a device shares with it now: a linked knowr didn't take it, or it can't be read."""
        self._read: dict[tuple[str, tuple[str, ...]], tuple[tuple, sharing.Found]] = {}
        self._round = threading.RLock()
        """Held while pages go to spaces, and while what's shared changes. The service takes its own lock inside it, so this
        one is never taken while that's held."""
        self._kept: dict[tuple[str, str], tuple[frozenset[str], str | None]] = {}
        """What a linked knowr was last told to keep of what a device shares with a space, by the claims' IDs, while the
        device's own space can't be read, and what tells what it had after that."""
        self._reading = threading.Lock()
        """Held while what was read is looked up or kept."""

    # Taking pages to spaces

    def gather(self) -> None:
        """One round of sharing: what each device's pages say now goes to the shared spaces that this knowr keeps. One that
        fails doesn't keep the others from it."""
        service = self._service
        with self._round:
            try:
                with service.gate:
                    self._tidy()
                for space in service.shared.all():
                    try:
                        with service.gate:
                            self._gather(space)
                    except ReadOnly:
                        raise
                    except Exception:
                        log.exception("sharing with %s failed", space.name)
            except ReadOnly:
                return
            except Exception:
                log.exception("sharing failed")

    def _gather(self, space: SharedSpace) -> None:
        """Takes what each device shares with a space there, and takes away what one that can't share any more did."""
        service, kept = self._service, set()
        for device in service.devices.all():
            if self._takes(device, space) is None:
                kept.add(device.id + LINKED)
            if self.not_shared(device, space.id) is None:
                kept.add(device.id)
                self._put(device, space)
            else:
                self._refused.pop((device.id, space.id), None)
        for key in set(service.shared.keys(space.id)) - kept:
            service.shared.put(space.id, key, [])
        self._fill(space)

    def _put(self, device: Device, space: SharedSpace) -> None:
        """Has a shared space have what a device's pages say now. If they can't be read, it keeps what it had of those that
        are still shared."""
        service, key = self._service, (device.id, space.id)
        decided = service.sharing.decided(*key)
        try:
            found = self._sorted(device, decided).shared
        except Exception:
            log.exception("what %s shares with %s can't be read", device.label, space.name)
            self._refused[key] = UNREAD
            if part := service.shared.parts(space.id).get(device.id):
                service.shared.put(space.id, device.id, sharing.without(part["pages"], decided), part["as_of"])
            return
        self._refused.pop(key, None)
        if service.shared.put(space.id, device.id, sharing.listed(found)):
            service.logs.did("share", space=space, claims=[claim.id for claim in found], targets=[device.id, device.label])
        service.sharing.sent(device.id, space.id, found, decided)

    def _tidy(self) -> None:
        """Drops what was decided about devices, spaces, and claims that are gone, and the pages picked for spaces that a
        device can't add to, and follows pages that were renamed. What the knowr on a device said to a space that its link
        no longer gets goes too, so it's offered again."""
        service = self._service
        for device in service.devices.all():
            gets = {space for link in self._links(device) for space in self._can_get(device, link)} if device.answers else set()
            for space in device.answers.keys() - gets:
                service.devices.answer(device.id, space, OFFERED)
            self._give_terms(device.id)
        devices = {device.id: device for device in service.devices.all()}
        kept, linked, accepted = service.shared.names(), bool(service.links.all()), service.links.accepted()
        for key, space in service.sharing.pairs():
            device = devices.get(key)
            if device is None or space not in kept and not (device.here and linked):
                service.sharing.forget(key, space)
                continue
            if not (self._can_add(device, space) if space in kept else space in accepted):
                service.sharing.lose(key, space)
            if device.space:
                try:
                    self._follow(device, space)
                except ReadOnly:
                    raise
                except Exception:
                    log.exception("the pages that %s shares can't be read", device.label)

    def _follow(self, device: Device, space: str) -> None:
        """Drops what was decided about claims and pages that are gone from a device's own space, and follows pages that were
        renamed."""
        service = self._service
        index, decided = service.index(service.instance.space(device.space)), service.sharing.decided(device.id, space)
        service.sharing.forget_claims(device.id, space, lambda claims: sharing.known(index, claims))
        self._relocate(device, space)
        for page, went in sharing.gone(index, decided.pages).items():
            if len(went) == 1 and self._all_shared(device, decided, went[0]):
                service.sharing.moved(device.id, space, page, went[0])

    def _relocate(self, device: Device, space: str) -> None:
        """Has the pages to pick again be where what was on them is now."""
        if device.space:
            index = self._service.index(self._service.instance.space(device.space))
            self._service.sharing.relocate(device.id, space, partial(sharing.now, index))

    def _give_terms(self, which: str) -> None:
        """Has a device's terms be for the spaces that the knowr on it can share with now."""
        device = self._service.devices.get(which)
        spaces = {space.id for space in self._service.shared.all() if self._takes(device, space) is None}
        if spaces != device.terms.keys():
            self._service.devices.shares(device.id, spaces)

    def _can_add(self, device: Device, space: str) -> bool:
        """Whether a device can add to a space that's kept here, and its user too."""
        kept = self._service.shared.find(space)
        return kept is not None and space in device.spaces and self._read_only(device, kept) is None

    def _all_shared(self, device: Device, decided: sharing.Decided, page: str) -> bool:
        """Whether everything on a page is shared already, or was kept back."""
        found = self._found(device, (page,))
        return bool(found.claims) and all(claim.id in decided.kept or ((got := decided.shared.get(claim.id)) and got.sha256 == claim.got.sha256) for claim in found.claims)

    def _fill(self, space: SharedSpace) -> dict:
        """Brings a space's index up to date with what devices share there, and returns all of it as a copy."""
        service = self._service
        users = {user.id: user.name for user in service.users.all()}
        here = service.devices.here()
        assert here is not None
        return service.shared.gather(space, here, {device.id: (device.label, users.get(device.user, device.user)) for device in service.devices.all(removed=True)})

    def index(self, space: SharedSpace) -> CopyIndex:
        """A space's index, filled if it's empty."""
        index = self._service.shared.index(space.id)
        if index.etag is None:
            with self._round:
                self._fill(space)
        return index

    def copy(self, space: SharedSpace, device: Device | None) -> dict:
        """What a space has, as the copy that the knowr on a device gets."""
        with self._round:
            copy = self._fill(space)
        return copy | ({"for": device.id + LINKED} if device else {})

    def send(self, remote: Remote, send: Send) -> str | None:
        """Shares the pages of the device that knowr runs on with a space that a linked knowr keeps, if it doesn't have them
        as they are now, and returns what tells what it has after that. What it can't take now is sent again later. Once
        that one refuses the device's pages, or did since they were picked, they have to be picked again."""
        service, here = self._service, self._service.devices.here()
        if here is None or here.space is None:
            return remote.has
        key = (here.id, remote.id)
        try:
            service.gate.check()
            decided = service.sharing.decided(*key)
            if remote.refused or (decided.pages or decided.asked) and not decided.has_term(remote.term):
                self.left(remote.id)
                decided = service.sharing.decided(*key)
            elif remote.term in decided.asked:
                with service.gate:
                    service.sharing.given(*key, remote.term)
                decided = service.sharing.decided(*key)
        except (ReadOnly, files.FileError):
            return remote.has
        if remote.refused:
            return remote.has
        try:
            as_of = service.instance.space(here.space).repo.run("log", "-1", "--format=%cI", changes.MAIN).strip()
            found = self._sorted(here, decided).shared
        except Exception:
            log.exception("what %s shares with %s can't be read", here.label, remote.name)
            self._refused[key] = UNREAD
            return self._send_less(key, remote, decided, send)
        pages = sharing.listed(found)
        has = digest(pages) if pages else None
        ask = {"next_term": decided.asked[-1]} if decided.asked else {}
        if has != remote.has or ask:
            try:
                send({"pages": pages, "as_of": as_of, "term": remote.term, **ask})
            except ServiceError as answer:
                if not answer.passes:
                    self._refused[key] = str(answer)
                elif self._refused.get(key) == UNREAD:
                    del self._refused[key]
                return remote.has
        self._refused.pop(key, None)
        if ask:
            service.links.renewed(remote.id, ask["next_term"])
        with contextlib.suppress(ReadOnly), service.gate:
            service.sharing.sent(*key, found, decided)
            if ask:
                service.sharing.given(*key, ask["next_term"])
        return has

    def _send_less(self, key: tuple[str, str], remote: Remote, decided: sharing.Decided, send: Send) -> str | None:
        """Has a linked knowr take out what a device no longer shares with a space, while the device's own space can't be
        read, and returns what tells what it has after that."""
        claims, ask = frozenset(decided.still()), {"next_term": decided.asked[-1]} if decided.asked else {}
        if not ask and (remote.has is None or self._kept.get(key) == (claims, remote.has)):
            return remote.has
        try:
            has = send({"only": sorted(claims), "term": remote.term, **ask}).get("has")
        except ServiceError as answer:
            log.info("%s couldn't be told what to take out of %s: %s", remote.kept_on or "a linked knowr", remote.name, answer)
            return remote.has
        self._kept[key] = (claims, has)
        if ask:
            self._service.links.renewed(remote.id, ask["next_term"])
            with contextlib.suppress(ReadOnly), self._service.gate:
                self._service.sharing.given(*key, ask["next_term"])
        return has

    def receive(self, device: Device, which: str, pages: list, as_of: str, term: str | None, next_term: str | None = None) -> SharedSpace:
        """Takes in the pages that the knowr on a device shares with a space for this term, in place of those it shared
        before. The device's term is next_term from then on, if it asks for one. as_of says when its own space last changed:
        a version from before the one that's there, such as from a restored backup, only takes out what it doesn't have, and
        is refused if it has anything else. If the space can't take them in, it keeps those that it had."""
        service, key = self._service, device.id + LINKED
        with self._round:
            space = self._taking(device, which, term)
            before = service.shared.parts(space.id).get(key)
            try:
                shared = received(space, device, pages)
            except CopyError as error:
                raise SharingError(400, str(error)) from None
            taken = shared
            if before and before["as_of"] and datetime.fromisoformat(as_of) < datetime.fromisoformat(before["as_of"]):
                taken, as_of = sharing.older(before["pages"], shared), before["as_of"]
            service.shared.put(space.id, key, taken, as_of)
            try:
                self._fill(space)
            except Exception:
                service.shared.put(space.id, key, before["pages"] if before else [], before and before["as_of"])
                raise
            if next_term:
                service.devices.renew(device.id, space.id, next_term)
        if taken != shared:
            raise SharingError(409, f"{device.label} shared something newer with {space.name} already; if it was restored from a backup, it's shared again once its own space changes")
        return space

    def keep_only(self, device: Device, which: str, claims: Collection[str], term: str | None, next_term: str | None = None) -> SharedSpace:
        """Takes out all that the knowr on a device shared with a space but these claims, by their IDs. The device's term is
        next_term from then on, if it asks for one."""
        service, key = self._service, device.id + LINKED
        with self._round:
            space = self._taking(device, which, term)
            if before := service.shared.parts(space.id).get(key):
                service.shared.put(space.id, key, sharing.only(before["pages"], set(claims).__contains__), before["as_of"])
                self._fill(space)
            if next_term:
                service.devices.renew(device.id, space.id, next_term)
        return space

    def _taking(self, device: Device, which: str, term: str | None) -> SharedSpace:
        """The shared space with this ID, if the knowr on a device can share with it now, and for this term."""
        space = self._service.shared.find(which)
        if space is None:
            raise SharingError(409, "devices share no pages with this space")
        now = next((one for one in self._service.devices.all() if one.id == device.id), None)
        if why := (self._takes(now, space) if now else f"{device.label} was removed"):
            raise SharingError(403, f"nothing is shared with {space.name}, since {why}")
        if term != now.terms.get(space.id):
            raise SharingError(409, f"what {device.label} may do in {space.name} changed")
        return space

    def left(self, space: str, leaving: bool = False) -> None:
        """Forgets the pages that the device that knowr runs on shared with a space, which a linked knowr no longer lets it.
        With leaving, someone here left the space, so all that was decided about it goes."""
        here, decided = self._service.devices.here(), self._service.sharing
        if here:
            self._refused.pop((here.id, space), None)
            with contextlib.suppress(ReadOnly), self._service.gate:
                (decided.forget if leaving else decided.lose)(here.id, space)

    # Who can share what

    def not_shared(self, device: Device, space: str) -> str | None:
        """Why the pages in a device's own space here can't go to a shared space, or None if they can."""
        if remote := self._remotes(device).get(space):
            return remote.refused
        found = self._service.shared.find(space)
        if found is None or space not in device.spaces or device.space is None:
            return "it isn't a shared space of this device's"
        return self._read_only(device, found)

    def _takes(self, device: Device, space: SharedSpace) -> str | None:
        """Why the knowr on a device can't share with a space, or None if it can."""
        if space.id not in device.spaces or not self._links(device):
            return "it isn't a shared space of this device's"
        if not device.accepted(space.id):
            return f"{device.label} hasn't accepted it"
        if not any(SHARE in link.given(space.id) for link in self._links(device)):
            return f"the link on {device.label} can't share there"
        return self._read_only(device, space)

    def _read_only(self, device: Device, space: SharedSpace) -> str | None:
        user = self._service.users.get(device.user)
        if TELL not in device.spaces[space.id]:
            return f"it's read only for {device.label}"
        if user is None or not user.may(TELL, space.id):
            return f"{user.name if user else device.user} can't add to {space.name}"
        return None

    def _remotes(self, device: Device) -> dict[str, Remote]:
        """The shared spaces of linked knowrs, by ID, which only the device that knowr runs on has."""
        return {remote.id: remote for remote in self._service.links.remotes()} if device.here else {}

    def has_link(self, device: Device) -> bool:
        """Whether there's a knowr on this device that links to this one, even if its token has expired."""
        return any(client.type == LINK and client.id in device.clients for client in self._service.clients.all())

    def _links(self, device: Device) -> list[Client]:
        """The clients that the knowr on a device links to this one with, whose tokens work."""
        now = datetime.now().astimezone()
        return [client for client in self._service.clients.all() if client.type == LINK and client.id in device.clients and not client.expired(now)]

    def _can_get(self, device: Device, link: Client) -> dict[str, list[str]]:
        """The spaces that this device's knowr can get over a link, each with what its user's role allows of what the device
        can do there."""
        user = self._service.users.get(device.user)
        allowed = {space: [permission for permission in permissions if user and user.may(permission, space)] for space, permissions in device.spaces.items() if link.given(space)}
        return {space: permissions for space, permissions in allowed.items() if ASK in permissions}

    def offered(self, device: Device, link: Client) -> list[dict]:
        """The spaces that this device's knowr can accept, with how much is in each, and nothing of what it says."""
        service, here = self._service, self._service.devices.here()
        names, found = service.names(), []
        for space, permissions in self._can_get(device, link).items():
            if space in names and not device.accepted(space):
                try:
                    kept = service.shared.find(space)
                    index = self.index(kept) if kept else service.index(service.instance.space(space))
                    with index.reading() as snapshot:
                        pages, claims = snapshot.con.execute("SELECT count(*), coalesce(sum(claims), 0) FROM page").fetchone()
                        description = snapshot.config["description"]
                except Exception:
                    log.exception("what's in %s can't be read, so it isn't offered", names[space])
                    continue
                more = {"kind": service.devices.kind(space), "description": " ".join(description.split()), "kept_on": here.label if here else None}
                found.append({"id": space, "name": names[space], **more, "permissions": permissions, "pages": pages, "claims": int(claims), "answer": device.answers.get(space)})
        return found

    def unanswered(self, device: str) -> None:
        """Forgets what the knowr on a device said to being offered spaces, so it's offered each again, and takes out what it
        shared there."""
        service = self._service
        with self._round:
            service.devices.unanswered(device)
            shared = [space for space in service.shared.all() if service.shared.put(space.id, device + LINKED, [])]
            for space in shared:
                try:
                    self._fill(space)
                except Exception:
                    log.exception("%s couldn't be brought up to date", space.name)

    def answer(self, device: Device, link: Client, space: str, answer: str) -> str:
        """Keeps what the knowr on a device says to being offered a space: yes, no, or that nobody there has answered. Without
        a yes, what it shared there goes. One that came with a token that the link no longer has doesn't count."""
        service = self._service
        name = service.names().get(space)
        if name is None or space not in (self._can_get(device, link) if answer == ACCEPTED else device.spaces):
            raise SpaceError(f"there's no space named {space!r}")
        with self._round:
            if not any(one.id == link.id and one.sha256 == link.sha256 for one in service.clients.all()):
                raise SharingError(403, "this link has another token now")
            service.devices.answer(device.id, space, answer)
            if answer == ACCEPTED:
                self._give_terms(device.id)
            elif kept := service.shared.find(space):
                service.shared.put(kept.id, device.id + LINKED, [])
                self._fill(kept)
        return name

    def has(self, device: Device, space: SharedSpace) -> dict:
        """What the knowr on a device needs to know to share with a space: why it can't, if so, what tells whether the space
        has all that it shares, and the term that it can share for."""
        part = self._service.shared.parts(space.id).get(device.id + LINKED)
        return {"refused": self._takes(device, space), "has": digest(part["pages"]) if part else None, "term": device.terms.get(space.id)}

    # Reading a device's pages

    def _found(self, device: Device, pages: tuple[str, ...]) -> sharing.Found:
        """What's on these pages in a device's own space, read again only when that changed."""
        if not pages or device.space is None:
            return sharing.Found()
        service = self._service
        own = service.instance.space(device.space)
        index = service.index(own)
        with index.reading() as snapshot:
            (main,) = snapshot.con.execute("SELECT value FROM meta WHERE key = 'main'").fetchone()
        seen, key = (main, datetime.now().astimezone().date(), str(own.secret_rules)), (device.space, pages)
        with self._reading:
            held = self._read.get(key)
        if held is None or held[0] != seen:
            held = (seen, sharing.on_pages(own, index, pages))
            with self._reading:
                while len(self._read) >= KEPT:
                    self._read.pop(next(iter(self._read)))
                self._read[key] = held
        return held[1]

    def _sorted(self, device: Device, decided: sharing.Decided) -> sharing.Sorted:
        return self._found(device, decided.pages).sorted(decided.mode or self._service.sharing.default(), decided)

    # Changing what's shared

    def create(self, name: str, description: str | None, devices: Mapping[str, Sequence[str]], user: User) -> SharedSpace:
        """Makes a shared space, which this user manages, for the device that knowr runs on if it's theirs, and these others
        of theirs, by name or ID, each with its permissions."""
        service, here = self._service, self._service.devices.here()
        given = {service.devices.get(which, user.id).id: self._permissions(permissions) for which, permissions in devices.items()}
        if here and here.user == user.id:
            given[here.id] = IN_SPACE
        with self._round:
            space = service.shared.create(name, description)
            service.users.give(user.id, space.id, "manager")
            for device, permissions in given.items():
                service.devices.give(device, {space.id: permissions})
            self._fill(space)
        return space

    @staticmethod
    def _permissions(permissions: Sequence[str]) -> tuple[str, ...]:
        if ASK not in permissions or not set(permissions) <= set(IN_SPACE):
            raise SharingError(400, f"a device can {ASK} a shared space, or {ASK} and {TELL}")
        return tuple(one for one in IN_SPACE if one in permissions)

    def managed(self, which: str, user: User) -> SharedSpace:
        """The shared space with this name or ID, if this user manages it."""
        space = self._service.shared.find(which)
        if space is None or space.id not in user.spaces:
            raise SpaceError(f"there's no shared space named {which!r} that this knowr keeps")
        if user.spaces[space.id] != "manager":
            raise SharingError(403, f"only someone who manages {space.name} can change it")
        return space

    def change(self, space: SharedSpace, name: str | None, description: str | None) -> SharedSpace:
        """Gives a shared space another name or description."""
        with self._round:
            changed = self._service.shared.change(space.id, name, description)
            self._fill(changed)
        return changed

    def delete(self, space: SharedSpace) -> None:
        """Deletes a shared space. The pages stay where they came from."""
        service = self._service
        with self._round:
            for device in service.devices.all():
                if space.id in device.spaces:
                    service.devices.take(device.id, [space.id])
            for device, held in service.sharing.pairs():
                if held == space.id:
                    service.sharing.forget(device, held)
            service.users.take(space.id)
            service.shared.remove(space.id)

    def _shares_with(self, device: Device, which: str) -> tuple[str, str]:
        """The ID and name of the shared space with this name or ID that a device gets. One that's kept here comes first."""
        found = self._service.shared.find(which)
        if found and found.id in device.spaces:
            return found.id, found.name
        remote = next((remote for remote in self._remotes(device).values() if which == remote.id or which.casefold() == remote.name.casefold()), None)
        if remote is None:
            raise SpaceError(f"{device.label} gets no shared space named {which!r}")
        return remote.id, remote.name

    def _can_share(self, device: Device, which: str) -> tuple[str, str]:
        space, name = self._shares_with(device, which)
        if why := self.not_shared(device, space):
            raise SharingError(409, f"nothing from {device.label} can be shared with {name}: {why}")
        return space, name

    def preview(self, device: Device, pages: Sequence[str], which: str | None = None) -> dict:
        """What a space would get from these pages of a device's, with their subpages, exactly as it would get it, and how many
        claims stay out since something in them looks like a secret. which names the space, if there is one yet. kept_back marks
        a claim that was kept back from it, or that replaced one that was."""
        decided = self._service.sharing.decided(device.id, self._shares_with(device, which)[0]) if which else sharing.Decided()
        found = self._on(device, pages)
        kept = {claim.id for claim in found.sorted(sharing.OFF, decided).kept}
        listed: dict[str, dict] = {}
        for claim in found.claims:
            got = claim.got
            listed.setdefault(got.page, {"path": got.page, "title": got.title, "claims": []})["claims"].append({**_shown(claim), "kept_back": claim.id in kept})
        return {"device": device.label, "device_id": device.id, "pages": list(listed.values()), "secret": found.secret, "rules": found.rules}

    def _on(self, device: Device, pages: Sequence[str]) -> sharing.Found:
        """What's on these pages of a device's, which have to be there."""
        if device.space is None:
            raise SharingError(409, f"{device.label} has no space of its own yet")
        index = self._service.index(self._service.instance.space(device.space))
        if missing := sharing.gone(index, pages):
            raise SharingError(404, f"{device.label} has no page {next(iter(missing))} that can be shared")
        return self._found(device, tuple(dict.fromkeys(pages)))

    def add(self, device: Device, which: str, pages: Sequence[str], share: Mapping[str, str], keep: Collection[str]) -> dict:
        """Shares pages with a space. share has the SHA-256 of each claim that the person saw and wants there, and keep those
        that they don't. Everything on the pages has to be in one of them."""
        with self._round:
            space, _ = self._can_share(device, which)
            seen = self._seen(self._on(device, pages), share, keep, whole=True)
            remote = self._remotes(device).get(space)
            self._service.sharing.add(device.id, space, pages, seen, keep, remote.term if remote else None)
            return self._after(device, space)

    def take(self, device: Device, which: str, pages: Sequence[str]) -> dict:
        """Stops sharing pages with a space, which loses them, or takes them off those to pick again. still_there says whether
        it has anything of them after all."""
        with self._round:
            space, name = self._shares_with(device, which)
            try:
                self._relocate(device, space)
            except Exception:
                log.exception("the pages that %s shares can't be read", device.label)
            decided = self._service.sharing.decided(device.id, space)
            shared = decided.pages
            for page in pages:
                if page not in shared and page not in decided.lost:
                    above = next((one for one in shared if sharing.holds([one], page)), None)
                    raise SharingError(409, f"{page} is shared with {name} as a subpage of {above}; take that one out, or keep its claims back" if above else f"{device.label} doesn't share {page} with {name}")
            there, had = decided.there(pages), self._from(device, space)
            self._service.sharing.take(device.id, space, pages, new_id("t"))
            found = self._after(device, space)
        return self._gone(device, found, None if had is None else {claim for claim in had if sharing.holds(there, claim[1])})

    def decide(self, device: Device, which: str, share: Mapping[str, str], keep: Collection[str]) -> dict:
        """Shares claims on a device's shared pages, by their IDs, each with the SHA-256 of what the person saw, or keeps them
        back. still_there says whether the space has any that's kept back after all."""
        with self._round:
            space, _ = self._shares_with(device, which)
            decided = self._service.sharing.decided(device.id, space)
            try:
                seen = self._seen(self._found(device, decided.pages), share, keep)
            except SharingError:
                raise
            except Exception:
                if share or not decided.shared.keys() >= set(keep):
                    raise
                seen = []
            before, got, had = self._shared_now(device, space), decided.still(), self._from(device, space)
            self._service.sharing.decide(device.id, space, seen, keep, new_id("t") if keep else None)
            after = self._shared_now(device, space)
            gone = (before | got.keys() | set(keep)) - after
            lines = {(got[claim].page, got[claim].sha256) for claim in gone & got.keys()}
            went = None if had is None else {claim for claim in had if claim[0] in gone or claim[1:] in lines and claim[0] not in after}
            found = self._after(device, space)
        return self._gone(device, found, went)

    def _gone(self, device: Device, found: dict, went: set[tuple[str, str, str]] | None) -> dict:
        """What a device shares with a space, once a linked knowr that keeps it was told, if it answers, and whether the
        space still has any of these claims, which aren't shared any more. If it can't be read which those are, or what it
        has, that's whether it has anything but what's shared now."""
        space = found["space_id"]
        if found["kept_on"] and (went is None or went):
            self._service.links.bring(space)
            found = self._sharing(device, space)
        has = self._from(device, space)
        return found | {"still_there": not found["current"] if went is None or has is None else not has.isdisjoint(went)}

    def _shared_now(self, device: Device, space: str) -> set[str]:
        """The IDs of the claims that a device shares with a space."""
        decided = self._service.sharing.decided(device.id, space)
        try:
            return {claim.id for claim in self._sorted(device, decided).shared}
        except Exception:
            return set(decided.still())

    def _from(self, device: Device, space: str) -> set[tuple[str, str, str]] | None:
        """The claims that a space has from a device, or for one that a linked knowr keeps, that it had when it last
        answered: the ID, page, and SHA-256 of the line of each. None if that can't be read."""
        try:
            kept = self._service.shared.find(space)
            index = self.index(kept) if kept else next((copy.index for copy in self._service.links.copies() if copy.index.space.id == space), None)
            if index is None:
                return set()
            with index.reading() as snapshot:
                rows = snapshot.con.execute(FROM, [device.id if kept else index.space.copied_for]).fetchall()
            return {(claim, page, sharing.line_sha256(sharing.line(*said))) for claim, page, *said in rows}
        except Exception:
            log.exception("what a shared space has can't be read")
            return None

    def set_mode(self, device: Device, which: str, mode: str | None, confirmed: bool = False) -> dict:
        """Says what happens to what a device learns about the pages it shares with a space, or with no mode, that it's the
        default. What was held back and would go now has to be confirmed."""
        with self._round:
            space, name = self._shares_with(device, which)
            if not confirmed and (mode or self._service.sharing.default()) == AUTOMATIC and (held := self._held(device, space)):
                raise SharingError(409, "confirm this change first", _would_go(device, name, held))
            self._service.sharing.set_mode(device.id, space, mode, new_id("t") if (mode or self._service.sharing.default()) != AUTOMATIC else None)
            return self._after(device, space)

    def _held(self, device: Device, space: str) -> list[sharing.Shared]:
        """The claims on a device's shared pages that a space would get, or get anew, if it got them automatically."""
        decided = self._service.sharing.decided(device.id, space)
        found = self._found(device, decided.pages)
        now = {claim.id: claim.got for claim in self._sorted(device, decided).shared}
        return [claim for claim in found.sorted(AUTOMATIC, decided).shared if now.get(claim.id) != claim.got]

    def less_by_default(self) -> None:
        """Has the devices that share by default ask for another term, once the default lets less go."""
        with self._round:
            for device, space in self._service.sharing.pairs():
                if self._service.sharing.decided(device, space).mode is None:
                    self._service.sharing.ask(device, space, new_id("t"))

    @contextlib.contextmanager
    def automatic_by_default(self, user: User, confirmed: bool = False) -> Iterator[list[str]]:
        """What a user's devices have held back that would go now if sharing were automatic by default, which the block
        makes it. Once that's confirmed, the devices of others that hold something back keep the way they share now, unless
        the block fails."""
        decided, default = self._service.sharing, self._service.sharing.default()
        lines, others = self._held_by_default(user)
        for key, space in others if confirmed else ():
            decided.set_mode(key, space, default)
        try:
            yield lines
        except BaseException:
            for key, space in others if confirmed else ():
                decided.set_mode(key, space, None)
            raise

    def _held_by_default(self, user: User) -> tuple[list[str], list[tuple[str, str]]]:
        """What a user's devices hold back by the default, and which devices of others do so in which spaces, or may, since
        their own space can't be read."""
        service, lines, others = self._service, [], []
        if service.sharing.default() == AUTOMATIC:
            return [], []
        with self._round:
            devices, names = {device.id: device for device in service.devices.all()}, service.shared.names() | {remote.id: remote.name for remote in service.links.remotes()}
            for key, space in service.sharing.pairs():
                device = devices.get(key)
                if device is None or service.sharing.decided(key, space).mode:
                    continue
                try:
                    held = self._held(device, space)
                except Exception:
                    log.exception("what %s holds back can't be read", device.label)
                    others.append((key, space))
                    continue
                if not held:
                    continue
                if device.user == user.id:
                    lines += _would_go(device, names.get(space, "a shared space"), held)
                else:
                    others.append((key, space))
        return lines, others

    @staticmethod
    def _seen(found: sharing.Found, share: Mapping[str, str], keep: Collection[str], whole: bool = False) -> list[sharing.Shared]:
        """The claims to share. Raises unless these claims are as the person saw them, and with whole, are all there are."""
        there = {claim.id: claim.sha256 for claim in found.claims}
        for claim in (*share, *keep):
            if claim not in there:
                raise SharingError(409 if whole else 404, f"claim {claim} isn't on a page that's shared; look again")
        changed = [claim for claim, sha256 in share.items() if there[claim] != sha256] + [claim for claim in there if whole and claim not in share and claim not in keep]
        if changed:
            raise SharingError(409, f"{', '.join(changed)} changed since you looked; look again")
        return [claim for claim in found.claims if claim.id in share]

    def _after(self, device: Device, space: str) -> dict:
        """How a device shares with a space once that changed, which one that's kept here has already."""
        if kept := self._service.shared.find(space):
            self._gather(kept)
        return self._sharing(device, space)

    # Showing it

    def problems(self) -> list[str]:
        """What keeps devices from sharing, for the Health page."""
        service = self._service
        names = service.shared.names() | {remote.id: remote.name for remote in service.links.remotes()}
        devices = {device.id: "" if device.here else f" from {device.label}" for device in service.devices.all()}
        return [f"Sharing{devices[device]} with {names[space]}: {error}" for (device, space), error in list(self._refused.items()) if space in names and device in devices]

    def shown(self, user: User) -> dict:
        """Each shared space that a user has, here and on linked knowrs, those that linked knowrs offer, those that were
        accepted and have no copy yet, and what each of the user's devices shares with each."""
        service, here = self._service, self._service.devices.here()
        shows: list[tuple[str, Callable[[], dict]]] = [(space.name, partial(self._space, space, user)) for space in service.shared.all() if space.id in user.spaces]
        shows += [(name, lambda space=space: self._told(service.instance.space(space))) for space, name in service.instance.spaces().items() if space in user.spaces and service.devices.kind(space) == "shared"]
        offers, coming = [], []
        if here and here.user == user.id:
            shows += [(copy.index.space.name, partial(self._copy, copy.index)) for copy in service.links.copies()]
            offers, coming = [offered.shown() for offered in service.links.offered()], service.links.coming()
        spaces = []
        for name, show in shows:
            try:
                spaces.append(show())
            except Exception:
                log.exception("space %s can't be shown", name)
        pairs = [(device, space) for device in service.devices.all() if device.user == user.id for space in (*(space for space in device.spaces if service.shared.find(space)), *self._remotes(device))]
        return {
            "default": service.sharing.default(), "spaces": sorted(spaces, key=lambda one: one["name"].casefold()), "offers": offers, "coming": coming,
            "sharing": sorted((self._sharing(device, space) for device, space in pairs), key=lambda one: (one["space"].casefold(), one["device"])),
        }  # fmt: skip

    def _space(self, space: SharedSpace, user: User) -> dict:
        return {**_about(self.index(space), "shared"), "description": space.description, "manages": user.spaces[space.id] == "manager", "devices": self._devices(space.id)}

    def _told(self, space: Space) -> dict:
        """A shared space that devices tell directly, and that has no pages of theirs."""
        return {**_about(self._service.index(space), "shared"), "manages": False, "told": True, "devices": self._devices(space.id)}

    def _copy(self, index: CopyIndex) -> dict:
        checked = index.checked
        return {**_about(index, index.space.kind), "kept_on": index.space.kept_on, "checked": checked.astimezone().isoformat(timespec="seconds") if checked else None, "manages": False, "devices": []}

    def _devices(self, space: str) -> list[dict]:
        """Who gets a space: each device, with its permissions, and for one with a knowr of its own, what that said."""
        service = self._service
        users = {user.id: user.name for user in service.users.all()}
        return [
            {"id": device.id, "name": device.label, "user": users.get(device.user, device.user), "here": device.here, "permissions": list(device.spaces[space]), "answer": (device.answers.get(space) or "offered") if self.has_link(device) else None}
            for device in service.devices.all() if space in device.spaces
        ]  # fmt: skip

    def _sharing(self, device: Device, space: str) -> dict:
        """What a device shares with a space, what waits for its user, and what's kept back. current says whether the knowr
        that keeps the space has that."""
        service = self._service
        decided, why = service.sharing.decided(device.id, space), self.not_shared(device, space)
        kept, remote, problem = service.shared.find(space), self._remotes(device).get(space), self._refused.get((device.id, space))
        found, titles, gone, lost = sharing.Found(), {}, {}, list(decided.lost)
        page = sharing.Sorted([], [], [])
        try:
            if why is None:
                found = self._found(device, decided.pages)
                page = found.sorted(decided.mode or service.sharing.default(), decided)
            if (decided.pages or decided.lost) and device.space:
                index = service.index(service.instance.space(device.space))
                titles, gone, lost = sharing.titles(index), sharing.gone(index, decided.pages), [page for page in sharing.now(index, decided.lost) if not sharing.holds(decided.pages, page)]
        except Exception:
            log.exception("what %s shares can't be read", device.label)
            problem = UNREAD
        pages = sharing.listed(page.shared)
        return {
            "device": device.label, "device_id": device.id, "here": device.here, "space": kept.name if kept else remote.name if remote else space, "space_id": space, "kept_on": remote.kept_on if remote else None,
            "mode": decided.mode or service.sharing.default(), "set": decided.mode is not None, "not_shared": why, "problem": problem, "secret": found.secret,
            "current": problem is None and (remote is None or (remote.heard and remote.has == (digest(pages) if pages else None))),
            "pages": [{"path": path, "there": sharing.redacted_path(path), "title": titles.get(path, path), "gone": path in gone, "went": [{"path": to, "title": titles.get(to, to)} for to in gone.get(path, ())]} for path in decided.pages],
            "shared": [_shown(claim) for claim in page.shared], "kept_back": [_shown(claim) for claim in page.kept],
            "lost": [{"path": path, "title": titles.get(path, path)} for path in lost],
            "waiting": [{**_shown(claim), "before": [{"text": one.line, "at": _at(one)} for one in before]} for claim, before in page.waiting],
        }  # fmt: skip


def _shown(claim: sharing.Shared) -> dict:
    return {"claim": claim.id, "page": claim.page, "at": _at(claim), "text": claim.line, "sha256": claim.sha256}


def _at(claim: sharing.Shared) -> dict:
    """Where a claim is in a shared space."""
    return {"page": claim.got.page, "title": claim.got.title, "section": list(claim.got.section)}


def _would_go(device: Device, space: str, claims: Sequence[sharing.Shared]) -> list[str]:
    """What a person sees before a space gets what was held back from it."""
    return [f"{space} gets this from {device.label} now:", *(f"{' > '.join((claim.got.title, *claim.got.section))}: {claim.line}" for claim in claims)]


def _about(index: Index, kind: str) -> dict:
    """What there is in a space, with the names of the devices that share each of its pages."""
    with index.reading() as snapshot:
        rows = snapshot.con.execute(PAGES, [PRESET]).fetchall()
        description = " ".join(snapshot.config["description"].split())
        space = snapshot.space
    pages = [{"path": path, "title": title, "kind": is_for, "claims": claims, "changed": local_time(changed).isoformat() if changed else None, "devices": sorted(devices)} for path, title, is_for, claims, changed, devices in rows]
    return {"id": space.id, "name": space.name, "kind": kind, "description": description, "kept_on": None, "told": False, "pages": pages, "claims": sum(page["claims"] for page in pages)}
