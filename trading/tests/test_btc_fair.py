"""Bitcoin markets' fair value (trading/btc_fair.py)."""

import math
from datetime import datetime

import pytest

from trading import btc_fair


def test_fair_value_is_the_chance_of_settling_above_the_strike():
    sigma = 0.0001  # ~0.6% an hour
    assert btc_fair.fair(90_000, 90_000, 900, sigma) == pytest.approx(0.5, abs=0.01)  # at the strike: a coin flip
    above, below = btc_fair.fair(90_300, 90_000, 900, sigma), btc_fair.fair(89_700, 90_000, 900, sigma)
    assert above > 0.85 and below < 0.15 and above + below == pytest.approx(1, abs=0.01)
    assert btc_fair.fair(90_300, 90_000, 3600, sigma) < above  # more time left: less sure
    assert btc_fair.fair(90_001, 90_000, 0, sigma) == 1.0 and btc_fair.fair(89_999, 90_000, 0, sigma) == 0.0


def test_the_settling_average_leaves_less_to_come_in_the_last_minute():
    s = 0.0002
    assert btc_fair.variance_left(s, 600, 0) == pytest.approx(s * s * 600)
    assert btc_fair.variance_left(s, 600) == pytest.approx(s * s * (540 + 20))  # the last minute counts a third
    assert btc_fair.variance_left(s, 30) == pytest.approx(s * s * 30 ** 3 / (3 * 60 ** 2))
    assert btc_fair.variance_left(s, 60) == pytest.approx(s * s * 20)  # the two agree at the minute


def test_volatility_comes_from_one_second_steps_of_recent_prices():
    prices, p = [], 90_000.0
    for i in range(600):
        p *= math.exp(0.0002 if i % 2 else -0.0002)
        prices.append((1_000 + i + 0.5, p))
        prices.append((1_000 + i + 0.7, p))  # two prices a second: the last counts
    assert btc_fair.volatility(prices) == pytest.approx(0.0002, rel=0.01)
    assert btc_fair.volatility(prices[:6]) is None


def test_kalshi_tickers_give_the_close_and_strike():
    close, strike = btc_fair.contract("KXBTCD-26DEC1420-T41799.99")
    assert close == datetime(2026, 12, 14, 20, 0, tzinfo=btc_fair.EASTERN) and strike == 41799.99
    close, strike = btc_fair.contract("KXBTC15M-26DEC141830-30")
    assert close == datetime(2026, 12, 14, 18, 30, tzinfo=btc_fair.EASTERN) and strike is None
    assert btc_fair.window_start(close) == datetime(2026, 12, 14, 18, 15, tzinfo=btc_fair.EASTERN)
    assert btc_fair.contract("KXBTCD-26DEC1420-B41750") is None and btc_fair.contract("KXNFLGAME-26DEC14PITJAC-PIT") is None
    assert btc_fair.mid({"bids": [[0.40, 5]], "asks": [[0.44, 3]]}) == pytest.approx(0.42) and btc_fair.mid({"bids": [], "asks": []}) is None
