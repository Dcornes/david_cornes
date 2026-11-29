from decimal import Decimal as D

from market_compare import Side, best_ask, best_bid, crossed, spread


def test_best_bid_and_ask_across_venues() -> None:
    bids = [Side(D("100.1"), D("2"), "OKX"), Side(D("100.3"), D("1"), "Kraken"), Side(D("99"), D("5"), "Gemini")]
    asks = [Side(D("100.6"), D("1"), "OKX"), Side(D("100.4"), D("3"), "Kraken")]
    bid, ask = best_bid(bids), best_ask(asks)
    assert (bid.venue, ask.venue) == ("Kraken", "Kraken")
    assert spread(bid, ask) == D("0.1")
    assert not crossed(bid, ask)


def test_price_ties_go_to_the_venue_offering_more() -> None:
    assert best_bid([Side(0.53, 100.0, "Kalshi"), Side(0.53, 900.0, "Polymarket")]).venue == "Polymarket"
    assert best_ask([Side(0.54, 900.0, "Kalshi"), Side(0.54, 100.0, "Polymarket")]).venue == "Kalshi"


def test_crossed_when_one_venues_bid_is_above_anothers_ask() -> None:
    bid = best_bid([Side(0.49, 10.0, "Kalshi"), Side(0.45, 10.0, "Polymarket")])
    ask = best_ask([Side(0.50, 10.0, "Kalshi"), Side(0.47, 10.0, "Polymarket")])
    assert crossed(bid, ask)
    assert round(spread(bid, ask), 4) == -0.02


def test_missing_sides_are_skipped() -> None:
    assert best_bid([None, Side(None, None, "Kalshi")]) is None
    ask = best_ask([None, Side(0.5, 1.0, "Kalshi")])
    assert spread(None, ask) is None and not crossed(None, ask)
