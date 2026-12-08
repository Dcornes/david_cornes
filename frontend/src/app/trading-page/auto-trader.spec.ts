import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { AutoState } from '../predictions-page/paper';
import { adjustedBreakeven, AutoTraderView } from './auto-trader';

describe('adjustedBreakeven', () => {
  it('rounds breakeven out to a whole cent, as the server trades', () => {
    expect(adjustedBreakeven(0.0322)).toBe(0.04);
    expect(adjustedBreakeven(0.0175)).toBe(0.02);
    expect(adjustedBreakeven(0.03)).toBe(0.03); // already whole: stays (not 0.04 from float error)
    expect(adjustedBreakeven(0.07)).toBe(0.07);
    expect(adjustedBreakeven(0)).toBe(0);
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
});
