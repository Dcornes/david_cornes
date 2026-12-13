"""Hedges sent to Kalshi from the Trades tab, for a live trade whose Kalshi leg came up short: at
market (an immediate-or-cancel order at 99¢ to buy, 1¢ to sell) or as a limit order left resting on
Kalshi. What fills is recorded on the trade as a hedge by hand (paper_trading.record_hedge), marked
as sent from here with its Kalshi order id. A resting order is watched every few seconds while it
rests (and again after a restart): each new fill is recorded as it comes."""

import asyncio
import copy
import logging
import uuid
from datetime import datetime, timedelta, timezone

import httpx

from trading import common, live_orders, order_sender, order_store, paper_trading

log = logging.getLogger(__name__)

POLL_SECONDS = 5.0  # how often a resting hedge order is checked
WATCH_FOR = timedelta(days=3)  # a resting order is no longer watched after this (Check still reads it)
KINDS = ("market", "limit")

_locks: dict[str, asyncio.Lock] = {}
_watchers: dict[str, asyncio.Task] = {}


def lock(trade_id: str) -> asyncio.Lock:
    """One change at a time to a trade's Kalshi hedge (a route and the watcher)."""
    return _locks.setdefault(trade_id, asyncio.Lock())


def kalshi_leg(fill: dict) -> dict | None:
    return next((leg for leg in fill.get("legs", []) if leg["platform"] == "Kalshi"), None)


def missing(fill: dict, leg: dict) -> float:
    """The contracts the leg is short (as paper_trading.record_hedge counts them)."""
    got = float(leg.get("quantity") or 0.0) if leg.get("status") == "partial" else 0.0
    return round(float(fill["quantity"]) - got, 6)


def resting_left(leg: dict) -> float:
    """The contracts on the leg's resting hedge order not filled yet (0 if none rests)."""
    order = leg.get("kalshi_order") or {}
    if order.get("status") != "resting":
        return 0.0
    return max(0.0, round(float(order["quantity"]) - float(order.get("filled") or 0.0), 6))


def check(fill: dict, kind: str, quantity: float, price: float | None) -> dict:
    """The trade's Kalshi leg, if a hedge of `quantity` can be sent for it. Raises ValueError if not."""
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {', '.join(KINDS)}")
    if not fill.get("live"):
        raise ValueError("only a live trade can be hedged on Kalshi")
    if fill.get("settlement"):
        raise ValueError("this is a settlement, not a trade")
    leg = kalshi_leg(fill)
    if leg is None:
        raise ValueError("this trade has no Kalshi leg")
    if leg.get("status") not in paper_trading.SHORT:
        raise ValueError(f"its Kalshi leg isn't short (it's {leg.get('status')})")
    if (leg.get("kalshi_order") or {}).get("status") == "unknown":
        raise ValueError("Kalshi didn't answer the last hedge order sent: check Kalshi (and Check it here) before sending another")
    free = round(missing(fill, leg) - resting_left(leg), 6)
    if not 0 < quantity <= free + 1e-9:
        raise ValueError(f"the contracts must be above 0 and at most the {max(free, 0):g} missing"
                         + (" (less what's resting on Kalshi)" if resting_left(leg) else ""))
    if kind == "limit" and (price is None or not 0.01 <= price <= 0.99):
        raise ValueError("a limit order's YES price must be 1¢ to 99¢")
    if kind == "limit" and resting_left(leg):
        raise ValueError("a limit order is already resting for this trade: cancel it first")
    return leg


def take_in(fill: dict, leg: dict, quantity: float, price: float, fee: float | None, rate: float | None) -> str | None:
    """Record `quantity` filled on the leg's hedge order at `price` (average), and count it on the
    order. Returns why it couldn't be recorded, or None."""
    order = leg["kalshi_order"]
    if fee is None:
        fee = paper_trading.leg_fee("Kalshi", price, quantity, rate) or 0.0
    order["filled"] = round(float(order.get("filled") or 0.0) + quantity, 6)
    order["cost"] = round(float(order.get("cost") or 0.0) + quantity * price, 6)
    order["fees"] = round(float(order.get("fees") or 0.0) + fee, 6)
    try:
        paper_trading.record_hedge(fill, "Kalshi", quantity, price, fee, None, datetime.now(timezone.utc).isoformat())
    except ValueError as error:
        log.warning("Kalshi hedge order %s on trade %s: %g filled at %.4f couldn't be recorded (%s)",
                    order.get("order_id"), fill.get("trade_id"), quantity, price, error)
        return f"{quantity:g} filled at {price:.2f} not recorded: {error}"
    leg["manual_hedges"][-1] |= {"order_id": order.get("order_id"), "sent": True}
    return None


async def send(fill: dict, kind: str, quantity: float, price: float | None, ticker: str | None,
               rate: float | None) -> dict:
    """Send a hedge order to Kalshi for the trade's short Kalshi leg (check() first): at market, an
    IOC at the far end of the book; a limit, good till cancelled at `price`. What filled at once is
    recorded; the leg's "kalshi_order" says what was sent. Returns that order."""
    key = common.kalshi_key()
    if reasons := live_orders.blockers(key):
        raise ValueError("Live orders can't be sent here: " + " ".join(reasons))
    if not ticker:
        raise ValueError("this trade's Kalshi market isn't known here now")
    leg = kalshi_leg(fill)
    action = leg["action"]
    limit = live_orders.MARKET_PRICES[action] if kind == "market" else round(float(price), 2)
    tif = "immediate_or_cancel" if kind == "market" else "good_till_canceled"
    result = await order_sender.SENDER.run(lambda client: live_orders.send_kalshi(
        client, key, ticker, {"action": action, "price": limit}, quantity, str(uuid.uuid4()), 0.0, fills_delay=0.0, tif=tif))
    got = float(result.get("quantity") or 0.0)
    if result.get("status") in ("failed", "unknown"):
        status = "refused" if result["status"] == "failed" else "unknown"
    elif got >= quantity - 1e-9:
        status = "filled"
    else:
        status = "done" if kind == "market" else "resting"
    order = {"order_id": result.get("exchange_order_id"), "kind": kind, "action": action, "price": limit,
             "quantity": quantity, "filled": 0.0, "cost": 0.0, "fees": 0.0, "status": status, "ticker": ticker,
             "placed_at": datetime.now(timezone.utc).isoformat(), "message": result.get("message")}
    leg["kalshi_order"] = order
    log.warning("Kalshi hedge sent from the Trades tab on trade %s (%s): %s %g, %s at %.2f: %s, filled %g",
                fill.get("trade_id"), ticker, action, quantity, kind, limit, result.get("status"), got)
    if got > 0:
        problem = take_in(fill, leg, got, float(result.get("price") or limit), result.get("fee"), rate)
        if problem:
            order["message"] = problem
    return order


async def sync(fill: dict, rate: float | None) -> dict | None:
    """Read the leg's hedge order from Kalshi: record its fills not recorded yet, and whether it
    still rests. Returns the order (None if there's none to read). Raises httpx.HTTPError or
    ValueError if Kalshi can't be read."""
    leg = kalshi_leg(fill)
    order = (leg or {}).get("kalshi_order")
    if not order or not order.get("order_id"):
        return order
    key = common.kalshi_key()
    if key is None:
        raise ValueError("No Kalshi key set up")
    order_id, ticker = order["order_id"], order.get("ticker")
    resting = None
    if order.get("status") in ("resting", "unknown"):  # the order first: a fill after this is in the fills read next
        resting = await order_sender.SENDER.run(lambda client: live_orders.kalshi_order_resting(client, key, order_id, ticker))
    fills = await order_sender.SENDER.run(lambda client: live_orders.kalshi_order_fills(client, key, order_id))
    total = sum(float(f.get("quantity") or 0.0) for f in fills)
    new = round(total - float(order.get("filled") or 0.0), 6)
    if new > 1e-9:
        cost = sum(float(f.get("quantity") or 0.0) * float(f.get("price") or order["price"]) for f in fills)
        fees = [f.get("fee") for f in fills]
        fee = None if any(f is None for f in fees) else max(0.0, round(sum(fees) - float(order.get("fees") or 0.0), 6))
        price = round((cost - float(order.get("cost") or 0.0)) / new, 4)
        problem = take_in(fill, leg, new, min(0.99, max(0.01, price)), fee, rate)
        if problem:
            order["message"] = problem
        log.warning("Kalshi hedge order %s on trade %s: %g more filled at %.4f", order_id, fill.get("trade_id"), new, price)
    if resting is not None:
        filled = float(order.get("filled") or 0.0) >= float(order["quantity"]) - 1e-9
        order["status"] = "filled" if filled else "resting" if resting else "cancelled"
        if order["status"] == "resting" and leg.get("status") not in paper_trading.SHORT:
            order["message"] = "the leg is no longer short: cancel this order"
    return order


async def cancel(fill: dict, rate: float | None) -> dict:
    """Cancel the leg's resting hedge order on Kalshi, then record what it filled meanwhile."""
    leg = kalshi_leg(fill)
    order = (leg or {}).get("kalshi_order")
    if not order or order.get("status") != "resting":
        raise ValueError("no Kalshi hedge order is resting for this trade")
    key = common.kalshi_key()
    if key is None:
        raise ValueError("No Kalshi key set up")
    result = await order_sender.SENDER.run(lambda client: live_orders.cancel_kalshi_order(
        client, key, order["order_id"], order.get("ticker")))
    log.warning("Cancelled Kalshi hedge order %s on trade %s from the Trades tab: %s", order["order_id"],
                fill.get("trade_id"), result.get("status"))
    if result.get("status") not in ("cancelled", "gone"):
        order["message"] = result.get("message") or "the cancel wasn't confirmed: check Kalshi"
        return order
    await sync(fill, rate)
    return order


def hedged_quantity(fill: dict) -> float:
    """The contracts recorded as hedges by hand on the trade's Kalshi leg."""
    return sum(float(h["quantity"]) for h in (kalshi_leg(fill) or {}).get("manual_hedges") or [])


async def find(bcast, trade_id: str) -> tuple[dict | None, bool]:
    """A fill by its trade id: the one on show (True), or read from the database (False); None if none."""
    fill = next((f for f in bcast.paper.fills if f.get("trade_id") == trade_id), None)
    if fill is not None:
        return fill, True
    return await asyncio.to_thread(order_store.load_fill, trade_id), False


def persist(bcast, fill: dict, in_memory: bool) -> None:
    """Save a fill whose Kalshi hedge changed, and show it."""
    order_store.save([], [fill], bcast.instruments())
    if in_memory:
        bcast.publish_paper()


async def step(bcast, trade_id: str) -> bool:
    """Read a trade's Kalshi hedge order (sync) and save what changed. Returns whether it still rests."""
    async with lock(trade_id):
        fill, in_memory = await find(bcast, trade_id)
        if fill is None:
            return False
        before, had = copy.deepcopy((kalshi_leg(fill) or {}).get("kalshi_order")), hedged_quantity(fill)
        order = await sync(fill, bcast.fee_rates(fill["symbol"]).get("Kalshi"))
        if order != before:
            if (more := hedged_quantity(fill) - had) > 1e-9:
                bcast.rester.hand_hedged(fill["symbol"], more)
            persist(bcast, fill, in_memory)
        return bool(order) and order.get("status") in ("resting", "unknown") and bool(order.get("order_id"))


def watch(bcast, trade_id: str) -> None:
    """Check a trade's resting hedge order every POLL_SECONDS while it rests (step)."""
    if trade_id in _watchers and not _watchers[trade_id].done():
        return

    async def run() -> None:
        until = datetime.now(timezone.utc) + WATCH_FOR
        while datetime.now(timezone.utc) < until:
            await asyncio.sleep(POLL_SECONDS)
            try:
                if not await step(bcast, trade_id):
                    return
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't check the Kalshi hedge order on trade %s (%s)", trade_id, common.describe(error))
            except Exception:
                log.exception("Checking the Kalshi hedge order on trade %s failed", trade_id)
        log.warning("Stopped watching the Kalshi hedge order on trade %s after %s: Check reads it", trade_id, WATCH_FOR)

    _watchers[trade_id] = asyncio.get_running_loop().create_task(run())


def resting_trades(fills: list[dict]) -> list[str]:
    """The trades with a hedge order resting on Kalshi (to watch again after a restart)."""
    return [f["trade_id"] for f in fills if f.get("trade_id")
            and ((kalshi_leg(f) or {}).get("kalshi_order") or {}).get("status") in ("resting", "unknown")]
