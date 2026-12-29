"""Links to knowrs on other devices, the copies of their spaces that this knowr keeps up to date, and what it shares there."""

import logging
import shutil
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from knowr import edit, meaning, personal
from knowr.client import RemoteClient, ServiceError, Unreachable, token_in
from knowr.copies import MAX_COPY, CopyError, CopyIndex, opened
from knowr.ids import SPACE_ID, new_id
from knowr.instance import SPACE_NAME
from knowr.list_file import ListFile

log = logging.getLogger(__name__)

HEADER = "# The knowrs that this one gets copies of spaces from, and shares with. Manage them with knowr link.\n"
EVERY = 60.0
"""Seconds between asking a linked knowr for changes."""
TIMEOUT = 30
"""Seconds to wait for a linked knowr."""
ENDING = 10
"""Seconds to wait for a linked knowr to remove the client of a link that's gone."""
QUIET = timedelta(days=7)
"""How long a linked knowr can go without an answer before that's a problem."""
REFUSED = 401
"""The status that says a link's token no longer works."""
NOT_THIS = (403, 404)
"""The statuses that say the link no longer gets a space."""


class LinkError(Exception):
    """A link that can't be made."""


@dataclass(frozen=True)
class Link:
    """A knowr on another device. With rules, the rules in its copies are rules here too."""

    id: str
    url: str
    created: str
    rules: bool = False


@dataclass(frozen=True)
class Copy:
    """A copy of a space, and the link it came over."""

    link: Link
    index: CopyIndex

    def shown(self) -> dict:
        """What others can see of it. checked is when its knowr last said that it's current."""
        space, checked = self.index.space, self.index.checked
        return {"id": space.id, "name": space.name, "kind": space.kind, "device": space.kept_on, "rules": self.link.rules, "checked": checked.isoformat(timespec="seconds") if checked else None}


@dataclass(frozen=True)
class Offer:
    """A shared space that a linked knowr keeps, as this device can share with it: why it can't, if so, the kinds of
    personal data that are redacted there, and the SHA-256 of what the space has from this device."""

    id: str
    name: str
    kept_on: str | None = None
    refused: str | None = None
    redact: tuple[str, ...] = ()
    has: str | None = None


Send = Callable[[dict], dict]
"""Sends a linked knowr what a device shares with one of its spaces."""


@dataclass
class _State:
    """How a link is doing: when its knowr last answered, why it doesn't now, and what else is wrong."""

    answered: datetime | None = None
    away: str | None = None
    problem: str | None = None


def check(root: Path) -> None:
    """Reads links.yaml, which raises if it isn't as it should be."""
    ListFile(root / "links.yaml", "links", HEADER).read()


class Links:
    """links.yaml, and a copy of each space that a linked knowr gives this one, in the cache folder. Only a knowr that
    answers can take a copy away: by refusing the token, or by no longer giving the space. keeps says which spaces this
    knowr keeps itself, by ID; it never takes a copy of one. share gets each shared space that a linked knowr gives this
    one, before its copy is fetched, with what sends it something."""

    def __init__(self, root: Path, cache: Path, model: Callable[[], meaning.Model | None] = meaning.load, keeps: Callable[[], Collection[str]] = tuple, share: Callable[[Offer, Send], None] = lambda offer, send: None):
        self.root, self.folder = root, cache / "copies"
        self._file = ListFile(root / "links.yaml", "links", HEADER)
        self._model, self._keeps, self._share = model, keeps, share
        self._offers: dict[str, Offer] = {}
        self._copies: dict[tuple[str, str], CopyIndex] = {}
        self._states: dict[str, _State] = {}
        self._lock = threading.Lock()
        self._updating = threading.Lock()
        self._load()

    def _load(self) -> None:
        """Finds the copies there are, and deletes those of links that are gone."""
        links = {link.id for link in self.all()}
        for folder in sorted(self.folder.glob("l_*")):
            if folder.name not in links:
                shutil.rmtree(folder)
                continue
            for path in sorted(folder.glob("*.duckdb")):
                if SPACE_ID.fullmatch(path.stem):
                    self._copies[folder.name, path.stem] = self._index(folder.name, path.stem)

    def _index(self, link: str, space: str) -> CopyIndex:
        return CopyIndex(self.folder / link / f"{space}.duckdb", space, self._model)

    def all(self) -> list[Link]:
        return [Link(entry["id"], entry["url"], entry["created"], entry["rules"]) for entry in self._file.read()]

    def add(self, url: str, token: str, authority: str | None = None, rules: bool = False) -> Link:
        """Makes a link, once its knowr takes the token. authority is a PEM certificate to trust for it, as well as the
        usual ones."""
        link = self._new(url, rules)
        try:
            edit.write(self._token(link.id), token.strip() + "\n", 0o600)
            if authority:
                edit.write(self._authority(link.id), authority, 0o600)
            _for_a_link(self._client(link).get("spaces"))
            with self._file.changing() as entries:
                entries.append({"id": link.id, "url": link.url, "rules": link.rules, "created": link.created})
        except (ValueError, Unreachable, ServiceError) as error:
            self._forget(link.id)
            raise LinkError(str(error)) from None
        except BaseException:
            self._forget(link.id)
            raise
        return link

    def check(self, url: str, authority: str | None = None) -> None:
        """Raises LinkError if there can't be a link to this address, whatever its token would be."""
        link = self._new(url)
        try:
            if authority:
                edit.write(self._authority(link.id), authority, 0o600)
            self._client(link, "").get("health")
        except (ValueError, Unreachable, ServiceError) as error:
            raise LinkError(str(error)) from None
        finally:
            self._forget(link.id)

    def _new(self, url: str, rules: bool = False) -> Link:
        link = Link(new_id("l"), url.rstrip("/"), datetime.now().astimezone().isoformat(timespec="seconds"), rules)
        if any(other.url == link.url for other in self.all()):
            raise LinkError(f"there's a link to {link.url} already")
        return link

    def remove(self, which: str) -> tuple[Link, bool]:
        """Removes a link, by its ID or address, with its token and copies. Then has its knowr remove the client that the
        token is for, and says whether that's gone."""
        found = next((link for link in self.all() if which.rstrip("/") in (link.id, link.url)), None)
        if found is None:
            raise LinkError(f"there's no link {which!r}")
        with self._updating:
            client = self._ending(found)
            with self._file.changing() as entries:
                entries[:] = [entry for entry in entries if entry["id"] != found.id]
            self._take_away(found.id)
            self._forget(found.id)
        try:
            return found, client is not None and bool(client.delete("client"))
        except ServiceError as error:
            return found, _said(error, REFUSED)
        except Unreachable:
            return found, False

    def _ending(self, link: Link) -> RemoteClient | None:
        """What ends a link's token once its files are gone, unless they can't be read."""
        try:
            client = self._client(link)
        except (OSError, ValueError):
            return None
        client.timeout = ENDING
        return client

    def _token(self, link: str) -> Path:
        return self.root / f"link-{link}.key"

    def _authority(self, link: str) -> Path:
        return self.root / f"link-{link}.crt"

    def _forget(self, link: str) -> None:
        for path in (self._token(link), self._authority(link)):
            path.unlink(missing_ok=True)

    def _client(self, link: Link, token: str | None = None) -> RemoteClient:
        authority = self._authority(link.id)
        client = RemoteClient(link.url, token_in(self._token(link.id)) if token is None else token, TIMEOUT, authority if authority.exists() else None)
        client.user_agent = client.user_agent.replace("knowr-cli", "knowr-link")
        return client

    def copies(self) -> list[Copy]:
        """The copies there are to answer from."""
        links = {link.id: link for link in self.all()}
        with self._lock:
            held = list(self._copies.items())
        return [Copy(links[link], index) for (link, _), index in held if link in links and index.etag is not None]

    def offers(self) -> list[Offer]:
        """The shared spaces that linked knowrs give this one. One that hasn't answered since this one started can't be
        shared with yet."""
        spaces = [(copy.link, copy.index.space) for copy in self.copies()]
        unheard = "the knowr at {} hasn't answered since this one started"
        return [replace(self._offers.get(space.id) or Offer(space.id, space.name, refused=unheard.format(link.url)), kept_on=space.kept_on) for link, space in spaces if space.kind == "shared"]

    def shown(self) -> list[dict]:
        """How each link is doing, with its copies. away says why its knowr doesn't answer, which is a problem only once
        it's been long."""
        copies, found, now = self.copies(), [], datetime.now().astimezone()
        for link in self.all():
            state, own = self._states.get(link.id, _State()), [copy for copy in copies if copy.link.id == link.id]
            answered = max((when for when in (state.answered, *(copy.index.checked for copy in own)) if when), default=None)
            problem = state.problem
            if problem is None and state.away and now - (answered or datetime.fromisoformat(link.created)) > QUIET:
                problem = f"it hasn't answered for a week or more: {state.away}"
            found.append({"id": link.id, "url": link.url, "rules": link.rules, "answered": answered.astimezone().isoformat(timespec="seconds") if answered else None, "away": state.away, "problem": problem, "copies": [copy.shown() for copy in own]})
        return found

    def update(self) -> None:
        """Asks each linked knowr for what changed, and takes away what it no longer gives."""
        with self._updating:
            links = self.all()
            for gone in {link for link, _ in self._copies} - {link.id for link in links}:
                self._take_away(gone)
            for link in links:
                before, away, problem = self._states.get(link.id, _State()), None, None
                answered = before.answered
                try:
                    problem = self._follow(link)
                    answered = datetime.now().astimezone()
                except (Unreachable, ServiceError) as error:
                    away, problem = str(error), before.problem
                except (CopyError, ValueError) as error:
                    problem = str(error)
                except Exception:
                    log.exception("updating the copies from %s failed", link.url)
                    problem = "knowr hit an error; the service log has the details"
                if (away, problem) != (before.away, before.problem):
                    log.info("link to %s: %s", link.url, away or problem or "working")
                self._states[link.id] = _State(answered, away, problem)

    def _follow(self, link: Link) -> str | None:
        """Brings a link's copies up to date, and returns what's wrong, if anything is."""
        client = self._client(link)
        try:
            listed = client.get("spaces")
        except ServiceError as error:
            if _said(error, REFUSED):
                self._take_away(link.id)
                return "its knowr refuses this device's token, so the copies are deleted"
            raise
        entries = listed.get("spaces") if isinstance(listed, dict) else None
        if not isinstance(entries, list) or not all(isinstance(entry, dict) and SPACE_ID.fullmatch(str(entry.get("id"))) for entry in entries):
            raise CopyError("it didn't list its spaces")
        spaces = {entry["id"]: entry for entry in entries if entry.get("kind") != "device"}
        own, problems = self._keeps(), []
        wanted = [space for space in spaces if space not in own]
        if len(wanted) < len(spaces):
            problems.append("it gives a space that this knowr keeps itself; was the data folder copied to a second device?")
        for space in [space for held, space in list(self._copies) if held == link.id and space not in wanted]:
            self._drop(link.id, space)
        for space in wanted:
            if any(space == held and other != link.id for other, held in self._copies):
                problems.append(f"space {space} comes over another link already")
                continue
            try:
                if offer := _offer(spaces[space]):
                    self._offers[space] = offer
                    try:
                        self._share(offer, lambda body, space=space: client.post("s", space, "share", body=body))
                    except Unreachable:
                        raise
                    except Exception:
                        log.exception("sharing with space %s failed", offer.name)
                        problems.append(f"sharing with {offer.name} hit an error; the service log has the details")
                self._fetch(client, link.id, space)
            except CopyError as error:
                problems.append(str(error))
        return "; ".join(problems) or None

    def _fetch(self, client: RemoteClient, link: str, space: str) -> None:
        index = self._copies.get((link, space)) or self._index(link, space)
        try:
            found = client.newer("s", space, "copy", etag=index.etag, most=MAX_COPY)
        except ServiceError as error:
            if _said(error, REFUSED, *NOT_THIS):
                self._drop(link, space)
                return
            raise
        now = datetime.now().astimezone()
        if found is None:
            index.current(now)
            return
        body, etag = found
        index.fill(opened(body, space), etag, now)
        with self._lock:
            self._copies[link, space] = index

    def _drop(self, link: str, space: str) -> None:
        """Deletes a copy. Answers stop using it first."""
        with self._lock:
            index = self._copies.pop((link, space), None)
            self._offers.pop(space, None)
        if index:
            index.drop()
            log.info("deleted the copy of space %s", space)

    def _take_away(self, link: str) -> None:
        for held, space in list(self._copies):
            if held == link:
                self._drop(link, space)
        shutil.rmtree(self.folder / link, ignore_errors=True)

    def close(self) -> None:
        with self._lock:
            for index in self._copies.values():
                index.close()
            self._copies.clear()


def _for_a_link(listed: dict) -> None:
    """Raises LinkError if the token that a knowr listed these spaces for isn't of a client for a link."""
    kind = (listed.get("client") or {}).get("type") if isinstance(listed, dict) else None
    if kind not in (None, "link"):
        raise LinkError(f"that token is for a client of type {kind}, and a link needs one of type link; without --token-file, knowr link gets one")


def _offer(entry: dict) -> Offer | None:
    """What a linked knowr says about sharing with a space, or None if the space isn't shared."""
    if entry.get("kind") != "shared":
        return None
    name, found = entry.get("name"), entry.get("sharing")
    if not isinstance(name, str) or not SPACE_NAME.fullmatch(name) or not isinstance(found, dict):
        raise CopyError(f"it didn't say how to share with space {entry['id']}")
    refused, redact, has = found.get("refused"), found.get("redact"), found.get("has")
    if not (isinstance(refused, str | None) and isinstance(has, str | None) and isinstance(redact, list) and all(kind in personal.KINDS for kind in redact)):
        raise CopyError(f"it didn't say how to share with space {name}")
    return Offer(entry["id"], name, None, refused, tuple(redact), has)


def _said(error: ServiceError, *statuses: int) -> bool:
    """Whether it's a knowr that answered with one of these, and not something in front of it."""
    return error.status in statuses and isinstance(error.body.get("error"), str)
