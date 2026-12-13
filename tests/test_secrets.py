"""The secret scanner: what counts as a finding, and what can't hide one."""

import pytest

from knowr import secrets
from knowr.secrets import SecretFinding


@pytest.fixture
def scanner(tmp_path):
    return secrets.scanner(tmp_path / "cache")


@pytest.mark.parametrize("comment", ["# kingfisher:ignore", "// kingfisher:ignore", "<!-- kingfisher:ignore -->", "kingfisher:ignore"])
def test_inline_ignore_comments_dont_hide_a_secret(scanner, fake, comment):
    text = f'token = "{fake("betterleaks.github-pat")}"  {comment}\n'
    assert scanner.scan(text) == [SecretFinding(1, "betterleaks.github-pat")]


def test_helper_rules_are_never_reported(scanner):
    invisible = {rule["id"] for rule in scanner.rules.metadata() if not rule["visible"]}
    checked = 0
    for rule_id in sorted(invisible):
        for example in scanner.rules.detail(rule_id).get("examples") or []:
            assert not {finding.rule for finding in scanner.scan(example + "\n")} & invisible
            checked += 1
    assert checked >= 10


def test_findings_are_sorted_and_counted_once(scanner, fake):
    first, second = fake("knowr.token"), fake("betterleaks.github-pat")
    text = f"a\n{second} {second}\nc {first}\n"
    assert scanner.scan(text) == [SecretFinding(2, "betterleaks.github-pat"), SecretFinding(3, "knowr.token")]
