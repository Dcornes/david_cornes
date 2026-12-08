import { DecimalPipe } from '@angular/common';
import { Component, computed, input, output } from '@angular/core';

export type Level = [price: number, quantity: number];

export interface BookDepth {
  bids: Level[];
  asks: Level[];
}

/** A platform's last trade of the contract (its YES price, dollars). */
export interface Trade {
  price: number;
  quantity: number;
  at: string | null;
}

/** Each platform's last trade and the Kalshi − Polymarket spread between them (null without both). */
export interface LastTrade {
  Kalshi: Trade | null;
  Polymarket: Trade | null;
  spread: number | null;
}

/** The ladder row (cents) a last traded spread falls on, or null. Half cents (Polymarket trades
 * in them) go to the row further from zero. */
export function lastCents(last: LastTrade | null | undefined): number | null {
  if (last?.spread == null) {
    return null;
  }
  const cents = Math.round(last.spread * 10000) / 100;
  return Math.sign(cents) * Math.round(Math.abs(cents)) || 0;
}

/** A working order on the Kalshi − Polymarket book (an order on its mirror turned around; see
 * trading-stats asKalshiFirst), for its marker on the ladder. */
export interface LadderOrder {
  id: number;
  side: 'buy' | 'sell';
  price: number; // dollars
  left: number; // contracts still to fill
}

export interface LadderRow {
  cents: number;
  bid: number | null; // contracts bid at this cent (null: none, or above the best bid)
  ask: number | null;
  isBid: boolean; // at or below the best bid
  isAsk: boolean; // at or above the best ask
}

/** Levels added up into whole cents: asks rounded up (a buy needs at least that limit), bids down. */
function byCent(levels: Level[], side: 'ask' | 'bid'): Map<number, number> {
  const cents = new Map<number, number>();
  for (const [price, quantity] of levels) {
    const scaled = Math.round(price * 10000) / 100; // tidy float noise before rounding
    const cent = side === 'ask' ? Math.ceil(scaled) : Math.floor(scaled);
    cents.set(cent, (cents.get(cent) ?? 0) + quantity);
  }
  return cents;
}

/** Where the book is: halfway between its best bid and ask (or whichever it has), in cents. */
function centre(book: BookDepth): number {
  const prices = [book.bids[0]?.[0], book.asks[0]?.[0]].filter((p): p is number => p != null);
  return prices.length ? Math.round((prices.reduce((a, p) => a + p, 0) / prices.length) * 100) : 0;
}

/** The book on a price ladder, a row a cent, highest first: `count` rows around the middle of the book. */
export function ladderRows(book: BookDepth, count = 40): LadderRow[] {
  const top = centre(book) + Math.floor(count / 2) - 1;
  const asks = byCent(book.asks, 'ask');
  const bids = byCent(book.bids, 'bid');
  const bestAsk = asks.size ? Math.min(...asks.keys()) : Infinity;
  const bestBid = bids.size ? Math.max(...bids.keys()) : -Infinity;
  return Array.from({ length: count }, (_, i) => {
    const cents = top - i;
    return { cents, bid: bids.get(cents) ?? null, ask: asks.get(cents) ?? null, isBid: cents <= bestBid, isAsk: cents >= bestAsk };
  });
}

/** Working orders by side and whole cent ("buy|-3"), rounded to the nearest cent. */
export function ordersByCent(orders: LadderOrder[]): Map<string, LadderOrder[]> {
  const found = new Map<string, LadderOrder[]>();
  for (const order of orders) {
    const key = `${order.side}|${Math.round(Math.round(order.price * 10000) / 100)}`;
    found.set(key, [...(found.get(key) ?? []), order]);
  }
  return found;
}

/**
 * The Kalshi − Polymarket spread book as one price ladder (its mirror, Polymarket − Kalshi, is the
 * same book turned upside down, so it isn't shown twice): bids on the left in blue, asks on the
 * right in red, the price in cents down the middle. Buying below 0 or selling above 0 has edge
 * before fees; the gold lines mark where it breaks even after both platforms' fees. Working buys
 * are marked in the bid column at their limits and sells in the ask column, each with a × to cancel
 * it; orders beyond the rows shown are counted at the top or bottom. Clicking a row picks its price.
 */
@Component({
  selector: 'app-depth-ladder',
  host: { '[class.trading]': 'trading()' },
  imports: [DecimalPipe],
  template: `
    <table class="ladder">
      <caption>Kalshi − Polymarket book, by price</caption>
      <thead>
        <tr>
          <th scope="col" class="num">Bid qty</th>
          <th scope="col" class="num price-head">Price</th>
          <th scope="col" class="num">Ask qty</th>
        </tr>
      </thead>
      <tbody>
        @if (beyond().above.length) {
          <tr class="beyond"><td colspan="3">▲ {{ beyond().above.length }} working order{{ beyond().above.length === 1 ? '' : 's' }} above</td></tr>
        }
        @for (row of rows(); track row.cents) {
          <tr [class.zero]="row.cents === 0" [class.be-above]="row.cents === buyEdge()" [class.be-below]="row.cents === sellEdge()"
              [attr.title]="row.cents === buyEdge() || row.cents === sellEdge() ? breakevenTitle() : null">
            <td class="num qty" [class.bid]="row.isBid">
              @if (row.cents === sellEdge()) {
                <span class="be-tag below" aria-hidden="true">Breakeven +{{ feeCents() }}¢</span>
              }
              <button type="button" [attr.aria-label]="(trading() ? 'Buy at ' : 'Use ') + dollars(row.cents)" (click)="clicked('buy', row.cents)">
                @if (row.bid) {
                  <span class="bar" [style.width.%]="share(row.bid)"></span>
                  <span class="value">{{ row.bid | number: '1.0-0' }}</span>
                }
              </button>
              @for (o of working().get('buy|' + row.cents) ?? []; track o.id; let i = $index) {
                <span class="order buy" [style.left.rem]="0.15 + i * 3.6" [title]="'Working buy, order ' + o.id + ': ' + (o.left | number: '1.0-2') + ' left at ' + (o.price * 100 | number: '1.0-2') + '¢'">
                  B {{ o.left | number: '1.0-0' }}
                  <button type="button" class="cancel-order" [attr.aria-label]="'Cancel order ' + o.id" (click)="cancel.emit(o.id)">×</button>
                </span>
              }
            </td>
            @let isLast = row.cents === lastRow();
            <th scope="row" class="num price" [class.last]="isLast" [attr.title]="isLast ? lastTitle() : null">
              {{ dollars(row.cents) }}
            </th>
            <td class="num qty right" [class.ask]="row.isAsk">
              @if (row.cents === buyEdge()) {
                <span class="be-tag above" aria-hidden="true">Breakeven −{{ feeCents() }}¢</span>
              }
              <button type="button" [attr.aria-label]="(trading() ? 'Sell at ' : 'Use ') + dollars(row.cents)" (click)="clicked('sell', row.cents)">
                @if (row.ask) {
                  <span class="bar" [style.width.%]="share(row.ask)"></span>
                  <span class="value">{{ row.ask | number: '1.0-0' }}</span>
                }
              </button>
              @for (o of working().get('sell|' + row.cents) ?? []; track o.id; let i = $index) {
                <span class="order sell" [style.left.rem]="0.15 + i * 3.6" [title]="'Working sell, order ' + o.id + ': ' + (o.left | number: '1.0-2') + ' left at ' + (o.price * 100 | number: '1.0-2') + '¢'">
                  S {{ o.left | number: '1.0-0' }}
                  <button type="button" class="cancel-order" [attr.aria-label]="'Cancel order ' + o.id" (click)="cancel.emit(o.id)">×</button>
                </span>
              }
            </td>
          </tr>
        }
        @if (beyond().below.length) {
          <tr class="beyond"><td colspan="3">▼ {{ beyond().below.length }} working order{{ beyond().below.length === 1 ? '' : 's' }} below</td></tr>
        }
      </tbody>
    </table>
    <p class="key">
      @if (breakeven() != null) {
        <span title="Buying below the upper line, or selling above the lower one, makes money after both platforms' fees"><span class="swatch line" aria-hidden="true"></span>Breakeven after fees (±{{ feeCents() }}¢)</span>
      }
      <span [attr.title]="lastTitle() || null"><span class="swatch last" aria-hidden="true"></span>Last traded spread</span>
    </p>
  `,
  styles: `
    .ladder {
      width: 100%;
      border-collapse: collapse;
      table-layout: fixed;
      font-size: 0.75rem;
      font-variant-numeric: tabular-nums;
    }

    caption {
      position: absolute;
      width: 1px;
      height: 1px;
      overflow: hidden;
      clip-path: inset(50%);
      white-space: nowrap;
    }

    thead th {
      padding: 0.2rem 0.4rem;
      border-bottom: 1px solid var(--line);
      color: var(--muted);
      font-weight: 600;
      line-height: 1.25;
      text-align: center;
      vertical-align: bottom;
    }

    .price-head {
      width: 4.5rem;
      text-align: center;
    }

    td,
    tbody th {
      position: relative;
      height: 1.125rem;
      padding: 0;
      border-bottom: 1px solid var(--surface);
      white-space: nowrap;
    }

    .num {
      text-align: right;
    }

    /* The middle column: dark grey in light and dark mode alike. */
    /* The price column: pale green in light mode, dark forest green in dark mode (the page's theme). */
    .price {
      padding: 0 0.6rem;
      border-bottom-color: #b5d6ae;
      background: #cfe8c9;
      color: #123f22;
      font-weight: 600;
      text-align: center;
    }

    tr.zero .price {
      background: #b5d6ae;
      text-decoration: underline;
    }

    /* The last traded spread's price. */
    .price.last,
    tr.zero .price.last {
      background: #8b5cf6 !important; /* violet, apart from the gold breakeven lines; over dark mode's column too */
      color: #fff !important;
      box-shadow: inset 0 0 0 2px #5b21b6;
    }

    :host-context([data-theme='dark']) .price {
      border-bottom-color: #2a5233;
      background: #17361f;
      color: #d9f7cf;
    }

    :host-context([data-theme='dark']) tr.zero .price {
      background: #0f2a17;
    }

    @media (prefers-color-scheme: dark) {
      :host-context(html:not([data-theme='light'])) .price {
        border-bottom-color: #2a5233;
        background: #17361f;
        color: #d9f7cf;
      }

      :host-context(html:not([data-theme='light'])) tr.zero .price {
        background: #0f2a17;
      }
    }

    /* Where buying (below the line) or selling (above it) breaks even after fees. */
    /* A label on each line, on the side whose numbers it can't cover: the sell line's (above zero) over the bids' column, the buy line's (below zero) over the asks'. */
    .be-tag {
      position: absolute;
      z-index: 2;
      left: 0.2rem;
      padding: 0 0.3rem;
      border-radius: 3px;
      background: #d4a017;
      color: #1f2937;
      font-size: 0.5625rem;
      font-weight: 700;
      line-height: 1.3;
      white-space: nowrap;
      pointer-events: none;
    }

    .be-tag.below { bottom: -0.45rem; }
    .be-tag.above { top: -0.45rem; }

    .key {
      display: flex;
      flex-wrap: wrap;
      gap: 0.4rem 1rem;
      margin: 0.35rem 0 0;
      color: var(--muted);
      font-size: 0.6875rem;
    }

    .key > span { display: inline-flex; gap: 0.35rem; align-items: center; }
    .swatch { display: inline-block; width: 1rem; }
    .swatch.line { height: 0; border-top: 2px solid #d4a017; }
    .swatch.last { height: 0.65rem; border-radius: 2px; background: #8b5cf6; }

    /* Drawn over the row (not as its border, which the rows' bars and buttons can paint over). */
    tr.be-above > *::after,
    tr.be-below > *::after {
      content: '';
      position: absolute;
      z-index: 1;
      left: 0;
      right: 0;
      height: 2px;
      background: #d4a017;
      pointer-events: none;
    }

    tr.be-above > *::after { top: -1px; }
    tr.be-below > *::after { bottom: -1px; }

    .ask {
      background: color-mix(in srgb, var(--sell) 16%, var(--surface));
    }

    .bid {
      background: color-mix(in srgb, var(--bid) 55%, var(--surface));
    }

    td > button {
      display: block;
      position: relative;
      width: 100%;
      height: 100%;
      padding: 0 0.4rem;
      border: 0;
      background: none;
      color: var(--text);
      font: inherit;
      text-align: right;
      cursor: pointer;
    }

    td.right > button {
      text-align: left;
    }

    td > button:hover {
      outline: 1px solid var(--outline);
      outline-offset: -1px;
    }

    /* Click to trade: a click places an order, so the cell under the pointer says which way. */
    :host(.trading) td:first-child > button:hover { outline: 2px solid var(--bid-edge); }
    :host(.trading) td.right > button:hover { outline: 2px solid var(--sell); }

    td > button:focus-visible {
      outline: 2px solid var(--accent);
      outline-offset: -2px;
    }

    .bar {
      position: absolute;
      top: 2px;
      right: 0;
      bottom: 2px;
    }

    td.right .bar {
      right: auto;
      left: 0;
    }

    .ask .bar {
      background: color-mix(in srgb, var(--sell) 30%, transparent);
    }

    .bid .bar {
      background: var(--bid);
      box-shadow: inset 0 0 0 1px var(--bid-edge);
    }

    .value {
      position: relative;
      font-weight: 600;
    }

    tr.beyond td {
      height: 1.4rem;
      color: var(--muted);
      font-size: 0.6875rem;
      font-weight: 600;
      text-align: center;
    }

    /* A working order at this price: a tag at the cell's edge. */
    .order {
      position: absolute;
      top: 1px;
      bottom: 1px;
      display: flex;
      align-items: center;
      padding: 0 0.3rem;
      border-radius: 3px;
      color: #fff;
      gap: 0.2rem;
      font-size: 0.6875rem;
      font-weight: 700;
      white-space: nowrap;
    }

    td.right .order {
      left: auto !important;
      right: 0.15rem;
    }

    .order.buy {
      background: var(--bid);
      color: var(--on-bid);
      box-shadow: 0 0 0 1px var(--bid-edge), 0 0 6px color-mix(in srgb, var(--bid-edge) 60%, transparent);
    }

    .order.sell {
      background: var(--sell);
      color: var(--on-sell);
    }

    .cancel-order {
      display: grid;
      width: 0.9rem;
      height: 0.9rem;
      padding: 0;
      border: 0;
      border-radius: 2px;
      background: rgb(255 255 255 / 25%);
      color: #fff;
      font: inherit;
      font-size: 0.75rem;
      line-height: 1;
      cursor: pointer;
      place-items: center;
    }

    .cancel-order:hover,
    .cancel-order:focus-visible {
      background: rgb(255 255 255 / 55%);
      outline: none;
    }
  `,
})
export class DepthLadder {
  readonly book = input.required<BookDepth>();
  readonly count = input(40);
  /** Working orders, marked at their limits. */
  readonly orders = input<LadderOrder[]>([]);
  /** Both platforms' fees for a contract (dollars): the book breaks even at ± this. */
  readonly breakeven = input<number | null>(null);
  /** The last trades: the price row of their spread is highlighted. */
  readonly last = input<LastTrade | null>(null);
  protected readonly lastRow = computed(() => lastCents(this.last()));
  protected readonly lastTitle = computed(() => {
    const last = this.last();
    const leg = (name: string, t: Trade | null) => (t ? `${name} ${t.price.toFixed(Math.round(t.price * 1000) % 10 ? 3 : 2)}` + (t.at ? ` at ${new Date(t.at).toLocaleTimeString()}` : '') : `${name} –`);
    return last ? `Last traded spread: ${leg('Kalshi', last.Kalshi)} − ${leg('Polymarket', last.Polymarket)}` : '';
  });
  /** A row was clicked: its price (dollars). */
  readonly pick = output<number>();
  /** Click to trade: a click in the bid column buys at that price, in the ask column sells. */
  readonly trading = input(false);
  /** Click to trade: a cell was clicked, with its side and price (dollars). */
  readonly trade = output<{ side: 'buy' | 'sell'; price: number }>();

  protected clicked(side: 'buy' | 'sell', cents: number): void {
    if (this.trading()) {
      this.trade.emit({ side, price: cents / 100 });
    } else {
      this.pick.emit(cents / 100);
    }
  }
  /** A working order's × was clicked: its id. */
  readonly cancel = output<number>();

  protected readonly rows = computed(() => ladderRows(this.book(), this.count()));
  protected readonly working = computed(() => ordersByCent(this.orders()));

  /** Orders beyond the rows shown. */
  protected readonly beyond = computed(() => {
    const rows = this.rows();
    const top = rows[0]?.cents ?? 0;
    const bottom = rows.at(-1)?.cents ?? 0;
    const cent = (o: LadderOrder) => Math.round(Math.round(o.price * 10000) / 100);
    return { above: this.orders().filter((o) => cent(o) > top), below: this.orders().filter((o) => cent(o) < bottom) };
  });

  /** The highest cent a buy makes money at after fees (a gold line above it), and the lowest a sell does (a line below it). */
  protected readonly buyEdge = computed(() => {
    const fee = this.breakeven();
    return fee == null ? null : Math.floor(-fee * 100 - 1e-9);
  });
  protected readonly sellEdge = computed(() => {
    const fee = this.breakeven();
    return fee == null ? null : Math.ceil(fee * 100 + 1e-9);
  });
  protected readonly feeCents = computed(() => ((this.breakeven() ?? 0) * 100).toFixed(1));
  protected readonly breakevenTitle = computed(() => {
    const fee = this.breakeven();
    return fee == null ? '' : `Breakeven after fees: buy below −${(fee * 100).toFixed(1)}¢, sell above +${(fee * 100).toFixed(1)}¢`;
  });

  /** A row's price as the book's prices are written: dollars, 1¢ as 0.01. */
  protected dollars(cents: number): string {
    return (cents / 100).toFixed(2);
  }

  private readonly largest = computed(() => Math.max(1, ...this.rows().flatMap((r) => [r.bid ?? 0, r.ask ?? 0])));

  protected share(quantity: number): number {
    return Math.round((quantity / this.largest()) * 100);
  }
}
