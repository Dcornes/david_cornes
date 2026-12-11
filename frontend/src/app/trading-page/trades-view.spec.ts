import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { PaperFill, PaperOrder } from '../predictions-page/paper';
import { TradesView } from './trades-view';

describe('the trades table', () => {
  afterEach(() => vi.unstubAllGlobals());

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
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const rows = [...(fixture.nativeElement as HTMLElement).querySelectorAll('table:first-of-type tbody tr')].map((r) => r.textContent!.replace(/\s+/g, ' ').trim());
    expect(rows[0]).toContain('Bears win');
    const fees = (fixture.nativeElement as HTMLElement).querySelector('table:first-of-type tbody tr td[title^="Kalshi"]') as HTMLElement;
    expect(fees.textContent!.trim()).toBe('0.10'); // the trade's fees in all
    expect(fees.title).toBe('Kalshi 0.1000 · Polymarket 0.0000'); // and each exchange's
    expect(rows[1]).toContain('Market hedge');
    expect(rows[1]).toContain('5 of 5 filled');
    expect(rows[2]).toContain('not filled (unfilled)'); // the Polymarket leg of the one-sided trade
    expect(rows[3]).toContain('not filled');
    expect(rows[3]).toContain('expired');
  });
});
