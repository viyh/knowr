"""The vacuum: reads memory files from mounted sources and pushes new and changed ones to a space, in batches.

It only reads. Files are opened read-only without following links, and only where a preset or a source's
include globs allow. It reaches knowr through the API, like any other client.
"""

import hashlib
import os
import re
import signal
import stat
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import IO

import yaml

from knowr import __version__, files
from knowr.client import Client, ServiceError, Unreachable

PRESETS = ("claude-code",)
DEFAULT_PATHS = {"claude-code": "~/.claude"}
SINGLE_FILES = {"claude-code": ("CLAUDE.md",)}
SOURCES_ROOT = Path("/sources")
MAX_BYTES = 1_000_000
BATCH_BYTES = 4_000_000
BATCH_INPUTS = 200
DEFAULT_INTERVAL = 60.0
DEFAULT_SETTLE = 300.0
STALE_EXIT = 75
RACY = 2.0
DURATION = re.compile(r"(\d+(?:\.\d+)?)([smh]?)")
USER_FILES = "user files"
CLIENT = f"knowr vacuum {__version__}"


class VacuumError(Exception):
    """A sources file or option the vacuum can't use."""


@dataclass(frozen=True)
class Source:
    """A mounted folder to read, and how its origins name it on the host."""

    name: str
    root: Path
    display: str
    preset: str | None = None
    include: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()
    kind: str | None = None

    @property
    def tool(self) -> str:
        return self.preset or "files"


@dataclass(frozen=True)
class Candidate:
    """A file a source allows, the batch it joins, and its origin's source."""

    source: Source
    relative: str
    batch: str
    origin_source: str
    project: str | None = None
    skip: str | None = None
    """Why the vacuum reports this entry instead of reading it."""

    @property
    def path(self) -> Path:
        return self.source.root / self.relative

    @property
    def display(self) -> str:
        return f"{self.source.display}/{self.relative}"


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
            "tool": candidate.source.tool,
            "source": candidate.origin_source,
            "path": candidate.display,
            "project": candidate.project,
            "memory": memory(self.text) if candidate.origin_source == "auto-memory" else None,
            "modified_at": datetime.fromtimestamp(self.modified).astimezone().replace(microsecond=0).isoformat(),
        }
        if candidate.source.kind:
            origin["kind"] = candidate.source.kind
        return origin

    def request(self) -> dict:
        media_type = "text/plain" if self.candidate.relative.lower().endswith(".txt") else "text/markdown"
        return {"input": self.text, "media_type": media_type, "origin": self.origin()}


@dataclass(frozen=True)
class Skipped:
    candidate: Candidate
    reason: str


# Finding files


def candidates(source: Source) -> list[Candidate]:
    if source.preset == "claude-code":
        return _claude_code(source)
    return _matching(source)


def _claude_code(source: Source) -> list[Candidate]:
    """CLAUDE.md, rules/**/*.md, and projects/*/memory/**/*.md but the top MEMORY.md, never through a link, less what the source excludes."""
    root = source.root
    found = []
    if _is_file(root / "CLAUDE.md"):
        found.append(Candidate(source, "CLAUDE.md", USER_FILES, "user-instructions"))
    found += [Candidate(source, relative, USER_FILES, "user-rules") for relative in _walk(root, "rules") if relative.endswith(".md")]
    if _is_dir(root / "projects"):
        for project in sorted(os.scandir(root / "projects"), key=lambda entry: entry.name):
            folder = root / "projects" / project.name / "memory"
            if not project.is_dir(follow_symlinks=False) or not _is_dir(folder):
                continue
            found += _memories(source, folder, project.name)
    return [candidate for candidate in found if not _excluded(source, candidate.relative)]


def _memories(source: Source, folder: Path, project: str) -> list[Candidate]:
    """Markdown files in a memory folder and its subfolders, but its own MEMORY.md; a link is reported, never followed."""
    found = []
    batch = f"project {project}"
    for directory, names, file_names in os.walk(folder, followlinks=False):
        here = Path(directory)
        for name in names + file_names:
            path = here / name
            relative = f"projects/{project}/memory/{path.relative_to(folder).as_posix()}"
            if path.is_symlink():
                found.append(Candidate(source, relative, batch, "auto-memory", project, "symbolic link"))
            elif name.endswith(".md") and not (here == folder and name == "MEMORY.md") and _is_file(path):
                found.append(Candidate(source, relative, batch, "auto-memory", project))
    return sorted(found, key=lambda candidate: candidate.relative)


def _matching(source: Source) -> list[Candidate]:
    found = []
    for relative in _walk(source.root, ""):
        if any(PurePosixPath(relative).full_match(glob) for glob in source.include) and not _excluded(source, relative):
            found.append(Candidate(source, relative, source.name, source.name))
    return found


def _excluded(source: Source, relative: str) -> bool:
    return any(PurePosixPath(relative).full_match(glob) for glob in source.exclude)


def unmounted(source: Source) -> list[str]:
    """Folders a preset source excludes whole, written as a literal path and /**, which knowr-vacuum doesn't mount."""
    if not source.preset:
        return []
    folders = []
    for glob in source.exclude:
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
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        return Skipped(candidate, f"larger than {MAX_BYTES:,} bytes")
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


# Sources


def preset_source(preset: str, root: Path | None, display: str | None) -> Source:
    if preset not in PRESETS:
        raise VacuumError(f"there's no preset named {preset!r}")
    return Source(preset, root or SOURCES_ROOT / preset, (display or DEFAULT_PATHS[preset]).rstrip("/"), preset)


@dataclass(frozen=True)
class SourcesFile:
    space: str
    sources: list[Source]
    interval: float | None
    settle: float | None


def load_sources(path: Path, root: Path = SOURCES_ROOT) -> SourcesFile:
    """Reads a sources file (vacuum.yaml); each source is mounted at root/<name>."""
    data = files.load_yaml(path, "vacuum")
    return _sources(data, root)


def parse_sources(text: str, root: Path = SOURCES_ROOT, name: str = "the sources file") -> SourcesFile:
    return _sources(files.parse_yaml(text, "vacuum", name), root)


def _sources(data: dict, root: Path) -> SourcesFile:
    sources, names = [], set()
    for entry in data["sources"]:
        name = entry["name"]
        if name in names:
            raise VacuumError(f"two sources are named {name!r}")
        names.add(name)
        preset = entry.get("preset")
        if preset is None and not entry.get("include"):
            raise VacuumError(f"source {name!r} needs include, or a preset")
        if preset is not None and "include" in entry:
            raise VacuumError(f"source {name!r} has a preset, which decides what to read; use exclude to leave files out")
        source_path = entry.get("path") or DEFAULT_PATHS.get(preset or "")
        if not source_path:
            raise VacuumError(f"source {name!r} needs a path")
        sources.append(
            Source(name, root / name, source_path.rstrip("/"), preset, tuple(entry.get("include", ())), tuple(entry.get("exclude", ())), entry.get("kind"))
        )
    watch = data.get("watch") or {}
    interval = duration(watch["interval"]) if "interval" in watch else None
    settle = duration(watch["settle"]) if "settle" in watch else None
    return SourcesFile(data.get("space") or "me", sources, interval, settle)


def mounts(sources: SourcesFile) -> str:
    """One line per source for knowr-vacuum: name, preset (or -), host path, and the folders not to mount (joined by the unit separator, 0x1F), separated by tabs."""
    return "".join(
        f"{source.name}\t{source.preset or '-'}\t{source.display}\t{chr(0x1F).join(unmounted(source))}\n" for source in sources.sources
    )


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
    """The origins of files that knowr shows but the sources no longer have."""

    @property
    def to_send(self) -> list[Found]:
        return sorted(self.new + self.changed, key=_order)


def plan(client: Client, space: str, sources: Iterable[Source]) -> Plan:
    """Reads every allowed file and compares it with the latest input from its origin path."""
    sources = list(sources)
    known = known_origins(client, space, sources)
    result = Plan([], [], [], [], [])
    seen = set()
    for source in sources:
        for candidate in candidates(source):
            found = read(candidate)
            if found is None:
                continue
            seen.add(candidate.display)
            if isinstance(found, Skipped):
                result.skipped.append(found)
                continue
            latest = known[source.tool].get(candidate.display)
            if latest is None or latest.get("deleted"):
                result.new.append(found)
            elif latest["sha256"] != found.sha256:
                result.changed.append(found)
            else:
                result.unchanged.append(found)
        result.deleted += [row for path, row in sorted(shown(known, source).items()) if path not in seen]
    return result


def shown(known: dict[str, dict[str, dict]], source: Source) -> dict[str, dict]:
    """The origins under a source whose latest input isn't a deletion record, each with its tool."""
    prefix = source.display + "/"
    return {path: {**row, "tool": source.tool} for path, row in known[source.tool].items() if path.startswith(prefix) and not row.get("deleted")}


def deletion(origin: dict, when: datetime) -> dict:
    """A record that a file knowr shows is gone from its source; it names the file, so ask stops showing it."""
    fields = {"tool": origin["tool"], "source": origin.get("source") or "unknown", "path": origin["path"], "deleted": True}
    if origin.get("project"):
        fields["project"] = origin["project"]
    last = f"Last version: {origin['input']}\n" if origin.get("input") else ""
    text = f"No longer at its source: {origin['path']}\n{last}Noticed: {when.astimezone().replace(microsecond=0).isoformat()}\n"
    return {"input": text, "media_type": "text/plain", "origin": fields}


def record_deletions(client: Client, space: str, origins: list[dict], when: datetime) -> list[str]:
    """Sends a deletion record for each origin and returns the report lines."""
    lines = []
    for start in range(0, len(origins), BATCH_INPUTS):
        chunk = [deletion(origin, when) for origin in origins[start : start + BATCH_INPUTS]]
        answer = client.post("s", space, "batch", body={"inputs": chunk, "client": CLIENT})
        for item, result in zip(chunk, answer["results"]):
            path = item["origin"]["path"]
            stored = result["status"] != "rejected"
            lines.append(f"Recorded as deleted: {path}" if stored else f"Rejected the deletion record for {path}: {result['error']}")
    return lines


def known_origins(client: Client, space: str, sources: Iterable[Source]) -> dict[str, dict[str, dict]]:
    """The latest input from each origin path, for each tool the sources use."""
    known = {}
    for tool in sorted({source.tool for source in sources}):
        known[tool] = {row["path"]: row for row in client.get("s", space, "origins", tool)["origins"]}
    return known


@dataclass(frozen=True)
class Sent:
    batch: str
    proposals: list[str]
    results: list[tuple[Found, dict]]


def send(client: Client, space: str, found: list[Found]) -> list[Sent]:
    """Pushes files as one batch per project or source, in requests the service accepts."""
    sent = []
    for batch, items in _by_batch(found):
        for chunk in _chunks(items):
            answer = client.post("s", space, "batch", body={"inputs": [item.request() for item in chunk], "client": CLIENT})
            sent.append(Sent(batch, answer["proposals"], list(zip(chunk, answer["results"]))))
    return sent


def _by_batch(found: list[Found]) -> list[tuple[str, list[Found]]]:
    groups: dict[str, list[Found]] = {}
    for item in sorted(found, key=_order):
        groups.setdefault(item.candidate.batch, []).append(item)
    return list(groups.items())


def _order(found: Found) -> tuple:
    candidate = found.candidate
    return (candidate.source.name, candidate.batch != USER_FILES, candidate.batch, candidate.relative)


def _chunks(items: list[Found]) -> list[list[Found]]:
    chunks: list[list[Found]] = [[]]
    size = 0
    for item in items:
        length = len(item.text.encode())
        if chunks[-1] and (size + length > BATCH_BYTES or len(chunks[-1]) >= BATCH_INPUTS):
            chunks.append([])
            size = 0
        chunks[-1].append(item)
        size += length
    return chunks


# Running


def run(client: Client, space: str, sources: list[Source], out: IO[str], *, dry_run: bool = False) -> int:
    """One pass: plans, sends unless dry_run, and prints a summary."""
    result = plan(client, space, sources)
    names = ", ".join(source.name for source in sources)
    counts = f"{len(result.new)} new, {len(result.changed)} changed, {len(result.unchanged)} unchanged"
    total = len(result.new) + len(result.changed) + len(result.unchanged)
    print(f"vacuum{' (dry run)' if dry_run else ''}: {total} files in {names}: {counts}", file=out)
    if dry_run:
        new = {id(item) for item in result.new}
        for batch, items in _by_batch(result.to_send):
            listed = ", ".join(f"{item.candidate.display} ({'new' if id(item) in new else 'changed'}, {len(item.text.encode()):,} bytes)" for item in items)
            print(f"Would send {batch}: {listed}", file=out)
    else:
        for line in _report(send(client, space, result.to_send)):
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
            parts.append(f"{_count(len(stored), 'input')} in {', '.join(f'proposal {p}' for p in batch.proposals)}")
        if duplicates:
            parts.append(f"{duplicates} already stored")
        if parts:
            lines.append(f"Sent {batch.batch}: {'; '.join(parts)}")
        lines += [f"Rejected {found.candidate.display}: {result['error']}" for found, result in batch.results if result["status"] == "rejected"]
    return lines


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"


@dataclass
class Tracked:
    signature: tuple[int, int, int]
    sha256: str
    stable_since: float
    sent: str | None


def watch(
    client: Client,
    space: str,
    sources: list[Source],
    out: IO[str],
    *,
    interval: float = DEFAULT_INTERVAL,
    settle: float = DEFAULT_SETTLE,
    clock: Callable[[], float] = time.time,
    sleep: Callable[[float], object] | None = None,
    cycles: int | None = None,
    stop: threading.Event | None = None,
) -> int:
    """Checks the sources every interval and sends each changed file once it has stayed unchanged for settle.

    A file knowr shows that has been gone from its source for settle is recorded as deleted, at once for one
    that was already gone at the start.

    Returns STALE_EXIT when a file mounted on its own was replaced or removed, so Docker restarts the
    container with the new file mounted. Returns 0 once stop is set, after the check in progress.
    """
    stop = threading.Event() if stop is None else stop
    sleep = stop.wait if sleep is None else sleep
    known = known_origins(client, space, sources)
    singles = [source.root / name for source in sources for name in SINGLE_FILES.get(source.preset or "", ()) if _is_file(source.root / name)]
    tracked: dict[str, Tracked] = {}
    reported: dict[str, str] = {}
    stored = {path: origin for source in sources for path, origin in shown(known, source).items()}
    missing: dict[str, float] = {}
    _log(out, f"watching {', '.join(source.name for source in sources)} every {interval:g}s, sending changes after {settle:g}s")
    cycle = 0
    while (cycles is None or cycle < cycles) and not stop.is_set():
        for path in singles:
            if _stale(path):
                _log(out, f"{path.name} was replaced or removed; stopping so Docker mounts it again")
                return STALE_EXIT
        now = clock()
        ready, present = [], set()
        for source in sources:
            for candidate in candidates(source):
                key = candidate.display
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
                        latest = known[source.tool].get(key)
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
        for key in sorted(stored):
            if key in present:
                missing.pop(key, None)
            elif now - missing.setdefault(key, now if cycle else now - settle) >= settle:
                gone.append(key)
        if ready:
            _send_ready(client, space, ready, tracked, stored, now, out)
        if gone:
            _record_gone(client, space, [stored[key] for key in gone], stored, missing, now, out)
            for key in gone:
                if key not in stored:
                    tracked.pop(key, None)
        cycle += 1
        if cycles is None or cycle < cycles:
            sleep(interval)
    if stop.is_set():
        _log(out, "stopping on request")
    return 0


def stop_on_signals() -> threading.Event:
    """An event that SIGTERM or SIGINT sets, so a watcher running as its container's first process, which
    ignores signals it doesn't handle, stops when Docker asks."""
    stop = threading.Event()
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stop.set())
    return stop


def _send_ready(
    client: Client, space: str, ready: list[Candidate], tracked: dict[str, Tracked], stored: dict[str, dict], now: float, out: IO[str]
) -> None:
    found = []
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
            for batch in send(client, space, items):
                sent.append(batch)
                for item, result in batch.results:
                    candidate = item.candidate
                    tracked[candidate.display].sent = item.sha256
                    if result["status"] != "rejected":
                        raw = result.get("receipt", {}).get("input")
                        origin = {"tool": candidate.source.tool, "path": candidate.display, "source": candidate.origin_source, "project": candidate.project}
                        stored[candidate.display] = origin | {"input": raw}
    except (Unreachable, ServiceError) as error:
        if isinstance(error, ServiceError) and error.status < 500:
            raise
        unsent = len(found) - sum(len(batch.results) for batch in sent)
        _log(out, f"couldn't send {_count(unsent, 'file')}, will try again: {error}")
    for line in _report(sent):
        _log(out, line)


def _record_gone(client: Client, space: str, origins: list[dict], stored: dict[str, dict], missing: dict[str, float], now: float, out: IO[str]) -> None:
    try:
        lines = record_deletions(client, space, origins, datetime.fromtimestamp(now))
    except (Unreachable, ServiceError) as error:
        if isinstance(error, ServiceError) and error.status < 500:
            raise
        _log(out, f"couldn't record {_count(len(origins), 'deletion')}, will try again: {error}")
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
