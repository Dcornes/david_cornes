import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { PaperFill } from '../predictions-page/paper';
import { holdings, PositionsView } from './positions-view';

/** A K − P fill: buying the spread buys Kalshi and sells Polymarket; selling it is the reverse. */
function fill(side: 'buy' | 'sell', quantity: number, kalshi: number, polymarket: number, symbol = 'A'): PaperFill {
  const [k, p] = side === 'buy' ? (['buy', 'sell'] as const) : (['sell', 'buy'] as const);
  return {
    symbol,
    side,
    quantity,
    legs: [
      { platform: 'Kalshi', action: k, price: kalshi },
      { platform: 'Polymarket', action: p, price: polymarket },
    ],
  } as unknown as PaperFill;
}

describe('holdings', () => {
  it('adds up each platform: a hedged buy is YES on Kalshi and NO on Polymarket', () => {
    const h = holdings([fill('buy', 10, 0.4, 0.45), fill('buy', 30, 0.44, 0.47)]).get('A')!;
    expect(h.Kalshi.contracts).toBe(40);
    expect(h.Kalshi.average).toBeCloseTo(0.43); // (10 × 0.40 + 30 × 0.44) / 40
    expect(h.Polymarket.contracts).toBe(-40);
    expect(h.Polymarket.average).toBeCloseTo(0.465);
  });

  it('keeps the average as a holding is partly closed, and clears it when closed', () => {
    const fills = [fill('buy', 10, 0.4, 0.45), fill('sell', 4, 0.5, 0.48)];
    expect(holdings(fills).get('A')!.Kalshi).toEqual({ contracts: 6, average: 0.4 });
    fills.push(fill('sell', 6, 0.5, 0.48));
    expect(holdings(fills).get('A')!.Kalshi).toEqual({ contracts: 0, average: null });
  });

  it('starts afresh at the new price when a holding turns round', () => {
    const h = holdings([fill('buy', 5, 0.4, 0.45), fill('sell', 8, 0.52, 0.5)]).get('A')!;
    expect(h.Kalshi).toEqual({ contracts: -3, average: 0.52 });
  });
});

describe('the positions tab', () => {
  afterEach(() => vi.unstubAllGlobals());

  it("splits into Kalshi and Polymarket tables and, live, counts what the platforms hold (trades on their own sites too)", async () => {
    const live = { ...fill('buy', 5, 0.4, 0.45), live: true, at: '2026-12-10T12:00:00Z', trade_id: 't1' } as PaperFill;
    const responses: Record<string, unknown> = {
      '/api/predictions/trading/review': { fills: [live] },
      // Polymarket's own site: 5 more NO bought by hand, so the account holds 10 NO there; and a market not listed here on Kalshi
      '/api/predictions/trading/positions/exchanges': { positions: { A: { Kalshi: 5, Polymarket: -10 } }, unmatched: { Kalshi: { 'KX-OTHER': 3 }, Polymarket: {} }, errors: {}, at: '2026-12-10T12:01:00Z' },
    };
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, json: () => Promise.resolve(responses[url]) })));
    const fixture = TestBed.createComponent(PositionsView);
    fixture.componentRef.setInput('live', true);
    fixture.componentRef.setInput('markets', [{ symbol: 'A', title: 'A game', start: '2099-01-01T00:00:00Z' }]);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const tables = [...(fixture.nativeElement as HTMLElement).querySelectorAll('section.platform')];
    expect(tables.map((t) => t.querySelector('h3')!.textContent!.replace(/\s+/g, ' ').trim())).toEqual(['Kalshi 2 markets', 'Polymarket US 1 market']);
    const poly = tables[1].querySelector('tbody tr')!.textContent!.replace(/\s+/g, ' ');
    expect(poly).toContain('10 NO'); // held, as Polymarket says
    expect(poly).toContain('+5 NO elsewhere'); // not from orders here
    expect(poly).toContain('-5 YES'); // unhedged: 5 YES on Kalshi, 10 NO on Polymarket
    expect(tables[0].textContent).toContain('KX-OTHER');
  });
});
