"""One game's prices on Kalshi and Polymarket, compared like the website's live markets page.

There, each crypto pair has every exchange's best bid and ask, the best bid and best ask across
all of them, the spread between those, and is "crossed" when one exchange's bid is above
another's ask (buy on one, sell on the other: a possible arbitrage). Both pages work these out
with market_compare. Here each team's "wins" contract is the pair and Kalshi and Polymarket are
the exchanges. Prices are dollars per contract (0 to 1), which is also the market's chance of
that team winning.
"""

import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone

import httpx
import market_compare
from market_compare import Side

from . import kalshi, polymarket

DECIDED_PRICE = 0.95  # a game whose favourite trades this high is all but over; pick another
MAX_LOOKUPS = 8  # Polymarket lookups per search, most traded Kalshi games first


@dataclass(frozen=True)
class Matchup:
    """The same game on both platforms."""

    kalshi: kalshi.KalshiGame
    polymarket: polymarket.PolymarketGame


def text(value: float | None, places: int) -> str | None:
    """A number as a string, like the markets page sends them (so JavaScript doesn't round)."""
    return None if value is None else str(round(value, places))


def best_quotes(symbol: str, quotes: dict[str, dict], timestamp: str) -> dict:
    """A team's snapshot, shaped like a pair on the live markets page: each platform's quote,
    the best bid (highest) and best ask (lowest) across them, the spread, and crossed, worked out
    by market_compare exactly as the markets page does."""
    bid = market_compare.best_bid(Side(q["bid"], q["bid_quantity"], name) for name, q in quotes.items())
    ask = market_compare.best_ask(Side(q["ask"], q["ask_quantity"], name) for name, q in quotes.items())

    def best(side: Side | None) -> dict | None:
        return side and {"price": text(side.price, 4), "quantity": text(side.quantity, 2), "exchange": side.venue}

    return {
        "symbol": symbol,
        "exchanges": [
            {"exchange": name, "bid": text(q["bid"], 4), "bid_quantity": text(q["bid_quantity"], 2),
             "ask": text(q["ask"], 4), "ask_quantity": text(q["ask_quantity"], 2), "timestamp": timestamp}
            for name, q in sorted(quotes.items())
        ],
        "best_bid": best(bid),
        "best_ask": best(ask),
        "spread": text(market_compare.spread(bid, ask), 4),
        "crossed": market_compare.crossed(bid, ask),
    }


def game_info(matchup: Matchup) -> dict:
    k, p = matchup.kalshi, matchup.polymarket
    return {
        "title": p.title,
        "start": p.start,
        "teams": [{"code": c, "name": p.names[c]} for c in (k.away, k.home)],
        "links": {"Kalshi": k.url, "Polymarket": p.url},
    }


async def find_matchup(client: httpx.AsyncClient, series: str = kalshi.NFL_GAMES, sport: str = "nfl",
                       skip: frozenset[str] = frozenset()) -> Matchup | None:
    """The most traded open game on Kalshi that isn't all but decided, isn't in `skip` (event
    tickers of games already watched to the end) and that Polymarket also lists."""
    games = [g for g in await kalshi.open_games(client, series)
             if g.top_price < DECIDED_PRICE and g.event_ticker not in skip]
    for game in games[:MAX_LOOKUPS]:
        found = await polymarket.find_game(client, sport, game.day, game.away, game.home)
        if found:
            return Matchup(game, found)
    return None


def teams(matchup: Matchup, prices: dict[str, dict[str, dict]], timestamp: str) -> list[dict]:
    """Each team's snapshot (away, then home) from platform -> team code -> quote."""
    result = []
    for code in (matchup.kalshi.away, matchup.kalshi.home):
        quotes = {platform: by_team[code] for platform, by_team in prices.items() if code in by_team}
        result.append(best_quotes(f"{matchup.polymarket.names[code]} win", quotes, timestamp))
    return result


async def snapshot(client: httpx.AsyncClient, matchup: Matchup) -> dict:
    """Both teams' prices on both platforms, compared."""
    k_prices, p_prices = await asyncio.gather(kalshi.prices(client, matchup.kalshi), polymarket.prices(client, matchup.polymarket))
    now = datetime.now(timezone.utc).isoformat()
    return {"game": game_info(matchup), "teams": teams(matchup, {"Kalshi": k_prices, "Polymarket": p_prices}, now), "updated": now}
