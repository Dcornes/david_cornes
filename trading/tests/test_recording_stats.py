from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

from trading import recording_stats

NOW = datetime.now(timezone.utc)


class FakeDb:
    """recordings: [(id, kind, kalshi_id, label, going)]; rows: {id: (first, last, count)}; counts the counts."""

    def __init__(self, recordings, rows):
        self.recordings, self.rows, self.counted = recordings, rows, []

    @contextmanager
    def connect(self):
        yield self

    def execute(self, sql, args=None):
        self.result = self.recordings if sql == recording_stats.RECORDINGS else [self.rows.get(args[0], (None, None, 0))]
        if args:
            self.counted.append(args[0])
        return self

    def fetchall(self):
        return self.result

    def fetchone(self):
        return self.result[0]


def test_finished_recordings_are_counted_once_and_kept_across_processes(tmp_path) -> None:
    db = FakeDb([(1, "game", "A", "a", False), (2, "btc", "btc_15m", None, True), (3, "game", "C", "c", False)],
                {1: (NOW - timedelta(hours=3), NOW - timedelta(hours=1), 500), 2: (NOW - timedelta(hours=1), NOW, 40)})
    stats = recording_stats.Stats(tmp_path / "stats.json")
    shown = stats.listed(db.connect, now=0)
    assert [(r["id"], r["rows"], r["in_progress"]) for r in shown] == [(1, 500, False), (2, 40, True)]  # 3 has no rows
    assert sorted(db.counted) == [1, 2, 3]

    db.counted.clear()
    assert stats.listed(db.connect, now=5) is shown and db.counted == []  # fresh: no database at all
    db.rows[2] = (db.rows[2][0], NOW, 41)
    assert [r["rows"] for r in stats.listed(db.connect, now=20)] == [500, 41] and db.counted == [2]  # only the one going

    db.counted.clear()
    another = recording_stats.Stats(tmp_path / "stats.json")  # a search's process, or the server after a restart
    assert [r["rows"] for r in another.listed(db.connect, now=0)] == [500, 41] and db.counted == [2]


def test_a_kept_count_old_enough_to_be_pruned_is_checked_again_hourly(tmp_path) -> None:
    old = NOW - timedelta(days=recording_stats.book_history.KEEP_DAYS + 1)
    db = FakeDb([(1, "game", "A", "a", False)], {1: (old, old + timedelta(hours=2), 500)})
    stats = recording_stats.Stats(tmp_path / "stats.json")
    stats.listed(db.connect, now=0)
    db.rows[1] = (old + timedelta(hours=1), old + timedelta(hours=2), 200)  # the oldest rows pruned
    assert stats.listed(db.connect, now=60)[0]["rows"] == 500  # not yet
    assert stats.listed(db.connect, now=3700)[0]["rows"] == 200
