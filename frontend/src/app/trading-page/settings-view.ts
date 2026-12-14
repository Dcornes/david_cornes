import { NgTemplateOutlet } from '@angular/common';
import { Component, computed, effect, ElementRef, input, output, signal, untracked, viewChild } from '@angular/core';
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
 * trader too, and last across restarts). Changes are made in a table and saved together with its Submit button. */
/** The settings an instrument group can have its own value for (the backend's auto_trader.GROUP_KEYS). */
export type GroupKey = 'rest_edge_cents' | 'worst_hedge_cents' | 'hedge_step_cents' | 'rest_hold_cents' | 'min_rest_ms'
  | 'settle_stop_seconds' | 'market_hedge' | 'market_hedge_cents' | 'fast_move_cents' | 'fast_seconds' | 'max_past_cents'
  | 'min_bid_cents' | 'max_ask_cents' | 'skip_mid_from_cents' | 'skip_mid_to_cents' | 'skip_mid2_from_cents' | 'skip_mid2_to_cents'
  | 'quantity' | 'edge_cents' | 'rest_min_depth' | 'fast_pause_seconds'
  | 'inplay_edge_cents' | 'inplay_quantity' | 'edge_per_move' | 'edge_per_spread' | 'late_edge_cents' | 'late_seconds'
  | 'depth_share' | 'max_imbalance' | 'fill_cooldown_seconds' | 'market_loss_limit' | 'min_fill_contracts';
/** Resting orders' dynamic settings (the backend's auto_trader.DYNAMIC_KEYS): each off (null) unless set. */
const DYNAMIC_KEYS = ['inplay_edge_cents', 'inplay_quantity', 'edge_per_move', 'edge_per_spread', 'late_edge_cents', 'late_seconds',
  'depth_share', 'max_imbalance', 'fill_cooldown_seconds', 'market_loss_limit', 'day_loss_limit', 'min_fill_contracts'] as const;
/** Those that can be off (null). */
const NULLABLE: string[] = ['rest_hold_cents', 'rest_min_depth', 'market_hedge_cents', 'fast_move_cents', 'max_past_cents', 'min_bid_cents', 'max_ask_cents',
  'skip_mid_from_cents', 'skip_mid_to_cents', 'skip_mid2_from_cents', 'skip_mid2_to_cents', ...DYNAMIC_KEYS];

/** Where the window's top is covered at `x` by a bar that stays put (the trading page's sticky
 * accounts bar): the bottom of it, or 0. */
function coveredTop(box: HTMLElement, x: number): number {
  for (const hit of document.elementsFromPoint(x, 1)) {  // every layer there, top first: the grid's own headers skipped
    if (box.contains(hit)) {
      continue;
    }
    for (let e: Element | null = hit; e && e !== document.body; e = e.parentElement) {
      if (e.contains(box)) {
        break;
      }
      const position = getComputedStyle(e).position;
      if (position === 'sticky' || position === 'fixed') {
        return Math.max(0, e.getBoundingClientRect().bottom);
      }
    }
  }
  return 0;
}

/** The groups the auto trader can be active in (the backend's auto_trader.INSTRUMENT_GROUPS). */
export const INSTRUMENT_GROUPS = [
  { id: 'football', name: 'Football (NFL, college)', short: 'Football' },
  { id: 'basketball', name: 'Basketball (NBA, college)', short: 'Basketball' },
  { id: 'hockey', name: 'Hockey (NHL)', short: 'Hockey' },
  { id: 'tennis', name: 'Tennis (ATP, WTA)', short: 'Tennis' },
  { id: 'soccer', name: 'Soccer', short: 'Soccer' },
  { id: 'btc_daily', name: 'BTC daily (5PM ET)', short: 'BTC daily' },
  { id: 'btc_hourly', name: 'BTC hourly', short: 'BTC hourly' },
  { id: 'btc_15m', name: 'BTC 15 minute', short: 'BTC 15m' },
];

/** An instrument group's short name (its id if not known; '' for none). */
export function groupName(id: string | null | undefined): string {
  return id ? (INSTRUMENT_GROUPS.find((g) => g.id === id)?.short ?? id) : '';
}

/** A grey row of the settings grid (an instrument group, or Bitcoin's three) and the rows under it. */
interface Family {
  id: string;
  name: string;
  btc: boolean;
  subs: { id: string; name: string }[];
}

/** A column of the settings grid: a setting each group and league can have its own value for. */
interface GridColumn {
  key: GroupKey;
  label: string;
  unit: string;
  section: string;
  title: string;
  /** Only with this order type. */
  only?: 'ioc' | 'rest';
}

const GRID_COLUMNS: GridColumn[] = [
  { key: 'quantity', label: 'Quantity', unit: '', section: 'Size', title: "Contracts a trade (a resting order's size). 0: not traded." },
  { key: 'edge_cents', label: 'Edge', unit: ' ¢', section: 'Size', only: 'ioc', title: 'Wanted past the adjusted breakeven before both legs go.' },
  { key: 'min_fill_contracts', label: 'Least fill', unit: '', section: 'Size', only: 'ioc', title: 'Trades only with at least this many contracts at or better than its price (both exchanges together): no part-contract fills whose fees eat the edge. Off: any.' },
  { key: 'rest_edge_cents', label: 'Edge', unit: ' ¢', section: 'Resting orders', only: 'rest', title: "Beyond Kalshi's taker fee." },
  { key: 'worst_hedge_cents', label: 'Worst hedge', unit: ' ¢', section: 'Resting orders', only: 'rest', title: "How far past Kalshi's price the first hedge try may fill." },
  { key: 'hedge_step_cents', label: 'Hedge step', unit: ' ¢', section: 'Resting orders', only: 'rest', title: 'Each hedge try after the first, this much worse.' },
  { key: 'min_rest_ms', label: 'Rest at least', unit: ' ms', section: 'Resting orders', only: 'rest', title: 'Before an order is moved to a better price (it is still pulled at once when it stops clearing the edge).' },
  { key: 'rest_hold_cents', label: 'Hold until Kalshi moves', unit: ' ¢', section: 'Resting orders', only: 'rest', title: "An order stays put until Kalshi moves more than this from the price it was priced against: fewer moves, but it may clear up to this much less than the edge. Off: moved or pulled as soon as Kalshi's price changes it." },
  { key: 'rest_min_depth', label: 'Least Kalshi depth', unit: ' ×', section: 'Resting orders', only: 'rest', title: "An order is pulled when Kalshi has less than this many times its quantity to hedge on, counting every price from Kalshi's best to the worst hedge (plus the hold). Each side is checked on its own. Off: it only needs its quantity at Kalshi's best price." },
  { key: 'settle_stop_seconds', label: 'Stop before settlement', unit: ' s', section: 'Resting orders', only: 'rest', title: 'Bitcoin markets: no resting orders this close to settlement.' },
  { key: 'market_hedge', label: 'Market hedge', unit: '', section: 'Market hedge', title: "Live: a leg that doesn't fill right away is sent again as a market order for what's missing (resting orders' hedges after their last try). Paper trades are not affected." },
  { key: 'market_hedge_cents', label: 'Worst price', unit: ' ¢', section: 'Market hedge', title: 'The market hedge buys at most this far above, and sells at least this far below, the price seen. Off: no cap (99¢ to buy, 1¢ to sell).' },
  { key: 'fast_move_cents', label: 'Fast market move', unit: ' ¢', section: 'Skip risky prices', title: 'Skips (and pulls resting orders) while either platform has moved this much or more within the window. Off: no fast-market check.' },
  { key: 'fast_seconds', label: 'Window', unit: ' s', section: 'Skip risky prices', title: 'The fast-market window.' },
  { key: 'fast_pause_seconds', label: 'Pause', unit: ' s', section: 'Skip risky prices', title: 'After a fast move, the market is sat out this long, then traded and quoted again. 0: once the move has left the window.' },
  { key: 'max_past_cents', label: 'Most past threshold', unit: ' ¢', section: 'Skip risky prices', title: 'Skips a book more than this past the threshold (likely a stale quote). Off: any edge is traded.' },
  { key: 'min_bid_cents', label: 'Lowest bid', unit: ' ¢', section: 'Which prices it quotes', title: 'Only markets where both exchanges bid this or more (no bid: skipped).' },
  { key: 'max_ask_cents', label: 'Highest ask', unit: ' ¢', section: 'Which prices it quotes', title: 'Only markets where both exchanges ask this or less (no ask: skipped).' },
  { key: 'skip_mid_from_cents', label: 'Skip mids from', unit: ' ¢', section: 'Which prices it quotes', title: 'Skips markets whose mid (both exchanges averaged) is in this band (set both ends).' },
  { key: 'skip_mid_to_cents', label: 'to', unit: ' ¢', section: 'Which prices it quotes', title: 'The end of the band of mids skipped.' },
  { key: 'skip_mid2_from_cents', label: 'Also skip from', unit: ' ¢', section: 'Which prices it quotes', title: 'A second band of mids to skip (set both ends).' },
  { key: 'skip_mid2_to_cents', label: 'to', unit: ' ¢', section: 'Which prices it quotes', title: 'The end of the second band.' },
  { key: 'inplay_edge_cents', label: 'In-play edge', unit: ' ¢', section: 'In play', only: 'rest', title: "The resting edge once a game is under way (past its start). Off: the same edge as pregame." },
  { key: 'inplay_quantity', label: 'In-play quantity', unit: '', section: 'In play', only: 'rest', title: 'Contracts a resting order once a game is under way. 0: no resting orders in play. Off: the same quantity as pregame.' },
  { key: 'edge_per_move', label: 'Per ¢ Kalshi moved', unit: ' ¢', section: 'Edge grows with', only: 'rest', title: "Edge added for each cent Kalshi's mid moved within the fast-market window: jumpy markets ask for more. Off: none." },
  { key: 'edge_per_spread', label: "Per ¢ of Kalshi's spread", unit: ' ¢', section: 'Edge grows with', only: 'rest', title: "Edge added for each cent of Kalshi's spread past 1¢ (a wide spread: a thin hedge, a stale mid). Off: none." },
  { key: 'late_edge_cents', label: 'Near settlement', unit: ' ¢', section: 'Edge grows with', only: 'rest', title: 'Edge added within the window below of settlement (markets whose settlement is known: Bitcoin). Off: none.' },
  { key: 'late_seconds', label: 'Within', unit: ' s', section: 'Edge grows with', only: 'rest', title: 'How close to settlement the extra edge starts.' },
  { key: 'depth_share', label: "Share of Kalshi's depth", unit: '', section: 'Size and book', only: 'rest', title: "An order is at most this share (0 to 1) of what Kalshi has from its best price to the hedge's worst: smaller in thin markets instead of none (under 1 contract: none). Off: the full quantity." },
  { key: 'max_imbalance', label: 'Most book lean', unit: ' ×', section: 'Size and book', only: 'rest', title: "A side is skipped while Polymarket has more than this many times as much at the top against it (a buy: offered against bid). Off: no check." },
  { key: 'fill_cooldown_seconds', label: 'Cooldown after a fill', unit: ' s', section: 'After fills', only: 'rest', title: 'After a fill, the market gets no resting orders (both pulled) for this long: fills come in runs from someone who knows more. Off: none.' },
  { key: 'market_loss_limit', label: 'Market loss limit', unit: ' $', section: 'After fills', only: 'rest', title: "A market whose resting fills have lost this much today (to local midnight) gets no more resting orders. Off: no limit." },
];

/** Each setting's section on this tab (the Backtest tab groups the settings it searches the same way). */
export const SETTING_SECTIONS: Record<string, string> = Object.fromEntries(GRID_COLUMNS.map((c) => [c.key, c.section]));

const FOLDED_KEY = 'settings-folded-groups';

function readFolded(): string[] {
  try {
    const saved = JSON.parse(localStorage.getItem(FOLDED_KEY) ?? '[]');
    return Array.isArray(saved) ? saved.filter((x) => typeof x === 'string') : [];
  } catch {
    return [];
  }
}

@Component({
  selector: 'app-settings-view',
  imports: [NgTemplateOutlet],
  template: `
    <div class="settings-tab">
      @if (shown(); as o) {
        <form (submit)="$event.preventDefault(); submit()">
          <table class="settings general">
            <colgroup><col class="label-col" /><col class="value-col" /><col /></colgroup>
            <thead><tr><th scope="col">General</th><th scope="col">Value</th><th scope="col">What it does</th></tr></thead>
            <tbody>
              <tr [class.changed]="isChanged('order_type')">
                <th scope="row">Order type</th>
                <td colspan="2">
                  <div class="choices" role="radiogroup" aria-label="Order type">
                    <label class="choice" [class.on]="(o.order_type ?? 'ioc') === 'ioc'">
                      <input type="radio" name="order-type" value="ioc" [checked]="(o.order_type ?? 'ioc') === 'ioc'" [disabled]="saving()" (change)="edit({ order_type: 'ioc' })" />
                      Take both at once (IOC)
                    </label>
                    <label class="choice" [class.on]="o.order_type === 'rest'">
                      <input type="radio" name="order-type" value="rest" [checked]="o.order_type === 'rest'" [disabled]="saving()" (change)="edit({ order_type: 'rest' })" />
                      Rest on Polymarket, take on Kalshi
                    </label>
                  </div>
                  @if (o.order_type !== 'rest') {
                    <span class="muted">When a market’s spread is far enough past breakeven, both legs go at once as immediate-or-cancel orders.</span>
                  } @else {
                    <span class="muted">
                      A post-only order rests on Polymarket at Kalshi’s price less Kalshi’s taker fee and the edge (more for a sell),
                      moved as Kalshi moves and pulled at once when it no longer clears the edge. When it fills, the same amount is
                      traded on Kalshi immediately. Switching the auto trader off, or a platform going down, pulls every resting order.
                    </span>
                  }
                </td>
              </tr>
              @if (o.order_type === 'rest') {
                <tr [class.changed]="isChanged('unhedged_cap')">
                  <th scope="row"><label for="s-cap">Most unhedged</label></th>
                  <td><input id="s-cap" #capBox type="number" class="num" min="0" [max]="maxUnhedged" step="1" [value]="o.unhedged_cap ?? 0" [disabled]="saving()" (input)="edit({ unhedged_cap: need(capBox) })" /> contracts</td>
                  <td class="muted">{{ (o.unhedged_cap ?? 0) === 0 ? 'The first unhedged contract stops the auto trader.' : 'Stops past ' + o.unhedged_cap + ' unhedged contracts.' }}</td>
                </tr>
                <tr [class.changed]="isChanged('day_loss_limit')">
                  <th scope="row"><label for="s-day-loss">Day loss limit</label></th>
                  <td>$ <input id="s-day-loss" #dayLossBox type="number" class="num" min="0" step="1" placeholder="off" [value]="o.day_loss_limit ?? ''" [disabled]="saving()" (input)="edit({ day_loss_limit: optional(dayLossBox) })" /></td>
                  <td class="muted">{{ o.day_loss_limit ? 'No more resting orders today once all markets together have lost $' + o.day_loss_limit + ' (to local midnight).' : 'Off: no limit for the day.' }}</td>
                </tr>
                <tr [class.changed]="isChanged('rest_markets')">
                  <th scope="row"><label for="s-markets">Markets at once</label></th>
                  <td><input id="s-markets" #marketsBox type="number" class="num" min="1" [max]="maxRestMarkets" step="1" [value]="o.rest_markets ?? 3" [disabled]="saving()" (input)="edit({ rest_markets: need(marketsBox) })" /></td>
                  <td class="muted">Markets with resting orders at the same time.</td>
                </tr>
              }
              @if (!live()) {
                <tr [class.changed]="isChanged('paper_delay_on') || isChanged('paper_delay_ms')">
                  <th scope="row">Paper latency</th>
                  <td>
                    <label class="switch" [class.on]="o.paper_delay_on">
                      <input #latencyBox type="checkbox" role="switch" [checked]="o.paper_delay_on" [disabled]="saving()" (change)="edit({ paper_delay_on: latencyBox.checked })" />
                      {{ o.paper_delay_on ? 'On' : 'Off' }}
                    </label>
                    <input id="s-delay" #msBox type="number" class="num" min="0" [max]="maxLatency" step="50" [value]="o.paper_delay_ms" [disabled]="saving()" aria-label="Delay" (input)="edit({ paper_delay_ms: need(msBox) })" /> ms
                  </td>
                  <td class="muted">New paper orders reach the paper book this much later (0 to {{ maxLatency }} ms; 100–300 ms is typical from home), and fill against the prices then. Live orders are never held back.</td>
                </tr>
              } @else {
                <tr [class.changed]="isChanged('cushion_cents')">
                  <th scope="row"><label for="s-cushion">Live cushion</label></th>
                  <td><input id="s-cushion" #cushionBox type="number" class="num" min="0" [max]="maxCushion" step="0.5" [value]="o.cushion_cents ?? ''" [placeholder]="o.cushion_default" [disabled]="saving()" (input)="edit({ cushion_cents: optional(cushionBox) })" /> ¢</td>
                  <td class="muted">An IOC leg may fill this much past the price seen. Now {{ o.cushion_cents ?? o.cushion_default }}¢ a leg{{ o.cushion_cents == null ? ' (the default)' : '' }}; empty for the default ({{ o.cushion_default }}¢).</td>
                </tr>
              }
            </tbody>
          </table>

          <section class="grid-wrap" aria-labelledby="grid-title">
            <h3 id="grid-title">By instrument</h3>
            <p class="muted">Grey rows are each group's settings, for every market in it; the rows under a group are its leagues (Bitcoin: its kinds of market), each with
              optional settings of its own. An empty box uses the row above it (its value shown faintly); "All groups" is the value for every group with none of its own.
              Type "off" to switch a setting off for that row. Hover a column's name for what it does.</p>
            @if (!anyOn(o)) {
              <p class="error">No group is on: the auto trader has no markets to trade.</p>
            }
            <div class="grid-scroll" #gridScroll [style.--page-shift]="pageShift() + 'px'" [style.--sec-h]="sectionHeight()">
              <table class="grid">
                <thead>
                  <tr class="sections">
                    <th scope="col" rowspan="2" class="inst">Instrument</th>
                    <th scope="col" rowspan="2" class="on-col" title="Trade this group or league. Unticking pulls its resting orders.">Enabled</th>
                    @for (sec of sectionsOf(o); track sec.name) {
                      <th scope="colgroup" [attr.colspan]="sec.columns.length" class="sec">{{ sec.name }}</th>
                    }
                  </tr>
                  <tr>
                    @for (c of columnsOf(o); track c.key) {
                      <th scope="col" class="col" [title]="c.title">{{ c.label }}<span class="unit">{{ c.unit }}</span></th>
                    }
                  </tr>
                </thead>
                <tbody>
                  <tr class="all">
                    <th scope="row" class="inst">All groups
                      <button type="button" class="fold-all link" (click)="foldAll(!allFolded())">{{ allFolded() ? 'Expand all' : 'Collapse all' }}</button>
                    </th>
                    <td class="on-col"></td>
                    @for (c of columnsOf(o); track c.key) {
                      <td [class.cell-changed]="isChanged(c.key)">
                        @if (c.key === 'market_hedge') {
                          <select [value]="o.market_hedge ? 'on' : 'off'" [disabled]="saving()" [attr.aria-label]="c.label + ', all groups'" (change)="edit({ market_hedge: $any($event.target).value === 'on' })">
                            <option value="on" [selected]="o.market_hedge">On</option><option value="off" [selected]="!o.market_hedge">Off</option>
                          </select>
                        } @else {
                          <input type="text" inputmode="decimal" class="num" [value]="typed('*', c.key, baseValue(o, c.key)) ?? baseText(o, c.key)" [placeholder]="nullable(c.key) ? 'off' : ''"
                                 [disabled]="saving()" [attr.aria-label]="c.label + ', all groups'" (input)="editBase(c.key, $any($event.target).value)" />
                        }
                      </td>
                    }
                  </tr>
                  @for (f of families; track f.id) {
                    @let familyOn = familyOnState(o, f.id);
                    <tr class="family">
                      <th scope="row" class="inst">
                        @if (f.subs.length) {
                          <button type="button" class="fold" [class.folded]="folded().has(f.id)" [attr.aria-expanded]="!folded().has(f.id)"
                                  [attr.aria-label]="(folded().has(f.id) ? 'Show ' : 'Hide ') + f.name + '’s ' + (f.btc ? 'kinds' : 'leagues')"
                                  (click)="fold(f.id)"></button>
                        }
                        @let kinds = typesOf(o, f.id);
                        @if (kinds.length > 1) {
                          @let off = offCount(o, f.id);
                          <details class="kinds" [class.changed]="typesChanged(f.id)">
                            <summary [attr.aria-label]="'Kinds of market ' + f.name + ' trades' + (off ? ': ' + off + ' off' : '')">{{ f.name }}@if (off) {<span class="off-count">{{ kinds.length - off }}/{{ kinds.length }}</span>}</summary>
                            <div class="kinds-menu" role="group" [attr.aria-label]="'Kinds of market ' + f.name + ' trades'">
                              @for (k of kinds; track k[0]) {
                                <label><input #kindBox type="checkbox" [checked]="typeOn(o, f.id, k[0])" [disabled]="saving()"
                                              (change)="setType(o, f.id, k[0], kindBox.checked)" /> {{ k[1] }}</label>
                              }
                              <span class="muted small">Unticked kinds aren't traded (their resting orders are pulled). Save to apply.</span>
                            </div>
                          </details>
                        } @else { {{ f.name }} }
                      </th>
                      <td class="on-col">
                        <input type="checkbox" class="group-box" [checked]="familyOn === 'on'" [indeterminate]="familyOn === 'some'" [disabled]="saving()"
                               [attr.aria-label]="'Trade ' + f.name" (change)="setFamilyOn(o, f.id, $any($event.target).checked)" />
                      </td>
                      @for (c of columnsOf(o); track c.key) {
                        <ng-container *ngTemplateOutlet="cell; context: { scope: f.id, c: c, name: f.name }" />
                      }
                    </tr>
                    @for (sub of folded().has(f.id) ? [] : f.subs; track sub.id) {
                      <tr class="sub" [class.off]="familyOn === 'off' && !f.btc">
                        <th scope="row" class="inst sub-name">{{ sub.name }}</th>
                        <td class="on-col">
                          <input type="checkbox" [checked]="subOn(o, f, sub.id)" [disabled]="saving() || (!f.btc && familyOn === 'off')"
                                 [attr.aria-label]="'Trade ' + f.name + ' · ' + sub.name" (change)="setSubOn(o, f, sub.id, $any($event.target).checked)" />
                        </td>
                        @for (c of columnsOf(o); track c.key) {
                          <ng-container *ngTemplateOutlet="cell; context: { scope: sub.id, c: c, name: f.name + ' · ' + sub.name }" />
                        }
                      </tr>
                    }
                  }
                </tbody>
              </table>
            </div>
            <ng-template #cell let-scope="scope" let-c="c" let-name="name">
              @let own = groupValue(o, scope, c.key);
              <td [class.set]="own !== undefined" [class.cell-changed]="cellChanged(scope, c.key)">
                @if (c.key === 'market_hedge') {
                  <select [value]="own === undefined ? '' : own ? 'on' : 'off'" [disabled]="saving()" [attr.aria-label]="c.label + ', ' + name"
                          (change)="editGroup(scope, c.key, $any($event.target).value)">
                    <option value="" [selected]="own === undefined">{{ inherited(o, scope, c.key) }}</option>
                    <option value="on" [selected]="own === true">On</option><option value="off" [selected]="own === false">Off</option>
                  </select>
                } @else {
                  <input type="text" inputmode="decimal" class="num" [value]="typed(scope, c.key, own) ?? (own === undefined ? '' : own === null ? 'off' : own)"
                         [placeholder]="inherited(o, scope, c.key)" [disabled]="saving()" [attr.aria-label]="c.label + ', ' + name"
                         (input)="editGroup(scope, c.key, $any($event.target).value)" />
                }
              </td>
            </ng-template>
            <details class="help">
              <summary>What each setting does</summary>
              <dl>
                @for (c of columnsOf(o); track c.key) {
                  <dt>{{ c.label }}{{ c.unit ? ' (' + c.unit.trim() + ')' : '' }}</dt><dd>{{ c.title }}</dd>
                }
              </dl>
            </details>
          </section>

          <div class="actions">
            <button type="submit" class="primary" [disabled]="!dirty() || saving()">{{ saving() ? 'Saving…' : 'Submit' }}</button>
            <button type="button" [disabled]="!dirty() || saving()" (click)="discard()">Discard changes</button>
            <span class="muted">{{ dirty() ? changedCount() + ' unsaved change' + (changedCount() === 1 ? '' : 's') : 'No unsaved changes.' }}</span>
            @if (error()) { <span class="error" role="alert">{{ error() }}</span> }
          </div>
        </form>

        @if (o.order_type === 'rest' && resting(); as r) {
          <section class="setting" aria-label="Resting orders">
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
          </section>
        }
        <p class="muted">{{ live() ? 'Live mode: paper latency is set in paper mode.' : 'Paper mode: the live cushion is set in live mode.' }}</p>
      } @else {
        <p class="muted">Loading the settings…</p>
      }
    </div>
  `,
  styles: `
    .settings-tab { display: grid; gap: 1rem; padding: 0.5rem 0; }
    .grid-wrap { display: grid; gap: 0.4rem; }
    .grid-wrap h3 { margin: 0.4rem 0 0; font-size: 0.95rem; }
    .grid-scroll { overflow: auto; max-height: calc(100vh - 4rem); border: 1px solid var(--line); border-radius: 6px; }
    table.grid { border-collapse: separate; border-spacing: 0; font-size: 0.78rem; font-variant-numeric: tabular-nums; }
    table.grid th, table.grid td { padding: 0.25rem 0.35rem; border-bottom: 1px solid var(--line); border-right: 1px solid var(--line); white-space: nowrap; text-align: center; background: var(--bg); }
    table.grid thead th { position: sticky; z-index: 2; background: var(--surface); color: var(--muted); font-weight: 600; font-size: 0.72rem; }
    /* the headers stay at the top of the box, and of the window when the page has scrolled past the box's top (--page-shift) */
    table.grid thead tr.sections th { top: var(--page-shift, 0px); }
    table.grid thead tr:not(.sections) th { top: calc(var(--page-shift, 0px) + var(--sec-h, 1.7rem)); }
    table.grid thead th.sec { color: var(--text); text-align: center; }
    table.grid .inst { position: sticky; left: 0; z-index: 1; text-align: left; min-width: 9rem; font-weight: 600; }
    table.grid thead .inst { z-index: 3; }
    table.grid .on-col { width: 4rem; }
    table.grid th.col { max-width: 6rem; white-space: normal; line-height: 1.2; cursor: help; }
    table.grid .unit { color: var(--muted); font-weight: 400; margin-left: 0.15rem; }
    table.grid tr.all > * { background: color-mix(in srgb, var(--accent) 8%, var(--bg)); font-weight: 600; }
    .fold { border: 0; background: none; padding: 0 0.3rem 0 0; cursor: pointer; color: var(--muted); font: inherit; vertical-align: baseline; }
    .fold::before { content: '▾'; display: inline-block; transition: transform 0.15s; }
    .fold.folded::before { transform: rotate(-90deg); }
    .fold-all { margin-left: 0.5rem; font-size: 0.75rem; font-weight: 400; white-space: nowrap; }
    table.grid th.inst details.kinds { display: inline-block; }
    table.grid tr.family > * { background: color-mix(in srgb, var(--muted) 28%, var(--bg)); }
    table.grid tr.sub .sub-name { font-weight: 400; padding-left: 1.4rem; }
    table.grid tr.sub.off > * { opacity: 0.5; }
    table.grid .num { width: 3.6rem; padding: 0.1rem 0.25rem; text-align: right; }
    table.grid select { font: inherit; font-size: 0.75rem; max-width: 5rem; }
    table.grid td.set .num, table.grid td.set select { border-color: var(--accent); font-weight: 600; }
    table.grid td.cell-changed { background: color-mix(in srgb, var(--accent) 18%, var(--bg)); }
    table.grid .kinds-menu { left: 0; transform: none; }
    table.grid .kinds { position: relative; }
    .kinds.changed summary { color: var(--accent); }
    details.help summary { cursor: pointer; font-size: 0.8rem; color: var(--muted); }
    details.help dl { display: grid; grid-template-columns: max-content 1fr; gap: 0.2rem 0.8rem; font-size: 0.78rem; margin: 0.4rem 0; }
    details.help dt { font-weight: 600; }
    details.help dd { margin: 0; color: var(--muted); }
    .group-col { width: 5.5rem; }
    table.settings th.group { font-size: 0.72rem; text-align: center; position: relative; }
    table.settings th.group.changed summary { color: var(--accent); }
    .kinds summary { cursor: pointer; list-style: none; display: inline-flex; align-items: center; gap: 0.2rem; }
    .kinds summary::-webkit-details-marker { display: none; }
    .kinds summary::after { content: '▾'; color: var(--muted); }
    .kinds .off-count { font-size: 0.65rem; color: var(--warn); font-weight: 600; }
    .kinds-menu { position: absolute; z-index: 5; top: 100%; left: 50%; transform: translateX(-50%); min-width: 11rem;
                  display: grid; gap: 0.2rem; padding: 0.5rem 0.6rem; text-align: left; font-weight: 400; font-size: 0.78rem;
                  background: var(--surface); border: 1px solid var(--outline); border-radius: 6px; white-space: nowrap; }
    .kinds-menu label { display: flex; align-items: center; gap: 0.35rem; cursor: pointer; }
    .kinds-menu .small { white-space: normal; font-size: 0.7rem; }
    table.settings td.group { text-align: center; padding: 0.3rem 0.25rem; }
    table.settings td.group .num { width: 4.2rem; }
    table.settings td.group select { font: inherit; font-size: 0.75rem; max-width: 5.2rem; }
    table.settings td.group.set .num, table.settings td.group.set select { border-color: var(--accent); font-weight: 600; }
    table.settings { width: 100%; border-collapse: collapse; font-size: 0.85rem; border: 1px solid var(--line); }
    table.settings th, table.settings td { padding: 0.4rem 0.6rem; border-bottom: 1px solid var(--line); text-align: left; vertical-align: middle; line-height: 1.4; }
    table.settings thead th { color: var(--muted); font-weight: 600; font-size: 0.78rem; background: var(--surface); }
    table.settings th[scope='row'] { font-weight: 500; white-space: nowrap; }
    table.settings tr.section th { padding-top: 0.8rem; font-size: 0.95rem; font-weight: 700; background: var(--bg); }
    table.settings tr.changed > th, table.settings tr.changed > td { background: color-mix(in srgb, var(--accent) 10%, transparent); }
    table.settings td.muted, table.settings td .muted { font-size: 0.78rem; }
    .label-col { width: 14rem; }
    .value-col { width: 10rem; }
    td { white-space: normal; }
    section.groups { display: grid; gap: 0.3rem; margin-bottom: 0.8rem; padding: 0.5rem 0.6rem; border: 1px solid var(--line); border-radius: 6px; }
    section.groups.changed { border-color: var(--accent); }
    section.groups h3 { margin: 0; font-size: 0.85rem; }
    .choices { display: flex; flex-wrap: wrap; gap: 0.4rem 0.6rem; margin-bottom: 0.3rem; }
    .num { width: 5rem; padding: 0.15rem 0.35rem; font: inherit; }
    .switch { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.2rem 0.7rem; border: 1px solid var(--line); border-radius: 999px; font-weight: 600; }
    .switch.on { border-color: var(--accent); color: var(--accent); }
    .choice { display: inline-flex; align-items: center; gap: 0.4rem; padding: 0.2rem 0.7rem; border: 1px solid var(--line); border-radius: 999px; }
    .choice.on { border-color: var(--accent); color: var(--accent); font-weight: 600; }
    .actions { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; margin-top: 0.75rem; position: sticky; bottom: 0; padding: 0.5rem 0; background: var(--bg); }
    .actions button { padding: 0.3rem 1rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; cursor: pointer; }
    .actions button.primary { border-color: var(--accent); background: var(--accent); color: #fff; font-weight: 600; }
    .actions button:disabled { opacity: 0.5; cursor: default; }
    .setting { border: 1px solid var(--line); border-radius: 8px; padding: 0.9rem 1rem; }
    p { margin: 0 0 0.7rem; font-size: 0.85rem; line-height: 1.45; }
    .resting { border-collapse: collapse; font-size: 0.8rem; margin: 0.3rem 0 0.5rem; }
    .resting th, .resting td { text-align: left; padding: 0.15rem 0.8rem 0.15rem 0; }
    .resting th { color: var(--muted); font-weight: 500; }
    .error { color: var(--down); }
  `,
  host: { '(window:scroll)': 'followPage()', '(window:resize)': 'followPage()' },
})
export class SettingsView {
  private readonly gridScroll = viewChild<ElementRef<HTMLElement>>('gridScroll');
  /** How far the page has scrolled past the grid's top: its header rows are moved down that much, to stay in view. */
  protected readonly pageShift = signal(0);
  /** The header's first row's height, which the second row sits under (measured: it wraps on narrow screens). */
  protected readonly sectionHeight = signal<string | null>(null);

  /** Keep the grid's column headers at the top of the window as the page scrolls. (Sticky alone keeps
   * them at the top of the grid's own scroll box, which the page scrolls away: the box scrolls sideways,
   * so it can't leave its headers to the page.) */
  protected followPage(): void {
    const box = this.gridScroll()?.nativeElement;
    if (!box) {
      return;
    }
    const rect = box.getBoundingClientRect();
    const head = box.querySelector('thead')?.getBoundingClientRect().height ?? 0;
    const top = coveredTop(box, rect.left + Math.min(rect.width, window.innerWidth - rect.left) / 2);
    this.pageShift.set(Math.round(Math.max(0, Math.min(top - rect.top, rect.height - head * 2))));
    const first = box.querySelector('thead tr.sections')?.getBoundingClientRect().height;
    if (first) {
      this.sectionHeight.set(`${Math.round(first)}px`);
    }
  }

  readonly options = input<TradingOptions | null>(null);
  /** Live mode shows the live cushion; paper mode, the paper latency. */
  readonly live = input(false);
  /** The auto trader's resting orders, shown with their settings. */
  readonly resting = input<RestingState | null>(null);
  /** A backtest's suggestion (the Backtest tab's Apply): its values put in the grid as unsaved changes, once each. */
  readonly suggestion = input<{ values: Record<string, Record<string, number | null>>; at: number } | null>(null);
  private suggested = 0;
  /** The suggestion is in the grid (so it isn't put there again when the tab is opened again). */
  readonly suggestionUsed = output<void>();
  /** The groups whose leagues (Bitcoin: kinds) are folded away, kept on this computer. */
  protected readonly folded = signal<Set<string>>(new Set(readFolded()));

  /** Every group with leagues (Bitcoin: kinds) folded away. */
  protected readonly allFolded = computed(() => this.families.every((f) => !f.subs.length || this.folded().has(f.id)));

  protected fold(id: string): void {
    const next = new Set(this.folded());
    if (!next.delete(id)) {
      next.add(id);
    }
    this.saveFolded(next);
  }

  /** Fold every group's leagues away (or show them all). */
  protected foldAll(fold: boolean): void {
    this.saveFolded(new Set(fold ? this.families.filter((f) => f.subs.length).map((f) => f.id) : []));
  }

  private saveFolded(next: Set<string>): void {
    this.folded.set(next);
    try {
      localStorage.setItem(FOLDED_KEY, JSON.stringify([...next]));
    } catch { /* storage off: folds last until reload */ }
  }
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

  /** A group's kinds of market, [key, name] (none for a group with one kind, like Bitcoin's). */
  protected typesOf(o: TradingOptions, group: string): [string, string][] {
    return o.market_types?.[group] ?? [];
  }

  protected typeOn(o: TradingOptions, group: string, key: string): boolean {
    return !(o.off_types?.[group] ?? []).includes(key);
  }

  protected offCount(o: TradingOptions, group: string): number {
    const known = new Set(this.typesOf(o, group).map((k) => k[0]));
    return (o.off_types?.[group] ?? []).filter((k) => known.has(k)).length;
  }

  /** Switch one kind of market in a group on or off (saved with the rest). */
  protected setType(o: TradingOptions, group: string, key: string, on: boolean): void {
    const all = { ...(o.off_types ?? {}) };
    const off = new Set(all[group] ?? []);
    if (on) off.delete(key);
    else off.add(key);
    const ordered = this.typesOf(o, group).map((k) => k[0]).filter((k) => off.has(k));
    if (ordered.length) all[group] = ordered;
    else delete all[group];
    this.edit({ off_types: all });
  }

  /** Whether a group's kinds of market differ from what's saved. */
  protected typesChanged(group: string): boolean {
    if (!this.isChanged('off_types')) return false;
    const saved = this.options()?.off_types?.[group] ?? [];
    const now = this.shown()?.off_types?.[group] ?? [];
    return saved.join() !== now.join();
  }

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
  /** Changes made in the table and not submitted yet. */
  protected readonly edits = signal<Partial<TradingOptions>>({});
  /** The settings as the table shows them: the server's, with the unsaved changes on top. */
  protected readonly shown = computed(() => {
    const o = this.options();
    return o ? { ...o, ...this.edits() } : null;
  });
  /** The settings changed from the server's. */
  private readonly changedKeys = computed(() => {
    const o = this.options();
    const edits = this.edits();
    return !o ? [] : (Object.keys(edits) as (keyof TradingOptions)[]).filter((k) => JSON.stringify(edits[k] ?? null) !== JSON.stringify(o[k] ?? null));
  });
  protected readonly dirty = computed(() => this.changedKeys().length > 0);
  protected readonly changedCount = computed(() => this.changedKeys().length);

  protected isChanged(key: keyof TradingOptions): boolean {
    return this.changedKeys().includes(key);
  }

  protected edit(change: Partial<TradingOptions>): void {
    this.error.set('');
    this.edits.set({ ...this.edits(), ...change });
  }

  /** A number box that must have a value: its number (NaN while empty: Submit asks for one). */
  protected need(box: HTMLInputElement): number {
    return box.value === '' ? NaN : +box.value;
  }

  /** A number box that may be empty (off, no cap or the default): null when empty. */
  protected optional(box: HTMLInputElement): number | null {
    return box.value === '' ? null : +box.value;
  }

  /** The grid's grey rows (each instrument group; Bitcoin's three under one) and their subgroups. */
  protected readonly families: Family[] = [
    ...INSTRUMENT_GROUPS.filter((g) => !g.id.startsWith('btc_')).map((g) => ({ id: g.id, name: g.short, btc: false, subs: [] as { id: string; name: string }[] })),
    { id: 'btc', name: 'BTC', btc: true, subs: [{ id: 'btc_daily', name: 'Daily (5PM ET)' }, { id: 'btc_hourly', name: 'Hourly' }, { id: 'btc_15m', name: '15 minute' }] },
  ];

  constructor() {
    effect(() => {
      const s = this.suggestion();
      if (!s || s.at === this.suggested || !this.options()) {
        return;
      }
      this.suggested = s.at;
      untracked(() => {
        for (const [scope, values] of Object.entries(s.values)) {
          for (const [key, value] of Object.entries(values)) {
            this.editGroup(scope, key as GroupKey, value === null ? 'off' : String(value));
            // a league's own value would hide the group's: the backtest found the group's best for its leagues
            // without their own (unless it suggests a league's own), so theirs are cleared to follow it
            for (const sub of this.families.find((f) => f.id === scope)?.subs ?? []) {
              if (!(key in (s.values[sub.id] ?? {})) && this.groupValue(this.shown()!, sub.id, key as GroupKey) !== undefined) {
                this.editGroup(sub.id, key as GroupKey, '');
              }
            }
          }
        }
        this.suggestionUsed.emit();
      });
    });
    // the leagues come with the settings (the server's auto_trader.SUBGROUPS)
    effect(() => {
      const subs = this.options()?.subgroups ?? {};
      for (const f of this.families) {
        if (!f.btc) {
          f.subs = (subs[f.id] ?? []).map(([id, name]) => ({ id, name }));
        }
      }
    });
  }

  /** The grid's columns: the settings each row can have its own value for, by section (those for the order type chosen). */
  protected columnsOf(o: TradingOptions): GridColumn[] {
    return GRID_COLUMNS.filter((c) => !c.only || c.only === (o.order_type === 'rest' ? 'rest' : 'ioc'));
  }

  protected sectionsOf(o: TradingOptions): { name: string; columns: GridColumn[] }[] {
    const sections: { name: string; columns: GridColumn[] }[] = [];
    for (const c of this.columnsOf(o)) {
      const last = sections[sections.length - 1];
      if (last?.name === c.section) {
        last.columns.push(c);
      } else {
        sections.push({ name: c.section, columns: [c] });
      }
    }
    return sections;
  }

  /** A setting's value for every group, as its box shows it. */
  protected baseText(o: TradingOptions, key: GroupKey): string {
    const value = (o as unknown as Record<string, unknown>)[key];
    return value == null ? '' : String(value);
  }

  /** Set the value for all groups: a number, or (empty or "off") off where a setting can be. */
  protected editBase(key: GroupKey, text: string): void {
    this.drafts.set({ ...this.drafts(), [`*|${key}`]: text });
    const t = text.trim().toLowerCase();
    const value = t === '' || t === 'off' ? (this.nullable(key) ? null : NaN) : Number(t);
    this.edit({ [key]: value } as Partial<TradingOptions>);
  }

  /** What was typed in each number box (scope|key), so a box being typed in shows the typing, not what it
   * comes to so far: "o" on the way to "off" isn't a number yet, and the box would show NaN. */
  private readonly drafts = signal<Record<string, string>>({});

  /** The text typed in a box, while it still comes to the value the box holds (else, after Discard or
   * Apply from the Backtest tab, null: the value's own text). */
  protected typed(scope: string, key: GroupKey, value: unknown): string | null {
    const text = this.drafts()[`${scope}|${key}`];
    if (text === undefined) {
      return null;
    }
    const t = text.trim().toLowerCase();
    const meant = scope === '*'
      ? (t === '' || t === 'off' ? (this.nullable(key) ? null : NaN) : Number(t))
      : (t === '' ? undefined : t === 'off' ? (this.nullable(key) ? null : NaN) : Number(t));
    return Object.is(meant, value) ? text : null;
  }

  /** A setting's value for every group, as held (for typed). */
  protected baseValue(o: TradingOptions, key: GroupKey): unknown {
    return (o as unknown as Record<string, unknown>)[key];
  }

  /** What a row's empty box stands for: the nearest row above's own value (its subgroup's group, Bitcoin's family), or all groups'. */
  protected inherited(o: TradingOptions, scope: string, key: GroupKey): string {
    for (const above of this.chainAbove(scope)) {
      const own = this.groupValue(o, above, key);
      if (own !== undefined) {
        return key === 'market_hedge' ? (own ? 'On' : 'Off') : own === null ? 'off' : String(own);
      }
    }
    if (key === 'market_hedge') {
      return o.market_hedge ? 'On' : 'Off';
    }
    return this.allValue(o, key);
  }

  private chainAbove(scope: string): string[] {
    const family = this.families.find((f) => f.subs.some((s) => s.id === scope));
    return family ? [family.id] : [];
  }

  /** Whether a family is on: every one of its groups ('on'), some (Bitcoin's), or none. */
  protected familyOnState(o: TradingOptions, id: string): 'on' | 'some' | 'off' {
    if (id !== 'btc') {
      return this.groupOn(o, id) ? 'on' : 'off';
    }
    const on = ['btc_daily', 'btc_hourly', 'btc_15m'].filter((g) => this.groupOn(o, g)).length;
    return on === 3 ? 'on' : on ? 'some' : 'off';
  }

  protected setFamilyOn(o: TradingOptions, id: string, on: boolean): void {
    const ids = id === 'btc' ? ['btc_daily', 'btc_hourly', 'btc_15m'] : [id];
    this.edit({ instrument_groups: INSTRUMENT_GROUPS.map((g) => g.id).filter((g) => (ids.includes(g) ? on : this.groupOn(o, g))) });
  }

  protected subOn(o: TradingOptions, f: Family, id: string): boolean {
    return f.btc ? this.groupOn(o, id) : !(o.off_subgroups ?? []).includes(id);
  }

  protected setSubOn(o: TradingOptions, f: Family, id: string, on: boolean): void {
    if (f.btc) {
      this.edit({ instrument_groups: this.toggled(o, id, on) });
      return;
    }
    const off = new Set(o.off_subgroups ?? []);
    if (on) off.delete(id);
    else off.add(id);
    const order = this.families.flatMap((x) => x.subs.map((s) => s.id));
    this.edit({ off_subgroups: order.filter((s) => off.has(s)) });
  }

  protected anyOn(o: TradingOptions): boolean {
    return !o.instrument_groups || o.instrument_groups.length > 0;
  }

  /** Whether a row's own value for a setting differs from what's saved. */
  protected cellChanged(scope: string, key: GroupKey): boolean {
    if (!this.isChanged('group_options')) {
      return false;
    }
    const saved = (this.options()?.group_options?.[scope] as Record<string, unknown> | undefined)?.[key];
    const now = (this.shown()?.group_options?.[scope] as Record<string, unknown> | undefined)?.[key];
    return JSON.stringify(saved ?? 'none') !== JSON.stringify(now ?? 'none');
  }

  /** A group's own value for a setting (undefined: none, so the value for all groups; null: off). */
  protected groupValue(o: TradingOptions, group: string, key: GroupKey): number | boolean | null | undefined {
    const values = o.group_options?.[group] as Record<string, number | boolean | null> | undefined;
    return values && key in values ? values[key] : undefined;
  }

  /** The value for all groups, as a group's empty box shows it. */
  protected allValue(o: TradingOptions, key: GroupKey): string {
    const value = (o as unknown as Record<string, unknown>)[key];
    return value == null ? 'off' : String(value);
  }

  protected nullable(key: GroupKey): boolean {
    return NULLABLE.includes(key);
  }

  /** Set (or, empty, clear) a group's own value for a setting: a number, 'off' where a setting can be off, or on/off for the market hedge. */
  protected editGroup(group: string, key: GroupKey, text: string): void {
    this.drafts.set({ ...this.drafts(), [`${group}|${key}`]: text });
    const all = { ...(this.shown()?.group_options ?? {}) };
    const values: Record<string, number | boolean | null> = { ...(all[group] ?? {}) } as Record<string, number | boolean | null>;
    const t = text.trim().toLowerCase();
    if (t === '') {
      delete values[key];
    } else if (key === 'market_hedge') {
      values[key] = t === 'on';
    } else if (t === 'off' && this.nullable(key)) {
      values[key] = null;
    } else {
      values[key] = t === 'off' ? NaN : Number(t); // NaN: Submit asks for a number
    }
    if (Object.keys(values).length) {
      all[group] = values;
    } else {
      delete all[group];
    }
    this.edit({ group_options: all });
  }

  /** Whether a setting's per-group values have unsaved changes. */
  protected groupChanged(key: GroupKey | string): boolean {
    if (!this.isChanged('group_options')) {
      return false;
    }
    const saved = this.options()?.group_options ?? {};
    const now = this.shown()?.group_options ?? {};
    return INSTRUMENT_GROUPS.some((g) => JSON.stringify((saved[g.id] as Record<string, unknown> | undefined)?.[key] ?? 'none')
      !== JSON.stringify((now[g.id] as Record<string, unknown> | undefined)?.[key] ?? 'none'));
  }

  protected discard(): void {
    this.edits.set({});
    this.error.set('');
  }

  /** Save every change in the table at once (the rest as they are). */
  protected async submit(): Promise<void> {
    const current = this.options();
    if (!current || !this.dirty()) {
      return;
    }
    const own = Object.values(this.edits().group_options ?? {}).flatMap((values) => Object.values(values));
    if ([...Object.values(this.edits()), ...own].some((v) => typeof v === 'number' && Number.isNaN(v))) {
      this.error.set('A box is empty: fill it in, or discard the changes');
      return;
    }
    const next: TradingOptions = { ...current, ...this.edits() };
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
          hedge_step_cents: next.hedge_step_cents ?? 2, group_options: next.group_options ?? {},
          min_bid_cents: next.min_bid_cents ?? null, max_ask_cents: next.max_ask_cents ?? null,
          skip_mid_from_cents: next.skip_mid_from_cents ?? null, skip_mid_to_cents: next.skip_mid_to_cents ?? null,
          skip_mid2_from_cents: next.skip_mid2_from_cents ?? null, skip_mid2_to_cents: next.skip_mid2_to_cents ?? null,
          off_types: next.off_types ?? {}, quantity: next.quantity ?? null, edge_cents: next.edge_cents ?? null,
          rest_min_depth: next.rest_min_depth ?? null, fast_pause_seconds: next.fast_pause_seconds ?? 0,
          off_subgroups: next.off_subgroups ?? [],
          ...Object.fromEntries(DYNAMIC_KEYS.map((k) => [k, next[k] ?? null])),
        }),
      });
      if (response.ok) {
        this.changed.emit(await response.json());
        this.edits.set({});
        return;
      }
      const body = await response.json().catch(() => ({}));
      this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't save the settings (HTTP ${response.status})`);
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.saving.set(false);
    }
  }
}
