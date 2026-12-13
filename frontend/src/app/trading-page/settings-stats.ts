import { PaperFill, PaperOrder, TradingStrategy } from '../predictions-page/paper';
import { fillMid } from './analytics-stats';
import { hedgeOf } from './trade-legs';

/**
 * How the recorded settings (trading_strategies: both tabs', each time they changed) did: by
 * snapshot, by each setting's value, what past fills would have made under a price range or
 * groups, and the settings that likely played a part in each losing trade.
 */

/** Settings left out of the comparisons: not trading choices, or shown another way. */
const SKIP = new Set(['group_options', 'cushion_default']);

/** A strategy's settings as one flat list, the group's own values over the rest (as the server trades them). */
export function effective(s: TradingStrategy, group: string | null): Record<string, string> {
  const flat: Record<string, string> = {};
  for (const [k, v] of Object.entries(s.settings ?? {})) {
    if (!SKIP.has(k) && (v === null || typeof v !== 'object')) {
      flat[`auto ${label(k)}`] = show(v);
    }
  }
  const groups = (s.options?.['group_options'] ?? {}) as Record<string, Record<string, unknown>>;
  const options = { ...(s.options ?? {}), ...((group && groups[group]) || {}) };
  for (const [k, v] of Object.entries(options)) {
    if (!SKIP.has(k) && (v === null || typeof v !== 'object')) {
      flat[label(k)] = show(v);
    }
  }
  return flat;
}

function label(key: string): string {
  return key.replace(/_/g, ' ');
}

function show(v: unknown): string {
  return v === null || v === undefined ? 'off' : typeof v === 'boolean' ? (v ? 'on' : 'off') : String(v);
}

export interface Result {
  fills: number;
  contracts: number;
  won: number;
  net: number;
  /** Net per contract ($), null with no contracts. */
  perContract: number | null;
}

function tally(fills: readonly PaperFill[]): Result {
  const contracts = fills.reduce((t, f) => t + f.quantity, 0);
  const net = fills.reduce((t, f) => t + f.net_pnl, 0);
  return { fills: fills.length, contracts, won: fills.filter((f) => f.net_pnl >= 0).length, net, perContract: contracts ? net / contracts : null };
}

export interface StrategyRow extends Result {
  id: number;
  created: string;
  orders: number;
  /** Orders under it that filled anything. */
  filledOrders: number;
  /** What changed from the snapshot before it, e.g. "rest edge cents 10 → 12". */
  changes: string[];
}

/** Each snapshot with fills: its results, and what changed from the one before. Newest first. */
export function byStrategy(fills: readonly PaperFill[], orders: readonly PaperOrder[], strategies: readonly TradingStrategy[]): StrategyRow[] {
  const strategyOf = new Map(orders.map((o) => [o.id, o.strategy ?? null]));
  const sorted = [...strategies].sort((a, b) => a.id - b.id);
  const rows: StrategyRow[] = [];
  sorted.forEach((s, i) => {
    const mine = fills.filter((f) => strategyOf.get(f.order_id) === s.id);
    if (!mine.length) {
      return;
    }
    const placed = orders.filter((o) => o.strategy === s.id);
    const before = i ? effective(sorted[i - 1], null) : null;
    const now = effective(s, null);
    const changes = before ? Object.keys(now).filter((k) => now[k] !== before[k]).map((k) => `${k} ${before[k] ?? 'off'} → ${now[k]}`) : [];
    rows.push({ id: s.id, created: s.created_at, orders: placed.length, filledOrders: placed.filter((o) => o.filled > 0).length, changes, ...tally(mine) });
  });
  return rows.reverse();
}

export interface SettingValue extends Result {
  value: string;
}

export interface SettingRow {
  key: string;
  values: SettingValue[];
  /** A numeric setting's trend over 3 or more values: net per contract ($) for each 1 more. */
  slope: number | null;
}

/** Each setting that had two or more values on the fills: how each value did, its group's own values counted. */
export function bySetting(fills: readonly PaperFill[], orders: readonly PaperOrder[], strategies: readonly TradingStrategy[],
  groupOf: (f: PaperFill) => string): SettingRow[] {
  const strategy = new Map(strategies.map((s) => [s.id, s]));
  const orderStrategy = new Map(orders.map((o) => [o.id, o.strategy ?? null]));
  const byKey = new Map<string, Map<string, PaperFill[]>>();
  const cache = new Map<string, Record<string, string>>();
  for (const f of fills) {
    const s = strategy.get(orderStrategy.get(f.order_id) ?? -1);
    if (!s) {
      continue;
    }
    const group = groupOf(f);
    const at = `${s.id}|${group}`;
    const flat = cache.get(at) ?? effective(s, group === 'none' ? null : group);
    cache.set(at, flat);
    for (const [k, v] of Object.entries(flat)) {
      const values = byKey.get(k) ?? new Map<string, PaperFill[]>();
      values.set(v, [...(values.get(v) ?? []), f]);
      byKey.set(k, values);
    }
  }
  const rows: SettingRow[] = [];
  for (const [key, values] of byKey) {
    if (values.size < 2) {
      continue;
    }
    const list = [...values.entries()].map(([value, f]) => ({ value, ...tally(f) }));
    list.sort((a, b) => (isNaN(+a.value) || isNaN(+b.value) ? a.value.localeCompare(b.value) : +a.value - +b.value));
    rows.push({ key, values: list, slope: trend(list) });
  }
  return rows.sort((a, b) => a.key.localeCompare(b.key));
}

/** Net per contract against a numeric setting, weighted by contracts: the change for each 1 more (3+ values). */
export function trend(values: readonly SettingValue[]): number | null {
  const points = values.filter((v) => v.value !== '' && !isNaN(+v.value) && v.perContract != null && v.contracts > 0);
  if (points.length < 3) {
    return null;
  }
  const w = points.reduce((t, p) => t + p.contracts, 0);
  const mx = points.reduce((t, p) => t + +p.value * p.contracts, 0) / w;
  const my = points.reduce((t, p) => t + p.perContract! * p.contracts, 0) / w;
  const sxx = points.reduce((t, p) => t + p.contracts * (+p.value - mx) ** 2, 0);
  return sxx ? points.reduce((t, p) => t + p.contracts * (+p.value - mx) * (p.perContract! - my), 0) / sxx : null;
}

export interface WhatIf {
  /** Lowest bid and highest ask, in cents, by the market's mid when it filled; null: any. */
  minBid: number | null;
  maxAsk: number | null;
  /** Mids skipped, in cents. */
  skips: [number, number][];
  /** Instrument groups traded (empty: all). */
  groups: ReadonlySet<string>;
}

/** What the fills would have made under a price range and groups: the ones it would have kept. */
export function whatIf(fills: readonly PaperFill[], rule: WhatIf, groupOf: (f: PaperFill) => string): { kept: Result; actual: Result } {
  const kept = fills.filter((f) => {
    if (rule.groups.size && !rule.groups.has(groupOf(f))) {
      return false;
    }
    const mid = fillMid(f);
    if (mid == null) {
      return true;
    }
    const c = mid * 100;
    return (rule.minBid == null || c >= rule.minBid) && (rule.maxAsk == null || c <= rule.maxAsk)
      && !rule.skips.some(([from, to]) => c >= from && c <= to);
  });
  return { kept: tally(kept), actual: tally(fills) };
}

/**
 * The settings that likely played a part in a losing trade, most likely first: a hedge that
 * didn't fill, legs filling worse than planned, fees bigger than what it made, a price band
 * that lost overall, and setting values that did worse than another value of the same setting.
 */
export function lossCauses(f: PaperFill, losingBands: ReadonlySet<number>, worse: (f: PaperFill) => string[]): string[] {
  if (f.net_pnl >= 0) {
    return [];
  }
  const causes: string[] = [];
  const hedge = hedgeOf(f);
  if (hedge.state === 'unhedged') {
    causes.push(`hedge didn't fill (${hedge.label}): worst hedge cents, market hedge`);
  }
  const contracts = f.matched_quantity ?? f.quantity;
  if (f.expected_net_pnl != null && contracts > 0) {
    const cost = ((f.expected_net_pnl - f.net_pnl) / contracts) * 100;
    if (cost >= 0.5) {
      causes.push(`filled ${cost.toFixed(1)}¢ a contract worse than planned: cushion, worst hedge cents`);
    }
  }
  if (f.gross_pnl > 0 && f.net_pnl < 0) {
    causes.push(`fees ($${f.fees.toFixed(2)}) were more than it made: edge too small for the fees`);
  }
  const mid = fillMid(f);
  if (mid != null) {
    const band = Math.min(9, Math.floor(mid * 10));
    if (losingBands.has(band)) {
      causes.push(`mid ${(mid * 100).toFixed(0)}¢, in the ${band * 10}–${band * 10 + 10}¢ band that lost overall: lowest bid, highest ask, skip mids`);
    }
  }
  return [...causes, ...worse(f)];
}

/**
 * For each fill: its setting values that did worse (net per contract) than the best value of the
 * same setting, both with at least `least` fills, e.g. "rest edge cents 10 (12 did 0.8¢ a
 * contract better)". The two biggest gaps.
 */
export function worseValues(rows: readonly SettingRow[], orders: readonly PaperOrder[], strategies: readonly TradingStrategy[],
  groupOf: (f: PaperFill) => string, least = 3): (f: PaperFill) => string[] {
  const strategy = new Map(strategies.map((s) => [s.id, s]));
  const orderStrategy = new Map(orders.map((o) => [o.id, o.strategy ?? null]));
  const best = new Map<string, SettingValue>();
  for (const r of rows) {
    const top = r.values.filter((v) => v.fills >= least && v.perContract != null).sort((a, b) => b.perContract! - a.perContract!)[0];
    if (top) {
      best.set(r.key, top);
    }
  }
  const value = new Map(rows.map((r) => [r.key, new Map(r.values.map((v) => [v.value, v]))]));
  return (f) => {
    const s = strategy.get(orderStrategy.get(f.order_id) ?? -1);
    if (!s) {
      return [];
    }
    const group = groupOf(f);
    const flat = effective(s, group === 'none' ? null : group);
    const out: { text: string; gap: number }[] = [];
    for (const [k, top] of best) {
      const mine = value.get(k)?.get(flat[k]);
      if (!mine || mine.value === top.value || mine.fills < least || mine.perContract == null) {
        continue;
      }
      const gap = (top.perContract! - mine.perContract) * 100;
      if (gap >= 0.5) {
        out.push({ text: `${k} ${mine.value} (${top.value} did ${gap.toFixed(1)}¢ a contract better)`, gap });
      }
    }
    return out.sort((a, b) => b.gap - a.gap).slice(0, 2).map((o) => o.text);
  };
}
