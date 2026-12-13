import { NgTemplateOutlet } from '@angular/common';
import { Component, computed, input, output, signal } from '@angular/core';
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
  | 'quantity' | 'edge_cents' | 'rest_min_depth';
/** Those that can be off (null). */
const NULLABLE: string[] = ['rest_hold_cents', 'rest_min_depth', 'market_hedge_cents', 'fast_move_cents', 'max_past_cents', 'min_bid_cents', 'max_ask_cents',
  'skip_mid_from_cents', 'skip_mid_to_cents', 'skip_mid2_from_cents', 'skip_mid2_to_cents'];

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

@Component({
  selector: 'app-settings-view',
  imports: [NgTemplateOutlet],
  template: `
    <div class="settings-tab">
      @if (shown(); as o) {
        <form (submit)="$event.preventDefault(); submit()">
          <section class="groups" aria-labelledby="groups-title" [class.changed]="isChanged('instrument_groups') || groupChanged('instrument_groups')">
            <h3 id="groups-title">Active instrument groups</h3>
            <div class="choices" role="group" aria-labelledby="groups-title">
              @for (g of groups; track g.id) {
                @let on = groupOn(o, g.id);
                <label class="choice" [class.on]="on">
                  <input #groupBox class="group-box" type="checkbox" [checked]="on" [disabled]="saving()" (change)="edit({ instrument_groups: toggled(o, g.id, groupBox.checked) })" />
                  {{ g.name }}
                </label>
              }
            </div>
            <span class="muted">The auto trader trades only markets in the groups ticked (its resting orders too), every market of their games: winner, spreads, totals and player props (pick which kinds with the dropdown on a group's name in the table). Unticking a group pulls its resting orders.</span>
            @if (o.instrument_groups && o.instrument_groups.length === 0) {
              <span class="error">No group is on: the auto trader has no markets to trade.</span>
            }
          </section>
          <table class="settings">
            <colgroup><col class="label-col" /><col class="value-col" />@for (g of groups; track g.id) {<col class="group-col" />}<col /></colgroup>
            <thead><tr><th scope="col">Setting</th><th scope="col" title="The value for every group that has none of its own">All groups</th>
              @for (g of groups; track g.id) {
                @let kinds = typesOf(o, g.id);
                <th scope="col" class="group" [class.changed]="typesChanged(g.id)" [title]="g.name + ': its own value (empty: the value for all groups)'">
                  @if (kinds.length > 1) {
                    @let off = offCount(o, g.id);
                    <details class="kinds">
                      <summary [attr.aria-label]="'Kinds of market ' + g.name + ' trades' + (off ? ': ' + off + ' off' : '')">{{ g.short }}@if (off) {<span class="off-count">{{ kinds.length - off }}/{{ kinds.length }}</span>}</summary>
                      <div class="kinds-menu" role="group" [attr.aria-label]="'Kinds of market ' + g.name + ' trades'">
                        @for (k of kinds; track k[0]) {
                          <label><input #kindBox type="checkbox" [checked]="typeOn(o, g.id, k[0])" [disabled]="saving()"
                                        (change)="setType(o, g.id, k[0], kindBox.checked)" /> {{ k[1] }}</label>
                        }
                        <span class="muted small">Unticked kinds aren't traded (their resting orders are pulled). Save to apply.</span>
                      </div>
                    </details>
                  } @else { {{ g.short }} }
                </th>
              }
              <th scope="col">What it does</th></tr></thead>

            <ng-template #perGroup let-key="key" let-label="label">
              @for (g of groups; track g.id) {
                @let own = groupValue(o, g.id, key);
                <td class="group" [class.set]="own !== undefined">
                  @if (key === 'market_hedge') {
                    <select [value]="own === undefined ? '' : own ? 'on' : 'off'" [disabled]="saving()" [attr.aria-label]="label + ', ' + g.short"
                      (change)="editGroup(g.id, key, $any($event.target).value)">
                      <option value="">{{ o.market_hedge ? 'On' : 'Off' }} (all)</option><option value="on">On</option><option value="off">Off</option>
                    </select>
                  } @else {
                    <input type="text" inputmode="decimal" class="num" [value]="own === undefined ? '' : own === null ? 'off' : own"
                      [placeholder]="allValue(o, key)" [disabled]="saving()" [attr.aria-label]="label + ', ' + g.short"
                      [title]="nullable(key) ? 'Empty: the value for all groups. A number, or off.' : 'Empty: the value for all groups.'"
                      (input)="editGroup(g.id, key, $any($event.target).value)" />
                  }
                </td>
              }
            </ng-template>


            <tbody aria-labelledby="size-title">
              <tr class="section"><th [attr.colspan]="cols" id="size-title">Size</th></tr>
              <tr [class.changed]="isChanged('quantity') || groupChanged('quantity')">
                <th scope="row"><label for="s-qty">Quantity</label></th>
                <td><input id="s-qty" #qtyBox type="number" class="num" min="0" step="1" [value]="o.quantity ?? 0" [disabled]="saving()" (input)="edit({ quantity: need(qtyBox) })" /></td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'quantity', label: 'Quantity' }" />
                <td class="muted">Contracts a trade (a resting order's size). 0: that group isn't traded.</td>
              </tr>
              @if (o.order_type !== 'rest') {
                <tr [class.changed]="isChanged('edge_cents') || groupChanged('edge_cents')">
                  <th scope="row"><label for="s-ioc-edge">Edge</label></th>
                  <td><input id="s-ioc-edge" #iocEdgeBox type="number" class="num" min="0" max="50" step="0.5" [value]="o.edge_cents ?? 1" [disabled]="saving()" (input)="edit({ edge_cents: need(iocEdgeBox) })" /> ¢</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'edge_cents', label: 'Edge' }" />
                  <td class="muted">Wanted past the adjusted breakeven before both legs go.</td>
                </tr>
              }
            </tbody>

            <tbody aria-labelledby="order-type-title">
              <tr class="section"><th [attr.colspan]="cols" id="order-type-title">Auto trader’s order type</th></tr>
              <tr [class.changed]="isChanged('order_type') || groupChanged('order_type')">
                <th scope="row">Order type</th>
                <td [attr.colspan]="cols - 1">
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
                <tr [class.changed]="isChanged('rest_edge_cents') || groupChanged('rest_edge_cents')">
                  <th scope="row"><label for="s-edge">Edge</label></th>
                  <td><input id="s-edge" #edgeBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.rest_edge_cents ?? 3" [disabled]="saving()" (input)="edit({ rest_edge_cents: need(edgeBox) })" /> ¢</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'rest_edge_cents', label: 'Edge' }" />
                <td class="muted">Beyond Kalshi’s taker fee.</td>
                </tr>
                <tr [class.changed]="isChanged('worst_hedge_cents') || groupChanged('worst_hedge_cents')">
                  <th scope="row"><label for="s-worst">Worst hedge</label></th>
                  <td><input id="s-worst" #worstBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.worst_hedge_cents ?? 2" [disabled]="saving()" (input)="edit({ worst_hedge_cents: need(worstBox) })" /> ¢</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'worst_hedge_cents', label: 'Worst hedge' }" />
                <td class="muted">How far past Kalshi’s price the first hedge try may fill.</td>
                </tr>
                <tr [class.changed]="isChanged('hedge_step_cents') || groupChanged('hedge_step_cents')">
                  <th scope="row"><label for="s-step">Hedge step</label></th>
                  <td><input id="s-step" #stepBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.hedge_step_cents ?? 2" [disabled]="saving()" aria-label="Each hedge try after the first, this many cents worse" (input)="edit({ hedge_step_cents: need(stepBox) })" /> ¢</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'hedge_step_cents', label: 'Hedge step' }" />
                <td class="muted">Each try after the first, this much worse. Tries: {{ hedgeTries(o) }}{{ o.market_hedge ? ', then at market' : '' }}.</td>
                </tr>
                <tr [class.changed]="isChanged('unhedged_cap') || groupChanged('unhedged_cap')">
                  <th scope="row"><label for="s-cap">Most unhedged</label></th>
                  <td><input id="s-cap" #capBox type="number" class="num" min="0" [max]="maxUnhedged" step="1" [value]="o.unhedged_cap ?? 0" [disabled]="saving()" (input)="edit({ unhedged_cap: need(capBox) })" /> contracts</td>
                  <td [attr.colspan]="groups.length + 1" class="muted">Edge {{ o.rest_edge_cents ?? 3 }}¢ beyond Kalshi’s fee; {{ (o.unhedged_cap ?? 0) === 0 ? 'the first unhedged contract stops it' : 'stops past ' + o.unhedged_cap + ' unhedged contracts' }}.</td>
                </tr>
                <tr [class.changed]="isChanged('rest_markets') || groupChanged('rest_markets')">
                  <th scope="row"><label for="s-markets">Markets at once</label></th>
                  <td><input id="s-markets" #marketsBox type="number" class="num" min="1" [max]="maxRestMarkets" step="1" [value]="o.rest_markets ?? 3" [disabled]="saving()" (input)="edit({ rest_markets: need(marketsBox) })" /></td>
                  <td [attr.colspan]="groups.length + 1" class="muted">Markets with resting orders at the same time.</td>
                </tr>
                <tr [class.changed]="isChanged('min_rest_ms') || groupChanged('min_rest_ms')">
                  <th scope="row"><label for="s-rest">Rest at least</label></th>
                  <td><input id="s-rest" #restBox type="number" class="num" min="0" [max]="maxRestMs" step="250" [value]="o.min_rest_ms ?? 2000" [disabled]="saving()" (input)="edit({ min_rest_ms: need(restBox) })" /> ms</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'min_rest_ms', label: 'Rest at least' }" />
                <td class="muted">Before an order is moved to a better price (it is still pulled at once when it stops clearing the edge).</td>
                </tr>
                <tr [class.changed]="isChanged('rest_hold_cents') || groupChanged('rest_hold_cents')">
                  <th scope="row"><label for="s-hold">Hold until Kalshi moves</label></th>
                  <td><input id="s-hold" #holdBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" placeholder="off" [value]="o.rest_hold_cents ?? ''" [disabled]="saving()" aria-label="Hold a resting order until Kalshi moves more than this many cents" (input)="edit({ rest_hold_cents: optional(holdBox) })" /> ¢</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'rest_hold_cents', label: 'Hold until Kalshi moves' }" />
                <td class="muted">
                    @if (o.rest_hold_cents) {
                      An order stays put until Kalshi moves more than {{ o.rest_hold_cents }}¢ from the price it was priced against: it may clear
                      up to {{ o.rest_hold_cents }}¢ less than the edge ({{ holdNote(o) }}), and its hedge may fill up to {{ (o.worst_hedge_cents ?? 2) + o.rest_hold_cents }}¢ past that price.
                    } @else {
                      No hold: each order is moved or pulled as soon as Kalshi’s price changes it.
                    }
                  </td>
                </tr>
                <tr [class.changed]="isChanged('rest_min_depth') || groupChanged('rest_min_depth')">
                  <th scope="row"><label for="s-depth">Least Kalshi depth</label></th>
                  <td><input id="s-depth" #depthBox type="number" class="num" min="0" max="100" step="0.5" placeholder="off" [value]="o.rest_min_depth ?? ''" [disabled]="saving()" (input)="edit({ rest_min_depth: optional(depthBox) })" /> ×</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'rest_min_depth', label: 'Least Kalshi depth' }" />
                  <td class="muted">
                    @if (o.rest_min_depth) {
                      An order is pulled at once when Kalshi has less than {{ o.rest_min_depth }}× its quantity to hedge on, from its best price to the
                      hedge’s worst ({{ (o.worst_hedge_cents ?? 2) + (o.rest_hold_cents ?? 0) }}¢ past it), and rests again once there’s enough for the least rest.
                    } @else {
                      Off: an order only needs its quantity at Kalshi’s best price (and rests through a short gap in it).
                    }
                  </td>
                </tr>
                <tr [class.changed]="isChanged('settle_stop_seconds') || groupChanged('settle_stop_seconds')">
                  <th scope="row"><label for="s-settle">Stop before settlement</label></th>
                  <td><input id="s-settle" #settleBox type="number" class="num" min="0" [max]="maxSettleStop" step="10" [value]="o.settle_stop_seconds ?? 60" [disabled]="saving()" (input)="edit({ settle_stop_seconds: need(settleBox) })" /> s</td>
                  <ng-container *ngTemplateOutlet="perGroup; context: { key: 'settle_stop_seconds', label: 'Stop before settlement' }" />
                <td class="muted">Bitcoin markets: no resting orders this close to settlement.</td>
                </tr>
              }
            </tbody>

            <tbody aria-labelledby="hedge-title">
              <tr class="section"><th [attr.colspan]="cols" id="hedge-title">Market hedge</th></tr>
              <tr [class.changed]="isChanged('market_hedge') || groupChanged('market_hedge')">
                <th scope="row">Market hedge</th>
                <td>
                  <label class="switch" [class.on]="o.market_hedge">
                    <input #hedgeBox type="checkbox" role="switch" [checked]="!!o.market_hedge" [disabled]="saving()" (change)="edit({ market_hedge: hedgeBox.checked })" />
                    {{ o.market_hedge ? 'On' : 'Off' }}
                  </label>
                </td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'market_hedge', label: 'Market hedge' }" />
                <td class="muted">Live: a leg that doesn’t fill right away is sent again as a market order for what’s missing (resting orders’ hedges after their last try). Paper trades are not affected.</td>
              </tr>
              <tr [class.changed]="isChanged('market_hedge_cents') || groupChanged('market_hedge_cents')">
                <th scope="row"><label for="s-hedge-cap">Worst price</label></th>
                <td><input id="s-hedge-cap" #hedgeCapBox type="number" class="num" min="0" [max]="maxHedgeCap" step="0.5" placeholder="no cap" [value]="o.market_hedge_cents ?? ''" [disabled]="saving()" aria-label="Market hedge worst price, cents past the price seen" (input)="edit({ market_hedge_cents: optional(hedgeCapBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'market_hedge_cents', label: 'Worst price' }" />
                <td class="muted">{{ o.market_hedge_cents == null ? 'Empty: no cap (99¢ to buy, 1¢ to sell).' : 'Buys at most ' + o.market_hedge_cents + '¢ above, sells at least ' + o.market_hedge_cents + '¢ below the price seen.' }}</td>
              </tr>
            </tbody>

            @if (!live()) {
              <tbody aria-labelledby="latency-title">
                <tr class="section"><th [attr.colspan]="cols" id="latency-title">Paper latency</th></tr>
                <tr [class.changed]="isChanged('paper_delay_on') || groupChanged('paper_delay_on')">
                  <th scope="row">Paper latency</th>
                  <td>
                    <label class="switch" [class.on]="o.paper_delay_on">
                      <input #latencyBox type="checkbox" role="switch" [checked]="o.paper_delay_on" [disabled]="saving()" (change)="edit({ paper_delay_on: latencyBox.checked })" />
                      {{ o.paper_delay_on ? 'On' : 'Off' }}
                    </label>
                  </td>
                  <td [attr.colspan]="groups.length + 1" class="muted">New paper orders reach the paper book this much later, and fill against the prices then. Live orders are never held back.</td>
                </tr>
                <tr [class.changed]="isChanged('paper_delay_ms') || groupChanged('paper_delay_ms')">
                  <th scope="row"><label for="s-delay">Delay</label></th>
                  <td><input id="s-delay" #msBox type="number" class="num" min="0" [max]="maxLatency" step="50" [value]="o.paper_delay_ms" [disabled]="saving()" (input)="edit({ paper_delay_ms: need(msBox) })" /> ms</td>
                  <td [attr.colspan]="groups.length + 1" class="muted">0 to {{ maxLatency }} ms. Around 100–300 ms is typical from a home connection.</td>
                </tr>
              </tbody>
            } @else {
              <tbody aria-labelledby="cushion-title">
                <tr class="section"><th [attr.colspan]="cols" id="cushion-title">Live cushion</th></tr>
                <tr [class.changed]="isChanged('cushion_cents') || groupChanged('cushion_cents')">
                  <th scope="row"><label for="s-cushion">Cushion</label></th>
                  <td><input id="s-cushion" #cushionBox type="number" class="num" min="0" [max]="maxCushion" step="0.5" [value]="o.cushion_cents ?? ''" [placeholder]="o.cushion_default" [disabled]="saving()" (input)="edit({ cushion_cents: optional(cushionBox) })" /> ¢</td>
                  <td [attr.colspan]="groups.length + 1" class="muted">
                    An IOC leg may fill this much past the price seen. Now {{ o.cushion_cents ?? o.cushion_default }}¢ a leg{{ o.cushion_cents == null ? ' (the default)' : '' }}.
                    0 to {{ maxCushion }}¢; empty for the default ({{ o.cushion_default }}¢).
                  </td>
                </tr>
              </tbody>
            }

            <tbody aria-labelledby="skip-title">
              <tr class="section"><th [attr.colspan]="cols" id="skip-title">Skip risky prices</th></tr>
              <tr [class.changed]="isChanged('fast_move_cents') || groupChanged('fast_move_cents')">
                <th scope="row"><label for="s-fast">Fast market: either platform moved</label></th>
                <td><input id="s-fast" #fastBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.fast_move_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ fast_move_cents: optional(fastBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'fast_move_cents', label: 'Fast market' }" />
                <td class="muted">{{ o.fast_move_cents == null ? 'Off.' : 'Skips (and pulls resting orders) while either price has moved ' + o.fast_move_cents + '¢ or more in the last ' + o.fast_seconds + ' s.' }}</td>
              </tr>
              <tr [class.changed]="isChanged('fast_seconds') || groupChanged('fast_seconds')">
                <th scope="row"><label for="s-seconds">within</label></th>
                <td><input id="s-seconds" #secondsBox type="number" class="num" min="0.5" [max]="maxFastSeconds" step="0.5" [value]="o.fast_seconds" [disabled]="saving()" (input)="edit({ fast_seconds: need(secondsBox) })" /> s</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'fast_seconds', label: 'Fast market window' }" />
                <td class="muted">The fast-market window.</td>
              </tr>
              <tr [class.changed]="isChanged('max_past_cents') || groupChanged('max_past_cents')">
                <th scope="row"><label for="s-past">Most past the threshold</label></th>
                <td><input id="s-past" #pastBox type="number" class="num" min="0" [max]="maxGuard" step="0.5" [value]="o.max_past_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ max_past_cents: optional(pastBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'max_past_cents', label: 'Most past the threshold' }" />
                <td class="muted">{{ o.max_past_cents == null ? 'Off: any edge past the threshold is traded.' : 'Skips a book more than ' + o.max_past_cents + '¢ past the threshold.' }}</td>
              </tr>
            </tbody>

            <tbody aria-labelledby="range-title">
              <tr class="section"><th [attr.colspan]="cols" id="range-title">Which prices it quotes</th></tr>
              <tr [class.changed]="isChanged('min_bid_cents') || groupChanged('min_bid_cents')">
                <th scope="row"><label for="s-min-bid">Lowest bid</label></th>
                <td><input id="s-min-bid" #minBidBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.min_bid_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ min_bid_cents: optional(minBidBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'min_bid_cents', label: 'Lowest bid' }" />
                <td class="muted">{{ o.min_bid_cents == null ? 'Off.' : 'Only markets where both exchanges bid ' + o.min_bid_cents + '¢ or more (no bid: skipped).' }}</td>
              </tr>
              <tr [class.changed]="isChanged('max_ask_cents') || groupChanged('max_ask_cents')">
                <th scope="row"><label for="s-max-ask">Highest ask</label></th>
                <td><input id="s-max-ask" #maxAskBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.max_ask_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ max_ask_cents: optional(maxAskBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'max_ask_cents', label: 'Highest ask' }" />
                <td class="muted">{{ o.max_ask_cents == null ? 'Off.' : 'Only markets where both exchanges ask ' + o.max_ask_cents + '¢ or less (no ask: skipped).' }}</td>
              </tr>
              <tr [class.changed]="isChanged('skip_mid_from_cents') || groupChanged('skip_mid_from_cents')">
                <th scope="row"><label for="s-skip-from">Skip mids from</label></th>
                <td><input id="s-skip-from" #skipFromBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.skip_mid_from_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ skip_mid_from_cents: optional(skipFromBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'skip_mid_from_cents', label: 'Skip mids from' }" />
                <td class="muted" rowspan="2">{{ o.skip_mid_from_cents == null || o.skip_mid_to_cents == null ? 'Off: set both ends to skip a middle band.' : 'Skips markets whose mid (both exchanges averaged) is ' + o.skip_mid_from_cents + '–' + o.skip_mid_to_cents + '¢.' }}</td>
              </tr>
              <tr [class.changed]="isChanged('skip_mid_to_cents') || groupChanged('skip_mid_to_cents')">
                <th scope="row"><label for="s-skip-to">to</label></th>
                <td><input id="s-skip-to" #skipToBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.skip_mid_to_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ skip_mid_to_cents: optional(skipToBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'skip_mid_to_cents', label: 'Skip mids to' }" />
              </tr>
              <tr [class.changed]="isChanged('skip_mid2_from_cents') || groupChanged('skip_mid2_from_cents')">
                <th scope="row"><label for="s-skip2-from">Also skip mids from</label></th>
                <td><input id="s-skip2-from" #skip2FromBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.skip_mid2_from_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ skip_mid2_from_cents: optional(skip2FromBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'skip_mid2_from_cents', label: 'Also skip mids from' }" />
                <td class="muted" rowspan="2">{{ o.skip_mid2_from_cents == null || o.skip_mid2_to_cents == null ? 'Off: a second band to skip.' : 'Also skips mids ' + o.skip_mid2_from_cents + '–' + o.skip_mid2_to_cents + '¢.' }}</td>
              </tr>
              <tr [class.changed]="isChanged('skip_mid2_to_cents') || groupChanged('skip_mid2_to_cents')">
                <th scope="row"><label for="s-skip2-to">to</label></th>
                <td><input id="s-skip2-to" #skip2ToBox type="number" class="num" min="0" max="100" step="0.5" [value]="o.skip_mid2_to_cents ?? ''" placeholder="off" [disabled]="saving()" (input)="edit({ skip_mid2_to_cents: optional(skip2ToBox) })" /> ¢</td>
                <ng-container *ngTemplateOutlet="perGroup; context: { key: 'skip_mid2_to_cents', label: 'Also skip mids to' }" />
              </tr>
            </tbody>
          </table>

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

  /** Columns in the table: the setting, all groups' value, one a group, and what it does. */
  protected readonly cols = 3 + INSTRUMENT_GROUPS.length;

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
          rest_min_depth: next.rest_min_depth ?? null,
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
