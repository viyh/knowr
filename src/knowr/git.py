"""git through its command line, isolated from any user or system config."""

import fcntl
import os
import subprocess
from collections.abc import Iterator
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

    def run(self, *args: str, input: str | None = None) -> str:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **ENV}
        result = subprocess.run(
            ["git", *OPTIONS, "-C", str(self.root), *args],
            input=input,
            capture_output=True,
            text=True,
            env=env,
        )
        if result.returncode != 0:
            raise GitError(f"git {args[0]} failed: {result.stderr.strip()}")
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
