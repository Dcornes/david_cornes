"""Live market quotes for the website, streamed to browsers with Server-Sent Events.

MarketDataHandler (from collector/market_data) runs in the background and calls
QuoteBroadcaster.publish with a snapshot whenever a price changes; app/streaming.py sends the
snapshots and changes to browsers connected to /api/quotes/stream.
"""

import asyncio
import contextlib
import logging
import os

from fastapi import APIRouter
from fastapi.responses import StreamingResponse
from market_data.market_data_handler import ALL_STREAMS, DEFAULT_STREAMS, FeedStatus, MarketDataHandler, MarketSnapshot
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import engine
from app.models import Exchange

from app.streaming import IDLE_STOP_SECONDS, QuoteBroadcaster, event_stream, run_while_watched

log = logging.getLogger(__name__)

DEFAULT_SYMBOLS = "BTC-USDT,ETH-USDT"
EXCHANGE_CHECK_SECONDS = 15  # how often to look for exchanges turned on or off in the database

broadcaster = QuoteBroadcaster(keep_history=True)  # the page charts the past hour


def active_exchanges() -> list[str] | None:
    """The exchanges marked active in the database (the exchanges table), or None without a
    database or if it can't be read (then the current ones carry on). Blocks."""
    database = engine()
    if database is None:
        return None
    try:
        with Session(database) as session:
            return list(session.scalars(select(Exchange.key).where(Exchange.active).order_by(Exchange.key)))
    except Exception:
        log.exception("Couldn't read the active exchanges; keeping the current ones")
        return None


async def follow_active_exchanges(handler: MarketDataHandler, every: float = EXCHANGE_CHECK_SECONDS) -> None:
    """Turn exchanges on and off in the handler as they're switched in the database. Until cancelled."""
    while True:
        await asyncio.sleep(every)
        names = await asyncio.to_thread(active_exchanges)
        if names is not None and set(names) != set(handler.streams):
            handler.set_exchanges(names)


async def run_market_data(symbols: list[str], source: QuoteBroadcaster = broadcaster) -> None:
    """Stream quotes from the active exchanges into the broadcaster until cancelled."""

    def publish(snapshot: MarketSnapshot) -> None:
        source.publish(snapshot.to_dict())

    def publish_status(statuses: list[FeedStatus]) -> None:
        source.publish_status([s.to_dict() for s in statuses])

    names = await asyncio.to_thread(active_exchanges)
    streams = {name: ALL_STREAMS[name] for name in names if name in ALL_STREAMS} if names is not None else DEFAULT_STREAMS
    log.info("Starting market data for %s from %s", ", ".join(symbols), ", ".join(streams) or "no exchanges")
    handler = MarketDataHandler(symbols, streams=streams, on_update=publish, reconnect=True, on_status=publish_status)
    publish_status(handler.statuses())  # every feed starts as "connecting"
    follower = asyncio.create_task(follow_active_exchanges(handler))
    try:
        await handler.run()
    finally:
        follower.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await follower


async def run_market_data_on_demand(
    symbols: list[str], source: QuoteBroadcaster = broadcaster, idle_stop: float = IDLE_STOP_SECONDS, check: float = 5
) -> None:
    """Stream from the exchanges only while someone is watching the markets page. Until cancelled."""
    await run_while_watched(source, lambda: run_market_data(symbols, source), "exchange feeds", idle_stop, check)


def configured_symbols() -> list[str]:
    """Pairs to stream, from QUOTE_SYMBOLS (comma-separated) or the defaults."""
    return [s.strip() for s in os.environ.get("QUOTE_SYMBOLS", DEFAULT_SYMBOLS).split(",") if s.strip()]


router = APIRouter(prefix="/api/quotes", tags=["quotes"])


@router.get("")
def latest_quotes() -> list[dict]:
    """Current snapshot for every pair."""
    return list(broadcaster.latest.values())


@router.get("/status")
def feed_status() -> list[dict]:
    """Health of each exchange feed: connecting, live, reconnecting or stopped."""
    return broadcaster.feeds


@router.get("/stream")
async def stream_quotes() -> StreamingResponse:
    """Server-Sent Events: a full snapshot of each pair, then an `update` event with what
    changed (max 1/s per pair), and a `status` event with every feed's health when one changes."""
    return StreamingResponse(
        event_stream(broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
