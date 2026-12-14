import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, OnInit, output, signal } from '@angular/core';
import { KalshiHedgeOrder, PaperFill, PaperLeg, PaperOrder, PositionMark } from '../predictions-page/paper';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { dayKey, execution, Execution, inDays, presetDays } from './analytics-stats';
import { asked, filled, hedgeOf, waiting } from './trade-legs';
import { Expansion } from './expansion';

/**
 * The Trades tab's open rows: collapsed at first, and kept outside the component so they're as left
 * after switching to another tab and back (Expand all / Collapse all is also kept across reloads).
 */
export const TRADES_EXPANSION = new Expansion<string>(false, 'trades-expanded');
import { TradeReplay } from './trade-replay';
import { OutrightHint } from './outright-ladder';
import { OutrightOrder, OutrightOrders } from './outright-orders';
import { markFill, quoteOf } from './trading-stats';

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

/** The Trades tab's Record hedge form: a hedge done by hand on a live trade's short leg. */
interface HedgeForm {
  tradeId: string;
  platform: string;
  action: string;
  missing: number;
  quantity: number;
  price: number | null;
  fee: number | null;
  fillId: string | null;
  at: string | null;
  /** Editing: the index of the hedge by hand on the leg it replaces. */
  replace?: number | null;
}

/** The Trades tab's Kalshi limit order form: a hedge order left resting on Kalshi for a trade's short Kalshi leg. */
interface KalshiOrderForm {
  tradeId: string;
  symbol: string;
  action: string;
  /** Contracts missing and not already on a resting order. */
  free: number;
  quantity: number;
  price: number | null;
}

/** The exchange fills not sent from here: Kalshi's by order id; Polymarket's (no order id) by market, price, quantity and time. */
export function outsideFills(exchange: ExchangeFill[], fills: PaperFill[], seconds: number, outright: OutrightOrder[] = []): ExchangeFill[] {
  const kalshiIds = new Set<string>(outright.filter((o) => o.platform === 'Kalshi' && o.order_id).map((o) => o.order_id!));
  // the outright ladder's Polymarket orders: their trades (no order id given) matched by market and price, up to what each filled,
  // from when it was placed (a resting order can fill much later); the price in either team's terms, at its limit or average
  const ladder = outright.filter((o) => o.platform === 'Polymarket' && o.filled > 0)
    .map((o) => ({ market: o.market, prices: [o.price, o.avg_price].filter((p): p is number => p != null), left: o.filled, from: o.placed_at ? Date.parse(o.placed_at) - seconds * 1000 : -Infinity }));
  const recorded = new Set(fills.flatMap((f) => f.legs.flatMap((l) => (l.manual_hedges ?? []).map((h) => h.fill_id)).filter(Boolean)));
  exchange = exchange.filter((f) => !recorded.has(f.fill_id)); // recorded as a hedge done by hand
  const polymarketLegs: { symbol: string; price: number; left: number; at: number }[] = [];
  for (const fill of fills) {
    for (const leg of fill.legs) {
      if (leg.platform === 'Kalshi') { // hedges sent to Kalshi from the Trades tab
        (leg.manual_hedges ?? []).forEach((h) => h.order_id && kalshiIds.add(h.order_id));
        if (leg.kalshi_order?.order_id) {
          kalshiIds.add(leg.kalshi_order.order_id);
        }
      }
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
    const sent = ladder.find((o) => o.market === f.market && o.left >= (f.quantity ?? 0) - 1e-9 && f.price != null && !(at < o.from)
      && o.prices.some((p) => Math.abs(p - f.price!) < 0.0051 || Math.abs(1 - p - f.price!) < 0.0051));
    if (sent) {
      sent.left -= f.quantity ?? 0;
      return false;
    }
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
  imports: [DatePipe, DecimalPipe, OutrightOrders, TradeReplay],
  styleUrl: './sheet.css',
  template: `
    <div class="trades">
      <div class="tools">
        <div class="range" role="radiogroup" aria-label="Days shown">
          @for (p of presets; track p.id) {
            <button type="button" role="radio" [attr.aria-checked]="preset() === p.id" (click)="usePreset(p.id)">{{ p.label }}</button>
          }
        </div>
        <span class="dates" role="group" aria-label="Date range">
          <label>From <input type="date" [value]="from()" [max]="to() || today()" (change)="setDays($any($event.target).value, to())" /></label>
          <label>to <input type="date" [value]="to()" [min]="from()" [max]="today()" (change)="setDays(from(), $any($event.target).value)" /></label>
        </span>
        <input type="search" placeholder="Search markets" aria-label="Search trades" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyUnhedged()" (change)="onlyUnhedged.set($any($event.target).checked)" /> Unhedged only</label>
        <label title="Orders that ended with nothing filled (an immediate-or-cancel order that didn't match)"><input type="checkbox" [checked]="showUnfilled()" (change)="showUnfilled.set($any($event.target).checked)" /> Unfilled orders</label>
        <span class="expand-all">
          <button type="button" (click)="expand.expandAll()" [disabled]="expand.expanded()">Expand all</button>
          <button type="button" (click)="expand.collapseAll()" [disabled]="expand.collapsed()">Collapse all</button>
        </span>
        <button type="button" class="refresh" (click)="load()" [disabled]="loading()">{{ loading() ? 'Reading…' : 'Refresh' }}</button>
        <span class="muted">{{ rows().length }} of {{ all().length }} trades {{ rangeText() }} ({{ live() ? 'live' : 'paper' }}) · {{ unhedgedCount() }} unhedged</span>
        @if (error()) { <span class="error" role="alert">{{ error() }}</span> }
      </div>
      <div class="scroll">
        <table class="sheet">
          <thead>
            <tr>
              <th scope="col" class="toggle-cell"><span class="visually-hidden">Open</span></th>
              <th scope="col">Time</th><th scope="col" class="name">Market</th><th scope="col">Side</th><th scope="col">Qty</th>
              <th scope="col" title="Simulated latency: how long the paper order took to reach the book (the Paper latency switch)">Delay</th>
              <th scope="col" title="The book's best price when the order was sent">Expected</th><th scope="col">Limit</th><th scope="col">Filled</th>
              <th scope="col" title="A resting order's hedge: the Kalshi price its Polymarket quote was built on → the price the hedge actually filled at on Kalshi (after any stepped tries or market hedge), and the cents that cost against the plan">Hedge fill</th>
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
                <tr class="summary unfilled">
                  <td class="toggle-cell"></td>
                  <td>{{ o.placed | date: 'MMM d, h:mm:ss a' }}</td>
                  <th scope="row" class="name">{{ o.symbol }}@if (o.live) {<span class="tag live">live</span>}<span class="tag">not filled</span></th>
                  <td [class]="o.side">{{ o.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                  <td>{{ o.quantity | number: '1.0-2' }}</td>
                  <td>{{ o.delay_ms == null ? '–' : ms(o.delay_ms) }}</td>
                  <td>{{ o.arrival == null ? '–' : cents(o.arrival) }}</td><td>{{ cents(o.price) }}</td><td>–</td><td>–</td><td>–</td>
                  <td colspan="2" class="muted left" [title]="'Order ' + o.id">{{ o.status }}{{ o.reason ? ' (' + o.reason + ')' : '' }}: nothing filled{{ o.live ? ', so no legs were sent' : '' }}</td>
                  <td class="hedge none">–</td><td>–</td><td>–</td><td>–</td>
                </tr>
              } @else {
              @let e = entry.e;
              @let k = entry.key;
              @let open = expand.isOpen(k);
              @let h = hedge(e);
              <tr class="summary" [class.unhedged]="h.state === 'unhedged'">
                <td class="toggle-cell">
                  <button type="button" class="toggle" [attr.aria-expanded]="open" [attr.aria-label]="(open ? 'Close ' : 'Open ') + e.fill.symbol + ' legs'" (click)="toggle(k)">
                    <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  </button>
                </td>
                <td>{{ e.fill.at | date: 'MMM d, h:mm:ss a' }}</td>
                <th scope="row" class="name" [title]="h.label + ' · order ' + e.fill.order_id + (e.fill.auto ? ' (auto trader)' : '') + (e.fill.trade_id ? ' · trade ' + e.fill.trade_id : '')">{{ e.fill.symbol }}@if (e.fill.live) {<span class="tag live">live</span>}@if (e.fill.resting) {<span class="tag">resting</span>}</th>
                <td [class]="e.side">{{ e.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                <td>{{ e.quantity | number: '1.0-2' }}</td>
                <td>{{ ms(e.fill.delay_ms ?? null) }}</td>
                <td>{{ e.arrival ?? '–' }}</td><td>{{ e.limit ?? '–' }}</td><td><strong>{{ e.price }}</strong></td>
                @let hf = hedgeFill(e);
                <td [title]="hf ? hf.title : ''">
                  @if (!hf) { – } @else if (hf.filled == null) { <span class="not-filled">{{ hf.quoted * 100 | number: '1.1-1' }} → not filled</span> } @else {
                    {{ hf.quoted * 100 | number: '1.1-1' }} → <strong>{{ hf.filled * 100 | number: '1.1-1' }}</strong><span [class]="tone(hf.against)"> ({{ signed(hf.against) }})</span>
                  }
                </td>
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
                <td class="hedge" [class]="'hedge ' + h.state">{{ h.state === 'hedged' ? 'Yes' : h.state === 'unhedged' ? 'No (' + (h.unhedged | number: '1.0-2') + ')' : h.state === 'waiting' ? 'Waiting' : 'Neither filled' }}@if (byHand(e.fill)) {<span class="tag" title="Hedged by hand, recorded here">by hand</span>}@if (h.state === 'unhedged' && !e.fill.settlement) {<button type="button" class="link ladder-link" (click)="openLadder(e.fill)" [attr.aria-label]="'Trade ' + e.fill.symbol + ' on the outright ladder'" title="Open this market's outright ladder on the Trading tab, to hedge or trade it on either exchange">ladder</button>}</td>
                <td>{{ wait(e.wait) }}</td>
                <td [title]="feeSplit(e.fill)">{{ e.fill.fees | number: '1.2-4' }}</td>
                <td [class]="pnl(e.fill.net_pnl)" [title]="pnlTitle(e.fill)">{{ money(e.fill.net_pnl) }}@if (e.fill.open_marks) {<span class="tag open" [class.unpriced]="unpriced(e.fill)">{{ unpriced(e.fill) ? 'open, no price' : 'open' }}</span>}@if (e.fill.net_pnl < 0 && e.fill.trade_id && !e.fill.settlement) {<button type="button" class="link why" (click)="showReplay(k, e.fill.trade_id)" [attr.aria-label]="'Why ' + e.fill.symbol + ' lost: replay its books'" title="Replay the order books around this trade and see what went wrong">why?</button>}</td>
              </tr>
              @if (open) {
              @for (leg of e.fill.legs; track leg.platform) {
                @let x = legOf(e, leg.platform);
                @let got = legFilled(e.fill, leg);
                <tr class="leg">
                  <td class="toggle-cell"></td>
                  <td></td>
                  <th scope="row" class="name">{{ leg.platform }}@if (leg.platform === 'Kalshi' && e.fill.ticker) { <span class="muted">{{ e.fill.ticker }}</span> }</th>
                  <td [class]="leg.action">{{ leg.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                  <td [class.not-filled]="got < legAsked(e.fill) - 1e-9">{{ got | number: '1.0-2' }} of {{ legAsked(e.fill) | number: '1.0-2' }}</td>
                  <td>–</td>
                  <td>{{ x?.expected == null ? '–' : cents(x!.expected!) }}</td>
                  <td>{{ leg.limit_price == null ? '–' : cents(leg.limit_price) }}</td>
                  <td><strong>{{ cents(leg.price) }}</strong></td>
                  <td>–</td>
                  <td [class]="tone(x?.slippage)">{{ signed(x?.slippage) }}</td>
                  <td colspan="2" class="text" [title]="legText(leg)">{{ legText(leg) || '–' }}</td>
                  <td [class.not-filled]="!!leg.status && leg.status !== 'paper' && leg.status !== 'filled'">{{ leg.status ?? 'paper' }}</td>
                  <td>{{ ms(leg.latency_ms ?? null) }}</td>
                  <td>{{ leg.fee == null ? '–' : (leg.fee | number: '1.2-4') }}</td>
                  <td></td>
                </tr>
              }
              @if (e.fill.trade_id && !e.fill.settlement) {
                <tr class="replay-row">
                  <td class="toggle-cell"></td>
                  <td colspan="16" class="left">
                    <button type="button" class="replay-toggle" [attr.aria-expanded]="replay() === e.fill.trade_id" (click)="toggleReplay(e.fill.trade_id)">{{ replay() === e.fill.trade_id ? 'Hide the books' : 'Replay the books' }}</button>
                    <span class="muted small">Both platforms' books from 1 s before the fill to 2 s after (trades from Dec 13 on), and what they say went wrong.</span>
                    @if (replay() === e.fill.trade_id) { <app-trade-replay class="replay" [tradeId]="e.fill.trade_id" /> }
                  </td>
                </tr>
              }
              @for (leg of hedgedLegs(e); track leg.platform) {
                @let mh = leg.market_hedge!;
                <tr class="leg market-hedge">
                  <td class="toggle-cell"></td>
                  <td>{{ e.fill.at | date: 'MMM d, h:mm:ss a' }}</td>
                  <th scope="row" class="name">↳ Market hedge <span class="muted">{{ leg.platform }} · {{ e.fill.symbol }}</span></th>
                  <td [class]="leg.action">{{ leg.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                  <td>{{ mh.quantity | number: '1.0-2' }}</td>
                  <td>–</td><td>–</td>
                  <td>{{ mh.limit == null ? 'market' : cents(mh.limit) }}</td>
                  <td><strong>{{ mh.price == null ? '–' : cents(mh.price) }}</strong></td>
                  <td>–</td><td>–</td>
                  <td colspan="2" class="left" [class.not-filled]="mh.filled < mh.quantity - 1e-9">{{ mh.filled | number: '1.0-2' }} of {{ mh.quantity | number: '1.0-2' }} filled ({{ mh.status }})</td>
                  <td>–</td><td>–</td><td>–</td><td>–</td>
                </tr>
              }
              @for (leg of e.fill.legs; track leg.platform) {
                @for (m of leg.manual_hedges ?? []; track $index; let i = $index) {
                  <tr class="leg market-hedge by-hand">
                    <td class="toggle-cell"></td>
                    <td>{{ (m.at ?? m.recorded_at ?? e.fill.at) | date: 'MMM d, h:mm:ss a' }}</td>
                    <th scope="row" class="name">{{ m.sent ? '↳ Hedge sent to Kalshi' : '↳ Hedge by hand' }} <span class="muted">{{ leg.platform }} · {{ e.fill.symbol }}{{ m.sent && m.order_id ? ' · order ' + m.order_id : m.fill_id ? ' · fill ' + m.fill_id : '' }}</span></th>
                    <td [class]="leg.action">{{ leg.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                    <td>{{ m.quantity | number: '1.0-2' }}</td>
                    <td>–</td><td>–</td><td>–</td>
                    <td><strong>{{ cents(m.price) }}</strong></td>
                    <td>–</td><td>–</td>
                    <td colspan="2" class="left">@if (m.sent) { sent from here } @else { recorded by hand
                      <button type="button" class="record" (click)="editHedge(e.fill, k, leg.platform, i)">Edit</button>
                      <button type="button" class="record" (click)="removeHedge(e.fill, leg.platform, i)">Remove</button> }
                    </td>
                    <td>–</td><td>–</td><td>{{ m.fee | number: '1.2-4' }}</td><td>–</td>
                  </tr>
                }
              }
              @if (openOrder(e.fill); as o) {
                <tr class="leg market-hedge kalshi-order">
                  <td class="toggle-cell"></td>
                  <td>{{ o.placed_at | date: 'MMM d, h:mm:ss a' }}</td>
                  <th scope="row" class="name">↳ Kalshi limit order <span class="muted">Kalshi · {{ e.fill.symbol }}{{ o.order_id ? ' · order ' + o.order_id : '' }}</span></th>
                  <td [class]="o.action">{{ o.action === 'buy' ? 'Buy' : 'Sell' }} YES</td>
                  <td>{{ o.quantity | number: '1.0-2' }}</td>
                  <td>–</td><td>–</td>
                  <td>{{ cents(o.price) }}</td>
                  <td>–</td><td>–</td><td>–</td>
                  <td colspan="6" class="left">{{ o.filled | number: '1.0-2' }} of {{ o.quantity | number: '1.0-2' }} filled ({{ o.status }}){{ o.message ? ' · ' + o.message : '' }}
                    <button type="button" class="record" [disabled]="sending()" (click)="checkOrder(e.fill)" title="Read the order's fills from Kalshi now (the server also checks every few seconds)">Check</button>
                    @if (o.status === 'resting') {
                      <button type="button" class="record" [disabled]="sending()" (click)="cancelOrder(e.fill)">Cancel order</button>
                    }
                  </td>
                </tr>
              }
              @if (shortLeg(e.fill); as s) {
                <tr class="leg market-hedge missing">
                  <td class="toggle-cell"></td><td></td>
                  <th scope="row" class="name">↳ No hedge <span class="muted">{{ s.platform }}: {{ s.action }} {{ s.missing | number: '1.0-2' }} YES missing{{ s.resting > 1e-9 ? ', ' + (s.resting | number: '1.0-2') + ' on a resting order' : '' }}</span></th>
                  <td colspan="14" class="left">
                    <button type="button" class="record" (click)="startHedge(e.fill, k)" [title]="'Record a hedge you did by hand on ' + s.platform + ' (nothing is sent to the exchange)'">+ Add hedge by hand</button>
                    @if (s.platform === 'Kalshi' && s.free > 1e-9) {
                      <button type="button" class="record send" [disabled]="sending()" (click)="hedgeAtMarket(e.fill)" [title]="'Send a real order to Kalshi now: ' + s.action + ' ' + s.free + ' YES at market (immediate-or-cancel)'">Hedge on Kalshi at market</button>
                      <button type="button" class="record send" [disabled]="sending()" (click)="startOrder(e.fill, k)" title="Leave a real limit order resting on Kalshi; its fills are recorded on this trade as they come">Limit order on Kalshi…</button>
                    }
                    @if (sendError()?.tradeId === e.fill.trade_id) { <span class="error small" role="alert">{{ sendError()!.message }}</span> }
                  </td>
                </tr>
              }
              @if (orderForm()?.tradeId === e.fill.trade_id) {
                @let o = orderForm()!;
                <tr class="detail">
                  <td class="toggle-cell"></td>
                  <td colspan="16">
                    <form class="hedge-form kalshi-form" (submit)="$event.preventDefault(); placeOrder()" [attr.aria-label]="'Place a Kalshi limit order to hedge ' + e.fill.symbol">
                      <h4>Limit order on Kalshi <span class="muted">{{ o.action }} YES, up to {{ o.free | number: '1.0-2' }}. A real order: it rests on Kalshi until it fills or you cancel it.</span></h4>
                      @if (kalshiTop(o.symbol); as top) {
                        <p class="small top-of-book">Kalshi now:
                          <button type="button" class="link" (click)="setOrder({ price: top.bid })" [disabled]="top.bid == null" title="Use the best bid as the limit">bid {{ top.bid == null ? '–' : cents(top.bid) + '¢' }}{{ top.bidSize == null ? '' : ' × ' + (top.bidSize | number: '1.0-0') }}</button>
                          ·
                          <button type="button" class="link" (click)="setOrder({ price: top.ask })" [disabled]="top.ask == null" title="Use the best ask as the limit">ask {{ top.ask == null ? '–' : cents(top.ask) + '¢' }}{{ top.askSize == null ? '' : ' × ' + (top.askSize | number: '1.0-0') }}</button>
                          <span class="muted">({{ o.action === 'buy' ? 'at the ask or above it fills now; below it rests' : 'at the bid or below it fills now; above it rests' }})</span>
                        </p>
                      } @else {
                        <p class="muted small top-of-book">No Kalshi prices for this market on the page now.</p>
                      }
                      <label>Contracts <input class="num" type="number" min="0" [max]="o.free" step="any" required [value]="o.quantity" (input)="setOrder({ quantity: +$any($event.target).value })" /></label>
                      <label>YES limit <input class="num" type="number" min="0.01" max="0.99" step="0.01" required [value]="o.price ?? ''" (input)="setOrder({ price: $any($event.target).value === '' ? null : +$any($event.target).value })" /> $</label>
                      <button type="submit" class="primary" [disabled]="sending() || o.price == null || !(o.quantity > 0) || o.quantity > o.free + 1e-9">{{ sending() ? 'Sending…' : 'Place order' }}</button>
                      <button type="button" (click)="orderForm.set(null)">Cancel</button>
                      @if (orderError()) { <p class="error small">{{ orderError() }}</p> }
                    </form>
                  </td>
                </tr>
              }
              @if (form()?.tradeId === e.fill.trade_id) {
                @let f = form()!;
                <tr class="detail">
                  <td class="toggle-cell"></td>
                  <td colspan="16">
                        <form class="hedge-form" (submit)="$event.preventDefault(); saveHedge()" [attr.aria-label]="'Record a hedge done by hand on ' + e.fill.symbol">
                          <h4>{{ f.replace == null ? 'Record a hedge you did by hand' : 'Edit hedge by hand ' + (f.replace + 1) }} <span class="muted">{{ f.platform }}: {{ f.action }} YES, {{ f.missing | number: '1.0-2' }} missing. Records it here only: nothing is sent to the exchange.</span></h4>
                          @if (candidates(e.fill, f); as list) {
                            @if (list.length) {
                              <p class="small">Your {{ f.platform }} fills on this market since the trade (pick one):</p>
                              <ul class="picks">
                                @for (x of list; track x.fill_id) {
                                  <li><button type="button" [class.picked]="f.fillId === x.fill_id" (click)="pick(x)">{{ x.at | date: 'MMM d, h:mm:ss a' }} · {{ x.action }} {{ x.quantity | number: '1.0-2' }} at {{ (x.price ?? 0) * 100 | number: '1.1-1' }}¢{{ x.fee == null ? '' : ' · fee ' + money(x.fee) }}</button></li>
                                }
                              </ul>
                            } @else {
                              <p class="muted small">{{ exchange() ? 'No ' + f.platform + ' fills on this market since the trade were read: type it in.' : 'Reading your exchange fills…' }}</p>
                            }
                          }
                          @if (f.fillId) {
                            <p class="small">From your {{ f.platform }} fill {{ f.fillId }}: edit any value if it isn't quite right (it stays linked to that fill). <button type="button" class="link" (click)="setForm({ fillId: null, at: null })">Unlink</button></p>
                          }
                          <label>Contracts <input class="num" type="number" min="0" [max]="f.missing" step="any" required [value]="f.quantity" (input)="setForm({ quantity: +$any($event.target).value })" /></label>
                          <label title="What one YES contract cost. Bought NO at 92¢? That's selling YES at 8¢: the opposite side, not this hedge.">YES price <input class="num" type="number" min="0.01" max="0.99" step="0.01" required [value]="f.price ?? ''" (input)="setForm({ price: $any($event.target).value === '' ? null : +$any($event.target).value })" /> $</label>
                          <label>Fee <input class="num" type="number" min="0" step="0.01" placeholder="estimate" [value]="f.fee ?? ''" (input)="setForm({ fee: $any($event.target).value === '' ? null : +$any($event.target).value })" /> $</label>
                          <button type="submit" class="primary" [disabled]="saving() || f.price == null || !(f.quantity > 0)">{{ saving() ? 'Saving…' : f.replace == null ? 'Record hedge' : 'Save changes' }}</button>
                          <button type="button" (click)="form.set(null)">Cancel</button>
                          <p class="muted small">The YES price: what one YES contract cost on {{ f.platform }}. Buying NO at 92¢ is selling YES at 8¢, which is the other side, not this hedge.</p>
                          @if (formError()) { <p class="error small">{{ formError() }}</p> }
                        </form>
                  </td>
                </tr>
              }
              }
              }
            } @empty {
              <tr><td colspan="17" class="muted">{{ loading() ? 'Reading the trades…' : 'No trades match.' }}</td></tr>
            }
          </tbody>
        </table>
      </div>
      @if (matching().length > rows().length) {
        <p class="muted small">The newest {{ rows().length }} of {{ matching().length }} trades.</p>
      }
      @if (live()) {
        <section class="outright-trades" aria-labelledby="outright-title">
          <h3 id="outright-title">Outright orders <span class="muted">sent from the Trading tab's outright ladder over the last 7 days; a hedge's fills are also on its trade above</span></h3>
          <div class="scroll short"><app-outright-orders [selfLoad]="true" (read)="outright.set($event)" /></div>
        </section>
        <section class="outside" aria-labelledby="outside-title">
          <h3 id="outside-title">Trades placed on the exchanges' own sites <span class="muted">fills on the real accounts over the last {{ days }} days that no order here sent</span></h3>
          <div class="tools">
            @if (exchange(); as ex) { <span class="muted">Read {{ ex.at | date: 'h:mm:ss a' }} · {{ outside().length }} of {{ ex.fills.length }} fills</span> }
            @for (e of exchangeErrors(); track e) { <span class="error" role="alert">{{ e }}</span> }
          </div>
          <div class="scroll short">
            <table class="sheet">
              <thead>
                <tr><th scope="col">Time</th><th scope="col" class="name">Platform</th><th scope="col" class="name">Market</th><th scope="col">Side</th>
                  <th scope="col">Price (YES)</th><th scope="col">Qty</th><th scope="col">Taker</th><th scope="col">Fee ($)</th><th scope="col" class="name">Order id</th><th scope="col"><span class="sr-only">Hedge</span></th></tr>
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
                    <td>
                      @if (hedgeFor(f); as target) {
                        <button type="button" class="record" (click)="useAsHedge(f, target)" [title]="'Record it as the hedge of ' + target.symbol + ' at ' + (target.at | date: 'h:mm:ss a')">Use as hedge</button>
                      }
                    </td>
                  </tr>
                } @empty {
                  <tr><td colspan="10" class="muted">{{ exchange() ? 'None.' : 'Reading…' }}</td></tr>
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
    .ladder-link { margin-left: 0.4rem; }
    .trades { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .range { display: inline-flex; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; }
    .range button { padding: 0.2rem 0.7rem; border: 0; background: var(--surface); color: var(--muted); font: inherit; font-size: 0.75rem; font-weight: 600; cursor: pointer; }
    .range button[aria-checked='true'] { background: var(--accent); color: var(--bg); }
    .dates { display: inline-flex; gap: 0.5rem; align-items: center; font-size: 0.75rem; color: var(--muted); }
    .dates input { padding: 0.1rem 0.35rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .tools input[type='search'] { min-width: 16rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .refresh { padding: 0.2rem 0.8rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; cursor: pointer; }
    .scroll { overflow: auto; max-height: 75vh; }
    .name { text-align: left; }
    button.link.why { margin-left: 0.35rem; font-size: var(--text-xs); }
    tr.replay-row > td { background: var(--bg); font-size: var(--text-sm); white-space: normal; }
    .replay-row app-trade-replay { margin: 0.5rem 0 0.25rem; }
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
    tr.unfilled > td, tr.unfilled > th { color: var(--muted); font-weight: 400; }
    table.sheet tr.market-hedge > td, table.sheet tr.market-hedge > th { background: color-mix(in srgb, #d4a017 8%, var(--bg)); }
    .left { text-align: left; }
    .not-filled { color: #d4a017; font-weight: 600; }
    .small { margin: 0.3rem 0 0; font-size: 0.7rem; }
    .outside h3 { margin: 0.5rem 0 0.3rem; font-size: 0.85rem; }
    .outside h3 .muted { font-weight: 400; font-size: 0.72rem; }
    .scroll.short { max-height: 40vh; }
    tr.missing th, tr.missing td { color: var(--muted); }
    .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); }
    button.link { border: 0; background: none; padding: 0; color: var(--accent); text-decoration: underline; cursor: pointer; font-size: inherit; }
    button.record, button.replay-toggle { margin-left: 0.35rem; font-size: 0.7rem; padding: 0.05rem 0.35rem; }
    .hedge-form { display: flex; flex-wrap: wrap; align-items: center; gap: 0.4rem 0.8rem; margin: 0 0 0.6rem; padding: 0.5rem; border: 1px solid var(--line); border-radius: 4px; }
    .hedge-form h4 { flex-basis: 100%; margin: 0; font-size: 0.8rem; }
    .hedge-form h4 .muted { font-weight: 400; }
    .hedge-form p { flex-basis: 100%; margin: 0; }
    .hedge-form .picks { flex-basis: 100%; display: flex; flex-wrap: wrap; gap: 0.3rem; margin: 0; padding: 0; list-style: none; }
    .hedge-form .picks button.picked { outline: 2px solid var(--accent); }
    .hedge-form .error { color: var(--neg, #c0392b); }
    td .error { color: var(--neg, #c0392b); margin-left: 0.5rem; }
    button.record.send { border-color: var(--accent); }
    .tag.open { margin-left: 0.3rem; }
    .tag.open.unpriced { color: var(--neg, #c0392b); }
    .top-of-book button.link:disabled { opacity: 0.5; }
  `,
})
export class TradesView implements OnInit {
  /** The fills on show (live or paper, as the screen is), oldest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly live = input(false);
  /** The orders on show (live or paper, as the screen is). */
  readonly orders = input<PaperOrder[]>([]);
  /** Prices now, and the server's marks and paper results, to mark the review's open positions (markFill). */
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  readonly marks = input<Record<string, PositionMark>>({});
  readonly results = input<Map<string, number>>(new Map());

  protected readonly platforms = ['Kalshi', 'Polymarket'];
  /** Every fill since the paper accounts' last reset (and every live one), from the database. */
  private readonly review = signal<PaperFill[] | null>(null);
  private readonly reviewOrders = signal<PaperOrder[] | null>(null);
  protected readonly showUnfilled = signal(true);
  protected readonly loading = signal(false);
  protected readonly error = signal('');
  protected readonly search = signal('');
  // The days shown: today to start with, or a preset or any range of dates (days start at local midnight)
  protected readonly presets = [
    { id: 'today', label: 'Today' }, { id: 'yesterday', label: 'Yesterday' }, { id: 'week', label: '7 days' },
    { id: 'month', label: '30 days' }, { id: 'all', label: 'All' },
  ] as const;
  protected readonly preset = signal<'today' | 'yesterday' | 'week' | 'month' | 'all' | 'custom'>('today');
  protected readonly from = signal(presetDays('today')[0]);
  protected readonly to = signal(presetDays('today')[1]);
  protected readonly today = signal(dayKey(new Date()));
  protected readonly rangeText = computed(() => {
    const [from, to] = [this.from(), this.to()];
    switch (this.preset()) {
      case 'today':
        return 'today';
      case 'yesterday':
        return 'yesterday';
      case 'all':
        return 'in all';
      default:
        return !from && !to ? 'in all' : from === to ? `on ${from}` : `from ${from || 'the start'} to ${to || 'today'}`;
    }
  });

  protected usePreset(id: 'today' | 'yesterday' | 'week' | 'month' | 'all'): void {
    const [from, to] = presetDays(id);
    this.today.set(dayKey(new Date()));
    this.preset.set(id);
    this.from.set(from);
    this.to.set(to);
  }

  protected setDays(from: string, to: string): void {
    this.preset.set('custom');
    this.from.set(from);
    this.to.set(to);
  }
  protected readonly onlyUnhedged = signal(false);
  /** The outright ladder's orders (read by the list below), so their fills aren't listed as placed elsewhere. */
  protected readonly outright = signal<OutrightOrder[]>([]);
  /** An unhedged trade's "ladder" link: its market's outright ladder, set to fill its short leg. */
  readonly ladder = output<OutrightHint>();

  protected openLadder(fill: PaperFill): void {
    const short = this.shortLeg(fill);
    this.ladder.emit(short
      ? { symbol: fill.symbol, trade_id: fill.trade_id ?? null, platform: short.platform, action: short.action as 'buy' | 'sell', quantity: short.free || short.missing }
      : { symbol: fill.symbol });
  }
  /** Which trades show their legs (Expand all / Collapse all, or one at a time). */
  protected readonly expand = TRADES_EXPANSION;
  /** The Record hedge form open now (one at a time), and its state. */
  protected readonly form = signal<HedgeForm | null>(null);
  protected readonly saving = signal(false);
  protected readonly formError = signal('');

  /** A live trade's leg that came up short (a hedge done by hand can be recorded on it, or a Kalshi hedge sent), or null:
   * its contracts missing, those on a resting Kalshi hedge order, and those free for a new one. */
  protected shortLeg(fill: PaperFill): { platform: string; action: string; missing: number; resting: number; free: number } | null {
    if (!fill.live || fill.settlement) {
      return null;
    }
    const leg = fill.legs.find((l) => ['unfilled', 'partial', 'failed', 'not_sent', 'unknown'].includes(l.status ?? ''));
    if (!leg) {
      return null;
    }
    const most = Math.max(...fill.legs.map((l) => (['filled', 'partial'].includes(l.status ?? '') ? (l.quantity ?? 0) : 0)));
    const got = leg.status === 'partial' ? (leg.quantity ?? 0) : 0;
    const missing = Math.round((Math.max(most, fill.matched_quantity ?? fill.quantity) - got) * 1e6) / 1e6;
    const o = leg.kalshi_order;
    const resting = o?.status === 'resting' ? Math.max(0, o.quantity - o.filled) : 0;
    const free = Math.round(Math.max(0, missing - resting) * 1e6) / 1e6;
    return missing > 1e-9 ? { platform: leg.platform, action: leg.action, missing, resting, free } : null;
  }

  /** The trade's Kalshi hedge order to show: one resting, or one whose outcome isn't known. */
  protected openOrder(fill: PaperFill): KalshiHedgeOrder | null {
    const o = fill.legs.find((l) => l.platform === 'Kalshi')?.kalshi_order;
    return o && ['resting', 'unknown'].includes(o.status) ? o : null;
  }

  /** The Kalshi limit order form open now (one at a time), whether an order is being sent, and the last refusal. */
  protected readonly orderForm = signal<KalshiOrderForm | null>(null);
  protected readonly orderError = signal('');
  protected readonly sending = signal(false);
  protected readonly sendError = signal<{ tradeId: string; message: string } | null>(null);

  /** Kalshi's best bid and ask now (YES, in the trade's terms) with their sizes, or null with no prices on the page. */
  protected kalshiTop(symbol: string): { bid: number | null; bidSize: number | null; ask: number | null; askSize: number | null } | null {
    const q = this.snapshots().get(symbol)?.exchanges.find((x) => x.exchange === 'Kalshi');
    if (!q) {
      return null;
    }
    const num = (v: string | null | undefined) => (v == null || v === '' ? null : Number(v));
    return { bid: num(q.bid), bidSize: num(q.bid_quantity), ask: num(q.ask), askSize: num(q.ask_quantity) };
  }

  /** Whether some of a trade's open contracts have no price to mark them at (left out of its P/L). */
  protected unpriced(fill: PaperFill): boolean {
    return !!fill.open_marks?.some((m) => m.price == null);
  }

  /** The P/L cell's note: how the open contracts were marked, and what the paper book expected. */
  protected pnlTitle(fill: PaperFill): string {
    const notes: string[] = [];
    if (fill.open_marks) {
      const how = { result: 'settled at', bid: 'bid now', ask: 'ask now', last: 'last seen' } as const;
      notes.push(`Locked ${this.money(fill.realized_net_pnl ?? 0)} on the hedged contracts after fees, plus ${this.money(fill.open_pnl ?? 0)} open:`);
      for (const m of fill.open_marks) {
        notes.push(`${m.platform} ${m.action === 'buy' ? 'long' : 'short'} ${m.contracts} YES: `
          + (m.price == null ? 'no price now, left out' : `${how[m.source!]} ${this.cents(m.price)}¢`));
      }
    }
    if (fill.expected_net_pnl != null) {
      notes.push(`From what the legs filled at; the paper book expected ${this.money(fill.expected_net_pnl)}.`);
    }
    return notes.join('\n');
  }

  protected setOrder(change: Partial<KalshiOrderForm>): void {
    this.orderForm.update((f) => (f ? { ...f, ...change } : f));
  }

  protected startOrder(fill: PaperFill, key: string): void {
    const s = this.shortLeg(fill);
    if (!s || !fill.trade_id) {
      return;
    }
    this.form.set(null);
    const top = this.kalshiTop(fill.symbol);
    // the side that fills it at once as the starting price: the ask to buy, the bid to sell
    const price = (s.action === 'buy' ? top?.ask : top?.bid) ?? null;
    this.orderForm.set({ tradeId: fill.trade_id, symbol: fill.symbol, action: s.action, free: s.free, quantity: s.free, price });
    this.orderError.set('');
    this.expand.open(key);
  }

  /** Send the missing contracts to Kalshi at market (an immediate-or-cancel order at 99¢ to buy, 1¢ to sell), once confirmed. */
  protected async hedgeAtMarket(fill: PaperFill): Promise<void> {
    const s = this.shortLeg(fill);
    if (!s || !fill.trade_id || !confirm(`Send a real order to Kalshi now: ${s.action} ${s.free} YES of ${fill.symbol} at market `
      + `(immediate-or-cancel at up to ${s.action === 'buy' ? '99¢' : 'down to 1¢'})? What fills is recorded on this trade.`)) {
      return;
    }
    const error = await this.sendOrder(fill.trade_id, 'POST', { kind: 'market', quantity: s.free });
    this.sendError.set(error ? { tradeId: fill.trade_id, message: error } : null);
  }

  protected async placeOrder(): Promise<void> {
    const o = this.orderForm();
    const fill = this.all().find((f) => f.trade_id === o?.tradeId);
    if (!o || o.price == null || !fill || !confirm(`Place a real limit order on Kalshi: ${o.action} ${o.quantity} YES of ${fill.symbol} `
      + `at ${Math.round(o.price * 100)}¢ or better? It rests on Kalshi until it fills or you cancel it.`)) {
      return;
    }
    const error = await this.sendOrder(o.tradeId, 'POST', { kind: 'limit', quantity: o.quantity, price: o.price });
    if (error) {
      this.orderError.set(error);
    } else {
      this.orderForm.set(null);
    }
  }

  protected async checkOrder(fill: PaperFill): Promise<void> {
    const error = fill.trade_id ? await this.sendOrder(fill.trade_id, 'POST', null, '/check') : null;
    this.sendError.set(error && fill.trade_id ? { tradeId: fill.trade_id, message: error } : null);
  }

  protected async cancelOrder(fill: PaperFill): Promise<void> {
    if (!fill.trade_id || !confirm(`Cancel the Kalshi hedge order on ${fill.symbol}? What already filled stays recorded.`)) {
      return;
    }
    const error = await this.sendOrder(fill.trade_id, 'DELETE', null);
    this.sendError.set(error ? { tradeId: fill.trade_id, message: error } : null);
  }

  /** A call to the trade's Kalshi hedge order (place, check or cancel); the trades are read again after. Returns why it failed, or ''. */
  private async sendOrder(tradeId: string, method: string, body: object | null, path = ''): Promise<string> {
    this.sending.set(true);
    try {
      const response = await fetch(`/api/predictions/trading/fills/${encodeURIComponent(tradeId)}/kalshi-hedge${path}`, {
        method,
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
      });
      const reply = await response.json().catch(() => null);
      await this.load();
      if (!response.ok) {
        return `Not sent: ${reply?.detail ?? `HTTP ${response.status}`}`;
      }
      const o = reply?.order as KalshiHedgeOrder | undefined;
      return o && ['refused', 'unknown'].includes(o.status) ? `Kalshi: ${o.message ?? o.status}` : '';
    } catch (error) {
      return `Not sent: ${(error as Error).message}`;
    } finally {
      this.sending.set(false);
    }
  }

  protected byHand(fill: PaperFill): boolean {
    return fill.legs.some((l) => l.manual_hedges?.length);
  }

  protected startHedge(fill: PaperFill, key: string): void {
    const s = this.shortLeg(fill);
    if (!s || !fill.trade_id) {
      return;
    }
    this.orderForm.set(null);
    this.form.set({ tradeId: fill.trade_id, platform: s.platform, action: s.action, missing: s.missing, quantity: s.missing, price: null, fee: null, fillId: null, at: null });
    this.formError.set('');
    this.expand.open(key);
    if (!this.exchange()) {
      void this.loadExchange();
    }
  }

  /** The latest trade (since 5 s before the fill) missing a hedge this exchange fill could be: same platform, market and side. */
  protected hedgeFor(x: ExchangeFill): PaperFill | null {
    if (x.price == null || !x.at || !x.symbol) {
      return null;
    }
    const at = Date.parse(x.at);
    return [...this.all()].reverse().find((fill) => {
      const s = this.shortLeg(fill);
      return !!s && fill.symbol === x.symbol && s.platform === x.platform && s.action === x.action && Date.parse(fill.at) - 5_000 <= at;
    }) ?? null;
  }

  /** Open the trade's Record hedge form with this exchange fill picked. */
  protected useAsHedge(x: ExchangeFill, fill: PaperFill): void {
    this.startHedge(fill, fill.trade_id!); // a trade's row key is its trade id
    this.pick(x);
    setTimeout(() => document.querySelector('.hedge-form')?.scrollIntoView({ block: 'center', behavior: 'smooth' }));
  }

  /** Open the form on a recorded hedge by hand, to change it. */
  protected editHedge(fill: PaperFill, key: string, platform: string, index: number): void {
    const leg = fill.legs.find((l) => l.platform === platform);
    const m = leg?.manual_hedges?.[index];
    if (!leg || !m || !fill.trade_id) {
      return;
    }
    const s = this.shortLeg(fill);
    const missing = Math.round(((s?.missing ?? 0) + m.quantity) * 1e6) / 1e6;
    this.form.set({ tradeId: fill.trade_id, platform, action: leg.action, missing, quantity: m.quantity, price: m.price, fee: m.fee,
      fillId: m.fill_id, at: m.at, replace: index });
    this.formError.set('');
    this.expand.open(key);
    if (!this.exchange()) {
      void this.loadExchange();
    }
  }

  protected async removeHedge(fill: PaperFill, platform: string, index: number): Promise<void> {
    const m = fill.legs.find((l) => l.platform === platform)?.manual_hedges?.[index];
    if (!m || !fill.trade_id || !confirm(`Remove the hedge by hand on ${fill.symbol} (${m.quantity} at ${Math.round(m.price * 1000) / 10}¢)? The trade shows unhedged again.`)) {
      return;
    }
    const response = await fetch(`/api/predictions/trading/fills/${encodeURIComponent(fill.trade_id)}/hedge/${platform}/${index}`, { method: 'DELETE' });
    const body = await response.json().catch(() => null);
    if (!response.ok) {
      this.error.set(`Not removed: ${body?.detail ?? `HTTP ${response.status}`}`);
      return;
    }
    await this.load();
  }

  protected setForm(change: Partial<HedgeForm>): void {
    this.form.update((f) => (f ? { ...f, ...change } : f));
  }

  /** The exchange's fills that could be this hedge: same platform, market and side, since the trade, not recorded yet. */
  protected candidates(fill: PaperFill, f: HedgeForm): ExchangeFill[] {
    const used = new Set(this.all().flatMap((x) => x.legs.flatMap((l) => (l.manual_hedges ?? []).map((h) => h.fill_id))));
    const since = Date.parse(fill.at) - 5_000;
    return (this.exchange()?.fills ?? [])
      .filter((x) => x.platform === f.platform && x.symbol === fill.symbol && x.action === f.action && x.price != null
        && x.at != null && Date.parse(x.at) >= since && !used.has(x.fill_id))
      .sort((a, b) => (a.at ?? '').localeCompare(b.at ?? ''));
  }

  protected pick(x: ExchangeFill): void {
    const f = this.form();
    if (!f) {
      return;
    }
    this.setForm({ quantity: Math.min(x.quantity ?? f.missing, f.missing), price: x.price, fee: x.fee, fillId: x.fill_id, at: x.at });
  }

  protected async saveHedge(): Promise<void> {
    const f = this.form();
    if (!f || f.price == null) {
      return;
    }
    this.saving.set(true);
    try {
      const response = await fetch(`/api/predictions/trading/fills/${encodeURIComponent(f.tradeId)}/hedge${f.replace == null ? '' : '?replace=' + f.replace}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ platform: f.platform, quantity: f.quantity, price: f.price, fee: f.fee, fill_id: f.fillId, at: f.at }),
      });
      const body = await response.json().catch(() => null);
      if (!response.ok) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.form.set(null);
      this.formError.set('');
      await this.load();
    } catch (error) {
      this.formError.set(`Not recorded: ${(error as Error).message}`);
    } finally {
      this.saving.set(false);
    }
  }

  /** The review's fills of the mode on show plus any newer ones on show, oldest first (settlements left out). */
  protected readonly all = computed(() => {
    const shown = this.fills().filter((f) => !f.settlement);
    const review = this.review();
    if (!review) {
      return shown;
    }
    const seen = new Set(review.map((f) => f.trade_id));
    const snapshots = this.snapshots(), marks = this.marks(), results = this.results();
    return [...review.filter((f) => !!f.live === this.live() && !f.settlement).map((f) => markFill(f, snapshots, marks, results)),
      ...shown.filter((f) => !f.trade_id || !seen.has(f.trade_id))]
      .sort((a, b) => a.at.localeCompare(b.at));
  });

  protected readonly matching = computed(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    return [...this.all()]
      .reverse()
      .filter((f) => words.every((w) => f.symbol.toLowerCase().includes(w)))
      .filter((f) => !this.onlyUnhedged() || hedgeOf(f).state === 'unhedged')
      .filter((f) => inDays(f.at, this.from(), this.to()));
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
        if (words.every((w) => o.symbol.toLowerCase().includes(w)) && inDays(o.placed, this.from(), this.to())) {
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
    return outsideFills(ex.fills, [...review.filter((f) => f.live), ...this.fills().filter((f) => f.live)], this.matchSeconds, this.outright());
  });

  ngOnInit(): void {
    void this.load();
  }

  protected async loadExchange(): Promise<void> {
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
    this.expand.toggle(key);
  }

  /** The trade whose saved books are on show (one at a time). */
  protected readonly replay = signal<string | null>(null);

  protected toggleReplay(tradeId: string): void {
    this.replay.update((open) => (open === tradeId ? null : tradeId));
  }

  /** Open a trade's row with its books replayed (a losing trade's "why?"). */
  protected showReplay(key: string, tradeId: string): void {
    this.expand.open(key);
    this.replay.set(tradeId);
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

  /** A resting order's hedge: the Kalshi price its quote was built on (the Polymarket fill plus the
   * spread it was placed at, Kalshi − Polymarket), the price the Kalshi hedge filled at (null: it filled
   * nothing), and the cents worse than planned (above zero: a cost). Null for a fill that isn't a resting order's. */
  protected hedgeFill(e: Execution): { quoted: number; filled: number | null; against: number | null; title: string } | null {
    const fill = e.fill;
    const kalshi = fill.legs.find((l) => l.platform === 'Kalshi');
    const poly = fill.legs.find((l) => l.platform === 'Polymarket');
    // Read back from the database a fill has no resting flag: a live resting order's Polymarket leg is
    // the one with no limit (it was the order resting there; an immediate-or-cancel leg always has one).
    const resting = fill.resting || (fill.live && poly?.limit_price == null && poly?.status !== 'paper');
    if (!resting || !kalshi || !poly) {
      return null;
    }
    const quoted = Math.round((poly.price + fill.price) * 10000) / 10000;
    const got = waiting(fill, kalshi) ? null : filled(fill, kalshi) > 1e-9 ? kalshi.price : null;
    const against = got == null ? null : Math.round((kalshi.action === 'buy' ? got - quoted : quoted - got) * 10000) / 100;
    const title = `Polymarket ${poly.action === 'buy' ? 'bought' : 'sold'} at ${(poly.price * 100).toFixed(1)}¢; the quote expected Kalshi to ${kalshi.action} at ${(quoted * 100).toFixed(1)}¢`
      + (got == null ? `; the hedge filled nothing (${kalshi.status ?? 'unfilled'})` : `; the hedge ${kalshi.action === 'buy' ? 'bought' : 'sold'} at ${(got * 100).toFixed(1)}¢`)
      + (kalshi.limit_price != null ? ` (last limit ${(kalshi.limit_price * 100).toFixed(1)}¢)` : '')
      + (kalshi.market_hedge ? ', at market' : '');
    return { quoted, filled: got, against, title };
  }

  /** The legs a market hedge was sent for. */
  protected hedgedLegs(e: Execution) {
    return e.fill.legs.filter((l) => !!l.market_hedge);
  }

  protected cents(value: number): string {
    return (Math.round(value * 10000) / 100).toString();
  }

  protected legFilled(fill: PaperFill, leg: PaperLeg): number {
    return filled(fill, leg);
  }

  protected legAsked(fill: PaperFill): number {
    return asked(fill);
  }

  /** A leg's exchange order id and the platform's answer. */
  protected legText(leg: PaperLeg): string {
    return [leg.exchange_order_id, leg.message].filter(Boolean).join(' · ');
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
