"""A price-level order book kept from a websocket's snapshot and changes."""


class Levels:
    """One side of a book: price -> quantity (levels at quantity 0 are dropped). Its prices are kept
    sorted, and its best ones remembered, until a level comes or goes (a quantity changing keeps them):
    every price update asks for them, and sorting or scanning the whole side each time was much of the
    trading server's time with many markets."""

    def __init__(self) -> None:
        self.sizes: dict[float, float] = {}
        self._sorted: list[float] | None = None  # the prices, lowest first (None: to sort again)
        self._high: float | None = None  # the highest price, if known (None: to find again)
        self._low: float | None = None

    def replace(self, levels) -> None:
        """Start over from a snapshot's (price, quantity) pairs."""
        self.sizes = {}
        self._sorted = self._high = self._low = None
        for price, size in levels:
            self.set(price, size)

    def set(self, price, size) -> None:
        price, size = round(float(price), 4), round(float(size), 2)
        if size > 0:
            if price not in self.sizes:  # a new level: the order changes
                self._sorted = None
                if self._high is not None and price > self._high:
                    self._high = price
                if self._low is not None and price < self._low:
                    self._low = price
                if len(self.sizes) == 0:
                    self._high = self._low = price
            self.sizes[price] = size
        elif self.sizes.pop(price, None) is not None:  # a level gone
            self._sorted = None
            if price == self._high:
                self._high = None
            if price == self._low:
                self._low = None

    def add(self, price, delta) -> None:
        price = round(float(price), 4)
        self.set(price, self.sizes.get(price, 0.0) + float(delta))

    def highest(self) -> tuple[float, float] | None:
        """(price, quantity) of the highest level, or None when empty."""
        if not self.sizes:
            return None
        if self._high is None:
            self._high = self._sorted[-1] if self._sorted else max(self.sizes)
        return self._high, self.sizes[self._high]

    def lowest(self) -> tuple[float, float] | None:
        if not self.sizes:
            return None
        if self._low is None:
            self._low = self._sorted[0] if self._sorted else min(self.sizes)
        return self._low, self.sizes[self._low]

    def top(self, count: int, highest: bool) -> list[tuple[float, float]]:
        """The best `count` (price, quantity) levels: the highest prices first, or the lowest."""
        if self._sorted is None:
            self._sorted = sorted(self.sizes)
        prices = self._sorted[:-count - 1:-1] if highest else self._sorted[:count]  # the last `count`, highest first
        return [(p, self.sizes[p]) for p in prices]


def quote(bid: tuple[float, float] | None, ask: tuple[float, float] | None) -> dict:
    """The quote shape used across the package: best bid and ask (dollars) with their quantities."""
    return {"bid": bid and bid[0], "bid_quantity": bid and bid[1], "ask": ask and ask[0], "ask_quantity": ask and ask[1]}
