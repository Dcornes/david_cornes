import { MarketSnapshot } from '../shared/markets/market-stream';
import { sidesOverlap, spreadMidCents, sprayPlan, SprayTicket, zScore } from './spray-table';

function snap(symbol: string, k: [string, string], p: [string, string]): MarketSnapshot {
  const quote = (exchange: string, [bid, ask]: [string, string]) => ({ exchange, bid, ask, bid_size: '100', ask_size: '100' });
  return { symbol, exchanges: [quote('Kalshi', k), quote('Polymarket', p)], best_bid: null, best_ask: null, spread: null, crossed: false } as unknown as MarketSnapshot;
}

describe('spray table', () => {
  const snapshots = new Map([['A', snap('A', ['0.40', '0.42'], ['0.38', '0.39'])]]);

  it('works out a K − P mid in cents', () => {
    expect(spreadMidCents(snapshots.get('A'))).toBe(2.5);
    expect(spreadMidCents(undefined)).toBeNull();
  });

  const ticket = (over: Partial<SprayTicket>): SprayTicket => ({
    mode: 'fixed', bids: { on: true, fromCents: null, toCents: null }, offers: { on: false, fromCents: null, toCents: null },
    stepCents: 1, quantity: 10, ...over,
  });

  it('sprays the same prices to every market', () => {
    const plan = sprayPlan(ticket({ bids: { on: true, fromCents: -1, toCents: -2 }, stepCents: 0.5 }), ['A', 'B'], snapshots);
    expect(plan.orders.length).toBe(6);
    expect(plan.orders.filter((o) => o.symbol === 'B').map((o) => o.price)).toEqual([-0.01, -0.015, -0.02]);
    expect(plan.orders.every((o) => o.side === 'buy')).toBe(true);
    expect(plan.skipped).toEqual([]);
  });

  it('sends bids and offers both unless one is unticked', () => {
    const both = ticket({ mode: 'mid', bids: { on: true, fromCents: -1, toCents: null }, offers: { on: true, fromCents: 1, toCents: null }, quantity: 5 });
    expect(sprayPlan(both, ['A'], snapshots).orders).toEqual([
      { symbol: 'A', book: 'Kalshi-Polymarket', side: 'buy', price: 0.015, quantity: 5, clip: null },
      { symbol: 'A', book: 'Kalshi-Polymarket', side: 'sell', price: 0.035, quantity: 5, clip: null },
    ]);
    // in clips: each order works 2 at a time; a clip as big as the quantity is just the order
    expect(sprayPlan({ ...both, clip: 2 }, ['A'], snapshots).orders.map((o) => o.clip)).toEqual([2, 2]);
    expect(sprayPlan({ ...both, clip: 5 }, ['A'], snapshots).orders.map((o) => o.clip)).toEqual([null, null]);
    const offersOnly = { ...both, bids: { ...both.bids, on: false } };
    expect(sprayPlan(offersOnly, ['A'], snapshots).orders.map((o) => o.side)).toEqual(['sell']);
  });

  it('leaves out markets without prices for a mid spray', () => {
    const plan = sprayPlan(ticket({ mode: 'mid', bids: { on: true, fromCents: -1, toCents: null } }), ['A', 'B'], snapshots);
    expect(plan.skipped).toEqual(['B']);
  });

  it('places nothing without a quantity', () => {
    expect(sprayPlan(ticket({ bids: { on: true, fromCents: 1, toCents: null }, quantity: 0 }), ['A'], snapshots).orders).toEqual([]);
  });

  it('flags bids that reach the offers', () => {
    expect(sidesOverlap(ticket({ bids: { on: true, fromCents: -1, toCents: 1 }, offers: { on: true, fromCents: 1, toCents: 3 } }))).toBe(true);
    expect(sidesOverlap(ticket({ bids: { on: true, fromCents: -1, toCents: 0 }, offers: { on: true, fromCents: 1, toCents: 3 } }))).toBe(false);
    expect(sidesOverlap(ticket({ bids: { on: true, fromCents: 5, toCents: null }, offers: { on: false, fromCents: 1, toCents: null } }))).toBe(false);
  });

  it('measures how far the spread is from its mean', () => {
    expect(zScore(3, { points: 50, mean: 1, std: 0.5, low: 0, high: 3, last: 3 })).toBe(4);
    expect(zScore(3, { points: 50, mean: 1, std: 0, low: 1, high: 1, last: 1 })).toBeNull();
  });
});
