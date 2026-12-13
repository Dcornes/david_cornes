"""The order books around each trade, saved to replay it: both platforms' best BOOK_LEVELS bids and
asks on every change of a market the auto trader trades (or one with open orders): a price or
size in them changed (the same books again are not kept). They're kept in memory for the last
few seconds, and saved for a trade from BEFORE_SECONDS before it (its Polymarket fill, for a
resting quote) to AFTER_SECONDS after it, hedged or not. Nothing else is saved.

Recorded after a price's trading is done (GameBroadcaster.publish), and written to the database
(book_captures, book_snapshots) in batches on a thread of its own, so trading never waits on it.
Captures older than KEEP_DAYS are deleted once a day."""

import asyncio
import collections
import logging
import queue
import threading
import time
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import db

log = logging.getLogger(__name__)

BOOK_LEVELS = 10  # price levels a side, per platform
BEFORE_SECONDS = 1.0  # saved from this long before the trade
BUFFER_SECONDS = 3.0  # kept in memory per market (more than BEFORE_SECONDS: a trade's start can lag its price)
AFTER_SECONDS = 2.0  # saved until this long after the trade (its Polymarket fill), hedged or not
KEEP_DAYS = 30
FLUSH_SECONDS = 0.5  # how often the writer saves what's waiting
PRUNE_SECONDS = 24 * 3600

INSERT_CAPTURE = """
    INSERT INTO book_captures (trade_id, symbol, live, started_at, ended_at, note)
    VALUES (%s, %s, %s, %s, %s, %s)
    ON CONFLICT (trade_id) DO UPDATE SET ended_at = EXCLUDED.ended_at, note = EXCLUDED.note
"""
INSERT_SNAPSHOT = "INSERT INTO book_snapshots (trade_id, at, kalshi, polymarket) VALUES (%s, %s, %s, %s)"
PRUNE = """
    WITH old AS (DELETE FROM book_captures WHERE started_at < now() - make_interval(days => %s) RETURNING trade_id)
    DELETE FROM book_snapshots WHERE trade_id IN (SELECT trade_id FROM old)
"""


def levels(depth: dict) -> tuple:
    """A market's books as saved (both platforms' bids and asks, price and size), to tell a change."""
    def side(platform: str):
        book = depth.get(platform)
        if not book:
            return None
        return (tuple((float(p), float(q)) for p, q in book.get("bids", [])),
                tuple((float(p), float(q)) for p, q in book.get("asks", [])))
    return side("Kalshi"), side("Polymarket")


def utc(seconds: float) -> datetime:
    return datetime.fromtimestamp(seconds, timezone.utc)


class Capture:
    def __init__(self, trade_id: str, symbol: str, live: bool, started: float) -> None:
        self.trade_id, self.symbol, self.live, self.started = trade_id, symbol, live, started


class Tape:
    """The books in memory, the trades being captured, and the writer's queue."""

    def __init__(self, enabled=lambda: db.engine() is not None, clock=time.time) -> None:
        self.enabled, self.clock = enabled, clock
        self.recent: dict[str, collections.deque] = {}  # symbol -> (time, depth), oldest first
        self.last: dict[str, tuple] = {}  # symbol -> its books as last kept (see levels)
        self.capturing: dict[str, dict[str, Capture]] = {}  # symbol -> trade id -> capture
        self.waiting: queue.SimpleQueue = queue.SimpleQueue()  # ("capture" | "snapshot", row)
        self._thread: threading.Thread | None = None
        self.broken = False  # the tables aren't there (the migration hasn't run): stop trying

    def record(self, symbol: str, depth: dict) -> None:
        """A market's books changed: keep them (depth: platform -> {"bids", "asks"}, best first), and
        save them for any trade being captured on it."""
        key = levels(depth)
        if self.last.get(symbol) == key:  # nothing in its BOOK_LEVELS changed: nothing to keep
            return
        self.last[symbol] = key
        now = self.clock()
        books = self.recent.get(symbol)
        if books is None:
            books = self.recent[symbol] = collections.deque()
        books.append((now, depth))
        while len(books) > 1 and books[0][0] < now - BUFFER_SECONDS:  # the latest is kept however old
            books.popleft()
        for capture in list(self.capturing.get(symbol, {}).values()):
            if now - capture.started > AFTER_SECONDS:
                self.end(capture.trade_id)
            else:
                self._save(capture.trade_id, now, depth)

    def start(self, trade_id: str | None, symbol: str, live: bool) -> None:
        """A trade on `symbol`: save its books from BEFORE_SECONDS before it to AFTER_SECONDS after it
        (a timer ends it then; a change of its books after that time does too)."""
        if not trade_id or self.broken or not self.enabled():
            return
        now = self.clock()
        capture = Capture(trade_id, symbol, live, now)
        self.capturing.setdefault(symbol, {})[trade_id] = capture
        self._put("capture", (trade_id, symbol, live, utc(now - BEFORE_SECONDS), None, None))
        before = None  # the books as they stood when the window opened (unchanged since, maybe)
        for at, depth in self.recent.get(symbol, ()):
            if at >= now - BEFORE_SECONDS:
                if before is not None and at > now - BEFORE_SECONDS + 1e-6:
                    self._save(trade_id, now - BEFORE_SECONDS, before)
                before = None
                self._save(trade_id, at, depth)
            else:
                before = depth
        if before is not None:
            self._save(trade_id, now - BEFORE_SECONDS, before)
        try:
            asyncio.get_running_loop().call_later(AFTER_SECONDS, self.end, trade_id)
        except RuntimeError:  # no event loop running (a test): the next change after it ends it
            pass

    def end(self, trade_id: str | None, note: str | None = None) -> None:
        """Stop saving a trade's books (its window is over)."""
        for symbol, captures in list(self.capturing.items()):
            capture = captures.pop(trade_id, None) if trade_id else None
            if capture:
                if not captures:
                    del self.capturing[symbol]
                self._put("capture", (trade_id, symbol, capture.live, utc(capture.started - BEFORE_SECONDS),
                                      utc(min(self.clock(), capture.started + AFTER_SECONDS)), note))
                return

    def _save(self, trade_id: str, at: float, depth: dict) -> None:
        def side(platform: str):
            book = depth.get(platform)
            return Jsonb({"bids": [[float(p), float(q)] for p, q in book.get("bids", [])],
                          "asks": [[float(p), float(q)] for p, q in book.get("asks", [])]}) if book else None
        self._put("snapshot", (trade_id, utc(at), side("Kalshi"), side("Polymarket")))

    def _put(self, kind: str, row: tuple) -> None:
        self.waiting.put((kind, row))
        if self._thread is None:
            self._thread = threading.Thread(target=self._write_loop, name="book-tape", daemon=True)
            self._thread.start()

    # --- The writer's thread ---

    def take(self) -> tuple[list, list]:
        captures, snapshots = [], []
        while True:
            try:
                kind, row = self.waiting.get_nowait()
            except queue.Empty:
                return captures, snapshots
            (captures if kind == "capture" else snapshots).append(row)

    def write(self, captures: list, snapshots: list) -> None:
        with db.pooled_connection() as connection:
            with connection.cursor() as cursor:
                if captures:
                    cursor.executemany(INSERT_CAPTURE, captures)
                if snapshots:
                    cursor.executemany(INSERT_SNAPSHOT, snapshots)

    def prune(self) -> None:
        with db.pooled_connection() as connection:
            connection.execute(PRUNE, (KEEP_DAYS,))

    def _write_loop(self) -> None:
        pruned = 0.0
        while True:
            time.sleep(FLUSH_SECONDS)
            captures, snapshots = self.take()
            try:
                if time.monotonic() - pruned > PRUNE_SECONDS:
                    pruned = time.monotonic()
                    self.prune()
                if captures or snapshots:
                    self.write(captures, snapshots)
            except Exception as error:
                if "book_captures" in str(error) or "book_snapshots" in str(error):
                    self.broken = True
                    log.error("The book tape's tables aren't in the database (restart the server to run its migration): %s", error)
                    return
                log.exception("Couldn't save %d book snapshots", len(snapshots))


def load(trade_id: str) -> dict | None:
    """A trade's saved books: {"capture": {...}, "snapshots": [{"at", "Kalshi", "Polymarket"}, ...]}, or None."""
    with db.pooled_connection() as connection:
        row = connection.execute("SELECT symbol, live, started_at, ended_at, note FROM book_captures WHERE trade_id = %s",
                                 (trade_id,)).fetchone()
        if row is None:
            return None
        snapshots = connection.execute("SELECT at, kalshi, polymarket FROM book_snapshots WHERE trade_id = %s ORDER BY at, id",
                                       (trade_id,)).fetchall()
    symbol, live, started, ended, note = row
    return {"capture": {"trade_id": trade_id, "symbol": symbol, "live": live, "started_at": started.isoformat(),
                        "ended_at": ended.isoformat() if ended else None, "note": note},
            "snapshots": [{"at": at.isoformat(), "Kalshi": kalshi, "Polymarket": polymarket} for at, kalshi, polymarket in snapshots]}


TAPE = Tape()
