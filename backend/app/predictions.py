"""The same game's prices on Kalshi and Polymarket, streamed to browsers like the live markets page.

The game is the most traded open NFL game on Kalshi that isn't all but decided and that
Polymarket also lists. It's watched to the end: kept until Kalshi stops trading it (the game is
over), then the next one is picked straight away. While someone has the page open,
both platforms' public prices are fetched every couple of seconds and each team's "wins"
contract is published like a crypto pair on the markets page: each platform's bid and ask,
the best of each across them, the spread and whether it's crossed. Kalshi's live feed needs an
account, so both are polled. Nothing runs while nobody is watching.
"""

import asyncio
import logging
import time
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from prediction_markets import compare, kalshi, polymarket

from app.streaming import QuoteBroadcaster, event_stream, price_changed, run_while_watched, sse

log = logging.getLogger(__name__)

POLL_SECONDS = 2  # both platforms' prices, while someone is watching
SIZE_STEP = 1000  # a bid or ask size change bigger than this (contracts) is sent, as well as price changes
SEARCH_RETRY_SECONDS = 15 * 60  # with no game to show, look again this often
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
    """The markets page's broadcaster, plus a `game` message saying which game is on, and quotes
    sent on big size changes as well as price changes."""

    def __init__(self) -> None:
        super().__init__(changed=price_or_size_changed)
        self.game: dict | None = None
        # The game being watched and the ones watched to the end. Kept when nobody is watching
        # (reset() doesn't clear them), so the next viewer gets the same game, not a new pick.
        self.matchup: compare.Matchup | None = None
        self.finished: set[str] = set()

    def publish_game(self, game: dict | None) -> None:
        self.game = game
        self._broadcast(sse(game, event="game"))

    def initial_messages(self) -> list[str]:
        return [sse(self.game, event="game")] + super().initial_messages()

    def reset(self) -> None:
        super().reset()
        self.game = None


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


async def fetch(name: str, prices, game, client: httpx.AsyncClient, health: FeedHealth) -> dict | None:
    """One platform's prices for the game, or None after an error (shown in its status)."""
    try:
        result = await prices(client, game)
    except (httpx.HTTPError, KeyError, ValueError) as error:
        health.set(name, "reconnecting", f"{error.__class__.__name__}; retrying")
        return None
    health.set(name, "live")
    return result


def show_game(source: GameBroadcaster, matchup: compare.Matchup | None) -> None:
    """Switch the page to this game (or to none): the other game's teams go."""
    statuses = source.feeds
    source.reset()
    source.publish_status(statuses)
    source.matchup = matchup
    source.publish_game(compare.game_info(matchup) if matchup else None)


async def run_prices(source: GameBroadcaster = broadcaster, poll: float = POLL_SECONDS) -> None:
    """Publish both platforms' prices for the game every `poll` seconds, until cancelled. The game
    is kept until Kalshi stops trading it; then (or with none yet) the next one is looked up."""
    health = FeedHealth(source)
    searched_at = -SEARCH_RETRY_SECONDS
    async with httpx.AsyncClient(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        if source.matchup:
            show_game(source, source.matchup)  # the game from before, for this viewer
        while True:
            if source.matchup is None and time.monotonic() - searched_at >= SEARCH_RETRY_SECONDS:
                searched_at = time.monotonic()
                try:
                    show_game(source, await compare.find_matchup(client, skip=frozenset(source.finished)))
                except httpx.HTTPError:
                    log.exception("Couldn't look for a game; trying again in %ds", SEARCH_RETRY_SECONDS)
            matchup = source.matchup
            if matchup:
                k_prices, p_prices = await asyncio.gather(
                    fetch("Kalshi", kalshi.prices, matchup.kalshi, client, health),
                    fetch("Polymarket", polymarket.prices, matchup.polymarket, client, health),
                )
                now = datetime.now(timezone.utc).isoformat()
                prices = {name: p for name, p in (("Kalshi", k_prices), ("Polymarket", p_prices)) if p is not None}
                # Only the first-listed team's contract: the other is its mirror image.
                source.publish(compare.teams(matchup, prices, now)[0])
                if k_prices and kalshi.game_over(k_prices):
                    log.info("%s is over; looking for the next game", matchup.kalshi.title)
                    source.finished.add(matchup.kalshi.event_ticker)
                    source.matchup = None
                    searched_at = -SEARCH_RETRY_SECONDS  # look straight away
                    continue
            await asyncio.sleep(poll)


async def run_prices_on_demand(source: GameBroadcaster = broadcaster) -> None:
    """Fetch prices only while someone is watching the page. Until cancelled."""
    await run_while_watched(source, lambda: run_prices(source), "prediction market prices")


router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("")
def latest() -> dict:
    """The game being compared and each team's latest snapshot (empty while nobody is watching)."""
    return {"game": broadcaster.game, "teams": list(broadcaster.latest.values()), "status": broadcaster.feeds}


@router.get("/stream")
async def stream() -> StreamingResponse:
    """Server-Sent Events, like /api/quotes/stream: a `game` event with the game, a full snapshot
    of each team's "wins" contract, then `update` events with what changed, and `status` events
    with each platform's health."""
    return StreamingResponse(
        event_stream(broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
