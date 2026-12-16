"""Which resorts the ski page shows: SKI_RESORTS=big-sky,bridger-bowl (their ids), or every one
when it's unset. The others aren't fetched (snow reports and webcams) or served (lifts, my ski days,
heatmaps, forecasts), and the website says more resorts are pending.

Used to put the page live with only the resorts whose data is cleared, while others wait for
permission.
"""

import logging
import os

from snow_report.resorts import RESORTS

log = logging.getLogger(__name__)

# id -> the name the lift data, my ski days and snow stations use.
NAMES = {module.ID: module.NAME for module in RESORTS} | {"big-sky": "Big Sky"}


def shown_ids() -> list[str]:
    """The ids on show, in the page's order; every resort when SKI_RESORTS is unset or names none."""
    asked = {s.strip().lower() for s in os.environ.get("SKI_RESORTS", "").split(",") if s.strip()}
    if unknown := asked - set(NAMES):
        log.warning("SKI_RESORTS names unknown resorts: %s", ", ".join(sorted(unknown)))
    shown = [slug for slug in NAMES if slug in asked]
    return shown or list(NAMES)


def limited() -> bool:
    """Whether some resorts are left out (so the page says more are pending)."""
    return len(shown_ids()) < len(NAMES)


def shown(slug: str) -> bool:
    return slug in shown_ids()


def shown_name(name: str | None) -> bool:
    """By the name in the lift data and ski days ('Big Sky'); a day at no known resort only when all are shown."""
    names = {NAMES[slug] for slug in shown_ids()}
    return name in names if limited() else True
