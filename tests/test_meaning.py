"""Searching by meaning: the vectors in the index, how ask combines them with words, and doing without the model."""

import logging
import time

import pytest

from knowr import distill, intake, meaning
from knowr.ask import Item, _merged, answer, ask
from knowr.index import Index
from knowr.worksheets import Worksheets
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


def wait_for(ready):
    until = time.monotonic() + 10
    while not ready():
        assert time.monotonic() < until
        time.sleep(0.02)


def watch(monkeypatch):
    """Lists the passages the model reads from now on."""
    read, real = [], meaning.BuiltIn.passages
    monkeypatch.setattr(meaning.BuiltIn, "passages", lambda self, texts: real(self, [read.append(text) or text for text in texts]))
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


def test_notes_on_a_prompt_need_more_than_the_same_everyday_words(notes):
    space, index = notes
    commit(space, {"pages/reference/harbor.md": page(("Ferry", "k333333", "The ferry leaves from the far point of the harbor, and seats on deck are good in summer.", None), title="Harbor")})
    for prompt in ("that's a good point", "yes, in that order", "what is it?"):
        assert ids(answer(index, prompt, min_terms=2)) == [], prompt
    assert ids(answer(index, "good point")) == ["k333333"]
    assert ids(answer(index, "encryption?", min_terms=2)) == ["k111111"]


def test_only_new_and_changed_claims_are_read_again(notes, monkeypatch):
    space, index = notes
    before = vectors(index)
    assert set(before) == {f"Office > Disks: {DISK}", f"Office > Food: {LUNCH}", DISK, LUNCH}
    read = watch(monkeypatch)
    commit(space, {"pages/reference/more.md": page(("Desks", "k333333", "Desks are booked by the day.", None), title="Rooms")})
    after = vectors(index)
    assert read == ["Desks are booked by the day.", "Rooms > Desks: Desks are booked by the day."]
    assert {passage: after[passage] for passage in before} == before


def test_removed_claims_lose_their_vectors_and_a_new_title_is_read_again(notes, monkeypatch):
    space, index = notes
    vectors(index)
    read = watch(monkeypatch)
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", DISK, None), title="Workplace")})
    assert set(vectors(index)) == {f"Workplace > Disks: {DISK}", DISK} and read == [f"Workplace > Disks: {DISK}"]


def test_a_rebuild_gives_the_same_vectors(notes):
    _, index = notes
    before = vectors(index)
    index.rebuild()
    assert vectors(index) == before


def test_an_index_built_without_the_model_gets_vectors_once_it_has_one(notes, search_model, monkeypatch):
    _, index = notes
    monkeypatch.delenv("KNOWR_SEARCH_MODEL")
    assert vectors(index) == {}
    monkeypatch.setenv("KNOWR_SEARCH_MODEL", search_model)
    assert len(vectors(index)) == 4


def test_a_model_that_cant_load_leaves_word_search(notes, tmp_path, monkeypatch, caplog):
    _, index = notes
    assert not meaning.failed()
    monkeypatch.setenv("KNOWR_SEARCH_MODEL", str(tmp_path / "missing"))
    with caplog.at_level(logging.WARNING):
        assert "k111111" in ask(index, "BitLocker") and ask(index, REWORDED).endswith("No matches.")
    assert len([record for record in caplog.records if "search model can't load" in record.message]) == 1
    assert meaning.failed()


def test_many_new_claims_are_read_in_the_background(notes, monkeypatch):
    _, index = notes
    monkeypatch.setattr("knowr.index.QUICK", 0)
    assert "k111111" in ask(index, "BitLocker")
    wait_for(lambda: index.progress == (2, 2))
    assert ids(answer(index, REWORDED))[0] == "k111111"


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


def test_weak_matches_are_left_out_even_with_room_in_the_budget(space, search_model):
    menu = "The data on Friday sales is on the lunch menu board."
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", DISK, None), title="Office"), "pages/reference/sales.md": page(("Menu", "k222222", menu, None), title="Sales Data")})
    index = Index(space)
    found = answer(index, REWORDED)
    assert ids(found) == ["k111111"] and found.found == 1 and "sales.md" not in found.text
    assert set(ids(answer(index, "data"))) == {"k222222"}
    assert "k222222" in ids(answer(index, "Friday sales data"))


def test_words_nothing_mentions_are_named(notes):
    _, index = notes
    text = ask(index, "BitLocker laptops zeppelin quagga")
    assert text.endswith("\n\nNot mentioned anywhere: zeppelin, quagga")
    assert "Not mentioned" not in ask(index, "BitLocker laptops")
    assert "Not mentioned" not in ask(index, "BitLocker k222222")
    assert "Not mentioned" not in answer(index, "BitLocker laptops zeppelin", min_terms=2).text
    many = ask(index, "BitLocker " + " ".join(f"zq{number}x" for number in range(12)))
    assert many.endswith("zq9x, and 2 more")


def test_a_worksheet_shows_claims_that_say_it_in_other_words(notes):
    space, index = notes
    intake.tell(space, REWORDED + "\n", channel="mcp")
    [claim] = [claim for claim in distill.worksheet(index, Worksheets()).document["claims"] if claim["id"] == "k111111"]
    assert claim["text"] == DISK
