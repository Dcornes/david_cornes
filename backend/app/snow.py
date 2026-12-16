"""Ski area snow totals and webcams for the website.

The fetching lives in snow/snow_report (installed like collector/market_data). Nothing runs in
the background: a request finds the cached report (in memory, or in the database after a
restart) and, if it's over an hour old, refreshes it once in the background. So the resorts'
sites are only asked when someone is looking, at most hourly.
"""

from fastapi import APIRouter, HTTPException, Response
from lift_vertical.heatmap import recent_snowfall
from snow_report.resorts import RESORTS, SnowCache, update

from app import ski_resorts

from app.http_clients import shared_client
from app.stored import StoredValue

MAX_AGE = 60 * 60
USER_AGENT = "davidcornes.com snow page"
cache = SnowCache()


async def fetch(previous: dict | None) -> dict | None:
    """Fetch every resort; one that fails keeps its previous result (marked stale)."""
    if previous and not cache.resorts:
        cache.resorts = {r["id"]: r for r in previous["resorts"]}
        cache.fetched_at = previous["fetched_at"]
    succeeded = await update(cache, shared_client(USER_AGENT, 20), [m for m in RESORTS if ski_resorts.shown(m.ID)])
    return cache.latest if succeeded else None


report = StoredValue("snow_report_v4", MAX_AGE, fetch)  # v4: Jackson Hole from the Bridger-Teton Avalanche Center, without its webcams

router = APIRouter(prefix="/api/snow", tags=["snow"])


RECENT_MAX_AGE = 3 * 60 * 60
NAMES = {module.ID: module.NAME for module in RESORTS}
NAMES["big-sky"] = "Big Sky"  # the snow report says "Big Sky Resort"; the stations know "Big Sky"
_recent: dict[str, StoredValue] = {}


def recent_for(slug: str) -> StoredValue:
    if slug not in _recent:
        async def fetch(previous: dict | None) -> dict:
            return {"resort": slug, **await recent_snowfall(shared_client(USER_AGENT, 30), NAMES[slug])}

        _recent[slug] = StoredValue(f"snow_recent:{slug}", RECENT_MAX_AGE, fetch)
        _recent[slug].enabled = report.enabled
    return _recent[slug]


@router.get("/recent")
async def recent_snow(response: Response, resort: str) -> dict:
    """New snow on each of the last 7 mornings at a resort (by id, e.g. bridger-bowl), at most 3 hours old."""
    if resort not in NAMES or not ski_resorts.shown(resort):
        raise HTTPException(404, f"No resort {resort}.")
    data = await recent_for(resort).get()
    if data is None:
        raise HTTPException(503, "Recent snowfall isn't available yet; try again shortly.")
    response.headers["Cache-Control"] = "public, max-age=1800"
    return data


# Open-Meteo is asked for every resort on show in one request, at most every 3 hours: its free limits
# are per IP address, and the live site's (on Render) is shared, so few requests get through.
FORECAST_MAX_AGE = 3 * 60 * 60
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



def parse_forecast(slug: str, body: dict) -> dict:
    """The next FORECAST_DAYS days (from tomorrow) of an Open-Meteo daily forecast."""
    daily, hourly = body["daily"], body["hourly"]
    freezing: dict[str, float] = {}  # date -> its highest freezing level (feet; some hours can be missing)
    for hour, feet in zip(hourly["time"], hourly["freezing_level_height"]):
        if feet is not None:
            freezing[hour[:10]] = max(feet, freezing.get(hour[:10], feet))
    days = [
        {"date": date, "inches": round(snow or 0, 1), "high_f": high, "low_f": low, "gust_mph": gust,
         "freezing_level_ft": round(freezing[date]) if date in freezing else None}
        for date, snow, high, low, gust in zip(daily["time"], daily["snowfall_sum"], daily["temperature_2m_max"],
                                               daily["temperature_2m_min"], daily["wind_gusts_10m_max"])
    ][1:FORECAST_DAYS + 1]  # the first day is today, much of which has passed
    return {
        "resort": slug,
        "source": "Open-Meteo",
        "source_url": "https://open-meteo.com/",
        "elevation_ft": round(FORECAST_POINTS[slug][2] * 3.28084 / 10) * 10,
        "days": days,
        "total_inches": round(sum(d["inches"] for d in days), 1),
    }


async def fetch_forecasts(previous: dict | None) -> dict:
    """Every shown resort's forecast, from one Open-Meteo request (a list of places, in order)."""
    slugs = [slug for slug in FORECAST_POINTS if ski_resorts.shown(slug)]
    points = [FORECAST_POINTS[slug] for slug in slugs]
    params = {
        **{name: ",".join(str(p[i]) for p in points) for i, name in enumerate(("latitude", "longitude", "elevation", "timezone"))},
        "daily": "snowfall_sum,temperature_2m_max,temperature_2m_min,wind_gusts_10m_max",
        "hourly": "freezing_level_height", "forecast_days": FORECAST_DAYS + 1,
        # (Inches for snow also makes heights feet.)
        "precipitation_unit": "inch", "temperature_unit": "fahrenheit", "wind_speed_unit": "mph",
    }
    response = await shared_client(USER_AGENT, 20).get(OPEN_METEO, params=params)
    response.raise_for_status()
    body = response.json()
    places = body if isinstance(body, list) else [body]  # one place comes back on its own
    return {"forecasts": {slug: parse_forecast(slug, place) for slug, place in zip(slugs, places, strict=True)}}


# v3: every resort in one entry (v2 had one per resort)
forecasts = StoredValue("snow_forecasts_v3", FORECAST_MAX_AGE, fetch_forecasts)
forecasts.enabled = False  # turned on by app/local_pages.py


async def shown_forecasts() -> dict[str, dict]:
    """slug -> forecast, for the resorts on show that have one."""
    data = await forecasts.get()
    return {slug: f for slug, f in (data or {}).get("forecasts", {}).items() if ski_resorts.shown(slug)}


@router.get("/forecast")
async def snow_forecast(response: Response, resort: str) -> dict:
    """Expected new snow on each of the next 7 days at a resort (by id), from Open-Meteo, at most an hour old."""
    if resort not in FORECAST_POINTS or not ski_resorts.shown(resort):
        raise HTTPException(404, f"No forecast for {resort}.")
    data = (await shown_forecasts()).get(resort)
    if data is None:
        raise HTTPException(503, "The snow forecast isn't available yet; try again shortly.")
    response.headers["Cache-Control"] = "public, max-age=1800"
    return data


@router.get("/forecasts")
async def snow_forecasts(response: Response) -> dict:
    """Every resort's forecast, as /forecast gives it, to compare them. Any that aren't available are left out."""
    slugs = [slug for slug in FORECAST_POINTS if ski_resorts.shown(slug)]
    found = await shown_forecasts()
    if not found:
        raise HTTPException(503, "The snow forecasts aren't available yet; try again shortly.")
    # One that's missing may be back soon, so only a full set is kept for long.
    response.headers["Cache-Control"] = f"public, max-age={1800 if len(found) == len(slugs) else 60}"
    return {"forecasts": [found[slug] for slug in slugs if slug in found]}


@router.get("/resorts")
def resorts_shown() -> dict:
    """The resorts on the ski page (SKI_RESORTS), and whether more are pending (left out for now)."""
    return {"shown": ski_resorts.shown_ids(), "more_pending": ski_resorts.limited()}


@router.get("")
async def snow_totals(response: Response) -> dict:
    """Each resort's summary stats, webcams and detail tables, at most an hour old."""
    data = await report.get()
    if data is None:
        raise HTTPException(503, "Snow totals haven't been fetched yet; try again in a minute.")
    response.headers["Cache-Control"] = "public, max-age=300"  # browsers reuse it for 5 minutes
    # A resort taken off the page since it was saved isn't shown.
    return {**data, "resorts": [r for r in data["resorts"] if ski_resorts.shown(r["id"])]}
