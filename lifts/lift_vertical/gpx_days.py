"""Ski days from GPX files (recorded with the Slopes app and exported from it), analysed and kept
in Postgres (the gpx_days table).

Each file is one day. It's read, matched to lifts and runs, and boiled down to what the site uses:
the resort, the lift rides and laps, the runs skied, a 10 m heat grid and the date. The GPS points
themselves aren't stored: only these results, one row per file, keyed by a hash of its contents
(so importing again only analyses new or changed files). The heat grid is stored packed
(pack_heat), about a fifth the size of the same cells as JSON. Lift lines come from the map snapshot
shipped with the code (data/lift_routes.json, public OpenStreetMap data), so nothing is fetched.

The GPX files stay on your own computer (snow/gpx is ignored by Git). Put new ones in snow/gpx/new:
they're imported (by the backend when it starts, with SKI_PAGE=live, or by running this), then moved
up into snow/gpx. So only the new files are read, however many days are already there. Run from the
lifts/ directory (with DATABASE_URL or DATABASE_URL_DEV set, e.g. in backend/.env):

    python -m lift_vertical.gpx_days ../snow/gpx          # the files in ../snow/gpx/new
    python -m lift_vertical.gpx_days ../snow/gpx --all    # also every file already in ../snow/gpx
"""

import hashlib
import json
import logging
import os
import statistics
import xml.etree.ElementTree as ET
import zlib
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .aerialways import RESORT_CENTERS, Aerialway, resort_near
from .day_store import SkiDay
from .laps import Lap, Ride, find_laps, find_rides
from .my_laps import piste_index, resort_heat
from .routes import BUNDLED
from .runs import runs_skied
from .track import Track

log = logging.getLogger(__name__)

# Where the backend looks for GPX files to import (when SKI_PAGE=live), unless GPX_DIR says otherwise.
DEFAULT_DIR = Path(__file__).resolve().parents[2] / "snow" / "gpx"
NEW_FOLDER = "new"  # new GPX files go in this subfolder; once stored, they're moved up into the folder
GPX = "{http://www.topografix.com/GPX/1/1}"


@dataclass(frozen=True)
class GpxTrack:
    """A GPX file's track, and the local date it started on."""

    track: Track
    date: str | None  # "2025-04-01", in the time zone the file gives


def parse_gpx(text: str) -> GpxTrack | None:
    """The track in a GPX file (GPX 1.1, as Slopes exports it), or None if it has no timed points
    with elevations. Points with a speed extension keep it."""
    root = ET.fromstring(text)
    times: list[datetime] = []
    lat: list[float] = []
    lon: list[float] = []
    altitude: list[float] = []
    speed: list[float | None] = []
    for point in root.iter(f"{GPX}trkpt"):
        when, ele = point.findtext(f"{GPX}time"), point.findtext(f"{GPX}ele")
        if not when or ele is None:
            continue
        times.append(datetime.fromisoformat(when.replace("Z", "+00:00")))
        lat.append(float(point.get("lat")))
        lon.append(float(point.get("lon")))
        altitude.append(float(ele))
        found = next((e.text for e in point.iter() if e.tag.rsplit("}", 1)[-1] == "speed"), None)
        speed.append(float(found) if found not in (None, "") else None)
    if len(times) < 2:
        return None
    order = sorted(range(len(times)), key=times.__getitem__)  # in time order, should a file not be
    start = times[order[0]]
    track = Track(
        time=[(times[i] - start).total_seconds() for i in order],
        lat=[lat[i] for i in order],
        lon=[lon[i] for i in order],
        altitude=[altitude[i] for i in order],
        speed=[max(speed[i], 0.0) for i in order] if all(s is not None for s in speed) else None,
    )
    return GpxTrack(track, start.date().isoformat())


def bundled_lifts(file: Path = BUNDLED) -> dict[str, list[Aerialway]]:
    """resort -> its lift lines, from the shipped map snapshot (public OpenStreetMap data)."""
    data = json.loads(file.read_text(encoding="utf-8"))
    return {
        resort["resort"]: [
            Aerialway(lift["name"], "chair_lift", tuple(p[0] for p in lift["line"]), tuple(p[1] for p in lift["line"]))
            for lift in resort["lifts"] if len(lift["line"]) >= 2
        ]
        for resort in data["resorts"]
    }


def analyse(gpx: GpxTrack, lifts: dict[str, list[Aerialway]]) -> SkiDay:
    """A day's rides, laps, runs and heat grid. Days away
    from the mapped resorts (off-piste, or another resort) keep only their date."""
    track = gpx.track
    resort = resort_near(statistics.median(track.lat), statistics.median(track.lon))
    if resort not in RESORT_CENTERS or not lifts.get(resort):
        return SkiDay(None, [], [], gpx.date, None, None)
    rides = find_rides(track, lifts[resort])
    laps = find_laps(track, rides)
    index = piste_index(resort)
    return SkiDay(resort, rides, laps, gpx.date, runs_skied(track, rides, index) if index else None, resort_heat(track, resort))


HEAT_FORMAT = 1  # the first byte of a packed heat grid


def _zigzag(v: int) -> int:
    return (v << 1) ^ (v >> 63)


def pack_heat(cells: list[list[int]]) -> bytes:
    """A day's heat grid ([x, y, passes] per 10 m cell) as compact bytes for the database: the
    cells sorted, each as varints of its step from the one before (and passes - 1), compressed.
    The cells' order isn't kept (they're only ever summed)."""
    out = bytearray()
    px = py = 0
    for x, y, n in sorted(cells):
        for v in (_zigzag(x - px), _zigzag(y - py), n - 1):
            while v > 0x7F:
                out.append(v & 0x7F | 0x80)
                v >>= 7
            out.append(v)
        px, py = x, y
    return bytes([HEAT_FORMAT]) + zlib.compress(bytes(out), 9)


def unpack_heat(data: bytes) -> list[list[int]]:
    if not data or data[0] != HEAT_FORMAT:
        raise ValueError("not a packed heat grid")
    raw = zlib.decompress(data[1:])
    values, v, shift = [], 0, 0
    for byte in raw:
        v |= (byte & 0x7F) << shift
        shift += 7
        if not byte & 0x80:
            values.append(v)
            v = shift = 0
    cells, px, py = [], 0, 0
    for i in range(0, len(values) - 2, 3):
        dx, dy, n = values[i:i + 3]
        px += (dx >> 1) ^ -(dx & 1)
        py += (dy >> 1) ^ -(dy & 1)
        cells.append([px, py, n + 1])
    return cells


def file_hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


UPSERT = """
INSERT INTO gpx_days (file_hash, file_name, resort, start_date, rides, laps, runs, heat, points)
VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
ON CONFLICT (file_hash) DO UPDATE SET file_name = EXCLUDED.file_name, resort = EXCLUDED.resort,
    start_date = EXCLUDED.start_date, rides = EXCLUDED.rides, laps = EXCLUDED.laps, runs = EXCLUDED.runs,
    heat = EXCLUDED.heat, points = EXCLUDED.points, analysed_at = now()
"""


class GpxDays:
    """The gpx_days table (created by the website's migrations 0005, packed heat since 0006). Calls block; run them with
    asyncio.to_thread."""

    def __init__(self, url: str) -> None:
        self.url = url

    @classmethod
    def from_env(cls) -> "GpxDays | None":
        url = os.environ.get("DATABASE_URL", "").strip()
        return cls(url) if url else None  # the backend sets it from DATABASE_URL_DEV locally

    def _connect(self):
        import psycopg

        return psycopg.connect(self.url, connect_timeout=15)

    def hashes(self) -> set[str]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT file_hash FROM gpx_days")
            return {row[0] for row in cursor.fetchall()}

    def load(self) -> dict[str, SkiDay]:
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.execute("SELECT file_hash, resort, rides, laps, start_date, runs, heat FROM gpx_days")
            return {
                key: SkiDay(resort, [Ride(**r) for r in rides], [Lap(**lap) for lap in laps],
                            start_date.isoformat() if start_date else None, runs,
                            None if heat is None else unpack_heat(bytes(heat)))
                for key, resort, rides, laps, start_date, runs, heat in cursor.fetchall()
            }

    def save(self, days: dict[str, tuple[str, SkiDay, int]]) -> None:
        """Insert or replace days: file hash -> (file name, day, GPS points read)."""
        if not days:
            return
        rows = [
            (key, name, day.resort, day.date, json.dumps([asdict(r) for r in day.rides]),
             json.dumps([asdict(lap) for lap in day.laps]), None if day.runs is None else json.dumps(day.runs),
             None if day.heat is None else pack_heat(day.heat), points)
            for key, (name, day, points) in days.items()
        ]
        with self._connect() as connection, connection.cursor() as cursor:
            cursor.executemany(UPSERT, rows)


def import_folder(folder: Path, store: GpxDays | None, known: set[str] | None = None,
                  lifts: dict[str, list[Aerialway]] | None = None, done: list[Path] | None = None) -> dict[str, SkiDay]:
    """Analyse the folder's GPX files that aren't stored yet (by contents), and store them.
    Returns the newly analysed days (file hash -> day). Without a store, analyses every file.
    `done`, if given, collects the files that are stored (now or already): not ones that can't be read."""
    known = set(known if known is not None else (store.hashes() if store else set()))
    lifts = lifts if lifts is not None else bundled_lifts()
    new: dict[str, SkiDay] = {}
    pending: dict[str, tuple[str, SkiDay, int]] = {}  # saved in batches, so an interrupted import keeps its progress
    for file in sorted(folder.glob("*.gpx")):
        data = file.read_bytes()
        key = file_hash(data)
        if key in known or key in new:
            if done is not None:
                done.append(file)
            continue
        try:
            gpx = parse_gpx(data.decode("utf-8"))
        except (ET.ParseError, ValueError, UnicodeDecodeError) as error:
            log.warning("Skipping %s: not a readable GPX file (%s)", file.name, error)
            continue
        if gpx is None:
            log.warning("Skipping %s: no timed GPS points", file.name)
            continue
        day = analyse(gpx, lifts)
        new[key] = day
        pending[key] = (file.name, day, len(gpx.track.time))
        if done is not None:
            done.append(file)
        log.info("GPX day %d: %s, %d lift rides, %d laps, %d runs", len(new), day.resort or "away from the mapped resorts",
                 len(day.rides), len(day.laps), len(day.runs or {}))
        if store and len(pending) >= 10:
            store.save(pending)
            pending = {}
    if store:
        store.save(pending)
    return new


def import_new(folder: Path, store: GpxDays, lifts: dict[str, list[Aerialway]] | None = None) -> dict[str, SkiDay]:
    """Import the GPX files in folder/new, then move each one that's stored up into folder. Only
    new/ is read. Files that can't be read stay in new/ (with a warning in the log); if saving
    fails, nothing is moved, and the next import picks up where this one stopped."""
    inbox = folder / NEW_FOLDER
    if not inbox.is_dir():
        return {}
    done: list[Path] = []
    new = import_folder(inbox, store, lifts=lifts, done=done)
    for file in done:
        move_up(file, folder)
    return new


def move_up(file: Path, folder: Path) -> None:
    """Move a file into folder. If a file of that name is there already, an identical one just
    replaces nothing (the new copy goes), and a different one gets a numbered name instead."""
    target = folder / file.name
    if target.exists():
        if target.read_bytes() == file.read_bytes():
            file.unlink()
            return
        n = 2
        while (target := folder / f"{file.stem} ({n}){file.suffix}").exists():
            n += 1
    file.replace(target)


def main() -> None:
    import argparse

    from dotenv import load_dotenv

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("folder", type=Path, nargs="?", default=DEFAULT_DIR)
    parser.add_argument("--env", type=Path, default=Path(__file__).resolve().parents[2] / "backend" / ".env")
    parser.add_argument("--all", action="store_true",
                        help="Also check every file already in the folder, not just new/ (e.g. after the database was reset)")
    args = parser.parse_args()
    load_dotenv(args.env)
    if not os.environ.get("DATABASE_URL") and os.environ.get("DATABASE_URL_DEV"):
        os.environ["DATABASE_URL"] = os.environ["DATABASE_URL_DEV"]  # the dev database, never prod
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    store = GpxDays.from_env()
    if store is None:
        raise SystemExit("Set DATABASE_URL_DEV first (see backend/.env).")
    new = import_folder(args.folder, store) if args.all else {}
    new |= import_new(args.folder, store)
    days = store.load()
    print(f"Imported {len(new)} new GPX days; {len(days)} in the database, "
          f"{sum(1 for d in days.values() if d.rides)} with lift rides at a mapped resort.")


if __name__ == "__main__":
    main()
