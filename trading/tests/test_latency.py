import asyncio
import time

from trading import auto_trader, latency


def setup_function():
    latency.reset()


def test_percentiles_and_log_bins():
    for ms in [1.0] * 98 + [40.0, 1000.0]:
        latency.record("round_trip:Kalshi", ms)
    m = latency.snapshot()["metrics"]["round_trip:Kalshi"]
    assert m["count"] == 100 and m["p50"] == 1.0 and m["p99"] == 40.0 and m["worst"] == 1000.0
    assert sum(b["count"] for b in m["bins"]) == 100
    for b in m["bins"]:  # each bin about 19% wider than the last
        assert abs(b["high"] / b["low"] - 2 ** 0.25) < 1e-3


def test_bins_cover_the_range():
    assert latency.bin_of(0.001) == 0
    assert latency.bin_of(10 ** 9) == latency.BIN_COUNT - 1
    low, high = latency.bin_edges(latency.bin_of(3.0))
    assert low <= 3.0 < high


def test_timed_records():
    assert latency.timed("sign:Kalshi", lambda a: a * 2, 21) == 42
    assert latency.snapshot()["metrics"]["sign:Kalshi"]["count"] == 1


def busy_wait(seconds):
    end = time.perf_counter() + seconds
    while time.perf_counter() < end:
        pass


def test_stall_watch_names_the_code_that_held_the_loop_up():
    watch = latency.StallWatch(stall_ms=50)

    async def run():
        beat = asyncio.create_task(watch.heartbeat())
        await asyncio.sleep(0.1)
        busy_wait(0.3)  # holds the loop up
        await asyncio.sleep(0.2)
        beat.cancel()
        await asyncio.gather(beat, return_exceptions=True)

    asyncio.run(run())
    paths = watch.summary()["paths"]
    assert paths and "test_latency.py:busy_wait" in paths[0]["path"]
    assert 200 <= paths[0]["worst_ms"] <= 600
    assert latency.snapshot()["metrics"]["loop_stall"]["count"] == 1


def test_live_order_limit_stops_the_auto_trader():
    auto = auto_trader.AutoTrader(on=True, mode="live")
    for i in range(auto_trader.MAX_LIVE_PER_MINUTE):
        assert not auto.over_limit(now=100.0 + i * 0.1)
    assert auto.over_limit(now=105.0)
    assert not auto.on and "live orders in a minute" in auto.reason


def test_live_order_limit_forgets_after_a_minute():
    auto = auto_trader.AutoTrader(on=True, mode="live")
    for i in range(auto_trader.MAX_LIVE_PER_MINUTE):
        auto.over_limit(now=float(i))
    assert not auto.over_limit(now=200.0)
    assert auto.on


def test_full_garbage_collections_are_timed():
    import gc
    gc.collect(2)
    assert latency.snapshot()["metrics"]["gc_pause"]["count"] >= 1


def test_each_mode_shows_its_own_order_steps_and_the_whole_servers():
    latency.reset()
    latency.record("tick", 1.0)
    latency.record("check", 0.3, "paper")
    latency.record("check", 0.5, "live")
    latency.timed("sign:Kalshi", lambda: None, mode="live")
    paper, live = latency.snapshot("paper")["metrics"], latency.snapshot("live")["metrics"]
    assert set(paper) == {"tick", "check"} and paper["check"]["worst"] == 0.3
    assert set(live) == {"tick", "check", "sign:Kalshi"} and live["check"]["worst"] == 0.5
    assert {"paper/check", "live/check"} <= set(latency.snapshot()["metrics"])


def test_stall_watch_samples_every_thread_while_stalled():
    import threading
    from trading import latency
    watch = latency.StallWatch()
    stop = threading.Event()
    worker = threading.Thread(target=stop.wait, name="busy-helper", daemon=True)
    worker.start()
    watch.sample_threads()
    stop.set()
    assert any(k.startswith("busy-helper: ") for k in watch.threads)
    assert "threads" in watch.summary()


def test_a_full_collection_inside_record_does_not_wait_on_its_own_lock() -> None:
    # 2026-12-14: record held the lock while making a Metric, a full collection began there, and the gc
    # callback's record waited on the same lock on the same thread: the server hung
    import threading
    latency._gc_callback("start", {"generation": 2})
    done = threading.Event()

    def held() -> None:
        with latency._lock:
            latency._gc_callback("stop", {"generation": 2})  # as if collected inside record
        done.set()

    thread = threading.Thread(target=held, daemon=True)
    thread.start()
    assert done.wait(2), "the gc callback waited on the lock it was called under"
    latency.record("check", 1.0)
    assert latency.snapshot()["metrics"]["gc_pause"]["count"] >= 1
