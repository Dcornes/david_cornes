"""The recorder tab (trading/recorder.py): which markets a recording records and when, and the events offered."""

import dataclasses
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from prediction_markets import extras

from trading import recorder

NOW = datetime(2026, 12, 13, 20, 0, tzinfo=timezone.utc)
BASE = extras.Pair(symbol="", group=extras.SOCCER_GROUP, kind="Premier League · Crystal Palace vs Manchester United", title="",
                   kalshi_series="KXEPLGAME", kalshi_ticker="", polymarket_market="", polymarket_is_yes=True, volume=0,
                   start="2026-12-13T19:00:00Z", links=(("Kalshi", "https://kalshi.com/x"), ("Polymarket", "https://polymarket.us/event/epl-cry-mun-2026-12-13")))


def source() -> SimpleNamespace:
    game = SimpleNamespace(
        kalshi=SimpleNamespace(event_ticker="KXNFLGAME-26DEC14CLENYG", tickers={"CLE": "KXNFLGAME-26DEC14CLENYG-CLE", "NYG": "KXNFLGAME-26DEC14CLENYG-NYG"},
                               away="CLE", home="NYG", title="Browns at Giants"),
        polymarket=SimpleNamespace(slug="nfl-cle-nyg-2026-12-14", market="aec-nfl-cle-nyg-2026-12-14", long="CLE",
                                   names={"CLE": "Browns", "NYG": "Giants"}, start="2026-12-14T18:00:00Z"))
    pairs = [dataclasses.replace(BASE, symbol="Giants win", group="KXNFLGAME-26DEC14CLENYG", kind="Winner", kalshi_ticker="KXNFLGAME-26DEC14CLENYG-NYG",
                                 start="2026-12-14T18:00:00Z"),
             dataclasses.replace(BASE, symbol="CRY-MUN Crystal Palace win", kalshi_ticker="KXEPLGAME-26DEC13CRYMUN-CRY"),
             dataclasses.replace(BASE, symbol="CRY-MUN Draw", kalshi_ticker="KXEPLGAME-26DEC13CRYMUN-TIE"),
             dataclasses.replace(BASE, symbol="Next week", kalshi_ticker="KXEPLGAME-26DEC20ARSCHE-ARS", start="2026-12-20T15:00:00Z",
                                 links=(("Polymarket", "https://polymarket.us/event/epl-ars-che-2026-12-20"),)),
             dataclasses.replace(BASE, symbol="BTC up 15m 3:15PM", group=extras.BTC_GROUP, kind="15 min · 3:15PM ET Dec 13",
                                 kalshi_series="KXBTC15M", kalshi_ticker="KXBTC15M-26DEC131515-15", start="2026-12-13T20:15:00Z"),
             dataclasses.replace(BASE, symbol="BTC up 15m 3PM", group=extras.BTC_GROUP, kind="15 min · 3PM ET Dec 13",
                                 kalshi_series="KXBTC15M", kalshi_ticker="KXBTC15M-26DEC131500-00", start="2026-12-13T19:59:00Z"),
             dataclasses.replace(BASE, symbol="BTC ≥ $90,000 4PM", group=extras.BTC_GROUP, kind="4PM ET Dec 13",
                                 kalshi_series="KXBTCD", kalshi_ticker="KXBTCD-26DEC1316-T90000", start="2026-12-13T21:00:00Z")]
    return SimpleNamespace(matchups=[game], known_pairs={p.symbol: p for p in pairs})


def recording(kind, kalshi, polymarket=None, start=None, id=1) -> recorder.Recording:
    return recorder.Recording(id, kind, kalshi, polymarket, None, start, NOW)


def test_ids_come_from_tickers_slugs_or_links() -> None:
    assert recorder.kalshi_id("https://kalshi.com/markets/kxnflgame/cleveland-vs-new-york-g/kxnflgame-26dec14clenyg", "game") == "KXNFLGAME-26DEC14CLENYG"
    assert recorder.kalshi_id(" kxnflgame-26dec14clenyg ", "game") == "KXNFLGAME-26DEC14CLENYG"
    assert recorder.polymarket_id("https://polymarket.us/event/nfl-cle-nyg-2026-12-14?x=1") == "nfl-cle-nyg-2026-12-14"
    with pytest.raises(ValueError):
        recorder.kalshi_id("not a ticker!", "game")


def test_a_game_records_both_teams_winners_and_soccer_its_three_from_their_start() -> None:
    src = source()
    found, start, label = recorder.find(src, recording("game", "KXNFLGAME-26DEC14CLENYG"), NOW)
    assert [f[0]["symbol"] for f in found] == ["Browns win", "Giants win"] and start == "2026-12-14T18:00:00Z"
    assert found[0][1] is None and found[1][1].symbol == "Giants win"  # the shown team streams anyway; the other is watched
    found, _, label = recorder.find(src, recording("game", None, "epl-cry-mun-2026-12-13"), NOW)  # by Polymarket's game alone
    assert [f[0]["symbol"] for f in found] == ["CRY-MUN Crystal Palace win", "CRY-MUN Draw"] and label.startswith("Premier League")
    rec = recorder.Recorder(enabled=lambda: False)
    rec.recordings = {1: recording("game", "KXNFLGAME-26DEC14CLENYG"), 2: recording("game", "KXEPLGAME-26DEC13CRYMUN", id=2)}
    rec.refresh(src, NOW)
    assert rec.status[1].startswith("starts 2026-12-14") and rec.status[2] == "recording"
    assert set(rec.markets) == {"CRY-MUN Crystal Palace win", "CRY-MUN Draw"} and rec.markets["CRY-MUN Draw"]["recording_id"] == 2
    src.known_pairs = {k: v for k, v in src.known_pairs.items() if not k.startswith("CRY-MUN")}  # the game's over: gone from the app
    rec.refresh(src, NOW + timedelta(minutes=1))
    assert rec.status[2] == "markets gone for now" and rec.recordings[2].ended_at is None  # a blip in the listings, maybe
    later = NOW + timedelta(minutes=recorder.MISSING_MINUTES)
    rec.refresh(src, later)
    assert rec.status[2] == "done" and rec.recordings[2].ended_at == later and rec.markets == {}


def test_a_game_long_past_its_start_ends_even_if_its_end_was_missed() -> None:
    rec = recorder.Recorder(enabled=lambda: False)
    rec.recordings = {2: recording("game", "KXEPLGAME-26DEC13CRYMUN", id=2)}
    rec.refresh(source(), NOW)
    assert rec.recordings[2].start_at == datetime(2026, 12, 13, 19, 0, tzinfo=timezone.utc)  # its start, seen once: kept
    restarted = recorder.Recorder(enabled=lambda: False)  # a restart after the game: its markets never seen this run
    restarted.recordings = rec.recordings
    src = source()
    src.known_pairs = {k: v for k, v in src.known_pairs.items() if not k.startswith("CRY-MUN")}
    restarted.refresh(src, NOW)
    assert restarted.status[2] == "not found yet"
    restarted.refresh(src, NOW + timedelta(hours=recorder.LONGEST_GAME_HOURS))  # 19:00 start + 6 h, and more
    assert restarted.status[2] == "done"


def test_a_game_whose_start_isnt_known_yet_isnt_ended_by_when_it_was_added() -> None:
    """2026-12-14: games added in the morning ended at an evening restart (their markets not listed yet), 6
    hours after they were added, before they'd started: nothing recorded."""
    rec = recorder.Recorder(enabled=lambda: False)
    rec.recordings = {1: recording("game", "KXNBAGAME-26DEC14NYKHOU")}  # not listed (yet)
    rec.refresh(source(), NOW + timedelta(hours=recorder.LONGEST_GAME_HOURS + 1))
    assert rec.status[1] == "not found yet" and rec.recordings[1].ended_at is None
    rec.refresh(source(), NOW + timedelta(days=recorder.UNKNOWN_START_DAYS))  # never seen in 2 days: over
    assert rec.recordings[1].ended_at is not None
    shown = rec.state({}, NOW + timedelta(days=recorder.UNKNOWN_START_DAYS))
    assert shown[0]["status"] == "ended, nothing recorded"  # not "done": no rows were saved


def test_the_ticked_groups_games_are_recorded_from_a_little_before_their_start_once() -> None:
    rec = recorder.Recorder(enabled=lambda: False)
    rec.auto = {"football"}
    src = source()
    assert rec.due(src, NOW) == []  # Browns at Giants is tomorrow
    assert rec.due(src, datetime(2026, 12, 14, 16, 55, tzinfo=timezone.utc)) == []  # 65 minutes before: not yet
    soon = datetime(2026, 12, 14, 17, 10, tzinfo=timezone.utc)  # 50 minutes before
    assert [e["kalshi"] for e in rec.due(src, soon)] == ["KXNFLGAME-26DEC14CLENYG"]
    rec.auto = {"football", "soccer"}  # soccer's game is under way (a restart): the rest of it
    assert {e["kalshi"] for e in rec.due(src, NOW)} == {"KXEPLGAME-26DEC13CRYMUN"}
    saved = []
    rec.add = lambda *args, **kw: saved.append((args, kw))
    rec.add_due(rec.due(src, soon))
    (args, kw), = saved
    assert args[:3] == ("game", "KXNFLGAME-26DEC14CLENYG", "nfl-cle-nyg-2026-12-14") and kw == {"label": "Browns at Giants", "auto": True}
    assert args[3] == datetime(2026, 12, 14, 17, 0, tzinfo=timezone.utc)  # an hour before its start
    stopped = recording("game", "KXNFLGAME-26DEC14CLENYG", id=3)
    stopped.stopped_at = NOW
    rec.recordings = {3: stopped}  # stopped by hand: not started again
    assert rec.due(src, soon) == []
    rec.recordings = {}
    rec.adding = {("game", "KXNFLGAME-26DEC14CLENYG")}  # being saved now
    assert rec.due(src, soon) == []


def test_only_groups_of_games_can_be_recorded_automatically() -> None:
    rec = recorder.Recorder(enabled=lambda: False)
    for group in ("btc_15m", "nope"):
        with pytest.raises(ValueError):
            rec.set_auto(group, True)


def test_bitcoin_records_its_groups_markets_one_after_another_until_stopped() -> None:
    rec = recorder.Recorder(enabled=lambda: False)
    rec.recordings = {1: recording("btc", "btc_15m")}
    rec.refresh(source(), NOW)
    assert list(rec.markets) == ["BTC up 15m 3:15PM"] and rec.status[1] == "recording"  # not the settled one, nor hourly
    assert [p.symbol for p in rec.to_stream] == ["BTC up 15m 3:15PM"]
    rec.recordings[1].stopped_at = NOW
    rec.refresh(source(), NOW)
    assert rec.markets == {} and rec.status[1] == "stopped"


def test_the_tab_offers_the_next_two_days_events_by_group_with_their_recordings() -> None:
    rec = recorder.Recorder(enabled=lambda: False)
    rec.recordings = {7: recording("game", "KXEPLGAME-26DEC13CRYMUN", id=7)}
    rec.status[7] = "recording"
    events = rec.upcoming(source(), NOW)
    assert [(e["group"], e["kalshi"]) for e in events] == [
        ("football", "KXNFLGAME-26DEC14CLENYG"), ("soccer", "KXEPLGAME-26DEC13CRYMUN"),
        ("btc_hourly", "btc_hourly"), ("btc_15m", "btc_15m")]  # next week's game isn't
    assert events[0]["polymarket"] == "nfl-cle-nyg-2026-12-14" and events[1]["polymarket"] == "epl-cry-mun-2026-12-13"
    assert events[1]["recording"] == {"id": 7, "status": "recording", "auto": False} and events[0]["recording"] is None
