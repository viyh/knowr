"""The intake half of the eval cases: rejected cases fail with the right rule and line, and every other source is stored."""

from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

from knowr.intake import SourceRejected, tell

CASES = sorted((Path(__file__).resolve().parent.parent / "eval" / "cases").glob("*.yaml"))


def load(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def sources(case: dict) -> list[tuple[str, dict | None]]:
    """Each source's text and its origin, as the eval sends them."""
    if "source" in case:
        return [(case["source"], None)]
    return [(item["text"], {**item["origin"], "previous": None}) for item in case["sources"]]


def received(case: dict) -> datetime:
    return datetime.fromisoformat(case["received"]).replace(hour=12, tzinfo=timezone.utc)


@pytest.mark.parametrize("path", [p for p in CASES if load(p)["expect"]["outcome"] == "rejected"], ids=lambda p: p.stem)
def test_rejected_cases_name_the_rule_and_line(path, fixture_space, fill_fakes):
    case = load(path)
    space = fixture_space(case["fixture"])
    ((text, origin),) = sources(case)
    with pytest.raises(SourceRejected) as caught:
        tell(space, fill_fakes(text), channel=case.get("channel", "mcp"), now=received(case), origin=origin)
    expected = case["expect"]["rejected"]
    assert [(problem.rule, problem.line) for problem in caught.value.problems] == [(expected["rule"], expected["line"])]
    assert space.repo.run("for-each-ref", "--format=%(refname)", "refs/heads/").split() == ["refs/heads/main"]


@pytest.mark.parametrize("path", [p for p in CASES if load(p)["expect"]["outcome"] != "rejected"], ids=lambda p: p.stem)
def test_every_other_case_passes_intake(path, fixture_space, fill_fakes):
    case = load(path)
    space = fixture_space(case["fixture"])
    for text, origin in sources(case):
        receipt = tell(space, fill_fakes(text), channel=case.get("channel", "mcp"), now=received(case), origin=origin)
        assert receipt["status"] in ("unprocessed", "applied")
