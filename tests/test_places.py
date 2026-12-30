"""The spaces that each device gets: its own, picking others, and what a request can reach."""

import json
import re

import pytest

from knowr import changes
from knowr.clients import Clients
from knowr.devices import Devices
from knowr.git import Repo
from knowr.instance import RESERVED, Instance, SpaceError, free_name
from knowr.starting import make_devices, make_owner
from knowr.users import Users
from tests.test_activity import soon

BOTH = ("ask", "tell")


@pytest.fixture
def kept(tmp_path):
    """An instance with its owner, its users and devices, and how knowr starts, which returns what each device gets."""
    instance = Instance(tmp_path / "data", tmp_path / "cache")
    instance.init()
    devices = Devices(instance.devices_file)
    users = Users(instance.users_file, owned=devices.owned)
    make_owner(instance, users)

    def starts(name: str | None = "laptop1") -> dict[str, dict]:
        make_devices(instance, users, Clients(instance.clients_file), devices, name)
        names = instance.spaces()
        return {device.label: {names[space]: permissions for space, permissions in device.gets().items()} for device in devices.all()}

    return instance, users, devices, starts


def test_the_first_space_is_the_own_one_of_the_device_that_knowr_runs_on(kept):
    instance, users, devices, starts = kept
    garden = instance.create_space("garden").id
    users.give(users.owner().id, garden, "manager")
    before = instance.spaces()
    assert starts() == {"laptop1": {"me": BOTH}} and instance.spaces() == before, "it gets others when they're given to it"
    assert users.owner().spaces == dict.fromkeys(before, "manager") and devices.kind(garden) == "shared"
    written = instance.devices_file.read_text()
    assert starts() and instance.devices_file.read_text() == written


def test_a_space_that_someone_else_has_a_role_in_stays_shared(kept):
    instance, users, devices, starts = kept
    me = instance.find("me")[0]
    users.add("alex", spaces={me: "reader"})
    assert starts() == {"laptop1": {"laptop1": BOTH}} and devices.kind(me) == "shared"


def test_a_device_whose_space_wasnt_made_gets_it_at_the_next_start(kept):
    instance, users, devices, starts = kept
    starts()
    instance.create_space("laptop2")
    devices.made(users.owner(), "laptop2")
    assert starts()["laptop2"] == {f"{users.owner().name}-laptop2": BOTH}
    assert free_name(["a", "b-a", "b-a-2"], "a", "b-a") == "b-a-3" and free_name([], "device") == "device-2"


def test_a_space_with_a_name_that_means_another_is_renamed(kept):
    instance, _, _, starts = kept
    for word in RESERVED:
        with pytest.raises(SpaceError, match="always means your own"):
            instance.create_space(word)
    space = instance.create_space("garden").id
    (instance.spaces_dir / "garden").rename(instance.spaces_dir / "user")
    starts()
    assert instance.spaces()[space] == "user-2"


# Requests


@pytest.fixture
def two(serve):
    """A knowr with a space of the owner's own and a shared one that no device gets, and an agent here and on laptop2."""
    served = serve().start()
    assert served.cli("space", "create", "everywhere", "--user").returncode == 0
    created = served.cli("space", "create", "kiln-app")
    assert created.stdout.splitlines()[1:] == ["knowr's own device can ask it and tell it. To give it to another: knowr device set DEVICE --space kiln-app"], created.stderr
    [here] = served.local("GET", "/v0/admin/devices").body["devices"]
    assert served.cli("device", "set", here["id"], "--no-space", "kiln-app").returncode == 0
    served.here, served.away = served.client("codex", agent="codex"), served.client("codex", agent="codex", device="laptop2")
    return served


def test_a_shared_space_goes_to_the_devices_named_and_knowrs_own(two):
    made = two.cli("space", "create", "glazes", "--device", "laptop2")
    assert made.stdout.splitlines()[1].startswith("knowr's own device and laptop2 can ask it and tell it."), made.stdout + made.stderr
    assert all("glazes" in spaces(two, token) and tell(two, "glazes", token).status == 200 for token in (two.here, two.away))
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app").returncode == 0 and tell(two, "kiln-app", two.away).status == 200
    assert two.cli("device", "set", "laptop2", "--space", "user").returncode == 0 and tell(two, "user", two.away).status == 403

    refused = two.cli("space", "create", "tiles", "--device", "laptop3")
    assert "there's no device 'laptop3'" in refused.stderr and "tiles" not in two.cli("space", "list").stdout
    crew = two.cli("space", "create", "crew", "--team")
    assert "No device gets it yet" in crew.stdout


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
    assert (told(two, "me", two.away), told(two, "me", two.here)) == ("laptop2", "me"), "me is each device's own"
    for space, token in (("laptop2", two.here), ("kiln-app", two.here), ("nowhere", two.here)):
        for path, body in (("ask", {"query": "kiln"}), ("tell", {"source": "x\n"})):
            hidden = two.http("POST", f"/v0/s/{space}/{path}", body, token=token)
            assert (hidden.status, hidden.body) == (404, {"error": f"there's no space named {space!r}"})
        assert f"\n{space}: " not in two.http("GET", "/v0/instructions?spaces=all", token=token).body["instructions"]


def test_an_agent_distills_only_where_its_device_can_ask_and_tell(two):
    told(two, "user", two.here)
    assert two.cli("client", "set", "laptop2-codex", "--every-space", "--allow", "ask", "--allow", "tell", "--allow", "distill").returncode == 0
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
    [client] = [one for one in two.local("GET", "/v0/admin/clients").body["clients"] if one["name"] == "laptop2-codex"]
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
    set_ = lambda *more: two.cli("client", "set", "laptop2-codex", *more)
    asks = lambda space: two.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=two.away).status
    tells = lambda space: tell(two, space, two.away).status
    distills = lambda space: two.http("POST", f"/v0/s/{space}/distill", {}, token=two.away).status
    can = lambda: {space: (asks(space), tells(space), distills(space)) for space in ("device", "user", "kiln-app")}
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--allow", "ask", "--allow", "tell").returncode == 0
    assert set_("--every-space", "--allow", "ask", "--allow", "tell").stdout == "laptop2-codex can ask, tell in every space.\n"
    assert can() == {"device": (200, 200, 403), "user": (200, 403, 403), "kiln-app": (200, 200, 403)}
    assert set_("--space", "kiln-app", "--allow", "ask").stdout == "laptop2-codex can ask in kiln-app; ask, tell in every other space.\n"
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
    assert two.cli("client", "set", "laptop2-codex", "--space", "user", "--allow", "ask", "--no-every-space").stdout == "laptop2-codex can ask in everywhere.\n"
    assert (asks(), gets("--space", "kiln-app"), asks()) == (404, 0, 404), "it has only the one it was given"
    assert two.cli("client", "set", "laptop2-codex", "--every-space", "--allow", "ask").returncode == 0 and asks() == 200
    assert gets("--no-space", "kiln-app") == 0 and asks() == 404
    assert gets("--space", "kiln-app") == 0 and asks() == 200


def test_what_a_client_gets_in_new_spaces_leaves_the_others(two):
    """A space it can't use stays that way, even one that its device doesn't have by then."""
    asks = lambda space: two.http("POST", f"/v0/s/{space}/ask", {"query": "kiln"}, token=two.away).status
    gets = lambda *more: two.cli("device", "set", "laptop2", *more).returncode
    change = lambda **body: two.local("POST", "/v0/admin/clients/laptop2-codex", body).body["client"]
    assert two.cli("space", "create", "glazes").returncode == gets("--space", "kiln-app", "--space", "glazes") == 0
    assert two.cli("client", "set", "laptop2-codex", "--no-space", "kiln-app").returncode == gets("--no-space", "kiln-app") == 0
    changed, had = change(every_space=["ask", "rules"]), ["ask", "tell", "distill"]
    assert (changed["every_space"], changed["spaces"]) == (["ask", "rules"], {"kiln-app": [], "everywhere": had, "glazes": had, "laptop2": had})
    assert gets("--space", "kiln-app") == 0 and (asks("kiln-app"), asks("glazes")) == (404, 200)
    assert change(every_space=[])["every_space"] == [] and (asks("kiln-app"), asks("glazes"), asks("device")) == (404, 200, 200)
    assert two.cli("space", "create", "tiles").returncode == gets("--space", "tiles") == 0 and asks("tiles") == 404
    assert two.cli("client", "set", "laptop2-codex", "--every-space").stdout == "laptop2-codex can ask, tell in every space.\n"
    assert (asks("kiln-app"), asks("tiles")) == (200, 200)


def test_a_device_adds_only_where_it_can(two):
    assert two.http("POST", "/v0/s/user/ask", {"query": "kiln"}, token=two.away).status == 200 and told(two, "user", two.here) == "everywhere"
    refused = tell(two, "user", two.away)
    assert (refused.status, refused.body["error"]) == (403, "laptop2 can't tell in everywhere; to let it, run knowr device set laptop2 --space everywhere --allow ask --allow tell")
    changed = two.cli("device", "set", "laptop2", "--space", "user", "--space", "kiln-app", "--allow", "tell", "--allow", "ask")
    assert changed.stdout == "laptop2 can ask, tell in laptop2, everywhere, kiln-app.\n"
    assert [told(two, space, two.away) for space in ("user", "kiln-app")] == ["everywhere", "kiln-app"]
    assert two.cli("device", "set", "laptop2", "--space", "kiln-app", "--allow", "ask", "--no-space", "user").stdout == "laptop2 can ask, tell in laptop2; ask in kiln-app.\n"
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
    assert two.local("POST", "/v0/admin/clients", {"name": "codex", "agent": "codex", "device": "tablet", "user": "sam", "spaces": {"kiln-app": ["ask", "tell"]}}).status == 200
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({"kiln-app": ["ask", "tell"]}, {"kiln-app": ["ask", "tell"]}, ["tablet, kiln-app", "tablet, kiln-app"])
    role(**{"kiln-app": "reader"})
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({"kiln-app": ["ask", "tell"]}, {"kiln-app": ["ask"]}, ["tablet, kiln-app", "tablet"])
    role()
    assert (shown()["spaces"], shown()["can_have"], listed()) == ({}, {}, ["tablet", "tablet"])


def test_a_client_with_every_space_of_its_device_says_so(two):
    every = lambda: {client["name"]: client["every_space"] for client in two.local("GET", "/v0/admin/clients").body["clients"]}
    own = lambda: two.http("GET", "/v0/spaces", token=two.away).body["client"]["every_space"]
    had = every()["codex"]
    assert every() == {"codex": had, "laptop2-codex": had} and own() == had
    assert two.cli("client", "set", "laptop2-codex", "--space", "user", "--no-every-space").stdout == "laptop2-codex can ask, tell in everywhere.\n"
    assert every() == {"codex": had, "laptop2-codex": []} and own() == []
    assert two.cli("client", "set", "laptop2-codex", "--every-space").stdout == "laptop2-codex can ask, tell in every space.\n"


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
    assert "laptop2-narrow" not in two.cli("client", "list").stdout
    two.gives("kiln-app", device="laptop2")
    token = two.cli("client", "add", "narrow", "--device", "laptop2", "--space", "kiln-app").stdout.strip()
    assert spaces(two, token) == ["kiln-app"] and told(two, "_", token) == "kiln-app"
    assert two.cli("client", "set", "laptop2-narrow", "--space", "device", "--space", "user").stdout == "laptop2-narrow can ask, tell in everywhere, kiln-app, laptop2.\n"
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
