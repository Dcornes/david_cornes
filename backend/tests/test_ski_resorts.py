"""SKI_RESORTS: the ski page with only some resorts (the others pending permission)."""

from fastapi.testclient import TestClient

from app import lifts, ski_resorts, snow
from app.main import app


def test_every_resort_is_shown_when_unset(monkeypatch) -> None:
    monkeypatch.delenv("SKI_RESORTS", raising=False)
    assert ski_resorts.shown_ids() == list(ski_resorts.NAMES) and not ski_resorts.limited()
    assert ski_resorts.shown_name(None)  # a day at no known resort counts too
    monkeypatch.setenv("SKI_RESORTS", "nowhere")  # names none it knows
    assert not ski_resorts.limited()


def test_only_the_resorts_on_show_are_served(monkeypatch) -> None:
    monkeypatch.setenv("SKI_RESORTS", " Big-Sky ,nowhere")
    assert ski_resorts.shown_ids() == ["big-sky"] and ski_resorts.limited()
    assert ski_resorts.shown_name("Big Sky") and not ski_resorts.shown_name("Bridger Bowl") and not ski_resorts.shown_name(None)
    client = TestClient(app)
    assert client.get("/api/snow/resorts").json() == {"shown": ["big-sky"], "more_pending": True}

    # Snow totals saved before the change still leave the others out.
    monkeypatch.setattr(snow.report, "enabled", False)
    monkeypatch.setattr(snow.report, "_loaded", True)
    monkeypatch.setattr(snow.report, "data", {"fetched_at": "t", "resorts": [{"id": "big-sky"}, {"id": "bridger-bowl"}]})
    assert [r["id"] for r in client.get("/api/snow").json()["resorts"]] == ["big-sky"]
    assert client.get("/api/snow/forecast", params={"resort": "bridger-bowl"}).status_code == 404
    assert client.get("/api/snow/recent", params={"resort": "jackson-hole"}).status_code == 404
    assert client.get("/api/snow/seasons", params={"resort": "bridger-bowl"}).status_code == 404

    monkeypatch.setattr(lifts.lift_data, "enabled", False)
    monkeypatch.setattr(lifts.lift_data, "_loaded", True)
    monkeypatch.setattr(lifts.lift_data, "data", {"fetched_at": "t", "source": "s", "resorts": ["Big Sky", "Bridger Bowl"], "failed": [],
                                                  "lifts": [{"resort": "Big Sky"}, {"resort": "Bridger Bowl"}]})
    body = client.get("/api/lifts").json()
    assert body["resorts"] == ["Big Sky"] and body["lifts"] == [{"resort": "Big Sky"}]
    assert client.get("/api/lifts/heatmap", params={"resort": "Bridger Bowl"}).status_code == 404
    assert client.get("/api/lifts/heatmap/runs", params={"resort": "Bridger Bowl"}).status_code == 404
    assert client.get("/api/lifts/heatmap/runs").json()["resorts"] == ["Big Sky"]


def test_only_the_shown_resorts_are_fetched(monkeypatch) -> None:
    import asyncio

    monkeypatch.setenv("SKI_RESORTS", "big-sky")
    fetched = []

    async def update(cache, client, resorts):
        fetched.extend(m.ID for m in resorts)
        return 0

    monkeypatch.setattr(snow, "update", update)
    monkeypatch.setattr(snow, "cache", snow.SnowCache())
    asyncio.run(snow.fetch(None))
    assert fetched == ["big-sky"]
