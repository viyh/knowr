"""Which pages, claims, and sources belong to the project an agent is working in, found from its session's folder."""

import re
import unicodedata
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from knowr import limits
from knowr.pages import claim_kind, page_kind

MAX_FOLDER = 4096
"""Characters of a session's folder; a longer path isn't looked up."""


RULES = """
SELECT v.claim_id, v.page, v.section, list(DISTINCT r.origin_project) FILTER (WHERE r.origin_preset = 'projects' AND r.origin_project IS NOT NULL),
    coalesce(bool_or((r.trust = 'user' OR list_contains(?, r.origin_label)) AND r.origin_preset IS DISTINCT FROM 'projects'), false),
    list(DISTINCT [r.origin_path, coalesce(r.origin_project, '')]) FILTER (WHERE r.origin_path IS NOT NULL AND list_contains(?, r.origin_label))
FROM current_claim v LEFT JOIN claim_source s ON s.claim_id = v.claim_id LEFT JOIN raw_source r ON r.path = s.raw_path GROUP BY ALL
"""
WROTE = """
SELECT s.claim_id, s.raw_path, r.origin_preset, r.origin_device, coalesce(list_contains(?, r.origin_label), false) FROM claim_source s JOIN raw_source r ON r.path = s.raw_path
WHERE NOT s.kept AND (list_contains(?, r.origin_label) OR r.trust = 'user')
"""
LOADED, INSTRUCTED, TOLD = 0, 1, 2
"""Where a person wrote a claim: in instructions that the session's own agent loads on its own device, in others that
hold in the session, or straight to knowr."""
HOME = re.compile(r"^(?:/Users/[^/]+|/home/[^/]+|/root)(?=/|$)")
ANY_HOME = re.compile(HOME.pattern, re.IGNORECASE)
HOME_NAME = re.compile(r"^-(?:(?:Users|home)-[^-]+|root)(?=-|$)")
"""A home folder in the name Claude Code gives a project's."""


@dataclass(frozen=True)
class Project:
    """What belongs to a folder: the pages named for it, and the claims and sources collected from it. others has the
    names of the projects beside it."""

    name: str
    pages: frozenset[str]
    claims: frozenset[str]
    sources: frozenset[str]
    others: frozenset[str]

    def rules(self, page: str, claim_id: str) -> bool:
        """Whether a claim in a page's Rules section is one of this project's rules."""
        return claim_id in self.claims or named_for(page, self.name)

    def holds(self, page: str | None, claim_id: str | None, raw_path: str | None) -> bool:
        return page in self.pages or claim_id in self.claims or raw_path in self.sources

    def asked(self, query: str) -> bool:
        """Whether a query can be about this project: it names no project beside it."""
        text = f" {_plain(query)} "
        return not any(f" {name} " in text for name in self.others)


def named_for(page: str, folder: str) -> bool:
    """Whether a page's file is named for a project's folder, so its Rules section holds that project's rules."""
    name = _plain(PurePosixPath(folder).name)
    return bool(name) and _plain(PurePosixPath(page).stem) == name


def rules(con, labels: Sequence[str]) -> dict[str, str]:
    """Each current rule with the place it holds: the project whose own it is, or nothing for one that holds everywhere,
    which is one on a policy page, one that a person wrote outside any project's files, or one with no source from a
    project's. After it comes the agent or folder that every file a person wrote it in is limited to, if they all are.
    labels name the files a person writes."""
    found = {}
    for claim_id, page, section, projects, general, files in con.execute(RULES, [list(labels), list(labels)]).fetchall():
        if claim_kind(page_kind(page), section) == "policy":
            project = min(projects) if projects and not general and page_kind(page) != "policy" else ""
            limited = {limits.limit(path, own or None) for path, own in files or []}
            found[claim_id] = " ".join(filter(None, [project, "" if "" in limited else " or ".join(sorted(limited))]))
    return found


def wrote(con, labels: Sequence[str], project: Project | None = None, agent: str | None = None, device: str | None = None) -> dict[str, int]:
    """The current claims that a person wrote and that hold in a session of this agent in this project, each with where:
    LOADED, INSTRUCTED, or TOLD, the first that applies. labels name the files a person writes, and device is the ID of
    the one the session is on, or None for the one that knowr runs on."""
    found: dict[str, int] = {}
    for claim_id, path, origin, origin_device, instructions in con.execute(WROTE, [list(labels), list(labels)]).fetchall():
        if instructions and origin == "projects" and (project is None or path not in project.sources):
            continue
        where = TOLD if not instructions else LOADED if (origin, origin_device) == (agent, device) else INSTRUCTED
        found[claim_id] = min(where, found.get(claim_id, where))
    return found


def find(cons: Sequence, folder: str, public: str | None = None) -> list[Project | None]:
    """The project of a session in this folder, an absolute path, as each space has it: the folder itself or the nearest
    one above it that any of them has a page named for, or sources collected from. For a folder above, one page must have
    exactly its name. A source whose project is only a folder's name can be from any folder with that name. In a public
    folder, no folder above it counts, nor does a page with only some of the folder's name."""
    titles, collected = [], []
    for con in cons:
        titles.append({path: _names(path, title) for path, title in con.execute("SELECT path, title FROM page").fetchall()})
        sources: dict[str, set[str]] = {}
        for path, project in con.execute("SELECT path, origin_project FROM raw_source WHERE origin_project IS NOT NULL").fetchall():
            sources.setdefault(_dashed(project), set()).add(path)
        collected.append(sources)
    start = PurePosixPath(folder)
    for place in (start, *start.parents):
        name = _plain(place.name)
        if public and not within(str(place), public):
            break
        if not name:
            continue
        keys = {_dashed(str(place)), _dashed(_home(str(place))), _dashed(place.name)}
        found = [frozenset().union(*(sources.get(key, ()) for key in keys)) for sources in collected]
        named = [frozenset(path for path, names in pages.items() if (name in names if public else any(f" {name} " in f" {text} " for text in names))) for pages in titles]
        if any(found) or (any(named) and (place == start or any(name in names for pages in titles for names in pages.values()))):
            others = _others(place, keys, set().union(*collected))
            return [Project(place.name, pages, _claims(con, sources), sources, others) for con, pages, sources in zip(cons, named, found, strict=True)]
    return [None] * len(cons)


def _claims(con, sources: Collection[str]) -> frozenset[str]:
    """The claims collected from these sources."""
    rows = con.execute("SELECT DISTINCT claim_id FROM claim_source WHERE NOT kept AND list_contains(?, raw_path)", [sorted(sources)])
    return frozenset(claim_id for (claim_id,) in rows.fetchall())


def _others(place: PurePosixPath, own: Collection[str], keys: Collection[str]) -> frozenset[str]:
    """The names of the projects collected from beside this folder, and of those that have only a name."""
    others = {_plain(key) for key in keys if not key.startswith("-") and key not in own}
    for at, parent in ((str(place), str(place.parent)), (_home(str(place)), _home(str(place.parent)))):
        beside = _dashed(parent).rstrip("-") + "-"
        others |= {_plain(key[len(beside) :]) for key in keys if key.startswith(beside) and not f"{key}-".startswith(f"{_dashed(at)}-")}
    return frozenset(others - {""})


def _names(path: str, title: str | None) -> set[str]:
    return {_plain(PurePosixPath(path).stem), _plain(title or "")}


def _plain(name: str) -> str:
    """A name as lowercase words, so build-box, Build box, and build_box are the same."""
    return " ".join(re.findall(r"[^\W_]+", name.lower()))


def unread(noted: Iterable[str], listed: Collection[str], parents: Collection[str]) -> int:
    """How many projects an agent has notes about whose own files aren't collected. noted has the names Claude Code gives
    their folders; listed the projects collected, and parents the folders that projects are found in, as the vacuum
    names them."""
    single = tuple(_dashed(project) for project in listed)
    within = tuple(f"{_dashed(parent)}-" for parent in parents)
    names = {HOME_NAME.sub("-", name) for name in noted if name.startswith("-")} - {"-"}
    return sum(not (name.startswith(within) or any(f"{name}-".startswith(f"{one}-") for one in single)) for name in names)


def _home(path: str) -> str:
    """A path as the vacuum names it: with ~ for a home folder."""
    return HOME.sub("~", path)


def alike(path: str) -> str:
    """A path the same way however it's typed, for systems where capitals and accents don't tell two folders apart."""
    return unicodedata.normalize("NFC", ANY_HOME.sub("~", path)).casefold()


def within(folder: str, other: str) -> bool:
    """Whether a folder is another one or in it, however they're typed."""
    return PurePosixPath(alike(folder)).is_relative_to(alike(other))


def _dashed(path: str) -> str:
    """A path the way Claude Code names a project's folder: every character but letters and digits as a dash."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)
