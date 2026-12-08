import { DatePipe, DecimalPipe } from '@angular/common';
import { AfterViewInit, Component, computed, ElementRef, input, OnDestroy, output, signal, viewChild } from '@angular/core';
import { Candle, candlesOf, PricePoint } from './trading-stats';

const MARGIN = { top: 8, right: 52, bottom: 22, left: 8 };
const GAP_MS = 10 * 60_000; // points further apart than this weren't collected in between: the line breaks
const MINUTE = 60_000;
const RANGES = [
  { label: '1h', ms: 60 * MINUTE },
  { label: '6h', ms: 6 * 60 * MINUTE },
  { label: '1d', ms: 24 * 60 * MINUTE },
  { label: '2d', ms: 48 * 60 * MINUTE },
];
const PERIODS = [
  { label: '1m', ms: MINUTE },
  { label: '5m', ms: 5 * MINUTE },
  { label: '15m', ms: 15 * MINUTE },
  { label: '1h', ms: 60 * MINUTE },
];
const MIN_SPAN = 5 * MINUTE;
const MAX_SPAN = 48 * 60 * MINUTE;
const ZOOM_STEP = 1.25;

/** A line drawn in line mode. */
export interface LineSeries {
  key: string;
  label: string;
  color: string;
  dash?: string;
  read: (p: PricePoint) => number | null | undefined;
}

/** A series drawn as candlesticks in candle mode (several share each period's slot). */
export interface CandleSeries {
  key: string;
  label: string;
  up: string;
  down: string;
  read: (p: PricePoint) => number | null | undefined;
}

/** A working order, drawn as a line at its limit that can be dragged to move it. */
export interface ChartOrder {
  id: number;
  side: 'buy' | 'sell';
  price: number; // dollars, in the chart's terms
  left: number;
  note?: string; // e.g. fees and P/L if it fills
}

/** A level marked across the chart, e.g. where the book breaks even after fees. */
export interface ChartLevel {
  value: number;
  label: string;
  color: string;
}

/**
 * Prices over time (the past two days, then live), as lines or candlesticks. Range buttons pick
 * how much to show; the mouse wheel (or + and −) zooms in and out around the pointer, dragging the
 * plot pans back in time, and Reset goes back to the latest. Working orders are lines at their
 * limits: drag one to move it, × to cancel it. Hover for the values. Fills its container.
 */
@Component({
  selector: 'app-time-chart',
  imports: [DatePipe, DecimalPipe],
  template: `
    <figure>
      <figcaption>
        <select class="pick" aria-label="Chart type" [value]="mode()" (change)="mode.set($any($event.target).value)">
          <option value="line" [selected]="mode() === 'line'">Line</option>
          <option value="candles" [selected]="mode() === 'candles'">Candles</option>
        </select>
        @if (mode() === 'candles') {
          <select class="pick" aria-label="Candle length" (change)="period.set(periods[$any($event.target).selectedIndex])">
            @for (p of periods; track p.label) {
              <option [selected]="period() === p">{{ p.label }} candles</option>
            }
          </select>
        }
        <span class="buttons" role="group" aria-label="Time range">
          @for (r of ranges; track r.label) {
            <button type="button" [attr.aria-pressed]="span() === r.ms && offset() === 0" (click)="setRange(r.ms)">{{ r.label }}</button>
          }
        </span>
        <span class="buttons" role="group" aria-label="Zoom">
          <button type="button" aria-label="Zoom in" (click)="zoom(1 / zoomStep)">+</button>
          <button type="button" aria-label="Zoom out" (click)="zoom(zoomStep)">−</button>
          @if (offset() !== 0 || !isRange()) {
            <button type="button" (click)="setRange(rangeMs())">Reset</button>
          }
        </span>
        <span class="legend">
          @if (mode() === 'line') {
            @for (l of lines(); track l.key) {
              <span><i [style.background]="l.color" [class.dashed]="!!l.dash"></i>{{ l.label }}</span>
            }
          } @else {
            @for (c of candleSeries(); track c.key) {
              <span><i [style.background]="c.up"></i>{{ c.label }}</span>
            }
          }
        </span>
        <span class="values">
          @if (hovered(); as h) {
            {{ h.t | date: 'MMM d, HH:mm' }} · {{ h.text }}
          }
        </span>
      </figcaption>
      <div class="plot" #plot>
        @if (shown().length > 1) {
          <svg [attr.width]="width()" [attr.height]="height()" role="img" [attr.aria-label]="label()"
               (mousemove)="hover($event)" (mouseleave)="hoverAt.set(null)" (wheel)="wheel($event)"
               (pointerdown)="startPan($event)" (dblclick)="setRange(rangeMs())">
            @for (tick of ticks(); track tick.value) {
              <line class="grid" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="tick.y" [attr.y2]="tick.y" />
              <text class="axis" [attr.x]="width() - margin.right + 6" [attr.y]="tick.y + 4">{{ cents(tick.value) }}</text>
            }
            @if (zero() && zeroY() != null) {
              <line class="zero" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="zeroY()" [attr.y2]="zeroY()" />
            }
            @for (label of timeLabels(); track label.t) {
              <text class="axis" text-anchor="middle" [attr.x]="label.x" [attr.y]="height() - 6">{{ label.t | date: label.format }}</text>
            }
            @if (mode() === 'line') {
              @for (path of paths(); track path.key) {
                <path [attr.d]="path.d" [attr.stroke]="path.color" [attr.stroke-dasharray]="path.dash" fill="none" stroke-width="1.5" stroke-linejoin="round" />
              }
            } @else {
              @for (c of bodies(); track c.key) {
                <line [attr.x1]="c.x" [attr.x2]="c.x" [attr.y1]="c.high" [attr.y2]="c.low" [attr.stroke]="c.color" stroke-width="1" />
                <rect [attr.x]="c.x - c.w / 2" [attr.y]="c.top" [attr.width]="c.w" [attr.height]="c.size" [attr.fill]="c.color" rx="1" />
              }
            }
            @for (l of levelLines(); track l.label) {
              <line class="level" [attr.x1]="margin.left" [attr.x2]="width() - margin.right" [attr.y1]="l.y" [attr.y2]="l.y" [attr.stroke]="l.color" />
              <text class="level-label" [attr.x]="width() - margin.right - 4" [attr.y]="l.y - 3" text-anchor="end" [attr.fill]="l.color">{{ l.label }}</text>
            }
            @if (hovered(); as h) {
              <line class="cross" [attr.x1]="h.x" [attr.x2]="h.x" [attr.y1]="margin.top" [attr.y2]="height() - margin.bottom" />
            }
          </svg>
          @for (o of orderLines(); track o.id) {
            <div class="order-line" [class]="o.side" [class.moving]="o.moving" [style.top.px]="o.y" [style.right.px]="margin.right">
              <span class="order-tag" (pointerdown)="startDrag($event, o.id, o.price)"
                    [title]="(o.note ? o.note + '. ' : '') + 'Drag to move this ' + o.side + ' order (' + o.left + ' left).'">
                {{ o.side === 'buy' ? 'B' : 'S' }} {{ o.left | number: '1.0-0' }} @ {{ cents(o.price) }}
                @if (o.note && o.roomy) {
                  <span class="order-note">{{ o.note }}</span>
                }
              </span>
              <button type="button" class="order-cancel" [attr.aria-label]="'Cancel order ' + o.id" (click)="cancel.emit(o.id)">×</button>
            </div>
          }
        } @else {
          <p class="empty muted">{{ emptyText() }}</p>
        }
      </div>
    </figure>
  `,
  styleUrl: './chart-cell.css',
  styles: `
    .plot { position: relative; touch-action: none; }
    .pick {
      padding: 0.1rem 0.4rem;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
      font-size: 0.75rem;
      font-weight: 600;
      cursor: pointer;
    }
    .pick:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
    svg { cursor: grab; }
    svg:active { cursor: grabbing; }
    .legend i.dashed { background: repeating-linear-gradient(90deg, currentColor 0 3px, transparent 3px 5px) !important; }
    .level { stroke-width: 1.5; stroke-dasharray: 6 3; }
    .level-label { font-size: 10px; font-weight: 700; }
    .order-line {
      position: absolute;
      left: 8px;
      height: 0;
      border-top: 1.5px dashed;
      pointer-events: none;
    }
    .order-line.buy { border-color: var(--bid-edge); }
    .order-line.sell { border-color: var(--sell); }
    .order-line.moving { border-top-style: solid; }
    .order-tag, .order-cancel { pointer-events: auto; }
    .order-tag {
      position: absolute;
      left: 0;
      top: -0.6rem;
      display: inline-flex;
      gap: 0.4rem;
      align-items: center;
      padding: 0 0.35rem;
      border-radius: 3px;
      color: #fff;
      font-size: 0.6875rem;
      font-weight: 700;
      line-height: 1.1rem;
      white-space: nowrap;
      cursor: ns-resize;
      user-select: none;
    }
    .order-line.buy .order-tag, .order-line.buy .order-cancel { background: var(--bid); color: var(--on-bid); box-shadow: 0 0 0 1px var(--bid-edge); }
    .order-line.sell .order-tag, .order-line.sell .order-cancel { background: var(--sell); color: var(--on-sell); }
    .order-note { font-weight: 500; opacity: 0.9; }
    .order-cancel {
      position: absolute;
      right: 0;
      top: -0.55rem;
      width: 1.1rem;
      height: 1.1rem;
      padding: 0;
      border: 0;
      border-radius: 3px;
      color: #fff;
      font: inherit;
      font-size: 0.8rem;
      line-height: 1;
      cursor: pointer;
    }
  `,
})
export class TimeChart implements AfterViewInit, OnDestroy {
  readonly points = input.required<PricePoint[]>();
  readonly lines = input.required<LineSeries[]>();
  readonly candleSeries = input.required<CandleSeries[]>();
  readonly label = input('Prices over time');
  /** Prices in signed cents (+3¢), with zero marked. */
  readonly zero = input(false);
  readonly orders = input<ChartOrder[]>([]);
  readonly levels = input<ChartLevel[]>([]);
  readonly emptyText = input('Loading prices…');
  readonly initialMode = input<'line' | 'candles'>('line');
  /** An order was dragged to a new limit (dollars, to the tenth of a cent). */
  readonly move = output<{ id: number; price: number }>();
  readonly cancel = output<number>();

  protected readonly ranges = RANGES;
  protected readonly periods = PERIODS;
  protected readonly margin = MARGIN;
  protected readonly zoomStep = ZOOM_STEP;
  protected readonly mode = signal<'line' | 'candles'>('line');
  protected readonly period = signal(PERIODS[1]);
  /** How much time is shown (ms), and how far back from the latest point its end is (ms). */
  protected readonly span = signal(RANGES[3].ms);
  protected readonly offset = signal(0);
  protected readonly rangeMs = signal(RANGES[3].ms); // the last range button pressed
  protected readonly isRange = computed(() => RANGES.some((r) => r.ms === this.span()));
  protected readonly width = signal(600);
  protected readonly height = signal(200);
  protected readonly hoverAt = signal<number | null>(null);
  /** An order being dragged, and where to. */
  private readonly dragging = signal<{ id: number; price: number } | null>(null);
  private readonly plot = viewChild.required<ElementRef<HTMLElement>>('plot');
  private observer?: ResizeObserver;
  private modeSet = false;

  private readonly latest = computed(() => this.points().at(-1)?.[0] ?? 0);

  private readonly window = computed(() => {
    const end = this.latest() - this.offset();
    return { start: end - this.span(), end };
  });

  protected readonly shown = computed(() => {
    const { start, end } = this.window();
    return this.points().filter((p) => p[0] >= start && p[0] <= end);
  });

  private readonly candles = computed(() =>
    this.candleSeries().map((series) => ({ series, candles: candlesOf(this.shown(), this.period().ms, series.read) })),
  );

  private readonly yRange = computed(() => {
    let values: number[];
    if (this.mode() === 'line') {
      values = this.shown().flatMap((p) => this.lines().map((l) => l.read(p))).filter((v): v is number => v != null);
    } else {
      values = this.candles().flatMap((c) => c.candles.flatMap((k) => [k.low, k.high]));
    }
    values.push(...this.orders().map((o) => this.dragging()?.id === o.id ? this.dragging()!.price : o.price));
    values.push(...this.levels().map((l) => l.value));
    if (this.zero()) {
      values.push(0);
    }
    if (!values.length) {
      return { low: 0, high: 1 };
    }
    const low = Math.min(...values);
    const high = Math.max(...values);
    const pad = Math.max(high - low, 0.02) * 0.08;
    return { low: low - pad, high: high + pad };
  });

  private plotWidth(): number {
    return this.width() - MARGIN.left - MARGIN.right;
  }

  private x(t: number): number {
    const { start, end } = this.window();
    return MARGIN.left + ((t - start) / Math.max(end - start, 1)) * this.plotWidth();
  }

  private timeAt(px: number): number {
    const { start, end } = this.window();
    return start + ((px - MARGIN.left) / this.plotWidth()) * (end - start);
  }

  private y(value: number): number {
    const { low, high } = this.yRange();
    return MARGIN.top + ((high - value) / (high - low)) * (this.height() - MARGIN.top - MARGIN.bottom);
  }

  private valueAt(py: number): number {
    const { low, high } = this.yRange();
    return high - ((py - MARGIN.top) / (this.height() - MARGIN.top - MARGIN.bottom)) * (high - low);
  }

  protected readonly paths = computed(() =>
    this.lines().map((line) => {
      let d = '';
      let last: number | null = null;
      for (const p of this.shown()) {
        const value = line.read(p);
        if (value == null) {
          last = null;
          continue;
        }
        const move = last == null || p[0] - last > GAP_MS;
        d += `${move ? 'M' : 'L'}${this.x(p[0]).toFixed(1)},${this.y(value).toFixed(1)}`;
        last = p[0];
      }
      return { key: line.key, color: line.color, dash: line.dash ?? null, d };
    }),
  );

  protected readonly bodies = computed(() => {
    const groups = this.candles();
    const slot = (this.period().ms / Math.max(this.span(), 1)) * this.plotWidth();
    const each = Math.max(1, Math.min(12, (slot * 0.8) / Math.max(groups.length, 1)));
    return groups.flatMap(({ series, candles }, gi) =>
      candles.map((c: Candle) => {
        const top = this.y(Math.max(c.open, c.close));
        const x = this.x(c.t + this.period().ms / 2) + (gi - (groups.length - 1) / 2) * (each + 1);
        return {
          key: `${series.key}-${c.t}`,
          x,
          w: each,
          high: this.y(c.high),
          low: this.y(c.low),
          top,
          size: Math.max(1, this.y(Math.min(c.open, c.close)) - top),
          color: c.close >= c.open ? series.up : series.down,
        };
      }),
    );
  });

  protected readonly ticks = computed(() => {
    const { low, high } = this.yRange();
    const rows = Math.max(2, Math.floor(this.height() / 45));
    const step = [0.001, 0.002, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2].find((s) => (high - low) / s <= rows) ?? 0.25;
    const ticks = [];
    for (let v = Math.ceil(low / step) * step; v <= high; v += step) {
      const value = Math.round(v * 1e6) / 1e6;
      ticks.push({ value, y: this.y(value) });
    }
    return ticks;
  });

  protected readonly zeroY = computed(() => {
    const { low, high } = this.yRange();
    return low < 0 && high > 0 ? this.y(0) : null;
  });

  /** Times about every 90 px, on round minutes or hours. */
  protected readonly timeLabels = computed(() => {
    const { start, end } = this.window();
    const count = Math.max(2, Math.floor(this.plotWidth() / 90));
    const steps = [1, 2, 5, 10, 15, 30, 60, 120, 180, 360, 720, 1440].map((m) => m * MINUTE);
    const step = steps.find((s) => (end - start) / s <= count) ?? steps.at(-1)!;
    const offset = new Date().getTimezoneOffset() * MINUTE;
    const labels = [];
    for (let t = Math.ceil((start - offset) / step) * step + offset; t <= end; t += step) {
      const midnight = new Date(t).getHours() === 0 && new Date(t).getMinutes() === 0;
      labels.push({ t, x: this.x(t), format: midnight || step >= 1440 * MINUTE ? 'MMM d' : 'HH:mm' });
    }
    return labels.filter((l) => l.x > MARGIN.left + 15 && l.x < this.width() - MARGIN.right - 15);
  });

  protected readonly levelLines = computed(() => {
    const { low, high } = this.yRange();
    return this.levels().filter((l) => l.value > low && l.value < high).map((l) => ({ ...l, y: this.y(l.value) }));
  });

  /** Each order's line; its note (fees, P/L) only where there's room beside the next line. */
  protected readonly orderLines = computed(() => {
    const drag = this.dragging();
    const lines = this.orders().map((o) => {
      const price = drag?.id === o.id ? drag.price : o.price;
      return { ...o, price, y: this.y(price), moving: drag?.id === o.id, roomy: true };
    });
    const byY = [...lines].sort((a, b) => a.y - b.y);
    byY.forEach((line, i) => {
      const gap = Math.min(i > 0 ? line.y - byY[i - 1].y : Infinity, i < byY.length - 1 ? byY[i + 1].y - line.y : Infinity);
      line.roomy = gap >= 18 || line.moving;
    });
    return lines;
  });

  protected readonly hovered = computed(() => {
    const at = this.hoverAt();
    const shown = this.shown();
    if (at == null || !shown.length) {
      return null;
    }
    const t = this.timeAt(at);
    let best = shown[0];
    for (const p of shown) {
      if (Math.abs(p[0] - t) < Math.abs(best[0] - t)) {
        best = p;
      }
    }
    const text = this.lines().map((l) => `${l.label} ${this.cents(l.read(best))}`).join(' · ');
    return { t: best[0], x: this.x(best[0]), text };
  });

  protected cents(value: number | null | undefined): string {
    if (value == null) {
      return '–';
    }
    const cents = Math.round(value * 1000) / 10;
    return `${this.zero() && cents > 0 ? '+' : ''}${cents}¢`;
  }

  protected setRange(ms: number): void {
    this.rangeMs.set(ms);
    this.span.set(ms);
    this.offset.set(0);
  }

  /** Zoom by `factor` (below 1: in) around a time (default: the middle of what's shown). */
  protected zoom(factor: number, around?: number): void {
    const { start, end } = this.window();
    const at = around ?? (start + end) / 2;
    const span = Math.max(MIN_SPAN, Math.min(MAX_SPAN, this.span() * factor));
    const share = (at - start) / Math.max(end - start, 1);
    const newEnd = at + (1 - share) * span;
    this.span.set(span);
    this.offset.set(Math.max(0, this.latest() - newEnd));
  }

  protected wheel(event: WheelEvent): void {
    event.preventDefault();
    const box = (event.currentTarget as SVGElement).getBoundingClientRect();
    this.zoom(event.deltaY > 0 ? ZOOM_STEP : 1 / ZOOM_STEP, this.timeAt(event.clientX - box.left));
  }

  protected hover(event: MouseEvent): void {
    const box = (event.currentTarget as SVGElement).getBoundingClientRect();
    this.hoverAt.set(event.clientX - box.left);
  }

  /** Drag the plot sideways to look further back (or forward again). */
  protected startPan(event: PointerEvent): void {
    if (event.button !== 0) {
      return;
    }
    const startX = event.clientX;
    const startOffset = this.offset();
    const msPerPx = this.span() / this.plotWidth();
    this.follow(event, (e) => this.offset.set(Math.max(0, startOffset + (e.clientX - startX) * msPerPx)));
  }

  /** Drag an order's tag up or down; let go to move it there. */
  protected startDrag(event: PointerEvent, id: number, price: number): void {
    event.preventDefault();
    event.stopPropagation();
    const box = this.plot().nativeElement.getBoundingClientRect();
    this.dragging.set({ id, price });
    this.follow(
      event,
      (e) => this.dragging.set({ id, price: Math.round(this.valueAt(e.clientY - box.top) * 1000) / 1000 }),
      () => {
        const moved = this.dragging();
        this.dragging.set(null);
        if (moved && Math.abs(moved.price - price) >= 0.0005) {
          this.move.emit(moved);
        }
      },
    );
  }

  private follow(event: PointerEvent, move: (e: PointerEvent) => void, done?: () => void): void {
    const target = event.currentTarget as Element;
    try {
      target.setPointerCapture(event.pointerId);
    } catch {
      // not an active pointer
    }
    const up = () => {
      target.removeEventListener('pointermove', move as EventListener);
      target.removeEventListener('pointerup', up);
      target.removeEventListener('pointercancel', up);
      done?.();
    };
    target.addEventListener('pointermove', move as EventListener);
    target.addEventListener('pointerup', up);
    target.addEventListener('pointercancel', up);
  }

  ngAfterViewInit(): void {
    if (!this.modeSet) {
      this.mode.set(this.initialMode());
      this.modeSet = true;
    }
    const element = this.plot().nativeElement;
    const measure = () => {
      this.width.set(element.clientWidth || 600);
      this.height.set(Math.max(element.clientHeight, 120));
    };
    measure();
    this.observer = new ResizeObserver(measure);
    this.observer.observe(element);
  }

  ngOnDestroy(): void {
    this.observer?.disconnect();
  }
}
