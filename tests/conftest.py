"""Shared helpers: spaces to write to, and fake secrets generated at run time."""

import re
import secrets
import shutil
import string
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from knowr.git import Repo
from knowr.instance import Instance, Space, is_page_path
from knowr.pages import CLAIM, DEFINITION

FIXTURES = Path(__file__).resolve().parent.parent / "eval" / "fixtures"

FAKES = {
    "betterleaks.github-pat": lambda: "ghp_" + _random(string.ascii_letters + string.digits, 36),
    "knowr.token": lambda: "knowr_" + _random("abcdefghijklmnopqrstuvwxyz234567", 52),
}


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


@pytest.fixture
def fake():
    """Makes a new value that the named scanner rule matches, so the repo holds no secret-shaped strings."""
    return lambda rule: FAKES[rule]()


@pytest.fixture
def fill_fakes():
    """Replaces each {{fake:<rule>}} in eval text with a generated value."""
    return lambda text: re.sub(r"\{\{fake:([^}]+)\}\}", lambda match: FAKES[match.group(1)](), text)


@pytest.fixture
def instance(tmp_path) -> Instance:
    instance = Instance(tmp_path / "data", tmp_path / "cache")
    instance.init()
    return instance


@pytest.fixture
def space(instance) -> Space:
    return instance.space("me")


@pytest.fixture
def fixture_space(tmp_path):
    """Returns a function that copies an eval fixture into a new git repo, with the history its YAML file describes."""

    def make(name: str) -> Space:
        root = tmp_path / "data" / "spaces" / name
        shutil.copytree(FIXTURES / name, root)
        history = yaml.safe_load((FIXTURES / f"{name}.yaml").read_bytes()) or {}
        build_history(Repo(root), history.get("claims") or {})
        return Space(name, root, tmp_path / "cache")

    return make


DECISIONS = {
    "reviewed": "Knowr-Decision: accepted by owner",
    "agent": "Knowr-Decision: auto\nKnowr-Trust: agent",
    "imported": "Knowr-Decision: auto\nKnowr-Trust: imported",
}


def build_history(repo: Repo, claims: dict[str, dict]) -> None:
    """Commits the space's files, then adds its claims a day and a strength at a time, as merges would have."""
    pages = {path: path.read_bytes().decode() for path in repo.root.rglob("*.md") if is_page_path(path.relative_to(repo.root).as_posix())}
    groups = sorted({(meta["recorded"], meta["strength"]) for meta in claims.values()}, key=lambda group: (group[0], list(DECISIONS).index(group[1])))
    first = (date.fromisoformat(groups[0][0]) - timedelta(days=1)).isoformat() if groups else "2026-11-01"
    repo.init()
    added: set[str] = set()
    steps = [(first, None, set())] + [(day, strength, {key for key, meta in claims.items() if (meta["recorded"], meta["strength"]) == (day, strength)}) for day, strength in groups]
    for day, strength, ids in steps:
        added |= ids
        for path, text in pages.items():
            path.write_bytes(_with_claims(text, added, set(claims)).encode())
        message = f"fixture: {day}" + (f"\n\n{DECISIONS[strength]}" if strength else "")
        stamp = f"{day}T12:00:00Z"
        repo.run("add", "--all")
        repo.run("commit", "--quiet", "--allow-empty", "--message", message, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})


def _with_claims(text: str, added: set[str], known: set[str]) -> str:
    """The page without the claims (and footnotes) that aren't added yet. Claims the YAML doesn't list are always there."""
    kept = []
    for line in text.split("\n"):
        found = CLAIM.match(line) or DEFINITION.match(line)
        if found and found.group("id") in known and found.group("id") not in added:
            continue
        kept.append(line)
    return "\n".join(kept)
