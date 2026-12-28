"""Distilling one change with a model: asking for the operations, sending back what knowr finds wrong, and trying again."""

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from knowr.models import Reply, asker, key
from knowr.pages import KINDS, page_path
from knowr.worksheets import halve

SAFETY_CALLS = 10
LOCAL_TRIES = 3


def prompt(guide: str, schema: dict, worksheet: dict, note: str | None = None) -> list[dict]:
    """The same prompt for every model: the guide, then the operations schema, then the worksheet, and for one part
    of a worksheet, a note that says which."""
    system = (
        guide.rstrip("\n")
        + "\n\nAnswer with one JSON object: an operations document that follows this JSON Schema. Copy the worksheet's ID into "
        "it. Write nothing outside the JSON object.\n\n"
        + json.dumps(schema, separators=(",", ":"))
    )
    user = "The worksheet:\n\n" + json.dumps(worksheet, indent=1, ensure_ascii=False) + (f"\n\n{note}" if note else "")
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def work_lines(worksheet: dict, part: list[dict] | None) -> list[tuple[str, int, str]]:
    """The lines a part asks for operations on, as (source, line number, text); for None, the whole worksheet's:
    each source's changed lines where it has them, or all its lines."""
    wanted = None if part is None else {(span["source"], line) for span in part for line in range(span["from"], span["to"] + 1)}
    work = []
    for entry in worksheet["sources"]:
        changed = {line for start, end in entry["changed"] for line in range(start, end + 1)} if "changed" in entry else None
        for shown in entry["text"].split("\n")[:-1]:
            number, text = shown.split(": ", 1) if ": " in shown else (shown.rstrip(":"), "")
            line = int(number)
            if (wanted is None and (changed is None or line in changed)) or (wanted is not None and (entry["ref"], line) in wanted):
                work.append((entry["ref"], line, text))
    return work


def part_view(worksheet: dict, parts: list[list[dict]], number: int, earlier: list[dict]) -> tuple[dict, str]:
    """One part of a split worksheet, as the model sees it: the sources with only the part's lines, and the pages
    that earlier parts' answers create; and the note that says which part it is."""
    wanted: dict[str, set[int]] = {}
    for span in parts[number]:
        wanted.setdefault(span["source"], set()).update(range(span["from"], span["to"] + 1))
    sources = []
    for entry in worksheet["sources"]:
        lines = wanted.get(entry["ref"])
        if lines is None:
            continue
        text = "".join(f"{line}\n" for line in entry["text"].split("\n")[:-1] if int(line.split(":", 1)[0]) in lines)
        shown = {**entry, "text": text}
        if "changed" in entry:
            changed = sorted(line for start, end in entry["changed"] for line in range(start, end + 1) if line in lines)
            shown["changed"] = []
            for line in changed:
                if shown["changed"] and shown["changed"][-1][1] == line - 1:
                    shown["changed"][-1][1] = line
                else:
                    shown["changed"].append([line, line])
        sources.append(shown)
    pages = list(worksheet["pages"])
    for answer in earlier:
        for operation in answer["operations"]:
            if isinstance(operation, dict) and operation.get("op") == "create_page" and isinstance(operation.get("page"), str):
                fields = {"kind": operation.get("kind"), "title": operation.get("title"), "sections": operation.get("sections") or []}
                path = page_path(operation["page"], operation["kind"]) if operation.get("kind") in KINDS else operation["page"]
                pages.append({"path": path, **fields})
    view = {key: value for key, value in worksheet.items() if key != "parts"} | {"sources": sources, "pages": pages}
    spans = ", ".join(f"{span['source']} lines {span['from']} to {span['to']}" for span in parts[number])
    note = (
        f"This worksheet is long, so it's split into {len(parts)} parts, each asked for on its own. This is part {number + 1}: "
        f"{spans}. The sources show only those lines. Write operations and skips for them only; the other parts cover the rest."
    )
    if number:
        note += " The pages include those that earlier parts create: add claims to them rather than creating them again."
    return view, note


@dataclass
class Outcome:
    change: str
    status: str
    tries: int
    operations: int
    seconds: float
    detail: str
    replies: list[dict] = field(default_factory=list)
    submissions: list[dict] = field(default_factory=list)
    failed: dict[str, int] = field(default_factory=dict)
    """How many problems of each kind the failed tries had, together."""


def distill(
    client, space: str, name: str, entry: dict, change: str, guide: str, schema: dict, before_call: Callable[[], None] | None = None
) -> Outcome:
    """Distills a queued change with a model. A model whose answers keep failing leaves the change queued.

    Each retry sends the prompt with only the last answer and what was wrong with it, so the conversation doesn't
    grow past the model's context on a large worksheet, and asks for only the fixes, which are worked into the last
    answer, so a long answer isn't written again for a few problems. A worksheet split into parts is asked for a part
    at a time, and the answers are joined into one submission; a retry goes to each part with problems, with that
    part's answer and its problems. An answer that stops at the output limit has its lines split in two, each asked
    for on its own, until a part is a single line. When a part's fixes stay unusable, its last answer is submitted
    again as it was, so the last try can still keep what passes. The outcome carries every reply and each submission's problems.
    before_call runs before each request to the model, and may raise to stop."""
    sheet = client.post("s", space, "distill", body={"change": change})
    if str(sheet.get("instructions")).startswith("defrag/"):
        guide, schema = client.get("schema", "defrag")["text"], client.get("schema", "defrag-operations")
        items = schema["properties"]["operations"]["items"]
        items["anyOf"] = [item for item in items["anyOf"] if item["$ref"].rpartition("/")[2] in sheet["answer_with"]]
    parts: list[list[dict] | None] = list(sheet.get("parts") or [None])
    asking = _Asking(asker(name, entry), entry, before_call, SAFETY_CALLS * len(parts), whole=len(parts) > 1)
    agent = name if entry["adapter"] == "command" else f"{name} ({entry['model']})"
    started = time.monotonic()
    submitted: list[dict] = []
    failed: dict[str, int] = {}

    def outcome(status: str, tries: int, kept: int, detail: str) -> Outcome:
        return Outcome(change, status, tries, kept, time.monotonic() - started, detail, asking.replies, submitted, failed)

    bases: list[list[dict]] = []
    answers: list[dict] = []
    shown: list[str] = []
    while len(answers) < len(parts):
        number = len(answers)
        base = prompt(guide, schema, sheet) if parts == [None] else prompt(guide, schema, *part_view(sheet, parts, number, answers))
        halves = halve(work_lines(sheet, parts[number]))
        answer, text = asking.ask(number, base, None, split=bool(halves))
        if answer is None and asking.capped:
            parts[number : number + 1] = halves
            asking.split(number)
            continue
        if answer is None:
            return outcome("queued", 0, 0, text or "no answer")
        bases.append(base)
        answers.append(answer)
        shown.append(text)
    tries = 0
    while True:
        submission = dict(answers[0]) if len(parts) == 1 else _join(answers)
        submission.setdefault("operations", None)
        submission["schema"] = "knowr.operations/0"
        submission["worksheet"] = sheet["worksheet"]
        tries += 1
        result = client.post("s", space, "distill", body={**submission, "agent": agent})
        operations = submission.get("operations")
        submitted.append({"operations": len(operations) if isinstance(operations, list) else None, "problems": result.get("problems") or []})
        status = result.get("status") if isinstance(result, dict) else None
        failed = result.get("failed") or {}
        if status not in ("invalid", "waiting", "applied"):
            return outcome("queued", tries, 0, f"knowr didn't take the answer as a submission (status {status!r})")
        if status != "invalid":
            kept = len(operations if isinstance(operations, list) else []) - len(result.get("dropped") or [])
            return outcome(status, tries, kept, result.get("approvals") or "")
        last = "; ".join(_problem_line(item) for item in result.get("problems", [])[:3])
        if result.get("tries_left", 0) <= 0:
            return outcome("queued", tries, 0, last)
        grouped = {0: result.get("problems", [])} if len(parts) == 1 else _by_part(result.get("problems", []), answers, parts)
        for number, problems in grouped.items():
            feedback = _feedback(problems, last_try=result.get("tries_left") == 1)
            messages = [*bases[number], {"role": "assistant", "content": shown[number]}, {"role": "user", "content": feedback}]
            answer, text = asking.ask(number, messages, answers[number])
            if answer is not None:
                answers[number], shown[number] = answer, text


def _feedback(problems: list[dict], last_try: bool) -> str:
    """What to tell the model of its answer's problems."""
    feedback = "knowr checked that answer and found these problems:\n" + json.dumps(problems, indent=1, ensure_ascii=False) + "\n" + FIXES
    if any(LINES.fullmatch(problem.get("field") or "") for problem in problems):
        feedback += " " + ADDITIONS
    elif any("add_claim of its own" in problem["message"] for problem in problems):
        feedback += " " + SPLIT
    if last_try:
        feedback += " This is the last try: operations that still have problems are left out, and the rest is kept."
    return feedback


class _Asking:
    """Asks a model for usable answers: JSON objects, with fixes worked into the answer they fix. An unusable answer
    is sent back with why, up to LOCAL_TRIES for each part, and the requests stop at a safety limit. For a part of a
    split worksheet (whole), an answer also needs an operations list, since the parts' lists are joined."""

    def __init__(self, complete: Callable[[list[dict]], Reply], entry: dict, before_call: Callable[[], None] | None, calls: int, whole: bool):
        self.complete = complete
        self.entry = entry
        self.before_call = before_call
        self.calls_left = calls
        self.whole = whole
        self.unusable: dict[int, int] = {}
        self.replies: list[dict] = []
        self.capped = False

    def split(self, part: int) -> None:
        """Makes room for a part split in two: its unusable answers start over, and the halves get their requests."""
        self.unusable.pop(part, None)
        self.calls_left += SAFETY_CALLS
        self.whole = True

    def ask(self, part: int, messages: list[dict], current: dict | None, split: bool = False) -> tuple[dict | None, str]:
        """An answer without its schema and worksheet fields, and its text to show in a retry; or None and why the
        last answer was unusable, empty when the requests ran out first. With split, an answer that stops at the
        output limit returns None at once and sets capped, so the part can be split instead of asked again."""
        start = messages
        problem = ""
        self.capped = False
        while self.calls_left > 0:
            self.calls_left -= 1
            if self.before_call is not None:
                self.before_call()
            reply = self.complete(messages)
            self.replies.append({"part": part, "stopped": reply.stopped, "tokens": reply.tokens, "text": reply.text})
            answer, problem = _parse(reply, self.entry)
            if answer is None and split and reply.stopped:
                self.capped = True
                return None, problem
            shown = reply.text
            if answer is not None and current is not None and "operations" not in answer:
                answer, problem = _combine(current, answer)
                shown = json.dumps(answer, ensure_ascii=False) if answer is not None else reply.text
            if answer is not None and self.whole:
                problem = _shape(answer)
                answer = None if problem else answer
            if answer is None:
                self.unusable[part] = self.unusable.get(part, 0) + 1
                if self.unusable[part] >= LOCAL_TRIES:
                    return None, problem
                again = f"{problem} Answer again with only the JSON object."
                messages = [*(start if current is None else messages), {"role": "assistant", "content": reply.text}, {"role": "user", "content": again}]
                continue
            return {key: value for key, value in answer.items() if key not in ("schema", "worksheet")}, shown
        return None, problem


def _shape(answer: dict) -> str:
    if not isinstance(answer.get("operations"), list):
        return 'That answer had no "operations" list.'
    if not isinstance(answer.get("skipped", []), list):
        return 'That answer\'s "skipped" wasn\'t a list.'
    return ""


def _join(answers: list[dict]) -> dict:
    """One submission from the parts' answers: the first summary given, and every part's operations and skips."""
    summaries = [answer["summary"] for answer in answers if isinstance(answer.get("summary"), str) and answer["summary"].strip()]
    listed = [answer.get("operations") for answer in answers]
    skipped = [answer.get("skipped", []) for answer in answers]
    return {
        "summary": summaries[0] if summaries else "",
        "operations": [operation for part in listed for operation in part] if all(isinstance(part, list) for part in listed) else None,
        "skipped": [entry for part in skipped for entry in part] if all(isinstance(part, list) for part in skipped) else None,
    }


LINES = re.compile(r"(s\d+)#L(\d+)-(\d+)")


def _by_part(problems: list[dict], answers: list[dict], parts: list[list[dict]]) -> dict[int, list[dict]]:
    """A joined submission's problems by the part whose answer has them, numbered as in that answer. Missed lines go to
    the parts they're in. A problem with the whole submission goes to the first part, and too many operations to the
    part with the most."""
    grouped: dict[int, list[dict]] = {}
    for problem in problems:
        lines = LINES.fullmatch(problem.get("field") or "")
        if lines:
            ref, first, last = lines.group(1), int(lines.group(2)), int(lines.group(3))
            for number, part in enumerate(parts):
                for span in part:
                    start, end = max(first, span["from"]), min(last, span["to"])
                    if span["source"] == ref and start <= end:
                        grouped.setdefault(number, []).append({**problem, "field": f"{ref}#L{start}-{end}"})
            continue
        number, local = 0, dict(problem)
        index, field = problem.get("index"), problem.get("field") or ""
        skip = re.match(r"skipped\[(\d+)\]", field)
        if isinstance(index, int):
            number, local["index"] = _locate(index, [_size(answer, "operations") for answer in answers])
        elif skip:
            number, position = _locate(int(skip.group(1)), [_size(answer, "skipped") for answer in answers])
            local["field"] = f"skipped[{position}]{field[skip.end():]}"
        elif field in ("operations", "skipped"):
            broken = [part for part, answer in enumerate(answers) if not isinstance(answer.get(field, []), list)]
            number = broken[0] if broken else max(range(len(answers)), key=lambda part: _size(answers[part], field))
        grouped.setdefault(number, []).append(local)
    return grouped


def _size(answer: dict, key: str) -> int:
    """How many entries an answer's list has, or 0 when it isn't a list."""
    value = answer.get(key)
    return len(value) if isinstance(value, list) else 0


def _locate(position: int, sizes: list[int]) -> tuple[int, int]:
    """Which list a position in the joined lists falls in, and its position there."""
    for number, size in enumerate(sizes):
        if position < size:
            return number, position
        position -= size
    return len(sizes) - 1, position + sizes[-1]


FIXES = (
    'Answer with only the fixes, as a JSON object like {"fixes": [{"index": 3, "operation": {...}}]}: for each operation '
    "with a problem, its index and the whole corrected operation, or null as the operation to leave it out when no line "
    'of the source supports it. Operations you don\'t list stay as they are. Add "summary" or "skipped" only to replace them.'
)
ADDITIONS = (
    "A field like s1#L23-24 names lines you neither cited nor skipped. Handle each fact in them now: put new operations in "
    '"add" and lines to skip in "skip", beside "fixes", like {"fixes": [], "add": [{"op": "add_claim", ...}], "skip": '
    '[{"source": "s1", "from": 24, "to": 24, "reason": "not_durable", "note": null}]}. If an operation already says what a '
    "line says, fix that operation to cite the line too."
)
SPLIT = (
    'Put the new add_claim operations in "add", beside "fixes", like {"fixes": [{"index": 3, "operation": {...}}], '
    '"add": [{"op": "add_claim", ...}]}.'
)


def _combine(current: dict, answer: dict) -> tuple[dict | None, str]:
    """The last answer with an answer's fixes applied, or None and what's wrong with the fixes. A fix for an
    operation the last answer doesn't have is left out, since there's nothing for it to change. A summary or skipped
    list given as an entry in fixes counts as if it were beside them. Operations in add and entries in skip go after
    the last answer's own."""
    more = {key: answer.get(key) or [] for key in ("add", "skip")}
    for key, entries in more.items():
        if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
            return None, f'"{key}" needs a list of {"operations" if key == "add" else "lines to skip"}.'
    fixes = answer.get("fixes", [] if any(more.values()) else None)
    if not isinstance(fixes, list):
        return None, 'That answer had neither "operations" nor a "fixes" list.'
    operations = list(current.get("operations") or [])
    replaced: dict[int, dict | None] = {}
    whole = {key: answer[key] for key in ("summary", "skipped") if key in answer}
    for number, fix in enumerate(fixes):
        if isinstance(fix, dict) and fix.get("index") is None and fix.get("operation") is None and ("summary" in fix or "skipped" in fix):
            whole = {**{key: fix[key] for key in ("summary", "skipped") if key in fix}, **whole}
            continue
        index = fix.get("index") if isinstance(fix, dict) else None
        if not isinstance(index, int) or isinstance(index, bool):
            return None, f"fixes[{number}] needs the index of an operation in the last answer, 0 to {len(operations) - 1}."
        if "operation" not in fix or not (fix["operation"] is None or isinstance(fix["operation"], dict)):
            return None, f"fixes[{number}] needs an operation: the whole corrected operation, or null to leave it out."
        if 0 <= index < len(operations):
            replaced[index] = fix["operation"]
    combined = {**current, "operations": [replaced.get(index, operation) for index, operation in enumerate(operations)]}
    combined["operations"] = [operation for operation in combined["operations"] if operation is not None] + more["add"]
    combined |= whole
    if more["skip"]:
        combined["skipped"] = [*(combined.get("skipped") or []), *({"note": None, **entry} for entry in more["skip"])]
    return combined, ""


def _parse(reply: Reply, entry: dict) -> tuple[dict | None, str]:
    if reply.stopped:
        return None, f"That answer stopped at the output limit ({entry['max_tokens']} tokens) before it was complete. Answer again covering the same source, but more tersely: shorter claim text and notes, and no keywords or sections you don't need."
    text = reply.text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    try:
        value: Any = json.loads(text)
    except json.JSONDecodeError as error:
        return None, f"That answer wasn't JSON ({error.msg} at line {error.lineno})."
    if not isinstance(value, dict):
        return None, "That answer was JSON but not an object."
    return value, ""


def _problem_line(problem: dict) -> str:
    where = f"operation {problem['index']}" if problem.get("index") is not None else "submission"
    return f"{where}, {problem['field'] or 'whole'}: {problem['message']}"
