import asyncio
from fastapi import FastAPI
from fastapi.testclient import TestClient

from trading import auto_trader, broadcaster as bc, common, live_orders, order_store, paper_trading, routes
from trading.paper_trading import PaperTrader


def snapshot(kalshi: tuple, polymarket: tuple) -> dict:
    def side(name, q):
        return {"exchange": name, "bid": str(q[0]), "bid_quantity": str(q[1]), "ask": str(q[2]), "ask_quantity": str(q[3])}
    return {"symbol": "Cowboys win", "exchanges": [side("Kalshi", kalshi), side("Polymarket", polymarket)]}


def test_rows_join_trades_to_orders_and_legs_to_trades() -> None:
    trader = PaperTrader()
    order = trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.05, 10, order_id=41)
    fills = trader.match(snapshot((0.29, 100, 0.30, 100), (0.28, 100, 0.29, 100)), {"Kalshi": 0.07, "Polymarket": None})
    orders, trades, legs = order_store.rows([order], fills, {"Cowboys win": {"Kalshi": "KX-DAL", "Polymarket": "123"}})
    assert orders[0]["id"] == 41 and orders[0]["status"] == "filled" and orders[0]["live"] is False
    assert trades[0]["client_order_id"] == 41 and trades[0]["live"] is False and len(trades[0]["trade_id"]) == 36
    assert [(platform, row["instrument"], row["action"], row["price"], row["trade_id"] == trades[0]["trade_id"])
            for platform, row in legs] == [("Kalshi", "KX-DAL", "buy", 0.30, True), ("Polymarket", "123", "sell", 0.28, True)]
    assert legs[1][1]["fee"] is None  # Polymarket's rate wasn't known
    assert all(row["exchange_order_id"] is None and row["exchange_trade_ids"] is None and row["status"] == "paper"
               for _, row in legs)  # paper: nothing sent


def test_orders_take_their_id_from_the_database_and_are_saved(monkeypatch) -> None:
    monkeypatch.delenv("RENDER", raising=False)
    saved: list = []
    monkeypatch.setattr(order_store, "order_ids", lambda count: [1007] * count)
    monkeypatch.setattr(order_store, "save", lambda orders, fills=(), instruments=None: saved.append(
        ([(o.id, o.status) for o in orders], len(fills))))
    monkeypatch.setattr(bc.broadcaster, "paper", PaperTrader())
    local = FastAPI()
    local.include_router(routes.router)
    client = TestClient(local)
    body = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "price": -0.1, "quantity": 5}
    assert client.post("/api/predictions/paper/orders", json=body).json()["placed"] == 1007
    client.delete("/api/predictions/paper/orders/1007")
    assert saved == [([(1007, "open")], 0), ([(1007, "cancelled")], 0)]


def test_an_order_is_refused_when_the_database_cant_give_an_id(monkeypatch) -> None:
    monkeypatch.delenv("RENDER", raising=False)

    def broken(count):
        raise OSError("database asleep")

    monkeypatch.setattr(order_store, "next_order_ids", broken)
    monkeypatch.setattr(order_store, "_ids", [])
    local = FastAPI()
    local.include_router(routes.router)
    body = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "price": -0.1, "quantity": 5}
    assert TestClient(local).post("/api/predictions/paper/orders", json=body).status_code == 503


def test_nothing_is_saved_without_a_database(monkeypatch) -> None:
    monkeypatch.setattr(order_store, "enabled", lambda: False)
    assert order_store.next_order_ids(3) is None and order_store.order_ids(2) == [None, None]
    order_store.save([PaperTrader().place("Cowboys win", "Kalshi-Polymarket", "buy", 0.0, 1)])  # no error, no write


def test_saved_orders_and_fills_read_back_as_they_were() -> None:
    trader = PaperTrader()
    trader.place("Cowboys win", "Polymarket-Kalshi", "buy", 0.05, 10, order_id=41, ticker="KX-DAL", delay_ms=250)
    rest = trader.place("Cowboys win", "Kalshi-Polymarket", "sell", 0.50, 5, order_id=42, ticker="KX-DAL")
    fills = trader.match(snapshot((0.29, 100, 0.30, 100), (0.28, 100, 0.29, 100)), {"Kalshi": 0.07, "Polymarket": 0.0})
    kalshi_leg = next(leg for leg in fills[0]["legs"] if leg["platform"] == "Kalshi")
    assert (kalshi_leg["best_price"], kalshi_leg["best_quantity"], kalshi_leg["position"]) == (0.29, 100, -10)  # sold YES at the best bid
    order_rows, trade_rows, leg_rows = order_store.rows(trader.orders, fills, {})
    # As the database gives them back: tuples in the SELECTs' column order.
    orders = [order_store.to_order((o["id"], o["symbol"], o["book"], o["side"], o["price"], o["quantity"], o["filled"],
                                    o["status"], o["placed"], o["live"], o["ticker"], o["reason"], o["arrival"],
                                    o["clip"], o["auto"], o["delay_ms"], o["strategy"], o["group"])) for o in order_rows]
    legs: dict = {}
    for platform, r in reversed(leg_rows):
        legs.setdefault(r["trade_id"], []).append(order_store.to_leg(platform, (
            r["trade_id"], r["action"], r["price"], r["quantity"], r["fee"], r["status"], r["message"],
            r["limit_price"], r["exchange_order_id"], r["exchange_trade_ids"], r["best_price"], r["best_quantity"],
            r["position"], r["latency_ms"])))
    back = [order_store.to_fill((t["trade_id"], t["client_order_id"], t["live"], t["symbol"], t["book"], t["side"],
                                 t["price"], t["quantity"], t["fees"], t["fees_known"], t["gross_pnl"], t["net_pnl"], t["at"],
                                 t["limit"], t["arrival"], t["placed"], False, "KX-DAL", t["delay_ms"]),
                                legs) for t in trade_rows]
    assert [vars(o) for o in orders] == [vars(o) for o in trader.orders] and orders[1].id == rest.id
    assert fills[0]["delay_ms"] == 250 and back[0]["delay_ms"] == 250  # how long the page held it back
    assert back == [{k: v for k, v in f.items() if k != "total_pnl"} for f in fills]  # legs in the book's order too

    again = PaperTrader()
    again.restore(orders, back)
    assert again.accounts == trader.accounts and [o.id for o in again.open_orders()] == [42]


def local_client(monkeypatch, trader: PaperTrader) -> TestClient:
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(bc.broadcaster, "paper", trader)
    local = FastAPI()
    local.include_router(routes.router)
    return TestClient(local)


def test_cancel_all_cancels_every_working_order_and_saves_them(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(order_store, "save", lambda orders, fills=(), instruments=None: saved.append(
        [(o.id, o.status, o.reason) for o in orders]))
    trader = PaperTrader()
    for i, symbol in enumerate(("Cowboys win", "Lakers win")):
        trader.place(symbol, "Kalshi-Polymarket", "buy", -0.1, 5, order_id=i + 1)
    body = local_client(monkeypatch, trader).delete("/api/predictions/paper/orders").json()
    assert body["cancelled"] == [1, 2] and saved == [[(1, "cancelled", "user"), (2, "cancelled", "user")]]


def test_live_trading_cant_be_turned_on_while_polymarket_isnt_set_up(monkeypatch) -> None:
    monkeypatch.setenv("LIVE_TRADING", "1")
    monkeypatch.setattr(live_orders, "polymarket_ready", lambda: False)
    client = local_client(monkeypatch, PaperTrader())
    response = client.post("/api/predictions/live", json={"on": True})
    assert response.status_code == 409 and "Polymarket" in response.json()["detail"]
    status = client.get("/api/predictions/live").json()
    assert status["on"] is False and status["available"] is False


def test_a_live_order_must_fit_both_accounts(monkeypatch) -> None:
    monkeypatch.setattr(order_store, "order_ids", lambda count: [9] * count)
    monkeypatch.setattr(bc.broadcaster, "live_status", lambda: {"on": True, "available": True, "reasons": []})
    monkeypatch.setattr(bc.broadcaster, "exchange_balances", {
        "Kalshi": {"available": 50.0}, "Polymarket": {"available": 0.0}})
    body = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "price": -0.1, "quantity": 5}
    response = local_client(monkeypatch, PaperTrader()).post("/api/predictions/paper/orders", json=body)
    assert response.status_code == 409 and "Polymarket has $0.00 available" in response.json()["detail"]


def test_order_ids_come_from_a_block_taken_ahead_and_topped_up_in_the_background(monkeypatch) -> None:
    taken: list[int] = []
    counter = iter(range(1, 10_000))

    def fetch(count):
        taken.append(count)
        return [next(counter) for _ in range(count)]

    topped: list = []
    monkeypatch.setattr(order_store, "next_order_ids", fetch)
    monkeypatch.setattr(order_store, "_ids", [])
    monkeypatch.setattr(order_store._writer, "submit", lambda fn: topped.append(fn))
    assert order_store.order_ids(3) == [1, 2, 3]  # one trip for the 3 and a block more
    assert taken == [3 + order_store.ID_BLOCK]
    assert order_store.order_ids(2) == [4, 5] and taken == [3 + order_store.ID_BLOCK]  # no trip
    order_store.order_ids(order_store.ID_BLOCK - order_store.ID_LOW)  # leaves fewer than ID_LOW
    assert topped == [order_store._top_up]
    topped[0]()
    assert taken[-1] == order_store.ID_BLOCK and len(order_store._ids) >= order_store.ID_LOW


def test_the_review_needs_a_database(monkeypatch) -> None:
    monkeypatch.setattr(order_store, "enabled", lambda: False)
    assert order_store.review() is None


def test_the_orders_on_show_are_cancelled_together_in_one_save(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(order_store, "save", lambda orders, fills=(), instruments=None: saved.append(
        [(o.id, o.status, o.reason) for o in orders]))
    trader = PaperTrader()
    for i in range(3):
        trader.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.1, 5, order_id=i + 1)
    client = local_client(monkeypatch, trader)
    body = client.post("/api/predictions/paper/orders/cancel", json={"ids": [1, 3, 99]}).json()
    assert body["cancelled"] == [1, 3] and saved == [[(1, "cancelled", "user"), (3, "cancelled", "user")]]
    assert [o.id for o in trader.open_orders()] == [2]


def test_paper_latency_waits_after_noting_the_price_the_order_was_sent_at(monkeypatch) -> None:
    monkeypatch.setattr(order_store, "order_ids", lambda count: [11] * count)
    monkeypatch.setattr(order_store, "save", lambda orders, fills=(), instruments=None: None)
    monkeypatch.setattr(bc.broadcaster, "latest", {"Cowboys win": snapshot((0.29, 100, 0.30, 100), (0.28, 100, 0.29, 100))})
    monkeypatch.setattr(bc.broadcaster, "match", lambda symbol, latest: None)
    monkeypatch.setattr(bc.broadcaster, "options", auto_trader.Options(True, 300))
    real_sleep, waited = asyncio.sleep, []

    async def sleep(seconds):
        if seconds:  # the latency: the book moves while the order is on its way
            waited.append(seconds)
            bc.broadcaster.latest["Cowboys win"] = snapshot((0.35, 100, 0.36, 100), (0.28, 100, 0.29, 100))
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    trader = PaperTrader()
    body = {"symbol": "Cowboys win", "book": "Kalshi-Polymarket", "side": "buy", "price": -0.1, "quantity": 5}
    assert local_client(monkeypatch, trader).post("/api/predictions/paper/orders", json=body).status_code == 200
    order = trader.orders[0]
    assert waited == [0.3] and order.delay_ms == 300
    assert order.arrival == 0.02  # Kalshi's ask less Polymarket's bid when it was sent (0.30 - 0.28), not after (0.36 - 0.28)


def test_the_settings_tab_sets_checks_and_saves_its_options(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(auto_trader, "save_options", saved.append)
    monkeypatch.setattr(bc.broadcaster, "options", auto_trader.Options())
    monkeypatch.setattr(live_orders, "CUSHION_SETTING", None)
    monkeypatch.setattr(live_orders, "MARKET_HEDGE", False)
    monkeypatch.setattr(live_orders, "MARKET_HEDGE_CENTS", None)
    monkeypatch.delenv("LIVE_CUSHION_CENTS", raising=False)
    client = local_client(monkeypatch, PaperTrader())
    assert live_orders.cushion() == 0.02  # the default
    body = {"paper_delay_on": True, "paper_delay_ms": 400, "cushion_cents": 1}
    options = client.put("/api/predictions/trading/options", json=body).json()["options"]
    assert options.pop("subgroups") == {g: [list(x) for x in subs] for g, subs in auto_trader.SUBGROUPS.items()}
    assert options.pop("market_types") == {g: [list(t) for t in types] for g, types in auto_trader.MARKET_TYPES.items()}  # the dropdowns' choices
    assert options == {"paper_delay_on": True, "paper_delay_ms": 400, "cushion_cents": 1.0, "cushion_default": 2.0,
                       "fast_move_cents": None, "fast_seconds": 2.0, "max_past_cents": None, "order_type": "ioc",
                       "rest_edge_cents": 3.0, "worst_hedge_cents": 2.0, "unhedged_cap": 0, "rest_markets": 3,
                       "min_rest_ms": 2000, "settle_stop_seconds": 60, "market_hedge": False,
                       "market_hedge_cents": None,
                       "instrument_groups": ["football", "basketball", "hockey", "tennis", "soccer", "btc_daily", "btc_hourly", "btc_15m"],
                       "rest_hold_cents": None, "hedge_step_cents": 2.0, "group_options": {},
                       "min_bid_cents": None, "max_ask_cents": None,
                       "skip_mid_from_cents": None, "skip_mid_to_cents": None,
                       "skip_mid2_from_cents": None, "skip_mid2_to_cents": None, "off_types": {},
                       "quantity": None, "edge_cents": None, "rest_min_depth": None,
                       "fast_pause_seconds": 0.0, "off_subgroups": []} | {k: None for k in auto_trader.DYNAMIC_KEYS}
    assert saved == [auto_trader.Options(True, 400, 1.0)] and live_orders.cushion() == 0.01
    body["market_hedge"] = True
    assert client.put("/api/predictions/trading/options", json=body).json()["options"]["market_hedge"] is True
    assert live_orders.MARKET_HEDGE is True
    body["market_hedge_cents"] = 4
    assert client.put("/api/predictions/trading/options", json=body).json()["options"]["market_hedge_cents"] == 4.0
    assert live_orders.MARKET_HEDGE_CENTS == 4.0
    assert client.put("/api/predictions/trading/options", json={**body, "market_hedge_cents": 120}).status_code == 422
    assert bc.broadcaster.options.delay(live=False) == 400 and bc.broadcaster.options.delay(live=True) == 0
    for bad in ({"paper_delay_ms": 70_000}, {"cushion_cents": 11}, {"cushion_cents": -1}, {"order_type": "fok"},
                {"rest_edge_cents": -1}, {"worst_hedge_cents": 51}, {"unhedged_cap": 1.5}, {"rest_markets": 0},
                {"min_rest_ms": -5}, {"settle_stop_seconds": 4000}, {"instrument_groups": ["curling"]}, {"rest_hold_cents": -1}, {"hedge_step_cents": -1},
                {"group_options": {"curling": {"rest_edge_cents": 5}}}, {"group_options": {"soccer": {"rest_markets": 2}}},
                {"group_options": {"soccer": {"worst_hedge_cents": 60}}}, {"min_bid_cents": -1}, {"max_ask_cents": 101},
                {"min_bid_cents": 80, "max_ask_cents": 20}, {"group_options": {"soccer": {"min_bid_cents": 90, "max_ask_cents": 10}}},
                {"skip_mid_from_cents": 40}, {"skip_mid_from_cents": 60, "skip_mid_to_cents": 40}, {"skip_mid2_to_cents": 40},
                {"quantity": 1.5}, {"edge_cents": 90}, {"group_options": {"football": {"quantity": -1}}},
                {"group_options": {"football": {"edge_cents": 60}}}):
        assert client.put("/api/predictions/trading/options", json={**body, **bad}).status_code == 422
    client.put("/api/predictions/trading/options", json={**body, "cushion_cents": None})
    assert live_orders.cushion() == 0.02  # back to the default


def test_each_instrument_group_can_have_its_own_settings(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(auto_trader, "save_options", saved.append)
    monkeypatch.setattr(bc.broadcaster, "options", auto_trader.Options())
    monkeypatch.setattr(bc.broadcaster, "symbol_groups", {"BTC up 15m 1:00PM ET Dec 12": "btc_15m", "Cowboys win": "football"})
    client = local_client(monkeypatch, PaperTrader())
    body = {"paper_delay_on": False, "paper_delay_ms": 250, "cushion_cents": None, "order_type": "rest", "rest_edge_cents": 8,
            "rest_hold_cents": 3, "fast_move_cents": None,
            "group_options": {"btc_15m": {"rest_edge_cents": 12, "rest_hold_cents": None, "fast_move_cents": 3, "market_hedge_cents": 10}}}
    options = client.put("/api/predictions/trading/options", json=body).json()["options"]
    assert options["group_options"] == {"btc_15m": {"rest_edge_cents": 12.0, "rest_hold_cents": None, "fast_move_cents": 3.0,
                                                    "market_hedge_cents": 10.0}}
    assert saved[-1].group_options == options["group_options"]
    btc = bc.broadcaster.options_for("BTC up 15m 1:00PM ET Dec 12")
    assert (btc.rest_edge_cents, btc.rest_hold_cents, btc.fast_move_cents, btc.market_hedge_cents) == (12.0, None, 3.0, 10.0)
    football = bc.broadcaster.options_for("Cowboys win")  # no values of its own: the ones for all groups
    assert (football.rest_edge_cents, football.rest_hold_cents, football.fast_move_cents) == (8.0, 3.0, None)
    assert bc.broadcaster.options_for("Not listed").rest_edge_cents == 8.0
    error = client.put("/api/predictions/trading/options", json={**body, "group_options": {"soccer": {"fast_seconds": 0}}})
    assert error.status_code == 422 and error.json()["detail"].startswith("Soccer: ")


def test_orders_are_saved_with_their_markets_instrument_group(monkeypatch) -> None:
    monkeypatch.setattr(order_store, "groups", {"Cowboys win": "football"})
    trader = PaperTrader()
    trader.place("Cowboys win", "Kalshi-Polymarket", "buy", 0.0, 1)
    trader.place("Unknown", "Kalshi-Polymarket", "buy", 0.0, 1)
    order_rows, _, _ = order_store.rows(trader.orders, [], {})
    assert [r["group"] for r in order_rows] == ["football", None]
    order_store.groups["Cowboys win"] = "soccer"  # a group, once saved, stays the order's
    assert order_store.rows(trader.orders[:1], [], {})[0][0]["group"] == "football"


def test_turning_live_trading_on_switches_the_paper_latency_off(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(live_orders, "blockers", lambda key: [])
    monkeypatch.setattr(common, "kalshi_key", lambda: None)
    monkeypatch.setattr(auto_trader, "save_options", saved.append)
    monkeypatch.setattr(bc.broadcaster, "options", auto_trader.Options(paper_delay_on=True, paper_delay_ms=300))
    monkeypatch.setattr(bc.broadcaster, "live_on", False)

    async def no_refresh(**kwargs) -> None:
        return None
    monkeypatch.setattr(bc.broadcaster, "refresh_balances", no_refresh)
    response = local_client(monkeypatch, PaperTrader()).post("/api/predictions/live", json={"on": True})
    assert response.status_code == 200
    assert bc.broadcaster.options.paper_delay_on is False and bc.broadcaster.options.paper_delay_ms == 300
    assert [o.paper_delay_on for o in saved] == [False]


def test_a_live_legs_market_hedge_is_saved_and_read_back() -> None:
    hedge = {"quantity": 5.0, "filled": 5.0, "price": 0.43, "limit": 0.45, "status": "filled", "exchange_order_id": "k2", "message": None}
    fill = {"trade_id": "t1", "client_order_id": 7, "live": True, "symbol": "Cowboys win", "quantity": 5.0, "at": "2026-12-11T12:00:00Z",
            "legs": [{"platform": "Kalshi", "action": "buy", "price": 0.43, "fee": 0.1, "status": "filled", "quantity": 5.0,
                      "market_hedge": hedge}]}
    _, _, leg_rows = order_store.rows([], [fill], {})
    platform, r = leg_rows[0]
    assert r["market_hedge"].obj == hedge  # written as JSON
    leg = order_store.to_leg(platform, (r["trade_id"], r["action"], r["price"], r["quantity"], r["fee"], r["status"], r["message"],
                                        r["limit_price"], r["exchange_order_id"], r["exchange_trade_ids"], r["best_price"],
                                        r["best_quantity"], r["position"], r["latency_ms"], hedge))
    assert leg["market_hedge"] == hedge


def test_the_auto_trader_trades_only_markets_in_the_instrument_groups_on(monkeypatch) -> None:
    from trading import auto_trader
    markets = [
        {"symbol": "DAL@SEA DAL", "group": "KXNFLGAME-26DEC11DALSEA", "kind": "Winner", "volume": 50},
        {"symbol": "DAL@SEA SEA -6.5", "group": "KXNFLGAME-26DEC11DALSEA", "kind": "Spreads", "volume": 40},
        {"symbol": "LAL@BOS LAL", "group": "KXNBAGAME-26DEC11LALBOS", "kind": "Winner", "volume": 30},
        {"symbol": "BTC ≥ $90,000 5PM ET Dec 11", "group": "BTC", "kind": "5PM ET Dec 11", "volume": 20},
        {"symbol": "BTC ≥ $90,000 3PM ET Dec 11", "group": "BTC", "kind": "3PM ET Dec 11", "volume": 15},
        {"symbol": "BTC up 15m 5:15PM ET Dec 11", "group": "BTC", "kind": "15 min · 5:15PM ET Dec 11", "volume": 10},
        {"symbol": "ARS@CHE ARS", "group": "SOCCER", "kind": "Premier League · Arsenal", "volume": 5},
    ]
    assert [auto_trader.instrument_group(m) for m in markets] == ["football", "football", "basketball", "btc_daily", "btc_hourly", "btc_15m", "soccer"]
    for m in markets:
        m["fees"] = {"Kalshi": 0.07, "Polymarket": 0.0}
    source = bc.broadcaster
    monkeypatch.setattr(source, "auto", auto_trader.AutoTrader())
    monkeypatch.setattr(source, "options", auto_trader.Options(instrument_groups=["basketball", "btc_15m"]))
    monkeypatch.setattr(source, "publish_paper", lambda: None)
    source.auto_select(markets, trade=False)
    assert source.auto.selected == ["LAL@BOS LAL", "BTC up 15m 5:15PM ET Dec 11"]
    assert auto_trader.check_options(False, 0, None, instrument_groups=["btc_15m", "football", "btc_15m"]).instrument_groups == ["football", "btc_15m"]


def test_the_background_pick_of_the_auto_traders_markets_keeps_to_the_groups_on(monkeypatch) -> None:
    from trading import auto_trader
    fees = {"Kalshi": 0.07, "Polymarket": 0.0}
    markets = [{"symbol": "DAL@SEA DAL", "group": "KXNFLGAME-X", "kind": "Winner", "volume": 900, "fees": fees},
               {"symbol": "BTC up 15m 5:15PM ET Dec 11", "group": "BTC", "kind": "15 min · 5:15PM ET Dec 11", "volume": 1, "fees": fees}]
    source = bc.broadcaster
    monkeypatch.setattr(source, "auto", auto_trader.AutoTrader())
    monkeypatch.setattr(source, "options", auto_trader.Options(instrument_groups=["btc_15m"]))
    monkeypatch.setattr(source, "tradeable", lambda: markets)
    monkeypatch.setattr(source, "publish_paper", lambda: None)
    assert source.pick_auto_markets(markets) and source.auto.selected == ["BTC up 15m 5:15PM ET Dec 11"]
    assert not source.pick_auto_markets(markets)  # the same again: unchanged
    import inspect  # every pick goes through it: no call to AutoTrader.select of its own
    assert "self.auto.select(self.tradeable())" not in inspect.getsource(bc.GameBroadcaster.watch_order_extras)


class StrategyDb:
    """A fake database connection holding trading_strategies rows."""

    def __init__(self, rows: list[tuple]) -> None:
        self.rows = rows

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        pass

    def execute(self, sql: str, params: dict | None = None):
        rows = self.rows
        if sql.startswith("INSERT INTO trading_strategies"):
            row = (len(rows) + 1, params["settings"].obj, params["options"].obj)
            rows.append(row)
            found = [(row[0],)]
        elif "LIMIT 1" in sql:
            found = rows[-1:]
        else:
            found = [r + ("2026-12-12T10:00:00+00:00",) for r in reversed(rows) if params["id"] in (None, r[0])]
        return type("Result", (), {"fetchone": lambda self: found[0] if found else None, "fetchall": lambda self: found})()


def test_orders_are_saved_with_the_settings_in_force_when_placed(monkeypatch) -> None:
    db = StrategyDb([])
    monkeypatch.setattr(order_store, "enabled", lambda: True)
    monkeypatch.setattr(order_store.db, "pooled_connection", lambda: db)
    monkeypatch.setattr(order_store, "strategy_id", None)
    settings, options = {"quantity": 1, "edge": 0.06}, {"order_type": "rest", "hedge_step_cents": 2.0}
    assert order_store.record_strategy(settings, options) == 1
    assert order_store.record_strategy(dict(settings), dict(options)) == 1  # the same again: no new row
    first = paper_trading.Order(1, "BTC up", "Kalshi-Polymarket", "buy", -0.05, 1)
    order_rows, _, _ = order_store.rows([first], [], {})
    assert order_rows[0]["strategy"] == 1 and first.strategy == 1
    assert order_store.record_strategy(settings, options | {"hedge_step_cents": 3.0}) == 2  # changed: a new row
    later = paper_trading.Order(2, "BTC up", "Kalshi-Polymarket", "buy", -0.05, 1)
    order_rows, _, _ = order_store.rows([first, later], [], {})
    assert [r["strategy"] for r in order_rows] == [1, 2]  # an order keeps the settings it was placed under
    assert [s["id"] for s in order_store.strategies()] == [2, 1]
    assert order_store.strategies(1)[0]["options"] == options
    assert order_store.to_order((5, "s", "b", "buy", 0.1, 1, 0, "open", "t", False, None, None, None, None, False, None, 2)).strategy == 2


def test_the_price_range_keeps_markets_too_far_out_or_in_the_middle_from_trading() -> None:
    def snapshot(kalshi: tuple, poly: tuple) -> dict:
        return {"exchanges": [{"exchange": "Kalshi", "bid": kalshi[0], "ask": kalshi[1]},
                              {"exchange": "Polymarket", "bid": poly[0], "ask": poly[1]}]}
    assert auto_trader.market_mid(snapshot((0.50, 0.52), (0.48, 0.50))) == 0.5
    assert auto_trader.market_mid(snapshot((None, 0.04), (None, None))) == 0.04  # one side, one platform
    assert auto_trader.market_mid(None) is None
    options = auto_trader.check_options(False, 0, None, min_bid_cents=5, max_ask_cents=95,
                                        group_options={"btc_15m": {"min_bid_cents": 20}})
    outside = auto_trader.outside_range
    assert outside(options, snapshot((0.50, 0.52), (0.48, 0.50))) is None
    # the worst loss: Kalshi bid 0.1¢ against Polymarket at 11¢; the mid (~5.5¢) alone would have let it through
    assert outside(options, snapshot((0.001, 0.11), (0.10, 0.12))) == "Kalshi's bid 0.1¢, below the lowest 5¢"
    assert outside(options, snapshot((0.90, 0.97), (0.91, 0.93))) == "Kalshi's ask 97.0¢, above the highest 95¢"
    assert outside(options, snapshot((None, 0.30), (0.28, 0.30))) == "Kalshi has no bid (lowest bid 5¢)"
    assert outside(options, snapshot((0.01, 0.99), (0.48, 0.52))) is not None  # an empty book: a 50¢ mid, but no price
    assert outside(options, None) is None  # not known yet: nothing trades without prices anyway
    btc = auto_trader.for_group(options, "btc_15m")
    assert outside(btc, snapshot((0.10, 0.12), (0.10, 0.12))) == "Kalshi's bid 10.0¢, below the lowest 20¢"
    assert outside(auto_trader.check_options(False, 0, None), snapshot((0.001, 0.99), (None, None))) is None  # no range: off
    band = auto_trader.check_options(False, 0, None, skip_mid_from_cents=40, skip_mid_to_cents=60)
    assert outside(band, snapshot((0.49, 0.51), (0.50, 0.52))) == "mid 50.5¢, in the skipped band 40–60¢"
    assert outside(band, snapshot((0.30, 0.32), (0.31, 0.33))) is None
    assert outside(band, snapshot((0.70, 0.72), (0.70, 0.72))) is None
    two = auto_trader.check_options(False, 0, None, skip_mid_from_cents=40, skip_mid_to_cents=60,
                                    skip_mid2_from_cents=80, skip_mid2_to_cents=90)
    assert outside(two, snapshot((0.84, 0.86), (0.85, 0.87))) == "mid 85.5¢, in the skipped band 80–90¢"
    assert outside(two, snapshot((0.70, 0.72), (0.70, 0.72))) is None


def test_the_settings_tab_sets_each_groups_quantity_and_edge(monkeypatch) -> None:
    saved: list = []
    monkeypatch.setattr(auto_trader, "save_options", lambda options: None)
    monkeypatch.setattr(auto_trader, "save", saved.append)
    monkeypatch.setattr(bc.broadcaster, "options", auto_trader.Options())
    monkeypatch.setattr(bc.broadcaster.auto, "settings", auto_trader.Settings(3, 0.02, 0.0, 10, "5m"))
    pulled: list = []
    monkeypatch.setattr(bc.broadcaster.rester, "pull_all", pulled.append)
    client = local_client(monkeypatch, PaperTrader())
    body = {"paper_delay_on": False, "paper_delay_ms": 0, "group_options": {"football": {"quantity": 1, "edge_cents": 5}}}
    assert client.put("/api/predictions/trading/options", json=body).status_code == 200
    assert saved == [] and bc.broadcaster.auto.settings.quantity == 3  # all groups' left as they were
    assert bc.broadcaster.options.group_options == {"football": {"quantity": 1, "edge_cents": 5.0}}
    monkeypatch.setattr(bc.broadcaster, "symbol_groups", {"Chiefs win": "football", "Knicks win": "basketball"})
    assert [bc.broadcaster.quantity_for(s) for s in ("Chiefs win", "Knicks win")] == [1, 3]
    assert [bc.broadcaster.edge_for(s) for s in ("Chiefs win", "Knicks win")] == [0.05, 0.02]
    pulled.clear()
    assert client.put("/api/predictions/trading/options", json=body | {"quantity": 5, "edge_cents": 3}).status_code == 200
    assert saved == [auto_trader.Settings(5, 0.03, 0.0, 10, "5m")] and pulled == ["the quantity changed"]
    assert [bc.broadcaster.quantity_for(s) for s in ("Chiefs win", "Knicks win")] == [1, 5]
    # the auto trader tab no longer sends them: they stay as the settings tab set them
    assert client.put("/api/predictions/trading/auto/settings", json={"min_volume": 0, "top": 12, "rank_by": "5m"}).status_code == 200
    assert bc.broadcaster.auto.settings == auto_trader.Settings(5, 0.03, 0.0, 12, "5m")
