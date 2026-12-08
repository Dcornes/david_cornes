from prediction_markets import extras


def side(team=None, long=True, description="Yes"):
    return {"long": long, "description": description, **({"team": {"abbreviation": team}} if team else {})}


def poly(slug, line, sides, question="", kind="football_team_full_game_spread"):
    return {"slug": slug, "line": line, "marketSides": sides, "question": question, "sportsMarketType": kind, "active": True}


def test_spreads_pair_kalshi_wins_by_over_with_polymarket_lines_either_way_round():
    polys = [poly("pos-27pt5", 27.5, [side("dal"), side("sea", False)]),
             poly("neg-3pt5", -3.5, [side("dal"), side("sea", False)])]
    sea = {"ticker": "KXNFLSPREAD-26DEC07DALSEA-SEA28", "floor_strike": 27.5}
    dal = {"ticker": "KXNFLSPREAD-26DEC07DALSEA-DAL4", "floor_strike": 3.5}
    assert extras.match_spread(sea, polys, "DAL", "SEA") == (polys[0], False)  # Dallas +27.5's NO
    assert extras.match_spread(dal, polys, "DAL", "SEA") == (polys[1], True)  # Dallas -3.5's YES
    assert extras.match_spread({"ticker": "X-SEA5", "floor_strike": 4.5}, polys, "DAL", "SEA") is None


def test_totals_and_props_match_by_line():
    totals = [poly("total-44pt5", 44.5, [side(description="Over"), side(long=False, description="Under")])]
    assert extras.match_total({"floor_strike": 44.5}, totals) == (totals[0], True)
    props = [poly("pyd-samdar-gte150", 150, [side("sea")], "Will Sam Darnold record 150+ passing yards?"),
             poly("pts-bamade-gte10", 10, [side("mia")], "Will Bam Adebayo record at least 10 points in MIA Heat vs. IND Pacers?")]
    assert extras.match_prop({"yes_sub_title": "Sam Darnold: 150+", "floor_strike": 149.5}, props) == (props[0], True)
    assert extras.match_prop({"yes_sub_title": "Bam Adebayo: 10+", "floor_strike": 9.5}, props) == (props[1], True)
    assert extras.match_prop({"yes_sub_title": "Sam Darnold: 175+", "floor_strike": 174.5}, props) is None


def test_names_match_without_punctuation_or_suffixes():
    assert extras.name_key("Michael Pittman Jr.") == extras.name_key("Michael Pittman")
    assert extras.name_key("Amon-Ra St. Brown") == "amon ra st brown"


def test_college_spreads_match_by_the_code_learned_for_the_game() -> None:
    from prediction_markets import polymarket_us
    polymarket_us._learned[("cfb", "MTST")] = "monst"
    polys = [{"slug": "s", "line": -3.5, "marketSides": [{"long": True, "team": {"abbreviation": "monst"}}]}]
    assert extras.match_spread({"ticker": "X-MTST4", "floor_strike": 3.5}, polys, "MER", "MTST", "cfb") == (polys[0], True)
    assert extras.match_spread({"ticker": "X-MTST4", "floor_strike": 3.5}, polys, "MER", "MTST", "nfl") is None


def test_a_soccer_match_pairs_each_team_and_the_draw() -> None:
    def k(code, name):
        return {"ticker": f"KXEPLGAME-26DEC12LFCLEE-{code}", "yes_sub_title": name}

    event = {"event_ticker": "KXEPLGAME-26DEC12LFCLEE", "markets": [k("LFC", "Liverpool"), k("LEE", "Leeds United"), k("TIE", "Tie")]}

    def p(suffix, team):
        return {"slug": f"atc-epl-liv-lee-2026-12-12-{suffix}", "sportsMarketType": "soccer_team_full_time_winner",
                "marketSides": [{"description": "Yes", "long": True, "team": team and {"abbreviation": team}}]}

    poly = {"slug": "epl-liv-lee-2026-12-12", "startDate": "2026-12-12T15:00:00Z",
            "teams": [{"abbreviation": "liv", "displayAbbreviation": "LIV", "name": "Liverpool FC"},
                      {"abbreviation": "lee", "displayAbbreviation": "LEE", "name": "Leeds United FC"}],
            "markets": [p("liv", "liv"), p("draw", None), p("lee", "lee")]}
    matched = extras.soccer_match(event, [poly], "epl")
    assert [(m["ticker"][-3:], q["slug"][-4:]) for m, q in matched] == [("LFC", "-liv"), ("LEE", "-lee"), ("TIE", "draw")]
    assert extras.soccer_match(event, [{**poly, "startDate": "2026-12-20T15:00:00Z"}], "epl") == []  # another day
    assert extras.soccer_match(event, [{**poly, "markets": poly["markets"][:2]}], "epl") == []  # no draw market: not all three


def test_bitcoins_15_minute_market_pairs_with_polymarkets_window_by_its_start() -> None:
    import asyncio
    import httpx
    seen = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/events"):
            return httpx.Response(200, json={"events": [{"event_ticker": "KXBTC15M-26DEC081815", "markets": [{
                "ticker": "KXBTC15M-26DEC081815-15", "status": "active", "volume_fp": "120",
                "open_time": "2026-12-08T23:00:00Z", "close_time": "2026-12-08T23:15:00Z"}]}]})
        if request.url.path.endswith("/series/KXBTC15M"):
            return httpx.Response(200, json={"series": {"fee_type": "quadratic", "fee_multiplier": 1}})
        if request.url.path.endswith("/btc-updown-15m-2026-12-08-2300z"):
            return httpx.Response(200, json={"event": {"slug": "btc-updown-15m-2026-12-08-2300z", "markets": [
                {"slug": "cpc-btc-updown-15m-2026-12-08-2300z", "active": True, "closed": False,
                 "marketSides": [{"description": "Yes", "long": True}]}]}})
        return httpx.Response(404)

    pairs = asyncio.run(extras.btc_15m_pairs(httpx.AsyncClient(transport=httpx.MockTransport(handle))))
    assert [(p.kalshi_ticker, p.polymarket_market, p.polymarket_is_yes, p.group, p.start) for p in pairs] == [
        ("KXBTC15M-26DEC081815-15", "cpc-btc-updown-15m-2026-12-08-2300z", True, extras.BTC_GROUP, "2026-12-08T23:15:00+00:00")]
    assert pairs[0].symbol.startswith("BTC up 15m ")
