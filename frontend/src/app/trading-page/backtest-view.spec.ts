import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { BacktestView, FamilyResult, Job, Suggestion } from './backtest-view';

describe('BacktestView', () => {
  const summary = (net: number) => ({ net, fees: 0.1, fills: 4, contracts: 12, unhedged: 0, unhedged_pnl: 0, max_drawdown: 0.2, placed: 300, pulled: 296 });
  const tried = (values: Record<string, number | null>, score: number) =>
    ({ values, train: summary(score), test: summary(score / 2), train_score: score, test_score: score / 2 });
  const football: FamilyResult = {
    units: 6, train_units: 4, test_units: 2, min_fills: 10, current: tried({}, 0.5), best: tried({ rest_edge_cents: 2, fast_move_cents: null }, 1.5), tried: [],
    leagues: {
      'football.nfl': { units: 5, own: true, why: "beat the group's settings on its games held back", best: tried({ rest_edge_cents: 3 }, 2) },
      'football.college': { units: 1, own: false, why: "only 1 recorded (needs 4): uses the group's" },
    },
    findings: [{ feature: 'kalshi_spread_cents', spread: 0.4, buckets: [
      { from: 1, to: 1, fills: 3, net: 0.6, per_fill: 0.2, markout_5s: 0.1, unhedged: 0 },
      { from: 2, to: 5, fills: 3, net: -0.6, per_fill: -0.2, markout_5s: -0.3, unhedged: 3 }] }],
    best_all: summary(1.5), trade_prints: 812,
  };
  const job: Job = { id: 'j1', state: 'done', started: 1_797_200_000, done: 10, total: 10,
    params: { families: ['football'], keys: null, count: 8, fill_model: 'trades', delays: {} }, results: { football } };
  const overview = {
    recordings: [{ id: 1, kind: 'game', kalshi_id: 'KXNFLGAME-26DEC13BUFGB', label: 'Bills at Packers', first: '', last: '', rows: 5000 },
      { id: 2, kind: 'btc', kalshi_id: 'btc_15m', label: null, first: '', last: '', rows: 9000 }],
    space: { rest_edge_cents: [1, 2, 3], fast_move_cents: [null, 3] }, fill_models: ['trades', 'touch', 'through'],
    delays: { place: 0.15, cancel: 0.11, hedge: 0.3 }, min_league_units: 4, families: ['football', 'basketball', 'btc'], jobs: [job],
  };

  function serve() {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      const body = init?.method === 'POST' ? { ...job, id: 'j2', state: 'running', done: 0, total: 10, results: undefined }
        : url.endsWith('/backtest') ? overview : job;
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    });
    vi.stubGlobal('fetch', fetchMock);
    return fetchMock;
  }

  async function render() {
    const fixture = TestBed.createComponent(BacktestView);
    fixture.detectChanges();
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    return fixture;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('shows the last search: current against suggested, held back, the leagues and the findings', async () => {
    serve();
    const el = (await render()).nativeElement as HTMLElement;
    const text = el.textContent ?? '';
    expect(text).toContain('6 recorded (4 searched on, 2 held back) · 812 Polymarket trades recorded');
    expect(text).toContain('Suggested for Football:');
    expect([...el.querySelectorAll('.family > p .pill')].map((p) => p.textContent!.trim())).toEqual(['Edge ¢ 2', 'Fast move ¢ off', 'Edge ¢ 3']);
    expect(text).toContain("only 1 recorded (needs 4): uses the group's");
    expect(el.querySelector('.finding caption')!.textContent).toBe('Kalshi spread ¢');
    expect([...el.querySelectorAll('.guide dt')].map((d) => d.textContent)).toContain('Suggested, held back');
    expect(el.querySelector('.compare thead th[title^="Net $, less half"]')!.textContent).toBe('Score');
    expect(el.querySelector('.compare tbody tr.best th')!.getAttribute('title')).toContain('Current, held back');
  });

  it("starts with the recorded groups ticked and the measured order times, and sends what's set", async () => {
    const fetchMock = serve();
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const boxes = [...el.querySelectorAll<HTMLInputElement>('.setup .row:first-of-type input[type=checkbox]')].map((b) => b.checked);
    expect(boxes).toEqual([true, false, true]); // football and Bitcoin recorded, basketball not
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string)).toEqual({ families: ['football', 'btc'], keys: ['rest_edge_cents', 'fast_move_cents'], count: 60,
      fill_model: 'trades', delays: { place: 0.15, cancel: 0.11, hedge: 0.3 } });
  });

  it("applies the group's suggestion and the leagues that earned their own", async () => {
    serve();
    const fixture = await render();
    const applied: Suggestion[] = [];
    fixture.componentInstance.apply.subscribe((s) => applied.push(s));
    ((fixture.nativeElement as HTMLElement).querySelector('.apply') as HTMLButtonElement).click();
    expect(applied).toEqual([{ football: { rest_edge_cents: 2, fast_move_cents: null }, 'football.nfl': { rest_edge_cents: 3 } }]);
  });

  it('applies one sub group alone: its own suggestion, or the group\'s to it only', async () => {
    serve();
    const fixture = await render();
    const applied: Suggestion[] = [];
    fixture.componentInstance.apply.subscribe((s) => applied.push(s));
    const buttons = [...(fixture.nativeElement as HTMLElement).querySelectorAll('.apply-sub')] as HTMLButtonElement[];
    expect(buttons.map((b) => b.textContent!.trim())).toEqual(['Apply to NFL']); // college: too few recorded, no button
    buttons[0].click();
    expect(applied).toEqual([{ 'football.nfl': { rest_edge_cents: 3 } }]);
  });
});
