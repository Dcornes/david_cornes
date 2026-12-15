"""Bitcoin's spot price, recorded beside its markets' books (trading/book_history.py) for backtests: the
move its markets follow, so a backtest (and later a setting) can see it coming. From Coinbase's public
ticker (no key), on a thread and event loop of its own so it never holds up the trading loop. It runs
only while a Bitcoin market's books are being recorded, and stops IDLE_SECONDS after the last one.

Each row: this computer's time it arrived (`at`), Coinbase's own time on it (`exchange_at`), the last
trade price, and the best bid and ask; at most one every SPOT_SECONDS (the latest then), and always
when the price moves (Bitcoin trades many times a second). Saved through the book recorder's writer
thread, into spot_history. SPOT_HISTORY=off turns it off."""

import asyncio
import json
import logging
import os
import threading
import time
from datetime import datetime, timezone

from trading import auto_trader, book_history

log = logging.getLogger(__name__)

URL = "wss://ws-feed.exchange.coinbase.com"
SOURCE, SYMBOL = "coinbase", "BTC-USD"
SPOT_SECONDS = 0.1  # a row at most this often while only the bid or ask moves
IDLE_SECONDS = 60.0  # no Bitcoin book recorded this long: stop
RETRY_SECONDS = 5.0


def parse_time(stamp) -> datetime | None:
    """Coinbase's ISO time (to the microsecond, "Z")."""
    if not isinstance(stamp, str):
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def is_bitcoin(market: dict) -> bool:
    """A recorded Bitcoin market: by its Kalshi ticker (KXBTC15M-, KXBTCD-, ...), or its group."""
    group = str(market.get("group") or "")
    return str(market.get("kalshi_ticker") or "").startswith("KXBTC") or group.upper() == "BTC" or group in auto_trader.BTC_GROUP_IDS


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class Spot:
    def __init__(self, put=None, clock=time.time, enabled=lambda: os.environ.get("SPOT_HISTORY", "").lower() != "off") -> None:
        self.put = put or (lambda row: book_history.HISTORY._put("spot", row))
        self.clock, self.enabled = clock, enabled
        self.wanted_at = 0.0  # when a Bitcoin market's books were last recorded
        self.last: tuple | None = None  # (when kept, price) of the last row
        self._thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def wanted(self, market: dict) -> None:
        """A market's books were queued (book_history's listeners): a Bitcoin one keeps the spot recording."""
        if not is_bitcoin(market) or not self.enabled():
            return
        self.wanted_at = self.clock()
        with self.lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._run, name="spot-history", daemon=True)
                self._thread.start()

    def idle(self) -> bool:
        return self.clock() - self.wanted_at > IDLE_SECONDS

    def take(self, message: dict) -> None:
        """A ticker message: keep it if the price moved, or SPOT_SECONDS since the last."""
        if message.get("type") != "ticker" or message.get("product_id") != SYMBOL:
            return
        price = number(message.get("price"))
        if price is None:
            return
        now = self.clock()
        if self.last is not None and self.last[1] == price and now - self.last[0] < SPOT_SECONDS:
            return
        self.last = (now, price)
        self.put((SOURCE, SYMBOL, datetime.fromtimestamp(now, timezone.utc), parse_time(message.get("time")), price,
                  number(message.get("best_bid")), number(message.get("best_ask"))))

    def _run(self) -> None:
        asyncio.run(self._stream_while_wanted())

    async def _stream_while_wanted(self) -> None:
        import websockets

        from prediction_markets import tls
        while not self.idle() and not book_history.HISTORY.broken:
            try:
                async with websockets.connect(URL, ssl=tls.context(), compression=None, open_timeout=10) as ws:
                    await ws.send(json.dumps({"type": "subscribe", "product_ids": [SYMBOL], "channels": ["ticker"]}))
                    while not self.idle():
                        try:
                            raw = await asyncio.wait_for(ws.recv(), timeout=10)
                        except asyncio.TimeoutError:
                            continue
                        self.take(json.loads(raw))
            except Exception:
                log.warning("Bitcoin's spot feed dropped: reconnecting", exc_info=True)
                await asyncio.sleep(RETRY_SECONDS)
        log.info("Bitcoin's spot recording stopped: no Bitcoin market recorded in %.0f s", IDLE_SECONDS)


SPOT = Spot()
book_history.HISTORY.listeners.append(SPOT.wanted)
