"""Worksheets: a pending proposal's inputs, numbered, with the pages and claims chosen as context."""

import json
from datetime import datetime

import jsonschema
import pytest

from knowr import files, intake
from knowr.ask import tokens
from knowr.index import Index
from knowr.proposals import PENDING_PREFIX, open_proposals
from knowr.worksheets import Worksheet, WorksheetError, Worksheets, _parts, build, halve

NOW = datetime.fromisoformat("2026-12-12T09:30:00-08:00")
CORRECTION = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n"
ATLAS_RAW = "raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md"
ATLAS_PATH = "~/.claude/projects/-Users-sam-Code-atlas/memory/atlas-deploy.md"


@pytest.fixture
def basic(fixture_space):
    space = fixture_space("basic")
    return space, Index(space)


def worksheet(index, proposal=None, worksheet_id="w00000000") -> Worksheet | None:
    with index.reading() as snapshot:
        return build(snapshot, worksheet_id, proposal)


def hold(space, proposal):
    """Marks a proposal held, as a digest commit with a policy decision does."""
    head = space.repo.resolve(PENDING_PREFIX + proposal)
    tree = space.repo.run("rev-parse", f"{head}^{{tree}}").strip()
    commit = space.repo.run("commit-tree", tree, "-p", head, input="digest\n\nKnowr-Policy: held (test)\n").strip()
    space.repo.run("update-ref", PENDING_PREFIX + proposal, commit)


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
    assert document["instructions"] == "interpret/0.3"
    assert document["today"] == "2026-12-12"
    assert document["inputs"] == [
        {
            "ref": "i1",
            "raw": receipt["input"],
            "origin": "tell via mcp (claude-code 2.1.345)",
            "note": None,
            "text": "1: Rotated the build box host key today.\n2: KEX is now mlkem768x25519-sha256.\n",
        }
    ]
    assert document["pages"][0] == {"path": "pages/ssh.md", "kind": "knowledge", "title": "SSH", "sections": ["Keys", "Key exchange"]}
    claims = {claim["id"]: claim for claim in document["claims"]}
    assert claims["kp2r8tc"] == {
        "id": "kp2r8tc",
        "page": "pages/ssh.md",
        "section": "Key exchange",
        "text": "The build box uses curve25519-sha256 for key exchange.",
        "strength": "agent",
        "from": None,
        "until": None,
        "recorded": "2026-11-02",
    }
    assert document["truncated"] is False
    assert {claim["page"] for claim in document["claims"]} <= {page["path"] for page in document["pages"]}
    assert (sheet.proposal, sheet.space, sheet.inputs) == (receipt["proposal"], "basic", {"i1": (receipt["input"], 2)})
    assert sheet.base == space.repo.resolve("refs/heads/main")
    assert sheet.head == space.repo.resolve(PENDING_PREFIX + receipt["proposal"])
    assert json.loads(json.dumps(document)) == document


def test_the_oldest_pending_proposal_comes_first_and_held_ones_wait_for_review(basic):
    space, index = basic
    first = intake.tell(space, "The NAS pool is called tank.\n", channel="cli", now=NOW)["proposal"]
    second = intake.tell(space, "The router is an XT8.\n", channel="cli", now=NOW.replace(hour=11))["proposal"]
    assert worksheet(index).proposal == first
    assert worksheet(index, second).proposal == second
    hold(space, first)
    assert worksheet(index).proposal == second
    with pytest.raises(WorksheetError, match=f"proposal {first} is held"):
        worksheet(index, first)
    with pytest.raises(WorksheetError, match="has no open proposal p00000000"):
        worksheet(index, "p00000000")
    hold(space, second)
    assert worksheet(index) is None


def test_nothing_pending_gives_no_worksheet(basic):
    assert worksheet(basic[1]) is None


def test_inputs_are_numbered_as_ask_numbers_them(basic):
    space, index = basic
    intake.tell(space, "First line.\r\n\r\nThird line, after a blank one.", channel="cli", now=NOW)
    sheet = worksheet(index)
    assert sheet.document["inputs"][0]["text"] == "1: First line.\n2: \n3: Third line, after a blank one.\n"
    assert list(sheet.inputs.values())[0][1] == 3
    with index.reading() as snapshot:
        lines = snapshot.con.execute("SELECT line_from, text FROM doc WHERE kind = 'input' ORDER BY line_from").fetchall()
    assert lines == [(1, "First line."), (3, "Third line, after a blank one.")]


def test_today_is_the_day_the_inputs_arrived(basic):
    space, index = basic
    intake.tell(space, "The NAS pool is called tank.\n", channel="cli", note="from a chat", now=datetime.fromisoformat("2026-11-30T23:30:00-08:00"))
    document = worksheet(index).document
    assert document["today"] == "2026-11-30"
    assert document["inputs"][0]["note"] == "from a chat"
    assert document["inputs"][0]["origin"] == "tell via cli"


def test_a_vacuum_batch_lists_each_input_with_its_origin(basic):
    space, index = basic
    items = [
        intake.Item("Second memory.\n", "text/markdown", None, {"tool": "claude-code", "source": "auto-memory", "path": "~/.claude/projects/p/memory/b.md", "project": "p", "previous": None}),
        intake.Item("First memory.\nWith two lines.\n", "text/markdown", None, {"tool": "claude-code", "source": "user-instructions", "path": "~/.claude/CLAUDE.md", "previous": None}),
        intake.Item("No longer at its source.\n", "text/plain", None, {"tool": "claude-code", "source": "auto-memory", "path": "~/.claude/projects/p/memory/c.md", "deleted": True, "previous": None}),
    ]
    result = intake.tell_batch(space, items, channel="vacuum", budget=6000, client="knowr-vacuum 0", now=NOW)
    assert len(result["proposals"]) == 1, result["results"]
    sheet = worksheet(index)
    inputs = sheet.document["inputs"]
    assert [entry["ref"] for entry in inputs] == ["i1", "i2", "i3"]
    assert [entry["raw"] for entry in inputs] == sorted(entry["raw"] for entry in inputs)
    origins = {entry["text"].split("\n")[0]: entry["origin"] for entry in inputs}
    assert origins == {
        "1: Second memory.": "vacuum (knowr-vacuum 0): claude-code auto-memory ~/.claude/projects/p/memory/b.md, project p",
        "1: First memory.": "vacuum (knowr-vacuum 0): claude-code user-instructions ~/.claude/CLAUDE.md",
        "1: No longer at its source.": "vacuum (knowr-vacuum 0): claude-code auto-memory ~/.claude/projects/p/memory/c.md, deleted at its source",
    }
    assert sorted(lines for _, lines in sheet.inputs.values()) == [1, 1, 2]
    assert {sheet.inputs[entry["ref"]][0] for entry in inputs} == {entry["raw"] for entry in inputs}


def test_a_page_the_input_names_comes_first_with_all_its_claims(basic):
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
    origin = {"tool": "claude-code", "source": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    intake.tell(space, "atlas now deploys with the build box KEX mlkem768x25519-sha256.\n", channel="vacuum", origin=origin, now=NOW)
    claims = [claim["id"] for claim in worksheet(index).document["claims"]]
    assert claims[:2] == ["kj4b8sw", "kh7n3pz"]
    assert "kp2r8tc" in claims[2:]


def test_an_earlier_version_is_followed_back_through_several_changes(basic):
    space, index = basic
    origin = {"tool": "claude-code", "source": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    middle = intake.tell(space, "A middle version that says nothing searchable.\n", channel="vacuum", origin=origin, now=NOW)
    hold(space, middle["proposal"])
    origin = {**origin, "previous": middle["input"]}
    intake.tell(space, "Zzz.\n", channel="vacuum", origin=origin, now=NOW.replace(hour=11))
    assert [claim["id"] for claim in worksheet(index).document["claims"]] == ["kj4b8sw", "kh7n3pz"]


ATLAS_V2 = (
    "---\nname: atlas-deploy\ndescription: How atlas is deployed and when deploys are allowed\nmetadata:\n  type: project\n---\n\n"
    "atlas deploys with `just deploy`, which builds the image and restarts the timer on forge.\n"
    "Deploys happen only on weekdays before 15:00.\n\nRollbacks use `just rollback`.\n"
)


def test_a_new_version_of_a_digested_file_marks_what_changed(basic):
    space, index = basic
    origin = {"tool": "claude-code", "source": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    intake.tell(space, ATLAS_V2, channel="vacuum", origin=origin, now=NOW)
    document = worksheet(index).document
    [entry] = document["inputs"]
    assert (entry["earlier"], entry["changed"]) == (ATLAS_RAW, [[9, 9], [11, 11]])
    assert entry["removed"] == "9: Deploys happen only on weekdays before 16:00.\n"
    assert "8: atlas deploys with `just deploy`" in entry["text"]
    jsonschema.validate(document, files.schema("worksheet"))


def test_changes_are_against_the_newest_version_on_main(basic):
    space, index = basic
    origin = {"tool": "claude-code", "source": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW}
    middle = intake.tell(space, ATLAS_V2.replace("15:00", "14:00"), channel="vacuum", origin=origin, now=NOW)
    hold(space, middle["proposal"])
    origin = {**origin, "previous": middle["input"]}
    intake.tell(space, ATLAS_V2, channel="vacuum", origin=origin, now=NOW.replace(hour=11))
    [entry] = worksheet(index).document["inputs"]
    assert (entry["earlier"], entry["changed"]) == (ATLAS_RAW, [[9, 9], [11, 11]])


def test_a_new_file_or_a_deletion_has_no_changes(basic):
    space, index = basic
    deleted = {"tool": "claude-code", "source": "auto-memory", "path": ATLAS_PATH, "previous": ATLAS_RAW, "deleted": True}
    intake.tell(space, "No longer at its source.\n", channel="vacuum", origin=deleted, now=NOW)
    [entry] = worksheet(index).document["inputs"]
    assert not {"earlier", "changed", "removed"} & set(entry)
    intake.tell(space, CORRECTION, channel="mcp", now=NOW.replace(hour=11))
    documents = [worksheet(index, item.id).document for item in open_proposals(space.repo)]
    assert all(not {"earlier", "changed", "removed"} & set(entry) for document in documents for entry in document["inputs"])


def test_search_ranks_claims_before_pages_that_only_match_by_title_or_heading(basic):
    space, index = basic
    intake.tell(space, "Notes on the release process and writing.\n", channel="cli", now=NOW)
    document = worksheet(index).document
    titles = {page["path"]: page["title"] for page in document["pages"]}
    assert "pages/process/release.md" in titles and "pages/policy/writing.md" in titles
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
    assert cut["inputs"] == whole["inputs"]
    used = sum(len(json.dumps(entry, ensure_ascii=False)) for entry in cut["pages"] + cut["claims"])
    assert 0 < used <= 500 * 4
    assert cut["claims"] == whole["claims"][: len(cut["claims"])]
    assert {claim["page"] for claim in cut["claims"]} <= {page["path"] for page in cut["pages"]}


def test_a_large_input_is_split_into_parts_at_headings(basic):
    space, index = basic
    configure(space, "worksheet_budget: 6000", "worksheet_budget: 500")
    sections = [f"## Section {n}\n" + "".join(f"Fact {n}.{m} is about the build box and its keys.\n" for m in range(12)) for n in range(6)]
    intake.tell(space, "# Notes\n" + "\n".join(sections), channel="cli", now=NOW)
    document = worksheet(index).document
    jsonschema.validate(document, files.schema("worksheet"))
    lines = document["inputs"][0]["text"].split("\n")[:-1]
    parts = document["parts"]
    assert len(parts) == 2
    numbers = [[number for span in part for number in range(span["from"], span["to"] + 1)] for part in parts]
    assert [number for part in numbers for number in part] == list(range(1, len(lines) + 1))
    sizes = [sum(tokens(lines[number - 1] + "\n") for number in part) for part in numbers]
    assert all(size <= 500 for size in sizes) and all(size >= 250 for size in sizes[:-1])
    assert all(lines[part[0] - 1].startswith(f"{part[0]}: ## Section") for part in numbers[1:])
    intake.tell(space, CORRECTION, channel="cli", now=NOW.replace(hour=11))
    assert "parts" not in worksheet(index, open_proposals(space.repo)[-1].id).document


def test_parts_keep_inputs_whole_where_they_can_and_a_huge_line_alone():
    line = "x" * 396
    work = [("i1", number, line) for number in range(1, 4)] + [("i2", number, line) for number in range(1, 4)]
    assert _parts(work, 600) == []
    assert _parts(work, 500) == [[{"input": "i1", "from": 1, "to": 3}], [{"input": "i2", "from": 1, "to": 3}]]
    huge = [("i1", 1, "short"), ("i1", 2, "y" * 3000), ("i1", 3, "short")]
    assert _parts(huge, 500) == [[{"input": "i1", "from": number, "to": number}] for number in (1, 2, 3)]
    changed = [("i1", number, line) for number in (1, 2, 5, 6, 9)]
    assert _parts(changed, 300) == [
        [{"input": "i1", "from": 1, "to": 2}, {"input": "i1", "from": 5, "to": 5}],
        [{"input": "i1", "from": 6, "to": 6}, {"input": "i1", "from": 9, "to": 9}],
    ]


def test_halving_cuts_at_the_best_place_in_the_middle_third():
    line = "x" * 396
    work = [("i1", number, line) for number in range(1, 7)]
    assert halve(work) == [[{"input": "i1", "from": 1, "to": 3}], [{"input": "i1", "from": 4, "to": 6}]]
    work[2] = ("i1", 3, "## Heading")
    assert halve(work) == [[{"input": "i1", "from": 1, "to": 2}], [{"input": "i1", "from": 3, "to": 6}]]
    mixed = [("i1", 1, line), ("i1", 2, line), ("i2", 1, line), ("i2", 2, line), ("i2", 3, line)]
    assert halve(mixed) == [[{"input": "i1", "from": 1, "to": 2}], [{"input": "i2", "from": 1, "to": 3}]]
    assert halve([("i1", 1, "y" * 3000), ("i1", 2, "short")]) == [[{"input": "i1", "from": 1, "to": 1}], [{"input": "i1", "from": 2, "to": 2}]]
    assert halve([("i1", 1, line)]) == []


def test_nothing_to_add_is_not_truncated(basic):
    space, index = basic
    intake.tell(space, "Qqqq zzzz.\n", channel="cli", now=NOW)
    document = worksheet(index).document
    assert (document["pages"], document["claims"], document["truncated"]) == ([], [], False)


def test_a_retracted_or_superseded_claim_is_not_context(basic):
    space, index = basic
    ssh = space.root / "pages" / "ssh.md"
    text = ssh.read_text()
    ssh.write_text(text.replace("- The build box uses curve25519-sha256 for key exchange.[^kp2r8tc]\n", "").replace(
        "[^kp2r8tc]: raw/2026/11/2026-11-02-ssh-notes-fd667309.md#L3\n", ""))
    space.repo.run("commit", "--quiet", "--all", "--message", "remove a claim")
    intake.tell(space, CORRECTION + "See pages/ssh.md.\n", channel="mcp", now=NOW)
    sheet = worksheet(index)
    claims = [claim["id"] for claim in sheet.document["claims"]]
    assert claims[:2] == ["k3m8q2d", "k5h2w8e"]
    assert "kp2r8tc" not in claims
    assert sheet.base == space.repo.resolve("refs/heads/main")


def test_worksheet_ids_are_unique_and_old_ones_are_forgotten():
    store = Worksheets(kept=2)
    ids = {store.new_id() for _ in range(50)}
    assert len(ids) == 50 and all(len(value) == 9 and value[0] == "w" for value in ids)
    sheets = [Worksheet(f"w0000000{n}", "me", "p00000000", "base", "head", {}, {}) for n in range(3)]
    for sheet in sheets:
        store.add(sheet)
    assert store.get("w00000000") is None
    assert store.get("w00000001") is sheets[1] and store.get("w00000002") is sheets[2]
