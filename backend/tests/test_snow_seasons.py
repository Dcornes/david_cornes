from datetime import date, timedelta

from fastapi.testclient import TestClient

from app import snow_seasons
from app.main import app

STATION_A = ("1:MT:SNTL", "A", 8000)
STATION_B = ("2:MT:SNTL", "B", 7000)


def test_each_season_comes_from_the_first_station_with_enough_readings() -> None:
    today = date(2026, 1, 10)
    begin = date(2025, 10, 1)
    so_far = [begin + timedelta(days=i) for i in range((today - begin).days + 1)]
    a = {d: 30.0 for d in so_far[:5]}  # A has hardly any readings this season
    b = {d: 40.4 for d in so_far}
    b[date(2021, 10, 2)] = 2.0  # an earlier season, which A has nothing for either
    rows = snow_seasons.season_rows([(STATION_A, a), (STATION_B, b)], today)

    assert [r["season"] for r in rows] == [2025]  # earlier seasons have too few readings everywhere
    row = rows[0]
    assert row["label"] == "2025–26" and row["station"] == "B" and row["station_url"].endswith("sitenum=2")
    assert len(row["depths"]) == snow_seasons.SEASON_DAYS
    assert row["depths"][0] == 40 and row["depths"][len(so_far)] is None  # rounded; nothing after today


def test_endpoint_404s_without_a_snotel_station_and_serves_what_is_stored(monkeypatch) -> None:
    client = TestClient(app)
    assert client.get("/api/snow/seasons", params={"resort": "revelstoke"}).status_code == 404
    assert client.get("/api/snow/seasons", params={"resort": "nowhere"}).status_code == 404

    value = snow_seasons.seasons_for("big-sky")
    data = {"resort": "big-sky", "season_start": "10-01", "seasons": []}
    monkeypatch.setattr(value, "enabled", False)
    monkeypatch.setattr(value, "_loaded", True)
    monkeypatch.setattr(value, "data", data)
    response = client.get("/api/snow/seasons", params={"resort": "big-sky"})
    assert response.status_code == 200 and response.json() == data
