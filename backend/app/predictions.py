"""The same game's prices on Kalshi and Polymarket, streamed to browsers like the live markets page.

The games are the three most traded open NFL and NBA games on Kalshi (when they're picked) that
aren't all but decided and that Polymarket also lists, at most one per first-listed team. Each is
watched to the end: kept until Kalshi stops trading it (the game is over), then the next most
traded one takes its place. Kalshi's REST API is asked every two minutes whether a game is over.

Both platforms' live order books stream in over websockets (Kalshi's with the site's API key;
without one, its prices are polled instead): all the time on Render, so the charts are always
full, and elsewhere only while someone has the page open (see run_predictions). Nothing is sent
to browsers unless the page is open. Each game's first-listed team's "wins" contract is
published like a crypto pair on the markets page: each platform's bid and ask, the best of each
across them, the spread and whether it's crossed.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from prediction_markets import compare, kalshi, kalshi_ws, polymarket, polymarket_ws
from pydantic import BaseModel

from app import paper_trading
from app.streaming import QuoteBroadcaster, event_stream, price_changed, run_while_watched, sse

log = logging.getLogger(__name__)

POLL_SECONDS = 2  # Kalshi's prices when there's no API key for its websocket
SAMPLE_SECONDS = 30  # quiet games get a chart point this often (charts join points up to 90 s apart)
RESTART_SECONDS = 60  # if streaming fails altogether, start again this much later
CHECK_SECONDS = 120  # how often to ask Kalshi whether a game is over (and look for games, when short)
RECONNECT_SECONDS = (1, 30)  # a dropped websocket is retried after 1 s, doubling up to 30 s
GAMES = 3  # shown at once, most traded first
SIZE_STEP = 1000  # a bid or ask size change bigger than this (contracts) is sent, as well as price changes
SEARCH_RETRY_SECONDS = 15 * 60  # with fewer than GAMES games, look for more this often
FEES_SECONDS = 6 * 60 * 60  # how often to ask for Kalshi's fees (they rarely change)
FEES_RETRY_SECONDS = 15 * 60  # ...and to try again after an error
PLATFORMS = ("Kalshi", "Polymarket")


def size(value: str | None) -> float:
    return float(value) if value else 0.0


def price_or_size_changed(old: dict | None, new: dict) -> bool:
    """A platform's quote is sent when a price changes, or a bid or ask size moves by more than
    SIZE_STEP contracts from what browsers last got (so slow drifts add up and are sent too)."""
    if price_changed(old, new):
        return True
    return any(abs(size(new[side]) - size(old[side])) > SIZE_STEP for side in ("bid_quantity", "ask_quantity"))


class GameBroadcaster(QuoteBroadcaster):
    """The markets page's broadcaster, plus a `games` message listing the games on show (each with
    the symbol of its contract), and quotes sent on big size changes as well as price changes."""

    def __init__(self) -> None:
        super().__init__(changed=price_or_size_changed, keep_history=True)
        # The games on show and the ones watched to the end. Kept when nobody is watching
        # (reset() doesn't clear them), so the next viewer gets the same games, not new picks.
        self.matchups: list[compare.Matchup] = []
        self.finished: set[str] = set()
        self.kalshi_rates: dict[str, float | None] = {}  # series -> taker fee rate, once known
        self.paper = paper_trading.PaperTrader()  # paper orders on the spread books (local only)

    def publish(self, snapshot: dict) -> None:
        """Publish a contract's new prices, and fill any paper orders they reach."""
        super().publish(snapshot)
        symbol = snapshot["symbol"]
        if paper_trading.enabled() and self.paper.has_open(symbol) and self.paper.match(snapshot, self.fee_rates(symbol)):
            self.publish_paper()

    def fee_rates(self, symbol: str) -> dict[str, float | None]:
        """Each platform's taker fee rate for a contract on show (empty if it isn't)."""
        return next((g["fees"] for g in self.games() if g["symbol"] == symbol), {})

    def publish_paper(self) -> None:
        self._broadcast(sse(self.paper.state(), event="paper"))

    def record_history(self, snapshot: dict) -> None:
        """Only with both platforms' prices: without one (e.g. it's reconnecting), the best bid
        and ask would jump."""
        if len(snapshot["exchanges"]) == len(PLATFORMS):
            super().record_history(snapshot)

    def games(self) -> list[dict]:
        return [compare.game_info(m, self.kalshi_rates) for m in self.matchups]

    def finish_games(self, status: dict[str, dict[str, dict]]) -> bool:
        """Drop the games Kalshi has stopped trading (status: its prices()). True if any were."""
        over = [m for m in self.matchups if kalshi.game_over(status.get(m.kalshi.event_ticker, {}))]
        for m in over:
            log.info("%s is over; looking for the next game", m.kalshi.title)
            self.finished.add(m.kalshi.event_ticker)
            self.matchups.remove(m)
            self.remove(compare.symbol(m))
        return bool(over)

    async def find_games(self, client: httpx.AsyncClient) -> bool:
        """Fill the empty places with the most traded games. True if any were found."""
        skip = frozenset(self.finished | {m.kalshi.event_ticker for m in self.matchups})
        taken = frozenset(compare.symbol(m) for m in self.matchups)
        try:
            found = await compare.find_matchups(client, GAMES - len(self.matchups), skip=skip, taken=taken)
        except httpx.HTTPError:
            log.exception("Couldn't look for games; trying again in %ds", SEARCH_RETRY_SECONDS)
            return False
        self.matchups += found
        return bool(found)

    def publish_games(self) -> None:
        self._broadcast(sse(self.games(), event="games"))

    def initial_messages(self) -> list[str]:
        paper = [sse(self.paper.state(), event="paper")] if paper_trading.enabled() else []
        return [sse(self.games(), event="games"), *paper] + super().initial_messages()

    def remove(self, symbol: str) -> None:
        """Forget a symbol (its game is over), so new viewers aren't sent it and the team's next
        game starts afresh."""
        handle = self._scheduled.pop(symbol, None)
        if handle:
            handle.cancel()
        for prices in (self.latest, self.sent, self._last_sent):
            prices.pop(symbol, None)
        self.crosses.forget(symbol)
        if self.history:
            self.history.forget(symbol)
        if self.paper.expire(symbol):
            self.publish_paper()


broadcaster = GameBroadcaster()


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
        self.by_market = {m.kalshi.tickers[m.kalshi.away]: m for m in matchups}
        self.by_token = {m.polymarket.tokens[m.kalshi.away]: m for m in matchups}

    def update(self, platform: str, matchup: compare.Matchup, quote: dict) -> None:
        """A platform's new quote for a game: publish the game's comparison."""
        if matchup not in self.source.matchups:
            return  # it's over; these feeds are about to be replaced
        self.health.set(platform, "live")
        self.quotes[platform][matchup.kalshi.event_ticker] = quote
        self.publish(matchup)

    def lost(self, platform: str, message: str) -> None:
        """A platform stopped answering: forget its prices, so old ones aren't compared with the
        other's new ones (which could look crossed), until it's back."""
        self.health.set(platform, "reconnecting", message)
        had, self.quotes[platform] = self.quotes[platform], {}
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

    async def polymarket(self) -> None:
        await self.keep_connected("Polymarket", lambda: polymarket_ws.stream(
            list(self.by_token), lambda token, q: self.update("Polymarket", self.by_token[token], q)))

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


def kalshi_key() -> kalshi_ws.KalshiKey | None:
    """The Kalshi API key, or None if there isn't one or it can't be read."""
    try:
        return kalshi_ws.KalshiKey.from_env()
    except ValueError:
        log.exception("Kalshi's private key couldn't be read; polling Kalshi's prices instead")
        return None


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


async def run_prices(source: GameBroadcaster = broadcaster, check: float = CHECK_SECONDS,
                     sample: float = SAMPLE_SECONDS) -> None:
    """Stream both platforms' quotes for the games until cancelled. Every `check` seconds, Kalshi
    is asked whether any game is over; its place goes to the next most traded game."""
    health = FeedHealth(source)
    key = kalshi_key()
    sampler = asyncio.create_task(sample_quiet_games(source, sample))
    searched_at = -SEARCH_RETRY_SECONDS
    feeds: asyncio.Task | None = None
    feeds_for: tuple[str, ...] = ()
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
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


def describe(error: Exception) -> str:
    """An error for the log: for an HTTP error reply, its code (e.g. 429, too many requests) and
    how long it asks us to wait, if it says; otherwise the kind of error."""
    if not isinstance(error, httpx.HTTPStatusError):
        return error.__class__.__name__
    wait = error.response.headers.get("retry-after")
    return f"HTTP {error.response.status_code}" + (f", retry after {wait}" if wait else "")


def background_enabled() -> bool:
    """Whether to stream all the time, not just while someone is watching. On by default only on
    Render (which sets RENDER), so a local server doesn't stream and save prices that nobody is
    looking at. PREDICTIONS_BACKGROUND=1 or 0 turns it on or off."""
    return os.environ.get("PREDICTIONS_BACKGROUND", "1" if os.environ.get("RENDER") else "0") != "0"


async def run_predictions(source: GameBroadcaster = broadcaster, restart: float = RESTART_SECONDS) -> None:
    """Stream prices all the time, so the charts are always full, if background_enabled; otherwise
    only while someone is watching (as without a Kalshi key, whose prices are polled every
    couple of seconds instead). Until cancelled."""
    if not background_enabled() or kalshi_key() is None:
        await run_while_watched(source, lambda: run_prices(source), "prediction market prices")
        return
    while True:
        try:
            await run_prices(source)
        except Exception:  # e.g. an unexpected reply: nobody may be there to notice
            log.exception("Prediction market prices failed; starting again in %ds", restart)
            source.reset()  # the prices are getting old
        await asyncio.sleep(restart)


router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("")
def latest() -> dict:
    """The games on show and each one's latest snapshot (none while prices aren't streaming)."""
    return {"games": broadcaster.games(), "snapshots": list(broadcaster.latest.values()), "status": broadcaster.feeds}


@router.get("/stream")
async def stream() -> StreamingResponse:
    """Server-Sent Events, like /api/quotes/stream: a `games` event listing the games (with each
    platform's fee rate), a full
    snapshot of each game's contract, then `update` events with what changed, and `status`
    events with each platform's health."""
    return StreamingResponse(
        event_stream(broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class PaperOrderRequest(BaseModel):
    symbol: str
    book: str  # "Kalshi-Polymarket" or "Polymarket-Kalshi"
    side: str  # "buy" or "sell"
    price: float  # dollars; can be below zero
    quantity: float


def paper_trader() -> paper_trading.PaperTrader:
    if not paper_trading.enabled():
        raise HTTPException(404, "Paper trading only runs on a local server")
    return broadcaster.paper


@router.post("/paper/orders")
async def place_paper_order(request: PaperOrderRequest) -> dict:
    """Place a paper limit order on a spread book (see app/paper_trading.py). It fills against the
    current prices at once if they reach it; nothing is sent to either platform."""
    trader = paper_trader()
    try:
        order = trader.place(request.symbol, request.book, request.side, request.price, request.quantity)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    latest = broadcaster.latest.get(request.symbol)
    if latest:
        trader.match(latest, broadcaster.fee_rates(request.symbol))
    broadcaster.publish_paper()
    return trader.state() | {"placed": order.id}


@router.delete("/paper/orders/{order_id}")
async def cancel_paper_order(order_id: int) -> dict:
    trader = paper_trader()
    if trader.cancel(order_id) is None:
        raise HTTPException(404, "No open order with that id")
    broadcaster.publish_paper()
    return trader.state()
