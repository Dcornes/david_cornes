"""The auto trader: trades a market's Kalshi − Polymarket spread by itself once it's far enough past
breakeven, instead of resting orders like the rest of the trading screen.

Each market has a rule (saved in auto_trading_rules, migration 0017): whether it's on, how many
contracts to trade, and the edge (cents) wanted beyond both platforms' fees. Breakeven is the two
legs' taker fees for a contract at each platform's mid (as on the price ladder's gold lines), so
with a 3¢ breakeven and a 2¢ edge it buys the spread once its ask is at −5¢ or lower, and sells it
once its bid is at +5¢ or higher.

When that happens (checked on every new price, see decide) it places a live order for the rule's
quantity at that −5¢ / +5¢ limit, which fills against the books at once as far as they reach and
sends both legs (app/live_orders.py, through the order sender's thread); whatever didn't fill is
cancelled at once, so nothing rests. Then that market waits for both platforms' answers before it
can trade again, and trades again straight away if the prices are still there.

It only trades live, with the trading screen's Live switch on, and each trade has to fit both
accounts' available balances ($1 a contract on each). It stops by itself (switched off, with the
reason shown) if live trading goes off, or if a leg doesn't fill in full, so it never keeps trading
on a broken hedge. It's off whenever the server starts.
"""

import logging
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from app import db, paper_trading

log = logging.getLogger(__name__)

BOOK = "Kalshi-Polymarket"
MAX_QUANTITY = 10_000
MAX_EDGE_CENTS = 50


@dataclass
class Rule:
    symbol: str
    enabled: bool = False
    quantity: int = 0  # contracts a trade
    edge_cents: float = 0.0  # wanted beyond breakeven
    # Not saved: what it last did or why it didn't, how many trades since the server started
    note: str | None = None
    trades: int = 0
    last_at: str | None = None


@dataclass
class AutoTrader:
    on: bool = False
    reason: str | None = None  # why it stopped by itself
    rules: dict[str, Rule] = field(default_factory=dict)
    pending: dict[str, int] = field(default_factory=dict)  # symbol -> its order waiting for the platforms
    unanswered: dict[int, int] = field(default_factory=dict)  # order id -> its fills not answered yet

    def state(self) -> dict:
        return {"on": self.on, "reason": self.reason,
                "rules": [asdict(r) | {"pending": r.symbol in self.pending} for r in self.rules.values()]}

    def stop(self, reason: str) -> None:
        if self.on:
            log.warning("Auto trader stopped: %s", reason)
        self.on, self.reason = False, reason

    def armed(self, symbol: str) -> Rule | None:
        """The market's rule, if it may trade now: the auto trader on, the rule on with a quantity,
        and nothing of it still waiting for the platforms."""
        rule = self.rules.get(symbol)
        if not self.on or rule is None or not rule.enabled or rule.quantity < 1 or symbol in self.pending:
            return None
        return rule

    def enabled_symbols(self) -> list[str]:
        return [r.symbol for r in self.rules.values() if r.enabled and r.quantity >= 1]


def breakeven(snapshot: dict, rates: dict[str, float | None]) -> float | None:
    """Both legs' taker fees for a contract at each platform's mid (dollars), or None without
    prices or fee rates."""
    quotes = paper_trading.platform_quotes(snapshot)
    total = 0.0
    for platform in ("Kalshi", "Polymarket"):
        q = quotes.get(platform) or {}
        bid, ask = q.get("bid"), q.get("ask")
        mid = (bid + ask) / 2 if bid is not None and ask is not None else (bid if bid is not None else ask)
        rate = rates.get(platform)
        if mid is None or rate is None or not 0 < mid < 1:
            return None
        per_contract = rate * mid * (1 - mid)
        if platform == "Kalshi":  # rounded up to a hundredth of a cent, as its fees are
            per_contract = math.ceil(per_contract * 10_000 - 1e-6) / 10_000
        total += per_contract
    return total


def decide(rule: Rule, snapshot: dict, depth: dict, rates: dict[str, float | None]) -> tuple[str, float] | None:
    """("buy" or "sell", the limit) if the K − P book is past breakeven plus the rule's edge now."""
    fee = breakeven(snapshot, rates)
    if fee is None:
        return None
    threshold = round(fee + rule.edge_cents / 100, 4)
    steps = paper_trading.book_steps(depth, BOOK)
    ask = steps["ask"][0][0] if steps["ask"] else None
    bid = steps["bid"][0][0] if steps["bid"] else None
    if ask is not None and ask <= -threshold + 1e-9:
        return "buy", -threshold
    if bid is not None and bid >= threshold - 1e-9:
        return "sell", threshold
    return None


def check_rule(quantity, edge_cents) -> tuple[int, float]:
    """A rule's quantity and edge, checked (raises ValueError)."""
    if quantity != int(quantity) or not 0 <= quantity <= MAX_QUANTITY:
        raise ValueError(f"quantity must be a whole number of contracts, 0 to {MAX_QUANTITY}")
    if not 0 <= edge_cents <= MAX_EDGE_CENTS:
        raise ValueError(f"the edge must be 0 to {MAX_EDGE_CENTS}¢")
    return int(quantity), round(float(edge_cents), 2)


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


# --- Saved rules (auto_trading_rules) ---

LOAD_RULES = "SELECT symbol, enabled, quantity, edge_cents FROM auto_trading_rules ORDER BY symbol"
SAVE_RULE = """
    INSERT INTO auto_trading_rules (symbol, enabled, quantity, edge_cents, updated_at)
    VALUES (%(symbol)s, %(enabled)s, %(quantity)s, %(edge_cents)s, now())
    ON CONFLICT (symbol) DO UPDATE
    SET enabled = EXCLUDED.enabled, quantity = EXCLUDED.quantity, edge_cents = EXCLUDED.edge_cents, updated_at = now()
"""


def stored() -> bool:
    return paper_trading.enabled() and db.engine() is not None


def load_rules() -> list[Rule]:
    if not stored():
        return []
    with db.pooled_connection() as connection:
        rows = connection.execute(LOAD_RULES).fetchall()
    return [Rule(symbol, bool(enabled), int(quantity), float(edge)) for symbol, enabled, quantity, edge in rows]


def save_rule(rule: Rule) -> None:
    if stored():
        with db.pooled_connection() as connection:
            connection.execute(SAVE_RULE, {"symbol": rule.symbol, "enabled": rule.enabled,
                                           "quantity": rule.quantity, "edge_cents": rule.edge_cents})
