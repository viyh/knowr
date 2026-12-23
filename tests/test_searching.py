"""The search model someone chooses: one that a server runs, the choice and its settings, and what Health says."""

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from knowr import searching, settings
from knowr.ask import answer
from knowr.choice import ChoiceError
from knowr.index import Index
from knowr.instance import Instance
from knowr.searching import SAMPLES, Search
from tests.test_index import commit, page
from tests.test_meaning import wait_for

TOPICS = {
    "lock": ("laptop", "encryption", "stolen", "notebook"), "food": ("lunch", "taco", "eat"), "sign": ("password", "sign-in"), "shop": ("shop", "saturday", "weekends"),
    "bill": ("billing", "invoices"), "heat": ("heating", "boiler"), "oven": ("bread", "loaves"), "copy": ("backups",), "pets": ("dog", "animals"), "rail": ("train", "rail"),
}  # fmt: skip
QUERY = "what if my notebook is stolen"


def vector(text):
    words = text.lower()
    return [2.0 * any(word in words for word in topic) for topic in TOPICS.values()] + [1.0]


class Server(ThreadingHTTPServer):
    """An embeddings API whose vectors count a few topics."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.asked, self.status, self.change = [], 200, lambda data: data
        self.url = f"http://127.0.0.1:{self.server_port}/v1"
        threading.Thread(target=self.serve_forever, daemon=True).start()


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.asked.append((self.path, self.headers.get("Authorization"), body))
        data = self.server.change([{"index": number, "embedding": vector(text)} for number, text in enumerate(body["input"])][::-1])
        self.send_response(self.server.status)
        self.end_headers()
        self.wfile.write(json.dumps({"data": data}).encode())

    def log_message(self, *_):
        pass


@pytest.fixture
def server():
    found = Server()
    yield found
    found.shutdown()
    found.server_close()


@pytest.fixture
def instance(tmp_path):
    made = Instance(tmp_path / "data", tmp_path / "cache")
    made.init()
    return made


def add(instance, server, *lines):
    fields = ["adapter: embeddings", f"url: {server.url}", "model: tiny", *lines]
    (instance.root / "models.yaml").write_text("version: 0\nmodels:\n  mine:\n" + "".join(f"    {line}\n" for line in fields))


@pytest.fixture
def near(instance, server):
    """The space's index and its search model, which the server runs."""
    add(instance, server, "query_prefix: \"query: \"", "passage_prefix: \"passage: \"", "settings: {dimensions: 11}")
    search = Search(instance)
    assert search.use("mine") == "built-in"
    space = instance.space("me")
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", "Laptops use full-disk encryption.", None), ("Food", "k222222", "The team orders tacos on Fridays.", None), title="Office")})
    index = Index(space, search.model)
    index.refresh()
    wait_for(lambda: index.progress == (2, 2))
    return index, search


def found(index, query=QUERY, **how):
    return [item.claim_id for item in answer(index, query, **how).shown]


def test_a_served_model_finds_claims_by_meaning(near, server):
    index, search = near
    assert found(index) == ["k111111"] and found(index, min_terms=5) == ["k111111"]
    path, key, body = server.asked[-1]
    assert (path, key) == ("/v1/embeddings", None) and body == {"dimensions": 11, "model": "tiny", "input": [f"query: {QUERY}"]}
    assert any(body["input"][0].startswith("passage: Office > ") for _, _, body in server.asked)
    status = search.status([index.progress])
    assert (status["status"], status["read"], status["claims"], status["dimensions"], status["searches"]) == ("ready", 2, 2, 11, 2)


def test_cutoffs_come_from_the_samples_unless_theyre_set(near, instance, server):
    index, search = near
    low, high = search.model().cutoffs
    assert 0 < low < high < 1 and search.status([])["cutoffs"] == [low, high]
    before = len(server.asked)
    add(instance, server, "query_prefix: \"query: \"", "passage_prefix: \"passage: \"", "settings: {dimensions: 11}", "cutoff: 1", "notes_cutoff: 0.5")
    assert found(index) == [] and search.status([])["cutoffs"] == [1, 0.5] and search.status([])["automatic"] == [low, high]
    assert len(server.asked) == before + 1 and index.progress == (2, 2)


def test_a_server_that_goes_away_leaves_word_search_until_it_answers(near, server):
    index, search = near
    server.status = 500
    assert found(index) == [] and found(index, "encryption") == ["k111111"]
    status = search.status([index.progress])
    assert status["status"] == "problem" and "answered 500" in status["problem"]
    asked = len(server.asked)
    found(index)
    assert len(server.asked) == asked
    server.status, search.model()._again = 200, 0
    assert found(index) == ["k111111"] and search.status([index.progress])["status"] == "ready"


def test_waking_connects_before_a_search_and_notices_when_a_server_is_back(near, instance, server):
    index, _ = near
    fresh = Search(instance)
    assert fresh.status([index.progress])["status"] == "connecting"
    server.status = 500
    fresh.wake()
    assert fresh.status([index.progress])["status"] == "problem"
    server.status, fresh.model()._again = 200, 0
    fresh.wake()
    status = fresh.status([index.progress])
    assert status["status"] == "ready" and status["cutoffs"] and status["searches"] == 0
    asked = len(server.asked)
    fresh.wake()
    assert len(server.asked) == asked


def longer(data):
    return [{**item, "embedding": [*item["embedding"], 0.5]} for item in data]


def test_a_server_whose_model_changed_is_read_again_after_a_restart(near, instance, server):
    index, _ = near
    server.change = longer
    index.model = Search(instance).model
    assert found(index, "encryption") == ["k111111"]
    index.refresh()
    wait_for(lambda: index.progress == (2, 2))
    assert found(index) == ["k111111"]


def test_reconnecting_and_rereading_takes_on_a_changed_model(near, server):
    index, search = near
    server.change = longer
    assert found(index) == [] and "need a reindex" in search.status([index.progress])["problem"]
    search.reconnect()
    index.reread()
    wait_for(lambda: index.progress == (2, 2))
    assert found(index) == ["k111111"] and search.status([index.progress])["dimensions"] == 12


def test_reconnecting_keeps_what_there_is_when_the_server_cant_answer(near, server):
    index, search = near
    server.status = 500
    with pytest.raises(ChoiceError, match="answered 500"):
        search.reconnect()
    server.status = 200
    assert index.progress == (2, 2) and found(index) == ["k111111"]


def test_vectors_asked_for_before_a_reread_arent_added_after_it(near, server):
    index, _ = near
    asked, go = threading.Event(), threading.Event()

    def slow(data):
        if not asked.is_set():
            asked.set()
            go.wait(10)
            return [{**item, "embedding": [1.0] * len(item["embedding"])} for item in data]
        return data

    server.change = slow
    index.reread()
    assert asked.wait(10)
    index.reread()
    assert index.progress == (0, 2)
    go.set()
    wait_for(lambda: index.progress == (2, 2))
    assert found(index) == ["k111111"]


def test_another_model_reads_every_claim_again(near, instance, server):
    index, search = near
    add(instance, server, "settings: {dimensions: 11, version: 2}")
    index.refresh()
    wait_for(lambda: index.progress == (2, 2))
    assert found(index) == ["k111111"]
    assert not any(text.startswith("passage: ") for _, _, body in server.asked[-3:] for text in body["input"])


@pytest.mark.parametrize(
    ("change", "problem"),
    [
        (lambda data: data[1:], "without a vector for each text"),
        (lambda data: [{**item, "embedding": [0.0, 0.0]} for item in data], "without a vector for each text"),
        (lambda data: [{**item, "embedding": [1.0] * (item["index"] + 1)} for item in data], "without a vector for each text"),
        (lambda data: {"error": "no"}, "without a vector for each text"),
        (lambda data: [{**item, "embedding": [1.0, 1.0]} for item in data], "don't tell which text belongs together"),
    ],
)
def test_a_model_that_cant_search_isnt_chosen(instance, server, change, problem):
    add(instance, server)
    server.change = change
    with pytest.raises(ChoiceError, match=problem):
        Search(instance).use("mine")
    assert searching.chosen(instance) == "built-in"


def test_a_key_is_sent_and_a_missing_one_keeps_the_model_from_being_chosen(instance, server):
    add(instance, server, "api_key_file: api.key")
    with pytest.raises(ChoiceError, match="can't search yet: .*can't read the key file"):
        Search(instance).use("mine")
    (instance.root / "api.key").write_text("made-up-value\n")
    Search(instance).use("mine")
    assert server.asked[-1][1] == "Bearer made-up-value"


def test_turning_it_off_answers_as_word_search_does(instance, search_model):
    search = Search(instance)
    space = instance.space("me")
    commit(space, {"pages/reference/notes.md": page(("Disks", "k111111", "Laptops use full-disk encryption.", None), title="Office")})
    index = Index(space, search.model)
    query = "what keeps data safe if my notebook gets stolen"
    assert found(index, query) == ["k111111"] and search.status([])["status"] == "ready"
    shown = settings.show(instance, space)
    settings.save(instance, space, {"instance.search.enabled": False}, {"instance": shown["files"]["instance"]["version"]}, False)
    assert found(index, query) == [] and found(index, "encryption") == ["k111111"]
    assert search.status([])["status"] == "off" and index.progress == (0, 1)


def test_without_a_built_in_model_health_says_so(instance):
    status = Search(instance).status([])
    assert (status["status"], status["problem"]) == ("missing", None) and status["models"][0]["problem"] == "this knowr doesn't include it"


def test_without_a_config_file_the_built_in_model_is_chosen(instance):
    (instance.root / "config.yaml").unlink()
    assert searching.chosen(instance) == "built-in" and Search(instance).listing()["enabled"]


def test_a_choice_that_isnt_there_is_a_problem(instance):
    (instance.root / "config.yaml").write_text("version: 0\nsearch:\n  model: gone\n")
    search = Search(instance)
    assert search.model() is None and "no search model named 'gone'" in search.status([])["problem"]


def test_the_settings_page_changes_search_models(instance, server):
    first = settings.show_models(instance)
    assert [(item["name"], item["use"]) for item in first["models"]] == [("built-in", "search")] and first["searches"] == "built-in"
    tuned = settings.save_model(instance, "built-in", {"adapter": "built-in", "cutoff": 0.3, "notes_cutoff": None}, first["version"], False)
    assert tuned["models"][0]["entry"]["cutoff"] == 0.3
    entry = {"adapter": "embeddings", "url": "https://models.example.com/v1", "model": "tiny"}
    with pytest.raises(settings.SettingsError) as refused:
        settings.save_model(instance, "far", entry, tuned["version"], False)
    assert refused.value.confirm == ["While it searches, every claim and what's searched for may leave this computer, through models.example.com."]
    added = settings.save_model(instance, "far", entry, tuned["version"], True)
    for name, change, message in (
        ("far", {"adapter": "openai"}, "can't become one that searches"),
        ("built-in", {"adapter": "embeddings"}, "the name of the search model that comes with knowr"),
        ("other", {"adapter": "built-in"}, "the name of the search model that comes with knowr"),
    ):
        with pytest.raises(settings.SettingsError, match=message):
            settings.save_model(instance, name, change, added["version"], True)
    (instance.root / "config.yaml").write_text("version: 0\nsearch:\n  enabled: false\n  model: far\n")
    with pytest.raises(settings.SettingsError, match="the model that searches"):
        settings.remove_model(instance, "far", added["version"])
    space = instance.space("me")
    with pytest.raises(settings.SettingsError) as refused:
        settings.save(instance, space, {"instance.search.enabled": True}, {"instance": settings.show(instance, space)["files"]["instance"]["version"]}, False)
    assert refused.value.confirm == ["Every claim, and what's searched for, may leave this computer, through models.example.com."]


def test_the_samples_are_told_apart_by_the_built_in_model(search_model):
    from knowr import meaning

    model = meaning.load()
    passages = model.passages([passage for _, passage in SAMPLES])
    for number, (question, _) in enumerate(SAMPLES):
        scores = [sum(a * b for a, b in zip(model.question(question), passage, strict=True)) for passage in passages]
        assert scores.index(max(scores)) == number


def test_choosing_from_the_command_line_and_the_api(serve, server):
    running = serve().start()
    add(Instance(running.root / "data", running.root / "cache"), server)
    assert running.cli("model", "use", "--search").stdout == "built-in\n"
    assert "Search uses mine." in running.cli("model", "use", "--search", "mine").stdout
    assert re.search(r"^mine +embeddings +tiny .* search$", running.cli("model", "list").stdout, re.M)
    assert "mine is a search model, so it can't process" in running.cli("model", "use", "mine").stderr
    assert "mine is a search model, so it can't process" in running.cli("process", "--model", "mine", "--all").stderr
    assert "no search model named 'none'" in running.cli("model", "use", "--search", "none").stderr
    before = len(server.asked)
    assert running.local("POST", "/v0/admin/search-model/reindex").status == 200
    assert len(server.asked) > before
    assert "Reindexing every claim" in [event["text"] for event in running.local("GET", "/v0/admin/health").body["events"]]
    server.status = 500
    refused = running.local("POST", "/v0/admin/search-model/reindex")
    assert refused.status == 400 and "answered 500" in str(refused.body)
    server.status = 200
    with open(running.root / "data" / "models.yaml", "a") as file:
        file.write("    api_key_file: mine.key\n")
    assert running.cli("process", "--mounts").stdout == "models.yaml\n"
    health = running.local("GET", "/v0/admin/health").body
    assert (health["search"]["model"], health["processing"]["models"]) == ("mine", []) and health["problems"] == []
    assert [item["url"] for item in health["search"]["models"]] == [None, server.url]
    assert "Search switched from built-in to mine" in [event["text"] for event in health["events"]]
