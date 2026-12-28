import json
import stat
import time

import pytest

from knowr import passwords, setup
from knowr.clients import Clients, digest, generate
from knowr.moving import start
from knowr.passwords import FREE_TRIES, SHORTEST, Checker, PasswordError, Wait
from knowr.permissions import ROLES
from knowr.sign_ins import SignIns
from knowr.users import Senders, UserError, Users, sender

GOOD = "a long password for tests"
ME, TEAM, SHARED = "s_mmmmmmmmmmmm", "s_tttttttttttt", "s_ssssssssssss"


@pytest.fixture(scope="module")
def hashed():
    return passwords.hashed(GOOD)


@pytest.fixture
def users(tmp_path):
    return Users(tmp_path / "users.yaml")


# Users


def test_a_user_keeps_their_id_whatever_their_name(users, tmp_path, hashed):
    user = users.add("sam", password=hashed, admin=True, spaces={ME: "manager", TEAM: "reader"}, default_space=ME)
    assert user.id.startswith("u_") and users.change("sam", name="sam-b").id == user.id
    assert users.get("sam") is None and users.get("sam-b") == users.get(user.id)
    assert stat.S_IMODE((tmp_path / "users.yaml").stat().st_mode) == 0o600
    shown = users.get(user.id).shown({ME: "me"})
    assert hashed not in str(shown) and shown["can_sign_in"] and (shown["spaces"], shown["default_space"]) == ({"me": "manager", TEAM: "reader"}, "me")


def test_a_role_is_what_someone_may_do_in_a_space(users):
    user = users.add("alex", spaces={TEAM: "contributor", SHARED: "reader"})
    assert [need for need in ("ask", "view", "tell", "distill", "decide", "settings", "erase") if user.may(need, TEAM)] == ["ask", "view", "tell", "distill"]
    assert user.may("vacuum", TEAM) and not user.may("vacuum", SHARED) and not user.may("tell", SHARED) and not user.may("ask", ME)
    assert ROLES["reader"] < ROLES["contributor"] < ROLES["reviewer"] < ROLES["manager"]


def test_administering_knowr_doesnt_include_reading_a_space(users, hashed):
    user = users.add("sam", password=hashed, admin=True)
    assert user.admin and not user.may("ask", ME)


def test_someone_can_always_administer_knowr_once_someone_could(users, hashed):
    owner = users.add("owner", admin=True, member="local")
    with pytest.raises(UserError, match="can't be removed before knowr is set up"):
        users.remove("owner")
    assert not users.ready() and users.change("owner", spaces={ME: "manager"}).id == owner.id
    users.change("owner", password=hashed)
    assert users.ready()
    for change in (lambda: users.remove("owner"), lambda: users.change("owner", admin=False), lambda: users.change("owner", password=None)):
        with pytest.raises(UserError, match="needs someone who can sign in and administer it"):
            change()
    users.add("alex", admin=True, password=hashed)
    assert users.remove("owner").id == owner.id and users.owner().name == "alex"


@pytest.mark.parametrize(
    ("changed", "message"),
    [
        ({"name": "Sam"}, "isn't a name knowr can use"),
        ({"name": "sam.laptop"}, "isn't a name knowr can use"),
        ({"name": "owner"}, "already someone named 'owner'"),
        ({"spaces": {"me": "reader"}}, "'me' isn't a space's ID"),
        ({"spaces": {ME: "boss"}}, "a role is one of reader, contributor, reviewer, manager"),
        ({"priority": 1001}, "the priority must be from"),
    ],
)
def test_a_user_is_checked_before_theyre_added(users, changed, message):
    users.add("owner")
    with pytest.raises(UserError, match=message):
        users.add(**{"name": "sam", **changed})
    assert [user.name for user in users.all()] == ["owner"]


# Passwords


def test_a_password_is_kept_as_an_argon2id_hash_with_its_own_salt(hashed):
    assert hashed.startswith("$argon2id$v=19$m=65536,t=3,p=4$") and GOOD not in hashed and passwords.hashed(GOOD) != hashed
    for bad, message in (("x" * (SHORTEST - 1), "at least"), ("x" * 1025, "at most")):
        with pytest.raises(PasswordError, match=message):
            passwords.hashed(bad)


def test_a_password_is_the_same_however_its_characters_were_composed():
    checker = Checker()
    assert checker.check("sam", "cafe\u0301 on the corner", passwords.hashed("caf\u00e9 on the corner"))


def test_wrong_passwords_slow_down_that_name_only(hashed):
    now = [0.0]
    checker = Checker(clock=lambda: now[0])
    for _ in range(FREE_TRIES):
        assert not checker.check("sam", "wrong", hashed)
    with pytest.raises(Wait) as waiting:
        checker.check("sam", GOOD, hashed)
    assert waiting.value.seconds == 1 and checker.check("alex", GOOD, hashed)
    now[0] += 1
    assert not checker.check("sam", "wrong", hashed)
    now[0] += 1.5
    with pytest.raises(Wait):
        checker.check("sam", GOOD, hashed)
    now[0] += 1
    assert checker.check("sam", GOOD, hashed) and not checker.check("sam", "wrong", hashed)


def test_a_name_nobody_has_is_refused_like_a_wrong_password():
    assert not Checker().check("nobody", GOOD, None)


# Sign-ins


def test_a_sign_in_lasts_until_its_time_and_outlives_a_restart(tmp_path):
    now, path = [1000.0], tmp_path / "sign-ins.json"
    sign_ins = SignIns(path, clock=lambda: now[0])
    key, other = sign_ins.create("u_a", "browser", 60), sign_ins.create("u_b", "terminal", 600)
    assert key.startswith("knowrs_") and key not in path.read_text() and digest(key) in path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    again = SignIns(path, clock=lambda: now[0])
    assert again.user(key) == "u_a" and again.user(generate()) is None and again.user(generate("knowrs_")) is None and again.user("") is None
    now[0] += 60
    assert again.user(key) is None and again.user(other) == "u_b"
    again.end(other)
    assert again.user(other) is None


def test_signing_out_everywhere_ends_only_that_users(tmp_path):
    sign_ins = SignIns(tmp_path / "sign-ins.json")
    first, second, other = (sign_ins.create(user, "browser", 60) for user in ("u_a", "u_a", "u_b"))
    sign_ins.end_all("u_a")
    assert [sign_ins.user(key) for key in (first, second, other)] == [None, None, "u_b"]


@pytest.mark.parametrize("text", ["not json", "[]", '{"version": 9}', '{"version": 1, "sign_ins": {"x": 1}}'])
def test_a_broken_sign_ins_file_signs_everyone_out(tmp_path, text):
    path = tmp_path / "sign-ins.json"
    path.write_text(text)
    sign_ins = SignIns(path)
    assert sign_ins.user(sign_ins.create("u_a", "browser", 60)) == "u_a"


# Setup


def test_a_setup_code_works_once_and_for_an_hour(tmp_path):
    path = tmp_path / "setup.json"
    first = setup.create(path)
    code = setup.create(path)
    assert code not in path.read_text() and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert setup.valid(path, code) and not setup.valid(path, first) and not setup.valid(path, "")
    assert 3500 < json.loads(path.read_text())["until"] - time.time() <= 3600
    assert setup.used(path) and not setup.used(path) and not setup.valid(path, code)
    assert not setup.valid(path, setup.create(path, lasts=-1))


# From before users and clients


def test_tokens_and_members_from_before_become_clients_and_users(instance):
    tokens = {name: generate() for name in ("laptop", "alice.codex", "alice.desk.codex", "bob.reader", "old")}
    kept = [
        {"name": name, "sha256": digest(token), "spaces": ["gone"] if name == "old" else ["me", "gone"], "scope": "read" if name == "bob.reader" else "write", "created": "2026-01-02T03:04:05+00:00"}
        for name, token in tokens.items()
    ]
    instance.tokens_file.write_text(json.dumps({"version": 0, "tokens": kept}))
    instance.members_file.write_text(json.dumps({"version": 0, "members": {"alice": {"priority": 10}, "carol": {"priority": 5}}}))
    before = instance.tokens_file.read_text()
    users, clients = Users(instance.users_file), Clients(instance.clients_file)
    start(instance, users, clients)

    found = {user.name: (user.admin, user.spaces, user.priority, user.password) for user in users.all()}
    me = instance.space("me").id
    assert found == {"local": (True, {me: "manager"}, 0, None), "alice": (False, {me: "contributor"}, 10, None), "bob": (False, {me: "reader"}, 0, None), "carol": (False, {}, 5, None)}
    assert {user.name: user.default_space for user in users.all()} == {"local": me, "alice": None, "bob": None, "carol": None}
    assert clients.verify(tokens.pop("old")) is None
    held = {name: clients.verify(token) for name, token in tokens.items()}
    assert all(list(client.spaces) == [me] for client in held.values())
    names = {user.id: user.name for user in users.all()}
    assert {name: (client.name, names[client.user], client.type) for name, client in held.items()} == {
        "laptop": ("laptop", "local", "agent"), "alice.codex": ("codex", "alice", "agent"), "alice.desk.codex": ("desk.codex", "alice", "agent"), "bob.reader": ("reader", "bob", "agent"),
    }  # fmt: skip
    assert held["bob.reader"].permissions == ("ask",) and held["laptop"].permissions == ("ask", "tell", "distill")
    assert instance.tokens_file.read_text() == before

    clients.remove(held["laptop"].id)
    start(instance, users, clients)
    assert clients.verify(tokens["laptop"]) is None and len(users.all()) == 4


def test_what_a_user_sent_before_they_had_an_id_is_still_theirs(users):
    owner, alice = users.add("sam", member="local", priority=1), users.add("alice", member="alice", priority=10)
    senders = Senders(users.all())
    assert [senders.who(sent) for sent in ("alice.codex", "alice.laptop", "laptop", None, alice.id, "gone.codex")] == [alice.id, alice.id, owner.id, owner.id, alice.id, "gone"]
    users.change("alice", name="alice-b")
    assert Senders(users.all()).name("alice.codex") == "alice-b" and senders.priorities == {owner.id: 1, alice.id: 10}
    assert sender({"token": "alice.codex", "user_id": alice.id}) == alice.id and sender({"token": "laptop"}) == "laptop" and sender({"token": None}) is None
