import logging
import stat
import threading
from datetime import datetime
from pathlib import Path

import duckdb
import pytest
import yaml

from knowr import intake
from knowr.ask import ask
from knowr.index import Index

FIXTURES = Path(__file__).resolve().parent.parent / "eval" / "fixtures"
NOW = datetime.fromisoformat("2026-12-12T09:30:00+00:00")


def commit(space, files, message="edit", day="2026-12-01"):
    """Commits files straight to main, as a person editing the space would (None deletes a file)."""
    for path, text in files.items():
        target = space.root / path
        if text is None:
            target.unlink()
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
    stamp = f"{day}T12:00:00Z"
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--allow-empty", "--message", message, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})


def page(*claims, title="Network"):
    """A page with one section per (heading, claim ID, text, footnote extra) tuple."""
    lines = ["---", f"title: {title}", "---", f"# {title}", ""]
    notes = []
    for heading, claim_id, text, extra in claims:
        lines += [f"## {heading}", "", f"- {text}[^{claim_id}]", ""]
        notes.append(f"[^{claim_id}]: raw/2026/12/notes-00000000.md#L1" + (f" | {extra}" if extra else ""))
    return "\n".join(lines + notes) + "\n"


def versions(index):
    with index.reading() as snapshot:
        rows = snapshot.con.execute(
            """
            SELECT claim_id, page, text, status, strength, strftime(recorded_from, '%m-%d'),
                strftime(recorded_to, '%m-%d'), replaced_by, reason
            FROM fact_claim_version ORDER BY claim_id, recorded_from, recorded_to NULLS LAST
            """
        ).fetchall()
    return rows


def dump(index):
    """Every table's rows, with the doc table's generated IDs left out."""
    tables = {}
    with index.reading() as snapshot:
        for table in ("meta", "page", "section", "keyword", "fact_claim_version", "claim_source", "raw_source", "change"):
            tables[table] = sorted(map(repr, snapshot.con.execute(f"SELECT * FROM {table}").fetchall()))
        tables["doc"] = sorted(map(repr, snapshot.con.execute("SELECT * EXCLUDE (id) FROM doc").fetchall()))
    return tables


@pytest.mark.parametrize("name", ["basic", "empty", "team"])
def test_strength_and_recorded_dates_come_from_git_history(fixture_space, name):
    expected = (yaml.safe_load((FIXTURES / f"{name}.yaml").read_text()) or {}).get("claims") or {}
    index = Index(fixture_space(name))
    with index.reading() as snapshot:
        rows = snapshot.con.execute(
            "SELECT claim_id, strength, strftime(recorded_from, '%Y-%m-%d'), status, recorded_to FROM fact_claim_version"
        ).fetchall()
    assert {row[0]: {"strength": row[1], "recorded": row[2]} for row in rows} == expected
    assert {(row[3], row[4]) for row in rows} <= {("current", None)}


def test_claims_keep_their_history_through_edits(space):
    index = Index(space)
    commit(space, {"pages/reference/net.md": page(
        ("Keys", "k111111", "The router key is RSA.", None),
        ("Names", "k222222", "The router is called gate.", None),
        ("Hosts", "k333333", "nuc3 runs DNS.", None),
        ("Ports", "k444444", "SSH listens on 2222.", None),
    )}, day="2026-12-01")  # fmt: skip
    index.refresh()
    commit(space, {"pages/reference/net.md": page(
        ("Keys", "k555555", "The router key is RSA 4096.", "replaces k111111: rotated the key"),
        ("Names", "k222222", "The router is called gateway.", None),
        ("Hosts", "k666666", "nuc2 runs DNS.", None),
    )}, message="ops\n\nKnowr-Decision: auto\nKnowr-Trust: agent\nKnowr-Remove: k333333: wrong host", day="2026-12-02")  # fmt: skip
    commit(space, {
        "pages/reference/net.md": page(
            ("Keys", "k555555", "The router key is RSA 4096.", "replaces k111111: rotated the key"),
            ("Hosts", "k666666", "nuc2 runs DNS.", None),
            ("Ports", "k444444", "SSH listens on 2222.", None),
        ),
        "pages/reference/router.md": page(("Names", "k222222", "The router is called gateway.", None), title="Router"),
    }, day="2026-12-03")  # fmt: skip
    commit(space, {"pages/reference/more.md": page(
        ("A", "k777777", "Approved by a person.", None),
    )}, message="ops\n\nKnowr-Decision: approved by Judy", day="2026-12-04")  # fmt: skip
    commit(space, {"pages/reference/imported.md": page(("A", "k888888", "Imported memory.", None))},
           message="ops\n\nKnowr-Decision: auto\nKnowr-Trust: imported", day="2026-12-05")  # fmt: skip
    commit(space, {"pages/reference/owner.md": page(("A", "k999999", "Sent by the owner.", None))},
           message="ops\n\nKnowr-Decision: auto\nKnowr-Trust: owner", day="2026-12-06")  # fmt: skip
    commit(space, {"pages/reference/odd.md": page(("A", "kaaaaaa", "Unknown trust.", None))},
           message="ops\n\nKnowr-Decision: auto\nKnowr-Trust: friend", day="2026-12-07")  # fmt: skip
    commit(space, {"pages/reference/odder.md": page(("A", "kbbbbbb", "Unknown decision.", None))},
           message="ops\n\nKnowr-Decision: waved through", day="2026-12-08")  # fmt: skip

    assert versions(index) == [
        ("k111111", "pages/reference/net.md", "The router key is RSA.", "current", "reviewed", "12-01", "12-02", None, None),
        ("k111111", "pages/reference/net.md", "The router key is RSA.", "replaced", "reviewed", "12-02", None, "k555555", "rotated the key"),
        ("k222222", "pages/reference/net.md", "The router is called gate.", "current", "reviewed", "12-01", "12-02", None, None),
        ("k222222", "pages/reference/router.md", "The router is called gateway.", "current", "reviewed", "12-02", None, None, None),
        ("k333333", "pages/reference/net.md", "nuc3 runs DNS.", "current", "reviewed", "12-01", "12-02", None, None),
        ("k333333", "pages/reference/net.md", "nuc3 runs DNS.", "removed", "reviewed", "12-02", None, None, "wrong host"),
        ("k444444", "pages/reference/net.md", "SSH listens on 2222.", "current", "reviewed", "12-01", "12-02", None, None),
        ("k444444", "pages/reference/net.md", "SSH listens on 2222.", "removed", "reviewed", "12-02", "12-03", None, None),
        ("k444444", "pages/reference/net.md", "SSH listens on 2222.", "current", "reviewed", "12-03", None, None, None),
        ("k555555", "pages/reference/net.md", "The router key is RSA 4096.", "current", "agent", "12-02", None, None, None),
        ("k666666", "pages/reference/net.md", "nuc2 runs DNS.", "current", "agent", "12-02", None, None, None),
        ("k777777", "pages/reference/more.md", "Approved by a person.", "current", "reviewed", "12-04", None, None, None),
        ("k888888", "pages/reference/imported.md", "Imported memory.", "current", "imported", "12-05", None, None, None),
        ("k999999", "pages/reference/owner.md", "Sent by the owner.", "current", "reviewed", "12-06", None, None, None),
        ("kaaaaaa", "pages/reference/odd.md", "Unknown trust.", "current", "imported", "12-07", None, None, None),
        ("kbbbbbb", "pages/reference/odder.md", "Unknown decision.", "current", "imported", "12-08", None, None, None),
    ]
    with index.reading() as snapshot:
        assert snapshot.con.execute("SELECT * FROM claim_source WHERE claim_id = 'k555555'").fetchall() == [
            ("k555555", "raw/2026/12/notes-00000000.md", 1, 1, False)
        ]


def test_a_source_or_date_change_is_a_new_version(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "Fact.", None))}, day="2026-12-01")
    index.refresh()
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "Fact.", "from 2026-11-30"))}, day="2026-12-02")
    assert [row[5:7] for row in versions(index)] == [("12-01", "12-02"), ("12-02", None)]


def test_a_apply_counts_on_main_at_the_apply(space):
    index = Index(space)
    space.repo.run("checkout", "--quiet", "-b", "side")
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "From a side branch.", None))}, day="2026-12-01")
    space.repo.run("checkout", "--quiet", "main")
    stamp = {"GIT_AUTHOR_DATE": "2026-12-05T12:00:00Z", "GIT_COMMITTER_DATE": "2026-12-05T12:00:00Z"}
    space.repo.run("merge", "--quiet", "--no-ff", "--message", "apply side", "side", env=stamp)
    assert [row[4:7] for row in versions(index)] == [("reviewed", "12-05", None)]


def test_updating_as_it_goes_matches_a_rebuild(space, fixture_space, caplog):
    index = Index(space)
    snapshots = []
    commit(space, {"pages/reference/net.md": page(("Keys", "k111111", "The router key is RSA.", None))}, day="2026-12-01")
    snapshots.append(ask(index, "router key"))
    receipt = intake.tell(space, "The router key moved to RSA.\n\nIt happened on Tuesday.\n", channel="mcp", now=NOW)
    snapshots.append(ask(index, "router key"))
    commit(space, {"pages/reference/net.md": page(
        ("Keys", "k222222", "The router key is RSA 4096.", "replaces k111111: rotated"),
        ("Ports", "k333333", "SSH listens on 2222.", None),
    )}, message="ops\n\nKnowr-Decision: auto\nKnowr-Trust: agent", day="2026-12-02")  # fmt: skip
    snapshots.append(ask(index))
    intake.tell(space, "Ports: SSH is on 22 again.\n", channel="cli", now=NOW)
    space.repo.run("update-ref", "-d", f"refs/heads/knowr/c/{receipt['change']}")
    snapshots.append(ask(index, "ssh port", map=True))
    live = dump(index)
    answers = [ask(index), ask(index, "router key ssh"), ask(index, "ssh", map=True), ask(index, page="pages/reference/net.md")]

    index.close()
    index.path.unlink()
    rebuilt = Index(space)
    assert dump(rebuilt) == live
    assert [ask(rebuilt), ask(rebuilt, "router key ssh"), ask(rebuilt, "ssh", map=True), ask(rebuilt, page="pages/reference/net.md")] == answers
    assert "can't be used" not in caplog.text
    assert snapshots[0] != snapshots[1]


def test_a_rewritten_main_is_replayed_from_the_start(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "First.", None))}, day="2026-12-01")
    first = space.repo.head()
    commit(space, {"pages/reference/a.md": page(("A", "k222222", "Second.", None))}, day="2026-12-02")
    index.refresh()
    space.repo.run("reset", "--quiet", "--hard", first)
    commit(space, {"pages/reference/b.md": page(("B", "k333333", "Third.", None))}, day="2026-12-03")
    live = dump(index)
    index.rebuild()
    assert dump(index) == live
    assert [row[0] for row in versions(index)] == ["k111111", "k333333"]


def test_main_moving_back_is_replayed_from_the_start(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "First.", None))}, day="2026-12-01")
    first = space.repo.head()
    commit(space, {"pages/reference/a.md": page(("A", "k222222", "Second.", None))}, day="2026-12-02")
    index.refresh()
    space.repo.run("reset", "--quiet", "--hard", first)
    assert [row[0] for row in versions(index)] == ["k111111"]


def test_reads_only_what_main_and_changes_hold(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "Committed.", None))})
    (space.root / "pages" / "reference" / "a.md").write_text(page(("A", "k222222", "Not committed.", None)))
    (space.root / "pages" / "reference" / "link.md").symlink_to("a.md")
    space.repo.run("add", "pages/reference/link.md")
    space.repo.run("commit", "--quiet", "--message", "link")
    (space.root / "pages" / "reference" / "bad.md").write_bytes(b"# Bad\n\n- caf\xe9 claim.[^k333333]\n")
    space.repo.run("add", "pages/reference/bad.md")
    space.repo.run("commit", "--quiet", "--message", "bytes")
    with index.reading() as snapshot:
        assert snapshot.con.execute("SELECT path FROM page ORDER BY path").fetchall() == [("pages/reference/a.md",), ("pages/reference/bad.md",)]
        assert snapshot.con.execute("SELECT text FROM doc WHERE kind = 'claim' ORDER BY text").fetchall() == [
            ("Committed.",),
            ("caf� claim.",),
        ]


def test_queued_and_waiting_sources_follow_their_branches(space):
    index = Index(space)
    receipt = intake.tell(space, "The NAS moved to the closet.\n", channel="mcp", now=NOW)
    branch = f"refs/heads/knowr/c/{receipt['change']}"
    assert "(mcp, queued, received 2026-12-12)" in ask(index, "nas closet")
    head = space.repo.resolve(branch)
    tree = space.repo.run("rev-parse", f"{head}^{{tree}}").strip()
    held = space.repo.run("commit-tree", tree, "-p", head, input="hold\n\nKnowr-Approvals: waiting (review)\n").strip()
    space.repo.run("update-ref", branch, held)
    assert "(mcp, waiting, received 2026-12-12)" in ask(index, "nas closet")
    space.repo.run("update-ref", "-d", branch)
    assert ask(index, "nas closet").endswith("No matches.")


def test_a_damaged_or_older_index_is_rebuilt(space, caplog):
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "Fact.", None))})
    index = Index(space)
    expected = ask(index, "fact")
    index.close()
    index.path.write_bytes(b"not a database")
    caplog.set_level(logging.WARNING)
    index = Index(space)
    assert ask(index, "fact") == expected
    assert "index for space me can't be used" in caplog.text
    with index.reading() as snapshot:
        snapshot.con.execute("UPDATE meta SET value = '0' WHERE key = 'schema'")
    index.close()
    assert ask(Index(space), "fact") == expected
    assert "schema version changed" in caplog.text


def test_the_index_is_private_and_cant_reach_files(space):
    index = Index(space)
    with index.reading() as snapshot:
        with pytest.raises(duckdb.PermissionException):
            snapshot.con.execute("SELECT * FROM read_text('/etc/hostname')")
        with pytest.raises(duckdb.Error):
            snapshot.con.execute("SET enable_external_access = true")
    assert stat.S_IMODE(index.path.parent.stat().st_mode) == 0o700
    assert index.path == space.cache / "index" / f"{space.id}.duckdb"


def test_main_jumping_to_another_line_is_replayed_from_the_start(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "On main.", None))}, day="2026-12-02")
    index.refresh()
    space.repo.run("checkout", "--quiet", "--orphan", "other")
    space.repo.run("rm", "-r", "-f", "--quiet", ".")
    commit(space, {"pages/reference/b.md": page(("B", "k222222", "On another line.", None))}, day="2026-12-01")
    stamp = {"GIT_AUTHOR_DATE": "2026-12-03T12:00:00Z", "GIT_COMMITTER_DATE": "2026-12-03T12:00:00Z"}
    space.repo.run("merge", "--quiet", "--no-ff", "--allow-unrelated-histories", "--message", "join", "main", env=stamp)
    space.repo.run("update-ref", "refs/heads/main", space.repo.head())
    live = dump(index)
    index.rebuild()
    assert dump(index) == live
    assert [row[0:1] + row[5:7] for row in versions(index)] == [("k111111", "12-03", None), ("k222222", "12-01", None)]


def test_opening_an_index_that_the_thread_has_open_is_an_error(space):
    index = Index(space)
    with index.reading():
        with pytest.raises(RuntimeError, match="already has the space's index open"):
            index.refresh()
        others = threading.Thread(target=index.refresh)
        others.start()
        others.join(0.2)
        assert others.is_alive(), "another thread waits for its turn"
    others.join(10)
    assert not others.is_alive()
    index.refresh()


def test_a_failed_refresh_changes_nothing(space):
    index = Index(space)
    commit(space, {"pages/reference/a.md": page(("A", "k111111", "Fact.", None))})
    before = dump(index)
    config = (space.root / ".knowr" / "config.yaml").read_text()
    commit(space, {".knowr/config.yaml": config.replace("default_budget: 2000", "default_budget: lots"), "pages/reference/b.md": page(("B", "k222222", "More.", None))})
    with pytest.raises(Exception, match="default_budget"):
        ask(index, "fact")
    assert dump_unlocked(index) == before
    commit(space, {".knowr/config.yaml": config})
    live = dump(index)
    index.rebuild()
    assert dump(index) == live


def dump_unlocked(index):
    """Like dump, without the refresh that reading does first."""
    tables = {}
    for table in ("meta", "page", "section", "keyword", "fact_claim_version", "claim_source", "raw_source", "change"):
        tables[table] = sorted(map(repr, index._con.execute(f"SELECT * FROM {table}").fetchall()))
    tables["doc"] = sorted(map(repr, index._con.execute("SELECT * EXCLUDE (id) FROM doc").fetchall()))
    return tables
