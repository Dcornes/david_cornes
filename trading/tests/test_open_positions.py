"""Open positions (a leg filled beyond the other): found, and marked for the page (OrderFlow.position_marks)."""

import asyncio
import copy
from types import SimpleNamespace

import httpx

from trading import paper_trading
from trading.order_flow import OrderFlow

from test_manual_hedge import miami


def snapshot(symbol: str) -> dict:
    return {"symbol": symbol, "exchanges": [
        {"exchange": "Kalshi", "bid": "0.45", "bid_quantity": "10", "ask": "0.46", "ask_quantity": "10"},
        {"exchange": "Polymarket", "bid": "0.50", "bid_quantity": "10", "ask": "0.52", "ask_quantity": "10"}]}


def hedged() -> dict:
    fill = miami()
    paper_trading.record_hedge(fill, "Kalshi", 3, 0.51, 0.06)
    return fill


def test_a_one_sided_live_trade_is_an_open_position_and_a_hedged_one_isnt() -> None:
    assert paper_trading.open_position(miami())  # sold 3 on Polymarket, Kalshi filled nothing
    assert not paper_trading.open_position(hedged())
    sending = copy.deepcopy(miami())
    sending["legs"][0]["status"] = "sending"
    assert not paper_trading.open_position(sending)
    assert not paper_trading.open_position({"settlement": True, "symbol": "x", "legs": []})


def flow(**extra) -> SimpleNamespace:
    return SimpleNamespace(paper=SimpleNamespace(fills=[miami(), hedged() | {"symbol": "Other win"}]),
                           results={}, latest={}, last_quotes={}, **extra)


def test_marks_carry_the_prices_now_or_the_last_seen_and_the_result() -> None:
    state = flow()
    state.latest["Miami (FL) win"] = snapshot("Miami (FL) win")
    marks = OrderFlow.position_marks(state)
    assert marks == {"Miami (FL) win": {"quotes": {"Kalshi": {"bid": 0.45, "ask": 0.46}, "Polymarket": {"bid": 0.5, "ask": 0.52}}}}
    state = flow()  # off show: the last prices seen, and its result once it finished
    state.last_quotes["Miami (FL) win"] = {"Polymarket": {"bid": 0.6, "ask": 0.61}}
    state.results["Miami (FL) win"] = 0.0
    assert OrderFlow.position_marks(state) == {"Miami (FL) win": {"result": 0.0, "quotes": {"Polymarket": {"bid": 0.6, "ask": 0.61}}}}


def test_a_live_open_positions_market_result_is_read_from_kalshi() -> None:
    fill = miami() | {"ticker": "KX-MIA"}
    published = []
    state = SimpleNamespace(paper=SimpleNamespace(fills=[fill], held_markets=lambda: {}), results={},
                            instruments=lambda: {}, publish_paper=lambda: published.append(1))

    def handle(request: httpx.Request) -> httpx.Response:
        assert request.url.params["tickers"] == "KX-MIA"
        return httpx.Response(200, json={"markets": [{"ticker": "KX-MIA", "status": "finalized", "result": "no"}]})

    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handle)) as client:
            await OrderFlow.settle_finished(state, client)

    asyncio.run(run())
    assert state.results == {"Miami (FL) win": 0.0} and published == [1]
