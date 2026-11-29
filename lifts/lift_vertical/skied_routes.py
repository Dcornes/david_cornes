"""A way down I've actually skied, for lifts the run map can't give a good route for.

Some lifts have no way back down along the mapped runs, or only a straight line across a bowl
(Schlasman's at Bridger: Mundy's Bowl and Slushman's Ravine are mapped as outlines). For those,
the route is the most-travelled path from the lift's top to its bottom through my heat: the
10 m cells I've passed through, summed over all my days at the resort (no tracks or dates).
Cells under any lift line are left out, since riding up a lift heats them too.
"""

import heapq
import math
from collections import defaultdict

from .runs import Piste, PisteIndex
from .routes import DIFFICULTY, DIFFICULTY_LABELS, MIN_ROUTE_SHARE, simplify

LIFT_CLEAR_M = 25  # cells this close to a lift line are the ride up, not skiing
STATION_M = 80  # the path starts and ends this close to the lift's top and bottom


class HeatGrid:
    """Summed passes per cell, with conversions between cells and lat/lon."""

    def __init__(self, cells: dict[tuple[int, int], int], cell_m: float, center: tuple[float, float]) -> None:
        self.passes, self.cell_m = cells, cell_m
        self.lat0, self.lon0 = center
        self.kx = 111_320 * math.cos(math.radians(self.lat0))

    def cell(self, lat: float, lon: float) -> tuple[float, float]:
        """The (fractional) cell a point falls in."""
        return (lon - self.lon0) * self.kx / self.cell_m - 0.5, (lat - self.lat0) * 110_540 / self.cell_m - 0.5

    def latlon(self, x: int, y: int) -> tuple[float, float]:
        return self.lat0 + (y + 0.5) * self.cell_m / 110_540, self.lon0 + (x + 0.5) * self.cell_m / self.kx


def summed_heat(days, resort: str) -> dict[tuple[int, int], int]:
    """Passes per cell over all my days at the resort."""
    cells: dict[tuple[int, int], int] = defaultdict(int)
    for day in days:
        if day.resort == resort:
            for x, y, n in day.heat or []:
                cells[(x, y)] += n
    return cells


def under_lifts(grid: HeatGrid, lines: list[list[list[float]]]) -> set[tuple[int, int]]:
    """Cells within LIFT_CLEAR_M of any lift line."""
    reach = LIFT_CLEAR_M / grid.cell_m
    covered: set[tuple[int, int]] = set()
    for line in lines:
        points = [grid.cell(lat, lon) for lat, lon in line]
        for (ax, ay), (bx, by) in zip(points, points[1:]):
            steps = max(1, math.ceil(math.dist((ax, ay), (bx, by)) * 2))  # every half cell along it
            for i in range(steps + 1):
                x, y = ax + (bx - ax) * i / steps, ay + (by - ay) * i / steps
                for cx in range(math.floor(x - reach), math.ceil(x + reach) + 1):
                    for cy in range(math.floor(y - reach), math.ceil(y + reach) + 1):
                        if math.dist((x, y), (cx, cy)) <= reach:
                            covered.add((cx, cy))
    return covered


def skied_path(grid: HeatGrid, top: tuple[float, float], bottom: tuple[float, float],
               blocked: set[tuple[int, int]]) -> list[tuple[int, int]] | None:
    """The cheapest path through my cells from near the top to near the bottom, where busier
    cells cost less (so it follows where I go most), or None."""
    near = STATION_M / grid.cell_m
    top_cell, bottom_cell = grid.cell(*top), grid.cell(*bottom)
    starts = [c for c in grid.passes if c not in blocked and math.dist(c, top_cell) <= near]
    ends = {c for c in grid.passes if math.dist(c, bottom_cell) <= near}
    if not starts or not ends:
        return None
    best = {c: 0.0 for c in starts}
    previous: dict[tuple[int, int], tuple[int, int]] = {}
    heap = [(0.0, c) for c in starts]
    heapq.heapify(heap)
    while heap:
        cost, c = heapq.heappop(heap)
        if cost > best.get(c, math.inf):
            continue
        if c in ends:
            path = [c]
            while path[-1] in previous:
                path.append(previous[path[-1]])
            return path[::-1]
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                n = (c[0] + dx, c[1] + dy)
                if (dx or dy) and n in grid.passes and (n not in blocked or n in ends):
                    step = math.hypot(dx, dy) / math.log2(2 + grid.passes[n])
                    if cost + step < best.get(n, math.inf):
                        best[n], previous[n] = cost + step, c
                        heapq.heappush(heap, (cost + step, n))
    return None


def skied_route(grid: HeatGrid, line: list[list[float]], all_lines: list[list[list[float]]],
                pistes: list[Piste], blocked: set[tuple[int, int]] | None = None) -> dict | None:
    """A route dict (like the run map's, with "source": "mine") for one lift, or None."""
    blocked = under_lifts(grid, all_lines) if blocked is None else blocked
    path = skied_path(grid, tuple(line[-1]), tuple(line[0]), blocked)
    if not path:
        return None
    length = sum(math.dist(a, b) for a, b in zip(path, path[1:])) * grid.cell_m
    lift_length = sum(math.dist(grid.cell(*a), grid.cell(*b)) for a, b in zip(line, line[1:])) * grid.cell_m
    if length < MIN_ROUTE_SHARE * lift_length:
        return None
    points = [list(grid.latlon(*c)) for c in path]
    # Name it after the mapped runs it goes through (lines first, then bowls and glades).
    index = PisteIndex(pistes, (grid.lat0, grid.lon0))
    by_id = {p.id: p for p in pistes}
    names, levels = [], []
    for lat, lon in points:
        piste = by_id.get(index.run_at(lat, lon) or "")
        if piste and piste.name and piste.name != "Unnamed run":
            if not names or names[-1] != piste.name:
                names.append(piste.name)
            if piste.difficulty in DIFFICULTY:
                levels.append(piste.difficulty)
    hardest = max(levels, key=DIFFICULTY.index) if levels else None
    return {"points": simplify(points), "length_m": round(length), "runs": names,
            "difficulty": DIFFICULTY_LABELS.get(hardest) if hardest else None, "source": "mine"}


def with_skied_routes(maps: dict, days, pistes: dict[str, list[Piste]], cell_m: float,
                      centers: dict[str, tuple[float, float]]) -> dict:
    """The lift maps with a route I've skied for each lift that has none, or only one straight
    across a bowl. Lifts with a route along the mapped runs keep it. Returns a new dict."""
    resorts = []
    for resort_map in maps.get("resorts", []):
        resort = resort_map["resort"]
        needs = [l for l in resort_map["lifts"] if not l["route"] or l["route"].get("source") == "bowl"]
        cells = summed_heat(days, resort) if needs and resort in centers else {}
        if not cells:
            resorts.append(resort_map)
            continue
        grid = HeatGrid(cells, cell_m, centers[resort])
        all_lines = [l["line"] for l in resort_map["lifts"]]
        blocked = under_lifts(grid, all_lines)
        lifts = []
        for lift in resort_map["lifts"]:
            if lift in needs:
                mine = skied_route(grid, lift["line"], all_lines, pistes.get(resort, []), blocked)
                if mine:
                    lift = {**lift, "route": mine}
            lifts.append(lift)
        resorts.append({**resort_map, "lifts": lifts})
    return {**maps, "resorts": resorts}
