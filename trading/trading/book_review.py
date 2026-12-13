"""What a trade's saved order books (trading/book_tape.py) say about it: the replay (both
platforms' best bid and ask over the capture), the edge at each moment, what the hedge could have
had, and the likeliest reason it lost, with the change that would have avoided it.

Prices are YES dollars of the trade's symbol, as the legs and the book tape keep them. Times are
milliseconds from the fill (the trade's "at"): the capture runs from book_tape.BEFORE_SECONDS before
it to book_tape.AFTER_SECONDS after it."""

import bisect
from datetime import datetime

from app import db

PLATFORMS = ("Kalshi", "Polymarket")
SLIP = 0.02  # a leg this much worse than the book counts as slippage, a hedge as chased
CANCEL_MS = 300  # about what a cancel takes to reach the exchange (the median live leg's round trip)
MAX_POINTS = 1500  # chart points kept (the busiest captures are thinned)

TOPS = """
    SELECT at, kalshi->'bids'->0, kalshi->'asks'->0, polymarket->'bids'->0, polymarket->'asks'->0
    FROM book_snapshots WHERE trade_id = %s ORDER BY at, id
"""

CAUSES = {
    "one_leg": ("One leg only", "The hedge didn't fill, so the trade is an open position on one platform.",
                "Hedge sooner or wider: a higher market-hedge cap, or a limit order on Kalshi from the Trades tab."),
    "stale_quote": ("Stale quote", "Kalshi moved past the resting quote's price before it filled: it was picked off.",
                    "Pull resting quotes faster when Kalshi moves (cancel once the edge is gone)."),
    "edge_gone": ("Edge gone on arrival", "The spread had closed by the time the orders reached the exchanges.",
                  "Ask for a bigger edge, so what's left on arrival still pays."),
    "chased": ("Hedge chased", "The hedge paid well past the price on offer when the first leg filled.",
               "Cap how far the market hedge may chase."),
    "slippage": ("Slippage", "A leg filled worse than the book showed when it arrived.",
                 "Tighter limits, or smaller size where the book is thin."),
    "fees": ("Fees", "The legs filled at a spread too small to pay the fees.",
             "Raise the minimum edge above the fees."),
    "other": ("Filled as planned", "The legs filled close to plan: any loss came from the price moving afterwards, or rounding.",
              "Nothing in the books around the fill points to a fix."),
}


def when(value) -> float:
    """Seconds since the epoch from an ISO string or a datetime."""
    if isinstance(value, datetime):
        return value.timestamp()
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()


def price(level) -> float | None:
    return float(level[0]) if isinstance(level, (list, tuple)) and level else None


def size(level) -> float | None:
    return float(level[1]) if isinstance(level, (list, tuple)) and len(level) > 1 else None


def load_tops(trade_id: str) -> list[tuple]:
    """(at seconds, Kalshi bid, Kalshi ask, Polymarket bid, Polymarket ask) per snapshot, each level
    [price, size] or None."""
    with db.pooled_connection() as connection:
        rows = connection.execute(TOPS, (trade_id,)).fetchall()
    return [(at.timestamp(), kb, ka, pb, pa) for at, kb, ka, pb, pa in rows]


def leg_of(fill: dict, platform: str) -> dict | None:
    return next((leg for leg in fill.get("legs") or [] if leg.get("platform") == platform), None)


def filled(leg: dict | None) -> float:
    if not leg:
        return 0.0
    return float(leg.get("quantity") or 0) if leg.get("status") in ("filled", "partial", "paper", None) else 0.0


def is_resting(fill: dict) -> bool:
    """A resting quote's fill: its Polymarket leg rested on the book (no limit was sent with it)."""
    if fill.get("resting") is not None:
        return bool(fill["resting"])
    poly = leg_of(fill, "Polymarket")
    return bool(poly) and poly.get("limit_price") is None and fill.get("arrival") is None


def hedge_platform(fill: dict) -> str:
    """The leg sent second: Kalshi for a resting quote; for a trade sent both at once, the leg that came
    up short, else Kalshi."""
    if not is_resting(fill):
        short = [p for p in PLATFORMS if filled(leg_of(fill, p)) < max(filled(leg_of(fill, q)) for q in PLATFORMS) - 1e-9]
        if short:
            return short[0]
    return "Kalshi"


class Book:
    """The tops at each moment, looked up by time (ms from the fill)."""

    def __init__(self, tops: list[tuple], zero: float) -> None:
        self.rows = [((at - zero) * 1000, {"Kalshi": (kb, ka), "Polymarket": (pb, pa)}) for at, kb, ka, pb, pa in tops]
        self.times = [t for t, _ in self.rows]

    def at(self, ms: float) -> dict | None:
        """The last snapshot at or before `ms` (the first one, if `ms` is before the tape starts)."""
        if not self.rows:
            return None
        i = bisect.bisect_right(self.times, ms + 1e-6) - 1
        return self.rows[max(i, 0)][1]

    def side(self, ms: float, platform: str, action: str):
        """The level a leg would take at `ms`: the ask to buy, the bid to sell."""
        row = self.at(ms)
        if row is None:
            return None
        bid, ask = row[platform]
        return ask if action == "buy" else bid


def leg_edge(action: str, level_price: float | None) -> float | None:
    """What a leg adds to the trade's spread per contract: + its price to sell, − to buy."""
    if level_price is None:
        return None
    return level_price if action == "sell" else -level_price


def fee_per_contract(fill: dict) -> float:
    quantity = float(fill.get("quantity") or 0)
    if quantity > 1e-9 and fill.get("fees") is not None:
        return float(fill["fees"]) / quantity
    matched = float(fill.get("matched_quantity") or 0)
    if matched > 1e-9 and fill.get("expected_gross_pnl") is not None and fill.get("expected_net_pnl") is not None:
        return (float(fill["expected_gross_pnl"]) - float(fill["expected_net_pnl"])) / matched
    return 0.0


def edge_at(book: Book, fill: dict, ms: float, quote: tuple[str, float] | None) -> float | None:
    """The trade's spread per contract at `ms`: both legs at the book's prices, or, for a resting
    quote, the quote's own price against Kalshi's."""
    total = 0.0
    for platform in PLATFORMS:
        leg = leg_of(fill, platform)
        if leg is None:
            return None
        if quote and quote[0] == platform:
            part = leg_edge(leg["action"], quote[1])
        else:
            part = leg_edge(leg["action"], price(book.side(ms, platform, leg["action"])))
        if part is None:
            return None
        total += part
    return total


def review(fill: dict, capture: dict, tops: list[tuple]) -> dict:
    """What the books say about one trade (see the module's docstring)."""
    zero = when(fill["at"])
    book = Book(tops, zero)
    end_ms = (when(capture["ended_at"]) - zero) * 1000 if capture.get("ended_at") else (book.rows[-1][0] if book.rows else None)
    resting = is_resting(fill)
    fee = fee_per_contract(fill)
    poly = leg_of(fill, "Polymarket")
    quote = ("Polymarket", float(poly["price"])) if resting and poly and poly.get("price") is not None else None
    matched = float(fill.get("matched_quantity") or fill.get("quantity") or 0)
    signal_edge = float(fill["expected_gross_pnl"]) / matched if matched > 1e-9 and fill.get("expected_gross_pnl") is not None else None
    arrival_ms = max((float(leg.get("latency_ms") or 0) for leg in fill.get("legs") or []), default=0.0)

    # The edge over the capture: when it was last there before the fill (a cancel before then saves it)
    edges = [(t, edge_at(book, fill, t, quote)) for t, _ in book.rows]
    gone_since = None
    for t, edge in edges:  # no price to hedge at counts as gone
        if t > 0:
            break
        if edge is None or edge <= fee + 1e-9:
            gone_since = t if gone_since is None else gone_since
        else:
            gone_since = None
    edge_fill = edge_at(book, fill, 0, quote)
    edge_arrival = edge_at(book, fill, arrival_ms, quote) if not resting else None

    legs = []
    for platform in PLATFORMS:
        leg = leg_of(fill, platform)
        if leg is None:
            continue
        got = filled(leg)
        at_ms = 0.0 if (resting and platform == "Polymarket") else (float(leg.get("latency_ms") or 0) if not resting else 0.0)
        own_quote = resting and platform == "Polymarket"  # it rested at its own price: no book to take
        level = None if own_quote else book.side(at_ms, platform, leg["action"])
        sign = 1 if leg["action"] == "buy" else -1
        paid = float(leg["price"]) if got > 1e-9 and leg.get("price") is not None else None
        legs.append({"platform": platform, "action": leg["action"], "asked": matched, "filled": got,
                     "book": price(level), "book_size": size(level), "paid": paid,
                     "worse": None if paid is None or price(level) is None else round(sign * (paid - price(level)), 4),
                     "limit": leg.get("limit_price"), "status": leg.get("status"), "message": leg.get("message")})

    # The hedge: what Kalshi offered as the first leg filled, its best after, and what was paid
    hedge = hedge_platform(fill)
    hleg = leg_of(fill, hedge) or {}
    action = hleg.get("action", "buy")
    better = (lambda a, b: a < b) if action == "buy" else (lambda a, b: a > b)
    hedge_ms = 0.0 if resting else float(hleg.get("latency_ms") or arrival_ms)  # when it reached the exchange
    at_fill = book.side(hedge_ms, hedge, action)
    best, best_ms = None, None
    for t, row in book.rows:
        if t < hedge_ms - 1e-6 or (end_ms is not None and t > end_ms + 1e-6):
            continue
        level = row[hedge][1 if action == "buy" else 0]
        p = price(level)
        if p is not None and (best is None or better(p, best)):
            best, best_ms = p, t
    at_end = book.side(end_ms, hedge, action) if end_ms is not None else None
    hedge_paid = float(hleg["price"]) if filled(hleg) > 1e-9 and hleg.get("price") is not None else None
    sign = 1 if action == "buy" else -1
    chased = None if hedge_paid is None or price(at_fill) is None else round(sign * (hedge_paid - price(at_fill)), 4)

    # The likeliest cause, the first that fits
    short = min(filled(leg_of(fill, p)) for p in PLATFORMS) < max(filled(leg_of(fill, p)) for p in PLATFORMS) - 1e-9
    worst_slip = max((leg["worse"] for leg in legs if leg["worse"] is not None), default=None)
    spread = None
    if not short and all(leg["paid"] is not None for leg in legs):
        spread = sum(leg_edge(leg["action"], leg["paid"]) for leg in legs)
    if resting and gone_since is not None:  # picked off (even if the hedge then failed: the cancel is the fix)
        cause = "stale_quote"
    elif short:
        cause = "one_leg"
    elif not resting and edge_arrival is not None and edge_arrival <= fee + 1e-9:
        cause = "edge_gone"
    elif chased is not None and chased >= SLIP - 1e-9:
        cause = "chased"
    elif worst_slip is not None and worst_slip >= SLIP - 1e-9:
        cause = "slippage"
    elif spread is not None and spread <= fee + 1e-9:
        cause = "fees"
    else:
        cause = "other"
    title, why, fix = CAUSES[cause]
    detail = why
    side_name = "ask" if action == "buy" else "bid"
    if cause == "stale_quote" and gone_since is not None:
        detail += f" The edge was gone from {abs(gone_since) / 1000:.2f} s before the fill" + (
            " (as far back as the tape goes)." if book.rows and gone_since <= book.rows[0][0] + 1e-6 else
            ": a cancel then would have avoided it." if -gone_since >= CANCEL_MS else
            f", less than a cancel's round trip (about {CANCEL_MS} ms): pulling on Kalshi's move couldn't have beaten it."
            " Only not quoting through moments like this (scores, the start) would have.")
        if price(at_fill) is None:
            detail += f" {hedge} had no {side_name} left at all when it filled (a jump, like a score), so there was nothing to hedge at."
        if short:
            detail += " The hedge didn't fill either, so it's an open position."
    elif cause == "one_leg" and price(at_fill) is None:
        detail += f" {hedge} had no {side_name} at all as the first leg filled."
    elif cause == "one_leg" and price(at_fill) is not None:
        limit = hleg.get("limit_price")
        detail += f" {hedge}'s {side_name} as the first leg filled: {price(at_fill) * 100:.1f}¢"
        if limit is not None:
            detail += f" (the hedge's limit: {float(limit) * 100:.1f}¢)"
        if best is not None:
            detail += f"; its best in the {(end_ms or 0) / 1000:.1f} s after: {best * 100:.1f}¢ at {best_ms / 1000:+.2f} s."
    elif cause == "chased":
        detail += f" Offered {price(at_fill) * 100:.1f}¢ as the first leg filled, paid {hedge_paid * 100:.1f}¢."

    return {
        "trade_id": fill.get("trade_id"), "symbol": fill.get("symbol"), "resting": resting,
        "start_ms": book.rows[0][0] if book.rows else None, "end_ms": end_ms, "arrival_ms": arrival_ms if not resting else None,
        "fee": round(fee, 4), "edge": {"signal": signal_edge, "fill": edge_fill, "arrival": edge_arrival},
        "edge_gone_ms": gone_since, "legs": legs, "filled_spread": spread,
        "hedge": {"platform": hedge, "action": action, "at_fill": price(at_fill), "at_fill_size": size(at_fill),
                  "best": best, "best_ms": best_ms, "at_end": price(at_end), "paid": hedge_paid,
                  "chased": chased, "limit": hleg.get("limit_price")},
        "cause": cause, "cause_title": title, "detail": detail, "fix": fix,
    }


def series(fill: dict, tops: list[tuple]) -> list[dict]:
    """The chart's points: each change of either platform's best bid or ask, ms from the fill
    (thinned to MAX_POINTS)."""
    zero = when(fill["at"])
    points, last = [], None
    for at, kb, ka, pb, pa in tops:
        row = (price(kb), price(ka), price(pb), price(pa))
        if row != last:
            points.append({"t": round((at - zero) * 1000, 1), "kb": row[0], "ka": row[1], "pb": row[2], "pa": row[3]})
            last = row
    if len(points) > MAX_POINTS:
        step = len(points) / MAX_POINTS
        points = [points[int(i * step)] for i in range(MAX_POINTS)] + [points[-1]]
    return points


def events(fill: dict, found: dict) -> list[dict]:
    """The moments to mark on the chart."""
    marks = [{"t": 0, "label": "Polymarket quote filled" if found["resting"] else "Orders sent"}]
    if found.get("arrival_ms"):
        marks.append({"t": found["arrival_ms"], "label": "Legs answered"})
    if found.get("edge_gone_ms") is not None:
        marks.append({"t": found["edge_gone_ms"], "label": "Edge gone"})
    return marks


class Reviews:
    """Reviews of ended captures, kept (they never change)."""

    def __init__(self) -> None:
        self.kept: dict[str, dict] = {}

    def get(self, fill: dict, capture: dict) -> dict:
        trade_id = fill["trade_id"]
        if trade_id in self.kept:
            return self.kept[trade_id]
        found = review(fill, capture, load_tops(trade_id))
        if capture.get("ended_at"):
            self.kept[trade_id] = found
        return found


REVIEWS = Reviews()


def capture(trade_id: str) -> dict | None:
    """A trade's capture (when its books were saved), or None."""
    with db.pooled_connection() as connection:
        row = connection.execute("SELECT trade_id, symbol, live, started_at, ended_at, note FROM book_captures WHERE trade_id = %s",
                                 (trade_id,)).fetchone()
    return row and as_capture(row)


def as_capture(row) -> dict:
    t, s, l, a, e, n = row
    return {"trade_id": t, "symbol": s, "live": l, "started_at": a.isoformat(), "ended_at": e.isoformat() if e else None, "note": n}


def captures(days: int = 30) -> list[dict]:
    """Every saved capture of the last `days` days, newest first."""
    with db.pooled_connection() as connection:
        rows = connection.execute(
            "SELECT trade_id, symbol, live, started_at, ended_at, note FROM book_captures "
            "WHERE started_at > now() - make_interval(days => %s) ORDER BY started_at DESC", (days,)).fetchall()
    return [as_capture(row) for row in rows]
