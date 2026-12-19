"""Digesting a proposal: worksheet out, operations in, a page commit on the proposal's branch."""

import json
from datetime import datetime

import pytest

from knowr import digest, intake, proposals
from knowr.digest import DigestError
from knowr.git import GitError
from knowr.index import Index
from knowr.policy import OWN_INSTRUCTION, ClaimInfo, Decision, decide, holds, own
from knowr.worksheets import Worksheets, envelope_path

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
INPUT = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\nOld password was hunter2.\n"


@pytest.fixture
def setup(fixture_space):
    space = fixture_space("basic")
    receipt = intake.tell(space, INPUT, channel="mcp", client="tester", now=NOW)
    index = Index(space)
    yield space, index, Worksheets(), receipt["proposal"]
    index.close()


def supersede():
    return {
        "op": "supersede_claim",
        "claim": "kp2r8tc",
        "text": "The build box uses mlkem768x25519-sha256 for key exchange.",
        "sources": [{"input": "i1", "from": 1, "to": 2}],
        "reason": "The input says the key exchange changed.",
        "valid_from": "2026-12-12",
    }


def submission(sheet, *operations, skipped=()):
    return {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Build box key exchange changed", "operations": list(operations), "skipped": list(skipped)}


def trailers(repo, commit):
    return dict(line.split(": ", 1) for line in repo.run("log", "-1", "--format=%(trailers:only,unfold)", commit).splitlines() if line)


def test_a_valid_submission_adds_a_page_commit_and_holds_the_proposal(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    assert sheet.proposal == proposal
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()), agent="gemma4:26b")
    assert result["status"] == "held"
    assert result["superseded"] == {"kp2r8tc": result["added"][0]}
    repo = space.repo
    head = repo.resolve(proposals.PENDING_PREFIX + proposal)
    assert head == result["commit"]
    assert repo.run("rev-parse", f"{head}^").strip() == sheet.head
    found = trailers(repo, head)
    assert found["Knowr-Worksheet"] == sheet.id
    assert found["Knowr-Base"] == sheet.base
    assert found["Knowr-Channel"] == "mcp (tester)"
    assert found["Knowr-Trust"] == "agent"
    assert found["Knowr-Agent"] == "gemma4:26b"
    assert found["Knowr-Instructions"] == "interpret/0.4"
    assert found["Knowr-Ops"] == "supersede_claim=1"
    assert found["Knowr-Policy"] == "held (policy merges only additions to pages/ssh.md (knowledge))"
    assert "Knowr-Proposal" not in found
    page = repo.show(head, "pages/ssh.md").decode()
    assert "mlkem768x25519-sha256 for key exchange." in page and "kp2r8tc" in page
    assert [item.status for item in proposals.open_proposals(repo) if item.id == proposal] == ["held"]
    assert repo.show(proposals.MAIN, "pages/ssh.md") == (space.root / "pages/ssh.md").read_bytes()
    assert digest.worksheet(index, sheets) is None


def test_problems_come_back_and_count_against_the_tries(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    bad = {**supersede(), "claim": "kzzzzzz"}
    for left in (2, 1, 0):
        result = digest.submit(space, index, sheets, sheet.id, submission(sheet, bad))
        assert result["status"] == "invalid" and result["tries_left"] == left
        assert result["problems"] == [{"index": 0, "field": "claim", "message": "there's no current claim kzzzzzz"}]
    with pytest.raises(DigestError) as caught:
        digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()))
    assert caught.value.status == 409 and "tries" in caught.value.message
    assert space.repo.resolve(proposals.PENDING_PREFIX + proposal) == sheet.head


def test_the_last_try_keeps_what_passes_and_holds_it_for_review(setup):
    space, index, sheets, _ = setup
    sheet = digest.worksheet(index, sheets)
    unsupported = {
        "op": "add_claim",
        "page": "pages/ssh.md",
        "section": "Key exchange",
        "text": "The build box runs OpenSSH 9.9.",
        "sources": [{"input": "i1", "from": 1, "to": 1}],
        "valid_from": None,
        "valid_until": None,
    }
    secret = {**unsupported, "text": "The old build box password was hunter2.", "sources": [{"input": "i1", "from": 3, "to": 3}]}
    skipped = [{"input": "i1", "from": 3, "to": 3, "reason": "secret", "note": None}]
    payload = submission(sheet, supersede(), unsupported, secret, skipped=skipped)
    for _ in range(2):
        assert digest.submit(space, index, sheets, sheet.id, payload)["status"] == "invalid"
    result = digest.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "held" and len(result["added"]) == 1
    assert [(item["op"], item["page"]) for item in result["dropped"]] == [("add_claim", "pages/ssh.md")] * 2
    assert result["policy"] == "held (left out 2 operations that failed their checks; redacts a secret; policy merges only additions to pages/ssh.md (knowledge))"
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "Left out add_claim pages/ssh.md: The build box runs OpenSSH 9.9. (raw/" in message
    assert "\n  text: not in the cited lines: 9.9 (not in any input)." in message
    assert "Left out add_claim pages/ssh.md: withheld, it touched a secret (" in message
    assert "hunter2" not in message


def test_the_last_try_clears_a_skip_note_that_fails_and_holds_the_rest(setup):
    space, index, sheets, _ = setup
    sheet = digest.worksheet(index, sheets)
    skipped = [{"input": "i1", "from": 3, "to": 3, "reason": "secret", "note": "The password was hunter2."}]
    payload = submission(sheet, supersede(), skipped=skipped)
    for _ in range(2):
        assert digest.submit(space, index, sheets, sheet.id, payload)["status"] == "invalid"
    result = digest.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "held" and result["dropped"] == []
    assert result["policy"] == "held (cleared 1 skip note that failed its checks; redacts a secret; policy merges only additions to pages/ssh.md (knowledge))"
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "#L3-3 as secret\n" in message and "hunter2" not in message


def test_an_unknown_or_stale_worksheet_is_refused(setup):
    space, index, sheets, proposal = setup
    with pytest.raises(DigestError) as caught:
        digest.submit(space, index, sheets, "wnope0000", {})
    assert caught.value.status == 404
    sheet = digest.worksheet(index, sheets)
    again = digest.worksheet(index, sheets, proposal)
    digest.submit(space, index, sheets, again.id, submission(again, supersede()))
    with pytest.raises(DigestError) as caught:
        digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()))
    assert caught.value.status == 409 and "changed or closed" in caught.value.message


def test_a_proposal_behind_main_is_rebuilt_on_the_worksheet_base(setup):
    space, index, sheets, proposal = setup
    repo = space.repo
    old_head = repo.resolve(proposals.PENDING_PREFIX + proposal)
    (space.root / "notes.txt").write_text("unrelated\n")
    repo.run("add", "notes.txt")
    repo.run("commit", "--quiet", "-m", "a direct edit")
    sheet = digest.worksheet(index, sheets)
    assert sheet.base == repo.resolve(proposals.MAIN) and sheet.head == old_head
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()))
    input_commit = repo.run("rev-parse", f"{result['commit']}^").strip()
    assert input_commit != old_head
    assert repo.run("rev-parse", f"{input_commit}^").strip() == sheet.base
    assert repo.run("log", "-1", "--format=%B%aI", input_commit) == repo.run("log", "-1", "--format=%B%aI", old_head)


def test_lines_skipped_as_secret_are_redacted_and_the_input_is_still_a_duplicate(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    path = sheet.inputs["i1"][0]
    original = json.loads(space.repo.show(sheet.head, envelope_path(path)))
    skip = {"input": "i1", "from": 3, "to": 3, "reason": "secret", "note": None}
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede(), skipped=[skip]))
    head = result["commit"]
    text = space.repo.show(head, path).decode()
    assert text == INPUT.replace("Old password was hunter2.", "[redacted: secret]")
    envelope = json.loads(space.repo.show(head, envelope_path(path)))
    assert envelope["redacted_from"] == original["sha256"] and envelope["sha256"] != original["sha256"]
    assert "redacts a secret" in trailers(space.repo, head)["Knowr-Policy"]
    assert "hunter2" not in space.repo.run("log", "-p", "--all", f"{sheet.base}..{head}")
    receipt = intake.tell(space, INPUT, channel="mcp", now=NOW)
    assert receipt["proposal"] == proposal and receipt["input"] == path


@pytest.mark.parametrize("packed", [False, True], ids=["loose", "packed"])
def test_a_redacted_original_is_purged_from_git_and_the_index(setup, packed):
    space, index, sheets, proposal = setup
    repo = space.repo
    ref = proposals.PENDING_PREFIX + proposal
    sheet = digest.worksheet(index, sheets)
    path = sheet.inputs["i1"][0]
    original = repo.tree(sheet.head, [path])[path][1]
    files = (index.path, index.path.with_name(index.path.name + ".wal"))

    def stored() -> bytes:
        return b"".join(file.read_bytes() for file in files if file.exists())

    assert b"hunter2" in stored()
    if packed:
        repo.run("repack", "-a", "-d", "-q")
    skip = {"input": "i1", "from": 3, "to": 3, "reason": "secret", "note": None}
    digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede(), skipped=[skip]))
    for name in (sheet.head, original):
        with pytest.raises(GitError):
            repo.run("cat-file", "-e", name)
    assert sheet.head not in repo.run("reflog", "show", "--format=%H", ref)
    repo.run("fsck", "--no-dangling")
    with index.reading() as snapshot:
        found = snapshot.con.execute("SELECT text FROM doc WHERE kind = 'input' AND raw_path = ? ORDER BY line_from", [path]).fetchall()
    assert [row[0] for row in found] == ["Rotated the build box host key today.", "KEX is now mlkem768x25519-sha256.", "[redacted: secret]"]
    assert b"hunter2" not in stored()


def test_page_paths_may_leave_out_the_pages_folder(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    page = {"op": "create_page", "page": "build/box.md", "kind": "knowledge", "title": "Build box", "sections": ["Keys"], "keywords": None}
    claim = {"op": "add_claim", "page": "build/box.md", "section": "Keys", "text": "The build box host key was rotated.", "sources": [{"input": "i1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, page, claim))
    assert result["status"] == "merged"
    assert space.repo.run("ls-tree", "-r", "--name-only", result["commit"], "--", "pages/build/").split() == ["pages/build/box.md"]


def test_redacting_the_line_a_name_came_from_renames_the_input(fixture_space):
    space = fixture_space("basic")
    receipt = intake.tell(space, "Password hunter2 for the NAS.\nThe NAS runs ZFS.\n", channel="mcp", now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = digest.worksheet(index, sheets)
        old = sheet.inputs["i1"][0]
        assert "hunter2" in old
        skip = {"input": "i1", "from": 1, "to": 1, "reason": "secret", "note": None}
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Nothing durable", "operations": [], "skipped": [skip]}
        result = digest.submit(space, index, sheets, sheet.id, payload)
        files = space.repo.run("ls-tree", "-r", "--name-only", result["commit"], "--", "raw/").split()
        assert old not in files and not any("hunter2" in name for name in files)
        assert any(name.endswith(".md") and "redacted-secret" in name for name in files)
        assert (result["status"], result["policy"]) == ("merged", "merged (redacts a secret; changes no pages)")
    finally:
        index.close()
    assert receipt["proposal"] == result["proposal"]


def test_conflicts_and_skipped_lines_are_described_for_the_reviewer(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    conflict = {"op": "flag_conflict", "claims": ["kp2r8tc"], "text": None, "sources": [{"input": "i1", "from": 2, "to": 2}], "note": "Says the KEX changed,\nbut not when."}
    skip = {"input": "i1", "from": 1, "to": 1, "reason": "not_durable", "note": "a one-off"}
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, conflict, skipped=[skip]))
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    path = sheet.inputs["i1"][0]
    assert message.startswith("Build box key exchange changed\n\nConflict with kp2r8tc: Says the KEX changed, but not when.\n")
    assert f"Skipped {path}#L1-1 as not_durable: a one-off\n" in message
    assert trailers(space.repo, result["commit"])["Knowr-Policy"] == "merged (flags a conflict with no claim to weigh against it; changes no pages)"
    assert result["added"] == []


CLAIMS = {"kreview": ClaimInfo("reviewed", None, "2026-11-02"), "kagent1": ClaimInfo("agent", "2026-11-01", "2026-11-05")}
POLICY = {"version": 0, "defaults": {"action": "review"}, "hold": {"conflict": True, "late_fact": True, "instruction": True}, "rules": [
    {"kind": "status", "action": "auto"},
    {"kind": "knowledge", "action": "auto-if-additive"},
    {"path": "pages/locked/**", "action": "review"},
]}  # fmt: skip


def policy_reasons(operations, pages, trust="agent", vacuum=False, skipped=()):
    decision = decide(POLICY, operations, pages, CLAIMS, trust, vacuum, "review", list(skipped))
    return decision.merge, decision.reasons


def test_policy_rules_per_page_and_across_pages():
    add = [{"op": "add_claim"}]
    assert policy_reasons(add, {"pages/now.md": "status"}) == (True, ("pages/now.md (status) is auto",))
    assert policy_reasons(add, {"pages/a.md": "knowledge"}) == (True, ("pages/a.md (knowledge) is auto-if-additive",))
    change = [{"op": "supersede_claim", "claim": "kagent1", "valid_from": "2026-12-01"}]
    assert policy_reasons(change, {"pages/a.md": "knowledge"}) == (False, ("policy merges only additions to pages/a.md (knowledge)",))
    assert policy_reasons(change, {"pages/now.md": "status"})[0] is True
    assert policy_reasons(add, {"pages/locked/x.md": "status"}) == (False, ("policy reviews pages/locked/x.md (status)",))
    assert policy_reasons(add, {"pages/a.md": "policy"}) == (False, ("policy reviews pages/a.md (policy)",))
    assert policy_reasons(add, {"pages/now.md": "status", "pages/a.md": "process"}) == (False, ("policy reviews pages/a.md (process)",))
    assert policy_reasons([], {}) == (True, ("changes no pages",))


def test_policy_holds_some_changes_whatever_the_rules_say():
    pages = {"pages/now.md": "status"}
    assert policy_reasons([{"op": "flag_conflict"}], pages) == (False, ("flags a conflict for a person to decide",))
    retract = [{"op": "retract_claim", "claim": "kreview"}]
    assert policy_reasons(retract, pages) == (True, ("retracts kreview (reviewed) with agent input", "pages/now.md (status) is auto"))
    weaker = [{"op": "supersede_claim", "claim": "kagent1", "valid_from": "2026-11-02"}]
    assert policy_reasons(weaker, pages, trust="imported") == (True, ("supersedes kagent1 (agent) with imported input", "pages/now.md (status) is auto"))
    late = [{"op": "supersede_claim", "claim": "kagent1", "valid_from": "2026-10-01"}]
    assert policy_reasons(late, pages) == (False, ("an older fact arriving late: kagent1 holds from 2026-11-01, the new claim from 2026-10-01",))
    assert policy_reasons([], pages, skipped=[{"reason": "instruction"}]) == (False, ("skipped lines that read as instructions to an agent",))
    assert policy_reasons([], pages, skipped=[{"reason": "secret"}]) == (True, ("redacts a secret", "pages/now.md (status) is auto"))
    assert policy_reasons([], pages, vacuum=True) == (False, ("the config holds vacuum input for review (tell.vacuum_action)",))


def test_held_replacements_and_retractions():
    claims = {"kmemory": ClaimInfo("reviewed", None, "2026-11-01", None, frozenset({"~/memory/atlas.md"}))}
    files = {"i1": "~/memory/atlas.md", "i2": "~/memory/other.md"}
    pages = {"pages/now.md": "status"}

    def operation(op, ref):
        extra = {"text": "atlas deploys before 15:00.", "valid_from": None} if op == "supersede_claim" else {}
        return [{"op": op, "claim": "kmemory", "sources": [{"input": ref, "from": 1, "to": 1}], "reason": "Changed.", **extra}]

    def reasons(operations, trust="imported"):
        held = {**POLICY, "hold": {"stronger_claim": True, "retraction": True}}
        decision = decide(held, operations, pages, claims, trust, False, "review", [], files)
        return decision.merge, decision.reasons

    assert reasons(operation("supersede_claim", "i1")) == (True, ("pages/now.md (status) is auto",))
    assert reasons(operation("supersede_claim", "i2")) == (False, ("supersedes kmemory (reviewed) with imported input",))
    assert reasons(operation("retract_claim", "i1")) == (False, ("retracts kmemory (reviewed) with imported input",))
    assert reasons(operation("retract_claim", "i1"), trust="reviewed") == (True, ("pages/now.md (status) is auto",))


def test_the_hold_section_switches_each_hold_on_or_off():
    pages = {"pages/now.md": "status"}
    switched = {**POLICY, "hold": {"conflict": False, "secret": True}}
    conflict = decide(switched, [{"op": "flag_conflict"}], pages, CLAIMS, "agent", False, "review", [])
    assert (conflict.merge, conflict.reasons) == (True, ("flags a conflict with no claim to weigh against it", "pages/now.md (status) is auto"))
    secret = decide(switched, [], pages, CLAIMS, "agent", False, "review", [{"reason": "secret"}])
    assert (secret.merge, secret.reasons) == (False, ("redacts a secret",))
    assert holds({}) == {"conflict": False, "stronger_claim": False, "retraction": False, "late_fact": False, "instruction": False, "secret": False, "left_out": False, "truncated": False, "share": False}


def test_late_fact_dates_a_claim_with_no_date_by_its_newest_source():
    claims = {"kold": ClaimInfo("agent", None, "2026-12-15", "2026-12-05"), "knone": ClaimInfo("agent", None, "2026-11-20")}
    pages = {"pages/now.md": "status"}

    def reasons(policy, claim, valid_from):
        decision = decide(policy, [{"op": "supersede_claim", "claim": claim, "valid_from": valid_from}], pages, claims, "agent", False, "review", [])
        return decision.merge, decision.reasons

    late = "an older fact arriving late: kold has no date of its own; its newest source is from 2026-12-05, the new claim from 2026-12-04"
    assert reasons(POLICY, "kold", "2026-12-04") == (False, (late,))
    assert reasons(POLICY, "kold", "2026-12-10") == (True, ("pages/now.md (status) is auto",))
    recorded = {**POLICY, "undated_since": "recorded"}
    late = "an older fact arriving late: kold has no date of its own and was recorded 2026-12-15, the new claim from 2026-12-10"
    assert reasons(recorded, "kold", "2026-12-10") == (False, (late,))
    late = "an older fact arriving late: knone has no date of its own and was recorded 2026-11-20, the new claim from 2026-11-01"
    assert reasons(POLICY, "knone", "2026-11-01") == (False, (late,))


def test_a_claims_source_is_dated_when_its_file_was_modified_or_else_received(fixture_space):
    space = fixture_space("basic")
    repo = space.repo
    path = "raw/2026/11/2026-11-10-home-network-e5820f07.json"
    envelope = json.loads((space.root / path).read_text())
    envelope["origin"] = {"tool": "claude-code", "source": "auto-memory", "path": "~/.claude/memory/home.md", "modified_at": "2026-10-30T22:00:00-08:00"}
    main = repo.resolve(proposals.MAIN)
    repo.update_ref(proposals.MAIN, repo.make_commit(main, {path: json.dumps(envelope).encode()}, "edit\n", "2026-12-12T09:00:00-08:00"), main)
    index = Index(space)
    try:
        with index.reading() as snapshot:
            dates = {row[0]: row[4] for row in snapshot.con.execute(digest.CLAIMS).fetchall()}
    finally:
        index.close()
    assert dates["kr8n2vd"] == "2026-10-30"
    assert dates["kb5s8jx"] == "2026-12-01"


def test_instructions_skipped_only_from_the_users_own_files_merge_with_a_note():
    pages = {"pages/now.md": "status"}
    mine, theirs = {"reason": "instruction", "own": True}, {"reason": "instruction", "own": False}
    assert policy_reasons([], pages, skipped=[mine]) == (True, (OWN_INSTRUCTION, "pages/now.md (status) is auto"))
    assert policy_reasons([], pages, skipped=[mine, theirs]) == (False, ("skipped lines that read as instructions to an agent",))
    assert own({}, {"tool": "claude-code", "source": "auto-memory"}) and own({}, {"source": "user-instructions"})
    assert not own({}, {"tool": "files", "source": "files"}) and not own({}, None)
    assert not own({"own_instructions": []}, {"source": "auto-memory"}) and own({"own_instructions": ["notes"]}, {"source": "notes"})


def test_the_strictest_page_wins_wherever_it_sorts():
    add = [{"op": "add_claim"}]
    assert policy_reasons(add, {"pages/a.md": "status", "pages/z.md": "process"}) == (False, ("policy reviews pages/z.md (process)",))
    assert policy_reasons(add, {"pages/a.md": "status", "pages/z.md": "knowledge"}) == (True, ("pages/z.md (knowledge) is auto-if-additive",))


def test_the_trailer_says_merged_or_held_with_the_reasons():
    assert Decision(True, ("pages/a.md (status) is auto",)).trailer() == "merged (pages/a.md (status) is auto)"
    assert Decision(False, ("redacts a secret", "flags a conflict for a person to decide")).trailer() == "held (redacts a secret; flags a conflict for a person to decide)"


def new_claim():
    return {
        "op": "add_claim",
        "page": "pages/ssh.md",
        "section": "Key exchange",
        "text": "The build box host key was rotated.",
        "sources": [{"input": "i1", "from": 1, "to": 1}],
        "valid_from": "2026-12-12",
        "valid_until": None,
    }


def test_what_policy_allows_merges_at_once_with_the_input_trust(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, new_claim()))
    expected = "merged (pages/ssh.md (knowledge) is auto-if-additive)"
    assert result["status"] == "merged" and result["policy"] == expected
    repo = space.repo
    assert repo.resolve(proposals.MAIN) == result["commit"]
    assert repo.resolve(proposals.PENDING_PREFIX + proposal) is None
    found = trailers(repo, result["commit"])
    assert found["Knowr-Policy"] == expected and found["Knowr-Decision"] == "auto"
    assert "The build box host key was rotated." in (space.root / "pages/ssh.md").read_text()
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT strength FROM fact_claim_version WHERE claim_id = ?", [result["added"][0]]).fetchall()
    assert rows == [("agent",)]


def test_a_failed_automatic_merge_leaves_the_proposal_held_with_the_reason(setup):
    space, index, sheets, proposal = setup
    repo = space.repo
    main = repo.resolve(proposals.MAIN)
    repo.run("checkout", "-q", "-b", "elsewhere")
    sheet = digest.worksheet(index, sheets)
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, new_claim()))
    expected = "held (the automatic merge failed: the space's working tree is on elsewhere, not main; switch it back first)"
    assert result["status"] == "held" and result["policy"] == expected
    assert repo.resolve(proposals.MAIN) == main
    assert repo.resolve(proposals.PENDING_PREFIX + proposal) == result["commit"]
    assert trailers(repo, result["commit"])["Knowr-Policy"] == expected
    assert [item.status for item in proposals.open_proposals(repo) if item.id == proposal] == ["held"]


def test_a_retraction_is_recorded_in_a_trailer(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    retract = {"op": "retract_claim", "claim": "k5h2w8e", "sources": [{"input": "i1", "from": 1, "to": 1}], "reason": "The host key was rotated."}
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, retract))
    assert result["status"] == "held", result["problems"]
    assert result["retracted"] == ["k5h2w8e"]
    assert trailers(space.repo, result["commit"])["Knowr-Retract"] == "k5h2w8e: The host key was rotated."


def test_a_worksheet_only_answers_for_its_own_space(setup, fixture_space):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets)
    other = fixture_space("empty")
    other_index = Index(other)
    try:
        with pytest.raises(DigestError) as caught:
            digest.submit(other, other_index, sheets, sheet.id, submission(sheet, supersede()))
    finally:
        other_index.close()
    assert caught.value.status == 404


def test_new_claim_ids_avoid_ids_waiting_on_other_proposals(setup, monkeypatch):
    space, index, sheets, first = setup
    sheet = digest.worksheet(index, sheets, first)
    waiting = digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()))["added"][0]
    second = intake.tell(space, "forge runs ZFS.\n", channel="mcp", now=NOW)["proposal"]
    seen = []
    real = digest.edits.new_claim_id

    def spy(taken):
        seen.append(set(taken))
        return real(taken)

    monkeypatch.setattr(digest.edits, "new_claim_id", spy)
    sheet = digest.worksheet(index, sheets, second)
    claim = {"op": "add_claim", "page": "pages/hosts.md", "section": "forge", "text": "forge runs ZFS.", "sources": [{"input": "i1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}
    result = digest.submit(space, index, sheets, sheet.id, submission(sheet, claim))
    assert result["status"] == "merged"
    assert waiting in seen[-1]


def test_vacuumed_input_is_digested_with_imported_trust(fixture_space):
    space = fixture_space("basic")
    proposal = intake.tell(space, INPUT, channel="vacuum", now=NOW)["proposal"]
    index, sheets = Index(space), Worksheets()
    try:
        sheet = digest.worksheet(index, sheets, proposal)
        result = digest.submit(space, index, sheets, sheet.id, submission(sheet, supersede()))
    finally:
        index.close()
    found = trailers(space.repo, result["commit"])
    assert found["Knowr-Trust"] == "imported" and found["Knowr-Channel"] == "vacuum"
    assert "supersedes kp2r8tc (agent) with imported input" in found["Knowr-Policy"]


MALFORMED = [
    ["just a string"],
    [42],
    [None],
    [{"text": "an operation with no op"}],
    [{"op": 7}],
    [{"op": "add_claim", "page": 3, "sources": 5, "text": ["not", "text"]}],
    [{"op": "supersede_claim", "claim": ["kp2r8tc"], "sources": "i1"}],
    [{"op": "retract_claim", "claim": "kp2r8tc", "sources": [None, "i1", {"input": 1}]}],
]


@pytest.mark.parametrize("operations", MALFORMED)
def test_a_malformed_submission_is_refused_on_every_try_never_raised(setup, operations):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets, proposal)
    for _ in range(3):
        result = digest.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": operations})
        assert result["status"] == "invalid", result
    with pytest.raises(DigestError):
        digest.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": operations})


@pytest.mark.parametrize("payload", ["text", [], None, 17, {"schema": "knowr.operations/0"}, {"operations": "x", "skipped": ["y"], "summary": 5}, {"schema": "knowr.operations/0", "summary": "x", "operations": None}])
def test_a_payload_that_isnt_a_submission_is_refused_on_every_try(setup, payload):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets, proposal)
    for _ in range(3):
        result = digest.submit(space, index, sheets, sheet.id, payload)
        assert result["status"] == "invalid" and result["problems"]


def test_the_last_try_keeps_what_passes_beside_garbage(setup):
    space, index, sheets, proposal = setup
    sheet = digest.worksheet(index, sheets, proposal)
    mixed = [supersede(), "just a string", {"op": 7}]
    for _ in range(2):
        assert digest.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": mixed})["status"] == "invalid"
    result = digest.submit(space, index, sheets, sheet.id, {**submission(sheet), "operations": mixed})
    assert result["status"] in ("held", "merged") and len(result["superseded"]) == 1
    assert [entry["op"] for entry in result["dropped"]] == [None, None]
    message = space.repo.run("log", "-1", "--format=%B", result["commit"])
    assert "Left out an operation that isn't a JSON object" in message and "Left out an operation with no op" in message
