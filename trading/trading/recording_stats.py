"""Each recording's saved rows (first and last time, how many) without counting all of book_history on
every look: that table holds tens of millions of rows, and the tabs ask every few seconds.

A finished recording (stopped or ended) gets no more rows, so it's counted once and kept, in memory and
in a git-ignored file (searches run in processes of their own read it too). Only recordings still going
are counted again, at most every FRESH_SECONDS, one count at a time however many ask. Pruning deletes rows
older than book_history.KEEP_DAYS, so a kept count whose first row is that old is checked again, hourly."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app import db

from trading import book_history

log = logging.getLogger(__name__)

CACHE_FILE = Path(__file__).resolve().parents[2] / ".cache" / "recording_stats.json"  # git-ignored
FRESH_SECONDS = 10.0  # the counts of recordings still going are this fresh at most
RECHECK_SECONDS = 3600.0  # a kept count old enough to be pruned is counted again this often

RECORDINGS = "SELECT id, kind, kalshi_id, label, (stopped_at IS NULL AND ended_at IS NULL) FROM recordings ORDER BY id"
ONE = "SELECT min(at), max(at), count(*) FROM book_history WHERE recording_id = %s"


class Stats:
    """{id: (first, last, rows, checked)} for finished recordings, plus the last full answer."""

    def __init__(self, path: Path = CACHE_FILE) -> None:
        self.path = path
        self.lock = threading.Lock()
        self.finished: dict[int, tuple] | None = None
        self.answer: list[dict] | None = None
        self.answered = 0.0

    def load(self) -> dict[int, tuple]:
        try:
            raw = json.loads(self.path.read_text())
            return {int(k): (parse(v[0]), parse(v[1]), int(v[2]), float(v[3])) for k, v in raw.items()}
        except FileNotFoundError:
            return {}
        except Exception:
            log.warning("Couldn't read the kept recording counts: counting again", exc_info=True)
            return {}

    def save(self) -> None:
        body = {str(k): [v[0].isoformat() if v[0] else None, v[1].isoformat() if v[1] else None, v[2], v[3]]
                for k, v in (self.finished or {}).items()}
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(f".{os.getpid()}.tmp")
            temporary.write_text(json.dumps(body))
            os.replace(temporary, self.path)
        except OSError:
            log.warning("Couldn't keep the recording counts (they'll be counted again)", exc_info=True)

    def listed(self, connect=None, now: float | None = None) -> list[dict]:
        """[{id, kind, kalshi_id, label, first, last, rows, in_progress}] for recordings with rows, by id."""
        with self.lock:
            now = time.time() if now is None else now
            if self.answer is not None and now - self.answered < FRESH_SECONDS:
                return self.answer
            if self.finished is None:
                self.finished = self.load()
            cutoff = datetime.now(timezone.utc) - timedelta(days=book_history.KEEP_DAYS)
            changed = False
            shown = []
            with (connect or db.pooled_connection)() as connection:
                for rid, kind, kalshi_id, label, going in connection.execute(RECORDINGS).fetchall():
                    kept = None if going else self.finished.get(rid)
                    stale = kept is not None and kept[0] is not None and kept[0] < cutoff and now - kept[3] > RECHECK_SECONDS
                    if kept is None or stale:
                        first, last, rows = connection.execute(ONE, (rid,)).fetchone()
                        kept = (first, last, int(rows), now)
                        if not going:
                            self.finished[rid] = kept
                            changed = True
                    if kept[2]:
                        shown.append({"id": rid, "kind": kind, "kalshi_id": kalshi_id, "label": label, "first": kept[0],
                                      "last": kept[1], "rows": kept[2], "in_progress": bool(going)})
            if changed:
                self.save()
            self.answer, self.answered = shown, now
            return shown


def parse(text: str | None) -> datetime | None:
    return datetime.fromisoformat(text) if text else None


STATS = Stats()


def listed() -> list[dict]:
    return STATS.listed()
