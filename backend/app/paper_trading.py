"""Paper trading on the spread between Kalshi and Polymarket (prediction markets page, local only).

Each contract on the page has two spread books, one the mirror of the other:

- "Kalshi − Polymarket": buying it buys YES on Kalshi at its ask and sells YES on Polymarket at its
  bid, so its ask is Kalshi's ask minus Polymarket's bid; selling it is the reverse, so its bid is
  Kalshi's bid minus Polymarket's ask.
- "Polymarket − Kalshi": the same with the platforms swapped.

A limit order on a book (buy or sell, a spread price, a number of contracts) fills when the book
reaches it: a buy when the book's ask is at or below the limit, a sell when its bid is at or above
it, at the book's price, for as many contracts as both legs offer. Nothing is sent to either
platform: both legs are recorded as filling at the quoted prices at once. (Real orders would have
to handle one leg filling without the other: the plan is to send the second leg at once with a
worst acceptable price, and stop and alert if it can't fill within it.)

Each fill records both legs' prices and estimated taker fees (rate x price x (1 - price) per
contract, Kalshi's rounded up to a hundredth of a cent as on the page), and its P/L: the two legs
are YES on the same outcome, one bought and one sold, so whatever happens they cancel out at
settlement and what's left is the sell price minus the buy price, less fees. Each platform has a
paper account: a starting balance, cash after each leg (selling YES you don't hold buys NO at
1 - price), fees paid, and the contracts held (YES above zero, NO below).

Orders and fills are kept in memory only, never saved, and the prices aren't kept with them
beyond each fill's own leg prices. Only on a local server: never on Render, where anyone could
place orders.
"""

import itertools
import math
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

BOOKS = {"Kalshi-Polymarket": ("Kalshi", "Polymarket"), "Polymarket-Kalshi": ("Polymarket", "Kalshi")}
SIDES = ("buy", "sell")
MAX_ORDERS = 200  # open and finished orders kept; the oldest finished ones go first
MAX_FILLS = 500
STARTING_BALANCE = 1000.0  # each platform's paper account, in dollars


def enabled() -> bool:
    """Only on a local server (Render sets RENDER)."""
    return not os.environ.get("RENDER")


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
    return round(per_contract * quantity, 6)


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


@dataclass
class Order:
    id: int
    symbol: str
    book: str
    side: str
    price: float  # the limit: the most to pay for the spread (buy) or the least to sell it for
    quantity: float
    filled: float = 0.0
    status: str = "open"  # open, filled, cancelled, or expired (its game or first half is over)
    placed: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())


class PaperTrader:
    """Paper orders on the spread books, matched against each new snapshot."""

    def __init__(self) -> None:
        self.orders: list[Order] = []
        self.fills: list[dict] = []
        self.accounts = {name: Account() for name in BOOKS["Kalshi-Polymarket"]}
        self.total_pnl = 0.0  # net P/L of every fill so far
        self._ids = itertools.count(1)

    def place(self, symbol: str, book: str, side: str, price: float, quantity: float) -> Order:
        if book not in BOOKS:
            raise ValueError(f"book must be one of {', '.join(BOOKS)}")
        if side not in SIDES:
            raise ValueError("side must be buy or sell")
        if not -1 <= price <= 1:
            raise ValueError("price must be between -1 and 1 dollars")
        if quantity <= 0:
            raise ValueError("quantity must be above 0")
        order = Order(next(self._ids), symbol, book, side, round(price, 4), quantity)
        self.orders.append(order)
        self._trim()
        return order

    def cancel(self, order_id: int) -> Order | None:
        order = next((o for o in self.orders if o.id == order_id and o.status == "open"), None)
        if order:
            order.status = "cancelled"
        return order

    def has_open(self, symbol: str) -> bool:
        return any(o.symbol == symbol and o.status == "open" for o in self.orders)

    def expire(self, symbol: str) -> bool:
        """End a symbol's open orders (its game or first half is over). True if there were any."""
        open_orders = [o for o in self.orders if o.symbol == symbol and o.status == "open"]
        for order in open_orders:
            order.status = "expired"
        return bool(open_orders)

    def match(self, snapshot: dict, rates: dict[str, float | None] | None = None) -> list[dict]:
        """Fill the symbol's open orders that the snapshot's spread books reach, oldest first.
        `rates` is each platform's taker fee rate for this contract. Returns the new fills."""
        symbol = snapshot.get("symbol")
        new: list[dict] = []
        books = {name: spread_book(snapshot, name) for name in BOOKS}
        offered = {name: {"bid": b["bid_quantity"] or 0.0, "ask": b["ask_quantity"] or 0.0} for name, b in books.items()}
        for order in self.orders:
            if order.symbol != symbol or order.status != "open":
                continue
            book = books[order.book]
            take = "ask" if order.side == "buy" else "bid"
            price = book[take]
            if price is None:
                continue
            reached = price <= order.price if order.side == "buy" else price >= order.price
            quantity = min(order.quantity - order.filled, offered[order.book][take])
            if not reached or quantity <= 0:
                continue
            offered[order.book][take] -= quantity  # what one order takes isn't there for the next
            order.filled += quantity
            if order.filled >= order.quantity:
                order.status = "filled"
            new.append(self._fill(order, snapshot, price, quantity, rates or {}))
        self.fills += new
        del self.fills[:-MAX_FILLS]
        return new

    def _fill(self, order: Order, snapshot: dict, price: float, quantity: float, rates: dict) -> dict:
        first, second = BOOKS[order.book]
        quotes = platform_quotes(snapshot)
        if order.side == "buy":  # buy the first platform at its ask, sell the second at its bid
            legs = [{"platform": first, "action": "buy", "price": quotes[first]["ask"]},
                    {"platform": second, "action": "sell", "price": quotes[second]["bid"]}]
        else:
            legs = [{"platform": first, "action": "sell", "price": quotes[first]["bid"]},
                    {"platform": second, "action": "buy", "price": quotes[second]["ask"]}]
        for leg in legs:
            leg["fee"] = leg_fee(leg["platform"], leg["price"], quantity, rates.get(leg["platform"]))
            self.accounts[leg["platform"]].trade(order.symbol, leg["action"], leg["price"], quantity, leg["fee"] or 0.0)
        bought = next(leg["price"] for leg in legs if leg["action"] == "buy")
        sold = next(leg["price"] for leg in legs if leg["action"] == "sell")
        fees = sum(leg["fee"] or 0.0 for leg in legs)
        gross = round((sold - bought) * quantity, 6)
        net = round(gross - fees, 6)
        self.total_pnl = round(self.total_pnl + net, 6)
        return {"order_id": order.id, "symbol": order.symbol, "book": order.book, "side": order.side,
                "price": price, "quantity": quantity, "legs": legs, "fees": round(fees, 6),
                "fees_known": all(leg["fee"] is not None for leg in legs),
                "gross_pnl": gross, "net_pnl": net, "total_pnl": self.total_pnl,
                "at": datetime.now(timezone.utc).isoformat()}

    def _trim(self) -> None:
        while len(self.orders) > MAX_ORDERS:
            done = next((o for o in self.orders if o.status != "open"), None)
            if done is None:
                break
            self.orders.remove(done)

    def state(self) -> dict:
        return {"orders": [asdict(o) for o in self.orders], "fills": self.fills,
                "accounts": {name: asdict(a) for name, a in self.accounts.items()}, "total_pnl": self.total_pnl}
