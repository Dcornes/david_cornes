"""The pages' tests need their routes, which are only there when their pages are live (see app/main.py).
test_health.py checks the live site's app, without them."""

import os

for setting in ("MARKETS_PAGE", "PREDICTIONS_PAGE", "SKI_PAGE"):
    os.environ[setting] = "live"
os.environ.pop("RENDER", None)
os.environ["PREDICTIONS_GAMES"] = "3"  # the tests are written for the public site's three games


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def unlimited_rate_limits(monkeypatch):
    """Each test gets fresh, unlimited exchange buckets (tests/test_rate_limits.py tests real ones)."""
    from app import rate_limits

    for name in ("KALSHI_WRITE", "KALSHI_READ", "KALSHI_BALANCE", "KALSHI_PUBLIC", "POLYMARKET"):
        monkeypatch.setattr(rate_limits, name, rate_limits.TokenBucket(name, 1e9, 1e9))
