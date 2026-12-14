"""The price path's caches: keys parsed once, fee rates and group settings without rebuilding,
open orders checked alone, and what survives a full garbage collection set aside."""

import gc
from types import SimpleNamespace

from prediction_markets import kalshi_ws

from trading import auto_trader, broadcaster as bc, common, latency, paper_trading, polymarket_us
from trading.auto_execution import AutoExecution

from test_predictions import ALL, NYG_IND, SEA_SF


def test_fee_rates_match_the_game_list_without_building_it() -> None:
    fake = SimpleNamespace(extras={}, matchups=list(ALL), kalshi_rates={"KXNFLGAME": 0.07}, _by_symbol=((), {}))
    fake.games = lambda: bc.GameBroadcaster.games(fake)
    for game in fake.games():
        assert bc.GameBroadcaster.fee_rates(fake, game["symbol"]) == game["fees"]
    assert bc.GameBroadcaster.fee_rates(fake, "Nobody win") == {}
    fake.matchups.remove(SEA_SF)  # a game over: its symbol isn't found any more
    symbol = next(g["symbol"] for g in bc.GameBroadcaster.games(SimpleNamespace(matchups=[SEA_SF], kalshi_rates={})))
    assert bc.GameBroadcaster.fee_rates(fake, symbol) == {}


def test_each_key_is_parsed_once_and_again_when_it_changes(monkeypatch) -> None:
    made = []
    monkeypatch.setattr(kalshi_ws.KalshiKey, "from_env", classmethod(lambda cls: made.append(1) or object()))
    monkeypatch.setenv("KALSHI_API_KEY_ID", "a")
    first = common.kalshi_key()
    assert common.kalshi_key() is first and len(made) == 1
    monkeypatch.setenv("KALSHI_API_KEY_ID", "b")
    assert common.kalshi_key() is not first and len(made) == 2

    pm = []
    monkeypatch.setattr(polymarket_us.PolymarketUSKey, "from_env", classmethod(lambda cls: pm.append(1) or object()))
    one = polymarket_us.key()
    assert polymarket_us.key() is one and len(pm) == 1


def test_group_settings_are_built_once_until_the_settings_change() -> None:
    options = auto_trader.Options(group_options={"soccer": {"rest_edge_cents": 7.0}})
    fake = SimpleNamespace(options=options, symbol_groups={"A win": "soccer", "B win": "football"}, symbol_subgroups={})
    soccer = AutoExecution.options_for(fake, "A win")
    assert soccer.rest_edge_cents == 7.0 and AutoExecution.options_for(fake, "A win") is soccer
    assert AutoExecution.options_for(fake, "B win") is options
    fake.options = auto_trader.Options(group_options={"soccer": {"rest_edge_cents": 9.0}})
    assert AutoExecution.options_for(fake, "A win").rest_edge_cents == 9.0


def test_a_league_and_bitcoins_family_have_their_own_settings_over_their_groups() -> None:
    options = auto_trader.check_options(False, 0, None, group_options={
        "football": {"rest_edge_cents": 5.0}, "football.nfl": {"rest_edge_cents": 4.0, "quantity": 2},
        "btc": {"fast_move_cents": 3.0}, "btc_15m": {"fast_seconds": 4.0}})
    assert list(options.group_options) == ["football", "football.nfl", "btc", "btc_15m"]
    nfl = auto_trader.for_group(options, "football", "football.nfl")
    college = auto_trader.for_group(options, "football", "football.college")
    assert (nfl.rest_edge_cents, nfl.quantity, college.rest_edge_cents, college.quantity) == (4.0, 2, 5.0, None)
    btc = auto_trader.for_group(options, "btc_15m")
    assert (btc.fast_move_cents, btc.fast_seconds) == (3.0, 4.0)
    assert auto_trader.subgroup({"group": "KXNCAAFGAME-26DEC14DUKUNC"}) == "football.college"
    assert auto_trader.subgroup({"group": "SOCCER", "kind": "La Liga · Barcelona vs Real Sociedad"}) == "soccer.laliga"
    off = auto_trader.check_options(False, 0, None, off_subgroups=["football.college"])
    assert not auto_trader.tradeable_in(off, {"group": "KXNCAAFGAME-26DEC14DUKUNC", "kind": "Winner"})
    assert auto_trader.tradeable_in(off, {"group": "KXNFLGAME-26DEC14CHIGB", "kind": "Winner"})


def test_open_orders_are_found_without_scanning_every_order() -> None:
    trader = paper_trading.PaperTrader()
    order = SimpleNamespace(symbol="A win", status="open")
    trader.orders.append(order)
    trader._open.append(order)
    assert trader.has_open("A win") and not trader.has_open("B win")
    order.status = "filled"
    assert not trader.has_open("A win") and trader._open == []


def test_what_survives_a_full_collection_is_set_aside(monkeypatch) -> None:
    frozen = []
    monkeypatch.setattr(gc, "freeze", lambda: frozen.append(1))
    monkeypatch.setattr(latency, "_freeze_due", False)
    latency.freeze_if_due()
    assert not frozen
    latency._gc_callback("start", {"generation": 2})
    latency._gc_callback("stop", {"generation": 2})
    latency.freeze_if_due()
    latency.freeze_if_due()
    assert frozen == [1]
