"""What the trading modules share: the two platforms, the Kalshi API key, how an error is described
and how often a list of markets is listed again.
"""

import logging
import os

import httpx
from prediction_markets import extras, kalshi_ws

from trading import paper_trading

log = logging.getLogger(__name__)

# Games shown at once, most traded first: 3 on the public site, all that match (up to 40) on a
# local server, for the trading screen. PREDICTIONS_GAMES overrides.
# The live site's public prediction page shows 3 games; the trading screen (local, or behind signing in) many more.
GAMES = int(os.environ.get("PREDICTIONS_GAMES") or (3 if os.environ.get("RENDER") and not paper_trading.trading_page() else 80))
SEARCH_RETRY_SECONDS = 15 * 60  # with fewer than GAMES games, look for more this often
PLATFORMS = ("Kalshi", "Polymarket")
EXTRAS_SECONDS = 600  # a game's (or Bitcoin's) list of extra markets older than this is listed again
BTC_LIST_SECONDS = 60  # Bitcoin's list is listed again sooner: its hourly strikes roll over every hour
MATCH_DEPTH = 50  # order book levels per side that paper orders can walk


_KALSHI_ENV = ("KALSHI_API_KEY_ID", "KALSHI_PUBLIC_KEY", "KALSHI_PRIVATE_KEY")
_kalshi_cache: list = []  # [(what it was read from, the key)]: parsing a private key takes milliseconds


def kalshi_key() -> kalshi_ws.KalshiKey | None:
    """The Kalshi API key, or None if there isn't one or it can't be read. Read once, and again only
    if its environment variables change."""
    source = (tuple(os.environ.get(name, "") for name in _KALSHI_ENV), kalshi_ws.KalshiKey.__dict__.get("from_env"))
    if _kalshi_cache and _kalshi_cache[0][0] == source:
        return _kalshi_cache[0][1]
    try:
        key = kalshi_ws.KalshiKey.from_env()
        if key is not None:
            from trading import presign
            key = presign.wrap(key, presign.KALSHI_PATHS)  # order placements signed ahead
    except ValueError:
        log.exception("Kalshi's private key couldn't be read; polling Kalshi's prices instead")
        key = None
    _kalshi_cache[:] = [(source, key)]
    return key


def list_seconds(group: str) -> float:
    """How long a group's list of extra markets is kept before it's listed again."""
    return BTC_LIST_SECONDS if group == extras.BTC_GROUP else EXTRAS_SECONDS


def describe(error: Exception) -> str:
    """An error for the log: for an HTTP error reply, its code (e.g. 429, too many requests) and
    how long it asks us to wait, if it says; otherwise the kind of error."""
    if not isinstance(error, httpx.HTTPStatusError):
        return error.__class__.__name__
    wait = error.response.headers.get("retry-after")
    return f"HTTP {error.response.status_code}" + (f", retry after {wait}" if wait else "")
