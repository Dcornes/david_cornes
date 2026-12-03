"""My real lift rides and laps (from my GPX ski days: see gpx_days.py), summarized per lift.

Only totals and medians are published, never GPS tracks or dates.
"""

import statistics
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .aerialways import RESORT_BOX, RESORT_CENTERS, name_key
from .day_store import SkiDay
from .laps import FEET_PER_METER, Lap, Ride, summarize_lift
from .runs import PisteIndex, heat_cells, load_snapshot


@dataclass
class MyLaps:
    """The ski days in use (file hash -> day) and their per-lift summary (None without lift rides)."""

    days: dict[str, SkiDay] = field(default_factory=dict)
    latest: dict | None = None


def summarize(days: dict[str, SkiDay], liftblog_names: dict[str, dict[str, str]]) -> dict:
    """Per-lift medians across every day, plus your overall ski-down speed.

    liftblog_names: resort -> name_key -> Lift Blog's name, to line lifts up with the main table.
    """
    rides_by: dict[tuple, list[Ride]] = defaultdict(list)
    laps_by: dict[tuple, list[Lap]] = defaultdict(list)
    for day in days.values():
        for ride in day.rides:
            rides_by[(day.resort, ride.lift)].append(ride)
        for lap in day.laps:
            laps_by[(day.resort, lap.lift)].append(lap)

    lifts = []
    for (resort, lift), rides in rides_by.items():
        entry = summarize_lift(rides, laps_by[(resort, lift)])
        names = liftblog_names.get(resort or "", {})
        # "Powder Seeker 6" (OSM, with the seat count) is Lift Blog's "Powder Seeker".
        matched = names.get(name_key(lift)) or names.get(name_key(lift).rstrip("0123456789"))
        lifts.append({"resort": resort or "Other", "lift": lift, "liftblog_name": matched, **entry})
    lifts.sort(key=lambda l: (-(l["lap_vert_per_minute"] or 0), -l["rides"]))

    all_laps = [lap for day in days.values() for lap in day.laps if lap.ski_s > 0]
    rate = statistics.median(lap.descent_m * FEET_PER_METER / (lap.ski_s / 60) for lap in all_laps) if all_laps else None
    return {
        "fetched_at": datetime.now(timezone.utc).isoformat(),
        # A day recorded in two files (stopped and restarted) counts once.
        "days": len({(day.resort, day.date) if day.date else id(day) for day in days.values() if day.rides}),
        "rides": sum(len(r) for r in rides_by.values()),
        "laps": len(all_laps),
        "ski_rate_ft_min": rate,
        "lifts": lifts,
    }


_indexes: dict[str, PisteIndex] = {}


def piste_index(resort: str | None) -> PisteIndex | None:
    """The resort's runs (from the shipped snapshot), ready for matching; None if not mapped."""
    if resort and resort not in _indexes:
        pistes = load_snapshot().get(resort)
        if pistes:
            _indexes[resort] = PisteIndex(pistes, RESORT_CENTERS[resort])
    return _indexes.get(resort or "")


def resort_heat(track, resort: str | None) -> list[list[int]] | None:
    """The day's heatmap cells around its resort (None away from a known resort)."""
    if resort not in RESORT_CENTERS:
        return None
    return heat_cells(track, RESORT_CENTERS[resort], RESORT_BOX * 110_540)


def liftblog_index(lift_data: dict | None) -> dict[str, dict[str, str]]:
    names: dict[str, dict[str, str]] = defaultdict(dict)
    for lift in (lift_data or {}).get("lifts", []):
        key = name_key(lift["name"])
        names[lift["resort"]][key] = lift["name"]
        names[lift["resort"]].setdefault(key.rstrip("0123456789"), lift["name"])
    return names
