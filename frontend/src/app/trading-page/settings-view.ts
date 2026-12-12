import { Component, input, output, signal } from '@angular/core';
import { PaperState, RestingState, TradingOptions } from '../predictions-page/paper';

/** The server's limits (trading/trading/auto_trader.py MAX_DELAY_MS, live_orders.py MAX_CUSHION_CENTS). */
export const MAX_LATENCY_MS = 5000;
export const MAX_CUSHION_CENTS = 10;
/** trading/trading/auto_trader.py MAX_GUARD_CENTS and MAX_FAST_SECONDS. */
export const MAX_GUARD_CENTS = 50;
export const MAX_FAST_SECONDS = 10;
/** trading/trading/auto_trader.py MAX_UNHEDGED_CAP, MAX_TOP, MAX_REST_MS and MAX_SETTLE_STOP_SECONDS. */
export const MAX_UNHEDGED_CAP = 100;
export const MAX_REST_MARKETS = 100;
export const MAX_REST_MS = 60_000;
export const MAX_SETTLE_STOP_SECONDS = 3600;

/** The trading screen's settings tab: paper latency, the live cushion and the auto trader's risky-price skips, kept on the server (so they apply to the auto
 * trader too, and last across restarts). Each change is saved at once. */
/** The groups the auto trader can be active in (the backend's auto_trader.INSTRUMENT_GROUPS). */
export const INSTRUMENT_GROUPS = [
  { id: 'football', name: 'Football (NFL, college)' },
  { id: 'basketball', name: 'Basketball (NBA, college)' },
  { id: 'soccer', name: 'Soccer' },
  { id: 'btc_daily', name: 'BTC daily (5PM ET)' },
  { id: 'btc_hourly', name: 'BTC hourly' },
  { id: 'btc_15m', name: 'BTC 15 minute' },
];

@Component({
  selector: 'app-settings-view',
  template: `
    <div class="settings-tab">
      @if (options(); as o) {
        <section class="setting" aria-labelledby="groups-title">
          <h2 id="groups-title">Active instrument groups</h2>
          <p class="muted">The auto trader trades only markets in the groups ticked (its resting orders too). Unticking a group pulls its resting orders.</p>
          <div class="controls" role="group" aria-labelledby="groups-title">
            @for (g of groups; track g.id) {
              @let on = groupOn(o, g.id);
              <label class="choice" [class.on]="on">
                <input #groupBox type="checkbox" [checked]="on" [disabled]="saving()"
                  (change)="save({ instrument_groups: toggled(o, g.id, groupBox.checked) }, groupBox, 'instrument_groups')" />
                {{ g.name }}
              </label>
            }
          </div>
          @if (o.instrument_groups && o.instrument_groups.length === 0) {
            <p class="error">No group is on: the auto trader has no markets to trade.</p>
          }
        </section>

        <section class="setting" aria-labelledby="order-type-title">
          <h2 id="order-type-title">Auto trader’s order type</h2>
          <div class="controls" role="radiogroup" aria-label="Order type">
            <label class="choice" [class.on]="(o.order_type ?? 'ioc') === 'ioc'">
              <input #iocRadio type="radio" name="order-type" value="ioc" [checked]="(o.order_type ?? 'ioc') === 'ioc'" [disabled]="saving()"
                (change)="save({ order_type: 'ioc' }, iocRadio, 'order_type')" />
              Take both at once (IOC)
            </label>
            <label class="choice" [class.on]="o.order_type === 'rest'">
              <input #restRadio type="radio" name="order-type" value="rest" [checked]="o.order_type === 'rest'" [disabled]="saving()"
                (change)="save({ order_type: 'rest' }, restRadio, 'order_type')" />
              Rest on Polymarket, take on Kalshi
            </label>
          </div>
          @if (o.order_type === 'rest') {
            <p class="muted">
              A post-only order rests on Polymarket at Kalshi’s price less Kalshi’s taker fee and the edge (more for a sell),
              moved as Kalshi moves and pulled at once when it no longer clears the edge. When it fills, the same amount is
              traded on Kalshi immediately, at the price it was priced against or up to the worst hedge past it. A hedge that
              can’t fill leaves that market stopped; more unhedged contracts than allowed stop the auto trader. Switching the
              auto trader off, or a platform going down, pulls every resting order.
            </p>
            <div class="controls">
              <label>Edge
                <input #edgeBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.rest_edge_cents ?? 3"
                  [disabled]="saving()" (change)="save({ rest_edge_cents: +edgeBox.value }, edgeBox, 'rest_edge_cents')" /> ¢
              </label>
              <label>Worst hedge
                <input #worstBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.worst_hedge_cents ?? 2"
                  [disabled]="saving()" (change)="save({ worst_hedge_cents: +worstBox.value }, worstBox, 'worst_hedge_cents')" /> ¢ past Kalshi’s price
              </label>
              <label>Hedge step
                <input #stepBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.hedge_step_cents ?? 2"
                  [disabled]="saving()" aria-label="Each hedge try after the first, this many cents worse"
                  (change)="save({ hedge_step_cents: +stepBox.value }, stepBox, 'hedge_step_cents')" /> ¢ worse each try
              </label>
              <label>Most unhedged
                <input #capBox type="number" class="num" min="0" [max]="maxUnhedged" step="1" [value]="o.unhedged_cap ?? 0"
                  [disabled]="saving()" (change)="save({ unhedged_cap: +capBox.value }, capBox, 'unhedged_cap')" /> contracts
              </label>
            </div>
            <div class="controls">
              <label>Markets at once
                <input #marketsBox type="number" class="num" min="1" [max]="maxRestMarkets" step="1" [value]="o.rest_markets ?? 3"
                  [disabled]="saving()" (change)="save({ rest_markets: +marketsBox.value }, marketsBox, 'rest_markets')" />
              </label>
              <label>Rest at least
                <input #restBox type="number" class="num" min="0" [max]="maxRestMs" step="250" [value]="o.min_rest_ms ?? 2000"
                  [disabled]="saving()" (change)="save({ min_rest_ms: +restBox.value }, restBox, 'min_rest_ms')" /> ms before moving
              </label>
              <label>Hold until Kalshi moves
                <input #holdBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" placeholder="off" [value]="o.rest_hold_cents ?? ''"
                  [disabled]="saving()" aria-label="Hold a resting order until Kalshi moves more than this many cents"
                  (change)="save({ rest_hold_cents: holdBox.value === '' ? null : +holdBox.value }, holdBox, 'rest_hold_cents')" /> ¢
              </label>
              <label>Stop
                <input #settleBox type="number" class="num" min="0" [max]="maxSettleStop" step="10" [value]="o.settle_stop_seconds ?? 60"
                  [disabled]="saving()" (change)="save({ settle_stop_seconds: +settleBox.value }, settleBox, 'settle_stop_seconds')" /> s before settlement (Bitcoin)
              </label>
            </div>
            <p class="muted">
              Edge {{ o.rest_edge_cents ?? 3 }}¢ beyond Kalshi’s fee; a hedge is tried 3 times on Kalshi: {{ hedgeTries(o) }}{{ o.market_hedge ? ', then at market (the market hedge, below)' : '' }};
              {{ (o.unhedged_cap ?? 0) === 0 ? 'the first unhedged contract stops it' : 'stops past ' + o.unhedged_cap + ' unhedged contracts' }}.
              @if (o.rest_hold_cents) {
                An order stays put (not moved or pulled for Kalshi’s price) until Kalshi moves more than {{ o.rest_hold_cents }}¢ from the price
                it was priced against: fewer orders and cancels, but it may then clear up to {{ o.rest_hold_cents }}¢ less than the edge
                ({{ holdNote(o) }}), and its hedge may fill up to {{ (o.worst_hedge_cents ?? 2) + o.rest_hold_cents }}¢ past the price it was priced against.
              } @else {
                No hold: each order is moved or pulled as soon as Kalshi’s price changes it.
              }
              A gap in Kalshi’s depth to hedge on shorter than 1.5 s doesn’t pull an order (a fill during one may not hedge).
              Paper fills are optimistic: one counts as soon as Polymarket’s book reaches its price, ignoring orders ahead of it.
            </p>
            @if (resting(); as r) {
              @if (r.quotes.length) {
                <table class="resting">
                  <thead><tr><th>Market</th><th>Polymarket</th><th>Kalshi</th><th>State</th></tr></thead>
                  <tbody>
                    @for (q of r.quotes; track q.symbol + q.action) {
                      <tr>
                        <td>{{ q.symbol }}</td>
                        <td>{{ q.action }} {{ q.quantity - q.filled }} at {{ q.price.toFixed(2) }}</td>
                        <td>{{ q.kalshi_price.toFixed(2) }}</td>
                        <td>{{ q.state }}{{ q.live ? '' : ' (paper)' }}</td>
                      </tr>
                    }
                  </tbody>
                </table>
              } @else {
                <p class="muted">No resting orders now.</p>
              }
              @if (r.hedging || r.unhedged) {
                <p class="muted">Hedging {{ r.hedging }}; unhedged {{ r.unhedged }}.</p>
              }
              @for (s of stoppedMarkets(r); track s[0]) {
                <p class="error">{{ s[0] }}: {{ s[1] }}</p>
              }
            }
          } @else {
            <p class="muted">
              When a market’s spread is far enough past breakeven, both legs go at once as immediate-or-cancel orders.
            </p>
          }
        </section>

        <section class="setting" aria-labelledby="hedge-title">
          <h2 id="hedge-title">Market hedge</h2>
          <p class="muted">
            Live: when one leg fills and the other doesn’t right away, the other leg is sent again as a market order for
            what’s missing (an immediate-or-cancel order at 99¢ to buy or 1¢ to sell, so it takes whatever the book has). If
            the other leg may still be working (no final answer from its platform), it is cancelled first and what it filled
            meanwhile is counted; if that can’t be confirmed, nothing more is sent. Without a worst price, a market order
            can fill well past the price seen; with one, it fills no worse than that many cents past the price seen for the
            leg, and whatever doesn’t fill there is left unhedged. Resting orders’ hedges are sent at market after their last
            try on Kalshi misses. Paper trades are not affected.
          </p>
          <div class="controls">
            <label class="switch" [class.on]="o.market_hedge">
              <input #hedgeBox type="checkbox" role="switch" [checked]="!!o.market_hedge" [disabled]="saving()"
                (change)="save({ market_hedge: hedgeBox.checked }, hedgeBox, 'market_hedge')" />
              {{ o.market_hedge ? 'On' : 'Off' }}
            </label>
            <label>Worst price
              <input #hedgeCapBox type="number" class="num" min="0" [max]="maxHedgeCap" step="0.5" placeholder="no cap"
                [value]="o.market_hedge_cents ?? ''" [disabled]="saving()" aria-label="Market hedge worst price, cents past the price seen"
                (change)="save({ market_hedge_cents: hedgeCapBox.value === '' ? null : +hedgeCapBox.value }, hedgeCapBox, 'market_hedge_cents')" /> ¢ past the price seen
            </label>
            <span class="muted">{{ o.market_hedge_cents == null ? 'Empty: no cap (99¢ to buy, 1¢ to sell).' : 'Buys at most ' + o.market_hedge_cents + '¢ above, sells at least ' + o.market_hedge_cents + '¢ below.' }}</span>
          </div>
        </section>

        @if (!live()) {
        <section class="setting" aria-labelledby="latency-title">
          <h2 id="latency-title">Paper latency</h2>
          <p class="muted">
            New paper orders (yours and the auto trader’s) reach the paper book this much later, and fill against the prices
            then, as a real order reaches an exchange. Slippage is measured from the price when it was sent. Live orders are
            never held back: they have real latency, and turning live trading on switches this off.
          </p>
          <div class="controls">
            <label class="switch" [class.on]="o.paper_delay_on">
              <input #latencyBox type="checkbox" role="switch" [checked]="o.paper_delay_on" [disabled]="saving()"
                (change)="save({ paper_delay_on: latencyBox.checked }, latencyBox, 'paper_delay_on')" />
              {{ o.paper_delay_on ? 'On' : 'Off' }}
            </label>
            <label>Delay
              <input #msBox type="number" class="num" min="0" [max]="maxLatency" step="50" [value]="o.paper_delay_ms" [disabled]="saving()"
                (change)="save({ paper_delay_ms: +msBox.value }, msBox, 'paper_delay_ms')" /> ms
            </label>
            <span class="muted">0 to {{ maxLatency }} ms. Around 100–300 ms is typical from a home connection.</span>
          </div>
        </section>
        } @else {
        <section class="setting" aria-labelledby="cushion-title">
          <h2 id="cushion-title">Live cushion</h2>
          <p class="muted">
            When a live order fills, each leg goes to its platform as an immediate-or-cancel limit order at the price seen, plus
            this cushion: a buy may fill up to this much dearer, a sell this much cheaper. Whatever can’t fill within it at
            once is cancelled. Both legs together can cost up to twice this on the spread.
          </p>
          <div class="controls">
            <label>Cushion
              <input #cushionBox type="number" class="num" min="0" [max]="maxCushion" step="0.5"
                [value]="o.cushion_cents ?? ''" [placeholder]="o.cushion_default" [disabled]="saving()"
                (change)="save({ cushion_cents: cushionBox.value === '' ? null : +cushionBox.value }, cushionBox, 'cushion_cents')" /> ¢
            </label>
            <span class="muted">
              Now {{ o.cushion_cents ?? o.cushion_default }}¢ a leg{{ o.cushion_cents == null ? ' (the default)' : '' }}.
              0 to {{ maxCushion }}¢; leave it empty for the default ({{ o.cushion_default }}¢).
            </span>
          </div>
        </section>
        }

        <section class="setting" aria-labelledby="skip-title">
          <h2 id="skip-title">Skip risky prices</h2>
          <p class="muted">
            The auto trader (paper and live) passes up an edge that is probably gone before an order could reach it. Each
            check is off while its box is empty; a skip shows in the auto trader’s notes.
          </p>
          <div class="controls">
            <label>Fast market: either platform moved
              <input #fastBox type="number" class="num" min="0" [max]="maxGuard" step="0.5"
                [value]="o.fast_move_cents ?? ''" placeholder="off" [disabled]="saving()"
                (change)="save({ fast_move_cents: fastBox.value === '' ? null : +fastBox.value }, fastBox, 'fast_move_cents')" /> ¢
            </label>
            <label>within
              <input #secondsBox type="number" class="num" min="0.5" [max]="maxFastSeconds" step="0.5"
                [value]="o.fast_seconds" [disabled]="saving()"
                (change)="save({ fast_seconds: +secondsBox.value }, secondsBox, 'fast_seconds')" /> s
            </label>
            <span class="muted">
              {{ o.fast_move_cents == null ? 'Off.' : 'Skips while either price has moved ' + o.fast_move_cents + '¢ or more in the last ' + o.fast_seconds + ' s.' }}
            </span>
          </div>
          <div class="controls">
            <label>Most past the threshold
              <input #pastBox type="number" class="num" min="0" [max]="maxGuard" step="0.5"
                [value]="o.max_past_cents ?? ''" placeholder="off" [disabled]="saving()"
                (change)="save({ max_past_cents: pastBox.value === '' ? null : +pastBox.value }, pastBox, 'max_past_cents')" /> ¢
            </label>
            <span class="muted">
              {{ o.max_past_cents == null ? 'Off: any edge past the threshold is traded.' : 'Skips a book more than ' + o.max_past_cents + '¢ past the threshold.' }}
            </span>
          </div>
        </section>
        <p class="muted">{{ live() ? 'Live mode: paper latency is set in paper mode.' : 'Paper mode: the live cushion is set in live mode.' }}</p>
        @if (error()) {
          <p class="error" role="alert">{{ error() }}</p>
        }
      } @else {
        <p class="muted">Loading the settings…</p>
      }
    </div>
  `,
  styles: `
    .settings-tab { display: grid; gap: 1rem; max-width: 52rem; padding: 0.5rem 0; }
    .setting { border: 1px solid var(--line); border-radius: 8px; padding: 0.9rem 1rem; }
    h2 { margin: 0 0 0.3rem; font-size: 1rem; }
    p { margin: 0 0 0.7rem; font-size: 0.85rem; line-height: 1.45; }
    .controls { display: flex; flex-wrap: wrap; align-items: center; gap: 0.6rem 1rem; font-size: 0.85rem; }
    .controls .muted { font-size: 0.78rem; }
    .num { width: 5rem; padding: 0.15rem 0.35rem; font: inherit; }
    .switch { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.2rem 0.7rem; border: 1px solid var(--line); border-radius: 999px; font-weight: 600; }
    .switch.on { border-color: var(--accent); color: var(--accent); }
    .choice { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.2rem 0.7rem; border: 1px solid var(--line); border-radius: 999px; }
    .choice.on { border-color: var(--accent); color: var(--accent); font-weight: 600; }
    .resting { border-collapse: collapse; font-size: 0.8rem; margin: 0.3rem 0 0.5rem; }
    .resting th, .resting td { text-align: left; padding: 0.15rem 0.8rem 0.15rem 0; }
    .resting th { color: var(--muted); font-weight: 500; }
    .error { color: var(--down); }
  `,
})
export class SettingsView {
  readonly options = input<TradingOptions | null>(null);
  /** Live mode shows the live cushion; paper mode, the paper latency. */
  readonly live = input(false);
  /** The auto trader's resting orders, shown with their settings. */
  readonly resting = input<RestingState | null>(null);
  /** The server's new state once a change is saved. */
  readonly changed = output<PaperState>();

  protected readonly maxLatency = MAX_LATENCY_MS;
  protected readonly maxCushion = MAX_CUSHION_CENTS;
  protected readonly maxGuard = MAX_GUARD_CENTS;
  protected readonly maxFastSeconds = MAX_FAST_SECONDS;
  protected readonly maxUnhedged = MAX_UNHEDGED_CAP;
  protected readonly maxRestMarkets = MAX_REST_MARKETS;
  protected readonly maxRestMs = MAX_REST_MS;
  protected readonly maxSettleStop = MAX_SETTLE_STOP_SECONDS;
  protected readonly maxHedgeCap = 98;

  protected readonly groups = INSTRUMENT_GROUPS;

  /** Whether a group is on (never set: every group). */
  protected groupOn(o: TradingOptions, id: string): boolean {
    return !o.instrument_groups || o.instrument_groups.includes(id);
  }

  /** The groups on, with `id` switched on or off, in order. */
  protected toggled(o: TradingOptions, id: string, on: boolean): string[] {
    return INSTRUMENT_GROUPS.map((g) => g.id).filter((g) => (g === id ? on : this.groupOn(o, g)));
  }

  /** What an order held still clears at worst: edge less the hold. */
  /** How far past Kalshi's price each hedge try may fill: the worst hedge (plus the hold), then a step more each try. */
  protected hedgeTries(o: TradingOptions): string {
    const first = (o.worst_hedge_cents ?? 2) + (o.rest_hold_cents ?? 0);
    const step = o.hedge_step_cents ?? 2;
    return [0, 1, 2].map((i) => `${Math.round((first + step * i) * 100) / 100}¢`).join(', ') + ' past the price it was priced against';
  }

  protected holdNote(o: TradingOptions): string {
    const left = Math.round(((o.rest_edge_cents ?? 3) - (o.rest_hold_cents ?? 0)) * 100) / 100;
    return left < 0 ? `a loss of up to ${-left}¢ a contract` : `at least ${left}¢ a contract`;
  }

  protected stoppedMarkets(r: RestingState): [string, string][] {
    return Object.entries(r.stopped);
  }
  protected readonly saving = signal(false);
  protected readonly error = signal('');

  /** Save a change (the rest as they are). On failure, put its control (`control`, showing `key`) back as it was. */
  protected async save(change: Partial<TradingOptions>, control: HTMLInputElement, key: keyof TradingOptions): Promise<void> {
    const current = this.options();
    if (!current) {
      return;
    }
    const next = { ...current, ...change };
    this.error.set('');
    this.saving.set(true);
    try {
      const response = await fetch('/api/predictions/trading/options', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          paper_delay_on: next.paper_delay_on, paper_delay_ms: next.paper_delay_ms, cushion_cents: next.cushion_cents,
          fast_move_cents: next.fast_move_cents ?? null, fast_seconds: next.fast_seconds ?? 2, max_past_cents: next.max_past_cents ?? null,
          order_type: next.order_type ?? 'ioc', rest_edge_cents: next.rest_edge_cents ?? 3, worst_hedge_cents: next.worst_hedge_cents ?? 2,
          unhedged_cap: next.unhedged_cap ?? 0, rest_markets: next.rest_markets ?? 3, min_rest_ms: next.min_rest_ms ?? 2000,
          settle_stop_seconds: next.settle_stop_seconds ?? 60, market_hedge: !!next.market_hedge,
          market_hedge_cents: next.market_hedge_cents ?? null,
          instrument_groups: next.instrument_groups ?? null, rest_hold_cents: next.rest_hold_cents ?? null,
          hedge_step_cents: next.hedge_step_cents ?? 2,
        }),
      });
      if (response.ok) {
        this.changed.emit(await response.json());
        return;
      }
      const body = await response.json().catch(() => ({}));
      this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't save the setting (HTTP ${response.status})`);
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.saving.set(false);
    }
    if (key === 'paper_delay_on' || key === 'market_hedge') {
      control.checked = !!current[key];
    } else if (key === 'instrument_groups') {
      control.checked = !control.checked; // as it was
    } else if (key === 'order_type') {
      control.checked = false;  // the other choice stays checked, as it was
    } else {
      control.value = String(current[key] ?? '');
    }
  }
}
