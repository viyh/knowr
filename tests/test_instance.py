"""The data folder: first start, spaces, and how pages are found."""

import os
import shutil
import stat
import time

import pytest

from knowr import instance as instance_module
from knowr.files import FileError
from knowr.git import Repo
from knowr.instance import SPACE_FILE, SPACE_ID, Instance, SpaceError, SpaceTaken, create_space, identity, adopt_timezone, current_timezone, duplicate_claims, use_timezone
from knowr.pages import parse_page


@pytest.fixture
def instance(tmp_path):
    instance = Instance(tmp_path / "data")
    instance.init()
    return instance


def test_first_start_creates_the_space(tmp_path):
    instance = Instance(tmp_path / "data")
    assert instance.init() == ["space me", "config.yaml"]
    space = instance.space("me")
    assert space.config["description"].startswith("Personal knowledge")
    assert space.config["tell"]["vacuum_action"] == "rules"
    assert space.approvals["rules"][0] == {"kind": "status", "stale_after": "30d"}
    assert instance.space_names() == ["me"]


def test_the_space_starts_with_one_commit_by_knowr(instance):
    repo = instance.space("me").repo
    log = repo.run("log", "--format=%an <%ae>|%cn <%ce>|%s").strip()
    assert log == "knowr <knowr@localhost>|knowr <knowr@localhost>|knowr: create space me"
    assert repo.run("branch", "--show-current").strip() == "main"
    assert repo.run("ls-files").split() == [".knowr/approvals.yaml", ".knowr/config.yaml", ".knowr/space.yaml"]
    assert repo.run("status", "--porcelain") == ""


def test_first_start_is_idempotent_and_never_overwrites(instance):
    space = instance.space("me")
    config = space.root / ".knowr" / "config.yaml"
    config.write_text(config.read_text().replace("default_budget: 2000", "default_budget: 3000"))
    instance.clients_file.write_text("version: 0\nclients: []\n# edited\n")
    instance.config_file.write_text("version: 0\n# edited\n")
    head = space.repo.head()
    assert instance.init() == []
    assert "default_budget: 3000" in config.read_text()
    assert instance.clients_file.read_text().endswith("# edited\n")
    assert instance.config_file.read_text() == "version: 0\n# edited\n"
    assert space.repo.head() == head


def test_first_start_prints_nothing(tmp_path, capfd):
    Instance(tmp_path).init()
    assert capfd.readouterr() == ("", "")


def test_git_ignores_the_users_own_config(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / ".gitconfig").write_text("[user]\n\tname = Someone Else\n[commit]\n\tgpgSign = true\n")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("GIT_AUTHOR_NAME", "Someone Else")
    instance = Instance(tmp_path / "data")
    instance.init()
    assert instance.space("me").repo.run("log", "--format=%an").strip() == "knowr"


def test_a_leftover_staging_folder_is_replaced(tmp_path):
    staging = tmp_path / "spaces" / ".me.creating"
    staging.mkdir(parents=True)
    (staging / "junk").write_text("left from a crash")
    Instance(tmp_path).init()
    assert not staging.exists()
    assert not (tmp_path / "spaces" / "me" / "junk").exists()


@pytest.mark.parametrize("name", ["Me", "-me", "m" * 33, "../me", ".me", "me/pages", ""])
def test_space_names_are_checked(instance, name):
    with pytest.raises(SpaceError, match="isn't a space name"):
        instance.space(name)


def test_missing_and_linked_spaces_are_refused(instance):
    with pytest.raises(SpaceError, match="there's no space named 'work'"):
        instance.space("work")
    (instance.spaces_dir / "linked").symlink_to(instance.spaces_dir / "me")
    with pytest.raises(SpaceError, match="there's no space named 'linked'"):
        instance.space("linked")
    assert instance.space_names() == ["me"]


def without_id(instance, name):
    """A space as it was before spaces had IDs."""
    root = instance.spaces_dir / name
    create_space(root)
    Repo(root).run("rm", "--quiet", "--", SPACE_FILE)
    Repo(root).run("commit", "--quiet", "--amend", "--message", f"knowr: create space {name}")
    return root


def test_a_space_is_found_by_its_name_or_its_id_which_outlives_a_rename(instance):
    me = instance.space("me")
    assert SPACE_ID.fullmatch(me.id) and instance.spaces() == {me.id: "me"} and instance.space(me.id).root == me.root
    work = instance.create_space("work")
    assert instance.spaces() == {me.id: "me", work.id: "work"} and work.id != me.id
    with work.repo.write_lock():
        renamed = instance.rename_space(work, "boats")
    assert (renamed.id, renamed.name, renamed.root) == (work.id, "boats", instance.spaces_dir / "boats") and instance.space(work.id).name == "boats"
    with pytest.raises(SpaceError, match="there's no space named 'work'"):
        instance.space("work")
    assert renamed.repo.run("status", "--porcelain") == "" and instance.init() == [] and instance.identify() == []
    for taken, error in (("me", SpaceTaken), ("Boats", SpaceError)):
        with pytest.raises(error):
            instance.rename_space(renamed, taken)
    assert instance.create_space("work").id not in (me.id, work.id)
    with pytest.raises(SpaceError, match="there's no space named 's_aaaaaaaaaaaa'"):
        instance.space("s_aaaaaaaaaaaa")


def test_a_renamed_first_space_doesnt_come_back(instance):
    instance.rename_space(instance.space("me"), "notes")
    assert instance.init() == [] and instance.space_names() == ["notes"]


def test_a_space_from_before_ids_gets_one_in_a_commit_of_its_own(instance):
    root = without_id(instance, "work")
    (root / "pages").mkdir()
    (root / "pages" / "draft.md").write_text("# Draft\n")
    assert instance.space_names() == ["me"] and "spaces/work has no ID yet" in instance.space_problems()[0]
    assert instance.identify() == ["work"] and instance.identify() == []
    space = instance.space("work")
    assert identity(root)["logged_as"] == "work" and "logged_as" not in identity(instance.space("me").root)
    assert space.repo.run("log", "--format=%s").splitlines() == ["knowr: give space work an ID", "knowr: create space work"]
    assert space.repo.run("show", "--format=", "--name-only", "HEAD").split() == [SPACE_FILE]
    assert space.repo.run("status", "--porcelain").split() == ["??", "pages/"] and instance.space_problems() == []
    assert instance.logged_as() == {"work": space.id}
    instance.rename_space(space, "pottery")
    later = without_id(instance, "work")
    assert instance.identify() == ["work"]
    (later / SPACE_FILE).write_text((later / SPACE_FILE).read_text().replace("created: '20", "created: '21"))
    assert identity(later)["logged_as"] == "work" and instance.logged_as() == {"work": space.id}


def test_an_id_that_cant_be_committed_yet_is_used_and_committed_later(instance):
    repo = Repo(without_id(instance, "work"))
    repo.run("checkout", "--quiet", "-b", "aside")
    assert instance.identify() == ["work"]
    given = instance.space("work").id
    repo.run("checkout", "--quiet", "main")
    assert instance.identify() == [] and instance.space("work").id == given and repo.run("log", "-1", "--format=%s").strip() == "knowr: give space work an ID"


def test_a_folder_that_isnt_a_space_is_left_alone(instance):
    (instance.spaces_dir / "stuff").mkdir()
    assert instance.identify() == [] and instance.space_names() == ["me"]
    assert [problem.split(",")[0] for problem in instance.space_problems()] == ["spaces/stuff has no ID yet"]
    bad = instance.create_space("work").root / SPACE_FILE
    bad.write_text("version: 0\nid: work\n")
    assert instance.space_names() == ["me"] and instance.identify() == [] and bad.read_text() == "version: 0\nid: work\n"
    assert any(problem.startswith("spaces/work/.knowr/space.yaml") for problem in instance.space_problems())


def test_a_copy_of_a_space_isnt_used_until_it_has_an_id_of_its_own(instance):
    me = instance.space("me")
    shutil.copytree(me.root, instance.spaces_dir / "copy")
    assert instance.space(me.id).name == "me" and instance.space_names() == ["me"]
    [problem] = instance.space_problems()
    assert problem.startswith("spaces/copy has the same ID as the space me, so knowr doesn't use it")
    with pytest.raises(SpaceError, match="there's no space named 'copy'"):
        instance.space("copy")
    (me.root / "later.md").write_text("# Later\n")
    me.repo.run("add", "--all")
    me.repo.run("commit", "--quiet", "--message", "later", env={"GIT_COMMITTER_DATE": "2099-01-01T00:00:00Z"})
    assert Instance(instance.root).space_names() == ["me"]
    (instance.spaces_dir / "copy" / SPACE_FILE).unlink()
    assert instance.identify() == ["copy"] and instance.space("copy").id != me.id and instance.space_problems() == []
    assert instance.space("copy").repo.run("status", "--porcelain") == ""


def test_pages_are_markdown_files_outside_raw_and_knowr(instance, tmp_path):
    space = instance.space("me")
    root = space.root
    for path in ["pages/a.md", "b.md", "pages/raw/c.md", "raw/2026/12/source.md", ".knowr/notes.md", "pages/notes.txt"]:
        (root / path).parent.mkdir(parents=True, exist_ok=True)
        (root / path).write_text("# Page\n")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("# Not in the space\n")
    (root / "pages" / "link.md").symlink_to(root / "b.md")
    (root / "pages" / "out.md").symlink_to(outside / "secret.md")
    (root / "elsewhere").symlink_to(outside)
    assert space.page_paths() == ["b.md", "pages/a.md", "pages/raw/c.md"]
    assert space.raw_paths() == ["raw/2026/12/source.md"]


def test_a_page_that_isnt_utf8_still_reads(instance):
    space = instance.space("me")
    (space.root / "pages").mkdir()
    (space.root / "pages" / "cafe.md").write_bytes(b"- Caf\xe9 hours.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n")
    page = space.read_page("pages/cafe.md")
    assert [(finding.code, finding.message) for finding in page.findings] == [
        ("encoding", "not valid UTF-8; unreadable bytes were replaced")
    ]
    assert [claim.text for claim in page.claims] == ["Caf� hours."]


def test_claim_ids_used_on_two_pages_are_findings():
    text = "- A.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n"
    pages = [parse_page(text, "a.md"), parse_page(text, "b.md"), parse_page("# Other\n", "c.md")]
    assert [(finding.path, finding.message) for finding in duplicate_claims(pages)] == [
        ("a.md", "claim ID k2b4c6d is also used in b.md"),
        ("b.md", "claim ID k2b4c6d is also used in a.md"),
    ]


@pytest.fixture
def zone(monkeypatch):
    """Lets a test change this process's time zone, and puts it back afterwards."""
    monkeypatch.setenv("TZ", "")
    yield monkeypatch
    monkeypatch.undo()
    time.tzset()


def test_first_start_writes_a_config_file_with_no_time_zone(instance):
    assert instance.settings() == {"version": 0, "distill": {"interval": "60s"}, "search": {"enabled": True, "model": "built-in"}, "web_ui": {"sign_in_lasts": "30d"}, "cli": {"sign_in_lasts": "1h"}, "sharing": {"mode": "automatic"}, "logs": {"keep": "365d", "debug": False, "keep_debug": "7d"}}
    assert "# timezone: America/Los_Angeles" in instance.config_file.read_text()


def test_the_time_zone_comes_from_tz_then_config_yaml(instance, zone):
    instance.config_file.write_text("version: 0\ntimezone: America/Los_Angeles\n")
    zone.setenv("TZ", "Europe/Berlin")
    assert use_timezone(instance) == "Europe/Berlin"
    zone.setenv("TZ", "")
    assert use_timezone(instance) == "America/Los_Angeles"
    assert time.strftime("%Z", time.localtime(1765800000)) == "PST"


@pytest.mark.parametrize(
    ("value", "message"),
    [("Mars/Olympus", "'Mars/Olympus' isn't a time zone such as America/Los_Angeles"), ("../etc/passwd", "a time zone such as America/Los_Angeles")],
)
def test_a_time_zone_that_doesnt_exist_is_an_error(instance, zone, value, message):
    instance.config_file.write_text(f"version: 0\ntimezone: {value}\n")
    with pytest.raises(FileError, match="config.yaml") as raised:
        use_timezone(instance)
    assert message in str(raised.value)
    assert os.environ["TZ"] == ""


def test_without_tz_the_zone_is_the_rule_at_the_end_of_localtime(tmp_path, zone):
    localtime = tmp_path / "localtime"
    zone.setattr(instance_module, "LOCALTIME", localtime)
    localtime.write_bytes(b"TZif2\0\0\0\x01binary\nPST8PDT,M3.2.0,M11.1.0\n")
    assert current_timezone() == "PST8PDT,M3.2.0,M11.1.0"
    localtime.write_bytes(b"not a zone file\n")
    assert current_timezone() == "UTC"
    localtime.unlink()
    assert current_timezone() == "UTC"
    zone.setenv("TZ", "Asia/Tokyo")
    assert current_timezone() == "Asia/Tokyo"


def test_a_zone_from_elsewhere_is_taken_only_when_tz_is_unset(zone):
    adopt_timezone(":/etc/passwd")
    adopt_timezone("America/../../etc/passwd")
    assert os.environ["TZ"] == ""
    adopt_timezone("America/Los_Angeles")
    assert os.environ["TZ"] == "America/Los_Angeles"
    adopt_timezone("Europe/Berlin")
    assert os.environ["TZ"] == "America/Los_Angeles"
