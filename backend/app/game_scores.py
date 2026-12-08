"""Live scores for the trading screen's games, from Kalshi's own live data (local server only).

Kalshi ties each game to a "milestone" (GET /milestones?related_event_ticker=..., public), with the
game's live data from its sports data provider at GET /live_data/batch?milestone_ids=...: the
score, the period (quarter) and clock, and for football the down, distance and yard line. That
feed has no player stats (passing yards and so on). Polled every few seconds while any game is on
(or about to start), every few minutes otherwise; nothing is saved, and it's only shown on the
local trading screen (Kalshi's API terms: see the kalshi-api-terms note).
"""

import logging
import time
from datetime import datetime, timezone

import httpx
from prediction_markets import kalshi

log = logging.getLogger(__name__)

LIVE_SECONDS = 10  # between reads while a game is on
IDLE_SECONDS = 300  # otherwise
SOON_SECONDS = 15 * 60  # a game this close to its start counts as on
GAME_TYPES = ("football_game", "basketball_game")


def ordinal(n: int) -> str:
    return {1: "1st", 2: "2nd", 3: "3rd"}.get(n, f"{n}th")


def period_label(period: int, kind: str = "quarter") -> str:
    """Q1..Q4, then OT (OT2...) for a quarter-based game."""
    if period <= 0:
        return ""
    if kind == "quarter" and period > 4:
        return "OT" if period == 5 else f"OT{period - 4}"
    return f"Q{period}" if kind == "quarter" else f"P{period}"


async def milestone(client: httpx.AsyncClient, event_ticker: str) -> dict | None:
    """The game's milestone (its id, type and teams), or None if Kalshi has none for it."""
    response = await client.get(f"{kalshi.API}/milestones", params={"related_event_ticker": event_ticker, "limit": 10})
    response.raise_for_status()
    found = [m for m in response.json().get("milestones") or [] if m.get("type") in GAME_TYPES]
    found.sort(key=lambda m: event_ticker not in (m.get("primary_event_tickers") or []))
    return found[0] if found else None


def summary(kind: str, details: dict, teams: dict[str, str]) -> dict:
    """What the screen shows for a game. `teams` is the milestone's team id -> the game's Kalshi
    team code (away and home)."""
    status = details.get("status") or ""
    found = {
        "status": status,  # scheduled, live/inprogress..., closed/complete
        "away_points": details.get("away_points"),
        "home_points": details.get("home_points"),
        "winner": details.get("winner") or "",
        "last_play": "",
        "situation": "",
        "period": "",
        "clock": "",
    }
    if kind == "football_game":
        found["period"] = period_label(int(details.get("quarter") or 0))
        found["clock"] = details.get("clock") or ""
        play = details.get("last_play") or {}
        found["last_play"] = (play.get("description") if isinstance(play, dict) else str(play or "")) or ""
        s = details.get("situation") or {}
        if s.get("down"):
            side = teams.get(s.get("side_team_id") or "", "")
            to_go = "Goal" if s.get("goal_to_go") else s.get("yfd")
            at = f" at {side} {s['yardline']}" if s.get("yardline") is not None else ""
            ball = teams.get(s.get("possession_team_id") or "", "")
            found["situation"] = f"{ball + ' ' if ball else ''}{ordinal(int(s['down']))} & {to_go}{at}"
    else:
        found["period"] = period_label(int(details.get("period") or 0), details.get("period_type") or "quarter")
        found["clock"] = details.get("period_remaining_time") or ""
        found["last_play"] = str(details.get("last_play") or "")
        possession = details.get("possession") or ""
        found["situation"] = f"{teams.get(possession, possession)} ball" if possession else ""
    return found


def is_on(status: str, start: str | None, now: float | None = None) -> bool:
    """Whether to read a game often: it's in progress, or starts within SOON_SECONDS."""
    if status and status not in ("scheduled", "closed", "complete", "completed", "final"):
        return True
    if status == "scheduled" and start:
        try:
            begins = datetime.fromisoformat(start.replace("Z", "+00:00")).timestamp()
        except ValueError:
            return False
        return begins - (now if now is not None else time.time()) < SOON_SECONDS
    return False


class Scores:
    """Each game's milestone, found once, and its latest summary, by symbol."""

    def __init__(self) -> None:
        self.milestones: dict[str, dict | None] = {}  # event ticker -> milestone (None: Kalshi has none)
        self.latest: dict[str, dict] = {}  # symbol -> summary

    async def read(self, client: httpx.AsyncClient, games: list[dict]) -> dict[str, dict]:
        """Read every game's live data. `games` are {symbol, event_ticker, away, home, start}.
        Returns symbol -> summary (games Kalshi has no data for are left out)."""
        for game in games:
            if game["event_ticker"] not in self.milestones:
                try:
                    self.milestones[game["event_ticker"]] = await milestone(client, game["event_ticker"])
                except (httpx.HTTPError, ValueError) as error:
                    log.warning("Couldn't find %s's live data (%s)", game["event_ticker"], error.__class__.__name__)
        wanted = {self.milestones[g["event_ticker"]]["id"]: g for g in games if self.milestones.get(g["event_ticker"])}
        if not wanted:
            self.latest = {}
            return self.latest
        response = await client.get(f"{kalshi.API}/live_data/batch", params=[("milestone_ids", i) for i in wanted])
        response.raise_for_status()
        found = {}
        for entry in response.json().get("live_datas") or []:
            game = wanted.get(entry.get("milestone_id"))
            if not game:
                continue
            m = self.milestones[game["event_ticker"]]
            details_m = m.get("details") or {}
            teams = {details_m.get("away_team_id") or "away": game["away"], details_m.get("home_team_id") or "home": game["home"]}
            found[game["symbol"]] = {
                **summary(entry.get("type") or m.get("type"), entry.get("details") or {}, teams),
                "away": game["away"], "home": game["home"], "start": game.get("start"),
            }
        self.latest = found
        return found

    def any_on(self, games: list[dict]) -> bool:
        return any(is_on(self.latest.get(g["symbol"], {}).get("status", "scheduled"), g.get("start")) for g in games)
