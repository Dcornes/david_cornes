"""Live orders, against a mocked Kalshi: nothing here reaches a real exchange."""

import asyncio
import json

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import ed25519
from cryptography.hazmat.primitives import serialization
from prediction_markets import kalshi_ws

from app import live_orders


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
    assert balance == {"available": 123.45, "portfolio_value": 150.0, "at": 1765100000000, "error": None}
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
