"""What would wait for a person settles on its own: conflicts become disputes, member priority and third sources
settle them, and late facts become history."""

from datetime import datetime, timedelta

import pytest

from knowr import digest, intake, members, settle
from knowr.index import Index
from knowr.instance import Space
from knowr.pages import parse_page
from knowr.worksheets import Worksheets

NOW = datetime.fromisoformat("2026-12-18T10:00:00-08:00")
KEX = "The build box uses sntrup761x25519-sha512 for key exchange.\n"
CLAIM = "The build box uses sntrup761x25519-sha512 for key exchange."
LINE = [{"input": "i1", "from": 1, "to": 1}]


@pytest.fixture
def space(fixture_space):
    space = fixture_space("basic")
    (space.root / ".knowr" / "policy.yaml").write_text("version: 0\ndefaults:\n  action: auto\n")
    space.repo.run("commit", "--quiet", "-am", "merge everything")
    return Space(space.name, space.root, space.cache)


def digested(space, text: str, *operations: dict, token: str | None = None) -> dict:
    receipt = intake.tell(space, text, channel="mcp", token=token, now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = digest.worksheet(index, sheets, receipt["proposal"])
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Key exchange", "operations": list(operations), "skipped": []}
        result = digest.submit(space, index, sheets, sheet.id, payload)
        assert result["status"] in ("merged", "held"), result
        return result
    finally:
        index.close()


def claims(space) -> dict:
    page = parse_page((space.root / "pages" / "ssh.md").read_text(), "pages/ssh.md")
    return {claim.id: claim for claim in page.claims}


def conflict(claim_id: str = "kp2r8tc", text: str | None = CLAIM) -> dict:
    return {"op": "flag_conflict", "claims": [claim_id], "text": text, "sources": LINE, "note": "Says another algorithm."}


def ranks(space, **priorities: int) -> None:
    for name, value in priorities.items():
        members.set_priority(space.root.parent.parent / "members.yaml", name, value)


def test_a_conflict_becomes_a_dispute_that_keeps_both_claims(space):
    result = digested(space, KEX, conflict())
    assert result["status"] == "merged"
    assert result["policy"].startswith("merged (a new claim disputes kp2r8tc (1 to 1); ")
    [added] = result["added"]
    now = claims(space)
    assert "kp2r8tc" in now and now[added].footnote.disputes == ("kp2r8tc",)
    assert now[added].text == CLAIM and now[added].section == ("Key exchange",)


def test_the_member_with_the_higher_priority_wins_a_conflict_at_once(space):
    ranks(space, judy=10, bob=-5)
    won = digested(space, KEX, conflict(), token="judy.claude-code")
    assert won["superseded"] == {"kp2r8tc": won["added"][0]} and won["policy"].startswith("merged (replaced kp2r8tc: the new claim has more support (11 to 1)")
    lost = digested(space, KEX.replace("sntrup761x25519-sha512", "diffie-hellman-group14-sha256"), conflict(won["added"][0], CLAIM.replace("sntrup761x25519-sha512", "diffie-hellman-group14-sha256")), token="bob.codex")
    assert lost["added"] == [] and lost["policy"].startswith("merged (left out a claim disputing ")


@pytest.mark.parametrize("setting, outcome", [("dispute", "disputed"), ("note", "left out"), ("replace", "replaced")])
def test_a_lower_priority_change_follows_the_setting(space, setting, outcome):
    ranks(space, local=10)
    (space.root / ".knowr" / "policy.yaml").write_text(f"version: 0\ndefaults:\n  action: auto\ndisputes:\n  lower_priority: {setting}\n  lead: 20\n")
    space.repo.run("commit", "--quiet", "-am", "lower priority setting")
    change = {"op": "supersede_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "It changed.", "valid_from": None}
    result = digested(space, KEX, change, token="bob.codex")
    now = claims(space)
    if outcome == "disputed":
        assert "kp2r8tc" in now and now[result["added"][0]].footnote.disputes == ("kp2r8tc",)
    elif outcome == "left out":
        assert result["added"] == [] and "kp2r8tc" in now
    else:
        assert result["superseded"] == {"kp2r8tc": result["added"][0]} and "kp2r8tc" not in now


def test_a_third_source_settles_a_dispute(space):
    disputed = digested(space, KEX, conflict())["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    result = digested(space, "Confirmed: " + KEX, backed)
    now = claims(space)
    assert "kp2r8tc" not in now and now[disputed].footnote.disputes == ()
    assert result["retracted"] == ["kp2r8tc"]
    assert "settled a dispute" in result["policy"]


def test_a_late_fact_is_kept_as_history(space):
    older = {"op": "supersede_claim", "claim": "kp2r8tc", "text": CLAIM, "sources": LINE, "reason": "Older setup.", "valid_from": "2025-06-01"}
    result = digested(space, KEX, older)
    now = claims(space)
    [kept] = result["added"]
    assert "kp2r8tc" in now and now[kept].footnote.valid_from == "2025-06-01" and now[kept].footnote.valid_until == "2026-11-02"
    assert result["policy"].startswith("merged (kept an older fact about kp2r8tc as history, until 2026-11-02; ")


def test_a_hold_that_is_on_leaves_the_conflict_for_a_person(space):
    (space.root / ".knowr" / "policy.yaml").write_text("version: 0\ndefaults:\n  action: auto\nhold:\n  conflict: true\n")
    space.repo.run("commit", "--quiet", "-am", "hold conflicts")
    result = digested(space, KEX, conflict())
    assert (result["status"], result["added"]) == ("held", [])


def test_time_settles_a_dispute_for_the_newer_claim(space):
    disputed = digested(space, KEX, conflict())["added"][0]
    index = Index(space)
    try:
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(hours=1)) == []
        later = datetime.now().astimezone() + timedelta(days=2)
        assert settle.settle_disputes(space, index, later) == [{"winner": disputed, "loser": "kp2r8tc"}]
    finally:
        index.close()
    now = claims(space)
    assert "kp2r8tc" not in now and now[disputed].footnote.disputes == ()
    message = space.repo.run("log", "-1", "--format=%B", "main")
    assert message.startswith(f"knowr: settle disputes\n\n{disputed} stays; kp2r8tc retracted\n")
    assert f"Knowr-Retract: kp2r8tc: lost a dispute with {disputed}: nothing settled it within 1d, so the newer claim stays\n" in message


def test_a_held_proposal_merges_once_it_waits_past_hold_expires(space):
    (space.root / ".knowr" / "policy.yaml").write_text("version: 0\ndefaults:\n  action: auto\nhold:\n  conflict: true\nhold_expires: 6h\n")
    space.repo.run("commit", "--quiet", "-am", "hold conflicts")
    held = digested(space, KEX, conflict())
    assert held["status"] == "held"
    assert digest.expire(space, datetime.now().astimezone() + timedelta(hours=1)) == []
    [expired] = digest.expire(space, datetime.now().astimezone() + timedelta(hours=7))
    assert (expired["proposal"], expired["status"]) == (held["proposal"], "merged")
    assert expired["now"] == "merged (waited past hold_expires (6h); flags a conflict for a person to decide)"
    assert space.repo.resolve(f"refs/heads/knowr/p/{held['proposal']}") is None


def test_a_member_cant_settle_their_own_dispute_by_telling_again(space):
    disputed = digested(space, KEX, conflict(), token="bob.codex")["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    again = digested(space, "Again: " + KEX, backed, token="bob.laptop")
    assert again["retracted"] == [] and {"kp2r8tc", disputed} <= set(claims(space))
    other = digested(space, "Carol confirms: " + KEX, backed, token="carol.claude-code")
    assert other["retracted"] == ["kp2r8tc"] and "kp2r8tc" not in claims(space)


def test_someone_already_behind_a_side_cant_settle_it(space):
    (space.root / ".knowr" / "policy.yaml").write_text("version: 0\ndefaults:\n  action: auto\ndisputes:\n  lead: 2\n")
    space.repo.run("commit", "--quiet", "-am", "a lead of 2")
    old = {"op": "add_source", "claim": "kp2r8tc", "sources": LINE}
    digested(space, "Carol checked: the build box uses curve25519-sha256 for key exchange.\n", old, token="carol.claude-code")
    disputed = digested(space, KEX, conflict(), token="bob.codex")["added"][0]
    backed = {"op": "add_source", "claim": disputed, "sources": LINE}
    carol = digested(space, "Carol again: " + KEX, backed, token="carol.laptop")
    assert carol["retracted"] == [] and {"kp2r8tc", disputed} <= set(claims(space))
    dave = digested(space, "Dave confirms: " + KEX, backed, token="dave.codex")
    assert dave["retracted"] == []
    erin = digested(space, "Erin confirms: " + KEX, backed, token="erin.codex")
    assert erin["retracted"] == ["kp2r8tc"]


def test_support_decides_a_dispute_that_time_settles(space):
    (space.root / ".knowr" / "policy.yaml").write_text("version: 0\ndefaults:\n  action: auto\ndisputes:\n  lead: 5\n")
    space.repo.run("commit", "--quiet", "-am", "a lead of 5")
    old = {"op": "add_source", "claim": "kp2r8tc", "sources": LINE}
    digested(space, "Carol checked: the build box uses curve25519-sha256 for key exchange.\n", old, token="carol.claude-code")
    disputed = digested(space, KEX, conflict(), token="bob.codex")["added"][0]
    index = Index(space)
    try:
        assert settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2)) == [{"winner": "kp2r8tc", "loser": disputed}]
    finally:
        index.close()
    message = space.repo.run("log", "-1", "--format=%B", "main")
    assert f"Knowr-Retract: {disputed}: lost a dispute with kp2r8tc: nothing settled it within 1d, so the claim with more support stays\n" in message
