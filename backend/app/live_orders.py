"""Live orders: when a live order on the trading screen fills, send both legs to the platforms.

A live order is a spread order placed while live trading is on. It's matched against the order
books like a paper order (app/paper_trading.py); each fill then sends its two legs at once, one to
each platform, so the real trades follow the spread the screen saw. Each leg is an
immediate-or-cancel limit order at the fill's price with a cushion (the trading screen's settings
tab, or else LIVE_CUSHION_CENTS, or 2; at most 10): a buy up to that much dearer, a sell up to that much cheaper. It fills now
within that, or the rest is cancelled; it never rests on the book. What each platform answered (its
order id, fill ids, how many filled, the average price and fee, or the error) goes on the fill's
leg and into the database (app/order_store.py), with how long it took (latency_ms: from the fill
being seen to the platform answering its order).

Off unless all of these hold, checked when it's turned on and again before each send:
- a local server, or the live site's trading screen behind signing in (TRADING_PAGE=live, see
  app/auth.py and paper_trading.enabled);
- LIVE_TRADING=1 in the server's environment;
- a Kalshi API key (KALSHI_API_KEY_ID and KALSHI_PRIVATE_KEY; orders need its write scope);
- a Polymarket US API key (POLYMARKET_PUBLIC_KEY and POLYMARKET_PRIVATE_KEY).
And each live order must fit both accounts' available balances ($1 a contract; see the order route).
Then the trading screen's Live switch turns it on for new orders. It's off whenever the server
starts. Nothing here retries or unwinds a leg that didn't fill; the leg's status says what happened.

Polymarket US: POST /v1/orders, a limit order with TIME_IN_FORCE_IMMEDIATE_OR_CANCEL and
synchronousExecution (so the reply has its executions). Its prices are always the market's YES
(its first team): for the other team, buying is selling YES at 1 minus the price, and the reverse.
Selling YES that isn't held opens a short (posting $1 a contract). The fill is read from the reply's
executions (filled contracts, average price, commission); its docs don't show their exact shape, so
anything missing leaves the leg "unknown" (check Polymarket US). Position: GET /v1/portfolio/positions.

Kalshi: POST /portfolio/events/orders (its V2 create order; the older /portfolio/orders writes are
gone). The price is the YES price, side "bid" buys YES and "ask" sells it. Its fill ids come from
GET /portfolio/fills?order_id=, asked a moment later (reads lag behind writes), and the account's
position in the market after it from GET /portfolio/positions?ticker=, so the leg shows whether it
was fully executed. A leg's own paper position is replaced by the platform's (none if it couldn't be
had, or nothing was sent).

Every request here keeps within the exchange's rate limits (app/rate_limits.py): it waits for its
bucket's tokens, and if the exchange still says 429 (too many requests), the bucket backs off and
the request is tried again: an order a couple of times soon after (a 429 means it wasn't placed, and
a Kalshi retry reuses its client_order_id), a read after a second or two. Live fills are sent from
a thread of their own (app/order_sender.py), not the server's busy main event loop.
"""

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

import httpx
from prediction_markets import kalshi_ws
from prediction_markets import polymarket_us as pm_us

from app import latency, paper_trading, polymarket_us, rate_limits
from app.rate_limits import KALSHI_COST

log = logging.getLogger(__name__)

KALSHI_API = "https://api.elections.kalshi.com/trade-api/v2"
KALSHI_ORDERS = "/portfolio/events/orders"
KALSHI_FILLS = "/portfolio/fills"
KALSHI_POSITIONS = "/portfolio/positions"
KALSHI_BALANCE = "/portfolio/balance"
SIGNED_PREFIX = "/trade-api/v2"
DEFAULT_CUSHION_CENTS = 2
MAX_CUSHION_CENTS = 10
FILLS_DELAY = 1.0  # seconds before asking for an order's fills
TIMEOUT = 10
# Pauses before trying again after HTTP 429: orders soon (Polymarket US asks for at least a second)
KALSHI_ORDER_RETRIES = (0.25, 0.5)
POLYMARKET_ORDER_RETRIES = (1.0,)
READ_RETRIES = (1.0, 2.0)



CUSHION_SETTING: float | None = None  # cents, from the trading screen's settings tab (auto_trader.Options)


def default_cushion_cents() -> float:
    """LIVE_CUSHION_CENTS, or 2: the cushion when the settings tab doesn't set one."""
    try:
        cents = float(os.environ.get("LIVE_CUSHION_CENTS", DEFAULT_CUSHION_CENTS))
    except ValueError:
        cents = DEFAULT_CUSHION_CENTS
    return max(0.0, min(cents, MAX_CUSHION_CENTS))


def cushion() -> float:
    """How much worse than the fill's price a leg may fill, in dollars: the settings tab's, or else
    default_cushion_cents."""
    cents = default_cushion_cents() if CUSHION_SETTING is None else CUSHION_SETTING
    return max(0.0, min(cents, MAX_CUSHION_CENTS)) / 100


def limit_price(action: str, price: float, cushion: float) -> float:
    """A leg's limit: the price plus the cushion for a buy, less it for a sell, in 1¢ to 99¢."""
    limit = price + cushion if action == "buy" else price - cushion
    return round(min(0.99, max(0.01, limit)), 2)


def polymarket_ready() -> bool:
    """Whether Polymarket US orders can be sent: with its API key."""
    return polymarket_us.key() is not None


def blockers(key: kalshi_ws.KalshiKey | None) -> list[str]:
    """Why live trading can't be on (empty if it can)."""
    reasons = []
    if not paper_trading.enabled():
        reasons.append("Live trading only runs on a local server, or on the live site with TRADING_PAGE=live and signing in set up.")
    if os.environ.get("LIVE_TRADING") != "1":
        reasons.append("LIVE_TRADING=1 isn't set on the server.")
    if key is None:
        reasons.append("There's no Kalshi API key.")
    if not polymarket_ready():
        reasons.append("There's no Polymarket US API key, and a Kalshi leg alone would be unhedged.")
    return reasons


def status(on: bool, key: kalshi_ws.KalshiKey | None) -> dict:
    reasons = blockers(key)
    return {"on": on and not reasons, "available": not reasons, "reasons": reasons}


def number(value) -> float | None:
    return paper_trading.number(value)


def failed(message: str, **extra) -> dict:
    return {"status": "failed", "quantity": 0.0, "position": None, "message": message[:500], **extra}


async def kalshi_position(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, ticker: str) -> float | None:
    """The account's position in a market (YES above zero, NO below), or None if it couldn't be had."""
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_POSITIONS,
                                 lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_POSITIONS), cost=KALSHI_COST,
                                 retries=READ_RETRIES, params={"ticker": ticker})
        response.raise_for_status()
        positions = response.json().get("market_positions", [])
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Couldn't get Kalshi's position in %s (%s)", ticker, error.__class__.__name__)
        return None
    for position in positions:
        if position.get("ticker") == ticker:
            return number(position.get("position_fp", position.get("position")))
    return 0.0


async def kalshi_positions(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey) -> dict[str, float]:
    """Every market the account holds a position in: ticker -> YES contracts (NO below zero).
    Raises httpx.HTTPError or ValueError if Kalshi can't be asked."""
    held: dict[str, float] = {}
    cursor = None
    for _ in range(20):  # 20 pages of 1000 at most
        params = {"count_filter": "position", "limit": 1000} | ({"cursor": cursor} if cursor else {})
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_POSITIONS,
                                             lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_POSITIONS), cost=KALSHI_COST,
                                             retries=READ_RETRIES, params=params)
        response.raise_for_status()
        body = response.json()
        for position in body.get("market_positions") or []:
            count = number(position.get("position_fp", position.get("position")))
            if position.get("ticker") and count:
                held[position["ticker"]] = count
        cursor = body.get("cursor")
        if not cursor:
            break
    return held


async def kalshi_fill_ids(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, order_id: str,
                          delay: float = FILLS_DELAY) -> list[str] | None:
    """An order's fill (trade) ids, or None if they couldn't be had."""
    await asyncio.sleep(delay)
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_FILLS,
                                 lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_FILLS), cost=KALSHI_COST,
                                 retries=READ_RETRIES, params={"order_id": order_id})
        response.raise_for_status()
        ids = [f.get("trade_id") or f.get("fill_id") for f in response.json().get("fills", [])]
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Couldn't get Kalshi's fills for order %s (%s)", order_id, error.__class__.__name__)
        return None
    return [i for i in ids if i] or None


async def send_kalshi(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, ticker: str | None, leg: dict,
                      quantity: float, client_order_id: str, cushion: float, fills_delay: float = FILLS_DELAY,
                      timing: dict | None = None) -> dict:
    """Send a leg to Kalshi; returns what to add to the leg. `timing` gets the order's round trip
    ("ms") once Kalshi answers (or the connection fails)."""
    timing = {} if timing is None else timing
    if not ticker:
        return failed("No Kalshi market for this contract.")
    limit = limit_price(leg["action"], leg["price"], cushion)
    body = {
        "ticker": ticker,
        "client_order_id": client_order_id,
        "side": "bid" if leg["action"] == "buy" else "ask",
        "count": f"{quantity:.2f}",
        "price": f"{limit:.4f}",
        "time_in_force": "immediate_or_cancel",
        "self_trade_prevention_type": "taker_at_cross",
    }
    started = time.monotonic()
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_WRITE, "POST", KALSHI_API + KALSHI_ORDERS,
                                 lambda: latency.timed("sign:Kalshi", key.signed, "POST", SIGNED_PREFIX + KALSHI_ORDERS, mode="live"),
                                 cost=KALSHI_COST, retries=KALSHI_ORDER_RETRIES, json=body)
    except httpx.HTTPError as error:
        timing["ms"] = (time.monotonic() - started) * 1000
        latency.record("round_trip:Kalshi", timing["ms"], "live")
        # It may have reached Kalshi before the connection failed.
        return failed(f"No answer from Kalshi ({error.__class__.__name__}); it may have been placed: check Kalshi.",
                      limit_price=limit, status="unknown")
    timing["ms"] = (time.monotonic() - started) * 1000
    latency.record("round_trip:Kalshi", timing["ms"], "live")
    if response.is_error:
        return failed(f"Kalshi refused it: HTTP {response.status_code} {response.text}", limit_price=limit)
    try:
        reply = response.json()
    except ValueError:
        return failed("Kalshi's answer wasn't JSON; check Kalshi.", limit_price=limit, status="unknown")
    filled = number(reply.get("fill_count")) or 0.0
    result = {"limit_price": limit, "quantity": filled, "exchange_order_id": reply.get("order_id"),
              "status": "filled" if filled >= quantity - 1e-9 else "partial" if filled > 0 else "unfilled",
              "message": None}
    if filled > 0:
        average = number(reply.get("average_fill_price"))
        if average is not None:
            result["price"] = average
        fee = number(reply.get("average_fee_paid"))
        if fee is not None:
            result["fee"] = round(fee * filled, 6)
        if result["exchange_order_id"]:
            result["exchange_trade_ids"] = await kalshi_fill_ids(client, key, result["exchange_order_id"], fills_delay)
    result["position"] = await kalshi_position(client, key, ticker)
    return result


async def kalshi_balance(key: kalshi_ws.KalshiKey, client: httpx.AsyncClient | None = None) -> dict:
    """The Kalshi account's available balance (GET /portfolio/balance; Kalshi's websocket has no
    balance channel): {"available", "portfolio_value" (dollars), "at" (when Kalshi last changed it,
    ms), "error"}."""
    own = client is None
    client = client or rate_limits.client(timeout=TIMEOUT)
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_BALANCE, "GET", KALSHI_API + KALSHI_BALANCE,
                                 lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_BALANCE))
        response.raise_for_status()
        reply = response.json()
    except (httpx.HTTPError, ValueError) as error:
        detail = f"HTTP {error.response.status_code}" if isinstance(error, httpx.HTTPStatusError) else error.__class__.__name__
        log.warning("Couldn't get Kalshi's balance (%s)", detail)
        return {"available": None, "portfolio_value": None, "at": None, "error": f"Couldn't get it ({detail})"}
    finally:
        if own:
            await client.aclose()
    available = number(reply.get("balance_dollars"))
    if available is None and reply.get("balance") is not None:
        available = number(reply["balance"]) / 100  # cents
    value = number(reply.get("portfolio_value_dollars"))
    updated = number(reply.get("updated_ts"))
    return {"available": available, "portfolio_value": value,
            "at": int(updated * 1000) if updated and updated < 1e11 else updated, "error": None}


PM_ORDERS = "/v1/orders"
PM_POSITIONS = "/v1/portfolio/positions"


def first_number(record: dict, *names: str) -> float | None:
    for name in names:
        value = pm_us_number(record.get(name))
        if value is not None:
            return value
    return None


def pm_us_number(value) -> float | None:
    if isinstance(value, dict):
        value = value.get("value")
    return number(value)


async def polymarket_position(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, market: str, is_yes: bool) -> float | None:
    """The account's position in a market, as the shown team's contracts (YES above zero), or None."""
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", pm_us.API + PM_POSITIONS,
                                 lambda: signer.signed("GET", PM_POSITIONS),
                                 reserve=rate_limits.POLYMARKET_READ_RESERVE, retries=READ_RETRIES)
        response.raise_for_status()
        positions = response.json().get("positions") or {}
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Couldn't get Polymarket US's positions (%s)", error.__class__.__name__)
        return None
    entry = positions.get(market) if isinstance(positions, dict) else next(
        (p for p in positions if p.get("marketSlug") == market), None)
    if entry is None:
        return 0.0
    held = first_number(entry, "netPosition", "position", "quantity", "qty")
    return None if held is None else (held if is_yes else -held)


async def polymarket_positions(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey) -> dict[str, float]:
    """Every market the account holds a position in: market slug -> the market's YES contracts
    (its NO below zero). Raises httpx.HTTPError or ValueError if Polymarket US can't be asked."""
    response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", pm_us.API + PM_POSITIONS,
                                         lambda: signer.signed("GET", PM_POSITIONS),
                                         reserve=rate_limits.POLYMARKET_READ_RESERVE, retries=READ_RETRIES)
    response.raise_for_status()
    positions = response.json().get("positions") or {}
    entries = positions.items() if isinstance(positions, dict) else ((p.get("marketSlug"), p) for p in positions)
    held: dict[str, float] = {}
    for market, entry in entries:
        count = first_number(entry or {}, "netPosition", "position", "quantity", "qty")
        if market and count:
            held[market] = count
    return held


def executions_summary(reply: dict) -> tuple[float, float | None, float | None]:
    """(contracts filled, average YES price, commission) from a synchronous order reply."""
    filled, cost, fees, known = 0.0, 0.0, 0.0, True
    for execution in reply.get("executions") or []:
        order = execution.get("order") or {}
        quantity = first_number(execution, "lastShares", "quantity", "qty") or 0.0
        price = first_number(execution, "lastPx", "price", "px")
        if price is None:
            price = first_number(order, "avgPx")
        filled += quantity
        cost += quantity * (price or 0.0)
        known = known and price is not None
        fee = first_number(execution, "commissionNotionalCollected")
        fees += fee or 0.0
    return filled, (round(cost / filled, 4) if filled and known else None), (round(fees, 6) if filled else None)


async def send_polymarket(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, market: str | None, is_yes: bool,
                          leg: dict, quantity: float, cushion: float, timing: dict | None = None) -> dict:
    """Send a leg to Polymarket US; returns what to add to the leg (prices in the shown team's terms).
    `timing` gets the order's round trip ("ms"), as for Kalshi."""
    timing = {} if timing is None else timing
    if not market:
        return failed("No Polymarket US market for this contract.")
    buy_yes = (leg["action"] == "buy") == is_yes  # the other team: buying it sells YES
    yes = leg["price"] if is_yes else round(1 - leg["price"], 4)
    limit_yes = limit_price("buy" if buy_yes else "sell", yes, cushion)
    limit = limit_yes if is_yes else round(1 - limit_yes, 4)
    body = {
        "marketSlug": market,
        "type": "ORDER_TYPE_LIMIT",
        "price": {"value": f"{limit_yes:.4f}", "currency": "USD"},
        "quantity": quantity,
        "tif": "TIME_IN_FORCE_IMMEDIATE_OR_CANCEL",
        "intent": "ORDER_INTENT_BUY_LONG" if buy_yes else "ORDER_INTENT_SELL_LONG",
        "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
        "synchronousExecution": True,
        "maxBlockTime": 5,
    }
    started = time.monotonic()
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "POST", pm_us.API + PM_ORDERS,
                                 lambda: latency.timed("sign:Polymarket", signer.signed, "POST", PM_ORDERS, mode="live"),
                                 retries=POLYMARKET_ORDER_RETRIES, json=body)
    except httpx.HTTPError as error:
        timing["ms"] = (time.monotonic() - started) * 1000
        latency.record("round_trip:Polymarket", timing["ms"], "live")
        return failed(f"No answer from Polymarket US ({error.__class__.__name__}); it may have been placed: check it.",
                      limit_price=limit, status="unknown")
    timing["ms"] = (time.monotonic() - started) * 1000
    latency.record("round_trip:Polymarket", timing["ms"], "live")
    if response.is_error:
        return failed(f"Polymarket US refused it: HTTP {response.status_code} {response.text}", limit_price=limit)
    try:
        reply = response.json()
    except ValueError:
        return failed("Polymarket US's answer wasn't JSON; check it.", limit_price=limit, status="unknown")
    result = {"limit_price": limit, "exchange_order_id": reply.get("id"), "message": None}
    if "executions" not in reply:
        result |= {"status": "unknown", "quantity": 0.0,
                   "message": "Polymarket US's answer had no executions; check the order there."}
    else:
        filled, average, fee = executions_summary(reply)
        result |= {"quantity": filled,
                   "status": "filled" if filled >= quantity - 1e-9 else "partial" if filled > 0 else "unfilled"}
        if average is not None:
            result["price"] = average if is_yes else round(1 - average, 4)
        if fee is not None:
            result["fee"] = fee
    result["position"] = await polymarket_position(client, signer, market, is_yes)
    return result


async def send(fill: dict, instruments: dict[str, dict[str, str | None]], key: kalshi_ws.KalshiKey | None,
               client: httpx.AsyncClient | None = None, fills_delay: float = FILLS_DELAY) -> dict:
    """Send a live fill's two legs at once. Each leg gets what its platform answered (in place);
    returns the fill. If live trading isn't allowed any more, nothing is sent."""
    reasons = blockers(key)
    if reasons:
        for leg in fill["legs"]:
            leg.update(status="not_sent", quantity=0.0, position=None, message=" ".join(reasons))
        return fill
    markets = instruments.get(fill["symbol"], {})
    try:  # how long after the fill was seen the legs went out
        waited = max(0.0, (datetime.now(timezone.utc) - datetime.fromisoformat(fill["at"])).total_seconds() * 1000)
    except (KeyError, TypeError, ValueError):
        waited = 0.0
    timings = [{} for _ in fill["legs"]]
    own = client is None
    client = client or rate_limits.client(timeout=TIMEOUT)
    try:
        jobs = []
        for leg, timing in zip(fill["legs"], timings):
            if leg["platform"] == "Kalshi":
                jobs.append(send_kalshi(client, key, markets.get("Kalshi"), leg, fill["quantity"], fill["trade_id"],
                                        cushion(), fills_delay, timing=timing))
            else:
                jobs.append(send_polymarket(client, polymarket_us.key(), markets.get("Polymarket"),
                                            markets.get("polymarket_is_yes", True), leg, fill["quantity"], cushion(),
                                            timing=timing))
        results = await asyncio.gather(*jobs, return_exceptions=True)
    finally:
        if own:
            await client.aclose()
    for leg, result, timing in zip(fill["legs"], results, timings):
        if "ms" in timing:
            leg["latency_ms"] = round(waited + timing["ms"])
        if isinstance(result, BaseException):
            log.error("Sending the %s leg of trade %s failed", leg["platform"], fill["trade_id"], exc_info=result)
            result = failed(f"{result.__class__.__name__}: {result}", status="unknown")
        leg.update(result)
        log.info("Live %s leg of trade %s: %s", leg["platform"], fill["trade_id"], leg["status"])
    return fill
