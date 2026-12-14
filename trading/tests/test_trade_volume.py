import asyncio
import json

import pytest

from trading import auto_trader, trade_volume
from trading import broadcaster as bc


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def test_five_minute_volume_counts_only_the_last_five_minutes() -> None:
    clock = Clock()
    volume = trade_volume.RecentVolume(clock=clock)
    volume.add("KX-A", 10)
    clock.now += 200
    volume.add("KX-A", 5)
    volume.add("KX-B", 0)  # nothing traded: not kept
    assert volume.get("KX-A") == 15 and volume.get("KX-B") == 0 and volume.get(None) == 0
    clock.now += 150  # the first trade is now 350 s old
    assert volume.get("KX-A") == 5
    clock.now += 200
    assert volume.get("KX-A") == 0 and "KX-A" not in volume.trades


class FakeSocket:
    """Stands in for a websocket: records what's sent, then yields the messages given."""

    def __init__(self, messages: list[dict]) -> None:
        self.sent: list[dict] = []
        self.messages = messages

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc) -> None:
        return None

    async def send(self, text: str) -> None:
        self.sent.append(json.loads(text))

    def __aiter__(self):
        async def messages():
            for message in self.messages:
                yield json.dumps(message)
        return messages()


class Key:
    def headers(self) -> dict:
        return {}

    def signed(self, method: str, path: str) -> dict:
        return {}


def test_kalshi_trades_come_from_one_subscription_for_every_market(monkeypatch) -> None:
    socket = FakeSocket([
        {"type": "subscribed", "msg": {"channel": "trade", "sid": 1}},
        {"type": "trade", "sid": 1, "seq": 1, "msg": {"market_ticker": "KXBTC15M-X", "count_fp": "136.00",
                                                      "yes_price_dollars": "0.3600", "taker_side": "no"}},
        {"type": "trade", "sid": 1, "seq": 2, "msg": {"market_ticker": "KXNFLGAME-Y", "count_fp": "2.50"}},
    ])
    monkeypatch.setattr(trade_volume.websockets, "connect", lambda *a, **k: socket)
    trades: list = []
    prints: list = []
    asyncio.run(trade_volume.kalshi_trades(Key(), lambda m, c: trades.append((m, c)), on_print=lambda *p: prints.append(p)))
    assert socket.sent == [{"id": 1, "cmd": "subscribe", "params": {"channels": ["trade"]}}]  # no markets named: all
    assert trades == [("KXBTC15M-X", 136.0), ("KXNFLGAME-Y", 2.5)]
    assert prints == [("Kalshi", "KXBTC15M-X", 0.36, 136.0, "sell")]  # the taker bought NO: sold YES (one with no price: no print)


def test_a_kalshi_error_ends_the_feed(monkeypatch) -> None:
    socket = FakeSocket([{"type": "error", "msg": {"code": 14, "msg": "bad"}}])
    monkeypatch.setattr(trade_volume.websockets, "connect", lambda *a, **k: socket)
    with pytest.raises(RuntimeError, match="Kalshi error 14"):
        asyncio.run(trade_volume.kalshi_trades(Key(), lambda m, c: None))


def test_polymarket_trades_are_subscribed_in_batches(monkeypatch) -> None:
    monkeypatch.setattr(trade_volume, "POLYMARKET_BATCH", 100)
    socket = FakeSocket([
        {"requestId": "trades-0", "subscriptionType": "SUBSCRIPTION_TYPE_TRADE",
         "trade": {"marketSlug": "m-3", "price": {"value": "0.555", "currency": "USD"},
                   "quantity": {"value": "40", "currency": "USD"}, "tradeTime": "2026-12-11T18:00:00Z",
                   "maker": {"side": "ORDER_SIDE_BUY"}, "taker": {"side": "ORDER_SIDE_SELL"}}},
        {"marketData": {"marketSlug": "m-3"}},  # not a trade
    ])
    monkeypatch.setattr(trade_volume.websockets, "connect", lambda *a, **k: socket)
    trades: list = []
    markets = [f"m-{i}" for i in range(150)]
    prints: list = []
    asyncio.run(trade_volume.polymarket_trades(Key(), markets, lambda m, c: trades.append((m, c)), on_print=lambda *p: prints.append(p)))
    assert [s["subscribe"]["marketSlugs"] for s in socket.sent] == [markets[:100], markets[100:]]
    assert {s["subscribe"]["subscriptionType"] for s in socket.sent} == {"SUBSCRIPTION_TYPE_TRADE"}
    assert trades == [("m-3", 40.0)]
    assert prints == [("Polymarket", "m-3", 0.555, 40.0, "sell")]


def test_polymarket_is_subscribed_again_when_its_markets_change(monkeypatch) -> None:
    subscribed: list = []

    async def trades(key, markets, on_trade, url=None, on_print=None) -> None:
        subscribed.append(markets)
        await asyncio.sleep(10)

    monkeypatch.setattr(trade_volume, "polymarket_trades", trades)
    wanted = [["b", "a"], ["a", "b"], ["a", "b", "c"]]  # the same twice (in another order), then one more

    def markets() -> list[str]:
        return wanted[0] if len(wanted) == 1 else wanted.pop(0)

    async def run() -> None:
        task = asyncio.create_task(trade_volume.follow_polymarket(Key(), markets, lambda m, c: None, check=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert subscribed[:2] == [["a", "b"], ["a", "b", "c"]]


def test_more_markets_than_a_connection_takes_get_more_connections(monkeypatch) -> None:
    subscribed: list = []

    async def trades(key, markets, on_trade, url=None, on_print=None) -> None:
        subscribed.append(markets)
        await asyncio.sleep(10)

    monkeypatch.setattr(trade_volume, "polymarket_trades", trades)
    monkeypatch.setattr(trade_volume, "POLYMARKET_BATCH", 2)
    monkeypatch.setattr(trade_volume, "POLYMARKET_SUBSCRIPTIONS", 2)  # 4 markets a connection
    markets = [f"m-{i}" for i in range(9)]

    async def run() -> None:
        task = asyncio.create_task(trade_volume.follow_polymarket(Key(), lambda: markets, lambda m, c: None, check=0.01))
        await asyncio.sleep(0.05)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(run())
    assert sorted(map(len, subscribed)) == [1, 4, 4] and sorted(sum(subscribed, [])) == sorted(markets)


def test_the_auto_trader_ranks_by_five_minute_volume_when_set() -> None:
    fees = {"Kalshi": 0.07, "Polymarket": 0.0695}
    markets = [{"symbol": "Busy all day", "volume": 9000, "volume_5m": 0, "fees": fees},
               {"symbol": "Busy now", "volume": 100, "volume_5m": 500, "fees": fees},
               {"symbol": "Quiet", "volume": 50, "volume_5m": 0, "fees": fees}]
    trader = auto_trader.AutoTrader()
    trader.settings = auto_trader.Settings(quantity=1, top=2)
    assert trader.select(markets) == ["Busy all day", "Busy now"]
    trader.settings = auto_trader.Settings(quantity=1, top=2, rank_by="5m")
    assert trader.select(markets) == ["Busy now", "Busy all day"]  # ties on 5 minutes: by total volume


def test_rank_by_is_checked() -> None:
    assert auto_trader.check_settings(1, 0.02, 0, 25, "5m").rank_by == "5m"
    assert auto_trader.check_settings(1, 0.02, 0, 25).rank_by == "total"
    with pytest.raises(ValueError, match="ranked by"):
        auto_trader.check_settings(1, 0.02, 0, 25, "1h")


def test_tradeable_markets_carry_both_platforms_five_minute_volume() -> None:
    from prediction_markets import extras

    source = bc.GameBroadcaster()
    pair = extras.Pair(symbol="BTC up 15m", title="", group=extras.BTC_GROUP, kind="15 min", kalshi_series="KXBTC15M",
                       kalshi_ticker="KXBTC15M-X", polymarket_market="btc-updown-15m-x", polymarket_is_yes=True,
                       volume=1000, start="2999-01-01T00:00:00+00:00", links=())
    source.known_pairs[pair.symbol] = pair
    source.traded_5m["Kalshi"].add("KXBTC15M-X", 30)
    source.traded_5m["Polymarket"].add("btc-updown-15m-x", 12.5)
    market = next(m for m in source.tradeable() if m["symbol"] == "BTC up 15m")
    assert market["volume_5m"] == 42.5 and market["volume_5m_by"] == {"Kalshi": 30, "Polymarket": 12.5}
    source.options = auto_trader.Options(instrument_groups=["btc_15m"])
    assert source.volume_markets() == ["btc-updown-15m-x"]
