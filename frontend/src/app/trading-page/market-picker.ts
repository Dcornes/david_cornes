import { DatePipe, DecimalPipe, NgTemplateOutlet } from '@angular/common';
import { Component, computed, ElementRef, HostListener, inject, input, output, signal } from '@angular/core';
import { GameInfo } from '../predictions-page/predictions-page';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { GameScore, scoreLine, timeLine } from './game-score';

/** A game with its Kalshi volume (contracts traded so far), which the list is ordered by. */
export type TradedGame = GameInfo & { volume?: number };

/** Another market on both platforms: a game's spread, total or player prop, or Bitcoin's hourly
 * price (trading/trading/research_routes.py's /trading/extras). */
export type ExtraMarket = GameInfo & { volume: number; group: string; kind: string; expired?: boolean };

/** A group's extra markets: listed, being listed, or why they couldn't be. */
export type ExtraList = ExtraMarket[] | 'loading' | { error: string };

/** The Bitcoin group's id (its markets' group). */
export const BTC = 'BTC';
/** Soccer's group: every match listed on both platforms, by match (each team to win, and a draw). */
export const SOCCER = 'SOCCER';

function soonest(markets: ExtraMarket[]): string {
  return markets.map((m) => m.start ?? '').sort()[0] ?? '';
}

/** Extra markets by kind (Spreads, Totals, Player props; or Bitcoin's hours, soonest first), most traded first. */
export function byKind(list: ExtraMarket[]): { kind: string; markets: ExtraMarket[] }[] {
  const order = ['Spreads', 'Totals', 'Player props'];
  const kinds = new Map<string, ExtraMarket[]>();
  for (const market of list) {
    kinds.set(market.kind, [...(kinds.get(market.kind) ?? []), market]);
  }
  return [...kinds.entries()]
    .sort(([a, x], [b, y]) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99) || soonest(x).localeCompare(soonest(y)))
    .map(([kind, markets]) => ({ kind, markets: [...markets].sort((a, b) => b.volume - a.volume) }));
}

interface Group {
  key: string;
  label: string;
  games: TradedGame[];
}

/** Cold to hot, for how much a market trades: light green to dark forest green, like an old
 * green-screen terminal's shades. */
const HEAT = ['#c6ecc0', '#8fd18a', '#4fa35a', '#2a7039', '#123f22'];
/** Text that reads on each shade. */
const HEAT_TEXT = ['#123f22', '#123f22', '#ffffff', '#ffffff', '#d9f7cf'];
const BLOCKS = HEAT.length; // the heat bar's blocks

/** A game's heat, 0 (least traded on show) to 1 (most), on a log scale so a few huge games don't
 * leave the rest all cold. */
export function heat(volume: number | undefined, all: (number | undefined)[]): number {
  const logs = all.filter((v): v is number => !!v && v > 0).map((v) => Math.log10(v));
  if (!volume || volume <= 0 || !logs.length) {
    return 0;
  }
  const low = Math.min(...logs);
  const high = Math.max(...logs);
  return high === low ? 1 : (Math.log10(volume) - low) / (high - low);
}

function heatStep(value: number): number {
  return Math.min(HEAT.length - 1, Math.floor(value * HEAT.length));
}

export function heatColor(value: number): string {
  return HEAT[heatStep(value)];
}

export function heatText(value: number): string {
  return HEAT_TEXT[heatStep(value)];
}

/** A heat as a bar of blocks, "███░░". */
export function heatBar(value: number): string {
  const filled = heatStep(value) + 1;
  return '█'.repeat(filled) + '░'.repeat(BLOCKS - filled);
}

/** 1234567 -> "1.2M". */
export function shortCount(value: number | undefined): string {
  if (!value) {
    return '0';
  }
  const units: [number, string][] = [[1e9, 'B'], [1e6, 'M'], [1e3, 'K']];
  const [size, unit] = units.find(([u]) => value >= u) ?? [1, ''];
  return `${Math.round((value / size) * 10) / 10}${unit}`;
}

/** The league a game is in, from its Kalshi event ticker (KXNFLGAME-..., KXNBAGAME-...). */
export function league(game: GameInfo): string {
  const match = /^KX([A-Z]+?)GAME/.exec(game.id);
  return match ? match[1] : 'Other';
}

/** A day's games, split by start time (NFL Sundays have several kick-off slots). */
export interface GameDay {
  key: string; // the local date, yyyy-mm-dd ("later" without a start time)
  date: Date | null;
  first: string | null; // the earliest and latest start times
  last: string | null;
  count: number;
  slots: { time: string | null; games: TradedGame[] }[];
}

function localDay(date: Date): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

/** Games by the local day they start, soonest first; within a day by start time, most traded first. */
export function byDay(games: TradedGame[]): GameDay[] {
  const days = new Map<string, TradedGame[]>();
  for (const game of games) {
    const key = game.start ? localDay(new Date(game.start)) : 'later';
    days.set(key, [...(days.get(key) ?? []), game]);
  }
  return [...days.entries()]
    .sort(([a], [b]) => (a === 'later' ? 1 : b === 'later' ? -1 : a.localeCompare(b)))
    .map(([key, list]) => {
      const times = new Map<string, TradedGame[]>();
      for (const game of list) {
        const time = game.start ? new Date(game.start).toISOString() : '';
        times.set(time, [...(times.get(time) ?? []), game]);
      }
      const slots = [...times.entries()]
        .sort(([a], [b]) => a.localeCompare(b))
        .map(([time, slotGames]) => ({ time: time || null, games: [...slotGames].sort((a, b) => (b.volume ?? 0) - (a.volume ?? 0)) }));
      const starts = slots.map((x) => x.time).filter((t): t is string => !!t);
      return {
        key,
        date: key === 'later' ? null : new Date(`${key}T12:00:00`),
        first: starts[0] ?? null,
        last: starts.at(-1) ?? null,
        count: list.length,
        slots,
      };
    });
}

/** "Today · Mon Dec 7", "Tomorrow · Tue Dec 8", "Sun Dec 13", or "Later" without a date. */
export function dayName(date: Date | null, now = new Date()): string {
  if (!date) {
    return 'Later';
  }
  const label = date.toLocaleDateString('en-US', { weekday: 'short', month: 'short', day: 'numeric' }).replace(',', '');
  const tomorrow = new Date(now);
  tomorrow.setDate(now.getDate() + 1);
  if (localDay(date) === localDay(now)) {
    return `Today · ${label}`;
  }
  return localDay(date) === localDay(tomorrow) ? `Tomorrow · ${label}` : label;
}

/** Leagues by their Kalshi series' code, in the order listed, with the names shown. */
const LEAGUE_NAMES: Record<string, string> = { NFL: 'NFL', NBA: 'NBA', NCAAF: 'College football', NCAAMB: 'College basketball', NCAAWB: "Women's college basketball", NHL: 'NHL', ATP: 'Tennis (ATP)', WTA: 'Tennis (WTA)' };

/** Games grouped by league, most traded first within each, leagues in a fixed order. */
export function groupGames(games: TradedGame[]): Group[] {
  const order = Object.keys(LEAGUE_NAMES);
  const groups = new Map<string, TradedGame[]>();
  for (const game of games) {
    const key = league(game);
    groups.set(key, [...(groups.get(key) ?? []), game]);
  }
  return [...groups.entries()]
    .sort(([a], [b]) => (order.indexOf(a) + 1 || 99) - (order.indexOf(b) + 1 || 99) || a.localeCompare(b))
    .map(([key, list]) => ({
      key,
      label: LEAGUE_NAMES[key] ?? key,
      games: [...list].sort((a, b) => (b.volume ?? 0) - (a.volume ?? 0) || (a.start ?? '').localeCompare(b.start ?? '')),
    }));
}

/**
 * A market picker: a button showing the contract on show, opening a list of every game on both
 * platforms grouped by league, most traded first, each coloured by how much it trades (its heat:
 * grey for the least traded on show, through blue and yellow, to red for the most). Each league's
 * arrow opens or closes its games (the league of the contract on show starts open). Each game's
 * own arrow lists its spreads, totals and player props that trade on both platforms, by kind (each
 * kind opens on its own), and the Bitcoin group lists Bitcoin's hourly "at or above" markets.
 */
@Component({
  selector: 'app-market-picker',
  imports: [DatePipe, DecimalPipe, NgTemplateOutlet, TimeZonePipe],
  template: `
    <button type="button" class="current" [attr.aria-expanded]="open()" aria-haspopup="listbox" [disabled]="!games().length" (click)="open.set(!open())">
      @if (chosen(); as g) {
        <strong>{{ g.symbol }}</strong> <span class="muted">· {{ g.title }}</span>
      } @else {
        <span class="muted">{{ loading() ? 'Loading games…' : 'No games on show' }}</span>
      }
      <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true"><path d="M1.5 3.5 5 7l3.5-3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
    </button>
    @if (open()) {
      <div class="menu" role="listbox" aria-label="Markets">
        @for (group of groups(); track group.key) {
          @let expanded = isExpanded(group.key);
          <div class="group">
            <button type="button" class="group-head" [attr.aria-expanded]="expanded" (click)="toggle(group.key)">
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="expanded"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
              {{ group.label }} <span class="muted">({{ group.games.length }})</span>
            </button>
            @if (expanded) {
              @for (day of days(group.games); track day.key; let first = $first) {
                @let dayKey = 'day|' + group.key + '|' + day.key;
                @let dayOpen = isExpanded(dayKey, dayDefault(day, first, group.games));
                <button type="button" class="day-head" [attr.aria-expanded]="dayOpen" (click)="toggle(dayKey, dayDefault(day, first, group.games))">
                  <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="dayOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  {{ dayName(day.date) }}
                  @if (day.first) {
                    <span class="muted range">
                      {{ day.first | date: 'h:mm a' }}@if (day.last !== day.first) { – {{ day.last | date: 'h:mm a' }} } {{ day.first | timeZone }}
                    </span>
                  }
                  <span class="muted">({{ day.count }})</span>
                </button>
                @if (dayOpen) {
                  @for (slot of day.slots; track slot.time) {
                    @if (day.slots.length > 1 && slot.time) {
                      <p class="slot muted">{{ slot.time | date: 'h:mm a' }}</p>
                    }
                    @for (g of slot.games; track g.symbol) {
                      <ng-container *ngTemplateOutlet="gameRow; context: { g: g }" />
                    }
                  }
                }
              }
            }
          </div>
        }
        @let soccerOpen = isExpanded('group|' + soccer, false);
        <div class="group">
          <button type="button" class="group-head" [attr.aria-expanded]="soccerOpen" (click)="openExtras('group|' + soccer, soccer)">
            <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="soccerOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
            Soccer <span class="muted">(Premier League, La Liga, Champions League, MLS · win or draw)</span>
          </button>
          @if (soccerOpen) {
            <ng-container *ngTemplateOutlet="extraRows; context: { group: soccer }" />
          }
        </div>
        @let btcOpen = isExpanded('group|' + btc, false);
        <div class="group">
          <button type="button" class="group-head" [attr.aria-expanded]="btcOpen" (click)="openExtras('group|' + btc, btc)">
            <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="btcOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
            Bitcoin <span class="muted">(hourly, daily, weekly · at or above; 15 min · up or down)</span>
          </button>
          @if (btcOpen) {
            <ng-container *ngTemplateOutlet="extraRows; context: { group: btc }" />
          }
        </div>
        @if (expired().length) {
          @let expiredOpen = isExpanded('expired', false);
          <div class="group expired">
            <button type="button" class="group-head" [attr.aria-expanded]="expiredOpen" (click)="toggle('expired', false)">
              <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden="true" [class.open]="expiredOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
              Expired events <span class="muted">(last 24 hours · {{ expired().length }})</span>
            </button>
            @if (expiredOpen) {
              @for (group of expiredGroups(); track group.key) {
                @let leagueKey = 'expired|' + group.key;
                @let leagueOpen = isExpanded(leagueKey, true);
                <button type="button" class="day-head" [attr.aria-expanded]="leagueOpen" (click)="toggle(leagueKey, true)">
                  <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="leagueOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
                  {{ group.label }} <span class="muted">({{ group.games.length }})</span>
                </button>
                @if (leagueOpen) {
                  @for (g of group.games; track g.symbol) {
                    <ng-container *ngTemplateOutlet="gameRow; context: { g: g }" />
                  }
                }
              }
            }
          </div>
        }
      </div>
    }

    <ng-template #gameRow let-g="g">
      @let hot = heatOf(g);
      @let more = isExpanded('game|' + g.id, false);
      @let score = scoreOf(g);
      <div class="row" [class.is-expired]="g.expired">
        <button type="button" class="more-arrow" [attr.aria-expanded]="more" [attr.aria-label]="(more ? 'Hide ' : 'Show ') + g.title + ' spreads, totals and props'"
                [title]="'Spreads, totals and player props on both platforms'" (click)="openExtras('game|' + g.id, g.id)">
          <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="more"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
        </button>
        <button type="button" role="option" class="game" [attr.aria-selected]="g.symbol === symbol()" (click)="pick(g.symbol)"
                [style.border-left-color]="color(hot)">
          <span class="title game-name">{{ g.title }}</span>
          <span class="when muted">
            @if (scoreLine(score); as line) {
              <span class="live">{{ line }} · {{ g.expired ? 'Final' : timeLine(score) }}</span>
            } @else if (g.expired) {
              Final
            } @else if (g.start) {
              {{ g.start | date: 'EEE h:mm a' }}
            }
          </span>
          <span class="heat" [style.background]="color(hot)" [style.color]="ink(hot)" [title]="'Heat ' + (hot * 100 | number: '1.0-0') + ': ' + count(g.volume) + ' contracts traded on Kalshi'">
            <span class="bar" aria-hidden="true">{{ bar(hot) }}</span>{{ count(g.volume) }}
          </span>
        </button>
      </div>
      @if (more) {
        <ng-container *ngTemplateOutlet="extraRows; context: { group: g.id }" />
      }
    </ng-template>

    <ng-template #extraRows let-group="group">
      @let list = extras()[group];
      @if (list === 'loading' || list === undefined) {
        <p class="extra-note muted">Finding markets on both platforms…</p>
      } @else if (isError(list)) {
        <p class="extra-note muted">Couldn't list them ({{ list.error }})</p>
      } @else if (!list.length) {
        <p class="extra-note muted">None listed on both platforms.</p>
      } @else {
        @for (k of kinds(list); track k.kind) {
          @let kindOpen = isExpanded('kind|' + group + '|' + k.kind, false);
          <button type="button" class="kind-head" [attr.aria-expanded]="kindOpen" (click)="toggle('kind|' + group + '|' + k.kind, false)">
            <svg width="9" height="9" viewBox="0 0 10 10" aria-hidden="true" [class.open]="kindOpen"><path d="M3 1.5 7 5l-4 3.5" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" /></svg>
            {{ k.kind }} <span class="muted">({{ k.markets.length }})</span>
          </button>
          @if (kindOpen) {
            @for (m of k.markets; track m.symbol) {
              @let mhot = heatIn(m, k.markets);
              <button type="button" role="option" class="game extra" [attr.aria-selected]="m.symbol === symbol()" (click)="pick(m.symbol)"
                      [style.border-left-color]="color(mhot)">
                <span class="symbol">{{ m.symbol }}</span>
                <span class="title">{{ m.title }}</span>
                <span class="heat" [style.background]="color(mhot)" [style.color]="ink(mhot)" [title]="count(m.volume) + ' contracts traded on Kalshi'">
                  <span class="bar" aria-hidden="true">{{ bar(mhot) }}</span>{{ count(m.volume) }}
                </span>
              </button>
            }
          }
        }
      }
    </ng-template>
  `,
  styles: `
    :host { position: relative; display: inline-block; }
    .current {
      display: inline-flex;
      gap: 0.5rem;
      align-items: center;
      min-width: 18rem;
      padding: 0.45rem 0.6rem;
      border: 1px solid var(--line);
      border-radius: 6px;
      background: var(--surface);
      color: var(--text);
      font: inherit;
      text-align: left;
      cursor: pointer;
    }
    .current svg { margin-left: auto; }
    .menu {
      position: absolute;
      z-index: 20;
      top: calc(100% + 4px);
      left: 0;
      width: max(100%, 46rem);
      overflow-x: hidden;
      max-height: 70vh;
      overflow-y: auto;
      padding: 0.3rem;
      border: 1px solid var(--line);
      border-radius: 8px;
      background: var(--bg, var(--surface));
      box-shadow: 0 8px 24px rgb(0 0 0 / 18%);
    }
    .group-head, .game {
      display: flex;
      gap: 0.5rem;
      align-items: center;
      width: 100%;
      padding: 0.35rem 0.5rem;
      border: 0;
      border-radius: 5px;
      background: none;
      color: var(--text);
      font: inherit;
      text-align: left;
      cursor: pointer;
    }
    .group-head { font-weight: 700; }
    .group-head svg { transition: transform 0.12s; }
    .group-head svg.open { transform: rotate(90deg); }
    .game { padding-left: 1rem; border-left: 4px solid transparent; font-size: 0.875rem; }
    .row { display: flex; align-items: center; }
    .row .game { flex: 1; min-width: 0; }
    .more-arrow, .kind-head {
      display: inline-flex;
      gap: 0.35rem;
      align-items: center;
      border: 0;
      border-radius: 4px;
      background: none;
      color: var(--text);
      font: inherit;
      cursor: pointer;
    }
    .more-arrow { justify-content: center; width: 1.4rem; height: 1.6rem; margin-left: 0.4rem; padding: 0; }
    .more-arrow svg, .kind-head svg { transition: transform 0.12s; }
    .more-arrow svg.open, .kind-head svg.open { transform: rotate(90deg); }
    .more-arrow:hover, .kind-head:hover { background: var(--surface); }
    .day-head {
      display: flex;
      gap: 0.4rem;
      align-items: center;
      width: calc(100% - 0.8rem);
      margin-left: 0.8rem;
      padding: 0.3rem 0.4rem;
      border: 0;
      border-radius: 4px;
      background: none;
      color: var(--text);
      font: inherit;
      font-size: 0.8125rem;
      font-weight: 600;
      text-align: left;
      cursor: pointer;
    }
    .day-head:hover { background: var(--surface); }
    .day-head svg { transition: transform 0.12s; }
    .day-head svg.open { transform: rotate(90deg); }
    .day-head .range { font-weight: 400; font-variant-numeric: tabular-nums; }
    .slot { margin: 0.25rem 0 0.1rem 2rem; font-size: 0.6875rem; font-weight: 700; letter-spacing: 0.04em; text-transform: uppercase; }
    .row.is-expired .game { opacity: 0.75; }
    .group.expired { margin-top: 0.3rem; border-top: 1px solid var(--line); padding-top: 0.3rem; }
    .kind-head { width: calc(100% - 2.2rem); margin-left: 2.2rem; padding: 0.25rem 0.4rem; font-size: 0.8125rem; font-weight: 600; text-align: left; }
    .game.extra { width: calc(100% - 2.8rem); margin-left: 2.8rem; font-size: 0.8125rem; }
    .game.extra .symbol { min-width: 14rem; }
    .extra-note { margin: 0.2rem 0 0.3rem 2.6rem; font-size: 0.8125rem; }
    /* Retro heat: a green-screen block bar and count, square, in a monospace font. */
    .heat {
      display: inline-flex;
      flex: none;
      gap: 0.35rem;
      align-items: center;
      justify-content: space-between;
      min-width: 6.5rem;
      margin-left: auto;
      padding: 0.05rem 0.4rem;
      border: 1px solid #123f22;
      border-radius: 0;
      font-family: ui-monospace, 'Cascadia Mono', Consolas, 'Courier New', monospace;
      font-size: 0.6875rem;
      font-weight: 700;
      letter-spacing: 0.02em;
      text-align: right;
    }
    .heat .bar { letter-spacing: 0; }
    .game .symbol { min-width: 9rem; font-weight: 600; }
    .game .game-name { font-weight: 600; }
    .game .title { flex: 1; min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .game .when { font-size: 0.75rem; white-space: nowrap; }
    .game .live { color: var(--text); font-weight: 600; font-variant-numeric: tabular-nums; }
    .group-head:hover, .game:hover { background: var(--surface); }
    .game[aria-selected='true'] { background: color-mix(in srgb, var(--accent) 14%, transparent); }
  `,
})
export class MarketPicker {
  readonly games = input.required<TradedGame[]>();
  readonly symbol = input<string | null>(null);
  readonly loading = input(false);
  /** The contract on show (a game's or an extra market), for the button. */
  readonly current = input<GameInfo | null>(null);
  /** Each game's (by its id) and Bitcoin's extra markets, once asked for with `expand`. */
  readonly extras = input<Record<string, ExtraList>>({});
  readonly expand = output<string>();
  /** Games that finished in the last day (Expired events), with their final scores. */
  readonly expired = input<(TradedGame & { expired?: boolean; score?: GameScore | null })[]>([]);
  protected readonly expiredGroups = computed(() => groupGames(this.expired()));
  protected readonly days = byDay;
  protected readonly dayName = dayName;
  protected readonly btc = BTC;
  protected readonly soccer = SOCCER;
  protected readonly kinds = byKind;
  /** Live scores by symbol: shown instead of the start time once a game has begun. */
  readonly scores = input<Record<string, GameScore>>({});
  protected readonly scoreLine = scoreLine;
  protected readonly timeLine = timeLine;
  readonly choose = output<string>();

  protected readonly open = signal(false);
  private readonly toggled = signal<Record<string, boolean>>({});
  private readonly host = inject(ElementRef<HTMLElement>);

  protected readonly groups = computed(() => groupGames(this.games()));
  private readonly volumes = computed(() => this.games().map((g) => g.volume));
  protected readonly color = heatColor;
  protected readonly ink = heatText;
  protected readonly bar = heatBar;
  protected readonly count = shortCount;

  protected heatOf(game: TradedGame): number {
    return heat(game.volume, this.volumes());
  }

  /** A game's live score, or a finished one's final score. */
  protected scoreOf(game: TradedGame & { score?: GameScore | null }): GameScore | null {
    return game.score ?? this.scores()[game.symbol] ?? null;
  }

  /** A day starts open if the contract on show is on it, or it's the league's first day and the
   * contract on show isn't in this league. */
  protected dayDefault(day: GameDay, first: boolean, leagueGames: TradedGame[]): boolean {
    const symbol = this.chosen()?.symbol;
    const onShow = day.slots.some((slot) => slot.games.some((g) => g.symbol === symbol));
    return onShow || (first && !leagueGames.some((g) => g.symbol === symbol));
  }
  protected readonly chosen = computed(() => this.games().find((g) => g.symbol === this.symbol()) ?? this.current());

  /** Whether a league (by default: the contract on show's), game, kind or Bitcoin is open. */
  protected isExpanded(key: string, byDefault?: boolean): boolean {
    const chosen = this.chosen();
    return this.toggled()[key] ?? byDefault ?? (chosen ? league(chosen) === key : true);
  }

  protected toggle(key: string, byDefault?: boolean): void {
    this.toggled.update((t) => ({ ...t, [key]: !this.isExpanded(key, byDefault) }));
  }

  /** Open or close a game's (or Bitcoin's) extra markets, asking for them the first time. */
  protected openExtras(key: string, group: string): void {
    this.toggle(key, false);
    if (this.isExpanded(key, false)) {
      this.expand.emit(group);
    }
  }

  protected isError(list: ExtraList): list is { error: string } {
    return typeof list === 'object' && !Array.isArray(list);
  }

  protected heatIn(market: ExtraMarket, list: ExtraMarket[]): number {
    return heat(market.volume, list.map((m) => m.volume));
  }

  protected pick(symbol: string): void {
    this.choose.emit(symbol);
    this.open.set(false);
  }

  @HostListener('document:click', ['$event'])
  protected outside(event: MouseEvent): void {
    if (this.open() && !this.host.nativeElement.contains(event.target as Node)) {
      this.open.set(false);
    }
  }

  @HostListener('document:keydown.escape')
  protected escape(): void {
    this.open.set(false);
  }
}
