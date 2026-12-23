import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from knowr import files, secrets
from knowr.tokens import TOKEN, Token, TokenError, TokenStore, process, generate

START = datetime(2026, 12, 12, 15, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def store(instance, clock):
    return TokenStore(instance.tokens_file, now=clock)


def test_generated_tokens_are_random_and_caught_by_the_scanner():
    tokens = {generate() for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert TOKEN.fullmatch(token)
        assert secrets.KNOWR_TOKEN.search(f"token: {token}\n")


def test_create_stores_only_a_hash(store):
    token = store.create("laptop", ["me"], "read")
    text = store.path.read_text()
    assert token not in text
    assert process(token) in text
    assert text.startswith("# Network tokens")
    assert stat.S_IMODE(os.stat(store.path).st_mode) == 0o600
    assert files.load_yaml(store.path, "tokens")["tokens"][0]["name"] == "laptop"
    assert store.list() == [{"name": "laptop", "spaces": ["me"], "scope": "read", "created": "2026-12-12T15:00:00+00:00", "last_used": None, "member": "local"}]


def test_verify_returns_the_grant(store):
    read = store.create("laptop", ["me"], "read")
    write = store.create("ci", ["me", "work"], "write")
    assert store.verify(read) == Token("laptop", ("me",), "read")
    assert store.verify(write) == Token("ci", ("me", "work"), "write")
    assert store.verify(read).can_read("me") and not store.verify(read).can_write("me")
    assert store.verify(write).can_write("work") and not store.verify(write).can_read("other")


def test_unknown_and_malformed_tokens_fail(store):
    store.create("laptop", ["me"], "read")
    assert store.verify(generate()) is None
    for value in ["", "knowr_", "knowr_" + "A" * 52, generate() + "x", " " + generate()]:
        assert store.verify(value) is None


def test_revoke(store):
    token = store.create("laptop", ["me"], "read")
    store.revoke("laptop")
    assert store.verify(token) is None
    assert store.list() == []
    with pytest.raises(TokenError, match="no token named 'laptop'"):
        store.revoke("laptop")


@pytest.mark.parametrize(
    ("name", "spaces", "scope", "message"),
    [
        ("Laptop", ["me"], "read", "isn't a token name"),
        ("-x", ["me"], "read", "isn't a token name"),
        ("laptop", ["me"], "admin", "scope must be read or write"),
        ("laptop", [], "read", "at least one space"),
        ("laptop", ["Me"], "read", "isn't a space name"),
    ],
)
def test_create_checks_its_arguments(store, name, spaces, scope, message):
    with pytest.raises(TokenError, match=message):
        store.create(name, spaces, scope)
    assert store.list() == []


def test_names_are_unique(store):
    store.create("laptop", ["me"], "read")
    with pytest.raises(TokenError, match="already a token named 'laptop'"):
        store.create("laptop", ["me"], "write")


def test_last_use_is_recorded_at_most_hourly(store, clock):
    token = store.create("laptop", ["me"], "read")
    clock.now = START + timedelta(minutes=5)
    store.verify(token)
    assert store.list()[0]["last_used"] == "2026-12-12T15:05:00+00:00"
    written = store.path.stat().st_mtime_ns
    clock.now = START + timedelta(minutes=50)
    store.verify(token)
    assert store.list()[0]["last_used"] == "2026-12-12T15:05:00+00:00"
    assert store.path.stat().st_mtime_ns == written
    clock.now = START + timedelta(hours=1, minutes=5)
    store.verify(token)
    assert store.list()[0]["last_used"] == "2026-12-12T16:05:00+00:00"


def test_changes_to_the_file_are_read_again(store, instance, clock):
    token = store.create("laptop", ["me"], "read")
    other = TokenStore(instance.tokens_file, now=clock)
    assert other.verify(token) is not None
    store.revoke("laptop")
    assert other.verify(token) is None
    instance.tokens_file.write_text("version: 0\ntokens: []\n")
    assert store.list() == []


def test_register_adds_and_replaces(store):
    first, second = generate(), generate()
    assert store.register("bootstrap", first, ["me"], "write")
    assert not store.register("bootstrap", first, ["me"], "write")
    assert store.verify(first) == Token("bootstrap", ("me",), "write")
    assert store.register("bootstrap", second, ["me"], "write")
    assert store.verify(first) is None
    assert store.verify(second) is not None
    assert [entry["name"] for entry in store.list()] == ["bootstrap"]
    with pytest.raises(TokenError, match="isn't a knowr token"):
        store.register("bootstrap", "not-a-token", ["me"], "write")


def test_a_failed_save_changes_nothing(store, monkeypatch):
    token = store.create("laptop", ["me"], "read")
    before = store.path.read_text()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        store.create("ci", ["me"], "write")
    with pytest.raises(OSError):
        store.revoke("laptop")
    monkeypatch.undo()
    assert store.path.read_text() == before
    assert [entry["name"] for entry in store.list()] == ["laptop"]
    assert store.verify(token) is not None
    assert not [path for path in store.path.parent.iterdir() if path.name.startswith(".tokens-")]
