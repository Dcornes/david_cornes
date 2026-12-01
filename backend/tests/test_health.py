import asyncio
import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_health() -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.parametrize(("settings", "on"), [
    ({}, False),
    ({"LOCAL_PAGES": "1"}, True),
    ({"LOCAL_PAGES": "1", "RENDER": "true"}, False),  # never on Render
    ({"LOCAL_PAGES": "0"}, False),
    # The old settings don't turn anything on.
    ({"PREDICTIONS_LOCAL": "1", "PREDICTIONS_ENABLED": "1", "PREDICTIONS_BACKGROUND": "1", "MARKET_DATA_ENABLED": "1",
      "SNOW_ENABLED": "1", "LIFTS_ENABLED": "1"}, False),
])
def test_the_project_pages_only_run_locally_when_asked(settings: dict[str, str], on: bool) -> None:
    """When they're off, their code isn't even imported, so it can't connect to any data provider."""
    code = """
import json, sys, app.main
pages = ("app.quotes", "app.snow", "app.lifts", "app.predictions", "app.local_pages")
data = ("market_data", "snow_report", "lift_vertical", "prediction_markets")
print(json.dumps([[m for m in pages if m in sys.modules], [m for m in data if m in sys.modules],
                  sorted(app.main.app.openapi()["paths"])]))
"""
    ours = ("LOCAL_PAGES", "PREDICTIONS_", "MARKET_DATA_", "SNOW_", "LIFTS_", "RENDER")
    env = {k: v for k, v in os.environ.items() if not k.startswith(ours)} | settings
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    pages, data, paths = json.loads(result.stdout)
    if on:
        assert len(pages) == 5 and len(data) == 4 and "/api/quotes/stream" in paths
    else:
        assert pages == [] and data == [] and paths == ["/api/health"]


def test_local_pages_never_start_strava_or_check_the_resorts_or_lift_blog(monkeypatch) -> None:
    from app import lifts, local_pages, predictions, quotes, snow

    started = []

    def job(name: str):
        async def run(*args, **kwargs) -> None:
            started.append(name)
        return run

    monkeypatch.setattr(local_pages, "run_while_watched", job("predictions"))
    monkeypatch.setattr(quotes, "run_market_data_on_demand", job("markets"))
    for module, name in ((lifts, "run_my_laps"), (lifts, "run_routes"), (predictions, "run_predictions")):
        monkeypatch.setattr(module, name, job(name))
    # Put back afterwards.
    monkeypatch.setattr(snow.report, "enabled", True)
    monkeypatch.setattr(lifts.lift_data, "enabled", True)
    monkeypatch.setattr(snow, "forecasts_enabled", False)
    monkeypatch.delenv("SNOW_ENABLED", raising=False)
    monkeypatch.delenv("MARKET_DATA_ENABLED", raising=False)

    async def main() -> None:
        await asyncio.gather(*local_pages.start())

    asyncio.run(main())
    assert sorted(started) == ["markets", "predictions"]
    assert not snow.report.enabled and not lifts.lift_data.enabled and snow.forecasts_enabled
