"""Searching by meaning: the vectors in the index, how ask combines them with words, and doing without the model."""

import logging

import pytest

from knowr import meaning
from knowr.ask import Item, _merged, answer, ask
from knowr.health import Health
from knowr.index import Index
from tests.test_index import commit, page

REWORDED = "what keeps data safe if my notebook gets stolen"
DISK = "Laptops use BitLocker full-disk encryption."
LUNCH = "The team orders lunch from the taco cart on Fridays."


@pytest.fixture
def notes(space, search_model):
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", DISK, None), ("Food", "k222222", LUNCH, None), title="Office")})
    return space, Index(space)


def vectors(index):
    with index.reading() as snapshot:
        return dict(snapshot.con.execute("SELECT passage, v FROM vector").fetchall())


def ids(found):
    return [item.claim_id for item in found.shown]


def watch(monkeypatch):
    """Lists the passages the model reads from now on."""
    read, real = [], meaning.Model.passages
    monkeypatch.setattr(meaning.Model, "passages", lambda self, texts: real(self, [read.append(text) or text for text in texts]))
    return read


def test_a_question_in_other_words_finds_a_claim_and_says_how(notes):
    _, index = notes
    found = answer(index, REWORDED)
    assert ids(found)[0] == "k111111"
    assert f"- {DISK} [k111111, reviewed, recorded 2026-12-01, by meaning]" in found.text


def test_a_claim_found_by_words_isnt_tagged(notes):
    _, index = notes
    text = ask(index, "BitLocker")
    assert "k111111, reviewed, recorded 2026-12-01]" in text


def test_nothing_close_is_no_match(notes):
    _, index = notes
    assert ask(index, "quarterly tax filing deadline").endswith("No matches.")


def test_a_minimum_of_words_needs_close_meaning_instead(notes):
    _, index = notes
    assert ids(answer(index, "is the disk on my laptop encrypted", min_terms=3)) == ["k111111"]
    assert answer(index, "fix the typo on line 3", min_terms=2).text.endswith("No matches.")


def test_only_new_and_changed_claims_are_read_again(notes, monkeypatch):
    space, index = notes
    before = vectors(index)
    assert set(before) == {f"Office > Disks: {DISK}", f"Office > Food: {LUNCH}"}
    read = watch(monkeypatch)
    commit(space, {"pages/reference/more.md": page(("Desks", "k333333", "Desks are booked by the day.", None), title="Rooms")})
    after = vectors(index)
    assert read == ["Rooms > Desks: Desks are booked by the day."]
    assert {passage: after[passage] for passage in before} == before


def test_removed_claims_lose_their_vectors_and_a_new_title_is_read_again(notes, monkeypatch):
    space, index = notes
    vectors(index)
    read = watch(monkeypatch)
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", DISK, None), title="Workplace")})
    assert set(vectors(index)) == {f"Workplace > Disks: {DISK}"} and read == [f"Workplace > Disks: {DISK}"]


def test_a_rebuild_gives_the_same_vectors(notes):
    _, index = notes
    before = vectors(index)
    index.rebuild()
    assert vectors(index) == before


def test_turning_it_off_drops_the_vectors_and_answers_as_word_search_does(notes, monkeypatch):
    space, index = notes
    vectors(index)
    config = (space.root / ".knowr" / "config.yaml").read_text()
    commit(space, {".knowr/config.yaml": config.replace("by_meaning: true", "by_meaning: false")})
    assert vectors(index) == {} and ask(index, REWORDED).endswith("No matches.")
    off = [ask(index, query) for query in ("laptops lunch", "BitLocker")]
    commit(space, {".knowr/config.yaml": config})
    monkeypatch.delenv("KNOWR_SEARCH_MODEL")
    assert [ask(index, query) for query in ("laptops lunch", "BitLocker")] == off


def test_an_index_built_without_the_model_gets_vectors_once_it_has_one(notes, search_model, monkeypatch):
    _, index = notes
    monkeypatch.delenv("KNOWR_SEARCH_MODEL")
    assert vectors(index) == {}
    monkeypatch.setenv("KNOWR_SEARCH_MODEL", search_model)
    assert len(vectors(index)) == 2


def test_a_model_that_cant_load_leaves_word_search_and_says_so(notes, tmp_path, monkeypatch, caplog):
    _, index = notes
    assert meaning.problem() is None
    monkeypatch.setenv("KNOWR_SEARCH_MODEL", str(tmp_path / "missing"))
    with caplog.at_level(logging.WARNING):
        assert "k111111" in ask(index, "BitLocker") and ask(index, REWORDED).endswith("No matches.")
    assert len([record for record in caplog.records if "search model can't load" in record.message]) == 1
    assert meaning.problem() == "The search model can't load, so searches match words only"
    assert meaning.problem() in Health(tmp_path, tmp_path / "paused.json").snapshot()["problems"]


def test_the_map_and_past_dates_match_words_only(notes):
    _, index = notes
    assert ask(index, REWORDED, map=True).endswith("No matches.")
    assert "No claims matched then." in answer(index, "archive", as_of="2026-12-02").text


def item(name, **fields):
    return Item("claim", "p.md", 0, name, None, 1, name, 1.0, **fields)


def test_items_with_every_word_come_first_then_meaning_outranks_words():
    exact, partial, both, near = item("exact", has_all=True), item("partial"), item("both"), item("near", by_meaning=True)
    merged = _merged([exact, partial, both], [near, item("both", by_meaning=True), item("exact", by_meaning=True)])
    assert [(found.claim_id, found.by_meaning) for found in merged] == [("exact", False), ("both", False), ("near", True), ("partial", False)]
