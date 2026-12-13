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

  /** Press the table's Submit button and wait for the save. */
  async function submit(fixture: ReturnType<typeof render>) {
    fixture.detectChanges();
    ((fixture.nativeElement as HTMLElement).querySelector('button[type=submit]') as HTMLButtonElement).click();
    await fixture.whenStable();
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
    await submit(fixture);
    expect(fetchMock).toHaveBeenCalledWith('/api/predictions/trading/options', expect.objectContaining({ method: 'PUT' }));
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual({ paper_delay_on: true, paper_delay_ms: 250, cushion_cents: 3, fast_move_cents: null, fast_seconds: 2, max_past_cents: null,
      order_type: 'ioc', rest_edge_cents: 3, worst_hedge_cents: 2, unhedged_cap: 0, rest_markets: 3, min_rest_ms: 2000, settle_stop_seconds: 60, market_hedge: false, market_hedge_cents: null,
      instrument_groups: null, rest_hold_cents: null, hedge_step_cents: 2, group_options: {},
      min_bid_cents: null, max_ask_cents: null, skip_mid_from_cents: null, skip_mid_to_cents: null,
      skip_mid2_from_cents: null, skip_mid2_to_cents: null, off_types: {}, quantity: null, edge_cents: null, rest_min_depth: null });
    expect(emitted).toEqual([state]);
  });

  it('puts a control back if the server refuses', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 422, json: () => Promise.resolve({ detail: 'the cushion must be 0 to 10 cents' }) }));
    const fixture = render(options, true);
    const field = (fixture.nativeElement as HTMLElement).querySelector('input[type=number]') as HTMLInputElement;
    field.value = '12';
    field.dispatchEvent(new Event('input'));
    await submit(fixture);
    fixture.detectChanges();
    expect(field.value).toBe('12'); // kept, to fix or discard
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
    const fast = (fixture.nativeElement as HTMLElement).querySelector('#s-fast') as HTMLInputElement;
    fast.value = '3';
    fast.dispatchEvent(new Event('input'));
    await submit(fixture);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(expect.objectContaining({ fast_move_cents: 3, fast_seconds: 2, max_past_cents: null }));
    expect((render({ ...options, fast_move_cents: 3, fast_seconds: 2 }).nativeElement as HTMLElement).textContent)
      .toContain('while either price has moved 3¢ or more in the last 2 s.');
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
    await submit(fixture);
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
    await submit(fixture);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(expect.objectContaining({ market_hedge: true, paper_delay_on: options.paper_delay_on }));
  });

  it('switches an instrument group off, keeping the others on', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render();
    const boxes = [...(fixture.nativeElement as HTMLElement).querySelectorAll('[aria-labelledby=groups-title] input.group-box')] as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([true, true, true, true, true, true, true, true]); // never set: all
    boxes[5].checked = false; // BTC daily
    boxes[5].dispatchEvent(new Event('change'));
    await submit(fixture);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).instrument_groups).toEqual(['football', 'basketball', 'hockey', 'tennis', 'soccer', 'btc_hourly', 'btc_15m']);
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
    box.dispatchEvent(new Event('input'));
    await submit(fixture);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).rest_hold_cents).toBe(5);
  });

  it('saves nothing until Submit, then every change at once; Discard puts them back', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, order_type: 'rest', rest_edge_cents: 3, worst_hedge_cents: 2 });
    const el = fixture.nativeElement as HTMLElement;
    const button = el.querySelector('button[type=submit]') as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    const edge = el.querySelector('#s-edge') as HTMLInputElement;
    const worst = el.querySelector('#s-worst') as HTMLInputElement;
    edge.value = '5';
    edge.dispatchEvent(new Event('input'));
    worst.value = '4';
    worst.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(fetchMock).not.toHaveBeenCalled();
    expect(el.textContent).toContain('2 unsaved changes');
    expect(el.querySelectorAll('tr.changed').length).toBe(2);
    (el.querySelector('.actions button[type=button]') as HTMLButtonElement).click(); // Discard
    fixture.detectChanges();
    expect(edge.value).toBe('3');
    expect(el.textContent).toContain('No unsaved changes.');
    edge.value = '6';
    edge.dispatchEvent(new Event('input'));
    worst.value = '';
    worst.dispatchEvent(new Event('input'));
    await submit(fixture);
    expect(fetchMock).not.toHaveBeenCalled(); // an empty box isn't sent
    fixture.detectChanges();
    expect(el.textContent).toContain('A box is empty');
    worst.value = '4';
    worst.dispatchEvent(new Event('input'));
    await submit(fixture);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body)).toEqual(expect.objectContaining({ rest_edge_cents: 6, worst_hedge_cents: 4, order_type: 'rest' }));
  });

  it("sets a group's own values, shown over the value for all groups, and saves them", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, order_type: 'rest', rest_edge_cents: 8, rest_hold_cents: 3, market_hedge: true,
      group_options: { soccer: { rest_edge_cents: 5 } } });
    const el = fixture.nativeElement as HTMLElement;
    const cell = (label: string) => el.querySelector(`[aria-label="${label}"]`) as HTMLInputElement;
    expect(cell('Edge, Soccer').value).toBe('5');
    expect(cell('Edge, BTC 15m').value).toBe('');
    expect(cell('Edge, BTC 15m').placeholder).toBe('8'); // empty: the value for all groups
    const set = (label: string, value: string) => {
      const box = cell(label);
      box.value = value;
      box.dispatchEvent(new Event(box.tagName === 'SELECT' ? 'change' : 'input'));
    };
    set('Edge, BTC 15m', '12');
    set('Hold until Kalshi moves, BTC 15m', 'off');
    set('Edge, Soccer', ''); // back to the value for all groups
    set('Market hedge, BTC 15m', 'off');
    await submit(fixture);
    expect(JSON.parse(fetchMock.mock.calls[0][1].body).group_options).toEqual({ btc_15m: { rest_edge_cents: 12, rest_hold_cents: null, market_hedge: false } });
  });

  it("switches a group's kinds of market off from the dropdown on its name, and saves the rest as they were", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const market_types: Record<string, [string, string][]> = {
      football: [['winner', 'Game winners'], ['spreads', 'Spreads'], ['KXNFLTD', 'Player TDs']],
      hockey: [['winner', 'Game winners']],
    };
    const fixture = render({ ...options, market_types, off_types: { football: ['spreads'] }, group_options: { football: { rest_edge_cents: 14 } } });
    const el = fixture.nativeElement as HTMLElement;
    const menus = el.querySelectorAll('details.kinds');
    expect(menus.length).toBe(1); // hockey has one kind: no dropdown
    expect(menus[0].querySelector('summary')!.textContent).toContain('2/3');
    const boxes = [...menus[0].querySelectorAll('input[type=checkbox]')] as HTMLInputElement[];
    expect(boxes.map((b) => b.checked)).toEqual([true, false, true]);
    boxes[2].checked = false;
    boxes[2].dispatchEvent(new Event('change'));
    await submit(fixture);
    const sent = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(sent.off_types).toEqual({ football: ['spreads', 'KXNFLTD'] });
    expect(sent.group_options).toEqual({ football: { rest_edge_cents: 14 } });
  });

  it("sets the quantity and edge for all groups and each group's own, and sends them with the rest", async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, quantity: 3, edge_cents: 2 });
    const el = fixture.nativeElement as HTMLElement;
    const qty = el.querySelector('#s-qty') as HTMLInputElement;
    expect(qty.value).toBe('3');
    qty.value = '5';
    qty.dispatchEvent(new Event('input'));
    const football = el.querySelector('input[aria-label="Quantity, Football"]') as HTMLInputElement;
    expect(football.placeholder).toBe('3');
    football.value = '1';
    football.dispatchEvent(new Event('input'));
    const edge = el.querySelector('input[aria-label="Edge, Football"]') as HTMLInputElement;
    edge.value = '4';
    edge.dispatchEvent(new Event('input'));
    await submit(fixture);
    const sent = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(sent.quantity).toBe(5);
    expect(sent.edge_cents).toBe(2);
    expect(sent.group_options).toEqual({ football: { quantity: 1, edge_cents: 4 } });
  });

  it('sets the least Kalshi depth for resting orders, for all groups and a group of its own', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = render({ ...options, order_type: 'rest' });
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('Off: an order only needs its quantity');
    const all = el.querySelector('#s-depth') as HTMLInputElement;
    all.value = '2';
    all.dispatchEvent(new Event('input'));
    const btc = el.querySelector('input[aria-label="Least Kalshi depth, BTC 15m"]') as HTMLInputElement;
    btc.value = 'off';
    btc.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(el.textContent).toContain('less than 2× its quantity');
    await submit(fixture);
    const sent = JSON.parse(fetchMock.mock.calls[0][1].body);
    expect(sent.rest_min_depth).toBe(2);
    expect(sent.group_options).toEqual({ btc_15m: { rest_min_depth: null } });
  });
});
