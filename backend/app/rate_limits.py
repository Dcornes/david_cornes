"""The exchanges' API rate limits, kept by token buckets that any thread or event loop can share.

Kalshi (docs.kalshi.com/getting_started/rate_limits, Basic tier): requests signed with the account's
key are charged to the account in tokens, most requests 10. Writes (placing, amending and cancelling
orders) have 100 tokens a second, holding at most one second's worth; reads (most GETs: fills,
positions) 200 a second, holding three seconds' worth; GET /portfolio/balance has its own bucket,
once a second. Over the limit it answers HTTP 429, without Retry-After and without a penalty.
A higher tier's budgets can be set with KALSHI_WRITE_BUDGET and KALSHI_READ_BUDGET (tokens a second).

Polymarket US (docs.polymarket.us/api/rate-limits): 25 requests a second, shared by every endpoint
we use (orders, positions, balances), counted per IP address. Over it, HTTP 429: wait at least a
second, then retry with a growing pause.

Each bucket runs a little under the published budget (HEADROOM) so clock drift and requests in
flight don't tip it over. Orders take tokens first: an order queues behind earlier orders only,
while a read (reserve > 0) waits until it would leave that many tokens for orders.
"""

import asyncio
import functools
import logging
import os
import ssl
import threading
import time
from collections.abc import Callable

import httpx

log = logging.getLogger(__name__)

HEADROOM = 0.9  # run at 90% of the published budget


class TokenBucket:
    """`rate` tokens a second, holding at most `capacity`. Thread-safe: the lock is held only to
    count tokens, never while waiting."""

    def __init__(self, name: str, rate: float, capacity: float) -> None:
        self.name = name
        self.rate = rate
        self.capacity = capacity
        self.tokens = capacity
        self.updated = time.monotonic()
        self.lock = threading.Lock()

    def _refill(self, now: float) -> None:
        self.tokens = min(self.capacity, self.tokens + (now - self.updated) * self.rate)
        self.updated = now

    def reserve(self, cost: float) -> float:
        """Take `cost` tokens now, going into debt if need be; returns how long to wait before the
        request may go (0 if at once). Requests that reserve this way go in the order they came."""
        cost = min(cost, self.capacity)
        with self.lock:
            self._refill(time.monotonic())
            self.tokens -= cost
            return max(0.0, -self.tokens / self.rate)

    def try_take(self, cost: float, reserve: float = 0.0) -> float:
        """Take `cost` tokens if that leaves at least `reserve`; returns 0 if taken, else how long
        until it might be."""
        cost = min(cost, self.capacity)
        reserve = min(reserve, self.capacity - cost)
        with self.lock:
            self._refill(time.monotonic())
            if self.tokens - cost >= reserve:
                self.tokens -= cost
                return 0.0
            return (cost + reserve - self.tokens) / self.rate

    async def acquire(self, cost: float = 1.0, reserve: float = 0.0) -> float:
        """Wait for `cost` tokens; returns how long it waited (seconds). reserve 0 (orders): first
        come, first served. reserve > 0 (reads): only once that many would be left for orders."""
        started = time.monotonic()
        if reserve <= 0:
            wait = self.reserve(cost)
            if wait:
                await asyncio.sleep(wait)
        else:
            while wait := self.try_take(cost, reserve):
                await asyncio.sleep(max(wait, 0.005))
        return time.monotonic() - started

    def back_off(self, seconds: float) -> None:
        """The exchange said 429: empty the bucket and hold everyone back for `seconds`."""
        with self.lock:
            self._refill(time.monotonic())
            self.tokens = min(self.tokens, 0.0) - seconds * self.rate


def _budget(name: str, default: float) -> float:
    try:
        value = float(os.environ.get(name, default))
    except ValueError:
        value = default
    return value if value > 0 else default


KALSHI_COST = 10  # tokens for most Kalshi requests
_kalshi_write = _budget("KALSHI_WRITE_BUDGET", 100)
_kalshi_read = _budget("KALSHI_READ_BUDGET", 200)
KALSHI_WRITE = TokenBucket("Kalshi writes", _kalshi_write * HEADROOM, _kalshi_write)
KALSHI_READ = TokenBucket("Kalshi reads", _kalshi_read * HEADROOM, _kalshi_read * 3)
KALSHI_BALANCE = TokenBucket("Kalshi balance", 1 * HEADROOM, 1)
POLYMARKET = TokenBucket("Polymarket US", 25 * HEADROOM, 25 * HEADROOM)
POLYMARKET_READ_RESERVE = 5  # requests a second a read leaves for orders
# Kalshi's public market data (listing games' markets, prices, scores): no account, so its budget is
# per IP address. Its docs give no number for it: 15 a second still drew 429s while every game was
# listed after a restart, so this is set lower.
KALSHI_PUBLIC = TokenBucket("Kalshi public", 6, 10)
KALSHI_HOST = "api.elections.kalshi.com"


async def _kalshi_public_request(request: httpx.Request) -> None:
    if request.url.host == KALSHI_HOST and "KALSHI-ACCESS-KEY" not in request.headers:
        await KALSHI_PUBLIC.acquire(1, reserve=0)


async def _kalshi_public_response(response: httpx.Response) -> None:
    if response.status_code == 429 and response.request.url.host == KALSHI_HOST:
        KALSHI_PUBLIC.back_off(1.0)


@functools.cache
def ssl_context() -> ssl.SSLContext:
    """One TLS setup (trusted certificates loaded) for every HTTP client. Building one takes about
    300 ms on this machine, and httpx builds a new one for each client unless given this: the
    latency tab's stall watcher found every event loop stall of 0.25-1.2 s was a client being made."""
    return httpx.create_ssl_context()


def client(**options) -> httpx.AsyncClient:
    """httpx.AsyncClient with the shared TLS setup (ssl_context)."""
    return httpx.AsyncClient(verify=ssl_context(), **options)


def public_client(**options) -> httpx.AsyncClient:
    """An HTTP client whose unsigned requests to Kalshi keep within KALSHI_PUBLIC (and hold every
    such request back a second when Kalshi says 429)."""
    return client(event_hooks={"request": [_kalshi_public_request], "response": [_kalshi_public_response]},
                  **options)


async def limited(client: httpx.AsyncClient, bucket: TokenBucket, method: str, url: str,
                  sign: Callable[[], dict], *, cost: float = 1, reserve: float = 0,
                  retries: tuple[float, ...] = (), **request) -> httpx.Response:
    """A request kept within `bucket`'s rate limit, signed afresh each try (`sign` gives the
    headers). On HTTP 429 the bucket backs off for the next pause in `retries` and it's tried again;
    the last answer is returned whatever it is."""
    for pause in (*retries, None):
        await bucket.acquire(cost, reserve)
        response = await client.request(method, url, headers=sign(), **request)
        if response.status_code != 429 or pause is None:
            return response
        bucket.back_off(pause)
        log.warning("%s said 429 (too many requests); trying again in %gs", bucket.name, pause)
    raise AssertionError("unreachable")
