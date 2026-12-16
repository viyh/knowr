"""git through its command line, isolated from any user or system config."""

import fcntl
import os
import secrets
import subprocess
from collections.abc import Iterable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path

NAME = "knowr"
EMAIL = "knowr@localhost"
ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": NAME,
    "GIT_AUTHOR_EMAIL": EMAIL,
    "GIT_COMMITTER_NAME": NAME,
    "GIT_COMMITTER_EMAIL": EMAIL,
    "GIT_TERMINAL_PROMPT": "0",
    "LC_ALL": "C",
}
OPTIONS = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", "-c", "core.quotePath=false"]


def _environment() -> dict[str, str]:
    """The environment git runs in: PATH, the time zone that dates new commits, and knowr's settings."""
    zone = {"TZ": os.environ["TZ"]} if os.environ.get("TZ") else {}
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **zone, **ENV}


class GitError(Exception):
    """A git command that failed."""


class Repo:
    """A git repository that knowr writes to."""

    def __init__(self, root: Path):
        self.root = root

    def run(self, *args: str, input: str | None = None, env: Mapping[str, str] | None = None) -> str:
        """Runs git and returns its output as UTF-8 text."""
        data = self.run_bytes(*args, input=None if input is None else input.encode("utf-8"), env=env)
        return data.decode("utf-8")

    def run_bytes(self, *args: str, input: bytes | None = None, env: Mapping[str, str] | None = None) -> bytes:
        """Runs git with bytes in and out, so content passes through unchanged."""
        result = subprocess.run(
            ["git", *OPTIONS, "-C", str(self.root), *args],
            input=input,
            capture_output=True,
            env={**_environment(), **(env or {})},
        )
        if result.returncode != 0:
            raise GitError(f"git {args[0]} failed: {result.stderr.decode('utf-8', 'replace').strip()}")
        return result.stdout

    def init(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.run("init", "--quiet", "--initial-branch=main")

    def is_repo(self) -> bool:
        return (self.root / ".git").is_dir()

    def commit_all(self, message: str) -> str:
        """Commits every change in the working tree and returns the new commit's ID."""
        self.run("add", "--all")
        self.run("commit", "--quiet", "--message", message)
        return self.head()

    def head(self) -> str:
        return self.run("rev-parse", "HEAD").strip()

    def resolve(self, ref: str) -> str | None:
        """Returns the commit a ref points to, or None if it doesn't exist."""
        try:
            return self.run("rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}").strip()
        except GitError:
            return None

    def show(self, ref: str, path: str) -> bytes:
        return self.run_bytes("show", f"{ref}:{path}")

    def read_blobs(self, names: Iterable[str]) -> dict[str, bytes]:
        """Reads many objects in one git process, keyed by the names asked for (IDs or rev:path)."""
        wanted = list(dict.fromkeys(names))
        if not wanted:
            return {}
        if any("\n" in name for name in wanted):
            raise GitError("git cat-file: an object name contains a newline")
        out = self.run_bytes("cat-file", "--batch", input=("\n".join(wanted) + "\n").encode())
        blobs: dict[str, bytes] = {}
        position = 0
        for name in wanted:
            header_end = out.index(b"\n", position)
            parts = out[position:header_end].split()
            if len(parts) != 3:
                raise GitError(f"git cat-file: no object {name}")
            start, size = header_end + 1, int(parts[2])
            blobs[name] = out[start : start + size]
            position = start + size + 1
        return blobs

    def tree(self, commit: str, paths: Iterable[str] = ()) -> dict[str, tuple[str, str]]:
        """The files in a commit, or only the given paths: path to (mode, blob ID)."""
        entries = {}
        listed = self.run_bytes("--literal-pathspecs", "ls-tree", "-r", "-z", "--full-tree", commit, "--", *paths)
        for entry in listed.split(b"\0"):
            if entry:
                meta, path = entry.split(b"\t", 1)
                mode, kind, blob = meta.decode().split()
                if kind == "blob":
                    entries[path.decode("utf-8", "replace")] = (mode, blob)
        return entries

    def is_ancestor(self, older: str, newer: str) -> bool:
        result = subprocess.run(
            ["git", *OPTIONS, "-C", str(self.root), "merge-base", "--is-ancestor", older, newer],
            capture_output=True,
            env=_environment(),
        )
        return result.returncode == 0

    def commit_files(self, branch: str, base: str, files: Mapping[str, bytes], message: str, date: str) -> str:
        """Commits files on top of base as a new branch, without touching the working tree or index."""
        commit = self.make_commit(base, files, message, date)
        self.update_ref(f"refs/heads/{branch}", commit, "")
        return commit

    def make_commit(
        self, parent: str, files: Mapping[str, bytes | None], message: str, date: str, committer_date: str | None = None, start: str | None = None
    ) -> str:
        """Makes a commit on parent of start's tree (parent's by default) with files added, replaced, or removed
        (None), without touching the working tree or index."""
        index = self.root / ".git" / f"knowr-index-{secrets.token_hex(8)}"
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            self.run("read-tree", start or parent, env=env)
            for path, data in files.items():
                if data is None:
                    self.run("update-index", "--force-remove", "--", path, env=env)
                    continue
                blob = self.run_bytes("hash-object", "-w", "--no-filters", "--stdin", input=data).decode().strip()
                self.run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            tree = self.run("write-tree", env=env).strip()
        finally:
            index.unlink(missing_ok=True)
        dates = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": committer_date or date}
        return self.run("commit-tree", tree, "-p", parent, input=message, env=dates).strip()

    def update_ref(self, ref: str, new: str, old: str) -> None:
        """Points ref at new only if it's still at old; an empty old means the ref mustn't exist yet."""
        self.run("update-ref", ref, new, old)

    def purge(self, ref: str) -> None:
        """Deletes what nothing reaches any more: ref's reflog entries that its tip doesn't reach, then every
        unreachable object, loose or packed. Run it under the write lock, so no write is half done."""
        if self.resolve(ref) is not None:
            self.run("reflog", "expire", "--expire-unreachable=now", ref)
        self.run("prune", "--expire=now")
        if any((self.root / ".git" / "objects" / "pack").glob("*.pack")):
            self.run("repack", "-a", "-d", "-q")

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        """Holds the space's write lock, so git writes happen one at a time."""
        lock_path = self.root / ".git" / "knowr.lock"
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
