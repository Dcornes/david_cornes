import asyncio
import time

from sqlalchemy import create_engine
from sqlalchemy.pool import StaticPool

from app.history_store import PriceSamples, keep_history_saved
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
        task = asyncio.create_task(keep_history_saved(history, "markets", store, every=0.05))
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
