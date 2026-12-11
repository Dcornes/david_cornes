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
    # Both are allowed on Render too.
    (pages("live", "live", "live") | RENDER, {"markets": "live", "predictions": "live", "ski": "live"}),
    (pages("simulated", "live", "live") | RENDER, {"markets": "simulated", "predictions": "live", "ski": "live"}),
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
names = ("app.quotes", "trading.routes", "app.snow", "app.lifts", "app.local_pages",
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
        "predictions": {"trading.routes", "prediction_markets"},
        "ski": {"app.snow", "app.lifts", "snow_report", "lift_vertical"},
    }
    assert set(modules) == set().union(*(expected[page] for page in live), {"app.local_pages"} if live else set())
    prefixes = {"markets": {"quotes"}, "predictions": {"predictions", "auth"}, "ski": {"snow", "lifts"}}
    assert {path.split("/")[2] for path in paths} == set().union({"health", "pages"}, *(prefixes[page] for page in live))


def test_the_website_can_ask_how_each_page_is_on() -> None:
    assert client.get("/api/pages").json() == {"markets": "live", "predictions": "live", "ski": "live"}


def test_the_live_ski_page_fetches_its_sources(monkeypatch) -> None:
    from app import lifts, local_pages, quotes, snow
    from trading import price_feeds

    started = []

    def job(name: str):
        async def run(*args, **kwargs) -> None:
            started.append(name)
        return run

    monkeypatch.setattr(local_pages, "run_while_watched", job("predictions"))
    monkeypatch.setattr(quotes, "run_market_data_on_demand", job("markets"))
    for module, name in ((lifts, "run_routes"), (price_feeds, "run_predictions"),
                         (lifts, "load_gpx_days"), (price_feeds, "keep_orders")):
        monkeypatch.setattr(module, name, job(name))
    # Put back afterwards.
    monkeypatch.setattr(snow.report, "enabled", False)
    monkeypatch.setattr(snow, "forecasts_enabled", False)
    monkeypatch.delenv("SNOW_ENABLED", raising=False)
    monkeypatch.delenv("MARKET_DATA_ENABLED", raising=False)

    async def main() -> None:
        await asyncio.gather(*local_pages.start(["markets", "predictions", "ski"]))

    asyncio.run(main())
    assert sorted(started) == ["keep_orders", "load_gpx_days", "markets", "predictions", "run_routes"]
    assert snow.report.enabled and lifts.lift_data.enabled and snow.forecasts_enabled
    assert lifts.snow_history.fetching  # SNOTEL and Bridger Bowl's reports for the heatmap
