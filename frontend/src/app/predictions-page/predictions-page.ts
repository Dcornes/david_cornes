import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Direction, ExchangeQuote, FeedState, HistoryPoint, MarketSnapshot, MarketStream, StreamStatus } from '../shared/markets/market-stream';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { PriceChart } from '../shared/markets/price-chart';
import { SiteNav } from '../site-nav/site-nav';
import { pageMode } from '../pages';
import { SIMULATED_PLATFORMS, simulatedGames } from './simulated-games';
import { afterFees, crossProfit, CrossProfit, oneContractFee, pointAfterFees, SCHEDULE_PRICES, TakerRates } from './fees';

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
  imports: [DatePipe, DecimalPipe, PriceChart, RouterLink, SiteNav, TimeZonePipe],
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
  protected readonly games = signal<GameInfo[] | undefined>(undefined); // undefined: not heard yet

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

  protected links(game: GameInfo): [string, string][] {
    return Object.entries(game.links);
  }

  ngOnInit(): void {
    this.market.listen('games', (data) => this.games.set(data as GameInfo[]));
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
