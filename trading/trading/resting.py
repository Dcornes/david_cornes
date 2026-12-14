"""Resting orders: the auto trader's other order type (the settings tab's "Rest on Polymarket, take
on Kalshi"; reports/Resting on Polymarket design.md).

Taking both platforms at once lost a speed race on 2026-12-10: an "edge" was mostly Polymarket's
quote lagging a sharp move, pulled by its market makers before an order could reach it, while
Kalshi (100,000+ contracts at a price) filled every time. So instead the auto trader keeps its own
post-only limit order resting on Polymarket, priced so it's profitable against Kalshi's price now,
and when someone fills it, hedges that fill on Kalshi at once.

For each market it trades, two orders can rest (prices in the shown team's YES terms):
- "buy" on Polymarket at   floor(Kalshi bid − Kalshi's taker fee there − edge), hedged by selling on Kalshi;
- "sell" on Polymarket at  ceil(Kalshi ask + Kalshi's taker fee there + edge), hedged by buying on Kalshi;
rounded to the cent, never crossing Polymarket's book (one cent inside it at most; post-only also
makes Polymarket refuse one that would take), and only with at least the quantity at Kalshi's
price to hedge against. Polymarket US charges a maker no fee at this account's volume.

On every price change (update) each order is kept fair:
- pulled at once when Kalshi moved so that its price no longer clears the edge, when the market
  can't be quoted (the caller's reason: a fast market, near settlement, a platform down, not
  enough money), or when Kalshi lacks the depth to hedge;
- kept through a gap in Kalshi's depth (no price, or less than the quantity at it) shorter than
  DEPTH_GRACE_SECONDS, then pulled;
- moved (cancelled, then placed again at the new price once the cancel is confirmed, as
  Polymarket advises: placing first could leave both live) when its price could improve by a cent
  or more and it has rested at least min_rest_ms.
With a hold (the settings tab's rest_hold_cents), an order stays put, neither moved nor pulled for
Kalshi's price, until Kalshi has moved more than that many cents from the price it was priced
against: fewer orders and cancels, but while Kalshi is within the hold the order may clear up to
that much less than the edge (and its hedge is allowed that much further, so a fill still hedges).

A fill (Polymarket's order stream live, Polymarket's book trading through the price on paper) is
handed to the caller to hedge on Kalshi at the quote's Kalshi price or better, down to
worst_hedge_cents worse. A hedge that doesn't fill in full leaves contracts unhedged: that market
gets no more resting orders, and once more than unhedged_cap contracts are unhedged the auto
trader stops (which pulls every order).

Dynamic settings (each off while unset; trading/auto_trader.py's Options):
- in play (a game past its start): its own edge (inplay_edge_cents) and quantity (inplay_quantity; 0: no
  resting orders in play);
- the edge grows with the market: edge_per_move cents for each cent Kalshi's mid moved within
  fast_seconds, edge_per_spread for each cent of Kalshi's spread past 1¢, and late_edge_cents within
  late_seconds of settlement (a market whose settlement is known: Bitcoin's);
- the size follows Kalshi's depth: at most depth_share of what Kalshi has from its best price to the
  hedge's worst (whole contracts; under one, no order);
- a side is skipped while Polymarket's book leans against it: more than max_imbalance times as much at
  the top on the other side (a buy: offered against bid) as on its own;
- a market cools down for fill_cooldown_seconds after each fill (both its orders pulled: fills come in
  runs, from someone who knows more);
- loss limits for the day (local midnight): a market with net P/L at or under −market_loss_limit
  dollars, or all markets together at or under −day_loss_limit, gets no more resting orders.

The class holds the state and decides; the caller (GameBroadcaster, in trading/resting_orders.py) does the sending
through the callbacks given to it.
"""

import logging
import math
from datetime import date
import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field

log = logging.getLogger(__name__)

TICK = 0.01
ACTIONS = ("buy", "sell")  # on Polymarket
# Kalshi's depth missing for less than this keeps an order resting (its book's best level flickers:
# on 2026-12-11 hundreds of orders a minute were placed and pulled over a 1-contract gap). A fill
# meanwhile may find nothing on Kalshi to hedge on.
DEPTH_GRACE_SECONDS = float(os.environ.get("REST_DEPTH_GRACE_SECONDS") or 1.5)
DEPTH_GAPS = ("not enough at Kalshi's", "no Kalshi bid", "no Kalshi ask")
MAX_PLACES_PER_MINUTE = int(os.environ.get("REST_MAX_PLACES_PER_MINUTE") or 120)  # live: past this it stops itself
SEEN_EXECUTIONS = 5000


@dataclass
class Quote:
    """A resting order on Polymarket (paper or live)."""

    symbol: str
    action: str  # on Polymarket: buy or sell (the shown team's contracts)
    price: float  # its limit, the shown team's terms
    quantity: float
    kalshi_price: float  # the Kalshi price it was priced against (and its hedge is limited from)
    live: bool
    state: str = "placing"  # placing, resting, cancelling, done
    order_id: str | None = None  # Polymarket US's (live), or "paper-N"
    filled: float = 0.0
    placed_at: float = field(default_factory=time.monotonic)
    cancel_wanted: str | None = None  # pull it as soon as it's placed: why
    why: str | None = None  # why it was pulled
    is_yes: bool = True  # Polymarket's market is the shown team's YES (else its prices are 1 − ours)
    gap_since: float | None = None  # Kalshi's depth to hedge on has been missing since (monotonic)
    placed_wall: float = field(default_factory=time.time)  # when it was placed (epoch seconds), for its log row
    checked: bool = False  # its fills were read from Polymarket's REST API (the order stream was down): later executions are ignored

    def left(self) -> float:
        return round(self.quantity - self.filled, 6)

    def state_dict(self) -> dict:
        return {"symbol": self.symbol, "action": self.action, "price": self.price, "quantity": self.quantity,
                "filled": self.filled, "kalshi_price": self.kalshi_price, "live": self.live, "state": self.state,
                "order_id": self.order_id}


def kalshi_fee(price: float, rate: float) -> float:
    """Kalshi's taker fee for a contract at `price`, rounded up to a hundredth of a cent as Kalshi does."""
    return math.ceil(rate * price * (1 - price) * 10_000 - 1e-6) / 10_000


def quote_price(action: str, quotes: dict, kalshi_rate: float | None, edge: float, quantity: float) -> tuple[float | None, float | str]:
    """(price, the Kalshi price it's against) for a resting order to `action` on Polymarket, or
    (None, why not). `quotes`: platform -> {bid, bid_quantity, ask, ask_quantity}."""
    if kalshi_rate is None:
        return None, "Kalshi's fee rate isn't known"
    k, p = quotes.get("Kalshi") or {}, quotes.get("Polymarket") or {}
    if action == "buy":
        kalshi, size = k.get("bid"), k.get("bid_quantity")
        if kalshi is None or not 0 < kalshi < 1:
            return None, "no Kalshi bid to hedge on"
        if (size or 0) < quantity - 1e-9:
            return None, "not enough at Kalshi's bid to hedge on"
        price = math.floor(round((kalshi - kalshi_fee(kalshi, kalshi_rate) - edge) / TICK, 6)) * TICK
        if p.get("ask") is not None:
            price = min(price, math.ceil(round(p["ask"] / TICK, 6)) * TICK - TICK)  # a cent below its ask, at most
        price = round(price, 2)
        if price < TICK:
            return None, "no profitable price"
        return price, kalshi
    kalshi, size = k.get("ask"), k.get("ask_quantity")
    if kalshi is None or not 0 < kalshi < 1:
        return None, "no Kalshi ask to hedge on"
    if (size or 0) < quantity - 1e-9:
        return None, "not enough at Kalshi's ask to hedge on"
    price = math.ceil(round((kalshi + kalshi_fee(kalshi, kalshi_rate) + edge) / TICK, 6)) * TICK
    if p.get("bid") is not None:
        price = max(price, math.floor(round(p["bid"] / TICK, 6)) * TICK + TICK)  # a cent above its bid, at least
    price = round(price, 2)
    if price > 1 - TICK:
        return None, "no profitable price"
    return price, kalshi


def hedge_limit(quote: Quote, worst_cents: float, hold_cents: float | None = None) -> float:
    """The worst price its hedge may fill at on Kalshi: selling (after buying on Polymarket) down to
    worst_cents below the Kalshi bid it was priced against, buying up to worst_cents above the ask;
    with a hold, that much further too (Kalshi may have moved that far while the order stayed put)."""
    worst = (worst_cents + (hold_cents or 0)) / 100
    limit = quote.kalshi_price - worst if quote.action == "buy" else quote.kalshi_price + worst
    return round(min(0.99, max(0.01, limit)), 2)


def depth_within(levels: dict | None, action: str, limit: float) -> float | None:
    """Contracts on Kalshi a resting order's hedge could take up to its worst price `limit`: for a
    Polymarket sell (hedged by buying on Kalshi) the asks at or below it, for a buy the bids at or
    above it. `levels`: Kalshi's {"bids": [(price, size)], "asks": [...]}; None: not known."""
    if not levels:
        return None
    if action == "sell":
        return round(sum(size for price, size in levels.get("asks", []) if price <= limit + 1e-9), 6)
    return round(sum(size for price, size in levels.get("bids", []) if price >= limit - 1e-9), 6)


def worse(quote: Quote, wanted: float) -> bool:
    """Whether its price no longer clears the edge: a buy above the price wanted now, a sell below."""
    return quote.price > wanted + 1e-9 if quote.action == "buy" else quote.price < wanted - 1e-9


def setting(options, name: str):
    """A dynamic setting's value (None: off), on Options or anything like it."""
    return getattr(options, name, None)


def edge_for(options, quotes: dict, in_play: bool, settles_in: float | None, kalshi_move: float) -> float:
    """The edge (cents) a resting order is priced for now: in play's own, or the edge, plus what the
    market adds (see the module's docstring)."""
    own = setting(options, "inplay_edge_cents")
    edge = own if in_play and own is not None else options.rest_edge_cents
    if per := setting(options, "edge_per_move"):
        edge += per * kalshi_move * 100
    if per := setting(options, "edge_per_spread"):
        k = quotes.get("Kalshi") or {}
        if k.get("bid") is not None and k.get("ask") is not None:
            edge += per * max(0.0, (k["ask"] - k["bid"]) * 100 - 1)
    late, late_seconds = setting(options, "late_edge_cents"), setting(options, "late_seconds")
    if late and late_seconds and settles_in is not None and settles_in < late_seconds:
        edge += late
    return round(edge, 2)


def sized(action: str, quotes: dict, options, quantity: float, kalshi_depth: dict | None) -> float:
    """Contracts to rest: the quantity, or with depth_share, at most that share of Kalshi's depth from
    its best price to the hedge's worst (whole contracts)."""
    share = setting(options, "depth_share")
    if not share or not kalshi_depth:
        return quantity
    k = quotes.get("Kalshi") or {}
    best = k.get("bid") if action == "buy" else k.get("ask")
    if best is None:
        return quantity  # quote_price says why not
    worst = (options.worst_hedge_cents + (setting(options, "rest_hold_cents") or 0)) / 100
    limit = round(best + worst if action == "sell" else best - worst, 2)
    depth = depth_within(kalshi_depth, action, limit) or 0.0
    return min(quantity, math.floor(depth * share + 1e-9))


def leaning(action: str, quotes: dict, most: float | None, mine: "Quote | None" = None) -> str | None:
    """Why not to rest this side now, with Polymarket's book leaning against it (more than `most` times as
    much at the top on the other side as on its own), or None. `mine`: our own order on this side: live and
    at the top, it's in the book's size there, and isn't the market's (resting a cent inside the book, it's
    often all there is at the top: counted, the book looked to lean against it, it was pulled, the book
    was back to normal, it was placed again, hundreds of times a minute, on 2026-12-14). Alone at the top,
    there's nothing to judge by: it stays."""
    if not most:
        return None
    p = quotes.get("Polymarket") or {}
    own, other = (p.get("bid_quantity"), p.get("ask_quantity")) if action == "buy" else (p.get("ask_quantity"), p.get("bid_quantity"))
    top = p.get("bid") if action == "buy" else p.get("ask")
    if (own and mine is not None and mine.live and mine.state in ("placing", "resting", "cancelling") and top is not None
            and abs(top - mine.price) < 1e-9):
        own = round(own - mine.left(), 6)
        if own <= 1e-9:
            return None
    if not own or not other or other / own <= most + 1e-9:
        return None
    return f"Polymarket's book leans against a {action}: {other / own:.1f}× as much {'offered' if action == 'buy' else 'bid'}"


class Rester:
    """Resting orders' state and decisions. The callbacks:
    - place(quote): send it (live: answer with placed; paper: it rests at once);
    - cancel(quote): pull it (live: answer with cancelled);
    - filled(quote, shares, price): some of it filled at `price` (the shown team's terms): record it
      and hedge it on Kalshi, then answer with hedged;
    - stop(reason): stop the auto trader (which calls pull_all)."""

    def __init__(self, place: Callable[[Quote], None], cancel: Callable[[Quote], None],
                 filled: Callable[[Quote, float, float], None], stop: Callable[[str], None],
                 ended: Callable[[Quote], None] | None = None, opened: Callable[[Quote], None] | None = None) -> None:
        self.place, self.cancel, self.on_fill, self.stop, self.ended = place, cancel, filled, stop, ended
        self.opened = opened  # a live order is resting on Polymarket (rest_log.opened: resting_open)
        self.thin: dict[tuple[str, str], float] = {}  # (symbol, action) -> when Kalshi's depth was last too thin (monotonic)
        self.quotes: dict[tuple[str, str], Quote] = {}  # (symbol, action) -> its order not done yet
        self.by_order: dict[str, Quote] = {}  # Polymarket order id -> its quote (done ones too, for late fills)
        self.early: dict[str, list[dict]] = {}  # executions of orders whose placing isn't answered yet
        self.seen: deque = deque(maxlen=SEEN_EXECUTIONS)  # executions handled (the stream may resend)
        self.hedging = 0.0  # contracts whose hedge is on its way
        self.unhedged = 0.0  # contracts whose hedge didn't fill
        self.stopped: dict[str, str] = {}  # symbol -> why it gets no more resting orders
        self.notes: dict[str, str] = {}  # symbol -> what it's doing there, for the screen
        self.places: deque = deque()  # when live orders were placed (monotonic), for the runaway check
        self._paper_ids = 0
        self.clock: Callable[[], float] = time.monotonic  # the backtest's replay sets its own
        self.last_fill: dict[str, float] = {}  # symbol -> its last fill (clock), for the cooldown
        self.pnl: dict[str, float] = {}  # symbol -> its resting fills' net P/L today (book)
        self.day_pnl = 0.0
        self.pnl_day: date | None = None

    # --- deciding, on every price change ---

    def update(self, symbol: str, quotes: dict, kalshi_rate: float | None, options, quantity: float, live: bool,
               blocked: str | None = None, now: float | None = None, kalshi_depth: dict | None = None,
               in_play: bool = False, settles_in: float | None = None, kalshi_move: float = 0.0) -> str | None:
        """Keep the market's resting orders fair for these prices (see the module's docstring).
        `blocked`: why it can't have resting orders now (pulls them), or None. `kalshi_depth`: Kalshi's
        levels, for the least depth (options.rest_min_depth) and the size by depth (depth_share).
        `in_play`: a game under way; `settles_in`: seconds to its settlement, if known; `kalshi_move`:
        how far Kalshi's mid moved within fast_seconds (dollars). Returns what it's doing."""
        now = time.monotonic() if now is None else now
        inplay_quantity = setting(options, "inplay_quantity")
        if in_play and inplay_quantity is not None:
            quantity = inplay_quantity
        why = blocked or self.stopped.get(symbol) or self.limits(symbol, options, now) or (
            "not resting in play (in-play quantity 0)" if quantity < 1 else None)
        edge = edge_for(options, quotes, in_play, settles_in, kalshi_move)
        notes = []
        for action in ACTIONS:
            quote = self.quotes.get((symbol, action))
            if quote is not None and quote.live != live:
                why = why or "switched between paper and live"
            size = quantity if why else sized(action, quotes, options, quantity, kalshi_depth)
            if why:
                wanted, against = None, why
            elif size < 1:
                wanted, against = None, f"thin Kalshi depth: under 1 contract at {setting(options, 'depth_share'):g} of it"
            else:
                wanted, against = quote_price(action, quotes, kalshi_rate, edge / 100, size)
            if wanted is not None:
                wanted, against = self._depth_check(symbol, action, wanted, against, options, size, now, kalshi_depth, quote)
            if wanted is not None and (lean := leaning(action, quotes, setting(options, "max_imbalance"), quote)):
                wanted, against = None, lean
            if quote is not None and not why and wanted is None and str(against).startswith(DEPTH_GAPS):
                quote.gap_since = now if quote.gap_since is None else quote.gap_since
                if now - quote.gap_since < DEPTH_GRACE_SECONDS and quote.state in ("placing", "resting"):
                    notes.append(f"{quote.action} {quote.left():g} at {quote.price:.2f}: resting through a gap in Kalshi's depth ({against})")
                    continue
            elif quote is not None and wanted is not None:
                quote.gap_since = None
            if quote is not None:
                notes.append(self._keep(quote, wanted, against, options.min_rest_ms / 1000, now,
                                        (getattr(options, "rest_hold_cents", None) or 0) / 100))
                continue
            if wanted is None:
                notes.append(f"{action}: {against}")
                continue
            if not any(s == symbol for s, _ in self.quotes) and len(self.symbols()) >= options.rest_markets:
                notes.append(f"{action}: {options.rest_markets} markets have resting orders already")
                continue
            if live and self._runaway(now):
                return self.notes.get(symbol)
            notes.append(self._place(symbol, action, wanted, against, size, live, now))
        if edge != options.rest_edge_cents:
            notes.append(f"edge {edge:g}¢")
        self.notes[symbol] = "; ".join(notes)
        return self.notes[symbol]

    def limits(self, symbol: str, options, now: float) -> str | None:
        """Why the market rests nothing now for its own results, or None: cooling down after a fill, or
        past a loss limit for the day."""
        cooldown, last = setting(options, "fill_cooldown_seconds"), self.last_fill.get(symbol)
        if cooldown and last is not None and self.clock() - last < cooldown:
            return f"cooling down after a fill: {cooldown - (self.clock() - last):.0f} s more"
        self._new_day()
        market_limit, day_limit = setting(options, "market_loss_limit"), setting(options, "day_loss_limit")
        lost = self.pnl.get(symbol, 0.0)
        if market_limit and lost <= -market_limit + 1e-9:
            return f"lost ${-lost:.2f} in this market today (limit ${market_limit:g})"
        if day_limit and self.day_pnl <= -day_limit + 1e-9:
            return f"lost ${-self.day_pnl:.2f} today in all (limit ${day_limit:g})"
        return None

    def _new_day(self) -> None:
        today = date.today()
        if self.pnl_day != today:
            self.pnl_day, self.pnl, self.day_pnl = today, {}, 0.0

    def book(self, symbol: str, pnl: float) -> None:
        """A resting fill's net P/L (once its hedge is answered), for the loss limits."""
        self._new_day()
        self.pnl[symbol] = round(self.pnl.get(symbol, 0.0) + pnl, 6)
        self.day_pnl = round(self.day_pnl + pnl, 6)

    def _depth_check(self, symbol: str, action: str, wanted: float, against: float, options, quantity: float,
                     now: float, kalshi_depth: dict | None, quote: Quote | None) -> tuple[float | None, float | str]:
        """The least Kalshi depth (options.rest_min_depth, times the quantity): (None, why) if there's
        less than that on Kalshi from its best price to the hedge's worst (the Kalshi price, worse by
        the worst hedge and the hold), which pulls a resting order at once; and after that, no new
        order until it has stayed enough for min_rest_ms, so a book around the line doesn't place
        and pull over and over. Otherwise (wanted, against) as they were."""
        times = getattr(options, "rest_min_depth", None)
        if not times:
            return wanted, against
        need = round(times * quantity, 6)
        worst = (options.worst_hedge_cents + (getattr(options, "rest_hold_cents", None) or 0)) / 100
        limit = round(against + worst if action == "sell" else against - worst, 2)
        depth = depth_within(kalshi_depth, action, limit)
        key = (symbol, action)
        if depth is not None and depth < need - 1e-9:
            self.thin[key] = now
            return None, f"thin Kalshi depth: {depth:g} to hedge on up to {limit:.2f}, under {need:g}"
        since = self.thin.get(key)
        if since is not None:
            if now - since < options.min_rest_ms / 1000:
                if quote is None:
                    return None, f"thin Kalshi depth a moment ago: waiting {options.min_rest_ms / 1000:g} s"
            else:
                del self.thin[key]
        return wanted, against

    def _keep(self, quote: Quote, wanted: float | None, against, min_rest: float, now: float, hold: float = 0.0) -> str:
        """Keep, move or pull a quote not done yet. `hold` (dollars): leave it be while Kalshi is
        within that much of the price it was priced against."""
        held = bool(hold) and wanted is not None and abs(against - quote.kalshi_price) <= hold + 1e-9
        if quote.state == "placing":
            if wanted is None or (worse(quote, wanted) and not held):
                quote.cancel_wanted = against if wanted is None else "Kalshi moved"
            return f"{quote.action} {quote.left():g} at {quote.price:.2f}: placing"
        if quote.state == "cancelling":
            return f"{quote.action} at {quote.price:.2f}: cancelling ({quote.why})"
        if wanted is None:
            self._pull(quote, str(against))
            return f"{quote.action}: pulled ({against})"
        if held:
            return (f"{quote.action} {quote.left():g} at {quote.price:.2f} (Kalshi {quote.kalshi_price:.2f}, now {against:.2f}, "
                    f"within {hold * 100:g}¢): resting")
        if worse(quote, wanted):
            self._pull(quote, f"Kalshi moved: {quote.price:.2f} no longer clears the edge (now {wanted:.2f})")
            return f"{quote.action}: pulled (Kalshi moved)"
        if abs(wanted - quote.price) >= TICK - 1e-9 and now - quote.placed_at >= min_rest:
            self._pull(quote, f"moving to {wanted:.2f}")
            return f"{quote.action}: moving {quote.price:.2f} → {wanted:.2f}"
        return f"{quote.action} {quote.left():g} at {quote.price:.2f} (Kalshi {quote.kalshi_price:.2f}): resting"

    def _place(self, symbol: str, action: str, price: float, kalshi_price: float, quantity: float, live: bool,
               now: float) -> str:
        quote = Quote(symbol, action, price, quantity, kalshi_price, live, placed_at=now)
        self.quotes[(symbol, action)] = quote
        if not live:
            self._paper_ids += 1
            quote.order_id, quote.state = f"paper-{self._paper_ids}", "resting"
        self.place(quote)
        return f"{action} {quantity:g} at {price:.2f} (Kalshi {kalshi_price:.2f}): {'placing' if live else 'resting'}"

    def _pull(self, quote: Quote, why: str) -> None:
        quote.why = why
        if not quote.live:
            self._done(quote)
            self.cancel(quote)
            return
        quote.state = "cancelling"
        self.cancel(quote)

    def _runaway(self, now: float) -> bool:
        while self.places and now - self.places[0] >= 60:
            self.places.popleft()
        if len(self.places) >= MAX_PLACES_PER_MINUTE:
            self.stop(f"More than {MAX_PLACES_PER_MINUTE} resting orders placed in a minute: stopped in case something is wrong")
            return True
        self.places.append(now)
        return False

    def symbols(self) -> set[str]:
        return {symbol for symbol, _ in self.quotes}

    def held(self) -> float:
        """Contracts its paper orders still have resting (what they hold of the paper accounts: $1 each)."""
        return sum(q.left() for q in self.quotes.values() if not q.live)

    def pull_all(self, why: str) -> None:
        """Pull every order (the auto trader stopped, or the order type changed)."""
        for quote in list(self.quotes.values()):
            if quote.state == "placing":
                quote.cancel_wanted = why
            elif quote.state == "resting":
                self._pull(quote, why)

    def pull_symbol(self, symbol: str, why: str) -> None:
        for (s, _), quote in list(self.quotes.items()):
            if s == symbol:
                if quote.state == "placing":
                    quote.cancel_wanted = why
                elif quote.state == "resting":
                    self._pull(quote, why)

    def _done(self, quote: Quote) -> None:
        quote.state = "done"
        if self.quotes.get((quote.symbol, quote.action)) is quote:
            del self.quotes[(quote.symbol, quote.action)]
        if self.ended is not None:
            try:
                self.ended(quote)  # its log row (trading/rest_log.py)
            except Exception:
                log.exception("Couldn't log a resting order")

    # --- answers from Polymarket (live) ---

    def placed(self, quote: Quote, result: dict) -> None:
        """Polymarket answered a placing: {"status": "resting", "exchange_order_id"}, "refused" or "unknown"."""
        if result.get("status") == "resting":
            quote.order_id, quote.state = result["exchange_order_id"], "resting"
            self.by_order[quote.order_id] = quote
            if self.opened is not None and quote.live:
                try:
                    self.opened(quote)
                except Exception:
                    log.exception("Couldn't note a resting order as open")
            for execution in self.early.pop(quote.order_id, []):
                self.execution(execution)
            if quote.state == "resting" and quote.cancel_wanted:
                self._pull(quote, quote.cancel_wanted)
            return
        message = result.get("message") or "no answer"
        quote.why = f"refused: {message}" if result.get("status") == "refused" else f"no clear answer placing: {message}"
        self._done(quote)
        if result.get("status") == "refused":
            if "POST_ONLY" in message or "would cross" in message.lower():  # the book moved to it first: next time
                self.notes[quote.symbol] = f"{quote.action} at {quote.price:.2f}: would have taken, not placed"
                return
            self.stopped[quote.symbol] = f"Polymarket refused a resting order: {message}"
            log.warning("Resting order for %s refused: %s", quote.symbol, message)
            return
        # it may be resting with no way to follow it
        self.stop(f"{quote.symbol}: no clear answer placing a resting order on Polymarket ({message}): check Polymarket for an open order")

    def cancelled(self, quote: Quote, result: dict) -> None:
        """Polymarket answered a cancel: "cancelled", "gone" (filled or cancelled already) or "unknown"."""
        if result.get("status") in ("cancelled", "gone"):
            if quote.state != "done":
                self._done(quote)
            return
        self.stop(f"{quote.symbol}: couldn't cancel a resting order on Polymarket ({result.get('message')}): check Polymarket")

    def execution(self, execution: dict) -> None:
        """An execution from Polymarket's order stream (polymarket_us.execution)."""
        key = execution.get("id") or (execution["order_id"], execution.get("trade_id"), execution.get("type"))
        quote = self.by_order.get(execution["order_id"])
        if quote is None:
            if any(q.state == "placing" for q in self.quotes.values()):  # may be one of ours not answered yet
                self.early.setdefault(execution["order_id"], []).append(execution)
                while len(self.early) > 100:
                    del self.early[next(iter(self.early))]
            return
        if key in self.seen or quote.checked:
            return
        self.seen.append(key)
        kind = execution.get("type") or ""
        if kind in ("EXECUTION_TYPE_FILL", "EXECUTION_TYPE_PARTIAL_FILL") and execution.get("shares", 0) > 0:
            shares = min(execution["shares"], quote.left()) or execution["shares"]
            price = execution.get("price")
            price = quote.price if price is None else (price if quote.is_yes else round(1 - price, 4))
            quote.filled = round(quote.filled + shares, 6)
            if quote.left() <= 1e-9 or kind == "EXECUTION_TYPE_FILL":
                self._done(quote)
            self._fill(quote, shares, price)
        elif kind in ("EXECUTION_TYPE_CANCELED", "EXECUTION_TYPE_EXPIRED", "EXECUTION_TYPE_REJECTED", "EXECUTION_TYPE_DONE_FOR_DAY"):
            if quote.state != "done":
                quote.why = quote.why or kind.replace("EXECUTION_TYPE_", "").lower() + " by Polymarket"
                self._done(quote)

    # --- paper fills ---

    def paper_fills(self, symbol: str, quotes: dict) -> None:
        """Fill the market's paper orders that Polymarket's book trades through: a buy once its ask
        is at or below the price, a sell once its bid is at or above it (all of it, at its price:
        optimistic, as it ignores who rests ahead at the same price)."""
        p = quotes.get("Polymarket") or {}
        for action in ACTIONS:
            quote = self.quotes.get((symbol, action))
            if quote is None or quote.live or quote.state != "resting":
                continue
            through = (p.get("ask") is not None and p["ask"] <= quote.price + 1e-9) if action == "buy" else \
                (p.get("bid") is not None and p["bid"] >= quote.price - 1e-9)
            if through:
                shares = quote.left()
                quote.filled = quote.quantity
                self._done(quote)
                self._fill(quote, shares, quote.price)

    # --- hedges ---

    def checked_fills(self, quote: Quote, filled: float) -> float:
        """A pulled order's fills, all told, as Polymarket's REST API says (its order stream was down, so
        some may not have been seen): any not seen yet are filled (and hedged) now, at its price (a
        post-only order fills at its own price). Executions for it after this are ignored. Returns
        the contracts filled now."""
        quote.checked = True
        more = round(min(filled, quote.quantity) - quote.filled, 6)
        if more <= 1e-9:
            return 0.0
        quote.filled = round(quote.filled + more, 6)
        if quote.state != "done":
            self._done(quote)
        self._fill(quote, more, quote.price)
        return more

    def _fill(self, quote: Quote, shares: float, price: float) -> None:
        self.last_fill[quote.symbol] = self.clock()
        self.hedging = round(self.hedging + shares, 6)
        self.on_fill(quote, shares, price)

    def hedged(self, quote: Quote, shares: float, hedged: float, unhedged_cap: float, message: str | None = None) -> None:
        """A fill's hedge was answered: `hedged` of its `shares` filled on Kalshi."""
        self.hedging = round(max(0.0, self.hedging - shares), 6)
        missed = round(shares - hedged, 6)
        if missed <= 1e-9:
            return
        self.unhedged = round(self.unhedged + missed, 6)
        why = f"a hedge on Kalshi left {missed:g} unhedged{': ' + message if message else ''}"
        self.stopped[quote.symbol] = why
        self.pull_symbol(quote.symbol, "its hedge failed")
        log.warning("Resting order on %s: %s", quote.symbol, why)
        if self.unhedged > unhedged_cap + 1e-9:
            self.stop(f"{quote.symbol}: {why}; {self.unhedged:g} contracts unhedged in all, more than the "
                      f"{unhedged_cap:g} allowed: check both accounts")

    def hand_hedged(self, symbol: str, shares: float) -> None:
        """A hedge done by hand was recorded for a fill on `symbol` (the Trades tab): those contracts
        aren't unhedged any more, and a market stopped for a failed hedge gets resting orders again."""
        self.unhedged = round(max(0.0, self.unhedged - shares), 6)
        if self.stopped.get(symbol, "").startswith("a hedge on Kalshi left"):
            del self.stopped[symbol]
            log.warning("Resting orders on %s again: its hedge was done by hand", symbol)

    def state(self) -> dict:
        return {"quotes": [q.state_dict() for q in self.quotes.values()], "hedging": self.hedging,
                "unhedged": self.unhedged, "stopped": dict(self.stopped), "notes": dict(self.notes)}
