import { computed, signal } from '@angular/core';
import { BestPrice, MarketSnapshot } from '../shared/markets/market-stream';
import { crossProfit, TakerRates } from './fees';

/**
 * The crossings seen since the page was opened: for the crossings log and the summary. Only kept in the browser while the page is open, and only used in
 * simulated mode (real platforms' terms may not allow keeping their prices).
 */

/** One crossing: from when a game's best bid went above its best ask until it didn't. */
export interface Crossing {
  symbol: string;
  start: number; // ms
  end: number | null; // null while it lasts
  /** The best bid and ask when it started: what trading it as soon as it appeared would get. */
  bid: BestPrice;
  ask: BestPrice;
  /** Its largest price difference while it lasted, in dollars per contract. */
  largest: number;
}

/** A game's (or every game's) crossings, and what trading each once when it started would make. */
export interface CrossingTotals {
  crossings: number;
  /** Those that would still make money after both fees (if the fees are known). */
  profitable: number;
  withoutFees: number;
  /** Null if a crossing's platform fees aren't known. */
  withFees: number | null;
}

export const LOG_SIZE = 50; // the newest crossings kept in the log

export class CrossingTracker {
  /** The newest first, at most LOG_SIZE (the totals still count older ones). */
  readonly log = signal<Crossing[]>([]);
  /** When the latest prices arrived, so a crossing that's still going knows how long it's lasted. */
  readonly now = signal(0);
  private readonly all = signal<Crossing[]>([]);
  private readonly open = new Map<string, Crossing>();
  private readonly last = new Map<string, MarketSnapshot>();

  /** Note a game's latest prices, seen at time `at`. The same snapshot twice is only noted once. */
  observe(snapshot: MarketSnapshot, at: number): void {
    if (this.last.get(snapshot.symbol) === snapshot) {
      return;
    }
    this.last.set(snapshot.symbol, snapshot);
    this.now.set(Math.max(this.now(), at));
    const { symbol, crossed, best_bid: bid, best_ask: ask } = snapshot;

    const current = this.open.get(symbol);
    if (crossed && bid && ask) {
      const gap = Number(bid.price) - Number(ask.price);
      if (current) {
        this.replace(current, { ...current, largest: Math.max(current.largest, gap) });
      } else {
        const crossing: Crossing = { symbol, start: at, end: null, bid, ask, largest: gap };
        this.open.set(symbol, crossing);
        this.all.update((list) => [crossing, ...list]);
      }
    } else if (current) {
      this.replace(current, { ...current, end: at });
      this.open.delete(symbol);
    }
    this.log.set(this.all().slice(0, LOG_SIZE));
  }

  /** Each game's totals (for those that have crossed), and every game's together (under the key ''). */
  totals(ratesFor: (symbol: string) => TakerRates | undefined) {
    return computed(() => {
      const all = this.all();
      const bySymbol: Record<string, CrossingTotals> = { '': this.sum(all, ratesFor) };
      for (const symbol of new Set(all.map((c) => c.symbol))) {
        bySymbol[symbol] = this.sum(all.filter((c) => c.symbol === symbol), ratesFor);
      }
      return bySymbol;
    });
  }

  private sum(crossings: Crossing[], ratesFor: (symbol: string) => TakerRates | undefined): CrossingTotals {
    let withoutFees = 0;
    let withFees: number | null = 0;
    let profitable = 0;
    for (const c of crossings) {
      const p = crossProfit(c.bid, c.ask, ratesFor(c.symbol));
      if (!p) {
        continue;
      }
      withoutFees += p.withoutFees;
      if (p.withFees === null || withFees === null) {
        withFees = null;
      } else {
        withFees += p.withFees;
        if (Math.round(p.withFees * 100) > 0) {
          profitable++;
        }
      }
    }
    return { crossings: crossings.length, profitable, withoutFees, withFees };
  }

  private replace(old: Crossing, next: Crossing): void {
    this.all.update((list) => list.map((c) => (c === old ? next : c)));
    if (this.open.get(old.symbol) === old) {
      this.open.set(old.symbol, next);
    }
  }
}
