import asyncio

from app.history_store import keep_history_saved
from app.streaming import PriceHistory


class Clock:
    def __init__(self) -> None:
        self.now = 1_700_000_000.0

    def __call__(self) -> float:
        return self.now


class FakeStore:
    def __init__(self, saved: dict | None = None) -> None:
        self.saved = saved
        self.saves: list[dict] = []

    def load_entry(self, key: str):
        return (self.saved, 0.0) if self.saved is not None else None

    def save_entry(self, key: str, data: dict) -> None:
        self.saves.append({k: [list(p) for p in v] for k, v in data.items()})


def snapshot(bid: float) -> dict:
    return {"symbol": "BTC-USDT", "exchanges": [{"exchange": "OKX", "bid": str(bid), "ask": str(bid + 1)}]}


def run(history: PriceHistory, store: FakeStore, steps) -> None:
    """Run the saver; between its checks, call each step (e.g. record a price or move the clock)."""

    async def main() -> None:
        task = asyncio.create_task(keep_history_saved(history, "key", store, every=0.01))
        for step in steps:
            await asyncio.sleep(0.1)
            step()
        await asyncio.sleep(0.15)
        task.cancel()

    asyncio.run(main())


def test_restores_saved_history_dropping_points_over_an_hour_old() -> None:
    clock = Clock()
    now_ms = int(clock.now * 1000)
    saved = {"BTC-USDT": [[now_ms - 4_000_000, {"OKX": [1, 2]}], [now_ms - 60_000, {"OKX": [3, 4]}]]}
    history = PriceHistory(clock=clock)
    run(history, FakeStore(saved), [])
    assert history.points == {"BTC-USDT": [[now_ms - 60_000, {"OKX": [3, 4]}]]}


def test_saves_new_points_and_then_the_removal_of_old_ones() -> None:
    clock = Clock()
    history = PriceHistory(clock=clock)
    store = FakeStore()

    def record() -> None:
        history.record(snapshot(100))

    def an_hour_later() -> None:
        clock.now += 3601

    run(history, store, [record, an_hour_later])
    assert store.saves[0]["BTC-USDT"][0][1] == {"OKX": [100.0, 101.0]}
    assert store.saves[-1] == {}  # over an hour old: removed from the database too
    assert len(store.saves) == 2  # nothing saved while nothing changed


def test_no_database_no_saving() -> None:
    async def main() -> None:
        await keep_history_saved(PriceHistory(), "key", store=None)  # returns at once without DATABASE_URL

    import os
    url = os.environ.pop("DATABASE_URL", None)
    try:
        asyncio.run(asyncio.wait_for(main(), 1))
    finally:
        if url:
            os.environ["DATABASE_URL"] = url
