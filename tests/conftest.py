"""Shared helpers: spaces to write to, fake secrets generated at run time, and real services to call."""

import functools
import http.client
import json
import os
import re
import secrets
import shutil
import signal
import socket
import string
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import pytest
import yaml

from knowr import setup
from knowr.clients import Clients
from knowr.devices import Devices
from knowr.git import Repo
from knowr.instance import Instance, Space, identity, is_page_path
from knowr.pages import CLAIM, DEFINITION
from knowr.permissions import CLIENT_TYPES
from knowr.secrets import scanner
from knowr.service import Service
from knowr.starting import make_devices, make_owner
from knowr.users import Users

FIXTURES = Path(__file__).resolve().parent.parent / "eval" / "fixtures"

FAKES = {
    "betterleaks.github-pat": lambda: "ghp_" + _random(string.ascii_letters + string.digits, 36),
    "knowr.token": lambda: "knowr_" + _random("abcdefghijklmnopqrstuvwxyz234567", 52),
}


def pytest_collection_modifyitems(items):
    """Keeps the tests of a file that shares a fixture on one worker, in their order, with --dist loadgroup."""
    for item in items:
        fixtures = item._fixtureinfo.name2fixturedefs
        if any(one.scope == "module" for name in item.fixturenames for one in fixtures.get(name, ())):
            item.add_marker(pytest.mark.xdist_group(item.path.as_posix()))


def _random(alphabet: str, length: int) -> str:
    return "".join(secrets.choice(alphabet) for _ in range(length))


SEARCH_MODEL = os.environ.get("KNOWR_SEARCH_MODEL")


@pytest.fixture(autouse=True)
def words_only(monkeypatch):
    """Runs tests without the search model, unless they ask for it."""
    monkeypatch.delenv("KNOWR_SEARCH_MODEL", raising=False)


@pytest.fixture
def search_model(words_only, monkeypatch):
    """Runs the test with the search model from the development image."""
    if not SEARCH_MODEL:
        pytest.skip("needs the search model; run it with scripts/dev")
    monkeypatch.setenv("KNOWR_SEARCH_MODEL", SEARCH_MODEL)
    return SEARCH_MODEL


@pytest.fixture(autouse=True)
def restored_timezone():
    """Puts the time zone back after a test that runs a command, which takes on the service's."""
    before = os.environ.get("TZ")
    yield
    if os.environ.get("TZ") != before:
        if before is None:
            del os.environ["TZ"]
        else:
            os.environ["TZ"] = before
        time.tzset()


@pytest.fixture
def pacific(monkeypatch):
    """Runs the test in US Pacific time, so local and UTC dates differ in the evening."""
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def fake():
    """Makes a new value that the named scanner rule matches, so the repo holds no secret-shaped strings."""
    return lambda rule: FAKES[rule]()


@pytest.fixture
def fill_fakes():
    """Replaces each {{fake:<rule>}} in eval text with a generated value."""
    return lambda text: re.sub(r"\{\{fake:([^}]+)\}\}", lambda match: FAKES[match.group(1)](), text)


@pytest.fixture
def instance(tmp_path) -> Instance:
    instance = Instance(tmp_path / "data", tmp_path / "cache")
    instance.init()
    return instance


@pytest.fixture
def space(instance) -> Space:
    return instance.space("me")


@pytest.fixture
def fixture_space(tmp_path):
    """Returns a function that copies an eval fixture into a new git repo, with the history its YAML file describes."""

    def make(name: str) -> Space:
        root = tmp_path / "data" / "spaces" / name
        shutil.copytree(FIXTURES / name, root)
        history = yaml.safe_load((FIXTURES / f"{name}.yaml").read_bytes()) or {}
        build_history(Repo(root), history.get("claims") or {})
        return Space(name, root, tmp_path / "cache")

    return make


DECISIONS = {
    "reviewed": "Knowr-Decision: approved by owner",
    "agent": "Knowr-Decision: auto\nKnowr-Trust: agent",
    "imported": "Knowr-Decision: auto\nKnowr-Trust: imported",
}


def build_history(repo: Repo, claims: dict[str, dict]) -> None:
    """Commits the space's files, then adds its claims a day and a strength at a time, as applies would have."""
    pages = {path: path.read_bytes().decode() for path in repo.root.rglob("*.md") if is_page_path(path.relative_to(repo.root).as_posix())}
    groups = sorted({(meta["recorded"], meta["strength"]) for meta in claims.values()}, key=lambda group: (group[0], list(DECISIONS).index(group[1])))
    first = (date.fromisoformat(groups[0][0]) - timedelta(days=1)).isoformat() if groups else "2026-11-01"
    repo.init()
    added: set[str] = set()
    steps = [(first, None, set())] + [(day, strength, {key for key, meta in claims.items() if (meta["recorded"], meta["strength"]) == (day, strength)}) for day, strength in groups]
    for day, strength, ids in steps:
        added |= ids
        for path, text in pages.items():
            path.write_bytes(_with_claims(text, added, set(claims)).encode())
        message = f"fixture: {day}" + (f"\n\n{DECISIONS[strength]}" if strength else "")
        stamp = f"{day}T12:00:00Z"
        repo.run("add", "--all")
        repo.run("commit", "--quiet", "--allow-empty", "--message", message, env={"GIT_AUTHOR_DATE": stamp, "GIT_COMMITTER_DATE": stamp})


def _with_claims(text: str, added: set[str], known: set[str]) -> str:
    """The page without the claims (and footnotes) that aren't added yet. Claims the YAML doesn't list are always there."""
    kept = []
    for line in text.split("\n"):
        found = CLAIM.match(line) or DEFINITION.match(line)
        if found and found.group("id") in known and found.group("id") not in added:
            continue
        kept.append(line)
    return "\n".join(kept)


def serving(instance: Instance) -> Service:
    """A service on an instance's data, without its listeners."""
    clients, devices = Clients(instance.clients_file), Devices(instance.devices_file)
    users = Users(instance.users_file, owned=devices.owned)
    make_owner(instance, users)
    make_devices(instance, users, clients, devices)
    return Service(instance, users, clients, devices)


PASSWORD = "a long password for tests"
KNOWR = str(Path(sys.executable).with_name("knowr"))
ALLOW = {"read": ("ask",), "write": ("ask", "tell", "distill")}


@functools.cache
def compiled_rules() -> tempfile.TemporaryDirectory:
    """Kingfisher's compiled rules, copied to each service's cache. The development image has them."""
    folder = tempfile.TemporaryDirectory()
    if made := os.environ.get("KNOWR_COMPILED_RULES"):
        shutil.copytree(made, Path(folder.name) / "kingfisher")
    scanner(Path(folder.name))
    return folder


@pytest.fixture(autouse=True, scope="session")
def warm_scanner():
    """Compiles the bundled rules before the first test, for every scan in this process."""
    compiled_rules()


class Served:
    """A real `knowr serve` process with its own data, cache, socket, and port, and ways to call it."""

    def __init__(self, root: Path, *, sign_in: bool = True, **env: str):
        self.root = root
        self.sign_in = sign_in
        self.socket = root / "run" / "knowr.sock"
        self.log = root / "service.log"
        self.port = free_port()
        self.env = {
            **os.environ,
            "KNOWR_DATA": str(root / "data"),
            "KNOWR_CACHE": str(root / "cache"),
            "KNOWR_SOCKET": str(self.socket),
            "KNOWR_PORT": str(self.port),
            **env,
        }
        self.process: subprocess.Popen | None = None
        self.key: str | None = None
        """The owner's sign-in, which local() and cli() send."""
        shutil.copytree(Path(compiled_rules().name) / "kingfisher", root / "cache" / "kingfisher", dirs_exist_ok=True)

    def space_id(self, name: str) -> str:
        return identity(self.root / "data" / "spaces" / name)["id"]

    def start(self) -> "Served":
        with open(self.log, "ab") as log:
            self.process = subprocess.Popen([KNOWR, "serve"], env=self.env, stdout=log, stderr=subprocess.STDOUT)
        deadline = time.monotonic() + 30
        while not (self._approves(socket.AF_UNIX, str(self.socket)) and self._approves(socket.AF_INET, ("127.0.0.1", self.port))):
            if self.process.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError(f"knowr serve didn't start:\n{self.log.read_text()}")
            time.sleep(0.05)
        if self.sign_in and self.key is None:
            self.set_up()
        return self

    def set_up(self, name: str = "owner", password: str = PASSWORD) -> None:
        """Gives the owner a username and password, and signs them in. The access log has it by the time this returns: a
        record is written once its answer is sent."""
        times = lambda: sum(path.read_text().count('"mode":"setup"') for path in (self.root / "data" / "logs" / "access").rglob("*.jsonl"))
        before = times()
        code = setup.create(Instance(self.root / "data", self.root / "cache").setup_file)
        answer = self.local("POST", "/v0/setup", {"code": code, "name": name, "password": password})
        assert answer.status == 200, answer.body
        self.key = self.env["KNOWR_SIGN_IN"] = answer.body["key"]
        deadline = time.monotonic() + 10
        while times() == before and time.monotonic() < deadline:
            time.sleep(0.02)

    def run(self) -> int:
        """Runs `knowr serve` and returns its exit code, for starts that should fail."""
        with open(self.log, "ab") as log:
            return subprocess.run([KNOWR, "serve"], env=self.env, stdout=log, stderr=subprocess.STDOUT, timeout=30).returncode

    def stop(self) -> int:
        assert self.process is not None
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGTERM)
        return self.process.wait(timeout=20)

    def cli(self, *args: str, input: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([KNOWR, *args], env=self.env, input=input, capture_output=True, text=True, timeout=60)

    def local(self, method: str, path: str, body=None, headers: dict | None = None) -> "Answer":
        """A request over the socket, from the owner unless headers has an Authorization of its own, or None for none."""
        sent = {"Host": "localhost", "Authorization": self.key and f"Bearer {self.key}", **(headers or {})}
        return _exchange(UnixConnection(str(self.socket)), method, path, body, {name: value for name, value in sent.items() if value is not None})

    def http(self, method: str, path: str, body=None, *, token: str | None = None, host: str | None = "localhost", headers: dict | None = None) -> "Answer":
        sent = {} if host is None else {"Host": host}
        if token is not None:
            sent["Authorization"] = f"Bearer {token}"
        sent.update(headers or {})
        return _exchange(http.client.HTTPConnection("127.0.0.1", self.port, timeout=30), method, path, body, sent)

    def client(self, name: str, allow: str = "write", *spaces: str, **more) -> str:
        """The token of a new client that can do what allow names, in these of its device's spaces, which it's given first if
        it's the one that the service runs on. Another gets those of its first client."""
        if spaces and more.get("type") != "distill" and not (more.get("device") or more.get("user")):
            self.gives(*spaces)
        kind = CLIENT_TYPES[more.get("type", "agent")]
        given = list(more.pop("permissions", None) or (kind.given if len(kind.most) == 1 else ALLOW.get(allow, (allow,))))
        wanted = {"spaces": dict.fromkeys(spaces, given)} if spaces else {"every_space": given} if kind.on_device else {"spaces": {"_": given}}
        added = self.local("POST", "/v0/admin/clients", {"name": name, **wanted, **more})
        assert added.status == 200, added.body
        return added.body["token"]

    def gives(self, *spaces: str, device: str | None = None, permissions: tuple[str, ...] = ("ask", "tell")) -> None:
        """Gives a device, or the one that the service runs on, these permissions in these spaces, but its own."""
        [found] = [one for one in self.local("GET", "/v0/admin/devices").body["devices"] if (one["name"] == device if device else one["here"])]
        if given := dict.fromkeys(set(spaces) - {found["space"]}, list(permissions)):
            answer = self.local("POST", f"/v0/admin/devices/{found['id']}", {"spaces": given})
            assert answer.status == 200, answer.body

    def accepts(self, token: str, *spaces: str) -> list[str]:
        """Says yes to the spaces that a linked knowr with this token is offered, or to these of them. Returns their names."""
        offers = [offer for offer in self.http("GET", "/v0/spaces", token=token).body["offers"] if not spaces or offer["name"] in spaces]
        for offer in offers:
            answer = self.http("POST", "/v0/answer", {"space": offer["id"], "answer": "accepted"}, token=token)
            assert answer.status == 200, answer.body
        return sorted(offer["name"] for offer in offers)

    def logged(self) -> str:
        return self.log.read_text()

    @staticmethod
    def _approves(family: int, address) -> bool:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            try:
                probe.connect(address)
            except OSError:
                return False
            return True


class UnixConnection(http.client.HTTPConnection):
    def __init__(self, path: str):
        super().__init__("localhost", timeout=30)
        self.path = path

    def connect(self) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(self.timeout)
        self.sock.connect(self.path)


@dataclass
class Answer:
    status: int
    body: object
    headers: dict


def _exchange(connection: http.client.HTTPConnection, method: str, path: str, body, headers: dict) -> Answer:
    """Sends a request with exactly the given headers (JSON bodies get a content type unless one is given)."""
    if body is None:
        data = b""
    elif isinstance(body, bytes):
        data = body
    else:
        data = json.dumps(body).encode()
        headers = {"Content-Type": "application/json", **headers}
    connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
    for name, value in headers.items():
        for item in value if isinstance(value, list) else [value]:
            connection.putheader(name, item)
    if (method != "GET" or data) and not any(name.lower() == "content-length" for name in headers):
        connection.putheader("Content-Length", str(len(data)))
    connection.endheaders(data or None)
    response = connection.getresponse()
    raw = response.read()
    connection.close()
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = raw
    return Answer(response.status, parsed, {key.lower(): value for key, value in response.getheaders()})


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def serve(tmp_path_factory):
    """Returns a function that starts a service; every service started is stopped after the test."""
    started = []

    def make(**given) -> Served:
        served = Served(tmp_path_factory.mktemp("serve"), **given)
        started.append(served)
        return served

    yield make
    for served in started:
        if served.process is not None and served.process.poll() is None:
            served.stop()


@pytest.fixture(scope="module")
def served(tmp_path_factory):
    """One service shared by a test module."""
    service = Served(tmp_path_factory.mktemp("served")).start()
    yield service
    assert service.stop() == 0


REVIEW_APPROVALS = """\
version: 0
defaults:
  action: review
rules:
  - kind: status
    action: auto
  - kind: reference
    action: auto-if-additive
  - kind: [procedure, policy]
    action: review
"""


def hold_for_review(root: Path) -> None:
    """Gives a space a policy that makes changes to procedure and policy pages wait, and changes to reference pages, for a person."""
    (root / ".knowr" / "approvals.yaml").write_text(REVIEW_APPROVALS)
    Repo(root).commit_all("test: makes changes to procedure and policy pages wait for review")


@pytest.fixture(scope="module")
def reviewing(served):
    """The shared service's space, holding procedure and policy pages, and changes to reference pages, for review."""
    hold_for_review(served.root / "data" / "spaces" / "me")
    return served
