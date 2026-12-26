"""Reading pages: frontmatter, sections by heading path, and claims with footnotes."""

import pytest

from knowr.edits import format_footnote
from knowr.pages import Source, page_path, parse_footnote, parse_page, claim_kind

PAGE = """\
---
title: Releases
keywords: [release, deploy]
owner: ops
---
# Release process

Intro text.

## Steps

- Tag the release.[^k2b4c6d]
* Build the image.[^k3d5e7f]

### Rollback

1. Redeploy the last tag. [^k4f6g8h]

```text
- Not a claim.[^k5h7j9k]
# Not a heading
```

## Notes ##

~~~
## Still code
~~~

[^k2b4c6d]: raw/2026/12/a.md#L1
[^k3d5e7f]: raw/2026/12/a.md#L2-3, raw/2026/12/b.md#L1 | from 2026-12-01
[^k4f6g8h]: raw/2026/12/a.md#L4 | until 2027-01-01 | replaces k9m8n7p,k6p5q4r: the old steps | were wrong
"""


def messages(text: str, path: str = "pages/reference/p.md") -> list[tuple[str, int | None, str]]:
    return [(finding.code, finding.line, finding.message) for finding in parse_page(text, path).findings]


def test_a_page_is_read_whole():
    page = parse_page(PAGE, "pages/procedure/release.md")
    assert (page.kind, page.title, page.owner, page.keywords) == ("procedure", "Releases", "ops", ("release", "deploy"))
    assert page.findings == []
    assert [(section.path, section.heading_line) for section in page.sections] == [
        ((), None),
        (("Steps",), 10),
        (("Steps", "Rollback"), 15),
        (("Notes",), 24),
    ]
    assert [(claim.id, claim.text, claim.section, claim.line) for claim in page.claims] == [
        ("k2b4c6d", "Tag the release.", ("Steps",), 12),
        ("k3d5e7f", "Build the image.", ("Steps",), 13),
        ("k4f6g8h", "Redeploy the last tag.", ("Steps", "Rollback"), 17),
    ]


def test_footnotes_carry_sources_dates_and_replaces():
    first, second, third = (claim.footnote for claim in parse_page(PAGE, "p.md").claims)
    assert first.sources == (Source("raw/2026/12/a.md", 1, 1),)
    assert second.sources == (Source("raw/2026/12/a.md", 2, 3), Source("raw/2026/12/b.md", 1, 1))
    assert (second.valid_from, second.valid_until) == ("2026-12-01", None)
    assert (third.valid_until, third.replaces, third.reason) == ("2027-01-01", ("k9m8n7p", "k6p5q4r"), "the old steps | were wrong")


def test_sections_are_found_by_heading_path():
    page = parse_page(PAGE, "p.md")
    (rollback,) = page.section(("Steps", "Rollback"))
    assert page.lines[rollback.start - 1] == "### Rollback"
    assert page.section(("Rollback",)) == []
    twice = parse_page("## Steps\n\n## Steps\n", "p.md")
    assert len(twice.section(("Steps",))) == 2


def test_the_title_falls_back_to_the_first_heading_then_the_file_name():
    assert parse_page("# SSH\n\n## Keys\n", "pages/reference/ssh.md").title == "SSH"
    assert parse_page("Some notes.\n", "pages/reference/my-notes.md").title == "my-notes"
    later = parse_page("## Keys\n\n# Not the title\n", "pages/reference/ssh.md")
    assert later.title == "ssh"
    assert [section.path for section in later.sections] == [("Keys",), ("Not the title",)]


@pytest.mark.parametrize(
    ("path", "kind"),
    [
        ("pages/policy/git.md", "policy"),
        ("pages/reference/git.md", "reference"),
        ("pages/status/work/atlas.md", "status"),
        ("pages/reference/policy/git.md", "reference"),
        ("pages/git.md", "reference"),
        ("pages/policy.md", "reference"),
        ("docs/policy/git.md", "reference"),
    ],
)
def test_the_folder_decides_the_kind(path, kind):
    assert parse_page("---\nkind: procedure\n---\n# T\n", path).kind == kind


@pytest.mark.parametrize("name", ["git.md", "pages/git.md", "policy/git.md", "pages/policy/git.md", "reference/git.md", "pages/reference/git.md"])
def test_a_new_page_goes_in_its_kinds_folder_however_its_named(name):
    assert page_path(name, "policy") == "pages/policy/git.md"


def test_a_topic_folder_goes_inside_the_kinds_folder():
    assert page_path("health/sleep.md", "reference") == "pages/reference/health/sleep.md"
    assert page_path("policy.md", "policy") == "pages/policy/policy.md"


def test_unknown_frontmatter_keys_are_kept_out_of_the_way():
    page = parse_page("---\nauthor: someone\ntags: [a, b]\n---\n# T\n", "p.md")
    assert page.findings == [] and page.title == "T"


@pytest.mark.parametrize(
    "text, line, message",
    [
        ("---\nstale_after: soon\n---\n# T\n", 2, None),
        ("---\ntitle: T\nkeywords: [a, b, c, d, e, f, g, h, i]\n---\n", 3, "keywords: at most 8 items allowed, got 9"),
        ("---\ntitle: !!python/name:os.system\n---\n", 2, "tags aren't allowed"),
        ("---\ntitle: T\ntitle: U\n---\n", 3, "the key 'title' appears more than once"),
        ("---\ntitle: [unclosed\n---\n", 2, None),
        ("---\ntitle: T\n", 1, "frontmatter starts with --- but never ends"),
    ],
)
def test_bad_frontmatter_is_a_finding_and_the_page_still_reads(text, line, message):
    page = parse_page(text + "\n- A claim.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n", "pages/reference/p.md")
    (finding,) = page.findings
    assert (finding.code, finding.line) == ("frontmatter", line)
    if message:
        assert finding.message == message
    assert page.kind == "reference"


def test_a_footnote_body_must_parse():
    assert parse_footnote("raw/a.md#L1 | from 2026-01-01 | until 2026-06-30")[1] is None
    for body, problem in [
        ("notes/a.md#L1", "'notes/a.md#L1' isn't a source such as raw/2026/12/name.md#L3-4"),
        ("raw/a.md", "'raw/a.md' isn't a source such as raw/2026/12/name.md#L3-4"),
        ("raw/a.md#L3-2", "the line range in 'raw/a.md#L3-2' is backwards or starts below 1"),
        ("raw/a.md#L0", "the line range in 'raw/a.md#L0' is backwards or starts below 1"),
        ("raw/a.md#L1 | from 2026-02-30", "'2026-02-30' isn't a valid date"),
        ("raw/a.md#L1 | from 2026-01-01 | from 2026-02-01", "'from' appears more than once"),
        ("raw/a.md#L1 | since 2026-01-01", "'since 2026-01-01' isn't from DATE, until DATE, archived DATE, keeps SOURCE, disputes ID, or replaces ID: reason"),
        ("raw/a.md#L1 | replaces k2b4c6d", "'replaces k2b4c6d' isn't from DATE, until DATE, archived DATE, keeps SOURCE, disputes ID, or replaces ID: reason"),
    ]:
        assert parse_footnote(body) == (None, problem)


def test_claim_syntax_problems_are_findings():
    assert messages("- A.[^k2b4c6d]\n") == [("claim-syntax", 1, "claim k2b4c6d has no footnote definition")]
    assert messages("Text.\n\n[^k2b4c6d]: raw/a.md#L1\n") == [("claim-syntax", 3, "footnote k2b4c6d isn't referenced by a claim")]
    assert messages("- A.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md\n") == [
        ("claim-syntax", 3, "footnote k2b4c6d: 'raw/a.md' isn't a source such as raw/2026/12/name.md#L3-4")
    ]
    assert messages("- A.[^k2b4c6d]\n- B.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n") == [
        ("claim-syntax", 2, "claim ID k2b4c6d is used more than once")
    ]
    assert messages("- A.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n[^k2b4c6d]: raw/a.md#L2\n") == [
        ("claim-syntax", 4, "footnote k2b4c6d is defined more than once")
    ]


def test_references_belong_at_the_end_of_a_single_line_list_item():
    assert messages("See [^k2b4c6d] here.\n\n[^k2b4c6d]: raw/a.md#L1\n") == [
        ("claim-syntax", 1, "footnote reference k2b4c6d isn't at the end of a single-line list item"),
        ("claim-syntax", 3, "footnote k2b4c6d isn't referenced by a claim"),
    ]
    assert messages("- A long claim\n  that wraps.[^k2b4c6d]\n\n[^k2b4c6d]: raw/a.md#L1\n")[0] == (
        "claim-syntax",
        2,
        "footnote reference k2b4c6d isn't at the end of a single-line list item",
    )
    two = "- A.[^k2b4c6d] B.[^k3d5e7f]\n\n[^k2b4c6d]: raw/a.md#L1\n[^k3d5e7f]: raw/a.md#L2\n"
    assert ("claim-syntax", 1, "a claim has more than one knowr footnote reference") in messages(two)


def test_other_footnotes_and_code_are_left_alone():
    page = parse_page("- A note.[^1]\n- Not an ID.[^kiiiiii]\n\n[^1]: Some footnote.\n\n```\n- In code.[^k2b4c6d]\n", "p.md")
    assert page.claims == [] and page.findings == []
    indented = parse_page("   ```\n## Code\n   ```\n## Real\n", "p.md")
    assert [section.path for section in indented.sections] == [(), ("Real",)]


def test_crlf_and_trailing_spaces():
    page = parse_page("## Keys  \r\n\r\n- A.[^k2b4c6d]  \r\n\r\n[^k2b4c6d]: raw/a.md#L1\r\n", "p.md")
    assert page.findings == []
    assert [(claim.text, claim.section) for claim in page.claims] == [("A.", ("Keys",))]


def test_uncited_text_lines_leave_out_structure():
    text = (
        "---\ntitle: T\n---\n# T\n\nIntro line.\n\n## Steps\n\n- A claim.[^k111111]\n- An uncited item.\n"
        "```bash\n# not a heading\n```\n\n[^k111111]: raw/x.md#L1\n"
    )
    page = parse_page(text, "pages/reference/t.md")
    assert [page.lines[number - 1] for number in page.text_lines] == [
        "Intro line.",
        "- An uncited item.",
        "```bash",
        "# not a heading",
        "```",
    ]


def test_a_footnote_names_the_claims_it_disputes():
    note, error = parse_footnote("raw/a.md#L1 | from 2026-12-01 | disputes k2b4c6d,k3c5d7e")
    assert error is None and note.disputes == ("k2b4c6d", "k3c5d7e") and note.valid_from == "2026-12-01"
    assert parse_footnote("raw/a.md#L1 | disputes k2b4c6d | disputes k3c5d7e") == (None, "'disputes' appears more than once")
    with_reason, _ = parse_footnote("raw/a.md#L1 | replaces k2b4c6d: moved | disputes k3c5d7e")
    assert (with_reason.reason, with_reason.disputes) == ("moved", ("k3c5d7e",))


def test_a_footnote_names_the_sources_of_what_it_keeps():
    body = "raw/new.md#L2 | from 2026-12-12 | keeps raw/old.md#L3, raw/older.md#L1-2 | replaces kp2r8tc: moved | keeps going"
    footnote, problem = parse_footnote(body)
    assert problem is None
    assert footnote.keeps == (Source("raw/old.md", 3, 3), Source("raw/older.md", 1, 2))
    assert footnote.cited == (Source("raw/new.md", 2, 2), *footnote.keeps)
    assert footnote.reason == "moved | keeps going"
    assert format_footnote("kaaaaa1", footnote) == f"[^kaaaaa1]: {body}"
    for wrong, message in (("keeps raw/a.md#L1 | keeps raw/b.md#L1", "'keeps' appears more than once"), ("keeps raw/a.md", "isn't a source"), ("keeps raw/a.md#L4-2", "backwards")):
        assert message in parse_footnote(f"raw/new.md#L2 | {wrong}")[1]


def test_a_subject_pages_sections_count_as_other_kinds():
    assert [claim_kind("reference", section) for section in (("Rules", "Style"), ("STEPS",), ("Status",), ("Hosts", "Rules"), ())] == [
        "policy", "procedure", "status", "reference", "reference",
    ]  # fmt: skip
    assert claim_kind("status", ("Rules",)) == "status"
