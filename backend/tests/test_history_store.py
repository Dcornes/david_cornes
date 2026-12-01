import asyncio
import time

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.history_store import PriceSamples, keep_history_saved, save_history
from app.models import PriceSample
from app.streaming import PriceHistory


def sqlite_store() -> PriceSamples:
    # One shared connection: an in-memory database exists only on the connection that made it,
    # and the saver uses it from another thread.
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    PriceSample.__table__.create(engine)
    return PriceSamples(engine)


def ms(seconds_ago: float) -> int:
    return int((time.time() - seconds_ago) * 1000)


def test_saves_and_loads_samples_as_chart_points() -> None:
    store = sqlite_store()
    t1, t2 = ms(120), ms(110)
    store.save("predictions", [("Giants win", t1, {"Kalshi": [0.52, 0.53], "Polymarket": [0.53, None]}),
                               ("Giants win", t2, {"Kalshi": [0.54, 0.55]})])
    store.save("predictions", [("Giants win", t2, {"Kalshi": [0.54, 0.55]})])  # already stored: skipped
    store.save("markets", [("BTC-USDT", t1, {"Kraken": [60000.1, 60000.5]})])
    points = store.load("predictions", 3600)
    assert list(points) == ["Giants win"]  # each page has its own
    assert points["Giants win"][0][1] == {"Kalshi": [0.52, 0.53], "Polymarket": [0.53, None]}
    assert points["Giants win"][1][1] == {"Kalshi": [0.54, 0.55]}
    assert abs(points["Giants win"][0][0] - t1) < 1000


def test_deletes_rows_over_an_hour_old() -> None:
    store = sqlite_store()
    store.save("markets", [("BTC-USDT", ms(4000), {"Kraken": [1, 2]}), ("BTC-USDT", ms(60), {"Kraken": [3, 4]})])
    store.delete_older_than(3600)
    assert [p[1] for p in store.load("markets", 10_000)["BTC-USDT"]] == [{"Kraken": [3.0, 4.0]}]


def test_the_saver_restores_then_inserts_new_samples() -> None:
    store = sqlite_store()
    store.save("markets", [("BTC-USDT", ms(300), {"OKX": [99.0, 100.0]})])
    history = PriceHistory()

    async def main() -> None:
        task = asyncio.create_task(keep_history_saved(history, "markets", store, every=0.05, reload_after=0))
        await asyncio.sleep(0.1)
        history.record({"symbol": "BTC-USDT", "exchanges": [{"exchange": "OKX", "bid": "101", "ask": "102"}]})
        await asyncio.sleep(0.2)
        task.cancel()

    asyncio.run(main())
    saved = store.load("markets", 3600)["BTC-USDT"]
    assert [p[1]["OKX"] for p in saved] == [[99.0, 100.0], [101.0, 102.0]]  # restored, then the new one
    assert history.unsaved == []


def test_no_database_no_saving(monkeypatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    from app import db
    db.engine.cache_clear()
    asyncio.run(asyncio.wait_for(keep_history_saved(PriceHistory(), "markets"), 1))  # returns at once


def test_unsaved_samples_are_saved_on_shutdown() -> None:
    store = sqlite_store()
    history = PriceHistory()

    async def main() -> None:
        task = asyncio.create_task(keep_history_saved(history, "markets", store))  # won't save for 30 minutes
        await asyncio.sleep(0.1)
        history.record({"symbol": "BTC-USDT", "exchanges": [{"exchange": "OKX", "bid": "101", "ask": "102"}]})
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    assert [p[1]["OKX"] for p in store.load("markets", 3600)["BTC-USDT"]] == [[101.0, 102.0]]


def test_reloading_picks_up_what_the_old_server_saved_without_copies() -> None:
    store = sqlite_store()
    t1, t2, t3 = ms(90), ms(60), ms(30)
    store.save("markets", [("BTC-USDT", t1, {"OKX": [1, 2]})])
    history = PriceHistory()
    history.restore(store.load("markets", 3600))
    history.points["BTC-USDT"].append([t3, {"OKX": [5, 6]}])  # recorded by this server
    store.save("markets", [("BTC-USDT", t2, {"OKX": [3, 4]})])  # the old server's last save
    for _ in range(2):
        history.restore(store.load("markets", 3600))
    assert [p[0] for p in history.points["BTC-USDT"]] == [t1, t2, t3]


def test_samples_that_fail_to_save_are_kept_for_next_time() -> None:
    class Broken(PriceSamples):
        def save(self, page, samples) -> None:
            raise RuntimeError("down")

    history = PriceHistory()
    history.record({"symbol": "BTC-USDT", "exchanges": []})
    asyncio.run(save_history(history, "markets", Broken(sqlite_store().engine)))
    assert len(history.unsaved) == 1


def test_old_prices_are_deleted_a_few_times_even_after_an_error() -> None:
    import asyncio

    from app.history_store import clear_old_prices

    calls = []

    class Store:
        def delete_older_than(self, seconds: float) -> None:
            calls.append(seconds)
            if len(calls) == 1:
                raise OSError("the database is asleep")

    asyncio.run(clear_old_prices(Store(), every=0.01))
    assert calls == [3600] * 4  # then it stops
