"""Keeps each markets page's chart history (the past hour of bids and asks) in the database, so
a restart or deploy doesn't empty the charts. One cache_entries row per page, rewritten once a
minute: with the new points while prices stream, and without points over an hour old, which are
dropped even while nobody is watching (so the row empties after an idle hour)."""

import asyncio
import logging

from lift_vertical.day_store import PostgresDays

from app.streaming import PriceHistory

log = logging.getLogger(__name__)

SAVE_SECONDS = 60


async def keep_history_saved(history: PriceHistory, key: str, store: PostgresDays | None = None,
                             every: float = SAVE_SECONDS) -> None:
    """Load the saved history, then save it whenever it changes (checked every `every` seconds).
    Does nothing without a database (DATABASE_URL). Until cancelled."""
    store = store or PostgresDays.from_env()
    if store is None:
        return
    try:
        entry = await asyncio.to_thread(store.load_entry, key)
        if entry:
            history.restore(entry[0])
            log.info("Restored chart history %s (%d symbols)", key, len(history.points))
    except Exception:
        log.exception("Couldn't load chart history %s; starting empty", key)
    history.changed = False
    while True:
        await asyncio.sleep(every)
        history.prune()  # an hour old: gone from memory and, below, from the database
        if not history.changed:
            continue
        history.changed = False
        try:
            await asyncio.to_thread(store.save_entry, key, history.points)
        except Exception:
            history.changed = True  # try again next time
            log.exception("Couldn't save chart history %s", key)
