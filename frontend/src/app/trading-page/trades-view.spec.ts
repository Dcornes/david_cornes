import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { Expansion } from './expansion';
import { TRADES_EXPANSION, TradesView } from './trades-view';

describe('the trades table', () => {
  afterEach(() => vi.unstubAllGlobals());
  // the tests below start with every trade open; the tab itself starts collapsed (see the last test)
  beforeEach(() => TRADES_EXPANSION.expandAll());
  afterEach(() => localStorage.removeItem('trades-expanded'));

  it('starts collapsed, and keeps the last Expand all / Collapse all', () => {
    localStorage.removeItem('trades-expanded');
    const first = new Expansion<string>(false, 'trades-expanded');
    expect(first.collapsed()).toBe(true);
    first.expandAll();
    expect(new Expansion<string>(false, 'trades-expanded').expanded()).toBe(true);
    expect(TRADES_EXPANSION).toBeInstanceOf(Expansion); // one for the tab, outliving it between tab switches
  });


  it('shows unfilled orders, legs that filled nothing, and a market hedge as its own row', async () => {
    const hedged = {
      order_id: 1, trade_id: 't1', live: true, symbol: 'Bears win', book: 'Kalshi-Polymarket', side: 'buy', price: 0.02, quantity: 5,
      fees: 0.1, fees_known: true, gross_pnl: 0.05, net_pnl: -0.05, expected_net_pnl: 0.08, total_pnl: 0, at: '2026-12-11T12:00:02Z',
      legs: [
        { platform: 'Kalshi', action: 'buy', price: 0.43, fee: 0.1, status: 'filled', quantity: 5,
          market_hedge: { quantity: 5, filled: 5, price: 0.43, limit: 0.45, status: 'filled' } },
        { platform: 'Polymarket', action: 'sell', price: 0.45, fee: 0, status: 'filled', quantity: 5 },
      ],
    } as unknown as PaperFill;
    const oneSided = {
      ...hedged, order_id: 2, trade_id: 't2', at: '2026-12-11T12:00:01Z',
      legs: [{ platform: 'Kalshi', action: 'buy', price: 0.43, fee: 0.1, status: 'filled', quantity: 5 },
        { platform: 'Polymarket', action: 'sell', price: 0.45, fee: 0, status: 'unfilled', quantity: 0 }],
    } as unknown as PaperFill;
    const missed = { id: 3, symbol: 'Bears win', book: 'Kalshi-Polymarket', side: 'sell', price: 0.03, quantity: 1, filled: 0,
      status: 'expired', placed: '2026-12-11T12:00:00Z', live: true } as PaperOrder;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ fills: [hedged, oneSided], orders: [missed] }) }));
    const fixture = TestBed.createComponent(TradesView);
    fixture.componentRef.setInput('live', true);
    fixture.detectChanges();
    showAll(fixture.nativeElement as HTMLElement); // these trades are from past days
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const text = (r: Element | null) => r!.textContent!.replace(/\s+/g, ' ').trim();
    const rows = [...el.querySelectorAll('table:first-of-type tbody tr.summary')].map(text);
    expect(rows[0]).toContain('Bears win');
    const fees = (fixture.nativeElement as HTMLElement).querySelector('table:first-of-type tbody tr td[title^="Kalshi"]') as HTMLElement;
    expect(fees.textContent!.trim()).toBe('0.10'); // the trade's fees in all
    expect(fees.title).toBe('Kalshi 0.1000 · Polymarket 0.0000'); // and each exchange's
    const hedgeRow = text(el.querySelector('tr.market-hedge:not(.missing):not(.by-hand)'));
    expect(hedgeRow).toContain('Market hedge');
    expect(hedgeRow).toContain('5 of 5 filled');
    expect(rows[1]).toContain('not filled (unfilled)'); // the Polymarket leg of the one-sided trade
    expect(text(el.querySelector('tr.missing'))).toContain('↳ No hedge Polymarket: sell 5 YES missing'); // a hedge done by hand can be added there
    expect(rows[2]).toContain('not filled');
    expect(rows[2]).toContain('expired');
    // each trade's legs sit under it, open to start with
    const legs = () => [...el.querySelectorAll('tbody tr.leg:not(.market-hedge)')].map(text);
    expect(legs()).toHaveLength(4);
    expect(legs()[0]).toContain('Kalshi');
    expect(legs()[1]).toContain('Polymarket');
    const button = (label: string) => [...el.querySelectorAll('.expand-all button')].find((b) => b.textContent!.includes(label)) as HTMLButtonElement;
    button('Collapse all').click();
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.leg')).toHaveLength(0);
    (el.querySelectorAll('tr.summary button.toggle')[1] as HTMLButtonElement).click(); // just the second trade
    fixture.detectChanges();
    expect(legs()).toHaveLength(2);
    expect(el.querySelector('tr.missing')).not.toBeNull();
    button('Expand all').click();
    fixture.detectChanges();
    expect(legs()).toHaveLength(4);
  });
  it('records a hedge done by hand: picks the exchange fill and posts it', async () => {
    const miami = {
      order_id: 9, trade_id: 'm1', live: true, resting: true, symbol: 'Miami (FL) win', book: 'Kalshi-Polymarket', side: 'buy', price: -0.12,
      quantity: 0, matched_quantity: 3, fees: 0, fees_known: true, gross_pnl: 0, net_pnl: 0, total_pnl: 0, at: '2026-12-13T00:47:47Z',
      legs: [
        { platform: 'Kalshi', action: 'buy', price: 0.44, fee: 0, status: 'unfilled', quantity: 0, limit_price: 0.52 },
        { platform: 'Polymarket', action: 'sell', price: 0.56, fee: 0, status: 'filled', quantity: 3 },
      ],
    } as unknown as PaperFill;
    const kalshiFill = { platform: 'Kalshi', fill_id: 'k-9', order_id: 'manual', market: 'KXNCAAMBGAME-26DEC12MIATEX-MIA', symbol: 'Miami (FL) win',
      action: 'buy', price: 0.51, quantity: 3, taker: true, fee: 0.06, at: '2026-12-13T00:55:00Z' };
    const fetch = vi.fn(async (url: string, init?: RequestInit) => {
      const body = url.includes('/hedge') ? { fill: miami } : url.includes('/exchanges') ? { fills: [kalshiFill], errors: {}, at: '' } : { fills: [miami], orders: [] };
      return { ok: true, json: () => Promise.resolve(body), init } as unknown as Response;
    });
    vi.stubGlobal('fetch', fetch);
    const fixture = TestBed.createComponent(TradesView);
    fixture.componentRef.setInput('live', true);
    fixture.detectChanges();
    showAll(fixture.nativeElement as HTMLElement); // these trades are from past days
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    (el.querySelector('button.record') as HTMLButtonElement).click();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    expect(el.querySelector('.hedge-form h4')!.textContent).toContain('Kalshi: buy YES, 3 missing');
    const pick = el.querySelector('.hedge-form .picks button') as HTMLButtonElement;
    expect(pick.textContent).toContain('buy 3 at 51.0¢');
    pick.click();
    fixture.detectChanges();
    (el.querySelector('.hedge-form button[type=submit]') as HTMLButtonElement).click();
    await new Promise((r) => setTimeout(r));
    const post = fetch.mock.calls.find(([url]) => url.includes('/hedge'))!;
    expect(post[0]).toBe('/api/predictions/trading/fills/m1/hedge');
    expect(JSON.parse(post[1]!.body as string)).toEqual({ platform: 'Kalshi', quantity: 3, price: 0.51, fee: 0.06, fill_id: 'k-9', at: '2026-12-13T00:55:00Z' });
  });
  describe('hedging on Kalshi from the trade', () => {
    const shortTrade = (kalshi: object = {}) => ({
      order_id: 9, trade_id: 'm1', live: true, resting: true, symbol: 'Miami (FL) win', book: 'Kalshi-Polymarket', side: 'buy', price: -0.12,
      quantity: 0, matched_quantity: 3, fees: 0, fees_known: true, gross_pnl: 0, net_pnl: 0, total_pnl: 0, at: '2026-12-13T00:47:47Z',
      legs: [
        { platform: 'Kalshi', action: 'buy', price: 0.44, fee: 0, status: 'unfilled', quantity: 0, limit_price: 0.52, ...kalshi },
        { platform: 'Polymarket', action: 'sell', price: 0.56, fee: 0, status: 'filled', quantity: 3 },
      ],
    } as unknown as PaperFill);
    async function show(fill: PaperFill, reply: object = { fill, order: { status: 'resting' } }) {
      const fetch = vi.fn(async (url: string) => ({ ok: true, json: () => Promise.resolve(
        url.includes('/kalshi-hedge') ? reply : url.includes('/exchanges') ? { fills: [], errors: {}, at: '' } : { fills: [fill], orders: [] }) }));
      vi.stubGlobal('fetch', fetch);
      const fixture = TestBed.createComponent(TradesView);
      fixture.componentRef.setInput('live', true);
      fixture.detectChanges();
      showAll(fixture.nativeElement as HTMLElement);
      await fixture.whenStable();
      await new Promise((r) => setTimeout(r));
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      const button = (label: string) => [...el.querySelectorAll('button')].find((b) => b.textContent!.includes(label)) as HTMLButtonElement | undefined;
      const posts = () => fetch.mock.calls.filter(([url]) => (url as string).includes('/kalshi-hedge')) as unknown as [string, RequestInit][];
      return { fixture, el, button, posts };
    }

    it('sends the missing contracts at market once confirmed, and nothing if not', async () => {
      const { button, posts } = await show(shortTrade());
      const confirm = vi.fn().mockReturnValueOnce(false).mockReturnValueOnce(true);
      vi.stubGlobal('confirm', confirm);
      button('Hedge on Kalshi at market')!.click();
      await new Promise((r) => setTimeout(r));
      expect(posts()).toHaveLength(0);
      button('Hedge on Kalshi at market')!.click();
      await new Promise((r) => setTimeout(r));
      expect(confirm.mock.calls[1][0]).toContain('buy 3 YES of Miami (FL) win at market');
      expect(posts()[0][0]).toBe('/api/predictions/trading/fills/m1/kalshi-hedge');
      expect(posts()[0][1].method).toBe('POST');
      expect(JSON.parse(posts()[0][1].body as string)).toEqual({ kind: 'market', quantity: 3 });
    });

    it('places a limit order from its form', async () => {
      const { fixture, el, button, posts } = await show(shortTrade());
      vi.stubGlobal('confirm', vi.fn(() => true));
      button('Limit order on Kalshi')!.click();
      fixture.detectChanges();
      const form = el.querySelector('.kalshi-form')!;
      expect(form.textContent).toContain('buy YES, up to 3');
      const price = [...form.querySelectorAll('label')].find((l) => l.textContent!.includes('YES limit'))!.querySelector('input')!;
      price.value = '0.48';
      price.dispatchEvent(new Event('input'));
      fixture.detectChanges();
      (form.querySelector('button[type=submit]') as HTMLButtonElement).click();
      await new Promise((r) => setTimeout(r));
      fixture.detectChanges();
      expect(JSON.parse(posts()[0][1].body as string)).toEqual({ kind: 'limit', quantity: 3, price: 0.48 });
      expect(el.querySelector('.kalshi-form')).toBeNull(); // closed once placed
    });

    it('shows a resting order with its fills, and cancels it', async () => {
      const fill = shortTrade({ status: 'partial', quantity: 1, price: 0.48,
        manual_hedges: [{ quantity: 1, price: 0.48, fee: 0.02, fill_id: null, at: '2026-12-13T00:50:00Z', order_id: 'k-o1', sent: true }],
        kalshi_order: { order_id: 'k-o1', kind: 'limit', action: 'buy', price: 0.48, quantity: 3, filled: 1, status: 'resting', placed_at: '2026-12-13T00:49:00Z' } });
      const { el, button, posts } = await show(fill);
      const text = el.textContent!.replace(/\s+/g, ' ');
      expect(text).toContain('↳ Hedge sent to Kalshi Kalshi · Miami (FL) win · order k-o1');
      expect(text).toContain('↳ Kalshi limit order');
      expect(text).toContain('1 of 3 filled (resting)');
      expect(text).toContain('2 YES missing, 2 on a resting order');
      expect(button('Hedge on Kalshi at market')).toBeUndefined(); // all that's missing rests on Kalshi
      expect(button('Edit')).toBeUndefined(); // a hedge sent from here isn't edited by hand
      vi.stubGlobal('confirm', vi.fn(() => true));
      button('Cancel order')!.click();
      await new Promise((r) => setTimeout(r));
      expect(posts()[0][1].method).toBe('DELETE');
    });

    it('shows Kalshi\'s top of book in the limit order form, and starts at the price that fills now', async () => {
      const fill = shortTrade();
      const fetch = vi.fn(async (url: string) => ({ ok: true, json: () => Promise.resolve(url.includes('/exchanges') ? { fills: [], errors: {}, at: '' } : { fills: [fill], orders: [] }) }));
      vi.stubGlobal('fetch', fetch);
      const fixture = TestBed.createComponent(TradesView);
      fixture.componentRef.setInput('live', true);
      fixture.componentRef.setInput('snapshots', new Map([['Miami (FL) win', { symbol: 'Miami (FL) win', exchanges: [
        { exchange: 'Kalshi', bid: '0.47', bid_quantity: '120', ask: '0.49', ask_quantity: '80', timestamp: '' }] }]]));
      fixture.detectChanges();
      showAll(fixture.nativeElement as HTMLElement);
      await fixture.whenStable();
      await new Promise((r) => setTimeout(r));
      fixture.detectChanges();
      const el = fixture.nativeElement as HTMLElement;
      ([...el.querySelectorAll('button')].find((b) => b.textContent!.includes('Limit order on Kalshi')) as HTMLButtonElement).click();
      fixture.detectChanges();
      const top = el.querySelector('.kalshi-form .top-of-book')!;
      expect(top.textContent!.replace(/\s+/g, ' ')).toContain('bid 47¢ × 120 · ask 49¢ × 80');
      const price = () => [...el.querySelectorAll('.kalshi-form label')].find((l) => l.textContent!.includes('YES limit'))!.querySelector('input')!;
      expect(price().value).toBe('0.49'); // buying: the ask
      (top.querySelector('button') as HTMLButtonElement).click(); // the bid
      fixture.detectChanges();
      expect(price().value).toBe('0.47');
    });

    it('shows a one-sided trade\'s open position in its P/L', async () => {
      const fill = shortTrade();
      vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true, json: () => Promise.resolve(url.includes('/exchanges') ? { fills: [], errors: {}, at: '' } : { fills: [fill], orders: [] }) })));
      const fixture = TestBed.createComponent(TradesView);
      fixture.componentRef.setInput('live', true);
      fixture.componentRef.setInput('snapshots', new Map([['Miami (FL) win', { symbol: 'Miami (FL) win', exchanges: [
        { exchange: 'Polymarket', bid: '0.50', bid_quantity: '10', ask: '0.52', ask_quantity: '10', timestamp: '' }] }]]));
      fixture.detectChanges();
      showAll(fixture.nativeElement as HTMLElement);
      await fixture.whenStable();
      await new Promise((r) => setTimeout(r));
      fixture.detectChanges();
      const cell = [...(fixture.nativeElement as HTMLElement).querySelectorAll('tbody td')].find((td) => td.textContent!.includes('open'))!;
      expect(cell.textContent).toContain('0.12'); // sold 3 at 56¢ on Polymarket, 52¢ to buy back now
      expect(cell.getAttribute('title')).toContain('Polymarket short 3 YES: ask now 52¢');
    });

    it('shows why Kalshi refused it', async () => {
      const fill = shortTrade();
      const { fixture, el, button } = await show(fill, { fill, order: { status: 'refused', message: 'Kalshi refused it: HTTP 400 insufficient_balance' } });
      vi.stubGlobal('confirm', vi.fn(() => true));
      button('Hedge on Kalshi at market')!.click();
      await new Promise((r) => setTimeout(r));
      fixture.detectChanges();
      expect(el.querySelector('tr.missing [role=alert]')!.textContent).toContain('insufficient_balance');
    });
  });
  it('lists a hedge done by hand under its trade, and offers an outside fill as the hedge of the trade missing one', async () => {
    const base = {
      order_id: 9, live: true, symbol: 'Miami (FL) win', book: 'Kalshi-Polymarket', side: 'buy', price: -0.12,
      quantity: 3, fees: 0.06, fees_known: true, gross_pnl: 0.15, net_pnl: 0.09, total_pnl: 0,
    };
    const recorded = { ...base, trade_id: 'm1', at: '2026-12-13T00:47:47Z', legs: [
      { platform: 'Kalshi', action: 'buy', price: 0.51, fee: 0.06, status: 'filled', quantity: 3,
        manual_hedges: [{ quantity: 3, price: 0.51, fee: 0.06, fill_id: 'k-9', at: '2026-12-13T00:55:00Z' }] },
      { platform: 'Polymarket', action: 'sell', price: 0.56, fee: 0, status: 'filled', quantity: 3 },
    ] } as unknown as PaperFill;
    const short = { ...base, trade_id: 'm2', quantity: 0, matched_quantity: 2, at: '2026-12-13T01:00:00Z', legs: [
      { platform: 'Kalshi', action: 'buy', price: 0.44, fee: 0, status: 'unfilled', quantity: 0 },
      { platform: 'Polymarket', action: 'sell', price: 0.57, fee: 0, status: 'filled', quantity: 2 },
    ] } as unknown as PaperFill;
    const outside = { platform: 'Kalshi', fill_id: 'k-10', order_id: 'manual', market: 'KX', symbol: 'Miami (FL) win',
      action: 'buy', price: 0.5, quantity: 2, taker: true, fee: 0.04, at: '2026-12-13T01:02:00Z' };
    vi.stubGlobal('fetch', vi.fn(async (url: string) => ({ ok: true,
      json: () => Promise.resolve(url.includes('/exchanges') ? { fills: [outside], errors: {}, at: '' } : { fills: [recorded, short], orders: [] }) })));
    const fixture = TestBed.createComponent(TradesView);
    fixture.componentRef.setInput('live', true);
    fixture.detectChanges();
    showAll(fixture.nativeElement as HTMLElement); // these trades are from past days
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const text = el.textContent!.replace(/\s+/g, ' ');
    expect(text).toContain('↳ Hedge by hand Kalshi · Miami (FL) win · fill k-9');
    expect(text).toContain('↳ No hedge Kalshi: buy 2 YES missing');
    const use = [...el.querySelectorAll('button.record')].find((b) => b.textContent!.includes('Use as hedge')) as HTMLButtonElement;
    use.click();
    fixture.detectChanges();
    const price = [...el.querySelectorAll('.hedge-form label')].find((l) => l.textContent!.includes('YES price'))!.querySelector('input')!;
    expect(price.value).toBe('0.5');
    price.value = '0.49';
    price.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(el.querySelector('.hedge-form')!.textContent).toContain('From your Kalshi fill k-10'); // still linked after the edit
  });
  it("shows a resting order's hedge: the Kalshi price its quote was built on, and where the hedge filled", async () => {
    const picked = {
      order_id: 5, trade_id: 't5', live: true, resting: true, symbol: 'BTC up 15m', book: 'Kalshi-Polymarket', side: 'buy', price: -0.12, quantity: 3,
      fees: 0.05, fees_known: true, gross_pnl: 0.06, net_pnl: 0.01, total_pnl: 0, at: '2026-12-12T17:43:41Z',
      legs: [
        { platform: 'Kalshi', action: 'buy', price: 0.6, fee: 0.05, status: 'filled', quantity: 3, limit_price: 0.61 },
        { platform: 'Polymarket', action: 'sell', price: 0.62, fee: 0, status: 'filled', quantity: 3 },
      ],
    } as unknown as PaperFill;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ fills: [picked], orders: [] }) }));
    const fixture = TestBed.createComponent(TradesView);
    fixture.componentRef.setInput('live', true);
    fixture.detectChanges();
    showAll(fixture.nativeElement as HTMLElement); // these trades are from past days
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const cell = [...(fixture.nativeElement as HTMLElement).querySelectorAll('table:first-of-type tbody tr td')]
      .find((td) => (td as HTMLElement).title.startsWith('Polymarket sold')) as HTMLElement;
    expect(cell.textContent!.replace(/\s+/g, ' ').trim()).toBe('50.0 → 60.0 (+10.00¢)'); // quoted against 50¢, hedged at 60¢
    expect(cell.title).toContain('the hedge bought at 60.0¢ (last limit 61.0¢)');
  });
  it('shows today\'s trades to start with, and other days on asking', async () => {
    const today = new Date();
    const old = new Date(today.getFullYear(), today.getMonth(), today.getDate() - 3, 12);
    const at = (d: Date) => d.toISOString();
    const trade = (id: string, when: Date) => ({
      order_id: 1, trade_id: id, live: true, symbol: id + ' win', book: 'Kalshi-Polymarket', side: 'buy', price: 0.02, quantity: 1,
      fees: 0, fees_known: true, gross_pnl: 0.01, net_pnl: 0.01, total_pnl: 0, at: at(when),
      legs: [{ platform: 'Kalshi', action: 'buy', price: 0.4, fee: 0, status: 'filled', quantity: 1 },
        { platform: 'Polymarket', action: 'sell', price: 0.42, fee: 0, status: 'filled', quantity: 1 }],
    }) as unknown as PaperFill;
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ fills: [trade('Old', old), trade('New', today)], orders: [] }) }));
    const fixture = TestBed.createComponent(TradesView);
    fixture.componentRef.setInput('live', true);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const markets = () => [...el.querySelectorAll('tr.summary th[scope=row]')].map((th) => th.textContent!.trim().split(' ')[0]);
    expect(markets()).toEqual(['New']);
    const press = (label: string) => ([...el.querySelectorAll('.range button')].find((b) => b.textContent!.trim() === label) as HTMLButtonElement).click();
    press('7 days');
    fixture.detectChanges();
    expect(markets()).toEqual(['New', 'Old']);
    const from = el.querySelector('.dates input') as HTMLInputElement;
    from.value = at(old).slice(0, 10);
    from.dispatchEvent(new Event('change'));
    const to = el.querySelectorAll('.dates input')[1] as HTMLInputElement;
    to.value = from.value;
    to.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    expect(markets()).toEqual(['Old']);
  });
});

/** Show every day's trades (the tab starts on today's). */
function showAll(el: HTMLElement): void {
  ([...el.querySelectorAll('.range button')].find((b) => b.textContent!.trim() === 'All') as HTMLButtonElement).click();
}
