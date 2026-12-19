"""Teams: spaces made at run time, members' tokens, the default space, and sharing."""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

from knowr.tokens import TOKEN

KNOWR = str(Path(sys.executable).with_name("knowr"))

def make_token(served, name: str, scope: str, *spaces: str) -> str:
    result = served.cli("token", "create", name, "--scope", scope, *[arg for space in spaces for arg in ("--space", space)])
    assert result.returncode == 0, result.stderr
    token = result.stdout.strip()
    assert TOKEN.fullmatch(token)
    return token


def test_space_create_makes_a_team_space_a_running_service_can_use(served):
    created = served.cli("space", "create", "crew", "--team")
    assert created.stdout == "Created team space crew: Team knowledge: facts, decisions, procedures, and status the team shares.\n"
    root = served.root / "data" / "spaces" / "crew"
    policy = yaml.safe_load((root / ".knowr" / "policy.yaml").read_text())
    assert policy["hold"]["personal_data"] is True and policy["personal_data"] == {"allow": []}
    assert "crew: Team knowledge" in served.cli("space", "list").stdout

    kitchen = served.cli("space", "create", "kitchen", "--description", "Recipes and  what's in the pantry.")
    assert kitchen.stdout == "Created space kitchen: Recipes and what's in the pantry.\n"
    assert yaml.safe_load((served.root / "data" / "spaces" / "kitchen" / ".knowr" / "policy.yaml").read_text())["hold"]["personal_data"] is False

    token = make_token(served, "crew-writer", "write", "crew")
    told = served.http("POST", "/v0/s/crew/tell", {"input": "The crew meets on Tuesdays.\n"}, token=token)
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


def test_members_have_tokens_named_member_dot_client(served):
    served.cli("space", "create", "band")
    claude = make_token(served, "alice.claude-code", "write", "band")
    codex = make_token(served, "alice.codex", "read", "band")
    bob = make_token(served, "bob", "write", "band")
    rows = {line.split()[0]: line.split()[1] for line in served.cli("token", "list").stdout.splitlines()[1:]}
    assert (rows["alice.claude-code"], rows["alice.codex"], rows["bob"]) == ("alice", "alice", "bob")

    told = served.http("POST", "/v0/s/band/tell", {"input": "The band rehearses in the garage.\n"}, token=claude)
    assert told.status == 200
    repo = served.root / "data" / "spaces" / "band"
    shown = subprocess.run(["git", "-C", str(repo), "show", f"knowr/p/{told.body['proposal']}:{told.body['input'].rsplit('.', 1)[0]}.json"], capture_output=True, text=True, check=True)
    envelope = json.loads(shown.stdout)
    assert envelope["token"] == "alice.claude-code"

    revoked = served.cli("token", "revoke", "--member", "alice")
    assert revoked.stdout == "Revoked alice's tokens: alice.claude-code, alice.codex.\n"
    for token in (claude, codex):
        assert served.http("POST", "/v0/s/band/ask", {"query": "garage"}, token=token).status == 401
    assert served.http("POST", "/v0/s/band/ask", {"query": "garage"}, token=bob).status == 200
    nobody = served.cli("token", "revoke", "--member", "alice")
    assert (nobody.returncode, nobody.stderr) == (1, "knowr: member 'alice' has no tokens\n")
    neither = served.cli("token", "revoke")
    assert neither.returncode != 0 and "give a token's name or --member" in neither.stderr


def test_underscore_names_the_callers_default_space(served):
    served.cli("space", "create", "studio")
    served.cli("space", "create", "garden")
    only = make_token(served, "studio-only", "write", "studio")
    both = make_token(served, "studio-and-me", "write", "studio", "me")
    two = make_token(served, "two-teams", "read", "studio", "garden")

    told = served.http("POST", "/v0/s/_/tell", {"input": "The studio key is with the landlord.\n"}, token=only)
    assert told.status == 200
    assert served.http("POST", "/v0/s/studio/ask", {"query": "landlord"}, token=only).body["found"] > 0
    assert served.http("POST", "/v0/s/_/ask", {"query": "landlord"}, token=both).body["found"] == 0
    refused = served.http("POST", "/v0/s/_/ask", {"query": "landlord"}, token=two)
    assert (refused.status, refused.body) == (400, {"error": "name a space: this token can use garden, studio"})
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
    assert (envelope["channel"], envelope["note"]) == ("share", "shared from space basic: kf9a3c7, k5h2w8e")

    missing = served.cli("share", "--from", "basic", "--to", "crew", "kf9a3c7", "kzzzzzz")
    assert (missing.returncode, missing.stderr) == (1, "knowr: space basic has no current claim kzzzzzz\n")
    neither = served.cli("share", "--to", "crew")
    assert neither.returncode == 1 and "give claim IDs or --text" in neither.stderr

    personal = served.cli("share", "--to", "crew", "--text", "Dana runs forge; mail dana@gmail.com.")
    assert personal.returncode == 1
    assert personal.stderr == ("line 1: an email address (dana@gmail.com)\n"
                               "knowr: that looks like it holds personal data; check it, then pass --yes to send it anyway\n")  # fmt: skip
    sent = served.cli("share", "--to", "crew", "--text", "Dana runs forge; mail dana@gmail.com.", "--yes")
    assert sent.returncode == 0 and json.loads(sent.stdout)["status"] == "pending"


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
    assert (envelope["channel"], envelope["token"], text) == ("share", "alice.share", "The crew's build box is forge.\n")
    plain = subprocess.run([KNOWR, *args[:3], "--url", "http://knowr.example.com", *args[5:]], env={**home.env, "KNOWR_SHARE_TOKEN": token},
                           capture_output=True, text=True, timeout=60)  # fmt: skip
    assert plain.returncode == 1 and "use https for a knowr service beyond loopback" in plain.stderr


def stored(served, space: str, receipt: dict) -> tuple[dict, str]:
    """The envelope and text of an input still on its proposal branch."""
    repo = served.root / "data" / "spaces" / space
    base = receipt["input"].rsplit(".", 1)[0]

    def show(path: str) -> str:
        return subprocess.run(["git", "-C", str(repo), "show", f"knowr/p/{receipt['proposal']}:{path}"], capture_output=True, text=True, check=True).stdout

    return json.loads(show(f"{base}.json")), show(receipt["input"])
