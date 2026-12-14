/** Paper trading on the spread between Kalshi and Polymarket: shared types and helpers. */
import { MarketSnapshot } from '../shared/markets/market-stream';

/** The two spread books: buying one buys YES on its first platform and sells YES on the second. */
export const BOOKS = [
  { id: 'Kalshi-Polymarket', label: 'Kalshi − Polymarket', first: 'Kalshi', second: 'Polymarket' },
  { id: 'Polymarket-Kalshi', label: 'Polymarket − Kalshi', first: 'Polymarket', second: 'Kalshi' },
] as const;

export type BookId = (typeof BOOKS)[number]['id'];

export interface PaperOrder {
  id: number;
  symbol: string;
  book: BookId;
  side: 'buy' | 'sell';
  price: number;
  quantity: number;
  filled: number;
  status: 'open' | 'filled' | 'cancelled' | 'expired';
  placed: string;
  /** Its fills send real orders to both platforms (trading screen, live trading on). */
  live?: boolean;
  /** Why it was cancelled: "user", "game over" or "leg not filled". */
  reason?: string | null;
  /** A reload order: this many work at a time, the next clip going up once one fills, up to quantity. */
  clip?: number | null;
  /** A live reload order's clip has filled: the next waits for both platforms to fill its legs. */
  waiting?: boolean;  /** Its book's best price to trade against when it went in (ask for a buy, bid for a sell; null before it was recorded). */
  arrival?: number | null;
  /** Placed by the auto trader, and a paper order's simulated latency (milliseconds). */
  auto?: boolean;
  delay_ms?: number | null;
  /** The settings it was placed under: a row of trading_strategies (null: from before they were recorded). */
  strategy?: number | null;
  /** Its market's instrument group (auto_trader.INSTRUMENT_GROUPS: football, btc_15m, …); null: not known. */
  group?: string | null;
}

/** A recorded set of settings (trading_strategies): the auto trader tab's and the settings tab's. */
export interface TradingStrategy {
  id: number;
  settings: Record<string, unknown>;
  options: Record<string, unknown>;
  created_at: string;
}

export interface PaperLeg {
  platform: string;
  action: 'buy' | 'sell';
  price: number;
  /** Estimated taker fee in dollars, or null if the platform's rate wasn't known. */
  fee: number | null;
  /** "paper", or a live leg's outcome: sending, filled, partial, unfilled, not_sent, failed or unknown. */
  status?: string;
  /** A live leg: contracts filled, its limit, the platform's order id and its answer. */
  quantity?: number;
  limit_price?: number | null;
  exchange_order_id?: string | null;
  message?: string | null;
  /** The platform's best ask (a buy) or bid (a sell) as it filled, and the contracts there. */
  best_price?: number | null;
  best_quantity?: number | null;
  /** A live leg: milliseconds from the fill being seen to the platform answering its order. */
  latency_ms?: number | null;
  /** The position in the contract after this leg (YES above zero, NO below); a live leg's is the platform's. */
  position?: number | null;
  /** The market hedge sent for this leg when it filled less than the other (Settings: Market hedge). */
  market_hedge?: { quantity: number; filled: number; price: number | null; limit?: number; status: string | null; exchange_order_id?: string | null; message?: string | null };
  /** Hedges done by hand and recorded on this leg (the Trades tab's Record hedge): already taken into its quantity, price and fee. */
  manual_hedges?: { quantity: number; price: number; fee: number; fill_id: string | null; at: string | null; recorded_at?: string;
    /** Sent to Kalshi from the Trades tab (not done elsewhere): the Kalshi order it filled from. */
    order_id?: string | null; sent?: boolean }[];
  /** The latest hedge order sent to Kalshi from the Trades tab for this leg: its fills are recorded as hedges by hand as they come. */
  kalshi_order?: KalshiHedgeOrder | null;
}

/** A hedge order sent to Kalshi from the Trades tab: at market (immediate-or-cancel) or a limit order left resting on the book. */
export interface KalshiHedgeOrder {
  order_id: string | null;
  kind: 'market' | 'limit';
  action: 'buy' | 'sell';
  /** The limit, YES dollars (99¢ to buy or 1¢ to sell at market). */
  price: number;
  quantity: number;
  filled: number;
  /** resting (on the book), filled, cancelled, done (an IOC's rest cancelled), refused or unknown. */
  status: string;
  placed_at: string;
  message?: string | null;
}

/** The trading screen's settings tab: paper latency (new paper orders reach the paper book this many milliseconds later,
 * while on) and the live cushion (cents worse than the price seen a live leg may fill; null: the default). */
export interface TradingOptions {
  paper_delay_on: boolean;
  paper_delay_ms: number;
  cushion_cents: number | null;
  /** The cushion when none is set (LIVE_CUSHION_CENTS on the server, or 2). */
  cushion_default: number;
  /** The auto trader's risky-price skips: a move this many cents within fast_seconds, and a book more than
   * max_past_cents past the threshold. Null: that check is off. */
  fast_move_cents?: number | null;
  fast_seconds?: number;
  max_past_cents?: number | null;
  /** The auto trader's order type: take both platforms at once (immediate-or-cancel), or rest a post-only order on
   * Polymarket priced off Kalshi and hedge each fill on Kalshi (trading/trading/resting.py), with its settings. */
  order_type?: 'ioc' | 'rest';
  rest_edge_cents?: number;
  worst_hedge_cents?: number;
  unhedged_cap?: number;
  rest_markets?: number;
  min_rest_ms?: number;
  settle_stop_seconds?: number;
  /** Live: a leg that doesn't fill is cancelled if still working and sent again at market. */
  market_hedge?: boolean;
  /** Its worst price, cents past the price seen for the leg (null: no cap). */
  market_hedge_cents?: number | null;
  /** The instrument groups the auto trader is active in (football, basketball, soccer, btc_daily, btc_hourly, btc_15m). */
  instrument_groups?: string[];
  /** Resting: an order stays put until Kalshi moves more than this many cents (null: off). */
  rest_hold_cents?: number | null;
  /** Resting: each hedge try after the first, this many cents worse (then at market, with the market hedge on). */
  hedge_step_cents?: number;
  /** Each instrument group's own values for some of these (auto_trader.GROUP_KEYS); a key not set uses the value for all groups. */
  group_options?: Record<string, Partial<Record<string, number | boolean | null>>>;
  /** Only markets where every platform's best YES bid is at least / ask at most this, cents (null: no bound). */
  min_bid_cents?: number | null;
  max_ask_cents?: number | null;
  /** Skip markets whose mid is in this middle band, cents (both, or neither: off). */
  skip_mid_from_cents?: number | null;
  skip_mid_to_cents?: number | null;
  /** A second band of mids to skip, the same way. */
  skip_mid2_from_cents?: number | null;
  skip_mid2_to_cents?: number | null;
  /** Each instrument group's kinds of market switched off (keys of market_types[group]); missing: all on. */
  off_types?: Record<string, string[]>;
  /** The auto trader's contracts a trade and IOC edge (cents) for every group without its own (group_options' quantity and
   * edge_cents). Kept with the auto trader's settings: the trading page adds them here for the settings tab. */
  quantity?: number | null;
  edge_cents?: number | null;
  /** Resting: the least Kalshi depth to hedge on, times the quantity, from its best price to the hedge's worst (null: off). */
  rest_min_depth?: number | null;
  /** A fast market is sat out this many seconds after its last fast move, then traded and quoted again (0: once the move leaves the window). */
  fast_pause_seconds?: number;
  /** Each sports group's kinds of market, [key, name], for the dropdown on its name (sent by the server). */
  market_types?: Record<string, [string, string][]>;
  /** Each sports group's subgroups (leagues), [id, name], each with its own optional settings (sent by the server). */
  subgroups?: Record<string, [string, string][]>;
  /** The subgroups switched off: their markets aren't traded though their group is on. */
  off_subgroups?: string[];
  /** Resting orders' dynamic settings (trading/trading/resting.py's docstring); null: off. */
  inplay_edge_cents?: number | null;
  inplay_quantity?: number | null;
  edge_per_move?: number | null;
  edge_per_spread?: number | null;
  late_edge_cents?: number | null;
  late_seconds?: number | null;
  depth_share?: number | null;
  max_imbalance?: number | null;
  fill_cooldown_seconds?: number | null;
  market_loss_limit?: number | null;
  /** All groups only: no more resting orders today once all markets together have lost this many dollars. */
  day_loss_limit?: number | null;
  /** IOC: trade only with at least this many contracts at or better than the price (null: any). */
  min_fill_contracts?: number | null;
}

/** A resting order on Polymarket (the shown team's terms) and the Kalshi price it was priced against. */
export interface RestingQuote {
  symbol: string;
  action: 'buy' | 'sell';
  price: number;
  quantity: number;
  filled: number;
  kalshi_price: number;
  live: boolean;
  state: 'placing' | 'resting' | 'cancelling' | 'done';
  order_id: string | null;
}

/** The auto trader's resting orders: those up now, contracts whose hedge is on its way or didn't fill, and markets stopped. */
export interface RestingState {
  quotes: RestingQuote[];
  hedging: number;
  unhedged: number;
  stopped: Record<string, string>;
  notes: Record<string, string>;
}

export interface PaperFill {
  order_id: number;
  trade_id?: string;
  live?: boolean;
  symbol: string;
  book: BookId;
  side: 'buy' | 'sell';
  price: number;
  /** Contracts traded: a live fill, those both platforms filled once they answered. */
  quantity: number;
  /** A live fill cut to what both platforms filled: the contracts the paper book matched. */
  matched_quantity?: number;
  /** Its order's limit, the book's best price to trade against when the order went in (trading
   * screen; null before it was recorded), and when it went in. */
  limit?: number | null;
  arrival?: number | null;
  placed?: string | null;
  /** Placed by the auto trader. */
  auto?: boolean;
  /** A paper order sent with simulated latency: how long it took to reach the book, milliseconds (null: none). */
  delay_ms?: number | null;
  legs: PaperLeg[];
  fees: number;
  fees_known: boolean;
  gross_pnl: number;
  /** After fees; the two legs cancel out at settlement, so this is locked in. */
  net_pnl: number;
  /** Net P/L of every fill up to this one. */
  total_pnl: number;
  at: string;
  /** Not a trade: a finished market's holding closed at its result (see withSettlements). */
  settlement?: boolean;
  /** Its game's Kalshi market. */
  ticker?: string | null;
  /** A resting Polymarket order's fill hedged on Kalshi (the auto trader's other order type). */
  resting?: boolean;
  /** A live fill: the P/L the paper book expected when it matched (gross_pnl and net_pnl are from what the legs filled at). */
  expected_gross_pnl?: number;
  expected_net_pnl?: number;
  /** Contracts one leg filled beyond the other (an open position), marked at what closing them would bring now
   * (markFill): already in gross_pnl and net_pnl. Absent when the trade is fully hedged. */
  open_pnl?: number;
  /** net_pnl without open_pnl: the hedged contracts' locked P/L less every fee paid. */
  realized_net_pnl?: number;
  /** Each open leg's mark; `price` null when there's no price for it (then left out of open_pnl). */
  open_marks?: OpenMark[];
}

/** How a fill's unhedged contracts on one platform were marked (markFill). */
export interface OpenMark {
  platform: string;
  /** buy: long YES (marked at the bid); sell: short YES (at the ask). */
  action: 'buy' | 'sell';
  contracts: number;
  price: number | null;
  /** result: the market settled at it; bid/ask: the platform's book now; last: the last price the server saw. */
  source: 'result' | 'bid' | 'ask' | 'last' | null;
}

/** The server's prices for marking open positions in markets not on show now, and finished markets' results. */
export interface PositionMark {
  /** What a YES paid (1 or 0) once the market settled. */
  result?: number | null;
  /** The last bid and ask seen, by platform. */
  quotes?: Record<string, { bid: number | null; ask: number | null }>;
}

/** A platform's paper account: positions are YES contracts by symbol (below zero: NO). */
export interface PaperAccount {
  start: number;
  cash: number;
  fees: number;
  positions: Record<string, number>;
}

export interface PaperState {
  /** The auto trader's resting orders (local server). */
  resting?: RestingState;
  orders: PaperOrder[];
  fills: PaperFill[];
  accounts: Record<string, PaperAccount>;
  total_pnl: number;
  /** Live trading (local server): whether it's on, whether it can be, and if not why. */
  live?: LiveStatus;
  /** The real accounts' balances, by platform, read when an order is sent there (local server). */
  exchange_balances?: Record<string, ExchangeBalance>;
  /** The trading screen's auto trader (local server, see trading/trading/auto_trader.py). */
  auto?: AutoState;
  /** The trading screen's settings tab (see trading/trading/auto_trader.py Options). */
  options?: TradingOptions;
  /** Finished markets the paper accounts were paid out on since their last reset (local server). */
  settlements?: Settlement[];
  /** By symbol: prices and results for marking open positions (markFill) in markets not on show now (local server). */
  marks?: Record<string, PositionMark>;
}

/** A finished market: what was held of it closed at its result (value: what a YES paid, 1 or 0). */
export interface Settlement {
  symbol: string;
  ticker: string;
  value: number;
  at: string;
}

/** The auto trader: on or off (paper or live, and why it stopped by itself), its settings, the
 * markets it trades, what it last did in each, and its trades' P/L by market (paper and live apart). */
export interface AutoState {
  on: boolean;
  /** Paper or live: the Live switch when it was switched on. */
  mode: 'paper' | 'live';
  reason: string | null;
  settings: AutoSettings;
  /** The markets it trades, most traded first. */
  selected: string[];
  activity: Record<string, AutoActivity>;
  pnl: Record<'paper' | 'live', Record<string, AutoTally>>;
}

/** Global: the same for every market it trades. */
export type RankBy = 'total' | '5m' | 'volatility' | 'manual';

export interface AutoSettings {
  /** Contracts a trade. */
  quantity: number;
  /** Dollars wanted beyond breakeven. */
  edge: number;
  /** A market's Kalshi volume (contracts traded), at least. */
  min_volume: number;
  /** The most traded markets above min_volume, at most. */
  top: number;
  /** How its markets are picked: the top ones by Kalshi's total volume, both platforms' last 5 minutes, or the mid's
   * moves over the last hour (volatility); or 'manual': just the markets ticked (manual). */
  rank_by?: RankBy;
  /** The markets ticked, traded when rank_by is 'manual'. */
  manual?: string[];
}

export interface AutoActivity {
  /** What it last did, or why it didn't trade. */
  note: string | null;
  trades: number;
  last_at: string | null;
  /** A live trade of it is waiting for both platforms' answers. */
  pending: boolean;
}

/** A market's auto trades' fills, added up (dollars). */
export interface AutoTally {
  fills: number;
  contracts: number;
  gross: number;
  fees: number;
  net: number;
}

export interface ExchangeBalance {
  available: number | null;
  portfolio_value: number | null;
  /** When the platform last changed it (ms). */
  at: number | null;
  error: string | null;
}

export interface LiveStatus {
  on: boolean;
  available: boolean;
  reasons: string[];
}


export interface SpreadSide {
  price: number | null;
  quantity: number | null;
}

/**
 * A spread book's bid and ask from a snapshot (as the backend works them out, app/paper_trading.py):
 * its bid is selling the first platform at its bid and buying the second at its ask; its ask is
 * buying the first at its ask and selling the second at its bid. Sizes are what both legs offer.
 */
export function spreadBook(snapshot: MarketSnapshot, first: string, second: string): { bid: SpreadSide; ask: SpreadSide } {
  const quote = (name: string) => snapshot.exchanges.find((q) => q.exchange === name);
  const a = quote(first);
  const b = quote(second);
  const side = (priceA?: string | null, sizeA?: string | null, priceB?: string | null, sizeB?: string | null): SpreadSide => {
    if (priceA == null || priceB == null || sizeA == null || sizeB == null) {
      return { price: null, quantity: null };
    }
    return { price: Math.round((Number(priceA) - Number(priceB)) * 1e6) / 1e6, quantity: Math.min(Number(sizeA), Number(sizeB)) };
  };
  return {
    bid: side(a?.bid, a?.bid_quantity, b?.ask, b?.ask_quantity),
    ask: side(a?.ask, a?.ask_quantity, b?.bid, b?.bid_quantity),
  };
}

/** Dollars as signed cents, e.g. -0.035 -> "−3.5¢", 0.02 -> "+2¢". */
export function signedCents(dollars: number | null | undefined): string {
  if (dollars == null) {
    return '–';
  }
  const value = Math.round(dollars * 1000) / 10;
  const text = Number.isInteger(value) ? String(Math.abs(value)) : Math.abs(value).toFixed(1);
  return `${value < 0 ? '−' : value > 0 ? '+' : ''}${text}¢`;
}

