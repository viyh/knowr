"""Proposals: each input waits on its own branch, knowr/p/<id>, until it merges or is rejected."""

import re
import secrets
from dataclasses import dataclass

from knowr.git import Repo

MAIN = "refs/heads/main"
PENDING_PREFIX = "refs/heads/knowr/p/"
REJECTED_PREFIX = "refs/heads/knowr/rejected/"
ALPHABET = "0123456789abcdefghjkmnpqrstvwxyz"
PROPOSAL_ID = re.compile(r"p[0-9a-hjkmnp-tv-z]{8}")


@dataclass(frozen=True)
class Proposal:
    id: str
    status: str
    head: str
    updated: int


@dataclass(frozen=True)
class StoredInput:
    """A raw input in git: on main once merged, or on its proposal's branch."""

    path: str
    proposal: str | None
    ref: str


def new_id(repo: Repo) -> str:
    """Returns an unused proposal ID: p and 8 Crockford base32 characters."""
    while True:
        candidate = "p" + "".join(secrets.choice(ALPHABET) for _ in range(8))
        if not repo.resolve(PENDING_PREFIX + candidate) and not repo.resolve(REJECTED_PREFIX + candidate):
            return candidate


def open_proposals(repo: Repo) -> list[Proposal]:
    """Pending and held proposals, oldest first. A proposal is held once policy has said so."""
    fields = "%(refname)%00%(objectname)%00%(committerdate:unix)%00%(trailers:key=Knowr-Policy,valueonly,separator=%x2C)"
    found = []
    for line in repo.run("for-each-ref", f"--format={fields}", PENDING_PREFIX).splitlines():
        ref, head, updated, policy = line.split("\0")
        proposal_id = ref.removeprefix(PENDING_PREFIX)
        if PROPOSAL_ID.fullmatch(proposal_id):
            status = "held" if policy.strip().startswith("held") else "pending"
            found.append(Proposal(proposal_id, status, head, int(updated)))
    return sorted(found, key=lambda proposal: (proposal.updated, proposal.id))


def stored_inputs(repo: Repo) -> list[StoredInput]:
    """Every raw input on main or on an open proposal's branch (envelopes aside)."""
    found = [
        StoredInput(path, None, MAIN)
        for path in repo.run("ls-tree", "-r", "--name-only", MAIN, "--", "raw/").splitlines()
        if not path.endswith(".json")
    ]
    for proposal in open_proposals(repo):
        found += [StoredInput(path, proposal.id, PENDING_PREFIX + proposal.id) for path in added_inputs(repo, proposal.head)]
    return found


def added_inputs(repo: Repo, head: str) -> list[str]:
    """The raw inputs a proposal's branch adds, compared with where it left main (envelopes aside)."""
    added = repo.run("diff", "--name-only", "--diff-filter=A", f"{MAIN}...{head}", "--", "raw/")
    return [path for path in added.splitlines() if not path.endswith(".json")]


def merged_from(repo: Repo, path: str) -> str | None:
    """The proposal that brought a raw input onto main, from its commit's trailer."""
    out = repo.run("log", "-1", "--diff-filter=A", "--format=%(trailers:key=Knowr-Proposal,valueonly)", MAIN, "--", path)
    value = out.strip()
    return value if PROPOSAL_ID.fullmatch(value) else None
