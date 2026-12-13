"""Live orders, against a mocked Kalshi: nothing here reaches a real exchange."""

import asyncio
import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from prediction_markets import kalshi_ws

from trading import live_orders


def key() -> kalshi_ws.KalshiKey:
    pem = ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()).decode()
    return kalshi_ws.KalshiKey("key-id", pem)


def fill() -> dict:
    return {"trade_id": "t-1", "symbol": "Cowboys win", "quantity": 10.0, "legs": [
        {"platform": "Kalshi", "action": "buy", "price": 0.41, "fee": 0.1, "status": "sending"},
        {"platform": "Polymarket", "action": "sell", "price": 0.45, "fee": 0.0, "status": "sending"}]}


def mocked(reply: dict, status: int = 201, seen: list | None = None) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append(request)
        if request.url.path.endswith("/portfolio/positions"):
            return httpx.Response(200, json={"market_positions": [{"ticker": "KX-DAL", "position_fp": "25.00"}]})
        if request.url.path.endswith("/portfolio/fills"):
            return httpx.Response(200, json={"fills": [{"trade_id": "k-fill-1"}, {"trade_id": "k-fill-2"}]})
        return httpx.Response(status, json=reply)
    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setenv("LIVE_TRADING", "1")
    monkeypatch.delenv("LIVE_CUSHION_CENTS", raising=False)
    monkeypatch.setattr(live_orders, "polymarket_ready", lambda: True)


def test_limits_take_the_cushion_and_stay_in_range() -> None:
    assert live_orders.limit_price("buy", 0.41, 0.02) == 0.43
    assert live_orders.limit_price("sell", 0.45, 0.02) == 0.43
    assert live_orders.limit_price("buy", 0.985, 0.02) == 0.99
    assert live_orders.limit_price("sell", 0.01, 0.02) == 0.01


def test_live_trading_is_off_without_every_setting(monkeypatch) -> None:
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(live_orders.polymarket_us, "key", lambda: None)
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    reasons = live_orders.blockers(None)
    assert len(reasons) == 3 and any("Polymarket" in r for r in reasons)
    assert live_orders.status(True, None)["on"] is False


def test_nothing_is_sent_while_it_isnt_allowed(monkeypatch) -> None:
    monkeypatch.delenv("LIVE_TRADING", raising=False)
    seen: list = []
    result = asyncio.run(live_orders.send(fill(), {"Cowboys win": {"Kalshi": "KX-DAL"}}, key(), mocked({}, seen=seen), 0))
    assert seen == [] and {leg["status"] for leg in result["legs"]} == {"not_sent"}


def test_a_kalshi_leg_is_an_immediate_or_cancel_limit_order_with_its_fills(allowed, monkeypatch) -> None:
    async def polymarket_down(*args, **kwargs):
        return {"status": "not_sent", "quantity": 0.0, "position": None, "message": "stand-in"}

    monkeypatch.setattr(live_orders, "send_polymarket", polymarket_down)
    seen: list = []
    reply = {"order_id": "k-order-9", "client_order_id": "t-1", "fill_count": "10.00", "remaining_count": "0.00",
             "average_fill_price": "0.4150", "average_fee_paid": "0.0170", "ts_ms": 1}
    result = asyncio.run(live_orders.send(fill(), {"Cowboys win": {"Kalshi": "KX-DAL"}}, key(), mocked(reply, seen=seen), 0))
    order = seen[0]
    assert order.method == "POST" and order.url.path == "/trade-api/v2/portfolio/events/orders"
    assert json.loads(order.content) == {
        "ticker": "KX-DAL", "client_order_id": "t-1", "side": "bid", "count": "10.00", "price": "0.4300",
        "time_in_force": "immediate_or_cancel", "self_trade_prevention_type": "taker_at_cross"}
    assert order.headers["KALSHI-ACCESS-KEY"] == "key-id" and order.headers["KALSHI-ACCESS-SIGNATURE"]
    assert seen[1].url.params["order_id"] == "k-order-9"
    kalshi, polymarket = result["legs"]
    assert (kalshi["status"], kalshi["quantity"], kalshi["price"], kalshi["fee"]) == ("filled", 10.0, 0.415, 0.17)
    assert kalshi["exchange_order_id"] == "k-order-9" and kalshi["exchange_trade_ids"] == ["k-fill-1", "k-fill-2"]
    assert kalshi["position"] == 25.0 and seen[2].url.params["ticker"] == "KX-DAL"  # Kalshi's own count
    assert (polymarket["status"], polymarket["quantity"], polymarket["position"]) == ("not_sent", 0.0, None)
    assert isinstance(kalshi["latency_ms"], int) and kalshi["latency_ms"] >= 0  # fill seen to Kalshi's answer
    assert "latency_ms" not in polymarket  # nothing was sent there


def test_unfilled_and_refused_kalshi_legs_say_so(allowed, monkeypatch) -> None:
    async def polymarket_down(*args, **kwargs):
        return {"status": "not_sent", "quantity": 0.0, "position": None, "message": "stand-in"}

    monkeypatch.setattr(live_orders, "send_polymarket", polymarket_down)
    markets = {"Cowboys win": {"Kalshi": "KX-DAL"}}
    unfilled = asyncio.run(live_orders.send(fill(), markets, key(), mocked({"order_id": "k-1", "fill_count": "0.00"}), 0))
    assert (unfilled["legs"][0]["status"], unfilled["legs"][0]["quantity"]) == ("unfilled", 0.0)
    refused = asyncio.run(live_orders.send(fill(), markets, key(), mocked({"error": "insufficient_balance"}, 400), 0))
    assert refused["legs"][0]["status"] == "failed" and "HTTP 400" in refused["legs"][0]["message"]


def test_kalshis_available_balance_is_read_over_rest() -> None:
    seen: list = []
    reply = {"balance": 12345, "balance_dollars": "123.4500", "portfolio_value_dollars": "150.00", "updated_ts": 1765100000}
    balance = asyncio.run(live_orders.kalshi_balance(key(), mocked(reply, 200, seen)))
    assert seen[0].method == "GET" and seen[0].url.path == "/trade-api/v2/portfolio/balance"
    assert balance == {"available": 123.45, "portfolio_value": 150.0, "at": 1765100000000, "shards": None, "error": None}
    cents_only = asyncio.run(live_orders.kalshi_balance(key(), mocked({"balance": 500}, 200)))
    assert cents_only["available"] == 5.0
    failed = asyncio.run(live_orders.kalshi_balance(key(), mocked({}, 401)))
    assert failed["available"] is None and "401" in failed["error"]


def pm_signer():
    from prediction_markets.polymarket_us import PolymarketUSKey
    import base64
    raw = ed25519.Ed25519PrivateKey.generate().private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    return PolymarketUSKey("pm-key", base64.b64encode(raw).decode())


def polymarket_mock(seen: list, executions: list | None) -> httpx.AsyncClient:
    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.path == "/v1/portfolio/positions":
            return httpx.Response(200, json={"positions": {"aec-nfl-dal-sea": {"netPosition": "-10"}}})
        reply = {"id": "pm-order-1"} | ({"executions": executions} if executions is not None else {})
        return httpx.Response(200, json=reply)
    return httpx.AsyncClient(transport=httpx.MockTransport(handle))


def test_a_polymarket_us_leg_sells_yes_with_the_cushion_and_reads_its_executions() -> None:
    seen: list = []
    executions = [{"lastShares": "6", "lastPx": {"value": "0.45"}, "commissionNotionalCollected": {"value": "0.05"}},
                  {"lastShares": "4", "lastPx": {"value": "0.44"}, "commissionNotionalCollected": {"value": "0.03"}}]
    leg = {"platform": "Polymarket", "action": "sell", "price": 0.45, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock(seen, executions), pm_signer(), "aec-nfl-dal-sea",
                                                     True, leg, 10.0, 0.02))
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/v1/orders" and seen[0].headers["X-PM-Access-Key"] == "pm-key"
    assert body["intent"] == "ORDER_INTENT_SELL_LONG" and body["price"] == {"value": "0.4300", "currency": "USD"}
    assert body["tif"] == "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL" and body["synchronousExecution"] is True
    assert (result["status"], result["quantity"], result["price"], result["fee"]) == ("filled", 10.0, 0.446, 0.08)
    assert result["exchange_order_id"] == "pm-order-1" and result["position"] == -10.0


def test_the_other_team_trades_the_markets_yes_the_other_way() -> None:
    seen: list = []
    leg = {"platform": "Polymarket", "action": "buy", "price": 0.70, "fee": 0.0}  # buy the Seahawks at 70¢
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock(seen, [{"lastShares": "10", "lastPx": "0.31"}]),
                                                     pm_signer(), "aec-nfl-dal-sea", False, leg, 10.0, 0.02))
    body = json.loads(seen[0].content)
    assert body["intent"] == "ORDER_INTENT_SELL_LONG" and body["price"]["value"] == "0.2800"  # sell YES at 30¢ - 2¢
    assert result["price"] == 0.69 and result["limit_price"] == 0.72 and result["position"] == 10.0


def test_a_reply_without_executions_is_unknown() -> None:
    leg = {"platform": "Polymarket", "action": "buy", "price": 0.30, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], None), pm_signer(), "m", True, leg, 1.0, 0.02))
    assert result["status"] == "unknown" and "check" in result["message"]


def test_every_kalshi_position_is_read_page_by_page() -> None:
    seen: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if request.url.params.get("cursor") is None:
            return httpx.Response(200, json={"cursor": "page-2", "market_positions": [
                {"ticker": "KX-DAL", "position_fp": "25.00"}, {"ticker": "KX-FLAT", "position_fp": "0"}]})
        return httpx.Response(200, json={"cursor": "", "market_positions": [{"ticker": "KX-SEA", "position_fp": "-10"}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    held = asyncio.run(live_orders.kalshi_positions(client, key()))
    assert held == {"KX-DAL": 25.0, "KX-SEA": -10.0}  # a flat market isn't held
    assert len(seen) == 2 and seen[0].method == "GET" and "KALSHI-ACCESS-SIGNATURE" in seen[0].headers
    assert seen[0].url.params["count_filter"] == "position"


def test_every_polymarket_us_position_is_read_as_its_markets_yes() -> None:
    held = asyncio.run(live_orders.polymarket_positions(polymarket_mock([], None), pm_signer()))
    assert held == {"aec-nfl-dal-sea": -10.0}

    def as_list(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"positions": [{"marketSlug": "m-1", "netPosition": {"value": "4"}}, {"marketSlug": "m-2", "netPosition": "0"}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(as_list))
    assert asyncio.run(live_orders.polymarket_positions(client, pm_signer())) == {"m-1": 4.0}


def test_a_polymarket_us_leg_that_didnt_fill_says_why() -> None:
    order = lambda state: {"state": state, "cumQuantity": 0, "leavesQuantity": 0}
    executions = [{"type": "EXECUTION_TYPE_NEW", "lastShares": "0", "order": order("ORDER_STATE_NEW")},
                  {"type": "EXECUTION_TYPE_CANCELED", "lastShares": "0", "order": order("ORDER_STATE_CANCELED"),
                   "text": "IOC: nothing at the limit"}]
    leg = {"platform": "Polymarket", "action": "buy", "price": 0.62, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], executions), pm_signer(), "m", True, leg, 1.0, 0.03))
    assert result["status"] == "unfilled" and result["message"] == "Polymarket US: canceled: IOC: nothing at the limit"
    rejected = [{"type": "EXECUTION_TYPE_REJECTED", "lastShares": "0", "order": order("ORDER_STATE_REJECTED"),
                 "orderRejectReason": "ORD_REJECT_REASON_NO_LIQUIDITY"}]
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], rejected), pm_signer(), "m", True, leg, 1.0, 0.03))
    assert result["message"] == "Polymarket US: rejected: no liquidity"


def test_a_polymarket_us_order_not_finished_when_answered_is_unknown() -> None:
    executions = [{"type": "EXECUTION_TYPE_NEW", "lastShares": "0", "order": {"state": "ORDER_STATE_PENDING_NEW"}}]
    leg = {"platform": "Polymarket", "action": "sell", "price": 0.55, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], executions), pm_signer(), "m", True, leg, 1.0, 0.03))
    assert result["status"] == "unknown" and "may still fill" in result["message"] and "pending new" in result["message"]


def test_an_immediate_or_cancel_order_ended_by_the_exchange_says_nothing_was_left_at_its_limit() -> None:
    new = {"state": "ORDER_STATE_NEW"}
    executions = [{"type": "EXECUTION_TYPE_NEW", "lastShares": "0", "order": new, "text": "undefined"},
                  {"type": "EXECUTION_TYPE_EXPIRED", "lastShares": "0", "order": new, "text": "undefined",
                   "unsolicitedCancelReason": "UNSOLICITED_CXL_REASON_EXCHANGE_OPTION"}]
    leg = {"platform": "Polymarket", "action": "buy", "price": 0.42, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], executions), pm_signer(), "m", True, leg, 1.0, 0.03))
    assert result["status"] == "unfilled"  # the order inside still says new, but it expired: final
    assert result["message"] == "Polymarket US: expired: nothing left at the limit when it arrived (immediate-or-cancel)"


def test_polymarket_us_blank_default_reasons_are_ignored() -> None:
    blank = {"orderRejectReason": "ORD_REJECT_REASON_EXCHANGE_OPTION", "unsolicitedCancelReason": "UNSOLICITED_CXL_REASON_UNDEFINED",
             "text": "", "lastShares": "0.0000"}  # as Polymarket US sent them on 2026-12-10
    executions = [{"type": "EXECUTION_TYPE_NEW", "order": {"state": "ORDER_STATE_NEW"}} | blank,
                  {"type": "EXECUTION_TYPE_EXPIRED", "order": {"state": "ORDER_STATE_EXPIRED"}} | blank]
    leg = {"platform": "Polymarket", "action": "sell", "price": 0.47, "fee": 0.0}
    result = asyncio.run(live_orders.send_polymarket(polymarket_mock([], executions), pm_signer(), "m", True, leg, 1.0, 0.05))
    assert result["message"] == "Polymarket US: expired: nothing left at the limit when it arrived (immediate-or-cancel)"


def test_kalshis_resting_orders_are_read_in_yes_terms() -> None:
    seen: list = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"cursor": "", "orders": [
            {"order_id": "k1", "ticker": "KX-DAL", "outcome_side": "yes", "book_side": "bid", "yes_price_dollars": "0.4100",
             "initial_count_fp": "5.00", "fill_count_fp": "2.00", "remaining_count_fp": "3.00", "created_time": "t", "exchange_index": 0},
            {"order_id": "k2", "ticker": "KX-DAL", "outcome_side": "no", "book_side": "bid", "yes_price_dollars": "0.6000",
             "initial_count_fp": "1.00", "fill_count_fp": "0.00", "remaining_count_fp": "1.00"}]})
    orders = asyncio.run(live_orders.kalshi_open_orders(httpx.AsyncClient(transport=httpx.MockTransport(handle)), key()))
    assert seen[0].url.params["status"] == "resting"
    assert [(o["order_id"], o["action"], o["price"], o["left"]) for o in orders] == [("k1", "buy", 0.41, 3.0), ("k2", "sell", 0.6, 1.0)]


def test_cancelling_a_kalshi_order_routes_it_by_its_market() -> None:
    seen: list = []
    for status, expected in ((200, "cancelled"), (404, "gone"), (500, "unknown")):
        client = httpx.AsyncClient(transport=httpx.MockTransport(lambda r: seen.append(r) or httpx.Response(status, json={})))
        assert asyncio.run(live_orders.cancel_kalshi_order(client, key(), "k1", "KX-DAL"))["status"] == expected
    assert seen[0].method == "DELETE" and seen[0].url.path.endswith("/portfolio/events/orders/k1")
    assert seen[0].url.params["market_ticker"] == "KX-DAL"


def test_polymarket_us_open_orders_are_read() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/orders/open"
        return httpx.Response(200, json={"orders": [
            {"id": "p1", "marketSlug": "aec-dal", "intent": "ORDER_INTENT_SELL_LONG", "price": {"value": "0.55"},
             "quantity": 2, "cumQuantity": 0, "leavesQuantity": 2, "createTime": "t", "state": "ORDER_STATE_NEW"}]})
    orders = asyncio.run(live_orders.polymarket_open_orders(httpx.AsyncClient(transport=httpx.MockTransport(handle)), pm_signer()))
    assert [(o["order_id"], o["market"], o["action"], o["price"], o["left"]) for o in orders] == [("p1", "aec-dal", "sell", 0.55, 2.0)]


def test_kalshi_account_fills_are_read_in_yes_terms() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/portfolio/fills") and request.url.params["min_ts"] == "1000"
        return httpx.Response(200, json={"cursor": "", "fills": [
            {"fill_id": "f1", "order_id": "o1", "ticker": "KX-DAL", "outcome_side": "no", "book_side": "ask",
             "yes_price_dollars": "0.4200", "count_fp": "3.00", "is_taker": True, "fee_cost": "0.0500", "created_time": "t"}]})
    fills = asyncio.run(live_orders.kalshi_account_fills(httpx.AsyncClient(transport=httpx.MockTransport(handle)), key(), 1000))
    assert [(f["fill_id"], f["order_id"], f["action"], f["price"], f["quantity"], f["fee"]) for f in fills] == [("f1", "o1", "sell", 0.42, 3.0, 0.05)]


def test_polymarket_account_trades_stop_at_the_start_time() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/portfolio/activities"
        return httpx.Response(200, json={"nextCursor": "more", "eof": False, "activities": [
            {"type": "ACTIVITY_TYPE_TRADE", "trade": {"id": "t2", "marketSlug": "aec-dal", "state": "TRADE_STATE_CLEARED",
             "createTime": "2026-12-10T12:00:00Z", "price": {"value": "0.55"}, "qtyDecimal": "2", "isAggressor": False}},
            {"type": "ACTIVITY_TYPE_TRADE", "trade": {"id": "t1", "marketSlug": "aec-dal", "createTime": "2026-12-01T00:00:00Z",
             "price": {"value": "0.5"}, "qtyDecimal": "1"}}]})
    fills = asyncio.run(live_orders.polymarket_account_fills(httpx.AsyncClient(transport=httpx.MockTransport(handle)), pm_signer(),
                                                            "2026-12-05T00:00:00Z"))
    assert [(f["fill_id"], f["price"], f["quantity"], f["action"]) for f in fills] == [("t2", 0.55, 2.0, None)]


def hedge_fill(kalshi: dict, polymarket: dict) -> dict:
    return {"trade_id": "t1", "quantity": 5, "legs": [
        {"platform": "Kalshi", "action": "buy", "price": 0.40, "fee": 0.05} | kalshi,
        {"platform": "Polymarket", "action": "sell", "price": 0.45, "fee": 0.0} | polymarket]}


MARKETS = {"Kalshi": "KX-DAL", "Polymarket": "aec-dal", "polymarket_is_yes": True}


def test_a_leg_that_didnt_fill_is_sent_again_at_market(monkeypatch) -> None:
    sent: list = []

    async def send_polymarket(client, signer, market, is_yes, leg, quantity, cushion, timing=None):
        sent.append((market, leg, quantity, cushion))
        return {"status": "filled", "quantity": quantity, "price": 0.43, "fee": 0.0, "exchange_order_id": "pm2", "position": -5.0}
    monkeypatch.setattr(live_orders, "send_polymarket", send_polymarket)
    monkeypatch.setattr(live_orders.polymarket_us, "key", lambda: object())
    fill = hedge_fill({"status": "filled", "quantity": 5.0}, {"status": "unfilled", "quantity": 0.0, "message": "expired"})
    asyncio.run(live_orders.hedge_at_market(None, fill, MARKETS, key()))
    assert sent == [("aec-dal", {"action": "sell", "price": 0.01}, 5.0, 0.0)]  # selling at market: as low as it goes
    poly = fill["legs"][1]
    assert (poly["status"], poly["quantity"], poly["price"]) == ("filled", 5.0, 0.43)
    assert poly["market_hedge"]["filled"] == 5.0 and "Market hedge: 5 of 5 filled" in poly["message"]


def test_a_leg_that_may_still_be_working_is_cancelled_first_and_its_fills_counted(monkeypatch) -> None:
    calls: list = []

    async def cancel(client, signer, order_id, market):
        calls.append(("cancel", order_id))
        return {"status": "cancelled"}

    async def position(client, signer, market, is_yes):
        return -2.0  # it sold 2 before the cancel (from 0)

    async def send_polymarket(client, signer, market, is_yes, leg, quantity, cushion, timing=None):
        calls.append(("market", quantity))
        return {"status": "filled", "quantity": quantity, "price": 0.44, "fee": 0.0}
    monkeypatch.setattr(live_orders, "cancel_resting", cancel)
    monkeypatch.setattr(live_orders, "polymarket_position", position)
    monkeypatch.setattr(live_orders, "send_polymarket", send_polymarket)
    monkeypatch.setattr(live_orders.polymarket_us, "key", lambda: object())
    fill = hedge_fill({"status": "filled", "quantity": 5.0},
                      {"status": "unknown", "quantity": 0.0, "exchange_order_id": "pm1", "position": 0.0})
    asyncio.run(live_orders.hedge_at_market(None, fill, MARKETS, key()))
    assert calls == [("cancel", "pm1"), ("market", 3.0)]
    assert fill["legs"][1]["quantity"] == 5.0


def test_nothing_is_sent_when_the_working_leg_cant_be_confirmed_stopped(monkeypatch) -> None:
    calls: list = []

    async def cancel(client, k, order_id, ticker):
        return {"status": "unknown"}

    async def position(client, k, ticker):
        return 0.0

    async def send_kalshi(*args, **kwargs):
        calls.append("market")
        return {}
    monkeypatch.setattr(live_orders, "cancel_kalshi_order", cancel)
    monkeypatch.setattr(live_orders, "kalshi_position", position)
    monkeypatch.setattr(live_orders, "send_kalshi", send_kalshi)
    fill = hedge_fill({"status": "unknown", "quantity": 0.0, "exchange_order_id": "k1", "position": 0.0},
                      {"status": "filled", "quantity": 5.0})
    asyncio.run(live_orders.hedge_at_market(None, fill, MARKETS, key()))
    assert calls == [] and "nothing sent" in fill["legs"][0]["message"]


def test_hedged_legs_are_left_alone(monkeypatch) -> None:
    monkeypatch.setattr(live_orders, "send_kalshi", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sent")))
    fill = hedge_fill({"status": "filled", "quantity": 5.0}, {"status": "filled", "quantity": 5.0})
    asyncio.run(live_orders.hedge_at_market(None, fill, MARKETS, key()))
    assert "market_hedge" not in fill["legs"][0]


def test_the_market_hedge_can_be_capped_past_the_price_seen(monkeypatch) -> None:
    sent: list = []

    async def send_kalshi(client, k, ticker, leg, quantity, client_order_id, cushion, fills_delay=0, timing=None):
        sent.append((leg, quantity, cushion))
        return {"status": "partial", "quantity": 2.0, "price": 0.43, "fee": 0.02}
    monkeypatch.setattr(live_orders, "send_kalshi", send_kalshi)
    monkeypatch.setattr(live_orders, "MARKET_HEDGE_CENTS", 3.0)
    fill = hedge_fill({"status": "unfilled", "quantity": 0.0, "price": 0.40}, {"status": "filled", "quantity": 5.0})
    asyncio.run(live_orders.hedge_at_market(None, fill, MARKETS, key(), seen={"Kalshi": 0.40, "Polymarket": 0.45}))
    assert sent == [({"action": "buy", "price": 0.43}, 5.0, 0.0)]  # 3¢ past the 40¢ seen, not 99¢
    kalshi = fill["legs"][0]
    assert (kalshi["status"], kalshi["quantity"], kalshi["market_hedge"]["limit"]) == ("partial", 2.0, 0.43)


def test_market_limits() -> None:
    assert live_orders.market_limit("buy", 0.40, None) == 0.99
    assert live_orders.market_limit("sell", 0.40, None) == 0.01
    assert live_orders.market_limit("sell", 0.40, 5) == 0.35
    assert live_orders.market_limit("buy", 0.97, 5) == 0.99


def test_kalshis_balance_is_read_per_exchange_shard() -> None:
    reply = {"balance_dollars": "30.00", "balance_breakdown": [
        {"exchange_index": 0, "balance": "25.5000"}, {"exchange_index": 2, "balance": "0.4000"},
        {"exchange_index": 3, "balance": "4.1000"}]}
    balance = asyncio.run(live_orders.kalshi_balance(key(), mocked(reply, 200)))
    assert balance["available"] == 30.0 and balance["shards"] == {0: 25.5, 2: 0.4, 3: 4.1}
    assert asyncio.run(live_orders.kalshi_balance(key(), mocked({"balance_dollars": "5"}, 200)))["shards"] is None


def test_a_kalshi_markets_shard_is_read_from_its_market() -> None:
    seen: list = []
    reply = {"markets": [{"ticker": "KXBTC-1", "exchange_index": 2}]}
    assert asyncio.run(live_orders.kalshi_shard(mocked(reply, 200, seen), "KXBTC-1")) == 2
    assert seen[0].url.path == "/trade-api/v2/markets" and seen[0].url.params["tickers"] == "KXBTC-1"
    assert asyncio.run(live_orders.kalshi_shard(mocked({"markets": []}, 200), "KXBTC-1")) is None
    assert asyncio.run(live_orders.kalshi_shard(mocked({}, 500), "KXBTC-1")) is None
