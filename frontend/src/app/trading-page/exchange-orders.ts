import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, inject, OnInit, signal } from '@angular/core';

/** One of the real accounts' open orders on a platform, wherever it was placed. */
export interface ExchangeOrder {
  platform: 'Kalshi' | 'Polymarket';
  order_id: string;
  /** Its Kalshi ticker or Polymarket US market. */
  market: string;
  /** The market on the trading screen it's for (null: not one listed here). */
  symbol: string | null;
  /** Buy or sell the symbol's YES (the market's YES when there's no symbol). */
  action: 'buy' | 'sell';
  price: number | null;
  quantity: number | null;
  filled: number;
  left: number | null;
  placed: string | null;
  /** One of the auto trader's resting orders. */
  resting: boolean;
}

interface ExchangeOrders {
  orders: ExchangeOrder[];
  errors: Partial<Record<string, string>>;
  at: string;
}

/** How often the list is read again while it's on show. */
const REFRESH_MS = 15_000;

/**
 * The real accounts' working orders, read from Kalshi and Polymarket US themselves: those placed
 * here (the auto trader's resting orders too) and those placed on the platforms' own sites. Each can
 * be cancelled on its platform.
 */
@Component({
  selector: 'app-exchange-orders',
  imports: [DatePipe, DecimalPipe],
  styleUrl: './sheet.css',
  template: `
    <section class="card" aria-labelledby="exchange-orders-title">
      <h2 id="exchange-orders-title">Working orders on the exchanges <span class="muted">the real accounts, wherever they were placed</span></h2>
      <div class="tools">
        <button type="button" class="refresh" (click)="load()" [disabled]="loading()">{{ loading() ? 'Reading…' : 'Refresh' }}</button>
        <button type="button" class="cancel cancel-all" [disabled]="!(state()?.orders?.length) || cancelling().size > 0" (click)="cancelAll()">
          {{ cancelling().size > 1 ? 'Cancelling ' + cancelling().size + '…' : 'Cancel all' }}</button>
        @if (state(); as s) { <span class="muted">Read {{ s.at | date: 'h:mm:ss a' }} · {{ s.orders.length }} working</span> }
        @for (e of errors(); track e) { <span class="error" role="alert">{{ e }}</span> }
        @if (message()) { <span [class.error]="failed()" role="status">{{ message() }}</span> }
      </div>
      @for (platform of platforms; track platform) {
        @let list = byPlatform()[platform];
        <h3>{{ platform }} <span class="muted">({{ list.length }})</span></h3>
        <table class="sheet">
          <thead>
            <tr><th scope="col">Placed</th><th scope="col" class="name">Market</th><th scope="col">Side</th><th scope="col">Price</th>
              <th scope="col">Qty</th><th scope="col">Filled</th><th scope="col">Left</th><th scope="col" class="name">Order id</th><th scope="col"><span class="visually-hidden">Cancel</span></th></tr>
          </thead>
          <tbody>
            @for (o of list; track o.order_id) {
              <tr>
                <td>{{ o.placed ? (o.placed | date: 'MMM d, h:mm:ss a') : '–' }}</td>
                <th scope="row" class="name">
                  {{ o.symbol ?? o.market }}@if (o.symbol) { <span class="muted">{{ o.market }}</span> }
                  @if (o.resting) { <span class="tag">auto trader</span> }
                </th>
                <td [class]="o.action">{{ o.action === 'buy' ? '+ Buy' : '− Sell' }} YES</td>
                <td>{{ o.price == null ? '–' : (o.price | number: '1.2-4') }}</td>
                <td>{{ o.quantity == null ? '–' : (o.quantity | number: '1.0-2') }}</td>
                <td>{{ o.filled | number: '1.0-2' }}</td>
                <td>{{ o.left == null ? '–' : (o.left | number: '1.0-2') }}</td>
                <td class="name muted">{{ o.order_id }}</td>
                <td><button type="button" class="cancel" [disabled]="cancelling().has(o.order_id)" (click)="cancel(o)">
                  {{ cancelling().has(o.order_id) ? 'Cancelling…' : 'Cancel' }}</button></td>
              </tr>
            } @empty {
              <tr><td colspan="9" class="muted">{{ loading() && !state() ? 'Reading…' : 'No working orders.' }}</td></tr>
            }
          </tbody>
        </table>
      }
      <p class="muted small">Sides and prices are the YES of the market shown. Cancelling here cancels the order on the exchange. An auto trader resting order that is cancelled goes up again on the next price change while the auto trader is on.</p>
    </section>
  `,
  styles: `
    .card { padding: 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); font-size: 0.8125rem; }
    h2 { margin: 0 0 0.5rem; font-size: 0.95rem; }
    h2 .muted, h3 .muted { font-weight: 400; font-size: 0.75rem; }
    h3 { margin: 0.75rem 0 0.3rem; font-size: 0.85rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .refresh, .cancel { padding: 0.15rem 0.7rem; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; cursor: pointer; }
    .cancel { border-color: #e34948; color: #e34948; font-size: 0.72rem; }
    .cancel:disabled, .refresh:disabled { opacity: 0.5; cursor: default; }
    .name { text-align: left; }
    .muted { color: var(--muted); }
    .name .muted { margin-left: 0.3rem; font-size: 0.68rem; }
    .tag { margin-left: 0.35rem; padding: 0 0.3rem; border: 1px solid var(--line); border-radius: 4px; font-size: 0.65rem; color: var(--muted); }
    .buy { color: #2e9e5b; }
    .sell { color: #e34948; }
    .error { color: #e34948; }
    .small { margin: 0.5rem 0 0; font-size: 0.7rem; }
  `,
})
export class ExchangeOrdersView implements OnInit {
  protected readonly platforms = ['Kalshi', 'Polymarket'] as const;
  protected readonly state = signal<ExchangeOrders | null>(null);
  protected readonly loading = signal(false);
  protected readonly cancelling = signal(new Set<string>());
  protected readonly message = signal('');
  protected readonly failed = signal(false);

  protected readonly errors = computed(() => Object.entries(this.state()?.errors ?? {}).map(([p, why]) => `${p}: ${why}`));
  protected readonly byPlatform = computed(() => {
    const orders = this.state()?.orders ?? [];
    return {
      Kalshi: orders.filter((o) => o.platform === 'Kalshi'),
      Polymarket: orders.filter((o) => o.platform === 'Polymarket'),
    };
  });

  constructor() {
    const timer = setInterval(() => void this.load(), REFRESH_MS);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  ngOnInit(): void {
    void this.load();
  }

  async load(): Promise<void> {
    if (this.loading()) {
      return;
    }
    this.loading.set(true);
    try {
      const response = await fetch('/api/predictions/trading/orders/exchanges');
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.state.set(body as ExchangeOrders);
    } catch (error) {
      const why = `Couldn't read them (${(error as Error).message})`;
      this.state.set({ orders: [], errors: { Kalshi: why, Polymarket: why }, at: new Date().toISOString() });
    } finally {
      this.loading.set(false);
    }
  }

  protected async cancel(order: ExchangeOrder): Promise<void> {
    const what = `${order.action} ${order.left ?? order.quantity ?? ''} ${order.symbol ?? order.market} at ${order.price ?? '?'}`;
    if (!confirm(`Cancel this ${order.platform} order on the exchange?\n${what}`)) {
      return;
    }
    const why = await this.cancelOne(order);
    this.failed.set(!!why);
    this.message.set(why ?? `${order.platform} order ${order.order_id} cancelled`);
    void this.load();
  }

  /** Cancel every working order listed, on both exchanges, at once (after one confirmation). */
  protected async cancelAll(): Promise<void> {
    const orders = this.state()?.orders ?? [];
    if (!orders.length || !confirm(`Cancel all ${orders.length} working orders on the exchanges (Kalshi ${this.byPlatform().Kalshi.length}, Polymarket ${this.byPlatform().Polymarket.length})?`)) {
      return;
    }
    const failures = (await Promise.all(orders.map((o) => this.cancelOne(o)))).filter((why): why is string => !!why);
    this.failed.set(failures.length > 0);
    this.message.set(failures.length ? `${orders.length - failures.length} of ${orders.length} cancelled. ${failures.join('; ')}`
      : `All ${orders.length} working orders cancelled`);
    void this.load();
  }

  /** Cancel one order on its exchange: null if it's cancelled (or already gone), else why not. */
  private async cancelOne(order: ExchangeOrder): Promise<string | null> {
    this.cancelling.update((s) => new Set(s).add(order.order_id));
    try {
      const response = await fetch('/api/predictions/trading/orders/exchanges/cancel', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ platform: order.platform, order_id: order.order_id, market: order.market }),
      });
      const body = await response.json().catch(() => ({}));
      const ok = response.ok && (body.status === 'cancelled' || body.status === 'gone');
      return ok ? null : `Couldn't cancel ${order.order_id}: ${body.message ?? body.detail ?? `HTTP ${response.status}`}`;
    } catch {
      return "Couldn't reach the server";
    } finally {
      this.cancelling.update((s) => {
        const next = new Set(s);
        next.delete(order.order_id);
        return next;
      });
    }
  }
}
