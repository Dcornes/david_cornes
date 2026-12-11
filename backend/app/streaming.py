"""Streaming prices to browsers with Server-Sent Events, shared by the live markets page
(app/quotes.py) and the prediction markets page (trading/broadcaster.py).

A QuoteBroadcaster keeps the latest snapshot per symbol and sends browsers a full snapshot of
each, then only what changed (an `update` event), at most once a second per symbol. A `status`
event carries every source's health whenever one changes. After two hours a `paused` event ends
the stream; the page offers to resume. run_while_watched runs a price source only while someone
is subscribed.
"""

import asyncio
import contextlib
import json
import logging
import math
import time
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

log = logging.getLogger(__name__)

UPDATES_PER_SECOND = 1  # per symbol; faster changes are combined, always ending on the newest price
HEARTBEAT_SECONDS = 15  # keeps idle connections open through proxies
MAX_STREAM_SECONDS = 2 * 60 * 60  # then the stream ends, so forgotten tabs and bots don't stream forever
IDLE_STOP_SECONDS = 2 * 60  # price sources stop this long after the last viewer leaves
QUEUE_SIZE = 200  # per browser; a browser that falls this far behind is sent full snapshots instead


def sse(data: dict | list, event: str | None = None) -> str:
    """One Server-Sent Events message. Unnamed ones arrive in the browser's onmessage."""
    name = f"event: {event}\n" if event else ""
    return f"{name}data: {json.dumps(data)}\n\n"


PRICE_FIELDS = ("best_bid", "best_ask", "spread", "crossed", "max_cross")
CROSS_WINDOW_SECONDS = 60 * 60  # "max_cross": the largest crossing in this long (while prices were streaming)
CROSS_BUCKET_SECONDS = 60  # kept as the largest crossing of each minute


HISTORY_SECONDS = 60 * 60  # each symbol's bids and asks per exchange, for the page's charts
HISTORY_SAMPLE_SECONDS = 10  # one sample per symbol this often (the page adds live points itself)


class PriceHistory:
    """Each symbol's best bid and ask per exchange over the last hour, one sample every 10
    seconds, for the charts. Sent to a browser when it connects (a `history` event)."""

    def __init__(self, seconds: float = HISTORY_SECONDS, sample: float = HISTORY_SAMPLE_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        self.seconds, self.sample, self.clock = seconds, sample, clock
        # symbol -> [[time ms, {exchange: [bid, ask]}], ...], oldest first. A deque, since the oldest
        # point is dropped as each new one comes in.
        self.points: dict[str, deque[list]] = {}
        self.unsaved: list[tuple[str, int, dict]] = []  # (symbol, time ms, quotes) not yet saved (app/history_store.py)

    def record(self, snapshot: dict) -> None:
        now = self.clock()
        points = self.points.setdefault(snapshot["symbol"], deque())
        if points and now * 1000 - points[-1][0] < self.sample * 1000:
            return
        quotes = {q["exchange"]: [number(q.get("bid")), number(q.get("ask"))] for q in snapshot.get("exchanges", [])}
        points.append([int(now * 1000), quotes])
        self.unsaved.append((snapshot["symbol"], int(now * 1000), quotes))
        cutoff = (now - self.seconds) * 1000
        while points and points[0][0] < cutoff:
            points.popleft()
        # Samples waiting to be saved expire too, so they can't pile up without a working database.
        while self.unsaved and self.unsaved[0][1] < cutoff:
            self.unsaved.pop(0)

    def prune(self) -> bool:
        """Drop points over an hour old (and symbols left empty). True if anything went."""
        cutoff = (self.clock() - self.seconds) * 1000
        removed = False
        for symbol in list(self.points):
            kept = deque(p for p in self.points[symbol] if p[0] >= cutoff)
            if len(kept) != len(self.points[symbol]):
                removed = True
                self.points[symbol] = kept
            if not kept:
                del self.points[symbol]
        return removed

    def restore(self, saved: dict) -> None:
        """Merge in saved points (e.g. after a restart), in time order. Ones already here are kept
        as they are, so this can be done again later to pick up newly saved ones."""
        for symbol, points in saved.items():
            by_time = {p[0]: p for p in points} | {p[0]: p for p in self.points.get(symbol, [])}
            self.points[symbol] = deque(by_time[t] for t in sorted(by_time))
        self.prune()

    def take_unsaved(self) -> list[tuple[str, int, dict]]:
        """The samples recorded since the last call (to save them)."""
        samples, self.unsaved = self.unsaved, []
        return samples

    def forget(self, symbol: str) -> None:
        self.points.pop(symbol, None)
        self.unsaved = [sample for sample in self.unsaved if sample[0] != symbol]


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


class CrossWindow:
    """The largest crossing (best bid minus best ask, when the bid is above) per symbol over the
    last hour. Every published snapshot counts, not just the ones sent to browsers, so a brief
    crossing between sends isn't missed. Kept as one largest crossing per minute."""

    def __init__(self, seconds: float = CROSS_WINDOW_SECONDS, bucket: float = CROSS_BUCKET_SECONDS,
                 clock: Callable[[], float] = time.time) -> None:
        self.seconds, self.bucket, self.clock = seconds, bucket, clock
        self.buckets: dict[str, dict[int, tuple[Decimal, dict]]] = {}  # symbol -> minute -> (gap, crossing)

    def record(self, snapshot: dict) -> dict | None:
        """Note the snapshot's crossing (if any); the largest of the window, or None."""
        now = self.clock()
        minute = int(now // self.bucket)
        buckets = self.buckets.setdefault(snapshot["symbol"], {})
        bid, ask = snapshot.get("best_bid"), snapshot.get("best_ask")
        if snapshot.get("crossed") and bid and ask:
            try:
                gap = Decimal(bid["price"]) - Decimal(ask["price"])
            except (InvalidOperation, TypeError, KeyError):
                gap = None
            if gap is not None and gap > 0 and (minute not in buckets or gap > buckets[minute][0]):
                buckets[minute] = (gap, {
                    "gap": str(gap), "bid": bid["price"], "bid_exchange": bid["exchange"],
                    "ask": ask["price"], "ask_exchange": ask["exchange"],
                    "at": datetime.fromtimestamp(now, timezone.utc).isoformat(),
                })
        oldest = minute - int(self.seconds // self.bucket)
        for old in [m for m in buckets if m <= oldest]:
            del buckets[old]
        return max(buckets.values(), key=lambda entry: entry[0])[1] if buckets else None

    def forget(self, symbol: str) -> None:
        self.buckets.pop(symbol, None)


def price_changed(old: dict | None, new: dict) -> bool:
    return old is None or (old["bid"], old["ask"]) != (new["bid"], new["ask"])


def snapshot_update(before: dict, after: dict, changed: Callable[[dict | None, dict], bool] = price_changed) -> dict:
    """What changed in a pair between two snapshots: the exchanges whose quote changed by the
    `changed` rule (sent whole, with current quantities; by default only bid or ask price changes
    count, not quantity-only ones), the exchanges that dropped out, and the overall best bid/ask
    (always included; it's small)."""
    old = {q["exchange"]: q for q in before["exchanges"]}
    new = {q["exchange"]: q for q in after["exchanges"]}
    return {
        "symbol": after["symbol"],
        "changed": [q for name, q in new.items() if changed(old.get(name), q)],
        "removed": [name for name in old if name not in new],
        **{field: after[field] for field in PRICE_FIELDS},
    }


def apply_update(before: dict, update: dict) -> dict:
    """The snapshot a browser has after applying an update (same merge as the frontend)."""
    quotes = {q["exchange"]: q for q in before["exchanges"]}
    for name in update["removed"]:
        del quotes[name]
    for quote in update["changed"]:
        quotes[quote["exchange"]] = quote
    return {
        "symbol": update["symbol"],
        "exchanges": [quotes[name] for name in sorted(quotes)],
        **{field: update[field] for field in PRICE_FIELDS},
    }


def is_empty(update: dict, before: dict) -> bool:
    """Nothing a browser would see changes (e.g. a price moved and moved back within the interval)."""
    return not update["changed"] and not update["removed"] and all(update[f] == before[f] for f in PRICE_FIELDS)


class QuoteBroadcaster:
    """Keeps the latest snapshot per pair and sends changes to every subscriber.

    Each pair is sent at most once per min_interval seconds. A snapshot that arrives
    sooner isn't lost: the newest one is sent as soon as the interval is up. The first
    send of a pair is the full snapshot; after that only the exchanges whose prices
    changed since the last send. Each message is serialized once and the same string
    goes to every subscriber.
    """

    def __init__(self, min_interval: float = 1 / UPDATES_PER_SECOND,
                 changed: Callable[[dict | None, dict], bool] = price_changed, keep_history: bool = False) -> None:
        self.min_interval = min_interval
        self.changed = changed  # when an exchange's quote is worth sending
        self.latest: dict[str, dict] = {}  # symbol -> newest snapshot (sent or not yet)
        # symbol -> what browsers have: current prices, but quantities and times only as of
        # each exchange's last price change. New browsers start from this.
        self.sent: dict[str, dict] = {}
        self._last_sent: dict[str, float] = {}  # symbol -> time.monotonic() of last send
        self._scheduled: dict[str, asyncio.TimerHandle] = {}  # symbol -> pending delayed send
        self._subscribers: set[asyncio.Queue[str]] = set()
        self.feeds: list[dict] = []  # latest health of each exchange feed
        self.watched = asyncio.Event()  # set while anyone is subscribed
        self.crosses = CrossWindow()  # largest crossing per symbol in the past hour (kept across resets)
        # Each symbol's past hour of bids and asks, for the charts (kept across resets too).
        self.history = PriceHistory() if keep_history else None

    def publish_status(self, feeds: list[dict]) -> None:
        """Send every exchange feed's health. Rare (only on changes), so not rate limited."""
        self.feeds = feeds
        self._broadcast(sse(feeds, event="status"))

    def publish(self, snapshot: dict) -> None:
        symbol = snapshot["symbol"]
        snapshot = {**snapshot, "max_cross": self.crosses.record(snapshot)}
        self.record_history(snapshot)
        self.latest[symbol] = snapshot
        if symbol in self._scheduled:
            return  # a send is already booked; it will use this newer snapshot
        wait = self._last_sent.get(symbol, -math.inf) + self.min_interval - time.monotonic()
        if wait <= 0:
            self._send(symbol)
        else:
            self._scheduled[symbol] = asyncio.get_running_loop().call_later(wait, self._send, symbol)

    def record_history(self, snapshot: dict) -> None:
        """Add a point to the charts (at most one per symbol every 10 seconds)."""
        if self.history:
            self.history.record(snapshot)

    def _send(self, symbol: str) -> None:
        self._scheduled.pop(symbol, None)
        self._last_sent[symbol] = time.monotonic()
        before, after = self.sent.get(symbol), self.latest[symbol]
        if before is None:
            self.sent[symbol] = after
            self._broadcast(sse(after))  # serialized once, shared by every subscriber
            return
        update = snapshot_update(before, after, self.changed)
        if is_empty(update, before):
            return
        self.sent[symbol] = apply_update(before, update)
        self._broadcast(sse(update, event="update"))

    def _broadcast(self, message: str) -> None:
        for queue in self._subscribers:
            if queue.full():
                self._resync(queue)  # message is already included in the fresh snapshots
            else:
                queue.put_nowait(message)

    def initial_messages(self) -> list[str]:
        """Everything a browser needs to start from: feed health and a full snapshot of every pair."""
        status = [sse(self.feeds, event="status")] if self.feeds else []
        return status + [sse(snapshot) for snapshot in self.sent.values()]

    def _resync(self, queue: asyncio.Queue[str]) -> None:
        """A browser fell far behind. Updates only make sense in order, so instead of dropping
        some, replace its whole backlog with full snapshots of the current state."""
        while not queue.empty():
            queue.get_nowait()
        for message in self.initial_messages():
            queue.put_nowait(message)

    def subscribe(self) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(QUEUE_SIZE)
        self._subscribers.add(queue)
        self.watched.set()
        return queue

    def unsubscribe(self, queue: asyncio.Queue[str]) -> None:
        self._subscribers.discard(queue)
        if not self._subscribers:
            self.watched.clear()

    def reset(self) -> None:
        """Forget every price (the feeds stopped), so the next viewer doesn't see old ones as current."""
        for handle in self._scheduled.values():
            handle.cancel()
        self._scheduled.clear()
        self.latest.clear()
        self.sent.clear()
        self._last_sent.clear()
        self.feeds = []

    @property
    def subscriber_count(self) -> int:
        return len(self._subscribers)


async def event_stream(
    source: QuoteBroadcaster, heartbeat: float = HEARTBEAT_SECONDS, max_seconds: float = MAX_STREAM_SECONDS
) -> AsyncIterator[str]:
    """Send feed health and a full snapshot of every pair, then each change as it happens.

    The snapshots are as of the last send (not the newest), because the updates that
    follow are relative to those. After max_seconds a `paused` event is sent and the
    stream ends; the page then waits for the viewer to resume instead of reconnecting.
    """
    deadline = time.monotonic() + max_seconds
    queue = source.subscribe()
    try:
        if source.history:  # the past hour for the charts, once (not part of a resync)
            source.history.prune()
            yield sse({symbol: list(points) for symbol, points in source.history.points.items()}, event="history")
        for message in source.initial_messages():
            yield message
        while (remaining := deadline - time.monotonic()) > 0:
            try:
                message = await asyncio.wait_for(queue.get(), timeout=min(heartbeat, remaining))
            except TimeoutError:
                if deadline - time.monotonic() > 0:
                    yield ": heartbeat\n\n"  # SSE comment; browsers ignore it
                continue
            yield message
        yield sse({"after_seconds": max_seconds}, event="paused")
    finally:
        source.unsubscribe(queue)  # browser disconnected


async def run_while_watched(
    source: QuoteBroadcaster, job: Callable[[], Awaitable[None]], name: str,
    idle_stop: float = IDLE_STOP_SECONDS, check: float = 5,
) -> None:
    """Run job() only while someone is subscribed to source: start it when the first viewer
    connects, stop it idle_stop seconds after the last one leaves. Until cancelled."""
    while True:
        await source.watched.wait()
        task = asyncio.create_task(job())
        idle_since: float | None = None
        try:
            while not task.done():
                await asyncio.sleep(check)
                if source.subscriber_count:
                    idle_since = None
                elif idle_since is None:
                    idle_since = time.monotonic()
                elif time.monotonic() - idle_since >= idle_stop:
                    break
        finally:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        log.info("Nobody is watching; %s stopped", name)
        source.reset()
