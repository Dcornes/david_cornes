import { DecimalPipe } from '@angular/common';
import { Component, input } from '@angular/core';
import { PaperFill, PaperLeg } from '../predictions-page/paper';

/** Contracts a trade asked each leg for: what the spread book matched (a live fill cut to what both filled keeps it as matched_quantity). */
export function asked(fill: PaperFill): number {
  return fill.matched_quantity ?? fill.quantity;
}

/** Whether a leg is still waiting for its platform's answer. */
export function waiting(fill: PaperFill, leg: PaperLeg): boolean {
  return !!fill.live && (!leg.status || leg.status === 'sending');
}

/** Contracts a leg filled: a live (or resting) leg says; a paper leg filled all it asked for. */
export function filled(fill: PaperFill, leg: PaperLeg): number {
  if (waiting(fill, leg)) {
    return 0;
  }
  return leg.quantity != null && leg.status !== 'paper' ? leg.quantity : asked(fill);
}

export interface Hedge {
  /** hedged: both legs filled the same; unhedged: one filled more than the other; waiting: a leg isn't answered yet; none: neither filled. */
  state: 'hedged' | 'unhedged' | 'waiting' | 'none';
  /** Contracts one platform filled beyond the other. */
  unhedged: number;
  label: string;
}

/** Whether a trade's two legs hedged each other. */
export function hedgeOf(fill: PaperFill): Hedge {
  const legs = fill.legs.filter((l) => l.platform === 'Kalshi' || l.platform === 'Polymarket');
  if (legs.some((l) => waiting(fill, l))) {
    return { state: 'waiting', unhedged: 0, label: 'Waiting for the platforms' };
  }
  const counts = legs.map((l) => ({ platform: l.platform, filled: filled(fill, l) }));
  const most = counts.reduce((a, b) => (b.filled > a.filled ? b : a), counts[0] ?? { platform: '', filled: 0 });
  const least = Math.min(...counts.map((c) => c.filled));
  const over = Math.round((most.filled - least) * 1e6) / 1e6;
  if (most.filled <= 1e-9) {
    return { state: 'none', unhedged: 0, label: 'Neither filled' };
  }
  if (over <= 1e-9) {
    return { state: 'hedged', unhedged: 0, label: 'Hedged' };
  }
  return { state: 'unhedged', unhedged: over, label: `Unhedged: ${fmt(over)} on ${most.platform} only` };
}

/** Several trades' hedges together (an order's fills). */
export function hedgeOfAll(fills: PaperFill[]): Hedge {
  if (!fills.length) {
    return { state: 'none', unhedged: 0, label: '–' };
  }
  const each = fills.map(hedgeOf);
  if (each.some((h) => h.state === 'waiting')) {
    return { state: 'waiting', unhedged: 0, label: 'Waiting for the platforms' };
  }
  const unhedged = Math.round(each.reduce((t, h) => t + h.unhedged, 0) * 1e6) / 1e6;
  if (unhedged > 1e-9) {
    const which = [...new Set(each.filter((h) => h.unhedged > 0).map((h) => h.label.split(' on ')[1]?.replace(' only', '')))].join(', ');
    return { state: 'unhedged', unhedged, label: `Unhedged: ${fmt(unhedged)}${which ? ' on ' + which + ' only' : ''}` };
  }
  return each.every((h) => h.state === 'none') ? { state: 'none', unhedged: 0, label: 'Neither filled' } : { state: 'hedged', unhedged: 0, label: 'Hedged' };
}

function fmt(n: number): string {
  return n.toLocaleString(undefined, { maximumFractionDigits: 2 });
}

/**
 * A trade's legs, one row each: the platform, the contract it traded (the market's YES; selling YES
 * is holding NO), the order's direction (+ to buy, − to sell, times the contracts asked for), its
 * price, the contracts filled, and the platform's answer.
 */
@Component({
  selector: 'app-trade-legs',
  imports: [DecimalPipe],
  template: `
    <table class="legs">
      <thead>
        <tr>
          <th scope="col">Leg</th><th scope="col">Market</th><th scope="col" title="+ buys YES, − sells YES (holds NO), times the contracts asked for">Direction</th>
          <th scope="col">Price</th><th scope="col" title="Its limit (live)">Limit</th><th scope="col">Filled</th><th scope="col">Status</th>
          <th scope="col" title="What this exchange charged on what it filled (with any market hedge)">Fee ($)</th>
          <th scope="col" title="The position in the contract after this leg (YES above zero, NO below)">Position after</th>
          <th scope="col" class="text">Order id / answer</th>
        </tr>
      </thead>
      <tbody>
        @for (leg of fill().legs; track leg.platform) {
          @let got = filledOf(leg);
          <tr>
            <th scope="row">{{ leg.platform }}</th>
            <td>{{ fill().symbol }} · YES@if (leg.platform === 'Kalshi' && fill().ticker) { <span class="muted">{{ fill().ticker }}</span> }</td>
            <td [class]="leg.action">{{ leg.action === 'buy' ? '+' : '−' }}{{ askedOf() | number: '1.0-2' }}</td>
            <td>{{ leg.price | number: '1.2-4' }}</td>
            <td>{{ leg.limit_price == null ? '–' : (leg.limit_price | number: '1.2-4') }}</td>
            <td [class.short]="got < askedOf() - 1e-9">{{ got | number: '1.0-2' }} of {{ askedOf() | number: '1.0-2' }}</td>
            <td [class.short]="leg.status && leg.status !== 'paper' && leg.status !== 'filled'">{{ leg.status ?? 'paper' }}</td>
            <td>{{ leg.fee == null ? '–' : (leg.fee | number: '1.2-4') }}</td>
            <td>{{ leg.position == null ? '–' : position(leg.position) }}</td>
            <td class="text">
              @if (leg.exchange_order_id) { <span class="muted">{{ leg.exchange_order_id }}</span> }
              @if (leg.market_hedge; as mh) {
                <span class="hedge-sent">Market hedge: {{ leg.action === 'buy' ? '+' : '−' }}{{ mh.quantity | number: '1.0-2' }} sent, {{ mh.filled | number: '1.0-2' }} filled{{ mh.price == null ? '' : ' at ' + (mh.price | number: '1.2-4') }}{{ mh.limit == null ? '' : ', limit ' + (mh.limit | number: '1.2-2') }} ({{ mh.status }})</span>
              }
              @if (leg.message) { <span class="msg">{{ leg.message }}</span> }
            </td>
          </tr>
        }
      </tbody>
    </table>
  `,
  styles: `
    .legs { width: 100%; border-collapse: collapse; font-size: 0.72rem; font-variant-numeric: tabular-nums; background: var(--bg); }
    .legs th, .legs td { padding: 0.2rem 0.5rem; text-align: right; white-space: nowrap; border-bottom: 1px solid var(--line); }
    .legs thead th { color: var(--muted); font-weight: 600; }
    .legs th[scope='row'] { text-align: left; font-weight: 600; }
    .legs td:nth-child(2) { text-align: left; }
    .legs .text { text-align: left; white-space: normal; max-width: 28rem; }
    .legs .msg { display: block; color: var(--muted); }
    .legs .hedge-sent { display: block; color: #d4a017; font-weight: 600; }
    .buy { color: #2e9e5b; }
    .sell { color: #e34948; }
    .short { color: #d4a017; font-weight: 600; }
    .muted { color: var(--muted); margin-left: 0.3rem; }
  `,
})
export class TradeLegs {
  readonly fill = input.required<PaperFill>();

  protected askedOf(): number {
    return asked(this.fill());
  }

  protected filledOf(leg: PaperLeg): number {
    return filled(this.fill(), leg);
  }

  protected position(value: number): string {
    return value === 0 ? '0' : `${fmt(Math.abs(value))} ${value > 0 ? 'YES' : 'NO'}`;
  }
}
