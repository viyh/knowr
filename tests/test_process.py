"""Processing a change: worksheet out, operations in, a page commit on the change's branch."""

import json
from datetime import datetime

import pytest

from knowr import process, intake, changes
from knowr.process import ProcessError
from knowr.git import GitError
from knowr.index import Index
from knowr.approvals import OWN_INSTRUCTION, ClaimInfo, Decision, decide, waits, own
from knowr.worksheets import Worksheets
from tests.test_operations import skip_rest

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
SOURCE = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\nOld password was hunter2.\n"


@pytest.fixture
def setup(fixture_space):
    space = fixture_space("basic")
    receipt = intake.tell(space, SOURCE, channel="mcp", client="tester", now=NOW)
    index = Index(space)
    yield space, index, Worksheets(), receipt["change"]
    index.close()


def replace():
    return {
        "op": "replace_claim",
        "claim": "kp2r8tc",
        "text": "The build box uses mlkem768x25519-sha256 for key exchange.",
        "sources": [{"source": "s1", "from": 1, "to": 2}],
        "reason": "The source says the key exchange changed.",
        "valid_from": "2026-12-12",
    }


def partial(sheet, *operations, skipped=()):
    return {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Build box key exchange changed", "operations": list(operations), "skipped": list(skipped)}


def submission(sheet, *operations, skipped=()):
    """A submission that skips the lines its operations don't cite."""
    return skip_rest(sheet, partial(sheet, *operations, skipped=skipped))


def trailers(repo, commit):
    return dict(line.split(": ", 1) for line in repo.run("log", "-1", "--format=%(trailers:only,unfold)", commit).splitlines() if line)


def test_a_valid_submission_adds_a_page_commit_and_the_change_waits(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    assert sheet.change == change
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, replace()), agent="gemma4:26b")
    assert result["status"] == "waiting"
    assert result["replaced"] == {"kp2r8tc": result["added"][0]}
    repo = space.repo
    head = repo.resolve(changes.UNPROCESSED_PREFIX + change)
    assert head == result["commit"]
    assert repo.run("rev-parse", f"{head}^").strip() == sheet.head
    found = trailers(repo, head)
    assert found["Knowr-Worksheet"] == sheet.id
    assert found["Knowr-Base"] == sheet.base
    assert found["Knowr-Channel"] == "mcp (tester)"
    assert found["Knowr-Trust"] == "agent"
    assert found["Knowr-Agent"] == "gemma4:26b"
    assert found["Knowr-Instructions"] == "interpret/0.11"
    assert found["Knowr-Ops"] == "replace_claim=1"
    assert found["Knowr-Approvals"] == "waiting (the rules apply only additions to pages/reference/ssh.md (reference))"
    assert "Knowr-Change" not in found
    page = repo.show(head, "pages/reference/ssh.md").decode()
    assert "mlkem768x25519-sha256 for key exchange." in page and "kp2r8tc" in page
    assert [item.status for item in changes.open_changes(repo) if item.id == change] == ["waiting"]
    assert repo.show(changes.MAIN, "pages/reference/ssh.md") == (space.root / "pages/reference/ssh.md").read_bytes()
    assert process.worksheet(index, sheets) is None


def test_problems_come_back_and_count_against_the_tries(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    bad = {**replace(), "claim": "kzzzzzz"}
    for left in (2, 1, 0):
        result = process.submit(space, index, sheets, sheet.id, submission(sheet, bad))
        assert result["status"] == "invalid" and result["tries_left"] == left
        assert result["problems"] == [{"index": 0, "field": "claim", "message": "there's no current claim kzzzzzz"}]
    with pytest.raises(ProcessError) as caught:
        process.submit(space, index, sheets, sheet.id, submission(sheet, replace()))
    assert caught.value.status == 409 and "tries" in caught.value.message
    assert space.repo.resolve(changes.UNPROCESSED_PREFIX + change) == sheet.head


def test_missed_lines_come_back_until_the_last_try_lists_them(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    payload = partial(sheet, {**replace(), "sources": [{"source": "s1", "from": 2, "to": 2}]})
    for left in (2, 1):
        result = process.submit(space, index, sheets, sheet.id, payload)
        assert (result["status"], result["tries_left"]) == ("invalid", left)
        assert [(problem["field"], problem["message"]) for problem in result["problems"]] == [("s1#L1-1", "neither cited nor skipped"), ("s1#L3-3", "neither cited nor skipped")]
    result = process.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "waiting" and result["dropped"] == [] and result["missed"] == ["s1#L1-1", "s1#L3-3"]
    assert result["approvals"].startswith("waiting (missed 2 passages, neither cited nor skipped; ")
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    path = sheet.sources["s1"][0]
    assert f"Missed {path}#L1-1: neither cited nor skipped\nMissed {path}#L3-3: neither cited nor skipped\n" in message


@pytest.mark.parametrize("hold, status", [("false", "applied"), ("true", "waiting")])
def test_missed_lines_wait_for_review_when_left_out_does(setup, hold, status):
    space, index, sheets, _ = setup
    (space.root / ".knowr" / "approvals.yaml").write_text(f"version: 0\ndefaults:\n  action: auto\nwait:\n  left_out: {hold}\n")
    space.repo.run("commit", "--quiet", "-am", "hold what's left out")
    space = type(space)(space.name, space.root, space.cache)
    sheet = process.worksheet(index, sheets)
    for _ in range(3):
        result = process.submit(space, index, sheets, sheet.id, partial(sheet, replace()))
    assert (result["status"], result["missed"]) == (status, ["s1#L3-3"])


def claim_of(length):
    """A claim of exactly this many characters that its cited line supports."""
    text = "The build box host key was rotated, and " + "everyone was told, " * (length // 19)
    return {**new_claim(), "text": text[: length - 1].rstrip(" ,").ljust(length - 1, "d") + "."}


@pytest.mark.parametrize("setting, most", [("", 1000), ("tell:\n  max_claim_length: 600\n", 600)], ids=["by default", "as set"])
def test_a_claim_can_be_as_long_as_the_setting_on_any_try(setup, setting, most):
    space, index, sheets, _ = setup
    (space.root / ".knowr" / "config.yaml").write_text(f"version: 0\n{setting}")
    space.repo.run("commit", "--quiet", "-am", "set the longest claim")
    space = type(space)(space.name, space.root, space.cache)
    sheet = process.worksheet(index, sheets)
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, claim_of(most + 1)))
    assert result["status"] == "invalid" and result["failed"] == {"length": 1}
    assert f"text is {most + 1} characters; the most is {most}" in result["problems"][0]["message"]
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, claim_of(most)))
    assert (result["status"], len(result["added"]), result["dropped"]) == ("applied", 1, [])
    assert claim_of(most)["text"] in (space.root / "pages/reference/ssh.md").read_text()


def test_a_line_only_a_left_out_operation_cited_isnt_missed_too(setup):
    space, index, sheets, _ = setup
    sheet = process.worksheet(index, sheets)
    wrong = {**new_claim(), "text": "The build box runs OpenSSH 9.9.", "sources": [{"source": "s1", "from": 3, "to": 3}]}
    for _ in range(3):
        result = process.submit(space, index, sheets, sheet.id, partial(sheet, replace(), wrong))
    assert result["status"] == "waiting" and len(result["dropped"]) == 1 and result["missed"] == []


def test_the_last_try_keeps_what_passes_and_waits_for_review(setup):
    space, index, sheets, _ = setup
    sheet = process.worksheet(index, sheets)
    unsupported = {
        "op": "add_claim",
        "page": "pages/reference/ssh.md",
        "section": "Key exchange",
        "text": "The build box runs OpenSSH 9.9.",
        "sources": [{"source": "s1", "from": 1, "to": 1}],
        "valid_from": None,
        "valid_until": None,
    }
    secret = {**unsupported, "text": "The old build box password was hunter2.", "sources": [{"source": "s1", "from": 3, "to": 3}]}
    skipped = [{"source": "s1", "from": 3, "to": 3, "reason": "secret", "note": None}]
    payload = submission(sheet, replace(), unsupported, secret, skipped=skipped)
    for _ in range(2):
        assert process.submit(space, index, sheets, sheet.id, payload)["status"] == "invalid"
    result = process.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "waiting" and len(result["added"]) == 1
    assert [(item["op"], item["page"]) for item in result["dropped"]] == [("add_claim", "pages/reference/ssh.md")] * 2
    assert result["approvals"] == "waiting (left out 2 operations that failed their checks; redacts a secret; the rules apply only additions to pages/reference/ssh.md (reference))"
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "Left out add_claim pages/reference/ssh.md: The build box runs OpenSSH 9.9. (raw/" in message
    assert "\n  text: not in the cited lines: 9.9 (not in any source)." in message
    assert "Left out add_claim pages/reference/ssh.md: withheld, it touched a secret (" in message
    assert "hunter2" not in message


def test_the_last_try_clears_a_skip_note_that_fails_and_the_rest_waits(setup):
    space, index, sheets, _ = setup
    sheet = process.worksheet(index, sheets)
    skipped = [
        {"source": "s1", "from": 3, "to": 3, "reason": "secret", "note": None},
        {"source": "s1", "from": 1, "to": 1, "reason": "not_durable", "note": "Not the hunter2 line."},
    ]
    payload = submission(sheet, {**replace(), "sources": [{"source": "s1", "from": 2, "to": 2}]}, skipped=skipped)
    for _ in range(2):
        assert process.submit(space, index, sheets, sheet.id, payload)["status"] == "invalid"
    result = process.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "waiting" and result["dropped"] == []
    assert result["approvals"] == "waiting (cleared 1 skip note that failed its checks; redacts a secret; the rules apply only additions to pages/reference/ssh.md (reference))"
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "#L3-3 as secret\n" in message and "hunter2" not in message


def test_a_note_on_a_secret_line_is_cleared_on_the_first_try(setup):
    space, index, sheets, _ = setup
    sheet = process.worksheet(index, sheets)
    skipped = [{"source": "s1", "from": 3, "to": 3, "reason": "secret", "note": "The password was hunter2."}]
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, replace(), skipped=skipped))
    assert result["status"] == "waiting" and "cleared" not in result["approvals"]
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "#L3-3 as secret\n" in message and "hunter2" not in message


def test_an_unknown_or_stale_worksheet_is_refused(setup):
    space, index, sheets, change = setup
    with pytest.raises(ProcessError) as caught:
        process.submit(space, index, sheets, "wnope0000", {})
    assert caught.value.status == 404
    sheet = process.worksheet(index, sheets)
    again = process.worksheet(index, sheets, change)
    process.submit(space, index, sheets, again.id, submission(again, replace()))
    with pytest.raises(ProcessError) as caught:
        process.submit(space, index, sheets, sheet.id, submission(sheet, replace()))
    assert caught.value.status == 409 and "changed or closed" in caught.value.message


def test_a_change_behind_main_is_rebuilt_on_the_worksheet_base(setup):
    space, index, sheets, change = setup
    repo = space.repo
    old_head = repo.resolve(changes.UNPROCESSED_PREFIX + change)
    (space.root / "notes.txt").write_text("unrelated\n")
    repo.run("add", "notes.txt")
    repo.run("commit", "--quiet", "-m", "a direct edit")
    sheet = process.worksheet(index, sheets)
    assert sheet.base == repo.resolve(changes.MAIN) and sheet.head == old_head
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, replace()))
    source_commit = repo.run("rev-parse", f"{result['commit']}^").strip()
    assert source_commit != old_head
    assert repo.run("rev-parse", f"{source_commit}^").strip() == sheet.base
    assert repo.run("log", "-1", "--format=%B%aI", source_commit) == repo.run("log", "-1", "--format=%B%aI", old_head)


def test_lines_skipped_as_secret_are_redacted_and_the_source_is_still_a_duplicate(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    path = sheet.sources["s1"][0]
    original = json.loads(space.repo.show(sheet.head, changes.envelope_path(path)))
    skip = {"source": "s1", "from": 3, "to": 3, "reason": "secret", "note": None}
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, replace(), skipped=[skip]))
    head = result["commit"]
    text = space.repo.show(head, path).decode()
    assert text == SOURCE.replace("Old password was hunter2.", "[redacted: secret]")
    envelope = json.loads(space.repo.show(head, changes.envelope_path(path)))
    assert envelope["redacted_from"] == original["sha256"] and envelope["sha256"] != original["sha256"]
    assert "redacts a secret" in trailers(space.repo, head)["Knowr-Approvals"]
    assert "hunter2" not in space.repo.run("log", "-p", "--all", f"{sheet.base}..{head}")
    receipt = intake.tell(space, SOURCE, channel="mcp", now=NOW)
    assert receipt["change"] == change and receipt["source"] == path


@pytest.mark.parametrize("packed", [False, True], ids=["loose", "packed"])
def test_a_redacted_original_is_purged_from_git_and_the_index(setup, packed):
    space, index, sheets, change = setup
    repo = space.repo
    ref = changes.UNPROCESSED_PREFIX + change
    sheet = process.worksheet(index, sheets)
    path = sheet.sources["s1"][0]
    original = repo.tree(sheet.head, [path])[path][1]
    files = (index.path, index.path.with_name(index.path.name + ".wal"))

    def stored() -> bytes:
        return b"".join(file.read_bytes() for file in files if file.exists())

    assert b"hunter2" in stored()
    if packed:
        repo.run("repack", "-a", "-d", "-q")
    skip = {"source": "s1", "from": 3, "to": 3, "reason": "secret", "note": None}
    process.submit(space, index, sheets, sheet.id, submission(sheet, replace(), skipped=[skip]))
    for name in (sheet.head, original):
        with pytest.raises(GitError):
            repo.run("cat-file", "-e", name)
    assert sheet.head not in repo.run("reflog", "show", "--format=%H", ref)
    repo.run("fsck", "--no-dangling")
    with index.reading() as snapshot:
        found = snapshot.con.execute("SELECT text FROM doc WHERE kind = 'source' AND raw_path = ? ORDER BY line_from", [path]).fetchall()
    assert [row[0] for row in found] == ["Rotated the build box host key today.", "KEX is now mlkem768x25519-sha256.", "[redacted: secret]"]
    assert b"hunter2" not in stored()


def test_page_paths_may_leave_out_the_pages_folder(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    page = {"op": "create_page", "page": "build/box.md", "kind": "reference", "title": "Build box", "sections": ["Keys"], "keywords": None}
    claim = {"op": "add_claim", "page": "build/box.md", "section": "Keys", "text": "The build box host key was rotated.", "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, page, claim))
    assert result["status"] == "applied"
    assert space.repo.run("ls-tree", "-r", "--name-only", result["commit"], "--", "pages/reference/build/").split() == ["pages/reference/build/box.md"]


def test_redacting_the_line_a_name_came_from_renames_the_source(fixture_space):
    space = fixture_space("basic")
    receipt = intake.tell(space, "Password hunter2 for the NAS.\nThe NAS runs ZFS.\n", channel="mcp", now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = process.worksheet(index, sheets)
        old = sheet.sources["s1"][0]
        assert "hunter2" in old
        skip = {"source": "s1", "from": 1, "to": 1, "reason": "secret", "note": None}
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Nothing durable", "operations": [], "skipped": [skip]}
        result = process.submit(space, index, sheets, sheet.id, skip_rest(sheet, payload))
        files = space.repo.run("ls-tree", "-r", "--name-only", result["commit"], "--", "raw/").split()
        assert old not in files and not any("hunter2" in name for name in files)
        assert any(name.endswith(".md") and "redacted-secret" in name for name in files)
        assert (result["status"], result["approvals"]) == ("applied", "applied (redacts a secret; changes no pages)")
    finally:
        index.close()
    assert receipt["change"] == result["change"]


def test_conflicts_and_skipped_lines_are_described_for_the_reviewer(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    conflict = {"op": "flag_conflict", "claims": ["kp2r8tc"], "text": None, "sources": [{"source": "s1", "from": 2, "to": 2}], "note": "Says the KEX changed,\nbut not when."}
    skip = {"source": "s1", "from": 1, "to": 1, "reason": "not_durable", "note": "a one-off"}
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, conflict, skipped=[skip]))
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    path = sheet.sources["s1"][0]
    assert message.startswith("Build box key exchange changed\n\nConflict with kp2r8tc: Says the KEX changed, but not when.\n")
    assert f"Skipped {path}#L1-1 as not_durable: a one-off\n" in message
    assert trailers(space.repo, result["commit"])["Knowr-Approvals"] == "applied (flags a conflict with no claim to weigh against it; changes no pages)"
    assert result["added"] == []


CLAIMS = {"kreview": ClaimInfo("reviewed", None, "2026-11-02"), "kagent1": ClaimInfo("agent", "2026-11-01", "2026-11-05")}
APPROVALS = {"version": 0, "defaults": {"action": "review"}, "wait": {"conflict": True, "late_fact": True, "instruction": True}, "rules": [
    {"kind": "status", "action": "auto"},
    {"kind": "reference", "action": "auto-if-additive"},
    {"path": "pages/*/locked/**", "action": "review"},
]}  # fmt: skip


def approvals_reasons(operations, pages, trust="agent", vacuum=False, skipped=()):
    decision = decide(APPROVALS, operations, pages, CLAIMS, trust, vacuum, "review", list(skipped))
    return decision.apply, decision.reasons


def test_approval_rules_per_page_and_across_pages():
    add = [{"op": "add_claim"}]
    assert approvals_reasons(add, {"pages/status/now.md": "status"}) == (True, ("pages/status/now.md (status) is auto",))
    assert approvals_reasons(add, {"pages/reference/a.md": "reference"}) == (True, ("pages/reference/a.md (reference) is auto-if-additive",))
    change = [{"op": "replace_claim", "claim": "kagent1", "valid_from": "2026-12-01"}]
    assert approvals_reasons(change, {"pages/reference/a.md": "reference"}) == (False, ("the rules apply only additions to pages/reference/a.md (reference)",))
    assert approvals_reasons(change, {"pages/status/now.md": "status"})[0] is True
    assert approvals_reasons(add, {"pages/status/locked/x.md": "status"}) == (False, ("the rules review pages/status/locked/x.md (status)",))
    assert approvals_reasons(add, {"pages/reference/a.md": "policy"}) == (False, ("the rules review pages/reference/a.md (policy)",))
    assert approvals_reasons(add, {"pages/status/now.md": "status", "pages/reference/a.md": "procedure"}) == (False, ("the rules review pages/reference/a.md (procedure)",))
    assert approvals_reasons([], {}) == (True, ("changes no pages",))


@pytest.mark.parametrize("team", [False, True])
def test_by_default_no_page_waits_for_review(team):
    import yaml

    from knowr.instance import default_approvals

    approvals = yaml.safe_load(default_approvals(team))
    for kind in ("reference", "status", "procedure", "policy"):
        assert decide(approvals, [{"op": "add_claim"}], {f"pages/{kind}/a.md": kind}, CLAIMS, "agent", True, "rules", []).apply is True


def test_some_changes_wait_whatever_the_rules_say():
    pages = {"pages/status/now.md": "status"}
    assert approvals_reasons([{"op": "flag_conflict"}], pages) == (False, ("flags a conflict for a person to decide",))
    remove = [{"op": "remove_claim", "claim": "kreview"}]
    assert approvals_reasons(remove, pages) == (True, ("removes kreview (reviewed) with agent text", "pages/status/now.md (status) is auto"))
    weaker = [{"op": "replace_claim", "claim": "kagent1", "valid_from": "2026-11-02"}]
    assert approvals_reasons(weaker, pages, trust="imported") == (True, ("replaces kagent1 (agent) with imported text", "pages/status/now.md (status) is auto"))
    late = [{"op": "replace_claim", "claim": "kagent1", "valid_from": "2026-10-01"}]
    assert approvals_reasons(late, pages) == (False, ("an older fact arriving late: kagent1 holds from 2026-11-01, the new claim from 2026-10-01",))
    assert approvals_reasons([], pages, skipped=[{"reason": "instruction"}]) == (False, ("skipped lines that read as instructions to an agent",))
    assert approvals_reasons([], pages, skipped=[{"reason": "secret"}]) == (True, ("redacts a secret", "pages/status/now.md (status) is auto"))
    assert approvals_reasons([], pages, vacuum=True) == (False, ("the config sends what the vacuum collects to review (tell.vacuum_action)",))


def test_replacements_and_removals_that_wait():
    claims = {"kmemory": ClaimInfo("reviewed", None, "2026-11-01", None, frozenset({"~/memory/atlas.md"}))}
    files = {"s1": "~/memory/atlas.md", "s2": "~/memory/other.md"}
    pages = {"pages/status/now.md": "status"}

    def operation(op, ref):
        extra = {"text": "atlas deploys before 15:00.", "valid_from": None} if op == "replace_claim" else {}
        return [{"op": op, "claim": "kmemory", "sources": [{"source": ref, "from": 1, "to": 1}], "reason": "Changed.", **extra}]

    def reasons(operations, trust="imported"):
        held = {**APPROVALS, "wait": {"stronger_claim": True, "removal": True}}
        decision = decide(held, operations, pages, claims, trust, False, "review", [], files)
        return decision.apply, decision.reasons

    assert reasons(operation("replace_claim", "s1")) == (True, ("pages/status/now.md (status) is auto",))
    assert reasons(operation("replace_claim", "s2")) == (False, ("replaces kmemory (reviewed) with imported text",))
    assert reasons(operation("remove_claim", "s1")) == (False, ("removes kmemory (reviewed) with imported text",))
    assert reasons(operation("remove_claim", "s1"), trust="reviewed") == (True, ("pages/status/now.md (status) is auto",))


def test_the_wait_section_switches_each_reason_on_or_off():
    pages = {"pages/status/now.md": "status"}
    switched = {**APPROVALS, "wait": {"conflict": False, "secret": True}}
    conflict = decide(switched, [{"op": "flag_conflict"}], pages, CLAIMS, "agent", False, "review", [])
    assert (conflict.apply, conflict.reasons) == (True, ("flags a conflict with no claim to weigh against it", "pages/status/now.md (status) is auto"))
    secret = decide(switched, [], pages, CLAIMS, "agent", False, "review", [{"reason": "secret"}])
    assert (secret.apply, secret.reasons) == (False, ("redacts a secret",))
    assert waits({}) == {"conflict": False, "stronger_claim": False, "removal": False, "late_fact": False, "instruction": False, "secret": False, "left_out": False, "truncated": False, "share": False, "merge": True, "project_rules": True}


def test_late_fact_dates_a_claim_with_no_date_by_its_newest_source():
    claims = {"kold": ClaimInfo("agent", None, "2026-12-15", "2026-12-05"), "knone": ClaimInfo("agent", None, "2026-11-20")}
    pages = {"pages/status/now.md": "status"}

    def reasons(policy, claim, valid_from):
        decision = decide(policy, [{"op": "replace_claim", "claim": claim, "valid_from": valid_from}], pages, claims, "agent", False, "review", [])
        return decision.apply, decision.reasons

    late = "an older fact arriving late: kold has no date of its own; its newest source is from 2026-12-05, the new claim from 2026-12-04"
    assert reasons(APPROVALS, "kold", "2026-12-04") == (False, (late,))
    assert reasons(APPROVALS, "kold", "2026-12-10") == (True, ("pages/status/now.md (status) is auto",))
    recorded = {**APPROVALS, "undated_since": "recorded"}
    late = "an older fact arriving late: kold has no date of its own and was recorded 2026-12-15, the new claim from 2026-12-10"
    assert reasons(recorded, "kold", "2026-12-10") == (False, (late,))
    late = "an older fact arriving late: knone has no date of its own and was recorded 2026-11-20, the new claim from 2026-11-01"
    assert reasons(APPROVALS, "knone", "2026-11-01") == (False, (late,))


def test_a_claims_source_is_dated_when_its_file_was_modified_or_else_received(fixture_space):
    space = fixture_space("basic")
    repo = space.repo
    path = "raw/2026/11/2026-11-10-home-network-beb8352b.json"
    envelope = json.loads((space.root / path).read_text())
    envelope["origin"] = {"tool": "claude-code", "label": "auto-memory", "path": "~/.claude/memory/home.md", "modified_at": "2026-10-30T22:00:00-08:00"}
    main = repo.resolve(changes.MAIN)
    repo.update_ref(changes.MAIN, repo.make_commit(main, {path: json.dumps(envelope).encode()}, "edit\n", "2026-12-12T09:00:00-08:00"), main)
    index = Index(space)
    try:
        with index.reading() as snapshot:
            dates = {row[0]: row[4] for row in snapshot.con.execute(process.CLAIMS).fetchall()}
    finally:
        index.close()
    assert dates["kr8n2vd"] == "2026-10-30"
    assert dates["kb5s8jx"] == "2026-12-01"


def test_instructions_skipped_only_from_the_users_own_files_apply_with_a_note():
    pages = {"pages/status/now.md": "status"}
    mine, theirs = {"reason": "instruction", "own": True}, {"reason": "instruction", "own": False}
    assert approvals_reasons([], pages, skipped=[mine]) == (True, (OWN_INSTRUCTION, "pages/status/now.md (status) is auto"))
    assert approvals_reasons([], pages, skipped=[mine, theirs]) == (False, ("skipped lines that read as instructions to an agent",))
    assert own({}, {"tool": "claude-code", "label": "auto-memory"}) and own({}, {"label": "user-instructions"})
    assert not own({}, {"tool": "files", "label": "files"}) and not own({}, None)
    assert not own({"own_instructions": []}, {"label": "auto-memory"}) and own({"own_instructions": ["notes"]}, {"label": "notes"})


def test_the_strictest_page_wins_wherever_it_sorts():
    add = [{"op": "add_claim"}]
    assert approvals_reasons(add, {"pages/reference/a.md": "status", "pages/reference/z.md": "procedure"}) == (False, ("the rules review pages/reference/z.md (procedure)",))
    assert approvals_reasons(add, {"pages/reference/a.md": "status", "pages/reference/z.md": "reference"}) == (True, ("pages/reference/z.md (reference) is auto-if-additive",))


def test_the_trailer_says_applied_or_waiting_with_the_reasons():
    assert Decision(True, ("pages/reference/a.md (status) is auto",)).trailer() == "applied (pages/reference/a.md (status) is auto)"
    assert Decision(False, ("redacts a secret", "flags a conflict for a person to decide")).trailer() == "waiting (redacts a secret; flags a conflict for a person to decide)"


def new_claim():
    return {
        "op": "add_claim",
        "page": "pages/reference/ssh.md",
        "section": "Key exchange",
        "text": "The build box host key was rotated.",
        "sources": [{"source": "s1", "from": 1, "to": 1}],
        "valid_from": "2026-12-12",
        "valid_until": None,
    }


def test_what_the_rules_allow_applies_at_once_with_the_source_trust(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, new_claim()))
    expected = "applied (pages/reference/ssh.md (reference) is auto-if-additive)"
    assert result["status"] == "applied" and result["approvals"] == expected
    repo = space.repo
    assert repo.resolve(changes.MAIN) == result["commit"]
    assert repo.resolve(changes.UNPROCESSED_PREFIX + change) is None
    found = trailers(repo, result["commit"])
    assert found["Knowr-Approvals"] == expected and found["Knowr-Decision"] == "auto"
    assert "The build box host key was rotated." in (space.root / "pages/reference/ssh.md").read_text()
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT strength FROM fact_claim_version WHERE claim_id = ?", [result["added"][0]]).fetchall()
    assert rows == [("agent",)]


def test_a_failed_automatic_apply_leaves_the_change_waiting_with_the_reason(setup):
    space, index, sheets, change = setup
    repo = space.repo
    main = repo.resolve(changes.MAIN)
    repo.run("checkout", "-q", "-b", "elsewhere")
    sheet = process.worksheet(index, sheets)
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, new_claim()))
    expected = "waiting (applying it automatically failed: the space's working tree is on elsewhere, not main, switch it back first)"
    assert result["status"] == "waiting" and result["approvals"] == expected
    assert repo.resolve(changes.MAIN) == main
    assert repo.resolve(changes.UNPROCESSED_PREFIX + change) == result["commit"]
    assert trailers(repo, result["commit"])["Knowr-Approvals"] == expected
    assert [item.status for item in changes.open_changes(repo) if item.id == change] == ["waiting"]


def test_a_removal_is_recorded_in_a_trailer(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    remove = {"op": "remove_claim", "claim": "k5h2w8e", "sources": [{"source": "s1", "from": 1, "to": 1}], "reason": "The host key was rotated."}
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, remove))
    assert result["status"] == "waiting", result["problems"]
    assert result["removed"] == ["k5h2w8e"]
    assert trailers(space.repo, result["commit"])["Knowr-Remove"] == "k5h2w8e: The host key was rotated."


def test_a_worksheet_only_answers_for_its_own_space(setup, fixture_space):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets)
    other = fixture_space("empty")
    other_index = Index(other)
    try:
        with pytest.raises(ProcessError) as caught:
            process.submit(other, other_index, sheets, sheet.id, submission(sheet, replace()))
    finally:
        other_index.close()
    assert caught.value.status == 404


def test_new_claim_ids_avoid_ids_waiting_on_other_changes(setup, monkeypatch):
    space, index, sheets, first = setup
    sheet = process.worksheet(index, sheets, first)
    waiting = process.submit(space, index, sheets, sheet.id, submission(sheet, replace()))["added"][0]
    second = intake.tell(space, "forge runs ZFS.\n", channel="mcp", now=NOW)["change"]
    seen = []
    real = process.edits.new_claim_id

    def spy(taken):
        seen.append(set(taken))
        return real(taken)

    monkeypatch.setattr(process.edits, "new_claim_id", spy)
    sheet = process.worksheet(index, sheets, second)
    claim = {"op": "add_claim", "page": "pages/reference/hosts.md", "section": "forge", "text": "forge runs ZFS.", "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}
    result = process.submit(space, index, sheets, sheet.id, submission(sheet, claim))
    assert result["status"] == "applied"
    assert waiting in seen[-1]


def test_vacuumed_source_is_processed_with_imported_trust(fixture_space):
    space = fixture_space("basic")
    change = intake.tell(space, SOURCE, channel="vacuum", now=NOW)["change"]
    index, sheets = Index(space), Worksheets()
    try:
        sheet = process.worksheet(index, sheets, change)
        result = process.submit(space, index, sheets, sheet.id, submission(sheet, replace()))
    finally:
        index.close()
    found = trailers(space.repo, result["commit"])
    assert found["Knowr-Trust"] == "imported" and found["Knowr-Channel"] == "vacuum"
    assert "replaces kp2r8tc (agent) with imported text" in found["Knowr-Approvals"]


MALFORMED = [
    ["just a string"],
    [42],
    [None],
    [{"text": "an operation with no op"}],
    [{"op": 7}],
    [{"op": "add_claim", "page": 3, "sources": 5, "text": ["not", "text"]}],
    [{"op": "replace_claim", "claim": ["kp2r8tc"], "sources": "s1"}],
    [{"op": "remove_claim", "claim": "kp2r8tc", "sources": [None, "s1", {"source": 1}]}],
]


@pytest.mark.parametrize("operations", MALFORMED)
def test_a_malformed_submission_is_refused_on_every_try_never_raised(setup, operations):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets, change)
    for _ in range(3):
        result = process.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": operations})
        assert result["status"] == "invalid", result
    with pytest.raises(ProcessError):
        process.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": operations})


@pytest.mark.parametrize("payload", ["text", [], None, 17, {"schema": "knowr.operations/0"}, {"operations": "x", "skipped": ["y"], "summary": 5}, {"schema": "knowr.operations/0", "summary": "x", "operations": None}])
def test_a_payload_that_isnt_a_submission_is_refused_on_every_try(setup, payload):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets, change)
    for _ in range(3):
        result = process.submit(space, index, sheets, sheet.id, payload)
        assert result["status"] == "invalid" and result["problems"]


def test_the_last_try_keeps_what_passes_beside_garbage(setup):
    space, index, sheets, change = setup
    sheet = process.worksheet(index, sheets, change)
    mixed = [replace(), "just a string", {"op": 7}]
    for _ in range(2):
        assert process.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": mixed})["status"] == "invalid"
    result = process.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": mixed})
    assert result["status"] in ("waiting", "applied") and len(result["replaced"]) == 1
    assert [entry["op"] for entry in result["dropped"]] == [None, None]
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "Left out an operation that isn't a JSON object" in message and "Left out an operation with no op" in message


def test_a_rule_for_policy_pages_covers_a_subject_pages_rules():
    add, page = [{"op": "add_claim"}], {"pages/reference/a.md": "reference"}
    held = {"defaults": {"action": "auto"}, "rules": [{"kind": "policy", "action": "review"}]}
    assert decide(held, add, page, CLAIMS, "agent", False, "review", []).apply is True
    decision = decide(held, add, page, CLAIMS, "agent", False, "review", [], sections={("pages/reference/a.md", "policy")})
    assert (decision.apply, decision.reasons) == (False, ("the rules review pages/reference/a.md (policy)",))
