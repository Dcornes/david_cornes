from fastapi.testclient import TestClient

from app import lifts
from app.main import app


def test_endpoint_returns_latest_or_503(monkeypatch) -> None:
    client = TestClient(app)  # not started as a context manager, so no background fetching
    monkeypatch.setattr(lifts.lift_data, "enabled", False)  # no real fetching in tests
    monkeypatch.setattr(lifts.lift_data, "_loaded", True)
    monkeypatch.setattr(lifts.lift_data, "data", None)
    assert client.get("/api/lifts").status_code == 503

    data = {"fetched_at": "t", "source": "s", "resorts": [], "failed": [], "lifts": []}
    monkeypatch.setattr(lifts.lift_data, "data", data)
    assert client.get("/api/lifts").json() == data


def test_heatmap_publishes_counts_without_dates(monkeypatch) -> None:
    from lift_vertical.day_store import SkiDay
    from lift_vertical.laps import Ride

    client = TestClient(app)
    ride = [Ride("Ramcharger 8", 0.0, 500.0, 300.0, 2.0)]
    monkeypatch.setattr(lifts.my_laps, "days", {1: SkiDay("Big Sky", ride, [], "2025-01-02", {"7": 2})})
    snow = lifts.heatmap.SnowHistory()
    snow.snow = {("Big Sky", "2025-01-02"): 11.0}
    monkeypatch.setattr(lifts, "snow_history", snow)
    body = client.get("/api/lifts/heatmap", params={"resort": "Big Sky", "min_snow": 8}).json()
    assert body["counts"] == {"7": 2} and body["days"] == 1 and "2025" not in str(body)
    assert client.get("/api/lifts/heatmap", params={"min_snow": 12}).json()["counts"] == {}
    assert client.get("/api/lifts/heatmap", params={"resort": "Nowhere"}).status_code == 404

    runs = client.get("/api/lifts/heatmap/runs").json()
    assert runs["resort"] == "Big Sky" and len(runs["runs"]) > 100


def test_ski_days_come_from_gpx_files(monkeypatch, tmp_path) -> None:
    """Made-up GPX days (no database here), for the lap times and heatmap. Nothing is fetched."""
    import asyncio
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lifts" / "tests"))
    from test_gpx_days import EVENING, LIFTS, gpx, made_up_day

    from lift_vertical import gpx_days

    for i in range(2):
        (tmp_path / f"day {i}.gpx").write_text(gpx(made_up_day(), EVENING.replace(day=10 + i)), encoding="utf-8")
    monkeypatch.setattr(lifts.GpxDays, "from_env", classmethod(lambda cls: None))
    monkeypatch.setattr(lifts.PostgresDays, "from_env", classmethod(lambda cls: None))
    monkeypatch.setattr(gpx_days, "bundled_lifts", lambda: LIFTS)  # the made-up lift
    monkeypatch.setattr(lifts, "my_laps", lifts.MyLapsCache())
    snow = lifts.heatmap.SnowHistory()
    snow.fetching = False
    monkeypatch.setattr(lifts, "snow_history", snow)

    def no_requests(*args, **kwargs):
        raise AssertionError("nothing should be fetched")

    monkeypatch.setattr(lifts.httpx.AsyncClient, "send", no_requests)
    asyncio.run(lifts.load_gpx_days(tmp_path))

    client = TestClient(app)
    mine = client.get("/api/lifts/mine").json()
    assert (mine["days"], mine["rides"], mine["laps"]) == (2, 6, 4)  # 3 rides and 2 laps a day
    assert [lift["lift"] for lift in mine["lifts"]] == ["Bridger"]
    body = client.get("/api/lifts/heatmap", params={"resort": "Bridger Bowl", "min_snow": 0})
    assert body.status_code == 200 and body.json()["days_with_runs"] == 2
    assert body.json()["days_unknown_snow"] == 2  # no saved snow, and none fetched
