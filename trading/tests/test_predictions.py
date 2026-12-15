import time
from prediction_markets import compare
import asyncio
import contextlib
import json
from datetime import date

import httpx
from prediction_markets import compare, kalshi, kalshi_ws, polymarket_us as pm_us  # noqa: F401

from trading import broadcaster as bc, common, order_routes, polymarket_us, price_feeds, research_routes, routes


def game(away: str, home: str, away_name: str, home_name: str, volume: float) -> compare.Matchup:
    ticker = f"KXNFLGAME-26NOV29{away}{home}"
    return compare.Matchup(
        kalshi.KalshiGame(ticker, "KXNFLGAME", f"{away} vs {home}", date(2026, 11, 29), away, home, {},
                          {away: f"{ticker}-{away}", home: f"{ticker}-{home}"}, volume, 0.5),
        pm_us.PolymarketUSGame(f"nfl-{away.lower()}-{home.lower()}-2026-11-29",
                               f"aec-nfl-{away.lower()}-{home.lower()}-2026-11-29", f"{away_name} vs. {home_name}", None,
                               {away: away_name, home: home_name}, away),
    )


def book(bid: float, ask: float) -> pm_us.MarketBook:
    """A Polymarket US book: YES bid and ask, 10 and 20 contracts."""
    found = pm_us.MarketBook()
    found.replace({"bids": [{"px": {"value": str(bid)}, "qty": "10"}], "offers": [{"px": {"value": str(ask)}, "qty": "20"}]})
    return found


SEA_SF = game("SEA", "SF", "Seahawks", "49ers", 900.0)
NYG_IND = game("NYG", "IND", "Giants", "Colts", 800.0)
BAL_HOU = game("BAL", "HOU", "Ravens", "Texans", 700.0)
NE_LAC = game("NE", "LAC", "Patriots", "Chargers", 600.0)
ALL = [SEA_SF, NYG_IND, BAL_HOU, NE_LAC]  # most traded first


def quote(bid: float, ask: float, open: bool = True) -> dict:
    return {"bid": bid, "bid_quantity": 10.0, "ask": ask, "ask_quantity": 20.0, "open": open}


def messages(source: bc.GameBroadcaster) -> list[tuple[str | None, object]]:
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

    async def poly_stream(key, markets, on_book, url=None):
        for market in markets:
            on_book(market, book(0.53, 0.54))
        await asyncio.Event().wait()  # stays connected

    async def kalshi_stream(key, tickers, on_quote, url=None):
        for ticker in tickers:
            on_quote(ticker, quote(0.51, 0.52))
        await asyncio.Event().wait()

    monkeypatch.setattr(pm_us, "stream", poly_stream)
    monkeypatch.setattr(polymarket_us, "key", lambda: object())  # its websocket needs a key
    monkeypatch.setattr(kalshi_ws, "stream", kalshi_stream)
    monkeypatch.setattr(kalshi_ws.KalshiKey, "from_env", classmethod(lambda cls: object() if kalshi_key else None))
    monkeypatch.setattr(price_feeds, "POLL_SECONDS", 0.01)

    async def find(client, count, skip=frozenset(), taken=frozenset(), lookups=None, wanted=frozenset()):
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


def run_until(source: bc.GameBroadcaster, done) -> bc.GameBroadcaster:
    """Run the price loop against the stand-ins until done(source) (creating the HTTP client
    takes a moment), then a few more rounds."""

    async def main() -> bc.GameBroadcaster:
        source.min_interval = 0  # send every change at once (normally at most one a second)
        source.subscribe()
        task = asyncio.create_task(price_feeds.run_prices(source, check=0.02))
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
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3)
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
    source = run_until(bc.GameBroadcaster(), lambda s: "Patriots win" in s.sent)
    titles = [g["title"] for g in source.games()]
    assert titles == ["Giants vs. Colts", "Ravens vs. Texans", "Patriots vs. Chargers"]
    assert "Seahawks win" not in source.sent and "Seahawks win" not in source.latest  # gone for new viewers
    assert source.finished == {SEA_SF.kalshi.event_ticker}
    # The first search fills three places; the next skips the games on show and the one that ended.
    assert searches[0] == frozenset()
    assert searches[1] == frozenset(m.kalshi.event_ticker for m in ALL[:3])


def test_one_platform_failing_keeps_the_other_and_says_so(monkeypatch) -> None:
    stand_ins(monkeypatch, kalshi_down=True)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3)
    sent = messages(source)
    status = {s["exchange"]: s for s in dict(sent)["status"]}
    assert status["Kalshi"]["state"] == "reconnecting" and "ConnectError" in status["Kalshi"]["message"]
    assert status["Polymarket"]["state"] == "live"
    snapshot = next(data for event, data in sent if event is None)
    assert [q["exchange"] for q in snapshot["exchanges"]] == ["Polymarket"]
    assert len(source.games()) == 3  # no answer from Kalshi isn't "the game is over"


def test_the_next_viewer_gets_the_same_games(monkeypatch) -> None:
    searches = stand_ins(monkeypatch)
    source = bc.GameBroadcaster()
    source.matchups = [NE_LAC, BAL_HOU, NYG_IND]  # picked while an earlier viewer watched
    source.reset()  # everyone left
    run_until(source, lambda s: len(s.sent) == 3)
    assert [g["title"] for g in source.games()] == ["Patriots vs. Chargers", "Ravens vs. Texans", "Giants vs. Colts"]
    assert searches == []  # three games on show: no search


def test_quotes_are_sent_on_price_changes_and_size_changes_over_1000() -> None:
    old = {"exchange": "Kalshi", "bid": "0.52", "bid_quantity": "68000.0", "ask": "0.53", "ask_quantity": "4400000.0"}
    assert not bc.price_or_size_changed(old, {**old, "bid_quantity": "68900.0"})
    assert bc.price_or_size_changed(old, {**old, "bid_quantity": "69100.0"})
    assert bc.price_or_size_changed(old, {**old, "ask_quantity": "4398000.0"})
    assert bc.price_or_size_changed(old, {**old, "bid": "0.51"})
    assert bc.price_or_size_changed(None, old)  # a new platform


def test_the_broadcaster_sends_a_size_only_change_over_1000() -> None:
    async def main() -> list[str]:
        source = bc.GameBroadcaster()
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
    source = bc.GameBroadcaster()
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
    source = bc.GameBroadcaster()
    source.matchups = [SEA_SF]
    feeds = price_feeds.GameFeeds(source, price_feeds.FeedHealth(source), [SEA_SF], None, None)
    source.matchups = []  # it ended, but its feeds are still connected
    feeds.update("Polymarket", SEA_SF, quote(0.99, 1.0))
    assert source.latest == {} and source.history.points == {}


def test_kalshi_streams_over_its_websocket_with_a_key(monkeypatch) -> None:
    stand_ins(monkeypatch, kalshi_key=True)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3)
    snapshot = next(data for event, data in messages(source) if event is None)
    kalshi_quote = next(q for q in snapshot["exchanges"] if q["exchange"] == "Kalshi")
    assert kalshi_quote["bid"] == "0.51"  # from the websocket stand-in, not the REST one (0.52)


def test_a_dropped_websocket_is_reconnected(monkeypatch) -> None:
    stand_ins(monkeypatch)
    monkeypatch.setattr(price_feeds, "RECONNECT_SECONDS", (0.01, 0.02))
    attempts = {"count": 0}

    async def flaky(key, markets, on_book, url=None):
        attempts["count"] += 1
        if attempts["count"] < 3:
            raise OSError("connection reset")
        for market in markets:
            on_book(market, book(0.53, 0.54))
        await asyncio.Event().wait()

    monkeypatch.setattr(pm_us, "stream", flaky)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3
                       and any(f["exchange"] == "Polymarket" and f["state"] == "live" for f in s.feeds))
    assert attempts["count"] == 3
    assert {f["exchange"]: f["state"] for f in source.feeds}["Polymarket"] == "live"


def test_errors_are_logged_with_their_http_code() -> None:
    def reply(status: int, headers: dict | None = None) -> httpx.HTTPStatusError:
        request = httpx.Request("GET", "https://example.com")
        return httpx.HTTPStatusError("", request=request, response=httpx.Response(status, headers=headers, request=request))

    assert common.describe(reply(429, {"Retry-After": "2"})) == "HTTP 429, retry after 2"
    assert common.describe(reply(503)) == "HTTP 503"
    assert common.describe(httpx.ConnectTimeout("")) == "ConnectTimeout"


def test_the_background_is_on_by_default_only_on_render(monkeypatch) -> None:
    monkeypatch.delenv("PREDICTIONS_BACKGROUND", raising=False)
    monkeypatch.delenv("RENDER", raising=False)
    assert not price_feeds.background_enabled()
    monkeypatch.setenv("RENDER", "true")
    assert price_feeds.background_enabled()
    monkeypatch.setenv("PREDICTIONS_BACKGROUND", "0")
    assert not price_feeds.background_enabled()


def live_feeds(matchups: list[compare.Matchup]) -> tuple[bc.GameBroadcaster, price_feeds.GameFeeds]:
    source = bc.GameBroadcaster()
    source.min_interval = 0
    source.matchups = list(matchups)
    return source, price_feeds.GameFeeds(source, price_feeds.FeedHealth(source), matchups, None, None)


def test_kalshi_streams_its_own_tickers_and_polymarket_its_own_markets(monkeypatch) -> None:
    subscribed = {}

    async def kalshi_stream(key, tickers, on_quote):
        subscribed["Kalshi"] = tickers

    async def pm_stream(key, markets, on_book):
        subscribed["Polymarket"] = markets

    async def stop(*args):
        raise asyncio.CancelledError

    monkeypatch.setattr(kalshi_ws, "stream", kalshi_stream)
    monkeypatch.setattr(pm_us, "stream", pm_stream)
    monkeypatch.setattr(polymarket_us, "key", lambda: object())
    monkeypatch.setattr(asyncio, "sleep", stop)
    source = bc.GameBroadcaster()
    feeds = price_feeds.GameFeeds(source, price_feeds.FeedHealth(source), [SEA_SF], None, object())
    for run in (feeds.kalshi, feeds.polymarket):
        with contextlib.suppress(asyncio.CancelledError):
            asyncio.run(run())
    assert subscribed == {"Kalshi": ["KXNFLGAME-26NOV29SEASF-SEA"], "Polymarket": ["aec-nfl-sea-sf-2026-11-29"]}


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
        task = asyncio.create_task(price_feeds.sample_quiet_games(source, every=0.01))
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
    monkeypatch.setattr(price_feeds, "RECONNECT_SECONDS", (0.01, 0.02))
    attempts = {"count": 0}

    async def odd_reply_first(key, tickers, on_quote, url=None):
        attempts["count"] += 1
        if attempts["count"] == 1:
            raise TypeError("an unexpected message")
        for ticker in tickers:
            on_quote(ticker, quote(0.51, 0.52))
        await asyncio.Event().wait()

    monkeypatch.setattr(kalshi_ws, "stream", odd_reply_first)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.history.points) == 3)
    assert attempts["count"] == 2 and len(source.history.points) == 3


def run_predictions_unwatched(monkeypatch, run_prices, seconds: float = 0.2) -> bc.GameBroadcaster:
    """Run run_predictions for a moment with nobody watching."""
    monkeypatch.setattr(price_feeds, "run_prices", run_prices)
    source = bc.GameBroadcaster()

    async def main() -> None:
        task = asyncio.create_task(price_feeds.run_predictions(source, restart=0.01))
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
    assert common.kalshi_key() is None


def test_fee_rates_are_sent_with_the_games(monkeypatch) -> None:
    stand_ins(monkeypatch)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3 and s.kalshi_rates)
    assert source.kalshi_rates == {series: 0.07 for series in compare.LEAGUES}  # every league, college too
    games = dict(messages(source))["games"]
    assert [g["fees"] for g in games] == [{"Kalshi": 0.07, "Polymarket": 0.0695}] * 3  # Polymarket US: its API taker rate


def test_prices_stream_without_fees_if_kalshi_wont_give_them(monkeypatch) -> None:
    stand_ins(monkeypatch)

    async def limited(client, series):
        request = httpx.Request("GET", "https://example.com")
        raise httpx.HTTPStatusError("", request=request, response=httpx.Response(429, request=request))

    monkeypatch.setattr(kalshi, "series_taker_rate", limited)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3)
    assert len(source.sent) == 3 and source.games()[0]["fees"]["Kalshi"] is None


def test_fees_are_retried_and_kept_after_an_error(monkeypatch) -> None:
    replies = {"KXNFLGAME": [KeyError("series"), 0.07, httpx.ConnectError("down"), 0.14],
               "KXNBAGAME": [0.07, 0.07, 0.07, 0.07]}
    seen, sent = [], []
    source = bc.GameBroadcaster()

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
        task = asyncio.create_task(price_feeds.follow_fees(source, None, every=0.01, retry=0.01))
        await asyncio.sleep(0.3)
        assert not task.done()
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    nba, both = {"KXNBAGAME": 0.07}, {"KXNFLGAME": 0.07, "KXNBAGAME": 0.07}
    assert seen == [{}, nba, both, both]  # the third request failed, and the rate was kept
    assert sent == [nba, both, {**both, "KXNFLGAME": 0.14}]  # only sent when a rate changed


def test_polymarket_us_books_show_the_shown_teams_side() -> None:
    other = compare.Matchup(SEA_SF.kalshi, pm_us.PolymarketUSGame("e", "m", "", None, {"SEA": "Seahawks", "SF": "49ers"}, "SF"))
    source, feeds = live_feeds([SEA_SF])
    feeds.polymarket_book(SEA_SF.polymarket.market, book(0.53, 0.54))  # the Seahawks are its YES
    assert feeds.quotes["Polymarket"][SEA_SF.kalshi.event_ticker]["bid"] == 0.53
    source, feeds = live_feeds([other])
    feeds.polymarket_book("m", book(0.53, 0.54))  # the 49ers are its YES: the Seahawks' price is 1 - it
    assert {k: feeds.quotes["Polymarket"][SEA_SF.kalshi.event_ticker][k] for k in ("bid", "ask")} == {"bid": 0.46, "ask": 0.47}


def test_without_a_key_polymarket_us_books_are_polled(monkeypatch) -> None:
    stand_ins(monkeypatch)
    monkeypatch.setattr(polymarket_us, "key", lambda: None)

    async def rest_book(client, market):
        return book(0.55, 0.56)

    monkeypatch.setattr(pm_us, "book", rest_book)
    source = run_until(bc.GameBroadcaster(), lambda s: len(s.sent) == 3)
    snapshot = next(data for event, data in messages(source) if event is None)
    assert next(q for q in snapshot["exchanges"] if q["exchange"] == "Polymarket")["bid"] == "0.55"


def test_the_last_traded_spread_turns_polymarkets_other_side_around():
    kalshi_last = {"price": 0.48, "quantity": 10, "at": "t"}
    poly_last = {"price": 0.51, "quantity": 5, "at": "t"}
    assert research_routes.last_spread(kalshi_last, poly_last, True)["spread"] == -0.03
    other = research_routes.last_spread(kalshi_last, poly_last, False)
    assert other["Polymarket"]["price"] == 0.49 and other["spread"] == -0.01
    assert research_routes.last_spread(None, poly_last, True)["spread"] is None


def test_a_platform_down_for_long_cancels_every_working_order_and_alerts(monkeypatch):
    import asyncio
    from trading.paper_trading import PaperTrader
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(bc, "DOWN_SECONDS", 0.05)
    source = bc.GameBroadcaster()
    source.paper = PaperTrader()
    source.paper.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.1, 5)
    sent = []
    monkeypatch.setattr(source, "_broadcast", sent.append)

    async def main():
        source.platform_down("Kalshi", "connection closed")
        source.platform_up("Kalshi")  # back in time: nothing cancelled
        await asyncio.sleep(0.1)
        assert len(source.paper.open_orders()) == 1 and source.alert is None
        source.platform_down("Polymarket", "connection closed")
        await asyncio.sleep(0.1)

    asyncio.run(main())
    assert not source.paper.open_orders() and source.alert["platform"] == "Polymarket" and source.alert["cancelled"] == 1
    assert any("event: alert" in m for m in sent)
    assert source.halted == {"Polymarket": "its prices stopped: connection closed"}


def test_a_platform_whose_books_froze_is_halted_with_the_auto_trader_off_until_they_move(monkeypatch):
    import asyncio
    import pytest
    from fastapi import HTTPException
    from trading.paper_trading import PaperTrader
    monkeypatch.delenv("RENDER", raising=False)
    source = bc.GameBroadcaster()
    source.paper = PaperTrader()
    source.paper.place("Cowboys win", "Kalshi-Polymarket", "buy", -0.1, 5)
    sent = []
    monkeypatch.setattr(source, "_broadcast", sent.append)
    monkeypatch.setattr(bc, "broadcaster", source)
    source.auto.on = True

    source.book_seen("Polymarket")
    frozen_at = source._book_seen["Polymarket"]
    for _ in range(bc.FROZEN_OTHER_UPDATES):
        source.book_seen("Kalshi")
    source.check_frozen(frozen_at + bc.FROZEN_SECONDS - 1)  # not quiet long enough yet
    assert not source.halted and source.auto.on

    source.check_frozen(frozen_at + bc.FROZEN_SECONDS)
    assert "Polymarket" in source.halted and "Kalshi" not in source.halted
    assert not source.paper.open_orders() and not source.auto.on
    assert source.alert["auto_stopped"] and "Polymarket is down" in source.auto.reason
    with pytest.raises(HTTPException) as refused:
        asyncio.run(order_routes.set_auto_trading(order_routes.LiveRequest(on=True)))
    assert refused.value.status_code == 409

    source.platform_up("Polymarket")  # a message alone (a halted exchange may resend its books)
    assert "Polymarket" in source.halted
    source.book_seen("Polymarket")  # its books move again
    assert not source.halted and not source.auto.on  # back, but the auto trader waits to be switched on


def test_a_quiet_platform_isnt_halted_when_the_other_is_quiet_too(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    source = bc.GameBroadcaster()
    source.book_seen("Polymarket")
    source.book_seen("Kalshi")
    source.check_frozen(source._book_seen["Polymarket"] + bc.FROZEN_SECONDS * 10)
    assert not source.halted


def test_a_finished_game_stays_listed_for_a_day_as_expired(monkeypatch):
    monkeypatch.delenv("RENDER", raising=False)
    source = bc.GameBroadcaster()
    monkeypatch.setattr(source, "_broadcast", lambda message: None)
    game = SEA_SF
    source.matchups = [game]
    ticker = game.kalshi.tickers[game.kalshi.away]
    assert source.finish_games({game.kalshi.event_ticker: {"x": {"open": False}}})
    [listed] = source.expired_games()
    assert listed["expired"] and listed["symbol"].startswith(compare.symbol(game) + " · ")
    assert source.expired_matchup(listed["symbol"]) is game and source.expired_matchup(game.kalshi.event_ticker) is game
    monkeypatch.setattr(time, "time", lambda: 10**12)  # long after
    assert source.expired_games() == [] and ticker


def test_a_game_flips_to_the_other_teams_contract_and_back(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from trading.paper_trading import PaperTrader
    monkeypatch.delenv("RENDER", raising=False)
    monkeypatch.setattr(bc.broadcaster, "matchups", [SEA_SF])
    monkeypatch.setattr(bc.broadcaster, "extras", {})
    monkeypatch.setattr(bc.broadcaster, "known_pairs", {})
    monkeypatch.setattr(bc.broadcaster, "paper", PaperTrader())
    monkeypatch.setattr(bc.broadcaster, "_broadcast", lambda message: None)
    app = FastAPI()
    app.include_router(routes.router)
    client = TestClient(app)
    first = compare.symbol(SEA_SF)
    flipped = client.post("/api/predictions/trading/flip", json={"symbol": first}).json()
    k, p = SEA_SF.kalshi, SEA_SF.polymarket
    assert flipped["symbol"] == f"{p.names[k.home]} win" and flipped["group"] == k.event_ticker
    markets = bc.broadcaster.instruments()[flipped["symbol"]]
    assert markets["Kalshi"] == k.tickers[k.home] and markets["polymarket_is_yes"] == (p.long == k.home)
    back = client.post("/api/predictions/trading/flip", json={"symbol": flipped["symbol"]}).json()
    assert back["symbol"] == first
    assert client.post("/api/predictions/trading/flip", json={"symbol": "Nobody win"}).status_code == 422


def test_a_spread_deviation_is_the_spread_s_mean_and_standard_deviation_in_cents():
    points = [[0, 0.50, 0.49], [1, 0.50, 0.51], [2, 0.52, 0.50], [3, None, 0.5], [4, 0.5, 0.5]]
    found = research_routes.deviation(points)  # spreads 1, -1, 2, 0 cents
    assert found["points"] == 4 and found["mean"] == 0.5 and found["low"] == -1 and found["high"] == 2
    assert found["std"] == round((sum((s - 0.5) ** 2 for s in (1, -1, 2, 0)) / 4) ** 0.5, 3) and found["last"] == 0
    assert research_routes.deviation([[0, None, 0.5]]) is None


def test_reach_counts_how_often_the_book_moved_far_enough_within_the_window():
    minute = 60_000
    # K mid 0.50 vs P mid 0.40: a 10-cent mid, the book 1 cent either side. Minute 30 the spread jumps
    # 12 cents (its bid reaches mid + 10 for the starts before it), then falls straight back.
    points = []
    for m in range(200):
        k = 0.62 if m == 30 else 0.50
        points.append([m * minute, k, 0.40, k - 0.005, k + 0.005, 0.395, 0.405])
    found = research_routes.reach(points, cents=10, minutes=15)
    # Starts 15..29 see minute 30 within 15 minutes (the start itself doesn't count); the start at
    # minute 30 sees it fall back 11 cents a minute later (a bid there would have filled).
    assert found["starts"] == 200 - 15 and found["bids"] == round(1 / (200 - 15), 4)
    assert found["offers"] == round(15 / (200 - 15), 4)
    assert research_routes.reach(points[:10], cents=10, minutes=15) is None  # too little history


def test_suggestions_add_the_most_traded_beside_the_ones_that_moved(monkeypatch):
    candidates = [{"symbol": s, "group": "G", "kind": "Spread", "volume": v}
                  for s, v in [("big", 900), ("mid", 500), ("small", 100), ("none", 0), ("moved", 50)]]

    async def fake_candidates():
        return candidates

    async def fake_deviations(symbols):
        return {"moved": {"std": 3.0, "points": 40}, "big": {"std": 1.0, "points": 5}}

    monkeypatch.setattr(research_routes, "spray_candidates", fake_candidates)
    monkeypatch.setattr(research_routes, "deviations", fake_deviations)
    picked = asyncio.run(research_routes.find_suggestions(12, traded=2))
    assert [(p["symbol"], p["why"]) for p in picked] == [("moved", "moved"), ("big", "traded"), ("mid", "traded")]
    assert picked[1]["deviation"] is None  # too little history to tell


def test_soccer_is_one_group_listed_by_its_own_listing(monkeypatch) -> None:
    import asyncio
    from prediction_markets import extras
    source = bc.GameBroadcaster()
    assert source.group_of("FUL-BRE Draw", "KXEPLGAME-26DEC12FULBRE-TIE") == extras.SOCCER_GROUP
    pair = extras.Pair(symbol="FUL-BRE Draw", group=extras.SOCCER_GROUP, kind="Premier League · Fulham vs Brentford",
                       title="Fulham vs Brentford: a draw", kalshi_series="KXEPLGAME", kalshi_ticker="KXEPLGAME-26DEC12FULBRE-TIE",
                       polymarket_market="atc-epl-ful-bre-2026-12-12-draw", polymarket_is_yes=True, volume=84,
                       start="2026-12-12T15:00:00Z", links=())

    async def listed(client):
        return [pair]

    monkeypatch.setattr(extras, "soccer_pairs", listed)
    assert asyncio.run(source.list_pairs(None, extras.SOCCER_GROUP)) == [pair]  # not marked expired: no game to be on show
    assert source.known_pairs["FUL-BRE Draw"] is pair



def test_recorded_markets_past_the_extras_cap_stay_streamed_and_are_sent_once(monkeypatch) -> None:
    """More markets recorded than MAX_EXTRAS: once each dropped the one before, was picked again next
    pass and re-sent the whole list every time (half-second stalls, gaps in the recordings)."""
    from prediction_markets import extras
    from trading import listings, recorder
    from trading.paper_trading import PaperTrader
    source = bc.GameBroadcaster()
    source.paper = PaperTrader()
    sent = []
    monkeypatch.setattr(source, "_broadcast", sent.append)
    monkeypatch.setattr(source, "remove", lambda symbol, ticker=None: None)
    monkeypatch.setattr(listings, "MAX_EXTRAS", 2)

    def pair(symbol: str) -> extras.Pair:
        return extras.Pair(symbol=symbol, group="BTC", kind="Bitcoin", title=symbol, kalshi_series="KXBTCD",
                           kalshi_ticker=f"KXBTCD-{symbol}", polymarket_market=symbol, polymarket_is_yes=True,
                           volume=1, start=None, links=())
    picked = pair("picked")
    source.watch(picked)  # one picked by hand on the screen: the one dropped
    recorded = [pair(f"rec{i}") for i in range(4)]
    monkeypatch.setattr(recorder.RECORDER, "markets", {p.symbol: {} for p in recorded})
    sent.clear()
    for p in recorded:
        source.watch(p, publish=False)
    assert set(source.extras) == {p.symbol for p in recorded} and sent == []
    source.publish_extras()
    assert len(sent) == 1
