import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, effect, inject, input, signal, untracked } from '@angular/core';
import { PaperFill, PaperOrder, PositionMark, TradingStrategy } from '../predictions-page/paper';
import { MarketSnapshot } from '../shared/markets/market-stream';
import {
  busiestMinutes, byFillPrice, fillGroups, polymarketPrice, byWait, cumulative, byMid, dailyPnl, dayKey, execution, fillMid, inDays, midAdvice, rollingAverage, presetDays, Execution, fillByDistance, fillRate, groupBy, smallFills, hedgeOutcomes, hedges, histogram, legsByPlatform, Markout, MARKOUT_MINUTES, markouts,
  markoutSummary, netByMarket, summarize, pnlByGroup, cumulativeByGroup,
} from './analytics-stats';
import { markFill, PricePoint } from './trading-stats';
import { LegendItem, Trend, XYChart, XYPoint } from './xy-chart';
import { LossCauses } from './loss-causes';
import { groupName, INSTRUMENT_GROUPS } from './settings-view';
import { GroupPicker, picked } from './group-picker';
import { SettingsPerformance } from './settings-performance';
import { bySetting, lossCauses, worseValues } from './settings-stats';

const WIN = '#2a78d6';
const LOSS = '#e34948';
const KALSHI = '#2a78d6';
const POLYMARKET = '#c27c0e';
/** Each instrument group's colour, in a fixed order (a group keeps its colour whichever groups have fills);
 * 'none' (group not known) is grey. */
const GROUP_COLORS: Record<string, string> = {
  football: '#257de0', basketball: '#f47230', hockey: '#00b894', tennis: '#f2a600', soccer: '#ee7fac',
  btc_daily: '#008a17', btc_hourly: '#6a4ce2', btc_15m: '#ec4647', none: '#8a8a8a',
};
/** A hedge leg slower than this (ms) is listed as slow. */
const SLOW_MS = 1000;


/**
 * Execution analytics for the trading screen's fills (paper or live, as on show): slippage from
 * the price when each order went in, improvement on its limit, each leg's cost past its platform's
 * best price, time to fill and fill rate, then by market, by platform and fill by fill.
 */
@Component({
  selector: 'app-trade-analytics',
  imports: [DatePipe, DecimalPipe, GroupPicker, LossCauses, SettingsPerformance, XYChart],
  template: `
    <div class="analytics">
      <div class="tools">
        <div class="range" role="radiogroup" aria-label="Period">
          @for (p of presets; track p.id) {
            <button type="button" role="radio" [attr.aria-checked]="preset() === p.id" (click)="usePreset(p.id)">{{ p.label }}</button>
          }
        </div>
        <span class="dates" role="group" aria-label="Date range">
          <label>From <input type="date" [value]="from()" [max]="to() || today()" (change)="setDays($any($event.target).value, to())" /></label>
          <label>to <input type="date" [value]="to()" [min]="from()" [max]="today()" (change)="setDays(from(), $any($event.target).value)" /></label>
        </span>
        <label class="market-pick">
          <span class="visually-hidden">Market</span>
          <select [value]="market()" (change)="market.set($any($event.target).value)" [disabled]="!marketOptions().length">
            <option value="">All markets ({{ periodFills().length }} fills)</option>
            @for (m of marketOptions(); track m.symbol) {
              <option [value]="m.symbol" [selected]="m.symbol === market()">{{ m.symbol }} ({{ m.fills }} {{ m.fills === 1 ? 'fill' : 'fills' }})</option>
            }
          </select>
        </label>
        <span class="muted">Cents per contract on the K−P book. Slippage is a cost: above zero is worse than expected.</span>
      </div>

      @let s = summary();
      <div class="tiles">
        <div class="tile"><span class="label">Fills</span><strong>{{ s.fills }}</strong><span class="muted">{{ s.contracts | number: '1.0-0' }} contracts</span></div>
        <div class="tile" title="Fill price vs the book's best price when the order went in (contract-weighted)">
          <span class="label">Slippage vs arrival</span><strong [class]="tone(s.slippage)">{{ signed(s.slippage) }}</strong><span class="muted">worst {{ signed(s.worst) }}</span>
        </div>
        <div class="tile" title="How much better than its limit each fill was (contract-weighted)">
          <span class="label">Limit improvement</span><strong>{{ signed(s.improvement) }}</strong><span class="muted">better than the limit</span>
        </div>
        <div class="tile" title="Both legs' cost of trading past each platform's best price as it filled (contract-weighted)">
          <span class="label">Leg slippage</span><strong [class]="tone(s.legSlippage)">{{ signed(s.legSlippage) }}</strong><span class="muted">past the best prices</span>
        </div>
        <div class="tile" title="Median time from an order going in to its fill">
          <span class="label">Time to fill</span><strong>{{ wait(s.medianWait) }}</strong><span class="muted">median</span>
        </div>
        <div class="tile" title="Contracts filled out of those asked for on finished (filled or cancelled) orders">
          <span class="label">Fill rate</span><strong>{{ rate() == null ? '–' : (rate()! * 100 | number: '1.0-0') + '%' }}</strong><span class="muted">finished orders</span>
        </div>
        <div class="tile"><span class="label">Fees</span><strong>{{ '$' + (s.feesTotal | number: '1.2-2') }}</strong><span class="muted">{{ s.fees == null ? '–' : (s.fees | number: '1.2-2') + '¢' }} a contract</span></div>
        <div class="tile"><span class="label">Net P/L</span><strong [class]="pnl(s.netTotal)">{{ money(s.netTotal) }}</strong><span class="muted">{{ signed(s.net) }} a contract</span></div>
      </div>

      @if (!executions().length) {
        <p class="muted empty">No fills {{ rangeText() }}.</p>
      } @else {
        <h2 class="part">What the trades say
          <button type="button" class="refresh" (click)="loadReview()" [disabled]="reviewing()">{{ reviewing() ? 'Reading…' : 'Refresh' }}</button>
          <span class="muted note-inline">{{ reviewNote() }}</span>
        </h2>
        @let busy = busiest();
        @let small = tiny();
        <div class="tiles">
          <div class="tile" title="Share of the net P/L made in the 5 minutes that made the most. A price jump on one platform (a score, say) fills many orders at once: on paper both legs fill; live, the other platform's price may be gone before the second leg gets there.">
            <span class="label">Top 5 minutes</span>
            <strong [class.cost]="(busy.topShare ?? 0) > 0.5">{{ busy.topShare == null ? '–' : (busy.topShare * 100 | number: '1.0-0') + '%' }}</strong>
            <span class="muted">of {{ money(busy.total) }} net</span>
          </div>
          <div class="tile" title="Fills of under 1 contract: real platforms have order minimums and round fees up, so these would cost more live">
            <span class="label">Fills under 1 contract</span>
            <strong>{{ small.share == null ? '–' : (small.share * 100 | number: '1.0-0') + '%' }}</strong>
            <span class="muted">{{ small.fills }} fills · {{ small.feeShare == null ? '–' : (small.feeShare * 100 | number: '1.0-0') + '%' }} of fees</span>
          </div>
        </div>
        <div class="row even">
          <section class="card" aria-label="Fill rate by distance from the market">
            <h3>Fill rate by distance from the market <span class="muted">finished orders; how far the limit sat from the price when it went in</span></h3>
            @if (distanceRows().length) {
              <div class="buckets" role="img" [attr.aria-label]="distanceLabel()">
                @for (b of distance(); track b.label) {
                  <div class="bucket" [title]="b.label + ' away: ' + (b.filled | number: '1.0-0') + ' of ' + (b.asked | number: '1.0-0') + ' contracts filled over ' + b.orders + ' orders'">
                    <div class="pair">
                      <span class="bar2 rate" [style.height.%]="(b.rate ?? 0) * 100"></span>
                    </div>
                    <span class="blabel">{{ b.label }}</span>
                    <span class="bnet muted">{{ b.rate == null ? '–' : (b.rate * 100 | number: '1.0-0') + '%' }}</span>
                  </div>
                }
              </div>
              <p class="muted small">Money resting far from the market rarely fills. Orders with no price recorded when they went in aren't counted.</p>
            } @else {
              <p class="muted small">No finished orders with a price recorded when they went in yet.</p>
            }
          </section>
          <section class="card" aria-label="Net and fees by fill price">
            <h3>Net vs fees by fill price <span class="muted">K−P cents; dollars</span></h3>
            <ul class="legend"><li><i [style.background]="win"></i>Net (won)</li><li><i [style.background]="loss"></i>Net (lost)</li><li><i class="fee-key"></i>Fees</li></ul>
            <div class="buckets" role="img" [attr.aria-label]="priceLabel()">
              @for (b of prices(); track b.label) {
                <div class="bucket" [title]="b.label + '¢: ' + b.fills + ' fills, ' + (b.contracts | number: '1.0-0') + ' contracts, net ' + money(b.net) + ' after ' + money(b.fees) + ' fees'">
                  <div class="pair">
                    <span class="bar2" [class.win]="b.net >= 0" [class.loss]="b.net < 0" [style.height.%]="(Math.abs(b.net) / maxPrice()) * 100"></span>
                    <span class="bar2 fee" [style.height.%]="(b.fees / maxPrice()) * 100"></span>
                  </div>
                  <span class="blabel">{{ b.label }}</span>
                  <span class="bnet" [class]="pnl(b.net)">{{ b.fills ? money(b.net) : '–' }}</span>
                </div>
              }
            </div>
            <p class="muted small">Near zero the spread barely beats the two platforms' fees.</p>
          </section>
        </div>
        <section class="card" aria-label="Minutes that made the most">
          <h3>Minutes that made the most <span class="muted">a jump on one platform fills many orders at once: check these would have filled live</span></h3>
          <table>
            <thead><tr><th scope="col">Minute</th><th scope="col">Fills</th><th scope="col">Net P/L ($)</th><th scope="col">Share</th><th scope="col" class="name">Markets</th></tr></thead>
            <tbody>
              @for (m of busy.minutes; track m.at) {
                <tr><td>{{ m.at | date: 'MMM d, h:mm a' }}</td><td>{{ m.fills }}</td><td [class]="pnl(m.net)">{{ money(m.net) }}</td>
                  <td [class.cost]="(m.share ?? 0) > 0.25">{{ m.share == null ? '–' : (m.share * 100 | number: '1.0-0') + '%' }}</td>
                  <td class="name" [title]="m.markets.join(', ')">{{ m.markets.length > 3 ? m.markets.slice(0, 3).join(', ') + ' +' + (m.markets.length - 3) : m.markets.join(', ') }}</td></tr>
              }
            </tbody>
          </table>
        </section>

        <h2 class="part">Where we won and where we lost</h2>
        <section class="card" aria-label="P/L by day">
          <h3>P/L by day <span class="muted">net after fees, fees beside it; days start at midnight on this computer</span></h3>
          <ul class="legend"><li><i [style.background]="win"></i>Net (won)</li><li><i [style.background]="loss"></i>Net (lost)</li><li><i class="fee-key"></i>Fees</li></ul>
          <div class="buckets days" role="img" [attr.aria-label]="dayLabel()">
            @for (d of days(); track d.day) {
              <div class="bucket" [title]="dayName(d.day) + ': net ' + money(d.net) + ' (gross ' + money(d.gross) + ', fees ' + money(d.fees) + ') · ' + (d.contracts | number: '1.0-0') + ' contracts over ' + d.fills + ' fills'">
                <div class="pair">
                  <span class="bar2" [class.win]="d.net >= 0" [class.loss]="d.net < 0" [style.height.%]="(Math.abs(d.net) / maxDay()) * 100"></span>
                  <span class="bar2 fee" [style.height.%]="(d.fees / maxDay()) * 100"></span>
                </div>
                <span class="blabel">{{ dayName(d.day) }}</span>
                <span class="bnet" [class]="pnl(d.net)">{{ money(d.net) }}</span>
              </div>
            }
          </div>
        </section>
        <section class="card" aria-label="Why trades lost">
          <app-loss-causes [fills]="periodTraded()" />
        </section>
        <div class="row even">
          <section class="card" aria-label="Net P/L over time">
            <h3>Net P/L over time <span class="muted">running total; each dot a fill</span></h3>
            <app-xy-chart [points]="pnlPoints()" [legend]="winLoss" [line]="true" label="Running net P/L, each fill coloured by whether it won or lost"
                          xLabel="Time" yLabel="Net P/L ($)" [xFormat]="timeTick" [yFormat]="dollarTick"
                          [crosshair]="true" [crossFormat]="crossTime" />
          </section>
          <section class="card" aria-label="Net P/L by market">
            <h3>Net P/L by market <span class="muted">biggest wins and losses</span></h3>
            <div class="diverge">
              @for (m of marketNets(); track m.symbol) {
                <div class="drow" [title]="m.symbol + ': ' + money(m.net) + ' · ' + m.wins + ' won, ' + m.losses + ' lost'">
                  <span class="dname">{{ m.symbol }}</span>
                  <span class="dtrack">
                    <span class="dhalf left">@if (m.net < 0) {<span class="dbar loss" [style.width.%]="(-m.net / maxMarketNet()) * 100"></span>}</span>
                    <span class="dhalf">@if (m.net > 0) {<span class="dbar win" [style.width.%]="(m.net / maxMarketNet()) * 100"></span>}</span>
                  </span>
                  <span class="dvalue" [class]="pnl(m.net)">{{ money(m.net) }}</span>
                </div>
              }
            </div>
          </section>
        </div>

        <div class="row even">
          <section class="card" aria-label="Net P/L by instrument group over time">
            <h3>Net P/L by instrument group <span class="muted">running total of each group; each dot a fill</span></h3>
            <app-xy-chart [points]="groupPoints()" [trends]="groupLines()" [legend]="groupLegend()"
                          label="Each instrument group's running net P/L over the period, fill by fill"
                          xLabel="Time" yLabel="Net P/L ($)" [xFormat]="timeTick" [yFormat]="dollarTick"
                          [crosshair]="true" [crossFormat]="crossTime" empty="No fills in this period." />
          </section>
          <section class="card" aria-label="Net P/L by instrument group, totals">
            <h3>Totals by instrument group <span class="muted">net P/L over the period; fees already taken off</span></h3>
            <div class="diverge">
              @for (g of groupTotals(); track g.group) {
                <div class="drow" [title]="groupTitle(g)">
                  <span class="dname"><span class="swatch" [style.background]="groupColor(g.group)"></span>{{ g.group === 'none' ? 'Group not known' : groupName(g.group) }}</span>
                  <span class="dtrack">
                    <span class="dhalf left">@if (g.net < 0) {<span class="dbar loss" [style.width.%]="(-g.net / maxGroupNet()) * 100"></span>}</span>
                    <span class="dhalf">@if (g.net > 0) {<span class="dbar win" [style.width.%]="(g.net / maxGroupNet()) * 100"></span>}</span>
                  </span>
                  <span class="dvalue" [class]="pnl(g.net)">{{ money(g.net) }}</span>
                </div>
              } @empty {
                <p class="muted">No fills in this period.</p>
              }
            </div>
            @if (groupTotals().length) {
              <table class="group-table">
                <thead><tr><th scope="col" class="name">Group</th><th scope="col">Fills</th><th scope="col">Contracts</th><th scope="col">Gross</th><th scope="col">Fees</th><th scope="col">Net</th></tr></thead>
                <tbody>
                  @for (g of groupTotals(); track g.group) {
                    <tr>
                      <th scope="row" class="name">{{ g.group === 'none' ? 'Not known' : groupName(g.group) }}</th>
                      <td>{{ g.fills }}</td><td>{{ g.contracts | number: '1.0-0' }}</td>
                      <td [class]="pnl(g.gross)">{{ money(g.gross) }}</td><td>{{ money(g.fees) }}</td>
                      <td [class]="pnl(g.net)">{{ money(g.net) }}</td>
                    </tr>
                  }
                </tbody>
              </table>
            }
          </section>
        </div>

        <section class="card" aria-label="Net P/L by market price">
          <app-group-picker class="group-pick" [(selected)]="midGroup" [counts]="groupCounts()" />
          <h3>Net P/L by fill price <span class="muted">each dot a fill against its net; lines: averages of the fills within 5¢, followed by the pointer</span></h3>
          <div class="row even inner">
            <div>
          <h4>By market price <span class="muted">the YES mid when it filled (the middle of its two legs)</span></h4>
          <app-xy-chart [compact]="true" [points]="midPoints()" [legend]="winLoss" [trends]="midTrends()" [crosshair]="true" [crossFormat]="midCross"
                        label="Each fill's net P/L against the market's mid price when it filled, with the average, the average win and the average loss"
                        xLabel="Market mid when filled (¢)" yLabel="Net P/L ($)" [xFormat]="plainCentTick" [yFormat]="dollarTick"
                        empty="No fills with a filled leg yet." />
            </div>
            <div>
          <h4>By Polymarket fill price <span class="muted">the YES price its Polymarket leg filled at (the limit, for a resting order)</span></h4>
          <app-xy-chart [compact]="true" [points]="polyPoints()" [legend]="winLoss" [trends]="polyTrends()" [crosshair]="true" [crossFormat]="polyCross"
                        label="Each fill's net P/L against the price its Polymarket leg filled at, with the average, the average win and the average loss"
                        xLabel="Polymarket fill price (¢)" yLabel="Net P/L ($)" [xFormat]="plainCentTick" [yFormat]="dollarTick"
                        empty="No fills with a filled Polymarket leg yet." />
            </div>
          </div>
          <h3 class="gap">By market price <span class="muted">10¢ bands of the mid when filled; fill cost: planned net minus actual (live), above zero the legs filled worse</span></h3>
          <div class="scroll">
            <table>
              <thead>
                <tr><th scope="col" class="name">Mid</th><th scope="col">Fills</th><th scope="col">Contracts</th><th scope="col">Won</th>
                  <th scope="col">Net P/L ($)</th><th scope="col">Net a contract</th><th scope="col" title="Planned net minus actual: what the legs filling worse than planned cost (live fills that recorded a plan)">Fill cost ($)</th></tr>
              </thead>
              <tbody>
                @for (b of midBuckets(); track b.from) {
                  @if (b.fills) {
                    <tr [class.losing]="b.fills >= adviceLeast && b.net < 0">
                      <th scope="row" class="name">{{ b.from }}–{{ b.to }}¢</th><td>{{ b.fills }}</td><td>{{ b.contracts | number: '1.0-0' }}</td>
                      <td>{{ (b.won / b.fills) * 100 | number: '1.0-0' }}%</td>
                      <td [class]="pnl(b.net)">{{ money(b.net) }}</td>
                      <td [class]="pnl(b.perContract ?? 0)">{{ b.perContract == null ? '–' : (b.perContract * 100 | number: '1.1-1') + '¢' }}</td>
                      <td [class.neg]="(b.fillCost ?? 0) > 0.005">{{ b.fillCost == null ? '–' : money(b.fillCost) + ' (' + b.planned + ')' }}</td>
                    </tr>
                  }
                }
              </tbody>
            </table>
          </div>
          @if (adviceText(); as advice) {
            <p class="small"><strong>Where not to quote:</strong> {{ advice }}</p>
          } @else {
            <p class="muted small">No band with {{ adviceLeast }} or more fills lost money overall: nothing to cut yet.</p>
          }
          <p class="muted small">Bands with few fills say little; the suggestion counts only bands with {{ adviceLeast }} or more. Set it in the settings tab's "Which prices it quotes" (each instrument group can have its own).</p>
        </section>

        <app-settings-performance [fills]="periodTraded()" [orders]="allOrders()" [strategies]="strategies()" [error]="strategiesError()"
                                  [groupOf]="fillGroup()" [causes]="causeOf()" />

        <h2 class="part">Where we were too slow</h2>
        <div class="row even">
          <section class="card" aria-label="Wins and losses by time to fill">
            <h3>Won vs lost by time to fill <span class="muted">contracts; net under each</span></h3>
            <ul class="legend"><li><i [style.background]="win"></i>Won</li><li><i [style.background]="loss"></i>Lost</li></ul>
            <div class="buckets" role="img" [attr.aria-label]="waitLabel()">
              @for (b of waits(); track b.label) {
                <div class="bucket" [title]="b.label + ': ' + b.won + ' contracts won, ' + b.lost + ' lost, net ' + money(b.net) + ' over ' + b.fills + ' fills'">
                  <div class="pair">
                    <span class="bar2 win" [style.height.%]="(b.won / maxWait()) * 100"></span>
                    <span class="bar2 loss" [style.height.%]="(b.lost / maxWait()) * 100"></span>
                  </div>
                  <span class="blabel">{{ b.label }}</span>
                  <span class="bnet" [class]="pnl(b.net)">{{ b.fills ? money(b.net) : '–' }}</span>
                </div>
              }
            </div>
          </section>
          <section class="card" aria-label="Slippage vs time to fill">
            <h3>Slippage vs time to fill <span class="muted">did slow fills cost us?</span></h3>
            <app-xy-chart [points]="slipPoints()" [legend]="winLoss" [xLog]="true" label="Each fill's slippage against how long its order waited"
                          xLabel="Time to fill (log)" yLabel="Slippage (¢)" [xFormat]="secondsTick" [yFormat]="centTick"
                          empty="No fills with both an arrival price and a time to fill yet." />
          </section>
        </div>

        <section class="card" aria-label="Picked off">
          <h3>Picked off? <span class="muted">how the K−P mid moved after each fill, from our side: below zero it went against us</span></h3>
          <div class="markout-tiles">
            @for (m of markoutStats(); track m.minutes) {
              <div class="tile small-tile" [title]="m.fills + ' fills with prices ' + m.minutes + ' min later'">
                <span class="label">{{ m.minutes }} min after</span>
                <strong [class]="moveTone(m.mean)">{{ signed(m.mean) }}</strong>
                <span class="muted">{{ m.against == null ? 'no prices yet' : (m.against * 100 | number: '1.0-0') + '% went against us' }}</span>
              </div>
            }
            @if (historyNote()) {
              <p class="muted small note">{{ historyNote() }}</p>
            }
          </div>
          <div class="row even inner">
            <div>
              <app-xy-chart [points]="markoutCurve()" [line]="true" lineColor="var(--muted)" label="Average move of the spread after a fill, by minutes after it"
                            xLabel="Minutes after the fill" yLabel="Average move (¢)" [xFormat]="minuteTick" [yFormat]="centTick"
                            empty="No fills with prices after them yet." />
              <p class="muted small">Blue: the spread kept moving our way. Red: it moved against us. That means whoever traded with us knew more, or we were too slow to move our orders.</p>
            </div>
            <div>
              <h3>By market <span class="muted">{{ markoutMid }} min after</span></h3>
              <table>
                <thead><tr><th scope="col" class="name">Market</th><th scope="col">Fills</th><th scope="col">Move</th><th scope="col">Against us</th></tr></thead>
                <tbody>
                  @for (g of markoutMarkets(); track g.symbol) {
                    <tr><th scope="row" class="name">{{ g.symbol }}</th><td>{{ g.fills }}</td><td [class]="moveTone(g.mean)">{{ signed(g.mean) }}</td>
                      <td [class.cost]="(g.against ?? 0) > 0.5">{{ g.against == null ? '–' : (g.against * 100 | number: '1.0-0') + '%' }}</td></tr>
                  } @empty {
                    <tr><td colspan="4" class="muted">No fills with prices {{ markoutMid }} min later yet.</td></tr>
                  }
                </tbody>
              </table>
              <h3 class="gap">Worst picked off <span class="muted">{{ markoutMid }} min after</span></h3>
              <table>
                <thead><tr><th scope="col">Time</th><th scope="col" class="name">Market</th><th scope="col">Side</th><th scope="col">Qty</th><th scope="col">Filled</th><th scope="col">Moved</th><th scope="col">Waited</th></tr></thead>
                <tbody>
                  @for (k of worstPicked(); track $index) {
                    <tr><td>{{ k.e.fill.at | date: 'MMM d, h:mm a' }}</td><th scope="row" class="name">{{ k.e.fill.symbol }}</th>
                      <td [class]="k.e.side">{{ k.e.side === 'buy' ? 'Buy' : 'Sell' }}</td><td>{{ k.e.quantity }}</td><td>{{ k.e.price }}¢</td>
                      <td class="cost">{{ signed(k.moves[midIndex]) }}</td><td>{{ wait(k.e.wait) }}</td></tr>
                  } @empty {
                    <tr><td colspan="7" class="muted">None went against us.</td></tr>
                  }
                </tbody>
              </table>
            </div>
          </div>
        </section>

        <section class="card" aria-label="Hedge speed">
          <h3>Hedge speed <span class="muted">live legs: fill seen → the platform's answer, against cost past the best price</span></h3>
          @if (hedgeList().length) {
            <div class="row even inner">
              <app-xy-chart [points]="hedgePoints()" [legend]="platformLegend" [xLog]="true" label="Each live leg's time against its slippage"
                            xLabel="Latency (log)" yLabel="Leg slippage (¢)" [xFormat]="msTick" [yFormat]="centTick"
                            empty="No timed live legs yet (legs are timed from now on)." />
              <div>
                <table>
                  <thead><tr><th scope="col"></th><th scope="col">Legs</th><th scope="col">Filled</th><th scope="col">Partial</th><th scope="col">Missed</th><th scope="col">Median</th><th scope="col">Slowest</th></tr></thead>
                  <tbody>
                    @for (o of outcomes(); track o.platform) {
                      <tr><th scope="row">{{ o.platform }}</th><td>{{ o.legs }}</td><td>{{ o.filled }}</td><td>{{ o.partial }}</td>
                        <td [class.cost]="o.missed > 0">{{ o.missed }}</td><td>{{ ms(o.median) }}</td><td>{{ ms(o.slowest) }}</td></tr>
                    }
                  </tbody>
                </table>
                <h3 class="gap">Slowest hedges <span class="muted">over {{ slowMs / 1000 }}s, or not fully filled</span></h3>
                @if (slowHedges().length) {
                  <table>
                    <thead><tr><th scope="col">Time</th><th scope="col" class="name">Market</th><th scope="col">Leg</th><th scope="col">Took</th><th scope="col">Slippage</th><th scope="col">Outcome</th></tr></thead>
                    <tbody>
                      @for (h of slowHedges(); track $index) {
                        <tr><td>{{ h.at | date: 'MMM d, h:mm:ss a' }}</td><th scope="row" class="name">{{ h.symbol }}</th><td>{{ h.platform }}</td>
                          <td [class.cost]="(h.latency ?? 0) > slowMs">{{ ms(h.latency) }}</td><td [class]="tone(h.slippage)">{{ signed(h.slippage) }}</td>
                          <td [class.cost]="h.status !== 'filled'">{{ h.status }}</td></tr>
                      }
                    </tbody>
                  </table>
                } @else {
                  <p class="muted small">None: every hedge was quick and filled.</p>
                }
              </div>
            </div>
          } @else {
            <p class="muted small">Paper legs fill the moment the spread reaches the limit, so only live orders have hedges to time. Each live leg's time is recorded from now on.</p>
          }
        </section>

        <h2 class="part">Execution</h2>
        <div class="row">
          <section class="card chart" aria-label="Slippage vs arrival">
            <h3>Slippage vs arrival <span class="muted">contracts by ½¢</span></h3>
            @if (bins().length) {
              <div class="bars" role="img" [attr.aria-label]="'Slippage histogram: ' + binsLabel()">
                @for (b of bins(); track b.from) {
                  <div class="bin" [title]="b.from + '¢ to ' + (b.from + 0.5) + '¢: ' + b.contracts + ' contracts'">
                    <span class="bar" [class.cost]="b.from >= 0.5" [class.gain]="b.from < 0" [style.height.%]="(b.contracts / maxBin()) * 100"></span>
                    <span class="tick">{{ b.from }}</span>
                  </div>
                }
              </div>
            } @else {
              <p class="muted">No arrival prices recorded yet (orders placed before this was added don't have one).</p>
            }
          </section>

          <section class="card" aria-label="By platform">
            <h3>Contracts by platform</h3>
            <table>
              <thead><tr><th scope="col"></th><th scope="col" title="Contracts traded on the platform (each fill trades its quantity on both)">Contracts</th><th scope="col" title="Past the best price as it filled">Mean</th><th scope="col">Worst</th></tr></thead>
              <tbody>
                @for (p of platforms(); track p.platform) {
                  <tr><th scope="row">{{ p.platform }}</th><td [title]="p.legs + ' legs'">{{ p.contracts | number: '1.0-0' }}</td><td [class]="tone(p.slippage)">{{ signed(p.slippage) }}</td><td>{{ signed(p.worst) }}</td></tr>
                }
              </tbody>
            </table>
            <h3 class="gap">By side</h3>
            <table>
              <thead><tr><th scope="col"></th><th scope="col">Contracts</th><th scope="col">Slippage</th><th scope="col">Improvement</th></tr></thead>
              <tbody>
                @for (g of sides(); track g.key) {
                  <tr><th scope="row">{{ g.key === 'buy' ? 'Buy K−P' : 'Sell K−P' }}</th><td>{{ g.summary.contracts | number: '1.0-0' }}</td>
                    <td [class]="tone(g.summary.slippage)">{{ signed(g.summary.slippage) }}</td><td>{{ signed(g.summary.improvement) }}</td></tr>
                }
              </tbody>
            </table>
          </section>
        </div>

        <section class="card" aria-label="By market">
          <h3>By market</h3>
          <div class="scroll">
            <table>
              <thead>
                <tr><th scope="col" class="name">Market</th><th scope="col">Fills</th><th scope="col">Contracts</th><th scope="col">Slippage</th><th scope="col">Worst</th>
                  <th scope="col">Improvement</th><th scope="col">Leg slippage</th><th scope="col">Time to fill</th><th scope="col">Fees ($)</th><th scope="col">Net P/L ($)</th></tr>
              </thead>
              <tbody>
                @for (g of markets(); track g.key) {
                  <tr>
                    <th scope="row" class="name">{{ g.key }}</th><td>{{ g.summary.fills }}</td><td>{{ g.summary.contracts | number: '1.0-0' }}</td>
                    <td [class]="tone(g.summary.slippage)">{{ signed(g.summary.slippage) }}</td><td>{{ signed(g.summary.worst) }}</td>
                    <td>{{ signed(g.summary.improvement) }}</td><td [class]="tone(g.summary.legSlippage)">{{ signed(g.summary.legSlippage) }}</td>
                    <td>{{ wait(g.summary.medianWait) }}</td><td>{{ '$' + (g.summary.feesTotal | number: '1.2-2') }}</td>
                    <td [class]="pnl(g.summary.netTotal)">{{ money(g.summary.netTotal) }}</td>
                  </tr>
                }
              </tbody>
            </table>
          </div>
        </section>

      }
    </div>
  `,
  styles: `
    .analytics { display: grid; gap: 1rem; margin-top: 1rem; font-size: 0.8125rem; }
    .tools { display: flex; flex-wrap: wrap; align-items: center; gap: 0.75rem; }
    .tools .muted { font-size: 0.75rem; }
    .range { display: inline-flex; border: 1px solid var(--line); border-radius: 6px; overflow: hidden; }
    .range button { padding: 0.25rem 0.75rem; border: 0; background: var(--surface); color: var(--muted); font: inherit; font-size: 0.75rem; font-weight: 600; cursor: pointer; }
    .range button[aria-checked='true'] { background: var(--accent); color: var(--bg); }
    .dates { display: inline-flex; gap: 0.5rem; align-items: center; font-size: 0.75rem; color: var(--muted); }
    .dates input { padding: 0.15rem 0.35rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface); color: var(--text); font: inherit; color-scheme: dark; }
    .buckets.days { height: 10rem; overflow-x: auto; }
    .buckets.days .bucket { min-width: 2.6rem; }
    .market-pick select { max-width: 22rem; padding: 0.25rem 0.5rem; border: 1px solid var(--line); border-radius: 6px; background: var(--surface);
                          color: var(--text); font: inherit; font-size: 0.75rem; }
    .market-pick select:disabled { opacity: 0.5; }
    .tiles { display: grid; grid-template-columns: repeat(auto-fill, minmax(10rem, 1fr)); gap: 0.75rem; }
    .tile { display: grid; gap: 0.15rem; padding: 0.6rem 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); }
    .tile .label { color: var(--muted); font-size: 0.7rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; }
    .tile strong { font-size: 1.35rem; font-variant-numeric: tabular-nums; }
    .tile .muted { font-size: 0.7rem; }
    .row { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); gap: 1rem; }
    .row.even { grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); }
    .row.inner { align-items: start; }
    @media (max-width: 1000px) { .row, .row.even { grid-template-columns: 1fr; } }
    .part { margin: 0.5rem 0 -0.25rem; font-size: 0.95rem; }
    .part .refresh { margin-left: 0.5rem; padding: 0.1rem 0.5rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; font-size: 0.75rem; font-weight: 400; cursor: pointer; }
    .part .note-inline { margin-left: 0.5rem; font-size: 0.75rem; font-weight: 400; }
    .markout-tiles { display: flex; flex-wrap: wrap; align-items: stretch; gap: 0.75rem; margin-bottom: 0.75rem; }
    .small-tile { min-width: 9rem; background: var(--bg); }
    .small-tile strong { font-size: 1.1rem; }
    .note { align-self: center; max-width: 24rem; }
    .legend { display: flex; gap: 0.9rem; margin: 0 0 0.35rem; padding: 0; list-style: none; font-size: 0.7rem; color: var(--muted); }
    .legend i { display: inline-block; width: 0.6rem; height: 0.6rem; margin-right: 0.3rem; border-radius: 2px; vertical-align: -0.05rem; }
    .diverge { display: grid; gap: 4px; }
    .drow { display: grid; grid-template-columns: minmax(6rem, 11rem) 1fr 4.5rem; align-items: center; gap: 0.5rem; font-size: 0.72rem; }
    .dname { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .dtrack { display: grid; grid-template-columns: 1fr 1fr; height: 0.85rem; }
    .dhalf { display: flex; align-items: stretch; }
    .dhalf.left { justify-content: flex-end; border-right: 1px solid var(--muted); }
    .dbar { display: block; min-width: 2px; }
    .dbar.win { background: #2a78d6; border-radius: 0 4px 4px 0; }
    .dbar.loss { background: #e34948; border-radius: 4px 0 0 4px; }
    .dvalue { text-align: right; font-variant-numeric: tabular-nums; }
    .buckets { display: flex; align-items: stretch; gap: 0.5rem; height: 12rem; }
    .bucket { flex: 1; display: grid; grid-template-rows: 1fr auto auto; min-width: 0; text-align: center; }
    .pair { display: flex; align-items: flex-end; justify-content: center; gap: 2px; border-bottom: 1px solid var(--muted); }
    .bar2 { display: block; width: 38%; max-width: 1.6rem; border-radius: 4px 4px 0 0; }
    .bar2.win { background: #2a78d6; }
    .bar2.loss { background: #e34948; }
    .bar2.rate { width: 60%; max-width: 2.4rem; background: var(--muted); }
    .bar2.fee, .fee-key { background: color-mix(in srgb, var(--muted) 55%, transparent); }
    .bucket:hover .bar2 { opacity: 0.8; }
    .blabel { margin-top: 0.2rem; color: var(--muted); font-size: 0.65rem; }
    .bnet { font-size: 0.65rem; font-variant-numeric: tabular-nums; }
    .card { padding: 0.75rem; border: 1px solid var(--line); border-radius: 8px; background: var(--surface); min-width: 0; }
    .card h3 { margin: 0 0 0.5rem; font-size: 0.875rem; }
    .card h3 .muted { font-weight: 400; font-size: 0.75rem; }
    .card h3.gap { margin-top: 1rem; }
    .card h4 { margin: 0 0 0.3rem; font-size: 0.8rem; font-weight: 600; }
    .swatch { display: inline-block; width: 0.6rem; height: 0.6rem; border-radius: 2px; margin-right: 0.35rem; vertical-align: baseline; }
    table.group-table { width: 100%; margin-top: 0.6rem; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    table.group-table th, table.group-table td { padding: 0.2rem 0.4rem; text-align: right; border-bottom: 1px solid var(--line); }
    table.group-table thead th { color: var(--muted); font-weight: 600; }
    table.group-table .name { text-align: left; font-weight: 400; }
    .group-pick { float: right; font-size: 0.75rem; color: var(--muted); }
    .group-pick select { margin-left: 0.35rem; }
    tr.losing th, tr.losing td { background: color-mix(in srgb, #e34948 12%, transparent); }
    table { width: 100%; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.2rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; }
    thead th { color: var(--muted); font-weight: 600; position: sticky; top: 0; background: var(--surface); }
    th[scope='row'] { font-weight: 400; text-align: left; }
    .name { text-align: left; max-width: 22rem; overflow: hidden; text-overflow: ellipsis; }
    .scroll { overflow: auto; max-height: 22rem; }
    .scroll.tall { max-height: 32rem; }
    .cost { color: #e34948; }
    .gain { color: #2a78d6; }
    .profit { color: var(--accent); }
    .loss { color: #e34948; }
    .buy { color: var(--bid-text); font-weight: 600; }
    .sell { color: var(--sell-text); font-weight: 600; }
    .leg-buy { color: var(--bid-text); }
    .leg-sell { color: var(--down); }
    .live { margin-left: 0.35rem; padding: 0 0.3rem; border-radius: 3px; background: #e34948; color: #fff; font-size: 0.6rem; font-weight: 700; text-transform: uppercase; }
    .bars { display: flex; align-items: flex-end; gap: 2px; height: 11rem; padding-top: 0.5rem; }
    .bin { flex: 1; display: flex; flex-direction: column; align-items: center; justify-content: flex-end; height: 100%; min-width: 0; }
    .bar { display: block; width: 100%; max-width: 2.5rem; min-height: 1px; border-radius: 4px 4px 0 0; background: var(--muted); }
    .bar.cost { background: #e34948; }
    .bar.gain { background: #2a78d6; }
    .bin:hover .bar { opacity: 0.75; }
    .tick { margin-top: 0.2rem; color: var(--muted); font-size: 0.6rem; }
    .empty { margin: 0; }
    .small { font-size: 0.7rem; margin: 0.4rem 0 0; }
  `,
})
export class TradeAnalytics {
  /** The fills on show (live or paper), oldest first. */
  readonly fills = input<PaperFill[]>([]);
  /** The orders on show (live or paper). */
  readonly orders = input<PaperOrder[]>([]);
  /** Live fills and orders are on show (else paper ones). */
  readonly live = input(false);
  /** Prices now, and the server's marks and paper results, to mark the review's open positions (markFill). */
  readonly snapshots = input<Map<string, MarketSnapshot>>(new Map());
  readonly marks = input<Record<string, PositionMark>>({});
  readonly results = input<Map<string, number>>(new Map());

  // --- The days looked at: a preset or any range of dates (days start at local midnight) ---
  protected readonly presets = [
    { id: 'today', label: 'Today' }, { id: 'yesterday', label: 'Yesterday' }, { id: 'week', label: '7 days' },
    { id: 'month', label: '30 days' }, { id: 'all', label: 'All' },
  ] as const;
  protected readonly preset = signal<'today' | 'yesterday' | 'week' | 'month' | 'all' | 'custom'>('today');
  protected readonly from = signal(presetDays('today')[0]);
  protected readonly to = signal(presetDays('today')[1]);
  protected readonly today = signal(dayKey(new Date()));

  protected usePreset(id: 'today' | 'yesterday' | 'week' | 'month' | 'all'): void {
    const [from, to] = presetDays(id);
    this.preset.set(id);
    this.from.set(from);
    this.to.set(to);
  }

  protected setDays(from: string, to: string): void {
    this.preset.set('custom');
    this.from.set(from);
    this.to.set(to);
  }

  private readonly inRange = (at: string) => inDays(at, this.from(), this.to());
  protected readonly rangeText = computed(() => {
    const [from, to] = [this.from(), this.to()];
    if (!from && !to) {
      return 'yet';
    }
    if (from === to) {
      return from === this.today() ? 'today' : `on ${this.dayName(from)}`;
    }
    return `from ${from ? this.dayName(from) : 'the start'} to ${to ? this.dayName(to) : 'now'}`;
  });

  /** Every fill: those read from the database (see review) with any newer ones on show, live or
   * paper as on show. */
  private readonly allFills = computed(() => {
    const review = this.review();
    if (!review) {
      return this.fills();
    }
    const seen = new Set(review.fills.map((f) => f.trade_id));
    const snapshots = this.snapshots(), marks = this.marks(), results = this.results();
    return [...review.fills.filter((f) => !!f.live === this.live()).map((f) => markFill(f, snapshots, marks, results)),
      ...this.fills().filter((f) => !f.trade_id || !seen.has(f.trade_id))]
      .sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  });
  /** Every order the same way (the latest copy of each). */
  protected readonly allOrders = computed(() => {
    const review = this.review();
    if (!review) {
      return this.orders();
    }
    const latest = new Map(review.orders.filter((o) => !!o.live === this.live()).map((o) => [o.id, o]));
    for (const o of this.orders()) {
      latest.set(o.id, o);
    }
    return [...latest.values()];
  });
  /** The fills in the days chosen. */
  protected readonly periodFills = computed(() => this.allFills().filter((f) => this.inRange(f.at)));
  /** The markets with fills in the period, the most filled first: the market dropdown's choices. */
  protected readonly marketOptions = computed(() => {
    const counts = new Map<string, number>();
    for (const f of this.periodFills()) {
      counts.set(f.symbol, (counts.get(f.symbol) ?? 0) + 1);
    }
    return [...counts.entries()].map(([symbol, fills]) => ({ symbol, fills })).sort((a, b) => b.fills - a.fills || a.symbol.localeCompare(b.symbol));
  });
  /** The market chosen ('' for all of them); one with no fills in the period counts as all. */
  protected readonly market = signal('');
  private readonly chosenMarket = computed(() =>
    this.marketOptions().some((m) => m.symbol === this.market()) ? this.market() : '',
  );
  protected readonly executions = computed<Execution[]>(() => {
    const market = this.chosenMarket();
    return this.periodFills().filter((f) => !market || f.symbol === market).map(execution);
  });
  protected readonly summary = computed(() => summarize(this.executions()));
  protected readonly rate = computed(() =>
    fillRate(this.allOrders().filter((o) => this.inRange(o.placed) && (!this.chosenMarket() || o.symbol === this.chosenMarket()))),
  );
  protected readonly markets = computed(() => groupBy(this.executions(), (e) => e.fill.symbol));
  protected readonly sides = computed(() => groupBy(this.executions(), (e) => e.side));
  protected readonly platforms = computed(() => legsByPlatform(this.executions()));
  protected readonly bins = computed(() => histogram(this.executions()));
  protected readonly maxBin = computed(() => Math.max(1, ...this.bins().map((b) => b.contracts)));
  protected readonly binsLabel = computed(() => this.bins().filter((b) => b.contracts).map((b) => `${b.contracts} at ${b.from}¢`).join(', '));
  // --- Wins, losses and speed ---
  protected readonly win = WIN;
  protected readonly loss = LOSS;
  protected readonly slowMs = SLOW_MS;
  protected readonly winLoss: LegendItem[] = [{ label: 'Won', color: WIN }, { label: 'Lost', color: LOSS }];
  protected readonly platformLegend: LegendItem[] = [{ label: 'Kalshi', color: KALSHI }, { label: 'Polymarket', color: POLYMARKET }];
  protected readonly pnlPoints = computed<XYPoint[]>(() =>
    cumulative(this.executions()).map((c) => ({
      x: c.at,
      y: c.total,
      color: c.net < 0 ? LOSS : WIN,
      tip: [
        c.e.fill.symbol,
        `${c.e.side === 'buy' ? 'Buy' : 'Sell'} ${c.e.quantity} at ${c.e.price}¢ · net ${this.money(c.net)}`,
        `Running total ${this.money(c.total)}`,
      ].join('\n'),
    })),
  );
  protected readonly marketNets = computed(() => netByMarket(this.executions()));
  protected readonly days = computed(() => dailyPnl(this.executions()));
  protected readonly maxDay = computed(() => Math.max(0.01, ...this.days().flatMap((d) => [Math.abs(d.net), d.fees])));
  protected readonly dayLabel = computed(() =>
    'Net P/L by day: ' + this.days().map((d) => `${this.dayName(d.day)} ${this.money(d.net)}`).join(', '));

  /** A YYYY-MM-DD day as "Dec 8". */
  protected dayName(day: string): string {
    const [y, m, d] = day.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString([], { month: 'short', day: 'numeric' });
  }
  protected readonly Math = Math;
  /** Every order and fill from the database (since the paper accounts' last reset): the screen
   * itself only keeps the latest, too few to review. Null until read, or if it can't be. */
  private readonly review = signal<{ orders: PaperOrder[]; fills: PaperFill[] } | null>(null);
  protected readonly reviewing = signal(false);
  private readonly reviewError = signal('');
  /** The fills reviewed: the same as the rest of the page (every one from the database once it's read). */
  private readonly reviewExecutions = computed(() => this.executions());
  private readonly periodOrders = computed(() =>
    this.allOrders().filter((o) => this.inRange(o.placed) && (!this.chosenMarket() || o.symbol === this.chosenMarket())),
  );
  protected readonly reviewNote = computed(() =>
    this.reviewError() || (this.review() ? `every fill and order since the last reset: ${this.reviewExecutions().length} fills, ${this.periodOrders().length} orders` : 'the fills on show'));
  protected readonly busiest = computed(() => busiestMinutes(this.reviewExecutions()));
  protected readonly tiny = computed(() => smallFills(this.reviewExecutions()));
  protected readonly distance = computed(() => fillByDistance(this.periodOrders()));
  protected readonly distanceRows = computed(() => this.distance().filter((b) => b.orders));
  protected readonly distanceLabel = computed(() =>
    'Fill rate by distance: ' + this.distanceRows().map((b) => `${b.label} ${Math.round((b.rate ?? 0) * 100)}%`).join(', '));
  protected readonly prices = computed(() => byFillPrice(this.reviewExecutions()));
  protected readonly maxPrice = computed(() => Math.max(0.01, ...this.prices().flatMap((b) => [Math.abs(b.net), b.fees])));
  protected readonly priceLabel = computed(() =>
    'Net and fees by fill price: ' + this.prices().filter((b) => b.fills).map((b) => `${b.label}¢ net ${this.money(b.net)}, fees ${this.money(b.fees)}`).join('; '));
  // --- Net P/L by instrument group ---
  protected readonly groupName = groupName;
  private readonly groupOrder = [...INSTRUMENT_GROUPS.map((g) => g.id), 'none'];
  protected groupColor(group: string): string {
    return GROUP_COLORS[group] ?? GROUP_COLORS['none'];
  }
  protected readonly groupTotals = computed(() => pnlByGroup(this.executions(), this.fillGroup(), this.groupOrder));
  protected readonly maxGroupNet = computed(() => Math.max(0.01, ...this.groupTotals().map((g) => Math.abs(g.net))));
  private readonly groupSeries = computed(() => cumulativeByGroup(this.executions(), this.fillGroup()));
  protected readonly groupLegend = computed<LegendItem[]>(() =>
    this.groupTotals().map((g) => ({ label: g.group === 'none' ? 'Not known' : groupName(g.group), color: this.groupColor(g.group) })));
  protected readonly groupLines = computed<Trend[]>(() =>
    [...this.groupSeries().entries()].map(([group, points]) => ({
      label: group === 'none' ? 'Not known' : groupName(group),
      color: this.groupColor(group),
      points: points.map((p) => ({ x: p.at, y: p.total })),
    })));
  protected readonly groupPoints = computed<XYPoint[]>(() =>
    [...this.groupSeries().entries()].flatMap(([group, points]) => points.map((p) => ({
      x: p.at,
      y: p.total,
      color: this.groupColor(group),
      tip: [
        `${group === 'none' ? 'Group not known' : groupName(group)} · ${p.e.fill.symbol}`,
        `${p.e.side === 'buy' ? 'Buy' : 'Sell'} ${p.e.quantity} at ${p.e.price}¢ · net ${this.money(p.e.fill.net_pnl)}`,
        `Group's running total ${this.money(p.total)}`,
      ].join('\n'),
    }))));
  protected groupTitle(g: { group: string; net: number; gross: number; fees: number; fills: number; contracts: number }): string {
    return `${g.group === 'none' ? 'Group not known' : groupName(g.group)}: net ${this.money(g.net)} (gross ${this.money(g.gross)}, fees ${this.money(g.fees)}) · ${g.fills} fills, ${g.contracts} contracts`;
  }
  protected readonly maxMarketNet = computed(() => Math.max(0.01, ...this.marketNets().map((m) => Math.abs(m.net))));
  protected readonly waits = computed(() => byWait(this.executions()));
  protected readonly maxWait = computed(() => Math.max(1, ...this.waits().flatMap((b) => [b.won, b.lost])));
  protected readonly waitLabel = computed(() =>
    this.waits().filter((b) => b.fills).map((b) => `${b.label}: ${b.won} won, ${b.lost} lost`).join('; '),
  );
  protected readonly slipPoints = computed<XYPoint[]>(() =>
    this.executions()
      .filter((e) => e.slippage != null && e.wait != null)
      .map((e) => ({
        x: Math.max(0.1, e.wait!),
        y: e.slippage!,
        color: e.fill.net_pnl < 0 ? LOSS : WIN,
        tip: [e.fill.symbol, `Waited ${this.wait(e.wait)} · slippage ${this.signed(e.slippage)}`, `Net ${this.money(e.fill.net_pnl)}`].join('\n'),
      })),
  );
  protected readonly groups = INSTRUMENT_GROUPS;
  /** The instrument group the market price chart and table show ('' all of them, 'none' not known). */
  protected readonly midGroup = signal<ReadonlySet<string>>(new Set());
  /** Each fill's instrument group: its order's, as saved (or another order's on the same market). */
  protected readonly fillGroup = computed(() => fillGroups(this.allOrders()));
  /** The fills of the group chosen for the market price chart and table. */
  private readonly midExecutions = computed(() => {
    const group = this.midGroup();
    const of = this.fillGroup();
    return this.executions().filter((e) => picked(group, of(e.fill)));
  });
  protected readonly groupCounts = computed(() => {
    const of = this.fillGroup();
    const counts = new Map<string, number>();
    for (const e of this.executions()) {
      if (!e.fill.settlement) {
        counts.set(of(e.fill), (counts.get(of(e.fill)) ?? 0) + 1);
      }
    }
    return counts;
  });
  protected readonly midPoints = computed<XYPoint[]>(() =>
    this.midExecutions()
      .filter((e) => !e.fill.settlement)
      .map((e) => ({ e, mid: fillMid(e.fill) }))
      .filter(({ mid }) => mid != null)
      .map(({ e, mid }) => ({
        x: Math.round(mid! * 1000) / 10,
        y: e.fill.net_pnl,
        color: e.fill.net_pnl < 0 ? LOSS : WIN,
        tip: [e.fill.symbol, `Mid ${(mid! * 100).toFixed(1)}¢ · ${e.side === 'buy' ? 'buy' : 'sell'} ${e.quantity} at ${e.price}¢`, `Net ${this.money(e.fill.net_pnl)}`,
          ...this.likely(e.fill)].join('\n'),
      })),
  );
  protected readonly plainCentTick = (v: number): string => `${v}¢`;
  protected readonly midCross = (v: number): string => `Mid ${v.toFixed(1)}¢`;
  /** The average net, the average win and the average loss along the mid (rolling, 5¢ either side). */
  protected readonly midTrends = computed<Trend[]>(() => {
    const points = this.midPoints();
    return [
      { label: 'Average', color: 'var(--text)', points: rollingAverage(points) },
      { label: 'Average win', color: WIN, dashed: true, points: rollingAverage(points.filter((p) => p.y >= 0)) },
      { label: 'Average loss', color: LOSS, dashed: true, points: rollingAverage(points.filter((p) => p.y < 0)) },
    ];
  });
  /** Each fill's net P/L against the price its Polymarket leg filled at (the group chosen above). */
  protected readonly polyPoints = computed<XYPoint[]>(() =>
    this.midExecutions()
      .filter((e) => !e.fill.settlement)
      .map((e) => ({ e, price: polymarketPrice(e.fill) }))
      .filter(({ price }) => price != null)
      .map(({ e, price }) => {
        const leg = e.fill.legs.find((l) => l.platform === 'Polymarket')!;
        return {
          x: Math.round(price! * 1000) / 10,
          y: e.fill.net_pnl,
          color: e.fill.net_pnl < 0 ? LOSS : WIN,
          tip: [e.fill.symbol, `Polymarket ${leg.action} ${leg.quantity ?? e.quantity} YES at ${(price! * 100).toFixed(1)}¢`, `Net ${this.money(e.fill.net_pnl)}`,
            ...this.likely(e.fill)].join('\n'),
        };
      }),
  );
  protected readonly polyCross = (v: number): string => `Polymarket ${v.toFixed(1)}¢`;
  protected readonly polyTrends = computed<Trend[]>(() => {
    const points = this.polyPoints();
    return [
      { label: 'Average', color: 'var(--text)', points: rollingAverage(points) },
      { label: 'Average win', color: WIN, dashed: true, points: rollingAverage(points.filter((p) => p.y >= 0)) },
      { label: 'Average loss', color: LOSS, dashed: true, points: rollingAverage(points.filter((p) => p.y < 0)) },
    ];
  });
  protected readonly adviceLeast = 3;
  /** The recorded settings snapshots (trading_strategies), for "Which settings did best". */
  protected readonly strategies = signal<TradingStrategy[]>([]);
  protected readonly strategiesError = signal('');
  /** The period's (and market's) fills that traded: not settlements. */
  protected readonly periodTraded = computed(() => this.executions().map((e) => e.fill).filter((f) => !f.settlement));
  /** The 10¢ mid bands (all groups) that lost overall with enough fills to say so. */
  private readonly losingBands = computed(() =>
    new Set(byMid(this.executions()).filter((b) => b.fills >= this.adviceLeast && b.net < 0).map((b) => b.from / 10)));
  /** Each losing trade's likely settings: see settings-stats.lossCauses. */
  protected readonly causeOf = computed(() => {
    const groupOf = this.fillGroup();
    const rows = bySetting(this.periodTraded(), this.allOrders(), this.strategies(), groupOf);
    const worse = worseValues(rows, this.allOrders(), this.strategies(), groupOf, this.adviceLeast);
    const bands = this.losingBands();
    return (f: PaperFill): string[] => lossCauses(f, bands, worse);
  });
  protected readonly midBuckets = computed(() => byMid(this.midExecutions()));
  /** The settings that would leave out the losing price bands, in words; '' if none lose. */
  protected readonly adviceText = computed(() => {
    const a = midAdvice(this.midBuckets(), this.adviceLeast);
    const parts = [
      a.minBid != null ? `lowest bid ${a.minBid}¢` : '',
      a.maxAsk != null ? `highest ask ${a.maxAsk}¢` : '',
      a.skip ? `skip mids from ${a.skip[0]}¢ to ${a.skip[1]}¢` : '',
    ].filter(Boolean);
    const chosen = INSTRUMENT_GROUPS.filter((g) => this.midGroup().has(g.id)).map((g) => g.short);
    const columns = !chosen.length ? '' : chosen.length === 1 ? ` in ${chosen[0]}'s column` : ` in the ${chosen.join(', ')} columns`;
    return parts.length ? `the losing bands would be left out with ${parts.join(', ')}${columns}.` : '';
  });
  protected readonly hedgeList = computed(() => hedges(this.executions()));
  protected readonly hedgePoints = computed<XYPoint[]>(() =>
    this.hedgeList()
      .filter((h) => h.latency != null && h.slippage != null)
      .map((h) => ({
        x: Math.max(1, h.latency!),
        y: h.slippage!,
        color: h.platform === 'Kalshi' ? KALSHI : POLYMARKET,
        tip: [`${h.symbol} · ${h.platform}`, `Took ${this.ms(h.latency)} · slippage ${this.signed(h.slippage)} · ${h.status}`].join('\n'),
      })),
  );
  protected readonly outcomes = computed(() => hedgeOutcomes(this.hedgeList()));
  protected readonly slowHedges = computed(() =>
    this.hedgeList()
      .filter((h) => (h.latency ?? 0) > SLOW_MS || h.status !== 'filled')
      .sort((a, b) => (b.latency ?? 0) - (a.latency ?? 0))
      .slice(0, 12),
  );
  protected readonly timeTick = (v: number): string => {
    const d = new Date(v);
    return this.from() && this.from() === this.to()
      ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })
      : d.toLocaleDateString([], { month: 'short', day: 'numeric' });
  };
  /** The P/L chart's hover line: the time to the second, and the day too over more than one day. */
  protected readonly crossTime = (v: number): string => {
    const d = new Date(v);
    const time = d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' });
    return this.from() && this.from() === this.to() ? time : `${d.toLocaleDateString([], { month: 'short', day: 'numeric' })}, ${time}`;
  };
  protected readonly dollarTick = (v: number): string => `${v < 0 ? '−' : ''}$${Math.abs(v).toFixed(Math.abs(v) < 10 ? 2 : 0)}`;
  protected readonly centTick = (v: number): string => `${v < 0 ? '−' : ''}${Math.abs(v)}¢`;
  protected readonly secondsTick = (v: number): string => this.wait(v);
  protected readonly msTick = (v: number): string => this.ms(v);

  // --- Picked off ---
  /** Each contract's past two days of prices (by symbol), as the trading screen's chart loads them. */
  private readonly histories = signal<Map<string, PricePoint[]>>(new Map());
  private readonly asked = new Set<string>();
  protected readonly markoutMid = MARKOUT_MINUTES[1];
  protected readonly midIndex = 1;
  protected readonly markoutList = computed(() => markouts(this.executions(), this.histories()));
  protected readonly markoutStats = computed(() => markoutSummary(this.markoutList()));
  protected readonly markoutCurve = computed<XYPoint[]>(() => {
    const stats = this.markoutStats().filter((m) => m.mean != null);
    if (!stats.length) {
      return [];
    }
    return [
      { x: 0, y: 0, color: 'var(--muted)', tip: 'At the fill' },
      ...stats.map((m) => ({
        x: m.minutes,
        y: m.mean!,
        color: m.mean! < 0 ? LOSS : WIN,
        tip: [`${m.minutes} min after: ${this.signed(m.mean)} on average`, `${Math.round((m.against ?? 0) * 100)}% of ${m.fills} fills went against us`].join('\n'),
      })),
    ];
  });
  protected readonly markoutMarkets = computed(() => {
    const bySymbol = new Map<string, Markout[]>();
    for (const k of this.markoutList().filter((m) => m.moves[this.midIndex] != null)) {
      bySymbol.set(k.e.fill.symbol, [...(bySymbol.get(k.e.fill.symbol) ?? []), k]);
    }
    return [...bySymbol.entries()]
      .map(([symbol, list]) => {
        const s = markoutSummary(list)[this.midIndex];
        return { symbol, fills: s.fills, mean: s.mean, against: s.against };
      })
      .sort((a, b) => (a.mean ?? 0) - (b.mean ?? 0))
      .slice(0, 10);
  });
  protected readonly worstPicked = computed(() =>
    this.markoutList()
      .filter((k) => (k.moves[this.midIndex] ?? 0) < 0)
      .sort((a, b) => a.moves[this.midIndex]! - b.moves[this.midIndex]!)
      .slice(0, 8),
  );
  protected readonly historyNote = computed(() => {
    const twoDays = Date.now() - 2 * 86400_000;
    const old = this.executions().filter((e) => Date.parse(e.fill.at) < twoDays).length;
    return old ? `${old} fills from more than two days ago are left out: only the past two days' prices are kept.` : '';
  });
  protected readonly minuteTick = (v: number): string => `${v}m`;

  /** A losing fill's likely settings, for a chart's tooltip (the two likeliest). */
  private likely(f: PaperFill): string[] {
    const causes = f.net_pnl < 0 ? this.causeOf()(f).slice(0, 2) : [];
    return causes.length ? ['Likely: ' + causes.join('; ')] : [];
  }

  protected async loadStrategies(): Promise<void> {
    try {
      const response = await fetch('/api/predictions/trading/strategies');
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.strategies.set(body.strategies ?? []);
      this.strategiesError.set('');
    } catch (error) {
      this.strategiesError.set(`Couldn't read the recorded settings (${(error as Error).message}).`);
    }
  }

  protected async loadReview(): Promise<void> {
    this.reviewing.set(true);
    try {
      const response = await fetch('/api/predictions/trading/review');
      const body = await response.json().catch(() => null);
      if (!response.ok || body === null) {
        throw new Error(body?.detail ?? `HTTP ${response.status}`);
      }
      this.review.set(body);
      this.reviewError.set('');
    } catch (error) {
      this.reviewError.set(`Couldn't read every fill (${(error as Error).message}); showing the ones on show`);
    } finally {
      this.reviewing.set(false);
    }
  }

  constructor() {
    void this.loadReview();
    void this.loadStrategies();
    // A new day at midnight: "Today" moves on to it.
    const timer = setInterval(() => {
      const day = dayKey(new Date());
      if (day !== this.today()) {
        this.today.set(day);
        if (this.preset() !== 'custom') {
          this.usePreset(this.preset() as 'today');
        }
      }
    }, 30_000);
    inject(DestroyRef).onDestroy(() => clearInterval(timer));
    // Load the price history of the contracts filled in the past two days (the most traded first).
    effect(() => {
      const twoDays = Date.now() - 2 * 86400_000;
      const contracts = new Map<string, number>();
      for (const e of this.executions()) {
        if (Date.parse(e.fill.at) >= twoDays) {
          contracts.set(e.fill.symbol, (contracts.get(e.fill.symbol) ?? 0) + e.quantity);
        }
      }
      const wanted = [...contracts.entries()].sort((a, b) => b[1] - a[1]).map(([s]) => s).filter((s) => !this.asked.has(s)).slice(0, 25);
      if (wanted.length) {
        untracked(() => void this.loadHistories(wanted));
      }
    });
  }

  private async loadHistories(symbols: string[]): Promise<void> {
    for (const symbol of symbols) {
      this.asked.add(symbol);
      try {
        const response = await fetch(`/api/predictions/trading/history?symbol=${encodeURIComponent(symbol)}`);
        if (!response.ok) {
          continue;
        }
        const body = (await response.json()) as { points: PricePoint[] };
        this.histories.update((h) => new Map(h).set(symbol, body.points));
      } catch {
        // no history: its fills just have no markouts
      }
    }
  }

  /** A move's colour: blue our way, red against us. */
  protected moveTone(value: number | null | undefined): string {
    const rounded = Math.round((value ?? 0) * 100);
    return rounded > 0 ? 'gain' : rounded < 0 ? 'cost' : '';
  }

  protected money(value: number): string {
    const rounded = Math.round(value * 100) / 100;
    return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}$${Math.abs(rounded).toFixed(2)}`;
  }

  protected ms(value: number | null): string {
    if (value == null) {
      return '–';
    }
    return value < 1000 ? `${Math.round(value)}ms` : `${Math.round(value / 100) / 10}s`;
  }

  protected signed(value: number | null | undefined): string {
    if (value == null) {
      return '–';
    }
    const rounded = Math.round(value * 100) / 100;
    return `${rounded > 0 ? '+' : rounded < 0 ? '−' : ''}${Math.abs(rounded).toFixed(2)}¢`;
  }

  /** Slippage's colour: red for a cost, blue for better than expected. */
  protected tone(value: number | null | undefined): string {
    const rounded = Math.round((value ?? 0) * 100);
    return rounded > 0 ? 'cost' : rounded < 0 ? 'gain' : '';
  }

  protected pnl(value: number | null | undefined): string {
    const rounded = Math.round((value ?? 0) * 100);
    return rounded > 0 ? 'profit' : rounded < 0 ? 'loss' : '';
  }

  protected wait(seconds: number | null): string {
    if (seconds == null) {
      return '–';
    }
    if (seconds < 1) {
      return `${Math.round(seconds * 1000)}ms`;
    }
    if (seconds < 10) {
      return `${(Math.round(seconds * 100) / 100).toFixed(2)}s`;
    }
    if (seconds < 120) {
      return `${(Math.round(seconds * 10) / 10).toFixed(1)}s`;
    }
    if (seconds < 7200) {
      return `${Math.round(seconds / 60)}m`;
    }
    return `${Math.round(seconds / 360) / 10}h`;
  }

  protected legOf(e: Execution, platform: string) {
    return e.legs.find((l) => l.platform === platform) ?? null;
  }
}
