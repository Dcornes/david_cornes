"""Hedges sent to Kalshi from the Trades tab (trading/kalshi_hedge.py), against a mocked Kalshi."""

import asyncio
import json

import httpx
import pytest

from trading import common, kalshi_hedge, live_orders, order_sender, order_store

from test_live_orders import key
from test_manual_hedge import miami


class FakeKalshi:
    """Kalshi's order, fills, resting orders and cancel endpoints, as the tests set them."""

    def __init__(self, reply: dict | None = None, status: int = 201) -> None:
        self.reply, self.status = reply or {}, status
        self.fills: list[dict] = []
        self.resting: list[str] = []
        self.seen: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if path.endswith("/portfolio/positions"):
            return httpx.Response(200, json={"market_positions": []})
        if path.endswith("/portfolio/fills"):
            mine = [f for f in self.fills if f["order_id"] == request.url.params.get("order_id")]
            return httpx.Response(200, json={"fills": mine})
        if path.endswith("/portfolio/orders") and request.method == "GET":
            return httpx.Response(200, json={"orders": [{"order_id": i, "ticker": "KX-MIA"} for i in self.resting]})
        if request.method == "DELETE":
            return httpx.Response(200, json={})
        return httpx.Response(self.status, json=self.reply)

    def sent(self) -> list[dict]:
        return [json.loads(r.content) for r in self.seen if r.method == "POST"]


@pytest.fixture
def kalshi(monkeypatch):
    fake = FakeKalshi()
    monkeypatch.setattr(common, "kalshi_key", key)
    monkeypatch.setattr(live_orders, "blockers", lambda key: [])
    monkeypatch.setattr(live_orders, "FILLS_DELAY", 0)

    async def run(work):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)) as client:
            return await work(client)

    monkeypatch.setattr(order_sender.SENDER, "run", run)
    return fake


def kalshi_fill(fill_id: str, order_id: str, count: float, price: float, fee: float) -> dict:
    return {"fill_id": fill_id, "order_id": order_id, "ticker": "KX-MIA", "outcome_side": "yes", "yes_price_dollars": f"{price:.4f}",
            "count_fp": f"{count:.2f}", "is_taker": False, "fee_cost": f"{fee:.4f}", "created_time": "2026-12-13T01:00:00Z"}


def test_a_market_hedge_is_an_ioc_at_the_far_end_and_its_fill_is_recorded(kalshi) -> None:
    kalshi.reply = {"order_id": "k-o1", "fill_count": "3.00", "average_fill_price": "0.5100", "average_fee_paid": "0.0200"}
    fill = miami()
    kalshi_hedge.check(fill, "market", 3, None)
    order = asyncio.run(kalshi_hedge.send(fill, "market", 3, None, "KX-MIA", 0.07))
    assert kalshi.sent()[0] | {"client_order_id": None} == {
        "ticker": "KX-MIA", "client_order_id": None, "side": "bid", "count": "3.00", "price": "0.9900",
        "time_in_force": "immediate_or_cancel", "self_trade_prevention_type": "taker_at_cross"}
    assert (order["status"], order["filled"], order["order_id"]) == ("filled", 3, "k-o1")
    leg = fill["legs"][0]
    assert (leg["status"], leg["quantity"], leg["price"], leg["fee"]) == ("filled", 3, 0.51, pytest.approx(0.06))
    assert leg["manual_hedges"][0] | {"at": None, "recorded_at": None} == {
        "quantity": 3, "price": 0.51, "fee": pytest.approx(0.06), "fill_id": None, "at": None, "recorded_at": None,
        "order_id": "k-o1", "sent": True}


def test_a_limit_order_rests_and_its_fills_are_recorded_as_they_come(kalshi) -> None:
    kalshi.reply = {"order_id": "k-o2", "fill_count": "0.00"}
    fill = miami()
    order = asyncio.run(kalshi_hedge.send(fill, "limit", 3, 0.48, "KX-MIA", 0.07))
    assert kalshi.sent()[0]["time_in_force"] == "good_till_canceled" and kalshi.sent()[0]["price"] == "0.4800"
    assert (order["status"], order["filled"]) == ("resting", 0) and "manual_hedges" not in fill["legs"][0]
    kalshi.resting = ["k-o2"]
    kalshi.fills = [kalshi_fill("f1", "k-o2", 2, 0.48, 0.01)]
    asyncio.run(kalshi_hedge.sync(fill, 0.07))
    leg = fill["legs"][0]
    assert (order["status"], order["filled"], leg["status"], leg["quantity"]) == ("resting", 2, "partial", 2)
    with pytest.raises(ValueError, match="at most the 0 missing"):  # what's missing is on the resting order
        kalshi_hedge.check(fill, "market", 1, None)
    asyncio.run(kalshi_hedge.sync(fill, 0.07))  # nothing new: nothing recorded twice
    assert len(leg["manual_hedges"]) == 1
    kalshi.resting = []
    kalshi.fills.append(kalshi_fill("f2", "k-o2", 1, 0.47, 0.005))
    asyncio.run(kalshi_hedge.sync(fill, 0.07))
    assert (order["status"], order["filled"], leg["status"], leg["quantity"]) == ("filled", 3, "filled", 3)
    assert [h["quantity"] for h in leg["manual_hedges"]] == [2, 1] and leg["manual_hedges"][1]["price"] == 0.47
    assert leg["manual_hedges"][1]["fee"] == pytest.approx(0.005)


def test_a_resting_order_cancelled_keeps_what_filled(kalshi) -> None:
    kalshi.reply = {"order_id": "k-o3", "fill_count": "1.00", "average_fill_price": "0.4800", "average_fee_paid": "0.0100"}
    fill = miami()
    order = asyncio.run(kalshi_hedge.send(fill, "limit", 3, 0.48, "KX-MIA", 0.07))
    assert (order["status"], order["filled"]) == ("resting", 1)
    kalshi.fills = [kalshi_fill("f1", "k-o3", 1, 0.48, 0.01)]  # the fill already recorded from the order's reply
    asyncio.run(kalshi_hedge.cancel(fill, 0.07))
    assert [r.method for r in kalshi.seen].count("DELETE") == 1
    assert (order["status"], order["filled"], fill["legs"][0]["quantity"]) == ("cancelled", 1, 1)
    assert kalshi_hedge.check(fill, "market", 2, None)  # the rest can be sent now


def test_a_refused_order_records_nothing(kalshi) -> None:
    kalshi.reply, kalshi.status = {"error": "insufficient_balance"}, 400
    fill = miami()
    order = asyncio.run(kalshi_hedge.send(fill, "market", 3, None, "KX-MIA", 0.07))
    assert order["status"] == "refused" and "insufficient_balance" in order["message"]
    assert fill["legs"][0]["status"] == "unfilled" and "manual_hedges" not in fill["legs"][0]


@pytest.mark.parametrize("change, kind, quantity, price, why", [
    ({}, "market", 4, None, "at most the 3 missing"),
    ({}, "limit", 3, None, "1¢ to 99¢"),
    ({}, "stop", 3, None, "kind must be"),
    ({"live": False}, "market", 3, None, "only a live trade"),
])
def test_a_hedge_that_doesnt_fit_isnt_sent(change, kind, quantity, price, why) -> None:
    with pytest.raises(ValueError, match=why):
        kalshi_hedge.check(miami() | change, kind, quantity, price)


def test_a_polymarket_short_leg_isnt_hedged_here() -> None:
    fill = miami()
    fill["legs"][0].update(status="filled", quantity=3.0)
    fill["legs"][1].update(status="unfilled", quantity=0.0)
    with pytest.raises(ValueError, match="Kalshi leg isn't short"):
        kalshi_hedge.check(fill, "market", 3, None)


def test_nothing_is_sent_where_live_trading_isnt_allowed(monkeypatch) -> None:
    monkeypatch.setattr(common, "kalshi_key", key)
    monkeypatch.setattr(live_orders, "blockers", lambda key: ["LIVE_TRADING=1 isn't set on the server."])
    with pytest.raises(ValueError, match="LIVE_TRADING"):
        asyncio.run(kalshi_hedge.send(miami(), "market", 3, None, "KX-MIA", 0.07))


def test_the_order_is_saved_with_the_leg_and_read_back(kalshi) -> None:
    kalshi.reply = {"order_id": "k-o4", "fill_count": "1.00", "average_fill_price": "0.4800", "average_fee_paid": "0.0100"}
    fill = miami()
    asyncio.run(kalshi_hedge.send(fill, "limit", 3, 0.48, "KX-MIA", 0.07))
    _, _, legs = order_store.rows([], [fill], {})
    row = dict(next(row for platform, row in legs if platform == "Kalshi"))
    saved = row["market_hedge"].obj
    back = order_store.to_leg("Kalshi", ("t1", "buy", 0.48, 1, 0.01, "partial", row["message"], 0.52, None, None,
                                         None, None, None, None, saved))
    assert back["kalshi_order"] == fill["legs"][0]["kalshi_order"] and back["manual_hedges"][0]["sent"] is True
    assert "market_hedge" not in back
    assert kalshi_hedge.resting_trades([fill]) == ["t1"]


def test_removing_another_hedge_by_hand_keeps_a_sent_ones_order(kalshi) -> None:
    from trading import paper_trading
    kalshi.reply = {"order_id": "k-o5", "fill_count": "1.00", "average_fill_price": "0.4800", "average_fee_paid": "0.0100"}
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 1, 0.5, 0.02)
    asyncio.run(kalshi_hedge.send(fill, "market", 1, None, "KX-MIA", 0.07))
    paper_trading.remove_hedge(fill, "Kalshi", 0)
    hedges = fill["legs"][0]["manual_hedges"]
    assert len(hedges) == 1 and (hedges[0]["order_id"], hedges[0]["sent"]) == ("k-o5", True)
