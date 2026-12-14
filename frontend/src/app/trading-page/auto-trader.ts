import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, DestroyRef, effect, inject, input, OnInit, output, signal } from '@angular/core';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { AutoSettings, AutoState, RankBy, AutoTally, LiveStatus, PaperFill, PaperLeg, RestingQuote, RestingState, spreadBook, TradingOptions } from '../predictions-page/paper';
import { BTC, SOCCER } from './market-picker';
import { Funds } from './spray-table';
import { breakevenFee, quoteOf } from './trading-stats';

/** A market the auto trader can trade: one in the trading screen's market picker. */
export interface AutoMarket {
  symbol: string;
  title: string;
  group: string | null;
  kind: string | null;
  fees: Record<string, number | null>;
  /** Kalshi's volume (contracts traded since it opened). */
  volume: number;
  /** Contracts traded in the last 5 minutes on both platforms, and on each. */
  volume_5m?: number;
  volume_5m_by?: Record<string, number>;
  /** When its event starts (a game), or when it settles (Bitcoin's markets); ISO time, null if unknown. */
  start?: string | null;
  /** Cents its mid moved over the last hour (all its moves added up). */
  volatility?: number;
}

/** Each instrument group's short name, for the Group column and its filter. */
const GROUP_NAMES: Record<string, string> = {
  football: 'Football', basketball: 'Basketball', hockey: 'Hockey', tennis: 'Tennis', soccer: 'Soccer',
  btc_daily: 'Bitcoin', btc_hourly: 'Bitcoin', btc_15m: 'Bitcoin',
};

/** A market's subgroup within its instrument group: its league (NFL, College, NBA, EPL, ATP...), or Bitcoin's kind
 * of market (15 min, Hourly, Daily). '' if not known. */
export function subgroupOf(market: Pick<AutoMarket, 'group' | 'kind'>): string {
  const group = groupOf(market);
  if (group === 'btc_15m' || group === 'btc_hourly' || group === 'btc_daily') {
    return { btc_15m: '15 min', btc_hourly: 'Hourly', btc_daily: 'Daily' }[group];
  }
  if (group === 'soccer') {
    const league = (market.kind ?? '').split(' · ')[0];
    return league && league !== market.kind ? league : '';
  }
  const sport = sportOf(market);
  return sport.startsWith('College') ? 'College' : sport.startsWith('Women') ? "Women's college" : sport.replace(/^Tennis \((\w+)\)$/, '$1');
}

/** A market's group and subgroup, for its row: "Football · NFL", "Bitcoin · 15 min". */
export function groupLabel(market: Pick<AutoMarket, 'group' | 'kind'>): string {
  const group = groupOf(market);
  const name = group ? GROUP_NAMES[group] : '';
  const sub = subgroupOf(market);
  return name && sub ? `${name} · ${sub}` : name || sub;
}

/** How the markets can be picked (AutoSettings.rank_by). */
const RANKS: { value: RankBy; label: string; title: string }[] = [
  { value: 'total', label: 'Top by total volume', title: "The most traded by Kalshi's volume since each market opened" },
  { value: '5m', label: 'Top by 5-minute volume', title: "The most traded by both platforms' contracts in the last 5 minutes (picked again every minute)" },
  { value: 'volatility', label: 'Top by volatility', title: "The most volatile: how far each market's mid moved over the last hour, all its moves added up (picked again every minute)" },
  { value: 'manual', label: 'Ticked by hand', title: 'Only the markets ticked in the table, whatever their volume' },
];

/** Breakeven rounded out to a whole cent: 0.0322 to sell at becomes 0.04, and −0.0322 to buy at −0.04
 * (up for positive prices, down for negative ones), as the server trades (auto_trader.adjusted_breakeven). */
export function adjustedBreakeven(fee: number): number {
  return Math.ceil(Math.round(fee * 100 * 1e6) / 1e6) / 100;
}

const WIDTHS_KEY = 'auto-trader-widths';

function readWidths(): Record<string, number> {
  try {
    const saved = JSON.parse(localStorage.getItem(WIDTHS_KEY) ?? '{}');
    return saved && typeof saved === 'object' ? saved : {};
  } catch {
    return {};
  }
}

function saveWidths(widths: Record<string, number>): void {
  try {
    localStorage.setItem(WIDTHS_KEY, JSON.stringify(widths));
  } catch {
    // storage unavailable: kept for this visit only
  }
}

/** Rows listed at most (search to find the rest). */
const ROWS = 150;
/** The market list is read again this often (games and their markets get listed as they load). */
const RELOAD_MS = 60_000;
const DEFAULTS: AutoSettings = { quantity: 0, edge: 0.01, min_volume: 0, top: 25, rank_by: 'total', manual: [] };

/** A market's row: where its K − P book and thresholds are now, and its auto trades' P/L. */
interface Row {
  market: AutoMarket;
  traded: boolean;
  /** Ticked to trade (picking by hand). */
  ticked: boolean;
  bid: number | null;
  ask: number | null;
  breakeven: number | null;
  /** Breakeven rounded out to a whole cent (see adjustedBreakeven). */
  adjusted: number | null;
  tally: AutoTally | null;
  /** The adjusted breakeven plus the edge: it buys at minus this and sells at plus this. */
  threshold: number | null;
  /** Resting orders (the settings tab's order type): its Polymarket buy and sell resting now, if any. */
  restBuy: RestingQuote | null;
  restSell: RestingQuote | null;
  /** Each platform's own book now (YES). */
  kalshi: { bid: number | null; ask: number | null } | null;
  poly: { bid: number | null; ask: number | null } | null;
  status: string;
}

/** Kalshi series codes and the sport shown for each, longest code first where one starts another. */
const SPORTS: [string, string][] = [['NCAAF', 'College football'], ['NCAAMB', 'College basketball'], ['NCAAWB', "Women's college basketball"], ['NFL', 'NFL'], ['NBA', 'NBA'], ['NHL', 'NHL'], ['ATP', 'Tennis (ATP)'], ['WTA', 'Tennis (WTA)']];

/** A market's sport, from its group (a game's Kalshi event ticker, KXNFLGAME-...; SOCCER; BTC):
 * soccer adds the league its kind starts with ("EPL · Arsenal vs Chelsea"). '' if not known. */
export function sportOf(market: Pick<AutoMarket, 'group' | 'kind'>): string {
  const group = market.group ?? '';
  if (group === BTC) {
    return 'Bitcoin';
  }
  if (group === SOCCER) {
    const league = (market.kind ?? '').split(' · ')[0];
    return league && league !== market.kind ? `Soccer · ${league}` : 'Soccer';
  }
  return SPORTS.find(([code]) => group.startsWith(`KX${code}`))?.[1] ?? '';
}

/** A market's instrument group (settings-view's INSTRUMENT_GROUPS), as the server works it out
 * (auto_trader.instrument_group); null if none. */
export function groupOf(market: Pick<AutoMarket, 'group' | 'kind'>): string | null {
  const group = market.group ?? '';
  const kind = market.kind ?? '';
  if (group === BTC) {
    return kind.startsWith('15 min') ? 'btc_15m' : kind.startsWith('5PM ET') ? 'btc_daily' : 'btc_hourly';
  }
  if (group === SOCCER) {
    return 'soccer';
  }
  if (['KXNFL', 'KXNCAAF'].some((p) => group.startsWith(p))) {
    return 'football';
  }
  if (['KXNBA', 'KXNCAAMB', 'KXNCAAWB'].some((p) => group.startsWith(p))) {
    return 'basketball';
  }
  return group.startsWith('KXNHL') ? 'hockey' : ['KXATP', 'KXWTA'].some((p) => group.startsWith(p)) ? 'tennis' : null;
}

type Quote = { bid: number | null; ask: number | null };

/** Why a market's prices are outside the settings tab's price range (its group's), or null, as the
 * server checks (auto_trader.outside_range): its mid in a band skipped, a platform's bid
 * below the lowest (or none), or its ask above the highest (or none). Null with no prices yet. */
export function outsideRange(options: Partial<TradingOptions> | null, quotes: Record<string, Quote | null>): string | null {
  const known = Object.entries(quotes).filter((e): e is [string, Quote] => !!e[1] && (e[1].bid != null || e[1].ask != null));
  if (!options || !known.length) {
    return null;
  }
  const { min_bid_cents: low, max_ask_cents: high } = options;
  const mids = known.map(([, q]) => (q.bid != null && q.ask != null ? (q.bid + q.ask) / 2 : (q.bid ?? q.ask)!));
  const cents = (mids.reduce((a, b) => a + b, 0) / mids.length) * 100;
  for (const [from, to] of [[options.skip_mid_from_cents, options.skip_mid_to_cents], [options.skip_mid2_from_cents, options.skip_mid2_to_cents]]) {
    if (from != null && to != null && cents >= from - 1e-9 && cents <= to + 1e-9) {
      return `mid ${cents.toFixed(1)}¢, in the skipped band ${from}–${to}¢`;
    }
  }
  for (const [platform, q] of known) {
    if (low != null && (q.bid == null || q.bid * 100 < low - 1e-9)) {
      return q.bid == null ? `${platform} has no bid` : `${platform}'s bid ${(q.bid * 100).toFixed(1)}¢, below the lowest ${low}¢`;
    }
    if (high != null && (q.ask == null || q.ask * 100 > high + 1e-9)) {
      return q.ask == null ? `${platform} has no ask` : `${platform}'s ask ${(q.ask * 100).toFixed(1)}¢, above the highest ${high}¢`;
    }
  }
  return null;
}

const mid = (q: { bid: number | null; ask: number | null } | null) => (q?.bid != null && q?.ask != null ? (q.bid + q.ask) / 2 : (q?.bid ?? q?.ask ?? null));

/** The table's columns that sort, and what each sorts by (null: no value, listed last either way). */
const SORTS = {
  symbol: (r: Row) => r.market.symbol,
  pick: (r: Row) => (r.ticked ? 1 : 0),
  sport: (r: Row) => groupLabel(r.market) || null,
  volume: (r: Row) => r.market.volume,
  volume5m: (r: Row) => r.market.volume_5m ?? 0,
  volatility: (r: Row) => r.market.volatility ?? 0,
  now: (r: Row) => (r.bid != null && r.ask != null ? (r.bid + r.ask) / 2 : (r.bid ?? r.ask)),
  kalshi: (r: Row) => mid(r.kalshi),
  poly: (r: Row) => mid(r.poly),
  breakeven: (r: Row) => r.breakeven,
  adjusted: (r: Row) => r.adjusted,
  buys: (r: Row) => r.restBuy?.price ?? (r.threshold == null ? null : -r.threshold),
  sells: (r: Row) => r.restSell?.price ?? r.threshold,
  fills: (r: Row) => r.tally?.fills ?? null,
  contracts: (r: Row) => r.tally?.contracts ?? null,
  gross: (r: Row) => r.tally?.gross ?? null,
  fees: (r: Row) => r.tally?.fees ?? null,
  net: (r: Row) => r.tally?.net ?? null,
  status: (r: Row) => r.status || null,
} satisfies Record<string, (r: Row) => string | number | null>;
type SortKey = keyof typeof SORTS;

/** The columns with resting orders: Buys at and Sells at are the resting orders on Polymarket. */
function REST_COLUMNS(columns: { key: SortKey; label: string; title?: string; width: number }[]) {
  return columns.filter((c) => c.key !== 'now').map((c) =>
    c.key === 'buys' ? { ...c, label: 'Poly buy order', title: "Its resting buy on Polymarket (YES), and the Kalshi price it's priced against", width: 8.5 }
      : c.key === 'sells' ? { ...c, label: 'Poly sell order', title: "Its resting sell on Polymarket (YES), and the Kalshi price it's priced against", width: 8.5 } : c);
}

/**
 * The auto trader tab: one on/off switch and one set of settings (contracts a trade, the edge wanted
 * beyond breakeven, and which markets: the most traded above a volume) for every market in the market
 * picker it trades. The server does the trading (trading/trading/auto_trader.py): once a market's K − P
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
        <label>Pick markets <select [value]="draft().rank_by ?? 'total'" (change)="editRank($event)" aria-label="How the markets are picked">
          @for (r of ranks; track r.value) {
            <option [value]="r.value" [title]="r.title" [selected]="(draft().rank_by ?? 'total') === r.value">{{ r.label }}</option>
          }
        </select></label>
        @if (!manual()) {
          <label>Top <input class="num" type="number" min="1" max="100" step="1" [value]="draft().top" (input)="edit('top', $event)" title="Trade this many of the top markets, at most" /></label>
          <label>Min volume <input class="num wide" type="number" min="0" step="1000" [value]="draft().min_volume" (input)="edit('min_volume', $event)" title="A market's Kalshi volume (contracts traded), at least" /></label>
        } @else {
          <span class="muted">Tick the markets to trade in the table's first column ({{ ticked().size }} ticked; each saved as it's ticked).</span>
        }
        <button type="submit" [disabled]="!changed() || busy()">Save</button>
        <span class="muted">Trading {{ selected().size }} market{{ selected().size === 1 ? '' : 's' }}</span>
        @if (error()) {
          <span class="error" role="alert">{{ error() }}</span>
        }
      </form>
      @if (resting()) {
        <p class="muted note">
          Resting orders (the settings tab's order type): a buy and a sell rest on Polymarket at Kalshi's price less Kalshi's fee and the
          settings tab's edge ({{ restEdge() }}¢), for each group's quantity (the settings tab). Poly buy order and Poly sell order show each market's resting orders on
          Polymarket now (YES), with the Kalshi price each is priced against. Each fill is hedged on Kalshi at once.
        </p>
      } @else {
      <p class="muted note">
        It buys the Kalshi − Polymarket spread once its ask is at or below −(adjusted breakeven + edge), and sells it once its bid is at or above
        +(adjusted breakeven + edge), for the quantity (the edge and quantity are each group's, on the settings tab), taking what's there and cancelling the rest. The adjusted breakeven is breakeven rounded
        out to a whole cent (0.0322 becomes 0.04 to sell at, −0.04 to buy at). Breakeven is both fees at the mids (the ladder's
        gold lines). Live, it waits for both platforms before trading a market again, needs 1 a contract free on both accounts (it never
        switches to paper), and stops if a leg doesn't fill or live trading goes off. Paper, a market trades at most once a second.
      </p>
      }

      <div class="tools">
        <input type="search" placeholder="Search markets" aria-label="Search markets" [value]="search()" (input)="search.set($any($event.target).value)" />
        <label>Group
          <select [value]="groupFilter()" (change)="groupFilter.set($any($event.target).value); subgroupFilter.set('')" aria-label="Show one group">
            <option value="" [selected]="!groupFilter()">all</option>
            @for (g of groupChoices(); track g) { <option [value]="g" [selected]="groupFilter() === g">{{ g }}</option> }
          </select>
        </label>
        @if (subgroupChoices().length > 1) {
          <label>League
            <select [value]="subgroupFilter()" (change)="subgroupFilter.set($any($event.target).value)" aria-label="Show one league">
              <option value="" [selected]="!subgroupFilter()">all</option>
              @for (g of subgroupChoices(); track g) { <option [value]="g" [selected]="subgroupFilter() === g">{{ g }}</option> }
            </select>
          </label>
        }
        <label><input type="checkbox" [checked]="onlyTraded()" (change)="onlyTraded.set($any($event.target).checked)" title="Only the markets it trades now (in the groups on in the settings tab). Untick to see every market in those groups." /> Trading only</label>
        <label><input type="checkbox" [checked]="onlyPnl()" (change)="onlyPnl.set($any($event.target).checked)" title="Only the markets with auto trades (of the P/L shown)" /> With P/L only</label>
        @if (outOfRange()) {
          <span class="muted" title="Their prices are outside the settings tab's price range (Which prices it quotes), so it doesn't trade them">{{ outOfRange() }} outside the price range hidden</span>
        }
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
        <div class="scroll" [style.--table-min]="tableWidth + 'rem'">
          <table>
            <colgroup>
              @for (c of columns; track c.key) { <col [style.width.rem]="widthOf(c)" /> }
            </colgroup>
            <thead>
              <tr>
                @for (c of columns; track c.key) {
                  <th scope="col" [class.name]="c.key === 'symbol' || c.key === 'sport' || c.key === 'status'" [class.tick]="c.key === 'pick'" [attr.aria-sort]="ariaSort(c.key)" [title]="c.title ?? ''">
                    <button type="button" class="sort" (click)="sortBy(c.key)" [title]="'Sort by ' + (c.title ?? c.label)">
                      {{ c.label }}<span class="arrowhead" aria-hidden="true">{{ sort()?.key === c.key ? (sort()!.up ? '▲' : '▼') : '' }}</span>
                    </button>
                    @if (c.key !== 'pick') {
                      <span class="grip" role="separator" aria-orientation="vertical" [attr.aria-label]="'Resize ' + c.label"
                            title="Drag to resize (double-click: back to its width)" (pointerdown)="startResize($event, c)"
                            (dblclick)="resetWidth(c.key)" (click)="$event.stopPropagation()"></span>
                    }
                  </th>
                }
              </tr>
            </thead>
            <tbody>
              @for (r of shown(); track r.market.symbol) {
                @let threshold = r.threshold;
                @let act = state()?.activity?.[r.market.symbol];
                <tr [class.armed]="r.traded" [class.picked]="picked() === r.market.symbol" [attr.aria-selected]="picked() === r.market.symbol"
                  (click)="pick(r.market.symbol)">
                  @if (manual()) {
                    <td class="tick" (click)="$event.stopPropagation()">
                      <input type="checkbox" [checked]="r.ticked" [disabled]="busy()" (change)="tick(r.market.symbol, $any($event.target).checked)" [attr.aria-label]="'Trade ' + r.market.symbol" />
                    </td>
                  }
                  <th scope="row" class="name" [title]="r.market.symbol + ' · ' + r.market.kind + startLine(r.market)">
                    <button type="button" class="link" (click)="open.emit(r.market.symbol)" [title]="'Show ' + r.market.symbol + ' on the trading screen' + startLine(r.market)">{{ r.market.symbol }}</button>
                    <span class="muted kind">{{ r.market.kind }}</span>
                  </th>
                  <td class="name sport" [title]="groupLabel(r.market)">{{ groupLabel(r.market) || '–' }}</td>
                  <td>{{ r.market.volume | number: '1.0-0' }}</td>
                  <td [title]="volumeSplit(r.market)">{{ (r.market.volume_5m ?? 0) | number: '1.0-0' }}</td>
                  <td title="Cents its mid moved over the last hour, all its moves added up">{{ (r.market.volatility ?? 0) | number: '1.0-1' }}</td>
                  @if (!resting()) {
                    <td>{{ r.bid == null && r.ask == null ? (r.traded ? 'waiting for prices' : 'not streaming') : price(r.bid) + ' / ' + price(r.ask) }}</td>
                  }
                  <td>{{ book(r.kalshi, r.traded) }}</td>
                  <td>{{ book(r.poly, r.traded) }}</td>
                  <td>{{ r.breakeven == null ? '–' : price(r.breakeven, false) }}</td>
                  <td>{{ r.adjusted == null ? '–' : price(r.adjusted, false) }}</td>
                  @if (resting()) {
                    <td [title]="restTitle(r.restBuy)">{{ restText(r.restBuy) }}</td>
                    <td [title]="restTitle(r.restSell)">{{ restText(r.restSell) }}</td>
                  } @else {
                  <td [class.hit]="threshold != null && r.ask != null && r.ask <= -threshold + 1e-9">{{ threshold == null ? '–' : price(-threshold) }}</td>
                  <td [class.hit]="threshold != null && r.bid != null && r.bid >= threshold - 1e-9">{{ threshold == null ? '–' : price(threshold) }}</td>
                  }
                  <td>{{ r.tally?.fills ?? '' }}</td>
                  <td>{{ r.tally ? (r.tally.contracts | number: '1.0-0') : '' }}</td>
                  <td [class.pos]="(r.tally?.gross ?? 0) > 0" [class.neg]="(r.tally?.gross ?? 0) < 0">{{ r.tally ? (r.tally.gross | number: '1.2-2') : '' }}</td>
                  <td>{{ r.tally ? (r.tally.fees | number: '1.2-2') : '' }}</td>
                  <td [class.pos]="(r.tally?.net ?? 0) > 0" [class.neg]="(r.tally?.net ?? 0) < 0">{{ r.tally ? (r.tally.net | number: '1.2-2') : '' }}</td>
                  <td class="name status" [title]="act?.pending ? 'waiting for both platforms' : (act?.note ?? '')">
                    @if (act?.pending) { <span class="pending">waiting for both platforms</span> }
                    @else if (act?.note) { {{ act!.note }} }
                    @if (act?.last_at) { <span class="muted"> · {{ act!.last_at | date: 'h:mm:ss a' }}</span> }
                  </td>
                </tr>
                @if (picked() === r.market.symbol) {
                  @let trades = tradesOf().get(r.market.symbol) ?? [];
                  <tr class="trades-row">
                    <td [attr.colspan]="columns.length">
                      @if (trades.length) {
                        <table class="trades">
                          <thead>
                            <tr>
                              <th scope="col" class="name">Time</th><th scope="col">Side</th><th scope="col">Qty</th>
                              <th scope="col" title="The K − P spread it traded at">Spread</th>
                              <th scope="col" title="The book's best price when the order was sent">Sent at</th>
                              <th scope="col">Kalshi leg</th><th scope="col">Polymarket leg</th>
                              <th scope="col" title="Paper latency: how long the order took to reach the book">Delay</th>
                              <th scope="col">Fees</th><th scope="col">Net P/L</th>
                            </tr>
                          </thead>
                          <tbody>
                            @for (f of trades; track f.trade_id ?? $index) {
                              <tr>
                                <td class="name">{{ f.at | date: 'MMM d, h:mm:ss a' }}</td>
                                <td [class.pos]="f.side === 'buy'" [class.neg]="f.side === 'sell'">{{ f.side === 'buy' ? 'Buy' : 'Sell' }}</td>
                                <td>{{ f.quantity | number: '1.0-2' }}</td>
                                <td>{{ price(f.price) }}</td>
                                <td>{{ price(f.arrival ?? null) }}</td>
                                @for (platform of platforms; track platform) {
                                  @let leg = legOf(f, platform);
                                  <td [title]="leg?.message ?? ''">{{ leg ? legText(leg) : '–' }}</td>
                                }
                                <td>{{ f.delay_ms == null ? '–' : f.delay_ms + ' ms' }}</td>
                                <td>{{ f.fees | number: '1.2-2' }}</td>
                                <td [class.pos]="f.net_pnl > 0" [class.neg]="f.net_pnl < 0">{{ f.net_pnl | number: '1.2-2' }}</td>
                              </tr>
                            }
                          </tbody>
                        </table>
                        @if (trades.length >= tradesShown) {
                          <p class="muted more">The latest {{ tradesShown }} shown.</p>
                        }
                      } @else {
                        <p class="muted none">No {{ pnlMode() }} auto trades of this market among the recent fills. The page keeps the latest {{ maxFills }}.</p>
                      }
                    </td>
                  </tr>
                }
              } @empty {
                <tr><td [attr.colspan]="columns.length" class="muted">{{ manual() && onlyTraded() && !ticked().size ? 'Nothing ticked yet: untick Trading only to see every market, then tick the ones to trade.' : search() || onlyTraded() || groupFilter() || onlyPnl() ? 'No markets match.' : 'No markets yet: the market picker lists them once the games load.' }}</td></tr>
              }
            </tbody>
            @if (totals(); as t) {
              <tfoot>
                @let l = listedTotals();
                <tr>
                  <th scope="row" class="name" [attr.colspan]="columns.length - 6">The {{ shown().length }} markets listed ({{ pnlMode() }}, every trade on them)</th>
                  <td>{{ l.fills }}</td>
                  <td>{{ l.contracts | number: '1.0-0' }}</td>
                  <td [class.pos]="l.gross > 0" [class.neg]="l.gross < 0">{{ l.gross | number: '1.2-2' }}</td>
                  <td>{{ l.fees | number: '1.2-2' }}</td>
                  <td [class.pos]="l.net > 0" [class.neg]="l.net < 0">{{ l.net | number: '1.2-2' }}</td>
                  <td></td>
                </tr>
                <tr class="all-time">
                  <th scope="row" class="name" [attr.colspan]="columns.length - 6"
                      title="Every auto trade of this mode since the paper reset (live: ever), on any market, finished games included: not today's (that's at the top of the page)">All markets, all time ({{ pnlMode() }}), finished games included</th>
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
    label.unused { opacity: 0.5; }
    .auto { display: grid; gap: 0.6rem; margin-top: 1rem; font-size: 0.8125rem; }
    .head, .settings { display: flex; flex-wrap: wrap; align-items: center; gap: 0.5rem 1rem; }
    .toggle { position: relative; display: inline-flex; gap: 0.6rem; align-items: center; padding: 0.35rem 0.8rem 0.35rem 0.5rem; border: 1px solid var(--line); border-radius: 999px; cursor: pointer; user-select: none; }
    .toggle input { position: absolute; inset: 0; width: 100%; height: 100%; margin: 0; opacity: 0; cursor: pointer; }
    .toggle input:disabled { cursor: not-allowed; }
    .toggle:has(input:disabled) { opacity: 0.55; }
    .track { position: relative; flex: none; width: 2.9rem; height: 1.5rem; border-radius: 999px; background: color-mix(in srgb, var(--muted) 45%, transparent); transition: background 0.15s; }
    .knob { position: absolute; top: 0.15rem; left: 0.15rem; width: 1.2rem; height: 1.2rem; border-radius: 50%; background: #fff; box-shadow: 0 1px 3px rgb(0 0 0 / 40%); transition: transform 0.15s; }
    .toggle.on .track { background: #2e9e5b; }
    .toggle.on .knob { transform: translateX(1.4rem); }
    .toggle:has(input:focus-visible) .track { outline: 2px solid var(--accent); outline-offset: 2px; }
    .toggle-text { display: grid; line-height: 1.15; }
    .toggle-text strong { font-size: 0.85rem; letter-spacing: 0.02em; }
    .toggle-text small { color: var(--muted); font-size: 0.7rem; }
    .toggle.on { border-color: #2e9e5b; }
    .toggle.on strong, .toggle.on.live small { color: #2e9e5b; }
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
    /* Fixed column widths (see columns): the table doesn't reflow as prices, notes and markets change; what doesn't
       fit is cut short with an ellipsis (hover for all of it), and a narrow window scrolls sideways. */
    table { width: 100%; min-width: var(--table-min); table-layout: fixed; border-collapse: collapse; font-size: 0.75rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 0.25rem 0.5rem; border-bottom: 1px solid var(--line); text-align: right; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    thead th { position: sticky; top: 0; z-index: 1; background: var(--surface); color: var(--muted); font-weight: 600; }
    tfoot th, tfoot td { background: var(--surface); font-weight: 700; border-top: 1px solid var(--line); }
    tfoot { position: sticky; bottom: 0; }
    tfoot tr.all-time th, tfoot tr.all-time td { font-weight: 400; color: var(--muted); }
    th[scope='row'] { font-weight: 400; }
    .name { text-align: left; }
    tr.armed { background: color-mix(in srgb, var(--accent) 8%, transparent); }
    tbody tr { cursor: pointer; }
    tbody tr:hover { background: color-mix(in srgb, var(--accent) 14%, transparent); }
    tbody tr.picked, tbody tr.picked:hover { background: color-mix(in srgb, var(--accent) 26%, transparent); box-shadow: inset 3px 0 0 var(--accent); }
    thead th { position: sticky; }
    .grip { position: absolute; top: 0; right: 0; bottom: 0; width: 6px; cursor: col-resize; touch-action: none; }
    .grip:hover, .grip.on { background: color-mix(in srgb, var(--accent) 45%, transparent); }
    .sort { padding: 0; border: 0; background: none; color: inherit; font: inherit; font-weight: 600; cursor: pointer; white-space: nowrap; }
    .sort:hover { color: var(--text); }
    .sort:focus-visible { outline: 2px solid var(--accent); }
    .arrowhead { display: inline-block; min-width: 0.8em; margin-left: 0.2em; font-size: 0.6rem; }
    .link { padding: 0; border: 0; background: none; color: var(--text); font: inherit; cursor: pointer; text-align: left; }
    .link:hover { color: var(--accent); text-decoration: underline; }
    .kind { margin-left: 0.4rem; font-size: 0.7rem; }
    th.tick, td.tick { text-align: center; padding: 0.25rem 0.2rem; cursor: default; }
    td.tick input { margin: 0; cursor: pointer; }
    input.num { width: 4.5rem; padding: 0.1rem 0.3rem; border: 1px solid var(--line); border-radius: 4px; background: var(--bg); color: var(--text); font: inherit; text-align: right; }
    input.num.wide { width: 6.5rem; }
    .hit { color: var(--accent); font-weight: 700; }
    .pos { color: #2e9e5b; }
    .neg { color: #e34948; }

    .pending { color: #d4a017; }
    /* A clicked market's auto trades, in rows beneath it */
    tr.trades-row, tr.trades-row:hover { background: color-mix(in srgb, var(--accent) 6%, transparent); cursor: default; }
    tr.trades-row > td { padding: 0.3rem 0.5rem 0.6rem 1.5rem; text-align: left; box-shadow: inset 3px 0 0 var(--accent); }
    table.trades { width: auto; min-width: 0; table-layout: auto; }
    table.trades th, table.trades td { padding: 0.15rem 0.6rem; overflow: visible; }
    table.trades thead th { position: static; background: none; }
    table.trades tbody tr { cursor: default; }
    table.trades tbody tr:hover { background: none; }
    .none, .more { margin: 0.2rem 0; font-size: 0.72rem; }
  `,
})
export class AutoTraderView implements OnInit {
  /** The auto trader as the server last sent it (with the paper state). */
  readonly state = input<AutoState | null>(null);
  /** The settings tab's order type ("ioc" or "rest"), its resting edge (cents), and the resting orders up now. */
  readonly orderType = input<string>('ioc');
  readonly restEdge = input<number>(3);
  readonly restingState = input<RestingState | null>(null);
  /** The settings tab's settings: its price range (and each group's own) hides markets outside it. */
  readonly options = input<TradingOptions | null>(null);
  /** The settings a market's group trades under: the group's own values over the rest. */
  private optionsFor(market: AutoMarket): Partial<TradingOptions> | null {
    const options = this.options();
    const group = groupOf(market);
    return options && group ? { ...options, ...(options.group_options?.[group] ?? {}) } as Partial<TradingOptions> : options;
  }
  /** The markets whose prices are outside the settings tab's price range now: left out of the table. */
  private readonly outside = computed(() => {
    const out = new Set<string>();
    for (const m of this.markets()) {
      const snapshot = this.snapshots().get(m.symbol);
      if (snapshot && outsideRange(this.optionsFor(m), { Kalshi: quoteOf(snapshot, 'Kalshi'), Polymarket: quoteOf(snapshot, 'Polymarket') })) {
        out.add(m.symbol);
      }
    }
    return out;
  });
  protected readonly outOfRange = computed(() => this.outside().size);
  protected readonly resting = computed(() => this.orderType() === 'rest');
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
  protected readonly onlyPnl = signal(false);
  /** The Group and League filters ('': all). */
  protected readonly groupFilter = signal('');
  protected readonly subgroupFilter = signal('');
  protected readonly groupChoices = computed(() =>
    [...new Set(this.markets().map((m) => { const g = groupOf(m); return g ? GROUP_NAMES[g] : ''; }).filter(Boolean))]);
  protected readonly subgroupChoices = computed(() => {
    const group = this.groupFilter();
    return group ? [...new Set(this.markets().filter((m) => GROUP_NAMES[groupOf(m) ?? ''] === group).map(subgroupOf).filter(Boolean))].sort() : [];
  });
  protected readonly ranks = RANKS;
  /** Picking the markets by hand (as saved). */
  protected readonly manual = computed(() => this.current().rank_by === 'manual');
  protected readonly ticked = computed(() => new Set(this.current().manual ?? []));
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
    return !!e && (e.min_volume !== c.min_volume || e.top !== c.top
      || (e.rank_by ?? 'total') !== (c.rank_by ?? 'total'));
  });
  protected readonly groupLabel = groupLabel;
  protected readonly selected = computed(() => new Set(this.state()?.selected ?? []));
  /** The row clicked: highlighted, with its auto trades in rows beneath it; clicking it again closes it. */
  protected readonly picked = signal<string | null>(null);
  /** Every fill on the page (the latest MAX_FILLS): a clicked market's auto trades come from these. */
  readonly fills = input<PaperFill[]>([]);
  protected readonly platforms = ['Kalshi', 'Polymarket'];
  protected readonly maxFills = 500; // the server sends the latest 500 fills (paper_trading.MAX_FILLS)
  protected readonly tradesShown = 50;
  /** Each market's auto trades (paper or live, as the P/L shown), newest first, at most tradesShown. */
  protected readonly tradesOf = computed(() => {
    const live = this.pnlMode() === 'live';
    const bySymbol = new Map<string, PaperFill[]>();
    for (let i = this.fills().length - 1; i >= 0; i--) {
      const f = this.fills()[i];
      if (!f.auto || !!f.live !== live) {
        continue;
      }
      const list = bySymbol.get(f.symbol) ?? [];
      if (list.length < this.tradesShown) {
        list.push(f);
        bySymbol.set(f.symbol, list);
      }
    }
    return bySymbol;
  });

  /** The market cell's hover line: when its event starts (Bitcoin's: when it settles), in this computer's time. */
  protected startLine(market: AutoMarket): string {
    if (!market.start) {
      return '\nStart time not known';
    }
    const when = new Date(market.start).toLocaleString([], { weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit', timeZoneName: 'short' });
    return `\n${market.group === BTC ? 'Settles' : 'Starts'} ${when}`;
  }

  protected readonly sportOf = sportOf;

  protected legOf(fill: PaperFill, platform: string): PaperLeg | undefined {
    return fill.legs.find((leg) => leg.platform === platform);
  }

  /** A leg: bought or sold YES at its price in cents, and for a live leg anything but filled (e.g. partial). */
  protected legText(leg: PaperLeg): string {
    const text = `${leg.action === 'buy' ? 'B' : 'S'} ${(leg.price * 100).toFixed(1).replace(/\.0$/, '')}¢`;
    return leg.status && leg.status !== 'paper' && leg.status !== 'filled' ? `${text} (${leg.status})` : text;
  }

  protected pick(symbol: string): void {
    this.picked.update((current) => (current === symbol ? null : symbol));
  }
  protected readonly offWhy = computed(() => {
    const groups = Object.values(this.options()?.group_options ?? {});
    if (this.current().quantity < 1 && !groups.some((g) => ((g as { quantity?: number }).quantity ?? 0) >= 1)) {
      return 'Set a quantity on the settings tab first.';
    }
    return this.selected().size ? '' : this.manual() ? 'Tick the markets to trade in the table first.' : 'No markets match the volume yet.';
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

  /** The server's P/L by market (paper or live, as shown) with each market's open positions marked at today's prices:
   * the open P/L of its auto trades on the page (markFill), which the server's running totals don't move with. */
  protected readonly talliesNow = computed<Record<string, AutoTally>>(() => {
    const live = this.pnlMode() === 'live';
    const tallies = { ...(this.state()?.pnl?.[this.pnlMode()] ?? {}) };
    for (const f of this.fills()) {
      if (f.auto && !!f.live === live && f.open_pnl && tallies[f.symbol]) {
        const t = tallies[f.symbol];
        tallies[f.symbol] = { ...t, gross: t.gross + f.open_pnl, net: t.net + f.open_pnl };
      }
    }
    return tallies;
  });

  protected readonly rows = computed<Row[]>(() => {
    const words = this.search().trim().toLowerCase().split(/\s+/).filter(Boolean);
    const selected = this.selected();
    const order = new Map((this.state()?.selected ?? []).map((s, i) => [s, i]));
    const tallies = this.talliesNow();
    const activity = this.state()?.activity ?? {};
    const quotes = new Map((this.restingState()?.quotes ?? []).filter((q) => q.state !== 'done').map((q) => [`${q.symbol}|${q.action}`, q]));
    const outside = this.outside();
    const ticked = this.ticked();
    const group = this.groupFilter();
    const subgroup = this.subgroupFilter();
    const rows: Row[] = this.markets()
      // picking by hand with nothing ticked yet: every market, to tick
      .filter((m) => !this.onlyTraded() || (this.manual() && !ticked.size) || selected.has(m.symbol) || (this.manual() && ticked.has(m.symbol)))
      .filter((m) => words.every((w) => `${m.symbol} ${m.title} ${m.kind ?? ''} ${groupLabel(m)}`.toLowerCase().includes(w)))
      .filter((m) => !group || GROUP_NAMES[groupOf(m) ?? ''] === group)
      .filter((m) => !subgroup || subgroupOf(m) === subgroup)
      .filter((m) => !this.onlyPnl() || !!tallies[m.symbol])
      .filter((m) => !outside.has(m.symbol) || ticked.has(m.symbol))
      .map((market) => {
        const snapshot = this.snapshots().get(market.symbol);
        const book = snapshot ? spreadBook(snapshot, 'Kalshi', 'Polymarket') : null;
        const breakeven = snapshot ? breakevenFee(quoteOf(snapshot, 'Kalshi'), quoteOf(snapshot, 'Polymarket'), market.fees) : null;
        const act = activity[market.symbol];
        return {
          market,
          traded: selected.has(market.symbol),
          ticked: ticked.has(market.symbol),
          bid: book?.bid.price ?? null,
          ask: book?.ask.price ?? null,
          breakeven,
          adjusted: breakeven == null ? null : adjustedBreakeven(breakeven),
          tally: tallies[market.symbol] ?? null,
          threshold: breakeven == null || this.resting() ? null : Math.round((adjustedBreakeven(breakeven) + this.edgeOf(market)) * 10_000) / 10_000,
          kalshi: snapshot ? quoteOf(snapshot, 'Kalshi') : null,
          poly: snapshot ? quoteOf(snapshot, 'Polymarket') : null,
          restBuy: quotes.get(`${market.symbol}|buy`) ?? null,
          restSell: quotes.get(`${market.symbol}|sell`) ?? null,
          status: act?.pending ? 'waiting for both platforms' : (act?.note ?? ''),
        };
      });
    const sort = this.sort();
    if (!sort) {
      // the markets it trades first, most traded first (by the volume it ranks by)
      const rank = this.current().rank_by;
      return rows.sort((a, b) => (order.get(a.market.symbol) ?? 1e9) - (order.get(b.market.symbol) ?? 1e9)
        || (rank === '5m' ? (b.market.volume_5m ?? 0) - (a.market.volume_5m ?? 0) : 0)
        || (rank === 'volatility' ? (b.market.volatility ?? 0) - (a.market.volatility ?? 0) : 0) || b.market.volume - a.market.volume);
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

  /** The columns' widths added up: the table's narrowest. */
  protected get tableWidth(): number {
    return this.columns.reduce((sum, c) => sum + this.widthOf(c), 0);
  }

  /** Column widths dragged to (rem), by column, kept in this browser. */
  protected readonly widths = signal<Record<string, number>>(readWidths());

  protected widthOf(c: { key: string; width: number }): number {
    return this.widths()[c.key] ?? c.width;
  }

  /** Drag a column's right edge to resize it (at least 2rem). */
  protected startResize(event: PointerEvent, c: { key: string; width: number }): void {
    event.preventDefault();
    event.stopPropagation();
    const grip = event.target as HTMLElement;
    const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16;
    const startX = event.clientX;
    const start = this.widthOf(c);
    grip.classList.add('on');
    grip.setPointerCapture?.(event.pointerId);
    const move = (e: PointerEvent) => {
      const width = Math.max(2, Math.round((start + (e.clientX - startX) / rem) * 4) / 4);
      this.widths.update((w) => ({ ...w, [c.key]: width }));
    };
    const up = () => {
      grip.classList.remove('on');
      grip.removeEventListener('pointermove', move);
      grip.removeEventListener('pointerup', up);
      grip.removeEventListener('pointercancel', up);
      saveWidths(this.widths());
    };
    grip.addEventListener('pointermove', move);
    grip.addEventListener('pointerup', up);
    grip.addEventListener('pointercancel', up);
  }

  protected resetWidth(key: string): void {
    this.widths.update((w) => {
      const { [key]: _, ...rest } = w;
      return rest;
    });
    saveWidths(this.widths());
  }

  /** A resting order in its cell: its price on Polymarket (YES), the Kalshi price it's against, and if not resting yet, why. */
  protected restText(q: RestingQuote | null): string {
    if (!q) {
      return '–';
    }
    return `${q.price.toFixed(2)} (K ${q.kalshi_price.toFixed(2)})${q.state === 'resting' ? '' : ' ' + q.state}`;
  }

  protected restTitle(q: RestingQuote | null): string {
    return q ? `${q.action === 'buy' ? 'Buying' : 'Selling'} ${q.quantity - q.filled} YES on Polymarket at ${q.price.toFixed(2)}, priced against Kalshi's ${q.kalshi_price.toFixed(2)} (${q.state}${q.live ? '' : ', paper'})`
      : 'No resting order now';
  }

  /** Each column, with its fixed width in rem (the table never resizes to its contents). */
  protected get columns(): { key: SortKey; label: string; title?: string; width: number }[] {
    const columns = this.resting() ? REST_COLUMNS(this.iocColumns) : this.iocColumns;
    return this.manual() ? [{ key: 'pick', label: '✓', title: 'Ticked to trade', width: 2 }, ...columns] : columns;
  }

  private readonly iocColumns: { key: SortKey; label: string; title?: string; width: number }[] = [
    { key: 'symbol', label: 'Market', width: 16 },
    { key: 'sport', label: 'Group', title: "The market's instrument group and league (Bitcoin: which of its markets)", width: 9.5 },
    { key: 'volume', label: 'Total volume', title: "Kalshi's volume: contracts traded since the market opened", width: 6.5 },
    { key: 'volume5m', label: '5m volume', title: 'Contracts traded in the last 5 minutes, Kalshi + Polymarket (hover a cell for each)', width: 6 },
    { key: 'volatility', label: 'Volatility', title: "Cents the market's mid moved over the last hour, all its moves added up", width: 5.5 },
    { key: 'now', label: 'K − P now', title: 'The Kalshi − Polymarket book now: bid / ask (sorts by the middle)', width: 8.5 },
    { key: 'kalshi', label: 'Kalshi bid / ask', title: "Kalshi's best bid and ask now, YES (sorts by the middle)", width: 8 },
    { key: 'poly', label: 'Poly bid / ask', title: "Polymarket's best bid and ask now, YES (sorts by the middle)", width: 8 },
    { key: 'breakeven', label: 'Breakeven', title: "Both platforms' fees for a contract at the mids", width: 6.5 },
    { key: 'adjusted', label: 'Adj. breakeven', title: 'Breakeven rounded out to a whole cent: up when selling at a positive price, down when buying at a negative one', width: 7.5 },
    { key: 'buys', label: 'Buys at', title: 'It buys once the ask is at or below this', width: 5.5 },
    { key: 'sells', label: 'Sells at', title: 'It sells once the bid is at or above this', width: 5.5 },
    { key: 'fills', label: 'Fills', title: "Its auto trades' fills", width: 4 },
    { key: 'contracts', label: 'Contracts', width: 6 },
    { key: 'gross', label: 'Gross P/L', width: 6 },
    { key: 'fees', label: 'Fees', width: 4.5 },
    { key: 'net', label: 'Net P/L', width: 5.5 },
    { key: 'status', label: 'Status', width: 22 },
  ];
  /** The column sorted by and which way (none: the markets it trades first, most traded first). */
  protected readonly sort = signal<{ key: SortKey; up: boolean } | null>(null);

  /** A header click: sort by it (names A to Z first, numbers biggest first), again to turn it round, a third time to stop. */
  protected sortBy(key: SortKey): void {
    const now = this.sort();
    const first = key === 'symbol' || key === 'status' || key === 'sport';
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
  /** The P/L of the markets listed (as filtered), added up: the rows above the summary. */
  protected readonly listedTotals = computed<AutoTally>(() =>
    this.shown().reduce(
      (t, r) => (r.tally ? { fills: t.fills + r.tally.fills, contracts: t.contracts + r.tally.contracts, gross: t.gross + r.tally.gross,
        fees: t.fees + r.tally.fees, net: t.net + r.tally.net } : t),
      { fills: 0, contracts: 0, gross: 0, fees: 0, net: 0 },
    ));
  /** Every market's P/L (of the mode shown), not just the rows listed. */
  protected readonly totals = computed<AutoTally | null>(() => {
    const all = Object.values(this.talliesNow());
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

  protected editRank(event: Event): void {
    const value = (event.target as HTMLSelectElement).value as RankBy;
    this.edits.set({ ...this.draft(), rank_by: RANKS.some((r) => r.value === value) ? value : 'total' });
  }

  /** Tick a market to trade, or untick it (picking by hand): saved at once. */
  protected async tick(symbol: string, on: boolean): Promise<void> {
    const manual = new Set(this.current().manual ?? []);
    if (on) {
      manual.add(symbol);
    } else {
      manual.delete(symbol);
    }
    const c = this.current();
    await this.put({ min_volume: c.min_volume, top: c.top, rank_by: 'manual', manual: [...manual] });
  }

  /** The edge (dollars) an IOC trade in this market wants: its group's own (the settings tab, cents), or the auto trader's. */
  private edgeOf(market: AutoMarket): number {
    const own = this.optionsFor(market)?.edge_cents;
    return own == null ? this.current().edge : own / 100;
  }

  /** A market's 5-minute volume on each platform, for its cell's title. */
  protected volumeSplit(market: AutoMarket): string {
    const by = market.volume_5m_by ?? {};
    return `Last 5 minutes: Kalshi ${Math.round(by['Kalshi'] ?? 0).toLocaleString()} · Polymarket ${Math.round(by['Polymarket'] ?? 0).toLocaleString()}`;
  }

  protected async saveSettings(): Promise<void> {
    const settings = this.draft();
    this.busy.set(true);
    this.error.set('');
    try {
      const response = await fetch('/api/predictions/trading/auto/settings', {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        // the quantity and edge are set on the settings tab now
        body: JSON.stringify({ min_volume: settings.min_volume, top: settings.top, rank_by: settings.rank_by ?? 'total' }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error(typeof body.detail === 'string' ? body.detail : `HTTP ${response.status}`);
      }
      this.edits.set(null);
      if (settings.rank_by === 'manual' && !(this.current().manual ?? []).length) {
        this.onlyTraded.set(false); // nothing ticked yet: every market, to tick
      }
    } catch (error) {
      this.error.set(`Couldn't save the settings: ${(error as Error).message}`);
    } finally {
      this.busy.set(false);
    }
  }

  private async put(settings: Partial<AutoSettings>): Promise<void> {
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
    } catch (error) {
      this.error.set(`Couldn't save the markets ticked: ${(error as Error).message}`);
    } finally {
      this.busy.set(false);
    }
  }

  protected async setOn(on: boolean, box: HTMLInputElement): Promise<void> {
    if (on && this.mode() === 'live') {
      const s = this.current();
      const count = this.selected().size;
      if (!confirm(`Turn the auto trader on, live? It will send real orders to Kalshi and Polymarket by itself on ${count} market${count === 1 ? '' : 's'}, ${s.quantity} contracts a trade (or each group's own, on the settings tab), again and again while their prices are past the adjusted breakeven + the edge.`)) {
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
  /** A platform's bid / ask (YES), or why there's none. */
  protected book(q: { bid: number | null; ask: number | null } | null, traded: boolean): string {
    if (!q || (q.bid == null && q.ask == null)) {
      return traded ? 'waiting' : '–';
    }
    return `${this.price(q.bid, false)} / ${this.price(q.ask, false)}`;
  }

  protected price(value: number | null, signed = true): string {
    if (value == null) {
      return '–';
    }
    const text = value.toFixed(4).replace(/(\.\d\d\d?)0+$/, '$1').replace(/(\.\d\d)0$/, '$1');
    return signed && value > 0 ? `+${text}` : text;
  }
}
