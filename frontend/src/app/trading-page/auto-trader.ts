import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, effect, inject, input, OnInit, output, signal } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { AutoSettings, AutoState, AutoTally, LiveStatus, spreadBook } from '../predictions-page/paper';
import { Funds } from './spray-table';
import { breakevenFee, quoteOf } from './trading-stats';

/** A market the auto trader can trade: one in the trading screen's market picker. */
export interface AutoMarket {
  symbol: string;
  title: string;
  group: string | null;
  kind: string | null;
  fees: Record<string, number | null>;
  /** Kalshi's volume (contracts traded). */
  volume: number;
}

/** Breakeven rounded out to a whole cent: 0.0322 to sell at becomes 0.04, and −0.0322 to buy at −0.04
 * (up for positive prices, down for negative ones), as the server trades (auto_trader.adjusted_breakeven). */
export function adjustedBreakeven(fee: number): number {
  return Math.ceil(Math.round(fee * 100 * 1e6) / 1e6) / 100;
}

/** Rows listed at most (search to find the rest). */
const ROWS = 150;
/** The market list is read again this often (games and their markets get listed as they load). */
const RELOAD_MS = 60_000;
const DEFAULTS: AutoSettings = { quantity: 0, edge: 0.01, min_volume: 0, top: 25 };

/** A market's row: where its K − P book and thresholds are now, and its auto trades' P/L. */
interface Row {
  market: AutoMarket;
  traded: boolean;
  bid: number | null;
  ask: number | null;
  breakeven: number | null;
  /** Breakeven rounded out to a whole cent (see adjustedBreakeven). */
  adjusted: number | null;
  tally: AutoTally | null;
  /** The adjusted breakeven plus the edge: it buys at minus this and sells at plus this. */
  threshold: number | null;
  status: string;
}

/** The table's columns that sort, and what each sorts by (null: no value, listed last either way). */
const SORTS = {
  symbol: (r: Row) => r.market.symbol,
  volume: (r: Row) => r.market.volume,
  now: (r: Row) => (r.bid != null && r.ask != null ? (r.bid + r.ask) / 2 : (r.bid ?? r.ask)),
  breakeven: (r: Row) => r.breakeven,
  adjusted: (r: Row) => r.adjusted,
  buys: (r: Row) => (r.threshold == null ? null : -r.threshold),
  sells: (r: Row) => r.threshold,
  fills: (r: Row) => r.tally?.fills ?? null,
  contracts: (r: Row) => r.tally?.contracts ?? null,
  gross: (r: Row) => r.tally?.gross ?? null,
  fees: (r: Row) => r.tally?.fees ?? null,
  net: (r: Row) => r.tally?.net ?? null,
  status: (r: Row) => r.status || null,
} satisfies Record<string, (r: Row) => string | number | null>;
type SortKey = keyof typeof SORTS;

/**
 * The auto trader tab: one on/off switch and one set of settings (contracts a trade, the edge wanted
 * beyond breakeven, and which markets: the most traded above a volume) for every market in the market
 * picker it trades. The server does the trading (backend/app/auto_trader.py): once a market's K − P
 * book is past breakeven plus the edge it trades the quantity at once, paper or live (the Live switch
 * when it was turned on). Prices and P/L are in dollars.
 */
@Component({
  selector: 'app-auto-trader',
  imports: [DatePipe, DecimalPipe],
  template: `
    <div class="auto">
      <div class="head">
        <label class="toggle" [class.on]="state()?.on" [class.live]="state()?.on && state()?.mode === 'live'"
               [title]="state()?.on ? 'Click to stop trading' : offWhy() || 'Click to start trading the markets below by themselves'">
          <input #box type="checkbox" role="switch" [checked]="!!state()?.on" [disabled]="busy() || (!state()?.on && !!offWhy())"
                 (change)="setOn(box.checked, box)" aria-label="Auto trading" />
          <span class="track" aria-hidden="true"><span class="knob"></span></span>
          <span class="toggle-text">
            <strong>Auto trading {{ state()?.on ? 'ON' : 'OFF' }}</strong>
            <small>{{ state()?.on ? (state()?.mode === 'live' ? 'Live: sending real orders' : 'Paper trading') : 'Not trading' }}</small>
          </span>
        </label>
        @if (state()?.reason; as why) {
          <span class="stopped" role="alert">Stopped: {{ why }}</span>
        } @else if (state()?.on && state()?.mode === 'paper' && live()?.on) {
          <span class="note" role="status">Still paper trading: it was switched on while Live was off. Switch it off and on again to trade live.</span>
        } @else if (!state()?.on) {
          <span class="muted">{{ offWhy() || 'Turned on now, it trades ' + (live()?.on ? 'live (real orders)' : 'paper') + ', as the Live switch is.' }}</span>
        }
        <span class="funds muted" [title]="mode() === 'live' ? 'The real accounts: each trade needs 1 a contract free on both' : 'The paper accounts'">
          <span>Available ({{ mode() }})</span>
          @for (f of modeFunds(); track f.platform) {
            <span>{{ f.platform }} {{ f.available == null ? '–' : (f.available | number: '1.2-2') }}</span>
          }
        </span>
        @if (mode() === 'paper' && live()?.on) {
          <span class="funds muted" title="The real accounts: what the auto trader would use once switched on live">
            <span>Live</span>
            @for (f of liveFunds(); track f.platform) {
              <span>{{ f.platform }} {{ f.available == null ? '–' : (f.available | number: '1.2-2') }}</span>
            }
          </span>
        }
      </div>

      <form class="settings" (submit)="$event.preventDefault(); saveSettings()">
        <label>Qty <input class="num" type="number" min="0" step="1" [value]="draft().quantity" (input)="edit('quantity', $event)" title="Contracts a trade" /></label>
        <label>Edge <input class="num" type="number" min="0" max="0.5" step="0.005" [value]="draft().edge" (input)="edit('edge', $event)" title="Dollars wanted beyond breakeven" /></label>
        <label>Min volume <input class="num wide" type="number" min="0" step="1000" [value]="draft().min_volume" (input)="edit('min_volume', $event)" title="A market's Kalshi volume (contracts traded), at least" /></label>
        <label>Most traded <input class="num" type="number" min="1" max="100" step="1" [value]="draft().top" (input)="edit('top', $event)" title="Trade this many of the most traded markets above the volume, at most" /></label>
        <button type="submit" [disabled]="!changed() || busy()">Save</button>
        <span class="muted">Trading {{ selected().size }} market{{ selected().size === 1 ? '' : 's' }}</span>
        @if (error()) {
          <span class="error" role="alert">{{ error() }}</span>
        }
      </form>
      <p class="muted note">
        It buys the Kalshi − Polymarket spread once its ask is at or below −(adjusted breakeven + edge), and sells it once its bid is at or above
        +(adjusted breakeven + edge), for the quantity, taking what's there and cancelling the rest. The adjusted breakeven is breakeven rounded
        out to a whole cent (0.0322 becomes 0.04 to sell at, −0.04 to buy at). Breakeven is both fees at the mids (the ladder's
        gold lines). Live, it waits for both platforms before trading a market again, needs 1 a contract free on both accounts (it never
        switches to paper), and stops if a leg doesn't fill or live trading goes off. Paper, a market trades at most once a second.
      </p>

      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search markets" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyTraded()" (change)="onlyTraded.set($any($event.target).checked)" /> Traded markets only</label>
        <label>P/L
          <select [value]="pnlMode()" (change)="pnlMode.set($any($event.target).value)" aria-label="P/L of paper or live trades">
            <option value="paper">paper</option>
            <option value="live">live</option>
          </select>
        </label>
        <span class="muted">{{ rows().length }} market{{ rows().length === 1 ? '' : 's' }}{{ rows().length > shown().length ? ', the first ' + shown().length + ' shown' : '' }}</span>
      </div>

      @if (loading()) {
        <p class="muted">Loading the markets…</p>
      } @else {
        <div class="scroll">
          <table>
            <thead>
              <tr>
                @for (c of columns; track c.key) {
                  <th scope="col" [class.name]="c.key === 'symbol' || c.key === 'status'" [attr.aria-sort]="ariaSort(c.key)" [title]="c.title ?? ''">
                    <button type="button" class="sort" (click)="sortBy(c.key)" [title]="'Sort by ' + c.label">
                      {{ c.label }}<span class="arrowhead" aria-hidden="true">{{ sort()?.key === c.key ? (sort()!.up ? '▲' : '▼') : '' }}</span>
                    </button>
                  </th>
                }
              </tr>
            </thead>
            <tbody>
              @for (r of shown(); track r.market.symbol) {
                @let threshold = r.threshold;
                @let act = state()?.activity?.[r.market.symbol];
                <tr [class.armed]="r.traded">
                  <th scope="row" class="name">
                    <button type="button" class="link" (click)="open.emit(r.market.symbol)" [title]="'Show ' + r.market.symbol + ' on the trading screen'">{{ r.market.symbol }}</button>
                    <span class="muted kind">{{ r.market.kind }}</span>
                  </th>
                  <td>{{ r.market.volume | number: '1.0-0' }}</td>
                  <td>{{ r.bid == null && r.ask == null ? (r.traded ? 'waiting for prices' : 'not streaming') : price(r.bid) + ' / ' + price(r.ask) }}</td>
                  <td>{{ r.breakeven == null ? '–' : price(r.breakeven, false) }}</td>
                  <td>{{ r.adjusted == null ? '–' : price(r.adjusted, false) }}</td>
                  <td [class.hit]="threshold != null && r.ask != null && r.ask <= -threshold + 1e-9">{{ threshold == null ? '–' : price(-threshold) }}</td>
                  <td [class.hit]="threshold != null && r.bid != null && r.bid >= threshold - 1e-9">{{ threshold == null ? '–' : price(threshold) }}</td>
                  <td>{{ r.tally?.fills ?? '' }}</td>
                  <td>{{ r.tally ? (r.tally.contracts | number: '1.0-0') : '' }}</td>
                  <td [class.pos]="(r.tally?.gross ?? 0) > 0" [class.neg]="(r.tally?.gross ?? 0) < 0">{{ r.tally ? (r.tally.gross | number: '1.2-2') : '' }}</td>
                  <td>{{ r.tally ? (r.tally.fees | number: '1.2-2') : '' }}</td>
                  <td [class.pos]="(r.tally?.net ?? 0) > 0" [class.neg]="(r.tally?.net ?? 0) < 0">{{ r.tally ? (r.tally.net | number: '1.2-2') : '' }}</td>
                  <td class="name status">
                    @if (act?.pending) { <span class="pending">waiting for both platforms</span> }
                    @else if (act?.note) { {{ act!.note }} }
                    @if (act?.last_at) { <span class="muted"> · {{ act!.last_at | date: 'h:mm:ss a' }}</span> }
                  </td>
                </tr>
              } @empty {
                <tr><td colspan="13" class="muted">{{ search() || onlyTraded() ? 'No markets match.' : 'No markets yet: the market picker lists them once the games load.' }}</td></tr>
              }
            </tbody>
            @if (totals(); as t) {
              <tfoot>
                <tr>
                  <th scope="row" class="name" colspan="7">All markets ({{ pnlMode() }})</th>
                  <td>{{ t.fills }}</td>
                  <td>{{ t.contracts | number: '1.0-0' }}</td>
                  <td [class.pos]="t.gross > 0" [class.neg]="t.gross < 0">{{ t.gross | number: '1.2-2' }}</td>
                  <td>{{ t.fees | number: '1.2-2' }}</td>
                  <td [class.pos]="t.net > 0" [class.neg]="t.net < 0">{{ t.net | number: '1.2-2' }}</td>
                  <td></td>
                </tr>
              </tfoot>
            }
          </table>
        </div>
      }
    </div>
  `,
  styles: `
    .auto { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .head, .settings { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; }
    .toggle { position: relative; display: inline-flex; gap: 0.6rem; align-items: center; padding: 0.35rem 0.8rem 0.35rem 0.5rem; border: 1px solid var(--line); border-radius: 999px; cursor: pointer; user-select: none; }
    .toggle input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
    .toggle input:disabled { cursor: not-allowed; }
    .toggle:has(input:disabled) { opacity: 0.55; }
    .track { position: relative; flex: none; width: 2.9rem; height: 1.5rem; border-radius: 999px; background: color-mix(in srgb, var(--muted) 45%, transparent); transition: background 0.15s; }
    .knob { position: absolute; top: 0.15rem; left: 0.15rem; width: 1.2rem; height: 1.2rem; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgb(0 0 0 / 40%); transition: transform 0.15s; }
    .toggle.on .track { background: #2e9e5b; }
    .toggle.on.live .track { background: #e34948; }
    .toggle.on .knob { transform: translateX(1.4rem); }
    .toggle:has(input:focus-visible) .track { outline: 2px solid var(--accent); outline-offset: 2px; }
    .toggle-text { display: grid; line-height: 1.15; }
    .toggle-text strong { font-size: 0.85rem; letter-spacing: 0.02em; }
    .toggle-text small { color: var(--muted); font-size: 0.7rem; }
    .toggle.on { border-color: #2e9e5b; }
    .toggle.on strong { color: #2e9e5b; }
    .toggle.on.live { border-color: #e34948; }
    .toggle.on.live strong, .toggle.on.live small { color: #e34948; }
    .stopped { color: #e34948; font-weight: 600; }
    .funds { display: inline-flex; gap: 0.9rem; margin-left: auto; font-variant-numeric: tabular-nums; }
    .funds + .funds { margin-left: 0; }
    .note { color: var(--warning, #c90); font-size: 0.8rem; }
    .settings label { display: inline-flex; gap: 0.35rem; align-items: center; }
    .settings button { padding: 0.2rem 0.8rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; cursor: pointer; }
    .settings button:disabled { opacity: 0.5; cursor: default; }
    .note { margin: 0; max-width: 60rem; font-size: 0.75rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .tools input[type='search'] { min-width: 16rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .tools select { padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--surface); color: var(--text); font: inherit; }
    .error { color: #e34948; }
    .scroll { overflow: auto; max-height: 70vh; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.25rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    tfoot th, tfoot td { position: sticky; bottom: 0; background: var(--surface); font-weight: 700; border-top: 1px solid var(--line); }
    th[scope='row'] { font-weight: 400; }
    .name { text-align: left; }
    tr.armed { background: color-mix(in srgb, var(--accent) 8%, transparent); }
    .sort { padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 600; cursor: pointer; white-space: nowrap; }
    .sort:hover { color: var(--text); }
    .sort:focus-visible { outline: 2px solid var(--accent); }
    .arrowhead { display: inline-block; min-width: 0.8em; margin-left: 0.2em; font-size: 0.6rem; }
    .link { padding: 0; border: 0; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
    .link:hover { color: var(--accent); text-decoration: underline; }
    .kind { margin-left: 0.4rem; font-size: 0.7rem; }
    input.num { width: 4.5rem; padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; text-align: right; }
    input.num.wide { width: 6.5rem; }
    .hit { color: var(--accent); font-weight: 700; }
    .pos { color: #2e9e5b; }
    .neg { color: #e34948; }
    .status { max-width: 26rem; overflow: hidden; text-overflow: ellipsis; }
    .pending { color: #d4a017; }
  `,
})
export class AutoTraderView implements OnInit {
  /** The auto trader as the server last sent it (with the paper state). */
  readonly state = input<AutoState | null>(null);
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  /** The paper accounts' money free for new orders. */
  readonly paperFunds = input<Funds[]>([]);
  /** The real accounts'. */
  readonly liveFunds = input<Funds[]>([]);
  readonly live = input<LiveStatus | null>(null);
  /** Show a market on the trading screen. */
  readonly open = output<string>();

  protected readonly markets = signal<AutoMarket[]>([]);
  protected readonly loading = signal(true);
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  protected readonly search = signal('');
  protected readonly onlyTraded = signal(true);
  /** Whose P/L the table shows: the auto trader's mode, until picked here. */
  protected readonly pnlMode = signal<'paper' | 'live'>('paper');
  /** The settings being edited here (null: as the server has them). */
  private readonly edits = signal<AutoSettings | null>(null);

  /** The mode it trades in: its own when on, or what turning it on now would give. */
  protected readonly mode = computed<'paper' | 'live'>(() => (this.state()?.on ? this.state()!.mode : this.live()?.on ? 'live' : 'paper'));
  protected readonly modeFunds = computed(() => (this.mode() === 'live' ? this.liveFunds() : this.paperFunds()));
  protected readonly current = computed(() => this.state()?.settings ?? DEFAULTS);
  protected readonly draft = computed(() => this.edits() ?? this.current());
  protected readonly changed = computed(() => {
    const e = this.edits();
    const c = this.current();
    return !!e && (e.quantity !== c.quantity || e.edge !== c.edge || e.min_volume !== c.min_volume || e.top !== c.top);
  });
  protected readonly selected = computed(() => new Set(this.state()?.selected ?? []));
  protected readonly offWhy = computed(() => {
    if (this.current().quantity < 1) {
      return 'Set a quantity first.';
    }
    return this.selected().size ? '' : 'No markets match the volume yet.';
  });

  constructor() {
    let lastMode: string | null = null;
    effect(() => {
      const mode = this.state()?.on ? this.state()!.mode : null;
      if (mode && mode !== lastMode) {
        this.pnlMode.set(mode); // show what it's trading now
      }
      lastMode = mode;
    });
  }

  protected readonly rows = computed<Row[]>(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const selected = this.selected();
    const order = new Map((this.state()?.selected ?? []).map((s, i) => [s, i]));
    const tallies = this.state()?.pnl?.[this.pnlMode()] ?? {};
    const activity = this.state()?.activity ?? {};
    const edge = this.current().edge;
    const rows: Row[] = this.markets()
      .filter((m) => !this.onlyTraded() || selected.has(m.symbol) || tallies[m.symbol])
      .filter((m) => words.every((w) => `${m.symbol} ${m.title} ${m.kind ?? ''}`.toLowerCase().includes(w)))
      .map((market) => {
        const snapshot = this.snapshots().get(market.symbol);
        const book = snapshot ? spreadBook(snapshot, 'Kalshi', 'Polymarket') : null;
        const breakeven = snapshot ? breakevenFee(quoteOf(snapshot, 'Kalshi'), quoteOf(snapshot, 'Polymarket'), market.fees) : null;
        const act = activity[market.symbol];
        return {
          market,
          traded: selected.has(market.symbol),
          bid: book?.bid.price ?? null,
          ask: book?.ask.price ?? null,
          breakeven,
          adjusted: breakeven == null ? null : adjustedBreakeven(breakeven),
          tally: tallies[market.symbol] ?? null,
          threshold: breakeven == null ? null : Math.round((adjustedBreakeven(breakeven) + edge) * 10_000) / 10_000,
          status: act?.pending ? 'waiting for both platforms' : (act?.note ?? ''),
        };
      });
    const sort = this.sort();
    if (!sort) {
      // the markets it trades first, most traded first
      return rows.sort((a, b) => (order.get(a.market.symbol) ?? 1e9) - (order.get(b.market.symbol) ?? 1e9) || b.market.volume - a.market.volume);
    }
    const read: (r: Row) => string | number | null = SORTS[sort.key];
    return rows.sort((a, b) => {
      const x = read(a);
      const y = read(b);
      if (x == null || y == null) {
        return x == null && y == null ? 0 : x == null ? 1 : -1; // no value: last, whichever way
      }
      const by = typeof x === 'string' ? x.localeCompare(y as string) : x - (y as number);
      return sort.up ? by : -by;
    });
  });

  protected readonly columns: { key: SortKey; label: string; title?: string }[] = [
    { key: 'symbol', label: 'Market' },
    { key: 'volume', label: 'Volume', title: "Kalshi's volume (contracts traded)" },
    { key: 'now', label: 'K − P now', title: 'The Kalshi − Polymarket book now: bid / ask (sorts by the middle)' },
    { key: 'breakeven', label: 'Breakeven', title: "Both platforms' fees for a contract at the mids" },
    { key: 'adjusted', label: 'Adj. breakeven', title: 'Breakeven rounded out to a whole cent: up when selling at a positive price, down when buying at a negative one' },
    { key: 'buys', label: 'Buys at', title: 'It buys once the ask is at or below this' },
    { key: 'sells', label: 'Sells at', title: 'It sells once the bid is at or above this' },
    { key: 'fills', label: 'Fills', title: "Its auto trades' fills" },
    { key: 'contracts', label: 'Contracts' },
    { key: 'gross', label: 'Gross P/L' },
    { key: 'fees', label: 'Fees' },
    { key: 'net', label: 'Net P/L' },
    { key: 'status', label: 'Status' },
  ];
  /** The column sorted by and which way (none: the markets it trades first, most traded first). */
  protected readonly sort = signal<{ key: SortKey; up: boolean } | null>(null);

  /** A header click: sort by it (names A to Z first, numbers biggest first), again to turn it round, a third time to stop. */
  protected sortBy(key: SortKey): void {
    const now = this.sort();
    const first = key === 'symbol' || key === 'status';
    if (now?.key !== key) {
      this.sort.set({ key, up: first });
    } else if (now.up === first) {
      this.sort.set({ key, up: !first });
    } else {
      this.sort.set(null);
    }
  }

  protected ariaSort(key: SortKey): string | null {
    const now = this.sort();
    return now?.key === key ? (now.up ? 'ascending' : 'descending') : null;
  }
  protected readonly shown = computed(() => this.rows().slice(0, ROWS));
  /** Every market's P/L (of the mode shown), not just the rows listed. */
  protected readonly totals = computed<AutoTally | null>(() => {
    const all = Object.values(this.state()?.pnl?.[this.pnlMode()] ?? {});
    if (!all.length) {
      return null;
    }
    return all.reduce(
      (t, x) => ({ fills: t.fills + x.fills, contracts: t.contracts + x.contracts, gross: t.gross + x.gross, fees: t.fees + x.fees, net: t.net + x.net }),
      { fills: 0, contracts: 0, gross: 0, fees: 0, net: 0 },
    );
  });

  private readonly destroyRef = inject(DestroyRef);

  async ngOnInit(): Promise<void> {
    const timer = setInterval(() => this.loadMarkets(), RELOAD_MS);
    this.destroyRef.onDestroy(() => clearInterval(timer));
    await this.loadMarkets();
  }

  private async loadMarkets(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/auto');
      const body = await response.json();
      if (!response.ok) {
        throw new Error(body.detail ?? `HTTP ${response.status}`);
      }
      this.markets.set(body.markets as AutoMarket[]);
      this.error.set('');
    } catch (error) {
      this.error.set(`Couldn't load the markets (${(error as Error).message})`);
    } finally {
      this.loading.set(false);
    }
  }

  protected edit(key: keyof AutoSettings, event: Event): void {
    const value = +(event.target as HTMLInputElement).value;
    this.edits.set({ ...this.draft(), [key]: Number.isFinite(value) ? value : 0 });
  }

  protected async saveSettings(): Promise<void> {
    const settings = this.draft();
    this.busy.set(true);
    this.error.set('');
    try {
      const response = await fetch('/api/predictions/trading/auto/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(settings),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      this.edits.set(null);
    } catch (error) {
      this.error.set(`Couldn't save the settings: ${(error as Error).message}`);
    } finally {
      this.busy.set(false);
    }
  }

  protected async setOn(on: boolean, box: HTMLInputElement): Promise<void> {
    if (on && this.mode() === 'live') {
      const s = this.current();
      const count = this.selected().size;
      if (!confirm(`Turn the auto trader on, live? It will send real orders to Kalshi and Polymarket by itself on ${count} market${count === 1 ? '' : 's'}, ${s.quantity} contracts a trade, again and again while their prices are past the adjusted breakeven + ${s.edge}.`)) {
        box.checked = false;
        return;
      }
    }
    this.busy.set(true);
    this.error.set('');
    try {
      const response = await fetch('/api/predictions/trading/auto', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ on }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      box.checked = !!body.on;
    } catch (error) {
      this.error.set(`Couldn't turn it ${on ? 'on' : 'off'}: ${(error as Error).message}`);
      box.checked = !!this.state()?.on;
    } finally {
      this.busy.set(false);
    }
  }

  /** A price in dollars (no sign): two to four decimals, as it needs. */
  protected price(value: number | null, signed = true): string {
    if (value == null) {
      return '–';
    }
    const text = value.toFixed(4).replace(/(\.\d\d\d?)0+$/, '$1').replace(/(\.\d\d)0$/, '$1');
    return signed && value > 0 ? `+${text}` : text;
  }
}
