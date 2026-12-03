"""The project pages with real data ("live"), only for running on your own computer. Each has its
own setting, all off by default (see main.page_modes): MARKETS_PAGE=live, PREDICTIONS_PAGE=live and
SKI_PAGE=live. Each page's code is only imported if it's live, so the others can't connect to
anything. (A simulated page needs nothing from here: the website makes up its prices.)

They're off on the live site until each data provider's terms are known to allow it. Even locally:
- crypto, Kalshi and Polymarket prices stream only while their page is open, and aren't saved;
- resort sites and snow stations aren't checked, and neither are Lift Blog and OpenStreetMap (what's
  already saved in the local database can still be shown);
- Strava isn't used at all: it isn't checked, and the ski days saved from it aren't loaded. My ski
  days come from GPX files recorded with Slopes instead (snow/gpx, imported into gpx_days).
Only weather forecasts (Open-Meteo) are fetched, when the ski page asks (SNOW_ENABLED=0: never).
"""

import asyncio
import os

from fastapi import FastAPI

from app.streaming import run_while_watched


def add_routes(app: FastAPI, pages: list[str]) -> None:
    if "markets" in pages:
        from app import quotes

        app.include_router(quotes.router)
    if "predictions" in pages:
        from app import predictions

        app.include_router(predictions.router)
    if "ski" in pages:
        from app import lifts, snow

        app.include_router(snow.router)
        app.include_router(lifts.router)


def start(pages: list[str]) -> list[asyncio.Task]:
    """Start the pages' streams (which wait for someone to open their page), and turn off the parts
    of the ski page that aren't used."""
    jobs = []
    if "markets" in pages and os.environ.get("MARKET_DATA_ENABLED", "1") != "0":
        from app import quotes

        jobs.append(quotes.run_market_data_on_demand(quotes.configured_symbols()))
    if "predictions" in pages:
        from app import predictions

        jobs.append(run_while_watched(predictions.broadcaster, predictions.run_prices, "prediction market prices"))
    if "ski" in pages:
        from app import lifts, snow

        snow.report.enabled = lifts.lift_data.enabled = lifts.snow_history.fetching = False
        snow.forecasts_enabled = os.environ.get("SNOW_ENABLED", "1") != "0"
        jobs.append(lifts.load_gpx_days())  # my ski days, from GPX files recorded with Slopes (not Strava)
    return [asyncio.create_task(job) for job in jobs]
