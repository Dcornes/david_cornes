"""Backtests of resting orders on recorded books and trades (trading/backtest.py), on made-up recordings."""

from dataclasses import replace

import pytest

from trading import auto_trader, backtest
from trading.backtest import Delays, Market, Print, Unit

T0 = 1_800_000_000.0


def book(bid: float, ask: float, size: float = 100.0) -> dict:
    return {"bids": [[bid, size]], "asks": [[ask, size]]}


def unit(ticks: list[tuple], final: float | None = None) -> Unit:
    market = Market("KX-MIA", "Miami win", "football", "football.college", "Miami", None, final)
    return Unit("1", "Miami game", "football", "football.college", "football", T0, {"KX-MIA": market},
                [(T0 + at, "KX-MIA", k, p) for at, k, p in ticks])


def trade(at: float, price: float, quantity: float, taker: str) -> tuple:
    return (at, None, Print(price, quantity, taker))


OPTIONS = replace(auto_trader.Options(), order_type="rest", rest_edge_cents=1, worst_hedge_cents=2, unhedged_cap=10,
                  min_rest_ms=1000, fast_move_cents=None)
K = book(0.60, 0.61)  # Kalshi: 60 bid, 61 ask
P = book(0.50, 0.70)  # Polymarket: wide, so our orders go where they clear the edge: buy 57 (60 − 1.68 fee − 1), sell 64
FEE_60 = 0.0168  # Kalshi's taker fee at 60¢ (7% of 0.6 × 0.4, rounded up)


def test_a_trade_through_a_resting_buy_fills_it_and_its_hedge_locks_in_the_spread() -> None:
    u = unit([(0, K, P), trade(1, 0.50, 2, "sell"), trade(2, 0.50, 5, "sell"), (3, K, P)])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.2), want_trades=True)
    assert r.fills == 2 and r.contracts == 3  # 2, then the 1 left
    assert r.unhedged == 0
    assert r.net == pytest.approx(3 * (0.60 - 0.57) - 3 * FEE_60)
    assert [f.features["price_cents"] for f in r.trades] == [57, 57]


def test_a_trade_before_the_order_reaches_polymarket_doesnt_fill_it() -> None:
    u = unit([(0, K, P), trade(0.05, 0.50, 5, "sell"), (1, K, P)])
    assert backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.2)).fills == 0
    assert backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.0, 0.0, 0.0)).fills == 1


def test_a_buyers_trade_doesnt_fill_a_resting_buy() -> None:
    u = unit([(0, K, P), trade(1, 0.70, 5, "buy")])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0, 0, 0))
    assert r.fills == 1 and r.trades == []  # the sell at 64 filled instead
    assert r.net == pytest.approx(3 * (0.64 - 0.61) - 3 * 0.0167)  # sold at 64, bought on Kalshi at 61


def test_an_order_being_cancelled_can_still_fill() -> None:
    moved = book(0.55, 0.56)
    gone = book(0.40, 0.41)  # Kalshi drops: the buy at 57 no longer clears, and is cancelled
    u = unit([(0, K, P), (1, gone, P), trade(1.05, 0.50, 3, "sell"), (2, moved, P)], final=0.0)
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.0, 0.1, 0.0))
    assert r.fills == 1  # the cancel hadn't landed: filled at 57 as Kalshi fell
    assert r.unhedged == 3  # and Kalshi's bid (40) is past the hedge's worst (58): left open
    assert r.net == pytest.approx((0.40 - 0.57) * 3)  # valued at selling on Kalshi then, not at how it settled (0)


def test_only_the_books_with_no_trades_recorded() -> None:
    u = unit([(0, K, P), trade(1, 0.50, 5, "sell"), (2, K, book(0.45, 0.57))])
    assert backtest.simulate(u, OPTIONS, 3, "touch", Delays(0, 0, 0)).fills == 1  # Polymarket's ask came to 57
    assert backtest.simulate(u, OPTIONS, 3, "through", Delays(0, 0, 0)).fills == 0  # not a cent past it


def test_a_placing_the_book_has_reached_is_refused_post_only() -> None:
    u = unit([(0, K, P), (0.05, K, book(0.50, 0.55)), (2, K, book(0.50, 0.70))])
    r = backtest.simulate(u, OPTIONS, 3, "trades", Delays(0.1, 0.1, 0.1))
    assert r.fills == 0 and r.placed >= 3  # refused, and placed again later


def test_the_search_holds_back_the_newest_and_keeps_the_current_settings_on_a_tie() -> None:
    units = [replace(unit([(0, K, P), trade(1, 0.50, 5, "sell")]), key=str(i), start=T0 + i) for i in range(5)]
    train, test = backtest.split(units)
    assert [u.key for u in test] == ["3", "4"] and len(train) == 3
    seen = []
    found = backtest.search(units, OPTIONS, ["rest_edge_cents"], 6, 3, "trades", Delays(0, 0, 0), progress=lambda d, t: seen.append((d, t)))
    football = found["football"]
    assert football["units"] == 5 and football["current"]["values"] == {}
    assert football["best"]["values"] == {}  # 1 fill a unit: too few for any suggestion (MIN_FILLS), so the current settings
    assert seen[0] == (0, 40) and seen[-1] == (40, 40)  # each unit under 7 settings, then the best again for its fills
    assert football["leagues"] == {}  # one league, all the group's: the group's search is the league's


def test_findings_split_fills_by_each_feature() -> None:
    fills = [backtest.Fill(0, "s", "buy", 0.5, 1, 1, 0.52, 0, pnl, 0, {"price_cents": c, "other": 1}) for c, pnl in
             [(10, -1), (11, -1), (12, -1), (20, 1), (21, 1), (22, 1), (30, 1), (31, 1), (32, 1), (40, 1), (41, 1), (42, 1)]]
    found = backtest.findings(fills)
    assert found[0]["feature"] == "price_cents"
    assert [b["per_fill"] for b in found[0]["buckets"]] == [-1, 1, 1, 1]


def test_a_markets_final_price_skips_the_trades_after_its_last_book() -> None:
    ticks = [(T0, "KX-MIA", book(0.97, 0.99), P), (T0 + 1, "KX-MIA", None, Print(0.98, 2, "buy"))]
    assert backtest.final_mid(ticks, "KX-MIA") == 1.0  # its last book's mid, 98¢: decided


def test_a_search_is_running_while_it_beats_even_after_the_server_restarts(tmp_path, monkeypatch) -> None:
    import json, os, time
    from trading import backtest_job
    monkeypatch.setattr(backtest_job, "JOBS_DIR", tmp_path)
    monkeypatch.setattr(backtest_job, "_running", {})  # a server restart: nothing started here
    path = backtest_job.path_of("20261214-0700-abc")
    path.write_text(json.dumps({"id": "20261214-0700-abc", "state": "running", "done": 5, "total": 10}))
    backtest_job.beat_of(path).write_text("now")
    assert backtest_job.read("20261214-0700-abc")["state"] == "running"
    old = time.time() - backtest_job.STALE_SECONDS - 5
    os.utime(backtest_job.beat_of(path), (old, old))  # no beat for a while: gone
    body = backtest_job.read("20261214-0700-abc")
    assert body["state"] == "failed" and "stopped before it finished" in body["error"]
