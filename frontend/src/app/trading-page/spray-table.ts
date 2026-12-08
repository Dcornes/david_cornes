import { DecimalPipe } from '@angular/common';
import { Component, computed, effect, input, output, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { spreadBook } from '../predictions-page/paper';
import { BTC, byKind, ExtraList, ExtraMarket, groupGames, shortCount, TradedGame } from './market-picker';
import { quoteOf, rangePrices } from './trading-stats';

/** A contract's Kalshi − Polymarket spread over its past two days of prices (cents). */
export interface Deviation {
  points: number;
  mean: number;
  std: number;
  low: number;
  high: number;
  last: number;
}

/** A contract the server suggests spraying to: its spread has moved the most, or it's among the most
 * traded (its deviation then null if there isn't enough history). */
export type Suggestion = (TradedGame | ExtraMarket) & { group: string; kind: string; deviation: Deviation | null; why?: 'moved' | 'traded' };

/** A market's share of times its K − P book moved the spread either way within the time asked. */
export type Reach = (TradedGame | ExtraMarket) & { group: string; kind: string; reach: { starts: number; offers: number; bids: number } };

export interface Funds {
  platform: string;
  available: number | null;
}

/** One order of a spray: on the Kalshi − Polymarket book. */
export interface SprayOrder {
  symbol: string;
  book: 'Kalshi-Polymarket';
  side: 'buy' | 'sell';
  price: number;
  quantity: number;
  /** A reload order's clip (see paper.ts PaperOrder.clip); null: all of it works at once. */
  clip: number | null;
}

/** One side of a spray: whether it's sent, and its range of prices (cents; `to` empty for one price). */
export interface SprayLeg {
  on: boolean;
  fromCents: number | null;
  toCents: number | null;
}

/** A spray: bids (buying K − P) and offers (selling it), both sent unless one is unticked. */
export interface SprayTicket {
  /** fixed: the same prices for every market; mid: offsets from each market's K − P mid now. */
  mode: 'fixed' | 'mid';
  bids: SprayLeg;
  offers: SprayLeg;
  stepCents: number | null;
  quantity: number;
  /** Optional: each order works this many at a time, reloading at its price until quantity has traded. */
  clip?: number | null;
}

/** A side's prices (cents, or offsets from the mid), each end turned into a range. */
function legPrices(leg: SprayLeg, step: number | null): number[] {
  return leg.on ? rangePrices(leg.fromCents, leg.toCents ?? leg.fromCents, step || 1) : [];
}

/** Whether the highest bid reaches the lowest offer (they'd trade with each other). */
export function sidesOverlap(ticket: SprayTicket): boolean {
  const bids = legPrices(ticket.bids, ticket.stepCents);
  const offers = legPrices(ticket.offers, ticket.stepCents);
  return bids.length > 0 && offers.length > 0 && Math.max(...bids) >= Math.min(...offers);
}

export type SortKey = 'name' | 'kBid' | 'kAsk' | 'pBid' | 'pAsk' | 'kpBid' | 'kpAsk' | 'std' | 'mean' | 'z' | 'volume';

/** The server places up to this many orders at once. */
export const MAX_SPRAY = 1000;
/** Kinds of market a game or league tick takes in (the Include boxes). */
export const KINDS = ['Winner', 'Spreads', 'Totals', 'Player props'] as const;
/** Markets streamed from one tick at most (the server streams up to 120 extra markets at once). */
const STREAM_MAX = 100;
const DEVIATION_CHUNK = 60;

/** A contract's K − P mid now, in cents (one decimal), or null without both platforms' prices. */
export function spreadMidCents(snapshot: MarketSnapshot | undefined): number | null {
  const k = quoteOf(snapshot, 'Kalshi');
  const p = quoteOf(snapshot, 'Polymarket');
  if (k.bid == null || k.ask == null || p.bid == null || p.ask == null) {
    return null;
  }
  return Math.round(((k.bid + k.ask) / 2 - (p.bid + p.ask) / 2) * 1000) / 10;
}

/** Each market's order prices (cents) for a spray, and the markets left out (no prices for a mid spray). */
export function sprayPlan(
  ticket: SprayTicket,
  symbols: string[],
  snapshots: Map<string, MarketSnapshot>,
): { orders: SprayOrder[]; skipped: string[] } {
  const sides: [SprayOrder['side'], number[]][] = [
    ['buy', legPrices(ticket.bids, ticket.stepCents)],
    ['sell', legPrices(ticket.offers, ticket.stepCents)],
  ];
  const quantity = Number(ticket.quantity);
  const clipped = Number(ticket.clip);
  const clip = ticket.clip != null && clipped > 0 && clipped < quantity ? clipped : null;
  const orders: SprayOrder[] = [];
  const skipped: string[] = [];
  if (!sides.some(([, prices]) => prices.length) || !(quantity > 0)) {
    return { orders, skipped };
  }
  for (const symbol of symbols) {
    const base = ticket.mode === 'mid' ? spreadMidCents(snapshots.get(symbol)) : 0;
    if (base == null) {
      skipped.push(symbol);
      continue;
    }
    for (const [side, offsets] of sides) {
      for (const offset of offsets) {
        const cents = Math.round((base + offset) * 10) / 10;
        orders.push({ symbol, book: 'Kalshi-Polymarket', side, price: Math.round(cents * 10) / 1000, quantity, clip });
      }
    }
  }
  return { orders, skipped };
}

/** How far the spread now is from its two-day mean, in standard deviations. */
export function zScore(now: number | null, deviation: Deviation | null | undefined): number | null {
  if (now == null || !deviation || !(deviation.std > 0)) {
    return null;
  }
  return Math.round(((now - deviation.mean) / deviation.std) * 10) / 10;
}

interface Row {
  kind: 'group' | 'market';
  key: string;
  label: string;
  depth: number;
  open?: boolean;
  /** A group's markets (for its tick box), a market's own symbol. */
  symbols: string[];
  market?: TradedGame | ExtraMarket;
  /** A group that loads its markets when opened (a game's extra markets, Bitcoin). */
  expands?: string;
  /** Games whose extra markets aren't listed yet: ticking the group lists them, then ticks them too. */
  loads?: string[];
  note?: string;
}

/**
 * The spray table: every contract on both platforms in one grid, like a spreadsheet: leagues, then
 * games (each game's winner contract, then its spreads, totals and player props), and Bitcoin's
 * hourly strikes, each with both platforms' prices, the K − P book, and how much its spread has
 * moved over two days. Tick markets (or whole groups) and send one spray or range of orders to all
 * of them, seeing first what it holds of each account's money. A suggested pool lists the markets
 * whose spreads have moved the most.
 */
@Component({
  selector: 'app-spray-table',
  imports: [DecimalPipe, FormsModule],
  template: `
    <div class="spray">
      <section class="sheet" aria-label="Markets">
        <div class="sheet-tools">
          <strong>{{ selected().size }}</strong> selected
          <button type="button" (click)="clear()" [disabled]="!selected().size">Clear</button>
          <span class="include" role="group" aria-label="What ticking a game or league takes in">
            Ticking a game or league takes:
            @for (k of kinds; track k) {
              <label class="check"><input type="checkbox" [checked]="include()[k]" (change)="setInclude(k, $any($event.target).checked)" /> {{ k }}</label>
            }
          </span>
          <span class="muted">Tick a market to stream it. σ: how much its K − P spread moved over two days; z: how far it is from its mean now.</span>
        </div>
        <div class="grid-scroll">
          <table class="grid">
            <thead>
              <tr>
                <th class="pick" scope="col"><span class="visually-hidden">Selected</span></th>
                @for (c of columns; track c.key) {
                  <th scope="col" [class.name]="c.key === 'name'" [title]="c.title ?? ''"
                      [attr.aria-sort]="sortKey() === c.key ? (sortDir() === 1 ? 'ascending' : 'descending') : null">
                    <button type="button" class="sort" [class.on]="sortKey() === c.key" (click)="sortBy(c.key)">
                      {{ c.label }}<span class="arrow" aria-hidden="true">{{ sortKey() === c.key ? (sortDir() === 1 ? '▲' : '▼') : '↕' }}</span>
                    </button>
                  </th>
                }
              </tr>
            </thead>
            <tbody>
              @for (row of rows(); track row.key) {
                @if (row.kind === 'group') {
                  <tr class="group" [class]="'d' + row.depth">
                    <td class="pick">
                      @if (row.symbols.length || row.loads?.length) {
                        <input type="checkbox" [checked]="allTicked(row.symbols) && !row.loads?.length" [indeterminate]="someTicked(row.symbols) || (allTicked(row.symbols) && !!row.loads?.length)"
                               [attr.aria-label]="'Select all of ' + row.label" (change)="tickGroup(row, $any($event.target).checked)" />
                      }
                    </td>
                    <th scope="rowgroup" colspan="11" class="name">
                      <button type="button" class="caret" [attr.aria-expanded]="row.open" (click)="toggle(row)">
                        <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="row.open"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                        {{ row.label }}
                      </button>
                      @if (row.note) {
                        <span class="muted note">{{ row.note }}</span>
                      }
                    </th>
                  </tr>
                } @else {
                  @let m = row.market!;
                  @let s = snapshots().get(m.symbol);
                  @let k = quote(s, 'Kalshi');
                  @let p = quote(s, 'Polymarket');
                  @let book = spread(s);
                  @let d = deviations()[m.symbol];
                  @let z = zOf(m.symbol);
                  <tr class="market" [class]="'d' + row.depth" [class.ticked]="selected().has(m.symbol)">
                    <td class="pick"><input type="checkbox" [checked]="selected().has(m.symbol)" [attr.aria-label]="'Select ' + m.symbol" (change)="tick(m.symbol, $any($event.target).checked)" /></td>
                    <th scope="row" class="name" [title]="m.title + ' (' + m.symbol + ')'">
                      {{ row.label }}
                      <button type="button" class="view" [attr.aria-label]="'View ' + m.symbol + ' on the trading screen'" (click)="open.emit(m.symbol)">View ↗</button>
                    </th>
                    <td>{{ cents(k.bid) }}</td>
                    <td>{{ cents(k.ask) }}</td>
                    <td>{{ cents(p.bid) }}</td>
                    <td>{{ cents(p.ask) }}</td>
                    <td class="kp">{{ cents(book?.bid ?? null) }}</td>
                    <td class="kp">{{ cents(book?.ask ?? null) }}</td>
                    <td class="dev">{{ d === 'loading' ? '…' : d ? (d.std | number: '1.1-1') : '–' }}</td>
                    <td>{{ d && d !== 'loading' ? (d.mean | number: '1.1-1') : '–' }}</td>
                    <td [class.far]="z != null && (z >= 2 || z <= -2)">{{ z == null ? '–' : z }}</td>
                    <td>{{ volume(m) }}</td>
                  </tr>
                }
              } @empty {
                <tr><td colspan="12" class="muted">No games on show yet.</td></tr>
              }
            </tbody>
          </table>
        </div>
      </section>

      <aside class="side">
        <section class="spray-ticket" aria-label="Spray orders">
          <h3>Spray / range orders</h3>
          <label class="wide">Prices
            <select [(ngModel)]="ticket.mode" name="mode" (ngModelChange)="refreshPlan()">
              <option value="fixed">The same prices for every market</option>
              <option value="mid">Offsets from each market's K−P mid</option>
            </select>
          </label>
          <table class="legs wide" aria-label="Bids and offers">
            <thead>
              <tr><th scope="col">Send</th><th scope="col">{{ ticket.mode === 'mid' ? 'From (± ¢ from mid)' : 'From (¢)' }}</th><th scope="col">To (¢, optional)</th></tr>
            </thead>
            <tbody>
              <tr class="bid-row" [class.off]="!ticket.bids.on">
                <th scope="row"><label class="check"><input type="checkbox" [(ngModel)]="ticket.bids.on" name="bidsOn" (ngModelChange)="refreshPlan()" /> Bids <span class="muted">buy</span></label></th>
                <td><input type="number" step="0.1" [(ngModel)]="ticket.bids.fromCents" name="bidFrom" aria-label="Bids from" [disabled]="!ticket.bids.on" (ngModelChange)="refreshPlan()" /></td>
                <td><input type="number" step="0.1" [(ngModel)]="ticket.bids.toCents" name="bidTo" aria-label="Bids to" [disabled]="!ticket.bids.on" (ngModelChange)="refreshPlan()" /></td>
              </tr>
              <tr class="offer-row" [class.off]="!ticket.offers.on">
                <th scope="row"><label class="check"><input type="checkbox" [(ngModel)]="ticket.offers.on" name="offersOn" (ngModelChange)="refreshPlan()" /> Offers <span class="muted">sell</span></label></th>
                <td><input type="number" step="0.1" [(ngModel)]="ticket.offers.fromCents" name="offerFrom" aria-label="Offers from" [disabled]="!ticket.offers.on" (ngModelChange)="refreshPlan()" /></td>
                <td><input type="number" step="0.1" [(ngModel)]="ticket.offers.toCents" name="offerTo" aria-label="Offers to" [disabled]="!ticket.offers.on" (ngModelChange)="refreshPlan()" /></td>
              </tr>
            </tbody>
          </table>
          <label>Step (¢)<input type="number" min="0.1" step="0.1" [(ngModel)]="ticket.stepCents" name="step" (ngModelChange)="refreshPlan()" /></label>
          <label title="The most to trade at each price">Qty each<input type="number" min="1" step="1" [(ngModel)]="ticket.quantity" name="quantity" (ngModelChange)="refreshPlan()" /></label>
          <label title="Optional: only this many of each order work at a time. Once a clip fills (live: once both platforms have filled its legs), the next goes up at the same price, until Qty each has traded. Only a clip holds money.">Clip each<input type="number" min="0" step="1" placeholder="all" [(ngModel)]="ticket.clip" name="clip" (ngModelChange)="refreshPlan()" /></label>
          @let plan = planNow();
          <p class="plan wide">
            <strong>{{ plan.orders.length }}</strong> orders (<span class="bid-text">{{ plan.bids }} bids</span>, <span class="offer-text">{{ plan.offers }} offers</span>) on <strong>{{ plan.markets }}</strong> markets ·
            <strong>{{ plan.contracts | number: '1.0-0' }}</strong> contracts
            @if (plan.held < plan.contracts) {
              · in clips: <strong>{{ plan.held | number: '1.0-0' }}</strong> working at a time
            }
            @if (plan.skipped.length) {
              <br /><span class="warn" [title]="plan.skipped.join(', ')">
                {{ plan.skipped.length }} left out, as they have no K − P mid now:
                @if (plan.oneSided) {
                  {{ plan.oneSided }} with a side missing on Kalshi or Polymarket (no bid or no ask){{ plan.unstreamed ? ';' : '.' }}
                }
                @if (plan.unstreamed) {
                  {{ plan.unstreamed }} not streaming yet (the server streams up to 120 extra markets at once).
                }
                Fixed prices send to all of them.
              </span>
            }
          </p>
          <table class="impact wide" aria-label="What the spray holds of each account">
            <thead><tr><th scope="col"></th><th scope="col">Available</th><th scope="col">Held</th><th scope="col">After</th></tr></thead>
            <tbody>
              @for (f of impact(); track f.platform) {
                <tr [class.short]="f.after != null && f.after < 0">
                  <th scope="row">{{ f.platform }}</th>
                  <td>{{ f.available == null ? '–' : '$' + (f.available | number: '1.2-2') }}</td>
                  <td>−{{ '$' + (plan.contracts | number: '1.2-2') }}</td>
                  <td>{{ f.after == null ? '–' : '$' + (f.after | number: '1.2-2') }}</td>
                </tr>
              }
            </tbody>
          </table>
          <p class="muted small wide">Each contract still to fill holds up to $1 on each platform until it fills or is cancelled.</p>
          @if (short()) {
            <p class="warn wide">Not enough money on {{ short() }} for all of them.</p>
          }
          @if (overlap()) {
            <p class="warn wide">The highest bid reaches the lowest offer: they'd trade with each other.</p>
          }
          @if (plan.orders.length > maxSpray) {
            <p class="warn wide">That's {{ plan.orders.length | number: '1.0-0' }} orders: at most {{ maxSpray }} at once. Use a bigger step, narrower ranges or fewer markets.</p>
          }
          <button type="button" class="send wide" [disabled]="busy() || !plan.orders.length || plan.orders.length > maxSpray || !!short() || overlap()" (click)="send()">
            {{ busy() ? 'Sending…' : 'Send ' + plan.orders.length + ' orders' + (live() ? ' (live)' : '') }}
          </button>
          @if (error()) {
            <p class="error wide" role="alert">{{ error() }}</p>
          }
          @if (sent()) {
            <p class="muted wide" role="status">{{ sent() }}</p>
          }
        </section>

        <section class="pool reach" aria-label="Markets likely to reach the spread">
          <h3>Likely to reach ±{{ reachCents }}¢</h3>
          <p class="muted small">How often each market's K−P book moved this far from its mid within the time chosen, over the past two days: an offer at mid + {{ reachCents }}¢ or a bid at mid − {{ reachCents }}¢ would have filled.</p>
          <div class="reach-form">
            <label>Spread ±¢<input type="number" min="0.5" max="50" step="0.5" [(ngModel)]="reachCents" name="reachCents" /></label>
            <label>Within
              <select [(ngModel)]="reachMinutes" name="reachMinutes">
                <option [ngValue]="15">15 min</option>
                <option [ngValue]="60">1 hour</option>
                <option [ngValue]="240">4 hours</option>
              </select>
            </label>
            <label>At least<input type="number" min="1" max="100" step="5" [(ngModel)]="reachMin" name="reachMin" (ngModelChange)="refreshPlan()" />%</label>
            <button type="button" class="refresh" (click)="findReach()" [disabled]="reaching()">{{ reaching() ? 'Working…' : 'Find' }}</button>
          </div>
          @if (reachError()) {
            <p class="error">{{ reachError() }}</p>
          }
          @if (reachList().length) {
            <table class="pool-table">
              <thead><tr><th scope="col">Market</th><th scope="col" title="Share of times the K−P bid rose to mid + the spread">Offers</th><th scope="col" title="Share of times the K−P ask fell to mid − the spread">Bids</th><th scope="col"></th></tr></thead>
              <tbody>
                @for (r of reachList(); track r.symbol) {
                  <tr [class.below]="!passes(r)">
                    <th scope="row" [title]="r.title">{{ r.symbol }}<span class="muted kind">{{ r.kind }}</span></th>
                    <td>{{ r.reach.offers * 100 | number: '1.0-0' }}%</td>
                    <td>{{ r.reach.bids * 100 | number: '1.0-0' }}%</td>
                    <td><button type="button" (click)="tick(r.symbol, !selected().has(r.symbol))">{{ selected().has(r.symbol) ? 'Remove' : 'Add' }}</button></td>
                  </tr>
                }
              </tbody>
            </table>
            <button type="button" class="add-all apply" (click)="useReach()" [disabled]="!reachPicks().length">
              Spray ±{{ reachFound }}¢ to the {{ reachPicks().length }} at {{ reachMin }}% or more
            </button>
            <p class="muted small">Ticks them and sets the order form to bids at mid − {{ reachFound }}¢ and offers at mid + {{ reachFound }}¢. Then check it and press Send.</p>
          } @else if (reachDone() && !reaching() && !reachError()) {
            <p class="muted">None moved that far in the past two days.</p>
          }
        </section>

        <section class="pool" aria-label="Suggested pool">
          <h3>Suggested pool
            <button type="button" class="refresh" (click)="suggest()" [disabled]="suggesting()">{{ suggesting() ? 'Working…' : 'Refresh' }}</button>
          </h3>
          <p class="muted small">The games' winners, spreads and totals (the most traded games) whose K − P spread moved the most over two days, then the most traded.</p>
          @if (suggestError()) {
            <p class="error">{{ suggestError() }}</p>
          }
          @if (suggestions().length) {
            <table class="pool-table">
              <thead><tr><th scope="col">Market</th><th scope="col">σ</th><th scope="col">Range</th><th scope="col">z</th><th scope="col">Volume</th><th scope="col"></th></tr></thead>
              @for (part of suggestionParts(); track part.why) {
                <tbody>
                  @if (part.label) {
                    <tr class="part"><th scope="rowgroup" colspan="6">{{ part.label }}</th></tr>
                  }
                  @for (s of part.rows; track s.symbol) {
                    <tr>
                      <th scope="row" [title]="s.title">{{ s.symbol }}<span class="muted kind">{{ s.kind }}</span></th>
                      @if (s.deviation; as d) {
                        <td>{{ d.std | number: '1.1-1' }}¢</td>
                        <td class="muted">{{ d.low | number: '1.0-1' }} … {{ d.high | number: '1.0-1' }}</td>
                        <td>{{ zOf(s.symbol, d) ?? '–' }}</td>
                      } @else {
                        <td class="muted" colspan="3" title="Not enough price history to tell">too little history</td>
                      }
                      <td class="muted" [title]="(s.volume ?? 0 | number: '1.0-0') + ' contracts traded on Kalshi'">{{ volumeOf(s.volume) }}</td>
                      <td><button type="button" (click)="tick(s.symbol, !selected().has(s.symbol))">{{ selected().has(s.symbol) ? 'Remove' : 'Add' }}</button></td>
                    </tr>
                  }
                </tbody>
              }
            </table>
            <button type="button" class="add-all" (click)="tickAll(suggestionSymbols(), true)">Add all {{ suggestions().length }}</button>
          } @else if (!suggesting() && !suggestError()) {
            <p class="muted">None with enough history yet.</p>
          }
        </section>
      </aside>
    </div>
  `,
  styles: `
    .spray { display: grid; grid-template-columns: minmax(0, 1fr) 22rem; gap: 1rem; align-items: start; margin-top: 1rem; }
    @media (max-width: 1100px) { .spray { grid-template-columns: 1fr; } }
    .sheet, .spray-ticket, .pool { border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
    .sheet-tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem; padding: 0.5rem 0.75rem; font-size: 0.8125rem; border-bottom: 1px solid var(--line); }
    .sheet-tools .muted { font-size: 0.75rem; }
    .sheet-tools .include { display: inline-flex; flex-wrap: wrap; align-items: center; gap: 0.25rem 0.6rem; }
    .sheet-tools .include .check { display: inline-flex; align-items: center; gap: 0.25rem; }
    .grid-scroll { max-height: calc(100vh - 16rem); overflow: auto; }
    .grid { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    .grid th, .grid td { padding: 0.2rem 0.5rem; border: 1px solid var(--line); text-align: right; white-space: nowrap; }
    .grid thead th { position: sticky; top: 0; z-index: 1; background: var(--bg); color: var(--muted); font-weight: 600; text-align: center; }
    .grid .name { text-align: left; max-width: 26rem; overflow: hidden; text-overflow: ellipsis; font-weight: 400; }
    .grid .pick { width: 1.75rem; text-align: center; }
    .grid tr.group th { font-weight: 700; background: color-mix(in srgb, var(--accent) 7%, var(--surface)); }
    .grid tr.group.d1 th { font-weight: 600; background: color-mix(in srgb, var(--accent) 3%, var(--surface)); }
    .grid tr.group.d2 th { font-weight: 600; background: var(--surface); }
    .grid tr.d1 .name { padding-left: 1.25rem; }
    .grid tr.d2 .name { padding-left: 2.25rem; }
    .grid tr.d3 .name { padding-left: 3.25rem; }
    .grid tr.market:nth-child(even) td, .grid tr.market:nth-child(even) th { background: color-mix(in srgb, var(--text) 2.5%, transparent); }
    .grid tr.ticked td, .grid tr.ticked th { background: color-mix(in srgb, var(--accent) 14%, transparent) !important; }
    .grid .kp { font-weight: 600; }
    .grid .dev { font-weight: 600; }
    .grid .far { color: var(--accent); font-weight: 700; }
    .grid tr.market .name { position: relative; }
    .view { position: absolute; top: 50%; right: 0.3rem; transform: translateY(-50%); padding: 0.05rem 0.45rem; border: 1px solid var(--accent);
            border-radius: 4px; background: var(--bg); color: var(--accent); font: inherit; font-size: 0.7rem; font-weight: 600; cursor: pointer;
            opacity: 0; pointer-events: none; transition: opacity 0.1s; }
    .grid tr.market:hover .view, .view:focus-visible { opacity: 1; pointer-events: auto; }
    .view:hover { background: var(--accent); color: var(--bg); }
    .sort { display: inline-flex; align-items: center; gap: 0.25rem; padding: 0; border: 0; background: none; color: inherit; font: inherit; cursor: pointer; white-space: nowrap; }
    .sort:hover, .sort.on { color: var(--text); }
    .sort .arrow { font-size: 0.6rem; opacity: 0.5; }
    .sort.on .arrow { opacity: 1; color: var(--accent); }
    .caret { display: inline-flex; align-items: center; gap: 0.35rem; padding: 0; border: 0; background: none; color: inherit; font: inherit; cursor: pointer; }
    .caret svg { transition: transform 0.12s; }
    .caret svg.open { transform: rotate(90deg); }
    .note { margin-left: 0.5rem; font-weight: 400; }
    .side { display: grid; gap: 1rem; position: sticky; top: 9rem; }
    .spray-ticket { display: grid; grid-template-columns: 1fr 1fr; gap: 0.5rem; padding: 0.75rem; font-size: 0.8125rem; }
    .spray-ticket h3, .pool h3 { grid-column: 1 / -1; margin: 0; font-size: 0.875rem; display: flex; align-items: center; gap: 0.5rem; }
    .spray-ticket label { display: grid; gap: 0.2rem; color: var(--muted); font-size: 0.75rem; }
    .spray-ticket input, .spray-ticket select { width: 100%; box-sizing: border-box; padding: 0.25rem 0.4rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; }
    .wide { grid-column: 1 / -1; }
    .send { padding: 0.4rem; border: 0; border-radius: 4px; background: var(--accent); color: var(--bg); font: inherit; font-weight: 700; cursor: pointer; }
    .legs { border-collapse: collapse; font-size: 0.75rem; }
    .legs th, .legs td { padding: 0.2rem 0.25rem; text-align: left; }
    .legs thead th { color: var(--muted); font-weight: 600; font-size: 0.7rem; }
    .legs .check { display: flex; align-items: center; gap: 0.3rem; color: var(--text); font-size: 0.8125rem; font-weight: 700; white-space: nowrap; }
    .legs .check input { width: auto; }
    .legs .check .muted { font-weight: 400; font-size: 0.7rem; }
    .bid-row th { border-left: 3px solid var(--bid); box-shadow: inset 1px 0 0 var(--bid-edge); }
    .offer-row th { border-left: 3px solid var(--sell); }
    .legs tr.off td, .legs tr.off .check { opacity: 0.45; }
    .bid-text { color: var(--bid-text); }
    .offer-text { color: var(--sell-text); }
    .send:disabled { opacity: 0.45; cursor: not-allowed; }
    .plan { margin: 0; }
    .impact { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    .impact th, .impact td { padding: 0.15rem 0.35rem; border-bottom: 1px solid var(--line); text-align: right; }
    .impact th[scope='row'] { text-align: left; }
    .impact tr.short td { color: #e34948; font-weight: 600; }
    .warn { color: #b45309; margin: 0; }
    .error { color: #e34948; margin: 0; }
    .small { font-size: 0.7rem; margin: 0; }
    .pool { padding: 0.75rem; font-size: 0.8125rem; }
    .reach-form { display: flex; flex-wrap: wrap; align-items: end; gap: 0.5rem; margin-bottom: 0.5rem; }
    .reach-form label { display: grid; gap: 0.15rem; color: var(--muted); font-size: 0.7rem; }
    .reach-form input, .reach-form select { width: 4.5rem; padding: 0.2rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; font-size: 0.75rem; }
    .reach-form .refresh { margin-left: auto; }
    .pool-table tr.below { opacity: 0.5; }
    .apply { border-color: var(--accent) !important; color: var(--accent) !important; font-weight: 600 !important; }
    .pool p { margin: 0.25rem 0 0.5rem; }
    .refresh, .add-all, .pool-table button, .sheet-tools button { padding: 0.15rem 0.5rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; font-size: 0.75rem; font-weight: 400; cursor: pointer; }
    .refresh { margin-left: auto; }
    .pool-table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    .pool-table th, .pool-table td { padding: 0.2rem 0.3rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    .pool-table th[scope='row'] { text-align: left; font-weight: 400; max-width: 11rem; overflow: hidden; text-overflow: ellipsis; }
    .pool-table .kind { display: block; font-size: 0.65rem; }
    .pool-table tr.part th { padding-top: 0.5rem; text-align: left; font-weight: 600; color: var(--muted); }
    .add-all { margin-top: 0.5rem; width: 100%; }
  `,
})
export class SprayTable {
  readonly games = input<TradedGame[]>([]);
  readonly extras = input<Record<string, ExtraList>>({});
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  readonly funds = input<Funds[]>([]);
  readonly live = input(false);
  /** A game (by its id) or Bitcoin was opened: list its extra markets. */
  readonly expand = output<string>();
  /** A market's View button was pressed: show it on the trading screen. */
  readonly open = output<string>();

  protected readonly maxSpray = MAX_SPRAY;
  protected readonly columns: { key: SortKey; label: string; title?: string }[] = [
    { key: 'name', label: 'Market' },
    { key: 'kBid', label: 'K bid' },
    { key: 'kAsk', label: 'K ask' },
    { key: 'pBid', label: 'P bid' },
    { key: 'pAsk', label: 'P ask' },
    { key: 'kpBid', label: 'K−P bid', title: 'Kalshi bid − Polymarket ask: selling the spread' },
    { key: 'kpAsk', label: 'K−P ask', title: 'Kalshi ask − Polymarket bid: buying the spread' },
    { key: 'std', label: 'σ 2d', title: 'Standard deviation of the K − P mid over the past two days (cents)' },
    { key: 'mean', label: 'Mean', title: 'Mean K − P mid over the past two days (cents)' },
    { key: 'z', label: 'z', title: 'How many σ the mid now is from its mean' },
    { key: 'volume', label: 'Volume' },
  ];
  /** The column the markets are ordered by (within each league and group), and which way; null: as listed. */
  protected readonly sortKey = signal<SortKey | null>(null);
  protected readonly sortDir = signal<1 | -1>(-1);
  protected readonly ticket: SprayTicket = {
    mode: 'mid',
    bids: { on: true, fromCents: -10, toCents: null },
    offers: { on: true, fromCents: 10, toCents: null },
    stepCents: 1,
    quantity: 10,
  };
  /** The ticket's fields aren't signals: this changes whenever one is edited, so the plan is worked out again. */
  private readonly edits = signal(0);
  protected readonly selected = signal<Set<string>>(new Set());
  protected readonly kinds = KINDS;
  /** What ticking a game or league takes in. */
  protected readonly include = signal<Record<string, boolean>>(Object.fromEntries(KINDS.map((k) => [k, true])));
  /** Games ticked before their extra markets were listed: ticked too once they are. */
  private readonly pending = signal<Set<string>>(new Set());
  private readonly opened = signal<Record<string, boolean>>({});
  protected readonly deviations = signal<Record<string, Deviation | null | 'loading'>>({});
  protected readonly suggestions = signal<Suggestion[]>([]);
  protected readonly suggesting = signal(false);
  protected readonly suggestError = signal('');
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  protected readonly sent = signal('');

  protected readonly rows = computed<Row[]>(() => {
    const open = this.opened();
    const rows: Row[] = [];
    const isOpen = (key: string, byDefault = false) => open[key] ?? byDefault;
    const extrasOf = (group: string, depth: number, parentKey: string) => {
      const list = this.extras()[group];
      if (list === 'loading' || list === undefined) {
        rows.push({ kind: 'group', key: parentKey + '|loading', label: 'Loading…', depth, symbols: [] });
        return;
      }
      if (!Array.isArray(list)) {
        rows.push({ kind: 'group', key: parentKey + '|error', label: `Couldn't list them: ${list.error}`, depth, symbols: [] });
        return;
      }
      for (const { kind, markets } of byKind(list.filter((m) => !m.expired))) {
        const key = `${parentKey}|${kind}`;
        const kindOpen = isOpen(key);
        rows.push({ kind: 'group', key, label: kind, depth, open: kindOpen, symbols: markets.map((m) => m.symbol), note: `${markets.length}` });
        if (kindOpen) {
          for (const market of this.sorted(markets)) {
            rows.push({ kind: 'market', key: market.symbol, label: this.shortName(market), depth: depth + 1, symbols: [market.symbol], market });
          }
        }
      }
    };
    groupGames(this.games()).forEach((league, i) => {
      const key = `league|${league.key}`;
      const leagueOpen = isOpen(key, i === 0);
      const taken = league.games.map((g) => this.gameTake(g));
      rows.push({ kind: 'group', key, label: league.label, depth: 0, open: leagueOpen, symbols: taken.flatMap((t) => t.symbols),
                  loads: taken.flatMap((t) => t.loads), note: `${league.games.length} games` });
      if (!leagueOpen) {
        return;
      }
      for (const game of this.sorted(league.games)) {
        const gameKey = `game|${game.id}`;
        const gameOpen = isOpen(gameKey);
        const take = this.gameTake(game);
        const listing = this.pending().has(game.id);
        const list = this.extras()[game.id];
        const failed = list !== undefined && list !== 'loading' && !Array.isArray(list);
        rows.push({ kind: 'group', key: gameKey, label: game.title, depth: 1, open: gameOpen, symbols: take.symbols, loads: take.loads, expands: game.id,
                    note: listing ? 'listing its markets to tick them…'
                      : failed ? "couldn't list its markets: tick it again to try again"
                      : take.symbols.length > 1 ? `${take.symbols.length} markets` : undefined });
        rows.push({ kind: 'market', key: game.symbol, label: `Winner: ${game.symbol}`, depth: 2, symbols: [game.symbol], market: game });
        if (gameOpen) {
          extrasOf(game.id, 2, gameKey);
        }
      }
    });
    // No Bitcoin: its markets on the two platforms aren't a K − P pair to spray
    return rows;
  });

  protected readonly planNow = computed(() => {
    this.edits();
    const plan = sprayPlan(this.ticket, [...this.selected()], this.snapshots());
    return {
      ...plan,
      markets: new Set(plan.orders.map((o) => o.symbol)).size,
      bids: plan.orders.filter((o) => o.side === 'buy').length,
      offers: plan.orders.filter((o) => o.side === 'sell').length,
      contracts: plan.orders.reduce((sum, o) => sum + o.quantity, 0),
      held: plan.orders.reduce((sum, o) => sum + Math.min(o.quantity, o.clip ?? o.quantity), 0), // a clip each
      // why markets were left out: no prices at all yet, or a platform with no bid or no ask
      unstreamed: plan.skipped.filter((symbol) => !this.snapshots().has(symbol)).length,
      oneSided: plan.skipped.filter((symbol) => this.snapshots().has(symbol)).length,
    };
  });

  /** Each account's money before and after the spray (each contract holds $1 on both platforms). */
  protected readonly impact = computed(() => {
    const held = this.planNow().held;
    return this.funds().map((f) => ({ ...f, after: f.available == null ? null : f.available - held }));
  });

  protected readonly overlap = computed(() => {
    this.edits();
    return sidesOverlap(this.ticket);
  });

  protected readonly short = computed(() =>
    this.impact().filter((f) => f.after != null && f.after < 0).map((f) => f.platform).join(' and '),
  );

  protected readonly suggestionSymbols = computed(() => this.suggestions().map((s) => s.symbol));
  /** The suggested pool in its two parts: the markets whose spread moved most, then the most traded. */
  protected readonly suggestionParts = computed(() => {
    const all = this.suggestions();
    const moved = all.filter((s) => s.why !== 'traded');
    const traded = all.filter((s) => s.why === 'traded');
    return [
      ...(moved.length ? [{ why: 'moved', label: traded.length ? 'Moved the most' : '', rows: moved }] : []),
      ...(traded.length ? [{ why: 'traded', label: 'Most traded', rows: traded }] : []),
    ];
  });

  protected volumeOf(volume: number | undefined): string {
    return volume ? shortCount(volume) : '–';
  }

  constructor() {
    // Work out the spread deviation of the markets on show that don't have one yet.
    effect(() => {
      const known = this.deviations();
      const wanted = this.rows().filter((r) => r.kind === 'market').map((r) => r.market!.symbol).filter((s) => !(s in known));
      if (wanted.length) {
        untracked(() => this.loadDeviations(wanted));
      }
    });
    // Games ticked before their extra markets were listed: tick those of the kinds included once they are.
    effect(() => {
      const extras = this.extras();
      const waiting = [...this.pending()].filter((id) => extras[id] !== undefined && extras[id] !== 'loading');
      if (!waiting.length) {
        return;
      }
      untracked(() => {
        const include = this.include();
        const symbols = waiting.flatMap((id) => {
          const list = extras[id];
          return Array.isArray(list) ? list.filter((m) => !m.expired && include[m.kind]).map((m) => m.symbol) : [];
        });
        this.pending.update((p) => new Set([...p].filter((id) => !waiting.includes(id))));
        this.tickAll(symbols, true);
      });
    });
    void this.suggest();
  }

  /** The ticket was edited: work out its plan again. */
  protected refreshPlan(): void {
    this.edits.update((n) => n + 1);
  }

  /** Order by a column: numbers start highest first, names A to Z; a third click goes back to as listed. */
  protected sortBy(key: SortKey): void {
    const first: 1 | -1 = key === 'name' ? 1 : -1;
    if (this.sortKey() !== key) {
      this.sortKey.set(key);
      this.sortDir.set(first);
    } else if (this.sortDir() === first) {
      this.sortDir.set(first === 1 ? -1 : 1);
    } else {
      this.sortKey.set(null);
    }
  }

  /** Markets in the chosen order; those without a value go last either way. */
  private sorted<T extends TradedGame | ExtraMarket>(markets: T[]): T[] {
    const key = this.sortKey();
    if (!key) {
      return markets;
    }
    const dir = this.sortDir();
    if (key === 'name') {
      return [...markets].sort((a, b) => dir * a.symbol.localeCompare(b.symbol));
    }
    const value = (m: T) => this.valueOf(m, key);
    return [...markets].sort((a, b) => {
      const x = value(a);
      const y = value(b);
      return x == null ? (y == null ? 0 : 1) : y == null ? -1 : dir * (x - y);
    });
  }

  private valueOf(market: TradedGame | ExtraMarket, key: Exclude<SortKey, 'name'>): number | null {
    const snapshot = this.snapshots().get(market.symbol);
    const deviation = this.deviations()[market.symbol];
    const known = deviation && deviation !== 'loading' ? deviation : null;
    switch (key) {
      case 'kBid': return quoteOf(snapshot, 'Kalshi').bid;
      case 'kAsk': return quoteOf(snapshot, 'Kalshi').ask;
      case 'pBid': return quoteOf(snapshot, 'Polymarket').bid;
      case 'pAsk': return quoteOf(snapshot, 'Polymarket').ask;
      case 'kpBid': return this.spread(snapshot)?.bid ?? null;
      case 'kpAsk': return this.spread(snapshot)?.ask ?? null;
      case 'std': return known?.std ?? null;
      case 'mean': return known?.mean ?? null;
      case 'z': return this.zOf(market.symbol);
      case 'volume': return market.volume ?? null;
    }
  }

  protected toggle(row: Row): void {
    const open = !row.open;
    this.opened.update((o) => ({ ...o, [row.key]: open }));
    if (open && row.expands) {
      this.expand.emit(row.expands);
    }
  }

  /** What ticking a game takes in (see Include): its winner and its listed extra markets of those
   * kinds, and whether its extra markets still have to be listed. */
  private gameTake(game: TradedGame): { symbols: string[]; loads: string[] } {
    const include = this.include();
    const symbols = include['Winner'] ? [game.symbol] : [];
    const wantsExtras = KINDS.some((k) => k !== 'Winner' && include[k]);
    const list = this.extras()[game.id];
    if (!wantsExtras) {
      return { symbols, loads: [] };
    }
    if (!Array.isArray(list)) {
      return { symbols, loads: [game.id] }; // not listed yet, or listing it failed (ticking it again tries again)
    }
    return { symbols: [...symbols, ...list.filter((m) => !m.expired && include[m.kind]).map((m) => m.symbol)], loads: [] };
  }

  protected setInclude(kind: string, on: boolean): void {
    this.include.update((i) => ({ ...i, [kind]: on }));
  }

  /** Tick (or untick) a game or league: what's listed now, and once listed, its games' extra markets. */
  protected tickGroup(row: Row, on: boolean): void {
    this.tickAll(row.symbols, on);
    const loads = row.loads ?? [];
    this.pending.update((p) => {
      const next = new Set(p);
      loads.forEach((id) => (on ? next.add(id) : next.delete(id)));
      return next;
    });
    if (on) {
      loads.filter((id) => this.extras()[id] !== 'loading').forEach((id) => this.expand.emit(id)); // not listed, or failed: (re)list
    }
  }

  protected tick(symbol: string, on: boolean): void {
    this.tickAll([symbol], on);
  }

  protected tickAll(symbols: string[], on: boolean): void {
    const next = new Set(this.selected());
    for (const symbol of symbols) {
      if (on) {
        next.add(symbol);
      } else {
        next.delete(symbol);
      }
    }
    this.selected.set(next);
    if (on) {
      void this.stream(symbols);
    }
  }

  protected clear(): void {
    this.selected.set(new Set());
    this.pending.set(new Set()); // nor tick the games still being listed
  }

  protected allTicked(symbols: string[]): boolean {
    return symbols.length > 0 && symbols.every((s) => this.selected().has(s));
  }

  protected someTicked(symbols: string[]): boolean {
    const n = symbols.filter((s) => this.selected().has(s)).length;
    return n > 0 && n < symbols.length;
  }

  protected readonly quote = quoteOf;

  protected spread(snapshot: MarketSnapshot | undefined): { bid: number | null; ask: number | null } | null {
    if (!snapshot) {
      return null;
    }
    const book = spreadBook(snapshot, 'Kalshi', 'Polymarket');
    return { bid: book.bid.price, ask: book.ask.price };
  }

  protected cents(value: number | null): string {
    return value == null ? '–' : `${Math.round(value * 1000) / 10}`;
  }

  protected volume(market: TradedGame | ExtraMarket): string {
    return market.volume ? shortCount(market.volume) : '–';
  }

  protected zOf(symbol: string, deviation?: Deviation): number | null {
    const known = deviation ?? this.deviations()[symbol];
    return zScore(spreadMidCents(this.snapshots().get(symbol)), known === 'loading' ? null : known);
  }

  /** A market's name within its game: without the game's teams in front. */
  private shortName(market: ExtraMarket): string {
    const space = market.symbol.indexOf(' ');
    return market.group === BTC || space < 0 ? market.symbol : market.symbol.slice(space + 1);
  }

  private async loadDeviations(symbols: string[]): Promise<void> {
    this.deviations.update((d) => ({ ...d, ...Object.fromEntries(symbols.map((s) => [s, 'loading' as const])) }));
    for (let i = 0; i < symbols.length; i += DEVIATION_CHUNK) {
      const chunk = symbols.slice(i, i + DEVIATION_CHUNK);
      try {
        const response = await fetch('/api/predictions/trading/deviation', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ symbols: chunk }),
        });
        const body = response.ok ? ((await response.json()) as Record<string, Deviation | null>) : {};
        this.deviations.update((d) => ({ ...d, ...Object.fromEntries(chunk.map((s) => [s, body[s] ?? null])) }));
      } catch {
        this.deviations.update((d) => ({ ...d, ...Object.fromEntries(chunk.map((s) => [s, null])) }));
      }
    }
  }

  /** Stream the extra markets ticked, so their prices show and their orders can fill. */
  private async stream(symbols: string[]): Promise<void> {
    const games = new Set(this.games().map((g) => g.symbol));
    // At most STREAM_MAX from one tick: the server streams up to 120 extra markets at once
    for (const symbol of symbols.filter((s) => !games.has(s) && !this.snapshots().has(s)).slice(0, STREAM_MAX)) {
      await fetch('/api/predictions/trading/watch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol }),
      }).catch(() => null);
    }
  }

  // --- Markets likely to reach the spread ---
  protected reachCents = 10;
  protected reachMinutes = 60;
  /** The least share (percent) of either side that counts as likely. */
  protected reachMin = 25;
  /** The spread the list on show was found for. */
  protected reachFound = 10;
  protected readonly reachList = signal<Reach[]>([]);
  protected readonly reaching = signal(false);
  protected readonly reachDone = signal(false);
  protected readonly reachError = signal('');
  protected readonly reachPicks = computed(() => {
    this.edits();
    return this.reachList().filter((r) => this.passes(r));
  });

  protected passes(r: Reach): boolean {
    return Math.max(r.reach.offers, r.reach.bids) * 100 >= this.reachMin;
  }

  protected async findReach(): Promise<void> {
    const cents = Number(this.reachCents);
    if (!(cents > 0)) {
      this.reachError.set('Enter a spread above 0.');
      return;
    }
    this.reaching.set(true);
    this.reachError.set('');
    try {
      const response = await fetch(`/api/predictions/trading/reach?cents=${cents}&minutes=${this.reachMinutes}&limit=30`);
      const body = await response.json();
      if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : response.statusText);
      }
      this.reachList.set(body as Reach[]);
      this.reachFound = cents;
      this.refreshPlan();
    } catch (error) {
      this.reachError.set(`Couldn't work it out: ${(error as Error).message}`);
    } finally {
      this.reaching.set(false);
      this.reachDone.set(true);
    }
  }

  /** Tick the likely markets and set the ticket to bids and offers the spread either side of each mid. */
  protected useReach(): void {
    const cents = this.reachFound;
    this.ticket.mode = 'mid';
    this.ticket.bids = { on: true, fromCents: -cents, toCents: null };
    this.ticket.offers = { on: true, fromCents: cents, toCents: null };
    this.tickAll(this.reachPicks().map((r) => r.symbol), true);
    this.refreshPlan();
  }

  protected async suggest(): Promise<void> {
    this.suggesting.set(true);
    this.suggestError.set('');
    try {
      const response = await fetch('/api/predictions/trading/suggestions');
      const body = await response.json().catch(() => null); // no answer (e.g. the server restarting)
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? (response.ok ? 'no answer from the server' : `HTTP ${response.status}`) + ': press Refresh to try again');
      }
      const found = body as Suggestion[];
      this.suggestions.set(found);
      this.deviations.update((d) => ({ ...d, ...Object.fromEntries(found.filter((s) => s.deviation).map((s) => [s.symbol, s.deviation])) }));
    } catch (error) {
      this.suggestError.set(`Couldn't find suggestions: ${(error as Error).message}`);
    } finally {
      this.suggesting.set(false);
    }
  }

  protected async send(): Promise<void> {
    const plan = this.planNow();
    if (!plan.orders.length || this.busy()) {
      return;
    }
    if (this.live() && !confirm(`Send ${plan.orders.length} live orders (${plan.bids} bids, ${plan.offers} offers; ${plan.contracts} contracts) to ${plan.markets} markets? They send real orders to Kalshi and Polymarket when they fill.`)) {
      return;
    }
    this.error.set('');
    this.sent.set('');
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/paper/orders/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ orders: plan.orders }),
      });
      if (response.ok) {
        this.sent.set(`Sent ${plan.orders.length} orders to ${plan.markets} markets.`);
        this.ticket.quantity = 0; // sent: so they can't be sent again by accident
        this.refreshPlan();
      } else {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't send them (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }
}
