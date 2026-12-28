"""What would wait for a user settles on its own: conflicts become disputes, users' priority and third sources
settle them, and late facts become history."""

from datetime import datetime, timedelta

import pytest

from knowr import browse, distill, intake, review, settle, waiting
from knowr.claims import CLAIM_INFO
from knowr.index import Index
from knowr.instance import Space
from knowr.pages import parse_page
from knowr.review import ReviewError
from knowr.users import Users
from knowr.worksheets import Worksheets
from tests.test_operations import skip_rest

NOW = datetime.fromisoformat("2026-12-18T10:00:00-08:00")
KEX = "The build box uses sntrup761x25519-sha512 for key exchange.\n"
CLAIM = "The build box uses sntrup761x25519-sha512 for key exchange."
LINE = [{"source": "s1", "from": 1, "to": 1}]


@pytest.fixture
def space(fixture_space):
    space = fixture_space("basic")
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\n")
    space.repo.run("commit", "--quiet", "-am", "apply everything")
    return Space(space.name, space.root, space.cache)


def file(name: str, modified: str) -> dict:
    return {"preset": "claude-code", "label": "auto-memory", "path": f"~/memory/{name}.md", "previous": None, "modified_at": modified}


def distilled(space, text: str, *operations: dict, token: str | None = None, origin: dict | None = None) -> dict:
    receipt = intake.tell(space, text, channel="mcp", sent_by={"token": token} if token else None, origin=origin, now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = distill.worksheet(index, sheets, receipt["change"])
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Key exchange", "operations": list(operations), "skipped": []}
        result = distill.submit(space, index, sheets, sheet.id, skip_rest(sheet, payload))
        assert result["status"] in ("applied", "waiting"), result.get("problems")
        return result
    finally:
        index.close()


def claims(space) -> dict:
    page = parse_page((space.root / "pages" / "reference" / "ssh.md").read_text(), "pages/reference/ssh.md")
    return {claim.id: claim for claim in page.claims}


def conflict(claim_id: str = "kp2r8tc", text: str | None = CLAIM) -> dict:
    return {"op": "flag_conflict", "claims": [claim_id], "text": text, "sources": LINE, "note": "Says another algorithm."}


def ranks(space, **priorities: int) -> None:
    users = Users(space.root.parent.parent / "users.yaml")
    for name, value in priorities.items():
        if users.get(name):
            users.change(name, priority=value)
        else:
            users.add(name, priority=value, member=name)


def test_a_conflict_becomes_a_dispute_that_keeps_both_claims(space):
    result = distilled(space, KEX, conflict())
    assert result["status"] == "applied"
    assert result["approvals"].startswith("applied (a new claim disputes kp2r8tc; ")
    [added] = result["added"]
    now = claims(space)
    assert "kp2r8tc" in now and now[added].footnote.disputes == ("kp2r8tc",)
    assert now[added].text == CLAIM and now[added].section == ("Key exchange",)


def test_the_person_with_the_higher_priority_wins_a_conflict_at_once(space):
    ranks(space, judy=10, bob=-5)
    won = distilled(space, KEX, conflict(), token="judy.claude-code")
    assert won["replaced"] == {"kp2r8tc": won["added"][0]} and won["approvals"].startswith("applied (replaced kp2r8tc: the new claim has more support (11 to 1)")
    lost = distilled(space, KEX.replace("sntrup761x25519-sha512", "diffie-hellman-group14-sha256"), conflict(won["added"][0], CLAIM.replace("sntrup761x25519-sha512", "diffie-hellman-group14-sha256")), token="bob.codex")
    assert lost["added"] == [] and lost["approvals"].startswith("applied (left out a claim disputing ")


@pytest.mark.parametrize("setting, outcome", [("dispute", "disputed"), ("note", "left out"), ("replace", "replaced")])
def test_a_lower_priority_change_follows_the_setting(space, setting, outcome):
    ranks(space, local=10)
    (space.root / ".knowr" / "approvals.yaml").write_text(f"version: 0\ndefaults:\n  action: auto\ndisputes:\n  lower_priority: {setting}\n  lead: 20\n")
    space.repo.run("commit", "--quiet", "-am", "lower priority setting")
    change = {"op": "replace_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "It changed.", "valid_from": None}
    result = distilled(space, KEX, change, token="bob.codex")
    now = claims(space)
    if outcome == "disputed":
        assert "kp2r8tc" in now and now[result["added"][0]].footnote.disputes == ("kp2r8tc",)
    elif outcome == "left out":
        assert result["added"] == [] and "kp2r8tc" in now
    else:
        assert result["replaced"] == {"kp2r8tc": result["added"][0]} and "kp2r8tc" not in now


def test_a_disputing_claim_keeps_the_day_it_ends(space):
    older = {"op": "replace_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "Older setup.", "valid_from": "2025-06-01", "valid_until": "2025-09-01"}
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\nlate_facts: dispute\n")
    space.repo.run("commit", "--quiet", "-am", "dispute late facts")
    [added] = distilled(space, KEX, older)["added"]
    assert claims(space)[added].footnote.valid_until == "2025-09-01"


def test_a_third_member_settles_a_dispute(space):
    disputed = distilled(space, KEX, conflict(), token="bob.codex")["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    result = distilled(space, "Confirmed: " + KEX, backed, token="carol.codex")
    now = claims(space)
    assert "kp2r8tc" not in now and now[disputed].footnote.disputes == ()
    assert result["removed"] == ["kp2r8tc"]
    assert "settled a dispute" in result["approvals"]


def test_a_late_fact_is_kept_as_history(space):
    older = {"op": "replace_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "Older setup.", "valid_from": "2025-06-01"}
    result = distilled(space, KEX, older)
    now = claims(space)
    [kept] = result["added"]
    assert "kp2r8tc" in now and now[kept].footnote.valid_from == "2025-06-01" and now[kept].footnote.valid_until == "2026-11-02"
    assert result["approvals"].startswith("applied (kept an older fact about kp2r8tc as history, until 2026-11-02; ")


NEW = {"op": "replace_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "Changed.", "valid_from": None}


def from_a_newer_file(space) -> str:
    """Replaces the fixture's claim with one from a file modified on December 13."""
    text = "The build box uses mlkem768x25519-sha256 for key exchange."
    [added] = distilled(space, text + "\n", {**NEW, "text": text}, origin=file("new", "2026-12-13T10:02:49-08:00"))["added"]
    return added


@pytest.mark.parametrize("valid_from", [None, "2026-12-14"])
def test_an_older_file_doesnt_replace_or_remove_a_claim_from_a_newer_one(space, valid_from):
    kept = from_a_newer_file(space)
    older = file("old", "2026-11-08T01:42:24-08:00")
    result = distilled(space, KEX, {**NEW, "claim": kept, "valid_from": valid_from}, origin=older)
    assert result["added"] == [] and kept in claims(space)
    assert f"left out a change to {kept}: this source is from 2026-11-08, and the claim's is newer, from 2026-12-13" in result["approvals"]
    result = distilled(space, KEX + "It changed.\n", {"op": "remove_claim", "claim": kept, "sources": LINE, "reason": "Gone."}, origin=older)
    assert f"left out removing {kept}: " in result["approvals"] and kept in claims(space)


@pytest.mark.parametrize("origin", [None, file("newest", "2026-12-13T18:02:50Z"), file("same", "2026-12-13T18:02:49Z")])
def test_a_source_thats_newer_or_as_new_replaces_a_claim(space, origin):
    kept = from_a_newer_file(space)
    [added] = distilled(space, KEX, {**NEW, "claim": kept}, origin=origin)["added"]
    assert kept not in claims(space) and claims(space)[added].text == CLAIM


def test_an_older_files_change_is_a_dispute_the_newer_file_wins_when_late_facts_say_so(space):
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\nlate_facts: dispute\n")
    space.repo.run("commit", "--quiet", "-am", "dispute late facts")
    kept = from_a_newer_file(space)
    [added] = distilled(space, KEX, {**NEW, "claim": kept}, origin=file("old", "2026-11-08T01:42:24-08:00"))["added"]
    assert claims(space)[added].footnote.disputes == (kept,)
    index = Index(space)
    try:
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2))[0]["kept"] == [kept]
    finally:
        index.close()
    assert kept in claims(space) and added not in claims(space)
    assert "so the claim with the newer source stays" in space.repo.run("log", "-1", "--format=%B", "main")


def test_a_claim_replaced_in_a_change_isnt_disputed_by_it(space):
    other = {**conflict(), "text": "The build box uses sntrup761x25519-sha512."}
    result = distilled(space, KEX, {**NEW, "text": CLAIM}, other)
    now = claims(space)
    assert "kp2r8tc" not in now and len(result["added"]) == 2
    assert all(now[added].footnote.disputes == () for added in result["added"])


def test_a_dispute_with_a_claim_thats_gone_ends_at_once_and_isnt_shown(space):
    disputed = distilled(space, KEX, conflict())["added"][0]
    distilled(space, KEX + "Replaced.\n", NEW)
    assert claims(space)[disputed].footnote.disputes == ("kp2r8tc",)
    index = Index(space)
    try:
        assert browse.disputes(space, index) == [] and browse.overview(space, index)["disputes"] == 0
        over: dict[str, str] = {}
        assert settle.settle_disputes(space, index, over=over) == [] and over == {disputed: "pages/reference/ssh.md"}
        message = space.repo.run("log", "-1", "--format=%B", "main")
        assert f"{disputed} no longer disputes kp2r8tc, which is gone" in message and "Knowr-Remove" not in message
        assert claims(space)[disputed].footnote.disputes == () and claims(space)[disputed].text == CLAIM
        before = space.repo.run("rev-parse", "main")
        settle.settle_disputes(space, index)
        assert space.repo.run("rev-parse", "main") == before
    finally:
        index.close()


def test_a_conflict_set_to_wait_is_left_for_a_person(space):
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\nwait:\n  conflict: true\n")
    space.repo.run("commit", "--quiet", "-am", "hold conflicts")
    result = distilled(space, KEX, conflict())
    assert (result["status"], result["added"]) == ("waiting", [])


def test_time_settles_a_dispute_for_the_newer_claim(space):
    disputed = distilled(space, KEX, conflict())["added"][0]
    index = Index(space)
    try:
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(hours=1)) == []
        later = datetime.now().astimezone() + timedelta(days=2)
        [done] = settle.settle_disputes(space, index, later)
        assert (done["kept"], done["removed"], done["pages"]) == ([disputed], ["kp2r8tc"], ["pages/reference/ssh.md"])
    finally:
        index.close()
    now = claims(space)
    assert "kp2r8tc" not in now and now[disputed].footnote.disputes == ()
    message = space.repo.run("log", "-1", "--format=%B", "main")
    assert message.startswith(f"Settled a dispute: kept one claim, removed one\n\nKnowr-Change: {done['change']}\n")
    assert f"Knowr-Settled: {disputed} pages/reference/ssh.md\n" in message
    assert f"Knowr-Remove: kp2r8tc: lost a dispute with {disputed}: nothing settled it within 1d, so the claim with the newer source stays\n" in message


def test_a_waiting_change_applies_once_it_is_past_apply_after(space):
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\nwait:\n  conflict: true\napply_after: 6h\n")
    space.repo.run("commit", "--quiet", "-am", "hold conflicts")
    held = distilled(space, KEX, conflict())
    assert held["status"] == "waiting"
    assert waiting.expire(space, datetime.now().astimezone() + timedelta(hours=1)) == []
    [expired] = waiting.expire(space, datetime.now().astimezone() + timedelta(hours=7))
    assert (expired["change"], expired["status"]) == (held["change"], "applied")
    assert expired["now"] == "applied (waited past apply_after (6h); flags a conflict for a person to decide)"
    assert space.repo.resolve(f"refs/heads/knowr/c/{held['change']}") is None


def test_the_owners_own_tokens_count_as_one_member_however_many_sources_a_side_has(space):
    old = {"op": "add_source", "claim": "kp2r8tc", "sources": LINE}
    distilled(space, "Checked again: the build box uses curve25519-sha256 for key exchange.\n", old)
    [disputed] = distilled(space, KEX, conflict(), token="codex")["added"]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    assert distilled(space, "Again: " + KEX, backed)["removed"] == [] and {"kp2r8tc", disputed} <= set(claims(space))


def test_a_member_cant_settle_their_own_dispute_by_telling_again(space):
    disputed = distilled(space, KEX, conflict(), token="bob.codex")["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    again = distilled(space, "Again: " + KEX, backed, token="bob.laptop")
    assert again["removed"] == [] and {"kp2r8tc", disputed} <= set(claims(space))
    other = distilled(space, "Carol confirms: " + KEX, backed, token="carol.claude-code")
    assert other["removed"] == ["kp2r8tc"] and "kp2r8tc" not in claims(space)


def test_someone_already_behind_a_side_cant_settle_it(space):
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\ndisputes:\n  lead: 2\n")
    space.repo.run("commit", "--quiet", "-am", "a lead of 2")
    old = {"op": "add_source", "claim": "kp2r8tc", "sources": LINE}
    distilled(space, "Carol checked: the build box uses curve25519-sha256 for key exchange.\n", old, token="carol.claude-code")
    disputed = distilled(space, KEX, conflict(), token="bob.codex")["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    carol = distilled(space, "Carol again: " + KEX, backed, token="carol.laptop")
    assert carol["removed"] == [] and {"kp2r8tc", disputed} <= set(claims(space))
    dave = distilled(space, "Dave confirms: " + KEX, backed, token="dave.codex")
    assert dave["removed"] == []
    erin = distilled(space, "Erin confirms: " + KEX, backed, token="erin.codex")
    assert erin["removed"] == ["kp2r8tc"]


def test_support_decides_a_dispute_that_time_settles(space):
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\ndisputes:\n  lead: 5\n")
    space.repo.run("commit", "--quiet", "-am", "a lead of 5")
    old = {"op": "add_source", "claim": "kp2r8tc", "sources": LINE}
    distilled(space, "Carol checked: the build box uses curve25519-sha256 for key exchange.\n", old, token="carol.claude-code")
    disputed = distilled(space, KEX, conflict(), token="bob.codex")["added"][0]
    index = Index(space)
    try:
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2))[0]["removed"] == [disputed]
    finally:
        index.close()
    message = space.repo.run("log", "-1", "--format=%B", "main")
    assert f"Knowr-Remove: {disputed}: lost a dispute with kp2r8tc: nothing settled it within 1d, so the claim with more support stays\n" in message


def choice(sides: list[str], *remove: str) -> tuple[list[str], list[str]]:
    """What a person keeps and removes of a dispute's claims."""
    return [side for side in sides if side not in remove], list(remove)


@pytest.mark.parametrize("side, summary", [
    ("new", "kept one claim, removed one"), ("old", "kept one claim, removed one"), ("all", "kept both claims"), ("none", "removed both claims"),
])  # fmt: skip
def test_a_person_settles_a_dispute(space, side, summary):
    disputed = distilled(space, KEX, conflict())["added"][0]
    keep, remove = choice([disputed, "kp2r8tc"], *{"new": ["kp2r8tc"], "old": [disputed], "all": [], "none": [disputed, "kp2r8tc"]}[side])
    index = Index(space)
    try:
        result = settle.decide(space, index, disputed, keep, remove, "owner", "I checked\nthe box")
        now = claims(space)
        assert {"kp2r8tc", disputed} - set(now) == set(result["removed"]) == set(remove)
        assert all(claim.footnote.disputes == () for claim in now.values())
        message = space.repo.run("log", "-1", "--format=%B")
        assert message.startswith(f"Settled a dispute: {summary}\n") and "Knowr-Decision: settled by owner: I checked the box" in message
        with pytest.raises(ReviewError) as again:
            settle.decide(space, index, disputed, keep, remove, "owner")
        assert again.value.status == 409
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2)) == []
    finally:
        index.close()


def between_three(space) -> tuple[str, str, str]:
    """A new claim in dispute with two others, which aren't in dispute with each other."""
    first, second = list(claims(space))[:2]
    [disputed] = distilled(space, KEX, {**conflict(first), "claims": [first, second]})["added"]
    assert claims(space)[disputed].footnote.disputes == (first, second)
    return disputed, first, second


@pytest.mark.parametrize("remove, reopened", [
    ((), (1, 2)), ((0,), ()), ((1,), ()), ((2,), ()), ((0, 1), (1,)), ((1, 2), ()), ((0, 1, 2), (1, 2)),
])  # fmt: skip
def test_a_dispute_between_three_settles_as_chosen_and_undoes(space, remove, reopened):
    sides = between_three(space)
    before = {claim_id: claim.text for claim_id, claim in claims(space).items()}
    gone = [sides[number] for number in remove]
    index = Index(space)
    try:
        done = settle.decide(space, index, sides[0], *choice(list(sides), *gone), "owner")
        now = claims(space)
        assert set(before) - set(now) == set(gone) and all(claim.footnote.disputes == () for claim in now.values())
        listed = review.recent(space.repo, space.senders, NOW)[0]
        assert listed["kept"] == [before[side] for side in sides if side not in gone] and listed["counts"].get("remove_claim", 0) == len(gone)
        assert review.detail(space.repo, done["change"])["settled"] is True
        assert review.undo(space, done["change"], "owner", "Not sure yet.")["kept"] == []
        now = claims(space)
        assert {claim_id: claim.text for claim_id, claim in now.items()} == before
        assert now[sides[0]].footnote.disputes == tuple(sides[number] for number in reopened)
    finally:
        index.close()


@pytest.mark.parametrize("side", ["time", "new", "old", "all", "none"])
def test_a_settled_dispute_is_listed_shown_and_undone(space, side):
    disputed = distilled(space, KEX, conflict())["added"][0]
    before = {claim_id: claim.text for claim_id, claim in claims(space).items()}
    index = Index(space)
    try:
        if side == "time":
            [done] = settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2))
        else:
            remove = {"new": ["kp2r8tc"], "old": [disputed], "all": [], "none": [disputed, "kp2r8tc"]}[side]
            done = settle.decide(space, index, disputed, *choice([disputed, "kp2r8tc"], *remove), "owner")
        listed = review.recent(space.repo, space.senders, NOW)[0]
        assert (listed["change"], listed["sources"], listed["kept"]) == (done["change"], [], [before[claim] for claim in done["kept"]])
        assert listed["decision"] == ("auto" if side == "time" else "settled by owner")
        assert listed["counts"] == {"settle_dispute": 1, **({"remove_claim": len(done["removed"])} if side != "all" else {})}
        shown = review.detail(space.repo, done["change"])
        found = {claim["text"]: claim["change"] for page in shown["pages"] for claim in page["claims"]}
        assert found == {**{before[claim]: "kept" for claim in done["kept"]}, **{before[claim]: "removed" for claim in done["removed"]}}
        assert (shown["status"], shown["settled"], shown["sources"], shown["notes"]) == ("applied", True, [], [])
        with pytest.raises(ReviewError) as refused:
            review.undo(space, done["change"], "owner", "Again.", redo=True)
        assert refused.value.status == 409
        assert review.undo(space, done["change"], "owner", "Both are true.")["kept"] == []
        now = claims(space)
        assert {claim_id: claim.text for claim_id, claim in now.items()} == before
        assert now[disputed].footnote.disputes == (("kp2r8tc",) if side in ("all", "none") else ())
        index.refresh()
        assert len(browse.disputes(space, index)) == (side in ("all", "none"))
        assert review.detail(space.repo, done["change"])["status"] == "undone"
    finally:
        index.close()


def test_two_disputes_settled_at_once_are_undone_apart(space):
    first, second = list(claims(space))[:2]
    text = "The build box takes keys only."
    one = distilled(space, KEX, conflict(first))["added"][0]
    two = distilled(space, text + "\n", conflict(second, text))["added"][0]
    index = Index(space)
    try:
        done = settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2))
        assert sorted((item["kept"], item["removed"]) for item in done) == sorted([([one], [first]), ([two], [second])])
        assert not {first, second} & set(claims(space))
        [undone] = [item["change"] for item in done if item["removed"] == [first]]
        review.undo(space, undone, "owner", "Both are true.")
        assert first in claims(space) and second not in claims(space)
        assert [bool(item["undone"]) for item in review.recent(space.repo, space.senders, NOW) if item["kept"]].count(True) == 1
    finally:
        index.close()


def test_settling_refuses_choices_that_dont_match_the_dispute(space):
    disputed = distilled(space, KEX, conflict())["added"][0]
    index = Index(space)
    try:
        for claim, keep, remove, status in (
            (disputed, [disputed], [], 409),
            (disputed, [disputed, "kp2r8tc"], ["k3m8q2d"], 409),
            (disputed, [disputed, "kp2r8tc"], [disputed], 400),
            ("kp2r8tc", [disputed, "kp2r8tc"], [], 409),
            ("k000000", ["k000000"], [], 409),
        ):
            with pytest.raises(ReviewError) as refused:
                settle.decide(space, index, claim, keep, remove, "owner")
            assert refused.value.status == status
    finally:
        index.close()
    assert claims(space)[disputed].footnote.disputes == ("kp2r8tc",)


HOSTS = "pages/reference/hosts.md"
SSH_NOTES = "raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md"


def hosts(space) -> dict:
    return {claim.id: claim for claim in parse_page((space.root / HOSTS).read_text(), HOSTS).claims}


def move(space, claim_id: str, place: str, text: str, **kwargs) -> str:
    """Tells knowr that forge moved, replaces its claim with the text, and returns the new claim's ID."""
    operation = {"op": "replace_claim", "claim": claim_id, "text": text, "sources": LINE, "reason": f"Moved to the {place}.", "valid_from": None}
    return distilled(space, f"forge moved to the {place}.\n", operation, **kwargs)["added"][0]


def test_a_replacement_cites_the_old_source_for_what_it_keeps_and_never_gathers_more(space):
    first = move(space, "kf9a3c7", "garage", "forge is the build box, an Ubuntu 24.04 server in the garage.")
    kept = hosts(space)[first].footnote.keeps
    assert kept and {source.path for source in kept} == {SSH_NOTES}
    second = move(space, first, "attic", "forge is the build box, an Ubuntu 24.04 server in the attic.")
    footnote = hosts(space)[second].footnote
    assert footnote.keeps == kept and len(footnote.sources) == 1
    third = move(space, second, "shed", "forge moved to the shed.")
    assert hosts(space)[third].footnote.keeps == ()


def test_a_kept_warning_with_no_checkable_words_is_traced_too(space):
    line = "Never unplug the shelf fan while the disks are still spinning."
    added = {"op": "add_claim", "page": HOSTS, "section": "vault", "text": f"The shelf fan is loud. {line}", "sources": LINE, "valid_from": None, "valid_until": None}
    [old] = distilled(space, f"The shelf fan is loud. {line}\n", added)["added"]
    [source] = hosts(space)[old].footnote.sources
    quieter = {"op": "replace_claim", "claim": old, "text": f"The shelf fan is silent. {line}", "sources": LINE, "reason": "New fan.", "valid_from": None}
    [new] = distilled(space, "The shelf fan is silent since the swap.\n", quieter)["added"]
    assert hosts(space)[new].footnote.keeps == (source,)


def test_kept_sources_dont_count_as_support_or_date_the_claim(space):
    new = move(space, "kf9a3c7", "garage", "forge is the build box, an Ubuntu 24.04 server in the garage.")
    index = Index(space)
    try:
        with index.reading() as snapshot:
            rows = {row[0]: row for row in snapshot.con.execute(CLAIM_INFO, [[], []]).fetchall()}
            stored = snapshot.con.execute("SELECT raw_path, kept FROM claim_source WHERE claim_id = ? ORDER BY kept", [new]).fetchall()
        shown = browse.claim(index, new)["sources"]
    finally:
        index.close()
    assert [kept for _, kept in stored] == [False] + [True] * (len(stored) - 1) and len(stored) > 1
    assert rows[new][6] == [stored[0][0]] and rows[new][4] == "2026-12-18"
    assert [source["kept"] for source in shown] == [kept for _, kept in stored]


def test_a_replacement_kept_as_history_still_cites_what_it_keeps(space):
    text = "forge is the build box, an Ubuntu 24.04 server in the garage."
    late = {"op": "replace_claim", "claim": "kf9a3c7", "text": text, "sources": LINE, "reason": "It was there first.", "valid_from": "2026-10-01"}
    [history] = distilled(space, "forge was in the garage in October.\n", late)["added"]
    found = hosts(space)
    assert "kf9a3c7" in found and found[history].footnote.valid_until and {source.path for source in found[history].footnote.keeps} == {SSH_NOTES}


def test_a_replacement_that_becomes_a_dispute_still_cites_what_it_keeps(space):
    ranks(space, local=10)
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\ndisputes:\n  lower_priority: dispute\n  lead: 20\n")
    space.repo.run("commit", "--quiet", "-am", "dispute lower priority changes")
    rival = move(space, "kf9a3c7", "attic", "forge is the build box, an Ubuntu 24.04 server in the attic.", token="bob.codex")
    footnote = hosts(space)[rival].footnote
    assert footnote.disputes == ("kf9a3c7",) and {source.path for source in footnote.keeps} == {SSH_NOTES}
