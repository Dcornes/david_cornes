import { MarketSnapshot } from '../shared/markets/market-stream';
import { signedCents, spreadBook } from './paper';
import { signedDollars } from './paper-fills';
import { accountRow } from './paper-summary';

function snapshot(kalshi: [string, string, string, string], polymarket: [string, string, string, string]): MarketSnapshot {
  const side = (exchange: string, [bid, bid_quantity, ask, ask_quantity]: string[]) => ({
    exchange,
    bid,
    bid_quantity,
    ask,
    ask_quantity,
    timestamp: '2026-12-07T14:00:00Z',
  });
  return {
    symbol: 'Cowboys win',
    exchanges: [side('Kalshi', kalshi), side('Polymarket', polymarket)],
    best_bid: null,
    best_ask: null,
    spread: null,
    crossed: false,
  } as unknown as MarketSnapshot;
}

describe('the spread books', () => {
  const s = snapshot(['0.29', '300', '0.30', '50'], ['0.33', '80', '0.34', '40']);

  it('are each other’s mirror, matching the server’s', () => {
    expect(spreadBook(s, 'Kalshi', 'Polymarket')).toEqual({ bid: { price: -0.05, quantity: 40 }, ask: { price: -0.03, quantity: 50 } });
    expect(spreadBook(s, 'Polymarket', 'Kalshi')).toEqual({ bid: { price: 0.03, quantity: 50 }, ask: { price: 0.05, quantity: 40 } });
  });

  it('have no price on a side a platform has nothing on', () => {
    const missing = snapshot(['0.29', '300', '0.30', '50'], ['0.33', '80', null as unknown as string, '40']);
    expect(spreadBook(missing, 'Kalshi', 'Polymarket').bid).toEqual({ price: null, quantity: null });
  });

  it('show prices as signed cents', () => {
    expect([signedCents(-0.035), signedCents(0.02), signedCents(0), signedCents(null)]).toEqual(['−3.5¢', '+2¢', '0¢', '–']);
  });
});

describe('the paper summary', () => {
  it('values YES at the bid and NO at 1 − the ask', () => {
    const s = snapshot(['0.29', '300', '0.30', '50'], ['0.28', '80', '0.29', '40']);
    const bySymbol = new Map([['Cowboys win', s]]);
    const kalshi = accountRow('Kalshi', { start: 1000, cash: 996.853, fees: 0.147, positions: { 'Cowboys win': 10 } }, bySymbol);
    expect(kalshi.value).toBeCloseTo(2.9, 10);
    expect(kalshi.balance).toBeCloseTo(999.753, 10);
    const poly = accountRow('Polymarket', { start: 1000, cash: 992.6992, fees: 0.1008, positions: { 'Cowboys win': -10 } }, bySymbol);
    expect(poly.positions[0]).toEqual({ symbol: 'Cowboys win', contracts: 10, side: 'NO', value: closeTo(7.1) });
  });

  it('can’t price a position whose game is gone', () => {
    const row = accountRow('Kalshi', { start: 1000, cash: 990, fees: 0, positions: { 'Old game win': 5 } }, new Map());
    expect(row.value).toBeNull();
    expect(row.balance).toBeNull();
  });

  it('shows P/L as signed dollars', () => {
    expect([signedDollars(4.944), signedDollars(-0.4478), signedDollars(0)]).toEqual(['+$4.94', '-$0.45', '$0.00']);
  });
});

function closeTo(value: number) {
  return expect.closeTo(value, 10);
}
