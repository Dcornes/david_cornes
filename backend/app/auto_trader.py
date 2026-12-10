"""The auto trader: trades the Kalshi − Polymarket spread by itself once it's far enough past
breakeven, instead of resting orders like the rest of the trading screen.

Its settings are global (saved in auto_trading_settings, migration 0018): how many contracts a
trade, the edge (dollars) wanted beyond both platforms' fees, and which markets: the `top` most
traded of the market picker's markets (games, their extra markets and Bitcoin's) whose Kalshi
volume is at least `min_volume`. Breakeven is the two legs' taker fees for a contract at each
platform's mid (as on the price ladder's gold lines), rounded out to a whole cent (adjusted_breakeven:
up for selling at a positive price, down for buying at a negative one), and the edge goes on top. So
with a 0.0322 breakeven (adjusted: 0.04) and a 0.02 edge it buys the spread once its ask is at −0.06
or lower, and sells it once its bid is at +0.06 or higher.

When that happens (checked on every new price, see decide) it places an order for the quantity at
that −0.05 / +0.05 limit, which fills against the books at once as far as they reach, and cancels
whatever didn't fill, so nothing rests. It trades paper or live, whichever the trading screen's
Live switch was on when it was switched on, and stays that way:

- Live: each fill sends both legs (app/live_orders.py, through the order sender's thread), and the
  market waits for both platforms' answers before it can trade again (straight away, if the prices
  are still there). Each trade has to fit both real accounts' available balances ($1 a contract
  on each): short of that it doesn't trade (it never falls back to paper). It stops by itself if
  live trading goes off, or if a leg doesn't fill in full, so it never trades on a broken hedge.
- Paper: fills are the paper accounts', within their balances. A paper fill takes nothing from
  the real books, so a market trades again at most every PAPER_GAP_SECONDS while its prices last.

Its trades' P/L is kept by market, paper and live apart. It's off whenever the server starts.
"""

import logging
import os
import math
import time
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from app import db, paper_trading

log = logging.getLogger(__name__)

BOOK = "Kalshi-Polymarket"
MAX_QUANTITY = 10_000
MAX_EDGE = 0.5  # dollars
MAX_TOP = 100  # markets traded (and streamed) at once, at most
# Live orders a minute, across every market, past which it stops itself (AUTO_MAX_LIVE_PER_MINUTE overrides)
MAX_LIVE_PER_MINUTE = int(os.environ.get("AUTO_MAX_LIVE_PER_MINUTE") or 30)
PAPER_GAP_SECONDS = 1.0  # a paper market's next trade, at the soonest (about a live trade's round trip)


@dataclass
class Settings:
    quantity: int = 0  # contracts a trade
    edge: float = 0.01  # dollars wanted beyond breakeven
    min_volume: float = 0.0  # a market's Kalshi volume (contracts traded), at least
    top: int = 25  # the most traded markets above min_volume, at most


@dataclass
class Activity:
    """What it last did in a market, or why it didn't trade (not saved)."""

    note: str | None = None
    trades: int = 0
    last_at: str | None = None


@dataclass
class Tally:
    """A market's auto trades' fills, added up."""

    fills: int = 0
    contracts: float = 0.0
    gross: float = 0.0
    fees: float = 0.0
    net: float = 0.0

    def add(self, fill: dict) -> None:
        self.fills += 1
        self.contracts = round(self.contracts + fill["quantity"], 6)
        self.gross = round(self.gross + fill["gross_pnl"], 6)
        self.fees = round(self.fees + fill["fees"], 6)
        self.net = round(self.net + fill["net_pnl"], 6)


@dataclass
class AutoTrader:
    on: bool = False
    mode: str = "paper"  # paper or live: the Live switch when it was switched on
    reason: str | None = None  # why it stopped by itself
    settings: Settings = field(default_factory=Settings)
    selected: list[str] = field(default_factory=list)  # the markets it trades, most traded first
    activity: dict[str, Activity] = field(default_factory=dict)
    tallies: dict[str, dict[str, Tally]] = field(default_factory=lambda: {"paper": {}, "live": {}})
    pending: dict[str, int] = field(default_factory=dict)  # symbol -> its live order waiting for the platforms
    unanswered: dict[int, int] = field(default_factory=dict)  # order id -> its fills not answered yet
    paper_at: dict[str, float] = field(default_factory=dict)  # symbol -> its last paper trade (monotonic)
    sent: deque = field(default_factory=deque)  # when its recent live orders went (monotonic), for over_limit

    def state(self) -> dict:
        return {"on": self.on, "mode": self.mode, "reason": self.reason, "settings": asdict(self.settings),
                "selected": self.selected,
                "activity": {s: asdict(a) | {"pending": s in self.pending} for s, a in self.activity.items()},
                "pnl": {mode: {s: asdict(t) for s, t in tallies.items()} for mode, tallies in self.tallies.items()}}

    def stop(self, reason: str) -> None:
        if self.on:
            log.warning("Auto trader stopped: %s", reason)
        self.on, self.reason = False, reason

    def armed(self, symbol: str) -> bool:
        """Whether it may trade the market now: on, with a quantity, the market one it trades, and
        nothing of it still waiting (a live trade's answers, or the gap after a paper trade)."""
        if not self.on or self.settings.quantity < 1 or symbol not in self.selected or symbol in self.pending:
            return False
        return self.mode == "live" or time.monotonic() - self.paper_at.get(symbol, -math.inf) >= PAPER_GAP_SECONDS

    def over_limit(self, now: float | None = None) -> bool:
        """Count a live order about to go; if that makes more than MAX_LIVE_PER_MINUTE in the last
        minute, stop instead (the circuit breaker a loop gone wrong runs into: Knight Capital's
        router sent 4 million orders in 45 minutes). True if it stopped."""
        now = time.monotonic() if now is None else now
        while self.sent and now - self.sent[0] >= 60:
            self.sent.popleft()
        if len(self.sent) >= MAX_LIVE_PER_MINUTE:
            self.stop(f"More than {MAX_LIVE_PER_MINUTE} live orders in a minute: stopped in case something is wrong")
            return True
        self.sent.append(now)
        return False

    def note(self, symbol: str) -> Activity:
        return self.activity.setdefault(symbol, Activity())

    def tally(self, fill: dict) -> None:
        mode = "live" if fill.get("live") else "paper"
        self.tallies[mode].setdefault(fill["symbol"], Tally()).add(fill)

    def select(self, markets: list[dict]) -> list[str]:
        """The markets to trade: the `top` most traded with a volume of at least `min_volume` and
        both fee rates known (so breakeven is). Sets and returns them."""
        s = self.settings
        able = [m for m in markets if (m.get("volume") or 0) >= s.min_volume
                and all((m.get("fees") or {}).get(p) is not None for p in ("Kalshi", "Polymarket"))]
        able.sort(key=lambda m: m.get("volume") or 0, reverse=True)
        self.selected = [m["symbol"] for m in able[:s.top]]
        return self.selected


def breakeven(snapshot: dict, rates: dict[str, float | None]) -> float | None:
    """Both legs' taker fees for a contract at each platform's mid (dollars), or None without
    prices or fee rates."""
    quotes = paper_trading.platform_quotes(snapshot)
    total = 0.0
    for platform in ("Kalshi", "Polymarket"):
        q = quotes.get(platform) or {}
        bid, ask = q.get("bid"), q.get("ask")
        mid = (bid + ask) / 2 if bid is not None and ask is not None else (bid if bid is not None else ask)
        rate = rates.get(platform)
        if mid is None or rate is None or not 0 < mid < 1:
            return None
        per_contract = rate * mid * (1 - mid)
        if platform == "Kalshi":  # rounded up to a hundredth of a cent, as its fees are
            per_contract = math.ceil(per_contract * 10_000 - 1e-6) / 10_000
        total += per_contract
    return total


def adjusted_breakeven(fee: float) -> float:
    """Breakeven rounded out to a whole cent: +0.0322 to sell at becomes +0.04, and −0.0322 to buy at
    −0.04 (up for positive prices, down for negative ones), so a trade clears the fees by a cent's tick."""
    return math.ceil(round(fee * 100, 6)) / 100


def decide(settings: Settings, snapshot: dict, depth: dict, rates: dict[str, float | None]) -> tuple[str, float] | None:
    """("buy" or "sell", the limit) if the K − P book is past the adjusted breakeven plus the edge now."""
    fee = breakeven(snapshot, rates)
    if fee is None:
        return None
    threshold = round(adjusted_breakeven(fee) + settings.edge, 4)
    steps = paper_trading.book_steps(depth, BOOK)
    # The best price with at least one whole contract there: an order trades whole contracts (see
    # PaperTrader.match), so a part-contract at the top (Polymarket US shows sizes like 0.5) can't fill.
    ask = next((step[0] for step in steps["ask"] if step[1] >= 1 - 1e-9), None)
    bid = next((step[0] for step in steps["bid"] if step[1] >= 1 - 1e-9), None)
    if ask is not None and ask <= -threshold + 1e-9:
        return "buy", -threshold
    if bid is not None and bid >= threshold - 1e-9:
        return "sell", threshold
    return None


def check_settings(quantity, edge, min_volume, top) -> Settings:
    """Settings, checked (raises ValueError)."""
    if quantity != int(quantity) or not 0 <= quantity <= MAX_QUANTITY:
        raise ValueError(f"quantity must be a whole number of contracts, 0 to {MAX_QUANTITY}")
    if not 0 <= edge <= MAX_EDGE:
        raise ValueError(f"the edge must be 0 to {MAX_EDGE}")
    if not min_volume >= 0:
        raise ValueError("the minimum volume can't be below 0")
    if top != int(top) or not 1 <= top <= MAX_TOP:
        raise ValueError(f"the number of markets must be 1 to {MAX_TOP}")
    return Settings(int(quantity), round(float(edge), 4), float(min_volume), int(top))


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Saved settings (auto_trading_settings) and its trades' P/L (orders.auto) ---

LOAD_SETTINGS = "SELECT quantity, edge, min_volume, top FROM auto_trading_settings WHERE id = 1"
SAVE_SETTINGS = """
    INSERT INTO auto_trading_settings (id, quantity, edge, min_volume, top, updated_at)
    VALUES (1, %(quantity)s, %(edge)s, %(min_volume)s, %(top)s, now())
    ON CONFLICT (id) DO UPDATE
    SET quantity = EXCLUDED.quantity, edge = EXCLUDED.edge, min_volume = EXCLUDED.min_volume, top = EXCLUDED.top,
        updated_at = now()
"""
LOAD_TALLIES = """
    SELECT t.live, t.symbol, count(*), sum(t.quantity), sum(t.gross_pnl), sum(t.fees), sum(t.net_pnl)
    FROM trades t JOIN orders o USING (client_order_id)
    WHERE o.auto AND (t.live OR t.traded_at > coalesce((SELECT max(reset_at) FROM trading_resets), '-infinity'))
    GROUP BY t.live, t.symbol
"""  # like order_store.LOAD_TRADES: paper fills from before the latest reset are left out


def stored() -> bool:
    return paper_trading.enabled() and db.engine() is not None


def load() -> tuple[Settings | None, dict[str, dict[str, Tally]]]:
    """The saved settings (None if never saved), and its trades' P/L by market."""
    tallies: dict[str, dict[str, Tally]] = {"paper": {}, "live": {}}
    if not stored():
        return None, tallies
    with db.pooled_connection() as connection:
        row = connection.execute(LOAD_SETTINGS).fetchone()
        for live, symbol, fills, contracts, gross, fees, net in connection.execute(LOAD_TALLIES).fetchall():
            tallies["live" if live else "paper"][symbol] = Tally(
                int(fills), float(contracts), float(gross), float(fees), float(net))
    settings = Settings(int(row[0]), float(row[1]), float(row[2]), int(row[3])) if row else None
    return settings, tallies


LOAD_OPTIONS = "SELECT paper_delay_on, paper_delay_ms, live_cushion_cents FROM auto_trading_settings WHERE id = 1"
SAVE_OPTIONS = """
    INSERT INTO auto_trading_settings (id, paper_delay_on, paper_delay_ms, live_cushion_cents, updated_at)
    VALUES (1, %(paper_delay_on)s, %(paper_delay_ms)s, %(cushion_cents)s, now())
    ON CONFLICT (id) DO UPDATE
    SET paper_delay_on = EXCLUDED.paper_delay_on, paper_delay_ms = EXCLUDED.paper_delay_ms,
        live_cushion_cents = EXCLUDED.live_cushion_cents, updated_at = now()
"""
MAX_DELAY_MS = 5000


@dataclass
class Options:
    """The trading screen's settings tab (saved with the auto trader's settings):
    - paper latency: with it on, each new paper order (the page's and the auto trader's) reaches
      the paper book `paper_delay_ms` later, and fills against the prices then. Live orders are
      never held back: they have real latency;
    - the live cushion: how much worse than the price seen each live leg may fill, in cents (see
      live_orders.cushion). None: LIVE_CUSHION_CENTS, or 2."""
    paper_delay_on: bool = False
    paper_delay_ms: int = 250
    cushion_cents: float | None = None

    def delay(self, live: bool) -> int:
        """Milliseconds to hold a new order back: none for a live one, or with paper latency off."""
        return self.paper_delay_ms if self.paper_delay_on and not live else 0


def check_options(paper_delay_on: bool, paper_delay_ms, cushion_cents) -> Options:
    """Options, checked (raises ValueError)."""
    from app import live_orders
    if paper_delay_ms != int(paper_delay_ms) or not 0 <= paper_delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"the paper latency must be a whole number of milliseconds, 0 to {MAX_DELAY_MS}")
    if cushion_cents is not None and not 0 <= cushion_cents <= live_orders.MAX_CUSHION_CENTS:
        raise ValueError(f"the cushion must be 0 to {live_orders.MAX_CUSHION_CENTS} cents")
    return Options(bool(paper_delay_on), int(paper_delay_ms), None if cushion_cents is None else round(float(cushion_cents), 2))


def load_options() -> Options:
    if not stored():
        return Options()
    with db.pooled_connection() as connection:
        row = connection.execute(LOAD_OPTIONS).fetchone()
    if not row:
        return Options()
    return Options(bool(row[0]), int(row[1]), None if row[2] is None else float(row[2]))


def save_options(options: Options) -> None:
    if stored():
        with db.pooled_connection() as connection:
            connection.execute(SAVE_OPTIONS, asdict(options))


def save(settings: Settings) -> None:
    if stored():
        with db.pooled_connection() as connection:
            connection.execute(SAVE_SETTINGS, asdict(settings))
