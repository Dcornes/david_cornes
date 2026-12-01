"""The pages' tests need their routes, which are only there when their settings are on (see app/main.py).
test_health.py checks the live site's app, without them."""

import os

for setting in ("LOCAL_MARKETS", "LOCAL_PREDICTIONS", "LOCAL_SKI"):
    os.environ[setting] = "1"
os.environ.pop("RENDER", None)
