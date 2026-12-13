"""Paper trading on the spread between Kalshi and Polymarket (prediction markets page, local only).

Each contract on the page has two spread books, one the mirror of the other:

- "Kalshi − Polymarket": buying it buys YES on Kalshi at its ask and sells YES on Polymarket at its
  bid, so its ask is Kalshi's ask minus Polymarket's bid; selling it is the reverse, so its bid is
  Kalshi's bid minus Polymarket's ask.
- "Polymarket − Kalshi": the same with the platforms swapped.

A limit order on a book (buy or sell, a spread price, a number of contracts) fills when the book
reaches it: a buy when the book's ask is at or below the limit, a sell when its bid is at or above
it. With both platforms' order book depth it walks the book: each step pairs one platform's level
with the other's for as many contracts as both have left there (see spread_steps), and each step
that's within the limit is a fill at its own prices. Without depth, only the best prices count. Nothing is sent to either
platform: both legs are recorded as filling at the quoted prices at once. (Real orders would have
to handle one leg filling without the other: the plan is to send the second leg at once with a
worst acceptable price, and stop and alert if it can't fill within it.)

Each fill records both legs' prices and estimated taker fees (rate x price x (1 - price) per
contract, Kalshi's rounded up to a hundredth of a cent as on the page), and its P/L: the two legs
are YES on the same outcome, one bought and one sold, so whatever happens they cancel out at
settlement and what's left is the sell price minus the buy price, less fees. Each platform has a
paper account: a starting balance, cash after each leg (selling YES you don't hold buys NO at
1 - price), fees paid, and the contracts held (YES above zero, NO below).

Orders and fills are kept in memory, and saved to the database (trading/order_store.py), which they're
read back from when the server starts (see restore). An order placed with live trading on is a
live order: each of its fills also sends both legs to the platforms (trading/live_orders.py). Only on a
local server: never on Render, where anyone could place orders.
"""

import itertools
import math
import os
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

BOOKS = {"Kalshi-Polymarket": ("Kalshi", "Polymarket"), "Polymarket-Kalshi": ("Polymarket", "Kalshi")}
SIDES = ("buy", "sell")
MAX_ORDERS = 200  # open and finished orders kept; the oldest finished ones go first
MAX_FILLS = 500
STARTING_BALANCE = 1000.0  # each platform's paper account, in dollars


def enabled() -> bool:
    """On a local server (Render sets RENDER), or on the live site with TRADING_PAGE=live and signing
    in set up (app/auth.py: every trading route then needs it)."""
    if not os.environ.get("RENDER"):
        return True
    from app import auth

    return trading_page() and auth.configured()


def trading_page() -> bool:
    """TRADING_PAGE=live: the trading screen on the live site, behind signing in."""
    return os.environ.get("TRADING_PAGE", "").strip().lower() == "live"


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def leg_fee(platform: str, price: float, quantity: float, rate: float | None) -> float | None:
    """A leg's estimated taker fee in dollars, or None if the platform's rate isn't known."""
    if rate is None:
        return None
    per_contract = rate * price * (1 - price)
    if platform == "Kalshi":  # rounded up to a hundredth of a cent a contract
        per_contract = math.ceil(per_contract * 10_000 - 1e-6) / 10_000
    elif platform == "Polymarket":  # Polymarket US: each fill's fee to the cent, half to even
        return round(round(per_contract * quantity, 6), 2)
    return round(per_contract * quantity, 6)


def when(iso: str) -> datetime:
    """An ISO time (with Z or an offset) as a datetime, to put fills and settlements in order."""
    return datetime.fromisoformat(iso.replace("Z", "+00:00"))


ANSWER_PENDING = (None, "paper", "sending")


# A live leg's outcomes that left contracts unhedged: a hedge done by hand can be recorded on them.
SHORT = ("unfilled", "partial", "failed", "not_sent", "unknown")


def record_hedge(fill: dict, platform: str, quantity: float, price: float, fee: float, fill_id: str | None = None,
                 at: str | None = None) -> dict:
    """Record on a live fill a hedge done by hand on the platform whose leg came up short: its
    contracts, YES price and fee taken into the leg's (its quantity, average price and fee, and
    "filled" once it has them all), the same way a market hedge is, and kept in the leg's
    "manual_hedges". Returns the leg. Raises ValueError if it can't be recorded."""
    if not fill.get("live"):
        raise ValueError("only a live trade can have a hedge recorded")
    leg = next((leg for leg in fill["legs"] if leg["platform"] == platform), None)
    if leg is None:
        raise ValueError(f"this trade has no {platform} leg")
    if leg.get("status") not in SHORT:
        raise ValueError(f"its {platform} leg isn't short (it's {leg.get('status')})")
    if fill_id and any(h.get("fill_id") == fill_id for f_leg in fill["legs"] for h in f_leg.get("manual_hedges", [])):
        raise ValueError("that exchange fill is already recorded on this trade")
    got = float(leg.get("quantity") or 0.0) if leg.get("status") == "partial" else 0.0
    missing = round(float(fill["quantity"]) - got, 6)
    if not 0 < quantity <= missing + 1e-9:
        raise ValueError(f"the contracts must be above 0 and at most the {missing:g} missing")
    if not 0 < price < 1:
        raise ValueError("the price must be between 0 and 1 dollars (YES)")
    if fee < 0:
        raise ValueError("the fee can't be below 0")
    if "hand_base" not in leg:  # the leg as the platform left it: what removing every hedge by hand goes back to
        leg["hand_base"] = {k: leg.get(k) for k in ("status", "quantity", "price", "fee", "message")}
    total = round(got + quantity, 6)
    leg["price"] = round((leg["price"] * got + price * quantity) / total, 6) if got else round(price, 6)
    leg["fee"] = round((float(leg.get("fee") or 0.0) if got else 0.0) + fee, 6)
    leg["quantity"] = total
    leg["status"] = "filled" if total >= float(fill["quantity"]) - 1e-9 else "partial"
    leg.setdefault("manual_hedges", []).append(
        {"quantity": quantity, "price": round(price, 6), "fee": round(fee, 6), "fill_id": fill_id, "at": at,
         "recorded_at": datetime.now(timezone.utc).isoformat()})
    note = f"hedged by hand: {quantity:g} at {price:.2f}"
    leg["message"] = f"{leg['message']} · {note}" if leg.get("message") else note
    return leg


def remove_hedge(fill: dict, platform: str, index: int) -> dict:
    """Take a hedge recorded by hand (record_hedge) off a live fill's leg: the leg goes back to what
    the platform left it, and the other hedges by hand are taken in again. Returns the one removed.
    Raises ValueError if there's none at `index`."""
    leg = next((leg for leg in fill["legs"] if leg["platform"] == platform), None)
    hedges = (leg or {}).get("manual_hedges") or []
    if not 0 <= index < len(hedges):
        raise ValueError(f"no hedge by hand {index + 1} on this trade's {platform} leg")
    removed = hedges[index]
    keep = hedges[:index] + hedges[index + 1:]
    base = leg.get("hand_base") or {  # recorded before the base was kept: the platform filled none
        "status": "unfilled", "quantity": 0.0, "price": leg["price"], "fee": 0.0,
        "message": (leg.get("message") or "").split(" · hedged by hand")[0] or None}
    leg.update(base)
    leg.pop("manual_hedges", None)
    leg.pop("hand_base", None)
    for h in keep:
        record_hedge(fill, platform, h["quantity"], h["price"], h["fee"], h.get("fill_id"), h.get("at"))
        # when it was recorded, and for a hedge sent to Kalshi from the Trades tab its order (kalshi_hedge)
        leg["manual_hedges"][-1] |= {k: h[k] for k in ("recorded_at", "order_id", "sent") if k in h}
    return removed


def answered(fill: dict) -> bool:
    """A live fill whose legs the platforms have answered."""
    return bool(fill.get("live")) and all(leg.get("status") not in ANSWER_PENDING for leg in fill["legs"])


LEG_FILLED = ("filled", "partial")


def open_position(fill: dict) -> bool:
    """Whether one of a fill's legs filled contracts beyond those both filled (an open position,
    which the Trades tab marks at today's prices)."""
    if fill.get("settlement") or not fill.get("legs"):
        return False
    real = actual(fill)
    for leg in fill["legs"]:
        status = leg.get("status")
        if status == "sending":
            return False
        if not status or status == "paper":
            got = float(leg["quantity"]) if leg.get("quantity") is not None else float(fill["quantity"])
        else:
            got = float(leg.get("quantity") or 0.0) if status in LEG_FILLED else 0.0
        if got - float(real["quantity"]) > 1e-9:
            return True
    return False


def actual(fill: dict) -> dict:
    """What a fill really traded. A paper fill, or a live one not answered yet: itself.

    An answered live fill: the contracts both platforms filled, and its P/L worked out from what
    the legs really filled at (each platform's average price, after any market hedge), not the paper
    book's prices when it matched: gross is (sold - bought) on the hedged contracts; fees are what
    each platform charged on what it filled (contracts one platform filled beyond the other are an
    open position, not P/L, but their fees were paid). The paper figures are kept as expected_*.
    Each leg keeps its own quantity, so a one-sided fill still shows the contracts it left held.

    A paper resting order's fill whose hedge didn't fill (a leg "unfilled" or "partial") is scaled
    to the contracts both filled."""
    if answered(fill) and fill["quantity"]:
        def got(leg: dict) -> float:
            return float(leg.get("quantity") or 0.0) if leg.get("status") in LEG_FILLED else 0.0
        hedged = min(got(leg) for leg in fill["legs"])
        bought = next((leg["price"] for leg in fill["legs"] if leg["action"] == "buy"), 0.0)
        sold = next((leg["price"] for leg in fill["legs"] if leg["action"] == "sell"), 0.0)
        legs = [{**leg, "fee": round(leg["fee"], 6) if got(leg) and leg.get("fee") is not None else 0.0 if not got(leg) else None}
                for leg in fill["legs"]]
        fees = round(sum(leg["fee"] or 0.0 for leg in legs), 6)
        gross = round((sold - bought) * hedged, 6)
        return {**fill, "quantity": hedged, "matched_quantity": fill["quantity"], "legs": legs,
                "gross_pnl": gross, "fees": fees, "net_pnl": round(gross - fees, 6),
                "fees_known": all(leg["fee"] is not None for leg in legs),
                "expected_gross_pnl": fill["gross_pnl"], "expected_net_pnl": fill["net_pnl"]}
    one_sided_paper = not fill.get("live") and fill.get("resting") and any(leg.get("status") in ("unfilled", "partial") for leg in fill["legs"])
    if not one_sided_paper or not fill["quantity"]:
        return fill
    def filled(leg: dict) -> float:  # a paper leg read back from the database has no quantity: all of it
        if leg.get("quantity") is not None:
            return float(leg["quantity"])
        return float(fill["quantity"]) if leg.get("status") == "paper" else 0.0
    hedged = min(filled(leg) for leg in fill["legs"])
    share = hedged / fill["quantity"]
    legs = [{**leg, "fee": None if leg.get("fee") is None else round(leg["fee"] * filled(leg) / fill["quantity"], 6)}
            for leg in fill["legs"]]
    return {**fill, "quantity": hedged, "matched_quantity": fill["quantity"], "legs": legs,
            "gross_pnl": round(fill["gross_pnl"] * share, 6), "fees": round(sum(leg["fee"] or 0.0 for leg in legs), 6),
            "net_pnl": round(fill["gross_pnl"] * share - sum(leg["fee"] or 0.0 for leg in legs), 6)}


@dataclass
class Account:
    """A platform's paper account."""

    start: float = STARTING_BALANCE
    cash: float = STARTING_BALANCE
    fees: float = 0.0
    positions: dict[str, float] = field(default_factory=dict)  # symbol -> YES contracts (below zero: NO)

    def trade(self, symbol: str, action: str, price: float, quantity: float, fee: float) -> None:
        """Buy or sell YES. Buying closes NO first (selling it at 1 - price), then buys YES at price;
        selling closes YES first (at price), then buys NO at 1 - price."""
        held = self.positions.get(symbol, 0.0)
        if action == "buy":
            closing = min(quantity, max(-held, 0.0))
            self.cash += closing * (1 - price) - (quantity - closing) * price
            held += quantity
        else:
            closing = min(quantity, max(held, 0.0))
            self.cash += closing * price - (quantity - closing) * (1 - price)
            held -= quantity
        self.cash -= fee
        self.fees += fee
        if abs(held) < 1e-9:
            self.positions.pop(symbol, None)
        else:
            self.positions[symbol] = held

    def settle(self, symbol: str, value: float) -> float | None:
        """The market has finished: close what's held of it at its result (value: what a YES pays,
        1 or 0; a NO pays 1 - value). Returns the YES contracts that were held (below zero: NO), or
        None if none were."""
        held = self.positions.pop(symbol, None)
        if held is None:
            return None
        self.cash = round(self.cash + (held * value if held > 0 else -held * (1 - value)), 6)
        return held


def platform_quotes(snapshot: dict) -> dict[str, dict]:
    """platform -> {bid, bid_quantity, ask, ask_quantity} as numbers (None where missing)."""
    return {q["exchange"]: {k: number(q.get(k)) for k in ("bid", "bid_quantity", "ask", "ask_quantity")}
            for q in snapshot.get("exchanges", [])}


def spread_book(snapshot: dict, book: str) -> dict:
    """A spread book's bid and ask (dollars, can be below zero) with the contracts each side offers;
    None for a side either platform has nothing on."""
    first, second = BOOKS[book]
    quotes = platform_quotes(snapshot)
    a, b = quotes.get(first, {}), quotes.get(second, {})

    def side(price_a, size_a, price_b, size_b) -> tuple[float | None, float | None]:
        if None in (price_a, size_a, price_b, size_b):
            return None, None
        return round(price_a - price_b, 6), min(size_a, size_b)

    bid, bid_quantity = side(a.get("bid"), a.get("bid_quantity"), b.get("ask"), b.get("ask_quantity"))
    ask, ask_quantity = side(a.get("ask"), a.get("ask_quantity"), b.get("bid"), b.get("bid_quantity"))
    return {"bid": bid, "bid_quantity": bid_quantity, "ask": ask, "ask_quantity": ask_quantity}


Level = tuple[float, float]  # (price, quantity)


def spread_steps(take: list[Level], hit: list[Level]) -> list[tuple[float, float, float, float]]:
    """Walk two platforms' books for one side of a spread book: `take` is the levels bought or sold
    on the first platform, best first, `hit` the other platform's opposite side, best first. Each
    step is (spread price, contracts, first platform's price, second's), for as many contracts as
    both levels have left. Buying the spread (first's asks, second's bids) gets dearer step by step;
    selling it (first's bids, second's asks) gets cheaper."""
    steps, i, j = [], 0, 0
    left_a = take[0][1] if take else 0.0
    left_b = hit[0][1] if hit else 0.0
    while i < len(take) and j < len(hit):
        quantity = min(left_a, left_b)
        if quantity > 0:
            steps.append((round(take[i][0] - hit[j][0], 6), quantity, take[i][0], hit[j][0]))
        left_a -= quantity
        left_b -= quantity
        if left_a <= 1e-9:
            i += 1
            left_a = take[i][1] if i < len(take) else 0.0
        if left_b <= 1e-9:
            j += 1
            left_b = hit[j][1] if j < len(hit) else 0.0
    return steps


def top_depth(snapshot: dict) -> dict[str, dict[str, list[Level]]]:
    """Each platform's best bid and ask from a snapshot, shaped like order book depth."""
    depth = {}
    for platform, q in platform_quotes(snapshot).items():
        depth[platform] = {
            "bids": [(q["bid"], q["bid_quantity"])] if None not in (q["bid"], q["bid_quantity"]) else [],
            "asks": [(q["ask"], q["ask_quantity"])] if None not in (q["ask"], q["ask_quantity"]) else [],
        }
    return depth


def touch(snapshot: dict | None, book: str, side: str) -> float | None:
    """A spread book's best price to trade against from a snapshot: its ask for a buy, its bid for
    a sell (None without one)."""
    if not snapshot or book not in BOOKS:
        return None
    steps = book_steps(top_depth(snapshot), book)["ask" if side == "buy" else "bid"]
    return round(steps[0][0], 4) if steps else None


def book_steps(depth: dict[str, dict[str, list[Level]]], book: str) -> dict[str, list]:
    """A spread book's steps on each side from both platforms' depth: "ask" (buying it) and "bid"."""
    first, second = BOOKS[book]
    a, b = depth.get(first, {}), depth.get(second, {})
    return {"ask": spread_steps(a.get("asks", []), b.get("bids", [])),
            "bid": spread_steps(a.get("bids", []), b.get("asks", []))}


def ladder(steps: list, count: int) -> list[Level]:
    """Steps merged into price levels (the same spread price from different pairs adds up), best
    first, at most `count`."""
    levels: list[list[float]] = []
    for price, quantity, *_ in steps:
        price = round(price, 4)
        if levels and levels[-1][0] == price:
            levels[-1][1] += quantity
        elif len(levels) == count:
            break
        else:
            levels.append([price, quantity])
    return [(p, round(q, 2)) for p, q in levels]


def spread_ladders(depth: dict[str, dict[str, list[Level]]], count: int = 20) -> dict[str, dict[str, list[Level]]]:
    """Both spread books' best `count` bids and asks, from both platforms' depth."""
    return {name: {side: ladder(steps, count) for side, steps in (("bids", s["bid"]), ("asks", s["ask"]))}
            for name, s in ((name, book_steps(depth, name)) for name in BOOKS)}


@dataclass
class Order:
    id: int  # the client order id (from the database when there is one, so it carries on across restarts)
    symbol: str
    book: str
    side: str
    price: float  # the limit: the most to pay for the spread (buy) or the least to sell it for
    quantity: float
    filled: float = 0.0
    status: str = "open"  # open, filled or cancelled
    placed: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    live: bool = False  # its fills send real orders to both platforms
    ticker: str | None = None  # its game's Kalshi market: it only fills on that game's prices
    reason: str | None = None  # why it was cancelled: "user" or "game over"
    arrival: float | None = None  # its book's best price to trade against when placed (ask for a buy, bid for a sell)
    # A reload order: only `clip` contracts work at a time; once a clip has filled (and, live, both
    # platforms have filled every leg of it), the next clip goes up at the same limit, until
    # `quantity` (the most to trade) has filled. None: all of it works at once.
    clip: float | None = None
    waiting: bool = False  # a live clip has filled: the next waits for its legs to be confirmed
    unconfirmed: int = 0  # live fills of it whose legs haven't been answered yet
    auto: bool = False  # placed by the auto trader (trading/auto_trader.py)
    delay_ms: int | None = None  # a paper order the page held back this long first, simulating latency
    strategy: int | None = None  # the settings it was placed under (trading_strategies; see order_store.strategy_id)
    group: str | None = None  # its market's instrument group (auto_trader.INSTRUMENT_GROUPS; see order_store.groups)

    def working(self) -> float:
        """How much of it is working now (what can fill, and what holds money)."""
        left = self.quantity - self.filled
        if self.status != "open" or left <= 1e-9:
            return 0.0
        if not self.clip:
            return left
        if self.waiting:
            return 0.0
        done = self.filled - self.clip * int((self.filled + 1e-9) // self.clip)  # of the clip working now
        return round(min(left, self.clip - done), 6)


def check(book: str, side: str, price: float, quantity: float, clip: float | None = None, whole: bool = True) -> None:
    """Raise ValueError if an order couldn't be placed. `whole`: the quantity must be whole contracts
    (an order sent); not for one recording what an exchange filled, which can be a fraction (2.14)."""
    if book not in BOOKS:
        raise ValueError(f"book must be one of {', '.join(BOOKS)}")
    if side not in SIDES:
        raise ValueError("side must be buy or sell")
    if not -1 <= price <= 1:
        raise ValueError("price must be between -1 and 1 dollars")
    if quantity <= 0:
        raise ValueError("quantity must be above 0")
    if whole and quantity != int(quantity):
        raise ValueError("quantity must be a whole number of contracts")
    if clip is not None and not 0 < clip <= quantity:
        raise ValueError("clip must be above 0 and at most the quantity")
    if clip is not None and clip != int(clip):
        raise ValueError("clip must be a whole number of contracts")


class PaperTrader:
    """Paper orders on the spread books, matched against each new snapshot."""

    def __init__(self) -> None:
        self.orders: list[Order] = []
        self._open: list[Order] = []  # the orders that were open when last seen: has_open checks only these
        self.fills: list[dict] = []
        self.accounts = {name: Account() for name in BOOKS["Kalshi-Polymarket"]}
        self.total_pnl = 0.0  # net P/L of every fill so far
        # Money added to (or taken from) the paper accounts since the last reset: {platform, amount}
        self.adjustments: list[dict] = []
        # Finished markets' positions closed at their result: {symbol, ticker, value, at, contracts}
        self.settlements: list[dict] = []
        self.tickers: dict[str, str] = {}  # contract -> the Kalshi market of its latest fill
        self._ids = itertools.count(1)

    def place(self, symbol: str, book: str, side: str, price: float, quantity: float, order_id: int | None = None,
              live: bool = False, ticker: str | None = None, arrival: float | None = None,
              clip: float | None = None, auto: bool = False, delay_ms: int | None = None, whole: bool = True) -> Order:
        """A new open order, numbered `order_id` (see order_store.order_ids) or else the next
        number this trader counts itself. With `clip`, a reload order (see Order.clip)."""
        clip = None if clip is None or clip >= quantity else clip
        check(book, side, price, quantity, clip, whole)
        order = Order(order_id if order_id is not None else next(self._ids), symbol, book, side, round(price, 4), quantity,
                      live=live, ticker=ticker, arrival=None if arrival is None else round(arrival, 4), clip=clip, auto=auto,
                      delay_ms=None if live else delay_ms)
        self.orders.append(order)
        self._open.append(order)
        self._trim()
        return order

    def cancel(self, order_id: int, reason: str = "user") -> Order | None:
        order = next((o for o in self.orders if o.id == order_id and o.status == "open"), None)
        if order:
            order.status, order.reason = "cancelled", reason
        return order

    def cancel_many(self, order_ids: list[int], reason: str = "user") -> list[Order]:
        """Cancel these orders (those still open; the rest are skipped). Returns the cancelled ones."""
        wanted = set(order_ids)
        cancelled = [o for o in self.open_orders() if o.id in wanted]
        for order in cancelled:
            order.status, order.reason = "cancelled", reason
        return cancelled

    def cancel_all(self, reason: str = "user", symbol: str | None = None, ticker: str | None = None) -> list[Order]:
        """Cancel every open order (or just a symbol's, or a Kalshi market's). Returns them."""
        cancelled = [o for o in self.open_orders()
                     if (symbol is None or o.symbol == symbol) and (ticker is None or o.ticker == ticker)]
        for order in cancelled:
            order.status, order.reason = "cancelled", reason
        return cancelled

    def cancel_game(self, symbol: str, ticker: str | None = None) -> list[Order]:
        """Cancel the open orders on a game that's over: its symbol's orders for that game's market
        (and any with no market recorded). Returns them."""
        ended = [o for o in self.open_orders() if o.symbol == symbol and (ticker is None or o.ticker in (None, ticker))]
        for order in ended:
            order.status, order.reason = "cancelled", "game over"
        return ended

    def open_orders(self) -> list[Order]:
        return [o for o in self.orders if o.status == "open"]

    def has_open(self, symbol: str) -> bool:
        """Whether a contract has an open order: checked on every price, so over the open orders alone."""
        if any(o.status != "open" for o in self._open):
            self._open = [o for o in self._open if o.status == "open"]
        return any(o.symbol == symbol for o in self._open)

    def holds(self, symbol: str) -> bool:
        """Whether any account still holds contracts of it (filled and not closed out)."""
        return any(symbol in account.positions for account in self.accounts.values())

    def needs_prices(self, symbol: str) -> bool:
        """Whether a contract has to keep streaming: it has open orders (to fill them) or contracts
        still held (to value them)."""
        return self.has_open(symbol) or self.holds(symbol)

    def priced_markets(self) -> list[tuple[str, str | None]]:
        """Each contract that needs prices (see needs_prices), with its Kalshi market: from its open
        orders, or else the latest order of it that has one."""
        markets: dict[str, str | None] = {}
        for order in self.open_orders():
            markets.setdefault(order.symbol, order.ticker)
        held = {symbol for account in self.accounts.values() for symbol in account.positions}
        for order in reversed(self.orders):
            if order.symbol in held and not markets.get(order.symbol):
                markets[order.symbol] = order.ticker
        return list(markets.items())

    def restore(self, orders: list[Order], fills: list[dict], adjustments: list[dict] | None = None,
                settlements: list[dict] | None = None) -> None:
        """Start from saved orders and fills (oldest first; see order_store.load) and settlements:
        the accounts and total P/L are what every fill (and settlement) made of them. Orders
        placed since are kept too."""
        known = {o.id for o in orders}
        self.orders = orders + [o for o in self.orders if o.id not in known]
        self._open = [o for o in self.orders if o.status == "open"]
        seen = {f["trade_id"] for f in fills}
        newer = [f for f in self.fills if f["trade_id"] not in seen]
        if adjustments is not None:
            self.adjustments = list(adjustments)
        if settlements is not None:
            self.settlements = list(settlements)
        self._replay(fills + newer)
        self._ids = itertools.count(max((o.id for o in self.orders), default=0) + 1)
        self._trim()

    def _replay(self, fills: list[dict]) -> None:
        """Rebuild the accounts and total P/L from these fills (oldest first) and the settlements,
        each in its turn, and keep them."""
        self.accounts = {name: Account() for name in BOOKS["Kalshi-Polymarket"]}
        for adjustment in self.adjustments:
            self._apply(adjustment["platform"], adjustment["amount"])
        self.total_pnl = 0.0
        self.tickers = {}
        settlements = sorted(self.settlements, key=lambda s: when(s["at"]))
        for fill in fills:
            while settlements and when(settlements[0]["at"]) < when(fill["at"]):  # at the same time: after it
                self._settle_accounts(settlements.pop(0))
            if fill.get("ticker"):
                self.tickers[fill["symbol"]] = fill["ticker"]
            for leg in fill["legs"]:
                self.accounts[leg["platform"]].trade(fill["symbol"], leg["action"], leg["price"], fill["quantity"], leg["fee"] or 0.0)
            self.total_pnl = round(self.total_pnl + fill["net_pnl"], 6)
            fill["total_pnl"] = self.total_pnl
        for settlement in settlements:
            self._settle_accounts(settlement)
        self.fills = fills[-MAX_FILLS:]

    def _settle_accounts(self, settlement: dict) -> dict[str, float]:
        """Close every account's position in a settled contract at its result: the YES contracts
        each held (below zero: NO)."""
        held = {}
        for name, account in self.accounts.items():
            contracts = account.settle(settlement["symbol"], settlement["value"])
            if contracts is not None:
                held[name] = round(contracts, 6)
        return held

    def held_markets(self) -> dict[str, str]:
        """Each contract still held, by the Kalshi market of its latest fill: ticker -> symbol."""
        held = {symbol for account in self.accounts.values() for symbol in account.positions}
        return {ticker: symbol for symbol, ticker in self.tickers.items() if symbol in held}

    def settle(self, symbol: str, ticker: str, value: float) -> dict | None:
        """A held contract's market has finished (value: what a YES paid, 1 or 0): close every
        position in it at that, and note it. Returns the settlement, or None if nothing was held."""
        if not self.holds(symbol):
            return None
        settlement = {"symbol": symbol, "ticker": ticker, "value": float(value),
                      "at": datetime.now(timezone.utc).isoformat()}
        settlement["contracts"] = self._settle_accounts(settlement)
        self.settlements.append(settlement)
        return settlement

    def reset(self) -> list[Order]:
        """Start paper trading afresh: cancel the open paper orders (reason "reset") and forget the
        paper fills, so the accounts are back to their starting balances (plus whatever live fills
        made of them). Live orders and fills are left alone. Returns the cancelled orders."""
        cancelled = [o for o in self.open_orders() if not o.live]
        for order in cancelled:
            order.status, order.reason = "cancelled", "reset"
        self.adjustments = []
        self.settlements = []  # anything still held that has finished is settled again
        self._replay([f for f in self.fills if f.get("live")])
        return cancelled

    def _apply(self, platform: str, amount: float) -> None:
        account = self.accounts[platform]
        account.start = round(account.start + amount, 6)
        account.cash = round(account.cash + amount, 6)

    def adjust(self, platform: str, amount: float) -> dict:
        """Add money to a platform's paper account (or take it out, below zero). It moves the
        starting balance as well as the cash, so it isn't counted as profit or loss. Can't take out
        more cash than the account has."""
        if platform not in self.accounts:
            raise ValueError(f"no {platform} account")
        amount = round(float(amount), 2)
        if not amount:
            raise ValueError("amount must not be zero")
        if self.accounts[platform].cash + amount < 0:
            raise ValueError(f"{platform}'s paper account has ${self.accounts[platform].cash:.2f}: can't take out ${-amount:.2f}")
        adjustment = {"platform": platform, "amount": amount}
        self.adjustments.append(adjustment)
        self._apply(platform, amount)
        return adjustment

    def amend(self, order_id: int, price: float) -> Order | None:
        """Move an open order to a new limit (dollars). None if there's no such open order."""
        if not -1 <= price <= 1:
            raise ValueError("price must be between -1 and 1 dollars")
        order = next((o for o in self.orders if o.id == order_id and o.status == "open"), None)
        if order:
            order.price = round(price, 4)
        return order

    def confirmed(self, fill: dict) -> Order | None:
        """A live fill's legs have been answered. For a reload order: if every leg filled in full,
        the next clip can go up once the clip's other fills are in too; if not, the rest of the
        order is cancelled ("leg not filled"), so it doesn't keep trading on a broken hedge.
        Returns the order if that cancelled it."""
        order = self.order(fill["order_id"])
        if not order or not order.clip:
            return None
        order.unconfirmed = max(0, order.unconfirmed - 1)
        if order.status == "open" and any(leg.get("status") != "filled" for leg in fill["legs"]):
            order.status, order.reason, order.waiting = "cancelled", "leg not filled", False
            return order
        if order.unconfirmed == 0:
            order.waiting = False
        return None

    def order(self, order_id: int) -> Order | None:
        return next((o for o in self.orders if o.id == order_id), None)

    def match(self, snapshot: dict, rates: dict[str, float | None] | None = None,
              depth: dict[str, dict[str, list[Level]]] | None = None, ticker: str | None = None) -> list[dict]:
        """Fill the symbol's open orders that its spread books reach, oldest first, walking both
        platforms' `depth` when given (otherwise the snapshot's best prices). `rates` is each
        platform's taker fee rate for this contract; `ticker` its game's Kalshi market (orders for
        another game with the same symbol don't fill). Returns the new fills."""
        symbol = snapshot.get("symbol")
        new: list[dict] = []
        depth = depth or top_depth(snapshot)
        books = {name: book_steps(depth, name) for name in BOOKS}
        left = {name: {side: [list(step) for step in steps] for side, steps in b.items()} for name, b in books.items()}
        for order in self.orders:
            if order.symbol != symbol or order.status != "open":
                continue
            if ticker and order.ticker and order.ticker != ticker:
                continue  # the same team's other game
            take = "ask" if order.side == "buy" else "bid"
            for step in left[order.book][take]:
                price, offered, first_price, second_price = step
                reached = price <= order.price + 1e-9 if order.side == "buy" else price >= order.price - 1e-9
                if not reached:
                    break  # steps only get worse from here
                working = order.working()
                if working <= 1e-9:
                    break  # a reload order between clips
                # Whole contracts only: the platforms' books can show part-contracts (Polymarket US
                # sizes like 12.37), but an order trades whole ones. (min with `working` lets an old
                # order's part-contract remainder, from before this, still finish.)
                quantity = min(working, math.floor(offered + 1e-9))
                if quantity <= 1e-9:
                    continue
                step[1] -= quantity  # what one order takes isn't there for the next
                order.filled = round(order.filled + quantity, 6)
                if order.live:
                    order.unconfirmed += 1
                new.append(self._fill(order, price, quantity, first_price, second_price, rates or {}, depth))
                if order.filled >= order.quantity - 1e-9:
                    order.status = "filled"
                    break
                if order.clip and quantity >= working - 1e-9:
                    # its clip has filled: the next goes up on the next prices (live: once its legs are in)
                    order.waiting = order.live
                    break
        self.fills += new
        del self.fills[:-MAX_FILLS]
        return new

    def _fill(self, order: Order, price: float, quantity: float, first_price: float, second_price: float,
              rates: dict, depth: dict | None = None) -> dict:
        """Record a fill: buying the spread buys the first platform at its ask and sells the second
        at its bid; selling it is the reverse. Each leg also keeps its platform's best price on the
        side it trades against when it filled (best ask for a buy, best bid for a sell, and its
        size), and the account's position in the contract after it."""
        first, second = BOOKS[order.book]
        first_action, second_action = ("buy", "sell") if order.side == "buy" else ("sell", "buy")
        status = "sending" if order.live else "paper"
        legs = [{"platform": first, "action": first_action, "price": first_price, "status": status},
                {"platform": second, "action": second_action, "price": second_price, "status": status}]
        for leg in legs:
            side = (depth or {}).get(leg["platform"], {}).get("asks" if leg["action"] == "buy" else "bids") or []
            leg["best_price"], leg["best_quantity"] = side[0] if side else (None, None)
            leg["fee"] = leg_fee(leg["platform"], leg["price"], quantity, rates.get(leg["platform"]))
            account = self.accounts[leg["platform"]]
            account.trade(order.symbol, leg["action"], leg["price"], quantity, leg["fee"] or 0.0)
            leg["position"] = round(account.positions.get(order.symbol, 0.0), 6)
        if order.ticker:
            self.tickers[order.symbol] = order.ticker
        bought = next(leg["price"] for leg in legs if leg["action"] == "buy")
        sold = next(leg["price"] for leg in legs if leg["action"] == "sell")
        fees = sum(leg["fee"] or 0.0 for leg in legs)
        gross = round((sold - bought) * quantity, 6)
        net = round(gross - fees, 6)
        self.total_pnl = round(self.total_pnl + net, 6)
        return {"order_id": order.id, "client_order_id": order.id, "trade_id": str(uuid.uuid4()), "live": order.live,
                "symbol": order.symbol, "book": order.book, "side": order.side,
                "price": price, "quantity": quantity, "limit": order.price, "arrival": order.arrival,
                "placed": order.placed, "auto": order.auto, "delay_ms": order.delay_ms, "ticker": order.ticker, "legs": legs, "fees": round(fees, 6),
                "fees_known": all(leg["fee"] is not None for leg in legs),
                "gross_pnl": gross, "net_pnl": net, "total_pnl": self.total_pnl,
                "at": datetime.now(timezone.utc).isoformat()}

    def rest_fill(self, order: Order, polymarket_action: str, polymarket_price: float, kalshi_price: float,
                  quantity: float, rates: dict, hedged: float | None = None, polymarket_order_id: str | None = None,
                  depth: dict | None = None) -> dict:
        """A resting Polymarket order's fill (trading/resting.py) and its Kalshi hedge, recorded as a
        fill of `order` (a spread order made for it, marked filled here). Polymarket's leg is a
        maker's: no fee. Live: Polymarket's leg has filled and Kalshi's is "sending" until its hedge
        is answered (hedge_answered). Paper: `hedged` contracts of the hedge filled at kalshi_price
        (all of them if None)."""
        kalshi_action = "sell" if polymarket_action == "buy" else "buy"
        hedged = quantity if hedged is None else hedged
        order.filled, order.status = quantity, "filled"
        if order.live:
            k_status, p_status, k_quantity = "sending", "filled", quantity
        else:
            k_status = "paper" if hedged >= quantity - 1e-9 else "partial" if hedged > 0 else "unfilled"
            p_status, k_quantity = "paper", hedged
        legs = [{"platform": "Kalshi", "action": kalshi_action, "price": kalshi_price, "status": k_status,
                 "quantity": k_quantity, "fee": leg_fee("Kalshi", kalshi_price, quantity, rates.get("Kalshi"))},  # for all of it, as actual() scales
                {"platform": "Polymarket", "action": polymarket_action, "price": polymarket_price, "status": p_status,
                 "quantity": quantity, "fee": 0.0, "maker": True, "exchange_order_id": polymarket_order_id}]
        for leg in legs:
            side = (depth or {}).get(leg["platform"], {}).get("asks" if leg["action"] == "buy" else "bids") or []
            leg["best_price"], leg["best_quantity"] = side[0] if side else (None, None)
            account = self.accounts[leg["platform"]]
            if leg["quantity"]:
                account.trade(order.symbol, leg["action"], leg["price"], leg["quantity"],
                              (leg["fee"] or 0.0) * leg["quantity"] / quantity)
            leg["position"] = round(account.positions.get(order.symbol, 0.0), 6)
        if order.ticker:
            self.tickers[order.symbol] = order.ticker
        bought = next(leg["price"] for leg in legs if leg["action"] == "buy")
        sold = next(leg["price"] for leg in legs if leg["action"] == "sell")
        fees = sum(leg["fee"] or 0.0 for leg in legs)
        gross = round((sold - bought) * quantity, 6)
        net = round(gross - fees, 6)
        self.total_pnl = round(self.total_pnl + net, 6)
        fill = {"order_id": order.id, "client_order_id": order.id, "trade_id": str(uuid.uuid4()), "live": order.live,
                "symbol": order.symbol, "book": order.book, "side": order.side, "price": order.price,
                "quantity": quantity, "limit": order.price, "arrival": order.arrival, "placed": order.placed,
                "auto": order.auto, "delay_ms": None, "ticker": order.ticker, "legs": legs, "fees": round(fees, 6),
                "fees_known": all(leg["fee"] is not None for leg in legs), "gross_pnl": gross, "net_pnl": net,
                "total_pnl": self.total_pnl, "resting": True, "at": datetime.now(timezone.utc).isoformat()}
        self.fills.append(fill)
        del self.fills[:-MAX_FILLS]
        return fill

    def _trim(self) -> None:
        while len(self.orders) > MAX_ORDERS:
            done = next((o for o in self.orders if o.status != "open"), None)
            if done is None:
                break
            self.orders.remove(done)

    def state(self) -> dict:
        return {"orders": [asdict(o) for o in self.orders], "fills": [actual(f) for f in self.fills],  # live: what really filled
                "accounts": {name: asdict(a) for name, a in self.accounts.items()}, "total_pnl": self.total_pnl,
                "settlements": self.settlements}
