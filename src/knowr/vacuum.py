"""The vacuum: reads memory files from mounted folders and pushes new and changed ones to a space, in batches.

It only reads. Files are opened read-only without following links, and only where a preset or a folder's
include globs allow. It reaches knowr through the API, like any other client.
"""

import hashlib
import os
import re
import signal
import stat
import threading
import time
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from functools import cache
from pathlib import Path, PurePosixPath
from typing import IO

import yaml

from knowr import __version__, files, projects
from knowr.client import Client, ServiceError, Unreachable
from knowr.health import stamp
from knowr.intake import MAX_SOURCE_BYTES
from knowr.words import plural

FOLDERS_ROOT = Path("/folders")
BATCH_BYTES = 4_000_000
BATCH_SOURCES = 200
DEFAULT_INTERVAL = 60.0
DEFAULT_SETTLE = 300.0
STALE_EXIT = 75
RACY = 2.0
DURATION = re.compile(r"(\d+(?:\.\d+)?)([smh]?)")
USER_FILES = "user files"
SKIPPED_FOLDERS = ("node_modules", "vendor")
"""Folders of other people's code, which ** in a mount never enters."""
CLIENT = f"knowr vacuum {__version__}"


REMOTE = re.compile(r'^\s*\[remote "(?P<name>[^"\n]+)"\]\s*\n(?:(?!\s*\[).*\n)*?\s*url\s*=\s*(?P<url>.+)$', re.M)
"""A remote and its address in a repository's config file."""
ADDRESS = re.compile(r"(?:[a-z+]+://)?(?:[^@/\s]+@)?(?P<host>[A-Za-z0-9.-]+)(?::\d+(?=/))?[:/]/?(?P<owner>[A-Za-z0-9._~-]+)/.+")
UNKNOWN_OWNER = "somewhere else"
"""The owner of a repository whose address doesn't name one."""


class VacuumError(Exception):
    """A vacuum file or option the vacuum can't use."""


# Presets


@dataclass(frozen=True)
class Mount:
    """A file or folder knowr-vacuum may mount, relative to the folder; * stands for one name, and ** at the start for
    any number of folders. With the option in whole, the folder before the first * is mounted instead, so the vacuum sees
    folders made later."""

    kind: str
    pattern: str
    option: str | None = None
    whole: str | None = None


@dataclass(frozen=True)
class Rule:
    """A glob the vacuum may read, the origin label its files get, and where the project is in the path."""

    glob: str
    label: str
    option: str | None = None
    parse: str | None = None
    project: int | None = None
    """Which part of the path, counted from 0, names the project."""
    about: str | None = None


@dataclass(frozen=True)
class Preset:
    name: str
    tool: str
    path: str | None
    """The tool's folder on the host; None for a preset that reads each project a folder lists."""
    env: str | None
    mounts: tuple[Mount, ...]
    rules: tuple[Rule, ...]
    never: tuple[str, ...]

    @property
    def projects(self) -> bool:
        """Whether everything is relative to each project a folder lists, instead of one folder."""
        return self.path is None

    @property
    def options(self) -> frozenset[str]:
        return frozenset(entry.option for entry in (*self.mounts, *self.rules) if entry.option) | {entry.whole for entry in self.mounts if entry.whole}


def preset_names() -> tuple[str, ...]:
    return files.preset_names()


@cache
def load_preset(name: str) -> Preset:
    """A preset from the package, checked by its schema; VacuumError if there's none by that name."""
    if name not in files.preset_names():
        raise VacuumError(f"there's no preset named {name!r}; the presets are {', '.join(files.preset_names())}")
    label = f"presets/{name}.yaml"
    data = files.parse_yaml(files.preset_text(name), "preset", label)
    if ("path" in data) == ("projects" in data):
        raise VacuumError(f"{label}: a preset has either path or projects")
    preset = Preset(
        name,
        data["tool"],
        data["path"].rstrip("/") if "path" in data else None,
        data.get("env"),
        _mounts(data["mount"]),
        tuple(_rule(entry, label) for entry in data["read"]),
        tuple(data.get("never", ())),
    )
    if preset.projects and any(rule.project is not None for rule in preset.rules):
        raise VacuumError(f"{label}: each project is a folder, so its globs can't use {{project}}")
    if not preset.projects and any(mount.pattern.startswith("**/") for mount in preset.mounts):
        raise VacuumError(f"{label}: only a preset for projects can mount files at any depth")
    return preset


def _mounts(entries: list[dict]) -> tuple[Mount, ...]:
    return tuple(Mount("file" if "file" in entry else "folder", entry.get("file") or entry["folder"], entry.get("option"), entry.get("whole")) for entry in entries)


def _rule(entry: dict, label: str) -> Rule:
    parts = entry["glob"].split("/")
    marked = [index for index, part in enumerate(parts) if "{project}" in part]
    if len(marked) > 1 or (marked and (parts[marked[0]] != "{project}" or "**" in parts[: marked[0]])):
        raise VacuumError(f"{label}: {entry['glob']}: {{project}} must be a whole part of the path, once, with no ** before it")
    glob = "/".join("*" if part == "{project}" else part for part in parts)
    return Rule(glob, entry["label"], entry.get("option"), entry.get("parse"), marked[0] if marked else None, entry.get("about"))


@dataclass(frozen=True)
class Folder:
    """A mounted folder to read, and how its origins name it on the host."""

    name: str
    root: Path
    display: str | None
    """Its path on the host; None for a folder that lists projects."""
    preset: str | None = None
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    kind: str | None = None
    enable: tuple[str, ...] = ()
    """The preset's options this folder turns on."""
    projects: tuple[str, ...] = ()
    """Host folders of the projects it reads, for a preset that reads projects; the nth is mounted at n."""
    find: tuple[str, ...] = ()
    """Host folders whose own folders are projects; each is mounted whole, after the projects."""
    owners: tuple[str, ...] = ()
    """Whose repositories count as the person's among the projects it finds, such as github.com/rowan."""
    mine: tuple[str, ...] = ()
    not_mine: tuple[str, ...] = ()

    @property
    def places(self) -> tuple[tuple[str, str], ...]:
        """Each place its files are: under root, and on the host."""
        if self.display is None:
            return tuple((str(index), project) for index, project in enumerate((*self.projects, *self.find)))
        return (("", self.display),)

    @property
    def prefixes(self) -> tuple[str, ...]:
        """How the origin paths of this folder's files start."""
        return tuple(f"{display}/" for _, display in self.places)

    def collects(self, tool: str, path: str) -> bool:
        """Whether it reads files with this origin path, whether or not the file is there."""
        if tool != self.tool:
            return False
        if any(path.startswith(f"{project}/") for project in self.not_mine):
            return False
        parents = {f"{parent}/" for parent in self.find}
        for prefix in self.prefixes:
            relative = path.removeprefix(prefix)
            if relative != path and prefix in parents and not any(path.startswith(f"{project}/") for project in self.projects):
                relative = relative.partition("/")[2]
            if relative in ("", path) or _excluded(self, relative):
                continue
            globs, never = self.include, ()
            if self.preset:
                preset = load_preset(self.preset)
                globs, never = tuple(rule.glob for rule in preset.rules if self.enabled(rule)), preset.never
            if any(PurePosixPath(relative).full_match(glob) for glob in globs) and not any(PurePosixPath(relative).full_match(glob) for glob in never):
                return True
        return False

    @property
    def tool(self) -> str:
        return load_preset(self.preset).tool if self.preset else "files"

    def enabled(self, entry: Mount | Rule) -> bool:
        return entry.option is None or entry.option in self.enable


@dataclass(frozen=True)
class Candidate:
    """A file a folder allows, the batch it joins, and its origin label."""

    folder: Folder
    relative: str
    batch: str
    origin_label: str
    project: str | None = None
    skip: str | None = None
    """Why the vacuum reports this entry instead of reading it."""
    parse: str | None = None
    """How to read details from the file into its origin, such as claude-memory."""
    shown: str | None = None
    """The file's path on the host, when it isn't under the folder's own path."""

    @property
    def path(self) -> Path:
        return self.folder.root / self.relative

    @property
    def display(self) -> str:
        return self.shown or f"{self.folder.display}/{self.relative}"


@dataclass(frozen=True)
class Found:
    """A file's text, read once, with what's needed to tell whether it changed."""

    candidate: Candidate
    text: str
    sha256: str
    modified: float
    signature: tuple[int, int, int]
    """Inode, size, and modification time; zeros when the file was modified too recently to trust them."""

    def origin(self) -> dict:
        candidate = self.candidate
        origin = {
            "tool": candidate.folder.tool,
            "label": candidate.origin_label,
            "path": candidate.display,
            "project": candidate.project,
            "memory": memory(self.text) if candidate.parse == "claude-memory" else None,
            "modified_at": datetime.fromtimestamp(self.modified).astimezone().replace(microsecond=0).isoformat(),
        }
        if candidate.folder.kind:
            origin["kind"] = candidate.folder.kind
        return origin

    def request(self) -> dict:
        media_type = "text/plain" if self.candidate.relative.lower().endswith(".txt") else "text/markdown"
        return {"source": self.text, "media_type": media_type, "origin": self.origin()}


@dataclass(frozen=True)
class Skipped:
    candidate: Candidate
    reason: str


# Finding files


def candidates(folder: Folder, found: Collection["Project"] | None = None) -> list[Candidate]:
    """The files a folder allows. found has the projects there are in the folders it finds them in, if they're known."""
    if folder.preset:
        return _preset_candidates(folder, found_projects(folder) if found is None else found)
    return _matching(folder)


@dataclass(frozen=True)
class Project:
    """A project in a folder that holds projects."""

    path: str
    """Its folder on the host."""
    owner: str | None
    """Whose repository it is, by the address it's fetched from, such as github.com/rowan; None without one."""
    mine: bool
    """Whether it's the person's, or else it waits for them to say."""
    files: tuple[Candidate, ...]


def found_projects(folder: Folder, collected: Collection[str] = ()) -> list[Project]:
    """The projects in the folders that a folder finds them in: each folder with files the preset reads, but not one
    that's listed on its own or left out, a link, or another working tree of a repository. A project is the person's
    if they said so, knowr has files from it, its repository is one of their own, or it isn't anyone else's."""
    preset = load_preset(folder.preset) if folder.find and folder.preset else None
    found = []
    for number, parent in enumerate(folder.find, start=len(folder.projects)):
        try:
            names = sorted(entry.name for entry in os.scandir(folder.root / str(number)) if entry.is_dir(follow_symlinks=False) and not entry.name.startswith("."))
        except OSError:
            continue
        for name in names:
            path, place = f"{parent}/{name}", f"{number}/{name}"
            base = folder.root / place
            if path in folder.projects or path in folder.not_mine or path in folder.find or _is_file(base / ".git"):
                continue
            allowed = tuple(candidate for candidate in _mounted(folder, preset, place, path) if not _nested(base, candidate.path))
            if allowed:
                owner = _owner(base)
                mine = path in folder.mine or path in collected or owner is None or any(owner.lower() == one.lower() for one in folder.owners)
                found.append(Project(path, owner, mine, allowed))
    return found


def _nested(project: Path, path: Path) -> bool:
    """Whether a file is in another repository inside a project."""
    return any((parent / ".git").exists() for parent in path.parents if parent != project and parent.is_relative_to(project))


def _owner(project: Path) -> str | None:
    """The host and owner in the address a project's repository is fetched from: its origin, or else its first remote."""
    path = project / ".git" / "config"
    try:
        text = path.read_text(encoding="utf-8", errors="replace") if _is_file(path) and _is_dir(project / ".git") else ""
    except OSError:
        return UNKNOWN_OWNER
    remotes = {match["name"]: match["url"].strip() for match in REMOTE.finditer(text)}
    if not remotes:
        return None
    match = ADDRESS.fullmatch(remotes.get("origin") or next(iter(remotes.values())))
    return f"{match['host'].lower()}/{match['owner']}" if match else UNKNOWN_OWNER


def _preset_candidates(folder: Folder, found: Collection["Project"]) -> list[Candidate]:
    """What a preset folder's read rules allow, in its mounts' order, never through a link, less what it excludes.

    A link inside a mounted folder is reported as skipped; one at a mount's own path is left to knowr-vacuum,
    which reports it on the host and doesn't mount it. For a folder that lists projects, each project's files follow
    the last one's, named by the project's host path, which is also their project, and the excludes apply to each. The
    projects it finds, but for those that wait for the person to say whose they are, come after the ones it lists."""
    preset = load_preset(folder.preset or "")
    listed = folder.places[: len(folder.projects)] if folder.find else folder.places
    return [candidate for prefix, display in listed for candidate in _mounted(folder, preset, prefix, display if preset.projects else None)] + [
        candidate for project in found if project.mine for candidate in project.files
    ]


def _mounted(folder: Folder, preset: Preset, prefix: str, project: str | None) -> list[Candidate]:
    """What the preset's rules allow under folder.root/prefix, in its mounts' order."""
    base = folder.root / prefix if prefix else folder.root
    allowed = [rule for rule in preset.rules if folder.enabled(rule)]
    found: list[Candidate] = []
    seen: set[str] = set()
    under = cache(_folders_under)
    for mount in preset.mounts:
        if not folder.enabled(mount):
            continue
        for relative in expand(base, mount.pattern, under):
            if mount.kind == "file":
                entries = [(relative, False)] if _is_file(base / relative) else []
            elif _is_dir(base / relative):
                entries = _folder(base, relative)
            else:
                entries = []
            for path, link in entries:
                if path in seen or _excluded(folder, path):
                    continue
                seen.add(path)
                rule = next((rule for rule in allowed if PurePosixPath(path).full_match(rule.glob)), None)
                if link:
                    found.append(_candidate(folder, prefix, path, rule, project, "symbolic link"))
                elif rule and not any(PurePosixPath(path).full_match(glob) for glob in preset.never):
                    found.append(_candidate(folder, prefix, path, rule, project))
    return found


def _candidate(folder: Folder, prefix: str, path: str, rule: Rule | None, listed: str | None, skip: str | None = None) -> Candidate:
    relative = f"{prefix}/{path}" if prefix else path
    shown = f"{listed}/{path}" if listed else None
    if rule is None:
        return Candidate(folder, relative, f"project {listed}" if listed else USER_FILES, "", listed, skip=skip, shown=shown)
    project = listed or (path.split("/")[rule.project] if rule.project is not None else None)
    batch = f"project {project}" if project else USER_FILES
    return Candidate(folder, relative, batch, rule.label, project, skip, rule.parse, shown)


def _folder(root: Path, folder: str) -> list[tuple[str, bool]]:
    """Every regular file and link in a folder and its subfolders, relative to root and sorted, with whether it's a link."""
    found = []
    for directory, names, file_names in os.walk(root / folder, followlinks=False):
        here = Path(directory)
        for name in names + file_names:
            path = here / name
            if path.is_symlink():
                found.append((path.relative_to(root).as_posix(), True))
            elif name in file_names and _is_file(path):
                found.append((path.relative_to(root).as_posix(), False))
    return sorted(found)


def expand(root: Path, pattern: str, under: Callable[[Path], list[str]] | None = None) -> list[str]:
    """The paths under root a mount pattern names, sorted: each * matches one name that doesn't start with a dot, a **
    at the start matches any number of folders but hidden ones and other people's code, and every folder on the way
    must be a real folder, not a link. under finds the folders ** matches, when several patterns share them."""
    found = [""]
    for part in pattern.split("/"):
        following = []
        for prefix in found:
            folder = root / prefix if prefix else root
            if prefix and not _is_dir(folder):
                continue
            if part == "**":
                following += (under or _folders_under)(root)
            elif part == "*":
                try:
                    names = sorted(entry.name for entry in os.scandir(folder) if not entry.name.startswith("."))
                except OSError:
                    names = []
                following += [f"{prefix}/{name}" if prefix else name for name in names]
            else:
                following.append(f"{prefix}/{part}" if prefix else part)
        found = following
    return found


def _folders_under(root: Path) -> list[str]:
    """root, as an empty path, and every folder under it that ** in a mount pattern matches, sorted."""
    found = []
    for directory, names, _ in os.walk(root, followlinks=False):
        names[:] = [name for name in names if not name.startswith(".") and name not in SKIPPED_FOLDERS and _is_dir(Path(directory) / name)]
        relative = Path(directory).relative_to(root).as_posix()
        found.append("" if relative == "." else relative)
    return sorted(found)


def _matching(folder: Folder) -> list[Candidate]:
    found = []
    for relative in _walk(folder.root, ""):
        if any(PurePosixPath(relative).full_match(glob) for glob in folder.include) and not _excluded(folder, relative):
            found.append(Candidate(folder, relative, folder.name, folder.name))
    return found


def _excluded(folder: Folder, relative: str) -> bool:
    return any(PurePosixPath(relative).full_match(glob) for glob in folder.exclude)


def unmounted(folder: Folder) -> list[str]:
    """Folders a preset folder excludes whole, written as a literal path and /**, which knowr-vacuum doesn't mount."""
    if not folder.preset:
        return []
    folders = []
    for glob in folder.exclude:
        folder = glob.removesuffix("/**")
        if folder != glob and folder and not set(folder) & set("*?[]\\") and all(character.isprintable() for character in folder):
            folders.append(folder.strip("/"))
    return folders


def _walk(root: Path, folder: str) -> list[str]:
    """Regular files under root/folder, as paths relative to root, never following links."""
    start = root / folder if folder else root
    if not _is_dir(start):
        return []
    found = []
    for directory, names, file_names in os.walk(start, followlinks=False):
        names.sort()
        for name in sorted(file_names):
            path = Path(directory) / name
            if _is_file(path):
                found.append(path.relative_to(root).as_posix())
    return sorted(found)


def _is_file(path: Path) -> bool:
    try:
        return stat.S_ISREG(path.lstat().st_mode)
    except OSError:
        return False


def _is_dir(path: Path) -> bool:
    try:
        return stat.S_ISDIR(path.lstat().st_mode)
    except OSError:
        return False


def read(candidate: Candidate) -> Found | Skipped | None:
    """Reads a file read-only without following a link; None if it's gone."""
    if candidate.skip:
        return Skipped(candidate, candidate.skip)
    try:
        descriptor = os.open(candidate.path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as error:
        return Skipped(candidate, f"can't open it: {error.strerror}")
    with os.fdopen(descriptor, "rb") as handle:
        status = os.fstat(handle.fileno())
        if not stat.S_ISREG(status.st_mode):
            return Skipped(candidate, "not a regular file")
        data = handle.read(MAX_SOURCE_BYTES + 1)
    if len(data) > MAX_SOURCE_BYTES:
        return Skipped(candidate, f"larger than {MAX_SOURCE_BYTES:,} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return Skipped(candidate, "not UTF-8 text")
    if not text.strip():
        return Skipped(candidate, "empty")
    signature = (status.st_ino, status.st_size, status.st_mtime_ns)
    if status.st_mtime >= time.time() - RACY:
        signature = (0, 0, 0)
    return Found(candidate, text, hashlib.sha256(data).hexdigest(), status.st_mtime, signature)


def memory(text: str) -> dict | None:
    """A Claude Code memory's name, description, and type, from its frontmatter."""
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 3)
    if end < 0:
        return None
    try:
        data = yaml.load(text[4:end], Loader=yaml.BaseLoader)
    except yaml.YAMLError:
        return None
    if not isinstance(data, dict):
        return None
    metadata = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    fields = {}
    for key in ("name", "description", "type"):
        value = data.get(key, metadata.get(key))
        if isinstance(value, str):
            fields[key] = value[:500]
    return fields or None


# Folders


def preset_folder(preset: str, root: Path | None, display: str | None) -> Folder:
    loaded = load_preset(preset)
    if loaded.path is None:
        raise VacuumError(f"list the {preset} to read under Vacuum on the web UI's Configuration page, or in a vacuum file")
    return Folder(preset, root or FOLDERS_ROOT / preset, (display or loaded.path).rstrip("/"), preset)


@dataclass(frozen=True)
class VacuumFile:
    """What a vacuum file lists, for the space it names by its name or ID, if it names one."""

    space: str | None
    folders: list[Folder]
    interval: float | None
    settle: float | None


def load_folders(path: Path, root: Path = FOLDERS_ROOT) -> VacuumFile:
    """Reads a vacuum file (vacuum.yaml); each folder is mounted at root/<name>."""
    data = files.load_yaml(path, "vacuum")
    return _folders(data, root)


def parse_folders(text: str, root: Path = FOLDERS_ROOT, name: str = "the vacuum file") -> VacuumFile:
    return _folders(files.parse_yaml(text, "vacuum", name), root)


def _folders(data: dict, root: Path) -> VacuumFile:
    folders, names = [], set()
    for entry in data["folders"]:
        name = entry["name"]
        if name in names:
            raise VacuumError(f"two folders are named {name!r}")
        names.add(name)
        preset = entry.get("preset")
        if preset is None and not entry.get("include"):
            raise VacuumError(f"folder {name!r} needs include, or a preset")
        if preset is not None and "include" in entry:
            raise VacuumError(f"folder {name!r} has a preset, which decides what to read; use exclude to leave files out")
        enable = tuple(entry.get("enable", ()))
        if enable and preset is None:
            raise VacuumError(f"folder {name!r} turns on options, which only a preset has")
        if preset is not None:
            unknown = sorted(set(enable) - load_preset(preset).options)
            if unknown:
                raise VacuumError(f"folder {name!r}: preset {preset} has no option named {', '.join(unknown)}")
        projects, find = tuple(entry.get("projects", ())), tuple(entry.get("find", ()))
        found = {key: tuple(entry.get(key, ())) for key in ("owners", "mine", "not_mine")}
        reads_projects = preset is not None and load_preset(preset).projects
        if (projects or find or any(found.values())) and not reads_projects:
            raise VacuumError(f"folder {name!r} lists projects, which only the projects preset takes")
        if reads_projects and not (projects or find):
            raise VacuumError(f"folder {name!r} needs find, a folder that holds your projects, or projects, the project folders to read")
        if any(found.values()) and not find:
            raise VacuumError(f"folder {name!r} has {', '.join(key for key, value in found.items() if value)}, which goes with find")
        if reads_projects and "path" in entry:
            raise VacuumError(f"folder {name!r} lists projects, so it takes no path")
        host_path = entry.get("path") or (load_preset(preset).path if preset else None)
        if not host_path and not reads_projects:
            raise VacuumError(f"folder {name!r} needs a path")
        folders.append(
            Folder(
                name,
                root / name,
                host_path.rstrip("/") if host_path else None,
                preset,
                tuple(entry.get("include", ())),
                tuple(entry.get("exclude", ())),
                entry.get("kind"),
                enable,
                projects,
                find,
                **found,
            )
        )
    watch = data.get("watch") or {}
    interval = duration(watch["interval"]) if "interval" in watch else None
    settle = duration(watch["settle"]) if "settle" in watch else None
    return VacuumFile(data.get("space"), folders, interval, settle)


def mounts(folders: Iterable[Folder], env: bool = False) -> str:
    """What knowr-vacuum mounts, as lines of tab-separated fields.

    A folder line: `folder`, the name, the preset (or -), the host path (or - for one that lists projects), the host
    variable that replaces the path when it's set (or -; only with env), and the folders not to mount, joined by the
    unit separator (0x1F). Then, for a preset folder, a line per mount its options allow: `mount`, the folder's name,
    the host folder the pattern is relative to (. for the folder's path, or a project's path), where it goes under the
    folder's mount point (. for the mount point itself, or a project's number), file or folder, and the pattern, where
    * matches one name, ** at the start any number of folders, and . is the folder itself."""
    lines = []
    for folder in folders:
        preset = load_preset(folder.preset) if folder.preset else None
        variable = preset.env if preset and env and preset.env else "-"
        lines.append(f"folder\t{folder.name}\t{folder.preset or '-'}\t{folder.display or '-'}\t{variable}\t{chr(0x1F).join(unmounted(folder))}\n")
        if preset:
            for place, display in folder.places:
                where = f"{display}\t{place}" if preset.projects else ".\t."
                if display in folder.find:
                    lines.append(f"mount\t{folder.name}\t{where}\tfolder\t.\n")
                    continue
                lines += [f"mount\t{folder.name}\t{where}\t{mount.kind}\t{mount.pattern.partition('/*')[0] if mount.whole in folder.enable else mount.pattern}\n" for mount in preset.mounts if folder.enabled(mount)]
    return "".join(lines)


def mounted(folders: Iterable[Folder]) -> str:
    """What marks each folder's mounts, as name=mark, so the vacuum can tell a folder whose mounts have changed."""
    return ",".join(f"{folder.name}={hashlib.sha256(mounts([folder]).encode()).hexdigest()[:12]}" for folder in folders)


def single_files(folder: Folder) -> list[Path]:
    """The files a preset folder mounts on their own that are there now."""
    if not folder.preset:
        return []
    preset = load_preset(folder.preset)
    found = []
    for place, display in folder.places:
        base = folder.root / place if place else folder.root
        under = cache(_folders_under)
        for mount in () if display in folder.find else preset.mounts:
            if mount.kind == "file" and folder.enabled(mount):
                found += [base / relative for relative in expand(base, mount.pattern, under) if _is_file(base / relative)]
    return found


def duration(text: str) -> float:
    """Seconds from 90, 90s, 5m, or 1h."""
    match = DURATION.fullmatch(text.strip())
    if not match:
        raise VacuumError(f"{text!r} isn't a duration such as 90s, 5m, or 1h")
    return float(match.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600}[match.group(2)]


# Planning and sending


@dataclass
class Plan:
    new: list[Found]
    changed: list[Found]
    unchanged: list[Found]
    skipped: list[Skipped]
    deleted: list[dict]
    """The origins of files that knowr shows but the folders no longer have."""

    @property
    def to_send(self) -> list[Found]:
        return sorted(self.new + self.changed, key=_order)


def plan(client: Client, space: str, folders: Iterable[Folder]) -> Plan:
    """Reads every allowed file and compares it with the latest source from its origin path."""
    folders = list(folders)
    known = known_origins(client, space, folders)
    result = Plan([], [], [], [], [])
    seen = set()
    for folder in folders:
        for candidate in candidates(folder, found_projects(folder, _collected(known[folder.tool].values()))):
            found = read(candidate)
            if found is None:
                continue
            seen.add(candidate.display)
            if isinstance(found, Skipped):
                result.skipped.append(found)
                continue
            latest = known[folder.tool].get(candidate.display)
            if latest is None or latest.get("deleted"):
                result.new.append(found)
            elif latest["sha256"] != found.sha256:
                result.changed.append(found)
            else:
                result.unchanged.append(found)
    rows = {path: row for folder in folders for path, row in shown(known, folder).items() if path not in seen}
    result.deleted += [row for _, row in sorted(rows.items())]
    return result


def unread_projects(folders: Iterable[Folder], origins: Iterable[dict]) -> int:
    """How many projects an agent has notes about whose own files the folders don't collect."""
    folders = list(folders)
    noted = {row["project"] for row in origins if row.get("project") and row.get("tool") != "projects"}
    return projects.unread(noted, [project for folder in folders for project in (*folder.projects, *folder.not_mine)], [parent for folder in folders for parent in folder.find])


def _collected(origins: Iterable[dict]) -> set[str]:
    """The projects that files come from, less those that are gone."""
    return {row["project"] for row in origins if row.get("project") and not row.get("deleted")}


def shown(known: dict[str, dict[str, dict]], folder: Folder) -> dict[str, dict]:
    """The origins under a folder whose latest source isn't a deletion record, each with its tool. A project that isn't
    mounted has none, so its files don't count as deleted, and neither has a folder of projects with no folder in it, as
    when its disk is gone."""
    prefixes = tuple(f"{display}/" for place, display in folder.places if (folder.root / place).is_dir() and (display not in folder.find or _holds_folders(folder.root / place)))
    return {path: {**row, "tool": folder.tool} for path, row in known[folder.tool].items() if path.startswith(prefixes) and not row.get("deleted")}


def _holds_folders(path: Path) -> bool:
    try:
        return any(entry.is_dir(follow_symlinks=False) and not entry.name.startswith(".") for entry in os.scandir(path))
    except OSError:
        return False


def deletion(origin: dict, when: datetime, what: str = "No longer in its folder") -> dict:
    """A record that a file knowr shows is gone; it names the file, so ask stops showing it."""
    fields = {"tool": origin["tool"], "label": origin.get("label") or "unknown", "path": origin["path"], "deleted": True}
    if origin.get("project"):
        fields["project"] = origin["project"]
    last = f"Last version: {origin['source']}\n" if origin.get("source") else ""
    text = f"{what}: {origin['path']}\n{last}Noticed: {when.astimezone().replace(microsecond=0).isoformat()}\n"
    return {"source": text, "media_type": "text/plain", "origin": fields}


def record_deletions(client: Client, space: str, origins: list[dict], when: datetime) -> list[str]:
    """Sends a deletion record for each origin and returns the report lines."""
    lines = []
    for start in range(0, len(origins), BATCH_SOURCES):
        chunk = [deletion(origin, when) for origin in origins[start : start + BATCH_SOURCES]]
        answer = client.post("s", space, "batch", body={"sources": chunk, "client": CLIENT})
        for item, result in zip(chunk, answer["results"]):
            path = item["origin"]["path"]
            stored = result["status"] != "rejected"
            lines.append(f"Recorded as deleted: {path}" if stored else f"Rejected the deletion record for {path}: {result['error']}")
    return lines


def known_origins(client: Client, space: str, folders: Iterable[Folder]) -> dict[str, dict[str, dict]]:
    """The latest source from each origin path, for each tool the folders use."""
    known = {}
    for tool in sorted({folder.tool for folder in folders}):
        known[tool] = {row["path"]: row for row in client.get("s", space, "origins", tool)["origins"]}
    return known


@dataclass(frozen=True)
class Sent:
    batch: str
    changes: list[str]
    results: list[tuple[Found, dict]]


def send(client: Client, space: str, found: list[Found], named: bool = False) -> list[Sent]:
    """Pushes files as one batch per project or folder, in requests the service accepts; named puts the
    folder's name in each batch's label, for a run with more than one folder."""
    sent = []
    for batch, items in _by_batch(found, named):
        for chunk in _chunks(items):
            answer = client.post("s", space, "batch", body={"sources": [item.request() for item in chunk], "client": CLIENT})
            sent.append(Sent(batch, answer["changes"], list(zip(chunk, answer["results"]))))
    return sent


def _by_batch(found: list[Found], named: bool = False) -> list[tuple[str, list[Found]]]:
    """Files grouped by folder and batch, each group with its label."""
    groups: dict[tuple[str, str], list[Found]] = {}
    for item in sorted(found, key=_order):
        groups.setdefault((item.candidate.folder.name, item.candidate.batch), []).append(item)
    return [(f"{name} {batch}" if named and batch != name else batch, items) for (name, batch), items in groups.items()]


def _order(found: Found) -> tuple:
    candidate = found.candidate
    return (candidate.folder.name, candidate.batch != USER_FILES, candidate.batch, candidate.relative)


def _chunks(items: list[Found]) -> list[list[Found]]:
    chunks: list[list[Found]] = [[]]
    size = 0
    for item in items:
        length = len(item.text.encode())
        if chunks[-1] and (size + length > BATCH_BYTES or len(chunks[-1]) >= BATCH_SOURCES):
            chunks.append([])
            size = 0
        chunks[-1].append(item)
        size += length
    return chunks


# Running


def run(client: Client, space: str, folders: list[Folder], out: IO[str], *, dry_run: bool = False) -> int:
    """One pass: plans, sends unless dry_run, and prints a summary."""
    result = plan(client, space, folders)
    names = ", ".join(folder.name for folder in folders)
    counts = f"{len(result.new)} new, {len(result.changed)} changed, {len(result.unchanged)} unchanged"
    total = len(result.new) + len(result.changed) + len(result.unchanged)
    print(f"vacuum{' (dry run)' if dry_run else ''}: {total} files in {names}: {counts}", file=out)
    if dry_run:
        new = {id(item) for item in result.new}
        for batch, items in _by_batch(result.to_send, len(folders) > 1):
            listed = ", ".join(f"{item.candidate.display} ({'new' if id(item) in new else 'changed'}, {len(item.text.encode()):,} bytes)" for item in items)
            print(f"Would send {batch}: {listed}", file=out)
    else:
        for line in _report(send(client, space, result.to_send, len(folders) > 1)):
            print(line, file=out)
    for skipped in result.skipped:
        print(f"Skipped {skipped.candidate.display}: {skipped.reason}", file=out)
    if dry_run:
        for origin in result.deleted:
            print(f"Would record as deleted: {origin['path']}", file=out)
    else:
        for line in record_deletions(client, space, result.deleted, datetime.now()):
            print(line, file=out)
    return 0


def _report(sent: list[Sent]) -> list[str]:
    lines = []
    for batch in sent:
        stored = [found for found, result in batch.results if result["status"] == "stored"]
        duplicates = sum(1 for _, result in batch.results if result["status"] == "duplicate")
        parts = []
        if stored:
            parts.append(f"{plural(len(stored), 'source')} in {', '.join(f'change {p}' for p in batch.changes)}")
        if duplicates:
            parts.append(f"{duplicates} already stored")
        if parts:
            lines.append(f"Sent {batch.batch}: {'; '.join(parts)}")
        lines += [f"Rejected {found.candidate.display}: {result['error']}" for found, result in batch.results if result["status"] == "rejected"]
    return lines


@dataclass
class Tracked:
    signature: tuple[int, int, int]
    sha256: str
    stable_since: float
    sent: str | None


def watch(
    client: Client,
    space: str,
    folders: list[Folder],
    out: IO[str],
    *,
    interval: float = DEFAULT_INTERVAL,
    settle: float = DEFAULT_SETTLE,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], object] | None = None,
    cycles: int | None = None,
    stop: threading.Event | None = None,
    report: Callable[..., None] | None = None,
    paused: Callable[[], bool] = lambda: False,
    held: Callable[[], Collection[str]] = set,
    restart: Callable[[], bool] = lambda: False,
    unmounted: Collection[str] = (),
    about: dict | None = None,
) -> int:
    """Checks the folders every interval and sends each changed file once it has stayed unchanged for settle.

    A file knowr shows that has been gone from its folder for settle is recorded as deleted, at once for one
    that was already gone at the start.

    While paused() says so, it keeps checking but sends and records nothing; it asks before it does either. The same
    goes for each folder held() names.

    Returns STALE_EXIT when a file mounted on its own was replaced or removed, or restart() says to, so Docker
    restarts the container with the new file mounted. Returns 0 once stop is set, after the check in progress.
    report is told what the Health page shows, as it changes, with about. unmounted names folders that are listed but
    not mounted, which it only reports.
    """
    stop = threading.Event() if stop is None else stop
    tell = report or (lambda **values: None)
    everything = {folder.name for folder in folders}
    seen = {folder.name: {"name": folder.name, "files": 0, "settling": 0, "skipped": 0, "sent": 0, "last_sent": None, "problem": None} for folder in folders}
    idle = [{"name": name, "files": 0, "settling": 0, "skipped": 0, "sent": 0, "last_sent": None, "problem": f"{name} isn't mounted yet"} for name in unmounted]
    holding: set[str] = set()
    sleep = stop.wait if sleep is None else sleep
    known = known_origins(client, space, folders)
    singles = [path for folder in folders for path in single_files(folder)]
    tracked: dict[str, Tracked] = {}
    reported: dict[str, str] = {}
    stored = {path: origin for folder in folders for path, origin in shown(known, folder).items()}
    owner = {path: folder.name for folder in folders for path in shown(known, folder)}
    missing: dict[str, float] = {}
    for name in unmounted:
        _log(out, f"{name} isn't mounted; run knowr start, so the vacuum can see it")
    _log(out, f"watching {', '.join(folder.name for folder in folders) or 'nothing'} every {interval:g}s, sending changes after {settle:g}s")

    def tell_folders(**values: object) -> None:
        rows = [dict(row) for row in seen.values()] + idle
        tell(folders=rows, problem="; ".join(row["problem"] for row in rows if row["problem"]) or None, **values)

    tell_folders(space=space, interval=interval, settle=settle, **(about or {}))
    cycle = 0
    while (cycles is None or cycle < cycles) and not stop.is_set():
        if restart():
            _log(out, "told to restart; stopping so Docker starts the vacuum again")
            return STALE_EXIT
        for path in singles:
            if _stale(path):
                _log(out, f"{path.name} was replaced or removed; stopping so Docker mounts it again")
                return STALE_EXIT
        now = clock()
        ready, present = [], set()
        for folder in folders:
            projects = found_projects(folder, _collected(stored.values()))
            if folder.find:
                seen[folder.name]["asking"] = [{"project": project.path, "owner": project.owner} for project in projects if not project.mine]
            for candidate in candidates(folder, projects):
                key = candidate.display
                owner[key] = folder.name
                try:
                    status = candidate.path.lstat()
                except FileNotFoundError:
                    continue
                present.add(key)
                signature = (status.st_ino, status.st_size, status.st_mtime_ns)
                entry = tracked.get(key)
                if entry is None or entry.signature != signature:
                    found = read(candidate)
                    if not isinstance(found, Found):
                        if isinstance(found, Skipped) and reported.get(key) != found.reason:
                            reported[key] = found.reason
                            _log(out, f"Skipped {key}: {found.reason}")
                        continue
                    reported.pop(key, None)
                    if entry is None:
                        latest = known[folder.tool].get(key)
                        sent = latest["sha256"] if latest and not latest.get("deleted") else None
                        entry = tracked[key] = Tracked(found.signature, found.sha256, found.modified, sent)
                    elif found.sha256 != entry.sha256:
                        entry.signature, entry.sha256, entry.stable_since = found.signature, found.sha256, now
                    else:
                        entry.signature = found.signature
                if entry.sha256 != entry.sent and now - entry.stable_since >= settle:
                    ready.append(candidate)
        for key in sorted(set(tracked) - present - set(stored)):
            _log(out, f"Gone before it was sent: {key}")
            del tracked[key]
        gone = []
        away = tuple(f"{parent}/" for folder in folders for number, parent in enumerate(folder.find, start=len(folder.projects)) if not _holds_folders(folder.root / str(number)))
        for key in sorted(stored):
            if key in present or key.startswith(away):
                missing.pop(key, None)
            elif now - missing.setdefault(key, now if cycle else now - settle) >= settle:
                gone.append(key)
        if ready or gone:
            before, holding = holding, everything if paused() else everything & set(held())
            for word, names in (("paused", holding - before), ("resumed", before - holding)):
                if names:
                    _log(out, word if names == everything else f"{word} {', '.join(sorted(names))}")
        for name, row in seen.items():
            row["problem"] = None
            sending = [candidate for candidate in ready if candidate.folder.name == name and name not in holding]
            going = [key for key in gone if owner[key] == name and name not in holding]
            if sending:
                count, row["problem"] = _send_ready(client, space, sending, tracked, stored, now, out, len(folders) > 1)
                if count:
                    row["sent"] += count
                    row["last_sent"] = {"when": stamp(), "files": count}
                    tell_folders()
            if going:
                _record_gone(client, space, [stored[key] for key in going], stored, missing, now, out)
                for key in going:
                    if key not in stored:
                        tracked.pop(key, None)
            row["files"] = sum(1 for key in present & tracked.keys() if owner[key] == name)
            row["settling"] = sum(1 for key, entry in tracked.items() if owner[key] == name and entry.sha256 != entry.sent)
            row["skipped"] = sum(1 for key in present & reported.keys() if owner[key] == name)
        tell_folders(checked=stamp(), unread=unread_projects(folders, stored.values()))
        cycle += 1
        if cycles is None or cycle < cycles:
            sleep(interval)
    if stop.is_set():
        _log(out, "stopping on request")
    return 0


def stop_on_signals() -> threading.Event:
    """An event that SIGTERM or SIGINT sets, so a watcher running as its container's first distill, which
    ignores signals it doesn't handle, stops when Docker asks."""
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    return stop


def _send_ready(
    client: Client,
    space: str,
    ready: list[Candidate],
    tracked: dict[str, Tracked],
    stored: dict[str, dict],
    now: float,
    out: IO[str],
    named: bool = False,
) -> tuple[int, str | None]:
    """Sends the files that are ready, and returns how many got through and what kept the rest from it."""
    found = []
    problem = None
    for candidate in ready:
        item = read(candidate)
        entry = tracked[candidate.display]
        if isinstance(item, Found) and item.sha256 == entry.sha256:
            found.append(item)
        elif isinstance(item, Found):
            entry.signature, entry.sha256, entry.stable_since = item.signature, item.sha256, now
    sent: list[Sent] = []
    try:
        for _, items in _by_batch(found):
            for batch in send(client, space, items, named):
                sent.append(batch)
                for item, result in batch.results:
                    candidate = item.candidate
                    tracked[candidate.display].sent = item.sha256
                    if result["status"] != "rejected":
                        raw = result.get("receipt", {}).get("source")
                        origin = {"tool": candidate.folder.tool, "path": candidate.display, "label": candidate.origin_label, "project": candidate.project}
                        stored[candidate.display] = origin | {"source": raw}
    except (Unreachable, ServiceError) as error:
        if isinstance(error, ServiceError) and error.status < 500:
            raise
        unsent = len(found) - sum(len(batch.results) for batch in sent)
        problem = f"couldn't send {plural(unsent, 'file')}, will try again: {error}"
        _log(out, problem)
    for line in _report(sent):
        _log(out, line)
    return sum(len(batch.results) for batch in sent), problem


def _record_gone(client: Client, space: str, origins: list[dict], stored: dict[str, dict], missing: dict[str, float], now: float, out: IO[str]) -> None:
    try:
        lines = record_deletions(client, space, origins, datetime.fromtimestamp(now))
    except (Unreachable, ServiceError) as error:
        if isinstance(error, ServiceError) and error.status < 500:
            raise
        _log(out, f"couldn't record {plural(len(origins), 'deletion')}, will try again: {error}")
        return
    for origin in origins:
        stored.pop(origin["path"], None)
        missing.pop(origin["path"], None)
    for line in lines:
        _log(out, line)


def _stale(path: Path) -> bool:
    """Whether a file mounted on its own is gone, or was unlinked on the host (replaced by rename)."""
    try:
        return os.stat(path).st_nlink == 0
    except FileNotFoundError:
        return True


def _log(out: IO[str], message: str) -> None:
    print(f"{datetime.now().astimezone().replace(microsecond=0).isoformat()} {message}", file=out, flush=True)
