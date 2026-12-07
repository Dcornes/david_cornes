import { DecimalPipe } from '@angular/common';
import { Component, computed, input } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { PaperAccount, PaperState } from './paper';
import { PaperFills, signedDollars } from './paper-fills';

export interface AccountRow {
  platform: string;
  account: PaperAccount;
  positions: { symbol: string; contracts: number; side: 'YES' | 'NO'; value: number | null }[];
  /** What the positions would sell for now (YES at the bid, NO at 1 − the ask); null if any can't be priced. */
  value: number | null;
  balance: number | null;
}

/**
 * A platform's paper account with its positions valued at the current prices: a YES contract at the
 * platform's bid, a NO contract at 1 − its ask (what selling it would bring in).
 */
export function accountRow(platform: string, account: PaperAccount, snapshots: Map<string, MarketSnapshot>): AccountRow {
  const positions = Object.entries(account.positions).map(([symbol, held]) => {
    const quote = snapshots.get(symbol)?.exchanges.find((q) => q.exchange === platform);
    const price = held > 0 ? quote?.bid : quote?.ask;
    const each = price == null ? null : held > 0 ? Number(price) : 1 - Number(price);
    return { symbol, contracts: Math.abs(held), side: held > 0 ? ('YES' as const) : ('NO' as const), value: each == null ? null : each * Math.abs(held) };
  });
  const value = positions.some((p) => p.value == null) ? null : positions.reduce((sum, p) => sum + (p.value ?? 0), 0);
  return { platform, account, positions, value, balance: value == null ? null : account.cash + value };
}

/** Paper trading's summary: each platform's balance and positions, then every filled order. */
@Component({
  selector: 'app-paper-summary',
  imports: [DecimalPipe, PaperFills],
  styleUrl: '../shared/markets/markets.css',
  template: `
    <section class="summary" aria-labelledby="paper-summary-heading">
      <h2 id="paper-summary-heading">Paper trading summary</h2>
      <p class="muted note">
        Each platform starts with a {{ dollars(start(), false) }} paper account. Cash goes down when buying (selling YES you don't hold buys NO
        at 1 − the price) and up when selling; positions are valued at what selling them now would bring in. Nothing is sent to Kalshi or
        Polymarket.
      </p>
      <div class="table-wrap">
        <table class="accounts">
          <thead>
            <tr>
              <th scope="col">Platform</th>
              <th scope="col" class="num">Starting</th>
              <th scope="col" class="num">Cash</th>
              <th scope="col" class="num">Fees paid</th>
              <th scope="col">Positions</th>
              <th scope="col" class="num">Positions value</th>
              <th scope="col" class="num">Balance</th>
              <th scope="col" class="num">Change</th>
            </tr>
          </thead>
          <tbody>
            @for (r of rows(); track r.platform) {
              <tr>
                <th scope="row">{{ r.platform }}</th>
                <td class="num muted">{{ dollars(r.account.start, false) }}</td>
                <td class="num">{{ dollars(r.account.cash, false) }}</td>
                <td class="num muted">{{ dollars(r.account.fees, false) }}</td>
                <td class="positions">
                  @for (p of r.positions; track p.symbol) {
                    <div>{{ p.contracts | number: '1.0-0' }} {{ p.side }} · {{ p.symbol }}</div>
                  } @empty {
                    <span class="muted">None</span>
                  }
                </td>
                <td class="num">{{ r.value == null ? '–' : dollars(r.value, false) }}</td>
                <td class="num"><strong>{{ r.balance == null ? '–' : dollars(r.balance, false) }}</strong></td>
                <td class="num" [class]="pnlClass(r.balance == null ? null : r.balance - r.account.start)">
                  {{ r.balance == null ? '–' : dollars(r.balance - r.account.start) }}
                </td>
              </tr>
            }
          </tbody>
          <tfoot>
            <tr>
              <th scope="row">Both</th>
              <td class="num muted">{{ dollars(totals().start, false) }}</td>
              <td class="num">{{ dollars(totals().cash, false) }}</td>
              <td class="num muted">{{ dollars(totals().fees, false) }}</td>
              <td></td>
              <td class="num">{{ totals().value == null ? '–' : dollars(totals().value!, false) }}</td>
              <td class="num"><strong>{{ totals().balance == null ? '–' : dollars(totals().balance!, false) }}</strong></td>
              <td class="num" [class]="pnlClass(totals().change)">{{ totals().change == null ? '–' : dollars(totals().change!) }}</td>
            </tr>
          </tfoot>
        </table>
      </div>
      <p class="locked">
        Net P/L locked in by filled orders (after fees):
        <strong [class]="pnlClass(paper().total_pnl)">{{ dollars(paper().total_pnl) }}</strong>
        <span class="muted"> · each order's two legs cancel out at settlement, whoever wins</span>
      </p>
      @if (anyUnpriced()) {
        <p class="muted note">– A position whose game is no longer on show can't be priced.</p>
      }

      <h3>Filled orders</h3>
      @if (fills().length) {
        <app-paper-fills [fills]="fills()" [showSymbol]="true" />
      } @else {
        <p class="muted">No paper orders have filled yet.</p>
      }
    </section>
  `,
  styles: `
    .summary {
      margin-top: 1.5rem;
    }

    h3 {
      margin: 1.5rem 0 0.5rem;
      font-size: 1rem;
    }

    .note {
      max-width: 48rem;
      font-size: 0.8125rem;
      line-height: 1.5;
    }

    .accounts {
      min-width: 52rem;
    }

    .positions {
      white-space: normal;
      line-height: 1.5;
    }

    tfoot th,
    tfoot td {
      border-top: 2px solid var(--line);
    }

    .locked {
      margin: 0.75rem 0 0;
      font-size: 0.875rem;
    }

    .profit {
      color: var(--up);
    }

    .loss {
      color: var(--down);
    }
  `,
})
export class PaperSummary {
  readonly paper = input.required<PaperState>();
  readonly snapshots = input.required<MarketSnapshot[]>();

  protected readonly rows = computed(() => {
    const bySymbol = new Map(this.snapshots().map((s) => [s.symbol, s]));
    return Object.entries(this.paper().accounts).map(([platform, account]) => accountRow(platform, account, bySymbol));
  });

  protected readonly totals = computed(() => {
    const rows = this.rows();
    const sum = (pick: (r: AccountRow) => number) => rows.reduce((total, r) => total + pick(r), 0);
    const value = rows.some((r) => r.value == null) ? null : sum((r) => r.value ?? 0);
    const start = sum((r) => r.account.start);
    const balance = value == null ? null : sum((r) => r.account.cash) + value;
    return { start, cash: sum((r) => r.account.cash), fees: sum((r) => r.account.fees), value, balance, change: balance == null ? null : balance - start };
  });

  protected readonly fills = computed(() => [...this.paper().fills].reverse());
  protected readonly start = computed(() => Object.values(this.paper().accounts)[0]?.start ?? 0);
  protected readonly anyUnpriced = computed(() => this.rows().some((r) => r.value == null));

  /** "$1,000.00", or with a sign ("+$4.94") for changes. */
  protected dollars(value: number, signed = true): string {
    if (signed) {
      return signedDollars(value);
    }
    return `${value < 0 ? '-' : ''}$${Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  }

  protected pnlClass(value: number | null): string {
    const cents = Math.round((value ?? 0) * 100);
    return cents > 0 ? 'profit' : cents < 0 ? 'loss' : '';
  }
}
