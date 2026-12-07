import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, effect, input, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { BOOKS, BookId, PaperOrder, PaperState, signedCents, spreadBook } from './paper';
import { PaperFills, plainCents } from './paper-fills';
import { TimeZonePipe } from '../shared/time-zone.pipe';

interface Ticket {
  book: BookId;
  limitCents: number | null;
  quantity: number;
}

/**
 * A contract's two spread books between Kalshi and Polymarket, with paper limit orders on them
 * (local server only). An order fills on the server when its book reaches the limit; nothing is
 * sent to either platform.
 */
@Component({
  selector: 'app-spread-books',
  imports: [DatePipe, DecimalPipe, FormsModule, PaperFills, TimeZonePipe],
  styleUrl: '../shared/markets/markets.css', // the page's tables and tags
  template: `
    <section class="spread" [attr.aria-label]="'Spread books and paper orders for ' + symbol()">
      <h3>Spread books <span class="tag">Paper trading</span></h3>
      <p class="muted note">
        Buying a book buys YES on its first platform at the ask and sells YES on the second at the bid; selling it is the
        reverse. Orders fill here when the book reaches your limit. Nothing is sent to Kalshi or Polymarket.
      </p>
      <div class="ladders">
        @for (b of books(); track b.id) {
          <table class="ladder">
            <caption>{{ b.label }}</caption>
            <colgroup>
              <col />
              <col />
              <col />
              <col />
            </colgroup>
            <thead>
              <tr>
                <th scope="col" class="num">Quantity</th>
                <th scope="col" class="num">Bid</th>
                <th scope="col" class="num">Ask</th>
                <th scope="col" class="num">Quantity</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td class="num bid">{{ b.bid.quantity == null ? '–' : (b.bid.quantity | number: '1.0-0') }}</td>
                <td class="num bid price">{{ cents(b.bid.price) }}</td>
                <td class="num ask price">{{ cents(b.ask.price) }}</td>
                <td class="num ask">{{ b.ask.quantity == null ? '–' : (b.ask.quantity | number: '1.0-0') }}</td>
              </tr>
            </tbody>
          </table>
        }
      </div>

      @for (t of tickets; track t.book) {
        <div class="ticket" role="group" [attr.aria-label]="'Paper order on ' + label(t.book)">
          <span class="ticket-book">{{ label(t.book) }}</span>
          <label>
            Limit (¢)
            <input [name]="'price-' + t.book" type="number" step="0.1" min="-100" max="100" required [(ngModel)]="t.limitCents" />
          </label>
          <label>
            Contracts
            <input [name]="'quantity-' + t.book" type="number" step="1" min="1" required [(ngModel)]="t.quantity" />
          </label>
          <button type="button" class="buy" [disabled]="busy()" (click)="place(t, 'buy')">Buy</button>
          <button type="button" class="sell" [disabled]="busy()" (click)="place(t, 'sell')">Sell</button>
        </div>
      }

      @if (error()) {
        <p class="error" role="alert">{{ error() }}</p>
      }

      @if (orders().length) {
        <h4>Orders</h4>
        <div class="table-wrap">
          <table class="orders">
            <colgroup>
              <col class="col-toggle" />
              <col class="col-placed" />
              <col class="col-book" />
              <col class="col-side" />
              <col />
              <col class="col-qty" />
              <col />
              <col class="col-qty" />
              <col class="col-status" />
              <col class="col-cancel" />
            </colgroup>
            <thead>
              <tr>
                <th scope="col"><span class="visually-hidden">Exchange orders</span></th>
                <th scope="col">Placed</th>
                <th scope="col">Book</th>
                <th scope="col">Side</th>
                <th scope="col" class="num">Limit</th>
                <th scope="col" class="num">Contracts</th>
                <th scope="col" class="num">Filled</th>
                <th scope="col" class="num">Remaining</th>
                <th scope="col">Status</th>
                <th scope="col"><span class="visually-hidden">Cancel</span></th>
              </tr>
            </thead>
            <tbody>
              @for (o of orders(); track o.id) {
                @let open = expanded().has(o.id);
                <tr [class.flash]="flashing().has(o.id)">
                  <td>
                    <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-controls]="'legs-' + symbol() + '-' + o.id"
                            [attr.aria-label]="(open ? 'Hide' : 'Show') + ' the orders on Kalshi and Polymarket'" (click)="toggle(o.id)">
                      <svg viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" [class.open]="open">
                        <path d="M6 3l5 5-5 5" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" />
                      </svg>
                    </button>
                  </td>
                  <td class="muted">{{ o.placed | date: 'HH:mm:ss' }} {{ o.placed | timeZone }}</td>
                  <td>{{ label(o.book) }}</td>
                  <td>{{ o.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                  <td class="num">{{ cents(o.price) }}</td>
                  <td class="num">{{ o.quantity | number: '1.0-0' }}</td>
                  <td class="num">{{ o.filled | number: '1.0-0' }}</td>
                  <td class="num">{{ o.status === 'open' ? (o.quantity - o.filled | number: '1.0-0') : '0' }}</td>
                  <td>{{ statusLabel(o.status) }}</td>
                  <td>
                    @if (o.status === 'open') {
                      <button type="button" class="link" (click)="cancel(o.id)">Cancel</button>
                    }
                  </td>
                </tr>
                @if (open) {
                  @let orderFills = fillsFor(o.id);
                  @let w = wouldSend(o);
                  <tr class="legs" [id]="'legs-' + symbol() + '-' + o.id">
                    <td></td>
                    <td colspan="9">
                      <table class="leg-table">
                        <thead>
                          <tr>
                            <th scope="col">When</th>
                            <th scope="col">Exchange</th>
                            <th scope="col">Action</th>
                            <th scope="col">Contract</th>
                            <th scope="col" class="num">Contracts</th>
                            <th scope="col" class="num">Price</th>
                            <th scope="col">As NO</th>
                            <th scope="col">Type</th>
                            <th scope="col" class="num">Fee</th>
                          </tr>
                        </thead>
                        <tbody>
                          @for (f of orderFills; track f.at) {
                            @for (leg of f.legs; track leg.platform) {
                              <tr>
                                <td class="muted">{{ f.at | date: 'HH:mm:ss' }} {{ f.at | timeZone }}</td>
                                <td>{{ leg.platform }}</td>
                                <td>{{ leg.action === 'buy' ? 'Buy' : 'Sell' }}</td>
                                <td>{{ symbol() }} · YES</td>
                                <td class="num">{{ f.quantity | number: '1.0-0' }}</td>
                                <td class="num">{{ plain(leg.price) }}</td>
                                <td class="muted">{{ leg.action === 'sell' ? 'Buy NO at ' + plain(1 - leg.price) : '–' }}</td>
                                <td>Limit, IOC</td>
                                <td class="num">{{ leg.fee == null ? '–' : '$' + leg.fee.toFixed(2) }}</td>
                              </tr>
                            }
                          }
                          @if (o.status === 'open') {
                            @for (leg of w.legs; track leg.platform) {
                              <tr class="pending">
                                <td class="muted">Pending</td>
                                <td>{{ leg.platform }}</td>
                                <td>{{ leg.action === 'buy' ? 'Buy' : 'Sell' }}</td>
                                <td>{{ symbol() }} · YES</td>
                                <td class="num">{{ o.quantity - o.filled | number: '1.0-0' }}</td>
                                <td class="num">{{ leg.price == null ? '–' : plain(leg.price) }} <span class="muted">now</span></td>
                                <td class="muted">{{ leg.action === 'sell' && leg.price != null ? 'Buy NO at ' + plain(1 - leg.price) : '–' }}</td>
                                <td>Limit, IOC</td>
                                <td class="num muted">–</td>
                              </tr>
                            }
                          }
                          @if (!orderFills.length && o.status !== 'open') {
                            <tr>
                              <td colspan="9" class="muted">None: {{ o.status === 'cancelled' ? 'cancelled' : 'expired' }} before filling.</td>
                            </tr>
                          }
                        </tbody>
                      </table>
                      <p class="muted leg-head">
                        @if (o.status === 'open') {
                          Pending orders are sent when the book's {{ o.side === 'buy' ? 'ask' : 'bid' }} reaches {{ cents(o.price) }} (now
                          {{ cents(w.now) }}).
                        }
                        IOC: immediate-or-cancel. Paper trading: none of these were sent to Kalshi or Polymarket.
                      </p>
                    </td>
                  </tr>
                }
              }
            </tbody>
          </table>
        </div>
      }

      @if (fills().length) {
        <h4>Filled orders</h4>
        <app-paper-fills [fills]="fills()" />
      }
    </section>
  `,
  styles: `
    .spread {
      margin-top: 1.5rem;
    }

    h3 {
      display: flex;
      align-items: center;
      gap: 0.5rem;
      margin: 0 0 0.25rem;
      font-size: 1rem;
    }

    h4 {
      margin: 1rem 0 0.25rem;
      font-size: 0.875rem;
    }

    .note {
      max-width: 48rem;
      margin: 0 0 0.75rem;
      font-size: 0.8125rem;
      line-height: 1.5;
    }

    /* Each book as a ladder, bids (blue) beside asks (red), the two books side by side. */
    .ladders {
      display: grid;
      grid-template-columns: repeat(2, minmax(0, 1fr));
      gap: 1rem 1.5rem;
    }

    @media (max-width: 720px) {
      .ladders {
        grid-template-columns: 1fr;
      }
    }

    .ladder {
      min-width: 0;
    }

    .ladder caption {
      margin-bottom: 0.35rem;
      font-size: 0.8125rem;
      font-weight: 600;
      text-align: left;
    }

    .ladder th,
    .ladder td {
      padding: 0.4rem 0.6rem;
    }

    .ladder th:first-child {
      padding-left: 0.6rem;
    }

    .ladder .bid {
      background: color-mix(in srgb, #3b82f6 22%, var(--surface));
    }

    .ladder .ask {
      background: color-mix(in srgb, #ef4444 22%, var(--surface));
    }

    .ladder .price {
      font-weight: 600;
    }

    .ticket {
      display: flex;
      flex-wrap: wrap;
      align-items: flex-end;
      gap: 0.5rem 1rem;
      margin-top: 0.75rem;
      font-size: 0.8125rem;
    }

    .ticket label {
      display: grid;
      gap: 0.2rem;
      color: var(--muted);
    }

    .ticket-book {
      width: 10rem;
      padding-bottom: 0.35rem;
      font-weight: 600;
    }

    .ticket input {
      padding: 0.3rem 0.4rem;
      border: 1px solid var(--line);
      border-radius: 4px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
    }

    .ticket input {
      width: 7rem;
    }

    .ticket button {
      min-width: 4.5rem;
      padding: 0.35rem 0.8rem;
      border: 1px solid var(--outline);
      border-radius: 4px;
      color: var(--text);
      font: inherit;
      font-weight: 600;
      cursor: pointer;
    }

    /* Blue and red like the books' bid and ask sides. */
    .ticket .buy {
      background: color-mix(in srgb, #3b82f6 22%, var(--surface));
    }

    .ticket .sell {
      background: color-mix(in srgb, #ef4444 22%, var(--surface));
    }

    .ticket button:disabled {
      opacity: 0.6;
      cursor: default;
    }

    .col-book {
      width: 9.5rem;
    }

    .col-placed {
      width: 7.5rem;
    }

    .col-filled {
      width: 5rem;
    }

    .col-side {
      width: 3.5rem;
    }

    .col-qty {
      width: 6rem;
    }

    .col-status {
      width: 6rem;
    }

    .col-cancel {
      width: 5rem;
    }

    .orders > tbody > tr > td,
    .orders > thead > tr > th {
      white-space: normal;
    }

    .orders > thead > tr > th {
      vertical-align: bottom;
    }

    .col-toggle {
      width: 2.25rem;
    }

    .orders > tbody > tr > td:first-child,
    .orders > thead > tr > th:first-child {
      padding: 0;
      overflow: visible;
    }

    .toggle {
      display: grid;
      place-items: center;
      width: 1.75rem;
      height: 1.75rem;
      padding: 0;
      border: 0;
      border-radius: 4px;
      background: none;
      color: var(--text);
      cursor: pointer;
    }

    .toggle:hover {
      background: var(--line);
    }

    .toggle svg {
      transition: transform 0.15s;
    }

    .toggle svg.open {
      transform: rotate(90deg);
    }

    .legs > td {
      border-top: 0;
      padding-top: 0;
      font-size: 0.8125rem;
    }

    .leg-table {
      min-width: 0;
      margin: 0.25rem 0 0;
      background: color-mix(in srgb, var(--line) 35%, var(--surface));
    }

    .leg-table th,
    .leg-table td {
      padding: 0.35rem 0.5rem;
      font-size: 0.75rem;
      white-space: normal;
      vertical-align: top;
    }

    .leg-table th:first-child {
      padding-left: 0.5rem;
    }

    .pending td {
      font-style: italic;
    }

    .leg-head {
      margin: 0.25rem 0 0;
    }

    /* A row flashes green when its order (partly) fills. */
    .flash td {
      animation: filled 1.6s ease-out;
    }

    @keyframes filled {
      from {
        background: color-mix(in srgb, #22c55e 45%, var(--surface));
      }
    }

    @media (prefers-reduced-motion: reduce) {
      .flash td {
        animation: none;
        background: color-mix(in srgb, #22c55e 20%, var(--surface));
      }
    }

    .link {
      padding: 0;
      border: 0;
      background: none;
      color: inherit;
      font: inherit;
      text-decoration: underline;
      cursor: pointer;
    }

    .error {
      margin: 0.5rem 0 0;
      color: var(--down);
      font-size: 0.8125rem;
    }

    .visually-hidden {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
      white-space: nowrap;
    }
  `,
})
export class SpreadBooks {
  readonly symbol = input.required<string>();
  readonly snapshot = input.required<MarketSnapshot>();
  readonly paper = input.required<PaperState>();

  /** An order entry row for each book: a limit (cents) and contracts, then Buy or Sell. */
  protected readonly tickets: Ticket[] = [
    { book: 'Kalshi-Polymarket', limitCents: -10, quantity: 10 },
    { book: 'Polymarket-Kalshi', limitCents: -10, quantity: 10 },
  ];
  protected readonly busy = signal(false);
  protected readonly error = signal('');

  protected readonly books = computed(() =>
    BOOKS.map((b) => ({ ...b, ...spreadBook(this.snapshot(), b.first, b.second) })),
  );
  protected readonly orders = computed(() => this.paper().orders.filter((o) => o.symbol === this.symbol()).reverse());
  protected readonly fills = computed(() => this.paper().fills.filter((f) => f.symbol === this.symbol()).reverse());

  protected readonly cents = signedCents;
  protected readonly plain = plainCents;

  /** Orders whose exchange orders are shown, and orders that just filled (flashing green). */
  protected readonly expanded = signal(new Set<number>());
  protected readonly flashing = signal(new Set<number>());
  private readonly seenFilled = new Map<number, number>();
  private started = false;

  constructor() {
    // Flash an order's row when more of it fills (not for fills from before the page opened).
    effect(() => {
      const orders = this.paper().orders.filter((o) => o.symbol === this.symbol());
      untracked(() => {
        for (const o of orders) {
          // New since the page opened counts from 0, so an order that fills as it's placed flashes too.
          const before = this.seenFilled.get(o.id) ?? (this.started ? 0 : o.filled);
          if (o.filled > before) {
            this.flash(o.id);
          }
          this.seenFilled.set(o.id, o.filled);
        }
        this.started = true;
      });
    });
  }

  private flash(id: number): void {
    this.flashing.update((ids) => new Set(ids).add(id));
    setTimeout(() => this.flashing.update((ids) => {
      const next = new Set(ids);
      next.delete(id);
      return next;
    }), 1600);
  }

  protected toggle(id: number): void {
    this.expanded.update((ids) => {
      const next = new Set(ids);
      if (!next.delete(id)) {
        next.add(id);
      }
      return next;
    });
  }

  protected statusLabel(status: PaperOrder['status']): string {
    return { open: 'Open', filled: 'Filled', cancelled: 'Cancelled', expired: 'Expired' }[status];
  }

  protected fillsFor(id: number) {
    return this.paper().fills.filter((f) => f.order_id === id);
  }

  /** The two orders an open order would send, at the current prices. */
  protected wouldSend(order: PaperOrder) {
    const book = BOOKS.find((b) => b.id === order.book)!;
    const quote = (name: string) => this.snapshot().exchanges.find((q) => q.exchange === name);
    const price = (name: string, side: 'bid' | 'ask') => {
      const value = quote(name)?.[side];
      return value == null ? null : Number(value);
    };
    const [firstAction, secondAction] = order.side === 'buy' ? (['buy', 'sell'] as const) : (['sell', 'buy'] as const);
    const legs = [
      { platform: book.first, action: firstAction, price: price(book.first, firstAction === 'buy' ? 'ask' : 'bid') },
      { platform: book.second, action: secondAction, price: price(book.second, secondAction === 'buy' ? 'ask' : 'bid') },
    ];
    const spread = spreadBook(this.snapshot(), book.first, book.second);
    return { legs, now: order.side === 'buy' ? spread.ask.price : spread.bid.price };
  }

  protected label(book: BookId): string {
    return BOOKS.find((b) => b.id === book)?.label ?? book;
  }

  protected async place(ticket: Ticket, side: 'buy' | 'sell'): Promise<void> {
    const { book, limitCents: cents, quantity } = ticket;
    if (cents == null || this.busy()) {
      return;
    }
    this.error.set('');
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/paper/orders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          symbol: this.symbol(),
          book,
          side,
          price: Number(cents) / 100,
          quantity: Number(quantity),
        }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't place the order (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }

  protected async cancel(id: number): Promise<void> {
    this.error.set('');
    const response = await fetch(`/api/predictions/paper/orders/${id}`, { method: 'DELETE' }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't cancel the order");
    }
  }
}
