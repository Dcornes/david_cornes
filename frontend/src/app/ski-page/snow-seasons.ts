import { DatePipe } from '@angular/common';
import { Component, computed, effect, ElementRef, input, OnDestroy, signal, viewChild } from '@angular/core';
import type { Hover, SceneInput } from './snow-seasons-scene';

export interface SnowSeason {
  season: number; // the year it starts in
  label: string; // "2024–25"
  station: string;
  elevation_ft: number | null;
  station_url: string;
  depths: (number | null)[]; // inches, one per day from the season's start
}

/** What /api/snow/seasons returns. */
export interface SnowSeasonsData {
  resort: string;
  season_start: string; // "10-01"
  seasons: SnowSeason[];
}

const WEEK = 7;
const MONTHS = ['Oct', 'Nov', 'Dec', 'Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun'];

/** Each season's weekly average depth (null for a week without readings). */
export function weeklyAverages(seasons: SnowSeason[]): (number | null)[][] {
  return seasons.map((s) => {
    const weeks: (number | null)[] = [];
    for (let i = 0; i < s.depths.length; i += WEEK) {
      const values = s.depths.slice(i, i + WEEK).filter((v): v is number => v !== null);
      weeks.push(values.length ? Math.round(values.reduce((a, b) => a + b, 0) / values.length) : null);
    }
    return weeks;
  });
}

/** The date (YYYY-MM-DD) of a day in a season. */
export function dayOf(season: SnowSeason, start: string, index: number): string {
  const [month, day] = start.split('-').map(Number);
  return new Date(Date.UTC(season.season, month - 1, day + index)).toISOString().slice(0, 10);
}

/** Each season's deepest reading and the first day it was reached (null without readings). */
export function peaks(data: SnowSeasonsData): { season: SnowSeason; inches: number; date: string }[] {
  return data.seasons.flatMap((season) => {
    const values = season.depths.map((v) => v ?? -1);
    const inches = Math.max(...values);
    return inches < 0 ? [] : [{ season, inches, date: dayOf(season, data.season_start, values.indexOf(inches)) }];
  });
}

/** Where each month starts, in weeks from the season's start. */
export function monthColumns(seasonYear: number, start: string): { index: number; label: string }[] {
  const [month, day] = start.split('-').map(Number);
  const begin = Date.UTC(seasonYear, month - 1, day);
  return MONTHS.map((label, i) => {
    const first = Date.UTC(seasonYear + (month - 1 + i >= 12 ? 1 : 0), (month - 1 + i) % 12, 1);
    return { index: Math.round((first - begin) / 86_400_000 / WEEK), label };
  });
}

function darkPage(): boolean {
  const bg = getComputedStyle(document.documentElement).getPropertyValue('--bg').trim();
  const hex = /^#([0-9a-f]{6})$/i.exec(bg);
  if (!hex) return false;
  const [r, g, b] = [0, 2, 4].map((i) => parseInt(hex[1].slice(i, i + 2), 16));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b < 100;
}

function webgl(): boolean {
  try {
    return !!document.createElement('canvas').getContext('webgl2');
  } catch {
    return false;
  }
}

/**
 * A resort's snow depth through each of the last 6 seasons, as 3D bars (one per week, seasons
 * front to back) that you can turn by dragging, with a table of each season's peak. From the
 * resort's SNOTEL station.
 */
@Component({
  imports: [DatePipe],
  selector: 'app-snow-seasons',
  styleUrl: './snow-seasons.css',
  template: `
    @if (data(); as d) {
      @if (d.seasons.length) {
        <section class="seasons" aria-labelledby="seasons-title">
          <h3 id="seasons-title">Snow depth, last {{ d.seasons.length }} seasons</h3>
          <p class="note muted">Weekly average, October to June. Drag to turn it; point at a bar for its numbers.</p>
          @if (threeD()) {
            <div class="chart">
              <div #host class="host" role="img" [attr.aria-label]="summary()"></div>
              @if (hover(); as h) {
                <div class="tooltip" [style.left.px]="h.x" [style.top.px]="h.y">
                  <strong>{{ h.inches }}″</strong> average
                  <span class="muted">{{ h.season }} · week of {{ h.week | date: 'MMM d' : 'UTC' }}</span>
                </div>
              }
            </div>
            <div class="legend" aria-hidden="true">
              <span>0″</span><span class="ramp" [style.background]="rampCss()"></span><span>{{ max() }}″</span>
            </div>
          }
          <details [open]="!threeD()">
            <summary>Each season's deepest day</summary>
            <table>
              <thead>
                <tr><th scope="col">Season</th><th scope="col">Deepest</th><th scope="col">On</th><th scope="col">Station</th></tr>
              </thead>
              <tbody>
                @for (p of peakRows(); track p.season.season) {
                  <tr>
                    <th scope="row">{{ p.season.label }}</th>
                    <td>{{ p.inches }}″</td>
                    <td>{{ p.date | date: 'MMM d, y' : 'UTC' }}</td>
                    <td>{{ p.season.station }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </details>
          <p class="credit">
            Snow depth from USDA NRCS SNOTEL:
            @for (s of stations(); track s.station; let last = $last) {
              <a [href]="s.station_url" target="_blank" rel="noopener">{{ s.station }}</a>{{ s.elevation_ft ? ' (' + s.elevation_ft.toLocaleString() + ' ft)' : '' }}{{ last ? '.' : ', ' }}
            }
          </p>
        </section>
      }
    } @else if (failed()) {
      <p class="note muted">The season history isn't available right now.</p>
    }
  `,
})
export class SnowSeasons implements OnDestroy {
  readonly resort = input.required<string>();
  protected readonly data = signal<SnowSeasonsData | null>(null);
  protected readonly failed = signal(false);
  protected readonly threeD = signal(webgl());
  protected readonly hover = signal<{ x: number; y: number; inches: number; season: string; week: string } | null>(null);
  private readonly host = viewChild<ElementRef<HTMLElement>>('host');
  private readonly dark = darkPage();
  private readonly ramp: [string, string] = this.dark ? ['#1f3b57', '#cfe6ff'] : ['#cfe3f5', '#163d73'];
  private scene: { dispose(): void } | null = null;

  protected readonly weeks = computed(() => weeklyAverages(this.data()?.seasons ?? []));
  protected readonly max = computed(() => Math.max(1, ...this.weeks().flat().map((v) => v ?? 0)));
  protected readonly peakRows = computed(() => {
    const d = this.data();
    return d ? peaks(d) : [];
  });
  protected readonly stations = computed(() => {
    const seen = new Map<string, SnowSeason>();
    for (const s of this.data()?.seasons ?? []) if (!seen.has(s.station)) seen.set(s.station, s);
    return [...seen.values()];
  });
  protected readonly summary = computed(() =>
    `3D bar chart of weekly snow depth. ${this.peakRows().map((p) => `${p.season.label} peaked at ${p.inches} inches`).join('; ')}.`,
  );
  protected rampCss(): string {
    return `linear-gradient(to right, ${this.ramp[0]}, ${this.ramp[1]})`;
  }

  constructor() {
    effect(() => void this.load(this.resort()));
    effect(() => {
      const host = this.host()?.nativeElement;
      const data = this.data();
      this.scene?.dispose();
      this.scene = null;
      if (host && data?.seasons.length) void this.draw(host, data);
    });
  }

  private async load(resort: string): Promise<void> {
    this.data.set(null);
    this.failed.set(false);
    try {
      const response = await fetch(`/api/snow/seasons?resort=${encodeURIComponent(resort)}`);
      if (response.status === 404) {
        return; // no SNOTEL station for this resort: nothing to show
      }
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data: SnowSeasonsData = await response.json();
      if (resort === this.resort()) {
        this.data.set(data);
      }
    } catch {
      this.failed.set(true);
    }
  }

  private async draw(host: HTMLElement, data: SnowSeasonsData): Promise<void> {
    const { createScene } = await import('./snow-seasons-scene');
    if (this.host()?.nativeElement !== host || this.data() !== data) return;
    const grid = this.weeks();
    const input: SceneInput = {
      grid,
      rowLabels: data.seasons.map((s) => s.label),
      colLabels: monthColumns(data.seasons[0].season, data.season_start),
      max: this.max(),
      ramp: this.ramp,
      highlight: this.dark ? '#f59e0b' : '#d97706',
      text: this.dark ? '#93a4ad' : '#5b6773',
      floor: this.dark ? '#1b2b33' : '#e9eef0',
      reducedMotion: matchMedia('(prefers-reduced-motion: reduce)').matches,
    };
    try {
      this.scene = createScene(host, input, (h: Hover | null) => {
        if (!h) return this.hover.set(null);
        const season = data.seasons[h.row];
        this.hover.set({
          x: h.x, y: h.y, inches: grid[h.row][h.col] ?? 0, season: season.label,
          week: dayOf(season, data.season_start, h.col * WEEK),
        });
      });
    } catch {
      this.threeD.set(false); // no WebGL after all: the table is shown instead
    }
  }

  ngOnDestroy(): void {
    this.scene?.dispose();
  }
}
