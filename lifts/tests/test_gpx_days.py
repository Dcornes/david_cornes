"""GPX ski days, with made-up tracks (the same made-up lift as test_laps.py, near Bridger Bowl)."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lift_vertical.aerialways import Aerialway
from lift_vertical.gpx_days import (analyse, bundled_lifts, file_hash, import_folder, import_new, pack_heat, parse_gpx,
                                   unpack_heat)
from lift_vertical.track import Track

NORTH_PER_M = 1 / 110_540
LIFT = Aerialway("Bridger", "chair_lift", (45.80, 45.80 + 1000 * NORTH_PER_M), (-110.90, -110.90))
LIFTS = {"Bridger Bowl": [LIFT]}
MOUNTAIN = timezone(timedelta(hours=-7))


def made_up_day(lat0: float = 45.80, lon0: float = -110.90) -> Track:
    """Ride up the made-up lift (6 min), ski down beside it (3 min), wait (1 min): three times."""
    times, lats, lons, alts = [], [], [], []
    t = 0.0

    def add(n: int, f0: float, f1: float, east_m: float, a0: float, a1: float) -> None:
        nonlocal t
        for i in range(n):
            f = f0 + (f1 - f0) * i / max(n - 1, 1)
            times.append(t)
            lats.append(lat0 + f * 1000 * NORTH_PER_M)
            lons.append(lon0 + east_m / 77_700)
            alts.append(a0 + (a1 - a0) * i / max(n - 1, 1))
            t += 5

    for _ in range(3):
        add(73, 0.0, 1.0, 0, 2000, 2300)
        add(37, 1.0, 0.0, 150, 2300, 2000)
        add(13, 0.0, 0.0, 0, 2000, 2000)
    return Track(times, lats, lons, alts, None)


def gpx(track: Track, start: datetime, speed: bool = True, creator: str = "Slopes") -> str:
    """The track as a GPX 1.1 file, like Slopes exports (time with an offset, speed in an extension)."""
    points = []
    for i, (t, lat, lon, ele) in enumerate(zip(track.time, track.lat, track.lon, track.altitude)):
        extension = f"<extensions><gpxtpx:TrackPointExtension><gpxtpx:speed>{3.0 if i % 2 else 12.0}</gpxtpx:speed>" \
                    f"</gpxtpx:TrackPointExtension></extensions>" if speed else ""
        points.append(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}"><ele>{ele:.1f}</ele>'
                      f"<time>{(start + timedelta(seconds=t)).isoformat()}</time>{extension}</trkpt>")
    return (f'<?xml version="1.0" encoding="UTF-8"?><gpx version="1.1" creator="{creator}" '
            'xmlns="http://www.topografix.com/GPX/1/1" xmlns:gpxtpx="http://www.garmin.com/xmlschemas/TrackPointExtension/v1">'
            f"<trk><trkseg>{''.join(points)}</trkseg></trk></gpx>")


EVENING = datetime(2025, 1, 31, 16, 0, tzinfo=MOUNTAIN)  # 23:00 UTC: the next day in UTC


def test_reads_a_slopes_gpx_file_in_its_own_time_zone() -> None:
    track = parse_gpx(gpx(made_up_day(), EVENING))
    assert track is not None
    assert track.date == "2025-01-31"  # the local date, not UTC's
    assert track.track.time[0] == 0 and track.track.time[-1] == pytest.approx(5 * (len(track.track.time) - 1))
    assert track.track.altitude[0] == 2000
    assert track.track.speed is not None and set(track.track.speed) == {3.0, 12.0}


def test_leaves_speed_out_unless_every_point_has_one_and_skips_untimed_points() -> None:
    text = gpx(made_up_day(), EVENING, speed=False)
    untimed = text.replace("<trkseg>", '<trkseg><trkpt lat="45.8" lon="-110.9"><ele>2000</ele></trkpt>', 1)
    track = parse_gpx(untimed)
    assert track.track.speed is None
    assert len(track.track.time) == len(made_up_day().time)
    assert parse_gpx('<gpx xmlns="http://www.topografix.com/GPX/1/1"><trk><trkseg/></trk></gpx>') is None


def test_finds_the_rides_laps_runs_and_heat() -> None:
    day = analyse(parse_gpx(gpx(made_up_day(), EVENING)), LIFTS)
    assert day.resort == "Bridger Bowl" and day.date == "2025-01-31"
    assert [r.lift for r in day.rides] == ["Bridger"] * 3
    assert len(day.laps) == 2
    assert day.runs is not None and day.heat  # worked out against Bridger's mapped runs


def test_days_away_from_the_mapped_resorts_keep_only_their_date() -> None:
    day = analyse(parse_gpx(gpx(made_up_day(lat0=40.0, lon0=-100.0), EVENING)), LIFTS)
    assert (day.resort, day.rides, day.laps, day.runs, day.heat, day.date) == (None, [], [], None, None, "2025-01-31")


def test_the_shipped_maps_have_lift_lines_for_every_resort() -> None:
    lifts = bundled_lifts()
    assert set(lifts) == {"Big Sky", "Bridger Bowl", "Grand Targhee", "Jackson Hole", "Revelstoke"}
    assert all(len(lift.lat) >= 2 for lifts in lifts.values() for lift in lifts)


class Store:
    """Stands in for the gpx_days table."""

    def __init__(self, known: set[str] = frozenset()) -> None:
        self.known, self.saves = set(known), []

    def hashes(self) -> set[str]:
        return set(self.known)

    def save(self, days: dict) -> None:
        self.saves.append(days)
        self.known |= set(days)


def test_imports_only_new_files_and_skips_unreadable_ones(tmp_path: Path) -> None:
    for i in range(12):
        (tmp_path / f"day {i:02}.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=i)), encoding="utf-8")
    (tmp_path / "broken.gpx").write_text("not a gpx file", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("not even a gpx name", encoding="utf-8")
    already = file_hash((tmp_path / "day 00.gpx").read_bytes())
    store = Store({already})

    new = import_folder(tmp_path, store, lifts=LIFTS)
    assert len(new) == 11  # day 00 was stored already; broken.gpx and notes.txt are skipped
    assert already not in new
    assert [len(batch) for batch in store.saves] == [10, 1]  # saved as it goes
    name, day, points = store.saves[0][file_hash((tmp_path / "day 01.gpx").read_bytes())]
    assert (name, day.date, points) == ("day 01.gpx", "2025-02-01", len(made_up_day().time))

    assert import_folder(tmp_path, store, lifts=LIFTS) == {}  # nothing new the second time
    (tmp_path / "day 05.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=40)), encoding="utf-8")
    assert len(import_folder(tmp_path, store, lifts=LIFTS)) == 1  # a changed file is analysed again


def test_without_a_database_every_file_is_analysed(tmp_path: Path) -> None:
    (tmp_path / "a.gpx").write_text(gpx(made_up_day(), EVENING), encoding="utf-8")
    assert len(import_folder(tmp_path, None, lifts=LIFTS)) == 1


def test_heat_grids_pack_small_and_come_back_the_same() -> None:
    heat = analyse(parse_gpx(gpx(made_up_day(), EVENING)), LIFTS).heat
    packed = pack_heat(heat)
    assert sorted(unpack_heat(packed)) == sorted(heat)
    assert len(packed) < len(json.dumps(heat, separators=(",", ":"))) / 4
    odd = [[-497, 3, 1], [0, 0, 34], [497, -497, 200], [-1, -1, 1]]  # far cells, many passes, any order
    assert sorted(unpack_heat(pack_heat(odd))) == sorted(odd)
    assert unpack_heat(pack_heat([])) == []
    with pytest.raises(ValueError):
        unpack_heat(b"\x00 not packed")


def test_new_files_are_imported_from_new_and_moved_up_and_old_ones_arent_read(tmp_path: Path, monkeypatch) -> None:
    from lift_vertical import gpx_days

    inbox = tmp_path / "new"
    inbox.mkdir()
    (tmp_path / "old.gpx").write_text(gpx(made_up_day(), EVENING), encoding="utf-8")
    (inbox / "day 1.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=1)), encoding="utf-8")
    (inbox / "old.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=2)), encoding="utf-8")  # same name, another day
    (tmp_path / "copy.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=3)), encoding="utf-8")
    (inbox / "copy.gpx").write_text(gpx(made_up_day(), EVENING + timedelta(days=3)), encoding="utf-8")  # already there
    (inbox / "broken.gpx").write_text("not a gpx file", encoding="utf-8")
    store = Store({file_hash((tmp_path / "copy.gpx").read_bytes())})
    read = []
    real = Path.read_bytes
    monkeypatch.setattr(Path, "read_bytes", lambda self: read.append(self.parent.name) or real(self))

    new = import_new(tmp_path, store, lifts=LIFTS)
    assert len(new) == 2 and sorted(d.date for d in new.values()) == ["2025-02-01", "2025-02-02"]
    assert set(read[:4]) == {"new"}  # the import only read new/ (the rest is checking names when moving)
    assert sorted(f.name for f in inbox.iterdir()) == ["broken.gpx"]  # unreadable: left to look at
    assert sorted(f.name for f in tmp_path.glob("*.gpx")) == ["copy.gpx", "day 1.gpx", "old (2).gpx", "old.gpx"]
    assert import_new(tmp_path, store, lifts=LIFTS) == {}
    assert import_new(tmp_path / "missing", store, lifts=LIFTS) == {}  # no new/ folder: nothing to do


def test_nothing_is_moved_if_saving_fails(tmp_path: Path) -> None:
    class Broken(Store):
        def save(self, days):
            raise ConnectionError

    inbox = tmp_path / "new"
    inbox.mkdir()
    (inbox / "a.gpx").write_text(gpx(made_up_day(), EVENING), encoding="utf-8")
    try:
        import_new(tmp_path, Broken(), lifts=LIFTS)
    except ConnectionError:
        pass
    assert (inbox / "a.gpx").exists() and not (tmp_path / "a.gpx").exists()
