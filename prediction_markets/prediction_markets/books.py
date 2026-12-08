"""A price-level order book kept from a websocket's snapshot and changes."""


class Levels:
    """One side of a book: price -> quantity (levels at quantity 0 are dropped)."""

    def __init__(self) -> None:
        self.sizes: dict[float, float] = {}

    def replace(self, levels) -> None:
        """Start over from a snapshot's (price, quantity) pairs."""
        self.sizes = {}
        for price, size in levels:
            self.set(price, size)

    def set(self, price, size) -> None:
        price, size = round(float(price), 4), round(float(size), 2)
        if size > 0:
            self.sizes[price] = size
        else:
            self.sizes.pop(price, None)

    def add(self, price, delta) -> None:
        price = round(float(price), 4)
        self.set(price, self.sizes.get(price, 0.0) + float(delta))

    def highest(self) -> tuple[float, float] | None:
        """(price, quantity) of the highest level, or None when empty."""
        if not self.sizes:
            return None
        price = max(self.sizes)
        return price, self.sizes[price]

    def lowest(self) -> tuple[float, float] | None:
        if not self.sizes:
            return None
        price = min(self.sizes)
        return price, self.sizes[price]

    def top(self, count: int, highest: bool) -> list[tuple[float, float]]:
        """The best `count` (price, quantity) levels: the highest prices first, or the lowest."""
        return sorted(self.sizes.items(), reverse=highest)[:count]


def quote(bid: tuple[float, float] | None, ask: tuple[float, float] | None) -> dict:
    """The quote shape used across the package: best bid and ask (dollars) with their quantities."""
    return {"bid": bid and bid[0], "bid_quantity": bid and bid[1], "ask": ask and ask[0], "ask_quantity": ask and ask[1]}
