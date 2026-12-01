import asyncio
import contextlib
import json
from datetime import date

import httpx
from prediction_markets import compare, kalshi, kalshi_ws, polymarket, polymarket_ws  # noqa: F401

from app import predictions


def game(away: str, home: str, away_name: str, home_name: str, volume: float) -> compare.Matchup:
    ticker = f"KXNFLGAME-26NOV29{away}{home}"
    return compare.Matchup(
        kalshi.KalshiGame(ticker, "KXNFLGAME", f"{away} vs {home}", date(2026, 11, 29), away, home, {},
                          {away: f"{ticker}-{away}", home: f"{ticker}-{home}"}, volume, 0.5),
        polymarket.PolymarketGame(f"nfl-{away.lower()}-{home.lower()}-2026-11-29", f"{away_name} vs. {home_name}", None,
                                  {away: away_name, home: home_name}, {away: f"{away}-t", home: f"{home}-t"}),
    )


SEA_SF = game("SEA", "SF", "Seahawks", "49ers", 900.0)
NYG_IND = game("NYG", "IND", "Giants", "Colts", 800.0)
BAL_HOU = game("BAL", "HOU", "Ravens", "Texans", 700.0)
NE_LAC = game("NE", "LAC", "Patriots", "Chargers", 600.0)
ALL = [SEA_SF, NYG_IND, BAL_HOU, NE_LAC]  # most traded first


def quote(bid: float, ask: float, open: bool = True) -> dict:
    return {"bid": bid, "bid_quantity": 10.0, "ask": ask, "ask_quantity": 20.0, "open": open}


def messages(source: predictions.GameBroadcaster) -> list[tuple[str | None, object]]:
    """The initial messages as (event, data)."""
    out = []
    for message in source.initial_messages():
        lines = dict(line.split(": ", 1) for line in message.strip().split("\n"))
        out.append((lines.get("event"), json.loads(lines["data"])))
    return out


def stand_ins(monkeypatch, over: set[str] = frozenset(), kalshi_down: bool = False, kalshi_key: bool = False) -> list[frozenset]:
    """Fake platforms: every game priced alike; games in `over` have stopped trading on Kalshi.
    Polymarket streams over its (fake) websocket; Kalshi too with `kalshi_key`, else it's polled.
    Returns the `skip` sets the searches were given."""
    searches: list[frozenset] = []

    async def poly_stream(tokens, on_quote, url=None):
        for token in tokens:
            on_quote(token, quote(0.53, 0.54))
        await asyncio.Event().wait()  # stays connected

    async def kalshi_stream(key, tickers, on_quote, url=None):
        for ticker in tickers:
            on_quote(ticker, quote(0.51, 0.52))
        await asyncio.Event().wait()

    monkeypatch.setattr(polymarket_ws, "stream", poly_stream)
    monkeypatch.setattr(kalshi_ws, "stream", kalshi_stream)
    monkeypatch.setattr(kalshi_ws.KalshiKey, "from_env", classmethod(lambda cls: object() if kalshi_key else None))
    monkeypatch.setattr(predictions, "POLL_SECONDS", 0.01)

    async def find(client, count, skip=frozenset(), taken=frozenset()):
        searches.append(skip)
        return [m for m in ALL if m.kalshi.event_ticker not in skip][:count]

    async def k(client, games):
        if kalshi_down:
            raise httpx.ConnectError("down")
        return {g.event_ticker: {g.away: quote(0.52, 0.53, g.event_ticker not in over),
                                 g.home: quote(0.47, 0.48, g.event_ticker not in over)} for g in games}

    monkeypatch.setattr(compare, "find_matchups", find)
    async def series_rate(client, series):
        return 0.07

    monkeypatch.setattr(kalshi, "prices", k)
    monkeypatch.setattr(kalshi, "series_taker_rate", series_rate)
    return searches


def run_until(source: predictions.GameBroadcaster, done) -> predictions.GameBroadcaster:
    """Run the price loop against the stand-ins until done(source) (creating the HTTP client
    takes a moment), then a few more rounds."""

    async def main() -> predictions.GameBroadcaster:
        source.min_interval = 0  # send every change at once (normally at most one a second)
        source.subscribe()
        task = asyncio.create_task(predictions.run_prices(source, check=0.02))
        for _ in range(500):
            await asyncio.sleep(0.01)
            if done(source) or task.done():
                break
        await asyncio.sleep(0.05)
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        return source

    return asyncio.run(main())


def test_streams_the_three_most_traded_games(monkeypatch) -> None:
    stand_ins(monkeypatch)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3)
    sent = messages(source)
    event, games = sent[0]
    assert event == "games"
    assert [g["title"] for g in games] == ["Seahawks vs. 49ers", "Giants vs. Colts", "Ravens vs. Texans"]
    assert [g["symbol"] for g in games] == ["Seahawks win", "Giants win", "Ravens win"]
    status = dict(sent)["status"]
    assert {s["exchange"]: s["state"] for s in status} == {"Kalshi": "live", "Polymarket": "live"}
    snapshots = {data["symbol"]: data for event, data in sent if event is None}
    assert set(snapshots) == {"Seahawks win", "Giants win", "Ravens win"}  # the first-listed team of each
    assert snapshots["Seahawks win"]["best_bid"]["exchange"] == "Polymarket"


def test_a_game_that_ends_is_replaced_by_the_next_most_traded(monkeypatch) -> None:
    searches = stand_ins(monkeypatch, over={SEA_SF.kalshi.event_ticker})
    source = run_until(predictions.GameBroadcaster(), lambda s: "Patriots win" in s.sent)
    titles = [g["title"] for g in source.games()]
    assert titles == ["Giants vs. Colts", "Ravens vs. Texans", "Patriots vs. Chargers"]
    assert "Seahawks win" not in source.sent and "Seahawks win" not in source.latest  # gone for new viewers
    assert source.finished == {SEA_SF.kalshi.event_ticker}
    # The first search fills three places; the next skips the games on show and the one that ended.
    assert searches[0] == frozenset()
    assert searches[1] == frozenset(m.kalshi.event_ticker for m in ALL[:3])


def test_one_platform_failing_keeps_the_other_and_says_so(monkeypatch) -> None:
    stand_ins(monkeypatch, kalshi_down=True)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3)
    sent = messages(source)
    status = {s["exchange"]: s for s in dict(sent)["status"]}
    assert status["Kalshi"]["state"] == "reconnecting" and "ConnectError" in status["Kalshi"]["message"]
    assert status["Polymarket"]["state"] == "live"
    snapshot = next(data for event, data in sent if event is None)
    assert [q["exchange"] for q in snapshot["exchanges"]] == ["Polymarket"]
    assert len(source.games()) == 3  # no answer from Kalshi isn't "the game is over"


def test_the_next_viewer_gets_the_same_games(monkeypatch) -> None:
    searches = stand_ins(monkeypatch)
    source = predictions.GameBroadcaster()
    source.matchups = [NE_LAC, BAL_HOU, NYG_IND]  # picked while an earlier viewer watched
    source.reset()  # everyone left
    run_until(source, lambda s: len(s.sent) == 3)
    assert [g["title"] for g in source.games()] == ["Patriots vs. Chargers", "Ravens vs. Texans", "Giants vs. Colts"]
    assert searches == []  # three games on show: no search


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


def test_remove_forgets_a_symbol() -> None:
    source = predictions.GameBroadcaster()
    source.publish({"symbol": "Seahawks win", "exchanges": [], "best_bid": None, "best_ask": None,
                    "spread": None, "crossed": False})
    source.crosses.record({"symbol": "Seahawks win", "crossed": True, "best_bid": {"price": "0.6", "exchange": "Kalshi"},
                           "best_ask": {"price": "0.5", "exchange": "Polymarket"}})
    source.history.record({"symbol": "Seahawks win", "exchanges": []})
    assert source.history.points and source.history.unsaved
    source.remove("Seahawks win")
    assert "Seahawks win" not in source.sent and "Seahawks win" not in source.latest
    # Nothing is left for the team's next game, which has the same symbol.
    assert source.crosses.buckets == {} and source.history.points == {} and source.history.unsaved == []


def test_late_prices_for_a_game_that_ended_are_ignored() -> None:
    source = predictions.GameBroadcaster()
    source.matchups = [SEA_SF]
    feeds = predictions.GameFeeds(source, predictions.FeedHealth(source), [SEA_SF], None, None)
    source.matchups = []  # it ended, but its feeds are still connected
    feeds.update("Polymarket", SEA_SF, quote(0.99, 1.0))
    assert source.latest == {} and source.history.points == {}


def test_kalshi_streams_over_its_websocket_with_a_key(monkeypatch) -> None:
    stand_ins(monkeypatch, kalshi_key=True)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3)
    snapshot = next(data for event, data in messages(source) if event is None)
    kalshi_quote = next(q for q in snapshot["exchanges"] if q["exchange"] == "Kalshi")
    assert kalshi_quote["bid"] == "0.51"  # from the websocket stand-in, not the REST one (0.52)


def test_a_dropped_websocket_is_reconnected(monkeypatch) -> None:
    stand_ins(monkeypatch)
    monkeypatch.setattr(predictions, "RECONNECT_SECONDS", (0.01, 0.02))
    attempts = {"count": 0}

    async def flaky(tokens, on_quote, url=None):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise OSError("connection reset")
        for token in tokens:
            on_quote(token, quote(0.53, 0.54))
        await asyncio.Event().wait()

    monkeypatch.setattr(polymarket_ws, "stream", flaky)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3
                       and any(f["exchange"] == "Polymarket" and f["state"] == "live" for f in s.feeds))
    assert attempts["count"] == 3
    assert {f["exchange"]: f["state"] for f in source.feeds}["Polymarket"] == "live"


def test_errors_are_logged_with_their_http_code() -> None:
    def reply(status: int, headers: dict | None = None) -> httpx.HTTPStatusError:
        request = httpx.Request("GET", "https://example.com")
        return httpx.HTTPStatusError("", request=request, response=httpx.Response(status, headers=headers, request=request))

    assert predictions.describe(reply(429, {"Retry-After": "2"})) == "HTTP 429, retry after 2"
    assert predictions.describe(reply(503)) == "HTTP 503"
    assert predictions.describe(httpx.ConnectTimeout("")) == "ConnectTimeout"


def test_the_background_is_on_by_default_only_on_render(monkeypatch) -> None:
    monkeypatch.delenv("PREDICTIONS_BACKGROUND", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    assert not predictions.background_enabled()
    monkeypatch.setenv("RENDER", "true")
    assert predictions.background_enabled()
    monkeypatch.setenv("PREDICTIONS_BACKGROUND", "0")
    assert not predictions.background_enabled()


def live_feeds(matchups: list[compare.Matchup]) -> tuple[predictions.GameBroadcaster, predictions.GameFeeds]:
    source = predictions.GameBroadcaster()
    source.min_interval = 0
    source.matchups = list(matchups)
    return source, predictions.GameFeeds(source, predictions.FeedHealth(source), matchups, None, None)


def test_a_dropped_platforms_old_prices_arent_compared_with_new_ones() -> None:
    source, feeds = live_feeds([SEA_SF])
    feeds.update("Kalshi", SEA_SF, quote(0.60, 0.61))
    feeds.update("Polymarket", SEA_SF, quote(0.60, 0.61))
    feeds.lost("Kalshi", "connection closed")
    assert [q["exchange"] for q in source.latest["Seahawks win"]["exchanges"]] == ["Polymarket"]
    feeds.update("Polymarket", SEA_SF, quote(0.50, 0.51))  # would cross Kalshi's old 60 cent bid
    snapshot = source.latest["Seahawks win"]
    assert snapshot["crossed"] is False and snapshot["max_cross"] is None
    assert {f["exchange"]: f["state"] for f in source.feeds} == {"Kalshi": "reconnecting", "Polymarket": "live"}
    feeds.update("Kalshi", SEA_SF, quote(0.50, 0.51))  # back, with its current price
    assert len(source.latest["Seahawks win"]["exchanges"]) == 2


def test_chart_points_need_both_platforms() -> None:
    source, feeds = live_feeds([SEA_SF])
    feeds.update("Polymarket", SEA_SF, quote(0.53, 0.54))
    assert source.history.points == {}
    feeds.update("Kalshi", SEA_SF, quote(0.52, 0.53))
    assert source.history.points["Seahawks win"][0][1] == {"Kalshi": [0.52, 0.53], "Polymarket": [0.53, 0.54]}


def test_quiet_games_still_get_chart_points_but_only_with_both_platforms_live() -> None:
    source, feeds = live_feeds([SEA_SF])
    now = [1_700_000_000.0]
    source.history.clock = lambda: now[0]
    feeds.update("Kalshi", SEA_SF, quote(0.52, 0.53))
    feeds.update("Polymarket", SEA_SF, quote(0.53, 0.54))

    async def sample() -> int:
        """Half a minute later, with no new prices: how many points there are."""
        now[0] += 30
        task = asyncio.create_task(predictions.sample_quiet_games(source, every=0.01))
        await asyncio.sleep(0.1)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return len(source.history.points["Seahawks win"])

    assert asyncio.run(sample()) == 2
    feeds.health.set("Kalshi", "reconnecting")
    assert asyncio.run(sample()) == 2  # its price might be old now
    feeds.health.set("Kalshi", "live")
    assert asyncio.run(sample()) == 3


def test_any_error_in_a_stream_reconnects_it(monkeypatch) -> None:
    stand_ins(monkeypatch, kalshi_key=True)
    monkeypatch.setattr(predictions, "RECONNECT_SECONDS", (0.01, 0.02))
    attempts = {"count": 0}

    async def odd_reply_first(key, tickers, on_quote, url=None):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TypeError("an unexpected message")
        for ticker in tickers:
            on_quote(ticker, quote(0.51, 0.52))
        await asyncio.Event().wait()

    monkeypatch.setattr(kalshi_ws, "stream", odd_reply_first)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.history.points) == 3)
    assert attempts["count"] == 2 and len(source.history.points) == 3


def run_predictions_unwatched(monkeypatch, run_prices, seconds: float = 0.2) -> predictions.GameBroadcaster:
    """Run run_predictions for a moment with nobody watching."""
    monkeypatch.setattr(predictions, "run_prices", run_prices)
    source = predictions.GameBroadcaster()

    async def main() -> None:
        task = asyncio.create_task(predictions.run_predictions(source, restart=0.01))
        await asyncio.sleep(seconds)
        assert not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    return source


def test_prices_stream_with_nobody_watching_only_in_background_mode_with_a_key(monkeypatch) -> None:
    for enabled, has_key, streams in (("1", True, True), ("0", True, False), ("1", False, False)):
        started = []

        async def run_prices(source):
            started.append(True)
            await asyncio.Event().wait()

        monkeypatch.setenv("PREDICTIONS_BACKGROUND", enabled)
        stand_ins(monkeypatch, kalshi_key=has_key)
        run_predictions_unwatched(monkeypatch, run_prices)
        assert bool(started) is streams, (enabled, has_key)


def test_background_streaming_starts_again_if_it_fails(monkeypatch) -> None:
    starts = []

    async def run_prices(source):
        starts.append(dict(source.latest))
        source.latest["Seahawks win"] = {}  # a price from before the failure
        if len(starts) < 3:
            raise KeyError("an unexpected reply")
        await asyncio.Event().wait()

    monkeypatch.setenv("PREDICTIONS_BACKGROUND", "1")
    stand_ins(monkeypatch, kalshi_key=True)
    run_predictions_unwatched(monkeypatch, run_prices)
    assert starts == [{}, {}, {}]  # started three times, each without the old price


def test_the_key_isnt_used_if_it_cant_be_read(monkeypatch) -> None:
    def broken(cls):
        raise ValueError("not a key")

    monkeypatch.setattr(kalshi_ws.KalshiKey, "from_env", classmethod(broken))
    assert predictions.kalshi_key() is None


def test_fee_rates_are_sent_with_the_games(monkeypatch) -> None:
    stand_ins(monkeypatch)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3 and s.kalshi_rates)
    assert source.kalshi_rates == {"KXNFLGAME": 0.07, "KXNBAGAME": 0.07}
    games = dict(messages(source))["games"]
    assert [g["fees"] for g in games] == [{"Kalshi": 0.07, "Polymarket": None}] * 3  # no Polymarket fees given


def test_prices_stream_without_fees_if_kalshi_wont_give_them(monkeypatch) -> None:
    stand_ins(monkeypatch)

    async def limited(client, series):
        request = httpx.Request("GET", "https://example.com")
        raise httpx.HTTPStatusError("", request=request, response=httpx.Response(429, request=request))

    monkeypatch.setattr(kalshi, "series_taker_rate", limited)
    source = run_until(predictions.GameBroadcaster(), lambda s: len(s.sent) == 3)
    assert len(source.sent) == 3 and source.games()[0]["fees"]["Kalshi"] is None


def test_fees_are_retried_and_kept_after_an_error(monkeypatch) -> None:
    replies = {"KXNFLGAME": [KeyError("series"), 0.07, httpx.ConnectError("down"), 0.14],
               "KXNBAGAME": [0.07, 0.07, 0.07, 0.07]}
    seen, sent = [], []
    source = predictions.GameBroadcaster()

    async def series_rate(client, series):
        if not replies[series]:
            await asyncio.Event().wait()  # no more answers: stop here
        reply = replies[series].pop(0)
        if series == "KXNFLGAME":
            seen.append(dict(source.kalshi_rates))
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(kalshi, "series_taker_rate", series_rate)
    monkeypatch.setattr(source, "publish_games", lambda: sent.append(dict(source.kalshi_rates)))

    async def main() -> None:
        task = asyncio.create_task(predictions.follow_fees(source, None, every=0.01, retry=0.01))
        await asyncio.sleep(0.3)
        assert not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    nba, both = {"KXNBAGAME": 0.07}, {"KXNFLGAME": 0.07, "KXNBAGAME": 0.07}
    assert seen == [{}, nba, both, both]  # the third request failed, and the rate was kept
    assert sent == [nba, both, {**both, "KXNFLGAME": 0.14}]  # only sent when a rate changed
