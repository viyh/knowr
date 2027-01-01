"""Links to knowrs on other devices, the spaces that they offer this one, the copies of those that someone here accepted,
which it keeps up to date, and what it shares there."""

import contextlib
import logging
import shutil
import threading
from collections.abc import Callable, Collection
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path

from knowr import edit, meaning
from knowr.client import RemoteClient, ServiceError, Unreachable, token_in
from knowr.copies import MAX_COPY, CopyError, CopyIndex, opened
from knowr.devices import ACCEPTED, DECLINED, OFFERED
from knowr.gate import Gate, ReadOnly
from knowr.ids import SPACE_ID, TERM_ID, new_id
from knowr.instance import SPACE_NAME
from knowr.list_file import ListFile
from knowr.permissions import IN_SPACE
from knowr.shared import NAME
from knowr.words import one_line, plain

log = logging.getLogger(__name__)

HEADER = "# The knowrs that this one gets copies of spaces from, and shares with. Manage them with knowr link.\n"
EVERY = 60.0
"""Seconds between asking a linked knowr for changes."""
TIMEOUT = 30
"""Seconds to wait for a linked knowr."""
ENDING = 10
"""Seconds to wait for a linked knowr to hear a yes, or to remove the client of a link that's gone."""
SOON = 5
"""Seconds that a person's change waits for a linked knowr."""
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
    """A knowr on another device. With rules, the rules in its copies are rules here too. accepted and declined have the
    IDs of the spaces that someone here said yes and no to."""

    id: str
    url: str
    created: str
    rules: bool = False
    accepted: tuple[str, ...] = ()
    declined: tuple[str, ...] = ()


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
class Offered:
    """A space that a linked knowr offers this one. Nothing of what's in it comes before someone here accepts it, only how
    much there is."""

    link: str
    id: str
    name: str
    kind: str
    description: str
    kept_on: str
    permissions: tuple[str, ...]
    pages: int
    claims: int
    declined: bool = False

    def shown(self) -> dict:
        """What others can see of it."""
        return {name: list(value) if isinstance(value, tuple) else value for name, value in vars(self).items()}


@dataclass(frozen=True)
class Remote:
    """A shared space that a linked knowr keeps and someone here accepted, as this device can share with it: why it can't,
    if so, and what tells whether the space has all that this device shares. heard says whether that knowr has answered
    since this one started, and term is another one each time that it lets this device share there again."""

    id: str
    name: str
    kept_on: str | None = None
    refused: str | None = None
    has: str | None = None
    heard: bool = True
    term: str | None = None


Send = Callable[[dict], dict]
"""Sends a linked knowr the pages that a device shares with one of its spaces."""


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
    """links.yaml, and a copy of each space that a linked knowr offered and someone here accepted, in the cache folder.
    Only a knowr that answers can take a copy away: by refusing the token, or by no longer giving the space. keeps says
    which spaces this knowr keeps itself, by ID; it never takes a copy of one. share gets each of those spaces that this
    device can share with, before its copy is fetched, with what sends it something, and returns what tells what the space
    has after that. left gets the ID of each that's gone, and whether someone here left it."""

    def __init__(self, root: Path, cache: Path, model: Callable[[], meaning.Model | None] = meaning.load, keeps: Callable[[], Collection[str]] = tuple, share: Callable[[Remote, Send], str | None] = lambda space, send: None, left: Callable[[str, bool], None] = lambda space, leaving: None, gate: Gate | None = None):
        self.root, self.folder = root, cache / "copies"
        self._gate = gate or Gate()
        self._file = ListFile(root / "links.yaml", "links", HEADER)
        self._model, self._keeps, self._share, self._left = model, keeps, share, left
        self._offered: dict[str, list[Offered]] = {}
        self._remotes: dict[str, Remote] = {}
        self._names: dict[str, str] = {}
        """What linked knowrs call the spaces that someone here accepted, by their IDs."""
        self._copies: dict[tuple[str, str], CopyIndex] = {}
        self._states: dict[str, _State] = {}
        self._waiting: dict[tuple[str, str], tuple[threading.Thread, list[bool | None]]] = {}
        """What's to be done about a space and hasn't begun, each with where its result goes."""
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
        return [Link(**{**entry, "accepted": tuple(entry.get("accepted") or ()), "declined": tuple(entry.get("declined") or ())}) for entry in self._file.read()]

    def accepted(self) -> set[str]:
        """The spaces of linked knowrs that someone here accepted, by their IDs, whether or not there's a copy yet."""
        return {space for link in self.all() for space in link.accepted}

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
            for space in set(found.accepted) - self.accepted():
                self._left(space, True)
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
        return [Copy(links[link], index) for (link, space), index in held if link in links and space not in links[link].declined and index.etag is not None]

    def remotes(self) -> list[Remote]:
        """The shared spaces of linked knowrs that this one has a copy of. One that hasn't answered since this one started
        can't be shared with yet."""
        spaces = [(copy.link, copy.index.space) for copy in self.copies()]
        unheard = "the knowr at {} hasn't answered since this one started"
        return [replace(self._remotes.get(space.id) or Remote(space.id, space.name, refused=unheard.format(link.url), heard=False), kept_on=space.kept_on) for link, space in spaces if space.kind == "shared"]

    def renewed(self, space: str, term: str) -> None:
        """Notes that a linked knowr gave this device another term for a space."""
        with self._lock:
            if remote := self._remotes.get(space):
                self._remotes[space] = replace(remote, term=term)

    def coming(self) -> list[dict]:
        """The spaces that someone here accepted and that have no copy yet, each with its link's address. One whose knowr
        hasn't answered since this one started has its ID for a name."""
        have = {copy.index.space.id for copy in self.copies()}
        return [{"id": space, "name": self._names.get(space, space), "url": link.url} for link in self.all() for space in link.accepted if space not in have]

    def offered(self) -> list[Offered]:
        """The spaces that linked knowrs offer, and that no one here accepted, with those that someone declined."""
        links = {link.id: link for link in self.all()}
        with self._lock:
            found = [offered for link, some in self._offered.items() if link in links for offered in some]
        return [replace(offered, declined=offered.id in links[offered.link].declined) for offered in found if offered.id not in links[offered.link].accepted]

    def answer(self, which: str, accept: bool) -> tuple[str, bool]:
        """Accepts a space that a linked knowr offers, by its ID or name, or declines it, or leaves one that was accepted,
        whether or not there's a copy yet. Returns its name, and whether that knowr has heard it, as far as a few seconds
        tell. An answer that's a yes counts only once it has."""
        copied = {(copy.link.id, copy.index.space.id): copy.index.space.name for copy in self.copies()}
        known = [(one.link, one.id, one.name) for one in self.offered()] + [(link.id, space, copied.get((link.id, space)) or self._names.get(space, space)) for link in self.all() for space in {*link.accepted, *(space for held, space in copied if held == link.id)}]
        found = [one for one in known if which == one[1]] or [one for one in known if which.casefold() == one[2].casefold()]
        if not found:
            raise LinkError(f"no linked knowr offers a space {which!r}")
        if len({space for _, space, _ in found}) > 1:
            raise LinkError(f"more than one linked knowr offers {which!r}; use its ID: {', '.join(space for _, space, _ in found)}")
        held, space, name = found[0]
        if not accept:
            return name, self._decline([link for link, _, _ in found], space)
        if not self._updating.acquire(timeout=SOON):
            raise LinkError(f"{name} can't be accepted now: a linked knowr takes long to answer; try again in a minute")
        try:
            client = self._client(next(link for link in self.all() if link.id == held))
            client.timeout = ENDING
            _answer(client, space, ACCEPTED)
        except (OSError, ValueError, Unreachable, ServiceError) as error:
            raise LinkError(f"{name} can't be accepted now: {error}") from None
        else:
            self._note(held, space, ACCEPTED)
        finally:
            self._updating.release()
        self.bring(space)
        return name, True

    def _decline(self, links: list[str], space: str) -> bool:
        """Declines a space that these links offer, or leaves it, and says whether their knowrs have heard that. Here, it
        counts at once. Once someone accepts it again, what wasn't said yet isn't."""
        for link in links:
            self._note(link, space, DECLINED)
        self._left(space, True)

        def tell() -> bool:
            heard = []
            for link in [link for link in self.all() if link.id in links and space in link.declined]:
                self._drop(link.id, space, leaving=True)
                try:
                    _answer(self._client(link), space, DECLINED)
                except (OSError, ValueError, Unreachable, ServiceError) as error:
                    log.info("declining space %s wasn't heard yet: %s", space, error)
                    continue
                heard.append(link.id)
                self._bring(link)
            return len(heard) == len(set(links))

        return self._soon("leave", space, tell) or False

    def _note(self, link: str, space: str, answer: str | None) -> None:
        """Keeps what someone here said to a space, or with None, forgets it."""
        with self._gate, self._file.changing() as entries:
            entry = next((entry for entry in entries if entry["id"] == link), None)
            for name in (ACCEPTED, DECLINED) if entry else ():
                spaces = [one for one in entry.pop(name, None) or () if one != space] + [space] * (name == answer)
                entry |= {name: spaces} if spaces else {}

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
                self._bring(link)

    def bring(self, space: str) -> None:
        """Follows the link that a space comes over now, and not in a while. If its knowr takes long, that goes on by
        itself."""

        def follow() -> None:
            for link in self.all():
                if space in link.accepted:
                    self._bring(link)

        self._soon("follow", space, follow)

    def _soon(self, what: str, space: str, does: Callable[[], bool | None]) -> bool | None:
        """Does something about a space on a thread, once no link is being followed, waits for it a few seconds, and returns
        what it does, or None if it isn't done. It goes on then. One that hasn't begun is waited for instead of another."""

        def run() -> None:
            with self._updating:
                with self._lock:
                    self._waiting.pop((what, space), None)
                found.append(does())

        with self._lock:
            if (what, space) not in self._waiting:
                found: list[bool | None] = []
                started = threading.Thread(target=run, name="link", daemon=True)
                started.start()
                self._waiting[what, space] = (started, found)
            thread, result = self._waiting[what, space]
        thread.join(SOON)
        return result[0] if result else None

    def _bring(self, link: Link) -> None:
        """Follows a link, and keeps how that went."""
        before, away, problem = self._states.get(link.id, _State()), None, None
        answered = before.answered
        try:
            problem = self._follow(link)
            answered = datetime.now().astimezone()
        except (Unreachable, ServiceError) as error:
            away, problem = str(error), before.problem
        except ReadOnly:
            answered, problem = datetime.now().astimezone(), before.problem
        except (CopyError, ValueError) as error:
            problem = str(error)
        except Exception:
            log.exception("updating the copies from %s failed", link.url)
            problem = "knowr hit an error; the service log has the details"
        if (away, problem) != (before.away, before.problem):
            log.info("link to %s: %s", link.url, away or problem or "working")
        self._states[link.id] = _State(answered, away, problem)

    def _follow(self, link: Link) -> str | None:
        """Brings a link's copies up to date, and what it offers, and returns what's wrong, if anything is. A space is
        fetched, and shared with, only once both knowrs have it as accepted. One that only the other knowr has as accepted,
        such as after this one was restored from a backup, is offered again. What the other knowr refuses for one space
        doesn't keep the others from it."""
        client = self._client(link)
        problems: list[str] = []
        passing: list[ServiceError] = []

        def failed(what: str, error: ServiceError) -> None:
            if error.passes:
                passing.append(error)
            else:
                problems.append(f"{what}: {error}")

        def tell(space: str, answer: str) -> bool:
            try:
                _answer(client, space, answer)
            except ServiceError as error:
                if _said(error, REFUSED):
                    raise
                failed(f"it can't be told that space {space} isn't accepted here", error)
                return False
            return True

        try:
            listed = client.get("spaces")
            answers = {space: DECLINED if space in link.declined else OFFERED for space in (_listed(listed, "spaces").keys() - self.accepted()).difference(self._keeps())}
            if any([tell(space, answer) for space, answer in answers.items()]):
                listed = client.get("spaces")
        except ServiceError as error:
            if _said(error, REFUSED):
                self._take_away(link.id)
                return "its knowr refuses this device's token, so the copies are deleted"
            raise
        spaces, offered = _listed(listed, "spaces"), _listed(listed, "offers")
        own = self._keeps()
        if any(space in own for space in (*spaces, *offered)):
            problems.append("it gives a space that this knowr keeps itself; was the data folder copied to a second device?")
            spaces, offered = ({space: entry for space, entry in some.items() if space not in own} for some in (spaces, offered))
        for space in link.declined:
            if space in offered and offered[space].get("answer") != DECLINED:
                tell(space, DECLINED)
        wanted = [space for space in spaces if space in link.accepted]
        for space in [space for held, space in list(self._copies) if held == link.id and space not in wanted]:
            self._drop(link.id, space)
        with contextlib.suppress(ReadOnly):
            for space in [*(space for space in link.declined if space not in offered), *(space for space in link.accepted if space not in wanted)]:
                self._note(link.id, space, None)
        with self._lock:
            self._offered[link.id] = [_offered(link.id, space, entry) for space, entry in offered.items()]
        for space in wanted:
            if any(space == held and other != link.id for other, held in self._copies):
                problems.append(f"space {space} comes over another link already")
                continue
            try:
                remote = self._remotes[space] = _remote(spaces[space])
                self._names[space] = remote.name
                try:
                    has = self._share(remote, lambda body, space=space: client.post("s", space, "share", body=body))
                    self._remotes[space] = replace(self._remotes.get(space, remote), has=has)
                except Unreachable:
                    raise
                except Exception:
                    log.exception("sharing with space %s failed", remote.name)
                    problems.append(f"sharing with {remote.name} hit an error; the service log has the details")
                self._fetch(client, link.id, space)
            except CopyError as error:
                problems.append(str(error))
            except ServiceError as error:
                failed(f"space {remote.name} can't be copied", error)
        if passing and not problems:
            raise passing[0]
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

    def _drop(self, link: str, space: str, leaving: bool = False) -> None:
        """Deletes a copy. Answers stop using it first. leaving says whether someone here left the space."""
        with self._lock:
            index = self._copies.pop((link, space), None)
            self._remotes.pop(space, None)
        if index:
            index.drop()
            log.info("deleted the copy of space %s", space)
        self._left(space, leaving)

    def _take_away(self, link: str) -> None:
        for held, space in list(self._copies):
            if held == link:
                self._drop(link, space)
        with self._lock:
            self._offered.pop(link, None)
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


def _answer(client: RemoteClient, space: str, answer: str) -> None:
    """Says to a linked knowr whether someone here wants a space that it offers."""
    client.post("answer", body={"space": space, "answer": answer})


def _listed(listed: object, name: str) -> dict[str, dict]:
    """The spaces that a linked knowr lists under a name, by their IDs. A device's own is never one."""
    entries = listed.get(name, [] if name == "offers" else None) if isinstance(listed, dict) else None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) and SPACE_ID.fullmatch(str(entry.get("id"))) for entry in entries):
        raise CopyError("it didn't list its spaces")
    return {entry["id"]: entry for entry in entries if entry.get("kind") != "device"}


def _name(entry: dict) -> str:
    name = entry.get("name")
    if not isinstance(name, str) or not (NAME.fullmatch(name) or SPACE_NAME.fullmatch(name)):
        raise CopyError(f"it didn't say what space {entry['id']} is called")
    return name


def _offered(link: str, space: str, entry: dict) -> Offered:
    """A space as a linked knowr offers it."""
    description, given, kept_on = entry.get("description"), entry.get("permissions"), entry.get("kept_on")
    pages, claims = (count if isinstance(count := entry.get(name), int) and count >= 0 else 0 for name in ("pages", "claims"))
    described = one_line(plain(description))[:500] if isinstance(description, str) else ""
    called = kept_on if isinstance(kept_on, str) and SPACE_NAME.fullmatch(kept_on) else "another device"
    return Offered(link, space, _name(entry), "user" if entry.get("kind") == "user" else "shared", described, called, tuple(one for one in IN_SPACE if isinstance(given, list) and one in given), pages, claims)


def _remote(entry: dict) -> Remote:
    """What a linked knowr says about sharing with a space. It says nothing of one that devices share no pages with."""
    found = entry.get("sharing")
    if found is None:
        return Remote(entry["id"], _name(entry), refused="devices share no pages with it")
    refused, has, term = (found.get("refused"), found.get("has"), found.get("term")) if isinstance(found, dict) else (0, 0, 0)
    if not (isinstance(refused, str | None) and isinstance(has, str | None) and (term is None or TERM_ID.fullmatch(str(term)))):
        raise CopyError(f"it didn't say how to share with space {_name(entry)}")
    return Remote(entry["id"], _name(entry), None, plain(refused) if refused else refused, has, term=term)


def _said(error: ServiceError, *statuses: int) -> bool:
    """Whether it's a knowr that answered with one of these, and not something in front of it."""
    return error.status in statuses and isinstance(error.body.get("error"), str)
