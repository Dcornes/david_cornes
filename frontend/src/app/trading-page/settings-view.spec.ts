import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { TradingOptions } from '../predictions-page/paper';
import { SettingsView } from './settings-view';

describe('SettingsView', () => {
  const options: TradingOptions = {
    paper_delay_on: false, paper_delay_ms: 250, cushion_cents: null, cushion_default: 2,
    subgroups: { football: [['football.nfl', 'NFL'], ['football.college', 'College']], soccer: [['soccer.epl', 'Premier League']] },
    market_types: { football: [['winner', 'Winner'], ['spreads', 'Spreads']] },
  };

  function render(o: TradingOptions = options, live = false) {
    const fixture = TestBed.createComponent(SettingsView);
    fixture.componentRef.setInput('options', o);
    fixture.componentRef.setInput('live', live);
    fixture.detectChanges();
    return fixture;
  }

  /** Press the Submit button and wait for the save. */
  async function submit(fixture: ReturnType<typeof render>) {
    fixture.detectChanges();
    ((fixture.nativeElement as HTMLElement).querySelector('button[type=submit]') as HTMLButtonElement).click();
    await fixture.whenStable();
  }

  function saving() {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve({ orders: [], fills: [] }) });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  const sent = (fetchMock: ReturnType<typeof vi.fn>) => JSON.parse(fetchMock.mock.calls[0][1].body);

  /** Type into a grid box, by its label ("Quantity, all groups", "Edge, Football · NFL"). */
  function type(fixture: ReturnType<typeof render>, label: string, value: string) {
    const box = (fixture.nativeElement as HTMLElement).querySelector(`[aria-label="${label}"]`) as HTMLInputElement;
    expect(box, label).toBeTruthy();
    box.value = value;
    box.dispatchEvent(new Event('input'));
    box.dispatchEvent(new Event('change'));
    fixture.detectChanges();
    return box;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('shows paper latency in paper mode, and the live cushion in live mode with its default when none is set', () => {
    const paper = (render().nativeElement as HTMLElement).textContent ?? '';
    expect(paper).toContain('Paper latency');
    expect(paper).not.toContain('Live cushion');
    const live = (render(options, true).nativeElement as HTMLElement).textContent ?? '';
    expect(live).toContain('Now 2¢ a leg (the default)');
    expect(live).not.toContain('Paper latency');
    expect((render({ ...options, cushion_cents: 1.5 }, true).nativeElement as HTMLElement).textContent).toContain('Now 1.5¢ a leg;');
  });

  it('lists each group as a grey row with its leagues under it, and Bitcoin with its three kinds', () => {
    const el = render().nativeElement as HTMLElement;
    const rows = [...el.querySelectorAll('table.grid tbody tr')].map((r) => `${r.className.trim()}:${(r.querySelector('th summary') ?? r.querySelector('th'))!.textContent!.replace(/(Collapse|Expand) all/, '').trim()}`);
    expect(rows).toEqual(['all:All groups', 'family:Football', 'sub:NFL', 'sub:College', 'family:Basketball', 'family:Hockey', 'family:Tennis',
      'family:Soccer', 'sub:Premier League', 'family:BTC', 'sub:Daily (5PM ET)', 'sub:Hourly', 'sub:15 minute']);
  });

  it("folds a group's leagues away, remembering it on this computer", () => {
    localStorage.removeItem('settings-folded-groups');
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    const names = () => [...el.querySelectorAll('table.grid tr.sub th')].map((th) => th.textContent!.trim());
    (el.querySelector('[aria-label="Hide Football’s leagues"]') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(names()).toEqual(['Premier League', 'Daily (5PM ET)', 'Hourly', '15 minute']);
    expect(el.querySelector('[aria-label="Show Football’s leagues"]')!.getAttribute('aria-expanded')).toBe('false');
    const again = render().nativeElement as HTMLElement;
    expect(again.querySelector('[aria-label="Show Football’s leagues"]')).toBeTruthy();
    localStorage.removeItem('settings-folded-groups');
  });

  it("sets resting orders' dynamic settings per group, and the day loss limit for all", async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, order_type: 'rest' });
    const el = fixture.nativeElement as HTMLElement;
    const sections = [...el.querySelectorAll('table.grid thead tr.sections th.sec')].map((th) => th.textContent!.trim());
    expect(sections).toEqual(expect.arrayContaining(['In play', 'Edge grows with', 'Size and book', 'After fills']));
    const box = (label: string) => el.querySelector(`[aria-label="${label}"]`) as HTMLInputElement;
    box('Cooldown after a fill, Football').value = '30';
    box('Cooldown after a fill, Football').dispatchEvent(new Event('input'));
    box('Quantity, Football · NFL').value = '1';
    box('Quantity, Football · NFL').dispatchEvent(new Event('input'));
    box('In-play quantity, Basketball').value = '0';
    box('In-play quantity, Basketball').dispatchEvent(new Event('input'));
    const day = el.querySelector('#s-day-loss') as HTMLInputElement;
    day.value = '25';
    day.dispatchEvent(new Event('input'));
    await submit(fixture);
    const body = sent(fetchMock);
    expect(body.day_loss_limit).toBe(25);
    expect(body.group_options).toEqual({ football: { fill_cooldown_seconds: 30 }, 'football.nfl': { quantity: 1 }, basketball: { inplay_quantity: 0 } });
  });

  it('collapses every group\'s leagues at once, and expands them again', () => {
    localStorage.removeItem('settings-folded-groups');
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    const subs = () => el.querySelectorAll('table.grid tr.sub').length;
    const button = () => el.querySelector('.fold-all') as HTMLButtonElement;
    expect(button().textContent!.trim()).toBe('Collapse all');
    button().click();
    fixture.detectChanges();
    expect(subs()).toBe(0);
    expect(button().textContent!.trim()).toBe('Expand all');
    expect(JSON.parse(localStorage.getItem('settings-folded-groups')!)).toEqual(['football', 'soccer', 'btc']);
    button().click();
    fixture.detectChanges();
    expect(subs()).toBe(6); // NFL, College, Premier League and Bitcoin's three
    localStorage.removeItem('settings-folded-groups');
  });

  it('saves a change with the other settings as they are', async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, cushion_cents: 3 });
    const emitted: unknown[] = [];
    fixture.componentInstance.changed.subscribe((s) => emitted.push(s));
    const box = (fixture.nativeElement as HTMLElement).querySelector('table.general input[role=switch]') as HTMLInputElement;
    box.checked = true;
    box.dispatchEvent(new Event('change'));
    await submit(fixture);
    expect(fetchMock).toHaveBeenCalledWith('/api/predictions/trading/options', expect.objectContaining({ method: 'PUT' }));
    expect(sent(fetchMock)).toEqual({ paper_delay_on: true, paper_delay_ms: 250, cushion_cents: 3, fast_move_cents: null, fast_seconds: 2, max_past_cents: null,
      order_type: 'ioc', rest_edge_cents: 3, worst_hedge_cents: 2, unhedged_cap: 0, rest_markets: 3, min_rest_ms: 2000, settle_stop_seconds: 60, market_hedge: false, market_hedge_cents: null,
      instrument_groups: null, rest_hold_cents: null, hedge_step_cents: 2, group_options: {},
      min_bid_cents: null, max_ask_cents: null, skip_mid_from_cents: null, skip_mid_to_cents: null,
      skip_mid2_from_cents: null, skip_mid2_to_cents: null, off_types: {}, quantity: null, edge_cents: null, rest_min_depth: null, fast_pause_seconds: 0,
      off_subgroups: [], inplay_edge_cents: null, inplay_quantity: null, edge_per_move: null, edge_per_spread: null, late_edge_cents: null,
      late_seconds: null, depth_share: null, max_imbalance: null, fill_cooldown_seconds: null, market_loss_limit: null, day_loss_limit: null, min_fill_contracts: null });
    expect(emitted).toEqual([{ orders: [], fills: [] }]);
  });

  it('shows the error if the server refuses, keeping the change', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: false, status: 422, json: () => Promise.resolve({ detail: 'the cushion must be 0 to 10 cents' }) }));
    const fixture = render(options, true);
    const field = (fixture.nativeElement as HTMLElement).querySelector('#s-cushion') as HTMLInputElement;
    field.value = '9'; // within the box's limit (the browser won't submit past it): the server refuses it here
    field.dispatchEvent(new Event('input'));
    await submit(fixture);
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    expect(field.value).toBe('9'); // kept, to fix or discard
    expect((fixture.nativeElement as HTMLElement).textContent).toContain('the cushion must be 0 to 10 cents');
  });

  it('sets the value for all groups, and "off" switches a setting off', async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, fast_move_cents: 4 });
    type(fixture, 'Quantity, all groups', '3');
    type(fixture, 'Fast market move, all groups', 'off');
    type(fixture, 'Pause, all groups', '30');
    await submit(fixture);
    const body = sent(fetchMock);
    expect([body.quantity, body.fast_move_cents, body.fast_pause_seconds]).toEqual([3, null, 30]);
  });

  it('keeps what is typed in a box with a number in it, letter by letter, until it reads "off"', async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, order_type: 'rest', max_imbalance: 5, group_options: { btc: { max_imbalance: 8 } } });
    for (const label of ['Most book lean, BTC', 'Most book lean, all groups']) {
      for (const text of ['', 'o', 'of', 'off']) {
        expect(type(fixture, label, text).value, `${label}: ${text}`).toBe(text);
      }
    }
    await submit(fixture);
    const body = sent(fetchMock);
    expect(body.max_imbalance).toBeNull();
    expect(body.group_options.btc).toEqual({ max_imbalance: null });
  });

  it('shows the value again once a change is discarded', () => {
    const fixture = render({ ...options, order_type: 'rest', group_options: { btc: { max_imbalance: 8 } } });
    const box = type(fixture, 'Most book lean, BTC', 'o');
    [...(fixture.nativeElement as HTMLElement).querySelectorAll('button')].find((b) => b.textContent === 'Discard changes')!.click();
    fixture.detectChanges();
    expect(box.value).toBe('8');
  });

  it("sets a group's and a league's own values, each shown over the row above, and saves them", async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, quantity: 1, group_options: { football: { quantity: 2 } } });
    const nfl = type(fixture, 'Quantity, Football · NFL', '');
    expect(nfl.placeholder).toBe('2'); // the football row's
    expect(((fixture.nativeElement as HTMLElement).querySelector('[aria-label="Quantity, Basketball"]') as HTMLInputElement).placeholder).toBe('1');
    type(fixture, 'Quantity, Football · NFL', '5');
    type(fixture, 'Fast market move, Soccer · Premier League', 'off');
    type(fixture, 'Quantity, BTC', '4');
    expect(((fixture.nativeElement as HTMLElement).querySelector('[aria-label="Quantity, BTC · 15 minute"]') as HTMLInputElement).placeholder).toBe('4');
    await submit(fixture);
    expect(sent(fetchMock).group_options).toEqual({ football: { quantity: 2 }, 'football.nfl': { quantity: 5 }, 'soccer.epl': { fast_move_cents: null }, btc: { quantity: 4 } });
  });

  it("puts a backtest's suggestion in the grid unsaved, once", async () => {
    const fetchMock = saving();
    // college football's own fast move would hide the group's suggested one: cleared; its own edge stays
    const fixture = render({ ...options, group_options: { 'football.college': { fast_move_cents: 4, rest_edge_cents: 2 } } });
    let used = 0;
    fixture.componentInstance.suggestionUsed.subscribe(() => used++);
    fixture.componentRef.setInput('suggestion', { at: 1, values: { football: { quantity: 4, fast_move_cents: null }, 'football.nfl': { quantity: 6 } } });
    fixture.detectChanges();
    expect(used).toBe(1);
    const el = fixture.nativeElement as HTMLElement;
    expect((el.querySelector('[aria-label="Quantity, Football · NFL"]') as HTMLInputElement).value).toBe('6');
    expect(el.textContent).toContain('unsaved change');
    expect(fetchMock).not.toHaveBeenCalled();
    await submit(fixture);
    expect(sent(fetchMock).group_options).toEqual({ football: { quantity: 4, fast_move_cents: null }, 'football.nfl': { quantity: 6 },
      'football.college': { rest_edge_cents: 2 } });
  });

  it('switches a group, a league and one of Bitcoin\'s kinds off, keeping the rest on', async () => {
    const fetchMock = saving();
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    const click = (label: string) => {
      (el.querySelector(`[aria-label="${label}"]`) as HTMLInputElement).click();
      fixture.detectChanges();
    };
    click('Trade Hockey');
    click('Trade Football · College');
    click('Trade BTC · Hourly');
    expect((el.querySelector('[aria-label="Trade BTC"]') as HTMLInputElement).indeterminate).toBe(true);
    await submit(fixture);
    const body = sent(fetchMock);
    expect(body.instrument_groups).toEqual(['football', 'basketball', 'tennis', 'soccer', 'btc_daily', 'btc_15m']);
    expect(body.off_subgroups).toEqual(['football.college']);
  });

  it('shows the resting-order columns with resting orders, and the resting orders themselves', async () => {
    const fetchMock = saving();
    const fixture = render(options);
    const el = fixture.nativeElement as HTMLElement;
    expect(el.textContent).toContain('both legs go at once');
    expect(el.querySelector('[aria-label="Worst hedge, all groups"]')).toBeNull();
    const rest = el.querySelector('input[value=rest]') as HTMLInputElement;
    rest.checked = true;
    rest.dispatchEvent(new Event('change'));
    await submit(fixture);
    expect(sent(fetchMock).order_type).toBe('rest');

    fixture.componentRef.setInput('options', { ...options, order_type: 'rest', rest_edge_cents: 3, worst_hedge_cents: 2, unhedged_cap: 0 });
    fixture.componentRef.setInput('resting', {
      quotes: [{ symbol: 'Vikings win', action: 'buy', price: 0.71, quantity: 1, filled: 0, kalshi_price: 0.75, live: false, state: 'resting', order_id: 'paper-1' }],
      hedging: 0, unhedged: 0, stopped: { 'Pacers win': 'a hedge on Kalshi left 1 unhedged' }, notes: {},
    });
    fixture.detectChanges();
    const text = el.textContent ?? '';
    expect(el.querySelector('[aria-label="Worst hedge, all groups"]')).toBeTruthy();
    expect(text).toContain('The first unhedged contract stops the auto trader.');
    expect(text).toContain('buy 1 at 0.71');
    expect(text).toContain('Pacers win: a hedge on Kalshi left 1 unhedged');
  });

  it('turns the market hedge on for one group', async () => {
    const fetchMock = saving();
    const fixture = render();
    const select = (fixture.nativeElement as HTMLElement).querySelector('[aria-label="Market hedge, Football"]') as HTMLSelectElement;
    select.value = 'on';
    select.dispatchEvent(new Event('change'));
    await submit(fixture);
    expect(sent(fetchMock).group_options).toEqual({ football: { market_hedge: true } });
  });

  it("switches a group's kinds of market off from the dropdown on its name", async () => {
    const fetchMock = saving();
    const fixture = render();
    const el = fixture.nativeElement as HTMLElement;
    const boxes = el.querySelectorAll<HTMLInputElement>('.kinds-menu input');
    boxes[1].checked = false;
    boxes[1].dispatchEvent(new Event('change'));
    await submit(fixture);
    expect(sent(fetchMock).off_types).toEqual({ football: ['spreads'] });
  });

  it('saves nothing until Submit, then every change at once; Discard puts them back', async () => {
    const fetchMock = saving();
    const fixture = render({ ...options, fast_seconds: 2 });
    const el = fixture.nativeElement as HTMLElement;
    type(fixture, 'Quantity, all groups', '2');
    type(fixture, 'Quantity, Football', '4');
    expect(fetchMock).not.toHaveBeenCalled();
    expect(el.textContent).toContain('2 unsaved changes');
    (el.querySelector('.actions button[type=button]') as HTMLButtonElement).click();
    fixture.detectChanges();
    expect(el.textContent).toContain('No unsaved changes.');
    type(fixture, 'Window, all groups', '');
    await submit(fixture);
    expect(fetchMock).not.toHaveBeenCalled(); // the fast-market window can't be empty
    fixture.detectChanges();
    expect(el.textContent).toContain('A box is empty');
  });
});
