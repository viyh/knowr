"""What a person writes wins over what agents note, a line they delete takes its claims with it, and claims that are close
in meaning are checked against each other."""

import re
from datetime import datetime, timedelta

import pytest

from knowr import ask, close, distill, follow, intake, lint, resolve, review, settle
from knowr.claims import claim_info
from knowr.pages import parse_page
from knowr.worksheets import WorksheetError
from tests.test_operations import skip_rest
from tests.conftest import serving

MINE = "~/.claude/CLAUDE.md"
NOTES = "~/.codex/memories/MEMORY.md"
ORCHARD = "~/Code/orchard"
STYLE = "pages/policy/style.md"
SHED = "pages/reference/shed.md"
TABS = "Indent with tabs."
SPACES = "Indent with two spaces."
FRENCH = "Write commit subjects in French."
MAY = {"rule_presets": ("codex",)}
"""The agent whose memory NOTES is may set rules."""


@pytest.fixture
def service(instance):
    made = serving(instance)
    yield made
    made.close()


def here(service):
    return service.instance.space("me")


def sent(service, path: str, text: str, day: str = "2026-12-01", device: str | None = None, rule_presets: tuple[str, ...] = (), **more) -> dict:
    """A file the vacuum sends: its result. device has the ID of the one it's on, unless knowr runs there, and rule_presets the
    tools whose own files can set rules."""
    label = "user-instructions" if path == MINE else "project-instructions" if path.startswith("~/Code/") else "auto-memory"
    preset = "claude-code" if path == MINE else "projects" if path.startswith("~/Code/") else "codex"
    project = "/".join(path.split("/")[:3]) if preset == "projects" else None
    origin = {"preset": preset, "label": label, "path": path, "project": project, "modified_at": f"{day}T10:00:00-08:00", **more}
    [result] = service.batch(here(service), [intake.Item(text, "text/markdown", None, origin)], "test", None, device, rule_presets)["results"]
    service.refresh(here(service))
    return result


def distilled(service, change: str, *operations: dict, skipped: bool = True) -> dict:
    space = here(service)
    sheet = distill.worksheet(service.index(space), service.worksheets, change)
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": list(operations), "skipped": []}
    result = distill.submit(space, service.index(space), service.worksheets, sheet.id, skip_rest(sheet, payload) if skipped else payload)
    service.refresh(space)
    return result


def page(path: str) -> dict:
    return {"op": "create_page", "page": path, "kind": path.split("/")[1], "title": path.split("/")[2][:-3].capitalize(), "sections": ["Rules"], "keywords": None}


def claim(path: str, text: str, line: int, last: int | None = None, section: str = "Rules") -> dict:
    return {"op": "add_claim", "page": path, "section": section, "text": text, "sources": cite(line, last), "valid_from": None, "valid_until": None}


def cite(line: int, last: int | None = None) -> list[dict]:
    return [{"source": "s1", "from": line, "to": last or line}]


def replaced(claim_id: str, text: str, line: int) -> dict:
    return {"op": "replace_claim", "claim": claim_id, "text": text, "sources": cite(line), "reason": "It changed.", "valid_from": None}


def conflict(claim_id: str, text: str, line: int) -> dict:
    return {"op": "flag_conflict", "claims": [claim_id], "text": text, "sources": cite(line), "note": "They differ."}


def told(service, path: str, *texts: str, where: str = STYLE, day: str = "2026-12-01", **more) -> list[str]:
    """Claims from a file with a line for each, on a page of their own."""
    change = sent(service, path, "\n".join(texts) + "\n", day, **more)["receipt"]["change"]
    start = [] if (here(service).root / where).exists() else [page(where)]
    result = distilled(service, change, *start, *(claim(where, text, number) for number, text in enumerate(texts, start=1)))
    assert result["status"] == "applied", result
    return result["added"]


def said(service) -> dict[str, str]:
    with service.index(here(service)).reading() as snapshot:
        return dict(snapshot.con.execute("SELECT claim_id, text FROM current_claim").fetchall())


def followed(service) -> dict | None:
    done = follow.withdraw(here(service), service.index(here(service)))
    service.refresh(here(service))
    return done


# Who wins


def test_what_a_person_wrote_replaces_an_agents_note_at_once_and_never_the_other_way(service):
    [note] = told(service, NOTES, TABS, day="2026-12-10", **MAY)
    change = sent(service, MINE, SPACES + "\n", "2026-12-01")["receipt"]["change"]
    result = distilled(service, change, conflict(note, SPACES, 1))
    assert result["replaced"] == {note: result["added"][0]} and "you wrote the new one" in result["approvals"]
    change = sent(service, NOTES, TABS + "\nRowan really does indent with tabs.\n", "2026-12-20", **MAY)["receipt"]["change"]
    [mine] = said(service)
    for operation in (conflict(mine, TABS, 1), replaced(mine, TABS, 1), {"op": "remove_claim", "claim": mine, "sources": cite(1), "reason": "Gone."}):
        change = sent(service, NOTES, TABS + f"\nAgain, {operation['op']}.\n", "2026-12-21", **MAY)["receipt"]["change"]
        assert "which you wrote" in distilled(service, change, operation)["approvals"]
    assert said(service) == {mine: SPACES}


def test_a_claim_a_person_corrects_on_its_page_is_theirs(service):
    [note] = told(service, NOTES, TABS)
    path = here(service).root / STYLE
    path.write_text(path.read_text().replace(TABS, SPACES))
    here(service).repo.run("commit", "-qam", "Fix the indent rule")
    service.refresh(here(service))
    with service.index(here(service)).reading() as snapshot:
        assert claim_info(snapshot.con, here(service).approvals, here(service).senders)[note].yours
    change = sent(service, NOTES, TABS + "\nRowan really does indent with tabs.\n", "2026-12-20", **MAY)["receipt"]["change"]
    assert "which you wrote" in distilled(service, change, replaced(note, TABS, 1))["approvals"]
    assert said(service) == {note: SPACES} and followed(service) is None


def test_a_new_line_given_as_a_source_of_another_claim_is_sent_back_once(service):
    [tabs] = told(service, MINE, TABS)
    change = sent(service, MINE, f"{TABS}\nWrap every line of code at eighty.\n", "2026-12-10")["receipt"]["change"]
    space = here(service)
    sheet = distill.worksheet(service.index(space), service.worksheets, change)
    answer = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": [{"op": "add_source", "claim": tabs, "sources": cite(2)}], "skipped": []}
    result = distill.submit(space, service.index(space), service.worksheets, sheet.id, answer)
    [problem] = result["problems"]
    assert problem["message"].startswith("s1#L2 also says: wrap, every, line, code, eighty.") and result["failed"] == {"unlike": 1}
    assert distill.submit(space, service.index(space), service.worksheets, sheet.id, answer)["status"] == "applied"


def test_the_newer_of_two_things_a_person_wrote_wins(service):
    [old] = told(service, MINE, TABS, day="2026-12-01")
    change = sent(service, MINE.replace("CLAUDE", "OTHER"), SPACES + "\n", "2026-12-05", label="user-rules", preset="claude-code")["receipt"]["change"]
    result = distilled(service, change, conflict(old, SPACES, 1))
    assert result["replaced"] == {old: result["added"][0]} and "you wrote the new one later" in result["approvals"]


def test_an_agent_can_add_words_to_what_a_person_wrote_but_take_none_out(service):
    [mine] = told(service, MINE, SPACES)
    more = "Indent with two spaces, in Python and in YAML."
    change = sent(service, NOTES, more + "\n", **MAY)["receipt"]["change"]
    [added] = distilled(service, change, replaced(mine, more, 1))["added"]
    assert said(service) == {added: more}
    with service.index(here(service)).reading() as snapshot:
        assert claim_info(snapshot.con, here(service).approvals, here(service).senders)[added].yours


def test_agents_disagreeing_is_settled_by_the_newer_note_after_a_while(service):
    [old] = told(service, NOTES, TABS, day="2026-12-01")
    change = sent(service, "~/.codex/memories/more.md", SPACES + "\n", "2026-12-05")["receipt"]["change"]
    [new] = distilled(service, change, conflict(old, SPACES, 1))["added"]
    space, index = here(service), service.index(here(service))
    assert set(said(service)) == {old, new} and settle.settle_disputes(space, index) == []
    [done] = settle.settle_disputes(space, index, datetime.now().astimezone() + timedelta(days=2))
    assert done["removed"] == [old]


# Projects


def test_a_projects_rule_goes_on_its_own_page_beside_the_general_one(service):
    [general] = told(service, MINE, TABS)
    change = sent(service, f"{ORCHARD}/AGENTS.md", SPACES + "\n")["receipt"]["change"]
    result = distilled(service, change, replaced(general, SPACES, 1))
    assert result["status"] == "applied" and general in said(service)
    own = parse_page((here(service).root / "pages/reference/orchard.md").read_text(), "pages/reference/orchard.md")
    assert [(one.text, one.section) for one in own.claims] == [(SPACES, ("Rules",))]
    for folder, rules in (("/home/rowan/Code/orchard", {TABS, SPACES}), ("/home/rowan/Code/press", {TABS})):
        text = service.ask(service.index(here(service)), None, None, False, None, folder=folder).text
        assert {rule for rule in (TABS, SPACES) if rule in text} == rules


def test_a_projects_rule_never_lands_on_a_policy_page(service):
    change = sent(service, f"{ORCHARD}/AGENTS.md", SPACES + "\n")["receipt"]["change"]
    result = distilled(service, change, page(STYLE), claim(STYLE, SPACES, 1))
    assert result["status"] == "applied"
    assert not (here(service).root / STYLE).exists() and (here(service).root / "pages/reference/orchard.md").exists()


def test_a_new_general_rule_leaves_a_projects_own_alone(service):
    change = sent(service, f"{ORCHARD}/AGENTS.md", SPACES + "\n")["receipt"]["change"]
    [own] = distilled(service, change, page("pages/reference/orchard.md"), claim("pages/reference/orchard.md", SPACES, 1))["added"]
    change = sent(service, MINE, TABS + "\n", "2026-12-20")["receipt"]["change"]
    [general] = distilled(service, change, replaced(own, TABS, 1))["added"]
    assert said(service) == {own: SPACES, general: TABS}


def test_a_project_that_repeats_a_general_rule_waits_for_no_one_and_keeps_it_once_the_general_one_goes(service):
    [general] = told(service, MINE, TABS)
    change = sent(service, f"{ORCHARD}/AGENTS.md", TABS + "\n")["receipt"]["change"]
    assert distilled(service, change, {"op": "add_source", "claim": general, "sources": cite(1)})["status"] == "applied"
    distilled(service, sent(service, MINE, "Nothing here now.\n", "2026-12-10")["receipt"]["change"])
    done = followed(service)
    assert done["removed"] == [] and done["summary"] == "Moved 1 rule that only a project still has to its page"
    own = parse_page((here(service).root / "pages/reference/orchard.md").read_text(), "pages/reference/orchard.md")
    assert [(claim.id, claim.section) for claim in own.claims] == [(general, ("Rules",))]
    assert followed(service) is None


def rules_in(service, folder: str, agent: str | None = None) -> tuple[str, list[str]]:
    """The line above the standing rules a session gets, and the rules, in order."""
    text = service.ask(service.index(here(service)), None, None, False, None, folder=f"/home/rowan/Code/{folder}", agent=agent).text.split("\n\n", 1)[1].partition("\n\nme:")[0]
    return text.split("\n", 1)[0], re.findall(r"^- (.+?) \[", text, re.M)


def test_what_a_person_tells_every_project_reaches_every_session_whatever_page_its_on(service):
    told(service, MINE, "Deploy before noon.", where="pages/reference/habits.md")
    told(service, NOTES, "The shed is green.", where=SHED)
    assert rules_in(service, "press") == ("Standing rules, from the person's own instructions:", ["Deploy before noon."])


def test_what_a_projects_own_files_say_reaches_its_sessions_whatever_page_its_on(service):
    told(service, f"{ORCHARD}/AGENTS.md", "Sharpen the saws first.", where="pages/procedure/pruning.md")
    assert rules_in(service, "orchard") == ("Standing rules, from the person's own instructions:", ["Sharpen the saws first."])
    assert "Sharpen the saws first." not in rules_in(service, "press")[1]


def test_a_persons_rules_come_before_the_notes_but_last_in_the_tool_that_loads_them(service):
    told(service, NOTES, "Rowan answers letters on Mondays.", where="pages/policy/answers.md", **MAY)
    told(service, MINE, TABS)
    head = "Standing rules, from {}:"
    assert rules_in(service, "press", "codex") == (head.format("the person's own instructions and the space's policy pages"), [TABS, "Rowan answers letters on Mondays."])
    assert rules_in(service, "press", "claude-code") == (head.format("the space's policy pages and the person's instructions that you already have"), ["Rowan answers letters on Mondays.", TABS])


def test_a_rule_from_the_same_tool_on_another_device_isnt_one_the_agent_has(service):
    laptop, desk = "d_4tq9m2x7h3wd", "d_8c3v6n1k5r2p"
    distilled(service, sent(service, MINE, TABS + "\n", device=laptop)["receipt"]["change"], page(STYLE), claim(STYLE, TABS, 1))

    def head(device: str | None) -> str:
        return ask.answer(service.index(here(service)), agent="claude-code", device=device).text.split("\n")[2]

    assert head(laptop) == "Standing rules, from the person's instructions that you already have:"
    assert head(desk) == head(None) == "Standing rules, from the person's own instructions:"


# Lines a person deletes


def test_a_deleted_line_takes_its_claim_even_if_an_agent_noted_the_same(service):
    french, tabs = told(service, MINE, FRENCH, TABS)
    change = sent(service, NOTES, "Rowan wants French commit subjects.\n")["receipt"]["change"]
    distilled(service, change, {"op": "add_source", "claim": french, "sources": cite(1)})
    change = sent(service, MINE, TABS + "\n", "2026-12-10")["receipt"]["change"]
    assert followed(service) is None, "nothing goes while a version waits to be distilled"
    distilled(service, change)
    done = followed(service)
    assert done["removed"] == [french] and said(service) == {tabs: TABS}
    assert done["summary"] == f"Removed 1 claim you took out of {MINE}"
    review.undo(here(service), done["change"], "rowan", "Still want it")
    service.refresh(here(service))
    assert set(said(service)) == {french, tabs} and followed(service) is None


def test_a_line_stays_while_the_same_file_on_another_device_says_it(service):
    laptop = "d_4tq9m2x7h3wd"
    french, tabs = told(service, MINE, FRENCH, TABS)
    distilled(service, sent(service, MINE, FRENCH + "\n", "2026-12-05", laptop)["receipt"]["change"], {"op": "add_source", "claim": french, "sources": cite(1)})
    assert followed(service) is None, "the laptop never had the other line"
    distilled(service, sent(service, MINE, "# Style\n", "2026-12-10")["receipt"]["change"])
    assert followed(service)["removed"] == [tabs] and said(service) == {french: FRENCH}
    sent(service, MINE, f"No longer in its folder: {MINE}\n", "2026-12-11", laptop, deleted=True)
    assert followed(service)["removed"] == [french] and said(service) == {}


def test_a_line_that_moved_was_rewrapped_or_is_an_agents_own_stays(service):
    long = "Write commit subjects in French, and keep every one of them under fifty characters."
    told(service, MINE, long, TABS)
    told(service, NOTES, "The shed is green.", where=SHED)
    distilled(service, sent(service, MINE, "# Style\n\n* Write commit subjects in French, and keep\n  every one of them under fifty characters.\n", "2026-12-10")["receipt"]["change"])
    distilled(service, sent(service, MINE.replace("CLAUDE", "rules/style"), "- indent with tabs.\n", "2026-12-10", label="user-rules")["receipt"]["change"])
    distilled(service, sent(service, NOTES, "Nothing here now.\n", "2026-12-10")["receipt"]["change"])
    assert followed(service) is None and len(said(service)) == 3


def test_a_deleted_file_takes_its_claims_unless_the_space_keeps_them(service):
    told(service, MINE, FRENCH, TABS)
    record = {"preset": "claude-code", "label": "user-instructions", "path": MINE, "deleted": True}
    service.batch(here(service), [intake.Item(f"No longer in its folder: {MINE}\n", "text/plain", None, record)], "test", None)
    service.refresh(here(service))
    path = here(service).root / ".knowr" / "config.yaml"
    text = path.read_text()
    path.write_text(text.replace("deleted: remove", "deleted: keep"))
    assert followed(service) is None
    path.write_text(text)
    assert len(followed(service)["removed"]) == 2 and said(service) == {} and not (here(service).root / STYLE).exists()


def test_a_file_that_comes_back_brings_its_claims_back(service):
    told(service, MINE, TABS)
    gone = {"preset": "claude-code", "label": "user-instructions", "path": MINE, "deleted": True}
    service.batch(here(service), [intake.Item(f"No longer in its folder: {MINE}\n", "text/plain", None, gone)], "test", None)
    service.refresh(here(service))
    assert followed(service) and said(service) == {}
    [again] = told(service, MINE, TABS)
    assert followed(service) is None and said(service) == {again: TABS}


def test_a_claim_with_only_some_of_its_lines_left_is_checked(service):
    change = sent(service, MINE, "Tag every release.\nSign it with the shed key.\n")["receipt"]["change"]
    both = "Tag every release and sign it with the shed key."
    [made] = distilled(service, change, page(STYLE), claim(STYLE, both, 1, 2))["added"]
    distilled(service, sent(service, MINE, "Tag every release.\n", "2026-12-10")["receipt"]["change"])
    assert followed(service) is None
    [group] = follow.to_check(here(service), service.index(here(service)))
    assert group == close.Group("check", (made,), gone=("sign it with the shed key.",), still=("tag every release.",))
    [opened] = follow.open_checks(here(service), [group])
    service.refresh(here(service))
    left = {"op": "replace_claim", "claim": made, "text": "Tag every release.", "by": None, "reason": "The rest was taken out."}
    result = distilled(service, opened["change"], left, skipped=False)
    assert result["status"] == "applied" and list(said(service).values()) == ["Tag every release."]
    assert follow.to_check(here(service), service.index(here(service))) == []


def test_a_claim_whose_line_is_reworded_stays(service):
    change = sent(service, MINE, "Name branches after the ticket, such as SHED-12.\n")["receipt"]["change"]
    [made] = distilled(service, change, page(STYLE), claim(STYLE, "Name branches after the ticket, such as SHED-12.", 1))["added"]
    change = sent(service, MINE, "Branches are named for their ticket, such as SHED-12.\n", "2026-12-10")["receipt"]["change"]
    distilled(service, change, {"op": "add_source", "claim": made, "sources": cite(1)})
    assert followed(service) is None
    [group] = follow.to_check(here(service), service.index(here(service)))
    assert group.still == ("branches are named for their ticket, such as shed-12.",)
    [problem] = checked(service, group, {"op": "remove_claim", "claim": made, "by": None, "reason": "Taken out."})["problems"]
    assert problem["message"].startswith(f"the person's file still says some of {made}: branches are named")
    assert checked(service, group)["status"] == "applied" and made in said(service)


def test_a_line_reworded_with_no_word_in_common_is_shown_to_the_check(service):
    change = sent(service, MINE, "Reply briefly.\n")["receipt"]["change"]
    [made] = distilled(service, change, page(STYLE), claim(STYLE, "Reply briefly.", 1))["added"]
    change = sent(service, MINE, "Keep answers short.\n", "2026-12-10")["receipt"]["change"]
    space, sheet = here(service), distill.worksheet(service.index(here(service)), service.worksheets, change)
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": [{"op": "add_source", "claim": made, "sources": cite(1)}], "skipped": []}
    assert [distill.submit(space, service.index(space), service.worksheets, sheet.id, payload)["status"] for _ in range(2)] == ["invalid", "applied"]
    assert followed(service) is None and made in said(service)
    [group] = follow.to_check(here(service), service.index(here(service)))
    assert group == close.Group("check", (made,), gone=("reply briefly.",), still=("keep answers short.",))


# Text that comes back, and copies


def test_a_reverted_edit_is_a_new_version(service):
    sent(service, MINE, TABS + "\n")
    sent(service, MINE, SPACES + "\n", "2026-12-05")
    assert sent(service, MINE, SPACES + "\n", "2026-12-05")["status"] == "duplicate"
    assert sent(service, MINE, TABS + "\n", "2026-12-06")["status"] == "stored"


def test_a_persons_copy_is_a_file_of_its_own_and_an_agents_is_a_duplicate(service):
    assert sent(service, f"{ORCHARD}/AGENTS.md", TABS + "\n")["status"] == "stored"
    assert sent(service, "~/Code/press/AGENTS.md", TABS + "\n")["status"] == "stored"
    assert sent(service, NOTES, "The shed is green.\n")["status"] == "stored"
    assert sent(service, "~/.codex/memories/copy.md", "The shed is green.\n")["status"] == "duplicate"


def test_a_synced_file_is_each_devices_own_and_a_synced_note_is_stored_once(service):
    laptop = "d_4tq9m2x7h3wd"
    for path, second in ((MINE, "stored"), (NOTES, "duplicate")):
        assert sent(service, path, TABS + f" {path}\n")["status"] == "stored"
        assert sent(service, path, TABS + f" {path}\n", device=laptop)["status"] == second
        assert sent(service, path, TABS + f" {path}\n")["status"] == "duplicate"
    sent(service, NOTES, f"No longer in its folder: {NOTES}\n", deleted=True)
    assert sent(service, NOTES, TABS + f" {NOTES}\n", device=laptop)["status"] == "stored", "the laptop still has it"


# Checking claims against each other


def checked(service, group: close.Group, *operations: dict) -> dict:
    [opened] = follow.open_checks(here(service), [group])
    service.refresh(here(service))
    return distilled(service, opened["change"], *operations, skipped=False)


def test_a_check_reads_back_from_its_source():
    group = close.Group("check", ("kabcdef", "kbcdefg"), gone=("write commit subjects in french.", "a: b"), still=("tag every release.",))
    assert close.read(group.text()) == group
    assert close.read(close.Group("check", ("kabcdef",)).text()) == close.Group("check", ("kabcdef",))


def test_claims_on_one_page_are_checked_when_they_are_less_alike():
    rows = [("kabcdef", SHED, "a", [1.0, 0.0], 1.0), ("kbcdefg", SHED, "b", [0.7, 0.714], 1.0), ("kcdefgh", STYLE, "c", [0.7, -0.714], 1.0)]
    standing = follow.Standing(claims={row[0]: (row[1], row[2]) for row in rows})
    near = {"similar": 0.75, "same_page": 0.65}
    assert follow.groups(rows, standing, follow.Before(frozenset(), frozenset()), near) == [close.Group("check", ("kbcdefg", "kabcdef"))]
    assert len(follow.groups(rows, standing, follow.Before(frozenset(), frozenset()), {**near, "similar": 0.65})) == 1 and follow.groups(rows, standing, follow.Before(frozenset(), frozenset()), {**near, "same_page": 0.75}) == []


def test_an_agents_notes_in_one_file_are_checked_when_they_are_from_different_days():
    rows = [("kabcdef", SHED, "a", [1.0, 0.0], 1.0), ("kbcdefg", SHED, "b", [0.8, 0.6], 1.0)]
    source = follow.Cited("raw/shed.md", 1, 1, ("codex", NOTES), False, False)
    standing = follow.Standing(
        claims={row[0]: (row[1], row[2]) for row in rows}, cited={row[0]: [source] for row in rows}, lines={"raw/shed.md": ["a b"]}, says={("codex", NOTES): "a b"}
    )
    settings, before = {"similar": 0.75, "same_page": 0.65}, follow.Before(frozenset(), frozenset())

    def found(dates):
        return follow.groups(rows, standing, before, settings, dates=dates)

    assert found({"kabcdef": "2026-03-01", "kbcdefg": "2026-05-10"}) == [close.Group("check", ("kbcdefg", "kabcdef"))]
    assert found({"kabcdef": "2026-03-01", "kbcdefg": "2026-03-01"}) == []
    assert found({"kbcdefg": "2026-05-10"}) == found(None) == [], "a person's own file says both"


def from_day(operation: dict, day: str) -> dict:
    return {**operation, "valid_from": day}


HAND, MOTOR = "The shed door opens by hand, with no motor, 2026-03-01.", "2026-05-10: the shed door's motor is fitted and opens it."


@pytest.mark.parametrize("path, checks", [(NOTES, 1), (MINE, 0)])
def test_a_line_added_to_a_file_is_checked_against_the_older_ones_in_an_agents_notes(service, search_model, path, checks):
    [old] = told(service, path, HAND, where=SHED, day="2026-03-01")
    change = sent(service, path, f"{HAND}\n{MOTOR}\n", "2026-05-10")["receipt"]["change"]
    [new] = distilled(service, change, claim(SHED, MOTOR, 2))["added"]
    service.search.wake()
    found = follow.to_check(here(service), service.index(here(service)))
    assert [set(group.claims) for group in found] == [{old, new}] * checks


def test_the_dates_that_an_agents_notes_give_themselves_say_which_is_newer(service):
    by_motor, by_hand = "A motor opens the shed door.", "The shed door opens by hand."
    change = sent(service, NOTES, f"{by_motor}\n{by_hand}\n", "2026-06-01")["receipt"]["change"]
    new, old = distilled(service, change, page(SHED), from_day(claim(SHED, by_motor, 1), "2026-05-10"), from_day(claim(SHED, by_hand, 2), "2026-03-01"))["added"]
    group = close.Group("check", (new, old))
    [problem] = checked(service, group, {"op": "remove_claim", "claim": new, "by": old, "reason": "It opens by hand."})["problems"]
    assert problem["message"].startswith(f"{new} is newer, so {old} doesn't make it outdated.")
    result = checked(service, group, {"op": "remove_claim", "claim": old, "by": new, "reason": "It has a motor now."})
    assert result["removed"] == [old] and list(said(service)) == [new]


def test_an_outdated_claim_goes_and_what_a_person_wrote_never_yields_to_a_note(service):
    [mine] = told(service, MINE, SPACES, day="2026-12-01")
    [note] = told(service, NOTES, "Rowan indents with tabs.", day="2026-12-20")
    group = close.Group("check", (mine, note))
    [problem] = checked(service, group, {"op": "remove_claim", "claim": mine, "by": note, "reason": "The note is newer."})["problems"]
    assert problem["message"].startswith(f"the person wrote {mine}, so {note} doesn't make it outdated.")
    result = checked(service, group, {"op": "remove_claim", "claim": note, "by": mine, "reason": "The person says spaces."})
    assert result["removed"] == [note] and said(service) == {mine: SPACES}


def test_an_older_note_doesnt_outdate_a_newer_one(service):
    [new] = told(service, NOTES, "The shed is green.", where=SHED, day="2026-12-20")
    [old] = told(service, "~/.codex/memories/shed.md", "The shed is blue.", where=SHED, day="2026-12-01")
    [problem] = checked(service, close.Group("check", (new, old)), {"op": "remove_claim", "claim": new, "by": old, "reason": "It's blue."})["problems"]
    assert problem["message"].startswith(f"{new} is newer, so {old} doesn't make it outdated.")


def test_a_check_keeps_each_command_whole(service):
    [note] = told(service, NOTES, "Build the shed plans with `make plans --size a3`, on the old printer.", where=SHED)
    [mine] = told(service, MINE, "Print shed plans on the new printer.", where=SHED)
    group = close.Group("check", (mine, note))
    left = {"op": "replace_claim", "claim": note, "text": "Build the shed plans with `--size a3`.", "by": mine, "reason": "New printer."}
    [problem] = checked(service, group, left)["problems"]
    assert problem["message"].startswith("cuts a command short: --size a3.")
    assert checked(service, group, {**left, "text": "Build the shed plans with `make plans --size a3`."})["status"] == "applied"


API = "The press API is at http://localhost:4100, with a health check at /ping."


def test_a_check_shows_what_a_claim_said_before(service):
    [note] = told(service, NOTES, "Shed deliveries come on Tuesdays.", where=SHED)
    change = sent(service, MINE, "Take deliveries only on Tuesdays.\n")["receipt"]["change"]
    [rule] = distilled(service, change, page(STYLE), claim(STYLE, "Take deliveries only on Tuesdays.", 1))["added"]
    change = sent(service, MINE, "Take deliveries any day before noon.\n", "2026-12-10")["receipt"]["change"]
    [rule] = distilled(service, change, replaced(rule, "Take deliveries any day before noon.", 1))["added"]
    space, group = here(service), close.Group("check", (rule, note))
    change = intake.tell(space, group.text(), channel="check")["change"]
    shown = {entry["id"]: entry for entry in distill.worksheet(service.index(space), service.worksheets, change).document["claims"]}
    assert shown[rule]["was"] == ["Take deliveries only on Tuesdays."] and "was" not in shown[note]
    assert checked(service, group, {"op": "remove_claim", "claim": note, "by": rule, "reason": "Any day now."})["status"] == "applied", "nothing checkable is lost, so it isn't asked again"


def test_what_a_check_trimmed_from_a_note_doesnt_outdate_other_claims(service, search_model):
    first, later = "The pond is low, at 40 cm, and the pump is fine.", "The pond is at 70 cm, and full."
    note, now, record = told(service, NOTES, first, later, "In June the pond was at 40 cm, which is low.", where=SHED)
    [note] = checked(service, close.Group("check", (note, now)), {"op": "replace_claim", "claim": note, "text": "The pump is fine.", "by": now, "reason": "It's full now."})["added"]
    space, index = here(service), service.index(here(service))
    change = intake.tell(space, close.Group("check", (note, now, record)).text(), channel="check")["change"]
    assert not any("was" in entry for entry in distill.worksheet(index, service.worksheets, change).document["claims"])
    with index.reading() as snapshot:
        assert close.reworded(snapshot.con) == [] and [row[2] for row in close.reworded(snapshot.con, {note})] == [first]
    index.rebuild()
    with index.reading() as snapshot:
        assert close.reworded(snapshot.con) == [], "a rebuilt index knows it too"


def test_a_check_that_removes_a_claim_is_asked_once_about_the_rest_of_it(service):
    [note] = told(service, NOTES, API, where="pages/reference/press.md")
    [mine] = told(service, MINE, "The press API listens on port 4250.", where="pages/reference/press.md")
    [opened] = follow.open_checks(here(service), [close.Group("check", (mine, note))])
    service.refresh(here(service))
    space = here(service)
    sheet = distill.worksheet(service.index(space), service.worksheets, opened["change"])

    def answer(operation: dict) -> dict:
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Checked", "operations": [operation]}
        return distill.submit(space, service.index(space), service.worksheets, sheet.id, payload)

    result = answer({"op": "remove_claim", "claim": note, "by": mine, "reason": "The port changed."})
    [problem] = result["problems"]
    assert problem["message"].startswith(f"{note} also says: ") and "health, check, ping" in problem["message"] and result["failed"] == {"lost": 1}
    result = answer({"op": "replace_claim", "claim": note, "text": "The press API has a health check at /ping.", "by": mine, "reason": "The port changed."})
    assert result["status"] == "applied" and set(said(service).values()) == {"The press API has a health check at /ping.", "The press API listens on port 4250."}


def test_a_line_that_shares_only_a_number_with_a_claim_can_back_it(service):
    [note] = told(service, NOTES, API, where="pages/reference/press.md")
    change = sent(service, MINE, "The API listens on port 4100.\n")["receipt"]["change"]
    assert distilled(service, change, {"op": "add_source", "claim": note, "sources": cite(1)})["status"] == "applied"


def test_a_replacement_can_change_part_of_an_address(service):
    [note] = told(service, NOTES, API, where="pages/reference/press.md", **MAY)
    change = sent(service, MINE, "The press API listens on port 4250.\n", "2026-12-10")["receipt"]["change"]
    [problem] = distilled(service, change, replaced(note, API.replace("localhost:4100", "example.org:4250"), 1))["problems"]
    assert "example.org:4250" in problem["message"]
    result = distilled(service, change, replaced(note, API.replace("4100", "4250"), 1))
    assert result["status"] == "applied" and list(said(service).values()) == [API.replace("4100", "4250")]


def test_a_projects_rule_goes_on_a_page_that_the_answer_makes_later(service):
    change = sent(service, f"{ORCHARD}/AGENTS.md", TABS + "\nThe orchard has forty pear trees.\n")["receipt"]["change"]
    own = "pages/reference/orchard.md"
    result = distilled(service, change, page(STYLE), claim(STYLE, TABS, 1), page(own), claim(own, "The orchard has forty pear trees.", 2))
    assert result["status"] == "applied" and set(said(service).values()) == {TABS, "The orchard has forty pear trees."}
    assert not (here(service).root / STYLE).exists()


def test_a_check_leaves_a_projects_rule_beside_a_general_one(service):
    [general] = told(service, MINE, TABS)
    change = sent(service, f"{ORCHARD}/AGENTS.md", SPACES + "\n")["receipt"]["change"]
    [own] = distilled(service, change, page("pages/reference/orchard.md"), claim("pages/reference/orchard.md", SPACES, 1))["added"]
    result = checked(service, close.Group("check", (general, own)), {"op": "remove_claim", "claim": general, "by": own, "reason": "It changed."})
    assert result["removed"] == [] and "rules for different places" in result["approvals"] and len(said(service)) == 2


@pytest.mark.parametrize("path, limit", [(f"{ORCHARD}/web/CLAUDE.md", "web"), (f"{ORCHARD}/AGENTS.override.md", "Codex")])
def test_a_check_leaves_a_rule_for_one_folder_or_agent_beside_the_projects(service, path, limit):
    own = "pages/reference/orchard.md"
    [top] = told(service, f"{ORCHARD}/AGENTS.md", TABS, where=own)
    change = sent(service, path, SPACES + "\n", "2026-12-10")["receipt"]["change"]
    [narrow] = distilled(service, change, claim(own, f"For `{limit}`, indent with two spaces.", 1))["added"]
    result = checked(service, close.Group("check", (top, narrow)), {"op": "remove_claim", "claim": top, "by": narrow, "reason": "It changed."})
    assert result["removed"] == [] and "rules for different places" in result["approvals"] and len(said(service)) == 2


def test_a_claim_can_name_the_folder_its_file_is_in_but_no_other(service):
    own = "pages/reference/orchard.md"
    change = sent(service, f"{ORCHARD}/web/CLAUDE.md", SPACES + "\n")["receipt"]["change"]
    [problem] = distilled(service, change, page(own), claim(own, "In `mobile`, indent with two spaces.", 1))["problems"]
    assert "mobile" in problem["message"]
    assert distilled(service, change, page(own), claim(own, "In `web`, indent with two spaces.", 1))["status"] == "applied"
    assert [finding for finding in lint.lint(here(service), service.index(here(service))) if finding.code == "grounding"] == []


def test_a_general_rule_leaves_what_a_claim_says_about_one_subject(service):
    [note] = told(service, NOTES, "Paint the shed only with oil paint.", where=SHED)
    [rule] = told(service, MINE, "Paint with water-based paint.", day="2026-12-20")
    group = close.Group("check", (note, rule))
    [problem] = checked(service, group, {"op": "remove_claim", "claim": note, "by": rule, "reason": "The rule is newer."})["problems"]
    assert problem["message"] == f"{rule} is a general rule, so it doesn't make what {note} says about its own subject outdated. Leave both"
    [problem] = checked(service, group, {"op": "replace_claim", "claim": note, "text": "Paint the shed.", "by": rule, "reason": "The rule is newer."})["problems"]
    assert "is a general rule" in problem["message"] and set(said(service)) == {note, rule}


def test_a_check_needs_the_claim_that_shows_it_and_adds_no_words(service):
    first, second = told(service, NOTES, TABS, "The shed is green and has two doors.")
    group = close.Group("check", (first, second))
    [problem] = checked(service, group, {"op": "remove_claim", "claim": first, "by": None, "reason": "Outdated."})["problems"]
    assert "name the claim" in problem["message"]
    [problem] = checked(service, group, {"op": "replace_claim", "claim": second, "text": "The shed is blue.", "by": first, "reason": "Painted."})["problems"]
    assert "blue" in problem["message"]


def test_related_claims_are_checked_once_and_again_when_one_changes(service, search_model):
    [mine] = told(service, MINE, "Install packages with Crate.")
    [note] = told(service, NOTES, "Rowan installs packages with Crate in every project.", where=SHED)
    space, index = here(service), service.index(here(service))
    service.search.wake()
    assert [set(group.claims) for group in follow.to_check(space, index)] == [{mine, note}]
    checked(service, close.Group("check", (mine, note)))
    assert follow.to_check(space, index) == []
    assert len(review.applied_changes(space.repo)) == 3 and len(review.recent(space.repo, space.senders, datetime.now().astimezone() - timedelta(days=1))) == 2
    change = sent(service, MINE, "Install packages with Parcelo.\n", "2026-12-10")["receipt"]["change"]
    [new] = distilled(service, change, replaced(mine, "Install packages with Parcelo.", 1))["added"]
    assert [set(group.claims) for group in follow.to_check(space, index)] == [{new, note}]


def test_upkeep_follows_what_changed_once_everything_is_distilled(service, search_model, monkeypatch):
    told(service, MINE, FRENCH, "Install packages with Crate.")
    told(service, NOTES, "Rowan installs packages with Crate in every project.", where=SHED)
    change = sent(service, MINE, "Install packages with Crate.\n", "2026-12-10")["receipt"]["change"]
    service.search.wake()
    assert service.follow(here(service)) == 0 and len(said(service)) == 3
    distilled(service, change)
    assert service.follow(here(service)) == 0 and FRENCH not in said(service).values(), "no model is chosen, so it opens no checks"
    monkeypatch.setattr(service, "chosen", lambda: "small")
    assert service.follow(here(service)) == 1
    [item] = review.summary(here(service).repo)
    assert (item["status"], item["starts"], item["origins"]) == ("queued", "Check 2 claims against each other", ["told via check"])
    distilled(service, item["change"], skipped=False)
    assert service.follow(here(service)) == 0 and review.summary(here(service).repo) == []


@pytest.mark.parametrize("how", ["upkeep", "worksheet"])
def test_a_check_with_one_claim_left_closes_and_doesnt_hold_up_the_next(service, search_model, monkeypatch, how):
    [mine] = told(service, MINE, SPACES)
    [note, other] = told(service, NOTES, "Rowan indents with tabs.", "Rowan indents the shed plans.")
    space = here(service)
    [stuck, whole] = [receipt["change"] for receipt in follow.open_checks(space, [close.Group("check", (note, other)), close.Group("check", (mine, other))])]
    assert checked(service, close.Group("check", (mine, note)), {"op": "remove_claim", "claim": note, "by": mine, "reason": "The person says spaces."})["removed"] == [note]
    service.search.wake()
    monkeypatch.setattr(service, "chosen", lambda: "small")
    if how == "upkeep":
        service.upkeep()
    else:
        with pytest.raises(WorksheetError, match=f"no open change {stuck}"):
            service.worksheet(space, stuck)
    assert [item["change"] for item in review.summary(space.repo)] == [whole]
    assert service.worksheet(space, whole)["claims"]


def test_a_check_of_what_was_taken_out_needs_one_claim(service):
    [note] = told(service, NOTES, "Rowan installs packages with Crate.", where=SHED)
    [opened] = follow.open_checks(here(service), [close.Group("check", (note, "k999999"), gone=("Install packages with Crate.",))])
    service.refresh(here(service))
    assert [claim["id"] for claim in service.worksheet(here(service), opened["change"])["claims"]] == [note]


def test_a_change_the_model_gave_up_on_doesnt_hold_up_checks(service, search_model, monkeypatch):
    told(service, MINE, "Install packages with Crate.")
    told(service, NOTES, "Rowan installs packages with Crate in every project.", where=SHED)
    stuck = sent(service, "~/.codex/memories/barn.md", "The barn is red.\n")["receipt"]["change"]
    service.search.wake()
    monkeypatch.setattr(service, "chosen", lambda: "small")
    assert service.follow(here(service)) == 0 and service.fragmentation(here(service)).queued == 1
    report = {"id": "00000000000000ab", "part": "distill", "every": 5, "state": {"name": "small", "failures": [{"space": here(service).id, "change": stuck}]}}
    service.health.report(report)
    assert service.fragmentation(here(service)).queued == 0
    assert service.follow(here(service)) == 1


def test_a_rule_two_projects_share_is_each_ones_own(service):
    rule = "In the orchard project, run the tests with make check."
    [theirs] = told(service, f"{ORCHARD}/AGENTS.md", rule, where="pages/reference/orchard.md")
    change = sent(service, "~/Code/mill/AGENTS.md", "Run the tests with make check.\n")["receipt"]["change"]
    result = distilled(service, change, {"op": "add_source", "claim": theirs, "sources": cite(1)})
    [ours] = result["added"]
    assert "kept" in result["approvals"] and said(service) == {theirs: rule, ours: "In the mill project, run the tests with make check."}
    change = sent(service, f"{ORCHARD}/AGENTS.md", "Run the tests with just test.\n", "2026-12-10")["receipt"]["change"]
    distilled(service, change, replaced(theirs, "In the orchard project, run the tests with just test.", 1))
    assert followed(service) is None
    assert sorted(said(service).values()) == ["In the mill project, run the tests with make check.", "In the orchard project, run the tests with just test."]


@pytest.mark.parametrize("text, project, everyone", [
    ("In the orchard project, run the tests with make check.", "In the mill project, run the tests with make check.", "Run the tests with make check."),
    ("Run the tests with make check in orchard.", "Run the tests with make check in the mill project.", "Run the tests with make check."),
    ("Run the tests with make check.", "Run the tests with make check.", "Run the tests with make check."),
    ("Prune in the orchard every spring.", "Prune in the orchard every spring.", "Prune in the orchard every spring."),
])  # fmt: skip
def test_a_projects_rule_is_worded_for_where_it_goes(text, project, everyone):
    assert resolve.said_for(text, ORCHARD, "~/Code/mill") == project
    assert resolve.said_for(text, ORCHARD) == everyone
