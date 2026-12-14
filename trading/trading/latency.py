"""Latency measurement for the trading screen: where an order's time goes, measured honestly.

Following the method in the research report (reports/Bucher HFT ideas for arbitrage bot.md): log-binned
histograms rather than averages, percentiles (p50, p90, p99, p99.9) and the worst, and the event loop's
stalls attributed to the code path that was running, not just counted.

- record(metric, ms): one measurement. Metrics used:
  - "tick": handling one new price (publish: paper matching and the auto trader's decision);
  - "tape": then keeping its books (the book tape and the recordings' history);
  - "screens": then sending it to the screens (and the price history);
  - "update": all three, the whole of one new price's work on the event loop;
  - "check": the auto trader's pre-trade check (its decision and the balance checks);
  - "price_to_send": a new price arriving (publish) to its fill made and, if live, its legs
    queued for the order sender;
  - "queue_wait": a live fill queued to the order sender starting on it;
  - "sign:Kalshi" / "sign:Polymarket": signing a live leg's request;
  - "round_trip:Kalshi" / "round_trip:Polymarket": a live leg sent to its platform's answer;
  - "loop_stall": the event loop held up past STALL_MS (see StallWatch);
  - "gc_pause": Python's garbage collector stopping everything for a full (oldest generation) collection.
- StallWatch: a thread that notices when the event loop's heartbeat is late, samples the loop
  thread's stack while it's stuck, and tallies the stalls by code path.
- snapshot(): everything, for GET /api/predictions/trading/latency.

All in memory, since the server started (or reset()). Thread-safe: the order sender's thread records too.
"""

import gc
import importlib.util
import math
import os
import sys
import threading
import time
import traceback
from collections import deque
from pathlib import Path

# Bins: 4 a doubling (each about 19% wider than the last), from 0.01 ms to about 41 s
LOW_MS = 0.01
BINS_PER_DOUBLING = 4
BIN_COUNT = 4 * 22
RECENT = 2000  # raw samples kept per metric, for the percentiles
STALL_MS = 100.0  # the event loop held up this long counts as a stall
BEAT_SECONDS = 0.02  # the heartbeat's period


def our_dirs() -> tuple[str, ...]:
    """trading/ and backend/: frames from our code, for the stall paths."""
    dirs = [Path(__file__).resolve().parent.parent]  # trading/ (this package and its tests)
    server = importlib.util.find_spec("app")  # the website's server, without importing it
    if server and server.origin:
        dirs.append(Path(server.origin).resolve().parent.parent)  # backend/
    return tuple(os.path.normcase(str(d)) for d in dirs)


OUR_DIRS = our_dirs()
PACKAGE_MARK = "prediction_markets"
THIS_FILE = os.path.normcase(str(Path(__file__).resolve()))


def bin_of(ms: float) -> int:
    if ms <= LOW_MS:
        return 0
    return min(BIN_COUNT - 1, int(math.log2(ms / LOW_MS) * BINS_PER_DOUBLING))


def bin_edges(i: int) -> tuple[float, float]:
    return LOW_MS * 2 ** (i / BINS_PER_DOUBLING), LOW_MS * 2 ** ((i + 1) / BINS_PER_DOUBLING)


def percentile(sorted_values: list[float], p: float) -> float | None:
    """The p-th percentile (0-100) by nearest rank, or None without values."""
    if not sorted_values:
        return None
    rank = max(1, math.ceil(p / 100 * len(sorted_values)))
    return sorted_values[min(rank, len(sorted_values)) - 1]


class Metric:
    def __init__(self) -> None:
        self.bins = [0] * BIN_COUNT
        self.count = 0
        self.total = 0.0
        self.worst = 0.0
        self.recent: deque[float] = deque(maxlen=RECENT)

    def add(self, ms: float) -> None:
        self.bins[bin_of(ms)] += 1
        self.count += 1
        self.total += ms
        self.worst = max(self.worst, ms)
        self.recent.append(ms)

    def summary(self) -> dict:
        values = sorted(self.recent)
        used = [i for i, n in enumerate(self.bins) if n]
        bins = []
        if used:
            for i in range(used[0], used[-1] + 1):
                low, high = bin_edges(i)
                bins.append({"low": round(low, 4), "high": round(high, 4), "count": self.bins[i]})
        return {"count": self.count, "worst": round(self.worst, 3),
                "p50": percentile(values, 50), "p90": percentile(values, 90),
                "p99": percentile(values, 99), "p999": percentile(values, 99.9),
                "recent": len(values), "bins": bins}


_lock = threading.Lock()
_metrics: dict[str, Metric] = {}
_started = time.time()


MODES = ("paper", "live")


def record(metric: str, ms: float, mode: str | None = None) -> None:
    """One measurement. mode ("paper" or "live"): an order's step, kept apart for each mode (the tab
    shows the mode the screen is in); None: the whole server's (handling prices, stalls), shown in both."""
    with _lock:
        _take_gc_pauses()
        _metrics.setdefault(f"{mode}/{metric}" if mode else metric, Metric()).add(ms)


# Full garbage collections' pauses (ms), from _gc_callback: taken in under _lock by the next record or snapshot.
# The callback can't take _lock itself: a collection can start inside anything that allocates, including code
# holding _lock (record making a Metric), and the lock isn't re-entrant: the server hung there (2026-12-14).
_gc_pauses: deque[float] = deque()


def _take_gc_pauses() -> None:
    """With _lock held: the pauses noted since, into gc_pause."""
    while _gc_pauses:
        _metrics.setdefault("gc_pause", Metric()).add(_gc_pauses.popleft())


def timed(metric: str, fn, *args, mode: str | None = None, **kwargs):
    """fn(*args, **kwargs), recording how long it took."""
    started = time.perf_counter()
    try:
        return fn(*args, **kwargs)
    finally:
        record(metric, (time.perf_counter() - started) * 1000, mode)


class Timer:
    """with Timer("metric"): ... records how long the block took."""

    def __init__(self, metric: str, mode: str | None = None) -> None:
        self.metric = metric
        self.mode = mode

    def __enter__(self) -> "Timer":
        self.started = time.perf_counter()
        return self

    def __exit__(self, *exc) -> None:
        record(self.metric, (time.perf_counter() - self.started) * 1000, self.mode)


def stack_path(frame, depth: int = 4) -> str:
    """The innermost frames of our own code (trading, backend/app or the prediction_markets package) in a
    stack, outermost first: "broadcaster.py:publish > paper_trading.py:match". Library frames
    are skipped, except the innermost one, which says what it was waiting in (e.g. json.decoder)."""
    frames = traceback.extract_stack(frame)
    def own(name: str) -> bool:
        if name.startswith("<"):  # <frozen runpy>, <string>
            return False
        name = os.path.normcase(os.path.abspath(name))
        return ((name.startswith(OUR_DIRS) or PACKAGE_MARK in name)
                and "site-packages" not in name and name != THIS_FILE)
    ours = [f for f in frames if own(f.filename)]
    parts = [f"{Path(f.filename).name}:{f.name}" for f in ours[-depth:]]
    if frames and frames[-1] not in ours:
        inner = frames[-1]
        parts.append(f"[{Path(inner.filename).stem}.{inner.name}]")
    return " > ".join(parts) or "(no app code on the stack)"


SAMPLE_SECONDS = 0.05  # how often every thread is sampled while the loop is stalled


class StallWatch:
    """Watches an asyncio loop's heartbeat from a thread of its own. When a beat is late by more
    than STALL_MS, it samples the loop thread's stack (what's running instead of the loop) and,
    once the loop is back, records the stall's length against that code path."""

    def __init__(self, stall_ms: float = STALL_MS) -> None:
        self.stall_ms = stall_ms
        self.beat = time.perf_counter()
        self.loop_thread: int | None = None
        self.paths: dict[str, dict] = {}
        self.recent: deque[dict] = deque(maxlen=50)
        # while the loop is stalled, every thread's stack every SAMPLE_SECONDS: "thread: path" -> samples.
        # A loop stuck in select or socket reads is waiting for the GIL, so what the other threads run
        # then is what's holding it up.
        self.threads: dict[str, int] = {}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    async def heartbeat(self) -> None:
        """Run on the event loop: beat every BEAT_SECONDS, and start the watching thread."""
        import asyncio
        self.loop_thread = threading.get_ident()
        self.beat = time.perf_counter()
        if self._thread is None:
            self._thread = threading.Thread(target=self._watch, name="stall-watch", daemon=True)
            self._thread.start()
        try:
            while True:
                await asyncio.sleep(BEAT_SECONDS)
                self.beat = time.perf_counter()
        finally:
            self._stop.set()

    def _watch(self) -> None:
        sampled: str | None = None
        stalled_since: float | None = None
        last_sample = 0.0
        while not self._stop.wait(0.01):
            now = time.perf_counter()
            late_ms = (now - self.beat - BEAT_SECONDS) * 1000
            if late_ms > self.stall_ms:
                if stalled_since is None:
                    stalled_since = self.beat
                    frame = sys._current_frames().get(self.loop_thread)  # the loop thread, stuck
                    sampled = stack_path(frame) if frame is not None else "(loop thread not found)"
                    last_sample = now
                elif now - last_sample >= SAMPLE_SECONDS:
                    last_sample = now
                    self.sample_threads()
            elif stalled_since is not None:
                ms = (self.beat - stalled_since - BEAT_SECONDS) * 1000
                self.note(sampled or "(unknown)", max(ms, self.stall_ms))
                stalled_since, sampled = None, None

    def sample_threads(self) -> None:
        names = {t.ident: t.name for t in threading.enumerate()}
        me = threading.get_ident()
        for ident, frame in sys._current_frames().items():
            if ident == me:
                continue
            name = "event loop" if ident == self.loop_thread else names.get(ident, str(ident))
            key = f"{name}: {stack_path(frame, depth=6)}"
            with _lock:
                self.threads[key] = self.threads.get(key, 0) + 1

    def note(self, path: str, ms: float) -> None:
        record("loop_stall", ms)
        with _lock:
            entry = self.paths.setdefault(path, {"path": path, "count": 0, "total_ms": 0.0, "worst_ms": 0.0})
            entry["count"] += 1
            entry["total_ms"] += ms
            entry["worst_ms"] = max(entry["worst_ms"], ms)
            self.recent.appendleft({"at": time.time(), "ms": round(ms, 1), "path": path})

    def summary(self) -> dict:
        with _lock:
            paths = sorted(self.paths.values(), key=lambda e: e["total_ms"], reverse=True)[:20]
            return {"stall_ms": self.stall_ms,
                    "paths": [{**e, "total_ms": round(e["total_ms"], 1), "worst_ms": round(e["worst_ms"], 1)} for e in paths],
                    "recent": list(self.recent)[:20],
                    "threads": [{"where": k, "samples": n} for k, n in
                                sorted(self.threads.items(), key=lambda kv: kv[1], reverse=True)[:25]]}


WATCH = StallWatch()
_gc_started: float | None = None


_freeze_due = False


def _gc_callback(phase: str, info: dict) -> None:
    global _gc_started, _freeze_due
    if info.get("generation") != 2:
        return
    if phase == "start":
        _gc_started = time.perf_counter()
    elif _gc_started is not None:
        _gc_pauses.append((time.perf_counter() - _gc_started) * 1000)  # no lock here (see _gc_pauses)
        _gc_started = None
        _freeze_due = True


def freeze_if_due() -> None:
    """After a full collection, set aside what survived it (gc.freeze), so the next full collection
    looks only at what was made since, not the whole server's long-lived data again: those
    collections stop everything (gc_pause), and took 150 ms or more. Done here, out of the
    collector's own callback."""
    global _freeze_due
    if _freeze_due:
        _freeze_due = False
        gc.freeze()


if _gc_callback not in gc.callbacks:
    gc.callbacks.append(_gc_callback)

# Full collections less often. Python's defaults (700, 10, 10) ran one about every 70,000 objects
# kept, some 22 a minute with the price streams going, each stopping everything for ~20 ms and up
# to 150 ms. These keep the young collections small (a middle one looks through ~20,000 objects, a
# few ms; 50,000 young made those ~150 ms stalls of their own) and run a full one ten times rarer.
GC_THRESHOLDS = (2_000, 10, 100)
gc.set_threshold(*GC_THRESHOLDS)


def snapshot(mode: str | None = None) -> dict:
    """Everything measured. mode: the whole server's metrics plus that mode's order steps (named
    without the mode); None: every metric, order steps named "paper/check", "live/round_trip:Kalshi"."""
    with _lock:
        _take_gc_pauses()
        metrics = {}
        for name, m in list(_metrics.items()):
            own, _, step = name.rpartition("/")
            if mode is None or not own:
                metrics[name] = m.summary()
            elif own == mode:
                metrics[step] = m.summary()
    return {"mode": mode, "since": _started, "metrics": metrics, "stalls": WATCH.summary()}


def reset() -> None:
    global _started
    with _lock:
        _metrics.clear()
        WATCH.paths.clear()
        WATCH.recent.clear()
        _started = time.time()
