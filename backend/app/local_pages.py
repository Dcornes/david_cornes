"""The project pages with real data ("live"), locally or on the live site. Each has its own
setting, all off by default (see main.page_modes): MARKETS_PAGE=live, PREDICTIONS_PAGE=live and
SKI_PAGE=live. Each page's code is only imported if it's live. (A simulated page needs nothing from
here: the website makes up its prices.)

- crypto, Kalshi and Polymarket prices stream only while their page is open, and aren't saved;
- the ski page fetches the resorts' snow reports and webcams, snow stations, Lift Blog and Open-Meteo
  when someone asks and what's saved is stale (at most hourly for snow), and keeps them in the
  database; the OpenStreetMap lift and run maps are refreshed monthly (SNOW_ENABLED=0: no snow or
  forecast fetching);
- my ski days come from GPX files recorded with Slopes (snow/gpx/new, imported into gpx_days).
"""

import asyncio
import os

from fastapi import Depends, FastAPI

from app.streaming import run_while_watched


def add_routes(app: FastAPI, pages: list[str]) -> None:
    if "markets" in pages:
        from app import quotes

        app.include_router(quotes.router)
    if "predictions" in pages:
        from app import auth
        from trading import routes

        # On the live site every prediction markets route needs signing in (app/auth.py).
        app.include_router(routes.router, dependencies=[Depends(auth.require_login)])
    if "ski" in pages:
        from app import lifts, snow, snow_seasons

        app.include_router(snow.router)
        app.include_router(snow_seasons.router)
        app.include_router(lifts.router)


def start(pages: list[str]) -> list[asyncio.Task]:
    """Start the pages' streams (which wait for someone to open their page) and the ski page's jobs."""
    jobs = []
    if "markets" in pages and os.environ.get("MARKET_DATA_ENABLED", "1") != "0":
        from app import quotes

        jobs.append(quotes.run_market_data_on_demand(quotes.configured_symbols()))
    if "predictions" in pages:
        from trading import broadcaster as bc, price_feeds

        jobs.append(run_while_watched(bc.broadcaster, price_feeds.run_prices, "prediction market prices"))
        jobs.append(price_feeds.keep_orders())  # the trading screen's saved orders (local only)
    if "ski" in pages:
        from app import lifts, snow, snow_seasons

        snow.report.enabled = snow.forecasts_enabled = snow_seasons.enabled = os.environ.get("SNOW_ENABLED", "1") != "0"
        jobs.append(lifts.load_gpx_days())  # my ski days, from GPX files recorded with Slopes
        jobs.append(lifts.run_routes())  # the lift and run maps: the shipped snapshot, refreshed monthly
    return [asyncio.create_task(job) for job in jobs]
