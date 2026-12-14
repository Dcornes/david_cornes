"""The auto trader: trades the Kalshi − Polymarket spread by itself once it's far enough past
breakeven, instead of resting orders like the rest of the trading screen.

Its settings are global (saved in auto_trading_settings, migration 0018): how many contracts a
trade, the edge (dollars) wanted beyond both platforms' fees, and which markets: the `top` most
traded of the market picker's markets (games, their extra markets and Bitcoin's) whose Kalshi
volume is at least `min_volume`, most traded by Kalshi's total volume or (rank_by "5m") by both
platforms' contracts traded in the last 5 minutes (trading/trade_volume.py). Breakeven is the two legs' taker fees for a contract at each
platform's mid (as on the price ladder's gold lines), rounded out to a whole cent (adjusted_breakeven:
up for selling at a positive price, down for buying at a negative one), and the edge goes on top. So
with a 0.0322 breakeven (adjusted: 0.04) and a 0.02 edge it buys the spread once its ask is at −0.06
or lower, and sells it once its bid is at +0.06 or higher.

When that happens (checked on every new price, see decide) it places an order for the quantity at
that −0.05 / +0.05 limit, which fills against the books at once as far as they reach, and cancels
whatever didn't fill, so nothing rests. It trades paper or live, whichever the trading screen's
Live switch was on when it was switched on, and stays that way:

- Live: each fill sends both legs (trading/live_orders.py, through the order sender's thread), and the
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
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone

from app import db
from prediction_markets import extras
from trading import paper_trading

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
    # how its markets are picked: the `top` most traded by Kalshi's total volume ("total"), by both
    # platforms' last 5 minutes ("5m"), the most volatile ("volatility": the mid's moves over the last
    # hour), or "manual": just the markets ticked (`manual`), whatever their volume
    rank_by: str = "total"
    manual: list[str] = field(default_factory=list)


@dataclass
class Activity:
    """What it last did in a market, or why it didn't trade (not saved)."""

    note: str | None = None
    trades: int = 0
    skipped: int = 0  # chances passed up as too risky (too_risky)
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
    on_stop: object = field(default=None, repr=False)  # called whenever it stops (or is switched off)

    def state(self) -> dict:
        return {"on": self.on, "mode": self.mode, "reason": self.reason, "settings": asdict(self.settings),
                "selected": self.selected,
                "activity": {s: asdict(a) | {"pending": s in self.pending} for s, a in self.activity.items()},
                "pnl": {mode: {s: asdict(t) for s, t in tallies.items()} for mode, tallies in self.tallies.items()}}

    def stop(self, reason: str) -> None:
        if self.on:
            log.warning("Auto trader stopped: %s", reason)
        self.on, self.reason = False, reason
        if self.on_stop:
            self.on_stop()  # its resting orders come down (trading/resting.py)

    def armed(self, symbol: str, quantity: int | None = None) -> bool:
        """Whether it may trade the market now: on, with a quantity (`quantity`: its group's, or by
        default the settings'), the market one it trades, and nothing of it still waiting (a live
        trade's answers, or the gap after a paper trade)."""
        quantity = self.settings.quantity if quantity is None else quantity
        if not self.on or quantity < 1 or symbol not in self.selected or symbol in self.pending:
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
        """The markets to trade: the `top` most traded (by rank_by) with a volume of at least
        `min_volume` and both fee rates known (so breakeven is), or (rank_by "manual") the markets
        ticked that have both fee rates. Sets and returns them."""
        s = self.settings
        fees_known = [m for m in markets if all((m.get("fees") or {}).get(p) is not None for p in ("Kalshi", "Polymarket"))]
        if s.rank_by == "manual":
            ticked = set(s.manual)
            self.selected = [m["symbol"] for m in fees_known if m["symbol"] in ticked]
            return self.selected
        able = [m for m in fees_known if (m.get("volume") or 0) >= s.min_volume]
        if s.rank_by == "volatility":  # the mid's moves over the last hour, then the total volume
            able.sort(key=lambda m: (m.get("volatility") or 0, m.get("volume") or 0), reverse=True)
        elif s.rank_by == "5m":  # the last 5 minutes on both platforms, then the total
            able.sort(key=lambda m: (m.get("volume_5m") or 0, m.get("volume") or 0), reverse=True)
        else:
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


# Guards against trading on prices that are probably gone (the 2026-12-10 misses: an "edge" that
# was one platform's quote lagging the other's sharp move, pulled before an order could reach it).
# Set on the settings tab (Options): both off unless set.
MAX_FAST_SECONDS = 10.0  # the longest window the fast-market check can look back over
MAX_GUARD_CENTS = 50.0
MAX_FAST_PAUSE_SECONDS = 600  # the longest a fast market can be sat out


class _Window:
    """A running low and high of one contract's mids over a window of `seconds` (Moves.swing): the
    mids set within it (monotonic deques: each mid goes in and out once) and the one in effect as it
    began (the newest older than it)."""

    def __init__(self) -> None:
        self.now = -math.inf  # the latest moment asked about
        self.last: tuple | None = None  # the newest mid taken in (the very entry: two can share a time)
        self.order: deque = deque()  # the mids taken in, oldest first; the first may be the one in effect
        self.highs: deque = deque()  # within the window: falling mids (the first, the highest)
        self.lows: deque = deque()  # rising (the first, the lowest)

    def swing(self, recent: deque, seconds: float, now: float) -> float:
        self.now = now
        new = []
        for entry in reversed(recent):  # what's been recorded since last time (all of it, if that one was dropped since)
            if entry is self.last:
                break
            new.append(entry)
        if new:
            self.last = new[0]
        for at, mid in reversed(new):
            self.order.append((at, mid))
            while self.highs and self.highs[-1][1] <= mid:
                self.highs.pop()
            self.highs.append((at, mid))
            while self.lows and self.lows[-1][1] >= mid:
                self.lows.pop()
            self.lows.append((at, mid))
        start = now - seconds  # in the window: set at or after this
        while len(self.order) > 1 and self.order[1][0] < start:  # keep only the newest before it: in effect as it began
            self.order.popleft()
        while self.highs and self.highs[0][0] < start:
            self.highs.popleft()
        while self.lows and self.lows[0][0] < start:
            self.lows.popleft()
        if not self.order:
            return 0.0
        low = high = self.order[-1][1]  # the latest, in effect now
        first_at, first = self.order[0]
        if first_at < start:
            low, high = min(low, first), max(high, first)
        if self.highs:
            high = max(high, self.highs[0][1])
        if self.lows:
            low = min(low, self.lows[0][1])
        return round(high - low, 4)


class Moves:
    """Each contract's recent mids on each platform, for fast_market. Only changes are kept (each
    price update used to be, and the check went through all 10 s of them on every update: hundreds a
    second at a busy kickoff, which held the event loop up for seconds)."""

    def __init__(self) -> None:
        self.mids: dict[tuple[str, str], deque] = {}
        self.windows: dict[tuple[str, str, float], "_Window"] = {}  # swing's running lows and highs

    def record(self, snapshot: dict, now: float | None = None) -> None:
        now = time.monotonic() if now is None else now
        for quote in snapshot.get("exchanges") or []:
            try:
                bid, ask = float(quote["bid"]), float(quote["ask"])
            except (KeyError, TypeError, ValueError):
                continue
            mid = (bid + ask) / 2
            recent = self.mids.setdefault((snapshot["symbol"], quote["exchange"]), deque())
            if not recent or recent[-1][1] != mid:
                recent.append((now, mid))
            # keep the newest older than the window too: the mid in effect as the window starts
            while len(recent) > 1 and now - recent[1][0] > MAX_FAST_SECONDS:
                recent.popleft()

    def swing(self, symbol: str, platform: str, seconds: float, now: float | None = None) -> float:
        """How far its mid ranged over the last `seconds` (dollars): the mids set in that time, and
        the one in effect as it began. Kept as a running low and high for each window (a busy market
        has hundreds of mids in one: going through them all on every update was most of a backtest's
        time); the plain way when asked about an earlier moment than last time."""
        now = time.monotonic() if now is None else now
        recent = self.mids.get((symbol, platform))
        if not recent:
            return 0.0
        key = (symbol, platform, seconds)
        window = self.windows.get(key)
        if window is None or now < window.now:
            window = self.windows[key] = _Window()
        return window.swing(recent, seconds, now)

    def swing_plain(self, symbol: str, platform: str, seconds: float, now: float | None = None) -> float:
        """swing, going through every mid (the reference the running one is tested against)."""
        now = time.monotonic() if now is None else now
        recent = self.mids.get((symbol, platform))
        if not recent:
            return 0.0
        low = high = recent[-1][1]
        for at, mid in reversed(recent):
            low, high = min(low, mid), max(high, mid)
            if now - at > seconds:
                break  # in effect as the window began: nothing older counts
        return round(high - low, 4)


class FastPauses:
    """The markets sitting out a fast market: each until fast_pause_seconds after its last fast move
    (the settings tab's "Fast market pause"), then traded and quoted again."""

    def __init__(self) -> None:
        self.until: dict[str, float] = {}  # symbol -> when its pause ends (time.monotonic)
        self.why: dict[str, str] = {}

    def check(self, symbol: str, fast: str | None, seconds: float, now: float | None = None) -> str | None:
        """`fast`: why the market is fast now, or None. Why it's to sit out now, or None."""
        now = time.monotonic() if now is None else now
        if fast:
            self.until[symbol] = max(self.until.get(symbol, 0.0), now + seconds)
            self.why[symbol] = fast
            return fast
        until = self.until.get(symbol)
        if until is not None and now < until:
            return f"{self.why[symbol]}; paused {until - now:.0f} s more"
        self.until.pop(symbol, None)
        self.why.pop(symbol, None)
        return None

    def left(self, symbol: str, now: float | None = None) -> float:
        """Seconds until its pause ends (0: none)."""
        now = time.monotonic() if now is None else now
        return max(self.until.get(symbol, now) - now, 0.0)


def fast_market(options: "Options", moves: Moves, symbol: str, platforms=("Kalshi", "Polymarket"),
                now: float | None = None) -> str | None:
    """Why the market is fast now (either platform's mid moved fast_move_cents or more within
    fast_seconds), or None (and None while that check is off)."""
    if options.fast_move_cents is not None:
        for platform in platforms:
            swing = moves.swing(symbol, platform, options.fast_seconds, now)
            if swing * 100 >= options.fast_move_cents - 1e-9:
                return f"Skipped: {platform} moved {swing * 100:.0f}¢ in the last {options.fast_seconds:g} s (prices likely gone)"
    return None


def too_risky(options: "Options", moves: Moves, symbol: str, past: float, platforms=("Kalshi", "Polymarket"),
              now: float | None = None, pauses: FastPauses | None = None) -> str | None:
    """Why not to trade on these prices now, or None (the settings tab's "Skip risky prices"): a fast
    market (either platform's mid moved fast_move_cents or more within fast_seconds, and with
    `pauses`, for fast_pause_seconds after), or a book more than max_past_cents past the threshold.
    Each is off while unset."""
    fast = fast_market(options, moves, symbol, platforms, now)
    if pauses is not None:
        fast = pauses.check(symbol, fast, options.fast_pause_seconds, now)
    if fast:
        return fast
    if options.max_past_cents is not None and past * 100 > options.max_past_cents + 1e-9:
        return f"Skipped: {past * 100:.0f}¢ past the threshold, more than the {options.max_past_cents:g}¢ allowed (likely a stale quote)"
    return None


VOLATILITY_SECONDS = 3600  # the window a market's volatility is measured over


class Volatility:
    """How much each market's mid (market_mid) has moved over the last VOLATILITY_SECONDS: the sum of
    its moves, in cents (the auto trader's "most volatile" pick). Only changes are kept, with a running
    total, so a price update costs next to nothing."""

    def __init__(self) -> None:
        self.moves: dict[str, deque] = {}  # symbol -> (when, how far it moved, dollars)
        self.last: dict[str, float] = {}  # symbol -> its mid last seen
        self.total: dict[str, float] = {}

    def record(self, snapshot: dict, now: float | None = None) -> None:
        mid = market_mid(snapshot)
        if mid is None:
            return
        symbol = snapshot["symbol"]
        last = self.last.get(symbol)
        self.last[symbol] = mid
        if last is None or abs(mid - last) < 1e-9:
            return
        now = time.monotonic() if now is None else now
        self.moves.setdefault(symbol, deque()).append((now, abs(mid - last)))
        self.total[symbol] = self.total.get(symbol, 0.0) + abs(mid - last)
        self._trim(symbol, now)

    def _trim(self, symbol: str, now: float) -> None:
        moves = self.moves.get(symbol)
        while moves and now - moves[0][0] > VOLATILITY_SECONDS:
            self.total[symbol] -= moves.popleft()[1]
        if not moves:
            self.total[symbol] = 0.0  # no rounding left over

    def of(self, symbol: str, now: float | None = None) -> float:
        """Cents its mid moved over the last hour (0 if none seen)."""
        if symbol not in self.moves:
            return 0.0
        self._trim(symbol, time.monotonic() if now is None else now)
        return round(max(self.total[symbol], 0.0) * 100, 1)


def market_mid(snapshot: dict | None) -> float | None:
    """A market's mid in dollars (YES): the middle of each platform's mid (its bid and ask's middle,
    or the one side it has), over the platforms with a price. None with no price at all."""
    if not snapshot:
        return None
    mids = []
    for q in paper_trading.platform_quotes(snapshot).values():
        sides = [p for p in (q.get("bid"), q.get("ask")) if p is not None]
        if sides:
            mids.append(sum(sides) / len(sides))
    return sum(mids) / len(mids) if mids else None


def outside_range(options: "Options", snapshot: dict | None) -> str | None:
    """Why a market's prices are outside the settings tab's price range, or None: a platform's best
    YES bid below min_bid_cents (or no bid), or its best ask above max_ask_cents (or no ask). None
    too with no range, or no prices known yet (nothing trades without them anyway). Or its mid in
    a band skipped (skip_mid_from_cents to skip_mid_to_cents, or the second band)."""
    if not snapshot:
        return None
    for start, end in ((options.skip_mid_from_cents, options.skip_mid_to_cents),
                       (options.skip_mid2_from_cents, options.skip_mid2_to_cents)):
        if start is not None and end is not None:
            mid = market_mid(snapshot)
            if mid is not None and start - 1e-9 <= mid * 100 <= end + 1e-9:
                return f"mid {mid * 100:.1f}¢, in the skipped band {start:g}–{end:g}¢"
    if options.min_bid_cents is None and options.max_ask_cents is None:
        return None
    quotes = paper_trading.platform_quotes(snapshot)
    if not quotes:
        return None
    for platform, q in quotes.items():
        bid, ask = q.get("bid"), q.get("ask")
        if options.min_bid_cents is not None:
            if bid is None:
                return f"{platform} has no bid (lowest bid {options.min_bid_cents:g}¢)"
            if bid * 100 < options.min_bid_cents - 1e-9:
                return f"{platform}'s bid {bid * 100:.1f}¢, below the lowest {options.min_bid_cents:g}¢"
        if options.max_ask_cents is not None:
            if ask is None:
                return f"{platform} has no ask (highest ask {options.max_ask_cents:g}¢)"
            if ask * 100 > options.max_ask_cents + 1e-9:
                return f"{platform}'s ask {ask * 100:.1f}¢, above the highest {options.max_ask_cents:g}¢"
    return None


def decide(settings: Settings, snapshot: dict, depth: dict, rates: dict[str, float | None],
           details: dict | None = None) -> tuple[str, float] | None:
    """("buy" or "sell", the limit) if the K − P book is past the adjusted breakeven plus the edge now.
    `details`, if given, gets "past": how far past the threshold the book is (dollars)."""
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
        if details is not None:
            details["past"] = round(-threshold - ask, 4)
            details["available"] = round(sum(q for p, q, *_ in steps["ask"] if p <= -threshold + 1e-9), 6)
        return "buy", -threshold
    if bid is not None and bid >= threshold - 1e-9:
        if details is not None:
            details["past"] = round(bid - threshold, 4)
            details["available"] = round(sum(q for p, q, *_ in steps["bid"] if p >= threshold - 1e-9), 6)
        return "sell", threshold
    return None


RANKS = ("total", "5m", "volatility", "manual")  # Settings.rank_by
MAX_MANUAL = 200  # markets ticked, at most


def check_settings(quantity, edge, min_volume, top, rank_by="total", manual=None) -> Settings:
    """Settings, checked (raises ValueError)."""
    if quantity != int(quantity) or not 0 <= quantity <= MAX_QUANTITY:
        raise ValueError(f"quantity must be a whole number of contracts, 0 to {MAX_QUANTITY}")
    if not 0 <= edge <= MAX_EDGE:
        raise ValueError(f"the edge must be 0 to {MAX_EDGE}")
    if not min_volume >= 0:
        raise ValueError("the minimum volume can't be below 0")
    if top != int(top) or not 1 <= top <= MAX_TOP:
        raise ValueError(f"the number of markets must be 1 to {MAX_TOP}")
    if rank_by not in RANKS:
        raise ValueError(f"markets are ranked by one of {', '.join(RANKS)}")
    manual = list(dict.fromkeys(str(m) for m in (manual or [])))  # in order, once each
    if len(manual) > MAX_MANUAL:
        raise ValueError(f"at most {MAX_MANUAL} markets can be ticked")
    return Settings(int(quantity), round(float(edge), 4), float(min_volume), int(top), rank_by, manual)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Saved settings (auto_trading_settings) and its trades' P/L (orders.auto) ---

LOAD_SETTINGS = "SELECT quantity, edge, min_volume, top, rank_by, manual_symbols FROM auto_trading_settings WHERE id = 1"
SAVE_SETTINGS = """
    INSERT INTO auto_trading_settings (id, quantity, edge, min_volume, top, rank_by, manual_symbols, updated_at)
    VALUES (1, %(quantity)s, %(edge)s, %(min_volume)s, %(top)s, %(rank_by)s, %(manual)s, now())
    ON CONFLICT (id) DO UPDATE
    SET quantity = EXCLUDED.quantity, edge = EXCLUDED.edge, min_volume = EXCLUDED.min_volume, top = EXCLUDED.top,
        rank_by = EXCLUDED.rank_by, manual_symbols = EXCLUDED.manual_symbols, updated_at = now()
"""


def stored() -> bool:
    return paper_trading.enabled() and db.engine() is not None


def tallies_of(fills: list[dict]) -> dict[str, dict[str, Tally]]:
    """The auto trader's fills' P/L by mode and market, as each really traded (paper_trading.actual:
    a live fill's P/L from what its legs filled at, and only the contracts both platforms filled)."""
    tallies: dict[str, dict[str, Tally]] = {"paper": {}, "live": {}}
    for fill in fills:
        if fill.get("auto") and not fill.get("settlement"):
            tallies["live" if fill.get("live") else "paper"].setdefault(fill["symbol"], Tally()).add(paper_trading.actual(fill))
    return tallies


def load() -> tuple[Settings | None, dict[str, dict[str, Tally]]]:
    """The saved settings (None if never saved), and its trades' P/L by market (worked out from
    every fill and its legs, not the P/L stored when the paper book matched)."""
    from trading import order_store
    tallies: dict[str, dict[str, Tally]] = {"paper": {}, "live": {}}
    if not stored():
        return None, tallies
    with db.pooled_connection() as connection:
        row = connection.execute(LOAD_SETTINGS).fetchone()
    review = order_store.review()  # every fill since the paper reset (and every live one), as really traded
    if review:
        tallies = tallies_of(review["fills"])
    settings = Settings(int(row[0]), float(row[1]), float(row[2]), int(row[3]),
                        row[4] if row[4] in RANKS else "total", list(row[5] or [])) if row else None
    return settings, tallies


REST_COLUMNS = ("order_type", "rest_edge_cents", "worst_hedge_cents", "unhedged_cap", "rest_markets", "min_rest_ms",
                "settle_stop_seconds", "market_hedge", "market_hedge_cents", "instrument_groups", "rest_hold_cents",
                "hedge_step_cents", "group_options", "min_bid_cents", "max_ask_cents",
                "skip_mid_from_cents", "skip_mid_to_cents", "skip_mid2_from_cents", "skip_mid2_to_cents", "off_types",
                "rest_min_depth", "fast_pause_seconds", "off_subgroups", "dynamic_options")
# resting orders' dynamic settings, saved together in dynamic_options (json)
DYNAMIC_KEYS = ("inplay_edge_cents", "inplay_quantity", "edge_per_move", "edge_per_spread", "late_edge_cents", "late_seconds",
                "depth_share", "max_imbalance", "fill_cooldown_seconds", "market_loss_limit", "day_loss_limit",
                "min_fill_contracts")
MAX_EDGE_PER = 5.0  # edge cents per cent moved (or of spread), at most
MAX_IMBALANCE = 100.0
MAX_COOLDOWN_SECONDS = 3600
MAX_LOSS_LIMIT = 100_000.0
LOAD_OPTIONS = f"""
    SELECT paper_delay_on, paper_delay_ms, live_cushion_cents, fast_move_cents, fast_seconds, max_past_cents,
           {", ".join(REST_COLUMNS)}
    FROM auto_trading_settings WHERE id = 1
"""
SAVE_OPTIONS = f"""
    INSERT INTO auto_trading_settings (id, paper_delay_on, paper_delay_ms, live_cushion_cents, fast_move_cents,
                                       fast_seconds, max_past_cents, {", ".join(REST_COLUMNS)}, updated_at)
    VALUES (1, %(paper_delay_on)s, %(paper_delay_ms)s, %(cushion_cents)s, %(fast_move_cents)s, %(fast_seconds)s,
            %(max_past_cents)s, {", ".join(f"%({c})s" for c in REST_COLUMNS)}, now())
    ON CONFLICT (id) DO UPDATE
    SET paper_delay_on = EXCLUDED.paper_delay_on, paper_delay_ms = EXCLUDED.paper_delay_ms,
        live_cushion_cents = EXCLUDED.live_cushion_cents, fast_move_cents = EXCLUDED.fast_move_cents,
        fast_seconds = EXCLUDED.fast_seconds, max_past_cents = EXCLUDED.max_past_cents,
        {", ".join(f"{c} = EXCLUDED.{c}" for c in REST_COLUMNS)}, updated_at = now()
"""
MAX_DELAY_MS = 5000
MAX_MIN_DEPTH = 100  # the least Kalshi depth to rest on, times the quantity, at most
ORDER_TYPES = ("ioc", "rest")  # take both at once, or rest on Polymarket and hedge on Kalshi (trading/resting.py)
MAX_UNHEDGED_CAP = 100
MAX_REST_MS = 60_000
MAX_SETTLE_STOP_SECONDS = 3600
MAX_HEDGE_CAP_CENTS = 98.0
# The instrument groups the auto trader can be active in (the settings tab), by a market's group:
# a game's Kalshi event ticker (its own markets and its extras), SOCCER, or BTC: by kind, 15 minute, or
# Kalshi's hourly "at or above" events, of which the one closing at 5PM ET is the daily.
INSTRUMENT_GROUPS = {
    "football": "Football (NFL, college)",
    "basketball": "Basketball (NBA, college)",
    "hockey": "Hockey (NHL)",
    "tennis": "Tennis (ATP, WTA)",
    "soccer": "Soccer",
    "btc_daily": "BTC daily",
    "btc_hourly": "BTC hourly",
    "btc_15m": "BTC 15 minute",
}
DAILY_CLOSE = "5PM ET"  # Kalshi's daily Bitcoin event closes then (extras.hour_label's "5PM ET Dec 11")
FOOTBALL = ("KXNFL", "KXNCAAF")
BASKETBALL = ("KXNBA", "KXNCAAMB", "KXNCAAWB")
HOCKEY = ("KXNHL",)
TENNIS = ("KXATP", "KXWTA")


def instrument_group(market: dict) -> str | None:
    """A tradeable market's instrument group (INSTRUMENT_GROUPS), or None if it's none of them."""
    group = market.get("group") or ""
    if group == "BTC":
        kind = market.get("kind") or ""
        if kind.startswith("15 min"):
            return "btc_15m"
        return "btc_daily" if kind.startswith(DAILY_CLOSE) else "btc_hourly"
    if group == "SOCCER":
        return "soccer"
    if group.startswith(FOOTBALL):
        return "football"
    if group.startswith(BASKETBALL):
        return "basketball"
    if group.startswith(HOCKEY):
        return "hockey"
    if group.startswith(TENNIS):
        return "tennis"
    return None


# Each instrument group's subgroups (the settings tab's white rows): a sport's leagues, each with its own
# optional settings over its group's, and switched off on its own (Options.off_subgroups). Bitcoin's
# three groups sit under one family row, BTC_FAMILY, whose settings are theirs unless they have their own.
SUBGROUPS: dict[str, list[tuple[str, str]]] = {
    "football": [("football.nfl", "NFL"), ("football.college", "College")],
    "basketball": [("basketball.nba", "NBA"), ("basketball.college", "College"), ("basketball.women_college", "Women's college")],
    "hockey": [("hockey.nhl", "NHL")],
    "tennis": [("tennis.atp", "ATP"), ("tennis.wta", "WTA")],
    "soccer": [("soccer.epl", "Premier League"), ("soccer.laliga", "La Liga"), ("soccer.seriea", "Serie A"),
               ("soccer.bundesliga", "Bundesliga"), ("soccer.ucl", "Champions League"), ("soccer.mls", "MLS")],
}
SUBGROUP_IDS = [sub for subs in SUBGROUPS.values() for sub, _ in subs]
BTC_FAMILY = "btc"
BTC_GROUP_IDS = ("btc_daily", "btc_hourly", "btc_15m")
# the keys group_options can have: each family, group and subgroup, top down
OPTION_SCOPES = [s for g in INSTRUMENT_GROUPS for s in ([BTC_FAMILY] if g == "btc_daily" else []) + [g] + [x for x, _ in SUBGROUPS.get(g, [])]]
_LEAGUE_PREFIXES = (("KXNFL", "football.nfl"), ("KXNCAAF", "football.college"), ("KXNBA", "basketball.nba"),
                    ("KXNCAAMB", "basketball.college"), ("KXNCAAWB", "basketball.women_college"), ("KXNHL", "hockey.nhl"), ("KXATP", "tennis.atp"), ("KXWTA", "tennis.wta"))
_SOCCER_LEAGUES = {name: sub for sub, name in SUBGROUPS["soccer"]}


def subgroup(market: dict) -> str | None:
    """A market's subgroup (SUBGROUPS): its league, from its Kalshi event (a soccer market's: the league its
    kind starts with). None for Bitcoin's, or one not known."""
    group = market.get("group") or ""
    if group == "SOCCER":
        return _SOCCER_LEAGUES.get((market.get("kind") or "").split(" · ")[0])
    return next((sub for prefix, sub in _LEAGUE_PREFIXES if group.startswith(prefix)), None)


def scope_chain(group: str | None, sub: str | None = None) -> list[str]:
    """The group_options keys a market's settings come from, broadest first: Bitcoin's family, its group, its subgroup."""
    chain = [BTC_FAMILY] if group in BTC_GROUP_IDS else []
    return chain + ([group] if group else []) + ([sub] if sub else [])


def scope_name(scope: str) -> str:
    if scope == BTC_FAMILY:
        return "BTC"
    for group, subs in SUBGROUPS.items():
        for sub, name in subs:
            if sub == scope:
                return f"{INSTRUMENT_GROUPS[group].split(' (')[0]} · {name}"
    return INSTRUMENT_GROUPS.get(scope, scope)


def _types() -> dict[str, list[tuple[str, str]]]:
    """Each sports group's kinds of market, (key, name), as the settings tab's dropdown lists them:
    game winners, spreads, totals and each player prop (by its Kalshi series), or soccer's leagues."""
    games = [("winner", "Game winners"), ("spreads", "Spreads"), ("totals", "Totals")]

    def props(league: str) -> list[tuple[str, str]]:
        return [(series, f"Player {label}") for series, (_, label) in extras.SERIES[league].items()
                if label not in ("spread", "total")]
    return {"football": games + props("NFL"), "basketball": games + props("NBA"),
            "hockey": [("winner", "Game winners")], "tennis": [("winner", "Match winners")],
            "soccer": [(series, name) for series, (_, name) in extras.SOCCER_LEAGUES.items()]}


MARKET_TYPES = _types()


def market_type(market: dict) -> str | None:
    """A market's kind within its group (a key of MARKET_TYPES[group]): "winner", "spreads", "totals",
    or its Kalshi series (a player prop's, a soccer league's). None for Bitcoin's (one kind a group)."""
    kind = market.get("kind") or ""
    if kind == "Winner":
        return "winner"
    if kind in ("Spreads", "Totals"):
        return kind.lower()
    if (market.get("group") or "") == extras.BTC_GROUP:
        return None
    series = (market.get("kalshi_ticker") or "").split("-")[0]
    return series or None


def tradeable_in(options: "Options", market: dict) -> bool:
    """Whether the auto trader may pick a market: its instrument group is on, and its kind of market
    in that group isn't switched off (off_types: the dropdown on the group's name)."""
    group = instrument_group(market)
    if group not in options.instrument_groups:
        return False
    if options.off_subgroups and subgroup(market) in options.off_subgroups:
        return False  # its league is switched off
    off = (options.off_types or {}).get(group)
    return not off or market_type(market) not in off


@dataclass
class Options:
    """The trading screen's settings tab (saved with the auto trader's settings):
    - paper latency: with it on, each new paper order (the page's and the auto trader's) reaches
      the paper book `paper_delay_ms` later, and fills against the prices then. Live orders are
      never held back: they have real latency;
    - the live cushion: how much worse than the price seen each live leg may fill, in cents (see
      live_orders.cushion). None: LIVE_CUSHION_CENTS, or 2;
    - skip risky prices (the auto trader, paper and live; see too_risky): a fast market, either
      platform's mid moving fast_move_cents or more within fast_seconds, and a book more than
      max_past_cents past the threshold. None: that check is off. With resting orders, a fast
      market pulls them;
    - the order type: "ioc" takes both platforms at once (immediate-or-cancel), "rest" keeps a
      post-only order resting on Polymarket priced off Kalshi and hedges each fill on Kalshi
      (trading/resting.py), with its settings: the edge it's priced for beyond Kalshi's fee, the worst
      a hedge may fill (cents past the Kalshi price it was priced against), unhedged contracts
      before it stops, markets with resting orders at once, the least time an order rests before
      it's moved, and how close to settlement (Bitcoin's) it stops resting;
    - the market hedge (live): when one leg fills and the other doesn't right away, the other is
      cancelled if it may still be working, then sent again at market for what's missing
      (live_orders.hedge_at_market), no worse than market_hedge_cents past the price seen for that
      leg (None: no cap);
    - the instrument groups it's active in (INSTRUMENT_GROUPS): it trades only markets in them, and in
      each only the kinds of market not switched off (off_types: group -> MARKET_TYPES keys left out);
    - the resting hold: a resting order stays put until Kalshi moves more than rest_hold_cents from
      the price it was priced against (trading/resting.py). None: off, kept fair on every move;
    - the least Kalshi depth (rest_min_depth): a resting order is pulled at once when Kalshi has less
      than this times its quantity from its best price to the hedge's worst (trading/resting.py);
    - the hedge step: a resting order's hedge on Kalshi is tried at its worst-hedge limit, then
      hedge_step_cents worse on each try after (live_orders.hedge_kalshi); with the market hedge
      on, what's still missing after the last try is sent at market;
    - per-group settings (group_options): an instrument group's own values for GROUP_KEYS, over the
      rest for its markets (for_group); a key not set for a group uses the value for all groups. The
      market hedge's switch and cap per group apply to resting orders' hedges (an IOC trade's market
      hedge uses the value for all groups);
    - the price range: it only trades (and only picks and rests orders on) markets where every
      platform's best YES bid is at least min_bid_cents and its best ask at most max_ask_cents (see
      outside_range); a side with no price fails it. None: no bound that side. And the middle band
      it skips: markets whose mid (market_mid) is from skip_mid_from_cents to skip_mid_to_cents
      (both set, or neither: off), and a second such band (skip_mid2_from_cents to skip_mid2_to_cents)."""
    paper_delay_on: bool = False
    paper_delay_ms: int = 250
    cushion_cents: float | None = None
    fast_move_cents: float | None = None
    fast_seconds: float = 2.0
    max_past_cents: float | None = None
    order_type: str = "ioc"
    rest_edge_cents: float = 3.0
    worst_hedge_cents: float = 2.0
    unhedged_cap: int = 0
    rest_markets: int = 3
    min_rest_ms: int = 2000
    settle_stop_seconds: int = 60
    market_hedge: bool = False
    market_hedge_cents: float | None = None
    instrument_groups: list[str] = field(default_factory=lambda: list(INSTRUMENT_GROUPS))
    rest_hold_cents: float | None = None
    hedge_step_cents: float = 2.0
    group_options: dict[str, dict] = field(default_factory=dict)
    min_bid_cents: float | None = None
    max_ask_cents: float | None = None
    skip_mid_from_cents: float | None = None
    skip_mid_to_cents: float | None = None
    skip_mid2_from_cents: float | None = None
    skip_mid2_to_cents: float | None = None
    off_types: dict[str, list[str]] = field(default_factory=dict)  # group -> kinds of market left out (MARKET_TYPES)
    # a group's own contracts a trade and edge (cents past the adjusted breakeven, IOC), set in group_options;
    # None: the auto trader's (Settings.quantity, Settings.edge: the settings tab's "All groups")
    quantity: int | None = None
    edge_cents: float | None = None
    # resting: the least Kalshi depth to hedge on, times the quantity, from its best price to the hedge's
    # worst (trading/resting.py); less pulls the order at once. None: off
    rest_min_depth: float | None = None
    # a fast market is sat out this many seconds after its last fast move, then traded and quoted again
    fast_pause_seconds: float = 0.0
    # the subgroups (leagues, SUBGROUP_IDS) switched off: their markets aren't traded though their group is on
    off_subgroups: list[str] = field(default_factory=list)
    # resting orders' dynamic settings (trading/resting.py's docstring), each None: off
    inplay_edge_cents: float | None = None  # the edge while a game is under way
    inplay_quantity: int | None = None  # contracts while a game is under way (0: none)
    edge_per_move: float | None = None  # edge cents added per cent Kalshi's mid moved within fast_seconds
    edge_per_spread: float | None = None  # edge cents added per cent of Kalshi's spread past 1¢
    late_edge_cents: float | None = None  # edge cents added within late_seconds of settlement (known: Bitcoin's)
    late_seconds: int | None = None
    depth_share: float | None = None  # an order at most this share of Kalshi's depth to the hedge's worst
    max_imbalance: float | None = None  # skip a side with this many times more at the top against it on Polymarket
    fill_cooldown_seconds: float | None = None  # no resting orders in a market this long after its fill
    market_loss_limit: float | None = None  # dollars: a market losing this much today rests no more
    day_loss_limit: float | None = None  # dollars: all markets together losing this much today: no more resting (all groups')
    # an IOC trade only with at least this many contracts at or better than its price, both platforms together (None: any)
    min_fill_contracts: float | None = None

    def delay(self, live: bool) -> int:
        """Milliseconds to hold a new order back: none for a live one, or with paper latency off."""
        return self.paper_delay_ms if self.paper_delay_on and not live else 0


def check_options(paper_delay_on: bool, paper_delay_ms, cushion_cents, fast_move_cents=None, fast_seconds=2.0,
                  max_past_cents=None, order_type="ioc", rest_edge_cents=3.0, worst_hedge_cents=2.0, unhedged_cap=0,
                  rest_markets=3, min_rest_ms=2000, settle_stop_seconds=60, market_hedge=False,
                  market_hedge_cents=None, instrument_groups=None, rest_hold_cents=None, hedge_step_cents=2.0,
                  group_options=None, min_bid_cents=None, max_ask_cents=None, skip_mid_from_cents=None,
                  skip_mid_to_cents=None, skip_mid2_from_cents=None, skip_mid2_to_cents=None, off_types=None, quantity=None, edge_cents=None,
                  rest_min_depth=None, fast_pause_seconds=0.0, off_subgroups=None, inplay_edge_cents=None, inplay_quantity=None,
                  edge_per_move=None, edge_per_spread=None, late_edge_cents=None, late_seconds=None, depth_share=None,
                  max_imbalance=None, fill_cooldown_seconds=None, market_loss_limit=None, day_loss_limit=None,
                  min_fill_contracts=None) -> Options:
    """Options, checked (raises ValueError). `group_options`: each group's own values (see for_group),
    each checked as the settings that group's markets would trade under."""
    from trading import live_orders
    if paper_delay_ms != int(paper_delay_ms) or not 0 <= paper_delay_ms <= MAX_DELAY_MS:
        raise ValueError(f"the paper latency must be a whole number of milliseconds, 0 to {MAX_DELAY_MS}")
    if cushion_cents is not None and not 0 <= cushion_cents <= live_orders.MAX_CUSHION_CENTS:
        raise ValueError(f"the cushion must be 0 to {live_orders.MAX_CUSHION_CENTS} cents")
    if fast_move_cents is not None and not 0 < fast_move_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the fast-market move must be above 0 and at most {MAX_GUARD_CENTS:g} cents")
    if not 0 < fast_seconds <= MAX_FAST_SECONDS:
        raise ValueError(f"the fast-market window must be above 0 and at most {MAX_FAST_SECONDS:g} seconds")
    if max_past_cents is not None and not 0 <= max_past_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the most past the threshold must be 0 to {MAX_GUARD_CENTS:g} cents")
    if order_type not in ORDER_TYPES:
        raise ValueError(f"the order type must be one of {', '.join(ORDER_TYPES)}")
    if not 0 <= rest_edge_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the resting edge must be 0 to {MAX_GUARD_CENTS:g} cents")
    if not 0 <= worst_hedge_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the worst hedge must be 0 to {MAX_GUARD_CENTS:g} cents")
    whole = lambda v, low, high: v == int(v) and low <= v <= high
    if not whole(unhedged_cap, 0, MAX_UNHEDGED_CAP):
        raise ValueError(f"the unhedged cap must be a whole number of contracts, 0 to {MAX_UNHEDGED_CAP}")
    if not whole(rest_markets, 1, MAX_TOP):
        raise ValueError(f"the markets with resting orders must be 1 to {MAX_TOP}")
    if not whole(min_rest_ms, 0, MAX_REST_MS):
        raise ValueError(f"the least rest must be a whole number of milliseconds, 0 to {MAX_REST_MS}")
    if not whole(settle_stop_seconds, 0, MAX_SETTLE_STOP_SECONDS):
        raise ValueError(f"the stop before settlement must be a whole number of seconds, 0 to {MAX_SETTLE_STOP_SECONDS}")
    if market_hedge_cents is not None and not 0 <= market_hedge_cents <= MAX_HEDGE_CAP_CENTS:
        raise ValueError(f"the market hedge's worst price must be 0 to {MAX_HEDGE_CAP_CENTS:g} cents past the price seen")
    if rest_hold_cents is not None and not 0 <= rest_hold_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the resting hold must be 0 to {MAX_GUARD_CENTS:g} cents")
    if not 0 <= hedge_step_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the hedge step must be 0 to {MAX_GUARD_CENTS:g} cents")
    for name, value in (("lowest bid", min_bid_cents), ("highest ask", max_ask_cents)):
        if value is not None and not 0 <= value <= 100:
            raise ValueError(f"the {name} must be 0 to 100 cents")
    if min_bid_cents is not None and max_ask_cents is not None and min_bid_cents > max_ask_cents:
        raise ValueError("the lowest bid must be at most the highest ask")
    for name, start, end in (("band to skip", skip_mid_from_cents, skip_mid_to_cents),
                             ("second band to skip", skip_mid2_from_cents, skip_mid2_to_cents)):
        if (start is None) != (end is None):
            raise ValueError(f"the {name} needs both ends, or neither")
        if start is not None and not 0 <= start <= end <= 100:
            raise ValueError(f"the {name} must be from 0 to 100 cents, its start at most its end")
    if quantity is not None and (quantity != int(quantity) or not 0 <= quantity <= MAX_QUANTITY):
        raise ValueError(f"the quantity must be a whole number of contracts, 0 to {MAX_QUANTITY}")
    if edge_cents is not None and not 0 <= edge_cents <= MAX_EDGE * 100:
        raise ValueError(f"the edge must be 0 to {MAX_EDGE * 100:g} cents")
    if rest_min_depth is not None and not 0 < rest_min_depth <= MAX_MIN_DEPTH:
        raise ValueError(f"the least Kalshi depth must be above 0 and at most {MAX_MIN_DEPTH} times the quantity")
    if fast_pause_seconds is None or not 0 <= fast_pause_seconds <= MAX_FAST_PAUSE_SECONDS:
        raise ValueError(f"the fast-market pause must be 0 to {MAX_FAST_PAUSE_SECONDS} seconds")
    if inplay_edge_cents is not None and not 0 <= inplay_edge_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the in-play edge must be 0 to {MAX_GUARD_CENTS:g} cents")
    if inplay_quantity is not None and (inplay_quantity != int(inplay_quantity) or not 0 <= inplay_quantity <= MAX_QUANTITY):
        raise ValueError(f"the in-play quantity must be a whole number of contracts, 0 to {MAX_QUANTITY}")
    for name, value in (("edge per cent moved", edge_per_move), ("edge per cent of spread", edge_per_spread)):
        if value is not None and not 0 <= value <= MAX_EDGE_PER:
            raise ValueError(f"the {name} must be 0 to {MAX_EDGE_PER:g} cents")
    if late_edge_cents is not None and not 0 <= late_edge_cents <= MAX_GUARD_CENTS:
        raise ValueError(f"the late edge must be 0 to {MAX_GUARD_CENTS:g} cents")
    if late_seconds is not None and (late_seconds != int(late_seconds) or not 0 <= late_seconds <= MAX_SETTLE_STOP_SECONDS):
        raise ValueError(f"the late window must be a whole number of seconds, 0 to {MAX_SETTLE_STOP_SECONDS}")
    if depth_share is not None and not 0 < depth_share <= 1:
        raise ValueError("the share of Kalshi's depth must be above 0 and at most 1")
    if max_imbalance is not None and not 1 <= max_imbalance <= MAX_IMBALANCE:
        raise ValueError(f"the most book imbalance must be 1 to {MAX_IMBALANCE:g} times")
    if fill_cooldown_seconds is not None and not 0 <= fill_cooldown_seconds <= MAX_COOLDOWN_SECONDS:
        raise ValueError(f"the cooldown after a fill must be 0 to {MAX_COOLDOWN_SECONDS} seconds")
    for name, value in (("market loss limit", market_loss_limit), ("day loss limit", day_loss_limit)):
        if value is not None and not 0 < value <= MAX_LOSS_LIMIT:
            raise ValueError(f"the {name} must be above $0 and at most ${MAX_LOSS_LIMIT:,.0f}")
    if min_fill_contracts is not None and not 0 < min_fill_contracts <= MAX_QUANTITY:
        raise ValueError(f"the least fill must be above 0 and at most {MAX_QUANTITY} contracts")
    if unknown := [s for s in (off_subgroups or []) if s not in SUBGROUP_IDS]:
        raise ValueError(f"unknown subgroups: {', '.join(map(str, unknown))}")
    groups = list(INSTRUMENT_GROUPS) if instrument_groups is None else list(instrument_groups)
    if unknown := [g for g in groups if g not in INSTRUMENT_GROUPS]:
        raise ValueError(f"unknown instrument groups: {', '.join(map(str, unknown))}")
    groups = [g for g in INSTRUMENT_GROUPS if g in groups]  # in order, once each
    cents = lambda v: None if v is None else round(float(v), 2)
    options = Options(bool(paper_delay_on), int(paper_delay_ms), cents(cushion_cents), cents(fast_move_cents),
                      round(float(fast_seconds), 2), cents(max_past_cents), order_type, cents(rest_edge_cents),
                      cents(worst_hedge_cents), int(unhedged_cap), int(rest_markets), int(min_rest_ms), int(settle_stop_seconds),
                      bool(market_hedge), cents(market_hedge_cents), groups, cents(rest_hold_cents), cents(hedge_step_cents),
                      min_bid_cents=cents(min_bid_cents), max_ask_cents=cents(max_ask_cents),
                      skip_mid_from_cents=cents(skip_mid_from_cents), skip_mid_to_cents=cents(skip_mid_to_cents),
                      skip_mid2_from_cents=cents(skip_mid2_from_cents), skip_mid2_to_cents=cents(skip_mid2_to_cents),
                      quantity=None if quantity is None else int(quantity), edge_cents=cents(edge_cents),
                      rest_min_depth=cents(rest_min_depth), fast_pause_seconds=round(float(fast_pause_seconds), 1),
                      off_subgroups=[s for s in SUBGROUP_IDS if s in (off_subgroups or [])],
                      inplay_edge_cents=cents(inplay_edge_cents), inplay_quantity=None if inplay_quantity is None else int(inplay_quantity),
                      edge_per_move=cents(edge_per_move), edge_per_spread=cents(edge_per_spread), late_edge_cents=cents(late_edge_cents),
                      late_seconds=None if late_seconds is None else int(late_seconds), depth_share=cents(depth_share),
                      max_imbalance=cents(max_imbalance), fill_cooldown_seconds=None if fill_cooldown_seconds is None else round(float(fill_cooldown_seconds), 1),
                      market_loss_limit=cents(market_loss_limit), day_loss_limit=cents(day_loss_limit),
                      min_fill_contracts=cents(min_fill_contracts))
    off: dict[str, list[str]] = {}
    for group, keys in (off_types or {}).items():
        if group not in MARKET_TYPES:
            raise ValueError(f"{INSTRUMENT_GROUPS.get(group, group)} has no kinds of market to switch off")
        known = [k for k, _ in MARKET_TYPES[group]]
        if not isinstance(keys, (list, tuple)) or (unknown := [k for k in keys if k not in known]):
            raise ValueError(f"{INSTRUMENT_GROUPS[group]}: unknown kinds of market: {', '.join(map(str, unknown if isinstance(keys, (list, tuple)) else [keys]))}")
        if keys:
            off[group] = [k for k in known if k in keys]  # in order, once each
    options.off_types = {g: off[g] for g in MARKET_TYPES if g in off}
    checked: dict[str, dict] = {}
    given = group_options or {}
    for group, values in given.items():
        if group not in OPTION_SCOPES:
            raise ValueError(f"unknown instrument group: {group}")
        if not isinstance(values, dict):
            raise ValueError(f"{scope_name(group)}'s settings must be a set of values")
        if unknown := [k for k in values if k not in GROUP_KEYS]:
            raise ValueError(f"these can't be set per group: {', '.join(map(str, unknown))}")
        if not values:
            continue
        # checked as the markets it covers trade: over its family's and group's own values
        parent = next((g for g, subs in SUBGROUPS.items() if group in dict(subs)), None)
        above = [BTC_FAMILY] if group in BTC_GROUP_IDS else [parent] if parent else []
        mine = {k: v for k, v in asdict(options).items() if k not in ("group_options", "off_types", "off_subgroups")}
        for scope in above:
            mine |= given.get(scope) or {}
        mine |= values
        try:
            merged = check_options(**mine)
        except ValueError as error:
            raise ValueError(f"{scope_name(group)}: {error}") from error
        checked[group] = {k: getattr(merged, k) for k in GROUP_KEYS if k in values}
    options.group_options = {g: checked[g] for g in OPTION_SCOPES if g in checked}  # in order
    return options


# The settings an instrument group can have its own value for (Options.group_options): the resting
# orders' and the risky-price skips'. The rest (the order type, the groups on, markets at once, the
# unhedged cap, the cushion, paper latency) are the same for every group.
GROUP_KEYS = ("rest_edge_cents", "worst_hedge_cents", "hedge_step_cents", "rest_hold_cents", "min_rest_ms",
              "settle_stop_seconds", "market_hedge", "market_hedge_cents", "fast_move_cents", "fast_seconds",
              "max_past_cents", "min_bid_cents", "max_ask_cents",
              "skip_mid_from_cents", "skip_mid_to_cents", "skip_mid2_from_cents", "skip_mid2_to_cents",
              "quantity", "edge_cents", "rest_min_depth", "fast_pause_seconds",
              "inplay_edge_cents", "inplay_quantity", "edge_per_move", "edge_per_spread", "late_edge_cents", "late_seconds",
              "depth_share", "max_imbalance", "fill_cooldown_seconds", "market_loss_limit", "min_fill_contracts")


def for_group(options: Options, group: str | None, sub: str | None = None) -> Options:
    """The settings a market in `group` (and subgroup `sub`) trades under: its subgroup's own values over
    its group's, over Bitcoin's family's (a Bitcoin group), over the rest."""
    if not options.group_options:
        return options
    values: dict = {}
    for scope in scope_chain(group, sub):
        values |= options.group_options.get(scope) or {}
    return replace(options, **values) if values else options


def load_options() -> Options:
    if not stored():
        return Options()
    with db.pooled_connection() as connection:
        row = connection.execute(LOAD_OPTIONS).fetchone()
    if not row:
        return Options()
    number = lambda v: None if v is None else float(v)
    return Options(bool(row[0]), int(row[1]), number(row[2]), number(row[3]), float(row[4]), number(row[5]),
                   str(row[6]), float(row[7]), float(row[8]), int(row[9]), int(row[10]), int(row[11]), int(row[12]),
                   bool(row[13]), number(row[14]),
                   # None: never set, so every group (a group added later is on too)
                   list(INSTRUMENT_GROUPS) if row[15] is None else [g for g in row[15] if g in INSTRUMENT_GROUPS],
                   number(row[16]), 2.0 if row[17] is None else float(row[17]),
                   # each group's own values, as saved (checked when saved); a group or key no longer known is left out
                   {g: {k: v for k, v in values.items() if k in GROUP_KEYS}
                    for g, values in (row[18] or {}).items() if g in OPTION_SCOPES and isinstance(values, dict)},
                   number(row[19]), number(row[20]), number(row[21]), number(row[22]), number(row[23]), number(row[24]),
                   # each group's kinds of market switched off, as saved; a kind no longer known is left out
                   {g: [k for k, _ in MARKET_TYPES[g] if k in keys] for g, keys in (row[25] or {}).items()
                    if g in MARKET_TYPES and isinstance(keys, list)},
                   rest_min_depth=number(row[26]), fast_pause_seconds=float(row[27] or 0),
                   off_subgroups=[s for s in SUBGROUP_IDS if s in (row[28] or [])],
                   # the dynamic settings, as saved (checked when saved); a key no longer known is left out
                   **{k: v for k, v in (row[29] or {}).items() if k in DYNAMIC_KEYS})


def save_options(options: Options) -> None:
    if stored():
        with db.pooled_connection() as connection:
            from psycopg.types.json import Jsonb
            connection.execute(SAVE_OPTIONS, asdict(options) | {"group_options": Jsonb(options.group_options),
                                                                "dynamic_options": Jsonb({k: getattr(options, k) for k in DYNAMIC_KEYS}),
                                                                "off_types": Jsonb(options.off_types)})


def save(settings: Settings) -> None:
    if stored():
        with db.pooled_connection() as connection:
            connection.execute(SAVE_SETTINGS, asdict(settings))
