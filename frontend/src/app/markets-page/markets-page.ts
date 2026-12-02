import { DatePipe } from '@angular/common';
import { Component, computed, inject, OnInit, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { SiteNav } from '../site-nav/site-nav';
import { Direction, FeedState, MarketSnapshot, MarketStream, StreamStatus } from '../shared/markets/market-stream';
import { TimeZonePipe } from '../shared/time-zone.pipe';
import { PriceChart } from '../shared/markets/price-chart';
import { withoutConverted } from './without-converted';
import { pageMode } from '../pages';
import { simulatedMarkets } from './simulated-markets';

/** Where the viewer's "show converted prices" choice is remembered (this browser only). */
const SHOW_CONVERTED_KEY = 'markets.showConverted';

/**
 * The server judges each feed (including "quiet": no message from the exchange for a minute,
 * timed by its own clock, counting messages whose prices didn't change). unknown: we've lost
 * our own connection to the server, so we can't say.
 */
type FeedView = FeedState | 'unknown';

const FEED_LABELS: Record<FeedView, string> = {
  connecting: 'Connecting…',
  live: 'Live',
  quiet: 'No recent updates',
  reconnecting: 'Reconnecting',
  stopped: 'Stopped',
  unknown: 'Unknown',
};

const STATUS_LABELS: Record<StreamStatus, string> = {
  connecting: 'Connecting…',
  live: 'Live',
  reconnecting: 'Reconnecting…',
  paused: 'Paused',
};

@Component({
  imports: [DatePipe, PriceChart, RouterLink, SiteNav, TimeZonePipe],
  providers: [MarketStream],
  selector: 'app-markets-page',
  styleUrls: ['../shared/markets/markets.css', './markets-page.css'],
  templateUrl: './markets-page.html',
})
export class MarketsPage implements OnInit {
  protected readonly market = inject(MarketStream);
  /** Made-up prices from made-up exchanges, worked out in the browser (see pages.ts). */
  protected readonly simulated = pageMode('markets') === 'simulated';

  /** Whether to include exchanges whose prices were converted from THB/KRW with an exchange rate. */
  protected readonly showConverted = signal(loadShowConverted());

  /** Snapshots as shown: without converted exchanges (and with best prices recalculated) when hidden. */
  protected readonly snapshots = computed(() =>
    this.showConverted() ? this.market.snapshots() : this.market.snapshots().map(withoutConverted),
  );

  /** One row per exchange for the status section. */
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

  ngOnInit(): void {
    if (this.simulated) {
      this.market.simulate(simulatedMarkets());
    } else {
      this.market.connect();
    }
  }

  /** How far one exchange's bid is above another's ask. */
  protected gap(snapshot: MarketSnapshot): string {
    if (!snapshot.best_bid || !snapshot.best_ask) {
      return '';
    }
    return formatDifference(snapshot.best_bid.price, snapshot.best_ask.price);
  }

  protected setShowConverted(show: boolean): void {
    this.showConverted.set(show);
    try {
      localStorage.setItem(SHOW_CONVERTED_KEY, String(show));
    } catch {
      // Storage can be unavailable (private mode, blocked); the choice just isn't remembered.
    }
  }

  /** USDT in BTC-USDT. */
  protected quoteOf(symbol: string): string {
    return symbol.split('-')[1] ?? '';
  }

  /** A chart axis or tooltip price: cents for prices over 100, more places for smaller ones. */
  protected readonly formatPrice = (value: number): string =>
    value.toLocaleString('en-US', { maximumFractionDigits: Math.abs(value) >= 100 ? 2 : 4 });

  /** Scroll to a pair or game (without the router treating the link as a navigation). */
  protected jump(event: Event, id: string): void {
    event.preventDefault();
    document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  protected moveClass(direction: Direction | undefined): string {
    return direction === 1 ? 'up' : direction === -1 ? 'down' : '';
  }
}

function loadShowConverted(): boolean {
  try {
    return localStorage.getItem(SHOW_CONVERTED_KEY) !== 'false';
  } catch {
    return true;
  }
}

/** a - b without float noise, using as many decimals as the inputs have. */
function formatDifference(a: string, b: string): string {
  const decimals = Math.max(decimalPlaces(a), decimalPlaces(b));
  return (Number(a) - Number(b)).toFixed(decimals);
}

function decimalPlaces(value: string): number {
  return value.includes('.') ? value.split('.')[1].length : 0;
}
