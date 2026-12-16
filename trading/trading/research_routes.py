"""The trading screen's research routes: last trades and depth, spread history and deviations,
suggestions, the trade review and the extra markets.
"""

import asyncio
import collections
import logging
import time

import httpx
from fastapi import APIRouter, HTTPException
from prediction_markets import compare, extras, kalshi, polymarket_us as pm_us
from pydantic import BaseModel

from app import rate_limits

from trading import auto_trader, backtest, backtest_job, broadcaster as bc, order_store, paper_trading, spread_history
from trading.broadcaster import paper_trader
from trading.common import describe, MATCH_DEPTH

log = logging.getLogger(__name__)

router = APIRouter(prefix="/api/predictions", tags=["predictions"])

DEVIATION_SECONDS = 15 * 60  # a contract's spread deviation is worked out at most this often
MAX_DEVIATIONS = 60  # contracts whose deviation is worked out per request (most traded first)
MIN_POINTS = 20  # chart points a deviation needs to be suggested
TRADED_SUGGESTIONS = 12  # the most traded markets added to the suggested pool, beside the ones that moved most
PER_KIND = 3  # suggestions from one game's (or Bitcoin hour's) markets of one kind


history_cache = spread_history.HistoryCache()


LAST_SECONDS = 1  # each market's last trade is looked up at most this often (a local page: no need to save requests)


_last_trades: dict[str, tuple[float, dict | None]] = {}  # market -> (when looked up, its last trade)


_last_client: httpx.AsyncClient | None = None


async def last_trade(platform: str, market: str) -> dict | None:
    """A market's last trade, {price (its YES, dollars), quantity, at}, or None if it has none or
    it can't be read. Kalshi's from its public trades, Polymarket US's from its public book's stats."""
    global _last_client
    known = _last_trades.get(market)
    if known and time.monotonic() - known[0] < LAST_SECONDS:
        return known[1]
    if _last_client is None:
        _last_client = rate_limits.public_client(timeout=5, headers={"User-Agent": "davidcornes.com prediction markets"})
    found = None
    try:
        if platform == "Kalshi":
            response = await _last_client.get(f"{kalshi.API}/markets/trades", params={"ticker": market, "limit": 1})
            response.raise_for_status()
            trade = next(iter(response.json().get("trades") or []), None)
            if trade:
                found = {"price": float(trade["yes_price_dollars"]), "quantity": float(trade.get("count_fp") or 0),
                         "at": trade.get("created_time")}
        else:
            response = await _last_client.get(f"{pm_us.GATEWAY}/v1/markets/{market}/book")
            response.raise_for_status()
            stats = (response.json().get("marketData") or {}).get("stats") or {}
            if stats.get("lastTradePx"):
                found = {"price": pm_us.amount(stats["lastTradePx"]), "quantity": float(stats.get("lastTradeQty") or 0),
                         "at": stats.get("lastTradeSetTime")}
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as error:
        log.warning("Couldn't read %s's last trade on %s (%s)", market, platform, describe(error))
        return known[1] if known else None
    _last_trades[market] = (time.monotonic(), found)
    return found


def last_spread(kalshi_last: dict | None, polymarket_last: dict | None, polymarket_is_yes: bool) -> dict:
    """Each platform's last trade of the contract on show (Polymarket's turned around when its
    market is the other side), and the Kalshi − Polymarket spread between them (None without both)."""
    poly = polymarket_last and (polymarket_last if polymarket_is_yes
                                else {**polymarket_last, "price": round(1 - polymarket_last["price"], 4)})
    spread = round(kalshi_last["price"] - poly["price"], 4) if kalshi_last and poly else None
    return {"Kalshi": kalshi_last, "Polymarket": poly, "spread": spread}


@router.get("/trading/depth")
async def trading_depth(symbol: str, levels: int = 20) -> dict:
    """The trading screen's order books for a contract: each platform's best bids and asks and both
    spread books' (see paper_trading.spread_ladders), `levels` deep, and the last trade on each
    platform with the spread between them (`last`). Local only."""
    paper_trader()
    levels = max(1, min(levels, 50))
    depth = bc.broadcaster.depth(symbol, MATCH_DEPTH)
    if not depth:
        raise HTTPException(404, "No prices for that contract yet")
    platforms = {name: {side: levels_[:levels] for side, levels_ in sides.items()} for name, sides in depth.items()}
    markets = bc.broadcaster.instruments().get(symbol, {})
    kalshi_last, poly_last = await asyncio.gather(
        last_trade("Kalshi", markets["Kalshi"]) if markets.get("Kalshi") else asyncio.sleep(0),
        last_trade("Polymarket", markets["Polymarket"]) if markets.get("Polymarket") else asyncio.sleep(0))
    return {"symbol": symbol, "platforms": platforms, "books": paper_trading.spread_ladders(depth, levels),
            "full_depth": sorted(bc.broadcaster.books.get(symbol, {})),
            "last": last_spread(kalshi_last, poly_last, markets.get("polymarket_is_yes", True))}


def history_source(symbol: str) -> tuple[str, str, str, bool] | None:
    """Where a contract's price history comes from: (Kalshi series, Kalshi ticker, Polymarket US
    market, whether Polymarket's prices are turned around), or None if it isn't known."""
    matchup = bc.broadcaster.matchup(symbol) or bc.broadcaster.expired_matchup(symbol)
    if matchup is not None:
        k, p, team = matchup.kalshi, matchup.polymarket, matchup.kalshi.away
        return k.series, k.tickers[team], p.market, p.long != team
    pair = bc.broadcaster.extras.get(symbol) or bc.broadcaster.known_pairs.get(symbol)
    if pair is not None:
        return pair.kalshi_series, pair.kalshi_ticker, pair.polymarket_market, not pair.polymarket_is_yes
    return None


async def history_points(symbol: str) -> list[list]:
    """A contract's past two days of prices (see trading/spread_history.py), cached; raises LookupError
    if it isn't known."""
    source = history_source(symbol)
    if source is None:
        raise LookupError("That contract isn't on show")
    series, ticker, market, flip = source

    async def load() -> list[list]:
        async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
            return await spread_history.fetch(client, series, ticker, market, flip=flip)

    return await history_cache.get(symbol, load)


def deviation(points: list[list]) -> dict | None:
    """How much a contract's Kalshi − Polymarket spread has moved over its price history: the
    number of points, the mean and standard deviation (cents), the range, and the latest spread.
    None without any point that has both prices."""
    spreads = [(p[1] - p[2]) * 100 for p in points if len(p) > 2 and p[1] is not None and p[2] is not None]
    if not spreads:
        return None
    mean = sum(spreads) / len(spreads)
    std = (sum((s - mean) ** 2 for s in spreads) / len(spreads)) ** 0.5
    return {"points": len(spreads), "mean": round(mean, 3), "std": round(std, 3),
            "low": round(min(spreads), 3), "high": round(max(spreads), 3), "last": round(spreads[-1], 3)}


_deviations: dict[str, tuple[float, dict | None]] = {}  # symbol -> (when worked out, its deviation)


async def deviations(symbols: list[str], concurrency: int = 4) -> dict[str, dict | None]:
    """Each contract's spread deviation (see deviation), reused for DEVIATION_SECONDS. A contract
    whose history can't be read gets None."""
    gate = asyncio.Semaphore(concurrency)

    async def one(symbol: str) -> tuple[str, dict | None]:
        known = _deviations.get(symbol)
        if known and time.monotonic() - known[0] < DEVIATION_SECONDS:
            return symbol, known[1]
        async with gate:
            try:
                found = deviation(await history_points(symbol))
            except (LookupError, httpx.HTTPError, KeyError, ValueError, TypeError) as error:
                log.warning("Couldn't work out %s's spread deviation (%s)", symbol, describe(error))
                return symbol, None
        _deviations[symbol] = (time.monotonic(), found)
        return symbol, found

    return dict(await asyncio.gather(*(one(s) for s in symbols)))


class DeviationRequest(BaseModel):
    symbols: list[str]


@router.post("/trading/deviation")
async def trading_deviation(request: DeviationRequest) -> dict:
    """The spread deviation of each contract asked for (the first MAX_DEVIATIONS; the rest None).
    Local only."""
    paper_trader()
    asked = list(dict.fromkeys(request.symbols))
    found = await deviations(asked[:MAX_DEVIATIONS])
    return {symbol: found.get(symbol) for symbol in asked}


async def spray_candidates() -> list[dict]:
    """The contracts a spray pool is picked from: the games on show and the extra markets listed
    so far but player props and Bitcoin (listing the most traded games' first if they aren't), the
    MAX_DEVIATIONS most traded."""
    async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        groups = [m.kalshi.event_ticker for m in sorted(bc.broadcaster.matchups, key=lambda m: m.kalshi.volume, reverse=True)[:4]]
        for group in groups:
            try:
                await bc.broadcaster.list_pairs(client, group)
            except (httpx.HTTPError, LookupError, KeyError, ValueError) as error:
                log.warning("Couldn't list %s's markets for a spray pool (%s)", group, describe(error))
    candidates = [g | {"group": g["id"], "kind": "Winner"} for g in bc.broadcaster.games()]
    candidates += [p.info() for p in bc.broadcaster.known_pairs.values()  # no Bitcoin: not a K − P pair
                   if not p.expired and p.kind != "Player props" and p.group != extras.BTC_GROUP]
    return sorted(candidates, key=lambda c: c.get("volume") or 0, reverse=True)[:MAX_DEVIATIONS]


def reach(points: list[list], cents: float, minutes: float) -> dict | None:
    """How often, over a contract's price history, the Kalshi − Polymarket book moved `cents` away
    from its mid within `minutes`: from each minute with both prices, whether its bid (Kalshi bid −
    Polymarket ask) rose to the mid + cents (an offer there would have filled) and whether its ask
    (Kalshi ask − Polymarket bid) fell to the mid − cents (a bid there would have). Returns the
    starts counted and each side's share, or None with too few. Points' times are ms."""
    rows = [(p[0], (p[1] - p[2]) * 100, (p[3] - p[6]) * 100, (p[4] - p[5]) * 100) for p in points
            if len(p) > 6 and None not in (p[1], p[2], p[3], p[4], p[5], p[6])]
    window = minutes * 60_000
    highs: collections.deque = collections.deque()  # indexes of later points, their bids falling
    lows: collections.deque = collections.deque()  # their asks rising
    starts = up = down = 0
    j = 0
    for i, (at, mid, _, _) in enumerate(rows):
        while j < len(rows) and rows[j][0] <= at + window:
            while highs and rows[highs[-1]][2] <= rows[j][2]:
                highs.pop()
            highs.append(j)
            while lows and rows[lows[-1]][3] >= rows[j][3]:
                lows.pop()
            lows.append(j)
            j += 1
        while highs and highs[0] <= i:  # only what comes after the start
            highs.popleft()
        while lows and lows[0] <= i:
            lows.popleft()
        if rows[-1][0] < at + window:  # the history ends before this window does
            break
        starts += 1
        if highs and rows[highs[0]][2] >= mid + cents - 1e-9:
            up += 1
        if lows and rows[lows[0]][3] <= mid - cents + 1e-9:
            down += 1
    if starts < MIN_POINTS:
        return None
    return {"starts": starts, "offers": round(up / starts, 4), "bids": round(down / starts, 4)}


_reaches: dict[tuple, tuple[float, dict | None]] = {}  # (symbol, cents, minutes) -> (when, its reach)


@router.get("/trading/reach")
async def trading_reach(cents: float = 10, minutes: float = 60, limit: int = 20) -> list[dict]:
    """A spray pool for orders `cents` either side of each market's mid: of the spray candidates
    (see spray_candidates), those whose book most often moved that far within `minutes` over the past
    two days (see reach), both sides added together. Each is reused for DEVIATION_SECONDS. Local only."""
    paper_trader()
    if not (0 < cents <= 100) or not (1 <= minutes <= 24 * 60):
        raise HTTPException(422, "cents must be above 0 (at most 100) and minutes from 1 to 1440")
    candidates = await spray_candidates()
    gate = asyncio.Semaphore(4)

    async def one(symbol: str) -> dict | None:
        key = (symbol, cents, minutes)
        known = _reaches.get(key)
        if known and time.monotonic() - known[0] < DEVIATION_SECONDS:
            return known[1]
        async with gate:
            try:
                points = await history_points(symbol)
            except (LookupError, httpx.HTTPError, KeyError, ValueError, TypeError) as error:
                log.warning("Couldn't read %s's history for a spray pool (%s)", symbol, describe(error))
                return None
        found = await asyncio.to_thread(reach, points, cents, minutes)
        _reaches[key] = (time.monotonic(), found)
        return found

    found = await asyncio.gather(*(one(c["symbol"]) for c in candidates))
    ranked = [c | {"reach": r} for c, r in zip(candidates, found) if r and r["offers"] + r["bids"] > 0]
    ranked.sort(key=lambda c: c["reach"]["offers"] + c["reach"]["bids"], reverse=True)
    return ranked[:max(1, min(limit, 50))]


@router.get("/trading/suggestions")
async def trading_suggestions(limit: int = 12) -> list[dict]:
    """A pool of contracts to spray orders to (see find_suggestions): kept ready by
    keep_suggestions, so this answers at once; worked out now only if it hasn't been yet. Local only."""
    paper_trader()
    if _suggestions["at"] is None:
        await refresh_suggestions()
    moved = [s for s in _suggestions["picked"] if s.get("why") != "traded"][:max(1, min(limit, 50))]
    return moved + [s for s in _suggestions["picked"] if s.get("why") == "traded"]


_suggestions: dict = {"at": None, "picked": []}


_suggesting = asyncio.Lock()


SUGGESTIONS_SECONDS = 300  # how often keep_suggestions works the pool out again


async def refresh_suggestions() -> None:
    async with _suggesting:
        _suggestions["picked"] = await find_suggestions(50)
        _suggestions["at"] = time.monotonic()


async def keep_suggestions(every: float = SUGGESTIONS_SECONDS) -> None:
    """Work the suggested spray pool out again every `every` seconds, so it's ready (first once the
    games are found, or after a minute). Until cancelled."""
    for _ in range(30):
        if bc.broadcaster.matchups:
            break
        await asyncio.sleep(2)
    while True:
        try:
            await refresh_suggestions()
        except Exception:
            log.exception("Couldn't work out the suggested spray pool; trying again later")
        await asyncio.sleep(every)


async def find_suggestions(limit: int = 12, traded: int = TRADED_SUGGESTIONS) -> list[dict]:
    """A pool of contracts to spray orders to: of the games on show and the extra markets listed so
    far but Bitcoin's (with the most traded games' spreads and totals listed first if they aren't),
    the ones whose Kalshi − Polymarket spread has moved the most over the past two days (the highest
    standard deviation), with enough history to tell (why: "moved"); then the `traded` most traded
    of the rest (why: "traded"; deviation None if there isn't enough history)."""
    candidates = await spray_candidates()
    found = await deviations([c["symbol"] for c in candidates])
    ranked = [c | {"deviation": found[c["symbol"]], "why": "moved"} for c in candidates
              if found.get(c["symbol"]) and found[c["symbol"]]["points"] >= MIN_POINTS]
    ranked.sort(key=lambda c: c["deviation"]["std"], reverse=True)
    picked, per_kind = [], {}
    for candidate in ranked:  # at most PER_KIND of a game's (or a Bitcoin hour's) markets of one kind
        kind = (candidate["group"], candidate["kind"])
        if per_kind.get(kind, 0) < PER_KIND:
            per_kind[kind] = per_kind.get(kind, 0) + 1
            picked.append(candidate)
    picked = picked[:max(1, min(limit, 50))]
    taken = {c["symbol"] for c in picked}
    by_volume = sorted((c for c in candidates if c["symbol"] not in taken and (c.get("volume") or 0) > 0),
                       key=lambda c: c.get("volume") or 0, reverse=True)
    for candidate in by_volume[:max(0, traded)]:
        known = found.get(candidate["symbol"])
        picked.append(candidate | {"deviation": known if known and known["points"] >= MIN_POINTS else None, "why": "traded"})
    return picked


@router.get("/trading/review")
async def trading_review() -> dict:
    """Every order and fill since the paper accounts' last reset (and every live one) from the
    database, for the trading screen's review charts; the screen itself only keeps the latest. Local only."""
    paper_trader()
    try:
        found = await asyncio.to_thread(order_store.review)
    except Exception as error:
        log.exception("Couldn't read the orders and fills for the review")
        raise HTTPException(502, f"Couldn't read the orders and fills ({describe(error)})") from error
    if found is None:
        raise HTTPException(503, "The review needs a database (DATABASE_URL)")
    return found


@router.get("/trading/strategies")
async def trading_strategies(id: int | None = None) -> dict:
    """The settings orders were placed under (trading_strategies: both tabs' settings, a row each
    time they changed), newest first, or only `id`'s; and which is in force now. Local only."""
    paper_trader()
    try:
        found = await asyncio.to_thread(order_store.strategies, id)
    except Exception as error:
        log.exception("Couldn't read the strategies")
        raise HTTPException(502, f"Couldn't read the strategies ({describe(error)})") from error
    if found is None:
        raise HTTPException(503, "Strategies need a database (DATABASE_URL)")
    if id is not None and not found:
        raise HTTPException(404, f"No strategy {id}")
    return {"strategies": found, "current": order_store.strategy_id}


@router.get("/trading/history")
async def trading_history(symbol: str) -> dict:
    """The past two days of a contract's prices on both platforms, a point a minute: [time ms, Kalshi's
    mid price, Polymarket's price, Kalshi's bid, Kalshi's ask] (see trading/spread_history.py). Local only; never saved."""
    paper_trader()
    try:
        points = await history_points(symbol)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise HTTPException(502, f"Couldn't fetch the price history ({describe(error)})") from error
    return {"symbol": symbol, "points": points}


@router.get("/trading/extras")
async def trading_extras(group: str) -> list[dict]:
    """A game's spreads, totals and player props listed on both platforms (group: the game's Kalshi
    event ticker), or Bitcoin's hourly markets (group BTC), most traded first. Local only."""
    paper_trader()
    async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        try:
            pairs = await bc.broadcaster.list_pairs(client, group)
        except LookupError as error:
            raise HTTPException(404, str(error)) from error
        except (httpx.HTTPError, KeyError, ValueError) as error:
            raise HTTPException(502, f"Couldn't list the markets ({describe(error)})") from error
    return [pair.info() for pair in sorted(pairs, key=lambda p: p.volume, reverse=True)]


class WatchRequest(BaseModel):
    symbol: str


@router.post("/trading/watch")
def watch_extra(request: WatchRequest) -> dict:
    """Stream an extra market (from /trading/extras), so it can be shown and traded. Local only."""
    paper_trader()
    if any(compare.symbol(m) == request.symbol for m in bc.broadcaster.matchups):
        return {"symbol": request.symbol}
    pair = bc.broadcaster.known_pairs.get(request.symbol)
    if pair is None:
        raise HTTPException(404, "List that market's game first")
    if not pair.expired:  # an expired one is only shown (its price history), not streamed
        bc.broadcaster.watch(pair)
    return pair.info()


@router.post("/trading/flip")
def flip_game(request: WatchRequest) -> dict:
    """Turn a game around: from its first-listed team's "wins" contract to the other team's (which
    is streamed from then on), or back. Returns the contract to show. Local only."""
    paper_trader()
    matchup = bc.broadcaster.matchup(request.symbol)
    if matchup is not None:
        pair = bc.broadcaster.flipped(matchup)
        bc.broadcaster.known_pairs[pair.symbol] = pair
        bc.broadcaster.watch(pair)
        return pair.info()
    pair = bc.broadcaster.extras.get(request.symbol) or bc.broadcaster.known_pairs.get(request.symbol)
    if pair is not None and pair.kind == "Winner":
        back = next((m for m in bc.broadcaster.matchups if m.kalshi.event_ticker == pair.group), None)
        if back is not None:
            return compare.game_info(back, bc.broadcaster.kalshi_rates) | {"volume": back.kalshi.volume}
    raise HTTPException(422, "Only a game on show can be flipped")


BTC_ALONE = ("btc_15m", "btc_hourly")  # Bitcoin's groups a search can take on alone (the ones recorded)


class BacktestRequest(BaseModel):
    recordings: list[int] | None = None  # None: every recording
    families: list[str] | None = None  # football, basketball, ..., btc; None: all
    keys: list[str] | None = None  # the settings searched (backtest.SPACE); None: all
    count: int = 60  # settings tried per group (and league), besides the current ones
    fill_model: str = "trades"
    delays: dict[str, float] | None = None  # {place, cancel, hedge} seconds; None: measured, else defaults
    workers: int | None = None  # processes to run it on (backtest_job.workers); None: the most
    skip_in_progress: bool = True  # leave out games still being recorded, and Bitcoin markets not closed yet
    note: str = ""  # a description, shown in the list of searches
    # a robustness check instead of a search: {family, sub (or None), values (over the current settings), source (the search's id)}
    check: dict | None = None
    # a mega search instead: {sections: [{name, keys}], passes}: section by section, each from the last's (backtest.mega)
    mega: dict | None = None
    range: str = "normal"  # the values tried: normal, wide (the far ends too) or fine (close to the current settings) (backtest.RANGES)


@router.get("/trading/backtest")
async def backtests() -> dict:
    """The Backtest tab: the recordings to search on, the settings it can search and their values, the
    order times it would use, and the searches run."""
    paper_trader()
    try:
        found = await asyncio.to_thread(backtest.recordings)
    except Exception as error:
        raise HTTPException(503, f"Couldn't read the recordings ({describe(error)})") from error
    if await asyncio.to_thread(backtest_job.queued):
        keep_pumping()  # after a restart, the queue's waiting with nothing to start it
    return {"recordings": found, "space": backtest.SPACE, "space_wide": backtest.SPACE_WIDE, "fill_models": backtest.FILL_MODELS,
            "delays": vars(backtest.Delays()), "measured_delays": backtest.Delays.medians(), "min_league_units": backtest.MIN_LEAGUE_UNITS,
            "max_workers": backtest_job.workers(), "total_workers": await asyncio.to_thread(backtest_job.total_workers),
            "families": [f for g in auto_trader.INSTRUMENT_GROUPS if g not in auto_trader.BTC_GROUP_IDS[1:]
                         for f in ([auto_trader.BTC_FAMILY, *BTC_ALONE] if g in auto_trader.BTC_GROUP_IDS else [g])],
            "jobs": await asyncio.to_thread(backtest_job.jobs)}


@router.post("/trading/backtest")
async def start_backtest(request: BacktestRequest) -> dict:
    """Start a search (a process of its own, at low priority) with the settings as they are now; or, with
    check, a robustness check of one set of settings (backtest.robustness)."""
    if request.range not in backtest.RANGES:
        raise HTTPException(422, f"the range must be one of {', '.join(backtest.RANGES)}")
    if request.fill_model not in backtest.FILL_MODELS:
        raise HTTPException(422, f"the fill model must be one of {', '.join(backtest.FILL_MODELS)}")
    delays = request.delays or vars(backtest.Delays())
    if any(not 0 <= float(delays.get(k, 0)) <= 10 for k in ("place", "cancel", "hedge")):
        raise HTTPException(422, "each order time must be 0 to 10 seconds")
    if request.workers is not None and not 1 <= request.workers <= backtest_job.workers():
        raise HTTPException(422, f"the workers must be 1 to {backtest_job.workers()}")
    if request.families and auto_trader.BTC_FAMILY in request.families and any(f in BTC_ALONE for f in request.families):
        raise HTTPException(422, "search all of BTC, or its 15 minute or hourly markets alone, not both")
    if request.check is not None:
        check = request.check
        values = check.get("values") or {}
        if not isinstance(check.get("family"), str) or not isinstance(values, dict):
            raise HTTPException(422, "a check needs its group and the settings to check")
        if any(k not in backtest.SPACE or not (v is None or isinstance(v, (int, float))) for k, v in values.items()):
            raise HTTPException(422, "a check's settings must be ones the search tries, each a number or off")
        request.check = {"family": check["family"], "sub": check.get("sub") or None, "values": values,
                         "source": str(check.get("source") or "") or None}
        request.families = [check["family"]]
    if request.mega is not None:
        if request.check is not None:
            raise HTTPException(422, "a mega search can't also be a check")
        sections = request.mega.get("sections")
        if not isinstance(sections, list) or not sections:
            raise HTTPException(422, "a mega search needs its sections")
        kept = []
        for sec in sections:
            keys = [k for k in (sec.get("keys") or []) if k in backtest.SPACE] if isinstance(sec, dict) else []
            if keys:
                kept.append({"name": str(sec.get("name") or "Settings")[:60], "keys": keys})
        if not kept:
            raise HTTPException(422, "a mega search's sections need settings the search tries")
        passes = int(request.mega.get("passes") or backtest.MEGA_PASSES)
        if not 1 <= passes <= 5:
            raise HTTPException(422, "a mega search's passes must be 1 to 5")
        request.mega = {"sections": kept, "passes": passes}
        request.keys = sorted({k for sec in kept for k in sec["keys"]})
    params = request.model_dump(exclude={"note"}) | {"delays": {k: float(delays[k]) for k in ("place", "cancel", "hedge") if k in delays},
                                     "count": max(1, min(request.count, 500))}
    trader = bc.broadcaster
    body = await asyncio.to_thread(backtest_job.start, params, trader.options, trader.auto.settings.quantity, request.note)
    keep_pumping()
    return body


_pumping: asyncio.Task | None = None


def keep_pumping() -> None:
    """While searches are queued: start them as workers free up (every few seconds, as a search ends)."""
    global _pumping
    if _pumping is not None and not _pumping.done():
        return

    async def run() -> None:
        while await asyncio.to_thread(backtest_job.queued):
            await asyncio.to_thread(backtest_job.pump)
            await asyncio.sleep(3.0)
    _pumping = asyncio.get_running_loop().create_task(run())


@router.get("/trading/backtest/{job_id}")
async def backtest_result(job_id: str) -> dict:
    try:
        return await asyncio.to_thread(backtest_job.read, job_id)
    except (KeyError, ValueError) as error:
        raise HTTPException(404, "No search with that id") from error


class Note(BaseModel):
    note: str


@router.post("/trading/backtest/{job_id}/note")
async def backtest_note(job_id: str, request: Note) -> dict:
    """Describe a search (empty: none), shown in the list of searches."""
    try:
        return {"note": await asyncio.to_thread(backtest_job.set_note, job_id, request.note)}
    except (KeyError, ValueError):
        raise HTTPException(404, "No such search") from None


class TotalWorkers(BaseModel):
    total: int


@router.post("/trading/backtest/workers")
async def backtest_total_workers(request: TotalWorkers) -> dict:
    """Set the most workers all searches use at once; a search waits its turn past it."""
    if not 1 <= request.total <= backtest_job.workers():
        raise HTTPException(422, f"Total workers is 1 to {backtest_job.workers()}")
    total = await asyncio.to_thread(backtest_job.set_total_workers, request.total)
    keep_pumping()
    return {"total_workers": total}


@router.post("/trading/backtest/{job_id}/remove")
async def remove_backtest(job_id: str) -> dict:
    """Delete a finished search and its results."""
    try:
        await asyncio.to_thread(backtest_job.remove, job_id)
    except KeyError as error:
        raise HTTPException(404, "No search with that id") from error
    except ValueError as error:
        raise HTTPException(409, str(error)) from error
    return {"removed": job_id}


@router.delete("/trading/backtest/{job_id}")
async def stop_backtest(job_id: str) -> dict:
    try:
        # in a thread: stopping waits for the search's process to end, which held up the server (380 ms)
        await asyncio.to_thread(backtest_job.stop, job_id)
    except ValueError as error:
        raise HTTPException(404, "No search with that id") from error
    return {"stopped": job_id}
