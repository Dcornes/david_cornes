import { computed, Injectable, OnDestroy, signal } from '@angular/core';
import type { Simulation } from './simulation';

/** One exchange's latest quote. Numbers are strings so they're never rounded. */
export interface ExchangeQuote {
  exchange: string;
  bid: string;
  bid_quantity: string;
  ask: string;
  ask_quantity: string;
  timestamp: string;
  /** Set when the prices were converted with an exchange rate, e.g. "THB". */
  converted_from?: string | null;
}

export interface BestPrice {
  price: string;
  quantity: string;
  exchange: string;
}

/** The largest crossing in the past hour: how far one exchange's bid was above another's ask. */
export interface CrossPeak {
  gap: string;
  bid: string;
  bid_exchange: string;
  ask: string;
  ask_exchange: string;
  at: string; // when
}

/** Sent by /api/quotes/stream whenever a price changes for a pair. */
export interface MarketSnapshot {
  symbol: string;
  exchanges: ExchangeQuote[];
  best_bid: BestPrice | null;
  best_ask: BestPrice | null;
  spread: string | null;
  crossed: boolean;
  /** The largest crossing in the past hour (while prices were streaming), or null. */
  max_cross?: CrossPeak | null;
}

/** Sent as an `update` event after the first snapshot: only what changed in a pair. */
export interface MarketUpdate {
  symbol: string;
  changed: ExchangeQuote[]; // exchanges whose quote changed (or that are new)
  removed: string[]; // exchanges that dropped out
  best_bid: BestPrice | null;
  best_ask: BestPrice | null;
  spread: string | null;
  crossed: boolean;
  max_cross?: CrossPeak | null;
}

/** One moment of a symbol's chart history: time (ms) and each exchange's [bid, ask]. */
export interface HistoryPoint {
  t: number;
  quotes: Record<string, [number | null, number | null]>;
  /** When this browser started this point from live prices (the newest such point moves with them
   *  for up to 10 s, then a new one starts); absent for points from the server. */
  since?: number;
}

export const HISTORY_MS = 60 * 60 * 1000; // the charts show the past hour
const SAMPLE_MS = 10_000; // a new point at most this often; the newest one follows live prices

/** -1 = last move was down, 1 = up, 0 = no move seen yet. */
export type Direction = -1 | 0 | 1;

export interface PriceMoves {
  bid: Direction;
  ask: Direction;
}

/** paused: the server ended the stream after two hours; it stays closed until resume(). */
export type StreamStatus = 'connecting' | 'live' | 'reconnecting' | 'paused';

/** quiet: connected, but the server has had no message from the exchange for a minute. */
export type FeedState = 'connecting' | 'live' | 'quiet' | 'reconnecting' | 'stopped';

/** Health of one exchange's feed on the server, sent as a `status` event. */
export interface FeedStatus {
  exchange: string;
  state: FeedState;
  message: string; // why it stopped, for reconnecting / stopped
  since: string; // when it entered this state
}

/** Live market snapshots from the backend's Server-Sent Events stream. Provide it per page. */
@Injectable()
export class MarketStream implements OnDestroy {
  private readonly snapshotsBySymbol = signal<Record<string, MarketSnapshot>>({});
  /** symbol -> exchange -> direction of the last bid/ask price change */
  private readonly movesBySymbol = signal<Record<string, Record<string, PriceMoves>>>({});
  /** exchange -> time of its newest quote (ms since epoch) */
  private readonly lastQuoteAt = signal<Record<string, number>>({});
  private source?: EventSource;
  private url = '/api/quotes/stream';
  /** Extra named events a page wants (e.g. the prediction markets page's `game`). */
  private readonly listeners: Record<string, (data: unknown) => void> = {};
  /** Closes the stream while the tab is hidden and reopens it when it's shown again. */
  private readonly onVisibilityChange = () => {
    if (document.hidden) {
      this.source?.close();
      this.source = undefined;
    } else if (!this.source && this.status() !== 'paused') {
      this.open(); // the server sends fresh full snapshots on connect
    }
  };

  readonly status = signal<StreamStatus>('connecting');
  readonly snapshots = computed(() =>
    Object.values(this.snapshotsBySymbol()).sort((a, b) => a.symbol.localeCompare(b.symbol)),
  );
  readonly crossed = computed(() => this.snapshots().filter((s) => s.crossed));
  readonly moves = this.movesBySymbol.asReadonly();
  readonly feeds = signal<FeedStatus[]>([]);
  /** symbol -> the past hour of each exchange's bid and ask, for the charts. */
  readonly history = signal<Record<string, HistoryPoint[]>>({});
  readonly lastUpdates = this.lastQuoteAt.asReadonly();
  /** Whether the prices are made up in the browser (simulate) rather than streamed from the server. */
  readonly simulated = signal(false);
  private stopSimulation?: () => void;

  /** Show made-up prices from a simulation instead of connecting to the server. */
  simulate(simulation: Simulation): void {
    this.simulated.set(true);
    this.status.set('live');
    this.stopSimulation?.();
    this.stopSimulation = simulation.start({
      receive: (snapshot) => this.receive(snapshot),
      feeds: this.feeds,
      history: this.history,
      emit: (event, data) => this.listeners[event]?.(data),
    });
  }

  connect(url = '/api/quotes/stream'): void {
    this.url = url;
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
    document.addEventListener('visibilitychange', this.onVisibilityChange);
    if (!document.hidden) {
      this.open();
    }
  }

  /** Also handle a named event the server sends on this stream. Call before connect(). */
  listen(event: string, handler: (data: unknown) => void): void {
    this.listeners[event] = handler;
  }

  /** Start streaming again after the server paused it. */
  resume(): void {
    this.status.set('connecting');
    if (!document.hidden) {
      this.open();
    }
  }

  private open(): void {
    this.source?.close();
    this.status.set('connecting');
    this.source = new EventSource(this.url);
    this.source.onopen = () => this.status.set('live');
    // EventSource reconnects by itself; just show that it's trying.
    this.source.onerror = () => this.status.set('reconnecting');
    this.source.onmessage = (event: MessageEvent<string>) => this.receive(JSON.parse(event.data));
    this.source.addEventListener('update', (event) => this.applyUpdate(JSON.parse((event as MessageEvent<string>).data)));
    this.source.addEventListener('status',(event) => this.feeds.set(JSON.parse((event as MessageEvent<string>).data)));
    // The past hour, sent once on connecting: [time ms, {exchange: [bid, ask]}] per symbol.
    this.source.addEventListener('history', (event) => {
      const raw: Record<string, [number, HistoryPoint['quotes']][]> = JSON.parse((event as MessageEvent<string>).data);
      const history: Record<string, HistoryPoint[]> = {};
      for (const [symbol, points] of Object.entries(raw)) {
        history[symbol] = points.map(([t, quotes]) => ({ t, quotes }));
      }
      this.history.set(history);
    });
    for (const [name, handler] of Object.entries(this.listeners)) {
      this.source.addEventListener(name, (event) => handler(JSON.parse((event as MessageEvent<string>).data)));
    }
    // Sent after two hours. Close now, or EventSource would reconnect by itself.
    this.source.addEventListener('paused', () => {
      this.source?.close();
      this.source = undefined;
      this.status.set('paused');
    });
  }

  /** Merge an update into the pair's last snapshot. The server always sends a full snapshot first. */
  applyUpdate(update: MarketUpdate): void {
    const previous = this.snapshotsBySymbol()[update.symbol];
    if (!previous) {
      return;
    }
    const quotes = new Map(previous.exchanges.map((q) => [q.exchange, q]));
    for (const exchange of update.removed) {
      quotes.delete(exchange);
    }
    for (const quote of update.changed) {
      quotes.set(quote.exchange, quote);
    }
    const { changed, removed, ...prices } = update;
    // Same order as the server's snapshots: by exchange name, ignoring case.
    const exchanges = [...quotes.values()].sort((a, b) => (a.exchange.toLowerCase() < b.exchange.toLowerCase() ? -1 : 1));
    this.receive({ ...prices, exchanges });
  }

  /** Add the snapshot's prices to its chart history: a new point every 10 s, else the newest moves. */
  private addToHistory(snapshot: MarketSnapshot, now = Date.now()): void {
    const quotes: HistoryPoint['quotes'] = {};
    for (const q of snapshot.exchanges) {
      quotes[q.exchange] = [toNumber(q.bid), toNumber(q.ask)];
    }
    this.history.update((all) => {
      const points = (all[snapshot.symbol] ?? []).filter((p) => p.t >= now - HISTORY_MS);
      const last = points[points.length - 1];
      const moving = last?.since !== undefined && now - last.since < SAMPLE_MS;
      const point: HistoryPoint = { t: now, quotes, since: moving ? last.since : now };
      return { ...all, [snapshot.symbol]: [...(moving ? points.slice(0, -1) : points), point] };
    });
  }

  receive(snapshot: MarketSnapshot): void {
    this.addToHistory(snapshot);
    const previous = this.snapshotsBySymbol()[snapshot.symbol];
    const oldMoves = this.movesBySymbol()[snapshot.symbol] ?? {};
    const newMoves: Record<string, PriceMoves> = {};
    for (const quote of snapshot.exchanges) {
      const before = previous?.exchanges.find((q) => q.exchange === quote.exchange);
      const kept = oldMoves[quote.exchange] ?? { bid: 0, ask: 0 };
      newMoves[quote.exchange] = {
        bid: direction(before?.bid, quote.bid, kept.bid),
        ask: direction(before?.ask, quote.ask, kept.ask),
      };
    }
    this.snapshotsBySymbol.update((all) => ({ ...all, [snapshot.symbol]: snapshot }));
    this.movesBySymbol.update((all) => ({ ...all, [snapshot.symbol]: newMoves }));
    this.lastQuoteAt.update((all) => {
      const next = { ...all };
      for (const quote of snapshot.exchanges) {
        next[quote.exchange] = Math.max(next[quote.exchange] ?? 0, Date.parse(quote.timestamp));
      }
      return next;
    });
  }

  ngOnDestroy(): void {
    document.removeEventListener('visibilitychange', this.onVisibilityChange);
    this.source?.close();
    this.stopSimulation?.();
  }
}

/** Which way a price moved; keeps the last direction when it hasn't changed. */
function direction(before: string | undefined, after: string, last: Direction): Direction {
  if (before === undefined || Number(before) === Number(after)) {
    return last;
  }
  return Number(after) > Number(before) ? 1 : -1;
}

function toNumber(value: string | null | undefined): number | null {
  if (value == null || value === '') {
    return null;
  }
  const n = Number(value);
  return Number.isFinite(n) ? n : null;
}
