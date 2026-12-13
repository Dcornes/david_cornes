import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { ExchangeOrdersView } from './exchange-orders';

describe('the working orders on the exchanges', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('cancels every working order at once after one confirmation, and says which failed', async () => {
    const orders = [
      { platform: 'Kalshi', order_id: 'k1', market: 'KX-1', symbol: 'Bears win', action: 'buy', price: 0.4, quantity: 1, filled: 0, left: 1, placed: null },
      { platform: 'Polymarket', order_id: 'p1', market: 'pm-1', symbol: 'Bears win', action: 'sell', price: 0.45, quantity: 1, filled: 0, left: 1, placed: null },
    ];
    const cancels: string[] = [];
    vi.stubGlobal('fetch', vi.fn((url: string, init?: RequestInit) => {
      if (url.endsWith('/cancel')) {
        const id = JSON.parse(init!.body as string).order_id;
        cancels.push(id);
        return Promise.resolve({ ok: true, json: () => Promise.resolve(id === 'p1' ? { status: 'failed', message: 'not found' } : { status: 'cancelled' }) });
      }
      return Promise.resolve({ ok: true, json: () => Promise.resolve({ orders, errors: {}, at: new Date().toISOString() }) });
    }));
    const confirmMock = vi.fn().mockReturnValue(true);
    vi.stubGlobal('confirm', confirmMock);
    const fixture = TestBed.createComponent(ExchangeOrdersView);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const button = (fixture.nativeElement as HTMLElement).querySelector('button.cancel-all') as HTMLButtonElement;
    expect(button.disabled).toBe(false);
    button.click();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    expect(confirmMock).toHaveBeenCalledTimes(1);
    expect(confirmMock.mock.calls[0][0]).toContain('Cancel all 2 working orders');
    expect(cancels.sort()).toEqual(['k1', 'p1']);
    expect((fixture.nativeElement as HTMLElement).textContent).toContain("1 of 2 cancelled. Couldn't cancel p1: not found");
  });
});
