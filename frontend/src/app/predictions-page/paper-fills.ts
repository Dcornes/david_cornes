import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, input } from '@angular/core';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { BOOKS, PaperFill, signedCents } from './paper';

/** "0.33" -> "33¢" (tenths of a cent when there are any). */
export function plainCents(dollars: number): string {
  const value = Math.round(dollars * 1000) / 10;
  return `${Number.isInteger(value) ? value : value.toFixed(1)}¢`;
}

/** Dollars with a sign, e.g. "+$4.94", "-$2.00", "$0.00". */
export function signedDollars(value: number | null | undefined): string {
  if (value == null) {
    return '–';
  }
  const cents = Math.round(value * 100);
  const amount = Math.abs(cents / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${cents > 0 ? '+' : cents < 0 ? '-' : ''}$${amount}`;
}

/** A fee in dollars to the cent, or "–" if unknown. */
export function feeDollars(value: number | null | undefined): string {
  return value == null ? '–' : `$${value.toFixed(2)}`;
}

/**
 * Filled paper orders: each leg's fill price and estimated fee, the total fees, the trade's net P/L
 * (after fees) and the running total of net P/L. Newest first.
 */
@Component({
  selector: 'app-paper-fills',
  imports: [DatePipe, DecimalPipe, TimeZonePipe],
  styleUrl: '../shared/markets/markets.css',
  template: `
    <div class="table-wrap">
      <table class="fills">
        <colgroup>
          <col class="col-time" />
          <col class="col-trade" />
          <col />
          <col />
          <col />
          <col />
          <col />
          <col />
          <col />
        </colgroup>
        <thead>
          <tr>
            <th scope="col">Filled</th>
            <th scope="col">Trade</th>
            <th scope="col" class="num">Kalshi</th>
            <th scope="col" class="num">Polymarket</th>
            <th scope="col" class="num">Kalshi fee</th>
            <th scope="col" class="num">Polymarket fee</th>
            <th scope="col" class="num">Total fees</th>
            <th scope="col" class="num">Net P/L</th>
            <th scope="col" class="num">Total P/L</th>
          </tr>
        </thead>
        <tbody>
          @for (f of fills(); track f.at + f.order_id) {
            @let k = leg(f, 'Kalshi');
            @let p = leg(f, 'Polymarket');
            <tr>
              <td class="muted">{{ f.at | date: 'HH:mm:ss' }} {{ f.at | timeZone }}</td>
              <td>
                {{ f.side === 'buy' ? 'Bought' : 'Sold' }} {{ f.quantity | number: '1.0-0' }} {{ label(f.book) }} at {{ cents(f.price) }}
                @if (showSymbol()) {
                  <span class="muted"> · {{ f.symbol }}</span>
                }
              </td>
              @for (l of [k, p]; track $index) {
                <td class="num">
                  {{ l ? l.action + ' ' + plain(l.price) : '–' }}
                  @if (details() && l) {
                    <span class="leg-detail muted">
                      @if (l.best_price != null) {
                        best {{ l.action === 'buy' ? 'ask' : 'bid' }} {{ plain(l.best_price) }} × {{ l.best_quantity | number: '1.0-0' }}
                      }
                      <br />position {{ l.position == null ? '–' : (l.position > 0 ? '+' : '') + (l.position | number: '1.0-2') }}
                      @if (l.status && l.status !== 'paper') {
                        <br /><span [class.loss]="l.status !== 'filled'" [title]="l.message ?? ''">{{ l.status }}{{ l.quantity != null ? ' ' + (l.quantity | number: '1.0-2') : '' }}</span>
                      }
                    </span>
                  }
                </td>
              }
              <td class="num muted">{{ fee(k?.fee) }}</td>
              <td class="num muted">{{ fee(p?.fee) }}</td>
              <td class="num">{{ fee(f.fees) }}{{ f.fees_known ? '' : '*' }}</td>
              <td class="num" [class]="pnlClass(f.net_pnl)">{{ dollars(f.net_pnl) }}</td>
              <td class="num" [class]="pnlClass(f.total_pnl)">{{ dollars(f.total_pnl) }}</td>
            </tr>
          }
        </tbody>
      </table>
    </div>
    @if (anyUnknown()) {
      <p class="muted note">* A platform's fee rate wasn't known; its fee is left out.</p>
    }
  `,
  styles: `
    .fills {
      min-width: 52rem;
    }

    .fills th,
    .fills td {
      padding: 0.5rem 0.45rem;
    }

    .fills th:first-child {
      padding-left: 0;
    }

    /* Two-word headings ("Polymarket fee") wrap rather than being cut off. */
    .fills thead th {
      white-space: normal;
      vertical-align: bottom;
    }

    .col-time {
      width: 7.5rem;
    }

    .col-trade {
      width: 20%;
    }

    .fills td:nth-child(2) {
      white-space: normal;
    }

    .profit {
      color: var(--up);
    }

    .loss {
      color: var(--down);
    }

    .leg-detail {
      display: block;
      font-size: 0.6875rem;
      line-height: 1.35;
      white-space: normal;
    }

    .note {
      margin: 0.35rem 0 0;
      font-size: 0.75rem;
    }
  `,
})
export class PaperFills {
  readonly fills = input.required<PaperFill[]>();
  /** Whether to name each fill's contract (in the summary, which lists every contract's). */
  readonly showSymbol = input(false);
  /** Under each leg: the platform's best price on its side as it filled, the position after it,
   * and a live leg's outcome (trading screen). */
  readonly details = input(false);

  protected readonly cents = signedCents;
  protected readonly plain = plainCents;
  protected readonly dollars = signedDollars;
  protected readonly fee = feeDollars;

  protected leg(fill: PaperFill, platform: string) {
    return fill.legs.find((l) => l.platform === platform);
  }

  protected label(book: string): string {
    return BOOKS.find((b) => b.id === book)?.label ?? book;
  }

  protected anyUnknown(): boolean {
    return this.fills().some((f) => !f.fees_known);
  }

  protected pnlClass(value: number): string {
    const cents = Math.round(value * 100);
    return cents > 0 ? 'profit' : cents < 0 ? 'loss' : '';
  }
}
