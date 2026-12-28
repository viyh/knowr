"""Reading the access log: finding records a page at a time, when claims and pages were last used, what's added up, and
what the API and a page of the web UI get."""

import json
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest

from knowr import access, activity as reading, files
from knowr.access import Log, Record, Text
from knowr.activity import Activity, Filter, LogError

NOON = datetime(2026, 3, 10, 12, 0, tzinfo=UTC)
IDS = {"me": "s_mmmmmmmmmmmm", "boats": "s_bbbbbbbbbbbb"}


@pytest.fixture
def clock():
    return SimpleNamespace(now=NOON)


@pytest.fixture
def settings():
    return {"keep": "365d", "debug": False, "keep_debug": "7d"}


@pytest.fixture
def log(tmp_path, clock, settings):
    return Log(tmp_path / "logs", lambda: settings, now=lambda: clock.now)


@pytest.fixture
def activity(log):
    made = Activity(log)
    yield made
    made.close()


def record(clock, action: str = "ask", **values) -> Record:
    """A record made at the clock's time, with an ID from the same time."""
    made = int(clock.now.timestamp() * 1000)
    found = Record(action=action, time=access.stamp(clock.now), **{"space": "me", "space_id": IDS.get(values.get("space", "me")), "client": "codex", "client_id": f"codex@{values.get('token') or 'local'}", "interface": "mcp", "status": 200, **values})
    found.id = str(UUID(int=made << 80 | UUID(found.id).int & (1 << 80) - 1))
    return found


def written(log, clock, moments, **values) -> list[str]:
    """Writes a record at each moment, and returns their IDs, newest first."""
    found = []
    for clock.now in moments:
        made = record(clock, **values)
        log.write(made)
        found.append(made.id)
    return found[::-1]


def ids(found: dict) -> list[str]:
    return [item["id"] for item in found["records"]]


def test_the_columns_are_the_schemas_fields():
    assert (list(reading.ACCESS), list(reading.DEBUG)) == tuple(files.schema(name)["required"] for name in ("access", "debug"))


def test_records_come_back_as_they_were_written_newest_first(log, activity, clock, tmp_path):
    wrote = written(log, clock, [NOON - timedelta(days=1), NOON], claims=["k111111"], pages=["pages/boats.md"], close=True, found=3)
    found = activity.find(Filter())
    lines = [json.loads(line) for path in sorted((tmp_path / "logs").glob("access/*/*/*")) for line in path.read_text().splitlines()]
    assert found == {"records": lines[::-1], "next": None} and ids(found) == wrote


def test_pages_of_records_leave_none_out_and_repeat_none(log, activity, clock):
    wrote = written(log, clock, [NOON - timedelta(hours=hours) for hours in range(60, 0, -5) for _ in range(2)])
    seen, after = [], None
    while True:
        found = activity.find(Filter(), after, 5)
        seen += ids(found)
        after = found["next"]
        if after is None:
            break
    assert sorted(seen) == sorted(wrote) and len(seen) == len(set(seen)) == 24
    times = [item["time"] for item in activity.find(Filter(), None, 24)["records"]]
    assert times == sorted(times, reverse=True)
    with pytest.raises(ValueError, match="earlier answer"):
        activity.find(Filter(), "yesterday")


def test_a_search_stops_after_so_much_and_goes_on_from_there(log, activity, clock, monkeypatch):
    written(log, clock, [NOON - timedelta(days=days) for days in range(9, 0, -1)])
    [wanted] = written(log, clock, [NOON - timedelta(days=9)], client="agy", client_id="agy@local")
    monkeypatch.setattr(reading, "READ_AT_ONCE", 1)
    monkeypatch.setattr(reading, "MOST_READ", 3 * min(path.stat().st_size for path in log.files("access").values()))
    only, after, answers = Filter(fields={"client": ["agy"]}), None, []
    while not answers or after:
        answers.append(activity.find(only, after))
        after = answers[-1]["next"]
    assert len(answers) == 3 and [ids(found) for found in answers] == [[], [], [wanted]]
    assert answers[0]["next"] == "2026-03-07T00:00:00.000Z"


def test_only_the_files_it_needs_are_read(log, activity, clock, monkeypatch):
    written(log, clock, [NOON - timedelta(days=days) for days in range(20, -1, -1)])
    read = []
    source = reading._source
    monkeypatch.setattr(reading, "_source", lambda columns, paths: read.extend(path.stem for path in paths) or source(columns, paths))
    assert len(ids(activity.find(Filter(since=NOON - timedelta(days=2), until=NOON - timedelta(hours=1))))) == 2
    assert read == ["2026-03-10", "2026-03-09", "2026-03-08"]
    read.clear()
    monkeypatch.setattr(reading, "READ_AT_ONCE", 1)
    assert len(ids(activity.find(Filter(), limit=2))) == 2 and read == ["2026-03-10", "2026-03-09", "2026-03-08"]


def test_records_are_filtered_by_time_and_field(log, activity, clock):
    [asked] = written(log, clock, [NOON], trigger="prompt")
    [told] = written(log, clock, [NOON + timedelta(minutes=1)], action="tell", space="boats")
    [refused] = written(log, clock, [NOON + timedelta(minutes=2)], action="tell", outcome="refused", status=422)
    find = lambda **fields: ids(activity.find(Filter(fields=fields)))
    assert find(trigger=["prompt"]) == [asked] and find(type=["write"]) == [refused, told]
    assert find(type=["write"], outcome=["ok", "failed"]) == find(space=["boats"]) == find(space=[IDS["boats"]]) == [told]
    assert find(trigger=["call", "prompt"]) == [refused, told, asked] and find(client=["none"]) == []
    assert ids(activity.find(Filter(since=NOON + timedelta(minutes=1), until=NOON + timedelta(minutes=2)))) == [told]
    with pytest.raises(ValueError, match="no colour"):
        activity.find(Filter(fields={"colour": ["red"]}))


def test_matching_records_are_counted_between_moments(log, activity, clock, monkeypatch):
    days = [NOON - timedelta(days=days) for days in range(9, -1, -1)]
    written(log, clock, days)
    written(log, clock, [days[3], days[3] + timedelta(hours=1), days[9]], client="agy", client_id="agy@local")
    edges = [days[1], days[3], days[4], days[9]]
    agy = Filter(fields={"client": ["agy"]})
    assert activity.count(Filter(), edges) == {"counts": [2, 3, 5], "next": None}
    assert activity.count(agy, edges) == {"counts": [0, 2, 0], "next": None}
    assert activity.count(Filter(search="agy"), [*edges, NOON + timedelta(seconds=1)])["counts"] == [0, 2, 0, 1]
    monkeypatch.setattr(reading, "READ_AT_ONCE", 1)
    monkeypatch.setattr(reading, "MOST_READ", 1)
    parts, after = [], None
    while not parts or after:
        found = activity.count(Filter(), edges, after)
        parts.append(found["counts"])
        after = found["next"]
    assert len(parts) == 9 and [sum(part) for part in zip(*parts, strict=True)] == [2, 3, 5]
    for wrong in ([], [NOON], [NOON, NOON], [NOON, days[0]]):
        with pytest.raises(ValueError, match="oldest to the newest"):
            activity.count(Filter(), wrong)


def test_a_client_is_found_by_its_name_or_its_id(log, activity, clock):
    [first] = written(log, clock, [NOON], token="sam.codex-barn")
    [second] = written(log, clock, [NOON + timedelta(minutes=1)], token="sam.codex-boat")
    find = lambda *clients: ids(activity.find(Filter(fields={"client": clients})))
    assert find("codex@sam.codex-barn") == [first] and find("codex@sam.codex-boat") == [second]
    assert find("codex") == find("codex@sam.codex-barn", "codex@sam.codex-boat") == [second, first]
    assert ids(activity.find(Filter(search="codex@sam.codex-boat"))) == [second]
    assert activity.clients() == [{"id": f"codex@sam.codex-{place}", "name": "codex"} for place in ("barn", "boat")]


def test_a_record_with_no_id_goes_by_its_clients_name(log, activity, clock):
    [old] = written(log, clock, [NOON])
    [path] = log.files("access").values()
    line = json.loads(path.read_text())
    del line["client_id"]
    path.write_text(json.dumps(line) + "\n")
    [found] = activity.find(Filter(fields={"client": ["codex"]}))["records"]
    assert (found["id"], found["client_id"]) == (old, None) and activity.clients() == [{"id": "codex", "name": "codex"}]


def test_a_search_looks_through_names_and_the_debug_log(log, activity, clock, settings):
    [kiln] = written(log, clock, [NOON], claims=["k111111"], pages=["pages/reference/workshop-kiln.md"], token="tablet")
    settings["debug"] = True
    [glaze] = written(log, clock, [NOON + timedelta(minutes=1)], pages=["pages/reference/glaze.md"], text=Text(query="How is Celadon mixed?", answer="With ash."))
    find = lambda search: ids(activity.find(Filter(search=search)))
    assert find("k111111") == find("KILN workshop") == find("tablet kiln") == [kiln]
    assert find("celadon") == find("ash glaze") == [glaze] and find("reference") == [glaze, kiln]
    assert find("kiln celadon") == find("100%") == find("'; drop table uses") == []
    assert "Celadon" not in json.dumps(activity.find(Filter(search="celadon")))


def test_one_record_comes_with_its_text(log, activity, clock, settings):
    [plain] = written(log, clock, [NOON])
    settings["debug"] = True
    [kept] = written(log, clock, [NOON.replace(hour=23, minute=59, second=59, microsecond=999000)], text=Text(query="sails"))
    assert activity.one(plain) == {"record": activity.find(Filter())["records"][1], "text": None}
    found = activity.one(kept)
    assert (found["record"]["id"], found["text"]["id"], found["text"]["query"]) == (kept, kept, "sails")
    assert activity.one("none") is activity.one(str(UUID(int=1))) is activity.one(plain[:-1] + ("0" if plain[-1] != "0" else "1")) is None


def test_uses_count_what_was_asked_for_and_starts_apart(log, activity, clock):
    kiln, rules = "pages/reference/kiln.md", "pages/policy/rules.md"
    written(log, clock, [NOON - timedelta(days=100)], claims=["k111111", "k222222"], pages=[kiln])
    written(log, clock, [NOON - timedelta(days=2), NOON - timedelta(days=1)], claims=["k111111"], pages=[kiln], trigger="prompt")
    written(log, clock, [NOON], claims=["k333333"], pages=[rules], trigger="session")
    for values in ({"trigger": "auto"}, {"outcome": "refused"}, {"action": "view"}, {"space": "boats"}):
        written(log, clock, [NOON], **{"claims": ["k222222"], "pages": [kiln], **values})
    at = lambda moment: moment.astimezone().isoformat(timespec="seconds")
    assert activity.used(IDS["me"], "page") == {kiln: {"last": at(NOON - timedelta(days=1)), "times": 2, "starts": 0}, rules: {"last": None, "times": 0, "starts": 1}}
    assert activity.used(IDS["me"], "claim", ["k222222", "k999999"]) == {"k222222": {"last": at(NOON - timedelta(days=100)), "times": 0, "starts": 0}}
    assert activity.used(IDS["me"], "claim", []) == {} and set(activity.used(IDS["boats"], "claim")) == {"k222222"}
    assert activity.clients() == [{"id": "codex@local", "name": "codex"}] and activity.since() == "2025-11-30"


def test_each_day_is_added_up_once_until_it_grows(log, activity, clock, monkeypatch):
    written(log, clock, [NOON - timedelta(days=days) for days in range(5, -1, -1)], claims=["k111111"])
    added = []
    add = Activity._add
    monkeypatch.setattr(Activity, "_add", lambda self, day, path: added.append(day.day) or add(self, day, path))
    times = lambda: activity.used(IDS["me"], "claim")["k111111"]["times"]
    assert times() == 6 and added == [5, 6, 7, 8, 9, 10]
    assert times() == 6 and len(added) == 6
    written(log, clock, [NOON], claims=["k111111"])
    assert times() == 7 and added[6:] == [10]
    next(iter(log.files("access").values())).unlink()
    assert times() == 6 and activity.since() == "2026-03-06"


def test_a_line_that_isnt_a_record_is_left_out(log, activity, clock):
    [first] = written(log, clock, [NOON], claims=["k111111"])
    [path] = log.files("access").values()
    with open(path, "ab") as file:
        file.write(b'{"version":1,"id":"\n\xff\xfe\n[]\n{}\n{"id":"x","time":"soon","claims":7}\n\n')
    [last] = written(log, clock, [NOON + timedelta(seconds=1)], claims=["k111111"])
    assert ids(activity.find(Filter())) == [last, first] and activity.used(IDS["me"], "claim")["k111111"]["times"] == 2
    assert activity.problem is None


def test_a_record_from_before_users_shows_its_person_as_the_user(log, activity, clock):
    [id] = written(log, clock, [NOON], user="sam")
    [path] = log.folder.rglob("*.jsonl")
    record = json.loads(path.read_text())
    record["person"], record["version"] = record.pop("user"), 1
    path.write_text(json.dumps(record) + "\n")
    assert [item["user"] for item in activity.find(Filter())["records"]] == ["sam"] and ids(activity.find(Filter(search="sam"))) == [id]


def test_a_file_that_cant_be_read_is_a_problem_until_it_can(log, activity, clock):
    written(log, clock, [NOON - timedelta(days=1), NOON], client_id="c_laptop")
    [path, _] = log.files("access").values()
    path.chmod(0o000)
    assert activity.recent()["clients"] == [] and "can't read its logs" in activity.problem
    assert list(activity.used_clients()) == ["c_laptop"] and activity.problem
    with pytest.raises(LogError, match="can't read its logs"):
        activity.find(Filter())
    path.chmod(0o600)
    clock.now += timedelta(minutes=1)
    assert [item["requests"] for item in activity.recent()["clients"]] == [2] and activity.problem
    activity.catch_up()
    assert activity.problem is None


def test_a_file_that_cant_be_read_is_no_problem_once_its_gone(log, activity, clock):
    written(log, clock, [NOON - timedelta(days=1), NOON])
    [path, _] = log.files("access").values()
    path.chmod(0o000)
    activity.catch_up()
    assert activity.problem
    path.unlink()
    activity.catch_up()
    assert activity.problem is None


def test_records_from_before_spaces_had_ids_count_for_the_space_they_name(log, clock, tmp_path):
    before = written(log, clock, [NOON - timedelta(days=2), NOON - timedelta(days=1)], space_id=None, claims=["k111111"])
    after = written(log, clock, [NOON], space="notes", space_id=IDS["me"], claims=["k111111"])
    other = written(log, clock, [NOON], space_id="s_nnnnnnnnnnnn", claims=["k111111"])
    unknown = written(log, clock, [NOON], space="gone", space_id=None, claims=["k111111"])
    kept = [path.read_text() for path in sorted((tmp_path / "logs").glob("access/*/*/*"))]
    activity = Activity(log, lambda: {"me": IDS["me"]})
    at = lambda moment: moment.astimezone().isoformat(timespec="seconds")
    assert activity.used(IDS["me"], "claim")["k111111"] == {"last": at(NOON), "times": 3, "starts": 0}
    assert activity.used("s_nnnnnnnnnnnn", "claim")["k111111"]["times"] == 1
    assert {space: week["searches"] for space, week in activity.recent()["week"].items()} == {IDS["me"]: 0, "s_nnnnnnnnnnnn": 0}
    find = lambda **wanted: set(ids(activity.find(Filter(fields=wanted))))
    assert find(space=[IDS["me"]]) == {*before, *after} and find(space=["me"]) == {*before, *other} and find(space=["gone"]) == set(unknown)
    assert {item["space"] for item in activity.find(Filter(fields={"space": [IDS["me"]]}))["records"]} == {"me", "notes"}
    assert activity.one(before[0])["record"]["space_id"] == IDS["me"] and activity.one(unknown[0])["record"]["space_id"] is None
    assert [path.read_text() for path in sorted((tmp_path / "logs").glob("access/*/*/*"))] == kept
    activity.close()


def test_an_answer_from_several_spaces_counts_for_each(log, activity, clock):
    both = written(log, clock, [NOON], space=None, spaces=[IDS["me"], IDS["boats"]], mode="search", close=True, claims=["k111111"])
    [mine] = written(log, clock, [NOON + timedelta(minutes=1)], claims=["k111111"])
    find = lambda space: ids(activity.find(Filter(fields={"space": [space]})))
    assert find(IDS["boats"]) == both and find(IDS["me"]) == [mine, *both]
    found, one = activity.one(both[0])["record"], activity.one(mine)["record"]
    assert (found["space"], found["space_id"], found["spaces"], one["spaces"]) == (None, None, [IDS["me"], IDS["boats"]], [IDS["me"]])
    assert [activity.used(IDS[space], "claim")["k111111"]["times"] for space in ("me", "boats")] == [2, 1]
    assert {space: week["searches"] for space, week in activity.recent()["week"].items()} == {IDS["me"]: 1, IDS["boats"]: 1}


def test_recent_use_adds_up_by_space_and_client(log, activity, clock):
    assert activity.recent() == {"week": {}, "searches": {"hour": 0, "average": None}, "vacuumed": {"hour": 0}, "refused": {"count": 0, "last": None}, "clients": []}
    write = lambda **values: log.write(record(clock, **values))
    clock.now = NOON - timedelta(days=8)
    write(trigger="session", client_id="c_desk")
    clock.now = NOON - timedelta(days=2)
    write(trigger="session", mode="start", claims=["k111111"], client_id="c_laptop", client_version="1.2")
    write(trigger="session", mode="start")
    clock.now = NOON
    write(trigger="prompt", sources=["raw/2026/03/2026-03-10-x-0a1b2c3d.md"], duration_ms=100)
    write(mode="search", close=False, duration_ms=300)
    write(mode="search", close=True, space="boats", duration_ms=200)
    write(mode="page", duration_ms=200)
    write(mode="search", outcome="refused", status=400)
    write(action="view", mode="search", interface="ui")
    write(action="vacuum", sources=[f"raw/2026/03/2026-03-10-x-0a1b2c{number}d.md" for number in range(3)])
    write(action="sign-in", mode="token", outcome="refused", status=401, space=None)
    write(action="tell", outcome="refused", status=403, client_id="c_laptop")
    found = activity.recent()
    names = ("sessions", "with_rules", "prompts", "with_notes", "searches", "nothing_close")
    assert {space: tuple(counted[name] for name in names) for space, counted in found["week"].items()} == {IDS["me"]: (2, 1, 1, 1, 1, 1), IDS["boats"]: (0, 0, 0, 0, 1, 0)}
    assert (found["searches"], found["vacuumed"], found["refused"]["count"]) == ({"hour": 4, "average": 0.2}, {"hour": 3}, 2)
    [laptop] = found["clients"]
    assert (laptop["id"], laptop["client"], laptop["version"], laptop["requests"], datetime.fromisoformat(laptop["last"])) == ("c_laptop", "codex", "1.2", 2, NOON)
    assert set(activity.used_clients()) == {"c_laptop", "c_desk"}


def test_a_check_of_a_token_is_not_a_use_of_its_client(log, activity, clock):
    clock.now = NOON - timedelta(hours=2)
    log.write(record(clock, client="codex", client_version="1.2", client_id="c_laptop", client_name="laptop-codex"))
    clock.now = NOON - timedelta(hours=1)
    log.write(record(clock, action="connect", client="codex", client_version=None, client_id="c_laptop", client_name="laptop-codex"))
    clock.now = NOON
    for id in ("c_laptop", "c_desk"):
        log.write(record(clock, action="connect", client="curl", client_version="8.0", client_id=id, client_name=id, interface="api"))
    [laptop] = activity.recent()["clients"]
    assert (laptop["client"], laptop["version"], laptop["requests"]) == ("codex", "1.2", 2)
    assert list(activity.used_clients()) == ["c_laptop"] and {client["id"] for client in activity.clients()} == {"c_laptop", "c_desk"}


def test_a_week_starts_at_midnight_in_knowrs_time_zone(log, activity, clock, pacific):
    for hour in (6, 8):
        clock.now = datetime(2026, 3, 4, hour, 30, tzinfo=UTC)
        log.write(record(clock, trigger="session"))
    clock.now = NOON
    assert activity.recent()["week"][IDS["me"]]["sessions"] == 1


# A real service


def soon(find):
    """What find returns, once it's something: a record is written after its answer is sent."""
    deadline = time.monotonic() + 10
    while not (found := find()) and time.monotonic() < deadline:
        time.sleep(0.05)
    return found


def newest(served, query: str, after: str | None = None) -> dict:
    """The newest record that matches, once it isn't the one named."""
    find = lambda: served.local("GET", f"/v0/admin/log?limit=1&{query}").body["records"]
    return soon(lambda: [item for item in find() if item["id"] != after])[0]


def test_the_log_is_served_a_page_at_a_time(served):
    for number in range(3):
        served.cli("tell", "-", input=f"Mooring {number} is free.\n")
    served.cli("ask", "mooring")
    newest(served, "type=read")
    first = served.local("GET", "/v0/admin/log?type=write&type=read&limit=2").body
    assert [item["action"] for item in first["records"]] == ["ask", "tell"] and first["starts"] and {"knowr", "knowr-cli"} <= {client["id"] for client in first["clients"]}
    more = served.local("GET", f"/v0/admin/log?type=write&type=read&limit=9&after={first['next']}").body
    assert [item["action"] for item in more["records"]] == ["tell", "tell"] and more["next"] is None and "clients" not in more
    assert served.local("GET", "/v0/admin/log?since=2020-01-01T00:00:00Z&until=2020-02-01T00:00:00%2B01:00").body["records"] == []
    for query, said in (("type=none", "there's no type"), ("limit=0", "from 1 to"), ("limit=201", "from 1 to"), ("since=2026-03-04", "with its zone"), ("until=soon", "with its zone"), ("after=x", "earlier answer")):
        answer = served.local("GET", f"/v0/admin/log?{query}")
        assert answer.status == 400 and said in answer.body["error"], query
    assert served.http("GET", "/v0/admin/log").status in (401, 404)


def test_the_log_is_counted_as_it_is_filtered(served):
    served.cli("ask", "mooring")
    newest(served, "type=read")
    edges = "edge=2020-01-01T00:00:00Z&edge=2020-02-01T00:00:00%2B01:00&edge=2100-01-01T00:00:00Z"
    asked = served.local("GET", "/v0/admin/log?action=ask&space=me&limit=200").body["records"]
    assert served.local("GET", f"/v0/admin/log/counts?{edges}&action=ask&space=me").body == {"counts": [0, len(asked)], "next": None}
    for query, said in (("", "two moments"), ("edge=2020-01-01", "with its zone"), (f"{edges}&type=none", "there's no type"), (f"{edges}&after=x", "earlier answer"), ("&".join([edges] * 200), "at most")):
        answer = served.local("GET", f"/v0/admin/log/counts?{query}")
        assert answer.status == 400 and said in answer.body["error"], query[:80]
    assert served.http("GET", "/v0/admin/log/counts").status in (401, 404)


def test_looking_at_text_is_recorded_and_looking_at_the_log_isnt(served):
    served.cli("ask", "--page", "pages/none.md")
    asked = newest(served, "action=ask&outcome=refused")
    assert served.local("GET", f"/v0/admin/log/{asked['id']}").body == {"record": asked, "text": None}
    assert served.local("GET", "/v0/admin/log/none").status == 404
    shown = served.local("GET", "/v0/admin/s/me/settings").body
    change = {"settings": {"instance.logs.debug": True}, "versions": {name: file["version"] for name, file in shown["files"].items()}, "confirm": True}
    assert served.local("POST", "/v0/admin/s/me/settings", change).status == 200
    served.cli("ask", "anchor")
    anchor = newest(served, "action=ask&search=anchor")
    assert served.local("GET", f"/v0/admin/log/{anchor['id']}").body["text"]["query"] == "anchor"
    seen = newest(served, "action=view")
    assert (seen["mode"], seen["targets"]) == ("log", [anchor["id"]])
    assert [item["mode"] for item in served.local("GET", "/v0/admin/log?action=view").body["records"]].count("log") == 1


def test_a_page_and_a_claim_say_when_they_were_last_used(served):
    path, text = "pages/reference/slipway.md", "The slipway winch takes 24 volts."
    served.cli("tell", "-", input=f"{text}\n")
    sheet = served.local("POST", "/v0/s/me/distill", {}).body
    while text not in json.dumps(sheet["sources"]):
        sheet = served.local("POST", "/v0/s/me/distill", {"change": next(item["change"] for item in served.local("GET", "/v0/admin/s/me/changes").body["changes"] if "slipway" in json.dumps(item))}).body
    operations = [
        {"op": "create_page", "page": path, "kind": "reference", "title": "Slipway", "sections": ["Facts"], "keywords": None},
        {"op": "add_claim", "page": path, "section": "Facts", "text": text, "sources": [{"source": "s1", "from": 1, "to": 1}], "valid_from": None, "valid_until": None},
    ]
    done = served.local("POST", "/v0/s/me/distill", {"schema": "knowr.operations/0", "worksheet": sheet["worksheet"], "summary": "Adds the slipway", "operations": operations, "skipped": []}).body
    [claim] = done["added"]
    record = newest(served, f"action=distill&search={claim}")
    assert done["status"] == "applied" and (record["mode"], record["claims"], record["pages"]) == ("submit", [claim], [path])
    page = lambda: served.local("GET", f"/v0/admin/s/me/browse/page?path={path}").body["used"]
    start = served.local("GET", "/v0/admin/log?limit=1").body["starts"]
    assert page() == {"since": start, "days": 90, "pages": {}}
    served.cli("ask", "mooring")
    before = newest(served, "action=ask")["id"]
    served.cli("ask", "slipway winch volts")
    asked = newest(served, "action=ask", before)
    assert asked["claims"] == [claim] and page()["pages"][path]["times"] == 1
    assert served.local("GET", f"/v0/admin/s/me/browse/claims/{claim}").body["used"]["claims"][claim] == page()["pages"][path]
    assert served.local("GET", "/v0/admin/s/me/used").body == page()
    assert datetime.fromisoformat(page()["pages"][path]["last"]) == datetime.fromisoformat(asked["time"]).replace(microsecond=0)


def test_health_says_when_something_changed(served):
    changed = lambda: served.local("GET", "/v0/admin/health").body["changed"]
    before = changed()
    served.cli("ask", "mooring")
    asked = newest(served, "action=ask")["id"]
    served.cli("ask", "mooring")
    newest(served, "action=ask", asked)
    assert changed() == before
    served.cli("tell", "-", input="The slip is dry.\n")
    assert soon(lambda: changed() > before)
