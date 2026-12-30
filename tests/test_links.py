"""Links between two knowrs: copies that arrive, stay when the other is away, and go when they're taken back."""

import json
from datetime import timedelta

import pytest
import yaml

from knowr.ask import ask
from knowr.client import RemoteClient, ServiceError
from knowr.links import LinkError, Links
from tests.test_activity import soon

KILN = "The kiln in the shed fires at cone 6."


@pytest.fixture
def server(serve):
    """A knowr that keeps two spaces, with a claim in one."""
    served = serve().start()
    for name in ("barn", "ferns"):
        assert served.cli("space", "create", name).returncode == 0
    write(served, "barn", "kiln", "k111111", KILN)
    return served


def write(served, space: str, page: str, claim: str, text: str) -> None:
    """Has a person write a claim on a page of a space."""
    from knowr.git import Repo

    root = served.root / "data" / "spaces" / space
    path = root / "pages" / "reference" / f"{page}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"# {page.capitalize()}\n\n- {text}[^{claim}]\n\n[^{claim}]: raw/2026/12/x-00000000.md#L1\n")
    repo = Repo(root)
    repo.run("add", "--all")
    repo.run("commit", "--quiet", "--message", "edit")


@pytest.fixture
def links(tmp_path):
    root = tmp_path / "laptop"
    root.mkdir()
    made = Links(root, tmp_path / "laptop-cache", keeps=lambda: ())
    yield made
    made.close()


def linked(server, links, *spaces: str) -> str:
    """Links the laptop's knowr to the server's, accepts what that offers, and returns the token's client."""
    token = server.client("copies", "copy", *(spaces or ("barn", "ferns")), type="link", device="laptop")
    links.add(f"http://127.0.0.1:{server.port}", token)
    links.update()
    accept(links)
    return token


def accept(links) -> None:
    for offered in links.offered():
        links.answer(offered.id, True)


def held(links) -> list[str]:
    return sorted(copy.index.space.name for copy in links.copies())


def on_disk(links) -> list:
    return [path for path in links.folder.rglob("*") if path.is_file()]


def test_a_copy_arrives_and_follows_the_space(server, links):
    linked(server, links)
    assert held(links) == ["barn", "ferns"]
    (kiln,) = [copy for copy in links.copies() if copy.index.space.name == "barn"]
    assert "cone 6" in ask(kiln.index, "kiln") and not kiln.link.rules
    etag, checked = kiln.index.etag, kiln.index.checked
    links.update()
    assert kiln.index.etag == etag and kiln.index.checked > checked
    write(server, "barn", "ferns", "k222222", "The ferns get water on Sundays.")
    links.update()
    assert kiln.index.etag != etag and "Sundays" in ask(kiln.index, "ferns water")
    log = server.cli("client", "list").stdout
    assert "copies" in log


def test_what_left_the_space_is_in_no_file(server, links):
    linked(server, links)
    assert any(KILN.encode() in path.read_bytes() for path in on_disk(links))
    write(server, "barn", "kiln", "k333333", "The kiln was sold.")
    links.update()
    assert held(links) == ["barn", "ferns"] and not any(b"cone 6" in path.read_bytes() for path in on_disk(links))


def test_only_a_change_is_sent(server, links):
    token = linked(server, links)
    client = RemoteClient(f"http://127.0.0.1:{server.port}", token)
    body, etag = client.newer("s", "barn", "copy")
    assert body and client.newer("s", "barn", "copy", etag=etag) is None
    assert client.newer("s", "barn", "copy", etag='"other"')[1] == etag


def test_a_copy_client_can_do_nothing_else(server):
    token = server.client("copies", "copy", "barn", type="link", device="laptop")
    assert server.http("GET", "/v0/s/barn/copy", token=token).status == 404
    server.accepts(token)
    for path, body in (("ask", {"query": "kiln"}), ("tell", {"source": "x"}), ("batch", {"sources": []}), ("distill", {})):
        assert server.http("POST", f"/v0/s/barn/{path}", body, token=token).status == 403, path
    assert server.http("GET", "/v0/s/ferns/copy", token=token).status == 404
    agent = server.client("agent", "read", "barn")
    assert server.http("GET", "/v0/s/barn/copy", token=agent).status == 403


def test_copies_stay_while_the_other_knowr_is_away(server, links):
    linked(server, links)
    server.stop()
    links.update()
    shown = links.shown()[0]
    assert held(links) == ["barn", "ferns"] and "can't reach" in shown["away"] and shown["problem"] is None
    links.close()
    again = Links(links.root, links.folder.parent)
    (kiln,) = [copy for copy in again.copies() if copy.index.space.name == "barn"]
    assert "cone 6" in ask(kiln.index, "kiln")
    server.start()
    again.update()
    assert again.shown()[0]["away"] is None and held(again) == ["barn", "ferns"]
    again.close()


def test_what_fails_for_one_space_doesnt_keep_the_others(server, links, monkeypatch):
    linked(server, links, "barn", "ferns")
    barn, ferns = server.space_id("barn"), server.space_id("ferns")
    links._note(links.all()[0].id, ferns, None)
    links._drop(links.all()[0].id, ferns)
    write(server, "barn", "kiln", "k222222", "The kiln was sold.")
    given = RemoteClient.post

    def refuses(self, *parts, **more):
        if parts == ("answer",):
            raise ServiceError(404, "there's no such path")
        return given(self, *parts, **more)

    with monkeypatch.context() as older:
        older.setattr(RemoteClient, "post", refuses)
        links.update()
    [copy] = links.copies()
    assert copy.index.space.id == barn and "sold" in ask(copy.index, "kiln") and ferns in links.shown()[0]["problem"]
    links.update()
    assert links.shown()[0]["problem"] is None
    accept(links)
    newer = RemoteClient.newer

    def fails(self, *parts, **more):
        if parts[1] == min(barn, ferns):
            raise ServiceError(status, "it can't be read")
        return newer(self, *parts, **more)

    monkeypatch.setattr(RemoteClient, "newer", fails)
    for status, problem in ((500, False), (400, True)):
        before = {copy.index.space.id: copy.index.checked for copy in links.copies()}
        links.update()
        after = {copy.index.space.id: copy.index.checked for copy in links.copies()}
        assert after[max(barn, ferns)] > before[max(barn, ferns)] and after[min(barn, ferns)] == before[min(barn, ferns)]
        shown = links.shown()[0]
        assert bool(shown["problem"]) == problem and (problem or "can't be read" in shown["away"])


def test_a_lost_space_goes_and_the_others_stay(server, links):
    linked(server, links)
    assert server.cli("client", "set", "laptop-copies", "--no-space", "barn").returncode == 0
    links.update()
    assert held(links) == ["ferns"] and not any(KILN.encode() in path.read_bytes() for path in on_disk(links))
    assert {path.name.partition(".")[0] for path in on_disk(links)} == {server.space_id("ferns")}


def test_a_refused_token_takes_every_copy(server, links):
    linked(server, links)
    assert server.cli("client", "remove", "laptop-copies").returncode == 0
    links.update()
    assert held(links) == [] and on_disk(links) == []
    assert "refuses" in links.shown()[0]["problem"]


def test_something_in_front_that_refuses_takes_nothing(server, links, monkeypatch):
    linked(server, links)
    from knowr.client import ServiceError

    for status in (401, 403, 404, 502):
        monkeypatch.setattr(RemoteClient, "get", lambda self, *parts, status=status, **more: (_ for _ in ()).throw(ServiceError(status, "a proxy's page")))
        links.update()
        assert held(links) == ["barn", "ferns"], status


def test_it_never_copies_a_space_it_keeps(server, tmp_path):
    root = tmp_path / "copied"
    root.mkdir()
    links = Links(root, tmp_path / "copied-cache", keeps=lambda: (server.space_id("barn"),))
    linked(server, links)
    assert held(links) == ["ferns"] and "keeps itself" in links.shown()[0]["problem"]
    links.close()


def test_the_token_is_only_in_its_own_file(server, links):
    token = linked(server, links)
    (link,) = links.all()
    assert yaml.safe_load((links.root / "links.yaml").read_text())["links"][0]["url"] == link.url
    key = links.root / f"link-{link.id}.key"
    assert key.read_text().strip() == token and key.stat().st_mode & 0o777 == 0o600
    assert not [path for path in links.root.iterdir() if path != key and token in path.read_text()]
    links.remove(link.url)
    assert [path.name for path in links.root.iterdir()] == ["links.yaml"] and on_disk(links) == [] and links.all() == []


def test_a_link_that_doesnt_work_isnt_kept(server, links):
    for url, token in ((f"http://127.0.0.1:{server.port}", "knowr_" + "a" * 52), ("http://knowr.example", "knowr_" + "a" * 52), (f"http://127.0.0.1:{server.port}", "nonsense")):
        with pytest.raises(LinkError):
            links.add(url, token)
    with pytest.raises(LinkError, match="a client of type agent, and a link needs one of type link"):
        links.add(f"http://127.0.0.1:{server.port}", server.client("codex", "read"))
    assert links.all() == [] and list(links.root.iterdir()) == []


def test_a_link_is_checked_before_theres_a_token(server, links):
    url = f"http://127.0.0.1:{server.port}"
    links.check(url)
    assert list(links.root.iterdir()) == []
    for wrong in ("http://knowr.example", "http://127.0.0.1:9", "nonsense"):
        with pytest.raises(LinkError):
            links.check(wrong)
    linked(server, links)
    with pytest.raises(LinkError, match="already"):
        links.check(f"{url}/")


@pytest.fixture
def second(serve, server):
    """A knowr on another device, linked to the server's, which gives it the barn space and the user's own."""
    assert server.cli("space", "create", "everywhere", "--user").returncode == 0
    write(server, "everywhere", "tea", "k444444", "Tea is at four.")
    write(server, "me", "secret", "k555555", "The desk drawer sticks.")
    token = server.client("copies", "copy", type="link", device="laptop")
    server.gives("barn", device="laptop", permissions=("ask",))
    served = serve().start()
    made = served.cli("link", f"http://127.0.0.1:{server.port}", "--rules", input=token + "\n")
    assert made.returncode == 0, made.stderr
    assert "It offers barn." in made.stdout and "It offers everywhere." in made.stdout and "Copied" not in made.stdout
    for name in ("barn", "everywhere"):
        done = served.cli("sharing", "accept", name, "--yes")
        assert done.returncode == 0 and f"Accepted {name}." in done.stdout, done.stderr
    return served


def asked(served, space: str, token: str | None = None, **body):
    path, body = f"/v0/s/{space}/ask", {"query": "kiln cone", **body}
    return served.http("POST", path, body, token=token) if token else served.local("POST", path, body)


def test_a_knowr_answers_from_its_copies(server, second):
    agent = second.client("laptop-codex")
    server.stop()
    listed = second.http("GET", "/v0/spaces", token=agent).body
    assert [(copy["name"], copy["kind"], copy["rules"]) for copy in listed["copies"]] == [("barn", "shared", True), ("everywhere", "user", True)]
    assert [space["name"] for space in listed["spaces"]] == ["me"], "the server's own space isn't copied"
    for which in ("barn", server.space_id("barn")):
        assert "cone 6" in asked(second, which, agent).body["text"], which
    assert "four" in asked(second, "user", agent, query="tea").body["text"]
    assert "cone 6" in asked(second, "barn").body["text"], "the user can ask too"
    assert "barn:" in second.http("GET", "/v0/instructions", token=agent).body["instructions"]
    past = asked(second, "barn", agent, as_of="2026-12-01").body["text"]
    assert "is a copy without past claims" in past and "cone 6" not in past
    assert "cone 6" in asked(second, "_", agent).body["text"], "naming no space asks the copies too"


def test_a_question_to_a_copy_is_in_both_logs(server, second):
    folder = second.root / "data"
    (folder / "config.yaml").write_text((folder / "config.yaml").read_text() + "logs:\n  debug: true\n")
    assert "cone 6" in asked(second, "barn", second.client("laptop-codex"), query="which cone is it").body["text"]
    kept = lambda name: [json.loads(line) for path in (folder / "logs" / name).glob("*/*/*.jsonl") for line in path.read_text().splitlines()]
    [text] = soon(lambda: [item for item in kept("debug") if item["query"] == "which cone is it"])
    [line] = [item for item in kept("access") if item["id"] == text["id"]]
    assert line["spaces"] == [server.space_id("barn")] and "cone 6" in text["answer"] and not text["redacted"]


def test_a_copy_is_only_read(server, second):
    agent = second.client("laptop-codex")
    refused = second.http("POST", "/v0/s/barn/distill", {}, token=agent)
    assert refused.status == 403 and "is kept on" in refused.body["error"]
    told = second.http("POST", "/v0/s/barn/tell", {"source": "The kiln is blue."}, token=agent)
    assert told.status == 200 and told.body["kept_in"].startswith("me, this device's own space")
    assert second.local("GET", "/v0/admin/s/barn/review").status in (403, 404)
    assert list(second.local("GET", "/v0/admin/health").body["distilling"]["spaces"]) == ["me"], "no model is sent a copy to distill"


def test_an_agent_with_spaces_of_its_own_gets_no_copy(server, second):
    listed = second.client("narrow", "read", "me")
    elsewhere = second.client("codex-shed", "read", device="shed")
    tells = second.client("tells", "tell")
    assert second.cli("client", "set", "tells", "--space", "me", "--allow", "ask").returncode == 0
    for token in (listed, elsewhere, tells):
        assert asked(second, "barn", token).status == 404
        assert second.http("GET", "/v0/spaces", token=token).body["copies"] == []


def test_a_devices_own_space_isnt_given(server):
    token = server.client("copies", "copy", type="link", device="laptop")
    listed = server.http("GET", "/v0/spaces", token=token).body
    assert listed["spaces"] == listed["offers"] == []
    for space in ("laptop", "me"):
        assert server.http("GET", f"/v0/s/{server.space_id(space)}/copy", token=token).status == 404
        assert server.http("POST", "/v0/answer", {"space": server.space_id(space), "answer": "accepted"}, token=token).status == 404


def test_links_are_listed_shown_and_removed(server, second):
    url = f"http://127.0.0.1:{server.port}"
    listed = second.cli("link")
    assert listed.returncode == 0 and url in listed.stdout and "barn, everywhere" in listed.stdout
    [link] = second.local("GET", "/v0/admin/health").body["links"]
    assert link["url"] == url and link["problem"] is None and {copy["device"] for copy in link["copies"]} == {"another device"}
    folder = second.root / "cache" / "copies"
    assert any(path.is_file() for path in folder.rglob("*"))
    again = second.cli("link", url, input="knowr_" + "a" * 52 + "\n")
    assert again.returncode != 0 and "already" in again.stderr
    assert "already" in second.cli("link", url, input="\n").stderr, "it says so before anyone types a code"
    assert "no link" in second.cli("link", "https://elsewhere.example", "--remove").stderr
    assert " laptop-copies " in server.cli("client", "list").stdout
    removed = second.cli("link", url, "--remove")
    assert removed.returncode == 0 and "may still work" not in removed.stdout, removed.stderr
    assert " laptop-copies " not in server.cli("client", "list").stdout and "laptop" in server.cli("device", "list").stdout, "only the client goes"
    assert not [path for path in folder.rglob("*") if path.is_file()] and not list((second.root / "data").glob("link-*"))
    assert "No links" in second.cli("link").stdout and asked(second, "barn").status == 404


def test_a_link_goes_even_if_its_token_cant_be_ended(server, second):
    server.stop()
    removed = second.cli("link", f"http://127.0.0.1:{server.port}", "--remove")
    assert removed.returncode == 0 and "may still work there" in removed.stdout and "knowr client remove" in removed.stdout
    assert not list((second.root / "data").glob("link-*")) and asked(second, "barn").status == 404


def test_a_link_goes_from_a_knowr_that_cant_end_a_token(server, links, monkeypatch):
    """One without the route answers as knowr does for any path it doesn't have."""
    token = linked(server, links)
    [link] = links.all()
    sent = RemoteClient.delete
    monkeypatch.setattr(RemoteClient, "delete", lambda client, *parts: sent(client, "not-a-route"))
    assert server.http("DELETE", "/v0/not-a-route", token=token).status == 404
    assert links.remove(link.url) == (link, False)
    assert not links.all() and not on_disk(links) and not list(links.folder.parent.glob("link-*"))
    assert server.http("GET", "/v0/spaces", token=token).status == 200, "the token is left for a person to end"


def test_a_copy_client_ends_only_itself(server):
    token, agent = server.client("copies", "copy", type="link", device="laptop"), server.client("codex-shed")
    assert server.http("DELETE", "/v0/client", token=agent).status == 403 and server.local("DELETE", "/v0/client").status == 403
    assert server.http("DELETE", "/v0/client", token=token).body == {"removed": True}
    assert server.http("GET", "/v0/spaces", token=token).status == 401 and server.http("GET", "/v0/spaces", token=agent).status == 200


def test_a_knowr_thats_long_away_is_a_problem(server, links, monkeypatch):
    linked(server, links)
    server.stop()
    links.update()
    assert links.shown()[0]["problem"] is None
    monkeypatch.setattr("knowr.links.QUIET", timedelta(0))
    assert "hasn't answered" in links.shown()[0]["problem"]


# Accepting


def spied(monkeypatch) -> list[tuple]:
    """What a knowr asks of another: the paths it reads, and what it sends."""
    asked = []
    get, newer, post = RemoteClient.get, RemoteClient.newer, RemoteClient.post
    monkeypatch.setattr(RemoteClient, "get", lambda self, *parts, **more: asked.append(parts) or get(self, *parts, **more))
    monkeypatch.setattr(RemoteClient, "newer", lambda self, *parts, **more: asked.append(parts) or newer(self, *parts, **more))
    monkeypatch.setattr(RemoteClient, "post", lambda self, *parts, **more: asked.append(parts) or post(self, *parts, **more))
    return asked


def test_nothing_comes_before_its_accepted(server, links, monkeypatch):
    asked = spied(monkeypatch)
    token = server.client("copies", "copy", "barn", "ferns", type="link", device="laptop")
    links.add(f"http://127.0.0.1:{server.port}", token)
    for _ in range(2):
        links.update()
    assert set(asked) == {("spaces",)} and held(links) == [] and on_disk(links) == []
    [barn] = [offered for offered in links.offered() if offered.name == "barn"]
    assert (barn.kind, barn.pages, barn.claims, barn.permissions) == ("shared", 1, 1, ("ask",))
    listed = server.http("GET", "/v0/spaces", token=token)
    assert "Kiln" not in json.dumps(listed.body) and "cone" not in json.dumps(listed.body), "no title or claim is in an offer"
    assert links.answer("Barn", True) == ("barn", True)
    assert held(links) == ["barn"] and [offered.name for offered in links.offered()] == ["ferns"]
    assert server.http("GET", "/v0/s/ferns/copy", token=token).status == 404


def test_a_space_thats_declined_or_left_is_gone(server, links):
    token = linked(server, links)
    assert links.answer("barn", False) == ("barn", True)
    assert held(links) == ["ferns"] and not any(KILN.encode() in path.read_bytes() for path in on_disk(links))
    assert [(offered.name, offered.declined) for offered in links.offered()] == [("barn", True)]
    assert server.http("GET", "/v0/s/barn/copy", token=token).status == 404
    assert links.answer("barn", True) == ("barn", True) and held(links) == ["barn", "ferns"]


def test_leaving_a_space_while_the_other_knowr_is_away(server, links):
    token = linked(server, links)
    server.stop()
    assert links.answer("barn", False) == ("barn", False) and held(links) == ["ferns"]
    server.start()
    assert server.http("GET", "/v0/s/barn/copy", token=token).status == 200
    links.update()
    assert server.http("GET", "/v0/s/barn/copy", token=token).status == 404 and held(links) == ["ferns"]


def test_a_space_thats_given_again_asks_again(server, links):
    linked(server, links)
    assert server.cli("device", "set", "laptop", "--no-space", "barn").returncode == 0
    links.update()
    server.gives("barn", device="laptop")
    links.update()
    assert held(links) == ["ferns"] and [offered.name for offered in links.offered()] == ["barn"]


def test_only_a_linked_knowr_answers(server):
    agent = server.client("codex-shed", "write", "barn", device="shed")
    for answer in ({"space": server.space_id("barn"), "answer": "accepted"}, {"space": "barn"}):
        assert server.http("POST", "/v0/answer", answer, token=agent).status in (400, 403)
    token = server.client("copies", "copy", "barn", type="link", device="laptop")
    for space in (server.space_id("ferns"), "s_aaaaaaaaaaaa", server.space_id("me")):
        assert server.http("POST", "/v0/answer", {"space": space, "answer": "accepted"}, token=token).status == 404
