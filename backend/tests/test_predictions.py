import asyncio
import contextlib
import json
from datetime import date

import httpx
from prediction_markets import compare, kalshi, polymarket

from app import predictions

KALSHI_GAME = kalshi.KalshiGame("KXNFLGAME-26NOV29SEASF", "KXNFLGAME", "Seattle vs San Francisco", date(2026, 11, 29),
                                "SEA", "SF", {"SEA": "Seattle", "SF": "San Francisco"}, {}, 1000.0, 0.53)
POLY_GAME = polymarket.PolymarketGame("nfl-sea-sf-2026-11-29", "Seahawks vs. 49ers", None,
                                      {"SEA": "Seahawks", "SF": "49ers"}, {"SEA": "a", "SF": "b"})


def quote(bid: float, ask: float) -> dict:
    return {"bid": bid, "bid_quantity": 10.0, "ask": ask, "ask_quantity": 20.0, "open": True}


def messages(source: predictions.GameBroadcaster) -> list[tuple[str | None, object]]:
    """The initial messages as (event, data)."""
    out = []
    for message in source.initial_messages():
        lines = dict(line.split(": ", 1) for line in message.strip().split("\n"))
        out.append((lines.get("event"), json.loads(lines["data"])))
    return out


def run_briefly(monkeypatch, kalshi_prices, poly_prices) -> predictions.GameBroadcaster:
    """Run the price loop for a moment against stand-in platforms."""

    async def find(client, skip=frozenset()):
        return compare.Matchup(KALSHI_GAME, POLY_GAME)

    monkeypatch.setattr(compare, "find_matchup", find)
    monkeypatch.setattr(kalshi, "prices", kalshi_prices)
    monkeypatch.setattr(polymarket, "prices", poly_prices)

    async def main() -> predictions.GameBroadcaster:
        source = predictions.GameBroadcaster()
        source.subscribe()
        task = asyncio.create_task(predictions.run_prices(source, poll=0.01))
        for _ in range(500):  # until both teams are in (creating the HTTP client takes a moment)
            await asyncio.sleep(0.01)
            if source.sent or task.done():
                break
        await asyncio.sleep(0.05)  # a few more rounds
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return source

    return asyncio.run(main())


def test_streams_the_game_and_each_team_compared_across_platforms(monkeypatch) -> None:
    async def k(client, game):
        return {"SEA": quote(0.52, 0.53), "SF": quote(0.49, 0.50)}

    async def p(client, game):
        return {"SEA": quote(0.53, 0.54), "SF": quote(0.46, 0.47)}

    source = run_briefly(monkeypatch, k, p)
    sent = messages(source)
    assert sent[0] == ("game", compare.game_info(compare.Matchup(KALSHI_GAME, POLY_GAME)))
    status = dict(sent)["status"]
    assert {s["exchange"]: s["state"] for s in status} == {"Kalshi": "live", "Polymarket": "live"}
    teams = {data["symbol"]: data for event, data in sent if event is None}
    assert set(teams) == {"Seahawks win"}  # only the first-listed team
    assert teams["Seahawks win"]["best_bid"]["exchange"] == "Polymarket"
    assert teams["Seahawks win"]["crossed"] is False


def test_one_platform_failing_keeps_the_other_and_says_so(monkeypatch) -> None:
    async def k(client, game):
        raise httpx.ConnectError("down")

    async def p(client, game):
        return {"SEA": quote(0.53, 0.54), "SF": quote(0.46, 0.47)}

    source = run_briefly(monkeypatch, k, p)
    sent = messages(source)
    status = {s["exchange"]: s for s in dict(sent)["status"]}
    assert status["Kalshi"]["state"] == "reconnecting" and "ConnectError" in status["Kalshi"]["message"]
    assert status["Polymarket"]["state"] == "live"
    team = next(data for event, data in sent if event is None)
    assert [q["exchange"] for q in team["exchanges"]] == ["Polymarket"]


def test_a_game_is_watched_until_kalshi_stops_trading_it_then_the_next_is_picked(monkeypatch) -> None:
    next_game = kalshi.KalshiGame("KXNFLGAME-26NOV29NELAC", "KXNFLGAME", "New England vs Los Angeles C",
                                  date(2026, 11, 29), "NE", "LAC", {}, {}, 500.0, 0.6)
    next_poly = polymarket.PolymarketGame("nfl-ne-lac-2026-11-30", "Patriots vs. Chargers", None,
                                          {"NE": "Patriots", "LAC": "Chargers"}, {"NE": "c", "LAC": "d"})
    searches: list[frozenset] = []
    polls = {"count": 0}

    async def find(client, skip=frozenset()):
        searches.append(skip)
        game, poly = (KALSHI_GAME, POLY_GAME) if KALSHI_GAME.event_ticker not in skip else (next_game, next_poly)
        return compare.Matchup(game, poly)

    async def k(client, game):
        polls["count"] += 1
        over = game is KALSHI_GAME and polls["count"] > 3  # the first game ends after a few polls
        codes = (game.away, game.home)
        return {c: {**quote(0.5, 0.51), "open": not over} for c in codes}

    async def p(client, game):
        return {c: quote(0.5, 0.51) for c in game.tokens}

    monkeypatch.setattr(compare, "find_matchup", find)
    monkeypatch.setattr(kalshi, "prices", k)
    monkeypatch.setattr(polymarket, "prices", p)

    async def main() -> predictions.GameBroadcaster:
        source = predictions.GameBroadcaster()
        source.subscribe()
        task = asyncio.create_task(predictions.run_prices(source, poll=0.01))
        for _ in range(500):
            await asyncio.sleep(0.01)
            if source.game and source.game["title"] == "Patriots vs. Chargers" and source.sent:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return source

    source = asyncio.run(main())
    assert source.game["title"] == "Patriots vs. Chargers"
    assert set(source.sent) == {"Patriots win"}  # the old game's team is gone
    assert source.finished == {KALSHI_GAME.event_ticker}
    assert searches == [frozenset(), frozenset({KALSHI_GAME.event_ticker})]  # no searches while a game is on


def test_the_next_viewer_gets_the_same_game(monkeypatch) -> None:
    async def find(client, skip=frozenset()):
        raise AssertionError("shouldn't look for another game while one is on")

    async def k(client, game):
        return {c: {**quote(0.5, 0.51), "open": True} for c in ("SEA", "SF")}

    monkeypatch.setattr(compare, "find_matchup", find)
    monkeypatch.setattr(kalshi, "prices", k)
    monkeypatch.setattr(polymarket, "prices", k)

    async def main() -> predictions.GameBroadcaster:
        source = predictions.GameBroadcaster()
        source.matchup = compare.Matchup(KALSHI_GAME, POLY_GAME)  # picked while an earlier viewer watched
        source.reset()  # everyone left
        source.subscribe()
        task = asyncio.create_task(predictions.run_prices(source, poll=0.01))
        for _ in range(500):
            await asyncio.sleep(0.01)
            if source.sent:
                break
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return source

    source = asyncio.run(main())
    assert source.game["title"] == "Seahawks vs. 49ers"


def test_reset_forgets_the_game() -> None:
    source = predictions.GameBroadcaster()
    source.publish_game({"title": "x"})
    source.reset()
    assert source.game is None
    assert messages(source)[0] == ("game", None)


def test_quotes_are_sent_on_price_changes_and_size_changes_over_1000() -> None:
    old = {"exchange": "Kalshi", "bid": "0.52", "bid_quantity": "68000.0", "ask": "0.53", "ask_quantity": "4400000.0"}
    assert not predictions.price_or_size_changed(old, {**old, "bid_quantity": "68900.0"})
    assert predictions.price_or_size_changed(old, {**old, "bid_quantity": "69100.0"})
    assert predictions.price_or_size_changed(old, {**old, "ask_quantity": "4398000.0"})
    assert predictions.price_or_size_changed(old, {**old, "bid": "0.51"})
    assert predictions.price_or_size_changed(None, old)  # a new platform


def test_the_broadcaster_sends_a_size_only_change_over_1000() -> None:
    async def main() -> list[str]:
        source = predictions.GameBroadcaster()
        source.min_interval = 0
        queue = source.subscribe()
        team = {"symbol": "Seahawks win", "best_bid": None, "best_ask": None, "spread": None, "crossed": False,
                "exchanges": [{"exchange": "Kalshi", "bid": "0.52", "bid_quantity": "68000.0", "ask": "0.53",
                               "ask_quantity": "100.0", "timestamp": "t1"}]}
        source.publish(team)
        small = {**team, "exchanges": [{**team["exchanges"][0], "bid_quantity": "68500.0", "timestamp": "t2"}]}
        source.publish(small)
        big = {**team, "exchanges": [{**team["exchanges"][0], "bid_quantity": "70000.0", "timestamp": "t3"}]}
        source.publish(big)
        return [queue.get_nowait() for _ in range(queue.qsize())]

    sent = asyncio.run(main())
    assert len(sent) == 2  # the first snapshot, then the big size change (the small one isn't sent)
    assert "event: update" in sent[1] and "70000.0" in sent[1]
