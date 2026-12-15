"""The broadcaster's extra markets: each game's (and Bitcoin's) markets on both platforms, listed,
kept fresh and picked to stream (see GameBroadcaster in trading/broadcaster.py).
"""

import asyncio
import dataclasses
import logging
import math
import time
from datetime import datetime, timezone

import httpx
from prediction_markets import compare, extras

from app.streaming import sse

from trading import recorder
from trading.common import describe, list_seconds

log = logging.getLogger(__name__)

LISTINGS_PAUSE_SECONDS = 5  # between passes of keep_listings over the games on show (a local server: no need to spare it)
BTC_15M_RETRY_SECONDS = 3.0  # the next 15-minute window: listed again this often until it's there
BTC_15M_TRIES = 40  # (about two minutes)
LISTING_GAP_SECONDS = 1.0  # between games listed in the background (Kalshi says 429 when asked too fast)
LISTING_RETRIES = (1, 2, 4)  # seconds waited before trying a listing again (dropped, or told to slow down)
MAX_EXTRAS = 120  # extra markets streamed at once (the latest picked, plus any with open orders; a local page)


class Listings:
    """Extra markets: each game's (and Bitcoin's) markets on both platforms, listed, kept fresh and picked to stream.
    Mixed into GameBroadcaster (trading/broadcaster.py), whose __init__ sets what it uses."""

    async def list_pairs(self, client: httpx.AsyncClient, group: str) -> list[extras.Pair]:
        """A game's extra markets on both platforms (group: its Kalshi event ticker), or Bitcoin's
        (group BTC). Kept ready by keep_listings, so this answers at once from what's kept; a list
        older than EXTRAS_SECONDS is listed again in the background meanwhile. Only a group that
        hasn't been listed yet waits for it (see refresh_pairs)."""
        known = self.pair_lists.get(group)
        if known is None:
            return await self.refresh_pairs(client, group)
        if time.monotonic() - known[0] >= list_seconds(group) and self._list_client and group not in self._refreshing:
            self._refreshing.add(group)
            task = asyncio.get_running_loop().create_task(self._refresh_quietly(group))
            task.add_done_callback(lambda _: self._refreshing.discard(group))
        return known[1]

    async def _refresh_quietly(self, group: str) -> None:
        try:
            await self.refresh_pairs(self._list_client, group)
        except Exception as error:  # the old list stays; the next ask or pass tries again
            log.info("Couldn't list %s's markets again (%s)", group, describe(error))

    async def refresh_pairs(self, client: httpx.AsyncClient, group: str, fresh: float | None = None) -> list[extras.Pair]:
        """List a group's extra markets on both platforms now (unless listed in the last `fresh`
        seconds), and keep them. One game at a time (ticking a whole league asks for all of its
        games: the platforms refuse many at once), each once (asked again while it's being listed,
        it waits for that), and tried again if a connection drops or a platform says to slow down
        (HTTP 429), after a pause that grows."""
        lock = self._listing.setdefault(group, asyncio.Lock())
        async with lock, self._listings:
            known = self.pair_lists.get(group)
            if known and time.monotonic() - known[0] < (list_seconds(group) if fresh is None else fresh):
                return known[1]
            for wait in (*LISTING_RETRIES, None):
                try:
                    return await self._list_pairs(client, group)
                except (httpx.TransportError, httpx.HTTPStatusError) as error:
                    retry = isinstance(error, httpx.TransportError) or error.response.status_code == 429
                    if wait is None or not retry:
                        raise
                    if isinstance(error, httpx.HTTPStatusError):
                        after = error.response.headers.get("retry-after", "")
                        wait = max(wait, min(float(after), 10)) if after.replace(".", "", 1).isdigit() else wait
                    log.info("Listing %s's markets failed (%s); trying again in %gs", group, describe(error), wait)
                    await asyncio.sleep(wait)
            raise AssertionError("unreachable")

    async def _list_pairs(self, client: httpx.AsyncClient, group: str) -> list[extras.Pair]:
        if group == extras.BTC_GROUP:
            pairs = await extras.btc_pairs(client)
        elif group == extras.SOCCER_GROUP:
            pairs = await extras.soccer_pairs(client)
        else:
            matchup = next((m for m in self.matchups if m.kalshi.event_ticker == group), None)
            expired = matchup is None and self.expired_matchup(group)
            matchup = matchup or expired or None
            if matchup is None:
                raise LookupError("That game isn't on show")
            k, p = matchup.kalshi, matchup.polymarket
            league = next((name for name in extras.SERIES if k.series == f"KX{name}GAME"), "")
            pairs = await extras.game_pairs(client, league, k.event_ticker, k.away, k.home, p.slug, p.url, p.start,
                                            closed=bool(expired))
        if group not in (extras.BTC_GROUP, extras.SOCCER_GROUP) and matchup not in self.matchups:
            pairs = [dataclasses.replace(pair, kind=pair.kind, expired=True) for pair in pairs]
        self.pair_lists[group] = (time.monotonic(), pairs)
        self.known_pairs.update({pair.symbol: pair for pair in pairs})
        return pairs

    async def keep_listings(self, client: httpx.AsyncClient, pause: float = LISTINGS_PAUSE_SECONDS) -> None:
        """Keep every game on show's extra markets (and Bitcoin's) listed on both platforms, so the
        trading screen and spray table have them at once: Bitcoin first, then a game at a time,
        most traded first, each listed again once it's old (list_seconds). Until cancelled."""
        self._list_client = client
        rolling = asyncio.get_running_loop().create_task(self.keep_btc_rolling(client))  # Bitcoin's next markets, at once
        try:
            while True:
                groups = [m.kalshi.event_ticker for m in sorted(self.matchups, key=lambda m: m.kalshi.volume, reverse=True)]
                for group in [extras.BTC_GROUP, extras.SOCCER_GROUP, *groups]:
                    if group in self._refreshing:
                        continue
                    before = self.pair_lists.get(group, (None,))[0]
                    try:
                        await self.refresh_pairs(client, group)
                    except LookupError:
                        pass  # no longer on show
                    except (httpx.HTTPError, KeyError, ValueError) as error:
                        log.info("Couldn't list %s's markets (%s); trying again next pass", group, describe(error))
                    if self.pair_lists.get(group, (None,))[0] != before:  # listed now, not served from the cache
                        await asyncio.sleep(LISTING_GAP_SECONDS)  # leave Kalshi's rate limit room for everything else
                await asyncio.sleep(pause)
        finally:
            rolling.cancel()
            self._list_client = None

    async def keep_btc_rolling(self, client: httpx.AsyncClient, sleep=asyncio.sleep, clock=time.time) -> None:
        """List Bitcoin's next markets as soon as they open: Bitcoin's whole list is read again only
        every BTC_LIST_SECONDS, so a new 15-minute window (Kalshi lists only the one trading now)
        took a minute or more to show. A second past each quarter hour, list the 15-minute market
        alone, again every BTC_15M_RETRY_SECONDS until it's there; on the hour, when an hourly event
        (and at 5PM ET the daily) has just closed, all of Bitcoin's list first. Until cancelled."""
        while True:
            now = clock()
            roll = (math.floor(now / 900) + 1) * 900
            await sleep(max(0.0, roll + 1 - now))
            if roll % 3600 == 0:
                try:
                    await self.refresh_pairs(client, extras.BTC_GROUP, fresh=0)
                    self.auto_select()
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    log.info("Couldn't list Bitcoin's markets on the hour (%s); the next pass will", describe(error))
            for _ in range(BTC_15M_TRIES):
                if await self.list_btc_15m(client):
                    break
                await sleep(BTC_15M_RETRY_SECONDS)

    async def list_btc_15m(self, client: httpx.AsyncClient) -> bool:
        """List Bitcoin's 15-minute market alone, and put it in Bitcoin's kept list in place of the
        finished one (the rest of the list as it was); then pick the auto trader's markets again, so
        it trades it at once. True once one still to settle is listed."""
        if extras.BTC_GROUP not in self.pair_lists:
            return False  # not listed at all yet: keep_listings lists all of it
        try:
            fresh = await extras.btc_15m_pairs(client)
        except (httpx.HTTPError, KeyError, ValueError) as error:
            log.info("Couldn't list Bitcoin's 15-minute market (%s); trying again", describe(error))
            return False
        now = datetime.now(timezone.utc).isoformat()
        fresh = [p for p in fresh if (p.start or "") > now]
        if not fresh:
            return False
        at, pairs = self.pair_lists[extras.BTC_GROUP]
        if {p.symbol for p in fresh} <= {p.symbol for p in pairs}:
            return True  # listed already
        self.pair_lists[extras.BTC_GROUP] = (at, [p for p in pairs if not p.kind.startswith("15 min")] + fresh)
        self.known_pairs.update({p.symbol: p for p in fresh})
        log.info("Bitcoin's 15-minute market listed: %s", ", ".join(p.symbol for p in fresh))
        self.auto_select()
        return True

    def flipped(self, matchup: compare.Matchup) -> extras.Pair:
        """A game turned around: the other (home) team's "wins" contract, as an extra market. Kalshi
        has a market for each team; on Polymarket US it's the same market from its other side."""
        k, p = matchup.kalshi, matchup.polymarket
        info = compare.game_info(matchup, self.kalshi_rates)
        return extras.Pair(
            symbol=f"{p.names[k.home]} win", group=k.event_ticker, kind="Winner", title=p.title,
            kalshi_series=k.series, kalshi_ticker=k.tickers[k.home], polymarket_market=p.market,
            polymarket_is_yes=p.long == k.home, volume=k.volume, start=p.start,
            links=(("Kalshi", k.url), ("Polymarket", p.url)),
            kalshi_rate=info["fees"]["Kalshi"], polymarket_rate=info["fees"]["Polymarket"])

    def watch(self, pair: extras.Pair, publish: bool = True) -> None:
        """Stream an extra market (picked on the trading screen), dropping the oldest picked
        beyond MAX_EXTRAS that have no open orders, contracts held, auto trader rule on or recording.
        Those kept can take it past MAX_EXTRAS: a recording's markets were once dropped and picked
        again every pass (more Bitcoin markets recorded than MAX_EXTRAS), half a second's stall each
        time and gaps in the recording. publish=False: the caller sends the list once, after a batch."""
        if pair.symbol in self.extras:
            return
        self.extras[pair.symbol] = pair
        if len(self.extras) > MAX_EXTRAS:
            keep = set(self.auto.selected) | set(recorder.RECORDER.markets)
            for symbol in list(self.extras):
                if len(self.extras) <= MAX_EXTRAS:
                    break
                if symbol != pair.symbol and not self.paper.needs_prices(symbol) and symbol not in keep:
                    self.unwatch(symbol)
        self.extras_changed.set()
        if publish:
            self.publish_extras()

    def unwatch(self, symbol: str) -> None:
        if self.extras.pop(symbol, None):
            self.remove(symbol)
            self.extras_changed.set()

    def extra_infos(self) -> list[dict]:
        return [pair.info() for pair in self.extras.values()]

    def publish_extras(self) -> None:
        self._broadcast(sse(self.extra_infos(), event="extras"))

    async def watch_order_extras(self, client: httpx.AsyncClient) -> None:
        """Stream the extra markets that open orders are on, or that contracts are still held of (so
        the P/L can value them), e.g. read back after a restart: once their game is on show (or for
        Bitcoin, at once)."""
        on_show = {compare.symbol(m) for m in self.matchups} | set(self.extras)
        known = dict(self.paper.priced_markets())
        if self.pick_auto_markets(self.tradeable()):  # its markets' volumes change: picked again each pass
            self.publish_paper()
        auto = [(s, None) for s in self.auto.selected if s not in known]  # the auto trader's markets too
        for symbol, ticker in [*known.items(), *auto]:
            if symbol in on_show or (ticker and ticker in self.finished_tickers):
                continue
            pair = self.known_pairs.get(symbol)
            # a flipped game: the home team's market of a game on show
            home = ticker and next((m for m in self.matchups if m.kalshi.tickers.get(m.kalshi.home) == ticker), None)
            if pair is None and home:
                pair = self.flipped(home)
                self.known_pairs[pair.symbol] = pair
            if pair is None:
                group = self.group_of(symbol, ticker)
                if group is None:
                    continue
                try:
                    await self.list_pairs(client, group)
                except (httpx.HTTPError, LookupError, KeyError, ValueError) as error:
                    log.warning("Couldn't list %s's markets (%s)", group, describe(error))
                    continue
                pair = self.known_pairs.get(symbol)
            if pair:
                self.watch(pair)
                on_show.add(pair.symbol)

    def group_of(self, symbol: str, ticker: str | None) -> str | None:
        """The game on show (its Kalshi event ticker) an extra market belongs to, or Bitcoin's group:
        from its Kalshi market, or else from its name ("DAL@SEA SEA -6.5" is a DAL@SEA market)."""
        if (ticker or "").startswith((extras.BTC_SERIES, extras.BTC_15M_SERIES)) or symbol.startswith("BTC "):
            return extras.BTC_GROUP
        if (ticker or "").split("-")[0] in extras.SOCCER_LEAGUES:
            return extras.SOCCER_GROUP
        if ticker and "-" in ticker:
            game = ticker.split("-")[1]
            found = next((m.kalshi.event_ticker for m in self.matchups if m.kalshi.event_ticker.endswith("-" + game)), None)
            if found:
                return found
        return next((m.kalshi.event_ticker for m in self.matchups
                     if symbol.startswith(f"{m.kalshi.away}@{m.kalshi.home} ")), None)
