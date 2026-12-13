import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, signal } from '@angular/core';
import { PaperFill, PaperOrder, TradingStrategy } from '../predictions-page/paper';
import { GroupPicker } from './group-picker';
import { byStrategy, bySetting, Result, SettingRow, whatIf } from './settings-stats';

/**
 * The Analytics tab's "Which settings did best": each recorded settings snapshot's results, each
 * setting's values side by side (with a trend where there are 3 or more), a what-if on the past
 * fills for a price range and instrument groups, and the losing trades with the settings that
 * likely played a part.
 */
@Component({
  selector: 'app-settings-performance',
  imports: [DatePipe, DecimalPipe, GroupPicker],
  styleUrl: './sheet.css',
  template: `
    <section class="card" aria-labelledby="settings-best-title">
      <h3 id="settings-best-title">Which settings did best <span class="muted">the fills in the period chosen above, by the settings they were placed under (each instrument group's own values counted)</span></h3>
      @if (!strategies().length) {
        <p class="muted small">{{ error() || 'No recorded settings to compare yet.' }}</p>
      } @else {
        <h4>By settings snapshot <span class="muted">a snapshot each time the settings changed; best net a contract (3+ fills) marked</span></h4>
        <div class="scroll">
          <table class="sheet">
            <thead><tr><th scope="col">#</th><th scope="col">From</th><th scope="col">Fills</th><th scope="col">Contracts</th><th scope="col">Won</th>
              <th scope="col">Net ($)</th><th scope="col">Net a contract</th><th scope="col" title="Orders under it that filled anything, of those placed">Orders filled</th>
              <th scope="col" class="name">What changed from the one before</th></tr></thead>
            <tbody>
              @for (r of snapshots(); track r.id) {
                <tr [class.best]="r.id === bestSnapshot()">
                  <th scope="row">#{{ r.id }}</th>
                  <td>{{ r.created | date: 'MMM d, h:mm a' }}</td>
                  <td>{{ r.fills }}</td><td>{{ r.contracts | number: '1.0-0' }}</td><td>{{ pct(r) }}</td>
                  <td [class]="tone(r.net)">{{ money(r.net) }}</td>
                  <td [class]="tone(r.perContract ?? 0)">{{ perContract(r) }}</td>
                  <td>{{ r.filledOrders }} of {{ r.orders }}</td>
                  <td class="text" [title]="r.changes.join('\\n')">{{ r.changes.length ? r.changes.join(' · ') : '–' }}</td>
                </tr>
              } @empty {
                <tr><td colspan="9" class="muted">No fills under a recorded snapshot in this period.</td></tr>
              }
            </tbody>
          </table>
        </div>

        <h4>By setting <span class="muted">every setting that had two or more values; the trend is a straight line through net a contract, weighted by contracts</span></h4>
        <div class="scroll">
          <table class="sheet">
            <thead><tr><th scope="col" class="name">Setting</th><th scope="col">Value</th><th scope="col">Fills</th><th scope="col">Won</th>
              <th scope="col">Net ($)</th><th scope="col">Net a contract</th><th scope="col" class="name">Forecast</th></tr></thead>
            <tbody>
              @for (s of settings(); track s.key) {
                @for (v of s.values; track v.value; let first = $first) {
                  <tr [class.summary]="first" [class.best]="v.value === bestValue(s)">
                    <th scope="row" class="name">{{ first ? s.key : '' }}</th>
                    <td>{{ v.value }}</td><td>{{ v.fills }}</td><td>{{ pct(v) }}</td>
                    <td [class]="tone(v.net)">{{ money(v.net) }}</td>
                    <td [class]="tone(v.perContract ?? 0)">{{ perContract(v) }}</td>
                    <td class="text">{{ first ? forecast(s) : '' }}</td>
                  </tr>
                }
              } @empty {
                <tr><td colspan="7" class="muted">No setting has had two values on these fills yet: change one and trade a while to compare.</td></tr>
              }
            </tbody>
          </table>
        </div>
      }

      <h4>What if <span class="muted">the period's fills again, keeping only those inside a price range (by the market's mid when it filled) and the groups ticked</span></h4>
      <div class="what-if">
        <label>Lowest bid <input type="number" min="0" max="100" step="1" [value]="minBid() ?? ''" (input)="minBid.set(num($event))" />¢</label>
        <label>Highest ask <input type="number" min="0" max="100" step="1" [value]="maxAsk() ?? ''" (input)="maxAsk.set(num($event))" />¢</label>
        <label>Skip mids <input type="number" min="0" max="100" [value]="skipFrom() ?? ''" (input)="skipFrom.set(num($event))" /> to <input type="number" min="0" max="100" [value]="skipTo() ?? ''" (input)="skipTo.set(num($event))" />¢</label>
        <app-group-picker label="Groups traded" [(selected)]="groups" [counts]="groupCounts()" />
      </div>
      @let w = projected();
      <p class="small">Would have kept <strong>{{ w.kept.fills }}</strong> of {{ w.actual.fills }} fills:
        net <strong [class]="tone(w.kept.net)">{{ money(w.kept.net) }}</strong> against {{ money(w.actual.net) }}
        (<span [class]="tone(w.kept.net - w.actual.net)">{{ money(w.kept.net - w.actual.net) }}</span>),
        {{ perContract(w.kept) }} a contract against {{ perContract(w.actual) }}.</p>
      <p class="muted small">A forecast from past fills: leaving markets out only drops their fills, while changing the edge or hold changes which orders fill, so the trends above are a guide, not a promise. Few fills say little.</p>

      <h4>Losing trades and the settings that likely played a part <span class="muted">newest first; hover a losing dot on the price charts above for the same</span></h4>
      <div class="scroll short">
        <table class="sheet">
          <thead><tr><th scope="col">Time</th><th scope="col" class="name">Market</th><th scope="col">Net ($)</th><th scope="col" class="name">Likely settings</th></tr></thead>
          <tbody>
            @for (l of losses(); track l.fill.trade_id ?? l.fill.at) {
              <tr>
                <td>{{ l.fill.at | date: 'MMM d, h:mm:ss a' }}</td>
                <th scope="row" class="name">{{ l.fill.symbol }}</th>
                <td class="loss">{{ money(l.fill.net_pnl) }}</td>
                <td class="text" [title]="l.causes.join('\\n')">{{ l.causes.length ? l.causes.join(' · ') : 'none found: the market moved against it' }}</td>
              </tr>
            } @empty {
              <tr><td colspan="4" class="muted">No losing trades in this period.</td></tr>
            }
          </tbody>
        </table>
      </div>
    </section>
  `,
  styles: `
    .card { padding: 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); font-size: 0.8125rem; }
    h3 { margin: 0 0 0.4rem; font-size: 0.9rem; }
    h4 { margin: 0.8rem 0 0.3rem; font-size: 0.8rem; }
    h3 .muted, h4 .muted { font-weight: 400; font-size: 0.72rem; }
    .muted { color: var(--muted); }
    .small { margin: 0.4rem 0 0; font-size: 0.75rem; }
    .scroll { overflow: auto; max-height: 40vh; }
    .scroll.short { max-height: 30vh; }
    .name { text-align: left; }
    table.sheet tr.best > td, table.sheet tr.best > th { box-shadow: inset 3px 0 0 color-mix(in srgb, #2e9e5b 62%, var(--text)); }
    .what-if { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; font-size: 0.75rem; }
    .what-if input { width: 3.5rem; margin: 0 0.2rem; padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; }
    .profit { color: color-mix(in srgb, #2e9e5b 62%, var(--text)); }
    .loss { color: color-mix(in srgb, #e34948 62%, var(--text)); }
  `,
})
export class SettingsPerformance {
  /** The fills in the period (and market) chosen, oldest first. */
  readonly fills = input<PaperFill[]>([]);
  readonly orders = input<PaperOrder[]>([]);
  readonly strategies = input<TradingStrategy[]>([]);
  readonly error = input('');
  readonly groupOf = input<(f: PaperFill) => string>(() => 'none');
  /** Each losing trade's likely settings (from the analytics tab, which also shows them on its charts). */
  readonly causes = input<(f: PaperFill) => string[]>(() => []);

  private readonly traded = computed(() => this.fills().filter((f) => !f.settlement));
  protected readonly snapshots = computed(() => byStrategy(this.traded(), this.orders(), this.strategies()));
  protected readonly bestSnapshot = computed(() =>
    [...this.snapshots()].filter((r) => r.fills >= 3 && r.perContract != null).sort((a, b) => b.perContract! - a.perContract!)[0]?.id ?? null);
  protected readonly settings = computed(() => bySetting(this.traded(), this.orders(), this.strategies(), this.groupOf()));

  protected readonly minBid = signal<number | null>(null);
  protected readonly maxAsk = signal<number | null>(null);
  protected readonly skipFrom = signal<number | null>(null);
  protected readonly skipTo = signal<number | null>(null);
  protected readonly groups = signal<ReadonlySet<string>>(new Set());
  protected readonly groupCounts = computed(() => {
    const of = this.groupOf();
    const counts = new Map<string, number>();
    for (const f of this.traded()) {
      counts.set(of(f), (counts.get(of(f)) ?? 0) + 1);
    }
    return counts;
  });
  protected readonly projected = computed(() => {
    const from = this.skipFrom();
    const to = this.skipTo();
    return whatIf(this.traded(), {
      minBid: this.minBid(), maxAsk: this.maxAsk(), groups: this.groups(),
      skips: from != null && to != null && from <= to ? [[from, to]] : [],
    }, this.groupOf());
  });
  protected readonly losses = computed(() =>
    this.traded().filter((f) => f.net_pnl < 0).reverse().slice(0, 100).map((fill) => ({ fill, causes: this.causes()(fill) })));

  protected bestValue(s: SettingRow): string | null {
    return [...s.values].filter((v) => v.fills >= 3 && v.perContract != null).sort((a, b) => b.perContract! - a.perContract!)[0]?.value ?? null;
  }

  /** The setting's forecast in words: its trend, else which value did best. */
  protected forecast(s: SettingRow): string {
    if (s.slope != null) {
      const cents = s.slope * 100;
      return `each 1 more: ${cents >= 0 ? '+' : '−'}${Math.abs(cents).toFixed(2)}¢ a contract (${s.values.length} values)`;
    }
    const best = this.bestValue(s);
    return best == null ? 'too few fills to say' : `best so far: ${best}`;
  }

  protected num(event: Event): number | null {
    const value = (event.target as HTMLInputElement).value;
    return value === '' ? null : +value;
  }

  protected pct(r: Result): string {
    return r.fills ? `${Math.round((r.won / r.fills) * 100)}%` : '–';
  }

  protected perContract(r: Result): string {
    if (r.perContract == null) {
      return '–';
    }
    const c = r.perContract * 100;
    return `${c > 0 ? '+' : c < 0 ? '−' : ''}${Math.abs(c).toFixed(1)}¢`;
  }

  protected money(value: number): string {
    const rounded = Math.round(value * 100) / 100;
    return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}$${Math.abs(rounded).toFixed(2)}`;
  }

  protected tone(value: number): string {
    return value > 0.004 ? 'profit' : value < -0.004 ? 'loss' : '';
  }
}

