"""Devices: which one each client is on, and what becomes of their clients."""

import json
import stat
from unittest.mock import Mock

import pytest

from knowr import changes, files
from knowr.clients import Clients, generate
from knowr.devices import DeviceError, Devices
from knowr.git import Repo
from knowr.instance import Instance
from knowr.service import ApiError
from knowr.starting import finish_renames, make_devices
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
    return users, clients, devices, lambda name=None: make_devices(instance, users, clients, devices, name)


@pytest.fixture
def setup(kept, tmp_path):
    """A service, without its listeners, and its owner."""
    service = serving(Instance(tmp_path / "data", tmp_path / "cache"))
    return service, service.users.owner()


def test_the_device_that_knowr_runs_on_is_made_once_and_keeps_its_name(kept):
    users, clients, devices, starts = kept
    starts()
    assert [(device.label, device.user, device.here) for device in devices.all()] == [(OWN, users.owner().id, True)]
    starts("desk")
    written = devices._file.path.read_text()
    starts("another-name")
    assert [device.name for device in devices.all()] == ["desk"], "it has a name already"
    assert devices._file.path.read_text() == written and stat.S_IMODE(devices._file.path.stat().st_mode) == 0o600


def test_a_client_on_no_device_can_do_nothing(setup):
    """It's never put on one that it wasn't added for."""
    service, owner = setup
    client, token = service.clients.add("desk-codex", "agent", owner.id, every_space=["ask", "tell"])
    again = serving(service.instance)
    assert again.devices.of(client.id) is None and not again.callers.find(token, False).may("ask", again.devices.here().space)
    with pytest.raises(ApiError, match="isn't on a device; remove it, and add it again"):
        again.change_client(client, owner, {}, ["ask"])


@pytest.mark.parametrize("cut", ["before the clients", "after the clients"])
def test_a_rename_thats_cut_off_is_finished_once(setup, monkeypatch, cut):
    service, owner = setup
    for name in ("codex", "old-codex"):
        service.add_client(name, "agent", owner, {}, ["ask"], "lap")
    device = service.devices.get("lap")
    service.devices.put(service.clients.add("mine", "agent", owner.id, every_space=["ask"])[0].id, device.id)
    names = lambda: sorted(client.name for client in service.clients.all())
    with monkeypatch.context() as patch:
        patch.setattr(*((service.clients, "rename") if cut.startswith("before") else (service.devices, "renamed")), Mock(side_effect=OSError("no space left")))
        with pytest.raises(OSError, match="no space left"):
            service.rename_device(device, "lap-old")
    assert names() == (["lap-codex", "lap-old-codex", "mine"] if cut.startswith("before") else ["lap-old-codex", "lap-old-old-codex", "mine"])
    finish_renames(service.clients, service.devices)
    assert names() == ["lap-old-codex", "lap-old-old-codex", "mine"] and service.devices.get("lap-old").renaming == {}
    service.rename_device(device, "lap-old")
    assert names() == ["lap-old-codex", "lap-old-old-codex", "mine"]
    service.rename_device(device, "lap")
    assert names() == ["lap-codex", "lap-old-codex", "mine"]


def test_every_client_on_a_device_is_named_after_it_first(serve, tmp_path):
    """knowr's own device too, once it has a name, with the clients that belong to no user."""
    token = tmp_path / "token"
    token.write_text(generate())
    knowr = serve(KNOWR_BOOTSTRAP_TOKEN_FILE=str(token)).start()
    names = lambda: sorted(client["name"] for client in knowr.local("GET", "/v0/admin/clients").body["clients"])
    knowr.cli("client", "add", "--agent", "codex")
    knowr.cli("client", "add", "knowr-distill", "--type", "distill", "--every-space")
    assert names() == ["bootstrap", "codex-mcp-client", "knowr-distill"]
    knowr.stop()
    knowr.env["KNOWR_DEVICE"] = "Desk.example"
    knowr.start()
    assert names() == ["desk-bootstrap", "desk-codex-mcp-client", "desk-knowr-distill"]
    for more in (("knowr-vacuum", "--type", "vacuum"), ("knowr-distill", "--type", "distill", "--every-space")):
        assert knowr.cli("client", "add", *more, "--number").returncode == 0
    assert knowr.cli("client", "add", "nightly", "--type", "automation", "--expires", "2999-01-01T00:00:00Z").returncode == 0
    assert names() == ["desk-bootstrap", "desk-codex-mcp-client", "desk-knowr-distill", "desk-knowr-distill-2", "desk-knowr-vacuum", "nightly"]
    assert knowr.cli("device", "rename", "desk", "bench").returncode == 0
    knowr.stop()
    knowr.start()
    assert names() == ["bench-bootstrap", "bench-codex-mcp-client", "bench-knowr-distill", "bench-knowr-distill-2", "bench-knowr-vacuum", "nightly"]


def test_a_long_name_leaves_room_for_a_number(setup):
    service, owner = setup
    made = [service.add_client("c" * 60, "agent", owner, {}, ["ask"], "desk", number=True)[0].name for _ in range(2)]
    assert made == [f"desk-{'c' * 59}", f"desk-{'c' * 54}-2"]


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
    token = served.client("codex", agent="codex", device="desk")
    served.client("codex", agent="codex")
    listed = served.local("GET", "/v0/admin/devices").body["devices"]
    assert [(device["name"], device["user"], device["here"], device["clients"]) for device in listed] == [(OWN, "owner", True, ["codex"]), ("desk", "owner", False, ["desk-codex"])]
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
    assert removed.stdout == "Removed shed and its clients: shed-codex. Their tokens don't work any more. What was sent from it stays.\n"
    assert served.http("POST", "/v0/s/me/ask", {"query": "kiln"}, token=token).status == 401
    assert served.local("POST", "/v0/admin/devices/shed", {"name": "desk"}).status == 404
    text = (served.root / "data" / "devices.yaml").read_text()
    assert files.parse_yaml(text, "devices", "devices.yaml") and "removed:" in text


def test_a_device_goes_after_its_clients(setup, monkeypatch):
    """If it's stopped halfway, their tokens don't work any more, and the device is still there to remove."""
    service, owner = setup
    client, token = service.add_client("codex", "agent", owner, {}, ["ask"], "desk")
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
    for name in ("bricks", "tiles"):
        assert served.cli("space", "create", name).returncode == 0
    added = served.local("POST", "/v0/admin/clients", {"name": "codex", "device": "bench", "spaces": {"bricks": [], "tiles": ["ask"]}, "every_space": ["ask", "tell"]})
    assert added.status == 200 and added.body["client"]["spaces"] == {"tiles": ["ask"], "bricks": []}
    [bench] = [device for device in served.local("GET", "/v0/admin/devices").body["devices"] if device["name"] == "bench"]
    assert (bench["space"], bench["spaces"]) == ("bench", {"tiles": ["ask"]})
    asks = lambda: [served.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=added.body["token"]).status for space in ("bench", "tiles", "bricks")]
    assert asks() == [200, 200, 404]
    assert served.cli("device", "set", "bench", "--space", "bricks").returncode == 0 and asks() == [200, 200, 404]


def test_a_vacuum_with_no_device_named_can_only_send_from_knowrs_own(served):
    token = served.client("vacuum", type="vacuum")
    for method, path, body in (("GET", "/v0/s/me/origins/codex", None), ("POST", "/v0/s/me/batch", {"sources": [{"source": "x\n"}]})):
        refused = served.http(method, path, body, token=token)
        assert refused.status == 409 and "--device NAME" in refused.body["error"]
        assert served.local(method, path, body, headers={"Authorization": f"Bearer {token}"}).status == 200


def test_a_public_folder_is_marked_and_unmarked_from_the_command_line(served):
    served.client("codex", agent="codex", device="shed-2")
    marked = served.cli("device", "set", "shed-2", "--public-folder", "/Users/alice/src/kiln-app", "--public-folder", "~/site")
    assert marked.stdout == "shed-2 can ask, tell in shed-2. Its public folders: ~/src/kiln-app, ~/site.\n", marked.stderr
    assert "~/src/kiln-app, ~/site" in served.cli("device", "list").stdout
    assert served.cli("device", "set", "shed-2", "--no-public-folder", "/home/alice/Site/").stdout == "shed-2 can ask, tell in shed-2. Its public folders: ~/src/kiln-app.\n"
    for args, said in ((["--public-folder", "kiln-app"], "give its whole path"), (["--no-public-folder", "~/site"], "shed-2 has no public folder ~/site"), ([], "say what to change"), (["--allow", "ask", "--public-folder", "~/site"], "--allow goes with --space")):
        refused = served.cli("device", "set", "shed-2", *args)
        assert refused.returncode == 1 and said in refused.stderr, args
    for body in ({"public_folders": [7]}, {"spaces": {"me": "ask"}}, {"spaces": {"me": ["ask", "rules"]}}, {"spaces": ["me"]}, {}):
        assert served.local("POST", "/v0/admin/devices/shed-2", body).status == 400, body
