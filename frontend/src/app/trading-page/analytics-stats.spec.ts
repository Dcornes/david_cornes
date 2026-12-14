import { PaperFill } from '../predictions-page/paper';
import {
  busiestMinutes, byFillPrice, dailyPnl, dayKey, inDays, presetDays, byWait, cumulative, byMid, execution, fillByDistance, fillMid, midAdvice, rollingAverage, fillRate, smallFills, hedgeOutcomes, hedges, histogram, legsByPlatform, markouts, markoutSummary, midAt, netByMarket, summarize, fillGroups, polymarketPrice } from './analytics-stats';
import { logTicks, niceTicks } from './xy-chart';

function fill(over: Partial<PaperFill> = {}): PaperFill {
  return {
    order_id: 1, symbol: 'Cowboys win', book: 'Kalshi-Polymarket', side: 'buy', price: 0.02, quantity: 10,
    limit: 0.03, arrival: 0.015, placed: '2026-12-07T18:00:00Z', at: '2026-12-07T18:00:30Z',
    legs: [
      { platform: 'Kalshi', action: 'buy', price: 0.31, fee: 0.01, best_price: 0.30 },
      { platform: 'Polymarket', action: 'sell', price: 0.29, fee: 0, best_price: 0.29 },
    ],
    fees: 0.1, fees_known: true, gross_pnl: -0.2, net_pnl: -0.3, total_pnl: -0.3,
    ...over,
  };
}

describe('rollingAverage', () => {
  it('averages the points within the window at each step, where there are enough', () => {
    const points = [{ x: 10, y: 1 }, { x: 12, y: 2 }, { x: 14, y: 3 }, { x: 80, y: -1 }];
    const line = rollingAverage(points, 5, 5, 3);
    expect(line).toEqual([{ x: 10, y: 2 }, { x: 15, y: 2.5 }].slice(0, 1).concat(line.slice(1)));
    expect(line[0]).toEqual({ x: 10, y: 2 });
    expect(line.find((p) => p.x === 80)).toBeUndefined(); // one point there: too few
  });
});

describe('by market price', () => {
  const at = (mid: number, net: number, expected?: number) => execution(fill({
    net_pnl: net, expected_net_pnl: expected,
    legs: [{ platform: 'Kalshi', action: 'buy', price: mid, fee: 0 }, { platform: 'Polymarket', action: 'sell', price: mid, fee: 0 }],
  }));
  it('totals fills by 10¢ band of the mid, with what filling worse than planned cost', () => {
    const buckets = byMid([at(0.03, -1, 0.2), at(0.05, -0.5), at(0.55, 0.3, 0.3), at(0.97, 0.1)]);
    expect(buckets[0]).toEqual(expect.objectContaining({ from: 0, to: 10, fills: 2, won: 0, net: -1.5, planned: 1 }));
    expect(buckets[0].fillCost).toBeCloseTo(1.2);
    expect(buckets[5].fillCost).toBe(0);
    expect(buckets[9].fills).toBe(1);
  });
  it('suggests cutting losing bands at the ends, and a middle band to skip', () => {
    const lose = (mid: number) => [at(mid, -1), at(mid, -1), at(mid, -1)];
    const win = (mid: number) => [at(mid, 1), at(mid, 1), at(mid, 1)];
    expect(midAdvice(byMid([...lose(0.05), ...win(0.3), ...lose(0.45), ...lose(0.55), ...win(0.7), ...lose(0.95)])))
      .toEqual({ minBid: 10, maxAsk: 90, skip: [40, 60] });
    expect(midAdvice(byMid([...win(0.3), ...win(0.7)]))).toEqual({ minBid: null, maxAsk: null, skip: null });
    expect(midAdvice(byMid([at(0.05, -1), ...win(0.3)]))).toEqual({ minBid: null, maxAsk: null, skip: null }); // too few to say
    // two losing runs apart, a winning band between: only the worse is suggested, not the winner too
    expect(midAdvice(byMid([...win(0.2), ...lose(0.35), ...win(0.45), ...lose(0.55), ...lose(0.55), ...win(0.7)])).skip).toEqual([50, 60]);
  });
});

describe('execution analytics', () => {
  it("takes a fill's market price as the middle of its filled legs", () => {
    expect(fillMid(fill())).toBeCloseTo(0.30);
    const oneSided = fill({ legs: [
      { platform: 'Kalshi', action: 'buy', price: 0, fee: null, status: 'unfilled' },
      { platform: 'Polymarket', action: 'sell', price: 0.11, fee: 0, status: 'filled' },
    ] });
    expect(fillMid(oneSided)).toBeCloseTo(0.11);
    expect(fillMid(fill({ legs: [] }))).toBeNull();
  });

  it('measures a buy against its arrival price, its limit and each leg’s best price', () => {
    const e = execution(fill());
    expect(e.slippage).toBe(0.5); // paid 2¢ where the book was 1.5¢
    expect(e.improvement).toBe(1); // 1¢ better than its 3¢ limit
    expect(e.legs.map((l) => l.slippage)).toEqual([1, 0]); // Kalshi bought 1¢ past its best ask
    expect(e.legSlippage).toBe(1);
    expect(e.wait).toBe(30);
    expect(e.fees).toBe(1);
  });

  it('turns a Polymarket − Kalshi order into its Kalshi − Polymarket side and price', () => {
    // Selling P−K at −0.02 is buying K−P at 0.02; it went in when K−P's ask was 0.025.
    const e = execution(fill({ book: 'Polymarket-Kalshi', side: 'sell', price: -0.02, arrival: -0.025, limit: -0.03 }));
    expect(e.side).toBe('buy');
    expect(e.price).toBe(2);
    expect(e.slippage).toBe(-0.5); // better than expected
    expect(e.improvement).toBe(1);
  });

  it('counts a paper order’s simulated delay in its wait', () => {
    const at = '2026-12-07T18:00:00Z';
    expect(execution(fill({ placed: at, at, delay_ms: 250 })).wait).toBe(0.25);
  });

  it('leaves out what wasn’t recorded', () => {
    const e = execution(fill({ arrival: null, limit: undefined, placed: undefined }));
    expect([e.slippage, e.improvement, e.wait]).toEqual([null, null, null]);
    expect(summarize([e]).slippage).toBeNull();
  });

  it('weights by contracts and finds the worst', () => {
    const s = summarize([execution(fill()), execution(fill({ quantity: 30, arrival: 0.02 }))]);
    expect(s.contracts).toBe(40);
    expect(s.slippage).toBe(0.13); // (0.5 × 10 + 0 × 30) / 40
    expect(s.worst).toBe(0.5);
  });

  it('bins slippage by half cents and sums each platform’s legs', () => {
    const list = [execution(fill()), execution(fill({ arrival: 0.02 })), execution(fill({ arrival: 0.03 }))];
    expect(histogram(list)).toEqual([{ from: -1, contracts: 10 }, { from: -0.5, contracts: 0 }, { from: 0, contracts: 10 }, { from: 0.5, contracts: 10 }]);
    expect(legsByPlatform(list)).toEqual([
      { platform: 'Kalshi', legs: 3, contracts: 30, slippage: 1, worst: 1 },
      { platform: 'Polymarket', legs: 3, contracts: 30, slippage: 0, worst: 0 },
    ]);
  });

  it('counts the fill rate over finished orders only', () => {
    const order = { id: 1, symbol: 'x', book: 'Kalshi-Polymarket' as const, side: 'buy' as const, price: 0, placed: '' };
    expect(fillRate([
      { ...order, quantity: 10, filled: 10, status: 'filled' },
      { ...order, quantity: 10, filled: 5, status: 'cancelled' },
      { ...order, quantity: 100, filled: 0, status: 'open' },
    ])).toBe(0.75);
  });
});

describe('wins, losses and speed', () => {
  const won = fill({ net_pnl: 0.5, at: '2026-12-07T18:00:30Z' }); // waited 30s
  const lost = fill({ symbol: 'Titans win', net_pnl: -0.25, at: '2026-12-07T18:00:00.5Z' }); // waited 0.5s

  it('runs a total of net P/L in time order', () => {
    expect(cumulative([execution(won), execution(lost)]).map((c) => [c.net, c.total])).toEqual([[-0.25, -0.25], [0.5, 0.25]]);
  });

  it('nets each market, the biggest first', () => {
    expect(netByMarket([execution(won), execution(lost)])).toEqual([
      { symbol: 'Cowboys win', net: 0.5, wins: 1, losses: 0 },
      { symbol: 'Titans win', net: -0.25, wins: 0, losses: 1 },
    ]);
  });

  it('splits won and lost contracts by how long the order waited', () => {
    const buckets = byWait([execution(won), execution(lost)]);
    expect(buckets[0]).toEqual({ label: '<1s', won: 0, lost: 10, net: -0.25, fills: 1 });
    expect(buckets[2]).toEqual({ label: '10s–1m', won: 10, lost: 0, net: 0.5, fills: 1 });
  });

  it('times live hedges only, and counts what was missed', () => {
    const live = fill({
      live: true,
      legs: [
        { platform: 'Kalshi', action: 'buy', price: 0.31, fee: 0.01, best_price: 0.30, status: 'filled', latency_ms: 240 },
        { platform: 'Polymarket', action: 'sell', price: 0.29, fee: 0, best_price: 0.29, status: 'unfilled', latency_ms: 1800 },
      ],
    });
    const list = hedges([execution(live), execution(won)]); // the paper fill has no hedge
    expect(list.map((h) => [h.platform, h.latency, h.slippage, h.status])).toEqual([['Kalshi', 240, 1, 'filled'], ['Polymarket', 1800, 0, 'unfilled']]);
    expect(hedgeOutcomes(list)[1]).toEqual({ platform: 'Polymarket', legs: 1, filled: 0, partial: 0, missed: 1, median: 1800, slowest: 1800 });
  });

  it('picks round ticks', () => {
    expect(niceTicks(-0.3, 1.2)).toEqual([0, 0.5, 1]);
    expect(logTicks(0.4, 250)).toEqual([0.1, 1, 10, 100, 1000]);
  });
});

describe('chart ticks', () => {
  it('has no floating-point noise', () => {
    expect(niceTicks(0, 1)).toEqual([0, 0.2, 0.4, 0.6, 0.8, 1]);
    expect(niceTicks(-0.07, 0.03)).toEqual([-0.06, -0.04, -0.02, 0, 0.02]);
  });
});

describe('picked off', () => {
  const at = Date.parse('2026-12-07T18:00:30Z');
  // K − P mid: 1¢ at the fill, 0.5¢ a minute later, 2¢ five minutes later; nothing at fifteen yet.
  const points: [number, number, number][] = [[at - 30_000, 0.41, 0.40], [at + 60_000, 0.405, 0.40], [at + 300_000, 0.42, 0.40]];

  it('measures the mid’s move after a buy from our side', () => {
    const [k] = markouts([execution(fill())], new Map([['Cowboys win', points]]));
    expect(k.moves).toEqual([-0.5, 1, null]);
  });

  it('turns it round for a sell', () => {
    const [k] = markouts([execution(fill({ side: 'sell' }))], new Map([['Cowboys win', points]]));
    expect(k.moves.slice(0, 2)).toEqual([0.5, -1]);
  });

  it('needs a price close to the fill', () => {
    expect(midAt(points, at - 300_000)).toBeNull();
    expect(markouts([execution(fill())], new Map())[0].moves).toEqual([null, null, null]);
  });

  it('sums the moves and the share against us', () => {
    const list = markouts([execution(fill()), execution(fill({ side: 'sell' }))], new Map([['Cowboys win', points]]));
    expect(markoutSummary(list)).toEqual([
      { minutes: 1, mean: 0, against: 0.5, fills: 2 },
      { minutes: 5, mean: 0, against: 0.5, fills: 2 },
      { minutes: 15, mean: null, against: null, fills: 0 },
    ]);
  });
});


describe('what the trades say', () => {
  it('rates fills by how far the limit sat from the market, either side', () => {
    const order = { id: 1, symbol: 'x', book: 'Kalshi-Polymarket' as const, placed: '', quantity: 10 };
    const rows = fillByDistance([
      { ...order, side: 'buy', price: -0.05, arrival: 0, filled: 4, status: 'filled' }, // 5¢ under the ask
      { ...order, side: 'sell', price: 0.1, arrival: 0.05, filled: 2, status: 'cancelled' }, // 5¢ over the bid
      { ...order, side: 'buy', price: -0.2, arrival: 0, filled: 0, status: 'cancelled' }, // 20¢ away
      { ...order, side: 'buy', price: -0.05, arrival: 0, filled: 0, status: 'open' }, // not finished
      { ...order, side: 'buy', price: -0.05, filled: 10, status: 'filled' }, // no arrival price
    ]);
    expect(rows.find((b) => b.label === '4–6¢')).toEqual({ label: '4–6¢', orders: 2, asked: 20, filled: 6, rate: 0.3 });
    expect(rows.find((b) => b.label === '14¢+')!.rate).toBe(0);
    expect(rows.find((b) => b.label === '<2¢')!.rate).toBeNull();
  });

  it('nets fills and their fees by the K − P price they traded at', () => {
    const rows = byFillPrice([execution(fill({ price: -0.25, net_pnl: 2, fees: 0.5 })), execution(fill({ price: 0.02, net_pnl: -0.1, fees: 0.3 }))]);
    expect(rows[0]).toEqual({ label: '< −20', fills: 1, contracts: 10, net: 2, fees: 0.5 });
    expect(rows.find((b) => b.label === '0…5')).toEqual({ label: '0…5', fills: 1, contracts: 10, net: -0.1, fees: 0.3 });
  });

  it('finds the minutes that made the most and their share', () => {
    const found = busiestMinutes([
      execution(fill({ at: '2026-12-07T22:27:10Z', net_pnl: 3 })),
      execution(fill({ at: '2026-12-07T22:27:50Z', symbol: 'SEA -14.5', net_pnl: 3 })),
      execution(fill({ at: '2026-12-07T23:00:00Z', net_pnl: 4 })),
    ], 1);
    expect(found.total).toBe(10);
    expect(found.minutes).toEqual([{ at: '2026-12-07T22:27:00.000Z', fills: 2, net: 6, share: 0.6, markets: ['Cowboys win', 'SEA -14.5'] }]);
    expect(found.topShare).toBe(0.6);
  });

  it('counts fills under a contract and their share of the fees', () => {
    expect(smallFills([execution(fill({ quantity: 0.5, fees: 0.1 })), execution(fill({ quantity: 10, fees: 0.3 }))]))
      .toEqual({ fills: 1, share: 0.5, feeShare: 0.25 });
  });

  describe('days', () => {
    it('keys times by the local day and picks date ranges', () => {
      const now = new Date(2026, 11, 8, 15, 0);
      expect(dayKey(now)).toBe('2026-12-08');
      expect(presetDays('today', now)).toEqual(['2026-12-08', '2026-12-08']);
      expect(presetDays('yesterday', now)).toEqual(['2026-12-07', '2026-12-07']);
      expect(presetDays('week', now)).toEqual(['2026-12-02', '2026-12-08']);
      expect(presetDays('all', now)).toEqual(['', '']);
      const at = new Date(2026, 11, 7, 23, 59).toISOString();
      expect([inDays(at, '2026-12-07', '2026-12-07'), inDays(at, '2026-12-08', ''), inDays(at, '', '')]).toEqual([true, false, true]);
    });

    it('adds up P/L and contracts by day', () => {
      const late = new Date(2026, 11, 7, 23, 0).toISOString();
      const early = new Date(2026, 11, 8, 1, 0).toISOString();
      const days = dailyPnl([execution(fill({ at: early })), execution(fill({ at: late })), execution(fill({ at: late, quantity: 5 }))]);
      expect(days.map((d) => [d.day, d.fills, d.contracts])).toEqual([['2026-12-07', 2, 15], ['2026-12-08', 1, 10]]);
    });
  });
});

describe('instrument groups and Polymarket prices of fills', () => {
  it("gives each fill its order's group, else another order's on the same market, else none", () => {
    const of = fillGroups([{ id: 1, symbol: 'A', group: 'soccer' }, { id: 2, symbol: 'B', group: null }, { id: 3, symbol: 'B', group: 'basketball' }]);
    expect(of({ order_id: 1, symbol: 'A' })).toBe('soccer');
    expect(of({ order_id: 2, symbol: 'B' })).toBe('basketball');
    expect(of({ order_id: 9, symbol: 'C' })).toBe('none');
  });
  it('reads the price the Polymarket leg filled at, and nothing when it filled none', () => {
    expect(polymarketPrice({ legs: [{ platform: 'Kalshi', price: 0.49, status: 'filled' }, { platform: 'Polymarket', price: 0.56, status: 'filled' }] })).toBe(0.56);
    expect(polymarketPrice({ legs: [{ platform: 'Polymarket', price: 0.3, status: 'partial' }] })).toBe(0.3);
    expect(polymarketPrice({ legs: [{ platform: 'Polymarket', price: 0.3, status: 'unfilled' }] })).toBeNull();
    expect(polymarketPrice({ legs: [{ platform: 'Kalshi', price: 0.3, status: 'filled' }] })).toBeNull();
  });
});

describe('P/L by instrument group', () => {
  it('totals each group in order and runs each one up fill by fill', async () => {
    const { pnlByGroup, cumulativeByGroup } = await import('./analytics-stats');
    const e = (symbol: string, at: string, net: number) =>
      ({ fill: { symbol, at, net_pnl: net, gross_pnl: net + 0.1, fees: 0.1 }, quantity: 2 }) as never;
    const groupOf = (f: { symbol: string }) => (f.symbol.startsWith('BTC') ? 'btc_15m' : f.symbol === '?' ? 'none' : 'football');
    const fills = [e('BTC a', '2026-12-14T10:00:00Z', -1), e('Bears', '2026-12-14T09:00:00Z', 2), e('Bears', '2026-12-14T11:00:00Z', 0.5), e('?', '2026-12-14T12:00:00Z', 1)];
    const totals = pnlByGroup(fills, groupOf, ['football', 'btc_15m', 'none']);
    expect(totals.map((g) => [g.group, g.net, g.fills, g.contracts])).toEqual([['football', 2.5, 2, 4], ['btc_15m', -1, 1, 2], ['none', 1, 1, 2]]);
    expect(totals[0].fees).toBeCloseTo(0.2);
    expect(cumulativeByGroup(fills, groupOf).get('football')!.map((p) => p.total)).toEqual([2, 2.5]);
  });
});
