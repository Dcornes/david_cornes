import { PaperFill } from '../predictions-page/paper';
import { hedgeOf, hedgeOfAll } from './trade-legs';
import { outsideFills } from './trades-view';

function fill(legs: Partial<PaperFill['legs'][number]>[], extra: Partial<PaperFill> = {}): PaperFill {
  return {
    order_id: 1, symbol: 'DAL', book: 'kp', side: 'buy', price: 0.02, quantity: 5, fees: 0, fees_known: true,
    gross_pnl: 0, net_pnl: 0, total_pnl: 0, at: '2026-12-10T12:00:00Z',
    legs: legs.map((l) => ({ platform: 'Kalshi', action: 'buy', price: 0.4, fee: 0, ...l })),
    ...extra,
  } as PaperFill;
}

describe('hedges', () => {
  it('counts a paper trade as hedged', () => {
    expect(hedgeOf(fill([{}, { platform: 'Polymarket', action: 'sell' }])).state).toBe('hedged');
  });

  it('finds a live leg that filled less than the other', () => {
    const h = hedgeOf(fill([{ status: 'filled', quantity: 5 }, { platform: 'Polymarket', action: 'sell', status: 'unfilled', quantity: 0 }], { live: true }));
    expect(h.state).toBe('unhedged');
    expect(h.unhedged).toBe(5);
    expect(h.label).toContain('Kalshi');
  });

  it('waits for a leg still being sent, and adds up an order', () => {
    const waiting = fill([{ status: 'sending' }, { platform: 'Polymarket', status: 'filled', quantity: 5 }], { live: true });
    expect(hedgeOf(waiting).state).toBe('waiting');
    const short = fill([{ status: 'filled', quantity: 5 }, { platform: 'Polymarket', status: 'partial', quantity: 3 }], { live: true });
    expect(hedgeOfAll([short, short]).unhedged).toBe(4);
  });
});

describe('trades placed on the exchanges', () => {
  it("leaves out Kalshi fills of orders sent here, by order id, and Polymarket's by market, price, size and time", () => {
    const sent = fill([{ status: 'filled', quantity: 5, exchange_order_id: 'k1' },
      { platform: 'Polymarket', action: 'sell', price: 0.42, status: 'filled', quantity: 5, exchange_order_id: 'p1' }], { live: true });
    const base = { market: 'm', symbol: 'DAL', taker: true, fee: null, at: '2026-12-10T12:00:01Z' };
    const exchange = [
      { ...base, platform: 'Kalshi' as const, fill_id: 'a', order_id: 'k1', action: 'buy' as const, price: 0.4, quantity: 5 },
      { ...base, platform: 'Kalshi' as const, fill_id: 'b', order_id: 'manual', action: 'sell' as const, price: 0.5, quantity: 2 },
      { ...base, platform: 'Polymarket' as const, fill_id: 'c', order_id: null, action: null, price: 0.42, quantity: 5 },
      { ...base, platform: 'Polymarket' as const, fill_id: 'd', order_id: null, action: null, price: 0.42, quantity: 5 },
    ];
    expect(outsideFills(exchange, [sent], 120).map((f) => f.fill_id)).toEqual(['b', 'd']);
  });

  it("leaves out the outright ladder's fills: Kalshi's by order id, Polymarket's by market and price (either team's) up to what filled", () => {
    const order = { id: 1, symbol: 'DAL', action: 'buy' as const, quantity: 5, fees: 0, status: 'filled', trade_id: null, message: null, avg_price: null,
      placed_at: '2026-12-10T12:00:00Z' };
    const outright = [
      { ...order, platform: 'Kalshi', order_id: 'k9', market: 'KX-DAL', price: 0.4, filled: 5 },
      { ...order, id: 2, platform: 'Polymarket', order_id: 'p9', market: 'nfl-dal', price: 0.4, filled: 3 },
    ];
    const base = { symbol: 'NYG', taker: false, fee: null, action: null, at: '2026-12-10T13:00:00Z' }; // an hour later: rested, then filled
    const exchange = [
      { ...base, platform: 'Kalshi' as const, fill_id: 'a', order_id: 'k9', market: 'KX-DAL', price: 0.4, quantity: 5 },
      { ...base, platform: 'Polymarket' as const, fill_id: 'b', order_id: null, market: 'nfl-dal', price: 0.6, quantity: 3 }, // the other team's terms
      { ...base, platform: 'Polymarket' as const, fill_id: 'c', order_id: null, market: 'nfl-dal', price: 0.6, quantity: 1 }, // more than it filled
      { ...base, platform: 'Polymarket' as const, fill_id: 'd', order_id: null, market: 'nfl-dal', price: 0.55, quantity: 1 }, // another price
      { ...base, platform: 'Polymarket' as const, fill_id: 'e', order_id: null, market: 'nfl-dal', price: 0.4, quantity: 1, at: '2026-12-10T11:00:00Z' }, // before it was placed
    ];
    expect(outsideFills(exchange, [], 120, outright).map((f) => f.fill_id)).toEqual(['c', 'd', 'e']);
  });
});
