"""The pages' tests need their routes, which are only there when their pages are live (see app/main.py).
test_health.py checks the live site's app, without them."""

import os

for setting in ("MARKETS_PAGE", "PREDICTIONS_PAGE", "SKI_PAGE"):
    os.environ[setting] = "live"
os.environ.pop("RENDER", None)
