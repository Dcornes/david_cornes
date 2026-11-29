import { DatePipe } from '@angular/common';
import { AfterViewInit, Component, computed, ElementRef, input, OnDestroy, signal, viewChild } from '@angular/core';
import { HISTORY_MS, HistoryPoint } from './market-stream';

const HEIGHT = 190;
const MARGIN = { top: 10, right: 72, bottom: 24, left: 58 };
const GAP_MS = 60_000; // points further apart than this weren't streaming in between: the line breaks
const LABEL_GAP = 13; // minimum px between end labels

type Side = 'bid' | 'ask';
// Two series as solid lines: the best bid in blue and the best ask in red (from the chart palette),
// each also named at its line's end.
const SERIES: { side: Side; label: string; color: string }[] = [
  { side: 'bid', label: 'Best bid', color: '#2a78d6' },
  { side: 'ask', label: 'Best ask', color: '#e34948' },
];

/** One moment's best bid and ask across exchanges, and where each was. */
interface Best {
  t: number;
  bid: { value: number; venue: string } | null;
  ask: { value: number; venue: string } | null;
}

interface Line {
  side: Side;
  label: string;
  color: string;
  path: string;
  end: { x: number; y: number; value: number } | null;
}

/**
 * The past hour of a symbol's best bid and best ask across exchanges (a blue and a red line),
 * moving with time. Where the bid line rises above the ask line, the market was crossed. Hover for
 * both prices at that moment and the exchanges they were on. Drawn as SVG, sized to its container.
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

    .line {
      fill: none;
      stroke-width: 2;
      stroke-linejoin: round;
      stroke-linecap: round;
    }

    .end-label {
      fill: var(--text);
      font-weight: 600;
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

    .empty {
      display: grid;
      place-items: center;
      color: var(--muted);
      font-size: 0.8125rem;
    }
  `,
  template: `
    <div class="head">
      <span class="title">{{ title() }}</span>
      @for (series of series; track series.side) {
        <span class="key">
          <span class="swatch" [style.background]="series.color" [style.color]="series.color"></span>
          {{ series.label }}
        </span>
      }
    </div>
    <div #box>
      @if (lines().length) {
        <svg [attr.viewBox]="'0 0 ' + width() + ' ' + height" [attr.height]="height" role="img"
          [attr.aria-label]="title() + ': best bid and best ask across exchanges over the past hour'"
          (pointermove)="hover($event)" (pointerleave)="hovered.set(null)">
          <g class="axis">
            @for (tick of yTicks(); track tick.value) {
              <line class="grid" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="tick.y" [attr.y2]="tick.y" />
              <text [attr.x]="margin.left - 6" [attr.y]="tick.y" text-anchor="end" dominant-baseline="middle">{{ format()(tick.value) }}</text>
            }
            @for (tick of xTicks(); track tick.t) {
              <text [attr.x]="tick.x" [attr.y]="height - 6" text-anchor="middle">{{ tick.t | date: 'HH:mm' }}</text>
            }
          </g>
          @for (line of lines(); track line.side) {
            <path class="line" [attr.d]="line.path" [attr.stroke]="line.color" />
          }
          @for (label of endLabels(); track label.label) {
            <text class="end-label" [attr.x]="width() - margin.right + 6" [attr.y]="label.y" dominant-baseline="middle">{{ label.label }}</text>
          }
          @if (hovered(); as h) {
            <line class="crosshair" [attr.x1]="h.x" [attr.x2]="h.x" [attr.y1]="margin.top" [attr.y2]="height - margin.bottom" />
            @for (row of h.rows; track row.side) {
              <circle class="dot" [attr.cx]="h.x" [attr.cy]="row.y" r="4" [attr.fill]="row.color" />
            }
          }
          <!-- Hover target: the whole plot, bigger than the lines. -->
          <rect [attr.x]="margin.left" [attr.y]="0" [attr.width]="plotWidth()" [attr.height]="height" fill="transparent" />
        </svg>
        @if (hovered(); as h) {
          <div class="tooltip" [style.left.px]="h.tipLeft" [style.top.px]="margin.top + 22">
            <div class="time">{{ h.t | date: 'HH:mm:ss' }}</div>
            @for (row of h.rows; track row.side) {
              <div class="row">
                <span class="swatch" [style.background]="row.color" [style.color]="row.color"></span>
                {{ row.label }} <span class="venue">{{ row.venue }}</span><span>{{ format()(row.value) }}</span>
              </div>
            }
          </div>
        }
      } @else {
        <div class="empty" [style.height.px]="height">Waiting for prices…</div>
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

  protected readonly height = HEIGHT;
  protected readonly margin = MARGIN;
  private readonly box = viewChild.required<ElementRef<HTMLDivElement>>('box');
  protected readonly width = signal(600);
  private readonly now = signal(Date.now()); // moves the window along even when prices are still
  protected readonly hovered = signal<{
    x: number;
    t: number;
    tipLeft: number;
    rows: { side: Side; label: string; venue: string; color: string; value: number; y: number }[];
  } | null>(null);
  private resize?: ResizeObserver;
  private tick?: ReturnType<typeof setInterval>;

  protected readonly plotWidth = computed(() => Math.max(10, this.width() - MARGIN.left - MARGIN.right));

  protected readonly series = SERIES;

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
    const values = this.best().flatMap((p) => [p.bid?.value, p.ask?.value]).filter((v): v is number => v != null);
    if (!values.length) {
      return [0, 1];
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
    return SERIES.map(({ side, label, color }) => {
      let path = '';
      let previous: number | null = null;
      let end: Line['end'] = null;
      for (const p of this.best()) {
        const value = p[side]?.value;
        if (value == null) {
          previous = null;
          continue;
        }
        const [x, y] = [this.x(p.t), this.y(value)];
        path += `${previous === null || p.t - previous > GAP_MS ? 'M' : 'L'}${x.toFixed(1)},${y.toFixed(1)}`;
        previous = p.t;
        end = { x, y, value };
      }
      return { side, label, color, path, end };
    }).filter((line) => line.path);
  });

  /** Names at the right end of each line, nudged apart so they don't overlap. */
  protected readonly endLabels = computed(() => {
    const labels = this.lines()
      .filter((l) => l.end)
      .map((l) => ({ label: l.label, y: l.end!.y }))
      .sort((a, b) => a.y - b.y);
    for (let i = 1; i < labels.length; i++) {
      labels[i].y = Math.max(labels[i].y, labels[i - 1].y + LABEL_GAP);
    }
    return labels;
  });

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
    const rows = SERIES.flatMap(({ side, label, color }) => {
      const best = nearest[side];
      return best ? [{ side, label, color, venue: best.venue, value: best.value, y: this.y(best.value) }] : [];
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
