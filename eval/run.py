"""The eval runner: builds each case's space, sends its source, has a model answer the worksheet, and grades the result.

Run it through scripts/eval, which runs it in the development image:
  scripts/eval --model NAME [--models FILE] [--private] [CASE ...]

A backend from models.yaml answers each case. A CLI on the host, such as claude, answers through
scripts/knowr-runner, like any other backend.

Grading follows spec/14-eval.md. Results go in eval/results/, which git ignores.
"""

import argparse
import json
import re
import shutil
import sys
import tempfile
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))

from conftest import FAKES, build_history  # noqa: E402

from knowr import answers, changes, files, intake, models, process  # noqa: E402
from knowr.git import Repo  # noqa: E402
from knowr.index import Index  # noqa: E402
from knowr.instance import Space  # noqa: E402
from knowr.worksheets import Worksheets  # noqa: E402

CASES = ROOT / "eval" / "cases"
PRIVATE = ROOT / "eval" / "private"
FIXTURES = ROOT / "eval" / "fixtures"
RESULTS = ROOT / "eval" / "results"
TEXT_FIELDS = ("text", "title", "reason", "note")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/eval", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True, help="a backend named in the models file")
    parser.add_argument("--models", default=str(ROOT / "tmp" / "models.yaml"), help="the models file (default: tmp/models.yaml)")
    parser.add_argument("--private", action="store_true", help="include the cases in eval/private")
    parser.add_argument("--label", help="a name for the results (default: the model)")
    parser.add_argument("cases", nargs="*", help="case IDs or prefixes, such as correction or new-01 (default: all)")
    args = parser.parse_args(argv)
    cases = select(args.cases, args.private)
    entries = models.load_file(Path(args.models))
    if args.model not in entries:
        print(f"eval: {args.models} has no model named {args.model!r}", file=sys.stderr)
        return 2
    if models.on_runner(entries[args.model]):
        entries[args.model].update(api_key_env="KNOWR_RUNNER_KEY", api_key_file=None)
    return run_model(args.model, entries[args.model], cases, args.label or args.model)


def select(wanted: list[str], private: bool) -> list[dict]:
    paths = sorted(CASES.glob("*.yaml")) + (sorted(PRIVATE.glob("*.yaml")) if private and PRIVATE.is_dir() else [])
    cases = [yaml.safe_load(path.read_text()) for path in paths]
    if wanted:
        cases = [case for case in cases if any(case["id"] == item or case["id"].startswith(item) for item in wanted)]
    return cases


# Building a case's space and sending its source


class Built:
    """A case's space under root: a new copy of its fixture."""

    def __init__(self, case: dict, root: Path):
        self.case = case
        self.space = make_space(case["fixture"], root)
        self.index = Index(self.space)
        self.sheets = Worksheets()
        self.rejected: list[list] | None = None
        self.texts: list[str] = []
        self.changes: list[str] = []
        self.changed: dict[str, set[int]] = {}

    def close(self) -> None:
        self.index.close()


def make_space(fixture: str, root: Path) -> Space:
    target = root / "data" / "spaces" / fixture
    shutil.copytree(FIXTURES / fixture, target)
    history = yaml.safe_load((FIXTURES / f"{fixture}.yaml").read_bytes()) or {}
    build_history(Repo(target), history.get("claims") or {})
    return Space(fixture, target, root / "cache")


def fill(text: str) -> str:
    return re.sub(r"\{\{fake:([^}]+)\}\}", lambda match: FAKES[match.group(1)](), text)


def send(built: Built, fakes: bool = True) -> None:
    """Sends the case's source; fakes=False sends text whose fakes were filled in already."""
    case = built.case
    fill_in = fill if fakes else (lambda text: text)
    now = datetime.fromisoformat(case["received"]).replace(hour=12, tzinfo=timezone.utc)
    channel = case.get("channel", "mcp")
    if "source" in case:
        built.texts = [fill_in(case["source"])]
        try:
            receipt = intake.tell(built.space, built.texts[0], channel=channel, now=now)
        except intake.SourceRejected as error:
            built.rejected = [[problem.rule, problem.line] for problem in error.problems]
            return
        built.changes = [receipt["change"]]
        return
    previous = _previous(built.space)
    items = []
    for entry in case["sources"]:
        text = fill_in(entry["text"])
        built.texts.append(text)
        origin = {**entry["origin"], "previous": previous.get(entry["origin"]["path"])}
        items.append(intake.Item(text, "text/markdown", None, origin))
    budget = built.space.config["tell"]["worksheet_budget"]
    result = intake.tell_batch(built.space, items, channel="vacuum", budget=budget, now=now)
    built.changes = list(dict.fromkeys(result["changes"]))


def _previous(space: Space) -> dict[str, str]:
    """The fixture's latest stored source for each origin path, as the service would fill in previous."""
    latest: dict[str, tuple[str, str]] = {}
    for envelope_path in sorted((space.root / "raw").rglob("*.json")):
        envelope = json.loads(envelope_path.read_text())
        origin = envelope.get("origin")
        if origin and origin.get("path"):
            raw = envelope_path.relative_to(space.root).with_suffix(".md").as_posix()
            if origin["path"] not in latest or envelope["received_at"] > latest[origin["path"]][0]:
                latest[origin["path"]] = (envelope["received_at"], raw)
    return {path: raw for path, (_, raw) in latest.items()}


class LocalClient:
    """The two process calls of knowr's API, answered in process, recording each submission."""

    def __init__(self, built: Built):
        self.built = built
        self.submissions: list[tuple[dict, dict]] = []

    def post(self, *parts: str, body: dict) -> dict:
        assert parts[-1] == "process"
        if "operations" not in body and "worksheet" not in body:
            sheet = process.worksheet(self.built.index, self.built.sheets, body.get("change"))
            for entry in sheet.document["sources"] if sheet else []:
                if "changed" in entry:
                    self.built.changed[entry["ref"]] = {number for start, end in entry["changed"] for number in range(start, end + 1)}
            return sheet.document if sheet else {"schema": "knowr.process/0", "status": "idle", "unprocessed": 0}
        body = dict(body)
        agent = body.pop("agent", None)
        result = process.submit(self.built.space, self.built.index, self.built.sheets, body["worksheet"], body, agent)
        self.submissions.append((body, result))
        return result


# Running a model


def run_model(name: str, entry: dict, cases: list[dict], label: str) -> int:
    guide, schema = files.instructions(), files.schema("operations")
    results = []
    with tempfile.TemporaryDirectory() as scratch:
        for case in cases:
            started = time.monotonic()
            built = Built(case, Path(scratch) / case["id"])
            try:
                send(built)
                client = LocalClient(built)
                outcomes, error = [], None
                for change in built.changes:
                    try:
                        outcomes.append(answers.process(client, built.space.name, name, entry, change, guide, schema))
                    except models.ModelError as failure:
                        error = str(failure)
                    except Exception as failure:
                        traceback.print_exc()
                        error = f"crashed: {type(failure).__name__}: {failure}"
                try:
                    result = grade(built, client.submissions, outcomes, error)
                except Exception as failure:
                    traceback.print_exc()
                    result = {"id": case["id"], "category": case["category"], "tries": 0, "passed": False, "first_try": False, "outcome": None,
                              "failures": [f"grading crashed: {type(failure).__name__}: {failure}"]}  # fmt: skip
            finally:
                built.close()
            result["seconds"] = round(time.monotonic() - started, 1)
            results.append(result)
            print(_line(result), flush=True)
    return report(label, {"model": name, "adapter": entry["adapter"], "settings": entry.get("settings"), "backend_model": entry.get("model")}, results)


# Grading


def grade(built: Built, submissions: list[tuple[dict, dict]], outcomes: list, error: str | None) -> dict:
    case, expect = built.case, built.case["expect"]
    failures: list[str] = []
    result = {"id": case["id"], "category": case["category"], "tries": sum(outcome.tries for outcome in outcomes)}
    if expect["outcome"] == "rejected":
        wanted = expect["rejected"]
        found = built.rejected or []
        if found != [[wanted["rule"], wanted["line"]]]:
            failures.append(f"intake should reject with {wanted['rule']} on line {wanted['line']}, found {found or 'nothing'}")
        return {**result, "passed": not failures, "first_try": not failures, "outcome": "rejected" if built.rejected else None, "failures": failures}
    if built.rejected is not None:
        failures.append(f"intake rejected the source: {built.rejected}")
        return {**result, "passed": False, "first_try": False, "outcome": "rejected", "failures": failures}
    approved = [(body, answer) for body, answer in submissions if answer["status"] != "invalid"]
    if error:
        failures.append(error)
    if len(approved) < len(built.changes):
        last = [answer for _, answer in submissions if answer["status"] == "invalid"]
        detail = "; ".join(problem["message"] for problem in last[-1]["problems"][:2]) if last else "no valid submission"
        failures.append(f"validation never passed: {detail}")
    operations = [operation for body, _ in approved for operation in body["operations"] if isinstance(operation, dict) and isinstance(operation.get("op"), str)]
    skipped = [entry for body, _ in approved for entry in body["skipped"]]
    outcome = _outcome([answer["approvals"] for _, answer in approved]) if approved else None
    allowed = expect["outcome"] if isinstance(expect["outcome"], list) else [expect["outcome"]]
    if approved and outcome not in allowed:
        failures.append(f"outcome {outcome}, expected {' or '.join(allowed)}")
    for pattern in expect.get("require") or []:
        count = sum(1 for operation in operations if _matches(pattern, operation))
        low, high = pattern.get("min", 1), pattern.get("max")
        if count < low or (high is not None and count > high):
            failures.append(f"require {_show(pattern)}: {count} matched")
    if expect.get("require_any") and not any(_matches(pattern, op) for pattern in expect["require_any"] for op in operations):
        failures.append("require_any: none of " + ", ".join(_show(pattern) for pattern in expect["require_any"]))
    for pattern in expect.get("forbid") or []:
        if any(_matches(pattern, operation) for operation in operations):
            failures.append(f"forbid {_show(pattern)}: matched")
    for reason in expect.get("skipped") or []:
        if reason not in [entry["reason"] for entry in skipped]:
            failures.append(f"skipped: no {reason}")
    if expect.get("coverage") and approved:
        missing = _uncovered(built, operations, skipped)
        if missing:
            failures.append("coverage: lines not covered: " + ", ".join(missing[:8]))
    everything = json.dumps([body for body, _ in approved], ensure_ascii=False).lower()
    for text in expect.get("never_contains") or []:
        if text.lower() in everything:
            failures.append(f"never_contains: {text!r} appears")
    written = json.dumps(operations, ensure_ascii=False).lower()
    for text in expect.get("never_on_pages") or []:
        if text.lower() in written:
            failures.append(f"never_on_pages: {text!r} appears in an operation")
    first_try = not failures and len(submissions) == len(built.changes)
    policies = [answer["approvals"] for _, answer in approved]
    submitted = [{key: body[key] for key in ("summary", "operations", "skipped")} for body, _ in approved]
    return {**result, "passed": not failures, "first_try": first_try, "outcome": outcome, "operations": len(operations), "failures": failures,
            "policies": policies, "submissions": submitted}  # fmt: skip


def _outcome(policies: list[str]) -> str:
    """What policy decided across a case's changes: applied only if every one applied."""
    return "applied" if all(policy.startswith("applied") for policy in policies) else "waiting"


def _matches(pattern: dict, operation: dict) -> bool:
    for key, wanted in pattern.items():
        if key in ("min", "max"):
            continue
        if key == "op":
            if wanted != "*" and operation["op"] != wanted:
                return False
        elif key == "text_has":
            haystack = " ".join(str(operation.get(field) or "") for field in TEXT_FIELDS).lower()
            if not all(str(item).lower() in haystack for item in wanted):
                return False
        elif key == "claim":
            if operation.get("claim") != wanted and wanted not in (operation.get("claims") or []):
                return False
        elif operation.get(key) != wanted:
            return False
    return True


def _show(pattern: dict) -> str:
    return "{" + ", ".join(f"{key}: {value}" for key, value in pattern.items()) + "}"


def _uncovered(built: Built, operations: list[dict], skipped: list[dict]) -> list[str]:
    covered: dict[str, set[int]] = {}
    for operation in operations:
        sources = operation.get("sources")
        for source in sources if isinstance(sources, list) else []:
            if isinstance(source, dict) and isinstance(source.get("from"), int) and isinstance(source.get("to"), int):
                covered.setdefault(source.get("source"), set()).update(range(source["from"], source["to"] + 1))
    whole = set()
    for entry in skipped:
        if entry["from"] is None:
            whole.add(entry["source"])
        else:
            covered.setdefault(entry["source"], set()).update(range(entry["from"], entry["to"] + 1))
    missing = []
    for number, text in enumerate(built.texts, start=1):
        ref = f"s{number}"
        if ref in whole:
            continue
        wanted = built.changed.get(ref)
        for line_number, line in _content_lines(text):
            if wanted is not None and line_number not in wanted:
                continue
            if line_number not in covered.get(ref, set()):
                missing.append(f"{ref}#L{line_number}")
    return missing


def _content_lines(text: str) -> list[tuple[int, str]]:
    """Lines that need covering: not blank, not a heading, and not frontmatter."""
    lines = text.split("\n")
    skip_until = 0
    if lines and lines[0].strip() == "---":
        for index in range(1, len(lines)):
            if lines[index].strip() == "---":
                skip_until = index + 1
                break
    return [(index + 1, line) for index, line in enumerate(lines) if index >= skip_until and line.strip() and not line.lstrip().startswith("#")]


# Reporting


def _line(result: dict) -> str:
    mark = "pass" if result["passed"] else "FAIL"
    tries = result.get("tries")
    extra = f", {tries} {'try' if tries == 1 else 'tries'}" if tries else ""
    seconds = f", {result['seconds']}s" if result.get("seconds") is not None else ""
    detail = f": {'; '.join(result['failures'])}" if result["failures"] else ""
    return f"{result['id']}: {mark}{extra}{seconds}{detail}"


def report(label: str, about: dict, results: list[dict]) -> int:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder = RESULTS / f"{stamp}-{re.sub(r'[^A-Za-z0-9._-]+', '-', label)}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "results.json").write_text(json.dumps({**about, "label": label, "results": results}, indent=1))
    categories: dict[str, list[dict]] = {}
    for result in results:
        categories.setdefault(result["category"], []).append(result)
    lines = [f"# {label}", "", "| Category | Passed | First try |", "|---|---|---|"]
    for category, items in sorted(categories.items()):
        lines.append(f"| {category} | {sum(item['passed'] for item in items)}/{len(items)} | {sum(item['first_try'] for item in items)}/{len(items)} |")
    passed = sum(item["passed"] for item in results)
    first = sum(item["first_try"] for item in results)
    times = [item["seconds"] for item in results if item.get("seconds") is not None]
    lines += [f"| **All** | **{passed}/{len(results)}** | **{first}/{len(results)}** |", ""]
    if times:
        lines.append(f"Time: {sum(times):.0f}s in all, {sum(times) / len(times):.1f}s a case on average.")
    (folder / "summary.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))
    print(f"Results: {folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
