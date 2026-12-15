"""Order placements signed ahead of time, so sending one doesn't wait on signing (~40 us a leg).

Both exchanges sign only the time (ms), the method and the path, never the body; and an order's path is
always the same (POST /trade-api/v2/portfolio/events/orders on Kalshi, POST /v1/orders on Polymarket US).
So a thread of its own keeps one fresh signature ready for each, made at most REFRESH_SECONDS ago: an
order takes it (each is used once) and the thread makes the next. A signature older than MAX_AGE_MS, any
other request (a cancel's path has the order's id in it) and an explicit time are signed there and then,
as before. PRESIGN=off turns it off.

The time in a ready signature is up to REFRESH_SECONDS old when it's sent (plus the time to send it): the
exchanges accept times seconds out, since computers' clocks differ by more than that.
"""

import logging
import os
import threading
import time

log = logging.getLogger(__name__)

REFRESH_SECONDS = 0.1
MAX_AGE_MS = 500
# (method, path) signed ahead, per exchange: the order placements (trading/live_orders.py)
KALSHI_PATHS = (("POST", "/trade-api/v2/portfolio/events/orders"),)
POLYMARKET_PATHS = (("POST", "/v1/orders"),)


def enabled() -> bool:
    return os.environ.get("PRESIGN", "on").lower() not in ("off", "0", "false", "no")


class Presigned:
    """A key whose signed() hands out a signature made ahead for the paths it knows. Everything else
    is the key's own (key_id and so on)."""

    def __init__(self, key, paths, clock=time.time) -> None:
        self._key = key
        self._paths = tuple((m.upper(), p) for m, p in paths)
        self._clock = clock
        self._ready: dict[tuple[str, str], tuple[int, dict]] = {}  # (method, path) -> (made at ms, headers)
        self._lock = threading.Lock()
        self.taken = self.missed = 0

    def __getattr__(self, name):
        return getattr(self._key, name)

    @property
    def key(self):
        return self._key

    def signed(self, method: str, path: str, now_ms: int | None = None) -> dict[str, str]:
        if now_ms is None:
            wanted = (method.upper(), path.split("?")[0])
            with self._lock:
                ready = self._ready.pop(wanted, None)
            if ready is not None:
                if self._clock() * 1000 - ready[0] <= MAX_AGE_MS:
                    self.taken += 1
                    return ready[1]
                self.missed += 1
        return self._key.signed(method, path, now_ms)

    def refill(self) -> None:
        """Make a fresh signature for each path whose ready one is missing or REFRESH_SECONDS old."""
        now_ms = int(self._clock() * 1000)
        for wanted in self._paths:
            with self._lock:
                ready = self._ready.get(wanted)
            if ready is not None and now_ms - ready[0] < REFRESH_SECONDS * 1000:
                continue
            try:
                headers = self._key.signed(wanted[0], wanted[1], now_ms)
            except Exception:  # a key that can't sign: signing there and then raises the same, as before
                log.exception("Couldn't sign %s %s ahead", *wanted)
                continue
            with self._lock:
                self._ready[wanted] = (now_ms, headers)


_keys: list[Presigned] = []
_thread: threading.Thread | None = None
_start_lock = threading.Lock()


def _run() -> None:
    while True:
        for key in list(_keys):
            key.refill()
        time.sleep(REFRESH_SECONDS / 2)


def wrap(key, paths):
    """The key, signing `paths` ahead (on the presign thread, started the first time); None stays None."""
    global _thread
    if key is None or not enabled():
        return key
    wrapped = Presigned(key, paths)
    wrapped.refill()
    with _start_lock:
        _keys[:] = [k for k in _keys if k.key is not key][-7:] + [wrapped]  # a key read again replaces its old one
        if _thread is None:
            _thread = threading.Thread(target=_run, name="presign", daemon=True)
            _thread.start()
    return wrapped
