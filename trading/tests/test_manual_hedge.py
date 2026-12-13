import pytest

from trading import order_store, paper_trading


def miami() -> dict:
    """The resting trade of Dec 12, 7:47 PM ET: Polymarket sold 3 YES at 0.56, Kalshi's buy came back unfilled."""
    return {"trade_id": "t1", "client_order_id": 1, "order_id": 1, "live": True, "symbol": "Miami (FL) win",
            "book": "Kalshi-Polymarket", "side": "buy", "price": -0.12, "quantity": 3.0, "fees": 0.0519,
            "fees_known": True, "gross_pnl": 0.36, "net_pnl": 0.3081, "at": "2026-12-13T00:47:47Z",
            "legs": [{"platform": "Kalshi", "action": "buy", "price": 0.44, "quantity": 0.0, "fee": 0.0519,
                      "status": "unfilled", "limit_price": 0.52, "message": "Nothing on Kalshi at 0.48 to 0.52 or better after 3 tries"},
                     {"platform": "Polymarket", "action": "sell", "price": 0.56, "quantity": 3.0, "fee": 0.0,
                      "status": "filled", "limit_price": None}]}


def test_a_hedge_done_by_hand_counts_in_the_trades_pnl() -> None:
    fill = miami()
    assert paper_trading.actual(fill)["quantity"] == 0  # one-sided: nothing hedged
    leg = paper_trading.record_hedge(fill, "Kalshi", 3, 0.51, 0.06, fill_id="k-1", at="2026-12-13T00:55:00Z")
    assert (leg["status"], leg["quantity"], leg["price"], leg["fee"]) == ("filled", 3, 0.51, 0.06)
    assert leg["message"].endswith("hedged by hand: 3 at 0.51")
    real = paper_trading.actual(fill)
    assert real["quantity"] == 3
    assert real["gross_pnl"] == pytest.approx(0.15)  # sold at 0.56, bought at 0.51
    assert real["net_pnl"] == pytest.approx(0.09)
    assert real["expected_net_pnl"] == 0.3081  # the plan, kept


def test_a_partial_hedge_averages_in_and_the_rest_can_follow() -> None:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 1, 0.50, 0.02)
    leg = fill["legs"][0]
    assert (leg["status"], leg["quantity"]) == ("partial", 1)
    paper_trading.record_hedge(fill, "Kalshi", 2, 0.53, 0.04)
    assert (leg["status"], leg["quantity"], leg["price"], leg["fee"]) == ("filled", 3, pytest.approx(0.52), pytest.approx(0.06))
    assert len(leg["manual_hedges"]) == 2


@pytest.mark.parametrize("platform, quantity, price, fee, why", [
    ("Polymarket", 3, 0.51, 0.0, "isn't short"),
    ("Kalshi", 4, 0.51, 0.0, "at most the 3 missing"),
    ("Kalshi", 0, 0.51, 0.0, "above 0"),
    ("Kalshi", 3, 1.2, 0.0, "between 0 and 1"),
    ("Kalshi", 3, 0.51, -1, "below 0"),
])
def test_a_hedge_that_doesnt_fit_is_refused(platform, quantity, price, fee, why) -> None:
    with pytest.raises(ValueError, match=why):
        paper_trading.record_hedge(miami(), platform, quantity, price, fee)


def test_the_same_exchange_fill_is_recorded_once_and_paper_trades_never() -> None:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 1, 0.51, 0.02, fill_id="k-1")
    with pytest.raises(ValueError, match="already recorded"):
        paper_trading.record_hedge(fill, "Kalshi", 1, 0.51, 0.02, fill_id="k-1")
    with pytest.raises(ValueError, match="only a live trade"):
        paper_trading.record_hedge({**miami(), "live": False}, "Kalshi", 3, 0.51, 0.06)


def test_hedges_by_hand_are_saved_with_the_leg_and_read_back() -> None:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 3, 0.51, 0.06, fill_id="k-1")
    _, _, legs = order_store.rows([], [fill], {})
    row = dict(next(row for platform, row in legs if platform == "Kalshi"))
    saved = row["market_hedge"].obj
    assert saved["manual"][0] | {"recorded_at": None} == {"quantity": 3, "price": 0.51, "fee": 0.06, "fill_id": "k-1",
                                                          "at": None, "recorded_at": None}
    back = order_store.to_leg("Kalshi", ("t1", "buy", 0.51, 3, 0.06, "filled", row["message"], 0.52, None, None,
                                         None, None, None, None, saved))
    assert back["manual_hedges"] == saved["manual"] and "market_hedge" not in back


def test_a_hedge_by_hand_can_be_removed_or_replaced() -> None:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 1, 0.50, 0.02)
    paper_trading.record_hedge(fill, "Kalshi", 2, 0.53, 0.04)
    removed = paper_trading.remove_hedge(fill, "Kalshi", 0)
    assert removed["price"] == 0.50
    leg = fill["legs"][0]
    assert (leg["status"], leg["quantity"], leg["price"], leg["fee"]) == ("partial", 2, 0.53, 0.04)
    assert [h["price"] for h in leg["manual_hedges"]] == [0.53]
    paper_trading.remove_hedge(fill, "Kalshi", 0)
    assert (leg["status"], leg["quantity"], leg["fee"]) == ("unfilled", 0.0, 0.0519)  # as the platform left it
    assert leg["message"] == "Nothing on Kalshi at 0.48 to 0.52 or better after 3 tries"
    assert "manual_hedges" not in leg and "hand_base" not in leg
    with pytest.raises(ValueError, match="no hedge by hand 1"):
        paper_trading.remove_hedge(fill, "Kalshi", 0)


def test_a_hedge_recorded_before_the_base_was_kept_goes_back_to_unfilled() -> None:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 3, 0.49, 0.06)
    fill["legs"][0].pop("hand_base")  # as Miami's and Nebraska's were saved
    paper_trading.remove_hedge(fill, "Kalshi", 0)
    leg = fill["legs"][0]
    assert (leg["status"], leg["quantity"], leg["fee"]) == ("unfilled", 0.0, 0.0)
    assert leg["message"] == "Nothing on Kalshi at 0.48 to 0.52 or better after 3 tries"


def test_recording_a_hedge_by_hand_puts_resting_orders_back_on_that_market() -> None:
    from trading import resting
    rester = resting.Rester.__new__(resting.Rester)
    rester.unhedged, rester.stopped = 3.0, {"Nebraska win": "a hedge on Kalshi left 3 unhedged: Nothing on Kalshi",
                                            "Other win": "Polymarket refused a resting order: no"}
    rester.hand_hedged("Nebraska win", 3)
    rester.hand_hedged("Other win", 1)
    assert rester.unhedged == 0 and rester.stopped == {"Other win": "Polymarket refused a resting order: no"}
