"""Which pages, claims, and sources belong to the project an agent is working in, found from its session's folder."""

import re
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_FOLDER = 4096
"""Characters of a session's folder; a longer path isn't looked up."""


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


def find(con, folder: str) -> Project | None:
    """The project of a session in this folder, an absolute path: the folder itself or the nearest one above it that
    has a page named for it or sources collected from it. For a folder above, one page must have exactly its name."""
    titles = {path: _names(path, title) for path, title in con.execute("SELECT path, title FROM page").fetchall()}
    collected: dict[str, set[str]] = {}
    for path, project in con.execute("SELECT path, origin_project FROM raw_source WHERE origin_project IS NOT NULL").fetchall():
        collected.setdefault(_dashed(project), set()).add(path)
    start = PurePosixPath(folder)
    for place in (start, *start.parents):
        name = _plain(place.name)
        sources = collected.get(_dashed(str(place)), set()) if name else set()
        named = {path for path, names in titles.items() if name and any(f" {name} " in f" {text} " for text in names)}
        if sources or (named and (place == start or any(name in names for names in titles.values()))):
            claims = con.execute("SELECT DISTINCT claim_id FROM claim_source WHERE NOT kept AND list_contains(?, raw_path)", [sorted(sources)])
            own, beside = _dashed(str(place)), _dashed(str(place.parent)).rstrip("-") + "-"
            others = {_plain(key[len(beside) :]) for key in collected if key.startswith(beside) and not f"{key}-".startswith(f"{own}-")}
            return Project(
                place.name, frozenset(named), frozenset(row[0] for row in claims.fetchall()), frozenset(sources), frozenset(others - {""})
            )
    return None


def _names(path: str, title: str | None) -> set[str]:
    return {_plain(PurePosixPath(path).stem), _plain(title or "")}


def _plain(name: str) -> str:
    """A name as lowercase words, so build-box, Build box, and build_box are the same."""
    return " ".join(re.findall(r"[^\W_]+", name.lower()))


def _dashed(path: str) -> str:
    """A path the way Claude Code names a project's folder: every character but letters and digits as a dash."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)
