"""The everyday runner: makes the files a person and their agents keep, changes them day by day, and checks what knowr
says after each day, with the real vacuum, service, and upkeep, and a model that distills.

Run it through scripts/everyday, which runs it in the development image:
  scripts/everyday --model NAME [--models FILE] [--times N] [CASE ...]

Cases and grading follow spec/14-eval.md. Results go in eval/results/, which git ignores.
"""

import argparse
import io
import json
import os
import re
import shutil
import sys
import tempfile
import time
import traceback
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import yaml

from knowr import answers, changes, files, intake, models, review, settings, settle, vacuum
from knowr.client import Client
from knowr.instance import Instance
from knowr.secrets import Rules
from knowr.service import LOCAL, Service
from knowr.tokens import TokenStore

ROOT = Path(__file__).resolve().parent.parent
CASES = ROOT / "eval" / "everyday"
RESULTS = ROOT / "eval" / "results"
FOLDERS = {"claude-code": ".claude", "codex": ".codex", "agy": ".gemini"}
NIGHT = timedelta(days=2)
"""How much later the next day's upkeep runs, so anything that settles with time has."""
ROUNDS = 12


class Direct(Client):
    """knowr's API for the vacuum and the distiller, answered by a service in this process."""

    def __init__(self, service: Service):
        self.service = service

    def get(self, *parts: str, query=None):
        if parts[0] == "prompts":
            return {"text": files.prompt(parts[1])}
        if parts[0] == "schema":
            return files.schema(parts[1])
        assert parts[2] == "origins"
        return {"origins": list(self.service.origins(self.space(parts[1]), parts[3]).values())}

    def post(self, *parts: str, body=None):
        space = self.space(parts[1])
        if parts[2] == "batch":
            items = [intake.Item(entry["source"], entry["media_type"], None, entry["origin"]) for entry in body["sources"]]
            result = self.service.batch(space, items, body["client"], None)
        elif "worksheet" in body:
            result = self.service.submit(space, {key: value for key, value in body.items() if key != "agent"}, body.get("agent"))
        else:
            return self.service.worksheet(space, body.get("change"))
        self.service.refresh(space)
        return result

    def space(self, name: str):
        return self.service.space(name, LOCAL)


class Person:
    """A person's home folder and knowr, with one case's days."""

    def __init__(self, case: dict, root: Path, model: tuple[str, dict]):
        self.case, self.root, self.model = case, root, model
        self.home = root / "home"
        self.home.mkdir(parents=True)
        self.instance = Instance(root / "data", root / "cache")
        self.instance.init()
        self.service = Service(self.instance, TokenStore(self.instance.root / "tokens.yaml"))
        self.service.chosen = lambda: model[0]
        self.client = Direct(self.service)
        self.space = self.instance.space("me")
        config = self.space.root / ".knowr" / "config.yaml"
        before = config.read_text()
        config.write_text(before.replace("  enabled: true\n  # How often, and", "  enabled: false\n  # How often, and"))
        assert config.read_text() != before
        self.space.repo.commit_all("test: no defrag")
        self.calls = 0
        self.log: list[str] = []

    def close(self) -> None:
        self.service.close()

    def path(self, name: str) -> Path:
        return self.home / name.removeprefix("~/")

    def live(self, day: dict) -> None:
        """Changes the files as the day says, then has knowr collect, distill, and look after itself until it's idle."""
        when = datetime.fromisoformat(str(day["at"])).replace(hour=12).timestamp() if "at" in day else None
        for source, target in (day.get("move") or {}).items():
            self.path(target).parent.mkdir(parents=True, exist_ok=True)
            shutil.move(self.path(source), self.path(target))
        for name in day.get("delete") or []:
            path = self.path(name)
            shutil.rmtree(path) if path.is_dir() else path.unlink()
        touched = list((day.get("write") or {}).items())
        for name, swaps in (day.get("edit") or {}).items():
            text = self.path(name).read_text()
            for old, new in swaps:
                assert text.count(old) == 1, f"{name} has {old!r} {text.count(old)} times"
                text = text.replace(old, new)
            touched.append((name, text))
        for name, text in touched:
            path = self.path(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            if when:
                os.utime(path, (when, when))
        for channel, entries in (("mcp", day.get("agent_tells")), ("ui", day.get("person_adds"))):
            for text in entries or []:
                intake.tell(self.space, text, channel=channel)
        if not day.get("again_before_distilling"):
            self.collect()
            self.keep_up()
        else:
            self.collect()

    def collect(self) -> None:
        out = io.StringIO()
        if folders := self.folders():
            vacuum.run(self.client, "me", folders, out)
        self.service.refresh(self.space)
        self.log.append(out.getvalue())

    def folders(self) -> list[vacuum.Folder]:
        """What knowr-vacuum would mount: each agent's folder there is, and the projects the case lists, copied where the
        vacuum looks for them."""
        found = [vacuum.preset_folder(preset, self.home / name, f"~/{name}") for preset, name in FOLDERS.items() if (self.home / name).is_dir()]
        mounts = self.root / "mounts" / "projects"
        shutil.rmtree(mounts, ignore_errors=True)
        listing = {key: self.case[key] for key in ("projects", "find", "owners") if key in self.case}
        if listing:
            document = {"version": 0, "folders": [{"name": "projects", "preset": "projects", **listing}]}
            for number, place in enumerate([*listing.get("projects", []), *listing.get("find", [])]):
                if self.path(place).is_dir():
                    shutil.copytree(self.path(place), mounts / str(number), symlinks=True)
            mounts.mkdir(parents=True, exist_ok=True)
            found += vacuum.parse_folders(yaml.safe_dump(document), self.root / "mounts").folders
        return found

    def keep_up(self) -> None:
        """Distills what's queued and runs upkeep, now and as if days had passed, until there's nothing left to do."""
        later = timedelta()
        for _ in range(ROUNDS):
            self.distill()
            before = self.space.repo.resolve(changes.MAIN)
            self.service.upkeep()
            self.service.refresh(self.space)
            if self.queued() or self.space.repo.resolve(changes.MAIN) != before:
                continue
            if later:
                return
            later = NIGHT
            settle.upkeep(self.space, self.service.index(self.space), datetime.now().astimezone() + later)
            self.service.refresh(self.space)
        raise RuntimeError(f"knowr was still busy after {ROUNDS} rounds")

    def queued(self) -> list[str]:
        return [item.id for item in changes.open_changes(self.space.repo) if item.status == "queued"]

    def distill(self) -> None:
        name, entry = self.model
        while queued := self.queued():
            outcome = answers.distill(self.client, "me", name, entry, queued[0], files.prompt("distill"), files.schema("operations"))
            self.calls += len(outcome.replies)
            for reply in outcome.replies:
                self.log.append(reply["text"])
            self.log.append(f"{outcome.change}: {outcome.status}, {outcome.tries} tries, {outcome.seconds:.0f}s: {outcome.detail}")
            self.service.refresh(self.space)
            if outcome.status == "queued":
                raise RuntimeError(f"change {outcome.change} can't be distilled: {outcome.detail}")

    # Checking

    def claims(self) -> list[tuple[str, str, str]]:
        with self.service.index(self.space).reading() as snapshot:
            return snapshot.con.execute("SELECT claim_id, page, text FROM current_claim WHERE valid_until IS NULL OR valid_until >= current_date::VARCHAR ORDER BY page").fetchall()

    def check(self, expect: dict) -> list[str]:
        failures = _check("knowr", expect, [f"{page}: {text}" for _, page, text in self.claims()])
        for folder, wanted in (expect.get("sessions") or {}).items():
            place = str(Path("/home/rowan") / folder.removeprefix("~/"))
            text = self.service.ask(self.space, None, None, False, None, folder=place).text
            failures += _check(f"a session in {folder}", wanted, [line for line in text.split("\n") if "keywords:" not in line])
        with self.service.index(self.space).reading() as snapshot:
            disputes = [row[0] for row in snapshot.con.execute("SELECT claim_id FROM current_claim WHERE len(disputes) > 0").fetchall()]
        waiting = [item["approvals"] for item in review.summary(self.space.repo) if item["status"] == "waiting"]
        failures += [f"still disputed: {claim_id}" for claim_id in disputes]
        failures += [f"waits for a person: {reason}" for reason in waiting]
        return failures


def _check(what: str, expect: dict, lines: list[str]) -> list[str]:
    """What's missing from some lines, what shouldn't be there, and what's there too often."""

    def having(pattern: str) -> list[str]:
        return [line for line in lines if re.search(pattern, line, re.I)]

    failures = [f"{what} doesn't say {pattern!r}" for pattern in expect.get("says") or [] if not having(pattern)]
    failures += [f"{what} still says {pattern!r}: {having(pattern)[0]}" for pattern in expect.get("never") or [] if having(pattern)]
    failures += [f"{what} says {pattern!r} {len(having(pattern))} times" for pattern in expect.get("once") or [] if len(having(pattern)) != 1]
    return failures


def run_case(case: dict, model: tuple[str, dict], root: Path) -> dict:
    started = time.monotonic()
    failures: list[str] = []
    person = Person(case, root, model)
    try:
        for number, day in enumerate(case["days"], start=1):
            try:
                person.live(day)
                failures += [f"day {number}: {failure}" for failure in person.check(day.get("expect") or {})] if not day.get("again_before_distilling") else []
            except Exception as error:
                failures.append(f"day {number}: {type(error).__name__}: {error}")
                person.log.append(traceback.format_exc())
                break
            person.log.append(f"== after day {number}\n" + "\n".join(f"{claim_id} {page}: {text}" for claim_id, page, text in person.claims()))
        history = person.space.repo.run("log", "--reverse", "--format=== %h %s%n%b", changes.MAIN)
    finally:
        person.close()
    return {"id": case["id"], "passed": not failures, "failures": failures, "calls": person.calls, "seconds": round(time.monotonic() - started), "log": person.log, "history": history}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="scripts/everyday", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True, help="a model named in the models file")
    parser.add_argument("--models", default=str(ROOT / "tmp" / "models.yaml"), help="the models file (default: tmp/models.yaml)")
    parser.add_argument("--times", type=int, default=1, help="how many times to run each case (default: 1)")
    parser.add_argument("--jobs", type=int, default=1, help="how many cases to run at once (default: 1)")
    parser.add_argument("--label", help="a name for the results (default: the model)")
    parser.add_argument("cases", nargs="*", help="case IDs or prefixes (default: all)")
    args = parser.parse_args(argv)
    found = [yaml.safe_load(path.read_text()) for path in sorted(CASES.glob("*.yaml"))]
    cases = [case for case in found if not args.cases or any(case["id"].startswith(item) for item in args.cases)]
    entries = models.load_file(Path(args.models))
    if args.model not in entries:
        print(f"everyday: {args.models} has no model named {args.model!r}", file=sys.stderr)
        return 2
    label = re.sub(r"[^A-Za-z0-9._-]+", "-", args.label or args.model)
    folder = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}-everyday-{label}"
    folder.mkdir(parents=True)
    results = []
    with tempfile.TemporaryDirectory() as shared, ThreadPoolExecutor(args.jobs) as pool:
        Rules([], cache_dir=Path(shared) / "kingfisher")

        def one(attempt: int, case: dict) -> tuple[int, dict]:
            with tempfile.TemporaryDirectory() as scratch:
                shutil.copytree(shared, Path(scratch) / "cache")
                return attempt, run_case(case, (args.model, entries[args.model]), Path(scratch))

        for attempt, result in pool.map(lambda job: one(*job), [(attempt, case) for attempt in range(1, args.times + 1) for case in cases]):
            results.append(result)
            (folder / f"{result['id']}-{attempt}.txt").write_text("\n".join([*result.pop("log"), "", "HISTORY", result.pop("history")]))
            (folder / "results.json").write_text(json.dumps(results, indent=1))
            print(f"{result['id']}: {'pass' if result['passed'] else 'FAIL'}, {result['calls']} calls, {result['seconds']}s", flush=True)
            for failure in result["failures"]:
                print(f"  {failure}", flush=True)
    print(f"{sum(result['passed'] for result in results)}/{len(results)} passed. Results: {folder.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
