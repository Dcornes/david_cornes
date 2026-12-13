import { DecimalPipe } from '@angular/common';
import { Component, computed, effect, input, signal } from '@angular/core';

/** Both platforms' best bid and ask at a moment, ms from the fill (YES dollars of the trade's symbol). */
export interface ReplayPoint {
  t: number;
  kb: number | null;
  ka: number | null;
  pb: number | null;
  pa: number | null;
}

export interface ReplayEvent {
  t: number;
  label: string;
}

export interface ReviewLeg {
  platform: 'Kalshi' | 'Polymarket';
  action: 'buy' | 'sell';
  asked: number;
  filled: number;
  /** The book's price this leg would take when it arrived (null for a resting quote's own leg). */
  book: number | null;
  book_size: number | null;
  paid: number | null;
  /** How much worse than the book it filled (dollars; negative: better). */
  worse: number | null;
  limit: number | null;
  status: string | null;
  message: string | null;
}

/** What the saved books say about a trade (trading/book_review.py). */
export interface TradeReview {
  trade_id: string;
  symbol: string;
  resting: boolean;
  start_ms: number | null;
  end_ms: number | null;
  arrival_ms: number | null;
  /** Fees per contract. */
  fee: number;
  /** The spread per contract: as the trade was signalled, at the fill, and when the legs arrived. */
  edge: { signal: number | null; fill: number | null; arrival: number | null };
  /** Since when (ms, before the fill) the edge was gone for good, or null. */
  edge_gone_ms: number | null;
  legs: ReviewLeg[];
  filled_spread: number | null;
  hedge: {
    platform: 'Kalshi' | 'Polymarket';
    action: 'buy' | 'sell';
    at_fill: number | null;
    at_fill_size: number | null;
    best: number | null;
    best_ms: number | null;
    at_end: number | null;
    paid: number | null;
    chased: number | null;
    limit: number | null;
  };
  cause: string;
  cause_title: string;
  detail: string;
  fix: string;
}

export interface Replay {
  capture: { trade_id: string; started_at: string; ended_at: string | null; note: string | null };
  review: TradeReview;
  series: ReplayPoint[];
  events: ReplayEvent[];
}

const KALSHI = '#2a78d6';
const POLYMARKET = '#c27c0e';
const W = 640;
const H = 250;
const PAD = { left: 44, right: 88, top: 30, bottom: 30 };

type Key = 'kb' | 'ka' | 'pb' | 'pa';
const LINES: { key: Key; label: string; color: string; dashed: boolean }[] = [
  { key: 'ka', label: 'Kalshi ask', color: KALSHI, dashed: false },
  { key: 'kb', label: 'Kalshi bid', color: KALSHI, dashed: true },
  { key: 'pa', label: 'Polymarket ask', color: POLYMARKET, dashed: false },
  { key: 'pb', label: 'Polymarket bid', color: POLYMARKET, dashed: true },
];

/**
 * A trade replayed from the book tape: both platforms' best bid and ask from a second before the
 * fill to two seconds after it, the moments that mattered marked on it, and what the books say
 * went wrong (and the change that would have avoided it).
 */
@Component({
  selector: 'app-trade-replay',
  imports: [DecimalPipe],
  template: `
    @if (loading()) {
      <p class="muted small">Reading the saved books…</p>
    } @else if (error()) {
      <p class="muted small" role="status">{{ error() }}</p>
    } @else if (data(); as d) {
      @let r = d.review;
      <div class="replay">
        <figure>
          <figcaption class="small"><strong>Best bid and ask on both platforms</strong> <span class="muted">· ms from the fill</span></figcaption>
          <ul class="legend small" aria-label="Lines">
            @for (l of lines; track l.key) {
              <li><svg width="18" height="8" aria-hidden="true"><line x1="0" y1="4" x2="18" y2="4" [attr.stroke]="l.color" stroke-width="2" [attr.stroke-dasharray]="l.dashed ? '4 3' : null" /></svg>{{ l.label }}</li>
            }
            <li><svg width="18" height="8" aria-hidden="true"><line x1="0" y1="4" x2="18" y2="4" stroke="var(--text)" stroke-width="1" stroke-dasharray="1 3" /></svg>Price paid</li>
          </ul>
          <svg [attr.viewBox]="'0 0 ' + W + ' ' + H" class="chart" role="img" [attr.aria-label]="'Order books around ' + r.symbol"
               (pointermove)="hover($event)" (pointerleave)="hoverT.set(null)">
            @for (g of yTicks(); track g.v) {
              <line [attr.x1]="PAD.left" [attr.x2]="W - PAD.right" [attr.y1]="g.y" [attr.y2]="g.y" class="grid" />
              <text [attr.x]="PAD.left - 6" [attr.y]="g.y + 3" text-anchor="end" class="tick">{{ g.v * 100 | number: '1.0-0' }}¢</text>
            }
            @for (g of xTicks(); track g.v) {
              <text [attr.x]="g.x" [attr.y]="H - PAD.bottom + 14" text-anchor="middle" class="tick">{{ g.v | number: '1.0-0' }}</text>
            }
            @for (m of marks(); track m.label + m.t) {
              <line [attr.x1]="m.x" [attr.x2]="m.x" [attr.y1]="PAD.top - 4" [attr.y2]="H - PAD.bottom" class="event" [class.gone]="m.label === 'Edge gone'" />
              <text [attr.x]="m.x" [attr.y]="m.row ? PAD.top - 16 : PAD.top - 6" text-anchor="middle" class="event-label">{{ m.label }}</text>
            }
            @for (p of paid(); track p.label) {
              <line [attr.x1]="PAD.left" [attr.x2]="W - PAD.right" [attr.y1]="p.y" [attr.y2]="p.y" [attr.stroke]="p.color" stroke-width="1" stroke-dasharray="1 3" />
            }
            @for (l of paths(); track l.key) {
              <path [attr.d]="l.d" fill="none" [attr.stroke]="l.color" stroke-width="2" [attr.stroke-dasharray]="l.dashed ? '5 3' : null" stroke-linejoin="round" />
              @if (l.end) { <text [attr.x]="W - PAD.right + 6" [attr.y]="l.end.y + 3" class="end-label" [attr.fill]="'var(--text)'">{{ l.label }} {{ l.end.v * 100 | number: '1.0-1' }}</text> }
            }
            @if (hoverX() != null) {
              <line [attr.x1]="hoverX()" [attr.x2]="hoverX()" [attr.y1]="PAD.top" [attr.y2]="H - PAD.bottom" class="cross" />
            }
          </svg>
          @if (hoverPoint(); as h) {
            <p class="small tip" role="status">{{ h.t | number: '1.0-0' }} ms:
              Kalshi {{ c(h.p.kb) }} / {{ c(h.p.ka) }} · Polymarket {{ c(h.p.pb) }} / {{ c(h.p.pa) }} <span class="muted">(bid / ask)</span></p>
          } @else {
            <p class="small tip muted">Point at the chart for the prices at that moment.</p>
          }
        </figure>
        <div class="verdict">
          <p class="cause" [class]="'cause ' + r.cause"><strong>{{ r.cause_title }}.</strong> {{ r.detail }}</p>
          <p class="small"><strong>What would have helped:</strong> {{ r.fix }}</p>
          <table class="small">
            <caption class="visually-hidden">What the books show</caption>
            <tbody>
              <tr><th scope="row">Spread per contract</th>
                <td>{{ r.edge.signal == null ? '–' : c(r.edge.signal) }} signalled → {{ c(r.edge.fill) }} at the fill{{ r.resting ? '' : ' → ' + c(r.edge.arrival) + ' on arrival' }}
                  <span class="muted">(fees {{ c(r.fee) }})</span></td></tr>
              @if (r.edge_gone_ms != null) {
                <tr><th scope="row">Edge gone</th><td>{{ -r.edge_gone_ms | number: '1.0-0' }} ms before the fill</td></tr>
              }
              @for (l of r.legs; track l.platform) {
                <tr><th scope="row">{{ l.platform }} {{ l.action }}</th>
                  <td>{{ l.filled | number: '1.0-2' }} of {{ l.asked | number: '1.0-2' }} at {{ c(l.paid) }}
                    @if (l.book != null) { <span class="muted">· book {{ c(l.book) }}{{ l.book_size == null ? '' : ' × ' + (l.book_size | number: '1.0-0') }}</span> }
                    @if (l.worse != null) { <span [class]="l.worse > 0.0049 ? 'neg' : l.worse < -0.0049 ? 'pos' : 'muted'"> ({{ signedC(l.worse) }} {{ l.worse > 0 ? 'worse' : 'better' }})</span> }
                    @if (!r.resting || l.platform !== 'Polymarket') { @if (l.limit != null) { <span class="muted">· limit {{ c(l.limit) }}</span> } }
                  </td></tr>
              }
              <tr><th scope="row">{{ r.hedge.platform }} hedge</th>
                <td>{{ r.hedge.action === 'buy' ? 'ask' : 'bid' }} {{ c(r.hedge.at_fill) }}{{ r.hedge.at_fill_size == null ? '' : ' × ' + (r.hedge.at_fill_size | number: '1.0-0') }} {{ r.resting ? 'as the quote filled' : 'as the legs arrived' }}
                  · best after {{ c(r.hedge.best) }}{{ r.hedge.best_ms == null ? '' : ' (' + (r.hedge.best_ms | number: '1.0-0') + ' ms)' }}
                  · {{ c(r.hedge.at_end) }} {{ r.end_ms == null ? 'at the end' : (r.end_ms / 1000 | number: '1.1-1') + ' s after' }} · paid {{ c(r.hedge.paid) }}</td></tr>
            </tbody>
          </table>
        </div>
      </div>
    }
  `,
  styles: `
    :host { display: block; }
    .replay { display: flex; flex-wrap: wrap; gap: 1rem 1.5rem; align-items: flex-start; }
    figure { margin: 0; flex: 1 1 420px; max-width: 680px; }
    .chart { width: 100%; height: auto; display: block; touch-action: none; }
    .grid { stroke: var(--line); stroke-width: 1; }
    .tick, .event-label, .end-label { font-size: 10px; fill: var(--muted); font-family: var(--mono); }
    .end-label { fill: var(--text); }
    .event { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; }
    .event.gone { stroke: var(--down); }
    .cross { stroke: var(--text); stroke-width: 1; opacity: 0.4; }
    .legend { list-style: none; display: flex; flex-wrap: wrap; gap: 0.25rem 0.9rem; margin: 0.25rem 0; padding: 0; }
    .legend li { display: inline-flex; align-items: center; gap: 0.3rem; }
    .tip { min-height: 1.2em; margin: 0.2rem 0 0; }
    .verdict { flex: 1 1 320px; max-width: 560px; }
    .cause { margin: 0 0 0.4rem; padding: 0.4rem 0.6rem; border-left: 3px solid var(--warn); background: color-mix(in srgb, var(--warn) 8%, transparent); }
    .cause.other { border-left-color: var(--line); background: none; }
    table { border-collapse: collapse; }
    th { text-align: left; font-weight: 600; padding: 0.15rem 0.6rem 0.15rem 0; white-space: nowrap; vertical-align: top; }
    td { padding: 0.15rem 0; }
    .neg { color: var(--down); }
    .pos { color: var(--up); }
    .muted { color: var(--muted); }
    .small { font-size: var(--text-sm); }
  `,
})
export class TradeReplay {
  readonly tradeId = input.required<string>();

  protected readonly W = W;
  protected readonly H = H;
  protected readonly PAD = PAD;
  protected readonly lines = LINES;
  protected readonly loading = signal(true);
  protected readonly error = signal<string | null>(null);
  protected readonly data = signal<Replay | null>(null);
  protected readonly hoverT = signal<number | null>(null);

  constructor() {
    effect(() => {
      const id = this.tradeId();
      void this.load(id);
    });
  }

  private async load(id: string): Promise<void> {
    this.loading.set(true);
    this.error.set(null);
    try {
      const response = await fetch(`/api/predictions/trading/fills/${encodeURIComponent(id)}/replay`);
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(body?.detail ?? `Couldn't read the saved books (HTTP ${response.status})`);
        this.data.set(null);
      } else {
        const body = (await response.json()) as Replay;
        if (!body?.review || !Array.isArray(body.series)) throw new Error('not a replay');
        this.data.set(body);
      }
    } catch {
      this.data.set(null);
      this.error.set("Couldn't read this trade's saved books");
    } finally {
      this.loading.set(false);
    }
  }

  /** The time span shown: the capture, and every marked moment. */
  private readonly xDomain = computed<[number, number]>(() => {
    const d = this.data();
    if (!d || !d.series.length) return [-1000, 1000];
    const ts = [...d.series.map((p) => p.t), ...d.events.map((e) => e.t)];
    const lo = Math.min(...ts);
    const hi = Math.max(...ts, lo + 1);
    return [lo, hi];
  });

  private readonly yDomain = computed<[number, number]>(() => {
    const d = this.data();
    const values: number[] = [];
    for (const p of d?.series ?? []) for (const l of LINES) if (p[l.key] != null) values.push(p[l.key]!);
    for (const l of d?.review.legs ?? []) if (l.paid != null) values.push(l.paid);
    if (!values.length) return [0, 1];
    const lo = Math.max(0, Math.min(...values) - 0.01);
    const hi = Math.min(1, Math.max(...values) + 0.01);
    return hi - lo < 0.04 ? [Math.max(0, lo - 0.02), Math.min(1, hi + 0.02)] : [lo, hi];
  });

  private x(t: number): number {
    const [lo, hi] = this.xDomain();
    return PAD.left + ((t - lo) / (hi - lo)) * (W - PAD.left - PAD.right);
  }

  private y(v: number): number {
    const [lo, hi] = this.yDomain();
    return H - PAD.bottom - ((v - lo) / (hi - lo)) * (H - PAD.top - PAD.bottom);
  }

  /** Step lines: a price holds until the next change; a missing side breaks the line. */
  protected readonly paths = computed(() => {
    const d = this.data();
    if (!d) return [];
    const [, hi] = this.xDomain();
    return LINES.map((l) => {
      let path = '';
      let open = false;
      let last: number | null = null;
      d.series.forEach((p, i) => {
        const v = p[l.key];
        const next = i + 1 < d.series.length ? d.series[i + 1].t : hi;
        if (v == null) {
          open = false;
          return;
        }
        const x0 = this.x(p.t).toFixed(1);
        const y0 = this.y(v).toFixed(1);
        path += open ? ` V${y0} H${this.x(next).toFixed(1)}` : ` M${x0} ${y0} H${this.x(next).toFixed(1)}`;
        open = true;
        last = v;
      });
      const end = last == null ? null : { v: last as number, y: this.y(last as number) };
      return { ...l, d: path.trim(), end };
    }).filter((l) => l.d);
  });

  /** The marked moments, labels alternating between two rows where they'd crowd. */
  protected readonly marks = computed(() => {
    const d = this.data();
    if (!d) return [];
    const sorted = [...d.events].sort((a, b) => a.t - b.t);
    let lastX = -Infinity;
    let row = 0;
    return sorted.map((e) => {
      const x = this.x(e.t);
      row = x - lastX < 90 ? 1 - row : 0;
      lastX = x;
      return { ...e, x, row };
    });
  });

  protected readonly paid = computed(() =>
    (this.data()?.review.legs ?? [])
      .filter((l) => l.paid != null)
      .map((l) => ({ label: l.platform, color: l.platform === 'Kalshi' ? KALSHI : POLYMARKET, y: this.y(l.paid!) })),
  );

  protected readonly yTicks = computed(() => {
    const [lo, hi] = this.yDomain();
    const step = [0.01, 0.02, 0.05, 0.1, 0.2].find((s) => (hi - lo) / s <= 6) ?? 0.25;
    const ticks = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) ticks.push({ v: Math.round(v * 100) / 100, y: this.y(v) });
    return ticks;
  });

  protected readonly xTicks = computed(() => {
    const [lo, hi] = this.xDomain();
    const step = [100, 250, 500, 1000, 2000, 5000, 10000, 30000].find((s) => (hi - lo) / s <= 7) ?? 60000;
    const ticks = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push({ v, x: this.x(v) });
    return ticks;
  });

  protected readonly hoverX = computed(() => (this.hoverT() == null ? null : this.x(this.hoverT()!)));

  protected readonly hoverPoint = computed(() => {
    const t = this.hoverT();
    const series = this.data()?.series ?? [];
    if (t == null || !series.length) return null;
    let found = series[0];
    for (const p of series) {
      if (p.t > t) break;
      found = p;
    }
    return { t, p: found };
  });

  protected hover(event: PointerEvent): void {
    const svg = event.currentTarget as SVGSVGElement;
    const box = svg.getBoundingClientRect();
    if (!box.width) return;
    const px = ((event.clientX - box.left) / box.width) * W;
    const [lo, hi] = this.xDomain();
    const clamped = Math.min(Math.max(px, PAD.left), W - PAD.right);
    this.hoverT.set(lo + ((clamped - PAD.left) / (W - PAD.left - PAD.right)) * (hi - lo));
  }

  protected c(v: number | null | undefined): string {
    return v == null ? '–' : `${(v * 100).toFixed(1)}¢`;
  }

  protected signedC(v: number): string {
    return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v * 100).toFixed(1)}¢`;
  }
}
