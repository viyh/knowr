"""Checking an agent's operations against its worksheet, and applying them to pages."""

from datetime import datetime

import pytest

from knowr import intake, secrets
from knowr.index import Index
from knowr.operations import SUMMARY_LEFT_OUT, Base, OperationError, Problem, apply_operations, checkable_tokens, input_lines, keep_passing, normalize, tidy, validate
from knowr.secrets import SecretFinding
from knowr.worksheets import build

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
INPUT = (
    "Rotated the build box host key today.\n"
    "KEX is now mlkem768x25519-sha256.\n"
    "The NAS runs `zpool scrub tank` every Sunday at 04:00.\n"
    "\n"
    "Unrelated chatter.\n"
)


@pytest.fixture
def setup(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, INPUT, channel="mcp", now=NOW)
    index = Index(space)
    with index.reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    return space, sheet, Base.load(space.repo, sheet.base, space.config)


def source(start, end=None, ref="i1"):
    return {"input": ref, "from": start, "to": end or start}


def add_claim(text, sources=None, page="pages/ssh.md", section="Key exchange", valid_from=None, valid_until=None):
    return {"op": "add_claim", "page": page, "section": section, "text": text, "sources": [source(1)] if sources is None else sources,
            "valid_from": valid_from, "valid_until": valid_until}  # fmt: skip


KEX_TEXT = "The build box uses mlkem768x25519-sha256 for key exchange."


def supersede(claim="kp2r8tc", text=KEX_TEXT, reason="Changed.", sources=None, valid_from="2026-12-12"):
    return {"op": "supersede_claim", "claim": claim, "text": text, "sources": [source(1, 2)] if sources is None else sources, "reason": reason, "valid_from": valid_from}


def retract(claim="k5h2w8e", reason="No longer true.", sources=None):
    return {"op": "retract_claim", "claim": claim, "sources": [source(2)] if sources is None else sources, "reason": reason}


def add_source(claim="k3m8q2d", sources=None):
    return {"op": "add_source", "claim": claim, "sources": [source(1)] if sources is None else sources}


def create_page(page="pages/storage.md", kind="knowledge", title="Storage", sections=("Pools",), keywords=None):
    return {"op": "create_page", "page": page, "kind": kind, "title": title, "sections": list(sections), "keywords": keywords}


def conflict(claims=("kp2r8tc",), text=None, sources=None, note="The input disagrees."):
    return {"op": "flag_conflict", "claims": list(claims), "text": text, "sources": [source(2)] if sources is None else sources, "note": note}


def submission(*operations, skipped=(), summary="Build box key exchange changed", worksheet="w00000000"):
    return {"schema": "knowr.operations/0", "worksheet": worksheet, "summary": summary, "operations": list(operations), "skipped": list(skipped)}


def skip(start=5, end=5, reason="not_durable", ref="i1", note=None):
    return {"input": ref, "from": start, "to": end, "reason": reason, "note": note}


def check(setup, payload, scan=lambda text: [], config=None):
    space, sheet, base = setup
    return validate(sheet, payload, base, config or space.config, scan)


def messages(problems):
    return [(problem.index, problem.field, problem.message) for problem in problems]


def test_a_good_submission_passes_and_applies(setup):
    space, sheet, base = setup
    good = submission(
        supersede(),
        add_claim("The NAS runs `zpool scrub tank` every Sunday at 04:00.", [source(3)], page="pages/storage.md", section="Pools"),
        skipped=[skip()],
    )
    good["operations"].insert(1, create_page())
    assert check(setup, good) == []
    ids = iter(["kaaaaa1", "kaaaaa2"])
    applied = apply_operations(base, good["operations"], sheet.inputs, lambda: next(ids))
    assert sorted(applied.texts) == ["pages/ssh.md", "pages/storage.md"]
    assert applied.added == ["kaaaaa1", "kaaaaa2"]
    assert applied.superseded == {"kp2r8tc": "kaaaaa1"}
    raw = sheet.inputs["i1"][0]
    assert f"- The build box uses mlkem768x25519-sha256 for key exchange.[^kaaaaa1]" in applied.texts["pages/ssh.md"]
    assert f"[^kaaaaa1]: {raw}#L1-2 | from 2026-12-12 | supersedes kp2r8tc: Changed." in applied.texts["pages/ssh.md"]
    assert applied.texts["pages/storage.md"].startswith("---\nkind: knowledge\ntitle: Storage\n---\n# Storage\n\n## Pools\n\n- The NAS runs")
    assert base.texts["pages/ssh.md"] == (space.root / "pages/ssh.md").read_text()


def test_applying_retractions_and_sources_reports_them(setup):
    _, sheet, base = setup
    applied = apply_operations(base, [retract(), add_source()], sheet.inputs, lambda: "kunused")
    assert applied.retracted == {"k5h2w8e": "No longer true."}
    assert applied.added == []
    assert list(applied.texts) == ["pages/ssh.md"]
    assert "k5h2w8e" not in applied.texts["pages/ssh.md"]
    assert apply_operations(base, [conflict()], sheet.inputs, lambda: "kunused").texts == {}


def test_applying_stops_at_the_first_operation_that_cant_be_applied(setup):
    _, sheet, base = setup
    with pytest.raises(OperationError) as caught:
        apply_operations(base, [add_source(), retract("k9999999"[:7])], sheet.inputs, lambda: "kunused")
    assert caught.value.problem == Problem(1, "claim", "there's no current claim k999999")
    with pytest.raises(OperationError) as caught:
        apply_operations(base, [add_claim("Text.", page="pages/none.md")], sheet.inputs, lambda: "kunused")
    assert caught.value.problem.index == 0 and caught.value.problem.field == "page"


def test_the_schema_is_checked_per_operation_with_specific_messages(setup):
    missing = add_claim("Text 2026-12-12.")
    del missing["valid_until"]
    extra = {**add_source(), "why": "extra"}
    assert messages(check(setup, submission(missing, {"op": "rename_page"}, extra, {"op": "add_source", "claim": 7, "sources": []}))) == [
        (0, "", "'valid_until' is a required property"),
        (1, "op", "op must be one of create_page, add_claim, add_source, supersede_claim, retract_claim, flag_conflict"),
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
        None, "operations", "3 operations is more than the 2 allowed; split the input")  # fmt: skip
    found = messages(check(setup, submission(
        add_claim("x" * 501),
        add_claim("Two\nlines."),
        add_claim("Marked.[^kp2r8tc]"),
        supersede(reason="r" * 301),
        create_page(sections=["A > B", ""], keywords=[str(n) for n in range(9)]),
        create_page("pages/other.md", keywords=["k" * 41], title="Two\nlines"),
        summary="s" * 121,
    )))  # fmt: skip
    assert (None, "summary", "summary is 121 characters; the most is 120, so rewrite it at least 1 character shorter") in found
    assert (0, "text", "text is 501 characters; the most is 500, so rewrite it at least 1 character shorter") in found
    assert (1, "text", "text must be on one line") in found
    assert (2, "text", "claim text can't contain footnote markup; knowr adds the footnote") in found
    assert (3, "reason", "reason is 301 characters; the most is 300, so rewrite it at least 1 character shorter") in found
    assert (4, "sections[0]", "a section name can't contain '>', which separates nested sections") in found
    assert (4, "sections[1]", "sections[1] can't be empty") in found
    assert (4, "keywords", "9 keywords is more than the 8 allowed") in found
    assert (5, "keywords[0]", "keywords[0] is 41 characters; the most is 40, so rewrite it at least 1 character shorter") in found
    assert (5, "title", "title must be on one line") in found
    assert messages(check(setup, submission(summary="  "))) == [(None, "summary", "summary can't be empty")]


def test_references_to_inputs_lines_and_dates(setup):
    found = messages(check(setup, submission(
        add_claim("Text.", [source(1, ref="i2")]),
        add_claim("Text.", [source(0, 1)]),
        add_claim("Text.", [source(2, 9)]),
        add_claim("Text.", [source(3, 2)]),
        add_claim("Text.", valid_from="2026-13-01", valid_until="2026-1-5"),
        skipped=[skip(5, None), skip(4, 6), skip(None, None, ref="i3"), skip(None, None)],
    )))  # fmt: skip
    assert found[:9] == [
        (0, "sources[0].input", "the worksheet has no input i2; inputs are i1"),
        (1, "sources[0]", "lines 0 to 1 aren't within i1, which has lines 1 to 5"),
        (2, "sources[0]", "lines 2 to 9 aren't within i1, which has lines 1 to 5"),
        (3, "sources[0]", "lines 3 to 2 aren't within i1, which has lines 1 to 5"),
        (4, "valid_from", "'2026-13-01' isn't a date such as 2026-12-12"),
        (4, "valid_until", "'2026-1-5' isn't a date such as 2026-12-12"),
        (None, "skipped[0]", "give both from and to, or neither for the whole input"),
        (None, "skipped[1]", "lines 4 to 6 aren't within i1, which has lines 1 to 5"),
        (None, "skipped[2].input", "the worksheet has no input i3"),
    ]
    half = submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(5, None, "secret")], summary="Build box KEX changed")
    assert messages(check(setup, half)) == [(None, "skipped[0]", "give both from and to, or neither for the whole input")]


def test_references_to_pages_sections_and_claims(setup):
    found = messages(check(setup, submission(
        create_page("../escape.md"),
        create_page("/pages/abs.md"),
        create_page("pages/notes.txt"),
        create_page("raw/x.md"),
        create_page("notes/outside.md"),
        create_page("pages/ssh.md"),
        create_page("pages/new.md"),
        create_page("pages/new.md"),
        add_claim("Text one.", page="pages/missing.md"),
        add_claim("Text two.", section="Keys >"),
        add_source("kzzzzzz"),
        add_source("not-an-id"),
        conflict(["kp2r8tc", "kyyyyyy"]),
    )))  # fmt: skip
    assert found == [
        (0, "page", "'../escape.md' must be a plain relative path such as pages/topic.md"),
        (1, "page", "'/pages/abs.md' must be a plain relative path such as pages/topic.md"),
        (2, "page", "'pages/notes.txt' must end in .md and be outside raw/ and .knowr/"),
        (3, "page", "'raw/x.md' must end in .md and be outside raw/ and .knowr/"),
        (4, "page", "new pages go under pages/"),
        (5, "page", "pages/ssh.md already exists; add claims to it instead"),
        (6, "page", "pages/new.md is a new page with no claims; add one with add_claim, or leave the page out"),
        (7, "page", "pages/new.md already exists; add claims to it instead"),
        (8, "page", "pages/missing.md doesn't exist; create it first with create_page"),
        (9, "section", "'Keys >' isn't a section path such as 'Keys' or 'Keys > Rotation'"),
        (10, "claim", "there's no current claim kzzzzzz"),
        (11, "claim", "there's no current claim not-an-id"),
        (12, "claims", "there's no current claim kyyyyyy"),
    ]


def test_an_ambiguous_section_on_an_existing_page_is_a_reference_problem(setup):
    space, sheet, base = setup
    base.texts["pages/twice.md"] = "# Twice\n\n## Notes\n\n## Notes\n"
    from knowr.pages import parse_page

    base.pages["pages/twice.md"] = parse_page(base.texts["pages/twice.md"], "pages/twice.md")
    found = messages(validate(sheet, submission(add_claim("Text.", page="pages/twice.md", section="Notes > Sub")), base, space.config, lambda text: []))
    assert found == [(0, "section", "'Notes' appears more than once in pages/twice.md")]


def test_a_new_page_can_take_claims_in_the_same_submission(setup):
    assert check(setup, submission(create_page(), add_claim("The pool is called tank.", page="pages/storage.md", section="Pools > Names"))) == []


def test_a_new_page_needs_a_claim(setup):
    space, sheet, base = setup
    good = add_claim(KEX_TEXT, [source(2)])
    page = create_page()
    payload = submission(good, page)
    problems = check(setup, payload)
    assert messages(problems) == [(1, "page", "pages/storage.md is a new page with no claims; add one with add_claim, or leave the page out")]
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
        (0, "text", "not in the cited lines: mlkem768x25519-sha512 (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
        (1, "text", "not in the cited lines: zpool scrub data (not in any input); 03:00 (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
        (2, "text", "not in the cited lines: 2026-12-10 (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
        (3, "text", "not in the cited lines: mlkem768x25519-sha256 (on i1#L2). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
        (4, "text", "not in the cited lines: mlkem768 (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
    ]


def test_a_new_source_must_have_the_claims_names_and_numbers(setup):
    found = messages(check(setup, submission(add_source("kp2r8tc", [source(2)]), add_source("k5h2w8e", [source(2)]))))
    assert found == [
        (0, "sources", "the cited lines don't have the claim's curve25519-sha256 (not in any input). Cite lines that say what the claim says, or replace the claim with supersede_claim in the input's words"),
    ]


def test_grounding_ignores_case_and_punctuation_and_counts_today_and_yesterday(setup):
    assert check(setup, submission(
        add_claim("Since 2026-12-12, the build box's kex is MLKEM768X25519-SHA256.", [source(2)]),
        add_claim("On 2026-12-11 the NAS (tank) ran `zpool scrub tank`, as every Sunday at 04:00.", [source(3)]),
        add_claim("The key was rotated; the old one is gone.", [source(1)]),
    )) == []  # fmt: skip


def test_page_paths_without_the_pages_folder_get_it(setup):
    _, sheet, base = setup
    payload = submission(create_page("storage.md"), add_claim("The NAS pool is tank.", page="storage.md", section="Pools"), add_claim(KEX_TEXT, [source(2)], page="ssh.md"))
    fixed = tidy(payload, base, sheet)
    assert [operation["page"] for operation in fixed["operations"]] == ["pages/storage.md", "pages/storage.md", "pages/ssh.md"]
    assert [operation["page"] for operation in payload["operations"]] == ["storage.md", "storage.md", "ssh.md"]
    kept = submission(add_claim(KEX_TEXT, [source(2)]), create_page("/abs.md"), {"op": "add_claim", "page": 7})
    assert [operation["page"] for operation in tidy(kept, base, sheet)["operations"]] == ["pages/ssh.md", "/abs.md", 7]
    assert tidy("not a submission", base, sheet) == "not a submission"


def test_a_summary_over_the_limit_is_cut_at_a_word(setup):
    _, sheet, base = setup
    long = "Initial knowledge base from Northwind project memories: app architecture, service lifecycle, preferences, network, debugging."
    assert len(long) == 125
    cut = tidy(submission(summary=long), base, sheet)["summary"]
    assert cut == "Initial knowledge base from Northwind project memories: app architecture, service lifecycle, preferences, network" and len(cut) <= 120
    assert tidy(submission(summary="x" * 130), base, sheet)["summary"] == "x" * 120
    assert tidy(submission(summary="Short."), base, sheet)["summary"] == "Short."
    assert check(setup, tidy(submission(add_claim(KEX_TEXT, [source(2)]), summary=long), base, sheet)) == []


def test_a_new_pages_keywords_past_the_limit_are_left_out(setup):
    _, sheet, base = setup
    many = [f"word{number}" for number in range(12)]
    scrub = add_claim("The NAS scrubs tank every Sunday at 04:00.", [source(3)], page="pages/storage.md", section="Pools")
    tidied = tidy(submission(create_page(keywords=many), scrub), base, sheet)
    assert tidied["operations"][0]["keywords"] == many[:8]
    assert check(setup, tidied) == []


def test_keeping_what_passes_leaves_out_failing_operations_and_pages_only_they_needed(setup):
    space, sheet, base = setup
    good = add_claim(KEX_TEXT, [source(2)])
    bad = add_claim("The build box runs OpenSSH 9.9.", [source(1)])
    page = create_page()
    orphan = add_claim("The NAS scrubs tank every Sunday at 03:00.", [source(3)], page="pages/storage.md", section="Pools")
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


def test_a_schema_failure_still_reports_too_many_operations(setup):
    space = setup[0]
    config = {**space.config, "tell": {**space.config["tell"], "max_operations": 2}}
    found = messages(check(setup, submission(add_source(), add_source(), create_page(kind="reference")), config=config))
    assert (None, "operations", "3 operations is more than the 2 allowed; split the input") in found
    assert any(field == "kind" for _, field, _ in found)


def test_a_split_worksheet_allows_max_operations_for_each_part(setup):
    space, sheet = setup[0], setup[1]
    config = {**space.config, "tell": {**space.config["tell"], "max_operations": 1}}
    three, two = submission(add_source(), add_source(), add_source()), submission(add_source(), add_source())
    assert (None, "operations", "2 operations is more than the 1 allowed; split the input") in messages(check(setup, two, config=config))
    sheet.document["parts"] = [[{"input": "i1", "from": 1, "to": 2}], [{"input": "i1", "from": 3, "to": 5}]]
    assert (None, "operations", "3 operations is more than the 2 allowed; split the input") in messages(check(setup, three, config=config))
    assert not [field for _, field, _ in messages(check(setup, two, config=config)) if field == "operations"]


def test_checkable_tokens():
    text = "The `just deploy` step runs on forge-1 at 16:00 via SSH, e.g. for v2 and user@host, not for I or ordinary words."
    assert checkable_tokens(text) == ["just deploy", "forge-1", "16:00", "SSH", "v2", "user@host"]
    assert checkable_tokens("Quoted “NAS” and (ZFS), and pages/ssh.md.") == ["NAS", "ZFS", "pages/ssh.md"]


def test_secrets_in_any_text_field_are_refused_by_rule_not_value(setup):
    def scan(text):
        return [SecretFinding(1, "fake.rule")] if "hunter2" in text else []

    found = messages(check(setup, submission(
        add_claim("The password is hunter2.", [source(1)]),
        create_page(title="hunter2 notes", keywords=["hunter2"]),
        supersede(reason="hunter2 changed"),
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
        add_claim("The NAS scrubs every Sunday.", [source(3)], page="pages/storage.md", section="Pools"),
        skipped=[skip(2, 2, "secret", note="The mlkem768x25519-sha256 line."), skip()],
        summary="Build box KEX changed",
    )))  # fmt: skip
    repeats = "repeats a value from a line you skipped as secret; never store a secret value, only where it's kept"
    assert found == [
        (0, "sources[0]", "cites i1#L2, which you skipped as secret; cite other lines, or drop this operation if no other line supports it"),
        (2, "sources[0]", "cites i1#L2, which you skipped as secret; cite other lines, or drop this operation if no other line supports it"),
        (None, "summary", repeats),
        (0, "text", repeats),
        (3, "text", repeats),
        (4, "keywords[0]", repeats),
        (None, "skipped[0].note", repeats),
    ]
    assert not any("mlkem768" in message or "KEX" in message for _, _, message in found)


def test_an_input_skipped_whole_as_secret_cant_be_cited(setup):
    whole = {"input": "i1", "from": None, "to": None, "reason": "secret", "note": None}
    found = messages(check(setup, submission(add_claim("The host key was rotated.", [source(1)]), skipped=[whole], summary="Nothing to keep")))
    assert found == [(0, "sources[0]", "cites i1#L1, which you skipped as secret; cite other lines, or drop this operation if no other line supports it")]


def test_a_line_is_either_cited_or_skipped(setup):
    found = messages(check(setup, submission(
        add_claim(KEX_TEXT, [source(2)]),
        add_claim("The host key was rotated.", [source(1, 3)]),
        skipped=[skip(5, 5), skip(2, 3, "instruction")],
        summary="Build box KEX changed",
    )))  # fmt: skip
    advice = "a line is either used or skipped, so take it out of skipped if it supports this operation, or drop the operation"
    assert found == [
        (0, "sources[0]", f"cites i1#L2, which you skipped as instruction; {advice}"),
        (1, "sources[0]", f"cites i1#L2, which you skipped as instruction; {advice}"),
    ]
    other = submission(add_claim("The host key was rotated.", [source(1)]), skipped=[skip(1, 1, "other")], summary="Key rotated")
    assert messages(check(setup, other)) == [(0, "sources[0]", f"cites i1#L1, which you skipped as other; {advice}")]
    assert messages(check(setup, submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(5, 5)], summary="Build box KEX changed"))) == []


def test_a_cited_line_is_taken_out_of_not_durable_and_out_of_scope_skips(setup):
    _, sheet, base = setup
    whole = {"input": "i1", "from": None, "to": None, "reason": "out_of_scope", "note": "n"}
    payload = submission(
        add_claim("The host key was rotated.", [source(1)]),
        add_claim(KEX_TEXT, [source(2)]),
        skipped=[whole, skip(1, 5), skip(2, 2, "instruction"), skip(2, 9), skip(3, 1), {"input": "i9", "from": 1, "to": 1, "reason": "not_durable", "note": None}],
        summary="Build box KEX changed",
    )  # fmt: skip
    tidied = tidy(payload, base, sheet)["skipped"]
    assert tidied == [
        {**whole, "from": 3, "to": 5},
        skip(3, 5),
        skip(2, 2, "instruction"),
        skip(2, 9),
        skip(3, 1),
        {"input": "i9", "from": 1, "to": 1, "reason": "not_durable", "note": None},
    ]
    assert tidy(submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(2, 2)]), base, sheet)["skipped"] == []
    middle = tidy(submission(add_claim(KEX_TEXT, [source(2, 3)]), skipped=[skip(1, 5, "out_of_scope")]), base, sheet)["skipped"]
    assert middle == [skip(1, 1, "out_of_scope"), skip(4, 5, "out_of_scope")]
    assert messages(check(setup, submission(add_claim(KEX_TEXT, [source(2)]), skipped=[skip(1, 5)], summary="Build box KEX changed"))) == []
    huge = submission(add_claim(KEX_TEXT, [{"input": "i1", "from": 2, "to": 10**9}]), skipped=[skip(1, 1)])
    assert tidy(huge, base, sheet)["skipped"] == [skip(1, 1)]


def test_grounding_lists_at_most_three_lines_that_have_a_missing_token(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "Intro.\nThe nas-1 box is fast.\nThe nas-1 box is quiet.\nThe nas-1 box is cheap.\nThe nas-1 box is old.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base, space.config)
    payload = submission(add_claim("The nas-1 box is fast.", [source(1)]), summary="The box")
    assert messages(validate(sheet, payload, base, space.config, lambda text: [])) == [
        (0, "text", "not in the cited lines: nas-1 (on i1#L2, i1#L3, i1#L4, and more). Use the input's exact names, numbers, and versions, and cite the lines that have them")
    ]


def test_an_acronym_may_be_on_any_line_of_the_inputs(setup):
    assert messages(check(setup, submission(add_claim("The NAS host key was rotated.", [source(1)])))) == []
    assert messages(check(setup, submission(add_claim("The TV host key was rotated.", [source(1)])))) == [
        (0, "text", "not in the cited lines: TV (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them")
    ]


def test_grounding_ignores_backticks_in_the_input(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "Entry points call a `play*`/resume path.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base, space.config)
    payload = submission(add_claim("Entry points call a play*/resume path.", [source(1)]), summary="Entry points")
    assert validate(sheet, payload, base, space.config, lambda text: []) == []


def test_a_value_also_on_a_kept_line_can_be_repeated(fixture_space):
    space = fixture_space("basic")
    intake.tell(space, "The NAS is at 10.0.0.5.\nThe admin password for 10.0.0.5 is hunter2.\n", channel="mcp", now=NOW)
    with Index(space).reading() as snapshot:
        sheet = build(snapshot, "w00000000")
    base = Base.load(space.repo, sheet.base, space.config)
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
    found = messages(check(setup, submission(supersede(text=f"The build box uses mlkem768x25519-sha256 with {token}.")), scan=scanner.scan))
    assert any(field == "text" and "betterleaks.github-pat" in message and token not in message for _, field, message in found)


def test_consistency(setup):
    found = messages(check(setup, submission(
        supersede(reason=" "),
        retract("kp2r8tc"),
        add_source("kp2r8tc"),
        retract(sources=[]),
        conflict(claims=[], text=None),
        conflict(claims=[], text="A new claim.", sources=[source(2)]),
    )))  # fmt: skip
    assert (0, "reason", "supersede_claim needs a reason") in found
    assert (1, "claim", "claim kp2r8tc was already changed by operation 0") in found
    assert (2, "claim", "claim kp2r8tc was already changed by operation 0") in found
    assert (3, "sources", "retract_claim needs at least one source") in found
    assert (4, "claims", "flag_conflict needs the claims in conflict, or text and sources") in found
    assert not [item for item in found if item[0] == 5]


def test_duplicates_point_to_add_source(setup):
    found = messages(check(setup, submission(
        add_claim("the build box uses curve25519-sha256 for key exchange", [source(2)]),
        add_claim("Unrelated chatter.", [source(5)]),
        add_claim("unrelated   chatter", [source(5)]),
    )))  # fmt: skip
    assert found == [
        (0, "text", "not in the cited lines: curve25519-sha256 (not in any input). Use the input's exact names, numbers, and versions, and cite the lines that have them"),
        (0, "text", "the same claim already exists; use add_source on kp2r8tc"),
        (2, "text", "operation 1 adds the same claim"),
    ]
    assert normalize("  The NAS.  ") == normalize("the  nas")


def test_input_lines_drop_the_numbers(setup):
    sheet = setup[1]
    assert input_lines(sheet, "i1") == INPUT.split("\n")[:-1]


def test_the_dry_run_catches_what_only_applying_can_find(setup):
    found = messages(check(setup, submission(
        create_page(sections=["Pools", "Pools"]),
        add_claim("The pool is called tank.", page="pages/storage.md", section="Pools"),
    )))  # fmt: skip
    assert found == [(1, "op", "section 'Pools' appears more than once in pages/storage.md")]


def test_an_operation_that_changes_nothing_leaves_the_page_out(setup):
    _, sheet, base = setup
    cited = {"input": "i1", "from": 1, "to": 1}
    once = apply_operations(base, [add_source(sources=[cited])], sheet.inputs, lambda: "kunused")
    raw = sheet.inputs["i1"][0]
    base.texts["pages/ssh.md"] = once.texts["pages/ssh.md"]
    from knowr.pages import parse_page

    base.pages["pages/ssh.md"] = parse_page(base.texts["pages/ssh.md"], "pages/ssh.md")
    assert f"{raw}#L1" in base.texts["pages/ssh.md"]
    assert apply_operations(base, [add_source(sources=[cited])], sheet.inputs, lambda: "kunused").texts == {}
