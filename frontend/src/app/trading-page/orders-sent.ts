import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, signal } from '@angular/core';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { Hedge, hedgeOfAll, TradeLegs } from './trade-legs';

interface Row {
  order: PaperOrder;
  /** Its fills, oldest first. */
  fills: PaperFill[];
  hedge: Hedge;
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
  imports: [DatePipe, DecimalPipe, TradeLegs],
  template: `
    <section class="card" aria-labelledby="orders-sent-title">
      <h2 id="orders-sent-title">Orders sent <span class="muted">every order from this screen and the auto trader ({{ live() ? 'live' : 'paper' }}), with its fills</span></h2>
      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search orders" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyUnhedged()" (change)="onlyUnhedged.set($any($event.target).checked)" /> Unhedged only</label>
        <label><input type="checkbox" [checked]="onlyFilled()" (change)="onlyFilled.set($any($event.target).checked)" /> With fills only</label>
        <span class="muted">{{ rows().length }} of {{ all().length }} orders · {{ unhedgedCount() }} unhedged</span>
      </div>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th scope="col"><span class="visually-hidden">Open</span></th>
              <th scope="col">Placed</th><th scope="col" class="name">Market</th><th scope="col">Side</th><th scope="col">Limit</th>
              <th scope="col">Qty</th><th scope="col">Filled</th><th scope="col">Status</th><th scope="col">Fills</th><th scope="col">Last fill</th>
              <th scope="col" title="Whether every fill's two legs filled the same number of contracts">Hedged</th>
              <th scope="col">Net P/L ($)</th>
            </tr>
          </thead>
          <tbody>
            @for (r of rows(); track r.order.id) {
              @let open = opened().has(r.order.id);
              <tr [class.unhedged]="r.hedge.state === 'unhedged'">
                <td>
                  @if (r.fills.length) {
                    <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-label]="(open ? 'Close ' : 'Open ') + 'order ' + r.order.id + ' fills'" (click)="toggle(r.order.id)">
                      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                    </button>
                  }
                </td>
                <td>{{ r.order.placed | date: 'MMM d, h:mm:ss.SSS a' }}</td>
                <th scope="row" class="name">{{ r.order.symbol }} <span class="muted">{{ r.order.book }}</span></th>
                <td [class]="r.order.side">{{ r.order.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                <td>{{ r.order.price | number: '1.2-4' }}</td>
                <td>{{ r.order.quantity | number: '1.0-2' }}</td>
                <td>{{ r.order.filled | number: '1.0-2' }}</td>
                <td [title]="r.order.reason ?? ''">{{ r.order.status }}{{ r.order.reason ? ' (' + r.order.reason + ')' : '' }}</td>
                <td>{{ r.fills.length }}</td>
                <td class="muted">{{ r.fills.length ? (r.fills[r.fills.length - 1].at | date: 'MMM d, h:mm:ss.SSS a') : '–' }}</td>
                <td [class]="'hedge ' + r.hedge.state" [title]="r.hedge.label">{{ hedgeText(r.hedge) }}</td>
                <td [class.pos]="net(r) > 0" [class.neg]="net(r) < 0">{{ r.fills.length ? (net(r) | number: '1.2-2') : '–' }}</td>
              </tr>
              @if (open) {
                @for (f of r.fills; track $index) {
                  <tr class="detail">
                    <td></td>
                    <td colspan="11">
                      <p class="small"><strong>Fill {{ $index + 1 }}</strong> · {{ f.at | date: 'h:mm:ss.SSS a' }} · {{ f.quantity | number: '1.0-2' }} at {{ f.price | number: '1.2-4' }}{{ f.resting ? ' · resting' : '' }}</p>
                      <app-trade-legs [fill]="f" />
                    </td>
                  </tr>
                }
              }
            } @empty {
              <tr><td colspan="12" class="muted">No orders match.</td></tr>
            }
          </tbody>
        </table>
      </div>
    </section>
  `,
  styles: `
    .card { padding: 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); font-size: 0.8125rem; }
    h2 { margin: 0 0 0.5rem; font-size: 0.95rem; }
    h2 .muted { font-weight: 400; font-size: 0.75rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; margin-bottom: 0.5rem; }
    .tools input[type='search'] { min-width: 14rem; padding: 0.2rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; }
    .scroll { overflow: auto; max-height: 60vh; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.25rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    th[scope='row'] { font-weight: 400; }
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
  `,
})
export class OrdersSent {
  readonly orders = input<PaperOrder[]>([]);
  /** The fills on show (live or paper, as the orders), oldest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly live = input(false);

  protected readonly search = signal('');
  protected readonly onlyUnhedged = signal(false);
  protected readonly onlyFilled = signal(false);
  protected readonly opened = signal(new Set<number>());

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

  protected readonly rows = computed(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    return this.all()
      .filter((r) => words.every((w) => r.order.symbol.toLowerCase().includes(w)))
      .filter((r) => !this.onlyUnhedged() || r.hedge.state === 'unhedged')
      .filter((r) => !this.onlyFilled() || r.fills.length > 0)
      .slice(0, ROWS);
  });
  protected readonly unhedgedCount = computed(() => this.all().filter((r) => r.hedge.state === 'unhedged').length);

  protected toggle(id: number): void {
    const next = new Set(this.opened());
    if (!next.delete(id)) {
      next.add(id);
    }
    this.opened.set(next);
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
