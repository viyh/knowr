"""The personal-data check, its modes at intake, and what makes a share wait in a processing run."""

import json
from datetime import datetime

import pytest

from knowr import process, intake
from knowr.index import Index
from knowr.instance import Space
from knowr.personal import describe, find, redact
from knowr.worksheets import Worksheets

NOW = datetime.fromisoformat("2026-12-17T10:00:00-08:00")


@pytest.mark.parametrize(
    "text, kind, value",
    [
        ("Write to alice@example.com first.", "email", "alice@example.com"),
        ("Call 555-555-0142 after six.", "phone", "555-555-0142"),
        ("Call (555) 555-0142.", "phone", "(555) 555-0142"),
        ("Call +1 555 555 0142.", "phone", "+1 555 555 0142"),
        ("The NAS is at 192.168.1.20.", "ip", "192.168.1.20"),
        ("Its address is fd12:3456::20.", "ip", "fd12:3456::20"),
        ("The repo is in /Users/bob/Code/atlas.", "home_path", "/Users/bob"),
        ("Logs go to /home/carol/logs.", "home_path", "/home/carol"),
        (r"Saved in C:\Users\bob\Documents.", "home_path", r"C:\Users\bob"),
        ("ssh into nas.local to fix it.", "local_name", "nas.local"),
    ],
)
def test_finds_each_kind(text, kind, value):
    assert [(hit.kind, hit.value, hit.line) for hit in find(text)] == [(kind, value, 1)]


@pytest.mark.parametrize(
    "text",
    [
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
    text = "Ask ops@crew.example or alice@example.com.\nThe box is 10.0.0.5 in /home/alice.\n"
    hits = find(text, allow=[r".*@crew\.example"])
    assert [(hit.kind, hit.line) for hit in hits] == [("email", 1), ("ip", 2), ("home_path", 2)]
    assert describe(hits) == "an email address, an IP address, and a home path"
    assert describe(hits[:1]) == "an email address"
    assert describe(hits[1:]) == "an IP address and a home path"


def with_approvals(space, text: str) -> Space:
    (space.root / ".knowr" / "approvals.yaml").write_text(text)
    space.repo.run("commit", "--quiet", "-am", "a new approval rules")
    return Space(space.name, space.root, space.cache)


def processed(space, text: str, claim: str, channel: str = "mcp", summary: str = "About forge") -> dict:
    receipt = intake.tell(space, text, channel=channel, client="tester", now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = process.worksheet(index, sheets, receipt["change"])
        add = {"op": "add_claim", "page": "pages/reference/hosts.md", "section": "forge", "text": claim,
               "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}  # fmt: skip
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": summary, "operations": [add], "skipped": []}
        return process.submit(space, index, sheets, sheet.id, payload)
    finally:
        index.close()


def test_redact_replaces_each_value_with_a_marker():
    text = "Mail alice@example.com or call 555-555-0142.\nssh bob@nas.local\n"
    assert redact(text, find(text)) == "Mail [redacted email address] or call [redacted phone number].\nssh [redacted email address]\n"


def envelope_of(space, receipt) -> dict:
    base = receipt["source"].rsplit(".", 1)[0]
    return json.loads(space.repo.show(f"refs/heads/knowr/c/{receipt['change']}", f"{base}.json"))


def text_of(space, receipt) -> str:
    return space.repo.show(f"refs/heads/knowr/c/{receipt['change']}", receipt["source"]).decode()


MODES = "version: 0\npersonal_data:\n  mode: redact\n  kinds: {ip: allow, phone: approve}\n  allow: ['.*@crew\\.example']\n"


def test_modes_apply_at_intake_per_kind(fixture_space):
    space = with_approvals(fixture_space("basic"), MODES)
    told = intake.tell(space, "Alice is alice@example.com; alerts go to ops@crew.example.\nThe NAS is 192.168.1.20.\n", channel="mcp", now=NOW, note="from /Users/alice/notes")
    assert text_of(space, told) == "Alice is [redacted email address]; alerts go to ops@crew.example.\nThe NAS is 192.168.1.20.\n"
    envelope = envelope_of(space, told)
    assert (envelope["note"], envelope["personal_data"]) == ("from [redacted home path]/notes", {"redacted": ["email", "home_path"]})

    with pytest.raises(intake.SourceRejected) as refused:
        intake.tell(space, "Call Alice at 555-555-0142.\n", channel="mcp", now=NOW)
    assert refused.value.reason == "personal_data"
    assert str(refused.value).startswith("the source looks like it holds personal data (a phone number on line 1), and this space asks first")
    assert [(p.rule, p.line, p.field) for p in refused.value.problems] == [("phone", 1, "source")]
    confirmed = intake.tell(space, "Call Alice at 555-555-0142.\n", channel="mcp", now=NOW, confirm_personal_data=True)
    assert text_of(space, confirmed) == "Call Alice at 555-555-0142.\n"
    assert envelope_of(space, confirmed)["personal_data"] == {"confirmed": ["phone"]}

    vacuumed = intake.tell(space, "Call Bob at 555-555-0199.\n", channel="vacuum", now=NOW)
    assert text_of(space, vacuumed) == "Call Bob at [redacted phone number].\n"


def test_a_personal_space_keeps_what_it_is_told(fixture_space):
    space = with_approvals(fixture_space("basic"), "version: 0\n")
    told = intake.tell(space, "My email is alice@example.com.\n", channel="mcp", now=NOW)
    assert text_of(space, told) == "My email is alice@example.com.\n" and "personal_data" not in envelope_of(space, told)


def test_a_batch_redacts_what_it_would_ask_about(fixture_space):
    space = with_approvals(fixture_space("basic"), "version: 0\npersonal_data:\n  mode: approve\n")
    result = intake.tell_batch(space, [intake.Item("Ask alice@example.com.\n")], channel="vacuum", budget=6000, now=NOW)
    receipt = result["results"][0]["receipt"]
    assert text_of(space, receipt) == "Ask [redacted email address].\n"


def test_a_share_applies_with_a_note_unless_shares_are_set_to_wait(fixture_space):
    space = with_approvals(fixture_space("basic"), "version: 0\ndefaults:\n  action: auto\n")
    noted = processed(space, "forge runs the nightly backups.\n", "forge runs the nightly backups.", channel="share")
    assert (noted["status"], noted["approvals"]) == ("applied", "applied (shares text from another space; pages/reference/hosts.md (reference) is auto)")
    space = with_approvals(space, "version: 0\ndefaults:\n  action: auto\nwait:\n  share: true\n")
    held = processed(space, "forge has two disks.\n", "forge has two disks.", channel="share")
    assert (held["status"], held["approvals"]) == ("waiting", "waiting (shares text from another space)")
