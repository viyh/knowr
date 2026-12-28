"""Devices: which one each client is on, and what becomes of their clients from before."""

import json
import stat

import pytest

from knowr import changes, files
from knowr.clients import Clients
from knowr.devices import DeviceError, Devices
from knowr.git import Repo
from knowr.instance import Instance
from knowr.moving import place
from knowr.permissions import CLIENT_TYPES
from knowr.users import Users
from tests.conftest import serving

OWN = "knowr's own device"


@pytest.fixture
def kept(tmp_path):
    """The owner, with everyone's clients and devices, and how knowr starts with them."""
    instance = Instance(tmp_path / "data", tmp_path / "cache")
    instance.init()
    clients, devices = Clients(instance.clients_file), Devices(instance.devices_file)
    users = Users(instance.users_file, owned=devices.owned)
    users.add("sam", admin=True, member="local")
    return users, clients, devices, lambda name=None: place(instance, users, clients, devices, name)


@pytest.fixture
def setup(kept, tmp_path):
    """A service, without its listeners, and its owner."""
    service = serving(Instance(tmp_path / "data", tmp_path / "cache"))
    return service, service.users.owner()


def held(clients, devices, **more) -> dict[str, list[str]]:
    """Each device's clients, by its name."""
    names = {client.id: client.name for client in clients.all()}
    return {device.label: [names[client] for client in device.clients] for device in devices.all(**more)}


def before(clients, user, name: str, computer: str | None = None, type: str = "agent") -> None:
    """Adds a client as it was before devices."""
    client, _ = clients.add(name, type, user.id, {"s_mmmmmmmmmmmm": CLIENT_TYPES[type].given}, expires="2999-01-01T00:00:00Z")
    if computer:
        with clients._file.changing() as entries:
            next(entry for entry in entries if entry["id"] == client.id)["computer"] = computer


def test_clients_go_on_the_device_they_were_on_and_the_rest_on_knowrs_own(kept):
    users, clients, devices, starts = kept
    sam, alex = users.owner(), users.add("alex")
    for name, computer in (("codex-desk", "desk"), ("knowr-vacuum", "desk"), ("agy-barn", "barn"), ("old", None)):
        before(clients, sam, name, computer)
    before(clients, sam, "nightly", "desk", "automation")
    before(clients, alex, "codex", "barn")
    before(clients, alex, "copilot")
    starts("desk")
    everything = [(device.name, device.user, device.here) for device in devices.all()]
    assert everything == [("desk", sam.id, True), ("barn", sam.id, False), ("barn", alex.id, False), ("alex", alex.id, False)]
    assert held(clients, devices) == {"desk": ["codex-desk", "knowr-vacuum", "old"], "barn": ["codex"], "alex": ["copilot"]}
    written = devices._file.path.read_text()
    starts("desk")
    assert devices._file.path.read_text() == written and stat.S_IMODE(devices._file.path.stat().st_mode) == 0o600
    before(clients, sam, "newer")
    starts("another-name")
    assert held(clients, devices)["desk"][-1] == "newer", "it has a name already"


@pytest.mark.parametrize(("computers", "expected"), [(["desk", None], {"desk": ["a0", "a1"]}), (["desk", "barn"], {OWN: [], "desk": ["a0"], "barn": ["a1"]}), ([], {OWN: []})])
def test_the_only_computer_from_before_is_knowrs_own_if_nothing_names_it(kept, computers, expected):
    users, clients, devices, starts = kept
    for number, computer in enumerate(computers):
        before(clients, users.owner(), f"a{number}", computer)
    starts()
    assert held(clients, devices) == expected


def on(devices, client: str, user, name: str):
    """Puts a client on a user's device with this name."""
    device = devices.made(user, name)
    devices.put(client, device.id)
    return device


def test_a_device_keeps_its_id_and_its_name_is_its_users_own(kept):
    users, clients, devices, starts = kept
    sam, alex = users.owner(), users.add("alex")
    starts()
    desk, barn, theirs = on(devices, "c_aaaaaaaaaaaa", sam, "desk"), on(devices, "c_bbbbbbbbbbbb", sam, "barn"), on(devices, "c_cccccccccccc", alex, "desk")
    assert on(devices, "c_dddddddddddd", sam, "desk").id == desk.id != theirs.id
    with pytest.raises(DeviceError, match="already a device named 'barn'"):
        devices.rename(desk.id, "barn")
    with pytest.raises(DeviceError, match="lowercase"):
        devices.rename(desk.id, "My Desk")
    assert devices.rename(desk.id, "shed").id == desk.id and devices.of("c_dddddddddddd").name == "shed"
    devices.rename(barn.id, "desk")
    with pytest.raises(DeviceError, match="use its ID"):
        devices.get("desk")
    assert devices.get("desk", alex.id) == devices.get(theirs.id) and devices.get(theirs.id).id == theirs.id


def test_a_removed_device_keeps_its_name_and_frees_it(kept):
    users, clients, devices, starts = kept
    starts()
    first = on(devices, "c_aaaaaaaaaaaa", users.owner(), "desk")
    devices.remove(first.id)
    assert devices.of("c_aaaaaaaaaaaa") is None and [device.name for device in devices.all(removed=True) if device.removed] == ["desk"]
    assert on(devices, "c_bbbbbbbbbbbb", users.owner(), "desk").id != first.id
    with pytest.raises(DeviceError, match="knowr runs on this device"):
        devices.remove(devices.all()[0].id)


def test_a_user_who_leaves_takes_their_devices_and_knowrs_own_stays(kept):
    users, clients, devices, starts = kept
    alex = users.add("alex", admin=True)
    starts()
    [own] = devices.all()
    desk = on(devices, "c_aaaaaaaaaaaa", users.owner(), "desk")
    devices.set_up(desk.id, "s_aaaaaaaaaaaa")
    devices.give_user(users.owner().id, "s_bbbbbbbbbbbb")
    assert devices.owned() == {own.space: own.user, "s_aaaaaaaaaaaa": own.user, "s_bbbbbbbbbbbb": own.user}
    devices.leave(users.owner().id, alex.id)
    assert [(device.id, device.user, device.space) for device in devices.all()] == [(own.id, alex.id, own.space)]
    assert devices.owned() == {own.space: alex.id}, "the others are no one's"


def test_public_folders_are_kept_by_their_place_under_home(kept):
    users, clients, devices, starts = kept
    starts()
    [own] = devices.all()
    folders = ["/Users/alice/src/kiln-app/", "~/src/kiln-app", "/srv/site/docs", "/srv/site"]
    marked = devices.publish(own.id, folders)
    assert marked.public_folders == devices.get(own.id).public_folders == ("~/src/kiln-app", "/srv/site/docs", "/srv/site")
    for folder, public in (("/Users/alice/src/kiln-app", "~/src/kiln-app"), ("/home/alice/src/kiln-app/docs", "~/src/kiln-app"), ("/srv/site/docs/pages", "/srv/site"), ("/Users/alice/src/kiln-app-notes", None), ("/Users/alice/src", None), ("/srv", None)):
        assert marked.public(folder) == public, folder
    for folder in ("/Users/alice/SRC/Kiln-App/docs", "/users/Alice/src/kiln-app"):
        assert marked.public(folder) == "~/src/kiln-app", "capitals don't tell folders apart everywhere"
    assert devices.publish(own.id, [*folders, "~/src/Kiln-App", "~/src/caf\u00e9"]).public_folders == (*marked.public_folders, "~/src/caf\u00e9")
    assert devices.get(own.id).public("/home/alice/src/cafe\u0301") == "~/src/caf\u00e9"
    for folder in ("src/kiln-app", "", "/", "~", "/Users/alice", "~/src/../notes", "~bob/src", "~/src\nkiln"):
        with pytest.raises(DeviceError, match="isn't a folder knowr can use"):
            devices.publish(own.id, [folder])
    assert devices.publish(own.id, ["/srv/site"]).public_folders == ("/srv/site",) and devices.publish(own.id, []).public_folders == ()


def test_devices_over_the_api(served):
    token = served.client("codex-desk", agent="codex", device="desk")
    served.client("codex", agent="codex")
    listed = served.local("GET", "/v0/admin/devices").body["devices"]
    assert [(device["name"], device["user"], device["here"], device["clients"]) for device in listed] == [(OWN, "owner", True, ["codex"]), ("desk", "owner", False, ["codex-desk"])]
    refused = served.local("POST", "/v0/admin/clients", {"name": "nightly", "type": "automation", "device": "desk", "expires": "2999-01-01T00:00:00Z"})
    assert refused.status == 400 and "isn't on a device" in refused.body["error"]
    odd = served.local("POST", "/v0/admin/clients", {"name": "odd", "device": "My Desk"})
    assert odd.status == 400 and "odd" not in {client["name"] for client in served.local("GET", "/v0/admin/clients").body["clients"]}

    def envelope(answer, space: str = "me") -> dict:
        found = Repo(served.root / "data" / "spaces" / space).show(changes.QUEUED_PREFIX + answer.body["change"], changes.envelope_path(answer.body["source"]))
        return json.loads(found)

    assert envelope(served.http("POST", "/v0/s/_/tell", {"source": "The kiln runs at 1220 C.\n"}, token=token), "desk")["device_id"] == listed[1]["id"]
    assert "device_id" not in envelope(served.local("POST", "/v0/s/me/tell", {"source": "Glaze dries overnight.\n"})), "a person told it"

    assert served.cli("device", "rename", "desk", "shed").stdout == "desk is now named shed.\n"
    assert "shed" in served.cli("device", "list").stdout and served.cli("client", "list").stdout.count("  shed  ") == 1
    removed = served.cli("device", "remove", "shed")
    assert removed.stdout == "Removed shed and its clients: codex-desk. Their tokens don't work any more. What was sent from it stays.\n"
    assert served.http("POST", "/v0/s/me/ask", {"query": "kiln"}, token=token).status == 401
    assert served.local("POST", "/v0/admin/devices/shed", {"name": "desk"}).status == 404
    text = (served.root / "data" / "devices.yaml").read_text()
    assert files.parse_yaml(text, "devices", "devices.yaml") and "removed:" in text


def test_a_device_goes_after_its_clients(setup, monkeypatch):
    """If it's stopped halfway, their tokens don't work any more, and the device is still there to remove."""
    service, owner = setup
    client, token = service.add_client("codex-desk", "agent", owner, {}, ["ask"], "desk")
    desk, here = service.devices.of(client.id), service.devices.here()
    own, _ = service.add_client("codex", "agent", owner, {}, ["ask"])

    def stopped(*ids):
        raise OSError("stopped")

    monkeypatch.setattr(service.devices, "remove", stopped)
    with pytest.raises(OSError, match="stopped"):
        service.remove_device(desk)
    monkeypatch.undo()
    assert service.clients.verify(token) is None and service.devices.get("desk").clients == ()
    assert service.remove_device(service.devices.get("desk")) == [] and service.devices.find(owner, "desk") is None
    with pytest.raises(DeviceError, match="knowr runs on this device"):
        service.remove_device(service.devices.here())
    assert service.devices.here().clients == (own.id,) and service.devices.here().id == here.id and service.clients.get(own.id)


def test_a_new_device_gets_only_the_spaces_its_client_can_use(served):
    for name in ("kiln-app", "glazes"):
        assert served.cli("space", "create", name).returncode == 0
    added = served.local("POST", "/v0/admin/clients", {"name": "codex-desk", "device": "desk", "spaces": {"kiln-app": [], "glazes": ["ask"]}, "every_space": ["ask", "tell"]})
    assert added.status == 200 and added.body["client"]["spaces"] == {"glazes": ["ask"], "kiln-app": []}
    [desk] = [device for device in served.local("GET", "/v0/admin/devices").body["devices"] if device["name"] == "desk"]
    assert (desk["space"], desk["spaces"]) == ("desk", {"glazes": ["ask"]})
    asks = lambda: [served.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=added.body["token"]).status for space in ("desk", "glazes", "kiln-app")]
    assert asks() == [200, 200, 404]
    assert served.cli("device", "set", "desk", "--space", "kiln-app").returncode == 0 and asks() == [200, 200, 404]


def test_a_vacuum_with_no_device_named_can_only_send_from_knowrs_own(served):
    token = served.client("vacuum", type="vacuum")
    for method, path, body in (("GET", "/v0/s/me/origins/codex", None), ("POST", "/v0/s/me/batch", {"sources": [{"source": "x\n"}]})):
        refused = served.http(method, path, body, token=token)
        assert refused.status == 409 and "--device NAME" in refused.body["error"]
        assert served.local(method, path, body, headers={"Authorization": f"Bearer {token}"}).status == 200


def test_a_public_folder_is_marked_and_unmarked_from_the_command_line(served):
    served.client("codex-shed", agent="codex", device="shed-2")
    marked = served.cli("device", "set", "shed-2", "--public-folder", "/Users/alice/src/kiln-app", "--public-folder", "~/site")
    assert marked.stdout == "shed-2 can ask, tell in shed-2. Its public folders: ~/src/kiln-app, ~/site.\n", marked.stderr
    assert "~/src/kiln-app, ~/site" in served.cli("device", "list").stdout
    assert served.cli("device", "set", "shed-2", "--no-public-folder", "/home/alice/Site/").stdout == "shed-2 can ask, tell in shed-2. Its public folders: ~/src/kiln-app.\n"
    for args, said in ((["--public-folder", "kiln-app"], "give its whole path"), (["--no-public-folder", "~/site"], "shed-2 has no public folder ~/site"), ([], "say what to change"), (["--allow", "ask", "--public-folder", "~/site"], "--allow goes with --space")):
        refused = served.cli("device", "set", "shed-2", *args)
        assert refused.returncode == 1 and said in refused.stderr, args
    for body in ({"public_folders": [7]}, {"spaces": {"me": "ask"}}, {"spaces": {"me": ["ask", "rules"]}}, {"spaces": ["me"]}, {}):
        assert served.local("POST", "/v0/admin/devices/shed-2", body).status == 400, body
