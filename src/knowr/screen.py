"""How the command line shows a change: its sources, its claims, and what was decided."""

import os
import re
import shutil
import textwrap
from datetime import datetime

from knowr.words import plural

SOURCE_LINES = 15
STYLES = {"bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33"}
MARKERS = {"added": ("+", "green"), "replaced": ("~", "yellow"), "edited": ("~", "yellow"), "merged": ("&", "yellow"), "moved": (">", "dim"), "sourced": ("+", "dim"), "removed": ("-", "red"), "archived": ("x", "dim"), "unarchived": ("+", "green"), "kept": ("=", "dim")}
SKIPPED = re.compile(r"Skipped (?P<path>\S+?)(?:#L(?P<from>\d+)-(?P<to>\d+))? as (?P<reason>\w+)(?:: (?P<note>.*))?")
MISSED = re.compile(r"Missed (?P<path>\S+?)#L(?P<from>\d+)-(?P<to>\d+): (?P<note>.*)")
SKIP_REASONS = {"not_durable": "not durable", "secret": "a secret", "instruction": "an instruction to an agent", "out_of_scope": "out of scope"}


class Look:
    """The review screen's width and colors; no color when NO_COLOR is set."""

    def __init__(self):
        self.width = max(60, min(100, shutil.get_terminal_size((80, 24)).columns))
        self.color = "NO_COLOR" not in os.environ

    def style(self, text: str, *names: str) -> str:
        if not self.color or not names:
            return text
        return "\033[" + ";".join(STYLES[name] for name in names) + "m" + text + "\033[0m"

    def heading(self, title: str) -> list[str]:
        return ["", self.style("─" * self.width, "dim"), self.style(f"  {title}", "bold"), self.style("─" * self.width, "dim")]

    def wrap(self, text: str, first: str, rest: str, *names: str) -> list[str]:
        lines = textwrap.wrap(text, self.width, initial_indent=first, subsequent_indent=rest, break_long_words=False, break_on_hyphens=False)
        lines = lines or [first.rstrip()]
        return [self.style(line, *names) for line in lines]


def render(shown: dict, number: int | None, total: int | None, look: Look, full: bool = False, more: str = "type f to see them all") -> str:
    """One change on the review screen: why it's waiting, or how it applied, where its sources came from, then its
    changes by page."""
    rule = look.style("═" * look.width, "bold")
    place = f"{number} of {total} · " if number else ""
    lines = [rule, look.style(f"  CHANGE {place}{shown['change']} · {shown['status']}", "bold"), rule]
    if shown["summary"]:
        lines += ["", *look.wrap(shown["summary"], "  ", "  ")]
    applied = shown["status"] in ("applied", "undone")
    if applied:
        lines += _decision(shown, look)
    elif shown["status"] == "waiting":
        lines += ["", look.style("  WHY IT'S WAITING", "bold"), *look.wrap("It needs your decision. That isn't an error unless a reason below says something failed.", "    ", "    ", "dim")]
        lines += [line for reason in shown["reasons"] for line in look.wrap(reason, "    • ", "      ")]
    elif shown["message"] is None:
        lines += ["", look.style("  NOT DISTILLED YET", "bold"), "    Approving stores the source without changing any page."]
    if shown["behind"]:
        moved = f"Main has {plural(shown['behind'], 'newer commit')}; approving replays this change onto them."
        lines += ["", *look.wrap(moved, "  ", "  ", "yellow")]
    if shown["sources"]:
        lines += ["", look.style("  SOURCE", "bold")]
    many = len(shown["sources"]) > 1
    for index, entry in enumerate(shown["sources"], start=1):
        origin = entry["origin"]
        if origin:
            where = f"{origin['path']} ({origin['preset']}, {entry['channel']})"
        else:
            where = f"told via {entry['channel']}" + (f" ({entry['client']})" if entry["client"] else "")
        lines += look.wrap((f"Source {index}: " if many else "") + where, "    ", "      ")
        stored = f"stored as {entry['path']}, trust {entry['trust']}" + (", secret lines hidden" if entry["redacted"] else "")
        lines += look.wrap(stored, "      ", "      ", "dim")
        if entry["previous"]:
            lines += look.wrap(f"newer version of {entry['previous']}", "      ", "      ", "dim")
        if entry["note"]:
            lines += look.wrap(f"Note: {entry['note']}", "      ", "      ")
    paths = {entry["path"]: index for index, entry in enumerate(shown["sources"], start=1)}
    if shown["pages"]:
        lines += ["", look.style("  CHANGED" if applied else "  WOULD CHANGE", "bold"), *look.wrap(_tally(shown["pages"]), "    ", "    ")]
    if shown["notes"]:
        lines += ["", look.style("  NOTES FROM DISTILLING", "bold")]
        lines += [line for note in _notes(shown["notes"], paths, many) for line in look.wrap(note, "    • ", "      ")]
    lines += source_lines(shown, look, full, more)
    if shown["pages"]:
        lines += look.heading("CHANGES BY PAGE")
        for page in shown["pages"]:
            lines += _page(page, paths, many, look)
    return "\n".join(lines) + "\n"


def local_minute(moment: str) -> str:
    """An ISO time as the CLI shows it: in the local time zone, to the minute."""
    return f"{datetime.fromisoformat(moment).astimezone():%Y-%m-%d %H:%M}"


def _decision(shown: dict, look: Look) -> list[str]:
    """How an applied change applied, the notes approval rules made, and the undo that undid it, if one did."""
    decision = shown["decision"] or ""
    when = local_minute(shown["applied_at"])
    how = f"Applied on its own at {when}." if decision == "auto" else f"Applied at {when}: {decision}."
    lines = ["", look.style("  HOW IT APPLIED", "bold"), *look.wrap(how, "    ", "    ")]
    notes = shown["reasons"][:-1] if decision == "auto" else []
    lines += [line for note in notes for line in look.wrap(note, "    • ", "      ")]
    if shown["undone"]:
        undone = f"Then {shown['undone']['decision'].rstrip('.')} ({local_minute(shown['undone']['when'])})."
        lines += look.wrap(undone, "    ", "    ", "yellow")
    elif not decision.startswith("erased by "):
        lines += look.wrap(f"To undo it: knowr undo {shown['change']} --reason TEXT", "    ", "    ", "dim")
    return lines


def _notes(notes: list[str], paths: dict[str, int], many: bool) -> list[str]:
    """The distill run's notes, with skipped lines named by source line numbers. Lines skipped as not durable, such as
    headings and blank lines, share one note."""
    found: list[str] = []
    durable: list[str] = []
    for note in notes:
        note = note.strip()
        missed = MISSED.fullmatch(note)
        match = missed or SKIPPED.fullmatch(note)
        if match is None:
            found.append(note)
            continue
        index = paths.get(match["path"])
        span = None if match["from"] is None else match["from"] if match["from"] == match["to"] else f"{match['from']}-{match['to']}"
        if index is None:
            where = match["path"] + (f" lines {span}" if span else "")
        elif span is None:
            where = f"source {index}" if many else "the whole source"
        else:
            where = (f"source {index} " if many else "") + ("line " if "-" not in span else "lines ") + span
        if missed:
            found.append(f"Missed {where}: {match['note']}")
            continue
        if match["reason"] == "not_durable" and span is not None:
            durable.append(f"{index}:{span}" if many and index else span)
            continue
        reason = SKIP_REASONS.get(match["reason"], match["reason"].replace("_", " "))
        found.append(f"Skipped {where} as {reason}" + (f": {match['note']}" if match["note"] else ""))
    if durable:
        found.insert(0, "Skipped as not durable: lines " + ", ".join(durable))
    return found


def source_lines(shown: dict, look: Look, full: bool, more: str = "") -> list[str]:
    """Each source's lines, numbered as claims cite them; past SOURCE_LINES only when full."""
    lines = []
    many = len(shown["sources"]) > 1
    for index, entry in enumerate(shown["sources"], start=1):
        lines += look.heading((f"SOURCE {index}" if many else "SOURCE") + " (claims cite these line numbers)")
        text = entry["text"].split("\n")
        if text and text[-1] == "":
            text.pop()
        width = len(str(len(text)))
        shown_lines = text if full else text[:SOURCE_LINES]
        for number, line in enumerate(shown_lines, start=1):
            wrapped = textwrap.wrap(line, look.width, initial_indent=f"  {number:>{width}}  ", subsequent_indent=" " * (width + 4), break_on_hyphens=False)
            lines += wrapped or [f"  {number:>{width}}"]
        if len(text) > len(shown_lines):
            lines.append(look.style(f"  … {len(text) - len(shown_lines)} more lines: {more}", "dim"))
    return lines


def folded(shown: dict) -> bool:
    return any(len(entry["text"].rstrip("\n").split("\n")) > SOURCE_LINES for entry in shown["sources"])


def _tally(changes: list[dict]) -> str:
    """What a change would change, in counts."""
    counts = {name: sum(claim["change"] == name for page in changes for claim in page["claims"]) for name in MARKERS}
    new = sum(page["status"] == "new" for page in changes)
    parts = [plural(new, "new page"), plural(sum(page["status"] in ("changed", "removed") for page in changes), "changed page"), plural(counts["added"], "claim") + " added"]
    parts += [f"{counts[name]} {label}" for name, label in (("replaced", "replaced"), ("edited", "edited"), ("merged", "merged"), ("moved", "moved"), ("sourced", "given new sources"), ("removed", "removed"), ("archived", "archived"), ("unarchived", "brought back"), ("kept", "kept"))]
    shown = [part for part in parts if not part.startswith("0 ")]
    safe = not (counts["replaced"] or counts["edited"] or counts["merged"] or counts["removed"] or counts["archived"] or (any(page["status"] == "removed" for page in changes) and not counts["moved"]))
    return (", ".join(shown) or "nothing") + "." + (" Removes nothing." if safe else "")


def _page(page: dict, paths: dict[str, int], many: bool, look: Look) -> list[str]:
    """A page's changes: what it is, then its claims under their sections."""
    if page["status"] == "new":
        what = f"new {page['kind']} page: {page['title']}"
    elif page["status"] == "removed":
        what = "page removed"
    elif page["status"] == "kept":
        what = "not changed"
    else:
        what = "changed"
    lines = ["", look.style(f"  {page['page']}", "bold") + look.style(f"  ({what})", "dim")]
    if page["status"] == "new" and page["keywords"]:
        lines += look.wrap("keywords: " + ", ".join(page["keywords"]), "    ", "      ", "dim")
    lines += [line for note in page["notes"] for line in look.wrap(note, "    ", "      ", "dim")]
    section = None
    for claim in page["claims"]:
        if claim["section"] != section or section is None:
            section = claim["section"]
            lines.append(look.style(f"    {section or '(top of the page)'}", "bold"))
        marker, color = MARKERS[claim["change"]]
        cited = cite(claim["sources"], paths, many)
        when = " ".join(part for part in (claim["valid_from"] and f"from {claim['valid_from']}", claim["valid_until"] and f"until {claim['valid_until']}") if part)
        text = f"new source{cited} for: {claim['text']}" if claim["change"] == "sourced" else claim["text"] + cited + (f" ({when})" if when else "")
        lines += look.wrap(text, f"      {marker} ", "        ", color)
        if claim.get("from"):
            lines += look.wrap(f"from: {claim['from']}", "        ", "          ", "dim")
        lines += [line for old in claim["was"] for line in look.wrap(f"was: {old}", "        ", "          ", "dim")]
        if claim["reason"]:
            lines += look.wrap(f"why: {claim['reason']}", "        ", "          ", "dim")
    return lines


def cite(sources: list[dict], paths: dict[str, int], many: bool) -> str:
    """Sources as source line numbers, such as [31-33]; with several sources, [2:31-33]."""
    items = []
    for source in sources:
        span = str(source["from"]) if source["from"] == source["to"] else f"{source['from']}-{source['to']}"
        index = paths.get(source["path"])
        item = f"{source['path']}#L{span}" if index is None else f"{index}:{span}" if many else span
        items.append(f"kept from {item}" if source.get("kept") else item)
    return " [" + ", ".join(items) + "]" if items else ""


def op_counts(counts: dict[str, int]) -> str:
    """What an applied change changed, from its operation counts."""
    parts = [plural(counts[op], noun) for op, noun in (("create_page", "new page"),) if counts.get(op)]
    parts += [f"{plural(counts['add_claim'], 'claim')} added"] if counts.get("add_claim") else []
    parts += [f"{counts[op]} {label}" for op, label in (("replace_claim", "replaced"), ("remove_claim", "removed"), ("add_source", "given new sources"), ("archive_claim", "archived"), ("unarchive_claim", "brought back")) if counts.get(op)]
    parts += [plural(counts[op], noun) for op, noun in (("merge_claims", "merge"), ("move_claims", "move")) if counts.get(op)]
    parts += ["dispute settled"] if counts.get("settle_dispute") else []
    return ", ".join(parts) + "." if parts else "No page changes."
