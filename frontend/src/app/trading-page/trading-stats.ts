import { MarketSnapshot } from '../shared/markets/market-stream';
import { OpenMark, PaperFill, PositionMark, Settlement } from '../predictions-page/paper';

/** A moment's prices (dollars): time (ms), Kalshi's mid price, Polymarket's, then each one's bid and ask. */
export type PricePoint = [
  t: number,
  kalshi: number,
  polymarket: number,
  kalshiBid?: number | null,
  kalshiAsk?: number | null,
  polymarketBid?: number | null,
  polymarketAsk?: number | null,
];

export interface Candle {
  t: number; // the period's start (ms)
  open: number;
  high: number;
  low: number;
  close: number;
}

/** A platform's mid price in a snapshot (halfway between its bid and ask), or null without both. */
export function mid(snapshot: MarketSnapshot | undefined, platform: string): number | null {
  const quote = snapshot?.exchanges.find((q) => q.exchange === platform);
  if (quote?.bid == null || quote?.ask == null) {
    return null;
  }
  return Math.round(((Number(quote.bid) + Number(quote.ask)) / 2) * 1e6) / 1e6;
}

/**
 * Candles of a spread, one per `period` ms, from price points in time order: Kalshi minus
 * Polymarket (`kalshiFirst`), or the mirror.
 */
export function candles(points: PricePoint[], period: number, kalshiFirst: boolean): Candle[] {
  return candlesOf(points, period, ([, k, p]) => (kalshiFirst ? k - p : p - k));
}

/** Candles of any value read from the points (skipping points it's null for), one per `period` ms. */
export function candlesOf(points: PricePoint[], period: number, read: (p: PricePoint) => number | null | undefined): Candle[] {
  const out: Candle[] = [];
  for (const point of points) {
    const raw = read(point);
    if (raw == null) {
      continue;
    }
    const t = point[0];
    const value = Math.round(raw * 1e6) / 1e6;
    const start = Math.floor(t / period) * period;
    const last = out[out.length - 1];
    if (last && last.t === start) {
      last.high = Math.max(last.high, value);
      last.low = Math.min(last.low, value);
      last.close = value;
    } else {
      out.push({ t: start, open: value, high: value, low: value, close: value });
    }
  }
  return out;
}

export interface ExchangePnl {
  /** P/L before fees: cash in and out plus what the contracts bought and sold would sell for now. */
  gross: number;
  fees: number;
  net: number;
  /** Contracts held with no price now (e.g. settled, or not streaming): valued at what they cost. */
  unpriced: string[];
}

/**
 * Each platform's P/L from a set of fills. Per contract, every leg's cash (buying YES pays its
 * price, selling YES brings it in; selling YES you don't hold is the same as buying NO at 1 − the
 * price) plus the contracts left over at what selling them now would bring in: YES at the bid,
 * short YES (NO) at the ask. A contract with some left over and no price now is valued at what
 * it cost (it adds nothing either way), and listed in `unpriced`.
 */
/**
 * The contracts a fill's leg really traded: a live leg the platform answered, what it filled (none if
 * it failed or didn't fill); otherwise the fill's. The server already cuts an answered live fill to
 * what both legs filled (its P/L too); this keeps a one-sided leg's contracts in the positions.
 */
export function legQuantity(fill: PaperFill, leg: PaperFill['legs'][number]): number {
  return fill.live && leg.status && leg.status !== 'paper' && leg.status !== 'sending' ? (leg.quantity ?? 0) : fill.quantity;
}

export function exchangePnl(fills: PaperFill[], snapshots: Map<string, MarketSnapshot>, platforms: string[]): Record<string, ExchangePnl> {
  const result: Record<string, ExchangePnl> = {};
  for (const platform of platforms) {
    const bySymbol = new Map<string, { cash: number; held: number }>();
    let fees = 0;
    for (const fill of fills) {
      for (const leg of fill.legs.filter((l) => l.platform === platform)) {
        const entry = bySymbol.get(fill.symbol) ?? { cash: 0, held: 0 };
        const sign = leg.action === 'buy' ? 1 : -1;
        entry.cash -= sign * leg.price * legQuantity(fill, leg);
        entry.held += sign * legQuantity(fill, leg);
        bySymbol.set(fill.symbol, entry);
        fees += leg.fee ?? 0;
      }
    }
    let gross = 0;
    const unpriced: string[] = [];
    for (const [symbol, { cash, held }] of bySymbol) {
      if (Math.abs(held) < 1e-9) {
        gross += cash;
        continue;
      }
      const quote = snapshots.get(symbol)?.exchanges.find((q) => q.exchange === platform);
      const price = held > 0 ? quote?.bid : quote?.ask;
      if (price == null) {
        unpriced.push(symbol);
      } else {
        gross += cash + held * Number(price);
      }
    }
    result[platform] = { gross, fees, net: gross - fees, unpriced };
  }
  return result;
}

/**
 * Total P/L with hedges counted as locked: per contract, the cash of every leg on every platform,
 * plus only what isn't hedged (what's held across the platforms together: long on one and short
 * the same on the other pays the same either way it settles) at what selling it now would bring
 * in. So it only moves while something is actually open. A contract with some left unhedged and
 * no price now is left out (valued at its cost) and listed in `unpriced`. Assumes both platforms
 * settle the contract the same way.
 */
export function lockedPnl(fills: PaperFill[], snapshots: Map<string, MarketSnapshot>, platforms: string[]): { gross: number; fees: number; net: number; unpriced: string[] } {
  const bySymbol = new Map<string, { cash: number; held: Record<string, number> }>();
  let fees = 0;
  for (const fill of fills) {
    for (const leg of fill.legs.filter((l) => platforms.includes(l.platform))) {
      const entry = bySymbol.get(fill.symbol) ?? { cash: 0, held: {} };
      const sign = leg.action === 'buy' ? 1 : -1;
      entry.cash -= sign * leg.price * legQuantity(fill, leg);
      entry.held[leg.platform] = (entry.held[leg.platform] ?? 0) + sign * legQuantity(fill, leg);
      bySymbol.set(fill.symbol, entry);
      fees += leg.fee ?? 0;
    }
  }
  let gross = 0;
  const unpriced: string[] = [];
  for (const [symbol, { cash, held }] of bySymbol) {
    const open = Object.values(held).reduce((sum, h) => sum + h, 0); // YES held across platforms together
    if (Math.abs(open) < 1e-9) {
      gross += cash;
      continue;
    }
    // what's left unhedged sits on the platform holding the most that way: mark it there
    const [platform] = Object.entries(held).sort(([, a], [, b]) => Math.sign(open) * (b - a))[0];
    const quote = snapshots.get(symbol)?.exchanges.find((q) => q.exchange === platform);
    const price = open > 0 ? quote?.bid : quote?.ask;
    if (price == null) {
      unpriced.push(symbol);
    } else {
      gross += cash + open * Number(price);
    }
  }
  return { gross, fees, net: gross - fees, unpriced };
}

/** The contracts a fill's leg really filled, to find the open ones: a live leg's once answered (none if it failed or
 * didn't fill; all of them while it's sending), a paper leg's own count, or the fill's. */
function legFilled(fill: PaperFill, leg: PaperFill['legs'][number]): number {
  const status = leg.status;
  if (!status || status === 'paper') {
    return leg.quantity ?? fill.quantity;
  }
  if (status === 'sending') {
    return fill.quantity;
  }
  return ['filled', 'partial'].includes(status) ? (leg.quantity ?? 0) : 0;
}

/**
 * A fill with its open position in its P/L: the contracts a leg filled beyond the trade's hedged ones (say sold 3 on
 * Polymarket, nothing on Kalshi) marked at what closing them would bring now, on that leg's own platform: the bid
 * for contracts held long, the ask for ones held short. Once the market settled, its result (1 or 0) instead; off
 * show, the last price the server saw. The hedged contracts keep their locked P/L. A fill with nothing open comes
 * back as it is. Open contracts with no price at all are left out of the P/L and marked price null.
 */
export function markFill(fill: PaperFill, snapshots: Map<string, MarketSnapshot>, marks?: Record<string, PositionMark>,
  results?: Map<string, number>): PaperFill {
  if (fill.settlement) {
    return fill;
  }
  const open: OpenMark[] = [];
  let pnl = 0;
  for (const leg of fill.legs) {
    const contracts = Math.round((legFilled(fill, leg) - fill.quantity) * 1e6) / 1e6;
    if (contracts <= 1e-9) {
      continue;
    }
    const long = leg.action === 'buy';
    const mark = marks?.[fill.symbol];
    const result = (fill.live ? undefined : results?.get(fill.symbol)) ?? mark?.result ?? null; // paper settlements are the paper accounts'
    const live = quoteOf(snapshots.get(fill.symbol), leg.platform);
    const now = long ? live.bid : live.ask;
    const last = mark?.quotes?.[leg.platform]?.[long ? 'bid' : 'ask'] ?? null;
    const [price, source]: [number | null, OpenMark['source']] = result != null ? [result, 'result']
      : now != null ? [now, long ? 'bid' : 'ask'] : last != null ? [last, 'last'] : [null, null];
    open.push({ platform: leg.platform, action: leg.action, contracts, price, source });
    if (price != null) {
      pnl += contracts * (long ? price - leg.price : leg.price - price);
    }
  }
  if (!open.length) {
    return fill;
  }
  pnl = Math.round(pnl * 1e6) / 1e6;
  return { ...fill, gross_pnl: fill.gross_pnl + pnl, net_pnl: fill.net_pnl + pnl, open_pnl: pnl, realized_net_pnl: fill.net_pnl, open_marks: open };
}

/** Paper fills' markets that settled after them, at their result: symbol -> what a YES paid. */
export function settledResults(settlements: Settlement[] | undefined): Map<string, number> {
  return new Map((settlements ?? []).map((s) => [s.symbol, s.value]));
}

/** Whether a time (ISO) is today, in the browser's time zone. */
export function isToday(iso: string, now = new Date()): boolean {
  const day = new Date(iso);
  return day.getFullYear() === now.getFullYear() && day.getMonth() === now.getMonth() && day.getDate() === now.getDate();
}

/** Money each platform holds back for working orders: $1 a contract left to fill, on both platforms
 * (each fill buys or sells a contract on each, which costs at most $1). */
export function reserved(orders: WorkingOrder[], platforms: string[]): Record<string, number> {
  const left = orders.reduce((sum, o) => sum + held(o), 0);
  return Object.fromEntries(platforms.map((p) => [p, left]));
}

type WorkingOrder = { status: string; quantity: number; filled: number; clip?: number | null; waiting?: boolean };

/** How much of an order is working now: all that's left, or for a reload order, what's left of the
 * clip working (none while a live clip waits for its legs). Like the server's Order.working. */
export function working(order: WorkingOrder): number {
  const left = order.quantity - order.filled;
  if (order.status !== 'open' || left <= 1e-9) {
    return 0;
  }
  if (!order.clip) {
    return left;
  }
  if (order.waiting) {
    return 0;
  }
  const done = order.filled - order.clip * Math.floor((order.filled + 1e-9) / order.clip);
  return Math.round(Math.min(left, order.clip - done) * 1e6) / 1e6;
}

/** What an open order holds of each account ($1 a contract): what's working, or for a live reload
 * order waiting for its legs, the next clip about to go up. */
function held(order: WorkingOrder): number {
  if (order.status !== 'open') {
    return 0;
  }
  const left = Math.max(0, order.quantity - order.filled);
  return order.clip && order.waiting ? Math.min(left, order.clip) : working(order);
}

/** A side and limit on the Kalshi − Polymarket book: what an order on either book amounts to there
 * (the books are mirrors: buying Polymarket − Kalshi at x is selling Kalshi − Polymarket at −x). */
export function asKalshiFirst(order: { book: string; side: 'buy' | 'sell'; price: number }): { side: 'buy' | 'sell'; price: number } {
  if (order.book === 'Kalshi-Polymarket') {
    return { side: order.side, price: order.price };
  }
  return { side: order.side === 'buy' ? 'sell' : 'buy', price: Math.round(-order.price * 1e6) / 1e6 };
}

/** A platform's estimated taker fee for a contract at `price` (Kalshi's rounded up to a hundredth
 * of a cent, as the server does). */
export function legFee(platform: string, price: number, rate: number | null | undefined): number | null {
  if (rate == null || !(price > 0 && price < 1)) {
    return null;
  }
  const fee = rate * price * (1 - price);
  return platform === 'Kalshi' ? Math.ceil(fee * 10_000 - 1e-6) / 10_000 : fee;
}

export interface Quote {
  bid: number | null;
  ask: number | null;
}

export function quoteOf(snapshot: MarketSnapshot | undefined, platform: string): Quote {
  const q = snapshot?.exchanges.find((e) => e.exchange === platform);
  return { bid: q?.bid == null ? null : Number(q.bid), ask: q?.ask == null ? null : Number(q.ask) };
}

export interface Estimate {
  gross: number; // dollars, for all the contracts
  fees: number | null;
  net: number | null;
}

/**
 * What a Kalshi − Polymarket order would make if it filled at its limit, for `quantity` contracts.
 * The legs cancel out at settlement, so the gross is the limit itself: a buy at −3¢ makes 3¢ a
 * contract, a sell at +3¢ makes 3¢. Fees are estimated at today's prices: a buy takes Kalshi's ask
 * and sells Polymarket at that minus the limit; a sell takes Kalshi's bid and buys Polymarket at
 * that minus the limit.
 */
export function estimate(side: 'buy' | 'sell', price: number, quantity: number, kalshi: Quote, rates: Record<string, number | null> | undefined): Estimate {
  const gross = (side === 'buy' ? -price : price) * quantity;
  const k = side === 'buy' ? kalshi.ask : kalshi.bid;
  const kFee = k == null ? null : legFee('Kalshi', k, rates?.['Kalshi']);
  const pFee = k == null ? null : legFee('Polymarket', k - price, rates?.['Polymarket']);
  const fees = kFee == null || pFee == null ? null : (kFee + pFee) * quantity;
  return { gross, fees, net: fees == null ? null : gross - fees };
}

/** Both legs' fees for a contract at today's mid prices: where the Kalshi − Polymarket book breaks
 * even after fees (buy below −this, sell above +this). Null without prices or rates. */
export function breakevenFee(kalshi: Quote, polymarket: Quote, rates: Record<string, number | null> | undefined): number | null {
  const mid = (q: Quote) => (q.bid != null && q.ask != null ? (q.bid + q.ask) / 2 : (q.bid ?? q.ask));
  const k = mid(kalshi);
  const p = mid(polymarket);
  if (k == null || p == null) {
    return null;
  }
  const kFee = legFee('Kalshi', k, rates?.['Kalshi']);
  const pFee = legFee('Polymarket', p, rates?.['Polymarket']);
  return kFee == null || pFee == null ? null : kFee + pFee;
}

/**
 * The fills with each settled market's holdings closed at its result, as if sold there: per
 * settlement, what each platform held of the contract from these fills up to then becomes a
 * fee-free fill at the settlement's value (marked `settlement`), so cash, P/L and money tied up
 * come out as paid. Oldest first.
 */
export function withSettlements(fills: PaperFill[], settlements: Settlement[] | undefined): PaperFill[] {
  if (!settlements?.length) {
    return fills;
  }
  const ordered = [...fills].sort((a, b) => a.at.localeCompare(b.at));
  const pending = [...settlements].sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  const held = new Map<string, Record<string, number>>(); // symbol -> platform -> YES held
  const out: PaperFill[] = [];
  const settle = (s: Settlement) => {
    for (const [platform, contracts] of Object.entries(held.get(s.symbol) ?? {})) {
      if (Math.abs(contracts) > 1e-9) {
        out.push({
          order_id: 0, live: false, symbol: s.symbol, book: 'Kalshi-Polymarket', side: contracts > 0 ? 'sell' : 'buy',
          price: s.value, quantity: Math.abs(contracts), fees: 0, fees_known: true, gross_pnl: 0, net_pnl: 0, total_pnl: 0,
          at: s.at, settlement: true, legs: [{ platform, action: contracts > 0 ? 'sell' : 'buy', price: s.value, fee: 0 }],
        });
      }
    }
    held.delete(s.symbol);
  };
  for (const fill of ordered) {
    while (pending.length && Date.parse(pending[0].at) < Date.parse(fill.at)) {
      settle(pending.shift()!);
    }
    out.push(fill);
    const entry = held.get(fill.symbol) ?? {};
    for (const leg of fill.legs) {
      entry[leg.platform] = (entry[leg.platform] ?? 0) + (leg.action === 'buy' ? 1 : -1) * legQuantity(fill, leg);
    }
    held.set(fill.symbol, entry);
  }
  pending.forEach(settle);
  return out;
}

/**
 * Money each platform has tied up in filled contracts that haven't settled yet, from the fills:
 * what was paid for the contracts still held (YES at its price, NO, i.e. YES sold short, at 1 − its
 * price), at their average cost. Closing part of a position frees that share of its cost.
 * `holds`, if given, says which contracts a platform really still holds (the fills may be only
 * the latest few, missing how a position was opened or that it was closed): only those count.
 */
export function unsettled(fills: PaperFill[], platforms: string[], holds?: (platform: string, symbol: string) => boolean): Record<string, number> {
  const result: Record<string, number> = {};
  for (const platform of platforms) {
    const bySymbol = new Map<string, { held: number; cost: number }>();
    for (const fill of fills) {
      for (const leg of fill.legs.filter((l) => l.platform === platform)) {
        const entry = bySymbol.get(fill.symbol) ?? { held: 0, cost: 0 };
        const change = (leg.action === 'buy' ? 1 : -1) * legQuantity(fill, leg);
        const perContract = change > 0 ? leg.price : 1 - leg.price; // YES bought, or NO bought
        if (entry.held === 0 || Math.sign(entry.held) === Math.sign(change)) {
          entry.cost += Math.abs(change) * perContract; // opening or adding
          entry.held += change;
        } else {
          const closing = Math.min(Math.abs(change), Math.abs(entry.held));
          entry.cost -= entry.cost * (closing / Math.abs(entry.held)); // free its share of the cost
          entry.held += Math.sign(change) * closing;
          const opening = Math.abs(change) - closing; // past flat: a new position the other way
          if (opening > 1e-9) {
            entry.cost = opening * perContract;
            entry.held = Math.sign(change) * opening;
          }
        }
        if (Math.abs(entry.held) < 1e-9) {
          entry.held = 0;
          entry.cost = 0;
        }
        bySymbol.set(fill.symbol, entry);
      }
    }
    result[platform] = [...bySymbol].filter(([symbol]) => !holds || holds(platform, symbol)).reduce((sum, [, e]) => sum + e.cost, 0);
  }
  return result;
}

/** The prices (cents) of a range of orders: from one end to the other, `step` cents apart, both
 * ends included (the far end only if a step lands on it). Worked in tenths of a cent so steps
 * don't drift. Empty if an end or the step is missing, or the step isn't above 0. */
export function rangePrices(from: number | null, to: number | null, step: number | null): number[] {
  if (from == null || to == null || step == null || !(step > 0) || !Number.isFinite(from) || !Number.isFinite(to)) {
    return [];
  }
  const [a, b, s] = [Math.round(from * 10), Math.round(to * 10), Math.round(step * 10)];
  if (s <= 0) {
    return [];
  }
  const direction = b >= a ? 1 : -1;
  const count = Math.floor(Math.abs(b - a) / s) + 1;
  return Array.from({ length: count }, (_, i) => (a + direction * i * s) / 10);
}


/** A warning for an order's limit (cents, on Kalshi − Polymarket) between the gold lines (breakeven after both platforms'
 * fees, ±`fee` dollars) widened by `guard` cents: there neither a buy nor a sell clears fees by `guard` (fills that net
 * little or lose to fees). Null: outside them, or the limit or fee isn't known. */
export function feeGuard(limitCents: number | null | undefined, fee: number | null | undefined, guard: number): string | null {
  const limit = Number(limitCents);
  if (limitCents == null || fee == null || !Number.isFinite(limit)) {
    return null;
  }
  const buyAt = -fee * 100 - guard;  // a buy clears fees by `guard` at this limit or below
  const sellAt = fee * 100 + guard;  // a sell at this or above
  if (limit <= buyAt + 1e-9 || limit >= sellAt - 1e-9) {
    return null;
  }
  return `At ${limit.toFixed(1)}¢ neither a buy nor a sell clears fees by ${guard}¢ (breakeven ±${(fee * 100).toFixed(1)}¢): `
    + `buy at ${buyAt.toFixed(1)}¢ or below, sell at ${sellAt.toFixed(1)}¢ or above.`;
}
