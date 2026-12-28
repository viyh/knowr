"""Worksheets: a queued change's sources, numbered, with the pages and claims chosen as context."""

import json
from datetime import datetime

import jsonschema
import pytest

from knowr import changes, files, intake, limits
from knowr.ask import tokens
from knowr.index import Index
from knowr.instance import Space
from knowr.changes import QUEUED_PREFIX, open_changes
from knowr.worksheets import Worksheet, WorksheetError, Worksheets, _parts, build, halve, passages
from tests.test_operations import skip_rest

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
CORRECTION = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n"
ATLAS_RAW = "raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md"
ATLAS_PATH = "~/.claude/projects/-Users-alice-Code-atlas/memory/atlas-deploy.md"


@pytest.fixture
def basic(fixture_space):
    space = fixture_space("basic")
    return space, Index(space)


def worksheet(index, change=None, worksheet_id="w00000000") -> Worksheet | None:
    with index.reading() as snapshot:
        return build(snapshot, worksheet_id, change)


def hold(space, change):
    """Marks a change waiting, as a distilled commit with a decision does."""
    head = space.repo.resolve(QUEUED_PREFIX + change)
    tree = space.repo.run("rev-parse", f"{head}^{{tree}}").strip()
    commit = space.repo.run("commit-tree", tree, "-p", head, input="distill\n\nKnowr-Approvals: waiting (test)\n").strip()
    space.repo.run("update-ref", QUEUED_PREFIX + change, commit)


def configure(space, old, new):
    path = space.root / ".knowr" / "config.yaml"
    path.write_text(path.read_text().replace(old, new))
    space.repo.run("commit", "--quiet", "--all", "--message", "config")


def test_the_correction_example_matches_the_spec(basic):
    space, index = basic
    receipt = intake.tell(space, CORRECTION, channel="mcp", client="claude-code 2.1.345", now=NOW)
    sheet = worksheet(index)
    document = sheet.document
    assert document["schema"] == "knowr.worksheet/0"
    assert document["worksheet"] == "w00000000"
    assert document["space"] == "basic: Personal knowledge: home systems, projects, and how I work."
    assert document["prompt"] == "distill/0.11"
    assert document["today"] == "2026-12-12"
    assert document["sources"] == [
        {
            "ref": "s1",
            "raw": receipt["source"],
            "origin": "tell via mcp (claude-code 2.1.345)",
            "note": None,
            "text": "1: Rotated the build box host key today.\n2: KEX is now mlkem768x25519-sha256.\n",
        }
    ]
    assert document["pages"][0] == {"path": "pages/reference/ssh.md", "kind": "reference", "title": "SSH", "sections": ["Keys", "Key exchange"]}
    claims = {claim["id"]: claim for claim in document["claims"]}
    assert claims["kp2r8tc"] == {
        "id": "kp2r8tc",
        "page": "pages/reference/ssh.md",
        "section": "Key exchange",
        "text": "The build box uses curve25519-sha256 for key exchange.",
        "strength": "agent",
        "from": None,
        "until": None,
        "recorded": "2026-11-02",
    }
    assert document["truncated"] is False
    assert {claim["page"] for claim in document["claims"]} <= {page["path"] for page in document["pages"]}
    assert (sheet.change, sheet.space, sheet.sources) == (receipt["change"], space.id, {"s1": (receipt["source"], 2)})
    assert sheet.base == space.repo.resolve("refs/heads/main")
    assert sheet.head == space.repo.resolve(QUEUED_PREFIX + receipt["change"])
    assert json.loads(json.dumps(document)) == document


def test_the_oldest_queued_change_comes_first_and_waiting_ones_wait_for_review(basic):
    space, index = basic
    first = intake.tell(space, "The NAS pool is called tank.\n", channel="cli", now=NOW)["change"]
    second = intake.tell(space, "The ferry leaves from pier 4.\n", channel="cli", now=NOW.replace(hour=11))["change"]
    assert worksheet(index).change == first
    assert worksheet(index, second).change == second
    hold(space, first)
    assert worksheet(index).change == second
    with pytest.raises(WorksheetError, match=f"change {first} is waiting"):
        worksheet(index, first)
    with pytest.raises(WorksheetError, match="has no open change c00000000"):
        worksheet(index, "c00000000")
    hold(space, second)
    assert worksheet(index) is None


def test_nothing_queued_gives_no_worksheet(basic):
    assert worksheet(basic[1]) is None


def test_sources_are_numbered_as_ask_numbers_them(basic):
    space, index = basic
    intake.tell(space, "First line.\r\n\r\nThird line, after a blank one.", channel="cli", now=NOW)
    sheet = worksheet(index)
    assert sheet.document["sources"][0]["text"] == "1: First line.\n2: \n3: Third line, after a blank one.\n"
    assert list(sheet.sources.values())[0][1] == 3
    with index.reading() as snapshot:
        lines = snapshot.con.execute("SELECT line_from, text FROM doc WHERE kind = 'source' ORDER BY line_from").fetchall()
    assert lines == [(1, "First line."), (3, "Third line, after a blank one.")]


def test_today_is_the_day_the_sources_arrived(basic):
    space, index = basic
    intake.tell(space, "The NAS pool is called tank.\n", channel="cli", note="from a chat", now=datetime.fromisoformat("2026-11-30T23:30:00-08:00"))
    document = worksheet(index).document
    assert document["today"] == "2026-11-30"
    assert document["sources"][0]["note"] == "from a chat"
    assert document["sources"][0]["origin"] == "tell via cli"


def test_a_vacuum_batch_lists_each_source_with_its_origin(basic):
    space, index = basic
    items = [
        intake.Item("Second memory.\n", "text/markdown", None, {"preset": "claude-code", "label": "auto-memory", "path": "~/.claude/projects/p/memory/b.md", "project": "p", "previous": None}),
        intake.Item("First memory.\nWith two lines.\n", "text/markdown", None, {"preset": "claude-code", "label": "user-instructions", "path": "~/.claude/CLAUDE.md", "previous": None}),
        intake.Item("No longer at its source.\n", "text/plain", None, {"preset": "claude-code", "label": "auto-memory", "path": "~/.claude/projects/p/memory/c.md", "deleted": True, "previous": None}),
    ]
    result = intake.tell_batch(space, items, channel="vacuum", budget=6000, client="knowr-vacuum 0", now=NOW)
    files, deletions = result["changes"]
    assert [entry["receipt"]["change"] for entry in result["results"]] == [files, files, deletions]
    sheet = worksheet(index)
    assert sheet.change == files
    sources = sheet.document["sources"]
    assert [entry["ref"] for entry in sources] == ["s1", "s2"]
    assert [entry["raw"] for entry in sources] == sorted(entry["raw"] for entry in sources)
    origins = {entry["text"].split("\n")[0]: entry["origin"] for entry in sources}
    assert origins == {
        "1: Second memory.": "vacuum (knowr-vacuum 0): claude-code auto-memory ~/.claude/projects/p/memory/b.md, project p",
        "1: First memory.": "vacuum (knowr-vacuum 0): claude-code user-instructions ~/.claude/CLAUDE.md",
    }
    assert sorted(lines for _, lines in sheet.sources.values()) == [1, 2]
    assert {sheet.sources[entry["ref"]][0] for entry in sources} == {entry["raw"] for entry in sources}


def test_an_origin_says_where_an_instruction_file_holds():
    project = "~/Code/orchard"
    cases = {
        f"{project}/AGENTS.md": "",
        f"{project}/CLAUDE.local.md": "",
        f"{project}/.claude/CLAUDE.md": "",
        f"{project}/.agents/rules/imports.md": "",
        f"{project}/packages/api/GEMINI.md": "in packages/api",
        f"{project}/AGENTS.override.md": "for Codex",
        f"{project}/web/AGENTS.override.md": "for Codex and in web",
    }
    assert {path: limits.limit(path, project) for path in cases} == cases
    assert limits.limit("~/.codex/AGENTS.override.md", None) == "for Codex" and limits.limit("~/.claude/CLAUDE.md", None) == limits.limit(None, None) == ""


def test_only_a_file_that_holds_in_one_place_gets_a_note_on_it(basic):
    space, index = basic
    origin = {"preset": "projects", "label": "project-instructions", "project": "~/Code/orchard", "previous": None}
    items = [intake.Item(f"Rule {name}.\n", "text/markdown", None, {**origin, "path": f"~/Code/orchard/{name}"}) for name in ("AGENTS.md", "web/CLAUDE.md")]
    intake.tell_batch(space, items, channel="vacuum", budget=6000, client="test", now=NOW)
    notes = {entry["text"]: entry["note"] for entry in worksheet(index).document["sources"]}
    assert notes["1: Rule AGENTS.md.\n"] is None
    assert notes["1: Rule web/CLAUDE.md.\n"].startswith('Every line holds only in web. Name that in each new claim ("In web, ...").')


def test_a_page_the_source_names_comes_first_with_all_its_claims(basic):
    space, index = basic
    intake.tell(space, "Something about pages/status/backups.md and the build box KEX mlkem768x25519-sha256.\n", channel="cli", now=NOW)
    document = worksheet(index).document
    assert document["pages"][0]["path"] == "pages/status/backups.md"
    with index.reading() as snapshot:
        backups = [row[0] for row in snapshot.con.execute("SELECT claim_id FROM doc WHERE kind = 'claim' AND page = 'pages/status/backups.md' ORDER BY line_from").fetchall()]
    assert backups
    assert [claim["id"] for claim in document["claims"][: len(backups)]] == backups
    assert "kp2r8tc" in [claim["id"] for claim in document["claims"][len(backups) :]]


def test_claims_citing_an_earlier_version_of_the_same_file_come_before_search_results(basic):
    space, index = basic
    origin = {"preset": "claude-code", "label": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    intake.tell(space, "atlas now deploys with the build box KEX mlkem768x25519-sha256.\n", channel="vacuum", origin=origin, now=NOW)
    claims = [claim["id"] for claim in worksheet(index).document["claims"]]
    assert set(claims[:2]) == {"kj4b8sw", "kh7n3pz"}
    assert "kp2r8tc" in claims[2:]


def test_an_earlier_version_is_followed_back_through_several_changes(basic):
    space, index = basic
    origin = {"preset": "claude-code", "label": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    middle = intake.tell(space, "A middle version that says nothing searchable.\n", channel="vacuum", origin=origin, now=NOW)
    hold(space, middle["change"])
    origin = {**origin, "previous": middle["source"]}
    intake.tell(space, "Zzz.\n", channel="vacuum", origin=origin, now=NOW.replace(hour=11))
    assert {claim["id"] for claim in worksheet(index).document["claims"][:2]} == {"kj4b8sw", "kh7n3pz"}


ATLAS_V2 = (
    "---\nname: atlas-deploy\ndescription: How atlas is deployed and when deploys are allowed\nmetadata:\n  type: project\n---\n\n"
    "atlas deploys with `just deploy`, which builds the image and restarts the timer on forge.\n"
    "Deploys happen only on weekdays before 15:00.\n\nRollbacks use `just rollback`.\n"
)


def test_a_new_version_of_a_distilled_file_marks_what_changed(basic):
    space, index = basic
    origin = {"preset": "claude-code", "label": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    intake.tell(space, ATLAS_V2, channel="vacuum", origin=origin, now=NOW)
    document = worksheet(index).document
    [entry] = document["sources"]
    assert (entry["earlier"], entry["changed"]) == (ATLAS_RAW, [[9, 9], [11, 11]])
    assert entry["removed"] == "9: Deploys happen only on weekdays before 16:00.\n"
    assert "8: atlas deploys with `just deploy`" in entry["text"]
    jsonschema.validate(document, files.schema("worksheet"))


def test_changes_are_against_the_newest_version_on_main(basic):
    space, index = basic
    origin = {"preset": "claude-code", "label": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    middle = intake.tell(space, ATLAS_V2.replace("15:00", "14:00"), channel="vacuum", origin=origin, now=NOW)
    hold(space, middle["change"])
    origin = {**origin, "previous": middle["source"]}
    intake.tell(space, ATLAS_V2, channel="vacuum", origin=origin, now=NOW.replace(hour=11))
    [entry] = worksheet(index).document["sources"]
    assert (entry["earlier"], entry["changed"]) == (ATLAS_RAW, [[9, 9], [11, 11]])


def test_a_new_file_has_no_changes_and_a_deletion_gets_no_worksheet(basic):
    space, index = basic
    deleted = {"preset": "claude-code", "label": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW, "deleted": True}
    record = intake.tell(space, "No longer at its source.\n", channel="vacuum", origin=deleted, now=NOW)
    assert worksheet(index) is None
    with pytest.raises(WorksheetError, match="only records deleted files"):
        worksheet(index, record["change"])
    told = intake.tell(space, CORRECTION, channel="mcp", now=NOW.replace(hour=11))
    [entry] = worksheet(index).document["sources"]
    assert entry["raw"] == told["source"] and not {"earlier", "changed", "removed"} & set(entry)


def test_search_ranks_claims_before_pages_that_only_match_by_title_or_heading(basic):
    space, index = basic
    intake.tell(space, "Notes on the release process and writing.\n", channel="cli", now=NOW)
    document = worksheet(index).document
    titles = {page["path"]: page["title"] for page in document["pages"]}
    assert "pages/procedure/release.md" in titles and "pages/policy/writing.md" in titles
    claim_pages = [claim["page"] for claim in document["claims"]]
    assert all(page in titles for page in claim_pages)


def test_context_stops_at_the_budget_and_says_it_was_cut(basic):
    space, index = basic
    every_page = " ".join(str(path.relative_to(space.root)) for path in sorted((space.root / "pages").rglob("*.md")))
    text = f"These pages: {every_page}.\n"
    intake.tell(space, text, channel="cli", now=NOW)
    whole = worksheet(index).document
    assert whole["truncated"] is False
    assert len(whole["claims"]) == 22

    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    cut = worksheet(index).document
    assert cut["truncated"] is True
    assert cut["sources"] == whole["sources"]
    used = sum(len(json.dumps(entry, ensure_ascii=False)) for entry in cut["pages"] + cut["claims"])
    assert 0 < used <= 500 * 4
    assert cut["claims"] == whole["claims"][: len(cut["claims"])]
    assert {claim["page"] for claim in cut["claims"]} <= {page["path"] for page in cut["pages"]}


def test_a_large_source_is_split_into_parts_at_headings(basic):
    space, index = basic
    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    sections = [f"## Section {n}\n" + "".join(f"Fact {n}.{m} is about the build box and its keys.\n" for m in range(12)) for n in range(6)]
    intake.tell(space, "# Notes\n" + "\n".join(sections), channel="cli", now=NOW)
    document = worksheet(index).document
    jsonschema.validate(document, files.schema("worksheet"))
    lines = document["sources"][0]["text"].split("\n")[:-1]
    parts = document["parts"]
    assert len(parts) == 2
    numbers = [[number for span in part for number in range(span["from"], span["to"] + 1)] for part in parts]
    assert [number for part in numbers for number in part] == list(range(1, len(lines) + 1))
    sizes = [sum(tokens(lines[number - 1] + "\n") for number in part) for part in numbers]
    assert all(size <= 500 for size in sizes) and all(size >= 250 for size in sizes[:-1])
    assert all(lines[part[0] - 1].startswith(f"{part[0]}: ## Section") for part in numbers[1:])
    intake.tell(space, CORRECTION, channel="cli", now=NOW.replace(hour=11))
    assert "parts" not in worksheet(index, open_changes(space.repo)[-1].id).document


def test_parts_keep_sources_whole_where_they_can_and_a_huge_line_alone():
    line = "x" * 396
    work = [("s1", number, line) for number in range(1, 4)] + [("s2", number, line) for number in range(1, 4)]
    assert _parts(work, 600) == []
    assert _parts(work, 500) == [[{"source": "s1", "from": 1, "to": 3}], [{"source": "s2", "from": 1, "to": 3}]]
    huge = [("s1", 1, "short"), ("s1", 2, "y" * 3000), ("s1", 3, "short")]
    assert _parts(huge, 500) == [[{"source": "s1", "from": number, "to": number}] for number in (1, 2, 3)]
    changed = [("s1", number, line) for number in (1, 2, 5, 6, 9)]
    assert _parts(changed, 300) == [
        [{"source": "s1", "from": 1, "to": 2}, {"source": "s1", "from": 5, "to": 5}],
        [{"source": "s1", "from": 6, "to": 6}, {"source": "s1", "from": 9, "to": 9}],
    ]


def test_halving_cuts_at_the_best_place_in_the_middle_third():
    line = "x" * 396
    work = [("s1", number, line) for number in range(1, 7)]
    assert halve(work) == [[{"source": "s1", "from": 1, "to": 3}], [{"source": "s1", "from": 4, "to": 6}]]
    work[2] = ("s1", 3, "## Heading")
    assert halve(work) == [[{"source": "s1", "from": 1, "to": 2}], [{"source": "s1", "from": 3, "to": 6}]]
    mixed = [("s1", 1, line), ("s1", 2, line), ("s2", 1, line), ("s2", 2, line), ("s2", 3, line)]
    assert halve(mixed) == [[{"source": "s1", "from": 1, "to": 2}], [{"source": "s2", "from": 1, "to": 3}]]
    assert halve([("s1", 1, "y" * 3000), ("s1", 2, "short")]) == [[{"source": "s1", "from": 1, "to": 1}], [{"source": "s1", "from": 2, "to": 2}]]
    assert halve([("s1", 1, line)]) == []


def test_nothing_to_add_is_not_truncated(basic):
    space, index = basic
    intake.tell(space, "Qqqq zzzz.\n", channel="cli", now=NOW)
    document = worksheet(index).document
    assert (document["pages"], document["claims"], document["truncated"]) == ([], [], False)


def test_a_removed_or_replaced_claim_is_not_context(basic):
    space, index = basic
    ssh = space.root / "pages" / "reference" / "ssh.md"
    text = ssh.read_text()
    ssh.write_text(text.replace("- The build box uses curve25519-sha256 for key exchange.[^kp2r8tc]\n", "").replace(
        "[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md#L3\n", ""))
    space.repo.run("commit", "--quiet", "--all", "--message", "remove a claim")
    intake.tell(space, CORRECTION + "See pages/reference/ssh.md.\n", channel="mcp", now=NOW)
    sheet = worksheet(index)
    claims = [claim["id"] for claim in sheet.document["claims"]]
    assert claims[:2] == ["k3m8q2d", "k5h2w8e"]
    assert "kp2r8tc" not in claims
    assert sheet.base == space.repo.resolve("refs/heads/main")


def test_worksheet_ids_are_unique_and_old_ones_are_forgotten():
    store = Worksheets(kept=2)
    ids = {store.new_id() for _ in range(50)}
    assert len(ids) == 50 and all(len(value) == 9 and value[0] == "w" for value in ids)
    sheets = [Worksheet(f"w0000000{n}", "me", "c00000000", "base", "head", {}, {}) for n in range(3)]
    for sheet in sheets:
        store.add(sheet)
    assert store.get("w00000000") is None
    assert store.get("w00000001") is sheets[1] and store.get("w00000002") is sheets[2]


MEMORY_PATH = "~/.claude/projects/-Users-alice-Code-widgets/memory/widgets.md"
MEMORY_RAW = "raw/2026/11/2026-11-27-widgets-0a1b2c3d.md"
FACTS = 24


def _memory(last: str) -> str:
    return "".join(f"Widget {n} runs on host h{n} with setting s{n}.\n" for n in range(1, FACTS + 1)) + last + "\n"


def spread_memory(space) -> None:
    """A memory of FACTS + 1 lines whose claims spread over several pages, with the last line's claim on a page that
    sorts last, committed to main as a person would."""
    root = space.root
    (root / MEMORY_RAW).write_text(_memory("The deploy image is knowr:0."))
    envelope = {
        "schema": "knowr.envelope/0",
        "sha256": "0a1b2c3d" + "0" * 56,
        "media_type": "text/markdown",
        "received_at": "2026-11-27T10:00:00-08:00",
        "channel": "vacuum",
        "client": "fixture",
        "token": None,
        "trust": "imported",
        "note": None,
        "origin": {"preset": "claude-code", "label": "auto-memory", "path": MEMORY_PATH, "project": "-Users-alice-Code-widgets", "previous": None},
    }
    (root / changes.envelope_path(MEMORY_RAW)).write_text(json.dumps(envelope, indent=2) + "\n")
    for group in range(4):
        numbers = range(group * 6 + 1, group * 6 + 7)
        claims = "".join(f"- Widget {n} runs on host h{n} with setting s{n}.[^k0000{n:02d}]\n" for n in numbers)
        notes = "".join(f"[^k0000{n:02d}]: {MEMORY_RAW}#L{n}\n" for n in numbers)
        (root / "pages" / "reference" / f"a-widgets-{group}.md").write_text(f"---\ntitle: Widgets {group}\n---\n# Widgets {group}\n\n## Hosts\n\n{claims}\n{notes}")
    (root / "pages" / "procedure" / "z-setup.md").write_text(
        f"---\ntitle: Setup\n---\n# Setup\n\n## Image\n\n- The deploy image is knowr:0.[^kz00001]\n\n[^kz00001]: {MEMORY_RAW}#L{FACTS + 1}\n"
    )
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "widgets")


def test_claims_whose_cited_lines_changed_come_first_wherever_their_page_sorts(basic):
    space, index = basic
    spread_memory(space)
    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    origin = {"preset": "claude-code", "label": "auto-memory", "path": MEMORY_PATH, "previous": MEMORY_RAW}
    intake.tell(space, _memory("The deploy image is viyh/knowr."), channel="vacuum", origin=origin, now=NOW)
    sheet = worksheet(index)
    claims = [claim["id"] for claim in sheet.document["claims"]]
    assert claims[0] == "kz00001"
    assert sheet.document["truncated"] is True
    assert sheet.left_out == FACTS + 1 - len([claim for claim in claims if claim.startswith("k0000") or claim == "kz00001"])
    assert sheet.left_out > 0


def test_claims_whose_lines_were_already_gone_come_after_those_the_source_changes(basic):
    space, index = basic
    spread_memory(space)
    configure(space, "vacuum_action: review", "vacuum_action: rules")
    origin = {"preset": "claude-code", "label": "auto-memory", "path": MEMORY_PATH, "previous": MEMORY_RAW}
    middle = _memory("The deploy image is viyh/knowr.").replace("Widget 3 runs on host h3", "Widget 3 moved to host h9")
    record = intake.tell(space, middle, channel="vacuum", origin=origin, now=NOW)
    sheet = worksheet(index)
    from knowr import distill, waiting

    sheets = Worksheets()
    sheets.add(sheet)
    empty = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "nothing", "operations": [], "skipped": []}
    assert distill.submit(space, index, sheets, sheet.id, skip_rest(sheet, empty))["status"] == "applied"
    origin = {**origin, "previous": record["source"]}
    intake.tell(space, middle.replace("Widget 7 runs on host h7", "Widget 7 moved to host h8"), channel="vacuum", origin=origin, now=NOW.replace(hour=11))
    claims = [claim["id"] for claim in worksheet(index).document["claims"]]
    assert claims[0] == "k000007"
    assert set(claims[1:3]) == {"k000003", "kz00001"}


def test_other_claims_on_earlier_versions_are_ranked_by_what_changed(basic):
    space, index = basic
    spread_memory(space)
    origin = {"preset": "claude-code", "label": "auto-memory", "path": MEMORY_PATH, "previous": MEMORY_RAW}
    added = _memory("The deploy image is knowr:0.").replace("Widget 6 runs", "Widget 5 on host h5 now has setting s5 and 64 GB.\nWidget 6 runs")
    intake.tell(space, added, channel="vacuum", origin=origin, now=NOW)
    claims = [claim["id"] for claim in worksheet(index).document["claims"]]
    assert claims[0] == "k000005"


def test_a_worksheet_that_left_claims_out_says_so_and_can_wait(basic):
    from knowr import distill, review, waiting

    space, index = basic
    spread_memory(space)
    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    configure(space, "vacuum_action: review", "vacuum_action: rules")
    origin = {"preset": "claude-code", "label": "auto-memory", "path": MEMORY_PATH, "previous": MEMORY_RAW}
    sheets = Worksheets()

    def with_wait(value):
        nonlocal space
        approvals_file = space.root / ".knowr" / "approvals.yaml"
        approvals_file.write_text(approvals_file.read_text().split("\nwait:")[0] + f"\nwait:\n  truncated: {value}\n")
        space.repo.run("commit", "--quiet", "--all", "--message", f"hold truncated: {value}")
        space = Space(space.name, space.root, space.cache)

    def distill_nothing(text, hour):
        change = intake.tell(space, text, channel="vacuum", origin=origin, now=NOW.replace(hour=hour))
        sheet = distill.worksheet(index, sheets, change["change"])
        empty = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "nothing", "operations": [], "skipped": []}
        return change, sheet, distill.submit(space, index, sheets, sheet.id, skip_rest(sheet, empty))

    first, sheet, result = distill_nothing(_memory("The deploy image is viyh/knowr."), 10)
    reason = f"the worksheet's budget left out {sheet.left_out} claims tied to its sources"
    assert sheet.left_out > 0
    assert (result["status"], result["approvals"]) == ("applied", f"applied ({reason}; changes no pages)")

    with_wait("true")
    origin["previous"] = first["source"]
    second, sheet, result = distill_nothing(_memory("The deploy image is viyh/knowr:1."), 11)
    assert result["status"] == "waiting" and result["approvals"].startswith("waiting (the worksheet's budget left out ")

    with_wait("false")
    [done] = waiting.recheck(space)
    assert (done["change"], done["status"]) == (second["change"], "applied")
    assert review.summary(space.repo) == []


def test_a_lint_source_names_claims_not_pages(basic):
    space, index = basic
    spread_memory(space)
    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    listed = "".join(f"- k0000{n:02d} on pages/reference/a-widgets-{group}.md: Widget {n} runs on host h{n} with setting s{n}.\n" for group, n in ((0, 1), (1, 7), (2, 13), (3, 19)))
    intake.tell(space, "knowr lint: claims whose findings need judgment.\n\n" + listed, channel="lint", now=NOW)
    sheet = worksheet(index)
    claims = [claim["id"] for claim in sheet.document["claims"]]
    assert claims[:4] == ["k000001", "k000007", "k000013", "k000019"]
    assert sheet.left_out == 0


def test_the_other_pages_are_listed_by_title(basic):
    space, index = basic
    intake.tell(space, "Something new about kp2r8tc.\n", channel="mcp", now=NOW)
    document = worksheet(index).document
    shown = {page["path"] for page in document["pages"]}
    assert document["other_pages"] and not shown & {entry.partition(": ")[0] for entry in document["other_pages"]}
    with index.reading() as snapshot:
        assert len(shown) + len(document["other_pages"]) == snapshot.con.execute("SELECT count(*) FROM page").fetchone()[0]


def test_the_lines_compared_by_meaning_carry_their_heading():
    text = "1: # Boats\n2: \n3: Tern is at pier 9.\n4: ---\n5: ## Crew\n6: Sam steers.\n"
    source = {"note": None, "text": text}
    assert passages({"sources": [source]}) == ["Boats: Tern is at pier 9.", "Crew: Sam steers."]
    assert passages({"sources": [{**source, "changed": [[6, 6]]}]}) == ["Crew: Sam steers."]
