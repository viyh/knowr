"""tell: checks, storing on a change branch, receipts, duplicates, and rejections."""

import hashlib
import json
import logging
import threading
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

import pytest

from knowr.files import FileError
from knowr.intake import MAX_SOURCE_BYTES, SourceRejected, Item, Problem, slug, tell, tell_batch
from knowr.secrets import RulesError

PACIFIC = timezone(timedelta(hours=-8))
NOW = datetime(2026, 12, 12, 15, 1, 47, tzinfo=PACIFIC)
TEXT = "Build box SSH now uses mlkem768x25519-sha256.\r\nCafé hours: 7 to 3.\n"


def branches(space) -> list[str]:
    return space.repo.run("for-each-ref", "--format=%(refname)", "refs/heads/").split()


def objects(space) -> str:
    return space.repo.run("count-objects", "-v")


def test_tell_stores_the_source_and_envelope_on_a_new_branch(space):
    main = space.repo.resolve("refs/heads/main")
    receipt = tell(space, TEXT, channel="mcp", client="claude-code 2.1.345", note="from a session", now=NOW)
    checksum = hashlib.sha256(TEXT.encode()).hexdigest()
    path = f"raw/2026/12/2026-12-12-build-box-ssh-now-uses-mlkem768x25519-sh-{checksum[:8]}.md"
    assert receipt == {"schema": "knowr.receipt/0", "source": path, "change": receipt["change"], "status": "unprocessed", "unprocessed": 1}
    branch = f"knowr/c/{receipt['change']}"
    assert branches(space) == ["refs/heads/knowr/c/" + receipt["change"], "refs/heads/main"]
    assert space.repo.show(branch, path) == TEXT.encode()
    envelope = json.loads(space.repo.show(branch, path.removesuffix(".md") + ".json"))
    assert envelope == {
        "schema": "knowr.envelope/0",
        "sha256": checksum,
        "media_type": "text/markdown",
        "received_at": "2026-12-12T15:01:47-08:00",
        "channel": "mcp",
        "client": "claude-code 2.1.345",
        "token": None,
        "trust": "agent",
        "note": "from a session",
        "origin": None,
    }
    changed = space.repo.run("diff", "--name-status", "main", branch).split("\n")
    assert sorted(line for line in changed if line) == [f"A\t{path.removesuffix('.md')}.json", f"A\t{path}"]
    assert space.repo.resolve("refs/heads/main") == main


def test_the_commit_says_who_and_when_but_not_what(space):
    receipt = tell(space, TEXT, channel="cli", now=NOW)
    log = space.repo.run("log", "-1", "--format=%an <%ae>%n%aI%n%B", f"knowr/c/{receipt['change']}")
    checksum = hashlib.sha256(TEXT.encode()).hexdigest()
    assert log.strip() == (
        f"knowr <knowr@localhost>\n2026-12-12T15:01:47-08:00\nknowr: add source\n\n"
        f"Knowr-Change: {receipt['change']}\nKnowr-Source: sha256:{checksum}"
    )


def test_the_working_tree_and_index_are_untouched(space):
    (space.root / "draft.md").write_text("# Draft\n")
    before = space.repo.run("status", "--porcelain")
    tell(space, TEXT, channel="mcp", now=NOW)
    assert space.repo.run("status", "--porcelain") == before == "?? draft.md\n"
    assert not (space.root / "raw").exists()


def test_trust_comes_from_the_space_config(space):
    config = space.root / ".knowr" / "config.yaml"
    config.write_text(config.read_text().replace("  mcp: agent", "  mcp: imported"))
    receipt = tell(space, TEXT, channel="mcp", now=NOW)
    path = receipt["source"].removesuffix(".md") + ".json"
    assert json.loads(space.repo.show(f"knowr/c/{receipt['change']}", path))["trust"] == "imported"


def test_names_come_from_the_origin_file_or_the_first_line(space):
    assert slug("## Build box: SSH & key exchange!") == "build-box-ssh-key-exchange"
    assert slug("Café Molière") == "cafe-moliere"
    assert slug("x" * 60) == "x" * 40
    assert slug("!!!") == "source"
    origin = {"tool": "claude-code", "label": "memory", "path": "projects/atlas/memory/Deploy Notes.md", "previous": None, "modified_at": None}
    receipt = tell(space, "\n\n# Atlas deploys\n", channel="vacuum", origin=origin, media_type="text/plain", now=NOW)
    assert receipt["source"].startswith("raw/2026/12/2026-12-12-deploy-notes-")
    assert receipt["source"].endswith(".txt")


def test_pushing_the_same_source_twice_returns_the_first_receipt(space):
    first = tell(space, TEXT, channel="mcp", now=NOW)
    again = tell(space, TEXT, channel="cli", note="different note", now=NOW + timedelta(days=3))
    assert again == first
    assert len(branches(space)) == 2


def test_the_unprocessed_count_includes_every_open_change(space):
    assert tell(space, "First source.\n", channel="mcp", now=NOW)["unprocessed"] == 1
    assert tell(space, "Second source.\n", channel="mcp", now=NOW)["unprocessed"] == 2


def test_a_source_already_on_main_is_reported_as_applied(fixture_space):
    space = fixture_space("basic")
    existing = "raw/2026/11/2026-11-02-ssh-notes-5ca8ee75.md"
    text = (space.root / existing).read_text()
    receipt = tell(space, text, channel="mcp", now=NOW)
    assert receipt == {"schema": "knowr.receipt/0", "source": existing, "change": None, "status": "applied", "unprocessed": 0}
    assert branches(space) == ["refs/heads/main"]


def test_concurrent_identical_sources_store_once(space):
    receipts = []
    threads = [threading.Thread(target=lambda: receipts.append(tell(space, TEXT, channel="mcp", now=NOW))) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(receipts) == 4 and all(receipt == receipts[0] for receipt in receipts)
    assert len(branches(space)) == 2


@pytest.mark.parametrize(
    "text, options, reason",
    [
        ("  \n\t\n", {}, "empty"),
        ("a" * (MAX_SOURCE_BYTES + 1), {}, "too-large"),
        ("é" * (MAX_SOURCE_BYTES // 2 + 1), {}, "too-large"),
        ("text\0more", {}, "not-text"),
        ("text \ud800", {}, "not-text"),
        ("text", {"media_type": "text/html"}, "media-type"),
        ("text", {"note": "n" * 2001}, "too-large"),
    ],
)
def test_bad_sources_are_rejected_and_nothing_is_stored(space, text, options, reason):
    before = objects(space)
    with pytest.raises(SourceRejected) as caught:
        tell(space, text, channel="mcp", now=NOW, **options)
    assert caught.value.reason == reason
    assert branches(space) == ["refs/heads/main"]
    assert objects(space) == before


def test_a_secret_is_rejected_by_rule_and_line_and_nothing_is_stored(space, fake):
    token = fake("betterleaks.github-pat")
    before = objects(space)
    with pytest.raises(SourceRejected) as caught:
        tell(space, f"CI notes for atlas.\nThe token: {token}\n", channel="mcp", now=NOW)
    assert caught.value.reason == "secret"
    assert caught.value.problems == (Problem("betterleaks.github-pat", 2, "source"),)
    assert "betterleaks.github-pat on line 2" in str(caught.value)
    assert token not in str(caught.value) and token not in repr(caught.value.problems)
    assert branches(space) == ["refs/heads/main"]
    assert objects(space) == before


def test_knowr_tokens_and_secrets_in_the_note_are_rejected(space, fake):
    with pytest.raises(SourceRejected) as caught:
        tell(space, f"one\ntwo\nthree {fake('knowr.token')}\n", channel="mcp", now=NOW)
    assert caught.value.problems == (Problem("knowr.token", 3, "source"),)
    with pytest.raises(SourceRejected) as caught:
        tell(space, "Harmless text.\n", channel="mcp", note=f"token {fake('betterleaks.github-pat')}", now=NOW)
    assert caught.value.problems == (Problem("betterleaks.github-pat", None, "note"),)
    assert "betterleaks.github-pat in the note" in str(caught.value)


def test_nothing_secret_or_from_the_content_reaches_the_log(space, fake, caplog, capfd):
    token = fake("betterleaks.github-pat")
    caplog.set_level(logging.DEBUG)
    with pytest.raises(SourceRejected):
        tell(space, f"Atlas CI token: {token}\n", channel="mcp", note=f"also {token}", now=NOW)
    receipt = tell(space, "Router admin page is LAN-only.\n", channel="mcp", now=NOW)
    captured = capfd.readouterr()
    everything = caplog.text + captured.out + captured.err
    assert "rejected a source in space me: possible secrets (betterleaks.github-pat on line 1, betterleaks.github-pat in the note)" in caplog.text
    assert f"as change {receipt['change']}" in caplog.text
    assert token not in everything
    assert "router" not in everything.lower() and "lan-only" not in everything.lower()


def test_the_cache_holds_no_source_text(space, fake):
    token = fake("betterleaks.github-pat")
    with pytest.raises(SourceRejected):
        tell(space, f"token {token}\n", channel="mcp", now=NOW)
    tell(space, "Unusual words: quokka-meridian.\n", channel="mcp", now=NOW)
    for path in space.cache.rglob("*"):
        if path.is_file():
            data = path.read_bytes()
            assert token.encode() not in data and b"quokka-meridian" not in data


def write_secrets(space, text: str) -> None:
    (space.root / ".knowr" / "secrets.yaml").write_text(text)
    space.__dict__.pop("secret_rules", None)


def test_space_rules_and_allowed_values(space, fake):
    write_secrets(
        space,
        "rules:\n"
        "  - id: acme.build-token\n"
        "    name: Acme build token\n"
        "    pattern: 'acme_bt_[A-Za-z0-9]{24}'\n"
        "    keywords: [acme_bt_]\n"
        "    confidence: medium\n"
        "allow:\n"
        "  - 'acme_bt_0{24}'\n",
    )
    with pytest.raises(SourceRejected) as caught:
        tell(space, f"Build token: acme_bt_{fake('betterleaks.github-pat')[4:28]}\n", channel="mcp", now=NOW)
    assert caught.value.problems == (Problem("acme.build-token", 1, "source"),)
    receipt = tell(space, "The example token is acme_bt_" + "0" * 24 + ".\n", channel="mcp", now=NOW)
    assert receipt["status"] == "unprocessed"


@pytest.mark.parametrize(
    "text, error",
    [
        ("rules:\n  - id: a.b\n    name: A\n    pattern: 'a_[0-9]{9}'\n    validation: {type: Http}\n", "line 5, rules[0].validation: unknown key 'validation'"),
        ("allow:\n  - 'acme_(['\n", "line 2, allow[0]: 'acme_([' isn't a valid regex"),
        ("rules:\n  - id: Bad Id\n    name: A\n    pattern: x\n", "line 2, rules[0].id: expected a rule ID such as acme.build-token, got 'Bad Id'"),
    ],
)
def test_bad_space_rules_name_the_file_line_and_key(space, text, error):
    write_secrets(space, text)
    with pytest.raises(FileError) as caught:
        tell(space, "text\n", channel="mcp", now=NOW)
    assert str(caught.value) == f"me/.knowr/secrets.yaml, {error}"


def test_rules_kingfisher_cant_compile_are_an_error(space):
    write_secrets(space, "rules:\n  - id: acme.broken\n    name: Broken\n    pattern: 'acme_(['\n")
    with pytest.raises(RulesError, match="Kingfisher can't compile the rules"):
        tell(space, "text\n", channel="mcp", now=NOW)
    assert branches(space) == ["refs/heads/main"]


def test_an_allowed_value_must_match_the_whole_finding(space):
    write_secrets(
        space,
        "rules:\n  - id: acme.build-token\n    name: Acme build token\n    pattern: 'acme_bt_[A-Za-z0-9]{24}'\n"
        "allow:\n  - '0{24}'\n",
    )
    with pytest.raises(SourceRejected) as caught:
        tell(space, "The example token is acme_bt_" + "0" * 24 + ".\n", channel="mcp", now=NOW)
    assert caught.value.problems == (Problem("acme.build-token", 1, "source"),)


def test_a_source_at_the_size_limit_is_stored(space):
    receipt = tell(space, "word " * (MAX_SOURCE_BYTES // 5), channel="mcp", now=NOW)
    assert receipt["status"] == "unprocessed"


# Batches


def origin(path: str, **fields) -> dict:
    return {"tool": "claude-code", "label": "auto-memory", "path": path, "previous": None, **fields}


def test_a_batch_stores_its_sources_in_one_change(space):
    items = [Item(f"Memory {n}: the backup runs at {n} am.\n", origin=origin(f"~/.claude/projects/a/memory/m{n}.md")) for n in range(3)]
    result = tell_batch(space, items, channel="vacuum", budget=6000, client="knowr vacuum", now=NOW)
    (change,) = result["changes"]
    assert [item["status"] for item in result["results"]] == ["stored"] * 3
    assert {item["receipt"]["change"] for item in result["results"]} == {change}
    assert result["unprocessed"] == 1 and all(item["receipt"]["unprocessed"] == 1 for item in result["results"])
    branch = f"knowr/c/{change}"
    message = space.repo.run("log", "-1", "--format=%B", branch)
    assert message.startswith("knowr: add 3 sources\n\nKnowr-Change: " + change)
    assert message.count("Knowr-Source: sha256:") == 3
    for item, stored in zip(items, result["results"]):
        path = stored["receipt"]["source"]
        assert space.repo.show(branch, path) == item.text.encode()
        envelope = json.loads(space.repo.show(branch, path.removesuffix(".md") + ".json"))
        assert envelope["channel"] == "vacuum" and envelope["trust"] == "imported"
        assert envelope["origin"] == item.origin
        assert path.endswith(f"-{PurePosixPath(item.origin['path']).stem}-{hashlib.sha256(item.text.encode()).hexdigest()[:8]}.md")


def test_a_batch_splits_at_the_budget_and_keeps_its_order(space):
    texts = [f"{n} " + "word " * 40 + "\n" for n in range(5)]
    result = tell_batch(space, [Item(text) for text in texts], channel="vacuum", budget=110, now=NOW)
    changes = [item["receipt"]["change"] for item in result["results"]]
    assert changes == [changes[0], changes[0], changes[2], changes[2], changes[4]]
    assert result["changes"] == [changes[0], changes[2], changes[4]]
    large = tell_batch(space, [Item("big " * 200 + "\n"), Item("small one\n")], channel="vacuum", budget=110, now=NOW)
    assert len(large["changes"]) == 2


def test_a_rejected_source_leaves_the_rest_of_the_batch(space, fake):
    token = fake("betterleaks.github-pat")
    items = [Item("A plain memory.\n"), Item(f"line one\nkey {token}\n"), Item(""), Item("Another memory.\n", origin={"tool": "claude-code"})]
    result = tell_batch(space, items, channel="vacuum", budget=6000, now=NOW)
    statuses = [item["status"] for item in result["results"]]
    assert statuses == ["stored", "rejected", "rejected", "rejected"]
    secret, empty, bad_origin = result["results"][1:]
    assert secret["reason"] == "secret" and secret["problems"] == [{"rule": "betterleaks.github-pat", "line": 2, "field": "source"}]
    assert token not in json.dumps(result)
    assert empty["reason"] == "empty"
    assert bad_origin["reason"] == "origin" and "envelope schema" in bad_origin["error"]
    assert len(result["changes"]) == 1
    assert token.encode() not in space.repo.run("log", "--all", "-p").encode()


def test_duplicates_in_a_batch_and_from_before_are_stored_once(space):
    earlier = tell(space, "Already told.\n", channel="cli", now=NOW)
    items = [Item("New text.\n"), Item("Already told.\n"), Item("New text.\n")]
    result = tell_batch(space, items, channel="vacuum", budget=6000, now=NOW)
    first, before, again = result["results"]
    assert first["status"] == "stored"
    assert before == {"status": "duplicate", "receipt": earlier | {"unprocessed": 2}}
    assert again == {"status": "duplicate", "receipt": first["receipt"]}
    nothing = tell_batch(space, [Item("New text.\n")], channel="vacuum", budget=6000, now=NOW)
    assert nothing["changes"] == [] and nothing["results"][0]["status"] == "duplicate"
    assert len(branches(space)) == 3


def test_a_stored_duplicate_is_not_scanned_again(space, monkeypatch):
    tell(space, "Already told.\n", channel="cli", now=NOW)
    scanned = []
    monkeypatch.setattr("knowr.intake._scan", lambda space, text, note: scanned.append(text))
    tell_batch(space, [Item("Already told.\n"), Item("Fresh.\n")], channel="vacuum", budget=6000, now=NOW)
    assert scanned == ["Fresh.\n"]
