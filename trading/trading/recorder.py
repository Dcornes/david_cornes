"""The recorder tab: games and Bitcoin's markets whose order books are saved to book_history
(trading/book_history.py), for backtesting. The tab lists the events coming up in the next
UPCOMING_HOURS (and those under way) by instrument group, each with a Record button (upcoming).

- A game: its Kalshi event and Polymarket US game. Its winner markets (each team's, and the draw in
  soccer) are recorded from its start (or the time given) until the game is over (its markets leave
  the app) or it's stopped.
- Bitcoin: an instrument group (btc_15m, btc_hourly, btc_daily). Each of its markets still to settle
  is recorded, market after market, until it's stopped.

A recording only finds markets the app lists (the games on show, soccer's, Bitcoin's).

Automatic: each game of the instrument groups ticked (recording_auto) is recorded on its own from
AUTO_LEAD_MINUTES before its start, once, as if its Record button had been pressed. A game the server
came up during (a restart) is recorded from then on: part of a game still replays. A game stopped by hand
isn't started again."""

import logging
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from prediction_markets import compare, extras

from app import db
from trading import auto_trader

log = logging.getLogger(__name__)

KINDS = ("game", "btc")
LOAD = "SELECT id, kind, kalshi_id, polymarket_id, label, start_at, created_at, stopped_at, ended_at, auto FROM recordings ORDER BY id"
INSERT = """
    INSERT INTO recordings (kind, kalshi_id, polymarket_id, label, start_at, auto) VALUES (%s, %s, %s, %s, %s, %s)
    RETURNING id, created_at
"""
STOP = "UPDATE recordings SET stopped_at = now() WHERE id = %s AND stopped_at IS NULL AND ended_at IS NULL"
END = "UPDATE recordings SET ended_at = %s WHERE id = %s AND ended_at IS NULL"
SET_START = "UPDATE recordings SET start_at = %s WHERE id = %s AND start_at IS NULL"
COUNTS = "SELECT recording_id, count(*), max(at) FROM book_history WHERE recording_id = ANY(%s) GROUP BY recording_id"
LOAD_AUTO = "SELECT group_name FROM recording_auto"
AUTO_ON = "INSERT INTO recording_auto (group_name) VALUES (%s) ON CONFLICT DO NOTHING"
AUTO_OFF = "DELETE FROM recording_auto WHERE group_name = %s"
AUTO_LEAD_MINUTES = 60  # an automatic game recording starts this long before the game (its pregame book too)
MISSING_MINUTES = 5  # a game whose markets have been gone this long (after its start) is over
LONGEST_GAME_HOURS = 6  # and one this long past its start is over, listed or not (markets stay until settled)
UNKNOWN_START_DAYS = 2  # a game whose start was never seen ends this long after it was added (not by LONGEST_GAME_HOURS)
SHOWN_DAYS = 7  # finished recordings stay on the list this long
UPCOMING_HOURS = 48  # the events listed: starting within this long
UNDER_WAY_HOURS = 4  # and those that started up to this long ago
BTC_GROUPS = ("btc_15m", "btc_hourly", "btc_daily")


@dataclass
class Recording:
    id: int
    kind: str  # "game" or "btc"
    kalshi_id: str | None  # a game's event ticker, or Bitcoin's instrument group (BTC_GROUPS)
    polymarket_id: str | None  # a game's slug
    label: str | None
    start_at: datetime | None  # None: the game's start (a game), or when it was added (Bitcoin)
    created_at: datetime
    stopped_at: datetime | None = None
    ended_at: datetime | None = None
    auto: bool = False  # added by the recorder for a ticked group, not by hand

    def finished(self) -> bool:
        return self.stopped_at is not None or self.ended_at is not None


def kalshi_id(text: str | None, kind: str) -> str | None:
    """A Kalshi event ticker (a game) or series (Bitcoin) from a ticker or a kalshi.com URL."""
    text = (text or "").strip()
    if not text:
        return None
    if "kalshi.com" in text or "/" in text:
        parts = [p for p in re.split(r"[/?#]", text.split("kalshi.com", 1)[-1]) if p]
        if "markets" in parts:
            parts = parts[parts.index("markets") + 1:]
        if not parts:
            raise ValueError("that Kalshi link has no market in it")
        text = parts[0] if kind == "btc" else parts[-1]
    text = text.upper()
    if kind == "btc":
        text = text.split("-")[0]  # a market's ticker: its series
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.\-]*", text):
        raise ValueError(f"{text!r} isn't a Kalshi ticker")
    return text


def polymarket_id(text: str | None) -> str | None:
    """A Polymarket US game's slug from a slug or a polymarket.us URL."""
    text = (text or "").strip()
    if not text:
        return None
    if "/" in text:
        parts = [p for p in re.split(r"[/?#]", text) if p]
        if "event" in parts and parts.index("event") + 1 < len(parts):
            text = parts[parts.index("event") + 1]
        else:
            text = parts[-1]
    text = text.lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9\-]*", text):
        raise ValueError(f"{text!r} isn't a Polymarket game")
    return text


def parse_time(value) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    when = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def market_info(pair, recording_id: int) -> dict:
    return {"kalshi_ticker": pair.kalshi_ticker, "symbol": pair.symbol, "polymarket_market": pair.polymarket_market,
            "polymarket_is_yes": pair.polymarket_is_yes, "group": pair.group, "kind": pair.kind, "title": pair.title,
            "start": pair.start, "recording_id": recording_id}


def by_group(source) -> dict[str, list]:
    """The listed pairs by group: looked through once a refresh, not once per recording."""
    groups: dict[str, list] = {}
    for pair in list(source.known_pairs.values()):
        groups.setdefault(pair.group, []).append(pair)
    return groups


def find(source, recording: Recording, now: datetime, groups: dict[str, list] | None = None) -> tuple[list[tuple[dict, object]], str | None, str | None]:
    """A recording's markets the app lists now: ([(market info, the Pair to stream, or None when it
    streams anyway)], its start (ISO) or None, a label) ."""
    found: list[tuple[dict, object]] = []
    start = label = None
    groups = by_group(source) if groups is None else groups
    if recording.kind == "btc":
        for pair in groups.get(extras.BTC_GROUP, []):
            if pair.group != extras.BTC_GROUP or auto_trader.instrument_group({"group": pair.group, "kind": pair.kind}) != recording.kalshi_id:
                continue
            settles = parse_time(pair.start) if pair.start else None
            if settles is not None and settles < now:
                continue  # settled
            found.append((market_info(pair, recording.id), pair))
        return found, None, auto_trader.INSTRUMENT_GROUPS.get(recording.kalshi_id, recording.kalshi_id)
    event, slug = recording.kalshi_id, recording.polymarket_id
    for m in list(source.matchups):
        k, p = m.kalshi, m.polymarket
        if (event and k.event_ticker == event) or (not event and slug and p.slug == slug):
            symbol = compare.symbol(m)
            found.append(({"kalshi_ticker": k.tickers.get(k.away), "symbol": symbol, "polymarket_market": p.market,
                           "polymarket_is_yes": p.long == k.away, "group": k.event_ticker, "kind": "Winner",
                           "title": k.title, "start": getattr(p, "start", None), "recording_id": recording.id}, None))
            start, label, event = getattr(p, "start", None), k.title, k.event_ticker
    for pair in (groups.get(event, []) if event else []) + groups.get(extras.SOCCER_GROUP, []):
        mine = (pair.kind == "Winner" and event and pair.group == event) or (
            pair.group == extras.SOCCER_GROUP and (
                (event and pair.kalshi_ticker.startswith(event + "-"))
                or (slug and any(slug in url for _, url in pair.links))))
        if mine and not getattr(pair, "expired", False) and pair.symbol not in {f[0]["symbol"] for f in found}:
            found.append((market_info(pair, recording.id), pair))
            start = start or pair.start
            label = label or pair.kind if pair.group == extras.SOCCER_GROUP else label or pair.title
    return found, start, label


class Recorder:
    def __init__(self, enabled=lambda: db.engine() is not None) -> None:
        self.enabled = enabled
        self.recordings: dict[int, Recording] = {}
        self.seen: set[int] = set()  # recordings whose markets were found this run (a game whose markets go is over)
        self.status: dict[int, str] = {}  # recording id -> what it's doing, as last worked out
        self.markets: dict[str, dict] = {}  # symbol -> market info (with recording_id), recording now
        self.to_stream: list = []  # their Pairs that stream only if watched
        self.found_at: dict[int, datetime] = {}  # recording id -> when its markets were last listed
        self.auto: set[str] = set()  # the instrument groups whose games are recorded automatically
        self.adding: set[tuple[str, str | None]] = set()  # automatic recordings being saved now

    def load(self) -> None:
        if not self.enabled():
            return
        with db.pooled_connection() as connection:
            rows = connection.execute(LOAD).fetchall()
            auto = connection.execute(LOAD_AUTO).fetchall()
        self.recordings = {r[0]: Recording(*r) for r in rows}
        self.auto = {r[0] for r in auto}

    def set_auto(self, group: str, on: bool) -> None:
        """Record every game of an instrument group automatically, or stop doing so (raises ValueError).
        Turning it off leaves the recordings under way going."""
        if group not in auto_trader.INSTRUMENT_GROUPS or group in BTC_GROUPS:
            raise ValueError(f"{group!r} isn't a group of games")
        with db.pooled_connection() as connection:
            connection.execute(AUTO_ON if on else AUTO_OFF, (group,))
        (self.auto.add if on else self.auto.discard)(group)

    def auto_groups(self) -> list[dict]:
        """The groups of games, each with whether its games are recorded automatically (the tab's switches)."""
        return [{"group": g, "name": name, "on": g in self.auto}
                for g, name in auto_trader.INSTRUMENT_GROUPS.items() if g not in BTC_GROUPS]

    def due(self, source, now: datetime | None = None) -> list[dict]:
        """The games of the ticked groups to record automatically now: starting within AUTO_LEAD_MINUTES
        (or under way) and never recorded before (one stopped by hand stays stopped)."""
        if not self.auto:
            return []
        now = now or datetime.now(timezone.utc)
        had = {(r.kind, r.kalshi_id) for r in list(self.recordings.values())} | {
            (r.kind, r.polymarket_id) for r in list(self.recordings.values()) if r.polymarket_id}
        due = []
        for e in self.upcoming(source, now):
            start = parse_time(e["start"]) if e["start"] else None
            key = ("game", e["kalshi"])
            if (e["kind"] != "game" or e["group"] not in self.auto or start is None
                    or now < start - timedelta(minutes=AUTO_LEAD_MINUTES) or now - start >= timedelta(hours=LONGEST_GAME_HOURS)
                    or key in had or key in self.adding or (e["polymarket"] and ("game", e["polymarket"]) in had)):
                continue
            due.append(e)
        return due

    def add_due(self, events: list[dict]) -> None:
        """Save the automatic recordings due() found (in a thread: it writes to the database)."""
        for e in events:
            key = ("game", e["kalshi"])
            try:
                start = parse_time(e["start"]) - timedelta(minutes=AUTO_LEAD_MINUTES)
                self.add("game", e["kalshi"], e["polymarket"], start, label=e["title"], auto=True)
                log.info("Recording %s automatically from %s", e["title"], start.isoformat())
            except Exception:
                log.exception("Couldn't record %s automatically", e.get("title"))
            finally:
                self.adding.discard(key)

    def add(self, kind: str, kalshi: str | None, polymarket: str | None, start_at=None, source=None,
            label: str | None = None, auto: bool = False) -> Recording:
        """Check and save a new recording (raises ValueError)."""
        if kind not in KINDS:
            raise ValueError(f"the kind must be one of {', '.join(KINDS)}")
        if kind == "btc":
            event, slug = (kalshi or "").strip(), None
            if event not in BTC_GROUPS:
                raise ValueError(f"a Bitcoin recording is one of {', '.join(BTC_GROUPS)}")
        else:
            event, slug = kalshi_id(kalshi, kind), polymarket_id(polymarket)
        for recording in list(self.recordings.values()):  # already being recorded: that one
            if not recording.finished() and recording.kind == kind and recording.kalshi_id == event and (event or recording.polymarket_id == slug):
                return recording
        if kind == "game" and not (event or slug):
            raise ValueError("give the game's Kalshi event or Polymarket game (or both)")
        start = parse_time(start_at)
        if source is not None and kind == "game":
            probe = Recording(0, kind, event, slug, None, None, datetime.now(timezone.utc))
            found, _, label = find(source, probe, datetime.now(timezone.utc))
            if event and slug:
                for m in source.matchups:
                    if m.kalshi.event_ticker == event and m.polymarket.slug != slug:
                        raise ValueError(f"the Kalshi game is {m.polymarket.slug} on Polymarket, not {slug}")
        with db.pooled_connection() as connection:
            new_id, created = connection.execute(INSERT, (kind, event, slug, label, start, auto)).fetchone()
        recording = Recording(new_id, kind, event, slug, label, start, created, auto=auto)
        self.recordings[new_id] = recording
        return recording

    def stop(self, recording_id: int) -> Recording:
        recording = self.recordings.get(recording_id)
        if recording is None:
            raise KeyError(recording_id)
        if not recording.finished():
            with db.pooled_connection() as connection:
                connection.execute(STOP, (recording_id,))
            recording.stopped_at = datetime.now(timezone.utc)
        return recording

    def refresh(self, source, now: datetime | None = None) -> None:
        """Work out what each recording records now (markets, to_stream, status). A game whose
        markets were listed and have been gone MISSING_MINUTES (after its start), or that's
        LONGEST_GAME_HOURS past its start, is over: it ends (so too after a restart that missed its end)."""
        now = now or datetime.now(timezone.utc)
        markets: dict[str, dict] = {}
        to_stream: list = []
        groups = by_group(source)
        for recording in list(self.recordings.values()):
            if recording.finished():
                self.status[recording.id] = "stopped" if recording.stopped_at else "done"
                continue
            found, start, label = find(source, recording, now, groups)
            if label and not recording.label:
                recording.label = label
            known = recording.start_at or (parse_time(start) if start else None)
            if recording.kind == "game" and recording.start_at is None and known is not None:
                recording.start_at = known  # the game's start: kept, so a restart (its markets not listed yet) knows it
                self._save(SET_START, (known, recording.id))
            begins = known or recording.created_at
            if found:
                self.found_at[recording.id] = now
            gone = (recording.id in self.seen and not found
                    and now - self.found_at.get(recording.id, now) >= timedelta(minutes=MISSING_MINUTES))
            # a game's start unknown (its markets not listed yet, as just after a restart): the time it was added
            # isn't its start, so it isn't over by LONGEST_GAME_HOURS (2026-12-14: tonight's games ended at a
            # restart, 6 hours after they were added, with nothing recorded)
            too_long = (now - known >= timedelta(hours=LONGEST_GAME_HOURS) if known is not None
                        else now - recording.created_at >= timedelta(days=UNKNOWN_START_DAYS))
            if recording.kind == "game" and now >= begins and (gone or too_long):
                recording.ended_at = now
                self._save(END, (now, recording.id))
                self.status[recording.id] = "done"
                continue
            if not found:
                if recording.id in self.seen:
                    self.status[recording.id] = "markets gone for now"
                else:
                    self.status[recording.id] = "not found yet" if recording.kind == "game" else "waiting for its next market"
                continue
            self.seen.add(recording.id)
            if now < begins:
                self.status[recording.id] = f"starts {begins.isoformat()}"
                continue
            self.status[recording.id] = "recording"
            for info, pair in found:
                markets.setdefault(info["symbol"], info)
                if pair is not None:
                    to_stream.append(pair)
        self.markets, self.to_stream = markets, to_stream

    def _save(self, sql: str, values: tuple) -> None:
        """Save a change to a recording, off the event loop when there is one."""
        def save() -> None:
            if not self.enabled():
                return
            try:
                with db.pooled_connection() as connection:
                    connection.execute(sql, values)
            except Exception:
                log.exception("Couldn't save a change to recording %s", values[-1])
        try:
            import asyncio
            asyncio.get_running_loop().run_in_executor(None, save)
        except RuntimeError:
            save()

    def upcoming(self, source, now: datetime | None = None) -> list[dict]:
        """The events the recorder tab offers: games starting within UPCOMING_HOURS (or under way up to
        UNDER_WAY_HOURS), soccer's included, by instrument group and start, and each Bitcoin group
        listed (recorded market after market). Each with the unfinished recording of it, if any."""
        now = now or datetime.now(timezone.utc)
        early, late = now - timedelta(hours=UNDER_WAY_HOURS), now + timedelta(hours=UPCOMING_HOURS)
        active = {(r.kind, r.kalshi_id): r for r in list(self.recordings.values()) if not r.finished()}
        events: dict[tuple[str, str], dict] = {}

        def offer(kind: str, group: str | None, event: str, slug: str | None, title: str, start: str | None) -> None:
            when = parse_time(start) if start else None
            if group is None or (kind == "game" and (when is None or not early <= when <= late)):
                return
            mine = active.get((kind, event))
            events.setdefault((kind, event), {
                "kind": kind, "group": group, "group_name": auto_trader.INSTRUMENT_GROUPS.get(group, group),
                "kalshi": event, "polymarket": slug, "title": title, "start": start,
                "recording": None if mine is None else {"id": mine.id, "status": self.status.get(mine.id, "starting"), "auto": mine.auto}})

        for m in list(source.matchups):
            k, p = m.kalshi, m.polymarket
            offer("game", auto_trader.instrument_group({"group": k.event_ticker}), k.event_ticker, p.slug, k.title,
                  getattr(p, "start", None))
        for pair in list(source.known_pairs.values()):
            if pair.group == extras.SOCCER_GROUP and not getattr(pair, "expired", False):
                url = next((u for name, u in pair.links if name == "Polymarket"), "")
                offer("game", "soccer", pair.kalshi_ticker.rsplit("-", 1)[0], polymarket_id(url) if url else None,
                      pair.kind, pair.start)
            elif pair.group == extras.BTC_GROUP:
                group = auto_trader.instrument_group({"group": pair.group, "kind": pair.kind})
                offer("btc", group, group, None, f"{auto_trader.INSTRUMENT_GROUPS[group]}: every market, one after another", None)
        order = list(auto_trader.INSTRUMENT_GROUPS)
        return sorted(events.values(), key=lambda e: (order.index(e["group"]) if e["group"] in order else 99, e["start"] or "", e["title"]))

    def state(self, counts: dict[int, tuple] | None = None, now: datetime | None = None) -> list[dict]:
        """The recorder tab's list: recordings not finished, and finished ones from the last SHOWN_DAYS."""
        now = now or datetime.now(timezone.utc)
        counts = counts or {}
        shown = []
        for r in sorted(list(self.recordings.values()), key=lambda r: r.id, reverse=True):
            done = r.stopped_at or r.ended_at
            if done is not None and (now - done).days >= SHOWN_DAYS:
                continue
            rows, last = counts.get(r.id, (0, None))
            shown.append({"id": r.id, "kind": r.kind, "kalshi_id": r.kalshi_id, "polymarket_id": r.polymarket_id,
                          "label": r.label, "start_at": r.start_at.isoformat() if r.start_at else None,
                          "created_at": r.created_at.isoformat(), "stopped_at": r.stopped_at.isoformat() if r.stopped_at else None,
                          "ended_at": r.ended_at.isoformat() if r.ended_at else None,
                          "status": "ended, nothing recorded" if r.ended_at and not rows else self.status.get(r.id, "starting"),
                          "rows": rows, "auto": r.auto,
                          "last_at": last.isoformat() if last else None,
                          "markets": sorted(m["symbol"] for m in self.markets.values() if m.get("recording_id") == r.id)})
        return shown

    def counts(self) -> dict[int, tuple]:
        ids = [r.id for r in list(self.recordings.values())]
        if not ids or not self.enabled():
            return {}
        with db.pooled_connection() as connection:
            return {row[0]: (row[1], row[2]) for row in connection.execute(COUNTS, (ids,)).fetchall()}


RECORDER = Recorder()
