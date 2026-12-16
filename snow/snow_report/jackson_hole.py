"""Jackson Hole Mountain Resort: snow and weather from the Bridger-Teton Avalanche Center.

Jackson Hole doesn't allow its own feeds or webcams to be used here, and pointed to the
Bridger-Teton Avalanche Center's 24-hour summary of weather station data instead
(https://bridgertetonavalanchecenter.org/24-hour-summary-of-weather-station-data/).
That page shows a table from view.btjhwxavyproject.com, which answers one morning's
readings for every station as JSON: new snow since the morning before, its water
(SWE), snow depth, season total, temperatures and wind. It's posted once a day, around
5 a.m. Mountain time.

"Last 7 days" adds up the last seven mornings' new snow. Past mornings don't change, so
each is fetched once and kept; after that each refresh fetches only the latest morning.
"""

import asyncio
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx

from .models import DASH, Resort, Table, degrees_f, direction, inches, mph, number, standard_summary, trim

ID = "jackson-hole"
NAME = "Jackson Hole"
WEBSITE = "https://www.jacksonhole.com"
SOURCE = "Bridger-Teton Avalanche Center"
SOURCE_URL = "https://bridgertetonavalanchecenter.org/24-hour-summary-of-weather-station-data/"
API_URL = "https://view.btjhwxavyproject.com/php-api/am_wx.php"
ZONE = ZoneInfo("America/Denver")
DAYS = 7

# BTAC station ids on Jackson Hole's mountain -> our names, in display order.
SNOW_STATIONS = {"2": "Rendezvous Bowl (9,580 ft)", "3": "Raymer (9,360 ft)", "5": "Mid-mountain (8,180 ft)", "6": "Base (6,510 ft)"}
WEATHER_STATIONS = {
    "1": "Summit (10,450 ft)", "2": "Rendezvous Bowl (9,580 ft)", "3": "Raymer (9,360 ft)", "29": "Raymer wind",
    "5": "Mid-mountain (8,180 ft)", "20": "Buffalo Bowl wind (7,970 ft)", "6": "Base (6,510 ft)",
}
MAIN = "2"  # Rendezvous Bowl: the summary's figures, like the resort's own "summit" report
MAIN_NAME = "Rendezvous Bowl"


def water(value) -> str:
    """Snow water equivalent to the hundredth: '0.35' -> '0.35″'."""
    n = number(value)
    return DASH if n is None else f"{n:.2f}".rstrip("0").rstrip(".") + "″"


def stations(day: list[dict]) -> dict[str, dict]:
    """One morning's rows by station id."""
    return {str(row.get("station_id")): row for row in day}


def week_total(days: list[dict[str, dict]], station: str) -> float | None:
    """New snow over the mornings given, at one station; None unless every morning reported it."""
    readings = [number(d.get(station, {}).get("newsnow")) for d in days]
    return None if len(readings) < DAYS or None in readings else sum(readings)


def build(days: list[list[dict]]) -> Resort:
    """From the latest morning's rows back, one list per day (DAYS of them for 'Last 7 days')."""
    if not days or not days[0]:
        raise RuntimeError("No Bridger-Teton station data")
    by_day = [stations(day) for day in days]
    latest = by_day[0]
    main = latest.get(MAIN, {})

    def figure(value, unit=inches) -> tuple[str, str] | None:
        return (unit(value), MAIN_NAME) if number(value) is not None else None

    week = week_total(by_day[:DAYS], MAIN)
    summary = standard_summary(
        figure(main.get("newsnow")), figure(week), figure(main.get("depth")), figure(main.get("ttlsnowfall")),
    )
    snow_rows = []
    for sid, name in SNOW_STATIONS.items():
        row = latest.get(sid)
        if not row:
            continue
        total = week_total(by_day[:DAYS], sid)
        density = number(row.get("density"))
        snow_rows.append([
            name, inches(row.get("newsnow")), inches(total), water(row.get("swe")),
            DASH if density is None else f"{trim(density)}%", inches(row.get("depth")), inches(row.get("ttlsnowfall")),
        ])
    weather_rows = [
        [name, degrees_f(row.get("curtemp")), degrees_f(row.get("maxtemp")), degrees_f(row.get("mintemp")),
         mph(row.get("avewindspd")), direction(row.get("avewinddir")) if number(row.get("avewindspd")) is not None else DASH,
         mph(row.get("maxgust"))]
        for sid, name in WEATHER_STATIONS.items()
        if (row := latest.get(sid))
    ]
    reported = main.get("created_at") or next((r.get("created_at") for r in latest.values() if r.get("created_at")), None)
    return Resort(
        id=ID, name=NAME, website=WEBSITE, source=SOURCE, source_url=SOURCE_URL,
        updated=parse_time(reported),
        summary=summary,
        tables=[
            Table("Snow", ["Station", "Last 24 hours", "Last 7 days", "Water", "Density", "Snow depth", "Season total"],
                  snow_rows or [[DASH] * 7], note="Morning readings; new snow is since the morning before."),
            Table("Weather, last 24 hours", ["Station", "Morning", "High", "Low", "Average wind", "From", "Top gust"],
                  weather_rows or [[DASH] * 7]),
        ],
    )


def parse_time(value: str | None) -> str | None:
    """'2026-12-16 05:05:10.760247-07' -> '2026-12-16T05:05:10-07:00'."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(microsecond=0).isoformat()
    except ValueError:
        return None


# Past mornings, by date: they don't change once posted.
_past: dict[date, list[dict]] = {}


async def fetch_day(client: httpx.AsyncClient, day: date) -> list[dict]:
    response = await client.get(API_URL, params={"action": "getday", "day": day.isoformat()})
    response.raise_for_status()
    return response.json().get("data") or []


async def fetch(client: httpx.AsyncClient, today: date | None = None) -> Resort:
    today = today or datetime.now(ZONE).date()
    latest = await fetch_day(client, today)
    if not latest:  # before this morning's post
        today -= timedelta(days=1)
        latest = await fetch_day(client, today)
    wanted = [today - timedelta(days=n) for n in range(1, DAYS)]
    missing = [d for d in wanted if d not in _past]
    for d, rows in zip(missing, await asyncio.gather(*(fetch_day(client, d) for d in missing))):
        if rows:
            _past[d] = rows
    for d in [d for d in _past if d < wanted[-1]]:
        del _past[d]
    return build([latest, *(_past.get(d, []) for d in wanted)])
