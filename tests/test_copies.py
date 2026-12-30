"""Copies of a space: what's in one, and an index filled from it."""

import json
from datetime import datetime, UTC

import duckdb
import pytest

from knowr import copies, intake
from knowr.ask import AskError, answer, ask
from knowr.copies import CopyError, CopyIndex, contents, opened, packed
from knowr.devices import Device
from knowr.index import Index, IndexBuildError
from tests.test_index import commit

NOW = datetime(2026, 12, 12, 9, 30, tzinfo=UTC)
SENT = {
    "~/.claude/CLAUDE.md": ("claude-code", "user-instructions", None, "- Fire the kiln to cone 6.\n- Zanzibar is only in the source.\n"),
    "~/hidden-folder/kiln-app/AGENTS.md": ("projects", "agent-instructions", "~/hidden-folder/kiln-app", "- Glazes are in SQLite.\n"),
    "~/.claude/projects/-Users-sam-hidden-folder-kiln-app/memory/a.md": ("claude-code", "memory", "-Users-sam-hidden-folder-kiln-app", "- The app has nine screens.\n"),
}
HERE = "d_aaaaaaaaaaaa"
DEVICE = Device(HERE, "u_aaaaaaaaaaaa", "2026-12-01T09:00:00-08:00", "desk")
"""The device that keeps the space."""
OPS = "ops\n\nKnowr-Decision: auto\nKnowr-Trust: imported"
SECRETS = ("Zanzibar", "hidden-folder", "Users", ".claude/", "AGENTS.md", "raw/", "cone 5", "worn out", "Marmalade", "Quagga", "Wombat", "loose words", "#L")
"""What only sources, paths, notes, past versions, archived claims, queued sources, and uncited text have."""


@pytest.fixture
def filled(space):
    """A space with sources from files, a claim that replaced another, an archived one, a queued source, and text that isn't a claim."""
    paths = {}
    for number, (path, (preset, label, project, text)) in enumerate(SENT.items(), start=1):
        name = paths[path] = f"raw/2026/12/file{number}-00000000.md"
        origin = {"preset": preset, "label": label, "path": path, "device": "d_bbbbbbbbbbbb" if number == 3 else None, "project": project}
        envelope = {"schema": "knowr.envelope/0", "received_at": "2026-12-01T10:00:00+00:00", "channel": "vacuum", "trust": "imported", "note": "Marmalade", "user_id": "u_aaaaaaaaaaaa",
                    "sets_rules": number < 3, "origin": {key: value for key, value in origin.items() if value}}  # fmt: skip
        commit(space, {name: text, name.replace(".md", ".json"): json.dumps(envelope)}, message=OPS)
    first, second, third = paths.values()
    page = "---\ntitle: Kiln\nkeywords: [pottery]\n---\n# Kiln\n\nSome loose words.\n\n## Rules\n\n{claim}\n\n## App\n\n### Data\n\n- Glazes are in SQLite.[^k222222]\n- Quagga stripes.[^k444444]\n\n### Screens\n\n- It has nine screens.[^k333333]\n\n{note}\n[^k222222]: {second}#L1 | from 2026-12-02\n[^k333333]: {third}#L1 | disputes k222222\n[^k444444]: {second}#L1 | archived 2026-12-03\n"
    fill = lambda claim, note: page.format(claim=claim, note=note, second=second, third=third)
    commit(space, {"pages/reference/kiln.md": fill("- Fire it to cone 5.[^k111111]", f"[^k111111]: {first}#L1")}, message=OPS, day="2026-12-02")
    commit(space, {"pages/reference/kiln.md": fill("- Fire the kiln to cone 6.[^k555555]", f"[^k555555]: {first}#L1 | replaces k111111: worn out")}, message=OPS, day="2026-12-03")
    intake.tell(space, "Wombat burrows wait to be read.", channel="api", now=NOW)
    return space


def copied(space, name=lambda sender: "Sam"):
    with Index(space).reading() as snapshot:
        return packed(contents(snapshot, "shared", name, DEVICE))


def filled_from(space, path, when=NOW):
    body, etag = copied(space)
    index = CopyIndex(path / f"{space.id}.duckdb", space.id)
    index.fill(opened(body, space.id), etag, when)
    return index


def test_a_copy_has_only_current_claims_and_where_they_came_from(filled):
    body, etag = copied(filled)
    text = body.decode()
    assert not [secret for secret in SECRETS if secret in text]
    copy = json.loads(text)
    assert copy["pages"] == [{"path": "pages/reference/kiln.md", "title": "Kiln", "keywords": ["pottery"], "changed": "2026-12-03T12:00:00", "sections": [
        {"path": ["Rules"], "claims": [{"id": "k555555", "text": "Fire the kiln to cone 6.", "strength": "imported", "recorded": "2026-12-03T12:00:00", "sources": [0]}]},
        {"path": ["App", "Data"], "claims": [{"id": "k222222", "text": "Glazes are in SQLite.", "strength": "imported", "recorded": "2026-12-02T12:00:00", "sources": [1], "from": "2026-12-02"}]},
        {"path": ["App", "Screens"], "claims": [{"id": "k333333", "text": "It has nine screens.", "strength": "imported", "recorded": "2026-12-02T12:00:00", "sources": [2], "disputes": ["k222222"]}]},
    ]}]  # fmt: skip
    common = {"author": "Sam", "trust": "imported", "received": "2026-12-01T10:00:00+00:00"}
    assert copy["sources"] == [
        {"device": HERE, "sets_rules": True, "preset": "claude-code", "label": "user-instructions", **common},
        {"device": HERE, "sets_rules": True, "preset": "projects", "label": "agent-instructions", "project": "kiln-app", **common},
        {"device": "d_bbbbbbbbbbbb", "sets_rules": False, "preset": "claude-code", "label": "memory", "project": "kiln-app", **common},
    ]
    assert copied(filled) == (body, etag), "it's the same until the space changes"


@pytest.mark.parametrize(
    ("project", "name"),
    [("~/src/kiln-app", "kiln-app"), ("/Users/sam/src/kiln-app/", "kiln-app"), ("C:\\src\\kiln-app", "kiln-app"), ("kiln-app", "kiln-app"), ("/Users/sam", None), ("~", None), ("-Users-sam-src-kiln-app", None)],
)
def test_a_projects_name_never_says_where_it_is(project, name):
    assert copies._folders([project]).get(project) == name


def test_an_index_from_a_copy_answers_as_the_space_does(filled, tmp_path):
    index, own = filled_from(filled, tmp_path), Index(filled)
    for query in ("kiln cone", "glazes", "nine screens", "pottery"):
        mine, theirs = answer(index, query), answer(own, query)
        assert mine.claims and set(mine.claims) == set(theirs.claims), query
    shown = answer(index, "nine screens").text
    assert "### App > Screens\n- It has nine screens. [k333333, imported, recorded 2026-12-02, disputed with k222222]" in shown
    assert answer(index, "wombat burrows").text.partition("\n\n")[2] == "No matches."
    assert ask(index, page="pages/reference/kiln.md").count("- ") == 3 and "Quagga" not in ask(index, page="pages/reference/kiln.md")
    with own.reading() as ours, index.reading() as copy:
        rules = "SELECT claim_id FROM can_rule ORDER BY claim_id"
        assert copy.con.execute(rules).fetchall() == ours.con.execute(rules).fetchall() == [("k222222",), ("k555555",)]
        assert copy.repo is None and copy.space.id == filled.id and copy.space.name == "me"
        assert copy.con.execute("SELECT count(*), count(origin_path) FROM raw_source").fetchone() == (3, 0)
        (source,) = copy.con.execute("SELECT path FROM raw_source LIMIT 1").fetchone()
    assert "k555555" in ask(index), "a person's own rule comes at the start"
    assert source.startswith("copied/")
    with pytest.raises(AskError):
        ask(index, page="raw/2026/12/file1-00000000.md")


def test_the_next_copy_leaves_nothing_of_the_one_before(filled, tmp_path):
    index = filled_from(filled, tmp_path)
    before = index.etag
    commit(filled, {"pages/reference/kiln.md": None, "pages/reference/ferns.md": "# Ferns\n\n- Water the ferns on Sundays.[^k666666]\n\n[^k666666]: raw/2026/12/file1-00000000.md#L1\n"}, day="2026-12-04")
    body, etag = copied(filled)
    assert etag != before
    index.fill(opened(body, filled.id), etag, NOW)
    assert index.etag == etag and "Sundays" in ask(index, "ferns") and "k555555" not in ask(index, "kiln cone")
    index.close()
    assert [path.name for path in tmp_path.glob("*.duckdb*")] == [f"{filled.id}.duckdb"]
    for table in ("every_doc", "fact_claim_version", "vector", "meta"):
        assert "cone 6" not in str(rows(tmp_path / f"{filled.id}.duckdb", table))


def rows(path, table):
    con = duckdb.connect(str(path), read_only=True)
    try:
        return con.execute(f"SELECT * FROM {table}").fetchall()
    finally:
        con.close()


def test_a_copy_that_isnt_one_changes_nothing(filled, tmp_path):
    index = filled_from(filled, tmp_path)
    good = json.loads(copied(filled)[0])
    claim = good["pages"][0]["sections"][0]["claims"][0]
    for bad in (
        b"<html>", b"[]", json.dumps({**good, "extra": 1}).encode(),
        json.dumps({**good, "space": {**good["space"], "id": "s_aaaaaaaaaaaa"}}).encode(),
        json.dumps({**good, "pages": good["pages"] * 2}).encode(),
        json.dumps({**good, "sources": []}).encode(),
        json.dumps({**good, "pages": [{**good["pages"][0], "path": "../../users.yaml"}]}).encode(),
        json.dumps({**good, "pages": [{**good["pages"][0], "sections": [{"path": [], "claims": [{**claim, "text": "one\n[^k555555]: two"}]}]}]}).encode(),
    ):  # fmt: skip
        with pytest.raises(CopyError):
            opened(bad, filled.id)
    assert "cone 6" in ask(index, "kiln")
    escaped = {**good, "pages": [{**good["pages"][0], "sections": [{"path": ["App\x1b[2K"], "claims": [{**claim, "text": "one\x9btwo"}]}]}]}
    [section] = opened(json.dumps(escaped).encode(), filled.id)["pages"][0]["sections"]
    assert (section["path"], section["claims"][0]["text"]) == (["App [2K"], "one two"), "nothing in it acts on a terminal"


def test_it_stays_after_a_restart_and_goes_when_its_dropped(filled, tmp_path):
    filled_from(filled, tmp_path).close()
    index = CopyIndex(tmp_path / f"{filled.id}.duckdb", filled.id)
    assert index.etag and index.checked == NOW and index.space.name == "me" and "cone 6" in ask(index, "kiln")
    later = datetime(2026, 12, 13, tzinfo=UTC)
    index.current(later)
    assert index.checked == later
    index.drop()
    assert not list(tmp_path.glob("*.duckdb*")) and index.etag is None
    with pytest.raises(IndexBuildError):
        ask(index, "kiln")
    assert not list(tmp_path.glob("*.duckdb*")), "asking makes no file"


def test_it_stays_when_a_new_version_changes_the_tables(filled, tmp_path):
    index = filled_from(filled, tmp_path)
    etag = index.etag
    index.close()
    path = tmp_path / f"{filled.id}.duckdb"
    con = duckdb.connect(str(path))
    con.execute("UPDATE meta SET value = '0' WHERE key = 'schema'")
    con.execute("DROP TABLE vector")
    con.close()
    index = CopyIndex(path, filled.id)
    assert index.etag == etag and index.checked == NOW and "cone 6" in ask(index, "kiln")


@pytest.mark.parametrize("schema", [None, "0"])
def test_the_copy_before_stays_if_a_new_one_cant_be_put_in_its_place(filled, tmp_path, search_model, monkeypatch, schema):
    index, path = filled_from(filled, tmp_path), tmp_path / f"{filled.id}.duckdb"
    index.close()
    if schema:
        with duckdb.connect(str(path)) as con:
            con.execute("UPDATE meta SET value = ? WHERE key = 'schema'", [schema])
    held = rows(path, "meta")
    body, etag = copied(filled)

    def stopped(self, target):
        raise OSError("stopped")

    monkeypatch.setattr(type(path), "replace", stopped)
    with pytest.raises(OSError, match="stopped"):
        CopyIndex(path, filled.id).fill(opened(body, filled.id), etag, NOW)
    assert rows(path, "meta") == held


def test_the_search_model_reads_only_what_a_new_copy_adds(filled, tmp_path, search_model):
    index = filled_from(filled, tmp_path)
    assert "k222222" in ask(index, "where does the app store colours of clay coating"), "it finds by meaning"
    model, asked = index.model(), []
    reads = model.passages
    commit(filled, {"pages/reference/ferns.md": "# Ferns\n\n- Water the ferns on Sundays.[^k666666]\n\n[^k666666]: raw/2026/12/file1-00000000.md#L1\n"}, day="2026-12-04")
    body, etag = copied(filled)
    model.passages = lambda texts: asked.extend(texts) or reads(texts)
    try:
        index.fill(opened(body, filled.id), etag, NOW)
    finally:
        del model.passages
    assert sorted(asked) == ["Ferns: Water the ferns on Sundays.", "Water the ferns on Sundays."]
    assert index.progress == (4, 4)
