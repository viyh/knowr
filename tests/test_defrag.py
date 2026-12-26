"""Defrag: finding what may belong together, checking what a model proposes, and applying it without losing anything."""

from datetime import datetime, timedelta

import pytest

from knowr import close, defrag, distill, lint, review, waiting
from knowr.close import Group
from knowr.index import Index
from knowr.instance import Space
from knowr.pages import parse_page
from knowr.service import Service
from knowr.tokens import TokenStore
from knowr.worksheets import Worksheets
from tests.test_index import commit, page, versions

BOAT, CREW, RULES = "pages/reference/boat.md", "pages/reference/crew.md", "pages/policy/safety.md"
RAW = "raw/2026/12/notes-00000000.md"
SETTINGS = {"enabled": True, "every": "1d", "limit": 20, "similar": 0.85, "page_size": 50}


@pytest.fixture
def boats(space):
    commit(space, {
        RAW: "Notes.\nMore notes.\n",
        BOAT: page(("Mooring", "k111111", "The boat Tern is moored at pier 4.", None), ("Engine", "k222222", "Tern has a diesel engine.", None), title="Boat"),
        CREW: page(("Notes", "k333333", "Tern is moored at pier 4 in the harbor.", "from 2026-03-01"), ("Notes 2", "k444444", "Sam steers Tern.", None), title="Crew"),
        RULES: page(("Water", "k555555", "Everyone aboard wears a life vest.", None), title="Safety"),
    })  # fmt: skip
    return space, Index(space)


def opened(space, group):
    """Opens a change for a group, the way a run does."""
    from knowr import intake

    return intake.tell(space, group.text(), channel="defrag", client="test")["change"]


def answered(boats, group, *operations):
    space, index = boats
    change, sheets = opened(space, group), Worksheets()
    sheet = distill.worksheet(index, sheets, change)
    result = distill.submit(space, index, sheets, sheet.id, {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Tidied", "operations": list(operations)})
    return change, result


def merge(*ids, text="The boat Tern is moored at pier 4 in the harbor."):
    return {"op": "merge_claims", "claims": list(ids), "text": text}


def move(path, section, *ids):
    return {"op": "move_claims", "claims": list(ids), "page": path, "section": section}


def shown(space, path):
    file = space.root / path
    return parse_page(file.read_text(), path) if file.exists() else None


SAME = Group("similar", ("k111111", "k333333"))
ALL = Group("strays", ("k333333", "k444444"), into=BOAT)
PAGES = Group("gather", pages=(RULES, BOAT, CREW))


# Finding


def test_a_group_reads_back_from_its_source():
    for group in (SAME, ALL, PAGES, Group("organize", ("k111111",), BOAT), Group("organize", ("k111111",), "pages/reference/Boats, 50%: old.md"), Group("join", pages=("pages/reference/a, b.md", CREW), into=RULES), Group("join", pages=(CREW,), into="pages/reference/new.md", title="New: a page")):
        assert close.read(group.text()) == group
    assert close.read("Defrag everything") is None


def test_claims_that_say_the_same_are_found_without_a_search_model(boats):
    space, index = boats
    commit(space, {"pages/reference/dock.md": page(("Notes", "k666666", "sam steers  Tern", None), title="Dock")})
    state = defrag.look(space, index)
    assert state.found["similar"] == [Group("similar", ("k444444", "k666666"))] and state.fragmentation is None
    [receipt], following = defrag.run(space, index, 1)
    assert following == 3 and defrag.look(space, index).open == 1 and defrag.run(space, index, 3) == ([], 3)
    review.reject(space, receipt["change"], "owner", "different Sams")
    assert defrag.look(space, index).found["similar"] == []


def test_similar_claims_come_from_meaning(space, search_model):
    commit(space, {
        BOAT: page(("Mooring", "k111111", "The sailboat is kept at the marina.", None), ("Engine", "k222222", "The sailboat's motor runs on diesel fuel.", None), title="A"),
        CREW: page(("Notes", "k333333", "The sailboat is kept in the marina.", None), ("Food", "k444444", "Lasagna needs an hour in the oven.", None), title="B"),
    })  # fmt: skip
    state = defrag.look(space, Index(space))
    assert state.found["similar"][0] == Group("similar", ("k111111", "k333333"))
    assert state.fragmentation is not None


def test_a_claim_is_fragmented_when_most_of_the_closest_are_about_one_other_subject():
    places = {f"k{number}": (BOAT, [1.0, 0.0]) for number in range(5)} | {f"k{number}": (CREW, [0.0, 1.0]) for number in range(5, 10)}
    rows = [(claim_id, path, claim_id, vector, 0.0) for claim_id, (path, vector) in places.items()]
    assert close.study(rows, 0.85).fragmentation == 0
    found = close.study([*rows, ("k10", CREW, "k10", [1.0, 0.0], 0.0)], 0.85)
    assert found.fragmentation == 1 / 11 and found.strays == {"k10": BOAT}


def study(pages, pairs=(), **more):
    return close.Study({path: tuple(ids) for path, ids in pages.items()}, 0.5, tuple(pairs), **more)


def found(pages, before=None, stage="gather", **more):
    return defrag.groups(study(pages, **more), before or defrag.Past(), SETTINGS)[stage]


def test_all_pages_are_gathered_again_once_a_fifth_of_one_is_new():
    pages = {BOAT: [f"k{number}" for number in range(10)], CREW: ["k20", "k21"]}
    assert found(pages) == [Group("gather", pages=(BOAT, CREW))]
    before = defrag.Past(gathered={BOAT: 100.0, CREW: 100.0})
    old = dict.fromkeys([claim_id for ids in pages.values() for claim_id in ids], 50.0)
    assert found(pages, before, recorded=old) == [] and found(pages, before, recorded=old | {"k1": 150.0}) == []
    assert found(pages, before, recorded=old | {"k1": 150.0, "k2": 150.0}) == [Group("gather", pages=(BOAT, CREW))]
    assert found({**pages, RULES: ["k30"]}, before, recorded=old) == [Group("gather", pages=(RULES, BOAT, CREW))]
    assert found({BOAT: ["k1"], "pages/reference/boat/sails.md": ["k2"]}) == []


def test_a_stray_is_looked_at_once_and_never_leaves_or_joins_general_rules():
    pages = {BOAT: ["k1", "k2"], CREW: ["k4", "k5"], RULES: ["k6"]}
    strays = {"k4": BOAT, "k5": RULES, "k6": BOAT}
    [group] = found(pages, stage="strays", strays=strays)
    assert group == Group("strays", ("k4",), into=BOAT)
    assert found(pages, defrag.Past([group]), "strays", strays=strays) == []


def test_a_big_page_is_looked_at_again_once_a_fifth_of_it_is_new():
    ids = [f"k{number:06}" for number in range(100)]
    [group] = found({BOAT: ids}, stage="organize")
    assert group == Group("organize", tuple(ids), BOAT)
    before = defrag.Past([group])
    assert found({BOAT: [*ids, "knew"]}, before, "organize") == []
    new = tuple(f"kn{number}" for number in range(30))
    assert found({BOAT: [*ids, *new]}, before, "organize") == [Group("organize", new, BOAT)]


def test_no_claim_is_in_two_groups_and_groups_of_similar_claims_stay_small():
    pairs = [(f"k{first}", f"k{other}", 0.9) for first in range(9) for other in range(first + 1, 9)]
    groups = found({BOAT: [f"k{number}" for number in range(9)]}, stage="similar", pairs=pairs)
    ids = [claim_id for group in groups for claim_id in group.claims]
    assert len(ids) == len(set(ids)) and all(len(group.claims) <= close.SIMILAR_CLAIMS for group in groups)


def test_a_run_is_due_when_nothing_else_waits():
    now = datetime.now().astimezone()

    def state(**fields):
        return defrag.State(0.4, {}, 9, 3, fields.get("open", 0), fields.get("queued", 0), fields.get("last"), {**SETTINGS, "enabled": fields.get("enabled", True)})

    assert defrag.due(state(), None, now)
    assert not defrag.due(state(queued=1), None, now) and not defrag.due(state(open=1), None, now) and not defrag.due(state(enabled=False), None, now)
    assert not defrag.due(state(), now - timedelta(hours=23), now) and defrag.due(state(), now - timedelta(hours=25), now)
    assert not defrag.due(state(last=(now - timedelta(hours=2)).isoformat()), None, now)


# Merging


def test_a_merge_keeps_every_source_and_the_earliest_date(boats):
    space, index = boats
    before = {row[0]: row for row in versions(index)}
    _, result = answered(boats, SAME, merge("k111111", "k333333"))
    assert result["status"] == "applied", result
    [claim, _] = shown(space, BOAT).claims
    assert (claim.id, claim.text) == ("k111111", "The boat Tern is moored at pier 4 in the harbor.")
    assert claim.footnote.replaces == ("k333333",) and claim.footnote.valid_from == "2026-03-01"
    assert [item.id for item in shown(space, CREW).claims] == ["k444444"] and "## Notes\n" not in (space.root / CREW).read_text()
    now = {row[0]: row for row in versions(index) if row[6] is None}
    assert now["k333333"][3] == "replaced" and now["k333333"][7] == "k111111"
    assert now["k111111"][4] == before["k111111"][4]


@pytest.mark.parametrize("text, problem", [
    ("The boat Tern is moored in the harbor.", "leaves out 4"),
    ("The boat Tern is moored at pier 4 in the northern harbor.", "adds northern"),
    ("The boat Tern is moored at pier 4 and 5 in the harbor.", "adds 5"),
])  # fmt: skip
def test_a_merge_cant_lose_a_number_or_make_something_up(boats, text, problem):
    _, result = answered(boats, SAME, merge("k111111", "k333333", text=text))
    assert result["status"] == "invalid" and problem in result["problems"][0]["message"]


def test_a_merge_cant_drop_a_word_that_limits_the_claim(boats):
    space, _ = boats
    commit(space, {"pages/reference/dock.md": page(("Notes", "k666666", "Never moor Tern at pier 4.", None), title="Dock")})
    _, result = answered(boats, Group("similar", ("k111111", "k666666")), merge("k111111", "k666666", text="The boat Tern is moored at pier 4."))
    assert "leaves out never" in result["problems"][0]["message"]


def test_a_merge_that_loses_words_waits_unless_the_setting_is_off(boats):
    space, _ = boats
    change, sheets = opened(space, SAME), Worksheets()
    sheet = distill.worksheet(boats[1], sheets, change)
    answer = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Tidied", "operations": [merge("k111111", "k333333", text="The boat Tern is moored at pier 4.")]}
    first, result = (distill.submit(space, boats[1], sheets, sheet.id, answer) for _ in range(2))
    assert first["status"] == "invalid" and "leaves out: harbor" in first["problems"][0]["message"]
    assert result["status"] == "waiting" and "without the words: harbor" in result["approvals"]
    [again] = waiting.recheck(space, dry_run=True)
    assert again["now"] == again["was"]
    path = space.root / ".knowr" / "approvals.yaml"
    path.write_text(path.read_text().replace("merge: true", "merge: false"))
    space.repo.run("commit", "--quiet", "--all", "--message", "rules")
    [again] = waiting.recheck(Space(space.name, space.root, space.cache))
    assert again["status"] == "applied"


def test_the_strongest_claim_is_the_one_that_stays(boats):
    space, index = boats
    sheet = distill.worksheet(index, Worksheets(), opened(space, SAME))
    sheet.document["claims"][0]["strength"] = "imported"
    submission = {"summary": "", "operations": [merge("k111111", "k333333")]}
    assert defrag.tidy(submission, distill.Base.load(space.repo, sheet.base), sheet)["operations"][0]["claims"] == ["k333333", "k111111"]


def test_claims_the_worksheet_doesnt_list_are_left_alone(boats):
    _, result = answered(boats, SAME, merge("k111111", "k222222"))
    assert result["problems"][0]["message"] == "the worksheet has no claim k222222"


def test_when_every_try_fails_the_claims_stay_as_they_are(boats):
    space, index = boats
    before = (space.root / BOAT).read_text()
    change, sheets = opened(space, SAME), Worksheets()
    sheet = distill.worksheet(index, sheets, change)
    bad = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Tidied", "operations": [merge("k111111", "k333333", text="Gone.")]}
    results = [distill.submit(space, index, sheets, sheet.id, bad) for _ in range(3)]
    assert [result["status"] for result in results] == ["invalid", "invalid", "applied"]
    assert (space.root / BOAT).read_text() == before and defrag.look(space, index).open == 0


# Moving


def test_a_moved_claim_keeps_its_id_sources_and_dates_and_an_empty_page_goes(boats):
    space, index = boats
    before = {claim.id: claim for claim in shown(space, CREW).claims}
    recorded = {row[0]: row[5] for row in versions(index)}
    commit(space, {"pages/reference/later.md": page(("Notes", "k777777", "Later.", None))}, day="2026-12-09")
    _, result = answered(boats, ALL, move(BOAT, "Mooring", "k333333"), move(BOAT, "Crew", "k444444"))
    assert result["status"] == "applied", result
    after = {claim.id: claim for claim in shown(space, BOAT).claims}
    for claim_id in ("k333333", "k444444"):
        assert (after[claim_id].text, after[claim_id].footnote) == (before[claim_id].text, before[claim_id].footnote)
    assert after["k444444"].section == ("Crew",) and shown(space, CREW) is None
    rows = {row[0]: row for row in versions(index)}
    assert len(versions(index)) == len(rows) and rows["k444444"][1] == BOAT and rows["k444444"][5] == recorded["k444444"]
    index.rebuild()
    assert {row[0]: row for row in versions(index)} == rows


def test_a_page_with_text_of_its_own_stays(boats):
    space, _ = boats
    path = space.root / CREW
    path.write_text(path.read_text().replace("# Crew\n", "# Crew\n\nWho sails with us.\n"))
    space.repo.run("commit", "--quiet", "--all", "--message", "edit")
    answered(boats, ALL, move(BOAT, "Crew", "k333333", "k444444"))
    assert shown(space, CREW).claims == [] and "Who sails with us." in path.read_text() and "## Notes" not in path.read_text()


def test_claims_can_move_to_a_new_page(boats):
    space, _ = boats
    create = {"op": "create_page", "page": "engine.md", "kind": "reference", "title": "Engine", "sections": [], "keywords": None}
    group = Group("organize", ("k111111", "k222222"), BOAT)
    _, result = answered(boats, group, create, move("engine.md", "Parts", "k222222"))
    assert result["status"] == "applied", result
    assert [claim.id for claim in shown(space, "pages/reference/engine.md").claims] == ["k222222"]
    _, result = answered(boats, Group("organize", ("k111111",), BOAT), {**create, "page": "sails.md"})
    assert "nothing moves to" in result["problems"][0]["message"]


def test_undoing_a_defrag_puts_everything_back(boats):
    space, index = boats
    before = {path: {claim.id: (claim.text, claim.footnote, claim.section) for claim in shown(space, path).claims} for path in (BOAT, CREW)}
    change, _ = answered(boats, ALL, move(BOAT, "Crew", "k333333", "k444444"))
    review.undo(space, change, "owner", "a page of its own")
    assert {path: {claim.id: (claim.text, claim.footnote, claim.section) for claim in shown(space, path).claims} for path in (BOAT, CREW)} == before
    change, _ = answered(boats, SAME, merge("k111111", "k333333"))
    review.undo(space, change, "owner", "not the same")
    assert {path: {claim.id: (claim.text, claim.footnote, claim.section) for claim in shown(space, path).claims} for path in (BOAT, CREW)} == before
    [first] = [row[5] for row in versions(index) if row[0] == "k222222"]
    with index.reading() as snapshot:
        assert close.study(close.claims(snapshot.con), 0.85).recorded["k111111"] == close.study(close.claims(snapshot.con), 0.85).recorded["k222222"], first
    assert {row[0] for row in versions(index) if row[6] is None and row[3] == "current"} == {"k111111", "k222222", "k333333", "k444444", "k555555"}
    assert SAME not in defrag.look(space, index).found["similar"]


def test_a_reviewer_sees_what_moved_and_what_merged(boats):
    space, _ = boats
    change, _ = answered(boats, ALL, move(BOAT, "Crew", "k444444"))
    pages = {entry["page"]: entry["claims"] for entry in review.detail(space.repo, change)["pages"]}
    assert [(claim["change"], claim["text"], claim["from"]) for claim in pages[BOAT]] == [("moved", "Sam steers Tern.", CREW)] and CREW not in pages
    change, _ = answered(boats, SAME, merge("k111111", "k333333"))
    [claim] = [claim for entry in review.detail(space.repo, change)["pages"] for claim in entry["claims"]]
    assert claim["change"] == "merged" and claim["was"] == ["The boat Tern is moored at pier 4.", "Tern is moored at pier 4 in the harbor."]


def test_a_dispute_names_two_claims(boats):
    operation = {"op": "dispute_claims", "claims": ["k111111", "k333333", "k111111"], "note": "They differ."}
    _, result = answered(boats, SAME, operation)
    assert result["status"] == "invalid" and "name two claims" in result["problems"][0]["message"]


def test_a_merge_into_a_claim_with_a_history_counts(boats):
    space, index = boats
    commit(space, {BOAT: page(("Mooring", "k111111", "The boat Tern is moored at pier 4.", "replaces k999999: moved from pier 3"), title="Boat")})
    assert answered(boats, SAME, merge("k111111", "k333333"))[1]["status"] == "applied"
    assert defrag.look(space, index).merged == 1


def test_two_claims_that_disagree_become_a_dispute(boats):
    space, _ = boats
    change, result = answered(boats, SAME, {"op": "dispute_claims", "claims": ["k111111", "k333333"], "note": "Which pier."})
    assert result["status"] == "applied" and shown(space, BOAT).claims[0].footnote.disputes == ("k333333",)


def test_a_projects_rules_cant_reach_other_projects_through_a_move(boats):
    space, index = boats
    raw = "raw/2026/12/rules-00000000"
    commit(space, {
        f"{raw}.md": "Haul the nets at dawn.\n",
        f"{raw}.json": '{"origin": {"tool": "projects", "project": "~/src/crew", "path": "~/src/crew/AGENTS.md"}}',
        CREW: page(("Rules", "k666666", "Haul the nets at dawn.", None), title="Crew").replace(RAW, f"{raw}.md"),
    })  # fmt: skip
    _, result = answered(boats, Group("strays", ("k666666",), into=BOAT), move(BOAT, "Rules", "k666666"))
    assert result["status"] == "waiting" and "isn't the project's own" in result["approvals"]
    [again] = waiting.recheck(space, dry_run=True)
    assert again["now"] == again["was"]


# Gathering


def join(title, *pages):
    return {"op": "join_pages", "title": title, "pages": list(pages)}


def test_gathered_pages_become_sections_of_their_main_page(boats):
    space, index = boats
    sails = "pages/reference/crew/sails.md"
    commit(space, {
        sails: page(("Care", "k666666", "Rinse the sails.", None), title="Crew sails"),
        "pages/procedure/launch.md": page(("Before", "k777777", "Check the bilge.", None), title="Launch"),
    })  # fmt: skip
    _, result = answered(boats, Group("gather", pages=(BOAT, CREW, sails, RULES, "pages/procedure/launch.md")), join("Boat", "boat.md", "crew.md", "launch.md", "safety.md"), join("Sails", sails))
    assert result["status"] == "applied", result
    assert {claim.id: claim.section for claim in shown(space, BOAT).claims} == {
        "k111111": ("Mooring",), "k222222": ("Engine",), "k333333": ("Crew", "Notes"), "k444444": ("Crew", "Notes 2"),
        "k555555": ("Rules", "Safety", "Water"), "k777777": ("Steps", "Launch", "Before"),
    }  # fmt: skip
    assert [claim.section for claim in shown(space, "pages/reference/boat/sails.md").claims] == [("Care",)]
    assert all(shown(space, path) is None for path in (CREW, RULES, sails))
    assert defrag.look(space, index).as_dict() | {"gather": 0, "gathered": 3, "subpages": 1, "pages": 2} == defrag.look(space, index).as_dict()
    from knowr.ask import ask

    assert "Subpages:\n- pages/reference/boat/sails.md: Crew sails" in ask(index, page=BOAT)
    assert "Part of:\n- pages/reference/boat.md: Boat" in ask(index, page="pages/reference/boat/sails.md")


def test_each_subject_is_gathered_in_a_change_of_its_own_that_can_be_undone(boats):
    space, index = boats
    commit(space, {"pages/reference/dock.md": page(("A", "k666666", "The dock is long.", None), title="Dock"), "pages/status/dock.md": page(("A", "k777777", "The dock is closed.", None), title="Dock")})
    group = Group("gather", pages=(RULES, BOAT, CREW, "pages/reference/dock.md", "pages/status/dock.md"))
    answered(boats, group, join("Sailing", BOAT, CREW), join("Dock", "pages/reference/dock.md", "pages/status/dock.md"), join("Safety", RULES))
    assert [claim.section for claim in shown(space, "pages/reference/dock.md").claims] == [("A",), ("Status", "A")]
    changes = {entry["summary"]: entry["change"] for entry in review.applied_changes(space.repo)}
    review.undo(space, changes["Gather 2 pages into Sailing"], "owner", "two subjects")
    assert shown(space, "pages/reference/sailing.md") is None and len(shown(space, CREW).claims) == 2 and shown(space, "pages/status/dock.md") is None
    change, sheets = opened(space, group), Worksheets()
    sheet = distill.worksheet(index, sheets, change)
    assert sheet.document["apart"] == [[BOAT, "pages/reference/sailing.md"], [CREW, "pages/reference/sailing.md"]]
    result = distill.submit(space, index, sheets, sheet.id, {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Again", "operations": [join("Sailing", BOAT, CREW)]})
    assert any("a person kept" in item["message"] for item in result["problems"])


@pytest.mark.parametrize("operations, problem", [
    ([join("Boat", BOAT)], f"in no subject yet; add each to the one it's about, or to one of its own: {RULES}, {CREW}"),
    ([join("Boat", BOAT, "pages/reference/nowhere.md")], "no page pages/reference/nowhere.md"),
    ([join("Crew", BOAT, RULES), join("Boat", CREW)], "the page named for this subject, is in operation 1"),
    ([join("Boat", BOAT, CREW), join("boat", RULES)], "operation 0 already has this subject"),
    ([join("Sailing", "pages/reference/sailing.md")], "no page pages/reference/sailing.md"),
    ([join("Sailing")], "name at least one page"),
])  # fmt: skip
def test_a_gather_that_cant_work_is_sent_back(boats, operations, problem):
    _, result = answered(boats, PAGES, *operations)
    assert result["status"] == "invalid" and problem in " ".join(item["message"] for item in result["problems"])


def test_a_subject_with_no_page_of_its_name_gets_one(boats):
    space, _ = boats
    _, result = answered(boats, PAGES, join("Sailing", BOAT, CREW), join("Rules for everyone", RULES))
    assert result["status"] == "applied", result
    assert {claim.section[0] for claim in shown(space, "pages/reference/sailing.md").claims} == {"Boat", "Crew"}
    assert shown(space, BOAT) is None and len(shown(space, RULES).claims) == 1


def test_pages_of_one_name_in_two_subjects_get_a_second_look(boats):
    space, index = boats
    commit(space, {"pages/status/boat.md": page(("A", "k666666", "The boat is dry.", None), title="Boat work")})
    group = Group("gather", pages=(*PAGES.pages, "pages/status/boat.md"))
    _, result = answered(boats, group, join("Boat", BOAT, CREW), join("Boat work", "pages/status/boat.md"), join("Safety", RULES))
    assert result["status"] == "invalid" and "have one name but are in different subjects" in result["problems"][0]["message"]


def test_a_rules_page_named_as_the_main_page_gives_way_to_a_reference_page(boats):
    space, _ = boats
    _, result = answered(boats, PAGES, join("Safety", RULES, CREW), join("Boat", BOAT))
    assert result["status"] == "applied", result
    assert {claim.section[0] for claim in shown(space, "pages/reference/safety.md").claims} == {"Rules", "Crew"} and shown(space, RULES) is None


def test_undoing_a_gather_never_brings_back_a_second_copy(boats):
    space, _ = boats
    answered(boats, PAGES, join("Boat", BOAT, CREW), join("Safety", RULES))
    [change] = [entry["change"] for entry in review.applied_changes(space.repo) if entry["summary"] == "Gather 1 page into Boat"]
    answered(boats, Group("strays", ("k333333",), into=RULES), move(RULES, "Mooring", "k333333"))
    review.undo(space, change, "owner", "a page of its own")
    places = [(claim.id, path) for path in (BOAT, CREW, RULES) for claim in shown(space, path).claims]
    assert sorted(places) == [("k111111", BOAT), ("k222222", BOAT), ("k333333", RULES), ("k444444", CREW), ("k555555", RULES)]


def test_undoing_a_gather_leaves_a_claim_that_changed_since_on_one_page(boats):
    space, _ = boats
    answered(boats, PAGES, join("Boat", BOAT, CREW), join("Safety", RULES))
    [change] = [entry["change"] for entry in review.applied_changes(space.repo) if entry["summary"] == "Gather 1 page into Boat"]
    commit(space, {BOAT: (space.root / BOAT).read_text().replace("Sam steers Tern.", "Sam steers Tern and Heron.")})
    result = review.undo(space, change, "owner", "a page of its own")
    assert [line.split()[0] for line in result["kept"]] == ["k444444"]
    places = [(claim.id, path) for path in (BOAT, CREW, RULES) for claim in shown(space, path).claims]
    assert sorted(places) == [("k111111", BOAT), ("k222222", BOAT), ("k333333", CREW), ("k444444", BOAT), ("k555555", RULES)]


def test_a_join_shortens_headings_that_are_too_long(boats):
    space, _ = boats
    commit(space, {CREW: page(("Watch " * 18, "k333333", "Sam takes the first watch.", None), title="Crew " * 20 + "list")})
    answered(boats, PAGES, join("Boat", BOAT, CREW), join("Safety", RULES))
    assert shown(space, CREW) is None
    [claim] = [claim for claim in shown(space, BOAT).claims if claim.id == "k333333"]
    assert len(" > ".join(claim.section)) <= 120 and claim.section[0].startswith("Crew Crew")


def test_a_join_leaves_out_what_cant_move_and_never_stays_open(boats):
    space, index = boats
    commit(space, {BOAT: (space.root / BOAT).read_text().replace("## Engine", "## Crew\n\nOne.\n\n## Crew\n\nTwo.\n\n## Engine")})
    answered(boats, PAGES, join("Boat", BOAT, CREW), join("Safety", RULES))
    assert {claim.id for claim in shown(space, CREW).claims} == {"k333333", "k444444"}
    assert defrag.look(space, index).open == 0


def test_a_model_cant_answer_a_join(boats):
    space, _ = boats
    change, result = answered(boats, Group("join", pages=(CREW,), into=BOAT), move(RULES, "Water", "k111111"))
    assert result["status"] == "applied" and shown(space, CREW) is None
    assert {claim.id for claim in shown(space, BOAT).claims} == {"k111111", "k222222", "k333333", "k444444"}


def test_a_gather_whose_last_try_has_no_operations_changes_nothing(boats):
    space, index = boats
    change, sheets = opened(space, PAGES), Worksheets()
    sheet = distill.worksheet(index, sheets, change)
    answer = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Filed", "operations": None}
    assert [distill.submit(space, index, sheets, sheet.id, answer)["status"] for _ in range(3)] == ["invalid", "invalid", "applied"]


# Organizing


def layout(space, *moves, count=30):
    """Organizes a page of this many claims, with subpages for (path, claims, section)."""
    ids = [f"k{number:06}" for number in range(count)]
    path = "pages/reference/fleet.md"
    commit(space, {RAW: "Notes.\n", path: page(*((f"S{number}", claim_id, f"Boat {number} is sound.", None) for number, claim_id in enumerate(ids)), title="Fleet")})
    operations, new = [], set()
    for target, claims, section in moves:
        if target not in new:
            new.add(target)
            operations.append({"op": "create_page", "page": target, "kind": "reference", "title": "Fleet " + target.rpartition("/")[2], "sections": [], "keywords": None})
        operations.append(move(target, section, *ids[claims]))
    return answered((space, Index(space)), Group("organize", tuple(ids), path), *operations)[1]


def test_a_big_page_gets_subpages_and_stays_one_subject(space):
    result = layout(space, ("fleet/races.md", slice(0, 12), "Spring"))
    assert result["status"] == "applied", result
    assert len(shown(space, "pages/reference/fleet/races.md").claims) == 12 and len(shown(space, "pages/reference/fleet.md").claims) == 18


@pytest.mark.parametrize("moves, problem", [
    ([("fleet/races.md", slice(0, 9), "Spring")], "too few for a subpage"),
    ([("fleet/races/spring.md", slice(0, 12), "Spring")], "goes right in its main page's folder"),
    ([("fleet/races.md", slice(0, 12), "Spring"), ("fleet/races.md", slice(12, 14), "Rules")], "rules stay on the main page"),
    ([("fleet/races.md", slice(0, 30), "Spring")], "leaves nothing on the main page"),
])  # fmt: skip
def test_a_layout_that_scatters_a_subject_is_sent_back(space, moves, problem):
    result = layout(space, *moves)
    assert result["status"] == "invalid" and problem in " ".join(item["message"] for item in result["problems"])


def test_a_page_that_stays_big_gets_a_second_look(space):
    path = space.root / ".knowr/config.yaml"
    path.write_text(path.read_text().replace("page_size: 50", "page_size: 20"))
    result = layout(space)
    assert result["status"] == "invalid" and "would still have 30 claims, over 20" in result["problems"][0]["message"]


def test_topics_a_model_leaves_on_a_big_page_get_subpages(space):
    config = space.root / ".knowr/config.yaml"
    config.write_text(config.read_text().replace("page_size: 50", "page_size: 20"))
    names = ["Races"] * 14 + ["Rules"] * 12 + ["Repairs"] * 11 + ["Crew"] * 3
    claims = [(name, f"k{number:06}", f"Boat {number} is sound.", None) for number, name in enumerate(names)]
    fleet = "pages/reference/fleet.md"
    commit(space, {RAW: "Notes.\n", fleet: page(*claims, title="Fleet")})
    index, sheets = Index(space), Worksheets()
    sheet = distill.worksheet(index, sheets, opened(space, Group("organize", tuple(claim[1] for claim in claims), fleet)))
    answer = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "No changes.", "operations": []}
    assert distill.submit(space, index, sheets, sheet.id, answer)["status"] == "invalid"
    assert distill.submit(space, index, sheets, sheet.id, answer)["status"] == "applied"
    pages = {path: [claim.id for claim in shown(space, path).claims] for path in (fleet, "pages/reference/fleet/races.md", "pages/reference/fleet/repairs.md")}
    assert [len(ids) for ids in pages.values()] == [15, 14, 11]
    assert sorted(claim_id for ids in pages.values() for claim_id in ids) == [claim[1] for claim in claims]
    [change] = review.applied_changes(space.repo)
    assert change["summary"] == "Move to subpages: Races, Repairs"


def test_a_topic_stays_when_its_subpage_cant_take_it(space):
    config = space.root / ".knowr/config.yaml"
    config.write_text(config.read_text().replace("page_size: 50", "page_size: 20"))
    fleet, races = "pages/reference/fleet.md", "pages/reference/fleet/races.md"
    names = ["Races > Spring"] * 12 + ["Crew"] * 6 + ["Repairs"] * 6
    claims = [(name, f"k{number:06}", f"Boat {number} is sound.", None) for number, name in enumerate(names)]
    commit(space, {RAW: "Notes.\n", fleet: page(*claims, title="Fleet").replace("## Races > Spring", "### Spring").replace("### Spring", "## Races\n\n### Spring", 1), races: "# Races\n\n## Spring\n\nOne.\n\n## Spring\n\nTwo.\n"})
    index, sheets = Index(space), Worksheets()
    sheet = distill.worksheet(index, sheets, opened(space, Group("organize", tuple(claim[1] for claim in claims), fleet)))
    answer = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "No changes.", "operations": []}
    results = [distill.submit(space, index, sheets, sheet.id, answer) for _ in range(2)]
    assert results[-1]["status"] == "applied" and len(shown(space, fleet).claims) == 24


# Running


def test_the_service_runs_it_when_its_time_and_on_request(instance, monkeypatch):
    service = Service(instance, TokenStore(instance.root / "tokens.yaml"))
    monkeypatch.setattr(service, "chosen", lambda: "tern")
    space = instance.space("me")
    commit(space, {RAW: "Notes.\n", BOAT: page(("A", "k111111", "Tern is blue.", None)), CREW: page(("A", "k222222", "Tern is blue.", None))})
    service.health.paused = {"distill"}
    assert service.defrag(space, wait=True) == []
    service.health.paused = set()
    [receipt] = service.defrag(space, wait=True)
    assert service.fragmentation(space).as_dict() | {"last": None} == {
        "fragmentation": None, "gather": 0, "strays": 0, "similar": 1, "organize": 0, "gathered": 0, "merged": 0, "subpages": 0,
        "claims": 2, "pages": 2, "open": 1, "ahead": 1, "stage": "gather", "last": None, "enabled": True, "every": "1d",
    }  # fmt: skip
    assert service.defrag(space) == []
    assert distill.worksheet(service.index(space), service.worksheets) is None
    sheet = service.worksheet(space, receipt["change"])
    assert sheet["answer_with"] == ["join_pages"] and [entry["says"] for entry in sheet["pages"]] == [["Tern is blue."], ["Tern is blue."]]
    answer = {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "One boat", "operations": [{"op": "join_pages", "title": "Boat", "pages": [BOAT, CREW]}]}
    assert service.submit(space, answer, None)["status"] == "applied"
    state = service.fragmentation(space)
    assert (state.pages, state.gathered, state.open) == (1, 1, 1)
    [change] = [item["change"] for item in review.summary(space.repo)]
    assert service.worksheet(space, change)["answer_with"] == ["merge_claims", "dispute_claims"]
    service.close()


def test_a_defrag_whose_claims_are_gone_closes(boats):
    space, index = boats
    change = opened(space, SAME)
    commit(space, {CREW: None})
    defrag.close_gone(space, index)
    assert review.summary(space.repo) == [] and space.repo.resolve(f"refs/heads/knowr/rejected/{change}")


def test_a_defrag_the_model_gave_up_on_doesnt_hold_up_the_next(boats):
    space, index = boats
    change = opened(space, SAME)
    state = defrag.look(space, index)
    assert (state.open, state.stage) == (1, "similar") and defrag.run(space, index) == ([], 0)
    state = defrag.look(space, index, {change})
    assert (state.open, state.stage) == (0, None) and defrag.run(space, index, aside={change}) != ([], 0)


def test_searches_and_lint_leave_defrag_to_itself(boats):
    from knowr.ask import ask

    space, index = boats
    opened(space, SAME)
    assert "Defrag" not in ask(index, "defrag similar claims k111111")
    commit(space, {"pages/reference/dock.md": page(("Notes", "k666666", "Sam steers Tern.", None), title="Dock")})
    assert "duplicate" in {item.code for item in lint.lint(space, index)}
    assert not any("duplicate" in (space.repo.show(f"refs/heads/knowr/c/{receipt['change']}", receipt["source"]).decode()) for receipt in lint.open_worksheets(space, index))


@pytest.mark.parametrize("group, name", [
    (Group("gather", pages=(BOAT, CREW)), "Gather 2 pages by subject"),
    (Group("join", into=BOAT, pages=(CREW,)), "Gather 1 page into boat"),
    (Group("join", into="pages/reference/sailing.md", pages=(BOAT, CREW), title="Sailing"), "Gather 2 pages into Sailing"),
    (Group("strays", ("k111111",), into=BOAT), "Look at 1 stray claim for boat"),
    (Group("similar", ("k111111", "k222222")), "Merge 2 similar claims"),
    (Group("organize", ("k111111",), BOAT), "Organize boat"),
])  # fmt: skip
def test_an_open_defrag_is_listed_by_what_it_does(boats, group, name):
    space, _ = boats
    opened(space, group)
    assert [item["starts"] for item in review.summary(space.repo)] == [name]


def test_only_a_join_a_person_rejected_keeps_pages_apart(boats):
    space, index = boats

    def apart():
        with index.reading() as snapshot:
            return defrag.past(space, defrag.earlier(snapshot.con)).apart

    review.reject(space, opened(space, Group("join", into=BOAT, pages=(CREW,))), defrag.CLOSER, "its claims have changed since")
    assert apart() == set()
    review.reject(space, opened(space, Group("join", into=BOAT, pages=(RULES,))), "owner", "rules of their own")
    assert apart() == {frozenset((BOAT, RULES))}


def test_a_first_try_that_is_the_only_one_gets_no_second_look(boats):
    space, _ = boats
    (space.root / ".knowr" / "config.yaml").write_text("version: 0\ntell:\n  max_submissions: 1\n")
    space.repo.run("commit", "--quiet", "--all", "--message", "settings")
    _, result = answered((Space(space.name, space.root, space.cache), boats[1]), SAME, merge("k111111", "k333333", text="The boat Tern is moored at pier 4."))
    assert result["status"] == "waiting" and "without the words: harbor" in result["approvals"]


def ruled(space, *operations, pages=(), group=None):
    """Answers an organize of a page with 12 rules and 20 other claims, and another subject's page."""
    rules, notes = [f"k{number:06}" for number in range(12)], [f"k{number:06}" for number in range(100, 120)]
    fleet = "pages/reference/fleet.md"
    body = "".join(f"\n## {head}\n\n" + "\n".join(f"- {claim_id} is so.[^{claim_id}]" for claim_id in ids) + "\n" for head, ids in (("Rules", rules), ("Notes", notes)))
    text = page(("Top", "k999999", "Boats float.", None), title="Fleet")
    note = next(line for line in text.splitlines() if line.startswith("[^k999999]:"))
    text = text.replace(note, "").rstrip() + "\n" + body + "\n" + "\n".join(note.replace("k999999", claim_id) for claim_id in ("k999999", *rules, *notes)) + "\n"
    commit(space, {RAW: "Notes.\n", fleet: text, CREW: page(("Rules", "k888888", "Crews rest.", None), title="Crew")})
    return answered((space, Index(space)), group or Group("organize", (*rules, *notes), fleet), *operations)[1]


NEW = {"op": "create_page", "page": "pages/reference/fleet/upkeep.md", "kind": "reference", "title": "Fleet upkeep", "sections": [], "keywords": None}


def test_a_rule_stays_a_rule_when_its_page_is_organized(space):
    result = ruled(space, NEW, move(NEW["page"], "Upkeep", "k000001", "k000002", *(f"k{number:06}" for number in range(100, 112))))
    assert result["status"] == "applied", result
    kept = [claim.id for claim in shown(space, "pages/reference/fleet.md").claims if claim.section[0] == "Rules"]
    assert len(kept) == 12 and len(shown(space, NEW["page"]).claims) == 12


def test_an_answer_that_only_moves_rules_off_is_sent_back(space):
    result = ruled(space, NEW, move(NEW["page"], "Upkeep", *(f"k{number:06}" for number in range(12))))
    assert result["status"] == "invalid" and "would stop being rules there" in result["problems"][0]["message"]


def test_a_rule_can_move_to_another_subjects_rules(space):
    result = ruled(space, move(CREW, "Rules", "k000001"))
    assert result["status"] == "applied" and [claim.id for claim in shown(space, CREW).claims] == ["k888888", "k000001"]


def test_organizing_puts_nothing_on_a_policy_page(space):
    commit(space, {RULES: page(("Water", "k555555", "Everyone aboard wears a life vest.", None), title="Safety")})
    result = ruled(space, move(RULES, "Water", "k000001"))
    assert result["status"] == "invalid" and "policy pages are only for rules that apply everywhere" in result["problems"][0]["message"]


def test_a_merge_keeps_the_rule(boats):
    space, index = boats
    commit(space, {RULES: page(("Water", "k555555", "Everyone aboard wears a life vest.", None), title="Safety")})
    sheet = distill.worksheet(index, Worksheets(), opened(space, Group("similar", ("k111111", "k555555"))))
    sheet.document["claims"][-1]["strength"] = "imported"
    submission = {"summary": "", "operations": [merge("k111111", "k555555")]}
    assert defrag.tidy(submission, distill.Base.load(space.repo, sheet.base), sheet)["operations"][0]["claims"] == ["k555555", "k111111"]


def test_a_policy_page_is_never_organized_and_organized_claims_make_no_page_due():
    ids = tuple(f"k{number:06}" for number in range(60))
    study = close.Study({RULES: ids, BOAT: ("k111111",)})
    past = defrag.Past(gathered={BOAT: 1.0, RULES: 1.0})
    assert defrag.groups(study, past, SETTINGS)["organize"] == []
    study = close.Study({CREW: ids, BOAT: ("k111111",)})
    past = defrag.Past(gathered={BOAT: 1.0}, organized=set(ids))
    assert defrag.groups(study, past, SETTINGS)["gather"] == []
    assert len(defrag.groups(study, defrag.Past(gathered={BOAT: 1.0}), SETTINGS)["gather"]) == 1


@pytest.mark.parametrize("title", ["Policy", "General rules", "Reference"])
def test_pages_cant_join_under_a_kind_of_page(boats, title):
    _, result = answered(boats, PAGES, join(title, BOAT, CREW), join("Safety", RULES))
    assert result["status"] == "invalid" and "is a kind of page, not a subject" in result["problems"][0]["message"]


def test_the_health_page_says_what_is_being_distilled_and_the_stage(instance, monkeypatch):
    service = Service(instance, TokenStore(instance.root / "tokens.yaml"))
    monkeypatch.setattr(service, "chosen", lambda: "tern")
    space = instance.space("me")
    commit(space, {RAW: "Notes.\n", BOAT: page(("A", "k111111", "Tern is blue.", None)), CREW: page(("A", "k222222", "Tern is blue.", None))})

    def doing():
        now = service.defragging(space)
        return now["running"], now["stage"], now["done"], now["open"]

    assert doing() == (False, None, 0, 0)
    [receipt] = service.defrag(space)
    assert doing() == (True, "gather", 0, 1)
    assert service.named({"working": {"space": "me", "change": receipt["change"]}})["working"]["name"] == "Gather 2 pages by subject"
    assert service.named({"working": {"space": "gone", "change": "c0000000"}})["working"]["name"] is None
    assert service.named({"working": None}) == {"working": None}
    sheet = service.worksheet(space, receipt["change"])
    operations = [join("Boat", BOAT), join("Crew", CREW)]
    assert service.submit(space, {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Filed", "operations": operations}, None)["status"] == "applied"
    service.defrag(space, wait=True)
    assert doing() == (True, "similar", 0, 1)
    service._opened["me"] = 3
    assert doing() == (True, "similar", 2, 1)
    service.close()


def test_a_name_is_how_a_source_starts():
    assert review.starts("# Harbor notes\n\nIt closes at dusk.\n") == "Harbor notes"
    assert review.starts("Defrag pages: pages/reference/boat.md\n") == "Defrag pages: pages/reference/boat.md"
    assert review.starts(PAGES.text(), ours=True) == "Gather 3 pages by subject"


def test_the_log_says_what_a_defrag_looked_at(boats):
    space, _ = boats
    answered(boats, SAME)
    answered(boats, Group("strays", ("k444444",), into=BOAT), move(BOAT, "Crew", "k444444"))
    found = review.recent(space.repo, datetime.now().astimezone() - timedelta(hours=1))
    assert [(item["name"], item["counts"]) for item in found if item["sources"] == ["told via defrag"]] == [("Look at 1 stray claim for boat", {"move_claims": 1}), ("Merge 2 similar claims", {})]
    since = datetime.now().astimezone() - timedelta(hours=1)
    assert review.recent(space.repo, since, 1) == found[:1] and review.recent(space.repo, datetime.now().astimezone() + timedelta(hours=1)) == []
