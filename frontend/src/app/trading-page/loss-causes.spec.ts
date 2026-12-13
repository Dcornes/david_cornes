import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { PaperFill } from '../predictions-page/paper';
import { causeRows, LossCauses } from './loss-causes';
import { review } from './trade-replay.spec';

const causes = {
  stale_quote: { title: 'Stale quote', why: 'picked off', fix: 'Pull quotes faster.' },
  one_leg: { title: 'One leg only', why: 'no hedge', fix: 'Hedge wider.' },
};

function fill(id: string, net: number, symbol = 'Lions win'): PaperFill {
  return { trade_id: id, symbol, net_pnl: net, at: '2026-12-13T12:00:00-06:00', legs: [] } as unknown as PaperFill;
}

describe('why trades lost', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('adds up losing trades by the cause their books show, the biggest loss first', () => {
    const reviews = [review({ trade_id: 'a' }), review({ trade_id: 'b', cause: 'one_leg' }), review({ trade_id: 'c' }), review({ trade_id: 'd' })];
    const rows = causeRows([fill('a', -0.5, 'A'), fill('b', -2), fill('c', -0.25), fill('d', 0.3), fill('e', -9)], reviews, causes);
    expect(rows.map((r) => [r.title, r.trades, r.lost])).toEqual([['One leg only', 1, -2], ['Stale quote', 2, -0.75]]);
    expect(rows[1].examples[0].symbol).toBe('A');  // its worst first
  });

  it('shows the table, with losers missing books counted apart', async () => {
    vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: true, json: () => Promise.resolve({ reviews: [review({ trade_id: 'a' })], captures: 1, missing: 0, causes }) })));
    const fixture = TestBed.createComponent(LossCauses);
    fixture.componentRef.setInput('fills', [fill('a', -0.5), fill('z', -1)]);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    const text = (fixture.nativeElement as HTMLElement).textContent!;
    expect(text).toContain('Stale quote');
    expect(text).toContain('Pull quotes faster.');
    expect(text).toContain('1 losing trades with saved books, -0.50 lost in all; 1 more lost without saved books');
  });
});
