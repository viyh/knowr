"""git through its command line, isolated from any user or system config."""

import fcntl
import os
import secrets
import shutil
import subprocess
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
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
IMPORT_REF = "refs/knowr/import"
"""Where git keeps the commits of an import until something else points at them."""
OPTIONS = ["-c", "core.hooksPath=/dev/null", "-c", "commit.gpgSign=false", "-c", "core.quotePath=false", "-c", "gc.autoDetach=false"]
"""What each git command runs with. Its own maintenance finishes before the command does."""


def _environment() -> dict[str, str]:
    """The environment git runs in: PATH, the time zone that dates new commits, and knowr's settings."""
    zone = {"TZ": os.environ["TZ"]} if os.environ.get("TZ") else {}
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), **zone, **ENV}


class GitError(Exception):
    """A git command that failed."""


class Moved(GitError):
    """The repository isn't at its path any more."""


class Import:
    """Commits on their way into git through one git fast-import process."""

    def __init__(self, process: subprocess.Popen):
        self._process = process
        self._marks: dict[str, int] = {}
        """The mark of each commit made here, since git can't find one by its ID until the import ends."""

    def commit(
        self, parents: Sequence[str], author: bytes, committer: bytes, encoding: bytes | None, message: bytes, files: Mapping[str, tuple[str, str | bytes] | None]
    ) -> str:
        """Makes a commit from its first parent's files, with some changed: each to a mode and a blob's ID or its
        content, or removed (None). Returns the new commit's ID."""
        ref, mark = IMPORT_REF.encode(), len(self._marks) + 1
        named = [f":{self._marks[parent]}" if parent in self._marks else parent for parent in parents]
        out = [] if parents else [b"reset %s\n" % ref]
        out += [b"commit %s\nmark :%d\nauthor %s\ncommitter %s\n" % (ref, mark, author, committer)]
        out += [b"encoding %s\n" % encoding] if encoding else []
        out += [b"data %d\n%s\n" % (len(message), message)]
        out += [b"%s %s\n" % (b"merge" if position else b"from", parent.encode()) for position, parent in enumerate(named)]
        # Removals go first, so a file can take the place of a folder.
        for path, entry in sorted(files.items(), key=lambda item: item[1] is not None):
            name = b'"%s"' % path.encode("utf-8", "surrogateescape").replace(b"\\", b"\\\\").replace(b'"', b'\\"').replace(b"\n", b"\\n")
            if entry is None:
                out.append(b"D %s\n" % name)
            elif isinstance(entry[1], bytes):
                out.append(b"M %s inline %s\ndata %d\n%s\n" % (entry[0].encode(), name, len(entry[1]), entry[1]))
            else:
                out.append(b"M %s %s %s\n" % (entry[0].encode(), entry[1].encode(), name))
        assert self._process.stdin is not None and self._process.stdout is not None
        try:
            self._process.stdin.write(b"".join([*out, b"\nget-mark :%d\n" % mark]))
            self._process.stdin.flush()
        except BrokenPipeError:
            raise GitError("git fast-import stopped") from None
        made = self._process.stdout.readline().decode().strip()
        if not made:
            raise GitError("git fast-import stopped")
        self._marks[made] = mark
        return made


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

    def purge_all(self) -> None:
        """Deletes everything that no branch or tag reaches, and every reflog. Run it under the write lock."""
        folder = self.root / ".git"
        self.run("update-ref", "-d", IMPORT_REF)
        for name in ("ORIG_HEAD", "FETCH_HEAD", "objects/info/commit-graph"):
            (folder / name).unlink(missing_ok=True)
        shutil.rmtree(folder / "objects" / "info" / "commit-graphs", ignore_errors=True)
        for path in folder.glob("fast_import_crash_*"):
            path.unlink(missing_ok=True)
        self.run("reflog", "expire", "--expire=now", "--expire-unreachable=now", "--all")
        self.purge(IMPORT_REF)

    @contextmanager
    def importing(self) -> Iterator[Import]:
        """Commits made in one go, without touching any branch, the working tree, or the index."""
        self.run("update-ref", "-d", IMPORT_REF)
        with tempfile.TemporaryFile() as errors:
            process = subprocess.Popen(
                ["git", *OPTIONS, "-C", str(self.root), "fast-import", "--quiet", "--done", "--date-format=raw-permissive"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, env=_environment(),
            )  # fmt: skip
            assert process.stdin is not None and process.stdout is not None
            try:
                yield Import(process)
                process.stdin.write(b"done\n")
                process.stdin.close()
                if process.wait() != 0:
                    raise GitError("git fast-import failed")
            except GitError as error:
                process.kill()
                process.wait()
                errors.seek(0)
                raise GitError(f"{error}: {errors.read(2000).decode('utf-8', 'replace').strip()}") from None
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait()
                process.stdout.close()
        self.run("update-ref", "-d", IMPORT_REF)

    @contextmanager
    def write_lock(self) -> Iterator[None]:
        """Holds the space's write lock, so git writes happen one at a time. Raises Moved if the space was renamed while
        this waited for it."""
        lock_path = self.root / ".git" / "knowr.lock"
        with open(lock_path, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            try:
                if not lock_path.exists() or not os.path.samestat(os.fstat(lock.fileno()), lock_path.stat()):
                    raise Moved(f"{self.root.name} was renamed")
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)
