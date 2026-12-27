"""The ask eval runner: it reads and checks cases, runs each session through the hook in process, grades it, and
compares runs."""

import importlib.util
import json
from pathlib import Path

import pytest

from knowr.cli import build_parser

ROOT = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location("ask_eval", ROOT / "eval" / "ask.py")
ask_eval = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ask_eval)

UNBOUND = "Unbound on the router serves DNS for the LAN."


@pytest.fixture
def results(tmp_path, monkeypatch):
    folder = tmp_path / "results"
    monkeypatch.setattr(ask_eval, "RESULTS", folder)
    return folder


def write(folder: Path, case_id: str, **fields) -> None:
    folder.mkdir(exist_ok=True)
    case = {"id": case_id, "category": "test", "fixture": "library", **fields}
    (folder / f"{case_id}.yaml").write_text(json.dumps(case))


def run(capsys, *argv: str) -> tuple[int, str, str]:
    code = ask_eval.main(list(argv))
    out = capsys.readouterr()
    return code, out.out, out.err


def last(results: Path) -> dict:
    [folder] = sorted(results.iterdir())[-1:]
    return json.loads((folder / "results.json").read_text())


def claim_id(text: str) -> str:
    page = (ROOT / "eval" / "fixtures" / "library" / "pages" / "reference" / "home-network.md").read_text()
    [line] = [line for line in page.splitlines() if line.startswith(f"- {text}")]
    return line.rsplit("[^", 1)[1].rstrip("]")


def test_each_expect_check_is_graded(tmp_path, results, capsys):
    cases = tmp_path / "cases"
    unbound = claim_id(UNBOUND)
    write(cases, "t-found", prompts=["Is Unbound still serving DNS for the LAN?"], expect={"found": [unbound], "within": 1})
    write(cases, "t-page", prompts=["Is Unbound still serving DNS for the LAN?"], expect={"found": [{"page": "pages/reference/home-network.md", "text_has": ["unbound"]}]})
    write(cases, "t-missing", prompts=["When does the garbage get picked up?"], expect={"found": [unbound]})
    write(cases, "t-absent", prompts=["Is Unbound still serving DNS for the LAN?"], expect={"absent": [unbound]})
    write(cases, "t-noise", prompts=["fix the typo on line 3", "Is Unbound still serving DNS for the LAN?"], expect={"nothing": True})
    code, out, _ = run(capsys, "--cases", str(cases), "t-")
    assert code == 0
    graded = {result["id"]: result for result in last(results)["results"]}
    assert graded["t-found"]["passed"] and graded["t-page"]["passed"]
    assert graded["t-missing"]["problems"] == [f"missing {unbound}"]
    assert graded["t-absent"]["problems"] == [f"{unbound} showed up"]
    assert graded["t-noise"]["problems"] == ["prompt 2 added notes"]
    assert graded["t-noise"]["prompt_tokens"][0] == 0 < graded["t-noise"]["prompt_tokens"][1]
    assert graded["t-found"]["start_tokens"] > 0
    assert out.startswith("ask eval at ") and "2 of 5 cases passed" in out and f"t-missing: missing {unbound}" in out


def test_a_fixtures_pages_dealt_over_several_spaces_do_as_well_as_in_one(results, capsys, search_model):
    wanted = ("exact", "rules", "scope")
    assert run(capsys, *wanted)[0] == 0
    code, out, _ = run(capsys, "--spaces", "3", "--against", str(sorted(results.iterdir())[-1]), *wanted)
    assert code == 0 and "no case changed" in out and last(results)["spaces"] == 3


def test_direct_asks_are_graded_and_counted_apart_from_prompts(tmp_path, results, capsys):
    cases = tmp_path / "cases"
    unbound = claim_id(UNBOUND)
    write(cases, "t-ask", asks=["Unbound DNS"], expect={"found": [unbound], "within": 1})
    assert run(capsys, "--cases", str(cases), "t-ask")[0] == 0
    [graded] = last(results)["results"]
    assert graded["passed"] and graded["start_tokens"] is None and graded["prompt_tokens"] == [] and graded["ask_tokens"][0] > 0


def test_a_later_run_lists_regressions_first_over_the_cases_both_ran(tmp_path, results, capsys):
    cases = tmp_path / "cases"
    unbound = claim_id(UNBOUND)
    write(cases, "t-a", prompts=["Is Unbound still serving DNS for the LAN?"], expect={"found": [unbound]})
    write(cases, "t-b", prompts=["When does the garbage get picked up?"], expect={"nothing": True})
    run(capsys, "--cases", str(cases), "t-")
    earlier = sorted(results.iterdir())[-1]
    write(cases, "t-a", prompts=["Is Unbound still serving DNS for the LAN?"], expect={"absent": [unbound]})
    write(cases, "t-c", prompts=["fix the typo"], expect={"nothing": True})
    code, out, _ = run(capsys, "--cases", str(cases), "--against", str(earlier), "t-a", "t-c")
    assert code == 0
    comparison = out[out.index("Against ") :].splitlines()
    assert comparison[0] == f"Against {json.loads((earlier / 'results.json').read_text())['commit']}, over the 1 case both ran:"
    assert comparison[1:4] == [
        f"  regression t-a: {unbound} showed up",
        "  not in the earlier run: t-c",
        "  1 earlier case not in this run",
    ]


def test_a_case_with_no_fixture_runs_against_a_copy_of_the_space(tmp_path, results, capsys):
    from run import make_space

    space = make_space("library", tmp_path / "store").root
    cases = tmp_path / "cases"
    cases.mkdir()
    (cases / "t-real.yaml").write_text(json.dumps({"id": "t-real", "category": "test", "prompts": ["Is Unbound still serving DNS for the LAN?"], "expect": {"found": [claim_id(UNBOUND)]}}))
    code, _, err = run(capsys, "--cases", str(cases), "t-real")
    assert code == 2 and err == "ask eval: t-real has no fixture and there's no --space\n"
    code, _, _ = run(capsys, "--cases", str(cases), "--space", str(space), "t-real")
    assert code == 0 and last(results)["results"][0]["passed"] and last(results)["space"] == str(space)


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"prompts": [], "expect": {"found": ["k0000000"]}, "extra": 1}, "unknown fields extra"),
        ({"prompts": "hello", "expect": {"nothing": True}}, "prompts must be a list of text"),
        ({"asks": "hello", "expect": {"nothing": True}}, "asks must be a list of text"),
        ({"prompts": [], "asks": ["hello"], "expect": {"nothing": True}}, "a case has prompts or asks"),
        ({"prompts": [], "expect": {}}, "expect must have one or more of absent, found, nothing, within"),
        ({"prompts": [], "expect": {"found": [{"page": "pages/reference/a.md", "source": "raw/a.md"}]}}, "found lists claim IDs"),
        ({"prompts": [], "expect": {"within": 0}}, "within must be a whole number above 0"),
        ({"prompts": [], "budget": True, "expect": {"nothing": True}}, "budget must be a whole number above 0"),
        ({"prompts": [], "fixture": "nowhere", "expect": {"nothing": True}}, "t-bad: there's no fixture named 'nowhere'"),
    ],
)
def test_a_broken_case_stops_the_run_with_a_message(tmp_path, results, capsys, fields, message):
    cases = tmp_path / "cases"
    write(cases, "t-bad", **fields)
    code, _, err = run(capsys, "--cases", str(cases), "t-bad")
    assert code == 2 and message in err and not results.exists()


def test_cases_need_unique_ids_and_a_selection_must_match(tmp_path, results, capsys):
    cases = tmp_path / "cases"
    write(cases, "words-01", prompts=[], expect={"nothing": True})
    assert run(capsys, "--cases", str(cases))[2].endswith("another case already has the ID words-01\n")
    assert run(capsys, "nothing-like-this")[2] == "ask eval: no case matches nothing-like-this\n"


def test_the_defaults_are_the_hooks():
    hook = build_parser()._subparsers._group_actions[0].choices["hook"]
    defaults = {action.dest: action.default for action in hook._actions}
    assert ask_eval.DEFAULTS == {name: defaults[name] for name in ("budget", "start_budget", "min_terms")}


def test_the_public_cases_are_valid():
    assert ask_eval.select([ask_eval.CASES], [])
