from types import SimpleNamespace

from lift_vertical import skied_routes
from lift_vertical.aerialways import RESORT_CENTERS
from lift_vertical.runs import Piste

CENTER = RESORT_CENTERS["Bridger Bowl"]
CELL_M = 10


def latlon(x: float, y: float) -> list[float]:
    """The centre of cell (x, y) as [lat, lon]."""
    return list(skied_routes.HeatGrid({}, CELL_M, CENTER).latlon(x, y))


# A lift running north from cell (0, 0) to (0, 100), 1 km. I ride it (hot cells under it) and
# ski down a gully 15 cells (150 m) to the east, plus once down a far-out line 40 cells east.
LIFT = [latlon(0, 0), latlon(0, 100)]
HEAT = {}
for y in range(0, 101):
    HEAT[(0, y)] = 30  # the ride up
for y in range(0, 101):
    HEAT[(15, y)] = 20  # my usual way down
    HEAT[(40, y)] = 1  # once, far out
for x in range(0, 41):
    HEAT[(x, 100)] = 20  # across the top
    HEAT[(x, 0)] = 20  # across the bottom
DAY = SimpleNamespace(resort="Bridger Bowl", heat=[[x, y, n] for (x, y), n in HEAT.items()])
GULLY = Piste("1", "The Gully", "expert", False, tuple(tuple(latlon(15, y)) for y in range(0, 101, 10)))


def test_the_way_down_follows_my_busiest_cells_and_not_the_lift_line() -> None:
    grid = skied_routes.HeatGrid(skied_routes.summed_heat([DAY], "Bridger Bowl"), CELL_M, CENTER)
    route = skied_routes.skied_route(grid, LIFT, [LIFT], [GULLY])
    assert route is not None and route["source"] == "mine"
    assert route["runs"] == ["The Gully"]
    assert route["difficulty"] == "Expert"
    # It goes down the gully (150 m east), not under the lift or out the far line.
    east = [grid.cell(lat, lon)[0] for lat, lon in route["points"]]
    assert max(east) < 25
    assert sum(1 for x in east if abs(x - 15) <= 1) > len(east) / 2


def test_no_way_down_without_cells_near_both_ends() -> None:
    grid = skied_routes.HeatGrid({(15, y): 5 for y in range(40, 60)}, CELL_M, CENTER)
    assert skied_routes.skied_route(grid, LIFT, [LIFT], []) is None


def test_only_lifts_without_a_mapped_route_get_mine() -> None:
    mapped = {"points": [], "length_m": 900, "runs": ["Mapped"], "difficulty": None}
    maps = {"fetched_at": "x", "failed": [], "resorts": [{"resort": "Bridger Bowl", "center": list(CENTER), "lifts": [
        {"name": "Mapped", "key": "mapped", "line": LIFT, "route": mapped},
        {"name": "Bowl", "key": "bowl", "line": LIFT, "route": {**mapped, "source": "bowl"}},
        {"name": "None", "key": "none", "line": LIFT, "route": None},
    ]}]}
    out = skied_routes.with_skied_routes(maps, [DAY], {"Bridger Bowl": [GULLY]}, CELL_M, RESORT_CENTERS)
    mapped_lift, bowl_lift, none_lift = out["resorts"][0]["lifts"]
    assert mapped_lift["route"] is mapped
    assert bowl_lift["route"]["source"] == "mine"
    assert none_lift["route"]["source"] == "mine"
    assert maps["resorts"][0]["lifts"][2]["route"] is None  # the input is left alone
