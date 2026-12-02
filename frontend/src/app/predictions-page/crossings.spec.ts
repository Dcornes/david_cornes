import { MarketSnapshot } from '../shared/markets/market-stream';
import { CrossingTracker, LOG_SIZE } from './crossings';

const RATES = { 'Platform A': 0.06, 'Platform B': 0.04 };

/** A contract's snapshot: Platform B's bid against Platform A's ask, with their sizes. */
function snapshot(bid: string, ask: string, symbol = 'Herons win', bidSize = '100', askSize = '40'): MarketSnapshot {
  return {
    symbol,
    exchanges: [],
    best_bid: { price: bid, quantity: bidSize, exchange: 'Platform B' },
    best_ask: { price: ask, quantity: askSize, exchange: 'Platform A' },
    spread: String(Number(ask) - Number(bid)),
    crossed: Number(bid) > Number(ask),
  };
}

describe('CrossingTracker', () => {
  it('logs each crossing from when it starts to when it ends, keeping its first prices and largest gap', () => {
    const tracker = new CrossingTracker();
    tracker.observe(snapshot('0.45', '0.47'), 0);
    tracker.observe(snapshot('0.50', '0.47'), 1000); // crossed by 3¢
    tracker.observe(snapshot('0.52', '0.47'), 2000); // 5¢
    expect(tracker.log().map((c) => [c.start, c.end, c.bid.price, c.ask.price, c.largest])).toEqual([[1000, null, '0.50', '0.47', expect.closeTo(0.05)]]);

    tracker.observe(snapshot('0.46', '0.47'), 4000); // over
    tracker.observe(snapshot('0.49', '0.48'), 5000); // a new one
    expect(tracker.log().map((c) => [c.start, c.end])).toEqual([
      [5000, null],
      [1000, 4000],
    ]);
  });

  it('notes the same snapshot only once', () => {
    const tracker = new CrossingTracker();
    const s = snapshot('0.50', '0.47');
    tracker.observe(s, 1000);
    tracker.observe(s, 9000);
    expect(tracker.log().length).toBe(1);
    expect(tracker.now()).toBe(1000);
  });

  it('adds up each game, and all of them: crossings and P/L if each were traded when it started', () => {
    const tracker = new CrossingTracker();
    const totals = tracker.totals(() => RATES);
    tracker.observe(snapshot('0.45', '0.47'), 0);
    tracker.observe(snapshot('0.50', '0.47'), 1000); // 3¢ × 40 tradeable
    tracker.observe(snapshot('0.52', '0.47'), 2000); // larger, but it's the start that counts
    tracker.observe(snapshot('0.45', '0.47'), 4000);
    tracker.observe(snapshot('0.48', '0.47', 'Marmots win'), 0); // 1¢ × 40, a loss after fees
    tracker.observe(snapshot('0.45', '0.47', 'Marmots win'), 1000);
    tracker.observe(snapshot('0.45', '0.47', 'Lanterns win'), 1000); // never crossed

    const herons = totals()['Herons win'];
    expect(herons.crossings).toBe(1);
    expect(herons.withoutFees).toBeCloseTo(40 * 0.03);
    // Selling at 50¢ on Platform B (4%) and buying at 47¢ on Platform A (6%).
    expect(herons.withFees).toBeCloseTo(40 * (0.03 - 0.04 * 0.5 * 0.5 - 0.06 * 0.47 * 0.53));
    expect(herons.profitable).toBe(1);
    expect(totals()['Lanterns win']).toBeUndefined(); // the page shows zeros

    const all = totals()[''];
    expect([all.crossings, all.profitable]).toEqual([2, 1]);
    expect(all.withoutFees).toBeCloseTo(40 * 0.03 + 40 * 0.01);
  });

  it('starts with nothing', () => {
    const totals = new CrossingTracker().totals(() => RATES);
    expect(totals()).toEqual({ '': { crossings: 0, profitable: 0, withoutFees: 0, withFees: 0 } });
  });

  it("leaves P/L with fees out when a platform's fee isn't known", () => {
    const tracker = new CrossingTracker();
    const totals = tracker.totals(() => ({ 'Platform A': null, 'Platform B': 0.04 }));
    tracker.observe(snapshot('0.50', '0.47'), 0);
    expect(totals()[''].withFees).toBeNull();
    expect(totals()[''].profitable).toBe(0);
  });

  it(`keeps only the newest ${LOG_SIZE} in the log, but counts them all`, () => {
    const tracker = new CrossingTracker();
    const totals = tracker.totals(() => RATES);
    for (let i = 0; i < LOG_SIZE + 5; i++) {
      tracker.observe(snapshot('0.50', '0.47'), i * 2000);
      tracker.observe(snapshot('0.45', '0.47'), i * 2000 + 1000);
    }
    expect(tracker.log().length).toBe(LOG_SIZE);
    expect(tracker.log()[0].start).toBe((LOG_SIZE + 4) * 2000);
    expect(totals()[''].crossings).toBe(LOG_SIZE + 5);
  });
});
