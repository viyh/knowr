"""An instance's data folder: its spaces, its token file, and first start."""

import json
import os
import re
import shutil
import time
import zoneinfo
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from knowr import files
from knowr.git import Repo
from knowr.pages import Finding, Page, parse_page

SPACE_NAME = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")
DEFAULT_SPACE = "me"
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
  every: 1d
  limit: 20
  # How close in meaning two claims must be to look at them together, from 0.5 to 1.
  similar: 0.85
  # A page with more claims than this is organized into a main page and subpages. Policy
  # pages stay whole.
  page_size: 50

lint:
  # How long a change can stay queued or waiting before knowr lint lists it.
  old_after: 14d

# The trust each channel's sources get: agent or imported, or owner for ui, what a person adds in the web UI.
channels:
  mcp: agent
  http: agent
  cli: agent
  ui: owner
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
# priority plus 1 of each member behind it, each counted once. In a space with
# one member, what a person wrote (your_files) wins over what agents noted, and
# the newer of two things a person wrote wins.
disputes:
  # How far ahead a side's support must be to win, in a space with several members.
  lead: 1
  # After this long, the side with more support wins, or on a tie the one with the
  # newer source.
  settle_after: 1d
  # A lower-priority member replacing a higher-priority member's claim:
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
  mode: {personal_data}
  # Modes for some kinds only: email, phone, ip, home_path, or local_name.
  kinds: {}
  # Matches that don't count, as regular expressions, such as your team's own
  # email domain: '.*@example\\.com'.
  allow: []

# Your own files, written as instructions to agents, by the source the vacuum
# names: CLAUDE.md, rules, and agent memories.
own_instructions: [user-instructions, user-rules, auto-memory]

# The files a person writes, by the source the vacuum names. What they say wins
# over what agents noted, and when a line goes from them, so do its claims.
your_files: [user-instructions, user-rules, project-instructions, project-rules]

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

DEFAULT_TOKENS = """\
# Network tokens, stored only as SHA-256 hashes. Manage them with knowr token.
version: 0
tokens: []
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

    @classmethod
    def from_env(cls) -> "Instance":
        return cls(Path(os.environ.get("KNOWR_DATA", "/data")), Path(os.environ.get("KNOWR_CACHE", "/var/cache/knowr")))

    @property
    def spaces_dir(self) -> Path:
        return self.root / "spaces"

    @property
    def tokens_file(self) -> Path:
        return self.root / "tokens.yaml"

    @property
    def members_file(self) -> Path:
        return self.root / "members.yaml"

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
    def sessions_file(self) -> Path:
        return self.root / "sessions.json"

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
        if not (self.spaces_dir / DEFAULT_SPACE).exists():
            create_space(self.spaces_dir / DEFAULT_SPACE)
            created.append(f"space {DEFAULT_SPACE}")
        if not self.config_file.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            self.config_file.write_text(DEFAULT_SETTINGS, encoding="utf-8")
            created.append("config.yaml")
        if not self.tokens_file.exists():
            self.root.mkdir(parents=True, exist_ok=True)
            descriptor = os.open(self.tokens_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "w") as tokens:
                tokens.write(DEFAULT_TOKENS)
            created.append("tokens.yaml")
        return created

    def space_names(self) -> list[str]:
        if not self.spaces_dir.is_dir():
            return []
        return sorted(
            entry.name
            for entry in self.spaces_dir.iterdir()
            if SPACE_NAME.fullmatch(entry.name) and entry.is_dir() and not entry.is_symlink()
        )

    def space(self, name: str) -> "Space":
        root = self.spaces_dir / _space_name(name)
        if not root.is_dir() or root.is_symlink():
            raise SpaceError(f"there's no space named {name!r}")
        return Space(name, root, self.cache)

    def create_space(self, name: str, description: str | None = None, team: bool = False) -> "Space":
        """Makes a new space; a team space redacts text that looks like personal data."""
        root = self.spaces_dir / _space_name(name)
        if root.exists():
            raise SpaceTaken(f"there's already a space named {name!r}")
        create_space(root, description, team)
        return Space(name, root, self.cache)

    def tokens(self) -> dict:
        return files.load_yaml(self.tokens_file, "tokens")


@dataclass
class Space:
    """One space: a git repo of pages and raw sources, with its own config and the approval rules."""

    name: str
    root: Path
    cache: Path | None = None

    @cached_property
    def repo(self) -> Repo:
        return Repo(self.root)

    @property
    def members(self) -> dict[str, int]:
        """Each listed member's priority, from the instance's members.yaml, read each time."""
        from knowr import members

        return members.load(self.root.parent.parent / "members.yaml")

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


def _space_name(name: str) -> str:
    if not SPACE_NAME.fullmatch(name):
        raise SpaceError(f"{name!r} isn't a space name: lowercase letters, digits, and dashes, at most 32")
    return name


def default_config(description: str | None = None, team: bool = False) -> str:
    """A new space's config.yaml, with its description."""
    text = description if description is not None else TEAM_DESCRIPTION if team else PERSONAL_DESCRIPTION
    return CONFIG_TEMPLATE.replace("{description}", json.dumps(" ".join(text.split()), ensure_ascii=False))


def default_approvals(team: bool = False) -> str:
    """A new space's approvals.yaml: a team space redacts text that looks like personal data."""
    return APPROVALS_TEMPLATE.replace("{personal_data}", "redact" if team else "allow")


def create_space(root: Path, description: str | None = None, team: bool = False) -> None:
    """Creates a space with default config and the approval rules, in one commit. Builds it aside, then moves it in place."""
    staging = root.parent / f".{root.name}.creating"
    if staging.exists():
        shutil.rmtree(staging)
    repo = Repo(staging)
    repo.init()
    (staging / ".knowr").mkdir()
    (staging / ".knowr" / "config.yaml").write_text(default_config(description, team))
    (staging / ".knowr" / "approvals.yaml").write_text(default_approvals(team))
    with repo.write_lock():
        repo.commit_all(f"knowr: create space {root.name}")
    staging.rename(root)


DEFAULT_CONFIG = default_config()
DEFAULT_APPROVALS = default_approvals()
