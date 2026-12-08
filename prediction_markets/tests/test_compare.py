import asyncio
import json
from datetime import date

import httpx
import pytest

from prediction_markets import compare, kalshi, polymarket, polymarket_us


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
    info = compare.game_info(matchup, {})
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


def listed(series: str, day: str, away: str, home: str, volume: float, top: float = 0.5) -> kalshi.KalshiGame:
    return kalshi.KalshiGame(f"{series}-{day}{away}{home}", series, "", date(2026, 11, 30), away, home, {}, {}, volume, top)


NUGGETS = listed("KXNBAGAME", "26NOV30", "DEN", "DET", 500)
NUGGETS_LATER = listed("KXNBAGAME", "26DEC02", "DEN", "PHI", 400)
LAKERS = listed("KXNBAGAME", "26NOV30", "LAL", "HOU", 300)
PANTHERS = listed("KXNFLGAME", "26NOV30", "CAR", "TB", 900)
CHIEFS = listed("KXNFLGAME", "26DEC03", "KC", "LAR", 350)
DECIDED = listed("KXNFLGAME", "26NOV30", "BUF", "NE", 9999, top=0.97)


def find(monkeypatch, count: int, **kwargs) -> tuple[list[str], list[str]]:
    """find_matchups over those games: the picked games' tickers, and the sports looked up."""
    sports = []

    async def open_games(client, series):
        return [g for g in (DECIDED, PANTHERS, CHIEFS, NUGGETS, NUGGETS_LATER, LAKERS) if g.series == series]

    async def find_game(client, sport, day, away, home, names=None):
        sports.append(sport)
        return polymarket_us.PolymarketUSGame(f"{sport}-{away}-{home}", f"aec-{sport}-{away}-{home}", "", None,
                                              {away: away, home: home}, away)

    monkeypatch.setattr(kalshi, "open_games", open_games)
    monkeypatch.setattr(polymarket_us, "find_game", find_game)
    found = asyncio.run(compare.find_matchups(None, count, **kwargs))
    return [m.kalshi.event_ticker for m in found], sports


def test_games_are_ranked_by_volume_across_leagues(monkeypatch) -> None:
    tickers, sports = find(monkeypatch, 2)
    assert tickers == [PANTHERS.event_ticker, NUGGETS.event_ticker]  # not the decided one
    assert sports == ["nfl", "nba"]  # each looked up in its own league


def test_only_one_game_per_symbol_is_picked(monkeypatch) -> None:
    tickers, _ = find(monkeypatch, 4)
    assert tickers == [g.event_ticker for g in (PANTHERS, NUGGETS, CHIEFS, LAKERS)]  # not the later Nuggets game
    skip = frozenset({PANTHERS.event_ticker, NUGGETS.event_ticker})
    tickers, _ = find(monkeypatch, 1, skip=skip, taken=frozenset({"DEN win"}))
    assert tickers == [CHIEFS.event_ticker]  # the Nuggets' first game is still on show
    tickers, _ = find(monkeypatch, 1, skip=skip)
    assert tickers == [NUGGETS_LATER.event_ticker]  # it has ended


def test_wanted_games_come_first_even_decided_and_beyond_the_count(monkeypatch) -> None:
    """Games with orders working or contracts held always get their prices back (e.g. after a restart)."""
    tickers, _ = find(monkeypatch, 2, wanted=frozenset({"26NOV30BUFNE"}))
    assert tickers == [DECIDED.event_ticker, PANTHERS.event_ticker]
    tickers, _ = find(monkeypatch, 0, wanted=frozenset({"LAL@HOU"}))
    assert tickers == [LAKERS.event_ticker]


def test_a_league_that_cant_be_fetched_fails_the_search(monkeypatch) -> None:
    async def open_games(client, series):
        if series == kalshi.NFL_GAMES:
            raise httpx.ConnectError("down")
        return [NUGGETS]

    monkeypatch.setattr(kalshi, "open_games", open_games)
    with pytest.raises(httpx.HTTPError):
        asyncio.run(compare.find_matchups(None, 1))


def test_nba_polymarket_slugs_use_kalshis_codes() -> None:
    assert polymarket.slugs("nba", date(2026, 11, 30), "LAC", "PHX")[0] == "nba-lac-phx-2026-11-30"


def test_kalshis_rate_matches_the_example_in_its_docs() -> None:
    rate = kalshi.taker_rate("quadratic_with_maker_fees", 1.0)
    # docs.kalshi.com/getting_started/fee_rounding: a contract at 5.5 cents has a fee of $0.00363825.
    assert rate == 0.07 and rate * 0.055 * 0.945 == pytest.approx(0.00363825, abs=1e-12)
    assert kalshi.taker_rate("quadratic", 0.5) == 0.035
    assert kalshi.taker_rate("quadratic", 0.0) == 0.0  # free, not unknown
    for unknown in (("flat", 1.0), ("something_new", 1.0), (None, 1.0), ("quadratic", None)):
        assert kalshi.taker_rate(*unknown) is None


def test_a_series_rate_comes_from_kalshi() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/series/KXNFLGAME")
        return httpx.Response(200, json={"series": {"fee_type": "quadratic_with_maker_fees", "fee_multiplier": 1}})

    async def main() -> float | None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await kalshi.series_taker_rate(client, "KXNFLGAME")

    assert asyncio.run(main()) == 0.07


def test_polymarkets_rate_comes_from_the_games_market() -> None:
    schedule = {"exponent": 1, "rate": 0.05, "takerOnly": True, "rebateRate": 0.15}
    # (takerBaseFee isn't the rate.)
    assert polymarket.taker_rate({"feesEnabled": True, "feeSchedule": schedule, "takerBaseFee": 1000}) == 0.05
    assert polymarket.taker_rate({"feesEnabled": False}) == 0.0
    for unknown in ({}, {"feesEnabled": True}, {"feesEnabled": True, "feeSchedule": None},
                    {"feesEnabled": True, "feeSchedule": {**schedule, "exponent": 2}},
                    {"feesEnabled": True, "feeSchedule": {**schedule, "rate": None}}):
        assert polymarket.taker_rate(unknown) is None


def test_game_info_has_each_platforms_rate() -> None:
    moneyline = {**POLY_EVENT["markets"][1], "feesEnabled": True, "feeSchedule": {"exponent": 1, "rate": 0.05}}
    poly = polymarket.parse_game({**POLY_EVENT, "markets": [moneyline]}, "SEA", "SF")

    def fees(event: dict, rates: dict) -> dict:
        return compare.game_info(compare.Matchup(kalshi.parse_game(event), poly), rates)["fees"]

    assert fees(EVENT, {"KXNFLGAME": 0.07}) == {"Kalshi": 0.07, "Polymarket": 0.05}
    assert fees(EVENT, {"KXNBAGAME": 0.07}) == {"Kalshi": None, "Polymarket": 0.05}  # not known yet
    # A game's own fee is used instead of its series'.
    own = {**EVENT, "fee_type_override": "quadratic", "fee_multiplier_override": 2}
    assert fees(own, {"KXNFLGAME": 0.07})["Kalshi"] == 0.14
    flat = {**EVENT, "fee_type_override": "flat", "fee_multiplier_override": 1}
    assert fees(flat, {"KXNFLGAME": 0.07})["Kalshi"] is None


def test_college_leagues_are_searched_too() -> None:
    assert compare.LEAGUES[kalshi.NCAAF_GAMES] == "cfb" and compare.LEAGUES[kalshi.NCAAMB_GAMES] == "cbb"
