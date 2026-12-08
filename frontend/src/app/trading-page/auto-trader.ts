import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, input, OnInit, output, signal } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { AutoRule, AutoState, LiveStatus, spreadBook } from '../predictions-page/paper';
import { Funds } from './spray-table';
import { breakevenFee, quoteOf } from './trading-stats';

/** A market the auto trader can be set up on: one in the trading screen's market picker. */
export interface AutoMarket {
  symbol: string;
  title: string;
  group: string | null;
  kind: string | null;
  fees: Record<string, number | null>;
}

/** Rows listed at most (search to find the rest). */
const ROWS = 150;

/** A market's row: its rule (saved or not yet) and where its K − P book and thresholds are now. */
interface Row {
  market: AutoMarket;
  rule: AutoRule | null;
  bid: number | null;
  ask: number | null;
  breakeven: number | null;
}

/**
 * The auto trader tab: every market in the market picker, each with a rule (on or off, contracts
 * a trade, and the edge wanted beyond breakeven), and an on/off switch for the whole thing. The
 * server does the trading (backend/app/auto_trader.py): once a market's K − P book is past
 * breakeven plus its edge it sends a live order for the rule's quantity, waits for both platforms,
 * and trades again while the prices are still there. It only trades live, within both balances.
 */
@Component({
  selector: 'app-auto-trader',
  imports: [DatePipe, DecimalPipe],
  template: `
    <div class="auto">
      <div class="head">
        <label class="switch" [class.on]="state()?.on" [title]="canTurnOn() ? 'Trade the markets with a rule on, by themselves' : offWhy()">
          <input #box type="checkbox" role="switch" [checked]="!!state()?.on" [disabled]="busy() || (!state()?.on && !canTurnOn())"
                 (change)="setOn(box.checked, box)" />
          Auto trader {{ state()?.on ? 'on' : 'off' }}
        </label>
        @if (state()?.reason; as why) {
          <span class="stopped" role="alert">Stopped: {{ why }}</span>
        } @else if (!canTurnOn() && !state()?.on) {
          <span class="muted">{{ offWhy() }}</span>
        }
        <span class="funds muted" title="The real accounts' available money: each trade needs $1 a contract on both">
          <span>Available</span>
          @for (f of funds(); track f.platform) {
            <span>{{ f.platform }} {{ f.available == null ? '–' : '$' + (f.available | number: '1.2-2') }}</span>
          }
        </span>
      </div>
      <p class="muted note">
        It buys the Kalshi − Polymarket spread once its ask is at or below −(breakeven + edge), and sells it once its bid is at or
        above +(breakeven + edge), for the rule's quantity, as a live order that takes what's there and cancels the rest. Then it waits for
        both platforms before trading that market again. Breakeven is both fees at the mids (the ladder's gold lines). It only trades with
        live trading on and when both accounts hold $1 a contract, and stops by itself if a leg doesn't fill.
      </p>

      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search markets" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label><input type="checkbox" [checked]="onlyOn()" (change)="onlyOn.set($any($event.target).checked)" /> Rules on only</label>
        <span class="muted">{{ rows().length }} market{{ rows().length === 1 ? '' : 's' }}{{ rows().length > shown().length ? ', the first ' + shown().length + ' shown' : '' }}</span>
        @if (error()) {
          <span class="error" role="alert">{{ error() }}</span>
        }
      </div>

      @if (loading()) {
        <p class="muted">Loading the markets…</p>
      } @else {
        <div class="scroll">
          <table>
            <thead>
              <tr>
                <th scope="col">On</th>
                <th scope="col" class="name">Market</th>
                <th scope="col" title="The Kalshi − Polymarket book now: bid / ask">K − P now</th>
                <th scope="col" title="Both platforms' fees for a contract at the mids">Breakeven</th>
                <th scope="col" title="It buys once the ask is at or below this">Buys at</th>
                <th scope="col" title="It sells once the bid is at or above this">Sells at</th>
                <th scope="col">Qty</th>
                <th scope="col" title="Cents wanted beyond breakeven">Edge (¢)</th>
                <th scope="col" class="name">Status</th>
              </tr>
            </thead>
            <tbody>
              @for (r of shown(); track r.market.symbol) {
                @let draft = draftOf(r);
                @let threshold = r.breakeven == null ? null : r.breakeven + draft.edge / 100;
                <tr [class.armed]="r.rule?.enabled">
                  <td><input type="checkbox" [checked]="!!r.rule?.enabled" [attr.aria-label]="'Auto trade ' + r.market.symbol"
                             (change)="save(r, { enabled: $any($event.target).checked })" /></td>
                  <th scope="row" class="name">
                    <button type="button" class="link" (click)="open.emit(r.market.symbol)" [title]="'Show ' + r.market.symbol + ' on the trading screen'">{{ r.market.symbol }}</button>
                    <span class="muted kind">{{ r.market.kind }}</span>
                  </th>
                  <td>{{ r.bid == null && r.ask == null ? (r.rule?.enabled ? 'waiting for prices' : 'not streaming') : cents(r.bid) + ' / ' + cents(r.ask) }}</td>
                  <td>{{ r.breakeven == null ? '–' : (r.breakeven * 100 | number: '1.2-2') + '¢' }}</td>
                  <td [class.hit]="threshold != null && r.ask != null && r.ask <= -threshold + 1e-9">{{ threshold == null ? '–' : cents(-threshold) }}</td>
                  <td [class.hit]="threshold != null && r.bid != null && r.bid >= threshold - 1e-9">{{ threshold == null ? '–' : cents(threshold) }}</td>
                  <td><input class="num" type="number" min="0" step="1" [value]="draft.quantity" [attr.aria-label]="r.market.symbol + ' quantity'"
                             (change)="save(r, { quantity: +$any($event.target).value })" /></td>
                  <td><input class="num" type="number" min="0" max="50" step="0.1" [value]="draft.edge" [attr.aria-label]="r.market.symbol + ' edge in cents'"
                             (change)="save(r, { edge_cents: +$any($event.target).value })" /></td>
                  <td class="name status">
                    @if (r.rule?.pending) { <span class="pending">waiting for both platforms</span> }
                    @else if (r.rule?.note) { {{ r.rule!.note }} }
                    @if (r.rule?.trades) { <span class="muted"> · {{ r.rule!.trades }} trade{{ r.rule!.trades === 1 ? '' : 's' }}@if (r.rule!.last_at) {, last {{ r.rule!.last_at | date: 'h:mm:ss a' }}}</span> }
                  </td>
                </tr>
              } @empty {
                <tr><td colspan="9" class="muted">{{ search() || onlyOn() ? 'No markets match.' : 'No markets yet: the market picker lists them once the games load.' }}</td></tr>
              }
            </tbody>
          </table>
        </div>
      }
    </div>
  `,
  styles: `
    .auto { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .head { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; }
    .switch { display: inline-flex; gap: 0.4rem; align-items: center; padding: 0.25rem 0.7rem; border: 1px solid var(--line); border-radius: 6px; font-weight: 700; }
    .switch.on { border-color: #e34948; color: #e34948; }
    .stopped { color: #e34948; font-weight: 600; }
    .funds { display: inline-flex; gap: 0.9rem; margin-left: auto; font-variant-numeric: tabular-nums; }
    .note { margin: 0; max-width: 60rem; font-size: 0.75rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .tools input[type='search'] { min-width: 16rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; }
    .error { color: #e34948; }
    .scroll { overflow: auto; max-height: 70vh; border: 1px solid var(--line); border-radius: 8px; }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.25rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    th[scope='row'] { font-weight: 400; }
    .name { text-align: left; }
    td:first-child, th:first-child { text-align: center; }
    tr.armed { background: color-mix(in srgb, var(--accent) 8%, transparent); }
    .link { padding: 0; border: 0; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
    .link:hover { color: var(--accent); text-decoration: underline; }
    .kind { margin-left: 0.4rem; font-size: 0.7rem; }
    input.num { width: 4.5rem; padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; text-align: right; }
    .hit { color: var(--accent); font-weight: 700; }
    .status { max-width: 26rem; overflow: hidden; text-overflow: ellipsis; }
    .pending { color: #d4a017; }
  `,
})
export class AutoTraderView implements OnInit {
  /** The auto trader as the server last sent it (with the paper state). */
  readonly state = input<AutoState | null>(null);
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  readonly funds = input<Funds[]>([]);
  readonly live = input<LiveStatus | null>(null);
  /** Show a market on the trading screen. */
  readonly open = output<string>();

  protected readonly markets = signal<AutoMarket[]>([]);
  protected readonly loading = signal(true);
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  protected readonly search = signal('');
  protected readonly onlyOn = signal(false);
  /** Rules as last saved from here, until the server's state has them. */
  private readonly saved = signal<Record<string, AutoRule>>({});

  protected readonly canTurnOn = computed(() => !!this.live()?.on);
  protected readonly offWhy = computed(() => (this.live()?.on ? '' : 'Turn live trading on first: the auto trader only places live orders.'));

  private readonly rules = computed(() => {
    const byServer = new Map((this.state()?.rules ?? []).map((r) => [r.symbol, r]));
    for (const [symbol, rule] of Object.entries(this.saved())) {
      if (!byServer.has(symbol)) {
        byServer.set(symbol, rule);
      }
    }
    return byServer;
  });

  protected readonly rows = computed<Row[]>(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const rules = this.rules();
    const known = new Set(this.markets().map((m) => m.symbol));
    // a rule whose market isn't listed now (its game not on show yet) still gets a row
    const extra: AutoMarket[] = [...rules.keys()].filter((s) => !known.has(s)).map((symbol) => ({ symbol, title: '', group: null, kind: null, fees: {} }));
    return [...this.markets(), ...extra]
      .filter((m) => !this.onlyOn() || rules.get(m.symbol)?.enabled)
      .filter((m) => words.every((w) => `${m.symbol} ${m.title} ${m.kind ?? ''}`.toLowerCase().includes(w)))
      .map((market) => {
        const snapshot = this.snapshots().get(market.symbol);
        const book = snapshot ? spreadBook(snapshot, 'Kalshi', 'Polymarket') : null;
        return {
          market,
          rule: rules.get(market.symbol) ?? null,
          bid: book?.bid.price ?? null,
          ask: book?.ask.price ?? null,
          breakeven: snapshot ? breakevenFee(quoteOf(snapshot, 'Kalshi'), quoteOf(snapshot, 'Polymarket'), market.fees) : null,
        };
      })
      .sort((a, b) => Number(!!b.rule?.enabled) - Number(!!a.rule?.enabled));
  });
  protected readonly shown = computed(() => this.rows().slice(0, ROWS));

  async ngOnInit(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/auto');
      const body = await response.json();
      if (!response.ok) {
        throw new Error(body.detail ?? `HTTP ${response.status}`);
      }
      this.markets.set(body.markets as AutoMarket[]);
    } catch (error) {
      this.error.set(`Couldn't load the markets (${(error as Error).message})`);
    } finally {
      this.loading.set(false);
    }
  }

  protected draftOf(row: Row): { quantity: number; edge: number } {
    return { quantity: row.rule?.quantity ?? 0, edge: row.rule?.edge_cents ?? 1 };
  }

  /** Save a change to a market's rule (the rest of it as it is). */
  protected async save(row: Row, change: Partial<Pick<AutoRule, 'enabled' | 'quantity' | 'edge_cents'>>): Promise<void> {
    const draft = this.draftOf(row);
    const rule = { enabled: row.rule?.enabled ?? false, quantity: draft.quantity, edge_cents: draft.edge, ...change };
    if (rule.enabled && !(rule.quantity >= 1)) {
      this.error.set(`Give ${row.market.symbol} a quantity of at least 1 first.`);
      return;
    }
    this.error.set('');
    try {
      const response = await fetch(`/api/predictions/trading/auto/rules/${encodeURIComponent(row.market.symbol)}`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(rule),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      const back = (body as AutoState).rules?.find((r) => r.symbol === row.market.symbol);
      if (back) {
        this.saved.update((s) => ({ ...s, [back.symbol]: back }));
      }
    } catch (error) {
      this.error.set(`Couldn't save ${row.market.symbol}'s rule: ${(error as Error).message}`);
    }
  }

  protected async setOn(on: boolean, box: HTMLInputElement): Promise<void> {
    if (on) {
      const armed = [...this.rules().values()].filter((r) => r.enabled && r.quantity >= 1);
      const contracts = armed.reduce((sum, r) => sum + r.quantity, 0);
      if (!armed.length) {
        this.error.set('Turn on a rule (with a quantity) first.');
        box.checked = false;
        return;
      }
      if (!confirm(`Turn the auto trader on? It will send real orders to Kalshi and Polymarket by itself on ${armed.length} market${armed.length === 1 ? '' : 's'} (up to ${contracts} contracts a trade across them), again and again while their prices are past the thresholds.`)) {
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

  protected cents(value: number | null): string {
    if (value == null) {
      return '–';
    }
    const c = Math.round(value * 1000) / 10;
    return `${c > 0 ? '+' : ''}${c}¢`;
  }
}
