"""Changing pages: each operation as a text edit that leaves every other line alone."""

import difflib
import re
from pathlib import Path

import pytest

from knowr import edits
from knowr.edits import EditError, add_claim, add_source, create_page, new_claim_id, remove_claim, replace_claim
from knowr.pages import CLAIM_ID, Footnote, Source, parse_footnote, parse_page

SSH = (Path(__file__).parent.parent / "eval/fixtures/basic/pages/reference/ssh.md").read_text()
RAW = "raw/2026/12/2026-12-12-build-box-ssh-3f9a2c1d.md"


def source(start: int, end: int | None = None) -> Source:
    return Source(RAW, start, end or start)


def changes(before: str, after: str) -> tuple[list[str], list[str]]:
    """The lines removed and the lines added, in order."""
    removed, added = [], []
    for line in difflib.ndiff(before.split("\n"), after.split("\n")):
        if line.startswith("- "):
            removed.append(line[2:])
        elif line.startswith("+ "):
            added.append(line[2:])
    return removed, added


def claims(text: str, path: str = "pages/reference/ssh.md") -> dict[str, tuple[str, tuple[str, ...], Footnote | None]]:
    page = parse_page(text, path)
    assert page.findings == []
    return {claim.id: (claim.text, claim.section, claim.footnote) for claim in page.claims}


def test_a_new_claim_id_is_random_and_never_one_already_taken(monkeypatch):
    draws = iter("3m8q2d3m8q2e")
    monkeypatch.setattr(edits.secrets, "choice", lambda alphabet: next(draws))
    taken = {"k3m8q2d"}
    assert new_claim_id(taken) == "k3m8q2e"
    assert taken == {"k3m8q2d", "k3m8q2e"}


def test_claim_ids_use_the_crockford_alphabet():
    taken: set[str] = set()
    ids = [new_claim_id(taken) for _ in range(200)]
    assert all(re.fullmatch(CLAIM_ID, claim_id) for claim_id in ids)
    assert len(set(ids)) == 200
    assert set("".join(ids)) - set("k") <= set(edits.ID_ALPHABET)
    assert not set(edits.ID_ALPHABET) & set("ilou")
    assert len(edits.ID_ALPHABET) == 32


def test_a_new_page_has_frontmatter_a_title_and_its_sections():
    text = create_page("SSH", ["Keys", "Key exchange"], ["ssh", "login"])
    assert text == "---\ntitle: SSH\nkeywords:\n- ssh\n- login\n---\n# SSH\n\n## Keys\n\n## Key exchange\n"
    page = parse_page(text, "pages/reference/ssh.md")
    assert (page.kind, page.title, page.keywords, page.findings) == ("reference", "SSH", ("ssh", "login"), [])
    assert [section.path for section in page.sections if section.path] == [("Keys",), ("Key exchange",)]


def test_a_new_page_quotes_a_title_that_yaml_would_misread():
    for title in ("Notes: home", "#1 priority", "yes", "2026-12-12", "- list", 'say "hi"'):
        page = parse_page(create_page(title, []), "pages/reference/x.md")
        assert (page.title, page.kind, page.findings) == (title, "reference", [])
    assert "keywords" not in create_page("Plain", [], None)
    assert "keywords" not in create_page("Plain", [], [])


def test_a_claim_goes_after_the_last_list_item_and_its_footnote_after_the_last_before_it():
    after = add_claim(SSH, "pages/reference/ssh.md", "Keys", "kx1y2z3", "The key lives in the desk drawer.", [source(1, 2)])
    assert changes(SSH, after) == (
        [],
        ["- The key lives in the desk drawer.[^kx1y2z3]", f"[^kx1y2z3]: {RAW}#L1-2"],
    )
    assert "YubiKey.[^k3m8q2d]\n- The key lives in the desk drawer.[^kx1y2z3]\n" in after
    assert f"ssh-notes-5ca8ee75.md#L2\n[^kx1y2z3]: {RAW}#L1-2\n[^kp2r8tc]" in after
    assert claims(after)["kx1y2z3"] == ("The key lives in the desk drawer.", ("Keys",), Footnote((source(1, 2),)))


def test_a_claim_at_the_end_of_the_last_section_keeps_the_footnotes_in_order():
    after = add_claim(SSH, "pages/reference/ssh.md", "Key exchange", "kx1y2z3", "The NAS uses sntrup761x25519-sha512.", [source(2)], "2026-12-01", "2026-12-31")
    assert changes(SSH, after)[0] == []
    assert after.endswith(f"[^k5h2w8e]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L4\n[^kx1y2z3]: {RAW}#L2 | from 2026-12-01 | until 2026-12-31\n")
    assert "the server supports it.[^k5h2w8e]\n- The NAS uses sntrup761x25519-sha512.[^kx1y2z3]\n\n[^k3m8q2d]" in after
    assert claims(after)["kx1y2z3"][2] == Footnote((source(2),), "2026-12-01", "2026-12-31")


def test_a_claim_in_a_section_without_a_list_goes_right_after_its_heading():
    text = "# Page\n\n## Notes\nSome prose.\n\n## Other\n\n- One.[^k111111]\n\n[^k111111]: raw/a.md#L1\n"
    after = add_claim(text, "pages/reference/p.md", "Notes", "k222222", "Two.", [Source("raw/b.md", 3, 3)])
    assert after == "# Page\n\n## Notes\n\n- Two.[^k222222]\n\nSome prose.\n\n## Other\n\n- One.[^k111111]\n\n[^k222222]: raw/b.md#L3\n[^k111111]: raw/a.md#L1\n"
    assert claims(after, "pages/reference/p.md")["k222222"][1] == ("Notes",)


def test_a_missing_section_is_created_before_the_footnotes():
    after = add_claim(SSH, "pages/reference/ssh.md", "Agents", "kx1y2z3", "Agent forwarding is off.", [source(1)])
    removed, added = changes(SSH, after)
    assert removed == []
    assert "server supports it.[^k5h2w8e]\n\n## Agents\n\n- Agent forwarding is off.[^kx1y2z3]\n\n[^k3m8q2d]" in after
    assert claims(after)["kx1y2z3"][1] == ("Agents",)


def test_a_missing_subsection_is_created_at_the_end_of_its_parent():
    after = add_claim(SSH, "pages/reference/ssh.md", "Keys > Rotation", "kx1y2z3", "Keys rotate yearly.", [source(1)])
    assert changes(SSH, after)[0] == []
    assert "YubiKey.[^k3m8q2d]\n\n### Rotation\n\n- Keys rotate yearly.[^kx1y2z3]\n\n## Key exchange" in after
    assert claims(after)["kx1y2z3"][1] == ("Keys", "Rotation")
    nested = add_claim(SSH, "pages/reference/ssh.md", "Hosts > Lab > Pi", "kx1y2z4", "The Pi uses its own key.", [source(1)])
    assert "\n\n## Hosts\n\n### Lab\n\n#### Pi\n\n- The Pi uses its own key.[^kx1y2z4]\n\n[^k3m8q2d]" in nested
    assert claims(nested)["kx1y2z4"][1] == ("Hosts", "Lab", "Pi")


def test_a_section_path_can_be_written_without_spaces():
    after = add_claim(SSH, "pages/reference/ssh.md", "Keys>Rotation", "kx1y2z3", "Keys rotate yearly.", [source(1)])
    assert claims(after)["kx1y2z3"][1] == ("Keys", "Rotation")
    for bad in ("", " ", "Keys >", "> Keys", "Keys >> Rotation"):
        with pytest.raises(EditError, match="isn't a section path"):
            add_claim(SSH, "pages/reference/ssh.md", bad, "kx1y2z3", "Text.", [source(1)])


def test_an_ambiguous_section_is_refused():
    text = "# P\n\n## Notes\n\n- A.[^k111111]\n\n## Notes\n\n[^k111111]: raw/a.md#L1\n"
    with pytest.raises(EditError, match="'Notes' appears more than once"):
        add_claim(text, "pages/reference/p.md", "Notes", "k222222", "B.", [Source("raw/b.md", 1, 1)])
    with pytest.raises(EditError, match="'Notes' appears more than once"):
        add_claim(text, "pages/reference/p.md", "Notes > Sub", "k222222", "B.", [Source("raw/b.md", 1, 1)])


def test_a_claim_follows_a_list_item_that_continues_on_the_next_line():
    text = "# P\n\n## Steps\n\n- Build it,\n  then tag it.\n- Ship.[^k111111]\n  Then wait.\n\nAfter.\n\n[^k111111]: raw/a.md#L1\n"
    after = add_claim(text, "pages/reference/p.md", "Steps", "k222222", "Check it.", [Source("raw/b.md", 1, 1)])
    assert "- Ship.[^k111111]\n  Then wait.\n- Check it.[^k222222]\n\nAfter." in after


def test_list_items_in_a_code_fence_dont_count():
    text = "# P\n\n## Steps\n\n- Real.[^k111111]\n\n```\n- not a list\n```\n\n[^k111111]: raw/a.md#L1\n"
    after = add_claim(text, "pages/reference/p.md", "Steps", "k222222", "Next.", [Source("raw/b.md", 1, 1)])
    assert "- Real.[^k111111]\n- Next.[^k222222]\n\n```\n- not a list\n```" in after


def test_a_page_without_footnotes_gets_a_footnote_block_at_the_end():
    text = "---\ntitle: New\n---\n# New\n\n## Facts\n"
    after = add_claim(text, "pages/reference/new.md", "Facts", "k222222", "First.", [Source("raw/b.md", 1, 2)])
    assert after == "---\ntitle: New\n---\n# New\n\n## Facts\n\n- First.[^k222222]\n\n[^k222222]: raw/b.md#L1-2\n"


def test_a_page_with_windows_line_endings_keeps_them():
    text = SSH.replace("\n", "\r\n")
    after = add_claim(text, "pages/reference/ssh.md", "Keys", "kx1y2z3", "More.", [source(1)])
    assert "\n" not in after.replace("\r\n", "")
    assert after.replace("\r\n", "\n") == add_claim(SSH, "pages/reference/ssh.md", "Keys", "kx1y2z3", "More.", [source(1)])


def test_a_claim_id_or_text_that_would_break_the_page_is_refused():
    with pytest.raises(EditError, match="already has a claim kp2r8tc"):
        add_claim(SSH, "pages/reference/ssh.md", "Keys", "kp2r8tc", "Again.", [source(1)])
    with pytest.raises(EditError, match="one line"):
        add_claim(SSH, "pages/reference/ssh.md", "Keys", "kx1y2z3", "Two\nlines.", [source(1)])
    with pytest.raises(EditError, match="at least one source"):
        add_claim(SSH, "pages/reference/ssh.md", "Keys", "kx1y2z3", "No source.", [])


def test_a_source_is_added_to_a_claims_footnote_once():
    after = add_source(SSH, "pages/reference/ssh.md", "kp2r8tc", [source(2), source(3, 4), source(2)])
    assert changes(SSH, after) == (
        ["[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L3"],
        [f"[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L3, {RAW}#L2, {RAW}#L3-4"],
    )
    assert add_source(after, "pages/reference/ssh.md", "kp2r8tc", [source(2)]) == after
    assert add_source(SSH, "pages/reference/ssh.md", "kp2r8tc", [Source("raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md", 3, 3)]) == SSH


def test_a_source_keeps_the_footnotes_other_fields():
    text = "# P\n\n- A.[^k111111]\n\n[^k111111]: raw/a.md#L1 | from 2026-01-01 | replaces k000000: moved\n"
    after = add_source(text, "pages/reference/p.md", "k111111", [Source("raw/b.md", 2, 2)])
    assert after.endswith("[^k111111]: raw/a.md#L1, raw/b.md#L2 | from 2026-01-01 | replaces k000000: moved\n")
    footnote, problem = parse_footnote(after.split("[^k111111]: ")[1])
    assert problem is None and footnote == Footnote((Source("raw/a.md", 1, 1), Source("raw/b.md", 2, 2)), "2026-01-01", None, ("k000000",), "moved")


def test_a_source_for_a_claim_without_a_footnote_gives_it_one():
    text = "# P\n\n- A.[^k111111]\n- B.[^k222222]\n\n[^k222222]: raw/a.md#L2\n"
    after = add_source(text, "pages/reference/p.md", "k111111", [Source("raw/b.md", 1, 1)])
    assert after.endswith("[^k111111]: raw/b.md#L1\n[^k222222]: raw/a.md#L2\n")


def test_a_replaced_claim_is_replaced_in_place_with_a_new_id_and_footnote():
    after = replace_claim(
        SSH,
        "pages/reference/ssh.md",
        "kp2r8tc",
        "kx1y2z3",
        "The build box uses mlkem768x25519-sha256 for key exchange.",
        [source(1, 2)],
        "Changed after the host key rotation.",
        "2026-12-12",
    )
    assert changes(SSH, after) == (
        ["- The build box uses curve25519-sha256 for key exchange.[^kp2r8tc]", "[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L3"],
        [
            "- The build box uses mlkem768x25519-sha256 for key exchange.[^kx1y2z3]",
            f"[^kx1y2z3]: {RAW}#L1-2 | from 2026-12-12 | replaces kp2r8tc: Changed after the host key rotation.",
        ],
    )
    assert SSH.split("\n").index("- The build box uses curve25519-sha256 for key exchange.[^kp2r8tc]") == after.split("\n").index(
        "- The build box uses mlkem768x25519-sha256 for key exchange.[^kx1y2z3]"
    )
    assert "kp2r8tc" not in claims(after)
    assert claims(after)["kx1y2z3"][2] == Footnote((source(1, 2),), "2026-12-12", None, ("kp2r8tc",), "Changed after the host key rotation.")


def test_a_replaced_claim_can_end_on_a_date():
    after = replace_claim(SSH, "pages/reference/ssh.md", "kp2r8tc", "kx1y2z3", "The build box used curve25519-sha256.", [source(1, 1)], "Replaced.", None, "2026-12-15")
    assert f"[^kx1y2z3]: {RAW}#L1 | until 2026-12-15 | replaces kp2r8tc: Replaced." in after
    assert claims(after)["kx1y2z3"][2].valid_until == "2026-12-15"


def test_a_replaced_claim_keeps_its_list_marker_and_indent():
    text = "# P\n\n1. First.[^k111111]\n   * Nested. [^k222222]\n\n[^k111111]: raw/a.md#L1\n[^k222222]: raw/a.md#L2\n"
    after = replace_claim(text, "pages/reference/p.md", "k222222", "k333333", "Changed.", [Source("raw/b.md", 1, 1)], "Moved.")
    assert "   * Changed.[^k333333]\n" in after
    assert after.endswith("[^k111111]: raw/a.md#L1\n[^k333333]: raw/b.md#L1 | replaces k222222: Moved.\n")


def test_a_removed_claim_and_its_footnote_are_removed():
    after = remove_claim(SSH, "pages/reference/ssh.md", "k5h2w8e")
    assert changes(SSH, after) == (
        ["- All other hosts prefer mlkem768x25519-sha256 when the server supports it.[^k5h2w8e]", "[^k5h2w8e]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L4"],
        [],
    )
    assert set(claims(after)) == {"k3m8q2d", "kp2r8tc"}


def test_removing_a_sections_only_claim_or_the_last_footnote_leaves_no_double_blank():
    text = "# P\n\n## A\n\n- Only.[^k111111]\n\n## B\n\n[^k111111]: raw/a.md#L1\n"
    assert remove_claim(text, "pages/reference/p.md", "k111111") == "# P\n\n## A\n\n## B\n"
    tight = "# P\n\n- One.[^k111111]\n- Two.[^k222222]\n- Three.[^k333333]\n\n[^k111111]: raw/a.md#L1\n[^k222222]: raw/a.md#L2\n[^k333333]: raw/a.md#L3\n"
    assert remove_claim(tight, "pages/reference/p.md", "k222222") == "# P\n\n- One.[^k111111]\n- Three.[^k333333]\n\n[^k111111]: raw/a.md#L1\n[^k333333]: raw/a.md#L3\n"


def test_only_the_named_sections_with_nothing_under_them_lose_their_headings():
    text = (
        "# P\n\n## A\n\n- One.[^k111111]\n\n## B\n\n## C\n\n### D\n\n## E\n\nSome prose.\n\n## F\n\n## G\n\n"
        "[^k111111]: raw/a.md#L1\n"
    )
    wanted = [("A",), ("B",), ("C",), ("C", "D"), ("E",), ("G",)]
    after = edits.drop_empty_sections(text, "pages/reference/p.md", wanted)
    assert after == "# P\n\n## A\n\n- One.[^k111111]\n\n## E\n\nSome prose.\n\n## F\n\n[^k111111]: raw/a.md#L1\n"
    assert edits.drop_empty_sections(text, "pages/reference/p.md", [("C",)]) == text


def test_a_missing_or_repeated_claim_is_refused():
    for edit in (
        lambda text: add_source(text, "pages/reference/p.md", "k999999", [Source("raw/a.md", 1, 1)]),
        lambda text: replace_claim(text, "pages/reference/p.md", "k999999", "k888888", "New.", [Source("raw/a.md", 1, 1)], "Why."),
        lambda text: remove_claim(text, "pages/reference/p.md", "k999999"),
    ):
        with pytest.raises(EditError, match="has no claim k999999"):
            edit("# P\n\n- A.[^k111111]\n\n[^k111111]: raw/a.md#L1\n")
    with pytest.raises(EditError, match="more than once"):
        remove_claim("# P\n\n- A.[^k111111]\n- B.[^k111111]\n\n[^k111111]: raw/a.md#L1\n", "pages/reference/p.md", "k111111")


def test_every_fixture_page_takes_each_edit_and_reads_back_cleanly():
    root = Path(__file__).parent.parent / "eval/fixtures/basic"
    for file in sorted((root / "pages").rglob("*.md")):
        path = str(file.relative_to(root))
        page = parse_page(file.read_text(), path)
        assert page.findings == [], path
        text = file.read_text()
        for step in _steps(page):
            text = step(text)
            assert parse_page(text, path).findings == [], path
            assert "\n\n\n" not in text, path
        replayed = file.read_text()
        for step in _steps(page):
            replayed = step(replayed)
        assert text == replayed, path


def _steps(page):
    """Every kind of edit on a page: two claims, then a source, a replace, and a removal."""
    path = page.path
    section = " > ".join(page.claims[0].section) if page.claims and page.claims[0].section else "New section"
    steps = [
        lambda t: add_claim(t, path, section, "kz00001", "Added.", [source(1)]),
        lambda t: add_claim(t, path, "Fresh > Deeper", "kz00002", "Deeper.", [source(2)], "2026-12-12"),
        lambda t: add_source(t, path, "kz00001", [source(3)]),
        lambda t: replace_claim(t, path, "kz00002", "kz00003", "Replaced.", [source(4)], "Because.", "2026-12-12"),
    ]
    if page.claims:
        steps += [
            lambda t: add_source(t, path, page.claims[0].id, [source(3)]),
            lambda t: replace_claim(t, path, page.claims[-1].id, "kz00004", "Replaced too.", [source(4)], "Because.", "2026-12-12"),
            lambda t: remove_claim(t, path, "kz00001"),
        ]
    return steps


def test_a_missing_subsection_goes_after_the_parents_existing_subsections():
    text = "# P\n\n## A\n\n- A1.[^k111111]\n\n### First\n\n- F1.[^k222222]\n\n## B\n\n- B1.[^k333333]\n\n"
    text += "[^k111111]: raw/a.md#L1\n[^k222222]: raw/a.md#L2\n[^k333333]: raw/a.md#L3\n"
    after = add_claim(text, "pages/reference/p.md", "A > Second", "k444444", "S1.", [Source("raw/b.md", 1, 1)])
    assert "### First\n\n- F1.[^k222222]\n\n### Second\n\n- S1.[^k444444]\n\n## B" in after
    assert after.endswith("[^k222222]: raw/a.md#L2\n[^k444444]: raw/b.md#L1\n[^k333333]: raw/a.md#L3\n")
