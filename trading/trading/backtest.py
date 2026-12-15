"""Backtests of the resting-order strategy (trading/resting.py) on the recorder tab's recordings
(book_history): the recorded books are replayed, in order, through the same code the auto trader runs
(Rester for placing, moving and pulling; auto_trader's fast-market, pause and price-range checks), with
a replay clock, for a group of settings. Then a search for the settings that do best, by instrument group
and league (search_group).

What's simulated, and what isn't:
- Order times (Delays): a resting order rests only once its placing reaches Polymarket (refused, as
  post-only, if the book has come to its price by then), can still fill until its cancel lands, and its
  hedge reaches Kalshi a round trip after the fill. The latency tab's medians where measured.
- Fills ("fill model"):
  "trades" (with recordings that have trade prints, from 2026-12-14): a Polymarket trade whose taker hit
  the side the order is on, at or past its price, fills it up to the trade's size: the order is a cent
  inside the book, alone at its price, so it was first in line. Plus the book trading through it.
  "touch": only the book: the best ask reaching a buy's price (bid, a sell's), all of it, as paper does.
  "through": only once the book is a cent past it: fewer fills.
  Without trade prints, a fill can only be inferred from the books: far fewer than really happen.
- Its hedge is taken on Kalshi against the books then, down to the hedge's worst
  price (resting.hedge_limit), walking the 5 levels recorded. One try (live steps it, hedge_step_cents).
  What doesn't fill is unhedged: the market gets no more orders and, past unhedged_cap, the run stops,
  as live.
- What a hedge leaves unhedged is valued at closing it on Kalshi then, at its best bid (ask) whatever the
  price: not at how the market settled, which would reward luck.
- Money, rate limits and the order stream being down aren't simulated.

Each fill also records the market as it was (features), for finding new settings (findings)."""

import bisect
import json
import heapq
import logging
import math
import os
import pickle
import random
from collections import defaultdict
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from app import db
from trading import auto_trader, btc_fair, paper_trading, resting

log = logging.getLogger(__name__)

KALSHI_RATE = 0.07  # Kalshi's taker fee rate (games; Bitcoin's is the same)
MARKOUT_SECONDS = (5.0, 30.0)  # a fill's P/L looked at this long after
FILL_MODELS = ("trades", "touch", "through")

LOAD_MARKETS = """
    SELECT DISTINCT b.kalshi_ticker, m.symbol, m.market_group, m.kind, m.title, m.start, b.recording_id, r.kind, r.label, r.kalshi_id
    FROM book_history b JOIN book_history_markets m ON m.kalshi_ticker = b.kalshi_ticker
    JOIN recordings r ON r.id = b.recording_id
    WHERE b.recording_id = ANY(%s)
"""
# as text: parsed here, each distinct book once (psycopg's own JSON reading is most of the loading's time)
LOAD_BOOKS = "SELECT kalshi_ticker, extract(epoch from at), kalshi::text, polymarket::text FROM book_history WHERE recording_id = %s ORDER BY at"
LOAD_TRADES = """
    SELECT kalshi_ticker, extract(epoch from at), platform, price, quantity, taker FROM trade_history
    WHERE recording_id = %s ORDER BY at
"""
# Bitcoin's spot, the last price each second, over a stretch (epoch seconds)
LOAD_SPOT = """
    SELECT floor(extract(epoch FROM at))::float8 AS second, (array_agg(price ORDER BY at DESC))[1]::float8
    FROM spot_history WHERE symbol = 'BTC-USD' AND at >= to_timestamp(%s) AND at <= to_timestamp(%s)
    GROUP BY 1 ORDER BY 1
"""
SPOT_BEFORE = btc_fair.VOL_SECONDS + btc_fair.WINDOW_MINUTES * 60  # spot kept from this long before a market's first book
LIST = """
    SELECT r.id, r.kind, r.kalshi_id, r.label, min(b.at), max(b.at), count(*), (r.stopped_at IS NULL AND r.ended_at IS NULL)
    FROM recordings r JOIN book_history b ON b.recording_id = r.id GROUP BY r.id ORDER BY r.id
"""


@dataclass
class Market:
    ticker: str
    symbol: str
    group: str | None  # the instrument group (auto_trader.INSTRUMENT_GROUPS)
    sub: str | None  # its league (auto_trader.SUBGROUPS), or for Bitcoin its group
    title: str | None
    settles: float | None  # Bitcoin's close (epoch seconds), for settle_stop_seconds
    final: float | None = None  # its last Kalshi mid (0 or 1 once decided)
    begins: float | None = None  # a game's start (epoch seconds): in play after it


@dataclass
class Print:
    """A recorded Polymarket trade: its price (the market's terms), contracts, and the taker's side (buy or sell)."""

    price: float
    quantity: float
    taker: str | None


@dataclass
class Unit:
    """What's replayed together and held out together: a game (its markets), or one Bitcoin market."""

    key: str
    label: str
    family: str  # football, basketball, ..., btc
    sub: str | None
    group: str | None
    start: float
    markets: dict[str, Market]
    ticks: list[tuple]  # (at, ticker, kalshi book, polymarket book), in order; a trade: (at, ticker, None, Print)
    trades: int = 0  # Polymarket trades recorded
    # a Bitcoin market's spot prices (spot_history, the last each second) from before its window to its close:
    # (epoch seconds), (prices), for its fair value (trading/btc_fair.py). Empty without spot recorded.
    spot: tuple[list, list] = ((), ())


def family_of(group: str | None) -> str | None:
    return auto_trader.BTC_FAMILY if group in auto_trader.BTC_GROUP_IDS else group


def describe(ticker: str, symbol: str, market_group: str | None, kind: str | None, title: str | None, start: str | None) -> Market:
    m = {"group": market_group, "kind": kind}
    group = auto_trader.instrument_group(m)
    sub = group if group in auto_trader.BTC_GROUP_IDS else auto_trader.subgroup(m)
    at = None
    if start:
        try:
            at = datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
        except ValueError:
            pass
    btc = group in auto_trader.BTC_GROUP_IDS  # its "start" is its close; a game's, its start
    return Market(ticker, symbol, group, sub, title, at if btc else None, begins=None if btc else at)


def recordings() -> list[dict]:
    """The recordings with data: {id, kind, kalshi_id, label, first, last, rows, in_progress (still recording)}."""
    with db.pooled_connection() as connection:
        rows = connection.execute(LIST).fetchall()
    return [{"id": r[0], "kind": r[1], "kalshi_id": r[2], "label": r[3], "first": r[4].isoformat(), "last": r[5].isoformat(), "rows": r[6], "in_progress": bool(r[7])}
            for r in rows]


class Shared:
    """Books as loaded, sharing what repeats (a level, a side, a whole book: most rows change only one
    platform's), so millions of rows fit: about a tenth of the memory. The replay only reads them."""

    EMPTY: dict = {"bids": (), "asks": ()}

    def __init__(self) -> None:
        self.levels: dict = {}
        self.sides: dict = {}
        self.books: dict = {}
        self.texts: dict = {}

    def side(self, levels) -> tuple:
        if not levels:
            return ()
        found = tuple(self.levels.setdefault(k, k) for k in ((float(p), float(q)) for p, q in levels))
        return self.sides.setdefault(found, found)

    def book(self, raw: str | dict | None) -> dict:
        if isinstance(raw, str):
            found = self.texts.get(raw)
            if found is None:
                found = self.book(json.loads(raw))
                if len(self.texts) < 2_000_000:
                    self.texts[raw] = found
            return found
        if not raw:
            return self.EMPTY
        key = (self.side(raw.get("bids")), self.side(raw.get("asks")))
        found = self.books.get(key)
        if found is None:
            found = self.books[key] = {"bids": key[0], "asks": key[1]}
        return found


# Each recording's rows as loaded, kept here (git-ignored) so the next search reads them in seconds, not
# minutes of database reads and JSON. A recording that grew since (one still recording) reads only its new
# rows: those after the cache's cut, a little before its last row, so a row written late isn't missed; a
# count of the rows up to the cut checks the cached part is still what the database holds (else it's all
# loaded again).
CACHE_DIR = Path(__file__).resolve().parents[2] / ".cache" / "recordings"
SETTLE_SECONDS = 120.0  # rows this close to the last one may still be coming in: read again next time
REWRITE_SHARE = 0.05  # a growing recording's file is rewritten once it has this much more
COUNT_BOOKS = "SELECT count(*) FROM book_history WHERE recording_id = %s AND at <= to_timestamp(%s)"
COUNT_TRADES = "SELECT count(*) FROM trade_history WHERE recording_id = %s AND at <= to_timestamp(%s)"
BOOKS_AFTER = ("SELECT kalshi_ticker, extract(epoch from at), kalshi::text, polymarket::text FROM book_history "
               "WHERE recording_id = %s AND at > to_timestamp(%s) ORDER BY at")
TRADES_AFTER = ("SELECT kalshi_ticker, extract(epoch from at), platform, price, quantity, taker FROM trade_history "
                "WHERE recording_id = %s AND at > to_timestamp(%s) ORDER BY at")


def cache_path(rid: int) -> Path:
    return CACHE_DIR / f"{rid}.pickle"


def stamp_of(recording: dict) -> str:
    """What a recording held, as recordings() lists it: when its cache needs no reading of the database."""
    return f"{recording['rows']}|{recording['last']}"


def read_cache(rid: int) -> dict | None:
    """{stamp, cut, rows, prints, books_to_cut, trades_to_cut}, or None."""
    try:
        with open(cache_path(rid), "rb") as f:
            body = pickle.load(f)  # written by keep_cache only (a local, git-ignored folder)
        return body if isinstance(body, dict) else None
    except FileNotFoundError:
        return None
    except Exception:
        log.warning("Couldn't read recording %s's cached rows: loading them again", rid, exc_info=True)
        return None


def keep_cache(rid: int, stamp: str, rows: list, prints: list) -> None:
    """Keep the rows, with a cut SETTLE_SECONDS before the last: what's up to it is taken as final."""
    if not rows:
        return
    cut = rows[-1][1] - SETTLE_SECONDS
    body = {"stamp": stamp, "cut": cut, "rows": rows, "prints": prints,
            "books_to_cut": bisect.bisect_right([r[1] for r in rows], cut), "trades_to_cut": bisect.bisect_right([float(t[1]) for t in prints], cut)}
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        for old in CACHE_DIR.glob(f"{rid}-*.pickle"):  # the older kind, one per stamp
            old.unlink(missing_ok=True)
        path = cache_path(rid)
        tmp = path.with_suffix(".tmp")
        with open(tmp, "wb") as f:
            pickle.dump(body, f, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(tmp, path)
    except OSError:
        log.warning("Couldn't keep recording %s's rows for next time", rid, exc_info=True)


def read_rows(connection, shared: "Shared", rid: int, stamp: str | None) -> tuple[list, list]:
    """A recording's book rows and trade rows: from the cache as far as it's sure, the rest from the database."""
    cached = read_cache(rid) if stamp is not None else None
    if cached is not None and cached["stamp"] == stamp:
        return cached["rows"], cached["prints"]
    rows: list = []
    prints: list = []
    after = None
    if cached is not None:
        cut = cached["cut"]
        same = (connection.execute(COUNT_BOOKS, (rid, cut)).fetchone()[0] == cached["books_to_cut"]
                and connection.execute(COUNT_TRADES, (rid, cut)).fetchone()[0] == cached["trades_to_cut"])
        if same:
            rows = cached["rows"][:cached["books_to_cut"]]
            prints = cached["prints"][:cached["trades_to_cut"]]
            after = cut
        else:
            log.info("Recording %s changed before its cache's cut: loading it all again", rid)
    cursor = connection.execute(LOAD_BOOKS, (rid,)) if after is None else connection.execute(BOOKS_AFTER, (rid, after))
    while batch := cursor.fetchmany(20_000):  # a batch at a time, shared as it comes, so a big recording's rows are never all held raw
        rows.extend((ticker, float(at), shared.book(kalshi), shared.book(polymarket)) for ticker, at, kalshi, polymarket in batch)
    trades = connection.execute(LOAD_TRADES, (rid,)) if after is None else connection.execute(TRADES_AFTER, (rid, after))
    prints.extend(tuple(r) for r in trades.fetchall())
    # rewritten only once it's grown REWRITE_SHARE: rewriting a big recording for a few minutes' rows took
    # longer than reading those rows again next time (they're after the old cut, so read again then)
    if stamp is not None and (after is None or len(rows) - cached["books_to_cut"] >= REWRITE_SHARE * cached["books_to_cut"]):
        keep_cache(rid, stamp, rows, prints)
    return rows, prints


def load(recording_ids: list[int], stamps: dict[int, str] | None = None) -> list[Unit]:
    """The recordings' books as units: each game one, each Bitcoin market one. `stamps` (recording ->
    stamp_of): read from and kept in the cache (CACHE_DIR); without, always from the database."""
    shared = Shared()
    stamps = stamps or {}
    with db.pooled_connection() as connection:
        described = connection.execute(LOAD_MARKETS, (recording_ids,)).fetchall()
        books, prints = {}, {}
        for rid in recording_ids:
            books[rid], prints[rid] = read_rows(connection, shared, rid, stamps.get(rid))
    markets: dict[tuple[int, str], tuple[Market, str, str | None]] = {}
    for ticker, symbol, group, kind, title, start, rid, rkind, label, kalshi_id in described:
        markets[(rid, ticker)] = (describe(ticker, symbol, group, kind, title, start), rkind, label or kalshi_id)
    units: dict[str, Unit] = {}
    for rid, rows in books.items():
        for ticker, at, kalshi, polymarket in rows:
            found = markets.get((rid, ticker))
            if found is None or found[0].group is None:
                continue
            market, rkind, label = found
            key = f"{rid}:{ticker}" if rkind == "btc" else f"{rid}"
            unit = units.get(key)
            if unit is None:
                unit = units[key] = Unit(key, market.title or ticker if rkind == "btc" else label, family_of(market.group) or "",
                                         market.sub, market.group, float(at), {}, [])
            unit.markets.setdefault(ticker, market)
            unit.ticks.append((at, ticker, kalshi, polymarket))
    for rid, rows in prints.items():
        for ticker, at, platform, price, quantity, taker in rows:
            found = markets.get((rid, ticker))
            unit = units.get(f"{rid}:{ticker}" if found and found[1] == "btc" else f"{rid}")
            if unit is None or ticker not in unit.markets or platform != "Polymarket":
                continue
            unit.ticks.append((float(at), ticker, None, Print(float(price), float(quantity), taker)))
            unit.trades += 1
    for unit in units.values():
        unit.ticks.sort(key=lambda t: (t[0], t[2] is None))  # a trade after the books of the same moment
        for market in unit.markets.values():
            market.final = final_mid(unit.ticks, market.ticker)
    add_spot([u for u in units.values() if u.family == "btc" and u.ticks])
    return sorted(units.values(), key=lambda u: u.start)


def add_spot(units: list[Unit]) -> None:
    """Give each Bitcoin unit its stretch of recorded spot (one read for them all). None recorded: left empty."""
    if not units:
        return
    begin = min(u.start for u in units) - SPOT_BEFORE
    end = max(u.ticks[-1][0] for u in units)
    try:
        with db.pooled_connection() as connection:
            rows = connection.execute(LOAD_SPOT, (begin, end)).fetchall()
    except Exception:
        log.warning("Couldn't read Bitcoin's spot (spot_history): fair value left out", exc_info=True)
        return
    if not rows:
        return
    times, prices = [r[0] for r in rows], [r[1] for r in rows]
    for unit in units:
        lo = bisect.bisect_left(times, unit.start - SPOT_BEFORE)
        hi = bisect.bisect_right(times, unit.ticks[-1][0])
        unit.spot = (times[lo:hi], prices[lo:hi])


def fair_value(market: Market, spot: tuple[list, list], now: float) -> float | None:
    """A Bitcoin market's fair value at `now` (trading/btc_fair.py), from the unit's spot: None without
    spot then (within 30 s), enough of it for the volatility, or a strike."""
    times, prices = spot
    if not times:
        return None
    found = btc_fair.contract(market.ticker)
    if not found:
        return None
    close, strike = found
    i = bisect.bisect_right(times, now) - 1
    if i < 0 or now - times[i] > 30:
        return None
    if strike is None:  # a 15-minute market: up from its window's start
        j = bisect.bisect_right(times, btc_fair.window_start(close).timestamp()) - 1
        if j < 0 or btc_fair.window_start(close).timestamp() - times[j] > 30:
            return None
        strike = prices[j]
    lo = bisect.bisect_left(times, now - btc_fair.VOL_SECONDS)
    sigma = btc_fair.volatility(list(zip(times[lo:i + 1], prices[lo:i + 1])))
    if sigma is None:
        return None
    return btc_fair.fair(prices[i], strike, close.timestamp() - now, sigma)


def best(book: dict, side: str) -> tuple[float | None, float | None]:
    levels = book.get(side) or []
    return (float(levels[0][0]), float(levels[0][1])) if levels else (None, None)


def snapshot(symbol: str, kalshi: dict, polymarket: dict) -> dict:
    exchanges = []
    for name, book in (("Kalshi", kalshi), ("Polymarket", polymarket)):
        bid, bid_q = best(book, "bids")
        ask, ask_q = best(book, "asks")
        exchanges.append({"exchange": name, "bid": bid, "bid_quantity": bid_q, "ask": ask, "ask_quantity": ask_q})
    return {"symbol": symbol, "exchanges": exchanges}


def mid(book: dict) -> float | None:
    bid, _ = best(book, "bids")
    ask, _ = best(book, "asks")
    return None if bid is None or ask is None else (bid + ask) / 2


def final_mid(ticks: list[tuple], ticker: str) -> float | None:
    for at, t, kalshi, _ in reversed(ticks):
        if t == ticker and kalshi is not None and (m := mid(kalshi)) is not None:  # a trade has no books
            return 1.0 if m >= 0.95 else 0.0 if m <= 0.05 else m
    return None


@dataclass
class Fill:
    at: float
    symbol: str
    action: str  # on Polymarket
    price: float
    quantity: float
    hedged: float
    hedge_price: float | None
    fee: float
    pnl: float  # net: hedged part locked in, unhedged part valued at the market's final mid
    unhedged_pnl: float
    features: dict
    markouts: dict = field(default_factory=dict)  # seconds -> P/L of the Polymarket leg had it been closed at Kalshi's mid then


@dataclass
class Result:
    net: float = 0.0
    fees: float = 0.0
    fills: int = 0
    contracts: float = 0.0
    unhedged: float = 0.0
    unhedged_pnl: float = 0.0
    max_drawdown: float = 0.0
    placed: int = 0
    pulled: int = 0
    stopped: str | None = None
    trades: list[Fill] = field(default_factory=list)

    def add(self, other: "Result") -> None:
        for k in ("net", "fees", "fills", "contracts", "unhedged", "unhedged_pnl", "placed", "pulled"):
            setattr(self, k, getattr(self, k) + getattr(other, k))
        self.max_drawdown = max(self.max_drawdown, other.max_drawdown)
        self.trades += other.trades

    def summary(self) -> dict:
        return {"net": round(self.net, 4), "fees": round(self.fees, 4), "fills": self.fills, "contracts": round(self.contracts, 2),
                "unhedged": round(self.unhedged, 2), "unhedged_pnl": round(self.unhedged_pnl, 4),
                "max_drawdown": round(self.max_drawdown, 4), "placed": self.placed, "pulled": self.pulled}


def score(result: Result, drawdown_weight: float = 0.5, unhedged_cost: float = 0.10) -> float:
    """Net P/L, less a charge for risk: half the worst drawdown, and 10¢ for each contract left unhedged
    (on top of what it lost or made: one that happened to win was still a gamble)."""
    return round(result.net - drawdown_weight * result.max_drawdown - unhedged_cost * result.unhedged, 4)


def depth_on(book: dict, side: str, limit: float, action: str) -> float:
    return sum(float(q) for p, q in book.get(side) or [] if (float(p) >= limit - 1e-9 if action == "sell" else float(p) <= limit + 1e-9))


def take(book: dict, action: str, quantity: float, limit: float) -> tuple[float, float]:
    """Take `quantity` on a Kalshi book (sell into its bids down to `limit`, buy its asks up to it):
    (contracts filled, their average price)."""
    levels = book.get("bids" if action == "sell" else "asks") or []
    got = cost = 0.0
    for p, q in levels:
        p, q = float(p), float(q)
        if (action == "sell" and p < limit - 1e-9) or (action == "buy" and p > limit + 1e-9):
            break
        n = min(q, quantity - got)
        got += n
        cost += n * p
        if got >= quantity - 1e-9:
            break
    return got, (cost / got if got else 0.0)


def features(market: Market, quote: resting.Quote, kalshi: dict, polymarket: dict, moves: auto_trader.Moves, now: float,
             unit_start: float, spot: tuple[list, list] = ((), ())) -> dict:
    """The market as it was when a resting order filled: what a new setting could look at."""
    kb, kbq = best(kalshi, "bids")
    ka, kaq = best(kalshi, "asks")
    pb, pbq = best(polymarket, "bids")
    pa, paq = best(polymarket, "asks")
    k_mid = mid(kalshi)
    fair = fair_value(market, spot, now) if spot[0] else None
    hedge_side = "bids" if quote.action == "buy" else "asks"
    return {
        "price_cents": round(quote.price * 100, 1),
        "kalshi_spread_cents": None if kb is None or ka is None else round((ka - kb) * 100, 1),
        "polymarket_spread_cents": None if pb is None or pa is None else round((pa - pb) * 100, 1),
        "kalshi_move_2s_cents": round(moves.swing(market.symbol, "Kalshi", 2.0, now) * 100, 1),
        "kalshi_move_10s_cents": round(moves.swing(market.symbol, "Kalshi", 10.0, now) * 100, 1),
        "polymarket_move_10s_cents": round(moves.swing(market.symbol, "Polymarket", 10.0, now) * 100, 1),
        "kalshi_hedge_depth": round(sum(float(q) for _, q in kalshi.get(hedge_side) or []), 0),
        "polymarket_top_size": paq if quote.action == "buy" else pbq,
        "rested_seconds": round(now - quote.placed_at, 2),
        "edge_vs_kalshi_mid_cents": None if k_mid is None else round((k_mid - quote.price if quote.action == "buy" else quote.price - k_mid) * 100, 1),
        "minutes_in": round((now - unit_start) / 60, 1),
        "minutes_to_settle": None if market.settles is None else round((market.settles - now) / 60, 1),
        # Bitcoin's: its fair value from spot then, and how far the order's price was on the good side of it
        # (buying below it, selling above it): negative, the order traded against fair value
        "fair_cents": None if fair is None else round(fair * 100, 1),
        "edge_vs_fair_cents": None if fair is None else round((fair - quote.price if quote.action == "buy" else quote.price - fair) * 100, 1),
    }


@dataclass
class Delays:
    """How long things take, in seconds: a resting order's placing reaching Polymarket (it rests from
    then), a cancel reaching it (it can still fill until then), and a fill seen and hedged on Kalshi.
    The defaults are the slow end of live orders, not their median (the latency tab, 2026-12-14): the slow
    ones are those picked off. Place: Polymarket's p90 (125 ms). Cancel: its p90 (203 ms) plus a typical
    event loop stall. Hedge: Kalshi's p90 round trip (328 ms) plus hearing of the fill."""

    place: float = 0.125
    cancel: float = 0.3
    hedge: float = 0.4

    @staticmethod
    def medians() -> dict:
        """The latency tab's medians for live orders, in seconds: {place, cancel, hedge}, None where none measured."""
        from trading import latency
        found = latency.snapshot("live")["metrics"]
        out = {}
        for key, name in (("place", "rest_place:Polymarket"), ("cancel", "rest_cancel:Polymarket"), ("hedge", "round_trip:Kalshi")):
            m = found.get(name) or {}
            out[key] = round(m["p50"] / 1000, 3) if m.get("count") and m.get("p50") else None
        return out

    @classmethod
    def measured(cls) -> "Delays":
        """The latency tab's medians (live orders) where it has them, else the defaults."""
        from trading import latency
        found = latency.snapshot("live")["metrics"]

        def p50(name: str, default: float) -> float:
            m = found.get(name) or {}
            return round(m["p50"] / 1000, 3) if m.get("count") and m.get("p50") else default

        base = cls()
        return cls(p50("rest_place:Polymarket", base.place), p50("rest_cancel:Polymarket", base.cancel),
                   p50("round_trip:Kalshi", base.hedge))


def simulate(unit: Unit, options: auto_trader.Options, quantity: float, fill_model: str = "trades",
             delays: Delays | None = None, want_trades: bool = False) -> Result:
    """Replay one unit's books through the resting-order code with these settings, as live: an order
    rests only once its placing has reached Polymarket (refused if the book has come to its price by
    then: post-only), stays fillable until its cancel lands, and a fill's hedge reaches Kalshi later."""
    delays = delays or Delays()
    result = Result()
    events: list[tuple[float, int, str, tuple]] = []  # (when, order, what, args): answers and hedges on their way
    order = [0]
    books: dict[str, tuple[dict, dict]] = {}
    by_symbol = {m.symbol: m for m in unit.markets.values()}
    moves, pauses = auto_trader.Moves(), auto_trader.FastPauses()
    stopped: list[str] = []
    clock = [unit.start]
    running = [0.0, 0.0]  # cumulative P/L, its peak
    fills: list[Fill] = []

    def later(seconds: float, what: str, *args) -> None:
        order[0] += 1
        heapq.heappush(events, (clock[0] + seconds, order[0], what, args))

    def place(quote):
        result.placed += 1
        later(delays.place, "placed", quote)

    def cancel(quote):
        result.pulled += 1
        later(delays.cancel, "cancelled", quote)

    def filled(quote, shares, price):
        market = by_symbol[quote.symbol]
        kalshi, polymarket = books[market.ticker]
        later(delays.hedge, "hedge", quote, shares, price,
              features(market, quote, kalshi, polymarket, moves, clock[0], unit.start, unit.spot) if want_trades else {})

    def stop(reason):
        if not stopped:
            stopped.append(reason)
        rester.pull_all(reason)

    rester = resting.Rester(place, cancel, filled, stop)
    rester.clock = lambda: clock[0]  # its cooldown, in replay time

    def placed(quote):
        market = by_symbol[quote.symbol]
        _, polymarket = books[market.ticker]
        ask, _ = best(polymarket, "asks")
        bid, _ = best(polymarket, "bids")
        crosses = (ask is not None and quote.price >= ask - 1e-9) if quote.action == "buy" else (bid is not None and quote.price <= bid + 1e-9)
        if crosses:
            rester.placed(quote, {"status": "refused", "message": "POST_ONLY: the book came to its price first"})
        else:
            rester.placed(quote, {"status": "resting", "exchange_order_id": f"bt-{id(quote)}"})

    def hedge(quote, shares, price, feats):
        market = by_symbol[quote.symbol]
        kalshi, _ = books[market.ticker]
        action = "sell" if quote.action == "buy" else "buy"
        limit = resting.hedge_limit(quote, options.worst_hedge_cents, getattr(options, "rest_hold_cents", None))
        got, avg = take(kalshi, action, shares, limit)
        fee = resting.kalshi_fee(avg, KALSHI_RATE) * got if got else 0.0
        locked = (avg - price if quote.action == "buy" else price - avg) * got - fee
        missed = shares - got
        # what's left open: valued at closing it on Kalshi now, at any price (its best bid, to sell; ask, to buy), not
        # at how the market settled: a lucky outcome isn't a better setting
        exit_price, _ = best(kalshi, "bids" if quote.action == "buy" else "asks")
        if exit_price is None:
            exit_price = market.final if market.final is not None else price
        open_pnl = (exit_price - price if quote.action == "buy" else price - exit_price) * missed
        pnl = locked + open_pnl
        result.net += pnl
        result.fees += fee
        result.fills += 1
        result.contracts += shares
        result.unhedged += missed
        result.unhedged_pnl += open_pnl
        running[0] += pnl
        running[1] = max(running[1], running[0])
        result.max_drawdown = max(result.max_drawdown, running[1] - running[0])
        if want_trades:
            fills.append(Fill(clock[0], quote.symbol, quote.action, price, shares, got, avg if got else None, fee, pnl, open_pnl, feats))
        rester.book(quote.symbol, pnl)  # the loss limits
        rester.hedged(quote, shares, got, options.unhedged_cap)

    def blocked(market: Market, snap: dict, now: float) -> str | None:
        if outside := auto_trader.outside_range(options, snap):
            return outside
        if options.fast_move_cents is not None:
            risky = auto_trader.too_risky(options, moves, market.symbol, 0.0, now=now, pauses=pauses)
            if risky:
                later(max(pauses.left(market.symbol, now), options.fast_seconds), "recheck", market.symbol)
                return risky
        if market.settles is not None and market.settles - now < options.settle_stop_seconds:
            return "settling"
        return None

    def step(market: Market, now: float) -> None:
        kalshi, polymarket = books[market.ticker]
        snap = snapshot(market.symbol, kalshi, polymarket)
        quotes = paper_trading.platform_quotes(snap)
        fill(market.symbol, quotes)
        if stopped:
            return
        move = moves.swing(market.symbol, "Kalshi", options.fast_seconds, now) if options.edge_per_move else 0.0
        rester.update(market.symbol, quotes, KALSHI_RATE, options, quantity, True, blocked(market, snap, now), now=now,
                      kalshi_depth=kalshi if options.rest_min_depth or options.depth_share else None,
                      in_play=market.begins is not None and now >= market.begins,
                      settles_in=None if market.settles is None else market.settles - now, kalshi_move=move)

    def fill(symbol: str, quotes: dict) -> None:
        """Polymarket's book trading through a resting order (or one being cancelled: still there) fills it."""
        p = quotes.get("Polymarket") or {}
        past = resting.TICK if fill_model == "through" else 0.0  # "trades": the books' trading through too, and each trade
        for action in resting.ACTIONS:
            quote = rester.quotes.get((symbol, action))
            if quote is None or quote.state not in ("resting", "cancelling"):
                continue
            through = (p.get("ask") is not None and p["ask"] <= quote.price - past + 1e-9) if action == "buy" else \
                (p.get("bid") is not None and p["bid"] >= quote.price + past - 1e-9)
            if through:
                shares = quote.left()
                quote.filled = quote.quantity
                rester._done(quote)
                rester._fill(quote, shares, quote.price)

    def due(until: float) -> None:
        while events and events[0][0] <= until:
            when, _, what, args = heapq.heappop(events)
            clock[0] = when
            if what == "placed":
                placed(*args)
            elif what == "cancelled":
                rester.cancelled(args[0], {"status": "cancelled"})
            elif what == "hedge":
                hedge(*args)
            elif what == "recheck" and not stopped:
                step(by_symbol[args[0]], when)

    def traded(market: Market, trade: Print) -> None:
        """A Polymarket trade: a resting order better than its price, on the side its taker hit, was in
        front of it (alone at its price: it's a cent inside the book), so it fills, up to the trade's size."""
        for action in resting.ACTIONS:
            quote = rester.quotes.get((market.symbol, action))
            if quote is None or quote.state not in ("resting", "cancelling"):
                continue
            hit = (trade.taker == "sell" and trade.price <= quote.price + 1e-9) if action == "buy" else \
                (trade.taker == "buy" and trade.price >= quote.price - 1e-9)
            if not hit:
                continue
            shares = round(min(trade.quantity, quote.left()), 6)
            if shares <= 1e-9:
                continue
            quote.filled = round(quote.filled + shares, 6)
            if quote.left() <= 1e-9:
                rester._done(quote)
            rester._fill(quote, shares, quote.price)

    for at, ticker, kalshi, polymarket in unit.ticks:
        due(at)  # what lands before this change: on the books then
        clock[0] = at
        market = unit.markets[ticker]
        if kalshi is None:  # a trade
            if fill_model == "trades" and ticker in books and not stopped:
                traded(market, polymarket)
            continue
        books[ticker] = (kalshi, polymarket)
        moves.record(snapshot(market.symbol, kalshi, polymarket), now=at)
        if not stopped:
            step(market, at)
        if want_trades and fills:
            markout(fills, market, kalshi, at)
    due(math.inf)
    result.stopped = stopped[0] if stopped else None
    result.trades = fills
    return result


def markout(fills: list[Fill], market: Market, kalshi: dict, now: float) -> None:
    """Fill in fills' markouts: the Polymarket leg's P/L against Kalshi's mid MARKOUT_SECONDS after."""
    m = mid(kalshi)
    if m is None:
        return
    for f in fills:
        if f.symbol != market.symbol:
            continue
        for seconds in MARKOUT_SECONDS:
            if seconds not in f.markouts and now - f.at >= seconds:
                f.markouts[seconds] = round(((m - f.price) if f.action == "buy" else (f.price - m)) * f.quantity, 4)


def run(units: list[Unit], options: auto_trader.Options, quantity: float, fill_model: str = "trades",
        delays: Delays | None = None, want_trades: bool = False) -> Result:
    total = Result()
    for unit in units:
        total.add(simulate(unit, options, quantity, fill_model, delays, want_trades=want_trades))
    return total


# --- the search ---

# What the search tries, by setting: each a list of values (None: off).
SPACE: dict[str, list] = {
    "rest_edge_cents": [1, 1.5, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20],  # fills seen live at 10-12¢
    "worst_hedge_cents": [0, 1, 2, 3, 5],
    "rest_hold_cents": [None, 1, 2, 3],
    "min_rest_ms": [250, 500, 1000, 2000, 5000],
    "fast_move_cents": [None, 2, 3, 5, 8, 12],
    "fast_seconds": [1, 2, 3, 5],
    "fast_pause_seconds": [0, 5, 15, 30, 60],
    "rest_min_depth": [None, 1, 2, 5, 10],
    "min_bid_cents": [None, 3, 5, 10],
    "max_ask_cents": [None, 90, 95, 97],
    "inplay_edge_cents": [None, 2, 3, 5, 8],
    "inplay_quantity": [None, 0, 1, 2],
    "edge_per_move": [None, 0.25, 0.5, 1],
    "edge_per_spread": [None, 0.25, 0.5, 1],
    "late_edge_cents": [None, 1, 2, 4],
    "late_seconds": [60, 120, 300, 600],
    "depth_share": [None, 0.1, 0.25, 0.5],
    "max_imbalance": [None, 3, 5, 10],
    "fill_cooldown_seconds": [None, 5, 15, 30, 60],
    "market_loss_limit": [None, 1, 3, 10],
}


# A wide search's values: the far ends too, to find roughly where a setting works (each within what the
# settings tab accepts: auto_trader.check_options). Then a normal or fine-tuning search to narrow it down.
SPACE_WIDE: dict[str, list] = {
    "rest_edge_cents": [0.5, 1, 2, 3, 5, 8, 12, 15, 20, 25, 30, 40],
    "worst_hedge_cents": [0, 1, 2, 3, 5, 8, 12, 20],
    "rest_hold_cents": [None, 1, 2, 3, 5, 8, 12],
    "min_rest_ms": [0, 100, 250, 500, 1000, 2000, 5000, 10000, 30000, 60000],
    "fast_move_cents": [None, 1, 2, 3, 5, 8, 12, 20, 30],
    "fast_seconds": [0.5, 1, 2, 3, 5, 7, 10],
    "fast_pause_seconds": [0, 5, 15, 30, 60, 120, 300, 600],
    "rest_min_depth": [None, 0.5, 1, 2, 5, 10, 20, 50],
    "min_bid_cents": [None, 1, 3, 5, 10, 15, 20, 30],
    "max_ask_cents": [None, 70, 80, 85, 90, 95, 97, 99],
    "inplay_edge_cents": [None, 1, 2, 3, 5, 8, 12, 20],
    "inplay_quantity": [None, 0, 1, 2, 3, 5],
    "edge_per_move": [None, 0.1, 0.25, 0.5, 1, 2, 3],
    "edge_per_spread": [None, 0.1, 0.25, 0.5, 1, 2, 3],
    "late_edge_cents": [None, 1, 2, 4, 8, 15],
    "late_seconds": [30, 60, 120, 300, 600, 1200, 1800],
    "depth_share": [None, 0.05, 0.1, 0.25, 0.5, 0.75, 1],
    "max_imbalance": [None, 1.5, 2, 3, 5, 10, 20, 50],
    "fill_cooldown_seconds": [None, 1, 5, 15, 30, 60, 120, 300],
    "market_loss_limit": [None, 0.5, 1, 3, 10, 25, 50],
}
# Every value either list has, in order (off first): a fine-tuning search's steps
SPACE_ALL: dict[str, list] = {
    key: ([None] if None in SPACE[key] + SPACE_WIDE[key] else [])
    + sorted({v for v in SPACE[key] + SPACE_WIDE[key] if v is not None})
    for key in SPACE
}
# The value lists a search can use: normal (SPACE), wide (SPACE_WIDE), or fine (near each group's own, SPACE_ALL)
RANGES = ("normal", "wide", "fine")
FINE_STEPS = 2


def spaces_for(range_: str, options: auto_trader.Options, families, keys: list[str]) -> dict[str, dict] | None:
    """Each group's values to try (search's spaces) for a range; None: SPACE's."""
    if range_ == "wide":
        return {family: {k: SPACE_WIDE[k] for k in keys} for family in families}
    if range_ == "fine":
        return {family: near(options, family, keys, FINE_STEPS, SPACE_ALL) for family in families}
    return None


def with_values(options: auto_trader.Options, values: dict) -> auto_trader.Options:
    return replace(options, **values)


def candidates(base: dict, keys: list[str], count: int, seed: int = 1, space: dict | None = None) -> list[dict]:
    """The settings tried: the current ones first, then `count` random changes of the chosen keys
    (each value from `space`, else SPACE), no repeats."""
    space = space or SPACE
    rng = random.Random(seed)
    seen = {tuple(sorted(base.items(), key=lambda kv: kv[0]))}
    found = [dict(base)]
    tries = 0
    while len(found) < count + 1 and tries < count * 50:
        tries += 1
        values = dict(base) | {k: rng.choice(space[k]) for k in keys}
        key = tuple(sorted(values.items(), key=lambda kv: kv[0]))
        if key not in seen:
            seen.add(key)
            found.append(values)
    return found


def split(units: list[Unit], held: float = 0.3) -> tuple[list[Unit], list[Unit]]:
    """The units oldest first, the newest `held` share held back for testing (at least one, if two or more)."""
    if len(units) < 2:
        return units, []
    n = max(1, round(len(units) * held))
    return units[:-n], units[-n:]


@dataclass
class Tried:
    values: dict
    train: dict
    test: dict | None
    train_score: float
    test_score: float | None


def evaluate(units_train: list[Unit], units_test: list[Unit], options: auto_trader.Options, values: dict, quantity: float,
             fill_model: str) -> Tried:
    o = with_values(options, values)
    train = run(units_train, o, quantity, fill_model)
    test = run(units_test, o, quantity, fill_model) if units_test else None
    return Tried(values, train.summary(), test.summary() if test else None, score(train), score(test) if test else None)


def pick(tried: list[Tried], top: int = 5) -> Tried:
    """The best: of the `top` best on the games trained on, the best on those held back (or on
    training, without any held back). The current settings (first) win a tie."""
    leaders = sorted(tried, key=lambda t: -t.train_score)[:top]
    if all(t.test_score is None for t in leaders):
        return leaders[0]
    return max(leaders, key=lambda t: (t.test_score, t.train_score))


MIN_LEAGUE_UNITS = 4  # a league gets its own settings only with this many games (Bitcoin: markets)
# Successive halving (search): the settings tried run on a third of a group's training units, the worse half
# dropped; on the next third, half again; the rest on everything. About 2-3x fewer runs for much the same pick.
HALVING_STAGES = 3
MIN_HALVING_UNITS = 6  # a group with fewer training units runs every setting on all of them
MIN_SURVIVORS = 8  # never fewer left than this (pick's finalists come from them)
MIN_FILLS = 10  # settings are suggested only with this many fills where searched: trading (almost) nothing scores 0, not a finding
RARE_SHOWN = 5  # settings that made money on fewer fills than that, shown anyway (rare_fills): a lead, not a suggestion
RARE_TRADES = 3  # of those, the best this many run again for their fills, each listed


def findings(trades: list[Fill], buckets: int = 4) -> list[dict]:
    """For each feature, the fills split into `buckets` by its value (equal counts), each bucket's
    fills, net P/L and average 5 s markout: where they differ a lot, a setting on that feature may pay."""
    out = []
    if len(trades) < buckets * 3:
        return out
    for name in trades[0].features:
        rows = [(f.features.get(name), f) for f in trades if f.features.get(name) is not None]
        if len(rows) < buckets * 3:
            continue
        rows.sort(key=lambda r: r[0])
        size = math.ceil(len(rows) / buckets)
        parts = []
        for i in range(0, len(rows), size):
            chunk = rows[i:i + size]
            marks = [f.markouts.get(MARKOUT_SECONDS[0]) for _, f in chunk if f.markouts.get(MARKOUT_SECONDS[0]) is not None]
            parts.append({"from": chunk[0][0], "to": chunk[-1][0], "fills": len(chunk),
                          "net": round(sum(f.pnl for _, f in chunk), 4),
                          "per_fill": round(sum(f.pnl for _, f in chunk) / len(chunk), 4),
                          "markout_5s": round(sum(marks) / len(marks), 4) if marks else None,
                          "unhedged": round(sum(f.quantity - f.hedged for _, f in chunk), 2)})
        per = [p["per_fill"] for p in parts]
        out.append({"feature": name, "buckets": parts, "spread": round(max(per) - min(per), 4)})
    return sorted(out, key=lambda f: -f["spread"])


def by_scope(units: list[Unit]) -> dict[str, dict[str, list[Unit]]]:
    """family -> {"*": all its units, league: its units}."""
    found: dict[str, dict[str, list[Unit]]] = defaultdict(lambda: defaultdict(list))
    for unit in units:
        found[unit.family]["*"].append(unit)
        if unit.sub:
            found[unit.family][unit.sub].append(unit)
    return found


# --- a search, run in the background ---

def unit_options(options: auto_trader.Options, unit: Unit, values: dict) -> auto_trader.Options:
    """The settings a unit trades under (its group's and league's own over the rest), with `values` over them."""
    return replace(auto_trader.for_group(options, unit.group, unit.sub), **values)


def unit_quantity(options: auto_trader.Options, unit: Unit, default: int) -> int:
    own = auto_trader.for_group(options, unit.group, unit.sub).quantity
    return int(default if own is None else own)


def run_unit(unit: Unit, options: auto_trader.Options, values: dict, quantity: int, fill_model: str, delays: Delays,
             want_trades: bool = False, how: dict | None = None) -> Result:
    """One unit's replay with `values` over its settings: a search's step (results add up across units).
    how (a robustness check's harder runs): {"slow": order times multiplied by it, "fill_model": another}."""
    if how:
        slow = float(how.get("slow") or 1)
        delays = Delays(delays.place * slow, delays.cancel * slow, delays.hedge * slow)
        fill_model = how.get("fill_model") or fill_model
    return simulate(unit, unit_options(options, unit, values), unit_quantity(options, unit, quantity), fill_model, delays,
                    want_trades=want_trades)


def local_runner(units: list[Unit], options: auto_trader.Options, quantity: int, fill_model: str, delays: Delays):
    """Runs a search's steps here, one after another (the job spreads them over processes instead). A step:
    (unit key, values, want_trades), or with a fourth, how (run_unit)."""
    by_key = {u.key: u for u in units}

    def runner(steps: list[tuple]):
        for key, values, want_trades, *how in steps:
            yield run_unit(by_key[key], options, values, quantity, fill_model, delays, want_trades, how[0] if how else None)
    return runner


def halving_plan(units: list[Unit], tries: int) -> list[tuple[list[Unit], int]]:
    """A group's stages: (the units run in it, how many settings run on them). Its training units dealt into
    HALVING_STAGES slices across their whole time (each a fair sample, not only the oldest); the last stage
    also has the units held back. One stage, everything, with too few units or settings to halve."""
    train, test = split(units)
    if len(train) < MIN_HALVING_UNITS or tries <= MIN_SURVIVORS:
        return [(units, tries)]
    slices = [train[i::HALVING_STAGES] for i in range(HALVING_STAGES)]
    plan, keep = [], tries
    for i, part in enumerate(slices):
        plan.append((part + (test if i == len(slices) - 1 else []), keep))
        keep = max(MIN_SURVIVORS, math.ceil(keep / 2))
    return plan


def rank_so_far(results: dict, units: list[Unit], alive: list[dict], share: float) -> list[dict]:
    """The settings still running, best first on the units run so far: those on course for MIN_FILLS
    (their fills so far against `share` of it) before the rest, then by score. The current settings
    (first) always stay first, so they're always run in full."""
    def key(values: dict) -> tuple:
        so_far = total(results, units, values)
        return (so_far.summary()["fills"] >= MIN_FILLS * share, score(so_far))
    current, rest = alive[0], alive[1:]
    return [current] + sorted(rest, key=key, reverse=True)


def frozen(values: dict) -> tuple:
    return tuple(sorted(values.items()))


def total(results: dict, units: list[Unit], values: dict) -> Result:
    whole = Result()
    for unit in units:
        whole.add(results[(unit.key, frozen(values))])
    return whole


def scope_result(units: list[Unit], tries: list[dict], results: dict) -> dict:
    """A scope's (a group's, or a league's) settings tried, judged on its newest units held back."""
    train, test = split(units)
    tried = []
    for values in tries:
        a = total(results, train, values)
        b = total(results, test, values) if test else None
        tried.append(Tried(values, a.summary(), b.summary() if b else None, score(a), score(b) if b else None))
    best = pick([tried[0]] + [t for t in tried[1:] if t.train["fills"] >= MIN_FILLS])
    ranked = sorted(tried, key=lambda t: -(t.test_score if t.test_score is not None else t.train_score))
    return {"units": len(units), "train_units": len(train), "test_units": len(test), "min_fills": MIN_FILLS,
            "current": tried[0].__dict__, "best": best.__dict__, "tried": [t.__dict__ for t in ranked[:15]]}


def search(units: list[Unit], options: auto_trader.Options, keys: list[str], count: int, quantity: int,
           fill_model: str = "trades", delays: Delays | None = None, progress=None, runner=None,
           spaces: dict[str, dict] | None = None) -> dict:
    """The search (see the module's docstring): each family's settings tried (the current ones first) on
    each of its units, every step at once (`runner`: the job's processes); a family's best, picked on its
    newest units held back; a league's own best from the same tries on its own units, kept only with
    MIN_LEAGUE_UNITS units and if it beats the family's best on the league's units held back. Then each
    family's best run again for its fills: findings. progress(done, total) as steps finish.
    spaces: a family's own values to try, by setting (mega's last stage: near what it has), else SPACE's."""
    delays = delays or Delays()
    runner = runner or local_runner(units, options, quantity, fill_model, delays)
    scopes = by_scope(units)
    tries = {family: candidates({}, keys, count, seed=1, space=(spaces or {}).get(family)) for family in scopes}
    plans = {family: halving_plan(s["*"], len(tries[family])) for family, s in scopes.items()}
    total_steps = (sum(n * len(stage) for plan in plans.values() for stage, n in plan)
                   + sum(len(s["*"]) for s in scopes.values()))
    if progress is not None:
        progress(0, total_steps)  # the total, before any step (a runner reports its own as it goes)
    results: dict = {}
    done = 0
    alive = {family: list(tries[family]) for family in scopes}  # the settings still in each group's running
    seen: dict[str, list[Unit]] = {family: [] for family in scopes}
    dropped: dict[str, int] = {family: 0 for family in scopes}
    for stage in range(HALVING_STAGES):
        steps = []
        for family, plan in plans.items():
            if stage < len(plan):
                stage_units, keep = plan[stage]
                alive[family] = alive[family][:keep] if stage == 0 else alive[family]
                steps += [(u.key, values, False) for u in stage_units for values in alive[family]]
        for (key, values, _), result in zip(steps, runner(steps)):
            results[(key, frozen(values))] = result
            done += 1
            if progress is not None:
                progress(done, total_steps)
        for family, plan in plans.items():
            if stage + 1 < len(plan):  # drop the worse half before the next stage
                seen[family] += plan[stage][0]
                keep = plan[stage + 1][1]
                share = len(seen[family]) / max(1, len(split(scopes[family]["*"])[0]))
                ranked = rank_so_far(results, seen[family], alive[family], share)
                dropped[family] += len(alive[family]) - keep
                alive[family] = ranked[:keep]
    every_try = tries  # all the settings tried, the dropped ones too (rare_fills)
    tries = {family: alive[family] for family in scopes}  # what ran on every unit
    out = {}
    bests = {}
    for family, s in scopes.items():
        group = scope_result(s["*"], tries[family], results)
        bests[family] = group["best"]["values"]
        leagues = {}
        for sub, sub_units in s.items():
            if sub == "*" or len(s) == 2 and len(sub_units) == len(s["*"]) and family != auto_trader.BTC_FAMILY:
                continue  # a family of one league: the group's search is the league's
            if len(sub_units) < MIN_LEAGUE_UNITS:
                leagues[sub] = {"units": len(sub_units), "own": False,
                                "why": f"only {len(sub_units)} recorded (needs {MIN_LEAGUE_UNITS}): uses the group's"}
                continue
            own = scope_result(sub_units, tries[family], results)
            _, test = split(sub_units)
            group_score = score(total(results, test, bests[family]))
            beats = own["best"]["test_score"] is not None and own["best"]["test_score"] > group_score + 1e-9
            leagues[sub] = own | {"own": beats, "group_test_score": group_score,
                                  "why": "beat the group's settings on its units held back" if beats
                                  else "the group's did as well on its units held back"}
        out[family] = group | {"leagues": leagues, "dropped_early": dropped[family]}
    again = [(u.key, bests[family], True) for family, s in scopes.items() for u in s["*"]]
    found: dict[str, Result] = defaultdict(Result)
    family_of_unit = {u.key: family for family, s in scopes.items() for u in s["*"]}
    for (key, _, _), result in zip(again, runner(again)):
        found[family_of_unit[key]].add(result)
        done += 1
        if progress is not None:
            progress(done, total_steps)
    for family, s in scopes.items():
        whole = found[family]
        out[family] |= {"findings": findings(whole.trades), "best_all": whole.summary(), "trade_prints": sum(u.trades for u in s["*"])}
    rare = {family: rare_fills(s["*"], every_try[family], results) for family, s in scopes.items()}
    again = [(u.key, r["values"], True) for family in scopes for r in rare[family][:RARE_TRADES] for u in r.pop("units")]
    for family in scopes:
        for r in rare[family][RARE_TRADES:]:
            r.pop("units")
    by_key = {u.key: u for u in units}
    listed: dict[tuple, list] = defaultdict(list)
    if again and progress is not None:
        progress(done, done + len(again))
    for n, ((key, values, _), result) in enumerate(zip(again, runner(again))):
        listed[frozen(values)] += [fill_row(f, by_key[key]) for f in result.trades]
        if progress is not None:
            progress(done + n + 1, done + len(again))
    for family in scopes:
        for r in rare[family][:RARE_TRADES]:
            r["trades"] = sorted(listed[frozen(r["values"])], key=lambda t: t["at"])
        out[family]["rare"] = rare[family]
    return out


def rare_fills(units: list[Unit], tries: list[dict], results: dict) -> list[dict]:
    """Settings that made money on too few fills to suggest (1 to MIN_FILLS - 1), on every recording each
    ran on (one dropped partway ran on fewer): a lead for a strategy, not a finding. Best net first."""
    found = []
    for values in tries[1:]:  # not yours
        ran = [u for u in units if (u.key, frozen(values)) in results]
        whole = Result()
        for u in ran:
            whole.add(results[(u.key, frozen(values))])
        fills = whole.summary()["fills"]
        if 1 <= fills < MIN_FILLS and whole.net > 0:
            found.append({"values": values, "summary": whole.summary(), "ran_on": len(ran), "of": len(units), "units": ran})
    found.sort(key=lambda r: (-r["summary"]["net"], r["summary"]["fills"]))
    return found[:RARE_SHOWN]


def fill_row(f: Fill, unit: Unit) -> dict:
    """A fill as listed: when, which market, what was done, and what it made."""
    market = unit.markets.get(f.symbol) or next((m for m in unit.markets.values() if m.symbol == f.symbol), None)
    return {"at": f.at, "recording": unit.label, "market": (market.title or market.symbol) if market else f.symbol, "action": f.action,
            "price": round(f.price, 4), "quantity": f.quantity, "hedged": f.hedged,
            "hedge_price": None if f.hedge_price is None else round(f.hedge_price, 4), "fee": round(f.fee, 4), "net": round(f.pnl, 4)}


# --- a mega search: section by section, each stage starting from the last's ---

MEGA_FINAL_SHARE = 0.15  # each group's newest recordings kept out of every stage: the honest test at the end
MEGA_MIN_FINAL = 4  # a group with fewer recordings than this keeps none out
MEGA_MARGIN = 0.25  # a stage's change is kept only if it beats what it has, held back, by this ($ of score) ...
MEGA_MARGIN_SHARE = 0.05  # ... or this share of it, whichever is more: noise shouldn't move settings
MEGA_PASSES = 2


def set_aside(units: list[Unit], share: float = MEGA_FINAL_SHARE) -> tuple[list[Unit], list[Unit]]:
    """(searched in the stages, kept out until the end): each group's newest `share` of recordings kept out."""
    searched, kept = [], []
    for family, s in by_scope(units).items():
        group = s["*"]
        n = round(len(group) * share) if len(group) >= MEGA_MIN_FINAL else 0
        searched += group[:len(group) - n]
        kept += group[len(group) - n:]
    return searched, kept


def beats(new: float | None, old: float | None) -> bool:
    """A stage's change is kept: better held back than what it has, by the margin."""
    if new is None or old is None:
        return False
    return new > old + max(MEGA_MARGIN, MEGA_MARGIN_SHARE * abs(old))


def take_on(options: auto_trader.Options, scope: str, values: dict, subs: list[str] = ()) -> auto_trader.Options:
    """`values` put on a group (or sub group) as the settings tab's Apply does: a group's values clear its sub
    groups' own for the same settings, so every market in it trades them, as they were tried."""
    groups = {k: dict(v) for k, v in (options.group_options or {}).items()}
    groups[scope] = (groups.get(scope) or {}) | values
    for sub in subs:
        if sub in groups:
            groups[sub] = {k: v for k, v in groups[sub].items() if k not in values}
            if not groups[sub]:
                del groups[sub]
    return replace(options, group_options=groups)


def own_value(options: auto_trader.Options, scope: str, key: str):
    """A setting's value for a group as a whole: its own, else everyone's."""
    found = (options.group_options or {}).get(scope) or {}
    return found[key] if key in found else getattr(options, key)


def near(options: auto_trader.Options, family: str, keys: list[str], steps: int = 1, space: dict | None = None) -> dict:
    """Each setting's values within `steps` of the group's own (mega's last stage; a fine-tuning search),
    from `space` (else SPACE)."""
    out = {}
    for key in keys:
        values = (space or SPACE)[key]
        have = own_value(options, family, key)
        if have in values:
            i = values.index(have)
        else:  # not one of SPACE's: the nearest (off counts as the first)
            numbers = [(abs((v if v is not None else 0) - (have if have is not None else 0)), n) for n, v in enumerate(values)]
            i = min(numbers)[1]
        out[key] = values[max(0, i - steps):i + steps + 1]
    return out


def changes(before: auto_trader.Options, after: auto_trader.Options, scope: str) -> dict:
    """A scope's settings changed between two: what to put on it on the settings tab."""
    a, b = (before.group_options or {}).get(scope) or {}, (after.group_options or {}).get(scope) or {}
    out = {}
    for key in SPACE:
        if key in b and (key not in a or a[key] != b[key]):
            out[key] = b[key]
    return out


def mega(units: list[Unit], options: auto_trader.Options, sections: list[dict], count: int, quantity: int,
         fill_model: str = "trades", delays: Delays | None = None, progress=None, make_runner=None,
         passes: int = MEGA_PASSES, stage=None, range_: str = "normal") -> tuple[dict, dict]:
    """A search section by section, each starting from what the last kept, then all of them together near
    what it has, all on the recordings left after each group's newest are set aside (set_aside), which
    judge it once, at the end. Your settings are never changed: it keeps its own copy (the candidate).

    A stage is one search (search) of a section's settings, the candidate as "yours". A group's suggestion
    is kept if it beats the candidate on its recordings held back by the margin (beats); then a sub group's
    own suggestion, the same way. A pass is every section; passes stop early once one keeps nothing.

    make_runner(options): a search's runner for those settings (default: local). stage(info): told each
    stage as it starts, {n, name, pass}. range_: the stages' values (spaces_for); the last stage's are
    always every value a step either side (SPACE_ALL). Returns (results like search's, by group, for the cards: your
    settings against the candidate, "held back" being the recordings set aside; the stages, as a log)."""
    delays = delays or Delays()
    make_runner = make_runner or (lambda o: local_runner(units, o, quantity, fill_model, delays))
    searched, kept = set_aside(units)
    scopes = by_scope(searched)
    candidate = options
    log: list[dict] = []
    plan = [(p, sec["name"], [k for k in sec["keys"] if k in SPACE]) for p in range(passes) for sec in sections]
    every = sorted({k for sec in sections for k in sec["keys"] if k in SPACE})
    n = 0

    def one(name: str, keys: list[str], p: int | None, spaces: dict | None = None) -> bool:
        nonlocal candidate, n
        n += 1
        if stage is not None:
            stage({"n": n, "name": name, "pass": p})
        found = search(searched, candidate, keys, count, quantity, fill_model, delays, progress,
                       make_runner(candidate), spaces)
        kept_any, entry = False, {"n": n, "name": name, "pass": p, "keys": keys, "groups": {}}
        for family, r in found.items():
            subs = [sub for sub in scopes[family] if sub != "*"]
            before = r["current"]["test_score"] if r["current"]["test_score"] is not None else r["current"]["train_score"]
            after = r["best"]["test_score"] if r["best"]["test_score"] is not None else r["best"]["train_score"]
            took = {}
            if r["best"]["values"] and beats(after, before):
                candidate = take_on(candidate, family, r["best"]["values"], subs)
                took[family] = r["best"]["values"]
            for sub, l in r["leagues"].items():
                if l.get("own") and l.get("best") and l["best"]["values"]:
                    if beats(l["best"]["test_score"], l["current"]["test_score"]):
                        candidate = take_on(candidate, sub, l["best"]["values"])
                        took[sub] = l["best"]["values"]
            kept_any = kept_any or bool(took)
            entry["groups"][family] = {"before": before, "after": after, "kept": took,
                                       "tried": r["best"]["values"], "fills": r["best"]["train"]["fills"]}
        log.append(entry)
        return kept_any

    for p in range(passes):
        any_kept = False
        for _, name, keys in [x for x in plan if x[0] == p]:
            if keys:
                any_kept = one(name, keys, p + 1, spaces_for(range_, candidate, scopes, keys)) or any_kept
        if not any_kept:
            break
    if every:
        one("All sections, near what it has", every, None, {family: near(candidate, family, every, 1, SPACE_ALL) for family in scopes})
    if stage is not None:
        stage({"n": n + 1, "name": "Your settings against the result, on the recordings set aside", "pass": None})
    out, mine, theirs = compare(units, searched, kept, options, candidate, quantity, fill_model, delays, progress, make_runner)
    if stage is not None:
        stage({"n": n + 2, "name": "Robustness: slower orders, harder fills, each changed setting a step either side", "pass": None})
    checks = mega_checks(units, kept, options, candidate, mine, theirs, log, fill_model, progress, make_runner)
    for family, check in checks.items():
        out[family]["check"] = check
    return out, {"stages": log, "searched_units": len(searched), "kept_units": len(kept), "passes": passes, "range": range_}


def compare(units: list[Unit], searched: list[Unit], kept: list[Unit], options: auto_trader.Options,
            candidate: auto_trader.Options, quantity: int, fill_model: str, delays: Delays, progress, make_runner) -> dict:
    """Mega's result per group, shaped like search's for the cards: your settings ("current") against the
    candidate ("best", its values what changed on the group), where searched and on the recordings set aside;
    a sub group with its own changes as a league of its own."""
    in_kept = {u.key for u in kept}
    steps = [(u.key, {}, False) for u in units]
    total_steps = 3 * len(units)
    if progress is not None:
        progress(0, total_steps)
    mine = dict(zip([u.key for u in units], make_runner(options)(steps)))
    if progress is not None:
        progress(len(units), total_steps)
    theirs = dict(zip([u.key for u in units], make_runner(candidate)([(k, v, True) for k, v, _ in steps])))
    if progress is not None:
        progress(total_steps, total_steps)

    def tried(values: dict, results: dict, group: list[Unit]) -> dict:
        a, b = Result(), Result()
        for u in group:
            (b if u.key in in_kept else a).add(results[u.key])
        has_b = any(u.key in in_kept for u in group)
        return Tried(values, a.summary(), b.summary() if has_b else None, score(a),
                     score(b) if has_b else None).__dict__

    out = {}
    for family, s in by_scope(units).items():
        group = s["*"]
        n_kept = sum(1 for u in group if u.key in in_kept)
        values = changes(options, candidate, family)
        whole = Result()
        for u in group:
            whole.add(theirs[u.key])
        leagues = {}
        for sub, sub_units in s.items():
            if sub == "*":
                continue
            own = changes(options, candidate, sub)
            k = sum(1 for u in sub_units if u.key in in_kept)
            leagues[sub] = {"units": len(sub_units), "train_units": len(sub_units) - k, "test_units": k, "min_fills": MIN_FILLS,
                            "own": bool(own), "current": tried({}, mine, sub_units), "best": tried(own, theirs, sub_units),
                            "tried": [],
                            "why": "the mega search kept changes of its own" if own else "no changes of its own kept: takes the group's"}
        out[family] = {"units": len(group), "train_units": len(group) - n_kept, "test_units": n_kept, "min_fills": MIN_FILLS,
                       "current": tried({}, mine, group), "best": tried(values, theirs, group), "tried": [],
                       "leagues": leagues, "dropped_early": 0, "findings": findings(whole.trades), "best_all": whole.summary(),
                       "trade_prints": sum(u.trades for u in group)}
    return out, mine, theirs


def mega_checks(units: list[Unit], kept: list[Unit], options: auto_trader.Options, candidate: auto_trader.Options,
                mine: dict, theirs: dict, log: list[dict], fill_model: str, progress, make_runner) -> dict:
    """A robustness check of mega's result per group, shaped like robustness's, without another search: your
    settings and the result come from compare's runs; added only the result with orders SLOWER and fills a cent
    past the price, and each setting it changed (on the group or a sub group) a step either side, put on every
    unit of the group. The recordings set aside are the ones no stage saw; and a check that its stages settled."""
    scopes = by_scope(units)
    seen = {u.key for u in units} - {u.key for u in kept}
    plan: dict[str, dict] = {}
    steps: list[tuple] = []
    for family, s in scopes.items():
        group = s["*"]
        changed = sorted(set(changes(options, candidate, family))
                         | {k for sub in s if sub != "*" for k in changes(options, candidate, sub)})
        variants: list[tuple[str, dict, dict | None]] = [(f"slow_{x}", {}, {"slow": x}) for x in SLOWER]
        if fill_model != "through":
            variants.append(("through", {}, {"fill_model": "through"}))
        beside: dict[str, list] = {}
        for key in changed:
            beside[key] = steps_beside(key, own_value(candidate, family, key))
            variants += [(f"{key}:{side}", {key: value}, None) for side, value in beside[key]]
        plan[family] = {"variants": variants, "beside": beside, "changed": changed}
        steps += [(family, name, (u.key, v, False, how) if how else (u.key, v, False)) for name, v, how in variants for u in group]
    if progress is not None:
        progress(0, len(steps))
    per: dict[tuple[str, str], dict[str, Result]] = defaultdict(dict)
    for done, ((family, name, step), result) in enumerate(zip(steps, make_runner(candidate)([x[2] for x in steps])), start=1):
        per[(family, name)][step[0]] = result
        if progress is not None:
            progress(done, len(steps))

    def whole(results: dict, among: list[Unit]) -> Result:
        found = Result()
        for u in among:
            found.add(results[u.key])
        return found

    def brief(result: Result) -> dict:
        return result.summary() | {"score": score(result)}

    out = {}
    for family, s in scopes.items():
        group = s["*"]
        checked = whole(theirs, group)
        names = [n for n, _, _ in plan[family]["variants"] if ":" not in n]
        stress = [{"name": "yours", "summary": brief(whole(mine, group))}, {"name": "checked", "summary": brief(checked)}] + \
                 [{"name": n, "summary": brief(whole(per[(family, n)], group))} for n in names]
        markets = sorted(({"key": u.key, "label": u.label, "sub": u.sub, "start": u.start, "seen": u.key in seen,
                           "net": round(theirs[u.key].net, 4), "fills": theirs[u.key].fills, "unhedged": round(theirs[u.key].unhedged, 2),
                           "yours": round(mine[u.key].net, 4)} for u in group), key=lambda m: -m["net"])
        steps_out = []
        for key in plan[family]["changed"]:
            found = {}
            for side, value in plan[family]["beside"][key]:
                r = whole(per[(family, f"{key}:{side}")], group)
                found[side] = {"value": value, "net": round(r.net, 4), "fills": r.fills, "score": score(r)}
            nets = [x["net"] for x in found.values()]
            if checked.net <= 1e-9 or not nets:
                verdict = None
            elif any(x < -1e-9 for x in nets):
                verdict = "fragile"
            elif all(x >= STEADY_SHARE * checked.net for x in nets):
                verdict = "steady"
            else:
                verdict = "sensitive"
            steps_out.append({"key": key, "value": own_value(candidate, family, key), "below": found.get("below"),
                              "above": found.get("above"), "verdict": verdict})
        unseen = [u for u in group if u.key not in seen]
        checks = robust_checks(checked, markets, markets[0]["net"] if markets else 0.0, {x["name"]: x["summary"] for x in stress},
                               steps_out, brief(whole(theirs, unseen)) if unseen else None, len(unseen), True)
        checks.append(settled(log, family))
        out[family] = {"units": len(group), "summary": brief(checked), "stress": stress, "markets": markets, "steps": steps_out,
                       "checks": checks, "unseen": {"units": len(unseen), "summary": brief(whole(theirs, unseen)) if unseen else None,
                                                    "yours": brief(whole(mine, unseen)) if unseen else None}}
    return out


def settled(log: list[dict], family: str) -> dict:
    """Did mega's sections settle for a group: its last pass through them kept nothing?"""
    passes = [e for e in log if e["pass"] is not None and family in e["groups"]]
    if not passes:
        return {"name": "Settled", "ok": None, "text": "No sections were searched."}
    last = max(e["pass"] for e in passes)
    moved = [e["name"] for e in passes if e["pass"] == last and e["groups"][family]["kept"]]
    if not moved:
        return {"name": "Settled", "ok": True, "text": f"Pass {last} changed nothing: each section settled where it was."}
    return {"name": "Settled", "ok": False,
            "text": f"Pass {last}, the last, still changed {', '.join(moved)}: another pass might move it further, so there may be no clear best."}


# --- a robustness check: one set of settings, tried harder ---

ROBUST_FILLS = 50  # fewer fills than this is a thin sample
SLOWER = (2, 3)  # the order times multiplied by these
STEADY_SHARE = 0.5  # a setting's step either side keeping this share of the net: a plateau, not a spike
TOP_SHARE = 0.5  # more of the net than this from one market: it rests on that market


def steps_beside(key: str, value) -> list[tuple[str, object]]:
    """A setting's values a step below and above `value` in SPACE (None, off, counts as below the smallest).
    A value between SPACE's: the nearest each side."""
    space = SPACE[key]
    if value in space:
        i = space.index(value)
        return [(side, space[j]) for side, j in (("below", i - 1), ("above", i + 1)) if 0 <= j < len(space)]
    if value is None:
        return [("above", next(v for v in space if v is not None))]
    numbers = [v for v in space if v is not None]
    lower = [v for v in numbers if v < value]
    higher = [v for v in numbers if v > value]
    found = []
    if lower:
        found.append(("below", lower[-1]))
    elif None in space:
        found.append(("below", None))
    if higher:
        found.append(("above", higher[0]))
    return found


def robustness(units: list[Unit], options: auto_trader.Options, values: dict, quantity: int, keys: list[str] | None = None,
               fill_model: str = "trades", delays: Delays | None = None, progress=None, runner=None,
               seen: set[str] | None = None) -> dict:
    """How far one set of settings (`values` over the current ones) can be trusted, on every unit (none held
    back: nothing's picked here): where its P/L comes from (market by market, and without the best one); with
    orders SLOWER and fills only a cent past the price; with each of `keys` a step either side (steps_beside);
    and on the units the search that suggested them never saw (`seen`: the units it had). Each a check that
    passes or not, in words. A step either side is put on every unit, over any league's own value."""
    delays = delays or Delays()
    runner = runner or local_runner(units, options, quantity, fill_model, delays)
    keys = [k for k in (keys or list(SPACE)) if k in SPACE]
    first = unit_options(options, units[0], values)
    variants: list[tuple[str, dict, dict | None]] = []
    if values:
        variants.append(("yours", {}, None))
    variants.append(("checked", dict(values), None))
    for slow in SLOWER:
        variants.append((f"slow_{slow}", dict(values), {"slow": slow}))
    if fill_model != "through":
        variants.append(("through", dict(values), {"fill_model": "through"}))
    beside: dict[str, list[tuple[str, object]]] = {}
    for key in keys:
        beside[key] = steps_beside(key, getattr(first, key))
        for side, value in beside[key]:
            variants.append((f"{key}:{side}", dict(values) | {key: value}, None))
    steps = [(u.key, v, False, how) for _, v, how in variants for u in units]
    total_steps = len(steps)
    if progress is not None:
        progress(0, total_steps)
    per: dict[str, dict[str, Result]] = defaultdict(dict)
    order = [(name, u.key) for name, _, _ in variants for u in units]
    for done, ((name, key), result) in enumerate(zip(order, runner(steps)), start=1):
        per[name][key] = result
        if progress is not None:
            progress(done, total_steps)

    def whole(name: str, among: list[Unit] | None = None) -> Result:
        found = Result()
        for u in among if among is not None else units:
            found.add(per[name][u.key])
        return found

    def brief(result: Result) -> dict:
        return result.summary() | {"score": score(result)}

    checked = whole("checked")
    net = checked.net
    stress = [{"name": name, "summary": brief(whole(name))} for name, _, _ in variants
              if name in ("yours", "checked", "through") or name.startswith("slow_")]
    markets = sorted(({"key": u.key, "label": u.label, "sub": u.sub, "start": u.start, "seen": seen is None or u.key in seen,
                       "net": round(per["checked"][u.key].net, 4), "fills": per["checked"][u.key].fills,
                       "unhedged": round(per["checked"][u.key].unhedged, 2),
                       "yours": round(per["yours"][u.key].net, 4) if values else None} for u in units),
                     key=lambda m: -m["net"])
    top = markets[0]["net"] if markets else 0.0
    steps_out = []
    for key in keys:
        found = {}
        for side, value in beside[key]:
            r = whole(f"{key}:{side}")
            found[side] = {"value": value, "net": round(r.net, 4), "fills": r.fills, "score": score(r)}
        nets = [s["net"] for s in found.values()]
        if net <= 1e-9 or not nets:
            verdict = None
        elif any(n < -1e-9 for n in nets):
            verdict = "fragile"
        elif all(n >= STEADY_SHARE * net for n in nets):
            verdict = "steady"
        else:
            verdict = "sensitive"
        steps_out.append({"key": key, "value": getattr(first, key), "below": found.get("below"), "above": found.get("above"),
                          "verdict": verdict})
    unseen = [u for u in units if seen is not None and u.key not in seen]
    checks = robust_checks(checked, markets, top, {s["name"]: s["summary"] for s in stress}, steps_out,
                           brief(whole("checked", unseen)) if unseen else None, len(unseen), seen is not None)
    return {"units": len(units), "values": values, "fill_model": fill_model, "delays": vars(delays), "keys": keys,
            "summary": brief(checked), "stress": stress, "markets": markets, "steps": steps_out, "checks": checks,
            "unseen": {"units": len(unseen), "summary": brief(whole("checked", unseen)) if unseen else None,
                       "yours": brief(whole("yours", unseen)) if unseen and values else None}}


def robust_checks(checked: Result, markets: list[dict], top: float, stress: dict, steps: list[dict],
                  unseen: dict | None, unseen_count: int, had_source: bool) -> list[dict]:
    """The check's verdicts: {name, ok (True, False, or None: nothing to judge), text}."""
    money = lambda x: ("-$" if x < 0 else "$") + f"{abs(x):.2f}"  # noqa: E731
    net = checked.net
    out = []
    if net <= 1e-9:
        out.append({"name": "Profit", "ok": False, "text": f"It doesn't make money on these recordings ({money(net)}): nothing below makes it safe."})
    out.append({"name": "Fills", "ok": checked.fills >= ROBUST_FILLS,
                "text": f"{checked.fills} fills" + ("." if checked.fills >= ROBUST_FILLS else f": under {ROBUST_FILLS}, a thin sample, where luck can decide the result.")})
    if net > 1e-9 and markets:
        rest = net - top
        share = top / net
        ok = rest > 1e-9 and share <= TOP_SHARE
        winners = sum(1 for m in markets if m["net"] > 1e-9)
        out.append({"name": "Spread across markets", "ok": ok,
                    "text": f"The best market ({markets[0]['label']}) made {money(top)}, {share:.0%} of the net; without it, {money(rest)}. "
                            f"{winners} of {len(markets)} markets made money."})
        for name, summary in stress.items():
            if name.startswith("slow_"):
                times = name.split("_")[1]
                out.append({"name": f"Orders {times}x slower", "ok": summary["net"] > 1e-9,
                            "text": f"{money(summary['net'])} with every order time {times} times as long ({summary['fills']} fills)."})
            elif name == "through":
                out.append({"name": "Harder fills", "ok": summary["net"] > 1e-9,
                            "text": f"{money(summary['net'])} filling only once the book trades a cent past the price ({summary['fills']} fills)."})
        fragile = [s["key"] for s in steps if s["verdict"] == "fragile"]
        sensitive = [s["key"] for s in steps if s["verdict"] == "sensitive"]
        if steps:
            out.append({"name": "Settings a step either side", "ok": not fragile,
                        "text": (f"Loses money a step away on {len(fragile)}: " + ", ".join(fragile) + "." if fragile
                                 else "Still makes money a step either side on every setting.")
                                + (f" Gives up more than half on {len(sensitive)}: " + ", ".join(sensitive) + "." if sensitive else "")})
    if had_source:
        if unseen:
            out.append({"name": "Recordings the search never saw", "ok": unseen["net"] > 1e-9,
                        "text": f"{money(unseen['net'])} on {unseen_count} recorded since the search ({unseen['fills']} fills)."})
        else:
            out.append({"name": "Recordings the search never saw", "ok": None, "text": "None yet: run this again once more are recorded."})
    return out
