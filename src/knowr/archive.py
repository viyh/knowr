"""Archiving: a person sets a claim or a page aside. It stays where it is, with its sources and history, but searches,
standing rules, checks, and defrag leave it out until it's brought back."""

import re
from datetime import datetime

from knowr import changes, edits
from knowr.edits import EditError
from knowr.instance import Space, is_page_path
from knowr.pages import CLAIM_ID, Page, main_page, parse_page
from knowr.review import ReviewError, fast_forward
from knowr.words import one_line, plural


def archive(space: Space, target: str, name: str, back: bool = False) -> dict:
    """Archives a claim, by ID, or a page and its subpages, by path, as a change of its own on main. With back, brings
    them back instead."""
    repo = space.repo
    now = datetime.now().astimezone().replace(microsecond=0)
    with repo.write_lock():
        main = repo.resolve(changes.MAIN)
        assert main is not None
        paths = [path for path in repo.tree(main) if is_page_path(path)]
        blobs = repo.read_blobs(f"{main}:{path}" for path in paths)
        pages = {path: parse_page(blobs[f"{main}:{path}"].decode("utf-8", "replace"), path) for path in paths}
        wanted = _wanted(pages, target)
        marks = {path: [claim.id for claim in pages[path].claims if claim.id in ids and claim.archived == back] for path, ids in wanted.items()}
        marks = {path: ids for path, ids in marks.items() if ids}
        if not marks:
            raise ReviewError(409, f"{target} isn't archived" if back else f"{target} is already archived")
        try:
            files = {path: edits.set_archived(repo.show(main, path).decode("utf-8"), path, ids, None if back else now.date().isoformat()) for path, ids in marks.items()}
        except EditError as error:
            raise ReviewError(409, str(error)) from None
        count = sum(map(len, marks.values()))
        change = changes.new_id(repo)
        what = "a claim" if target not in pages else f"{pages[target].title}, {plural(count, 'claim')}"
        op = "unarchive_claim" if back else "archive_claim"
        done = "unarchived" if back else "archived"
        message = f"{done.capitalize()} {what}\n\nKnowr-Change: {change}\nKnowr-Ops: {op}={count}\nKnowr-Decision: {done} by {one_line(name)}\n"
        commit = repo.make_commit(main, {path: text.encode("utf-8") for path, text in files.items()}, message, now.isoformat())
        fast_forward(space, commit)
    return {"change": change, "claims": count, "ids": [claim_id for ids in marks.values() for claim_id in ids], "pages": sorted(marks), "commit": commit}


def _wanted(pages: dict[str, Page], target: str) -> dict[str, set[str]]:
    """The claims a target means, by page: one claim, or every claim on a page and its subpages."""
    if re.fullmatch(CLAIM_ID, target):
        found = {path: {target} for path, page in pages.items() if any(claim.id == target for claim in page.claims)}
        if not found:
            raise ReviewError(404, f"there's no claim {target} on a page")
        return found
    if target not in pages:
        raise ReviewError(404, f"there's no page {target}")
    if not pages[target].claims:
        raise ReviewError(409, f"{target} has no claims to archive")
    return {path: {claim.id for claim in page.claims} for path, page in pages.items() if path == target or main_page(path, pages) == target}
