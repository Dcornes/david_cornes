"""A row per resting order once it's done (resting_order_log): when it rested, for how long, how it
ended (filled, cancelled, refused) and, for a cancel, why (`reason`, and `reason_kind`: a short
category to count by). Paper orders too, marked live false.

Called from Rester._done on the main loop: it only queues the row. A thread of its own writes
what's waiting every FLUSH_SECONDS, so trading never waits on the database. Rows older than
KEEP_DAYS are deleted once a day."""

import logging
import queue
import threading
import time
from datetime import datetime, timezone

from app import db

log = logging.getLogger(__name__)

FLUSH_SECONDS = 2.0
KEEP_DAYS = 30
PRUNE_SECONDS = 24 * 3600

INSERT = """
    INSERT INTO resting_order_log (live, symbol, action, price, quantity, filled, kalshi_price, order_id,
                                   placed_at, ended_at, rested_ms, outcome, reason_kind, reason)
    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
"""
PRUNE = "DELETE FROM resting_order_log WHERE placed_at < now() - make_interval(days => %s)"
OPEN = """
    INSERT INTO resting_open (order_id, symbol, action, price, quantity, placed_at) VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (order_id) DO NOTHING
"""
CLOSE = "DELETE FROM resting_open WHERE order_id = %s"
LOAD_OPEN = "SELECT order_id, symbol, action, price, quantity, placed_at FROM resting_open"

# (what a reason starts with, its kind), first match wins
KINDS = (
    ("Kalshi moved", "kalshi_moved"),
    ("moving to", "moving"),
    ("thin Kalshi depth", "thin_depth"),
    ("not enough at Kalshi's", "depth_gap"),
    ("no Kalshi bid", "depth_gap"),
    ("no Kalshi ask", "depth_gap"),
    ("fast market", "fast_market"),
    ("settles in", "settlement"),
    ("refused", "refused"),
    ("its hedge failed", "hedge_failed"),
    ("the order type or edge changed", "settings"),
    ("the quantity changed", "settings"),
    ("switched between paper and live", "settings"),
    ("the auto trader stopped", "trader_stopped"),
    ("not one of the auto trader's markets", "not_traded"),
    ("no quantity for its group", "not_traded"),
    ("no profitable price", "no_edge"),
    ("Polymarket's order stream", "platform"),
)


def kind_of(reason: str | None) -> str | None:
    """A cancel reason's category (KINDS), "price_range" for the price range's, or "other"."""
    if not reason:
        return None
    for start, kind in KINDS:
        if reason.startswith(start):
            return kind
    if "below the lowest" in reason or "above the highest" in reason or "band" in reason or "has no bid" in reason or "has no ask" in reason:
        return "price_range"
    if reason.endswith("by Polymarket"):
        return "platform"
    return "other"


def outcome_of(quote) -> str:
    if quote.filled >= quote.quantity - 1e-9:
        return "filled"
    if (quote.why or "").startswith("refused"):
        return "refused"
    return "partly filled, cancelled" if quote.filled > 1e-9 else "cancelled"


def utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


class RestLog:
    def __init__(self, enabled=lambda: db.engine() is not None, clock=time.time) -> None:
        self.enabled, self.clock = enabled, clock
        self.waiting: queue.SimpleQueue = queue.SimpleQueue()
        # resting_open changes, in order: ("open", row) when a live order rests, ("close", order_id) when done
        self.open_changes: queue.SimpleQueue = queue.SimpleQueue()
        self._thread: threading.Thread | None = None
        self.broken = False  # the table isn't there (the migration hasn't run): stop trying

    def opened(self, quote) -> None:
        """A live resting order is on Polymarket: note it in resting_open until it's done, so that if the
        server stops without cancelling it, the next one knows it's the bot's (sweep_orphans)."""
        if self.broken or not self.enabled() or not quote.live or not quote.order_id:
            return
        self.open_changes.put(("open", (quote.order_id, quote.symbol, quote.action, quote.price, quote.quantity,
                                        utc(getattr(quote, "placed_wall", None) or self.clock()))))
        self._start()

    def closed(self, order_id: str) -> None:
        """One of resting_open's orders is done (or was found gone): forget it."""
        if self.broken or not self.enabled() or not order_id:
            return
        self.open_changes.put(("close", order_id))
        self._start()

    def load_open(self) -> dict[str, tuple]:
        """resting_open's orders: order id -> (symbol, action, price, quantity, placed_at). Blocks."""
        with db.pooled_connection() as connection:
            return {r[0]: tuple(r[1:]) for r in connection.execute(LOAD_OPEN).fetchall()}

    def _start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._write_loop, name="rest-log", daemon=True)
            self._thread.start()

    def take_open_changes(self) -> list:
        changes = []
        while True:
            try:
                changes.append(self.open_changes.get_nowait())
            except queue.Empty:
                return changes

    def ended(self, quote) -> None:
        """A resting order is done: queue its row."""
        if self.broken or not self.enabled():
            return
        if quote.live and quote.order_id:
            self.open_changes.put(("close", quote.order_id))
        now = self.clock()
        placed = getattr(quote, "placed_wall", None) or now
        reason = None if quote.filled >= quote.quantity - 1e-9 else quote.why
        self.waiting.put((quote.live, quote.symbol, quote.action, quote.price, quote.quantity, quote.filled,
                          quote.kalshi_price, quote.order_id, utc(placed), utc(now), max(0, round((now - placed) * 1000)),
                          outcome_of(quote), kind_of(reason), reason))
        self._start()

    def take(self) -> list:
        rows = []
        while True:
            try:
                rows.append(self.waiting.get_nowait())
            except queue.Empty:
                return rows

    def write(self, rows: list) -> None:
        with db.pooled_connection() as connection:
            with connection.cursor() as cursor:
                cursor.executemany(INSERT, rows)

    def _write_loop(self) -> None:
        pruned = 0.0
        while True:
            time.sleep(FLUSH_SECONDS)
            rows = self.take()
            changes = self.take_open_changes()
            try:
                if changes:
                    with db.pooled_connection() as connection:
                        with connection.cursor() as cursor:
                            for kind, value in changes:  # in order: an order opened and closed in one flush ends gone
                                cursor.execute(OPEN if kind == "open" else CLOSE, value if kind == "open" else (value,))
            except Exception:
                log.exception("Couldn't save %d resting_open changes", len(changes))
            try:
                if time.monotonic() - pruned > PRUNE_SECONDS:
                    pruned = time.monotonic()
                    with db.pooled_connection() as connection:
                        connection.execute(PRUNE, (KEEP_DAYS,))
                if rows:
                    self.write(rows)
            except Exception as error:
                if "resting_order_log" in str(error):
                    self.broken = True
                    log.error("resting_order_log isn't in the database (restart the server to run its migration): %s", error)
                    return
                log.exception("Couldn't save %d resting orders' rows", len(rows))


LOG = RestLog()
