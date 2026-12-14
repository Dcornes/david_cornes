"""Resting orders on Polymarket hedged on Kalshi (trading/resting.py), against mocks only: nothing here
reaches a real exchange."""

import asyncio
import json

import httpx
import pytest

from trading import auto_trader, broadcaster as bc, listings, live_orders, order_routes, order_sender, order_store, paper_trading, polymarket_us, resting, routes
from tests.test_live_orders import key, pm_signer

RATE = 0.07


def books(k_bid=0.50, k_ask=0.51, p_bid=0.45, p_ask=0.55, size=100.0) -> dict:
    return {"Kalshi": {"bid": k_bid, "bid_quantity": size, "ask": k_ask, "ask_quantity": size},
            "Polymarket": {"bid": p_bid, "bid_quantity": size, "ask": p_ask, "ask_quantity": size}}


def options(**changes) -> auto_trader.Options:
    return auto_trader.Options(**{"order_type": "rest", "rest_edge_cents": 2.0, "min_rest_ms": 0} | changes)


class Calls:
    """The callbacks a Rester is given, recording what it asked for."""

    def __init__(self) -> None:
        self.placed, self.cancelled, self.fills, self.stops = [], [], [], []

    def rester(self) -> resting.Rester:
        return resting.Rester(self.placed.append, self.cancelled.append,
                              lambda q, shares, price: self.fills.append((q, shares, price)), self.stops.append)


def test_a_quote_is_priced_off_kalshi_less_its_fee_and_the_edge_inside_polymarkets_book() -> None:
    # buy: 0.50 − 0.0175 (Kalshi's fee at 0.50) − 0.02 = 0.4625, down to 0.46
    assert resting.quote_price("buy", books(), RATE, 0.02, 1) == (0.46, 0.50)
    # sell: 0.51 + 0.0175 + 0.02 = 0.5475, up to 0.55
    assert resting.quote_price("sell", books(), RATE, 0.02, 1) == (0.55, 0.51)
    # never at or through Polymarket's other side: a cent inside it at most
    assert resting.quote_price("buy", books(p_ask=0.44), RATE, 0.02, 1) == (0.43, 0.50)
    assert resting.quote_price("sell", books(p_bid=0.60), RATE, 0.02, 1) == (0.61, 0.51)
    # Kalshi must have the quantity to hedge on, and its fee rate known
    assert resting.quote_price("buy", books(size=0.5), RATE, 0.02, 1)[0] is None
    assert resting.quote_price("buy", books(), None, 0.02, 1)[0] is None
    assert resting.quote_price("sell", books(k_ask=0.985), RATE, 0.02, 1)[0] is None  # no profitable price under $1


def test_a_hedge_may_fill_down_to_the_worst_price_set() -> None:
    buy = resting.Quote("s", "buy", 0.46, 1, 0.50, False)
    sell = resting.Quote("s", "sell", 0.55, 1, 0.51, False)
    assert resting.hedge_limit(buy, 2) == 0.48 and resting.hedge_limit(sell, 2) == 0.53


def test_paper_orders_rest_move_and_fill_when_polymarkets_book_trades_through() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=False)
    assert {(q.action, q.price, q.state) for q in rester.quotes.values()} == {("buy", 0.46, "resting"), ("sell", 0.55, "resting")}
    rester.update("s", books(k_bid=0.48), RATE, options(), 1, live=False)  # Kalshi fell: 0.46 no longer clears the edge
    assert ("s", "buy") not in rester.quotes and calls.cancelled[-1].why.startswith("Kalshi moved")
    rester.update("s", books(k_bid=0.48), RATE, options(), 1, live=False)  # and it goes up again lower
    assert rester.quotes[("s", "buy")].price == 0.44
    rester.paper_fills("s", books(k_bid=0.48, p_ask=0.44))
    assert [(q.action, shares, price) for q, shares, price in calls.fills] == [("buy", 1, 0.44)]
    assert ("s", "buy") not in rester.quotes and rester.hedging == 1


def test_an_order_is_moved_to_a_better_price_only_after_resting_long_enough() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(min_rest_ms=2000), 1, live=False, now=100.0)
    rester.update("s", books(k_bid=0.53), RATE, options(min_rest_ms=2000), 1, live=False, now=101.0)
    assert rester.quotes[("s", "buy")].price == 0.46  # it could bid more, but hasn't rested 2 s
    rester.update("s", books(k_bid=0.53), RATE, options(min_rest_ms=2000), 1, live=False, now=102.5)
    assert ("s", "buy") not in rester.quotes and "moving" in calls.cancelled[-1].why


def test_with_a_hold_an_order_stays_put_until_kalshi_moves_more_than_it() -> None:
    calls = Calls()
    rester = calls.rester()
    hold = options(rest_hold_cents=3)
    rester.update("s", books(), RATE, hold, 1, live=False)
    assert rester.quotes[("s", "buy")].price == 0.46  # priced against Kalshi's 0.50 bid
    for k_bid in (0.48, 0.47, 0.52, 0.53):  # 3¢ either way: neither pulled (worse) nor moved (better)
        rester.update("s", books(k_bid=k_bid), RATE, hold, 1, live=False)
        assert rester.quotes[("s", "buy")].price == 0.46 and not calls.cancelled
    assert "within 3¢" in rester.notes["s"]
    rester.update("s", books(k_bid=0.465), RATE, hold, 1, live=False)  # 3.5¢ down: pulled
    assert ("s", "buy") not in rester.quotes and calls.cancelled[-1].why.startswith("Kalshi moved")
    # its hedge may go the hold further: Kalshi may be up to 3¢ off while it rests
    assert resting.hedge_limit(resting.Quote("s", "buy", 0.46, 1, 0.50, False), 2, 3) == 0.45


def test_a_short_gap_in_kalshis_depth_keeps_an_order_resting() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=False, now=100.0)
    rester.update("s", books(size=0), RATE, options(), 1, live=False, now=100.5)  # depth gone for a moment
    assert rester.quotes[("s", "buy")].state == "resting" and not calls.cancelled and "gap in Kalshi's depth" in rester.notes["s"]
    rester.update("s", books(), RATE, options(), 1, live=False, now=101.0)  # back: the gap is over
    rester.update("s", books(size=0), RATE, options(), 1, live=False, now=101.2)
    rester.update("s", books(size=0), RATE, options(), 1, live=False, now=101.2 + resting.DEPTH_GRACE_SECONDS)  # too long now
    assert ("s", "buy") not in rester.quotes and calls.cancelled[-1].why.startswith("not enough at Kalshi's")


def test_a_blocked_market_is_pulled_and_the_market_limit_is_kept() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("a", books(), RATE, options(rest_markets=1), 1, live=False)
    note = rester.update("b", books(), RATE, options(rest_markets=1), 1, live=False)
    assert rester.symbols() == {"a"} and "1 markets have resting orders already" in note
    rester.update("a", books(), RATE, options(rest_markets=1), 1, live=False, blocked="fast market")
    assert not rester.quotes and {q.why for q in calls.cancelled} == {"fast market"}


def test_a_live_order_waits_for_polymarkets_answer_and_its_fills_come_from_the_order_stream() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=True)
    buy = rester.quotes[("s", "buy")]
    assert buy.state == "placing" and len(calls.placed) == 2
    # a fill can come over the stream before the placing is answered: kept till then
    rester.execution({"order_id": "pm-1", "type": "EXECUTION_TYPE_FILL", "shares": 1.0, "price": 0.46, "id": "e1"})
    assert not calls.fills
    rester.placed(buy, {"status": "resting", "exchange_order_id": "pm-1"})
    assert [(q.action, shares, price) for q, shares, price in calls.fills] == [("buy", 1.0, 0.46)]
    rester.execution({"order_id": "pm-1", "type": "EXECUTION_TYPE_FILL", "shares": 1.0, "price": 0.46, "id": "e1"})
    assert len(calls.fills) == 1  # the same execution again: hedged once
    sell = rester.quotes[("s", "sell")]
    rester.update("s", books(k_ask=0.60), RATE, options(), 1, live=True)  # Kalshi rose while it was placing
    assert sell.cancel_wanted == "Kalshi moved" and not calls.cancelled
    rester.placed(sell, {"status": "resting", "exchange_order_id": "pm-2"})
    assert calls.cancelled == [sell] and sell.state == "cancelling"
    rester.cancelled(sell, {"status": "cancelled"})
    assert ("s", "sell") not in rester.quotes


def test_the_other_teams_market_fills_at_its_yes_turned_around() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=True)
    buy = rester.quotes[("s", "buy")]
    buy.is_yes = False
    rester.placed(buy, {"status": "resting", "exchange_order_id": "pm-1"})
    rester.execution({"order_id": "pm-1", "type": "EXECUTION_TYPE_PARTIAL_FILL", "shares": 0.4, "price": 0.54, "id": "e1"})
    assert calls.fills[-1][1:] == (0.4, 0.46) and buy.state == "resting" and buy.left() == 0.6


def test_refusals_and_unclear_answers() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=True)
    rester.placed(rester.quotes[("s", "buy")], {"status": "refused", "message": "HTTP 400 POST_ONLY_WOULD_CROSS"})
    assert ("s", "buy") not in rester.quotes and "s" not in rester.stopped  # tried again on the next prices
    rester.placed(rester.quotes[("s", "sell")], {"status": "refused", "message": "HTTP 400 insufficient funds"})
    assert "s" in rester.stopped and not calls.stops
    rester.update("t", books(), RATE, options(), 1, live=True)
    rester.placed(rester.quotes[("t", "buy")], {"status": "unknown", "message": "ReadTimeout"})
    assert calls.stops and "check Polymarket" in calls.stops[0]


def test_a_failed_hedge_stops_the_market_and_past_the_cap_the_auto_trader() -> None:
    calls = Calls()
    rester = calls.rester()
    rester.update("s", books(), RATE, options(), 1, live=False)
    rester.paper_fills("s", books(p_ask=0.46))
    quote = calls.fills[0][0]
    rester.hedged(quote, 1, 0.0, unhedged_cap=1, message="nothing at 0.48")
    assert "s" in rester.stopped and rester.unhedged == 1 and not calls.stops  # 1 unhedged is allowed
    assert ("s", "sell") not in rester.quotes  # its other order is pulled too
    rester.update("s", books(), RATE, options(), 1, live=False)
    assert not rester.quotes  # no more orders there
    rester.update("t", books(), RATE, options(), 1, live=False)
    rester.paper_fills("t", books(p_ask=0.46))
    rester.hedged(calls.fills[-1][0], 1, 0.0, unhedged_cap=1)
    assert calls.stops and "2 contracts unhedged" in calls.stops[0]


def test_too_many_live_orders_a_minute_stops_it(monkeypatch) -> None:
    monkeypatch.setattr(resting, "MAX_PLACES_PER_MINUTE", 3)
    calls = Calls()
    rester = calls.rester()
    for i, symbol in enumerate("abc"):
        rester.update(symbol, books(), RATE, options(rest_markets=10), 1, live=True, now=float(i))
    assert len(calls.placed) == 3 and calls.stops


# --- Polymarket US and Kalshi, mocked ---

def test_a_resting_order_is_a_post_only_good_till_cancel_limit_order() -> None:
    seen: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"id": "pm-9"})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    result = asyncio.run(live_orders.place_resting(client, pm_signer(), "aec-nfl-dal-sea", False, "buy", 0.46, 2))
    body = json.loads(seen[0].content)
    assert result == {"status": "resting", "exchange_order_id": "pm-9"}
    assert body["participateDontInitiate"] is True and body["tif"] == "TIME_IN_FORCE_GOOD_TILL_CANCEL"
    # the other team: buying it sells the market's YES at 1 − 0.46
    assert body["intent"] == "ORDER_INTENT_SELL_LONG" and body["price"]["value"] == "0.5400" and body["quantity"] == 2


def test_cancelling_a_resting_order() -> None:
    seen: list = []
    for status, expected in ((200, "cancelled"), (404, "gone"), (500, "unknown")):
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(status, json={})))
        assert asyncio.run(live_orders.cancel_resting(client, pm_signer(), "pm-9", "m"))["status"] == expected
    assert seen[0].url.path == "/v1/order/pm-9/cancel" and json.loads(seen[0].content) == {"marketSlug": "m"}


def test_a_hedge_is_tried_again_at_the_same_limit_until_it_fills() -> None:
    replies = iter([{"order_id": "k1", "fill_count": "1", "average_fill_price": "0.50", "average_fee_paid": "0.0175"},
                    {"order_id": "k2", "fill_count": "1", "average_fill_price": "0.49", "average_fee_paid": "0.0175"}])
    orders: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/portfolio/events/orders") and request.method == "POST":
            orders.append(json.loads(request.content))
            return httpx.Response(201, json=next(replies))
        return httpx.Response(200, json={"fills": [], "market_positions": []})  # its fills and positions, read after
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    hedge = asyncio.run(live_orders.hedge_kalshi(client, key(), "KX-DAL", "sell", 0.48, 2, retry_seconds=0))
    assert [o["count"] for o in orders] == ["2.00", "1.00"] and {o["price"] for o in orders} == {"0.4800"}
    assert {o["time_in_force"] for o in orders} == {"immediate_or_cancel"}
    assert (hedge["status"], hedge["quantity"], hedge["price"], hedge["fee"]) == ("filled", 2.0, 0.495, 0.035)


def kalshi_hedge_client(replies: list[dict], orders: list) -> httpx.AsyncClient:
    answers = iter(replies)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/portfolio/events/orders") and request.method == "POST":
            orders.append(json.loads(request.content))
            return httpx.Response(201, json=next(answers))
        return httpx.Response(200, json={"fills": [], "market_positions": []})
    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def test_a_hedge_steps_worse_each_try_then_goes_to_market() -> None:
    none = {"order_id": "k", "fill_count": "0"}
    orders: list = []
    client = kalshi_hedge_client([none, none, none, {"order_id": "km", "fill_count": "1", "average_fill_price": "0.52",
                                                     "average_fee_paid": "0.0175"}], orders)
    hedge = asyncio.run(live_orders.hedge_kalshi(client, key(), "KX-DAL", "buy", 0.40, 1, retry_seconds=0, step=0.02,
                                                 market=True, seen=0.35))
    assert [o["price"] for o in orders] == ["0.4000", "0.4200", "0.4400", "0.9900"]  # 40, 42, 44, then at market
    assert (hedge["status"], hedge["quantity"], hedge["price"]) == ("filled", 1.0, 0.52)
    assert hedge["market_hedge"]["limit"] == 0.99 and hedge["market_hedge"]["filled"] == 1.0


def test_a_selling_hedge_steps_down_and_the_market_hedge_keeps_its_cap() -> None:
    none = {"order_id": "k", "fill_count": "0"}
    orders: list = []
    client = kalshi_hedge_client([none, none, none, none], orders)
    hedge = asyncio.run(live_orders.hedge_kalshi(client, key(), "KX-DAL", "sell", 0.60, 1, retry_seconds=0, step=0.02,
                                                 market=True, market_cap_cents=10, seen=0.65))
    assert [o["price"] for o in orders] == ["0.6000", "0.5800", "0.5600", "0.5500"]  # then no lower than 65 − 10
    assert hedge["status"] == "unfilled" and "0.60 to 0.56" in hedge["message"] and "at market" in hedge["message"]


def test_without_the_market_hedge_nothing_is_sent_after_the_last_try() -> None:
    orders: list = []
    client = kalshi_hedge_client([{"order_id": "k", "fill_count": "0"}] * 3, orders)
    hedge = asyncio.run(live_orders.hedge_kalshi(client, key(), "KX-DAL", "buy", 0.40, 1, retry_seconds=0, step=0.02))
    assert len(orders) == 3 and "market_hedge" not in hedge and hedge["status"] == "unfilled"


def test_a_hedge_kalshi_refuses_for_money_isnt_tried_again() -> None:
    calls: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(400, json={"error": {"code": "insufficient_balance"}})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    hedge = asyncio.run(live_orders.hedge_kalshi(client, key(), "KX-DAL", "buy", 0.53, 1, retry_seconds=0))
    assert len(calls) == 1 and hedge["status"] == "failed" and hedge["quantity"] == 0 and "insufficient" in hedge["message"]


def test_the_order_stream_passes_on_executions() -> None:
    got: list = []
    message = {"orderSubscriptionUpdate": {"execution": {
        "id": "x1", "order": {"id": "pm-1", "marketSlug": "m", "state": "ORDER_STATE_FILLED"},
        "lastShares": "1.00", "lastPx": {"value": "0.46", "currency": "USD"}, "type": "EXECUTION_TYPE_FILL", "tradeId": "t1"}}}
    asyncio.run(polymarket_us.handle(message, pm_signer(), lambda b: None, got.append))
    assert got == [{"order_id": "pm-1", "market": "m", "type": "EXECUTION_TYPE_FILL", "state": "ORDER_STATE_FILLED",
                    "shares": 1.0, "price": 0.46, "trade_id": "t1", "id": "x1"}]


# --- the auto trader with resting orders, on paper ---

def snapshot(k_bid, k_ask, p_bid, p_ask, symbol="Cowboys win") -> dict:
    return {"symbol": symbol, "exchanges": [
        {"exchange": "Kalshi", "bid": str(k_bid), "ask": str(k_ask), "bid_quantity": "100", "ask_quantity": "100"},
        {"exchange": "Polymarket", "bid": str(p_bid), "ask": str(p_ask), "bid_quantity": "100", "ask_quantity": "100"}]}


@pytest.fixture
def source(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    source = bc.GameBroadcaster()
    source.paper = paper_trading.PaperTrader()
    ids = iter(range(1000, 2000))
    monkeypatch.setattr(order_store, "order_ids", lambda n: [next(ids) for _ in range(n)])
    monkeypatch.setattr(order_store, "save", lambda *args, **kwargs: None)
    monkeypatch.setattr(source, "_broadcast", lambda message: None)
    monkeypatch.setattr(source, "fee_rates", lambda symbol: {"Kalshi": RATE, "Polymarket": 0.0695})
    monkeypatch.setattr(source, "depth", lambda symbol, count: {})
    monkeypatch.setattr(source, "instruments", lambda: {"Cowboys win": {"Kalshi": "KX-DAL", "Polymarket": "aec-dal",
                                                                         "polymarket_is_yes": True}})
    source.options = options()
    source.auto.on, source.auto.mode, source.auto.selected = True, "paper", ["Cowboys win"]
    source.auto.settings = auto_trader.Settings(quantity=1, edge=0.01)
    return source


def test_the_auto_trader_rests_on_polymarket_and_hedges_a_fill_on_kalshi(source) -> None:
    source.auto_go("Cowboys win", snapshot(0.50, 0.51, 0.45, 0.55))
    assert {(q.action, q.price) for q in source.rester.quotes.values()} == {("buy", 0.46), ("sell", 0.55)}
    assert "resting" in source.auto.activity["Cowboys win"].note
    filled = snapshot(0.50, 0.51, 0.45, 0.46)  # someone sells down to its 0.46
    source.latest["Cowboys win"] = filled
    source.auto_go("Cowboys win", filled)
    fill = source.paper.fills[-1]
    assert fill["resting"] and fill["side"] == "sell" and fill["auto"]
    assert [(l["platform"], l["action"], l["price"], l["fee"]) for l in fill["legs"]] == [
        ("Kalshi", "sell", 0.50, 0.0175), ("Polymarket", "buy", 0.46, 0.0)]
    assert fill["gross_pnl"] == 0.04 and fill["net_pnl"] == 0.0225
    assert source.auto.tallies["paper"]["Cowboys win"].net == 0.0225
    assert source.rester.hedging == 0 and source.auto.on


def test_a_fill_of_a_fraction_of_a_contract_is_recorded(source) -> None:
    source.latest["Cowboys win"] = snapshot(0.50, 0.51, 0.45, 0.55)
    quote = resting.Quote("Cowboys win", "sell", 0.55, 3, 0.51, False, state="resting", order_id="paper-1")
    source.rest_filled(quote, 2.14, 0.55)  # Polymarket fills fractions of a contract
    fill = source.paper.fills[-1]
    assert fill["quantity"] == 2.14 and [l["quantity"] for l in fill["legs"]] == [2.14, 2.14]
    assert source.paper.orders[-1].quantity == 2.14
    with pytest.raises(ValueError, match="whole number"):  # an order sent still must be whole contracts
        source.paper.place("Cowboys win", auto_trader.BOOK, "buy", 0.0, 2.5)

def test_a_paper_hedge_past_the_worst_price_stops_the_auto_trader(source) -> None:
    source.auto_go("Cowboys win", snapshot(0.50, 0.51, 0.45, 0.55))
    filled = snapshot(0.43, 0.44, 0.45, 0.46)  # Kalshi fell to 0.43: below the 0.44 last try (0.48 worst hedge, two 2¢ steps)
    source.latest["Cowboys win"] = filled
    source.rester.paper_fills("Cowboys win", paper_trading.platform_quotes(filled))
    assert not source.auto.on and "unhedged" in source.auto.reason
    shown = paper_trading.actual(source.paper.fills[-1])
    assert shown["quantity"] == 0 and [l["quantity"] for l in shown["legs"]] == [0.0, 1]
    assert not source.rester.quotes  # stopping pulled the rest


def test_switching_the_auto_trader_off_or_the_order_type_pulls_resting_orders(source, monkeypatch) -> None:
    monkeypatch.setattr(bc, "broadcaster", source)
    source.auto_go("Cowboys win", snapshot(0.50, 0.51, 0.45, 0.55))
    source.set_options(options(order_type="ioc"))
    assert not source.rester.quotes
    source.set_options(options())
    source.auto_go("Cowboys win", snapshot(0.50, 0.51, 0.45, 0.55))
    asyncio.run(order_routes.set_auto_trading(order_routes.LiveRequest(on=False)))
    assert not source.rester.quotes


def test_a_live_resting_order_needs_polymarkets_order_stream(source, monkeypatch) -> None:
    source.auto.mode = "live"
    monkeypatch.setattr(source, "live_status", lambda: {"on": True})
    source.exchange_balances = {"Kalshi": {"available": 50.0}, "Polymarket": {"available": 50.0}}
    assert source.rest_blocked("Cowboys win", True, 1) == "Polymarket's order stream isn't connected"
    source.order_stream_connected()
    assert source.rest_blocked("Cowboys win", True, 1) is None
    source.exchange_balances["Kalshi"]["available"] = 0.5
    assert "not enough on Kalshi" in source.rest_blocked("Cowboys win", True, 1)


def test_live_resting_orders_are_cancelled_when_the_server_stops(source, monkeypatch) -> None:
    cancels: list = []

    async def cancel(client, signer, order_id, market):
        cancels.append((order_id, market))
        return {"status": "cancelled"}
    monkeypatch.setattr(live_orders, "cancel_resting", cancel)
    monkeypatch.setattr(polymarket_us, "key", pm_signer)
    quote = resting.Quote("Cowboys win", "buy", 0.46, 1, 0.50, True, state="resting", order_id="pm-7")
    source.rester.quotes[("Cowboys win", "buy")] = quote
    source.rester.quotes[("Cowboys win", "sell")] = resting.Quote("Cowboys win", "sell", 0.55, 1, 0.51, False, state="resting")
    asyncio.run(source.cancel_resting_on_exit())
    assert cancels == [("pm-7", "aec-dal")]  # only the live one


def test_stopping_waits_for_a_placing_still_unanswered_and_cancels_it_too(source, monkeypatch) -> None:
    """2026-12-11: an order placed just as the server reloaded had no id yet, so it wasn't cancelled,
    and filled with nothing following it."""
    cancels: list = []

    async def cancel(client, signer, order_id, market):
        cancels.append(order_id)
        return {"status": "cancelled"}
    monkeypatch.setattr(live_orders, "cancel_resting", cancel)
    monkeypatch.setattr(polymarket_us, "key", pm_signer)
    quote = resting.Quote("Cowboys win", "buy", 0.46, 1, 0.50, True)  # placing: no answer yet
    source.rester.quotes[("Cowboys win", "buy")] = quote

    async def run() -> None:
        async def answer() -> None:
            await asyncio.sleep(0.05)
            source.rester.placed(quote, {"status": "resting", "exchange_order_id": "pm-late"})
        source._rest_task(answer())
        await source.cancel_resting_on_exit()
        later = resting.Quote("Cowboys win", "sell", 0.55, 1, 0.51, True)
        placed = []
        monkeypatch.setattr(source.rester, "placed", lambda q, result: placed.append(result["status"]))
        source.rest_place(later)  # and nothing new is sent once stopping
        assert placed == ["refused"]
    asyncio.run(run())
    assert cancels == ["pm-late"]


def test_switching_live_resting_orders_off_cancels_each_on_polymarket(source, monkeypatch) -> None:
    """2026-12-10: switching off crashed (no event loop in a worker thread) and left it trading."""
    from trading import order_sender
    monkeypatch.setattr(bc, "broadcaster", source)
    monkeypatch.setattr(polymarket_us, "key", pm_signer)
    cancels: list = []

    async def cancel(client, signer, order_id, market):
        cancels.append(order_id)
        return {"status": "cancelled"}
    monkeypatch.setattr(live_orders, "cancel_resting", cancel)
    monkeypatch.setattr(order_sender.SENDER, "submit", lambda job: asyncio.ensure_future(job(None)))
    source.auto.mode = "live"
    for action, order_id in (("buy", "pm-1"), ("sell", "pm-2")):
        source.rester.quotes[("Cowboys win", action)] = resting.Quote("Cowboys win", action, 0.5, 1, 0.5, True,
                                                                      state="resting", order_id=order_id)

    async def main():
        state = await order_routes.set_auto_trading(order_routes.LiveRequest(on=False))
        await asyncio.sleep(0.01)
        return state
    state = asyncio.run(main())
    assert not state["on"] and sorted(cancels) == ["pm-1", "pm-2"] and not source.rester.quotes


def test_the_auto_trader_tab_pulls_a_resting_order_whose_market_was_dropped(source, monkeypatch) -> None:
    """Reading the auto trader tab picks its markets again; one dropped (its group switched off) has
    its resting order pulled, which needs the event loop: the request must not crash."""
    quote = resting.Quote("Gone", "buy", 0.4, 1, 0.45, False, state="resting")
    source.rester.quotes[("Gone", "buy")] = quote
    monkeypatch.setattr(source.auto, "selected", ["Gone"])
    monkeypatch.setattr(source, "tradeable", lambda: [])
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    monkeypatch.setattr(bc, "broadcaster", source)
    app = FastAPI()
    app.include_router(routes.router)
    response = TestClient(app).get("/api/predictions/trading/auto")
    assert response.status_code == 200 and ("Gone", "buy") not in source.rester.quotes


def test_the_next_15_minute_bitcoin_market_is_listed_as_soon_as_it_opens(source, monkeypatch) -> None:
    from datetime import datetime, timedelta, timezone
    from prediction_markets import extras
    soon = (datetime.now(timezone.utc) + timedelta(minutes=14)).isoformat()
    past = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    pair = lambda symbol, kind, start: extras.Pair(symbol=symbol, group="BTC", kind=kind, title="", kalshi_series="",
                                                    kalshi_ticker=symbol, polymarket_market=symbol, polymarket_is_yes=True,
                                                    volume=1, start=start, links=())
    hourly = pair("BTC ≥ $90,000 5PM ET Dec 11", "5PM ET Dec 11", soon)
    source.pair_lists["BTC"] = (5.0, [hourly, pair("BTC up 15m 11:15AM ET Dec 11", "15 min · 11:15AM ET Dec 11", past)])
    answers = iter([[], [pair("BTC up 15m 11:30AM ET Dec 11", "15 min · 11:30AM ET Dec 11", soon)]])  # not up yet, then up

    async def listed(client):
        return next(answers)
    monkeypatch.setattr(extras, "btc_15m_pairs", listed)
    monkeypatch.setattr(source, "auto_select", lambda: None)
    sleeps: list[float] = []

    async def sleep(seconds):
        sleeps.append(seconds)
        if len(sleeps) > 2:
            raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(source.keep_btc_rolling(None, sleep=sleep, clock=lambda: 900 * 101 + 890.0))
    assert sleeps[:2] == [11.0, listings.BTC_15M_RETRY_SECONDS]  # a second past the quarter hour, then again
    at, pairs = source.pair_lists["BTC"]
    assert at == 5.0 and [p.symbol for p in pairs] == [hourly.symbol, "BTC up 15m 11:30AM ET Dec 11"]


def test_on_the_hour_all_of_bitcoins_markets_are_listed_again(source, monkeypatch) -> None:
    from prediction_markets import extras
    source.pair_lists["BTC"] = (5.0, [])
    refreshed: list = []

    async def refresh(client, group, fresh=None):
        refreshed.append((group, fresh))
        return []

    async def listed(client):
        return []
    monkeypatch.setattr(source, "refresh_pairs", refresh)
    monkeypatch.setattr(extras, "btc_15m_pairs", listed)
    monkeypatch.setattr(source, "auto_select", lambda: None)

    async def sleep(seconds):
        if refreshed:
            raise asyncio.CancelledError
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(source.keep_btc_rolling(None, sleep=sleep, clock=lambda: 3600 * 50 - 10.0))
    assert refreshed == [("BTC", 0)]


class InlineSender:
    """The order sender, running each job on a thread of its own (the tests' mocks take no client)."""

    def submit(self, job):
        import concurrent.futures
        return concurrent.futures.ThreadPoolExecutor(1).submit(lambda: asyncio.run(job(None)))


def drop_the_order_stream(source, monkeypatch, read) -> tuple[list, resting.Quote]:
    """A live order resting when Polymarket's order stream drops; `read` answers the REST read of it."""
    async def cancel(client, signer, order_id, market):
        return {"status": "cancelled"}
    monkeypatch.setattr(live_orders, "cancel_resting", cancel)
    monkeypatch.setattr(live_orders, "polymarket_order", read)
    monkeypatch.setattr(polymarket_us, "key", pm_signer)
    monkeypatch.setattr(order_sender, "SENDER", InlineSender())
    fills: list = []
    source.rester.on_fill = lambda quote, shares, price: fills.append((quote.order_id, shares, price))
    source.auto.mode = "live"
    monkeypatch.setattr(source, "live_status", lambda: {"on": True})
    source.exchange_balances = {"Kalshi": {"available": 50.0}, "Polymarket": {"available": 50.0}}
    source.order_stream_connected()
    quote = resting.Quote("Cowboys win", "buy", 0.46, 2, 0.50, True, state="resting", order_id="pm-7")
    source.rester.quotes[("Cowboys win", "buy")] = quote
    source.rester.by_order["pm-7"] = quote

    async def run() -> None:
        source.polymarket_balance_lost("connection closed")
        while source._resting:
            await asyncio.gather(*source._resting)
    asyncio.run(run())
    return fills, quote


def test_the_order_stream_dropping_pulls_orders_and_hedges_fills_it_missed(source, monkeypatch) -> None:
    async def read(client, signer, order_id):
        return {"order_id": order_id, "state": "ORDER_STATE_CANCELED", "filled": 1.0, "left": 0.0}
    fills, quote = drop_the_order_stream(source, monkeypatch, read)
    assert source.auto.on  # it stays on: new orders wait for the stream
    assert not source.rester.quotes and fills == [("pm-7", 1.0, 0.46)]  # the fill nobody saw, hedged
    assert source.rest_blocked("Cowboys win", True, 1) == "Polymarket's order stream isn't connected"
    source.rester.execution({"order_id": "pm-7", "type": "EXECUTION_TYPE_FILL", "shares": 1.0, "price": 0.46, "id": "late"})
    assert len(fills) == 1  # its execution arriving later isn't counted twice


def test_nothing_is_hedged_when_the_pulled_order_had_no_unseen_fills(source, monkeypatch) -> None:
    async def read(client, signer, order_id):
        return {"order_id": order_id, "state": "ORDER_STATE_CANCELED", "filled": 0.0, "left": 0.0}
    fills, _ = drop_the_order_stream(source, monkeypatch, read)
    assert source.auto.on and fills == []


def test_an_order_that_cant_be_checked_stops_the_auto_trader(source, monkeypatch) -> None:
    async def read(client, signer, order_id):
        raise httpx.ConnectError("down")
    fills, _ = drop_the_order_stream(source, monkeypatch, read)
    assert not source.auto.on and "couldn't be checked for fills" in source.auto.reason and fills == []


def test_reading_a_polymarket_order() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/order/pm-7"
        return httpx.Response(200, json={"order": {"id": "pm-7", "state": "ORDER_STATE_PARTIALLY_FILLED",
                                                   "cumQuantity": 1.5, "leavesQuantity": 0.5}})
    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    assert asyncio.run(live_orders.polymarket_order(client, pm_signer(), "pm-7")) == {
        "order_id": "pm-7", "state": "ORDER_STATE_PARTIALLY_FILLED", "filled": 1.5, "left": 0.5}


def test_thin_kalshi_depth_up_to_the_hedges_worst_price_pulls_at_once_and_waits_before_resting_again() -> None:
    calls = Calls()
    ended: list = []
    rester = resting.Rester(calls.placed.append, calls.cancelled.append, lambda *a: None, calls.stops.append, ended.append)
    o = options(rest_min_depth=2.0, worst_hedge_cents=2.0, min_rest_ms=1000)
    # a sell is hedged buying Kalshi's asks: 0.51 best, so up to 0.53 counts (0.54 is past the worst hedge)
    deep = {"bids": [(0.50, 10.0)], "asks": [(0.51, 3.0), (0.53, 4.0), (0.54, 50.0)]}
    assert resting.depth_within(deep, "sell", 0.53) == 7.0 and resting.depth_within(deep, "buy", 0.48) == 10.0
    rester.update("X", books(), RATE, o, 3, False, now=0.0, kalshi_depth=deep)
    assert {q.action for q in calls.placed} == {"buy", "sell"}  # 7 and 10 on Kalshi, 6 needed
    thin = {"bids": [(0.50, 10.0)], "asks": [(0.51, 3.0), (0.54, 50.0)]}
    note = rester.update("X", books(), RATE, o, 3, False, now=0.1, kalshi_depth=thin)
    assert [q.action for q in calls.cancelled] == ["sell"] and "thin Kalshi depth: 3 to hedge on up to 0.53, under 6" in note
    assert ended[-1].why.startswith("thin Kalshi depth")  # logged with its reason
    rester.update("X", books(), RATE, o, 3, False, now=0.5, kalshi_depth=deep)
    assert ("X", "sell") not in rester.quotes  # back, but not for long enough yet
    rester.update("X", books(), RATE, o, 3, False, now=1.2, kalshi_depth=deep)
    assert rester.quotes[("X", "sell")].state == "resting"
    rester.update("X", books(), RATE, options(min_rest_ms=1000), 3, False, now=1.3, kalshi_depth=thin)  # off: not checked
    assert rester.quotes[("X", "sell")].state == "resting"


def test_each_done_resting_order_gets_a_log_row_with_why_it_ended() -> None:
    from trading import rest_log
    log = rest_log.RestLog(enabled=lambda: True, clock=lambda: 1_000.5)
    log._thread = object()  # no writer thread in a test
    quote = resting.Quote("X", "sell", 0.55, 3, 0.51, True, order_id="pm-1", placed_wall=1_000.0)
    quote.why = "Kalshi moved: 0.55 no longer clears the edge (now 0.57)"
    log.ended(quote)
    filled = resting.Quote("X", "buy", 0.46, 3, 0.50, False, filled=3, placed_wall=999.0)
    filled.why = "moving to 0.47"
    log.ended(filled)
    rows = log.take()
    assert [r[11:] for r in rows] == [("cancelled", "kalshi_moved", quote.why), ("filled", None, None)]
    assert rows[0][10] == 500 and rows[1][10] == 1500  # rested, ms
    assert [rest_log.kind_of(w) for w in ("moving to 0.47", "thin Kalshi depth: 1", "fast market: Kalshi moved 6¢",
                                          "refused: no", "the auto trader stopped", "Polymarket's bid 3.0¢, below the lowest 5¢",
                                          "something new")] == \
        ["moving", "thin_depth", "fast_market", "refused", "trader_stopped", "price_range", "other"]


def test_open_live_orders_are_noted_and_forgotten_when_done() -> None:
    from trading import rest_log
    log = rest_log.RestLog(enabled=lambda: True, clock=lambda: 1_000.0)
    log._thread = object()  # no writer thread in a test
    opened: list = []
    rester = resting.Rester(lambda q: None, lambda q: None, lambda *a: None, lambda why: None, log.ended, opened.append)
    quote = resting.Quote("X", "sell", 0.55, 3, 0.51, True)
    rester.quotes[("X", "sell")] = quote
    rester.placed(quote, {"status": "resting", "exchange_order_id": "pm-9"})
    assert opened == [quote]
    log.opened(quote)
    log.opened(resting.Quote("Y", "buy", 0.4, 3, 0.5, False, order_id="paper"))  # paper: not noted
    rester.cancelled(quote, {"status": "cancelled"})
    assert [(k, v if k == "close" else v[:5]) for k, v in log.take_open_changes()] == \
        [("open", ("pm-9", "X", "sell", 0.55, 3)), ("close", "pm-9")]


def test_the_bots_orders_left_on_polymarket_are_cancelled_and_hand_placed_ones_left(monkeypatch) -> None:
    import asyncio
    from types import SimpleNamespace
    from trading import live_orders, order_sender, polymarket_us, rest_log, resting_orders
    log = rest_log.RestLog(enabled=lambda: True)
    log._thread = object()
    log.load_open = lambda: {"left": ("Nets win", "sell", 0.61, 3, None), "followed": ("49ers win", "buy", 0.5, 3, None),
                             "gone": ("Rams win", "buy", 0.2, 3, None)}
    monkeypatch.setattr(rest_log, "LOG", log)
    monkeypatch.setattr(polymarket_us, "key", lambda: object())
    open_orders = [{"order_id": "left", "market": "aec-nba-bos-bkn", "filled": 0}, {"order_id": "followed", "market": "m"},
                   {"order_id": "by-hand", "market": "m"}]
    cancels: list = []

    async def fake_open(client, signer):
        return open_orders

    async def fake_cancel(client, signer, order_id, market):
        cancels.append((order_id, market))
        return {"status": "cancelled"}

    async def run(job):
        return await job(None)

    monkeypatch.setattr(live_orders, "polymarket_open_orders", fake_open)
    monkeypatch.setattr(live_orders, "cancel_resting", fake_cancel)
    monkeypatch.setattr(order_sender.SENDER, "run", run)
    source = SimpleNamespace(rester=SimpleNamespace(by_order={"followed": object()}), stopping=False)
    cancelled = asyncio.run(resting_orders.RestingOrders.sweep_orphans(source))
    assert cancelled == ["left"] and cancels == [("left", "aec-nba-bos-bkn")]  # never "by-hand" or "followed"
    assert sorted(log.take_open_changes()) == [("close", "gone"), ("close", "left")]
