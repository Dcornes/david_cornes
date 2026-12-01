"""The pages' tests need their routes, which are only there with LOCAL_PAGES=1 (see app/main.py).
test_health.py checks the live site's app, without them."""

import os

os.environ["LOCAL_PAGES"] = "1"
os.environ.pop("RENDER", None)
