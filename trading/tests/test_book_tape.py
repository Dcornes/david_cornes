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



def test_history_builds_books_only_when_best_prices_move_or_every_quarter_second():
    from trading import book_history
    clock = [100.0]
    history = book_history.History(enabled=lambda: True, clock=lambda: clock[0])
    top = {"Kalshi": {"bids": [[0.40, 10]], "asks": [[0.42, 5]]}, "Polymarket": {"bids": [[0.39, 3]], "asks": [[0.43, 4]]}}
    assert history.due("T", top)
    assert not history.due("T", {**top, "Kalshi": {"bids": [[0.40, 99]], "asks": [[0.42, 5]]}})  # only a size: wait
    assert history.due("T", {**top, "Kalshi": {"bids": [[0.41, 10]], "asks": [[0.42, 5]]}})  # a best price moved
    clock[0] += book_history.SIZE_SECONDS
    assert history.due("T", {**top, "Kalshi": {"bids": [[0.41, 10]], "asks": [[0.42, 5]]}})  # a quarter second on
    assert not history.due(None, top)
