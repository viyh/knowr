"""Shared helpers: spaces to write to, and fake secrets generated at run time."""

import re
import secrets
import shutil
import string
from pathlib import Path

import pytest

from knowr.git import Repo
from knowr.instance import Instance, Space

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
    """Returns a function that copies an eval fixture into a new git repo on main."""

    def make(name: str) -> Space:
        root = tmp_path / "data" / "spaces" / name
        shutil.copytree(FIXTURES / name, root)
        repo = Repo(root)
        repo.init()
        repo.commit_all(f"fixture {name}")
        return Space(name, root, tmp_path / "cache")

    return make
