"""Order books for backtesting, of the markets the recorder tab's recordings record (trading/recorder.py):
both platforms' best LEVELS bids and asks (Kalshi's YES terms; Polymarket's as the symbol's side), on
every change of either platform's best bid or ask price at once, on a change of a best price's size at
most every SIZE_SECONDS (each, nearly: what's about to be eaten), and on a change only further down at
most every DEEP_SECONDS (Kalshi's sizes change hundreds of times a second in a busy market). With each,
both platforms' own time on their book's last change (kalshi_at, polymarket_at: Kalshi's ts_ms,
Polymarket's transactTime), beside `at`, this computer's when it arrived. Saved in
book_history with the recording's id, and what each market is in book_history_markets (by Kalshi
ticker). Unlike the book tape (trading/book_tape.py) it isn't tied to trades.

Kept after a price's trading is done (GameBroadcaster.tape): the main loop only compares the books
with the last ones kept and queues a row; a thread of its own writes what's waiting every
FLUSH_SECONDS. Rows older than KEEP_DAYS are deleted once a day. BOOK_HISTORY=off turns it off."""

import logging
import os
import queue
import threading
import time
from datetime import datetime, timezone

from psycopg.types.json import Jsonb

from app import db
from trading.book_tape import levels

log = logging.getLogger(__name__)

FLUSH_SECONDS = 1.0
LEVELS = 5  # price levels a side, per platform
# a change of a best bid's or ask's size (not its price): kept at most this often per market. Not for the
# disk (2026-12-14: ~3 GB a day): looking at the books on every change held the event loop for seconds
SIZE_SECONDS = float(os.environ.get("BOOK_SIZE_SECONDS") or 0.05)
DEEP_SECONDS = 1.0  # a change below the best bid and ask only: kept at most this often per market
KEEP_DAYS = int(os.environ.get("BOOK_HISTORY_DAYS") or 90)
PRUNE_SECONDS = 24 * 3600

INSERT = ("INSERT INTO book_history (kalshi_ticker, at, kalshi, polymarket, recording_id, kalshi_at, polymarket_at) "
          "VALUES (%s, %s, %s, %s, %s, %s, %s)")
UPSERT_MARKET = """
    INSERT INTO book_history_markets (kalshi_ticker, symbol, polymarket_market, polymarket_is_yes, market_group, kind, title, start)
    VALUES (%(kalshi_ticker)s, %(symbol)s, %(polymarket_market)s, %(polymarket_is_yes)s, %(group)s, %(kind)s, %(title)s, %(start)s)
    ON CONFLICT (kalshi_ticker) DO UPDATE
    SET symbol = EXCLUDED.symbol, polymarket_market = EXCLUDED.polymarket_market, polymarket_is_yes = EXCLUDED.polymarket_is_yes,
        market_group = EXCLUDED.market_group, kind = EXCLUDED.kind, title = EXCLUDED.title, start = EXCLUDED.start, last_at = now()
"""
PRUNE = "DELETE FROM book_history WHERE at < now() - make_interval(days => %s)"
INSERT_TRADE = "INSERT INTO trade_history (kalshi_ticker, platform, at, price, quantity, taker, recording_id) VALUES (%s, %s, %s, %s, %s, %s, %s)"
PRUNE_TRADES = "DELETE FROM trade_history WHERE at < now() - make_interval(days => %s)"
INSERT_SPOT = "INSERT INTO spot_history (source, symbol, at, exchange_at, price, bid, ask) VALUES (%s, %s, %s, %s, %s, %s, %s)"
PRUNE_SPOT = "DELETE FROM spot_history WHERE at < now() - make_interval(days => %s)"
INSERT_GAME = ("INSERT INTO game_history (milestone_id, sport, at, exchange_at, status, period, clock, away_points, home_points, "
               "possession, down, distance, yardline, ball_on, goal_to_go, red_zone, last_play, details) "
               "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)")
UPSERT_GAME_EVENT = ("INSERT INTO game_history_events (event_ticker, milestone_id, sport, game_event_ticker) VALUES (%s, %s, %s, %s) "
                     "ON CONFLICT (event_ticker) DO UPDATE SET milestone_id = EXCLUDED.milestone_id, sport = EXCLUDED.sport, "
                     "game_event_ticker = EXCLUDED.game_event_ticker")
PRUNE_GAMES = "DELETE FROM game_history WHERE at < now() - make_interval(days => %s)"
INSERT_OTHER = {"spot": INSERT_SPOT, "game": INSERT_GAME, "game_event": UPSERT_GAME_EVENT}  # the rows besides books, by kind


def exchange_time(book) -> datetime | None:
    """A live book's own time on its last change, if its platform sends one: Kalshi's (YesBook.at_ms), or
    Polymarket's transactTime (MarketBook.at, through a TeamBook), an ISO time to the nanosecond."""
    ms = getattr(book, "at_ms", None)
    if ms:
        return datetime.fromtimestamp(ms / 1000, timezone.utc)
    stamp = getattr(getattr(book, "book", book), "at", None)
    if not isinstance(stamp, str) or "T" not in stamp:
        return None
    try:
        whole, _, rest = stamp.rstrip("Z").partition(".")
        return datetime.fromisoformat(f"{whole}.{(rest[:6] or '0').ljust(6, '0')}+00:00")
    except ValueError:
        return None


def side(book: dict | None):
    return Jsonb({"bids": [[float(p), float(q)] for p, q in book.get("bids", [])],
                  "asks": [[float(p), float(q)] for p, q in book.get("asks", [])]}) if book else None


class History:
    def __init__(self, enabled=lambda: db.engine() is not None and os.environ.get("BOOK_HISTORY", "").lower() != "off",
                 clock=time.time) -> None:
        self.enabled, self.clock = enabled, clock
        self.checked: dict[str, tuple] = {}  # ticker -> (best prices, when the books were last looked at)
        self.last: dict[str, tuple] = {}  # Kalshi ticker -> (its books as last kept, best prices, best levels, when)
        self.described: set[str] = set()  # tickers whose book_history_markets row was queued this run
        self.waiting: queue.SimpleQueue = queue.SimpleQueue()  # ("market" | "book", row)
        self._thread: threading.Thread | None = None
        self.broken = False  # the tables aren't there (the migration hasn't run): stop trying
        self.extras: dict[str, list] = {}  # the other rows take() found waiting (spot, game...), for the write that follows
        # told of each market whose books are queued: Bitcoin's spot (spot_history) and games' live data
        # (game_history) are recorded while their markets are
        self.listeners: list = []

    def due(self, ticker: str | None, top: dict) -> bool:
        """Worth building a market's books to look at? Yes when a best price moved (from `top`, each
        platform's best bid and ask, cheap to get), else at most every SIZE_SECONDS: building them on
        every change was too slow for Bitcoin's 15-minute books (hundreds a second), which held up the
        event loop for seconds."""
        if not ticker:
            return False
        prices = tuple(sorted((platform, tuple(book.get("bids", [])[:1] and [book["bids"][0][0]]),
                               tuple(book.get("asks", [])[:1] and [book["asks"][0][0]])) for platform, book in top.items() if book))
        now = self.clock()
        last = self.checked.get(ticker)
        if last is not None and last[0] == prices and now - last[1] < SIZE_SECONDS:
            return False
        self.checked[ticker] = (prices, now)
        return True

    def record(self, market: dict, depth: dict, books: dict | None = None) -> None:
        """A market's books changed: queue them if they differ from the last kept. `market`: its
        kalshi_ticker, symbol, polymarket_market, polymarket_is_yes, group, kind, title, start. `books`:
        platform -> its live book, for the platform's own time on it (exchange_time)."""
        ticker = market.get("kalshi_ticker")
        if self.broken or not ticker or not self.enabled():
            return
        depth = {platform: {"bids": list(book.get("bids", []))[:LEVELS], "asks": list(book.get("asks", []))[:LEVELS]}
                 for platform, book in depth.items() if book}
        key = levels(depth)
        top = tuple(None if s is None else (s[0][:1], s[1][:1]) for s in key)
        prices = tuple(None if s is None else tuple(level[0][0] if level else None for level in s) for s in top)
        now = self.clock()
        last = self.last.get(ticker)
        if last is not None and last[1] == prices:  # the best prices as they were: maybe not yet
            if last[0] == key:
                return
            if now - last[3] < (SIZE_SECONDS if last[2] != top else DEEP_SECONDS):
                return  # a size, or only deeper down, kept a moment ago
        self.last[ticker] = (key, prices, top, now)
        if ticker not in self.described:
            self.described.add(ticker)
            self._put("market", {k: v for k, v in market.items() if k != "recording_id"})
        books = books or {}
        self._put("book", (ticker, datetime.fromtimestamp(now, timezone.utc),
                           side(depth.get("Kalshi")), side(depth.get("Polymarket")), market.get("recording_id"),
                           exchange_time(books.get("Kalshi")), exchange_time(books.get("Polymarket"))))
        for listener in self.listeners:
            try:
                listener(market)
            except Exception:
                log.exception("A book_history listener failed")

    def record_trade(self, market: dict, platform: str, price: float, quantity: float, taker: str | None) -> None:
        """A trade in a recorded market (its price and taker's side, buy or sell, in the market's terms): queue it."""
        ticker = market.get("kalshi_ticker")
        if self.broken or not ticker or not self.enabled():
            return
        self._put("trade", (ticker, platform, datetime.fromtimestamp(self.clock(), timezone.utc), round(price, 4), quantity, taker,
                            market.get("recording_id")))

    def _put(self, kind: str, row) -> None:
        self.waiting.put((kind, row))
        if self._thread is None:
            self._thread = threading.Thread(target=self._write_loop, name="book-history", daemon=True)
            self._thread.start()

    def take(self) -> tuple[list, list, list]:
        found: dict[str, list] = {"market": [], "book": [], "trade": []}
        while True:
            try:
                kind, row = self.waiting.get_nowait()
            except queue.Empty:
                self.extras = {k: v for k, v in found.items() if k not in ("market", "book", "trade")}
                return found["market"], found["book"], found["trade"]
            found.setdefault(kind, []).append(row)

    def write(self, markets: list, books: list, trades: list | None = None, extras: dict[str, list] | None = None) -> None:
        with db.pooled_connection() as connection:
            with connection.cursor() as cursor:
                if markets:
                    cursor.executemany(UPSERT_MARKET, markets)
                if books:
                    cursor.executemany(INSERT, books)
                if trades:
                    cursor.executemany(INSERT_TRADE, trades)
                for kind, rows in (extras or {}).items():
                    if rows:
                        cursor.executemany(INSERT_OTHER[kind], rows)

    def _write_loop(self) -> None:
        pruned = 0.0
        while True:
            time.sleep(FLUSH_SECONDS)
            markets, books, trades = self.take()
            extras = self.extras
            try:
                if time.monotonic() - pruned > PRUNE_SECONDS:
                    pruned = time.monotonic()
                    with db.pooled_connection() as connection:
                        connection.execute(PRUNE, (KEEP_DAYS,))
                        connection.execute(PRUNE_TRADES, (KEEP_DAYS,))
                        connection.execute(PRUNE_SPOT, (KEEP_DAYS,))
                        connection.execute(PRUNE_GAMES, (KEEP_DAYS,))
                if markets or books or trades or any(extras.values()):
                    self.write(markets, books, trades, extras)
            except Exception as error:
                if any(name in str(error) for name in ("book_history", "spot_history", "kalshi_at", "game_history")):
                    self.broken = True
                    log.error("book_history isn't in the database (restart the server to run its migration): %s", error)
                    return
                log.exception("Couldn't save %d books to book_history", len(books))


HISTORY = History()
