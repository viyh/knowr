"""knowr lint: each check, on a fixture space with problems committed to main."""

from datetime import date

import pytest

from knowr import changes, lines
from knowr.index import Index
from knowr.lint import lint

DAY = date(2026, 12, 12)
SSH_NOTES = "raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md"


@pytest.fixture
def space(fixture_space):
    return fixture_space("basic")


def commit(space, files):
    """Commits files (None removes one) on main, as a direct edit would."""
    repo = space.repo
    main = repo.resolve(changes.MAIN)
    new = repo.make_commit(main, files, "edit\n", "2026-12-12T09:00:00-08:00")
    repo.update_ref(changes.MAIN, new, main)
    repo.run("reset", "--hard", "-q")


def findings(space, today=DAY):
    index = Index(space)
    try:
        return [(item.code, item.path, item.line, item.message) for item in lint(space, index, today)]
    finally:
        index.close()


def page(body, title="Odd"):
    return f"---\ntitle: {title}\n---\n# {title}\n\n{body}".encode()


def test_a_clean_space_has_no_findings(space):
    assert findings(space) == []


def test_page_syntax_encoding_and_links(space):
    body = "See [SSH](ssh.md#keys), [hosts](../../pages/reference/hosts.md), [nowhere](../../pages/reference/missing.md#top), [web](https://example.com), and ![pic](gone.png).\n\n## Notes\n\n- A note with no definition.[^kzz0000]\n"
    commit(space, {"pages/reference/odd.md": page(body) + b"\xff\n", "pages/reference/bad-front.md": b"---\nkind: [\n---\n# Bad\n"})
    found = findings(space)
    assert ("encoding", "pages/reference/odd.md", None, "not valid UTF-8; unreadable bytes are replaced") in found
    assert ("broken-link", "pages/reference/odd.md", 6, "links to ../../pages/reference/missing.md#top, which isn't in the space") in found
    assert ("claim-syntax", "pages/reference/odd.md", 10, "claim kzz0000 has no footnote definition") in found
    assert [item[0] for item in found if item[1] == "pages/reference/bad-front.md"] == ["frontmatter"]
    assert not any(item[0] == "broken-link" and ("ssh.md" in item[3] or "hosts.md" in item[3] or "example.com" in item[3] or "gone.png" in item[3]) for item in found)


def test_a_page_outside_the_kinds_folders(space):
    text = page("Nothing yet.\n")
    commit(space, {"pages/loose.md": text, "pages/work/plan.md": text, "docs/guide.md": text, "pages/status/fine.md": text})
    assert [item[1] for item in findings(space) if item[0] == "page-folder"] == ["pages/loose.md", "pages/work/plan.md"]


def test_sources_that_are_missing_out_of_range_or_not_grounded(space):
    ssh = (space.root / "pages/reference/ssh.md").read_text()
    ssh = ssh.replace("RSA 4096 key", "RSA 8192 key")
    ssh = ssh.replace(f"[^kp2r8tc]: {SSH_NOTES}#L3", f"[^kp2r8tc]: {SSH_NOTES}#L3-9")
    ssh = ssh.replace(f"[^k5h2w8e]: {SSH_NOTES}#L4", "[^k5h2w8e]: raw/2026/11/gone.md#L1")
    dated = f"## Since\n\n- Since 2026-11-01 the build box negotiates curve25519-sha256.[^kx8n3rb]\n\n[^kx8n3rb]: {SSH_NOTES}#L3\n"
    commit(space, {"pages/reference/ssh.md": ssh.encode(), "pages/reference/dated.md": page(dated)})
    assert findings(space) == [
        ("grounding", "pages/reference/ssh.md", 10, "claim k3m8q2d has words its sources don't: 8192"),
        ("source-range", "pages/reference/ssh.md", 14, f"claim kp2r8tc cites {SSH_NOTES}#L3-9, but the file has 5 lines"),
        ("source-missing", "pages/reference/ssh.md", 15, "claim k5h2w8e cites raw/2026/11/gone.md, which isn't on main"),
    ]


def test_grounding_allows_what_the_process_allows(space):
    ticks = "raw/2026/11/2026-11-03-ticks-0a1b2c3d.md"
    body = (
        "## Since\n\n"
        "- The build box negotiates curve25519-sha256 over SSH.[^kx8n3rb]\n"
        "- Ports east/west face the hall.[^kx8n3rc]\n"
        "- The build box sits by the NAS.[^kx8n3rd]\n\n"
        f"[^kx8n3rb]: {SSH_NOTES}#L3\n[^kx8n3rc]: {ticks}#L1\n[^kx8n3rd]: {SSH_NOTES}#L3\n"
    )
    commit(space, {ticks: b"Ports `east`/`west` face the hall.\n", "pages/reference/odd.md": page(body)})
    assert findings(space) == [("grounding", "pages/reference/odd.md", 10, "claim kx8n3rd has words its sources don't: NAS")]


def test_stale_claims_follow_the_page_then_the_rules(space):
    stale = [item for item in findings(space, date(2027, 1, 5)) if item[0] == "stale"]
    assert stale and all(item[1].startswith("pages/status/") for item in stale)
    assert "(30d on this page)" in stale[0][3]
    later = {item[1] for item in findings(space, date(2027, 12, 1)) if item[0] == "stale"}
    assert "pages/reference/ssh.md" in later
    text = (space.root / "pages/reference/ssh.md").read_text().replace("title: SSH\n", "title: SSH\nstale_after: 5y\n")
    commit(space, {"pages/reference/ssh.md": text.encode()})
    assert "pages/reference/ssh.md" not in {item[1] for item in findings(space, date(2027, 12, 1)) if item[0] == "stale"}


def stale_claims(space, today=date(2027, 12, 1)):
    return {item[3].split()[1] for item in findings(space, today) if item[0] == "stale"}


def test_a_newer_version_that_keeps_a_cited_line_refreshes_its_claim(space):
    import hashlib
    import json

    old = "raw/2026/11/2026-11-26-atlas-deploy-5497a2a3"
    lines = (space.root / f"{old}.md").read_text().split("\n")
    lines[7:9] = ["Deploys need a green build.", lines[7], "Deploys happen only on weekdays before 15:00."]
    text = "\n".join(lines)
    envelope = json.loads((space.root / f"{old}.json").read_text())
    checksum = hashlib.sha256(text.encode()).hexdigest()
    envelope.update(sha256=checksum, received_at="2027-06-01T10:00:00-07:00")
    envelope["origin"].update(previous=f"{old}.md")
    new = f"raw/2027/06/2027-06-01-atlas-deploy-{checksum[:8]}"
    assert {"kj4b8sw", "kh7n3pz"} <= stale_claims(space)
    commit(space, {f"{new}.md": text.encode(), f"{new}.json": json.dumps(envelope).encode()})
    assert {"kj4b8sw", "kh7n3pz"} & stale_claims(space) == {"kh7n3pz"}


def test_duplicates_across_pages(space):
    body = (
        "## Same\n\n- the build box uses curve25519-sha256 for key exchange[^kx7m2qa]\n- Twice on one page.[^kx9p4sc]\n- Twice on one page.[^kx9p4sd]\n\n"
        f"[^kx7m2qa]: {SSH_NOTES}#L3\n[^kx9p4sc]: {SSH_NOTES}#L3\n[^kx9p4sd]: {SSH_NOTES}#L3\n"
    )
    commit(space, {"pages/reference/copy.md": page(body)})
    assert [item for item in findings(space) if item[0] == "duplicate"] == [
        ("duplicate", "pages/reference/ssh.md", 14, "claim kp2r8tc says the same as kx7m2qa on pages/reference/copy.md")
    ]


def test_open_changes_older_than_two_weeks(space):
    from datetime import datetime

    from knowr.intake import tell

    receipt = tell(space, "The printer is on the second floor.\n", channel="mcp", now=datetime.fromisoformat("2026-11-20T10:00:00-08:00"))
    assert findings(space, date(2026, 12, 4)) == []
    assert findings(space, date(2026, 12, 5)) == [
        ("unprocessed-old", f"change {receipt['change']}", None, "open for 15 days, since 2026-11-20; review it or reject it")
    ]
    space.config["lint"]["old_after"] = "3w"
    assert findings(space, date(2026, 12, 11)) == [] and len(findings(space, date(2026, 12, 12))) == 1
    space.config["lint"]["old_after"] = "14d"
    from knowr import review

    review.approve(space, receipt["change"], "Pat")
    assert findings(space, date(2026, 12, 5)) == []


def test_claims_from_a_memory_the_vacuum_reports_deleted(space):
    import hashlib
    import json

    old = "raw/2026/11/2026-11-26-atlas-deploy-5497a2a3"
    envelope = json.loads((space.root / f"{old}.json").read_text())
    text = "Deleted: ~/.claude/projects/-Users-alice-Code-atlas/memory/atlas-deploy.md\n"
    checksum = hashlib.sha256(text.encode()).hexdigest()
    envelope.update(sha256=checksum, received_at="2026-12-10T10:00:00-08:00")
    envelope["origin"].update(deleted=True, previous=f"{old}.md", modified_at=None)
    new = f"raw/2026/12/2026-12-10-atlas-deploy-{checksum[:8]}"
    commit(space, {f"{new}.md": text.encode(), f"{new}.json": json.dumps(envelope).encode()})
    found = [item for item in findings(space) if item[0] == "origin-deleted"]
    source = "~/.claude/projects/-Users-alice-Code-atlas/memory/atlas-deploy.md"
    assert [item[3] for item in found] == [
        f"claim kj4b8sw cites {old}.md, and its source {source} was deleted",
        f"claim kh7n3pz cites {old}.md, and its source {source} was deleted",
    ]


def newer_atlas(space, change, received="2027-06-01T10:00:00-07:00"):
    """Commits a newer version of the atlas memory, with change applied to its lines."""
    import hashlib
    import json

    old = "raw/2026/11/2026-11-26-atlas-deploy-5497a2a3"
    lines = change((space.root / f"{old}.md").read_text().split("\n"))
    text = "\n".join(lines)
    envelope = json.loads((space.root / f"{old}.json").read_text())
    checksum = hashlib.sha256(text.encode()).hexdigest()
    envelope.update(sha256=checksum, received_at=received)
    envelope["origin"].update(previous=f"{old}.md")
    new = f"raw/{received[:4]}/{received[5:7]}/{received[:10]}-atlas-deploy-{checksum[:8]}"
    commit(space, {f"{new}.md": text.encode(), f"{new}.json": json.dumps(envelope).encode()})
    return f"{new}.md"


def test_claims_whose_cited_lines_a_newer_version_changed(space):
    def change(lines):
        lines[7:9] = ["Deploys need a green build.", lines[7], "Deploys happen only on weekdays before 15:00."]
        return lines

    newest = newer_atlas(space, change)
    found = [item for item in findings(space) if item[0] == "source-changed"]
    memory = "~/.claude/projects/-Users-alice-Code-atlas/memory/atlas-deploy.md"
    assert found == [("source-changed", "pages/reference/projects/atlas.md", 20, f"claim kh7n3pz cites lines that the newest version of {memory} ({newest}) changed or removed")]


def test_the_newest_version_is_the_latest_in_any_time_zone(space):
    newer_atlas(space, lambda lines: [line + " Gone." if line else line for line in lines], "2027-11-07T01:50:00-07:00")
    newer_atlas(space, lambda lines: [*lines, "One more line."], "2027-11-07T01:10:00-08:00")
    assert [item for item in findings(space) if item[0] == "source-changed"] == []


def test_a_form_feed_in_a_source_doesnt_end_a_line():
    assert lines.split("one\x0ctwo\r\nthree\u2028four\n") == ["one\x0ctwo", "three\u2028four"]


def test_a_claim_citing_the_newest_version_or_an_unversioned_source_is_not_source_changed(space):
    newer_atlas(space, lambda lines: lines[:8])
    page_text = (space.root / "pages/reference/projects/atlas.md").read_text()
    assert [item[3].split()[1] for item in findings(space) if item[0] == "source-changed"] == ["kh7n3pz"]
    also = page_text.replace("[^kh7n3pz]: raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md#L9", f"[^kh7n3pz]: raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md#L9, {SSH_NOTES}#L3")
    commit(space, {"pages/reference/projects/atlas.md": also.encode()})
    assert [item for item in findings(space) if item[0] == "source-changed"] == []


def test_lint_worksheet_hands_findings_to_a_process_with_the_newest_version_to_cite(space):
    from datetime import datetime

    from knowr import process, review
    from knowr.lint import open_worksheets
    from knowr.worksheets import REFERRED, Worksheets

    def change(lines):
        lines[8] = "Deploys happen only on weekdays before 15:00."
        return lines

    newest = newer_atlas(space, change)
    index = Index(space)
    now = datetime.fromisoformat("2026-12-12T10:00:00-08:00")
    try:
        [receipt] = open_worksheets(space, index, DAY, now)
        assert open_worksheets(space, index, DAY, now) == []
        sheets = Worksheets()
        sheet = process.worksheet(index, sheets, receipt["change"])
        first, second = sheet.document["sources"]
        assert first["origin"].startswith("tell via lint (knowr lint ")
        assert "- kh7n3pz on pages/reference/projects/atlas.md: atlas deploys happen only on weekdays before 16:00." in first["text"]
        assert f"Source s2 is the newest version of that file ({newest})" in first["text"]
        assert (second["raw"], second["note"]) == (newest, REFERRED)
        assert "9: Deploys happen only on weekdays before 15:00." in second["text"]
        assert sheet.document["claims"][0]["id"] == "kh7n3pz"
        operation = {
            "op": "replace_claim",
            "claim": "kh7n3pz",
            "text": "atlas deploys happen only on weekdays before 15:00.",
            "sources": [{"source": "s2", "from": 9, "to": 9}],
            "reason": "The newest version of the memory moved the cutoff to 15:00.",
            "valid_from": None,
        }
        submission = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "atlas deploy cutoff", "operations": [operation], "skipped": []}
        result = process.submit(space, index, sheets, sheet.id, submission)
        assert result["status"] == "waiting"
        message = space.repo.run("log", "-1", "--format=%B", result["commit"])
        assert message.count("Knowr-Source: ") == 1 and "Knowr-Channel: lint (knowr lint " in message
        review.approve(space, receipt["change"], "Pat")
    finally:
        index.close()
    page = (space.root / "pages/reference/projects/atlas.md").read_text()
    assert f"{newest}#L9" in page and "before 15:00" in page
    assert [item for item in findings(space) if item[0] == "source-changed"] == []


def test_a_claim_that_has_ended_is_given_an_end_date_and_lint_leaves_it(space):
    from datetime import datetime

    from knowr import process, review
    from knowr.lint import open_worksheets
    from knowr.worksheets import Worksheets

    def change(lines):
        lines[8] = "Deploys happen only on weekdays before 15:00."
        return lines

    newer_atlas(space, change)
    index = Index(space)
    try:
        [receipt] = open_worksheets(space, index, DAY, datetime.fromisoformat("2026-12-12T10:00:00-08:00"))
        sheets = Worksheets()
        sheet = process.worksheet(index, sheets, receipt["change"])
        text = sheet.document["sources"][0]["text"].split("\n")
        assert text[2].startswith("3: To end a claim (an earlier setup, a past event, an old procedure): replace_claim")
        line = next(number for number, row in enumerate(text, 1) if row.startswith(f"{number}: - kh7n3pz "))
        operation = {
            "op": "replace_claim",
            "claim": "kh7n3pz",
            "text": "atlas deploys happened only on weekdays before 16:00.",
            "sources": [{"source": "s1", "from": line, "to": line}],
            "reason": "The cutoff moved to 15:00.",
            "valid_from": None,
            "valid_until": "2026-12-11",
        }
        task = {"source": "s1", "from": 1, "to": 3, "reason": "instruction", "note": "knowr's task for this worksheet"}
        submission = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "atlas cutoff ended", "operations": [operation], "skipped": [task]}
        result = process.submit(space, index, sheets, sheet.id, submission)
        assert "instructions" not in result["approvals"]
        if result["status"] == "waiting":
            review.approve(space, receipt["change"], "Pat")
    finally:
        index.close()
    page = (space.root / "pages/reference/projects/atlas.md").read_text()
    assert "| until 2026-12-11 | replaces kh7n3pz: The cutoff moved to 15:00." in page
    assert [item for item in findings(space) if item[0] == "source-changed"] == []


def test_kept_sources_back_a_claims_words(space):
    path = "pages/reference/hosts.md"
    text = (space.root / path).read_text()
    old = f"[^kf9a3c7]: {SSH_NOTES}#L3, {SSH_NOTES}#L5"
    assert old in text
    text = text.replace("- forge is the build box, an Ubuntu 24.04 server in the hall closet.[^kf9a3c7]", "- forge, an Ubuntu 24.04 server, prefers mlkem768x25519-sha256.[^kf9a3c7]")
    commit(space, {path: text.replace(old, f"[^kf9a3c7]: {SSH_NOTES}#L4 | keeps {SSH_NOTES}#L5").encode()})
    assert findings(space) == []
    commit(space, {path: text.replace(old, f"[^kf9a3c7]: {SSH_NOTES}#L4 | keeps {SSH_NOTES}#L2").encode()})
    assert [item[0] for item in findings(space)] == ["grounding"]
    commit(space, {path: text.replace(old, f"[^kf9a3c7]: {SSH_NOTES}#L4-5 | keeps raw/gone.md#L1").encode()})
    assert "source-missing" in [item[0] for item in findings(space)]


def test_a_status_section_goes_stale_like_a_status_page(space):
    path = space.root / "pages/reference/ssh.md"
    assert "pages/reference/ssh.md" not in {item[1] for item in findings(space, date(2027, 3, 1)) if item[0] == "stale"}
    text = path.read_text()
    first = next(line for line in text.splitlines() if line.startswith("## "))
    commit(space, {"pages/reference/ssh.md": text.replace(first, "## Status", 1).encode()})
    assert "pages/reference/ssh.md" in {item[1] for item in findings(space, date(2027, 3, 1)) if item[0] == "stale"}
