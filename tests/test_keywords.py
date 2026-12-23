"""Changing a page's keywords: only its frontmatter changes, as a commit, and only from what was shown."""

import pytest

from knowr import browse, keywords
from knowr.browse import BrowseError
from knowr.index import Index
from knowr.settings import SettingsError

BODY = "# Pump\n\nIt runs at 06:00.\n"


@pytest.mark.parametrize("before,words,after", [
    (BODY, ["water"], f"---\nkeywords: [water]\n---\n{BODY}"),
    (BODY, [], BODY),
    (f"---\ntitle: Pump # its name\nmine: 1\n---\n{BODY}", ["a b", "c: d"], f'---\ntitle: Pump # its name\nmine: 1\nkeywords: [a b, "c: d"]\n---\n{BODY}'),
    (f"---\nkeywords:\n  - old\n  - water\ntitle: Pump\n---\n{BODY}", ["water"], f"---\nkeywords: [water]\ntitle: Pump\n---\n{BODY}"),
    (f"---\ntitle: Pump\nkeywords: [old]\n---\n{BODY}", [], f"---\ntitle: Pump\n---\n{BODY}"),
    (f"---\nkeywords: [old]\n---\n{BODY}", [], BODY),
    ("---\r\ntitle: Pump\r\n---\r\n# Pump\r\n", ["water"], "---\r\ntitle: Pump\r\nkeywords: [water]\r\n---\r\n# Pump\r\n"),
    ("# Pump\n\n---\n\nMore.\n", ["water"], "---\nkeywords: [water]\n---\n# Pump\n\n---\n\nMore.\n"),
])  # fmt: skip
def test_only_the_keywords_in_a_page_change(before, words, after):
    assert keywords.with_keywords(before, words) == after


@pytest.fixture
def page(fixture_space):
    space = fixture_space("basic")
    index = Index(space)
    found = browse.overview(space, index)["pages"][0]
    yield space, index, found["path"], found["keywords"]
    index.close()


def test_keywords_are_committed_and_shown(page):
    space, index, path, shown = page
    claims = browse.page(index, path)["sections"]
    assert keywords.save(space, index, path, [" water   supply ", "Pump", "pump"], shown) == ["water supply", "Pump"]
    assert space.repo.run("log", "-1", "--format=%s").strip() == "knowr: change keywords"
    assert space.repo.run("show", "--format=", "--name-only", "HEAD").split() == [path]
    after = browse.page(index, path)
    assert after["keywords"] == ["water supply", "Pump"] and after["sections"] == claims
    head = space.repo.run("rev-parse", "HEAD")
    keywords.save(space, index, path, ["water supply", "Pump"], ["water supply", "Pump"])
    assert space.repo.run("rev-parse", "HEAD") == head


def test_keywords_that_changed_or_arent_right_are_refused(page, fake):
    space, index, path, shown = page
    head = space.repo.run("rev-parse", "HEAD")
    token = fake("betterleaks.github-pat")
    for status, wanted, was in ((409, ["a"], ["never", "had"]), (400, ["x" * 41], shown), (400, [str(n) for n in range(9)], shown), (400, [" "], shown), (400, [1], shown), (400, [token], shown)):
        with pytest.raises(SettingsError) as caught:
            keywords.save(space, index, path, wanted, was)
        assert caught.value.status == status and token not in str(caught.value)
    with pytest.raises(BrowseError):
        keywords.save(space, index, ".knowr/config.yaml", ["a"], [])
    (space.root / path).write_text("edited by hand\n")
    with pytest.raises(SettingsError, match="aren't committed"):
        keywords.save(space, index, path, ["a"], shown)
    assert space.repo.run("rev-parse", "HEAD") == head
