"""The trading screen's order routes: paper and live orders, the trading options, latency, the
exchanges' orders, positions and fills, and the auto trader.
"""

import asyncio
import copy
import dataclasses
import logging

import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from trading import auto_trader, book_review, book_tape, recorder, broadcaster as bc, common, kalshi_hedge, latency, live_orders, order_store, outright, paper_trading
from trading.broadcaster import paper_trader
from trading.common import PLATFORMS

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/predictions", tags=["predictions"])


class PaperOrderRequest(BaseModel):
    symbol: str
    book: str  # "Kalshi-Polymarket" or "Polymarket-Kalshi"
    side: str  # "buy" or "sell"
    price: float  # dollars; can be below zero
    quantity: float  # the most to trade
    clip: float | None = None  # a reload order: this many working at a time (see paper_trading.Order.clip)


MAX_BATCH = 1000  # orders placed in one go (a spray across many markets)


async def place_orders(requests: list[PaperOrderRequest]) -> list[int]:
    """Place paper (or, with live trading on, live) limit orders, each on its own contract, after
    checking all of them: none is placed if any couldn't be. Each fills against the current prices
    at once if they reach it. Returns their ids."""
    trader = paper_trader()
    if bc.broadcaster.halted:
        raise HTTPException(409, down_message())
    instruments = bc.broadcaster.instruments()
    for request in requests:
        known = bc.broadcaster.known_pairs.get(request.symbol)
        if bc.broadcaster.expired_matchup(request.symbol) or (known and known.expired):
            raise HTTPException(409, f"{request.symbol} has finished: it can't be traded")
        try:
            paper_trading.check(request.book, request.side, request.price, request.quantity,
                                None if request.clip is None or request.clip >= request.quantity else request.clip)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    for symbol in dict.fromkeys(r.symbol for r in requests):  # stream any extra market sprayed to
        pair = bc.broadcaster.known_pairs.get(symbol)
        if pair and not pair.expired and symbol not in bc.broadcaster.extras:
            bc.broadcaster.watch(pair)
    instruments = bc.broadcaster.instruments()
    live = bc.broadcaster.live_status()["on"]
    if live:  # both legs of every order must fit: each fill costs up to $1 a contract on each platform
        for platform in PLATFORMS:  # Kalshi: each market's own exchange shard (see available_for)
            totals: dict[str, list] = {}
            for r in requests:  # a reload order holds one clip
                available, where = bc.broadcaster.available_for(platform, True, r.symbol)
                totals.setdefault(where, [available, 0.0])[1] += min(r.quantity, r.clip or r.quantity)
            for where, (available, total) in totals.items():
                if available is None:
                    raise HTTPException(409, f"{where}'s available balance isn't known yet, so a live order can't be checked "
                                             "against it" + ("; try again in a moment" if "shard" in where else ""))
                if available < total:
                    raise HTTPException(409, f"{where} has ${available:.2f} available: not enough for "
                                             f"{total:g} contracts ($1 each), so one leg could fill alone")
    try:
        ids = await asyncio.to_thread(order_store.order_ids, len(requests))
    except Exception as error:  # the database is there but didn't answer: don't reuse an id
        log.exception("Couldn't get a client order id")
        raise HTTPException(503, "Couldn't get an order id from the database; try again") from error
    # The price each order was sent at (what slippage is measured from), before any simulated latency
    arrivals = [paper_trading.touch(bc.broadcaster.latest.get(r.symbol), r.book, r.side) for r in requests]
    delay = bc.broadcaster.options.delay(live)
    if delay:  # paper latency: the order reaches the book this much later, and fills against the prices then
        await asyncio.sleep(delay / 1000)
    orders = [trader.place(r.symbol, r.book, r.side, r.price, r.quantity, order_id, live=live,
                           ticker=instruments.get(r.symbol, {}).get("Kalshi"), arrival=arrival, clip=r.clip,
                           delay_ms=delay or None)
              for r, order_id, arrival in zip(requests, ids, arrivals)]
    order_store.save(orders)
    for symbol in dict.fromkeys(r.symbol for r in requests):
        latest = bc.broadcaster.latest.get(symbol)
        if latest:
            bc.broadcaster.match(symbol, latest)
    bc.broadcaster.publish_paper()
    return [o.id for o in orders]


@router.post("/paper/orders")
async def place_paper_order(request: PaperOrderRequest) -> dict:
    """Place a paper limit order on a spread book (see trading/paper_trading.py). It fills against the
    current prices at once if they reach it; nothing is sent to either platform."""
    ids = await place_orders([request])
    return bc.broadcaster.paper_state() | {"placed": ids[0]}


class BatchOrderRequest(BaseModel):
    orders: list[PaperOrderRequest]  # each on its own contract (symbol), so one batch can span markets


@router.post("/paper/orders/batch")
async def place_paper_orders(request: BatchOrderRequest) -> dict:
    """Place several orders at once (the trading screen's range orders), all or none."""
    if not request.orders:
        raise HTTPException(422, "No orders")
    if len(request.orders) > MAX_BATCH:
        raise HTTPException(422, f"At most {MAX_BATCH} orders at once")
    ids = await place_orders(request.orders)
    return bc.broadcaster.paper_state() | {"placed": ids}


@router.delete("/paper/orders")
async def cancel_all_paper_orders(symbol: str | None = None) -> dict:
    """Cancel every open order (or just a contract's)."""
    trader = paper_trader()
    cancelled = trader.cancel_all("user", symbol)
    bc.broadcaster.cancel(cancelled)
    return bc.broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class CancelRequest(BaseModel):
    ids: list[int]  # the orders to cancel; any no longer open are skipped


@router.post("/paper/orders/cancel")
async def cancel_paper_orders(request: CancelRequest) -> dict:
    """Cancel several orders at once (the page's "Cancel all", or a contract's): one database
    write and one update to the page, rather than one of each per order."""
    trader = paper_trader()
    cancelled = trader.cancel_many(request.ids)
    bc.broadcaster.cancel(cancelled)
    return bc.broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class AmendRequest(BaseModel):
    price: float  # the new limit, dollars


@router.patch("/paper/orders/{order_id}")
async def amend_paper_order(order_id: int, request: AmendRequest) -> dict:
    """Move an open order to a new limit (dragged on the spread chart). It fills at once if the
    book already reaches the new limit."""
    trader = paper_trader()
    try:
        order = trader.amend(order_id, request.price)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if order is None:
        raise HTTPException(404, "No open order with that id")
    order_store.save([order])
    latest = bc.broadcaster.latest.get(order.symbol)
    if latest:
        bc.broadcaster.match(order.symbol, latest)
    bc.broadcaster.publish_paper()
    return bc.broadcaster.paper_state()


@router.post("/paper/reset")
async def reset_paper() -> dict:
    """Reset the paper accounts: cancel the open paper orders and start the balances and P/L
    afresh. Live orders, fills and the real accounts aren't touched. Old paper fills stay in the
    database but aren't read back after this (see order_store.load)."""
    trader = paper_trader()
    cancelled = trader.reset()
    await asyncio.to_thread(order_store.record_reset)
    bc.broadcaster.auto.tallies["paper"].clear()  # its paper P/L starts afresh too
    bc.broadcaster.cancel(cancelled)
    bc.broadcaster.publish_paper()
    return bc.broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class AdjustRequest(BaseModel):
    platform: str  # Kalshi or Polymarket
    amount: float  # dollars to add (below zero: to take out)


@router.post("/paper/adjust")
async def adjust_paper(request: AdjustRequest) -> dict:
    """Add money to a paper account, or take it out. Paper only: the real accounts aren't touched."""
    trader = paper_trader()
    try:
        adjustment = trader.adjust(request.platform, request.amount)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    await asyncio.to_thread(order_store.record_adjustment, adjustment["platform"], adjustment["amount"])
    bc.broadcaster.publish_paper()
    return bc.broadcaster.paper_state()


@router.delete("/paper/orders/{order_id}")
async def cancel_paper_order(order_id: int) -> dict:
    trader = paper_trader()
    order = trader.cancel(order_id)
    if order is None:
        raise HTTPException(404, "No open order with that id")
    bc.broadcaster.cancel([order])
    return bc.broadcaster.paper_state()


class OptionsRequest(BaseModel):
    paper_delay_on: bool
    paper_delay_ms: int  # milliseconds
    cushion_cents: float | None = None  # None: LIVE_CUSHION_CENTS, or 2
    # skip risky prices (auto_trader.too_risky); None: off
    fast_move_cents: float | None = None
    fast_seconds: float = 2.0
    max_past_cents: float | None = None
    # the auto trader's order type, and resting orders' settings (trading/resting.py)
    order_type: str = "ioc"
    rest_edge_cents: float = 3.0
    worst_hedge_cents: float = 2.0
    unhedged_cap: int = 0
    rest_markets: int = 3
    min_rest_ms: int = 2000
    settle_stop_seconds: int = 60
    market_hedge: bool = False  # live: a leg that doesn't fill is sent again at market (live_orders.hedge_at_market)
    market_hedge_cents: float | None = None  # its worst price, cents past the price seen; None: no cap
    rest_hold_cents: float | None = None  # resting: leave an order be until Kalshi moves more than this; None: off
    instrument_groups: list[str] | None = None  # the groups the auto trader is active in (auto_trader.INSTRUMENT_GROUPS); None: all
    hedge_step_cents: float = 2.0  # resting: each hedge try after the first, this much worse
    # each instrument group's own values for auto_trader.GROUP_KEYS (None or {}: the same for all groups)
    group_options: dict[str, dict] | None = None
    # only markets where every platform's best YES bid is at least this and its ask at most this, cents; None: no bound
    min_bid_cents: float | None = None
    max_ask_cents: float | None = None
    # skip markets whose mid is in this middle band, cents (both, or neither: off)
    skip_mid_from_cents: float | None = None
    skip_mid_to_cents: float | None = None
    skip_mid2_from_cents: float | None = None  # a second band to skip
    skip_mid2_to_cents: float | None = None
    # each instrument group's kinds of market switched off (auto_trader.MARKET_TYPES keys); None or {}: all on
    off_types: dict[str, list[str]] | None = None
    # the auto trader's contracts a trade and edge (cents) for every group without its own (group_options'
    # "quantity" and "edge_cents"); None: as they are
    quantity: float | None = None
    edge_cents: float | None = None
    rest_min_depth: float | None = None  # resting: the least Kalshi depth to hedge on, times the quantity; None: off
    fast_pause_seconds: float = 0.0  # a fast market is sat out this long after its last fast move
    off_subgroups: list[str] | None = None  # the leagues switched off (auto_trader.SUBGROUP_IDS)
    # resting orders' dynamic settings (auto_trader.DYNAMIC_KEYS; trading/resting.py); None: off
    inplay_edge_cents: float | None = None
    inplay_quantity: float | None = None
    edge_per_move: float | None = None
    edge_per_spread: float | None = None
    late_edge_cents: float | None = None
    late_seconds: float | None = None
    depth_share: float | None = None
    max_imbalance: float | None = None
    fill_cooldown_seconds: float | None = None
    market_loss_limit: float | None = None
    day_loss_limit: float | None = None
    min_fill_contracts: float | None = None  # an IOC trade only with this many contracts at its price


@router.put("/trading/options")
async def set_trading_options(request: OptionsRequest) -> dict:
    """The settings tab: paper latency (new paper orders, the page's and the auto trader's, reach
    the paper book this much later, and fill against the prices then) and the live cushion (how much
    worse than the price seen each live leg may fill)."""
    paper_trader()
    try:
        options = auto_trader.check_options(request.paper_delay_on, request.paper_delay_ms, request.cushion_cents,
                                            request.fast_move_cents, request.fast_seconds, request.max_past_cents,
                                            request.order_type, request.rest_edge_cents, request.worst_hedge_cents,
                                            request.unhedged_cap, request.rest_markets, request.min_rest_ms,
                                            request.settle_stop_seconds, request.market_hedge,
                                            request.market_hedge_cents, request.instrument_groups,
                                            request.rest_hold_cents, request.hedge_step_cents, request.group_options,
                                            request.min_bid_cents, request.max_ask_cents,
                                            request.skip_mid_from_cents, request.skip_mid_to_cents,
                                            request.skip_mid2_from_cents, request.skip_mid2_to_cents, request.off_types,
                                            rest_min_depth=request.rest_min_depth,
                                            fast_pause_seconds=request.fast_pause_seconds,
                                            off_subgroups=request.off_subgroups,
                                            **{k: getattr(request, k) for k in auto_trader.DYNAMIC_KEYS})
        auto = bc.broadcaster.auto
        settings = auto.settings
        if request.quantity is not None or request.edge_cents is not None:  # the "All groups" column's quantity and edge
            settings = auto_trader.check_settings(settings.quantity if request.quantity is None else request.quantity,
                                                  settings.edge if request.edge_cents is None else request.edge_cents / 100,
                                                  settings.min_volume, settings.top, settings.rank_by, settings.manual)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if settings != auto.settings:
        try:
            await asyncio.to_thread(auto_trader.save, settings)
        except Exception as error:
            log.exception("Couldn't save the auto trader's settings")
            raise HTTPException(503, "Couldn't save the settings to the database") from error
        if settings.quantity != auto.settings.quantity:
            bc.broadcaster.rester.pull_all("the quantity changed")
        auto.settings = settings
    try:
        await asyncio.to_thread(auto_trader.save_options, options)
    except Exception as error:
        log.exception("Couldn't save the settings tab's settings")
        raise HTTPException(503, "Couldn't save the settings to the database") from error
    bc.broadcaster.set_options(options)
    await bc.broadcaster.record_strategy()
    bc.broadcaster.publish_paper()
    return bc.broadcaster.paper_state()


@router.get("/trading/latency")
def trading_latency(mode: str | None = None) -> dict:
    """The latency tab: where an order's time goes (trading/latency.py), since the server started. mode
    ("paper" or "live", by default the mode the screen is in): that mode's orders' steps, with the
    whole server's (handling prices, stalls)."""
    paper_trader()
    return latency.snapshot(latency_mode(mode)) | {"live_limit": auto_trader.MAX_LIVE_PER_MINUTE}


def latency_mode(mode: str | None) -> str:
    if mode is None:
        return "live" if bc.broadcaster.live_on else "paper"
    if mode not in latency.MODES:
        raise HTTPException(422, "mode must be paper or live")
    return mode


@router.post("/trading/latency/reset")
def reset_trading_latency(mode: str | None = None) -> dict:
    """Start the latency tab's measurements again, paper's and live's (nothing else changes)."""
    paper_trader()
    latency.reset()
    return latency.snapshot(latency_mode(mode)) | {"live_limit": auto_trader.MAX_LIVE_PER_MINUTE}


class LiveRequest(BaseModel):
    on: bool


@router.get("/live")
def live_trading() -> dict:
    """Whether live trading is on, whether it can be, and if not why (see trading/live_orders.py)."""
    paper_trader()
    return bc.broadcaster.live_status()


@router.post("/live")
async def set_live_trading(request: LiveRequest) -> dict:
    """Turn live trading on or off for new orders, re-reading both real account balances when it
    goes on. Refused (409) while it isn't allowed."""
    paper_trader()
    if request.on:
        reasons = live_orders.blockers(common.kalshi_key())
        if reasons:
            raise HTTPException(409, " ".join(reasons))
        await bc.broadcaster.refresh_balances(polymarket=True)
        if bc.broadcaster.options.paper_delay_on:
            # live orders have real latency: switch the simulated one off with it
            options = dataclasses.replace(bc.broadcaster.options, paper_delay_on=False)
            try:
                await asyncio.to_thread(auto_trader.save_options, options)
            except Exception:
                log.exception("Couldn't save the paper latency switched off")
            bc.broadcaster.set_options(options)
            await bc.broadcaster.record_strategy()
    bc.broadcaster.live_on = request.on
    bc.broadcaster.publish_paper()
    return bc.broadcaster.live_status()


@router.get("/trading/positions/exchanges")
async def exchange_positions() -> dict:
    """The real accounts' positions, read from Kalshi and Polymarket US now (local server only):
    {"positions": {symbol: {"Kalshi": YES contracts, "Polymarket": ...}}, "unmatched": positions in
    markets not known here, by platform and id, "errors": platform -> why it couldn't be read}."""
    paper_trader()
    return await bc.broadcaster.exchange_positions()


@router.get("/trading/orders/exchanges")
async def exchange_orders() -> dict:
    """The real accounts' open orders, read from Kalshi and Polymarket US now (local server only),
    wherever they were placed: {"orders": [...], "errors": platform -> why they couldn't be read}."""
    paper_trader()
    return await bc.broadcaster.exchange_orders()


class HedgeRequest(BaseModel):
    platform: str  # the platform whose leg came up short
    quantity: float  # contracts hedged by hand
    price: float  # YES dollars
    fee: float | None = None  # dollars; None: estimated from the platform's fee rate
    fill_id: str | None = None  # the exchange's fill, if picked from its list
    at: str | None = None  # when it filled (ISO)


async def find_fill(trade_id: str) -> tuple[dict, bool]:
    """A fill by its trade id: the one on show (True), or read from the database (False). 404 if none."""
    fill = next((f for f in paper_trader().fills if f.get("trade_id") == trade_id), None)
    if fill is not None:
        return fill, True
    fill = await asyncio.to_thread(order_store.load_fill, trade_id)
    if fill is None:
        raise HTTPException(404, "No trade with that id")
    return fill, False


def saved(fill: dict, in_memory: bool) -> dict:
    """Save a fill whose hedges by hand changed, and show it."""
    order_store.save([], [fill], bc.broadcaster.instruments())
    if in_memory:
        bc.broadcaster.publish_paper()
    return {"fill": paper_trading.actual(fill)}


@router.post("/trading/fills/{trade_id}/hedge")
async def record_hedge(trade_id: str, request: HedgeRequest, replace: int | None = None) -> dict:
    """Record a hedge done by hand on a live trade whose leg came up short (paper_trading.record_hedge):
    the trade's P/L then counts it, and the auto trader's resting orders go back on that market if a
    failed hedge had stopped them. `replace`: the index of a hedge by hand on that leg to replace
    (an edit). Changes only the record: nothing is sent to the exchanges."""
    if request.platform not in PLATFORMS:
        raise HTTPException(422, f"platform must be one of {', '.join(PLATFORMS)}")
    fill, in_memory = await find_fill(trade_id)
    draft = copy.deepcopy(fill)  # changed here, and kept only if it all goes through
    if replace is not None:
        try:
            paper_trading.remove_hedge(draft, request.platform, replace)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    fee = request.fee
    if fee is None:
        rate = bc.broadcaster.fee_rates(fill["symbol"]).get(request.platform)
        fee = paper_trading.leg_fee(request.platform, request.price, request.quantity, rate)
        if fee is None:
            raise HTTPException(422, f"{request.platform}'s fee rate isn't known: enter the fee")
    try:
        paper_trading.record_hedge(draft, request.platform, request.quantity, request.price, fee, request.fill_id, request.at)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    fill.clear()
    fill.update(draft)
    bc.broadcaster.rester.hand_hedged(fill["symbol"], request.quantity)
    log.warning("Recorded a hedge by hand on trade %s: %s %g at %.4f (fee %.4f)%s", trade_id, request.platform,
                request.quantity, request.price, fee, "" if replace is None else f", replacing hedge {replace + 1}")
    return saved(fill, in_memory)


@router.delete("/trading/fills/{trade_id}/hedge/{platform}/{index}")
async def remove_hedge(trade_id: str, platform: str, index: int) -> dict:
    """Take a hedge recorded by hand off a trade (paper_trading.remove_hedge). The record only."""
    fill, in_memory = await find_fill(trade_id)
    try:
        removed = paper_trading.remove_hedge(fill, platform, index)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    log.warning("Removed a hedge by hand from trade %s: %s %g at %.4f", trade_id, platform, removed["quantity"], removed["price"])
    return saved(fill, in_memory)


class KalshiHedgeRequest(BaseModel):
    kind: str  # "market" (an IOC at the far end of the book) or "limit" (left resting)
    quantity: float  # contracts
    price: float | None = None  # a limit's YES dollars


def kalshi_rate(fill: dict) -> float | None:
    return bc.broadcaster.fee_rates(fill["symbol"]).get("Kalshi")


@router.post("/trading/fills/{trade_id}/kalshi-hedge")
async def send_kalshi_hedge(trade_id: str, request: KalshiHedgeRequest) -> dict:
    """Send a hedge to Kalshi for a live trade whose Kalshi leg came up short (kalshi_hedge.send):
    a real order, at market or a limit left resting. What fills is recorded on the trade as a hedge
    by hand; a resting order is then watched and its fills recorded as they come."""
    async with kalshi_hedge.lock(trade_id):
        fill, in_memory = await find_fill(trade_id)
        try:
            kalshi_hedge.check(fill, request.kind, request.quantity, request.price)
            had = kalshi_hedge.hedged_quantity(fill)
            ticker = bc.broadcaster.instruments().get(fill["symbol"], {}).get("Kalshi")
            order = await kalshi_hedge.send(fill, request.kind, request.quantity, request.price, ticker, kalshi_rate(fill))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        if (more := kalshi_hedge.hedged_quantity(fill) - had) > 1e-9:
            bc.broadcaster.rester.hand_hedged(fill["symbol"], more)
        shown = saved(fill, in_memory)
    if order["status"] in ("resting", "unknown") and order.get("order_id"):
        kalshi_hedge.watch(bc.broadcaster, trade_id)
    return shown | {"order": order}


@router.post("/trading/fills/{trade_id}/kalshi-hedge/check")
async def check_kalshi_hedge(trade_id: str) -> dict:
    """Read a trade's Kalshi hedge order from Kalshi now: record its new fills, and whether it rests."""
    try:
        rests = await kalshi_hedge.step(bc.broadcaster, trade_id)
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, f"Couldn't read it from Kalshi ({common.describe(error)})") from error
    fill, _ = await find_fill(trade_id)
    if rests:
        kalshi_hedge.watch(bc.broadcaster, trade_id)
    return {"fill": paper_trading.actual(fill), "order": (kalshi_hedge.kalshi_leg(fill) or {}).get("kalshi_order")}


@router.delete("/trading/fills/{trade_id}/kalshi-hedge")
async def cancel_kalshi_hedge(trade_id: str) -> dict:
    """Cancel a trade's resting Kalshi hedge order; what it filled stays recorded."""
    async with kalshi_hedge.lock(trade_id):
        fill, in_memory = await find_fill(trade_id)
        had = kalshi_hedge.hedged_quantity(fill)
        try:
            order = await kalshi_hedge.cancel(fill, kalshi_rate(fill))
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
        except httpx.HTTPError as error:
            raise HTTPException(502, f"Cancelled, but its fills couldn't be read ({common.describe(error)}): Check it") from error
        if (more := kalshi_hedge.hedged_quantity(fill) - had) > 1e-9:
            bc.broadcaster.rester.hand_hedged(fill["symbol"], more)
        return saved(fill, in_memory) | {"order": order}


@router.get("/trading/fills/{trade_id}/books")
async def trade_books(trade_id: str) -> dict:
    """A trade's order books as the book tape saved them (trading/book_tape.py): both platforms'
    best levels on every change from a second before it until its Kalshi hedge was answered."""
    paper_trader()
    try:
        found = await asyncio.to_thread(book_tape.load, trade_id)
    except Exception as error:
        raise HTTPException(503, f"Couldn't read the book tape ({error.__class__.__name__})") from error
    if found is None:
        raise HTTPException(404, "No books saved for this trade")
    return found


@router.get("/trading/fills/{trade_id}/replay")
async def trade_replay(trade_id: str) -> dict:
    """A trade replayed from its saved books (trading/book_review.py): both platforms' best bid and
    ask over the capture, the moments to mark, and what the books say went wrong."""
    paper_trader()
    fill, _ = await find_fill(trade_id)
    try:
        capture = await asyncio.to_thread(book_review.capture, trade_id)
        if capture is None:
            raise HTTPException(404, "No books saved for this trade (the book tape keeps trades from Dec 13 on)")
        tops = await asyncio.to_thread(book_review.load_tops, trade_id)
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(503, f"Couldn't read the book tape ({error.__class__.__name__})") from error
    found = book_review.review(fill, capture, tops)
    return {"capture": capture, "review": found, "series": book_review.series(fill, tops),
            "events": book_review.events(fill, found)}


@router.get("/trading/book-reviews")
async def book_reviews(days: int = 30) -> dict:
    """What the books say about every trade the book tape saved in the last `days` days (newest first):
    each one's review (no chart), for the Analytics tab's "Why trades lost"."""
    paper_trader()
    try:
        captures = await asyncio.to_thread(book_review.captures, days)
    except Exception as error:
        raise HTTPException(503, f"Couldn't read the book tape ({error.__class__.__name__})") from error
    shown = {f.get("trade_id"): f for f in paper_trader().fills if f.get("trade_id")}
    reviews, missing = [], 0
    for capture in captures:
        fill = shown.get(capture["trade_id"]) or await asyncio.to_thread(order_store.load_fill, capture["trade_id"])
        if fill is None or fill.get("at") is None:
            missing += 1
            continue
        try:
            reviews.append(await asyncio.to_thread(book_review.REVIEWS.get, fill, capture))
        except Exception:
            log.exception("Couldn't review trade %s's books", capture["trade_id"])
            missing += 1
    return {"reviews": reviews, "captures": len(captures), "missing": missing,
            "causes": {k: {"title": t, "why": w, "fix": f} for k, (t, w, f) in book_review.CAUSES.items()}}


@router.get("/trading/fills/exchanges")
async def exchange_fills(days: float = 7) -> dict:
    """The real accounts' fills over the last few days, read from Kalshi and Polymarket US now
    (local server only), wherever the orders were placed."""
    paper_trader()
    return await bc.broadcaster.exchange_fills(max(0.01, min(days, 90)))


class ExchangeCancelRequest(BaseModel):
    platform: str  # Kalshi or Polymarket
    order_id: str
    market: str | None = None  # its Kalshi ticker (routes the cancel to its shard) or Polymarket US market


@router.post("/trading/orders/exchanges/cancel")
async def cancel_exchange_order(request: ExchangeCancelRequest) -> dict:
    """Cancel one of the real accounts' open orders on its platform."""
    paper_trader()
    if request.platform not in PLATFORMS:
        raise HTTPException(422, f"platform must be one of {', '.join(PLATFORMS)}")
    return await bc.broadcaster.cancel_exchange_order(request.platform, request.order_id, request.market)


@router.get("/trading/auto")
async def auto_trading() -> dict:
    """The auto trader (trading/auto_trader.py): on or off (paper or live, and why it stopped), its
    settings, the markets it trades and its P/L by market, and every market it could trade in the
    instrument groups on (the settings tab). On the
    event loop (async), as picking its markets again can pull resting orders, which sends cancels."""
    paper_trader()
    markets = bc.broadcaster.tradeable()
    bc.broadcaster.auto_select(markets, trade=False)  # with the markets listed now
    return bc.broadcaster.auto.state() | {"markets": [m for m in markets if auto_trader.tradeable_in(bc.broadcaster.options, m)]}


def down_message() -> str:
    return "; ".join(f"{platform} is down ({why})" for platform, why in bc.broadcaster.halted.items()) + \
        ": no new orders until its prices move again"


@router.post("/trading/auto")
async def set_auto_trading(request: LiveRequest) -> dict:  # on the event loop: pulling resting orders starts tasks there
    """Turn the auto trader on or off. It trades live if live trading is on now, else paper, and
    stays that way until switched off."""
    paper_trader()
    auto = bc.broadcaster.auto
    if request.on and bc.broadcaster.halted:
        raise HTTPException(409, down_message())
    if request.on and not auto.on:
        auto.mode = "live" if bc.broadcaster.live_status()["on"] else "paper"
    if not request.on:
        bc.broadcaster.rester.pull_all("the auto trader was switched off")
    auto.on, auto.reason = request.on, None
    if request.on:
        bc.broadcaster.auto_select()
    bc.broadcaster.publish_paper()
    return auto.state()


class AutoSettingsRequest(BaseModel):
    # contracts a trade (whole) and dollars wanted beyond breakeven, for every group without its own (set on
    # the settings tab now); None: as they are
    quantity: float | None = None
    edge: float | None = None
    min_volume: float = 0  # a market's Kalshi volume, at least
    top: int = 25  # the most traded markets, at most
    rank_by: str = "total"  # most traded by Kalshi's total volume, "5m": both platforms' last 5 minutes,
    # "volatility": the most volatile over the last hour, or "manual": just the markets ticked
    manual: list[str] | None = None  # the markets ticked (rank_by "manual"); None: as they are


@router.put("/trading/auto/settings")
async def set_auto_settings(request: AutoSettingsRequest) -> dict:
    """Set the auto trader's settings (for every market it trades), and pick its markets again."""
    paper_trader()
    try:
        current = bc.broadcaster.auto.settings
        settings = auto_trader.check_settings(current.quantity if request.quantity is None else request.quantity,
                                               current.edge if request.edge is None else request.edge,
                                               request.min_volume, request.top, request.rank_by,
                                               current.manual if request.manual is None else request.manual)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        await asyncio.to_thread(auto_trader.save, settings)
    except Exception as error:
        log.exception("Couldn't save the auto trader's settings")
        raise HTTPException(503, "Couldn't save the settings to the database") from error
    if settings.quantity != bc.broadcaster.auto.settings.quantity:
        bc.broadcaster.rester.pull_all("the quantity changed")
    bc.broadcaster.auto.settings = settings
    await bc.broadcaster.record_strategy()
    bc.broadcaster.auto_select()
    bc.broadcaster.publish_paper()
    return bc.broadcaster.auto.state()


# --- the recorder tab (trading/recorder.py): order books saved for backtesting ---

class RecordingRequest(BaseModel):
    kind: str  # "game" or "btc"
    kalshi: str | None = None  # a game's event ticker (or a kalshi.com link), or Bitcoin's group (btc_15m, ...)
    polymarket: str | None = None  # a game's slug (or a polymarket.us link)
    start_at: str | None = None  # ISO time; None: the game's start (a game), or now (Bitcoin)


async def recordings_state() -> dict:
    paper_trader()
    try:
        counts = await asyncio.to_thread(recorder.RECORDER.counts)
    except Exception:
        log.exception("Couldn't count the recordings' rows")
        counts = {}
    return {"recordings": recorder.RECORDER.state(counts), "upcoming": recorder.RECORDER.upcoming(bc.broadcaster),
            "auto": recorder.RECORDER.auto_groups(), "auto_lead_minutes": recorder.AUTO_LEAD_MINUTES}


@router.get("/trading/recordings")
async def list_recordings() -> dict:
    """The recorder tab: each recording, what it's doing, its markets now and the rows saved; and the
    events coming up to record."""
    return await recordings_state()


@router.post("/trading/recordings")
async def add_recording(request: RecordingRequest) -> dict:
    """Record a game's winner markets from its start, or a Bitcoin series market after market."""
    paper_trader()
    try:
        await asyncio.to_thread(recorder.RECORDER.add, request.kind, request.kalshi, request.polymarket,
                                request.start_at, bc.broadcaster)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except Exception as error:
        log.exception("Couldn't save a recording")
        raise HTTPException(503, "Couldn't save the recording to the database") from error
    bc.broadcaster.watch_history()
    return await recordings_state()


class AutoRecordingRequest(BaseModel):
    group: str  # an instrument group of games (football, basketball, hockey, tennis, soccer)
    on: bool


@router.post("/trading/recordings/auto")
async def auto_recording(request: AutoRecordingRequest) -> dict:
    """Record every game of an instrument group automatically (from a little before its start until
    it's over), or stop doing so; recordings under way keep going."""
    paper_trader()
    try:
        await asyncio.to_thread(recorder.RECORDER.set_auto, request.group, request.on)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    except Exception as error:
        log.exception("Couldn't save the automatic recording setting")
        raise HTTPException(503, "Couldn't save that to the database") from error
    bc.broadcaster.watch_history()
    return await recordings_state()


@router.post("/trading/recordings/{recording_id}/stop")
async def stop_recording(recording_id: int) -> dict:
    paper_trader()
    try:
        await asyncio.to_thread(recorder.RECORDER.stop, recording_id)
    except KeyError as error:
        raise HTTPException(404, "No such recording") from error
    except Exception as error:
        log.exception("Couldn't stop a recording")
        raise HTTPException(503, "Couldn't save that it stopped") from error
    bc.broadcaster.watch_history()
    return await recordings_state()


class OutrightRequest(BaseModel):
    symbol: str
    platform: str  # "Kalshi" or "Polymarket"
    action: str  # "buy" or "sell" the contract (its YES)
    quantity: float
    price: float  # dollars, the contract's terms
    trade_id: str | None = None  # sent from this unhedged trade: its hedge if it matches the short leg


@router.get("/trading/outright")
async def outright_orders() -> dict:
    """The outright ladder's orders: the last few days', and any still resting."""
    return {"orders": await asyncio.to_thread(outright.load), "live": bc.broadcaster.live_status()["on"]}


@router.post("/trading/outright")
async def send_outright(request: OutrightRequest) -> dict:
    """Send a limit order on one platform from the ladder or order entry (outright.send): a real order
    with Live trading on, else a paper one. An unhedged trade's hedge has its fills recorded on the trade."""
    if request.trade_id:
        async with kalshi_hedge.lock(request.trade_id):
            return await _send_outright(request)
    return await _send_outright(request)


async def _send_outright(request: OutrightRequest) -> dict:
    try:
        order = await outright.send(bc.broadcaster, request.symbol, request.platform, request.action, request.quantity,
                                    round(request.price, 2), request.trade_id)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    return {"order": order}


async def find_outright(order_id: int) -> dict:
    order = next((o for o in await asyncio.to_thread(outright.load) if o["id"] == order_id), None)
    if order is None:
        raise HTTPException(404, "No outright order with that id (or it's too old)")
    return order


@router.post("/trading/outright/{order_id}/check")
async def check_outright(order_id: int) -> dict:
    """Read an outright order from its platform now: its fills, and whether it rests."""
    order = await find_outright(order_id)
    try:
        return {"order": await outright.sync(bc.broadcaster, order)}
    except (httpx.HTTPError, ValueError) as error:
        raise HTTPException(502, f"Couldn't read it from {order['platform']} ({common.describe(error)})") from error


@router.delete("/trading/outright/{order_id}")
async def cancel_outright(order_id: int) -> dict:
    """Cancel a resting outright order; what it filled stays."""
    order = await find_outright(order_id)
    if order["status"] not in outright.OPEN:
        raise HTTPException(422, f"It isn't resting (it's {order['status']})")
    try:
        return {"order": await outright.cancel(bc.broadcaster, order)}
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
