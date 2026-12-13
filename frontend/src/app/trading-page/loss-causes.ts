import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, OnInit, signal } from '@angular/core';
import { PaperFill } from '../predictions-page/paper';
import { TradeReview } from './trade-replay';

interface Cause {
  title: string;
  why: string;
  fix: string;
}

interface BookReviews {
  reviews: TradeReview[];
  captures: number;
  missing: number;
  causes: Record<string, Cause>;
}

/** One cause's losing trades and what they lost. */
export interface CauseRow {
  cause: string;
  title: string;
  why: string;
  fix: string;
  trades: number;
  lost: number;
  examples: { symbol: string; at: string; net: number }[];
}

/** Losers by what their saved books say went wrong, the biggest loss first. */
export function causeRows(fills: PaperFill[], reviews: TradeReview[], causes: Record<string, Cause>): CauseRow[] {
  const byTrade = new Map(reviews.map((r) => [r.trade_id, r]));
  const rows = new Map<string, CauseRow>();
  for (const f of fills) {
    const review = f.trade_id ? byTrade.get(f.trade_id) : undefined;
    if (!review || f.settlement || !(f.net_pnl < 0)) continue;
    const c = causes[review.cause] ?? { title: review.cause_title, why: '', fix: review.fix };
    const row = rows.get(review.cause) ?? { cause: review.cause, ...c, trades: 0, lost: 0, examples: [] };
    row.trades += 1;
    row.lost += f.net_pnl;
    row.examples.push({ symbol: f.symbol, at: f.at, net: f.net_pnl });
    rows.set(review.cause, row);
  }
  for (const row of rows.values()) row.examples.sort((a, b) => a.net - b.net);
  return [...rows.values()].sort((a, b) => a.lost - b.lost);
}

/**
 * Why trades lost: each losing trade with saved books (the book tape, from Dec 13 on) sorted by the
 * likeliest cause its books show, what each cause cost, and the change that would have avoided it.
 */
@Component({
  selector: 'app-loss-causes',
  imports: [DatePipe, DecimalPipe],
  template: `
    <h3>Why trades lost <span class="muted">from the saved order books (trades from Dec 13 on)</span>
      <button type="button" class="refresh" (click)="load()" [disabled]="loading()">{{ loading() ? 'Reading…' : 'Refresh' }}</button></h3>
    @if (error()) {
      <p class="muted small" role="status">{{ error() }}</p>
    } @else if (!loading() && !rows().length) {
      <p class="muted small">{{ reviewed() ? 'No losing trade with saved books in this period.' : 'No trades with saved books yet: the book tape saves each new trade.' }}</p>
    } @else if (rows().length) {
      <table class="sheet small">
        <caption class="visually-hidden">Losing trades by cause</caption>
        <thead>
          <tr><th scope="col" class="name">Cause</th><th scope="col">Losing trades</th><th scope="col">Lost ($)</th><th scope="col" class="bar-col"><span class="visually-hidden">Share of the loss</span></th>
            <th scope="col" class="name">What would have helped</th></tr>
        </thead>
        <tbody>
          @for (r of rows(); track r.cause) {
            <tr>
              <th scope="row" class="name" [title]="r.why">{{ r.title }}</th>
              <td>{{ r.trades }}</td>
              <td class="neg">{{ r.lost | number: '1.2-2' }}</td>
              <td class="bar-col" [title]="(share(r) * 100 | number: '1.0-0') + '% of what these trades lost'">
                <span class="bar" [style.width.%]="share(r) * 100"></span>
              </td>
              <td class="name text">{{ r.fix }}
                <span class="muted"> Worst: {{ r.examples[0].symbol }}, {{ r.examples[0].at | date: 'MMM d, h:mm a' }} ({{ r.examples[0].net | number: '1.2-2' }})</span></td>
            </tr>
          }
        </tbody>
      </table>
      <p class="muted small">{{ losers() }} losing trades with saved books, {{ total() | number: '1.2-2' }} lost in all{{ unsaved() ? '; ' + unsaved() + ' more lost without saved books' : '' }}.
        Each trade gets the first cause that fits; open one on the Trades tab ("why?") for its books.</p>
    }
  `,
  styleUrl: './sheet.css',
  styles: `
    :host { display: block; }
    h3 { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.5rem; }
    .refresh { margin-left: auto; }
    .bar-col { width: 7rem; }
    .bar { display: block; height: 0.6rem; border-radius: 0 4px 4px 0; background: var(--down); min-width: 2px; }
    td.text { white-space: normal; max-width: 34rem; text-align: left; }
    .neg { color: var(--down); }
    .muted { color: var(--muted); }
    .small { font-size: var(--text-sm); }
  `,
})
export class LossCauses implements OnInit {
  /** The trades in the period on show (open positions marked). */
  readonly fills = input<PaperFill[]>([]);

  protected readonly loading = signal(false);
  protected readonly error = signal<string | null>(null);
  private readonly data = signal<BookReviews | null>(null);

  ngOnInit(): void {
    void this.load();
  }

  async load(): Promise<void> {
    this.loading.set(true);
    this.error.set(null);
    try {
      const response = await fetch('/api/predictions/trading/book-reviews');
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(body?.detail ?? `Couldn't read the saved books (HTTP ${response.status})`);
      } else {
        this.data.set(await response.json());
      }
    } catch {
      this.error.set("Couldn't reach the server for the saved books");
    } finally {
      this.loading.set(false);
    }
  }

  protected readonly reviewed = computed(() => this.data()?.reviews.length ?? 0);
  protected readonly rows = computed(() => {
    const d = this.data();
    return d ? causeRows(this.fills(), d.reviews, d.causes) : [];
  });
  protected readonly total = computed(() => this.rows().reduce((sum, r) => sum + r.lost, 0));
  protected readonly losers = computed(() => this.rows().reduce((sum, r) => sum + r.trades, 0));

  /** Losing trades in the period since the tape began whose books weren't saved. */
  protected readonly unsaved = computed(() => {
    const d = this.data();
    if (!d?.reviews.length) return 0;
    const saved = new Set(d.reviews.map((r) => r.trade_id));
    const firstSaved = Math.min(...this.fills().filter((f) => f.trade_id && saved.has(f.trade_id)).map((f) => Date.parse(f.at)));
    return this.fills().filter((f) => !f.settlement && f.net_pnl < 0 && Date.parse(f.at) >= firstSaved && !(f.trade_id && saved.has(f.trade_id))).length;
  });

  protected share(row: CauseRow): number {
    const total = this.total();
    return total < 0 ? row.lost / total : 0;
  }
}
