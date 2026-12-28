import os
import stat
from datetime import datetime, timedelta, timezone

import pytest

from knowr import files, secrets
from knowr.clients import TOKEN, UNUSED, ClientError, Clients, digest, generate
from knowr.permissions import CLIENT_TYPES, PERMISSIONS

START = datetime(2026, 3, 4, 15, 0, tzinfo=timezone.utc)
SAM = "u_aaaaaaaaaaaa"
ME, WORK = "s_mmmmmmmmmmmm", "s_wwwwwwwwwwww"
ALEX = "u_bbbbbbbbbbbb"


class Clock:
    def __init__(self):
        self.now = START

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def clients(tmp_path, clock):
    return Clients(tmp_path / "clients.yaml", now=clock)


def add(clients, name="codex", user=SAM, spaces=(ME,), type="agent", permissions=None, **more):
    given = CLIENT_TYPES[type].given if permissions is None and type in CLIENT_TYPES else permissions or ()
    return clients.add(name, type, user, dict.fromkeys(spaces, given), **more)


def test_generated_tokens_are_random_and_caught_by_the_scanner():
    tokens = {generate() for _ in range(50)}
    assert len(tokens) == 50
    for token in tokens:
        assert TOKEN.fullmatch(token)
        assert secrets.KNOWR_TOKEN.search(f"token: {token}\n") and secrets.KNOWR_TOKEN.search(f"key: {generate('knowrs_')}\n")


def test_only_a_hash_of_the_token_is_kept(clients, tmp_path):
    client, token = add(clients)
    path = tmp_path / "clients.yaml"
    text = path.read_text()
    assert token not in text and digest(token) in text and text.startswith("# Programs that connect")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    [kept] = files.load_yaml(path, "clients")["clients"]
    assert kept == {"id": client.id, "name": "codex", "type": "agent", "created": "2026-03-04T15:00:00+00:00", "sha256": digest(token), "user": SAM, "spaces": [{"id": ME, "permissions": ["ask", "tell"]}]}
    assert digest(token) not in str(client.shown({}))


def test_each_client_has_an_id_for_good_whatever_its_name(clients):
    first, _ = add(clients)
    second, _ = add(clients, user=ALEX)
    assert first.id != second.id and first.id.startswith("c_")
    clients.regenerate(first.id)
    assert clients.get(first.id).name == "codex" and [client.id for client in clients.all()] == [first.id, second.id]
    with pytest.raises(ClientError, match=f"more than one client is named 'codex'; use its ID: {first.id}, {second.id}"):
        clients.get("codex")
    assert clients.get("codex", ALEX) == second
    with pytest.raises(ClientError, match="there's no client 'codex-2'"):
        clients.get("codex-2")


def test_a_name_that_is_taken_gets_a_number(clients):
    add(clients)
    with pytest.raises(ClientError, match="already a client named 'codex'"):
        add(clients)
    assert clients.free_name("codex", SAM) == "codex-2" and clients.free_name("codex", ALEX) == "codex"
    add(clients, "codex-2")
    assert clients.free_name("codex", SAM) == "codex-3"


def test_verify_finds_whose_token_it_is(clients):
    client, token = add(clients)
    add(clients, "agy")
    assert clients.verify(token).id == client.id
    for value in ("", "knowr_", "knowr_" + "A" * 52, generate(), generate() + "x", f" {token}", token.upper(), generate("knowrs_")):
        assert clients.verify(value) is None


def test_a_new_token_or_a_removal_stops_the_old_one_at_once(clients, tmp_path, clock):
    client, token = add(clients)
    other = Clients(tmp_path / "clients.yaml", now=clock)
    assert other.verify(token)
    regenerated = clients.regenerate(client.id)
    assert other.verify(token) is None and other.verify(regenerated).id == client.id
    clients.remove(client.id)
    assert other.verify(regenerated) is None and clients.all() == []
    with pytest.raises(ClientError, match="there's no client"):
        clients.regenerate(client.id)


def test_a_client_that_goes_unused_stops_until_it_gets_a_new_token(clients, clock):
    client, token = add(clients)
    clock.now += UNUSED - timedelta(days=1)
    assert clients.verify(token)
    clock.now += UNUSED - timedelta(days=1)
    assert clients.verify(token)
    clock.now += UNUSED
    assert clients.verify(token) is None and clients.get(client.id).expired(clock.now)
    assert clients.verify(clients.regenerate(client.id))


def test_the_day_of_the_last_use_is_kept_and_no_more(clients, clock, tmp_path):
    client, token = add(clients)
    clients.verify(token)
    written = (tmp_path / "clients.yaml").stat().st_mtime_ns
    clock.now += timedelta(hours=1)
    clients.verify(token)
    assert (tmp_path / "clients.yaml").stat().st_mtime_ns == written and clients.get(client.id).last_used == "2026-03-04T15:00:00+00:00"
    clock.now += timedelta(days=1)
    clients.verify(token)
    assert clients.get(client.id).last_used == "2026-03-05T16:00:00+00:00"


def test_the_file_takes_every_type_and_permission():
    schema = files.schema("clients")
    assert schema["properties"]["clients"]["items"]["properties"]["type"]["enum"] == list(CLIENT_TYPES) and schema["$defs"]["permissions"]["items"]["enum"] == list(PERMISSIONS)


def test_automation_always_ends(clients, clock):
    with pytest.raises(ClientError, match="needs an end date"):
        add(clients, "nightly", type="automation")
    client, token = add(clients, "nightly", type="automation", expires="2026-03-05T00:00:00Z")
    assert client.permissions == ("ask",) and clients.verify(token)
    clock.now += timedelta(days=1)
    assert clients.verify(token) is None and client.expired(clock.now)


@pytest.mark.parametrize(("type", "most"), [("agent", {"ask", "tell", "distill", "rules"}), ("automation", {"ask", "tell"}), ("vacuum", {"vacuum"}), ("distill", {"distill"})])
def test_a_type_can_never_have_more_than_its_most(clients, type, most):
    assert set(CLIENT_TYPES[type].most) == most and set(CLIENT_TYPES[type].given) <= most
    user, spaces = None if type == "distill" else SAM, (ME,)
    for permission in sorted({"ask", "view", "tell", "distill", "vacuum", "decide", "settings", "erase", "admin"} - most):
        with pytest.raises(ClientError, match=f"a client of type {type} can't have {permission}"):
            add(clients, user=user, spaces=spaces, type=type, permissions=[permission], expires="2026-04-01T00:00:00Z")
    assert clients.all() == []


def test_what_the_file_gives_beyond_a_type_counts_for_nothing(clients, tmp_path):
    client, token = add(clients)
    path = tmp_path / "clients.yaml"
    path.write_text(path.read_text().replace("type: agent", "type: automation"))
    changed = clients.verify(token)
    assert changed.given(ME) == ("ask", "tell") and changed.given(WORK) == ()
    path.write_text(path.read_text().replace("type: automation", "every_space: [ask, distill]\n  type: automation"))
    assert clients.verify(token).given(ME) == ("ask", "tell") and clients.verify(token).given(WORK) == ("ask",)
    path.write_text(path.read_text().replace("type: automation", "type: vacuum"))
    assert clients.verify(token).given(ME) == clients.verify(token).given(WORK) == ()


def test_each_space_has_permissions_of_its_own(clients):
    client, token = clients.add("codex", "agent", SAM, {ME: ["tell", "ask"], WORK: []}, ["ask"])
    given = lambda: [clients.verify(token).given(space) for space in (ME, WORK, "s_nnnnnnnnnnnn")]
    assert given() == [("ask", "tell"), (), ("ask",)] and client.permissions == ("ask", "tell")
    clients.change(client.id, {WORK: ["ask", "distill"]})
    assert given() == [("ask", "tell"), ("ask", "distill"), ("ask",)], "the others stay"
    clients.change(client.id, {}, ["tell"], now=[ME, WORK, "s_pppppppppppp"])
    assert [*given(), clients.get(client.id).given("s_pppppppppppp")] == [("ask", "tell"), ("ask", "distill"), ("tell",), ("ask",)], "only new ones change"
    clients.change(client.id, {ME: ["ask"]}, ["ask", "tell"], reset=True)
    assert given() == [("ask",), ("ask", "tell"), ("ask", "tell")], "every other space changes"
    with pytest.raises(ClientError, match="at least one permission"):
        clients.change(client.id, {ME: []}, [])
    assert given() == [("ask",), ("ask", "tell"), ("ask", "tell")]


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"name": "Codex"}, "isn't a name knowr can use"),
        ({"name": "-x"}, "isn't a name knowr can use"),
        ({"type": "person"}, "a client's type is one of"),
        ({"permissions": []}, "at least one permission"),
        ({"spaces": ()}, "at least one permission"),
        ({"user": None}, "needs a user"),
        ({"type": "distill"}, "belongs to no user"),
        ({"type": "distill", "user": None, "spaces": ()}, "at least one permission"),
        ({"every_space": ["erase"]}, "can't have erase"),
        ({"type": "automation", "every_space": ["ask"], "expires": "2026-04-01T00:00:00Z"}, "can't have every space"),
        ({"expires": "2026-03-05"}, "isn't a time with its zone"),
        ({"expires": "soon"}, "isn't a time with its zone"),
        ({"expires": "2026-03-04T15:00:00Z"}, "the end date has passed"),
        ({"token": "not-a-token"}, "isn't a knowr token"),
    ],
)
def test_a_client_is_checked_before_its_added(clients, changed, message):
    with pytest.raises(ClientError, match=message):
        add(clients, **changed)
    assert clients.all() == []


def test_a_failed_save_changes_nothing(clients, monkeypatch, tmp_path):
    client, token = add(clients)
    before = (tmp_path / "clients.yaml").read_text()

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        add(clients, "agy")
    with pytest.raises(OSError):
        clients.remove(client.id)
    monkeypatch.undo()
    assert (tmp_path / "clients.yaml").read_text() == before and clients.verify(token)
    assert [path.name for path in tmp_path.iterdir()] == ["clients.yaml"]
