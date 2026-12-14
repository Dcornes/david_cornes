import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, OnDestroy, OnInit, output, signal } from '@angular/core';

/** An order sent from the outright ladder (the server's outright_orders). */
export interface OutrightOrder {
  id: number;
  order_id: string | null;
  platform: string;
  symbol: string;
  market: string;
  action: 'buy' | 'sell';
  price: number;
  quantity: number;
  filled: number;
  avg_price: number | null;
  fees: number;
  status: string; // resting, filled, cancelled, refused, unknown
  trade_id: string | null; // the unhedged trade it hedges, if it does
  message: string | null;
  placed_at: string | null;
  paper?: boolean; // filled against the books on show (Live trading off): nothing sent
}

/** The outright ladder's orders: on the ladder (one contract's), and on the Trades tab (all of them). */
@Component({
  selector: 'app-outright-orders',
  imports: [DatePipe, DecimalPipe],
  template: `
    @if (shown().length) {
      <table class="outright" [attr.aria-label]="symbol() ? 'Outright orders on ' + symbol() : 'Outright orders'">
        <thead>
          <tr>
            <th scope="col">Placed</th>
            @if (!symbol()) { <th scope="col">Contract</th> }
            <th scope="col">Platform</th><th scope="col">Side</th><th scope="col" class="num">Price ¢</th>
            <th scope="col" class="num">Filled</th><th scope="col" class="num">Avg ¢</th><th scope="col" class="num">Fees</th>
            <th scope="col">Status</th><th scope="col"></th>
          </tr>
        </thead>
        <tbody>
          @for (o of shown(); track o.id) {
            <tr>
              <td>{{ o.placed_at | date: 'MMM d, h:mm:ss a' }}</td>
              @if (!symbol()) { <th scope="row">{{ o.symbol }}</th> }
              <td>{{ o.platform }}</td>
              <td [class]="o.action">{{ o.action === 'buy' ? 'Buy' : 'Sell' }}</td>
              <td class="num">{{ o.price * 100 | number: '1.0-1' }}</td>
              <td class="num">{{ o.filled | number: '1.0-2' }} of {{ o.quantity | number: '1.0-2' }}</td>
              <td class="num">{{ o.avg_price == null ? '–' : (o.avg_price * 100 | number: '1.1-2') }}</td>
              <td class="num">{{ o.fees | number: '1.2-4' }}</td>
              <td [title]="o.message ?? ''">
                {{ o.status }}@if (o.paper) {<span class="tag paper" title="A paper order: filled against the books on show, nothing sent">paper</span>}@if (o.trade_id) {<span class="tag" [title]="'The hedge of trade ' + o.trade_id + ': its fills are recorded on it'">hedge</span>}
                @if (o.message) { <span class="muted small">{{ o.message }}</span> }
              </td>
              <td class="actions">
                @if (o.status === 'resting' || o.status === 'unknown') {
                  <button type="button" [disabled]="busy() === o.id" (click)="act(o, 'check')">Check</button>
                  <button type="button" [disabled]="busy() === o.id" [attr.aria-label]="'Cancel the ' + o.platform + ' order at ' + (o.price * 100) + '¢'" (click)="act(o, 'cancel')">Cancel</button>
                }
              </td>
            </tr>
          }
        </tbody>
      </table>
    } @else if (!symbol()) {
      <p class="muted">No outright orders in the last 7 days.</p>
    }
    @if (error()) { <p class="error" role="alert">{{ error() }}</p> }
  `,
  styles: `
    table.outright { width: 100%; border-collapse: collapse; font-size: 0.82rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.2rem 0.4rem; text-align: left; border-bottom: 1px solid var(--border); white-space: nowrap; }
    .num { text-align: right; }
    .buy { color: var(--buy, #1f6fd1); font-weight: 600; }
    .sell { color: var(--sell); font-weight: 600; }
    .tag { margin-left: 0.3rem; padding: 0 0.3rem; border-radius: 3px; background: #d4a017; color: #000; font-size: 0.72rem; }
    .tag.paper { background: var(--border); color: inherit; }
    .small { display: block; font-size: 0.75rem; white-space: normal; }
    .actions button { margin-right: 0.25rem; }
  `,
})
export class OutrightOrders implements OnInit, OnDestroy {
  readonly orders = input<OutrightOrder[]>([]);
  /** Read the orders from the server itself (every few seconds) instead of being given them. */
  readonly selfLoad = input(false);
  private readonly loaded = signal<OutrightOrder[] | null>(null);
  private timer?: ReturnType<typeof setInterval>;

  ngOnInit(): void {
    if (this.selfLoad()) {
      void this.load();
      this.timer = setInterval(() => void this.load(), 5000);
    }
  }

  ngOnDestroy(): void {
    clearInterval(this.timer);
  }

  private async load(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/outright');
      if (response.ok) {
        const orders = ((await response.json()).orders ?? []) as OutrightOrder[];
        this.loaded.set(orders);
        this.read.emit(orders);
      }
    } catch { /* tried again shortly */ }
  }

  /** Only this contract's orders (no contract column); null: every one. */
  readonly symbol = input<string | null>(null);
  readonly changed = output<void>();
  /** The orders read (selfLoad), each time they're read. */
  readonly read = output<OutrightOrder[]>();

  protected readonly busy = signal<number | null>(null);
  protected readonly error = signal('');
  protected readonly shown = computed(() => {
    const symbol = this.symbol();
    const all = this.loaded() ?? this.orders();
    return symbol ? all.filter((o) => o.symbol === symbol) : all;
  });

  protected async act(order: OutrightOrder, what: 'check' | 'cancel'): Promise<void> {
    this.busy.set(order.id);
    this.error.set('');
    try {
      const response = await fetch(`/api/predictions/trading/outright/${order.id}${what === 'check' ? '/check' : ''}`, {
        method: what === 'check' ? 'POST' : 'DELETE',
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      this.changed.emit();
      if (this.selfLoad()) {
        await this.load();
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(null);
    }
  }
}
