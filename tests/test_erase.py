"""Erasing a source for good: what goes with it, what stays, and that nothing of it is left in git."""

import json
import zlib
from datetime import datetime, timedelta

import pytest

from knowr import archive, browse, changes, distill, erase, intake, review, screen
from knowr.git import GitError
from knowr.pages import parse_page
from knowr.review import ReviewError
from knowr.service import ApiError
from tests.test_collected import HOSTS, claim, distilled, origin, page
from tests.test_index import commit
from tests.conftest import serving

NOW = datetime.fromisoformat("2026-12-10T09:00:00-08:00")
FILE = "~/Code/orchard/notes.md"
SECRET = "The gate opens with the code word marmalade."
PLAIN = "The orchard has forty pear trees in rows."
SHED = "The tool shed is behind the old press house."


@pytest.fixture
def service(instance):
    made = serving(instance)
    yield made
    made.close()


@pytest.fixture
def me(service):
    return service.instance.space("me")


def told(service, space, text, *operations, now=NOW, summary=None):
    """Tells knowr something and distills it; returns the source and the claims added."""
    receipt = intake.tell(space, text, channel="mcp", now=now)
    return receipt["source"], distilled(service, receipt["change"], *operations)["added"]


def sent(service, space, text, now):
    """A version of a file, as the vacuum sends it."""
    known = service.origins(space, "projects", applied=True).get(FILE)
    where = {**origin(FILE, project="~/Code/orchard"), "previous": known["source"] if known else None}
    result = intake.tell_batch(space, [intake.Item(text, origin=where)], channel="vacuum", budget=6000, now=now, newest={("projects", FILE): known["source"]} if known else {})
    return result["results"][0]["receipt"]


def erased(service, space, source):
    return service.erase(space, source, erase.preview(space, source)["key"], "sam")


def everything(space) -> str:
    """Every object in the space's git folder, reachable or not, and every other file in the data folder."""
    listed = space.repo.run("cat-file", "--batch-all-objects", "--batch-check=%(objectname) %(objecttype)").split("\n")
    ids = [line.split()[0] for line in listed if line and line.split()[1] != "tree"]
    texts = [data.decode("utf-8", "replace") for data in space.repo.read_blobs(ids).values()]
    texts += [space.repo.run("ls-tree", "-r", "--name-only", ref) for ref in space.repo.run("for-each-ref", "--format=%(refname)").split()]
    texts += [path.read_bytes().decode("utf-8", "replace") for path in space.root.parent.parent.rglob("*") if path.is_file() and "objects" not in path.parts]
    texts += [path.read_bytes().decode("utf-8", "replace") for path in (space.cache / "index").glob("*")]
    return "\n".join(texts)


def current(space) -> dict[str, str]:
    return {item.id: item.text for path in space.repo.tree(changes.MAIN) if path.startswith("pages/") for item in parse_page(space.repo.show(changes.MAIN, path).decode(), path).claims}


def test_a_told_source_goes_with_its_claims_and_every_trace(service, me):
    kept, [stays] = told(service, me, PLAIN + "\n", page(HOSTS), claim(HOSTS, PLAIN))
    source, [goes] = told(service, me, SECRET + "\n", claim(HOSTS, SECRET), now=NOW + timedelta(hours=1))
    assert "marmalade" in everything(me)
    seen = erase.preview(me, source)
    assert seen["versions"] == [source] and [item["id"] for item in seen["claims"]] == [goes] and not seen["claims"][0]["shared"]
    assert not seen["again"] and not seen["others"] and not seen["pages"] and not seen["pushed"]
    before = me.repo.head()
    done = erased(service, me, source)
    left = everything(me)
    assert "marmalade" not in left and source not in left and goes not in left
    assert current(me) == {stays: PLAIN} and (me.root / kept).exists() and not (me.root / source).exists()
    with pytest.raises(GitError):
        me.repo.run("cat-file", "-e", before)
    me.repo.run("fsck", "--strict", "--no-dangling")
    assert not me.repo.run("status", "--porcelain")
    assert not erase.pending(me)
    [latest, *_] = review.recent(me.repo, me.senders, NOW - timedelta(days=1))
    assert latest["change"] == done["change"] and latest["summary"] == "Erased 1 source and 1 claim" and latest["decision"] == "erased by sam"
    assert latest["counts"] == {"erase_source": 1, "erase_claim": 1}
    assert "To undo it" not in screen.render(review.detail(me.repo, done["change"]), None, None, screen.Look())
    assert browse.overview(me, service.index(me))["claims"] == 1


def test_commits_before_the_source_stay_as_they_were(service, me):
    told(service, me, PLAIN + "\n", page(HOSTS), claim(HOSTS, PLAIN))
    before = me.repo.head()
    source, _ = told(service, me, SECRET + "\n", claim(HOSTS, SECRET), now=NOW + timedelta(hours=1))
    erased(service, me, source)
    assert me.repo.is_ancestor(before, changes.MAIN)


def test_earlier_wordings_and_later_changes_to_the_claim_go(service, me):
    source, [first] = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    replacing = {"op": "replace_claim", "claim": first, "text": "The gate opens with the code word apricot.", "sources": [{"source": "s1", "from": 1, "to": 1}], "reason": "it was marmalade", "valid_from": None, "valid_until": None}
    _, [second] = told(service, me, "The gate opens with the code word apricot.\n", replacing, now=NOW + timedelta(hours=1))
    footnote = parse_page((me.root / HOSTS).read_text(), HOSTS).claims[0].footnote
    assert footnote.replaces == (first,)
    seen = erase.preview(me, source)
    erased(service, me, source)
    text = everything(me)
    assert "marmalade" not in text and first not in text
    if seen["claims"]:
        assert current(me) == {} and seen["again"]
    else:
        assert set(current(me)) == {second} and seen["earlier"] == 1


def test_a_claim_that_also_cites_a_kept_source_goes_and_that_source_is_distilled_again(service, me):
    kept, [shared] = told(service, me, PLAIN + "\n", page(HOSTS), claim(HOSTS, PLAIN))
    more = {"op": "add_source", "claim": shared, "sources": [{"source": "s1", "from": 1, "to": 1}]}
    source, _ = told(service, me, "The orchard has forty pear trees in rows, and marmalade.\n", more, now=NOW + timedelta(hours=1))
    seen = erase.preview(me, source)
    assert seen["claims"][0]["shared"] and seen["again"] == [kept]
    done = erased(service, me, source)
    assert current(me) == {} and "marmalade" not in everything(me)
    [change] = done["opened"]
    [item] = changes.open_changes(me.repo)
    assert (item.id, item.status) == (change, "queued")
    [copy] = changes.added_sources(me.repo, item.head)
    assert copy != kept and me.repo.show(item.head, copy).decode() == PLAIN + "\n"
    assert json.loads(me.repo.show(item.head, changes.envelope_path(copy)))["received_at"] == NOW.isoformat()
    again = distilled(service, change, page(HOSTS), claim(HOSTS, PLAIN))["added"]
    assert current(me) == {again[0]: PLAIN}


def test_an_older_version_goes_and_claims_the_newest_still_says_point_there(service, me):
    first = sent(service, me, f"{PLAIN}\n{SECRET}\n", NOW)
    stays, goes = distilled(service, first["change"], page(HOSTS), claim(HOSTS, PLAIN), claim(HOSTS, SECRET, 2))["added"]
    second = sent(service, me, f"{SHED}\n{PLAIN}\n", NOW + timedelta(days=1))
    shed = distilled(service, second["change"], claim(HOSTS, SHED))["added"][0]
    with pytest.raises(ReviewError, match="newest version"):
        erase.preview(me, second["source"])
    seen = erase.preview(me, first["source"])
    assert (seen["kept"], seen["pointed"]) == (second["source"], 1) and [item["id"] for item in seen["claims"]] == [goes]
    erased(service, me, first["source"])
    assert set(current(me)) == {stays, shed} and "marmalade" not in everything(me)
    [pointed] = [item for item in parse_page((me.root / HOSTS).read_text(), HOSTS).claims if item.id == stays]
    assert [(source.path, source.start, source.end) for source in pointed.footnote.sources] == [(second["source"], 2, 2)]
    assert json.loads((me.root / changes.envelope_path(second["source"])).read_text())["origin"]["previous"] is None
    assert service.origins(me, "projects")[FILE]["source"] == second["source"]


def test_every_older_version_goes(service, me):
    made = []
    for day, text in enumerate((f"{SECRET}\n", f"{SECRET}\n{PLAIN}\n", f"{PLAIN}\n")):
        receipt = sent(service, me, text, NOW + timedelta(days=day))
        distilled(service, receipt["change"], *([page(HOSTS), claim(HOSTS, SECRET)] if day == 0 else [claim(HOSTS, PLAIN, 2)] if day == 1 else []))
        made.append(receipt["source"])
    seen = erase.preview(me, made[1])
    assert seen["versions"] == made[:2] and seen["pointed"] == 1
    erased(service, me, made[1])
    assert "marmalade" not in everything(me) and list(current(me).values()) == [PLAIN]


def test_the_last_version_of_a_deleted_file_goes(service, me):
    receipt = sent(service, me, f"{SECRET}\n", NOW)
    distilled(service, receipt["change"], page(HOSTS), claim(HOSTS, SECRET))
    gone = {**origin(FILE, project="~/Code/orchard"), "deleted": True}
    service.batch(me, [intake.Item("No longer in its folder.\n", "text/plain", None, gone)], "test", None)
    record = service.origins(me, "projects")[FILE]
    assert record["deleted"] and "marmalade" in everything(me)
    with pytest.raises(ReviewError):
        erase.preview(me, record["source"])
    erased(service, me, receipt["source"])
    assert "marmalade" not in everything(me) and current(me) == {}


def test_the_newest_version_of_what_a_device_shared_goes(service, me):
    where = {**origin("project page", "sharing", "project-page"), "previous": None}
    result = intake.tell_batch(me, [intake.Item(SECRET + "\n", origin=where)], channel="share", budget=6000, now=NOW, newest={})
    receipt = result["results"][0]["receipt"]
    distilled(service, receipt["change"], page(HOSTS), claim(HOSTS, SECRET))
    erased(service, me, receipt["source"])
    assert current(me) == {} and "marmalade" not in everything(me)


def test_it_waits_for_a_newer_version(service, me):
    first = sent(service, me, f"{SECRET}\n", NOW)
    distilled(service, first["change"], page(HOSTS), claim(HOSTS, SECRET))
    sent(service, me, f"{PLAIN}\n", NOW + timedelta(days=1))
    with pytest.raises(ReviewError, match="waits to be distilled"):
        erase.preview(me, first["source"])


def test_a_queued_a_waiting_and_a_rejected_source_can_go(service, me):
    queued = intake.tell(me, SECRET + "\n", channel="mcp", now=NOW)
    erased(service, me, queued["source"])
    assert not changes.open_changes(me.repo) and "marmalade" not in everything(me)
    rejected = intake.tell(me, SECRET + "\n", channel="mcp", now=NOW)
    review.reject(me, rejected["change"], "sam", "it has marmalade")
    erased(service, me, rejected["source"])
    assert "marmalade" not in everything(me) and not me.repo.run("for-each-ref", changes.REJECTED_PREFIX)


def test_a_change_that_rested_on_it_is_distilled_again(service, me):
    source, [goes] = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    receipt = intake.tell(me, "The code word marmalade is now apricot.\n", channel="mcp", now=NOW + timedelta(hours=1))
    config = me.root / ".knowr" / "approvals.yaml"
    config.write_text(config.read_text().replace("action: auto\n", "action: review\n", 1))
    me.repo.commit_all("knowr: change settings")
    replacing = {"op": "replace_claim", "claim": goes, "text": "The code word is now apricot.", "sources": [{"source": "s1", "from": 1, "to": 1}], "reason": "it changed", "valid_from": None, "valid_until": None}
    assert distilled(service, receipt["change"], replacing)["status"] == "waiting"
    erased(service, me, source)
    [item] = changes.open_changes(me.repo)
    assert (item.id, item.status) == (receipt["change"], "queued")
    assert SECRET not in everything(me) and goes not in everything(me)
    assert distill.worksheet(service.index(me), service.worksheets, item.id) is not None


def test_an_archived_claim_and_a_persons_reason_go(service, me):
    source, [goes] = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    archive.archive(me, goes, "sam")
    other, _ = told(service, me, PLAIN + "\n", page("pages/reference/trees.md"), claim("pages/reference/trees.md", PLAIN), now=NOW + timedelta(hours=1))
    review.undo(me, changes.applied_from(me.repo, source), "sam", "marmalade was private")
    erased(service, me, source)
    assert "marmalade" not in everything(me) and list(current(me).values()) == [PLAIN]


def test_a_check_that_quoted_it_goes(service, me):
    source, [goes] = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    intake.tell(me, f"Check claims: {goes}\nTaken out: {SECRET.lower()}\n", channel="check", now=NOW + timedelta(hours=1))
    erased(service, me, source)
    assert "marmalade" not in everything(me) and not changes.open_changes(me.repo)


def test_failed_runs_and_worksheets_go(service, me):
    receipt = intake.tell(me, SECRET + "\n", channel="mcp", now=NOW)
    sheet = distill.worksheet(service.index(me), service.worksheets, receipt["change"])
    service.instance.failed_runs.mkdir()
    (service.instance.failed_runs / f"{receipt['change']}.json").write_text(json.dumps({"replies": [SECRET]}))
    erased(service, me, receipt["source"])
    assert not list(service.instance.failed_runs.iterdir()) and service.worksheets.get(sheet.id) is None


def test_what_still_says_it_is_named(service, me):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    other = intake.tell(me, f"- {SECRET}\nAnd more.\n", channel="mcp", now=NOW + timedelta(hours=1))
    seen = erase.preview(me, source)
    assert seen["others"] == [other["source"]]


def test_a_page_with_other_text_keeps_it(service, me):
    source, [goes] = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    text = (me.root / HOSTS).read_text()
    commit(me, {HOSTS: text.replace("## Shed\n", "Written by hand.\n\n## Shed\n")})
    erased(service, me, source)
    left = parse_page((me.root / HOSTS).read_text(), HOSTS)
    assert "Written by hand." in "\n".join(left.lines) and not left.claims and not left.section(("Shed",))


def test_merges_other_authors_and_odd_names_come_through(service, me):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    who = {"GIT_AUTHOR_NAME": "Rowan Ash", "GIT_AUTHOR_EMAIL": "rowan@example.com"}
    me.repo.run("checkout", "--quiet", "-b", "side")
    odd = 'docs/a "quoted" caf\u00e9 \\ name.md'
    (me.root / "docs").mkdir()
    (me.root / odd).write_text("# Odd\n")
    me.repo.run("add", "--all")
    me.repo.run("commit", "--quiet", "--message", "Add an odd name\n\nWith a body.", env=who)
    me.repo.run("checkout", "--quiet", "main")
    commit(me, {"docs/plain.md": "# Plain\n"})
    me.repo.run("merge", "--quiet", "--no-ff", "--no-edit", "side")
    erased(service, me, source)
    assert (me.root / odd).read_text() == "# Odd\n" and (me.root / "docs/plain.md").exists()
    assert len(me.repo.run("rev-list", "--merges", changes.MAIN).split()) == 1
    assert me.repo.run("log", "-1", "--format=%an <%ae>|%B", "side").strip() == "Rowan Ash <rowan@example.com>|Add an odd name\n\nWith a body."
    me.repo.run("fsck", "--strict", "--no-dangling")


def test_remote_branches_go_and_are_named(service, me):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    me.repo.run("update-ref", "refs/remotes/origin/main", me.repo.head())
    assert erase.preview(me, source)["pushed"]
    erased(service, me, source)
    assert "marmalade" not in everything(me) and not me.repo.run("for-each-ref", "refs/remotes/")


def test_it_refuses_what_it_cant_do(service, me):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    with pytest.raises(ReviewError, match="no source"):
        erase.preview(me, "raw/2026/12/none.md")
    check = intake.tell(me, "Check claims: k111111, k222222\n", channel="check", now=NOW)
    with pytest.raises(ReviewError, match="wrote"):
        erase.preview(me, check["source"])
    key = erase.preview(me, source)["key"]
    intake.tell(me, SECRET + " Really.\n" + SECRET + "\n", channel="mcp", now=NOW)
    with pytest.raises(ReviewError, match="look again"):
        service.erase(me, source, key, "sam")
    (me.root / HOSTS).write_text("changed by hand\n")
    with pytest.raises(ReviewError, match="local changes"):
        erased(service, me, source)
    me.repo.run("stash")
    with pytest.raises(ReviewError, match="refs/stash"):
        erase.preview(me, source)


def test_it_waits_for_the_model(service, me, monkeypatch):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    monkeypatch.setattr(service.health, "distilling", lambda space: space == me.id)
    with pytest.raises(ApiError, match="being distilled"):
        erased(service, me, source)


STEPS = ["importing", "moves", "_check", "update-ref", "read-tree", "failed runs", "rebuild", "purge_all"]


@pytest.mark.parametrize("step", STEPS)
def test_an_interrupted_erase_changes_nothing_or_is_finished(service, me, monkeypatch, step):
    _, [stays] = told(service, me, PLAIN + "\n", page(HOSTS), claim(HOSTS, PLAIN))
    source, _ = told(service, me, SECRET + "\n", claim(HOSTS, SECRET), now=NOW + timedelta(hours=1))
    before = me.repo.run("for-each-ref"), (me.root / HOSTS).read_text(), current(me)
    key = erase.preview(me, source)["key"]

    class Stopped(BaseException):
        pass

    def stop(*_, **__):
        raise Stopped

    with monkeypatch.context() as patch:
        if step in ("importing", "purge_all"):
            patch.setattr(type(me.repo), step, stop)
        elif step == "moves":
            patch.setattr(erase.Rewriting, step, stop)
        elif step == "_check":
            patch.setattr(erase, step, stop)
        elif step == "rebuild":
            patch.setattr(service.index(me), step, stop)
        elif step == "failed runs":
            patch.setattr(type(service.instance.failed_runs), "glob", stop)
        else:
            run = type(me.repo).run
            patch.setattr(type(me.repo), "run", lambda self, *args, **more: stop() if args[0] == step and "--stdin" in args or args[0] == step == "read-tree" and "--reset" in args else run(self, *args, **more))
        with pytest.raises(Stopped):
            service.erase(me, source, key, "sam")
    moved = STEPS.index(step) > STEPS.index("update-ref")
    assert erase.pending(me) == (STEPS.index(step) >= STEPS.index("update-ref"))
    if not moved:
        assert (me.repo.run("for-each-ref"), (me.root / HOSTS).read_text(), current(me)) == before
    service.warm()
    assert not erase.pending(me) and not me.repo.run("status", "--porcelain")
    me.repo.run("fsck", "--strict", "--no-dangling")
    if moved:
        assert "marmalade" not in everything(me) and current(me) == {stays: PLAIN}
    else:
        assert (me.repo.run("for-each-ref"), (me.root / HOSTS).read_text(), current(me)) == before
        erased(service, me, source)
        assert "marmalade" not in everything(me)


def test_the_new_history_is_read_before_anything_moves(service, me, monkeypatch):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    before = me.repo.run("for-each-ref")
    monkeypatch.setattr(erase, "_page", lambda *_: True)
    with pytest.raises(RuntimeError, match="nothing changed"):
        erased(service, me, source)
    assert me.repo.run("for-each-ref") == before and not erase.pending(me)


def test_packed_objects_go_too(service, me):
    source, _ = told(service, me, SECRET + "\n", page(HOSTS), claim(HOSTS, SECRET))
    me.repo.run("gc", "--quiet")
    blob = me.repo.run("rev-parse", f"{changes.MAIN}:{source}").strip()
    erased(service, me, source)
    with pytest.raises(GitError):
        me.repo.run("cat-file", "-e", blob)
    for path in (me.root / ".git" / "objects").glob("??/*"):
        assert b"marmalade" not in zlib.decompress(path.read_bytes())
