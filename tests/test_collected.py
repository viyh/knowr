"""What happens when files leave the vacuum's list: their claims go, unless something else backs them, and come back
when the files do."""

from datetime import datetime, timedelta

import pytest

from knowr import close, distill, intake, review, settings, vacuum, waiting
from knowr.pages import parse_page
from tests.test_operations import skip_rest
from tests.conftest import serving

ORCHARD = "~/Code/orchard"
PRESS = "~/Code/press"
POLICY = "pages/policy/orchard.md"
HOSTS = "pages/reference/hosts.md"
OWN = "pages/reference/orchard.md"
GENERAL = "pages/policy/general.md"
GLOVES = "Every orchard helper wears purple gloves."
PORT = "The orchard API listens on port 8443."


def origin(path: str, preset: str = "projects", label: str = "project-instructions", project: str | None = None) -> dict:
    return {"preset": preset, "label": label, "path": path, "project": project}


@pytest.fixture
def service(instance):
    made = serving(instance)
    listing(made, [ORCHARD, PRESS])
    yield made
    made.close()


def listing(service, projects: list[str], **more) -> int:
    """Saves the vacuum's list with these projects, as the web UI does, and returns how many claims went. It has to be
    confirmed first when any do, with how many."""
    service.check_collected()
    folders = [{"name": "projects", "preset": "projects", "projects": projects, **more}] if projects else []
    version, warned = settings.show_vacuum(service.instance, service.vacuum_space)["version"], []
    for confirmed in (False, True):
        try:
            settings.save_vacuum(service.instance, {"folders": folders}, version, service.vacuum_space, service.losing, confirmed)
            break
        except settings.SettingsError as error:
            assert not confirmed and error.status == 409 and error.confirm
            warned = error.confirm
    removed = service.check_collected()
    assert sum(int(line.split()[0]) for line in warned) == removed
    return removed


def shared(service, name: str, *permissions: str):
    """A new space that knowr's own device has these permissions in, ask and tell if none are named."""
    space, here = service.instance.create_space(name, f"About the {name}."), service.devices.here()
    service.users.give(here.user, space.id, "manager")
    service.devices.give(here.id, {space.id: permissions or ("ask", "tell")})
    return space


def sent(service, text: str, path: str, device: str | None = None) -> dict:
    """A file the vacuum sends: its result, and the change it's in. device has the ID of the one it's on, unless knowr runs there."""
    project = next((folder for folder in (ORCHARD, PRESS) if path.startswith(folder)), None)
    [result] = service.batch(service.instance.space("me"), [intake.Item(text, "text/markdown", None, origin(path, project=project))], "test", None, device)["results"]
    return result


def distilled(service, change: str, *operations: dict) -> dict:
    space = service.instance.space("me")
    sheet = distill.worksheet(service.index(space), service.worksheets, change)
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Orchard", "operations": list(operations), "skipped": []}
    result = distill.submit(space, service.index(space), service.worksheets, sheet.id, skip_rest(sheet, payload))
    assert result["status"] in ("applied", "waiting"), result.get("problems")
    return result


def section(path: str) -> str:
    return "Shed" if path == HOSTS else "Rules"


def page(path: str) -> dict:
    return {"op": "create_page", "page": path, "kind": path.split("/")[1], "title": "Orchard", "sections": [section(path)], "keywords": None}


def claim(path: str, text: str, line: int = 1) -> dict:
    return {"op": "add_claim", "page": path, "section": section(path), "text": text, "sources": [{"source": "s1", "from": line, "to": line}], "valid_from": None, "valid_until": None}


def rules(service, setting: bool) -> None:
    path = service.instance.space("me").root / ".knowr" / "approvals.yaml"
    path.write_text(path.read_text().replace(f"project_rules: {str(not setting).lower()}", f"project_rules: {str(setting).lower()}"))


def told(service, path: str = f"{ORCHARD}/AGENTS.md", where: str = HOSTS, text: str = GLOVES) -> str:
    """Has a project's file make a page with one claim, and returns the claim."""
    change = sent(service, text + "\n", path)["receipt"]["change"]
    return distilled(service, change, page(where), claim(where, text))["added"][0]


def claims(service, path: str) -> list[str]:
    file = service.instance.space("me").root / path
    return [item.id for item in parse_page(file.read_text(), path).claims] if file.is_file() else []


def asked(service, query: str) -> str:
    return service.ask(service.index(service.instance.space("me")), query, None, False, None).text.split("\n", 1)[1]


def last(service) -> dict:
    return review.applied_changes(service.instance.space("me").repo)[-1]


def test_a_project_taken_off_the_list_takes_its_claims_and_empty_pages_with_it(service):
    told(service)
    kept = told(service, f"{PRESS}/AGENTS.md", "pages/reference/press.md", PORT)
    assert "purple gloves" in asked(service, "purple gloves")
    assert listing(service, [PRESS]) == 1
    assert claims(service, HOSTS) == [] and not (service.instance.space("me").root / HOSTS).exists()
    assert claims(service, "pages/reference/press.md") == [kept]
    assert "purple gloves" not in asked(service, "purple gloves")
    assert last(service)["summary"] == "Removed 1 claim from files no longer collected" and last(service)["decision"] == "auto"
    assert listing(service, [PRESS]) == 0


def test_undoing_it_brings_the_claims_and_their_page_back(service):
    space = service.instance.space("me")
    made = told(service)
    before = (space.root / HOSTS).read_text()
    listing(service, [PRESS])
    review.undo(space, last(service)["change"], "alice", "Still want it")
    assert claims(service, HOSTS) == [made] and (space.root / HOSTS).read_text() == before


def test_a_claim_something_else_backs_stays(service):
    made = told(service)
    space = service.instance.space("me")
    receipt = intake.tell(space, "Helpers wear purple gloves, says the foreman.\n", channel="mcp")
    distilled(service, receipt["change"], {"op": "add_source", "claim": made, "sources": [{"source": "s1", "from": 1, "to": 1}]})
    assert listing(service, []) == 0
    assert claims(service, HOSTS) == [made]


def test_a_claim_two_projects_back_goes_with_the_second(service):
    made = told(service)
    change = sent(service, "Purple gloves for every helper.\n", f"{PRESS}/AGENTS.md")["receipt"]["change"]
    distilled(service, change, {"op": "add_source", "claim": made, "sources": [{"source": "s1", "from": 1, "to": 1}]})
    assert listing(service, [PRESS]) == 0 and claims(service, HOSTS) == [made]
    assert listing(service, []) == 1 and claims(service, HOSTS) == []


def test_the_rest_of_a_page_stays(service):
    path = f"{ORCHARD}/AGENTS.md"
    change = sent(service, f"{GLOVES}\n{PORT}\n", path)["receipt"]["change"]
    distilled(service, change, page(HOSTS), claim(HOSTS, GLOVES), claim(HOSTS, PORT, 2))
    space = service.instance.space("me")
    file = space.root / HOSTS
    file.write_text(file.read_text().replace("## Shed", "Written by hand.\n\n## Shed"))
    space.repo.run("commit", "--quiet", "-am", "a direct edit")
    assert listing(service, [PRESS]) == 2
    left = file.read_text()
    assert "Written by hand." in left and "Shed" not in left and "[^k" not in left


def test_an_exclude_counts_and_a_deleted_file_doesnt(service):
    made = told(service, f"{ORCHARD}/tools/AGENTS.md")
    space = service.instance.space("me")
    record = {**origin(f"{ORCHARD}/tools/AGENTS.md"), "deleted": True}
    service.batch(space, [intake.Item("No longer in its folder.\n", "text/plain", None, record)], "test", None)
    assert claims(service, HOSTS) == [made]
    assert listing(service, [ORCHARD, PRESS], exclude=["tools/**"]) == 1
    assert claims(service, HOSTS) == []


def test_a_space_can_keep_the_claims(service):
    made = told(service)
    path = service.instance.space("me").root / ".knowr" / "config.yaml"
    path.write_text(path.read_text().replace("uncollected: remove", "uncollected: keep"))
    assert listing(service, [PRESS]) == 0
    assert claims(service, HOSTS) == [made]
    assert service.origins(service.instance.space("me"), "projects")[f"{ORCHARD}/AGENTS.md"]["deleted"]


def test_a_version_still_waiting_goes_too(service):
    change = sent(service, GLOVES + "\n", f"{ORCHARD}/AGENTS.md")["receipt"]["change"]
    listing(service, [PRESS])
    assert change not in [item["change"] for item in review.summary(service.instance.space("me").repo)]


def test_a_file_that_comes_back_unchanged_is_distilled_again(service):
    told(service)
    assert sent(service, GLOVES + "\n", f"{ORCHARD}/AGENTS.md")["status"] == "duplicate"
    listing(service, [PRESS])
    listing(service, [ORCHARD, PRESS])
    again = sent(service, GLOVES + "\n", f"{ORCHARD}/AGENTS.md")
    assert again["status"] == "stored" and "purple gloves" in asked(service, "purple gloves")


def test_a_list_changed_by_hand_counts_and_one_that_cant_be_used_changes_nothing(service):
    made = told(service)
    path = service.instance.root / "vacuum.yaml"
    text = path.read_text()
    path.write_text("version: 0\nfolders:\n  - {name: projects, preset: projects}\n")
    assert service.check_collected() == 0 and claims(service, HOSTS) == [made]
    path.write_text(text.replace(ORCHARD, "~/Code/pear"))
    assert service.check_collected() == 1 and claims(service, HOSTS) == []


def test_another_devices_files_arent_on_this_ones_list(service):
    laptop = "d_4tq9m2x7h3wd"
    told(service)
    port = distilled(service, sent(service, PORT + "\n", f"{ORCHARD}/AGENTS.md", laptop)["receipt"]["change"], claim(HOSTS, PORT))["added"][0]
    assert listing(service, [PRESS]) == 1
    assert claims(service, HOSTS) == [port]
    assert not service.origins(service.instance.space("me"), "projects", device=laptop)[f"{ORCHARD}/AGENTS.md"]["deleted"]


def test_choosing_another_space_for_the_vacuum_moves_what_it_collected(service):
    space, barn = service.instance.space("me"), shared(service, "barn")
    told(service)
    assert claims(service, HOSTS)

    def save(confirmed: bool = False, **wanted) -> int:
        version = settings.show_vacuum(service.instance, service.vacuum_space)["version"]
        settings.save_vacuum(service.instance, wanted, version, service.vacuum_space, service.losing, confirmed)
        return service.check_collected()

    assert save(space="me") == 0 and claims(service, HOSTS), "it's the same space, by its name"
    with pytest.raises(settings.SettingsError) as refused:
        save(space="barn")
    assert refused.value.confirm == ["1 claim in me will be removed, since the files it came from won't go there anymore. You can undo that in Recent."]
    assert service.check_collected() == 0 and claims(service, HOSTS), "nothing changed"
    assert save(True, space="barn") == 1 and claims(service, HOSTS) == []
    [row] = service.origins(space, "projects").values()
    assert row["deleted"] and service.origins(barn, "projects") == {}
    [again] = service.batch(barn, [intake.Item(GLOVES + "\n", "text/markdown", None, origin(f"{ORCHARD}/AGENTS.md", project=ORCHARD))], "test", None)["results"]
    assert again["status"] == "stored"
    assert save(True, folders=[]) == 0
    assert all(row["deleted"] for row in service.origins(barn, "projects").values()), "and leaves with its folder"


def test_a_list_that_names_a_space_that_isnt_there_removes_nothing(service):
    told(service)
    path = service.instance.root / "vacuum.yaml"
    before = path.read_text()
    folder = f"  - {{name: projects, preset: projects, projects: [{ORCHARD}, {PRESS}]"
    for text in (f"version: 0\nfolders:\n{folder}, spaces: {{brn: ['**']}}}}\n", f"version: 0\nspace: brn\nfolders:\n{folder}}}\n"):
        path.write_text(text)
        assert service.check_collected() == 0 and claims(service, HOSTS)
    path.write_text(before)
    assert service.check_collected() == 0 and claims(service, HOSTS)
    assert listing(service, [PRESS]) == 1, "it still knows what the list had"


def test_a_list_that_names_a_space_the_device_cant_tell_removes_nothing(service):
    told(service)
    barn = shared(service, "barn", "ask")
    path = service.instance.root / "vacuum.yaml"
    path.write_text(f"version: 0\nspace: barn\nfolders:\n  - {{name: projects, preset: projects, projects: [{ORCHARD}, {PRESS}]}}\n")
    assert service.check_collected() == 0 and claims(service, HOSTS)
    service.devices.give(service.devices.here().id, {barn.id: ("ask", "tell")})
    assert service.check_collected() == 1 and claims(service, HOSTS) == [], "it moves once the device can"


def test_a_file_given_another_space_takes_its_claims_with_it(service):
    shared(service, "kiln-app")
    told(service)
    [stays] = distilled(service, sent(service, PORT + "\n", f"{PRESS}/AGENTS.md")["receipt"]["change"], claim(HOSTS, PORT))["added"]
    kiln = service.instance.space("kiln-app").id
    assert listing(service, [ORCHARD, PRESS], spaces={"kiln-app": ["CLAUDE.md"]}) == 0
    assert f"{kiln}:" in (service.instance.root / "vacuum.yaml").read_text()
    path = service.instance.root / "vacuum.yaml"
    text = path.read_text()
    path.write_text(text + f"  - {{name: orchard, preset: projects, projects: [{ORCHARD}], spaces: {{kiln-app: [AGENTS.md]}}}}\n")
    assert service.check_collected() == 0, "the first folder that reads a file decides"
    path.write_text(f"version: 0\nfolders:\n  - {{name: orchard, preset: projects, projects: [{ORCHARD}], spaces: {{kiln-app: [AGENTS.md]}}}}\n  - {{name: press, preset: projects, projects: [{PRESS}]}}\n")
    assert service.check_collected() == 1 and claims(service, HOSTS) == [stays]
    for spaces in ("spaces: {me: ['**']}", "exclude: [none.md]"):
        path.write_text(f"version: 0\nfolders:\n  - {{name: press, preset: projects, projects: [{PRESS}], {spaces}}}\n")
        assert service.check_collected() == 0 and claims(service, HOSTS) == [stays], "it's the same space"


def test_a_space_named_in_two_ways_gets_one_change(service):
    kiln = shared(service, "kiln-app")
    ways = (f", spaces: {{kiln-app: [CLAUDE.md], {kiln.id}: [AGENTS.md]}}", "")
    before, now = (vacuum.parse_folders(f"version: 0\nfolders:\n  - {{name: orchard, preset: projects, projects: [{ORCHARD}]{spaces}}}\n") for spaces in ways)
    for name in ("AGENTS.md", "CLAUDE.md"):
        service.batch(kiln, [intake.Item(f"The {name} hangs by the door.\n", "text/markdown", None, origin(f"{ORCHARD}/{name}", "projects", "project-instructions", ORCHARD))], "test", None)
    [(space, left)] = service.leaving(before, now)
    assert space.id == kiln.id and sorted(row["path"] for row in left) == [f"{ORCHARD}/AGENTS.md", f"{ORCHARD}/CLAUDE.md"]


def test_what_no_list_named_is_left_alone(service):
    change = sent(service, GLOVES + "\n", "~/Code/elsewhere/AGENTS.md")["receipt"]["change"]
    [made] = distilled(service, change, page(HOSTS), claim(HOSTS, GLOVES))["added"]
    assert listing(service, []) == 0 and claims(service, HOSTS) == [made]


# Rules from a project's own files


def gathered(service) -> dict:
    """A defrag that merges a project's rule into a general one, which every project gets."""
    space = service.instance.space("me")
    change = sent(service, GLOVES + "\n", f"{ORCHARD}/AGENTS.md")["receipt"]["change"]
    [made] = distilled(service, change, page(OWN), claim(OWN, GLOVES))["added"]
    own = intake.Item("Every helper wears gloves.\n", "text/markdown", None, origin("~/.claude/CLAUDE.md", "claude-code", "user-instructions"))
    [result] = service.batch(space, [own], "test", None)["results"]
    [general] = distilled(service, result["receipt"]["change"], page(GENERAL), claim(GENERAL, "Every helper wears gloves."))["added"]
    group = close.Group("similar", (general, made))
    receipt = intake.tell(space, group.text(), channel="defrag")
    sheet = distill.worksheet(service.index(space), service.worksheets, receipt["change"])
    merge = {"op": "merge_claims", "claims": [general, made], "text": GLOVES}
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Gather", "operations": [merge]}
    return distill.submit(space, service.index(space), service.worksheets, sheet.id, payload)


def test_a_projects_rules_wait_for_a_person_however_long_that_is(service):
    space = service.instance.space("me")
    result = gathered(service)
    change = result["change"]
    assert result["status"] == "waiting", result
    assert result["approvals"].startswith(f"waiting (changes a policy page from a project's own files: {GENERAL}")
    [item] = review.summary(space.repo)
    assert waiting.held(space, item)
    assert waiting.expire(space, datetime.now().astimezone() + timedelta(days=400)) == []
    review.approve(space, change, "alice")
    assert len(claims(service, GENERAL)) == 1


def test_a_space_can_apply_a_projects_rules_on_its_own(service):
    rules(service, False)
    result = gathered(service)
    assert result["status"] == "applied" and "from a project's own files" in result["approvals"]


def test_turning_the_setting_off_lets_a_waiting_change_go(service):
    gathered(service)
    assert [item["status"] for item in waiting.recheck(service.instance.space("me"))] == ["waiting"]
    rules(service, False)
    assert [item["status"] for item in waiting.recheck(service.instance.space("me"))] == ["applied"]


def test_other_pages_and_your_own_files_dont_wait(service):
    told(service)
    space = service.instance.space("me")
    own = intake.Item(PORT + "\n", "text/markdown", None, origin("~/.claude/CLAUDE.md", "claude-code", "user-instructions"))
    [result] = service.batch(space, [own], "test", None)["results"]
    assert distilled(service, result["receipt"]["change"], page(POLICY), claim(POLICY, PORT))["status"] == "applied"


def test_a_projects_rules_go_on_its_own_page_and_never_on_another_projects(service):
    space = service.instance.space("me")
    change = sent(service, GLOVES + "\n", f"{ORCHARD}/AGENTS.md")["receipt"]["change"]
    assert distilled(service, change, page("pages/reference/orchard.md"), claim("pages/reference/orchard.md", GLOVES))["status"] == "applied"
    change = sent(service, "Sharpen the shears weekly.\n", f"{ORCHARD}/docs/AGENTS.md")["receipt"]["change"]
    result = distilled(service, change, page("pages/reference/press.md"), claim("pages/reference/press.md", "Sharpen the shears weekly."))
    assert result["approvals"].startswith("applied (put a rule from ~/Code/orchard on its own page, pages/reference/orchard.md; ")
    assert len(claims(service, OWN)) == 2 and not (space.root / "pages/reference/press.md").exists()
