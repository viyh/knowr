"""What agents get from knowr is counted by day and space, and nothing about what they asked is kept."""

import json
from datetime import date, timedelta

import pytest

from knowr.counts import KEEP_DAYS, NAMES, Counts


@pytest.fixture
def day():
    return [date(2026, 3, 10)]


@pytest.fixture
def counts(tmp_path, day):
    return Counts(tmp_path / "counts.json", lambda: day[0])


def totals(**given: int) -> dict[str, int]:
    return dict.fromkeys(NAMES, 0) | given


def test_a_week_adds_up_each_space(counts, day):
    counts.hook("me", "session", True, ["k111111", "k222222"])
    counts.hook("me", "session", False, [])
    counts.hook("me", "prompt", True, ["k111111", "k111111"])
    counts.search("me", False, [])
    counts.search("boats", True, ["k333333"])
    day[0] += timedelta(days=6)
    counts.hook("me", "prompt", False, [])
    me = totals(sessions=2, with_rules=1, prompts=2, with_notes=1, searches=1, nothing_close=1)
    assert counts.last(7) == {"me": me, "boats": totals(searches=1)}
    assert counts.last(1) == {"me": totals(prompts=1)}


def test_counts_are_kept_in_a_file_for_a_while(counts, day):
    counts.save()
    assert not counts.path.exists(), "nothing was counted"
    counts.hook("me", "prompt", True, ["k111111", "k111111"])
    counts.save()
    assert counts.path.stat().st_mode & 0o777 == 0o600
    assert json.loads(counts.path.read_text())["days"]["2026-03-10"]["me"] == {"claims": {"k111111": 1}, "prompts": 1, "with_notes": 1}
    again = Counts(counts.path, lambda: day[0])
    again.hook("me", "prompt", True, ["k111111"])
    assert again.last(7) == {"me": totals(prompts=2, with_notes=2)}
    day[0] += timedelta(days=KEEP_DAYS)
    again.hook("me", "session", False, [])
    again.save()
    assert list(json.loads(counts.path.read_text())["days"]) == ["2026-06-08"]


@pytest.mark.parametrize("text", ["", "[]", "{", '{"days": {"soon": {}}}', '{"days": {"2026-03-10": {"me": 4}}}'])
def test_a_file_that_cant_be_read_starts_over(counts, day, text):
    counts.path.write_text(text)
    again = Counts(counts.path, lambda: day[0])
    assert again.last(7) == {}
    again.search("me", True, [])
    again.save()
    assert Counts(counts.path, lambda: day[0]).last(7) == {"me": totals(searches=1)}
