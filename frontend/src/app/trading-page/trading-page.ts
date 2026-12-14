import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, effect, inject, OnDestroy, OnInit, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { MarketSnapshot, MarketStream } from '../shared/markets/market-stream';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { SiteNav } from '../site-nav/site-nav';
import { GameInfo } from '../predictions-page/predictions-page';
import { BOOKS, BookId, PaperOrder, PaperState, signedCents, spreadBook } from '../predictions-page/paper';
import { signedDollars } from '../predictions-page/paper-fills';
import { accountRow } from '../predictions-page/paper-summary';
import { BookDepth, DepthLadder, LadderOrder, LastTrade } from './depth-ladder';
import { GameScore, scoreLine, timeLine } from './game-score';
import { ExtraMarket, ExtraList, MarketPicker } from './market-picker';
import { GridInstrument } from './orders-grid';
import { Funds, SprayOrder, sprayPlan, SprayTable, SprayTicket, sidesOverlap } from './spray-table';
import { TradeAnalytics } from './trade-analytics';
import { AutoTraderView } from './auto-trader';
import { PositionsView } from './positions-view';
import { TradesView } from './trades-view';
import { ExchangeOrdersView } from './exchange-orders';
import { OrdersSent } from './orders-sent';
import { OUTRIGHT_PLATFORMS, OutrightHint, OutrightLadder, OutrightPlatform } from './outright-ladder';
import { SettingsView } from './settings-view';
import { GroupPicker, picked } from './group-picker';
import { LatencyView } from './latency-view';
import { RecorderView } from './recorder-view';
import { BacktestView, Suggestion } from './backtest-view';
import { dayKey, fillGroups } from './analytics-stats';
import { XYChart, XYPoint } from './xy-chart';
import { CandleSeries, ChartLevel, ChartOrder, LineSeries, TimeChart } from './time-chart';
import {
  ColumnLayout, Layout, loadLayout, movePanel, PanelId, PANELS, resizeColumns, resizePanel, saveLayout, defaultLayout, toggleCollapsed,
} from './trading-layout';
import { asKalshiFirst, breakevenFee, estimate, feeGuard, exchangePnl, legQuantity, lockedPnl, markFill, working, mid, PricePoint, quoteOf, rangePrices, reserved, settledResults, unsettled, withSettlements } from './trading-stats';

const PLATFORMS = ['Kalshi', 'Polymarket'];
const LEVELS = 50; // each platform's levels asked for: enough to fill the ladder's 40 cents
const DEPTH_MS = 1000; // how often to ask for the order books
const DEPTH_RETRY_MS = 15_000; // how long to wait after the server had none for a contract
const LIVE_POINT_MS = 1000; // at most one live price point a second
const BLUE = '#2a78d6'; // bids, and a rising candle
const RED = '#e34948'; // asks, and a falling candle
const VIOLET = '#6250d6';
const GOLD = '#d4a017';

/** The screen's name in ASCII art: heavy letters built from '#' (figlet's "banner3" style). */
const LOGO = String.raw` ######  ########  ########  ########    ###    ########     ######## ########     ###    ########  #### ##    ##  ######
##    ## ##     ## ##     ## ##         ## ##   ##     ##       ##    ##     ##   ## ##   ##     ##  ##  ###   ## ##    ##
##       ##     ## ##     ## ##        ##   ##  ##     ##       ##    ##     ##  ##   ##  ##     ##  ##  ####  ## ##
 ######  ########  ########  ######   ##     ## ##     ##       ##    ########  ##     ## ##     ##  ##  ## ## ## ##   ###
      ## ##        ##   ##   ##       ######### ##     ##       ##    ##   ##   ######### ##     ##  ##  ##  #### ##    ##
##    ## ##        ##    ##  ##       ##     ## ##     ##       ##    ##    ##  ##     ## ##     ##  ##  ##   ### ##    ##
 ######  ##        ##     ## ######## ##     ## ########        ##    ##     ## ##     ## ########  #### ##    ##  ######`;

/** The prices chart: each platform's bid and ask (Kalshi solid, Polymarket dashed); candles of their mids. */
const PRICE_LINES: LineSeries[] = [
  { key: 'kb', label: 'Kalshi bid', color: BLUE, read: (p) => p[3] },
  { key: 'ka', label: 'Kalshi ask', color: RED, read: (p) => p[4] },
  { key: 'pb', label: 'Poly bid', color: BLUE, dash: '4 3', read: (p) => p[5] },
  { key: 'pa', label: 'Poly ask', color: RED, dash: '4 3', read: (p) => p[6] },
];
const PRICE_CANDLES: CandleSeries[] = [
  { key: 'k', label: 'Kalshi mid', up: BLUE, down: RED, read: (p) => p[1] },
  { key: 'p', label: 'Poly mid', up: VIOLET, down: '#c2410c', read: (p) => p[2] },
];
/** The spread chart: the Kalshi − Polymarket book's bid (Kalshi bid − Poly ask), ask (Kalshi ask −
 * Poly bid) and mid; candles of the mid. */
const diff = (a: number | null | undefined, b: number | null | undefined) => (a == null || b == null ? null : Math.round((a - b) * 1e6) / 1e6);
const SPREAD_LINES: LineSeries[] = [
  { key: 'bid', label: 'Bid', color: BLUE, read: (p) => diff(p[3], p[6]) },
  { key: 'ask', label: 'Ask', color: RED, read: (p) => diff(p[4], p[5]) },
  { key: 'mid', label: 'Mid', color: VIOLET, dash: '4 3', read: (p) => diff(p[1], p[2]) },
];
const SPREAD_CANDLES: CandleSeries[] = [{ key: 'mid', label: 'K − P mid', up: BLUE, down: RED, read: (p) => diff(p[1], p[2]) }];

interface Depth {
  symbol: string;
  platforms?: Partial<Record<'Kalshi' | 'Polymarket', BookDepth>>;
  books: Record<BookId, BookDepth>;
  full_depth: string[];
  last?: LastTrade;
}

/** Orders placed at once by the range tab (the server takes up to 200). */
const MAX_RANGE = 100;

/** A game that finished in the last day, with its final score. */
type ExpiredGame = GameInfo & { volume?: number; expired: true; score: GameScore | null; expired_at: string };

/** Sent when a platform's prices have been down for a few seconds and the working orders were cancelled. */
interface PlatformAlert {
  platform: string;
  message: string;
  cancelled: number;
  auto_stopped?: boolean;
  at: string;
}

interface RangeTicket {
  /** both: a range of buys and a range of sells at once (see `both`). */
  side: 'buy' | 'sell' | 'both';
  fromCents: number | null;
  toCents: number | null;
  stepCents: number | null;
  quantity: number;
  clip: number | null;
}

/** A clip to send: none unless it's above 0 and less than the quantity (then all of it works at once). */
function clipOf(clip: number | null, quantity: number): number | null {
  const n = Number(clip);
  return clip != null && n > 0 && n < quantity ? n : null;
}

interface Ticket {
  limitCents: number | null;
  quantity: number;
  /** Optional: a reload order, this many working at a time (see paper.ts PaperOrder.clip). */
  clip: number | null;
}

/** The order form warns when a limit is within this many cents of breakeven after fees (the gold lines). */
const FEE_GUARD_CENTS = 1;

/**
 * A trading screen for paper orders on the spread between Kalshi and Polymarket (local server
 * only): one contract at a time, with its prices, candlesticks of both spread books (the past day,
 * then live), both books 20 levels deep, order entry, working and filled orders, and each
 * platform's paper account. Nothing is sent to either platform.
 */

@Component({
  imports: [AutoTraderView, BacktestView, DatePipe, DecimalPipe, DepthLadder, FormsModule, LatencyView, MarketPicker, RecorderView, OrdersSent, OutrightLadder, ExchangeOrdersView, TradesView, PositionsView, RouterLink, SettingsView, GroupPicker, SiteNav, SprayTable, TimeChart, TimeZonePipe, TradeAnalytics, XYChart],
  providers: [MarketStream],
  selector: 'app-trading-page',
  styleUrls: ['../shared/markets/markets.css', './trading-page.css'],
  templateUrl: './trading-page.html',
})
export class TradingPage implements OnInit, OnDestroy {
  protected readonly market = inject(MarketStream);
  protected readonly games = signal<GameInfo[] | undefined>(undefined);
  /** Paper orders, fills and accounts: only a local server sends them (null until then). */
  protected readonly paper = signal<PaperState | null>(null);
  protected readonly chosen = signal<string | null>(null);
  /** Extra markets being streamed (spreads, totals, props, Bitcoin), sent by the local server. */
  protected readonly extras = signal<ExtraMarket[]>([]);
  /** Each game's (and Bitcoin's) extra markets listed so far, by group, for the market picker. */
  protected readonly extraLists = signal<Record<string, ExtraList>>({});
  /** Games that finished in the last day, with their final scores (Expired events; view only). */
  protected readonly expired = signal<ExpiredGame[]>([]);
  /** An expired game's spread, total or prop picked to look at (its price history). */
  private readonly expiredExtra = signal<ExtraMarket | null>(null);
  /** Every contract that can be shown: the games', the extra markets streamed, and expired ones. */
  protected readonly contracts = computed<(GameInfo | ExtraMarket)[]>(() => [
    ...(this.games() ?? []), ...this.extras(), ...this.expired(), ...(this.expiredExtra() ? [this.expiredExtra()!] : []),
  ]);
  /** The other side of the game on show, to flip to: the other team's "wins" contract, or back. */
  protected readonly flipTarget = computed<string | null>(() => {
    const game = this.game();
    if (!game || this.isExpired()) {
      return null;
    }
    if (this.games()?.some((g) => g.symbol === game.symbol)) {
      const other = game.teams[1]?.name;
      return other ? `${other} win` : null;
    }
    const extra = game as ExtraMarket;
    return extra.kind === 'Winner' ? (this.games()?.find((g) => g.id === extra.group)?.symbol ?? null) : null;
  });

  /** Whether the contract on show has finished: it can be looked at, not traded. */
  /** The settings tab's settings: the server's, with the auto trader's quantity and edge (cents) as its "All groups" values. */
  protected readonly settingsOptions = computed(() => {
    const o = this.paper()?.options;
    const s = this.paper()?.auto?.settings;
    return o ? { ...o, quantity: s?.quantity ?? 0, edge_cents: s ? Math.round(s.edge * 10_000) / 100 : 1 } : null;
  });
  protected readonly isExpired = computed(() => !!(this.game() as { expired?: boolean } | null)?.expired);
  protected readonly symbol = computed(() => {
    const contracts = this.contracts();
    const chosen = this.chosen();
    return contracts.find((g) => g.symbol === chosen)?.symbol ?? this.games()?.[0]?.symbol ?? null;
  });
  protected readonly game = computed(() => this.contracts().find((g) => g.symbol === this.symbol()) ?? null);
  /** Each game's live score by symbol (local server, from Kalshi's live data). */
  protected readonly scores = signal<Record<string, GameScore>>({});
  protected readonly score = computed(() => {
    const game = this.game();
    if (!game) {
      return null;
    }
    const final = (game as ExpiredGame).score;
    if (final) {
      return final;
    }
    // an extra market on a game shows that game's score (a finished game's final one)
    const group = (game as ExtraMarket).group;
    const done = group ? this.expired().find((g) => g.id === group) : null;
    if (done) {
      return done.score ?? null;
    }
    const symbol = group ? this.games()?.find((g) => g.id === group)?.symbol : game.symbol;
    return symbol ? (this.scores()[symbol] ?? null) : null;
  });
  protected readonly scoreLine = scoreLine;
  protected readonly timeLine = timeLine;
  protected readonly snapshots = computed(() => new Map(this.market.snapshots().map((s) => [s.symbol, s])));
  protected readonly snapshot = computed(() => {
    const symbol = this.symbol();
    return symbol ? this.snapshots().get(symbol) : undefined;
  });

  // --- Order books ---
  protected readonly depth = signal<Depth | null>(null);
  protected readonly depthError = signal('');
  protected readonly books = computed(() => {
    const depth = this.depth();
    const current = depth && depth.symbol === this.symbol() ? depth : null;
    const book = (id: BookId): BookDepth => ({ bids: current?.books[id]?.bids ?? [], asks: current?.books[id]?.asks ?? [] });
    return { kp: book('Kalshi-Polymarket') };
  });
  /** The last trade on each platform, and the spread between them (marked on the ladder). */
  protected readonly lastTrade = computed(() => {
    const depth = this.depth();
    return depth && depth.symbol === this.symbol() ? (depth.last ?? null) : null;
  });
  private depthTimer?: ReturnType<typeof setInterval>;
  /** A contract whose order books the server didn't have (404): not asked again until `until`. */
  private depthMissing: { symbol: string; until: number } | null = null;
  /** Today on this computer's clock (YYYY-MM-DD): the day's P/L, fees and contracts start again at midnight. */
  protected readonly today = signal(dayKey(new Date()));
  private dayTimer?: ReturnType<typeof setInterval>;

  // --- Price history (the past two days, then live) ---
  private readonly history = signal<{ symbol: string; points: PricePoint[] } | null>(null);
  private readonly live = signal<PricePoint[]>([]);
  protected readonly historyError = signal('');
  protected readonly points = computed(() => {
    const history = this.history();
    const past = history && history.symbol === this.symbol() ? history.points : [];
    const last = past.at(-1)?.[0] ?? 0;
    return [...past, ...this.live().filter((p) => p[0] > last)];
  });

  // --- Layout: columns of panels, moved and resized by the user (see trading-layout.ts) ---
  protected readonly titles = PANELS;
  protected readonly layout = signal<Layout>(loadLayout());
  /** The panel being dragged, and where it would go: before panel `index` of column `column`. */
  protected readonly dragging = signal<PanelId | null>(null);
  protected readonly dropAt = signal<{ column: number; index: number } | null>(null);

  // --- Orders ---
  /** One ticket, on the Kalshi − Polymarket book (its mirror is the same book turned around). */
  protected readonly ticket: Ticket = { limitCents: null, quantity: 10, clip: null };
  /** A platform went down and every working order was cancelled (the server's `alert`). */
  protected readonly alert = signal<PlatformAlert | null>(null);
  private dismissedAlert: string | null = null;

  protected dismissAlert(): void {
    this.dismissedAlert = this.alert()?.at ?? null;
    this.alert.set(null);
  }

  /** Click to trade on the spread book: a click places a limit order of ladderQuantity. Off to start. */
  protected readonly ladderTrading = signal(false);
  protected ladderQuantity = 10;

  /** Click to trade: place a limit order at the clicked price (kept quantity, for clicking again). */
  protected async ladderTrade(order: { side: 'buy' | 'sell'; price: number }): Promise<void> {
    const symbol = this.symbol();
    const quantity = Number(this.ladderQuantity);
    if (!symbol || this.busy() || this.isExpired()) {
      return;
    }
    if (!(quantity > 0)) {
      this.error.set('Enter a quantity above the book first.');
      return;
    }
    const price = (order.price * 100).toFixed(1).replace(/\.0$/, '');
    if (this.liveTrading()?.on && !confirm(`Place a live ${order.side} of ${quantity} at ${price}¢? It sends real orders to Kalshi and Polymarket when it fills.`)) {
      return;
    }
    this.error.set('');
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/paper/orders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, book: 'Kalshi-Polymarket', side: order.side, price: order.price, quantity }),
      });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't place the order (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }

  /** The screen's view: the trading panels, the spray table, or the analytics of the fills. */
  protected readonly view = signal<'trading' | 'spray' | 'trades' | 'orders' | 'analytics' | 'auto' | 'positions' | 'latency' | 'settings' | 'recorder' | 'backtest'>('auto');
  /** The markets still trading, for the positions tab: the games on show and every extra market listed in the market
   * picker or streamed (not the expired ones). */
  protected readonly liveMarkets = computed(() => {
    const listed = Object.values(this.extraLists()).flatMap((list) => (Array.isArray(list) ? list : []));
    const byName = new Map<string, GameInfo | ExtraMarket>();
    for (const m of [...(this.games() ?? []), ...listed, ...this.extras()]) {
      if (!(m as ExtraMarket).expired && !byName.has(m.symbol)) {
        byName.set(m.symbol, m);
      }
    }
    return [...byName.values()];
  });
  /** Each account's money free for new orders, for the spray table. */
  protected readonly funds = computed<Funds[]>(() =>
    (this.accounts()?.rows ?? []).map((r) => ({ platform: r.platform, available: r.available })),
  );
  /** The paper accounts' money free for new orders (the auto trader's, paper), whichever is on show. */
  protected readonly paperFunds = computed<Funds[]>(() => {
    const paper = this.paper();
    const held = reserved((paper?.orders ?? []).filter((o) => !o.live), PLATFORMS);
    return PLATFORMS.map((platform) => {
      const account = paper?.accounts[platform];
      return { platform, available: account ? account.cash - held[platform] : null };
    });
  });
  /** The real accounts' money free for new orders (the auto trader's, live). */
  protected readonly exchangeFunds = computed<Funds[]>(() =>
    PLATFORMS.map((platform) => ({ platform, available: this.paper()?.exchange_balances?.[platform]?.available ?? null })),
  );
  /** The orders and fills on show (live or paper), oldest first, for the analytics. */
  protected readonly shownOrders = computed(() => (this.paper()?.orders ?? []).filter((o) => !!o.live === this.isLive()));
  protected readonly shownFills = computed(() => this.markedFills().filter((f) => !!f.live === this.isLive()));
  /** The server's prices and results for marking open positions off show, and the paper accounts' settled markets. */
  protected readonly marks = computed(() => this.paper()?.marks ?? {});
  protected readonly paperResults = computed(() => settledResults(this.paper()?.settlements));
  /** Every fill with its open position (contracts one leg filled beyond the other) marked at today's prices in its P/L. */
  protected readonly markedFills = computed(() => {
    const snapshots = this.snapshots();
    const marks = this.marks();
    const results = this.paperResults();
    return (this.paper()?.fills ?? []).map((f) => markFill(f, snapshots, marks, results));
  });

  /** The order entry panel's tab: one order, or a range of them. */
  protected readonly entryTab = signal<'single' | 'range' | 'outright'>('single');
  /** A range of orders: `quantity` each, from one price to another `stepCents` apart. */
  protected readonly range: RangeTicket = { side: 'buy', fromCents: null, toCents: null, stepCents: 1, quantity: 10, clip: null };
  /** Which end of the range a click on the ladder fills in next. */
  private rangeEnd: 'from' | 'to' = 'from';
  protected readonly maxRange = MAX_RANGE;
  /** The range tab's "Both" prices, in cents from 0: the buys that far below it, the sells that far above (both 3: buy at −3¢, sell at +3¢). */
  protected readonly both: Pick<SprayTicket, 'bids' | 'offers'> = {
    bids: { on: true, fromCents: 10, toCents: null },
    offers: { on: true, fromCents: 10, toCents: null },
  };
  protected readonly busy = signal(false);
  protected readonly error = signal('');
  /** Live mode shows live orders and fills only; paper mode, paper ones only. */
  protected readonly isLive = computed(() => !!this.paper()?.live?.on);
  protected readonly working = computed(() =>
    (this.paper()?.orders ?? []).filter((o) => o.status === 'open' && !!o.live === this.isLive()).reverse(),
  );
  protected readonly fills = computed(() => this.markedFills().filter((f) => !!f.live === this.isLive()).reverse());
  /** The contract on show's working orders on the Kalshi − Polymarket book, for the ladder. */
  protected readonly ladderOrders = computed<LadderOrder[]>(() =>
    this.working()
      .filter((o) => o.symbol === this.symbol())
      .map((o) => ({ id: o.id, ...asKalshiFirst(o), left: working(o) })),
  );
  /** The same on the spread chart, each with what it would make if it filled. */
  protected readonly chartOrders = computed<ChartOrder[]>(() => {
    const kalshi = quoteOf(this.snapshot(), 'Kalshi');
    const rates = this.game()?.fees ?? undefined;
    return this.ladderOrders().map((o) => {
      const e = estimate(o.side, o.price, o.left, kalshi, rates);
      const fees = e.fees == null ? 'fees ?' : `fees $${e.fees.toFixed(2)}`;
      return { ...o, note: `${fees} · gross ${this.dollars(e.gross)} · net ${e.net == null ? '–' : this.dollars(e.net)}` };
    });
  });
  /** Both platforms' fees for a contract now: the book breaks even at ± this. */
  protected readonly breakeven = computed(() =>
    breakevenFee(quoteOf(this.snapshot(), 'Kalshi'), quoteOf(this.snapshot(), 'Polymarket'), this.game()?.fees ?? undefined),
  );
  protected readonly breakevenLevels = computed<ChartLevel[]>(() => {
    const fee = this.breakeven();
    return fee == null ? [] : [
      { value: fee, label: `sell breakeven +${(fee * 100).toFixed(1)}¢`, color: GOLD },
      { value: -fee, label: `buy breakeven −${(fee * 100).toFixed(1)}¢`, color: GOLD },
    ];
  });

  // --- Orders grid: every contract with orders or fills (live or paper, as on show) ---
  protected readonly instruments = computed<GridInstrument[]>(() => {
    const paper = this.paper();
    if (!paper) {
      return [];
    }
    const symbols = [...new Set([...this.working().map((o) => o.symbol), ...this.fills().map((f) => f.symbol)])];
    const current = this.symbol();
    symbols.sort((a, b) => (a === current ? -1 : b === current ? 1 : a.localeCompare(b)));
    return symbols.map((symbol) => {
      const snapshot = this.snapshots().get(symbol);
      const kalshi = quoteOf(snapshot, 'Kalshi');
      const game = this.contracts().find((g) => g.symbol === symbol);
      const rates = game?.fees ?? undefined;
      const fills = this.fills().filter((f) => f.symbol === symbol);
      const positions: Record<string, number> = {};
      // what's still held: a finished market's holdings closed at its result
      for (const fill of withSettlements(fills, paper.settlements?.filter((x) => x.symbol === symbol))) {
        for (const leg of fill.legs) {
          positions[leg.platform] = (positions[leg.platform] ?? 0) + (leg.action === 'buy' ? 1 : -1) * legQuantity(fill, leg);
        }
      }
      const spread = snapshot ? spreadBook(snapshot, 'Kalshi', 'Polymarket') : null;
      return {
        symbol,
        title: game?.title ?? '',
        working: this.working()
          .filter((o) => o.symbol === symbol)
          .map((order) => {
            const kp = asKalshiFirst(order);
            return {
              order,
              ...kp,
              now: spread ? (kp.side === 'buy' ? spread.ask.price : spread.bid.price) : null,
              estimate: estimate(kp.side, kp.price, order.quantity - order.filled, kalshi, rates),
            };
          }),
        fills,
        positions,
        gross: fills.reduce((sum, f) => sum + f.gross_pnl, 0),
        fees: fills.reduce((sum, f) => sum + f.fees, 0),
        net: fills.reduce((sum, f) => sum + f.net_pnl, 0),
      };
    });
  });

  // --- Feeds: each platform's price stream on the server, and its account connection ---
  protected readonly health = computed(() =>
    PLATFORMS.map((platform) => {
      const feed = this.market.feeds().find((f) => f.exchange === platform);
      const account = this.paper()?.exchange_balances?.[platform];
      const lost = this.market.status() !== 'live';
      const state: string = lost ? 'reconnecting' : (feed?.state ?? 'connecting');
      const labels: Record<string, string> = { connecting: 'Connecting', live: 'Live', quiet: 'Quiet', reconnecting: 'Reconnecting', stopped: 'Stopped' };
      return {
        platform,
        state,
        label: labels[state] ?? state,
        title: [
          `Prices: ${feed ? feed.state + (feed.message ? ` (${feed.message})` : '') : 'waiting for the server'}`,
          lost ? 'This page has lost the server; reconnecting.' : '',
          account ? `Account: ${account.error ?? 'connected'}` : 'Account: not read yet',
        ].filter(Boolean).join('\n'),
        accountError: !!account?.error,
      };
    }),
  );

  protected readonly logo = LOGO;
  protected readonly priceLines = PRICE_LINES;
  protected readonly priceCandles = PRICE_CANDLES;
  protected readonly spreadLines = SPREAD_LINES;
  protected readonly spreadCandles = SPREAD_CANDLES;

  // --- Accounts ---
  protected readonly accounts = computed(() => {
    const paper = this.paper();
    if (!paper) {
      return null;
    }
    const live = !!paper.live?.on; // live: the real accounts' money and live fills only; off: paper's
    const traded = paper.fills.filter((f) => !!f.live === live);
    const day = this.today();
    const tradedToday = traded.filter((f) => dayKey(f.at) === day); // the day's figures start again at midnight
    // finished markets closed at their results (a day's: only what was bought that day)
    const fills = withSettlements(traded, paper.settlements);
    const todays = withSettlements(tradedToday, paper.settlements?.filter((s) => dayKey(s.at) === day));
    const today = exchangePnl(todays, this.snapshots(), PLATFORMS);
    const all = exchangePnl(fills, this.snapshots(), PLATFORMS);
    const held = reserved(paper.orders.filter((o) => !!o.live === live), PLATFORMS);
    // the live or paper fills on show; paper: only what the accounts still hold
    const tied = unsettled(fills, PLATFORMS, live ? undefined : (platform, symbol) => !!paper.accounts[platform]?.positions[symbol]);
    const rows = PLATFORMS.map((platform) => {
      const exchange = paper.exchange_balances?.[platform] ?? null;
      const account = paper.accounts[platform];
      return {
        platform,
        available: live ? (exchange?.available ?? null) : account ? account.cash - held[platform] : null,
        exchange,
        // On orders: held for resting orders ($1 a contract left) plus paid for contracts not yet settled
        resting: held[platform],
        unsettled: tied[platform],
        onOrders: held[platform] + tied[platform],
        balance: live
          ? (exchange?.portfolio_value != null && exchange.available != null ? exchange.available + exchange.portfolio_value : (exchange?.available ?? null))
          // positions with no price now are valued at their cost, as in the P/L
          : account ? (accountRow(platform, account, this.snapshots()).balance ?? account.start + all[platform].net) : null,
        today: today[platform],
      };
    });
    // The total counts hedges as locked (it only moves while something's unhedged); each platform's
    // own P/L and balance above still mark its side at today's prices.
    const total = lockedPnl(todays, this.snapshots(), PLATFORMS);
    return {
      rows,
      totalPnl: total.gross, // today's, before fees
      netPnl: total.net, // today's, after fees
      unpriced: total.unpriced,
      totalFees: PLATFORMS.reduce((sum, p) => sum + today[p].fees, 0),
      contracts: tradedToday.reduce((sum, f) => sum + f.quantity, 0),
      fills: tradedToday.length,
    };
  });

  /** Today's running net P/L, fill by fill (live or paper, as on show), for the chart by the accounts. */
  /** The instrument groups the P/L chart shows (none ticked: all; 'none' not known). */
  protected readonly pnlGroup = signal<ReadonlySet<string>>(new Set());
  private readonly fillGroup = computed(() => fillGroups(this.shownOrders()));
  private readonly todayFills = computed(() => this.shownFills().filter((f) => dayKey(f.at) === this.today()));
  /** Today's fills in each group, for the picker. */
  protected readonly pnlGroupCounts = computed(() => {
    const of = this.fillGroup();
    const counts = new Map<string, number>();
    for (const f of this.todayFills()) {
      counts.set(of(f), (counts.get(of(f)) ?? 0) + 1);
    }
    return counts;
  });
  protected readonly pnlToday = computed<XYPoint[]>(() => {
    const group = this.pnlGroup();
    const of = this.fillGroup();
    let total = 0;
    return this.todayFills()
      .filter((f) => picked(group, of(f)))
      .map((f) => {
        total += f.net_pnl;
        return {
          x: Date.parse(f.at),
          y: Math.round(total * 1e6) / 1e6,
          color: f.net_pnl < 0 ? RED : BLUE,
          tip: [f.symbol, (f.side === 'buy' ? 'Buy ' : 'Sell ') + f.quantity + ' · net ' + signedDollars(f.net_pnl), 'Today ' + signedDollars(total)].join('\n'),
        };
      });
  });
  protected readonly showPnlChart = signal(true);
  protected readonly timeTick = (v: number): string => new Date(v).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
  protected readonly crossTime = (v: number): string =>
    new Date(v).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit', second: '2-digit' });
  protected readonly dollarTick = (v: number): string => (v < 0 ? '−' : '') + '$' + Math.abs(v).toFixed(Math.abs(v) < 10 ? 2 : 0);

  /** Live trading: on, available, and why not (from the server). */
  protected readonly liveTrading = computed(() => this.paper()?.live ?? null);
  protected readonly liveError = signal('');

  protected readonly cents = signedCents;
  protected readonly dollars = signedDollars;
  protected readonly formatCents = (value: number): string => `${Math.round(value * 1000) / 10}¢`;

  constructor() {
    // A new contract: fetch its past day of prices and start its live points afresh.
    effect(() => {
      const symbol = this.symbol();
      untracked(() => {
        this.live.set([]);
        this.depth.set(null);
        if (symbol && this.history()?.symbol !== symbol) {
          void this.loadHistory(symbol);
        }
      });
    });
    // Each new snapshot of the contract adds a live price point (at most one a second).
    effect(() => {
      const snapshot = this.snapshot();
      const k = mid(snapshot, 'Kalshi');
      const p = mid(snapshot, 'Polymarket');
      if (k == null || p == null) {
        return;
      }
      const kq = quoteOf(snapshot, 'Kalshi');
      const pq = quoteOf(snapshot, 'Polymarket');
      untracked(() => {
        const now = Date.now();
        const points = this.live();
        const last = points.at(-1);
        const at = last && now - last[0] < LIVE_POINT_MS ? last[0] : now;
        const point: PricePoint = [at, k, p, kq.bid, kq.ask, pq.bid, pq.ask];
        this.live.set(at === now ? [...points.slice(-5000), point] : [...points.slice(0, -1), point]);
      });
    });
  }

  ngOnInit(): void {
    document.documentElement.classList.add('retro-green'); // the page's green-screen theme (styles.css)
    this.market.listen('games', (data) => this.games.set(data as GameInfo[]));
    this.market.listen('paper', (data) => this.paper.set(data as PaperState));
    this.market.listen('scores', (data) => this.scores.set(data as Record<string, GameScore>));
    this.market.listen('extras', (data) => this.extras.set(data as ExtraMarket[]));
    this.market.listen('expired', (data) => this.expired.set(data as ExpiredGame[]));
    this.market.listen('alert', (data) => {
      const alert = data as PlatformAlert;
      if (alert.at !== this.dismissedAlert) {
        this.alert.set(alert);
      }
    });
    this.market.connect('/api/predictions/stream');
    this.depthTimer = setInterval(() => void this.loadDepth(), DEPTH_MS);
    this.dayTimer = setInterval(() => this.today.set(dayKey(new Date())), 30_000);
  }

  ngOnDestroy(): void {
    document.documentElement.classList.remove('retro-green');
    clearInterval(this.depthTimer);
    clearInterval(this.dayTimer);
  }

  private async loadDepth(): Promise<void> {
    const symbol = this.symbol();
    // A finished event has no order books to ask for (only its price history is shown).
    if (!symbol || document.hidden || this.isExpired()) {
      return;
    }
    const missing = this.depthMissing;
    if (missing?.symbol === symbol && Date.now() < missing.until) {
      return; // the server had no books for it a moment ago: ask again less often
    }
    try {
      const response = await fetch(`/api/predictions/trading/depth?symbol=${encodeURIComponent(symbol)}&levels=${LEVELS}`);
      this.depthMissing = response.status === 404 ? { symbol, until: Date.now() + DEPTH_RETRY_MS } : null;
      if (response.ok) {
        this.depth.set(await response.json());
        this.depthError.set('');
      } else if (response.status !== 404 || this.paper()) {
        this.depthError.set(response.status === 404 ? 'Waiting for prices…' : `Order books unavailable (HTTP ${response.status})`);
      }
    } catch {
      this.depthError.set("Couldn't reach the server");
    }
  }

  private async loadHistory(symbol: string): Promise<void> {
    this.historyError.set('');
    try {
      const response = await fetch(`/api/predictions/trading/history?symbol=${encodeURIComponent(symbol)}`);
      if (!response.ok) {
        throw new Error(`HTTP ${response.status}`);
      }
      const body = (await response.json()) as { points: PricePoint[] };
      if (this.symbol() === symbol) {
        this.history.set({ symbol, points: body.points });
      }
    } catch (error) {
      if (this.symbol() === symbol) {
        this.history.set({ symbol, points: [] });
        this.historyError.set(`Couldn't load the past two days' prices (${(error as Error).message}); showing live prices only.`);
      }
    }
  }

  private setLayout(layout: Layout): void {
    this.layout.set(layout);
    saveLayout(layout);
  }

  protected resetLayout(): void {
    this.layout.set(defaultLayout());
    saveLayout(null);
  }

  protected toggle(id: PanelId): void {
    this.setLayout(toggleCollapsed(this.layout(), id));
  }

  protected dragStart(event: DragEvent, id: PanelId): void {
    event.dataTransfer?.setData('text/plain', id);
    if (event.dataTransfer) {
      event.dataTransfer.effectAllowed = 'move';
    }
    this.dragging.set(id);
  }

  protected dragEnd(): void {
    this.dragging.set(null);
    this.dropAt.set(null);
  }

  /** Over a panel: it would go before it (top half) or after it (bottom half). */
  protected dragOverPanel(event: DragEvent, column: number, index: number): void {
    if (!this.dragging()) {
      return;
    }
    event.preventDefault();
    event.stopPropagation();
    const box = (event.currentTarget as HTMLElement).getBoundingClientRect();
    this.dropAt.set({ column, index: event.clientY < box.top + box.height / 2 ? index : index + 1 });
  }

  /** Over a column's empty space below its panels, or the new column zone: at its end. */
  protected dragOverEnd(event: DragEvent, column: number): void {
    if (!this.dragging()) {
      return;
    }
    event.preventDefault();
    const panels = this.layout().columns[column]?.panels.length ?? 0;
    this.dropAt.set({ column, index: panels });
  }

  protected drop(event: DragEvent): void {
    event.preventDefault();
    const id = this.dragging();
    const at = this.dropAt();
    if (id && at) {
      this.setLayout(movePanel(this.layout(), id, at.column, at.index));
    }
    this.dragEnd();
  }

  /** Drag a panel's bottom edge to make it taller or shorter. */
  protected startResize(event: PointerEvent, id: PanelId): void {
    event.preventDefault();
    const startY = event.clientY;
    const startHeight = this.layout().columns.flatMap((c) => c.panels).find((p) => p.id === id)?.height ?? 250;
    this.track(event, (e) => this.layout.set(resizePanel(this.layout(), id, startHeight + e.clientY - startY)));
  }

  /** Drag the line between two columns to make one wider and the other narrower. */
  protected startSplit(event: PointerEvent, index: number): void {
    event.preventDefault();
    const columns = (event.currentTarget as HTMLElement).parentElement!.querySelectorAll<HTMLElement>(':scope > .column');
    const left = columns[index].getBoundingClientRect().width;
    const right = columns[index + 1].getBoundingClientRect().width;
    const startX = event.clientX;
    const before = this.layout();
    this.track(event, (e) => {
      const moved = Math.max(220 - left, Math.min(right - 220, e.clientX - startX));
      this.layout.set(resizeColumns(before, index, left + moved, right - moved));
    });
  }

  /** Follow the pointer until it's let go, then save the layout. */
  private track(event: PointerEvent, move: (e: PointerEvent) => void): void {
    const target = event.currentTarget as HTMLElement;
    try {
      target.setPointerCapture(event.pointerId); // keep following it outside the handle
    } catch {
      // not an active pointer: follow it while it's over the handle
    }
    const up = () => {
      target.removeEventListener('pointermove', move);
      target.removeEventListener('pointerup', up);
      target.removeEventListener('pointercancel', up);
      saveLayout(this.layout());
    };
    target.addEventListener('pointermove', move);
    target.addEventListener('pointerup', up);
    target.addEventListener('pointercancel', up);
  }

  /** Arrow keys on a panel's grip move it up or down its column, or to the next column. */
  protected moveByKey(event: KeyboardEvent, id: PanelId, column: number, index: number): void {
    const moves: Record<string, [number, number]> = {
      ArrowUp: [column, index - 1],
      ArrowDown: [column, index + 2],
      ArrowLeft: [column - 1, 0],
      ArrowRight: [column + 1, 0],
    };
    const to = moves[event.key];
    if (!to || to[0] < 0 || to[1] < 0) {
      return;
    }
    event.preventDefault();
    this.setLayout(movePanel(this.layout(), id, to[0], to[1]));
    setTimeout(() => document.querySelector<HTMLElement>(`[data-grip="${id}"]`)?.focus());
  }

  protected columnTrack(index: number, column: ColumnLayout): string {
    return column.panels.map((p) => p.id).join(',') || String(index);
  }

  /** A backtest's suggested settings, put on the settings tab (unsaved) by its Apply button. */
  protected readonly suggestion = signal<{ values: Suggestion; at: number } | null>(null);

  protected applySuggestion(values: Suggestion): void {
    this.suggestion.set({ values, at: Date.now() });
    this.view.set('settings');
  }

  /** The outright ladder's books: each platform's, for the contract on show. */
  protected readonly outrightBooks = computed(() => {
    const depth = this.depth();
    return depth && depth.symbol === this.symbol() ? (depth.platforms ?? {}) : {};
  });
  /** The unhedged trade the outright ladder was opened from (its short leg), if it was. */
  protected readonly outrightHint = signal<OutrightHint | null>(null);
  /** The ladder panel's view: each platform's book on the contract's price, or the Kalshi − Polymarket spread's. */
  protected readonly ladderMode = signal<'outright' | 'spread'>('outright');
  /** Order entry's Outright tab: one platform alone. */
  protected readonly outrightPlatforms = OUTRIGHT_PLATFORMS;
  protected outright: { platform: OutrightPlatform; limitCents: number | null; quantity: number } = { platform: 'Kalshi', limitCents: null, quantity: 10 };
  protected readonly sendingOutright = signal(false);
  protected readonly outrightError = signal('');
  protected readonly outrightSent = signal('');

  /** An unhedged trade's link on the Trades tab: its market on the trading screen, the outright ladder open on its short leg. */
  protected async openLadder(hint: OutrightHint): Promise<void> {
    this.outrightHint.set(hint);
    this.ladderMode.set('outright');
    if (this.layout().columns.some((c) => c.panels.some((p) => p.id === 'ladder' && p.collapsed))) {
      this.setLayout(toggleCollapsed(this.layout(), 'ladder'));
    }
    await this.viewMarket(hint.symbol);
    setTimeout(() => document.querySelector('app-outright-ladder')?.scrollIntoView({ block: 'start', behavior: 'smooth' }));
  }

  /** A market picked in the spray table: show it on the trading screen. */
  protected async viewMarket(symbol: string): Promise<void> {
    this.view.set('trading');
    await this.choose(symbol);
  }

  protected async choose(symbol: string): Promise<void> {
    const listed = Object.values(this.extraLists()).flatMap((l) => (Array.isArray(l) ? l : []));
    const extra = listed.find((m) => m.symbol === symbol);
    if (extra?.expired) { // its game is over: just look at its price history
      this.expiredExtra.set(extra);
      this.chosen.set(symbol);
      return;
    }
    if (extra && !this.extras().some((m) => m.symbol === symbol)) {
      // an extra market: ask the server to stream it first
      this.error.set('');
      const response = await fetch('/api/predictions/trading/watch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol }),
      }).catch(() => null);
      if (!response?.ok) {
        this.error.set(`Couldn't open ${symbol}`);
        return;
      }
      this.extras.update((list) => (list.some((m) => m.symbol === symbol) ? list : [...list, extra]));
    }
    this.chosen.set(symbol);
  }

  /** Turn the game on show around (see flipTarget). */
  protected async flip(): Promise<void> {
    const symbol = this.symbol();
    if (!symbol) {
      return;
    }
    this.error.set('');
    const response = await fetch('/api/predictions/trading/flip', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ symbol }),
    }).catch(() => null);
    const body = await response?.json().catch(() => null);
    if (!response?.ok || !body?.symbol) {
      this.error.set(body?.detail ?? "Couldn't flip the game");
      return;
    }
    if (!this.contracts().some((c) => c.symbol === body.symbol)) {
      this.extras.update((list) => [...list, body as ExtraMarket]);
    }
    this.chosen.set(body.symbol);
  }

  /** A game (or Bitcoin) was opened in the market picker: list its extra markets. */
  protected async listExtras(group: string): Promise<void> {
    const known = this.extraLists()[group];
    if (Array.isArray(known) || known === 'loading') {
      return;
    }
    this.extraLists.update((l) => ({ ...l, [group]: 'loading' }));
    try {
      const response = await fetch(`/api/predictions/trading/extras?group=${encodeURIComponent(group)}`);
      const body = await response.json();
      if (!response.ok) {
        throw new Error(body.detail ?? response.statusText);
      }
      this.extraLists.update((l) => ({ ...l, [group]: body as ExtraMarket[] }));
    } catch (error) {
      this.extraLists.update((l) => ({ ...l, [group]: { error: (error as Error).message } }));
    }
  }

  /** Add money to a paper account, or (below zero) take it out. */
  protected async adjust(platform: string, amount: number): Promise<void> {
    if (!amount || !Number.isFinite(amount)) {
      return;
    }
    this.error.set('');
    const response = await fetch('/api/predictions/paper/adjust', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ platform, amount }),
    }).catch(() => null);
    if (!response?.ok) {
      const body = await response?.json().catch(() => null);
      this.error.set(body?.detail ?? `Couldn't change the ${platform} paper balance`);
    }
  }

  /** A ladder row was clicked: use its price as the limit. */
  protected pick(price: number): void {
    const cents = Math.round(price * 1000) / 10;
    if (this.entryTab() === 'range') { // fill in the range's ends in turn
      if (this.rangeEnd === 'from') {
        this.range.fromCents = cents;
      } else {
        this.range.toCents = cents;
      }
      this.rangeEnd = this.rangeEnd === 'from' ? 'to' : 'from';
      return;
    }
    this.ticket.limitCents = cents;
  }

  /** The range's order prices (cents). */
  protected rangePlan(): number[] {
    return rangePrices(this.range.fromCents, this.range.toCents, this.range.stepCents);
  }

  protected readonly isBuy = (order: SprayOrder): boolean => order.side === 'buy';

  /** The "Both" ticket, with the range tab's step and quantity (prices from 0, as the spray table's). */
  private bothTicket(): SprayTicket {
    return { ...this.both, stepCents: this.range.stepCents, quantity: Number(this.range.quantity) || 0 };
  }

  /** The "Both" orders for the market on show (none without its prices, when they're from the mid). */
  protected bothPlan(): SprayOrder[] {
    const symbol = this.symbol();
    return symbol ? sprayPlan(this.bothTicket(), [symbol]).orders : [];
  }

  /** Whether the "Both" buys reach its sells (they'd trade with each other). */
  protected bothOverlap(): boolean {
    return sidesOverlap(this.bothTicket());
  }

  /** Place the range's orders, all at once (all or none). */
  protected async placeRange(): Promise<void> {
    const symbol = this.symbol();
    const prices = this.rangePlan();
    const quantity = Number(this.range.quantity);
    if (!symbol || this.busy()) {
      return;
    }
    if (this.range.side === 'both') {
      await this.placeBoth(quantity);
      return;
    }
    if (!prices.length) {
      this.error.set('Enter both ends of the range and a step above 0 (or click two prices in the ladder).');
      return;
    }
    if (prices.length > MAX_RANGE) {
      this.error.set(`That's ${prices.length} orders: at most ${MAX_RANGE} at once. Use a bigger step or a smaller range.`);
      return;
    }
    if (!(quantity > 0)) {
      this.error.set('Enter a quantity first.');
      return;
    }
    const side = this.range.side as 'buy' | 'sell';
    if (this.liveTrading()?.on && !confirm(`Place ${prices.length} live ${side} orders of ${quantity} (${prices.length * quantity} contracts)? They send real orders to Kalshi and Polymarket when they fill.`)) {
      return;
    }
    this.error.set('');
    this.busy.set(true);
    try {
      const clip = clipOf(this.range.clip, quantity);
      const orders = prices.map((cents) => ({ symbol, book: 'Kalshi-Polymarket', side, price: cents / 100, quantity, clip }));
      const response = await fetch('/api/predictions/paper/orders/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ orders }),
      });
      if (response.ok) {
        this.range.quantity = 0; // placed: so they can't be sent again by accident
      } else {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't place the orders (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }
  /** Place the "Both" orders: a range of buys and a range of sells, all at once (all or none). */
  private async placeBoth(quantity: number): Promise<void> {
    if (!(quantity > 0)) {
      this.error.set('Enter a quantity first.');
      return;
    }
    const orders = this.bothPlan();
    if (!orders.length) {
      this.error.set('Enter where the buys and sells start, and a step above 0.');
      return;
    }
    if (orders.length > MAX_RANGE) {
      this.error.set(`That's ${orders.length} orders: at most ${MAX_RANGE} at once. Use a bigger step or smaller ranges.`);
      return;
    }
    if (this.bothOverlap()) {
      this.error.set('The highest buy reaches the lowest sell: they would trade with each other. Move them apart.');
      return;
    }
    const buys = orders.filter((o) => o.side === 'buy').length;
    if (this.liveTrading()?.on && !confirm(`Place ${buys} live buys and ${orders.length - buys} live sells of ${quantity} (${orders.length * quantity} contracts)? They send real orders to Kalshi and Polymarket when they fill.`)) {
      return;
    }
    this.error.set('');
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/paper/orders/batch', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ orders: orders.map((o) => ({ ...o, clip: clipOf(this.range.clip, quantity) })) }),
      });
      if (response.ok) {
        this.range.quantity = 0; // placed: so they can't be sent again by accident
      } else {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't place the orders (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }


  protected label(book: string): string {
    return BOOKS.find((b) => b.id === book)?.label ?? book;
  }

  /** What an open order's book is at now: its ask for a buy, its bid for a sell. */
  protected now(order: PaperOrder): number | null {
    const snapshot: MarketSnapshot | undefined = this.snapshots().get(order.symbol);
    const book = BOOKS.find((b) => b.id === order.book);
    if (!snapshot || !book) {
      return null;
    }
    const spread = spreadBook(snapshot, book.first, book.second);
    return order.side === 'buy' ? spread.ask.price : spread.bid.price;
  }

  protected pnlClass(value: number | null | undefined): string {
    const cents = Math.round((value ?? 0) * 100);
    return cents > 0 ? 'profit' : cents < 0 ? 'loss' : '';
  }

  /** A warning for the ticket's limit when a buy or sell there would make under FEE_GUARD_CENTS past breakeven
   * after both platforms' fees (the gold lines): fills that close net little or lose to fees. Null: fine, or not known. */
  protected feeGuard(): string | null {
    return feeGuard(this.ticket.limitCents, this.breakeven(), FEE_GUARD_CENTS);
  }

  /** Order entry's outright order: a limit order on one platform (paper, or live with Live trading on). */
  protected async placeOutright(action: 'buy' | 'sell'): Promise<void> {
    this.outrightError.set('');
    this.outrightSent.set('');
    const symbol = this.symbol();
    const cents = Number(this.outright.limitCents);
    const quantity = Number(this.outright.quantity);
    if (!symbol) {
      return;
    }
    if (this.outright.limitCents == null || !Number.isInteger(cents) || cents < 1 || cents > 99) {
      this.outrightError.set('The limit must be a whole cent, 1 to 99');
      return;
    }
    if (!Number.isInteger(quantity) || quantity < 1) {
      this.outrightError.set('The quantity must be a whole number of contracts, 1 or more');
      return;
    }
    const live = !!this.liveTrading()?.on;
    if (live && !confirm(`${action === 'buy' ? 'Buy' : 'Sell'} ${quantity} ${symbol} on ${this.outright.platform} at ${cents}¢: a live order, real money?`)) {
      return;
    }
    this.sendingOutright.set(true);
    try {
      const response = await fetch('/api/predictions/trading/outright', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, platform: this.outright.platform, action, quantity, price: cents / 100 }),
      });
      const body = await response.json().catch(() => ({}));
      if (!response.ok) {
        this.outrightError.set(typeof body.detail === 'string' ? body.detail : `Not sent (HTTP ${response.status})`);
        return;
      }
      const o = body.order;
      this.outrightSent.set(`${o.paper ? 'Paper' : 'Live'} ${o.platform} ${o.action} ${o.quantity} at ${cents}¢: ${o.status}`
        + `${o.filled ? `, ${o.filled} filled` : ''}${o.avg_price != null && o.filled ? ` at ${(o.avg_price * 100).toFixed(1)}¢ avg` : ''}${o.message ? ` · ${o.message}` : ''}`);
    } catch {
      this.outrightError.set("Couldn't reach the server; check the platform before sending again");
    } finally {
      this.sendingOutright.set(false);
    }
  }

  protected async place(side: 'buy' | 'sell'): Promise<void> {
    const ticket = this.ticket;
    const symbol = this.symbol();
    if (ticket.limitCents == null || !symbol || this.busy()) {
      this.error.set(ticket.limitCents == null ? 'Enter a limit first (or click a price in the ladder).' : '');
      return;
    }
    if (!(Number(ticket.quantity) > 0)) {
      this.error.set('Enter a quantity first.');
      return;
    }
    this.error.set('');
    this.busy.set(true);
    try {
      const response = await fetch('/api/predictions/paper/orders', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ symbol, book: 'Kalshi-Polymarket', side, price: Number(ticket.limitCents) / 100, quantity: Number(ticket.quantity), clip: clipOf(ticket.clip, Number(ticket.quantity)) }),
      });
      if (response.ok) {
        ticket.quantity = 0; // placed: so it can't be sent again by accident
      } else {
        const body = await response.json().catch(() => ({}));
        this.error.set(typeof body.detail === 'string' ? body.detail : `Couldn't place the order (HTTP ${response.status})`);
      }
    } catch {
      this.error.set("Couldn't reach the server");
    } finally {
      this.busy.set(false);
    }
  }

  protected async cancel(id: number): Promise<void> {
    this.error.set('');
    const response = await fetch(`/api/predictions/paper/orders/${id}`, { method: 'DELETE' }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't cancel the order");
    }
  }

  protected cancelAll(): Promise<void> {
    return this.cancelMany(this.working(), `Cancel all ${this.working().length} working orders?`);
  }

  protected cancelSymbol(symbol: string): Promise<void> {
    const orders = this.working().filter((o) => o.symbol === symbol);
    return this.cancelMany(orders, `Cancel ${orders.length} working ${symbol} order${orders.length === 1 ? '' : 's'}?`);
  }

  /** Only the orders on show (live or paper; the server's cancel-all would take both), in one request. */
  private async cancelMany(orders: PaperOrder[], question: string): Promise<void> {
    this.error.set('');
    if (!orders.length || !confirm(question)) {
      return;
    }
    const response = await fetch('/api/predictions/paper/orders/cancel', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ids: orders.map((o) => o.id) }),
    }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't cancel all the orders");
    }
  }

  /** An order was dragged on the spread chart: move it there (in its own book's terms). */
  protected async moveOrder({ id, price }: { id: number; price: number }): Promise<void> {
    const order = this.working().find((o) => o.id === id);
    if (!order) {
      return;
    }
    this.error.set('');
    const own = order.book === 'Kalshi-Polymarket' ? price : -price;
    const response = await fetch(`/api/predictions/paper/orders/${id}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ price: Math.round(own * 10000) / 10000 }),
    }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't move the order");
    }
  }

  /** Start paper trading afresh: cancel the paper orders and reset the balances and P/L. */
  protected async resetPaper(): Promise<void> {
    if (!confirm('Reset paper trading? Paper orders are cancelled and both paper accounts go back to $1,000 with no P/L. Live orders and fills are kept.')) {
      return;
    }
    this.error.set('');
    const response = await fetch('/api/predictions/paper/reset', { method: 'POST' }).catch(() => null);
    if (!response?.ok) {
      this.error.set("Couldn't reset paper trading");
    }
  }

  /** Turn live trading on or off for new orders (the server refuses while it isn't allowed). */
  protected async setLive(on: boolean, box: HTMLInputElement): Promise<void> {
    this.liveError.set('');
    if (on && !confirm('Turn on live trading? New orders will send real orders to Kalshi and Polymarket when they fill.')) {
      box.checked = false;
      return;
    }
    try {
      const response = await fetch('/api/predictions/live', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ on }),
      });
      const body = await response.json().catch(() => ({}));
      if (response.ok) {
        box.checked = !!body.on;
        return;
      }
      this.liveError.set(typeof body.detail === 'string' ? body.detail : `Couldn't change live trading (HTTP ${response.status})`);
    } catch {
      this.liveError.set("Couldn't reach the server");
    }
    box.checked = !!this.liveTrading()?.on;
  }
}
