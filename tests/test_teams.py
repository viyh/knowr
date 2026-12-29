"""Teams: spaces made at run time, members' tokens, the default space, and sharing."""

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

KNOWR = str(Path(sys.executable).with_name("knowr"))

def make_token(served, name: str, scope: str, *spaces: str) -> str:
    """The token of a client, of the user before the dot if its name has one."""
    user, dot, client = name.rpartition(".")
    if dot and not any(known["name"] == user for known in served.local("GET", "/v0/admin/users").body["users"]):
        served.local("POST", "/v0/admin/users", {"name": user, "spaces": dict.fromkeys(spaces, "contributor")})
    return served.client(client, scope, *spaces, **({"user": user} if dot else {}))


def test_space_create_makes_a_team_space_a_running_service_can_use(served):
    created = served.cli("space", "create", "crew", "--team")
    assert created.stdout.splitlines()[0] == "Created team space crew: Team knowledge: facts, decisions, procedures, and status the team shares."
    root = served.root / "data" / "spaces" / "crew"
    approvals = yaml.safe_load((root / ".knowr" / "approvals.yaml").read_text())
    assert approvals["personal_data"] == {"mode": "redact", "kinds": {}, "allow": []}
    assert re.search(r"^crew +s_[a-z0-9]{12} +shared +- +- +Team knowledge", served.cli("space", "list").stdout, re.M)

    kitchen = served.cli("space", "create", "kitchen", "--description", "Recipes and  what's in the pantry.")
    assert kitchen.stdout.splitlines()[0] == "Created space kitchen: Recipes and what's in the pantry."
    modes = lambda name: yaml.safe_load((served.root / "data" / "spaces" / name / ".knowr" / "approvals.yaml").read_text())["personal_data"]
    assert modes("kitchen") == {"mode": "allow", "kinds": {"email": "redact", "phone": "redact"}, "allow": []}
    assert served.cli("space", "create", "everywhere", "--user").returncode == 0 and modes("everywhere") == modes("me") == {"mode": "allow", "kinds": {}, "allow": []}

    token = make_token(served, "crew-writer", "write", "crew")
    told = served.http("POST", "/v0/s/crew/tell", {"source": "The crew meets on Tuesdays.\n"}, token=token)
    assert told.status == 200, told.body
    assert served.http("POST", "/v0/s/crew/ask", {"query": "tuesdays"}, token=token).body["found"] > 0


def test_space_create_refuses_mistakes(served):
    served.cli("space", "create", "twice")
    again = served.cli("space", "create", "twice")
    assert (again.returncode, again.stderr) == (1, "knowr: there's already a space named 'twice'\n")
    bad = served.cli("space", "create", "Not-OK")
    assert bad.returncode == 1 and "isn't a space name" in bad.stderr
    assert served.local("POST", "/v0/admin/spaces", {"name": "long", "description": "x" * 501}).status == 400
    token = make_token(served, "no-admin", "write", "me")
    assert served.http("POST", "/v0/admin/spaces", {"name": "sneaky"}, token=token).status == 404
    assert not (served.root / "data" / "spaces" / "sneaky").exists()


def test_each_clients_sources_say_whose_they_are(served):
    served.cli("space", "create", "band")
    claude = make_token(served, "alice.claude-code", "write", "band")
    codex = make_token(served, "alice.codex", "read", "band")
    bob = make_token(served, "bob.laptop", "write", "band")
    own = make_token(served, "laptop", "read", "band")
    listed = {(client["user"], client["name"]): client["id"] for client in served.local("GET", "/v0/admin/clients").body["clients"]}
    assert {("alice", "alice-claude-code"), ("alice", "alice-codex"), ("bob", "bob-laptop"), ("owner", "laptop")} <= set(listed)
    users = {user["name"]: user["id"] for user in served.local("GET", "/v0/admin/users").body["users"]}

    told = served.http("POST", "/v0/s/band/tell", {"source": "The band rehearses in the garage.\n"}, token=claude)
    assert told.status == 200
    repo = served.root / "data" / "spaces" / "band"
    shown = subprocess.run(["git", "-C", str(repo), "show", f"knowr/c/{told.body['change']}:{told.body['source'].rsplit('.', 1)[0]}.json"], capture_output=True, text=True, check=True)
    envelope = json.loads(shown.stdout)
    assert (envelope["user_id"], envelope["client_id"], envelope["token"]) == (users["alice"], listed["alice", "alice-claude-code"], None)

    assert served.cli("user", "remove", "alice").stdout == "Removed alice, with alice-claude-code, alice-codex.\n"
    for token in (claude, codex):
        assert served.http("POST", "/v0/s/band/ask", {"query": "garage"}, token=token).status == 401
    for token in (bob, own):
        assert served.http("POST", "/v0/s/band/ask", {"query": "garage"}, token=token).status == 200
    nobody = served.cli("user", "remove", "alice")
    assert (nobody.returncode, nobody.stderr) == (1, "knowr: there's no one named 'alice'\n")


def test_underscore_asks_every_space_and_tells_only_the_callers_own(served):
    served.cli("space", "create", "studio")
    served.cli("space", "create", "garden")
    only = make_token(served, "studio-only", "write", "studio")
    both = make_token(served, "studio-and-me", "write", "studio", "me")
    two = make_token(served, "two-teams", "read", "studio", "garden")

    told = served.http("POST", "/v0/s/_/tell", {"source": "The studio key is with the landlord.\n"}, token=only)
    assert told.status == 200
    assert served.http("POST", "/v0/s/studio/ask", {"query": "landlord"}, token=only).body["found"] > 0
    assert [served.http("POST", "/v0/s/_/ask", {"query": "landlord"}, token=token).body["found"] for token in (both, two)] == [1, 1]
    refused = served.http("POST", "/v0/s/_/claims", {"ids": ["k000000"]}, token=two)
    assert (refused.status, refused.body) == (200, {"claims": [], "missing": ["k000000"]})
    two = make_token(served, "two-to-tell", "write", "studio", "garden")
    refused = served.http("POST", "/v0/s/_/tell", {"source": "x\n"}, token=two)
    assert (refused.status, refused.body) == (400, {"error": "name a space: garden, studio"})
    assert served.local("POST", "/v0/s/_/ask", {"query": "landlord"}).status == 200


def test_share_sends_claims_and_checks_text_for_personal_data(serve, fixture_space):
    served = serve()
    shutil.copytree(fixture_space("basic").root, served.root / "data" / "spaces" / "basic")
    served.start()
    served.cli("space", "create", "crew", "--team")

    shared = served.cli("share", "--from", "basic", "--to", "crew", "kf9a3c7", "k5h2w8e")
    assert shared.returncode == 0, shared.stderr
    receipt = json.loads(shared.stdout)
    envelope, text = stored(served, "crew", receipt)
    assert text == ("- forge is the build box, an Ubuntu 24.04 server in the hall closet.\n"
                    "- All other hosts prefer mlkem768x25519-sha256 when the server supports it.\n")  # fmt: skip
    assert (envelope["channel"], envelope["note"]) == ("share", "shared")

    missing = served.cli("share", "--from", "basic", "--to", "crew", "kf9a3c7", "kzzzzzz")
    assert (missing.returncode, missing.stderr) == (1, "knowr: space basic has no current claim kzzzzzz\n")
    neither = served.cli("share", "--from", "basic", "--to", "crew")
    assert neither.returncode == 1 and "give claim IDs or --text" in neither.stderr

    personal = served.cli("share", "--to", "crew", "--text", "Alice runs forge; mail alice@example.com.")
    assert personal.returncode == 1
    assert personal.stderr == ("line 1: an email address (alice@example.com)\n"
                               "knowr: that looks like it holds personal data; check it, then pass --yes to send it anyway\n")  # fmt: skip
    sent = served.cli("share", "--to", "crew", "--text", "Alice runs forge; mail alice@example.com.", "--yes")
    assert sent.returncode == 0 and json.loads(sent.stdout)["status"] == "queued"


def test_share_reaches_another_knowr_with_its_token(serve):
    team = serve().start()
    team.cli("space", "create", "crew", "--team")
    token = make_token(team, "alice.share", "write", "crew")
    home = serve().start()
    args = ["share", "--to", "crew", "--url", f"http://127.0.0.1:{team.port}", "--text", "The crew's build box is forge."]
    without = subprocess.run([KNOWR, *args], env=home.env, capture_output=True, text=True, timeout=60)
    assert without.returncode == 1 and "--url needs KNOWR_SHARE_TOKEN" in without.stderr
    shared = subprocess.run([KNOWR, *args], env={**home.env, "KNOWR_SHARE_TOKEN": token}, capture_output=True, text=True, timeout=60)
    assert shared.returncode == 0, shared.stderr
    envelope, text = stored(team, "crew", json.loads(shared.stdout))
    assert (envelope["channel"], envelope["client_id"], text) == ("share", team.local("GET", "/v0/admin/clients").body["clients"][0]["id"], "The crew's build box is forge.\n")
    plain = subprocess.run([KNOWR, *args[:3], "--url", "http://knowr.example.com", *args[5:]], env={**home.env, "KNOWR_SHARE_TOKEN": token},
                           capture_output=True, text=True, timeout=60)  # fmt: skip
    assert plain.returncode == 1 and "use https for a knowr service beyond loopback" in plain.stderr


def stored(served, space: str, receipt: dict) -> tuple[dict, str]:
    """The envelope and text of a source still on its change branch."""
    repo = served.root / "data" / "spaces" / space
    base = receipt["source"].rsplit(".", 1)[0]

    def show(path: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "show", f"knowr/c/{receipt['change']}:{path}"], capture_output=True, text=True, check=True).stdout

    return json.loads(show(f"{base}.json")), show(receipt["source"])


def distill_by_hand(served, space: str, token: str, text: str, claim: str, page: str) -> str:
    told = served.http("POST", f"/v0/s/{space}/tell", {"source": text}, token=token).body
    sheet = served.local("POST", f"/v0/s/{space}/distill", {"change": told["change"]}).body
    exists = (served.root / "data" / "spaces" / space / page).exists()
    create = [] if exists else [{"op": "create_page", "page": page, "kind": "reference", "title": "Notes", "sections": ["Facts"], "keywords": None}]
    add = {"op": "add_claim", "page": page, "section": "Facts", "text": claim, "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None}
    body = {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": claim, "operations": [*create, add], "skipped": []}
    result = served.local("POST", f"/v0/s/{space}/distill", body).body
    assert result["status"] == "applied", result.get("problems")
    return result["change"]


def test_undo_user_undoes_what_one_users_agents_applied(serve):
    served = serve().start()
    served.cli("space", "create", "crew")
    mallory = make_token(served, "mallory.claude-code", "write", "crew")
    bob = make_token(served, "bob.codex", "write", "crew")
    mallorys = [distill_by_hand(served, "crew", mallory, "The wiki moved to the attic box.\n", "The wiki moved to the attic box.", "pages/reference/mallory.md")]
    distill_by_hand(served, "crew", bob, "Backups run at midnight.\n", "Backups run at midnight.", "pages/reference/bob.md")
    mallorys.append(distill_by_hand(served, "crew", mallory, "The printer is broken.\n", "The printer is broken.", "pages/reference/mallory.md"))

    undone = served.cli("undo", "--user", "mallory", "--since", "1d", "--reason", "a misconfigured agent", "--space", "crew")
    assert undone.returncode == 0, undone.stderr
    assert [line.split(":")[0] for line in undone.stdout.splitlines()] == [f"Undone {change}" for change in reversed(mallorys)]
    root = served.root / "data" / "spaces" / "crew" / "pages" / "reference"
    assert not (root / "mallory.md").exists() and "midnight" in (root / "bob.md").read_text()
    again = served.cli("undo", "--user", "mallory", "--since", "1d", "--reason", "again", "--space", "crew")
    assert again.stdout == "Nothing from mallory applied in space crew in the last 1d.\n"
    neither = served.cli("undo", "--reason", "x")
    assert neither.returncode == 1 and "give a change or --user" in neither.stderr


def test_users_are_added_changed_and_removed(served):
    assert served.cli("user", "set", "owner", "--priority", "3").stdout == "Changed owner.\n"
    served.cli("space", "create", "choir")
    served.local("POST", "/v0/admin/users", {"name": "judy", "spaces": {"choir": "reader"}, "priority": 10})
    row = next(line.split() for line in served.cli("user", "list").stdout.splitlines() if line.startswith("judy "))
    assert row[1].startswith("u_") and row[2:] == ["-", "choir=reader", "10", "-"]
    assert served.cli("user", "set", "judy", "--role", "choir=contributor").returncode == 0
    for args, said in ((["set", "judy"], "say what to change"), (["set", "judy", "--role", "choir"], "a role is written SPACE=ROLE"), (["set", "judy", "--role", "choir=boss"], "a role is one of"), (["set", "judy", "--role", "nowhere=reader"], "there's no space named 'nowhere'")):
        refused = served.cli("user", *args)
        assert refused.returncode == 1 and said in refused.stderr
    assert served.cli("user", "remove", "judy").stdout == "Removed judy.\n"
