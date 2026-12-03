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


def pages(markets: str | None = None, predictions: str | None = None, ski: str | None = None) -> dict[str, str]:
    settings = {"MARKETS_PAGE": markets, "PREDICTIONS_PAGE": predictions, "SKI_PAGE": ski}
    return {name: value for name, value in settings.items() if value is not None}


RENDER = {"RENDER": "true"}


@pytest.mark.parametrize(("settings", "modes"), [
    ({}, {}),
    (pages(markets="live"), {"markets": "live"}),
    (pages(predictions="live"), {"predictions": "live"}),
    (pages(ski="live"), {"ski": "live"}),
    (pages(markets="live", ski="live"), {"markets": "live", "ski": "live"}),
    (pages("live", "live", "live"), {"markets": "live", "predictions": "live", "ski": "live"}),
    (pages(markets="simulated", predictions="live"), {"markets": "simulated", "predictions": "live"}),
    (pages("simulated", "simulated"), {"markets": "simulated", "predictions": "simulated"}),
    (pages(" Simulated ", "LIVE"), {"markets": "simulated", "predictions": "live"}),  # case and spaces don't matter
    # Live is never on Render: a live page is off there, not simulated. Simulated is allowed.
    (pages("live", "live", "live") | RENDER, {}),
    (pages("simulated", "live", "live") | RENDER, {"markets": "simulated"}),
    (pages("simulated", "simulated") | RENDER, {"markets": "simulated", "predictions": "simulated"}),
    # Ski Stats has no simulated mode; and anything else leaves a page off.
    (pages(ski="simulated"), {}),
    (pages("off", "1", "true"), {}),
    # The old settings don't turn anything on.
    ({"LOCAL_MARKETS": "1", "LOCAL_PREDICTIONS": "1", "LOCAL_SKI": "1", "LOCAL_PAGES": "1", "PREDICTIONS_LOCAL": "1",
      "PREDICTIONS_ENABLED": "1", "PREDICTIONS_BACKGROUND": "1", "MARKET_DATA_ENABLED": "1", "SNOW_ENABLED": "1",
      "LIFTS_ENABLED": "1"}, {}),
])
def test_each_project_page_only_runs_as_its_setting_says(settings: dict[str, str], modes: dict[str, str]) -> None:
    """Only live pages' code is imported, so no other page can connect to any data provider."""
    code = """
import asyncio, json, sys, app.main
from fastapi.testclient import TestClient
live = app.main.live_pages()
if live:
    # Start them too (nothing connects: the streams wait for someone to open their page).
    async def start():
        for task in sys.modules["app.local_pages"].start(live):
            task.cancel()
    asyncio.run(start())
names = ("app.quotes", "app.predictions", "app.snow", "app.lifts", "app.local_pages",
         "market_data", "prediction_markets", "snow_report", "lift_vertical")
print(json.dumps([[m for m in names if m in sys.modules], sorted(app.main.app.openapi()["paths"]),
                  TestClient(app.main.app).get("/api/pages").json()]))
"""
    ours = ("LOCAL_", "PREDICTIONS_", "MARKET_DATA_", "SNOW_", "LIFTS_", "RENDER", "MARKETS_PAGE", "SKI_PAGE")
    env = {k: v for k, v in os.environ.items() if not k.startswith(ours)} | settings
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    modules, paths, shown = json.loads(result.stdout)

    assert shown == modes
    live = [page for page, mode in modes.items() if mode == "live"]
    expected = {
        "markets": {"app.quotes", "market_data"},
        "predictions": {"app.predictions", "prediction_markets"},
        "ski": {"app.snow", "app.lifts", "snow_report", "lift_vertical"},
    }
    assert set(modules) == set().union(*(expected[page] for page in live), {"app.local_pages"} if live else set())
    prefixes = {"markets": {"quotes"}, "predictions": {"predictions"}, "ski": {"snow", "lifts"}}
    assert {path.split("/")[2] for path in paths} == set().union({"health", "pages"}, *(prefixes[page] for page in live))


def test_the_website_can_ask_how_each_page_is_on() -> None:
    assert client.get("/api/pages").json() == {"markets": "live", "predictions": "live", "ski": "live"}


def test_local_pages_never_start_strava_or_check_the_resorts_or_lift_blog(monkeypatch) -> None:
    from app import lifts, local_pages, predictions, quotes, snow

    started = []

    def job(name: str):
        async def run(*args, **kwargs) -> None:
            started.append(name)
        return run

    monkeypatch.setattr(local_pages, "run_while_watched", job("predictions"))
    monkeypatch.setattr(quotes, "run_market_data_on_demand", job("markets"))
    for module, name in ((lifts, "run_my_laps"), (lifts, "run_routes"), (predictions, "run_predictions"),
                         (lifts, "load_gpx_days")):
        monkeypatch.setattr(module, name, job(name))
    # Put back afterwards.
    monkeypatch.setattr(snow.report, "enabled", True)
    monkeypatch.setattr(lifts.lift_data, "enabled", True)
    monkeypatch.setattr(lifts.snow_history, "fetching", True)
    monkeypatch.setattr(snow, "forecasts_enabled", False)
    monkeypatch.delenv("SNOW_ENABLED", raising=False)
    monkeypatch.delenv("MARKET_DATA_ENABLED", raising=False)

    async def main() -> None:
        await asyncio.gather(*local_pages.start(["markets", "predictions", "ski"]))

    asyncio.run(main())
    assert sorted(started) == ["load_gpx_days", "markets", "predictions"]  # GPX days, not Strava
    assert not snow.report.enabled and not lifts.lift_data.enabled and snow.forecasts_enabled
    assert not lifts.snow_history.fetching  # no SNOTEL or resort requests for the heatmap


def test_local_pages_dont_load_saved_strava_days(tmp_path) -> None:
    """Even with a saved file (here a made-up one), which used to load as soon as app.lifts was imported."""
    code = """
import json, os
from pathlib import Path
from lift_vertical import my_laps
opened = []
real = Path.read_text
def read_text(self, *args, **kwargs):
    if self.name == "saved_days.json":
        opened.append(str(self))
    return real(self, *args, **kwargs)
Path.read_text = read_text
saved = Path(os.environ["LAP_CACHE_FILE"])
my_laps.DEFAULT_CACHE = saved
from app import local_pages, lifts
print(json.dumps([lifts.my_laps.days, lifts.my_laps.latest, lifts.my_laps.file, opened]))
"""
    saved = tmp_path / "saved_days.json"
    saved.write_text("{}", encoding="utf-8")
    env = {**os.environ, "SKI_PAGE": "live", "LAP_CACHE_FILE": str(saved)}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    assert json.loads(result.stdout) == [{}, None, None, []]
