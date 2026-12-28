import re
from datetime import datetime

import pytest

from knowr import distill, intake
from knowr.ask import MAP_OFF, AskError, answer, ask, rules_head, summary, tokens
from knowr.index import Index
from knowr.worksheets import Worksheets

NOW = datetime.fromisoformat("2026-12-12T09:30:00+00:00")
QUEUED = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n\nUnrelated line.\nThe build box key is in the safe.\n"
QUEUED_PATH = "raw/2026/12/2026-12-12-rotated-the-build-box-host-key-today-b546c68f.md"

RULES_HEAD = rules_head([2])
PROJECT_RULES_HEAD = rules_head([0, 2])


@pytest.fixture
def basic(fixture_space):
    space = fixture_space("basic")
    return space, Index(space)


@pytest.fixture
def queued(basic):
    space, index = basic
    intake.tell(space, QUEUED, channel="mcp", now=NOW)
    return space, index


def configure(space, old, new):
    """Changes the space's config on main, as a person would."""
    path = space.root / ".knowr" / "config.yaml"
    path.write_text(path.read_text().replace(old, new))
    space.repo.run("commit", "--quiet", "--all", "--message", "config")


def body(answer):
    return answer.split("\n\n", 1)[1]


RULES = f"""\
{RULES_HEAD}

## pages/policy/writing.md: Writing rules (policy)
### Style
- Commit messages start with a ticket number. [kw4p7ys, reviewed, recorded 2026-11-20]
- Docs never use exclamation marks. [ke8h3mr, reviewed, recorded 2026-11-20]
- List items end without a period. [kz6j2tc, reviewed, recorded 2026-11-20]"""

TOC = """\
basic: Personal knowledge: home systems, projects, and how I work.
7 pages, 22 claims

pages/policy/ (1 page, 3 claims, changed 2026-11-20)
pages/policy/writing.md: Writing rules (policy, 3 claims, changed 2026-11-20)
  keywords: commit, docs, end, exclamation, items, list, marks, messages
  - Style (3 claims), keywords: commit, docs, end, exclamation, items, list, marks, messages

pages/procedure/ (1 page, 3 claims, changed 2026-11-15)
pages/procedure/release.md: Release process (procedure, 3 claims, changed 2026-11-15)
  keywords: tag, changelog, ci, entry, laptop, main, steps, vx
  - Steps (3 claims), keywords: tag, release, changelog, ci, entry, laptop, main, vx

pages/reference/ (3 pages, 9 claims, changed 2026-11-10)
pages/reference/home-network.md: Home network (reference, 2 claims, changed 2026-11-10)
  keywords: router, dns, lan, openwrt, served, unbound, runs
  - Router (1 claim), keywords: openwrt, runs
  - DNS (1 claim), keywords: lan, served, unbound, router
pages/reference/hosts.md: Hosts (reference, 4 claims, changed 2026-11-10)
  keywords: box, forge, vault, closet, connected, gbps, hall, mini
  - forge (1 claim), keywords: closet, hall, ubuntu, server, box, build
  - vault (1 claim), keywords: connected, gbps, truenas, box
  - Mini PCs (2 claims), keywords: nuc1, nuc2, openhab, render, spare, box, runs
pages/reference/ssh.md: SSH (reference, 3 claims, changed 2026-11-02)
  keywords: hosts, key, exchange, sha256, blue, curve25519, details, log
  - Keys (1 claim), keywords: blue, logins, rsa, ssh, yubikey
  - Key exchange (2 claims), keywords: sha256, curve25519, mlkem768x25519, prefer, supports, hosts, server, box

pages/reference/projects/ (1 page, 5 claims, changed 2026-11-26)
pages/reference/projects/atlas.md: atlas (reference, 5 claims, changed 2026-11-26)
  keywords: deploys, order, timer, forge, duckdb, exports, happen, image
  - Schedule (1 claim), keywords: duckdb, loads, night, orders, atlas
  - Runtime (2 claims), keywords: atlas, poetry, python, repo, systemd, timer, forge, runs
  - Deploys (2 claims), keywords: atlas, happen, image, restarts, weekdays, timer, forge, builds

pages/status/ (1 page, 2 claims, changed 2026-12-01)
pages/status/backups.md: Backups (status, 2 claims, changed 2026-12-01)
  keywords: restore, test, bucket, nightly, offsite, passed, schedule, vault
  - Schedule (1 claim), keywords: backups, bucket, nightly, offsite, vault, run
  - Restore tests (1 claim), keywords: passed"""

CONTENTS = f"{RULES}\n\n{TOC}"
CONTENTS = f"ask (budget 2000, used {tokens(CONTENTS)})\n\n{CONTENTS}"

FOLDERS = """\
basic: Personal knowledge: home systems, projects, and how I work.
7 pages, 22 claims

pages/policy/ (1 page, 3 claims, changed 2026-11-20)
pages/procedure/ (1 page, 3 claims, changed 2026-11-15)
pages/reference/ (3 pages, 9 claims, changed 2026-11-10)
pages/reference/projects/ (1 page, 5 claims, changed 2026-11-26)
pages/status/ (1 page, 2 claims, changed 2026-12-01)"""

PASSAGES = """\
## pages/reference/ssh.md: SSH (reference)
### Keys
- SSH logins use an RSA 4096 key from the blue YubiKey. [k3m8q2d, reviewed, recorded 2026-11-02]
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]
- All other hosts prefer mlkem768x25519-sha256 when the server supports it. [k5h2w8e, agent, recorded 2026-11-02]

## pages/reference/hosts.md: Hosts (reference)
### forge
- forge is the build box, an Ubuntu 24.04 server in the hall closet. [kf9a3c7, reviewed, recorded 2026-11-02]
### vault
- vault is a TrueNAS box connected at 10 Gbps. [kn6t4hw, agent, recorded 2026-11-10]
### Mini PCs
- nuc1 is a spare render box. [kr8n2vd, agent, recorded 2026-11-10]

## pages/procedure/release.md: Release process (procedure)
### Steps
- Release builds run in CI, never on a laptop. [kx5d8gq, reviewed, recorded 2026-11-15]

## pages/reference/projects/atlas.md: atlas (reference)
### Deploys
- atlas deploys with `just deploy`, which builds the image and restarts the timer on forge. [kj4b8sw, reviewed, recorded 2026-11-26]"""


def test_no_query_gives_the_table_of_contents(basic):
    _, index = basic
    assert ask(index) == CONTENTS


def test_the_table_of_contents_drops_sections_then_pages_to_fit(basic):
    _, index = basic
    without_sections = "\n".join(line for line in TOC.split("\n") if not line.startswith("  - "))
    assert body(ask(index, budget=500)) == f"{RULES}\n\n{without_sections}"
    assert body(ask(index, budget=200)) == f"{RULES}\n\n{FOLDERS}"
    folders = FOLDERS.split("\n")
    more = f"{RULES_HEAD}\n\nMore: pages/policy/writing.md (3 rules)"
    assert body(ask(index, budget=100)) == f"{more}\n\n" + "\n".join(folders[:6]) + "\n\nMore: 2 folders"


def test_no_query_starts_with_the_standing_rules_in_page_order(basic):
    _, index = basic
    found = answer(index)
    assert [item.claim_id for item in found.shown] == ["kw4p7ys", "ke8h3mr", "kz6j2tc"]
    assert found.found == 7


def test_standing_rules_get_half_the_budget_and_count_the_rest(basic):
    _, index = basic
    cut = answer(index, budget=150)
    assert body(cut.text).startswith(
        f"{RULES_HEAD}\n\n## pages/policy/writing.md: Writing rules (policy)\n### Style\n"
        "- Commit messages start with a ticket number. [kw4p7ys, reviewed, recorded 2026-11-20]\n\n"
        "More: pages/policy/writing.md (2 more rules)\n\nbasic: "
    )
    assert [item.claim_id for item in cut.shown] == ["kw4p7ys"]
    none = answer(index, budget=40)
    assert RULES_HEAD not in none.text and none.shown == ()
    assert tokens(body(none.text)) <= 40


def test_a_space_without_policy_pages_gets_only_the_table_of_contents(basic):
    space, index = basic
    path = space.root / "pages" / "policy" / "writing.md"
    path.rename(space.root / "pages" / "procedure" / "writing.md")
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "move")
    found = answer(index)
    assert body(found.text).startswith("basic: ") and found.shown == ()


def test_passages_are_grouped_by_page_with_strength_and_dates(basic):
    _, index = basic
    assert ask(index, "build box key exchange") == f'ask "build box key exchange" (budget 2000, used {tokens(PASSAGES)})\n\n{PASSAGES}'


def test_passages_stop_at_the_budget_and_list_the_rest(basic):
    _, index = basic
    assert ask(index, "build box key exchange", budget=90) == """\
ask "build box key exchange" (budget 90, used 81)

## pages/reference/ssh.md: SSH (reference)
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]

More: pages/reference/ssh.md (2 more matches), pages/reference/hosts.md (3 matches), pages/procedure/release.md (1 match), pages/reference/projects/atlas.md (1 match)"""


def test_a_title_match_brings_in_the_page_and_its_uncited_text(basic):
    _, index = basic
    assert ask(index, "atlas  deploys\n") == """\
ask "atlas deploys" (budget 2000, used 162)

## pages/reference/projects/atlas.md: atlas (reference)
A side project that turns order exports into a small warehouse.
### Schedule
- atlas loads orders into DuckDB every night at 01:00. [ka7m5qe, agent, recorded 2026-11-25]
### Runtime
- atlas runs on forge under a systemd timer. [kg3x9wd, agent, recorded 2026-11-25]
- The atlas repo uses Poetry with Python 3.13. [ky2f6vb, agent, recorded 2026-11-25]
### Deploys
- atlas deploys with `just deploy`, which builds the image and restarts the timer on forge. [kj4b8sw, reviewed, recorded 2026-11-26]
- atlas deploys happen only on weekdays before 16:00. [kh7n3pz, reviewed, recorded 2026-11-26]"""


def test_valid_dates_show_instead_of_the_recorded_date(basic):
    _, index = basic
    assert "- LAN DNS is served by Unbound on the router. [kd2k9mz, agent, from 2026-11-10]" in ask(index, "unbound")


def test_queued_sources_follow_in_their_own_section(queued):
    _, index = queued
    sources = (
        "## Queued sources\n"
        f'- {QUEUED_PATH} (mcp, queued, received 2026-12-12), line 1: "Rotated the build box host key today."; '
        'line 5: "The build box key is in the safe."'
    )
    expected = f"{PASSAGES}\n\n{sources}"
    assert ask(index, "build box key exchange") == f'ask "build box key exchange" (budget 2000, used {tokens(expected)})\n\n{expected}'
    assert ask(index, "build box key exchange", budget=120) == """\
ask "build box key exchange" (budget 120, used 116)

## pages/reference/ssh.md: SSH (reference)
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]
- All other hosts prefer mlkem768x25519-sha256 when the server supports it. [k5h2w8e, agent, recorded 2026-11-02]

More: queued sources (2 matches), pages/reference/ssh.md (1 more match), pages/reference/hosts.md (3 matches), pages/procedure/release.md (1 match), pages/reference/projects/atlas.md (1 match)"""
    assert "7 pages, 22 claims, 1 queued source\n" in ask(index)


def test_contiguous_source_lines_are_shown_as_a_range(basic):
    space, index = basic
    intake.tell(space, "Zebra one.\nZebra two.\nCalm.\nZebra three.\n", channel="cli", now=NOW)
    assert body(ask(index, "zebra")).endswith('lines 1-2: "Zebra one. / Zebra two."; line 4: "Zebra three."')


def test_include_queued_off_leaves_sources_out(queued):
    space, index = queued
    configure(space, "include_queued: true", "include_queued: false")
    assert body(ask(index, "build box key exchange")) == PASSAGES
    assert not body(ask(index, "build box key", map=True)).endswith("Queued sources: 1 match")


def test_the_map_ranks_pages_and_sections_with_the_words_they_matched(queued):
    _, index = queued
    assert ask(index, "build box key", map=True) == """\
ask --map "build box key" (budget 2000, used 223)

pages/reference/ssh.md: SSH (reference, 3 claims, changed 2026-11-02)
  keywords: hosts, key, exchange, sha256, blue, curve25519, details, log
  - Key exchange (2 claims), matched: build, box, key
  - Keys (1 claim), matched: key
pages/reference/hosts.md: Hosts (reference, 4 claims, changed 2026-11-10)
  keywords: box, forge, vault, closet, connected, gbps, hall, mini
  - forge (1 claim), matched: build, box
  - Mini PCs (2 claims), matched: box
  - vault (1 claim), matched: box
pages/procedure/release.md: Release process (procedure, 3 claims, changed 2026-11-15)
  keywords: tag, changelog, ci, entry, laptop, main, steps, vx
  - Steps (3 claims), matched: build
pages/reference/projects/atlas.md: atlas (reference, 5 claims, changed 2026-11-26)
  keywords: deploys, order, timer, forge, duckdb, exports, happen, image
  - Deploys (2 claims), matched: build

Queued sources: 1 match"""


def test_the_map_shows_title_matches_on_the_page_line_and_stops_at_the_budget(basic):
    _, index = basic
    assert body(ask(index, "ssh yubikey", map=True)) == """\
pages/reference/ssh.md: SSH (reference, 3 claims, changed 2026-11-02), matched: ssh
  keywords: hosts, key, exchange, sha256, blue, curve25519, details, log
  - Keys (1 claim), matched: ssh, yubikey"""
    assert ask(index, "key box", map=True, budget=40) == 'ask --map "key box" (budget 40, used 14)\n\nMore: pages/reference/ssh.md, pages/reference/hosts.md'


def test_the_map_leaves_out_a_heading_with_nothing_under_it(basic):
    space, index = basic
    path = space.root / "pages/reference/ssh.md"
    path.write_text(path.read_text().replace("## Key exchange\n", "## Certificates\n\n## Key exchange\n"))
    space.repo.run("commit", "--quiet", "--all", "--message", "An empty heading")
    found = body(ask(index, "certificates yubikey", map=True))
    assert "  - Keys (1 claim), matched: yubikey" in found and "Certificates" not in found


def test_a_page_is_fetched_whole_or_cut_at_the_budget(basic):
    space, index = basic
    text = (space.root / "pages" / "reference" / "ssh.md").read_text().rstrip("\n")
    head = "pages/reference/ssh.md: SSH (reference, 3 claims, changed 2026-11-02)"
    assert ask(index, page="pages/reference/ssh.md") == f"ask --page pages/reference/ssh.md (budget 2000, used {tokens(head + chr(10) * 2 + text)})\n\n{head}\n\n{text}"
    shown = "\n".join(text.split("\n")[:8])
    assert ask(index, page="pages/reference/ssh.md", budget=60) == (
        f"ask --page pages/reference/ssh.md (budget 60, used 59)\n\n{head}\n\n{shown}\n\nMore: lines 10-19 not shown; ask with a larger budget."
    )


def test_a_raw_source_is_fetched_with_its_origin(queued):
    _, index = queued
    applied = ask(index, page="raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md")
    assert body(applied).startswith("raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md (claude-code auto-memory, applied, received 2026-11-26)\n\n---\nname: atlas-deploy\n")
    fetched = f"{QUEUED_PATH} (mcp, queued, received 2026-12-12)\n\n{QUEUED.rstrip()}"
    assert ask(index, page=QUEUED_PATH) == f"ask --page {QUEUED_PATH} (budget 2000, used {tokens(fetched)})\n\n{fetched}"
    assert body(ask(index, page=QUEUED_PATH, budget=30)) == f"{QUEUED_PATH} (mcp, queued, received 2026-12-12)\n\nMore: lines 1-5 not shown; ask with a larger budget."


def test_no_matches(basic):
    _, index = basic
    for query in ("zebra", "the and of", "!!!"):
        assert body(ask(index, query)) == "No matches."
        assert body(ask(index, query, map=True)) == "No matches."


def test_bad_requests(basic):
    _, index = basic
    with pytest.raises(AskError, match="space basic has no page or source pages/reference/nope.md"):
        ask(index, page="pages/reference/nope.md")
    with pytest.raises(AskError, match="a page or a query"):
        ask(index, "ssh", page="pages/reference/ssh.md")
    for budget in (0, 100_001, True, 2.5):
        with pytest.raises(AskError, match="budget must be a whole number from 1 to 100000"):
            ask(index, "ssh", budget=budget)


def test_turning_the_map_off(basic):
    space, index = basic
    path = space.root / "pages" / "reference" / "ssh.md"
    path.write_text(path.read_text().replace("title: SSH\n", "title: SSH\nkeywords: [remote access]\n"))
    configure(space, "  enabled: true", "  enabled: false")
    assert body(ask(index)) == f"{RULES}\n\n{MAP_OFF}"
    assert answer(index).found == 3
    assert body(ask(index, "ssh", map=True)) == MAP_OFF
    assert body(ask(index, "build box key exchange")) == PASSAGES
    assert summary(index) is None
    with index.reading() as snapshot:
        assert snapshot.con.execute("SELECT DISTINCT source FROM keyword").fetchall() == []


def test_fewer_keywords(basic):
    space, index = basic
    configure(space, "keywords: 8", "keywords: 2")
    assert "pages/reference/ssh.md: SSH (reference, 3 claims, changed 2026-11-02)\n  keywords: hosts, key\n  - Keys (1 claim), keywords: blue, logins\n" in ask(index)


def test_frontmatter_keywords_come_first_and_count_extra(basic):
    space, index = basic
    path = space.root / "pages" / "status" / "backups.md"
    path.write_text(path.read_text().replace("title: Backups\n", "title: Backups\nkeywords: [disaster recovery]\n"))
    space.repo.run("commit", "--quiet", "--all", "--message", "keywords")
    assert "  keywords: disaster recovery, restore, test, bucket," in ask(index)
    assert body(ask(index, "recovery")).startswith("## pages/status/backups.md: Backups (status)\n### Schedule\n")


def test_the_summary_names_the_largest_folders(basic):
    space, index = basic
    assert summary(index) == (
        "basic: Personal knowledge: home systems, projects, and how I work. Largest folders: "
        "pages/reference/ (3 pages), pages/policy/ (1 page), pages/procedure/ (1 page), pages/reference/projects/ (1 page), pages/status/ (1 page)."
    )
    configure(space, "summary: true", "summary: false")
    assert summary(index) is None


def test_an_empty_space(space):
    index = Index(space)
    contents = "me: Personal knowledge: facts, decisions, preferences, procedures, and status.\n0 pages, 0 claims"
    assert ask(index) == f"ask (budget 2000, used {tokens(contents)})\n\n{contents}"
    assert body(ask(index, "anything")) == "No matches."
    assert summary(index) == "me: Personal knowledge: facts, decisions, preferences, procedures, and status."


def memory_origin(path: str, previous: str | None = None, **fields) -> dict:
    return {"preset": "claude-code", "label": "auto-memory", "path": path, "previous": previous, **fields}


HOSTS = "---\nname: hosts\ndescription: Build hosts\n---\n\nThe build box is an arm64 machine.\n"
HOSTS_PATH = "~/.claude/projects/p/memory/hosts.md"
LONG = "# Notes\n\n" + "A long line about the NAS pool and its scrubs. " * 5 + "\n"
FOLDED = "---\nname: folded\ndescription: >-\n  Spread over\n  two lines\n---\n\nThe body comes first here.\n"


def test_the_map_lists_queued_sources_newest_first(space):
    index = Index(space)
    wifi = intake.tell(space, "The guest Wi-Fi network is called Larkspur.\n", channel="cli", now=NOW)["source"]
    hosts = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW.replace(hour=10))["source"]
    notes = intake.tell(space, LONG, channel="mcp", now=NOW.replace(hour=11))["source"]
    listed = body(ask(index)).split("\n\n")
    assert listed[0].endswith("0 pages, 0 claims, 3 queued sources")
    notes_line = f'- {notes} (mcp, queued, received 2026-12-12): "# Notes"'
    hosts_line = f'- {hosts} (claude-code auto-memory, queued, received 2026-12-12): "Build hosts"'
    wifi_line = f'- {wifi} (cli, queued, received 2026-12-12): "The guest Wi-Fi network is called Larkspur."'
    assert listed[1] == "\n".join(["## Queued sources", notes_line, hosts_line, wifi_line])
    full = tokens(body(ask(index)))
    fewer = body(ask(index, budget=full - 1)).split("\n\n")[1].split("\n")
    assert fewer == ["## Queued sources", notes_line, hosts_line, "More: 1 more queued source, from cli (1)"]
    head = tokens(listed[0])
    assert body(ask(index, budget=head)) == listed[0]


def test_the_map_counts_sources_it_cant_list_by_source(space):
    index = Index(space)
    for number in range(10):
        origin = memory_origin(f"~/notes/f{number}/n.md")
        intake.tell(space, f"Note number {number} about folder {number}.\n", channel="vacuum", origin=origin, now=NOW)
    intake.tell(space, "One more note from the shell.\n", channel="cli", now=NOW)
    intake.tell(space, "Another note from the shell.\n", channel="cli", now=NOW)
    head = body(ask(index)).split("\n\n")[0]
    expected = (
        f"{head}\n\n## Queued sources\nMore: 12 more queued sources, from cli (2), ~/notes/f0 (1), ~/notes/f1 (1), ~/notes/f2 (1), "
        "~/notes/f3 (1), ~/notes/f4 (1), ~/notes/f5 (1), ~/notes/f6 (1), and 3 other sources"
    )
    assert body(ask(index, budget=tokens(expected))) == expected


def test_the_map_lists_only_the_latest_version_and_clips_long_lines(space):
    index = Index(space)
    first = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW)["source"]
    renamed = HOSTS.replace("Build hosts", "Build hosts and their sizes")
    second = intake.tell(space, renamed, channel="vacuum", origin=memory_origin(HOSTS_PATH, first), now=NOW)["source"]
    folded = intake.tell(space, FOLDED, channel="cli", now=NOW)["source"]
    plain = intake.tell(space, "A long line about the NAS pool and its scrubs. " * 5, channel="cli", now=NOW)["source"]
    listed = body(ask(index))
    assert f'- {folded} (cli, queued, received 2026-12-12): "The body comes first here."' in listed
    assert first not in listed
    assert f'- {second} (claude-code auto-memory, queued, received 2026-12-12): "Build hosts and their sizes"' in listed
    (line,) = [line for line in listed.split("\n") if line.startswith(f"- {plain} ")]
    quoted = line.split(": ", 1)[1]
    assert len(quoted) == 122 and quoted.endswith('..."')


def test_a_deletion_record_hides_the_file_and_itself(space):
    index = Index(space)
    kept = intake.tell(space, "The guest network is called Larkspur.\n", channel="cli", now=NOW)["source"]
    hosts = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW)["source"]
    gone = f"No longer at its source: {HOSTS_PATH}\n"
    deleted = memory_origin(HOSTS_PATH, hosts, deleted=True)
    record = intake.tell(space, gone, channel="vacuum", media_type="text/plain", origin=deleted, now=NOW)["source"]
    listed = body(ask(index))
    assert listed.split("\n\n")[0].endswith("0 pages, 0 claims, 1 queued source")
    assert kept in listed and hosts not in listed and record not in listed
    assert body(ask(index, "arm64 build box")) == "No matches."
    assert body(ask(index, "longer source")) == "No matches."
    assert "arm64" in ask(index, page=hosts) and "No longer at its source" in ask(index, page=record)


def test_the_map_counts_unlisted_sources_by_project(space):
    index = Index(space)
    for number in range(6):
        origin = memory_origin(f"~/.claude/projects/-Users-me-delta/memory/n{number}.md", project="-Users-me-delta")
        intake.tell(space, f"Delta note number {number}.\n", channel="vacuum", origin=origin, now=NOW)
    origin = memory_origin("~/.claude/projects/-Users-me-kappa/memory/p.md", project="-Users-me-kappa")
    intake.tell(space, "A note about kappa.\n", channel="vacuum", origin=origin, now=NOW)
    head = body(ask(index)).split("\n\n")[0]
    expected = f"{head}\n\n## Queued sources\nMore: 7 more queued sources, from -Users-me-delta (6), -Users-me-kappa (1)"
    assert body(ask(index, budget=tokens(expected))) == expected


def test_a_keyword_match_counts_double(space):
    index = Index(space)
    pages = {
        "pages/reference/a.md": "---\ntitle: A\nkeywords: [zeta, alpha, beta, gamma]\n---\n# A\n\n- Alpha fact.[^k111111]\n\n[^k111111]: raw/x.md#L1\n",
        "pages/reference/b.md": "---\ntitle: B\n---\n# B\n\n- Zeta matters here.[^k222222]\n\n[^k222222]: raw/x.md#L1\n",
    }
    for path, text in pages.items():
        (space.root / path).parent.mkdir(parents=True, exist_ok=True)
        (space.root / path).write_text(text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "pages")
    assert body(ask(index, "zeta")).startswith("## pages/reference/a.md: A (reference)\n- Alpha fact.")


def test_page_keywords_count_toward_min_terms(space):
    index = Index(space)
    pages = {
        "pages/reference/a.md": "---\ntitle: A\nkeywords: [garbage, pickup]\n---\n# A\n\n- Bins go out Tuesday.[^k111111]\n- The fence is cedar.[^k222222]\n\n"
        "[^k111111]: raw/x.md#L1\n[^k222222]: raw/x.md#L1\n",
        "pages/reference/b.md": "---\ntitle: Garbage\n---\n# Garbage\n\n- Garbage bags are in the shed.[^k333333]\n\n[^k333333]: raw/x.md#L1\n",
    }
    for path, text in pages.items():
        (space.root / path).parent.mkdir(parents=True, exist_ok=True)
        (space.root / path).write_text(text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "pages")

    def shown(query, min_terms):
        return {item.claim_id for item in answer(index, query, min_terms=min_terms).shown}

    # One word from the keywords and one from the claim, then both from the keywords, then only one word at all.
    assert shown("garbage on Tuesday", 2) == {"k111111"}
    assert shown("garbage pickup", 2) == {"k111111", "k222222"}
    assert shown("garbage truck", 2) == set()
    assert shown("garbage pickup on Tuesday", 3) == {"k111111"}


def test_a_lone_word_counts_only_for_what_a_page_is_about(space):
    index = Index(space)
    pages = {
        "pages/reference/kiln.md": "---\ntitle: Kiln\nkeywords: [pottery]\n---\n# Kiln\n\n- The door sticks.[^k111111]\n\n[^k111111]: raw/x.md#L1\n",
        "pages/reference/shed.md": "---\ntitle: Shed\n---\n# Shed\n\n- It's a good place to order clay for the kiln, so don't move it.[^k222222]\n\n[^k222222]: raw/x.md#L1\n",
    }
    for path, text in pages.items():
        (space.root / path).parent.mkdir(parents=True, exist_ok=True)
        (space.root / path).write_text(text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "pages")

    def shown(query, min_terms=2):
        return {item.claim_id for item in answer(index, query, min_terms=min_terms).shown}

    for query in ("thanks, looks good", "yes, in that order", "I don't want that", "don't move", "yes"):
        assert shown(query) == set(), query
    assert shown("what about the kiln?") == shown("pottery") == {"k111111"}
    assert shown("good clay") == {"k222222"}
    assert shown("good", 1) == {"k222222"} and shown("don't", 1) == set()


def test_titles_and_headings_count_toward_min_terms(space):
    index = Index(space)
    text = (
        "---\ntitle: Garden\n---\n# Garden\n\n## Watering\n\n- Mornings only.[^k111111]\n\n### Tomatoes\n\n- Twice a week.[^k222222]\n\n"
        "## Tools\n\n- The rake is in the shed.[^k333333]\n\n[^k111111]: raw/x.md#L1\n[^k222222]: raw/x.md#L1\n[^k333333]: raw/x.md#L1\n"
    )
    path = space.root / "pages/reference/garden.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "pages")

    def shown(query):
        return {item.claim_id for item in answer(index, query, min_terms=2).shown}

    # The title and a word of the claim, the title and a heading, an enclosing heading and its own, then one word at all.
    assert shown("garden rake") == {"k333333"}
    assert shown("watering the garden") == {"k111111", "k222222"}
    assert shown("watering tomatoes") == {"k222222"}
    assert shown("garden furniture") == set()


def test_a_query_lists_the_items_it_shows_best_first(basic):
    _, index = basic
    found = answer(index, "build box key exchange")
    ids = [item.claim_id for item in found.shown]
    assert sorted(ids) == sorted(re.findall(r"\[(k[0-9a-z]{6}),", found.text))
    assert [item.score for item in found.shown] == sorted((item.score for item in found.shown), reverse=True)
    assert ids[0] == "kp2r8tc" and ids != [item for item in re.findall(r"\[(k[0-9a-z]{6}),", found.text)]
    cut = answer(index, "build box key exchange", budget=90)
    assert [item.claim_id for item in cut.shown] == ["kp2r8tc"] and cut.found == found.found
    for other in (answer(index, page="pages/reference/ssh.md"), answer(index, "build box", map=True), answer(index, "zebra")):
        assert other.shown == ()


def test_shown_sources_name_their_raw_path_and_line(queued):
    _, index = queued
    sources = [item for item in answer(index, "build box key").shown if item.kind == "source"]
    assert sources and {item.raw_path for item in sources} == {QUEUED_PATH}
    assert {item.line for item in sources} <= {1, 2, 5} and all(item.claim_id is None for item in sources)


def applied(space, text: str, *operations: dict) -> None:
    """Distills text with these operations, under a policy that applies everything."""
    (space.root / ".knowr" / "approvals.yaml").write_text("version: 0\ndefaults:\n  action: auto\n")
    space.repo.run("commit", "--quiet", "-am", "apply everything")
    receipt = intake.tell(space, text, channel="mcp", now=NOW)
    index, sheets = Index(space), Worksheets()
    try:
        sheet = distill.worksheet(index, sheets, receipt["change"])
        payload = {"schema": "knowr.operations/0", "worksheet": sheet.id, "summary": "Changes", "operations": list(operations), "skipped": []}
        result = distill.submit(space, index, sheets, sheet.id, payload)
        assert result["status"] == "applied", result.get("problems")
    finally:
        index.close()


def test_replaced_and_removed_claims_stay_out(basic):
    space, index = basic
    new = "The build box uses mlkem768x25519-sha256 for key exchange."
    applied(
        space,
        "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\nnuc1 was given away.\n",
        {"op": "replace_claim", "claim": "kp2r8tc", "text": new, "sources": [{"source": "s1", "from": 1, "to": 2}], "reason": "The key exchange changed.", "valid_from": "2026-12-12"},
        {"op": "remove_claim", "claim": "kr8n2vd", "sources": [{"source": "s1", "from": 3, "to": 3}], "reason": "nuc1 was given away."},
    )
    found = answer(index, "build box key exchange nuc1 spare test")
    ids = {item.claim_id for item in found.shown}
    assert not ids & {"kp2r8tc", "kr8n2vd"} and new in found.text
    assert "curve25519-sha256 for key exchange" not in found.text and "nuc1 is a spare render box" not in found.text


def test_a_dispute_shows_both_sides_tagged_with_each_other(basic):
    space, index = basic
    rival = "The build box uses sntrup761x25519-sha512 for key exchange."
    applied(
        space,
        rival + "\n",
        {"op": "flag_conflict", "claims": ["kp2r8tc"], "text": rival, "sources": [{"source": "s1", "from": 1, "to": 1}], "note": "Says another algorithm."},
    )
    found = answer(index, "build box key exchange")
    [other] = [item.claim_id for item in found.shown if item.text == rival]
    assert "kp2r8tc" in {item.claim_id for item in found.shown}
    assert f"disputed with {other}]" in found.text and "disputed with kp2r8tc]" in found.text


@pytest.fixture
def library(fixture_space):
    return Index(fixture_space("library"))


def first(index, query, folder=None):
    return answer(index, query, folder=folder).shown[0].text


def test_the_sessions_project_ranks_first_without_adding_or_hiding_anything(library):
    query = "How often do the pinned dependencies get updates?"
    assert first(library, query, "/home/alice/src/atlas").startswith("atlas")
    assert first(library, query, "/home/alice/src/beacon").startswith("beacon")
    assert first(library, query, "/home/alice/src/beacon/web/api").startswith("beacon")
    plain, favored = answer(library, query), answer(library, query, folder="/home/alice/src/beacon")
    assert {item.claim_id for item in plain.shown} == {item.claim_id for item in favored.shown} and plain.found == favored.found


def test_a_prompt_that_names_another_project_isnt_favored(library):
    query = "Does beacon run its CI on Actions?"
    assert answer(library, query, folder="/home/alice/src/atlas").text == answer(library, query).text


def test_a_page_belongs_to_the_folder_it_is_named_for(library):
    from knowr import projects

    with library.reading() as snapshot:
        find = lambda folder: projects.find([snapshot.con], folder)[0]
        assert find("/srv/home_network").pages == {"pages/reference/home-network.md"}
        assert find("/srv/backups/scripts").name == "backups"
        assert find("/srv/network").pages == {"pages/reference/home-network.md"}
        assert find("/srv/network/scripts") is None
        assert find("/srv/elsewhere") is None and find("/") is None


def test_a_folder_with_nothing_of_its_own_changes_nothing(library):
    for query in ("How do deploys work?", None):
        assert answer(library, query, folder="/srv/elsewhere").text == answer(library, query).text


def test_a_short_map_lists_the_projects_pages_before_folders(library):
    text = answer(library, budget=700, folder="/home/alice/src/atlas").text
    assert "Pages about atlas, the project this session is in:\npages/reference/ci.md: CI" in text
    assert "Pages about" not in answer(library, budget=700).text
    assert tokens(body(text)) <= 700


@pytest.mark.parametrize("extra", [{"page": "pages/reference/ci.md"}, {"query": "ci", "map": True}, {"as_of": "2026-12-10"}])
def test_folder_works_only_with_a_query_or_alone(library, extra):
    with pytest.raises(AskError, match="folder works with a query, or alone"):
        answer(library, folder="/srv", **extra)
    with pytest.raises(AskError, match="must be an absolute path"):
        answer(library, "ci", folder="srv")


def test_a_projects_own_rules_come_first_in_its_sessions(basic):
    space, index = basic
    text = (space.root / "pages/reference/ssh.md").read_text()
    for name, rule, claim_id in (("orchard", "Prune the trees in winter.", "k111111"), ("press", "Clean the press daily.", "k222222")):
        body_text = f"---\ntitle: {name.title()}\n---\n\n## Rules\n\n- {rule}[^{claim_id}]\n\n[^{claim_id}]: {re.search(r'raw/[^ |]+', text).group(0)}\n"
        (space.root / f"pages/reference/{name}.md").write_text(body_text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "projects")
    inside = answer(index, folder="/home/alice/src/orchard").text
    assert PROJECT_RULES_HEAD in inside
    assert inside.index("Prune the trees") < inside.index("Commit messages start")
    assert "- Clean the press daily." not in inside
    assert "- Prune the trees in winter." not in answer(index).text
