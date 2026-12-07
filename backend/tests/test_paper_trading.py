import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import paper_trading, predictions
from app.paper_trading import PaperTrader, spread_book


def snapshot(kalshi: tuple, polymarket: tuple, symbol: str = "Cowboys win") -> dict:
    """Each platform as (bid, bid size, ask, ask size)."""
    def side(name, q):
        return {"exchange": name, "bid": str(q[0]), "bid_quantity": str(q[1]), "ask": str(q[2]), "ask_quantity": str(q[3])}
    return {"symbol": symbol, "exchanges": [side("Kalshi", kalshi), side("Polymarket", polymarket)]}


def test_the_two_spread_books_mirror_each_other() -> None:
    s = snapshot((0.29, 300, 0.30, 50), (0.33, 80, 0.34, 40))
    assert spread_book(s, "Kalshi-Polymarket") == {"bid": -0.05, "bid_quantity": 40, "ask": -0.03, "ask_quantity": 50}
    assert spread_book(s, "Polymarket-Kalshi") == {"bid": 0.03, "bid_quantity": 50, "ask": 0.05, "ask_quantity": 40}
    one_sided = snapshot((0.29, 300, 0.30, 50), (0.33, 80, 0.34, 40))
    one_sided["exchanges"][1]["ask"] = None
    assert spread_book(one_sided, "Kalshi-Polymarket")["bid"] is None


def test_a_buy_fills_once_the_ask_reaches_its_limit_for_what_both_legs_offer() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 100)
    assert trader.match(snapshot((0.29, 300, 0.30, 50), (0.33, 80, 0.34, 40))) == []  # ask is -3¢: not yet
    fills = trader.match(snapshot((0.20, 300, 0.22, 60), (0.33, 25, 0.34, 40)))  # ask is 22 - 33 = -11¢
    assert len(fills) == 1 and fills[0]["price"] == -0.11 and fills[0]["quantity"] == 25  # Polymarket's bid size
    assert [(leg["platform"], leg["action"], leg["price"]) for leg in fills[0]["legs"]] == [
        ("Kalshi", "buy", 0.22), ("Polymarket", "sell", 0.33)]
    assert order.filled == 25 and order.status == "open"
    trader.match(snapshot((0.20, 300, 0.22, 500), (0.33, 500, 0.34, 40)))
    assert order.filled == 100 and order.status == "filled"


def test_a_sell_fills_on_the_bid_and_orders_share_what_is_offered() -> None:
    trader = PaperTrader()
    first = trader.place("Cowboys win", "Polymarket-Kalshi", "sell", 0.05, 30)
    second = trader.place("Cowboys win", "Polymarket-Kalshi", "sell", 0.04, 30)
    trader.match(snapshot((0.25, 300, 0.27, 40), (0.33, 50, 0.34, 40)))  # bid is 33 - 27 = 6¢, 40 offered
    assert (first.filled, second.filled) == (30, 10)  # oldest first
    leg = trader.fills[0]["legs"][0]
    assert (leg["platform"], leg["action"], leg["price"]) == ("Polymarket", "sell", 0.33)


def test_orders_can_be_cancelled_and_expire_with_their_contract() -> None:
    trader = PaperTrader()
    a = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 10)
    b = trader.place("Cowboys 1H win", "Kalshi-Polymarket", "buy", -0.10, 10)
    assert trader.cancel(a.id) is a and a.status == "cancelled" and trader.cancel(a.id) is None
    assert trader.expire("Cowboys 1H win") and b.status == "expired"
    assert trader.match(snapshot((0.0, 0, 0.01, 999), (0.5, 999, 0.6, 1), "Cowboys win")) == []


def test_bad_orders_are_refused() -> None:
    trader = PaperTrader()
    for args in [("Kalshi", "buy", 0.1, 1), ("Kalshi-Polymarket", "hold", 0.1, 1),
                 ("Kalshi-Polymarket", "buy", 2, 1), ("Kalshi-Polymarket", "buy", 0.1, 0)]:
        try:
            trader.place("Cowboys win", *args)
        except ValueError:
            continue
        raise AssertionError(f"accepted {args}")


def test_the_api_places_and_cancels_only_on_a_local_server(monkeypatch) -> None:
    monkeypatch.delenv("RENDER", raising=False)
    local = FastAPI()
    local.include_router(predictions.router)
    client = TestClient(local)
    monkeypatch.setattr(predictions.broadcaster, "paper", PaperTrader())
    body = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "price": -0.1, "quantity": 5}
    placed = client.post("/api/predictions/paper/orders", json=body)
    assert placed.status_code == 200 and placed.json()["orders"][0]["status"] == "open"
    assert client.post("/api/predictions/paper/orders", json={**body, "side": "hold"}).status_code == 422
    order_id = placed.json()["placed"]
    assert client.delete(f"/api/predictions/paper/orders/{order_id}").json()["orders"][0]["status"] == "cancelled"
    assert client.delete(f"/api/predictions/paper/orders/{order_id}").status_code == 404

    monkeypatch.setenv("RENDER", "true")
    assert not paper_trading.enabled()
    assert client.post("/api/predictions/paper/orders", json=body).status_code == 404


def test_a_fill_records_each_legs_fee_and_its_pnl() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 100)
    rates = {"Kalshi": 0.07, "Polymarket": 0.05}
    [fill] = trader.match(snapshot((0.20, 300, 0.22, 500), (0.33, 500, 0.34, 40)), rates)
    kalshi, poly = fill["legs"]
    assert kalshi["fee"] == 1.21  # 0.07 x 0.22 x 0.78 = 1.2012¢ a contract, rounded up to 1.21¢, x 100
    assert poly["fee"] == round(100 * 0.05 * 0.33 * 0.67, 6)  # 1.1055
    assert fill["fees"] == round(1.21 + 1.1055, 6) and fill["fees_known"]
    assert fill["gross_pnl"] == 11.0  # sold at 33¢, bought at 22¢: 11¢ x 100 whoever wins
    assert fill["net_pnl"] == round(11.0 - fill["fees"], 6) and fill["total_pnl"] == fill["net_pnl"]
    trader.place("Cowboys win", "Kalshi-Polymarket", "sell", -0.20, 10)
    [second] = trader.match(snapshot((0.20, 300, 0.22, 500), (0.33, 500, 0.34, 40)), {"Kalshi": None, "Polymarket": 0.05})
    assert second["legs"][0]["fee"] is None and not second["fees_known"]
    assert second["total_pnl"] == round(fill["net_pnl"] + second["net_pnl"], 6)


def test_each_platform_has_a_paper_account() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.5, 10)
    trader.match(snapshot((0.20, 300, 0.22, 500), (0.33, 500, 0.34, 40)), {"Kalshi": 0.0, "Polymarket": 0.0})
    kalshi, poly = trader.accounts["Kalshi"], trader.accounts["Polymarket"]
    assert kalshi.positions == {"Cowboys win": 10} and kalshi.cash == pytest.approx(997.8)  # 10 YES at 22¢
    assert poly.positions == {"Cowboys win": -10} and poly.cash == pytest.approx(993.3)  # 10 NO at 67¢
    # Selling the spread back closes both positions.
    trader.place("Cowboys win", "Kalshi-Polymarket", "sell", -0.5, 10)
    trader.match(snapshot((0.25, 300, 0.27, 500), (0.30, 500, 0.31, 40)), {"Kalshi": 0.0, "Polymarket": 0.0})
    assert kalshi.positions == {} and poly.positions == {}
    assert kalshi.cash == pytest.approx(1000.3) and poly.cash == pytest.approx(1000.2)  # +3¢ and +2¢ a contract
    state = trader.state()
    assert state["accounts"]["Kalshi"]["start"] == 1000 and "total_pnl" in state
