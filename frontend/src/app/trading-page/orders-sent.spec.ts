import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { dayRange, OrdersSent, sinceTime } from './orders-sent';

function order(id: number, symbol: string, status: PaperOrder['status'], side: 'buy' | 'sell', placed: string): PaperOrder {
  return { id, symbol, book: 'Kalshi-Polymarket', side, price: 0.02, quantity: 1, filled: status === 'filled' ? 1 : 0, status, placed } as PaperOrder;
}

describe('the Orders table', () => {
  const now = new Date();
  const recent = new Date(now.getTime() - 5 * 60_000).toISOString();
  const old = new Date(now.getTime() - 3 * 3600_000).toISOString();
  const orders = [order(1, 'Bears win', 'filled', 'buy', recent), order(2, 'Bears win', 'cancelled', 'sell', old), order(3, 'BTC up', 'open', 'buy', recent)];
  const fill = { order_id: 1, symbol: 'Bears win', quantity: 1, at: recent, net_pnl: 0.01, legs: [{ platform: 'Kalshi', action: 'buy', price: 0.4 }, { platform: 'Polymarket', action: 'sell', price: 0.42 }] } as unknown as PaperFill;

  function render() {
    const fixture = TestBed.createComponent(OrdersSent);
    fixture.componentRef.setInput('orders', orders);
    fixture.componentRef.setInput('fills', [fill]);
    fixture.detectChanges();
    return fixture;
  }
  const ids = (el: HTMLElement) => [...el.querySelectorAll('tbody tr.summary th[scope=row]')].map((th) => th.textContent!.trim().split(' ')[0] + ' ' + th.textContent!.trim().split(' ')[1]);
  const pick = (el: HTMLElement, label: string, value: string) => {
    const select = el.querySelector(`select[aria-label="${label}"]`) as HTMLSelectElement;
    select.value = value;
    select.dispatchEvent(new Event('change'));
  };

  it('is called Orders and filters by status, market, side, hedge and time', () => {
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('h2')!.textContent).toMatch(/^Orders /);
    expect(el.querySelectorAll('tbody tr.summary').length).toBe(3);
    const tick = (status: string) => {
      const box = el.querySelector(`[aria-label=Statuses] input[value="${status}"]`) as HTMLInputElement;
      box.checked = true;
      box.dispatchEvent(new Event('change'));
      fixture.detectChanges();
    };
    tick('cancelled');
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(1);
    tick('filled'); // more than one status at once
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(2);
    expect(el.querySelector('summary')!.textContent).toContain('filled, cancelled');
    (el.querySelector('button.clear') as HTMLButtonElement).click();
    pick(el, 'Market', 'BTC up');
    fixture.detectChanges();
    expect(ids(el)).toEqual(['BTC up']);
    (el.querySelector('button.clear') as HTMLButtonElement).click();
    pick(el, 'Side', 'buy');
    pick(el, 'Placed', '1h');
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(2);
    pick(el, 'Hedged', 'hedged');
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(1); // the one with a (paper) fill
  });

  it('works out where "Placed" starts', () => {
    const at = new Date('2026-12-11T15:00:00Z');
    expect(sinceTime('', at)).toBeNull();
    expect(sinceTime('1h', at)).toBe('2026-12-11T14:00:00.000Z');
  });

  it('filters by the days placed, both included', () => {
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    const day = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    const set = (label: string, value: string) => {
      const input = el.querySelector(`input[aria-label="${label}"]`) as HTMLInputElement;
      input.value = value;
      input.dispatchEvent(new Event('change'));
    };
    const tomorrow = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1);
    set('From date', day(tomorrow));
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(0);
    set('From date', '');
    set('To date', day(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)));
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBe(0);
    set('To date', day(now));
    fixture.detectChanges();
    expect(el.querySelectorAll('tbody tr.summary th[scope=row]').length).toBeGreaterThanOrEqual(2);
  });

  it('turns days into times', () => {
    expect(dayRange('', '')).toEqual([null, null]);
    const [first, last] = dayRange('2026-12-10', '2026-12-10');
    expect(Date.parse(last!) - Date.parse(first!)).toBe(24 * 3600_000);
  });
  it("shows each order's instrument group and filters by it", () => {
    const fixture = TestBed.createComponent(OrdersSent);
    fixture.componentRef.setInput('orders', [{ ...orders[0], group: 'football' }, { ...orders[2], group: 'btc_15m' }, orders[1]]);
    fixture.componentRef.setInput('fills', [fill]);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const groups = () => [...el.querySelectorAll('tbody tr.summary')].map((r) => (r.children[3] as HTMLElement | undefined)?.textContent?.trim());
    expect(groups()).toEqual(['BTC 15m', 'Football', '–']); // newest first
    pick(el, 'Group', 'btc_15m');
    fixture.detectChanges();
    expect(ids(el)).toEqual(['BTC up']);
    pick(el, 'Group', 'none');
    fixture.detectChanges();
    expect(groups()).toEqual(['–']);
  });
});

describe("an order's strategy", () => {
  afterEach(() => vi.unstubAllGlobals());

  it('links to the settings it was placed under', async () => {
    const strategy = { id: 3, created_at: '2026-12-12T15:00:00Z', settings: { quantity: 2, rank_by: '5m' },
      options: { order_type: 'rest', hedge_step_cents: 2, instrument_groups: ['btc_15m', 'btc_hourly'] } };
    const fetch = vi.fn(async () => new Response(JSON.stringify({ strategies: [strategy], current: 3 })));
    vi.stubGlobal('fetch', fetch);
    const fixture = TestBed.createComponent(OrdersSent);
    fixture.componentRef.setInput('orders', [
      { id: 7, symbol: 'BTC up', book: 'Kalshi-Polymarket', side: 'buy', price: 0.02, quantity: 1, filled: 0, status: 'open', placed: new Date().toISOString(), strategy: 3 },
      { id: 6, symbol: 'BTC up', book: 'Kalshi-Polymarket', side: 'buy', price: 0.02, quantity: 1, filled: 0, status: 'open', placed: new Date().toISOString() },
    ] as PaperOrder[]);
    fixture.detectChanges();
    const el = fixture.nativeElement as HTMLElement;
    const link = el.querySelector('tbody button.link') as HTMLButtonElement;
    expect(link.textContent!.trim()).toBe('#3');
    expect(el.querySelectorAll('tbody button.link').length).toBe(1); // the older order has none
    link.click();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    expect(fetch).toHaveBeenCalledWith('/api/predictions/trading/strategies?id=3');
    const shown = el.querySelector('.strategy')!.textContent!;
    expect(shown).toContain('Strategy #3');
    expect(shown).toContain('hedge_step_cents');
    expect(shown).toContain('btc_15m, btc_hourly');
  });

});
