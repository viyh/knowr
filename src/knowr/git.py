"""git through its command line, isolated from any user or system config."""

import fcntl
import os
import secrets
import subprocess
from collections.abc import Iterator, Mapping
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
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **ENV, **(env or {})},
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

    def commit_files(self, branch: str, base: str, files: Mapping[str, bytes], message: str, date: str) -> str:
        """Commits files on top of base as a new branch, without touching the working tree or index."""
        index = self.root / ".git" / f"knowr-index-{secrets.token_hex(8)}"
        env = {"GIT_INDEX_FILE": str(index)}
        try:
            self.run("read-tree", base, env=env)
            for path, data in files.items():
                blob = self.run_bytes("hash-object", "-w", "--no-filters", "--stdin", input=data).decode().strip()
                self.run("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}", env=env)
            tree = self.run("write-tree", env=env).strip()
        finally:
            index.unlink(missing_ok=True)
        dates = {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
        commit = self.run("commit-tree", tree, "-p", base, input=message, env=dates).strip()
        self.run("update-ref", f"refs/heads/{branch}", commit, "")
        return commit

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
