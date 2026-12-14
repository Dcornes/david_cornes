import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { asKalshiFirst, PricePoint } from './trading-stats';

/**
 * Trade execution analytics for the trading screen's fills. Every price here is cents per
 * contract on the Kalshi − Polymarket book (Polymarket − Kalshi orders are turned around), and
 * slippage is a cost: above zero is worse than expected, below zero better.
 */

/** A fill seen as an execution: what was expected, what it got, and the difference. */
export interface Execution {
  fill: PaperFill;
  side: 'buy' | 'sell';
  quantity: number;
  /** The book's best price to trade against when the order went in (null before it was recorded). */
  arrival: number | null;
  limit: number | null;
  price: number;
  /** Fill price vs arrival: the cost of the market moving (or of walking it) since the order went in. */
  slippage: number | null;
  /** How much better than its limit it filled (zero or more). */
  improvement: number | null;
  /** Both legs' cost of trading past each platform's best price as it filled (walking the book, or a live order's fill). */
  legSlippage: number | null;
  legs: {
    platform: string;
    action: string;
    expected: number | null;
    price: number;
    slippage: number | null;
    /** "paper", or a live leg's outcome (filled, partial, unfilled, failed, unknown, not_sent). */
    status: string;
    latency: number | null;
  }[];
  /** Seconds from the order going in to this fill. */
  wait: number | null;
  /** Fees per contract. */
  fees: number;
  /** Net P/L per contract. */
  net: number;
}

const cents = (dollars: number) => Math.round(dollars * 10000) / 100 + 0; // + 0: no −0

/** A fill as an execution (see Execution). */
/** The market's YES price when a fill traded, in dollars: the middle of its Kalshi and Polymarket legs'
 * prices (the two sides of the spread), or the one leg that filled. Null without a filled leg. */
export function fillMid(fill: PaperFill): number | null {
  const prices = fill.legs
    .filter((leg) => !['unfilled', 'not_sent', 'failed', 'sending'].includes(leg.status ?? 'paper') && leg.price > 0)
    .map((leg) => leg.price);
  return prices.length ? prices.reduce((sum, p) => sum + p, 0) / prices.length : null;
}

/** One 10¢ band of market mids: its fills' results, and how much worse they filled than planned. */
export interface MidBucket {
  from: number; // cents
  to: number;
  fills: number;
  contracts: number;
  won: number;
  net: number; // dollars
  /** Dollars of net per contract. */
  perContract: number | null;
  /** Planned net minus actual (live fills that recorded a plan): above zero, the legs filled worse. */
  fillCost: number | null;
  planned: number; // fills with a plan
}

/** The fills by the market's mid when they filled (fillMid), in 10¢ bands: settlements and fills
 * without a filled leg left out. */
export function byMid(list: Execution[]): MidBucket[] {
  const buckets: MidBucket[] = Array.from({ length: 10 }, (_, i) => ({
    from: i * 10, to: i * 10 + 10, fills: 0, contracts: 0, won: 0, net: 0, perContract: null, fillCost: null, planned: 0,
  }));
  for (const e of list) {
    const mid = e.fill.settlement ? null : fillMid(e.fill);
    if (mid == null) {
      continue;
    }
    const b = buckets[Math.min(9, Math.max(0, Math.floor(mid * 10)))];
    b.fills += 1;
    b.contracts += e.quantity;
    b.won += e.fill.net_pnl >= 0 ? 1 : 0;
    b.net += e.fill.net_pnl;
    if (e.fill.expected_net_pnl != null) {
      b.fillCost = (b.fillCost ?? 0) + (e.fill.expected_net_pnl - e.fill.net_pnl);
      b.planned += 1;
    }
  }
  for (const b of buckets) {
    b.perContract = b.contracts ? b.net / b.contracts : null;
  }
  return buckets;
}

/** Settings that would leave out the losing bands (at least `least` fills each): a lowest bid and
 * highest ask cutting off losing bands at either end, and a middle band to skip: the unbroken run of
 * losing bands between that lost the most. Null where nothing loses there. */
export function midAdvice(buckets: MidBucket[], least = 3): { minBid: number | null; maxAsk: number | null; skip: [number, number] | null } {
  const losing = (b: MidBucket) => b.fills >= least && b.net < 0;
  const used = buckets.filter((b) => b.fills);
  let low = 0;
  while (low < used.length && losing(used[low])) {
    low++;
  }
  let high = used.length;
  while (high > low && losing(used[high - 1])) {
    high--;
  }
  // the middle: the unbroken run of losing bands (next to each other) that lost the most
  let worst: MidBucket[] = [];
  let run: MidBucket[] = [];
  const total = (r: MidBucket[]) => r.reduce((sum, x) => sum + x.net, 0);
  for (const b of buckets.slice(buckets.indexOf(used[low] ?? buckets[0]), high ? buckets.indexOf(used[high - 1]) + 1 : 0)) {
    run = losing(b) ? [...run, b] : [];
    if (run.length && total(run) < total(worst)) {
      worst = run;
    }
  }
  return {
    minBid: low ? used[low - 1].to : null,
    maxAsk: high < used.length ? used[high].from : null,
    skip: worst.length ? [worst[0].from, worst[worst.length - 1].to] : null,
  };
}

/** A rolling average of y along x: at every `step` from 0 to 100, the average of the points within
 * `window` either side, where there are at least `least` of them (a gap elsewhere). */
export function rollingAverage(points: { x: number; y: number }[], window = 5, step = 2.5, least = 3): { x: number; y: number }[] {
  const out: { x: number; y: number }[] = [];
  for (let x = 0; x <= 100 + 1e-9; x += step) {
    const near = points.filter((p) => Math.abs(p.x - x) <= window + 1e-9);
    if (near.length >= least) {
      out.push({ x, y: near.reduce((sum, p) => sum + p.y, 0) / near.length });
    }
  }
  return out;
}

export function execution(fill: PaperFill): Execution {
  const kp = asKalshiFirst({ book: fill.book, side: fill.side, price: fill.price });
  const sign = kp.side === 'buy' ? 1 : -1;
  const turn = (value: number | null | undefined) =>
    value == null ? null : asKalshiFirst({ book: fill.book, side: fill.side, price: value }).price;
  const arrival = turn(fill.arrival);
  const limit = turn(fill.limit);
  const legs = fill.legs.map((leg) => {
    const legSign = leg.action === 'buy' ? 1 : -1;
    return {
      platform: leg.platform,
      action: leg.action,
      expected: leg.best_price ?? null,
      price: leg.price,
      slippage: leg.best_price == null ? null : cents(legSign * (leg.price - leg.best_price)),
      status: leg.status ?? 'paper',
      latency: leg.latency_ms ?? null,
    };
  });
  const known = legs.filter((l) => l.slippage != null);
  const placed = fill.placed ? Date.parse(fill.placed) : NaN;
  const at = Date.parse(fill.at);
  return {
    fill,
    side: kp.side,
    quantity: fill.quantity,
    arrival: arrival == null ? null : cents(arrival),
    limit: limit == null ? null : cents(limit),
    price: cents(kp.price),
    slippage: arrival == null ? null : cents(sign * (kp.price - arrival)),
    improvement: limit == null ? null : cents(sign * (limit - kp.price)),
    legSlippage: known.length === legs.length && legs.length ? Math.round(known.reduce((s, l) => s + l.slippage!, 0) * 100) / 100 : null,
    legs,
    // a paper order's simulated delay came before it was placed, so it counts towards its wait too
    wait: Number.isFinite(placed) && Number.isFinite(at) ? Math.max(0, (at - placed) / 1000) + (fill.delay_ms ?? 0) / 1000 : null,
    fees: fill.quantity ? cents(fill.fees / fill.quantity) : 0,
    net: fill.quantity ? cents(fill.net_pnl / fill.quantity) : 0,
  };
}

/** The contract-weighted mean of a measure over the executions that have it, or null. */
export function weighted(executions: Execution[], read: (e: Execution) => number | null): number | null {
  let total = 0;
  let weight = 0;
  for (const e of executions) {
    const value = read(e);
    if (value != null) {
      total += value * e.quantity;
      weight += e.quantity;
    }
  }
  return weight ? Math.round((total / weight) * 100) / 100 : null;
}

export function median(values: number[]): number | null {
  if (!values.length) {
    return null;
  }
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

/** The share of the contracts asked for on finished orders that filled (open orders aren't counted). */
export function fillRate(orders: PaperOrder[]): number | null {
  const done = orders.filter((o) => o.status !== 'open');
  const asked = done.reduce((sum, o) => sum + o.quantity, 0);
  return asked ? done.reduce((sum, o) => sum + o.filled, 0) / asked : null;
}

export interface Summary {
  fills: number;
  contracts: number;
  slippage: number | null;
  improvement: number | null;
  legSlippage: number | null;
  worst: number | null;
  medianWait: number | null;
  fees: number | null;
  net: number | null;
  /** Dollars, for all the contracts. */
  feesTotal: number;
  netTotal: number;
}

export function summarize(executions: Execution[]): Summary {
  const slips = executions.map((e) => e.slippage).filter((s): s is number => s != null);
  return {
    fills: executions.length,
    contracts: executions.reduce((sum, e) => sum + e.quantity, 0),
    slippage: weighted(executions, (e) => e.slippage),
    improvement: weighted(executions, (e) => e.improvement),
    legSlippage: weighted(executions, (e) => e.legSlippage),
    worst: slips.length ? Math.max(...slips) : null,
    medianWait: median(executions.map((e) => e.wait).filter((w): w is number => w != null)),
    fees: weighted(executions, (e) => e.fees),
    net: weighted(executions, (e) => e.net),
    feesTotal: executions.reduce((sum, e) => sum + e.fill.fees, 0),
    netTotal: executions.reduce((sum, e) => sum + e.fill.net_pnl, 0),
  };
}

/** Executions grouped by a key (a market, a side), each group summarized, the most contracts first. */
export function groupBy(executions: Execution[], key: (e: Execution) => string): { key: string; summary: Summary }[] {
  const groups = new Map<string, Execution[]>();
  for (const e of executions) {
    groups.set(key(e), [...(groups.get(key(e)) ?? []), e]);
  }
  return [...groups.entries()]
    .map(([k, list]) => ({ key: k, summary: summarize(list) }))
    .sort((a, b) => b.summary.contracts - a.summary.contracts);
}

/** Each platform's legs: the contract-weighted mean slippage past its best price, how many legs
 * and how many contracts they traded. */
export function legsByPlatform(executions: Execution[]): { platform: string; legs: number; contracts: number; slippage: number | null; worst: number | null }[] {
  const platforms = new Map<string, { total: number; weight: number; legs: number; contracts: number; worst: number | null }>();
  for (const e of executions) {
    for (const leg of e.legs) {
      const p = platforms.get(leg.platform) ?? { total: 0, weight: 0, legs: 0, contracts: 0, worst: null };
      p.legs += 1;
      p.contracts += e.quantity;
      if (leg.slippage != null) {
        p.total += leg.slippage * e.quantity;
        p.weight += e.quantity;
        p.worst = p.worst == null ? leg.slippage : Math.max(p.worst, leg.slippage);
      }
      platforms.set(leg.platform, p);
    }
  }
  return [...platforms.entries()].map(([platform, p]) => ({
    platform,
    legs: p.legs,
    contracts: p.contracts,
    slippage: p.weight ? Math.round((p.total / p.weight) * 100) / 100 : null,
    worst: p.worst,
  }));
}

/** Slippage in bins `width` cents wide: each bin's low edge and the contracts in it. */
export function histogram(executions: Execution[], width = 0.5): { from: number; contracts: number }[] {
  const known = executions.filter((e) => e.slippage != null);
  if (!known.length) {
    return [];
  }
  const bin = (value: number) => Math.floor(Math.round((value / width) * 1e6) / 1e6);
  const low = Math.min(...known.map((e) => bin(e.slippage!)));
  const high = Math.max(...known.map((e) => bin(e.slippage!)));
  const bins = Array.from({ length: high - low + 1 }, (_, i) => ({ from: Math.round((low + i) * width * 100) / 100, contracts: 0 }));
  for (const e of known) {
    bins[bin(e.slippage!) - low].contracts += e.quantity;
  }
  return bins;
}

// --- Wins, losses and speed ---

/** Each fill's net P/L (dollars) and the running total, oldest first. */
export function cumulative(executions: Execution[]): { at: number; net: number; total: number; e: Execution }[] {
  let total = 0;
  return [...executions]
    .sort((a, b) => Date.parse(a.fill.at) - Date.parse(b.fill.at))
    .map((e) => {
      total += e.fill.net_pnl;
      return { at: Date.parse(e.fill.at), net: e.fill.net_pnl, total: Math.round(total * 1e6) / 1e6, e };
    });
}

/** Net P/L (dollars) by market, with the fills won and lost, the biggest wins and losses first (at most `count`). */
export function netByMarket(executions: Execution[], count = 12): { symbol: string; net: number; wins: number; losses: number }[] {
  const markets = new Map<string, { net: number; wins: number; losses: number }>();
  for (const e of executions) {
    const m = markets.get(e.fill.symbol) ?? { net: 0, wins: 0, losses: 0 };
    m.net += e.fill.net_pnl;
    if (e.fill.net_pnl > 1e-9) {
      m.wins += 1;
    } else if (e.fill.net_pnl < -1e-9) {
      m.losses += 1;
    }
    markets.set(e.fill.symbol, m);
  }
  return [...markets.entries()]
    .map(([symbol, m]) => ({ symbol, ...m, net: Math.round(m.net * 100) / 100 }))
    .sort((a, b) => Math.abs(b.net) - Math.abs(a.net))
    .slice(0, count);
}

/** How long orders waited for their fills, in steps. */
export const WAIT_BUCKETS: { label: string; below: number }[] = [
  { label: '<1s', below: 1 },
  { label: '1–10s', below: 10 },
  { label: '10s–1m', below: 60 },
  { label: '1–10m', below: 600 },
  { label: '10m–1h', below: 3600 },
  { label: '>1h', below: Infinity },
];

/** Contracts won and lost, and net P/L (dollars), by how long the order waited for its fill. */
export function byWait(executions: Execution[]): { label: string; won: number; lost: number; net: number; fills: number }[] {
  const buckets = WAIT_BUCKETS.map((b) => ({ label: b.label, won: 0, lost: 0, net: 0, fills: 0 }));
  for (const e of executions) {
    if (e.wait == null) {
      continue;
    }
    const bucket = buckets[WAIT_BUCKETS.findIndex((b) => e.wait! < b.below)];
    bucket.fills += 1;
    bucket.net += e.fill.net_pnl;
    if (e.fill.net_pnl > 1e-9) {
      bucket.won += e.quantity;
    } else if (e.fill.net_pnl < -1e-9) {
      bucket.lost += e.quantity;
    }
  }
  return buckets.map((b) => ({ ...b, net: Math.round(b.net * 100) / 100 }));
}

/** A live hedge leg: how long it took and what it cost past the best price. */
export interface Hedge {
  symbol: string;
  at: string;
  platform: string;
  status: string;
  latency: number | null;
  slippage: number | null;
  quantity: number;
}

/** Every live leg that was sent (paper legs fill at once, so they have no hedge to time). */
export function hedges(executions: Execution[]): Hedge[] {
  return executions.flatMap((e) =>
    e.legs
      .filter((l) => l.status !== 'paper' && l.status !== 'not_sent')
      .map((l) => ({ symbol: e.fill.symbol, at: e.fill.at, platform: l.platform, status: l.status, latency: l.latency, slippage: l.slippage, quantity: e.quantity })),
  );
}

/** Each platform's live legs by outcome, and their median and slowest time. */
export function hedgeOutcomes(list: Hedge[]): { platform: string; legs: number; filled: number; partial: number; missed: number; median: number | null; slowest: number | null }[] {
  const platforms = [...new Set(list.map((h) => h.platform))];
  return platforms.map((platform) => {
    const legs = list.filter((h) => h.platform === platform);
    const times = legs.map((h) => h.latency).filter((t): t is number => t != null);
    return {
      platform,
      legs: legs.length,
      filled: legs.filter((h) => h.status === 'filled').length,
      partial: legs.filter((h) => h.status === 'partial').length,
      missed: legs.filter((h) => !['filled', 'partial'].includes(h.status)).length,
      median: median(times),
      slowest: times.length ? Math.max(...times) : null,
    };
  });
}

// --- Picked off: how the spread moved after each fill ---

/** Minutes after a fill that the spread's move is measured at. */
export const MARKOUT_MINUTES = [1, 5, 15];
/** The spread's mid at a fill is the latest price point at most this long before it (ms). */
const BASE_WITHIN = 180_000;

/** A price point's K − P mid (dollars), or null. */
function spreadMid(point: PricePoint): number | null {
  return point[1] == null || point[2] == null ? null : point[1] - point[2];
}

/** The K − P mid at a time (ms, as price points' times are): the latest point at or before it, at most `within` ms old. */
export function midAt(points: PricePoint[], at: number, within = BASE_WITHIN): number | null {
  let found: PricePoint | null = null;
  for (const point of points) { // oldest first
    if (point[0] > at) {
      break;
    }
    found = point;
  }
  return found && at - found[0] <= within ? spreadMid(found) : null;
}

export interface Markout {
  e: Execution;
  /** The mid's move (cents per contract) after each of MARKOUT_MINUTES, from our side: above zero it
   * moved our way, below zero against us (picked off). Null where it isn't known (yet). */
  moves: (number | null)[];
}

/** Each fill's markouts from its contract's price history (symbol -> points, oldest first, times in ms). */
export function markouts(executions: Execution[], histories: Map<string, PricePoint[]>, minutes = MARKOUT_MINUTES): Markout[] {
  return executions.map((e) => {
    const points = histories.get(e.fill.symbol) ?? [];
    const at = Date.parse(e.fill.at);
    const last = points.length ? points[points.length - 1][0] : -Infinity;
    const base = midAt(points, at);
    const sign = e.side === 'buy' ? 1 : -1;
    const moves = minutes.map((m) => {
      const later = at + m * 60_000;
      const mid = base == null || later > last + 60_000 ? null : midAt(points, later);
      return mid == null || base == null ? null : Math.round(sign * (mid - base) * 10000) / 100 + 0;
    });
    return { e, moves };
  });
}

/** For each horizon: the contract-weighted mean move, the share of fills it went against, and how many are known. */
export function markoutSummary(list: Markout[], minutes = MARKOUT_MINUTES): { minutes: number; mean: number | null; against: number | null; fills: number }[] {
  return minutes.map((m, i) => {
    const known = list.filter((k) => k.moves[i] != null);
    const weight = known.reduce((s, k) => s + k.e.quantity, 0);
    return {
      minutes: m,
      mean: weight ? Math.round((known.reduce((s, k) => s + k.moves[i]! * k.e.quantity, 0) / weight) * 100) / 100 + 0 : null,
      against: known.length ? known.filter((k) => k.moves[i]! < -1e-9).length / known.length : null,
      fills: known.length,
    };
  });
}

/** Distance steps (cents from the market when the order went in) for fillByDistance. */
export const DISTANCE_BUCKETS: { label: string; below: number }[] = [
  { label: '<2¢', below: 2 },
  { label: '2–4¢', below: 4 },
  { label: '4–6¢', below: 6 },
  { label: '6–8¢', below: 8 },
  { label: '8–10¢', below: 10 },
  { label: '10–14¢', below: 14 },
  { label: '14¢+', below: Infinity },
];

/**
 * How much of what finished orders asked for filled, by how far each order's limit sat from the
 * market when it went in (its arrival price: the ask for a buy, the bid for a sell), in cents; above
 * zero is away from the market. The same either way round the book, so no turning is needed.
 */
export function fillByDistance(orders: PaperOrder[]): { label: string; orders: number; asked: number; filled: number; rate: number | null }[] {
  const buckets = DISTANCE_BUCKETS.map((b) => ({ label: b.label, orders: 0, asked: 0, filled: 0, rate: null as number | null }));
  for (const o of orders) {
    if (o.status === 'open' || o.arrival == null) {
      continue;
    }
    const distance = Math.round((o.side === 'buy' ? o.arrival - o.price : o.price - o.arrival) * 10000) / 100;
    const bucket = buckets[DISTANCE_BUCKETS.findIndex((b) => distance < b.below)];
    bucket.orders += 1;
    bucket.asked += o.quantity;
    bucket.filled += o.filled;
  }
  return buckets.map((b) => ({ ...b, rate: b.asked ? b.filled / b.asked : null }));
}

/** K − P fill price steps (cents) for byFillPrice. */
export const PRICE_BUCKETS: { label: string; below: number }[] = [
  { label: '< −20', below: -20 },
  { label: '−20…−10', below: -10 },
  { label: '−10…−5', below: -5 },
  { label: '−5…0', below: 0 },
  { label: '0…5', below: 5 },
  { label: '5…10', below: 10 },
  { label: '10…20', below: 20 },
  { label: '20+', below: Infinity },
];

/** Net P/L and fees (dollars) by the K − P price each fill traded at: near zero, fees can eat it all. */
export function byFillPrice(executions: Execution[]): { label: string; fills: number; contracts: number; net: number; fees: number }[] {
  const buckets = PRICE_BUCKETS.map((b) => ({ label: b.label, fills: 0, contracts: 0, net: 0, fees: 0 }));
  for (const e of executions) {
    const bucket = buckets[PRICE_BUCKETS.findIndex((b) => e.price < b.below)];
    bucket.fills += 1;
    bucket.contracts += e.quantity;
    bucket.net += e.fill.net_pnl;
    bucket.fees += e.fill.fees;
  }
  const round = (n: number) => Math.round(n * 100) / 100;
  return buckets.map((b) => ({ ...b, net: round(b.net), fees: round(b.fees) }));
}

/**
 * How much of the net P/L came from a few minutes (a price jump on one platform, say a score,
 * fills many orders at once: on paper both legs fill; live, one may not): the `count` minutes with
 * the most net, each with its share of the total, and how much of the total they make together.
 */
export function busiestMinutes(executions: Execution[], count = 5): {
  minutes: { at: string; fills: number; net: number; share: number | null; markets: string[] }[];
  total: number;
  topShare: number | null;
} {
  const byMinute = new Map<string, { fills: number; net: number; markets: Set<string> }>();
  let total = 0;
  for (const e of executions) {
    const at = new Date(Math.floor(Date.parse(e.fill.at) / 60_000) * 60_000).toISOString();
    const m = byMinute.get(at) ?? { fills: 0, net: 0, markets: new Set<string>() };
    m.fills += 1;
    m.net += e.fill.net_pnl;
    m.markets.add(e.fill.symbol);
    byMinute.set(at, m);
    total += e.fill.net_pnl;
  }
  const share = (net: number) => (total > 1e-9 ? net / total : null);
  const minutes = [...byMinute.entries()]
    .map(([at, m]) => ({ at, fills: m.fills, net: Math.round(m.net * 100) / 100, share: share(m.net), markets: [...m.markets].sort() }))
    .sort((a, b) => b.net - a.net)
    .slice(0, count);
  return { minutes, total: Math.round(total * 100) / 100, topShare: share(minutes.reduce((sum, m) => sum + m.net, 0)) };
}

/** Fills smaller than `below` contracts: how many, and their share of the fills and of the fees. */
export function smallFills(executions: Execution[], below = 1): { fills: number; share: number | null; feeShare: number | null } {
  const small = executions.filter((e) => e.quantity < below);
  const fees = executions.reduce((sum, e) => sum + e.fill.fees, 0);
  return {
    fills: small.length,
    share: executions.length ? small.length / executions.length : null,
    feeShare: fees > 0 ? small.reduce((sum, e) => sum + e.fill.fees, 0) / fees : null,
  };
}

// --- Days ---

/** A time's day on this computer's clock, as YYYY-MM-DD (days start at local midnight). */
export function dayKey(at: string | number | Date): string {
  const d = new Date(at);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
}

/** Whether a time falls on the days from `from` to `to` (YYYY-MM-DD, both counted; either may be
 * empty for no limit). */
export function inDays(at: string, from: string, to: string): boolean {
  const day = dayKey(at);
  return (!from || day >= from) && (!to || day <= to);
}

/** The date range of a preset, as [from, to] (YYYY-MM-DD; empty for no limit). */
export function presetDays(preset: 'today' | 'yesterday' | 'week' | 'month' | 'all', now = new Date()): [string, string] {
  const back = (days: number) => dayKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - days));
  switch (preset) {
    case 'today':
      return [back(0), back(0)];
    case 'yesterday':
      return [back(1), back(1)];
    case 'week':
      return [back(6), back(0)];
    case 'month':
      return [back(29), back(0)];
    default:
      return ['', ''];
  }
}

/** Gross, fees, net (dollars) and contracts traded by day, oldest first. */
export function dailyPnl(executions: Execution[]): { day: string; gross: number; fees: number; net: number; contracts: number; fills: number }[] {
  const days = new Map<string, { gross: number; fees: number; net: number; contracts: number; fills: number }>();
  for (const e of executions) {
    const key = dayKey(e.fill.at);
    const d = days.get(key) ?? { gross: 0, fees: 0, net: 0, contracts: 0, fills: 0 };
    d.gross += e.fill.gross_pnl;
    d.fees += e.fill.fees;
    d.net += e.fill.net_pnl;
    d.contracts += e.quantity;
    d.fills += 1;
    days.set(key, d);
  }
  return [...days.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([day, d]) => ({ day, ...d }));
}

/** Each fill's instrument group: its order's, as saved (or another order's on the same market); 'none' if not known. */
export function fillGroups(orders: readonly { id: number; symbol: string; group?: string | null }[]): (f: { order_id: number; symbol: string }) => string {
  const byId = new Map<number, string | null | undefined>();
  const bySymbol = new Map<string, string>();
  for (const o of orders) {
    byId.set(o.id, o.group);
    if (o.group) {
      bySymbol.set(o.symbol, o.group);
    }
  }
  return (f) => byId.get(f.order_id) || bySymbol.get(f.symbol) || 'none';
}

/** The price the Polymarket leg filled at (its limit, for a resting order), or null if it filled nothing. */
export function polymarketPrice(fill: { legs: readonly { platform: string; price: number; quantity?: number; status?: string }[] }): number | null {
  const leg = fill.legs.find((l) => l.platform === 'Polymarket');
  if (!leg || !(leg.status === 'filled' || leg.status === 'partial' || (leg.status == null && (leg.quantity ?? 1) > 0))) {
    return null;
  }
  return leg.price;
}

/** Net P/L by instrument group (`groupOf` a fill: 'none' if not known), with its gross, fees, fills and contracts,
 * in `order` (groups not in it last). */
export function pnlByGroup(executions: Execution[], groupOf: (f: PaperFill) => string, order: readonly string[] = []):
  { group: string; net: number; gross: number; fees: number; fills: number; contracts: number }[] {
  const groups = new Map<string, { net: number; gross: number; fees: number; fills: number; contracts: number }>();
  for (const e of executions) {
    const key = groupOf(e.fill);
    const g = groups.get(key) ?? { net: 0, gross: 0, fees: 0, fills: 0, contracts: 0 };
    g.net += e.fill.net_pnl;
    g.gross += e.fill.gross_pnl;
    g.fees += e.fill.fees;
    g.fills += 1;
    g.contracts += e.quantity;
    groups.set(key, g);
  }
  const rank = (g: string) => (order.indexOf(g) < 0 ? order.length : order.indexOf(g));
  return [...groups.entries()].sort(([a], [b]) => rank(a) - rank(b) || a.localeCompare(b)).map(([group, g]) => ({ group, ...g }));
}

/** Each instrument group's running net P/L, fill by fill in time order: group -> [{ at (ms), total, e }]. */
export function cumulativeByGroup(executions: Execution[], groupOf: (f: PaperFill) => string):
  Map<string, { at: number; total: number; e: Execution }[]> {
  const series = new Map<string, { at: number; total: number; e: Execution }[]>();
  const totals = new Map<string, number>();
  for (const e of [...executions].sort((a, b) => Date.parse(a.fill.at) - Date.parse(b.fill.at))) {
    const key = groupOf(e.fill);
    const total = Math.round(((totals.get(key) ?? 0) + e.fill.net_pnl) * 1e6) / 1e6;
    totals.set(key, total);
    const list = series.get(key) ?? [];
    list.push({ at: Date.parse(e.fill.at), total, e });
    series.set(key, list);
  }
  return series;
}
