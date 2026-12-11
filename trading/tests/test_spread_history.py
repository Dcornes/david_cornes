from trading import spread_history


def test_points_pair_each_kalshi_minute_with_polymarkets_latest_price() -> None:
    candles = [
        {"end_period_ts": 60, "yes_bid": {"close_dollars": "0.2900"}, "yes_ask": {"close_dollars": "0.3000"}},
        {"end_period_ts": 120, "yes_bid": {"close_dollars": "0.3000"}, "yes_ask": {"close_dollars": "0.3200"}},
        {"end_period_ts": 180, "yes_bid": {"close_dollars": None}, "yes_ask": {"close_dollars": "0.3200"}},  # no bid: skipped
        {"end_period_ts": 240, "yes_bid": {"close_dollars": "0.3100"}, "yes_ask": {"close_dollars": "0.3300"}},
    ]
    history = [{"t": 30, "p": 0.28, "b": 0.27, "a": 0.29}, {"t": 100, "p": 0.3, "b": 0.29, "a": 0.31}]
    assert spread_history.combine(spread_history.kalshi_quotes(candles), history) == [
        [60_000, 0.295, 0.28, 0.29, 0.3, 0.27, 0.29], [120_000, 0.31, 0.3, 0.3, 0.32, 0.29, 0.31],
        [240_000, 0.32, 0.3, 0.31, 0.33, 0.29, 0.31]]


def test_minutes_before_polymarkets_first_price_are_left_out() -> None:
    quotes = {60: (0.29, 0.31), 120: (0.3, 0.32)}
    assert spread_history.combine(quotes, [{"t": 90, "p": 0.29}]) == [[120_000, 0.31, 0.29, 0.3, 0.32, None, None]]


def test_polymarket_us_history_is_halfway_between_its_yes_bid_and_ask() -> None:
    history = [{"timestamp": 60, "longPrice": 0.31, "shortPrice": 0.71}, {"timestamp": 120, "longPrice": 0.0, "shortPrice": 1.0}]
    assert spread_history.polymarket_us_points(history, flip=False) == [{"t": 60, "p": 0.3, "b": 0.29, "a": 0.31}]
    # the other team: bid 1 - 31¢, ask 1 - 29¢
    assert spread_history.polymarket_us_points(history, flip=True) == [{"t": 60, "p": 0.7, "b": 0.69, "a": 0.71}]
