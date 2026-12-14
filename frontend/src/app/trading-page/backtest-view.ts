import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, OnDestroy, OnInit, output, signal } from '@angular/core';

export interface Summary {
  net: number;
  fees: number;
  fills: number;
  contracts: number;
  unhedged: number;
  unhedged_pnl: number;
  max_drawdown: number;
  placed: number;
  pulled: number;
}

export interface Tried {
  values: Record<string, number | null>;
  train: Summary;
  test: Summary | null;
  train_score: number;
  test_score: number | null;
}

interface Bucket { from: number; to: number; fills: number; net: number; per_fill: number; markout_5s: number | null; unhedged: number }
interface Finding { feature: string; buckets: Bucket[]; spread: number }

interface ScopeResult {
  units: number;
  train_units: number;
  test_units: number;
  min_fills: number;
  current: Tried;
  best: Tried;
  tried: Tried[];
}

interface LeagueResult extends Partial<ScopeResult> {
  own: boolean;
  why: string;
  group_test_score?: number;
}

export interface FamilyResult extends ScopeResult {
  leagues: Record<string, LeagueResult>;
  findings: Finding[];
  best_all: Summary;
  trade_prints: number;
}

export interface Job {
  id: string;
  state: 'starting' | 'loading' | 'running' | 'done' | 'failed';
  started: number;
  finished?: number;
  done: number;
  total: number | null;
  params: { families: string[] | null; keys: string[] | null; count: number; fill_model: string; delays: Record<string, number> };
  error?: string;
  results?: Record<string, FamilyResult>;
  units?: { key: string; label: string; family: string; sub: string | null; ticks: number; trades: number }[];
}

interface Overview {
  recordings: { id: number; kind: string; kalshi_id: string; label: string | null; first: string; last: string; rows: number }[];
  space: Record<string, (number | null)[]>;
  fill_models: string[];
  delays: { place: number; cancel: number; hedge: number };
  min_league_units: number;
  families: string[];
  jobs: Job[];
}

/** Each setting the search can try: its name on the settings tab. */
export const SETTING_NAMES: Record<string, string> = {
  rest_edge_cents: 'Edge ¢', worst_hedge_cents: 'Worst hedge ¢', rest_hold_cents: 'Hold ¢', min_rest_ms: 'Least rest ms',
  fast_move_cents: 'Fast move ¢', fast_seconds: 'Fast window s', fast_pause_seconds: 'Fast pause s', rest_min_depth: 'Least Kalshi depth ×',
  min_bid_cents: 'Lowest bid ¢', max_ask_cents: 'Highest ask ¢',
  inplay_edge_cents: 'In-play edge ¢', inplay_quantity: 'In-play quantity', edge_per_move: 'Edge per ¢ moved', edge_per_spread: 'Edge per ¢ of spread',
  late_edge_cents: 'Near-settlement edge ¢', late_seconds: 'Near settlement within s', depth_share: "Share of Kalshi's depth",
  max_imbalance: 'Most book lean ×', fill_cooldown_seconds: 'Cooldown after a fill s', market_loss_limit: 'Market loss limit $',
};
const FAMILY_NAMES: Record<string, string> = { football: 'Football', basketball: 'Basketball', hockey: 'Hockey', tennis: 'Tennis', soccer: 'Soccer', btc: 'BTC' };
const FEATURE_NAMES: Record<string, string> = {
  price_cents: 'Order price ¢', kalshi_spread_cents: 'Kalshi spread ¢', polymarket_spread_cents: 'Polymarket spread ¢',
  kalshi_move_2s_cents: 'Kalshi move, last 2 s ¢', kalshi_move_10s_cents: 'Kalshi move, last 10 s ¢', polymarket_move_10s_cents: 'Polymarket move, last 10 s ¢',
  kalshi_hedge_depth: 'Kalshi depth to hedge on', polymarket_top_size: 'Polymarket size at the touch', rested_seconds: 'Rested before filling, s',
  edge_vs_kalshi_mid_cents: "Edge vs Kalshi's mid ¢", minutes_in: 'Minutes into the recording', minutes_to_settle: 'Minutes to settlement',
};
/** Suggested settings to put on the settings tab: scope (group, Bitcoin's family, league) -> setting -> value (null: off). */
export type Suggestion = Record<string, Record<string, number | null>>;

/**
 * The Backtest tab: replays the recorder tab's recordings through the resting-order code with many
 * settings (a search, run by the server as a process of its own), and shows which do best for each
 * instrument group and league, risk-adjusted, on games held back; and what the market looked like
 * when fills lost (findings: ideas for new settings). "Apply" puts the suggestion on the settings tab to review.
 */
@Component({
  selector: 'app-backtest-view',
  imports: [DatePipe, DecimalPipe],
  styleUrl: './sheet.css',
  template: `
    <div class="backtest">
      <p class="muted intro">
        Replays the recorded games and Bitcoin markets as if the auto trader had been resting orders on them, with each group of settings tried:
        orders rest only once placing reaches Polymarket, can fill until a cancel lands, and are hedged on Kalshi after a round trip.
        Each group is searched on its older recordings and judged on the newest, held back. Score: net P/L, less half the worst drawdown
        and 10¢ a contract left unhedged (valued at closing it then, not at how the game ended).
      </p>
      @if (overview(); as ov) {
        <section class="setup" aria-labelledby="bt-setup">
          <h3 id="bt-setup">Search</h3>
          <div class="row">
            <span class="label">Groups</span>
            @for (f of ov.families; track f) {
              <label><input type="checkbox" [checked]="families().has(f)" (change)="toggle(families, f)" />
                {{ familyName(f) }} <span class="muted">({{ recorded()[f] ?? 0 }})</span></label>
            }
          </div>
          <div class="row">
            <span class="label">Settings to search</span>
            @for (k of keys(ov); track k) {
              <label [title]="'Tries: ' + valuesText(ov.space[k])"><input type="checkbox" [checked]="searched().has(k)" (change)="toggle(searched, k)" /> {{ settingName(k) }}</label>
            }
          </div>
          <div class="row">
            <label>Settings tried a group <input type="number" min="1" max="500" [value]="count()" (change)="count.set(+$any($event.target).value)" /></label>
            <label title="How a resting order is judged filled">Fills from
              <select [value]="fillModel()" (change)="fillModel.set($any($event.target).value)">
                <option value="trades">Trades and books</option>
                <option value="touch">Books: the price reached</option>
                <option value="through">Books: a cent past it</option>
              </select>
            </label>
            <label title="A resting order's placing reaching Polymarket">Place ms <input type="number" min="0" max="10000" [value]="delays().place" (change)="setDelay('place', $any($event.target).value)" /></label>
            <label title="A cancel reaching Polymarket (the order can fill until then)">Cancel ms <input type="number" min="0" max="10000" [value]="delays().cancel" (change)="setDelay('cancel', $any($event.target).value)" /></label>
            <label title="A fill seen and its hedge reaching Kalshi">Hedge ms <input type="number" min="0" max="10000" [value]="delays().hedge" (change)="setDelay('hedge', $any($event.target).value)" /></label>
            <button type="button" class="start" [disabled]="busy() || running() || !families().size" (click)="start()">Start search</button>
            @if (running(); as j) { <button type="button" (click)="stop(j.id)">Stop</button> }
          </div>
          <p class="muted small">Order times start at the latency tab's medians for live orders where it has them. Trades are recorded from Dec 14 on: older recordings only have books, which find far fewer fills.</p>
          @if (error()) { <p class="error" role="alert">{{ error() }}</p> }
        </section>
        @if (ov.jobs.length) {
          <div class="row jobs">
            <span class="label">Searches</span>
            @for (j of ov.jobs; track j.id) {
              <button type="button" class="link" [class.on]="job()?.id === j.id" (click)="open(j.id)">
                {{ j.started * 1000 | date: 'MMM d, h:mm a' }} · {{ j.state }}
              </button>
            }
          </div>
        }
      } @else if (error()) {
        <p class="error" role="alert">{{ error() }}</p>
      } @else {
        <p class="muted">Loading…</p>
      }

      @if (job(); as j) {
        @if (j.state !== 'done') {
          <div class="progress" role="status">
            {{ j.state === 'failed' ? 'Failed: ' + j.error : j.state === 'running' ? 'Searching' : j.state === 'loading' ? 'Loading the recordings' : 'Starting' }}
            @if (j.total) { · {{ j.done }} of {{ j.total }} runs <progress [value]="j.done" [max]="j.total"></progress> }
          </div>
        }
        @if (results().length) {
          <details class="guide">
            <summary>How to read these tables</summary>
            <p>Each group's recordings are split in two. <strong>Searched on</strong>: its older recordings (about 70%), where every set of settings is tried and
              the top 5 become finalists. <strong>Held back</strong>: its newest recordings (about 30%), which the search never picks on alone; they only choose
              among the finalists, so they're a fairer test (settings that did well on the older games by luck tend to slip here). A suggestion also needs
              at least 10 fills where searched; without one that qualifies and beats them, the current settings stay.</p>
            <dl>
              @for (row of rowGuide; track row.name) { <dt>{{ row.name }}</dt><dd>{{ row.what }}</dd> }
            </dl>
            <dl>
              @for (c of columns; track c.name) { <dt>{{ c.name }}</dt><dd>{{ c.what }}</dd> }
            </dl>
            <p>Above each table: how many recordings were searched on and held back, and how many Polymarket trades were recorded. With none,
              fills can only be read from the order book, so the numbers are thin.</p>
          </details>
        }
        @for (r of results(); track r.family) {
          @let res = r.result;
          <section class="family" [attr.aria-label]="familyName(r.family) + ' results'">
            <h3>{{ familyName(r.family) }} <span class="muted">{{ res.units }} recorded ({{ res.train_units }} searched on, {{ res.test_units }} held back) · {{ res.trade_prints }} Polymarket trades recorded</span></h3>
            <table class="sheet compare">
              <thead>
                <tr><th scope="col" class="name"></th>
                  @for (c of columns; track c.name) { <th scope="col" [title]="c.what">{{ c.name }}</th> }
                </tr>
              </thead>
              <tbody>
                @for (row of compareRows(res); track row.name) {
                  <tr [class.best]="row.best">
                    <th scope="row" class="name" [title]="row.what">{{ row.name }}</th>
                    <td>{{ row.score == null ? '–' : (row.score | number: '1.2-2') }}</td>
                    @if (row.s; as s) {
                      <td [class]="tone(s.net)">{{ s.net | number: '1.2-2' }}</td><td>{{ s.fills }}</td><td>{{ s.contracts | number: '1.0-0' }}</td>
                      <td>{{ s.unhedged | number: '1.0-0' }}</td><td>{{ s.max_drawdown | number: '1.2-2' }}</td><td>{{ s.placed }}</td>
                    } @else { <td colspan="6" class="muted">none held back</td> }
                  </tr>
                }
              </tbody>
            </table>
            @let changes = changed(res.best.values);
            @if (changes.length) {
              <p><strong>Suggested for {{ familyName(r.family) }}:</strong>
                @for (c of changes; track c.key) { <span class="pill">{{ settingName(c.key) }} {{ shown(c.value) }}</span> }
              </p>
            } @else {
              <p class="muted">Nothing tried beat the current settings on the units held back, among those with {{ res.min_fills }} or more fills where searched (fewer is too little to go on, and trading nothing would otherwise win whenever trading loses).</p>
            }
            @for (l of leagues(res); track l.id) {
              @let own = l.r.own && l.r.best ? changed(l.r.best.values) : [];
              <p class="league">
                <strong>{{ subName(l.id) }}</strong>: {{ l.r.why }}
                @for (c of own; track c.key) { <span class="pill">{{ settingName(c.key) }} {{ shown(c.value) }}</span> }
                @if (own.length) {
                  <button type="button" class="apply-sub" (click)="applySub(l.id, l.r.best!.values)"
                          [title]="'Puts these on ' + subName(l.id) + ' alone on the settings tab, unsaved'">Apply to {{ subName(l.id) }}</button>
                } @else if (changes.length && l.r.best) {
                  <button type="button" class="apply-sub" (click)="applySub(l.id, res.best.values)"
                          [title]="groupToSubTitle(r.family, l.id)">
                    Apply {{ familyName(r.family) }}'s to {{ subName(l.id) }} only</button>
                }
              </p>
            }
            @if (changes.length || ownLeagues(res).length) {
              <button type="button" class="apply" (click)="applyFamily(r.family, res)">Apply to the settings tab</button>
              <span class="muted small">Puts these on the settings tab, unsaved, to look over and Submit.</span>
            }
            @if (res.findings.length) {
              <details class="findings">
                <summary>What the market looked like when fills won or lost (ideas for new settings)</summary>
                <p class="muted small">The suggested settings' fills, split into four equal groups by each measure, most different first. A measure whose groups differ a lot in P/L per fill could be worth a setting (for example: skip while Kalshi's spread is wide). 5 s markout: the fill's P/L against Kalshi's mid 5 s later.</p>
                @for (f of res.findings.slice(0, 6); track f.feature) {
                  <table class="sheet finding">
                    <caption>{{ featureName(f.feature) }}</caption>
                    <thead><tr><th scope="col">From</th><th scope="col">To</th><th scope="col">Fills</th><th scope="col">Net $</th><th scope="col">Per fill $</th><th scope="col">5 s markout $</th><th scope="col">Unhedged</th></tr></thead>
                    <tbody>
                      @for (b of f.buckets; track b.from) {
                        <tr><td>{{ b.from }}</td><td>{{ b.to }}</td><td>{{ b.fills }}</td><td [class]="tone(b.net)">{{ b.net | number: '1.2-2' }}</td>
                          <td [class]="tone(b.per_fill)">{{ b.per_fill | number: '1.3-3' }}</td><td>{{ b.markout_5s == null ? '–' : (b.markout_5s | number: '1.3-3') }}</td><td>{{ b.unhedged }}</td></tr>
                      }
                    </tbody>
                  </table>
                }
              </details>
            } @else {
              <p class="muted small">Too few fills to say what separates winning fills from losing ones.</p>
            }
          </section>
        }
      }
    </div>
  `,
  styles: `
    .backtest { display: grid; gap: 0.75rem; margin-top: 1rem; font-size: 0.85rem; }
    .intro { max-width: 70rem; margin: 0; }
    .setup, .family { border: 1px solid var(--line, var(--border)); border-radius: 6px; padding: 0.6rem 0.8rem; }
    h3 { margin: 0 0 0.4rem; font-size: 0.95rem; }
    h3 .muted { font-weight: 400; font-size: 0.8rem; }
    .row { display: flex; flex-wrap: wrap; gap: 0.4rem 0.9rem; align-items: center; margin: 0.3rem 0; }
    .label { font-weight: 600; min-width: 9rem; }
    input[type=number] { width: 5rem; }
    .start { font-weight: 700; }
    .jobs .on { font-weight: 700; text-decoration: underline; }
    progress { vertical-align: middle; width: 12rem; }
    .compare tr.best th, .compare tr.best td { font-weight: 700; }
    .pill { display: inline-block; margin: 0 0.3rem 0.2rem 0; padding: 0 0.4rem; border-radius: 3px; background: color-mix(in srgb, #257de0 18%, transparent); }
    .league { margin: 0.2rem 0; }
    .apply { font-weight: 700; margin-right: 0.5rem; }
    .apply-sub { margin-left: 0.4rem; font-size: 0.8rem; }
    .findings { margin-top: 0.5rem; }
    .guide { border: 1px solid var(--line, var(--border)); border-radius: 6px; padding: 0.4rem 0.8rem; }
    .guide summary { cursor: pointer; font-weight: 600; }
    .guide p { max-width: 70rem; }
    .guide dl { display: grid; grid-template-columns: max-content 1fr; gap: 0.2rem 0.8rem; margin: 0.5rem 0; max-width: 70rem; }
    .guide dt { font-weight: 600; }
    .guide dd { margin: 0; }
    .finding { margin: 0.4rem 0; width: auto; }
    .finding caption { text-align: left; font-weight: 600; }
    .small { font-size: 0.78rem; }
    .pos { color: #00a36c; }
    .neg { color: #e5484d; }
  `,
})
export class BacktestView implements OnInit, OnDestroy {
  /** "Apply": settings to put on the settings tab. */
  readonly apply = output<Suggestion>();

  protected readonly overview = signal<Overview | null>(null);
  protected readonly job = signal<Job | null>(null);
  protected readonly error = signal('');
  protected readonly busy = signal(false);
  protected readonly families = signal(new Set<string>());
  protected readonly searched = signal(new Set<string>());
  protected readonly count = signal(60);
  protected readonly fillModel = signal('trades');
  protected readonly delays = signal({ place: 120, cancel: 120, hedge: 250 });
  private timer?: ReturnType<typeof setInterval>;

  protected readonly running = computed(() => {
    const j = this.job();
    return j && ['starting', 'loading', 'running'].includes(j.state) ? j : null;
  });
  /** Recordings by family (games; Bitcoin's recordings), for the group boxes. */
  protected readonly recorded = computed(() => {
    const counts: Record<string, number> = {};
    for (const r of this.overview()?.recordings ?? []) {
      const f = r.kind === 'btc' ? 'btc' : familyOf(r.kalshi_id);
      if (f) {
        counts[f] = (counts[f] ?? 0) + 1;
      }
    }
    return counts;
  });
  protected readonly results = computed(() => Object.entries(this.job()?.results ?? {}).map(([family, result]) => ({ family, result })));

  ngOnInit(): void {
    void this.load();
  }

  ngOnDestroy(): void {
    clearInterval(this.timer);
  }

  async load(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/backtest');
      const body = await response.json().catch(() => null);
      if (!response.ok || !body) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      const first = !this.overview();
      this.overview.set(body as Overview);
      if (first) {
        const ov = body as Overview;
        this.families.set(new Set(ov.families.filter((f) => this.recorded()[f])));
        this.searched.set(new Set(Object.keys(ov.space)));
        this.delays.set({ place: Math.round(ov.delays.place * 1000), cancel: Math.round(ov.delays.cancel * 1000), hedge: Math.round(ov.delays.hedge * 1000) });
        if (ov.jobs.length) {
          await this.open(ov.jobs[0].id);
        }
      }
    } catch (error) {
      this.error.set(`Couldn't read the backtests (${(error as Error).message})`);
    }
  }

  protected async open(id: string): Promise<void> {
    clearInterval(this.timer);
    await this.read(id);
    if (this.running()) {
      this.timer = setInterval(() => void this.read(id), 2000);
    }
  }

  private async read(id: string): Promise<void> {
    try {
      const response = await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(id)}`);
      if (response.ok) {
        this.job.set((await response.json()) as Job);
        if (!this.running()) {
          clearInterval(this.timer);
          void this.load();
        }
      }
    } catch { /* tried again shortly */ }
  }

  protected async start(): Promise<void> {
    this.busy.set(true);
    this.error.set('');
    try {
      const d = this.delays();
      const response = await fetch('/api/predictions/trading/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ families: [...this.families()], keys: [...this.searched()], count: this.count(), fill_model: this.fillModel(),
          delays: { place: d.place / 1000, cancel: d.cancel / 1000, hedge: d.hedge / 1000 } }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.error.set(typeof body.detail === 'string' ? body.detail : `Not started (HTTP ${response.status})`);
        return;
      }
      await this.load();
      await this.open((body as Job).id);
    } finally {
      this.busy.set(false);
    }
  }

  protected async stop(id: string): Promise<void> {
    await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(id)}`, { method: 'DELETE' }).catch(() => null);
    await this.read(id);
  }

  protected toggle(set: ReturnType<typeof signal<Set<string>>>, value: string): void {
    const next = new Set(set());
    if (!next.delete(value)) {
      next.add(value);
    }
    set.set(next);
  }

  protected setDelay(which: 'place' | 'cancel' | 'hedge', value: string): void {
    this.delays.set({ ...this.delays(), [which]: Math.max(0, Math.min(10_000, +value || 0)) });
  }

  protected keys(ov: Overview): string[] {
    return Object.keys(ov.space);
  }

  /** What each row of a group's table is (its tooltip, and the guide above the tables). */
  protected readonly rowGuide = [
    { name: 'Current, searched on', what: 'Your saved settings, replayed on the older recordings.' },
    { name: 'Suggested, searched on', what: 'The suggested settings on the same older recordings. Usually better here, partly because they were picked here.' },
    { name: 'Current, held back', what: 'Your saved settings on the newest recordings.' },
    { name: 'Suggested, held back', what: "The suggested settings on the newest recordings: the row to compare with \"Current, held back\". A suggestion that wins only on the older recordings is one to doubt." },
  ];

  /** What each column means. */
  protected readonly columns = [
    { name: 'Score', what: 'Net $, less half the drawdown, less 10¢ for each contract left unhedged. Higher is better: what the search ranks by.' },
    { name: 'Net $', what: "Profit or loss after fees. Hedged fills earn the gap between Polymarket's and Kalshi's prices; contracts left unhedged are valued at selling or buying them back on Kalshi then, not at how the game ended." },
    { name: 'Fills', what: 'How many times a resting Polymarket order filled, in whole or in part.' },
    { name: 'Contracts', what: 'The contracts those fills came to.' },
    { name: 'Unhedged', what: "Contracts the Kalshi hedge couldn't cover within the worst-hedge limit, after the hedge's delay: the risk." },
    { name: 'Drawdown $', what: "The biggest fall in running P/L within one recording (the worst recording's)." },
    { name: 'Orders placed', what: 'Resting orders sent to Polymarket, each re-place after a cancel included: how busy the settings are, and with the order delays, how much time orders spend in flight.' },
  ];

  protected compareRows(r: ScopeResult): { name: string; what: string; score: number | null; s: Summary | null; best: boolean }[] {
    const [a, b, c, d] = this.rowGuide;
    return [
      { ...a, score: r.current.train_score, s: r.current.train, best: false },
      { ...b, score: r.best.train_score, s: r.best.train, best: false },
      { ...c, score: r.current.test_score, s: r.current.test, best: false },
      { ...d, score: r.best.test_score, s: r.best.test, best: true },
    ];
  }

  protected changed(values: Record<string, number | null>): { key: string; value: number | null }[] {
    return Object.entries(values).map(([key, value]) => ({ key, value }));
  }

  protected leagues(r: FamilyResult): { id: string; r: LeagueResult }[] {
    return Object.entries(r.leagues).map(([id, l]) => ({ id, r: l }));
  }

  protected ownLeagues(r: FamilyResult): string[] {
    return Object.entries(r.leagues).filter(([, l]) => l.own).map(([id]) => id);
  }

  protected applyFamily(family: string, r: FamilyResult): void {
    const suggestion: Suggestion = {};
    if (Object.keys(r.best.values).length) {
      suggestion[family] = { ...r.best.values };
    }
    for (const [id, l] of Object.entries(r.leagues)) {
      if (l.own && l.best) {
        suggestion[id] = { ...l.best.values };
      }
    }
    this.apply.emit(suggestion);
  }

  protected groupToSubTitle(family: string, id: string): string {
    return `Puts ${this.familyName(family)}'s suggestion on ${this.subName(id)} alone on the settings tab, unsaved (the rest of ${this.familyName(family)} as it is)`;
  }

  /** Only one sub group's (a league's, or one of Bitcoin's): put on the settings tab, its group as it is. */
  protected applySub(id: string, values: Record<string, number | null>): void {
    this.apply.emit({ [id]: { ...values } });
  }

  /** A sub group's name: Bitcoin's three, a league ("basketball.nba" -> "NBA"), else its id. */
  protected subName(id: string): string {
    const btc: Record<string, string> = { btc_daily: 'BTC daily', btc_hourly: 'BTC hourly', btc_15m: 'BTC 15 minute' };
    if (btc[id]) {
      return btc[id];
    }
    const league = id.includes('.') ? id.slice(id.indexOf('.') + 1) : id;
    return league.length <= 4 ? league.toUpperCase() : league.charAt(0).toUpperCase() + league.slice(1);
  }

  protected familyName(f: string): string {
    return FAMILY_NAMES[f] ?? f;
  }

  protected settingName(k: string): string {
    return SETTING_NAMES[k] ?? k;
  }

  protected featureName(f: string): string {
    return FEATURE_NAMES[f] ?? f;
  }

  protected shown(v: number | null): string {
    return v == null ? 'off' : String(v);
  }

  protected valuesText(values: (number | null)[]): string {
    return values.map((v) => (v == null ? 'off' : v)).join(', ');
  }

  protected tone(v: number): string {
    return v > 1e-9 ? 'pos' : v < -1e-9 ? 'neg' : '';
  }
}

/** A game recording's family, from its Kalshi event ticker. */
function familyOf(ticker: string | null): string | null {
  const t = ticker ?? '';
  if (/^KX(NFL|NCAAF)/.test(t)) return 'football';
  if (/^KX(NBA|NCAAMB|NCAAWB)/.test(t)) return 'basketball';
  if (t.startsWith('KXNHL')) return 'hockey';
  if (/^KX(ATP|WTA)/.test(t)) return 'tennis';
  return t ? 'soccer' : null;
}
