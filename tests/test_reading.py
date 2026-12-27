"""One answer from several spaces: what's found is merged, each page says which space it's in, and rules keep their order."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from knowr import intake, projects
from knowr.ask import AskError, Narrow, answer, tokens
from knowr.index import Index
from knowr.instance import Instance
from knowr.places import Place
from tests.test_index import commit, page

GLAZES = "pages/reference/glazes.md"
KILN = "The kiln fires glazes at 1,240 degrees."
SHELF = "Glazes are on the top shelf of the shed."
WASH = "Wash every brush before noon."
TABS = "Indent with tabs."
SPACES = "Indent with two spaces."
LAPTOP, SHARED, ALICE = "laptop1", "kiln-app", "alice"


@pytest.fixture
def made(tmp_path):
    """Makes the places of these spaces, each with its kind and pages, in the order given."""
    instance, indexes = Instance(tmp_path / "data", tmp_path / "cache"), []
    instance.init()

    def make(**spaces: tuple[str, dict[str, str]]) -> list[Place]:
        places = []
        for name, (kind, pages) in spaces.items():
            space = instance.create_space(name.replace("_", "-"), f"About {name}.")
            if pages:
                commit(space, pages)
            indexes.append(Index(space))
            places.append(Place(indexes[-1], space.id, space.name, kind, True))
        return places

    yield make
    for index in indexes:
        index.close()


@pytest.fixture
def three(made):
    return made(
        laptop1=("device", {GLAZES: page(("Where", "k111111", SHELF, None), title="Glazes")}),
        kiln_app=("shared", {GLAZES: page(("Firing", "k222222", KILN, None), title="Glazes"), "pages/policy/studio.md": page(("Brushes", "k333333", WASH, None), title="Studio")}),
        alice=("user", {"pages/policy/style.md": page(("Code", "k444444", TABS, None), title="Style")}),
    )


def ids(found) -> list[str]:
    return [item.claim_id for item in found.shown]


def headings(found) -> list[str]:
    return [line for line in found.text.splitlines() if line.startswith("## ")]


def test_one_place_answers_as_its_index_does(three):
    place = three[1]
    for asked in ({"query": "glazes"}, {}, {"page": GLAZES}, {"query": "glazes", "map": True}, {"as_of": "2026-12-20"}, {"query": "glazes", "as_of": "2026-12-20"}):
        assert answer([place], **asked) == answer(place.index, **asked)


def test_a_query_finds_what_every_space_has_and_says_where(three):
    found = answer(three, "glazes")
    assert set(ids(found)) == {"k111111", "k222222"} and found.found == 2
    assert set(headings(found)) == {f"## laptop1: {GLAZES}: Glazes (reference)", f"## kiln-app: {GLAZES}: Glazes (reference)"}
    assert set(found.spaces) == {three[0].id, three[1].id}
    assert answer(three, "zebra crossing").spaces == tuple(place.id for place in three)


def test_what_doesnt_fit_is_counted_by_space_and_page(three):
    found = answer(three, "glazes", budget=65)
    [shown] = found.shown
    other = three[1] if shown.space == three[0].id else three[0]
    assert found.text.endswith(f"More: {other.name}: {GLAZES} (1 match)") and tokens(found.text.split("\n\n", 1)[1]) <= 65


def test_only_words_that_no_space_has_are_named(three):
    assert answer(three, "glazes shelf degrees zebra").text.endswith("Not mentioned anywhere: zebra")


def test_equal_ranks_go_by_meaning(made, search_model):
    """Each space's best match by words has every word of the query, so only the order between spaces is left."""
    near, far = "An hour after it fires, the kiln is still too hot to open, so wait for it to cool down.", "Crossword words: still, hour, hot, kiln."
    places = made(
        crafts=("shared", {"pages/reference/words.md": page(("Puzzles", "k111111", far, None), title="Puzzles")}),
        studio=("shared", {"pages/reference/oven.md": page(("Heat", "k222222", near, None), title="Oven")}),
    )
    query = "Is the kiln still hot after an hour?"
    assert ids(answer(places, query))[0] == ids(answer(places[::-1], query))[0] == "k222222"


def test_what_belongs_to_the_sessions_project_wins_a_tie(made, search_model):
    places = made(
        crafts=("shared", {GLAZES: page(("Firing", "k111111", KILN, None), title="Glazes")}),
        work=("shared", {"pages/reference/studio.md": page(("Firing", "k222222", KILN, None), title="Studio")}),
    )
    for project, first in (("glazes", "k111111"), ("studio", "k222222")):
        for order in (places, places[::-1]):
            assert ids(answer(order, "How hot does the kiln get?", folder=f"/home/alice/src/{project}"))[0] == first


def test_a_page_is_found_wherever_it_is(three):
    found = answer(three, page="pages/policy/studio.md")
    assert WASH in found.text and "\n\nkiln-app: pages/policy/studio.md: Studio" in found.text and found.spaces == (three[1].id,)
    with pytest.raises(AskError, match=f"laptop1 and kiln-app each have {GLAZES}"):
        answer(three, page=GLAZES)
    with pytest.raises(AskError, match="no page or source pages/reference/none.md in laptop1, kiln-app, and alice"):
        answer(three, page="pages/reference/none.md")


def test_a_map_has_every_spaces_pages(three):
    text = answer(three, "glazes", map=True).text
    assert f"laptop1: {GLAZES}: Glazes (reference, 1 claim" in text and f"kiln-app: {GLAZES}: Glazes (reference, 1 claim" in text


def test_a_date_finds_what_every_space_had_then(three):
    found = answer(three, "glazes", as_of="2026-12-20")
    assert found.found == 2 and set(headings(found)) == {f"## laptop1: {GLAZES}: Glazes", f"## kiln-app: {GLAZES}: Glazes"}


# The start of a session


def test_rules_go_by_space_within_each_kind_and_say_which_hold(three, made):
    text = answer(three).text
    assert "Standing rules, from the space's policy pages. Where two disagree, kiln-app's hold over alice's:" in text
    assert text.index(WASH) < text.index(TABS) < text.index("laptop1: About laptop1.") < text.index("kiln-app: About kiln_app.") < text.index("alice: About alice.")
    assert "## alice: pages/policy/style.md: Style (policy)" in text
    [own] = made(desk=("device", {"pages/policy/desk.md": page(("Code", "k555555", SPACES, None), title="Desk")}))
    text = answer([own, *three]).text
    assert "Where two disagree, desk's hold over kiln-app's, and those over alice's:" in text and text.index(SPACES) < text.index(WASH)


def test_rules_of_a_space_that_sets_none_here_are_only_notes(three):
    places = [*three[:2], replace(three[2], rules=False)]
    text = answer(places).text
    assert WASH in text and TABS not in text and "disagree" not in text
    assert ids(answer(places, TABS)) == ["k444444"]


def test_every_space_has_its_contents_within_the_budget(three):
    for budget in (200, 400, 2000):
        text = answer(three, budget=budget).text.split("\n\n", 1)[1]
        assert tokens(text) <= budget and all(f"{name}: About" in text for name in ("laptop1", "kiln-app", "alice"))


# The session's project


def test_the_nearest_folder_that_any_space_knows_is_the_project(three):
    with three[0].index.reading() as one, three[2].index.reading() as other:
        assert projects.find([one.con, other.con], "/home/alice/src/glazes") == [*projects.find([one.con], "/home/alice/src/glazes"), projects.Project("glazes", *[frozenset()] * 4)]
        assert projects.find([one.con, other.con], "/home/alice/src/barn") == [None, None]


def test_in_a_public_folder_only_its_projects_notes_are_found(three):
    folder = "/home/alice/src/studio"

    def found(query: str | None, folder: str):
        return answer(three, query, folder=folder, public=folder)

    assert ids(found("glazes and brushes", folder)) == ["k333333"]
    assert found("glazes", "/home/alice/src/barn").found == 0
    assert "Not mentioned" not in found("brushes zebra", folder).text
    start = found(None, folder).text
    assert WASH in start and TABS in start, "rules hold everywhere"
    assert start.endswith("\n\nPages about studio, the project this session is in:\nkiln-app: pages/policy/studio.md: Studio (policy, 1 claim, changed 2026-12-01)")
    assert GLAZES not in start and "About" not in start
    assert "Pages about" not in found(None, "/home/alice/src/barn").text


def test_no_folder_above_a_public_one_is_its_project(three):
    inside, public = "/home/alice/glazes/pots/wheel", "~/glazes/pots"
    assert answer(three, "glazes", folder=inside).found == 2
    assert answer(three, "glazes", folder=inside, public=public).found == 0
    assert answer(three, "glazes", folder=inside, public="~/glazes").found == 2
    assert answer(three, "glazes", folder="/home/alice/pots/glazes-shop", public="~/pots").found == 0


# Copies


def test_a_copy_says_what_it_lacks(three):
    places = [three[0], replace(three[1], kept_on="laptop2")]
    lacks = "kiln-app is a copy without {}; laptop2 keeps the space."
    found = answer(places, "glazes", as_of="2026-12-20")
    assert found.found == 1 and found.text.endswith(lacks.format("past claims"))
    assert answer(places, "glazes", narrow=Narrow(archived=True)).text.endswith(lacks.format("archived claims"))
    assert "is a copy" not in answer(places, "glazes").text
    source = intake.tell(three[1].index.space, "The glaze order is late.\n", channel="mcp")["source"]
    assert "The glaze order is late." in answer(three, page=source).text
    with pytest.raises(AskError, match="kiln-app is a copy, which has no sources; laptop2 keeps the space"):
        answer(places, page=source)


def test_an_old_copy_gives_its_age(three):
    now = datetime.now(UTC)
    line = "kiln-app is a copy from 9 days ago; laptop2 keeps the space."
    old = [three[0], replace(three[1], kept_on="laptop2", checked=now - timedelta(days=9, hours=1)), three[2]]
    assert all(answer(old, *asked).text.endswith(line) for asked in (("cone",), (), ("no such word",)))
    assert answer(old, page="pages/policy/studio.md").text.endswith(line) and answer(old, "glazes", map=True).text.endswith(line)
    assert line not in answer(old, "tabs").text, "nothing it says is from the copy"
    small = answer(old, budget=60).text.partition("\n\n")[2]
    assert small.endswith(line) and tokens(small) <= 60
    fresh = [three[0], replace(old[1], checked=now - timedelta(days=6)), three[2]]
    assert "is a copy" not in answer(fresh, "cone").text


def test_spaces_are_locked_in_one_order_whatever_order_theyre_in(three, monkeypatch):
    """Two answers that locked the same spaces in different orders could wait for each other for good."""
    locked, reading = [], Index.reading
    monkeypatch.setattr(Index, "reading", lambda self: locked.append(self.space.id) or reading(self))
    for places in (three, three[::-1]):
        answer(places, "glazes")
    assert locked == sorted(place.id for place in three) * 2
