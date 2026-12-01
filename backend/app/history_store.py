"""Keeps each markets page's chart history (the past hour of bids and asks) in the database's
price_samples table, so a restart or deploy doesn't empty the charts. Every 30 minutes, and when
the server shuts down, the new samples are inserted and rows over an hour old are deleted. The
charts are served from memory, so saving rarely doesn't delay them; it lets the database (Neon,
which sleeps after 5 idle minutes) sleep in between. A crash loses at most the last 30 minutes."""

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import Engine, delete, insert, select
from sqlalchemy.orm import Session

from app.db import engine as default_engine
from app.models import PriceSample
from app.streaming import HISTORY_SECONDS, PriceHistory

log = logging.getLogger(__name__)

SAVE_SECONDS = 30 * 60
# In a deploy the new server starts before the old one stops and saves its last samples, so the
# new one loads the saved history again this long after starting.
RELOAD_SECONDS = 3 * 60


def utc(moment: datetime) -> datetime:
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


class PriceSamples:
    """price_samples rows for the charts. Calls block; run them with asyncio.to_thread."""

    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def load(self, page: str, seconds: float) -> dict[str, list[list]]:
        """The page's samples from the last `seconds`, as PriceHistory points:
        symbol -> [[time ms, {venue: [bid, ask]}], ...], oldest first."""
        since = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        query = (select(PriceSample).where(PriceSample.page == page, PriceSample.sampled_at >= since)
                 .order_by(PriceSample.symbol, PriceSample.sampled_at))
        points: dict[str, dict[int, dict]] = {}
        with Session(self.engine) as session:
            for row in session.scalars(query):
                t = round(utc(row.sampled_at).timestamp() * 1000)  # exactly the saved time, so reloading adds no copies
                quotes = points.setdefault(row.symbol, {}).setdefault(t, {})
                quotes[row.venue] = [None if row.bid is None else float(row.bid), None if row.ask is None else float(row.ask)]
        return {symbol: [[t, quotes] for t, quotes in sorted(by_time.items())] for symbol, by_time in points.items()}

    def save(self, page: str, samples: list[tuple[str, int, dict]]) -> None:
        """Insert samples: (symbol, time ms, {venue: [bid, ask]}). Ones already stored are skipped."""
        rows = [
            {"page": page, "symbol": symbol, "venue": venue, "sampled_at": datetime.fromtimestamp(t / 1000, timezone.utc),
             "bid": None if bid is None else Decimal(str(bid)), "ask": None if ask is None else Decimal(str(ask))}
            for symbol, t, quotes in samples
            for venue, (bid, ask) in quotes.items()
        ]
        if not rows:
            return
        statement = insert(PriceSample)
        if self.engine.dialect.name in ("postgresql", "sqlite"):
            dialect = __import__(f"sqlalchemy.dialects.{self.engine.dialect.name}", fromlist=["insert"])
            statement = dialect.insert(PriceSample).on_conflict_do_nothing()
        with Session(self.engine) as session, session.begin():
            session.execute(statement, rows)

    def delete_older_than(self, seconds: float) -> None:
        cutoff = datetime.now(timezone.utc) - timedelta(seconds=seconds)
        with Session(self.engine) as session, session.begin():
            session.execute(delete(PriceSample).where(PriceSample.sampled_at < cutoff))


async def load_history(history: PriceHistory, page: str, store: PriceSamples) -> None:
    try:
        saved = await asyncio.to_thread(store.load, page, history.seconds)
        history.restore(saved)
        log.info("Loaded %s chart history (%d symbols)", page, len(saved))
    except Exception:
        log.exception("Couldn't load %s chart history", page)


async def save_history(history: PriceHistory, page: str, store: PriceSamples) -> None:
    """Insert the new samples and delete rows over an hour old."""
    history.prune()
    samples = history.take_unsaved()
    try:
        if samples:
            await asyncio.to_thread(store.save, page, samples)
            samples = []  # stored, even if deleting the old rows fails
        await asyncio.to_thread(store.delete_older_than, history.seconds)
    except Exception:
        log.exception("Couldn't save %s chart history", page)
    finally:
        # Not stored (an error, or shutting down part way): try again next time. Any that were
        # stored after all are skipped then.
        history.unsaved = samples + history.unsaved


async def keep_history_saved(history: PriceHistory, page: str, store: PriceSamples | None = None,
                             every: float = SAVE_SECONDS, reload_after: float = RELOAD_SECONDS) -> None:
    """Load the page's saved history (and again after reload_after seconds), then save it every
    `every` seconds and once more when cancelled. Does nothing without a database (DATABASE_URL)."""
    if store is None:
        engine = default_engine()
        if engine is None:
            return
        store = PriceSamples(engine)
    try:
        await load_history(history, page, store)
        await asyncio.sleep(reload_after)
        await load_history(history, page, store)
        while True:
            await asyncio.sleep(every)
            await save_history(history, page, store)
    finally:
        await save_history(history, page, store)  # shutting down


async def clear_old_prices(store: PriceSamples | None = None, every: float = SAVE_SECONDS, times: int = 4) -> None:
    """Delete saved prices over an hour old, now and a few more times. Nothing saves prices any more
    (the pages are off), but an older version may have just saved its last hour as it stopped, so
    this goes on until that's old enough to delete too. Then it stops, so the database can sleep.
    Only deletes prices. Does nothing without a database (DATABASE_URL)."""
    if store is None:
        engine = default_engine()
        if engine is None:
            return
        store = PriceSamples(engine)
    for turn in range(times):
        if turn:
            await asyncio.sleep(every)
        try:
            await asyncio.to_thread(store.delete_older_than, HISTORY_SECONDS)
        except Exception:
            log.exception("Couldn't delete old prices")
