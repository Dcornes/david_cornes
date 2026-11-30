"""The same game's prices on Kalshi and Polymarket, streamed to browsers like the live markets page.

The games are the three most traded open NFL and NBA games on Kalshi (when they're picked) that
aren't all but decided and that Polymarket also lists, at most one per first-listed team. Each is watched to the end: kept until Kalshi stops trading it (the
game is over), then the next most traded one takes its place straight away. While someone has
the page open, both platforms' live order books stream in over websockets (Kalshi's with the
site's API key; without one, its prices are polled instead) and each game's first-listed team's
"wins" contract is published like a crypto pair on the markets page: each platform's bid and
ask, the best of each across them, the spread and whether it's crossed. Kalshi's REST API is
asked every half minute whether a game is over. While nobody is watching, prices are only
sampled for the charts, if that's on (see run_background).
"""

import asyncio
import contextlib
import logging
import os
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
import websockets
from prediction_markets import compare, kalshi, kalshi_ws, polymarket, polymarket_ws

from app.streaming import QuoteBroadcaster, event_stream, price_changed, run_while_watched, sse

log = logging.getLogger(__name__)

POLL_SECONDS = 2  # Kalshi's prices when there's no API key for its websocket
BACKGROUND_SECONDS = 30  # between price requests while nobody is watching (charts join points up to 90 s apart)
CHECK_SECONDS = 30  # how often to ask Kalshi whether a game is over (and look for games, when short)
RECONNECT_SECONDS = (1, 30)  # a dropped websocket is retried after 1 s, doubling up to 30 s
GAMES = 3  # shown at once, most traded first
SIZE_STEP = 1000  # a bid or ask size change bigger than this (contracts) is sent, as well as price changes
SEARCH_RETRY_SECONDS = 15 * 60  # with fewer than GAMES games, look for more this often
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

    def games(self) -> list[dict]:
        return [compare.game_info(m) for m in self.matchups]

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
        return [sse(self.games(), event="games")] + super().initial_messages()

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
        game_id = matchup.kalshi.event_ticker
        self.quotes[platform][game_id] = quote
        away = matchup.kalshi.away
        prices = {name: {away: q[game_id]} for name, q in self.quotes.items() if game_id in q}
        self.source.publish(compare.snapshot(matchup, prices, datetime.now(timezone.utc).isoformat()))

    async def kalshi(self) -> None:
        if self.key is None:  # no API key: poll the REST API instead
            while True:
                try:
                    prices = await kalshi.prices(self.client, [m.kalshi for m in self.matchups])
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    self.health.set("Kalshi", "reconnecting", f"{error.__class__.__name__}; retrying")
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
            except (OSError, RuntimeError, ValueError, KeyError, websockets.WebSocketException) as error:
                message = f"{error.__class__.__name__}: {error}"[:120]
            log.warning("%s websocket ended (%s); reconnecting in %ds", platform, message, wait)
            self.health.set(platform, "reconnecting", message)
            if time.monotonic() - started > 60:
                wait = RECONNECT_SECONDS[0]  # it had been running fine: start the waits over
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECONNECT_SECONDS[1])

    async def run(self) -> None:
        await asyncio.gather(self.kalshi(), self.polymarket())


async def run_prices(source: GameBroadcaster = broadcaster, check: float = CHECK_SECONDS) -> None:
    """Stream both platforms' quotes for the games until cancelled. Every `check` seconds, Kalshi
    is asked whether any game is over; its place goes to the next most traded game."""
    health = FeedHealth(source)
    try:
        key = kalshi_ws.KalshiKey.from_env()
    except ValueError:
        log.exception("Kalshi's private key couldn't be read; polling Kalshi's prices instead")
        key = None
    searched_at = -SEARCH_RETRY_SECONDS
    feeds: asyncio.Task | None = None
    feeds_for: tuple[str, ...] = ()
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        source.publish_games()  # the games from before (if any), for this viewer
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
                except (httpx.HTTPError, KeyError, ValueError):
                    status = {}
                if source.finish_games(status):
                    source.publish_games()
                    searched_at = -SEARCH_RETRY_SECONDS  # fill the places straight away
        finally:
            if feeds:
                feeds.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await feeds


def describe(error: Exception) -> str:
    """An error for the log: for an HTTP error reply, its code (e.g. 429, too many requests) and
    how long it asks us to wait, if it says; otherwise the kind of error."""
    if not isinstance(error, httpx.HTTPStatusError):
        return error.__class__.__name__
    wait = error.response.headers.get("retry-after")
    return f"HTTP {error.response.status_code}" + (f", retry after {wait}" if wait else "")


async def sample_prices(source: GameBroadcaster, client: httpx.AsyncClient) -> None:
    """Add one point per game to the chart history, with one request to each platform, and drop
    the games that are over. Only the history changes: nothing is kept as a current price, so the
    next viewer isn't shown an old one. Without both platforms' prices there's nothing to compare,
    so that point is skipped."""
    matchups = list(source.matchups)
    on_kalshi, on_polymarket = await asyncio.gather(
        kalshi.prices(client, [m.kalshi for m in matchups]),
        polymarket.prices(client, [m.polymarket for m in matchups]),
        return_exceptions=True,
    )
    for name, result in (("Kalshi", on_kalshi), ("Polymarket", on_polymarket)):
        if isinstance(result, Exception):
            log.warning("No background prices from %s (%s)", name, describe(result))
    if isinstance(on_kalshi, BaseException):
        return  # can't tell which games are over, either
    source.finish_games(on_kalshi)
    if isinstance(on_polymarket, BaseException):
        return
    timestamp = datetime.now(timezone.utc).isoformat()
    for m in source.matchups:
        prices = {"Kalshi": on_kalshi.get(m.kalshi.event_ticker, {}), "Polymarket": on_polymarket.get(m.polymarket.slug, {})}
        if all(m.kalshi.away in by_team for by_team in prices.values()):
            source.history.record(compare.snapshot(m, prices, timestamp))


async def run_background(source: GameBroadcaster = broadcaster, every: float = BACKGROUND_SECONDS) -> None:
    """Keep the charts filled while nobody is watching, until cancelled. Uses little CPU: a
    request to each platform every `every` seconds, instead of websockets, which send every
    order book change."""
    searched_at = -SEARCH_RETRY_SECONDS
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        while True:
            try:
                if len(source.matchups) < GAMES and time.monotonic() - searched_at >= SEARCH_RETRY_SECONDS:
                    searched_at = time.monotonic()
                    await source.find_games(client)
                if source.matchups:
                    finished = len(source.finished)
                    await sample_prices(source, client)
                    if len(source.finished) > finished:
                        searched_at = -SEARCH_RETRY_SECONDS  # fill the places next time round
            except Exception:  # e.g. an unexpected reply: keep going, nobody is there to restart it
                log.exception("Background prices failed; trying again in %ds", every)
            await asyncio.sleep(every)


def background_enabled() -> bool:
    """On by default only on Render (which sets RENDER), so a local server doesn't also collect
    prices into the live site's database. PREDICTIONS_BACKGROUND=1 or 0 turns it on or off."""
    return os.environ.get("PREDICTIONS_BACKGROUND", "1" if os.environ.get("RENDER") else "0") != "0"


async def run_prices_on_demand(source: GameBroadcaster = broadcaster) -> None:
    """Stream prices while someone is watching the page; otherwise just sample them for the
    charts (if background_enabled). Until cancelled."""
    await run_while_watched(source, lambda: run_prices(source), "prediction market prices",
                            idle_job=(lambda: run_background(source)) if background_enabled() else None)


router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("")
def latest() -> dict:
    """The games on show and each one's latest snapshot (empty while nobody is watching)."""
    return {"games": broadcaster.games(), "snapshots": list(broadcaster.latest.values()), "status": broadcaster.feeds}


@router.get("/stream")
async def stream() -> StreamingResponse:
    """Server-Sent Events, like /api/quotes/stream: a `games` event listing the games, a full
    snapshot of each game's contract, then `update` events with what changed, and `status`
    events with each platform's health."""
    return StreamingResponse(
        event_stream(broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
