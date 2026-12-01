"""Polymarket game markets, from its public APIs (no account needed to read prices).

Games are events with slugs like nfl-sea-sf-2026-11-29 (away, home, date) on the Gamma API;
each has a moneyline market with one token per team, whose order book is on the CLOB API.
A team's price is its token's price in dollars (0 to 1), the market's chance of that team winning.
"""

import json
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"

# Kalshi team codes that Polymarket writes differently (NFL; the NBA's are all the same).
ALIASES = {"JAC": "jax", "LAR": "la"}


@dataclass(frozen=True)
class PolymarketGame:
    slug: str
    title: str
    start: str | None  # when the game starts (ISO time), when given
    names: dict[str, str]  # Kalshi team code -> Polymarket's name, e.g. SEA -> Seahawks
    tokens: dict[str, str]  # Kalshi team code -> that team's token id
    taker_rate: float | None = None  # a taker's fee per share is this x price x (1 - price); None: unknown

    @property
    def url(self) -> str:
        return f"https://polymarket.com/event/{self.slug}"


def slugs(sport: str, day: date, away: str, home: str) -> list[str]:
    """Slugs the game may have. Night games are often dated the next day (in UTC)."""
    a, h = (ALIASES.get(c, c.lower()) for c in (away, home))
    return [f"{sport}-{a}-{h}-{d.isoformat()}" for d in (day, day + timedelta(days=1))]


def iso_time(text: str | None) -> str | None:
    """'2026-11-29 21:25:00+00' (as the API sometimes writes it) -> '2026-11-29T21:25:00+00:00'."""
    if not text:
        return None
    try:
        return datetime.fromisoformat(text).isoformat()
    except ValueError:
        return None


def taker_rate(market: dict) -> float | None:
    """The rate in a taker's fee per share, rate x price x (1 - price): 0 without fees, or None if
    it isn't given or the fee isn't worked out that way (an exponent other than 1)."""
    if market.get("feesEnabled") is False:
        return 0.0
    schedule = market.get("feeSchedule") or {}
    try:
        return float(schedule["rate"]) if float(schedule["exponent"]) == 1 else None
    except (KeyError, TypeError, ValueError):
        return None


def parse_game(event: dict, away: str, home: str) -> PolymarketGame | None:
    """The game's moneyline, with its teams keyed by Kalshi's codes, or None.

    The title lists the teams in the slug's order (away first), e.g. "Seahawks vs. 49ers"."""
    teams = [t.strip() for t in event.get("title", "").split(" vs. ")]
    moneyline = next((m for m in event.get("markets", []) if m.get("sportsMarketType") == "moneyline"), None)
    if len(teams) != 2 or moneyline is None:
        return None
    try:
        outcomes = json.loads(moneyline["outcomes"])
        tokens = json.loads(moneyline["clobTokenIds"])
    except (KeyError, TypeError, ValueError):
        return None
    by_name = dict(zip(outcomes, tokens))
    if not all(t in by_name for t in teams):
        return None
    return PolymarketGame(
        slug=event["slug"],
        title=event["title"],
        start=iso_time(moneyline.get("gameStartTime") or event.get("endDate")),
        names={away: teams[0], home: teams[1]},
        tokens={away: by_name[teams[0]], home: by_name[teams[1]]},
        taker_rate=taker_rate(moneyline),
    )


async def find_game(client: httpx.AsyncClient, sport: str, day: date, away: str, home: str) -> PolymarketGame | None:
    """The same game as a Kalshi one (by date and team codes), or None if Polymarket hasn't listed it."""
    for slug in slugs(sport, day, away, home):
        response = await client.get(f"{GAMMA}/events", params={"slug": slug})
        response.raise_for_status()
        for event in response.json():
            game = parse_game(event, away, home)
            if game:
                return game
    return None


def quote(book: dict) -> dict:
    """Best bid and ask from an order book (dollars) with the shares offered at each, or None.
    (The API lists bids lowest first and asks highest first; max/min doesn't rely on that.)"""
    bids = [(float(level["price"]), float(level["size"])) for level in book.get("bids", [])]
    asks = [(float(level["price"]), float(level["size"])) for level in book.get("asks", [])]
    bid = max(bids) if bids else None
    ask = min(asks) if asks else None
    return {"bid": bid and bid[0], "bid_quantity": bid and bid[1], "ask": ask and ask[0], "ask_quantity": ask and ask[1]}


async def prices(client: httpx.AsyncClient, games: list[PolymarketGame]) -> dict[str, dict[str, dict]]:
    """slug -> team code -> quote, for several games in one request (the CLOB's batch of books)."""
    tokens = [{"token_id": t} for game in games for t in game.tokens.values()]
    if not tokens:
        return {}
    response = await client.post(f"{CLOB}/books", json=tokens)
    response.raise_for_status()
    books = {book["asset_id"]: book for book in response.json()}
    return {game.slug: {code: quote(books[t]) for code, t in game.tokens.items() if t in books} for game in games}
