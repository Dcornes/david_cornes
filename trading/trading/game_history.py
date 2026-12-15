"""Recorded games' live state, saved beside their books (trading/book_history.py) for backtests: the
score, period and clock, who has the ball, and for football the down, distance, yard line and whether
the team with the ball is in the red zone (inside the other team's 20), each time any of it changes.

From Kalshi's live data (the same as the trading screen's scores, trading/game_scores.py): each event
(winner, spread, total...) belongs to a game "milestone", and GET /live_data/batch reads them all in
one request. Read every LIVE_SECONDS while a recorded game is on, every IDLE_SECONDS before it starts;
on a thread of its own (it never holds up the trading loop), only while a game's markets are being
recorded, stopping a few minutes after the last. Kept local, like the books (Kalshi's API terms: see
the kalshi-api-terms note). GAME_HISTORY=off turns it off.
"""

import logging
import os
import threading
import time
from datetime import datetime, timezone

import httpx
from prediction_markets import kalshi
from psycopg.types.json import Jsonb

from trading import book_history

log = logging.getLogger(__name__)

LIVE_SECONDS = 2.5  # between reads while a recorded game is on
IDLE_SECONDS = 30.0  # while every recorded game is still to start (or over)
FORGET_SECONDS = 300.0  # an event none of whose markets was recorded this long is dropped; none left: stop
RED_ZONE_YARDS = 20
SPORTS = {"football_game": "football", "basketball_game": "basketball", "hockey_match": "hockey",
          "soccer_tournament_multi_leg": "soccer", "soccer_match": "soccer", "soccer_game": "soccer"}
DONE = ("closed", "complete", "completed", "final")


def event_of(ticker: str) -> str:
    """A market's Kalshi event: its ticker without the last part (KXNFLSPREAD-26DEC14PITJAC-PIT7 ->
    KXNFLSPREAD-26DEC14PITJAC)."""
    return ticker.rsplit("-", 1)[0]


def is_game(market: dict) -> bool:
    ticker = str(market.get("kalshi_ticker") or "")
    return ticker.startswith("KX") and not ticker.startswith("KXBTC") and "-" in ticker


def number(value) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def when(value) -> datetime | None:
    """Kalshi's time on the data: seconds since 1970, or an ISO time (soccer's)."""
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value, timezone.utc)
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def red_zone(possession: str | None, ball_on: str | None, yardline: int | None) -> bool | None:
    """The team with the ball is inside the other team's 20 (None while that isn't known)."""
    if not possession or not ball_on or yardline is None:
        return None
    return ball_on != possession and yardline <= RED_ZONE_YARDS


def state(sport: str, details: dict, teams: dict[str, str]) -> dict:
    """The columns of a game_history row. `teams`: the milestone's team id -> "away" or "home"."""
    found = {"status": details.get("status") or "", "period": "", "clock": "",
             "away_points": number(details.get("away_points")), "home_points": number(details.get("home_points")),
             "possession": None, "down": None, "distance": None, "yardline": None, "ball_on": None,
             "goal_to_go": None, "red_zone": None, "last_play": "",
             "exchange_at": when(details.get("last_updated_ts"))}
    play = details.get("last_play")
    found["last_play"] = str((play.get("description") if isinstance(play, dict) else play) or "")
    if sport == "football":
        found["period"] = str(details.get("quarter") or "")
        found["clock"] = details.get("clock") or ""
        s = details.get("situation") or {}
        found["possession"] = teams.get(s.get("possession_team_id") or "")
        found["ball_on"] = teams.get(s.get("side_team_id") or "")
        found["down"], found["distance"], found["yardline"] = number(s.get("down")), number(s.get("yfd")), number(s.get("yardline"))
        found["goal_to_go"] = s.get("goal_to_go")
        found["red_zone"] = red_zone(found["possession"], found["ball_on"], found["yardline"])
    elif sport == "soccer":
        found["period"] = str(details.get("half") or "")
        found["clock"] = str(details.get("time") or "")
        found["away_points"] = number(details.get("away_same_game_score"))
        found["home_points"] = number(details.get("home_same_game_score"))
        found["exchange_at"] = when(details.get("genius_message_ts"))
    else:  # basketball, hockey
        found["period"] = str(details.get("period") or "")
        found["clock"] = details.get("period_remaining_time") or ""
        possession = details.get("possession")
        found["possession"] = possession if possession in ("away", "home") else None
    return found


COLUMNS = ("status", "period", "clock", "away_points", "home_points", "possession", "down", "distance", "yardline",
           "ball_on", "goal_to_go", "red_zone", "last_play")


class Games:
    def __init__(self, put=None, clock=time.time, enabled=lambda: os.environ.get("GAME_HISTORY", "").lower() != "off",
                 client: httpx.Client | None = None) -> None:
        self.put = put or book_history.HISTORY._put
        self.clock, self.enabled, self.client = clock, enabled, client
        self.events: dict[str, float] = {}  # recorded event -> when one of its markets was last recorded
        self.milestones: dict[str, dict | None] = {}  # event -> its game's milestone (None: Kalshi has none)
        self.last: dict[str, tuple] = {}  # milestone id -> its state as last kept
        self.live = False  # a recorded game was on at the last read
        self._thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def wanted(self, market: dict) -> None:
        """A market's books were queued (book_history's listeners): keep its game recorded. Cheap: it's
        called for every book row."""
        if not is_game(market) or not self.enabled():
            return
        self.events[event_of(market["kalshi_ticker"])] = self.clock()
        if self._thread is None or not self._thread.is_alive():
            with self.lock:
                if self._thread is None or not self._thread.is_alive():
                    self._thread = threading.Thread(target=self._run, name="game-history", daemon=True)
                    self._thread.start()

    def current(self) -> list[str]:
        """The events still recorded (and forget the rest)."""
        now = self.clock()
        for event, seen in list(self.events.items()):
            if now - seen > FORGET_SECONDS:
                self.events.pop(event, None)
        return list(self.events)

    def find(self, event: str) -> None:
        """Look up an event's game (once): its milestone, and a game_history_events row."""
        response = self.client.get(f"{kalshi.API}/milestones", params={"related_event_ticker": event, "limit": 10})
        response.raise_for_status()
        found = [m for m in response.json().get("milestones") or [] if m.get("type") in SPORTS]
        found.sort(key=lambda m: event not in (m.get("primary_event_tickers") or []))
        milestone = found[0] if found else None
        self.milestones[event] = milestone
        if milestone:
            primary = milestone.get("primary_event_tickers") or []
            self.put("game_event", (event, milestone["id"], SPORTS[milestone["type"]], primary[0] if primary else None))

    def read(self) -> None:
        """Read every recorded game's live data once, and keep what changed."""
        for event in self.current():
            if event not in self.milestones:
                try:
                    self.find(event)
                except (httpx.HTTPError, ValueError) as error:
                    log.warning("Couldn't find %s's game (%s)", event, error.__class__.__name__)
        games = {m["id"]: m for e in self.events if (m := self.milestones.get(e))}
        if not games:
            self.live = False
            return
        response = self.client.get(f"{kalshi.API}/live_data/batch", params=[("milestone_ids", i) for i in games])
        response.raise_for_status()
        self.keep(games, response.json().get("live_datas") or [])

    def keep(self, games: dict[str, dict], entries: list[dict]) -> None:
        live = False
        now = datetime.fromtimestamp(self.clock(), timezone.utc)
        for entry in entries:
            milestone = games.get(entry.get("milestone_id"))
            if not milestone:
                continue
            sport = SPORTS[milestone["type"]]
            details = entry.get("details") or {}
            m = milestone.get("details") or {}
            teams = {m.get("away_team_id") or "-": "away", m.get("home_team_id") or "-": "home"}
            found = state(sport, details, teams)
            live = live or (found["status"] not in DONE and found["status"] != "scheduled" and found["status"] != "")
            key = tuple(found[c] for c in COLUMNS)
            if self.last.get(milestone["id"]) == key:
                continue
            self.last[milestone["id"]] = key
            self.put("game", (milestone["id"], sport, now, found["exchange_at"], *key, Jsonb(details)))
        self.live = live

    def _run(self) -> None:
        self.client = self.client or httpx.Client(timeout=10)
        while self.current() and not book_history.HISTORY.broken:
            try:
                self.read()
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't read the recorded games' live data (%s)", error.__class__.__name__)
            time.sleep(LIVE_SECONDS if self.live else IDLE_SECONDS)
        log.info("Game recording stopped: no game's markets recorded in %.0f s", FORGET_SECONDS)


GAMES = Games()
book_history.HISTORY.listeners.append(GAMES.wanted)
