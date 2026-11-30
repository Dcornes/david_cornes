import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Direction, FeedState, MarketSnapshot, MarketStream, StreamStatus } from '../shared/markets/market-stream';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { PriceChart } from '../shared/markets/price-chart';
import { SiteNav } from '../site-nav/site-nav';

/** A game on show, from the `games` event; `symbol` is its contract's snapshot. */
export interface GameInfo {
  id: string;
  title: string;
  start: string | null;
  symbol: string;
  teams: { code: string; name: string }[];
  links: Record<string, string>;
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
  protected readonly games = signal<GameInfo[] | undefined>(undefined); // undefined: not heard yet

  /** Each game on show with its contract's latest snapshot (once it has arrived), in the games' order. */
  protected readonly rows = computed(() => {
    const bySymbol = new Map(this.market.snapshots().map((s) => [s.symbol, s]));
    return (this.games() ?? []).map((game) => ({ game, snapshot: bySymbol.get(game.symbol) }));
  });

  /** The snapshots of the games on show (ended games' are left out). */
  protected readonly snapshots = computed(() =>
    this.rows().flatMap((r) => (r.snapshot ? [r.snapshot] : [])),
  );

  /** The badge by the page's name: whether prices are streaming. */
  protected readonly statusLabel = computed(() => STATUS_LABELS[this.market.status()]);

  protected readonly feedRows = computed(() => {
    const connected = this.market.status() === 'live';
    return this.market.feeds().map((feed) => {
      const lastUpdate = this.market.lastUpdates()[feed.exchange];
      const view: FeedView = connected ? feed.state : 'unknown';
      return { ...feed, view, label: FEED_LABELS[view], lastUpdate };
    });
  });

  protected links(game: GameInfo): [string, string][] {
    return Object.entries(game.links);
  }

  ngOnInit(): void {
    this.market.listen('games', (data) => this.games.set(data as GameInfo[]));
    this.market.connect('/api/predictions/stream');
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
