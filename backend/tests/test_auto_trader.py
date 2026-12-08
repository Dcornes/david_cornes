"""The auto trader, with fake prices and a fake order sender: nothing reaches an exchange."""

import asyncio
import concurrent.futures

import pytest

from app import auto_trader, order_sender, order_store, predictions
from app.auto_trader import Rule
from tests.test_paper_trading import snapshot

RATES = {"Kalshi": 0.07, "Polymarket": 0.0}  # Kalshi at a 50¢ mid: 1.75¢ a contract


def test_breakeven_is_both_fees_at_the_mids() -> None:
    s = snapshot((0.49, 100, 0.51, 100), (0.53, 100, 0.55, 100))
    assert auto_trader.breakeven(s, RATES) == pytest.approx(0.0175)
    assert auto_trader.breakeven(s, {"Kalshi": None, "Polymarket": 0.0}) is None


def test_it_trades_only_past_breakeven_plus_the_edge() -> None:
    rule = Rule("Cowboys win", True, 10, 2.0)  # 1.75¢ + 2¢: buy at −3.75¢ or lower, sell at +3.75¢ or higher
    near = snapshot((0.49, 100, 0.51, 100), (0.53, 100, 0.55, 100))  # ask 51 − 53 = −2¢
    assert auto_trader.decide(rule, near, paper_depth(near), RATES) is None
    far = snapshot((0.49, 100, 0.51, 100), (0.55, 100, 0.56, 100))  # ask 51 − 55 = −4¢
    assert auto_trader.decide(rule, far, paper_depth(far), RATES) == ("buy", -0.0375)
    high = snapshot((0.49, 100, 0.51, 100), (0.44, 100, 0.45, 100))  # bid 49 − 45 = +4¢
    assert auto_trader.decide(rule, high, paper_depth(high), RATES) == ("sell", 0.0375)


def test_rules_take_whole_contracts_and_a_sane_edge() -> None:
    assert auto_trader.check_rule(5, 1.234) == (5, 1.23)
    for quantity, edge in ((2.5, 1), (-1, 1), (5, -1), (5, 99)):
        with pytest.raises(ValueError):
            auto_trader.check_rule(quantity, edge)


def paper_depth(s: dict) -> dict:
    from app import paper_trading
    return paper_trading.top_depth(s)


@pytest.fixture
def source(monkeypatch):
    """A broadcaster with live trading on, money on both platforms, and a fake order sender that
    answers each leg as `answers` says."""
    monkeypatch.setattr(predictions.paper_trading, "enabled", lambda: True)
    # just keep the latest prices: the streaming to screens isn't what's tested here
    monkeypatch.setattr(predictions.QuoteBroadcaster, "publish", lambda self, s: self.latest.__setitem__(s["symbol"], s))
    source = predictions.GameBroadcaster()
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
    source.auto.on = True
    source.auto.rules["Cowboys win"] = Rule("Cowboys win", True, 10, 2.0)
    return source


def far() -> dict:
    return snapshot((0.49, 100, 0.51, 100), (0.55, 100, 0.56, 100))  # ask −4¢: past −3.75¢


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
    assert source.sent == [] and "Not enough on Polymarket" in source.auto.rules["Cowboys win"].note


def test_it_stops_if_live_trading_is_off(source, monkeypatch) -> None:
    monkeypatch.setattr(source, "live_status", lambda: {"on": False, "available": True, "reasons": []})
    asyncio.run(asyncio.sleep(0, source.publish(far())))
    assert source.sent == [] and source.auto.on is False and source.auto.reason == "Live trading is off"


def test_nothing_rests_after_an_auto_trade(source) -> None:
    thin = snapshot((0.49, 100, 0.51, 4), (0.55, 100, 0.56, 100))  # only 4 contracts on Kalshi's ask

    async def run():
        source.publish(thin)
        await settle(source)

    asyncio.run(run())
    first = source.paper.orders[0]
    assert first.filled == 4 and first.status == "cancelled" and first.reason == "auto: rest not there"


def test_the_auto_trader_needs_live_trading_on(monkeypatch) -> None:
    from tests.test_order_store import local_client
    from app.paper_trading import PaperTrader

    monkeypatch.setattr(predictions.broadcaster, "auto", auto_trader.AutoTrader())
    monkeypatch.setattr(predictions.broadcaster, "live_status", lambda: {"on": False, "available": False, "reasons": []})
    client = local_client(monkeypatch, PaperTrader())
    response = client.post("/api/predictions/trading/auto", json={"on": True})
    assert response.status_code == 409 and "live trading" in response.json()["detail"]
    assert client.get("/api/predictions/trading/auto").json()["on"] is False


def test_a_rule_is_saved_for_a_market_in_the_picker(monkeypatch) -> None:
    from tests.test_order_store import local_client
    from app.paper_trading import PaperTrader

    saved: list = []
    monkeypatch.setattr(predictions.broadcaster, "auto", auto_trader.AutoTrader())
    monkeypatch.setattr(predictions.broadcaster, "games", lambda: [{"symbol": "Cowboys win", "id": "G", "title": "DAL@SEA"}])
    monkeypatch.setattr(auto_trader, "save_rule", lambda rule: saved.append((rule.symbol, rule.enabled, rule.quantity, rule.edge_cents)))
    client = local_client(monkeypatch, PaperTrader())
    ok = client.put("/api/predictions/trading/auto/rules/Cowboys win", json={"enabled": True, "quantity": 10, "edge_cents": 2})
    assert ok.status_code == 200 and saved == [("Cowboys win", True, 10, 2.0)]
    assert client.put("/api/predictions/trading/auto/rules/Nobody win", json={"enabled": True, "quantity": 10, "edge_cents": 2}).status_code == 404
    assert client.put("/api/predictions/trading/auto/rules/Cowboys win", json={"enabled": True, "quantity": 1.5, "edge_cents": 2}).status_code == 422
