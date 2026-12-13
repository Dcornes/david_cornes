from datetime import date

from prediction_markets import polymarket_us

EVENT = {
    "slug": "nfl-dal-sea-2026-12-07", "title": "DAL Cowboys vs. SEA Seahawks", "startDate": "2026-12-08T01:15:00Z",
    "teams": [{"abbreviation": "dal", "name": "Dallas Cowboys"}, {"abbreviation": "sea", "name": "Seattle Seahawks"}],
    "markets": [
        {"slug": "spread-1", "sportsMarketType": "football_team_spread", "marketSides": []},
        {"slug": "aec-nfl-dal-sea-2026-12-07", "sportsMarketType": "football_team_full_game_winner", "marketSides": [
            {"description": "Cowboys", "long": True, "team": {"abbreviation": "dal"}},
            {"description": "Seahawks", "long": False, "team": {"abbreviation": "sea"}}]},
    ],
}


def test_a_kalshi_game_finds_its_winner_market_dated_that_day_or_the_next() -> None:
    game = polymarket_us.parse_game(EVENT, date(2026, 12, 7), "DAL", "SEA")  # 7:15 PM Central is the 8th in UTC
    assert (game.market, game.long, game.names) == ("aec-nfl-dal-sea-2026-12-07", "DAL", {"DAL": "Cowboys", "SEA": "Seahawks"})
    assert game.tokens == {"DAL": game.market, "SEA": game.market}
    assert game.url == "https://polymarket.us/event/nfl-dal-sea-2026-12-07"
    assert polymarket_us.parse_game(EVENT, date(2026, 12, 9), "DAL", "SEA") is None  # another day
    assert polymarket_us.parse_game(EVENT, date(2026, 12, 7), "DAL", "NYG") is None  # other teams


def test_the_other_team_sees_the_book_mirrored() -> None:
    book = polymarket_us.MarketBook()
    book.replace({"bids": [{"px": {"value": "0.30", "currency": "USD"}, "qty": "100"},
                           {"px": {"value": "0.29", "currency": "USD"}, "qty": "50"}],
                  "offers": [{"px": {"value": "0.31", "currency": "USD"}, "qty": "20"}]})
    cowboys, seahawks = polymarket_us.TeamBook(book, True), polymarket_us.TeamBook(book, False)
    assert cowboys.quote() == {"bid": 0.30, "bid_quantity": 100.0, "ask": 0.31, "ask_quantity": 20.0}
    assert seahawks.quote() == {"bid": 0.69, "bid_quantity": 20.0, "ask": 0.70, "ask_quantity": 100.0}
    assert seahawks.depth(5) == {"bids": [(0.69, 20.0)], "asks": [(0.70, 100.0), (0.71, 50.0)]}


def test_prices_go_into_yes_terms() -> None:
    game = polymarket_us.parse_game(EVENT, date(2026, 12, 7), "DAL", "SEA")
    assert polymarket_us.yes_price(game, "DAL", 0.30) == 0.30 and polymarket_us.yes_price(game, "SEA", 0.69) == 0.31


COLLEGE = {
    "slug": "cfb-merc-monst-2026-12-11", "title": "Mercer vs. Mont. State", "startDate": "2026-12-12T02:00:00Z",
    "teams": [{"abbreviation": "merc", "displayAbbreviation": "MER", "name": "Mercer", "alias": "Bears"},
              {"abbreviation": "monst", "displayAbbreviation": "MTST", "name": "Montana State", "alias": "Bobcats"}],
    "markets": [{"slug": "aec-cfb-merc-monst-2026-12-11", "sportsMarketType": "football_team_full_game_winner", "marketSides": [
        {"description": "Bears", "long": True, "team": {"abbreviation": "merc"}},
        {"description": "Bobcats", "long": False, "team": {"abbreviation": "monst"}}]}],
}


def test_college_teams_match_by_display_code_or_school_and_are_named_by_school() -> None:
    game = polymarket_us.parse_game(COLLEGE, date(2026, 12, 11), "MER", "MTST", {"MER": "Mercer", "MTST": "Montana St."}, "cfb")
    assert (game.market, game.long, game.names) == ("aec-cfb-merc-monst-2026-12-11", "MER", {"MER": "Mercer", "MTST": "Montana State"})
    assert "monst" in polymarket_us.codes("MTST", "cfb")  # learned, for the game's spreads
    # no display codes: by the school's name alone ("Montana St." is "Montana State")
    plain = {**COLLEGE, "teams": [{**t, "displayAbbreviation": None} for t in COLLEGE["teams"]]}
    assert polymarket_us.parse_game(plain, date(2026, 12, 11), "MERC2", "MSU", {"MERC2": "Mercer", "MSU": "Montana St."}, "cbb").long == "MERC2"
    # outside college leagues, codes only
    assert polymarket_us.parse_game(COLLEGE, date(2026, 12, 11), "MER", "MTST", {"MER": "Mercer", "MTST": "Montana St."}, "nfl") is None


def test_a_book_sent_again_unchanged_on_the_exchange_hasnt_moved() -> None:
    book = polymarket_us.MarketBook()
    data = {"bids": [], "offers": [], "transactTime": "2026-12-10T22:52:05Z"}
    book.replace(data)
    assert book.moved
    book.replace(data)  # the same book again (a halted exchange)
    assert not book.moved
    book.replace(data | {"transactTime": "2026-12-10T23:27:03Z"})
    assert book.moved


def test_tennis_players_are_matched_by_name() -> None:
    teams = [{"abbreviation": "marlan", "name": "Martin Landaluce"}, {"abbreviation": "darbla", "name": "Darwin Blanch"}]
    assert polymarket_us.find_team(teams, "LAN", "Martin Landaluce", "atp") is teams[0]
    assert polymarket_us.find_team(teams, "BLA", "Darwin Blanch", "wta") is teams[1]
    assert polymarket_us.find_team(teams, "LAN", "Martin Landaluce", "nhl") is None  # by code only there
    assert polymarket_us.is_winner_market({"sportsMarketType": "tennis_match_winner"})
