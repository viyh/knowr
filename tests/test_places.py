"""The spaces that each device gets: moving over to them, picking them, and what a request can reach."""

import json
import re
from itertools import product

import pytest

from knowr import changes, files
from knowr.callers import Caller
from knowr.clients import Clients
from knowr.devices import Devices
from knowr.git import Repo
from knowr.instance import RESERVED, Instance, SpaceError, free_name
from knowr.moving import place, start
from knowr.permissions import PERMISSIONS
from knowr.users import Users
from tests.test_activity import soon

BOTH = ("ask", "tell")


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
        client, _ = self.clients.add(name, type, (user or self.owner).id, {self.instance.find(space)[0]: permissions for space in spaces}, expires="2999-01-01T00:00:00Z")
        if computer:
            with self.clients._file.changing() as entries:
                next(entry for entry in entries if entry["id"] == client.id)["computer"] = computer
        return client.id

    def move(self, name: str | None = "laptop1") -> dict[str, dict]:
        """What each device gets once knowr starts, by their names, its own space first, with its permissions there."""
        place(self.instance, self.users, self.clients, self.devices, name)
        names = self.instance.spaces()
        return {device.label: {names[space]: permissions for space, permissions in device.gets().items()} for device in self.devices.all()}

    def listed(self, client: str) -> list[str] | None:
        names = self.instance.spaces()
        found = self.clients.get(client)
        return None if found.every_space else [names[space] for space in found.spaces]


@pytest.fixture
def kept(tmp_path) -> Kept:
    return Kept(tmp_path)


def test_one_computer_keeps_its_space_as_its_own(kept):
    kept.space("garden")
    codex, reader = kept.client("codex", "me", "garden"), kept.client("reader", "garden", permissions=["ask"])
    nightly = kept.client("nightly", "me", type="automation", permissions=["ask"])
    before = kept.instance.spaces()
    assert kept.move() == {"laptop1": {"me": BOTH, "garden": BOTH}}
    assert kept.instance.spaces() == before and kept.devices.of(nightly) is None
    assert kept.listed(codex) is None and kept.listed(reader) == ["garden"]
    assert kept.users.owner().spaces == dict.fromkeys(before, "manager")
    written = kept.instance.devices_file.read_text(), kept.instance.clients_file.read_text()
    assert kept.move("laptop1") and (kept.instance.devices_file.read_text(), kept.instance.clients_file.read_text()) == written


def test_a_client_without_the_devices_own_space_keeps_its_list(kept):
    kept.space("garden")
    agent = kept.client("codex", "garden")
    assert kept.move() == {"laptop1": {"me": BOTH, "garden": BOTH}} and kept.listed(agent) == ["garden"]


@pytest.mark.parametrize("computers", [(None, None), (None, "laptop2"), ("laptop2", "laptop3")])
@pytest.mark.parametrize("theirs", [(), ("me",), ("garden",)])
def test_no_client_can_do_more_or_less_than_before(tmp_path, computers, theirs):
    choices, permissions = (("me",), ("garden",), ("me", "garden")), (("ask",), ("tell",), ("ask", "tell"), ("distill",))
    for number, (one, other) in enumerate(product(choices, choices)):
        kept = Kept(tmp_path / str(number))
        kept.space("garden")
        alex = kept.users.add("alex", spaces={kept.instance.find(space)[0]: "contributor" for space in theirs}) if theirs else None
        added = [kept.client(f"a{at}", *spaces, computer=computer, permissions=permissions[(number + at) % 4]) for at, (spaces, computer) in enumerate(zip((one, other), computers, strict=True))]
        added += [kept.client("b", *theirs, user=alex)] if alex else []
        spaces, users = tuple(kept.instance.spaces()), {user.id: user for user in kept.users.all()}
        could = {(client.id, space, need) for client in kept.clients.all() for space in spaces for need in PERMISSIONS if need in client.given(space) and users[client.user].may(need, space)}
        kept.move()
        users = {user.id: user for user in kept.users.all()}
        callers = [Caller(users[client.user], client, device=device) for client in kept.clients.all() if (device := kept.devices.of(client.id))]
        assert {(caller.client.id, space, need) for caller in callers for space in spaces for need in PERMISSIONS if caller.may(need, space)} == could, (one, other)
        assert could and len(callers) == len(added)


def test_a_move_that_was_stopped_goes_on_as_it_began(kept, monkeypatch):
    kept.client("codex", "me"), kept.client("codex-laptop2", "me", computer="laptop2")
    set_up = kept.devices.set_up

    def stopped(device: str, *more):
        if kept.devices.get(device).here:
            raise OSError("stopped")
        return set_up(device, *more)

    monkeypatch.setattr(kept.devices, "set_up", stopped)
    with pytest.raises(OSError, match="stopped"):
        kept.move()
    monkeypatch.undo()
    kept.move()
    me = kept.instance.find("me")[0]
    assert kept.devices.kind(me) == "user" and [device.gets()[me] for device in kept.devices.all()] == [BOTH, BOTH]


def test_a_space_that_the_owners_other_devices_have_too_becomes_their_own(kept):
    here, away, glaze = kept.client("codex", "me"), kept.client("codex-laptop2", "me", computer="laptop2"), kept.space("glazes")
    kept.client("codex-laptop3", "glazes", computer="laptop3", permissions=["ask"])
    found = kept.move()
    assert found == {"laptop1": {"laptop1": BOTH, "me": BOTH}, "laptop2": {"laptop2": BOTH, "me": BOTH}, "laptop3": {"laptop3": BOTH, "glazes": ("ask",)}}
    me = kept.instance.find("me")[0]
    assert (kept.devices.kind(me), kept.devices.kind(glaze), kept.devices.user_space(kept.owner.id)) == ("user", "shared", me)
    assert kept.listed(here) is None and kept.listed(away) is None
    assert set(kept.devices.of(away).gets()) == {me, kept.devices.of(away).space}


def test_a_space_that_someone_else_has_a_role_in_is_shared(kept):
    alex = kept.users.add("alex", spaces={kept.instance.find("me")[0]: "reader"})
    codex = kept.client("codex", "me")
    theirs = kept.client("codex", "me", user=alex, permissions=["ask"])
    assert kept.move() == {"laptop1": {"laptop1": BOTH, "me": BOTH}, "alex": {"alex": BOTH, "me": ("ask",)}}
    me = kept.instance.find("me")[0]
    assert kept.devices.kind(me) == "shared" and kept.listed(codex) is None and kept.listed(theirs) is None
    [owner, alex] = kept.users.all()
    assert me in owner.spaces and alex.spaces == {me: "reader", kept.devices.of(theirs).space: "manager"}


def test_the_vacuum_goes_on_with_the_space_it_had(kept):
    (kept.instance.root / "vacuum.yaml").write_text("version: 0\nfolders:\n  - {name: notes, path: ~/notes}\n")
    kept.client("vacuum", "me", type="vacuum", permissions=["vacuum"])
    kept.client("codex", "me", computer="laptop2")
    assert kept.move()["laptop1"] == {"laptop1": BOTH, "me": BOTH}
    assert files.parse_yaml((kept.instance.root / "vacuum.yaml").read_text(), "vacuum", "vacuum.yaml")["space"] == kept.instance.find("me")[0]


def test_a_new_devices_space_is_named_after_it(kept):
    kept.move()
    kept.space("laptop2")
    kept.client("codex", "me", "laptop2", computer="laptop2")
    assert kept.move()["laptop2"] == {f"{kept.owner.name}-laptop2": BOTH, "laptop2": BOTH}, "what's only laptop1's by then stays there"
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
    served.here, served.away = served.client("codex", agent="codex"), served.client("codex-laptop2", agent="codex", device="laptop2")
    return served


def spaces(served, token: str) -> list[str]:
    return [space["name"] for space in served.http("GET", "/v0/spaces", token=token).body["spaces"]]


def claim(served, space: str) -> str:
    """The ID of a claim that's distilled from what the space was told, on a page about the kiln."""
    sheet = served.local("POST", f"/v0/s/{space}/distill", {}).body
    text, path = sheet["sources"][0]["text"].partition(": ")[2].strip(), "pages/reference/kiln.md"
    operations = [
        {"op": "create_page", "page": path, "kind": "reference", "title": "Kiln", "sections": ["Facts"], "keywords": None},
        {"op": "add_claim", "page": path, "section": "Facts", "text": text, "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None},
    ]
    done = served.local("POST", f"/v0/s/{space}/distill", {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Adds the kiln", "operations": operations, "skipped": []}).body
    assert done["status"] == "applied", done
    return done["added"][0]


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


def test_an_agent_distills_only_where_its_device_can_ask_and_tell(two):
    told(two, "user", two.here)
    assert two.cli("client", "set", "codex-laptop2", "--every-space", "--allow", "ask", "--allow", "tell", "--allow", "distill").returncode == 0
    reads = lambda: [two.http("GET", "/v0/s/user/queue", token=two.away), two.http("POST", "/v0/s/user/distill", {}, token=two.away)]
    for allowed, lacking in ((("tell",), "ask"), (("ask",), "tell")):
        two.cli("device", "set", "laptop2", "--space", "user", *(word for one in allowed for word in ("--allow", one)))
        for answer in reads():
            assert (answer.status, answer.body) == (403, {"error": f"laptop2 can't {lacking} in everywhere; to let it, run knowr device set laptop2 --space everywhere --allow ask --allow tell"})
    two.cli("device", "set", "laptop2", "--space", "user", "--allow", "ask", "--allow", "tell")
    queue, sheet = reads()
    assert (queue.status, sheet.status) == (200, 200) and "Cone 6" in sheet.body["sources"][0]["text"]


def test_the_vacuums_list_names_only_spaces_it_can_send_to(two):
    folders = [{"name": "notes", "path": "~/notes", "include": ["**/*.md"]}]
    save = lambda **wanted: two.local("POST", "/v0/admin/vacuum", {**wanted, "version": two.local("GET", "/v0/admin/vacuum").body["version"]})
    name = next(device["id"] for device in two.local("GET", "/v0/admin/devices").body["devices"] if device["here"])
    saved = save(folders=folders)
    assert (saved.status, saved.body["space"], saved.body["sends_to"]) == (200, "me", ["everywhere", "me"])
    for wanted in ({"space": "kiln-app"}, {"folders": [{**folders[0], "spaces": {"kiln-app": ["kiln/**"]}}]}):
        refused = save(**wanted)
        assert refused.status == 400 and f"can't tell in kiln-app; to let it, run knowr device set {name} --space kiln-app --allow tell" in refused.body["error"]
    assert two.local("GET", "/v0/admin/vacuum").body["space"] == "me" and save(watch={"interval": "2m"}).status == 200
    assert two.cli("device", "set", name, "--space", "kiln-app", "--allow", "ask").returncode == 0
    assert save(space="kiln-app").status == 400
    assert two.cli("device", "set", name, "--space", "kiln-app", "--allow", "ask", "--allow", "tell").returncode == 0
    moved = save(space="kiln-app")
    assert (moved.status, moved.body["space"], moved.body["sends_to"]) == (200, "kiln-app", ["everywhere", "kiln-app", "me"])
    two.client("knowr-vacuum", type="vacuum")
    assert two.cli("client", "set", "knowr-vacuum", "--no-space", "everywhere").stdout == "knowr-vacuum can vacuum in every other space; nothing in everywhere.\n"
    assert two.local("GET", "/v0/admin/vacuum").body["sends_to"] == ["kiln-app", "me"]
    refused = save(space="everywhere")
    assert refused.status == 400 and "can't send to everywhere" in refused.body["error"]


def test_a_client_changes_as_asked_or_not_at_all(two):
    [client] = [one for one in two.local("GET", "/v0/admin/clients").body["clients"] if one["name"] == "codex-laptop2"]
    change = lambda **body: two.local("POST", f"/v0/admin/clients/{client['id']}", body)
    for body, why in (
        ({"spaces": {}}, "say which permissions"), ({"every_space": [], "reset": True}, "at least one permission"), ({"spaces": {"user": "ask"}}, "a list of permissions"), ({"every_space": [["ask"]]}, "a list of permissions"),
        ({"spaces": {"user": ["ask"], "kiln-app": ["ask"]}}, "doesn't get the space kiln-app"), ({"spaces": {"user": ["ask"], "nowhere": ["ask"]}}, "no space named 'nowhere'"),
        ({"every_space": ["ask", "copy"]}, "can't have copy"),
    ):  # fmt: skip
        refused = change(**body)
        assert refused.status in (400, 404, 409) and why in refused.body["error"], (body, refused)
        assert two.local("GET", "/v0/admin/clients").body["clients"] and next(one for one in two.local("GET", "/v0/admin/clients").body["clients"] if one["id"] == client["id"])["every_space"] == client["every_space"]
        assert spaces(two, two.away) == ["everywhere", "laptop2"]
    changed = change(spaces={"user": ["ask"]}, every_space=[], reset=True).body["client"]
    assert (changed["spaces"], changed["every_space"], spaces(two, two.away)) == ({"everywhere": ["ask"]}, [], ["everywhere"])
    assert change(spaces={"user": ["ask"]}, reset=True).status == 400
    changed = change(every_space=["tell", "ask"], reset=True).body["client"]
    assert (changed["spaces"], changed["every_space"], spaces(two, two.away)) == ({}, ["ask", "tell"], ["everywhere", "laptop2"])


def test_a_client_can_do_other_things_in_each_space(two):
    """What it was given in a space counts there only, and never for more than its device can do."""
    set_ = lambda *more: two.cli("client", "set", "codex-laptop2", *more)
    asks = lambda space: two.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=two.away).status
    tells = lambda space: tell(two, space, two.away).status
    distills = lambda space: two.http("POST", f"/v0/s/{space}/distill", {}, token=two.away).status
    can = lambda: {space: (asks(space), tells(space), distills(space)) for space in ("device", "user", "kiln-app")}
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--allow", "ask", "--allow", "tell").returncode == 0
    assert set_("--every-space", "--allow", "ask", "--allow", "tell").stdout == "codex-laptop2 can ask, tell in every space.\n"
    assert can() == {"device": (200, 200, 403), "user": (200, 403, 403), "kiln-app": (200, 200, 403)}
    assert set_("--space", "kiln-app", "--allow", "ask").stdout == "codex-laptop2 can ask in kiln-app; ask, tell in every other space.\n"
    assert can() == {"device": (200, 200, 403), "user": (200, 403, 403), "kiln-app": (200, 403, 403)}
    assert set_("--space", "user", "--allow", "ask", "--allow", "tell", "--allow", "distill").returncode == 0
    assert can()["user"] == (200, 403, 403), "its device can only ask there"
    assert set_("--space", "device", "--allow", "ask", "--allow", "distill").returncode == 0
    assert can() == {"device": (200, 403, 200), "user": (200, 403, 403), "kiln-app": (200, 403, 403)}
    assert set_("--no-space", "kiln-app").returncode == 0
    assert can()["kiln-app"] == (404, 404, 404) and spaces(two, two.away) == ["everywhere", "laptop2"], "it can't tell that there is one"
    assert two.http("POST", "/v0/s/_/ask", {"query": "kiln"}, token=two.away).status == 200


def test_a_space_that_a_device_gets_later_is_a_new_one_to_its_clients(two):
    asks = lambda: two.http("POST", "/v0/s/kiln-app/ask", {"query": "kiln"}, token=two.away).status
    gets = lambda *more: two.cli("device", "set", "laptop2", *more).returncode
    assert two.cli("client", "set", "codex-laptop2", "--space", "user", "--allow", "ask", "--no-every-space").stdout == "codex-laptop2 can ask in everywhere.\n"
    assert (asks(), gets("--space", "kiln-app"), asks()) == (404, 0, 404), "it has only the one it was given"
    assert two.cli("client", "set", "codex-laptop2", "--every-space", "--allow", "ask").returncode == 0 and asks() == 200
    assert gets("--no-space", "kiln-app") == 0 and asks() == 404
    assert gets("--space", "kiln-app") == 0 and asks() == 200


def test_what_a_client_gets_in_new_spaces_leaves_the_others(two):
    """A space it can't use stays that way, even one that its device doesn't have by then."""
    asks = lambda space: two.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=two.away).status
    gets = lambda *more: two.cli("device", "set", "laptop2", *more).returncode
    change = lambda **body: two.local("POST", "/v0/admin/clients/codex-laptop2", body).body["client"]
    assert two.cli("space", "create", "glazes").returncode == gets("--space", "kiln-app", "--space", "glazes") == 0
    assert two.cli("client", "set", "codex-laptop2", "--no-space", "kiln-app").returncode == gets("--no-space", "kiln-app") == 0
    changed, had = change(every_space=["ask", "rules"]), ["ask", "tell", "distill"]
    assert (changed["every_space"], changed["spaces"]) == (["ask", "rules"], {"kiln-app": [], "everywhere": had, "glazes": had, "laptop2": had})
    assert gets("--space", "kiln-app") == 0 and (asks("kiln-app"), asks("glazes")) == (404, 200)
    assert change(every_space=[])["every_space"] == [] and (asks("kiln-app"), asks("glazes"), asks("device")) == (404, 200, 200)
    assert two.cli("space", "create", "tiles").returncode == gets("--space", "tiles") == 0 and asks("tiles") == 404
    assert two.cli("client", "set", "codex-laptop2", "--every-space").stdout == "codex-laptop2 can ask, tell in every space.\n"
    assert (asks("kiln-app"), asks("tiles")) == (200, 200)


def test_a_device_adds_only_where_it_can(two):
    assert two.http("POST", "/v0/s/user/ask", {"query": "kiln"}, token=two.away).status == 200 and told(two, "user", two.here) == "everywhere"
    refused = tell(two, "user", two.away)
    assert (refused.status, refused.body["error"]) == (403, "laptop2 can't tell in everywhere; to let it, run knowr device set laptop2 --space everywhere --allow ask --allow tell")
    changed = two.cli("device", "set", "laptop2", "--space", "user", "--space", "kiln-app", "--allow", "tell", "--allow", "ask")
    assert changed.stdout == "laptop2 can ask, tell in laptop2, everywhere, kiln-app.\n"
    assert [told(two, space, two.away) for space in ("user", "kiln-app")] == ["everywhere", "kiln-app"]
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--no-space", "user").stdout == "laptop2 can ask, tell in laptop2; ask in kiln-app.\n"
    assert tell(two, "kiln-app", two.away).status == 403 and tell(two, "user", two.away).status == 404
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--allow", "tell").stdout == "laptop2 can ask, tell in laptop2; tell in kiln-app.\n"
    asks = two.http("POST", "/v0/s/kiln-app/ask", {"query": "kiln"}, token=two.away)
    assert (asks.status, told(two, "kiln-app", two.away)) == (403, "kiln-app") and "laptop2 can't ask in kiln-app; to let it" in asks.body["error"]
    assert two.http("POST", "/v0/s/_/ask", {"query": "kiln"}, token=two.away).status == 200, "it asks where it can"
    assert two.local("POST", "/v0/s/kiln-app/tell", {"source": "A person can.\n"}).status == 200


def test_a_device_is_shown_with_what_its_users_role_allows(two):
    def role(**spaces) -> None:
        assert two.local("POST", "/v0/admin/users/sam", {"spaces": spaces}).status == 200

    shown = lambda: next(device for device in two.local("GET", "/v0/admin/devices").body["devices"] if device["name"] == "tablet")
    listed = lambda: next(re.split(r"\s{2,}", line)[3:5] for line in two.cli("device", "list").stdout.splitlines() if "  tablet  " in line)
    assert two.local("POST", "/v0/admin/users", {"name": "sam", "password": "a long password for sam", "spaces": {"kiln-app": "contributor"}}).status == 200
    assert two.local("POST", "/v0/admin/clients", {"name": "codex-tablet", "agent": "codex", "device": "tablet", "user": "sam", "spaces": {"kiln-app": ["ask", "tell"]}}).status == 200
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({"kiln-app": ["ask", "tell"]}, {"kiln-app": ["ask", "tell"]}, ["tablet, kiln-app", "tablet, kiln-app"])
    role(**{"kiln-app": "reader"})
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({"kiln-app": ["ask", "tell"]}, {"kiln-app": ["ask"]}, ["tablet, kiln-app", "tablet"])
    role()
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({}, {}, ["tablet", "tablet"])


def test_a_client_with_every_space_of_its_device_says_so(two):
    every = lambda: {client["name"]: client["every_space"] for client in two.local("GET", "/v0/admin/clients").body["clients"]}
    own = lambda: two.http("GET", "/v0/spaces", token=two.away).body["client"]["every_space"]
    had = every()["codex"]
    assert every() == {"codex": had, "codex-laptop2": had} and own() == had
    assert two.cli("client", "set", "codex-laptop2", "--space", "user", "--no-every-space").stdout == "codex-laptop2 can ask, tell in everywhere.\n"
    assert every() == {"codex": had, "codex-laptop2": []} and own() == []
    assert two.cli("client", "set", "codex-laptop2", "--every-space").stdout == "codex-laptop2 can ask, tell in every space.\n"


def test_what_a_device_cant_be_given(two):
    for given, said in (
        (["--space", "me"], "me is only for knowr's own device"), (["--space", "laptop2", "--allow", "ask"], "is the own space of laptop2"), (["--no-space", "laptop2"], "is the own space of laptop2"),
        (["--no-space", "kiln-app"], "laptop2 doesn't get the space kiln-app"), (["--space", "nowhere"], "has no space named 'nowhere'"), ([], "say what to change: --space, --no-space"),
    ):  # fmt: skip
        refused = two.cli("device", "set", "laptop2", *given)
        assert refused.returncode and said in refused.stderr, given
    held = two.local("GET", "/v0/admin/devices").body["devices"]
    [laptop2], [here] = ([device for device in held if device["here"] == own] for own in (False, True))
    for name in ("Not a name", here["name"]):
        assert two.local("POST", f"/v0/admin/devices/{laptop2['id']}", {"name": name, "spaces": {"user": ["ask", "tell"]}}).status == 400
        assert two.local("GET", "/v0/admin/devices").body["devices"] == held, "nothing changed"
    assert two.cli("space", "create", "again", "--user").stderr.strip().endswith("you have a space of your own already")
    assert "always means your own device's space" in two.cli("space", "create", "device").stderr


def ask(served, token: str, space: str = "_", **body):
    return served.http("POST", f"/v0/s/{space}/ask", body, token=token)


@pytest.fixture
def filled(two):
    """Each space knows something about the kiln, and laptop2 gets the shared one too."""
    two.gives("kiln-app", device="laptop2")
    for space, text in (("everywhere", "Log every kiln firing."), ("kiln-app", "The kiln app runs on port 4410."), ("me", "The kiln key is in the desk."), ("laptop2", "The kiln drawings are on this laptop.")):
        assert two.local("POST", f"/v0/s/{space}/tell", {"source": f"{text}\n"}).status == 200
    return two


def test_a_question_goes_to_every_space_of_the_device_and_no_other(filled):
    found = ask(filled, filled.away, query="kiln").body
    assert found["found"] == 3 and all(f"{space}: " in found["text"] for space in ("laptop2", "kiln-app", "everywhere")) and "desk" not in found["text"]
    here = ask(filled, filled.here, query="kiln").body
    assert here["found"] == 2 and "desk" in here["text"] and "4410" not in here["text"]
    assert ask(filled, filled.away, "device", query="kiln").body["found"] == ask(filled, filled.away, "user", query="kiln").body["found"] == 1
    assert "desk" in filled.cli("ask", "kiln").stdout and "Log every" not in filled.cli("ask", "kiln").stdout, "someone signed in asks their default space"
    start = ask(filled, filled.away).body["text"]
    assert [line.split(":")[0] for line in start.splitlines() if line.startswith(("laptop2: ", "kiln-app: ", "everywhere: "))][:3] == ["laptop2", "kiln-app", "everywhere"]


def test_a_client_asks_only_the_spaces_it_has(filled):
    token = filled.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app", "--space", "user").stdout.strip()
    found = ask(filled, token, query="kiln").body
    assert found["found"] == 2 and "drawings" not in found["text"]
    assert filled.cli("device", "set", "laptop2", "--no-space", "kiln-app").returncode == 0
    assert ask(filled, token, query="kiln").body["found"] == 1 and ask(filled, filled.away, query="kiln").body["found"] == 2


def test_the_log_has_each_space_an_answer_is_from(filled):
    find = lambda: filled.local("GET", "/v0/admin/log?action=ask&limit=1").body["records"]
    ids = {space: filled.space_id(space) for space in ("laptop2", "kiln-app", "everywhere")}
    for query, space, expected in (("kiln", None, set(ids.values())), ("drawings", "laptop2", {ids["laptop2"]})):
        assert ask(filled, filled.away, query=query).status == 200
        [record] = soon(lambda: [item for item in find() if set(item["spaces"]) == expected])
        assert (record["space"], record["space_id"]) == (space, ids.get(space))
    assert ask(filled, filled.away, page="pages/none.md").status == 400
    [record] = soon(lambda: [item for item in find() if item["outcome"] == "refused"])
    assert record["space"] is None and set(record["spaces"]) == set(ids.values())


def test_a_claim_is_looked_up_in_every_space(filled):
    claims = {space: claim(filled, space) for space in ("laptop2", "everywhere", "me")}
    found = filled.http("POST", "/v0/s/_/claims", {"ids": list(claims.values())}, token=filled.away).body
    assert [(item["claim"], item["space"]) for item in found["claims"]] == [(claims[space], space) for space in ("laptop2", "everywhere")] and found["missing"] == [claims["me"]]
    page = ask(filled, filled.away, page="pages/reference/kiln.md")
    assert page.status == 400 and "laptop2" in page.body["error"] and "everywhere" in page.body["error"]
    assert ask(filled, filled.away, "user", page="pages/reference/kiln.md").status == 200


def test_a_hook_in_a_public_folder_brings_only_what_belongs_there(filled):
    assert filled.cli("device", "set", "laptop2", "--public-folder", "~/src/kiln-app").returncode == 0
    sent = lambda cwd, **more: filled.http("POST", "/v0/s/_/hook/codex", json.dumps({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "Where are the kiln drawings kept on this laptop?", "cwd": cwd} | more).encode(), token=filled.away).body or {}
    assert "drawings" in json.dumps(sent("/home/alice/src/notes")) and sent("/home/alice/src/kiln-app") == sent("/Users/alice/src/kiln-app/docs") == {}
    assert sent("/home/alice/SRC/Kiln-App") == {}
    linked = lambda *folders: filled.http("POST", "/v0/s/_/hook/codex", json.dumps({"session_id": "s1", "hook_event_name": "UserPromptSubmit", "prompt": "Where are the kiln drawings kept on this laptop?", "cwd": "/home/alice/work"}).encode(), token=filled.away, headers={"Knowr-Folder": list(folders)}).body or {}
    assert "drawings" in json.dumps(linked("/home/alice/work", "/srv/work")) and linked("/home/alice/work", "/home/alice/src/kiln-app") == linked("/home/alice/src/kiln-app", "/srv/kiln") == {}
    assert ask(filled, filled.away, query="kiln drawings", folder="/home/alice/src/kiln-app").body["found"], "asking by hand finds everything"


def test_a_client_can_have_fewer_spaces_than_its_device(two):
    refused = two.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app")
    assert "laptop2 doesn't get the space kiln-app; knowr device set laptop2 --space kiln-app gives it one" in refused.stderr
    assert "narrow-laptop2" not in two.cli("client", "list").stdout
    two.gives("kiln-app", device="laptop2")
    token = two.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app").stdout.strip()
    assert spaces(two, token) == ["kiln-app"] and told(two, "_", token) == "kiln-app"
    assert two.cli("client", "set", "narrow-laptop2", "--space", "device", "--space", "user").stdout == "narrow-laptop2 can ask, tell in everywhere, kiln-app, laptop2.\n"
    assert two.cli("device", "set", "laptop2", "--no-space", "kiln-app").returncode == 0 and spaces(two, token) == ["everywhere", "laptop2"]


def test_the_owners_two_spaces(two):
    listed = two.cli("space", "list").stdout
    assert [line.split("  ")[0] for line in listed.splitlines()[1:]] == ["everywhere", "kiln-app", "laptop2", "me"] and re.search("everywhere +s_[a-z0-9]+ +user +- ", listed)
    assert two.cli("space", "id", "user").stdout.strip() == two.space_id("everywhere") and two.cli("space", "id", "device").stdout.strip() == two.space_id("me")
    devices = two.cli("device", "list").stdout
    assert re.search("  me, everywhere +me, everywhere  ", devices) and re.search("  laptop2, everywhere +laptop2  ", devices)


def test_someone_else_picks_for_their_own_devices(two):
    alex = two.local("POST", "/v0/admin/users", {"name": "alex", "password": "a long password for alex", "spaces": {"kiln-app": "contributor"}})
    assert alex.status == 200, alex.body
    assert two.local("POST", "/v0/admin/users/alex", {"spaces": {"me": "reader"}}).status == 400, "no one else has a role in a device's own"
    key = two.local("POST", "/v0/sign-in", {"name": "alex", "password": "a long password for alex", "kind": "terminal"}).body["key"]
    signed_in = {"Authorization": f"Bearer {key}"}
    token = two.local("POST", "/v0/admin/clients", {"name": "codex"}, headers=signed_in).body["token"]
    assert spaces(two, token) == ["alex"]
    assert two.local("POST", "/v0/admin/devices/alex", {"spaces": {"kiln-app": ["ask", "tell"]}}, headers=signed_in).status == 200
    assert two.local("POST", "/v0/admin/devices/alex", {"spaces": {"everywhere": ["ask"]}}, headers=signed_in).status == 404
    assert two.local("POST", "/v0/admin/devices/laptop2", {"spaces": {"kiln-app": ["ask"]}}, headers=signed_in).status == 404
    assert spaces(two, token) == ["alex", "kiln-app"] and tell(two, "kiln-app", token).status == 200
    assert two.local("POST", "/v0/admin/spaces", {"name": "for-all"}, headers=signed_in).status == 403
    assert two.local("POST", "/v0/admin/spaces", {"name": "alexs", "user": True}, headers=signed_in).status == 200
    assert spaces(two, token) == ["alex", "alexs", "kiln-app"] and "alexs" not in spaces(two, two.here)
