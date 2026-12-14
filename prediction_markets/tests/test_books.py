"""Order book sides (prediction_markets/books.py): their kept order and best prices match working them out afresh."""

import random

from prediction_markets.books import Levels


def plain_top(sizes: dict, count: int, highest: bool) -> list:
    return sorted(sizes.items(), reverse=highest)[:count]


def test_a_sides_kept_order_and_best_prices_match_sorting_afresh() -> None:
    rng = random.Random(3)
    side = Levels()
    for step in range(20000):
        roll = rng.random()
        price = rng.randint(1, 99) / 100
        if roll < 0.02:
            side.replace([(rng.randint(1, 99) / 100, rng.randint(1, 50)) for _ in range(rng.randint(0, 30))])
        elif roll < 0.5:
            side.set(price, rng.choice([0, 0, rng.randint(1, 500)]))  # some levels go, some come, some change
        else:
            side.add(price, rng.choice([-5, -1, 1, 3, 20]))
        if step % 3 == 0:
            count = rng.choice([1, 3, 10, 100])
            assert side.top(count, True) == plain_top(side.sizes, count, True)
            assert side.top(count, False) == plain_top(side.sizes, count, False)
        high = max(side.sizes.items()) if side.sizes else None
        low = min(side.sizes.items()) if side.sizes else None
        assert side.highest() == high and side.lowest() == low
