"""The broadcaster's resting orders: placing and cancelling the Polymarket orders the resting engine
(trading/resting.py) asks for, and hedging their fills on Kalshi.
"""

import asyncio
import concurrent.futures
import logging
from datetime import datetime, timezone

from prediction_markets import extras

from app import rate_limits

from trading import auto_trader, book_tape, common, latency, live_orders, order_sender, order_store, paper_trading, polymarket_us, rest_log, resting
from trading.common import PLATFORMS, describe

log = logging.getLogger(__name__)

EXIT_WAIT_SECONDS = 5.0  # stopping: how long to wait for resting orders' placings to be answered, to cancel them
SWEEP_SECONDS = 60  # how often Polymarket's open orders are checked for the bot's own, left behind
DEPTH_LEVELS = 20  # Kalshi levels read for the least depth to rest on (a cent apart: past any worst hedge plus hold)


class RestingOrders:
    """Resting orders: the Polymarket orders the resting engine (trading/resting.py) asks for, and their hedges.
    Mixed into GameBroadcaster (trading/broadcaster.py), whose __init__ sets what it uses."""

    # --- resting orders (trading/resting.py) ---

    def rest_trade(self, symbol: str, snapshot: dict) -> None:
        """Fill any paper resting orders the new prices trade through, then keep the market's
        resting orders fair for them (placing, moving or pulling them)."""
        auto = self.auto
        quotes = paper_trading.platform_quotes(snapshot)
        self.rester.paper_fills(symbol, quotes)
        if not auto.on:  # a fill's hedge may have stopped it
            return
        quantity = self.quantity_for(symbol)  # its group's, or the auto trader's
        if symbol not in auto.selected or quantity < 1:
            self.rester.pull_symbol(symbol, "not one of the auto trader's markets" if symbol not in auto.selected
                                    else "no quantity for its group")
            return
        live = auto.mode == "live"
        if live and not self.live_status()["on"]:
            auto.stop("Live trading is off")  # never carries on as paper
            self.publish_paper()
            return
        options = self.options_for(symbol)
        with latency.Timer("rest_check", auto.mode):
            kalshi_depth = self.depth(symbol, DEPTH_LEVELS).get("Kalshi") if options.rest_min_depth or options.depth_share else None
            in_play, settles_in = self.rest_timing(symbol)
            move = self.moves.swing(symbol, "Kalshi", options.fast_seconds) if options.edge_per_move else 0.0
            note = self.rester.update(symbol, quotes, self.fee_rates(symbol).get("Kalshi"), options, quantity, live,
                                      self.rest_blocked(symbol, live, quantity), kalshi_depth=kalshi_depth,
                                      in_play=in_play, settles_in=settles_in, kalshi_move=move)
        activity = auto.note(symbol)
        if note and activity.note != note:
            activity.note, activity.last_at = note, auto_trader.now()
            self.publish_paper_soon()

    def rest_timing(self, symbol: str) -> tuple[bool, float | None]:
        """(a game under way: past its start, seconds to settlement if known: a Bitcoin market's close)."""
        pair = self.known_pairs.get(symbol)
        if pair is None or not pair.start:
            return False, None
        try:
            left = (datetime.fromisoformat(pair.start.replace("Z", "+00:00")) - datetime.now(timezone.utc)).total_seconds()
        except ValueError:
            return False, None
        if pair.group == extras.BTC_GROUP:  # its "start" is when it closes
            return False, left
        return left <= 0, None

    def rest_blocked(self, symbol: str, live: bool, quantity: float) -> str | None:
        """Why a market can't have resting orders now, or None: a fast market (the settings tab's
        check), close to settlement, Polymarket's order stream not connected (live: its fills
        couldn't be seen), or not enough money for an order on each platform."""
        options = self.options_for(symbol)
        if outside := auto_trader.outside_range(options, self.latest.get(symbol)):
            return outside
        if options.fast_move_cents is not None:
            risky = auto_trader.too_risky(options, self.moves, symbol, 0.0, PLATFORMS, pauses=self.fast_pauses)
            if risky:
                self.recheck_later(symbol, max(self.fast_pauses.left(symbol), options.fast_seconds))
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
            available, where = self.available_for(platform, live, symbol)
            if available is None:
                return f"{where}'s balance isn't known"
            if live and platform == "Polymarket":  # its buying power leaves out what resting orders hold
                available += sum(q.left() for q in self.rester.quotes.values() if q.live)
            if not live:
                available -= self.rester.held()
            if available < quantity:
                return f"not enough on {where}{'' if live else ' (paper)'}: {available:.2f} for {quantity} contracts"
        return None

    def recheck_later(self, symbol: str, seconds: float) -> None:
        """Look at a market's resting orders again once its fast-market pause is over: a market that
        goes quiet after a jump sends no new prices, so nothing else would put its orders back."""
        old = self._rechecks.pop(symbol, None)
        if old is not None:
            old.cancel()

        def again() -> None:
            self._rechecks.pop(symbol, None)
            latest = self.latest.get(symbol)
            if latest is not None and self.auto.on and self.options.order_type == "rest":
                try:
                    self.rest_trade(symbol, latest)
                except Exception:
                    log.exception("Couldn't look at %s's resting orders again", symbol)
        try:
            self._rechecks[symbol] = asyncio.get_running_loop().call_later(seconds + 0.1, again)
        except RuntimeError:
            pass  # no event loop (a test): nothing to schedule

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
        if quote.live and not self.order_stream_up and result.get("status") in ("cancelled", "gone"):
            await self._check_fills(quote)  # its fills may have gone unseen: ask Polymarket
        latest = self.latest.get(quote.symbol)
        if latest and self.auto.on and self.options.order_type == "rest" and not self.halted:
            self.rest_trade(quote.symbol, latest)  # moving it: the new price goes up now
        self.publish_paper_soon()

    async def _check_fills(self, quote: resting.Quote) -> None:
        """Polymarket's order stream was down while this order rested: read what it filled in all
        from the REST API and hedge any fill not seen. If it can't be read, the auto trader stops."""
        signer = polymarket_us.key()
        try:
            if signer is None:
                raise ValueError("no Polymarket US key")
            order = await asyncio.wrap_future(order_sender.SENDER.submit(
                lambda client: live_orders.polymarket_order(client, signer, quote.order_id)))
        except Exception as error:
            log.error("Couldn't read resting order %s on %s to check its fills", quote.order_id, quote.symbol, exc_info=error)
            self.auto.stop(f"{quote.symbol}: Polymarket's order stream was down and resting order {quote.order_id} couldn't "
                           f"be checked for fills ({describe(error)}): check Polymarket")
            return
        more = self.rester.checked_fills(quote, order["filled"])
        if more:
            log.warning("Resting order %s on %s filled %g unseen while Polymarket's order stream was down: hedging now",
                        quote.order_id, quote.symbol, more)
        self.publish_paper_soon()

    def rest_filled(self, quote: resting.Quote, shares: float, price: float) -> None:
        """Rester's callback: some of a resting order filled on Polymarket at `price`. Live: its
        hedge goes to Kalshi first, before anything else; then it's recorded as an auto trade."""
        symbol = quote.symbol
        markets = self.instruments().get(symbol, {})
        ticker = markets.get("Kalshi")
        kalshi_action = "sell" if quote.action == "buy" else "buy"
        options = self.options_for(symbol)  # its instrument group's
        limit = resting.hedge_limit(quote, options.worst_hedge_cents, options.rest_hold_cents)
        step = options.hedge_step_cents / 100  # each try after the first, this much worse
        market = options.market_hedge  # then the rest at market
        sending = None
        if quote.live:
            key = common.kalshi_key()
            sending = order_sender.SENDER.submit(lambda client: live_orders.hedge_kalshi(
                client, key, ticker, kalshi_action, limit, shares, step=step, market=market,
                market_cap_cents=options.market_hedge_cents, seen=quote.kalshi_price))
            kalshi_price, hedged = quote.kalshi_price, None
        else:  # paper: against Kalshi's book now, at its best price if that's within the last try's limit (or at market)
            latest = self.latest.get(symbol) or {}
            k = paper_trading.platform_quotes(latest).get("Kalshi") or {}
            best = k.get("bid") if kalshi_action == "sell" else k.get("ask")
            limit = (live_orders.market_limit(kalshi_action, quote.kalshi_price, options.market_hedge_cents) if market
                     else live_orders.stepped_limit(kalshi_action, limit, step, live_orders.HEDGE_TRIES - 1))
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
                                     live=quote.live, ticker=ticker, auto=True, whole=False)  # Polymarket fills fractions
            fill = self.paper.rest_fill(order, quote.action, price, kalshi_price, shares, self.fee_rates(symbol), hedged,
                                        quote.order_id if quote.live else None, self.depth(symbol, 1))
            order_store.save([order], [fill], self.instruments())
        except Exception:
            log.exception("Couldn't record a resting order's fill on %s", symbol)
        # its books from a second before the Polymarket fill to two seconds after (book_tape.py)
        book_tape.TAPE.start((fill or {}).get("trade_id"), symbol, quote.live)
        if quote.live:
            self._rest_task(self._rest_hedged(quote, shares, fill, sending))
        else:
            self.rester.hedged(quote, shares, hedged, self.options.unhedged_cap,
                               None if hedged else f"Kalshi's best price was past {limit:.2f}")
            if fill:
                self.auto.tally(paper_trading.actual(fill))
                self.rester.book(symbol, paper_trading.actual(fill).get("net_pnl") or 0.0)  # the loss limits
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
            self.rester.book(quote.symbol, paper_trading.actual(fill).get("net_pnl") or 0.0)  # the loss limits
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

    async def keep_orphans_swept(self, every: float = SWEEP_SECONDS) -> None:
        """sweep_orphans at the start and every `every` seconds. Until cancelled."""
        while True:
            try:
                await self.sweep_orphans()
            except Exception:
                log.exception("Couldn't check Polymarket's open orders for ones left behind")
            await asyncio.sleep(every)

    async def sweep_orphans(self) -> list[str]:
        """Cancel the bot's own resting orders that Polymarket still has open but nothing here follows:
        ones left when the server stopped without cancelling them (a hard stop or a hung loop), which
        could fill with no Kalshi hedge and no trade recorded (2026-12-13: several did). The bot's are
        the ones in resting_open (rest_log.opened); any other open order was placed by hand and is
        left alone. Returns the order ids cancelled."""
        signer = polymarket_us.key()
        if signer is None or getattr(self, "stopping", False) or rest_log.LOG.broken or not rest_log.LOG.enabled():
            return []
        mine = await asyncio.to_thread(rest_log.LOG.load_open)
        if not mine:
            return []
        open_orders = await order_sender.SENDER.run(lambda client: live_orders.polymarket_open_orders(client, signer))
        on_polymarket = {o["order_id"]: o for o in open_orders if o.get("order_id")}
        cancelled = []
        for order_id, (symbol, action, price, quantity, _placed) in mine.items():
            if order_id in self.rester.by_order:
                continue  # followed here: it ends (and leaves resting_open) the usual way
            order = on_polymarket.get(order_id)
            if order is None:
                log.warning("Resting order %s (%s %s %g at %.2f) ended while nothing here followed it: "
                            "check Polymarket's fills for it (any fill wasn't hedged)", order_id, action, symbol, quantity, price)
                rest_log.LOG.closed(order_id)
                continue
            result = await order_sender.SENDER.run(
                lambda client, o=order: live_orders.cancel_resting(client, signer, o["order_id"], o.get("market") or ""))
            filled = order.get("filled") or 0
            log.warning("Cancelled resting order %s (%s %s %g at %.2f) left on Polymarket by an earlier run: %s%s",
                        order_id, action, symbol, quantity, price, result.get("status"),
                        f"; {filled:g} had filled with no Kalshi hedge" if filled else "")
            if result.get("status") in ("cancelled", "gone"):
                rest_log.LOG.closed(order_id)
                cancelled.append(order_id)
        return cancelled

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
