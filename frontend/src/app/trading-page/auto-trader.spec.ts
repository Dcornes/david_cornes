import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { AutoState, PaperFill } from '../predictions-page/paper';
import { adjustedBreakeven, AutoTraderView, groupOf, outsideRange, sportOf } from './auto-trader';

describe('adjustedBreakeven', () => {
  it('rounds breakeven out to a whole cent, as the server trades', () => {
    expect(adjustedBreakeven(0.0322)).toBe(0.04);
    expect(adjustedBreakeven(0.0175)).toBe(0.02);
    expect(adjustedBreakeven(0.03)).toBe(0.03); // already whole: stays (not 0.04 from float error)
    expect(adjustedBreakeven(0.07)).toBe(0.07);
    expect(adjustedBreakeven(0)).toBe(0);
  });
});

describe('sportOf', () => {
  it("names a market's sport from its group, with soccer's league", () => {
    expect(sportOf({ group: 'KXNFLGAME-26DEC14KCDEN', kind: 'Winner' })).toBe('NFL');
    expect(sportOf({ group: 'KXNCAAFGAME-26DEC13ARMYNAVY', kind: 'Winner' })).toBe('College football');
    expect(sportOf({ group: 'KXNBASPREAD-26DEC12LALBOS', kind: 'Spreads' })).toBe('NBA');
    expect(sportOf({ group: 'KXNCAAMBGAME-26DEC12DUKEUNC', kind: 'Winner' })).toBe('College basketball');
    expect(sportOf({ group: 'SOCCER', kind: 'EPL · Arsenal vs Chelsea' })).toBe('Soccer · EPL');
    expect(sportOf({ group: 'BTC', kind: '15 min · 3:15 PM' })).toBe('Bitcoin');
    expect(sportOf({ group: null, kind: null })).toBe('');
  });
});

describe('price range', () => {
  const q = (bid: number | null, ask: number | null) => ({ bid, ask });
  it('works out a market\'s instrument group as the server does', () => {
    expect(groupOf({ group: 'BTC', kind: '15 min · 3:15 PM' })).toBe('btc_15m');
    expect(groupOf({ group: 'BTC', kind: '5PM ET Dec 12' })).toBe('btc_daily');
    expect(groupOf({ group: 'BTC', kind: '3PM ET Dec 12' })).toBe('btc_hourly');
    expect(groupOf({ group: 'KXNCAAFGAME-X', kind: 'Winner' })).toBe('football');
    expect(groupOf({ group: 'KXNBASPREAD-X', kind: 'Spreads' })).toBe('basketball');
    expect(groupOf({ group: 'SOCCER', kind: 'EPL · A vs B' })).toBe('soccer');
  });
  it('leaves out bids too low, asks too high and mids in the skipped band', () => {
    const range = { min_bid_cents: 5, max_ask_cents: 95 };
    expect(outsideRange(range, { Kalshi: q(0.5, 0.52), Polymarket: q(0.48, 0.5) })).toBeNull();
    expect(outsideRange(range, { Kalshi: q(0.001, 0.11), Polymarket: q(0.1, 0.12) })).toBe("Kalshi's bid 0.1¢, below the lowest 5¢");
    expect(outsideRange(range, { Kalshi: q(0.9, 0.97), Polymarket: q(0.9, 0.92) })).toBe("Kalshi's ask 97.0¢, above the highest 95¢");
    expect(outsideRange(range, { Kalshi: q(null, 0.3), Polymarket: q(0.28, 0.3) })).toBe('Kalshi has no bid');
    expect(outsideRange(range, { Kalshi: null, Polymarket: null })).toBeNull(); // no prices yet
    const band = { skip_mid_from_cents: 40, skip_mid_to_cents: 60 };
    expect(outsideRange(band, { Kalshi: q(0.49, 0.51), Polymarket: q(0.5, 0.52) })).toBe('mid 50.5¢, in the skipped band 40–60¢');
    expect(outsideRange(band, { Kalshi: q(0.3, 0.32), Polymarket: q(0.31, 0.33) })).toBeNull();
    const two = { ...band, skip_mid2_from_cents: 80, skip_mid2_to_cents: 90 };
    expect(outsideRange(two, { Kalshi: q(0.84, 0.86), Polymarket: q(0.85, 0.87) })).toBe('mid 85.5¢, in the skipped band 80–90¢');
    expect(outsideRange({}, { Kalshi: q(0.001, 0.99), Polymarket: q(null, null) })).toBeNull();
  });
});

describe('AutoTraderView', () => {
  afterEach(() => vi.unstubAllGlobals());

  function render(mode: 'paper' | 'live', liveOn: boolean): string {
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ markets: [] }))));
    const fixture = TestBed.createComponent(AutoTraderView);
    const state: AutoState = {
      on: true, mode, reason: null, selected: [], activity: {}, pnl: { paper: {}, live: {} },
      settings: { quantity: 1, edge: 0.01, min_volume: 0, top: 25 },
    } as AutoState;
    fixture.componentRef.setInput('state', state);
    fixture.componentRef.setInput('paperFunds', [{ platform: 'Kalshi', available: 200000 }]);
    fixture.componentRef.setInput('liveFunds', [{ platform: 'Kalshi', available: 512.5 }]);
    fixture.componentRef.setInput('live', { on: liveOn, available: true, reasons: [] });
    fixture.detectChanges();
    return (fixture.nativeElement as HTMLElement).textContent ?? '';
  }

  it('paper trading with Live on: says so, and shows the live balances too', () => {
    const text = render('paper', true);
    expect(text).toContain('Still paper trading');
    expect(text).toContain('Available (paper)');
    expect(text).toContain('512.50');
  });

  it('paper trading with Live off: only the paper balances', () => {
    const text = render('paper', false);
    expect(text).not.toContain('Still paper trading');
    expect(text).not.toContain('512.50');
  });

  it("lists a market's auto trades, newest first, for the P/L shown (paper or live)", () => {
    const fixture = TestBed.createComponent(AutoTraderView);
    const fill = (id: string, symbol: string, extra: Partial<PaperFill> = {}): PaperFill => ({
      order_id: 1, trade_id: id, symbol, book: 'Kalshi-Polymarket', side: 'buy', price: -0.04, quantity: 10, auto: true,
      legs: [{ platform: 'Kalshi', action: 'buy', price: 0.51 }, { platform: 'Polymarket', action: 'sell', price: 0.55 }],
      fees: 0.18, fees_known: true, gross_pnl: 0.4, net_pnl: 0.22, total_pnl: 0, at: '2026-12-09T15:00:00Z', ...extra,
    }) as PaperFill;
    fixture.componentRef.setInput('fills', [
      fill('a', 'Cowboys win'), fill('b', 'Lakers win'), fill('c', 'Cowboys win', { auto: false }),
      fill('d', 'Cowboys win', { live: true }), fill('e', 'Cowboys win'),
    ]);
    const view = fixture.componentInstance as unknown as {
      tradesOf: () => Map<string, PaperFill[]>; pnlMode: { set: (m: string) => void };
      legText: (leg: PaperFill['legs'][number]) => string;
    };
    expect(view.tradesOf().get('Cowboys win')!.map((f) => f.trade_id)).toEqual(['e', 'a']); // not the manual one, nor live
    view.pnlMode.set('live');
    expect(view.tradesOf().get('Cowboys win')!.map((f) => f.trade_id)).toEqual(['d']);
    expect(view.legText({ platform: 'Kalshi', action: 'buy', price: 0.515, status: 'partial' } as PaperFill['legs'][number])).toBe('B 51.5¢ (partial)');
  });

  it('with resting orders: shows the resting orders in place of the thresholds, and no quantity or edge (the settings tab has them)', async () => {
    const market = { symbol: 'BTC up 15m 12:15PM ET Dec 11', title: '', group: 'BTC', kind: '15 min · 12:15PM ET Dec 11', volume: 10,
      fees: { Kalshi: 0.07, Polymarket: 0 }, start: null };
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ markets: [market] }))));
    const fixture = TestBed.createComponent(AutoTraderView);
    fixture.componentRef.setInput('state', { on: true, mode: 'live', reason: null, selected: [market.symbol], activity: {}, pnl: { paper: {}, live: {} },
      settings: { quantity: 1, edge: 0.01, min_volume: 0, top: 25 } } as AutoState);
    fixture.componentRef.setInput('orderType', 'rest');
    fixture.componentRef.setInput('restEdge', 7);
    fixture.componentRef.setInput('restingState', { hedging: 0, unhedged: 0, stopped: {}, notes: {}, quotes: [
      { symbol: market.symbol, action: 'buy', price: 0.42, quantity: 1, filled: 0, kalshi_price: 0.5, live: true, state: 'resting', order_id: 'pm-1' }] });
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect([...el.querySelectorAll('form.settings label')].map((l) => l.textContent!.trim().split(' ')[0])).toEqual(['Pick', 'Top', 'Min']);
    expect(el.textContent).toContain("settings tab's edge (7¢)");
    expect(el.textContent).toContain('Poly buy order');
    expect(el.textContent).toContain('0.42 (K 0.50)');
  });

  it("shows each market's 5-minute volume, and saves ranking by it", async () => {
    const market = { symbol: 'BTC up 15m 1:15PM ET Dec 11', title: '', group: 'BTC', kind: '15 min · 1:15PM ET Dec 11', volume: 1_329_317,
      volume_5m: 191_294.18, volume_5m_by: { Kalshi: 190_628.54, Polymarket: 665.64 }, fees: { Kalshi: 0.07, Polymarket: 0 }, start: null };
    const fetch = vi.fn(async (url: string, init?: RequestInit) =>
      new Response(JSON.stringify(init?.method === 'PUT' ? { ...JSON.parse(init.body as string), selected: [] } : { markets: [market] })));
    vi.stubGlobal('fetch', fetch);
    const fixture = TestBed.createComponent(AutoTraderView);
    fixture.componentRef.setInput('state', { on: false, mode: 'paper', reason: null, selected: [market.symbol], activity: {}, pnl: { paper: {}, live: {} },
      settings: { quantity: 1, edge: 0.01, min_volume: 0, top: 25, rank_by: 'total' } } as AutoState);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    expect([...el.querySelectorAll('thead th')].map((th) => th.textContent!.trim())).toContain('5m volume');
    const cell = [...el.querySelectorAll('tbody td')].find((td) => td.textContent!.trim() === '191,294')!;
    expect(cell.getAttribute('title')).toBe('Last 5 minutes: Kalshi 190,629 · Polymarket 666');

    const rank = el.querySelector('form.settings select') as HTMLSelectElement;
    rank.value = '5m';
    rank.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    (el.querySelector('form.settings button[type=submit]') as HTMLButtonElement).click();
    await new Promise((r) => setTimeout(r));
    const put = fetch.mock.calls.find(([, init]) => init?.method === 'PUT')!;
    expect(JSON.parse(put[1]!.body as string).rank_by).toBe('5m');
  });
  it('picks markets by hand: ticking one saves it at once, and the table filters by group and league', async () => {
    const fees = { Kalshi: 0.07, Polymarket: 0 };
    const markets = [
      { symbol: 'Bears win', title: '', group: 'KXNFLGAME-26DEC14CHIGB', kind: 'Winner', volume: 10, fees, start: null, volatility: 4.5 },
      { symbol: 'Duke win', title: '', group: 'KXNCAAFGAME-26DEC14DUKUNC', kind: 'Winner', volume: 5, fees, start: null },
      { symbol: 'ARS-CHE Arsenal win', title: '', group: 'SOCCER', kind: 'EPL · Arsenal vs Chelsea', volume: 7, fees, start: null },
    ];
    const fetch = vi.fn(async (url: string, init?: RequestInit) =>
      new Response(JSON.stringify(init?.method === 'PUT' ? { selected: [] } : { markets })));
    vi.stubGlobal('fetch', fetch);
    const fixture = TestBed.createComponent(AutoTraderView);
    fixture.componentRef.setInput('state', { on: false, mode: 'paper', reason: null, selected: [], activity: {}, pnl: { paper: {}, live: {} },
      settings: { quantity: 1, edge: 0.01, min_volume: 0, top: 25, rank_by: 'manual', manual: ['Duke win'] } } as AutoState);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const names = () => [...el.querySelectorAll('tbody th.name .link')].map((b) => b.textContent!.trim());
    expect(names()).toEqual(['Duke win']); // trading only: the ticked one
    fixture.componentInstance['onlyTraded'].set(false);
    fixture.detectChanges();
    expect(names().sort()).toEqual(['ARS-CHE Arsenal win', 'Bears win', 'Duke win']);
    expect([...el.querySelectorAll('tbody td.sport')].map((td) => td.textContent!.trim()).sort())
      .toEqual(['Football · College', 'Football · NFL', 'Soccer · EPL']);
    fixture.componentInstance['groupFilter'].set('Football');
    fixture.componentInstance['subgroupFilter'].set('NFL');
    fixture.detectChanges();
    expect(names()).toEqual(['Bears win']);
    (el.querySelector('input[aria-label="Trade Bears win"]') as HTMLInputElement).click();
    await new Promise((r) => setTimeout(r));
    const put = fetch.mock.calls.find(([, init]) => init?.method === 'PUT')!;
    expect(JSON.parse(put[1]!.body as string)).toEqual({ min_volume: 0, top: 25, rank_by: 'manual', manual: ['Duke win', 'Bears win'] });
  });

  it('totals the markets listed apart from every market over all time', async () => {
    const market = { symbol: 'Bears win', title: '', group: 'KXNFLGAME', kind: 'Winner', volume: 10, fees: { Kalshi: 0.07, Polymarket: 0 }, start: null };
    vi.stubGlobal('fetch', vi.fn(async () => new Response(JSON.stringify({ markets: [market] }))));
    const tally = (fills: number, net: number) => ({ fills, contracts: fills * 3, gross: net + 0.1, fees: 0.1, net });
    const fixture = TestBed.createComponent(AutoTraderView);
    fixture.componentRef.setInput('state', { on: false, mode: 'live', reason: null, selected: [market.symbol], activity: {},
      pnl: { paper: {}, live: { 'Bears win': tally(2, 0.5), 'Finished game win': tally(10, -3) } },
      settings: { quantity: 1, edge: 0.01, min_volume: 0, top: 25 } } as AutoState);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.componentInstance['pnlMode'].set('live');
    fixture.detectChanges();
    const rows = [...(fixture.nativeElement as HTMLElement).querySelectorAll('tfoot tr')].map((r) => [...r.children].map((c) => c.textContent!.trim()));
    expect(rows[0].slice(0, 2)).toEqual(['The 1 markets listed (live, every trade on them)', '2']);
    expect(rows[0][5]).toBe('0.50');
    expect(rows[1].slice(0, 2)).toEqual(['All markets, all time (live), finished games included', '12']);
    expect(rows[1][5]).toBe('-2.50');
  });
});
