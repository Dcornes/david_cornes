import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { OutrightHint, OutrightLadder, outrightRows } from './outright-ladder';

describe('OutrightLadder', () => {
  const books = {
    Kalshi: { bids: [[0.41, 100], [0.4, 50]] as [number, number][], asks: [[0.43, 80]] as [number, number][] },
    Polymarket: { bids: [[0.42, 30]] as [number, number][], asks: [[0.445, 20], [0.46, 10]] as [number, number][] },
  };

  function serving(sent: { order: object } = { order: { platform: 'Kalshi', status: 'resting', filled: 0, trade_id: null, message: null } }) {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve({
      ok: true, status: 200, json: () => Promise.resolve(init?.method === 'POST' ? sent : { orders: [] }),
    }));
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  function render(enabled = true, hint: OutrightHint | null = null, paper = false) {
    const fixture = TestBed.createComponent(OutrightLadder);
    fixture.componentRef.setInput('symbol', 'Miami (FL) win');
    fixture.componentRef.setInput('books', books);
    fixture.componentRef.setInput('enabled', enabled);
    fixture.componentRef.setInput('paper', paper);
    fixture.componentRef.setInput('hint', hint);
    fixture.detectChanges();
    return fixture;
  }

  const cell = (el: HTMLElement, label: string) => el.querySelector(`[aria-label^="${label}"]`) as HTMLButtonElement;
  const posted = (fetchMock: ReturnType<typeof serving>) =>
    fetchMock.mock.calls.filter(([, init]) => init?.method === 'POST').map(([url, init]) => [url, JSON.parse(init!.body as string)]);

  afterEach(() => vi.unstubAllGlobals());

  it('puts every cent from 99 to 1 on its own row, each platform\'s size there, asks above the middle', () => {
    const rows = outrightRows(books);
    expect(rows.length).toBe(99);
    const at = (c: number) => rows.find((r) => r.cents === c)!;
    expect(at(43).sizes).toEqual({ Kalshi: { side: 'ask', quantity: 80 }, Polymarket: null });
    expect(at(45).sizes.Polymarket).toEqual({ side: 'ask', quantity: 20 }); // 44.5¢ rounds up for an ask
    expect(at(42).sizes).toEqual({ Kalshi: null, Polymarket: { side: 'bid', quantity: 30 } });
    expect(at(41).sizes.Kalshi).toEqual({ side: 'bid', quantity: 100 });
    expect([at(43).above, at(42).above, at(41).above]).toEqual([true, false, false]); // middle: (42 + 43) / 2
  });

  it('sends nothing until the order shown is confirmed, then sends that limit order', async () => {
    const fetchMock = serving();
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    cell(el, 'buy on Polymarket at 42¢').click();
    fixture.detectChanges();
    expect(posted(fetchMock)).toEqual([]);
    expect(el.querySelector('[role=alertdialog]')!.textContent).toContain('Buy 1 Miami (FL) win on Polymarket at 42¢');
    (el.querySelector('.confirm .send') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(posted(fetchMock)).toEqual([['/api/predictions/trading/outright',
      { symbol: 'Miami (FL) win', platform: 'Polymarket', action: 'buy', quantity: 1, price: 0.42, trade_id: null }]]);
  });

  it('sells on the side picked, and Cancel drops the order', () => {
    const fetchMock = serving();
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    (el.querySelector('[role=radio].sell') as HTMLButtonElement).click();
    fixture.detectChanges();
    cell(el, 'sell on Kalshi at 45¢').click();
    fixture.detectChanges();
    expect(el.querySelector('[role=alertdialog]')!.textContent).toContain('Sell 1');
    [...el.querySelectorAll<HTMLButtonElement>('.confirm button')].find((b) => b.textContent!.trim() === 'Cancel')!.click();
    fixture.detectChanges();
    expect(el.querySelector('[role=alertdialog]')).toBeNull();
    expect(posted(fetchMock)).toEqual([]);
  });

  it('is shown but not clickable once the event has finished', () => {
    serving();
    const el = render(false).nativeElement as HTMLElement;
    expect(cell(el, 'buy on Kalshi at 41¢').disabled).toBe(true);
    expect(el.textContent).toContain('trading is closed');
  });

  it('with live trading off, places paper orders', async () => {
    const fetchMock = serving();
    const fixture = render(true, null, true);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('a paper limit order');
    cell(el, 'buy on Polymarket at 42¢').click();
    fixture.detectChanges();
    expect(el.querySelector('.confirm')!.textContent).toContain('a paper limit order');
    (el.querySelector('.confirm .send') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(posted(fetchMock)[0][1]).toEqual({ symbol: 'Miami (FL) win', platform: 'Polymarket', action: 'buy', quantity: 1, price: 0.42, trade_id: null });
  });

  it("opened from an unhedged trade, sets the short leg's side and size and sends the trade with it", async () => {
    const fetchMock = serving();
    const fixture = render(true, { symbol: 'Miami (FL) win', trade_id: 't1', platform: 'Kalshi', action: 'sell', quantity: 3 });
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('Hedging trade t1: Kalshi is short, sell 3');
    cell(el, 'sell on Kalshi at 43¢').click();
    fixture.detectChanges();
    (el.querySelector('.confirm .send') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(posted(fetchMock)[0][1]).toEqual({ symbol: 'Miami (FL) win', platform: 'Kalshi', action: 'sell', quantity: 3, price: 0.43, trade_id: 't1' });
  });

  it('shows the server\'s refusal', async () => {
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => Promise.resolve(init?.method === 'POST'
      ? { ok: false, status: 422, json: () => Promise.resolve({ detail: 'Outright orders are live only' }) }
      : { ok: true, status: 200, json: () => Promise.resolve({ orders: [] }) })));
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    cell(el, 'buy on Kalshi at 40¢').click();
    fixture.detectChanges();
    (el.querySelector('.confirm .send') as HTMLButtonElement).click();
    await fixture.whenStable();
    fixture.detectChanges();
    expect(el.querySelector('[role=alert]')!.textContent).toContain('Outright orders are live only');
  });
});
