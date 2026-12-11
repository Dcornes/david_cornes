import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, effect, inject, input, OnInit, output, signal, untracked } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { GameInfo } from '../predictions-page/predictions-page';
import { PaperFill, Settlement } from '../predictions-page/paper';
import { ExtraMarket } from './market-picker';
import { legQuantity, quoteOf, withSettlements } from './trading-stats';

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
      const change = (leg.action === 'buy' ? 1 : -1) * legQuantity(fill, leg);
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
  /** Held on a platform in a market not listed here (live, from the platform's own positions). */
  unlisted: boolean;
  title: string;
  kind: string;
  start: string | null;
  /** From the fills here: contracts and their average price. */
  fills: Record<Platform, Holding>;
  /** Live: what the platforms themselves say is held (YES; NO below zero), null if not read. */
  exchange: Record<Platform, number | null>;
  /** What's held: the platform's own figure when read (it counts trades made on its site too), else the fills'. */
  held: Record<Platform, number>;
  /** YES contracts not hedged: what's held on Kalshi plus on Polymarket (0 when they cancel out). */
  unhedged: number;
  /** Each platform's holding's gain or loss since bought, at its mid now (null without prices or an average). */
  value: Record<Platform, number | null>;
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
  held: (r: Row, p: Platform) => r.held[p],
  average: (r: Row, p: Platform) => r.fills[p].average,
  fills: (r: Row, p: Platform) => r.fills[p].contracts,
  other: (r: Row, p: Platform) => r.held[other(p)],
  unhedged: (r: Row) => r.unhedged,
  value: (r: Row, p: Platform) => r.value[p],
} satisfies Record<string, (r: Row, p: Platform) => string | number | null>;
type SortKey = keyof typeof SORTS;

function other(p: Platform): Platform {
  return p === 'Kalshi' ? 'Polymarket' : 'Kalshi';
}

/** How often the platforms' own positions are read again while the tab is open (live). */
const EXCHANGE_REFRESH_MS = 15_000;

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
      @for (platform of platforms; track platform) {
        @let list = tableRows()[platform];
        <section class="platform" [attr.aria-labelledby]="'positions-' + platform">
          <h3 [id]="'positions-' + platform">{{ platform === 'Polymarket' ? 'Polymarket US' : 'Kalshi' }} <span class="muted">{{ list.length }} market{{ list.length === 1 ? '' : 's' }}</span></h3>
          <div class="scroll">
            <table>
              <thead>
                <tr>
                  @for (c of shownColumns(); track c.key) {
                    <th scope="col" [class.name]="c.key === 'symbol'" [attr.aria-sort]="ariaSort(c.key)" [title]="c.title ?? ''">
                      <button type="button" class="sort" (click)="sortBy(c.key)" [title]="'Sort by ' + c.label">
                        {{ c.key === 'other' ? (platform === 'Kalshi' ? 'Polymarket' : 'Kalshi') : c.label }}<span class="arrowhead" aria-hidden="true">{{ sort()?.key === c.key ? (sort()!.up ? '▲' : '▼') : '' }}</span>
                      </button>
                    </th>
                  }
                </tr>
              </thead>
              <tbody>
                @for (r of list; track r.symbol) {
                  @let off = live() && isOff(r.exchange[platform], r.fills[platform].contracts);
                  <tr [class.unhedged]="r.unhedged !== 0" [class.finished]="r.finished">
                    <th scope="row" class="name">
                      @if (r.unlisted) {
                        {{ r.symbol }} <span class="warn kind" title="Held on the platform in a market not listed on this screen">not listed here</span>
                      } @else {
                        <button type="button" class="link" (click)="open.emit(r.symbol)" [title]="'Show ' + r.symbol + ' on the trading screen'">{{ r.symbol }}</button>
                        <span class="muted kind">{{ r.kind }}</span>
                      }
                    </th>
                    <td>{{ r.unlisted ? '–' : r.finished ? 'finished' : r.start ? (r.start | date: 'EEE MMM d, h:mm a') : '–' }}</td>
                    <td class="held" [class.error]="off">{{ count(r.held[platform]) }}</td>
                    <td>{{ average(r.fills[platform]) }}</td>
                    @if (live()) {
                      <td [class.error]="off" [title]="off ? 'The platform says ' + count(r.exchange[platform]) + '; orders sent from here add up to ' + count(r.fills[platform].contracts) + ' (the rest: trades on its own site, or a leg not recorded)' : ''">
                        {{ count(r.fills[platform].contracts) }}@if (off) { <span class="diff">(+{{ count(r.held[platform] - r.fills[platform].contracts) }} elsewhere)</span> }
                      </td>
                    }
                    <td class="muted">{{ count(r.held[other(platform)]) }}</td>
                    <td [class.warn]="r.unhedged !== 0">{{ r.unhedged === 0 ? 'hedged' : signed(r.unhedged) + ' YES' }}</td>
                    <td [class.pos]="(r.value[platform] ?? 0) > 0" [class.neg]="(r.value[platform] ?? 0) < 0">{{ r.value[platform] == null ? '–' : (r.value[platform] | number: '1.2-2') }}</td>
                  </tr>
                } @empty {
                  <tr><td [attr.colspan]="shownColumns().length" class="muted">{{ loading() ? 'Reading the fills…' : search() || onlyUnhedged() ? 'No positions match.' : 'Nothing held on ' + platform + ' in live markets.' }}</td></tr>
                }
              </tbody>
              @if (list.length) {
                <tfoot>
                  <tr>
                    <th scope="row" class="name" colspan="2">All</th>
                    <td>{{ totals()[platform].contracts | number: '1.0-2' }} contracts</td>
                    <td></td>
                    @if (live()) { <td></td> }
                    <td></td>
                    <td></td>
                    <td [class.pos]="totals()[platform].value > 0" [class.neg]="totals()[platform].value < 0">{{ totals()[platform].value | number: '1.2-2' }}</td>
                  </tr>
                </tfoot>
              }
            </table>
          </div>
        </section>
      }
      <p class="muted note">
        A row for each market held on the platform: the contracts held (YES, or NO when sold short), their average price from the orders sent
        here, the other platform's holding in the same market, and the YES left unhedged once both are added up (0: one cancels the other).
        Value is what the holding has made or lost since bought, at the platform's mid now, before fees.
        @if (live()) {
          Live, Held is what the platform itself says the account holds (read every {{ refreshSeconds }}s and on Refresh), so trades made on
          Kalshi's or Polymarket's own sites count too; "From orders here" is what this screen's fills add up to, in red where it differs.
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
    .platform h3 { margin: 0.25rem 0 0.35rem; font-size: 0.9rem; }
    .platform h3 .muted { font-weight: 400; font-size: 0.75rem; }
    .platform .scroll { max-height: 45vh; }
    td.held { font-weight: 600; }
    .diff { margin-left: 0.3rem; font-size: 0.68rem; }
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

  protected readonly platforms = PLATFORMS;
  protected readonly other = other;
  protected readonly refreshSeconds = EXCHANGE_REFRESH_MS / 1000;
  protected readonly columns: { key: SortKey; label: string; title?: string }[] = [
    { key: 'symbol', label: 'Market' },
    { key: 'start', label: 'Starts / settles', title: "The game's start, or a Bitcoin market's settling time" },
    { key: 'held', label: 'Held', title: 'Contracts held on this platform (live: as the platform says, trades on its own site included)' },
    { key: 'average', label: 'Avg price', title: 'Their average price, from the orders sent here (NO priced as NO)' },
    { key: 'other', label: 'Other platform', title: "The other platform's holding in the same market" },
    { key: 'unhedged', label: 'Unhedged', title: "YES left over once both platforms' holdings are added up" },
    { key: 'value', label: 'Value at mid', title: "What this holding has made or lost since bought, at this platform's mid now (before fees)" },
  ];
  /** Live, with what the orders sent from here add up to after the platform's own figure. */
  protected readonly shownColumns = computed(() => {
    if (!this.live()) {
      return this.columns;
    }
    const at = this.columns.findIndex((c) => c.key === 'average') + 1;
    return [
      ...this.columns.slice(0, at),
      { key: 'fills' as SortKey, label: 'From orders here', title: "What this screen's fills add up to on this platform (red where the platform says otherwise)" },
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
    this.live() ? this.rows().filter((r) => PLATFORMS.some((p) => differs(r.exchange[p], r.fills[p].contracts))).length : 0,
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
        held.set(symbol, empty); // held on a platform with no fills here (traded on its own site)
      }
    }
    const read = (platform: Platform, symbol: string): number | null =>
      exchange && !exchange.errors[platform] ? (exchange.positions[symbol]?.[platform] ?? 0) : null;
    for (const [symbol, h] of held) {
      const market = live.get(symbol);
      if (!market && !this.showFinished()) {
        continue;
      }
      const ex = { Kalshi: read('Kalshi', symbol), Polymarket: read('Polymarket', symbol) };
      rows.push(this.row(symbol, market, h, ex, false));
    }
    if (exchange) {
      for (const platform of PLATFORMS) {
        for (const [id, count] of Object.entries(exchange.unmatched?.[platform] ?? {})) {
          const ex = { Kalshi: null, Polymarket: null, [platform]: count } as Record<Platform, number | null>;
          rows.push(this.row(id, undefined, empty, ex, true));
        }
      }
    }
    return rows.filter((r) => !(this.onlyUnhedged() && r.unhedged === 0)
      && words.every((w) => `${r.symbol} ${r.title} ${r.kind}`.toLowerCase().includes(w)));
  });

  /** Each platform's table: the markets held on it, sorted. */
  protected readonly tableRows = computed(() => {
    const result = {} as Record<Platform, Row[]>;
    for (const platform of PLATFORMS) {
      result[platform] = this.sorted(this.rows().filter((r) => Math.abs(r.held[platform]) > 1e-9 || Math.abs(r.fills[platform].contracts) > 1e-9), platform);
    }
    return result;
  });

  protected readonly totals = computed(() => {
    const result = {} as Record<Platform, { contracts: number; value: number }>;
    for (const platform of PLATFORMS) {
      result[platform] = this.tableRows()[platform].reduce(
        (t, r) => ({ contracts: t.contracts + Math.abs(r.held[platform]), value: t.value + (r.value[platform] ?? 0) }),
        { contracts: 0, value: 0 },
      );
    }
    return result;
  });

  private row(symbol: string, market: Market | undefined, fills: Record<Platform, Holding>, exchange: Record<Platform, number | null>, unlisted: boolean): Row {
    const held = { Kalshi: exchange.Kalshi ?? fills.Kalshi.contracts, Polymarket: exchange.Polymarket ?? fills.Polymarket.contracts };
    const value = {} as Record<Platform, number | null>;
    for (const platform of PLATFORMS) {
      // the average is the fills'; a holding the fills don't account for has none
      value[platform] = market && Math.abs(held[platform] - fills[platform].contracts) < 1e-6 ? this.value(symbol, platform, fills[platform]) : held[platform] === 0 ? 0 : null;
    }
    return {
      symbol,
      finished: !market && !unlisted,
      unlisted,
      title: market?.title ?? '',
      kind: market ? ((market as ExtraMarket).kind ?? 'Winner') : '',
      start: market?.start ?? null,
      fills,
      exchange,
      held,
      unhedged: Math.round((held.Kalshi + held.Polymarket) * 1e6) / 1e6,
      value,
    };
  }

  private sorted(rows: Row[], platform: Platform): Row[] {
    const sort = this.sort();
    if (!sort) {
      // live first, soonest first; then the finished ones, then those not listed here
      return rows.sort((a, b) => Number(a.unlisted) - Number(b.unlisted) || Number(a.finished) - Number(b.finished)
        || (a.start ?? '').localeCompare(b.start ?? '') || a.symbol.localeCompare(b.symbol));
    }
    const read: (r: Row, p: Platform) => string | number | null = SORTS[sort.key];
    return rows.sort((a, b) => {
      const x = read(a, platform);
      const y = read(b, platform);
      if (x == null || y == null) {
        return x == null && y == null ? 0 : x == null ? 1 : -1; // no value: last, whichever way
      }
      const by = typeof x === 'string' ? x.localeCompare(y as string) : x - (y as number);
      return sort.up ? by : -by;
    });
  }

  constructor() {
    let wasLive = false;
    effect(() => {
      const live = this.live();
      if (live && !wasLive && untracked(() => this.review()) !== null) {
        void this.loadExchange(); // switched to live with this tab open: read the platforms now
      }
      wasLive = live;
    });
    // live: read the platforms again now and then, so trades on their own sites show
    const timer = setInterval(() => {
      if (this.live() && !document.hidden) {
        void this.loadExchange();
      }
    }, EXCHANGE_REFRESH_MS);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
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

  /** A platform's holding's gain or loss at its mid now (YES terms: a short holding gains as the price falls). */
  private value(symbol: string, platform: Platform, held: Holding): number | null {
    if (held.contracts === 0) {
      return 0;
    }
    const q = quoteOf(this.snapshots().get(symbol), platform);
    if (q.bid == null || q.ask == null || held.average == null) {
      return null;
    }
    return held.contracts * ((q.bid + q.ask) / 2 - held.average);
  }

  protected count(value: number | null): string {
    if (value == null) {
      return '–';
    }
    return Math.abs(value) < 1e-9 ? '0' : `${Math.abs(value).toLocaleString(undefined, { maximumFractionDigits: 2 })} ${value > 0 ? 'YES' : 'NO'}`;
  }

  /** The average price paid, NO's priced as NO (1 − the YES price sold at). */
  protected average(h: Holding): string {
    if (h.contracts === 0 || h.average == null) {
      return '–';
    }
    const price = h.contracts > 0 ? h.average : 1 - h.average;
    return price.toFixed(price * 100 % 1 ? 3 : 2);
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
