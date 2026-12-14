"""Outright orders from the outright ladder (trading/outright.py), against mocked exchanges."""

import asyncio
import json

import httpx
import pytest

from app import db
from trading import common, live_orders, order_sender, order_store, outright, polymarket_us

from test_live_orders import key
from test_manual_hedge import miami


class FakeExchanges:
    """Kalshi's and Polymarket US's order endpoints, as the tests set them."""

    def __init__(self) -> None:
        self.kalshi_reply: dict = {"order_id": "k-1", "fill_count": "0.00"}
        self.pm_reply: dict = {"id": "p-1", "executions": []}
        self.pm_order: dict = {"id": "p-1", "state": "ORDER_STATE_NEW", "cumQuantity": "0", "leavesQuantity": "5"}
        self.kalshi_fills: list[dict] = []
        self.kalshi_resting: list[str] = []
        self.seen: list[httpx.Request] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        path = request.url.path
        if "kalshi" in request.url.host:
            if path.endswith("/portfolio/positions"):
                return httpx.Response(200, json={"market_positions": []})
            if path.endswith("/portfolio/fills"):
                return httpx.Response(200, json={"fills": self.kalshi_fills})
            if path.endswith("/portfolio/orders") and request.method == "GET":
                return httpx.Response(200, json={"orders": [{"order_id": i} for i in self.kalshi_resting]})
            if request.method == "DELETE":
                return httpx.Response(200, json={})
            return httpx.Response(201, json=self.kalshi_reply)
        if path.endswith("/cancel"):
            return httpx.Response(200, json={})
        if request.method == "GET" and "/order/" in path:
            return httpx.Response(200, json={"order": self.pm_order})
        if request.method == "GET":
            return httpx.Response(200, json={"positions": {}})
        return httpx.Response(200, json=self.pm_reply)

    def sent(self, platform: str) -> list[dict]:
        return [json.loads(r.content) for r in self.seen
                if r.method == "POST" and ("kalshi" in r.url.host) == (platform == "Kalshi") and r.content]


class Signer:
    def signed(self, method: str, path: str) -> dict:
        return {}


class Rester:
    def __init__(self) -> None:
        self.hedged: list[tuple[str, float]] = []

    def hand_hedged(self, symbol: str, quantity: float) -> None:
        self.hedged.append((symbol, quantity))


class Paper:
    def __init__(self, fills: list[dict]) -> None:
        self.fills = fills


class Broadcaster:
    def __init__(self, live: bool = True, fills: list[dict] | None = None) -> None:
        self.live = live
        self.paper = Paper(fills or [])
        self.rester = Rester()
        self.published = 0

    def live_status(self) -> dict:
        return {"on": self.live}

    def instruments(self) -> dict:
        return {"Miami (FL) win": {"Kalshi": "KX-MIA", "Polymarket": "cfb-mia", "polymarket_is_yes": False}}

    def publish_paper(self) -> None:
        self.published += 1


@pytest.fixture
def exchanges(monkeypatch):
    fake = FakeExchanges()
    monkeypatch.setattr(common, "kalshi_key", key)
    monkeypatch.setattr(live_orders, "blockers", lambda key: [])
    monkeypatch.setattr(live_orders, "FILLS_DELAY", 0)
    monkeypatch.setattr(polymarket_us, "key", lambda: Signer())
    monkeypatch.setattr(db, "engine", lambda: None)
    monkeypatch.setattr(order_store, "save", lambda *a, **k: None)
    monkeypatch.setattr(outright, "watch", lambda bcast: None)

    async def run(work):
        async with httpx.AsyncClient(transport=httpx.MockTransport(fake.handle)) as client:
            return await work(client)

    monkeypatch.setattr(order_sender.SENDER, "run", run)
    return fake


def test_a_kalshi_limit_order_rests_good_till_cancelled(exchanges) -> None:
    order = asyncio.run(outright.send(Broadcaster(), "Miami (FL) win", "Kalshi", "buy", 5, 0.42))
    sent = exchanges.sent("Kalshi")[0]
    assert (sent["ticker"], sent["side"], sent["count"], sent["price"], sent["time_in_force"]) == (
        "KX-MIA", "bid", "5.00", "0.4200", "good_till_canceled")
    assert (order["status"], order["order_id"], order["filled"], order["trade_id"]) == ("resting", "k-1", 0, None)


def test_a_polymarket_order_is_in_the_markets_yes_terms(exchanges) -> None:
    # Miami is Polymarket's NO: buying Miami at 0.42 sells YES at 0.58
    order = asyncio.run(outright.send(Broadcaster(), "Miami (FL) win", "Polymarket", "buy", 5, 0.42))
    sent = exchanges.sent("Polymarket")[0]
    assert (sent["marketSlug"], sent["price"]["value"], sent["intent"], sent["tif"], sent["quantity"]) == (
        "cfb-mia", "0.5800", "ORDER_INTENT_SELL_LONG", "TIME_IN_FORCE_GOOD_TILL_CANCEL", 5)
    assert "participateDontInitiate" not in sent  # it may take what's there
    assert (order["status"], order["order_id"]) == ("resting", "p-1")


class PaperBroadcaster(Broadcaster):
    """Live trading off, with each platform's book on show (the contract's terms)."""

    def __init__(self) -> None:
        super().__init__(live=False)
        self.books = {"Kalshi": {"bids": [[0.40, 10.0]], "asks": [[0.42, 3.0], [0.43, 4.0], [0.45, 50.0]]},
                      "Polymarket": {"bids": [[0.41, 6.0]], "asks": [[0.44, 8.0]]}}

    def depth(self, symbol: str, count: int) -> dict:
        return {p: {k: v[:count] for k, v in b.items()} for p, b in self.books.items()}

    def fee_rates(self, symbol: str) -> dict:
        return {"Kalshi": 0.07, "Polymarket": 0.05}


def test_with_live_trading_off_an_outright_order_is_paper_nothing_sent(exchanges) -> None:
    bcast = PaperBroadcaster()
    order = asyncio.run(outright.send(bcast, "Miami (FL) win", "Kalshi", "buy", 10, 0.43))
    assert exchanges.seen == []
    # takes 3 at 42¢ and 4 at 43¢ (45¢ is past its limit); 3 rest at 43¢
    assert (order["paper"], order["status"], order["filled"], order["order_id"][:6]) == (True, "resting", 7, "paper-")
    assert order["avg_price"] == pytest.approx((3 * 0.42 + 4 * 0.43) / 7)
    assert order["fees"] == pytest.approx(0.0171 * 3 + 0.0172 * 4)  # Kalshi's taker fee, 7% of p(1 - p) rounded up a contract
    bcast.books["Kalshi"]["asks"] = [[0.44, 9.0]]
    asyncio.run(outright.sync(bcast, order))
    assert order["status"] == "resting"  # the asks haven't come to 43¢
    bcast.books["Kalshi"]["asks"] = [[0.43, 9.0]]
    asyncio.run(outright.sync(bcast, order))
    assert (order["status"], order["filled"]) == ("filled", 10)
    assert order["avg_price"] == pytest.approx((3 * 0.42 + 7 * 0.43) / 10)


def test_a_paper_sell_takes_the_bids_and_a_paper_order_cancels_without_a_platform(exchanges) -> None:
    bcast = PaperBroadcaster()
    order = asyncio.run(outright.send(bcast, "Miami (FL) win", "Polymarket", "sell", 8, 0.41))
    assert (order["status"], order["filled"], order["avg_price"]) == ("resting", 6, 0.41)
    asyncio.run(outright.cancel(bcast, order))
    assert order["status"] == "cancelled" and exchanges.seen == []


@pytest.mark.parametrize("platform, action, quantity, price, why", [
    ("Kraken", "buy", 1, 0.5, "platform"), ("Kalshi", "hold", 1, 0.5, "side"), ("Kalshi", "buy", 0, 0.5, "quantity"),
    ("Kalshi", "buy", 1.5, 0.5, "quantity"), ("Kalshi", "buy", 1, 1.0, "price"), ("Kalshi", "buy", 1, 0.425, "price")])
def test_an_order_that_doesnt_fit_isnt_sent(exchanges, platform, action, quantity, price, why) -> None:
    with pytest.raises(ValueError, match=why):
        asyncio.run(outright.send(Broadcaster(), "Miami (FL) win", platform, action, quantity, price))
    assert exchanges.seen == []


def test_the_short_legs_side_and_size_is_the_trades_hedge_and_its_fill_is_recorded(exchanges) -> None:
    exchanges.kalshi_reply = {"order_id": "k-2", "fill_count": "3.00", "average_fill_price": "0.5100", "average_fee_paid": "0.0200"}
    fill = miami()  # Kalshi's buy of 3 came back unfilled
    bcast = Broadcaster(fills=[fill])
    order = asyncio.run(outright.send(bcast, "Miami (FL) win", "Kalshi", "buy", 3, 0.52, trade_id="t1"))
    assert (order["status"], order["trade_id"], order["filled"]) == ("filled", "t1", 3)
    leg = fill["legs"][0]
    assert (leg["status"], leg["quantity"], leg["price"]) == ("filled", 3, 0.51)
    assert bcast.rester.hedged == [("Miami (FL) win", 3)]
    assert bcast.published == 1


@pytest.mark.parametrize("platform, action, quantity", [("Kalshi", "sell", 3), ("Kalshi", "buy", 4), ("Polymarket", "buy", 3)])
def test_any_other_order_from_the_trade_is_an_outright_trade_of_its_own(exchanges, platform, action, quantity) -> None:
    exchanges.kalshi_reply = {"order_id": "k-3", "fill_count": f"{quantity:.2f}", "average_fill_price": "0.5100"}
    fill = miami()
    order = asyncio.run(outright.send(Broadcaster(fills=[fill]), "Miami (FL) win", platform, action, quantity, 0.52, trade_id="t1"))
    assert order["trade_id"] is None
    assert fill["legs"][0]["status"] == "unfilled"


def test_a_resting_hedge_records_its_later_fills_on_the_trade(exchanges) -> None:
    fill = miami()
    bcast = Broadcaster(fills=[fill])
    order = asyncio.run(outright.send(bcast, "Miami (FL) win", "Polymarket", "sell", 2, 0.60))  # not a hedge: Polymarket's filled
    assert order["trade_id"] is None
    exchanges.kalshi_reply = {"order_id": "k-4", "fill_count": "0.00"}
    order = asyncio.run(outright.send(bcast, "Miami (FL) win", "Kalshi", "buy", 3, 0.50, trade_id="t1"))
    assert (order["status"], order["trade_id"]) == ("resting", "t1")
    exchanges.kalshi_resting = ["k-4"]
    exchanges.kalshi_fills = [{"fill_id": "f1", "order_id": "k-4", "outcome_side": "yes", "yes_price_dollars": "0.5000",
                               "count_fp": "2.00", "fee_cost": "0.0300"}]
    asyncio.run(outright.sync(bcast, order))
    assert (order["status"], order["filled"]) == ("resting", 2)
    assert (fill["legs"][0]["status"], fill["legs"][0]["quantity"]) == ("partial", 2)
    exchanges.kalshi_resting = []
    asyncio.run(outright.cancel(bcast, order))
    assert order["status"] == "cancelled"
    assert fill["legs"][0]["quantity"] == 2  # what filled stays


def test_a_polymarket_order_reads_its_fills_and_ends_when_done(exchanges) -> None:
    order = asyncio.run(outright.send(Broadcaster(), "Miami (FL) win", "Polymarket", "buy", 5, 0.42))
    exchanges.pm_order = {"id": "p-1", "state": "ORDER_STATE_FILLED", "cumQuantity": "5", "leavesQuantity": "0"}
    asyncio.run(outright.sync(Broadcaster(), order))
    assert (order["status"], order["filled"], order["avg_price"]) == ("filled", 5, pytest.approx(0.42))
