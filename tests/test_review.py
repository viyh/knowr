"""Reviewing proposals: accepting replays them onto main, rejecting moves them aside."""

from datetime import datetime

import pytest

from knowr import digest, intake, proposals, review
from knowr.index import Index
from knowr.review import ReviewError
from knowr.worksheets import Worksheets

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
INPUT = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n"
NEW_TEXT = "The build box uses mlkem768x25519-sha256 for key exchange."


@pytest.fixture
def setup(fixture_space):
    space = fixture_space("basic")
    receipt = intake.tell(space, INPUT, channel="mcp", client="tester", now=NOW)
    index = Index(space)
    yield space, index, receipt["proposal"]
    index.close()


def digested(space, index, proposal):
    sheets = Worksheets()
    sheet = digest.worksheet(index, sheets, proposal)
    operation = {
        "op": "supersede_claim",
        "claim": "kp2r8tc",
        "text": NEW_TEXT,
        "sources": [{"input": "i1", "from": 1, "to": 2}],
        "reason": "The input says the key exchange changed.",
        "valid_from": "2026-12-12",
    }
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Build box key exchange changed", "operations": [operation], "skipped": []}
    return digest.submit(space, index, sheets, sheet.id, payload)


def direct_edit(space, path, old, new):
    file = space.root / path
    file.write_text(file.read_text().replace(old, new))
    space.repo.run("commit", "--quiet", "-am", "a direct edit")


def test_accepting_a_digested_proposal_merges_it_with_the_decision(setup):
    space, index, proposal = setup
    result = digested(space, index, proposal)
    new_id = result["added"][0]
    merged = review.accept(space, proposal, "Sam Example")
    repo = space.repo
    assert repo.resolve(proposals.MAIN) == merged.commit == repo.run("rev-parse", "HEAD").strip()
    assert repo.resolve(proposals.PENDING_PREFIX + proposal) is None
    assert merged.pages == ["pages/ssh.md"]
    assert NEW_TEXT in (space.root / "pages/ssh.md").read_text()
    assert repo.run("status", "--porcelain") == ""
    assert repo.run("log", "-1", "--format=%(trailers:key=Knowr-Decision,valueonly)", merged.commit).strip() == "accepted by Sam Example"
    assert repo.run("log", "-1", "--format=%(trailers:key=Knowr-Decision,valueonly)", f"{merged.commit}^").strip() == ""
    with index.reading() as snapshot:
        rows = snapshot.con.execute("SELECT claim_id, status, strength FROM fact_claim_version WHERE claim_id IN (?, 'kp2r8tc') AND recorded_to IS NULL ORDER BY claim_id", [new_id]).fetchall()
        inputs = snapshot.con.execute("SELECT status FROM raw_input WHERE path LIKE 'raw/2026/12/2026-12-12%'").fetchall()
    assert sorted(rows) == sorted([(new_id, "current", "reviewed"), ("kp2r8tc", "superseded", "agent")])
    assert inputs == [("merged",)]
    assert intake.tell(space, INPUT, channel="mcp", now=NOW)["status"] == "merged"


def test_accepting_an_undigested_proposal_merges_just_the_input(setup):
    space, index, proposal = setup
    merged = review.accept(space, proposal, "owner")
    assert merged.pages == []
    assert space.repo.run("log", "-1", "--format=%(trailers:key=Knowr-Decision,valueonly)", merged.commit).strip() == "accepted by owner"
    [raw] = [path for path in space.repo.run("ls-tree", "-r", "--name-only", merged.commit, "raw/2026/12/").split() if "2026-12-12" in path and path.endswith(".md")]
    assert proposals.merged_from(space.repo, raw) == proposal


def test_accepting_after_main_moved_replays_the_commits(setup):
    space, index, proposal = setup
    result = digested(space, index, proposal)
    direct_edit(space, "pages/hosts.md", "# Hosts", "# Hosts and boxes")
    edited = space.repo.resolve(proposals.MAIN)
    merged = review.accept(space, proposal, "owner")
    repo = space.repo
    assert repo.run("rev-parse", f"{merged.commit}~2").strip() == edited
    assert "# Hosts and boxes" in (space.root / "pages/hosts.md").read_text()
    assert NEW_TEXT in (space.root / "pages/ssh.md").read_text()
    for old, new in ((result["commit"], merged.commit), (f"{result['commit']}^", f"{merged.commit}^")):
        assert repo.run("log", "-1", "--format=%aI%n%s", old) == repo.run("log", "-1", "--format=%aI%n%s", new)


def test_a_conflict_with_main_leaves_everything_as_it_was(setup):
    space, index, proposal = setup
    result = digested(space, index, proposal)
    direct_edit(space, "pages/ssh.md", "curve25519-sha256 for key exchange", "sntrup761x25519-sha512 for key exchange")
    main = space.repo.resolve(proposals.MAIN)
    with pytest.raises(ReviewError) as caught:
        review.accept(space, proposal, "owner")
    assert caught.value.status == 409 and "conflicts with changes on main" in caught.value.message
    assert space.repo.resolve(proposals.MAIN) == main
    assert space.repo.resolve(proposals.PENDING_PREFIX + proposal) == result["commit"]


def test_local_changes_in_the_way_stop_the_merge(setup):
    space, index, proposal = setup
    result = digested(space, index, proposal)
    main = space.repo.resolve(proposals.MAIN)
    page = space.root / "pages/ssh.md"
    page.write_text(page.read_text() + "\nA local note.\n")
    with pytest.raises(ReviewError) as caught:
        review.accept(space, proposal, "owner")
    assert caught.value.status == 409 and "local changes" in caught.value.message
    assert space.repo.resolve(proposals.MAIN) == main
    assert space.repo.resolve(proposals.PENDING_PREFIX + proposal) == result["commit"]
    assert page.read_text().endswith("A local note.\n")


def test_unrelated_local_changes_are_left_alone(setup):
    space, index, proposal = setup
    digested(space, index, proposal)
    hosts = space.root / "pages/hosts.md"
    hosts.write_text(hosts.read_text() + "\nA local note.\n")
    review.accept(space, proposal, "owner")
    assert hosts.read_text().endswith("A local note.\n")
    assert NEW_TEXT in (space.root / "pages/ssh.md").read_text()


def test_the_working_tree_must_be_on_main(setup):
    space, index, proposal = setup
    space.repo.run("checkout", "--quiet", "-b", "elsewhere")
    with pytest.raises(ReviewError) as caught:
        review.accept(space, proposal, "owner")
    assert "on elsewhere, not main" in caught.value.message


def test_a_proposal_that_changed_since_it_was_shown_is_refused(setup):
    space, index, proposal = setup
    shown = space.repo.resolve(proposals.PENDING_PREFIX + proposal)
    digested(space, index, proposal)
    for action in (lambda: review.accept(space, proposal, "owner", shown), lambda: review.reject(space, proposal, "owner", "No.", shown)):
        with pytest.raises(ReviewError) as caught:
            action()
        assert caught.value.status == 409
    with pytest.raises(ReviewError) as caught:
        review.accept(space, "pzzzzzzzz", "owner")
    assert caught.value.status == 404
    with pytest.raises(ReviewError) as caught:
        review.accept(space, "../main", "owner")
    assert caught.value.status == 400


def test_rejecting_moves_the_branch_aside_with_the_reason(setup):
    space, index, proposal = setup
    result = digested(space, index, proposal)
    main = space.repo.resolve(proposals.MAIN)
    commit = review.reject(space, proposal, "Sam Example", "Wrong box;\nthat was the NAS.")
    repo = space.repo
    assert repo.resolve(proposals.PENDING_PREFIX + proposal) is None
    assert repo.resolve(proposals.REJECTED_PREFIX + proposal) == commit
    assert repo.run("rev-parse", f"{commit}^").strip() == result["commit"]
    assert repo.run("diff", "--name-only", result["commit"], commit) == ""
    assert repo.run("log", "-1", "--format=%(trailers:key=Knowr-Decision,valueonly)", commit).strip() == "rejected by Sam Example: Wrong box; that was the NAS."
    assert repo.resolve(proposals.MAIN) == main
    with index.reading() as snapshot:
        assert snapshot.con.execute("SELECT count(*) FROM raw_input WHERE path LIKE 'raw/2026/12/2026-12-12%'").fetchone() == (0,)
        assert snapshot.con.execute("SELECT count(*) FROM proposal").fetchone() == (0,)
    for reason, message in (("  ", "give a reason"), ("x" * 301, "the most is 300")):
        with pytest.raises(ReviewError) as caught:
            review.reject(space, proposal, "owner", reason)
        assert message in caught.value.message


def test_redo_sends_a_held_proposal_back_to_pending(setup):
    space, index, proposal = setup
    with pytest.raises(ReviewError) as caught:
        review.redo(space, proposal)
    assert "hasn't been digested" in caught.value.message
    result = digested(space, index, proposal)
    previous = review.redo(space, proposal)
    assert previous == space.repo.run("rev-parse", f"{result['commit']}^").strip()
    assert [item.status for item in proposals.open_proposals(space.repo)] == ["pending"]
    assert digest.worksheet(index, Worksheets(), proposal) is not None


def test_summary_and_detail_show_what_a_reviewer_needs(setup):
    space, index, proposal = setup
    [pending] = review.summary(space.repo)
    assert (pending["proposal"], pending["status"], pending["summary"], pending["policy"]) == (proposal, "pending", None, None)
    assert len(pending["inputs"]) == 1
    shown = review.detail(space.repo, proposal)
    assert shown["message"] is None and shown["diff"] == "" and shown["behind"] == 0
    assert shown["inputs"][0]["text"] == INPUT and shown["inputs"][0]["client"] == "tester" and shown["inputs"][0]["redacted"] is False
    digested(space, index, proposal)
    direct_edit(space, "pages/hosts.md", "# Hosts", "# Hosts and boxes")
    [held] = review.summary(space.repo)
    assert (held["status"], held["summary"]) == ("held", "Build box key exchange changed")
    assert held["policy"].startswith("held (")
    shown = review.detail(space.repo, proposal)
    assert shown["status"] == "held" and shown["behind"] == 1
    assert shown["message"].startswith("Build box key exchange changed\n\nKnowr-Input: sha256:")
    assert f"+- {NEW_TEXT}" in shown["diff"] and "diff --git a/raw" not in shown["diff"]


def test_as_of_shows_claims_as_they_stood_and_what_became_of_them(setup):
    from datetime import UTC

    from knowr.ask import AskError, answer

    space, index, proposal = setup
    new_id = digested(space, index, proposal)["added"][0]
    review.accept(space, proposal, "owner")
    today = datetime.now(UTC).date().isoformat()
    before = answer(index, "build box key exchange", as_of="2026-12-01")
    assert before.text.startswith('ask "build box key exchange" --as-of 2026-12-01 (budget ')
    assert f"- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02; superseded by {new_id} on {today}]" in before.text
    assert NEW_TEXT not in before.text
    after = answer(index, "build box key exchange", as_of=today)
    assert f"- {NEW_TEXT} [{new_id}, reviewed, from 2026-12-12]" in after.text and "curve25519" not in after.text
    early = answer(index, None, as_of="2026-11-05")
    assert early.found == 4 and early.text.startswith("ask --as-of 2026-11-05")
    assert answer(index, None, as_of="2026-10-01").text.endswith("No claims then.")
    assert answer(index, "zebra", as_of="2026-11-05").text.endswith("No claims matched then.")
    assert "More: " in answer(index, None, as_of=today, budget=60).text
    for kwargs, message in (
        ({"as_of": "12/01/2026"}, "must be a date"),
        ({"as_of": "2026-12-1"}, "must be a date"),
        ({"as_of": "2026-12-01", "page": "pages/ssh.md"}, "not with page"),
        ({"as_of": "2026-12-01", "map": True}, "not with page or map"),
    ):
        with pytest.raises(AskError) as caught:
            answer(index, "kex" if "map" in kwargs else None, **kwargs)
        assert message in str(caught.value)


def test_detail_lists_each_pages_claims_by_what_happens_to_them(setup):
    space, index, proposal = setup
    sheets = Worksheets()
    sheet = digest.worksheet(index, sheets, proposal)
    cited = [{"input": "i1", "from": 1, "to": 2}]
    operations = [
        {"op": "supersede_claim", "claim": "kp2r8tc", "text": NEW_TEXT, "sources": cited, "reason": "The input says the key exchange changed.", "valid_from": "2026-12-12"},
        {"op": "add_source", "claim": "kf9a3c7", "sources": [{"input": "i1", "from": 1, "to": 1}]},
        {"op": "retract_claim", "claim": "kr8n2vd", "sources": cited, "reason": "pi4 was given away."},
        {"op": "create_page", "page": "pages/keys.md", "kind": "knowledge", "title": "Keys", "sections": ["Exchange"], "keywords": ["kex"]},
        {"op": "add_claim", "page": "pages/keys.md", "section": "Exchange", "text": "KEX is now mlkem768x25519-sha256.", "sources": cited,
         "valid_from": None, "valid_until": None},
    ]  # fmt: skip
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Key exchange changed", "operations": operations, "skipped": []}
    assert digest.submit(space, index, sheets, sheet.id, payload)["status"] == "held"
    shown = review.detail(space.repo, proposal)
    assert shown["summary"] == "Key exchange changed" and shown["reasons"] and not shown["reasons"][0].startswith("held")
    raw = shown["inputs"][0]["path"]
    pages = {page["page"]: page for page in shown["changes"]}
    keys = pages["pages/keys.md"]
    assert (keys["status"], keys["kind"], keys["title"], keys["keywords"]) == ("new", "knowledge", "Keys", ["kex"])
    assert [(claim["change"], claim["section"], claim["text"]) for claim in keys["claims"]] == [("added", "Exchange", "KEX is now mlkem768x25519-sha256.")]
    assert keys["claims"][0]["sources"] == [{"path": raw, "from": 1, "to": 2}]
    changes = {claim["change"]: claim for page in shown["changes"] for claim in page["claims"]}
    assert changes["replaced"]["text"] == NEW_TEXT and changes["replaced"]["reason"] == "The input says the key exchange changed."
    assert changes["replaced"]["was"] and changes["replaced"]["valid_from"] == "2026-12-12"
    assert changes["sourced"]["text"].startswith("forge is the build box") and changes["sourced"]["sources"] == [{"path": raw, "from": 1, "to": 1}]
    assert changes["removed"]["text"] == "pi4 is a spare test box." and changes["removed"]["reason"] == "pi4 was given away."
    assert sorted(changes) == ["added", "removed", "replaced", "sourced"]
