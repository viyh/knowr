"""Changes: each source waits on its own branch, knowr/c/<id>, until it applies or is rejected."""

import json
import re
import secrets
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import PurePosixPath

from knowr.git import Repo

MAIN = "refs/heads/main"
AUTO_DECISION = "Knowr-Decision: auto"
QUEUED_PREFIX = "refs/heads/knowr/c/"
REJECTED_PREFIX = "refs/heads/knowr/rejected/"
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
CHANGE_ID = re.compile(r"c[0-9a-hjkmnp-tv-z]{8}")

File = tuple[str, str, str]
"""A file the vacuum collects: its preset, its path, and the ID of the device it's on, or nothing for knowr's own."""


@dataclass(frozen=True)
class Change:
    id: str
    status: str
    head: str
    updated: int


@dataclass(frozen=True)
class StoredSource:
    """A raw source in git: on main once applied, or on its change's branch."""

    path: str
    change: str | None
    ref: str


def new_id(repo: Repo) -> str:
    """Returns an unused change ID: c and 8 Crockford base32 characters."""
    while True:
        candidate = "c" + "".join(secrets.choice(ALPHABET) for _ in range(8))
        if not repo.resolve(QUEUED_PREFIX + candidate) and not repo.resolve(REJECTED_PREFIX + candidate):
            return candidate


def start(repo: Repo, change_id: str, base: str, files: Mapping[str, bytes | None], message: str, when: str) -> None:
    """Commits files on top of base as a new change's branch."""
    repo.commit_files(QUEUED_PREFIX.removeprefix("refs/heads/") + change_id, base, files, message, when)


def envelope_path(path: str) -> str:
    """Where a raw source's envelope is."""
    return str(PurePosixPath(path).with_suffix(".json"))


def file_of(envelope: Mapping) -> File | None:
    """The file a source is a version of, if the vacuum collected it, or a device's page about a project, if it's that."""
    origin = envelope.get("origin") or {}
    return (origin["preset"], origin["path"], origin.get("device") or "") if origin.get("preset") and origin.get("path") else None


def op_counts(text: str) -> dict[str, int]:
    """A Knowr-Ops trailer's operations, with how many of each."""
    parts = (part.partition("=") for part in text.split(", "))
    return {op: int(count) for op, _, count in parts if count.isdigit()}


def open_changes(repo: Repo) -> list[Change]:
    """Queued and waiting changes, oldest first. A change is waiting once approval rules have said so."""
    fields = "%(refname)%00%(objectname)%00%(committerdate:unix)%00%(trailers:key=Knowr-Approvals,valueonly,separator=%x2C)"
    found = []
    for line in repo.run("for-each-ref", f"--format={fields}", QUEUED_PREFIX).splitlines():
        ref, head, updated, approvals = line.split("\0")
        change_id = ref.removeprefix(QUEUED_PREFIX)
        if CHANGE_ID.fullmatch(change_id):
            status = "waiting" if approvals.strip().startswith("waiting") else "queued"
            found.append(Change(change_id, status, head, int(updated)))
    return sorted(found, key=lambda change: (change.updated, change.id))


def queued(repo: Repo) -> int:
    """How many changes are queued."""
    return sum(change.status == "queued" for change in open_changes(repo))


def stored_sources(repo: Repo) -> list[StoredSource]:
    """Every raw source on main or on an open change's branch (envelopes aside)."""
    found = [
        StoredSource(path, None, MAIN)
        for path in repo.run("ls-tree", "-r", "--name-only", MAIN, "--", "raw/").splitlines()
        if not path.endswith(".json")
    ]
    for change in open_changes(repo):
        found += [StoredSource(path, change.id, QUEUED_PREFIX + change.id) for path in added_sources(repo, change.head)]
    return found


def added_sources(repo: Repo, head: str) -> list[str]:
    """The raw sources a change's branch adds, compared with where it left main (envelopes aside)."""
    added = repo.run("diff", "--name-only", "--diff-filter=A", f"{MAIN}...{head}", "--", "raw/")
    return [path for path in added.splitlines() if not path.endswith(".json")]


def rejected(repo: Repo, file: File) -> dict[str, str]:
    """The versions of a file that a person rejected: when each arrived, by its SHA-256."""
    found = {}
    fields = "%(objectname)%00%(trailers:key=Knowr-Decision,valueonly,separator=%x2C)"
    for line in repo.run("for-each-ref", f"--format={fields}", REJECTED_PREFIX).splitlines():
        head, decision = line.split("\0")
        for path in added_sources(repo, head) if decision.startswith("rejected by") else ():
            envelope = json.loads(repo.show(head, envelope_path(path)))
            if file_of(envelope) == file:
                found[envelope["sha256"]] = envelope["received_at"]
    return found


def first_line(lines: list[str]) -> str:
    """What a source starts with: a frontmatter description if there is one, or else its first line of text."""
    if lines and lines[0].strip() == "---":
        end = next((index for index, line in enumerate(lines[1:], start=1) if line.strip() == "---"), None)
        if end is not None:
            for line in lines[1:end]:
                key, _, value = line.strip().partition(":")
                if key == "description" and value.strip() and value.strip()[0] not in "|>":
                    return value.strip().strip("\"'")
            lines = lines[end + 1 :]
    return next((line.strip() for line in lines if line.strip()), "")


def applied_from(repo: Repo, path: str) -> str | None:
    """The change that brought a raw source onto main, from its commit's trailer."""
    out = repo.run("log", "-1", "--diff-filter=A", "--format=%(trailers:key=Knowr-Change,valueonly)", MAIN, "--", path)
    value = out.strip()
    return value if CHANGE_ID.fullmatch(value) else None
