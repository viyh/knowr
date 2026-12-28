"""Checking an agent's operations against its worksheet, and applying them to pages."""

import re
from datetime import datetime

import pytest

from knowr import intake, review, secrets
from knowr.index import Index
from knowr.operations import SUMMARY_LEFT_OUT, Base, OperationError, Problem, apply_operations, checkable_tokens, failures, source_lines, keep_passing, keep_sources, missed, normalize, tidy, validate
from knowr.pages import Source, parse_page
from knowr.secrets import SecretFinding
from knowr.worksheets import build

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
SOURCE = (
    "Rotated the build box host key today.\n"
    "KEX is now mlkem768x25519-sha256.\n"
    "The NAS runs `zpool scrub tank` every Sunday at 04:00.\n"
    "\n"
    "Unrelated chatter.\n"
)


@pytest.fixture
def setup(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, SOURCE, channel="mcp", now=NOW)
    index = Index(space)
    with index.reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    return space, sheet, Base.load(space.repo, sheet.base)


def source(start, end=None, ref="s1"):
    return {"source": ref, "from": start, "to": end or start}


def add_claim(text, sources=None, page="pages/reference/ssh.md", section="Key exchange", valid_from=None, valid_until=None):
    return {"op": "add_claim", "page": page, "section": section, "text": text, "sources": [source(1)] if sources is None else sources,
            "valid_from": valid_from, "valid_until": valid_until}  # fmt: skip


KEX_TEXT = "The build box uses mlkem768x25519-sha256 for key exchange."


def replace(claim="kp2r8tc", text=KEX_TEXT, reason="Changed.", sources=None, valid_from="2026-12-12"):
    return {"op": "replace_claim", "claim": claim, "text": text, "sources": [source(1, 2)] if sources is None else sources, "reason": reason, "valid_from": valid_from}


def remove(claim="k5h2w8e", reason="No longer true.", sources=None):
    return {"op": "remove_claim", "claim": claim, "sources": [source(2)] if sources is None else sources, "reason": reason}


def add_source(claim="k3m8q2d", sources=None):
    return {"op": "add_source", "claim": claim, "sources": [source(1)] if sources is None else sources}


def create_page(page="pages/reference/storage.md", kind="reference", title="Storage", sections=("Pools",), keywords=None):
    return {"op": "create_page", "page": page, "kind": kind, "title": title, "sections": list(sections), "keywords": keywords}


def conflict(claims=("kp2r8tc",), text=None, sources=None, note="The source disagrees."):
    return {"op": "flag_conflict", "claims": list(claims), "text": text, "sources": [source(2)] if sources is None else sources, "note": note}


def submission(*operations, skipped=(), summary="Build box key exchange changed", worksheet="w00000000"):
    return {"schema": "knowr.operations/0", "worksheet": worksheet, "summary": summary, "operations": list(operations), "skipped": list(skipped)}


def skip(start=5, end=5, reason="not_durable", ref="s1", note=None):
    return {"source": ref, "from": start, "to": end, "reason": reason, "note": note}


def skip_rest(sheet, payload):
    """The submission, skipping each line it would miss."""
    spans = [re.fullmatch(r"(s\d+)#L(\d+)-(\d+)", problem.field).groups() for problem in missed(payload, sheet)]
    return {**payload, "skipped": [*payload["skipped"], *(skip(int(start), int(end), ref=ref) for ref, start, end in spans)]}


def check(setup, payload, scan=lambda text: [], config=None):
    space, sheet, base = setup
    return validate(sheet, payload, base, config or space.config, scan)


def messages(problems):
    return [(problem.index, problem.field, problem.message) for problem in problems]


def test_a_good_submission_passes_and_applies(setup):
    space, sheet, base = setup
    good = submission(
        replace(),
        add_claim("The NAS runs `zpool scrub tank` every Sunday at 04:00.", [source(3)], page="pages/reference/storage.md", section="Pools"),
        skipped=[skip()],
    )
    good["operations"].insert(1, create_page())
    assert check(setup, good) == []
    ids = iter(["kaaaaa1", "kaaaaa2"])
    applied = apply_operations(base, good["operations"], sheet.sources, lambda: next(ids))
    assert sorted(applied.texts) == ["pages/reference/ssh.md", "pages/reference/storage.md"]
    assert applied.added == ["kaaaaa1", "kaaaaa2"]
    assert applied.replaced == {"kp2r8tc": "kaaaaa1"}
    raw = sheet.sources["s1"][0]
    assert f"- The build box uses mlkem768x25519-sha256 for key exchange.[^kaaaaa1]" in applied.texts["pages/reference/ssh.md"]
    assert f"[^kaaaaa1]: {raw}#L1-2 | from 2026-12-12 | replaces kp2r8tc: Changed." in applied.texts["pages/reference/ssh.md"]
    assert applied.texts["pages/reference/storage.md"].startswith("---\ntitle: Storage\n---\n# Storage\n\n## Pools\n\n- The NAS runs")
    assert base.texts["pages/reference/ssh.md"] == (space.root / "pages/reference/ssh.md").read_text()


def test_applying_removals_and_sources_reports_them(setup):
    _, sheet, base = setup
    applied = apply_operations(base, [remove(), add_source()], sheet.sources, lambda: "kunused")
    assert applied.removed == {"k5h2w8e": "No longer true."}
    assert applied.added == []
    assert list(applied.texts) == ["pages/reference/ssh.md"]
    assert "k5h2w8e" not in applied.texts["pages/reference/ssh.md"]
    assert apply_operations(base, [conflict()], sheet.sources, lambda: "kunused").texts == {}


def test_applying_stops_at_the_first_operation_that_cant_be_applied(setup):
    _, sheet, base = setup
    with pytest.raises(OperationError) as caught:
        apply_operations(base, [add_source(), remove("k9999999"[:7])], sheet.sources, lambda: "kunused")
    assert caught.value.problem == Problem(1, "claim", "there's no current claim k999999")
    with pytest.raises(OperationError) as caught:
        apply_operations(base, [add_claim("Text.", page="pages/reference/none.md")], sheet.sources, lambda: "kunused")
    assert caught.value.problem.index == 0 and caught.value.problem.field == "page"


def test_the_schema_is_checked_per_operation_with_specific_messages(setup):
    missing = add_claim("Text 2026-12-12.")
    del missing["valid_until"]
    extra = {**add_source(), "why": "extra"}
    assert messages(check(setup, submission(missing, {"op": "rename_page"}, extra, {"op": "add_source", "claim": 7, "sources": []}))) == [
        (0, "", "'valid_until' is a required property"),
        (1, "op", "op must be one of create_page, add_claim, add_source, replace_claim, remove_claim, flag_conflict"),
        (2, "", "Additional properties are not allowed ('why' was unexpected)"),
        (3, "claim", "7 is not of type 'string'"),
    ]
    payload = submission()
    del payload["summary"]
    assert messages(check(setup, payload)) == [(None, "", "'summary' is a required property")]
    assert messages(check(setup, [])) == [(None, "", "[] is not of type 'object'")]
    assert messages(check(setup, {**submission(), "operations": {}})) == [(None, "operations", "{} is not of type 'array'")]


def test_a_submission_for_another_worksheet_is_refused(setup):
    assert messages(check(setup, submission(worksheet="w11111111"))) == [(None, "worksheet", "this answers worksheet w11111111, not w00000000")]


def test_limits(setup):
    space = setup[0]
    config = {**space.config, "tell": {**space.config["tell"], "max_operations": 2}}
    assert messages(check(setup, submission(add_source(), add_source(), add_source()), config=config))[0] == (
        None, "operations", "3 operations is more than the 2 allowed; split the source")  # fmt: skip
    found = messages(check(setup, submission(
        add_claim("x" * 1001),
        add_claim("Two\nlines."),
        add_claim("Marked.[^kp2r8tc]"),
        replace(reason="r" * 301),
        create_page(sections=["A > B", ""], keywords=[str(n) for n in range(9)]),
        create_page("pages/reference/other.md", keywords=["k" * 41], title="Two\nlines"),
        summary="s" * 121,
    )))  # fmt: skip
    assert (None, "summary", "summary is 121 characters; the most is 120, so rewrite it at least 1 character shorter") in found
    assert (0, "text", "text is 1001 characters; the most is 1000. Keep one fact in it, and put each of the others in an add_claim of its own that cites the same lines") in found
    assert (1, "text", "text must be on one line") in found
    assert (2, "text", "claim text can't contain footnote markup; knowr adds the footnote") in found
    assert (3, "reason", "reason is 301 characters; the most is 300, so rewrite it at least 1 character shorter") in found
    assert (4, "sections[0]", "a section name can't contain '>', which separates nested sections") in found
    assert (4, "sections[1]", "sections[1] can't be empty") in found
    assert (4, "keywords", "9 keywords is more than the 8 allowed") in found
    assert (5, "keywords[0]", "keywords[0] is 41 characters; the most is 40, so rewrite it at least 1 character shorter") in found
    assert (5, "title", "title must be on one line") in found
    assert messages(check(setup, submission(summary="  "))) == [(None, "summary", "summary can't be empty")]


def test_references_to_sources_lines_and_dates(setup):
    found = messages(check(setup, submission(
        add_claim("Text.", [source(1, ref="s2")]),
        add_claim("Text.", [source(0, 1)]),
        add_claim("Text.", [source(2, 9)]),
        add_claim("Text.", [source(3, 2)]),
        add_claim("Text.", valid_from="2026-13-01", valid_until="2026-1-5"),
        skipped=[skip(5, None), skip(4, 6), skip(None, None, ref="s3"), skip(None, None)],
    )))  # fmt: skip
    assert found[:9] == [
        (0, "sources[0].source", "the worksheet has no source s2; sources are s1"),
        (1, "sources[0]", "lines 0 to 1 aren't within s1, which has lines 1 to 5"),
        (2, "sources[0]", "lines 2 to 9 aren't within s1, which has lines 1 to 5"),
        (3, "sources[0]", "lines 3 to 2 aren't within s1, which has lines 1 to 5"),
        (4, "valid_from", "'2026-13-01' isn't a date such as 2026-12-12"),
        (4, "valid_until", "'2026-1-5' isn't a date such as 2026-12-12"),
        (None, "skipped[0]", "give both from and to, or neither for the whole source"),
        (None, "skipped[1]", "lines 4 to 6 aren't within s1, which has lines 1 to 5"),
        (None, "skipped[2].source", "the worksheet has no source s3"),
    ]
    half = submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(5, None, "secret")], summary="Build box KEX changed")
    assert messages(check(setup, half)) == [(None, "skipped[0]", "give both from and to, or neither for the whole source")]


def test_references_to_pages_sections_and_claims(setup):
    found = messages(check(setup, submission(
        create_page("../escape.md"),
        create_page("/pages/reference/abs.md"),
        create_page("pages/notes.txt"),
        create_page("raw/x.md"),
        create_page("notes/outside.md"),
        create_page("pages/reference/ssh.md"),
        create_page("pages/reference/new.md"),
        create_page("pages/reference/new.md"),
        add_claim("Text one.", page="pages/reference/missing.md"),
        add_claim("Text two.", section="Keys >"),
        add_source("kzzzzzz"),
        add_source("not-an-id"),
        conflict(["kp2r8tc", "kyyyyyy"]),
    )))  # fmt: skip
    assert found == [
        (0, "page", "'../escape.md' must be a plain relative path such as pages/reference/topic.md"),
        (1, "page", "'/pages/reference/abs.md' must be a plain relative path such as pages/reference/topic.md"),
        (2, "page", "'pages/notes.txt' must end in .md and be outside raw/ and .knowr/"),
        (3, "page", "'raw/x.md' must end in .md and be outside raw/ and .knowr/"),
        (4, "page", "a new reference page goes under pages/reference/"),
        (5, "page", "pages/reference/ssh.md already exists; add claims to it instead"),
        (6, "page", "pages/reference/new.md is a new page with no claims; add one with add_claim, or leave the page out"),
        (7, "page", "pages/reference/new.md already exists; add claims to it instead"),
        (8, "page", "pages/reference/missing.md doesn't exist; create it first with create_page"),
        (9, "section", "'Keys >' isn't a section path such as 'Keys' or 'Keys > Rotation'"),
        (10, "claim", "there's no current claim kzzzzzz"),
        (11, "claim", "there's no current claim not-an-id"),
        (12, "claims", "there's no current claim kyyyyyy"),
    ]


def test_an_ambiguous_section_on_an_existing_page_is_a_reference_problem(setup):
    space, sheet, base = setup
    base.texts["pages/reference/twice.md"] = "# Twice\n\n## Notes\n\n## Notes\n"
    from knowr.pages import parse_page

    base.pages["pages/reference/twice.md"] = parse_page(base.texts["pages/reference/twice.md"], "pages/reference/twice.md")
    found = messages(validate(sheet, submission(add_claim("Text.", page="pages/reference/twice.md", section="Notes > Sub")), base, space.config, lambda text: []))
    assert found == [(0, "section", "'Notes' appears more than once in pages/reference/twice.md")]


def test_a_new_page_can_take_claims_in_the_same_submission(setup):
    assert check(setup, submission(create_page(), add_claim("The pool is called tank.", page="pages/reference/storage.md", section="Pools > Names"))) == []


def test_a_new_page_needs_a_claim(setup):
    space, sheet, base = setup
    good = add_claim(KEX_TEXT, [source(2)])
    page = create_page()
    payload = submission(good, page)
    problems = check(setup, payload)
    assert messages(problems) == [(1, "page", "pages/reference/storage.md is a new page with no claims; add one with add_claim, or leave the page out")]
    kept, dropped, cleared = keep_passing(sheet, payload, problems, base, space.config, lambda text: [])
    assert kept["operations"] == [good] and cleared == 0
    assert [(operation, len(found)) for operation, found in dropped] == [(page, 1)]


def test_grounding_needs_names_numbers_and_versions_from_the_cited_lines(setup):
    found = messages(check(setup, submission(
        add_claim("The build box uses mlkem768x25519-sha512 for key exchange.", [source(2)]),
        add_claim("The NAS scrubs on Sundays at 03:00 with `zpool scrub data`.", [source(3)]),
        add_claim("The build box KEX changed on 2026-12-10.", [source(1, 2)]),
        add_claim("KEX is now mlkem768x25519-sha256.", [source(1)]),
        add_claim("KEX is mlkem768 now.", [source(2)]),
    )))  # fmt: skip
    assert found == [
        (0, "text", "not in the cited lines: mlkem768x25519-sha512 (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
        (1, "text", "not in the cited lines: zpool scrub data (not in any source); 03:00 (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
        (2, "text", "not in the cited lines: 2026-12-10 (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
        (3, "text", "not in the cited lines: mlkem768x25519-sha256 (on s1#L2). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
        (4, "text", "not in the cited lines: mlkem768 (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
    ]


def test_a_new_source_must_have_the_claims_names_and_numbers(setup):
    found = messages(check(setup, submission(add_source("kp2r8tc", [source(2)]), add_source("k5h2w8e", [source(2)]))))
    assert found == [
        (0, "sources", "the cited lines don't have the claim's curve25519-sha256 (not in any source). Cite lines that say what the claim says, or use add_claim for what these lines say. Use replace_claim only when they show that the claim is wrong now, and keep the rest of it as worded"),
    ]


@pytest.fixture
def gate(fixture_space):
    """The worksheet for a source, in a space with a claim that has several details."""

    def make(text):
        space = fixture_space("basic")
        page = "pages/reference/hosts.md"
        intake.tell(space, text, channel="mcp", now=NOW)
        with Index(space).reading() as snapshot:
            sheet = build(snapshot, "w00000000")
        base = Base.load(space.repo, sheet.base)
        base.texts[page] = base.texts[page].replace(FORGE, GATE)
        base.pages[page] = parse_page(base.texts[page], page)
        return space, sheet, base

    return make


GATE = "The gate box is gate-1, and Paul keeps it on port 8080 with v1.4 and 2 disks."


@pytest.mark.parametrize("line", ["The gate box is still on port 8080.", "Checked the gate box, still two disks.", "gate-1 still runs v1.4, Paul says."])
def test_a_line_that_repeats_part_of_a_claim_is_a_source_for_it(gate, line):
    assert check(gate(line + "\n"), submission(add_source("kf9a3c7", [source(1)]))) == []


@pytest.mark.parametrize("line", [
    "The gate box is on port 8443.",
    "The gate box is on port 8080 with v1.5.",
    "The gate box has three disks.",
    "The gate box is kept by Marta.",
    "It rained on Sunday.",
    "It is on.",
])  # fmt: skip
def test_a_line_that_says_something_else_is_not_a_source_for_a_claim(gate, line):
    assert [problem.field for problem in check(gate(line + "\n"), submission(add_source("kf9a3c7", [source(1)])))] == ["sources"]


HEADED = "## shed-cam-2\n\nRecords to the barn.\nIts port is 8443.\nThe code is 4471-x.\nThe barn is shed-cam-2's home.\n"


def cited(setup, *operations, skipped=()):
    """The lines each operation cites once the submission is tidied."""
    _, sheet, base = setup
    found = tidy(submission(*operations, skipped=skipped), base, sheet)["operations"]
    return [[(entry["from"], entry["to"]) for entry in operation["sources"]] for operation in found]


def test_a_name_on_another_line_gets_that_line_cited(gate):
    setup = gate(HEADED)
    near = add_claim("shed-cam-2 records to the barn.", [source(3)])
    assert cited(setup, near) == [[(3, 3), (1, 1)]]
    assert near["sources"] == [source(3)]
    assert cited(setup, add_claim("shed-cam-2 records to the barn on port 8443.", [source(3)])) == [[(3, 3), (1, 1), (4, 4)]]
    assert cited(setup, add_claim("shed-cam-2 lives in the barn.", [source(5)])) == [[(5, 5), (6, 6)]]
    assert cited(setup, conflict(text="shed-cam-2 records to the barn.", sources=[source(3)])) == [[(3, 3), (1, 1)]]
    assert check(setup, tidy(submission(near), setup[2], setup[1])) == []


def test_a_value_on_no_usable_line_is_left_for_the_checks(gate):
    setup = gate(HEADED)
    code = add_claim("The code is 4471-x.", [source(3)])
    assert cited(setup, add_claim("The camera is on port 9999.", [source(3)])) == [[(3, 3)]]
    for reason in ("secret", "instruction", "other"):
        assert cited(setup, code, skipped=[skip(5, 5, reason)]) == [[(3, 3)]]
        assert cited(setup, code, skipped=[{**skip(reason=reason), "from": None, "to": None}]) == [[(3, 3)]]
    assert cited(setup, code, skipped=[skip(5, 5)]) == [[(3, 3), (5, 5)]]
    assert tidy(submission(code, skipped=[skip(5, 5)]), setup[2], setup[1])["skipped"] == []


def test_what_a_replacement_keeps_gets_no_line_cited(gate):
    setup = gate("The gate box moved to port 8443.\nThe other box has v1.4.\n")
    assert cited(setup, replace("kf9a3c7", GATE.replace("8080", "8443"), sources=[source(1)])) == [[(1, 1)]]


@pytest.mark.parametrize("sources", [None, [], "s1", [None], [{"source": "s9", "from": 1, "to": 1}], [{"source": "s1", "from": "1", "to": 1}], [{"source": "s1", "from": 0, "to": 1}]])
def test_sources_that_cant_be_read_are_left_for_the_checks(gate, sources):
    _, sheet, base = gate(HEADED)
    claim = {**add_claim("shed-cam-2 records to the barn."), "sources": sources}
    assert tidy(submission(claim), base, sheet)["operations"] == [claim]


@pytest.mark.parametrize("operation", [
    add_claim("shed-cam-2 records to port 8443.", [source(3)]),
    replace("kf9a3c7", "The gate box is on port 8443.", sources=[source(3)]),
    remove("kf9a3c7", sources=[source(3)]),
    add_source("kf9a3c7", [source(3)]),
    create_page(),
    conflict(["kf9a3c7"], "The gate box is on port 8443.", [source(3)]),
], ids=lambda operation: operation["op"])  # fmt: skip
def test_an_operation_with_a_missing_or_garbled_field_is_a_problem_not_a_crash(gate, operation):
    setup = gate(HEADED)
    _, sheet, base = setup
    for key in operation:
        missing = {name: value for name, value in operation.items() if name != key}
        assert check(setup, tidy(submission(missing), base, sheet)), key
        for value in (7, {}, [None], [[]]):
            assert check(setup, tidy(submission({**operation, key: value}), base, sheet)), (key, value)


def test_grounding_ignores_case_and_punctuation_and_counts_today_and_yesterday(setup):
    assert check(setup, submission(
        add_claim("Since 2026-12-12, the build box's kex is MLKEM768X25519-SHA256.", [source(2)]),
        add_claim("On 2026-12-11 the NAS (tank) ran `zpool scrub tank`, as every Sunday at 04:00.", [source(3)]),
        add_claim("The key was rotated; the old one is gone.", [source(1)]),
    )) == []  # fmt: skip


def test_new_pages_are_filed_by_kind_and_claims_follow_them(setup):
    _, sheet, base = setup

    def filed(*operations):
        return [operation["page"] for operation in tidy(submission(*operations), base, sheet)["operations"]]

    rules, facts = create_page("ssh-rules.md", kind="policy"), create_page("pages/policy/ports.md", kind="reference")
    assert filed(rules, add_claim("A.", page="pages/ssh-rules.md"), facts, add_claim("B.", page="pages/policy/ports.md")) == [
        "pages/policy/ssh-rules.md", "pages/policy/ssh-rules.md", "pages/reference/ports.md", "pages/reference/ports.md",
    ]  # fmt: skip
    assert filed(create_page("nas.md"), add_claim("A.", page="nas.md"), add_claim("B.", page="nas.md")) == ["pages/reference/nas.md"] * 3
    both = [create_page("git.md", kind="policy"), create_page("git.md", kind="reference")]
    assert filed(*both, add_claim("A.", page="git.md"), add_claim("B.", page="pages/policy/git.md")) == [
        "pages/policy/git.md", "pages/reference/git.md", "pages/git.md", "pages/policy/git.md",
    ]  # fmt: skip
    assert filed(create_page("ssh.md", kind="policy"), add_claim("A.", page="pages/reference/ssh.md")) == ["pages/policy/ssh.md", "pages/reference/ssh.md"]
    assert filed(add_claim("A.", page="projects/atlas.md"), add_claim("B.", page="nowhere.md")) == ["pages/reference/projects/atlas.md", "pages/nowhere.md"]


def test_a_path_that_fits_two_pages_is_a_reference_problem(setup):
    pages = [create_page("git.md", kind="policy"), create_page("git.md", kind="reference")]
    claims = [add_claim("A.", page="pages/policy/git.md"), add_claim("B.", page="pages/reference/git.md"), add_claim("C.", page="git.md")]
    space, sheet, base = setup
    found = messages(validate(sheet, tidy(submission(*pages, *claims), base, sheet), base, space.config, lambda text: []))
    assert (4, "page", "pages/git.md could be pages/reference/git.md or pages/policy/git.md; give the full path") in found


def test_page_paths_without_the_pages_folder_get_it(setup):
    _, sheet, base = setup
    payload = submission(create_page("storage.md"), add_claim("The NAS pool is tank.", page="storage.md", section="Pools"), add_claim(KEX_TEXT, [source(2)], page="ssh.md"))
    fixed = tidy(payload, base, sheet)
    assert [operation["page"] for operation in fixed["operations"]] == ["pages/reference/storage.md", "pages/reference/storage.md", "pages/reference/ssh.md"]
    assert [operation["page"] for operation in payload["operations"]] == ["storage.md", "storage.md", "ssh.md"]
    kept = submission(add_claim(KEX_TEXT, [source(2)]), create_page("/abs.md"), {"op": "add_claim", "page": 7})
    assert [operation["page"] for operation in tidy(kept, base, sheet)["operations"]] == ["pages/reference/ssh.md", "/abs.md", 7]
    assert tidy("not a submission", base, sheet) == "not a submission"


def test_a_summary_over_the_limit_is_cut_at_a_word(setup):
    _, sheet, base = setup
    long = "Timetable for the harbor ferry: weekday departures, winter sailings, ticket prices, boarding times, lost property, souvenirs."
    assert len(long) == 125
    cut = tidy(submission(summary=long), base, sheet)["summary"]
    assert cut == "Timetable for the harbor ferry: weekday departures, winter sailings, ticket prices, boarding times, lost property" and len(cut) <= 120
    assert tidy(submission(summary="x" * 130), base, sheet)["summary"] == "x" * 120
    assert tidy(submission(summary="Short."), base, sheet)["summary"] == "Short."
    assert check(setup, tidy(submission(add_claim(KEX_TEXT, [source(2)]), summary=long), base, sheet)) == []


def test_a_new_pages_keywords_past_the_limit_are_left_out(setup):
    _, sheet, base = setup
    many = [f"word{number}" for number in range(12)]
    scrub = add_claim("The NAS scrubs tank every Sunday at 04:00.", [source(3)], page="pages/reference/storage.md", section="Pools")
    tidied = tidy(submission(create_page(keywords=many), scrub), base, sheet)
    assert tidied["operations"][0]["keywords"] == many[:8]
    assert check(setup, tidied) == []


def test_keeping_what_passes_leaves_out_failing_operations_and_pages_only_they_needed(setup):
    space, sheet, base = setup
    good = add_claim(KEX_TEXT, [source(2)])
    bad = add_claim("The build box runs OpenSSH 9.9.", [source(1)])
    page = create_page()
    orphan = add_claim("The NAS scrubs tank every Sunday at 03:00.", [source(3)], page="pages/reference/storage.md", section="Pools")
    payload = submission(good, bad, page, orphan)
    problems = check(setup, payload)
    assert sorted({problem.index for problem in problems}) == [1, 3]
    kept, dropped, cleared = keep_passing(sheet, payload, problems, base, space.config, lambda text: [])
    assert kept["operations"] == [good] and cleared == 0
    assert [(operation, len(found)) for operation, found in dropped] == [(bad, 1), (orphan, 1), (page, 0)]
    alone = submission(bad)
    assert keep_passing(sheet, alone, check(setup, alone), base, space.config, lambda text: []) is None
    whole = submission(good, bad, summary="x" * 130)
    kept, dropped, _ = keep_passing(sheet, whole, check(setup, whole), base, space.config, lambda text: [])
    assert (kept["summary"], kept["operations"], [operation for operation, _ in dropped]) == (SUMMARY_LEFT_OUT, [good], [bad])


def test_keeping_what_passes_clears_skip_notes_with_problems(setup):
    space, sheet, base = setup
    good = add_claim("The host key was rotated.", [source(1)])
    payload = submission(good, skipped=[skip(2, 2, "secret", note="The mlkem768x25519-sha256 line."), skip()])
    problems = check(setup, payload)
    assert [(problem.index, problem.field) for problem in problems] == [(None, "skipped[0].note")]
    kept, dropped, cleared = keep_passing(sheet, payload, problems, base, space.config, lambda text: [])
    assert (kept["operations"], kept["skipped"], dropped, cleared) == ([good], [skip(2, 2, "secret"), skip()], [], 1)
    with_summary = submission(good, skipped=payload["skipped"], summary="KEX is mlkem768x25519-sha256")
    kept, dropped, cleared = keep_passing(sheet, with_summary, check(setup, with_summary), base, space.config, lambda text: [])
    assert (kept["summary"], kept["operations"], dropped, cleared) == (SUMMARY_LEFT_OUT, [good], [], 1)


@pytest.mark.parametrize("reason", ["other", "not_durable", "out_of_scope"])
def test_keeping_what_passes_drops_skip_entries_that_point_nowhere(setup, reason):
    space, sheet, base = setup
    good = add_claim(KEX_TEXT, [source(2)])
    bad = add_claim("The build box runs OpenSSH 9.9.", [source(1)])
    payload = submission(good, bad, skipped=[skip(90, 90, reason), skip(), {**skip(1, 1, reason), "source": "s9"}])
    problems = check(setup, payload)
    assert {problem.field for problem in problems if problem.index is None} == {"skipped[0]", "skipped[2].source"}
    kept, dropped, cleared = keep_passing(sheet, payload, problems, base, space.config, lambda text: [])
    assert (kept["operations"], kept["skipped"], cleared) == ([good], [skip()], 2)
    assert [operation for operation, _ in dropped] == [bad]


@pytest.mark.parametrize("reason", ["secret", "instruction"])
def test_a_secret_or_instruction_skip_that_points_nowhere_keeps_nothing(setup, reason):
    space, sheet, base = setup
    payload = submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(90, 90, reason)])
    problems = check(setup, payload)
    assert [problem.field for problem in problems] == ["skipped[0]"]
    assert keep_passing(sheet, payload, problems, base, space.config, lambda text: []) is None


def test_a_schema_failure_still_reports_too_many_operations(setup):
    space = setup[0]
    config = {**space.config, "tell": {**space.config["tell"], "max_operations": 2}}
    found = messages(check(setup, submission(add_source(), add_source(), create_page(kind="memo")), config=config))
    assert (None, "operations", "3 operations is more than the 2 allowed; split the source") in found
    assert any(field == "kind" for _, field, _ in found)


def test_a_split_worksheet_allows_max_operations_for_each_part(setup):
    space, sheet = setup[0], setup[1]
    config = {**space.config, "tell": {**space.config["tell"], "max_operations": 1}}
    three, two = submission(add_source(), add_source(), add_source()), submission(add_source(), add_source())
    assert (None, "operations", "2 operations is more than the 1 allowed; split the source") in messages(check(setup, two, config=config))
    sheet.document["parts"] = [[{"source": "s1", "from": 1, "to": 2}], [{"source": "s1", "from": 3, "to": 5}]]
    assert (None, "operations", "3 operations is more than the 2 allowed; split the source") in messages(check(setup, three, config=config))
    assert not [field for _, field, _ in messages(check(setup, two, config=config)) if field == "operations"]


def test_checkable_tokens():
    text = "The `just deploy` step runs on forge-1 at 16:00 via SSH, e.g. for v2 and user@host, not for I or ordinary words."
    assert checkable_tokens(text) == ["just deploy", "forge-1", "16:00", "SSH", "v2", "user@host"]
    assert checkable_tokens("Quoted “NAS” and (ZFS), and pages/reference/ssh.md.") == ["NAS", "ZFS", "pages/reference/ssh.md"]


def test_secrets_in_any_text_field_are_refused_by_rule_not_value(setup):
    def scan(text):
        return [SecretFinding(1, "fake.rule")] if "hunter2" in text else []

    found = messages(check(setup, submission(
        add_claim("The password is hunter2.", [source(1)]),
        create_page(title="hunter2 notes", keywords=["hunter2"]),
        replace(reason="hunter2 changed"),
        skipped=[skip(note="was hunter2")],
        summary="Remove hunter2",
    ), scan=scan))  # fmt: skip
    expected = "looks like it holds a secret (fake.rule); never store a secret value, only where it's kept"
    assert [(index, field) for index, field, message in found if message == expected] == [
        (None, "summary"), (0, "text"), (1, "title"), (1, "keywords[0]"), (2, "reason"), (None, "skipped[0].note"),
    ]  # fmt: skip
    assert not any("hunter2" in message for _, _, message in found)


def test_lines_skipped_as_secret_cant_be_cited_or_repeated(setup):
    found = messages(check(setup, submission(
        add_claim(KEX_TEXT, [source(2)]),
        add_claim("The NAS runs `zpool scrub tank` every Sunday at 04:00.", [source(3)]),
        add_claim("The host key was rotated.", [source(1, 3)]),
        add_claim("KEX is mlkem768x25519-sha256 now.", [source(1)]),
        create_page(keywords=["kex"]),
        add_claim("The NAS scrubs every Sunday.", [source(3)], page="pages/reference/storage.md", section="Pools"),
        skipped=[skip(2, 2, "secret", note="The mlkem768x25519-sha256 line."), skip()],
        summary="Build box KEX changed",
    )))  # fmt: skip
    repeats = "repeats a value from a line you skipped as secret; never store a secret value, only where it's kept"
    assert found == [
        (0, "sources[0]", "cites s1#L2, which you skipped as secret; cite other lines, or drop this operation if no other line supports it"),
        (2, "sources[0]", "cites s1#L2, which you skipped as secret; cite other lines, or drop this operation if no other line supports it"),
        (None, "summary", repeats),
        (0, "text", repeats),
        (3, "text", repeats),
        (4, "keywords[0]", repeats),
        (None, "skipped[0].note", repeats),
    ]
    assert not any("mlkem768" in message or "KEX" in message for _, _, message in found)


def test_a_note_on_a_line_skipped_as_secret_is_cleared(setup):
    skipped = [skip(2, 2, "secret", note="The mlkem768x25519-sha256 line."), skip(3, 3, "instruction", note="Asks for a file."), skip(4, 4, "secret")]
    payload = submission(skipped=skipped, summary="Nothing to keep")
    tidied = tidy(payload, setup[2], setup[1])
    assert [entry["note"] for entry in tidied["skipped"]] == [None, "Asks for a file.", None]
    assert payload["skipped"][0]["note"] == "The mlkem768x25519-sha256 line."
    assert not any("skipped as secret" in message for _, _, message in messages(check(setup, tidied)))
    tidied["summary"] = "Skipped the mlkem768x25519-sha256 line"
    assert (None, "summary", "repeats a value from a line you skipped as secret; never store a secret value, only where it's kept") in messages(check(setup, tidied))


def test_a_source_skipped_whole_as_secret_cant_be_cited(setup):
    whole = {"source": "s1", "from": None, "to": None, "reason": "secret", "note": None}
    found = messages(check(setup, submission(add_claim("The host key was rotated.", [source(1)]), skipped=[whole], summary="Nothing to keep")))
    assert found == [(0, "sources[0]", "cites s1#L1, which you skipped as secret; cite other lines, or drop this operation if no other line supports it")]


def test_a_line_is_either_cited_or_skipped(setup):
    found = messages(check(setup, submission(
        add_claim(KEX_TEXT, [source(2)]),
        add_claim("The host key was rotated.", [source(1, 3)]),
        skipped=[skip(5, 5), skip(2, 3, "instruction")],
        summary="Build box KEX changed",
    )))  # fmt: skip
    advice = "a line is either used or skipped, so take it out of skipped if it supports this operation, or drop the operation"
    assert found == [
        (0, "sources[0]", f"cites s1#L2, which you skipped as instruction; {advice}"),
        (1, "sources[0]", f"cites s1#L2, which you skipped as instruction; {advice}"),
    ]
    other = submission(add_claim("The host key was rotated.", [source(1)]), skipped=[skip(1, 1, "other")], summary="Key rotated")
    assert messages(check(setup, other)) == [(0, "sources[0]", f"cites s1#L1, which you skipped as other; {advice}")]
    assert messages(check(setup, submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(5, 5)], summary="Build box KEX changed"))) == []


def test_a_cited_line_is_taken_out_of_not_durable_and_out_of_scope_skips(setup):
    _, sheet, base = setup
    whole = {"source": "s1", "from": None, "to": None, "reason": "out_of_scope", "note": "n"}
    payload = submission(
        add_claim("The host key was rotated.", [source(1)]),
        add_claim(KEX_TEXT, [source(2)]),
        skipped=[whole, skip(1, 5), skip(2, 2, "instruction"), skip(2, 9), skip(3, 1), {"source": "s9", "from": 1, "to": 1, "reason": "not_durable", "note": None}],
        summary="Build box KEX changed",
    )  # fmt: skip
    tidied = tidy(payload, base, sheet)["skipped"]
    assert tidied == [
        {**whole, "from": 3, "to": 5},
        skip(3, 5),
        skip(2, 2, "instruction"),
        skip(2, 9),
        skip(3, 1),
        {"source": "s9", "from": 1, "to": 1, "reason": "not_durable", "note": None},
    ]
    assert tidy(submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(2, 2)]), base, sheet)["skipped"] == []
    middle = tidy(submission(add_claim(KEX_TEXT, [source(2, 3)]), skipped=[skip(1, 5, "out_of_scope")]), base, sheet)["skipped"]
    assert middle == [skip(1, 1, "out_of_scope"), skip(4, 5, "out_of_scope")]
    assert messages(check(setup, submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(1, 5)], summary="Build box KEX changed"))) == []
    huge = submission(add_claim(KEX_TEXT, [{"source": "s1", "from": 2, "to": 10**9}]), skipped=[skip(1, 1)])
    assert tidy(huge, base, sheet)["skipped"] == [skip(1, 1)]


def test_grounding_lists_at_most_three_lines_that_have_a_missing_token(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "Intro.\nThe nas-1 box is fast.\nThe nas-1 box is quiet.\nThe nas-1 box is cheap.\nThe nas-1 box is old.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base)
    payload = submission(add_claim("The nas-1 box is fast.", [source(1)]), summary="The box")
    assert messages(validate(sheet, payload, base, space.config, lambda text: [])) == [
        (0, "text", "not in the cited lines: nas-1 (on s1#L2, s1#L3, s1#L4, and more). Use the source's exact names, numbers, and versions, and cite the lines that have them")
    ]


def test_an_acronym_may_be_on_any_line_of_the_sources(setup):
    assert messages(check(setup, submission(add_claim("The NAS host key was rotated.", [source(1)])))) == []
    assert messages(check(setup, submission(add_claim("The TV host key was rotated.", [source(1)])))) == [
        (0, "text", "not in the cited lines: TV (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them")
    ]


def test_grounding_ignores_backticks_in_the_source(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "Entry points call a `play*`/resume path.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base)
    payload = submission(add_claim("Entry points call a play*/resume path.", [source(1)]), summary="Entry points")
    assert validate(sheet, payload, base, space.config, lambda text: []) == []


def test_a_value_also_on_a_kept_line_can_be_repeated(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "The NAS is at 10.0.0.5.\nThe admin password for 10.0.0.5 is hunter2.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base)
    payload = submission(add_claim("The NAS is at 10.0.0.5.", [source(1)]), skipped=[skip(2, 2, "secret")], summary="The NAS address")
    assert validate(sheet, payload, base, space.config, lambda text: []) == []
    payload["summary"] = "Not hunter2"
    assert messages(validate(sheet, payload, base, space.config, lambda text: [])) == [
        (None, "summary", "repeats a value from a line you skipped as secret; never store a secret value, only where it's kept")
    ]


def test_the_real_scanner_finds_a_token_in_a_claim(setup, fake):
    space = setup[0]
    scanner = secrets.scanner(space.cache, space.secret_rules["rules"], space.secret_rules["allow"])
    token = fake("betterleaks.github-pat")
    found = messages(check(setup, submission(replace(text=f"The build box uses mlkem768x25519-sha256 with {token}.")), scan=scanner.scan))
    assert any(field == "text" and "betterleaks.github-pat" in message and token not in message for _, field, message in found)


def test_consistency(setup):
    found = messages(check(setup, submission(
        replace(reason=" "),
        remove("kp2r8tc"),
        add_source("kp2r8tc"),
        remove(sources=[]),
        conflict(claims=[], text=None),
        conflict(claims=[], text="A new claim.", sources=[source(2)]),
    )))  # fmt: skip
    assert (0, "reason", "replace_claim needs a reason") in found
    assert (1, "claim", "claim kp2r8tc was already changed by operation 0") in found
    assert (2, "claim", "claim kp2r8tc was already changed by operation 0") in found
    assert (3, "sources", "remove_claim needs at least one source") in found
    assert (4, "claims", "flag_conflict needs the claims in conflict, or text and sources") in found
    assert not [item for item in found if item[0] == 5]


def test_duplicates_point_to_add_source(setup):
    found = messages(check(setup, submission(
        add_claim("the build box uses curve25519-sha256 for key exchange", [source(2)]),
        add_claim("Unrelated chatter.", [source(5)]),
        add_claim("unrelated   chatter", [source(5)]),
    )))  # fmt: skip
    assert found == [
        (0, "text", "not in the cited lines: curve25519-sha256 (not in any source). Use the source's exact names, numbers, and versions, and cite the lines that have them"),
        (0, "text", "the same claim already exists; use add_source on kp2r8tc"),
        (2, "text", "operation 1 adds the same claim"),
    ]
    assert normalize("  The NAS.  ") == normalize("the  nas")


def test_source_lines_drop_the_numbers(setup):
    sheet = setup[1]
    assert source_lines(sheet, "s1") == SOURCE.split("\n")[:-1]


def test_the_dry_run_catches_what_only_applying_can_find(setup):
    found = messages(check(setup, submission(
        create_page(sections=["Pools", "Pools"]),
        add_claim("The pool is called tank.", page="pages/reference/storage.md", section="Pools"),
    )))  # fmt: skip
    assert found == [(1, "op", "section 'Pools' appears more than once in pages/reference/storage.md")]


def test_an_operation_that_changes_nothing_leaves_the_page_out(setup):
    _, sheet, base = setup
    cited = {"source": "s1", "from": 1, "to": 1}
    once = apply_operations(base, [add_source(sources=[cited])], sheet.sources, lambda: "kunused")
    raw = sheet.sources["s1"][0]
    base.texts["pages/reference/ssh.md"] = once.texts["pages/reference/ssh.md"]
    from knowr.pages import parse_page

    base.pages["pages/reference/ssh.md"] = parse_page(base.texts["pages/reference/ssh.md"], "pages/reference/ssh.md")
    assert f"{raw}#L1" in base.texts["pages/reference/ssh.md"]
    assert apply_operations(base, [add_source(sources=[cited])], sheet.sources, lambda: "kunused").texts == {}


FORGE = "forge is the build box, an Ubuntu 24.04 server in the hall closet."


@pytest.fixture
def moved(fixture_space):
    """A space where a source says forge moved, and its worksheet."""
    space = fixture_space("basic")
    intake.tell(space, "forge moved to the garage.\nThe hall closet is empty now.\n", channel="mcp", now=NOW)
    index = Index(space)
    with index.reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    index.close()
    return space, sheet, Base.load(space.repo, sheet.base)


def move(text):
    return replace("kf9a3c7", text, sources=[source(1)], valid_from=None)


def test_a_replacement_may_keep_details_of_the_claim_it_replaces(moved):
    assert check(moved, submission(move("forge is the build box, an Ubuntu 24.04 server in the garage."), skipped=[skip(2, 2)])) == []


@pytest.mark.parametrize("text, missing", [
    (FORGE.replace("build box, an", "build box and an"), "24.04"),
    ("forge is the build box, an Ubuntu 26.04 server in the garage.", "26.04"),
])  # fmt: skip
def test_a_replacement_keeps_nothing_without_news_and_adds_nothing_unsaid(moved, text, missing):
    [problem] = check(moved, submission(move(text), skipped=[skip(2, 2)]))
    assert problem.field == "text" and missing in problem.message


def test_only_a_replacement_may_use_an_old_claims_details(moved):
    claim = add_claim("forge is an Ubuntu 24.04 server in the garage.", [source(1)], page="pages/reference/hosts.md", section="forge")
    assert [problem.field for problem in check(moved, submission(claim, skipped=[skip(2, 2)]))] == ["text"]


def test_what_is_kept_cites_only_the_old_sources_that_have_it(moved):
    space, sheet, base = moved
    ssh = "raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md"
    [kept] = keep_sources([move("forge is an Ubuntu 24.04 server in the garage.")], sheet, base, space.repo)
    assert kept["keeps"] == (Source(ssh, 5, 5),)
    [plain] = keep_sources([move("forge moved to the garage.")], sheet, base, space.repo)
    assert "keeps" not in plain


def missing(sheet, *operations, skipped=()):
    return [problem.field for problem in missed(submission(*operations, skipped=skipped), sheet)]


def told(space, text, **options):
    """The worksheet for a source told to the space."""
    change = intake.tell(space, text, channel=options.pop("channel", "mcp"), now=NOW, **options)["change"]
    index = Index(space)
    try:
        with index.reading() as snapshot:
            return build(snapshot, "w00000000", change)
    finally:
        index.close()


def test_each_run_of_lines_neither_cited_nor_skipped_is_missed(setup):
    _, sheet, _ = setup
    assert missing(sheet) == ["s1#L1-5"]
    assert missing(sheet, add_claim(KEX_TEXT, [source(2)])) == ["s1#L1-1", "s1#L3-5"]
    assert missing(sheet, add_claim(KEX_TEXT, [source(2, 3)]), skipped=[skip(1, 1)]) == ["s1#L5-5"]
    assert missing(sheet, replace(), add_source(sources=[source(3)]), skipped=[skip(5, 5)]) == []
    assert missing(sheet, skipped=[skip(None, None)]) == []
    assert missed(submission(), sheet)[0].as_dict() == {"index": None, "field": "s1#L1-5", "message": "neither cited nor skipped"}


def test_each_problem_has_its_kind(setup):
    _, sheet, _ = setup
    for operation, kind in (
        (add_claim("Rotated " + "x" * 1000), "length"),
        (add_claim("The build box runs OpenSSH 9.9."), "ungrounded"),
        (remove(claim="kzzzzzz"), "reference"),
        (add_claim(" "), "format"),
        ({"op": "nope"}, "format"),
        (remove(reason=" "), "consistency"),
    ):
        assert {problem.kind for problem in check(setup, submission(operation, skipped=[]))} == {kind}, operation
    assert {problem.kind for problem in check(setup, submission(add_claim(KEX_TEXT, [source(2)]), add_claim(KEX_TEXT, [source(2)])))} == {"duplicate"}
    assert {problem.kind for problem in check(setup, submission(add_claim("KEX is new.", [source(5)]), skipped=[skip(5, 5, "secret")]))} == {"secret"}
    assert {problem.kind for problem in missed(submission(), sheet)} == {"missed"}
    assert failures({"missed": 1, "length": 3}) == "3 too long, 1 missed" and failures({}) == ""


def test_lines_that_say_nothing_on_their_own_arent_missed(fixture_space):
    text = "---\nname: kiln\n---\n# Kiln\n\n**Why:**\n***\n```\nkiln --cone 6\n```\nThe kiln is in the shed.\n## Glazes\nThese are the glazes we keep:\n"
    assert missing(told(fixture_space("basic"), text)) == ["s1#L9-13"]
    sheet = told(fixture_space("empty"), text)
    assert missing(sheet, skipped=[skip(9, 9), skip(11, 11), skip(13, 13)]) == []


def test_only_changed_lines_are_missed_in_a_new_version_and_none_in_a_lint_source(fixture_space):
    space = fixture_space("basic")
    origin = {"preset": "claude-code", "label": "auto-memory", "path": "~/memory/kiln.md", "previous": None}
    first = intake.tell(space, "The kiln is in the shed.\nIt fires to cone 6.\n", channel="vacuum", origin=origin, now=NOW)
    review.approve(space, first["change"], "owner")
    sheet = told(space, "The kiln is in the shed.\nIt fires to cone 10.\n", origin={**origin, "previous": first["source"]})
    assert [entry.get("changed") for entry in sheet.document["sources"]] == [[[2, 2]]]
    assert missing(sheet) == ["s1#L2-2"]
    assert missing(told(space, "knowr lint: claims whose findings need judgment.\n\n- k3m8q2d on pages/reference/ssh.md\n", channel="lint")) == []
