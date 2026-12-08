"""Past prices of a contract on both platforms, for the trading screen's spread candlesticks
(local only, like paper trading).

Kalshi's candlesticks give each minute's yes bid and ask; its mid price is halfway between their
closes. Polymarket US's price history (GET /v1/price-history on its gateway, a day at a time at
one-minute fidelity) gives each minute's YES "longPrice" (from the best ask) and "shortPrice" (1 -
the best bid); its price here is halfway between the two (mirrored, 1 minus it, for the market's
other team). Each minute both are
known (Polymarket's last price carries forward over a quiet minute), the point is
[time ms, Kalshi mid, Polymarket price, Kalshi bid, Kalshi ask, Polymarket bid, Polymarket ask];
the page charts the prices and
makes candles of Kalshi minus Polymarket (and its mirror) from them, then adds live prices. Fetched
when the screen asks and kept in memory for a minute, never saved.
"""

import bisect
import time

import httpx
from prediction_markets import kalshi, polymarket_us

HOURS = 48  # how far back
CACHE_SECONDS = 60


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def kalshi_quotes(candles: list[dict]) -> dict[int, tuple[float, float]]:
    """Minute end (seconds) -> Kalshi's (bid, ask) at the minute's close, from candlesticks with both."""
    quotes = {}
    for candle in candles:
        bid = number((candle.get("yes_bid") or {}).get("close_dollars"))
        ask = number((candle.get("yes_ask") or {}).get("close_dollars"))
        if bid is not None and ask is not None and 0 < bid <= ask < 1:
            quotes[int(candle["end_period_ts"])] = (bid, ask)
    return quotes


def combine(kalshi_points: dict[int, tuple[float, float]], polymarket_points: list[dict]) -> list[list]:
    """[time ms, Kalshi mid, Polymarket price, Kalshi bid, Kalshi ask, Polymarket bid, Polymarket
    ask] for each Kalshi minute that Polymarket has a price at or before (its latest one then)."""
    history = sorted((int(p["t"]), float(p["p"]), p.get("b"), p.get("a"))
                     for p in polymarket_points if number(p.get("p")) is not None)
    times = [h[0] for h in history]
    points = []
    for minute in sorted(kalshi_points):
        i = bisect.bisect_right(times, minute) - 1
        if i >= 0:
            bid, ask = kalshi_points[minute]
            _, price, p_bid, p_ask = history[i]
            points.append([minute * 1000, round((bid + ask) / 2, 4), price, bid, ask, p_bid, p_ask])
    return points


def polymarket_us_points(history: list[dict], flip: bool) -> list[dict]:
    """Polymarket US's history as {"t": seconds, "p": price, "b": bid, "a": ask}: its YES ask is
    longPrice and its bid 1 - shortPrice, the price halfway between; for the other team, all
    mirrored (1 minus them, bid and ask swapped)."""
    points = []
    for entry in history:
        ask, short = number(entry.get("longPrice")), number(entry.get("shortPrice"))
        if ask is None or short is None or not 0 < ask < 1 or not 0 < short < 1:
            continue
        bid = round(1 - short, 4)
        if flip:
            bid, ask = round(1 - ask, 4), round(1 - bid, 4)
        points.append({"t": int(entry["timestamp"]), "p": round((bid + ask) / 2, 4), "b": bid, "a": ask})
    return points


async def fetch(client: httpx.AsyncClient, series: str, ticker: str, market: str, flip: bool = False,
                hours: float = HOURS) -> list[list]:
    """`market` is the Polymarket US market; `flip` if the contract is its other team (not YES)."""
    now = int(time.time())
    start = now - int(hours * 3600)
    k = await client.get(f"{kalshi.API}/series/{series}/markets/{ticker}/candlesticks",
                         params={"start_ts": start, "end_ts": now, "period_interval": 1})
    k.raise_for_status()
    history: list[dict] = []
    day_start = start - 3600
    while day_start < now:  # at most a day per request at one-minute fidelity
        day_end = min(day_start + 24 * 3600, now)
        p = await client.get(f"{polymarket_us.GATEWAY}/v1/price-history", params={
            "symbol": market, "fidelity": 1, "timestamp.startTimestamp": day_start, "timestamp.endTimestamp": day_end})
        p.raise_for_status()
        history += p.json().get("history") or []
        day_start = day_end
    return combine(kalshi_quotes(k.json().get("candlesticks") or []), polymarket_us_points(history, flip))


class HistoryCache:
    """Each contract's points, fetched at most once a minute."""

    def __init__(self, seconds: float = CACHE_SECONDS) -> None:
        self.seconds = seconds
        self.entries: dict[str, tuple[float, list[list]]] = {}

    async def get(self, key: str, load) -> list[list]:
        entry = self.entries.get(key)
        if entry and time.monotonic() - entry[0] < self.seconds:
            return entry[1]
        points = await load()
        self.entries[key] = (time.monotonic(), points)
        # Only the contracts on show are asked for; forget any others.
        for old in [k for k, (at, _) in self.entries.items() if time.monotonic() - at > 10 * self.seconds]:
            del self.entries[old]
        return points
