import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app import paper_trading, predictions
from app.paper_trading import Order, PaperTrader, spread_book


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


def test_orders_can_be_cancelled_and_are_cancelled_when_their_game_is_over() -> None:
    trader = PaperTrader()
    a = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 10)
    b = trader.place("Cowboys 1H win", "Kalshi-Polymarket", "buy", -0.10, 10)
    assert trader.cancel(a.id) is a and (a.status, a.reason) == ("cancelled", "user") and trader.cancel(a.id) is None
    assert trader.cancel_game("Cowboys 1H win") == [b] and (b.status, b.reason) == ("cancelled", "game over")
    assert trader.match(snapshot((0.0, 0, 0.01, 999), (0.5, 999, 0.6, 1), "Cowboys win")) == []


def test_a_game_over_cancels_only_that_games_orders() -> None:
    trader = PaperTrader()
    this = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 10, ticker="KX-DEC07-DAL")
    next_game = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 10, ticker="KX-DEC14-DAL")
    assert trader.cancel_game("Cowboys win", "KX-DEC07-DAL") == [this] and next_game.status == "open"


def test_cancel_all() -> None:
    trader = PaperTrader()
    orders = [trader.place(s, "Kalshi-Polymarket", "buy", -0.10, 10) for s in ("Cowboys win", "Lakers win")]
    trader.cancel(orders[0].id)
    assert trader.cancel_all() == [orders[1]] and trader.open_orders() == []


def test_orders_only_fill_on_their_own_game() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.50, 10, ticker="KX-DEC07-DAL")
    crossing = snapshot((0.40, 100, 0.41, 100), (0.30, 100, 0.31, 100), "Cowboys win")
    assert trader.match(crossing, ticker="KX-DEC14-DAL") == [] and order.filled == 0
    assert trader.match(crossing, ticker="KX-DEC07-DAL") and order.filled == 10


def test_restore_rebuilds_the_accounts_from_saved_fills() -> None:
    first = PaperTrader()
    first.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.50, 10, order_id=7)
    first.place("Cowboys win", "Kalshi-Polymarket", "sell", 0.50, 30, order_id=8)  # bid 9¢: rests
    first.match(snapshot((0.40, 100, 0.41, 100), (0.30, 100, 0.31, 100), "Cowboys win"))
    saved_orders = [Order(**vars(o)) for o in first.orders]
    saved_fills = [dict(f, legs=[dict(leg) for leg in f["legs"]]) for f in first.fills]

    again = PaperTrader()
    again.restore(saved_orders, saved_fills)
    assert [o.id for o in again.open_orders()] == [8]
    assert again.accounts == first.accounts and again.total_pnl == first.total_pnl
    assert again.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.1, 1).id == 9  # counts on from the last


def test_live_orders_fills_are_marked_for_sending() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.50, 10, live=True)
    [fill] = trader.match(snapshot((0.40, 100, 0.41, 100), (0.30, 100, 0.31, 100), "Cowboys win"))
    assert fill["live"] and {leg["status"] for leg in fill["legs"]} == {"sending"}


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
    assert poly["fee"] == 1.11  # Polymarket US: 100 x 0.05 x 0.33 x 0.67 = $1.1055, to the cent
    assert fill["fees"] == round(1.21 + 1.11, 6) and fill["fees_known"]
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


def test_spread_steps_pair_up_both_books_level_by_level() -> None:
    kalshi_asks = [(0.30, 50), (0.31, 100)]
    polymarket_bids = [(0.33, 80), (0.32, 200)]
    steps = paper_trading.spread_steps(kalshi_asks, polymarket_bids)
    assert [(round(p, 4), q) for p, q, *_ in steps] == [(-0.03, 50), (-0.02, 30), (-0.01, 70)]
    assert steps[1][2:] == (0.31, 0.33)  # each step keeps both platforms' prices


def test_the_ladders_come_from_both_books_and_stop_at_the_level_count() -> None:
    depth = {"Kalshi": {"bids": [(0.29, 100)], "asks": [(0.30, 50), (0.31, 50)]},
             "Polymarket": {"bids": [(0.33, 50), (0.34, 0.0), (0.32, 100)], "asks": [(0.34, 40), (0.35, 500)]}}
    ladders = paper_trading.spread_ladders(depth, count=2)
    assert ladders["Kalshi-Polymarket"]["asks"] == [(-0.03, 50.0), (-0.01, 50.0)]
    assert ladders["Kalshi-Polymarket"]["bids"] == [(-0.05, 40.0), (-0.06, 60.0)]
    assert ladders["Polymarket-Kalshi"]["asks"] == [(0.05, 40.0), (0.06, 60.0)]


def test_an_order_walks_the_depth_as_far_as_its_limit() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.02, 200)
    depth = {"Kalshi": {"bids": [(0.29, 100)], "asks": [(0.30, 50), (0.31, 100)]},
             "Polymarket": {"bids": [(0.33, 80), (0.32, 200)], "asks": [(0.34, 40)]}}
    fills = trader.match(snapshot((0.29, 100, 0.30, 50), (0.33, 80, 0.34, 40)), depth=depth)
    assert [(round(f["price"], 4), f["quantity"]) for f in fills] == [(-0.03, 50), (-0.02, 30)]  # -1¢ is past the limit
    assert [(leg["platform"], leg["price"]) for leg in fills[1]["legs"]] == [("Kalshi", 0.31), ("Polymarket", 0.33)]
    assert order.filled == 80 and order.status == "open"
    assert trader.accounts["Kalshi"].positions == {"Cowboys win": 80}


def test_reset_cancels_paper_orders_and_forgets_paper_fills_but_keeps_live_ones() -> None:
    trader = paper_trading.PaperTrader()
    trader.place("Seahawks win", "Kalshi-Polymarket", "buy", -0.05, 3, order_id=1)
    live = trader.place("Seahawks win", "Kalshi-Polymarket", "buy", -0.05, 3, order_id=2, live=True)
    trader.fills = [
        {"trade_id": "p", "live": False, "symbol": "Seahawks win", "quantity": 1, "net_pnl": -0.5,
         "legs": [{"platform": "Kalshi", "action": "buy", "price": 0.3, "fee": 0.1}]},
        {"trade_id": "l", "live": True, "symbol": "Seahawks win", "quantity": 1, "net_pnl": -0.25,
         "legs": [{"platform": "Kalshi", "action": "buy", "price": 0.4, "fee": 0.05}]},
    ]
    cancelled = trader.reset()
    assert [o.id for o in cancelled] == [1] and cancelled[0].reason == "reset"
    assert [o.id for o in trader.open_orders()] == [live.id]
    assert [f["trade_id"] for f in trader.fills] == ["l"]
    assert trader.total_pnl == -0.25
    assert round(trader.accounts["Kalshi"].cash, 6) == 999.55
    assert trader.accounts["Polymarket"].cash == 1000


def test_an_open_order_can_be_moved_to_a_new_limit() -> None:
    trader = paper_trading.PaperTrader()
    order = trader.place("Seahawks win", "Kalshi-Polymarket", "buy", -0.05, 3, order_id=1)
    assert trader.amend(1, -0.031234).price == -0.0312
    assert trader.amend(99, 0.1) is None
    trader.cancel(1)
    assert trader.amend(order.id, 0.1) is None  # not open any more


def test_money_added_or_taken_out_moves_the_balance_but_not_the_profit():
    trader = PaperTrader()
    trader.adjust("Kalshi", 500)
    trader.adjust("Polymarket", -250)
    assert trader.accounts["Kalshi"].cash == 1500 and trader.accounts["Kalshi"].start == 1500
    assert trader.accounts["Polymarket"].cash == 750 and trader.accounts["Polymarket"].start == 750
    with pytest.raises(ValueError):
        trader.adjust("Polymarket", -10_000)
    again = PaperTrader()
    again.restore([], [], trader.adjustments)
    assert again.accounts == trader.accounts
    trader.reset()
    assert trader.accounts["Kalshi"].cash == 1000 and not trader.adjustments


def test_the_api_places_a_batch_of_orders_all_or_none(monkeypatch) -> None:
    monkeypatch.delenv("RENDER", raising=False)
    local = FastAPI()
    local.include_router(predictions.router)
    client = TestClient(local)
    monkeypatch.setattr(predictions.broadcaster, "paper", PaperTrader())
    order = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "quantity": 10}
    batch = [{**order, "price": -p / 100} for p in range(10, 21)]  # 10 lots from -10¢ to -20¢
    placed = client.post("/api/predictions/paper/orders/batch", json={"orders": batch})
    assert placed.status_code == 200 and len(placed.json()["placed"]) == 11
    assert sorted(o["price"] for o in placed.json()["orders"]) == sorted(-p / 100 for p in range(10, 21))
    bad = client.post("/api/predictions/paper/orders/batch", json={"orders": [batch[0], {**batch[1], "price": -2}]})
    assert bad.status_code == 422 and len(predictions.broadcaster.paper.open_orders()) == 11  # none of them placed
    assert client.post("/api/predictions/paper/orders/batch", json={"orders": []}).status_code == 422


def test_a_fill_keeps_its_order_s_limit_and_arrival_price_for_slippage():
    trader = PaperTrader()
    snap = snapshot((0.29, 100, 0.30, 100), (0.28, 100, 0.29, 100))
    arrival = paper_trading.touch(snap, "Kalshi-Polymarket", "buy")  # Kalshi ask 0.30 - Poly bid 0.28
    assert arrival == 0.02 and paper_trading.touch(snap, "Kalshi-Polymarket", "sell") == 0.0
    assert paper_trading.touch(None, "Kalshi-Polymarket", "buy") is None
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.03, 5, arrival=arrival)
    fill = trader.match(snap, {"Kalshi": 0.07, "Polymarket": 0.0})[0]
    assert (fill["price"], fill["limit"], fill["arrival"]) == (0.02, 0.03, 0.02) and fill["placed"]


def test_contracts_still_held_keep_needing_prices_after_their_orders_are_done() -> None:
    """So their market keeps streaming (e.g. after a restart) and the P/L can value them."""
    trader = PaperTrader()
    held = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 25, ticker="KX-DAL")
    working = trader.place("Seahawks win", "Kalshi-Polymarket", "buy", -0.50, 10, ticker="KX-SEA")
    trader.match(snapshot((0.20, 300, 0.22, 60), (0.33, 25, 0.34, 40)), ticker="KX-DAL")
    assert held.status == "filled" and trader.holds("Cowboys win") and not trader.has_open("Cowboys win")
    assert trader.needs_prices("Cowboys win") and trader.needs_prices("Seahawks win")
    assert sorted(trader.priced_markets()) == [("Cowboys win", "KX-DAL"), ("Seahawks win", "KX-SEA")]
    trader.cancel(working.id)
    assert not trader.needs_prices("Seahawks win")
    assert trader.priced_markets() == [("Cowboys win", "KX-DAL")]


def test_a_reload_order_works_one_clip_at_a_time_up_to_its_quantity() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 30, clip=10)
    assert order.working() == 10  # only a clip holds money
    deep = snapshot((0.20, 500, 0.22, 500), (0.33, 500, 0.34, 500))  # plenty offered at -11¢
    fills = trader.match(deep)
    assert [f["quantity"] for f in fills] == [10] and order.filled == 10 and order.status == "open"
    assert order.working() == 10  # paper: the next clip goes up on the next prices
    trader.match(deep)
    trader.match(deep)
    assert order.filled == 30 and order.status == "filled" and order.working() == 0
    assert trader.match(deep) == []
    # a part-filled clip keeps working only its rest
    partial = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 30, clip=10)
    trader.match(snapshot((0.20, 500, 0.22, 500), (0.33, 4, 0.34, 500)))
    assert partial.filled == 4 and partial.working() == 6


def test_a_live_reload_order_waits_for_its_legs_and_stops_if_one_does_not_fill() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 30, live=True, clip=10)
    deep = snapshot((0.20, 500, 0.22, 500), (0.33, 500, 0.34, 500))
    [fill] = trader.match(deep)
    assert order.waiting and order.working() == 0 and trader.match(deep) == []  # legs not in yet
    for leg in fill["legs"]:
        leg["status"] = "filled"
    assert trader.confirmed(fill) is None and not order.waiting and order.working() == 10
    [fill] = trader.match(deep)
    fill["legs"][1]["status"] = "partial"
    assert trader.confirmed(fill) is order
    assert order.status == "cancelled" and order.reason == "leg not filled" and order.filled == 20


def test_a_clip_must_fit_the_quantity() -> None:
    with pytest.raises(ValueError):
        paper_trading.check("Kalshi-Polymarket", "buy", -0.1, 10, clip=0)
    assert PaperTrader().place("Cowboys win", "Kalshi-Polymarket", "buy", -0.1, 10, clip=10).clip is None  # all at once


def test_fills_are_whole_contracts_even_when_a_book_shows_part_ones() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 10)
    fills = trader.match(snapshot((0.20, 300, 0.22, 300), (0.33, 6.37, 0.34, 40)))  # 6.37 on Polymarket's bid
    assert fills[0]["quantity"] == 6 and order.filled == 6


def test_orders_are_whole_contracts() -> None:
    with pytest.raises(ValueError, match="whole"):
        PaperTrader().place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 2.5)


def test_a_finished_market_pays_yes_a_dollar_and_no_nothing() -> None:
    long, short = paper_trading.Account(cash=0), paper_trading.Account(cash=0)
    long.positions["Cowboys win"], short.positions["Cowboys win"] = 10, -10
    assert long.settle("Cowboys win", 1.0) == 10 and long.cash == 10 and long.positions == {}
    assert short.settle("Cowboys win", 1.0) == -10 and short.cash == 0  # NO pays nothing when YES wins
    short.positions["Cowboys win"] = -10
    assert short.settle("Cowboys win", 0.0) == -10 and short.cash == 10
    assert long.settle("Cowboys win", 1.0) is None  # nothing held


def test_settling_closes_both_platforms_positions_and_is_replayed_after_a_restart() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 100, ticker="KX-DAL")
    fills = trader.match(snapshot((0.20, 300, 0.22, 60), (0.33, 25, 0.34, 40)))  # 25 YES on Kalshi, 25 NO on Polymarket
    assert fills[0]["ticker"] == "KX-DAL" and trader.held_markets() == {"KX-DAL": "Cowboys win"}
    cash = {name: a.cash for name, a in trader.accounts.items()}
    settlement = trader.settle("Cowboys win", "KX-DAL", 1.0)
    assert settlement["contracts"] == {"Kalshi": 25, "Polymarket": -25}
    assert trader.accounts["Kalshi"].cash == pytest.approx(cash["Kalshi"] + 25)  # YES paid out
    assert trader.accounts["Polymarket"].cash == pytest.approx(cash["Polymarket"])  # NO lost
    assert not trader.holds("Cowboys win") and trader.held_markets() == {}
    assert trader.settle("Cowboys win", "KX-DAL", 1.0) is None  # only once
    settled = {name: a.cash for name, a in trader.accounts.items()}

    restarted = PaperTrader()
    restarted.restore([], fills, [], [{k: settlement[k] for k in ("symbol", "ticker", "value", "at")}])
    assert {name: a.cash for name, a in restarted.accounts.items()} == pytest.approx(settled)
    assert not restarted.holds("Cowboys win") and restarted.state()["settlements"][0]["value"] == 1.0


def test_a_reset_forgets_the_settlements() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.10, 100, ticker="KX-DAL")
    trader.match(snapshot((0.20, 300, 0.22, 60), (0.33, 25, 0.34, 40)))
    trader.settle("Cowboys win", "KX-DAL", 0.0)
    trader.reset()
    assert trader.settlements == [] and trader.accounts["Kalshi"].cash == paper_trading.STARTING_BALANCE


def test_held_markets_that_kalshi_has_finalized_are_settled(monkeypatch) -> None:
    import asyncio
    import httpx
    from app import order_store
    trader = PaperTrader()
    for symbol, ticker in (("Cowboys win", "KX-DAL"), ("Lakers win", "KX-LAL"), ("Bears win", "KX-CHI")):
        trader.place(symbol, "Kalshi-Polymarket", "buy", -0.10, 100, ticker=ticker)
        trader.match(snapshot((0.20, 300, 0.22, 60), (0.33, 25, 0.34, 40), symbol))
    source = predictions.GameBroadcaster()
    source.paper = trader
    monkeypatch.setattr(source, "publish_paper", lambda: None)
    saved: list = []
    monkeypatch.setattr(order_store, "record_settlements", lambda s: saved.extend(s))

    def handle(request: httpx.Request) -> httpx.Response:
        assert set(request.url.params["tickers"].split(",")) == {"KX-DAL", "KX-LAL", "KX-CHI"}
        return httpx.Response(200, json={"markets": [
            {"ticker": "KX-DAL", "status": "finalized", "result": "no"},
            {"ticker": "KX-LAL", "status": "active", "result": ""},  # still trading
            {"ticker": "KX-CHI", "status": "closed", "result": ""}]})  # over, result not out yet

    asyncio.run(source.settle_finished(httpx.AsyncClient(transport=httpx.MockTransport(handle))))
    assert [(s["symbol"], s["value"]) for s in saved] == [("Cowboys win", 0.0)]
    assert not trader.holds("Cowboys win") and trader.holds("Lakers win") and trader.holds("Bears win")


def test_a_live_order_keeps_no_simulated_delay() -> None:
    trader = PaperTrader()
    assert trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.0, 1, delay_ms=250).delay_ms == 250
    assert trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.0, 1, live=True, delay_ms=250).delay_ms is None


def test_a_live_fill_counts_only_what_both_platforms_filled() -> None:
    from app.paper_trading import actual
    leg = lambda platform, action, status, quantity, fee: {"platform": platform, "action": action, "price": 0.5,
                                                          "fee": fee, "status": status, "quantity": quantity}
    fill = {"live": True, "quantity": 10.0, "gross_pnl": 0.5, "fees": 0.4, "net_pnl": 0.1,
            "legs": [leg("Kalshi", "buy", "failed", 0.0, 0.2), leg("Polymarket", "sell", "unfilled", 0.0, 0.2)]}
    none = actual(fill)
    assert none["quantity"] == 0 and none["matched_quantity"] == 10 and none["net_pnl"] == 0 and none["fees"] == 0
    # each leg's fee is what its platform charged on what it filled; its price, what it filled at
    half = actual({**fill, "legs": [{**leg("Kalshi", "buy", "partial", 5.0, 0.1), "price": 0.45}, leg("Polymarket", "sell", "filled", 10.0, 0.2)]})
    assert half["quantity"] == 5 and half["gross_pnl"] == 0.25 and half["fees"] == 0.3 and half["net_pnl"] == -0.05
    assert [l["quantity"] for l in half["legs"]] == [5.0, 10.0]  # the Polymarket leg's other 5 are held, unhedged
    sending = {**fill, "legs": [leg("Kalshi", "buy", "sending", 0.0, 0.2), leg("Polymarket", "sell", "sending", 0.0, 0.2)]}
    assert actual(sending) is sending  # not answered yet: as matched
    paper = {**fill, "live": False}
    assert actual(paper) is paper


def test_a_live_fills_pnl_is_what_the_legs_really_filled_at() -> None:
    """The paper book matched at a 5¢ spread, but the live legs filled at 34¢ both ways: no profit, fees lost."""
    from app.paper_trading import actual
    fill = {"live": True, "quantity": 1.0, "gross_pnl": 0.08, "fees": 0.0258, "net_pnl": 0.0542, "legs": [
        {"platform": "Kalshi", "action": "sell", "price": 0.34, "fee": 0.0158, "status": "filled", "quantity": 1.0},
        {"platform": "Polymarket", "action": "buy", "price": 0.34, "fee": 0.02, "status": "filled", "quantity": 1.0}]}
    real = actual(fill)
    assert (real["gross_pnl"], real["fees"], real["net_pnl"]) == (0.0, 0.0358, -0.0358)
    assert real["expected_net_pnl"] == 0.0542
    one_sided = actual({**fill, "legs": [fill["legs"][0], {**fill["legs"][1], "status": "unfilled", "quantity": 0.0}]})
    assert (one_sided["quantity"], one_sided["gross_pnl"], one_sided["net_pnl"]) == (0.0, 0.0, -0.0158)  # Kalshi's fee was paid
