"""Order placements signed ahead (trading/presign.py)."""
from trading import live_orders, presign


class FakeKey:
    key_id = "id-1"

    def __init__(self):
        self.signs = []

    def signed(self, method, path, now_ms=None):
        self.signs.append((method, path, now_ms))
        return {"t": str(now_ms), "path": path}


def test_the_paths_signed_ahead_are_the_order_placements_sent() -> None:
    assert ("POST", live_orders.SIGNED_PREFIX + live_orders.KALSHI_ORDERS) in presign.KALSHI_PATHS
    assert ("POST", live_orders.PM_ORDERS) in presign.POLYMARKET_PATHS


def test_a_ready_signature_is_used_once_then_signed_there_and_then() -> None:
    now = [1000.0]
    key = FakeKey()
    p = presign.Presigned(key, [("POST", "/v1/orders")], clock=lambda: now[0])
    p.refill()
    assert key.signs == [("POST", "/v1/orders", 1_000_000)]
    now[0] += 0.05
    assert p.signed("POST", "/v1/orders") == {"t": "1000000", "path": "/v1/orders"}  # made ahead
    assert p.signed("POST", "/v1/orders")["t"] == "None"  # none ready: signed now (the key's own time)
    assert p.taken == 1 and p.key_id == "id-1"


def test_stale_ones_other_paths_and_explicit_times_are_signed_now() -> None:
    now = [1000.0]
    key = FakeKey()
    p = presign.Presigned(key, [("POST", "/v1/orders")], clock=lambda: now[0])
    p.refill()
    now[0] += presign.MAX_AGE_MS / 1000 + 0.01
    assert p.signed("POST", "/v1/orders")["t"] == "None" and p.missed == 1  # too old to send
    p.refill()
    assert p.signed("POST", "/v1/order/abc/cancel")["path"] == "/v1/order/abc/cancel"
    assert p.signed("POST", "/v1/orders", now_ms=5)["t"] == "5"
    assert p.signed("POST", "/v1/orders")["t"] == str(int(now[0] * 1000))  # the ready one was still there


def test_refill_makes_a_new_one_only_once_the_ready_one_ages() -> None:
    now = [1000.0]
    key = FakeKey()
    p = presign.Presigned(key, [("POST", "/v1/orders")], clock=lambda: now[0])
    p.refill()
    p.refill()
    assert len(key.signs) == 1
    now[0] += presign.REFRESH_SECONDS
    p.refill()
    assert len(key.signs) == 2


def test_off_leaves_the_key_as_it_is(monkeypatch) -> None:
    monkeypatch.setenv("PRESIGN", "off")
    key = FakeKey()
    assert presign.wrap(key, presign.POLYMARKET_PATHS) is key
    assert presign.wrap(None, presign.POLYMARKET_PATHS) is None
