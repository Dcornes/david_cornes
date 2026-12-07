import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, effect, inject, OnInit, signal, untracked } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Direction, ExchangeQuote, FeedState, HistoryPoint, MarketSnapshot, MarketStream, StreamStatus } from '../shared/markets/market-stream';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { PriceChart } from '../shared/markets/price-chart';
import { SiteNav } from '../site-nav/site-nav';
import { pageMode } from '../pages';
import { SIMULATED_PLATFORMS, SIMULATED_RATES, simulatedGames } from './simulated-games';
import { Crossing, CrossingTracker, LOG_SIZE } from './crossings';
import { PaperState } from './paper';
import { PaperSummary } from './paper-summary';
import { SpreadBooks } from './spread-books';
import { afterFees, crossProfit, CrossProfit, oneContractFee, pointAfterFees, SCHEDULE_PRICES, TakerRates, takerFee } from './fees';

/** A game on show, from the `games` event; `symbol` is its contract's snapshot. */
export interface GameInfo {
  id: string;
  title: string;
  start: string | null;
  symbol: string;
  teams: { code: string; name: string }[];
  links: Record<string, string>;
  fees?: TakerRates;
}

type FeedView = FeedState | 'unknown';

const FEED_LABELS: Record<FeedView, string> = {
  connecting: 'Connecting…',
  live: 'Live',
  quiet: 'No recent updates',
  reconnecting: 'Reconnecting',
  stopped: 'Stopped',
  unknown: 'Unknown',
};

/**
 * Three of the most traded sports games (NFL and NBA) on Kalshi and Polymarket, compared like the live markets page:
 * each game's first-listed team's "wins" contract is a pair, and the two platforms are its
 * exchanges. Prices are dollars per contract that pays $1 if the team wins, so 53¢ is also a
 * 53% chance.
 */
const STATUS_LABELS: Record<StreamStatus, string> = {
  connecting: 'Connecting…',
  live: 'Live',
  reconnecting: 'Reconnecting…',
  paused: 'Paused',
};

@Component({
  imports: [DatePipe, DecimalPipe, PaperSummary, PriceChart, RouterLink, SiteNav, SpreadBooks, TimeZonePipe],
  providers: [MarketStream],
  selector: 'app-predictions-page',
  styleUrls: ['../shared/markets/markets.css', './predictions-page.css'],
  templateUrl: './predictions-page.html',
})
export class PredictionsPage implements OnInit {
  protected readonly market = inject(MarketStream);
  /** Made-up games, platforms and prices, worked out in the browser (see pages.ts). */
  protected readonly simulated = pageMode('predictions') === 'simulated';
  protected readonly platforms = this.simulated ? SIMULATED_PLATFORMS : ['Kalshi', 'Polymarket'];
  private readonly listed = signal<GameInfo[] | undefined>(undefined); // undefined: not heard yet
  /** Paper orders and fills on the spread books: only sent by a local server (null until then). */
  protected readonly paper = signal<PaperState | null>(null);
  /** With paper trading: the markets, or the paper trading summary (balances at each platform). */
  protected readonly tab = signal<'markets' | 'summary'>('markets');
  /** Simulated mode's made-up fee rates, which the visitor can change. */
  protected readonly feeRates = signal<Record<string, number>>({ ...SIMULATED_RATES });
  /** The games on show; in simulated mode, with the fee rates the visitor chose. */
  protected readonly games = computed(() => {
    const games = this.listed();
    return this.simulated && games ? games.map((game) => ({ ...game, fees: this.feeRates() })) : games;
  });

  /** Each game on show with its contract's latest snapshot (once it has arrived), in the games' order. */
  protected readonly rows = computed(() => {
    const bySymbol = new Map(this.market.snapshots().map((s) => [s.symbol, s]));
    return (this.games() ?? []).map((game) => ({ game, snapshot: bySymbol.get(game.symbol) }));
  });

  /** Whether the charts (every game's) include the platforms' estimated fees. */
  protected readonly withFees = signal(false);

  /** symbol -> its chart's points, and whether they include fees (only if both rates are known). */
  protected readonly charts = computed(() => {
    const history = this.market.history();
    const charts: Record<string, { points: HistoryPoint[]; feesKnown: boolean; withFees: boolean }> = {};
    for (const { symbol, fees } of this.games() ?? []) {
      const points = history[symbol] ?? [];
      const feesKnown = this.platforms.every((platform) => fees?.[platform] != null);
      const withFees = feesKnown && this.withFees();
      charts[symbol] = { points: withFees ? points.map((p) => pointAfterFees(p, fees ?? {})) : points, feesKnown, withFees };
    }
    return charts;
  });

  /** Each game's id -> its fee schedule: both platforms' fees for one contract at each price. */
  protected readonly feeSchedules = computed(() => {
    const schedules: Record<string, { prices: string; fees: string[] }[]> = {};
    for (const { id, fees } of this.games() ?? []) {
      schedules[id] = SCHEDULE_PRICES.map((price) => ({
        prices: price === 50 ? '50¢' : `${price}¢ or ${100 - price}¢`,
        fees: this.platforms.map((platform) => {
          const rate = fees?.[platform];
          return rate == null ? '–' : oneContractFee(platform, price / 100, rate);
        }),
      }));
    }
    return schedules;
  });

  /** The badge by the page's name: whether prices are streaming. */
  protected readonly statusLabel = computed(() => (this.simulated ? 'Simulated' : STATUS_LABELS[this.market.status()]));

  protected readonly feedRows = computed(() => {
    const connected = this.market.status() === 'live';
    return this.market.feeds().map((feed) => {
      const lastUpdate = this.market.lastUpdates()[feed.exchange];
      const view: FeedView = connected ? feed.state : 'unknown';
      const label = this.simulated && view === 'live' ? 'Simulated' : FEED_LABELS[view];
      return { ...feed, view, label, lastUpdate };
    });
  });

  /** Simulated mode's crossings since the page was opened, for the summary and the log. */
  protected readonly crossings = new CrossingTracker();
  protected readonly logSize = LOG_SIZE;
  protected readonly crossingTotals = this.crossings.totals((symbol) => this.feesFor(symbol));

  constructor() {
    if (this.simulated) {
      // Only in simulated mode: real platforms' terms may not allow keeping their prices.
      effect(() => {
        const snapshots = this.market.snapshots();
        untracked(() => snapshots.forEach((snapshot) => this.crossings.observe(snapshot, Date.now())));
      });
    }
  }

  private feesFor(symbol: string): TakerRates | undefined {
    return this.games()?.find((game) => game.symbol === symbol)?.fees;
  }

  /** A crossing's profit or loss if traded as soon as it appeared, with today's rates. */
  protected crossingProfit(crossing: Crossing): CrossProfit | null {
    return crossProfit(crossing.bid, crossing.ask, this.feesFor(crossing.symbol));
  }

  /** How long a crossing lasted (or has lasted so far), e.g. "4 s" or "1 min 5 s". */
  protected lasted(crossing: Crossing): string {
    const seconds = Math.max(0, Math.round(((crossing.end ?? this.crossings.now()) - crossing.start) / 1000));
    return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min ${seconds % 60} s`;
  }

  /** 0.075 -> "7.5%"; null -> "–". */
  protected percent(share: number | null | undefined): string {
    if (share == null) {
      return '–';
    }
    return `${Number((share * 100).toFixed(1))}%`;
  }

  /** Set a platform's made-up fee rate, in percent (0 to 10). */
  protected setRate(platform: string, percent: number): void {
    if (Number.isFinite(percent)) {
      this.feeRates.update((rates) => ({ ...rates, [platform]: Math.min(Math.max(percent, 0), 10) / 100 }));
    }
  }

  protected resetRates(): void {
    this.feeRates.set({ ...SIMULATED_RATES });
  }

  protected readonly ratesAreDefault = computed(() =>
    Object.entries(SIMULATED_RATES).every(([platform, rate]) => this.feeRates()[platform] === rate),
  );

  /**
   * How big a crossing has to be to make money after both fees, near 50¢ and near 20¢ or 80¢: the
   * two trades are at about the same price, so it's both rates × price × (1 − price).
   */
  protected readonly breakEven = computed(() => {
    const both = Object.values(this.feeRates()).reduce((sum, rate) => sum + rate, 0);
    const cents = (price: number) => `${(both * price * (1 - price) * 100).toFixed(2)}¢`;
    return { middle: cents(0.5), edge: cents(0.2) };
  });

  /**
   * The worked example in "How crossings work": buy at 47¢ on the first platform and sell at 50¢ on
   * the second, with their fee rates (null if either isn't known).
   */
  protected readonly example = computed(() => {
    const rates = this.simulated ? this.feeRates() : this.games()?.[0]?.fees;
    const [buyOn, sellOn] = this.platforms;
    const [buyRate, sellRate] = [rates?.[buyOn], rates?.[sellOn]];
    if (buyRate == null || sellRate == null) {
      return null;
    }
    const [buyFee, sellFee] = [takerFee(0.47, buyRate), takerFee(0.5, sellRate)];
    const cents = (dollars: number) => `${(dollars * 100).toFixed(2)}¢`;
    const left = 0.03 - buyFee - sellFee;
    return {
      buyOn,
      sellOn,
      buyFee: cents(buyFee),
      sellFee: cents(sellFee),
      left: `${left < 0 ? '-' : ''}${cents(Math.abs(left))}`,
      profitable: left > 0,
    };
  });

  protected links(game: GameInfo): [string, string][] {
    return Object.entries(game.links);
  }

  ngOnInit(): void {
    this.market.listen('games', (data) => this.listed.set(data as GameInfo[]));
    this.market.listen('paper', (data) => this.paper.set(data as PaperState));
    if (this.simulated) {
      this.market.simulate(simulatedGames());
    } else {
      this.market.connect('/api/predictions/stream');
    }
  }

  /** "0.53" -> "53¢" (tenths of a cent when the price has them). */
  protected cents(price: string | null | undefined): string {
    if (price == null) {
      return '–';
    }
    const value = Math.round(Number(price) * 1000) / 10;
    return `${Number.isInteger(value) ? value : value.toFixed(1)}¢`;
  }

  /** How far one platform's bid is above the other's ask, in cents. */
  protected gap(snapshot: MarketSnapshot): string {
    if (!snapshot.best_bid || !snapshot.best_ask) {
      return '';
    }
    return this.cents(String(Number(snapshot.best_bid.price) - Number(snapshot.best_ask.price)));
  }

  /** What's left of a crossing after both platforms' estimated taker fees, e.g. "+0.9¢ after fees". */
  protected net(game: GameInfo, bid: string, bidExchange: string, ask: string, askExchange: string): string {
    const left = afterFees(Number(bid), game.fees?.[bidExchange], Number(ask), game.fees?.[askExchange]);
    if (left === null) {
      return 'fees unavailable';
    }
    const text = this.cents(String(left));
    return `${parseFloat(text) > 0 ? '+' : ''}${text} after fees`;
  }

  /** The same for the best bid and ask, while they're crossed (otherwise empty). */
  protected crossNet(game: GameInfo, s: MarketSnapshot | undefined): string {
    const { best_bid: bid, best_ask: ask } = s ?? {};
    return s?.crossed && bid && ask ? this.net(game, bid.price, bid.exchange, ask.price, ask.exchange) : '';
  }

  /** The tradeable amount and its profit or loss while crossed, otherwise null. */
  protected profit(game: GameInfo, s: MarketSnapshot | undefined): CrossProfit | null {
    return s?.crossed && s.best_bid && s.best_ask ? crossProfit(s.best_bid, s.best_ask, game.fees) : null;
  }

  /** A profit or loss in dollars, e.g. "+$4.94" or "-$2.00". */
  protected dollars(value: number): string {
    const cents = Math.round(value * 100);
    const amount = Math.abs(cents / 100).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
    return `${cents > 0 ? '+' : cents < 0 ? '-' : ''}$${amount}`;
  }

  /** Green for a profit, red for a loss. */
  protected profitClass(value: number | null | undefined): string {
    const cents = Math.round((value ?? 0) * 100);
    return cents > 0 ? 'profit' : cents < 0 ? 'loss' : '';
  }

  /**
   * A platform's bid or ask size. Table rows are only sent when a size moves by more than 1,000 (or
   * a price changes), but the best bid and ask always have their current sizes, so while crossed
   * those are shown: they're what the tradeable amount comes from.
   */
  protected size(s: MarketSnapshot, q: ExchangeQuote, side: 'bid' | 'ask'): string | null {
    const best = side === 'bid' ? s.best_bid : s.best_ask;
    if (s.crossed && best?.exchange === q.exchange) {
      return best.quantity;
    }
    return side === 'bid' ? q.bid_quantity : q.ask_quantity;
  }

  /** A chart axis or tooltip price in cents. */
  protected readonly formatCents = (value: number): string => this.cents(String(value));

  /** Scroll to a pair or game (without the router treating the link as a navigation). */
  protected jump(event: Event, id: string): void {
    event.preventDefault();
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  protected moveClass(direction: Direction | undefined): string {
    return direction === 1 ? 'up' : direction === -1 ? 'down' : '';
  }
}
