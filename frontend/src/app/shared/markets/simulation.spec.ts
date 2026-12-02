import { simulatedMarkets, SIMULATED_EXCHANGES } from '../../markets-page/simulated-markets';
import { SIMULATED_GAMES, SIMULATED_PLATFORMS, simulatedGames } from '../../predictions-page/simulated-games';
import { FeedStatus, HISTORY_MS, HistoryPoint, MarketSnapshot } from './market-stream';
import { seeded, SimulatedMarkets, STEP_MS } from './simulation';

/** Real exchanges, prediction markets and leagues: none should appear in simulated data. */
const REAL_NAMES =
  /kalshi|polymarket|binance|kraken|crypto\.com|coinbase|okx|bitstamp|gemini|bitfinex|nfl|nba|panthers|buccaneers|BTC|ETH|USDT/i;

/** A simulation's snapshots, one per instrument per step, over `steps` seconds. */
function run(simulation: SimulatedMarkets, steps: number): MarketSnapshot[] {
  const start = Date.parse('2026-12-02T12:00:00Z');
  return Array.from({ length: steps }, (_, i) => simulation.step(start + i * STEP_MS)).flat();
}

describe('Simulated prices', () => {
  for (const [name, make, venues] of [
    ['markets', simulatedMarkets, SIMULATED_EXCHANGES],
    ['prediction markets', simulatedGames, SIMULATED_PLATFORMS],
  ] as const) {
    describe(name, () => {
      const snapshots = run(make(seeded(1)), 3000);

      it('only use made-up names', () => {
        expect(JSON.stringify(snapshots)).not.toMatch(REAL_NAMES);
        for (const s of snapshots) {
          expect(s.exchanges.map((q) => q.exchange)).toEqual([...venues]);
        }
      });

      it('give each venue a bid below its ask, and work out the best prices like the server', () => {
        for (const s of snapshots) {
          for (const q of s.exchanges) {
            expect(Number(q.bid)).toBeLessThan(Number(q.ask));
            expect(Number(q.bid_quantity)).toBeGreaterThan(0);
          }
          const bids = s.exchanges.map((q) => Number(q.bid));
          const asks = s.exchanges.map((q) => Number(q.ask));
          expect(Number(s.best_bid!.price)).toBe(Math.max(...bids));
          expect(Number(s.best_ask!.price)).toBe(Math.min(...asks));
          expect(s.crossed).toBe(Math.max(...bids) > Math.min(...asks));
          expect(Number(s.spread)).toBeCloseTo(Math.min(...asks) - Math.max(...bids), 6);
        }
      });

      it('cross now and then, but not most of the time', () => {
        const crossed = snapshots.filter((s) => s.crossed).length / snapshots.length;
        expect(crossed).toBeGreaterThan(0.01);
        expect(crossed).toBeLessThan(0.3);
      });

      it("track the past hour's largest crossing", () => {
        const last = snapshots.at(-1)!;
        const hourAgo = Date.parse(last.exchanges[0].timestamp) - HISTORY_MS;
        const recent = snapshots.filter(
          (s) => s.symbol === last.symbol && s.crossed && Date.parse(s.max_cross!.at) > hourAgo,
        );
        const largest = Math.max(...recent.map((s) => Number(s.best_bid!.price) - Number(s.best_ask!.price)));
        expect(Number(last.max_cross!.gap)).toBeCloseTo(largest, 6);
      });
    });
  }

  it("keep contracts' prices between 1¢ and 99¢, in whole cents", () => {
    for (const s of run(simulatedGames(seeded(2)), 5000)) {
      for (const q of s.exchanges) {
        for (const price of [q.bid, q.ask]) {
          expect(Number(price)).toBeGreaterThanOrEqual(0.01);
          expect(Number(price)).toBeLessThanOrEqual(0.99);
          expect(price).toMatch(/^0\.\d\d$/);
        }
      }
    }
  });

  it('fill in the past hour, send the games and statuses, then a price each second until stopped', () => {
    vi.useFakeTimers();
    try {
      const received: MarketSnapshot[] = [];
      let history: Record<string, HistoryPoint[]> = {};
      let feeds: FeedStatus[] = [];
      const events: [string, unknown][] = [];
      const stop = simulatedGames(seeded(3)).start({
        receive: (s) => received.push(s),
        feeds: { set: (f) => (feeds = f) },
        history: { set: (h) => (history = h) },
        emit: (event, data) => events.push([event, data]),
      });
      expect(events).toEqual([['games', SIMULATED_GAMES]]);
      expect(feeds.map((f) => [f.exchange, f.state])).toEqual(SIMULATED_PLATFORMS.map((p) => [p, 'live']));
      expect(Object.keys(history)).toEqual(SIMULATED_GAMES.map((g) => g.symbol));
      expect(history[SIMULATED_GAMES[0].symbol].length).toBe(359); // every 10 s
      expect(received.length).toBe(3); // one for each game, at once

      vi.advanceTimersByTime(5 * STEP_MS);
      expect(received.length).toBe(18);
      stop();
      vi.advanceTimersByTime(5 * STEP_MS);
      expect(received.length).toBe(18);
    } finally {
      vi.useRealTimers();
    }
  });

  it('fill in the past hour with crossings no bigger than live ones', () => {
    const now = Date.parse('2026-12-02T12:00:00Z');
    // The largest crossing of an hour, filled in at once (10 s steps) or live (1 s steps).
    const largest = (snapshots: MarketSnapshot[]) => Math.max(0, ...snapshots.map((s) => Number(s.max_cross?.gap ?? 0)));
    for (const make of [simulatedMarkets, simulatedGames]) {
      for (const seed of [4, 5, 6]) {
        const filled = make(seeded(seed));
        filled.pastHour(now);
        const live = run(make(seeded(seed + 10)), 3600);
        expect(largest(filled.step(now))).toBeLessThanOrEqual(2 * largest(live.slice(-2)) + 0.011);
      }
    }
  });

  it('are the same every time for the same seed, and differ for another', () => {
    const prices = (seed: number) => JSON.stringify(run(simulatedMarkets(seeded(seed)), 50));
    expect(prices(7)).toBe(prices(7));
    expect(prices(7)).not.toBe(prices(8));
  });
});
