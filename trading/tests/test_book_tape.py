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
    for _ in range(100):
        tape.record("Bears win", books(0.4))
        tape.clock_.now += 0.5
    assert len(tape.recent["Bears win"]) == int(book_tape.BUFFER_SECONDS / 0.5) + 1


def test_a_capture_with_no_hedge_answer_stops_on_its_own(tape) -> None:
    tape.start("t2", "Bears win", live=True)
    tape.clock_.now += book_tape.MAX_SECONDS + 1
    tape.record("Bears win", books(0.4))
    captures, snapshots = tape.take()
    assert snapshots == [] and captures[-1][5] == "no hedge answer in time" and tape.capturing == {}


def test_nothing_is_captured_without_a_database_or_a_trade_id(tape) -> None:
    tape.start(None, "Bears win", live=True)
    tape.enabled = lambda: False
    tape.start("t3", "Bears win", live=True)
    assert tape.capturing == {} and tape.take() == ([], [])
