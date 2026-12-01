"""The project pages, only for running on your own computer (see main.local_pages_on).

They're off on the live site until each data provider's terms are known to allow it. Even locally:
- crypto, Kalshi and Polymarket prices stream only while their page is open, and aren't saved;
- resort sites and snow stations aren't checked, and neither are Lift Blog and OpenStreetMap (what's
  already saved in the local database can still be shown);
- Strava isn't used at all: it isn't checked, and saved ski days aren't loaded.
Only weather forecasts (Open-Meteo) are fetched, when the ski page asks (SNOW_ENABLED=0: never).
"""

import asyncio
import os

from fastapi import FastAPI

from app import lifts, predictions, quotes, snow
from app.streaming import run_while_watched


def add_routes(app: FastAPI) -> None:
    for page in (quotes, snow, lifts, predictions):
        app.include_router(page.router)


def start() -> list[asyncio.Task]:
    """Turn off what isn't used, and start the streams (which wait for someone to open their page)."""
    snow.report.enabled = lifts.lift_data.enabled = False
    snow.forecasts_enabled = os.environ.get("SNOW_ENABLED", "1") != "0"
    jobs = [run_while_watched(predictions.broadcaster, predictions.run_prices, "prediction market prices")]
    if os.environ.get("MARKET_DATA_ENABLED", "1") != "0":
        jobs.append(quotes.run_market_data_on_demand(quotes.configured_symbols()))
    return [asyncio.create_task(job) for job in jobs]
