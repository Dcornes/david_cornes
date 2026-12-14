"""Resting orders' dynamic settings (trading/resting.py's docstring): in play, edges that grow with the
market, size by Kalshi's depth, a leaning book, a cooldown after fills, and loss limits. Mocks only."""

import pytest

from trading import auto_trader
from tests.test_resting import RATE, Calls, books, options


def prices(rester) -> dict:
    return {q.action: (q.price, q.quantity) for q in rester.quotes.values()}


def test_in_play_has_its_own_edge_and_quantity() -> None:
    o = options(inplay_edge_cents=4, inplay_quantity=2)
    pregame = Calls().rester()
    pregame.update("s", books(), RATE, o, 5, live=False)
    assert prices(pregame)["buy"] == (0.46, 5)  # 0.50 − 0.0175 fee − 0.02
    playing = Calls().rester()
    note = playing.update("s", books(), RATE, o, 5, live=False, in_play=True)
    assert prices(playing)["buy"] == (0.44, 2) and "edge 4¢" in note  # 0.50 − 0.0175 − 0.04
    none = Calls().rester()
    note = none.update("s", books(), RATE, options(inplay_quantity=0), 5, live=False, in_play=True)
    assert none.quotes == {} and "not resting in play" in note


def test_the_edge_grows_with_kalshis_move_spread_and_settlement() -> None:
    moving = Calls().rester()
    moving.update("s", books(), RATE, options(edge_per_move=1), 1, live=False, kalshi_move=0.02)
    assert prices(moving)["buy"][0] == 0.44  # 2¢ + 1 × 2¢ moved
    wide = Calls().rester()
    wide.update("s", books(k_ask=0.53), RATE, options(edge_per_spread=1), 1, live=False)
    assert prices(wide) == {"buy": (0.44, 1), "sell": (0.59, 1)}  # 2¢ + 1 × (3¢ spread − 1¢); sell: 0.53 + 0.0175 + 0.04
    late = options(late_edge_cents=2, late_seconds=120)
    near, far = Calls().rester(), Calls().rester()
    near.update("s", books(), RATE, late, 1, live=False, settles_in=60)
    far.update("s", books(), RATE, late, 1, live=False, settles_in=300)
    assert prices(near)["buy"][0] == 0.44 and prices(far)["buy"][0] == 0.46


def test_an_order_is_sized_to_a_share_of_kalshis_depth() -> None:
    depth = {"bids": [(0.50, 3), (0.49, 2), (0.47, 50)], "asks": [(0.51, 100)]}
    rester = Calls().rester()
    rester.update("s", books(), RATE, options(depth_share=0.5), 5, live=False, kalshi_depth=depth)
    assert prices(rester) == {"buy": (0.46, 2), "sell": (0.55, 5)}  # half of the 5 bid down to the hedge's worst (0.48)
    thin = Calls().rester()
    note = thin.update("s", books(), RATE, options(depth_share=0.5), 5, live=False, kalshi_depth={"bids": [(0.50, 1)], "asks": [(0.51, 100)]})
    assert set(prices(thin)) == {"sell"} and "under 1 contract" in note


def test_a_side_is_skipped_while_polymarkets_book_leans_against_it() -> None:
    b = books()
    b["Polymarket"] |= {"bid_quantity": 10.0, "ask_quantity": 50.0}  # 5× as much offered as bid: sellers pressing
    rester = Calls().rester()
    note = rester.update("s", b, RATE, options(max_imbalance=3), 1, live=False)
    assert set(prices(rester)) == {"sell"} and "leans against a buy: 5.0×" in note


def test_our_own_order_at_the_top_isnt_taken_for_the_book_leaning_against_it() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(max_imbalance=3), 1, live=True)
    buy = next(q for q in calls.placed if q.action == "buy")
    rester.placed(buy, {"status": "resting", "exchange_order_id": "b1"})
    alone = books(p_bid=0.46)  # ours is the best bid now, alone: 1 against 50 offered
    alone["Polymarket"] |= {"bid_quantity": 1.0, "ask_quantity": 50.0}
    for _ in range(5):
        rester.update("s", alone, RATE, options(max_imbalance=3), 1, live=True)
    assert calls.cancelled == [] and buy.state == "resting"  # nothing to judge by but our own: it stays
    joined = books(p_bid=0.46)  # someone joins us with 4: 5 bid, ours 1 of it, against 50 offered
    joined["Polymarket"] |= {"bid_quantity": 5.0, "ask_quantity": 50.0}
    note = rester.update("s", joined, RATE, options(max_imbalance=3), 1, live=True)
    assert calls.cancelled == [buy] and "leans against a buy: 12.5×" in note  # 50 against their 4, not 10×


def test_a_market_cools_down_after_a_fill() -> None:
    t = [100.0]
    rester = Calls().rester()
    rester.clock = lambda: t[0]
    o = options(fill_cooldown_seconds=30)
    rester.update("s", books(), RATE, o, 1, live=False, now=t[0])
    rester.paper_fills("s", books(p_ask=0.46))  # the buy filled
    t[0] = 110.0
    note = rester.update("s", books(), RATE, o, 1, live=False, now=t[0])
    assert rester.quotes == {} and "cooling down after a fill: 20 s more" in note  # the sell pulled too
    t[0] = 131.0
    rester.update("s", books(), RATE, o, 1, live=False, now=t[0])
    assert set(prices(rester)) == {"buy", "sell"}


def test_loss_limits_stop_a_market_then_everything_for_the_day() -> None:
    rester = Calls().rester()
    o = options(market_loss_limit=2, day_loss_limit=4)
    rester.book("s", -2.5)
    assert "lost $2.50 in this market today (limit $2)" in rester.update("s", books(), RATE, o, 1, live=False)
    rester.update("t", books(), RATE, o, 1, live=False)
    assert {s for s, _ in rester.quotes} == {"t"}
    rester.book("t", -1.6)
    assert "lost $4.10 today in all (limit $4)" in rester.update("t", books(), RATE, o, 1, live=False)
    assert rester.quotes == {}


def test_the_dynamic_settings_are_checked_and_can_be_set_per_group() -> None:
    o = auto_trader.check_options(False, 250, None, order_type="rest", inplay_quantity=1, depth_share=0.25, day_loss_limit=50,
                                  group_options={"football": {"inplay_edge_cents": 5, "fill_cooldown_seconds": 15}})
    assert (o.inplay_quantity, o.depth_share, o.day_loss_limit) == (1, 0.25, 50)
    football = auto_trader.for_group(o, "football", "football.nfl")
    assert (football.inplay_edge_cents, football.fill_cooldown_seconds) == (5, 15)
    for bad in ({"depth_share": 1.5}, {"max_imbalance": 0.5}, {"inplay_quantity": 1.5}, {"market_loss_limit": 0}, {"edge_per_move": 9}):
        with pytest.raises(ValueError):
            auto_trader.check_options(False, 250, None, **bad)
    with pytest.raises(ValueError, match="can't be set per group"):
        auto_trader.check_options(False, 250, None, group_options={"football": {"day_loss_limit": 5}})
