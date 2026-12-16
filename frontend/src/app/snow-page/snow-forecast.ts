import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, effect, input, signal } from '@angular/core';
import { ForecastCredit } from './forecast-credit';

export interface ForecastDay {
  date: string;
  inches: number;
  high_f: number | null;
  low_f: number | null;
  gust_mph: number | null; // the strongest
  freezing_level_ft: number | null; // the day's highest, above sea level
}

/** What /api/snow/forecast returns: the next 7 days (from tomorrow) at one resort. */
export interface SnowForecastData {
  resort: string;
  source: string;
  source_url: string;
  elevation_ft: number;
  days: ForecastDay[];
  total_inches: number;
}

/** Bars this tall or more fill the chart; smaller days scale down from it. */
const MIN_SCALE_INCHES = 4;

/** Expected new snow on each of the next 7 days at one resort, as bars, with wind and freezing level. */
@Component({
  imports: [DatePipe, DecimalPipe, ForecastCredit],
  selector: 'app-snow-forecast',
  styleUrl: './snow-forecast.css',
  template: `
    @if (data(); as f) {
      <section class="forecast" aria-labelledby="forecast-title">
        <h3 id="forecast-title">
          Next 7 days <span class="muted">· {{ f.total_inches | number: '1.0-1' }}″ expected</span>
        </h3>
        <div class="bars" role="img" [attr.aria-label]="label(f)">
          @for (d of f.days; track d.date) {
            <div class="bar" [title]="(d.date + 'T12:00' | date: 'EEE MMM d') + ': ' + d.inches + '″' + temps(d)">
              <span class="value" [class.muted]="!d.inches">{{ d.inches | number: '1.0-1' }}″</span>
              <span class="fill" [class.none]="!d.inches" [style.height.%]="height(d.inches)"></span>
              <span class="day">{{ d.date + 'T12:00' | date: 'EEE' }}</span>
              <span class="date muted">{{ d.date + 'T12:00' | date: 'M/d' }}</span>
            </div>
          }
        </div>
        <h4>Wind gusts <span class="muted">· mph</span></h4>
        <ul class="values">
          @for (d of f.days; track d.date) {
            <li>
              <span class="visually-hidden">{{ d.date + 'T12:00' | date: 'EEEE' }}: </span>{{ d.gust_mph === null ? '–' : (d.gust_mph | number: '1.0-0') }}
            </li>
          }
        </ul>
        <h4>Freezing level <span class="muted">· highest, feet</span></h4>
        <ul class="values">
          @for (d of f.days; track d.date) {
            @let above = d.freezing_level_ft !== null && d.freezing_level_ft >= f.elevation_ft;
            <li [class.above]="above">
              <span class="visually-hidden">{{ d.date + 'T12:00' | date: 'EEEE' }}: </span>{{ d.freezing_level_ft === null ? '–' : (d.freezing_level_ft | number: '1.0-0') }}{{ above ? '*' : '' }}
            </li>
          }
        </ul>
        <p class="note muted">
          Forecast at {{ f.elevation_ft | number }} ft. * Above that elevation, so it could be above freezing there at
          some point that day.
        </p>
        <app-forecast-credit />
      </section>
    } @else if (failed()) {
      <p class="note muted">The snow forecast isn't available right now.</p>
    }
  `,
})
export class SnowForecast {
  readonly resort = input.required<string>();
  protected readonly data = signal<SnowForecastData | null>(null);
  protected readonly failed = signal(false);
  private readonly scale = computed(() => Math.max(MIN_SCALE_INCHES, ...(this.data()?.days ?? []).map((d) => d.inches)));

  constructor() {
    effect(() => void this.load(this.resort()));
  }

  private async load(resort: string): Promise<void> {
    this.data.set(null);
    this.failed.set(false);
    try {
      const response = await fetch(`/api/snow/forecast?resort=${encodeURIComponent(resort)}`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const data: SnowForecastData = await response.json();
      if (resort === this.resort()) {
        this.data.set(data);
      }
    } catch {
      this.failed.set(true);
    }
  }

  protected height(inches: number): number {
    return (inches / this.scale()) * 100;
  }

  protected temps(d: ForecastDay): string {
    return d.high_f === null || d.low_f === null ? '' : ` · ${Math.round(d.high_f)}°/${Math.round(d.low_f)}°F`;
  }

  protected label(f: SnowForecastData): string {
    return 'Expected new snow: ' + f.days.map((d) => `${d.date} ${d.inches} inches`).join(', ');
  }
}
