import asyncio

from app.streaming import CrossWindow, PriceHistory, QuoteBroadcaster, run_while_watched


def snapshot(bid: str, ask: str, crossed: bool, symbol: str = "BTC-USDT") -> dict:
    return {"symbol": symbol, "exchanges": [], "spread": None, "crossed": crossed,
            "best_bid": {"price": bid, "quantity": "1", "exchange": "OKX"},
            "best_ask": {"price": ask, "quantity": "1", "exchange": "Kraken"}}


class Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now


def test_the_largest_crossing_of_the_past_hour() -> None:
    clock = Clock()
    window = CrossWindow(clock=clock)
    assert window.record(snapshot("100.0", "100.5", crossed=False)) is None
    first = window.record(snapshot("100.6", "100.5", crossed=True))
    assert first["gap"] == "0.1" and first["bid_exchange"] == "OKX" and first["ask_exchange"] == "Kraken"
    clock.now += 600
    assert window.record(snapshot("101.0", "100.7", crossed=True))["gap"] == "0.3"
    clock.now += 600
    assert window.record(snapshot("100.6", "100.5", crossed=True))["gap"] == "0.3"  # a smaller one doesn't replace it
    clock.now += 3000  # the 0.3 is now over an hour old
    assert window.record(snapshot("100.0", "100.5", crossed=False))["gap"] == "0.1"
    clock.now += 3600
    assert window.record(snapshot("100.0", "100.5", crossed=False)) is None


def test_each_symbol_has_its_own_window() -> None:
    window = CrossWindow(clock=Clock())
    window.record(snapshot("0.55", "0.53", crossed=True, symbol="Giants win"))
    assert window.record(snapshot("1", "2", crossed=False, symbol="Ravens win")) is None
    assert window.record(snapshot("1", "2", crossed=False, symbol="Giants win"))["gap"] == "0.02"


def test_published_snapshots_carry_the_largest_crossing() -> None:
    source = QuoteBroadcaster(min_interval=0)
    source.publish(snapshot("100.6", "100.5", crossed=True))
    source.publish(snapshot("100.0", "100.5", crossed=False))  # no longer crossed: the peak stays
    assert source.latest["BTC-USDT"]["max_cross"]["gap"] == "0.1"
    assert source.sent["BTC-USDT"]["max_cross"]["gap"] == "0.1"


def priced(bid: str, ask: str) -> dict:
    return {"symbol": "BTC-USDT", "crossed": False, "best_bid": None, "best_ask": None,
            "exchanges": [{"exchange": "OKX", "bid": bid, "ask": ask}, {"exchange": "Kraken", "bid": None, "ask": "101"}]}


def test_history_keeps_a_sample_every_10_seconds_for_an_hour() -> None:
    clock = Clock()
    history = PriceHistory(clock=clock)
    history.record(priced("100", "101"))
    clock.now += 4
    history.record(priced("102", "103"))  # too soon: not sampled
    clock.now += 6
    history.record(priced("104", "105"))
    points = history.points["BTC-USDT"]
    assert [p[1]["OKX"] for p in points] == [[100.0, 101.0], [104.0, 105.0]]
    assert points[0][1]["Kraken"] == [None, 101.0]
    assert points[1][0] - points[0][0] == 10_000  # milliseconds
    clock.now += 3601
    history.record(priced("106", "107"))
    assert [p[1]["OKX"] for p in history.points["BTC-USDT"]] == [[106.0, 107.0]]  # the rest is over an hour old


def test_a_new_browser_gets_the_history_first_once() -> None:
    import asyncio

    from app.streaming import event_stream

    async def first_two() -> list[str]:
        source = QuoteBroadcaster(min_interval=0, keep_history=True)
        source.publish(priced("100", "101"))
        stream = event_stream(source)
        messages = [await anext(stream), await anext(stream)]
        await stream.aclose()
        assert all("history" not in m for m in source.initial_messages())  # not re-sent on a resync
        return messages

    history, snapshot = asyncio.run(first_two())
    assert history.startswith("event: history\n") and '"OKX": [100.0, 101.0]' in history
    assert snapshot.startswith("data: ")


def test_history_is_off_unless_asked_for() -> None:
    assert QuoteBroadcaster().history is None


def test_unsaved_samples_expire_after_an_hour() -> None:
    clock = Clock()
    history = PriceHistory(clock=clock)
    history.record(snapshot("1", "2", False))
    clock.now += 3601
    history.record(snapshot("3", "4", False))
    assert len(history.unsaved) == 1  # with no database, they don't pile up


def test_the_idle_job_runs_only_while_nobody_is_watching() -> None:
    running: set[str] = set()
    seen: list[set[str]] = []

    async def job(name: str) -> None:
        running.add(name)
        try:
            await asyncio.Event().wait()
        finally:
            running.discard(name)

    async def main() -> None:
        source = QuoteBroadcaster()
        task = asyncio.create_task(run_while_watched(source, lambda: job("live"), "test", idle_stop=0.02, check=0.01,
                                                     idle_job=lambda: job("idle")))
        await asyncio.sleep(0.05)
        seen.append(set(running))
        queue = source.subscribe()
        await asyncio.sleep(0.05)
        seen.append(set(running))
        source.unsubscribe(queue)
        await asyncio.sleep(0.3)
        seen.append(set(running))
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        seen.append(set(running))

    asyncio.run(main())
    assert seen == [{"idle"}, {"live"}, {"idle"}, set()]
