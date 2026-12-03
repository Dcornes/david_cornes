import { Component, computed, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { HeatmapPage } from '../heatmap-page/heatmap-page';
import { OsmCredit } from '../shared/osm-credit';
import type { SkiResort } from './ski-page';

/**
 * "All resorts" > Powder heatmap: buttons to pick a resort, and that resort's powder-day heat map.
 * Only the picked one loads, to save data (each map is also a Mapbox map load). Browsers cache the
 * runs and heat (a day and an hour), so going back to a resort doesn't download them again. The
 * run table is on the resort's own page.
 */
@Component({
  imports: [HeatmapPage, OsmCredit, RouterLink],
  selector: 'app-all-heatmaps',
  styles: `
    h2,
    h3,
    p {
      margin: 0;
    }

    h2 {
      margin-bottom: 0.5rem;
      font-size: 1.5rem;
      font-weight: 600;
    }

    .note {
      max-width: 48rem;
      font-size: 0.9375rem;
      line-height: 1.5;
    }

    .picker {
      display: flex;
      flex-wrap: wrap;
      gap: 0.5rem;
      margin: 1.25rem 0 1.5rem;
    }

    .picker button {
      padding: 0.4rem 1rem;
      border: 1px solid var(--line);
      border-radius: 999px;
      background: transparent;
      color: var(--text);
      font: inherit;
      font-size: 0.9375rem;
      font-weight: 600;
      cursor: pointer;
      transition:
        background 0.15s,
        border-color 0.15s;
    }

    .picker button:not(.active):hover {
      border-color: var(--text);
      background: var(--surface);
    }

    .picker button.active {
      border-color: var(--accent);
      background: var(--accent);
      color: var(--on-accent);
    }

    /* About as tall as a loaded map, so the page doesn't jump while the next one loads. */
    .resort {
      min-height: 40rem;
    }

    .resort-title {
      display: flex;
      flex-wrap: wrap;
      align-items: baseline;
      justify-content: space-between;
      gap: 0.25rem 1rem;
    }

    h3 {
      font-size: 1.25rem;
      font-weight: 600;
    }

    .resort-title a {
      font-size: var(--text-sm);
      text-decoration: underline;
    }

    .muted {
      color: var(--muted);
    }

    .footer {
      max-width: 48rem;
      margin-top: 1.5rem;
      font-size: 0.75rem;
      line-height: 1.5;
    }
  `,
  template: `
    <h2>Where I ski on powder days</h2>
    <p class="muted note">
      Everywhere I've skied on days with at least the chosen amount of new snow in the 48 hours before, redder the more
      often, from my GPS tracks (recorded with Slopes). Pick a resort to see its map.
    </p>
    <div class="picker" role="group" aria-label="Resort to show">
      @for (r of heated(); track r.slug) {
        <button type="button" [class.active]="r === shown()" [attr.aria-pressed]="r === shown()" (click)="picked.set(r.slug)">
          {{ r.name }}
        </button>
      }
    </div>
    <!-- A one-item list, so each resort gets a fresh map and the one before is removed. -->
    @for (r of shownList(); track r.slug) {
      <section class="resort" aria-labelledby="heat-resort">
        <div class="resort-title">
          <h3 id="heat-resort">{{ r.name }}</h3>
          <a [routerLink]="['/ski', r.slug, 'map']" [attr.aria-label]="r.name + ': full map and most-skied runs'">Full map and most-skied runs</a>
        </div>
        <app-heatmap-page [embedded]="true" [compact]="true" [only]="r.name" [bearing]="r.bearing" />
      </section>
    }
    <p class="muted footer">
      The heat map sums every pass through each 10 m square over those days, lift rides included. Only totals are
      published, never single tracks or dates. Each resort's own page says where its snow figures come from. <app-osm-credit />.
    </p>
  `,
})
export class AllHeatmaps {
  readonly resorts = input.required<SkiResort[]>();
  protected readonly heated = computed(() => this.resorts().filter((r) => r.heat));
  /** The picked resort's slug (null: none picked yet, so the first one shows). */
  protected readonly picked = signal<string | null>(null);
  protected readonly shown = computed(() => this.heated().find((r) => r.slug === this.picked()) ?? this.heated()[0]);
  protected readonly shownList = computed(() => (this.shown() ? [this.shown()] : []));
}
