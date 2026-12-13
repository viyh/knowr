from datetime import datetime

import pytest

from knowr import intake
from knowr.ask import MAP_OFF, AskError, ask, summary, tokens
from knowr.index import Index

NOW = datetime.fromisoformat("2026-12-12T09:30:00+00:00")
PENDING = "Rotated the build box host key today.\nKEX is now mlkem768x25519-sha256.\n\nUnrelated line.\nThe build box key is in the safe.\n"
PENDING_PATH = "raw/2026/12/2026-12-12-rotated-the-build-box-host-key-today-b546c68f.md"


@pytest.fixture
def basic(fixture_space):
    space = fixture_space("basic")
    return space, Index(space)


@pytest.fixture
def pending(basic):
    space, index = basic
    intake.tell(space, PENDING, channel="mcp", now=NOW)
    return space, index


def configure(space, old, new):
    """Changes the space's config on main, as a person would."""
    path = space.root / ".knowr" / "config.yaml"
    path.write_text(path.read_text().replace(old, new))
    space.repo.run("commit", "--quiet", "--all", "--message", "config")


def body(answer):
    return answer.split("\n\n", 1)[1]


CONTENTS = """\
ask (budget 2000, used 609)

basic: Personal knowledge: home systems, projects, and how I work.
7 pages, 22 claims

pages/ (3 pages, 9 claims, changed 2026-11-10)
pages/home-network.md: Home network (knowledge, 2 claims, changed 2026-11-10)
  keywords: router, dns, lan, openwrt, served, unbound, runs
  - Router (1 claim), keywords: openwrt, runs
  - DNS (1 claim), keywords: lan, served, unbound, router
pages/hosts.md: Hosts (knowledge, 4 claims, changed 2026-11-10)
  keywords: box, forge, vault, assistant, closet, connected, gbps, hall
  - forge (1 claim), keywords: closet, hall, ubuntu, server, box, build
  - vault (1 claim), keywords: connected, gbps, truenas, box
  - Raspberry Pis (2 claims), keywords: assistant, home, pi4, pi5, spare, test, box, runs
pages/ssh.md: SSH (knowledge, 3 claims, changed 2026-11-02)
  keywords: key, hosts, exchange, sha256, curve25519, details, ecdsa, keychain
  - Keys (1 claim), keywords: ecdsa, keychain, logins, macos, ssh
  - Key exchange (2 claims), keywords: sha256, curve25519, mlkem768x25519, prefer, supports, server, hosts, box

pages/policy/ (1 page, 3 claims, changed 2026-11-20)
pages/policy/writing.md: Writing rules (policy, 3 claims, changed 2026-11-20)
  keywords: commit, comma, conventional, dashes, docs, em, lists, messages
  - Style (3 claims), keywords: commit, comma, conventional, dashes, docs, em, lists, messages

pages/process/ (1 page, 3 claims, changed 2026-11-15)
pages/process/release.md: Release process (process, 3 claims, changed 2026-11-15)
  keywords: tag, projects, changelog, docker, entry, main, steps, team
  - Steps (3 claims), keywords: release, tag, changelog, docker, entry, main, vx, host

pages/projects/ (1 page, 5 claims, changed 2026-11-26)
pages/projects/atlas.md: atlas (knowledge, 5 claims, changed 2026-11-26)
  keywords: deploys, order, timer, forge, duckdb, exports, happen, image
  - Schedule (1 claim), keywords: duckdb, loads, night, orders, atlas
  - Runtime (2 claims), keywords: atlas, python, repo, systemd, uv, timer, forge, runs
  - Deploys (2 claims), keywords: atlas, happen, image, restarts, weekdays, timer, forge, builds

pages/status/ (1 page, 2 claims, changed 2026-12-01)
pages/status/backups.md: Backups (status, 2 claims, changed 2026-12-01)
  keywords: restore, test, bucket, nightly, offsite, passed, schedule, vault
  - Schedule (1 claim), keywords: backups, bucket, nightly, offsite, vault, run
  - Restore tests (1 claim), keywords: passed"""

FOLDERS = """\
basic: Personal knowledge: home systems, projects, and how I work.
7 pages, 22 claims

pages/ (3 pages, 9 claims, changed 2026-11-10)
pages/policy/ (1 page, 3 claims, changed 2026-11-20)
pages/process/ (1 page, 3 claims, changed 2026-11-15)
pages/projects/ (1 page, 5 claims, changed 2026-11-26)
pages/status/ (1 page, 2 claims, changed 2026-12-01)"""

PASSAGES = """\
## pages/ssh.md: SSH (knowledge)
### Keys
- SSH logins use an ECDSA P-384 key from the macOS keychain. [k3m8q2d, reviewed, recorded 2026-11-02]
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]
- All other hosts prefer mlkem768x25519-sha256 when the server supports it. [k5h2w8e, agent, recorded 2026-11-02]

## pages/hosts.md: Hosts (knowledge)
### forge
- forge is the build box, an Ubuntu 24.04 server in the hall closet. [kf9a3c7, reviewed, recorded 2026-11-02]
### vault
- vault is a TrueNAS box connected at 10 Gbps. [kn6t4hw, agent, recorded 2026-11-10]
### Raspberry Pis
- pi4 is a spare test box. [kr8n2vd, agent, recorded 2026-11-10]

## pages/process/release.md: Release process (process)
### Steps
- Release builds run in Docker, never on the host. [kx5d8gq, reviewed, recorded 2026-11-15]

## pages/projects/atlas.md: atlas (knowledge)
### Deploys
- atlas deploys with `just deploy`, which builds the image and restarts the timer on forge. [kj4b8sw, reviewed, recorded 2026-11-26]"""


def test_no_query_gives_the_table_of_contents(basic):
    _, index = basic
    assert ask(index) == CONTENTS


def test_the_table_of_contents_drops_sections_then_pages_to_fit(basic):
    _, index = basic
    without_sections = "\n".join(line for line in body(CONTENTS).split("\n") if not line.startswith("  - "))
    assert ask(index, budget=400) == f"ask (budget 400, used {tokens(without_sections)})\n\n{without_sections}"
    assert ask(index, budget=150) == f"ask (budget 150, used 87)\n\n{FOLDERS}"
    folders = FOLDERS.split("\n")
    assert ask(index, budget=60) == "ask (budget 60, used 51)\n\n" + "\n".join(folders[:5]) + "\n\nMore: 3 folders"


def test_passages_are_grouped_by_page_with_strength_and_dates(basic):
    _, index = basic
    assert ask(index, "build box key exchange") == f'ask "build box key exchange" (budget 2000, used {tokens(PASSAGES)})\n\n{PASSAGES}'


def test_passages_stop_at_the_budget_and_list_the_rest(basic):
    _, index = basic
    assert ask(index, "build box key exchange", budget=80) == """\
ask "build box key exchange" (budget 80, used 70)

## pages/ssh.md: SSH (knowledge)
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]

More: pages/ssh.md (2 more matches), pages/hosts.md (3 matches), pages/process/release.md (1 match), pages/projects/atlas.md (1 match)"""


def test_a_title_match_brings_in_the_page_and_its_uncited_text(basic):
    _, index = basic
    assert ask(index, "atlas  deploys\n") == """\
ask "atlas deploys" (budget 2000, used 158)

## pages/projects/atlas.md: atlas (knowledge)
A side project that turns order exports into a small warehouse.
### Schedule
- atlas loads orders into DuckDB every night at 01:00. [ka7m5qe, agent, recorded 2026-11-25]
### Runtime
- atlas runs on forge under a systemd timer. [kg3x9wd, agent, recorded 2026-11-25]
- The atlas repo uses uv with Python 3.13. [ky2f6vb, agent, recorded 2026-11-25]
### Deploys
- atlas deploys with `just deploy`, which builds the image and restarts the timer on forge. [kj4b8sw, reviewed, recorded 2026-11-26]
- atlas deploys happen only on weekdays before 16:00. [kh7n3pz, reviewed, recorded 2026-11-26]"""


def test_valid_dates_show_instead_of_the_recorded_date(basic):
    _, index = basic
    assert "- LAN DNS is served by Unbound on the router. [kd2k9mz, agent, from 2026-11-10]" in ask(index, "unbound")


def test_unreviewed_inputs_follow_in_their_own_section(pending):
    _, index = pending
    inputs = (
        "## Unreviewed inputs\n"
        f'- {PENDING_PATH} (mcp, pending, received 2026-12-12), line 1: "Rotated the build box host key today."; '
        'line 5: "The build box key is in the safe."'
    )
    expected = f"{PASSAGES}\n\n{inputs}"
    assert ask(index, "build box key exchange") == f'ask "build box key exchange" (budget 2000, used {tokens(expected)})\n\n{expected}'
    assert ask(index, "build box key exchange", budget=120) == """\
ask "build box key exchange" (budget 120, used 106)

## pages/ssh.md: SSH (knowledge)
### Key exchange
- The build box uses curve25519-sha256 for key exchange. [kp2r8tc, agent, recorded 2026-11-02]
- All other hosts prefer mlkem768x25519-sha256 when the server supports it. [k5h2w8e, agent, recorded 2026-11-02]

More: unreviewed inputs (2 matches), pages/ssh.md (1 more match), pages/hosts.md (3 matches), pages/process/release.md (1 match), pages/projects/atlas.md (1 match)"""
    assert "7 pages, 22 claims, 1 unreviewed input\n" in ask(index)


def test_contiguous_input_lines_are_shown_as_a_range(basic):
    space, index = basic
    intake.tell(space, "Zebra one.\nZebra two.\nCalm.\nZebra three.\n", channel="cli", now=NOW)
    assert body(ask(index, "zebra")).endswith('lines 1-2: "Zebra one. / Zebra two."; line 4: "Zebra three."')


def test_include_pending_off_leaves_inputs_out(pending):
    space, index = pending
    configure(space, "include_pending: true", "include_pending: false")
    assert body(ask(index, "build box key exchange")) == PASSAGES
    assert not body(ask(index, "build box key", map=True)).endswith("Unreviewed inputs: 1 match")


def test_the_map_ranks_pages_and_sections_with_the_words_they_matched(pending):
    _, index = pending
    assert ask(index, "build box key", map=True) == """\
ask --map "build box key" (budget 2000, used 221)

pages/ssh.md: SSH (knowledge, 3 claims, changed 2026-11-02)
  keywords: key, hosts, exchange, sha256, curve25519, details, ecdsa, keychain
  - Key exchange (2 claims), matched: build, box, key
  - Keys (1 claim), matched: key
pages/hosts.md: Hosts (knowledge, 4 claims, changed 2026-11-10)
  keywords: box, forge, vault, assistant, closet, connected, gbps, hall
  - forge (1 claim), matched: build, box
  - Raspberry Pis (2 claims), matched: box
  - vault (1 claim), matched: box
pages/process/release.md: Release process (process, 3 claims, changed 2026-11-15)
  keywords: tag, projects, changelog, docker, entry, main, steps, team
  - Steps (3 claims), matched: build
pages/projects/atlas.md: atlas (knowledge, 5 claims, changed 2026-11-26)
  keywords: deploys, order, timer, forge, duckdb, exports, happen, image
  - Deploys (2 claims), matched: build

Unreviewed inputs: 1 match"""


def test_the_map_shows_title_matches_on_the_page_line_and_stops_at_the_budget(basic):
    _, index = basic
    assert body(ask(index, "ssh keychain", map=True)) == """\
pages/ssh.md: SSH (knowledge, 3 claims, changed 2026-11-02), matched: ssh
  keywords: key, hosts, exchange, sha256, curve25519, details, ecdsa, keychain
  - Keys (1 claim), matched: ssh, keychain"""
    assert ask(index, "key box", map=True, budget=40) == 'ask --map "key box" (budget 40, used 9)\n\nMore: pages/ssh.md, pages/hosts.md'


def test_a_page_is_fetched_whole_or_cut_at_the_budget(basic):
    space, index = basic
    text = (space.root / "pages" / "ssh.md").read_text().rstrip("\n")
    head = "pages/ssh.md: SSH (knowledge, 3 claims, changed 2026-11-02)"
    assert ask(index, page="pages/ssh.md") == f"ask --page pages/ssh.md (budget 2000, used {tokens(head + chr(10) * 2 + text)})\n\n{head}\n\n{text}"
    shown = "\n".join(text.split("\n")[:9])
    assert ask(index, page="pages/ssh.md", budget=60) == (
        f"ask --page pages/ssh.md (budget 60, used 60)\n\n{head}\n\n{shown}\n\nMore: lines 11-20 not shown; ask with a larger budget."
    )


def test_a_raw_input_is_fetched_with_its_origin(pending):
    _, index = pending
    merged = ask(index, page="raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md")
    assert body(merged).startswith("raw/2026/11/2026-11-26-atlas-deploy-5497a2a3.md (claude-code auto-memory, merged, received 2026-11-26)\n\n---\nname: atlas-deploy\n")
    fetched = f"{PENDING_PATH} (mcp, pending, received 2026-12-12)\n\n{PENDING.rstrip()}"
    assert ask(index, page=PENDING_PATH) == f"ask --page {PENDING_PATH} (budget 2000, used {tokens(fetched)})\n\n{fetched}"
    assert body(ask(index, page=PENDING_PATH, budget=30)) == f"{PENDING_PATH} (mcp, pending, received 2026-12-12)\n\nMore: lines 1-5 not shown; ask with a larger budget."


def test_no_matches(basic):
    _, index = basic
    for query in ("zebra", "the and of", "!!!"):
        assert body(ask(index, query)) == "No matches."
        assert body(ask(index, query, map=True)) == "No matches."


def test_bad_requests(basic):
    _, index = basic
    with pytest.raises(AskError, match="space basic has no page or input pages/nope.md"):
        ask(index, page="pages/nope.md")
    with pytest.raises(AskError, match="a page or a query"):
        ask(index, "ssh", page="pages/ssh.md")
    for budget in (0, 100_001, True, 2.5):
        with pytest.raises(AskError, match="budget must be a whole number from 1 to 100000"):
            ask(index, "ssh", budget=budget)


def test_turning_the_map_off(basic):
    space, index = basic
    path = space.root / "pages" / "ssh.md"
    path.write_text(path.read_text().replace("title: SSH\n", "title: SSH\nkeywords: [remote access]\n"))
    configure(space, "  enabled: true", "  enabled: false")
    assert body(ask(index)) == MAP_OFF
    assert body(ask(index, "ssh", map=True)) == MAP_OFF
    assert body(ask(index, "build box key exchange")) == PASSAGES
    assert summary(index) is None
    with index.reading() as snapshot:
        assert snapshot.con.execute("SELECT DISTINCT source FROM keyword").fetchall() == []


def test_fewer_keywords(basic):
    space, index = basic
    configure(space, "keywords: 8", "keywords: 2")
    assert "pages/ssh.md: SSH (knowledge, 3 claims, changed 2026-11-02)\n  keywords: key, hosts\n  - Keys (1 claim), keywords: ecdsa, keychain\n" in ask(index)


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
        "pages/ (3 pages), pages/policy/ (1 page), pages/process/ (1 page), pages/projects/ (1 page), pages/status/ (1 page)."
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
    return {"tool": "claude-code", "source": "auto-memory", "path": path, "previous": previous, **fields}


HOSTS = "---\nname: hosts\ndescription: Build hosts\n---\n\nThe build box is an arm64 machine.\n"
HOSTS_PATH = "~/.claude/projects/p/memory/hosts.md"
LONG = "# Notes\n\n" + "A long line about the NAS pool and its scrubs. " * 5 + "\n"
FOLDED = "---\nname: folded\ndescription: >-\n  Spread over\n  two lines\n---\n\nThe body comes first here.\n"


def test_the_map_lists_unreviewed_inputs_newest_first(space):
    index = Index(space)
    wifi = intake.tell(space, "The guest Wi-Fi network is called Larkspur.\n", channel="cli", now=NOW)["input"]
    hosts = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW.replace(hour=10))["input"]
    notes = intake.tell(space, LONG, channel="mcp", now=NOW.replace(hour=11))["input"]
    listed = body(ask(index)).split("\n\n")
    assert listed[0].endswith("0 pages, 0 claims, 3 unreviewed inputs")
    notes_line = f'- {notes} (mcp, pending, received 2026-12-12): "# Notes"'
    hosts_line = f'- {hosts} (claude-code auto-memory, pending, received 2026-12-12): "Build hosts"'
    wifi_line = f'- {wifi} (cli, pending, received 2026-12-12): "The guest Wi-Fi network is called Larkspur."'
    assert listed[1] == "\n".join(["## Unreviewed inputs", notes_line, hosts_line, wifi_line])
    full = tokens(body(ask(index)))
    fewer = body(ask(index, budget=full - 1)).split("\n\n")[1].split("\n")
    assert fewer == ["## Unreviewed inputs", notes_line, hosts_line, "More: 1 more unreviewed input, from cli (1)"]
    head = tokens(listed[0])
    assert body(ask(index, budget=head)) == listed[0]


def test_the_map_counts_inputs_it_cant_list_by_source(space):
    index = Index(space)
    for number in range(10):
        origin = memory_origin(f"~/notes/f{number}/n.md")
        intake.tell(space, f"Note number {number} about folder {number}.\n", channel="vacuum", origin=origin, now=NOW)
    intake.tell(space, "One more note from the shell.\n", channel="cli", now=NOW)
    intake.tell(space, "Another note from the shell.\n", channel="cli", now=NOW)
    head = body(ask(index)).split("\n\n")[0]
    expected = (
        f"{head}\n\n## Unreviewed inputs\nMore: 12 more unreviewed inputs, from cli (2), ~/notes/f0 (1), ~/notes/f1 (1), ~/notes/f2 (1), "
        "~/notes/f3 (1), ~/notes/f4 (1), ~/notes/f5 (1), ~/notes/f6 (1), and 3 other sources"
    )
    assert body(ask(index, budget=tokens(expected))) == expected


def test_the_map_lists_only_the_latest_version_and_clips_long_lines(space):
    index = Index(space)
    first = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW)["input"]
    renamed = HOSTS.replace("Build hosts", "Build hosts and their sizes")
    second = intake.tell(space, renamed, channel="vacuum", origin=memory_origin(HOSTS_PATH, first), now=NOW)["input"]
    folded = intake.tell(space, FOLDED, channel="cli", now=NOW)["input"]
    plain = intake.tell(space, "A long line about the NAS pool and its scrubs. " * 5, channel="cli", now=NOW)["input"]
    listed = body(ask(index))
    assert f'- {folded} (cli, pending, received 2026-12-12): "The body comes first here."' in listed
    assert first not in listed
    assert f'- {second} (claude-code auto-memory, pending, received 2026-12-12): "Build hosts and their sizes"' in listed
    (line,) = [line for line in listed.split("\n") if line.startswith(f"- {plain} ")]
    quoted = line.split(": ", 1)[1]
    assert len(quoted) == 122 and quoted.endswith('..."')


def test_a_deletion_record_hides_the_file_and_itself(space):
    index = Index(space)
    kept = intake.tell(space, "The guest network is called Larkspur.\n", channel="cli", now=NOW)["input"]
    hosts = intake.tell(space, HOSTS, channel="vacuum", origin=memory_origin(HOSTS_PATH), now=NOW)["input"]
    gone = f"No longer at its source: {HOSTS_PATH}\n"
    deleted = memory_origin(HOSTS_PATH, hosts, deleted=True)
    record = intake.tell(space, gone, channel="vacuum", media_type="text/plain", origin=deleted, now=NOW)["input"]
    listed = body(ask(index))
    assert listed.split("\n\n")[0].endswith("0 pages, 0 claims, 1 unreviewed input")
    assert kept in listed and hosts not in listed and record not in listed
    assert body(ask(index, "arm64 build box")) == "No matches."
    assert body(ask(index, "longer source")) == "No matches."
    assert "arm64" in ask(index, page=hosts) and "No longer at its source" in ask(index, page=record)


def test_the_map_counts_unlisted_inputs_by_project(space):
    index = Index(space)
    for number in range(6):
        origin = memory_origin(f"~/.claude/projects/-Users-me-delta/memory/n{number}.md", project="-Users-me-delta")
        intake.tell(space, f"Delta note number {number}.\n", channel="vacuum", origin=origin, now=NOW)
    origin = memory_origin("~/.claude/projects/-Users-me-kappa/memory/p.md", project="-Users-me-kappa")
    intake.tell(space, "A note about kappa.\n", channel="vacuum", origin=origin, now=NOW)
    head = body(ask(index)).split("\n\n")[0]
    expected = f"{head}\n\n## Unreviewed inputs\nMore: 7 more unreviewed inputs, from -Users-me-delta (6), -Users-me-kappa (1)"
    assert body(ask(index, budget=tokens(expected))) == expected


def test_a_keyword_match_counts_double(space):
    index = Index(space)
    pages = {
        "pages/a.md": "---\ntitle: A\nkeywords: [zeta, alpha, beta, gamma]\n---\n# A\n\n- Alpha fact.[^k111111]\n\n[^k111111]: raw/x.md#L1\n",
        "pages/b.md": "---\ntitle: B\n---\n# B\n\n- Zeta matters here.[^k222222]\n\n[^k222222]: raw/x.md#L1\n",
    }
    for path, text in pages.items():
        (space.root / path).parent.mkdir(exist_ok=True)
        (space.root / path).write_text(text)
    space.repo.run("add", "--all")
    space.repo.run("commit", "--quiet", "--message", "pages")
    assert body(ask(index, "zeta")).startswith("## pages/a.md: A (knowledge)\n- Alpha fact.")
