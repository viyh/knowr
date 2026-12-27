"""The spaces that each device gets: moving over to them, picking them, and what a request can reach."""

import pytest

from knowr import changes, files
from knowr.clients import Clients
from knowr.devices import Devices
from knowr.git import Repo
from knowr.instance import RESERVED, Instance, SpaceError, free_name
from knowr.moving import place, start
from knowr.users import Users


class Kept:
    """An instance's data, with the owner, and clients as they were before devices."""

    def __init__(self, root):
        self.instance = Instance(root / "data", root / "cache")
        self.instance.init()
        self.clients, self.devices = Clients(self.instance.clients_file), Devices(self.instance.devices_file)
        self.users = Users(self.instance.users_file, owned=self.devices.owned)
        start(self.instance, self.users, self.clients)
        self.owner = self.users.owner()

    def space(self, name: str) -> str:
        space = self.instance.create_space(name).id
        self.users.give(self.owner.id, space, "manager")
        return space

    def client(self, name: str, *spaces: str, computer: str | None = None, permissions=("ask", "tell"), user=None, type: str = "agent") -> str:
        client, _ = self.clients.add(name, type, (user or self.owner).id, [self.instance.find(space)[0] for space in spaces], permissions, expires="2999-01-01T00:00:00Z")
        if computer:
            with self.clients._file.changing() as entries:
                next(entry for entry in entries if entry["id"] == client.id)["computer"] = computer
        return client.id

    def move(self, name: str | None = "laptop1") -> dict[str, dict]:
        """What each device gets once knowr starts, by their names, its own space first, with whether it can add there."""
        place(self.instance, self.users, self.clients, self.devices, name)
        names = self.instance.spaces()
        return {device.label: {names[space]: add for space, add in device.gets().items()} for device in self.devices.all()}

    def listed(self, client: str) -> list[str] | None:
        names = self.instance.spaces()
        spaces = self.devices.of(client).clients[client]
        return None if spaces is None else [names[space] for space in spaces]


@pytest.fixture
def kept(tmp_path) -> Kept:
    return Kept(tmp_path)


def test_one_computer_keeps_its_space_as_its_own(kept):
    kept.space("garden")
    codex, reader = kept.client("codex", "me", "garden"), kept.client("reader", "garden", permissions=["ask"])
    nightly = kept.client("nightly", "me", type="automation", permissions=["ask"])
    before = kept.instance.spaces()
    assert kept.move() == {"laptop1": {"me": True, "garden": True}}
    assert kept.instance.spaces() == before and kept.devices.of(nightly) is None
    assert kept.listed(codex) is None and kept.listed(reader) == ["garden"]
    assert kept.users.owner().spaces == dict.fromkeys(before, "manager")
    written = kept.instance.devices_file.read_text(), kept.instance.clients_file.read_text()
    assert kept.move("laptop1") and (kept.instance.devices_file.read_text(), kept.instance.clients_file.read_text()) == written


def test_a_space_that_the_owners_other_devices_have_too_becomes_their_own(kept):
    here, away, glaze = kept.client("codex", "me"), kept.client("codex-laptop2", "me", computer="laptop2"), kept.space("glazes")
    kept.client("codex-laptop3", "glazes", computer="laptop3", permissions=["ask"])
    found = kept.move()
    assert found == {"laptop1": {"laptop1": True, "me": True}, "laptop2": {"laptop2": True, "me": True}, "laptop3": {"laptop3": True, "glazes": False}}
    me = kept.instance.find("me")[0]
    assert (kept.devices.kind(me), kept.devices.kind(glaze), kept.devices.user_space(kept.owner.id)) == ("user", "shared", me)
    assert kept.listed(here) is None and kept.listed(away) is None
    assert {space for client in kept.clients.all() if client.id == away for space in client.spaces} == {me, kept.devices.of(away).space}


def test_a_space_that_someone_else_has_a_role_in_is_shared(kept):
    alex = kept.users.add("alex", spaces={kept.instance.find("me")[0]: "reader"})
    codex = kept.client("codex", "me")
    theirs = kept.client("codex", "me", user=alex, permissions=["ask"])
    assert kept.move() == {"laptop1": {"laptop1": True, "me": True}, "alex": {"alex": True, "me": False}}
    me = kept.instance.find("me")[0]
    assert kept.devices.kind(me) == "shared" and kept.listed(codex) is None and kept.listed(theirs) is None
    [owner, alex] = kept.users.all()
    assert me in owner.spaces and alex.spaces == {me: "reader", kept.devices.of(theirs).space: "manager"}


def test_the_vacuum_goes_on_with_the_space_it_had(kept):
    (kept.instance.root / "vacuum.yaml").write_text("version: 0\nfolders:\n  - {name: notes, path: ~/notes}\n")
    kept.client("vacuum", "me", type="vacuum", permissions=["vacuum"])
    kept.client("codex", "me", computer="laptop2")
    assert kept.move()["laptop1"] == {"laptop1": True, "me": True}
    assert files.parse_yaml((kept.instance.root / "vacuum.yaml").read_text(), "vacuum", "vacuum.yaml")["space"] == kept.instance.find("me")[0]


def test_a_new_devices_space_is_named_after_it(kept):
    kept.move()
    kept.space("laptop2")
    kept.client("codex", "me", "laptop2", computer="laptop2")
    assert kept.move()["laptop2"] == {f"{kept.owner.name}-laptop2": True, "laptop2": True}, "what's only laptop1's by then stays there"
    assert free_name(["a", "b-a", "b-a-2"], "a", "b-a") == "b-a-3" and free_name([], "device") == "device-2"


def test_a_space_with_a_name_that_means_another_is_renamed(kept):
    for word in RESERVED:
        with pytest.raises(SpaceError, match="always means your own"):
            kept.instance.create_space(word)
    space = kept.space("garden")
    (kept.instance.spaces_dir / "garden").rename(kept.instance.spaces_dir / "user")
    kept.client("codex", "me")
    kept.move()
    assert kept.instance.spaces()[space] == "user-2"


# Requests


@pytest.fixture
def two(serve):
    """A knowr with a space of the owner's own and a shared one, and an agent here and on laptop2."""
    served = serve().start()
    assert served.cli("space", "create", "everywhere", "--user").returncode == 0
    created = served.cli("space", "create", "kiln-app")
    assert created.stdout.splitlines()[1:] == ["No device gets it yet. To give it to one: knowr device set DEVICE --space kiln-app"], created.stderr
    served.here, served.away = served.client("codex", tool="codex"), served.client("codex-laptop2", tool="codex", device="laptop2")
    return served


def spaces(served, token: str) -> list[str]:
    return [space["name"] for space in served.http("GET", "/v0/spaces", token=token).body["spaces"]]


def tell(served, space: str, token: str, text: str = "Cone 6 is 1222 C.\n"):
    return served.http("POST", f"/v0/s/{space}/tell", {"source": text}, token=token)


def told(served, space: str, token: str) -> str:
    """The space that keeps what's told to one."""
    answer = tell(served, space, token)
    assert answer.status == 200, answer.body
    return next(folder.name for folder in (served.root / "data" / "spaces").iterdir() if changes.QUEUED_PREFIX + answer.body["change"] in Repo(folder).run("for-each-ref", "--format=%(refname)"))


def test_each_device_reaches_only_its_spaces(two):
    assert (spaces(two, two.here), spaces(two, two.away)) == (["everywhere", "me"], ["everywhere", "laptop2"])
    assert (told(two, "_", two.away), told(two, "device", two.here)) == ("laptop2", "me")
    for space, token in (("me", two.away), ("laptop2", two.here), ("kiln-app", two.here), ("nowhere", two.here)):
        for path, body in (("ask", {"query": "kiln"}), ("tell", {"source": "x\n"})):
            hidden = two.http("POST", f"/v0/s/{space}/{path}", body, token=token)
            assert (hidden.status, hidden.body) == (404, {"error": f"there's no space named {space!r}"})
        assert f"\n{space}: " not in two.http("GET", "/v0/instructions?spaces=all", token=token).body["instructions"]


def test_a_device_adds_only_where_it_can(two):
    assert two.http("POST", "/v0/s/user/ask", {"query": "kiln"}, token=two.away).status == 200
    refused = tell(two, "user", two.away)
    assert refused.status == 403 and refused.body["error"].endswith("knowr device set laptop2 --space everywhere --add")
    changed = two.cli("device", "set", "laptop2", "--space", "user", "--space", "kiln-app", "--add")
    assert changed.stdout == "laptop2 gets laptop2, everywhere, kiln-app.\n"
    assert [told(two, space, two.away) for space in ("user", "kiln-app")] == ["everywhere", "kiln-app"]
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--no-space", "user").stdout == "laptop2 gets laptop2, kiln-app (read only).\n"
    assert tell(two, "kiln-app", two.away).status == 403 and tell(two, "user", two.away).status == 404
    assert two.local("POST", "/v0/s/kiln-app/tell", {"source": "A person can.\n"}).status == 200


def test_what_a_device_cant_be_given(two):
    for given, said in (
        (["--space", "me"], "me is only for knowr's own device"), (["--space", "laptop2", "--add"], "is the own space of laptop2"), (["--no-space", "laptop2"], "is the own space of laptop2"),
        (["--no-space", "kiln-app"], "laptop2 doesn't get the space kiln-app"), (["--space", "nowhere"], "has no space named 'nowhere'"), ([], "say what to change: --space or --no-space"),
    ):  # fmt: skip
        refused = two.cli("device", "set", "laptop2", *given)
        assert refused.returncode and said in refused.stderr, given
    assert two.cli("space", "create", "again", "--user").stderr.strip().endswith("you have a space of your own already")
    assert "always means your own device's space" in two.cli("space", "create", "device").stderr


def test_a_client_can_have_fewer_spaces_than_its_device(two):
    refused = two.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app")
    assert "laptop2 doesn't get the space kiln-app; knowr device set laptop2 --space kiln-app gives it one" in refused.stderr
    assert "narrow-laptop2" not in two.cli("client", "list").stdout
    two.gives("kiln-app", device="laptop2")
    token = two.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app").stdout.strip()
    assert spaces(two, token) == ["kiln-app"] and told(two, "_", token) == "kiln-app"
    only = two.cli("device", "set", "laptop2", "--no-space", "kiln-app")
    assert "would have no space left" in only.stderr
    assert two.cli("client", "set", "narrow-laptop2", "--every-space").stdout == "narrow-laptop2 can ask, tell in everywhere, kiln-app, laptop2.\n"
    assert two.cli("client", "set", "narrow-laptop2", "--space", "device", "--space", "user").stdout == "narrow-laptop2 can ask, tell in everywhere, laptop2.\n"
    assert two.cli("device", "set", "laptop2", "--no-space", "kiln-app").returncode == 0 and spaces(two, token) == ["everywhere", "laptop2"]


def test_the_owners_two_spaces(two):
    listed = two.cli("space", "list").stdout
    assert [line.split("  ")[0] for line in listed.splitlines()[1:]] == ["everywhere", "kiln-app", "laptop2", "me"] and "a user's own" in listed
    assert two.cli("space", "id", "user").stdout.strip() == two.space_id("everywhere") and two.cli("space", "id", "device").stdout.strip() == two.space_id("me")
    devices = two.cli("device", "list").stdout
    assert "me, everywhere (read only)" in devices and "laptop2, everywhere (read only)" in devices


def test_someone_else_picks_for_their_own_devices(two):
    alex = two.local("POST", "/v0/admin/users", {"name": "alex", "password": "a long password for alex", "spaces": {"kiln-app": "contributor"}})
    assert alex.status == 200, alex.body
    assert two.local("POST", "/v0/admin/users/alex", {"spaces": {"me": "reader"}}).status == 400, "no one else has a role in a device's own"
    key = two.local("POST", "/v0/sign-in", {"name": "alex", "password": "a long password for alex", "kind": "terminal"}).body["key"]
    signed_in = {"Authorization": f"Bearer {key}"}
    token = two.local("POST", "/v0/admin/clients", {"name": "codex"}, headers=signed_in).body["token"]
    assert spaces(two, token) == ["alex"]
    assert two.local("POST", "/v0/admin/devices/alex", {"spaces": {"kiln-app": "add"}}, headers=signed_in).status == 200
    assert two.local("POST", "/v0/admin/devices/alex", {"spaces": {"everywhere": "read"}}, headers=signed_in).status == 404
    assert two.local("POST", "/v0/admin/devices/laptop2", {"spaces": {"kiln-app": "read"}}, headers=signed_in).status == 404
    assert spaces(two, token) == ["alex", "kiln-app"] and tell(two, "kiln-app", token).status == 200
    assert two.local("POST", "/v0/admin/spaces", {"name": "for-all"}, headers=signed_in).status == 403
    assert two.local("POST", "/v0/admin/spaces", {"name": "alexs", "user": True}, headers=signed_in).status == 200
    assert spaces(two, token) == ["alex", "alexs", "kiln-app"] and "alexs" not in spaces(two, two.here)
