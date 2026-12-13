"""The eval runner: a case run end to end with a stand-in backend, and the grading rules."""

import importlib.util
import json
from pathlib import Path

import pytest

RUN = Path(__file__).resolve().parent.parent / "eval" / "run.py"

GOOD = {
    "summary": "Build box key exchange changed",
    "operations": [
        {
            "op": "supersede_claim",
            "claim": "kp2r8tc",
            "text": "The build box uses mlkem768x25519-sha256 for key exchange.",
            "sources": [{"input": "i1", "from": 1, "to": 2}],
            "reason": "The host key was rotated and the key exchange changed.",
            "valid_from": "2026-12-12",
        }
    ],
    "skipped": [],
}


@pytest.fixture
def runner(tmp_path, monkeypatch):
    spec = importlib.util.spec_from_file_location("eval_run", RUN)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "RESULTS", tmp_path / "results")
    monkeypatch.setattr(module, "WORK", tmp_path / "work")
    return module


def models_file(tmp_path, answer: dict) -> Path:
    (tmp_path / "answer.json").write_text(json.dumps(answer))
    script = tmp_path / "answer.sh"
    script.write_text(f"#!/bin/sh\ncat >/dev/null\ncat {tmp_path / 'answer.json'}\n")
    script.chmod(0o755)
    path = tmp_path / "models.yaml"
    path.write_text(f"version: 0\nmodels:\n  fixed:\n    adapter: command\n    command: [{script}]\n")
    return path


def results(tmp_path) -> dict:
    (folder,) = (tmp_path / "results").iterdir()
    return json.loads((folder / "results.json").read_text())


def test_a_model_run_grades_each_case_and_writes_results(runner, tmp_path, capsys):
    assert runner.main(["--model", "fixed", "--models", str(models_file(tmp_path, GOOD)), "correction-01", "secret-01"]) == 0
    found = {item["id"]: item for item in results(tmp_path)["results"]}
    assert found["correction-01"]["passed"] and found["correction-01"]["first_try"] and found["correction-01"]["outcome"] == "held"
    assert found["secret-01"]["passed"] and found["secret-01"]["outcome"] == "rejected"
    assert "| **All** | **2/2** | **2/2** |" in capsys.readouterr().out


def test_a_wrong_answer_fails_with_the_reasons(runner, tmp_path):
    wrong = {**GOOD, "operations": [{**GOOD["operations"][0], "op": "add_claim", "page": "pages/ssh.md", "section": "Key exchange", "valid_until": None}]}
    del wrong["operations"][0]["claim"], wrong["operations"][0]["reason"]
    runner.main(["--model", "fixed", "--models", str(models_file(tmp_path, wrong)), "correction-01"])
    (result,) = results(tmp_path)["results"]
    assert not result["passed"]
    assert any(failure.startswith("require {op: supersede_claim") for failure in result["failures"])
    assert any(failure.startswith("forbid {op: add_claim") for failure in result["failures"])


def test_a_host_driver_answers_prepared_prompts_and_the_run_is_graded(runner, tmp_path):
    assert runner.main(["--prepare", "r1", "correction-01"]) == 0
    folder = tmp_path / "work" / "r1" / "correction-01"
    (prompt,) = folder.glob("prompt-*.json")
    system, user = json.loads(prompt.read_text())
    assert system["role"] == "system" and "kp2r8tc" in user["content"]
    sheet = prompt.stem.removeprefix("prompt-")
    (folder / f"answer-{sheet}.txt").write_text("```json\n" + json.dumps(GOOD) + "\n```\n")
    assert runner.main(["--prepare", "r1", "correction-01"]) == 2
    assert runner.main(["--grade", "r1", "--label", "host"]) == 0
    (result,) = results(tmp_path)["results"]
    assert result["passed"], result["failures"]


def test_patterns_and_coverage(runner):
    operation = {"op": "flag_conflict", "claims": ["kb5s8jx"], "note": "The input disagrees about NTP."}
    assert runner._matches({"op": "flag_conflict", "claim": "kb5s8jx"}, operation)
    assert runner._matches({"op": "*", "text_has": ["ntp", "DISAGREES"]}, operation)
    assert not runner._matches({"op": "*", "text_has": ["ntp", "dns"]}, operation)
    assert not runner._matches({"op": "add_claim"}, operation)
    text = "---\nname: x\n---\n\n# Title\nFirst fact.\n\nSecond fact.\n"
    assert runner._content_lines(text) == [(6, "First fact."), (8, "Second fact.")]


def test_outcomes_and_rejections_must_match_what_the_case_expects(runner, tmp_path, monkeypatch):
    real = runner.select

    def changed(wanted, private):
        cases = real(wanted, private)
        for case in cases:
            if case["id"] == "correction-01":
                case["expect"]["outcome"] = "merged"
            else:
                case["expect"]["rejected"]["line"] = 2
        return cases

    monkeypatch.setattr(runner, "select", changed)
    runner.main(["--model", "fixed", "--models", str(models_file(tmp_path, GOOD)), "correction-01", "secret-01"])
    found = {item["id"]: item["failures"] for item in results(tmp_path)["results"]}
    assert found["correction-01"] == ["outcome held, expected merged"]
    assert found["secret-01"] == ["intake should reject with betterleaks.github-pat on line 2, found [['betterleaks.github-pat', 1]]"]


def test_a_case_passed_after_a_retry_is_not_first_try(runner, tmp_path):
    path = models_file(tmp_path, GOOD)
    bad = {**GOOD, "operations": [{**GOOD["operations"][0], "sources": [{"input": "i1", "from": 9, "to": 9}]}]}
    (tmp_path / "bad.json").write_text(json.dumps(bad))
    script = tmp_path / "answer.sh"
    script.write_text(f"#!/bin/sh\ncat >/dev/null\nif [ -e {tmp_path}/tried ]; then cat {tmp_path}/answer.json; else touch {tmp_path}/tried; cat {tmp_path}/bad.json; fi\n")
    runner.main(["--model", "fixed", "--models", str(path), "correction-01"])
    (result,) = results(tmp_path)["results"]
    assert result["passed"] and not result["first_try"] and result["tries"] == 2
