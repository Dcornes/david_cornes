import { DecimalPipe } from '@angular/common';
import { AfterViewInit, Component, computed, effect, ElementRef, input, OnDestroy, OnInit, signal, viewChild } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { BookDepth, Level } from './depth-ladder';
import { OutrightOrders, OutrightOrder } from './outright-orders';

export type OutrightPlatform = 'Kalshi' | 'Polymarket';
export const OUTRIGHT_PLATFORMS: OutrightPlatform[] = ['Kalshi', 'Polymarket'];

/** The ladder opened from an unhedged trade on the Trades tab: the short leg to fill. */
export interface OutrightHint {
  symbol: string;
  trade_id?: string | null;
  platform?: string;
  action?: 'buy' | 'sell';
  quantity?: number;
}

export interface OutrightRow {
  cents: number;
  /** Each platform's contracts at this cent: bid (wanting to buy) or ask, or none. */
  sizes: Record<OutrightPlatform, { side: 'bid' | 'ask'; quantity: number } | null>;
  above: boolean; // at or above the middle of the books: the asks' side
}

function byCent(levels: Level[] | undefined, side: 'ask' | 'bid'): Map<number, number> {
  const cents = new Map<number, number>();
  for (const [price, quantity] of levels ?? []) {
    const scaled = Math.round(price * 10000) / 100;
    const cent = side === 'ask' ? Math.ceil(scaled) : Math.floor(scaled);
    cents.set(cent, (cents.get(cent) ?? 0) + quantity);
  }
  return cents;
}

/** Halfway between the best bid and the best ask of both books together, in cents (50 with no prices). */
export function middle(books: Partial<Record<OutrightPlatform, BookDepth>>): number {
  const bids = OUTRIGHT_PLATFORMS.map((p) => books[p]?.bids[0]?.[0]).filter((x): x is number => x != null);
  const asks = OUTRIGHT_PLATFORMS.map((p) => books[p]?.asks[0]?.[0]).filter((x): x is number => x != null);
  const ends = [bids.length ? Math.max(...bids) : null, asks.length ? Math.min(...asks) : null].filter((x): x is number => x != null);
  return ends.length ? Math.round((ends.reduce((a, x) => a + x, 0) / ends.length) * 100) : 50;
}

/** Every price from 99¢ down to 1¢, a row each, with each platform's size there. */
export function outrightRows(books: Partial<Record<OutrightPlatform, BookDepth>>): OutrightRow[] {
  const mid = middle(books);
  const sides = OUTRIGHT_PLATFORMS.map((p) => [p, byCent(books[p]?.bids, 'bid'), byCent(books[p]?.asks, 'ask')] as const);
  return Array.from({ length: 99 }, (_, i) => {
    const cents = 99 - i;
    const sizes = {} as OutrightRow['sizes'];
    for (const [p, bids, asks] of sides) {
      const ask = asks.get(cents);
      const bid = bids.get(cents);
      sizes[p] = ask ? { side: 'ask', quantity: ask } : bid ? { side: 'bid', quantity: bid } : null;
    }
    return { cents, sizes, above: cents >= mid };
  });
}

const ROW_PX = 22;

/**
 * The outright ladder: one contract's price, 1¢ to 99¢, with Kalshi's size on the left and Polymarket
 * US's on the right (asks red, bids blue). Clicking a size cell places a limit order there on that
 * platform (Buy or Sell, the quantity set above), after a confirm: a real order with Live trading on,
 * else a paper one (filled against the books on show).
 */
@Component({
  selector: 'app-outright-ladder',
  imports: [DecimalPipe, FormsModule, OutrightOrders],
  template: `
    <div class="controls" role="group" aria-label="Outright order">
      <div class="sides" role="radiogroup" aria-label="Side">
        <button type="button" role="radio" class="buy" [attr.aria-checked]="side() === 'buy'" (click)="side.set('buy')">Buy</button>
        <button type="button" role="radio" class="sell" [attr.aria-checked]="side() === 'sell'" (click)="side.set('sell')">Sell</button>
      </div>
      <label>Qty <input name="outrightQuantity" type="number" min="1" step="1" [ngModel]="quantity()" (ngModelChange)="quantity.set(+$event)" /></label>
      <button type="button" class="centre" (click)="centre()" title="Scroll back to where the market is">Centre</button>
      <span class="muted">
        @if (enabled()) { Click a Kalshi or Polymarket cell to {{ side() }} there ({{ paper() ? 'a paper' : 'a live' }} limit order; what doesn't fill rests). }
        @else { This event has finished: trading is closed. }
      </span>
    </div>
    @if (hedging(); as h) {
      <p class="hint" role="status">
        Hedging trade {{ h.trade_id }}: {{ h.platform }} is short, {{ h.action }} {{ h.quantity | number: '1.0-2' }}.
        An order on {{ h.platform }} to {{ h.action }} up to {{ h.quantity | number: '1.0-2' }} is recorded on the trade as its hedge; any other is an outright trade of its own.
        <button type="button" class="link" (click)="clearHint()">Not hedging</button>
      </p>
    }
    @if (pending(); as p) {
      <div class="confirm" role="alertdialog" aria-label="Confirm the order">
        <span><strong [class]="p.action">{{ p.action === 'buy' ? 'Buy' : 'Sell' }} {{ p.quantity }}</strong> {{ symbol() }} on <strong>{{ p.platform }}</strong> at <strong>{{ p.cents }}¢</strong>
          ({{ paper() ? 'a paper' : 'a live' }} limit order{{ p.trade_id ? ', the hedge of trade ' + p.trade_id : '' }})</span>
        <button type="button" class="send" [disabled]="sending()" (click)="send()">{{ sending() ? 'Sending…' : 'Send' }}</button>
        <button type="button" [disabled]="sending()" (click)="pending.set(null)">Cancel</button>
      </div>
    }
    @if (error()) { <p class="error" role="alert">{{ error() }}</p> }
    @if (sent(); as s) { <p class="sent" role="status">{{ s }}</p> }
    <div class="scroll" #scroller>
      <table class="ladder" [attr.aria-label]="'Outright ladder for ' + symbol()">
        <thead><tr><th scope="col">Kalshi</th><th scope="col">Price ¢</th><th scope="col">Polymarket</th></tr></thead>
        <tbody>
          @for (row of rows(); track row.cents) {
            <tr [class.above]="row.above" [class.below]="!row.above" [class.mid]="row.cents === mid()">
              @for (p of platforms; track p; let first = $first) {
                @let s = row.sizes[p];
                @let mine = mineAt(p, row.cents);
                <td class="size" [class.ask]="s?.side === 'ask'" [class.bid]="s?.side === 'bid'" [class.second]="!first">
                  <button type="button" [disabled]="!enabled()" [attr.aria-label]="side() + ' on ' + p + ' at ' + row.cents + '¢' + (s ? ', ' + s.quantity + ' ' + (s.side === 'ask' ? 'offered' : 'bid') : '')"
                          (click)="stage(p, row.cents)">
                    @if (s) { <span class="value">{{ s.quantity | number: '1.0-0' }}</span> }
                    @if (mine) { <span class="mine" [title]="'Your resting ' + p + ' orders here'">{{ mine }}</span> }
                  </button>
                </td>
                @if (first) { <th scope="row" class="price">{{ row.cents }}</th> }
              }
            </tr>
          }
        </tbody>
      </table>
    </div>
    <app-outright-orders [orders]="orders()" [symbol]="symbol()" (changed)="load()" />
  `,
  styles: `
    :host { display: flex; flex-direction: column; gap: 0.4rem; height: 100%; min-height: 0; }
    .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; font-size: 0.85rem; }
    .controls input { width: 4.5rem; }
    .sides { display: inline-flex; }
    .sides button { padding: 0.15rem 0.7rem; border: 1px solid var(--border); background: var(--surface); cursor: pointer; }
    .sides button[aria-checked='true'].buy { background: color-mix(in srgb, #257de0 45%, var(--surface)); border-color: #257de0; font-weight: 700; }
    .sides button[aria-checked='true'].sell { background: color-mix(in srgb, #e5484d 45%, var(--surface)); border-color: #e5484d; font-weight: 700; }
    .hint, .sent { margin: 0; font-size: 0.85rem; }
    .hint { padding: 0.3rem 0.5rem; border-left: 3px solid #d4a017; background: color-mix(in srgb, #d4a017 10%, var(--surface)); }
    .confirm { display: flex; flex-wrap: wrap; gap: 0.5rem; align-items: center; padding: 0.4rem 0.5rem; border: 1px solid var(--border); background: var(--surface); }
    .confirm .send { font-weight: 700; }
    .confirm .buy { color: #257de0; }
    .confirm .sell { color: #e5484d; }
    .scroll { flex: 1; min-height: 8rem; overflow: auto; border: 1px solid var(--border); }
    table.ladder { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums; font-size: 0.85rem; }
    thead th { position: sticky; top: 0; z-index: 2; background: var(--surface); padding: 0.2rem; border-bottom: 1px solid var(--border); }
    tr { height: ${ROW_PX}px; }
    tr.above > * { background: color-mix(in srgb, #e5484d 10%, var(--surface)); }
    tr.below > * { background: color-mix(in srgb, #257de0 12%, var(--surface)); }
    tr.mid > * { border-top: 2px solid var(--muted); }
    th.price { width: 4.5rem; text-align: center; font-weight: 600; }
    td.size { padding: 0; width: 40%; }
    td.size.ask { background: color-mix(in srgb, #e5484d 38%, var(--surface)); }
    td.size.bid { background: color-mix(in srgb, #257de0 38%, var(--surface)); }
    td.size button { display: flex; justify-content: flex-end; gap: 0.4rem; align-items: center; width: 100%; height: ${ROW_PX}px; padding: 0 0.5rem; border: 0; background: none; cursor: pointer; font: inherit; }
    td.size.second button { justify-content: flex-start; flex-direction: row-reverse; }
    td.size button:disabled { cursor: default; color: inherit; }
    td.size button:not(:disabled):hover { outline: 2px solid var(--accent, #257de0); outline-offset: -2px; }
    .value { font-weight: 600; }
    .mine { padding: 0 0.3rem; border-radius: 3px; background: #d4a017; color: #000; font-size: 0.75rem; font-weight: 700; }
  `,
})
export class OutrightLadder implements OnInit, AfterViewInit, OnDestroy {
  readonly symbol = input<string | null>(null);
  /** Each platform's book (the trading screen's depth), prices in the contract's terms. */
  readonly books = input<Partial<Record<OutrightPlatform, BookDepth>>>({});
  /** Whether its cells place orders (not on a finished event). */
  readonly enabled = input(false);
  /** Live trading off: its orders are paper ones. */
  readonly paper = input(true);
  readonly hint = input<OutrightHint | null>(null);

  protected readonly platforms = OUTRIGHT_PLATFORMS;
  protected readonly side = signal<'buy' | 'sell'>('buy');
  protected readonly quantity = signal(1);
  protected readonly pending = signal<{ platform: OutrightPlatform; action: 'buy' | 'sell'; cents: number; quantity: number; trade_id: string | null } | null>(null);
  protected readonly sending = signal(false);
  protected readonly error = signal('');
  protected readonly sent = signal('');
  protected readonly orders = signal<OutrightOrder[]>([]);
  private readonly dropped = signal<OutrightHint | null>(null);
  private readonly scroller = viewChild<ElementRef<HTMLElement>>('scroller');
  private timer?: ReturnType<typeof setInterval>;

  protected readonly rows = computed(() => outrightRows(this.books()));
  protected readonly mid = computed(() => middle(this.books()));
  /** The trade being hedged, if the ladder was opened from one on this contract. */
  protected readonly hedging = computed(() => {
    const h = this.hint();
    return h && h.trade_id && h.symbol === this.symbol() && h !== this.dropped() ? h : null;
  });

  constructor() {
    effect(() => { // a hint sets the side and quantity to the short leg's
      const h = this.hint();
      if (h?.action) {
        this.side.set(h.action);
      }
      if (h?.quantity) {
        this.quantity.set(Math.ceil(h.quantity));
      }
    });
    let centred: string | null = null;
    effect(() => { // scroll to the market when it's first shown
      const symbol = this.symbol();
      const books = this.books();
      if (symbol !== centred && OUTRIGHT_PLATFORMS.some((p) => books[p]?.bids.length || books[p]?.asks.length)) {
        centred = symbol;
        this.wantCentre = true;
        setTimeout(() => this.centre());
      }
    });
  }

  ngOnInit(): void {
    void this.load();
    this.timer = setInterval(() => void this.load(), 3000);
  }

  ngOnDestroy(): void {
    clearInterval(this.timer);
    this.observer?.disconnect();
  }

  private wantCentre = false;
  private observer?: ResizeObserver;

  ngAfterViewInit(): void {
    const box = this.scroller()?.nativeElement;
    if (box && typeof ResizeObserver !== 'undefined') { // shown again (another tab was in front): centre if it couldn't be
      this.observer = new ResizeObserver(() => {
        if (this.wantCentre && box.clientHeight > 0) {
          this.centre();
        }
      });
      this.observer.observe(box);
    }
  }

  protected centre(): void {
    const box = this.scroller()?.nativeElement;
    if (box && box.clientHeight > 0) {
      this.wantCentre = false;
      box.scrollTop = Math.max(0, (99 - this.mid()) * ROW_PX - box.clientHeight / 2 + ROW_PX);
    }
  }

  protected clearHint(): void {
    this.dropped.set(this.hint());
  }

  /** The contracts left on my resting orders on a platform at a price ("B3", "S2"), or ''. */
  protected mineAt(platform: OutrightPlatform, cents: number): string {
    const here = this.orders().filter((o) => o.symbol === this.symbol() && o.platform === platform && ['resting', 'unknown'].includes(o.status)
      && Math.round(o.price * 100) === cents);
    return here.map((o) => (o.action === 'buy' ? 'B' : 'S') + Math.round((o.quantity - o.filled) * 100) / 100).join(' ');
  }

  protected stage(platform: OutrightPlatform, cents: number): void {
    this.error.set('');
    this.sent.set('');
    const quantity = this.quantity();
    if (!this.enabled() || !this.symbol()) {
      return;
    }
    if (!Number.isInteger(quantity) || quantity < 1) {
      this.error.set('The quantity must be a whole number of contracts, 1 or more');
      return;
    }
    this.pending.set({ platform, action: this.side(), cents, quantity, trade_id: this.hedging()?.trade_id ?? null });
  }

  protected async send(): Promise<void> {
    const p = this.pending();
    const symbol = this.symbol();
    if (!p || !symbol) {
      return;
    }
    this.sending.set(true);
    this.error.set('');
    try {
      const response = await fetch('/api/predictions/trading/outright', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, platform: p.platform, action: p.action, quantity: p.quantity, price: p.cents / 100, trade_id: p.trade_id }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.error.set(typeof body.detail === 'string' ? body.detail : `Not sent (HTTP ${response.status})`);
        return;
      }
      const o = body.order as OutrightOrder;
      this.pending.set(null);
      this.sent.set(`${o.platform}: ${o.status}${o.filled ? `, ${o.filled} filled` : ''}${o.trade_id ? ` (recorded on trade ${o.trade_id})` : ''}${o.message ? ` · ${o.message}` : ''}`);
      await this.load();
    } catch {
      this.error.set("Couldn't reach the server; check the platform before sending again");
    } finally {
      this.sending.set(false);
    }
  }

  async load(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/outright');
      if (response.ok) {
        this.orders.set(((await response.json()).orders ?? []) as OutrightOrder[]);
      }
    } catch { /* tried again shortly */ }
  }
}
