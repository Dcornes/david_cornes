"""The broadcaster's auto trader: picking its markets, checking each price change against its rules
(trading/auto_trader.py) and sending its orders.
"""

import dataclasses
import asyncio
import logging
import time
from datetime import datetime, timezone

from prediction_markets import extras

from trading import auto_trader, latency, live_orders, order_sender, order_store, paper_trading, recorder
from trading.common import MATCH_DEPTH, PLATFORMS

log = logging.getLogger(__name__)

class AutoExecution:
    """The auto trader: its markets, its checks on each price change (trading/auto_trader.py) and its orders.
    Mixed into GameBroadcaster (trading/broadcaster.py), whose __init__ sets what it uses."""

    def options_for(self, symbol: str) -> auto_trader.Options:
        """The settings a market trades under: its instrument group's own values over the rest (the settings tab)."""
        group = (self.symbol_groups.get(symbol), self.symbol_subgroups.get(symbol))
        cached = getattr(self, "_group_options", None)
        if cached is None or cached[0] is not self.options:
            cached = self._group_options = (self.options, {})
        found = cached[1].get(group)
        if found is None:
            found = cached[1][group] = auto_trader.for_group(self.options, *group)  # once per subgroup, until the settings change
        return found

    def quantity_for(self, symbol: str) -> int:
        """Contracts a trade in this market: its group's own quantity (the settings tab), or the auto trader's."""
        own = self.options_for(symbol).quantity
        return self.auto.settings.quantity if own is None else own

    def edge_for(self, symbol: str) -> float:
        """The edge (dollars past the adjusted breakeven) an IOC trade in this market wants: its group's, or the auto trader's."""
        own = self.options_for(symbol).edge_cents
        return self.auto.settings.edge if own is None else round(own / 100, 4)

    def auto_go(self, symbol: str, snapshot: dict) -> None:
        """The auto trader's turn on new prices, by the settings tab's order type: take both
        platforms at once (auto_trade), or keep resting orders on Polymarket (rest_trade)."""
        if self.options.order_type == "rest":
            self.rest_trade(symbol, snapshot)
        else:
            self.auto_trade(symbol, snapshot)

    def auto_trade(self, symbol: str, snapshot: dict) -> None:
        """If the auto trader may trade this market and its K − P book is past breakeven plus the
        edge: place an order (paper or live, its mode) for its quantity at that threshold, fill it
        against the books at once, and cancel whatever didn't fill. A live trade's market then
        waits for the platforms' answers (auto_answered) before it can trade again."""
        auto = self.auto
        if not auto.armed(symbol, self.quantity_for(symbol)) or symbol in self._auto_waiting:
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
        settings = auto.settings
        if (edge := self.edge_for(symbol)) != settings.edge:
            settings = dataclasses.replace(settings, edge=edge)
        decision = auto_trader.decide(settings, snapshot, self.depth(symbol, MATCH_DEPTH), self.fee_rates(symbol), details)
        if decision is None:
            return
        side, price = decision
        least = self.options_for(symbol).min_fill_contracts
        if least and details.get("available", 0.0) < least - 1e-9:
            activity = auto.note(symbol)
            note = f"Skipped: only {details.get('available', 0.0):g} contracts at the price (least fill {least:g})"
            if activity.note != note:
                activity.note = note
                activity.skipped += 1
                self.publish_paper()
            return None
        outside = auto_trader.outside_range(self.options_for(symbol), snapshot)
        if outside:
            activity = auto.note(symbol)
            if activity.note != f"Skipped: {outside}":
                activity.note = f"Skipped: {outside}"
                self.publish_paper()
            return None
        risky = auto_trader.too_risky(self.options_for(symbol), self.moves, symbol, details.get("past", 0.0), PLATFORMS,
                                      pauses=self.fast_pauses)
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
        quantity = self.quantity_for(symbol)
        activity = auto.note(symbol)
        for platform in PLATFORMS:  # both legs must fit: up to $1 a contract on each platform
            available, where = self.available_for(platform, live, symbol)
            if available is None or available < quantity:
                note = (f"{where}'s balance isn't known" if available is None
                        else f"Not enough on {where}{'' if live else ' (paper)'}: {available:.2f} for {quantity} contracts")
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

    def available_for(self, platform: str, live: bool, symbol: str | None) -> tuple[float | None, str]:
        """Like available, for an order in `symbol`, and what the money is called in a note. Live on
        Kalshi it's the market's own exchange shard's cash ("Kalshi shard 2"): an API order spends
        only that shard, so the account total could pass while the shard can't pay and Kalshi refuses
        the leg (insufficient_balance) after the other leg has filled. None, "Kalshi's shard", until
        the market's shard is known (it's looked up now). If Kalshi sent no per-shard balances, the
        account total, as before."""
        available = self.available(platform, live)
        if not live or platform != "Kalshi" or symbol is None or available is None:
            return available, platform
        shards = (self.exchange_balances.get("Kalshi") or {}).get("shards")
        if not shards:
            return available, platform
        ticker = (self.instruments().get(symbol) or {}).get("Kalshi")
        index = self.kalshi_shards.get(ticker) if ticker else None
        if index is None:
            if ticker:
                self.look_up_shard(ticker)
            return None, "this market's Kalshi shard"
        return shards.get(index, 0.0), f"Kalshi shard {index}"

    def look_up_shard(self, ticker: str) -> None:
        """Find (once, in the background) which Kalshi exchange shard a market is on."""
        if ticker in self.kalshi_shards or ticker in self._shard_lookups:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._shard_lookups.add(ticker)

        async def look() -> None:
            try:
                index = await order_sender.SENDER.run(lambda client: live_orders.kalshi_shard(client, ticker))
                if index is not None:
                    self.kalshi_shards[ticker] = index
            finally:
                self._shard_lookups.discard(ticker)
        task = loop.create_task(look())
        self._resting.add(task)
        task.add_done_callback(self._resting.discard)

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

    async def restore_auto(self) -> None:
        """Read back the auto trader's saved settings and its trades' P/L (it stays off until
        switched on)."""
        try:
            await asyncio.to_thread(recorder.RECORDER.load)  # the recorder tab's recordings (trading/recorder.py)
        except Exception:
            log.exception("Couldn't read back the recorder tab's recordings")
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
        await self.record_strategy()

    async def record_strategy(self) -> None:
        """Record the settings in force now (both tabs'), so new orders link to them (order_store.strategy_id)."""
        try:
            await asyncio.to_thread(order_store.record_strategy, dataclasses.asdict(self.auto.settings),
                                    dataclasses.asdict(self.options))
        except Exception:
            log.exception("Couldn't record the settings in force")

    def set_options(self, options: auto_trader.Options) -> None:
        if (options.order_type != self.options.order_type or options.rest_edge_cents != self.options.rest_edge_cents
                or options.rest_hold_cents != self.options.rest_hold_cents or options.group_options != self.options.group_options):
            self.rester.pull_all("the order type or edge changed")
        price_range = lambda o: (o.min_bid_cents, o.max_ask_cents, o.skip_mid_from_cents, o.skip_mid_to_cents,
                                 o.skip_mid2_from_cents, o.skip_mid2_to_cents)
        groups_changed = (options.instrument_groups != self.options.instrument_groups or options.group_options != self.options.group_options
                          or price_range(options) != price_range(self.options))
        self.options = options
        if groups_changed:
            self.auto_select()  # its markets: only those in the groups now on, with their prices in range
        live_orders.CUSHION_SETTING = options.cushion_cents
        live_orders.MARKET_HEDGE = options.market_hedge
        live_orders.MARKET_HEDGE_CENTS = options.market_hedge_cents

    def tradeable(self) -> list[dict]:
        """The markets the auto trader can trade: those in the trading screen's market picker (the
        games on show, every game's extra markets listed, and Bitcoin's), not finished, with their
        Kalshi volume, both platforms' contracts traded in the last 5 minutes (volume_5m, and each
        platform's in volume_5m_by), its volatility (cents its mid moved over the last hour), and when
        each starts (a game) or settles (Bitcoin's)."""
        shown = self.games()
        matchups = {g["symbol"]: m for g, m in zip(shown, self.matchups)}  # games() is in matchups' order

        def ids(symbol: str) -> dict:
            """The game's winner market on each platform, for its 5-minute volume."""
            m = matchups.get(symbol)
            return {"kalshi_ticker": m.kalshi.tickers.get(m.kalshi.away) if m else None,
                    "polymarket_market": m.polymarket.market if m else None}
        games = [{"symbol": g["symbol"], "title": g.get("title", ""), "group": g.get("id"), "kind": "Winner",
                  "fees": g.get("fees") or {}, "volume": g.get("volume") or 0, "start": g.get("start"), **ids(g["symbol"])}
                 for g in shown]
        seen = {g["symbol"] for g in games}
        now = datetime.now(timezone.utc).isoformat()
        extras_listed = [{"symbol": p.symbol, "title": p.title, "group": p.group, "kind": p.kind,
                          "fees": {"Kalshi": p.kalshi_rate, "Polymarket": p.polymarket_rate}, "volume": p.volume,
                          "start": p.start, "kalshi_ticker": p.kalshi_ticker, "polymarket_market": p.polymarket_market}
                         for p in self.known_pairs.values()
                         if not p.expired and p.symbol not in seen
                         # Bitcoin's hourly markets: only those still to settle
                         and not (p.group == extras.BTC_GROUP and (p.start or "") <= now)]
        markets = games + sorted(extras_listed, key=lambda m: (m["group"] or "", m["kind"] or "", m["symbol"]))
        for m in markets:
            by = {"Kalshi": self.traded_5m["Kalshi"].get(m["kalshi_ticker"]),
                  "Polymarket": self.traded_5m["Polymarket"].get(m["polymarket_market"])}
            m["volume_5m_by"], m["volume_5m"] = by, round(sum(by.values()), 2)
            m["volatility"] = self.volatility.of(m["symbol"])  # cents its mid moved over the last hour
        return markets

    def volume_markets(self) -> list[str]:
        """The Polymarket markets whose trades are counted (trading/trade_volume.py): those of the
        markets the auto trader can pick, in the instrument groups on."""
        recorded = [m.get("polymarket_market") for m in list(recorder.RECORDER.markets.values())]  # their trades are saved
        return [m["polymarket_market"] for m in self.tradeable()
                if m["polymarket_market"] and auto_trader.tradeable_in(self.options, m)] + [m for m in recorded if m]

    def auto_select(self, markets: list[dict] | None = None, trade: bool = True) -> None:
        """Pick the auto trader's markets again (from `markets`, else the tradeable ones), stream
        them, and (`trade`) trade any past their threshold."""
        changed = self.pick_auto_markets(self.tradeable() if markets is None else markets)
        added = False
        for symbol in self.auto.selected:
            pair = self.known_pairs.get(symbol)
            if pair is not None and symbol not in self.extras:
                self.watch(pair, publish=False)
                added = True
            latest = self.latest.get(symbol)
            if trade and latest and self.auto.on:
                self.auto_go(symbol, latest)
        if added:
            self.publish_extras()  # once for the batch, not once per market
        self.watch_history()  # whole games' history: soccer's games on now and Bitcoin's 15-minute market
        if changed:
            self.publish_paper()  # screens show which markets it trades

    def pick_auto_markets(self, markets: list[dict]) -> bool:
        """The one place the auto trader's markets are picked: from `markets`, only those in the
        instrument groups on (the settings tab), then by volume (AutoTrader.select). A market dropped
        has its resting orders pulled (on the event loop: that sends cancels). A market whose prices are
        outside the settings tab's price range (its group's) isn't picked. True if they changed."""
        before = self.auto.selected
        self.symbol_groups.update({m["symbol"]: auto_trader.instrument_group(m) for m in markets})
        self.symbol_subgroups.update({m["symbol"]: auto_trader.subgroup(m) for m in markets})
        order_store.groups.update(self.symbol_groups)  # new orders are saved with their market's group
        self.auto.select([m for m in markets if auto_trader.tradeable_in(self.options, m)
                          and not auto_trader.outside_range(self.options_for(m["symbol"]), self.latest.get(m["symbol"]))])
        for symbol in set(before) - set(self.auto.selected):
            self.rester.pull_symbol(symbol, "it isn't one of the auto trader's markets now")
        return self.auto.selected != before
