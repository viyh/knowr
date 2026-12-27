"""The data folder: first start, spaces, and how pages are found."""

import os
import stat
import time

import pytest

from knowr import instance as instance_module
from knowr.files import FileError
from knowr.instance import Instance, SpaceError, adopt_timezone, current_timezone, duplicate_claims, use_timezone
from knowr.pages import parse_page


@pytest.fixture
def instance(tmp_path):
    instance = Instance(tmp_path / "data")
    instance.init()
    return instance


def test_first_start_creates_the_space_and_the_token_file(tmp_path):
    instance = Instance(tmp_path / "data")
    assert instance.init() == ["space me", "config.yaml", "tokens.yaml"]
    space = instance.space("me")
    assert space.config["description"].startswith("Personal knowledge")
    assert space.config["tell"]["vacuum_action"] == "rules"
    assert space.approvals["rules"][0] == {"kind": "status", "stale_after": "30d"}
    assert instance.tokens() == {"version": 0, "tokens": []}
    assert stat.S_IMODE(instance.tokens_file.stat().st_mode) == 0o600
    assert instance.space_names() == ["me"]


def test_the_space_starts_with_one_commit_by_knowr(instance):
    repo = instance.space("me").repo
    log = repo.run("log", "--format=%an <%ae>|%cn <%ce>|%s").strip()
    assert log == "knowr <knowr@localhost>|knowr <knowr@localhost>|knowr: create space me"
    assert repo.run("branch", "--show-current").strip() == "main"
    assert repo.run("ls-files").split() == [".knowr/approvals.yaml", ".knowr/config.yaml"]
    assert repo.run("status", "--porcelain") == ""


def test_first_start_is_idempotent_and_never_overwrites(instance):
    space = instance.space("me")
    config = space.root / ".knowr" / "config.yaml"
    config.write_text(config.read_text().replace("default_budget: 2000", "default_budget: 3000"))
    instance.tokens_file.write_text("version: 0\ntokens: []\n# edited\n")
    instance.config_file.write_text("version: 0\n# edited\n")
    head = space.repo.head()
    assert instance.init() == []
    assert "default_budget: 3000" in config.read_text()
    assert instance.tokens_file.read_text().endswith("# edited\n")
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
    assert instance.settings() == {"version": 0, "distill": {"interval": "60s"}, "search": {"enabled": True, "model": "built-in"}, "web_ui": {"sign_in_lasts": "30d"}, "logs": {"keep": "365d", "debug": False, "keep_debug": "7d"}}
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
