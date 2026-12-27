"""Links between two knowrs: copies that arrive, stay when the other is away, and go when they're taken back."""

import pytest
import yaml

from knowr.ask import ask
from knowr.client import RemoteClient
from knowr.links import LinkError, Links

KILN = "The kiln in the shed fires at cone 6."


@pytest.fixture
def server(serve):
    """A knowr that keeps two spaces, with a claim in one."""
    served = serve().start()
    assert served.cli("space", "create", "ferns").returncode == 0
    write(served, "me", "kiln", "k111111", KILN)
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
    """Links the laptop's knowr to the server's, and returns the token's client."""
    token = server.client("copies", "copy", *(spaces or ("me", "ferns")), type="copy", device="laptop")
    links.add(f"http://127.0.0.1:{server.port}", token)
    links.update()
    return token


def held(links) -> list[str]:
    return sorted(copy.index.space.name for copy in links.copies())


def on_disk(links) -> list:
    return [path for path in links.folder.rglob("*") if path.is_file()]


def test_a_copy_arrives_and_follows_the_space(server, links):
    linked(server, links)
    assert held(links) == ["ferns", "me"]
    (kiln,) = [copy for copy in links.copies() if copy.index.space.name == "me"]
    assert "cone 6" in ask(kiln.index, "kiln") and not kiln.link.rules
    etag, checked = kiln.index.etag, kiln.index.checked
    links.update()
    assert kiln.index.etag == etag and kiln.index.checked > checked
    write(server, "me", "ferns", "k222222", "The ferns get water on Sundays.")
    links.update()
    assert kiln.index.etag != etag and "Sundays" in ask(kiln.index, "ferns water")
    log = server.cli("client", "list").stdout
    assert "copies" in log


def test_what_left_the_space_is_in_no_file(server, links):
    linked(server, links)
    assert any(KILN.encode() in path.read_bytes() for path in on_disk(links))
    write(server, "me", "kiln", "k333333", "The kiln was sold.")
    links.update()
    assert held(links) == ["ferns", "me"] and not any(b"cone 6" in path.read_bytes() for path in on_disk(links))


def test_only_a_change_is_sent(server, links):
    token = linked(server, links)
    client = RemoteClient(f"http://127.0.0.1:{server.port}", token)
    body, etag = client.newer("s", "me", "copy")
    assert body and client.newer("s", "me", "copy", etag=etag) is None
    assert client.newer("s", "me", "copy", etag='"other"')[1] == etag


def test_a_copy_client_can_do_nothing_else(server):
    token = server.client("copies", "copy", "me", type="copy", device="laptop")
    for path, body in (("ask", {"query": "kiln"}), ("tell", {"source": "x"}), ("batch", {"sources": []}), ("distill", {})):
        assert server.http("POST", f"/v0/s/me/{path}", body, token=token).status == 403, path
    assert server.http("GET", "/v0/s/ferns/copy", token=token).status == 404
    agent = server.client("agent", "read", "me")
    assert server.http("GET", "/v0/s/me/copy", token=agent).status == 403


def test_copies_stay_while_the_other_knowr_is_away(server, links):
    linked(server, links)
    server.stop()
    links.update()
    assert held(links) == ["ferns", "me"] and "can't reach" in links.shown()[0]["problem"]
    links.close()
    again = Links(links.root, links.folder.parent)
    (kiln,) = [copy for copy in again.copies() if copy.index.space.name == "me"]
    assert "cone 6" in ask(kiln.index, "kiln")
    server.start()
    again.update()
    assert again.shown()[0]["problem"] is None and held(again) == ["ferns", "me"]
    again.close()


def test_a_lost_space_goes_and_the_others_stay(server, links):
    linked(server, links)
    assert server.cli("client", "set", "copies", "--space", "ferns").returncode == 0
    links.update()
    assert held(links) == ["ferns"] and not any(KILN.encode() in path.read_bytes() for path in on_disk(links))
    assert {path.name.partition(".")[0] for path in on_disk(links)} == {server.space_id("ferns")}


def test_a_refused_token_takes_every_copy(server, links):
    linked(server, links)
    assert server.cli("client", "remove", "copies").returncode == 0
    links.update()
    assert held(links) == [] and on_disk(links) == []
    assert "refuses" in links.shown()[0]["problem"]


def test_something_in_front_that_refuses_takes_nothing(server, links, monkeypatch):
    linked(server, links)
    from knowr.client import ServiceError

    for status in (401, 403, 404, 502):
        monkeypatch.setattr(RemoteClient, "get", lambda self, *parts, status=status, **more: (_ for _ in ()).throw(ServiceError(status, "a proxy's page")))
        links.update()
        assert held(links) == ["ferns", "me"], status


def test_it_never_copies_a_space_it_keeps(server, tmp_path):
    root = tmp_path / "copied"
    root.mkdir()
    links = Links(root, tmp_path / "copied-cache", keeps=lambda: (server.space_id("me"),))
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
    assert links.all() == [] and list(links.root.iterdir()) == []
