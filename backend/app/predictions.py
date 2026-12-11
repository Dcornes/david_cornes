"""The same game's prices on Kalshi and Polymarket, streamed to browsers like the live markets page.

The games are the three most traded open NFL and NBA games on Kalshi (when they're picked) that
aren't all but decided and that Polymarket also lists, at most one per first-listed team. Each is
watched to the end: kept until Kalshi stops trading it (the game is over), then the next most
traded one takes its place. Kalshi's REST API is asked every two minutes whether a game is over.

Both platforms' live order books stream in over websockets (Kalshi's with the site's API key;
without one, its prices are polled instead): all the time on Render, so the charts are always
full, and elsewhere only while someone has the page open (see run_predictions). Nothing is sent
to browsers unless the page is open. Each game's first-listed team's "wins" contract is
published like a crypto pair on the markets page: each platform's bid and ask, the best of each
across them, the spread and whether it's crossed.
"""

import asyncio
import collections
import concurrent.futures
import dataclasses
import logging
import os
import math
import time
from datetime import datetime, timedelta, timezone

import httpx
from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse
from prediction_markets import compare, extras, kalshi, kalshi_ws, tls, polymarket_us as pm_us
from pydantic import BaseModel

from app import auto_trader, game_scores, latency, live_orders, order_sender, order_store, paper_trading, polymarket_us, rate_limits, resting, spread_history
from app.streaming import QuoteBroadcaster, event_stream, price_changed, run_while_watched, sse

log = logging.getLogger(__name__)

POLL_SECONDS = 2  # Kalshi's prices when there's no API key for its websocket
SAMPLE_SECONDS = 30  # quiet games get a chart point this often (charts join points up to 90 s apart)
RESTART_SECONDS = 60  # if streaming fails altogether, start again this much later
CHECK_SECONDS = 120  # how often to ask Kalshi whether a game is over (and look for games, when short)
RECONNECT_SECONDS = (1, 30)  # a dropped websocket is retried after 1 s, doubling up to 30 s
# Games shown at once, most traded first: 3 on the public site, all that match (up to 40) on a
# local server, for the trading screen. PREDICTIONS_GAMES overrides.
# The live site's public prediction page shows 3 games; the trading screen (local, or behind signing in) many more.
GAMES = int(os.environ.get("PREDICTIONS_GAMES") or (3 if os.environ.get("RENDER") and not paper_trading.trading_page() else 80))
# Kalshi games looked up on Polymarket per search, most traded first: every open one on a local server
LOOKUPS = compare.MAX_LOOKUPS if os.environ.get("RENDER") and not paper_trading.trading_page() else 100
EXPIRED_SECONDS = 24 * 60 * 60  # a finished game stays in the trading screen's list this long
SIZE_STEP = 1000  # a bid or ask size change bigger than this (contracts) is sent, as well as price changes
SEARCH_RETRY_SECONDS = 15 * 60  # with fewer than GAMES games, look for more this often
FEES_SECONDS = 6 * 60 * 60  # how often to ask for Kalshi's fees (they rarely change)
FEES_RETRY_SECONDS = 15 * 60  # ...and to try again after an error
PLATFORMS = ("Kalshi", "Polymarket")
EXTRAS_SECONDS = 600  # a game's (or Bitcoin's) list of extra markets older than this is listed again
LISTINGS_PAUSE_SECONDS = 5  # between passes of keep_listings over the games on show (a local server: no need to spare it)
EXIT_WAIT_SECONDS = 5.0  # stopping: how long to wait for resting orders' placings to be answered, to cancel them
BTC_15M_RETRY_SECONDS = 3.0  # the next 15-minute window: listed again this often until it's there
BTC_15M_TRIES = 40  # (about two minutes)
BTC_LIST_SECONDS = 60  # Bitcoin's list is listed again sooner: its hourly strikes roll over every hour
DOWN_SECONDS = 5  # a platform whose prices have been down this long has every working order cancelled
# A platform whose books haven't changed for FROZEN_SECONDS while the other's changed at least
# FROZEN_OTHER_UPDATES times is taken as halted, though still connected (Polymarket US froze every book
# at once on 2026-12-10 and kept its websocket open). FROZEN_CHECK_SECONDS: how often that's checked.
FROZEN_SECONDS = 120
FROZEN_OTHER_UPDATES = 20
FROZEN_CHECK_SECONDS = 10
EXTRAS_SETTLE_SECONDS = 1.0  # the extra markets' feeds restart once their set has stopped changing this long
PUBLISH_SOON_SECONDS = 0.5  # resting orders' changes reach the screens at most this often
LAG_WARN_SECONDS = 0.5  # the event loop held up this long is logged (watch_lag)
LISTING_GAP_SECONDS = 1.0  # between games listed in the background (Kalshi says 429 when asked too fast)
LISTINGS_AT_ONCE = 1  # games' extra markets listed at the same time (see GameBroadcaster.list_pairs)
LISTING_RETRIES = (1, 2, 4)  # seconds waited before trying a listing again (dropped, or told to slow down)
MAX_EXTRAS = 120  # extra markets streamed at once (the latest picked, plus any with open orders; a local page)
DEVIATION_SECONDS = 15 * 60  # a contract's spread deviation is worked out at most this often
MAX_DEVIATIONS = 60  # contracts whose deviation is worked out per request (most traded first)
MIN_POINTS = 20  # chart points a deviation needs to be suggested
TRADED_SUGGESTIONS = 12  # the most traded markets added to the suggested pool, beside the ones that moved most
PER_KIND = 3  # suggestions from one game's (or Bitcoin hour's) markets of one kind
MATCH_DEPTH = 50  # order book levels per side that paper orders can walk


def size(value: str | None) -> float:
    return float(value) if value else 0.0


def price_or_size_changed(old: dict | None, new: dict) -> bool:
    """A platform's quote is sent when a price changes, or a bid or ask size moves by more than
    SIZE_STEP contracts from what browsers last got (so slow drifts add up and are sent too)."""
    if price_changed(old, new):
        return True
    return any(abs(size(new[side]) - size(old[side])) > SIZE_STEP for side in ("bid_quantity", "ask_quantity"))


class GameBroadcaster(QuoteBroadcaster):
    """The markets page's broadcaster, plus a `games` message listing the games on show (each with
    the symbol of its contract), and quotes sent on big size changes as well as price changes."""

    def __init__(self) -> None:
        super().__init__(changed=price_or_size_changed, keep_history=True)
        # The games on show and the ones watched to the end. Kept when nobody is watching
        # (reset() doesn't clear them), so the next viewer gets the same games, not new picks.
        self.matchups: list[compare.Matchup] = []
        self.finished: set[str] = set()
        self.kalshi_rates: dict[str, float | None] = {}  # series -> taker fee rate, once known
        self.paper = paper_trading.PaperTrader()  # paper orders on the spread books (local only)
        self.scores = game_scores.Scores()  # the games' live scores, from Kalshi (local only)
        # symbol -> platform -> its live order book (from the websockets; none while polling Kalshi)
        self.books: dict[str, dict[str, object]] = {}
        self.live_on = False  # the trading screen's Live switch: new orders are live (app/live_orders.py)
        self._sending: set[asyncio.Task] = set()  # live fills' legs on their way to the platforms
        self._balances: asyncio.Task | None = None  # a balance read under way (see refresh_balances)
        self._balances_again = False  # and whether another is wanted after it
        # Each platform's real account balance, read when an order is sent to it (see refresh_balances)
        self.exchange_balances: dict[str, dict] = {}
        # Extra markets on both platforms (spreads, totals, props, Bitcoin; prediction_markets/extras.py):
        # the ones listed so far by symbol, each group's list (when read, pairs), and the ones streamed
        self.known_pairs: dict[str, extras.Pair] = {}
        self.pair_lists: dict[str, tuple[float, list[extras.Pair]]] = {}
        self.extras: dict[str, extras.Pair] = {}
        self.extras_changed = asyncio.Event()
        # Platforms whose prices have dropped: the wait before their orders are cancelled (see platform_down)
        self._down: dict[str, asyncio.Task] = {}
        # Platforms taken as down now (prices gone, or books frozen): why. No orders or auto trading till back.
        self.halted: dict[str, str] = {}
        # Each platform's last book change (monotonic), and the other platform's book changes since
        self._book_seen: dict[str, float] = {}
        self._others_since: dict[str, int] = {name: 0 for name in PLATFORMS}
        self.alert: dict | None = None  # the latest platform-down alert, for screens opened since
        # Games that finished in the last day: (when, the game, its final score), newest first
        self.expired: list[tuple[float, compare.Matchup, dict | None]] = []
        self.finished_tickers: set[str] = set()  # Kalshi markets seen finished: not streamed again
        self._listing: dict[str, asyncio.Lock] = {}  # a lock per game being listed (see list_pairs)
        self._listings = asyncio.Semaphore(LISTINGS_AT_ONCE)
        self._list_client: httpx.AsyncClient | None = None  # keep_listings's, for lists listed again in the background
        self._refreshing: set[str] = set()
        self.auto = auto_trader.AutoTrader()  # trades markets by itself past a threshold (app/auto_trader.py)
        self.options = auto_trader.Options()  # the settings tab: paper latency and the live cushion
        self.moves = auto_trader.Moves()  # each contract's recent mids, for the auto trader's fast-market check
        self._auto_waiting: set[str] = set()  # markets whose auto trade is on its way (paper latency)
        self._delayed: set[asyncio.Task] = set()
        self._tick: float | None = None  # when the price being published arrived (perf_counter)
        # The auto trader's resting orders on Polymarket, hedged on Kalshi (the settings tab's order type; app/resting.py)
        self.rester = resting.Rester(self.rest_place, self.rest_cancel, self.rest_filled, self.rest_stop)
        self.auto.on_stop = lambda: self.rester.pull_all("the auto trader stopped")
        self.order_stream_up = False  # Polymarket US's private websocket (its order updates) is connected
        self._resting: set[asyncio.Task] = set()  # resting orders' placings, cancels and hedges under way
        self.stopping = False  # the server is stopping: no new resting orders (cancel_resting_on_exit)
        self._publish_soon: asyncio.TimerHandle | None = None  # a coalesced publish waiting (publish_paper_soon)

    def publish(self, snapshot: dict) -> None:
        """Publish a contract's new prices, fill any paper orders they reach, and let the auto
        trader trade it if they're far enough past breakeven."""
        self._tick = time.perf_counter()  # for latency's "price_to_send" (match)
        try:
            super().publish(snapshot)
            symbol = snapshot["symbol"]
            self.moves.record(snapshot)  # for the auto trader's fast-market check
            if paper_trading.enabled() and self.paper.has_open(symbol):
                self.match(symbol, snapshot)
            if self.auto.on and paper_trading.enabled() and not self.halted:
                self.auto_go(symbol, snapshot)
        finally:
            latency.record("tick", (time.perf_counter() - self._tick) * 1000)
            self._tick = None

    def auto_go(self, symbol: str, snapshot: dict) -> None:
        """The auto trader's turn on new prices, by the settings tab's order type: take both
        platforms at once (auto_trade), or keep resting orders on Polymarket (rest_trade)."""
        if self.options.order_type == "rest":
            self.rest_trade(symbol, snapshot)
        else:
            self.auto_trade(symbol, snapshot)

    # --- resting orders (app/resting.py) ---

    def rest_trade(self, symbol: str, snapshot: dict) -> None:
        """Fill any paper resting orders the new prices trade through, then keep the market's
        resting orders fair for them (placing, moving or pulling them)."""
        auto = self.auto
        quotes = paper_trading.platform_quotes(snapshot)
        self.rester.paper_fills(symbol, quotes)
        if not auto.on:  # a fill's hedge may have stopped it
            return
        if symbol not in auto.selected or auto.settings.quantity < 1:
            self.rester.pull_symbol(symbol, "not one of the auto trader's markets")
            return
        live = auto.mode == "live"
        if live and not self.live_status()["on"]:
            auto.stop("Live trading is off")  # never carries on as paper
            self.publish_paper()
            return
        quantity = auto.settings.quantity
        with latency.Timer("rest_check", auto.mode):
            note = self.rester.update(symbol, quotes, self.fee_rates(symbol).get("Kalshi"), self.options, quantity, live,
                                      self.rest_blocked(symbol, live, quantity))
        activity = auto.note(symbol)
        if note and activity.note != note:
            activity.note, activity.last_at = note, auto_trader.now()
            self.publish_paper_soon()

    def rest_blocked(self, symbol: str, live: bool, quantity: float) -> str | None:
        """Why a market can't have resting orders now, or None: a fast market (the settings tab's
        check), close to settlement, Polymarket's order stream not connected (live: its fills
        couldn't be seen), or not enough money for an order on each platform."""
        options = self.options
        if options.fast_move_cents is not None:
            risky = auto_trader.too_risky(options, self.moves, symbol, 0.0, PLATFORMS)
            if risky:
                return risky.replace("Skipped: ", "fast market: ")
        pair = self.known_pairs.get(symbol)
        if pair is not None and pair.group == extras.BTC_GROUP and pair.start:
            try:
                left = (datetime.fromisoformat(pair.start.replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
            except ValueError:
                left = None
            if left is not None and left < options.settle_stop_seconds:
                return f"settles in {max(left, 0):.0f} s"
        if live and not self.order_stream_up:
            return "Polymarket's order stream isn't connected"
        for platform in PLATFORMS:
            available = self.available(platform, live)
            if available is None:
                return f"{platform}'s balance isn't known"
            if live and platform == "Polymarket":  # its buying power leaves out what resting orders hold
                available += sum(q.left() for q in self.rester.quotes.values() if q.live)
            if not live:
                available -= self.rester.held()
            if available < quantity:
                return f"not enough on {platform}{'' if live else ' (paper)'}: {available:.2f} for {quantity} contracts"
        return None

    def _rest_task(self, coroutine) -> None:
        task = asyncio.get_running_loop().create_task(coroutine)
        self._resting.add(task)
        task.add_done_callback(self._resting.discard)

    def rest_place(self, quote: resting.Quote) -> None:
        """Rester's callback: send a resting order (a paper one rests at once)."""
        markets = self.instruments().get(quote.symbol, {})
        quote.is_yes = markets.get("polymarket_is_yes", True)
        if not quote.live:
            return
        if self.stopping:  # nothing would follow it after the server stops
            self.rester.placed(quote, {"status": "refused", "message": "the server is stopping"})
            return
        market, signer = markets.get("Polymarket"), polymarket_us.key()
        if not market or signer is None:
            self.rester.placed(quote, {"status": "refused", "message": "no Polymarket US market" if not market else "no Polymarket US key"})
            return
        sending = order_sender.SENDER.submit(lambda client: live_orders.place_resting(
            client, signer, market, quote.is_yes, quote.action, quote.price, quote.quantity))
        self._rest_task(self._rest_placed(quote, sending))

    async def _rest_placed(self, quote: resting.Quote, sending: concurrent.futures.Future) -> None:
        try:
            result = await asyncio.wrap_future(sending)
        except Exception as error:
            log.error("Placing a resting order for %s failed", quote.symbol, exc_info=error)
            result = {"status": "unknown", "message": f"{error.__class__.__name__}: {error}"}
        log.info("Resting order %s %g %s at %.2f: %s %s", quote.action, quote.quantity, quote.symbol, quote.price,
                 result.get("status"), result.get("exchange_order_id") or result.get("message") or "")
        self.rester.placed(quote, result)
        self.publish_paper_soon()

    def rest_cancel(self, quote: resting.Quote) -> None:
        """Rester's callback: pull a resting order (a paper one is gone at once)."""
        if not quote.live:
            return
        market, signer = self.instruments().get(quote.symbol, {}).get("Polymarket"), polymarket_us.key()
        if not market or signer is None or not quote.order_id:
            self.rester.cancelled(quote, {"status": "unknown", "message": "no Polymarket US market or key"})
            return
        sending = order_sender.SENDER.submit(lambda client: live_orders.cancel_resting(client, signer, quote.order_id, market))
        self._rest_task(self._rest_cancelled(quote, sending))

    async def _rest_cancelled(self, quote: resting.Quote, sending: concurrent.futures.Future) -> None:
        try:
            result = await asyncio.wrap_future(sending)
        except Exception as error:
            log.error("Cancelling a resting order for %s failed", quote.symbol, exc_info=error)
            result = {"status": "unknown", "message": f"{error.__class__.__name__}: {error}"}
        log.info("Resting order %s for %s cancelled (%s): %s", quote.order_id, quote.symbol, quote.why, result.get("status"))
        self.rester.cancelled(quote, result)
        latest = self.latest.get(quote.symbol)
        if latest and self.auto.on and self.options.order_type == "rest" and not self.halted:
            self.rest_trade(quote.symbol, latest)  # moving it: the new price goes up now
        self.publish_paper_soon()

    def rest_filled(self, quote: resting.Quote, shares: float, price: float) -> None:
        """Rester's callback: some of a resting order filled on Polymarket at `price`. Live: its
        hedge goes to Kalshi first, before anything else; then it's recorded as an auto trade."""
        symbol = quote.symbol
        markets = self.instruments().get(symbol, {})
        ticker = markets.get("Kalshi")
        kalshi_action = "sell" if quote.action == "buy" else "buy"
        limit = resting.hedge_limit(quote, self.options.worst_hedge_cents, self.options.rest_hold_cents)
        sending = None
        if quote.live:
            key = kalshi_key()
            sending = order_sender.SENDER.submit(lambda client: live_orders.hedge_kalshi(
                client, key, ticker, kalshi_action, limit, shares))
            kalshi_price, hedged = quote.kalshi_price, None
        else:  # paper: against Kalshi's book now, at its best price if that's within the limit
            latest = self.latest.get(symbol) or {}
            k = paper_trading.platform_quotes(latest).get("Kalshi") or {}
            best = k.get("bid") if kalshi_action == "sell" else k.get("ask")
            ok = best is not None and (best >= limit - 1e-9 if kalshi_action == "sell" else best <= limit + 1e-9)
            kalshi_price, hedged = (best, shares) if ok else (quote.kalshi_price, 0.0)
        activity = self.auto.note(symbol)
        activity.trades += 1
        activity.last_at = auto_trader.now()
        activity.note = (f"Polymarket filled: {quote.action} {shares:g} at {price:.2f}"
                         + (": hedging on Kalshi" if quote.live else f"; Kalshi {kalshi_action} {'at ' + format(kalshi_price, '.2f') if hedged else 'missed'}"))
        fill = None
        try:
            order_id = order_store.order_ids(1)[0]
            side = "sell" if kalshi_action == "sell" else "buy"  # the K − P spread: selling it sells Kalshi
            order = self.paper.place(symbol, auto_trader.BOOK, side, round(quote.kalshi_price - price, 4), shares, order_id,
                                     live=quote.live, ticker=ticker, auto=True)
            fill = self.paper.rest_fill(order, quote.action, price, kalshi_price, shares, self.fee_rates(symbol), hedged,
                                        quote.order_id if quote.live else None, self.depth(symbol, 1))
            order_store.save([order], [fill], self.instruments())
        except Exception:
            log.exception("Couldn't record a resting order's fill on %s", symbol)
        if quote.live:
            self._rest_task(self._rest_hedged(quote, shares, fill, sending))
        else:
            self.rester.hedged(quote, shares, hedged, self.options.unhedged_cap,
                               None if hedged else f"Kalshi's best price was past {limit:.2f}")
            if fill:
                self.auto.tally(paper_trading.actual(fill))
        self.publish_paper_soon()

    async def _rest_hedged(self, quote: resting.Quote, shares: float, fill: dict | None,
                           sending: concurrent.futures.Future) -> None:
        try:
            result = await asyncio.wrap_future(sending)
        except Exception as error:
            log.error("Hedging a resting order's fill on %s failed", quote.symbol, exc_info=error)
            result = live_orders.failed(f"{error.__class__.__name__}: {error}", status="unknown")
        log.info("Hedge of %g %s on Kalshi: %s %g", shares, quote.symbol, result.get("status"), result.get("quantity") or 0)
        if fill:
            fill["legs"][0].update(result)
            order_store.save([], [fill], self.instruments())
            self.auto.tally(paper_trading.actual(fill))
        activity = self.auto.note(quote.symbol)
        hedged = result.get("quantity") or 0.0
        activity.note = (f"Hedged on Kalshi: {hedged:g} at {result['price']:.2f}" if hedged >= shares - 1e-9 and result.get("price")
                         else f"Kalshi hedge {result.get('status')}: {hedged:g} of {shares:g}")
        self.rester.hedged(quote, shares, hedged, self.options.unhedged_cap, result.get("message"))
        await self.refresh_balances()
        self.publish_paper_soon()

    def rest_stop(self, reason: str) -> None:
        """Rester's callback: stop the auto trader (its orders come down)."""
        self.auto.stop(reason)
        self.publish_paper()

    def rest_execution(self, execution: dict) -> None:
        """Polymarket US's order stream: an execution of one of the account's orders."""
        self.rester.execution(execution)
        self.publish_paper_soon()

    async def cancel_resting_on_exit(self, wait: float = EXIT_WAIT_SECONDS) -> None:
        """The server is stopping (or reloading): cancel live resting orders, which Polymarket keeps
        (good-till-cancel) and nothing here would follow after. No new ones are placed from now on,
        and placings still waiting for Polymarket's answer are waited for (up to `wait` seconds), so
        an order whose id only comes back now is cancelled too: on 2026-12-11 one placed just as the
        server reloaded was left resting, unfollowed, and filled."""
        self.stopping = True
        live_quotes = lambda: [q for q in self.rester.quotes.values() if q.live]
        if any(q.state == "placing" for q in live_quotes()) and self._resting:
            await asyncio.wait(set(self._resting), timeout=wait)
        live = [q for q in live_quotes() if q.order_id and q.state in ("resting", "cancelling", "placing")]
        for q in live_quotes():
            if not q.order_id:
                log.error("Server stopping: a resting order on %s (%s %g at %.2f) got no answer in %gs: check Polymarket for it",
                          q.symbol, q.action, q.quantity, q.price, wait)
        signer = polymarket_us.key()
        if not live or signer is None:
            return
        async with rate_limits.client(timeout=live_orders.TIMEOUT) as client:
            for quote in live:
                market = self.instruments().get(quote.symbol, {}).get("Polymarket") or ""
                try:
                    result = await live_orders.cancel_resting(client, signer, quote.order_id, market)
                except Exception as error:  # still try the others
                    result = {"status": "unknown", "message": str(error)}
                log.warning("Server stopping: resting order %s on %s cancelled: %s", quote.order_id, quote.symbol, result.get("status"))

    def order_stream_connected(self) -> None:
        self.order_stream_up = True

    def auto_trade(self, symbol: str, snapshot: dict) -> None:
        """If the auto trader may trade this market and its K − P book is past breakeven plus the
        edge: place an order (paper or live, its mode) for its quantity at that threshold, fill it
        against the books at once, and cancel whatever didn't fill. A live trade's market then
        waits for the platforms' answers (auto_answered) before it can trade again."""
        auto = self.auto
        if not auto.armed(symbol) or symbol in self._auto_waiting:
            return
        with latency.Timer("check", auto.mode):
            checked = self.auto_check(symbol, snapshot)
        if checked is None:
            return
        side, price, quantity, live = checked
        arrival = paper_trading.touch(snapshot, auto_trader.BOOK, side)  # the price it was sent at
        delay = self.options.delay(live)
        if not delay:
            self.auto_execute(symbol, snapshot, side, price, quantity, live, arrival)
            return
        activity = auto.note(symbol)
        self._auto_waiting.add(symbol)  # paper latency: it reaches the book later, and tries the prices then
        activity.note = f"{'Buying' if side == 'buy' else 'Selling'} at {price:+.4g}: on its way ({delay} ms)"
        self.publish_paper()
        task = asyncio.get_running_loop().create_task(self.auto_after(symbol, side, price, quantity, arrival, delay))
        self._delayed.add(task)
        task.add_done_callback(self._delayed.discard)

    def auto_check(self, symbol: str, snapshot: dict) -> tuple[str, float, float, bool] | None:
        """The auto trader's pre-trade check: whether the prices are past its threshold and both
        legs fit the balances. (side, price, quantity, live) to trade, or None."""
        auto = self.auto
        details: dict = {}
        decision = auto_trader.decide(auto.settings, snapshot, self.depth(symbol, MATCH_DEPTH), self.fee_rates(symbol), details)
        if decision is None:
            return
        side, price = decision
        risky = auto_trader.too_risky(self.options, self.moves, symbol, details.get("past", 0.0), PLATFORMS)
        if risky:
            activity = auto.note(symbol)
            if activity.note != risky:
                activity.note = risky
                activity.skipped += 1
                log.info("Auto trader, %s: %s", symbol, risky)
                self.publish_paper()
            return None
        live = auto.mode == "live"
        if live and not self.live_status()["on"]:
            auto.stop("Live trading is off")  # never carries on as paper
            self.publish_paper()
            return
        quantity = auto.settings.quantity
        activity = auto.note(symbol)
        for platform in PLATFORMS:  # both legs must fit: up to $1 a contract on each platform
            available = self.available(platform, live)
            if available is None or available < quantity:
                note = (f"{platform}'s balance isn't known" if available is None
                        else f"Not enough on {platform}{'' if live else ' (paper)'}: {available:.2f} for {quantity} contracts")
                if activity.note != note:
                    activity.note = note
                    self.publish_paper()
                return None
        return side, price, quantity, live

    async def auto_after(self, symbol: str, side: str, price: float, quantity: float, arrival: float | None,
                         delay: int) -> None:
        """A paper auto trade with simulated latency: after the wait, try the book as it is then
        (unless the auto trader was switched off or to live meanwhile)."""
        try:
            await asyncio.sleep(delay / 1000)
        finally:
            self._auto_waiting.discard(symbol)
        snapshot = self.latest.get(symbol)
        if not self.auto.on or self.auto.mode != "paper" or snapshot is None:
            self.auto.note(symbol).note = "Not sent: the auto trader stopped while it was on its way"
            self.publish_paper()
            return
        self.auto_execute(symbol, snapshot, side, price, quantity, False, arrival, delay)

    def auto_execute(self, symbol: str, snapshot: dict, side: str, price: float, quantity: float, live: bool,
                     arrival: float | None, delay: int = 0) -> None:
        """Place the auto trader's order, fill it against the books at once, and cancel whatever
        didn't fill."""
        auto = self.auto
        activity = auto.note(symbol)
        if live and auto.over_limit():  # a runaway loop is stopped, not left to send (Knight Capital)
            self.publish_paper()
            return
        try:
            order_id = order_store.order_ids(1)[0]
        except Exception:
            log.exception("Couldn't get a client order id for the auto trader")
            auto.stop("Couldn't get an order id from the database")
            self.publish_paper()
            return
        ticker = self.instruments().get(symbol, {}).get("Kalshi")
        order = self.paper.place(symbol, auto_trader.BOOK, side, price, quantity, order_id, live=live, ticker=ticker,
                                 arrival=arrival, auto=True, delay_ms=delay or None)
        if live:
            auto.pending[symbol] = order.id
        else:
            auto.paper_at[symbol] = time.monotonic()
        order_store.save([order])
        fills = [f for f in self.match(symbol, snapshot) if f["order_id"] == order.id]
        if self.paper.cancel(order.id, reason="auto: rest not there"):  # nothing rests
            order_store.save([order])
        activity.last_at = auto_trader.now()
        for fill in fills:
            if not live:  # a live fill counts once both platforms have answered (auto_answered)
                auto.tally(fill)
        if fills:
            activity.trades += 1
            filled = sum(f["quantity"] for f in fills)
            activity.note = f"{'Bought' if side == 'buy' else 'Sold'} {filled:g} at {price:+.4g}"
            if live:
                auto.unanswered[order.id] = len(fills)
                activity.note += ": waiting for both platforms"
        else:  # the prices moved before it got there
            auto.pending.pop(symbol, None)
            activity.note = "Prices moved before it traded"
        self.publish_paper()

    def available(self, platform: str, live: bool) -> float | None:
        """A platform's money free for new orders: the real account's (live), or the paper
        account's cash less what its open paper orders hold ($1 a contract still to fill)."""
        if live:
            return (self.exchange_balances.get(platform) or {}).get("available")
        account = self.paper.accounts.get(platform)
        if account is None:
            return None
        held = sum(o.working() for o in self.paper.open_orders() if not o.live)
        return account.cash - held

    def auto_answered(self, fill: dict) -> None:
        """Both platforms answered one of an auto trade's live fills. Once all of them have, the
        market may trade again (now, if the prices are still there). A leg that didn't fill in full
        stops the auto trader, so it never trades on a broken hedge."""
        order_id = fill["order_id"]
        if order_id not in self.auto.unanswered:
            return
        symbol = fill["symbol"]
        activity = self.auto.note(symbol)
        self.auto.tally(paper_trading.actual(fill))  # only what both platforms filled
        missed = [leg for leg in fill["legs"] if leg.get("status") != "filled"]
        if missed:
            leg = missed[0]
            self.auto.stop(f"{symbol}: the {leg['platform']} leg was {leg.get('status') or 'not answered'}"
                           f"{' (' + leg['message'] + ')' if leg.get('message') else ''}; check both accounts")
            activity.note = f"{leg['platform']} leg {leg.get('status')}: auto trader stopped"
        self.auto.unanswered[order_id] -= 1
        if self.auto.unanswered[order_id] > 0:
            return
        del self.auto.unanswered[order_id]
        if self.auto.pending.get(symbol) == order_id:
            del self.auto.pending[symbol]
        if not missed:
            activity.note = "Traded: both platforms filled"
        latest = self.latest.get(symbol)
        if latest and self.auto.on:
            self.auto_trade(symbol, latest)  # again, if the prices are still there

    def match(self, symbol: str, snapshot: dict) -> list[dict]:
        """Fill the open orders a contract's prices reach: save the fills, send live ones' legs."""
        ticker = self.instruments().get(symbol, {}).get("Kalshi")
        fills = self.paper.match(snapshot, self.fee_rates(symbol), self.depth(symbol, MATCH_DEPTH), ticker)
        if fills:
            instruments = self.instruments()
            for fill in fills:  # live legs go to the order sender's thread first, before anything else
                if fill.get("live"):
                    sending = order_sender.SENDER.send_fill(fill, instruments, kalshi_key())
                    task = asyncio.get_running_loop().create_task(self.send_live(fill, sending, instruments))
                    self._sending.add(task)
                    task.add_done_callback(self._sending.discard)
                if self._tick is not None:  # the price arrived to its fill made (and its legs queued, if live)
                    latency.record("price_to_send", (time.perf_counter() - self._tick) * 1000, "live" if fill.get("live") else "paper")
            self.save_fills(fills)
            self.publish_paper()
        return fills

    async def send_live(self, fill: dict, sending: concurrent.futures.Future, instruments: dict) -> None:
        """Wait for the order sender (app/order_sender.py) to send a live fill's legs, then save
        and show what the platforms answered."""
        try:
            order_sender.apply_legs(fill, await asyncio.wrap_future(sending))
        except Exception as error:
            log.error("Sending trade %s failed", fill["trade_id"], exc_info=error)
            for leg in fill["legs"]:
                if leg.get("status") == "sending":
                    leg.update(live_orders.failed(f"{error.__class__.__name__}: {error}", status="unknown"))
        finally:
            stopped = self.paper.confirmed(fill)  # a reload order's next clip, or its end if a leg didn't fill
            if stopped:
                log.warning("Reload order %s stopped: a leg of trade %s didn't fill", stopped.id, fill["trade_id"])
                order_store.save([stopped])
            order_store.save([], [fill], instruments)
            if any(leg["platform"] == "Kalshi" and leg.get("status") != "not_sent" for leg in fill["legs"]):
                await self.refresh_balances()  # an order went to Kalshi: its balance has changed
            self.auto_answered(fill)  # after the balance, so a next auto trade is checked against it
            self.publish_paper()

    def polymarket_balance(self, balance: dict) -> None:
        """Polymarket US pushed the account's balance (app/polymarket_us.py)."""
        self.exchange_balances["Polymarket"] = {**balance, "portfolio_value": None,
                                                "at": int(time.time() * 1000), "error": None}
        self.publish_paper()

    def polymarket_balance_lost(self, message: str) -> None:
        """Its websocket dropped: keep the last balance, say why it may be stale. Its order updates
        dropped with it: live resting orders' fills can't be seen, so they're pulled (the auto
        trader stops)."""
        self.order_stream_up = False
        if any(q.live for q in self.rester.quotes.values()):
            self.auto.stop(f"Polymarket's order stream dropped ({message}): resting orders cancelled; "
                           "check Polymarket for any fill while it was down")
        last = self.exchange_balances.get("Polymarket") or {"available": None, "portfolio_value": None, "at": None}
        self.exchange_balances["Polymarket"] = {**last, "error": f"Reconnecting ({message})"}
        self.publish_paper()

    async def refresh_balances(self, polymarket: bool = False) -> None:
        """Read the real Kalshi account's available balance over REST (it has no balance
        websocket). Polymarket US pushes its own over a websocket (see keep_orders); it's read over
        REST too when it isn't known yet, or when `polymarket` asks for it (live trading turned on).
        Kalshi allows one balance read a second: asked again while a read is under way (a burst of
        fills), one more read follows it rather than one each. Sent by the order sender's thread,
        which keeps its connections to the exchanges warm."""
        if polymarket:
            await self._read_balances(polymarket=True)
            return
        if self._balances and not self._balances.done():
            self._balances_again = True
            return await asyncio.shield(self._balances)
        self._balances = asyncio.get_running_loop().create_task(self._read_balances_until_current())
        await asyncio.shield(self._balances)

    async def _read_balances_until_current(self) -> None:
        await self._read_balances()
        while self._balances_again:
            self._balances_again = False
            await self._read_balances()

    async def _read_balances(self, polymarket: bool = False) -> None:
        key = kalshi_key()
        if key is not None:
            self.exchange_balances["Kalshi"] = await order_sender.SENDER.run(
                lambda client: live_orders.kalshi_balance(key, client))
        signer = polymarket_us.key()
        if signer is not None and (polymarket or "Polymarket" not in self.exchange_balances):
            # the websocket may send nothing at first
            found = await order_sender.SENDER.run(lambda client: polymarket_us.read_balance(signer, client))
            if found:
                self.polymarket_balance(found)

    def save_fills(self, fills: list[dict]) -> None:
        """Save new fills and their orders to the database (see app/order_store.py)."""
        orders = [o for o in (self.paper.order(i) for i in dict.fromkeys(f["order_id"] for f in fills)) if o]
        order_store.save(orders, fills, self.instruments())

    def live_status(self) -> dict:
        status = live_orders.status(self.live_on, kalshi_key())
        self.live_on = status["on"]
        return status

    def paper_state(self) -> dict:
        live = self.live_status()
        if self.auto.on and self.auto.mode == "live" and not live["on"]:
            self.auto.stop("Live trading is off")  # a paper auto trader carries on
        return self.paper.state() | {"live": live, "exchange_balances": self.exchange_balances, "auto": self.auto.state(),
                                     "resting": self.rester.state(),
                                     "halted": dict(self.halted),  # platforms down now: why
                                     "options": dataclasses.asdict(self.options)
                                     | {"cushion_default": live_orders.default_cushion_cents()}}

    def cancel(self, orders: list[paper_trading.Order]) -> None:
        """Save and show cancelled orders."""
        if orders:
            order_store.save(orders)
            self.publish_paper()

    def instruments(self) -> dict[str, dict[str, str | None]]:
        """Each contract's market on each platform: Kalshi's ticker and Polymarket's token."""
        found = {p.symbol: {"Kalshi": p.kalshi_ticker, "Polymarket": p.polymarket_market,
                            "polymarket_is_yes": p.polymarket_is_yes} for p in self.extras.values()}
        return found | {compare.symbol(m): {"Kalshi": m.kalshi.tickers.get(m.kalshi.away),
                                            "Polymarket": m.polymarket.market,
                                            # whether the shown team is the Polymarket US market's YES
                                            "polymarket_is_yes": m.polymarket.long == m.kalshi.away} for m in self.matchups}

    def market_ids(self) -> tuple[dict[str, str], dict[str, list[tuple[str, bool]]]]:
        """Every market known (the games both ways round, the extra markets listed and streamed) by
        its ids on the platforms: Kalshi ticker -> symbol, and Polymarket US market -> [(symbol,
        whether the symbol's side is the market's YES)] (a game's two "wins" contracts share one)."""
        kalshi_ids: dict[str, str] = {}
        polymarket_ids: dict[str, list[tuple[str, bool]]] = collections.defaultdict(list)
        pairs = [*self.known_pairs.values(), *self.extras.values(), *(self.flipped(m) for m in self.matchups)]
        rows = [(p.symbol, p.kalshi_ticker, p.polymarket_market, p.polymarket_is_yes) for p in pairs]
        rows += [(symbol, i["Kalshi"], i["Polymarket"], i["polymarket_is_yes"]) for symbol, i in self.instruments().items()]
        for symbol, ticker, market, is_yes in rows:
            if ticker:
                kalshi_ids.setdefault(ticker, symbol)
            if market and (symbol, is_yes) not in polymarket_ids[market]:
                polymarket_ids[market].append((symbol, is_yes))
        return kalshi_ids, polymarket_ids

    async def exchange_positions(self) -> dict:
        """The real accounts' positions on both platforms (read from them now), by symbol, as YES
        contracts of the symbol's side (NO below zero); those in markets not known here apart."""
        result: dict = {"positions": {}, "unmatched": {"Kalshi": {}, "Polymarket": {}}, "errors": {},
                        "at": datetime.now(timezone.utc).isoformat()}
        held: dict[str, dict[str, float]] = {}
        key, signer = kalshi_key(), polymarket_us.key()
        reads = {"Kalshi": (lambda client: live_orders.kalshi_positions(client, key)) if key else None,
                 "Polymarket": (lambda client: live_orders.polymarket_positions(client, signer)) if signer else None}
        for platform, read in reads.items():
            if read is None:
                result["errors"][platform] = "No API key set up"
                continue
            try:
                held[platform] = await order_sender.SENDER.run(read)
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't read %s's positions (%s)", platform, describe(error))
                result["errors"][platform] = f"Couldn't read them ({describe(error)})"
        kalshi_ids, polymarket_ids = self.market_ids()
        positions = result["positions"]
        for ticker, count in held.get("Kalshi", {}).items():
            symbol = kalshi_ids.get(ticker)
            if symbol:
                positions.setdefault(symbol, {})["Kalshi"] = count
            else:
                result["unmatched"]["Kalshi"][ticker] = count
        for market, count in held.get("Polymarket", {}).items():
            sides = polymarket_ids.get(market)
            if not sides:
                result["unmatched"]["Polymarket"][market] = count
            for symbol, is_yes in sides or ():
                positions.setdefault(symbol, {})["Polymarket"] = count if is_yes else -count
        return result

    async def exchange_orders(self) -> dict:
        """The real accounts' open orders on both platforms (read from them now), wherever they were
        placed (here or on the platforms' own sites), with the symbol each is for where it's known,
        its price and side in the symbol's terms, and whether it's one of the auto trader's resting
        orders."""
        result: dict = {"orders": [], "errors": {}, "at": datetime.now(timezone.utc).isoformat()}
        key, signer = kalshi_key(), polymarket_us.key()
        reads = {"Kalshi": (lambda client: live_orders.kalshi_open_orders(client, key)) if key else None,
                 "Polymarket": (lambda client: live_orders.polymarket_open_orders(client, signer)) if signer else None}
        kalshi_ids, polymarket_ids = self.market_ids()
        for platform, read in reads.items():
            if read is None:
                result["errors"][platform] = "No API key set up"
                continue
            try:
                orders = await order_sender.SENDER.run(read)
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't read %s's open orders (%s)", platform, describe(error))
                result["errors"][platform] = f"Couldn't read them ({describe(error)})"
                continue
            for order in orders:
                symbol, is_yes = None, True
                if platform == "Kalshi":
                    symbol = kalshi_ids.get(order["market"])
                elif polymarket_ids.get(order["market"]):
                    symbol, is_yes = polymarket_ids[order["market"]][0]
                if not is_yes:  # as the symbol's contracts: the other side of the market's YES
                    order["action"] = "sell" if order["action"] == "buy" else "buy"
                    order["price"] = None if order["price"] is None else round(1 - order["price"], 4)
                quote = self.rester.by_order.get(order["order_id"]) if platform == "Polymarket" else None
                result["orders"].append(order | {"symbol": symbol, "resting": quote is not None})
        return result

    async def exchange_fills(self, days: float) -> dict:
        """The real accounts' fills on both platforms over the last few days (read from them now),
        wherever the orders were placed, with the symbol each is for where it's known (its price
        and side then in the symbol's terms)."""
        now = datetime.now(timezone.utc)
        since = now - timedelta(days=days)
        result: dict = {"fills": [], "errors": {}, "at": now.isoformat(), "since": since.isoformat()}
        key, signer = kalshi_key(), polymarket_us.key()
        reads = {"Kalshi": (lambda client: live_orders.kalshi_account_fills(client, key, since.timestamp())) if key else None,
                 "Polymarket": (lambda client: live_orders.polymarket_account_fills(
                     client, signer, since.isoformat().replace("+00:00", "Z"))) if signer else None}
        kalshi_ids, polymarket_ids = self.market_ids()
        for platform, read in reads.items():
            if read is None:
                result["errors"][platform] = "No API key set up"
                continue
            try:
                fills = await order_sender.SENDER.run(read)
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't read %s's fills (%s)", platform, describe(error))
                result["errors"][platform] = f"Couldn't read them ({describe(error)})"
                continue
            for fill in fills:
                symbol, is_yes = None, True
                if platform == "Kalshi":
                    symbol = kalshi_ids.get(fill["market"])
                elif polymarket_ids.get(fill["market"]):
                    symbol, is_yes = polymarket_ids[fill["market"]][0]
                if not is_yes:
                    if fill["action"]:
                        fill["action"] = "sell" if fill["action"] == "buy" else "buy"
                    fill["price"] = None if fill["price"] is None else round(1 - fill["price"], 4)
                result["fills"].append(fill | {"symbol": symbol})
        return result

    async def cancel_exchange_order(self, platform: str, order_id: str, market: str | None) -> dict:
        """Cancel one open order on its platform (one placed here or on the platform's own site)."""
        quote = self.rester.by_order.get(order_id) if platform == "Polymarket" else None
        if platform == "Kalshi":
            key = kalshi_key()
            if key is None:
                return {"status": "unknown", "message": "No Kalshi key set up"}
            result = await order_sender.SENDER.run(lambda client: live_orders.cancel_kalshi_order(client, key, order_id, market))
        else:
            signer = polymarket_us.key()
            if signer is None:
                return {"status": "unknown", "message": "No Polymarket US key set up"}
            result = await order_sender.SENDER.run(lambda client: live_orders.cancel_resting(client, signer, order_id, market or ""))
        log.warning("Cancelled %s order %s from the Orders tab: %s", platform, order_id, result.get("status"))
        if quote is not None and quote.state != "done" and result.get("status") in ("cancelled", "gone"):
            quote.why = "cancelled from the Orders tab"
            self.rester.cancelled(quote, result)
            self.publish_paper_soon()
        return result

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

    def watch(self, pair: extras.Pair) -> None:
        """Stream an extra market (picked on the trading screen), dropping the oldest picked
        beyond MAX_EXTRAS that have no open orders, contracts held or auto trader rule on."""
        if pair.symbol in self.extras:
            return
        self.extras[pair.symbol] = pair
        auto = set(self.auto.selected)
        for symbol in list(self.extras):
            if len(self.extras) <= MAX_EXTRAS:
                break
            if symbol != pair.symbol and not self.paper.needs_prices(symbol) and symbol not in auto:
                self.unwatch(symbol)
        self.extras_changed.set()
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

    def depth(self, symbol: str, count: int) -> dict[str, dict[str, list]]:
        """Each platform's best `count` bids and asks for a contract: from its live order book, or
        just the best prices when there isn't one (Kalshi without an API key)."""
        snapshot = self.latest.get(symbol)
        if not snapshot:
            return {}
        depth = paper_trading.top_depth(snapshot)
        for platform, book in self.books.get(symbol, {}).items():
            if platform in depth:
                depth[platform] = book.depth(count)
        return depth

    def matchup(self, symbol: str) -> compare.Matchup | None:
        return next((m for m in self.matchups if compare.symbol(m) == symbol), None)

    def fee_rates(self, symbol: str) -> dict[str, float | None]:
        """Each platform's taker fee rate for a contract on show (empty if it isn't)."""
        pair = self.extras.get(symbol)
        if pair:
            return {"Kalshi": pair.kalshi_rate, "Polymarket": pair.polymarket_rate}
        return next((g["fees"] for g in self.games() if g["symbol"] == symbol), {})

    def publish_paper(self) -> None:
        self._broadcast(sse(self.paper_state(), event="paper"))

    def publish_paper_soon(self) -> None:
        """Publish the trading state within PUBLISH_SOON_SECONDS, once however many changes ask for it
        meanwhile: resting orders change many times a second across markets, and each publish sends
        every fill (hundreds of kB), which hung the page at 10+ a second."""
        if self._publish_soon is not None:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            self.publish_paper()
            return
        self._publish_soon = loop.call_later(PUBLISH_SOON_SECONDS, self._publish_now)

    def _publish_now(self) -> None:
        self._publish_soon = None
        self.publish_paper()

    def record_history(self, snapshot: dict) -> None:
        """Only with both platforms' prices: without one (e.g. it's reconnecting), the best bid
        and ask would jump."""
        if len(snapshot["exchanges"]) == len(PLATFORMS):
            super().record_history(snapshot)

    def games(self) -> list[dict]:
        """The games on show, each with its Kalshi volume (contracts traded) for the trading
        screen's market list, which is ordered and coloured by it."""
        return [compare.game_info(m, self.kalshi_rates) | {"volume": m.kalshi.volume} for m in self.matchups]

    def finish_games(self, status: dict[str, dict[str, dict]]) -> bool:
        """Drop the games Kalshi has stopped trading (status: its prices()). True if any were."""
        over = [m for m in self.matchups if kalshi.game_over(status.get(m.kalshi.event_ticker, {}))]
        for m in over:
            log.info("%s is over; looking for the next game", m.kalshi.title)
            self.expired.insert(0, (time.time(), m, self.scores.latest.get(compare.symbol(m))))
            self.finished.add(m.kalshi.event_ticker)
            self.matchups.remove(m)
            self.remove(compare.symbol(m), m.kalshi.tickers.get(m.kalshi.away))
        if over:
            self.publish_expired()
        return bool(over)

    @staticmethod
    def expired_symbol(matchup: compare.Matchup) -> str:
        """A finished game's contract, dated so it can't be taken for the team's next game."""
        day = matchup.kalshi.day
        return f"{compare.symbol(matchup)} · {day:%b} {day.day}"

    def expired_games(self) -> list[dict]:
        """The games that finished in the last day, for the trading screen's Expired events."""
        cutoff = time.time() - EXPIRED_SECONDS
        self.expired = [e for e in self.expired if e[0] >= cutoff]
        return [compare.game_info(m, self.kalshi_rates) | {
            "symbol": self.expired_symbol(m), "volume": m.kalshi.volume, "expired": True, "score": score,
            "expired_at": datetime.fromtimestamp(at, timezone.utc).isoformat()} for at, m, score in self.expired]

    def expired_matchup(self, symbol_or_group: str) -> compare.Matchup | None:
        """A finished game by its dated symbol or its Kalshi event ticker."""
        return next((m for _, m, _ in self.expired
                     if symbol_or_group in (self.expired_symbol(m), m.kalshi.event_ticker)), None)

    def publish_expired(self) -> None:
        if paper_trading.enabled():
            self._broadcast(sse(self.expired_games(), event="expired"))

    async def find_games(self, client: httpx.AsyncClient) -> bool:
        """Fill the empty places with the most traded games. True if any were found."""
        skip = frozenset(self.finished | {m.kalshi.event_ticker for m in self.matchups})
        taken = frozenset(compare.symbol(m) for m in self.matchups)
        try:
            found = await compare.find_matchups(client, GAMES - len(self.matchups), skip=skip, taken=taken, lookups=LOOKUPS,
                                                wanted=self.wanted_games())
        except httpx.HTTPError:
            log.exception("Couldn't look for games; trying again in %ds", SEARCH_RETRY_SECONDS)
            return False
        self.matchups += found
        return bool(found)

    def wanted_games(self) -> frozenset[str]:
        """The games that orders are working on or contracts are held of, so they're always looked
        up (even all but decided): by their code in a Kalshi market ("26DEC07DALSEA"), or for a
        held market whose order is gone, its name's game ("DAL@SEA")."""
        if not paper_trading.enabled():
            return frozenset()
        wanted = set()
        for symbol, ticker in self.paper.priced_markets():
            if ticker and "-" in ticker:
                wanted.add(ticker.split("-")[1])
            elif "@" in symbol.split(" ")[0]:
                wanted.add(symbol.split(" ")[0])
        return frozenset(wanted)

    def publish_games(self) -> None:
        self._broadcast(sse(self.games(), event="games"))

    def platform_down(self, platform: str, message: str) -> None:
        """A platform's prices stopped (its websocket or API failed). If they aren't back within
        DOWN_SECONDS, every working order (paper and live) is cancelled and the screens are alerted:
        one leg of a fill could otherwise go to a platform that isn't answering, at stale prices."""
        if not paper_trading.enabled() or platform in self._down:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._down[platform] = loop.create_task(self._cancel_if_still_down(platform, message))

    def platform_up(self, platform: str) -> None:
        task = self._down.pop(platform, None)
        if task:
            task.cancel()

    async def _cancel_if_still_down(self, platform: str, message: str) -> None:
        await asyncio.sleep(DOWN_SECONDS)
        self._down.pop(platform, None)
        self.halt(platform, f"its prices stopped: {message}")

    def halt(self, platform: str, message: str) -> None:
        """Take a platform as down: cancel every working order (paper and live), stop the auto
        trader, and alert the screens. New orders are refused until its books change again."""
        if not paper_trading.enabled() or platform in self.halted:
            return
        self.halted[platform] = message
        cancelled = self.paper.cancel_all("platform down")
        log.warning("%s is down (%s); cancelled %d working orders", platform, message, len(cancelled))
        self.cancel(cancelled)
        auto_was_on = self.auto.on
        self.auto.stop(f"{platform} is down ({message})")
        self.alert = {"platform": platform, "message": message, "cancelled": len(cancelled), "auto_stopped": auto_was_on,
                      "at": datetime.now(timezone.utc).isoformat()}
        self._broadcast(sse(self.alert, event="alert"))
        self.publish_paper()

    def book_seen(self, platform: str) -> None:
        """A platform's book changed on the exchange: it isn't frozen (see check_frozen), and if it
        was taken as down it's back (not on any message alone: a halted exchange may resend books)."""
        if self.halted.pop(platform, None) is not None:
            log.warning("%s is back: orders can be placed again (the auto trader stays off until switched on)", platform)
            self.publish_paper()
        self._book_seen[platform] = time.monotonic()
        self._others_since[platform] = 0
        for other in self._others_since:
            if other != platform:
                self._others_since[other] += 1

    def check_frozen(self, now: float | None = None) -> None:
        """Halt a platform whose books stopped changing while the other's kept moving: connected,
        but not trading (an exchange-wide halt that leaves the websocket open)."""
        now = time.monotonic() if now is None else now
        for platform, seen in list(self._book_seen.items()):
            quiet = now - seen
            if quiet >= FROZEN_SECONDS and self._others_since[platform] >= FROZEN_OTHER_UPDATES:
                self.halt(platform, f"none of its books changed for {quiet / 60:.0f} min while "
                                    f"the other platform's changed {self._others_since[platform]} times")

    async def watch_frozen(self) -> None:
        while True:
            await asyncio.sleep(FROZEN_CHECK_SECONDS)
            self.check_frozen()

    def initial_messages(self) -> list[str]:
        paper = [sse(self.paper_state(), event="paper"), sse(self.scores.latest, event="scores"),
                 sse(self.extra_infos(), event="extras")] if paper_trading.enabled() else []
        if paper:
            paper.append(sse(self.expired_games(), event="expired"))
        if paper and self.alert:
            paper.append(sse(self.alert, event="alert"))
        return [sse(self.games(), event="games"), *paper] + super().initial_messages()

    def score_games(self) -> list[dict]:
        """The games on show, for their live scores (see app/game_scores.py)."""
        return [{"symbol": compare.symbol(m), "event_ticker": m.kalshi.event_ticker, "away": m.kalshi.away,
                 "home": m.kalshi.home, "start": m.polymarket.start} for m in self.matchups]

    async def keep_scores(self, client: httpx.AsyncClient) -> None:
        """Read the games' live scores and send them to the screens: often while a game is on,
        rarely otherwise. Until cancelled."""
        while True:
            games = self.score_games()
            try:
                await self.scores.read(client, games)
                self._broadcast(sse(self.scores.latest, event="scores"))
            except (httpx.HTTPError, ValueError, KeyError) as error:
                log.warning("Couldn't read the live scores (%s)", describe(error))
            # soon again while a game is on, or games are still being found or looked up
            soon = self.scores.any_on(games) or not games or any(g["event_ticker"] not in self.scores.milestones for g in games)
            await asyncio.sleep(game_scores.LIVE_SECONDS if soon else game_scores.IDLE_SECONDS)

    def remove(self, symbol: str, ticker: str | None = None) -> None:
        """Forget a symbol (its game, Kalshi market `ticker`, is over), so new viewers aren't sent
        it and the team's next game starts afresh. Its open orders are cancelled."""
        handle = self._scheduled.pop(symbol, None)
        if handle:
            handle.cancel()
        for prices in (self.latest, self.sent, self._last_sent, self.books):
            prices.pop(symbol, None)
        self.crosses.forget(symbol)
        if self.history:
            self.history.forget(symbol)
        self.cancel(self.paper.cancel_game(symbol, ticker))

    async def restore_orders(self) -> None:
        """Read back the saved orders and fills (a local server with a database), so working orders,
        fills and the accounts carry on from before a restart."""
        try:
            loaded = await asyncio.to_thread(order_store.load)
            settlements = await asyncio.to_thread(order_store.load_settlements)
        except Exception:
            log.exception("Couldn't read back the saved orders; starting without them")
            return
        if loaded:
            self.paper.restore(*loaded, settlements)
            log.info("Read back %d open orders and %d fills", len(self.paper.open_orders()), len(loaded[1]))
            self.publish_paper()
            order_store.warm_order_ids()  # ids ready, so the first order needn't wait on the database

    async def restore_auto(self) -> None:
        """Read back the auto trader's saved settings and its trades' P/L (it stays off until
        switched on)."""
        try:
            settings, tallies = await asyncio.to_thread(auto_trader.load)
        except Exception:
            log.exception("Couldn't read back the auto trader's settings")
            return
        if settings:
            self.auto.settings = settings
        self.auto.tallies = tallies
        try:
            self.set_options(await asyncio.to_thread(auto_trader.load_options))
        except Exception:
            log.exception("Couldn't read back the settings tab's settings")

    def set_options(self, options: auto_trader.Options) -> None:
        if (options.order_type != self.options.order_type or options.rest_edge_cents != self.options.rest_edge_cents
                or options.rest_hold_cents != self.options.rest_hold_cents):
            self.rester.pull_all("the order type or edge changed")
        groups_changed = options.instrument_groups != self.options.instrument_groups
        self.options = options
        if groups_changed:
            self.auto_select()  # its markets: only those in the groups now on
        live_orders.CUSHION_SETTING = options.cushion_cents
        live_orders.MARKET_HEDGE = options.market_hedge
        live_orders.MARKET_HEDGE_CENTS = options.market_hedge_cents

    def tradeable(self) -> list[dict]:
        """The markets the auto trader can trade: those in the trading screen's market picker (the
        games on show, every game's extra markets listed, and Bitcoin's), not finished, with their
        Kalshi volume and when each starts (a game) or settles (Bitcoin's)."""
        games = [{"symbol": g["symbol"], "title": g.get("title", ""), "group": g.get("id"), "kind": "Winner",
                  "fees": g.get("fees") or {}, "volume": g.get("volume") or 0, "start": g.get("start")} for g in self.games()]
        seen = {g["symbol"] for g in games}
        now = datetime.now(timezone.utc).isoformat()
        extras_listed = [{"symbol": p.symbol, "title": p.title, "group": p.group, "kind": p.kind,
                          "fees": {"Kalshi": p.kalshi_rate, "Polymarket": p.polymarket_rate}, "volume": p.volume,
                          "start": p.start}
                         for p in self.known_pairs.values()
                         if not p.expired and p.symbol not in seen
                         # Bitcoin's hourly markets: only those still to settle
                         and not (p.group == extras.BTC_GROUP and (p.start or "") <= now)]
        return games + sorted(extras_listed, key=lambda m: (m["group"] or "", m["kind"] or "", m["symbol"]))

    def auto_select(self, markets: list[dict] | None = None, trade: bool = True) -> None:
        """Pick the auto trader's markets again (from `markets`, else the tradeable ones), stream
        them, and (`trade`) trade any past their threshold."""
        changed = self.pick_auto_markets(self.tradeable() if markets is None else markets)
        for symbol in self.auto.selected:
            pair = self.known_pairs.get(symbol)
            if pair is not None and symbol not in self.extras:
                self.watch(pair)
            latest = self.latest.get(symbol)
            if trade and latest and self.auto.on:
                self.auto_go(symbol, latest)
        if changed:
            self.publish_paper()  # screens show which markets it trades

    def pick_auto_markets(self, markets: list[dict]) -> bool:
        """The one place the auto trader's markets are picked: from `markets`, only those in the
        instrument groups on (the settings tab), then by volume (AutoTrader.select). A market dropped
        has its resting orders pulled (on the event loop: that sends cancels). True if they changed."""
        before = self.auto.selected
        groups = set(self.options.instrument_groups)
        self.auto.select([m for m in markets if auto_trader.instrument_group(m) in groups])
        for symbol in set(before) - set(self.auto.selected):
            self.rester.pull_symbol(symbol, "it isn't one of the auto trader's markets now")
        return self.auto.selected != before

    async def cancel_finished_orders(self, client: httpx.AsyncClient) -> None:
        """Cancel open orders on games that are over but not on show (e.g. ones read back after a
        restart): their Kalshi markets have stopped trading."""
        on_show = {t for m in self.matchups if (t := m.kalshi.tickers.get(m.kalshi.away))}
        tickers = sorted({o.ticker for o in self.paper.open_orders() if o.ticker and o.ticker not in on_show}
                         | {p.kalshi_ticker for p in self.extras.values()})
        if not tickers:
            return
        try:
            response = await client.get(f"{kalshi.API}/markets", params={"tickers": ",".join(tickers), "limit": len(tickers)})
            response.raise_for_status()
            markets = response.json().get("markets", [])
        except (httpx.HTTPError, ValueError) as error:
            log.warning("Couldn't check whether orders' games are over (%s)", describe(error))
            return
        for market in markets:
            if market.get("status") in kalshi.FINISHED:
                self.finished_tickers.add(market.get("ticker"))
                self.cancel(self.paper.cancel_all("game over", ticker=market.get("ticker")))
                for pair in [p for p in self.extras.values() if p.kalshi_ticker == market.get("ticker")]:
                    self.unwatch(pair.symbol)
                    self.publish_extras()

    async def settle_finished(self, client: httpx.AsyncClient) -> None:
        """Pay out the paper accounts' positions in markets that have finished: each held
        contract's Kalshi market (that of its latest fill), once Kalshi has its result, closes at
        it on both platforms (YES pays $1, NO nothing). Live positions the exchanges settle."""
        held = self.paper.held_markets()  # ticker -> symbol
        tickers = sorted(held)
        markets: list[dict] = []
        for start in range(0, len(tickers), 100):
            chunk = tickers[start:start + 100]
            try:
                response = await client.get(f"{kalshi.API}/markets", params={"tickers": ",".join(chunk), "limit": len(chunk)})
                response.raise_for_status()
                markets += response.json().get("markets", [])
            except (httpx.HTTPError, ValueError) as error:
                log.warning("Couldn't check whether held markets have settled (%s)", describe(error))
                return
        settled = []
        for market in markets:
            ticker, result = market.get("ticker"), market.get("result")
            if ticker in held and market.get("status") in kalshi.FINISHED and result in ("yes", "no"):
                settlement = self.paper.settle(held[ticker], ticker, 1.0 if result == "yes" else 0.0)
                if settlement:
                    settled.append(settlement)
        if settled:
            log.info("Settled the paper positions in %d finished markets", len(settled))
            try:
                await asyncio.to_thread(order_store.record_settlements, settled)
            except Exception:
                log.exception("Couldn't save the settlements")
            self.publish_paper()


broadcaster = GameBroadcaster()


class FeedHealth:
    """Each platform's state (live, or reconnecting after an error), sent as `status` on changes."""

    def __init__(self, source: GameBroadcaster) -> None:
        self.source = source
        self.states = {name: self._entry(name, "connecting") for name in PLATFORMS}
        source.publish_status(list(self.states.values()))

    @staticmethod
    def _entry(name: str, state: str, message: str = "") -> dict:
        return {"exchange": name, "state": state, "message": message, "since": datetime.now(timezone.utc).isoformat()}

    def set(self, name: str, state: str, message: str = "") -> None:
        current = self.states[name]
        if state == "reconnecting":
            self.source.platform_down(name, message)
        elif state == "live":
            self.source.platform_up(name)
        if (current["state"], current["message"]) != (state, message):
            self.states[name] = self._entry(name, state, message)
            self.source.publish_status(list(self.states.values()))


class GameFeeds:
    """Both platforms' live quotes for a set of games, published as each book changes."""

    def __init__(self, source: GameBroadcaster, health: FeedHealth, matchups: list[compare.Matchup],
                 client: httpx.AsyncClient, key: kalshi_ws.KalshiKey | None) -> None:
        self.source, self.health, self.client, self.key = source, health, client, key
        self.matchups = matchups
        self.quotes: dict[str, dict[str, dict]] = {name: {} for name in PLATFORMS}  # platform -> game id -> quote
        self.by_market = {m.kalshi.tickers[m.kalshi.away]: m for m in matchups}  # Kalshi ticker -> game
        self.by_slug = {m.polymarket.market: m for m in matchups}  # Polymarket US market slug -> game

    def update(self, platform: str, matchup: compare.Matchup, quote: dict, moved: bool = True) -> None:
        """A platform's new quote for a game: publish the game's comparison. `moved`: whether the
        book changed on the exchange (not the same one sent again)."""
        if matchup not in self.source.matchups:
            return  # it's over; these feeds are about to be replaced
        if moved:
            self.source.book_seen(platform)
        self.health.set(platform, "live")
        self.quotes[platform][matchup.kalshi.event_ticker] = quote
        if "book" in quote:
            self.source.books.setdefault(compare.symbol(matchup), {})[platform] = quote["book"]
        self.publish(matchup)

    def lost(self, platform: str, message: str) -> None:
        """A platform stopped answering: forget its prices, so old ones aren't compared with the
        other's new ones (which could look crossed), until it's back."""
        self.health.set(platform, "reconnecting", message)
        had, self.quotes[platform] = self.quotes[platform], {}
        for books in self.source.books.values():
            books.pop(platform, None)
        for matchup in self.matchups:
            if matchup.kalshi.event_ticker in had and matchup in self.source.matchups:
                self.publish(matchup)

    def publish(self, matchup: compare.Matchup) -> None:
        game_id, away = matchup.kalshi.event_ticker, matchup.kalshi.away
        prices = {name: {away: q[game_id]} for name, q in self.quotes.items() if game_id in q}
        self.source.publish(compare.snapshot(matchup, prices, datetime.now(timezone.utc).isoformat()))

    async def kalshi(self) -> None:
        if self.key is None:  # no API key: poll the REST API instead
            while True:
                try:
                    prices = await kalshi.prices(self.client, [m.kalshi for m in self.matchups])
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    self.lost("Kalshi", f"{error.__class__.__name__}; retrying")
                else:
                    for m in self.matchups:
                        quote = prices.get(m.kalshi.event_ticker, {}).get(m.kalshi.away)
                        if quote:
                            self.update("Kalshi", m, quote)
                await asyncio.sleep(POLL_SECONDS)
        await self.keep_connected("Kalshi", lambda: kalshi_ws.stream(
            self.key, list(self.by_market), lambda ticker, q: self.update("Kalshi", self.by_market[ticker], q)))

    def polymarket_book(self, market: str, book: pm_us.MarketBook) -> None:
        """A Polymarket US market's new book: the shown team's quote (its YES, or the mirror)."""
        matchup = self.by_slug.get(market)
        if matchup:
            view = pm_us.TeamBook(book, matchup.polymarket.long == matchup.kalshi.away)
            self.update("Polymarket", matchup, {**view.quote(), "book": view}, book.moved)

    async def polymarket(self) -> None:
        """Polymarket US's books: streamed with its API key (its market websocket needs one),
        otherwise polled from its public REST book."""
        key = polymarket_us.key()
        if key is not None:
            await self.keep_connected("Polymarket", lambda: pm_us.stream(key, list(self.by_slug), self.polymarket_book))
        while True:
            try:
                for market in self.by_slug:
                    self.polymarket_book(market, await pm_us.book(self.client, market))
            except (httpx.HTTPError, KeyError, ValueError) as error:
                self.lost("Polymarket", f"{error.__class__.__name__}; retrying")
            await asyncio.sleep(POLL_SECONDS)

    async def keep_connected(self, platform: str, connect) -> None:
        """Run a websocket stream, reconnecting with growing waits whenever it drops."""
        wait = RECONNECT_SECONDS[0]
        while True:
            started = time.monotonic()
            try:
                await connect()
                message = "connection closed"
            except Exception as error:  # whatever it was, the way to keep prices coming is to reconnect
                message = f"{error.__class__.__name__}: {error}"[:120]
            log.warning("%s websocket ended (%s); reconnecting in %ds", platform, message, wait)
            self.lost(platform, message)
            if time.monotonic() - started > 60:
                wait = RECONNECT_SECONDS[0]  # it had been running fine: start the waits over
            await asyncio.sleep(wait)
            wait = min(wait * 2, RECONNECT_SECONDS[1])

    async def run(self) -> None:
        await asyncio.gather(self.kalshi(), self.polymarket())


class ExtraFeeds:
    """Both platforms' live quotes for the extra markets being streamed (spreads, totals, props,
    Bitcoin), on their own connections so picking one doesn't restart the games' feeds."""

    def __init__(self, source: GameBroadcaster, pairs: list[extras.Pair], client: httpx.AsyncClient,
                 key: kalshi_ws.KalshiKey | None) -> None:
        self.source, self.client, self.key = source, client, key
        self.pairs = pairs
        self.quotes: dict[str, dict[str, dict]] = {name: {} for name in PLATFORMS}  # platform -> symbol -> quote
        self.by_ticker = {p.kalshi_ticker: p for p in pairs}
        self.by_slug: dict[str, list[extras.Pair]] = {}
        for pair in pairs:
            self.by_slug.setdefault(pair.polymarket_market, []).append(pair)

    def update(self, platform: str, pair: extras.Pair, quote: dict, moved: bool = True) -> None:
        if pair.symbol not in self.source.extras:
            return
        if moved:
            self.source.book_seen(platform)
        self.source.platform_up(platform)
        self.quotes[platform][pair.symbol] = quote
        if "book" in quote:
            self.source.books.setdefault(pair.symbol, {})[platform] = quote["book"]
        self.publish(pair)

    def lost(self, platform: str, message: str) -> None:
        log.warning("%s (extra markets): %s", platform, message)
        self.source.platform_down(platform, message)
        had, self.quotes[platform] = self.quotes[platform], {}
        for pair in self.pairs:
            self.source.books.get(pair.symbol, {}).pop(platform, None)
            if pair.symbol in had and pair.symbol in self.source.extras:
                self.publish(pair)

    def publish(self, pair: extras.Pair) -> None:
        quotes = {name: q[pair.symbol] for name, q in self.quotes.items() if pair.symbol in q}
        self.source.publish(compare.best_quotes(pair.symbol, quotes, datetime.now(timezone.utc).isoformat()))

    async def kalshi(self) -> None:
        if self.key is None:  # no API key: poll the REST API
            while True:
                try:
                    response = await self.client.get(f"{kalshi.API}/markets", params={"tickers": ",".join(self.by_ticker), "limit": len(self.by_ticker)})
                    response.raise_for_status()
                    for market in response.json().get("markets", []):
                        pair = self.by_ticker.get(market.get("ticker"))
                        if pair:
                            self.update("Kalshi", pair, kalshi.quote(market))
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    self.lost("Kalshi", f"{error.__class__.__name__}; retrying")
                await asyncio.sleep(POLL_SECONDS)
        await self.keep_connected("Kalshi", lambda: kalshi_ws.stream(
            self.key, list(self.by_ticker), lambda ticker, q: self.update("Kalshi", self.by_ticker[ticker], q)))

    def polymarket_book(self, market: str, book: pm_us.MarketBook) -> None:
        for pair in self.by_slug.get(market, []):
            view = pm_us.TeamBook(book, pair.polymarket_is_yes)
            self.update("Polymarket", pair, {**view.quote(), "book": view}, book.moved)

    async def polymarket(self) -> None:
        key = polymarket_us.key()
        if key is not None:
            await self.keep_connected("Polymarket", lambda: pm_us.stream(key, list(self.by_slug), self.polymarket_book))
        while True:
            try:
                for market in self.by_slug:
                    self.polymarket_book(market, await pm_us.book(self.client, market))
            except (httpx.HTTPError, KeyError, ValueError) as error:
                self.lost("Polymarket", f"{error.__class__.__name__}; retrying")
            await asyncio.sleep(POLL_SECONDS)

    keep_connected = GameFeeds.keep_connected

    async def run(self) -> None:
        await asyncio.gather(self.kalshi(), self.polymarket())


async def stream_extras(source: GameBroadcaster, client: httpx.AsyncClient) -> None:
    """Stream the extra markets picked on the trading screen, restarting the feeds whenever the set
    changes: once the changes have stopped for EXTRAS_SETTLE_SECONDS, so ticking many markets (a
    whole game, or Bitcoin's strikes) reconnects once, not once a market. Until cancelled."""
    feeds: asyncio.Task | None = None
    try:
        while True:
            await source.extras_changed.wait()
            source.extras_changed.clear()
            while True:  # wait for the ticks to settle
                await asyncio.sleep(EXTRAS_SETTLE_SECONDS)
                if not source.extras_changed.is_set():
                    break
                source.extras_changed.clear()
            if feeds:
                feeds.cancel()
                await asyncio.gather(feeds, return_exceptions=True)
            pairs = list(source.extras.values())
            feeds = asyncio.create_task(ExtraFeeds(source, pairs, client, kalshi_key()).run()) if pairs else None
    finally:
        if feeds:
            feeds.cancel()


def kalshi_key() -> kalshi_ws.KalshiKey | None:
    """The Kalshi API key, or None if there isn't one or it can't be read."""
    try:
        return kalshi_ws.KalshiKey.from_env()
    except ValueError:
        log.exception("Kalshi's private key couldn't be read; polling Kalshi's prices instead")
        return None


async def sample_quiet_games(source: GameBroadcaster, every: float = SAMPLE_SECONDS) -> None:
    """Prices only arrive when they change, so also add the current ones to the charts every
    `every` seconds, or a quiet game's line would break. Only while both platforms are live:
    otherwise they might not be current. Until cancelled."""
    while True:
        await asyncio.sleep(every)
        if source.feeds and all(feed["state"] == "live" for feed in source.feeds):
            for snapshot in source.latest.values():
                source.record_history(snapshot)


async def follow_fees(source: GameBroadcaster, client: httpx.AsyncClient, every: float = FEES_SECONDS,
                      retry: float = FEES_RETRY_SECONDS) -> None:
    """Keep Kalshi's fee rate for each league up to date (Polymarket's come with its games). The
    page uses them to estimate what's left of a crossing after fees. After an error, the rates
    already known are kept. Separate from the prices, so it can't hold them up. Until cancelled."""
    while True:
        before, wait = dict(source.kalshi_rates), every
        for series in compare.LEAGUES:
            try:
                source.kalshi_rates[series] = await kalshi.series_taker_rate(client, series)
            except Exception as error:  # whatever it was, keep trying
                log.warning("Couldn't get Kalshi's %s fees (%s); trying again in %ds", series, describe(error), retry)
                wait = retry
        if source.kalshi_rates != before:
            source.publish_games()
        await asyncio.sleep(wait)


async def run_prices(source: GameBroadcaster = broadcaster, check: float = CHECK_SECONDS,
                     sample: float = SAMPLE_SECONDS) -> None:
    """Stream both platforms' quotes for the games until cancelled. Every `check` seconds, Kalshi
    is asked whether any game is over; its place goes to the next most traded game."""
    health = FeedHealth(source)
    key = kalshi_key()
    sampler = asyncio.create_task(sample_quiet_games(source, sample))
    searched_at = -SEARCH_RETRY_SECONDS
    feeds: asyncio.Task | None = None
    feeds_for: tuple[str, ...] = ()
    async with rate_limits.public_client(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        source.publish_games()  # the games from before (if any), for this viewer
        fees = asyncio.create_task(follow_fees(source, client))
        try:
            while True:
                if len(source.matchups) < GAMES and time.monotonic() - searched_at >= SEARCH_RETRY_SECONDS:
                    searched_at = time.monotonic()
                    if await source.find_games(client):
                        source.publish_games()
                # (Re)start the live feeds when the games change.
                ids = tuple(m.kalshi.event_ticker for m in source.matchups)
                if ids != feeds_for:
                    if feeds:
                        feeds.cancel()
                    feeds = asyncio.create_task(GameFeeds(source, health, list(source.matchups), client, key).run()) if ids else None
                    feeds_for = ids
                await asyncio.sleep(check)
                # Is any game over? (Kalshi stops trading a game's markets once it has a winner.)
                try:
                    status = await kalshi.prices(client, [m.kalshi for m in source.matchups]) if source.matchups else {}
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    log.warning("Couldn't check whether games are over (%s)", describe(error))
                    status = {}
                if source.finish_games(status):
                    source.publish_games()
                    searched_at = -SEARCH_RETRY_SECONDS  # fill the places straight away
        finally:
            running = [task for task in (feeds, sampler, fees) if task]
            for task in running:
                task.cancel()
            await asyncio.gather(*running, return_exceptions=True)


async def keep_orders(source: GameBroadcaster = broadcaster, every: float = CHECK_SECONDS) -> None:
    """The trading screen's orders on a local server: read back the saved ones, then every `every`
    seconds cancel open orders on games that are over but not on show. Until cancelled."""
    if not paper_trading.enabled():
        return
    await source.restore_orders()
    await source.restore_auto()
    await asyncio.to_thread(warm_tls)  # built once off the event loop, not in the middle of it later
    await source.refresh_balances()  # once at the start, so Kalshi's isn't blank until an order is sent
    source.publish_paper()
    # Polymarket US's balance, as it pushes it (only with its API key)
    balance = asyncio.create_task(polymarket_us.follow_balance(source.polymarket_balance, source.polymarket_balance_lost,
                                                               on_order=source.rest_execution,
                                                               on_connected=source.order_stream_connected))
    scores = extra = listings = lag = stalls = suggesting = frozen = None
    try:
        async with rate_limits.public_client(timeout=10, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
            scores = asyncio.create_task(source.keep_scores(client))  # the games' live scores
            extra = asyncio.create_task(stream_extras(source, client))  # the extra markets picked
            listings = asyncio.create_task(source.keep_listings(client))  # every game's extra markets, kept ready
            lag = asyncio.create_task(watch_lag())
            stalls = asyncio.create_task(latency.WATCH.heartbeat())  # what held the loop up (app/latency.py)
            frozen = asyncio.create_task(source.watch_frozen())  # a platform connected but not trading
            suggesting = asyncio.create_task(keep_suggestions())  # the spray table's suggested pool, kept ready
            while True:
                await source.watch_order_extras(client)
                await source.cancel_finished_orders(client)
                await source.settle_finished(client)
                await asyncio.sleep(every)
    finally:
        await source.cancel_resting_on_exit()
        tasks = [t for t in (balance, scores, extra, listings, lag, stalls, suggesting, frozen) if t]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def warm_tls() -> None:
    """Build the shared TLS setups (rate_limits.ssl_context, prediction_markets.tls) now: each takes
    tens to hundreds of ms, which would otherwise hold up the event loop the first time."""
    rate_limits.ssl_context()
    tls.context()


async def watch_lag(every: float = 0.25) -> None:
    """Log whenever the event loop was held up (something slow ran without letting others run):
    the platforms' websockets drop when their keepalive pings go unanswered. Until cancelled."""
    loop = asyncio.get_running_loop()
    while True:
        start = loop.time()
        await asyncio.sleep(every)
        late = loop.time() - start - every
        if late > LAG_WARN_SECONDS:
            log.warning("The event loop was held up %.1fs", late)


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


def background_enabled() -> bool:
    """Whether to stream all the time, not just while someone is watching. On by default only on
    Render (which sets RENDER), so a local server doesn't stream and save prices that nobody is
    looking at. Not for the live site's trading screen alone (TRADING_PAGE=live without
    PREDICTIONS_PAGE=live): it streams only while it's open, and keeps no prices. PREDICTIONS_BACKGROUND=1
    or 0 turns it on or off."""
    public = os.environ.get("PREDICTIONS_PAGE", "").strip().lower() == "live"
    return os.environ.get("PREDICTIONS_BACKGROUND", "1" if os.environ.get("RENDER") and public else "0") != "0"


async def run_predictions(source: GameBroadcaster = broadcaster, restart: float = RESTART_SECONDS) -> None:
    """Stream prices all the time, so the charts are always full, if background_enabled; otherwise
    only while someone is watching (as without a Kalshi key, whose prices are polled every
    couple of seconds instead). Until cancelled."""
    if not background_enabled() or kalshi_key() is None:
        await run_while_watched(source, lambda: run_prices(source), "prediction market prices")
        return
    while True:
        try:
            await run_prices(source)
        except Exception:  # e.g. an unexpected reply: nobody may be there to notice
            log.exception("Prediction market prices failed; starting again in %ds", restart)
            source.reset()  # the prices are getting old
        await asyncio.sleep(restart)


router = APIRouter(prefix="/api/predictions", tags=["predictions"])


@router.get("")
def latest() -> dict:
    """The games on show and each one's latest snapshot (none while prices aren't streaming)."""
    return {"games": broadcaster.games(), "snapshots": list(broadcaster.latest.values()), "status": broadcaster.feeds}


@router.get("/stream")
async def stream() -> StreamingResponse:
    """Server-Sent Events, like /api/quotes/stream: a `games` event listing the games (with each
    platform's fee rate), a full
    snapshot of each game's contract, then `update` events with what changed, and `status`
    events with each platform's health."""
    return StreamingResponse(
        event_stream(broadcaster),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


class PaperOrderRequest(BaseModel):
    symbol: str
    book: str  # "Kalshi-Polymarket" or "Polymarket-Kalshi"
    side: str  # "buy" or "sell"
    price: float  # dollars; can be below zero
    quantity: float  # the most to trade
    clip: float | None = None  # a reload order: this many working at a time (see paper_trading.Order.clip)


def paper_trader() -> paper_trading.PaperTrader:
    if not paper_trading.enabled():
        raise HTTPException(404, "Paper trading only runs on a local server, or on the live site with TRADING_PAGE=live and signing in set up")
    return broadcaster.paper


MAX_BATCH = 1000  # orders placed in one go (a spray across many markets)


async def place_orders(requests: list[PaperOrderRequest]) -> list[int]:
    """Place paper (or, with live trading on, live) limit orders, each on its own contract, after
    checking all of them: none is placed if any couldn't be. Each fills against the current prices
    at once if they reach it. Returns their ids."""
    trader = paper_trader()
    if broadcaster.halted:
        raise HTTPException(409, down_message())
    instruments = broadcaster.instruments()
    for request in requests:
        known = broadcaster.known_pairs.get(request.symbol)
        if broadcaster.expired_matchup(request.symbol) or (known and known.expired):
            raise HTTPException(409, f"{request.symbol} has finished: it can't be traded")
        try:
            paper_trading.check(request.book, request.side, request.price, request.quantity,
                                None if request.clip is None or request.clip >= request.quantity else request.clip)
        except ValueError as error:
            raise HTTPException(422, str(error)) from error
    for symbol in dict.fromkeys(r.symbol for r in requests):  # stream any extra market sprayed to
        pair = broadcaster.known_pairs.get(symbol)
        if pair and not pair.expired and symbol not in broadcaster.extras:
            broadcaster.watch(pair)
    instruments = broadcaster.instruments()
    live = broadcaster.live_status()["on"]
    if live:  # both legs of every order must fit: each fill costs up to $1 a contract on each platform
        total = sum(min(r.quantity, r.clip or r.quantity) for r in requests)  # a reload order holds one clip
        for platform in PLATFORMS:
            balance = broadcaster.exchange_balances.get(platform) or {}
            if balance.get("available") is None:
                raise HTTPException(409, f"{platform}'s available balance isn't known yet, so a live order can't be checked against it")
            if balance["available"] < total:
                raise HTTPException(409, f"{platform} has ${balance['available']:.2f} available: not enough for "
                                         f"{total:g} contracts ($1 each), so one leg could fill alone")
    try:
        ids = await asyncio.to_thread(order_store.order_ids, len(requests))
    except Exception as error:  # the database is there but didn't answer: don't reuse an id
        log.exception("Couldn't get a client order id")
        raise HTTPException(503, "Couldn't get an order id from the database; try again") from error
    # The price each order was sent at (what slippage is measured from), before any simulated latency
    arrivals = [paper_trading.touch(broadcaster.latest.get(r.symbol), r.book, r.side) for r in requests]
    delay = broadcaster.options.delay(live)
    if delay:  # paper latency: the order reaches the book this much later, and fills against the prices then
        await asyncio.sleep(delay / 1000)
    orders = [trader.place(r.symbol, r.book, r.side, r.price, r.quantity, order_id, live=live,
                           ticker=instruments.get(r.symbol, {}).get("Kalshi"), arrival=arrival, clip=r.clip,
                           delay_ms=delay or None)
              for r, order_id, arrival in zip(requests, ids, arrivals)]
    order_store.save(orders)
    for symbol in dict.fromkeys(r.symbol for r in requests):
        latest = broadcaster.latest.get(symbol)
        if latest:
            broadcaster.match(symbol, latest)
    broadcaster.publish_paper()
    return [o.id for o in orders]


@router.post("/paper/orders")
async def place_paper_order(request: PaperOrderRequest) -> dict:
    """Place a paper limit order on a spread book (see app/paper_trading.py). It fills against the
    current prices at once if they reach it; nothing is sent to either platform."""
    ids = await place_orders([request])
    return broadcaster.paper_state() | {"placed": ids[0]}


class BatchOrderRequest(BaseModel):
    orders: list[PaperOrderRequest]  # each on its own contract (symbol), so one batch can span markets


@router.post("/paper/orders/batch")
async def place_paper_orders(request: BatchOrderRequest) -> dict:
    """Place several orders at once (the trading screen's range orders), all or none."""
    if not request.orders:
        raise HTTPException(422, "No orders")
    if len(request.orders) > MAX_BATCH:
        raise HTTPException(422, f"At most {MAX_BATCH} orders at once")
    ids = await place_orders(request.orders)
    return broadcaster.paper_state() | {"placed": ids}


@router.delete("/paper/orders")
async def cancel_all_paper_orders(symbol: str | None = None) -> dict:
    """Cancel every open order (or just a contract's)."""
    trader = paper_trader()
    cancelled = trader.cancel_all("user", symbol)
    broadcaster.cancel(cancelled)
    return broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class CancelRequest(BaseModel):
    ids: list[int]  # the orders to cancel; any no longer open are skipped


@router.post("/paper/orders/cancel")
async def cancel_paper_orders(request: CancelRequest) -> dict:
    """Cancel several orders at once (the page's "Cancel all", or a contract's): one database
    write and one update to the page, rather than one of each per order."""
    trader = paper_trader()
    cancelled = trader.cancel_many(request.ids)
    broadcaster.cancel(cancelled)
    return broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class AmendRequest(BaseModel):
    price: float  # the new limit, dollars


@router.patch("/paper/orders/{order_id}")
async def amend_paper_order(order_id: int, request: AmendRequest) -> dict:
    """Move an open order to a new limit (dragged on the spread chart). It fills at once if the
    book already reaches the new limit."""
    trader = paper_trader()
    try:
        order = trader.amend(order_id, request.price)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    if order is None:
        raise HTTPException(404, "No open order with that id")
    order_store.save([order])
    latest = broadcaster.latest.get(order.symbol)
    if latest:
        broadcaster.match(order.symbol, latest)
    broadcaster.publish_paper()
    return broadcaster.paper_state()


@router.post("/paper/reset")
async def reset_paper() -> dict:
    """Reset the paper accounts: cancel the open paper orders and start the balances and P/L
    afresh. Live orders, fills and the real accounts aren't touched. Old paper fills stay in the
    database but aren't read back after this (see order_store.load)."""
    trader = paper_trader()
    cancelled = trader.reset()
    await asyncio.to_thread(order_store.record_reset)
    broadcaster.auto.tallies["paper"].clear()  # its paper P/L starts afresh too
    broadcaster.cancel(cancelled)
    broadcaster.publish_paper()
    return broadcaster.paper_state() | {"cancelled": [o.id for o in cancelled]}


class AdjustRequest(BaseModel):
    platform: str  # Kalshi or Polymarket
    amount: float  # dollars to add (below zero: to take out)


@router.post("/paper/adjust")
async def adjust_paper(request: AdjustRequest) -> dict:
    """Add money to a paper account, or take it out. Paper only: the real accounts aren't touched."""
    trader = paper_trader()
    try:
        adjustment = trader.adjust(request.platform, request.amount)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    await asyncio.to_thread(order_store.record_adjustment, adjustment["platform"], adjustment["amount"])
    broadcaster.publish_paper()
    return broadcaster.paper_state()


@router.delete("/paper/orders/{order_id}")
async def cancel_paper_order(order_id: int) -> dict:
    trader = paper_trader()
    order = trader.cancel(order_id)
    if order is None:
        raise HTTPException(404, "No open order with that id")
    broadcaster.cancel([order])
    return broadcaster.paper_state()


class OptionsRequest(BaseModel):
    paper_delay_on: bool
    paper_delay_ms: int  # milliseconds
    cushion_cents: float | None = None  # None: LIVE_CUSHION_CENTS, or 2
    # skip risky prices (auto_trader.too_risky); None: off
    fast_move_cents: float | None = None
    fast_seconds: float = 2.0
    max_past_cents: float | None = None
    # the auto trader's order type, and resting orders' settings (app/resting.py)
    order_type: str = "ioc"
    rest_edge_cents: float = 3.0
    worst_hedge_cents: float = 2.0
    unhedged_cap: int = 0
    rest_markets: int = 3
    min_rest_ms: int = 2000
    settle_stop_seconds: int = 60
    market_hedge: bool = False  # live: a leg that doesn't fill is sent again at market (live_orders.hedge_at_market)
    market_hedge_cents: float | None = None  # its worst price, cents past the price seen; None: no cap
    rest_hold_cents: float | None = None  # resting: leave an order be until Kalshi moves more than this; None: off
    instrument_groups: list[str] | None = None  # the groups the auto trader is active in (auto_trader.INSTRUMENT_GROUPS); None: all


@router.put("/trading/options")
async def set_trading_options(request: OptionsRequest) -> dict:
    """The settings tab: paper latency (new paper orders, the page's and the auto trader's, reach
    the paper book this much later, and fill against the prices then) and the live cushion (how much
    worse than the price seen each live leg may fill)."""
    paper_trader()
    try:
        options = auto_trader.check_options(request.paper_delay_on, request.paper_delay_ms, request.cushion_cents,
                                            request.fast_move_cents, request.fast_seconds, request.max_past_cents,
                                            request.order_type, request.rest_edge_cents, request.worst_hedge_cents,
                                            request.unhedged_cap, request.rest_markets, request.min_rest_ms,
                                            request.settle_stop_seconds, request.market_hedge,
                                            request.market_hedge_cents, request.instrument_groups,
                                            request.rest_hold_cents)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        await asyncio.to_thread(auto_trader.save_options, options)
    except Exception as error:
        log.exception("Couldn't save the settings tab's settings")
        raise HTTPException(503, "Couldn't save the settings to the database") from error
    broadcaster.set_options(options)
    broadcaster.publish_paper()
    return broadcaster.paper_state()


@router.get("/trading/latency")
def trading_latency(mode: str | None = None) -> dict:
    """The latency tab: where an order's time goes (app/latency.py), since the server started. mode
    ("paper" or "live", by default the mode the screen is in): that mode's orders' steps, with the
    whole server's (handling prices, stalls)."""
    paper_trader()
    return latency.snapshot(latency_mode(mode)) | {"live_limit": auto_trader.MAX_LIVE_PER_MINUTE}


def latency_mode(mode: str | None) -> str:
    if mode is None:
        return "live" if broadcaster.live_on else "paper"
    if mode not in latency.MODES:
        raise HTTPException(422, "mode must be paper or live")
    return mode


@router.post("/trading/latency/reset")
def reset_trading_latency(mode: str | None = None) -> dict:
    """Start the latency tab's measurements again, paper's and live's (nothing else changes)."""
    paper_trader()
    latency.reset()
    return latency.snapshot(latency_mode(mode)) | {"live_limit": auto_trader.MAX_LIVE_PER_MINUTE}


class LiveRequest(BaseModel):
    on: bool


@router.get("/live")
def live_trading() -> dict:
    """Whether live trading is on, whether it can be, and if not why (see app/live_orders.py)."""
    paper_trader()
    return broadcaster.live_status()


@router.post("/live")
async def set_live_trading(request: LiveRequest) -> dict:
    """Turn live trading on or off for new orders, re-reading both real account balances when it
    goes on. Refused (409) while it isn't allowed."""
    paper_trader()
    if request.on:
        reasons = live_orders.blockers(kalshi_key())
        if reasons:
            raise HTTPException(409, " ".join(reasons))
        await broadcaster.refresh_balances(polymarket=True)
        if broadcaster.options.paper_delay_on:
            # live orders have real latency: switch the simulated one off with it
            options = dataclasses.replace(broadcaster.options, paper_delay_on=False)
            try:
                await asyncio.to_thread(auto_trader.save_options, options)
            except Exception:
                log.exception("Couldn't save the paper latency switched off")
            broadcaster.set_options(options)
    broadcaster.live_on = request.on
    broadcaster.publish_paper()
    return broadcaster.live_status()



@router.get("/trading/positions/exchanges")
async def exchange_positions() -> dict:
    """The real accounts' positions, read from Kalshi and Polymarket US now (local server only):
    {"positions": {symbol: {"Kalshi": YES contracts, "Polymarket": ...}}, "unmatched": positions in
    markets not known here, by platform and id, "errors": platform -> why it couldn't be read}."""
    paper_trader()
    return await broadcaster.exchange_positions()


@router.get("/trading/orders/exchanges")
async def exchange_orders() -> dict:
    """The real accounts' open orders, read from Kalshi and Polymarket US now (local server only),
    wherever they were placed: {"orders": [...], "errors": platform -> why they couldn't be read}."""
    paper_trader()
    return await broadcaster.exchange_orders()


@router.get("/trading/fills/exchanges")
async def exchange_fills(days: float = 7) -> dict:
    """The real accounts' fills over the last few days, read from Kalshi and Polymarket US now
    (local server only), wherever the orders were placed."""
    paper_trader()
    return await broadcaster.exchange_fills(max(0.01, min(days, 90)))


class ExchangeCancelRequest(BaseModel):
    platform: str  # Kalshi or Polymarket
    order_id: str
    market: str | None = None  # its Kalshi ticker (routes the cancel to its shard) or Polymarket US market


@router.post("/trading/orders/exchanges/cancel")
async def cancel_exchange_order(request: ExchangeCancelRequest) -> dict:
    """Cancel one of the real accounts' open orders on its platform."""
    paper_trader()
    if request.platform not in PLATFORMS:
        raise HTTPException(422, f"platform must be one of {', '.join(PLATFORMS)}")
    return await broadcaster.cancel_exchange_order(request.platform, request.order_id, request.market)


@router.get("/trading/auto")
async def auto_trading() -> dict:
    """The auto trader (app/auto_trader.py): on or off (paper or live, and why it stopped), its
    settings, the markets it trades and its P/L by market, and every market it could trade in the
    instrument groups on (the settings tab). On the
    event loop (async), as picking its markets again can pull resting orders, which sends cancels."""
    paper_trader()
    markets = broadcaster.tradeable()
    broadcaster.auto_select(markets, trade=False)  # with the markets listed now
    groups = set(broadcaster.options.instrument_groups)
    return broadcaster.auto.state() | {"markets": [m for m in markets if auto_trader.instrument_group(m) in groups]}


def down_message() -> str:
    return "; ".join(f"{platform} is down ({why})" for platform, why in broadcaster.halted.items()) + \
        ": no new orders until its prices move again"


@router.post("/trading/auto")
async def set_auto_trading(request: LiveRequest) -> dict:  # on the event loop: pulling resting orders starts tasks there
    """Turn the auto trader on or off. It trades live if live trading is on now, else paper, and
    stays that way until switched off."""
    paper_trader()
    auto = broadcaster.auto
    if request.on and broadcaster.halted:
        raise HTTPException(409, down_message())
    if request.on and not auto.on:
        auto.mode = "live" if broadcaster.live_status()["on"] else "paper"
    if not request.on:
        broadcaster.rester.pull_all("the auto trader was switched off")
    auto.on, auto.reason = request.on, None
    if request.on:
        broadcaster.auto_select()
    broadcaster.publish_paper()
    return auto.state()


class AutoSettingsRequest(BaseModel):
    quantity: float  # contracts a trade (whole)
    edge: float  # dollars wanted beyond breakeven
    min_volume: float = 0  # a market's Kalshi volume, at least
    top: int = 25  # the most traded markets, at most


@router.put("/trading/auto/settings")
async def set_auto_settings(request: AutoSettingsRequest) -> dict:
    """Set the auto trader's settings (for every market it trades), and pick its markets again."""
    paper_trader()
    try:
        settings = auto_trader.check_settings(request.quantity, request.edge, request.min_volume, request.top)
    except ValueError as error:
        raise HTTPException(422, str(error)) from error
    try:
        await asyncio.to_thread(auto_trader.save, settings)
    except Exception as error:
        log.exception("Couldn't save the auto trader's settings")
        raise HTTPException(503, "Couldn't save the settings to the database") from error
    if settings.quantity != broadcaster.auto.settings.quantity:
        broadcaster.rester.pull_all("the quantity changed")
    broadcaster.auto.settings = settings
    broadcaster.auto_select()
    broadcaster.publish_paper()
    return broadcaster.auto.state()

history_cache = spread_history.HistoryCache()
LAST_SECONDS = 1  # each market's last trade is looked up at most this often (a local page: no need to save requests)
_last_trades: dict[str, tuple[float, dict | None]] = {}  # market -> (when looked up, its last trade)
_last_client: httpx.AsyncClient | None = None


async def last_trade(platform: str, market: str) -> dict | None:
    """A market's last trade, {price (its YES, dollars), quantity, at}, or None if it has none or
    it can't be read. Kalshi's from its public trades, Polymarket US's from its public book's stats."""
    global _last_client
    known = _last_trades.get(market)
    if known and time.monotonic() - known[0] < LAST_SECONDS:
        return known[1]
    if _last_client is None:
        _last_client = rate_limits.public_client(timeout=5, headers={"User-Agent": "davidcornes.com prediction markets"})
    found = None
    try:
        if platform == "Kalshi":
            response = await _last_client.get(f"{kalshi.API}/markets/trades", params={"ticker": market, "limit": 1})
            response.raise_for_status()
            trade = next(iter(response.json().get("trades") or []), None)
            if trade:
                found = {"price": float(trade["yes_price_dollars"]), "quantity": float(trade.get("count_fp") or 0),
                         "at": trade.get("created_time")}
        else:
            response = await _last_client.get(f"{pm_us.GATEWAY}/v1/markets/{market}/book")
            response.raise_for_status()
            stats = (response.json().get("marketData") or {}).get("stats") or {}
            if stats.get("lastTradePx"):
                found = {"price": pm_us.amount(stats["lastTradePx"]), "quantity": float(stats.get("lastTradeQty") or 0),
                         "at": stats.get("lastTradeSetTime")}
    except (httpx.HTTPError, KeyError, ValueError, TypeError) as error:
        log.warning("Couldn't read %s's last trade on %s (%s)", market, platform, describe(error))
        return known[1] if known else None
    _last_trades[market] = (time.monotonic(), found)
    return found


def last_spread(kalshi_last: dict | None, polymarket_last: dict | None, polymarket_is_yes: bool) -> dict:
    """Each platform's last trade of the contract on show (Polymarket's turned around when its
    market is the other side), and the Kalshi − Polymarket spread between them (None without both)."""
    poly = polymarket_last and (polymarket_last if polymarket_is_yes
                                else {**polymarket_last, "price": round(1 - polymarket_last["price"], 4)})
    spread = round(kalshi_last["price"] - poly["price"], 4) if kalshi_last and poly else None
    return {"Kalshi": kalshi_last, "Polymarket": poly, "spread": spread}


@router.get("/trading/depth")
async def trading_depth(symbol: str, levels: int = 20) -> dict:
    """The trading screen's order books for a contract: each platform's best bids and asks and both
    spread books' (see paper_trading.spread_ladders), `levels` deep, and the last trade on each
    platform with the spread between them (`last`). Local only."""
    paper_trader()
    levels = max(1, min(levels, 50))
    depth = broadcaster.depth(symbol, MATCH_DEPTH)
    if not depth:
        raise HTTPException(404, "No prices for that contract yet")
    platforms = {name: {side: levels_[:levels] for side, levels_ in sides.items()} for name, sides in depth.items()}
    markets = broadcaster.instruments().get(symbol, {})
    kalshi_last, poly_last = await asyncio.gather(
        last_trade("Kalshi", markets["Kalshi"]) if markets.get("Kalshi") else asyncio.sleep(0),
        last_trade("Polymarket", markets["Polymarket"]) if markets.get("Polymarket") else asyncio.sleep(0))
    return {"symbol": symbol, "platforms": platforms, "books": paper_trading.spread_ladders(depth, levels),
            "full_depth": sorted(broadcaster.books.get(symbol, {})),
            "last": last_spread(kalshi_last, poly_last, markets.get("polymarket_is_yes", True))}


def history_source(symbol: str) -> tuple[str, str, str, bool] | None:
    """Where a contract's price history comes from: (Kalshi series, Kalshi ticker, Polymarket US
    market, whether Polymarket's prices are turned around), or None if it isn't known."""
    matchup = broadcaster.matchup(symbol) or broadcaster.expired_matchup(symbol)
    if matchup is not None:
        k, p, team = matchup.kalshi, matchup.polymarket, matchup.kalshi.away
        return k.series, k.tickers[team], p.market, p.long != team
    pair = broadcaster.extras.get(symbol) or broadcaster.known_pairs.get(symbol)
    if pair is not None:
        return pair.kalshi_series, pair.kalshi_ticker, pair.polymarket_market, not pair.polymarket_is_yes
    return None


async def history_points(symbol: str) -> list[list]:
    """A contract's past two days of prices (see app/spread_history.py), cached; raises LookupError
    if it isn't known."""
    source = history_source(symbol)
    if source is None:
        raise LookupError("That contract isn't on show")
    series, ticker, market, flip = source

    async def load() -> list[list]:
        async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
            return await spread_history.fetch(client, series, ticker, market, flip=flip)

    return await history_cache.get(symbol, load)


def deviation(points: list[list]) -> dict | None:
    """How much a contract's Kalshi − Polymarket spread has moved over its price history: the
    number of points, the mean and standard deviation (cents), the range, and the latest spread.
    None without any point that has both prices."""
    spreads = [(p[1] - p[2]) * 100 for p in points if len(p) > 2 and p[1] is not None and p[2] is not None]
    if not spreads:
        return None
    mean = sum(spreads) / len(spreads)
    std = (sum((s - mean) ** 2 for s in spreads) / len(spreads)) ** 0.5
    return {"points": len(spreads), "mean": round(mean, 3), "std": round(std, 3),
            "low": round(min(spreads), 3), "high": round(max(spreads), 3), "last": round(spreads[-1], 3)}


_deviations: dict[str, tuple[float, dict | None]] = {}  # symbol -> (when worked out, its deviation)


async def deviations(symbols: list[str], concurrency: int = 4) -> dict[str, dict | None]:
    """Each contract's spread deviation (see deviation), reused for DEVIATION_SECONDS. A contract
    whose history can't be read gets None."""
    gate = asyncio.Semaphore(concurrency)

    async def one(symbol: str) -> tuple[str, dict | None]:
        known = _deviations.get(symbol)
        if known and time.monotonic() - known[0] < DEVIATION_SECONDS:
            return symbol, known[1]
        async with gate:
            try:
                found = deviation(await history_points(symbol))
            except (LookupError, httpx.HTTPError, KeyError, ValueError, TypeError) as error:
                log.warning("Couldn't work out %s's spread deviation (%s)", symbol, describe(error))
                return symbol, None
        _deviations[symbol] = (time.monotonic(), found)
        return symbol, found

    return dict(await asyncio.gather(*(one(s) for s in symbols)))


class DeviationRequest(BaseModel):
    symbols: list[str]


@router.post("/trading/deviation")
async def trading_deviation(request: DeviationRequest) -> dict:
    """The spread deviation of each contract asked for (the first MAX_DEVIATIONS; the rest None).
    Local only."""
    paper_trader()
    asked = list(dict.fromkeys(request.symbols))
    found = await deviations(asked[:MAX_DEVIATIONS])
    return {symbol: found.get(symbol) for symbol in asked}


async def spray_candidates() -> list[dict]:
    """The contracts a spray pool is picked from: the games on show and the extra markets listed
    so far but player props and Bitcoin (listing the most traded games' first if they aren't), the
    MAX_DEVIATIONS most traded."""
    async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        groups = [m.kalshi.event_ticker for m in sorted(broadcaster.matchups, key=lambda m: m.kalshi.volume, reverse=True)[:4]]
        for group in groups:
            try:
                await broadcaster.list_pairs(client, group)
            except (httpx.HTTPError, LookupError, KeyError, ValueError) as error:
                log.warning("Couldn't list %s's markets for a spray pool (%s)", group, describe(error))
    candidates = [g | {"group": g["id"], "kind": "Winner"} for g in broadcaster.games()]
    candidates += [p.info() for p in broadcaster.known_pairs.values()  # no Bitcoin: not a K − P pair
                   if not p.expired and p.kind != "Player props" and p.group != extras.BTC_GROUP]
    return sorted(candidates, key=lambda c: c.get("volume") or 0, reverse=True)[:MAX_DEVIATIONS]


def reach(points: list[list], cents: float, minutes: float) -> dict | None:
    """How often, over a contract's price history, the Kalshi − Polymarket book moved `cents` away
    from its mid within `minutes`: from each minute with both prices, whether its bid (Kalshi bid −
    Polymarket ask) rose to the mid + cents (an offer there would have filled) and whether its ask
    (Kalshi ask − Polymarket bid) fell to the mid − cents (a bid there would have). Returns the
    starts counted and each side's share, or None with too few. Points' times are ms."""
    rows = [(p[0], (p[1] - p[2]) * 100, (p[3] - p[6]) * 100, (p[4] - p[5]) * 100) for p in points
            if len(p) > 6 and None not in (p[1], p[2], p[3], p[4], p[5], p[6])]
    window = minutes * 60_000
    highs: collections.deque = collections.deque()  # indexes of later points, their bids falling
    lows: collections.deque = collections.deque()  # their asks rising
    starts = up = down = 0
    j = 0
    for i, (at, mid, _, _) in enumerate(rows):
        while j < len(rows) and rows[j][0] <= at + window:
            while highs and rows[highs[-1]][2] <= rows[j][2]:
                highs.pop()
            highs.append(j)
            while lows and rows[lows[-1]][3] >= rows[j][3]:
                lows.pop()
            lows.append(j)
            j += 1
        while highs and highs[0] <= i:  # only what comes after the start
            highs.popleft()
        while lows and lows[0] <= i:
            lows.popleft()
        if rows[-1][0] < at + window:  # the history ends before this window does
            break
        starts += 1
        if highs and rows[highs[0]][2] >= mid + cents - 1e-9:
            up += 1
        if lows and rows[lows[0]][3] <= mid - cents + 1e-9:
            down += 1
    if starts < MIN_POINTS:
        return None
    return {"starts": starts, "offers": round(up / starts, 4), "bids": round(down / starts, 4)}


_reaches: dict[tuple, tuple[float, dict | None]] = {}  # (symbol, cents, minutes) -> (when, its reach)


@router.get("/trading/reach")
async def trading_reach(cents: float = 10, minutes: float = 60, limit: int = 20) -> list[dict]:
    """A spray pool for orders `cents` either side of each market's mid: of the spray candidates
    (see spray_candidates), those whose book most often moved that far within `minutes` over the past
    two days (see reach), both sides added together. Each is reused for DEVIATION_SECONDS. Local only."""
    paper_trader()
    if not (0 < cents <= 100) or not (1 <= minutes <= 24 * 60):
        raise HTTPException(422, "cents must be above 0 (at most 100) and minutes from 1 to 1440")
    candidates = await spray_candidates()
    gate = asyncio.Semaphore(4)

    async def one(symbol: str) -> dict | None:
        key = (symbol, cents, minutes)
        known = _reaches.get(key)
        if known and time.monotonic() - known[0] < DEVIATION_SECONDS:
            return known[1]
        async with gate:
            try:
                points = await history_points(symbol)
            except (LookupError, httpx.HTTPError, KeyError, ValueError, TypeError) as error:
                log.warning("Couldn't read %s's history for a spray pool (%s)", symbol, describe(error))
                return None
        found = await asyncio.to_thread(reach, points, cents, minutes)
        _reaches[key] = (time.monotonic(), found)
        return found

    found = await asyncio.gather(*(one(c["symbol"]) for c in candidates))
    ranked = [c | {"reach": r} for c, r in zip(candidates, found) if r and r["offers"] + r["bids"] > 0]
    ranked.sort(key=lambda c: c["reach"]["offers"] + c["reach"]["bids"], reverse=True)
    return ranked[:max(1, min(limit, 50))]


@router.get("/trading/suggestions")
async def trading_suggestions(limit: int = 12) -> list[dict]:
    """A pool of contracts to spray orders to (see find_suggestions): kept ready by
    keep_suggestions, so this answers at once; worked out now only if it hasn't been yet. Local only."""
    paper_trader()
    if _suggestions["at"] is None:
        await refresh_suggestions()
    moved = [s for s in _suggestions["picked"] if s.get("why") != "traded"][:max(1, min(limit, 50))]
    return moved + [s for s in _suggestions["picked"] if s.get("why") == "traded"]


_suggestions: dict = {"at": None, "picked": []}
_suggesting = asyncio.Lock()
SUGGESTIONS_SECONDS = 300  # how often keep_suggestions works the pool out again


async def refresh_suggestions() -> None:
    async with _suggesting:
        _suggestions["picked"] = await find_suggestions(50)
        _suggestions["at"] = time.monotonic()


async def keep_suggestions(every: float = SUGGESTIONS_SECONDS) -> None:
    """Work the suggested spray pool out again every `every` seconds, so it's ready (first once the
    games are found, or after a minute). Until cancelled."""
    for _ in range(30):
        if broadcaster.matchups:
            break
        await asyncio.sleep(2)
    while True:
        try:
            await refresh_suggestions()
        except Exception:
            log.exception("Couldn't work out the suggested spray pool; trying again later")
        await asyncio.sleep(every)


async def find_suggestions(limit: int = 12, traded: int = TRADED_SUGGESTIONS) -> list[dict]:
    """A pool of contracts to spray orders to: of the games on show and the extra markets listed so
    far but Bitcoin's (with the most traded games' spreads and totals listed first if they aren't),
    the ones whose Kalshi − Polymarket spread has moved the most over the past two days (the highest
    standard deviation), with enough history to tell (why: "moved"); then the `traded` most traded
    of the rest (why: "traded"; deviation None if there isn't enough history)."""
    candidates = await spray_candidates()
    found = await deviations([c["symbol"] for c in candidates])
    ranked = [c | {"deviation": found[c["symbol"]], "why": "moved"} for c in candidates
              if found.get(c["symbol"]) and found[c["symbol"]]["points"] >= MIN_POINTS]
    ranked.sort(key=lambda c: c["deviation"]["std"], reverse=True)
    picked, per_kind = [], {}
    for candidate in ranked:  # at most PER_KIND of a game's (or a Bitcoin hour's) markets of one kind
        kind = (candidate["group"], candidate["kind"])
        if per_kind.get(kind, 0) < PER_KIND:
            per_kind[kind] = per_kind.get(kind, 0) + 1
            picked.append(candidate)
    picked = picked[:max(1, min(limit, 50))]
    taken = {c["symbol"] for c in picked}
    by_volume = sorted((c for c in candidates if c["symbol"] not in taken and (c.get("volume") or 0) > 0),
                       key=lambda c: c.get("volume") or 0, reverse=True)
    for candidate in by_volume[:max(0, traded)]:
        known = found.get(candidate["symbol"])
        picked.append(candidate | {"deviation": known if known and known["points"] >= MIN_POINTS else None, "why": "traded"})
    return picked


@router.get("/trading/review")
async def trading_review() -> dict:
    """Every order and fill since the paper accounts' last reset (and every live one) from the
    database, for the trading screen's review charts; the screen itself only keeps the latest. Local only."""
    paper_trader()
    try:
        found = await asyncio.to_thread(order_store.review)
    except Exception as error:
        log.exception("Couldn't read the orders and fills for the review")
        raise HTTPException(502, f"Couldn't read the orders and fills ({describe(error)})") from error
    if found is None:
        raise HTTPException(503, "The review needs a database (DATABASE_URL)")
    return found


@router.get("/trading/history")
async def trading_history(symbol: str) -> dict:
    """The past two days of a contract's prices on both platforms, a point a minute: [time ms, Kalshi's
    mid price, Polymarket's price, Kalshi's bid, Kalshi's ask] (see app/spread_history.py). Local only; never saved."""
    paper_trader()
    try:
        points = await history_points(symbol)
    except LookupError as error:
        raise HTTPException(404, str(error)) from error
    except (httpx.HTTPError, KeyError, ValueError) as error:
        raise HTTPException(502, f"Couldn't fetch the price history ({describe(error)})") from error
    return {"symbol": symbol, "points": points}


@router.get("/trading/extras")
async def trading_extras(group: str) -> list[dict]:
    """A game's spreads, totals and player props listed on both platforms (group: the game's Kalshi
    event ticker), or Bitcoin's hourly markets (group BTC), most traded first. Local only."""
    paper_trader()
    async with rate_limits.public_client(timeout=15, headers={"User-Agent": "davidcornes.com prediction markets"}) as client:
        try:
            pairs = await broadcaster.list_pairs(client, group)
        except LookupError as error:
            raise HTTPException(404, str(error)) from error
        except (httpx.HTTPError, KeyError, ValueError) as error:
            raise HTTPException(502, f"Couldn't list the markets ({describe(error)})") from error
    return [pair.info() for pair in sorted(pairs, key=lambda p: p.volume, reverse=True)]


class WatchRequest(BaseModel):
    symbol: str


@router.post("/trading/watch")
def watch_extra(request: WatchRequest) -> dict:
    """Stream an extra market (from /trading/extras), so it can be shown and traded. Local only."""
    paper_trader()
    if any(compare.symbol(m) == request.symbol for m in broadcaster.matchups):
        return {"symbol": request.symbol}
    pair = broadcaster.known_pairs.get(request.symbol)
    if pair is None:
        raise HTTPException(404, "List that market's game first")
    if not pair.expired:  # an expired one is only shown (its price history), not streamed
        broadcaster.watch(pair)
    return pair.info()


@router.post("/trading/flip")
def flip_game(request: WatchRequest) -> dict:
    """Turn a game around: from its first-listed team's "wins" contract to the other team's (which
    is streamed from then on), or back. Returns the contract to show. Local only."""
    paper_trader()
    matchup = broadcaster.matchup(request.symbol)
    if matchup is not None:
        pair = broadcaster.flipped(matchup)
        broadcaster.known_pairs[pair.symbol] = pair
        broadcaster.watch(pair)
        return pair.info()
    pair = broadcaster.extras.get(request.symbol) or broadcaster.known_pairs.get(request.symbol)
    if pair is not None and pair.kind == "Winner":
        back = next((m for m in broadcaster.matchups if m.kalshi.event_ticker == pair.group), None)
        if back is not None:
            return compare.game_info(back, broadcaster.kalshi_rates) | {"volume": back.kalshi.volume}
    raise HTTPException(422, "Only a game on show can be flipped")
