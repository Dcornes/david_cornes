"""One game's prices on Kalshi and Polymarket US, compared like the website's live markets page.

There, each crypto pair has every exchange's best bid and ask, the best bid and best ask across
all of them, the spread between those, and is "crossed" when one exchange's bid is above
another's ask (buy on one, sell on the other: a possible arbitrage). Both pages work these out
with market_compare. Here each team's "wins" contract is the pair and Kalshi and Polymarket are
the exchanges. Prices are dollars per contract (0 to 1), which is also the market's chance of
that team winning.
"""

import asyncio
from dataclasses import dataclass

import httpx
import market_compare
from market_compare import Side

from . import kalshi, polymarket_us

# The leagues games are picked from: Kalshi's series -> Polymarket US's league.
LEAGUES = {kalshi.NFL_GAMES: "nfl", kalshi.NBA_GAMES: "nba", kalshi.NCAAF_GAMES: "cfb", kalshi.NCAAMB_GAMES: "cbb",
           kalshi.NCAAWB_GAMES: "wcbb",
           kalshi.NHL_GAMES: "nhl", kalshi.ATP_MATCHES: "atp", kalshi.WTA_MATCHES: "wta"}
DECIDED_PRICE = 0.95  # a game whose favourite trades this high is all but over; pick another
MAX_LOOKUPS = 12  # Polymarket US lookups per search, most traded Kalshi games first


@dataclass(frozen=True)
class Matchup:
    """The same game on both platforms."""

    kalshi: kalshi.KalshiGame
    polymarket: polymarket_us.PolymarketUSGame  # Polymarket US (shown as "Polymarket")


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


def symbol(matchup: Matchup) -> str:
    """The contract shown for a game: the first-listed (away) team's "wins" contract."""
    return f"{matchup.polymarket.names[matchup.kalshi.away]} win"


def game_info(matchup: Matchup, series_rates: dict[str, float | None]) -> dict:
    """A game for the page. `fees` is each platform's taker rate (a fee per contract is
    rate x price x (1 - price)), or None if it isn't known. Kalshi's is the game's own or its
    series', from `series_rates`."""
    k, p = matchup.kalshi, matchup.polymarket
    kalshi_rate = kalshi.taker_rate(*k.own_fee) if k.own_fee else series_rates.get(k.series)
    return {
        "id": k.event_ticker,
        "title": p.title,
        "start": p.start,
        "symbol": symbol(matchup),
        "teams": [{"code": c, "name": p.names[c]} for c in (k.away, k.home)],
        "links": {"Kalshi": k.url, "Polymarket": p.url},
        "fees": {"Kalshi": kalshi_rate, "Polymarket": p.taker_rate},
    }


async def find_matchups(client: httpx.AsyncClient, count: int, skip: frozenset[str] = frozenset(),
                        taken: frozenset[str] = frozenset(), lookups: int = MAX_LOOKUPS,
                        wanted: frozenset[str] = frozenset()) -> list[Matchup]:
    """Up to `count` of the most traded open games on Kalshi, across every league, that aren't all
    but decided, aren't in `skip` (event tickers already shown or watched to the end) and
    Polymarket also lists. Prices are kept by symbol ("Nuggets win"), and a team can have several
    open games, so only one game per symbol is picked, and none whose symbol is in `taken` (the
    ones on show). If any league can't be fetched the search fails, rather than filling the
    places from the others.

    `wanted` games (by their code, "26DEC07DALSEA", or "DAL@SEA") come first, decided or not and
    beyond `count`: ones with orders working or contracts held, which need their prices."""
    by_league = await asyncio.gather(*(kalshi.open_games(client, series) for series in LEAGUES))

    def is_wanted(game: kalshi.KalshiGame) -> bool:
        code = game.event_ticker.split("-")[1] if "-" in game.event_ticker else ""
        return code in wanted or f"{game.away}@{game.home}" in wanted

    games = sorted((g for league in by_league for g in league
                    if (g.top_price < DECIDED_PRICE or is_wanted(g)) and g.event_ticker not in skip),
                   key=lambda g: (is_wanted(g), g.volume), reverse=True)
    found: list[Matchup] = []
    symbols = set(taken)
    for game in games[:lookups]:
        if len(found) >= count and not is_wanted(game):
            break
        poly = await polymarket_us.find_game(client, LEAGUES[game.series], game.day, game.away, game.home, game.names)
        if poly:
            matchup = Matchup(game, poly)
            if symbol(matchup) not in symbols:
                symbols.add(symbol(matchup))
                found.append(matchup)
    return found


def snapshot(matchup: Matchup, prices: dict[str, dict[str, dict]], timestamp: str) -> dict:
    """The game's first-listed team's contract on each platform, compared.
    `prices` is platform -> team code -> quote."""
    code = matchup.kalshi.away
    quotes = {platform: by_team[code] for platform, by_team in prices.items() if code in by_team}
    return best_quotes(symbol(matchup), quotes, timestamp)
