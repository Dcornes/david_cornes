"""The auto trader, with fake prices and a fake order sender: nothing reaches an exchange."""

import asyncio
import concurrent.futures

import pytest

from trading import auto_trader, broadcaster as bc, common, order_sender, order_store, paper_trading, polymarket_us
from trading.auto_trader import Settings
from tests.test_paper_trading import snapshot

RATES = {"Kalshi": 0.07, "Polymarket": 0.0}  # Kalshi at a 50¢ mid: 1.75¢ a contract


def test_breakeven_is_both_fees_at_the_mids() -> None:
    s = snapshot((0.49, 100, 0.51, 100), (0.53, 100, 0.55, 100))
    assert auto_trader.breakeven(s, RATES) == pytest.approx(0.0175)
    assert auto_trader.breakeven(s, {"Kalshi": None, "Polymarket": 0.0}) is None


def test_it_trades_only_past_breakeven_plus_the_edge() -> None:
    rule = Settings(10, 0.02)  # 0.0175, adjusted 0.02, + 0.02: buy at −0.04 or lower, sell at +0.04 or higher
    near = snapshot((0.49, 100, 0.51, 100), (0.54, 100, 0.545, 100))  # ask 51 − 54.5 = −3.5¢: past −3.75¢, not −4¢
    assert auto_trader.decide(rule, near, paper_depth(near), RATES) is None
    far = snapshot((0.49, 100, 0.51, 100), (0.55, 100, 0.56, 100))  # ask 51 − 55 = −4¢
    assert auto_trader.decide(rule, far, paper_depth(far), RATES) == ("buy", -0.04)
    high = snapshot((0.49, 100, 0.51, 100), (0.44, 100, 0.45, 100))  # bid 49 − 45 = +4¢
    assert auto_trader.decide(rule, high, paper_depth(high), RATES) == ("sell", 0.04)


def test_it_wont_trade_on_part_of_a_contract() -> None:
    rule = Settings(10, 0.02)  # sell at +0.04 or higher
    thin = snapshot((0.49, 100, 0.51, 100), (0.44, 0.5, 0.45, 0.5))  # +4¢, but Polymarket shows half a contract
    assert auto_trader.decide(rule, thin, paper_depth(thin), RATES) is None  # it couldn't fill: an order trades whole ones


def test_the_adjusted_breakeven_rounds_out_to_a_whole_cent() -> None:
    assert auto_trader.adjusted_breakeven(0.0322) == 0.04
    assert auto_trader.adjusted_breakeven(0.03) == 0.03  # already whole: stays
    assert auto_trader.adjusted_breakeven(0.0001) == 0.01 and auto_trader.adjusted_breakeven(0.0) == 0.0


def test_settings_take_whole_contracts_a_sane_edge_and_up_to_100_markets() -> None:
    assert auto_trader.check_settings(5, 0.01234, 1000, 10) == Settings(5, 0.0123, 1000.0, 10)
    for args in ((2.5, 0.01, 0, 10), (-1, 0.01, 0, 10), (5, -0.01, 0, 10), (5, 0.99, 0, 10), (5, 0.01, -1, 10),
                 (5, 0.01, 0, 0), (5, 0.01, 0, 101)):
        with pytest.raises(ValueError):
            auto_trader.check_settings(*args)


def test_it_trades_the_most_traded_markets_above_the_volume() -> None:
    trader = auto_trader.AutoTrader(settings=Settings(10, 0.01, min_volume=500, top=2))
    fees = {"Kalshi": 0.07, "Polymarket": 0.0}
    markets = [{"symbol": "A", "volume": 400, "fees": fees}, {"symbol": "B", "volume": 900, "fees": fees},
               {"symbol": "C", "volume": 5000, "fees": {"Kalshi": None, "Polymarket": 0.0}},  # no breakeven
               {"symbol": "D", "volume": 700, "fees": fees}, {"symbol": "E", "volume": 600, "fees": fees}]
    assert trader.select(markets) == ["B", "D"]


def paper_depth(s: dict) -> dict:
    from trading import paper_trading
    return paper_trading.top_depth(s)


@pytest.fixture
def source(monkeypatch):
    """A broadcaster with live trading on, money on both platforms, and a fake order sender that
    answers each leg as `answers` says."""
    monkeypatch.setattr(paper_trading, "enabled", lambda: True)
    # just keep the latest prices: the streaming to screens isn't what's tested here
    monkeypatch.setattr(bc.QuoteBroadcaster, "publish", lambda self, s: self.latest.__setitem__(s["symbol"], s))
    source = bc.GameBroadcaster()
    monkeypatch.setattr(source, "live_status", lambda: {"on": True, "available": True, "reasons": []})
    monkeypatch.setattr(source, "fee_rates", lambda symbol: RATES)
    monkeypatch.setattr(source, "refresh_balances", lambda: asyncio.sleep(0))
    source.exchange_balances = {"Kalshi": {"available": 100.0}, "Polymarket": {"available": 100.0}}
    ids = iter(range(1, 100))
    monkeypatch.setattr(order_store, "order_ids", lambda count: [next(ids) for _ in range(count)])
    monkeypatch.setattr(order_store, "save", lambda *args, **kwargs: None)
    source.answers = {"Kalshi": "filled", "Polymarket": "filled"}
    source.sent = []

    def send_fill(fill, instruments, key):
        source.sent.append(fill)
        done = concurrent.futures.Future()
        done.set_result({**fill, "legs": [{**leg, "status": source.answers[leg["platform"]]} for leg in fill["legs"]]})
        return done

    monkeypatch.setattr(order_sender.SENDER, "send_fill", send_fill)
    source.auto.on, source.auto.mode = True, "live"
    source.auto.settings = Settings(10, 0.02)
    source.auto.selected = ["Cowboys win"]
    return source


def far() -> dict:
    return snapshot((0.49, 100, 0.51, 100), (0.55, 100, 0.56, 100))  # ask −4¢: at −(0.02 + 0.02)


async def settle(source) -> None:
    while source._sending:
        await asyncio.gather(*list(source._sending))


def test_it_waits_for_the_platforms_then_trades_again_while_the_prices_are_there(source) -> None:
    async def run():
        source.publish(far())
        assert len(source.sent) == 1 and source.sent[0]["quantity"] == 10 and source.sent[0]["live"]
        source.publish(far())  # still waiting for the first trade's answers: no second trade yet
        assert len(source.sent) == 1 and source.auto.pending
        await settle(source)  # answered: it trades again at once, the prices still being there

    asyncio.run(run())
    assert len(source.sent) >= 2 and all(o.status != "open" for o in source.paper.orders)


def test_a_leg_that_doesnt_fill_stops_it(source) -> None:
    source.answers["Polymarket"] = "unfilled"

    async def run():
        source.publish(far())
        await settle(source)

    asyncio.run(run())
    assert len(source.sent) == 1 and source.auto.on is False and "Polymarket" in source.auto.reason


def test_it_wont_trade_more_than_both_accounts_hold(source) -> None:
    source.exchange_balances["Polymarket"]["available"] = 5.0
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.sent == [] and "Not enough on Polymarket" in source.auto.activity["Cowboys win"].note


def test_live_stops_if_live_trading_is_off_and_never_goes_on_as_paper(source, monkeypatch) -> None:
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.sent == [] and source.auto.on is False and source.auto.reason == "Live trading is off"
    assert source.paper.orders == []  # no paper order either


def test_live_without_the_money_doesnt_fall_back_to_paper(source) -> None:
    source.exchange_balances["Kalshi"]["available"] = 0.0
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.paper.orders == [] and source.auto.on is True


def test_paper_trades_paper_orders_and_keeps_their_pnl(source, monkeypatch) -> None:
    source.auto.mode = "paper"
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})
    source.exchange_balances = {}  # the real accounts don't matter to paper

    async def run():
        source.publish(far())
        source.publish(far())  # within PAPER_GAP_SECONDS of the first: not again yet

    asyncio.run(run())
    assert source.sent == [] and source.auto.on is True
    orders = source.paper.orders
    assert len(orders) == 1 and orders[0].auto and not orders[0].live and orders[0].filled == 10
    tally = source.auto.tallies["paper"]["Cowboys win"]
    assert tally.contracts == 10 and tally.gross == pytest.approx(0.4)  # 4¢ a contract
    assert tally.net == pytest.approx(tally.gross - tally.fees) and source.auto.tallies["live"] == {}


def test_a_trade_with_less_than_the_least_fill_at_its_price_is_skipped(source, monkeypatch) -> None:
    source.auto.mode = "paper"
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})
    source.exchange_balances = {}
    source.options = auto_trader.Options(min_fill_contracts=500)
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.paper.orders == []
    note = source.auto.note("Cowboys win").note
    assert note.startswith("Skipped: only ") and note.endswith("contracts at the price (least fill 500)")


def test_paper_latency_holds_an_auto_trade_back_then_tries_the_prices_then(source, monkeypatch) -> None:
    source.auto.mode = "paper"
    source.options = auto_trader.Options(True, 50)
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})
    gone = snapshot((0.49, 100, 0.51, 100), (0.50, 100, 0.51, 100))  # the 4¢ went while it was on its way

    async def run():
        source.publish(far())
        source.publish(far())  # on its way: not sent again
        assert source.paper.orders == [] and "on its way" in source.auto.note("Cowboys win").note
        source.latest["Cowboys win"] = gone
        await asyncio.sleep(0.1)

    asyncio.run(run())
    [order] = source.paper.orders
    assert order.delay_ms == 50 and order.arrival == pytest.approx(-0.04)  # the price when it was sent (51 − 55), not after
    assert order.filled == 0 and order.status == "cancelled"
    assert source.auto.note("Cowboys win").note == "Prices moved before it traded"


def test_paper_latency_still_fills_if_the_prices_stay(source, monkeypatch) -> None:
    source.auto.mode = "paper"
    source.options = auto_trader.Options(True, 20)
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})

    async def run():
        source.publish(far())
        await asyncio.sleep(0.06)

    asyncio.run(run())
    assert source.paper.orders[0].filled == 10 and source.paper.orders[0].delay_ms == 20


def test_live_auto_trades_are_never_held_back(source) -> None:
    source.options = auto_trader.Options(True, 5000)

    async def run():
        source.publish(far())
        await settle(source)

    asyncio.run(run())
    assert source.paper.orders[0].live and source.paper.orders[0].delay_ms is None and source.sent


def test_a_market_it_doesnt_trade_is_left_alone(source) -> None:
    source.auto.selected = []
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.sent == [] and source.paper.orders == []


def test_nothing_rests_after_an_auto_trade(source) -> None:
    thin = snapshot((0.49, 100, 0.51, 4), (0.55, 100, 0.56, 100))  # only 4 contracts on Kalshi's ask

    async def run():
        source.publish(thin)
        await settle(source)

    asyncio.run(run())
    first = source.paper.orders[0]
    assert first.filled == 4 and first.status == "cancelled" and first.reason == "auto: rest not there"


def test_switched_on_it_trades_paper_or_live_as_the_live_switch_is(monkeypatch) -> None:
    from tests.test_order_store import local_client
    from trading.paper_trading import PaperTrader

    monkeypatch.setattr(bc.broadcaster, "auto", auto_trader.AutoTrader())
    live = {"on": False}
    monkeypatch.setattr(bc.broadcaster, "live_status", lambda: {**live, "available": True, "reasons": []})
    client = local_client(monkeypatch, PaperTrader())
    on = client.post("/api/predictions/trading/auto", json={"on": True}).json()
    assert on["on"] is True and on["mode"] == "paper"
    client.post("/api/predictions/trading/auto", json={"on": False})
    live["on"] = True
    assert client.post("/api/predictions/trading/auto", json={"on": True}).json()["mode"] == "live"


def test_the_settings_are_saved_and_checked(monkeypatch) -> None:
    from tests.test_order_store import local_client
    from trading.paper_trading import PaperTrader

    saved: list = []
    monkeypatch.setattr(bc.broadcaster, "auto", auto_trader.AutoTrader())
    monkeypatch.setattr(bc.broadcaster, "games", lambda: [
        {"symbol": "Cowboys win", "id": "KXNFLGAME-G", "title": "DAL@SEA", "volume": 900, "fees": {"Kalshi": 0.07, "Polymarket": 0.0}}])
    monkeypatch.setattr(auto_trader, "save", saved.append)
    client = local_client(monkeypatch, PaperTrader())
    ok = client.put("/api/predictions/trading/auto/settings", json={"quantity": 10, "edge": 0.02, "min_volume": 500, "top": 5})
    assert ok.status_code == 200 and saved == [Settings(10, 0.02, 500.0, 5)] and ok.json()["selected"] == ["Cowboys win"]
    bad = client.put("/api/predictions/trading/auto/settings", json={"quantity": 1.5, "edge": 0.02})
    assert bad.status_code == 422


def test_the_platforms_positions_are_matched_to_the_markets(monkeypatch) -> None:
    source = bc.GameBroadcaster()
    monkeypatch.setattr(common, "kalshi_key", lambda: object())
    monkeypatch.setattr(polymarket_us, "key", lambda: object())
    reads = {"Kalshi": {"KX-COWBOYS": 10.0, "KX-OTHER": 3.0}, "Polymarket": {"pm-dal-sea": -10.0}}
    calls = iter(["Kalshi", "Polymarket"])

    async def run(read):
        return reads[next(calls)]

    monkeypatch.setattr(order_sender.SENDER, "run", run)
    # a game's two "wins" contracts share the Polymarket US market, from either side
    monkeypatch.setattr(source, "market_ids", lambda: (
        {"KX-COWBOYS": "Cowboys win", "KX-SEAHAWKS": "Seahawks win"},
        {"pm-dal-sea": [("Cowboys win", True), ("Seahawks win", False)]}))
    result = asyncio.run(source.exchange_positions())
    assert result["positions"] == {"Cowboys win": {"Kalshi": 10.0, "Polymarket": -10.0}, "Seahawks win": {"Polymarket": 10.0}}
    assert result["unmatched"] == {"Kalshi": {"KX-OTHER": 3.0}, "Polymarket": {}} and result["errors"] == {}


def test_a_platform_without_a_key_says_so(monkeypatch) -> None:
    source = bc.GameBroadcaster()
    monkeypatch.setattr(common, "kalshi_key", lambda: None)
    monkeypatch.setattr(polymarket_us, "key", lambda: None)
    result = asyncio.run(source.exchange_positions())
    assert result["errors"] == {"Kalshi": "No API key set up", "Polymarket": "No API key set up"} and result["positions"] == {}


def test_nothing_is_skipped_by_default() -> None:
    moves = auto_trader.Moves()
    snap = lambda bid: {"symbol": "s", "exchanges": [{"exchange": "Kalshi", "bid": str(bid), "ask": str(bid + 0.01)}]}
    moves.record(snap(0.67), now=100.0)
    moves.record(snap(0.59), now=100.5)
    assert auto_trader.too_risky(auto_trader.Options(), moves, "s", 0.20, now=101.0) is None


def test_a_fast_market_isnt_traded_with_a_limit_set() -> None:
    options = auto_trader.Options(fast_move_cents=3, fast_seconds=2)
    moves = auto_trader.Moves()
    snap = lambda bid, ask: {"symbol": "Pacers win", "exchanges": [
        {"exchange": "Kalshi", "bid": str(bid), "ask": str(ask)}, {"exchange": "Polymarket", "bid": "0.61", "ask": "0.62"}]}
    moves.record(snap(0.67, 0.68), now=100.0)
    assert auto_trader.too_risky(options, moves, "Pacers win", 0.0, now=100.0) is None
    moves.record(snap(0.59, 0.60), now=100.5)  # swept 8¢ in half a second
    assert "Kalshi moved 8¢" in auto_trader.too_risky(options, moves, "Pacers win", 0.0, now=101.0)
    moves.record(snap(0.69, 0.70), now=101.0)
    for now in (101.5, 102.0, 102.5, 103.0, 103.5):  # settled: the dip has left the window
        moves.record(snap(0.69, 0.70), now=now)
    assert auto_trader.too_risky(options, moves, "Pacers win", 0.0, now=103.5) is None
    wider = auto_trader.Options(fast_move_cents=3, fast_seconds=5)  # a longer window still sees it
    assert "Kalshi moved" in auto_trader.too_risky(wider, moves, "Pacers win", 0.0, now=103.5)
    assert len(moves.mids[("Pacers win", "Kalshi")]) == 3  # only the changes are kept


def test_a_fast_market_is_sat_out_for_its_pause_then_traded_again() -> None:
    options = auto_trader.Options(fast_move_cents=3, fast_seconds=2, fast_pause_seconds=30)
    moves, pauses = auto_trader.Moves(), auto_trader.FastPauses()
    snap = lambda bid: {"symbol": "s", "exchanges": [{"exchange": "Kalshi", "bid": str(bid), "ask": str(bid + 0.01)}]}
    moves.record(snap(0.67), now=100.0)
    moves.record(snap(0.59), now=100.5)
    assert "Kalshi moved 8¢" in auto_trader.too_risky(options, moves, "s", 0.0, now=101.0, pauses=pauses)
    assert auto_trader.too_risky(options, moves, "s", 0.0, now=110.0) is None  # the move alone has left the window
    paused = auto_trader.too_risky(options, moves, "s", 0.0, now=110.0, pauses=pauses)
    assert "Kalshi moved 8¢" in paused and paused.endswith("paused 21 s more") and pauses.left("s", now=110.0) == 21.0
    assert auto_trader.too_risky(options, moves, "s", 0.0, now=131.0, pauses=pauses) is None  # 30 s after: again
    assert pauses.until == {} and pauses.left("s", now=131.0) == 0.0
    with pytest.raises(ValueError):
        auto_trader.check_options(False, 0, None, fast_pause_seconds=601)
    assert auto_trader.check_options(False, 0, None, fast_pause_seconds=45).fast_pause_seconds == 45.0


def test_a_jump_right_after_a_quiet_spell_is_a_fast_market() -> None:
    options = auto_trader.Options(fast_move_cents=3, fast_seconds=2)
    moves = auto_trader.Moves()
    snap = lambda bid: {"symbol": "s", "exchanges": [{"exchange": "Kalshi", "bid": str(bid), "ask": str(bid + 0.01)}]}
    moves.record(snap(0.40), now=100.0)  # quiet for 20 s
    moves.record(snap(0.48), now=120.0)  # then jumps
    assert "Kalshi moved 8¢" in auto_trader.too_risky(options, moves, "s", 0.0, now=120.5)


def test_a_book_far_past_the_threshold_is_skipped_only_with_a_cap_set() -> None:
    capped = auto_trader.Options(max_past_cents=5)
    assert "more than the 5¢ allowed" in auto_trader.too_risky(capped, auto_trader.Moves(), "s", 0.06)
    assert auto_trader.too_risky(capped, auto_trader.Moves(), "s", 0.04) is None


def test_the_skip_settings_are_checked() -> None:
    assert auto_trader.check_options(False, 250, None, 3, 2, 5) == auto_trader.Options(False, 250, None, 3.0, 2.0, 5.0)
    for bad in ((0, 2, None), (3, 0, None), (3, 11, None), (None, 2, -1), (51, 2, None)):
        with pytest.raises(ValueError):
            auto_trader.check_options(False, 250, None, *bad)


def test_decide_says_how_far_past_the_threshold_the_book_is() -> None:
    details: dict = {}
    snapshot = {"symbol": "s", "exchanges": [{"exchange": "Kalshi", "bid": "0.50", "ask": "0.51"},
                                             {"exchange": "Polymarket", "bid": "0.40", "ask": "0.41"}]}
    depth = {"Kalshi": {"bids": [(0.50, 10)], "asks": [(0.51, 10)]}, "Polymarket": {"bids": [(0.40, 10)], "asks": [(0.41, 10)]}}
    decision = auto_trader.decide(auto_trader.Settings(quantity=1, edge=0.01), snapshot, depth, {"Kalshi": 0.07, "Polymarket": 0.0}, details)
    assert decision and decision[0] == "sell" and details["past"] == round(0.09 - decision[1], 4)
    assert details["available"] == 10  # contracts at or better than its price, both platforms together


def test_its_pnl_by_market_is_rebuilt_from_what_the_legs_really_filled_at() -> None:
    live = {"auto": True, "live": True, "symbol": "BTC", "quantity": 1.0, "gross_pnl": 0.08, "fees": 0.03, "net_pnl": 0.05, "legs": [
        {"platform": "Kalshi", "action": "sell", "price": 0.34, "fee": 0.0158, "status": "filled", "quantity": 1.0},
        {"platform": "Polymarket", "action": "buy", "price": 0.24, "fee": 0.0, "status": "unfilled", "quantity": 0.0}]}
    paper = {"auto": True, "live": False, "symbol": "BTC", "quantity": 2.0, "gross_pnl": 0.1, "fees": 0.04, "net_pnl": 0.06, "legs": []}
    by_hand = {**paper, "auto": False}
    tallies = auto_trader.tallies_of([live, paper, by_hand])
    assert (tallies["live"]["BTC"].contracts, tallies["live"]["BTC"].net) == (0.0, -0.0158)  # one-sided: no profit, a fee
    assert (tallies["paper"]["BTC"].fills, tallies["paper"]["BTC"].net) == (1, 0.06)


def test_live_checks_the_kalshi_shard_the_market_is_on(source, monkeypatch) -> None:
    monkeypatch.setattr(source, "instruments", lambda: {"Cowboys win": {"Kalshi": "KX-DAL", "Polymarket": "pm"}})
    source.exchange_balances["Kalshi"]["shards"] = {0: 99.5, 3: 0.5}  # $100 in all, but its shard is nearly empty
    looked: list = []
    monkeypatch.setattr(source, "look_up_shard", looked.append)
    asyncio.run(asyncio.sleep(0, source.publish(far())))  # shard not known yet: no trade, and it's looked up
    assert source.sent == [] and looked == ["KX-DAL"]
    assert "Kalshi shard" in source.auto.activity["Cowboys win"].note
    source.kalshi_shards["KX-DAL"] = 3
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.sent == [] and "Not enough on Kalshi shard 3: 0.50" in source.auto.activity["Cowboys win"].note
    source.exchange_balances["Kalshi"]["shards"][3] = 20.0

    async def run():
        source.publish(far())
        await settle(source)

    asyncio.run(run())
    assert source.sent and source.sent[0]["live"]  # its shard can pay now: it trades


def test_a_groups_kinds_of_market_can_be_switched_off() -> None:
    td = {"symbol": "HOU@WAS Croskey-Merritt TDs", "group": "KXNFLGAME-26DEC13HOUWAS", "kind": "Player props",
          "kalshi_ticker": "KXNFLTD-26DEC13HOUWAS-WASJCM22-1"}
    winner = {"symbol": "WAS win", "group": "KXNFLGAME-26DEC13HOUWAS", "kind": "Winner", "kalshi_ticker": "KXNFLGAME-26DEC13HOUWAS-WAS"}
    spread = winner | {"kind": "Spreads", "kalshi_ticker": "KXNFLSPREAD-26DEC13HOUWAS-WAS3"}
    btc = {"symbol": "BTC up 15m", "group": "BTC", "kind": "15 min · 2PM", "kalshi_ticker": "KXBTC15M-1"}
    assert [auto_trader.market_type(m) for m in (td, winner, spread, btc)] == ["KXNFLTD", "winner", "spreads", None]
    options = auto_trader.check_options(False, 0, None, off_types={"football": ["KXNFLTD", "winner", "KXNFLTD"]})
    assert options.off_types == {"football": ["winner", "KXNFLTD"]}  # in the dropdown's order, once each
    assert not auto_trader.tradeable_in(options, td) and not auto_trader.tradeable_in(options, winner)
    assert auto_trader.tradeable_in(options, spread) and auto_trader.tradeable_in(options, btc)
    assert ("KXNFLTD", "Player TDs") in auto_trader.MARKET_TYPES["football"]
    with pytest.raises(ValueError, match="unknown kinds"):
        auto_trader.check_options(False, 0, None, off_types={"football": ["KXNBAPTS"]})
    with pytest.raises(ValueError, match="no kinds"):
        auto_trader.check_options(False, 0, None, off_types={"btc_15m": ["x"]})
    grouped = auto_trader.check_options(False, 0, None, group_options={"football": {"rest_edge_cents": 14.0}},
                                        off_types={"football": ["KXNFLTD"]})
    assert grouped.off_types == {"football": ["KXNFLTD"]} and grouped.group_options == {"football": {"rest_edge_cents": 14.0}}


def test_a_groups_own_quantity_arms_it_even_with_none_for_all_groups() -> None:
    auto = auto_trader.AutoTrader(auto_trader.Settings(0, 0.02, 0, 10))
    auto.on, auto.selected = True, ["Chiefs win"]
    assert not auto.armed("Chiefs win") and auto.armed("Chiefs win", 2)
    assert not auto.armed("Chiefs win", 0)
    options = auto_trader.check_options(False, 0, None, group_options={"football": {"quantity": 2}})
    assert auto_trader.for_group(options, "football").quantity == 2 and auto_trader.for_group(options, "hockey").quantity is None


def test_the_most_volatile_or_hand_ticked_markets_are_picked() -> None:
    vol = auto_trader.Volatility()
    snap = lambda symbol, bid: {"symbol": symbol, "exchanges": [{"exchange": "Kalshi", "bid": str(bid), "ask": str(bid + 0.02)}]}
    for at, bid in ((0, 0.50), (10, 0.53), (20, 0.51), (30, 0.51)):  # 3¢ up, 2¢ down: 5¢ of moves
        vol.record(snap("a", bid), now=at)
    vol.record(snap("b", 0.40), now=0)
    vol.record(snap("b", 0.41), now=10)
    assert vol.of("a", now=40) == 5.0 and vol.of("b", now=40) == 1.0 and vol.of("c") == 0.0
    assert vol.of("a", now=3615) == 2.0  # the first move has left the hour
    assert vol.of("a", now=3700) == 0.0
    fees = {"Kalshi": 0.07, "Polymarket": 0.0}
    markets = [{"symbol": "a", "volume": 10, "volatility": 5.0, "fees": fees},
               {"symbol": "b", "volume": 900, "volatility": 1.0, "fees": fees},
               {"symbol": "c", "volume": 50, "volatility": 0.0, "fees": {"Kalshi": None}}]
    trader = auto_trader.AutoTrader(settings=Settings(1, 0.01, top=1, rank_by="volatility"))
    assert trader.select(markets) == ["a"]
    trader.settings = auto_trader.check_settings(1, 0.01, 1000, 1, "manual", ["b", "c", "b"])
    assert trader.settings.manual == ["b", "c"]
    assert trader.select(markets) == ["b"]  # ticked, whatever its volume; c has no fee rate
    with pytest.raises(ValueError):
        auto_trader.check_settings(1, 0.01, 0, 1, "sideways")


def test_a_markets_swing_kept_as_it_goes_matches_going_through_every_mid() -> None:
    import random
    rng = random.Random(7)
    moves = auto_trader.Moves()
    now, mid = 1000.0, 0.5
    for _ in range(4000):
        now += rng.choice([0.0, 0.01, 0.05, 0.3, 1.5, 4.0])  # some at the same moment, some gaps past the window
        mid = min(0.99, max(0.01, round(mid + rng.choice([-0.02, -0.01, 0.0, 0.01, 0.03]), 2)))
        moves.record({"symbol": "s", "exchanges": [{"exchange": "Kalshi", "bid": mid - 0.005, "ask": mid + 0.005}]}, now=now)
        for seconds in (1.0, 2.0, 10.0):
            later = now + rng.choice([0.0, 0.2, 0.9])
            assert moves.swing("s", "Kalshi", seconds, later) == moves.swing_plain("s", "Kalshi", seconds, later)


def test_each_new_price_times_its_trading_its_books_and_the_screens_and_all_of_it(source) -> None:
    from trading import latency
    latency.reset()
    source.auto.on = False
    source.publish(far())
    found = latency.snapshot()["metrics"]
    assert {name: found[name]["count"] for name in ("tick", "tape", "screens", "update")} == {"tick": 1, "tape": 1, "screens": 1, "update": 1}
    assert found["update"]["worst"] >= max(found[n]["worst"] for n in ("tick", "tape", "screens"))
