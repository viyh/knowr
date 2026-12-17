"""digest and review end to end: a real service, called over its socket, its port, and the CLI."""

import json
import os
import pty
import select
import subprocess
import sys
import time
from pathlib import Path

import jsonschema
import pytest

from knowr import files

KNOWR = str(Path(sys.executable).with_name("knowr"))
pytestmark = pytest.mark.usefixtures("reviewing")
STORAGE = "The NAS keeps everything on a ZFS pool called tank.\nIt scrubs every Sunday at 04:00.\n"


def tell(served, text):
    answer = served.local("POST", "/v0/s/me/tell", {"input": text})
    assert answer.status == 200, answer.body
    return answer.body["proposal"]


def worksheet(served, proposal=None):
    answer = served.local("POST", "/v0/s/me/digest", {"proposal": proposal} if proposal else {})
    assert answer.status == 200, answer.body
    return answer.body


def operations(sheet, page="pages/storage.md", lead="The NAS", kind="process"):
    return {
        "schema": "knowr.operations/0",
        "worksheet": sheet["worksheet"],
        "summary": "Storage: the pool and its scrub",
        "operations": [
            {"op": "create_page", "page": page, "kind": kind, "title": "Storage", "sections": ["Pools"], "keywords": ["zfs", "nas"]},
            {"op": "add_claim", "page": page, "section": "Pools", "text": f"{lead} keeps everything on a ZFS pool called tank.",
             "sources": [{"input": "i1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None},
            {"op": "add_claim", "page": page, "section": "Pools", "text": f"{lead} scrubs the tank pool every Sunday at 04:00.",
             "sources": [{"input": "i1", "from": 1, "to": 2}], "valid_from": None, "valid_until": None},
        ],
        "skipped": [],
    }  # fmt: skip


def finish(served):
    """Rejects whatever is still open, so each test starts with nothing to review."""
    for item in served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]:
        served.local("POST", f"/v0/admin/s/me/proposals/{item['proposal']}/reject", {"reason": "test cleanup"})


@pytest.fixture(autouse=True)
def clean(served):
    finish(served)
    yield
    finish(served)


def test_digest_hands_out_a_worksheet_then_takes_operations(served):
    proposal = tell(served, STORAGE + "Case 1.\n")
    sheet = worksheet(served)
    jsonschema.validate(sheet, files.schema("worksheet"))
    assert sheet["inputs"][0]["text"].startswith("1: The NAS keeps")
    bad = operations(sheet)
    bad["operations"][2]["text"] = "The NAS scrubs the tank pool every Sunday at 03:00."
    answer = served.local("POST", "/v0/s/me/digest", {**bad, "agent": "fake-model"})
    assert answer.status == 200
    assert answer.body["status"] == "invalid" and answer.body["tries_left"] == 2
    assert answer.body["problems"][0]["index"] == 2
    answer = served.local("POST", "/v0/s/me/digest", {**operations(sheet, lead="Our NAS"), "agent": "fake-model"})
    assert answer.status == 200, answer.body
    assert answer.body["status"] == "held" and answer.body["proposal"] == proposal and len(answer.body["added"]) == 2
    assert worksheet(served) == {"schema": "knowr.digest/0", "status": "idle", "pending": 0}
    held = served.local("POST", "/v0/s/me/digest", {"proposal": proposal})
    assert held.status == 409 and "waits for review" in held.body["error"]
    [item] = served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]
    assert (item["proposal"], item["status"], item["summary"]) == (proposal, "held", "Storage: the pool and its scrub")
    shown = served.local("GET", f"/v0/admin/s/me/proposals/{proposal}").body
    assert "Knowr-Agent: fake-model" in shown["message"] and "+- Our NAS keeps everything" in shown["diff"]
    accepted = served.local("POST", f"/v0/admin/s/me/proposals/{proposal}/accept", {"by": "Pat Example", "head": shown["head"]})
    assert accepted.status == 200 and accepted.body["pages"] == ["pages/storage.md"]
    found = served.local("POST", "/v0/s/me/ask", {"query": "tank pool scrub"}).body["text"]
    assert "Our NAS scrubs the tank pool every Sunday at 04:00." in found
    assert "Unreviewed" not in found


def test_what_policy_allows_merges_as_soon_as_it_is_digested(served):
    proposal = tell(served, STORAGE + "Case merge.\n")
    sheet = worksheet(served, proposal)
    answer = served.local("POST", "/v0/s/me/digest", operations(sheet, page="pages/storage-auto.md", lead="The backup NAS", kind="knowledge"))
    assert answer.status == 200, answer.body
    assert (answer.body["status"], answer.body["policy"]) == ("merged", "merged (pages/storage-auto.md (knowledge) is auto-if-additive)")
    assert served.local("GET", "/v0/admin/s/me/proposals").body["proposals"] == []
    found = served.local("POST", "/v0/s/me/ask", {"query": "backup NAS tank pool"}).body["text"]
    assert "The backup NAS keeps everything on a ZFS pool called tank." in found and "Unreviewed" not in found


def test_recent_lists_what_merged_show_shows_it_and_revert_undoes_it(served):
    proposal = tell(served, STORAGE + "Case recent.\n")
    sheet = worksheet(served, proposal)
    answer = served.local("POST", "/v0/s/me/digest", operations(sheet, page="pages/storage-spare.md", lead="The spare NAS", kind="knowledge"))
    assert answer.body["status"] == "merged", answer.body
    env = {**served.env, "NO_COLOR": "1"}
    listed = subprocess.run([KNOWR, "recent", "--since", "1h"], env=env, capture_output=True, text=True)
    assert listed.returncode == 0, listed.stderr
    assert f"  {proposal} · " in listed.stdout and "    told via cli\n" in listed.stdout and "    1 new page, 2 claims added.\n" in listed.stdout
    shown = subprocess.run([KNOWR, "show", proposal], env=env, capture_output=True, text=True)
    assert f"PROPOSAL {proposal} · merged" in shown.stdout and "  HOW IT MERGED\n    Merged on its own at " in shown.stdout
    assert f"To undo it: knowr revert {proposal} --reason TEXT" in shown.stdout and "  CHANGED\n" in shown.stdout
    reverted = subprocess.run([KNOWR, "revert", proposal, "--reason", "Testing revert."], env=env, capture_output=True, text=True)
    assert reverted.returncode == 0, reverted.stderr
    assert reverted.stdout.startswith(f"Reverted {proposal}: main is now ") and "Pages changed: pages/storage-spare.md." in reverted.stdout
    again = subprocess.run([KNOWR, "recent", "--since", "1h"], env=env, capture_output=True, text=True).stdout
    assert "    Then reverted by owner: Testing revert.\n" in again, again
    assert "The spare NAS keeps" not in served.local("POST", "/v0/s/me/ask", {"query": "spare NAS tank pool"}).body["text"]
    bad = subprocess.run([KNOWR, "recent", "--since", "soon"], env=env, capture_output=True, text=True)
    assert bad.returncode == 1 and "since is a number of hours, days, or weeks" in bad.stderr


def test_digest_requests_are_checked(served):
    tell(served, STORAGE + "Case 2.\n")
    for body, status, error in (
        ([], 400, "a JSON object"),
        ({"proposal": 7}, 400, "proposal"),
        ({"proposal": "pzzzzzzzz"}, 409, "no open proposal"),
        ({"operations": []}, 400, "worksheet is required"),
        ({"worksheet": "wzzzzzzzz", "operations": []}, 404, "no worksheet"),
        ({"agent": 5}, 400, "agent must be a string"),
    ):
        answer = served.local("POST", "/v0/s/me/digest", body)
        assert (answer.status, error in answer.body.get("error", "")) == (status, True), (body, answer.body)


def test_digest_over_the_port_needs_a_write_token_and_review_isnt_there(served):
    tell(served, STORAGE + "Case 3.\n")
    reader, writer = (served.cli("token", "create", name, "--scope", scope).stdout.strip() for name, scope in (("reader", "read"), ("digester", "write")))
    assert served.http("POST", "/v0/s/me/digest", {}, token=reader).status == 403
    sheet = served.http("POST", "/v0/s/me/digest", {}, token=writer).body
    answer = served.http("POST", "/v0/s/me/digest", {**operations(sheet, "pages/storage-port.md"), "agent": "remote-model"}, token=writer)
    assert answer.body["status"] == "held"
    shown = served.local("GET", f"/v0/admin/s/me/proposals/{answer.body['proposal']}").body
    assert "Knowr-Agent: digester remote-model" in shown["message"]
    for method, path in (("GET", "/v0/admin/s/me/proposals"), ("POST", f"/v0/admin/s/me/proposals/{answer.body['proposal']}/accept")):
        assert served.http(method, path, {} if method == "POST" else None, token=writer).status == 404


def test_the_cli_prints_a_worksheet_and_submits_operations(served, tmp_path):
    proposal = tell(served, STORAGE + "Case 4.\n")
    printed = served.cli("digest", "--proposal", proposal)
    assert printed.returncode == 0, printed.stderr
    sheet = json.loads(printed.stdout)
    ops = operations(sheet, "pages/storage-cli.md")
    del ops["worksheet"]
    path = tmp_path / "ops.json"
    path.write_text(json.dumps(ops))
    result = served.cli("digest", "--worksheet", sheet["worksheet"], "--ops", str(path))
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout)["status"] == "held"
    again = served.cli("digest", "--worksheet", sheet["worksheet"], "--ops", "-", input=json.dumps(ops))
    assert again.returncode == 1 and "changed or closed" in again.stderr
    for args, error in (
        (["--ops", "x.json"], "--ops needs --worksheet"),
        (["--worksheet", "w1"], "give the operations"),
        (["--worksheet", "w1", "--ops", "-", "--proposal", proposal], "--proposal is for getting"),
    ):
        result = served.cli("digest", *args, input="{}")
        assert result.returncode == 1 and error in result.stderr, (args, result.stderr)
    assert "aren't JSON" in served.cli("digest", "--worksheet", "w1", "--ops", "-", input="nope").stderr
    assert served.cli("schema", "instructions").stdout.startswith("You're turning an input into changes")
    assert json.loads(served.cli("schema", "worksheet").stdout)["title"] == "knowr worksheet"


def test_review_needs_a_terminal(served):
    result = served.cli("review")
    assert result.returncode == 1 and "interactive terminal" in result.stderr


def drive(served, answers, *args):
    """Runs knowr review in a pseudo-terminal, typing each answer after the prompt that ends with it."""
    main, child = pty.openpty()
    process = subprocess.Popen([KNOWR, "review", *args], env={**served.env, "NO_COLOR": "1"}, stdin=child, stdout=child, stderr=child, close_fds=True)
    os.close(child)
    output = b""
    pending = list(answers)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        ready, _, _ = select.select([main], [], [], 0.2)
        if ready:
            try:
                chunk = os.read(main, 65536)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
        if pending and output.rstrip().endswith(pending[0][0].encode()):
            os.write(main, pending.pop(0)[1].encode() + b"\n")
            output += b"\0"
        if process.poll() is not None and not ready:
            break
    process.wait(timeout=10)
    os.close(main)
    return process.returncode, output.replace(b"\0", b"").decode().replace("\r\n", "\n")


def test_review_accepts_rejects_and_skips_in_a_terminal(served):
    first = tell(served, STORAGE + "Case 5.\n")
    sheet = worksheet(served, first)
    served.local("POST", "/v0/s/me/digest", operations(sheet, "pages/storage-two.md", "The home NAS"))
    time.sleep(1.1)
    second = tell(served, "The printer is on the second floor.\n")
    time.sleep(1.1)
    third = tell(served, "Lunch was good today.\n")
    prompt = "[s]kip, [q]uit?"
    code, output = drive(served, [(prompt, "x"), (prompt, "a"), (prompt, "r"), ("Reason:", "Not durable."), (prompt, "s")], "--as", "Pat Example")
    assert code == 0, output
    assert f"PROPOSAL 1 of 3 · {first} · held" in output
    assert "  1  The NAS keeps everything on a ZFS pool called tank." in output
    assert "      + The home NAS keeps everything on a ZFS pool called tank. [1]" in output and "1 new page, 2 claims added. Removes nothing." in output
    assert "Type one of the letters in brackets." in output
    assert f"Accepted {first}" in output and f"Rejected {second}" in output
    assert "  NOT DIGESTED YET\n    Accepting stores the input without changing any page." in output
    assert "1 accepted, 1 rejected, 0 sent back, 1 skipped." in output
    [left] = served.local("GET", "/v0/admin/s/me/proposals").body["proposals"]
    assert left["proposal"] == third
    log = subprocess.run(["git", "-C", str(served.root / "data" / "spaces" / "me"), "log", "--all", "--format=%(trailers:key=Knowr-Decision,valueonly)"],
                         capture_output=True, text=True).stdout  # fmt: skip
    assert "accepted by Pat Example" in log and "rejected by Pat Example: Not durable." in log


def test_review_can_send_back_and_print_a_worksheet(served):
    first = tell(served, STORAGE + "Case 6.\n")
    sheet = worksheet(served, first)
    served.local("POST", "/v0/s/me/digest", operations(sheet, "pages/storage-three.md"))
    prompt = "[s]kip, [q]uit?"
    code, output = drive(served, [(prompt, "w"), (prompt, "d"), (prompt, "q")])
    assert code == 0, output
    assert "[d]igest again, [s]kip" in output
    assert "Type one of the letters in brackets." in output
    assert f"Sent {first} back" in output
    code, output = drive(served, [(prompt, "w"), (prompt, "q")])
    assert '"schema": "knowr.worksheet/0"' in output
    assert "0 accepted, 0 rejected, 0 sent back, 0 skipped." in output


def test_lint_reports_findings_through_the_cli(served):
    from knowr.git import Repo

    repo = Repo(served.root / "data" / "spaces" / "me")
    main = repo.resolve("refs/heads/main")
    page = b"---\nkind: knowledge\ntitle: Linked\n---\n# Linked\n\nSee [the plan](plan.md).\n"
    new = repo.make_commit(main, {"pages/linked.md": page}, "edit\n", "2026-12-12T09:00:00-08:00")
    repo.update_ref("refs/heads/main", new, main)
    repo.run("reset", "--hard", "-q")
    try:
        result = served.cli("lint")
        assert result.returncode == 1
        assert "pages/linked.md:7: broken-link: links to plan.md, which isn't in the space\n" in result.stdout
        assert result.stdout.endswith(" finding.\n") or result.stdout.endswith(" findings.\n")
    finally:
        removed = repo.make_commit(new, {"pages/linked.md": None}, "edit\n", "2026-12-12T09:00:00-08:00")
        repo.update_ref("refs/heads/main", removed, new)
        repo.run("reset", "--hard", "-q")
    assert "broken-link" not in served.cli("lint").stdout


def test_lint_worksheet_opens_nothing_when_nothing_needs_judgment(served):
    result = served.cli("lint", "--worksheet")
    assert (result.returncode, result.stdout) == (0, "Nothing needs judgment, or open lint proposals already list it.\n")


def test_recheck_reports_what_the_current_policy_would_change(served):
    proposal = tell(served, STORAGE + "Case recheck.\n")
    sheet = worksheet(served, proposal)
    held = served.local("POST", "/v0/s/me/digest", operations(sheet, page="pages/storage-recheck.md", lead="The recheck NAS"))
    assert held.body["status"] == "held", held.body
    env = {**served.env, "NO_COLOR": "1"}
    shown = subprocess.run([KNOWR, "recheck", "--dry-run"], env=env, capture_output=True, text=True)
    assert shown.returncode == 0, shown.stderr
    assert " checked under the current policy: 0 would merge, 0 still held with new reasons, " in shown.stdout and shown.stdout.endswith(" unchanged.\n")
    assert served.local("POST", f"/v0/admin/s/me/proposals/{proposal}/reject", {"reason": "Test done."}).status == 200
