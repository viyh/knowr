"""Archiving a claim or a page, and everything that then leaves it out."""

from datetime import UTC, datetime

import pytest

from knowr import archive, browse, close, distill, intake, lint, review
from knowr.ask import AskError, Narrow, answer, summary
from knowr.index import Index
from knowr.operations import Base
from knowr.pages import parse_page
from knowr.review import ReviewError
from knowr.worksheets import Worksheets
from tests.test_index import commit, page, versions

RAW = "raw/2026/12/notes-00000000.md"
BOAT, REPAIRS, RULES = "pages/reference/boat.md", "pages/reference/boat/repairs.md", "pages/policy/safety.md"


@pytest.fixture
def boats(space):
    commit(space, {
        RAW: "Notes.\n",
        BOAT: page(("Mooring", "k111111", "Tern is moored at pier 4.", None), ("Engine", "k222222", "Tern has a diesel engine.", None), title="Boat"),
        REPAIRS: page(("Hull", "k333333", "The hull was painted green.", None), title="Boat repairs"),
        RULES: page(("Water", "k555555", "Everyone aboard wears a life vest.", None), title="Safety"),
    })  # fmt: skip
    return space, Index(space)


def ids(answered):
    return [item.claim_id for item in answered.shown]


def test_an_archived_claim_is_left_out_until_asked_for(boats):
    space, index = boats
    done = archive.archive(space, "k222222", "sam")
    assert (done["claims"], done["pages"]) == (1, [BOAT])
    assert browse.claim(index, "k222222")["versions"][0]["archived"][:10] == datetime.now().date().isoformat()
    text = (space.root / BOAT).read_text()
    assert "Tern has a diesel engine.[^k222222]" in text and "[^k222222]: raw/2026/12/notes-00000000.md#L1 | archived 20" in text
    assert answer(index, "diesel").text.endswith("No matches.")
    assert answer(index, "diesel", narrow=Narrow(exact=True)).found == 0
    assert "diesel" in answer(index, "diesel pier").text.splitlines()[-1]
    found = answer(index, "diesel", archived=True)
    assert ids(found) == ["k222222"] and "archived]" in found.text
    assert ids(answer(index, "diesel", narrow=Narrow(exact=True, archived=True))) == ["k222222"]
    shown = answer(index, page=BOAT).text
    assert "pier 4" in shown and "diesel" not in shown and "Engine" not in shown and "1 claim" in shown
    assert "diesel" in answer(index, page=BOAT, archived=True).text
    assert "Engine" not in answer(index).text


def test_an_archived_claim_shows_on_its_page_and_in_its_history(boats):
    space, index = boats
    archive.archive(space, "k222222", "sam")
    seen = browse.page(index, BOAT)
    assert [section["path"] for section in seen["sections"]] == [["Mooring"]]
    assert [(item["id"], item["archived"]) for item in seen["archived"]] == [("k222222", True)] and not seen["is_archived"]
    claim = browse.claim(index, "k222222")
    assert claim["versions"][0]["status"] == "archived" and claim["sources"][0]["path"] == RAW
    assert browse.overview(space, index)["claims"] == 3


def test_archiving_a_page_takes_its_subpages_and_undo_brings_them_back(boats):
    space, index = boats
    before = {path: (space.root / path).read_text() for path in (BOAT, REPAIRS)}
    done = archive.archive(space, BOAT, "sam")
    assert (done["claims"], done["pages"]) == (3, [BOAT, REPAIRS])
    seen = browse.overview(space, index)
    assert [item["path"] for item in seen["pages"]] == [RULES]
    assert [(item["path"], item["claims"]) for item in seen["archived"]] == [(BOAT, 2), (REPAIRS, 1)]
    assert "boat" not in answer(index).text.lower() and "boat" not in summary(index).lower()
    assert answer(index, "boat").text.endswith("No matches.")
    with pytest.raises(AskError, match="is archived"):
        answer(index, page=BOAT)
    assert "diesel" in answer(index, page=BOAT, archived=True).text
    assert browse.page(index, BOAT)["is_archived"]
    (entry,) = review.recent(space.repo, space.senders, datetime(2026, 12, 2, tzinfo=UTC))
    assert entry["summary"] == "Archived Boat, 3 claims" and entry["decision"] == "archived by sam" and entry["counts"] == {"archive_claim": 3}
    changes = review.detail(space.repo, done["change"])["pages"]
    assert [claim["change"] for changed in changes for claim in changed["claims"]] == ["archived"] * 3
    review.undo(space, done["change"], "sam", "still needed")
    assert {path: (space.root / path).read_text() for path in before} == before
    assert ids(answer(index, "diesel")) == ["k222222"]


def test_bringing_back_a_page(boats):
    space, index = boats
    archive.archive(space, BOAT, "sam")
    assert archive.archive(space, BOAT, "sam", back=True)["claims"] == 3
    assert "archived" not in (space.root / BOAT).read_text()
    assert "recorded 2026-12-01]" in answer(index, "diesel").text
    assert browse.claim(index, "k222222")["versions"][0]["recorded"].startswith("2026-12-01")
    assert [row[3] for row in versions(index) if row[0] == "k111111"] == ["current", "archived", "current"]
    with pytest.raises(ReviewError, match="isn't archived"):
        archive.archive(space, BOAT, "sam", back=True)


def test_what_cannot_be_archived(boats):
    space, _ = boats
    archive.archive(space, "k222222", "sam")
    with pytest.raises(ReviewError, match="already archived"):
        archive.archive(space, "k222222", "sam")
    for missing in ("k999999", "pages/reference/car.md"):
        with pytest.raises(ReviewError, match="there's no"):
            archive.archive(space, missing, "sam")


def test_an_archived_rule_is_not_given_to_agents(boats):
    space, index = boats
    assert "life vest" in answer(index).text
    archive.archive(space, RULES, "sam")
    assert "life vest" not in answer(index).text


def test_an_archived_claim_as_of_an_earlier_day(boats):
    space, index = boats
    archive.archive(space, "k222222", "sam")
    then = answer(index, "diesel", as_of="2026-12-01").text
    assert "diesel engine" in then and "; archived on 20" in then


def test_defrag_and_lint_leave_archived_claims_out(boats):
    space, index = boats
    commit(space, {RULES: page(("Water", "k555555", "Everyone aboard wears a life vest.", None), ("Boat", "k666666", "Tern has a diesel engine.", "from 2020-01-01"), title="Safety")})
    assert any("k666666" in item.message or "k222222" in item.message for item in lint.lint(space, index) if item.code == "duplicate")
    archive.archive(space, "k222222", "sam")
    assert not [item for item in lint.lint(space, index) if item.code == "duplicate"]
    with index.reading() as snapshot:
        assert sorted(row[0] for row in close.claims(snapshot.con)) == ["k111111", "k333333", "k555555", "k666666"]


def told(space, index, text, *operations):
    change, sheets = intake.tell(space, text, channel="cli", client="test")["change"], Worksheets()
    sheet = distill.worksheet(index, sheets, change)
    answered = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Added", "operations": list(operations), "skipped": []}
    return sheet, distill.submit(space, index, sheets, sheet.id, answered)


def add(path, section, text):
    return {"op": "add_claim", "page": path, "section": section, "text": text, "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}


def test_a_new_source_adds_an_archived_fact_as_a_new_claim(boats):
    space, index = boats
    archive.archive(space, BOAT, "sam")
    made = {"op": "create_page", "page": BOAT, "kind": "reference", "title": "Boat", "sections": ["Engine"], "keywords": None}
    sheet, result = told(space, index, "Tern has a diesel engine.\n", made, add(BOAT, "Engine", "Tern has a diesel engine."))
    assert sheet.document["claims"] == [] and not any("boat" in name for name in sheet.document["other_pages"])
    assert not result.get("problems"), result
    claims = parse_page((space.root / BOAT).read_text(), BOAT).claims
    assert sorted(claim.archived for claim in claims) == [False, True, True]
    (new,) = [claim.id for claim in claims if not claim.archived]
    assert ids(answer(index, "diesel")) == [new]
    assert [item["path"] for item in browse.overview(space, index)["pages"]] == [RULES, BOAT]


def test_no_operation_reaches_an_archived_claim(boats):
    space, index = boats
    archive.archive(space, "k222222", "sam")
    base = Base.load(space.repo, "main")
    assert "k222222" not in base.claims and "k111111" in base.claims
    _, result = told(space, index, "Tern has no engine.\n", {"op": "remove_claim", "claim": "k222222", "sources": [{"source": "s1", "from": 1, "to": 1}], "reason": "gone"})
    assert any("no current claim k222222" in problem["message"] for problem in result["problems"])


def test_a_dispute_with_an_archived_claim_waits(boats):
    space, index = boats
    commit(space, {REPAIRS: page(("Hull", "k333333", "The hull was painted green.", "disputes k222222"), title="Boat repairs")})
    assert len(browse.disputes(space, index)) == 1
    archive.archive(space, "k222222", "sam")
    assert browse.disputes(space, index) == [] and "disputed" not in answer(index, "hull").text
    archive.archive(space, "k222222", "sam", back=True)
    assert len(browse.disputes(space, index)) == 1


def test_a_changed_index_matches_a_new_one(boats):
    space, index = boats
    index.refresh()
    archive.archive(space, "k222222", "sam")
    seen = versions(index)
    index.rebuild()
    assert versions(index) == seen
