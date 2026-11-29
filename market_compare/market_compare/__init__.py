"""The best bid and ask across venues, the spread between them, and whether they cross.

Shared by the live markets page (collector/market_data: crypto exchanges, exact decimals) and
the prediction markets page (prediction_markets: Kalshi and Polymarket, plain numbers), so both
compare quotes the same way. Works with any numbers that compare and subtract (Decimal, float).
"""

from collections.abc import Iterable
from typing import Generic, NamedTuple, TypeVar

N = TypeVar("N")  # Decimal, float, ...


class Side(NamedTuple, Generic[N]):
    """One venue's bid (or ask): its price and the quantity offered there."""

    price: N
    quantity: N
    venue: str


def best_bid(sides: Iterable[Side[N] | None]) -> Side[N] | None:
    """The highest bid (None ones skipped); on a price tie, the venue offering more."""
    bids = [s for s in sides if s is not None and s.price is not None]
    return max(bids, key=lambda s: (s.price, s.quantity)) if bids else None


def best_ask(sides: Iterable[Side[N] | None]) -> Side[N] | None:
    """The lowest ask (None ones skipped); on a price tie, the venue offering more."""
    asks = [s for s in sides if s is not None and s.price is not None]
    return min(asks, key=lambda s: (s.price, -s.quantity)) if asks else None


def spread(bid: Side[N] | None, ask: Side[N] | None) -> N | None:
    """Best ask minus best bid, or None without both."""
    return ask.price - bid.price if bid and ask else None


def crossed(bid: Side[N] | None, ask: Side[N] | None) -> bool:
    """One venue's bid is above another's ask: buy on one, sell on the other (a possible arbitrage)."""
    return bool(bid and ask and bid.price > ask.price)
