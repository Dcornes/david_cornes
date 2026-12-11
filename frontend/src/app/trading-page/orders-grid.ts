import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, output, signal } from '@angular/core';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { Estimate } from './trading-stats';

const LIMIT = 10; // working orders and fills shown per contract until "Show all"

/** The grid's columns that sort, and what each sorts by. */
/** A contract's latest activity: its newest working order or fill (ISO time, '' if none). */
export function lastActivity(g: GridInstrument): string {
  let last = '';
  for (const w of g.working) {
    last = w.order.placed > last ? w.order.placed : last;
  }
  for (const f of g.fills) {
    last = f.at > last ? f.at : last;
  }
  return last;
}

const SORTS = {
  symbol: (g: GridInstrument) => g.symbol,
  last: (g: GridInstrument) => lastActivity(g),
  working: (g: GridInstrument) => g.working.length,
  filled: (g: GridInstrument) => g.fills.length,
  kalshi: (g: GridInstrument) => g.positions['Kalshi'] ?? 0,
  polymarket: (g: GridInstrument) => g.positions['Polymarket'] ?? 0,
  gross: (g: GridInstrument) => g.gross,
  fees: (g: GridInstrument) => g.fees,
  net: (g: GridInstrument) => g.net,
} as const;
type SortKey = keyof typeof SORTS;

/** A working order as the grid shows it: on the Kalshi − Polymarket book, with where that book
 * is now and what it would make if it filled. */
export interface GridOrder {
  order: PaperOrder;
  side: 'buy' | 'sell';
  price: number; // dollars, Kalshi − Polymarket
  now: number | null; // the book's ask (a buy) or bid (a sell)
  estimate: Estimate;
}

/** Everything for one contract: its working orders, fills, positions and P/L. */
export interface GridInstrument {
  symbol: string;
  title: string;
  working: GridOrder[];
  fills: PaperFill[];
  positions: Record<string, number>; // platform -> contracts (YES above zero, NO below)
  gross: number;
  fees: number;
  net: number;
}

/**
 * Orders by contract, like a data grid: a row per contract with its working and filled counts,
 * positions and P/L; its arrow opens its working orders (each with Cancel) and its fills (all
 * figures, no sentences). Cancel the contract's orders on its row, or every order on show at the top.
 */
@Component({
  selector: 'app-orders-grid',
  imports: [DatePipe, DecimalPipe],
  template: `
    <div class="toolbar">
      <input type="search" class="search" placeholder="Search instruments or order ids" aria-label="Search the orders"
             [value]="search()" (input)="search.set($any($event.target).value)" />
      <span class="muted">{{ totalWorking() }} working · {{ totalFills() }} filled</span>
      <button type="button" class="cancel-all" [disabled]="!totalWorking()" (click)="cancelAll.emit()">Cancel all</button>
    </div>
    @if (instruments().length) {
      <table class="grid">
        <thead>
          <tr>
            <th scope="col" class="arrow"><span class="visually-hidden">Open</span></th>
            @for (c of columns; track c.key) {
              <th scope="col" [class.num]="c.key !== 'symbol'" [attr.aria-sort]="ariaSort(c.key)">
                <button type="button" class="sort" (click)="sortBy(c.key)" [title]="'Sort by ' + c.label">
                  {{ c.label }}<span class="arrowhead" aria-hidden="true">{{ sort()?.key === c.key ? (sort()!.up ? '▲' : '▼') : '' }}</span>
                </button>
              </th>
            }
            <th scope="col"><span class="visually-hidden">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          @for (g of rows(); track g.symbol) {
            @let open = isOpen(g.symbol);
            <tr class="instrument" [class.current]="g.symbol === current()">
              <td class="arrow">
                <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-label]="(open ? 'Close ' : 'Open ') + g.symbol" (click)="toggle(g.symbol)">
                  <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                </button>
              </td>
              <th scope="row"><span class="symbol">{{ g.symbol }}</span> <span class="muted title">{{ g.title }}</span></th>
              <td class="num muted">{{ lastOf(g) ? (lastOf(g) | date: 'MMM d, HH:mm:ss') : '–' }}</td>
              <td class="num">{{ g.working.length }}</td>
              <td class="num">{{ g.fills.length }}</td>
              <td class="num">{{ g.positions['Kalshi'] ?? 0 | number: '1.0-2' }}</td>
              <td class="num">{{ g.positions['Polymarket'] ?? 0 | number: '1.0-2' }}</td>
              <td class="num" [class]="tone(g.gross)">{{ money(g.gross) }}</td>
              <td class="num muted">{{ '$' + (g.fees | number: '1.2-2') }}</td>
              <td class="num" [class]="tone(g.net)">{{ money(g.net) }}</td>
              <td class="actions">
                @if (g.working.length) {
                  <button type="button" class="cancel" (click)="cancelSymbol.emit(g.symbol)">Cancel {{ g.working.length }}</button>
                }
              </td>
            </tr>
            @if (open) {
              <tr class="detail">
                <td></td>
                <td colspan="10">
                  @let workingOpen = isSection(g.symbol + '|working');
                  <h3><button type="button" class="section" [attr.aria-expanded]="workingOpen" (click)="toggleSection(g.symbol + '|working')"><svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="workingOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg> Working orders ({{ g.working.length }})</button></h3>
                  @if (workingOpen) {
                  @if (g.working.length) {
                    <table class="sub">
                      <thead>
                        <tr>
                          <th scope="col">Placed</th>
                          <th scope="col">ID</th>
                          <th scope="col">Side</th>
                          <th scope="col" class="num">K − P limit</th>
                          <th scope="col" class="num">Book now</th>
                          <th scope="col" class="num">Qty</th>
                          <th scope="col" class="num">Filled</th>
                          <th scope="col" class="num">Left</th>
                          <th scope="col" class="num">Est. gross</th>
                          <th scope="col" class="num">Est. fees</th>
                          <th scope="col" class="num">Est. net</th>
                          <th scope="col"><span class="visually-hidden">Cancel</span></th>
                        </tr>
                      </thead>
                      <tbody>
                        @for (w of limited(g.working, g.symbol + '|working'); track w.order.id) {
                          <tr>
                            <td class="muted">{{ w.order.placed | date: 'MMM d, HH:mm:ss.SSS' }}</td>
                            <td class="muted">{{ w.order.id }}@if (w.order.live) { <span class="tag live-tag">Live</span> }</td>
                            <td [class]="w.side">{{ w.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                            <td class="num">{{ cents(w.price) }}</td>
                            <td class="num muted">{{ cents(w.now) }}</td>
                            <td class="num">
                              {{ w.order.quantity | number: '1.0-0' }}
                              @if (w.order.clip) {
                                <span class="clip muted" [title]="'A reload order: ' + w.order.clip + ' work at a time, the next clip going up at the same price once one fills' + (w.order.live ? ' and both platforms have filled its legs' : '')">
                                  in clips of {{ w.order.clip | number: '1.0-0' }}{{ w.order.waiting ? ' · waiting for legs' : '' }}
                                </span>
                              }
                            </td>
                            <td class="num">{{ w.order.filled | number: '1.0-0' }}</td>
                            <td class="num">{{ w.order.quantity - w.order.filled | number: '1.0-0' }}</td>
                            <td class="num" [class]="tone(w.estimate.gross)">{{ money(w.estimate.gross) }}</td>
                            <td class="num muted">{{ w.estimate.fees == null ? '–' : '$' + (w.estimate.fees | number: '1.2-2') }}</td>
                            <td class="num" [class]="tone(w.estimate.net)">{{ money(w.estimate.net) }}</td>
                            <td><button type="button" class="cancel" [attr.aria-label]="'Cancel order ' + w.order.id" (click)="cancel.emit(w.order.id)">Cancel</button></td>
                          </tr>
                        }
                      </tbody>
                    </table>
                    @if (g.working.length > limit) {
                      <button type="button" class="more" [attr.aria-expanded]="isExpanded(g.symbol + '|working')" (click)="expand(g.symbol + '|working')">
                        {{ isExpanded(g.symbol + '|working') ? 'Show first ' + limit : 'Show all ' + g.working.length + ' working orders' }}
                      </button>
                    }
                  } @else {
                    <p class="muted none">None.</p>
                  }
                  }
                  @let fillsOpen = isSection(g.symbol + '|fills');
                  <h3><button type="button" class="section" [attr.aria-expanded]="fillsOpen" (click)="toggleSection(g.symbol + '|fills')"><svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="fillsOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg> Fills ({{ g.fills.length }})</button></h3>
                  @if (fillsOpen) {
                  @if (g.fills.length) {
                    <table class="sub">
                      <thead>
                        <tr>
                          <th scope="col">Time</th>
                          <th scope="col">Order</th>
                          <th scope="col">Book</th>
                          <th scope="col">Side</th>
                          <th scope="col" class="num" title="Simulated latency: how long the paper order took to reach the book (the Paper latency switch)">Delay</th>
                          <th scope="col" class="num">Spread</th>
                          <th scope="col" class="num">Qty</th>
                          <th scope="col" class="num">Kalshi</th>
                          <th scope="col" class="num">Poly</th>
                          <th scope="col" class="num">K best</th>
                          <th scope="col" class="num">P best</th>
                          <th scope="col" class="num">K pos</th>
                          <th scope="col" class="num">P pos</th>
                          <th scope="col">Status</th>
                          <th scope="col" class="num">Fees</th>
                          <th scope="col" class="num">Gross</th>
                          <th scope="col" class="num">Net</th>
                        </tr>
                      </thead>
                      <tbody>
                        @for (f of limited(g.fills, g.symbol + '|fills'); track $index) {
                          @let k = leg(f, 'Kalshi');
                          @let p = leg(f, 'Polymarket');
                          <tr>
                            <td class="muted">{{ f.at | date: 'MMM d, HH:mm:ss.SSS' }}</td>
                            <td class="muted">{{ f.order_id }}</td>
                            <td>{{ f.book === 'Kalshi-Polymarket' ? 'K − P' : 'P − K' }}</td>
                            <td [class]="f.side">{{ f.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                            <td class="num muted">{{ f.delay_ms == null ? '–' : f.delay_ms + ' ms' }}</td>
                            <td class="num">{{ cents(f.price) }}</td>
                            <td class="num">{{ f.quantity | number: '1.0-2' }}</td>
                            <td class="num">{{ k ? (k.action === 'buy' ? 'B ' : 'S ') + plain(k.price) : '–' }}</td>
                            <td class="num">{{ p ? (p.action === 'buy' ? 'B ' : 'S ') + plain(p.price) : '–' }}</td>
                            <td class="num muted">{{ k?.best_price == null ? '–' : plain(k!.best_price!) }}</td>
                            <td class="num muted">{{ p?.best_price == null ? '–' : plain(p!.best_price!) }}</td>
                            <td class="num">{{ k?.position == null ? '–' : (k!.position! | number: '1.0-2') }}</td>
                            <td class="num">{{ p?.position == null ? '–' : (p!.position! | number: '1.0-2') }}</td>
                            <td class="muted">{{ status(f) }}</td>
                            <td class="num muted">{{ '$' + (f.fees | number: '1.2-2') }}</td>
                            <td class="num" [class]="tone(f.gross_pnl)">{{ money(f.gross_pnl) }}</td>
                            <td class="num" [class]="tone(f.net_pnl)">{{ money(f.net_pnl) }}</td>
                          </tr>
                        }
                      </tbody>
                    </table>
                    @if (g.fills.length > limit) {
                      <button type="button" class="more" [attr.aria-expanded]="isExpanded(g.symbol + '|fills')" (click)="expand(g.symbol + '|fills')">
                        {{ isExpanded(g.symbol + '|fills') ? 'Show first ' + limit : 'Show all ' + g.fills.length + ' fills' }}
                      </button>
                    }
                  } @else {
                    <p class="muted none">None.</p>
                  }
                  }
                </td>
              </tr>
            }
          } @empty {
            <tr><td></td><td colspan="10" class="muted">Nothing matches "{{ search() }}".</td></tr>
          }
        </tbody>
      </table>
    } @else {
      <p class="muted none">No {{ live() ? 'live' : 'paper' }} orders yet.</p>
    }
  `,
  styles: `
    :host { display: block; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    .toolbar { display: flex; align-items: center; gap: 0.75rem; margin-bottom: 0.35rem; }
    .toolbar .cancel-all { margin-left: auto; }
    .search { min-width: 14rem; padding: 0.15rem 0.45rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; }
    .sort { padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 600; cursor: pointer; white-space: nowrap; }
    .sort:hover { color: var(--text); }
    .sort:focus-visible { outline: 2px solid var(--accent); }
    .arrowhead { display: inline-block; min-width: 0.8em; margin-left: 0.2em; font-size: 0.6rem; }
    table { width: 100%; border-collapse: collapse; }
    th, td { padding: 0.25rem 0.4rem; border-bottom: 1px solid var(--line); text-align: left; white-space: nowrap; }
    thead th { color: var(--muted); font-weight: 600; }
    .num { text-align: right; }
    .arrow { width: 1.4rem; padding: 0 0.1rem; }
    .toggle { display: grid; width: 1.2rem; height: 1.2rem; padding: 0; border: 0; border-radius: 3px; background: none; color: var(--text); cursor: pointer; place-items: center; }
    .toggle:hover { background: var(--surface); }
    .toggle:focus-visible { outline: 2px solid var(--accent); }
    .toggle svg { transition: transform 0.12s; }
    .toggle svg.open { transform: rotate(90deg); }
    tr.instrument th { font-weight: 600; }
    tr.instrument.current { background: color-mix(in srgb, var(--accent) 8%, transparent); }
    .title { margin-left: 0.4rem; font-weight: 400; }
    tr.detail > td { padding: 0.2rem 0.4rem 0.6rem; background: color-mix(in srgb, var(--surface) 60%, transparent); }
    h3 { margin: 0.4rem 0 0.2rem; color: var(--muted); font-size: 0.6875rem; letter-spacing: 0.04em; text-transform: uppercase; }
    .section { display: inline-flex; gap: 0.35rem; align-items: center; padding: 0.1rem 0.2rem; border: 0; border-radius: 3px; background: none; color: inherit; font: inherit; letter-spacing: inherit; text-transform: inherit; cursor: pointer; }
    .section:hover { background: var(--surface); }
    .section:focus-visible { outline: 2px solid var(--accent); }
    .section svg { transition: transform 0.12s; }
    .section svg.open { transform: rotate(90deg); }
    table.sub th, table.sub td { padding: 0.15rem 0.35rem; }
    .none { margin: 0.2rem 0; }
    .more { margin-top: 0.25rem; padding: 0.1rem 0.5rem; border: 0; background: none; color: var(--accent); font: inherit; font-weight: 600; cursor: pointer; }
    .more:hover { text-decoration: underline; }
    .buy { color: var(--bid-text); font-weight: 600; }
    .clip { display: block; font-size: 0.65rem; white-space: nowrap; }
    .sell { color: var(--sell-text); font-weight: 600; }
    .actions { text-align: right; }
    button.cancel, button.cancel-all { padding: 0.1rem 0.5rem; border: 1px solid var(--line); border-radius: 4px; background: transparent; color: var(--text); font: inherit; cursor: pointer; }
    button.cancel:hover, button.cancel-all:hover:not(:disabled) { border-color: #e34948; color: #e34948; }
    button.cancel-all:disabled { opacity: 0.5; cursor: default; }
    .profit { color: var(--up); }
    .visually-hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
    .loss { color: var(--down); }
  `,
})
export class OrdersGrid {
  readonly instruments = input.required<GridInstrument[]>();
  /** The contract on show: its row is highlighted and starts open. */
  readonly current = input<string | null>(null);
  readonly live = input(false);
  readonly cancel = output<number>();
  readonly cancelSymbol = output<string>();
  readonly cancelAll = output<void>();

  protected readonly columns: { key: SortKey; label: string }[] = [
    { key: 'symbol', label: 'Instrument' }, { key: 'last', label: 'Last activity' }, { key: 'working', label: 'Working' }, { key: 'filled', label: 'Filled' },
    { key: 'kalshi', label: 'Kalshi pos' }, { key: 'polymarket', label: 'Poly pos' }, { key: 'gross', label: 'Gross' },
    { key: 'fees', label: 'Fees' }, { key: 'net', label: 'Net' },
  ];
  /** Words to find in an instrument's name or title, or an order id. */
  protected readonly search = signal('');
  /** The column sorted by and which way (none: the contract on show first, then by name). */
  protected readonly sort = signal<{ key: SortKey; up: boolean } | null>(null);

  /** The instruments matching the search, sorted. */
  protected readonly rows = computed(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const matches = (g: GridInstrument) => {
      const ids = [...g.working.map((w) => w.order.id), ...g.fills.map((f) => f.order_id)].join(' ');
      const text = (g.symbol + ' ' + g.title + ' ' + ids).toLowerCase();
      return words.every((w) => text.includes(w));
    };
    const list = this.instruments().filter(matches);
    const sort = this.sort();
    if (!sort) {
      return list;
    }
    const read = SORTS[sort.key];
    return [...list].sort((a, b) => {
      const x = read(a);
      const y = read(b);
      const order = typeof x === 'string' ? x.localeCompare(y as string) : (x as number) - (y as number);
      return sort.up ? order : -order;
    });
  });

  protected lastOf(g: GridInstrument): string {
    return lastActivity(g);
  }

  /** A header click: sort by it (names A to Z first, numbers biggest first), again to turn it round, a third time to stop. */
  protected sortBy(key: SortKey): void {
    const now = this.sort();
    const first = key === 'symbol';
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

  /** Rows opened or closed by hand (the rest: only the current contract's is open). */
  private readonly toggled = signal<Record<string, boolean>>({});
  /** Lists shown in full ("symbol|working", "symbol|fills"); the rest show their first LIMIT. */
  private readonly expanded = signal<Record<string, boolean>>({});
  protected readonly limit = LIMIT;
  /** Working-order and fill lists opened under a contract ("symbol|working", "symbol|fills"); closed by default. */
  private readonly sections = signal<Record<string, boolean>>({});

  protected isSection(key: string): boolean {
    return !!this.sections()[key];
  }

  protected toggleSection(key: string): void {
    this.sections.update((x) => ({ ...x, [key]: !x[key] }));
  }

  protected limited<T>(items: T[], key: string): T[] {
    return this.expanded()[key] ? items : items.slice(0, LIMIT);
  }

  protected isExpanded(key: string): boolean {
    return !!this.expanded()[key];
  }

  protected expand(key: string): void {
    this.expanded.update((e) => ({ ...e, [key]: !e[key] }));
  }

  protected isOpen(symbol: string): boolean {
    return this.toggled()[symbol] ?? symbol === this.current();
  }

  protected toggle(symbol: string): void {
    this.toggled.update((t) => ({ ...t, [symbol]: !this.isOpen(symbol) }));
  }

  protected totalWorking(): number {
    return this.instruments().reduce((n, g) => n + g.working.length, 0);
  }

  protected totalFills(): number {
    return this.instruments().reduce((n, g) => n + g.fills.length, 0);
  }

  protected leg(fill: PaperFill, platform: string) {
    return fill.legs.find((l) => l.platform === platform) ?? null;
  }

  protected status(fill: PaperFill): string {
    if (!fill.live) {
      return 'paper';
    }
    return fill.legs.map((l) => `${l.platform[0]}: ${l.status ?? '–'}`).join(' ');
  }

  protected cents(value: number | null | undefined): string {
    if (value == null) {
      return '–';
    }
    const cents = Math.round(value * 1000) / 10;
    return `${cents > 0 ? '+' : ''}${cents}¢`;
  }

  protected plain(value: number): string {
    return `${Math.round(value * 1000) / 10}¢`;
  }

  protected money(value: number | null | undefined): string {
    if (value == null) {
      return '–';
    }
    const cents = Math.round(value * 100);
    return `${cents < 0 ? '-' : cents > 0 ? '+' : ''}$${(Math.abs(cents) / 100).toFixed(2)}`;
  }

  protected tone(value: number | null | undefined): string {
    const cents = Math.round((value ?? 0) * 100);
    return cents > 0 ? 'profit' : cents < 0 ? 'loss' : '';
  }
}
