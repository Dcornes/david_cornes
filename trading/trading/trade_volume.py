"""Each market's contracts traded in the last 5 minutes on Kalshi and on Polymarket US, counted from
their trade feeds, so the auto trader can pick its markets by 5-minute volume (its settings'
rank_by, see auto_trader.Settings) as Kalshi Pro shows it.

- Kalshi: its public `trade` channel with no markets named sends every market's trades, so one
  subscription covers them all.
- Polymarket US: its trade subscription must name its markets (at most 100 a subscription), so
  it follows the markets the auto trader can pick (the instrument groups on), and connects again
  when they change.

Only market data: nothing here touches the account. Counted as the trades arrive, from when the
server started (no history before that).
"""

import asyncio
import json
import logging
import time
from collections import deque
from collections.abc import Callable

import websockets
from prediction_markets import kalshi_ws, tls
from prediction_markets import polymarket_us as pm_us

from trading import common, polymarket_us

log = logging.getLogger(__name__)

WINDOW_SECONDS = 5 * 60  # "5-minute volume"
POLYMARKET_BATCH = 1000  # markets named in one Polymarket US subscription (2026-12-12: 6,000 in one worked)
POLYMARKET_SUBSCRIPTIONS = 10  # subscriptions a Polymarket US connection takes (the 11th: "max subscriptions per connection reached")
MARKETS_CHECK_SECONDS = 30  # how often Polymarket's subscription is checked against the markets
RECONNECT_SECONDS = (1, 30)  # a dropped feed is retried after 1 s, doubling up to 30 s


class RecentVolume:
    """Contracts traded per market over the last `window` seconds."""

    def __init__(self, window: float = WINDOW_SECONDS, clock: Callable[[], float] = time.monotonic) -> None:
        self.window = window
        self.clock = clock
        self.trades: dict[str, deque[tuple[float, float]]] = {}  # market -> (when, contracts), oldest first
        self.totals: dict[str, float] = {}

    def add(self, market: str, contracts: float) -> None:
        if contracts > 0:
            self.trades.setdefault(market, deque()).append((self.clock(), contracts))
            self.totals[market] = self.totals.get(market, 0.0) + contracts

    def get(self, market: str | None) -> float:
        """The market's contracts traded in the window (0 if none, or no market)."""
        trades = self.trades.get(market) if market else None
        if not trades:
            return 0.0
        since = self.clock() - self.window
        while trades and trades[0][0] < since:
            self.totals[market] -= trades.popleft()[1]
        if not trades:
            del self.trades[market], self.totals[market]
            return 0.0
        return max(0.0, round(self.totals[market], 2))

    def prune(self) -> None:
        """Forget markets with nothing in the window (the ones never asked about pile up otherwise)."""
        for market in list(self.trades):
            self.get(market)


Print = Callable[[str, str, float, float, str | None], None]  # (platform, market, YES price, contracts, taker buy/sell of YES)


async def kalshi_trades(key: kalshi_ws.KalshiKey, on_trade: Callable[[str, float], None],
                        url: str = kalshi_ws.URL, on_print: Print | None = None) -> None:
    """Call on_trade(market ticker, contracts) for every trade on Kalshi. Returns or raises when the
    connection ends (the caller reconnects)."""
    async with websockets.connect(url, additional_headers=key.headers(), ssl=tls.context(), compression=None) as ws:
        await ws.send(json.dumps({"id": 1, "cmd": "subscribe", "params": {"channels": ["trade"]}}))
        async for raw in ws:
            message = json.loads(raw)
            kind, body = message.get("type"), message.get("msg") or {}
            if kind == "error":
                raise RuntimeError(f"Kalshi error {body.get('code')}: {body.get('msg')}")
            if kind == "trade" and body.get("market_ticker"):
                on_trade(body["market_ticker"], float(body.get("count_fp") or 0))
                if on_print is not None and body.get("yes_price_dollars") is not None:
                    side = body.get("taker_side")
                    on_print("Kalshi", body["market_ticker"], float(body["yes_price_dollars"]), float(body.get("count_fp") or 0),
                             "buy" if side == "yes" else "sell" if side == "no" else None)


async def polymarket_trades(key: pm_us.PolymarketUSKey, markets: list[str], on_trade: Callable[[str, float], None],
                            url: str = pm_us.MARKETS_WS, on_print: Print | None = None) -> None:
    """Call on_trade(market slug, contracts) for every trade in `markets` on Polymarket US. Returns
    or raises when the connection ends (the caller reconnects)."""
    async with websockets.connect(url, additional_headers=key.signed("GET", pm_us.MARKETS_PATH), ssl=tls.context(), compression=None) as ws:
        for start in range(0, len(markets), POLYMARKET_BATCH):
            await ws.send(json.dumps({"subscribe": {
                "requestId": f"trades-{start // POLYMARKET_BATCH}", "subscriptionType": "SUBSCRIPTION_TYPE_TRADE",
                "marketSlugs": markets[start:start + POLYMARKET_BATCH]}}))
        async for raw in ws:
            message = json.loads(raw)
            if "error" in message:
                raise RuntimeError(f"Polymarket US error: {message['error']}")
            trade = message.get("trade")
            if trade and trade.get("marketSlug") and trade.get("quantity") is not None:
                on_trade(trade["marketSlug"], pm_us.amount(trade["quantity"]))
                if on_print is not None and trade.get("price") is not None:
                    on_print("Polymarket", trade["marketSlug"], pm_us.amount(trade["price"]), pm_us.amount(trade["quantity"]),
                             taker_side(trade))


def taker_side(trade: dict) -> str | None:
    """A Polymarket US trade's taker: buying or selling YES (None if it doesn't say)."""
    side = (trade.get("taker") or {}).get("side") or ""  # the YES book's side (its maker's is the other)
    return "buy" if side == "ORDER_SIDE_BUY" else "sell" if side == "ORDER_SIDE_SELL" else None


async def reconnecting(platform: str, connect, sleep=asyncio.sleep) -> None:
    """Run a trade feed, connecting again with growing waits whenever it drops. Until cancelled."""
    wait = RECONNECT_SECONDS[0]
    while True:
        started = time.monotonic()
        try:
            await connect()
            message = "connection closed"
        except Exception as error:  # the way to keep counting is to connect again
            message = f"{error.__class__.__name__}: {error}"[:120]
        log.warning("%s trade feed ended (%s); connecting again in %ds", platform, message, wait)
        if time.monotonic() - started > 60:
            wait = RECONNECT_SECONDS[0]  # it had been running fine: start the waits over
        await sleep(wait)
        wait = min(wait * 2, RECONNECT_SECONDS[1])


async def follow_polymarket(key: pm_us.PolymarketUSKey, markets: Callable[[], list[str]],
                            on_trade: Callable[[str, float], None], check: float = MARKETS_CHECK_SECONDS,
                            on_print: Print | None = None) -> None:
    """Polymarket US's trades for markets(), subscribed again when they change. Until cancelled."""
    while True:
        wanted = sorted(set(markets()))
        if not wanted:
            await asyncio.sleep(check)
            continue
        per = POLYMARKET_BATCH * POLYMARKET_SUBSCRIPTIONS  # markets a connection can follow
        feeds = [asyncio.create_task(reconnecting("Polymarket", lambda part=wanted[i:i + per]: polymarket_trades(key, part, on_trade, on_print=on_print)))
                 for i in range(0, len(wanted), per)]
        try:
            while sorted(set(markets())) == wanted:
                await asyncio.sleep(check)
        finally:
            for feed in feeds:
                feed.cancel()
            await asyncio.gather(*feeds, return_exceptions=True)


async def keep_counting(kalshi: RecentVolume, polymarket: RecentVolume, polymarket_markets: Callable[[], list[str]],
                        prune_every: float = 60, on_print: Print | None = None) -> None:
    """Count both platforms' trades (each needs its API key: the websockets sign in), and hand each
    to on_print (the recorder's markets' trades are saved). Until cancelled."""
    jobs = []
    if key := common.kalshi_key():
        jobs.append(reconnecting("Kalshi", lambda: kalshi_trades(key, kalshi.add, on_print=on_print)))
    if pm_key := polymarket_us.key():
        jobs.append(follow_polymarket(pm_key, polymarket_markets, polymarket.add, on_print=on_print))
    if not jobs:
        return

    async def prune() -> None:
        while True:
            await asyncio.sleep(prune_every)
            kalshi.prune()
            polymarket.prune()
    await asyncio.gather(*jobs, prune())
