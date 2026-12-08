import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, effect, input, OnInit, output, signal, untracked } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { GameInfo } from '../predictions-page/predictions-page';
import { PaperFill, Settlement } from '../predictions-page/paper';
import { ExtraMarket } from './market-picker';
import { quoteOf, withSettlements } from './trading-stats';

const PLATFORMS = ['Kalshi', 'Polymarket'] as const;
type Platform = (typeof PLATFORMS)[number];

/** A platform's holding in a market: YES contracts (below zero: NO), and what they cost on average (a YES price). */
export interface Holding {
  contracts: number;
  /** The average YES price paid (long) or sold at (short) for the contracts held. */
  average: number | null;
}

/** Each market's holding on each platform, from its fills' legs, oldest first: buying adds YES, selling takes it away (or adds NO). */
export function holdings(fills: PaperFill[]): Map<string, Record<Platform, Holding>> {
  const result = new Map<string, Record<Platform, Holding>>();
  for (const fill of fills) {
    for (const leg of fill.legs) {
      if (leg.platform !== 'Kalshi' && leg.platform !== 'Polymarket') {
        continue;
      }
      const entry = result.get(fill.symbol) ?? { Kalshi: { contracts: 0, average: null }, Polymarket: { contracts: 0, average: null } };
      const held = entry[leg.platform];
      const change = (leg.action === 'buy' ? 1 : -1) * fill.quantity;
      const after = held.contracts + change;
      if (Math.abs(after) < 1e-9) {
        entry[leg.platform] = { contracts: 0, average: null };
      } else if (held.contracts === 0 || Math.sign(after) !== Math.sign(held.contracts)) {
        entry[leg.platform] = { contracts: after, average: leg.price }; // a new holding (or turned round): at this leg's price
      } else if (Math.abs(after) > Math.abs(held.contracts)) {
        const average = ((held.average ?? leg.price) * Math.abs(held.contracts) + leg.price * Math.abs(change)) / Math.abs(after);
        entry[leg.platform] = { contracts: after, average }; // added to: the average moves
      } else {
        entry[leg.platform] = { contracts: after, average: held.average }; // partly closed: what's left cost the same
      }
      result.set(fill.symbol, entry);
    }
  }
  return result;
}

type Market = GameInfo | ExtraMarket;

interface Row {
  symbol: string;
  /** Its market has finished (or isn't listed now): shown only with "Show finished". */
  finished: boolean;
  title: string;
  kind: string;
  start: string | null;
  kalshi: Holding;
  polymarket: Holding;
  /** YES contracts not hedged: Kalshi's plus Polymarket's (0 when the legs cancel out). */
  unhedged: number;
  /** What the holdings have made or lost since bought, valued at each platform's mid now (null without prices). */
  value: number | null;
  /** Live: what the platforms themselves say is held (YES; NO below zero), null if not read. */
  exKalshi: number | null;
  exPolymarket: number | null;
}

/** The real accounts' positions as the server read them from both platforms (see /trading/positions/exchanges). */
export interface ExchangePositions {
  positions: Record<string, Partial<Record<Platform, number>>>;
  unmatched: Record<Platform, Record<string, number>>;
  errors: Partial<Record<Platform, string>>;
  at: string;
}

/** Whether the platform's own figure differs from the one worked out from the fills. */
export function differs(exchange: number | null, fills: number): boolean {
  return exchange != null && Math.abs(exchange - fills) > 1e-6;
}

const SORTS = {
  symbol: (r: Row) => r.symbol,
  start: (r: Row) => r.start,
  kalshi: (r: Row) => r.kalshi.contracts,
  polymarket: (r: Row) => r.polymarket.contracts,
  unhedged: (r: Row) => r.unhedged,
  value: (r: Row) => r.value,
  exKalshi: (r: Row) => r.exKalshi,
  exPolymarket: (r: Row) => r.exPolymarket,
} satisfies Record<string, (r: Row) => string | number | null>;
type SortKey = keyof typeof SORTS;

/**
 * The positions tab: the contracts held now on each platform, market by market, for the markets still
 * live (games on show and their extra markets that haven't finished, and Bitcoin's that haven't settled).
 * Worked out from every fill since the paper accounts' last reset (read from the database, see the
 * analytics) plus any newer ones on show, live or paper as the rest of the screen is.
 */
@Component({
  selector: 'app-positions-view',
  imports: [DatePipe, DecimalPipe],
  template: `
    <div class="positions">
      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search positions" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyUnhedged()" (change)="onlyUnhedged.set($any($event.target).checked)" /> Unhedged only</label>
        <label title="Also list markets held that have finished (settled, or not listed any more)"><input type="checkbox" [checked]="showFinished()" (change)="showFinished.set($any($event.target).checked)" /> Show finished</label>
        <button type="button" class="refresh" (click)="load()" [disabled]="loading()">{{ loading() ? 'Reading…' : 'Refresh' }}</button>
        @if (live() && exchange(); as ex) {
          <span class="muted" [title]="'Read from Kalshi and Polymarket US at ' + (ex.at | date: 'h:mm:ss a')">Platforms read {{ ex.at | date: 'h:mm:ss a' }}</span>
          @for (e of exchangeErrors(); track e) { <span class="error" role="alert">{{ e }}</span> }
          @if (unmatched(); as u) { <span class="warn" [title]="u.list">{{ u.count }} held in markets not listed here</span> }
        }
        @if (mismatches()) {
          <span class="error" role="alert">{{ mismatches() }} market{{ mismatches() === 1 ? '' : 's' }} where a platform disagrees with the fills</span>
        }
        <span class="muted">
          {{ liveCount() }} live market{{ liveCount() === 1 ? '' : 's' }} held ({{ live() ? 'live' : 'paper' }})
          @if (finished()) { · {{ finished() }} in finished markets{{ showFinished() ? '' : ', not shown' }} }
        </span>
        @if (error()) {
          <span class="error" role="alert">{{ error() }}</span>
        }
      </div>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              @for (c of shownColumns(); track c.key) {
                <th scope="col" [class.name]="c.key === 'symbol'" [attr.aria-sort]="ariaSort(c.key)" [title]="c.title ?? ''">
                  <button type="button" class="sort" (click)="sortBy(c.key)" [title]="'Sort by ' + c.label">
                    {{ c.label }}<span class="arrowhead" aria-hidden="true">{{ sort()?.key === c.key ? (sort()!.up ? '▲' : '▼') : '' }}</span>
                  </button>
                </th>
              }
            </tr>
          </thead>
          <tbody>
            @for (r of rows(); track r.symbol) {
              <tr [class.unhedged]="r.unhedged !== 0" [class.finished]="r.finished">
                <th scope="row" class="name">
                  <button type="button" class="link" (click)="open.emit(r.symbol)" [title]="'Show ' + r.symbol + ' on the trading screen'">{{ r.symbol }}</button>
                  <span class="muted kind">{{ r.kind }}</span>
                </th>
                <td>{{ r.finished ? 'finished' : r.start ? (r.start | date: 'EEE MMM d, h:mm a') : '–' }}</td>
                <td>{{ holding(r.kalshi) }}</td>
                <td>{{ holding(r.polymarket) }}</td>
                @if (live()) {
                  <td [class.error]="isOff(r.exKalshi, r.kalshi.contracts)" [title]="isOff(r.exKalshi, r.kalshi.contracts) ? 'Kalshi says this, the fills say ' + r.kalshi.contracts : ''">{{ exchangeCount(r.exKalshi) }}</td>
                  <td [class.error]="isOff(r.exPolymarket, r.polymarket.contracts)" [title]="isOff(r.exPolymarket, r.polymarket.contracts) ? 'Polymarket US says this, the fills say ' + r.polymarket.contracts : ''">{{ exchangeCount(r.exPolymarket) }}</td>
                }
                <td [class.warn]="r.unhedged !== 0">{{ r.unhedged === 0 ? 'hedged' : signed(r.unhedged) + ' YES' }}</td>
                <td [class.pos]="(r.value ?? 0) > 0" [class.neg]="(r.value ?? 0) < 0">{{ r.value == null ? '–' : (r.value | number: '1.2-2') }}</td>
              </tr>
            } @empty {
              <tr><td [attr.colspan]="shownColumns().length" class="muted">{{ loading() ? 'Reading the fills…' : search() || onlyUnhedged() ? 'No positions match.' : 'No positions in live markets.' }}</td></tr>
            }
          </tbody>
          @if (rows().length) {
            <tfoot>
              <tr>
                <th scope="row" class="name" colspan="2">All ({{ totals().contracts | number: '1.0-0' }} contracts held across both platforms)</th>
                <td></td>
                <td></td>
                @if (live()) { <td></td><td></td> }
                <td [class.warn]="totals().unhedged !== 0">{{ totals().unhedged === 0 ? 'hedged' : (totals().unhedged | number: '1.0-0') + ' unhedged' }}</td>
                <td [class.pos]="totals().value > 0" [class.neg]="totals().value < 0">{{ totals().value | number: '1.2-2' }}</td>
              </tr>
            </tfoot>
          }
        </table>
      </div>
      <p class="muted note">
        Contracts held on each platform (YES, or NO when sold short) and their average price. Unhedged is the YES left over once both
        platforms' holdings are added up (0: one cancels the other). Value is what they've made or lost since bought, at each platform's mid
        now, before fees (which were paid as they filled).
        @if (live()) {
          Live, the Kalshi and Polymarket US columns are what the platforms themselves say the account holds (read when this tab opens and on
          Refresh), in red where they differ from the fills.
        }
      </p>
    </div>
  `,
  styles: `
    .positions { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .tools input[type='search'] { min-width: 16rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .refresh { padding: 0.2rem 0.8rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; cursor: pointer; }
    .error { color: #e34948; }
    .scroll { overflow: auto; max-height: 70vh; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.3rem 0.6rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    tfoot th, tfoot td { position: sticky; bottom: 0; background: var(--surface); font-weight: 700; border-top: 1px solid var(--line); }
    th[scope='row'] { font-weight: 400; }
    .name { text-align: left; }
    .sort { padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 600; cursor: pointer; white-space: nowrap; }
    .sort:hover { color: var(--text); }
    .sort:focus-visible { outline: 2px solid var(--accent); }
    .arrowhead { display: inline-block; min-width: 0.8em; margin-left: 0.2em; font-size: 0.6rem; }
    .link { padding: 0; border: 0; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
    .link:hover { color: var(--accent); text-decoration: underline; }
    .kind { margin-left: 0.4rem; font-size: 0.7rem; }
    .warn { color: #d4a017; font-weight: 600; }
    .pos { color: #2e9e5b; }
    .neg { color: #e34948; }
    tr.finished { opacity: 0.6; }
    .note { margin: 0; max-width: 60rem; font-size: 0.75rem; }
  `,
})
export class PositionsView implements OnInit {
  /** The fills on show (live or paper, as the screen is), newest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly live = input(false);
  /** Finished markets closed at their results: no longer held. */
  readonly settlements = input<Settlement[]>([]);
  /** The markets still live: the games on show and the extra markets streamed that haven't finished. */
  readonly markets = input<Market[]>([]);
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  /** Show a market on the trading screen. */
  readonly open = output<string>();

  /** Every fill since the paper accounts' last reset (and every live one), from the database. */
  private readonly review = signal<PaperFill[] | null>(null);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly search = signal('');
  protected readonly onlyUnhedged = signal(false);
  protected readonly showFinished = signal(false);
  /** Live: the real accounts' positions, read from both platforms. */
  protected readonly exchange = signal<ExchangePositions | null>(null);
  protected readonly sort = signal<{ key: SortKey; up: boolean } | null>(null);

  protected readonly columns: { key: SortKey; label: string; title?: string }[] = [
    { key: 'symbol', label: 'Market' },
    { key: 'start', label: 'Starts / settles', title: "The game's start, or a Bitcoin market's settling time" },
    { key: 'kalshi', label: 'Kalshi', title: 'Contracts held on Kalshi @ their average price' },
    { key: 'polymarket', label: 'Polymarket', title: 'Contracts held on Polymarket @ their average price' },
    { key: 'unhedged', label: 'Unhedged', title: "YES left over once both platforms' holdings are added up" },
    { key: 'value', label: 'Value at mids', title: "What they've made or lost since bought, at each platform's mid now (before fees)" },
  ];
  /** Live, with the platforms' own figures after the ones from the fills. */
  protected readonly shownColumns = computed(() => {
    if (!this.live()) {
      return this.columns;
    }
    const at = this.columns.findIndex((c) => c.key === 'polymarket') + 1;
    return [
      ...this.columns.slice(0, at),
      { key: 'exKalshi' as SortKey, label: 'Kalshi says', title: 'Contracts the Kalshi account holds, as Kalshi says (YES; NO below zero)' },
      { key: 'exPolymarket' as SortKey, label: 'Polymarket US says', title: 'Contracts the Polymarket US account holds, as it says (YES of this side; NO below zero)' },
      ...this.columns.slice(at),
    ];
  });
  protected readonly exchangeErrors = computed(() =>
    Object.entries(this.exchange()?.errors ?? {}).map(([platform, why]) => `${platform}: ${why}`),
  );
  protected readonly unmatched = computed(() => {
    const u = this.exchange()?.unmatched;
    const all = u ? [...Object.entries(u.Kalshi ?? {}), ...Object.entries(u.Polymarket ?? {})] : [];
    return all.length ? { count: all.length, list: all.map(([id, n]) => `${id}: ${n}`).join('\n') } : null;
  });
  protected readonly mismatches = computed(() =>
    this.live() ? this.rows().filter((r) => differs(r.exKalshi, r.kalshi.contracts) || differs(r.exPolymarket, r.polymarket.contracts)).length : 0,
  );

  /** The review's fills of the mode on show, with any newer ones on show, oldest first. */
  private readonly allFills = computed(() => {
    const review = this.review();
    const shown = [...this.fills()].reverse();
    if (!review) {
      return withSettlements(shown, this.settlements());
    }
    const seen = new Set(review.map((f) => f.trade_id));
    const all = [...review.filter((f) => !!f.live === this.live()), ...shown.filter((f) => !f.trade_id || !seen.has(f.trade_id))];
    return withSettlements(all.sort((a, b) => a.at.localeCompare(b.at)), this.settlements());
  });

  /** Every market held (contracts on either platform), live or finished. */
  private readonly held = computed(() =>
    [...holdings(this.allFills())].filter(([, h]) => h.Kalshi.contracts !== 0 || h.Polymarket.contracts !== 0),
  );

  /** The live markets by symbol (Bitcoin's only until they settle). */
  private readonly liveMarkets = computed(() => {
    const now = new Date().toISOString();
    return new Map(
      this.markets()
        .filter((m) => !(m as ExtraMarket).expired && !((m as ExtraMarket).group === 'BTC' && (m.start ?? '') <= now))
        .map((m) => [m.symbol, m]),
    );
  });

  /** Markets held that aren't live any more (finished, or not listed now). */
  protected readonly finished = computed(() => this.held().filter(([symbol]) => !this.liveMarkets().has(symbol)).length);
  protected readonly liveCount = computed(() => this.held().length - this.finished());

  protected readonly rows = computed<Row[]>(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const live = this.liveMarkets();
    const rows: Row[] = [];
    const exchange = this.live() ? this.exchange() : null;
    const empty: Record<Platform, Holding> = { Kalshi: { contracts: 0, average: null }, Polymarket: { contracts: 0, average: null } };
    const held = new Map(this.held());
    for (const symbol of Object.keys(exchange?.positions ?? {})) {
      if (!held.has(symbol)) {
        held.set(symbol, empty); // held on a platform with no fills here
      }
    }
    for (const [symbol, h] of held) {
      const market = live.get(symbol);
      if (!market && !this.showFinished()) {
        continue;
      }
      const unhedged = Math.round((h.Kalshi.contracts + h.Polymarket.contracts) * 1e6) / 1e6;
      const row: Row = {
        symbol,
        finished: !market,
        title: market?.title ?? '',
        kind: market ? ((market as ExtraMarket).kind ?? 'Winner') : '',
        start: market?.start ?? null,
        kalshi: h.Kalshi,
        polymarket: h.Polymarket,
        unhedged,
        value: market ? this.value(symbol, h) : null,
        // read, and nothing listed for a platform: it holds none there
        exKalshi: exchange && !exchange.errors.Kalshi ? (exchange.positions[symbol]?.Kalshi ?? 0) : null,
        exPolymarket: exchange && !exchange.errors.Polymarket ? (exchange.positions[symbol]?.Polymarket ?? 0) : null,
      };
      if ((this.onlyUnhedged() && unhedged === 0) || !words.every((w) => `${symbol} ${row.title} ${row.kind}`.toLowerCase().includes(w))) {
        continue;
      }
      rows.push(row);
    }
    const sort = this.sort();
    if (!sort) {
      // live first, soonest first; then the finished ones
      return rows.sort((a, b) => Number(a.finished) - Number(b.finished) || (a.start ?? '').localeCompare(b.start ?? '') || a.symbol.localeCompare(b.symbol));
    }
    const read: (r: Row) => string | number | null = SORTS[sort.key];
    return rows.sort((a, b) => {
      const x = read(a);
      const y = read(b);
      if (x == null || y == null) {
        return x == null && y == null ? 0 : x == null ? 1 : -1; // no value: last, whichever way
      }
      const by = typeof x === 'string' ? x.localeCompare(y as string) : x - (y as number);
      return sort.up ? by : -by;
    });
  });

  protected readonly totals = computed(() =>
    this.rows().reduce(
      (t, r) => ({
        contracts: t.contracts + Math.abs(r.kalshi.contracts) + Math.abs(r.polymarket.contracts),
        unhedged: t.unhedged + r.unhedged,
        value: t.value + (r.value ?? 0),
      }),
      { contracts: 0, unhedged: 0, value: 0 },
    ),
  );

  constructor() {
    let wasLive = false;
    effect(() => {
      const live = this.live();
      if (live && !wasLive && untracked(() => this.review()) !== null) {
        void this.loadExchange(); // switched to live with this tab open: read the platforms now
      }
      wasLive = live;
    });
  }

  ngOnInit(): void {
    void this.load();
  }

  /** Read every fill from the database (the screen itself only keeps the latest), and live, the platforms' own positions. */
  protected async load(): Promise<void> {
    this.loading.set(true);
    if (this.live()) {
      void this.loadExchange();
    }
    try {
      const response = await fetch('/api/predictions/trading/review');
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.review.set(body.fills as PaperFill[]);
      this.error.set('');
    } catch (error) {
      this.error.set(`Couldn't read every fill (${(error as Error).message}): from the latest fills only`);
    } finally {
      this.loading.set(false);
    }
  }

  private async loadExchange(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/positions/exchanges');
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.exchange.set(body as ExchangePositions);
    } catch (error) {
      const why = `Couldn't read them (${(error as Error).message})`;
      this.exchange.set({ positions: {}, unmatched: { Kalshi: {}, Polymarket: {} }, errors: { Kalshi: why, Polymarket: why }, at: new Date().toISOString() });
    }
  }

  protected isOff(exchange: number | null, fills: number): boolean {
    return differs(exchange, fills);
  }

  protected exchangeCount(value: number | null): string {
    if (value == null) {
      return '–';
    }
    return value === 0 ? '0' : `${Math.abs(value).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${value > 0 ? 'YES' : 'NO'}`;
  }

  /** The holdings' gain or loss at each platform's mid now (YES terms: a short holding gains as the price falls). */
  private value(symbol: string, h: Record<Platform, Holding>): number | null {
    const snapshot = this.snapshots().get(symbol);
    let total = 0;
    for (const platform of PLATFORMS) {
      const held = h[platform];
      if (held.contracts === 0) {
        continue;
      }
      const q = quoteOf(snapshot, platform);
      if (q.bid == null || q.ask == null || held.average == null) {
        return null;
      }
      total += held.contracts * ((q.bid + q.ask) / 2 - held.average);
    }
    return total;
  }

  protected holding(h: Holding): string {
    if (h.contracts === 0) {
      return '–';
    }
    const side = h.contracts > 0 ? 'YES' : 'NO';
    // a NO holding's price is shown as NO's: 1 − the YES price it was sold at
    const price = h.average == null ? null : h.contracts > 0 ? h.average : 1 - h.average;
    const count = Math.abs(h.contracts).toLocaleString(undefined, { maximumFractionDigits: 2 });
    return `${count} ${side}${price == null ? '' : ' @ ' + price.toFixed(price * 100 % 1 ? 3 : 2)}`;
  }

  protected signed(value: number): string {
    return `${value > 0 ? '+' : ''}${value.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
  }

  protected sortBy(key: SortKey): void {
    const now = this.sort();
    const first = key === 'symbol' || key === 'start';
    if (now?.key !== key) {
      this.sort.set({ key, up: first });
    } else if (now.up === first) {
      this.sort.set({ key, up: !first });
    } else {
      this.sort.set(null);
    }
  }

  protected ariaSort(key: SortKey): string | null {
    const now = this.sort();
    return now?.key === key ? (now.up ? 'ascending' : 'descending') : null;
  }
}
