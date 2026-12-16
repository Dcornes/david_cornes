import { DatePipe, DecimalPipe, NgTemplateOutlet } from '@angular/common';
import { Component, computed, effect, OnDestroy, OnInit, output, signal, untracked } from '@angular/core';
import { SETTING_SECTIONS } from './settings-view';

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

/** A setting that made money on too few fills to suggest (backtest.rare_fills): a lead. */
export interface RareResult {
  values: Record<string, number | null>;
  summary: Summary;
  ran_on: number;
  of: number;
  trades?: { at: number; recording: string; market: string; action: string; price: number; quantity: number; hedged: number;
    hedge_price: number | null; fee: number; net: number }[];
}

export interface FamilyResult extends ScopeResult {
  rare?: RareResult[];
  /** A mega search's robustness summary of its result (backtest.mega_checks). */
  check?: Omit<CheckResult, 'values' | 'fill_model' | 'delays' | 'keys'> & { values?: Record<string, number | null> };
  leagues: Record<string, LeagueResult>;
  dropped_early?: number;
  findings: Finding[];
  best_all: Summary;
  trade_prints: number;
}

/** A robustness check's result (backtest.robustness): one set of settings, tried harder. */
export interface CheckResult {
  units: number;
  values: Record<string, number | null>;
  fill_model: string;
  delays: { place: number; cancel: number; hedge: number };
  keys: string[];
  summary: Summary & { score: number };
  stress: { name: string; summary: Summary & { score: number } }[];
  markets: { key: string; label: string; sub: string | null; start: number; seen: boolean; net: number; fills: number; unhedged: number; yours: number | null }[];
  steps: { key: string; value: number | null; below: Step | null; above: Step | null; verdict: 'steady' | 'sensitive' | 'fragile' | null }[];
  checks: { name: string; ok: boolean | null; text: string }[];
  unseen: { units: number; summary: (Summary & { score: number }) | null; yours: (Summary & { score: number }) | null };
}

interface Step { value: number | null; net: number; fills: number; score: number }

/** What a robustness check was asked: the group (and sub group), the settings over yours, the search they came from. */
export interface CheckAsk { family: string; sub: string | null; values: Record<string, number | null>; source: string | null }

export interface Job {
  id: string;
  state: 'queued' | 'starting' | 'loading' | 'running' | 'done' | 'failed';
  started: number;
  finished?: number;
  done: number;
  total: number | null;
  params: { families: string[] | null; keys: string[] | null; count: number; fill_model: string; delays: Record<string, number>; workers?: number | null; check?: CheckAsk | null; range?: 'wide' | 'normal' | 'fine';
    mega?: { sections: { name: string; keys: string[] }[]; passes: number } | null };
  /** A mega search's stage going: n of up to `of`, its section, its pass (none: the last ones). */
  stage?: { n: number; of: number; name: string; pass: number | null };
  /** A mega search's stages, as run (with its results). */
  mega?: MegaLog;
  error?: string;
  results?: Record<string, FamilyResult>;
  units?: { key: string; label: string; family: string; sub: string | null; ticks: number; trades: number }[];
  running_at?: number; // when its runs began (seconds since 1970)
  /** Run on recordings a search before it loaded, in the same process (none: read for it). */
  data_from?: number;
  /** Each group's result in brief (the list of searches). */
  groups?: Record<string, Headline>;
  /** Its description, as written here. */
  note?: string;
  /** A robustness check's result in brief (the list). */
  check?: { net: number | null; fills: number | null; passed: number; judged: number } | null;
}

/** A mega search's log (backtest.mega): each stage's search and what it kept, by group. */
export interface MegaLog {
  stages: { n: number; name: string; pass: number | null; keys: string[];
    groups: Record<string, { before: number | null; after: number | null; kept: Record<string, Record<string, number | null>>; tried: Record<string, number | null>; fills: number }> }[];
  searched_units: number;
  kept_units: number;
  passes: number;
}

/** A group's result in brief: the current settings' and the suggestion's net and fills where searched. */
export interface Headline {
  current_net: number | null;
  best_net: number | null;
  best_fills: number | null;
  changes: number;
}

interface Overview {
  recordings: { id: number; kind: string; kalshi_id: string; label: string | null; first: string; last: string; rows: number; in_progress?: boolean }[];
  space: Record<string, (number | null)[]>;
  fill_models: string[];
  delays: { place: number; cancel: number; hedge: number };
  /** The latency tab's medians for live orders now (shown beside the defaults). */
  measured_delays?: { place: number | null; cancel: number | null; hedge: number | null };
  min_league_units: number;
  max_workers: number;
  /** The most workers all searches use at once (a search waits its turn past it). */
  total_workers?: number;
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
const FAMILY_NAMES: Record<string, string> = { football: 'Football', basketball: 'Basketball', hockey: 'Hockey', tennis: 'Tennis', soccer: 'Soccer', btc: 'BTC',
  btc_15m: 'BTC 15 minute', btc_hourly: 'BTC hourly' };
/** Bitcoin's groups a search can take on alone: their markets only, their suggestion for them alone (not with all of BTC). */
const BTC_ALONE = ['btc_15m', 'btc_hourly'];
const FEATURE_NAMES: Record<string, string> = {
  price_cents: 'Order price ¢', kalshi_spread_cents: 'Kalshi spread ¢', polymarket_spread_cents: 'Polymarket spread ¢',
  kalshi_move_2s_cents: 'Kalshi move, last 2 s ¢', kalshi_move_10s_cents: 'Kalshi move, last 10 s ¢', polymarket_move_10s_cents: 'Polymarket move, last 10 s ¢',
  kalshi_hedge_depth: 'Kalshi depth to hedge on', polymarket_top_size: 'Polymarket size at the touch', rested_seconds: 'Rested before filling, s',
  edge_vs_kalshi_mid_cents: "Edge vs Kalshi's mid ¢", minutes_in: 'Minutes into the recording', minutes_to_settle: 'Minutes to settlement',
  fair_cents: "Bitcoin's fair value ¢", edge_vs_fair_cents: 'Edge vs fair value ¢',
};
/** Suggested settings to put on the settings tab: scope (group, Bitcoin's family, league) -> setting -> value (null: off). */
export type Suggestion = Record<string, Record<string, number | null>>;

/** A search's time left, in words, at its pace so far: '' until 1% is done or 20 s have passed. */
export function estimateLeft(done: number, total: number | null, runningAt: number | undefined, now: number): string {
  const elapsed = runningAt == null ? 0 : now - runningAt;
  if (!total || !runningAt || done <= 0 || elapsed <= 0 || (done < total / 100 && elapsed < 20)) {
    return 'working out the time left…';
  }
  const left = (elapsed / done) * Math.max(0, total - done);
  if (left < 60) {
    return 'under a minute left';
  }
  const minutes = Math.round(left / 60);
  return minutes < 60 ? `about ${minutes} min left` : `about ${Math.floor(minutes / 60)} h ${minutes % 60} min left`;
}

/** A group's result in a sentence or two: whether to apply the suggestion, and why. good: worth applying. */
export function verdictOf(res: FamilyResult): { text: string; good: boolean } {
  const money = (x: number) => (x < 0 ? '−$' : '$') + Math.abs(x).toFixed(2);
  const { current, best } = res;
  if (!Object.keys(best.values).length) {
    return { good: false, text: `Keep your settings: nothing tried beat them on the newest recordings, held back, among settings with ${res.min_fills ?? 10} or more fills.` };
  }
  const parts: string[] = [];
  if (best.test_score != null && current.test_score != null) {
    parts.push(`The suggestion scored ${money(best.test_score - current.test_score)} better than yours on the newest recordings, held back.`);
  }
  const thin = best.train.fills < 30;
  const loses = best.train.net < 0 || (best.test != null && best.test.net < 0);
  if (loses) {
    parts.push(best.train.net < 0
      ? `But it still loses money where searched (${money(best.train.net)}): I wouldn't apply it yet.`
      : `But it loses on the newest recordings (${money(best.test!.net)}): I wouldn't apply it yet.`);
  } else {
    parts.push(`It makes money on both the older and the newest recordings${thin ? '' : ': worth applying, then watching'}.`);
  }
  if (thin) {
    parts.push(`Only ${best.train.fills} fills where searched: a thin sample, so treat it with care.`);
  }
  return { good: !loses && !thin, text: parts.join(' ') };
}

const WORKERS_KEY = 'backtest-workers';

/** The workers last picked for a search (null: the most). */
function storedWorkers(): number | null {
  try {
    const n = Number(localStorage.getItem(WORKERS_KEY));
    return Number.isInteger(n) && n >= 1 ? n : null;
  } catch {
    return null;
  }
}

/**
 * The Backtest tab: replays the recorder tab's recordings through the resting-order code with many
 * settings (a search, run by the server as a process of its own), and shows which do best for each
 * instrument group and league, risk-adjusted, on games held back; and what the market looked like
 * when fills lost (findings: ideas for new settings). "Apply" puts the suggestion on the settings tab to review.
 */
@Component({
  selector: 'app-backtest-view',
  imports: [DatePipe, DecimalPipe, NgTemplateOutlet],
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
              <label><input type="checkbox" [checked]="families().has(f)" (change)="toggleFamily(f)" />
                {{ familyName(f) }} <span class="muted">({{ recorded()[f] ?? 0 }})</span></label>
            }
          </div>
          <div class="sections">
            <span class="label">Settings to search <span class="muted small">(the rest stay as you have them)</span></span>
            @for (sec of sections(ov); track sec.name) {
              @let on = sectionOn(sec.keys);
              <div class="row section">
                <label class="section-box" [title]="'Search every ' + sec.name + ' setting, or none of them'">
                  <input type="checkbox" [checked]="on === 'all'" [indeterminate]="on === 'some'" (change)="setSection(sec.keys, $any($event.target).checked)" />
                  <strong>{{ sec.name }}</strong></label>
                @for (k of sec.keys; track k) {
                  <label [title]="'Tries: ' + valuesText(ov.space[k])"><input type="checkbox" [checked]="searched().has(k)" (change)="toggle(searched, k)" /> {{ settingName(k) }}</label>
                }
              </div>
            }
          </div>
          <div class="row">
            <label>Settings tried a group <input type="number" min="1" max="500" [value]="count()" (change)="count.set(+$any($event.target).value)" /></label>
            <label title="Processes the search runs on, each holding every recording (about 2 GB each with Bitcoin's). Fewer: slower, but more CPU and memory left for the auto trader: try 2 or 3 while trading live.">
              Workers <input type="number" min="1" [max]="cap()" [value]="workers() ?? cap()" (change)="setWorkers(+$any($event.target).value, cap())" />
              <span class="muted small">of {{ cap() }}</span>
            </label>
            <label title="The most workers all searches use at once: past it, a search waits for others to finish">
              Total workers, all searches <input type="number" class="total-workers" min="1" [max]="ov.max_workers" [value]="cap()"
                (change)="setTotal(+$any($event.target).value, ov.max_workers)" />
              <span class="muted small">of {{ ov.max_workers }}</span>
            </label>
            <label title="Leaves out games still being recorded, and Bitcoin markets that haven't closed yet: half-recorded ones would land among the newest, held back, and sway the pick">
              <input type="checkbox" [checked]="skipInProgress()" (change)="skipInProgress.set($any($event.target).checked)" /> Skip recordings still in progress
              @if (inProgress()) { <span class="muted small">({{ inProgress() }} now)</span> }
            </label>
            <label [title]="rangeHelp">Values tried
              <select class="range" [value]="range()" (change)="range.set($any($event.target).value)">
                <option value="wide">Wide: the far ends too</option>
                <option value="normal">Normal</option>
                <option value="fine">Fine tune: close to yours</option>
              </select>
            </label>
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
            <label class="note-box">Description <input type="text" class="new-note" maxlength="300" placeholder="optional: what this search is for"
              [value]="note()" (input)="note.set($any($event.target).value)" /></label>
            <button type="button" class="start" [disabled]="busy() || !families().size" (click)="start()"
                    [title]="'Starts once its workers are free (' + freeWorkers() + ' of ' + cap() + ' free now); until then it waits its turn'">
              {{ startLabel() }}</button>
            <span class="mega-box">
              <button type="button" class="mega" [disabled]="busy() || !families().size || !searched().size" (click)="startMega()"
                      [title]="megaHelp">Mega search</button>
              <label title="Times through every section; it stops early once a pass changes nothing">passes
                <input type="number" min="1" max="5" class="passes" [value]="passes()" (change)="setPasses($any($event.target).value)" /></label>
            </span>
          </div>
          <p class="muted small">Order times start at the slow end of live orders (the slow ones are those picked off)@if (ov.measured_delays; as m) {@if (m.place != null || m.cancel != null || m.hedge != null) {; live orders' medians on the latency tab now: {{ msOf(m.place) }} / {{ msOf(m.cancel) }} / {{ msOf(m.hedge) }} ms}}. Trades are recorded from Dec 14 on: older recordings only have books, which find far fewer fills.</p>
          @if (error()) { <p class="error" role="alert">{{ error() }}</p> }
        </section>
        @if (ov.jobs.length) {
          <section class="runs" aria-labelledby="bt-runs">
            <h3 id="bt-runs">Searches run</h3>
            <table class="sheet runs-table">
              <thead>
                <tr><th scope="col">Started</th><th scope="col">Description</th><th scope="col">Groups</th><th scope="col" title="Settings tried a group, besides yours">Tried</th>
                  <th scope="col">Workers</th><th scope="col">Took</th><th scope="col">State</th>
                  <th scope="col" title="Net $ where searched: your settings → the suggestion (its fills)">Results</th><th scope="col"></th></tr>
              </thead>
              <tbody>
                @for (j of ov.jobs; track j.id) {
                  <tr [class.on]="isShown(j.id)">
                    <td>{{ j.started * 1000 | date: 'MMM d, h:mm a' }}</td>
                    <td class="note">
                      @if (editing() === j.id) {
                        <input type="text" class="edit-note" maxlength="300" [value]="j.note ?? ''" [attr.aria-label]="'Description of the search of ' + (j.started * 1000 | date: 'MMM d, h:mm a')"
                          (keydown.enter)="saveNote(j, $any($event.target).value)" (keydown.escape)="editing.set(null)" (blur)="saveNote(j, $any($event.target).value)" />
                      } @else {
                        <span>{{ j.note }}</span>
                        <button type="button" class="link describe" [title]="j.note ? 'Change the description' : 'Describe this search'" (click)="editNote(j.id)">{{ j.note ? 'Edit' : 'Add' }}</button>
                      }
                    </td>
                    <td>{{ groupsOf(j) }}</td>
                    <td>{{ j.params.check ? '–' : j.params.mega ? j.params.count + ' a stage' : j.params.count }}@if (!j.params.check && j.params.range && j.params.range !== 'normal') { <span class="muted small">· {{ j.params.range === 'wide' ? 'wide' : 'fine tune' }}</span> }</td>
                    <td>{{ j.params.workers ?? ov.max_workers }}</td>
                    <td>{{ took(j) }}</td>
                    <td [class.neg]="j.state === 'failed'" [title]="j.error ?? ''">{{ j.state === 'running' && j.total ? 'running, ' + (j.done / j.total * 100 | number: '1.0-0') + '%' : j.state === 'queued' ? 'queued, ' + queuePlace(j) : j.state }}@if (j.state === 'failed' && j.error) {<span class="muted small">: {{ j.error.length > 60 ? j.error.slice(0, 60) + '…' : j.error }}</span>}</td>
                    <td class="heads">
                      @if (j.check; as c) {
                        <span class="head">Robustness: <span [class]="tone(c.net)">{{ money(c.net) }}</span><span class="muted">&nbsp;({{ c.fills }} fills)</span>
                          · {{ c.passed }} of {{ c.judged }} checks passed</span>
                      }
                      @for (h of headlines(j); track h.family) {
                        <span class="head">{{ familyName(h.family) }}:
                          <span [class]="tone(h.h.current_net)">{{ money(h.h.current_net) }}</span>
                          @if (h.h.changes) { → <span [class]="tone(h.h.best_net)">{{ money(h.h.best_net) }}</span><span class="muted">&nbsp;({{ h.h.best_fills }} fills)</span> }
                          @else { <span class="muted">&nbsp;(keep yours)</span> }
                        </span>
                      }
                    </td>
                    <td class="actions">
                      @if (j.state === 'done') { <button type="button" (click)="j.params.check ? showCheck(j.id) : view(j)">View</button> }
                      @if (isGoing(j)) {
                        <button type="button" (click)="stop(j.id)">{{ j.state === 'queued' ? 'Cancel' : 'Stop' }}</button>
                      } @else {
                        <button type="button" class="remove" [disabled]="busy()" [attr.aria-label]="'Remove the ' + (j.params.check ? 'check' : 'search') + ' of ' + (j.started * 1000 | date: 'MMM d, h:mm a')" (click)="remove(j)">Remove</button>
                      }
                    </td>
                  </tr>
                }
              </tbody>
            </table>
          </section>
        }
      } @else if (error()) {
        <p class="error" role="alert">{{ error() }}</p>
      } @else {
        <p class="muted">Loading…</p>
      }

      @for (j of going(); track j.id) {
        <div class="progress" role="status">
          <strong>{{ groupsOf(j) }}</strong> ·
          {{ j.state === 'queued' ? 'Waiting for ' + workersOf(j) + ' workers (' + queuePlace(j) + ')' : j.state === 'running' ? (j.params.check ? 'Checking' : 'Searching') : j.state === 'loading' ? 'Loading the recordings' : 'Starting' }}
          @if (j.stage; as st) { · <span class="stage">Stage {{ st.n }} of up to {{ st.of }}: {{ st.name }}@if (st.pass) { (pass {{ st.pass }})}</span> }
          @if (j.state === 'running' && j.total) {
            · {{ j.done }} of {{ j.total }} runs <progress [value]="j.done" [max]="j.total"></progress>
            <span class="muted" title="At the pace so far; the last runs (the best settings again, for their fills) can take a little longer">{{ timeLeft(j) }}</span>
          }
          @if (j.data_from) { <span class="muted small" title="The search before it had loaded them: not read again">· recordings as loaded at {{ j.data_from * 1000 | date: 'h:mm a' }}</span> }
        </div>
      }
      @if (shownCheck(); as sc) {
        <section class="check" aria-labelledby="bt-check">
          <div class="card-head">
            <h3 id="bt-check">Robustness check · {{ checkName(sc.job) }}</h3>
            <span class="muted small">{{ sc.job.started * 1000 | date: 'MMM d, h:mm a' }}</span>
            <button type="button" class="link" (click)="checkShown.set(null)">Close</button>
          </div>
          @if (sc.result; as cr) {
            <p class="muted small">{{ cr.units }} recorded, all of them (nothing held back: nothing is picked here) ·
              order times {{ cr.delays.place * 1000 | number: '1.0-0' }} / {{ cr.delays.cancel * 1000 | number: '1.0-0' }} / {{ cr.delays.hedge * 1000 | number: '1.0-0' }} ms</p>
            <p>
              @for (c of changed(cr.values); track c.key) { <span class="pill">{{ settingName(c.key) }} {{ shown(c.value) }}</span> }
              @empty { <span class="muted">Your settings as they were when the check started.</span> }
            </p>
            <ng-container *ngTemplateOutlet="robustBody; context: { $implicit: cr }" />
          } @else if (sc.job.state === 'failed') {
            <p class="error">It failed: {{ sc.job.error }}</p>
          } @else {
            <p class="muted">Loading its results…</p>
          }
        </section>
      }
      @if (cards().length) {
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
        @for (r of cards(); track r.family) {
          <section class="family" [attr.aria-label]="familyName(r.family) + ' results'">
            <div class="card-head">
              <h3>{{ familyName(r.family) }}</h3>
              <label>Search
                <select [attr.aria-label]="familyName(r.family) + ': the search shown'" (change)="pick(r.family, $any($event.target).value)">
                  @for (o of r.options; track o.id) {
                    <option [value]="o.id" [selected]="o.id === r.id">{{ o.started * 1000 | date: 'MMM d, h:mm a' }} · {{ o.note || o.params.count + ' tried' }}</option>
                  }
                </select>
              </label>
            </div>
            @if (r.result; as res) {
            <p class="muted small">{{ res.units }} recorded ({{ res.train_units }} searched on, {{ res.test_units }} held back) · {{ res.trade_prints }} Polymarket trades recorded
              @if (res.dropped_early) { · {{ res.dropped_early }} settings dropped early (worse half after each third) }</p>
            @let changes = changed(res.best.values);
            @let plan = planOf(r.family, res);
            <table class="sheet results">
              <caption>Results by market</caption>
              <thead>
                <tr><th scope="col">Market</th><th scope="col">Settings</th>
                  <th scope="col" title="After fees, where searched (the older recordings)">Net $</th><th scope="col">Fills</th><th scope="col">Contracts</th>
                  <th scope="col" title="Contracts the hedge couldn't cover: the risk">Left unhedged</th><th scope="col">Fees $</th><th scope="col">Worst drawdown $</th>
                  <th scope="col" title="Net $ on the newest recordings, held back: the fairer test">Held back net $</th>
                  <th scope="col" title="Recordings searched on and held back">Recordings</th></tr>
              </thead>
              @for (m of resultRows(r.family, res); track m.id) {
                <tbody [class.market]="true" [attr.data-market]="m.id">
                  @for (row of m.rows; track row.name; let first = $first) {
                    <tr [class.best]="row.best">
                      @if (first) { <th scope="rowgroup" class="market-name" [attr.rowspan]="m.rows.length">{{ m.name }}</th> }
                      <th scope="row" class="name">{{ row.name }}</th>
                      @if (row.t; as t) {
                        <td [class]="tone(t.train.net)">{{ t.train.net | number: '1.2-2' }}</td><td>{{ t.train.fills }}</td><td>{{ t.train.contracts | number: '1.0-0' }}</td>
                        <td>{{ t.train.unhedged | number: '1.0-0' }}</td><td>{{ t.train.fees | number: '1.2-2' }}</td><td>{{ t.train.max_drawdown | number: '1.2-2' }}</td>
                        <td [class]="tone(t.test?.net)">{{ t.test ? (t.test.net | number: '1.2-2') : '–' }}</td>
                      } @else { <td colspan="7" class="muted">not tried on its own</td> }
                      @if (first) { <td class="muted" [attr.rowspan]="m.rows.length">{{ m.recordings }}</td> }
                    </tr>
                  }
                </tbody>
              }
            </table>
            <ul class="verdicts">
              @for (m of resultRows(r.family, res); track m.id) {
                <li class="verdict" [class.good]="m.verdict.good" [attr.data-market]="m.id"><strong>{{ m.name }}:</strong> {{ m.verdict.text }}</li>
              }
            </ul>
            @if (plan.rows.length) {
              <table class="sheet plan">
                <caption>Suggested changes: what each market would be set to</caption>
                <thead>
                  <tr><th scope="col">Setting</th>
                    @for (c of plan.columns; track c.id) { <th scope="col" [attr.data-market]="c.id">{{ c.name }}</th> }
                  </tr>
                </thead>
                <tbody>
                  @for (row of plan.rows; track row.key) {
                    <tr>
                      <th scope="row">{{ settingName(row.key) }}</th>
                      @for (cell of row.cells; track $index) {
                        <td [class.inherited]="cell.from === 'group'" [class.own]="cell.from === 'own'" [title]="cell.title">
                          {{ cell.from ? shown(cell.value) : '–' }}</td>
                      }
                    </tr>
                  }
                </tbody>
                <tfoot>
                  <tr><th scope="row">Apply</th>
                    @for (c of plan.columns; track c.id) {
                      <td>
                        @if (c.sub === null) {
                          @if (changes.length) {
                            <button type="button" class="apply-group" (click)="applyGroup(r.family, res.best.values)"
                                    [title]="'Puts these on ' + plan.groupName + ' (every ' + familyName(r.family) + ' market without its own value), unsaved'">Apply to {{ plan.groupName }}</button>
                          }
                        } @else if (c.count) {
                          <button type="button" class="apply-sub" (click)="applySub(c.sub, c.values)"
                                  [title]="'Puts this column on ' + c.name + ' alone on the settings tab, unsaved; the other markets as they are'">Apply to {{ c.name }} only</button>
                        }
                      </td>
                    }
                  </tr>
                  <tr><th scope="row">Check</th>
                    @for (c of plan.columns; track c.id) {
                      <td>
                        @if (c.sub === null) {
                          <button type="button" class="robust" [disabled]="busy()" [title]="checkHelp"
                                  (click)="startCheck({ family: r.family, sub: null, values: res.best.values, source: r.id })">Robustness check</button>
                        } @else if (c.own) {
                          <button type="button" class="robust-sub" [disabled]="busy()" [title]="checkHelp"
                                  (click)="startCheck({ family: r.family, sub: c.sub, values: c.ownValues, source: r.id })">Robustness check</button>
                        }
                      </td>
                    }
                  </tr>
                </tfoot>
              </table>
              <p class="muted small"><span class="key own">Bold</span>: the market's own suggestion. <span class="key inherited">Italic</span>: {{ plan.groupName }}'s, which it takes unless it has its own. –: unchanged.</p>
              <button type="button" class="apply" (click)="applyFamily(r.family, res)">Apply the whole table</button>
              <span class="muted small">Puts every column on the settings tab, unsaved, to look over and Submit.</span>
            } @else {
              <p class="muted">Nothing tried beat the current settings on the units held back, among those with {{ res.min_fills }} or more fills where searched (fewer is too little to go on, and trading nothing would otherwise win whenever trading loses).</p>
              <button type="button" class="robust" [disabled]="busy()" (click)="startCheck({ family: r.family, sub: null, values: res.best.values, source: r.id })"
                      [title]="checkHelp">Robustness check of your settings</button>
            }
            @if (res.rare?.length) {
              <details class="rare" open>
                <summary>Rare fills: {{ res.rare!.length }} settings made money on fewer than {{ res.min_fills }} fills</summary>
                <p class="muted small">Too few fills to suggest (one lucky fill looks like a pattern), but each could be a lead for a strategy.
                  Net where it ran: a setting dropped partway through the search ran on fewer recordings.</p>
                <table class="sheet rare-list">
                  <thead><tr><th scope="col">Settings</th><th scope="col">Fills</th><th scope="col">Net $</th><th scope="col">Left unhedged</th>
                    <th scope="col">Ran on</th><th scope="col"></th></tr></thead>
                  @for (x of res.rare!; track $index) {
                    <tbody>
                      <tr>
                        <td class="values">@for (c of changed(x.values); track c.key) { <span class="pill">{{ settingName(c.key) }} {{ shown(c.value) }}</span> }</td>
                        <td>{{ x.summary.fills }}</td><td [class]="tone(x.summary.net)">{{ x.summary.net | number: '1.2-2' }}</td>
                        <td>{{ x.summary.unhedged | number: '1.0-0' }}</td><td>{{ x.ran_on }} of {{ x.of }}</td>
                        <td><button type="button" class="apply-rare" (click)="applyGroup(r.family, x.values)"
                                    [title]="'Puts these on ' + groupName(r.family) + ' on the settings tab, unsaved'">Apply to {{ groupName(r.family) }}</button></td>
                      </tr>
                      @if (x.trades?.length) {
                        <tr class="fills-row"><td colspan="6">
                          <table class="sheet fills">
                            <thead><tr><th scope="col">When</th><th scope="col">Recording</th><th scope="col">Market</th><th scope="col">Polymarket</th>
                              <th scope="col">Hedged on Kalshi</th><th scope="col">Fees $</th><th scope="col">Net $</th></tr></thead>
                            <tbody>
                              @for (t of x.trades; track $index) {
                                <tr><td>{{ t.at * 1000 | date: 'MMM d, h:mm:ss a' }}</td><td>{{ t.recording }}</td><td>{{ t.market }}</td>
                                  <td>{{ t.action }} {{ t.quantity }} at {{ t.price * 100 | number: '1.0-1' }}¢</td>
                                  <td>{{ t.hedged }}@if (t.hedge_price != null) { at {{ t.hedge_price * 100 | number: '1.0-1' }}¢ }</td>
                                  <td>{{ t.fee | number: '1.2-2' }}</td><td [class]="tone(t.net)">{{ t.net | number: '1.2-2' }}</td></tr>
                              }
                            </tbody>
                          </table>
                        </td></tr>
                      }
                    </tbody>
                  }
                </table>
              </details>
            }
            @if (r.mega; as mg) {
              <details class="mega-log" open>
                <summary>Mega search, stage by stage</summary>
                <p class="muted small">Each stage searched one section starting from what the stages before it kept, on the older
                  {{ mg.searched_units }} recordings. A change was kept only if it beat what it had on those held back by $0.25 or 5%.
                  @if (mg.kept_units) { "Held back" in the tables above is instead the newest {{ mg.kept_units }} recordings, which no stage saw: the honest test. }
                  @else { None were set aside for an honest test at the end: a group needs 4 or more recordings for that, so "held back" above is blank. }</p>
                <table class="sheet stages">
                  <thead><tr><th scope="col">Stage</th><th scope="col">Pass</th><th scope="col">Section</th>
                    <th scope="col" title="Score on its recordings held back, before this stage">Before</th>
                    <th scope="col" title="The stage's best, on the same">Best found</th><th scope="col">Kept</th></tr></thead>
                  <tbody>
                    @for (e of mg.stages; track e.n) {
                      @let g = e.groups[r.family];
                      <tr [class.kept]="g && keptText(g.kept) !== ''">
                        <td>{{ e.n }}</td><td>{{ e.pass ?? 'last' }}</td><td>{{ e.name }}</td>
                        @if (g) {
                          <td>{{ g.before == null ? '–' : (g.before | number: '1.2-2') }}</td>
                          <td [class]="tone((g.after ?? 0) - (g.before ?? 0))">{{ g.after == null ? '–' : (g.after | number: '1.2-2') }}</td>
                          <td>{{ keptText(g.kept) || 'nothing' }}</td>
                        } @else { <td colspan="3" class="muted">not in this stage</td> }
                      </tr>
                    }
                  </tbody>
                </table>
              </details>
            }
            @if (res.check; as cr) {
              <details class="mega-check" open>
                <summary>Robustness of the result: {{ passedOf(cr) }}</summary>
                <p class="muted small">The result on every recording: from the comparison's own runs, plus slower orders, harder fills and
                  each setting it changed a step either side. "Recordings the search never saw" are the ones set aside.</p>
                <ng-container *ngTemplateOutlet="robustBody; context: { $implicit: cr }" />
              </details>
            }
            <details class="more">
              <summary>Details: searched on and held back, with the score</summary>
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
            </details>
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
            } @else {
              <p class="muted">Loading its results…</p>
            }
          </section>
        }
      <ng-template #robustBody let-cr>
            <ul class="checks">
              @for (c of cr.checks; track c.name) {
                <li [class]="c.ok === true ? 'ok' : c.ok === false ? 'bad' : 'none'">
                  <span class="mark" aria-hidden="true">{{ c.ok === true ? '✓' : c.ok === false ? '✗' : '–' }}</span>
                  <strong>{{ c.name }}</strong> <span class="sr-only">{{ c.ok === true ? '(passed)' : c.ok === false ? '(failed)' : '(not judged)' }}</span>: {{ c.text }}
                </li>
              }
            </ul>
            <h4>Under harder conditions</h4>
            <table class="sheet stress">
              <thead><tr><th scope="col" class="name"></th><th scope="col">Net $</th><th scope="col">Fills</th><th scope="col">Left unhedged</th><th scope="col">Worst drawdown $</th><th scope="col">Score</th></tr></thead>
              <tbody>
                @for (s of cr.stress; track s.name) {
                  <tr [class.best]="s.name === 'checked'">
                    <th scope="row" class="name">{{ stressName(s.name) }}</th>
                    <td [class]="tone(s.summary.net)">{{ s.summary.net | number: '1.2-2' }}</td><td>{{ s.summary.fills }}</td>
                    <td>{{ s.summary.unhedged | number: '1.0-0' }}</td><td>{{ s.summary.max_drawdown | number: '1.2-2' }}</td><td>{{ s.summary.score | number: '1.2-2' }}</td>
                  </tr>
                }
              </tbody>
            </table>
            @if (cr.steps.length) {
              <h4>Each setting a step either side <span class="muted small">(the others as checked)</span></h4>
              <table class="sheet steps">
                <thead><tr><th scope="col" class="name">Setting</th><th scope="col">Checked at</th><th scope="col">A step below: net $ (fills)</th><th scope="col">A step above: net $ (fills)</th><th scope="col">Verdict</th></tr></thead>
                <tbody>
                  @for (st of cr.steps; track st.key) {
                    <tr>
                      <th scope="row" class="name">{{ settingName(st.key) }}</th>
                      <td>{{ shown(st.value) }}</td>
                      <td>@if (st.below; as b) { {{ shown(b.value) }}: <span [class]="tone(b.net)">{{ money(b.net) }}</span><span class="muted">&nbsp;({{ b.fills }})</span> } @else { <span class="muted">–</span> }</td>
                      <td>@if (st.above; as a) { {{ shown(a.value) }}: <span [class]="tone(a.net)">{{ money(a.net) }}</span><span class="muted">&nbsp;({{ a.fills }})</span> } @else { <span class="muted">–</span> }</td>
                      <td [class]="st.verdict === 'fragile' ? 'neg' : st.verdict === 'steady' ? 'pos' : ''" [title]="verdictHelp(st.verdict)">{{ st.verdict ?? '–' }}</td>
                    </tr>
                  }
                </tbody>
              </table>
            }
            <details class="more">
              <summary>Market by market ({{ cr.markets.length }}), best first</summary>
              <table class="sheet markets">
                <thead><tr><th scope="col" class="name">Recording</th><th scope="col">Net $</th><th scope="col">Fills</th><th scope="col">Left unhedged</th>
                  @if (cr.values == null || changed(cr.values).length) { <th scope="col">Yours, net $</th> }
                  <th scope="col" title="Whether the search that suggested these settings had this recording">Searched</th></tr></thead>
                <tbody>
                  @for (m of cr.markets; track m.key) {
                    <tr>
                      <th scope="row" class="name">{{ m.label }}</th>
                      <td [class]="tone(m.net)">{{ m.net | number: '1.2-2' }}</td><td>{{ m.fills }}</td><td>{{ m.unhedged | number: '1.0-0' }}</td>
                      @if (cr.values == null || changed(cr.values).length) { <td [class]="tone(m.yours)">{{ m.yours == null ? '–' : (m.yours | number: '1.2-2') }}</td> }
                      <td>{{ m.seen ? 'yes' : 'new' }}</td>
                    </tr>
                  }
                </tbody>
              </table>
            </details>
      </ng-template>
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
    .runs { border: 1px solid var(--line, var(--border)); border-radius: 6px; padding: 0.6rem 0.8rem; overflow-x: auto; }
    .runs-table { width: auto; }
    .runs-table tr.on td { font-weight: 600; }
    .runs-table .heads .head { display: inline-block; margin-right: 0.8rem; white-space: nowrap; }
    .runs-table .actions { white-space: nowrap; }
    .runs-table .note { min-width: 10rem; max-width: 22rem; }
    .runs-table .note span { margin-right: 0.4rem; }
    .runs-table .note input { width: 100%; }
    .note-box input { width: 18rem; }
    .link { background: none; border: none; padding: 0; color: var(--accent, #3b82f6); cursor: pointer; text-decoration: underline; font-size: 0.85em; }
    .runs-table .actions button { margin-right: 0.3rem; }
    .sections .section { margin: 0.15rem 0 0.15rem 0.6rem; }
    .sections .section-box { min-width: 11rem; }
    .card-head { display: flex; flex-wrap: wrap; align-items: baseline; gap: 0.4rem 1rem; }
    .card-head h3 { margin: 0; }
    .verdict { margin: 0.3rem 0; padding: 0.3rem 0.5rem; border-left: 3px solid #d4a017; background: color-mix(in srgb, #d4a017 10%, transparent); max-width: 70rem; }
    .verdict.good { border-left-color: #00a36c; background: color-mix(in srgb, #00a36c 10%, transparent); }
    .headline { width: auto; margin: 0.3rem 0; }
    table.sheet.results, table.sheet.plan { width: auto; margin: 0.4rem 0; }
    table.sheet.results th[scope=row], table.sheet.results .market-name, table.sheet.plan th[scope=row] { text-align: left; }
    table.sheet.plan th[scope=col] { padding: 0 0.8rem; }
    .results caption, .plan caption { text-align: left; font-weight: 600; padding-bottom: 0.2rem; }
    .results tbody.market { border-top: 2px solid var(--line, var(--border)); }
    .results .market-name { vertical-align: top; white-space: nowrap; }
    .results tr.best th.name, .results tr.best td { font-weight: 700; }
    .verdicts { list-style: none; padding: 0; margin: 0.3rem 0; display: grid; gap: 0.25rem; }
    table.sheet.plan td { text-align: center; padding: 0 0.8rem; }
    .plan td.own, .key.own { font-weight: 700; }
    .plan td.inherited, .key.inherited { font-style: italic; color: var(--muted, #888); }
    .plan tfoot td { padding-top: 0.3rem; }
    .plan tfoot button { font-size: 0.8rem; white-space: nowrap; }
    .headline tr.best th, .headline tr.best td { font-weight: 700; }
    .more { margin: 0.4rem 0; }
    .sub { margin: 0.5rem 0 0.5rem 1rem; padding: 0.4rem 0.7rem; border: 1px solid var(--line, var(--border)); border-radius: 6px; }
    .sub h4 { margin: 0 0 0.2rem; font-size: 0.9rem; }
    .sub h4 .muted { font-weight: 400; }
    .sub p { margin: 0.2rem 0; }
    .more summary { cursor: pointer; }
    progress { vertical-align: middle; width: 12rem; }
    .compare tr.best th, .compare tr.best td { font-weight: 700; }
    .pill { display: inline-block; margin: 0 0.3rem 0.2rem 0; padding: 0 0.4rem; border-radius: 3px; background: color-mix(in srgb, #257de0 18%, transparent); }
    .league { margin: 0.2rem 0; }
    .apply { font-weight: 700; margin-right: 0.5rem; }
    .mega-box { display: inline-flex; gap: 0.4rem; align-items: center; }
    .rare { margin: 0.4rem 0; }
    .rare summary { cursor: pointer; font-weight: 600; }
    table.sheet.rare-list, table.sheet.fills { width: auto; }
    table.sheet.rare-list td.values, table.sheet.fills td { text-align: left; }
    table.sheet.fills { margin: 0.1rem 0 0.4rem 1.2rem; }
    .apply-rare { font-size: 0.8rem; white-space: nowrap; }
    .mega { font-weight: 700; }
    .passes { width: 3rem; }
    table.sheet.stages { width: auto; }
    table.sheet.stages td:nth-child(3), table.sheet.stages td:last-child { text-align: left; }
    .stages tr.kept td { font-weight: 600; }
    .apply-sub { margin-left: 0.4rem; font-size: 0.8rem; }
    .robust { margin-left: 0.5rem; }
    .robust-sub { margin-left: 0.4rem; font-size: 0.8rem; }
    .check { border: 1px solid var(--line, var(--border)); border-radius: 6px; padding: 0.6rem 0.8rem; }
    .check h4 { margin: 0.6rem 0 0.2rem; font-size: 0.9rem; }
    .check table { width: auto; }
    .checks { list-style: none; padding: 0; margin: 0.3rem 0; max-width: 70rem; }
    .checks li { margin: 0.2rem 0; }
    .checks .mark { display: inline-block; width: 1.1rem; font-weight: 700; }
    .checks .ok .mark { color: #00a36c; }
    .checks .bad .mark { color: #e5484d; }
    .checks .none .mark { color: var(--muted, #888); }
    .sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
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
  protected readonly error = signal('');
  protected readonly busy = signal(false);
  protected readonly families = signal(new Set<string>());
  protected readonly searched = signal(new Set<string>());
  protected readonly count = signal(60);
  /** Processes a search runs on (null: the most); kept in the browser. */
  protected readonly workers = signal<number | null>(storedWorkers());
  protected readonly fillModel = signal('trades');
  /** The values a search tries: wide (the far ends too), normal, or fine (close to each group's settings now). */
  protected readonly range = signal<'wide' | 'normal' | 'fine'>('normal');
  protected readonly rangeHelp = 'Wide: each setting from far below to far above where it usually sits (edge 0.5 to 40¢, least rest 0 to 60 s, ...), '
    + 'to find roughly where it works. Normal: the usual values. Fine tune: two steps either side of what each group has now, '
    + 'in finer steps, to polish settings that already work. A good order: wide, apply, then fine tune.';
  protected readonly skipInProgress = signal(true);
  /** The description for the next search started. */
  protected readonly note = signal('');
  /** The search whose description is being written in the table. */
  protected readonly editing = signal<string | null>(null);
  /** Recordings still being recorded, of the groups picked. */
  protected readonly inProgress = computed(() => (this.overview()?.recordings ?? [])
    .filter((r) => r.in_progress && (r.kind === 'btc' ? this.families().has('btc') || this.families().has(r.kalshi_id)
      : this.families().has(familyOf(r.kalshi_id) ?? ''))).length);
  protected readonly delays = signal({ place: 125, cancel: 300, hedge: 400 });
  private timer?: ReturnType<typeof setTimeout>;

  /** Searches running or waiting their turn, the oldest first. */
  protected readonly going = computed(() => (this.overview()?.jobs ?? []).filter((j) => this.isGoing(j)).reverse());
  /** Workers not held by a search going now. */
  /** The most workers all searches use at once. */
  protected readonly cap = computed(() => this.overview()?.total_workers ?? this.overview()?.max_workers ?? 1);
  protected readonly freeWorkers = computed(() => Math.max(0, this.cap()
    - this.going().filter((j) => j.state !== 'queued').reduce((n, j) => n + this.workersOf(j), 0)));
  protected readonly startLabel = computed(() => {
    const want = Math.min(this.workers() ?? this.cap(), this.cap());
    return this.going().some((j) => j.state === 'queued') || want > this.freeWorkers() ? 'Queue search' : 'Start search';
  });
  /** Recordings by family (games; Bitcoin's recordings), for the group boxes. */
  protected readonly recorded = computed(() => {
    const counts: Record<string, number> = {};
    for (const r of this.overview()?.recordings ?? []) {
      const f = r.kind === 'btc' ? 'btc' : familyOf(r.kalshi_id);
      if (f) {
        counts[f] = (counts[f] ?? 0) + 1;
      }
      if (r.kind === 'btc' && r.kalshi_id && BTC_ALONE.includes(r.kalshi_id)) {
        counts[r.kalshi_id] = (counts[r.kalshi_id] ?? 0) + 1;
      }
    }
    return counts;
  });
  /** Searches read in full (their results), by id. */
  protected readonly loaded = signal<Record<string, Job>>({});
  /** The search picked for each group's card (none: its newest). */
  protected readonly picked = signal<Record<string, string>>({});
  /** A card for each group any finished search has results for: the search shown, and the others to pick from. */
  protected readonly cards = computed(() => {
    const jobs = (this.overview()?.jobs ?? []).filter((j) => j.state === 'done');
    const order = this.overview()?.families ?? [];
    const families = [...new Set(jobs.flatMap((j) => this.familiesOf(j)))].sort((a, b) => order.indexOf(a) - order.indexOf(b));
    return families.map((family) => {
      const options = jobs.filter((j) => this.familiesOf(j).includes(family));
      const id = options.some((o) => o.id === this.picked()[family]) ? this.picked()[family] : options[0].id;
      return { family, options, id, result: this.loaded()[id]?.results?.[family] ?? null, mega: this.loaded()[id]?.mega ?? null };
    });
  });

  /** The robustness check shown (its id), if any. */
  protected readonly checkShown = signal<string | null>(null);
  /** The check shown: as listed, and its result once read. */
  protected readonly shownCheck = computed(() => {
    const id = this.checkShown();
    const job = (this.overview()?.jobs ?? []).find((j) => j.id === id);
    if (!job) {
      return null;
    }
    const full = this.loaded()[job.id];
    return { job, result: (full?.results as unknown as { check?: CheckResult } | undefined)?.check ?? null };
  });

  protected readonly checkHelp = 'Runs these settings on every recording of the group, then again with orders 2 and 3 times slower, '
    + 'with fills only a cent past the price, and with each ticked setting under "Settings to search" a step either side; '
    + 'and shows the P/L market by market, and on recordings the search never saw. Uses the Workers, fill and order time boxes above.';

  constructor() {
    effect(() => { // read the searches the cards show, and the check shown
      const ids = this.cards().map((c) => c.id);
      const check = this.shownCheck();
      if (check && check.job.state === 'done') {
        ids.push(check.job.id);
      }
      for (const id of ids) {
        if (!untracked(() => this.loaded()[id]) && !this.fetching.has(id)) {
          void this.fetchJob(id);
        }
      }
    });
  }

  private readonly fetching = new Set<string>();

  private async fetchJob(id: string): Promise<void> {
    this.fetching.add(id);
    try {
      const response = await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(id)}`);
      if (response.ok) {
        const job = (await response.json()) as Job;
        this.loaded.set({ ...this.loaded(), [id]: job });
      }
    } catch { /* tried again when picked again */ } finally {
      this.fetching.delete(id);
    }
  }

  ngOnInit(): void {
    void this.load();
  }

  ngOnDestroy(): void {
    clearTimeout(this.timer);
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
        this.families.set(new Set(ov.families.filter((f) => this.recorded()[f] && !BTC_ALONE.includes(f))));
        this.searched.set(new Set(Object.keys(ov.space)));
        this.delays.set({ place: Math.round(ov.delays.place * 1000), cancel: Math.round(ov.delays.cancel * 1000), hedge: Math.round(ov.delays.hedge * 1000) });
      }
      this.finished(body as Overview);
      clearTimeout(this.timer);
      if (this.going().length) { // follow them till they end
        this.timer = setTimeout(() => void this.load(), 2000);
      }
    } catch (error) {
      this.error.set(`Couldn't read the backtests (${(error as Error).message})`);
    }
  }

  private wasGoing = new Set<string>();

  /** A search that just finished goes on its groups' cards. */
  private finished(ov: Overview): void {
    const picked = { ...this.picked() };
    for (const j of ov.jobs) {
      if (this.wasGoing.has(j.id) && j.params.check && ['done', 'failed'].includes(j.state)) {
        this.checkShown.set(j.id); // a check just ended: show it
      }
      if (this.wasGoing.has(j.id) && j.state === 'done') {
        for (const f of this.familiesOf(j)) {
          delete picked[f];
        }
      }
    }
    this.picked.set(picked);
    this.wasGoing = new Set(ov.jobs.filter((j) => this.isGoing(j)).map((j) => j.id));
  }

  protected isGoing(j: Job): boolean {
    return ['queued', 'starting', 'loading', 'running'].includes(j.state);
  }

  protected workersOf(j: Job): number {
    return Math.min(j.params.workers ?? this.cap(), this.cap());
  }

  /** Its place in the queue: "next", or how many wait ahead of it. */
  protected queuePlace(j: Job): string {
    const ahead = this.going().filter((g) => g.state === 'queued').findIndex((g) => g.id === j.id);
    return ahead <= 0 ? 'next' : `${ahead} ahead`;
  }

  /** A mega search's passes through every section. */
  protected readonly passes = signal(2);

  protected readonly megaHelp = 'Searches one section of the ticked settings at a time, each starting from what the last kept, '
    + 'keeping a change only if it beats what it has on the recordings held back; then every ticked setting together, near what it has. '
    + "Each group's newest recordings are kept out of every stage, for the comparison at the end. Your settings aren't changed: "
    + 'apply the result as usual. Uses the boxes above (settings tried is per stage).';

  protected setPasses(value: string): void {
    const n = Math.round(Number(value));
    this.passes.set(Number.isFinite(n) ? Math.max(1, Math.min(5, n)) : 2);
  }

  /** The ticked settings, by section in the settings tab's order: a mega search's stages. */
  protected megaSections(): { name: string; keys: string[] }[] {
    const ov = this.overview();
    if (!ov) {
      return [];
    }
    return this.sections(ov).map((sec) => ({ name: sec.name, keys: sec.keys.filter((k) => this.searched().has(k)) })).filter((sec) => sec.keys.length);
  }

  protected startMega(): Promise<void> {
    return this.start({ sections: this.megaSections(), passes: this.passes() });
  }

  /** "4 of 7 checks passed". */
  protected passedOf(cr: { checks: { ok: boolean | null }[] }): string {
    const judged = cr.checks.filter((c) => c.ok !== null);
    return `${judged.filter((c) => c.ok).length} of ${judged.length} checks passed`;
  }

  /** What a mega stage kept, by scope: "All BTC: Edge ¢ 3; BTC 15 minute: Hold ¢ 2" (empty: nothing). */
  protected keptText(kept: Record<string, Record<string, number | null>>): string {
    return Object.entries(kept).map(([scope, values]) => {
      const name = FAMILY_NAMES[scope] ? this.groupName(scope) : this.subName(scope);
      return `${name}: ` + Object.entries(values).map(([k, v]) => `${this.settingName(k)} ${this.shown(v)}`).join(', ');
    }).join('; ');
  }

  protected async start(mega: { sections: { name: string; keys: string[] }[]; passes: number } | null = null): Promise<void> {
    this.busy.set(true);
    this.error.set('');
    try {
      const d = this.delays();
      const response = await fetch('/api/predictions/trading/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ families: [...this.families()], keys: [...this.searched()], count: this.count(), fill_model: this.fillModel(), range: this.range(),
          workers: this.workers() == null ? null : Math.min(this.workers()!, this.overview()?.max_workers ?? this.workers()!),
          skip_in_progress: this.skipInProgress(),
          note: this.note().trim(),
          delays: { place: d.place / 1000, cancel: d.cancel / 1000, hedge: d.hedge / 1000 }, ...(mega ? { mega } : {}) }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.error.set(typeof body.detail === 'string' ? body.detail : `Not started (HTTP ${response.status})`);
        return;
      }
      this.note.set('');
      await this.load();
    } finally {
      this.busy.set(false);
    }
  }

  /** Start (or queue) a robustness check of one set of settings, with the boxes above's workers, fills and order times. */
  protected async startCheck(ask: CheckAsk): Promise<void> {
    this.busy.set(true);
    this.error.set('');
    try {
      const d = this.delays();
      const what = Object.keys(ask.values).length ? 'suggestion' : 'your settings';
      const response = await fetch('/api/predictions/trading/backtest', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ families: [ask.family], keys: [...this.searched()], fill_model: this.fillModel(),
          workers: this.workers() == null ? null : Math.min(this.workers()!, this.overview()?.max_workers ?? this.workers()!),
          skip_in_progress: this.skipInProgress(),
          note: `Robustness check: ${ask.sub ? this.subName(ask.sub) : this.familyName(ask.family)} ${what}`,
          delays: { place: d.place / 1000, cancel: d.cancel / 1000, hedge: d.hedge / 1000 },
          check: ask }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.error.set(typeof body.detail === 'string' ? body.detail : `Not started (HTTP ${response.status})`);
        return;
      }
      await this.load();
      setTimeout(() => document.querySelector('app-backtest-view .runs')?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
    } finally {
      this.busy.set(false);
    }
  }

  protected showCheck(id: string): void {
    this.checkShown.set(id);
    setTimeout(() => document.querySelector('app-backtest-view .check')?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
  }

  /** What a check checked, in words: "BTC 15 minute suggestion". */
  protected checkName(j: Job): string {
    const c = j.params.check;
    if (!c) {
      return '';
    }
    return `${c.sub ? this.subName(c.sub) : this.familyName(c.family)} ${Object.keys(c.values).length ? 'suggestion' : 'your settings'}`;
  }

  protected stressName(name: string): string {
    const names: Record<string, string> = { yours: 'Your settings', checked: 'Checked, as recorded', through: 'Fills only a cent past the price' };
    return names[name] ?? (name.startsWith('slow_') ? `Orders ${name.slice(5)}× slower` : name);
  }

  protected verdictHelp(v: string | null): string {
    return v === 'steady' ? 'Keeps at least half the net a step either side: a plateau, not a spike'
      : v === 'sensitive' ? 'Still makes money a step away, but gives up more than half'
        : v === 'fragile' ? 'Loses money a step away: the value may have been picked by luck'
          : 'Nothing to judge: the checked settings make no money';
  }

  protected editNote(id: string): void {
    this.editing.set(id);
    setTimeout(() => (document.querySelector('app-backtest-view .edit-note') as HTMLInputElement | null)?.focus());
  }

  /** Keep a search's description (empty: none). */
  protected async saveNote(j: Job, value: string): Promise<void> {
    if (this.editing() !== j.id) {
      return; // already saved (Enter, then the blur that follows)
    }
    this.editing.set(null);
    if (value.trim() === (j.note ?? '')) {
      return;
    }
    const response = await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(j.id)}/note`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ note: value }),
    }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't keep the description");
    }
    await this.load();
  }

  /** A finished search's results on every card of its groups. */
  protected view(j: Job): void {
    const picked = { ...this.picked() };
    for (const f of this.familiesOf(j)) {
      picked[f] = j.id;
    }
    this.picked.set(picked);
    setTimeout(() => document.querySelector('app-backtest-view .family')?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
  }

  protected pick(family: string, id: string): void {
    this.picked.set({ ...this.picked(), [family]: id });
  }

  /** Whether a search is the one shown on any card. */
  protected isShown(id: string): boolean {
    return this.cards().some((c) => c.id === id);
  }

  /** Delete a finished search and its results, after a confirm. */
  protected async remove(j: Job): Promise<void> {
    const when = new Date(j.started * 1000).toLocaleString();
    if (!confirm(`Remove the search of ${when} and its results? This can't be undone.`)) {
      return;
    }
    this.busy.set(true);
    this.error.set('');
    try {
      const response = await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(j.id)}/remove`, { method: 'POST' });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Not removed (HTTP ${response.status})`);
        return;
      }
      const loaded = { ...this.loaded() };
      delete loaded[j.id];
      this.loaded.set(loaded);
      await this.load();
    } finally {
      this.busy.set(false);
    }
  }

  /** The groups a search has results for (from its headlines; before those were listed, the groups it was asked for). */
  protected familiesOf(j: Job): string[] {
    return j.groups ? Object.keys(j.groups) : Object.keys(j.results ?? {}).length ? Object.keys(j.results!) : (j.params.families ?? []);
  }

  protected groupsOf(j: Job): string {
    if (j.params.check) {
      return this.checkName(j) + ' (check)';
    }
    const f = j.params.families;
    return (f && f.length ? f.map((x) => this.familyName(x)).join(', ') : 'All') + (j.params.mega ? ' (mega)' : '');
  }

  protected headlines(j: Job): { family: string; h: Headline }[] {
    return Object.entries(j.groups ?? {}).map(([family, h]) => ({ family, h }));
  }

  protected took(j: Job): string {
    if (!j.finished) {
      return '–';
    }
    const minutes = Math.round((j.finished - j.started) / 60);
    return minutes < 1 ? 'under a minute' : minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
  }

  protected msOf(seconds: number | null): string {
    return seconds == null ? '–' : String(Math.round(seconds * 1000));
  }

  protected money(x: number | null | undefined): string {
    return x == null ? '–' : (x < 0 ? '−$' : '$') + Math.abs(x).toFixed(2);
  }

  protected verdict(res: FamilyResult): { text: string; good: boolean } {
    return verdictOf(res);
  }

  /** A sub group's card in a sentence or two: its own suggestion's verdict, or why it follows its group's. */
  protected subVerdict(family: string, group: FamilyResult, l: LeagueResult): { text: string; good: boolean } {
    if (l.own) {
      return l.current && l.best
        ? verdictOf({ ...group, current: l.current, best: l.best, min_fills: l.min_fills ?? group.min_fills } as FamilyResult)
        : { good: false, text: `Its own settings: they ${l.why}.` };
    }
    const name = this.familyName(family);
    const groupHas = Object.keys(group.best.values).length > 0;
    return { good: false, text: `Follows ${name}'s settings: ${l.why}.` + (groupHas ? ` ${name}'s suggestion can be applied to it alone below.` : '') };
  }

  /** A sub group's rows: your settings on its recordings, and its own best if that changes any. */
  protected subRows(l: LeagueResult): { name: string; t: Tried; best: boolean }[] {
    const rows = [{ name: 'Your settings', t: l.current!, best: false }];
    if (l.best && Object.keys(l.best.values).length) {
      rows.push({ name: l.own ? 'Its suggestion' : 'Its own best (not suggested)', t: l.best, best: !!l.own });
    }
    return rows;
  }

  /** The card's two rows: your settings, and the suggestion if it changes any. */
  protected headlineRows(res: FamilyResult): { name: string; t: Tried; best: boolean }[] {
    const rows = [{ name: 'Your settings', t: res.current, best: false }];
    if (Object.keys(res.best.values).length) {
      rows.push({ name: 'Suggestion', t: res.best, best: true });
    }
    return rows;
  }

  protected async stop(id: string): Promise<void> {
    await fetch(`/api/predictions/trading/backtest/${encodeURIComponent(id)}`, { method: 'DELETE' }).catch(() => null);
    await this.load();
  }

  /** A group's box: all of BTC and one of its groups alone don't go together (picking one clears the other). */
  protected toggleFamily(f: string): void {
    const next = new Set(this.families());
    if (!next.delete(f)) {
      next.add(f);
      for (const other of f === 'btc' ? BTC_ALONE : BTC_ALONE.includes(f) ? ['btc'] : []) {
        next.delete(other);
      }
    }
    this.families.set(next);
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

  /** The settings searched, in the Settings tab's sections and order. */
  protected sections(ov: Overview): { name: string; keys: string[] }[] {
    const out: { name: string; keys: string[] }[] = [];
    for (const k of this.keys(ov)) {
      const name = SETTING_SECTIONS[k] ?? 'Other';
      let sec = out.find((x) => x.name === name);
      if (!sec) {
        sec = { name, keys: [] };
        out.push(sec);
      }
      sec.keys.push(k);
    }
    const order = [...new Set(Object.values(SETTING_SECTIONS))];
    return out.sort((a, b) => (order.indexOf(a.name) + 1 || 99) - (order.indexOf(b.name) + 1 || 99));
  }

  protected sectionOn(keys: string[]): 'all' | 'some' | 'none' {
    const n = keys.filter((k) => this.searched().has(k)).length;
    return n === keys.length ? 'all' : n ? 'some' : 'none';
  }

  protected setSection(keys: string[], on: boolean): void {
    const next = new Set(this.searched());
    for (const k of keys) {
      if (on) {
        next.add(k);
      } else {
        next.delete(k);
      }
    }
    this.searched.set(next);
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

  /** A card's results table: per market (the group, then each sub group), your settings and the suggestion. */
  protected resultRows(family: string, res: FamilyResult): {
    id: string; name: string; recordings: string; verdict: { text: string; good: boolean };
    rows: { name: string; t: Tried | null; best: boolean }[];
  }[] {
    const recorded = (u?: number, a?: number, b?: number) =>
      u == null ? '' : a != null ? `${u} (${a} searched, ${b} held back)` : String(u);
    const out = [{
      id: family, name: this.groupName(family), recordings: recorded(res.units, res.train_units, res.test_units),
      verdict: verdictOf(res), rows: this.headlineRows(res) as { name: string; t: Tried | null; best: boolean }[],
    }];
    for (const { id, r: l } of this.leagues(res)) {
      out.push({
        id, name: this.subName(id), recordings: recorded(l.units, l.train_units, l.test_units),
        verdict: this.subVerdict(family, res, l),
        rows: l.current ? this.subRows(l) : [{ name: 'Your settings', t: null, best: false }],
      });
    }
    return out;
  }

  /** "All BTC", "All Football": the group as a whole, every market in it. */
  protected groupName(family: string): string {
    return BTC_ALONE.includes(family) ? this.familyName(family) : `All ${this.familyName(family)}`;
  }

  /**
   * The suggested changes as a table: a column per market (the group, then each sub group) and a row per
   * setting changed, each cell what that market would be set to by "Apply the whole table": a sub group's
   * own suggestion where it has one, else the group's (which it takes), else unchanged.
   */
  protected planOf(family: string, res: FamilyResult): {
    groupName: string;
    columns: { id: string; name: string; sub: string | null; own: boolean; count: number;
      values: Record<string, number | null>; ownValues: Record<string, number | null> }[];
    rows: { key: string; cells: { value: number | null; from: 'own' | 'group' | null; title: string }[] }[];
  } {
    const groupName = this.groupName(family);
    const group = res.best.values;
    const subs = this.leagues(res).map(({ id, r: l }) => ({ id, own: !!(l.own && l.best), ownValues: l.own && l.best ? l.best.values : {} }));
    const keys = [...new Set([...Object.keys(group), ...subs.flatMap((x) => Object.keys(x.ownValues))])];
    const columns = [
      { id: family, name: groupName, sub: null as string | null, own: true, count: Object.keys(group).length, values: { ...group }, ownValues: { ...group } },
      ...subs.map((x) => {
        const values = { ...group, ...x.ownValues };
        return { id: x.id, name: this.subName(x.id), sub: x.id as string | null, own: x.own, count: Object.keys(values).length, values, ownValues: x.ownValues };
      }),
    ];
    const rows = keys.map((key) => ({
      key,
      cells: columns.map((c, i) => {
        if (i > 0 && key in subs[i - 1].ownValues) {
          return { value: subs[i - 1].ownValues[key], from: 'own' as const, title: `${c.name}'s own suggestion` };
        }
        if (key in group) {
          return i === 0
            ? { value: group[key], from: 'own' as const, title: `${groupName}'s suggestion` }
            : { value: group[key], from: 'group' as const, title: `From ${groupName}'s suggestion` };
        }
        return { value: null, from: null, title: 'Unchanged' };
      }),
    }));
    return { groupName, columns, rows };
  }

  /** Only the group's own suggestion, its sub groups as they are (they take it unless they have their own). */
  protected applyGroup(family: string, values: Record<string, number | null>): void {
    this.apply.emit({ [family]: { ...values } });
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

  /** Set the most workers all searches use at once (on the server: the queue follows it). */
  protected async setTotal(value: number, most: number): Promise<void> {
    const total = Math.max(1, Math.min(most, Math.round(value) || 1));
    const response = await fetch('/api/predictions/trading/backtest/workers', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ total }),
    }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't set the total workers");
    }
    await this.load();
  }

  protected setWorkers(value: number, most: number): void {
    const n = Number.isFinite(value) ? Math.max(1, Math.min(most, Math.round(value))) : most;
    this.workers.set(n >= most ? null : n);
    try {
      if (n >= most) {
        localStorage.removeItem(WORKERS_KEY);
      } else {
        localStorage.setItem(WORKERS_KEY, String(n));
      }
    } catch { /* not kept */ }
  }

  /** The time left, at the pace since its runs began: once a little is done (before then a guess would be wild). */
  protected timeLeft(j: Job, now = Date.now() / 1000): string {
    return estimateLeft(j.done, j.total, j.running_at, now);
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

  protected tone(v: number | null | undefined): string {
    return v == null ? '' : v > 1e-9 ? 'pos' : v < -1e-9 ? 'neg' : '';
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
