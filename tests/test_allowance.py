"""How much a client can add in an hour."""

import pytest

from knowr.allowance import MOST, Allowance, TooMuch


def test_a_client_gets_its_share_at_once_and_again_over_each_hour():
    now = [0.0]
    allowance = Allowance(lambda: now[0])
    allowance.take("c_1", MOST)
    allowance.take("c_2", MOST)
    with pytest.raises(TooMuch, match="try again in 15 minutes") as refused:
        allowance.take("c_1", MOST // 4)
    assert refused.value.seconds == 900
    now[0] += 901
    allowance.take("c_1", MOST // 4)
    with pytest.raises(TooMuch, match="in 1 minute$"):
        allowance.take("c_1", 100_000)
    now[0] += 7200
    allowance.take("c_1", MOST)


def test_a_client_that_adds_too_much_can_still_ask_and_others_can_add(served):
    first, second = served.client("first", agent="codex"), served.client("second")
    large = {"source": "x" * 7_900_000}
    tell = lambda token, body: served.http("POST", "/v0/s/_/tell", body, token=token)
    assert [tell(first, large).status for _ in range(2)] == [422, 422]
    refused = tell(first, large)
    assert refused.status == 429 and refused.body["reason"] == "too-much" and 0 < int(refused.headers["retry-after"]) <= 3600
    assert served.http("POST", "/v0/s/_/distill", large, token=first).status == 429, "what a model answers counts too"
    assert tell(first, {"source": "The kiln fires at cone 6."}).status == 200, "what still fits is taken"
    assert served.http("POST", "/v0/s/_/ask", {"query": "kiln"}, token=first).status == 200
    assert tell(second, {"source": "The glaze has copper in it."}).status == 200
    assert served.local("POST", "/v0/s/me/tell", {"source": "The clay has grog in it."}).status == 200
