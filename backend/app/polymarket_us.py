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
RECONNECT_SECONDS = (1, 60)
TIMEOUT = 10


def key() -> PolymarketUSKey | None:
    """The API key from the environment, or None if it's missing or can't be read."""
    try:
        return PolymarketUSKey.from_env()
    except ValueError:
        log.exception("Polymarket US's secret key couldn't be read")
        return None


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


async def handle(message: dict, key: PolymarketUSKey, on_balance: Callable[[dict], None]) -> None:
    """One message from the private websocket."""
    if "error" in message:
        raise RuntimeError(f"Polymarket US refused the subscription: {message['error']}")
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


async def stream_balance(key: PolymarketUSKey, on_balance: Callable[[dict], None]) -> None:
    """Follow the balance until the connection drops."""
    async with websockets.connect(PRIVATE_WS, additional_headers=key.signed("GET", PRIVATE_PATH), ssl=tls.context()) as ws:
        await ws.send(json.dumps(SUBSCRIBE))
        async for text in ws:
            await handle(json.loads(text), key, on_balance)


async def follow_balance(on_balance: Callable[[dict], None], on_error: Callable[[str], None],
                         signer: PolymarketUSKey | None = None) -> None:
    """Keep following the balance, reconnecting with growing waits. Until cancelled; returns at
    once without a key."""
    signer = signer or key()
    if signer is None:
        return
    wait = RECONNECT_SECONDS[0]
    while True:
        started = time.monotonic()
        try:
            await stream_balance(signer, on_balance)
            message = "connection closed"
        except Exception as error:  # whatever it was, reconnect
            message = f"{error.__class__.__name__}: {error}"[:200]
        log.warning("Polymarket US balance websocket ended (%s); reconnecting in %ds", message, wait)
        on_error(message)
        if time.monotonic() - started > 60:
            wait = RECONNECT_SECONDS[0]
        await asyncio.sleep(wait)
        wait = min(wait * 2, RECONNECT_SECONDS[1])
