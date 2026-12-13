"""What a trade's saved books say about it (trading/book_review.py), from made-up books."""

import pytest

from trading import book_review

ZERO = 1_000.0  # the fill's time, seconds
AT = "1970-01-01T00:16:40+00:00"  # the same, as the fill keeps it


def level(p, q=10.0):
    return [p, q] if p is not None else None


def tops(*rows):
    """(ms from the fill, Kalshi bid, Kalshi ask, Polymarket bid, Polymarket ask) -> the tape's rows."""
    return [(ZERO + ms / 1000, level(kb), level(ka), level(pb), level(pa)) for ms, kb, ka, pb, pa in rows]


def capture(end_ms=500):
    return {"trade_id": "t", "ended_at": f"1970-01-01T00:16:{40 + end_ms / 1000:06.3f}+00:00"}


def resting_fill(kalshi_status="filled", kalshi_price=0.80, kalshi_quantity=3.0):
    """A resting Polymarket sell at 0.90, hedged by buying Kalshi."""
    return {"trade_id": "t", "symbol": "Lions win", "at": AT, "quantity": 3.0 if kalshi_quantity else 0.0, "matched_quantity": 3.0,
            "fees": 0.06, "expected_gross_pnl": 0.30, "expected_net_pnl": 0.24, "arrival": None,
            "legs": [{"platform": "Kalshi", "action": "buy", "price": kalshi_price, "status": kalshi_status,
                      "quantity": kalshi_quantity, "limit_price": 0.86},
                     {"platform": "Polymarket", "action": "sell", "price": 0.90, "status": "filled", "quantity": 3.0, "limit_price": None}]}


def ioc_fill(kalshi_price, poly_price, latency=200):
    """Buy Kalshi, sell Polymarket, both sent at once."""
    return {"trade_id": "t", "symbol": "Lions win", "at": AT, "quantity": 3.0, "matched_quantity": 3.0, "fees": 0.06,
            "expected_gross_pnl": 0.30, "expected_net_pnl": 0.24, "arrival": 0.10,
            "legs": [{"platform": "Kalshi", "action": "buy", "price": kalshi_price, "status": "filled", "quantity": 3.0,
                      "limit_price": 0.85, "latency_ms": latency},
                     {"platform": "Polymarket", "action": "sell", "price": poly_price, "status": "filled", "quantity": 3.0,
                      "limit_price": 0.85, "latency_ms": latency}]}


def test_a_quote_picked_off_after_kalshi_moved_is_a_stale_quote() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (-500, 0.88, 0.91, 0.70, 0.90), (0, 0.89, 0.92, 0.70, 0.90),
                 (300, 0.90, 0.93, 0.85, 0.95))
    found = book_review.review(resting_fill(kalshi_price=0.93), capture(), books)
    assert found["cause"] == "stale_quote" and found["edge_gone_ms"] == pytest.approx(-500)
    assert "a cancel then would have avoided it" in found["detail"]
    assert found["hedge"]["at_fill"] == 0.92 and found["hedge"]["paid"] == 0.93
    assert found["legs"][1]["book"] is None  # the quote's own leg: nothing to compare with


def test_a_quote_hit_faster_than_a_cancel_says_so_and_no_ask_counts_as_gone() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (-60, 0.99, None, 0.95, None), (400, 0.99, None, 0.95, None))
    found = book_review.review(resting_fill("unfilled", 0.80, 0.0), capture(), books)
    assert found["cause"] == "stale_quote" and "round trip" in found["detail"] and "no ask left" in found["detail"]
    assert "open position" in found["detail"]


def test_a_quote_hedged_as_planned_is_filled_as_planned() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (0, 0.78, 0.80, 0.70, 0.90))
    found = book_review.review(resting_fill(), capture(), books)
    assert found["cause"] == "other" and found["edge_gone_ms"] is None
    assert found["filled_spread"] == pytest.approx(0.10) and found["edge"]["fill"] == pytest.approx(0.10)


def test_one_leg_only_names_the_hedge_sides_price() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (0, 0.78, 0.80, 0.70, 0.90), (100, 0.86, 0.88, 0.70, 0.90))
    fill = ioc_fill(0.80, 0.90)
    fill["legs"][0] |= {"status": "unfilled", "quantity": 0.0}
    found = book_review.review(fill, capture(), books)
    assert found["cause"] == "one_leg" and "ask as the first leg filled: 88.0¢" in found["detail"]


def test_both_at_once_with_the_spread_gone_on_arrival() -> None:
    books = tops((-900, 0.78, 0.80, 0.82, 0.84), (100, 0.84, 0.86, 0.82, 0.84))
    found = book_review.review(ioc_fill(0.85, 0.82), capture(), books)
    assert found["cause"] == "edge_gone" and found["edge"]["arrival"] == pytest.approx(-0.04)
    assert found["edge"]["signal"] == pytest.approx(0.10)


def test_a_hedge_that_paid_past_what_was_offered_is_chased() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (0, 0.78, 0.80, 0.70, 0.90))
    found = book_review.review(resting_fill(kalshi_price=0.84), capture(), books)
    assert found["cause"] == "chased" and found["hedge"]["chased"] == pytest.approx(0.04)


def test_a_spread_smaller_than_the_fees_is_fees() -> None:
    books = tops((-900, 0.84, 0.87, 0.70, 0.90), (0, 0.84, 0.87, 0.70, 0.90))  # 3¢ against 2¢ of fees
    found = book_review.review(resting_fill(kalshi_price=0.885), capture(), books)  # paid 1.5¢ more: under 2¢
    assert found["cause"] == "fees" and found["filled_spread"] == pytest.approx(0.015)


def test_the_chart_keeps_only_changes_and_marks_the_moments() -> None:
    books = tops((-900, 0.78, 0.80, 0.70, 0.90), (-800, 0.78, 0.80, 0.70, 0.90), (-500, 0.88, 0.91, 0.70, 0.90))
    points = book_review.series(resting_fill(), books)
    assert [p["t"] for p in points] == [-900, -500] and points[1] == {"t": -500, "kb": 0.88, "ka": 0.91, "pb": 0.70, "pa": 0.90}
    found = book_review.review(resting_fill(kalshi_price=0.93), capture(), books)
    assert [e["label"] for e in book_review.events(resting_fill(), found)] == ["Polymarket quote filled", "Edge gone"]
