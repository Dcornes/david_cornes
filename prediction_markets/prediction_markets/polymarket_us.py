"""Polymarket US game markets (polymarket.us: the US exchange, separate from global Polymarket).

Each game is an event (slug like nfl-dal-sea-2026-12-07: away, home, date) listed by league on the
gateway (GET /v2/leagues/{nfl|nba}/events, no account needed), with one winner market per game
(slug like aec-nfl-dal-sea-2026-12-07). The market is a single YES instrument: its "long" side is
one team (the first listed) and its short side the other. Its book, prices and orders are all in
YES terms, so the other team's price is 1 minus it: its bid is 1 - the YES ask, its ask 1 - the
YES bid.

Live books stream over wss://api.polymarket.us/v1/ws/markets (SUBSCRIPTION_TYPE_MARKET_DATA: the
full book on each change), which needs an API key; without one, GET /v1/markets/{slug}/book on the
gateway is public. Taker fees: 0.0695 x contracts x price x (1 - price) for API traders
(docs.polymarket.us/fees), rounded to the cent.
"""

import asyncio
import base64
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx
import websockets
from cryptography.hazmat.primitives.asymmetric import ed25519

from . import tls
from .books import Levels, quote

GATEWAY = "https://gateway.polymarket.us"
API = "https://api.polymarket.us"
MARKETS_WS = "wss://api.polymarket.us/v1/ws/markets"
MARKETS_PATH = "/v1/ws/markets"
API_TAKER_RATE = 0.0695
# Kalshi team codes Polymarket US might write differently (tried as well as the lower-case code).
ALIASES = {"JAC": "jax", "LAR": "la", "LA": "lar", "GSW": "gs", "NOP": "no", "NYK": "ny", "SAS": "sa"}
# College leagues: hundreds of teams whose codes mostly differ from Kalshi's ("MTST" is "monst"),
# so teams are also matched by their display code or school name, and named by school ("Mercer"),
# as their nicknames repeat ("Bears", "Tigers").
COLLEGE = {"cfb", "cbb", "wcbb"}
# Tennis: players, whose Polymarket US codes are made from their names ("marlan" is Martin Landaluce),
# so they're matched by name, and named in full.
TENNIS = {"atp", "wta"}
SOCCER = {"epl", "lal", "sea", "bun", "ucl", "mls"}  # also matched by display code or name ("Fulham" is "Fulham FC")
# Soccer clubs whose Kalshi code and name both differ from Polymarket US's ("Brighton" is "bha",
# "Brighton & Hove Albion FC"), for soccer leagues only (other sports have their own BRIs).
SOCCER_ALIASES = {"BRI": "bha"}
MAX_PAGES = 10  # pages of 100 events read per league
# (league, Kalshi code) -> Polymarket US's code, learned when a game matched by display code or
# name, so the game's spreads match too (see codes).
_learned: dict[tuple[str, str], str] = {}


class PolymarketUSKey:
    """An API key id and its Ed25519 secret (base64; the first 32 bytes are the private key).
    Requests are signed over the timestamp (ms), method and path (with /v1)."""

    def __init__(self, key_id: str, secret: str) -> None:
        text = "".join(secret.split())
        raw = base64.b64decode(text + "=" * (-len(text) % 4))
        self.key_id = key_id
        self.private_key = ed25519.Ed25519PrivateKey.from_private_bytes(raw[:32])

    @classmethod
    def from_env(cls) -> "PolymarketUSKey | None":
        """POLYMARKET_PUBLIC_KEY (the key id) and POLYMARKET_PRIVATE_KEY (the secret), or None."""
        key_id = (os.environ.get("POLYMARKET_PUBLIC_KEY") or os.environ.get("POLYMARKET_US_KEY_ID") or "").strip()
        secret = (os.environ.get("POLYMARKET_PRIVATE_KEY") or os.environ.get("POLYMARKET_US_SECRET_KEY") or "").strip()
        return cls(key_id, secret) if key_id and secret else None

    def signed(self, method: str, path: str, now_ms: int | None = None) -> dict[str, str]:
        timestamp = str(now_ms if now_ms is not None else int(time.time() * 1000))
        signature = self.private_key.sign((timestamp + method.upper() + path.split("?")[0]).encode())
        return {"X-PM-Access-Key": self.key_id, "X-PM-Timestamp": timestamp,
                "X-PM-Signature": base64.b64encode(signature).decode()}


@dataclass(frozen=True)
class PolymarketUSGame:
    slug: str  # the event's
    market: str  # its winner market's slug
    title: str
    start: str | None
    names: dict[str, str]  # Kalshi team code -> Polymarket US's name, e.g. DAL -> Cowboys
    long: str  # the Kalshi code of the team whose win is the market's YES
    taker_rate: float | None = API_TAKER_RATE

    @property
    def tokens(self) -> dict[str, str]:
        """Kalshi team code -> the market to trade it on (the same one for both teams)."""
        return {code: self.market for code in self.names}

    @property
    def url(self) -> str:
        return f"https://polymarket.us/event/{self.slug}"


def codes(kalshi_code: str, sport: str | None = None) -> set[str]:
    found = {kalshi_code.lower(), ALIASES.get(kalshi_code, kalshi_code.lower())}
    if sport in SOCCER and kalshi_code in SOCCER_ALIASES:
        found.add(SOCCER_ALIASES[kalshi_code])
    learned = _learned.get((sport or "", kalshi_code))
    return found | {learned} if learned else found


def name_key(name: str | None) -> str:
    """A school's name for matching: "Montana St." and "Montana State" alike."""
    words = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower().replace("&", " and ")).split()
    spelled = {"st": "state", "univ": "university", "u": "university"}
    return " ".join(spelled.get(w, w) for w in words if w not in {"the", "of", "at", "fc", "cf", "sc", "afc"})


def find_team(teams: list[dict], code: str, name: str | None, sport: str | None) -> dict | None:
    """The event's team for a Kalshi code: by code (or a known alias), or in college leagues by
    its display code ("MER") or school name."""
    for team in teams:
        if team_code(team) in codes(code, sport):
            return team
    if sport not in COLLEGE | SOCCER | TENNIS:
        return None
    for team in teams:
        if (team.get("displayAbbreviation") or "").upper() == code:
            return team
    key = name_key(name)
    return next((t for t in teams if key and key in (name_key(t.get("name")), name_key(t.get("safeName")))), None)


def team_code(team: dict | None) -> str | None:
    return ((team or {}).get("abbreviation") or "").lower() or None


def is_winner_market(market: dict) -> bool:
    kind = str(market.get("sportsMarketType") or "")
    return kind.endswith("full_game_winner") or kind == "tennis_match_winner" or kind == "SPORTS_MARKET_TYPE_MONEYLINE"


def event_day(event: dict) -> date | None:
    try:
        return datetime.fromisoformat(str(event.get("startDate")).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def parse_game(event: dict, day: date, away: str, home: str, names: dict[str, str] | None = None,
               sport: str | None = None) -> PolymarketUSGame | None:
    """The game's winner market with its teams keyed by Kalshi's codes, or None if the event isn't
    this game (other teams, or not on the day or the next: night games are dated in UTC). `names`
    are Kalshi's team names, for college leagues (see find_team)."""
    if event_day(event) not in (day, day + timedelta(days=1)):
        return None
    teams = event.get("teams") or []
    found = {code: find_team(teams, code, (names or {}).get(code), sport) for code in (away, home)}
    if None in found.values() or found[away] is found[home]:
        return None
    poly_codes = {code: team_code(team) for code, team in found.items()}
    market = next((m for m in event.get("markets") or [] if is_winner_market(m)), None)
    if market is None or not market.get("slug"):
        return None
    long_side = next((s for s in market.get("marketSides") or [] if s.get("long")), None)
    long_team = team_code((long_side or {}).get("team"))
    long_code = next((code for code in (away, home) if long_team == poly_codes[code]), None)
    if long_code is None:
        return None
    for code in (away, home):
        if poly_codes[code] and poly_codes[code] not in codes(code):
            _learned[(sport or "", code)] = poly_codes[code]

    def name(code: str) -> str:
        if sport in COLLEGE | TENNIS and found[code].get("name"):
            return found[code]["name"]
        side = next((s for s in market.get("marketSides") or [] if team_code(s.get("team")) == poly_codes[code]), {})
        return side.get("description") or found[code].get("name") or code

    return PolymarketUSGame(slug=event.get("slug", ""), market=market["slug"], title=event.get("title", ""),
                            start=event.get("startDate"), names={away: name(away), home: name(home)}, long=long_code)


LISTING_SECONDS = 60  # a league's listing is reused this long (one search looks up many games)
_listings: dict[str, tuple[float, list[dict]]] = {}


async def league_events(client: httpx.AsyncClient, sport: str) -> list[dict]:
    """A league's listed events, up to MAX_PAGES x 100 (reused for LISTING_SECONDS)."""
    known = _listings.get(sport)
    if known and time.monotonic() - known[0] < LISTING_SECONDS:
        return known[1]
    events: list[dict] = []
    for page in range(MAX_PAGES):
        response = await client.get(f"{GATEWAY}/v2/leagues/{sport}/events", params={"limit": 100, "offset": page * 100})
        response.raise_for_status()
        listed = response.json().get("events") or []
        events += listed
        if len(listed) < 100:
            break
    _listings[sport] = (time.monotonic(), events)
    return events


async def find_game(client: httpx.AsyncClient, sport: str, day: date, away: str, home: str,
                    names: dict[str, str] | None = None) -> PolymarketUSGame | None:
    """The same game as a Kalshi one (by date and teams), or None if Polymarket US hasn't listed it."""
    for event in await league_events(client, sport):
        game = parse_game(event, day, away, home, names, sport)
        if game:
            return game
    return None


def amount(value) -> float:
    return float(value["value"] if isinstance(value, dict) else value)


class MarketBook:
    """A market's YES book: bids and offers."""

    def __init__(self) -> None:
        self.bids, self.asks = Levels(), Levels()
        # transactTime: one exchange-wide stamp, the same on every market's book, that advances while the
        # exchange runs (seen about 20 s behind real time on 2026-12-10, and frozen during that night's
        # halt). Not a time of this book's last change, so no use for measuring feed delay.
        self.at: str | None = None
        self.moved = True  # whether the exchange's stamp advanced since the last book (it's running), not a resend

    def replace(self, data: dict) -> None:
        """From a full book (marketData)."""
        at = data.get("transactTime")
        self.moved = at is None or at != self.at
        self.at = at
        self.bids.replace((amount(level["px"]), level["qty"]) for level in data.get("bids") or [])
        self.asks.replace((amount(level["px"]), level["qty"]) for level in data.get("offers") or [])


class TeamBook:
    """A team's view of a market's book: YES as it is, or the other team's mirror (1 - price,
    bids and asks swapped). Has the quote() and depth() of the package's other books."""

    def __init__(self, book: MarketBook, is_long: bool) -> None:
        self.book, self.is_long = book, is_long

    def quote(self) -> dict:
        bid, ask = self.book.bids.highest(), self.book.asks.lowest()
        if self.is_long:
            return quote(bid, ask)
        return quote(ask and (round(1 - ask[0], 4), ask[1]), bid and (round(1 - bid[0], 4), bid[1]))

    def depth(self, count: int) -> dict:
        bids, asks = self.book.bids.top(count, highest=True), self.book.asks.top(count, highest=False)
        if self.is_long:
            return {"bids": bids, "asks": asks}
        return {"bids": [(round(1 - p, 4), q) for p, q in asks], "asks": [(round(1 - p, 4), q) for p, q in bids]}


def yes_price(game: PolymarketUSGame, team: str, price: float) -> float:
    """A team's price in the market's YES terms."""
    return price if team == game.long else round(1 - price, 4)


async def book(client: httpx.AsyncClient, market: str) -> MarketBook:
    """A market's book over REST (no account needed)."""
    response = await client.get(f"{GATEWAY}/v1/markets/{market}/book")
    response.raise_for_status()
    found = MarketBook()
    found.replace(response.json().get("marketData") or {})
    return found


async def stream(key: PolymarketUSKey, markets: list[str], on_book: Callable[[str, MarketBook], None],
                 url: str = MARKETS_WS) -> None:
    """Call on_book(market slug, book) whenever a market's book changes. Returns or raises when
    the connection ends (the caller reconnects)."""
    books: dict[str, MarketBook] = {}
    # uncompressed (kalshi_ws.stream)
    async with websockets.connect(url, additional_headers=key.signed("GET", MARKETS_PATH), ssl=tls.context(), compression=None) as ws:
        await ws.send(json.dumps({"subscribe": {"requestId": "books", "subscriptionType": "SUBSCRIPTION_TYPE_MARKET_DATA",
                                                "marketSlugs": markets}}))
        async for raw in ws:
            message = json.loads(raw)
            if "error" in message:
                raise RuntimeError(f"Polymarket US error: {message['error']}")
            data = message.get("marketData")
            if data and data.get("marketSlug"):
                market = data["marketSlug"]
                books.setdefault(market, MarketBook()).replace(data)
                on_book(market, books[market])
            await asyncio.sleep(0)  # let everything else run between messages (kalshi_ws.stream)
