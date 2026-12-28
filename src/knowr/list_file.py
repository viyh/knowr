"""The YAML files that hold knowr's lists: users, clients, devices, and links."""

import threading
from pathlib import Path

import yaml

from knowr import edit, files


class ListFile:
    """A YAML file that holds a list, or more than one, read again whenever it changes, and written in one step with mode
    0600. The first list has the file's name, and is the one meant when none is named."""

    def __init__(self, path: Path, name: str, header: str, *more: str):
        self.path = path
        self._names = (name, *more)
        self._name = name
        self._header = header
        self._lock = threading.RLock()
        self._seen: tuple[int, int, int] | None = None
        self._lists: dict[str, list[dict]] = {}

    def read(self, name: str | None = None) -> list[dict]:
        """A copy of the entries, or none if there's no file."""
        with self._lock:
            try:
                status = self.path.stat()
            except FileNotFoundError:
                self._seen, self._lists = None, {}
                return []
            seen = (status.st_ino, status.st_mtime_ns, status.st_size)
            if seen != self._seen:
                found = files.load_yaml(self.path, self._name)
                self._lists = {name: found[name] for name in self._names}
                self._seen = seen
            return [dict(entry) for entry in self._lists.get(name or self._name, [])]

    def changing(self, name: str | None = None) -> "_Change":
        """A list's entries, to change in place in a with block. They're saved when it ends, unless it raises."""
        return _Change(self, name or self._name)

    def save(self, name: str, entries: list[dict]) -> None:
        lists = {self._name: [], **self._lists, name: entries}
        kept = {name: lists[name] for name in self._names if lists.get(name) or name == self._name}
        text = self._header + yaml.safe_dump({"version": 0, **kept}, sort_keys=False, allow_unicode=True)
        files.parse_yaml(text, self._name, self.path.name)
        edit.write(self.path, text, 0o600)
        self._seen = None


class _Change:
    def __init__(self, file: ListFile, name: str):
        self._file, self._name = file, name

    def __enter__(self) -> list[dict]:
        self._file._lock.acquire()
        try:
            self._entries = self._file.read(self._name)
        except BaseException:
            self._file._lock.release()
            raise
        return self._entries

    def __exit__(self, kind: type | None, error: object, trace: object) -> None:
        try:
            if kind is None:
                self._file.save(self._name, self._entries)
        finally:
            self._file._lock.release()
