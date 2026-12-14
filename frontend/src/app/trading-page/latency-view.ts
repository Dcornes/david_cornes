import { Component, computed, DestroyRef, effect, inject, input, signal } from '@angular/core';

/** One measured step (trading/trading/latency.py): counts in log bins, and percentiles of the recent values (ms). */
export interface LatencyMetric {
  count: number;
  worst: number;
  p50: number | null;
  p90: number | null;
  p99: number | null;
  p999: number | null;
  recent: number;
  bins: { low: number; high: number; count: number }[];
}

export interface StallPath {
  path: string;
  count: number;
  total_ms: number;
  worst_ms: number;
}

export interface LatencyState {
  /** Whose order steps these are: the mode asked for. Handling prices and stalls are the whole server's. */
  mode?: 'paper' | 'live';
  since: number;
  metrics: Record<string, LatencyMetric>;
  stalls: { stall_ms: number; paths: StallPath[]; recent: { at: number; ms: number; path: string }[] };
  live_limit: number;
}

/** The steps in the order a price goes through them, with what each measures. */
export const STEPS: { key: string; name: string; about: string }[] = [
  { key: 'check', name: 'Pre-trade check', about: 'The auto trader deciding whether to trade, and checking both balances' },
  { key: 'tick', name: 'Trading on a price', about: 'One new price: paper matching and the auto trader' },
  { key: 'tape', name: 'Keeping its books', about: 'Then keeping its books: the book tape and the recordings' },
  { key: 'screens', name: 'Updating the screens', about: 'Then sending it to the screens and the price history' },
  { key: 'update', name: 'Handling a price, in all', about: 'All the work on one new price: trading on it, keeping its books and updating the screens' },
  { key: 'price_to_send', name: 'Price to order', about: 'A new price arriving to its fill made (and, if live, its legs queued to send)' },
  { key: 'queue_wait', name: 'Waiting to send', about: 'Live legs queued to the order sender starting on them' },
  { key: 'sign:Kalshi', name: 'Signing (Kalshi)', about: 'Signing a Kalshi order request' },
  { key: 'sign:Polymarket', name: 'Signing (Polymarket)', about: 'Signing a Polymarket US order request' },
  { key: 'round_trip:Kalshi', name: 'Round trip (Kalshi)', about: 'A live Kalshi leg sent to Kalshi answering (signing and rate-limit waits included)' },
  { key: 'round_trip:Polymarket', name: 'Round trip (Polymarket)', about: 'A live Polymarket US leg sent to it answering (signing and rate-limit waits included)' },
  { key: 'gc_pause', name: 'Garbage collection', about: 'Python’s garbage collector stopping everything for a full collection' },
  { key: 'loop_stall', name: 'Event loop stalls', about: 'The server held up past the stall threshold: nothing else, prices included, was handled meanwhile' },
];

const REFRESH_MS = 5000;
const W = 560; // the charts' width in their own units (they scale to fit)

/** Milliseconds, readably: 0.012 ms → "12 µs", 3.4 → "3.4 ms", 1500 → "1.5 s". */
export function ms(value: number | null | undefined): string {
  if (value == null) {
    return '–';
  }
  if (value < 1) {
    return `${+(value * 1000).toPrecision(2)} µs`;
  }
  if (value < 1000) {
    return `${+value.toPrecision(value < 10 ? 2 : 3)} ms`;
  }
  return `${+(value / 1000).toPrecision(2)} s`;
}

/** A log scale over [low, high] ms onto [0, width]. */
export function logScale(low: number, high: number, width: number): (value: number) => number {
  const a = Math.log10(low);
  const b = Math.log10(high);
  return (value) => ((Math.log10(Math.min(high, Math.max(low, value))) - a) / (b - a)) * width;
}

/** Ticks at the powers of ten from low to high (ms). */
export function decades(low: number, high: number): number[] {
  const ticks: number[] = [];
  for (let e = Math.ceil(Math.log10(low)); e <= Math.floor(Math.log10(high)); e++) {
    ticks.push(10 ** e);
  }
  return ticks;
}

/** The latency tab: where a price's and an order's time goes on this server, measured as the research report suggests
 * (medians and tails rather than averages, log-binned histograms, stalls by the code path that caused them). */
@Component({
  selector: 'app-latency-view',
  template: `
    <div class="latency-tab">
      <div class="bar">
        <span class="muted">
          @if (state(); as s) {
            {{ live() ? 'Live' : 'Paper' }} orders' steps (handling prices and stalls are the whole server's), since {{ sinceText() }}. Refreshes every 5 s. Live orders are capped at {{ s.live_limit }} a minute: past that the auto trader stops itself.
          } @else {
            Loading…
          }
        </span>
        <button type="button" (click)="reset()" [disabled]="busy()">Start measuring again</button>
      </div>
      @if (error()) {
        <p class="error" role="alert">{{ error() }}</p>
      }

      <section aria-labelledby="steps-title">
        <h2 id="steps-title">Time per step: median, 99th percentile and worst</h2>
        <p class="muted">Log scale: each grid line is ten times the last. The bar ends at the median, the line runs to the 99th percentile, the dot is the worst.</p>
        @if (rows().length) {
          <svg class="chart" [attr.viewBox]="'0 0 ' + W + ' ' + (rows().length * 26 + 30)" role="img" aria-label="Time per step, log scale">
            @for (t of stepTicks; track t) {
              <line class="grid" [attr.x1]="LABEL + stepX(t)" [attr.x2]="LABEL + stepX(t)" y1="0" [attr.y2]="rows().length * 26"></line>
              <text class="tick" [attr.x]="LABEL + stepX(t)" [attr.y]="rows().length * 26 + 16" text-anchor="middle">{{ fmt(t) }}</text>
            }
            @for (r of rows(); track r.key; let i = $index) {
              <g (mouseenter)="hover.set(r.tip)" (mouseleave)="hover.set('')">
                <rect class="hit" x="0" [attr.y]="i * 26" [attr.width]="W" height="26"></rect>
                <text class="label" [attr.x]="LABEL - 8" [attr.y]="i * 26 + 17" text-anchor="end">{{ r.name }}</text>
                <line class="whisker" [attr.x1]="LABEL + stepX(r.p50)" [attr.x2]="LABEL + stepX(r.p99)" [attr.y1]="i * 26 + 13" [attr.y2]="i * 26 + 13"></line>
                <rect class="bar-mark" [attr.x]="LABEL" [attr.y]="i * 26 + 6" [attr.width]="Math.max(2, stepX(r.p50))" height="14" rx="4"></rect>
                <circle class="worst" [attr.cx]="LABEL + stepX(r.worst)" [attr.cy]="i * 26 + 13" r="4"></circle>
              </g>
            }
          </svg>
          <p class="tip" aria-live="polite">{{ hover() || 'Hover a step for its numbers.' }}</p>
        } @else {
          <p class="muted">Nothing measured yet: steps show once prices arrive (and, for the live ones, once a live order goes).</p>
        }
      </section>

      <section aria-labelledby="table-title">
        <h2 id="table-title">The numbers</h2>
        <table>
          <thead><tr><th>Step</th><th>Count</th><th>Median</th><th>90th</th><th>99th</th><th>99.9th</th><th>Worst</th></tr></thead>
          <tbody>
            @for (step of steps; track step.key) {
              @let m = state()?.metrics?.[step.key];
              <tr [title]="step.about">
                <td>{{ step.name }}</td>
                <td>{{ m?.count ?? 0 }}</td>
                <td>{{ fmt(m?.p50) }}</td><td>{{ fmt(m?.p90) }}</td><td>{{ fmt(m?.p99) }}</td><td>{{ fmt(m?.p999) }}</td><td>{{ fmt(m?.worst) }}</td>
              </tr>
            }
          </tbody>
        </table>
        <p class="muted small">Percentiles are of the last 2,000 of each; counts and worst since the start. Hover a row for what it measures.</p>
      </section>

      <section aria-labelledby="hist-title">
        <h2 id="hist-title">How the times spread (log-binned histograms)</h2>
        <p class="muted">Each bar is a band about 19% wider than the one before; its height is how many fell in it. A spike far to the right of the rest is a tail an average would hide.</p>
        <div class="multiples">
          @for (h of histograms(); track h.key) {
            <figure>
              <figcaption>{{ h.name }} <span class="muted">({{ h.count }})</span></figcaption>
              <svg class="chart" [attr.viewBox]="'0 0 ' + H_W + ' 96'" role="img" [attr.aria-label]="h.name + ' histogram'">
                <line class="axis" x1="0" [attr.x2]="H_W" y1="78" y2="78"></line>
                @for (b of h.bars; track b.x) {
                  <g (mouseenter)="hover2.set(b.tip)" (mouseleave)="hover2.set('')">
                    <rect class="hit" [attr.x]="b.x" y="0" [attr.width]="b.w" height="78"></rect>
                    <rect class="bar-mark" [attr.x]="b.x + 1" [attr.y]="78 - b.h" [attr.width]="Math.max(1, b.w - 2)" [attr.height]="b.h" rx="2"></rect>
                  </g>
                }
                <text class="tick" x="0" y="92">{{ fmt(h.low) }}</text>
                <text class="tick" [attr.x]="H_W" y="92" text-anchor="end">{{ fmt(h.high) }}</text>
              </svg>
            </figure>
          }
        </div>
        <p class="tip" aria-live="polite">{{ hover2() || 'Hover a bar for its band and count.' }}</p>
      </section>

      <section aria-labelledby="stalls-title">
        <h2 id="stalls-title">Event loop stalls by code path (total time held up)</h2>
        <p class="muted">
          A watcher thread notices when the server’s loop misses its heartbeat by more than {{ state()?.stalls?.stall_ms ?? 100 }} ms and
          notes the code that was running instead. While it’s held up, no price is handled and no order goes.
        </p>
        @if (state()?.stalls?.paths?.length) {
          <div class="paths">
            @for (p of stallRows(); track p.path) {
              <div class="path-row" [title]="p.path">
                <div class="path-bar"><span [style.width.%]="p.share"></span></div>
                <div class="path-text"><b>{{ fmt(p.total_ms) }}</b> in {{ p.count }} ({{ 'worst ' + fmt(p.worst_ms) }}) · <code>{{ p.path }}</code></div>
              </div>
            }
          </div>
          <h3>Latest</h3>
          <ul class="recent">
            @for (r of state()!.stalls.recent; track r.at + r.path) {
              <li>{{ time(r.at) }} · {{ fmt(r.ms) }} · <code>{{ r.path }}</code></li>
            }
          </ul>
        } @else {
          <p class="muted">No stalls since the start.</p>
        }
      </section>
    </div>
  `,
  styles: `
    .latency-tab { display: grid; gap: 1rem; max-width: 60rem; padding: 0.5rem 0; }
    .bar { display: flex; flex-wrap: wrap; gap: 0.6rem 1rem; align-items: center; justify-content: space-between; font-size: 0.82rem; }
    section { border: 1px solid var(--line); border-radius: 8px; padding: 0.9rem 1rem; }
    h2 { margin: 0 0 0.3rem; font-size: 1rem; }
    h3 { margin: 0.8rem 0 0.3rem; font-size: 0.85rem; }
    p { margin: 0 0 0.6rem; font-size: 0.82rem; line-height: 1.45; }
    .small { font-size: 0.75rem; margin: 0.4rem 0 0; }
    .chart { width: 100%; height: auto; display: block; overflow: visible; }
    .grid { stroke: var(--line); stroke-width: 1; }
    .axis { stroke: var(--line); stroke-width: 1; }
    .tick { fill: var(--muted); font-size: 10px; }
    .label { fill: currentColor; font-size: 11px; }
    .bar-mark { fill: var(--accent); }
    .whisker { stroke: var(--accent); stroke-width: 2; opacity: 0.6; }
    .worst { fill: var(--bg, #fff); stroke: var(--accent); stroke-width: 2; }
    .hit { fill: transparent; }
    g:hover .hit { fill: var(--line); opacity: 0.35; }
    .tip { min-height: 1.2em; font-size: 0.8rem; margin: 0.3rem 0 0; font-variant-numeric: tabular-nums; }
    table { border-collapse: collapse; width: 100%; font-size: 0.8rem; font-variant-numeric: tabular-nums; }
    th, td { text-align: right; padding: 0.25rem 0.5rem; border-bottom: 1px solid var(--line); }
    th:first-child, td:first-child { text-align: left; }
    th { color: var(--muted); font-weight: 600; }
    .multiples { display: grid; grid-template-columns: repeat(auto-fill, minmax(14rem, 1fr)); gap: 0.8rem 1rem; }
    figure { margin: 0; }
    figcaption { font-size: 0.8rem; font-weight: 600; margin-bottom: 0.2rem; }
    .paths { display: grid; gap: 0.45rem; }
    .path-row { display: grid; gap: 0.15rem; font-size: 0.78rem; }
    .path-bar { height: 10px; background: color-mix(in srgb, var(--line) 50%, transparent); border-radius: 4px; overflow: hidden; }
    .path-bar span { display: block; height: 100%; background: var(--accent); border-radius: 4px; }
    .path-text { overflow-wrap: anywhere; }
    code { font-size: 0.74rem; }
    .recent { margin: 0; padding-left: 1.1rem; font-size: 0.76rem; display: grid; gap: 0.2rem; }
    .error { color: var(--down); }
  `,
})
export class LatencyView {
  protected readonly state = signal<LatencyState | null>(null);
  protected readonly error = signal('');
  protected readonly busy = signal(false);
  protected readonly hover = signal('');
  protected readonly hover2 = signal('');
  protected readonly steps = STEPS;
  protected readonly fmt = ms;
  protected readonly Math = Math;
  protected readonly W = W;
  protected readonly LABEL = 150;
  protected readonly H_W = 240;
  /** The step chart's range: 10 µs to 10 s, on every machine, so runs can be compared. */
  private readonly low = 0.01;
  private readonly high = 10_000;
  protected readonly stepTicks = decades(this.low, this.high);
  protected readonly stepX = logScale(this.low, this.high, W - this.LABEL - 12);

  protected readonly rows = computed(() => {
    const metrics = this.state()?.metrics ?? {};
    return STEPS.filter((s) => metrics[s.key]?.p50 != null).map((s) => {
      const m = metrics[s.key];
      return {
        key: s.key, name: s.name, p50: m.p50!, p99: m.p99 ?? m.p50!, worst: m.worst,
        tip: `${s.name}: median ${ms(m.p50)}, 99th ${ms(m.p99)}, worst ${ms(m.worst)} (${m.count}). ${s.about}.`,
      };
    });
  });

  protected readonly histograms = computed(() => {
    const metrics = this.state()?.metrics ?? {};
    return STEPS.filter((s) => metrics[s.key]?.bins?.length).map((s) => {
      const bins = metrics[s.key].bins;
      const most = Math.max(...bins.map((b) => b.count));
      const w = this.H_W / bins.length;
      return {
        key: s.key, name: s.name, count: metrics[s.key].count, low: bins[0].low, high: bins[bins.length - 1].high,
        bars: bins.map((b, i) => ({
          x: i * w, w, h: b.count ? Math.max(2, (b.count / most) * 74) : 0,
          tip: `${s.name}: ${ms(b.low)} to ${ms(b.high)}: ${b.count}`,
        })),
      };
    });
  });

  protected readonly stallRows = computed(() => {
    const paths = this.state()?.stalls?.paths ?? [];
    const most = Math.max(1, ...paths.map((p) => p.total_ms));
    return paths.map((p) => ({ ...p, share: (p.total_ms / most) * 100 }));
  });

  protected readonly sinceText = computed(() => {
    const since = this.state()?.since;
    return since ? new Date(since * 1000).toLocaleString([], { dateStyle: 'medium', timeStyle: 'short' }) : '';
  });

  /** Live mode shows live orders' steps; paper mode, paper orders'. */
  readonly live = input(false);
  private readonly mode = computed(() => (this.live() ? 'live' : 'paper'));

  constructor() {
    effect(() => {
      this.mode(); // a new mode: its numbers at once, the old mode's off the screen
      this.state.set(null);
      void this.load();
    });
    const timer = setInterval(() => void this.load(), REFRESH_MS);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
  }

  protected time(at: number): string {
    return new Date(at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' });
  }

  private async load(): Promise<void> {
    try {
      const mode = this.mode();
      const response = await fetch('/api/predictions/trading/latency?mode=' + mode);
      if (mode !== this.mode()) {
        return; // the mode changed while it loaded
      }
      if (!response.ok) {
        this.error.set(`Couldn't load the measurements (HTTP ${response.status})`);
        return;
      }
      this.state.set(await response.json());
      this.error.set('');
    } catch {
      this.error.set("Couldn't reach the server");
    }
  }

  protected async reset(): Promise<void> {
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/trading/latency/reset?mode=' + this.mode(), { method: 'POST' });
      if (response.ok) {
        this.state.set(await response.json());
      }
    } finally {
      this.busy.set(false);
    }
  }
}
