"""Ski area snow totals and webcams for the website.

The fetching lives in snow/snow_report (installed like collector/market_data). Nothing runs in
the background: a request finds the cached report (in memory, or in the database after a
restart) and, if it's over an hour old, refreshes it once in the background. So the resorts'
sites are only asked when someone is looking, at most hourly.
"""

import httpx
from fastapi import APIRouter, HTTPException, Response
from lift_vertical.heatmap import recent_snowfall
from snow_report.resorts import RESORTS, SnowCache, update

from app.stored import StoredValue

MAX_AGE = 60 * 60
cache = SnowCache()


async def fetch(previous: dict | None) -> dict | None:
    """Fetch every resort; one that fails keeps its previous result (marked stale)."""
    if previous and not cache.resorts:
        cache.resorts = {r["id"]: r for r in previous["resorts"]}
        cache.fetched_at = previous["fetched_at"]
    async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "davidcornes.com snow page"}) as client:
        succeeded = await update(cache, client, RESORTS)
    return cache.latest if succeeded else None


report = StoredValue("snow_report_v3", MAX_AGE, fetch)  # v3: the standard four-stat summary

router = APIRouter(prefix="/api/snow", tags=["snow"])


RECENT_MAX_AGE = 3 * 60 * 60
NAMES = {module.ID: module.NAME for module in RESORTS}
NAMES["big-sky"] = "Big Sky"  # the snow report says "Big Sky Resort"; the stations know "Big Sky"
_recent: dict[str, StoredValue] = {}


def recent_for(slug: str) -> StoredValue:
    if slug not in _recent:
        async def fetch(previous: dict | None) -> dict:
            async with httpx.AsyncClient(timeout=30, headers={"User-Agent": "davidcornes.com snow page"}) as client:
                return {"resort": slug, **await recent_snowfall(client, NAMES[slug])}

        _recent[slug] = StoredValue(f"snow_recent:{slug}", RECENT_MAX_AGE, fetch)
        _recent[slug].enabled = report.enabled
    return _recent[slug]


@router.get("/recent")
async def recent_snow(response: Response, resort: str) -> dict:
    """New snow on each of the last 7 mornings at a resort (by id, e.g. bridger-bowl), at most 3 hours old."""
    if resort not in NAMES:
        raise HTTPException(404, f"No resort {resort}.")
    data = await recent_for(resort).get()
    if data is None:
        raise HTTPException(503, "Recent snowfall isn't available yet; try again shortly.")
    response.headers["Cache-Control"] = "public, max-age=1800"
    return data


FORECAST_MAX_AGE = 60 * 60  # Open-Meteo is asked at most hourly per resort
FORECAST_DAYS = 7
# Where each resort's forecast is for: the base area, at mid-mountain elevation (metres), since snow
# changes a lot with height. In the resort's own time zone, so days are the resort's days.
FORECAST_POINTS = {
    "big-sky": (45.2836, -111.4014, 2700, "America/Denver"),
    "bridger-bowl": (45.8174, -110.8966, 2250, "America/Denver"),
    "jackson-hole": (43.5875, -110.8279, 2550, "America/Denver"),
    "grand-targhee": (43.7896, -110.9585, 2650, "America/Denver"),
    "revelstoke": (50.9583, -118.1636, 1500, "America/Vancouver"),
    "palisades-tahoe": (39.1969, -120.2358, 2300, "America/Los_Angeles"),
}
OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
_forecasts: dict[str, StoredValue] = {}
forecasts_enabled = False  # turned on by app/local_pages.py


def parse_forecast(slug: str, body: dict) -> dict:
    """The next FORECAST_DAYS days (from tomorrow) of an Open-Meteo daily forecast."""
    daily = body["daily"]
    days = [
        {"date": date, "inches": round(snow or 0, 1), "high_f": high, "low_f": low}
        for date, snow, high, low in zip(daily["time"], daily["snowfall_sum"], daily["temperature_2m_max"],
                                         daily["temperature_2m_min"])
    ][1:FORECAST_DAYS + 1]  # the first day is today, much of which has passed
    return {
        "resort": slug,
        "source": "Open-Meteo",
        "source_url": "https://open-meteo.com/",
        "elevation_ft": round(FORECAST_POINTS[slug][2] * 3.28084 / 10) * 10,
        "days": days,
        "total_inches": round(sum(d["inches"] for d in days), 1),
    }


def forecast_for(slug: str) -> StoredValue:
    if slug not in _forecasts:
        lat, lon, elevation, timezone = FORECAST_POINTS[slug]

        async def fetch(previous: dict | None) -> dict:
            params = {
                "latitude": lat, "longitude": lon, "elevation": elevation, "timezone": timezone,
                "daily": "snowfall_sum,temperature_2m_max,temperature_2m_min", "forecast_days": FORECAST_DAYS + 1,
                "precipitation_unit": "inch", "temperature_unit": "fahrenheit",
            }
            async with httpx.AsyncClient(timeout=20, headers={"User-Agent": "davidcornes.com snow page"}) as client:
                response = await client.get(OPEN_METEO, params=params)
                response.raise_for_status()
                return parse_forecast(slug, response.json())

        _forecasts[slug] = StoredValue(f"snow_forecast:{slug}", FORECAST_MAX_AGE, fetch)
        _forecasts[slug].enabled = forecasts_enabled
    return _forecasts[slug]


@router.get("/forecast")
async def snow_forecast(response: Response, resort: str) -> dict:
    """Expected new snow on each of the next 7 days at a resort (by id), from Open-Meteo, at most an hour old."""
    if resort not in FORECAST_POINTS:
        raise HTTPException(404, f"No forecast for {resort}.")
    data = await forecast_for(resort).get()
    if data is None:
        raise HTTPException(503, "The snow forecast isn't available yet; try again shortly.")
    response.headers["Cache-Control"] = "public, max-age=1800"
    return data


@router.get("")
async def snow_totals(response: Response) -> dict:
    """Each resort's summary stats, webcams and detail tables, at most an hour old."""
    data = await report.get()
    if data is None:
        raise HTTPException(503, "Snow totals haven't been fetched yet; try again in a minute.")
    response.headers["Cache-Control"] = "public, max-age=300"  # browsers reuse it for 5 minutes
    return data
