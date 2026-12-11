import asyncio

import httpx

from trading import game_scores


def test_a_football_game_shows_quarter_clock_and_down() -> None:
    details = {"status": "inprogress", "away_points": 7, "home_points": 3, "quarter": 2, "clock": "4:12",
               "last_play": {"description": "D.Prescott pass short right to C.Lamb for 9 yards"},
               "situation": {"down": 2, "yfd": 1, "yardline": 35, "side_team_id": "sea-id", "possession_team_id": "dal-id"}}
    found = game_scores.summary("football_game", details, {"dal-id": "DAL", "sea-id": "SEA"})
    assert (found["away_points"], found["home_points"], found["period"], found["clock"]) == (7, 3, "Q2", "4:12")
    assert found["situation"] == "DAL 2nd & 1 at SEA 35"
    assert found["last_play"].startswith("D.Prescott")


def test_a_basketball_game_shows_its_period_and_overtime() -> None:
    details = {"status": "inprogress", "away_points": 101, "home_points": 99, "period": 5, "period_type": "quarter",
               "period_remaining_time": "2:30", "possession": "home-id", "last_play": "Free throw made"}
    found = game_scores.summary("basketball_game", details, {"away-id": "MIA", "home-id": "IND"})
    assert (found["period"], found["clock"], found["situation"]) == ("OT", "2:30", "IND ball")


def test_games_are_read_often_only_while_on_or_about_to_start() -> None:
    now = 1_800_000_000
    assert game_scores.is_on("inprogress", None, now)
    assert not game_scores.is_on("closed", None, now)
    soon = "2027-01-15T08:10:00Z"  # 10 minutes after `now`
    assert game_scores.is_on("scheduled", soon, now)
    assert not game_scores.is_on("scheduled", "2027-01-16T08:00:00Z", now)


def test_reads_every_games_live_data_in_one_batch() -> None:
    seen = []

    def reply(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        if request.url.path.endswith("/milestones"):
            ticker = request.url.params["related_event_ticker"]
            if ticker == "KXNOPE":
                return httpx.Response(200, json={"milestones": []})
            return httpx.Response(200, json={"milestones": [{"id": f"m-{ticker}", "type": "basketball_game",
                                                             "primary_event_tickers": [ticker],
                                                             "details": {"away_team_id": "a", "home_team_id": "h"}}]})
        assert request.url.params.get_list("milestone_ids") == ["m-KXNBAGAME-1"]
        return httpx.Response(200, json={"live_datas": [{"milestone_id": "m-KXNBAGAME-1", "type": "basketball_game",
                                                         "details": {"status": "inprogress", "away_points": 50, "home_points": 48,
                                                                     "period": 3, "period_remaining_time": "5:00", "possession": "a"}}]})

    scores = game_scores.Scores()
    games = [{"symbol": "Heat win", "event_ticker": "KXNBAGAME-1", "away": "MIA", "home": "IND", "start": None},
             {"symbol": "Nope win", "event_ticker": "KXNOPE", "away": "X", "home": "Y", "start": None}]

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(reply)) as client:
            return await scores.read(client, games), await scores.read(client, games)

    first, again = asyncio.run(run())
    assert list(first) == ["Heat win"]
    assert first["Heat win"]["situation"] == "MIA ball" and first["Heat win"]["period"] == "Q3"
    assert again == first
    assert seen.count("/trade-api/v2/milestones") == 2  # each game's milestone is looked up once
    assert scores.any_on(games)
