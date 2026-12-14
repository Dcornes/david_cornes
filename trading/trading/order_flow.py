"""The broadcaster's orders: paper orders matched against the books, live ones sent to the exchanges,
the exchanges' balances, positions, open orders and fills, and finished markets settled.
"""

import asyncio
import collections
import concurrent.futures
import dataclasses
import logging
import time
from datetime import datetime, timedelta, timezone

import httpx
from prediction_markets import compare, kalshi

from trading import auto_trader, book_tape, common, kalshi_hedge, latency, live_orders, order_sender, order_store, paper_trading, polymarket_us
from trading.common import describe, MATCH_DEPTH

log = logging.getLogger(__name__)

class OrderFlow:
    """Orders: paper ones matched against the books, live ones sent, and the exchanges' balances, positions, orders and fills.
    Mixed into GameBroadcaster (trading/broadcaster.py), whose __init__ sets what it uses."""

    def order_stream_connected(self) -> None:
        self.order_stream_up = True

    def match(self, symbol: str, snapshot: dict) -> list[dict]:
        """Fill the open orders a contract's prices reach: save the fills, send live ones' legs."""
        ticker = self.instruments().get(symbol, {}).get("Kalshi")
        fills = self.paper.match(snapshot, self.fee_rates(symbol), self.depth(symbol, MATCH_DEPTH), ticker)
        if fills:
            instruments = self.instruments()
            for fill in fills:  # live legs go to the order sender's thread first, before anything else
                if fill.get("live"):
                    sending = order_sender.SENDER.send_fill(fill, instruments, common.kalshi_key())
                    task = asyncio.get_running_loop().create_task(self.send_live(fill, sending, instruments))
                    self._sending.add(task)
                    task.add_done_callback(self._sending.discard)
                # its books from a second before to two seconds after (book_tape.py)
                book_tape.TAPE.start(fill.get("trade_id"), symbol, bool(fill.get("live")))
                if self._tick is not None:  # the price arrived to its fill made (and its legs queued, if live)
                    latency.record("price_to_send", (time.perf_counter() - self._tick) * 1000, "live" if fill.get("live") else "paper")
            self.save_fills(fills)
            self.publish_paper()
        return fills

    async def send_live(self, fill: dict, sending: concurrent.futures.Future, instruments: dict) -> None:
        """Wait for the order sender (trading/order_sender.py) to send a live fill's legs, then save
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
        """Polymarket US pushed the account's balance (trading/polymarket_us.py)."""
        self.exchange_balances["Polymarket"] = {**balance, "portfolio_value": None,
                                                "at": int(time.time() * 1000), "error": None}
        self.publish_paper()

    def polymarket_balance_lost(self, message: str) -> None:
        """Its websocket dropped: keep the last balance, say why it may be stale. Its order updates
        dropped with it: live resting orders' fills can't be seen, so they're pulled, and each one's
        fills are then read from the REST API and any not seen are hedged (resting_orders._check_fills).
        The auto trader stays on: no new resting orders go up until the stream is back."""
        self.order_stream_up = False
        if any(q.live for q in self.rester.quotes.values()):
            log.warning("Polymarket's order stream dropped (%s): pulling live resting orders until it's back", message)
            self.rester.pull_all("Polymarket's order stream dropped")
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
        key = common.kalshi_key()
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
        """Save new fills and their orders to the database (see trading/order_store.py)."""
        orders = [o for o in (self.paper.order(i) for i in dict.fromkeys(f["order_id"] for f in fills)) if o]
        order_store.save(orders, fills, self.instruments())

    def live_status(self) -> dict:
        status = live_orders.status(self.live_on, common.kalshi_key())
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
                                     | {"cushion_default": live_orders.default_cushion_cents(),
                                        # each group's kinds of market, for the dropdown on its name
                                        "market_types": auto_trader.MARKET_TYPES,
                                        "subgroups": auto_trader.SUBGROUPS},
                                     "marks": self.position_marks()}

    def position_marks(self) -> dict[str, dict]:
        """For each market a fill holds an open position in (paper_trading.open_position): its
        result once it finished (live; the paper accounts' are their settlements) and its last bid
        and ask by platform, for the page to mark it when the market isn't on show."""
        marks: dict[str, dict] = {}
        for fill in self.paper.fills:
            symbol = fill["symbol"]
            if symbol in marks or not paper_trading.open_position(fill):
                continue
            mark: dict = {}
            if symbol in self.results:
                mark["result"] = self.results[symbol]
            snapshot = self.latest.get(symbol)
            quotes = ({platform: {"bid": q["bid"], "ask": q["ask"]} for platform, q in paper_trading.platform_quotes(snapshot).items()}
                      if snapshot else self.last_quotes.get(symbol))
            if quotes:
                mark["quotes"] = quotes
            marks[symbol] = mark
        return marks

    def cancel(self, orders: list[paper_trading.Order]) -> None:
        """Save and show cancelled orders."""
        if orders:
            order_store.save(orders)
            self.publish_paper()

    def instruments(self) -> dict[str, dict[str, str | None]]:
        """Each contract's market on each platform: Kalshi's ticker and Polymarket's token. Kept until
        the games or extra markets on show change (it's asked for on every resting check: building it
        each time, for every market, was much of the event loop's time with many markets). Not to be
        changed by callers."""
        key = (tuple(map(id, self.matchups)), tuple(map(id, self.extras.values())))
        cached = getattr(self, "_instruments", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        found = {p.symbol: {"Kalshi": p.kalshi_ticker, "Polymarket": p.polymarket_market,
                            "polymarket_is_yes": p.polymarket_is_yes} for p in self.extras.values()}
        found |= {compare.symbol(m): {"Kalshi": m.kalshi.tickers.get(m.kalshi.away),
                                      "Polymarket": m.polymarket.market,
                                      # whether the shown team is the Polymarket US market's YES
                                      "polymarket_is_yes": m.polymarket.long == m.kalshi.away} for m in self.matchups}
        self._instruments = (key, found)
        return found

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
        key, signer = common.kalshi_key(), polymarket_us.key()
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
        key, signer = common.kalshi_key(), polymarket_us.key()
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
        key, signer = common.kalshi_key(), polymarket_us.key()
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
            key = common.kalshi_key()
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
            for trade_id in kalshi_hedge.resting_trades(self.paper.fills):  # hedge orders left resting on Kalshi
                kalshi_hedge.watch(self, trade_id)
            try:
                from trading import outright
                outright.watch(self)  # outright orders left resting (it stops when none rests)
            except RuntimeError:
                pass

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
        # live fills' open positions: their markets' results, to mark them at (position_marks)
        open_live = {fill.get("ticker") or self.instruments().get(fill["symbol"], {}).get("Kalshi"): fill["symbol"]
                     for fill in self.paper.fills if fill.get("live") and fill["symbol"] not in self.results
                     and paper_trading.open_position(fill)}
        open_live.pop(None, None)
        tickers = sorted(set(held) | set(open_live))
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
        resulted = False
        for market in markets:
            ticker, result = market.get("ticker"), market.get("result")
            if ticker in open_live and market.get("status") in kalshi.FINISHED and result in ("yes", "no"):
                self.results[open_live[ticker]] = 1.0 if result == "yes" else 0.0
                resulted = True
            if ticker in held and market.get("status") in kalshi.FINISHED and result in ("yes", "no"):
                settlement = self.paper.settle(held[ticker], ticker, 1.0 if result == "yes" else 0.0)
                if settlement:
                    settled.append(settlement)
        if resulted and not settled:
            self.publish_paper()
        if settled:
            log.info("Settled the paper positions in %d finished markets", len(settled))
            try:
                await asyncio.to_thread(order_store.record_settlements, settled)
            except Exception:
                log.exception("Couldn't save the settlements")
            self.publish_paper()
