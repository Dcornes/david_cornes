"""Make the saved paper fills whole contracts, in the dev database.

Before matching traded whole contracts only, a fill took whatever size the book showed, and
Polymarket US shows part-contracts (12.37), so many fills in `trades`, `kalshi_trades` and
`polymarket_trades` have quantities like 2.11. This rounds them, keeping each order's total:

- Each order's fills, in the order they happened, get the whole contracts their running total
  adds: floor(total after the fill) - floor(total before it). A whole-contract order total (10)
  stays the same; a part-contract one (a cancelled order's 3.70) is rounded down (3).
- A fill left with 0 contracts is deleted, with its Kalshi and Polymarket legs.
- Gross P/L scales with the quantity. Kalshi leg fees scale too (they're a whole hundredth of a
  cent a contract). Polymarket leg fees are worked out again, to the cent: the market's fee rate
  is taken from its leg with the largest fee basis (quantity x price x (1 - price)).
- Net P/L is gross less the legs' fees, each leg's position is replayed (from the latest paper
  reset before it), and each order's `filled` becomes the sum of its fills.

Only the dev database (DATABASE_URL_DEV in backend/.env), never prod. Live fills are left alone.
Copies of the three tables and `orders` are kept first, as *_before_whole_contracts. From backend/
(stop the backend first: it would write its old part-contract totals back to `orders`):

    .venv/Scripts/python scripts/whole_contract_fills.py          # shows what would change
    .venv/Scripts/python scripts/whole_contract_fills.py --write  # changes it
"""

import argparse
import math
import os
import sys
from collections import defaultdict
from decimal import Decimal
from pathlib import Path

import psycopg
from dotenv import load_dotenv

BACKEND = Path(__file__).resolve().parents[1]
LEGS = {"Kalshi": "kalshi_trades", "Polymarket": "polymarket_trades"}
BACKUP = "_before_whole_contracts"
EPSILON = 1e-9


def dev_url() -> str:
    load_dotenv(BACKEND / ".env")
    dev = os.environ.get("DATABASE_URL_DEV", "").strip()
    prod = os.environ.get("DATABASE_URL_PROD", "").strip()
    if not dev:
        sys.exit("DATABASE_URL_DEV isn't set in backend/.env")
    if prod and dev == prod:
        sys.exit("DATABASE_URL_DEV is the prod database: stopping")
    return dev


def whole_quantities(trades: list[dict]) -> None:
    """Set each trade's "new" quantity: its order's running total, in whole contracts."""
    total: dict[int, float] = defaultdict(float)
    for trade in trades:  # oldest first
        before = total[trade["order"]]
        after = before + trade["quantity"]
        total[trade["order"]] = after
        trade["new"] = math.floor(after + EPSILON) - math.floor(before + EPSILON)


def fee_basis(leg: dict) -> float:
    return leg["quantity"] * leg["price"] * (1 - leg["price"])


def polymarket_rates(trades: list[dict]) -> dict[str, float]:
    """symbol -> Polymarket fee rate, from its leg whose cent-rounded fee is the most precise."""
    best: dict[str, dict] = {}
    for trade in trades:
        leg = trade["legs"].get("Polymarket")
        if leg and leg["fee"] is not None and fee_basis(leg) > 0:
            if trade["symbol"] not in best or fee_basis(leg) > fee_basis(best[trade["symbol"]]):
                best[trade["symbol"]] = leg
    return {symbol: leg["fee"] / fee_basis(leg) for symbol, leg in best.items()}


def new_fee(platform: str, leg: dict, ratio: float, new: int, rate: float | None) -> float | None:
    if leg["fee"] is None or new == leg["quantity"]:
        return leg["fee"]  # a fill that was already whole keeps its fee
    if platform == "Polymarket" and rate is not None:
        return round(round(rate * leg["price"] * (1 - leg["price"]) * new, 6), 2)
    return round(leg["fee"] * ratio, 6)


def plan(connection) -> tuple[list[dict], dict[int, int]]:
    """The paper trades with their new quantities, fees, P/L and positions, and each order's new filled."""
    rows = connection.execute(
        "SELECT trade_id, client_order_id, symbol, quantity, gross_pnl, traded_at FROM trades "
        "WHERE NOT live ORDER BY traded_at, trade_id").fetchall()
    trades = [{"id": r[0], "order": r[1], "symbol": r[2], "quantity": float(r[3]), "gross": float(r[4]),
               "at": r[5], "legs": {}} for r in rows]
    by_id = {trade["id"]: trade for trade in trades}
    for platform, table in LEGS.items():
        for trade_id, action, price, quantity, fee in connection.execute(
                f"SELECT trade_id, action, price, quantity, fee FROM {table} WHERE NOT live"):
            if trade_id in by_id:
                by_id[trade_id]["legs"][platform] = {
                    "action": action, "price": float(price), "quantity": float(quantity),
                    "fee": None if fee is None else float(fee)}
    resets = [r[0] for r in connection.execute("SELECT reset_at FROM trading_resets ORDER BY reset_at")]

    whole_quantities(trades)
    rates = polymarket_rates(trades)
    held: dict[tuple[str, str], int] = defaultdict(int)  # (platform, symbol) -> YES contracts
    reset = 0
    filled: dict[int, int] = defaultdict(int)
    for trade in trades:
        while reset < len(resets) and resets[reset] < trade["at"]:
            held.clear()  # a paper reset empties the accounts
            reset += 1
        new = trade["new"]
        filled[trade["order"]] += new
        if new == 0:
            continue
        ratio = new / trade["quantity"]
        trade["gross"] = round(trade["gross"] * ratio, 6)
        fees = 0.0
        for platform, leg in trade["legs"].items():
            leg["fee"] = new_fee(platform, leg, ratio, new, rates.get(trade["symbol"]))
            fees += leg["fee"] or 0.0
            key = (platform, trade["symbol"])
            held[key] += new if leg["action"] == "buy" else -new
            leg["position"] = held[key]
        trade["fees"] = round(fees, 6)
        trade["net"] = round(trade["gross"] - fees, 6)
    return trades, dict(filled)


def summary(connection, label: str) -> None:
    count, contracts, fees, net = connection.execute(
        "SELECT count(*), coalesce(sum(quantity), 0), coalesce(sum(fees), 0), coalesce(sum(net_pnl), 0) "
        "FROM trades WHERE NOT live").fetchone()
    print(f"{label}: {count} paper fills, {contracts} contracts, ${float(fees):,.2f} fees, ${float(net):,.2f} net")


def write(connection, trades: list[dict], filled: dict[int, int]) -> None:
    for table in ("trades", *LEGS.values(), "orders"):
        connection.execute(f"DROP TABLE IF EXISTS {table}{BACKUP}")
        connection.execute(f"CREATE TABLE {table}{BACKUP} AS TABLE {table}")
    gone = [t["id"] for t in trades if t["new"] == 0]
    for table in LEGS.values():
        connection.execute(f"DELETE FROM {table} WHERE trade_id = ANY(%s)", (gone,))
    connection.execute("DELETE FROM trades WHERE trade_id = ANY(%s)", (gone,))
    with connection.cursor() as cursor:
        kept = [t for t in trades if t["new"] > 0]
        cursor.executemany(
            "UPDATE trades SET quantity = %s, gross_pnl = %s, fees = %s, net_pnl = %s WHERE trade_id = %s",
            [(t["new"], t["gross"], t["fees"], t["net"], t["id"]) for t in kept])
        for platform, table in LEGS.items():
            cursor.executemany(
                f"UPDATE {table} SET quantity = %s, fee = %s, position = %s WHERE trade_id = %s",
                [(t["new"], t["legs"][platform]["fee"], t["legs"][platform]["position"], t["id"])
                 for t in kept if platform in t["legs"]])
        cursor.executemany("UPDATE orders SET filled = %s WHERE client_order_id = %s",
                           [(Decimal(n), order) for order, n in filled.items()])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="change the dev database (default: only show)")
    args = parser.parse_args()
    with psycopg.connect(dev_url()) as connection:
        trades, filled = plan(connection)
        changed = [t for t in trades if t["new"] != t["quantity"]]
        gone = [t for t in trades if t["new"] == 0]
        print(f"{len(changed)} fills change quantity, {len(gone)} of them to 0 (deleted); "
              f"{len(filled)} orders' filled recalculated")
        summary(connection, "Now  ")
        kept = [t for t in trades if t["new"] > 0]
        print(f"After: {len(kept)} paper fills, {sum(t['new'] for t in kept)} contracts, "
              f"${sum(t.get('fees', 0) for t in kept):,.2f} fees, ${sum(t.get('net', 0) for t in kept):,.2f} net")
        if not args.write:
            print("Nothing changed (run with --write to change the dev database)")
            return
        write(connection, trades, filled)
        connection.commit()
        summary(connection, "Saved")
        print(f"Copies of the tables before: trades{BACKUP}, kalshi_trades{BACKUP}, "
              f"polymarket_trades{BACKUP}, orders{BACKUP}")


if __name__ == "__main__":
    main()
