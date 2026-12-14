"""Kalshi game markets, from its public REST API (no account needed to read prices).

Each game is an event (e.g. KXNFLGAME-26NOV29SEASF: Seattle at San Francisco on Nov 29) with
one yes/no market per team ("San Francisco wins"). A team's price is its market's yes price,
in dollars (0 to 1), which is also the market's chance of that team winning.
"""

import re
from dataclasses import dataclass
from datetime import date, datetime

import httpx

API = "https://api.elections.kalshi.com/trade-api/v2"
NFL_GAMES = "KXNFLGAME"
NBA_GAMES = "KXNBAGAME"
NCAAF_GAMES = "KXNCAAFGAME"  # college football
NCAAMB_GAMES = "KXNCAAMBGAME"  # men's college basketball
NCAAWB_GAMES = "KXNCAAWBGAME"  # women's college basketball
NHL_GAMES = "KXNHLGAME"
# Tennis: a match is an event like a game, its two players in the teams' places (KXATPMATCH-26DEC13LANBLA).
ATP_MATCHES = "KXATPMATCH"
WTA_MATCHES = "KXWTAMATCH"
MAX_PAGES = 5  # pages of 100 events read per series (college basketball lists hundreds of games)
# Market states once trading has stopped for good (a pause mid-game isn't one of these).
FINISHED = {"closed", "determined", "settled", "finalized"}
# Taker fees are 0.07 x a multiplier x price x (1 - price) per contract for these fee types (they
# differ only in maker fees). The API gives the type and multiplier but not the 0.07, which is from
# Kalshi's fee schedule; docs.kalshi.com/getting_started/fee_rounding has an example that uses it.
BASE_TAKER_RATE = 0.07
QUADRATIC_FEES = {"quadratic", "quadratic_with_maker_fees", "quadratic_with_combo_maker_fees"}


@dataclass(frozen=True)
class KalshiGame:
    event_ticker: str
    series: str
    title: str
    day: date  # the game's date in the ticker (US time)
    away: str  # team codes, e.g. SEA
    home: str
    names: dict[str, str]  # code -> name, e.g. SEA -> Seattle
    tickers: dict[str, str]  # code -> that team's market ticker
    volume: float  # contracts traded, both markets
    top_price: float  # the favourite's yes bid when listed (near 1 once a game is all but decided)
    # (fee type, multiplier) if this game has its own, instead of its series' (when listed)
    own_fee: tuple[str | None, float | None] | None = None

    @property
    def url(self) -> str:
        """This game's page on Kalshi (the middle part is just readable; Kalshi goes by the ticker)."""
        slug = re.sub(r"[^a-z0-9]+", "-", self.title.lower()).strip("-") or "game"
        return f"https://kalshi.com/markets/{self.series.lower()}/{slug}/{self.event_ticker.lower()}"


def parse_game(event: dict) -> KalshiGame | None:
    """A game from an event with its markets nested, or None if it isn't a two-team game."""
    markets = event.get("markets") or []
    codes = {m["ticker"].rsplit("-", 1)[-1]: m for m in markets}
    try:
        series, rest = event["event_ticker"].split("-", 1)
        day = datetime.strptime(rest[:7], "%y%b%d").date()  # 26NOV29
    except (KeyError, ValueError):
        return None
    joined = rest[7:]  # away then home, e.g. SEASF
    away = next((c for c in codes if joined.startswith(c) and joined[len(c):] in codes), None)
    if len(codes) != 2 or away is None:
        return None
    home = joined[len(away):]
    return KalshiGame(
        event_ticker=event["event_ticker"],
        series=series,
        title=event.get("title", ""),
        day=day,
        away=away,
        home=home,
        names={c: m.get("yes_sub_title") or c for c, m in codes.items()},
        tickers={c: m["ticker"] for c, m in codes.items()},
        volume=sum(float(m.get("volume_fp") or 0) for m in markets),
        top_price=max(number(m.get("yes_bid_dollars")) or 0 for m in markets),
        own_fee=own_fee(event),
    )


def own_fee(event: dict) -> tuple[str | None, float | None] | None:
    fee = (event.get("fee_type_override"), number(event.get("fee_multiplier_override")))
    return None if fee == (None, None) else fee


def number(value) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def taker_rate(fee_type: str | None, multiplier: float | None) -> float | None:
    """The rate in a taker's fee per contract, rate x price x (1 - price), or None if this kind of
    fee isn't worked out that way."""
    if fee_type not in QUADRATIC_FEES or multiplier is None:
        return None
    return round(BASE_TAKER_RATE * multiplier, 6)


async def series_taker_rate(client: httpx.AsyncClient, series: str) -> float | None:
    """The taker rate of a series' games (those without their own fee)."""
    response = await client.get(f"{API}/series/{series}")
    response.raise_for_status()
    found = response.json()["series"]
    return taker_rate(found.get("fee_type"), number(found.get("fee_multiplier")))


def quote(market: dict) -> dict:
    """A team's yes price: best bid and ask (dollars) with the contracts offered at each, or None,
    and whether the market is still trading (it closes once the game has a winner)."""
    bid, ask = number(market.get("yes_bid_dollars")), number(market.get("yes_ask_dollars"))
    return {"bid": bid or None, "bid_quantity": number(market.get("yes_bid_size_fp")) if bid else None,
            "ask": ask or None, "ask_quantity": number(market.get("yes_ask_size_fp")) if ask else None,
            "open": market.get("status") not in FINISHED}


def game_over(prices: dict[str, dict]) -> bool:
    """Kalshi has stopped trading every team's market (the game is over)."""
    return bool(prices) and not any(q["open"] for q in prices.values())


async def open_games(client: httpx.AsyncClient, series: str = NFL_GAMES) -> list[KalshiGame]:
    """The series' open games (up to MAX_PAGES x 100, including upcoming ones), most traded first."""
    events: list[dict] = []
    cursor = None
    for _ in range(MAX_PAGES):
        params = {"series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 100}
        response = await client.get(f"{API}/events", params=params | ({"cursor": cursor} if cursor else {}))
        response.raise_for_status()
        body = response.json()
        page = body.get("events") or []
        events += page
        cursor = body.get("cursor")
        if not cursor or len(page) < 100:
            break
    games = [g for g in map(parse_game, events) if g]
    return sorted(games, key=lambda g: g.volume, reverse=True)


async def prices(client: httpx.AsyncClient, games: list[KalshiGame]) -> dict[str, dict[str, dict]]:
    """event ticker -> team code -> quote, for several games in one request."""
    tickers = [t for game in games for t in game.tickers.values()]
    if not tickers:
        return {}
    response = await client.get(f"{API}/markets", params={"tickers": ",".join(tickers), "limit": len(tickers)})
    response.raise_for_status()
    by_ticker = {m["ticker"]: m for m in response.json().get("markets", [])}
    return {game.event_ticker: {code: quote(by_ticker[t]) for code, t in game.tickers.items() if t in by_ticker}
            for game in games}
