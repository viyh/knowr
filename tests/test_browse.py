"""browse: what the web UI shows, as data."""

from datetime import datetime

import pytest

from knowr import browse, distill, intake
from knowr.ask import Narrow
from knowr.browse import BrowseError
from knowr.index import Index
from knowr.worksheets import Worksheets
from tests.test_index import commit, page

NOW = datetime.fromisoformat("2026-12-12T09:30:00+00:00")


@pytest.fixture
def basic(fixture_space):
    space = fixture_space("basic")
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\n")
    space.repo.run("commit", "--quiet", "-am", "apply everything")
    index = Index(space)
    yield space, index
    index.close()


def apply(space, index, text, *operations):
    receipt = intake.tell(space, text, channel="mcp", now=NOW)
    sheets = Worksheets()
    sheet = distill.worksheet(index, sheets, receipt["change"])
    payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": list(operations), "skipped": []}
    result = distill.submit(space, index, sheets, sheet.id, payload)
    assert result["status"] == "applied", result.get("problems")
    return receipt["source"]


def replace(space, index):
    text = "The build box uses mlkem768x25519-sha256 for key exchange."
    path = apply(space, index, "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n", {
        "op": "replace_claim", "claim": "kp2r8tc", "text": text, "sources": [{"source": "s1", "from": 1, "to": 2}],
        "reason": "The key exchange changed.", "valid_from": "2026-12-12",
    })  # fmt: skip
    return text, path


def claims_on(shown):
    return [item for section in shown["sections"] for item in section["items"] if item["type"] == "claim"]


def test_the_overview_lists_pages_and_counts(basic):
    space, index = basic
    intake.tell(space, "The guest network is called Larkspur.\n", channel="cli", now=NOW)
    shown = browse.overview(space, index)
    assert (shown["space"], len(shown["pages"]), shown["claims"], shown["queued"], shown["disputes"]) == ("basic", 7, 22, 1, 0)
    assert shown["apply_after"] == 86400 and shown["limits"] == {"keywords": 8, "keyword": 40, "reason": 300, "note": 2000}
    [writing] = [page for page in shown["pages"] if page["path"] == "pages/policy/writing.md"]
    assert (writing["title"], writing["kind"], writing["claims"]) == ("Writing rules", "policy", 3)


def test_a_page_keeps_its_reading_order(basic):
    space, index = basic
    path = space.root / "pages" / "reference" / "ssh.md"
    path.write_text(path.read_text().replace("## Keys\n", "## Keys\n\nHow logins work.\n\n```\nssh forge\n\n- not a claim\n```\n"))
    space.repo.run("commit", "--quiet", "-am", "prose")
    shown = browse.page(index, "pages/reference/ssh.md")
    keys = next(section for section in shown["sections"] if section["path"] == ["Keys"])
    assert [item["type"] for item in keys["items"]] == ["text", "claim"]
    assert keys["items"][0]["text"] == "How logins work.\n\n```\nssh forge\n\n- not a claim\n```"
    assert (keys["items"][1]["id"], keys["items"][1]["strength"]) == ("k3m8q2d", "reviewed")
    assert shown.pop("raw") == (space.root / "pages/reference/ssh.md").read_text()
    assert "[^" not in str(shown) and "raw/" not in str(shown)


def test_a_claim_shows_what_it_replaced_and_its_sources(basic):
    space, index = basic
    text, path = replace(space, index)
    [new] = [item for item in claims_on(browse.page(index, "pages/reference/ssh.md")) if item["text"] == text]
    shown = browse.claim(index, new["id"])
    now, before = shown["versions"]
    assert (now["text"], now["status"], now["valid_from"]) == (text, "current", "2026-12-12")
    assert (before["id"], before["reason"]) == ("kp2r8tc", "The key exchange changed.")
    assert before["recorded"] < before["ended"]
    [source] = shown["sources"]
    assert (source["path"], source["from"], source["to"]) == (path, 1, 2)
    assert source["quote"] == "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256."


def test_a_claims_history_follows_its_replacements_whatever_the_ids(basic):
    space, index = basic
    page = space.root / "pages" / "reference" / "ids.md"
    footnote = "raw/2026/11/2026-11-15-release-process-c3ae70e7.md#L2"
    chain = [("kzzzzzz", None), ("kaaaaaa", "kzzzzzz"), ("kmmmmmm", "kaaaaaa")]
    for number, (claim_id, earlier) in enumerate(chain, start=1):
        replaces = f" | replaces {earlier}: version {number}" if earlier else ""
        page.write_text(f"# IDs\n\n- The chain is at version {number}.[^{claim_id}]\n\n[^{claim_id}]: {footnote}{replaces}\n")
        space.repo.run("add", "pages/reference/ids.md")
        space.repo.run("commit", "--quiet", "-m", f"version {number}")
        index.refresh()
    versions = browse.claim(index, "kmmmmmm")["versions"]
    assert [(version["id"], version["status"]) for version in versions] == [("kmmmmmm", "current"), ("kaaaaaa", "replaced"), ("kzzzzzz", "replaced")]
    assert (versions[0]["strength"], versions[0]["reviewer"]) == ("reviewed", None)


def test_a_replaced_claim_can_still_be_opened(basic):
    space, index = basic
    replace(space, index)
    [only] = browse.claim(index, "kp2r8tc")["versions"]
    assert only["status"] == "replaced" and "curve25519-sha256" in only["text"]


def test_a_source_lists_the_claims_that_cite_it(basic):
    space, index = basic
    text, path = replace(space, index)
    shown = browse.raw_source(index, path)
    assert shown["text"].startswith("Rotated the build box") and shown["channel"] == "mcp"
    [cited] = shown["claims"]
    assert (cited["from"], cited["to"], cited["text"], cited["page"]) == (1, 2, text, "pages/reference/ssh.md")


def test_search_returns_claims_and_queued_lines(basic):
    space, index = basic
    path = intake.tell(space, "The build box key is in the safe.\n", channel="cli", now=NOW)["source"]
    shown = browse.search(index, "build box key")
    assert shown["found"] == len(shown["results"])
    kinds = {item["type"]: item for item in reversed(shown["results"])}
    assert kinds["claim"]["title"] and kinds["claim"]["strength"]
    assert (kinds["source"]["source"], kinds["source"]["line"]) == (path, 1)
    assert browse.search(index, "zebra")["results"] == []


def test_search_names_the_words_that_matched(basic):
    space, index = basic
    intake.tell(space, "The café is isolated. Its baker bakes, and it issues receipts.\n", channel="cli", now=NOW)
    assert browse.search(index, "what is the CAFE baking")["words"] == ["bakes", "cafe"]
    assert browse.search(index, "is it")["words"] == []


def test_search_says_which_claims_were_found_by_meaning(fixture_space, search_model):
    space = fixture_space("basic")
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", "Laptops use full-disk encryption.", None), title="Office")})
    index = Index(space)
    for query, by_meaning in (("what keeps data safe if my notebook gets stolen", True), ("encryption on laptops", False)):
        [found] = [item for item in browse.search(index, query)["results"] if item.get("id") == "k111111"]
        assert found["by_meaning"] is by_meaning
    index.close()


def texts(index, query, **narrow):
    return [item["text"] for item in browse.search(index, query, Narrow(**narrow))["results"]]


@pytest.fixture
def mixed(fixture_space):
    space = fixture_space("basic")
    commit(space, {"pages/reference/notes.md": page(("Shed", "k111111", "The shed lamp uses a B22 bulb.", None), ("Hall", "k222222", "The hall lamp is new.", None), title="Lights")}, day="2026-12-01")
    commit(space, {"pages/policy/lights.md": page(("Rules", "k333333", "Every lamp is off by ten.", None), title="Evenings")}, day="2026-12-10")
    intake.tell(space, "The porch lamp is broken.\n", channel="cli", now=NOW)
    index = Index(space)
    yield space, index
    index.close()


def test_a_search_can_keep_only_some_of_what_it_finds(mixed):
    _, index = mixed
    shed, hall, rule, porch = "The shed lamp uses a B22 bulb.", "The hall lamp is new.", "Every lamp is off by ten.", "The porch lamp is broken."
    assert set(texts(index, "lamp")) == {shed, hall, rule, porch}
    assert set(texts(index, "lamp", show="claims")) == {shed, hall, rule}
    assert texts(index, "lamp", show="queued") == [porch]
    assert texts(index, "lamp", kind="policy") == [rule]
    assert set(texts(index, "lamp", since=datetime.fromisoformat("2026-12-05T00:00:00+00:00"))) == {rule, porch}
    assert texts(index, "lamp", since=NOW) == [porch] and texts(index, "lamp", since=NOW, show="claims") == []


def test_an_exact_search_finds_only_the_text_as_written(mixed):
    _, index = mixed
    assert texts(index, "lamp is", exact=True) == texts(index, '"LAMP IS"') and set(texts(index, "lamp is", exact=True)) == {"The hall lamp is new.", "Every lamp is off by ten.", "The porch lamp is broken."}
    assert texts(index, "is lamp", exact=True) == [] and texts(index, "amp uses a b22", exact=True) == ["The shed lamp uses a B22 bulb."]
    assert texts(index, "is off", exact=True, show="claims", kind="policy") == ["Every lamp is off by ten."]
    shown = browse.search(index, '"lamp is"')
    assert (shown["query"], shown["exact"], shown["found"]) == ("lamp is", True, 3) and not browse.search(index, "lamp is")["exact"]


def test_each_result_says_when(mixed):
    _, index = mixed
    when = {item["text"]: datetime.fromisoformat(item["when"]) for item in browse.search(index, "lamp")["results"]}
    assert when["The hall lamp is new."] == datetime.fromisoformat("2026-12-01T12:00:00+00:00") and when["The porch lamp is broken."] == NOW


def test_queued_sources_can_be_asked_for_when_searches_leave_them_out(mixed):
    space, index = mixed
    config = (space.root / ".knowr" / "config.yaml").read_text()
    commit(space, {".knowr/config.yaml": config + "\nask: {include_queued: false}\n" if "include_queued" not in config else config.replace("include_queued: true", "include_queued: false")})
    assert "The porch lamp is broken." not in texts(index, "lamp")
    assert texts(index, "lamp", show="queued") == ["The porch lamp is broken."]


def test_leaving_out_related_claims_matches_words_only(fixture_space, search_model):
    space = fixture_space("basic")
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", "Laptops use full-disk encryption.", None), title="Office"), "pages/policy/disks.md": page(("Old", "k222222", "Wipe disks before a laptop is sold.", None), title="Hardware")})
    index = Index(space)
    query = "what keeps data safe if my notebook gets stolen"
    assert "Laptops use full-disk encryption." in texts(index, query) and browse.search(index, query)["related"]
    assert "Laptops use full-disk encryption." not in texts(index, query, related=False)
    assert "Laptops use full-disk encryption." not in texts(index, query, kind="policy")
    index.close()


def test_a_dispute_lists_both_sides_and_when_it_settles(basic):
    space, index = basic
    rival = "The build box uses sntrup761x25519-sha512 for key exchange."
    apply(space, index, rival + "\n", {"op": "flag_conflict", "claims": ["kp2r8tc"], "text": rival, "sources": [{"source": "s1", "from": 1, "to": 1}], "note": "Another algorithm."})
    [dispute] = browse.disputes(space, index)
    assert [side["text"] == rival for side in dispute["claims"]] == [True, False]
    assert dispute["claims"][1]["id"] == "kp2r8tc" and dispute["claims"][0]["sources"][0]["quote"] == rival
    waited = datetime.fromisoformat(dispute["settles"]) - datetime.fromisoformat(dispute["since"])
    assert waited.total_seconds() == 86400
    assert browse.overview(space, index)["disputes"] == 1
    disputed = {item["id"] for item in claims_on(browse.page(index, "pages/reference/ssh.md")) if item["disputes"]}
    assert disputed == {side["id"] for side in dispute["claims"]}


@pytest.mark.parametrize("look", [browse.page, browse.raw_source, browse.claim])
def test_what_the_space_lacks_is_an_error(basic, look):
    with pytest.raises(BrowseError):
        look(basic[1], "../tokens.yaml")
