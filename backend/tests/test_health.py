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


MARKETS, PREDICTIONS, SKI = {"LOCAL_MARKETS": "1"}, {"LOCAL_PREDICTIONS": "1"}, {"LOCAL_SKI": "1"}


@pytest.mark.parametrize(("settings", "on"), [
    ({}, []),
    (MARKETS, ["markets"]),
    (PREDICTIONS, ["predictions"]),
    (SKI, ["ski"]),
    (MARKETS | SKI, ["markets", "ski"]),
    (MARKETS | PREDICTIONS | SKI, ["markets", "predictions", "ski"]),
    (MARKETS | PREDICTIONS | SKI | {"RENDER": "true"}, []),  # never on Render
    ({"LOCAL_MARKETS": "0", "LOCAL_PREDICTIONS": "", "LOCAL_SKI": "true"}, []),  # only "1" turns one on
    # The old settings don't turn anything on.
    ({"LOCAL_PAGES": "1", "PREDICTIONS_LOCAL": "1", "PREDICTIONS_ENABLED": "1", "PREDICTIONS_BACKGROUND": "1",
      "MARKET_DATA_ENABLED": "1", "SNOW_ENABLED": "1", "LIFTS_ENABLED": "1"}, []),
])
def test_each_project_page_only_runs_locally_when_its_setting_is_on(settings: dict[str, str], on: list[str]) -> None:
    """The code of a page that's off isn't even imported, so it can't connect to any data provider."""
    code = """
import asyncio, json, sys, app.main
asked = app.main.local_pages_on()
if asked:
    # Start them too (nothing connects: the streams wait for someone to open their page).
    async def start():
        for task in sys.modules["app.local_pages"].start(asked):
            task.cancel()
    asyncio.run(start())
names = ("app.quotes", "app.predictions", "app.snow", "app.lifts", "app.local_pages",
         "market_data", "prediction_markets", "snow_report", "lift_vertical")
print(json.dumps([[m for m in names if m in sys.modules], sorted(app.main.app.openapi()["paths"])]))
"""
    ours = ("LOCAL_", "PREDICTIONS_", "MARKET_DATA_", "SNOW_", "LIFTS_", "RENDER")
    env = {k: v for k, v in os.environ.items() if not k.startswith(ours)} | settings
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    modules, paths = json.loads(result.stdout)

    expected = {
        "markets": {"app.quotes", "market_data"},
        "predictions": {"app.predictions", "prediction_markets"},
        "ski": {"app.snow", "app.lifts", "snow_report", "lift_vertical"},
    }
    assert set(modules) == set().union(*(expected[page] for page in on), {"app.local_pages"} if on else set())
    prefixes = {"markets": {"quotes"}, "predictions": {"predictions"}, "ski": {"snow", "lifts"}}
    assert {path.split("/")[2] for path in paths} == set().union(
        {"health"}, *(prefixes[page] for page in on), {"local-pages"} if on else set())


def test_the_website_can_ask_which_pages_are_on() -> None:
    assert client.get("/api/local-pages").json() == ["markets", "predictions", "ski"]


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
        await asyncio.gather(*local_pages.start(["markets", "predictions", "ski"]))

    asyncio.run(main())
    assert sorted(started) == ["markets", "predictions"]
    assert not snow.report.enabled and not lifts.lift_data.enabled and snow.forecasts_enabled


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
    env = {**os.environ, "LOCAL_SKI": "1", "LAP_CACHE_FILE": str(saved)}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env)
    assert json.loads(result.stdout) == [{}, None, None, []]
