import { PaperFill, PaperOrder, TradingStrategy } from '../predictions-page/paper';
import { byStrategy, bySetting, effective, lossCauses, trend, whatIf, worseValues } from './settings-stats';

const strategy = (id: number, edge: number, groups: Record<string, Record<string, unknown>> = {}): TradingStrategy => ({
  id, created_at: `2026-12-12T1${id}:00:00Z`, settings: { quantity: 3 }, options: { rest_edge_cents: edge, order_type: 'rest', group_options: groups },
});

const fill = (order: number, net: number, mid = 0.5, extra: Partial<PaperFill> = {}): PaperFill => ({
  order_id: order, symbol: 'A win', quantity: 1, net_pnl: net, gross_pnl: net, fees: 0, at: '2026-12-12T12:00:00Z',
  legs: [{ platform: 'Kalshi', action: 'buy', price: mid, fee: 0, status: 'filled', quantity: 1 },
    { platform: 'Polymarket', action: 'sell', price: mid, fee: 0, status: 'filled', quantity: 1 }],
  ...extra,
}) as unknown as PaperFill;

const order = (id: number, strategyId: number): PaperOrder => ({ id, strategy: strategyId, filled: 1 }) as unknown as PaperOrder;

describe('settings performance', () => {
  const strategies = [strategy(1, 10), strategy(2, 12, { soccer: { rest_edge_cents: 15 } })];
  const orders = [order(1, 1), order(2, 2), order(3, 2)];
  const fills = [fill(1, -0.05), fill(1, -0.03), fill(1, 0.01), fill(2, 0.04), fill(2, 0.02), fill(2, 0.03), fill(3, 0.1)];
  const groupOf = (f: PaperFill) => (f.order_id === 3 ? 'soccer' : 'basketball');

  it("flattens a snapshot's settings with its group's own values over the rest", () => {
    expect(effective(strategies[1], 'soccer')['rest edge cents']).toBe('15');
    expect(effective(strategies[1], null)['rest edge cents']).toBe('12');
    expect(effective(strategies[1], null)['auto quantity']).toBe('3');
    expect(effective(strategies[1], null)['group options']).toBeUndefined();
  });

  it('sums each snapshot, newest first, with what changed', () => {
    const rows = byStrategy(fills, orders, strategies);
    expect(rows.map((r) => [r.id, r.fills])).toEqual([[2, 4], [1, 3]]);
    expect(rows[0].changes).toEqual(['rest edge cents 10 → 12']);
    expect(rows[1].net).toBeCloseTo(-0.07);
  });

  it('compares each value of a setting, counting the group values, and fits a trend over 3 or more', () => {
    const edge = bySetting(fills, orders, strategies, groupOf).find((r) => r.key === 'rest edge cents')!;
    expect(edge.values.map((v) => [v.value, v.fills])).toEqual([['10', 3], ['12', 3], ['15', 1]]);
    expect(edge.slope).toBeGreaterThan(0);
    expect(trend(edge.values.slice(0, 2))).toBeNull();
  });

  it('forecasts the fills a price range and groups would have kept', () => {
    const list = [fill(1, -0.05, 0.2), fill(1, 0.05, 0.5), fill(3, 0.1, 0.9)];
    const w = whatIf(list, { minBid: 30, maxAsk: null, skips: [[45, 55]], groups: new Set() }, groupOf);
    expect(w.kept.fills).toBe(1);
    expect(w.kept.net).toBeCloseTo(0.1);
    expect(whatIf(list, { minBid: null, maxAsk: null, skips: [], groups: new Set(['soccer']) }, groupOf).kept.fills).toBe(1);
  });

  it("names a losing trade's likely settings: a failed hedge, worse fills, fees, a losing band, a worse value", () => {
    const rows = bySetting(fills, orders, strategies, groupOf);
    const worse = worseValues(rows, orders, strategies, groupOf, 3);
    const loser = fill(1, -0.05, 0.25, {
      gross_pnl: 0.01, fees: 0.06, expected_net_pnl: 0.02,
      legs: [{ platform: 'Kalshi', action: 'buy', price: 0.25, fee: 0.06, status: 'unfilled', quantity: 0 },
        { platform: 'Polymarket', action: 'sell', price: 0.25, fee: 0, status: 'filled', quantity: 1 }],
      live: true,
    } as Partial<PaperFill>);
    const causes = lossCauses(loser, new Set([2]), worse);
    expect(causes[0]).toContain("hedge didn't fill");
    expect(causes.some((c) => c.startsWith('filled 7.0¢ a contract worse'))).toBe(true);
    expect(causes.some((c) => c.startsWith('fees ($0.06)'))).toBe(true);
    expect(causes.some((c) => c.includes('20–30¢ band'))).toBe(true);
    expect(causes.some((c) => c.startsWith('rest edge cents 10 (12 did'))).toBe(true);
    expect(lossCauses(fill(1, 0.02), new Set([5]), worse)).toEqual([]);
  });
});
