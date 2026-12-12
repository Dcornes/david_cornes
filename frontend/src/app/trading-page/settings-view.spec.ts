import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { TradingOptions } from '../predictions-page/paper';
import { SettingsView } from './settings-view';

describe('SettingsView', () => {
  const options: TradingOptions = { paper_delay_on: false, paper_delay_ms: 250, cushion_cents: null, cushion_default: 2 };

  function render(o: TradingOptions = options, live = false) {
    const fixture = TestBed.createComponent(SettingsView);
    fixture.componentRef.setInput('options', o);
    fixture.componentRef.setInput('live', live);
    fixture.detectChanges();
    return fixture;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('shows paper latency in paper mode, and the live cushion in live mode with its default when none is set', () => {
    const paper = (render().nativeElement as HTMLElement).textContent ?? '';
    expect(paper).toContain('Paper latency');
    expect(paper).not.toContain('Live cushion');
    const live = (render(options, true).nativeElement as HTMLElement).textContent ?? '';
    expect(live).toContain('Now 2¢ a leg (the default)');
    expect(live).not.toContain('Paper latency');
    expect(live).not.toContain('Now 1.5¢');
    expect((render({ ...options, cushion_cents: 1.5 }, true).nativeElement as HTMLElement).textContent).toContain('Now 1.5¢ a leg.');
  });

  it('saves a change with the other settings as they are', async () => {
    const state = { orders: [], fills: [] };
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, cushion_cents: 3 });
    const emitted: unknown[] = [];
    fixture.componentInstance.changed.subscribe((s) => emitted.push(s));
    const box = (fixture.nativeElement as HTMLElement).querySelector('[aria-labelledby=latency-title] input[role=switch]') as HTMLInputElement;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(fetchMock).toHaveBeenCalledWith('/api/predictions/trading/options', expect.objectContaining({ method: 'PUT' }));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ paper_delay_on: true, paper_delay_ms: 250, cushion_cents: 3, fast_move_cents: null, fast_seconds: 2, max_past_cents: null,
      order_type: 'ioc', rest_edge_cents: 3, worst_hedge_cents: 2, unhedged_cap: 0, rest_markets: 3, min_rest_ms: 2000, settle_stop_seconds: 60, market_hedge: false, market_hedge_cents: null,
      instrument_groups: null, rest_hold_cents: null, hedge_step_cents: 2 });
    expect(emitted).toEqual([state]);
  });

  it('puts a control back if the server refuses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 422, json: () => Promise.resolve({ detail: 'the cushion must be 0 to 10 cents' }) }));
    const fixture = render(options, true);
    const field = (fixture.nativeElement as HTMLElement).querySelector('input[type=number]') as HTMLInputElement;
    field.value = '12';
    field.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    fixture.detectChanges();
    expect(field.value).toBe('');
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('the cushion must be 0 to 10 cents');
  });

  it('shows the risky-price skips in both modes, off while empty, and saves one', async () => {
    const state = { orders: [], fills: [] };
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    vi.stubGlobal('fetch', fetchMock);
    for (const live of [false, true]) {
      const text = (render(options, live).nativeElement as HTMLElement).textContent ?? '';
      expect(text).toContain('Skip risky prices');
      expect(text).toContain('Off: any edge past the threshold is traded.');
    }
    const fixture = render({ ...options, fast_seconds: 2 });
    const fast = (fixture.nativeElement as HTMLElement).querySelector('input[placeholder=off]') as HTMLInputElement;
    fast.value = '3';
    fast.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(expect.objectContaining({ fast_move_cents: 3, fast_seconds: 2, max_past_cents: null }));
    expect((render({ ...options, fast_move_cents: 3, fast_seconds: 2 }).nativeElement as HTMLElement).textContent)
      .toContain('Skips while either price has moved 3¢ or more in the last 2 s.');
  });

  it('switches the auto trader to resting orders and shows their settings and orders', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render(options);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('both legs go at once');
    const rest = el.querySelector('input[value=rest]') as HTMLInputElement;
    rest.checked = true;
    rest.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).order_type).toBe('rest');

    fixture.componentRef.setInput('options', { ...options, order_type: 'rest', rest_edge_cents: 3, worst_hedge_cents: 2, unhedged_cap: 0 });
    fixture.componentRef.setInput('resting', {
      quotes: [{ symbol: 'Vikings win', action: 'buy', price: 0.71, quantity: 1, filled: 0, kalshi_price: 0.75, live: false, state: 'resting', order_id: 'paper-1' }],
      hedging: 0, unhedged: 0, stopped: { 'Pacers win': 'a hedge on Kalshi left 1 unhedged' }, notes: {},
    });
    fixture.detectChanges();
    const text = el.textContent ?? '';
    expect(text).toContain('Edge 3¢ beyond Kalshi’s fee');
    expect(text).toContain('the first unhedged contract stops it');
    expect(text).toContain('buy 1 at 0.71');
    expect(text).toContain('Pacers win: a hedge on Kalshi left 1 unhedged');
  });

  it('turns the market hedge on, with the other settings as they are', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render(options, true);
    const box = (fixture.nativeElement as HTMLElement).querySelector('[aria-labelledby=hedge-title] input[role=switch]') as HTMLInputElement;
    expect(box.checked).toBe(false);
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(expect.objectContaining({ market_hedge: true, paper_delay_on: options.paper_delay_on }));
  });

  it('switches an instrument group off, keeping the others on', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render();
    const boxes = [...(fixture.nativeElement as HTMLElement).querySelectorAll('[aria-labelledby=groups-title] input[type=checkbox]')] as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([true, true, true, true, true, true]); // never set: all
    boxes[3].checked = false; // BTC daily
    boxes[3].dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).instrument_groups).toEqual(['football', 'basketball', 'soccer', 'btc_hourly', 'btc_15m']);
  });

  it('saves the resting hold and says what it costs', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, order_type: 'rest', rest_edge_cents: 3, worst_hedge_cents: 2, rest_hold_cents: 2 });
    const text = (fixture.nativeElement as HTMLElement).textContent ?? '';
    expect(text).toContain('until Kalshi moves more than 2¢');
    expect(text).toContain('at least 1¢ a contract');
    const box = (fixture.nativeElement as HTMLElement).querySelector('input[aria-label^="Hold a resting order"]') as HTMLInputElement;
    box.value = '5';
    box.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).rest_hold_cents).toBe(5);
  });
});
