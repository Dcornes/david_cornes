"""Outright orders from the trading screen's ladder and order entry: a limit order (good till cancelled)
for one contract on one platform, Kalshi or Polymarket US. Each is kept in outright_orders and watched
while it rests: its fills are read from the platform every POLL_SECONDS.

With Live trading off it's a paper order (paper = true): nothing is sent. It takes what the platform's
book on show offers at its limit or better, at those prices, with the platform's taker fee; the rest
rests, and fills at its limit once the other side of the book reaches it (checked every POLL_SECONDS,
the same fee: on the cautious side).

An order sent from an unhedged trade on the Trades tab, on the side that trade is short and for no more
than it's short, is that trade's hedge: what fills is recorded on the trade (paper_trading.record_hedge),
so the trade shows as hedged. (A Kalshi hedge goes through kalshi_hedge instead, which does the same.)
Any other order is an outright trade of its own, listed on the Trades tab."""

import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone

import httpx
from prediction_markets import polymarket_us as pm_us

from app import db, rate_limits
from trading import common, live_orders, order_sender, paper_trading, polymarket_us

log = logging.getLogger(__name__)

PLATFORMS = ("Kalshi", "Polymarket")
ACTIONS = ("buy", "sell")
POLL_SECONDS = 5.0
SHOWN_DAYS = 7  # orders listed on the Trades tab
MAX_QUANTITY = 1000
OPEN = ("resting", "unknown")

INSERT = """
    INSERT INTO outright_orders (order_id, platform, symbol, market, is_yes, action, price, quantity, filled,
                                 avg_price, fees, status, trade_id, message, paper)
    VALUES (%(order_id)s, %(platform)s, %(symbol)s, %(market)s, %(is_yes)s, %(action)s, %(price)s, %(quantity)s,
            %(filled)s, %(avg_price)s, %(fees)s, %(status)s, %(trade_id)s, %(message)s, %(paper)s)
    RETURNING id, placed_at
"""
UPDATE = """
    UPDATE outright_orders SET filled = %(filled)s, avg_price = %(avg_price)s, fees = %(fees)s, status = %(status)s,
                               message = %(message)s, updated_at = now()
    WHERE id = %(id)s
"""
COLUMNS = "id, order_id, platform, symbol, market, is_yes, action, price, quantity, filled, avg_price, fees, status, trade_id, message, placed_at, paper"
LOAD = f"SELECT {COLUMNS} FROM outright_orders WHERE placed_at > %s OR status = ANY(%s) ORDER BY id DESC"


def to_order(row) -> dict:
    keys = [c.strip() for c in COLUMNS.split(",")]
    order = dict(zip(keys, row))
    for k in ("price", "quantity", "filled", "avg_price", "fees"):
        order[k] = None if order[k] is None else float(order[k])
    order["placed_at"] = order["placed_at"].isoformat() if order["placed_at"] else None
    return order


def check(platform: str, action: str, quantity: float, price: float) -> None:
    if platform not in PLATFORMS:
        raise ValueError(f"the platform must be one of {', '.join(PLATFORMS)}")
    if action not in ACTIONS:
        raise ValueError("the side must be buy or sell")
    if not 0 < quantity <= MAX_QUANTITY or quantity != int(quantity):
        raise ValueError(f"the quantity must be a whole number of contracts, 1 to {MAX_QUANTITY}")
    if not 0.01 <= price <= 0.99 or round(price, 2) != round(price, 4):
        raise ValueError("the price must be a whole cent, 1¢ to 99¢ (YES)")


def hedges(fill: dict | None, platform: str, action: str, quantity: float) -> bool:
    """Whether an order is the trade's hedge: a live trade whose `platform` leg is short, on that leg's
    side, for no more than it's short."""
    if not fill or not fill.get("live"):
        return False
    leg = next((leg for leg in fill.get("legs", []) if leg["platform"] == platform), None)
    if leg is None or leg.get("status") not in paper_trading.SHORT or leg["action"] != action:
        return False
    got = float(leg.get("quantity") or 0.0) if leg.get("status") == "partial" else 0.0
    return quantity <= float(fill["quantity"]) - got + 1e-9


async def send_polymarket(client: httpx.AsyncClient, signer: pm_us.PolymarketUSKey, market: str, is_yes: bool,
                          action: str, price: float, quantity: float) -> dict:
    """A good-till-cancel limit order on Polymarket US (it may take what's there at once; the rest rests),
    `action` the shown team's contracts at `price` (its terms). Returns {status, exchange_order_id,
    quantity filled at once, price, fee, message}."""
    buy_yes = (action == "buy") == is_yes
    yes = round(price if is_yes else 1 - price, 4)
    body = {
        "marketSlug": market,
        "type": "ORDER_TYPE_LIMIT",
        "price": {"value": f"{yes:.4f}", "currency": "USD"},
        "quantity": quantity,
        "tif": "TIME_IN_FORCE_GOOD_TILL_CANCEL",
        "intent": "ORDER_INTENT_BUY_LONG" if buy_yes else "ORDER_INTENT_SELL_LONG",
        "manualOrderIndicator": "MANUAL_ORDER_INDICATOR_MANUAL",
        "synchronousExecution": True,
        "maxBlockTime": 2,
    }
    try:
        response = await rate_limits.limited(client, rate_limits.POLYMARKET, "POST", pm_us.API + live_orders.PM_ORDERS,
                                             lambda: signer.signed("POST", live_orders.PM_ORDERS),
                                             retries=live_orders.POLYMARKET_ORDER_RETRIES, json=body)
    except httpx.HTTPError as error:
        return {"status": "unknown", "quantity": 0.0,
                "message": f"No answer from Polymarket US ({error.__class__.__name__}); it may have been placed: check it."}
    if response.is_error:
        return {"status": "refused", "quantity": 0.0,
                "message": f"Polymarket US refused it: HTTP {response.status_code} {response.text[:300]}"}
    try:
        reply = response.json()
    except ValueError:
        return {"status": "unknown", "quantity": 0.0, "message": "Polymarket US's answer wasn't JSON; check it."}
    filled, average, fee = live_orders.executions_summary(reply) if "executions" in reply else (0.0, None, None)
    return {"status": "filled" if filled >= quantity - 1e-9 else "resting", "exchange_order_id": reply.get("id"),
            "quantity": filled, "price": None if average is None else (average if is_yes else round(1 - average, 4)),
            "fee": fee, "message": None}


def take(depth: dict, action: str, price: float, quantity: float, rate: float | None, platform: str) -> tuple[float, float | None, float]:
    """What a paper order takes from a platform's book (its depth, the contract's terms): a buy the asks
    at `price` or below, a sell the bids at or above, best first, up to `quantity`. Returns (contracts,
    their average price, fees)."""
    levels = depth.get("asks" if action == "buy" else "bids") or []
    got = cost = fees = 0.0
    for level_price, size in levels:
        level_price, size = float(level_price), float(size)
        if (level_price > price + 1e-9) if action == "buy" else (level_price < price - 1e-9):
            break
        n = min(size, quantity - got)
        if n <= 0:
            break
        got, cost = got + n, cost + n * level_price
        fees += paper_trading.leg_fee(platform, level_price, n, rate) or 0.0
    return round(got, 6), (round(cost / got, 6) if got else None), round(fees, 6)


def reaches(depth: dict, action: str, price: float) -> bool:
    """Whether the other side of the book has come to a resting paper order's limit."""
    levels = depth.get("asks" if action == "buy" else "bids") or []
    if not levels:
        return False
    best = float(levels[0][0])
    return best <= price + 1e-9 if action == "buy" else best >= price - 1e-9


async def send(bcast, symbol: str, platform: str, action: str, quantity: float, price: float,
               trade_id: str | None = None) -> dict:
    """Send an outright limit order and keep it: live with Live trading on, else a paper order. Returns
    the order as kept. Raises ValueError."""
    check(platform, action, quantity, price)
    if not bcast.live_status()["on"]:
        return await send_paper(bcast, symbol, platform, action, quantity, price)
    ids = bcast.instruments().get(symbol)
    if not ids:
        raise ValueError(f"{symbol} isn't a market on show now")
    market = ids.get(platform)
    if not market:
        raise ValueError(f"{symbol} has no {platform} market")
    is_yes = bool(ids.get("polymarket_is_yes", True))
    fill = None
    if trade_id:
        from trading import kalshi_hedge
        fill, in_memory = await kalshi_hedge.find(bcast, trade_id)
        if fill is not None and not hedges(fill, platform, action, quantity):
            fill = None  # not its hedge: an outright trade of its own
    if platform == "Kalshi":
        key = common.kalshi_key()
        if reasons := live_orders.blockers(key):
            raise ValueError("Live orders can't be sent here: " + " ".join(reasons))
        result = await order_sender.SENDER.run(lambda client: live_orders.send_kalshi(
            client, key, market, {"action": action, "price": price}, quantity, str(uuid.uuid4()), 0.0,
            fills_delay=0.0, tif="good_till_canceled"))
        got = float(result.get("quantity") or 0.0)
        status = ("refused" if result.get("status") == "failed" else "unknown" if result.get("status") == "unknown"
                  else "filled" if got >= quantity - 1e-9 else "resting")
        result = {"exchange_order_id": result.get("exchange_order_id"), "quantity": got, "price": result.get("price"),
                  "fee": result.get("fee"), "message": result.get("message"), "status": status}
    else:
        signer = polymarket_us.key()
        if signer is None:
            raise ValueError("No Polymarket US key set up")
        result = await order_sender.SENDER.run(lambda client: send_polymarket(client, signer, market, is_yes, action, price, quantity))
    got = float(result.get("quantity") or 0.0)
    order = {"order_id": result.get("exchange_order_id"), "platform": platform, "symbol": symbol, "market": market,
             "is_yes": is_yes, "action": action, "price": price, "quantity": quantity, "filled": got,
             "avg_price": result.get("price") or (price if got else None), "fees": float(result.get("fee") or 0.0),
             "status": result["status"], "trade_id": trade_id if fill is not None else None, "message": result.get("message"),
             "paper": False}
    log.warning("Outright order from the ladder: %s %s %g %s at %.2f on %s%s: %s, filled %g", platform, action, quantity,
                symbol, price, market, f" (hedging trade {trade_id})" if fill is not None else "", order["status"], got)
    if fill is not None and got > 0:
        record(bcast, fill, in_memory, order, got, order["avg_price"], order["fees"])
    order |= await asyncio.to_thread(save_new, order)
    if order["status"] in OPEN and order["order_id"]:
        watch(bcast)
    return order


async def send_paper(bcast, symbol: str, platform: str, action: str, quantity: float, price: float) -> dict:
    """A paper outright order: what the book on show offers at its limit fills now; the rest rests."""
    ids = bcast.instruments().get(symbol)
    if not ids:
        raise ValueError(f"{symbol} isn't a market on show now")
    market = ids.get(platform)
    if not market:
        raise ValueError(f"{symbol} has no {platform} market")
    depth = bcast.depth(symbol, 20).get(platform)
    if not depth or not (depth.get("bids") or depth.get("asks")):
        raise ValueError(f"No {platform} prices for {symbol} yet")
    got, avg, fees = take(depth, action, price, quantity, bcast.fee_rates(symbol).get(platform), platform)
    order = {"order_id": f"paper-{uuid.uuid4().hex[:12]}", "platform": platform, "symbol": symbol, "market": market,
             "is_yes": bool(ids.get("polymarket_is_yes", True)), "action": action, "price": price, "quantity": quantity,
             "filled": got, "avg_price": avg, "fees": fees, "status": "filled" if got >= quantity - 1e-9 else "resting",
             "trade_id": None, "message": None, "paper": True}
    log.info("Paper outright order: %s %s %g %s at %.2f: %s, filled %g", platform, action, quantity, symbol, price,
             order["status"], got)
    order |= await asyncio.to_thread(save_new, order)
    if order["status"] in OPEN:
        watch(bcast)
    return order


def sync_paper(bcast, order: dict) -> dict:
    """A resting paper order fills (all that's left, at its limit) once the other side of the book reaches it."""
    depth = bcast.depth(order["symbol"], 1).get(order["platform"])
    if order["status"] in OPEN and depth and reaches(depth, order["action"], order["price"]):
        before = float(order.get("filled") or 0.0)
        left = round(order["quantity"] - before, 6)
        fee = paper_trading.leg_fee(order["platform"], order["price"], left, bcast.fee_rates(order["symbol"]).get(order["platform"])) or 0.0
        order["avg_price"] = ((order.get("avg_price") or order["price"]) * before + order["price"] * left) / order["quantity"]
        order["filled"], order["fees"], order["status"] = order["quantity"], float(order.get("fees") or 0.0) + fee, "filled"
        log.info("Paper outright order %s (%s %s): %g more filled", order["order_id"], order["platform"], order["symbol"], left)
        save(order)
    return order


def record(bcast, fill: dict, in_memory: bool, order: dict, quantity: float, price: float, fee: float) -> None:
    """Record a hedge order's new fills on its trade."""
    try:
        paper_trading.record_hedge(fill, order["platform"], quantity, min(0.99, max(0.01, price)), max(fee, 0.0),
                                   at=datetime.now(timezone.utc).isoformat())
    except ValueError as error:
        order["message"] = f"Filled, but not recorded on the trade: {error}"
        return
    from trading import kalshi_hedge
    kalshi_hedge.persist(bcast, fill, in_memory)
    bcast.rester.hand_hedged(fill["symbol"], quantity)


def save_new(order: dict) -> dict:
    if db.engine() is None:
        return {"id": None, "placed_at": datetime.now(timezone.utc).isoformat()}
    with db.pooled_connection() as connection:
        new_id, placed = connection.execute(INSERT, order).fetchone()
    return {"id": new_id, "placed_at": placed.isoformat()}


def save(order: dict) -> None:
    if db.engine() is None or order.get("id") is None:
        return
    with db.pooled_connection() as connection:
        connection.execute(UPDATE, order)


def load() -> list[dict]:
    """The orders of the last SHOWN_DAYS, and any still resting."""
    if db.engine() is None:
        return []
    with db.pooled_connection() as connection:
        rows = connection.execute(LOAD, (datetime.now(timezone.utc) - timedelta(days=SHOWN_DAYS), list(OPEN))).fetchall()
    return [to_order(r) for r in rows]


async def read(order: dict) -> tuple[float, float | None, float | None, bool | None]:
    """An order on its platform now: (contracts filled all told, their average price, fees all told, still resting)."""
    if order["platform"] == "Kalshi":
        key = common.kalshi_key()
        if key is None:
            raise ValueError("No Kalshi key set up")
        resting = await order_sender.SENDER.run(lambda c: live_orders.kalshi_order_resting(c, key, order["order_id"], order["market"]))
        fills = await order_sender.SENDER.run(lambda c: live_orders.kalshi_order_fills(c, key, order["order_id"]))
        total = sum(float(f.get("quantity") or 0.0) for f in fills)
        cost = sum(float(f.get("quantity") or 0.0) * float(f.get("price") or order["price"]) for f in fills)
        fees = sum(float(f.get("fee") or 0.0) for f in fills)
        return total, (cost / total if total else None), fees, resting
    signer = polymarket_us.key()
    if signer is None:
        raise ValueError("No Polymarket US key set up")
    state = await order_sender.SENDER.run(lambda c: live_orders.polymarket_order(c, signer, order["order_id"]))
    rests = state.get("state") not in live_orders.PM_FINAL_STATES if state.get("state") else None
    filled = float(state.get("filled") or 0.0)
    # what fills later rests at its limit (a maker: no fee here); what took at once kept its own price
    earlier = float(order.get("filled") or 0.0)
    if filled > earlier:
        avg = ((order.get("avg_price") or order["price"]) * earlier + order["price"] * (filled - earlier)) / filled
    else:
        avg = order.get("avg_price")
    return filled, avg, float(order.get("fees") or 0.0), rests


async def sync(bcast, order: dict) -> dict:
    """Read an order from its platform: take in its new fills (a hedge's onto its trade) and whether it rests."""
    if order.get("paper"):
        return await asyncio.to_thread(sync_paper, bcast, order)
    filled, avg, fees, resting = await read(order)
    new = round(filled - float(order.get("filled") or 0.0), 6)
    if new > 1e-9 and order.get("trade_id"):
        from trading import kalshi_hedge
        fill, in_memory = await kalshi_hedge.find(bcast, order["trade_id"])
        if fill is not None:
            record(bcast, fill, in_memory, order, new, order["price"], max((fees or 0.0) - float(order.get("fees") or 0.0), 0.0))
    if new > 1e-9:
        log.warning("Outright order %s (%s %s): %g more filled", order["order_id"], order["platform"], order["symbol"], new)
    order["filled"], order["avg_price"], order["fees"] = filled, avg, fees or 0.0
    if resting is not None:
        order["status"] = "filled" if filled >= order["quantity"] - 1e-9 else "resting" if resting else "cancelled"
    await asyncio.to_thread(save, order)
    return order


async def cancel(bcast, order: dict) -> dict:
    """Cancel a resting outright order; what it filled stays."""
    if order.get("paper"):
        order["status"] = "cancelled"
        await asyncio.to_thread(save, order)
        return order
    if order["platform"] == "Kalshi":
        key = common.kalshi_key()
        if key is None:
            raise ValueError("No Kalshi key set up")
        result = await order_sender.SENDER.run(lambda c: live_orders.cancel_kalshi_order(c, key, order["order_id"], order["market"]))
    else:
        signer = polymarket_us.key()
        if signer is None:
            raise ValueError("No Polymarket US key set up")
        result = await order_sender.SENDER.run(lambda c: live_orders.cancel_resting(c, signer, order["order_id"], order["market"]))
    log.warning("Outright order %s (%s %s) cancel: %s", order["order_id"], order["platform"], order["symbol"], result)
    try:
        await sync(bcast, order)
    except (httpx.HTTPError, ValueError):
        pass
    if order["status"] in OPEN and result.get("status") in ("cancelled", "gone"):
        order["status"] = "cancelled"
        await asyncio.to_thread(save, order)
    return order


_watcher: asyncio.Task | None = None


def watch(bcast) -> None:
    """Watch the resting outright orders (one task for all of them) until none rests."""
    global _watcher
    if _watcher is not None and not _watcher.done():
        return

    async def run() -> None:
        while True:
            await asyncio.sleep(POLL_SECONDS)
            orders = [o for o in await asyncio.to_thread(load) if o["status"] in OPEN and o.get("order_id")]
            if not orders:
                return
            for order in orders:
                try:
                    await sync(bcast, order)
                except (httpx.HTTPError, ValueError) as error:
                    log.info("Couldn't read outright order %s: %s", order["order_id"], common.describe(error))
                except Exception:
                    log.exception("Couldn't read outright order %s", order["order_id"])
    _watcher = asyncio.get_running_loop().create_task(run())
