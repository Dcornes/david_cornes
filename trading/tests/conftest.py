"""The trading tests run like the backend's (backend/tests/conftest.py): the prediction markets
page on, three games, and unlimited rate limits."""

import os

os.environ["PREDICTIONS_PAGE"] = "live"
os.environ.pop("RENDER", None)
os.environ["PREDICTIONS_GAMES"] = "3"  # the tests are written for the public site's three games


import pytest  # noqa: E402


@pytest.fixture(autouse=True)
def unlimited_rate_limits(monkeypatch):
    """Each test gets fresh, unlimited exchange buckets (backend/tests/test_rate_limits.py tests real ones)."""
    from app import rate_limits

    for name in ("KALSHI_WRITE", "KALSHI_READ", "KALSHI_BALANCE", "KALSHI_PUBLIC", "POLYMARKET"):
        monkeypatch.setattr(rate_limits, name, rate_limits.TokenBucket(name, 1e9, 1e9))
