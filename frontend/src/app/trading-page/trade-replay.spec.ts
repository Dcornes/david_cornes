import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { Replay, TradeReview, TradeReplay } from './trade-replay';

export function review(over: Partial<TradeReview> = {}): TradeReview {
  return {
    trade_id: 't1', symbol: 'Lions win', resting: true, start_ms: -900, end_ms: 2000, arrival_ms: null, fee: 0.02,
    edge: { signal: 0.1, fill: -0.02, arrival: null }, edge_gone_ms: -500, filled_spread: null,
    legs: [
      { platform: 'Kalshi', action: 'buy', asked: 3, filled: 3, book: 0.92, book_size: 40, paid: 0.93, worse: 0.01, limit: 0.86, status: 'filled', message: null },
      { platform: 'Polymarket', action: 'sell', asked: 3, filled: 3, book: null, book_size: null, paid: 0.9, worse: null, limit: null, status: 'filled', message: null },
    ],
    hedge: { platform: 'Kalshi', action: 'buy', at_fill: 0.92, at_fill_size: 40, best: 0.92, best_ms: 0, at_end: 0.93, paid: 0.93, chased: 0.01, limit: 0.86 },
    cause: 'stale_quote', cause_title: 'Stale quote', detail: 'Kalshi moved past the resting quote. The edge was gone from 0.50 s before the fill.',
    fix: 'Pull resting quotes faster when Kalshi moves.', ...over,
  };
}

async function shown(reply: { ok: boolean; status?: number; body: unknown }): Promise<HTMLElement> {
  vi.stubGlobal('fetch', vi.fn(() => Promise.resolve({ ok: reply.ok, status: reply.status ?? 200, json: () => Promise.resolve(reply.body) })));
  const fixture = TestBed.createComponent(TradeReplay);
  fixture.componentRef.setInput('tradeId', 't1');
  fixture.detectChanges();
  await fixture.whenStable();
  await new Promise((r) => setTimeout(r));
  fixture.detectChanges();
  return fixture.nativeElement as HTMLElement;
}

describe('a trade replayed from its saved books', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('draws both books with the moments marked, and says what went wrong and what would have helped', async () => {
    const replay: Replay = {
      capture: { trade_id: 't1', started_at: '', ended_at: '', note: null },
      review: review(),
      series: [
        { t: -900, kb: 0.78, ka: 0.8, pb: 0.7, pa: 0.9 },
        { t: -500, kb: 0.88, ka: 0.91, pb: 0.7, pa: 0.9 },
        { t: 300, kb: 0.9, ka: null, pb: 0.85, pa: 0.95 },
      ],
      events: [{ t: 0, label: 'Polymarket quote filled' }, { t: -500, label: 'Edge gone' }],
    };
    const el = await shown({ ok: true, body: replay });
    expect(el.querySelectorAll('svg.chart path').length).toBe(4);
    const labels = [...el.querySelectorAll('.event-label')].map((e) => e.textContent);
    expect(labels).toEqual(['Edge gone', 'Polymarket quote filled']);
    const text = el.textContent!;
    expect(text).toContain('Stale quote.');
    expect(text).toContain('What would have helped: Pull resting quotes faster');
    expect(text).toContain('500 ms before the fill');
    expect(text).toContain('ask 92.0¢ × 40 as the quote filled');
    expect(text).toContain('+1.0¢ worse');
  });

  it("says when a trade's books weren't saved", async () => {
    const el = await shown({ ok: false, status: 404, body: { detail: 'No books saved for this trade' } });
    expect(el.textContent).toContain('No books saved for this trade');
  });
});
