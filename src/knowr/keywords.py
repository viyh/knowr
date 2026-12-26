"""Changing a page's keywords, which are in its frontmatter: the rest of the page stays as it is."""

import re
from collections.abc import Sequence

from knowr import browse, changes, edit, secrets, settings
from knowr.index import Index
from knowr.instance import Space
from knowr.operations import KEYWORD_LIMIT, MAX_KEYWORDS
from knowr.pages import parse_page
from knowr.settings import SettingsError

FRONTMATTER = re.compile(r"---[ \t]*\n(.*?)^(?:---|\.\.\.)[ \t]*(?:\n|\Z)", re.DOTALL | re.MULTILINE)


def save(space: Space, index: Index, path: str, wanted: Sequence[str], shown: Sequence[str]) -> list[str]:
    """Commits a page's new keywords on main and returns them. shown is what the page had when the person saw it."""
    browse.page(index, path)
    words = _checked(space, wanted)
    with space.repo.write_lock():
        main = space.repo.resolve(changes.MAIN)
        assert main is not None
        text = space.repo.show(main, path).decode("utf-8")
        page = parse_page(text, path)
        if list(page.keywords) != list(shown):
            raise SettingsError(409, "this page's keywords have changed since it was shown; reload to see them")
        if any(finding.code == "frontmatter" for finding in page.findings):
            raise SettingsError(409, "knowr can't read the settings at the top of this page's file; fix them by hand first")
        if words != list(page.keywords):
            note = f"{path} keywords: {', '.join(page.keywords) or 'none'} -> {', '.join(words) or 'none'}"
            settings.commit(space, {path: with_keywords(text, words).encode()}, "knowr: change keywords", [note])
    return words


def with_keywords(text: str, words: Sequence[str]) -> str:
    """A page's text with these keywords in its frontmatter. Frontmatter left with nothing in it goes."""
    newline = "\r\n" if "\r\n" in text else "\n"
    text = text.replace("\r\n", "\n")
    found = FRONTMATTER.match(text)
    try:
        front = edit.rewrite(found[1] if found else "", [(("keywords",), list(words) or edit.REMOVE)])
    except edit.EditError:
        raise SettingsError(409, "knowr can't change the settings at the top of this page's file as they're written; change them by hand") from None
    if found:
        text = text[found.end() :]
    if front.strip():
        text = f"---\n{front.rstrip()}\n---\n{text}"
    return text.replace("\n", newline)


def _checked(space: Space, wanted: Sequence[str]) -> list[str]:
    """The keywords as they're kept: spaces tidied and repeats left out."""
    words: list[str] = []
    for word in wanted:
        if not isinstance(word, str) or not (tidy := " ".join(word.split())):
            raise SettingsError(400, "a keyword can't be empty")
        if len(tidy) > KEYWORD_LIMIT:
            raise SettingsError(400, f"a keyword is at most {KEYWORD_LIMIT} characters")
        if tidy.lower() not in (kept.lower() for kept in words):
            words.append(tidy)
    if len(words) > MAX_KEYWORDS:
        raise SettingsError(400, f"a page has at most {MAX_KEYWORDS} keywords")
    assert space.cache is not None
    rules = space.secret_rules
    try:
        found = secrets.scanner(space.cache, rules["rules"], rules["allow"]).scan("\n".join(words)) if words else []
    except secrets.ScanError as error:
        raise SettingsError(500, f"{error}, so nothing was saved") from None
    if found:
        raise SettingsError(400, "one of these looks like a secret, which knowr never keeps")
    return words
