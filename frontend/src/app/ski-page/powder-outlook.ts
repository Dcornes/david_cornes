import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { ForecastCredit } from '../snow-page/forecast-credit';
import type { ForecastDay, SnowForecastData } from '../snow-page/snow-forecast';

export type Metric = 'snow' | 'wind' | 'freezing';

const METRICS: { key: Metric; label: string; unit: string }[] = [
  { key: 'snow', label: 'Snow', unit: 'Expected new snow, in inches' },
  { key: 'wind', label: 'Wind gusts', unit: 'Strongest wind gust, in mph' },
  { key: 'freezing', label: 'Freezing level', unit: 'Highest freezing level of the day, in feet above sea level' },
];

/** Days with at least this much snow (inches) get the darkest shade. */
const FULL_SHADE_INCHES = 12;

/** The resorts, most snow over the week first (ties in their usual order; no forecast last). */
export function rank<T extends { slug: string }>(resorts: T[], forecasts: SnowForecastData[]) {
  const bySlug = new Map(forecasts.map((f) => [f.resort, f]));
  return resorts
    .map((resort) => ({ resort, forecast: bySlug.get(resort.slug) ?? null }))
    .sort((a, b) => (b.forecast?.total_inches ?? -1) - (a.forecast?.total_inches ?? -1));
}

/** The snowiest single day anywhere, and every resort that has it (there can be ties), or null without snow. */
export function biggestDays(forecasts: SnowForecastData[]): { inches: number; days: { resort: string; date: string }[] } | null {
  const inches = Math.max(0, ...forecasts.flatMap((f) => f.days.map((d) => d.inches)));
  if (!inches) {
    return null;
  }
  const days = forecasts.flatMap((f) => f.days.filter((d) => d.inches === inches).map((d) => ({ resort: f.resort, date: d.date })));
  return { inches, days };
}

/**
 * "All resorts" > Snow report: every resort's next 7 days side by side, with the most snow first
 * and the snowiest day marked. The buttons switch to wind gusts or the freezing level.
 */
@Component({
  imports: [DatePipe, DecimalPipe, ForecastCredit, RouterLink],
  selector: 'app-powder-outlook',
  styleUrl: './powder-outlook.css',
  template: `
    <section class="outlook" aria-labelledby="outlook-title">
      <h2 id="outlook-title">Next 7 days</h2>
      @if (forecasts(); as all) {
        <p class="best">
          @if (biggest(); as b) {
            Most snow in a day: <strong>{{ b.inches | number: '1.1-1' }}″</strong> at
            @for (d of b.days; track d.resort + d.date; let last = $last) {
              {{ name(d.resort) }} on {{ d.date + 'T12:00' | date: 'EEE, MMM d' }}{{ last ? '' : ', and ' }}
            }
          } @else {
            No snow is in the forecast for these resorts.
          }
        </p>
        <div class="metrics" role="group" aria-label="What to compare">
          @for (m of metrics; track m.key) {
            <button type="button" [attr.aria-pressed]="metric() === m.key" (click)="metric.set(m.key)">{{ m.label }}</button>
          }
        </div>
        <table>
          <caption class="muted">{{ unit() }}</caption>
          <thead>
            <tr>
              <th scope="col">Resort</th>
              @for (date of dates(); track date) {
                <th scope="col" class="num">
                  {{ date + 'T12:00' | date: 'EEE' }}<span class="date muted">{{ date + 'T12:00' | date: 'M/d' }}</span>
                </th>
              }
              <th scope="col" class="num total">Snow<span class="date muted">7 days</span></th>
            </tr>
          </thead>
          <tbody>
            @for (row of rows(); track row.resort.slug) {
              <tr>
                <th scope="row">
                  <a [routerLink]="['/ski', row.resort.slug, 'snow']">{{ row.resort.name }}</a>
                  @if (row.forecast; as f) {
                    <span class="elevation muted">{{ f.elevation_ft | number }} ft</span>
                  }
                </th>
                @if (row.forecast; as f) {
                  @for (cell of cells(f); track cell.date) {
                    <td class="num" [class.biggest]="cell.biggest" [class.above]="cell.above"
                      [style.--shade]="cell.shade + '%'" [attr.title]="cell.title">
                      {{ cell.text }}@if (cell.biggest) {<span class="visually-hidden"> (most snow in a day)</span>}@if (cell.above) {<span aria-hidden="true">*</span><span class="visually-hidden"> (above this resort's forecast elevation)</span>}
                    </td>
                  }
                  <td class="num total">{{ f.total_inches | number: '1.1-1' }}</td>
                } @else {
                  <td class="muted" [attr.colspan]="dates().length + 1">Forecast unavailable</td>
                }
              </tr>
            }
          </tbody>
        </table>
        <p class="note muted">
          @if (metric() === 'freezing') {
            * Above this resort's forecast elevation, so it could be above freezing there at some point that day.
          }
          Each forecast is for the elevation under the resort's name; it can be different higher or lower on the
          mountain. Days are in each resort's own time zone.
        </p>
        <app-forecast-credit />
      } @else if (failed()) {
        <p class="note muted">The forecasts aren't available right now.</p>
      } @else {
        <p class="note muted" role="status">Loading forecasts…</p>
      }
    </section>
  `,
})
export class PowderOutlook {
  readonly resorts = input.required<{ slug: string; name: string }[]>();
  protected readonly metrics = METRICS;
  protected readonly metric = signal<Metric>('snow');
  protected readonly forecasts = signal<SnowForecastData[] | null>(null);
  protected readonly failed = signal(false);

  protected readonly unit = computed(() => METRICS.find((m) => m.key === this.metric())!.unit);
  protected readonly rows = computed(() => rank(this.resorts(), this.forecasts() ?? []));
  protected readonly biggest = computed(() => biggestDays(this.forecasts() ?? []));
  /** Every day in any forecast (around midnight, resorts in different time zones can be a day apart). */
  protected readonly dates = computed(() => [
    ...new Set((this.forecasts() ?? []).flatMap((f) => f.days.map((d) => d.date))),
  ].sort());

  constructor() {
    void this.load();
  }

  private async load(): Promise<void> {
    try {
      const response = await fetch('/api/snow/forecasts');
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const { forecasts }: { forecasts: SnowForecastData[] } = await response.json();
      this.forecasts.set(forecasts);
    } catch {
      this.failed.set(true);
    }
  }

  protected name(slug: string): string {
    return this.resorts().find((r) => r.slug === slug)?.name ?? slug;
  }

  /** A resort's cells for the chosen numbers, one for each date. */
  protected cells(forecast: SnowForecastData) {
    const metric = this.metric();
    const byDate = new Map(forecast.days.map((d) => [d.date, d]));
    return this.dates().map((date) => {
      const day = byDate.get(date);
      const snow = metric === 'snow' && day ? day.inches : 0;
      return {
        date,
        text: day ? cellText(day, metric) : '–',
        shade: Math.round(Math.min(snow / FULL_SHADE_INCHES, 1) * 35),
        biggest: metric === 'snow' && !!this.biggest()?.days.some((b) => b.resort === forecast.resort && b.date === date),
        above: metric === 'freezing' && day?.freezing_level_ft != null && day.freezing_level_ft >= forecast.elevation_ft,
        title: day?.high_f != null && day.low_f != null ? `High ${Math.round(day.high_f)}°F, low ${Math.round(day.low_f)}°F` : null,
      };
    });
  }
}

/** One day's number, e.g. "6.3", "25" or "7.1k" ("–" if it's missing). */
export function cellText(day: ForecastDay, metric: Metric): string {
  switch (metric) {
    case 'snow':
      return day.inches ? day.inches.toFixed(1) : '0';
    case 'wind':
      return day.gust_mph == null ? '–' : String(Math.round(day.gust_mph));
    case 'freezing':
      return day.freezing_level_ft == null ? '–' : `${(day.freezing_level_ft / 1000).toFixed(1)}k`;
  }
}
