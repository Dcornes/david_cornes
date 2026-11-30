import { DatePipe } from '@angular/common';
import { AfterViewInit, Component, computed, ElementRef, input, OnDestroy, signal, viewChild } from '@angular/core';
import { HISTORY_MS, HistoryPoint } from './market-stream';

const HEIGHT = 190;
const MARGIN = { top: 10, right: 12, bottom: 24, left: 58 };
/** Points further apart than this weren't being collected in between: the line breaks. Background
 * points are 30 s apart (plus request time), so one missed point doesn't break it. */
const GAP_MS = 90_000;

/** One moment's best bid and ask across exchanges, and where each was. */
interface Best {
  t: number;
  bid: { value: number; venue: string } | null;
  ask: { value: number; venue: string } | null;
}

/** A line on the chart: what it shows at each moment (a value, and where it came from). */
interface Series {
  key: string;
  label: string;
  color: string;
  read: (p: Best) => { value: number; venue: string } | null;
}

/** The prices chart: the best bid in blue and the best ask in red (solid lines, from the chart palette). */
const PRICES: Series[] = [
  { key: 'bid', label: 'Best bid', color: '#2a78d6', read: (p) => p.bid },
  { key: 'ask', label: 'Best ask', color: '#e34948', read: (p) => p.ask },
];

/** The spread chart: best ask minus best bid (below zero: crossed), one violet line. */
const SPREAD: Series[] = [
  {
    key: 'spread',
    label: 'Spread',
    color: '#6250d6',
    read: (p) => (p.bid && p.ask ? {
      value: Math.round((p.ask.value - p.bid.value) * 1e8) / 1e8, // without float noise
      venue: p.bid.venue === p.ask.venue ? p.bid.venue : `bid ${p.bid.venue}, ask ${p.ask.venue}`,
    } : null),
  },
];

interface Line {
  key: string;
  label: string;
  color: string;
  path: string;
  end: { x: number; y: number; value: number } | null;
}

/**
 * The past hour of a symbol's best bid and best ask across exchanges (mode "prices": a blue and a
 * red line; where the bid rises above the ask, the market was crossed), or of the spread between
 * them (mode "spread": one line, with zero marked; below it, crossed). Moves with time; hover for
 * the values at that moment and the exchanges they were on. Drawn as SVG, sized to its container.
 */
@Component({
  selector: 'app-price-chart',
  imports: [DatePipe],
  styles: `
    :host {
      display: block;
      position: relative;
      min-width: 0;
    }

    .head {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      gap: 0.25rem 1rem;
      margin-bottom: 0.35rem;
      font-size: 0.8125rem;
    }

    .title {
      font-weight: 600;
    }

    .key {
      display: inline-flex;
      align-items: center;
      gap: 0.3rem;
      color: var(--muted);
      font-size: 0.75rem;
    }

    .swatch {
      width: 0.9rem;
      height: 2px;
      border-radius: 1px;
    }



    svg {
      display: block;
      width: 100%;
      overflow: visible;
      font-size: 11px;
      font-variant-numeric: tabular-nums;
    }

    .axis text {
      fill: var(--muted);
    }

    .grid {
      stroke: var(--line);
      stroke-width: 1;
    }

    .zero {
      stroke: var(--muted);
      stroke-width: 1;
    }

    .line {
      fill: none;
      stroke-width: 2;
      stroke-linejoin: round;
      stroke-linecap: round;
    }


    .crosshair {
      stroke: var(--muted);
      stroke-width: 1;
      stroke-dasharray: 3 3;
    }

    .dot {
      stroke: var(--bg);
      stroke-width: 2;
    }

    .tooltip {
      position: absolute;
      z-index: 2;
      min-width: 9rem;
      padding: 0.4rem 0.55rem;
      border: 1px solid var(--line);
      border-radius: 4px;
      background: var(--bg);
      box-shadow: 0 2px 8px rgb(0 0 0 / 0.12);
      font-size: 0.75rem;
      font-variant-numeric: tabular-nums;
      pointer-events: none;
    }

    .tooltip .time {
      margin-bottom: 0.2rem;
      color: var(--muted);
    }

    .tooltip .row {
      display: flex;
      align-items: center;
      gap: 0.4rem;
    }

    .tooltip .venue {
      color: var(--muted);
    }

    .tooltip .row span:last-child {
      margin-left: auto;
      padding-left: 0.75rem;
      font-weight: 600;
    }
  `,
  template: `
    <div class="head">
      <span class="title">{{ title() }}</span>
      @for (series of legend(); track series.key) {
        <span class="key">
          <span class="swatch" [style.background]="series.color" [style.color]="series.color"></span>
          {{ series.label }}
        </span>
      }
    </div>
    <div #box>
      @if (lines().length) {
        <svg [attr.viewBox]="'0 0 ' + width() + ' ' + height" [attr.height]="height" role="img"
          [attr.aria-label]="title() + (mode() === 'spread' ? ': spread between the best bid and ask' : ': best bid and best ask across exchanges') + ' over the past hour'"
          (pointermove)="hover($event)" (pointerleave)="hovered.set(null)">
          <g class="axis">
            @for (tick of yTicks(); track tick.value) {
              <line class="grid" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="tick.y" [attr.y2]="tick.y" />
              <text [attr.x]="margin.left - 6" [attr.y]="tick.y" text-anchor="end" dominant-baseline="middle">{{ format()(tick.value) }}</text>
            }
            @if (zeroY() !== null) {
              <line class="zero" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="zeroY()" [attr.y2]="zeroY()" />
            }
            @for (tick of xTicks(); track tick.t) {
              <text [attr.x]="tick.x" [attr.y]="height - 6" text-anchor="middle">{{ tick.t | date: 'HH:mm' }}</text>
            }
          </g>
          @for (line of lines(); track line.key) {
            <path class="line" [attr.d]="line.path" [attr.stroke]="line.color" />
          }
          @if (hovered(); as h) {
            <line class="crosshair" [attr.x1]="h.x" [attr.x2]="h.x" [attr.y1]="margin.top" [attr.y2]="height - margin.bottom" />
            @for (row of h.rows; track row.key) {
              <circle class="dot" [attr.cx]="h.x" [attr.cy]="row.y" r="4" [attr.fill]="row.color" />
            }
          }
          <!-- Hover target: the whole plot, bigger than the lines. -->
          <rect [attr.x]="margin.left" [attr.y]="0" [attr.width]="plotWidth()" [attr.height]="height" fill="transparent" />
        </svg>
        @if (hovered(); as h) {
          <div class="tooltip" [style.left.px]="h.tipLeft" [style.top.px]="margin.top + 22">
            <div class="time">{{ h.t | date: 'HH:mm:ss' }}</div>
            @for (row of h.rows; track row.key) {
              <div class="row">
                <span class="swatch" [style.background]="row.color" [style.color]="row.color"></span>
                {{ row.label }} <span class="venue">{{ row.venue }}</span><span>{{ format()(row.value) }}</span>
              </div>
            }
          </div>
        }
      } @else {
        <!-- A placeholder in the chart's shape until there are prices to draw. -->
        <div class="skeleton" [style.height.px]="height" aria-label="Waiting for prices" role="img"></div>
      }
    </div>
  `,
})
export class PriceChart implements AfterViewInit, OnDestroy {
  readonly points = input.required<HistoryPoint[]>();
  readonly title = input('');
  readonly format = input<(value: number) => string>((v) => String(v));
  /** The y-axis spans at least this much (e.g. 5¢), so a flat price doesn't fill it with one value. */
  readonly minSpan = input(0);
  /** "prices": the best bid and best ask; "spread": best ask minus best bid. */
  readonly mode = input<'prices' | 'spread'>('prices');

  protected readonly height = HEIGHT;
  protected readonly margin = MARGIN;
  private readonly box = viewChild.required<ElementRef<HTMLDivElement>>('box');
  protected readonly width = signal(600);
  private readonly now = signal(Date.now()); // moves the window along even when prices are still
  protected readonly hovered = signal<{
    x: number;
    t: number;
    tipLeft: number;
    rows: { key: string; label: string; venue: string; color: string; value: number; y: number }[];
  } | null>(null);
  private resize?: ResizeObserver;
  private tick?: ReturnType<typeof setInterval>;

  protected readonly plotWidth = computed(() => Math.max(10, this.width() - MARGIN.left - MARGIN.right));

  private readonly series = computed(() => (this.mode() === 'spread' ? SPREAD : PRICES));
  /** A single line needs no legend: the title names it. */
  protected readonly legend = computed(() => (this.series().length > 1 ? this.series() : []));

  /** Each point in the window as its best bid (highest) and best ask (lowest) across exchanges. */
  private readonly best = computed<Best[]>(() => {
    const start = this.now() - HISTORY_MS;
    return this.points()
      .filter((p) => p.t >= start)
      .map((p) => {
        let bid: Best['bid'] = null;
        let ask: Best['ask'] = null;
        for (const [venue, [b, a]] of Object.entries(p.quotes)) {
          if (b != null && (!bid || b > bid.value)) bid = { value: b, venue };
          if (a != null && (!ask || a < ask.value)) ask = { value: a, venue };
        }
        return { t: p.t, bid, ask };
      });
  });

  private readonly yDomain = computed<[number, number]>(() => {
    const values = this.best().flatMap((p) => this.series().map((series) => series.read(p)?.value))
      .filter((v): v is number => v != null);
    if (!values.length) {
      return [0, 1];
    }
    if (this.mode() === 'spread') {
      values.push(0); // zero always shows: the line between a normal and a crossed market
    }
    const [low, high] = [Math.min(...values), Math.max(...values)];
    // At least minSpan (or 0.02% of the price) tall, centred on the prices, plus a little room.
    const span = Math.max(high - low, this.minSpan(), Math.abs(high) * 0.0002) * 1.2;
    const middle = (low + high) / 2;
    return [middle - span / 2, middle + span / 2];
  });

  private x(t: number): number {
    return MARGIN.left + ((t - (this.now() - HISTORY_MS)) / HISTORY_MS) * this.plotWidth();
  }

  private y(value: number): number {
    const [low, high] = this.yDomain();
    return MARGIN.top + (1 - (value - low) / (high - low)) * (HEIGHT - MARGIN.top - MARGIN.bottom);
  }

  protected readonly lines = computed<Line[]>(() => {
    this.width();
    return this.series().map(({ key, label, color, read }) => {
      let path = '';
      let previous: number | null = null;
      let end: Line['end'] = null;
      for (const p of this.best()) {
        const value = read(p)?.value;
        if (value == null) {
          previous = null;
          continue;
        }
        const [x, y] = [this.x(p.t), this.y(value)];
        path += `${previous === null || p.t - previous > GAP_MS ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
        previous = p.t;
        end = { x, y, value };
      }
      return { key, label, color, path, end };
    }).filter((line) => line.path);
  });

  /** Where zero is on the spread chart (null on the prices chart). */
  protected readonly zeroY = computed(() => (this.mode() === 'spread' ? this.y(0) : null));

  protected readonly yTicks = computed(() => {
    const [low, high] = this.yDomain();
    return [0.15, 0.5, 0.85].map((f) => {
      const value = low + (high - low) * f;
      return { value, y: this.y(value) };
    });
  });

  protected readonly xTicks = computed(() => {
    this.width();
    const step = 15 * 60_000;
    const start = this.now() - HISTORY_MS;
    const ticks = [];
    for (let t = Math.ceil(start / step) * step; t <= this.now(); t += step) {
      ticks.push({ t, x: this.x(t) });
    }
    return ticks;
  });

  protected hover(event: PointerEvent): void {
    const svg = event.currentTarget as SVGSVGElement;
    const box = svg.getBoundingClientRect();
    const px = ((event.clientX - box.left) / box.width) * this.width();
    const points = this.best();
    if (!points.length || px < MARGIN.left || px > this.width() - MARGIN.right) {
      this.hovered.set(null);
      return;
    }
    const t = this.now() - HISTORY_MS + ((px - MARGIN.left) / this.plotWidth()) * HISTORY_MS;
    const nearest = points.reduce((best, p) => (Math.abs(p.t - t) < Math.abs(best.t - t) ? p : best));
    const x = this.x(nearest.t);
    const rows = this.series().flatMap(({ key, label, color, read }) => {
      const found = read(nearest);
      return found ? [{ key, label, color, venue: found.venue, value: found.value, y: this.y(found.value) }] : [];
    }).sort((a, b) => b.value - a.value);
    const tipWidth = 190;
    const tipLeft = x + tipWidth + 16 > this.width() ? x - tipWidth - 10 : x + 10;
    this.hovered.set({ x, t: nearest.t, tipLeft, rows });
  }

  ngAfterViewInit(): void {
    const element = this.box().nativeElement;
    this.width.set(element.clientWidth || 600);
    if (typeof ResizeObserver !== 'undefined') {  // absent where the page is rendered without a browser (tests)
      this.resize = new ResizeObserver(() => this.width.set(element.clientWidth || 600));
      this.resize.observe(element);
    }
    this.tick = setInterval(() => this.now.set(Date.now()), 5000);
  }

  ngOnDestroy(): void {
    this.resize?.disconnect();
    clearInterval(this.tick);
  }
}
