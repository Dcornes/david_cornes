import { DatePipe, DecimalPipe } from '@angular/common';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Direction, FeedState, MarketSnapshot, MarketStream } from '../markets-page/market-stream';
import { TimeZonePipe } from '../markets-page/time-zone.pipe';
import { SiteNav } from '../site-nav/site-nav';

/** Which game is being compared, sent as a `game` event (null while none is found). */
export interface GameInfo {
  title: string;
  start: string | null;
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
 * The same NFL game on Kalshi and Polymarket, compared like the live markets page: each team's
 * "wins" contract is a pair, and the two platforms are its exchanges. Prices are dollars per
 * contract that pays $1 if the team wins, so 53¢ is also a 53% chance.
 */
@Component({
  imports: [DatePipe, DecimalPipe, RouterLink, SiteNav, TimeZonePipe],
  providers: [MarketStream],
  selector: 'app-predictions-page',
  styleUrls: ['../markets-page/markets-page.css', './predictions-page.css'],
  templateUrl: './predictions-page.html',
})
export class PredictionsPage implements OnInit {
  protected readonly market = inject(MarketStream);
  protected readonly game = signal<GameInfo | null | undefined>(undefined); // undefined: not heard yet

  /** Away team first, as the game is listed. */
  protected readonly snapshots = computed(() => {
    const order = (this.game()?.teams ?? []).map((t) => t.name + ' win');
    return [...this.market.snapshots()].sort((a, b) => order.indexOf(a.symbol) - order.indexOf(b.symbol));
  });

  protected readonly feedRows = computed(() => {
    const connected = this.market.status() === 'live';
    return this.market.feeds().map((feed) => {
      const lastUpdate = this.market.lastUpdates()[feed.exchange];
      const view: FeedView = connected ? feed.state : 'unknown';
      return { ...feed, view, label: FEED_LABELS[view], lastUpdate };
    });
  });

  protected readonly links = computed(() => Object.entries(this.game()?.links ?? {}));

  ngOnInit(): void {
    this.market.listen('game', (data) => {
      const game = data as GameInfo | null;
      if (game?.title !== this.game()?.title) {
        this.market.clear(); // another game: its teams replace these
      }
      this.game.set(game);
    });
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

  protected moveClass(direction: Direction | undefined): string {
    return direction === 1 ? 'up' : direction === -1 ? 'down' : '';
  }
}
