"""An instance's data folder: its spaces, its token file, and first start."""

import json
import logging
import os
import re
import shutil
import time
import zoneinfo
from collections.abc import Collection
from dataclasses import dataclass, field
from datetime import datetime
from functools import cached_property
from pathlib import Path

from knowr import edit, files
from knowr.git import GitError, Repo
from knowr.ids import SPACE_ID, new_id
from knowr.pages import Finding, Page, parse_page
from knowr.users import Senders, Users

log = logging.getLogger("knowr.instance")
SPACE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
SPACE_FILE = ".knowr/space.yaml"
"""Where a space keeps its ID, in its folder."""
FIRST_SPACE = "me"
"""The space that knowr makes when there are none."""
RESERVED = ("device", "user")
"""What names the caller's own two spaces, their device's and theirs, wherever a space is named."""
TEAM_DESCRIPTION = "Team knowledge: facts, decisions, procedures, and status the team shares."
SKIPPED_DIRS = {".git", ".knowr", "raw"}
# A time zone name such as America/Los_Angeles, or a POSIX rule such as PST8PDT,M3.2.0,M11.1.0.
TIMEZONE = re.compile(r"(?!.*\.\.)[A-Za-z<][A-Za-z0-9_+\-/<>,.:]{0,63}")
LOCALTIME = Path("/etc/localtime")


def seconds(time: str) -> int:
    """The seconds in a time from config.yaml, such as 90s, 5m, 12h, 30d, or 8w."""
    return int(time[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[time[-1]]


def is_page_path(path: str) -> bool:
    """Whether a path relative to the space's root is a page: Markdown outside raw/ and .knowr/."""
    parts = path.split("/")
    return path.endswith(".md") and parts[0] not in SKIPPED_DIRS and ".git" not in parts


CONFIG_TEMPLATE = """\
# How knowr treats this space. Missing keys take their defaults.
version: 0

# What belongs in this space. Agents see it, so they can skip source that doesn't fit.
description: {description}

ask:
  # The size of an answer, in tokens.
  default_budget: 2000
  # Include matching lines from sources that haven't been interpreted yet.
  include_queued: true

map:
  # The topic map: what ask returns with no query.
  enabled: true
  # Automatic keywords for each page and section; 0 for none.
  keywords: 8
  # Adds a line about this space to the MCP server instructions.
  summary: true

tell:
  # The most tokens of context in a worksheet, and of sources in one vacuum batch.
  worksheet_budget: 6000
  # The most operations in one submission.
  max_operations: 100
  # Tries an agent gets per worksheet; after that, the source waits for review.
  max_submissions: 3
  # The most characters in one claim.
  max_claim_length: 1000
  # rules lets the approval rules decide; review makes everything from the vacuum wait for a person.
  vacuum_action: rules
  # When the vacuum's list no longer has files it collected: remove the claims that came
  # only from them, or keep them.
  uncollected: remove
  # When a person deletes lines from their own files: remove the claims that came from
  # them, or keep them.
  deleted: remove

# Check claims that are close in meaning against each other, so an outdated one doesn't
# stay beside a new one. The model that distills does it.
check:
  enabled: true
  # The most changes at a time.
  limit: 20
  # How close in meaning two claims must be to check them against each other, from 0.5 to 1:
  # any two, and two on the same page.
  similar: 0.75
  same_page: 0.65

defrag:
  # Gather what's about one subject, merge claims that say the same, and organize big pages,
  # when no source waits to be distilled. The model that distills does it.
  enabled: true
  # How often, and the most changes in each stage.
  interval: 1d
  limit: 20
  # How close in meaning two claims must be to look at them together, from 0.5 to 1.
  similar: 0.85
  # A page with more claims than this is organized into a main page and subpages. Policy
  # pages stay whole.
  page_size: 50

lint:
  # How long a change can stay queued or waiting before knowr lint lists it.
  old_after: 14d

# The trust each channel's sources get: agent or imported, or user for ui, what a person adds in the web UI.
channels:
  mcp: agent
  api: agent
  cli: agent
  ui: user
  vacuum: imported
  lint: agent
  share: agent
"""
PERSONAL_DESCRIPTION = "Personal knowledge: facts, decisions, preferences, procedures, and status."

APPROVALS_TEMPLATE = """\
# What applies on its own and what waits for a person. For each page, the last
# matching rule wins; across pages, the strictest action wins.
version: 0

defaults:
  # auto, auto-if-additive, or review.
  action: auto
  # How long a claim stays fresh without a new source.
  stale_after: 180d

# Changes that wait for a person whatever the rules say. false, the default,
# resolves each on its own, with a note in knowr recent; true makes it wait
# until apply_after.
wait:
  # A claim that contradicts another; on its own it becomes a dispute.
  conflict: false
  # Replacing a claim from a stronger source (reviewed, then agent, then imported).
  stronger_claim: false
  # Removing a claim, from any source but your own.
  removal: false
  # A fact older than the claim it replaces (undated_since dates a claim that
  # has no date of its own).
  late_fact: false
  # Lines skipped as instructions to an agent.
  instruction: false
  # Lines skipped as secrets; their values never reach a page.
  secret: false
  # Operations left out on the last try because they failed their checks, or
  # lines still neither cited nor skipped.
  left_out: false
  # A worksheet whose budget left out claims about its sources' files.
  truncated: false
  # Text shared from another space with knowr share.
  share: false
  # Claims merged into one that leaves out some of their words. Names, numbers, dates,
  # and every source are kept either way.
  merge: true
  # A change to a policy page, whose rules every agent gets, from a project's own
  # files. It waits until a person decides, however long that is.
  project_rules: true

# How long a waiting change waits for a person before it resolves on its own.
apply_after: 1d

# A claim that contradicts another is kept next to it, marked as disputing it,
# until one side's support is far enough ahead. A side's support is the
# priority plus 1 of each user behind it, each counted once. In a space with
# one user, what a person wrote (user_files) wins over what agents noted, and
# the newer of two things a person wrote wins.
disputes:
  # How far ahead a side's support must be to win, in a space with several users.
  lead: 1
  # After this long, the side with more support wins, or on a tie the one with the
  # newer source.
  settle_after: 1d
  # A lower-priority user replacing a higher-priority user's claim:
  # dispute, replace, or note (left out, with a note).
  lower_priority: dispute

# A fact older than the claim it would replace: history keeps it as a past
# version, or leaves it out if only its source is older, and dispute treats it
# as a dispute.
late_facts: history

# Text that looks like personal data when it arrives: email addresses, phone
# numbers, IP addresses, home paths, and .local names. redact replaces the
# value, approve asks the sender to confirm it, and allow keeps it.
personal_data:
  mode: {mode}
  # Modes for some kinds only: email, phone, ip, home_path, or local_name.
  kinds: {kinds}
  # Matches that don't count, as regular expressions, such as your team's own
  # email domain: '.*@example\\.com'.
  allow: []

# Your own files, written as instructions to agents, by the source the vacuum
# names: CLAUDE.md, rules, and agent memories.
instruction_files: [user-instructions, user-rules, auto-memory]

# The files a person writes, by the source the vacuum names. What they say wins
# over what agents noted, and when a line goes from them, so do its claims.
user_files: [user-instructions, user-rules, project-instructions, project-rules]

# The date of a claim with no date of its own, for late_fact: source, its
# newest source's (when the file was last modified, or else when it arrived),
# or recorded, the day the claim was recorded.
undated_since: source

rules:
  - kind: status
    stale_after: 30d
  - kind: reference
    stale_after: 365d
  - kind: [procedure, policy]
    stale_after: 365d
"""

DEFAULT_SETTINGS = """\
# knowr's settings for this data folder. Each space has its own in .knowr/config.yaml.
version: 0
# The time zone for the dates and times knowr records and shows. TZ, if set,
# comes first; without either, knowr uses UTC.
# timezone: America/Los_Angeles
"""


class SpaceError(Exception):
    """A space that doesn't exist or can't be used."""


class SpaceTaken(SpaceError):
    """A new space's name that another space has."""


@dataclass(frozen=True)
class Instance:
    """The data folder (/data in the container), and the cache that can be rebuilt from it."""

    root: Path
    cache: Path = Path("/var/cache/knowr")
    _used: dict[str, str] = field(default_factory=dict, init=False, repr=False, compare=False)
    """The name each ID was last found under, which tells a space from a copy of it."""

    @classmethod
    def from_env(cls) -> "Instance":
        return cls(Path(os.environ.get("KNOWR_DATA", "/data")), Path(os.environ.get("KNOWR_CACHE", "/var/cache/knowr")))

    @property
    def spaces_dir(self) -> Path:
        return self.root / "spaces"

    @property
    def users_file(self) -> Path:
        return self.root / "users.yaml"

    @property
    def clients_file(self) -> Path:
        return self.root / "clients.yaml"

    @property
    def devices_file(self) -> Path:
        return self.root / "devices.yaml"

    @property
    def paused_file(self) -> Path:
        return self.root / "paused.yaml"

    @property
    def logs_dir(self) -> Path:
        """Where the access and debug logs are."""
        return self.root / "logs"

    @property
    def failed_runs(self) -> Path:
        """Where the distill watcher keeps answers that failed every try."""
        return self.root / "failed-runs"

    @property
    def sign_ins_file(self) -> Path:
        return self.root / "sign-ins.json"

    @property
    def setup_file(self) -> Path:
        """The hash of the code that lets someone choose the owner's username and password."""
        return self.root / "setup.json"

    @property
    def config_file(self) -> Path:
        return self.root / "config.yaml"

    def settings(self) -> dict:
        """config.yaml's settings, or the defaults when there's no such file."""
        if not self.config_file.is_file():
            return files.check({"version": 0}, "instance", "config.yaml")
        return files.load_yaml(self.config_file, "instance", "config.yaml")

    def init(self) -> list[str]:
        """Creates whatever is missing, never overwrites, and returns what it created."""
        created = []
        if not self.space_folders():
            create_space(self.spaces_dir / FIRST_SPACE)
            created.append(f"space {FIRST_SPACE}")
        if not self.config_file.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            self.config_file.write_text(DEFAULT_SETTINGS, encoding="utf-8")
            created.append("config.yaml")
        return created

    def space_folders(self) -> list[str]:
        """The names of the folders that are spaces, or will be once they have an ID."""
        if not self.spaces_dir.is_dir():
            return []
        return sorted(
            entry.name
            for entry in self.spaces_dir.iterdir()
            if SPACE_NAME.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink()
        )

    def spaces(self) -> dict[str, str]:
        """Each space's name by its ID, in the order of their names."""
        return self._look()[0]

    def space_names(self) -> list[str]:
        return list(self.spaces().values())

    def space_problems(self) -> list[str]:
        """Why knowr can't use some of the folders in spaces/."""
        return self._look()[1]

    def _look(self) -> tuple[dict[str, str], list[str]]:
        found: dict[str, list[str]] = {}
        problems = []
        for name in self.space_folders():
            try:
                about = identity(self.spaces_dir / name)
            except files.FileError as error:
                problems.append(f"spaces/{error}")
                continue
            if about is None:
                problems.append(f"spaces/{name} has no ID yet, so knowr doesn't use it; it gets one within a few minutes if it's a git repository with a .knowr/config.yaml")
            else:
                found.setdefault(about["id"], []).append(name)
        names = {}
        for space, folders in found.items():
            names[space] = folders[0] if len(folders) == 1 else self._original(space, folders)
            problems += [
                f"spaces/{name} has the same ID as the space {names[space]}, so knowr doesn't use it; move it somewhere else, or delete its {SPACE_FILE} to make it a space of its own"
                for name in folders if name != names[space]
            ]  # fmt: skip
        self._used.update(names)
        return dict(sorted(names.items(), key=lambda item: item[1])), problems

    def _original(self, space: str, folders: list[str]) -> str:
        """Which of the folders with the same ID is the space: the one that was before, or else the one that changed last."""
        if self._used.get(space) in folders:
            return self._used[space]
        return max(reversed(folders), key=lambda name: _last_change(Repo(self.spaces_dir / name)))

    def identify(self) -> list[str]:
        """Gives each space that has no ID one, in a commit of its own, and returns their names. What can't be committed
        now, such as while the working tree is on another branch, is the next time."""
        given = []
        for name in self.space_folders():
            root = self.spaces_dir / name
            if not (root / ".git").is_dir() or not (root / ".knowr" / "config.yaml").is_file():
                continue
            repo = Repo(root)
            try:
                with repo.write_lock():
                    if not (root / SPACE_FILE).exists():
                        edit.write(root / SPACE_FILE, _space_file(name))
                        given.append(name)
                    if repo.run("symbolic-ref", "--quiet", "HEAD").strip() == "refs/heads/main" and repo.run("status", "--porcelain", "--", SPACE_FILE):
                        repo.run("add", "--", SPACE_FILE)
                        repo.run("commit", "--quiet", "--message", f"knowr: give space {name} an ID", "--only", "--", SPACE_FILE)
            except (GitError, OSError) as error:
                log.warning("can't give space %s an ID and commit it: %s", name, error)
        return given

    def logged_as(self) -> dict[str, str]:
        """The ID of the space that each name in access records from before spaces had IDs is for: the first that got
        one under that name."""
        given = [identity(self.spaces_dir / name) or {} for name in self.space_names()]
        named = [about for about in given if "logged_as" in about]
        return {about["logged_as"]: about["id"] for about in sorted(named, key=lambda about: datetime.fromisoformat(about["created"]), reverse=True)}

    def find(self, which: str) -> tuple[str, str]:
        """A space's ID and name, from either."""
        for space, name in self.spaces().items():
            if which in (space, name):
                return space, name
        if not SPACE_ID.fullmatch(which):
            _space_name(which)
        raise SpaceError(f"there's no space named {which!r}")

    def space(self, which: str) -> "Space":
        """The space with this ID or name."""
        _, name = self.find(which)
        return Space(name, self.spaces_dir / name, self.cache)

    def create_space(self, name: str, description: str | None = None, team: bool = False, shared: bool = False) -> "Space":
        """Makes a new space. A team's redacts text that looks like personal data, and a shared one, email addresses and
        phone numbers."""
        root = self.new_root(name)
        create_space(root, description, team, shared)
        return Space(name, root, self.cache)

    def new_root(self, name: str) -> Path:
        """Where a space with this name goes, unless there can't be another with it."""
        root = self.spaces_dir / _space_name(name)
        if os.path.lexists(root):
            raise SpaceTaken(f"there's already a space named {name!r}")
        return root

    def rename_space(self, space: "Space", name: str) -> "Space":
        """Renames a space's folder, and returns the space as it is then. The caller holds its write lock."""
        root = self.new_root(name)
        id = space.id
        space.root.rename(root)
        self._used[id] = name
        return Space(name, root, self.cache)


@dataclass
class Space:
    """One space: a git repo of pages and raw sources, with its own config and the approval rules. Its ID never changes."""

    name: str
    root: Path
    cache: Path | None = None

    @cached_property
    def id(self) -> str:
        about = identity(self.root)
        if about is None:
            raise SpaceError(f"space {self.name} has no ID")
        return about["id"]

    @property
    def team(self) -> bool:
        """Whether it was made for a team."""
        return bool((identity(self.root) or {}).get("team"))

    @cached_property
    def repo(self) -> Repo:
        return Repo(self.root)

    @property
    def senders(self) -> Senders:
        """Who sent each source, and each user's weight in a dispute, from the instance's users.yaml, read each time."""
        return Senders(Users(self.root.parent.parent / "users.yaml").all())

    @cached_property
    def config(self) -> dict:
        return files.load_yaml(self.root / ".knowr" / "config.yaml", "config", f"{self.name}/.knowr/config.yaml")

    @cached_property
    def approvals(self) -> dict:
        return files.load_yaml(self.root / ".knowr" / "approvals.yaml", "approvals", f"{self.name}/.knowr/approvals.yaml")

    @cached_property
    def secret_rules(self) -> dict:
        """The space's optional extra secret rules and allowed values."""
        path = self.root / ".knowr" / "secrets.yaml"
        if not path.exists():
            return {"rules": [], "allow": []}
        return files.load_yaml(path, "secrets", f"{self.name}/.knowr/secrets.yaml")

    def page_paths(self) -> list[str]:
        """Every Markdown file outside raw/ and .knowr/, relative to the space's root. Links aren't followed."""
        found = []
        for folder, dirs, names in os.walk(self.root, followlinks=False):
            here = Path(folder)
            dirs[:] = sorted(name for name in dirs if not (name == ".git" or (here == self.root and name in SKIPPED_DIRS)))
            for name in names:
                path = here / name
                relative = path.relative_to(self.root).as_posix()
                if is_page_path(relative) and not path.is_symlink() and path.is_file():
                    found.append(relative)
        return sorted(found)

    def read_page(self, path: str) -> Page:
        data = (self.root / path).read_bytes()
        try:
            text = data.decode("utf-8")
            problem = None
        except UnicodeDecodeError:
            text = data.decode("utf-8", errors="replace")
            problem = Finding("encoding", path, None, "not valid UTF-8; unreadable bytes were replaced")
        page = parse_page(text, path)
        if problem:
            page.findings.insert(0, problem)
        return page

    def read_pages(self) -> list[Page]:
        return [self.read_page(path) for path in self.page_paths()]

    def raw_paths(self) -> list[str]:
        """Every raw source (not its envelope), relative to the space's root."""
        raw = self.root / "raw"
        if not raw.is_dir():
            return []
        return sorted(
            path.relative_to(self.root).as_posix()
            for path in raw.rglob("*")
            if path.is_file() and not path.is_symlink() and path.suffix != ".json"
        )

    def envelope(self, raw_path: str) -> dict:
        envelope_path = (self.root / raw_path).with_suffix(".json")
        return files.load_json(envelope_path, "envelope", f"{self.name}/{envelope_path.relative_to(self.root).as_posix()}")


def use_timezone(instance: Instance) -> str:
    """Sets this process's time zone from config.yaml's timezone unless TZ is set, and returns the zone in use."""
    if zone := configured_timezone(instance):
        adopt_timezone(zone)
    return current_timezone()


def configured_timezone(instance: Instance) -> str | None:
    """config.yaml's timezone, if it has one."""
    zone = instance.settings().get("timezone")
    if zone is not None:
        check_timezone(zone)
    return zone


def check_timezone(zone: str) -> None:
    try:
        zoneinfo.ZoneInfo(zone)
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        raise files.FileError("config.yaml", f"{zone!r} isn't a time zone such as America/Los_Angeles", key="timezone") from None


def adopt_timezone(zone: str) -> None:
    """Sets this process's time zone, unless TZ is set."""
    if not os.environ.get("TZ") and TIMEZONE.fullmatch(zone):
        os.environ["TZ"] = zone
        time.tzset()


def current_timezone() -> str:
    """The time zone this process uses, as a TZ value: TZ if set, else the rule at the end of /etc/localtime, else UTC."""
    if zone := os.environ.get("TZ"):
        return zone
    try:
        data = LOCALTIME.read_bytes()
    except OSError:
        return "UTC"
    rule = data.rstrip(b"\n").rpartition(b"\n")[2].decode("ascii", "replace") if data.startswith(b"TZif") else ""
    return rule if TIMEZONE.fullmatch(rule) else "UTC"


def duplicate_claims(pages: list[Page]) -> list[Finding]:
    """Claim IDs used on more than one page."""
    pages_by_id: dict[str, list[str]] = {}
    for page in pages:
        for claim_id in dict.fromkeys(claim.id for claim in page.claims):
            pages_by_id.setdefault(claim_id, []).append(page.path)
    findings = []
    for claim_id, paths in pages_by_id.items():
        if len(paths) > 1:
            for path in paths:
                others = ", ".join(other for other in paths if other != path)
                findings.append(Finding("claim-syntax", path, None, f"claim ID {claim_id} is also used in {others}"))
    return findings


def free_name(taken: Collection[str], *names: str) -> str:
    """The first of these names that a space can have and none of these does, or the last one with a number after it."""
    tried = [name[:32].rstrip("-") for name in names]
    tried += [f"{names[-1][:28].rstrip("-")}-{number}" for number in range(2, len(taken) + len(RESERVED) + 3)]
    return next(name for name in tried if name not in taken and name not in RESERVED)


def _space_name(name: str) -> str:
    if name in RESERVED:
        raise SpaceError(f"{name} always means your own {name}'s space, so no space can have that name")
    if not SPACE_NAME.fullmatch(name):
        raise SpaceError(f"{name!r} isn't a space name: lowercase letters, digits, and dashes, at most 32")
    return name


_identities: dict[Path, tuple[tuple[int, int, int], dict]] = {}


def identity(root: Path) -> dict | None:
    """What a space's .knowr/space.yaml says, or None if it has none. It's read again when it changes."""
    path = root / SPACE_FILE
    try:
        status = path.stat()
        seen = (status.st_ino, status.st_mtime_ns, status.st_size)
        if path not in _identities or _identities[path][0] != seen:
            _identities[path] = (seen, files.load_yaml(path, "space", f"{root.name}/{SPACE_FILE}"))
    except (FileNotFoundError, NotADirectoryError):
        return None
    return _identities[path][1]


def _space_file(logged_as: str | None = None, team: bool = False) -> str:
    """A new ID, as .knowr/space.yaml keeps it, and whether the space is a team's. logged_as is for a space that was there
    before it had one."""
    text = f"# This space's ID, which stays when it's renamed.\nversion: 0\nid: {new_id('s')}\ncreated: '{datetime.now().astimezone().replace(microsecond=0).isoformat()}'\n"
    return text + ("team: true\n" if team else "") + (f"logged_as: {json.dumps(logged_as)}\n" if logged_as else "")


def _last_change(repo: Repo) -> int:
    """When main last changed, or 0 if git can't say."""
    try:
        return int(repo.run("log", "-1", "--format=%ct", "refs/heads/main"))
    except (GitError, ValueError):
        return 0


def default_config(description: str | None = None, team: bool = False) -> str:
    """A new space's config.yaml, with its description."""
    text = description if description is not None else TEAM_DESCRIPTION if team else PERSONAL_DESCRIPTION
    return CONFIG_TEMPLATE.replace("{description}", json.dumps(" ".join(text.split()), ensure_ascii=False))


def default_approvals(team: bool = False, shared: bool = False) -> str:
    """A new space's approvals.yaml: a team space redacts text that looks like personal data, and a shared one, email
    addresses and phone numbers."""
    kinds = "{email: redact, phone: redact}" if shared and not team else "{}"
    return APPROVALS_TEMPLATE.replace("{mode}", "redact" if team else "allow").replace("{kinds}", kinds)


def create_space(root: Path, description: str | None = None, team: bool = False, shared: bool = False) -> None:
    """Creates a space with default config and the approval rules, in one commit. Builds it aside, then moves it in place."""
    staging = root.parent / f".{root.name}.creating"
    if staging.exists():
        shutil.rmtree(staging)
    repo = Repo(staging)
    repo.init()
    (staging / ".knowr").mkdir()
    (staging / ".knowr" / "config.yaml").write_text(default_config(description, team))
    (staging / ".knowr" / "approvals.yaml").write_text(default_approvals(team, shared))
    (staging / SPACE_FILE).write_text(_space_file(team=team))
    with repo.write_lock():
        repo.commit_all(f"knowr: create space {root.name}")
    staging.rename(root)


DEFAULT_CONFIG = default_config()
DEFAULT_APPROVALS = default_approvals()
