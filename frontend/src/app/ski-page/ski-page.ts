import { Component, computed, inject, signal } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { ActivatedRoute, Router, RouterLink } from '@angular/router';
import { map } from 'rxjs';
import { HeatmapPage } from '../heatmap-page/heatmap-page';
import type { BestLap } from '../heatmap-page/run-heatmap';
import { LiftsPage } from '../lifts-page/lifts-page';
import { SiteNav } from '../site-nav/site-nav';
import { SnowData, SnowPage, Stat } from '../snow-page/snow-page';
import { AllHeatmaps } from './all-heatmaps';
import { PhotoCredit, ResortPhoto } from './photo-credit';
import { PowderOutlook } from './powder-outlook';
import { latestSnow, RecentSnow, ResortMap } from './resort-map';
import { SnowSeasons } from './snow-seasons';

/** A ski area on the Skiing page, and what there is for it. */
export interface SkiResort {
  slug: string; // also the snow report's id
  name: string; // as in the lift data and run maps
  map: boolean; // runs and lifts mapped (3D map, best lap)
  heat: boolean; // my powder-day heatmap
  lifts: boolean; // lift vertical data
  bearing: number; // which way the 3D camera looks: up the mountain
  center: [number, number]; // lat, lon of the base area
  /** A freely licensed photo of the resort (Wikimedia Commons), credited where it's shown (PhotoCredit). */
  photo?: ResortPhoto;
}

export const SKI_RESORTS: SkiResort[] = [
  { slug: 'big-sky', name: 'Big Sky', map: true, heat: true, lifts: true, center: [45.2836, -111.4014], bearing: -100,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/b/b8/Lone_Peak%2C_Big_Sky%2C_Montana.jpg/250px-Lone_Peak%2C_Big_Sky%2C_Montana.jpg', page: 'https://commons.wikimedia.org/wiki/File:Lone_Peak,_Big_Sky,_Montana.jpg', author: 'Goldman60', license: 'CC BY 3.0' } },
  { slug: 'bridger-bowl', name: 'Bridger Bowl', map: true, heat: true, lifts: true, center: [45.8174, -110.8966], bearing: -100,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/d/d2/Bridger_Bowl.jpg/250px-Bridger_Bowl.jpg', page: 'https://commons.wikimedia.org/wiki/File:Bridger_Bowl.jpg', author: 'Richard Barley', license: 'CC BY 2.0' } },
  { slug: 'jackson-hole', name: 'Jackson Hole', map: true, heat: true, lifts: true, center: [43.5875, -110.8279], bearing: -100,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/d/de/Jackson_hole_new_tram.jpg/250px-Jackson_hole_new_tram.jpg', page: 'https://commons.wikimedia.org/wiki/File:Jackson_hole_new_tram.jpg', author: 'Enricokamasa', license: 'Public domain' } },
  { slug: 'grand-targhee', name: 'Grand Targhee', map: true, heat: true, lifts: true, center: [43.7896, -110.9585], bearing: 80,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/b/b9/Grand_Targhee_Ski_Resort%2C_February_2021.jpg/250px-Grand_Targhee_Ski_Resort%2C_February_2021.jpg', page: 'https://commons.wikimedia.org/wiki/File:Grand_Targhee_Ski_Resort,_February_2021.jpg', author: 'Richardmouser', license: 'CC BY-SA 4.0' } },
  // The base is on the west side and the lifts climb east, so the camera looks east-northeast.
  { slug: 'revelstoke', name: 'Revelstoke', map: true, heat: true, lifts: true, center: [50.9583, -118.1636], bearing: 70,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/1/16/A_day%27s_skiing_at_spedtacular_Mt_Revelstoke_-_Noth_Americas_biggest_vertical_drop_at_1713m_%285620_ft%29_-_the_mid_mountain_day_lodge_-_%2828620313540%29.jpg/250px-A_day%27s_skiing_at_spedtacular_Mt_Revelstoke_-_Noth_Americas_biggest_vertical_drop_at_1713m_%285620_ft%29_-_the_mid_mountain_day_lodge_-_%2828620313540%29.jpg', page: 'https://commons.wikimedia.org/wiki/File:A_day%27s_skiing_at_spedtacular_Mt_Revelstoke_-_Noth_Americas_biggest_vertical_drop_at_1713m_(5620_ft)_-_the_mid_mountain_day_lodge_-_(28620313540).jpg', author: 'Murray Foubister', license: 'CC BY-SA 2.0' } },
  { slug: 'palisades-tahoe', name: 'Palisades Tahoe', map: false, heat: false, lifts: false, center: [39.1969, -120.2358], bearing: 0,
    photo: { src: 'https://thumb.wikimedia.org/wikipedia/commons/thumb/3/3c/TheVillageatSquawValley-exterior.jpg/250px-TheVillageatSquawValley-exterior.jpg', page: 'https://commons.wikimedia.org/wiki/File:TheVillageatSquawValley-exterior.jpg', author: 'Jonnyboyca at English Wikipedia', license: 'Public domain' } },
];

export type Feature = 'snow' | 'map' | 'webcams' | 'lifts';

/** A resort gets a snowflake in the list when this much new snow fell in the last 24 hours. */
export const FRESH_SNOW_INCHES = 2;

/**
 * Inches of new snow in a snow report's "Last 24 hours" figure (e.g. "2″", "0–1″" across
 * stations: the top of the range, "5 cm"), or null when it isn't reported (a dash).
 */
export function last24Hours(summary: Stat[]): number | null {
  const stat = summary.find((s) => s.label === 'Last 24 hours');
  const numbers = (stat?.value ?? '').match(/\d+(?:\.\d+)?/g);
  if (!numbers) {
    return null;
  }
  const most = Math.max(...numbers.map(Number));
  return /cm/i.test(stat!.value) ? Math.round((most / 2.54) * 10) / 10 : most;
}

/** The feature tabs a resort has, in order (the first is the default). */
export function featuresFor(resort: SkiResort | null): { key: Feature; label: string }[] {
  if (!resort) {
    return [
      { key: 'snow', label: 'Snow report' },
      { key: 'map', label: 'Powder heatmap' },
      { key: 'webcams', label: 'Webcams' },
      { key: 'lifts', label: 'Lifts' },
    ];
  }
  return [
    { key: 'snow', label: 'Snow' },
    ...(resort.map ? [{ key: 'map' as const, label: resort.heat ? 'Powder heat map' : 'Map' }] : []),
    { key: 'webcams', label: 'Webcams' },
    ...(resort.lifts ? [{ key: 'lifts' as const, label: 'Lifts' }] : []),
  ];
}

/**
 * Everything skiing in one place, by resort, with a tab per feature: today's snow, a 3D map
 * with my powder-day heatmap and the best lift to lap, the webcams, and the lift table.
 * "All resorts" has the snow report, webcams and lift table across every ski area, and a powder heatmap to pick by resort. Each tab has its
 * own address (/ski/big-sky/map), and only the open tab loads.
 */
@Component({
  imports: [AllHeatmaps, HeatmapPage, LiftsPage, PhotoCredit, PowderOutlook, ResortMap, RouterLink, SiteNav, SnowPage, SnowSeasons],
  selector: 'app-ski-page',
  styleUrl: './ski-page.css',
  templateUrl: './ski-page.html',
})
export class SkiPage {
  /** The resorts on show (SKI_RESORTS on the backend, /api/snow/resorts), or null until that's known. */
  protected readonly shownSlugs = signal<string[] | null>(null);
  /** Whether some resorts are left out for now (waiting on permission to use their data). */
  protected readonly morePending = signal(false);
  protected readonly resorts = computed(() => {
    const shown = this.shownSlugs();
    return shown === null ? [] : SKI_RESORTS.filter((r) => shown.includes(r.slug));
  });
  /** With a single resort on show, it stands in for "All resorts". */
  protected readonly onlyResort = computed(() => (this.resorts().length === 1 ? this.resorts()[0] : null));
  private readonly params = toSignal(inject(ActivatedRoute).paramMap.pipe(map((p) => [p.get('resort'), p.get('feature')])), {
    initialValue: [null, null],
  });
  /** The chosen resort, or null for all of them. */
  protected readonly resort = computed(() => this.resorts().find((r) => r.slug === this.params()[0]) ?? this.onlyResort());
  protected readonly features = computed(() => featuresFor(this.resort()));
  /** The open tab: the one in the address, if this resort has it, else the first. */
  protected readonly feature = computed<Feature>(() => {
    const asked = this.params()[1];
    return this.features().find((f) => f.key === asked)?.key ?? this.features()[0].key;
  });
  protected readonly slug = computed(() => this.resort()?.slug ?? 'all');
  private readonly route = inject(ActivatedRoute);
  private readonly router = inject(Router);
  /** List (the tabs) or Map (every resort on one interactive map), from ?view=map. */
  protected readonly view = toSignal(this.route.queryParamMap.pipe(map((q) => (q.get('view') === 'map' ? 'map' : 'list'))), {
    initialValue: 'list' as const,
  });

  protected setView(view: 'list' | 'map'): void {
    void this.router.navigate([], { queryParams: { view: view === 'map' ? 'map' : null }, queryParamsHandling: 'merge' });
  }

  /** New snow in the last 24 hours per resort, for the snowflakes: the resort's snow report's
   *  "Last 24 hours" figure (the one its page shows), or its station's newest morning reading
   *  (/api/snow/recent) when the report doesn't give one. */
  protected readonly newSnow = signal<Record<string, number | null>>({});

  protected freshSnow(slug: string): number | null {
    const inches = this.newSnow()[slug];
    return inches != null && inches >= FRESH_SNOW_INCHES ? inches : null;
  }

  private async loadResorts(): Promise<void> {
    try {
      const response = await fetch('/api/snow/resorts');
      if (response.ok) {
        const shown: { shown: string[]; more_pending: boolean } = await response.json();
        this.morePending.set(shown.more_pending);
        this.shownSlugs.set(shown.shown);
        return;
      }
    } catch {
      // An older backend: every resort.
    }
    this.shownSlugs.set(SKI_RESORTS.map((r) => r.slug));
  }

  private async loadNewSnow(): Promise<void> {
    let reported: Record<string, number | null> = {};
    try {
      const response = await fetch('/api/snow');
      if (response.ok) {
        const snow: SnowData = await response.json();
        reported = Object.fromEntries(snow.resorts.map((r) => [r.id, last24Hours(r.summary)]));
      }
    } catch {
      // Fall back to the stations for every resort.
    }
    await Promise.all(
      this.resorts().map(async (r) => {
        if (reported[r.slug] != null) {
          this.newSnow.update((all) => ({ ...all, [r.slug]: reported[r.slug] }));
          return;
        }
        try {
          const response = await fetch(`/api/snow/recent?resort=${r.slug}`);
          if (response.ok) {
            const recent: RecentSnow = await response.json();
            this.newSnow.update((all) => ({ ...all, [r.slug]: latestSnow(recent) }));
          }
        } catch {
          // No snowflake for that resort.
        }
      }),
    );
  }

  constructor() {
    void this.loadResorts().then(() => this.loadNewSnow());
  }

  /** From the map: a resort was picked (or the card closed); stays in the map view. */
  protected chooseOnMap(slug: string | null): void {
    void this.router.navigate(['/ski', slug ?? 'all'], { queryParams: { view: 'map' } });
  }
  /** One-item list so each resort gets fresh sections (and a freshly framed map). */
  protected readonly current = computed(() => [this.resort() ?? ALL]);
  protected readonly bestLap = signal<BestLap | null>(null);

  protected setBestLap(lap: BestLap | null): void {
    // The lifts section reports its pick; only keep it while it's for the resort on show.
    this.bestLap.set(lap);
  }
}

const ALL: SkiResort = { slug: 'all', name: 'All resorts', map: false, heat: false, lifts: true, bearing: 0, center: [45, -113] };
