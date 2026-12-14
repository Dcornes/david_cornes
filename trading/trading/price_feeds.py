"""The price feeds: each platform's websocket (or, without a Kalshi key, polling) for the games and
the extra markets, Kalshi's fees, and the background jobs behind the trading screen.
"""

import asyncio
import logging
import os
import sys
import threading
import traceback
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from prediction_markets import compare, extras, kalshi, kalshi_ws, polymarket_us as pm_us, tls

from app import rate_limits
from app.streaming import run_while_watched

from trading import broadcaster as bc, common, latency, paper_trading, polymarket_us, trade_volume
from trading.broadcaster import GameBroadcaster
from trading.common import describe, GAMES, PLATFORMS, SEARCH_RETRY_SECONDS
from trading.research_routes import keep_suggestions

log = logging.getLogger(__name__)

POLL_SECONDS = 2  # Kalshi's prices when there's no API key for its websocket
SAMPLE_SECONDS = 30  # quiet games get a chart point this often (charts join points up to 90 s apart)
RESTART_SECONDS = 60  # if streaming fails altogether, start again this much later
PICK_SECONDS = 60  # ranked by 5-minute volume, the auto trader's markets are picked again this often
CHECK_SECONDS = 120  # how often to ask Kalshi whether a game is over (and look for games, when short)
RECONNECT_SECONDS = (1, 30)  # a dropped websocket is retried after 1 s, doubling up to 30 s
FEES_SECONDS = 6 * 60 * 60  # how often to ask for Kalshi's fees (they rarely change)
FEES_RETRY_SECONDS = 15 * 60  # ...and to try again after an error
EXTRAS_SETTLE_SECONDS = 1.0  # the extra markets' feeds restart once their set has stopped changing this long
LAG_WARN_SECONDS = 0.5  # the event loop held up this long is logged (watch_lag)


class FeedHealth:
    """Each platform's state (live, or reconnecting after an error), sent as `status` on changes."""

    def __init__(self, source: GameBroadcaster) -> None:
        self.source = source
        self.states = {name: self._entry(name, "connecting") for name in PLATFORMS}
        source.publish_status(list(self.states.values()))

    @staticmethod
    def _entry(name: str, state: str, message: str = "") -> dict:
        return {"exchange": name, "state": state, "message": message, "since": datetime.now(timezone.utc).isoformat()}

    def set(self, name: str, state: str, message: str = "") -> None:
        current = self.states[name]
        if state == "reconnecting":
            self.source.platform_down(name, message)
        elif state == "live":
            self.source.platform_up(name)
        if (current["state"], current["message"]) != (state, message):
            self.states[name] = self._entry(name, state, message)
            self.source.publish_status(list(self.states.values()))


class GameFeeds:
    """Both platforms' live quotes for a set of games, published as each book changes."""

    def __init__(self, source: GameBroadcaster, health: FeedHealth, matchups: list[compare.Matchup],
                 client: httpx.AsyncClient, key: kalshi_ws.KalshiKey | None) -> None:
        self.source, self.health, self.client, self.key = source, health, client, key
        self.matchups = matchups
        self.quotes: dict[str, dict[str, dict]] = {name: {} for name in PLATFORMS}  # platform -> game id -> quote
        self.by_market = {m.kalshi.tickers[m.kalshi.away]: m for m in matchups}  # Kalshi ticker -> game
        self.by_slug = {m.polymarket.market: m for m in matchups}  # Polymarket US market slug -> game

    def update(self, platform: str, matchup: compare.Matchup, quote: dict, moved: bool = True) -> None:
        """A platform's new quote for a game: publish the game's comparison. `moved`: whether the
        book changed on the exchange (not the same one sent again)."""
        if matchup not in self.source.matchups:
            return  # it's over; these feeds are about to be replaced
        if moved:
            self.source.book_seen(platform)
        self.health.set(platform, "live")
        self.quotes[platform][matchup.kalshi.event_ticker] = quote
        if "book" in quote:
            self.source.books.setdefault(compare.symbol(matchup), {})[platform] = quote["book"]
        self.publish(matchup)

    def lost(self, platform: str, message: str) -> None:
        """A platform stopped answering: forget its prices, so old ones aren't compared with the
        other's new ones (which could look crossed), until it's back."""
        self.health.set(platform, "reconnecting", message)
        had, self.quotes[platform] = self.quotes[platform], {}
        for books in self.source.books.values():
            books.pop(platform, None)
        for matchup in self.matchups:
            if matchup.kalshi.event_ticker in had and matchup in self.source.matchups:
                self.publish(matchup)

    def publish(self, matchup: compare.Matchup) -> None:
        game_id, away = matchup.kalshi.event_ticker, matchup.kalshi.away
        prices = {name: {away: q[game_id]} for name, q in self.quotes.items() if game_id in q}
        self.source.publish(compare.snapshot(matchup, prices, datetime.now(timezone.utc).isoformat()))

    async def kalshi(self) -> None:
        if self.key is None:  # no API key: poll the REST API instead
            while True:
                try:
                    prices = await kalshi.prices(self.client, [m.kalshi for m in self.matchups])
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    self.lost("Kalshi", f"{error.__class__.__name__}; retrying")
                else:
                    for m in self.matchups:
                        quote = prices.get(m.kalshi.event_ticker, {}).get(m.kalshi.away)
                        if quote:
                            self.update("Kalshi", m, quote)
                await asyncio.sleep(POLL_SECONDS)
        await self.keep_connected("Kalshi", lambda: kalshi_ws.stream(
            self.key, list(self.by_market), lambda ticker, q: self.update("Kalshi", self.by_market[ticker], q)))

    def polymarket_book(self, market: str, book: pm_us.MarketBook) -> None:
        """A Polymarket US market's new book: the shown team's quote (its YES, or the mirror)."""
        matchup = self.by_slug.get(market)
        if matchup:
            view = pm_us.TeamBook(book, matchup.polymarket.long == matchup.kalshi.away)
            self.update("Polymarket", matchup, {**view.quote(), "book": view}, book.moved)

    async def polymarket(self) -> None:
        """Polymarket US's books: streamed with its API key (its market websocket needs one),
        otherwise polled from its public REST book."""
        key = polymarket_us.key()
        if key is not None:
            await self.keep_connected("Polymarket", lambda: pm_us.stream(key, list(self.by_slug), self.polymarket_book))
        while True:
            try:
                for market in self.by_slug:
                    self.polymarket_book(market, await pm_us.book(self.client, market))
            except (httpx.HTTPError, KeyError, ValueError) as error:
                self.lost("Polymarket", f"{error.__class__.__name__}; retrying")
            await asyncio.sleep(POLL_SECONDS)

    async def keep_connected(self, platform: str, connect) -> None:
        """Run a websocket stream, reconnecting with growing waits whenever it drops."""
        wait = RECONNECT_SECONDS[0]
        while True:
            started = time.monotonic()
            try:
                await connect()
                message = "connection closed"
            except Exception as error:  # whatever it was, the way to keep prices coming is to reconnect
                message = f"{error.__class__.__name__}: {error}"[:120]
            log.warning("%s websocket ended (%s); reconnecting in %ds", platform, message, wait)
            self.lost(platform, message)
            if time.monotonic() - started > 60:
                wait = RECONNECT_SECONDS[0]  # it had been running fine: start the waits over
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECONNECT_SECONDS[1])

    async def run(self) -> None:
        await asyncio.gather(self.kalshi(), self.polymarket())


class ExtraFeeds:
    """Both platforms' live quotes for the extra markets being streamed (spreads, totals, props,
    Bitcoin), on their own connections so picking one doesn't restart the games' feeds."""

    def __init__(self, source: GameBroadcaster, pairs: list[extras.Pair], client: httpx.AsyncClient,
                 key: kalshi_ws.KalshiKey | None) -> None:
        self.source, self.client, self.key = source, client, key
        self.pairs = pairs
        self.quotes: dict[str, dict[str, dict]] = {name: {} for name in PLATFORMS}  # platform -> symbol -> quote
        self.by_ticker = {p.kalshi_ticker: p for p in pairs}
        self.by_slug: dict[str, list[extras.Pair]] = {}
        for pair in pairs:
            self.by_slug.setdefault(pair.polymarket_market, []).append(pair)

    def update(self, platform: str, pair: extras.Pair, quote: dict, moved: bool = True) -> None:
        if pair.symbol not in self.source.extras:
            return
        if moved:
            self.source.book_seen(platform)
        self.source.platform_up(platform)
        self.quotes[platform][pair.symbol] = quote
        if "book" in quote:
            self.source.books.setdefault(pair.symbol, {})[platform] = quote["book"]
        self.publish(pair)

    def lost(self, platform: str, message: str) -> None:
        log.warning("%s (extra markets): %s", platform, message)
        self.source.platform_down(platform, message)
        had, self.quotes[platform] = self.quotes[platform], {}
        for pair in self.pairs:
            self.source.books.get(pair.symbol, {}).pop(platform, None)
            if pair.symbol in had and pair.symbol in self.source.extras:
                self.publish(pair)

    def publish(self, pair: extras.Pair) -> None:
        quotes = {name: q[pair.symbol] for name, q in self.quotes.items() if pair.symbol in q}
        self.source.publish(compare.best_quotes(pair.symbol, quotes, datetime.now(timezone.utc).isoformat()))

    async def kalshi(self) -> None:
        if self.key is None:  # no API key: poll the REST API
            while True:
                try:
                    response = await self.client.get(f"{kalshi.API}/markets", params={"tickers": ",".join(self.by_ticker), "limit": len(self.by_ticker)})
                    response.raise_for_status()
                    for market in response.json().get("markets", []):
                        pair = self.by_ticker.get(market.get("ticker"))
                        if pair:
                            self.update("Kalshi", pair, kalshi.quote(market))
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    self.lost("Kalshi", f"{error.__class__.__name__}; retrying")
                await asyncio.sleep(POLL_SECONDS)
        await self.keep_connected("Kalshi", lambda: kalshi_ws.stream(
            self.key, list(self.by_ticker), lambda ticker, q: self.update("Kalshi", self.by_ticker[ticker], q)))

    def polymarket_book(self, market: str, book: pm_us.MarketBook) -> None:
        for pair in self.by_slug.get(market, []):
            view = pm_us.TeamBook(book, pair.polymarket_is_yes)
            self.update("Polymarket", pair, {**view.quote(), "book": view}, book.moved)

    async def polymarket(self) -> None:
        key = polymarket_us.key()
        if key is not None:
            await self.keep_connected("Polymarket", lambda: pm_us.stream(key, list(self.by_slug), self.polymarket_book))
        while True:
            try:
                for market in self.by_slug:
                    self.polymarket_book(market, await pm_us.book(self.client, market))
            except (httpx.HTTPError, KeyError, ValueError) as error:
                self.lost("Polymarket", f"{error.__class__.__name__}; retrying")
            await asyncio.sleep(POLL_SECONDS)

    keep_connected = GameFeeds.keep_connected

    async def run(self) -> None:
        await asyncio.gather(self.kalshi(), self.polymarket())


async def stream_extras(source: GameBroadcaster, client: httpx.AsyncClient) -> None:
    """Stream the extra markets picked on the trading screen, restarting the feeds whenever the set
    changes: once the changes have stopped for EXTRAS_SETTLE_SECONDS, so ticking many markets (a
    whole game, or Bitcoin's strikes) reconnects once, not once a market. Until cancelled."""
    feeds: asyncio.Task | None = None
    try:
        while True:
            await source.extras_changed.wait()
            source.extras_changed.clear()
            while True:  # wait for the ticks to settle
                await asyncio.sleep(EXTRAS_SETTLE_SECONDS)
                if not source.extras_changed.is_set():
                    break
                source.extras_changed.clear()
            if feeds:
                feeds.cancel()
                await asyncio.gather(feeds, return_exceptions=True)
            pairs = list(source.extras.values())
            feeds = asyncio.create_task(ExtraFeeds(source, pairs, client, common.kalshi_key()).run()) if pairs else None
    finally:
        if feeds:
            feeds.cancel()


async def sample_quiet_games(source: GameBroadcaster, every: float = SAMPLE_SECONDS) -> None:
    """Prices only arrive when they change, so also add the current ones to the charts every
    `every` seconds, or a quiet game's line would break. Only while both platforms are live:
    otherwise they might not be current. Until cancelled."""
    while True:
        await asyncio.sleep(every)
        if source.feeds and all(feed["state"] == "live" for feed in source.feeds):
            for snapshot in source.latest.values():
                source.record_history(snapshot)


async def follow_fees(source: GameBroadcaster, client: httpx.AsyncClient, every: float = FEES_SECONDS,
                      retry: float = FEES_RETRY_SECONDS) -> None:
    """Keep Kalshi's fee rate for each league up to date (Polymarket's come with its games). The
    page uses them to estimate what's left of a crossing after fees. After an error, the rates
    already known are kept. Separate from the prices, so it can't hold them up. Until cancelled."""
    while True:
        before, wait = dict(source.kalshi_rates), every
        for series in compare.LEAGUES:
            try:
                source.kalshi_rates[series] = await kalshi.series_taker_rate(client, series)
            except Exception as error:  # whatever it was, keep trying
                log.warning("Couldn't get Kalshi's %s fees (%s); trying again in %ds", series, describe(error), retry)
                wait = retry
        if source.kalshi_rates != before:
            source.publish_games()
        await asyncio.sleep(wait)


async def run_prices(source: GameBroadcaster = bc.broadcaster, check: float = CHECK_SECONDS,
                     sample: float = SAMPLE_SECONDS) -> None:
    """Stream both platforms' quotes for the games until cancelled. Every `check` seconds, Kalshi
    is asked whether any game is over; its place goes to the next most traded game."""
    health = FeedHealth(source)
    key = common.kalshi_key()
    sampler = asyncio.create_task(sample_quiet_games(source, sample))
    searched_at = -SEARCH_RETRY_SECONDS
    feeds: asyncio.Task | None = None
    feeds_for: tuple[str, ...] = ()
    async with rate_limits.public_client(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        source.publish_games()  # the games from before (if any), for this viewer
        fees = asyncio.create_task(follow_fees(source, client))
        try:
            while True:
                if len(source.matchups) < GAMES and time.monotonic() - searched_at >= SEARCH_RETRY_SECONDS:
                    searched_at = time.monotonic()
                    if await source.find_games(client):
                        source.publish_games()
                # (Re)start the live feeds when the games change.
                ids = tuple(m.kalshi.event_ticker for m in source.matchups)
                if ids != feeds_for:
                    if feeds:
                        feeds.cancel()
                    feeds = asyncio.create_task(GameFeeds(source, health, list(source.matchups), client, key).run()) if ids else None
                    feeds_for = ids
                await asyncio.sleep(check)
                # Is any game over? (Kalshi stops trading a game's markets once it has a winner.)
                try:
                    status = await kalshi.prices(client, [m.kalshi for m in source.matchups]) if source.matchups else {}
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    log.warning("Couldn't check whether games are over (%s)", describe(error))
                    status = {}
                if source.finish_games(status):
                    source.publish_games()
                    searched_at = -SEARCH_RETRY_SECONDS  # fill the places straight away
        finally:
            running = [task for task in (feeds, sampler, fees) if task]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)


async def keep_orders(source: GameBroadcaster = bc.broadcaster, every: float = CHECK_SECONDS) -> None:
    """The trading screen's orders on a local server: read back the saved ones, then every `every`
    seconds cancel open orders on games that are over but not on show. Until cancelled."""
    if not paper_trading.enabled():
        return
    await source.restore_orders()
    await source.restore_auto()
    await asyncio.to_thread(warm_tls)  # built once off the event loop, not in the middle of it later
    await source.refresh_balances()  # once at the start, so Kalshi's isn't blank until an order is sent
    source.publish_paper()
    # Polymarket US's balance, as it pushes it (only with its API key)
    balance = asyncio.create_task(polymarket_us.follow_balance(source.polymarket_balance, source.polymarket_balance_lost,
                                                               on_order=source.rest_execution,
                                                               on_connected=source.order_stream_connected))
    scores = extra = listings = lag = stalls = suggesting = frozen = counting = picking = sweeping = None
    try:
        async with rate_limits.public_client(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
            scores = asyncio.create_task(source.keep_scores(client))  # the games' live scores
            extra = asyncio.create_task(stream_extras(source, client))  # the extra markets picked
            listings = asyncio.create_task(source.keep_listings(client))  # every game's extra markets, kept ready
            lag = asyncio.create_task(watch_lag())
            stalls = asyncio.create_task(latency.WATCH.heartbeat())  # what held the loop up (trading/latency.py)
            frozen = asyncio.create_task(source.watch_frozen())  # a platform connected but not trading
            suggesting = asyncio.create_task(keep_suggestions())  # the spray table's suggested pool, kept ready
            counting = asyncio.create_task(trade_volume.keep_counting(  # each market's last 5 minutes' trades
                source.traded_5m["Kalshi"], source.traded_5m["Polymarket"], source.volume_markets, on_print=source.trade_print))
            picking = asyncio.create_task(keep_picking(source))  # ranked by 5-minute volume: picked again
            sweeping = asyncio.create_task(source.keep_orphans_swept())  # the bot's resting orders left by an earlier run
            while True:
                await source.watch_order_extras(client)
                await source.cancel_finished_orders(client)
                await source.settle_finished(client)
                await asyncio.sleep(every)
    finally:
        await source.cancel_resting_on_exit()
        tasks = [t for t in (balance, scores, extra, listings, lag, stalls, suggesting, frozen, counting, picking, sweeping) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


async def keep_picking(source: GameBroadcaster = bc.broadcaster, every: float = PICK_SECONDS) -> None:
    """With the auto trader's markets ranked by 5-minute volume (its settings' rank_by), pick them
    again every `every` seconds, as that volume moves (by total volume, picking them as the markets
    are listed is enough). Until cancelled."""
    while True:
        await asyncio.sleep(every)
        if source.auto.settings.rank_by == "5m":
            source.auto_select(trade=False)


def warm_tls() -> None:
    """Build the shared TLS setups (rate_limits.ssl_context, prediction_markets.tls) now: each takes
    tens to hundreds of ms, which would otherwise hold up the event loop the first time."""
    rate_limits.ssl_context()
    tls.context()


STUCK_SECONDS = 15.0  # the event loop held up this long: every thread's stack is written to STUCK_FILE
STUCK_FILE = Path(__file__).resolve().parents[2] / ".cache" / "stuck-loop.txt"  # git-ignored


def watch_stuck(beat: list[float], stop: threading.Event) -> None:
    """A thread of its own: when the event loop hasn't ticked (beat[0]) for STUCK_SECONDS, write every
    thread's stack to STUCK_FILE, once a hold-up, to see what it waits on (a hang uses no CPU)."""
    written = False
    while not stop.wait(1.0):
        stuck = time.monotonic() - beat[0] > STUCK_SECONDS
        if stuck and not written:
            try:
                STUCK_FILE.parent.mkdir(parents=True, exist_ok=True)
                with open(STUCK_FILE, "a", encoding="utf-8") as f:
                    f.write(f"\n=== {datetime.now().isoformat(timespec='seconds')}: the event loop held up over {STUCK_SECONDS:g}s ===\n")
                    frames = sys._current_frames()
                    for thread in threading.enumerate():
                        frame = frames.get(thread.ident)
                        if frame is not None:
                            f.write(f"\n--- {thread.name} ---\n" + "".join(traceback.format_stack(frame)))
                log.error("The event loop has been held up over %gs: stacks written to %s", STUCK_SECONDS, STUCK_FILE)
            except Exception:
                log.exception("Couldn't write the stuck event loop's stacks")
        written = stuck


async def watch_lag(every: float = 0.25) -> None:
    """Log whenever the event loop was held up (something slow ran without letting others run):
    the platforms' websockets drop when their keepalive pings go unanswered. Until cancelled."""
    loop = asyncio.get_running_loop()
    beat, stop = [time.monotonic()], threading.Event()
    threading.Thread(target=watch_stuck, args=(beat, stop), name="stuck-loop watch", daemon=True).start()
    try:
        await _watch_lag(loop, every, beat)
    finally:
        stop.set()


async def _watch_lag(loop, every: float, beat: list[float]) -> None:
    while True:
        beat[0] = time.monotonic()
        start = loop.time()
        await asyncio.sleep(every)
        late = loop.time() - start - every
        if late > LAG_WARN_SECONDS:
            log.warning("The event loop was held up %.1fs", late)


def background_enabled() -> bool:
    """Whether to stream all the time, not just while someone is watching. On by default only on
    Render (which sets RENDER), so a local server doesn't stream and save prices that nobody is
    looking at. Not for the live site's trading screen alone (TRADING_PAGE=live without
    PREDICTIONS_PAGE=live): it streams only while it's open, and keeps no prices. PREDICTIONS_BACKGROUND=1
    or 0 turns it on or off."""
    public = os.environ.get("PREDICTIONS_PAGE", "").strip().lower() == "live"
    return os.environ.get("PREDICTIONS_BACKGROUND", "1" if os.environ.get("RENDER") and public else "0") != "0"


async def run_predictions(source: GameBroadcaster = bc.broadcaster, restart: float = RESTART_SECONDS) -> None:
    """Stream prices all the time, so the charts are always full, if background_enabled; otherwise
    only while someone is watching (as without a Kalshi key, whose prices are polled every
    couple of seconds instead). Until cancelled."""
    if not background_enabled() or common.kalshi_key() is None:
        await run_while_watched(source, lambda: run_prices(source), "prediction market prices")
        return
    while True:
        try:
            await run_prices(source)
        except Exception:  # e.g. an unexpected reply: nobody may be there to notice
            log.exception("Prediction market prices failed; starting again in %ds", restart)
            source.reset()  # the prices are getting old
        await asyncio.sleep(restart)
