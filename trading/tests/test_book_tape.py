"""The book tape (trading/book_tape.py): what's kept in memory, and what's saved around a trade."""

from datetime import timedelta

import pytest

from trading import book_tape


class Clock:
    def __init__(self) -> None:
        self.now = 1_000.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def tape():
    clock = Clock()
    tape = book_tape.Tape(enabled=lambda: True, clock=clock)
    tape._thread = object()  # no writer thread: the tests read what waits for it
    tape.clock_ = clock
    return tape


def books(kalshi_bid: float) -> dict:
    return {"Kalshi": {"bids": [(kalshi_bid, 10)], "asks": [(round(kalshi_bid + 0.01, 2), "5")]},
            "Polymarket": {"bids": [(0.5, 3.0)], "asks": [(0.52, 7.0)]}}


def test_only_the_books_around_a_trade_are_saved(tape) -> None:
    for i in range(5):  # 0.4 s apart: 1000.0 to 1001.6
        tape.record("Bears win", books(round(0.40 + i / 100, 2)))
        tape.clock_.now += 0.4
    captures, snapshots = tape.take()
    assert captures == [] and snapshots == []  # kept in memory only
    tape.clock_.now = 1001.8
    tape.start("t1", "Bears win", live=True)
    tape.record("Bears win", books(0.50))  # while its hedge is out
    tape.record("Other win", books(0.10))  # another market: not saved
    tape.clock_.now = 1002.5
    tape.end("t1")
    tape.record("Bears win", books(0.60))  # after the hedge answered: not saved
    captures, snapshots = tape.take()
    assert [s[2].obj["bids"][0][0] for s in snapshots] == [0.42, 0.43, 0.44, 0.5]  # from 1000.8 on: a second before
    assert snapshots[0][1].timestamp() == pytest.approx(1000.8)
    assert snapshots[0][2].obj == {"bids": [[0.42, 10.0]], "asks": [[0.43, 5.0]]}  # sizes as numbers
    assert snapshots[0][3].obj == {"bids": [[0.5, 3.0]], "asks": [[0.52, 7.0]]}
    started, ended = captures
    assert started[:3] == ("t1", "Bears win", True) and started[4] is None
    assert ended[3].timestamp() == pytest.approx(1000.8) and ended[4] - ended[3] == timedelta(seconds=1.7)
    assert tape.capturing == {}


def test_memory_keeps_a_few_seconds(tape) -> None:
    for i in range(100):
        tape.record("Bears win", books(0.30 + i / 1000))
        tape.clock_.now += 0.5
    assert len(tape.recent["Bears win"]) == int(book_tape.BUFFER_SECONDS / 0.5) + 1


def test_a_capture_ends_two_seconds_after_the_trade_hedged_or_not(tape) -> None:
    tape.start("t2", "Bears win", live=True)
    tape.clock_.now += book_tape.AFTER_SECONDS + 5  # no change of its books for a while
    tape.record("Bears win", books(0.4))
    captures, snapshots = tape.take()
    assert snapshots == [] and tape.capturing == {}
    assert captures[-1][4].timestamp() == pytest.approx(1000.0 + book_tape.AFTER_SECONDS)  # ended at its window's end


def test_nothing_is_captured_without_a_database_or_a_trade_id(tape) -> None:
    tape.start(None, "Bears win", live=True)
    tape.enabled = lambda: False
    tape.start("t3", "Bears win", live=True)
    assert tape.capturing == {} and tape.take() == ([], [])


def test_only_changes_are_kept_and_a_capture_starts_with_the_books_as_they_stood(tape) -> None:
    tape.record("Bears win", books(0.40))
    tape.clock_.now += 5  # unchanged for 5 s: nothing new to keep
    tape.record("Bears win", books(0.40))
    assert len(tape.recent["Bears win"]) == 1
    tape.start("t4", "Bears win", live=True)
    tape.record("Bears win", books(0.40))  # the same books again: not saved
    tape.record("Bears win", books(0.41))
    _, snapshots = tape.take()
    assert [s[2].obj["bids"][0][0] for s in snapshots] == [0.40, 0.41]
    assert snapshots[0][1].timestamp() == pytest.approx(tape.clock_.now - book_tape.BEFORE_SECONDS)


def test_whole_games_books_are_kept_on_every_change_with_what_each_market_is() -> None:
    from trading import book_history
    clock = [1_000.0]
    history = book_history.History(enabled=lambda: True, clock=lambda: clock[0])
    history._thread = object()  # no writer thread in a test
    market = {"kalshi_ticker": "KXNFLGAME-26DEC13HOUWAS-HOU", "symbol": "Texans win", "polymarket_market": "nfl-hou-was",
              "polymarket_is_yes": True, "group": "KXNFLGAME-26DEC13HOUWAS", "kind": "Winner", "title": "HOU at WAS", "start": None}
    depth = {"Kalshi": {"bids": [(0.5, 10.0)], "asks": [(0.52, 4.0)]}, "Polymarket": {"bids": [(0.49, 3.0)], "asks": []}}
    history.record(market, depth)
    history.record(market, {k: dict(v) for k, v in depth.items()})  # the same books again: nothing
    history.record(market, depth | {"Kalshi": {"bids": [(0.5, 9.0)], "asks": [(0.52, 4.0)]}})  # a best size, at once: not yet
    history.record(market, depth | {"Kalshi": {"bids": [(0.51, 1.0)], "asks": [(0.52, 4.0)]}})  # a best price: at once
    clock[0] += 0.3
    history.record(market, depth | {"Kalshi": {"bids": [(0.51, 2.0)], "asks": [(0.52, 4.0)]}})  # a size, 0.3 s on: kept
    deeper = {"Kalshi": {"bids": [(0.51, 2.0), (0.49, 5.0)], "asks": [(0.52, 4.0)]}}
    clock[0] += 0.3
    history.record(market, depth | deeper)  # only deeper down, 0.3 s on: not yet
    clock[0] += 1.0
    history.record(market, depth | deeper)  # a second on: kept
    history.record_trade(market, "Polymarket", 0.515, 3.0, "sell")
    markets, books, trades = history.take()
    assert trades == [(market["kalshi_ticker"], "Polymarket", trades[0][2], 0.515, 3.0, "sell", market.get("recording_id"))]
    assert markets == [market] and len(books) == 4  # described once, a row per change kept
    assert books[0][0] == market["kalshi_ticker"] and books[0][2].obj == {"bids": [[0.5, 10.0]], "asks": [[0.52, 4.0]]}
    assert books[1][2].obj["bids"] == [[0.51, 1.0]] and books[1][3].obj == {"bids": [[0.49, 3.0]], "asks": []}
    assert books[2][2].obj["bids"] == [[0.51, 2.0]] and books[3][2].obj["bids"] == [[0.51, 2.0], [0.49, 5.0]]
    off = book_history.History(enabled=lambda: False)
    off.record(market, depth)
    off.record_trade(market, "Kalshi", 0.5, 1.0, "buy")
    assert off.take() == ([], [], [])



def test_history_builds_books_only_when_best_prices_move_or_every_size_seconds():
    from trading import book_history
    clock = [100.0]
    history = book_history.History(enabled=lambda: True, clock=lambda: clock[0])
    top = {"Kalshi": {"bids": [[0.40, 10]], "asks": [[0.42, 5]]}, "Polymarket": {"bids": [[0.39, 3]], "asks": [[0.43, 4]]}}
    assert history.due("T", top)
    assert not history.due("T", {**top, "Kalshi": {"bids": [[0.40, 99]], "asks": [[0.42, 5]]}})  # only a size: wait
    assert history.due("T", {**top, "Kalshi": {"bids": [[0.41, 10]], "asks": [[0.42, 5]]}})  # a best price moved
    clock[0] += book_history.SIZE_SECONDS + 1e-6
    assert history.due("T", {**top, "Kalshi": {"bids": [[0.41, 10]], "asks": [[0.42, 5]]}})  # SIZE_SECONDS on
    assert not history.due(None, top)


def test_recorded_books_keep_every_best_size_change_and_both_platforms_own_times():
    from datetime import datetime, timezone

    from prediction_markets.kalshi_ws import YesBook
    from prediction_markets.polymarket_us import MarketBook, TeamBook

    from trading import book_history
    assert book_history.SIZE_SECONDS <= 0.05  # a best size, kept up to 20 times a second
    clock = [1_000.0]
    history = book_history.History(enabled=lambda: True, clock=lambda: clock[0])
    history._thread = object()
    market = {"kalshi_ticker": "KXBTC15M-X", "symbol": "BTC up", "group": "btc_15m"}
    kalshi, poly = YesBook(), MarketBook()
    kalshi.at_ms = 1_797_294_575_803
    poly.at = "2026-12-15T00:29:36.737347717Z"
    books = {"Kalshi": kalshi, "Polymarket": TeamBook(poly, True)}
    depth = {"Kalshi": {"bids": [(0.5, 10.0)], "asks": [(0.52, 4.0)]}}
    history.record(market, depth, books)
    clock[0] += 0.06
    history.record(market, {"Kalshi": {"bids": [(0.5, 9.0)], "asks": [(0.52, 4.0)]}}, books)  # a best size, 60 ms on: kept
    _, rows, _ = history.take()
    assert len(rows) == 2
    assert rows[0][5] == datetime(2026, 12, 15, 0, 29, 35, 803000, tzinfo=timezone.utc)  # Kalshi's ts_ms
    assert rows[0][6] == datetime(2026, 12, 15, 0, 29, 36, 737347, tzinfo=timezone.utc)  # Polymarket's, to the microsecond
    assert book_history.exchange_time(None) is None and book_history.exchange_time(TeamBook(MarketBook(), True)) is None


def test_bitcoins_spot_is_recorded_while_its_markets_are_and_each_price_move_kept():
    from trading import spot_history
    clock, rows, started = [500.0], [], []
    spot = spot_history.Spot(put=rows.append, clock=lambda: clock[0], enabled=lambda: True)
    spot._run = lambda: started.append(clock[0])  # no feed in a test
    spot.wanted({"group": "KXNFLGAME-X", "kalshi_ticker": "KXNFLGAME-X-HOU"})
    assert not started  # not a Bitcoin market
    assert spot_history.is_bitcoin({"group": "BTC"}) and spot_history.is_bitcoin({"kalshi_ticker": "KXBTCD-26DEC1420-T41799.99"})
    spot.wanted({"group": "BTC", "kalshi_ticker": "KXBTC15M-X"})
    spot._thread.join(1)
    assert started and not spot.idle()
    tick = lambda price, bid: {"type": "ticker", "product_id": "BTC-USD", "price": price, "best_bid": bid, "best_ask": "42001.00",
                               "time": "2026-12-15T00:29:36.123456Z"}  # noqa: E731
    spot.take(tick("42000.50", "42000.00"))
    spot.take(tick("42000.50", "42000.10"))  # the same price at once: not kept
    clock[0] += 0.05
    spot.take(tick("42001.00", "42000.20"))  # it moved: kept
    clock[0] += spot_history.SPOT_SECONDS
    spot.take(tick("42001.00", "42000.30"))  # the same price, SPOT_SECONDS on: kept
    spot.take({"type": "subscriptions"})
    assert [(r[4], r[5]) for r in rows] == [(42000.5, 42000.0), (42001.0, 42000.2), (42001.0, 42000.3)]
    assert rows[0][:2] == ("coinbase", "BTC-USD") and rows[0][3].microsecond == 123456
    clock[0] += spot_history.IDLE_SECONDS + 1
    assert spot.idle()  # no Bitcoin book recorded in a minute: it stops


def test_recorded_games_keep_each_change_of_their_live_data_with_the_red_zone():
    from datetime import datetime, timezone

    from trading import game_history
    clock, rows = [1_000.0], []
    games = game_history.Games(put=lambda kind, row: rows.append((kind, row)), clock=lambda: clock[0], enabled=lambda: True)
    games._thread = type("Alive", (), {"is_alive": lambda self: True})()  # no reading thread in a test
    games.wanted({"kalshi_ticker": "KXBTC15M-26DEC141830-30"})  # not a game
    games.wanted({"kalshi_ticker": "KXNFLSPREAD-26DEC14PITJAC-PIT7"})
    games.wanted({"kalshi_ticker": "KXNFLGAME-26DEC14PITJAC-PIT"})
    assert games.current() == ["KXNFLSPREAD-26DEC14PITJAC", "KXNFLGAME-26DEC14PITJAC"]
    milestone = {"id": "m1", "type": "football_game", "details": {"away_team_id": "pit", "home_team_id": "jac"}}

    def football(yardline, side, points=0):
        return {"milestone_id": "m1", "details": {
            "status": "inprogress", "quarter": 2, "clock": "4:12", "away_points": points, "home_points": 3,
            "last_updated_ts": 1_797_295_043, "last_play": {"description": "Pass complete"},
            "situation": {"down": 2, "yfd": 6, "yardline": yardline, "side_team_id": side, "possession_team_id": "pit",
                          "goal_to_go": False}}}
    games.keep({"m1": milestone}, [football(35, "pit")])  # PIT ball on its own 35
    games.keep({"m1": milestone}, [football(35, "pit")])  # nothing changed: not kept
    games.keep({"m1": milestone}, [football(18, "jac")])  # at JAC's 18: the red zone
    games.keep({"m1": milestone}, [football(25, "jac", 7)])  # PIT scored (and the ball's elsewhere)
    kept = [row for kind, row in rows if kind == "game"]
    assert len(kept) == 3 and games.live
    columns = dict(zip(("milestone_id", "sport", "at", "exchange_at", *game_history.COLUMNS), kept[0]))
    assert columns["sport"] == "football" and columns["possession"] == "away" and columns["ball_on"] == "away"
    assert columns["down"] == 2 and columns["distance"] == 6 and columns["red_zone"] is False
    assert columns["exchange_at"] == datetime.fromtimestamp(1_797_295_043, timezone.utc)
    assert kept[1][4 + game_history.COLUMNS.index("red_zone")] is True
    assert kept[2][4 + game_history.COLUMNS.index("away_points")] == 7
    clock[0] += game_history.FORGET_SECONDS + 1
    assert games.current() == []  # none of their markets recorded in 5 minutes: dropped


def test_each_sports_live_data_becomes_the_same_columns():
    from trading import game_history
    teams = {"a": "away", "h": "home"}
    hoops = game_history.state("basketball", {"status": "inprogress", "period": 1, "period_remaining_time": "1:14",
                                              "away_points": 20, "home_points": 26, "possession": "home",
                                              "last_play": "BKN turnover."}, teams)
    assert (hoops["period"], hoops["clock"], hoops["possession"], hoops["red_zone"]) == ("1", "1:14", "home", None)
    soccer = game_history.state("soccer", {"status": "inprogress", "half": "2H", "time": "67'", "home_same_game_score": 2,
                                           "away_same_game_score": 1, "genius_message_ts": "2026-12-14T22:00:33.712Z",
                                           "last_play": {"description": "Goal"}}, teams)
    assert (soccer["period"], soccer["clock"], soccer["home_points"], soccer["away_points"]) == ("2H", "67'", 2, 1)
    assert soccer["exchange_at"].microsecond == 712000 and soccer["last_play"] == "Goal"
    assert game_history.red_zone("away", "home", 20) is True and game_history.red_zone("away", "home", 21) is False
    assert game_history.red_zone("away", "away", 5) is False and game_history.red_zone(None, "home", 5) is None
