"""The order sender: one thread that sends live orders, fed by a queue any thread can put work on.

Live fills used to be sent from the server's main event loop, which also runs the price streams,
the spray table and every page's requests; when that loop was busy (stalls of 0.5 to 1.6 s were
seen) orders waited behind it. Now a fill's legs go on this queue the moment the fill is found, and
a thread of its own, with its own event loop and its own HTTPS connections to the exchanges, sends
them. Nothing else runs on that loop, so an order never waits for page work.

- submit(job) puts any `async def job(client)` on the queue from any thread and returns a
  concurrent.futures.Future for its result; run(job) is the same, awaited from an event loop.
- send_fill(fill, instruments, key) sends a live fill's two legs (app/live_orders.send) on a copy of
  the fill, so the sender never changes a dict the main loop is reading; apply_legs copies what the
  platforms answered back onto the fill.
- Jobs start in the order they're queued and run side by side (a fill's two legs go at once, and a
  burst of fills doesn't wait for each other's follow-up reads); the exchanges' rate limits are kept
  by app/rate_limits.py's buckets, which orders reach first.
- While running, it touches each exchange every WARM_SECONDS so its connections stay open and an
  order doesn't pay for a new TLS handshake.

It starts with the first job and stops at shutdown (stop), finishing the jobs already queued.
"""

import asyncio
import concurrent.futures
import copy
import logging
import threading
import time
from collections.abc import Awaitable, Callable
from typing import TypeVar

import httpx
from prediction_markets import kalshi_ws
from prediction_markets import polymarket_us as pm_us

from app import rate_limits
from trading import latency, live_orders

log = logging.getLogger(__name__)

T = TypeVar("T")
Job = Callable[[httpx.AsyncClient], Awaitable[T]]

WARM_SECONDS = 25  # under the exchanges' idle timeouts, so their connections stay open
KALSHI_WARM_URL = live_orders.KALSHI_API + "/exchange/status"  # public: no account tokens
STOP_SECONDS = 30  # how long stop waits for queued orders to finish


class OrderSender:
    def __init__(self, warm_seconds: float | None = WARM_SECONDS) -> None:
        self.warm_seconds = warm_seconds
        self._lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._queue: asyncio.Queue | None = None
        self._ready = threading.Event()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        """Start the thread (if it isn't running) and wait until it takes jobs."""
        with self._lock:
            if self.running:
                return
            self._ready.clear()
            self._thread = threading.Thread(target=self._run, name="order-sender", daemon=True)
            self._thread.start()
        self._ready.wait()

    def submit(self, job: Job) -> concurrent.futures.Future:
        """Queue `job` (called with the sender's HTTP client, on its thread); safe from any thread."""
        self.start()
        future: concurrent.futures.Future = concurrent.futures.Future()
        self._loop.call_soon_threadsafe(self._queue.put_nowait, (job, future))
        return future

    async def run(self, job: Job) -> T:
        """Queue `job` and wait for its result, from any event loop."""
        return await asyncio.wrap_future(self.submit(job))

    def send_fill(self, fill: dict, instruments: dict, key: kalshi_ws.KalshiKey | None) -> concurrent.futures.Future:
        """Queue a live fill's legs; the future's result is a copy of the fill with what each
        platform answered on its legs (see apply_legs)."""
        sent = copy.deepcopy(fill)
        queued = time.perf_counter()

        def job(client: httpx.AsyncClient) -> Awaitable[dict]:
            latency.record("queue_wait", (time.perf_counter() - queued) * 1000, "live")
            return live_orders.send(sent, instruments, key, client)
        return self.submit(job)

    def stop(self, timeout: float = STOP_SECONDS) -> None:
        """Finish the queued jobs, then end the thread."""
        with self._lock:
            thread, loop = self._thread, self._loop
            if thread is None or not thread.is_alive():
                return
            loop.call_soon_threadsafe(self._queue.put_nowait, None)
        thread.join(timeout)
        if thread.is_alive():
            log.error("The order sender didn't finish its orders in %gs", timeout)

    def _run(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        try:
            loop.run_until_complete(self._serve())
        except Exception:
            log.exception("The order sender stopped")
        finally:
            loop.close()

    async def _serve(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        # Connections kept open a while between orders (httpx closes idle ones after 5 s by default)
        limits = httpx.Limits(max_connections=50, max_keepalive_connections=10, keepalive_expiry=WARM_SECONDS * 2.5)
        running: set[asyncio.Task] = set()
        async with rate_limits.client(timeout=live_orders.TIMEOUT, limits=limits) as client:
            warm = asyncio.create_task(self._keep_warm(client)) if self.warm_seconds else None
            self._ready.set()
            while (item := await self._queue.get()) is not None:
                task = asyncio.create_task(self._do(client, *item))
                running.add(task)
                task.add_done_callback(running.discard)
            if warm:
                warm.cancel()
            await asyncio.gather(*running, *([warm] if warm else []), return_exceptions=True)

    @staticmethod
    async def _do(client: httpx.AsyncClient, job: Job, future: concurrent.futures.Future) -> None:
        if not future.set_running_or_notify_cancel():
            return
        try:
            future.set_result(await job(client))
        except BaseException as error:
            future.set_exception(error)
            if not isinstance(error, Exception):
                raise

    async def _keep_warm(self, client: httpx.AsyncClient) -> None:
        """Touch each exchange now and then so an order finds its connection open. Kalshi's is a
        public status read (not the account's tokens); Polymarket US's takes one of its 25 a second
        every WARM_SECONDS, waiting behind any orders."""
        while True:
            for touch in (self._touch_kalshi, self._touch_polymarket):
                try:
                    await touch(client)
                except httpx.HTTPError as error:
                    log.debug("Keeping a connection warm failed (%s)", error.__class__.__name__)
            await asyncio.sleep(self.warm_seconds)

    @staticmethod
    async def _touch_kalshi(client: httpx.AsyncClient) -> None:
        await client.get(KALSHI_WARM_URL)

    @staticmethod
    async def _touch_polymarket(client: httpx.AsyncClient) -> None:
        await rate_limits.POLYMARKET.acquire(1, rate_limits.POLYMARKET_READ_RESERVE)
        await client.head(pm_us.API + "/")


def apply_legs(fill: dict, sent: dict) -> dict:
    """Copy what the platforms answered (the sent copy's legs) onto the fill; returns the fill."""
    for leg, answered in zip(fill["legs"], sent["legs"]):
        leg.update(answered)
    return fill


SENDER = OrderSender()  # the server's one order sender


def stop() -> None:
    SENDER.stop()
