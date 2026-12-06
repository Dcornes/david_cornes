"""An analysed ski day (SkiDay), and the Postgres tables for daily new snow and cached responses,
so they survive deploys (Render's disk is wiped on each one). Set DATABASE_URL to use them.

A day has the resort, the lift rides and laps found in it, the runs skied (OpenStreetMap way id ->
descents), where I went as a 10 m grid of cells around the resort (no raw GPS points or times), and
the date. The days themselves are kept in the gpx_days table (gpx_days.py). The site only
publishes totals over many days.
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass

from .laps import Lap, Ride


@dataclass
class SkiDay:
    resort: str | None
    rides: list[Ride]
    laps: list[Lap]
    date: str | None = None  # local date, "2025-01-31"
    runs: dict[str, int] | None = None  # OSM piste way id -> descents on it; None until worked out
    heat: list[list[int]] | None = None  # [x, y, passes] per 10 m grid cell around the resort; None until worked out


# The tables (snow_days, snow_depths, cache_entries) are created and changed by the website's
# database migrations (backend/migrations), which run when the backend starts.

SNOW_UPSERT = """
INSERT INTO snow_days (resort, day, window_hours, new_snow_in, station) VALUES (%s, %s, %s, %s, %s)
ON CONFLICT (resort, day, window_hours) DO UPDATE SET new_snow_in = EXCLUDED.new_snow_in,
    station = EXCLUDED.station, fetched_at = now()
"""

DEPTH_UPSERT = """
INSERT INTO snow_depths (station, day, depth_in) VALUES (%s, %s, %s)
ON CONFLICT (station, day) DO UPDATE SET depth_in = EXCLUDED.depth_in, fetched_at = now()
"""


class PostgresDays:
    """Loads and saves daily new snow and cached responses. Calls block; run them with asyncio.to_thread.

    `connect`, if given, returns a connection to use as a context manager that commits at the end
    (the website passes one that borrows from its connection pool); otherwise each call opens its
    own connection to `url`."""

    def __init__(self, url: str, connect: Callable | None = None) -> None:
        self.url = url
        self.connect = connect

    @classmethod
    def from_env(cls) -> "PostgresDays | None":
        url = os.environ.get("DATABASE_URL", "").strip()
        return cls(url) if url else None

    def _connect(self):
        if self.connect is not None:
            return self.connect()
        import psycopg  # only needed when a database is configured

        return psycopg.connect(self.url, connect_timeout=15)

    def load_entry(self, key: str) -> tuple[dict, float] | None:
        """A cached response and when it was saved (Unix time), or None."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT data, extract(epoch FROM saved_at) FROM cache_entries WHERE key = %s", (key,))
            row = cursor.fetchone()
            return (row[0], float(row[1])) if row else None

    def save_entry(self, key: str, data: dict) -> None:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO cache_entries (key, data) VALUES (%s, %s) "
                "ON CONFLICT (key) DO UPDATE SET data = EXCLUDED.data, saved_at = now()",
                (key, json.dumps(data, separators=(",", ":"))),
            )

    def load_snow(self, window_hours: int) -> dict[tuple[str, str], float | None]:
        """New snow per (resort, date) measured over window_hours (None: no reading that day)."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT resort, day, new_snow_in FROM snow_days WHERE window_hours = %s", (window_hours,))
            return {(resort, day.isoformat()): inches for resort, day, inches in cursor.fetchall()}

    def save_snow(self, window_hours: int, snow: dict[tuple[str, str], tuple[float | None, str]]) -> None:
        """Save new snow per (resort, date), as (inches, the SNOTEL station it came from)."""
        if not snow:
            return
        rows = [(resort, day, window_hours, inches, station) for (resort, day), (inches, station) in snow.items()]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(SNOW_UPSERT, rows)

    def load_depths(self, station: str) -> dict:
        """A snow station's saved daily snow depths (date -> inches)."""
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT day, depth_in FROM snow_depths WHERE station = %s", (station,))
            return dict(cursor.fetchall())

    def save_depths(self, station: str, depths: dict) -> None:
        """Save a snow station's daily snow depths (date -> inches)."""
        if not depths:
            return
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(DEPTH_UPSERT, [(station, day, inches) for day, inches in depths.items()])
