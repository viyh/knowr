"""The ask eval: runs each case's session through knowr's own hook, in process, and grades what reached the agent.

Run it in the development image:
  scripts/dev --offline uv run --all-packages python eval/ask.py [--cases DIR]... [--space PATH] [--spaces N] [--against RUN] [CASE ...]

Cases are in eval/ask; --cases adds a folder. A case with no fixture runs against a copy of the space at --space.
Grading follows the Ask eval section of spec/14-eval.md. Results go in eval/results/, which git ignores.
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "eval"))

from conftest import build_history  # noqa: E402
from run import FIXTURES, make_space  # noqa: E402

from knowr import hooks  # noqa: E402
from knowr.ask import Answer, Item, answer, tokens  # noqa: E402
from knowr.git import Repo  # noqa: E402
from knowr.index import Index  # noqa: E402
from knowr.ids import new_id  # noqa: E402
from knowr.instance import Space  # noqa: E402
from knowr.places import Place  # noqa: E402

CASES = ROOT / "eval" / "ask"
RESULTS = ROOT / "eval" / "results"
# The defaults of `knowr hook claude-code`.
DEFAULTS = {"budget": 400, "start_budget": hooks.MAX_BUDGET, "min_terms": 2}
FIELDS = {"id", "category", "fixture", "folder", "prompts", "asks", "expect", *DEFAULTS}
EXPECT = {"found", "within", "absent", "nothing"}


class CaseError(Exception):
    """A case that can't be read or built."""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="eval/ask.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", action="append", default=[], metavar="DIR", help="also run the cases in this folder")
    parser.add_argument("--space", metavar="PATH", help="a copy of a space, for cases with no fixture")
    parser.add_argument("--spaces", type=int, default=1, metavar="N", help="deal each fixture's pages over this many spaces, and answer from all of them")
    parser.add_argument("--against", metavar="RUN", help="an earlier run's results.json, or its folder, to compare with")
    parser.add_argument("wanted", nargs="*", metavar="CASE", help="case IDs or prefixes, such as scope or rules-01 (default: all)")
    args = parser.parse_args(argv)
    if args.spaces < 1:
        parser.error("--spaces must be 1 or more")
    try:
        cases = select([CASES, *map(Path, args.cases)], args.wanted)
        earlier = read_run(Path(args.against)) if args.against else None
        with tempfile.TemporaryDirectory() as root:
            spaces = Spaces(Path(root), Path(args.space) if args.space else None, args.spaces)
            try:
                results = [grade(case, session(spaces.places(case), case)) for case in cases]
            finally:
                spaces.close()
    except CaseError as error:
        print(f"ask eval: {error}", file=sys.stderr)
        return 2
    run = {"commit": commit(), "space": args.space, "spaces": args.spaces, "results": results, "summary": summarize(results)}
    folder = RESULTS / f"{datetime.now().strftime('%Y%m%d-%H%M%S')}-ask"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "results.json").write_text(json.dumps(run, indent=1) + "\n")
    print(report(run, earlier))
    print(f"\nResults: {folder.relative_to(ROOT) if folder.is_relative_to(ROOT) else folder}/results.json")
    return 0


# Reading cases


def select(folders: list[Path], wanted: list[str]) -> list[dict]:
    """The cases in these folders, checked, optionally only those whose ID is or starts with one of wanted."""
    cases, seen = [], set()
    for folder in folders:
        if not folder.is_dir():
            raise CaseError(f"{folder} isn't a folder")
        for path in sorted(folder.glob("*.yaml")):
            case = check(path)
            if case["id"] in seen:
                raise CaseError(f"{path}: another case already has the ID {case['id']}")
            seen.add(case["id"])
            cases.append(case)
    if wanted:
        cases = [case for case in cases if any(case["id"] == item or case["id"].startswith(item) for item in wanted)]
        if not cases:
            raise CaseError(f"no case matches {', '.join(wanted)}")
    return cases


def check(path: Path) -> dict:
    """A case file, read and checked against the case format."""
    try:
        case = yaml.safe_load(path.read_text())
    except (OSError, yaml.YAMLError) as error:
        raise CaseError(f"{path}: {error}") from None
    if not isinstance(case, dict):
        raise CaseError(f"{path}: a case is a mapping")
    if extra := sorted(set(case) - FIELDS):
        raise CaseError(f"{path}: unknown fields {', '.join(extra)}")
    for name in ("id", "category"):
        if not isinstance(case.get(name), str) or not case[name]:
            raise CaseError(f"{path}: {name} must be text")
    if ("prompts" in case) == ("asks" in case):
        raise CaseError(f"{path}: a case has prompts or asks")
    for name in ("prompts", "asks"):
        if name in case and (not isinstance(case[name], list) or not all(isinstance(text, str) and text.strip() for text in case[name])):
            raise CaseError(f"{path}: {name} must be a list of text")
    for name in ("fixture", "folder"):
        if name in case and not isinstance(case[name], str):
            raise CaseError(f"{path}: {name} must be text")
    for name in DEFAULTS:
        if name in case and (isinstance(case[name], bool) or not isinstance(case[name], int) or case[name] < 1):
            raise CaseError(f"{path}: {name} must be a whole number above 0")
    expect = case.get("expect")
    if not isinstance(expect, dict) or not expect or set(expect) - EXPECT:
        raise CaseError(f"{path}: expect must have one or more of {', '.join(sorted(EXPECT))}")
    for name in ("found", "absent"):
        entries = expect.get(name, [])
        if not isinstance(entries, list) or not all(_entry(entry) for entry in entries):
            raise CaseError(f"{path}: {name} lists claim IDs, {{page, text_has}}, or {{source, text_has}}")
    if "within" in expect and (isinstance(expect["within"], bool) or not isinstance(expect["within"], int) or expect["within"] < 1):
        raise CaseError(f"{path}: within must be a whole number above 0")
    if "nothing" in expect and not isinstance(expect["nothing"], bool):
        raise CaseError(f"{path}: nothing must be true or false")
    return case


def _entry(entry) -> bool:
    if isinstance(entry, str):
        return bool(entry)
    if not isinstance(entry, dict) or len({"page", "source"} & set(entry)) != 1 or set(entry) - {"page", "source", "text_has"}:
        return False
    place = entry.get("page", entry.get("source"))
    has = entry.get("text_has", [])
    return isinstance(place, str) and isinstance(has, list) and all(isinstance(text, str) for text in has)


# Building spaces and running sessions


class Spaces:
    """Each fixture's space, or the several its pages are dealt over, built once in a throwaway folder, and a copy of the
    space at --space."""

    def __init__(self, root: Path, space: Path | None, count: int = 1):
        self.root, self.space, self.count = root, space, count
        self.made: dict[str | None, list[Place]] = {}

    def places(self, case: dict) -> list[Place]:
        fixture = case.get("fixture")
        if fixture not in self.made:
            built = self._build(fixture, case["id"])
            spaces = [built] if fixture is None or self.count == 1 else deal(built, fixture, self.count, self.root)
            self.made[fixture] = [Place(Index(space), space.id, space.name, "shared", True) for space in spaces]
        return self.made[fixture]

    def _build(self, fixture: str | None, case_id: str) -> Space:
        if fixture is None:
            if self.space is None:
                raise CaseError(f"{case_id} has no fixture and there's no --space")
            if not (self.space / ".knowr" / "config.yaml").is_file():
                raise CaseError(f"{self.space} isn't a space: it has no .knowr/config.yaml")
            target = self.root / "data" / "spaces" / self.space.name
            shutil.copytree(self.space, target)
            return Space(self.space.name, target, self.root / "cache")
        if not (ROOT / "eval" / "fixtures" / fixture).is_dir():
            raise CaseError(f"{case_id}: there's no fixture named {fixture!r}")
        return make_space(fixture, self.root)

    def close(self) -> None:
        for places in self.made.values():
            for place in places:
                place.index.close()


def deal(space: Space, fixture: str, count: int, root: Path) -> list[Space]:
    """New spaces with a fixture's pages dealt over them in turn, each with the sources its pages cite. The first also
    has the sources that no page cites."""
    pages = sorted(path.relative_to(space.root) for path in (space.root / "pages").rglob("*.md"))
    sources = sorted(path.relative_to(space.root) for path in (space.root / "raw").rglob("*.md"))
    texts = {page: (space.root / page).read_text() for page in pages}
    claims = (yaml.safe_load((FIXTURES / f"{fixture}.yaml").read_bytes()) or {}).get("claims") or {}
    made = []
    for number in range(count):
        name, own = f"{fixture}-{number + 1}", pages[number::count]
        target = root / "data" / "spaces" / name
        shutil.copytree(space.root / ".knowr", target / ".knowr")
        about = target / ".knowr" / "space.yaml"
        about.write_text(about.read_text().replace(space.id, new_id("s")))
        cited = [source for source in sources if any(str(source) in texts[page] for page in own) or (number == 0 and not any(str(source) in text for text in texts.values()))]
        for path in (*own, *cited, *(source.with_suffix(".json") for source in cited)):
            (target / path).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(space.root / path, target / path)
        ids = {claim for page in own for claim in re.findall(r"^\[\^(\w+)\]:", texts[page], re.M)}
        build_history(Repo(target), {claim: about for claim, about in claims.items() if claim in ids})
        made.append(Space(name, target, root / "cache"))
    return made


class Local:
    """Stands in for the service: answers the hook's ask requests from the spaces, in process, and keeps each answer."""

    def __init__(self, places: list[Place]):
        self.places = places
        self.answers: list[Answer] = []

    def post(self, *parts: str, body: dict) -> dict:
        found = answer(self.places, body.get("query"), budget=body.get("budget"), min_terms=body.get("min_terms", 1), folder=body.get("folder"))
        self.answers.append(found)
        return {"text": found.text, "found": found.found}


@dataclass
class Step:
    """One hook event or direct ask in a session: what reached the agent, if anything, and the answer behind it."""

    prompt: str | None
    context: str | None
    answer: Answer


def session(places: list[Place], case: dict) -> list[Step]:
    """The session start, then each prompt, as `knowr hook claude-code` would add context for them; or each direct
    ask, as an agent would send it."""
    if "asks" in case:
        found = [(query, answer(places, query, folder=case.get("folder"))) for query in case["asks"]]
        return [Step(query, item.text, item) for query, item in found]
    settings = {name: case.get(name, value) for name, value in DEFAULTS.items()}
    client = Local(places)
    steps = []
    events = [(None, {"hook_event_name": "SessionStart"})]
    events += [(prompt, {"hook_event_name": "UserPromptSubmit", "prompt": prompt}) for prompt in case["prompts"]]
    for prompt, event in events:
        event["cwd"] = case.get("folder")
        printed = hooks.answer("claude-code", json.dumps(event), client, "eval", settings["budget"], settings["min_terms"], settings["start_budget"])
        context = json.loads(printed)["hookSpecificOutput"]["additionalContext"] if printed else None
        steps.append(Step(prompt, context, client.answers[-1]))
    return steps


# Grading and reporting


def grade(case: dict, steps: list[Step]) -> dict:
    """A case's result: whether every expect check holds, what failed, and what the session cost in tokens."""
    expect = case["expect"]
    direct = "asks" in case
    reached = [step for step in steps if step.context is not None]
    problems = []
    found = expect.get("found", [])
    recalled = 0
    for entry in found:
        rank = _rank(entry, reached)
        if rank is None:
            problems.append(f"missing {_name(entry)}")
            continue
        recalled += 1
        if "within" in expect and rank > expect["within"]:
            problems.append(f"{_name(entry)} ranked {rank}, wanted within {expect['within']}")
    shown = [entry for entry in expect.get("absent", []) if _rank(entry, reached) is not None]
    problems += [f"{_name(entry)} showed up" for entry in shown]
    if expect.get("nothing"):
        problems += [f"prompt {number} added notes" for number, step in enumerate(steps[1:], start=1) if step.context is not None]
    return {
        "id": case["id"],
        "category": case["category"],
        "passed": not problems,
        "problems": problems,
        "found": len(found),
        "recalled": recalled,
        "absent_shown": len(shown),
        "start_tokens": None if direct else tokens(steps[0].context) if steps[0].context else 0,
        "prompt_tokens": [] if direct else [tokens(step.context) if step.context else 0 for step in steps[1:]],
        "ask_tokens": [tokens(step.context) for step in steps] if direct else [],
    }


def _rank(entry, steps: list[Step]) -> int | None:
    """The entry's rank in the first answer that showed it, counting from 1, or None if none did."""
    for step in steps:
        for rank, item in enumerate(step.answer.shown, start=1):
            if _matches(entry, item):
                return rank
    return None


def _matches(entry, item: Item) -> bool:
    if isinstance(entry, str):
        return item.claim_id == entry
    if "page" in entry and (item.kind == "source" or item.page != entry["page"]):
        return False
    if "source" in entry and item.raw_path != entry["source"]:
        return False
    return all(text.lower() in item.text.lower() for text in entry.get("text_has", []))


def _name(entry) -> str:
    return entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False)


def summarize(results: list[dict]) -> dict:
    found = sum(result["found"] for result in results)
    prompts = [count for result in results for count in result["prompt_tokens"]]
    asks = [count for result in results for count in result.get("ask_tokens", [])]
    starts = [result["start_tokens"] for result in results if result["start_tokens"] is not None]
    categories: dict[str, list[int]] = {}
    for result in results:
        tally = categories.setdefault(result["category"], [0, 0])
        tally[0] += result["passed"]
        tally[1] += 1
    return {
        "passed": sum(result["passed"] for result in results),
        "cases": len(results),
        "categories": categories,
        "recall": round(sum(result["recalled"] for result in results) / found, 3) if found else None,
        "absent_shown": sum(result["absent_shown"] for result in results),
        "start_tokens": {"mean": _mean(starts), "most": max(starts, default=0)},
        "prompt_tokens": {"mean": _mean(prompts), "most": max(prompts, default=0)},
        "ask_tokens": {"mean": _mean(asks), "most": max(asks, default=0)},
    }


def _mean(values: list[int]) -> float:
    return round(sum(values) / len(values), 1) if values else 0.0


def report(run: dict, earlier: dict | None) -> str:
    """The run's summary and each failing case, then, with an earlier run, what changed since."""
    summary = run["summary"]
    lines = [f"ask eval at {run['commit']}: {summary['passed']} of {summary['cases']} cases passed"]
    lines += [f"  {category}: {passed} of {total}" for category, (passed, total) in summary["categories"].items()]
    recall = "n/a" if summary["recall"] is None else f"{summary['recall']:.0%}"
    lines.append(f"Recall {recall}; absent items shown {summary['absent_shown']}")
    lines.append(_tokens_line(summary))
    failing = [result for result in run["results"] if not result["passed"]]
    if failing:
        lines += ["", "Failing:"] + [f"  {result['id']}: {'; '.join(result['problems'])}" for result in failing]
    if earlier is not None:
        lines += ["", *compare(earlier, run)]
    return "\n".join(lines)


def _tokens_line(summary: dict) -> str:
    start, prompt, ask = summary["start_tokens"], summary["prompt_tokens"], summary["ask_tokens"]
    return f"Tokens at session start: mean {start['mean']}, most {start['most']}; per prompt: mean {prompt['mean']}, most {prompt['most']}; per ask: mean {ask['mean']}, most {ask['most']}"


def compare(earlier: dict, run: dict) -> list[str]:
    """What changed from an earlier run, over the cases both ran: regressions first, then fixes, then the totals."""
    before = {result["id"]: result for result in earlier["results"]}
    now = {result["id"]: result for result in run["results"]}
    common = [case for case in now if case in before]
    regressions = [case for case in common if before[case]["passed"] and not now[case]["passed"]]
    fixes = [case for case in common if not before[case]["passed"] and now[case]["passed"]]
    both = f"{len(common)} {'case' if len(common) == 1 else 'cases'}"
    lines = [f"Against {earlier.get('commit', 'an earlier run')}, over the {both} both ran:"]
    lines += [f"  regression {case}: {'; '.join(now[case]['problems'])}" for case in regressions]
    lines += [f"  fixed {case}" for case in fixes]
    if not (regressions or fixes):
        lines.append("  no case changed")
    if added := [case for case in now if case not in before]:
        lines.append(f"  not in the earlier run: {', '.join(added)}")
    if gone := len(before) - len(common):
        lines.append(f"  {gone} earlier {'case' if gone == 1 else 'cases'} not in this run")
    if not common:
        return lines
    old, new = summarize([before[case] for case in common]), summarize([now[case] for case in common])
    if old["recall"] is not None and new["recall"] is not None:
        lines.append(f"  recall {old['recall']:.0%} -> {new['recall']:.0%}")
    lines.append(
        f"  tokens per prompt: mean {old['prompt_tokens']['mean']} -> {new['prompt_tokens']['mean']}, "
        f"at session start: mean {old['start_tokens']['mean']} -> {new['start_tokens']['mean']}"
    )
    return lines


def read_run(path: Path) -> dict:
    path = path / "results.json" if path.is_dir() else path
    try:
        run = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        raise CaseError(f"can't read the earlier run {path}: {error}") from None
    if not isinstance(run, dict) or not isinstance(run.get("results"), list) or "summary" not in run:
        raise CaseError(f"{path} isn't the results of an ask eval run")
    return run


def commit() -> str:
    """The repo's commit, marked when the working tree has changes."""
    try:
        head = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"], capture_output=True, text=True, check=True).stdout.strip()
        dirty = subprocess.run(["git", "-C", str(ROOT), "status", "--porcelain", "--untracked-files=no"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return head + ("+changes" if dirty.strip() else "")


if __name__ == "__main__":
    sys.exit(main())
