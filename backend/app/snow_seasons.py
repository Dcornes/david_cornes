"""Snow depth through each of the last few seasons at a resort, for the ski page's 3D chart.

Daily snow depth (the station's midnight reading) from the resort's SNOTEL station, one request per
station for every season at once, kept for 6 hours (only the current season changes, once a day).
Resorts without a SNOTEL station (Revelstoke's is in BC) have none.
"""

from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Response
from lift_vertical.heatmap import AWDB_URL, SNOW_STATIONS, STATION_PAGE, season_of

from app.http_clients import shared_client
from app.snow import NAMES, USER_AGENT
from app.stored import StoredValue

SEASONS = 6
SEASON_START = (10, 1)  # October 1
SEASON_DAYS = 273  # to June 30
MIN_READINGS = 0.5  # of a season's days so far, or the next station is tried
MAX_AGE = 6 * 60 * 60

router = APIRouter(prefix="/api/snow", tags=["snow"])
enabled = False  # turned on by app/local_pages.py
_seasons: dict[str, StoredValue] = {}


def season_begin(season: int) -> date:
    return date(season, *SEASON_START)


async def daily_depths(triplet: str, begin: date, end: date) -> dict[date, float]:
    params = {"stationTriplets": triplet, "elements": "SNWD", "duration": "DAILY",
              "beginDate": f"{begin:%Y-%m-%d}", "endDate": f"{end:%Y-%m-%d}"}
    response = await shared_client(USER_AGENT, 60).get(AWDB_URL, params=params)
    response.raise_for_status()
    depths = {}
    for station in response.json():
        for element in station.get("data", []):
            for point in element.get("values", []):
                if point.get("value") is not None:
                    depths[date.fromisoformat(point["date"][:10])] = float(point["value"])
    return depths


def season_rows(by_station: list[tuple[tuple, dict[date, float]]], today: date) -> list[dict]:
    """Each season's daily depths (None where there's no reading), from the first station with
    enough readings that season."""
    current = season_of(today)
    rows = []
    for season in range(current - SEASONS + 1, current + 1):
        begin = season_begin(season)
        days = [begin + timedelta(days=i) for i in range(SEASON_DAYS)]
        so_far = [d for d in days if d <= today]
        for (triplet, name, elevation), depths in by_station:
            values = [depths.get(d) for d in days]
            if so_far and sum(v is not None for v in values[: len(so_far)]) >= MIN_READINGS * len(so_far):
                rows.append({
                    "season": season,
                    "label": f"{season}–{str(season + 1)[2:]}",
                    "station": name,
                    "elevation_ft": elevation,
                    "station_url": STATION_PAGE.format(number=triplet.split(":")[0]),
                    "depths": [None if v is None else round(v) for v in values],
                })
                break
    return rows


def seasons_for(slug: str) -> StoredValue:
    if slug not in _seasons:
        stations = [s for s in SNOW_STATIONS[NAMES[slug]] if not s[0].startswith("bc:")]

        async def fetch(previous: dict | None) -> dict:
            today = date.today()
            begin = season_begin(season_of(today) - SEASONS + 1)
            by_station = [(station, await daily_depths(station[0], begin, today)) for station in stations]
            return {"resort": slug, "season_start": f"{SEASON_START[0]:02d}-{SEASON_START[1]:02d}",
                    "seasons": season_rows(by_station, today)}

        _seasons[slug] = StoredValue(f"snow_seasons:{slug}", MAX_AGE, fetch)
        _seasons[slug].enabled = enabled
    return _seasons[slug]


def has_seasons(slug: str) -> bool:
    return slug in NAMES and any(not s[0].startswith("bc:") for s in SNOW_STATIONS.get(NAMES[slug], []))


@router.get("/seasons")
async def snow_seasons(response: Response, resort: str) -> dict:
    """Daily snow depth (inches) through each of the last 6 seasons at a resort, from SNOTEL."""
    if not has_seasons(resort):
        raise HTTPException(404, f"No season history for {resort}.")
    data = await seasons_for(resort).get()
    if data is None:
        raise HTTPException(503, "Season history isn't available yet; try again shortly.")
    response.headers["Cache-Control"] = "public, max-age=3600"
    return data
