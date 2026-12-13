"""The spread trading screen's orders and trades, saved to the database (tables from migration 0011)
and read back when the server starts (see load), so working orders, fills and the accounts carry on.

Every change to an order (placed, filled more, cancelled) is written to `orders`, keyed by its
client_order_id (from the client_order_ids sequence, see order_ids); each fill is a row in
`trades` (joined to its order on client_order_id) with its legs in `kalshi_trades` and
`polymarket_trades` (joined on trade_id). A live order's legs are written again once the platforms
answer (trading/live_orders.py), with their order and trade (fill) ids, what filled and at what price.
`live` is false for paper orders. Each order links to the settings it was placed under
(`strategy_id`, a row in `trading_strategies`; see record_strategy).

Only a local server writes them (paper trading is local only), and only with a database. Writes go
through one background thread in order, so a trade is never written before its order and the price
feeds never wait for the database; a failed write is logged and skipped.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import datetime

from psycopg.types.json import Jsonb

from app import db
from trading import paper_trading

log = logging.getLogger(__name__)

TABLES = {"Kalshi": ("kalshi_trades", "ticker"), "Polymarket": ("polymarket_trades", "token_id")}

_writer = ThreadPoolExecutor(max_workers=1, thread_name_prefix="order-store")

UPSERT_ORDER = """
    INSERT INTO orders (client_order_id, live, symbol, book, side, limit_price, quantity,
                        filled, status, reason, ticker, placed_at, arrival_price, clip_quantity, auto, delay_ms,
                        strategy_id, instrument_group, updated_at)
    VALUES (%(id)s, %(live)s, %(symbol)s, %(book)s, %(side)s, %(price)s,
            %(quantity)s, %(filled)s, %(status)s, %(reason)s, %(ticker)s, %(placed)s, %(arrival)s, %(clip)s, %(auto)s, %(delay_ms)s,
            %(strategy)s, %(group)s, now())
    ON CONFLICT (client_order_id) DO UPDATE
    SET filled = EXCLUDED.filled, status = EXCLUDED.status, reason = EXCLUDED.reason, updated_at = now()
"""

INSERT_TRADE = """
    INSERT INTO trades (trade_id, client_order_id, live, symbol, book, side, price, quantity, fees,
                        fees_known, gross_pnl, net_pnl, traded_at)
    VALUES (%(trade_id)s, %(client_order_id)s, %(live)s, %(symbol)s, %(book)s, %(side)s, %(price)s,
            %(quantity)s, %(fees)s, %(fees_known)s, %(gross_pnl)s, %(net_pnl)s, %(at)s)
    ON CONFLICT (trade_id) DO NOTHING
"""

LOAD_ORDERS = """
    SELECT client_order_id, symbol, book, side, limit_price, quantity, filled, status, placed_at,
           live, ticker, reason, arrival_price, clip_quantity, auto, delay_ms, strategy_id, instrument_group
    FROM orders
    WHERE status = 'open' OR client_order_id IN (
        SELECT client_order_id FROM orders WHERE status <> 'open' ORDER BY client_order_id DESC LIMIT %(keep)s)
    ORDER BY client_order_id
"""

LOAD_TRADES = """
    SELECT t.trade_id, t.client_order_id, t.live, t.symbol, t.book, t.side, t.price, t.quantity, t.fees,
           t.fees_known, t.gross_pnl, t.net_pnl, t.traded_at, o.limit_price, o.arrival_price, o.placed_at, o.auto,
           o.ticker, o.delay_ms
    FROM trades t JOIN orders o USING (client_order_id)
    WHERE t.live OR traded_at > coalesce((SELECT max(reset_at) FROM trading_resets), '-infinity')
    ORDER BY t.traded_at, t.trade_id
"""  # paper fills from before the latest reset of the paper accounts are left out

LOAD_TRADE = """
    SELECT t.trade_id, t.client_order_id, t.live, t.symbol, t.book, t.side, t.price, t.quantity, t.fees,
           t.fees_known, t.gross_pnl, t.net_pnl, t.traded_at, o.limit_price, o.arrival_price, o.placed_at, o.auto,
           o.ticker, o.delay_ms
    FROM trades t JOIN orders o USING (client_order_id)
    WHERE t.trade_id = %(id)s
"""

REVIEW_ORDERS = """
    SELECT client_order_id, symbol, book, side, limit_price, quantity, filled, status, placed_at,
           live, ticker, reason, arrival_price, clip_quantity, auto, delay_ms, strategy_id, instrument_group
    FROM orders
    WHERE live OR placed_at > coalesce((SELECT max(reset_at) FROM trading_resets), '-infinity')
    ORDER BY client_order_id
"""  # like LOAD_TRADES: paper orders from before the latest reset are left out

LATEST_STRATEGY = "SELECT id, settings, options FROM trading_strategies ORDER BY id DESC LIMIT 1"
ADD_STRATEGY = "INSERT INTO trading_strategies (settings, options) VALUES (%(settings)s, %(options)s) RETURNING id"
LOAD_STRATEGIES = """
    SELECT id, settings, options, created_at FROM trading_strategies
    WHERE %(id)s::int IS NULL OR id = %(id)s ORDER BY id DESC
"""

# The settings in force now (a trading_strategies row): new orders are saved with it. None: not
# known (no database, or not recorded yet).
strategy_id: int | None = None
# Each market's instrument group (auto_trader.INSTRUMENT_GROUPS), as the auto trader picks its markets:
# new orders are saved with theirs (orders.instrument_group).
groups: dict[str, str | None] = {}

RECORD_RESET = "INSERT INTO trading_resets DEFAULT VALUES"
RECORD_ADJUSTMENT = "INSERT INTO trading_adjustments (platform, amount) VALUES (%(platform)s, %(amount)s)"
LOAD_ADJUSTMENTS = """
    SELECT platform, amount FROM trading_adjustments
    WHERE adjusted_at > coalesce((SELECT max(reset_at) FROM trading_resets), '-infinity')
    ORDER BY adjusted_at, id
"""  # money added to or taken from the paper accounts since their latest reset
RECORD_SETTLEMENT = """
    INSERT INTO trading_settlements (symbol, ticker, value, settled_at)
    VALUES (%(symbol)s, %(ticker)s, %(value)s, %(at)s)
"""
LOAD_SETTLEMENTS = """
    SELECT symbol, ticker, value, settled_at FROM trading_settlements
    WHERE settled_at > coalesce((SELECT max(reset_at) FROM trading_resets), '-infinity')
    ORDER BY settled_at, id
"""  # finished markets the paper accounts were paid out on since their latest reset


def record_adjustment(platform: str, amount: float) -> None:
    """Note money added to (or taken from) a paper account (see load)."""
    if enabled():
        with db.pooled_connection() as connection:
            connection.execute(RECORD_ADJUSTMENT, {"platform": platform, "amount": amount})


def record_settlements(settlements: list[dict]) -> None:
    """Note finished markets' paper positions closed at their results (see load_settlements)."""
    if enabled() and settlements:
        with db.pooled_connection() as connection:
            for settlement in settlements:
                connection.execute(RECORD_SETTLEMENT, {k: settlement[k] for k in ("symbol", "ticker", "value", "at")})


def load_settlements() -> list[dict] | None:
    """The settlements since the paper accounts' latest reset, oldest first (see
    PaperTrader.restore); None without a database."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        return [{"symbol": symbol, "ticker": ticker, "value": float(value), "at": iso(at)}
                for symbol, ticker, value, at in connection.execute(LOAD_SETTLEMENTS).fetchall()]


def record_strategy(settings: dict, options: dict) -> int | None:
    """The settings in force now (the auto trader tab's and the settings tab's): the latest
    trading_strategies row if it's the same, or a new one; and new orders are saved with it from now
    on. None without a database. Raises if the database fails."""
    global strategy_id
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        latest = connection.execute(LATEST_STRATEGY).fetchone()
        if latest and latest[1] == settings and latest[2] == options:
            found = latest[0]
        else:
            found = connection.execute(ADD_STRATEGY, {"settings": Jsonb(settings), "options": Jsonb(options)}).fetchone()[0]
    strategy_id = found
    return found


def strategies(strategy: int | None = None) -> list[dict] | None:
    """Every recorded set of settings, newest first (or only `strategy`'s). None without a database."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        rows = connection.execute(LOAD_STRATEGIES, {"id": strategy}).fetchall()
    return [{"id": i, "settings": settings, "options": options, "created_at": iso(at)} for i, settings, options, at in rows]


def record_reset() -> None:
    """Note that the paper accounts were reset now (see load)."""
    if enabled():
        with db.pooled_connection() as connection:
            connection.execute(RECORD_RESET)


def insert_leg(platform: str) -> str:
    """A leg's row; written again (updated) when a live leg's platform answers."""
    table, instrument = TABLES[platform]
    return f"""
        INSERT INTO {table} (trade_id, client_order_id, live, {instrument}, exchange_order_id,
                             exchange_trade_ids, status, message, action, limit_price, price, quantity,
                             fee, best_price, best_quantity, position, latency_ms, market_hedge, traded_at)
        VALUES (%(trade_id)s, %(client_order_id)s, %(live)s, %(instrument)s, %(exchange_order_id)s,
                %(exchange_trade_ids)s, %(status)s, %(message)s, %(action)s, %(limit_price)s, %(price)s,
                %(quantity)s, %(fee)s, %(best_price)s, %(best_quantity)s, %(position)s, %(latency_ms)s,
                %(market_hedge)s, %(at)s)
        ON CONFLICT (trade_id) DO UPDATE
        SET exchange_order_id = EXCLUDED.exchange_order_id, exchange_trade_ids = EXCLUDED.exchange_trade_ids,
            status = EXCLUDED.status, message = EXCLUDED.message, limit_price = EXCLUDED.limit_price,
            price = EXCLUDED.price, quantity = EXCLUDED.quantity, fee = EXCLUDED.fee,
            position = EXCLUDED.position, latency_ms = EXCLUDED.latency_ms, market_hedge = EXCLUDED.market_hedge
    """


def load_legs(platform: str) -> str:
    table, _ = TABLES[platform]
    return f"""
        SELECT trade_id, action, price, quantity, fee, status, message, limit_price, exchange_order_id,
               exchange_trade_ids, best_price, best_quantity, position, latency_ms, market_hedge
        FROM {table}
    """


def enabled() -> bool:
    return paper_trading.enabled() and db.engine() is not None


ID_BLOCK = 100  # client order ids taken from the database at a time, kept ready in memory
ID_LOW = 40  # fewer ready than this: take another block in the background
_ids: list[int] = []
_ids_lock = threading.Lock()


def next_order_ids(count: int) -> list[int] | None:
    """The next `count` client order ids from the database, which remembers the last one across
    restarts (in one round trip); None without a database. Raises if the database fails."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        rows = connection.execute("SELECT nextval('client_order_ids') FROM generate_series(1, %s)", (count,)).fetchall()
    return [row[0] for row in rows]


def order_ids(count: int) -> list[int | None]:
    """Client order ids for `count` new orders: from a block taken from the database ahead of time,
    so placing an order doesn't wait on it (Neon is ~100 ms a round trip away, more if it's asleep).
    Ids the server never used (it stopped) are skipped, which is fine: they only have to be new.
    Nones without a database (the server then counts from 1 itself). Raises if the database fails."""
    with _ids_lock:
        if len(_ids) < count:
            more = next_order_ids(count - len(_ids) + ID_BLOCK)
            if more is None:
                return [None] * count
            _ids.extend(more)
        taken = _ids[:count]
        del _ids[:count]
        low = len(_ids) < ID_LOW
    if low:
        _writer.submit(_top_up)
    return taken


def _top_up() -> None:
    """Take another block of ids, in the background, while there are few left."""
    try:
        with _ids_lock:
            if len(_ids) < ID_LOW and (more := next_order_ids(ID_BLOCK)):
                _ids.extend(more)
    except Exception:  # the next order will try again (and say so if it can't)
        log.exception("Couldn't take more client order ids")


def warm_order_ids() -> None:
    """Have ids ready before the first order (at start, after reading back the saved orders)."""
    if enabled():
        _writer.submit(_top_up)


def rows(orders: list[paper_trading.Order], fills: list[dict], instruments: dict[str, dict[str, str | None]]) -> tuple:
    """What to write, copied now (the orders keep changing): order rows, trade rows, and
    (platform, leg row) pairs. `instruments` is symbol -> platform -> its market (ticker, token)."""
    for o in orders:
        if o.strategy is None:  # placed now: under the settings in force (kept on the order from then on)
            o.strategy = strategy_id
        if o.group is None:
            o.group = groups.get(o.symbol)
    order_rows = [dict(vars(o)) for o in orders]
    trade_rows, leg_rows = [], []
    for fill in fills:
        live = bool(fill.get("live"))
        trade_rows.append({**fill, "live": live})
        for leg in fill["legs"]:
            leg_rows.append((leg["platform"], {
                "trade_id": fill["trade_id"], "client_order_id": fill["client_order_id"], "live": live,
                "instrument": instruments.get(fill["symbol"], {}).get(leg["platform"]),
                # The platform's ids from its order and fill replies: none for paper trades.
                "exchange_order_id": leg.get("exchange_order_id"), "exchange_trade_ids": leg.get("exchange_trade_ids"),
                "status": leg.get("status", "paper"), "message": leg.get("message"),
                "action": leg["action"], "limit_price": leg.get("limit_price"), "price": leg["price"],
                "quantity": leg.get("quantity", fill["quantity"]), "fee": leg["fee"],
                "best_price": leg.get("best_price"), "best_quantity": leg.get("best_quantity"),
                "position": leg.get("position"), "latency_ms": leg.get("latency_ms"),
                # the market hedge sent, and any hedges recorded by hand (under "manual")
                "market_hedge": Jsonb(hedges) if (hedges := hedge_json(leg)) else None, "at": fill["at"],
            }))
    return order_rows, trade_rows, leg_rows


def hedge_json(leg: dict) -> dict | None:
    """What a leg's market_hedge column keeps: its market hedge, the hedges recorded by hand
    (paper_trading.record_hedge) under "manual", and the hedge order sent to Kalshi from the Trades
    tab (kalshi_hedge) under "kalshi_order"."""
    value = dict(leg.get("market_hedge") or {})
    if leg.get("kalshi_order"):
        value["kalshi_order"] = leg["kalshi_order"]
    if leg.get("manual_hedges"):
        value["manual"] = leg["manual_hedges"]
        if leg.get("hand_base"):
            value["manual_base"] = leg["hand_base"]
    return value or None


def write(order_rows: list[dict], trade_rows: list[dict], leg_rows: list[tuple[str, dict]]) -> None:
    try:
        with db.pooled_connection() as connection, connection.cursor() as cursor:
            if order_rows:
                cursor.executemany(UPSERT_ORDER, order_rows)
            if trade_rows:
                cursor.executemany(INSERT_TRADE, trade_rows)
            for platform, row in leg_rows:
                cursor.execute(insert_leg(platform), row)
    except Exception:  # the trading screen goes on without its record
        log.exception("Couldn't save %d orders and %d trades", len(order_rows), len(trade_rows))


def save(orders: list[paper_trading.Order], fills: list[dict] = (),
         instruments: dict[str, dict[str, str | None]] | None = None) -> None:
    """Save orders as they are now, and new fills (or live fills' answered legs), in the background
    (if there's a database)."""
    if (orders or fills) and enabled():
        _writer.submit(write, *rows(list(orders), list(fills), instruments or {}))


def number(value) -> float | None:
    return None if value is None else float(value)


def iso(value) -> str:
    return value.isoformat() if isinstance(value, datetime) else str(value)


def to_order(row: tuple) -> paper_trading.Order:
    order_id, symbol, book, side, price, quantity, filled, status, placed, live, ticker, reason, *rest = row
    arrival = rest[0] if rest else None
    clip = rest[1] if len(rest) > 1 else None
    order = paper_trading.Order(order_id, symbol, book, side, float(price), float(quantity), float(filled),
                                status, iso(placed), bool(live), ticker, reason, number(arrival), number(clip))
    order.auto = bool(rest[2]) if len(rest) > 2 else False
    order.delay_ms = int(rest[3]) if len(rest) > 3 and rest[3] is not None else None
    order.strategy = int(rest[4]) if len(rest) > 4 and rest[4] is not None else None
    order.group = rest[5] if len(rest) > 5 else None
    return order


def to_leg(platform: str, row: tuple) -> dict:
    _, action, price, quantity, fee, status, message, limit_price, order_id, trade_ids, best, best_quantity, position, *rest = row
    latency = rest[0] if rest else None
    market_hedge = rest[1] if len(rest) > 1 else None
    leg = {"platform": platform, "action": action, "price": float(price), "status": status,
           "best_price": number(best), "best_quantity": number(best_quantity), "fee": number(fee),
           "position": number(position)}
    if status != "paper":  # a live leg: what was sent and what the platform said
        leg |= {"quantity": float(quantity), "limit_price": number(limit_price), "exchange_order_id": order_id,
                "exchange_trade_ids": list(trade_ids) if trade_ids else None, "message": message}
        if latency is not None:
            leg["latency_ms"] = int(latency)
        if market_hedge:
            market_hedge = dict(market_hedge)
            if manual := market_hedge.pop("manual", None):
                leg["manual_hedges"] = manual
            if base := market_hedge.pop("manual_base", None):
                leg["hand_base"] = base
            if order := market_hedge.pop("kalshi_order", None):
                leg["kalshi_order"] = order
            if market_hedge:
                leg["market_hedge"] = market_hedge
    return leg


def to_fill(row: tuple, legs: dict[str, list[dict]]) -> dict:
    trade_id, order_id, live, symbol, book, side, price, quantity, fees, fees_known, gross, net, at, *order_row = row
    # the fill's order: its limit, arrival price, when placed, whether the auto trader placed it, its
    # market, and how long the page held it back first (simulated latency)
    limit, arrival, placed, auto, ticker, delay = (order_row + [None] * 6)[:6]
    order = {platform: i for i, platform in enumerate(paper_trading.BOOKS.get(book, ()))}
    return {"order_id": order_id, "client_order_id": order_id, "trade_id": trade_id, "live": bool(live),
            "symbol": symbol, "book": book, "side": side, "price": float(price), "quantity": float(quantity),
            "limit": number(limit), "arrival": number(arrival), "placed": iso(placed) if placed else None, "auto": bool(auto),
            "delay_ms": None if delay is None else int(delay), "ticker": ticker, "legs": sorted(legs.get(trade_id, []), key=lambda leg: order.get(leg["platform"], 9)),
            "fees": float(fees), "fees_known": bool(fees_known), "gross_pnl": float(gross), "net_pnl": float(net),
            "at": iso(at)}


def load(keep: int = paper_trading.MAX_ORDERS) -> tuple[list[paper_trading.Order], list[dict], list[dict]] | None:
    """The saved orders (every open one, and the latest `keep` finished), every fill with its
    legs, oldest first, and the paper accounts' adjustments since their last reset; None without a
    database. Raises if the database fails."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        orders = [to_order(row) for row in connection.execute(LOAD_ORDERS, {"keep": keep}).fetchall()]
        legs: dict[str, list[dict]] = {}
        for platform in TABLES:
            for row in connection.execute(load_legs(platform)).fetchall():
                legs.setdefault(row[0], []).append(to_leg(platform, row))
        fills = [to_fill(row, legs) for row in connection.execute(LOAD_TRADES).fetchall()]
        adjustments = [{"platform": platform, "amount": float(amount)}
                       for platform, amount in connection.execute(LOAD_ADJUSTMENTS).fetchall()]
    return orders, fills, adjustments


def load_fill(trade_id: str) -> dict | None:
    """One saved fill with its legs (as recorded, not actual()), or None if there's none."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        legs: dict[str, list[dict]] = {}
        for platform in TABLES:
            for row in connection.execute(load_legs(platform) + " WHERE trade_id = %(id)s", {"id": trade_id}).fetchall():
                legs.setdefault(row[0], []).append(to_leg(platform, row))
        row = connection.execute(LOAD_TRADE, {"id": trade_id}).fetchone()
    return to_fill(row, legs) if row else None


def review() -> dict | None:
    """Every order and fill since the paper accounts' last reset (and every live one), for the
    trading screen's review charts: the screen itself keeps only the latest (MAX_ORDERS, MAX_FILLS).
    Fills come with their legs. None without a database. Raises if the database fails."""
    if not enabled():
        return None
    with db.pooled_connection() as connection:
        orders = [asdict(to_order(row)) for row in connection.execute(REVIEW_ORDERS).fetchall()]
        legs: dict[str, list[dict]] = {}
        for platform in TABLES:
            for row in connection.execute(load_legs(platform)).fetchall():
                legs.setdefault(row[0], []).append(to_leg(platform, row))
        fills = [paper_trading.actual(to_fill(row, legs)) for row in connection.execute(LOAD_TRADES).fetchall()]
    return {"orders": orders, "fills": fills}  # live fills: what really filled
