"""Runs the tests for the files that changed, in parallel. scripts/test runs it in the development image.

A changed module runs the test files that import it, and test_<module>.py. If no test imports it, it runs the tests of
the modules that do. A file nothing imports runs the tests that open it, or that open a folder it's in.
"""

import argparse
import ast
import fcntl
import functools
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SHARED = {"pyproject.toml", "uv.lock", "tests/conftest.py"}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/test", description="Runs the tests for the files that changed, in parallel. Other arguments go to pytest; tests named there run instead.")
    parser.add_argument("--since", metavar="COMMIT", default="HEAD", help="count the changes since this commit (default: the last one)")
    parser.add_argument("--all", action="store_true", help="run every test")
    args, rest = parser.parse_known_args(argv)
    os.chdir(ROOT)
    chosen: list[str] = []
    if not args.all and not any(Path(item.partition("::")[0]).exists() for item in rest):
        paths = changed(args.since)
        if not SHARED & paths:
            chosen = sorted(set().union(*map(tests_of, paths)))
            if not chosen:
                print("No tests cover what changed." if paths else "Nothing has changed.")
                return 0
            print("Running", ", ".join(chosen), flush=True)
    wait_turn()
    os.execvp("pytest", ["pytest", "--quiet", "--numprocesses", "4", "--dist", "worksteal", *chosen, *rest])


def wait_turn() -> None:
    """Holds a lock in the shared cache until pytest ends, so that one test run goes at a time."""
    lock = os.open(Path(os.environ["UV_CACHE_DIR"]) / "tests.lock", os.O_CREAT | os.O_RDWR)
    os.set_inheritable(lock, True)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Waiting for another test run to end.", flush=True)
        fcntl.flock(lock, fcntl.LOCK_EX)


def changed(since: str) -> set[str]:
    """The files that differ from a commit, with those git doesn't track yet."""
    return git("diff", "--name-only", "--no-renames", "-z", since, "--") | git("ls-files", "--others", "--exclude-standard", "-z")


def git(*args: str) -> set[str]:
    """The file names a git command lists."""
    done = subprocess.run(["git", "-c", f"safe.directory={ROOT}", *args], stdout=subprocess.PIPE, text=True)
    if done.returncode:
        sys.exit(done.returncode)
    return set(filter(None, done.stdout.split("\0")))


def tests_of(path: str) -> set[str]:
    """The test files to run for a changed file."""
    if is_test(path):
        return {path} & set(sources()) | importers(path)
    named = {test for test in sources() if path.endswith(".py") and Path(test).name == f"test_{Path(path).stem}.py"}
    seen = users = {path}
    while users and not any(map(is_test, users)):
        users = set().union(*(importers(user) or openers(user) for user in users)) - seen
        seen = seen | users
    return named | set(filter(is_test, users))


def importers(path: str) -> set[str]:
    return {name for name, (_, imports) in sources().items() if module(path) in imports}


def openers(path: str) -> set[str]:
    """The Python files that open a file by its name or, when none do, by the name of a folder it's in."""
    file = Path("eval/fixtures/any" if path.startswith("eval/fixtures/") else path.removeprefix("src/knowr/"))
    for name in (file.name, *reversed(file.parts[:-1])):
        opens = re.compile(rf"""(?:/ |joinpath\([^)]*)"(?:[^"]*/)?{re.escape(name)}["/]""")
        if found := {user for user, (text, _) in sources().items() if user != path and opens.search(text)}:
            return found
    return set()


@functools.cache
def sources() -> dict[str, tuple[str, set[str]]]:
    """The text of each Python file, and the modules it imports. conftest.py is left out."""
    listed = git("ls-files", "--cached", "--others", "--exclude-standard", "-z", "*.py")
    texts = {name: Path(name).read_text() for name in listed if name not in SHARED and name != "tests/affected.py" and Path(name).exists()}
    return {name: (text, imported(text)) for name, text in texts.items()}


def imported(text: str) -> set[str]:
    names = set()
    for node in ast.walk(ast.parse(text)):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
    return names


def module(path: str) -> str:
    return re.sub(r"^(knowr-\w+/)?src/|\.py$|/__init__\.py$", "", path).replace("/", ".") if path.endswith(".py") else ""


def is_test(path: str) -> bool:
    return Path(path).name.startswith("test_") and path.endswith(".py")


if __name__ == "__main__":
    sys.exit(main())
