import { MarketSnapshot } from '../shared/markets/market-stream';
import { PaperFill } from '../predictions-page/paper';
import { candles, exchangePnl, feeGuard, isToday, legQuantity, lockedPnl, markFill, mid, rangePrices, reserved, unsettled, withSettlements, working } from './trading-stats';

function snapshot(kalshi: [string, string], polymarket: [string, string]): MarketSnapshot {
  const side = (exchange: string, [bid, ask]: [string, string]) => ({ exchange, bid, ask, bid_quantity: '100', ask_quantity: '100', timestamp: '' });
  return { symbol: 'Cowboys win', exchanges: [side('Kalshi', kalshi), side('Polymarket', polymarket)] } as unknown as MarketSnapshot;
}

function fill(side: 'buy' | 'sell', kalshi: number, polymarket: number, quantity: number, at = '2026-12-07T15:00:00Z'): PaperFill {
  const [k, p] = side === 'buy' ? (['buy', 'sell'] as const) : (['sell', 'buy'] as const);
  return {
    order_id: 1,
    symbol: 'Cowboys win',
    book: 'Kalshi-Polymarket',
    side,
    price: kalshi - polymarket,
    quantity,
    legs: [
      { platform: 'Kalshi', action: k, price: kalshi, fee: 0.1 },
      { platform: 'Polymarket', action: p, price: polymarket, fee: 0.05 },
    ],
    fees: 0.15,
    fees_known: true,
    gross_pnl: 0,
    net_pnl: 0,
    total_pnl: 0,
    at,
  } as PaperFill;
}

describe('the trading screen', () => {
  it('takes mid prices from each platform', () => {
    const s = snapshot(['0.29', '0.30'], ['0.28', '0.29']);
    expect([mid(s, 'Kalshi'), mid(s, 'Polymarket'), mid(s, 'Other')]).toEqual([0.295, 0.285, null]);
  });

  it('makes candles of the spread and its mirror', () => {
    const points: [number, number, number][] = [
      [0, 0.3, 0.29],
      [30_000, 0.31, 0.28],
      [59_000, 0.3, 0.3],
      [60_000, 0.32, 0.3],
    ];
    expect(candles(points, 60_000, true)).toEqual([
      { t: 0, open: 0.01, high: 0.03, low: 0, close: 0 },
      { t: 60_000, open: 0.02, high: 0.02, low: 0.02, close: 0.02 },
    ]);
    expect(candles(points, 60_000, false)[0]).toEqual({ t: 0, open: -0.01, high: 0, low: -0.03, close: 0 });
  });

  it('works out each platform’s P/L, marking what’s left at what it would sell for', () => {
    const bySymbol = new Map([['Cowboys win', snapshot(['0.29', '0.30'], ['0.28', '0.29'])]]);
    const pnl = exchangePnl([fill('buy', 0.3, 0.28, 10)], bySymbol, ['Kalshi', 'Polymarket']);
    // Kalshi: paid 3.00 for 10 YES now worth 2.90 at the bid. Polymarket: got 2.80 for 10 short, 2.90 to buy back.
    expect(pnl['Kalshi'].gross).toBeCloseTo(-0.1, 10);
    expect(pnl['Kalshi'].net).toBeCloseTo(-0.2, 10);
    expect(pnl['Polymarket'].gross).toBeCloseTo(-0.1, 10);
    expect(pnl['Polymarket'].fees).toBeCloseTo(0.05, 10);
  });

  it('counts closed trades as cash only, and values a position with no prices at its cost', () => {
    const fills = [fill('buy', 0.3, 0.28, 10), fill('sell', 0.32, 0.27, 10)];
    const closed = exchangePnl(fills, new Map(), ['Kalshi', 'Polymarket']);
    expect(closed['Kalshi'].gross).toBeCloseTo(0.2, 10); // bought at 30, sold at 32
    expect(closed['Polymarket'].gross).toBeCloseTo(0.1, 10); // sold at 28, bought at 27
    // with no prices now, what's held is valued at what it cost, and named
    const unpriced = exchangePnl([fill('buy', 0.3, 0.28, 10)], new Map(), ['Kalshi'])['Kalshi'];
    expect(unpriced.gross).toBe(0);
    expect(unpriced.unpriced).toEqual(['Cowboys win']);
  });

  it('counts hedges as locked in the total: it doesn’t move with prices, only what’s unhedged does', () => {
    const hedged = [fill('buy', 0.3, 0.33, 10)]; // bought K at 30, sold P at 33: 3¢ × 10 locked in
    for (const prices of [snapshot(['0.29', '0.30'], ['0.28', '0.29']), snapshot(['0.70', '0.72'], ['0.69', '0.71'])]) {
      const total = lockedPnl(hedged, new Map([['Cowboys win', prices]]), ['Kalshi', 'Polymarket']);
      expect(total.gross).toBeCloseTo(0.3, 10);
      expect(total.net).toBeCloseTo(0.15, 10); // less both legs' fees
    }
    expect(lockedPnl(hedged, new Map(), ['Kalshi', 'Polymarket']).unpriced).toEqual([]); // needs no prices
    // a Kalshi leg alone: 10 YES left open, marked at Kalshi's bid
    const kalshiOnly = [{ ...hedged[0], legs: [hedged[0].legs[0]] }];
    const open = lockedPnl(kalshiOnly, new Map([['Cowboys win', snapshot(['0.35', '0.36'], ['0.1', '0.2'])]]), ['Kalshi', 'Polymarket']);
    expect(open.gross).toBeCloseTo(0.5, 10); // paid 3.00, worth 3.50
    expect(lockedPnl(kalshiOnly, new Map(), ['Kalshi', 'Polymarket']).unpriced).toEqual(['Cowboys win']);
  });

  it('holds money for a reload order’s clip only', () => {
    const order = { status: 'open', quantity: 100, filled: 0, clip: 10 };
    expect(working(order)).toBe(10);
    expect(working({ ...order, filled: 14 })).toBe(6); // 4 of the second clip filled
    expect(working({ ...order, filled: 20, waiting: true })).toBe(0); // live: waiting for its legs
    expect(working({ ...order, filled: 95 })).toBe(5); // only 5 left
    expect(reserved([order, { status: 'open', quantity: 30, filled: 10 }], ['Kalshi'])['Kalshi']).toBe(30);
    expect(reserved([{ ...order, filled: 20, waiting: true }], ['Kalshi'])['Kalshi']).toBe(10); // the next clip
  });

  it('knows which fills are from today', () => {
    const now = new Date(2026, 11, 7, 12);
    expect(isToday(new Date(2026, 11, 7, 1).toISOString(), now)).toBe(true);
    expect(isToday(new Date(2026, 11, 6, 23).toISOString(), now)).toBe(false);
  });

  it("adds up what's tied up in filled contracts that haven't settled, freeing it as they're closed", () => {
    const fill = (action: 'buy' | 'sell', price: number, quantity: number) =>
      ({ symbol: 'Cowboys win', quantity, legs: [{ platform: 'Kalshi', action, price, fee: 0 }] }) as unknown as PaperFill;
    expect(unsettled([fill('buy', 0.3, 10)], ['Kalshi'])['Kalshi']).toBeCloseTo(3); // 10 YES at 30¢
    expect(unsettled([fill('sell', 0.3, 10)], ['Kalshi'])['Kalshi']).toBeCloseTo(7); // 10 NO at 70¢
    expect(unsettled([fill('buy', 0.3, 10), fill('sell', 0.4, 4)], ['Kalshi'])['Kalshi']).toBeCloseTo(1.8); // 6 left at 30¢
    expect(unsettled([fill('buy', 0.3, 10), fill('sell', 0.4, 10)], ['Kalshi'])['Kalshi']).toBe(0);
    expect(unsettled([fill('buy', 0.3, 2), fill('sell', 0.4, 5)], ['Kalshi'])['Kalshi']).toBeCloseTo(1.8); // now 3 NO at 60¢
  });

  it('lists a range of order prices, both ends included', () => {
    expect(rangePrices(-10, -20, 1)).toEqual([-10, -11, -12, -13, -14, -15, -16, -17, -18, -19, -20]);
    expect(rangePrices(-20, -10, 5)).toEqual([-20, -15, -10]);
    expect(rangePrices(1, 2, 0.3)).toEqual([1, 1.3, 1.6, 1.9]);
    expect(rangePrices(5, 5, 1)).toEqual([5]);
    expect(rangePrices(null, 5, 1)).toEqual([]);
    expect(rangePrices(1, 5, 0)).toEqual([]);
  });
});

describe('withSettlements', () => {
  const fill = (platform: string, action: 'buy' | 'sell', price: number, quantity: number, at: string): PaperFill =>
    ({ symbol: 'Cowboys win', quantity, at, legs: [{ platform, action, price, fee: 0 }] }) as unknown as PaperFill;
  const settled = { symbol: 'Cowboys win', ticker: 'KX-DAL', value: 1, at: '2026-12-08T12:00:00Z' };

  it('closes what each platform held at the result, so nothing is tied up and P/L is what it paid', () => {
    const fills = [fill('Kalshi', 'buy', 0.3, 10, '2026-12-08T10:00:00Z'), fill('Polymarket', 'sell', 0.4, 10, '2026-12-08T10:00:00Z')];
    const all = withSettlements(fills, [settled]);
    expect(all.filter((f) => f.settlement).map((f) => [f.legs[0].platform, f.legs[0].action, f.quantity])).toEqual([
      ['Kalshi', 'sell', 10],
      ['Polymarket', 'buy', 10],
    ]);
    expect(unsettled(all, ['Kalshi', 'Polymarket'])).toEqual({ Kalshi: 0, Polymarket: 0 });
    const pnl = exchangePnl(all, new Map(), ['Kalshi', 'Polymarket']);
    expect(pnl['Kalshi'].gross).toBeCloseTo(7); // YES bought at 30¢ paid $1
    expect(pnl['Polymarket'].gross).toBeCloseTo(-6); // NO bought at 60¢ paid nothing
    expect(pnl['Kalshi'].unpriced).toEqual([]);
  });

  it('only settles what was held before it, and nothing without settlements', () => {
    const later = fill('Kalshi', 'buy', 0.5, 4, '2026-12-08T13:00:00Z'); // the next game's, same name
    const all = withSettlements([fill('Kalshi', 'buy', 0.3, 10, '2026-12-08T10:00:00Z'), later], [settled]);
    expect(all.map((f) => (f.settlement ? 'settle ' : '') + f.quantity)).toEqual(['10', 'settle 10', '4']);
    expect(unsettled(all, ['Kalshi'])['Kalshi']).toBeCloseTo(2);
    expect(withSettlements([later], undefined)).toEqual([later]);
  });
});

describe('unsettled, told what is really held', () => {
  it('leaves out contracts the account no longer holds', () => {
    const f = (symbol: string) => ({ symbol, quantity: 10, at: '', legs: [{ platform: 'Kalshi', action: 'buy', price: 0.3, fee: 0 }] }) as unknown as PaperFill;
    expect(unsettled([f('A'), f('B')], ['Kalshi'], (_, symbol) => symbol === 'A')['Kalshi']).toBeCloseTo(3);
  });

  it('counts a live leg only for what its platform filled', () => {
    const live = (kalshi: [string, number], poly: [string, number], quantity = 0): PaperFill => ({
      order_id: 1, live: true, symbol: 'Cowboys win', book: 'Kalshi-Polymarket', side: 'buy', price: -0.1, quantity, fees: 0,
      fees_known: true, gross_pnl: 0, net_pnl: 0, total_pnl: 0, at: '2026-12-10T20:00:00Z',
      legs: [{ platform: 'Kalshi', action: 'buy', price: 0.4, fee: 0, status: kalshi[0], quantity: kalshi[1] },
             { platform: 'Polymarket', action: 'sell', price: 0.5, fee: 0, status: poly[0], quantity: poly[1] }],
    });
    const failed = live(['failed', 0], ['unfilled', 0]);
    expect(failed.legs.map((l) => legQuantity(failed, l))).toEqual([0, 0]);
    expect(unsettled([failed], ['Kalshi', 'Polymarket'])).toEqual({ Kalshi: 0, Polymarket: 0 });
    const oneSided = live(['failed', 0], ['filled', 5]); // Polymarket sold 5 with nothing bought on Kalshi
    expect(withSettlements([oneSided], []).length).toBe(1);
    expect(exchangePnl([oneSided], new Map(), ['Kalshi', 'Polymarket'])['Polymarket'].unpriced).toEqual(['Cowboys win']);
    const sending = live(['sending', 0], ['sending', 0], 5);
    expect(sending.legs.map((l) => legQuantity(sending, l))).toEqual([5, 5]); // not answered yet: as matched
  });
});

describe('markFill: a trade\'s open position in its P/L', () => {
  // Polymarket sold 3 YES at 56¢, Kalshi's buy filled nothing: the server's P/L is only the fee paid.
  const oneSided = {
    order_id: 1, trade_id: 't1', live: true, symbol: 'Cowboys win', book: 'Kalshi-Polymarket', side: 'buy', price: -0.12,
    quantity: 0, matched_quantity: 3, fees: 0.02, fees_known: true, gross_pnl: 0, net_pnl: -0.02, total_pnl: 0, at: '2026-12-13T00:47:47Z',
    legs: [
      { platform: 'Kalshi', action: 'buy', price: 0.44, fee: 0, status: 'unfilled', quantity: 0 },
      { platform: 'Polymarket', action: 'sell', price: 0.56, fee: 0.02, status: 'filled', quantity: 3 },
    ],
  } as unknown as PaperFill;
  const prices = new Map([['Cowboys win', snapshot(['0.45', '0.46'], ['0.50', '0.52'])]]);

  it('marks the outright position at what buying it back on its own platform costs now', () => {
    const marked = markFill(oneSided, prices);
    expect(marked.open_pnl).toBeCloseTo(0.12); // short 3 at 56¢, Polymarket's ask 52¢
    expect(marked.net_pnl).toBeCloseTo(0.10);
    expect(marked.realized_net_pnl).toBe(-0.02);
    expect(marked.open_marks).toEqual([{ platform: 'Polymarket', action: 'sell', contracts: 3, price: 0.52, source: 'ask' }]);
  });

  it('leaves a hedged trade as it is, and marks only what one leg filled beyond the other', () => {
    const hedged = { ...oneSided, quantity: 3, legs: [{ ...oneSided.legs[0], status: 'filled', quantity: 3 }, oneSided.legs[1]] } as PaperFill;
    expect(markFill(hedged, prices)).toBe(hedged);
    const partly = { ...oneSided, quantity: 1, legs: [{ ...oneSided.legs[0], status: 'partial', quantity: 1 }, oneSided.legs[1]] } as PaperFill;
    expect(markFill(partly, prices).open_marks![0].contracts).toBe(2);
  });

  it('uses the result once settled, the last price the server saw off show, and leaves out what has no price', () => {
    expect(markFill(oneSided, prices, { 'Cowboys win': { result: 0 } }).open_pnl).toBeCloseTo(1.68); // YES paid nothing
    const off = markFill(oneSided, new Map(), { 'Cowboys win': { quotes: { Polymarket: { bid: 0.6, ask: 0.61 } } } });
    expect(off.open_pnl).toBeCloseTo(-0.15);
    expect(off.open_marks![0].source).toBe('last');
    const none = markFill(oneSided, new Map());
    expect(none.open_pnl).toBe(0);
    expect(none.open_marks![0].price).toBeNull();
  });

  it('settles a paper trade at its paper settlement, not a live one', () => {
    const results = new Map([['Cowboys win', 1]]);
    expect(markFill({ ...oneSided, live: false }, prices, undefined, results).open_pnl).toBeCloseTo(-1.32);
    expect(markFill(oneSided, prices, undefined, results).open_marks![0].source).toBe('ask');
  });

  it('warns when a limit is between the breakeven lines widened by the guard', () => {
    // breakeven ±3¢ after fees, a 1¢ guard: a buy wants −4¢ or below, a sell +4¢ or above
    expect(feeGuard(-5, 0.03, 1)).toBeNull();
    expect(feeGuard(-4, 0.03, 1)).toBeNull();
    expect(feeGuard(4.5, 0.03, 1)).toBeNull();
    expect(feeGuard(-3.5, 0.03, 1)).toBe('At -3.5¢ neither a buy nor a sell clears fees by 1¢ (breakeven ±3.0¢): buy at -4.0¢ or below, sell at 4.0¢ or above.');
    expect(feeGuard(0, 0.03, 1)).toMatch(/^At 0\.0¢ neither/);
    expect(feeGuard(null, 0.03, 1)).toBeNull();
    expect(feeGuard(-3.5, null, 1)).toBeNull();
  });
});
