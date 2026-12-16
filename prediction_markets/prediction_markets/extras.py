"""More markets that trade on both Kalshi and Polymarket US: a game's spreads, totals and player
props, and Bitcoin's hourly "at or above $X" markets. Only pairs listed on both platforms that settle
on the same thing are kept; each is shown as Kalshi's YES contract.

Spreads: Kalshi's "Seattle wins by over 27.5 points" (KXNFLSPREAD-...-SEA28) is YES when Seattle's
margin is over 27.5. Polymarket US lists one market per line with a team on its long (YES) side:
"Dallas +27.5" (line 27.5) is YES when Dallas's margin + 27.5 > 0, i.e. Seattle doesn't win by over
27.5, so it's the NO side of Kalshi's; "Dallas -3.5" (line -3.5) is the YES side of Kalshi's "Dallas
wins by over 3.5".

Totals: Kalshi's "Over 44.5 points" and Polymarket US's total market at line 44.5 (YES is Over).

Player props: Kalshi's "Sam Darnold: 150+" (floor 149.5) and Polymarket US's "Will Sam Darnold
record 150+ passing yards?" (line 150), by stat, player and threshold.

Bitcoin: Kalshi's KXBTCD ("$47,000 or above" at 3pm ET) and Polymarket US's btc-above-hr markets
("at or above $47,000 at 3:00PM ET") both settle on the simple average of the 60 CF Benchmarks
BRTI prices in the last minute before the hour.
"""

import asyncio
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx

from . import kalshi, polymarket_us

# Kalshi series -> (Polymarket US sportsMarketType, short label) for each league.
SERIES = {
    "NFL": {
        "KXNFLSPREAD": ("football_team_full_game_spread", "spread"),
        "KXNFLTOTAL": ("football_team_full_game_total", "total"),
        "KXNFLPASSYDS": ("football_player_passing_yards", "pass yds"),
        "KXNFLRECYDS": ("football_player_receiving_yards", "rec yds"),
        "KXNFLRSHYDS": ("football_player_rushing_yards", "rush yds"),
        "KXNFLREC": ("football_player_receptions", "receptions"),
        "KXNFLTD": ("football_player_touchdowns", "TDs"),
        "KXNFLPASSTDS": ("football_player_passing_touchdowns", "pass TDs"),
    },
    "NBA": {
        "KXNBASPREAD": ("basketball_team_full_game_spread", "spread"),
        "KXNBATOTAL": ("basketball_team_full_game_total", "total"),
        "KXNBAPTS": ("basketball_player_points", "pts"),
        "KXNBAREB": ("basketball_player_rebounds", "reb"),
        "KXNBAAST": ("basketball_player_assists", "ast"),
        "KXNBA3PT": ("basketball_player_threes", "3PM"),
    },
    "NCAAF": {
        "KXNCAAFSPREAD": ("football_team_full_game_spread", "spread"),
        "KXNCAAFTOTAL": ("football_team_full_game_total", "total"),
    },
    "NCAAMB": {
        "KXNCAAMBSPREAD": ("basketball_team_full_game_spread", "spread"),
        "KXNCAAMBTOTAL": ("basketball_team_full_game_total", "total"),
    },
}
# Each league's Polymarket US name, so a spread's teams match by the codes learned for its games.
SPORTS = {"NFL": "nfl", "NBA": "nba", "NCAAF": "cfb", "NCAAMB": "cbb"}
# Soccer: a match is three markets on both platforms (each team to win, and a draw), all listed
# under one group, by match. Kalshi's series -> (Polymarket US league, name shown).
SOCCER_GROUP = "SOCCER"
SOCCER_LEAGUES = {"KXEPLGAME": ("epl", "Premier League"), "KXLALIGAGAME": ("lal", "La Liga"),
                  "KXSERIEAGAME": ("sea", "Serie A"), "KXBUNDESLIGAGAME": ("bun", "Bundesliga"),
                  "KXUCLGAME": ("ucl", "Champions League"), "KXMLSGAME": ("mls", "MLS")}
BTC_SERIES = "KXBTCD"
# Bitcoin up or down over 15 minutes: YES (Up) if CF Benchmarks' BRTI at the end is at or above
# where it started, on both platforms (each the average of the 60 readings in the minute before).
BTC_15M_SERIES = "KXBTC15M"
BTC_GROUP = "BTC"
BTC_HOURS = 24  # Bitcoin's next events looked at (each exchange lists only a few ahead)
RATES_SECONDS = 6 * 60 * 60
_rates: dict[str, tuple[float, float | None]] = {}  # Kalshi series -> (when read, taker rate)


@dataclass(frozen=True)
class Pair:
    """A market on both platforms. Prices are Kalshi's YES; Polymarket US's market is the same
    contract (polymarket_is_yes) or its opposite."""

    symbol: str
    group: str  # the game's Kalshi event ticker (KXNFLGAME-...), or BTC
    kind: str  # Spreads, Totals, Player props, or Bitcoin's hour ("3PM ET Dec 7")
    title: str
    kalshi_series: str
    kalshi_ticker: str
    polymarket_market: str
    polymarket_is_yes: bool
    volume: float
    start: str | None
    links: tuple[tuple[str, str], ...]
    kalshi_rate: float | None = None
    polymarket_rate: float | None = polymarket_us.API_TAKER_RATE
    expired: bool = False  # its game is over: listed for its price history, not to trade

    def info(self) -> dict:
        """Shaped like a game for the trading screen, with what it's grouped by."""
        return {"id": self.kalshi_ticker, "symbol": self.symbol, "title": self.title, "start": self.start,
                "teams": [], "links": dict(self.links), "fees": {"Kalshi": self.kalshi_rate, "Polymarket": self.polymarket_rate},
                "volume": self.volume, "group": self.group, "kind": self.kind, "expired": self.expired,
                "polymarket_market": self.polymarket_market, "polymarket_is_yes": self.polymarket_is_yes}


def number(value) -> float | None:
    return kalshi.number(value)


def name_key(name: str) -> str:
    """A player's name for matching: lower case, letters only, without Jr./Sr./II/III."""
    words = re.sub(r"[^a-z ]", "", name.lower().replace("-", " ")).split()
    return " ".join(w for w in words if w not in {"jr", "sr", "ii", "iii", "iv"})


def poly_player(question: str) -> str | None:
    """The player in a Polymarket US prop question ("Will Sam Darnold record 150+ passing yards?")."""
    match = re.match(r"\s*Will (.+?) (?:record|score|have|make|throw)\b", question or "")
    return match.group(1) if match else None


def same(a: float | None, b: float | None) -> bool:
    return a is not None and b is not None and abs(a - b) < 1e-6


async def taker_rate(client: httpx.AsyncClient, series: str) -> float | None:
    """A Kalshi series' taker rate, read at most every few hours (None if it can't be)."""
    known = _rates.get(series)
    if known and time.monotonic() - known[0] < RATES_SECONDS:
        return known[1]
    try:
        rate = await kalshi.series_taker_rate(client, series)
    except (httpx.HTTPError, KeyError, ValueError):
        return known[1] if known else None
    _rates[series] = (time.monotonic(), rate)
    return rate


async def kalshi_markets(client: httpx.AsyncClient, event_ticker: str, closed: bool = False) -> list[dict]:
    """An event's open markets, or with `closed` all of them (none if Kalshi doesn't list it)."""
    params = {"event_ticker": event_ticker, "limit": 1000} | ({} if closed else {"status": "open"})
    response = await client.get(f"{kalshi.API}/markets", params=params)
    if response.status_code == 404:
        return []
    response.raise_for_status()
    return response.json().get("markets") or []


async def polymarket_event(client: httpx.AsyncClient, slug: str) -> dict | None:
    response = await client.get(f"{polymarket_us.GATEWAY}/v1/events/slug/{slug}")
    if response.status_code == 404:
        return None
    response.raise_for_status()
    body = response.json()
    return body.get("event", body)


def long_side(market: dict) -> dict:
    return next((s for s in market.get("marketSides") or [] if s.get("long")), {})


def tradable(market: dict) -> bool:
    return bool(market.get("slug")) and market.get("active", True) and not market.get("closed")


def match_spread(market: dict, polys: list[dict], away: str, home: str, sport: str | None = None) -> tuple[dict, bool] | None:
    """Polymarket US's market for Kalshi's "<team> wins by over F", and whether it's the same way round."""
    team = re.sub(r"\d+$", "", market["ticker"].rsplit("-", 1)[-1])  # SEA28 -> SEA
    floor = number(market.get("floor_strike"))
    if team not in (away, home) or floor is None:
        return None
    for poly in polys:
        poly_team = polymarket_us.team_code(long_side(poly).get("team"))
        line = number(poly.get("line"))
        if poly_team in polymarket_us.codes(team, sport) and same(line, -floor):
            return poly, True  # team -F: YES when it wins by over F
        other = home if team == away else away
        if poly_team in polymarket_us.codes(other, sport) and same(line, floor):
            return poly, False  # the other team +F: YES when the team doesn't win by over F
    return None


def match_total(market: dict, polys: list[dict]) -> tuple[dict, bool] | None:
    floor = number(market.get("floor_strike"))
    for poly in polys:
        if same(number(poly.get("line")), floor):
            return poly, str(long_side(poly).get("description", "")).lower().startswith("over")
    return None


def match_prop(market: dict, polys: list[dict]) -> tuple[dict, bool] | None:
    """By player and threshold: Kalshi's floor 149.5 ("150+") is Polymarket US's line 150 ("150+")."""
    name = (market.get("yes_sub_title") or "").split(":")[0]
    floor = number(market.get("floor_strike"))
    if not name or floor is None or market.get("strike_type") not in (None, "greater"):
        return None
    for poly in polys:
        player = poly_player(poly.get("question", ""))
        if player and name_key(player) == name_key(name) and same(number(poly.get("line")), floor + 0.5):
            return poly, str(long_side(poly).get("description", "yes")).lower() in ("yes", "over")
    return None


def short_line(value: float) -> str:
    return f"{value:g}"


async def game_pairs(client: httpx.AsyncClient, league: str, event_ticker: str, away: str, home: str,
                     poly_slug: str, poly_url: str, start: str | None, closed: bool = False) -> list[Pair]:
    """A game's spreads, totals and player props listed on both platforms (with `closed`, those of
    a game that's over too, for its price history)."""
    series = SERIES.get(league, {})
    suffix = event_ticker.split("-", 1)[1]  # 26DEC07DALSEA
    poly_task = asyncio.ensure_future(polymarket_event(client, poly_slug))
    markets, rates = [], []
    try:
        for name in series:  # one at a time: Kalshi limits bursts of requests
            markets.append(await kalshi_markets(client, f"{name}-{suffix}", closed))
            rates.append(await taker_rate(client, name))
    except BaseException:
        poly_task.cancel()  # don't leave Polymarket's answer (or its error) unread
        raise
    event = await poly_task
    if not event:
        return []
    by_type: dict[str, list[dict]] = {}
    for poly in event.get("markets") or []:
        if poly.get("slug") and (closed or tradable(poly)):
            by_type.setdefault(str(poly.get("sportsMarketType")), []).append(poly)
    game = f"{away}@{home}"
    pairs: list[Pair] = []
    for (name, (poly_type, label)), listed, rate in zip(series.items(), markets, rates):
        polys = by_type.get(poly_type, [])
        for market in listed:
            if label == "spread":
                found, kind = match_spread(market, polys, away, home, SPORTS.get(league)), "Spreads"
                team = re.sub(r"\d+$", "", market["ticker"].rsplit("-", 1)[-1])
                symbol = f"{game} {team} -{short_line(number(market.get('floor_strike')) or 0)}"
            elif label == "total":
                found, kind = match_total(market, polys), "Totals"
                symbol = f"{game} Over {short_line(number(market.get('floor_strike')) or 0)}"
            else:
                found, kind = match_prop(market, polys), "Player props"
                symbol = f"{game} {market.get('yes_sub_title', '').replace(': ', ' ')} {label}"
            if not found:
                continue
            poly, is_yes = found
            pairs.append(Pair(
                symbol=symbol, group=event_ticker, kind=kind,
                title=market.get("title") or market.get("yes_sub_title") or symbol,
                kalshi_series=name, kalshi_ticker=market["ticker"], polymarket_market=poly["slug"],
                polymarket_is_yes=is_yes, volume=number(market.get("volume_fp")) or 0, start=start,
                links=(("Kalshi", f"https://kalshi.com/markets/{name.lower()}/m/{market['event_ticker'].lower()}"),
                       ("Polymarket", poly_url)),
                kalshi_rate=rate))
    return pairs


def soccer_day(event_ticker: str):
    """The match's date in Kalshi's ticker (KXEPLGAME-26DEC12FULBRE: Dec 12), or None."""
    try:
        return datetime.strptime(event_ticker.split("-")[1][:7], "%y%b%d").date()
    except (IndexError, ValueError):
        return None


def soccer_match(event: dict, polys: list[dict], sport: str) -> list[tuple[dict, dict]]:
    """A Kalshi match's markets paired with Polymarket US's: (Kalshi market, Polymarket market) for
    each team to win and the draw, or none if Polymarket US doesn't list the match."""
    day = soccer_day(event.get("event_ticker", ""))
    markets = event.get("markets") or []
    teams = {m["ticker"].rsplit("-", 1)[-1]: m for m in markets}
    if day is None or len(teams) != 3 or "TIE" not in teams:
        return []
    codes = [c for c in teams if c != "TIE"]
    for poly_event in polys:
        if polymarket_us.event_day(poly_event) not in (day - timedelta(days=1), day, day + timedelta(days=1)):
            continue
        listed = poly_event.get("teams") or []
        found = {c: polymarket_us.find_team(listed, c, teams[c].get("yes_sub_title"), sport) for c in codes}
        if None in found.values() or found[codes[0]] is found[codes[1]]:
            continue
        winners = [m for m in poly_event.get("markets") or []
                   if str(m.get("sportsMarketType")).endswith("full_time_winner") and tradable(m)]
        pairs = []
        for code in codes:
            abbreviation = polymarket_us.team_code(found[code])
            poly = next((m for m in winners if polymarket_us.team_code(long_side(m).get("team")) == abbreviation
                         or str(m.get("slug", "")).endswith(f"-{abbreviation}")), None)
            if poly:
                pairs.append((teams[code], poly))
        draw = next((m for m in winners if str(m.get("slug", "")).endswith("-draw")), None)
        if draw:
            pairs.append((teams["TIE"], draw))
        return pairs if len(pairs) == 3 else []
    return []


async def soccer_pairs(client: httpx.AsyncClient) -> list[Pair]:
    """Every soccer match listed on both platforms, as its three markets (each team to win, and a
    draw), grouped by match: kind is "<league> · <home> vs <away>"."""
    pairs: list[Pair] = []
    for series, (sport, league) in SOCCER_LEAGUES.items():  # one at a time: Kalshi limits bursts
        response = await client.get(f"{kalshi.API}/events", params={
            "series_ticker": series, "status": "open", "with_nested_markets": "true", "limit": 100})
        response.raise_for_status()
        events = response.json().get("events") or []
        if not events:
            continue
        polys = await polymarket_us.league_events(client, sport)
        rate = await taker_rate(client, series)
        for event in events:
            matched = soccer_match(event, polys, sport)
            if not matched:
                continue
            ticker = event["event_ticker"]
            codes = ticker.split("-")[1][7:]  # FULBRE
            title = event.get("title") or codes
            poly_event = next(p for p in polys if any(m.get("slug") == matched[0][1]["slug"] for m in p.get("markets") or []))
            start = poly_event.get("startDate")
            home = next((m["ticker"].rsplit("-", 1)[-1] for m, _ in matched if codes.startswith(m["ticker"].rsplit("-", 1)[-1])), "")
            game = f"{home}-{codes[len(home):]}" if home else codes
            for market, poly in matched:
                code = market["ticker"].rsplit("-", 1)[-1]
                outcome = "Draw" if code == "TIE" else f"{market.get('yes_sub_title') or code} win"
                pairs.append(Pair(
                    symbol=f"{game} {outcome}", group=SOCCER_GROUP, kind=f"{league} · {title}",
                    title=f"{title}: {'a draw' if code == 'TIE' else (market.get('yes_sub_title') or code) + ' wins'}",
                    kalshi_series=series, kalshi_ticker=market["ticker"], polymarket_market=poly["slug"],
                    polymarket_is_yes=str(long_side(poly).get("description", "Yes")).lower() == "yes",
                    volume=number(market.get("volume_fp")) or 0, start=start,
                    links=(("Kalshi", f"https://kalshi.com/markets/{series.lower()}/m/{ticker.lower()}"),
                           ("Polymarket", f"https://polymarket.us/event/{poly_event.get('slug', '')}")),
                    kalshi_rate=rate))
    return pairs


def btc_slug(close: datetime) -> str:
    return f"btc-above-hr-{close:%Y-%m-%d}-{close:%H}00z"


def btc_slugs(close: datetime) -> list[tuple[str, str]]:
    """Polymarket US's "above" events that could settle when a Kalshi KXBTCD event does, with a
    note: its hourly one, and at 5PM ET its daily and weekly (Friday) ones, dated in ET."""
    found = [(btc_slug(close), "")]
    try:
        from zoneinfo import ZoneInfo
        local = close.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        return found
    if local.hour == 17 and local.minute == 0:
        found += [(f"btc-above-day-{local:%Y-%m-%d}", " (daily)"), (f"btc-above-wk-{local:%Y-%m-%d}", " (weekly)")]
    return found


async def btc_event(client: httpx.AsyncClient, close: datetime) -> tuple[dict | None, str]:
    """The first of btc_slugs that Polymarket US lists, and its note."""
    for slug, note in btc_slugs(close):
        event = await polymarket_event(client, slug)
        if event and event.get("markets"):
            return event, note
    return None, ""


def hour_label(close: datetime) -> str:
    """"3PM ET Dec 7" from the UTC close time (ET is 5 hours behind in winter, 4 in summer)."""
    try:
        from zoneinfo import ZoneInfo
        local = close.astimezone(ZoneInfo("America/New_York"))
    except Exception:  # no time zone data: say UTC
        return f"{close:%H}:00 UTC {close:%b} {close.day}"
    return f"{local:%I%p}".lstrip("0") + f" ET {local:%b} {local.day}"


def minute_label(close: datetime) -> str:
    """"6:15PM ET Dec 8" from the UTC close time."""
    try:
        from zoneinfo import ZoneInfo
        local = close.astimezone(ZoneInfo("America/New_York"))
    except Exception:
        return f"{close:%H:%M} UTC {close:%b} {close.day}"
    return f"{local:%I:%M%p}".lstrip("0") + f" ET {local:%b} {local.day}"


async def btc_15m_pairs(client: httpx.AsyncClient) -> list[Pair]:
    """Bitcoin's 15-minute up-or-down markets listed on both platforms (Kalshi lists the window
    trading now). Polymarket US names its event by the window's start: btc-updown-15m-...-2300z."""
    response = await client.get(f"{kalshi.API}/events", params={
        "series_ticker": BTC_15M_SERIES, "status": "open", "with_nested_markets": "true", "limit": 10})
    response.raise_for_status()
    rate = None
    pairs: list[Pair] = []
    for event in response.json().get("events") or []:
        for market in event.get("markets") or []:
            if market.get("status") not in (None, "open", "active") or not market.get("close_time") or not market.get("open_time"):
                continue
            close = datetime.fromisoformat(market["close_time"].replace("Z", "+00:00")).astimezone(timezone.utc)
            opened = datetime.fromisoformat(market["open_time"].replace("Z", "+00:00")).astimezone(timezone.utc)
            poly_event = await polymarket_event(client, f"btc-updown-15m-{opened:%Y-%m-%d-%H%M}z")
            poly = next((m for m in (poly_event or {}).get("markets") or [] if tradable(m)), None)
            if not poly:
                continue
            rate = rate if rate is not None else await taker_rate(client, BTC_15M_SERIES)
            label = minute_label(close)
            pairs.append(Pair(
                symbol=f"BTC up 15m {label}", group=BTC_GROUP, kind=f"15 min · {label}",
                title=f"Bitcoin up (or level) over the 15 minutes to {label}", kalshi_series=BTC_15M_SERIES,
                kalshi_ticker=market["ticker"], polymarket_market=poly["slug"],
                polymarket_is_yes=str(long_side(poly).get("description", "Yes")).lower() in ("yes", "up"),
                volume=number(market.get("volume_fp")) or 0, start=close.isoformat(),
                links=(("Kalshi", f"https://kalshi.com/markets/{BTC_15M_SERIES.lower()}/m/{event['event_ticker'].lower()}"),
                       ("Polymarket", f"https://polymarket.us/event/{poly_event.get('slug', '')}")),
                kalshi_rate=rate))
    return pairs


async def btc_pairs(client: httpx.AsyncClient, hours: int = BTC_HOURS) -> list[Pair]:
    """Bitcoin's hourly "at or above $X" markets listed on both platforms, for the next few hours,
    and its 15-minute up-or-down market (left out if it can't be listed)."""
    response = await client.get(f"{kalshi.API}/events", params={
        "series_ticker": BTC_SERIES, "status": "open", "with_nested_markets": "true", "limit": 50})
    response.raise_for_status()
    events = []
    for event in response.json().get("events") or []:
        markets = event.get("markets") or []
        close = next((m.get("close_time") for m in markets if m.get("close_time")), None)
        if close:
            events.append((datetime.fromisoformat(close.replace("Z", "+00:00")).astimezone(timezone.utc), event))
    events.sort(key=lambda e: e[0])
    events = events[:hours]
    rate = await taker_rate(client, BTC_SERIES)
    polys = await asyncio.gather(*(btc_event(client, close) for close, _ in events))
    pairs: list[Pair] = []
    for (close, event), (poly_event, note) in zip(events, polys):
        if not poly_event:
            continue
        by_strike = {}
        for poly in poly_event.get("markets") or []:
            match = re.search(r"-(\d+)$", poly.get("slug") or "")
            if match and tradable(poly):
                by_strike[int(match.group(1))] = poly
        label = hour_label(close) + note
        for market in event.get("markets") or []:
            floor = number(market.get("floor_strike"))
            if floor is None or market.get("strike_type") != "greater" or market.get("status") not in (None, "open", "active"):
                continue
            strike = round(floor + 0.01)  # "$47,000 or above": floor 46,999.99
            poly = by_strike.get(strike)
            if not poly:
                continue
            pairs.append(Pair(
                symbol=f"BTC ≥ ${strike:,} {label}", group=BTC_GROUP, kind=label,
                title=f"Bitcoin at or above ${strike:,} at {label}", kalshi_series=BTC_SERIES,
                kalshi_ticker=market["ticker"], polymarket_market=poly["slug"],
                polymarket_is_yes=str(long_side(poly).get("description", "Yes")).lower() == "yes",
                volume=number(market.get("volume_fp")) or 0, start=close.isoformat(),
                links=(("Kalshi", f"https://kalshi.com/markets/{BTC_SERIES.lower()}/m/{event['event_ticker'].lower()}"),
                       ("Polymarket", f"https://polymarket.us/event/{poly_event.get('slug', '')}")),
                kalshi_rate=rate))
    try:
        pairs += await btc_15m_pairs(client)
    except (httpx.HTTPError, KeyError, ValueError):
        pass  # the hourly ones still
    return pairs
