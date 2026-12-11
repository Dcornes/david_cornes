import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, OnInit, signal } from '@angular/core';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { execution, Execution } from './analytics-stats';
import { filled, hedgeOf, TradeLegs, waiting } from './trade-legs';

/** A row of the trades table: a fill, or an order that ended with nothing filled. */
type Entry = { kind: 'trade'; e: Execution; key: string } | { kind: 'unfilled'; order: PaperOrder; key: string };

/** Trades listed at most (newest first). */
const ROWS = 300;

/** One of the real accounts' fills, as /trading/fills/exchanges reads it. */
interface ExchangeFill {
  platform: 'Kalshi' | 'Polymarket';
  fill_id: string;
  order_id: string | null;
  market: string;
  symbol: string | null;
  action: 'buy' | 'sell' | null;
  price: number | null;
  quantity: number | null;
  taker: boolean | null;
  fee: number | null;
  at: string | null;
}

/** The exchange fills not sent from here: Kalshi's by order id; Polymarket's (no order id) by market, price, quantity and time. */
export function outsideFills(exchange: ExchangeFill[], fills: PaperFill[], seconds: number): ExchangeFill[] {
  const kalshiIds = new Set<string>();
  const polymarketLegs: { symbol: string; price: number; left: number; at: number }[] = [];
  for (const fill of fills) {
    for (const leg of fill.legs) {
      if (leg.platform === 'Kalshi' && leg.exchange_order_id) {
        kalshiIds.add(leg.exchange_order_id);
      } else if (leg.platform === 'Polymarket' && (leg.quantity ?? 0) > 0) {
        polymarketLegs.push({ symbol: fill.symbol, price: leg.price, left: leg.quantity ?? 0, at: Date.parse(fill.at) });
      }
    }
  }
  return exchange.filter((f) => {
    if (f.platform === 'Kalshi') {
      return !f.order_id || !kalshiIds.has(f.order_id);
    }
    const at = f.at ? Date.parse(f.at) : NaN;
    const leg = polymarketLegs.find((l) => l.symbol === f.symbol && l.left >= (f.quantity ?? 0) - 1e-9 && f.price != null
      && Math.abs(l.price - f.price) < 0.0051 && Math.abs(l.at - at) <= seconds * 1000);
    if (leg) {
      leg.left -= f.quantity ?? 0; // one leg can fill in several trades
      return false;
    }
    return true;
  });
}

/**
 * The trades tab: every fill (paper or live, as on show), newest first, expected vs filled, with
 * whether its two legs hedged each other. A row's arrow opens its Kalshi and Polymarket legs: the
 * contract, the order's direction (+/−), the price and the contracts filled.
 */
@Component({
  selector: 'app-trades-view',
  imports: [DatePipe, DecimalPipe, TradeLegs],
  template: `
    <div class="trades">
      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search trades" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyUnhedged()" (change)="onlyUnhedged.set($any($event.target).checked)" /> Unhedged only</label>
        <label title="Orders that ended with nothing filled (an immediate-or-cancel order that didn't match)"><input type="checkbox" [checked]="showUnfilled()" (change)="showUnfilled.set($any($event.target).checked)" /> Unfilled orders</label>
        <button type="button" class="refresh" (click)="load()" [disabled]="loading()">{{ loading() ? 'Reading…' : 'Refresh' }}</button>
        <span class="muted">{{ rows().length }} of {{ all().length }} trades ({{ live() ? 'live' : 'paper' }}) · {{ unhedgedCount() }} unhedged</span>
        @if (error()) { <span class="error" role="alert">{{ error() }}</span> }
      </div>
      <div class="scroll">
        <table>
          <thead>
            <tr>
              <th scope="col"><span class="visually-hidden">Open</span></th>
              <th scope="col">Time</th><th scope="col" class="name">Market</th><th scope="col">Side</th><th scope="col">Qty</th>
              <th scope="col" title="Simulated latency: how long the paper order took to reach the book (the Paper latency switch)">Delay</th>
              <th scope="col" title="The book's best price when the order was sent">Expected</th><th scope="col">Limit</th><th scope="col">Filled</th>
              <th scope="col">Slippage</th><th scope="col" title="Kalshi leg: its best price as it filled → its fill price">Kalshi leg</th>
              <th scope="col" title="Polymarket leg: its best price as it filled → its fill price">Poly leg</th>
              <th scope="col" title="Whether both legs filled the same number of contracts">Hedged</th>
              <th scope="col">Waited</th>
              <th scope="col" title="Every leg's fees: open the row for each exchange's">Fees ($)</th><th scope="col">Net P/L ($)</th>
            </tr>
          </thead>
          <tbody>
            @for (entry of rows(); track entry.key) {
              @if (entry.kind === 'unfilled') {
                @let o = entry.order;
                <tr class="unfilled">
                  <td></td>
                  <td>{{ o.placed | date: 'MMM d, h:mm:ss a' }}</td>
                  <th scope="row" class="name">{{ o.symbol }}@if (o.live) {<span class="tag live">live</span>}<span class="tag">not filled</span></th>
                  <td [class]="o.side">{{ o.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                  <td>{{ o.quantity | number: '1.0-2' }}</td>
                  <td>{{ o.delay_ms == null ? '–' : ms(o.delay_ms) }}</td>
                  <td>{{ o.arrival == null ? '–' : cents(o.arrival) }}</td><td>{{ cents(o.price) }}</td><td>–</td><td>–</td>
                  <td colspan="2" class="muted left" [title]="'Order ' + o.id">{{ o.status }}{{ o.reason ? ' (' + o.reason + ')' : '' }}: nothing filled{{ o.live ? ', so no legs were sent' : '' }}</td>
                  <td class="hedge none">–</td><td>–</td><td>–</td><td>–</td>
                </tr>
              } @else {
              @let e = entry.e;
              @let k = entry.key;
              @let open = opened().has(k);
              @let h = hedge(e);
              <tr [class.unhedged]="h.state === 'unhedged'">
                <td>
                  <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-label]="(open ? 'Close ' : 'Open ') + e.fill.symbol + ' legs'" (click)="toggle(k)">
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  </button>
                </td>
                <td>{{ e.fill.at | date: 'MMM d, h:mm:ss a' }}</td>
                <th scope="row" class="name">{{ e.fill.symbol }}@if (e.fill.live) {<span class="tag live">live</span>}@if (e.fill.resting) {<span class="tag">resting</span>}</th>
                <td [class]="e.side">{{ e.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                <td>{{ e.quantity | number: '1.0-2' }}</td>
                <td>{{ ms(e.fill.delay_ms ?? null) }}</td>
                <td>{{ e.arrival ?? '–' }}</td><td>{{ e.limit ?? '–' }}</td><td><strong>{{ e.price }}</strong></td>
                <td [class]="tone(e.slippage)">{{ signed(e.slippage) }}</td>
                @for (platform of platforms; track platform) {
                  @let leg = legOf(e, platform);
                  <td [class]="leg ? 'leg-' + leg.action : ''" [title]="leg ? leg.action + ' YES' : ''">
                    @if (leg && unfilledLeg(e, platform); as why) {
                      <span class="not-filled" [title]="leg.action + ' YES at ' + (leg.price * 100 | number: '1.1-1') + '¢ was sent'">not filled ({{ why }})</span>
                    } @else if (leg) {
                      {{ leg.expected == null ? '–' : (leg.expected * 100 | number: '1.1-1') }} → {{ leg.price * 100 | number: '1.1-1' }}
                      <span [class]="tone(leg.slippage)">({{ signed(leg.slippage) }})</span>
                    } @else { – }
                  </td>
                }
                <td class="hedge" [class]="'hedge ' + h.state">{{ h.state === 'hedged' ? 'Yes' : h.state === 'unhedged' ? 'No (' + (h.unhedged | number: '1.0-2') + ')' : h.state === 'waiting' ? 'Waiting' : 'Neither filled' }}</td>
                <td>{{ wait(e.wait) }}</td>
                <td [title]="feeSplit(e.fill)">{{ e.fill.fees | number: '1.2-4' }}</td>
                <td [class]="pnl(e.fill.net_pnl)" [title]="e.fill.expected_net_pnl == null ? '' : 'From what the legs filled at; the paper book expected ' + money(e.fill.expected_net_pnl)">{{ money(e.fill.net_pnl) }}</td>
              </tr>
              @for (leg of hedgedLegs(e); track leg.platform) {
                @let mh = leg.market_hedge!;
                <tr class="market-hedge">
                  <td></td>
                  <td>{{ e.fill.at | date: 'MMM d, h:mm:ss a' }}</td>
                  <th scope="row" class="name">↳ Market hedge <span class="muted">{{ leg.platform }} · {{ e.fill.symbol }}</span></th>
                  <td [class]="leg.action">{{ leg.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                  <td>{{ mh.quantity | number: '1.0-2' }}</td>
                  <td>–</td><td>–</td>
                  <td>{{ mh.limit == null ? 'market' : cents(mh.limit) }}</td>
                  <td><strong>{{ mh.price == null ? '–' : cents(mh.price) }}</strong></td>
                  <td>–</td>
                  <td colspan="2" class="left" [class.not-filled]="mh.filled < mh.quantity - 1e-9">{{ mh.filled | number: '1.0-2' }} of {{ mh.quantity | number: '1.0-2' }} filled ({{ mh.status }})</td>
                  <td>–</td><td>–</td><td>–</td><td>–</td>
                </tr>
              }
              @if (open) {
                <tr class="detail">
                  <td></td>
                  <td colspan="15">
                    <app-trade-legs [fill]="e.fill" />
                    <p class="muted small">{{ h.label }} · order {{ e.fill.order_id }}{{ e.fill.auto ? ' (auto trader)' : '' }}{{ e.fill.trade_id ? ' · trade ' + e.fill.trade_id : '' }}</p>
                  </td>
                </tr>
              }
              }
            } @empty {
              <tr><td colspan="16" class="muted">{{ loading() ? 'Reading the trades…' : 'No trades match.' }}</td></tr>
            }
          </tbody>
        </table>
      </div>
      @if (matching().length > rows().length) {
        <p class="muted small">The newest {{ rows().length }} of {{ matching().length }} trades.</p>
      }
      @if (live()) {
        <section class="outside" aria-labelledby="outside-title">
          <h3 id="outside-title">Trades placed on the exchanges' own sites <span class="muted">fills on the real accounts over the last {{ days }} days that no order here sent</span></h3>
          <div class="tools">
            @if (exchange(); as ex) { <span class="muted">Read {{ ex.at | date: 'h:mm:ss a' }} · {{ outside().length }} of {{ ex.fills.length }} fills</span> }
            @for (e of exchangeErrors(); track e) { <span class="error" role="alert">{{ e }}</span> }
          </div>
          <div class="scroll short">
            <table>
              <thead>
                <tr><th scope="col">Time</th><th scope="col" class="name">Platform</th><th scope="col" class="name">Market</th><th scope="col">Side</th>
                  <th scope="col">Price (YES)</th><th scope="col">Qty</th><th scope="col">Taker</th><th scope="col">Fee ($)</th><th scope="col" class="name">Order id</th></tr>
              </thead>
              <tbody>
                @for (f of outside(); track f.platform + f.fill_id) {
                  <tr>
                    <td>{{ f.at ? (f.at | date: 'MMM d, h:mm:ss a') : '–' }}</td>
                    <td class="name">{{ f.platform }}</td>
                    <th scope="row" class="name">{{ f.symbol ?? f.market }}@if (f.symbol) { <span class="muted">{{ f.market }}</span> }</th>
                    <td [class]="f.action ?? ''" [title]="f.action ? '' : 'Polymarket US does not say which way a trade went'">{{ f.action === 'buy' ? '+ Buy YES' : f.action === 'sell' ? '− Sell YES' : '–' }}</td>
                    <td>{{ f.price == null ? '–' : (f.price | number: '1.2-4') }}</td>
                    <td>{{ f.quantity == null ? '–' : (f.quantity | number: '1.0-2') }}</td>
                    <td>{{ f.taker == null ? '–' : f.taker ? 'yes' : 'no' }}</td>
                    <td>{{ f.fee == null ? '–' : (f.fee | number: '1.2-4') }}</td>
                    <td class="name muted">{{ f.order_id ?? '–' }}</td>
                  </tr>
                } @empty {
                  <tr><td colspan="9" class="muted">{{ exchange() ? 'None.' : 'Reading…' }}</td></tr>
                }
              </tbody>
            </table>
          </div>
          <p class="muted small">Kalshi fills are matched to this screen's legs by order id. Polymarket US's trade list gives no order id or side, so its trades are matched by market, price, quantity and time (within {{ matchSeconds }}s).</p>
        </section>
      }
    </div>
  `,
  styles: `
    .trades { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .tools input[type='search'] { min-width: 16rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .refresh { padding: 0.2rem 0.8rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; cursor: pointer; }
    .scroll { overflow: auto; max-height: 75vh; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.3rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    th[scope='row'] { font-weight: 400; }
    .name { text-align: left; }
    .toggle { padding: 0.1rem; border: 0; background: none; color: var(--muted); cursor: pointer; }
    .toggle svg { transition: transform 0.15s; }
    .toggle svg.open { transform: rotate(90deg); }
    tr.detail > td { padding: 0.3rem 0.5rem 0.6rem; background: var(--bg); text-align: left; white-space: normal; }
    .tag { margin-left: 0.35rem; padding: 0 0.3rem; border: 1px solid var(--line); border-radius: 4px; font-size: 0.65rem; color: var(--muted); }
    .tag.live { border-color: #e34948; color: #e34948; }
    .buy, .leg-buy { color: #2e9e5b; }
    .sell, .leg-sell { color: #e34948; }
    .cost, .loss { color: #e34948; }
    .gain { color: #2a78d6; }
    .profit { color: #2e9e5b; }
    .hedge.hedged { color: #2e9e5b; }
    .hedge.unhedged { color: #d4a017; font-weight: 700; }
    .hedge.waiting, .hedge.none { color: var(--muted); }
    tr.unhedged > td:first-child { box-shadow: inset 3px 0 #d4a017; }
    .error { color: #e34948; }
    tr.unfilled > td, tr.unfilled > th { color: var(--muted); }
    tr.market-hedge > td, tr.market-hedge > th { background: color-mix(in srgb, #d4a017 8%, transparent); }
    .left { text-align: left; }
    .not-filled { color: #d4a017; font-weight: 600; }
    .small { margin: 0.3rem 0 0; font-size: 0.7rem; }
    .outside h3 { margin: 0.5rem 0 0.3rem; font-size: 0.85rem; }
    .outside h3 .muted { font-weight: 400; font-size: 0.72rem; }
    .scroll.short { max-height: 40vh; }
  `,
})
export class TradesView implements OnInit {
  /** The fills on show (live or paper, as the screen is), oldest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly live = input(false);
  /** The orders on show (live or paper, as the screen is). */
  readonly orders = input<PaperOrder[]>([]);

  protected readonly platforms = ['Kalshi', 'Polymarket'];
  /** Every fill since the paper accounts' last reset (and every live one), from the database. */
  private readonly review = signal<PaperFill[] | null>(null);
  private readonly reviewOrders = signal<PaperOrder[] | null>(null);
  protected readonly showUnfilled = signal(true);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly search = signal('');
  protected readonly onlyUnhedged = signal(false);
  protected readonly opened = signal(new Set<string>());

  /** The review's fills of the mode on show plus any newer ones on show, oldest first (settlements left out). */
  protected readonly all = computed(() => {
    const shown = this.fills().filter((f) => !f.settlement);
    const review = this.review();
    if (!review) {
      return shown;
    }
    const seen = new Set(review.map((f) => f.trade_id));
    return [...review.filter((f) => !!f.live === this.live() && !f.settlement), ...shown.filter((f) => !f.trade_id || !seen.has(f.trade_id))]
      .sort((a, b) => a.at.localeCompare(b.at));
  });

  protected readonly matching = computed(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    return [...this.all()]
      .reverse()
      .filter((f) => words.every((w) => f.symbol.toLowerCase().includes(w)))
      .filter((f) => !this.onlyUnhedged() || hedgeOf(f).state === 'unhedged');
  });
  /** Orders that ended with nothing filled (not open any more), of the mode on show. */
  protected readonly unfilled = computed(() => {
    const byId = new Map<number, PaperOrder>();
    for (const o of [...(this.reviewOrders() ?? []), ...this.orders()]) {
      byId.set(o.id, o);
    }
    return [...byId.values()].filter((o) => !!o.live === this.live() && o.status !== 'open' && o.filled <= 0);
  });

  /** The trades, and unfilled orders when shown, newest first. */
  protected readonly rows = computed<Entry[]>(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const entries: (Entry & { at: string })[] = this.matching().slice(0, ROWS).map((f, i) => {
      const e = execution(f);
      return { kind: 'trade' as const, e, key: this.key(e, i), at: f.at };
    });
    if (this.showUnfilled() && !this.onlyUnhedged()) {
      for (const o of this.unfilled()) {
        if (words.every((w) => o.symbol.toLowerCase().includes(w))) {
          entries.push({ kind: 'unfilled', order: o, key: `order-${o.id}`, at: o.placed });
        }
      }
    }
    return entries.sort((a, b) => b.at.localeCompare(a.at)).slice(0, ROWS);
  });
  protected readonly unhedgedCount = computed(() => this.all().filter((f) => hedgeOf(f).state === 'unhedged').length);

  protected readonly days = 7;
  protected readonly matchSeconds = 120;
  protected readonly exchange = signal<{ fills: ExchangeFill[]; errors: Record<string, string>; at: string } | null>(null);
  protected readonly exchangeErrors = computed(() => Object.entries(this.exchange()?.errors ?? {}).map(([p, why]) => `${p}: ${why}`));
  /** Fills on the real accounts that no order here sent (placed on the exchanges' own sites). */
  protected readonly outside = computed(() => {
    const ex = this.exchange();
    if (!ex) {
      return [];
    }
    const review = this.review() ?? [];
    return outsideFills(ex.fills, [...review.filter((f) => f.live), ...this.fills().filter((f) => f.live)], this.matchSeconds);
  });

  ngOnInit(): void {
    void this.load();
  }

  private async loadExchange(): Promise<void> {
    try {
      const response = await fetch(`/api/predictions/trading/fills/exchanges?days=${this.days}`);
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.exchange.set(body);
    } catch (error) {
      const why = `Couldn't read them (${(error as Error).message})`;
      this.exchange.set({ fills: [], errors: { Kalshi: why, Polymarket: why }, at: new Date().toISOString() });
    }
  }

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
      this.reviewOrders.set((body.orders ?? null) as PaperOrder[] | null);
      this.error.set('');
    } catch (error) {
      this.error.set(`Couldn't read every trade (${(error as Error).message}): the latest only`);
    } finally {
      this.loading.set(false);
    }
  }

  protected key(e: Execution, index: number): string {
    return e.fill.trade_id ?? `${e.fill.order_id}-${e.fill.at}-${index}`;
  }

  protected toggle(key: string): void {
    const next = new Set(this.opened());
    if (!next.delete(key)) {
      next.add(key);
    }
    this.opened.set(next);
  }

  protected hedge(e: Execution) {
    return hedgeOf(e.fill);
  }

  /** Why a leg filled nothing (its status), or '' if it filled. */
  protected unfilledLeg(e: Execution, platform: string): string {
    const leg = e.fill.legs.find((l) => l.platform === platform);
    if (!leg || waiting(e.fill, leg) || filled(e.fill, leg) > 1e-9) {
      return '';
    }
    return leg.status ?? 'unfilled';
  }

  /** Each exchange's fees on a trade, e.g. "Kalshi 0.0158 · Polymarket 0.0000". */
  protected feeSplit(fill: PaperFill): string {
    return fill.legs.map((l) => `${l.platform} ${l.fee == null ? 'not known' : l.fee.toFixed(4)}`).join(' · ');
  }

  /** The legs a market hedge was sent for. */
  protected hedgedLegs(e: Execution) {
    return e.fill.legs.filter((l) => !!l.market_hedge);
  }

  protected cents(value: number): string {
    return (Math.round(value * 10000) / 100).toString();
  }

  protected legOf(e: Execution, platform: string) {
    return e.legs.find((l) => l.platform === platform) ?? null;
  }

  protected money(value: number): string {
    const rounded = Math.round(value * 100) / 100;
    return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}$${Math.abs(rounded).toFixed(2)}`;
  }

  protected ms(value: number | null): string {
    if (value == null) {
      return '–';
    }
    return value < 1000 ? `${Math.round(value)}ms` : `${Math.round(value / 100) / 10}s`;
  }

  protected signed(value: number | null | undefined): string {
    if (value == null) {
      return '–';
    }
    const rounded = Math.round(value * 100) / 100;
    return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}${Math.abs(rounded).toFixed(2)}¢`;
  }

  protected tone(value: number | null | undefined): string {
    const rounded = Math.round((value ?? 0) * 100);
    return rounded > 0 ? 'cost' : rounded < 0 ? 'gain' : '';
  }

  protected pnl(value: number | null | undefined): string {
    const rounded = Math.round((value ?? 0) * 100);
    return rounded > 0 ? 'profit' : rounded < 0 ? 'loss' : '';
  }

  protected wait(seconds: number | null): string {
    if (seconds == null) {
      return '–';
    }
    if (seconds < 1) {
      return `${Math.round(seconds * 1000)}ms`;
    }
    if (seconds < 10) {
      return `${(Math.round(seconds * 100) / 100).toFixed(2)}s`;
    }
    if (seconds < 120) {
      return `${(Math.round(seconds * 10) / 10).toFixed(1)}s`;
    }
    if (seconds < 7200) {
      return `${Math.round(seconds / 60)}m`;
    }
    return `${Math.round(seconds / 360) / 10}h`;
  }
}
