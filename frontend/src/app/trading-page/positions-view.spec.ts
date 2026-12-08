import { PaperFill } from '../predictions-page/paper';
import { holdings } from './positions-view';

/** A K − P fill: buying the spread buys Kalshi and sells Polymarket; selling it is the reverse. */
function fill(side: 'buy' | 'sell', quantity: number, kalshi: number, polymarket: number, symbol = 'A'): PaperFill {
  const [k, p] = side === 'buy' ? (['buy', 'sell'] as const) : (['sell', 'buy'] as const);
  return {
    symbol,
    side,
    quantity,
    legs: [
      { platform: 'Kalshi', action: k, price: kalshi },
      { platform: 'Polymarket', action: p, price: polymarket },
    ],
  } as unknown as PaperFill;
}

describe('holdings', () => {
  it('adds up each platform: a hedged buy is YES on Kalshi and NO on Polymarket', () => {
    const h = holdings([fill('buy', 10, 0.4, 0.45), fill('buy', 30, 0.44, 0.47)]).get('A')!;
    expect(h.Kalshi.contracts).toBe(40);
    expect(h.Kalshi.average).toBeCloseTo(0.43); // (10 × 0.40 + 30 × 0.44) / 40
    expect(h.Polymarket.contracts).toBe(-40);
    expect(h.Polymarket.average).toBeCloseTo(0.465);
  });

  it('keeps the average as a holding is partly closed, and clears it when closed', () => {
    const fills = [fill('buy', 10, 0.4, 0.45), fill('sell', 4, 0.5, 0.48)];
    expect(holdings(fills).get('A')!.Kalshi).toEqual({ contracts: 6, average: 0.4 });
    fills.push(fill('sell', 6, 0.5, 0.48));
    expect(holdings(fills).get('A')!.Kalshi).toEqual({ contracts: 0, average: null });
  });

  it('starts afresh at the new price when a holding turns round', () => {
    const h = holdings([fill('buy', 5, 0.4, 0.45), fill('sell', 8, 0.52, 0.5)]).get('A')!;
    expect(h.Kalshi).toEqual({ contracts: -3, average: 0.52 });
  });
});
