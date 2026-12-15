"""Bitcoin markets' fair value: what an "above $X at time T" contract is worth from Bitcoin's spot price
(trading/spot_history.py), the strike, the time left and how much Bitcoin is moving. Standalone for now:
nothing trades on it yet (2026-12-14); see compare_recorded for how it tracks the recorded books.

The contracts pay $1 if Bitcoin settles above the strike: an option paying all or nothing, worth the
chance of that. Over minutes Bitcoin's drift is nothing next to its moves, so with log returns normal
(volatility `sigma` per square-root second) the chance is N(d), d = (ln(spot/strike) - sigma^2 t / 2) / (sigma sqrt t).

Kalshi settles them on an index (CF Benchmarks) averaged over the last SETTLE_SECONDS before the close,
not the last trade: an average moves a third as much (in variance) over that time, so the variance left
is counted as sigma^2 (t - S) + sigma^2 S / 3 while more than S is left (S = SETTLE_SECONDS), and
sigma^2 t^3 / (3 S^2) within it (the part of the average still to come). Coinbase's price stands in for
the index: close, not the same (a cent or two of difference near the strike in the last minute).

Kalshi's tickers: KXBTCD-26DEC1420-T41799.99 (above $41,799.99 at 8 PM Eastern, Dec 14, 2026) and
KXBTC15M-26DEC141830-30 (up from the price at 6:15 to 6:30 PM: its strike is Bitcoin at the window's start).
"""

import math
import re
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

EASTERN = ZoneInfo("America/New_York")
SETTLE_SECONDS = 60.0
WINDOW_MINUTES = 15  # a KXBTC15M market's window
VOL_SECONDS = 600.0  # recent moves this far back set the volatility
VOL_STEP = 1.0  # sampled this often (seconds): the last price in each step
MIN_SIGMA = 1e-6  # per square-root second (~0.06% an hour): a floor, for a flat stretch of data
TICKER = re.compile(r"^(KXBTC15M|KXBTCD)-(\d{2})([A-Z]{3})(\d{2})(\d{2})(\d{2})?-(.+)$")
MONTHS = {m: i for i, m in enumerate(("JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"), 1)}


def normal_cdf(x: float) -> float:
    return 0.5 * math.erfc(-x / math.sqrt(2))


def variance_left(sigma: float, seconds: float, settle: float = SETTLE_SECONDS) -> float:
    """The variance of log price still to come before settlement, the settling average counted."""
    if seconds <= 0:
        return 0.0
    if settle <= 0:
        return sigma * sigma * seconds
    if seconds >= settle:
        return sigma * sigma * (seconds - settle + settle / 3)
    return sigma * sigma * seconds ** 3 / (3 * settle * settle)


def fair(spot: float, strike: float, seconds: float, sigma: float, settle: float = SETTLE_SECONDS) -> float:
    """The chance Bitcoin settles above `strike` (a contract's fair price, 0 to 1)."""
    if spot <= 0 or strike <= 0:
        raise ValueError("prices must be positive")
    v = variance_left(max(sigma, MIN_SIGMA), seconds, settle)
    if v <= 0:
        return 1.0 if spot > strike else 0.0
    return normal_cdf((math.log(spot / strike) - v / 2) / math.sqrt(v))


def volatility(prices: list[tuple[float, float]], step: float = VOL_STEP) -> float | None:
    """Volatility per square-root second from (epoch seconds, price), oldest first: the spread of the
    log changes between the last prices of each `step`, steps without a price carried over. None
    with too few."""
    if len(prices) < 2:
        return None
    start = prices[0][0]
    last: dict[int, float] = {}
    for t, p in prices:
        if p > 0:
            last[int((t - start) // step)] = p
    if len(last) < 2:
        return None
    steps = max(last) + 1
    series, price = [], None
    for i in range(steps):
        price = last.get(i, price)
        series.append(price)
    changes = [math.log(b / a) for a, b in zip(series, series[1:]) if a and b]
    if len(changes) < 10:
        return None
    mean = sum(changes) / len(changes)
    var = sum((c - mean) ** 2 for c in changes) / (len(changes) - 1)
    return math.sqrt(var / step)


def contract(ticker: str) -> tuple[datetime, float | None] | None:
    """A Bitcoin market's (close, strike) from its Kalshi ticker; the strike None for a 15-minute market
    (Bitcoin's price at its window's start). None if it isn't one."""
    m = TICKER.match(ticker)
    if not m:
        return None
    series, yy, mon, dd, hh, mm, rest = m.groups()
    if mon not in MONTHS:
        return None
    close = datetime(2000 + int(yy), MONTHS[mon], int(dd), int(hh), int(mm or 0), tzinfo=EASTERN)
    if series == "KXBTC15M":
        return close, None
    if not rest.startswith("T"):
        return None  # a range ("B...") market: not priced here
    try:
        return close, float(rest[1:])
    except ValueError:
        return None


def window_start(close: datetime) -> datetime:
    return close - timedelta(minutes=WINDOW_MINUTES)


def mid(book) -> float | None:
    """A recorded book's mid (book_history's kalshi/polymarket: {"bids": [[p, q]...], "asks": ...})."""
    if not book or not book.get("bids") or not book.get("asks"):
        return None
    return (float(book["bids"][0][0]) + float(book["asks"][0][0])) / 2


def compare_recorded(connection, hours: float = 2.0, every: float = 30.0, markets: int = 40) -> list[dict]:
    """Fair value next to Kalshi's and Polymarket's recorded mids, every `every` seconds, for the
    Bitcoin markets recorded in the last `hours` (spot_history needed). Read-only. Each row: ticker,
    at, seconds left, spot, strike, sigma, fair, kalshi, polymarket."""
    tickers = [r[0] for r in connection.execute(
        "SELECT kalshi_ticker FROM book_history_markets WHERE kalshi_ticker ~ '^KXBTC(15M|D)-' "
        "AND last_at > now() - make_interval(secs => %s) ORDER BY last_at DESC LIMIT %s", (hours * 3600, markets)).fetchall()]
    spots = connection.execute(
        "SELECT extract(epoch FROM at)::float8, price::float8 FROM spot_history WHERE symbol = 'BTC-USD' "
        "AND at > now() - make_interval(secs => %s) ORDER BY at", (hours * 3600 + VOL_SECONDS + WINDOW_MINUTES * 60,)).fetchall()
    if not spots:
        return []
    times = [s[0] for s in spots]
    import bisect

    def spot_at(t: float) -> float | None:
        i = bisect.bisect_right(times, t) - 1
        return spots[i][1] if i >= 0 and t - times[i] < 30 else None

    rows = []
    for ticker in tickers:
        found = contract(ticker)
        if not found:
            continue
        close, strike = found
        closes = close.timestamp()
        if strike is None:
            strike = spot_at(window_start(close).timestamp())
            if strike is None:
                continue
        books = connection.execute(
            "SELECT extract(epoch FROM at)::float8, kalshi, polymarket FROM book_history WHERE kalshi_ticker = %s "
            "AND at > now() - make_interval(secs => %s) ORDER BY at", (ticker, hours * 3600)).fetchall()
        next_at = 0.0
        for t, kalshi, polymarket in books:
            if t < next_at or t >= closes:
                continue
            next_at = t + every
            spot = spot_at(t)
            lo = bisect.bisect_left(times, t - VOL_SECONDS)
            sigma = volatility(spots[lo:bisect.bisect_right(times, t)])
            if spot is None or sigma is None:
                continue
            rows.append({"ticker": ticker, "at": t, "left": closes - t, "spot": spot, "strike": strike, "sigma": sigma,
                         "fair": fair(spot, strike, closes - t, sigma), "kalshi": mid(kalshi), "polymarket": mid(polymarket)})
    return rows


def summary(rows: list[dict]) -> dict:
    """How far fair value sat from each platform's mid: mean absolute gap (cents), and by time left."""
    out: dict = {"rows": len(rows)}
    for platform in ("kalshi", "polymarket"):
        pairs = [(r["fair"], r[platform], r["left"]) for r in rows if r[platform] is not None]
        if not pairs:
            continue
        gaps = [abs(f - m) * 100 for f, m, _ in pairs]
        out[platform] = {"n": len(pairs), "mean_gap_cents": round(sum(gaps) / len(gaps), 2),
                         "within_3c": round(sum(g <= 3 for g in gaps) / len(gaps), 3)}
        for name, low, high in (("over_10m", 600, 1e9), ("2_to_10m", 120, 600), ("under_2m", 0, 120)):
            part = [abs(f - m) * 100 for f, m, left in pairs if low <= left < high]
            if part:
                out[platform][name] = round(sum(part) / len(part), 2)
    return out
