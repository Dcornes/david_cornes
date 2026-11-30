import json
from datetime import date

from prediction_markets import compare, kalshi, polymarket


def kalshi_market(code: str, name: str, bid: str, ask: str, volume: str = "1000") -> dict:
    return {"ticker": f"KXNFLGAME-26NOV29SEASF-{code}", "yes_sub_title": name, "yes_bid_dollars": bid,
            "yes_ask_dollars": ask, "yes_bid_size_fp": "500.00", "yes_ask_size_fp": "700.00", "volume_fp": volume}


EVENT = {"event_ticker": "KXNFLGAME-26NOV29SEASF", "title": "Seattle vs San Francisco", "markets": [
    kalshi_market("SF", "San Francisco", "0.4700", "0.4800"),
    kalshi_market("SEA", "Seattle", "0.5200", "0.5300"),
]}


def test_kalshi_game_from_its_ticker() -> None:
    game = kalshi.parse_game(EVENT)
    assert (game.day, game.away, game.home) == (date(2026, 11, 29), "SEA", "SF")
    assert game.names == {"SF": "San Francisco", "SEA": "Seattle"}
    assert game.volume == 2000 and game.top_price == 0.52
    assert game.url == "https://kalshi.com/markets/kxnflgame/seattle-vs-san-francisco/kxnflgame-26nov29seasf"


def test_kalshi_codes_that_are_prefixes_of_each_other() -> None:
    # NYG vs NY... : the away code must leave exactly the other code.
    event = {"event_ticker": "KXNFLGAME-26DEC06NYGNY", "markets": [
        {"ticker": "KXNFLGAME-26DEC06NYGNY-NY", "yes_bid_dollars": "0.5"},
        {"ticker": "KXNFLGAME-26DEC06NYGNY-NYG", "yes_bid_dollars": "0.5"}]}
    game = kalshi.parse_game(event)
    assert (game.away, game.home) == ("NYG", "NY")


def test_kalshi_quote_has_no_price_when_nobody_bids() -> None:
    q = kalshi.quote({"yes_bid_dollars": "0.0000", "yes_ask_dollars": "0.0300", "yes_ask_size_fp": "10", "status": "active"})
    assert q == {"bid": None, "bid_quantity": None, "ask": 0.03, "ask_quantity": 10.0, "open": True}


def test_kalshi_game_is_over_once_every_market_stops_trading() -> None:
    def q(status: str) -> dict:
        return kalshi.quote({"status": status})

    assert not kalshi.game_over({"SEA": q("active"), "SF": q("active")})
    assert not kalshi.game_over({"SEA": q("active"), "SF": q("closed")})
    assert not kalshi.game_over({"SEA": q("paused"), "SF": q("paused")})  # a pause isn't the end
    assert kalshi.game_over({"SEA": q("closed"), "SF": q("determined")})
    assert not kalshi.game_over({})  # no answer (e.g. an error) isn't "over"


def test_polymarket_slugs_try_aliases_and_the_next_day() -> None:
    assert polymarket.slugs("nfl", date(2026, 12, 3), "KC", "LAR") == ["nfl-kc-la-2026-12-03", "nfl-kc-la-2026-12-04"]
    assert polymarket.slugs("nfl", date(2026, 11, 29), "TEN", "JAC")[0] == "nfl-ten-jax-2026-11-29"


POLY_EVENT = {"slug": "nfl-sea-sf-2026-11-29", "title": "Seahawks vs. 49ers", "endDate": "2026-11-29T21:25:00Z", "markets": [
    {"sportsMarketType": "spreads", "outcomes": '["Seahawks", "49ers"]', "clobTokenIds": '["s1", "s2"]'},
    # Outcomes listed home first here, to check teams are matched by name, not position.
    {"sportsMarketType": "moneyline", "outcomes": '["49ers", "Seahawks"]', "clobTokenIds": '["t-sf", "t-sea"]',
     "gameStartTime": "2026-11-29 21:25:00+00"},
]}


def test_polymarket_game_keys_teams_by_kalshi_codes() -> None:
    game = polymarket.parse_game(POLY_EVENT, "SEA", "SF")
    assert game.names == {"SEA": "Seahawks", "SF": "49ers"}
    assert game.tokens == {"SEA": "t-sea", "SF": "t-sf"}
    assert game.start == "2026-11-29T21:25:00+00:00"
    assert game.url == "https://polymarket.com/event/nfl-sea-sf-2026-11-29"


def test_polymarket_quote_takes_the_best_levels_in_any_order() -> None:
    book = {"bids": [{"price": "0.51", "size": "10"}, {"price": "0.53", "size": "30"}, {"price": "0.52", "size": "20"}],
            "asks": [{"price": "0.56", "size": "1"}, {"price": "0.54", "size": "3"}]}
    assert polymarket.quote(book) == {"bid": 0.53, "bid_quantity": 30.0, "ask": 0.54, "ask_quantity": 3.0}
    assert polymarket.quote({"bids": [], "asks": []})["bid"] is None


def quote(bid, ask) -> dict:
    return {"bid": bid, "bid_quantity": 100.0 if bid else None, "ask": ask, "ask_quantity": 200.0 if ask else None}


def test_best_quotes_like_the_markets_page() -> None:
    snap = compare.best_quotes("Seahawks win", {"Polymarket": quote(0.53, 0.54), "Kalshi": quote(0.52, 0.53)}, "t")
    assert [q["exchange"] for q in snap["exchanges"]] == ["Kalshi", "Polymarket"]
    assert snap["exchanges"][0]["bid"] == "0.52" and snap["exchanges"][0]["bid_quantity"] == "100.0"
    assert snap["best_bid"] == {"price": "0.53", "quantity": "100.0", "exchange": "Polymarket"}
    assert snap["best_ask"] == {"price": "0.53", "quantity": "200.0", "exchange": "Kalshi"}
    assert snap["spread"] == "0.0" and snap["crossed"] is False


def test_crossed_when_one_platforms_bid_is_above_the_others_ask() -> None:
    snap = compare.best_quotes("49ers win", {"Kalshi": quote(0.49, 0.50), "Polymarket": quote(0.45, 0.47)}, "t")
    assert snap["best_bid"]["exchange"] == "Kalshi" and snap["best_ask"]["exchange"] == "Polymarket"
    assert snap["spread"] == "-0.02" and snap["crossed"] is True


def test_missing_sides_leave_no_best_or_spread() -> None:
    snap = compare.best_quotes("x", {"Kalshi": quote(None, 0.5)}, "t")
    assert snap["best_bid"] is None and snap["best_ask"]["price"] == "0.5"
    assert snap["spread"] is None and snap["crossed"] is False


def test_game_info_lists_away_then_home_with_links() -> None:
    matchup = compare.Matchup(kalshi.parse_game(EVENT), polymarket.parse_game(POLY_EVENT, "SEA", "SF"))
    info = compare.game_info(matchup)
    assert info["teams"] == [{"code": "SEA", "name": "Seahawks"}, {"code": "SF", "name": "49ers"}]
    assert info["id"] == "KXNFLGAME-26NOV29SEASF" and info["symbol"] == "Seahawks win"
    assert set(info["links"]) == {"Kalshi", "Polymarket"}
    assert json.dumps(info)  # JSON-ready


def test_snapshot_is_the_away_teams_contract() -> None:
    matchup = compare.Matchup(kalshi.parse_game(EVENT), polymarket.parse_game(POLY_EVENT, "SEA", "SF"))
    snap = compare.snapshot(matchup, {"Kalshi": {"SEA": quote(0.52, 0.53), "SF": quote(0.47, 0.48)},
                                      "Polymarket": {"SEA": quote(0.53, 0.54)}}, "t")
    assert snap["symbol"] == "Seahawks win"
    assert [q["exchange"] for q in snap["exchanges"]] == ["Kalshi", "Polymarket"]
