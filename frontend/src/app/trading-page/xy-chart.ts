import { Component, computed, input, signal } from '@angular/core';

/** A point to plot: where, its colour, and what its tooltip says. */
export interface XYPoint {
  x: number;
  y: number;
  color: string;
  tip: string;
}

export interface LegendItem {
  label: string;
  color: string;
}

const W = 640;
const H = 240;
const PAD = { left: 56, right: 14, top: 12, bottom: 34 };

/** About `count` round tick values covering low to high. */
export function niceTicks(low: number, high: number, count = 5): number[] {
  if (!Number.isFinite(low) || !Number.isFinite(high)) {
    return [];
  }
  if (low === high) {
    return [low];
  }
  const raw = (high - low) / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * power).find((s) => s >= raw) ?? power * 10;
  const decimals = Math.max(0, 1 - Math.floor(Math.log10(step))); // enough for 2.5 × a power of ten
  const ticks: number[] = [];
  for (let i = Math.ceil(low / step - 1e-9); i * step <= high + step * 1e-9; i++) {
    ticks.push(Number((i * step).toFixed(decimals)) + 0); // rounded: no 0.6000000001; + 0: no −0
  }
  return ticks;
}

/** Powers of ten covering low to high (both above zero). */
export function logTicks(low: number, high: number): number[] {
  const ticks: number[] = [];
  for (let p = Math.floor(Math.log10(low)); p <= Math.ceil(Math.log10(high)); p++) {
    ticks.push(10 ** p);
  }
  return ticks;
}

/**
 * A small chart of points (a scatter), or a line through them: one x axis, one y axis (a line at
 * zero when it's in range), gridlines, a legend for two or more colours, and a tooltip on hover.
 * The x axis can be logarithmic (time to fill, latency).
 */
@Component({
  selector: 'app-xy-chart',
  template: `
    <div class="xy">
      @if (legend().length > 1) {
        <ul class="legend">
          @for (l of legend(); track l.label) {
            <li><i [style.background]="l.color"></i>{{ l.label }}</li>
          }
        </ul>
      }
      @if (points().length) {
        <svg [attr.viewBox]="'0 0 ' + w + ' ' + h" role="img" [attr.aria-label]="label()" (mouseleave)="hover.set(null); cross.set(null)"
             (mousemove)="crosshair() && track($event)">
          @for (t of geometry().yTicks; track t.value) {
            <line class="grid" [attr.x1]="pad.left" [attr.x2]="w - pad.right" [attr.y1]="t.at" [attr.y2]="t.at" />
            <text class="tick" [attr.x]="pad.left - 6" [attr.y]="t.at + 3" text-anchor="end">{{ yFormat()(t.value) }}</text>
          }
          @for (t of geometry().xTicks; track t.value) {
            <text class="tick" [attr.x]="t.at" [attr.y]="h - pad.bottom + 14" text-anchor="middle">{{ xFormat()(t.value) }}</text>
          }
          @if (geometry().zero != null) {
            <line class="zero" [attr.x1]="pad.left" [attr.x2]="w - pad.right" [attr.y1]="geometry().zero" [attr.y2]="geometry().zero" />
          }
          <line class="axis" [attr.x1]="pad.left" [attr.x2]="w - pad.right" [attr.y1]="h - pad.bottom" [attr.y2]="h - pad.bottom" />
          <text class="title" [attr.x]="(pad.left + w - pad.right) / 2" [attr.y]="h - 4" text-anchor="middle">{{ xLabel() }}</text>
          <text class="title" [attr.transform]="'translate(12 ' + (pad.top + (h - pad.top - pad.bottom) / 2) + ') rotate(-90)'" text-anchor="middle">{{ yLabel() }}</text>
          @if (line()) {
            <path class="line" [attr.d]="geometry().path" [attr.stroke]="lineColor()" />
          }
          @for (p of geometry().dots; track $index) {
            <circle class="dot" [attr.cx]="p.cx" [attr.cy]="p.cy" r="4" [attr.fill]="p.color" />
            <circle class="hit" [attr.cx]="p.cx" [attr.cy]="p.cy" r="9" (mouseenter)="hover.set(p)" />
          }
          @if (cross(); as c) {
            <line class="cross" [attr.x1]="c.x" [attr.x2]="c.x" [attr.y1]="pad.top" [attr.y2]="h - pad.bottom" />
            <rect class="cross-tag" [attr.x]="c.x - 34" [attr.y]="h - pad.bottom + 3" width="68" height="15" rx="3" />
            <text class="cross-text" [attr.x]="c.x" [attr.y]="h - pad.bottom + 14" text-anchor="middle">{{ crossFormat()(c.value) }}</text>
          }
          @if (hover(); as p) {
            <circle class="ring" [attr.cx]="p.cx" [attr.cy]="p.cy" r="6" />
          }
        </svg>
        @if (hover(); as p) {
          <div class="tip" [style.left.%]="(p.cx / w) * 100" [style.top.%]="(p.cy / h) * 100" [class.flip]="p.cx > w * 0.6">{{ p.tip }}</div>
        }
      } @else {
        <p class="muted empty">{{ empty() }}</p>
      }
    </div>
  `,
  styles: `
    .xy { position: relative; }
    svg { display: block; width: 100%; height: auto; overflow: visible; }
    .grid { stroke: var(--line); stroke-width: 1; }
    .axis { stroke: var(--muted); stroke-width: 1; }
    .zero { stroke: var(--muted); stroke-width: 1; stroke-dasharray: 3 3; }
    .tick { fill: var(--muted); font-size: 10px; font-variant-numeric: tabular-nums; }
    .title { fill: var(--muted); font-size: 10px; font-weight: 600; }
    .line { fill: none; stroke-width: 2; stroke-linejoin: round; }
    .dot { stroke: var(--surface); stroke-width: 2; pointer-events: none; }
    .hit { fill: transparent; cursor: crosshair; }
    .cross { stroke: var(--text); stroke-width: 1; stroke-dasharray: 3 3; opacity: 0.6; pointer-events: none; }
    .cross-tag { fill: var(--text); pointer-events: none; }
    .cross-text { fill: var(--bg); font-size: 10px; font-weight: 600; font-variant-numeric: tabular-nums; pointer-events: none; }
    .ring { fill: none; stroke: var(--text); stroke-width: 1.5; pointer-events: none; }
    .tip { position: absolute; z-index: 2; transform: translate(10px, -50%); max-width: 16rem; padding: 0.3rem 0.5rem; border: 1px solid var(--line);
           border-radius: 4px; background: var(--bg); color: var(--text); font-size: 0.7rem; white-space: pre-line; pointer-events: none;
           box-shadow: 0 2px 6px color-mix(in srgb, var(--text) 15%, transparent); }
    .tip.flip { transform: translate(calc(-100% - 10px), -50%); }
    .legend { display: flex; flex-wrap: wrap; gap: 0.25rem 0.9rem; margin: 0 0 0.35rem; padding: 0; list-style: none; font-size: 0.7rem; color: var(--muted); }
    .legend i { display: inline-block; width: 0.6rem; height: 0.6rem; margin-right: 0.3rem; border-radius: 50%; vertical-align: -0.05rem; }
    .empty { margin: 0; font-size: 0.75rem; }
  `,
})
export class XYChart {
  readonly points = input<XYPoint[]>([]);
  readonly legend = input<LegendItem[]>([]);
  readonly label = input('');
  readonly xLabel = input('');
  readonly yLabel = input('');
  readonly xLog = input(false);
  /** Draw a line through the points (in x order), as well as the points. */
  readonly line = input(false);
  readonly lineColor = input('var(--accent)');
  readonly xFormat = input<(v: number) => string>((v) => `${v}`);
  readonly yFormat = input<(v: number) => string>((v) => `${v}`);
  readonly empty = input('Nothing to show yet.');
  /** On hover, a vertical line at the pointer with its x (in crossFormat) on the axis, and the
   * tooltip of the last point at or before it (a running total: its value then). Linear x only. */
  readonly crosshair = input(false);
  readonly crossFormat = input<(v: number) => string>((v) => `${v}`);

  protected readonly w = W;
  protected readonly h = H;
  protected readonly pad = PAD;
  protected readonly hover = signal<{ cx: number; cy: number; tip: string } | null>(null);

  protected readonly cross = signal<{ x: number; value: number } | null>(null);

  /** Follow the pointer: the crosshair at it, clamped to the plot, and the point it's on or past. */
  protected track(event: MouseEvent): void {
    const svg = event.currentTarget as SVGSVGElement;
    const box = svg.getBoundingClientRect();
    if (!box.width || this.xLog()) {
      return;
    }
    const { dots, x0, x1 } = this.geometry();
    const x = Math.min(W - PAD.right, Math.max(PAD.left, ((event.clientX - box.left) / box.width) * W));
    this.cross.set({ x, value: x0 + ((x - PAD.left) / (W - PAD.left - PAD.right)) * (x1 - x0) });
    const before = dots.filter((d) => d.cx <= x + 0.5);
    const near = before.length ? before.reduce((a, b) => (b.cx >= a.cx ? b : a)) : null;
    this.hover.set(near);
  }

  protected readonly geometry = computed(() => {
    const log = this.xLog();
    const points = this.points().filter((p) => Number.isFinite(p.y) && Number.isFinite(p.x) && (!log || p.x > 0));
    const xs = points.map((p) => p.x);
    const ys = points.map((p) => p.y);
    let [x0, x1] = [Math.min(...xs), Math.max(...xs)];
    let [y0, y1] = [Math.min(0, ...ys), Math.max(0, ...ys)];
    if (y0 === y1) {
      [y0, y1] = [y0 - 1, y1 + 1];
    }
    const yTickValues = niceTicks(y0, y1);
    y0 = Math.min(y0, yTickValues[0] ?? y0);
    y1 = Math.max(y1, yTickValues[yTickValues.length - 1] ?? y1);
    let xTickValues: number[];
    if (log) {
      xTickValues = logTicks(x0, x1);
      [x0, x1] = [xTickValues[0], xTickValues[xTickValues.length - 1]];
      if (x0 === x1) {
        x1 = x0 * 10;
      }
    } else {
      if (x0 === x1) {
        [x0, x1] = [x0 - 1, x1 + 1];
      }
      xTickValues = niceTicks(x0, x1, 5).filter((t) => t >= x0 && t <= x1);
    }
    const fx = (x: number) => (log ? (Math.log10(x) - Math.log10(x0)) / (Math.log10(x1) - Math.log10(x0)) : (x - x0) / (x1 - x0));
    const sx = (x: number) => PAD.left + fx(x) * (W - PAD.left - PAD.right);
    const sy = (y: number) => PAD.top + (1 - (y - y0) / (y1 - y0)) * (H - PAD.top - PAD.bottom);
    const dots = points.map((p) => ({ cx: sx(p.x), cy: sy(p.y), color: p.color, tip: p.tip }));
    const ordered = [...dots].sort((a, b) => a.cx - b.cx);
    return {
      dots,
      x0,
      x1,
      path: ordered.map((d, i) => `${i ? 'L' : 'M'}${d.cx.toFixed(1)},${d.cy.toFixed(1)}`).join(''),
      xTicks: xTickValues.map((value) => ({ value, at: sx(value) })),
      yTicks: yTickValues.map((value) => ({ value, at: sy(value) })),
      zero: y0 < 0 && y1 > 0 ? sy(0) : null,
    };
  });
}
