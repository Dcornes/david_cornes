import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, signal } from '@angular/core';
import { PaperFill, PaperLeg, PaperOrder, TradingStrategy } from '../predictions-page/paper';
import { groupName, INSTRUMENT_GROUPS } from './settings-view';
import { asked, filled, Hedge, hedgeOf, hedgeOfAll } from './trade-legs';
import { Expansion } from './expansion';

interface Row {
  order: PaperOrder;
  /** Its fills, oldest first. */
  fills: PaperFill[];
  hedge: Hedge;
}

const STATUSES = ['open', 'filled', 'cancelled', 'expired'] as const;

/** The earliest placed time (ISO) a "Placed" filter keeps, or null for any time. */
export function sinceTime(since: string, now: Date): string | null {
  const minutes = { '15m': 15, '1h': 60, '7d': 7 * 24 * 60 }[since];
  if (minutes) {
    return new Date(now.getTime() - minutes * 60_000).toISOString();
  }
  if (since === 'today') {
    return new Date(now.getFullYear(), now.getMonth(), now.getDate()).toISOString(); // midnight on this computer's clock
  }
  return null;
}

/** A From and To day (yyyy-mm-dd, local) as ISO times: the start of From, and the start of the day after To. */
export function dayRange(from: string, to: string): [string | null, string | null] {
  const start = (day: string, add = 0) => {
    const [y, m, d] = day.split('-').map(Number);
    return new Date(y, m - 1, d + add).toISOString();
  };
  return [from ? start(from) : null, to ? start(to, 1) : null];
}

/** Orders listed at most (newest first). */
const ROWS = 300;

/**
 * Every order sent from this screen (and by the auto trader), open or finished, newest first: what
 * it asked for, what filled, and whether its fills' two legs hedged each other. A row's arrow opens
 * its fills, each with its Kalshi and Polymarket legs.
 */
@Component({
  selector: 'app-orders-sent',
  imports: [DatePipe, DecimalPipe],
  styleUrl: './sheet.css',
  template: `
    <section class="card" aria-labelledby="orders-sent-title">
      <h2 id="orders-sent-title">Orders <span class="muted">every order from this screen and the auto trader ({{ live() ? 'live' : 'paper' }}), with its fills</span></h2>
      <div class="tools" role="group" aria-label="Filter orders">
        <input type="search" placeholder="Search markets or order id" aria-label="Search orders" [value]="search()" (input)="search.set($any($event.target).value)" />
        <details class="multi">
          <summary aria-label="Status">Status: {{ statusLabel() }}</summary>
          <div class="menu" role="group" aria-label="Statuses">
            @for (s of statuses; track s) {
              <label><input type="checkbox" [value]="s" [checked]="status().has(s)" (change)="toggleStatus(s, $any($event.target).checked)" /> {{ s }} ({{ counts()[s] ?? 0 }})</label>
            }
            @if (status().size) { <button type="button" class="clear" (click)="status.set(empty())">All</button> }
          </div>
        </details>
        <label>Market
          <select aria-label="Market" [value]="market()" (change)="market.set($any($event.target).value)">
            <option value="">All</option>
            @for (m of markets(); track m) { <option [value]="m">{{ m }}</option> }
          </select>
        </label>
        <label>Group
          <select aria-label="Group" [value]="group()" (change)="group.set($any($event.target).value)">
            <option value="">All</option>
            @for (g of groups; track g.id) { <option [value]="g.id">{{ g.short }}</option> }
            <option value="none">Not known</option>
          </select>
        </label>
        <label>Side
          <select aria-label="Side" [value]="side()" (change)="side.set($any($event.target).value)">
            <option value="">Both</option><option value="buy">Buy</option><option value="sell">Sell</option>
          </select>
        </label>
        <label>Hedged
          <select aria-label="Hedged" [value]="hedged()" (change)="hedged.set($any($event.target).value)">
            <option value="">Any</option><option value="hedged">Yes</option><option value="unhedged">No (unhedged)</option>
            <option value="waiting">Waiting</option><option value="none">No fills</option>
          </select>
        </label>
        <label>Placed
          <select aria-label="Placed" [value]="since()" (change)="since.set($any($event.target).value)">
            <option value="">Any time</option><option value="15m">Last 15 minutes</option><option value="1h">Last hour</option>
            <option value="today">Today</option><option value="7d">Last 7 days</option>
          </select>
        </label>
        <label>From
          <input type="date" aria-label="From date" [value]="from()" [max]="to() || null" (change)="from.set($any($event.target).value)" />
        </label>
        <label>To
          <input type="date" aria-label="To date" [value]="to()" [min]="from() || null" (change)="to.set($any($event.target).value)" />
        </label>
        @if (filtered()) { <button type="button" class="clear" (click)="clear()">Clear filters</button> }
        <span class="expand-all">
          <button type="button" (click)="expand.expandAll()" [disabled]="expand.expanded()">Expand all</button>
          <button type="button" (click)="expand.collapseAll()" [disabled]="expand.collapsed()">Collapse all</button>
        </span>
        <span class="muted">{{ matching().length }} of {{ all().length }} orders · {{ unhedgedCount() }} unhedged</span>
      </div>
      @if (strategyId() != null) {
        <div class="strategy" role="region" [attr.aria-label]="'Strategy ' + strategyId()">
          <p><strong>Strategy #{{ strategyId() }}</strong>
            @if (strategy(); as s) { <span class="muted">recorded {{ s.created_at | date: 'MMM d, h:mm:ss a' }}</span> }
            <button type="button" class="clear" (click)="strategyId.set(null)">Close</button></p>
          @if (strategyError()) {
            <p class="error" role="alert">{{ strategyError() }}</p>
          } @else if (strategy(); as s) {
            <div class="sets">
              <dl><dt class="head">Auto trader tab</dt>
                @for (e of entries(s.settings); track e[0]) { <dt>{{ e[0] }}</dt><dd>{{ e[1] }}</dd> }</dl>
              <dl><dt class="head">Settings tab</dt>
                @for (e of entries(s.options); track e[0]) { <dt>{{ e[0] }}</dt><dd>{{ e[1] }}</dd> }</dl>
            </div>
          } @else {
            <p class="muted">Loading…</p>
          }
        </div>
      }
      <div class="scroll">
        <table class="sheet">
          <thead>
            <tr>
              <th scope="col" class="toggle-cell"><span class="visually-hidden">Open</span></th>
              <th scope="col">Placed</th><th scope="col" class="name">Market</th><th scope="col" class="name" title="Its market's instrument group">Group</th><th scope="col">Side</th><th scope="col">Limit</th>
              <th scope="col">Qty</th><th scope="col">Filled</th><th scope="col">Status</th><th scope="col" title="The settings it was placed under (both tabs'): click to see them">Strategy</th><th scope="col">Fills</th><th scope="col">Last fill</th>
              <th scope="col" title="Whether every fill's two legs filled the same number of contracts">Hedged</th>
              <th scope="col">Net P/L ($)</th>
            </tr>
          </thead>
          <tbody>
            @for (r of rows(); track r.order.id) {
              @let open = expand.isOpen(r.order.id);
              <tr class="summary" [class.unhedged]="r.hedge.state === 'unhedged'">
                <td class="toggle-cell">
                  @if (r.fills.length) {
                    <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-label]="(open ? 'Close ' : 'Open ') + 'order ' + r.order.id + ' fills'" (click)="toggle(r.order.id)">
                      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                    </button>
                  }
                </td>
                <td>{{ r.order.placed | date: 'MMM d, h:mm:ss.SSS a' }}</td>
                <th scope="row" class="name">{{ r.order.symbol }} <span class="muted">{{ r.order.book }}</span></th>
                <td class="name">{{ groupName(r.order.group) || '–' }}</td>
                <td [class]="r.order.side">{{ r.order.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                <td>{{ r.order.price | number: '1.2-4' }}</td>
                <td>{{ r.order.quantity | number: '1.0-2' }}</td>
                <td>{{ r.order.filled | number: '1.0-2' }}</td>
                <td [title]="r.order.reason ?? ''">{{ r.order.status }}{{ r.order.reason ? ' (' + r.order.reason + ')' : '' }}</td>
                <td>
                  @if (r.order.strategy != null) {
                    <button type="button" class="link" (click)="showStrategy(r.order.strategy)" [title]="'Show the settings it was placed under (strategy ' + r.order.strategy + ')'">#{{ r.order.strategy }}</button>
                  } @else { <span class="muted">–</span> }
                </td>
                <td>{{ r.fills.length }}</td>
                <td class="muted">{{ r.fills.length ? (r.fills[r.fills.length - 1].at | date: 'MMM d, h:mm:ss.SSS a') : '–' }}</td>
                <td [class]="'hedge ' + r.hedge.state" [title]="r.hedge.label">{{ hedgeText(r.hedge) }}</td>
                <td [class.pos]="net(r) > 0" [class.neg]="net(r) < 0">{{ r.fills.length ? (net(r) | number: '1.2-2') : '–' }}</td>
              </tr>
              @if (open) {
                @for (f of r.fills; track $index; let n = $index) {
                  @let fh = hedgeOf(f);
                  @for (leg of f.legs; track leg.platform; let first = $first) {
                    @let got = legFilled(f, leg);
                    <tr class="leg">
                      <td class="toggle-cell"></td>
                      <td>{{ first ? (f.at | date: 'h:mm:ss.SSS a') : '' }}</td>
                      <th scope="row" class="name">{{ leg.platform }}@if (leg.platform === 'Kalshi' && f.ticker) { <span class="muted">{{ f.ticker }}</span> }</th>
                      <td class="name muted" [title]="f.quantity + ' at ' + f.price + (f.resting ? ' (resting)' : '')">{{ first ? 'Fill ' + (n + 1) + (f.resting ? ' · resting' : '') : '' }}</td>
                      <td [class]="leg.action">{{ leg.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                      <td>{{ leg.limit_price == null ? '–' : (leg.limit_price | number: '1.2-4') }}</td>
                      <td>{{ legAsked(f) | number: '1.0-2' }}</td>
                      <td [class.short]="got < legAsked(f) - 1e-9">{{ got | number: '1.0-2' }} at {{ leg.price | number: '1.2-4' }}</td>
                      <td [class.short]="!!leg.status && leg.status !== 'paper' && leg.status !== 'filled'">{{ leg.status ?? 'paper' }}</td>
                      <td></td>
                      <td>{{ leg.fee == null ? '–' : 'fee ' + (leg.fee | number: '1.2-4') }}</td>
                      <td class="text" [title]="legText(leg)">{{ legText(leg) || '–' }}</td>
                      <td [class]="'hedge ' + fh.state">{{ first ? hedgeText(fh) : '' }}</td>
                      <td [class.pos]="first && f.net_pnl > 0" [class.neg]="first && f.net_pnl < 0">{{ first ? (f.net_pnl | number: '1.2-2') : '' }}</td>
                    </tr>
                  }
                }
              }
            } @empty {
              <tr><td colspan="14" class="muted">{{ all().length ? 'No orders match the filters.' : 'No orders yet.' }}</td></tr>
            }
          </tbody>
        </table>
      </div>
    </section>
  `,
  styles: `
    details.multi { position: relative; }
    details.multi summary { cursor: pointer; padding: 0.15rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); list-style: none; }
    details.multi .menu { position: absolute; z-index: 5; top: calc(100% + 2px); left: 0; display: grid; gap: 0.25rem; min-width: 12rem;
      padding: 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); box-shadow: 0 4px 12px rgb(0 0 0 / 0.12); }
    details.multi .menu label { white-space: nowrap; }
    .card { padding: 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); font-size: 0.8125rem; }
    h2 { margin: 0 0 0.5rem; font-size: 0.95rem; }
    h2 .muted { font-weight: 400; font-size: 0.75rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; margin-bottom: 0.5rem; }
    .tools select[aria-label='Market'] { max-width: 16rem; }
    .tools input[type='date'] { padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; margin-left: 0.25rem; }
    .tools select { padding: 0.15rem 0.3rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; margin-left: 0.25rem; }
    .clear { padding: 0.15rem 0.6rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; cursor: pointer; }
    .tools input[type='search'] { min-width: 14rem; padding: 0.2rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; }
    .scroll { overflow: auto; max-height: 60vh; }
    .name { text-align: left; }
    .muted { color: var(--muted); }
    .toggle { padding: 0.1rem; border: 0; background: none; color: var(--muted); cursor: pointer; }
    .toggle svg { transition: transform 0.15s; }
    .toggle svg.open { transform: rotate(90deg); }
    tr.detail > td { padding: 0.3rem 0.5rem 0.5rem; background: var(--bg); text-align: left; white-space: normal; }
    .small { margin: 0 0 0.25rem; font-size: 0.72rem; }
    .buy { color: #2e9e5b; }
    .sell { color: #e34948; }
    .pos { color: #2e9e5b; }
    .neg { color: #e34948; }
    .hedge.hedged { color: #2e9e5b; }
    .hedge.unhedged { color: #d4a017; font-weight: 700; }
    .hedge.waiting, .hedge.none { color: var(--muted); }
    tr.unhedged > td:first-child { box-shadow: inset 3px 0 #d4a017; }
    .link { padding: 0; border: 0; background: none; color: var(--accent, #2563eb); text-decoration: underline; font: inherit; cursor: pointer; }
    .strategy { margin-bottom: 0.5rem; padding: 0.5rem 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--bg); }
    .strategy p { display: flex; align-items: center; gap: 0.75rem; margin: 0 0 0.4rem; }
    .strategy .sets { display: flex; flex-wrap: wrap; gap: 2rem; }
    .strategy dl { display: grid; grid-template-columns: auto auto; gap: 0.1rem 1rem; margin: 0; font-size: 0.75rem; }
    .strategy dt.head { grid-column: 1 / -1; font-weight: 600; margin-bottom: 0.2rem; }
    .strategy dt { color: var(--muted); }
    .strategy dd { margin: 0; font-variant-numeric: tabular-nums; }
    .error { color: #e34948; }
  `,
})
export class OrdersSent {
  readonly orders = input<PaperOrder[]>([]);
  /** The fills on show (live or paper, as the orders), oldest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly live = input(false);

  /** The strategy shown (an order's Strategy link), and what it is. */
  protected readonly strategyId = signal<number | null>(null);
  protected readonly strategy = signal<TradingStrategy | null>(null);
  protected readonly strategyError = signal('');

  protected async showStrategy(id: number): Promise<void> {
    if (this.strategyId() === id) {
      this.strategyId.set(null);
      return;
    }
    this.strategyId.set(id);
    this.strategy.set(null);
    this.strategyError.set('');
    try {
      const response = await fetch(`/api/predictions/trading/strategies?id=${id}`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const found = ((await response.json()) as { strategies: TradingStrategy[] }).strategies[0];
      if (this.strategyId() === id) {
        this.strategy.set(found ?? null);
      }
    } catch (error) {
      if (this.strategyId() === id) {
        this.strategyError.set(`Couldn't read strategy ${id} (${(error as Error).message})`);
      }
    }
  }

  /** A strategy's settings as name and value, in their order. */
  protected entries(values: Record<string, unknown>): [string, string][] {
    return Object.entries(values).map(([k, v]) => [k, v == null ? '–' : Array.isArray(v) ? v.join(', ') : String(v)]);
  }

  protected readonly search = signal('');
  protected readonly statuses = STATUSES;
  /** The statuses shown (none ticked: all). */
  protected readonly status = signal(new Set<string>());
  protected readonly statusLabel = computed(() => (this.status().size ? STATUSES.filter((s) => this.status().has(s)).join(', ') : 'All'));
  protected readonly market = signal('');
  protected readonly side = signal('');
  protected readonly group = signal('');
  protected readonly groups = INSTRUMENT_GROUPS;
  protected readonly groupName = groupName;
  protected readonly hedged = signal('');
  protected readonly since = signal('');
  /** Days placed, from and to (yyyy-mm-dd on this computer's clock, both included; '' for open-ended). */
  protected readonly from = signal('');
  protected readonly to = signal('');
  protected readonly filtered = computed(() => !!(this.search() || this.status().size || this.market() || this.group() || this.side() || this.hedged() || this.since() || this.from() || this.to()));
  protected readonly markets = computed(() => [...new Set(this.orders().map((o) => o.symbol))].sort());
  protected readonly counts = computed(() => {
    const counts: Record<string, number> = {};
    for (const o of this.orders()) {
      counts[o.status] = (counts[o.status] ?? 0) + 1;
    }
    return counts;
  });
  /** Which orders show their fills' legs (Expand all / Collapse all, or one at a time). */
  protected readonly expand = new Expansion<number>();

  protected readonly all = computed<Row[]>(() => {
    const byOrder = new Map<number, PaperFill[]>();
    for (const fill of this.fills()) {
      if (!fill.settlement) {
        byOrder.set(fill.order_id, [...(byOrder.get(fill.order_id) ?? []), fill]);
      }
    }
    return [...this.orders()]
      .sort((a, b) => b.placed.localeCompare(a.placed) || b.id - a.id)
      .map((order) => {
        const fills = byOrder.get(order.id) ?? [];
        return { order, fills, hedge: hedgeOfAll(fills) };
      });
  });

  /** The orders the filters keep (all of them, before the cut to ROWS). */
  protected readonly matching = computed(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const from = sinceTime(this.since(), new Date());
    const [first, last] = dayRange(this.from(), this.to());
    return this.all().filter((r) =>
      words.every((w) => `${r.order.symbol} ${r.order.id}`.toLowerCase().includes(w))
      && (!this.status().size || this.status().has(r.order.status))
      && (!this.market() || r.order.symbol === this.market())
      && (!this.group() || (r.order.group ?? 'none') === this.group())
      && (!this.side() || r.order.side === this.side())
      && (!this.hedged() || r.hedge.state === this.hedged())
      && (!from || r.order.placed >= from)
      && (!first || r.order.placed >= first)
      && (!last || r.order.placed < last));
  });
  protected readonly rows = computed(() => this.matching().slice(0, ROWS));
  protected readonly unhedgedCount = computed(() => this.all().filter((r) => r.hedge.state === 'unhedged').length);

  protected clear(): void {
    for (const filter of [this.search, this.market, this.group, this.side, this.hedged, this.since, this.from, this.to]) {
      filter.set('');
    }
    this.status.set(this.empty());
  }

  protected empty(): Set<string> {
    return new Set<string>();
  }

  protected toggleStatus(status: string, on: boolean): void {
    const next = new Set(this.status());
    if (on) {
      next.add(status);
    } else {
      next.delete(status);
    }
    this.status.set(next);
  }

  protected toggle(id: number): void {
    this.expand.toggle(id);
  }

  protected readonly hedgeOf = hedgeOf;

  protected legFilled(fill: PaperFill, leg: PaperLeg): number {
    return filled(fill, leg);
  }

  protected legAsked(fill: PaperFill): number {
    return asked(fill);
  }

  /** A leg's exchange order id, the platform's answer and any market hedge. */
  protected legText(leg: PaperLeg): string {
    const mh = leg.market_hedge;
    const hedge = mh ? `market hedge ${mh.filled} of ${mh.quantity} filled${mh.price == null ? '' : ' at ' + mh.price} (${mh.status})` : '';
    return [leg.exchange_order_id, hedge, leg.message].filter(Boolean).join(' · ');
  }

  protected net(r: Row): number {
    return r.fills.reduce((t, f) => t + f.net_pnl, 0);
  }

  protected hedgeText(h: Hedge): string {
    switch (h.state) {
      case 'hedged':
        return 'Yes';
      case 'unhedged':
        return `No (${h.unhedged.toLocaleString(undefined, { maximumFractionDigits: 2 })})`;
      case 'waiting':
        return 'Waiting';
      default:
        return '–';
    }
  }
}
