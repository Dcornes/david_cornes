"""A ski day's GPS track, point by point (read from a GPX file: see gpx_days.py)."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Track:
    time: list[float]  # seconds from the start
    lat: list[float]
    lon: list[float]
    altitude: list[float]  # meters
    speed: list[float] | None  # meters per second, when every point has it
