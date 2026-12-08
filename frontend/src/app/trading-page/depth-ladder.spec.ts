import { ladderRows, ordersByCent, lastCents } from './depth-ladder';
import { asKalshiFirst, breakevenFee, estimate } from './trading-stats';

describe('the spread book ladder', () => {
  it('puts the book on a ladder of cents around its middle: asks on the right above, bids on the left below', () => {
    const book = { bids: [[-0.05, 40], [-0.06, 10]] as [number, number][], asks: [[-0.03, 50], [-0.025, 5]] as [number, number][] };
    const rows = ladderRows(book, 40);
    expect(rows.length).toBe(40);
    expect([rows[0].cents, rows[39].cents]).toEqual([15, -24]); // the middle is -4
    const at = (cents: number) => rows.find((r) => r.cents === cents)!;
    expect(at(-2)).toEqual({ cents: -2, bid: null, ask: 5, isBid: false, isAsk: true }); // -2.5¢ rounds up for an ask
    expect(at(-3).ask).toBe(50);
    expect(at(-4)).toEqual({ cents: -4, bid: null, ask: null, isBid: false, isAsk: false });
    expect(at(-5).bid).toBe(40);
    expect(at(-7).isBid).toBe(true);
  });

  it('centres on 0 with an empty book', () => {
    const rows = ladderRows({ bids: [], asks: [] }, 40);
    expect(rows[0].cents).toBe(19);
    expect(rows.every((r) => !r.isBid && !r.isAsk)).toBe(true);
  });

  it('files working orders by side and cent, for their markers', () => {
    const orders = ordersByCent([
      { id: 1, side: 'buy', price: -0.05, left: 5 },
      { id: 2, side: 'buy', price: -0.0499, left: 2 },
      { id: 3, side: 'sell', price: 0.031, left: 1 },
    ]);
    expect(orders.get('buy|-5')!.map((o) => o.id)).toEqual([1, 2]);
    expect(orders.get('sell|3')!.map((o) => o.id)).toEqual([3]);
  });

  it('shows an order on the mirror book as the opposite side at minus its price', () => {
    expect(asKalshiFirst({ book: 'Polymarket-Kalshi', side: 'buy', price: 0.02 })).toEqual({ side: 'sell', price: -0.02 });
    expect(asKalshiFirst({ book: 'Kalshi-Polymarket', side: 'buy', price: -0.02 })).toEqual({ side: 'buy', price: -0.02 });
  });

  it("estimates an order's P/L if it fills, and where the book breaks even after fees", () => {
    const rates = { Kalshi: 0.07, Polymarket: 0.0695 };
    const e = estimate('buy', -0.03, 10, { bid: 0.29, ask: 0.3 }, rates);
    expect(e.gross).toBeCloseTo(0.3); // 3¢ a contract
    // Kalshi buys at 30¢ (0.0147 a contract), Polymarket sells at 33¢ (0.0695 × 0.33 × 0.67)
    expect(e.fees!).toBeCloseTo((0.0147 + 0.0695 * 0.33 * 0.67) * 10);
    expect(e.net!).toBeCloseTo(e.gross - e.fees!);
    expect(estimate('buy', -0.03, 10, { bid: 0.29, ask: 0.3 }, undefined).net).toBeNull();
    const fee = breakevenFee({ bid: 0.29, ask: 0.31 }, { bid: 0.3, ask: 0.3 }, rates)!;
    expect(fee).toBeCloseTo(0.0147 + 0.0695 * 0.3 * 0.7);
  });

  it('puts the last traded spread on its cent row, half cents away from zero', () => {
    const at = (spread: number | null) => lastCents({ Kalshi: null, Polymarket: null, spread });
    expect(at(-0.005)).toBe(-1);
    expect(at(0.005)).toBe(1);
    expect(at(0.03)).toBe(3);
    expect(at(0)).toBe(0);
    expect(at(null)).toBeNull();
  });
});
