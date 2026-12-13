"""Live orders: when a live order on the trading screen fills, send both legs to the platforms.

A live order is a spread order placed while live trading is on. It's matched against the order
books like a paper order (trading/paper_trading.py); each fill then sends its two legs at once, one to
each platform, so the real trades follow the spread the screen saw. Each leg is an
immediate-or-cancel limit order at the fill's price with a cushion (the trading screen's settings
tab, or else LIVE_CUSHION_CENTS, or 2; at most 10): a buy up to that much dearer, a sell up to that much cheaper. It fills now
within that, or the rest is cancelled; it never rests on the book. What each platform answered (its
order id, fill ids, how many filled, the average price and fee, or the error) goes on the fill's
leg and into the database (trading/order_store.py), with how long it took (latency_ms: from the fill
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
a thread of their own (trading/order_sender.py), not the server's busy main event loop.
"""

import asyncio
import json
import logging
import os
import time
import uuid
from datetime import datetime, timezone

import httpx
from prediction_markets import kalshi_ws
from prediction_markets import polymarket_us as pm_us

from app import rate_limits
from trading import latency, paper_trading, polymarket_us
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
# The settings tab's market hedge (auto_trader.Options.market_hedge): when one leg fills and the other
# doesn't, cancel the other if it may still be working, then send it again at market for the difference.
MARKET_HEDGE = False
# Its worst price: cents past the price seen for the leg it hedges (None: no cap, 99¢ to buy or 1¢ to sell).
MARKET_HEDGE_CENTS: float | None = None
MARKET_PRICES = {"buy": 0.99, "sell": 0.01}  # Kalshi takes no market orders: an IOC at the far end of the book is one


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
                      timing: dict | None = None, tif: str = "immediate_or_cancel") -> dict:
    """Send a leg to Kalshi; returns what to add to the leg. `timing` gets the order's round trip
    ("ms") once Kalshi answers (or the connection fails). `tif`: immediate_or_cancel, or
    good_till_canceled for an order left resting (a hedge sent from the Trades tab)."""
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
        "time_in_force": tif,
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
    ms), "shards" (exchange index -> available dollars, from balance_breakdown; None if Kalshi
    didn't send it), "error"}. Kalshi keeps cash per exchange shard and an API order spends only
    its market's shard, so "available" (every shard added up) can pass while the shard can't pay."""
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
        return {"available": None, "portfolio_value": None, "at": None, "shards": None, "error": f"Couldn't get it ({detail})"}
    finally:
        if own:
            await client.aclose()
    available = number(reply.get("balance_dollars"))
    if available is None and reply.get("balance") is not None:
        available = number(reply["balance"]) / 100  # cents
    value = number(reply.get("portfolio_value_dollars"))
    updated = number(reply.get("updated_ts"))
    shards = None
    if isinstance(reply.get("balance_breakdown"), list):
        shards = {}
        for part in reply["balance_breakdown"]:
            index, dollars = (part or {}).get("exchange_index"), number((part or {}).get("balance"))
            if isinstance(index, int) and dollars is not None:
                shards[index] = shards.get(index, 0.0) + dollars
    return {"available": available, "portfolio_value": value,
            "at": int(updated * 1000) if updated and updated < 1e11 else updated, "shards": shards, "error": None}


KALSHI_MARKETS = "/markets"


async def kalshi_shard(client: httpx.AsyncClient, ticker: str) -> int | None:
    """The exchange shard (exchange_index) a Kalshi market lives on, from GET /markets (public; a
    market never moves shard), or None if it couldn't be had."""
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_MARKETS,
                                             dict, cost=KALSHI_COST, retries=READ_RETRIES, params={"tickers": ticker})
        response.raise_for_status()
        markets = response.json().get("markets") or []
    except (httpx.HTTPError, ValueError) as error:
        log.warning("Couldn't get Kalshi's shard for %s (%s)", ticker, error.__class__.__name__)
        return None
    for market in markets:
        if market.get("ticker") == ticker and isinstance(market.get("exchange_index"), int):
            return market["exchange_index"]
    return None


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


PM_FINAL_STATES = {"ORDER_STATE_FILLED", "ORDER_STATE_CANCELED", "ORDER_STATE_REJECTED", "ORDER_STATE_EXPIRED"}


def polymarket_outcome(reply: dict) -> tuple[str | None, str | None]:
    """(the order's last state, why it didn't fill in plain words or None) from a synchronous
    order reply's executions: a rejection's reason, an exchange cancel's, its text."""
    executions = reply.get("executions") or []
    if not executions:
        return None, None
    last = executions[-1]
    state = (last.get("order") or {}).get("state")
    if last.get("type") in ("EXECUTION_TYPE_EXPIRED", "EXECUTION_TYPE_CANCELED", "EXECUTION_TYPE_REJECTED", "EXECUTION_TYPE_FILL"):
        state = {"EXECUTION_TYPE_EXPIRED": "ORDER_STATE_EXPIRED", "EXECUTION_TYPE_CANCELED": "ORDER_STATE_CANCELED",
                 "EXECUTION_TYPE_REJECTED": "ORDER_STATE_REJECTED", "EXECUTION_TYPE_FILL": "ORDER_STATE_FILLED"}[last["type"]]
    kind = last.get("type")
    reasons = []
    for execution in executions:
        # every execution carries both reason fields, at their blank defaults (EXCHANGE_OPTION, UNDEFINED)
        # unless they apply: a reject reason only on a rejection, a cancel reason only on a cancel
        for key, applies in (("orderRejectReason", "EXECUTION_TYPE_REJECTED"), ("unsolicitedCancelReason", "EXECUTION_TYPE_CANCELED")):
            value = execution.get(key) or ""
            if execution.get("type") == applies and value and not value.endswith(("_UNDEFINED", "_EXCHANGE_OPTION")):
                reasons.append(value.replace("ORD_REJECT_REASON_", "").replace("UNSOLICITED_CXL_REASON_", "")
                               .replace("_", " ").lower())
        text = str(execution.get("text") or "").strip()
        if text and text.lower() not in ("undefined", "null", "none"):
            reasons.append(text)
    final = next((e for e in reversed(executions) if e.get("type") not in (None, "EXECUTION_TYPE_NEW")), last)
    kind = final.get("type") or kind
    if kind in ("EXECUTION_TYPE_EXPIRED", "EXECUTION_TYPE_CANCELED") and not reasons:
        # an immediate-or-cancel order's unfilled rest, ended by the exchange: nothing at its limit on arrival
        return state, "expired: nothing left at the limit when it arrived (immediate-or-cancel)"
    described = (state or kind or "?").replace("ORDER_STATE_", "").replace("EXECUTION_TYPE_", "").replace("_", " ").lower()
    if kind and state == "ORDER_STATE_NEW" and kind != "EXECUTION_TYPE_NEW":
        described = kind.replace("EXECUTION_TYPE_", "").replace("_", " ").lower()  # the order as of an earlier event
    why = described + (f": {'; '.join(dict.fromkeys(reasons))}" if reasons else "")
    return state, why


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
        state, why = polymarket_outcome(reply)
        result |= {"quantity": filled,
                   "status": "filled" if filled >= quantity - 1e-9 else "partial" if filled > 0 else "unfilled"}
        if result["status"] != "filled":
            # say why (Polymarket's state and reason); an order not finished when the answer came
            # (still new or pending after maxBlockTime) may yet fill: unknown, check it
            result["message"] = f"Polymarket US: {why}" if why else "Polymarket US gave no reason"
            if state and state not in PM_FINAL_STATES:
                result["status"] = "unknown"
                result["message"] += f" (not finished after {body['maxBlockTime']} s; it may still fill: check it)"
            log.info("Polymarket US order %s for %s didn't fill: %s; executions %s", reply.get("id"), market, result["message"],
                     json.dumps([{k: e.get(k) for k in ("type", "lastShares", "orderRejectReason", "unsolicitedCancelReason", "text",
                                                       "transactTime")} | {"state": (e.get("order") or {}).get("state")}
                                 for e in reply.get("executions") or []]))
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
    seen = {leg["platform"]: leg["price"] for leg in fill["legs"]}  # before the answers put in the prices filled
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
        for leg, result, timing in zip(fill["legs"], results, timings):
            if "ms" in timing:
                leg["latency_ms"] = round(waited + timing["ms"])
            if isinstance(result, BaseException):
                log.error("Sending the %s leg of trade %s failed", leg["platform"], fill["trade_id"], exc_info=result)
                result = failed(f"{result.__class__.__name__}: {result}", status="unknown")
            leg.update(result)
            log.info("Live %s leg of trade %s: %s", leg["platform"], fill["trade_id"], leg["status"])
        if MARKET_HEDGE:
            try:
                await hedge_at_market(client, fill, markets, key, seen)
            except Exception:
                log.exception("The market hedge of trade %s failed", fill["trade_id"])
    finally:
        if own:
            await client.aclose()
    return fill


async def _position(client: httpx.AsyncClient, platform: str, markets: dict, key) -> float | None:
    """The account's position in the leg's market now, in the symbol's YES terms (None: couldn't read it)."""
    if platform == "Kalshi":
        return await kalshi_position(client, key, markets["Kalshi"]) if key and markets.get("Kalshi") else None
    signer = polymarket_us.key()
    if not signer or not markets.get("Polymarket"):
        return None
    return await polymarket_position(client, signer, markets["Polymarket"], markets.get("polymarket_is_yes", True))


def market_limit(action: str, seen: float | None, cap_cents: float | None) -> float:
    """A market hedge's limit: the far end of the book, or with a cap, the price seen plus the cap
    for a buy (less it for a sell), in 1¢ to 99¢."""
    if cap_cents is None or seen is None:
        return MARKET_PRICES[action]
    return limit_price(action, seen, cap_cents / 100)


async def hedge_at_market(client: httpx.AsyncClient, fill: dict, markets: dict, key, seen: dict | None = None) -> None:
    """One leg filled more than the other: if the short leg may still be working (no final answer),
    cancel it and count what it filled meanwhile (from the position); then send it again at market
    (an IOC at 99¢ to buy, 1¢ to sell; with MARKET_HEDGE_CENTS, no worse than that many cents past
    the price seen for the leg) for what's still missing. The short leg is updated in place:
    its quantity, average price and fee take in the hedge's, and its "market_hedge" says what was sent.
    If the short leg can't be confirmed stopped, nothing is sent (it might still fill: two hedges)."""
    legs = {leg["platform"]: leg for leg in fill["legs"] if leg["platform"] in ("Kalshi", "Polymarket")}
    if len(legs) != 2 or any(leg.get("status") == "not_sent" for leg in legs.values()):
        return
    for platform, leg in legs.items():
        if leg.get("status") != "unknown":
            continue
        order_id = leg.get("exchange_order_id")
        before = leg.get("position")
        if not order_id:
            leg["message"] = (leg.get("message") or "") + " Market hedge: no order id to cancel, so nothing sent."
            return
        if platform == "Kalshi":
            cancelled = await cancel_kalshi_order(client, key, order_id, markets.get("Kalshi"))
        else:
            cancelled = await cancel_resting(client, polymarket_us.key(), order_id, markets.get("Polymarket") or "")
        after = await _position(client, platform, markets, key)
        if cancelled.get("status") not in ("cancelled", "gone") or before is None or after is None:
            leg["message"] = (leg.get("message") or "") + f" Market hedge: couldn't confirm the order stopped ({cancelled.get('status')}), so nothing sent."
            log.warning("Market hedge of trade %s: %s order %s not confirmed stopped", fill["trade_id"], platform, order_id)
            return
        sign = 1 if leg["action"] == "buy" else -1
        more = max(0.0, round(sign * (after - before), 6))
        leg.update(quantity=(leg.get("quantity") or 0.0) + more, position=after,
                   status="filled" if (leg.get("quantity") or 0.0) + more >= fill["quantity"] - 1e-9 else "partial" if more else "unfilled",
                   message=(leg.get("message") or "") + f" Cancelled ({cancelled['status']}); it filled {more:g} meanwhile.")
    filled = {platform: leg.get("quantity") or 0.0 for platform, leg in legs.items()}
    short = min(filled, key=filled.get)
    gap = round(max(filled.values()) - filled[short], 6)
    if gap <= 1e-9:
        return
    leg = legs[short]
    market_leg = {"action": leg["action"], "price": market_limit(leg["action"], (seen or {}).get(short), MARKET_HEDGE_CENTS)}
    if short == "Kalshi":
        result = await send_kalshi(client, key, markets.get("Kalshi"), market_leg, gap, str(uuid.uuid4()), 0.0, 0.0)
    else:
        result = await send_polymarket(client, polymarket_us.key(), markets.get("Polymarket"),
                                       markets.get("polymarket_is_yes", True), market_leg, gap, 0.0)
    got = result.get("quantity") or 0.0
    leg["market_hedge"] = {"quantity": gap, "filled": got, "price": result.get("price") if got else None, "limit": market_leg["price"],
                           "status": result.get("status"), "exchange_order_id": result.get("exchange_order_id"),
                           "message": result.get("message")}
    log.warning("Market hedge of trade %s: %s %s %g at market: %s, filled %g", fill["trade_id"], short, leg["action"], gap,
                result.get("status"), got)
    if got > 0:
        had = filled[short]
        price = result.get("price", market_leg["price"])
        leg["price"] = round((leg["price"] * had + price * got) / (had + got), 6) if had else price
        leg["quantity"] = had + got
        leg["fee"] = round((leg.get("fee") or 0.0) + (result.get("fee") or 0.0), 6)
        leg["status"] = "filled" if leg["quantity"] >= fill["quantity"] - 1e-9 else "partial"
        if result.get("position") is not None:
            leg["position"] = result["position"]
    leg["message"] = ((leg.get("message") or "") + f" Market hedge: {got:g} of {gap:g} filled ({result.get('status')}).").strip()


# --- Resting orders (trading/resting.py): a post-only order left on Polymarket US, and its Kalshi hedge ---

PM_CANCEL = "/v1/order/{}/cancel"
HEDGE_TRIES = 3  # a hedge that doesn't fill in full is tried this many times in all (each a hedge step worse)
HEDGE_RETRY_SECONDS = 0.5


async def place_resting(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, market: str, is_yes: bool,
                        action: str, price: float, quantity: float) -> dict:
    """Rest a post-only (maker only: refused rather than taking) good-till-cancel limit order on
    Polymarket US: `action` the shown team's contracts at `price` (its terms). Returns {"status":
    "resting", "exchange_order_id"} or {"status": "refused" | "unknown", "message"}."""
    buy_yes = (action == "buy") == is_yes
    yes = round(price if is_yes else 1 - price, 4)
    body = {
        "marketSlug": market,
        "type": "ORDER_TYPE_LIMIT",
        "price": {"value": f"{yes:.4f}", "currency": "USD"},
        "quantity": quantity,
        "tif": "TIME_IN_FORCE_GOOD_TILL_CANCEL",
        "intent": "ORDER_INTENT_BUY_LONG" if buy_yes else "ORDER_INTENT_SELL_LONG",
        "participateDontInitiate": True,  # post-only
        "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_AUTOMATIC",
    }
    started = time.monotonic()
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "POST", pm_us.API + PM_ORDERS,
                                             lambda: signer.signed("POST", PM_ORDERS), retries=POLYMARKET_ORDER_RETRIES,
                                             json=body)
    except httpx.HTTPError as error:
        return {"status": "unknown",
                "message": f"No answer from Polymarket US ({error.__class__.__name__}); it may be resting: check it."}
    finally:
        latency.record("rest_place:Polymarket", (time.monotonic() - started) * 1000, "live")
    if response.is_error:
        return {"status": "refused", "message": f"Polymarket US refused it: HTTP {response.status_code} {response.text[:300]}"}
    try:
        reply = response.json()
    except ValueError:
        return {"status": "unknown", "message": "Polymarket US's answer wasn't JSON; check it."}
    if not reply.get("id"):
        return {"status": "unknown", "message": "Polymarket US's answer had no order id; check it."}
    return {"status": "resting", "exchange_order_id": reply["id"]}


PM_ORDER = "/v1/order/{}"


async def polymarket_order(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, order_id: str) -> dict:
    """One of the Polymarket US account's orders, as {order_id, state, filled (contracts, all told),
    left}. Raises httpx.HTTPError or ValueError if it can't be asked."""
    path = PM_ORDER.format(order_id)
    response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", pm_us.API + path,
                                         lambda: signer.signed("GET", path),
                                         reserve=rate_limits.POLYMARKET_READ_RESERVE, retries=READ_RETRIES)
    response.raise_for_status()
    order = response.json().get("order") or {}
    if not order:
        raise ValueError(f"Polymarket US sent no order for {order_id}")
    return {"order_id": order.get("id") or order_id, "state": order.get("state"),
            "filled": pm_us_number(order.get("cumQuantity")) or 0.0, "left": pm_us_number(order.get("leavesQuantity"))}


async def cancel_resting(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, order_id: str, market: str) -> dict:
    """Cancel a resting Polymarket US order. {"status": "cancelled"} once Polymarket US took the
    cancel (an order already gone, filled or cancelled, is refused: "gone"), else "unknown"."""
    path = PM_CANCEL.format(order_id)
    started = time.monotonic()
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "POST", pm_us.API + path,
                                             lambda: signer.signed("POST", path), retries=POLYMARKET_ORDER_RETRIES,
                                             json={"marketSlug": market})
    except httpx.HTTPError as error:
        return {"status": "unknown", "message": f"No answer from Polymarket US ({error.__class__.__name__})"}
    finally:
        latency.record("rest_cancel:Polymarket", (time.monotonic() - started) * 1000, "live")
    if response.is_error:
        if response.status_code in (400, 404):
            return {"status": "gone", "message": f"HTTP {response.status_code} {response.text[:200]}"}
        return {"status": "unknown", "message": f"Polymarket US refused the cancel: HTTP {response.status_code} {response.text[:200]}"}
    return {"status": "cancelled"}


def stepped_limit(action: str, limit: float, step: float, attempt: int) -> float:
    """A hedge try's limit: `limit` on the first (attempt 0), `step` dollars worse on each after (higher
    to buy, lower to sell), in 1¢ to 99¢."""
    price = limit + step * attempt if action == "buy" else limit - step * attempt
    return round(min(0.99, max(0.01, price)), 2)


async def hedge_kalshi(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey | None, ticker: str | None, action: str,
                       limit: float, quantity: float, tries: int = HEDGE_TRIES,
                       retry_seconds: float = HEDGE_RETRY_SECONDS, step: float = 0.0, market: bool = False,
                       market_cap_cents: float | None = None, seen: float | None = None) -> dict:
    """Hedge a resting order's fill on Kalshi: immediate-or-cancel orders to `action` `quantity`
    contracts at `limit` or better (it fills at the book's prices, best first), tried again while
    some is left, up to `tries` times, each `step` dollars worse than the one before. With `market`,
    what's still missing then is sent at market (an IOC at 99¢ to buy, 1¢ to sell; with
    market_cap_cents, no worse than that many cents past `seen`, the price it was priced against),
    and the leg's "market_hedge" says what was sent. Returns what to put on the fill's Kalshi leg:
    what filled in all, at its average price, with its fees."""
    if key is None:
        return failed("No Kalshi key: the hedge wasn't sent.")
    filled, cost, fees, fees_known, messages, ids = 0.0, 0.0, 0.0, True, [], []
    result: dict = {}
    broke = False  # no money for it on Kalshi: trying again (or at market) won't help

    def add(result: dict, price: float) -> float:
        nonlocal filled, cost, fees, fees_known
        got = result.get("quantity") or 0.0
        if got > 0:
            filled += got
            cost += got * (result.get("price") or price)
            if result.get("fee") is None:
                fees_known = False
            fees += result.get("fee") or 0.0
        if result.get("exchange_order_id"):
            ids.append(result["exchange_order_id"])
        if result.get("message"):
            messages.append(result["message"])
        return got

    last = limit
    for attempt in range(tries):
        left = round(quantity - filled, 6)
        if left <= 1e-9:
            break
        if attempt:
            await asyncio.sleep(retry_seconds)
        last = stepped_limit(action, limit, step, attempt)
        result = await send_kalshi(client, key, ticker, {"platform": "Kalshi", "action": action, "price": last},
                                   left, str(uuid.uuid4()), 0.0)
        add(result, last)
        if result.get("status") in ("failed", "unknown") and "insufficient" in (result.get("message") or ""):
            broke = True
            break
    tried = f"{limit:.2f}" if last == limit else f"{limit:.2f} to {last:.2f}"
    market_hedge = None
    left = round(quantity - filled, 6)
    if market and left > 1e-9 and not broke:
        price = market_limit(action, seen, market_cap_cents)
        result = await send_kalshi(client, key, ticker, {"platform": "Kalshi", "action": action, "price": price},
                                   left, str(uuid.uuid4()), 0.0)
        got = add(result, price)
        market_hedge = {"quantity": left, "filled": got, "price": result.get("price") if got else None, "limit": price,
                        "status": result.get("status"), "exchange_order_id": result.get("exchange_order_id"),
                        "message": result.get("message")}
        log.warning("Market hedge on Kalshi (%s): %s %g at market (limit %.2f): %s, filled %g", ticker, action, left,
                    price, result.get("status"), got)
    status = "filled" if filled >= quantity - 1e-9 else "partial" if filled > 0 else (
        result.get("status") if result.get("status") in ("failed", "unknown") else "unfilled")
    hedge = {"status": status, "quantity": round(filled, 6), "limit_price": round(last, 4),
             "exchange_order_id": ids[-1] if ids else None, "position": result.get("position"),
             "message": None if status == "filled" else "; ".join(dict.fromkeys(messages)) or
             f"Nothing on Kalshi at {tried} or better after {tries} tries" + (" or at market" if market_hedge else "")}
    if market_hedge:
        hedge["market_hedge"] = market_hedge
    if filled > 0:
        hedge["price"] = round(cost / filled, 4)
        hedge["fee"] = round(fees, 6) if fees_known else None
    return hedge


# --- The accounts' open (working) orders on each exchange, wherever they were placed (the Orders tab) ---

KALSHI_LIST_ORDERS = "/portfolio/orders"
KALSHI_CANCEL = "/portfolio/events/orders/{}"
PM_OPEN_ORDERS = "/v1/orders/open"


async def kalshi_open_orders(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey) -> list[dict]:
    """The Kalshi account's resting orders, newest first, as {order_id, market (ticker), action
    (buy/sell YES), price (YES), quantity, filled, left, placed, exchange_index}. Raises
    httpx.HTTPError or ValueError if Kalshi can't be asked."""
    orders: list[dict] = []
    cursor = None
    for _ in range(10):
        params = {"status": "resting", "limit": 1000} | ({"cursor": cursor} if cursor else {})
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_LIST_ORDERS,
                                             lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_LIST_ORDERS), cost=KALSHI_COST,
                                             retries=READ_RETRIES, params=params)
        response.raise_for_status()
        body = response.json()
        for order in body.get("orders") or []:
            outcome = order.get("outcome_side") or order.get("side") or "yes"
            book = order.get("book_side") or ("bid" if order.get("action") == "buy" else "ask")
            buys_yes = (book == "bid") == (outcome == "yes")  # buying NO sells YES
            orders.append({"platform": "Kalshi", "order_id": order.get("order_id"), "market": order.get("ticker"),
                           "action": "buy" if buys_yes else "sell", "price": number(order.get("yes_price_dollars")),
                           "quantity": number(order.get("initial_count_fp")), "filled": number(order.get("fill_count_fp")) or 0.0,
                           "left": number(order.get("remaining_count_fp")), "placed": order.get("created_time"),
                           "exchange_index": order.get("exchange_index"), "client_order_id": order.get("client_order_id")})
        cursor = body.get("cursor")
        if not cursor:
            break
    return orders


async def cancel_kalshi_order(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, order_id: str,
                              ticker: str | None) -> dict:
    """Cancel a resting Kalshi order (routed to its shard by its market). {"status": "cancelled"},
    "gone" (Kalshi doesn't have it resting) or "unknown"."""
    path = KALSHI_CANCEL.format(order_id)
    params = {"market_ticker": ticker, "exchange_index": -1} if ticker else {}
    try:
        response = await rate_limits.limited(client, rate_limits.KALSHI_WRITE, "DELETE", KALSHI_API + path,
                                             lambda: key.signed("DELETE", SIGNED_PREFIX + path), cost=KALSHI_COST,
                                             retries=KALSHI_ORDER_RETRIES, params=params)
    except httpx.HTTPError as error:
        return {"status": "unknown", "message": f"No answer from Kalshi ({error.__class__.__name__})"}
    if response.status_code == 404:
        return {"status": "gone", "message": f"HTTP 404 {response.text[:200]}"}
    if response.is_error:
        return {"status": "unknown", "message": f"Kalshi refused the cancel: HTTP {response.status_code} {response.text[:200]}"}
    return {"status": "cancelled"}


async def polymarket_open_orders(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey) -> list[dict]:
    """The Polymarket US account's open orders, as {order_id, market (slug), action (buy/sell of
    the market's YES), price (YES), quantity, filled, left, placed}. Raises httpx.HTTPError or
    ValueError if it can't be asked."""
    response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", pm_us.API + PM_OPEN_ORDERS,
                                         lambda: signer.signed("GET", PM_OPEN_ORDERS),
                                         reserve=rate_limits.POLYMARKET_READ_RESERVE, retries=READ_RETRIES)
    response.raise_for_status()
    orders = []
    for order in response.json().get("orders") or []:
        intent = order.get("intent") or ""
        side = order.get("side") or ""
        buys_yes = intent in ("ORDER_INTENT_BUY_LONG", "ORDER_INTENT_SELL_SHORT") if intent else side in ("ORDER_SIDE_BUY", "BID")
        orders.append({"platform": "Polymarket", "order_id": order.get("id"), "market": order.get("marketSlug"),
                       "action": "buy" if buys_yes else "sell", "price": pm_us_number(order.get("price")),
                       "quantity": pm_us_number(order.get("quantity")), "filled": pm_us_number(order.get("cumQuantity")) or 0.0,
                       "left": pm_us_number(order.get("leavesQuantity")), "placed": order.get("createTime") or order.get("insertTime"),
                       "state": order.get("state")})
    return orders


# --- The accounts' own fills on each exchange, wherever the orders were placed (the Trades tab) ---

KALSHI_FILLS = "/portfolio/fills"
PM_ACTIVITIES = "/v1/portfolio/activities"
FILL_PAGES = 10


async def kalshi_account_fills(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, since: float) -> list[dict]:
    """The Kalshi account's fills since a Unix time, newest first, as {fill_id, order_id, market
    (ticker), action (buy/sell YES), price (YES), quantity, taker, fee, at}. Raises httpx.HTTPError
    or ValueError if Kalshi can't be asked."""
    fills: list[dict] = []
    cursor = None
    for _ in range(FILL_PAGES):
        params = {"min_ts": int(since), "limit": 1000} | ({"cursor": cursor} if cursor else {})
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_FILLS,
                                             lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_FILLS), cost=KALSHI_COST,
                                             retries=READ_RETRIES, params=params)
        response.raise_for_status()
        body = response.json()
        fills.extend(kalshi_fill(fill) for fill in body.get("fills") or [])
        cursor = body.get("cursor")
        if not cursor:
            break
    return fills


def kalshi_fill(fill: dict) -> dict:
    """One of Kalshi's fills as {fill_id, order_id, market, action (buy/sell YES), price (YES), quantity, taker, fee, at}."""
    outcome = fill.get("outcome_side")
    if outcome is None:  # the older fields: buying NO sells YES
        outcome = "yes" if (fill.get("side") == "yes") == (fill.get("action") == "buy") else "no"
    return {"platform": "Kalshi", "fill_id": fill.get("fill_id") or fill.get("trade_id"), "order_id": fill.get("order_id"),
            "market": fill.get("ticker") or fill.get("market_ticker"), "action": "buy" if outcome == "yes" else "sell",
            "price": number(fill.get("yes_price_dollars")), "quantity": number(fill.get("count_fp")),
            "taker": fill.get("is_taker"), "fee": number(fill.get("fee_cost")), "at": fill.get("created_time")}


async def kalshi_order_fills(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, order_id: str) -> list[dict]:
    """One Kalshi order's fills so far (kalshi_fill). Raises httpx.HTTPError or ValueError if Kalshi can't be asked."""
    fills: list[dict] = []
    cursor = None
    for _ in range(FILL_PAGES):
        params = {"order_id": order_id, "limit": 1000} | ({"cursor": cursor} if cursor else {})
        response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_FILLS,
                                             lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_FILLS), cost=KALSHI_COST,
                                             retries=READ_RETRIES, params=params)
        response.raise_for_status()
        body = response.json()
        fills.extend(kalshi_fill(fill) for fill in body.get("fills") or [] if fill.get("order_id") in (None, order_id))
        cursor = body.get("cursor")
        if not cursor:
            break
    return fills


async def kalshi_order_resting(client: httpx.AsyncClient, key: kalshi_ws.KalshiKey, order_id: str, ticker: str | None) -> bool:
    """Whether a Kalshi order still rests on the book (in its market's resting orders). Raises
    httpx.HTTPError or ValueError if Kalshi can't be asked."""
    params = {"status": "resting", "limit": 1000} | ({"ticker": ticker} if ticker else {})
    response = await rate_limits.limited(client, rate_limits.KALSHI_READ, "GET", KALSHI_API + KALSHI_LIST_ORDERS,
                                         lambda: key.signed("GET", SIGNED_PREFIX + KALSHI_LIST_ORDERS), cost=KALSHI_COST,
                                         retries=READ_RETRIES, params=params)
    response.raise_for_status()
    return any(order.get("order_id") == order_id for order in response.json().get("orders") or [])


async def polymarket_account_fills(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, since: str) -> list[dict]:
    """The Polymarket US account's trades since an ISO time, newest first, as {fill_id, market
    (slug), price (YES), quantity, taker, at}. Its activity list doesn't say which way a trade went
    (action None) nor its order id. Raises httpx.HTTPError or ValueError if it can't be asked."""
    fills: list[dict] = []
    cursor = None
    for _ in range(FILL_PAGES):
        params = {"types": "ACTIVITY_TYPE_TRADE", "limit": 100} | ({"cursor": cursor} if cursor else {})
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "GET", pm_us.API + PM_ACTIVITIES,
                                             lambda: signer.signed("GET", PM_ACTIVITIES),
                                             reserve=rate_limits.POLYMARKET_READ_RESERVE, retries=READ_RETRIES, params=params)
        response.raise_for_status()
        body = response.json()
        old = False
        for activity in body.get("activities") or []:
            trade = activity.get("trade")
            if not trade:
                continue
            at = trade.get("createTime") or trade.get("updateTime") or ""
            if at and at < since:
                old = True
                continue
            if trade.get("state") in ("TRADE_STATE_BUSTED", "TRADE_STATE_REJECTED"):
                continue
            fills.append({"platform": "Polymarket", "fill_id": trade.get("id"), "order_id": None, "market": trade.get("marketSlug"),
                          "action": None, "price": pm_us_number(trade.get("price")),
                          "quantity": pm_us_number(trade.get("qtyDecimal") if trade.get("qtyDecimal") is not None else trade.get("qty")),
                          "taker": trade.get("isAggressor"), "fee": None, "at": at})
        cursor = body.get("nextCursor")
        if old or body.get("eof") or not cursor:
            break
    return fills
