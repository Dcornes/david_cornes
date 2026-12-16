from fastapi.testclient import TestClient

from app import snow
from app.main import app


def test_endpoint_returns_cached_report_or_503(monkeypatch) -> None:
    client = TestClient(app)
    monkeypatch.setattr(snow.report, "enabled", False)  # no real fetching in tests
    monkeypatch.setattr(snow.report, "_loaded", True)
    monkeypatch.setattr(snow.report, "data", None)
    assert client.get("/api/snow").status_code == 503

    data = {"fetched_at": "t", "resorts": [{"id": "bridger-bowl", "name": "Bridger Bowl", "summary": []}]}
    monkeypatch.setattr(snow.report, "data", data)
    response = client.get("/api/snow")
    assert response.json() == data and "max-age" in response.headers["cache-control"]


def test_stale_report_is_refreshed_once_in_the_background(monkeypatch) -> None:
    import asyncio
    import time

    calls = []

    async def fetch(previous):
        calls.append(previous)
        await asyncio.sleep(0.01)
        return {"fetched_at": "new", "resorts": []}

    value = snow.StoredValue("test", 60, fetch)
    monkeypatch.setattr(value, "store", lambda: None)

    async def scenario():
        value.data, value.saved_at = {"fetched_at": "old", "resorts": []}, time.time() - 120  # stale
        first = await value.get()  # returns the old data at once and refreshes behind
        second = await value.get()  # a refresh is already running: no second one
        await asyncio.sleep(0.05)
        return first, second, await value.get()

    first, second, third = asyncio.run(scenario())
    assert first["fetched_at"] == "old" and second["fetched_at"] == "old" and third["fetched_at"] == "new"
    assert len(calls) == 1



def test_forecast_is_the_next_seven_days_from_tomorrow() -> None:
    body = {"daily": {
        "time": [f"2026-11-{d}" for d in range(22, 30)],
        "snowfall_sum": [9.9, 0.11, 0.551, None, 0, 0, 2.315, 0],
        "temperature_2m_max": [30] * 8,
        "temperature_2m_min": [10] * 8,
        "wind_gusts_10m_max": [99, 20.5, None, 22, 23, 24, 25, 26],
    }, "hourly": {
        "time": ["2026-11-22T23:00", "2026-11-23T00:00", "2026-11-23T14:00", "2026-11-23T15:00", "2026-11-24T00:00", "2026-11-25T00:00"],
        "freezing_level_height": [12000, 6000.2, 7100.6, None, None, 0],
    }}
    forecast = snow.parse_forecast("big-sky", body)
    assert [d["date"] for d in forecast["days"]] == [f"2026-11-{d}" for d in range(23, 30)]  # today (22nd) left out
    assert [d["inches"] for d in forecast["days"]] == [0.1, 0.6, 0, 0, 0, 2.3, 0]
    assert [d["gust_mph"] for d in forecast["days"]] == [20.5, None, 22, 23, 24, 25, 26]
    # Each day's highest; None without any hours. (0 is a real level.)
    assert [d["freezing_level_ft"] for d in forecast["days"]] == [7101, None, 0, None, None, None, None]
    assert forecast["total_inches"] == 3.0
    assert forecast["elevation_ft"] == 8860  # 2,700 m
    assert forecast["source"] == "Open-Meteo"


def test_forecast_for_an_unknown_resort_is_404() -> None:
    from fastapi.testclient import TestClient

    assert TestClient(app).get("/api/snow/forecast?resort=nowhere").status_code == 404


def test_every_ski_stats_resort_has_a_forecast_point() -> None:
    assert set(snow.FORECAST_POINTS) == {"big-sky", "bridger-bowl", "jackson-hole", "grand-targhee", "revelstoke",
                                         "palisades-tahoe"}


def test_all_forecasts_leave_out_any_that_arent_available(monkeypatch) -> None:
    from fastapi.testclient import TestClient

    found: dict[str, dict] = {}

    class Stored:
        async def get(self) -> dict | None:
            return {"forecasts": found} if found else None

    monkeypatch.delenv("SKI_RESORTS", raising=False)
    monkeypatch.setattr(snow, "forecasts", Stored())
    client = TestClient(app)
    found.update({slug: {"resort": slug} for slug in snow.FORECAST_POINTS})
    response = client.get("/api/snow/forecasts")
    assert [f["resort"] for f in response.json()["forecasts"]] == list(snow.FORECAST_POINTS)
    assert response.headers["cache-control"] == "public, max-age=1800"
    assert client.get("/api/snow/forecast?resort=revelstoke").json() == {"resort": "revelstoke"}
    del found["big-sky"]
    response = client.get("/api/snow/forecasts")
    assert "big-sky" not in [f["resort"] for f in response.json()["forecasts"]]
    assert response.headers["cache-control"] == "public, max-age=60"  # so it's soon tried again
    assert client.get("/api/snow/forecast?resort=big-sky").status_code == 503
    found.clear()
    assert client.get("/api/snow/forecasts").status_code == 503


def test_every_shown_resort_is_forecast_in_one_request(monkeypatch) -> None:
    import asyncio

    import httpx

    monkeypatch.setenv("SKI_RESORTS", "big-sky,revelstoke")
    asked = []

    def place(day_inches: float) -> dict:
        days = ["2026-12-16", "2026-12-17"]
        return {"daily": {"time": days, "snowfall_sum": [0, day_inches], "temperature_2m_max": [20, 21],
                          "temperature_2m_min": [5, 6], "wind_gusts_10m_max": [30, 31]},
                "hourly": {"time": ["2026-12-17T12:00"], "freezing_level_height": [5000]}}

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, json=[place(3), place(7)])

    client = httpx.AsyncClient(transport=httpx.MockTransport(answer))
    monkeypatch.setattr(snow, "shared_client", lambda *args: client)
    data = asyncio.run(snow.fetch_forecasts(None))
    assert len(asked) == 1
    assert asked[0]["latitude"] == "45.2836,50.9583" and asked[0]["timezone"] == "America/Denver,America/Vancouver"
    assert {slug: f["total_inches"] for slug, f in data["forecasts"].items()} == {"big-sky": 3, "revelstoke": 7}


def test_failed_refreshes_wait_longer_each_time(monkeypatch) -> None:
    import asyncio

    from app import stored

    async def fail(previous):
        raise RuntimeError("429")

    value = stored.StoredValue("test", 60, fail)
    value._loaded = True
    waits = []
    for _ in range(6):
        asyncio.run(value._refresh())
        waits.append(value.retry_wait() // 60)
    assert waits == [5, 10, 20, 40, 60, 60]

    async def succeed(previous):
        return {"ok": True}

    value.fetch = succeed
    monkeypatch.setattr(value, "store", lambda: None)
    asyncio.run(value._refresh())
    assert value.retry_wait() == 0 and value.data == {"ok": True}
