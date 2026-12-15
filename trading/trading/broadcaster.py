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

GameBroadcaster is put together from one mixin per job: listing the extra markets
(trading/listings.py), resting orders (trading/resting_orders.py), the auto trader
(trading/auto_execution.py), and orders and the exchanges' accounts (trading/order_flow.py). The
price feeds are in trading/price_feeds.py, the routes in trading/routes.py.
"""

import asyncio
import logging
import math
import os
import time
from datetime import datetime, timezone

import httpx
from fastapi import HTTPException
from prediction_markets import compare, extras, kalshi

from app.streaming import price_changed, QuoteBroadcaster, sse

from trading import auto_trader, book_history, book_tape, game_history, game_scores, latency, paper_trading, recorder, rest_log, resting, spot_history, trade_volume  # noqa: F401 (spot_history, game_history: hook themselves to the recorder)
from trading.auto_execution import AutoExecution
from trading.common import describe, GAMES, PLATFORMS, SEARCH_RETRY_SECONDS
from trading.listings import Listings
from trading.order_flow import OrderFlow
from trading.resting_orders import RestingOrders

log = logging.getLogger(__name__)

# Kalshi games looked up on Polymarket per search, most traded first: every open one on a local server
LOOKUPS = compare.MAX_LOOKUPS if os.environ.get("RENDER") and not paper_trading.trading_page() else 100
EXPIRED_SECONDS = 24 * 60 * 60  # a finished game stays in the trading screen's list this long
SIZE_STEP = 1000  # a bid or ask size change bigger than this (contracts) is sent, as well as price changes
DOWN_SECONDS = 5  # a platform whose prices have been down this long has every working order cancelled
# A platform whose books haven't changed for FROZEN_SECONDS while the other's changed at least
# FROZEN_OTHER_UPDATES times is taken as halted, though still connected (Polymarket US froze every book
# at once on 2026-12-10 and kept its websocket open). FROZEN_CHECK_SECONDS: how often that's checked.
FROZEN_SECONDS = 120
HISTORY_REFRESH_SECONDS = 5  # how often the recordings' markets are worked out again (a game's start)
FROZEN_OTHER_UPDATES = 20
FROZEN_CHECK_SECONDS = 10
PUBLISH_SOON_SECONDS = 0.5  # resting orders' changes reach the screens at most this often
LISTINGS_AT_ONCE = 1  # games' extra markets listed at the same time (see GameBroadcaster.list_pairs)


def size(value: str | None) -> float:
    return float(value) if value else 0.0


def price_or_size_changed(old: dict | None, new: dict) -> bool:
    """A platform's quote is sent when a price changes, or a bid or ask size moves by more than
    SIZE_STEP contracts from what browsers last got (so slow drifts add up and are sent too)."""
    if price_changed(old, new):
        return True
    return any(abs(size(new[side]) - size(old[side])) > SIZE_STEP for side in ("bid_quantity", "ask_quantity"))


class GameBroadcaster(Listings, RestingOrders, AutoExecution, OrderFlow, QuoteBroadcaster):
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
        self.live_on = False  # the trading screen's Live switch: new orders are live (trading/live_orders.py)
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
        # For marking open positions (OrderFlow.position_marks): the last bid and ask of markets
        # taken off show, and finished markets' results (what a YES paid) for live open positions
        self.last_quotes: dict[str, dict[str, dict]] = {}
        self.results: dict[str, float] = {}
        self._listing: dict[str, asyncio.Lock] = {}  # a lock per game being listed (see list_pairs)
        self._listings = asyncio.Semaphore(LISTINGS_AT_ONCE)
        self._list_client: httpx.AsyncClient | None = None  # keep_listings's, for lists listed again in the background
        self._refreshing: set[str] = set()
        self.auto = auto_trader.AutoTrader()  # trades markets by itself past a threshold (trading/auto_trader.py)
        # Each market's contracts traded in the last 5 minutes on each platform (trading/trade_volume.py)
        self.traded_5m = {"Kalshi": trade_volume.RecentVolume(), "Polymarket": trade_volume.RecentVolume()}
        self.options = auto_trader.Options()  # the settings tab: paper latency and the live cushion
        self.symbol_groups: dict[str, str | None] = {}  # each tradeable market's instrument group (pick_auto_markets)
        self.symbol_subgroups: dict[str, str | None] = {}  # and its league (auto_trader.subgroup)
        self.moves = auto_trader.Moves()  # each contract's recent mids, for the auto trader's fast-market check
        self.volatility = auto_trader.Volatility()  # each market's mid moves over the last hour
        self.fast_pauses = auto_trader.FastPauses()  # the markets sitting out a fast market (fast_pause_seconds)
        self._rechecks: dict[str, asyncio.TimerHandle] = {}  # a market's resting orders looked at again after its pause
        self._auto_waiting: set[str] = set()  # markets whose auto trade is on its way (paper latency)
        self._delayed: set[asyncio.Task] = set()
        self._tick: float | None = None  # when the price being published arrived (perf_counter)
        # The auto trader's resting orders on Polymarket, hedged on Kalshi (the settings tab's order type; trading/resting.py)
        self._history_at = -math.inf  # when they were last worked out (monotonic)
        self.rester = resting.Rester(self.rest_place, self.rest_cancel, self.rest_filled, self.rest_stop,
                                     rest_log.LOG.ended,  # each done order's row in resting_order_log
                                     rest_log.LOG.opened)  # live ones in resting_open while they rest
        self.auto.on_stop = lambda: self.rester.pull_all("the auto trader stopped")
        self.order_stream_up = False  # Polymarket US's private websocket (its order updates) is connected
        self._resting: set[asyncio.Task] = set()  # resting orders' placings, cancels and hedges under way
        self.kalshi_shards: dict[str, int] = {}  # Kalshi ticker -> its exchange shard (see available_for)
        self._shard_lookups: set[str] = set()  # tickers whose shard is being looked up
        self.stopping = False  # the server is stopping: no new resting orders (cancel_resting_on_exit)
        self._publish_soon: asyncio.TimerHandle | None = None  # a coalesced publish waiting (publish_paper_soon)
        self._by_symbol: tuple[tuple, dict] = ((), {})  # the games on show by symbol, for fee_rates

    def publish(self, snapshot: dict) -> None:
        """Fill any paper orders a contract's new prices reach, let the auto trader trade it if
        they're far enough past breakeven, then publish them (orders first, the screens after)."""
        self._tick = time.perf_counter()  # for latency's "price_to_send" (match)
        symbol = snapshot["symbol"]
        try:
            self.latest[symbol] = snapshot  # what the order code reads (depth, the auto trader's checks)
            self.moves.record(snapshot)  # for the auto trader's fast-market check
            self.volatility.record(snapshot)  # for its "most volatile" pick
            if paper_trading.enabled() and self.paper.has_open(symbol):
                self.match(symbol, snapshot)
            if self.auto.on and paper_trading.enabled() and not self.halted:
                self.auto_go(symbol, snapshot)
        finally:
            began = self._tick
            traded = time.perf_counter()
            latency.record("tick", (traded - began) * 1000)
            self._tick = None
            self.tape(symbol)
            taped = time.perf_counter()
            latency.record("tape", (taped - traded) * 1000)
            super().publish(snapshot)
            done = time.perf_counter()
            latency.record("screens", (done - taped) * 1000)
            latency.record("update", (done - began) * 1000)  # all of it: tick, tape and screens
            latency.freeze_if_due()

    def tape(self, symbol: str) -> None:
        """Keep a market's books, after the price's trading is done: for the book tape (trading/book_tape.py)
        if the auto trader trades it (or it has open orders), and for whole games' history
        (trading/book_history.py) if it's one of the markets kept there."""
        tape = book_tape.TAPE
        taped = not tape.broken and (symbol in self.auto.selected or self.paper.has_open(symbol) or symbol in tape.capturing)
        market = self.history_market(symbol)
        if market is not None and not taped:  # only for the history: skip the books unless they may have moved enough
            snapshot = self.latest.get(symbol)
            if not snapshot or not book_history.HISTORY.due(market.get("kalshi_ticker"), paper_trading.top_depth(snapshot)):
                return
        if not (taped or market):
            return
        try:
            depth = self.depth(symbol, book_tape.BOOK_LEVELS if taped else book_history.LEVELS)
            if taped:
                tape.record(symbol, depth)
            if market:
                book_history.HISTORY.record(market, depth, self.books.get(symbol))
        except Exception:
            log.exception("Couldn't keep %s's books", symbol)

    def watch_history(self) -> None:
        """Work out what the recorder tab's recordings record now (trading/recorder.py), and stream
        those of their markets that wouldn't stream otherwise (a game's other team, soccer's,
        Bitcoin's). Called when the auto trader's markets are picked again (every minute, and as each
        15-minute market opens) and when a recording is added or stopped."""
        rec = recorder.RECORDER
        if book_history.HISTORY.broken or not book_history.HISTORY.enabled():
            return
        rec.refresh(self)
        self._history_at = time.monotonic()
        due = rec.due(self)  # the ticked groups' games starting soon (recorded automatically)
        if due:
            rec.adding |= {("game", e["kalshi"]) for e in due}

            async def add() -> None:
                await asyncio.to_thread(rec.add_due, due)
                self.watch_history()
            try:
                asyncio.get_running_loop().create_task(add())
            except RuntimeError:
                rec.add_due(due)
        added = [pair for pair in rec.to_stream if pair.symbol not in self.extras]
        for pair in added:
            self.watch(pair, publish=False)
        if added:
            self.publish_extras()  # once for the batch, not once per market

    def trade_print(self, platform: str, market: str, price: float, quantity: float, taker: str | None) -> None:
        """A trade on either platform: saved with the books if its market is being recorded (in the
        recorded market's terms: a Polymarket market that's the other team's YES turned around)."""
        rec = recorder.RECORDER
        if book_history.HISTORY.broken or not rec.markets:
            return
        for info in list(rec.markets.values()):
            if platform == "Kalshi" and info.get("kalshi_ticker") == market:
                book_history.HISTORY.record_trade(info, platform, price, quantity, taker)
            elif platform == "Polymarket" and info.get("polymarket_market") == market:
                if info.get("polymarket_is_yes") is False:
                    price, taker = round(1 - price, 4), {"buy": "sell", "sell": "buy"}.get(taker or "")
                book_history.HISTORY.record_trade(info, platform, price, quantity, taker)

    def history_market(self, symbol: str) -> dict | None:
        """What a market is, if a recording on the recorder tab is saving its books (trading/book_history.py)."""
        rec = recorder.RECORDER
        if book_history.HISTORY.broken or not rec.recordings:
            return None
        if time.monotonic() - self._history_at > HISTORY_REFRESH_SECONDS:
            self._history_at = time.monotonic()
            rec.refresh(self)  # a game's start, or the end of it, between the minute's picks
        return rec.markets.get(symbol)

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
        """Each platform's taker fee rate for a contract on show (empty if it isn't): as the page's
        game list has them (compare.game_info), without building that list on every price."""
        pair = self.extras.get(symbol)
        if pair:
            return {"Kalshi": pair.kalshi_rate, "Polymarket": pair.polymarket_rate}
        ids = tuple(map(id, self.matchups))
        if self._by_symbol[0] != ids:
            self._by_symbol = (ids, {compare.symbol(m): m for m in self.matchups})
        m = self._by_symbol[1].get(symbol)
        if m is None:
            return {}
        k = m.kalshi
        return {"Kalshi": kalshi.taker_rate(*k.own_fee) if k.own_fee else self.kalshi_rates.get(k.series),
                "Polymarket": m.polymarket.taker_rate}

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
        """The games on show, for their live scores (see trading/game_scores.py)."""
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
        if snapshot := self.latest.get(symbol):  # its last prices, to mark open positions in it
            self.last_quotes[symbol] = {platform: {"bid": q["bid"], "ask": q["ask"]}
                                        for platform, q in paper_trading.platform_quotes(snapshot).items()}
        for prices in (self.latest, self.sent, self._last_sent, self.books):
            prices.pop(symbol, None)
        self.crosses.forget(symbol)
        if self.history:
            self.history.forget(symbol)
        self.cancel(self.paper.cancel_game(symbol, ticker))


broadcaster = GameBroadcaster()


def paper_trader() -> paper_trading.PaperTrader:
    if not paper_trading.enabled():
        raise HTTPException(404, "Paper trading only runs on a local server, or on the live site with TRADING_PAGE=live and signing in set up")
    return broadcaster.paper
