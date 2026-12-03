import { DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, effect, inject, input, OnInit, output, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { SiteNav } from '../site-nav/site-nav';
import { OsmCredit } from '../shared/osm-credit';
import { BestLap, FocusPiece, LatLon, RunHeatmap } from '../heatmap-page/run-heatmap';

export interface Lift {
  resort: string;
  name: string;
  type: string;
  vertical: number; // feet
  ride_time: number; // minutes
  vert_per_minute: number;
}

/** What /api/lifts returns (refreshed daily on the server). */
export interface LiftData {
  fetched_at: string;
  source: string;
  resorts: string[];
  failed: string[];
  lifts: Lift[];
}

/** Your real rides on one lift, from my GPS tracks (medians; null where there were no laps). */
export interface MyLift {
  resort: string;
  lift: string; // OpenStreetMap's name
  liftblog_name: string | null; // the same lift in the main table, when matched
  rides: number;
  ride_minutes: number;
  climb_ft: number;
  laps: number;
  ski_minutes: number | null;
  line_minutes: number | null;
  round_trip_minutes: number | null;
  ski_rate_ft_min: number | null;
  lap_vert_per_minute: number | null;
}

/** What /api/lifts/mine returns. */
export interface MyLaps {
  fetched_at: string;
  days: number;
  rides: number;
  laps: number;
  ski_rate_ft_min: number | null;
  lifts: MyLift[];
}

/** A ski route from a lift's top back to its bottom, along mapped runs (or the way I ski it). */
export interface LiftRoute {
  points: LatLon[];
  length_m: number;
  runs: string[];
  difficulty: string | null; // the hardest run's difficulty, when mapped
  /** 'mine': the way I've skied down, from my GPS laps; 'bowl': straight across a mapped bowl. */
  source?: 'mine' | 'bowl';
}

/** What /api/lifts/routes returns, per resort. */
export interface ResortMap {
  resort: string;
  center: LatLon;
  lifts: { name: string; key: string; line: LatLon[]; route: LiftRoute | null }[];
}

/** 'Shedhorn 4 - High Speed' and 'Shedhorn 4' -> 'shedhorn4' (matches the server's name_key). */
export function liftKey(name: string): string {
  return name
    .toLowerCase()
    .replace(/’/g, "'")
    .replace(/\b(lift|chair|chairlift|express|quad|triple|double|six|high speed|detachable|the)\b/g, ' ')
    .replace(/[^a-z0-9]/g, '');
}

/** A lift with what a day of laps on it looks like, from the page's assumptions. */
export interface LiftDay extends Lift {
  lap_minutes: number; // ride up + ski down + extra
  laps: number; // whole laps that fit in the day
  daily_vertical: number; // feet
  lap_vert_per_minute: number; // vertical over the whole lap: ride up, ski down and extra time
  /** My real laps on this lift (GPS), when there are any; then lap_minutes is my median round trip. */
  my_laps: number | null;
}

export type SortKey =
  | 'vert_per_minute'
  | 'lap_vert_per_minute'
  | 'vertical'
  | 'ride_time'
  | 'name'
  | 'resort'
  | 'lap_minutes'
  | 'laps'
  | 'daily_vertical';

/** Text columns sort A–Z; lap time sorts shortest first; the rest sort highest first. */
const ASCENDING: SortKey[] = ['name', 'resort', 'lap_minutes'];

/** Before the server's first fetch (just after it starts) it answers 503; try again soon. */
const RETRY_MS = 15_000;

/** Defaults for a fast skier on a full day. The viewer can change them on the page. */
export const DEFAULT_DESCENT_RATE = 600; // vertical feet skied per minute
export const DEFAULT_DAY_HOURS = 7; // e.g. 9:00 to 4:00
export const DEFAULT_EXTRA_MINUTES = 1; // loading, unloading, a short line

/**
 * Lap time, laps and vertical for a day of skiing one lift over and over. With my real
 * laps on the lift, the lap is my median round trip (ride, ski down and line); otherwise
 * it's the listed ride time plus the run down at descentRate plus extraMinutes.
 */
export function liftDay(
  lift: Lift,
  descentRate: number,
  dayHours: number,
  extraMinutes: number,
  mine: MyLift | null = null,
): LiftDay {
  const myRoundTrip = mine?.round_trip_minutes ?? null;
  const lapMinutes =
    myRoundTrip ?? lift.ride_time + lift.vertical / Math.max(descentRate, 1) + Math.max(extraMinutes, 0);
  const laps = Math.floor((Math.max(dayHours, 0) * 60) / lapMinutes);
  return {
    ...lift,
    lap_minutes: lapMinutes,
    laps,
    daily_vertical: laps * lift.vertical,
    lap_vert_per_minute: lift.vertical / lapMinutes,
    my_laps: myRoundTrip === null ? null : mine!.laps,
  };
}

/**
 * How much longer my real laps take than ride time plus skiing down at my speed (lines,
 * loading, traverses, stops): the median over lifts I've lapped at least 3 times, to the
 * nearest half minute. Null without enough laps. Estimates for other lifts add this.
 */
export function myExtraMinutes(mine: MyLaps | null, lifts: Lift[]): number | null {
  const rate = mine?.ski_rate_ft_min;
  if (!mine || !rate) {
    return null;
  }
  const byName = new Map(lifts.map((l) => [`${l.resort}|${l.name}`, l]));
  const extras = mine.lifts
    .filter((m) => m.round_trip_minutes !== null && m.laps >= 3)
    .map((m) => {
      const lift = byName.get(`${m.resort}|${m.liftblog_name}`);
      return lift ? m.round_trip_minutes! - (lift.ride_time + lift.vertical / rate) : null;
    })
    .filter((e): e is number => e !== null)
    .sort((a, b) => a - b);
  if (!extras.length) {
    return null;
  }
  const middle = extras.length / 2;
  const median = extras.length % 2 ? extras[Math.floor(middle)] : (extras[middle - 1] + extras[middle]) / 2;
  return Math.max(0, Math.round(median * 2) / 2);
}

@Component({
  imports: [DecimalPipe, OsmCredit, RouterLink, RunHeatmap, SiteNav],
  selector: 'app-lifts-page',
  styleUrl: './lifts-page.css',
  templateUrl: './lifts-page.html',
})
export class LiftsPage implements OnInit {
  /** Inside the Skiing page: no header or resort chips; one resort (or all) chosen by the page. */
  readonly embedded = input(false);
  readonly only = input<string | null>(null);
  /** Which way the 3D map looks (the Skiing page passes the resort's). */
  readonly bearing = input(-100);
  /** False when only the best-lap pick is wanted (hidden, behind the heat map tab). */
  readonly showMap = input(true);
  /** The lift picked in the table (by its Lift Blog name), highlighted on the map with its way down. */
  protected readonly focusLift = signal<string | null>(null);

  /** The mapped lift for a table row at the resort on show, if OpenStreetMap has it. */
  protected mappedLift(lift: Lift) {
    return this.plan()?.map.lifts.find((l) => l.key === liftKey(lift.name)) ?? null;
  }

  /** The picked lift's line, plus its mapped run back down when there is one. */
  protected readonly focusPieces = computed<FocusPiece[] | null>(() => {
    const name = this.focusLift();
    const lift = name ? this.plan()?.map.lifts.find((l) => l.key === liftKey(name)) : null;
    return lift ? [{ points: lift.line, uphill: true }, ...(lift.route ? [{ points: lift.route.points }] : [])] : null;
  });

  /** Pick a lift (or the same one again to clear it), and bring the map into view. */
  protected pickLift(lift: Lift): void {
    this.focusLift.set(this.focusLift() === lift.name ? null : lift.name);
    if (this.focusLift()) {
      // To the lap summary, which now describes this lift, with the map below it.
      document.querySelector('#route-heading')?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }
  }

  /** The best lap drawn on the map: the lift and its way back down. */
  protected readonly lap = computed<BestLap | null>(() => {
    const best = this.plan()?.best;
    return best ? { lift: best.osm.name, line: best.osm.line, route: best.osm.route!.points } : null;
  });
  /** The best lift to lap at the chosen resort, for the page's map. */
  readonly bestLap = output<BestLap | null>();
  protected readonly data = signal<LiftData | null>(null);
  protected readonly error = signal<string | null>(null);
  /** Your lap times from my GPS tracks; null until loaded, or when there are none. */
  protected readonly mine = signal<MyLaps | null>(null);
  /** Lift lines and lap routes per resort, for the route map. */
  protected readonly maps = signal<ResortMap[] | null>(null);
  protected readonly mapResort = signal<string | null>(null);

  /** The best lift to lap at the chosen resort under the current assumptions, with runners-up. */
  protected readonly plan = computed(() => {
    const maps = this.maps();
    const resort = this.mapResort() ?? maps?.[0]?.resort ?? null;
    const map = maps?.find((m) => m.resort === resort);
    if (!map) {
      return null;
    }
    const [rate, hours, extra] = [this.descentRate(), this.dayHours(), this.extraMinutes()];
    const byKey = new Map(map.lifts.filter((l) => l.route).map((l) => [l.key, l]));
    let options = (this.data()?.lifts ?? [])
      .filter((l) => l.resort === resort && byKey.has(liftKey(l.name)))
      .map((l) => {
        const mine = this.myLift(l);
        return { day: liftDay(l, rate, hours, extra, mine), osm: byKey.get(liftKey(l.name))!, mine: mine?.round_trip_minutes ? mine : null };
      })
      .sort((a, b) => b.day.daily_vertical - a.day.daily_vertical);
    // Estimates run optimistic, so pick from lifts I've really lapped unless the others are shown too.
    if (!this.showUnridden() && options.some((o) => o.mine)) {
      options = options.filter((o) => o.mine);
    }
    return { resort, map, best: options[0] ?? null, others: options.slice(1, 4) };
  });
  /** The lap the summary describes: the lift picked in the table, or else the best lap. */
  protected readonly shownLap = computed(() => {
    const p = this.plan();
    const name = this.focusLift();
    const lift = name ? (this.data()?.lifts ?? []).find((l) => l.resort === p?.resort && l.name === name) : null;
    const osm = lift ? p?.map.lifts.find((l) => l.key === liftKey(lift.name)) : null;
    if (!p || !lift || !osm) {
      return p?.best ?? null;
    }
    const mine = this.myLift(lift);
    const day = liftDay(lift, this.descentRate(), this.dayHours(), this.extraMinutes(), mine);
    return { day, osm, mine: mine?.round_trip_minutes ? mine : null };
  });

  /** Whether the summary is on the best lap (only then is it titled "Best lap"). */
  protected readonly showingBest = computed(() => {
    const [shown, best] = [this.shownLap(), this.plan()?.best];
    return !!shown && !!best && shown.day.name === best.day.name;
  });

  /** null = every resort */
  protected readonly resort = signal<string | null>(null);
  protected readonly sort = signal<SortKey>('lap_vert_per_minute');
  protected readonly descentRate = signal(DEFAULT_DESCENT_RATE);
  protected readonly dayHours = signal(DEFAULT_DAY_HOURS);
  protected readonly extraMinutes = signal(DEFAULT_EXTRA_MINUTES);
  private timer?: ReturnType<typeof setTimeout>;
  private mapTimer?: ReturnType<typeof setTimeout>;

  /** Show lifts I haven't lapped too (by default only those with my lap times). */
  protected readonly showUnridden = signal(false);

  /** Every lift at the chosen resort(s), with a day of laps on it. */
  private readonly allLifts = computed(() => {
    const resort = this.resort();
    const [rate, hours, extra] = [this.descentRate(), this.dayHours(), this.extraMinutes()];
    return (this.data()?.lifts ?? [])
      .filter((l) => resort === null || l.resort === resort)
      .map((l) => liftDay(l, rate, hours, extra, this.myLift(l)));
  });

  /** How many lifts are hidden because I haven't lapped them (0 when there's nothing of mine to show instead). */
  protected readonly unriddenCount = computed(() => {
    const lifts = this.allLifts();
    const mine = lifts.filter((l) => l.my_laps !== null).length;
    return mine ? lifts.length - mine : 0;
  });

  protected readonly lifts = computed(() => {
    const key = this.sort();
    const onlyMine = !this.showUnridden() && this.unriddenCount() > 0;
    const lifts = this.allLifts().filter((l) => !onlyMine || l.my_laps !== null);
    return lifts.sort((a, b) => {
      if (key === 'name' || key === 'resort') {
        return a[key].localeCompare(b[key]);
      }
      return ASCENDING.includes(key) ? a[key] - b[key] : b[key] - a[key];
    });
  });

  /** Bars show vertical per day, scaled to the most shown. */
  protected readonly maxDaily = computed(() => Math.max(1, ...this.lifts().map((l) => l.daily_vertical)));

  /** Set an assumption from a number input, ignoring blanks and nonsense. */
  /** Set once the viewer changes an assumption, so my pace isn't applied over their choice. */
  private edited = false;

  protected setNumber(target: { set(value: number): void }, raw: string, min: number, max: number): void {
    const value = Number(raw);
    if (raw !== '' && Number.isFinite(value)) {
      target.set(Math.min(Math.max(value, min), max));
      this.edited = true;
    }
  }

  protected resetAssumptions(): void {
    this.descentRate.set(DEFAULT_DESCENT_RATE);
    this.dayHours.set(DEFAULT_DAY_HOURS);
    this.extraMinutes.set(DEFAULT_EXTRA_MINUTES);
  }

  constructor() {
    effect(() => {
      const best = this.plan()?.best;
      this.bestLap.emit(best ? { lift: best.osm.name, line: best.osm.line, route: best.osm.route!.points } : null);
    });
    inject(DestroyRef).onDestroy(() => {
      clearTimeout(this.timer);
      clearTimeout(this.mapTimer);
    });
  }

  ngOnInit(): void {
    if (this.embedded()) {
      this.resort.set(this.only());
      this.mapResort.set(this.only());
    }
    void this.load();
    void this.loadMine();
    void this.loadMaps();
  }

  private async loadMaps(): Promise<void> {
    try {
      const response = await fetch('/api/lifts/routes');
      if (response.ok) {
        this.maps.set((await response.json()).resorts);
        return;
      }
    } catch {
      // Try again below.
    }
    this.mapTimer = setTimeout(() => void this.loadMaps(), 60_000); // maps load a few minutes after the server starts
  }

  /** Your lap times, if there are GPS days (404 otherwise; the section stays hidden). */
  private async loadMine(): Promise<void> {
    try {
      const response = await fetch('/api/lifts/mine');
      if (response.ok) {
        this.mine.set(await response.json());
        this.applyMyPace();
      }
    } catch {
      // Optional section; nothing to show.
    }
  }

  /** My laps on a lift in the table (matched by resort and Lift Blog name), if any. */
  protected myLift(lift: Lift): MyLift | null {
    return this.mine()?.lifts.find((m) => m.resort === lift.resort && m.liftblog_name === lift.name) ?? null;
  }

  /** Realistic estimates: my real pace instead of the fast-skier defaults, unless the viewer changed them. */
  private applyMyPace(): void {
    if (!this.edited && this.mine() && this.data()) {
      this.useMySpeed();
    }
  }

  /** My real ski-down speed and typical extra time per lap, from my GPS tracks. */
  protected useMySpeed(): void {
    const rate = this.mine()?.ski_rate_ft_min;
    if (rate) {
      this.descentRate.set(Math.round(rate / 10) * 10);
    }
    const extra = myExtraMinutes(this.mine(), this.data()?.lifts ?? []);
    if (extra !== null) {
      this.extraMinutes.set(extra);
    }
  }

  private async load(): Promise<void> {
    try {
      const response = await fetch('/api/lifts');
      if (response.ok) {
        this.data.set(await response.json());
        this.applyMyPace();
        return;
      }
      this.error.set(response.status === 503 ? 'Fetching lift data…' : "Couldn't load lift data. Trying again shortly.");
    } catch {
      this.error.set("Couldn't load lift data. Trying again shortly.");
    }
    this.timer = setTimeout(() => void this.load(), RETRY_MS);
  }

  protected barWidth(lift: LiftDay): string {
    return `${(lift.daily_vertical / this.maxDaily()) * 100}%`;
  }
}
