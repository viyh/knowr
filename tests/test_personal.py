"""The personal-data check, and the holds it and sharing raise in a digest."""

from datetime import datetime

import pytest

from knowr import digest, intake
from knowr.index import Index
from knowr.instance import Space
from knowr.personal import describe, find
from knowr.worksheets import Worksheets

NOW = datetime.fromisoformat("2026-12-17T10:00:00-08:00")


@pytest.mark.parametrize(
    "text, kind, value",
    [
        ("Write to dana@acme.io first.", "email", "dana@acme.io"),
        ("Call 555-555-0142 after six.", "phone", "555-555-0142"),
        ("Call (555) 555-0142.", "phone", "(555) 555-0142"),
        ("Call +1 555 555 0142.", "phone", "+1 555 555 0142"),
        ("The NAS is at 192.168.1.20.", "ip", "192.168.1.20"),
        ("Its address is fd12:3456::20.", "ip", "fd12:3456::20"),
        ("The repo is in /Users/sam/Code/atlas.", "home_path", "/Users/sam"),
        ("Logs go to /home/carol/logs.", "home_path", "/home/carol"),
        (r"Saved in C:\Users\sam\Documents.", "home_path", r"C:\Users\sam"),
        ("ssh into nas.local to fix it.", "local_name", "nas.local"),
    ],
)
def test_finds_each_kind(text, kind, value):
    assert [(hit.kind, hit.value, hit.line) for hit in find(text)] == [(kind, value, 1)]


@pytest.mark.parametrize(
    "text",
    [
        "Mail someone@example.com or a@b.test.",
        "It listens on 127.0.0.1:8765 and ::1, and binds 0.0.0.0.",
        "The docs use 192.0.2.10 and 2001:db8::1.",
        "The meeting is at 12:30:45; the MAC is aa:bb:cc:dd:ee:ff.",
        "Install it in /usr/local/bin, or /Users/Shared.",
        "Release 2026.12 shipped; build 4512.",
    ],
)
def test_leaves_alone_what_isnt_personal(text):
    assert find(text) == []


def test_allow_patterns_and_description():
    text = "Ask ops@crew.dev or dana@gmail.com.\nThe box is 10.0.0.5 in /home/dana.\n"
    hits = find(text, allow=[r".*@crew\.dev"])
    assert [(hit.kind, hit.line) for hit in hits] == [("email", 1), ("ip", 2), ("home_path", 2)]
    assert describe(hits) == "an email address, an IP address, and a home path"
    assert describe(hits[:1]) == "an email address"
    assert describe(hits[1:]) == "an IP address and a home path"


def with_policy(space, text: str) -> Space:
    (space.root / ".knowr" / "policy.yaml").write_text(text)
    space.repo.run("commit", "--quiet", "-am", "a new policy")
    return Space(space.name, space.root, space.cache)


TEAM = "version: 0\ndefaults:\n  action: auto\nhold:\n  personal_data: true\npersonal_data:\n  allow: ['.*@crew\\.dev']\n"


def digested(space, text: str, claim: str, channel: str = "mcp", summary: str = "About forge") -> dict:
    receipt = intake.tell(space, text, channel=channel, client="tester", now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = digest.worksheet(index, sheets, receipt["proposal"])
        add = {"op": "add_claim", "page": "pages/hosts.md", "section": "forge", "text": claim,
               "sources": [{"input": "i1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}  # fmt: skip
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": summary, "operations": [add], "skipped": []}
        return digest.submit(space, index, sheets, sheet.id, payload)
    finally:
        index.close()


def test_a_team_space_holds_what_looks_like_personal_data(fixture_space):
    space = with_policy(fixture_space("basic"), TEAM)
    held = digested(space, "forge's admin is dana@gmail.com.\n", "forge's admin is Dana.")
    assert (held["status"], held["policy"]) == ("held", "held (may hold personal data: an email address)")
    allowed = digested(space, "forge's alerts go to ops@crew.dev.\n", "forge's alerts go to ops@crew.dev.")
    assert allowed["status"] == "merged", allowed["policy"]
    summarized = digested(space, "forge moved to the closet.\n", "forge moved to the closet.", summary="forge moved, per /Users/dana/notes")
    assert summarized["policy"] == "held (may hold personal data: a home path)"


def test_the_check_runs_only_where_the_hold_is_on(fixture_space):
    space = with_policy(fixture_space("basic"), "version: 0\ndefaults:\n  action: auto\n")
    result = digested(space, "forge's admin is dana@gmail.com.\n", "forge's admin is Dana.")
    assert result["status"] == "merged" and "personal data" not in result["policy"]


def test_a_share_merges_with_a_note_unless_the_share_hold_is_on(fixture_space):
    space = with_policy(fixture_space("basic"), "version: 0\ndefaults:\n  action: auto\n")
    noted = digested(space, "forge runs the nightly backups.\n", "forge runs the nightly backups.", channel="share")
    assert (noted["status"], noted["policy"]) == ("merged", "merged (shares text from another space; pages/hosts.md (knowledge) is auto)")
    space = with_policy(space, "version: 0\ndefaults:\n  action: auto\nhold:\n  share: true\n")
    held = digested(space, "forge has two disks.\n", "forge has two disks.", channel="share")
    assert (held["status"], held["policy"]) == ("held", "held (shares text from another space)")
