"""The Polymarket US account's available balance, pushed over its private websocket.

Polymarket US (polymarket.us, the US exchange: separate from global Polymarket, whose prices the
prediction markets page shows) sends the account's balances over wss://api.polymarket.us/v1/ws/private:
a snapshot when subscribed (SUBSCRIPTION_TYPE_ACCOUNT_BALANCE), then an update on every change (an
order filling, a market resolving, a deposit...). "Available" is its buyingPower: cash not tied up
in positions or open orders. Its docs don't say what's inside an update's afterBalance, so when an
update doesn't carry buyingPower the balance is read again over REST (GET /v1/account/balances).

Needs an API key from polymarket.us/developer in the server's environment: POLYMARKET_PUBLIC_KEY
(its key id) and POLYMARKET_PRIVATE_KEY (its secret key as given, base64), like Kalshi's. Requests are signed with Ed25519: the
timestamp (ms), method and path (with /v1), e.g. "1765100000000GET/v1/ws/private". Without a key,
nothing runs. Local server only.
"""

import asyncio
import json
import logging
import os
import time
from collections.abc import Callable

import httpx
import websockets
from prediction_markets import tls
from prediction_markets.polymarket_us import PolymarketUSKey

from app import rate_limits

log = logging.getLogger(__name__)

API = "https://api.polymarket.us"
PRIVATE_WS = "wss://api.polymarket.us/v1/ws/private"
PRIVATE_PATH = "/v1/ws/private"
BALANCES_PATH = "/v1/account/balances"
SUBSCRIBE = {"subscribe": {"requestId": "balance", "subscriptionType": "SUBSCRIPTION_TYPE_ACCOUNT_BALANCE"}}
# The account's orders, every market (marketSlugs left out): each execution (a fill, a cancel...) as
# it happens, for resting orders (trading/resting.py)
SUBSCRIBE_ORDERS = {"subscribe": {"requestId": "orders", "subscriptionType": "SUBSCRIPTION_TYPE_ORDER"}}
RECONNECT_SECONDS = (1, 10)  # waits before connecting again: the first, and the most (resting orders wait on it)
PING_SECONDS = 10  # the private websocket is pinged this often, and dropped (then connected again) if no answer this long
TIMEOUT = 10


_ENV = ("POLYMARKET_PUBLIC_KEY", "POLYMARKET_US_KEY_ID", "POLYMARKET_PRIVATE_KEY", "POLYMARKET_US_SECRET_KEY")
_cache: list = []  # [(what it was read from, the key)]: parsing it takes milliseconds


def key() -> PolymarketUSKey | None:
    """The API key from the environment, or None if it's missing or can't be read. Read once, and
    again only if its environment variables change."""
    source = (tuple(os.environ.get(name, "") for name in _ENV), PolymarketUSKey.__dict__.get("from_env"))
    if _cache and _cache[0][0] == source:
        return _cache[0][1]
    try:
        found = PolymarketUSKey.from_env()
        if found is not None:
            from trading import presign
            found = presign.wrap(found, presign.POLYMARKET_PATHS)  # order placements signed ahead
    except ValueError:
        log.exception("Polymarket US's secret key couldn't be read")
        found = None
    _cache[:] = [(source, found)]
    return found


def number(value) -> float | None:
    if isinstance(value, dict):  # an Amount: {"value": "1.00", "currency": "USD"}
        value = value.get("value")
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def balance(entries: list[dict]) -> dict | None:
    """The USD balance from a list of balances: {"available" (buying power), "current" (cash)}."""
    if not entries:  # an account with no balances yet (nothing deposited): $0
        return {"available": 0.0, "current": 0.0}
    usd = next((b for b in entries if (b.get("currency") or "USD") == "USD"), None)
    if usd is None or number(usd.get("buyingPower")) is None:
        return None
    return {"available": number(usd.get("buyingPower")), "current": number(usd.get("currentBalance"))}


async def read_balance(key: PolymarketUSKey, client: httpx.AsyncClient | None = None) -> dict | None:
    """The balance over REST, or None if it couldn't be had."""
    own = client is None
    client = client or rate_limits.client(timeout=TIMEOUT)
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", API + BALANCES_PATH,
                                             lambda: key.signed("GET", BALANCES_PATH),
                                             reserve=rate_limits.POLYMARKET_READ_RESERVE)
        response.raise_for_status()
        return balance(response.json().get("balances", []))
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Couldn't get Polymarket US's balance (%s)", error.__class__.__name__)
        return None
    finally:
        if own:
            await client.aclose()


def execution(update: dict) -> dict | None:
    """An order update's execution as {order_id, market, type, state, shares, price (YES), trade_id}."""
    found = update.get("execution") if isinstance(update, dict) else None
    if not isinstance(found, dict):
        return None
    order = found.get("order") or {}
    price = found.get("lastPx")
    return {"order_id": order.get("id") or found.get("orderId"), "market": order.get("marketSlug"),
            "type": found.get("type"), "state": order.get("state"), "shares": number(found.get("lastShares")) or 0.0,
            "price": number(price.get("value") if isinstance(price, dict) else price), "trade_id": found.get("tradeId"),
            "id": found.get("id")}


async def handle(message: dict, key: PolymarketUSKey, on_balance: Callable[[dict], None],
                 on_order: Callable[[dict], None] | None = None) -> None:
    """One message from the private websocket."""
    if "error" in message:
        raise RuntimeError(f"Polymarket US refused the subscription: {message['error']}")
    if on_order and "orderSubscriptionUpdate" in message:
        found = execution(message["orderSubscriptionUpdate"])
        if found and found["order_id"]:
            on_order(found)
        return
    if "accountBalancesSnapshot" in message:
        found = balance(message["accountBalancesSnapshot"].get("balances", []))
        if found:
            on_balance(found)
    elif "accountBalancesUpdate" in message:
        after = message["accountBalancesUpdate"].get("balanceChange", {}).get("afterBalance") or {}
        found = balance([after]) if isinstance(after, dict) else None
        found = found or await read_balance(key)  # the update doesn't say: ask
        if found:
            on_balance(found)
    # heartbeats and anything else: nothing to do (the connection's pings keep it open)


async def stream_balance(key: PolymarketUSKey, on_balance: Callable[[dict], None],
                         on_order: Callable[[dict], None] | None = None,
                         on_connected: Callable[[], None] | None = None) -> None:
    """Follow the balance (and, with on_order, the account's orders) until the connection drops."""
    async with websockets.connect(PRIVATE_WS, additional_headers=key.signed("GET", PRIVATE_PATH), ssl=tls.context(),
                                  ping_interval=PING_SECONDS, ping_timeout=PING_SECONDS, compression=None) as ws:
        await ws.send(json.dumps(SUBSCRIBE))
        if on_order:
            await ws.send(json.dumps(SUBSCRIBE_ORDERS))
        if on_connected:
            on_connected()
        async for text in ws:
            await handle(json.loads(text), key, on_balance, on_order)


async def follow_balance(on_balance: Callable[[dict], None], on_error: Callable[[str], None],
                         signer: PolymarketUSKey | None = None, on_order: Callable[[dict], None] | None = None,
                         on_connected: Callable[[], None] | None = None) -> None:
    """Keep following the balance, reconnecting with growing waits. Until cancelled; returns at
    once without a key."""
    signer = signer or key()
    if signer is None:
        return
    wait = RECONNECT_SECONDS[0]
    while True:
        started = time.monotonic()
        try:
            await stream_balance(signer, on_balance, on_order, on_connected)
            message = "connection closed"
        except Exception as error:  # whatever it was, reconnect
            message = f"{error.__class__.__name__}: {error}"[:200]
        log.warning("Polymarket US balance websocket ended (%s); reconnecting in %ds", message, wait)
        on_error(message)
        if time.monotonic() - started > 60:
            wait = RECONNECT_SECONDS[0]
        await asyncio.sleep(wait)
        wait = min(wait * 2, RECONNECT_SECONDS[1])
