"""Shared spaces: named collections of pages that devices share from their own spaces. knowr keeps what each device shares
apart, as it says it, and answers from all of it together."""

import contextlib
import hashlib
import json
import logging
import re
import shutil
import threading
from collections import Counter
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from itertools import count
from pathlib import Path
from typing import Any

from knowr import changes, edit, meaning
from knowr.copies import SCHEMA, CopyError, CopyIndex, opened, packed
from knowr.devices import Device
from knowr.ids import new_id
from knowr.instance import FIRST_SPACE, RESERVED, SpaceError, SpaceTaken
from knowr.list_file import ListFile
from knowr.pages import page_kind

log = logging.getLogger("knowr.sharing")

FILE = "shared.yaml"
HEADER = "# The shared spaces that this knowr keeps. Manage them with knowr sharing.\n"
NAME = re.compile(r"(?=.*[^\W_])(?:\w[\w .,&'()+-]{0,46}[\w.)]|\w)")
"""A shared space's name, which has a letter or digit in it."""
PRESET = "sharing"
"""Where what a device shares says it came from."""
FIELDS = ("id", "text", "strength", "recorded", "from", "until")
"""What a claim in a shared space has."""
LINKED = "-linked"
"""What follows a device's ID in the name of the file with what the knowr on it shares."""
DESCRIPTION = "Pages that devices share with each other."


@dataclass(frozen=True)
class SharedSpace:
    """A shared space that this knowr keeps."""

    id: str
    name: str
    created: str
    description: str = DESCRIPTION


class SharedSpaces:
    """shared.yaml, what each device shares with each space, in the folder shared, and an index for each in the cache
    folder. taken says which names other spaces have."""

    def __init__(self, root: Path, cache: Path, model: Callable[[], meaning.Model | None] = meaning.load, taken: Callable[[], Collection[str]] = tuple):
        self.folder, self.cache = root / "shared", cache / "shared"
        self._file = ListFile(root / FILE, "shared", HEADER)
        self._model, self._taken = model, taken
        self._indexes: dict[str, CopyIndex] = {}
        self._right: dict[Path, tuple[int, int, int]] = {}
        """The files in the folder that were found to be right, each as it was then."""
        self._lock = threading.Lock()

    def all(self) -> list[SharedSpace]:
        return [SharedSpace(**entry) for entry in self._file.read()]

    def names(self) -> dict[str, str]:
        """Each one's name, by its ID."""
        return {space.id: space.name for space in self.all()}

    def find(self, which: str) -> SharedSpace | None:
        """The one with this ID or name, in capitals or not."""
        return next((space for space in self.all() if which == space.id or which.casefold() == space.name.casefold()), None)

    def create(self, name: str, description: str | None = None) -> SharedSpace:
        made = SharedSpace(new_id("s"), self._free(name), datetime.now().astimezone().isoformat(timespec="seconds"), " ".join((description or DESCRIPTION).split()))
        with self._file.changing() as entries:
            entries.append(vars(made).copy())
        return made

    def change(self, space: str, name: str | None = None, description: str | None = None) -> SharedSpace:
        """Gives a space another name or description."""
        given = {**({"name": self._free(name, space)} if name else {}), **({"description": " ".join(description.split())} if description else {})}
        with self._file.changing() as entries:
            next(entry for entry in entries if entry["id"] == space).update(given)
        found = self.find(space)
        assert found is not None
        return found

    def remove(self, space: str) -> None:
        """Deletes a space, with what devices shared there. Their own pages stay."""
        with self._file.changing() as entries:
            entries[:] = [entry for entry in entries if entry["id"] != space]
        shutil.rmtree(self.folder / space, ignore_errors=True)
        with self._lock:
            index = self._indexes.pop(space, None) or self._index(space)
        index.drop()

    def _free(self, name: str, space: str | None = None) -> str:
        """A name as it's kept, if a shared space can have it."""
        name = " ".join(name.split())
        if name.casefold() in (FIRST_SPACE, *RESERVED):
            raise SpaceError(f"{name} always means a space of your own, so no other can have that name")
        if not NAME.fullmatch(name):
            raise SpaceError(f"{name!r} isn't a name for a shared space: letters, digits, spaces, and simple punctuation, at most 48")
        if name.casefold() in {other.casefold() for other in (*self._taken(), *(one.name for one in self.all() if one.id != space))}:
            raise SpaceTaken(f"there's already a space named {name!r}")
        return name

    # What each device shares

    def parts(self, space: str) -> dict[str, dict]:
        """What each device shares with a space, by its key: the device's ID, with LINKED after it for the knowr on it. A
        file that can't be read, or isn't right, counts as none, so it's shared again."""
        found = {}
        for key in self.keys(space):
            path = self.folder / space / f"{key}.json"
            try:
                seen, part = _signature(path), json.loads(path.read_bytes())
                if self._right.get(path) != seen:
                    _check_part(space, part)
                    self._right[path] = seen
                found[key] = part
            except (OSError, ValueError, CopyError) as error:
                log.warning("what %s shares with space %s can't be read: %s", key, space, error)
        return found

    def keys(self, space: str) -> list[str]:
        """The keys of the devices that share something with a space."""
        return [path.stem for path in sorted((self.folder / space).glob("d_*.json"))]

    def put(self, space: str, key: str, pages: list[dict], as_of: str | None = None) -> bool:
        """Keeps what a device shares with a space, in place of what it did before, and says whether that changed."""
        path = self.folder / space / f"{key}.json"
        if not pages:
            there = path.exists()
            path.unlink(missing_ok=True)
            return there
        text = json.dumps({"as_of": as_of, "pages": pages}, ensure_ascii=False, separators=(",", ":"))
        with contextlib.suppress(OSError):
            if path.read_bytes() == text.encode():
                self._right[path] = _signature(path)
                return False
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        edit.write(path, text, 0o600)
        self._right[path] = _signature(path)
        return True

    # Reading it

    def index(self, space: str) -> CopyIndex:
        with self._lock:
            if space not in self._indexes:
                self._indexes[space] = self._index(space)
            return self._indexes[space]

    def _index(self, space: str) -> CopyIndex:
        return CopyIndex(self.cache / f"{space}.duckdb", space, self._model)

    def indexes(self) -> list[CopyIndex]:
        return [self.index(space.id) for space in self.all()]

    def gather(self, space: SharedSpace, here: Device, devices: Mapping[str, tuple[str, str]]) -> dict:
        """Brings a space's index up to date with what devices share there, and returns all of it as a copy. devices has the
        name of each device, and of its user."""
        copy = together(space, self.parts(space.id), here, devices)
        body, etag = packed(copy)
        index = self.index(space.id)
        if index.etag != etag:
            index.fill(copy, etag, datetime.now().astimezone())
        return copy

    def close(self) -> None:
        with self._lock:
            for index in self._indexes.values():
                index.close()
            self._indexes.clear()


def _signature(path: Path) -> tuple[int, int, int]:
    """What tells whether a file changed."""
    status = path.stat()
    return status.st_ino, status.st_mtime_ns, status.st_size


def _check_part(space: str, part: Any) -> None:
    """Raises unless this is what a device shares with a space, as put() keeps it."""
    try:
        if part["as_of"] is not None:
            datetime.fromisoformat(part["as_of"])
        pages = part["pages"]
    except (KeyError, TypeError) as error:
        raise CopyError(f"it isn't what a device shares: {error}") from None
    if not isinstance(pages, list):
        raise CopyError("it isn't what a device shares")
    received(SharedSpace(space, "Pages", ""), Device("d_aaaaaaaaaaaa", "", ""), pages)


def digest(pages: list[dict]) -> str:
    """What tells whether what a device shares is what a space has from it."""
    return hashlib.sha256(json.dumps(pages, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def received(space: SharedSpace, device: Device, pages: list) -> list[dict]:
    """What the knowr on a device says it shares, checked, with only what a shared space keeps of it."""
    try:
        pages = [
            {"path": page["path"], "title": page["title"], "changed": page["changed"], "sections": [
                {"path": section["path"], "claims": [{name: claim[name] for name in FIELDS if name in claim} for claim in section["claims"]]} for section in page["sections"]
            ]}
            for page in pages
        ]  # fmt: skip
        cited = [{**page, "sections": [{**section, "claims": [{**claim, "sources": [0]} for claim in section["claims"]]} for section in page["sections"]]} for page in pages]
        body, _ = packed(_copy(space, device, [{"device": device.id, "sets_rules": False}], cited))
    except (KeyError, TypeError, ValueError) as error:
        raise CopyError(f"what came isn't a list of pages: {error}") from None
    if opened(body, space.id)["pages"] != cited:
        raise CopyError("what came has a character that a terminal acts on")
    if any(page_kind(page["path"]) == "policy" for page in pages):
        raise CopyError("a policy page can't be shared")
    return pages


def together(space: SharedSpace, parts: Mapping[str, dict], here: Device, devices: Mapping[str, tuple[str, str]]) -> dict:
    """What a shared space holds, as a copy: each page once, and where several devices share it, what each says under its
    name. A claim that two of them have is in it once. Where they have another one by the same ID, both are in it, and what
    comes from here keeps the ID."""
    pages: dict[str, dict] = {}
    sources: list[dict] = []
    seen: dict[str, tuple] = {}
    several = {path for path, times in Counter(page["path"] for part in parts.values() for page in part["pages"]).items() if times > 1}
    for number, (key, part) in enumerate(sorted(parts.items(), key=lambda one: one[0].endswith(LINKED))):
        name, author = devices.get(key.removesuffix(LINKED), (None, None))
        sources.append({"device": key, "preset": PRESET, "sets_rules": False, **({"label": name} if name else {}), **({"author": author} if author else {})})
        for page in part["pages"]:
            held = pages.setdefault(page["path"], {**page, "sections": []})
            held["changed"] = max(held["changed"], page["changed"])
            for section in page["sections"]:
                claims = [{**claim, "id": called, "sources": [number]} for claim in section["claims"] if (called := _called(claim, (page["path"], section["path"], claim), seen))]
                path = [f"From {name or 'another device'}", *section["path"]][:6] if page["path"] in several else section["path"]
                if claims:
                    held["sections"].append({"path": path, "claims": claims})
    return _copy(space, here, sources, sorted((page for page in pages.values() if page["sections"]), key=lambda page: page["path"]))


def _called(claim: dict, said: tuple, seen: dict[str, tuple]) -> str | None:
    """The ID that a claim has in a shared space: its own, or one made from what it says and where, if that's another
    claim's there. None if the same claim is there already."""
    for turn in count():
        called = claim["id"] if turn == 0 else _made_id(said, turn)
        if called not in seen:
            seen[called] = said
            return called
        if seen[called] == said:
            return None


def _made_id(said: tuple, turn: int) -> str:
    digits = hashlib.sha256(json.dumps([*said, turn], ensure_ascii=False).encode()).digest()
    return "k" + "".join(changes.ALPHABET[digit % 32] for digit in digits[:6])


def _copy(space: SharedSpace, here: Device, sources: list[dict], pages: list[dict]) -> dict:
    return {
        "schema": SCHEMA,
        "space": {"id": space.id, "name": space.name, "kind": "shared", "description": space.description},
        "device": {"id": here.id, "name": here.name},
        "ask": {"default_budget": 2000},
        "map": {"enabled": True, "keywords": 8, "summary": True},
        "user_files": [],
        "sources": sources,
        "pages": pages,
    }


def check(root: Path) -> None:
    """Reads shared.yaml, which raises if it isn't as it should be."""
    ListFile(root / FILE, "shared", HEADER).read()
