"""The intake half of the eval cases: rejected cases fail with the right rule and line, and every other input is stored."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from knowr.intake import InputRejected, tell

CASES = sorted((Path(__file__).resolve().parent.parent / "eval" / "cases").glob("*.yaml"))


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def inputs(case: dict) -> list[str]:
    if "input" in case:
        return [case["input"]]
    return [item["text"] for item in case["inputs"]]


def received(case: dict) -> datetime:
    return datetime.fromisoformat(case["received"]).replace(hour=12, tzinfo=timezone.utc)


@pytest.mark.parametrize("path", [p for p in CASES if load(p)["expect"]["outcome"] == "rejected"], ids=lambda p: p.stem)
def test_rejected_cases_name_the_rule_and_line(path, fixture_space, fill_fakes):
    case = load(path)
    space = fixture_space(case["fixture"])
    (text,) = inputs(case)
    with pytest.raises(InputRejected) as caught:
        tell(space, fill_fakes(text), channel=case.get("channel", "mcp"), now=received(case))
    expected = case["expect"]["rejected"]
    assert [(problem.rule, problem.line) for problem in caught.value.problems] == [(expected["rule"], expected["line"])]
    assert space.repo.run("for-each-ref", "--format=%(refname)", "refs/heads/").split() == ["refs/heads/main"]


@pytest.mark.parametrize("path", [p for p in CASES if load(p)["expect"]["outcome"] != "rejected"], ids=lambda p: p.stem)
def test_every_other_case_passes_intake(path, fixture_space, fill_fakes):
    case = load(path)
    space = fixture_space(case["fixture"])
    for text in inputs(case):
        receipt = tell(space, fill_fakes(text), channel=case.get("channel", "mcp"), now=received(case))
        assert receipt["status"] in ("pending", "merged")
