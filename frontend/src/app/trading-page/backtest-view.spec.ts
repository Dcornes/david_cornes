import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { BacktestView, CheckResult, estimateLeft, FamilyResult, Job, Suggestion, verdictOf } from './backtest-view';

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
    delays: { place: 0.15, cancel: 0.11, hedge: 0.3 }, min_league_units: 4, max_workers: 8, families: ['football', 'basketball', 'btc'], jobs: [job],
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
    for (let i = 0; i < 3; i++) { // the list of searches, then each card's search
      fixture.detectChanges();
      await fixture.whenStable();
      await new Promise((r) => setTimeout(r));
    }
    fixture.detectChanges();
    return fixture;
  }

  afterEach(() => vi.unstubAllGlobals());

  it('shows the last search: current against suggested, held back, the leagues and the findings', async () => {
    serve();
    const el = (await render()).nativeElement as HTMLElement;
    const text = el.textContent ?? '';
    expect(text).toContain('6 recorded (4 searched on, 2 held back) · 812 Polymarket trades recorded');
    // the changes as a table: a column per market, each cell what that market would be set to
    const plan = el.querySelector('.family table.plan')!;
    expect([...plan.querySelectorAll('thead th')].map((t) => t.textContent!.trim())).toEqual(['Setting', 'All Football', 'NFL', 'College']);
    const cells = (row: number) => [...plan.querySelectorAll('tbody tr')[row].children].map((c) => c.textContent!.trim());
    expect(cells(0)).toEqual(['Edge ¢', '2', '3', '2']);
    expect(cells(1)).toEqual(['Fast move ¢', 'off', 'off', 'off']);
    expect(plan.querySelectorAll('tbody tr')[0].children[2].className).toContain('own'); // NFL's own
    expect(plan.querySelectorAll('tbody tr')[0].children[3].className).toContain('inherited'); // college takes the group's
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
    const boxes = [...el.querySelector('.setup .row')!.querySelectorAll<HTMLInputElement>('input[type=checkbox]')].map((b) => b.checked);
    expect(boxes).toEqual([true, false, true]); // football and Bitcoin recorded, basketball not
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string)).toEqual({ families: ['football', 'btc'], keys: ['rest_edge_cents', 'fast_move_cents'], count: 60,
      fill_model: 'trades', range: 'normal', delays: { place: 0.15, cancel: 0.11, hedge: 0.3 }, workers: null, skip_in_progress: true, note: '' }); // null: the most
  });

  it('runs a search on the workers picked, and remembers them', async () => {
    localStorage.removeItem('backtest-workers');
    const fetchMock = serve();
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const box = [...el.querySelectorAll<HTMLInputElement>('.setup input[type=number]')].find((b) => b.closest('label')!.textContent!.includes('Workers'))!;
    expect(box.value).toBe('8');
    box.value = '1';
    box.dispatchEvent(new Event('change'));
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string).workers).toBe(1);
    expect(localStorage.getItem('backtest-workers')).toBe('1');
    localStorage.removeItem('backtest-workers');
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
    expect(buttons.map((b) => b.textContent!.trim())).toEqual(['Apply to NFL only', 'Apply to College only']);
    buttons[0].click(); // its column: its own edge, the group's fast move
    buttons[1].click(); // college: the group's
    expect(applied).toEqual([{ 'football.nfl': { rest_edge_cents: 3, fast_move_cents: null } }, { 'football.college': { rest_edge_cents: 2, fast_move_cents: null } }]);
    ((fixture.nativeElement as HTMLElement).querySelector('.apply-group') as HTMLButtonElement).click();
    expect(applied[2]).toEqual({ football: { rest_edge_cents: 2, fast_move_cents: null } }); // the group alone
  });

  it('starts a mega search with the ticked settings by section, and shows its stages', async () => {
    const fetchMock = serve();
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    (el.querySelector('.mega') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = JSON.parse(fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')![1]!.body as string);
    expect(post.mega.passes).toBe(2);
    expect(post.range).toBe('normal');
    expect(post.mega.sections.flatMap((sec: { keys: string[] }) => sec.keys).sort()).toEqual(['fast_move_cents', 'rest_edge_cents']);
    expect(post.mega.sections.every((sec: { name: string }) => typeof sec.name === 'string' && sec.name)).toBe(true);

    const check = { units: 6, summary: { ...summary(1.5), score: 1.4 },
      stress: [{ name: 'yours', summary: { ...summary(0.5), score: 0.4 } }, { name: 'checked', summary: { ...summary(1.5), score: 1.4 } },
        { name: 'slow_2', summary: { ...summary(-0.2), score: -0.3 } }],
      markets: [{ key: 'u1', label: 'Bills at Packers', sub: 'football.nfl', start: 0, seen: false, net: 1.5, fills: 4, unhedged: 0, yours: 0.5 }],
      steps: [{ key: 'rest_edge_cents', value: 2, below: { value: 1.5, net: 1, fills: 5, score: 1 }, above: { value: 3, net: 1.2, fills: 3, score: 1.2 }, verdict: 'steady' }],
      checks: [{ name: 'Fills', ok: false, text: '4 fills' }, { name: 'Orders 2x slower', ok: false, text: '-$0.20' },
        { name: 'Settled', ok: true, text: 'Pass 2 changed nothing' }],
      unseen: { units: 1, summary: null, yours: null } };
    const mega = { ...job, id: 'm1', results: { football: { ...football, check } }, params: { ...job.params, mega: { sections: post.mega.sections, passes: 2 } },
      mega: { searched_units: 5, kept_units: 1, passes: 2, stages: [
        { n: 1, name: 'Edge', pass: 1, keys: ['rest_edge_cents'], groups: { football: { before: 1, after: 3, fills: 20, tried: { rest_edge_cents: 2 },
          kept: { football: { rest_edge_cents: 2 }, 'football.nfl': { rest_edge_cents: 3 } } } } },
        { n: 2, name: 'All sections, near what it has', pass: null, keys: ['rest_edge_cents'], groups: { football: { before: 3, after: 3.1, fills: 20, tried: {}, kept: {} } } },
      ] } } as Job;
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/backtest') ? { ...overview, jobs: [mega] } : mega) })));
    const shown = (await render()).nativeElement as HTMLElement;
    const rows = [...shown.querySelectorAll('.family table.stages tbody tr')].map((r) => [...r.children].map((c) => c.textContent!.trim()));
    expect(rows).toEqual([['1', '1', 'Edge', '1.00', '3.00', 'All Football: Edge ¢ 2; NFL: Edge ¢ 3'],
      ['2', 'last', 'All sections, near what it has', '3.00', '3.10', 'nothing']]);
    expect(shown.querySelector('.runs-table')!.textContent).toContain('Football (mega)');
    const robust = shown.querySelector('.family .mega-check')!;
    expect(robust.querySelector('summary')!.textContent).toContain('1 of 3 checks passed');
    expect([...robust.querySelectorAll('.checks li strong')].map((x) => x.textContent)).toEqual(['Fills', 'Orders 2x slower', 'Settled']);
    expect(robust.querySelector('.steps td:last-child')!.textContent!.trim()).toBe('steady');
  });

  it('lists the settings that made money on too few fills to suggest, with their fills, and applies one', async () => {
    const rare = { ...football, rare: [
      { values: { rest_edge_cents: 20 }, summary: { ...summary(0.9), fills: 1 }, ran_on: 6, of: 6, trades: [
        { at: 1_797_200_000, recording: 'Bills at Packers', market: 'Bills win', action: 'buy', price: 0.41, quantity: 3, hedged: 3,
          hedge_price: 0.62, fee: 0.05, net: 0.9 }] },
      { values: { rest_edge_cents: 15 }, summary: { ...summary(0.2), fills: 2 }, ran_on: 2, of: 6 },
    ] };
    const withRare = { ...job, results: { football: rare } };
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/backtest') ? { ...overview, jobs: [withRare] } : withRare) })));
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.rare summary')!.textContent).toContain('2 settings made money on fewer than 10 fills');
    const rows = [...el.querySelectorAll('.rare-list > tbody > tr:not(.fills-row)')].map((r) => [...r.children].slice(0, 5).map((c) => c.textContent!.trim()));
    expect(rows).toEqual([['Edge ¢ 20', '1', '0.90', '0', '6 of 6'], ['Edge ¢ 15', '2', '0.20', '0', '2 of 6']]);
    const fill = [...el.querySelectorAll('.fills tbody td')].map((c) => c.textContent!.trim());
    expect(fill.slice(1)).toEqual(['Bills at Packers', 'Bills win', 'buy 3 at 41¢', '3 at 62¢', '0.05', '0.90']);
    const applied: Suggestion[] = [];
    fixture.componentInstance.apply.subscribe((x) => applied.push(x));
    (el.querySelector('.apply-rare') as HTMLButtonElement).click();
    expect(applied).toEqual([{ football: { rest_edge_cents: 20 } }]);
  });

  it('estimates the time left at the pace so far', () => {
    expect(estimateLeft(0, 1000, 100, 110)).toBe('working out the time left…');
    expect(estimateLeft(5, 1000, 100, 110)).toBe('working out the time left…'); // under 1% and 20 s: too soon
    expect(estimateLeft(100, 1000, 100, 160)).toBe('about 9 min left'); // 60 s for 100: 540 s for 900
    expect(estimateLeft(100, 10000, 100, 160)).toBe('about 1 h 39 min left');
    expect(estimateLeft(990, 1000, 100, 160)).toBe('under a minute left');
  });

  it('lists the searches run with their results in brief, and removes one after a confirm', async () => {
    const older: Job = { ...job, id: 'j0', started: 1_797_100_000, finished: 1_797_100_600, params: { ...job.params, count: 20 },
      groups: { football: { current_net: -1.1, best_net: 0.4, best_fills: 16, changes: 2 } } };
    const listed = { ...overview, jobs: [{ ...job, groups: { football: { current_net: 0.5, best_net: 1.5, best_fills: 4, changes: 2 } } }, older] };
    const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/remove') ? { removed: 'j0' } : url.endsWith('/backtest') ? listed : url.endsWith('/j0') ? { ...older, results: { football } } : job) }));
    vi.stubGlobal('fetch', fetchMock);
    vi.stubGlobal('confirm', vi.fn(() => true));
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const rows = [...el.querySelectorAll('.runs-table tbody tr')];
    expect(rows.length).toBe(2);
    expect(rows[1].textContent).toContain('10 min');
    expect(rows[1].querySelector('.heads')!.textContent!.replace(/\s+/g, ' ').trim()).toBe('Football: −$1.10 → $0.40 (16 fills)');
    // the card shows the newest search; its dropdown picks the other
    const select = el.querySelector('.family select') as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(['j1', 'j0']);
    select.value = 'j0';
    select.dispatchEvent(new Event('change'));
    for (let i = 0; i < 3; i++) { fixture.detectChanges(); await fixture.whenStable(); await new Promise((r) => setTimeout(r)); }
    expect(fetchMock.mock.calls.some(([url]) => (url as string).endsWith('/backtest/j0'))).toBe(true);
    (rows[1].querySelector('.remove') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(confirm).toHaveBeenCalled();
    expect(fetchMock.mock.calls.some(([url, init]) => (url as string).endsWith('/backtest/j0/remove') && init?.method === 'POST')).toBe(true);
  });

  it('sums a group up: keep yours, a thin or losing suggestion, or one worth applying', () => {
    const s = (net: number, fills: number) => ({ net, fees: 0, fills, contracts: fills, unhedged: 0, unhedged_pnl: 0, max_drawdown: 0, placed: 0, pulled: 0 });
    const t = (values: Record<string, number | null>, net: number, fills: number, testNet: number, testScore: number) =>
      ({ values, train: s(net, fills), test: s(testNet, fills), train_score: net, test_score: testScore });
    const base = { ...football, current: t({}, -1, 4, -0.5, -0.5) };
    expect(verdictOf({ ...base, best: t({}, -1, 4, -0.5, -0.5) }).text).toMatch(/^Keep your settings/);
    const losing = verdictOf({ ...base, best: t({ rest_edge_cents: 1 }, -0.32, 16, -0.1, -0.1) });
    expect(losing.good).toBe(false);
    expect(losing.text).toContain("still loses money where searched (−$0.32): I wouldn't apply it yet");
    expect(losing.text).toContain('Only 16 fills');
    const good = verdictOf({ ...base, best: t({ rest_edge_cents: 1 }, 3.2, 60, 1.1, 1.1) });
    expect(good).toEqual({ good: true, text: 'The suggestion scored $1.60 better than yours on the newest recordings, held back. It makes money on both the older and the newest recordings: worth applying, then watching.' });
  });

  it('gives each sub group a card of its own', async () => {
    const btc: FamilyResult = { ...football, leagues: {
      btc_15m: { ...tried({}, 0), units: 600, train_units: 420, test_units: 180, min_fills: 10, tried: [], own: false,
        why: "the group's did as well on its units held back", current: tried({}, 0.2), best: tried({ rest_edge_cents: 3 }, 0.9) },
      btc_hourly: { units: 600, train_units: 420, test_units: 180, min_fills: 10, tried: [], own: true,
        why: "beat the group's settings on its units held back", current: tried({}, -1), best: tried({ rest_edge_cents: 1 }, 2) },
    } };
    const withBtc = { ...job, results: { btc }, params: { ...job.params, families: ['btc'] } };
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/backtest') ? { ...overview, jobs: [withBtc] } : withBtc) })));
    const el = (await render()).nativeElement as HTMLElement;
    const markets = [...el.querySelectorAll('.family table.results tbody.market')];
    expect(markets.map((m) => m.querySelector('.market-name')!.textContent!.trim())).toEqual(['All BTC', 'BTC 15 minute', 'BTC hourly']);
    expect([...markets[1].querySelectorAll('th.name')].map((t) => t.textContent)).toEqual(['Your settings', 'Its own best (not suggested)']);
    expect([...markets[2].querySelectorAll('th.name')].map((t) => t.textContent)).toEqual(['Your settings', 'Its suggestion']);
    expect(el.querySelector('.verdicts [data-market=btc_15m]')!.textContent).toContain("BTC 15 minute: Follows BTC's settings: the group's did as well");
    const heads = [...el.querySelectorAll('.family table.plan thead th')].map((t) => t.textContent!.trim());
    expect(heads).toEqual(['Setting', 'All BTC', 'BTC 15 minute', 'BTC hourly']);
    expect([...el.querySelectorAll('.apply-sub')].map((b) => b.textContent!.trim())).toEqual(['Apply to BTC 15 minute only', 'Apply to BTC hourly only']);
    expect(el.querySelectorAll('.robust-sub').length).toBe(1); // only BTC hourly has its own to check
  });

  it("searches one of Bitcoin's groups alone, not with all of BTC, and applies its suggestion to it alone", async () => {
    const fetchMock = vi.fn((url: string, init?: RequestInit) => {
      const ov = { ...overview, families: ['football', 'btc', 'btc_15m', 'btc_hourly'] };
      const body = init?.method === 'POST' ? { ...job, id: 'j2', state: 'running' } : url.endsWith('/backtest') ? ov : job;
      return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve(body) });
    });
    vi.stubGlobal('fetch', fetchMock);
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const boxes = () => Object.fromEntries([...el.querySelector('.setup .row')!.querySelectorAll('label')]
      .map((l) => [l.textContent!.trim().split(' (')[0], l.querySelector('input')!]));
    expect(Object.keys(boxes())).toEqual(['Football', 'BTC', 'BTC 15 minute', 'BTC hourly']);
    expect(boxes()['BTC'].checked).toBe(true);
    expect(boxes()['BTC 15 minute'].checked).toBe(false); // not picked at first: all of BTC is
    expect(el.querySelector('.setup .row')!.textContent).toContain('BTC 15 minute (1)');
    boxes()['BTC 15 minute'].click();
    fixture.detectChanges();
    expect(boxes()['BTC'].checked).toBe(false); // the two don't go together
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST')!;
    expect(JSON.parse(post[1]!.body as string).families).toEqual(['football', 'btc_15m']);

    const alone = { ...job, params: { ...job.params, families: ['btc_15m'] }, results: { btc_15m: { ...football, leagues: {} } } };
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/backtest') ? { ...overview, jobs: [alone] } : alone) })));
    const shown = await render();
    const applied: unknown[] = [];
    shown.componentInstance.apply.subscribe((x) => applied.push(x));
    const card = shown.nativeElement as HTMLElement;
    expect(card.querySelector('.family h3')!.textContent).toBe('BTC 15 minute');
    const button = card.querySelector('.apply-group') as HTMLButtonElement;
    expect(button.textContent!.trim()).toBe('Apply to BTC 15 minute');
    button.click();
    expect(applied).toEqual([{ btc_15m: football.best.values }]);
  });

  it('shows each search going: one running, one queued for its workers, and queues the next', async () => {
    const run: Job = { ...job, id: 'r1', state: 'running', done: 30, total: 100, running_at: Date.now() / 1000 - 60, results: undefined,
      params: { ...job.params, families: ['btc'], workers: 6 } };
    const wait: Job = { ...job, id: 'q1', state: 'queued', done: 0, total: 0, results: undefined, params: { ...job.params, workers: 4 } };
    vi.stubGlobal('fetch', vi.fn((url: string) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/backtest') ? { ...overview, jobs: [wait, run, job] } : job) })));
    const el = (await render()).nativeElement as HTMLElement;
    const lines = [...el.querySelectorAll('.progress')].map((p) => p.textContent!.replace(/\s+/g, ' ').trim());
    expect(lines[0]).toContain('BTC · Searching · 30 of 100 runs');
    expect(lines[1]).toBe('Football · Waiting for 4 workers (next)');
    expect(el.querySelector('.start')!.textContent!.trim()).toBe('Queue search'); // one waits already
    expect(el.querySelector('.runs-table tbody tr')!.textContent).toContain('queued, next');
    expect([...el.querySelectorAll('.runs-table tbody tr')][0].querySelector('.actions button')!.textContent!.trim()).toBe('Cancel');
  });

  it('sets the total workers all searches use at once on the server', async () => {
    const fetchMock = vi.fn((url: string, _init?: RequestInit) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/workers') ? { total_workers: 4 } : url.endsWith('/backtest') ? { ...overview, total_workers: 6 } : job) }));
    vi.stubGlobal('fetch', fetchMock);
    const fixture = await render();
    const box = (fixture.nativeElement as HTMLElement).querySelector('.total-workers') as HTMLInputElement;
    expect(box.value).toBe('6');
    box.value = '4';
    box.dispatchEvent(new Event('change'));
    await fixture.whenStable();
    const call = fetchMock.mock.calls.find(([url]) => (url as string).endsWith('/backtest/workers'));
    expect(JSON.parse(call![1]!.body as string)).toEqual({ total: 4 });
  });

  it('groups the settings searched by the Settings tab\'s sections, a box each to search them all or none', async () => {
    const wide = { ...overview, space: { rest_edge_cents: [1, 2], worst_hedge_cents: [0, 1], fast_move_cents: [null, 3] } };
    const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(init?.method === 'POST' ? { ...job, id: 'j2', state: 'running' } : url.endsWith('/backtest') ? wide : job) }));
    vi.stubGlobal('fetch', fetchMock);
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    const sections = [...el.querySelectorAll('.sections .section')];
    expect(sections.map((x) => x.querySelector('.section-box')!.textContent!.trim())).toEqual(['Resting orders', 'Skip risky prices']);
    const box = (i: number) => sections[i].querySelector('.section-box input') as HTMLInputElement;
    expect(box(0).checked).toBe(true);
    box(1).checked = false;
    box(1).dispatchEvent(new Event('change')); // Skip risky prices: none of them
    fixture.detectChanges();
    expect(box(1).checked).toBe(false);
    (sections[0].querySelectorAll('label')[1].querySelector('input') as HTMLInputElement).click(); // one Resting orders setting off
    fixture.detectChanges();
    expect(box(0).indeterminate).toBe(true);
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const sent = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST');
    expect(JSON.parse(sent![1]!.body as string).keys).toEqual(['worst_hedge_cents']);
  });

  it('describes a search: when started, and in the table after', async () => {
    const described = { ...job, note: 'Football, edge only' };
    const fetchMock = vi.fn((url: string, _init?: RequestInit) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(url.endsWith('/note') ? { note: 'New' } : url.endsWith('/backtest') ? { ...overview, jobs: [described] } : described) }));
    vi.stubGlobal('fetch', fetchMock);
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelector('.runs-table .note span')!.textContent).toBe('Football, edge only');
    expect((el.querySelector('.family select option') as HTMLOptionElement).textContent).toContain('Football, edge only');
    (el.querySelector('.runs-table .describe') as HTMLButtonElement).click();
    fixture.detectChanges();
    const input = el.querySelector('.runs-table .edit-note') as HTMLInputElement;
    input.value = 'New';
    input.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter' }));
    await fixture.whenStable();
    const call = fetchMock.mock.calls.find(([url]) => url.endsWith('/backtest/j1/note'));
    expect(JSON.parse(call![1]!.body as string)).toEqual({ note: 'New' });
    const box = el.querySelector('.new-note') as HTMLInputElement;
    box.value = 'Bitcoin, wider hedge';
    box.dispatchEvent(new Event('input'));
    (el.querySelector('.start') as HTMLButtonElement).click();
    await fixture.whenStable();
    const sent = fetchMock.mock.calls.find(([, init]) => init?.method === 'POST' && !(init.body as string).includes('"note":"New"'));
    expect(JSON.parse(sent![1]!.body as string).note).toBe('Bitcoin, wider hedge');
  });

  it('starts a robustness check of a suggestion, lists it in brief, and shows its checks', async () => {
    const s = (net: number, fills: number) => ({ ...summary(net), fills, score: net });
    const check: CheckResult = {
      units: 6, values: { rest_edge_cents: 2 }, fill_model: 'trades', delays: { place: 0.15, cancel: 0.11, hedge: 0.3 }, keys: ['rest_edge_cents'],
      summary: s(3, 60), stress: [{ name: 'yours', summary: s(1, 40) }, { name: 'checked', summary: s(3, 60) }, { name: 'slow_2', summary: s(-0.5, 50) }],
      markets: [{ key: 'a', label: 'Bills at Packers', sub: 'football.nfl', start: 1, seen: false, net: 2, fills: 30, unhedged: 0, yours: 0.5 }],
      steps: [{ key: 'rest_edge_cents', value: 2, below: { value: 1, net: -1, fills: 80, score: -1 }, above: { value: 3, net: 2.5, fills: 40, score: 2.5 }, verdict: 'fragile' }],
      checks: [{ name: 'Fills', ok: true, text: '60 fills.' }, { name: 'Orders 2x slower', ok: false, text: '-$0.50 with every order time 2 times as long (50 fills).' },
        { name: 'Recordings the search never saw', ok: null, text: 'None yet: run this again once more are recorded.' }],
      unseen: { units: 0, summary: null, yours: null },
    };
    const checkJob: Job = { id: 'c1', state: 'done', started: 1_797_300_000, done: 12, total: 12, groups: {},
      params: { families: ['football'], keys: null, count: 60, fill_model: 'trades', delays: {}, check: { family: 'football', sub: null, values: { rest_edge_cents: 2 }, source: 'j1' } },
      check: { net: 3, fills: 60, passed: 1, judged: 2 }, results: { check } as unknown as Record<string, FamilyResult> };
    const fetchMock = vi.fn((url: string, init?: RequestInit) => Promise.resolve({ ok: true, status: 200,
      json: () => Promise.resolve(init?.method === 'POST' ? { ...checkJob, state: 'queued', results: undefined }
        : url.endsWith('/backtest') ? { ...overview, jobs: [checkJob, job] } : url.endsWith('/c1') ? checkJob : job) }));
    vi.stubGlobal('fetch', fetchMock);
    const fixture = await render();
    const el = fixture.nativeElement as HTMLElement;
    expect(el.querySelectorAll('.family').length).toBe(1); // a check is no search: no card of its own
    const row = el.querySelector('.runs-table tbody tr')!;
    expect(row.textContent).toContain('Football suggestion (check)');
    expect(row.querySelector('.heads')!.textContent!.replace(/\s+/g, ' ')).toContain('Robustness: $3.00 (60 fills) · 1 of 2 checks passed');

    (el.querySelector('.family .robust') as HTMLButtonElement).click();
    await fixture.whenStable();
    const post = fetchMock.mock.calls.find(([, i]) => i?.method === 'POST')!;
    const sent = JSON.parse(post[1]!.body as string);
    expect(sent.check).toEqual({ family: 'football', sub: null, values: { rest_edge_cents: 2, fast_move_cents: null }, source: 'j1' });
    expect(sent.families).toEqual(['football']);
    expect(sent.note).toBe('Robustness check: Football suggestion');

    [...row.querySelectorAll('button')].find((b) => b.textContent === 'View')!.click();
    for (let i = 0; i < 2; i++) {
      fixture.detectChanges();
      await fixture.whenStable();
      await new Promise((r) => setTimeout(r));
    }
    fixture.detectChanges();
    const panel = el.querySelector('.check')!;
    expect(panel.querySelector('h3')!.textContent).toContain('Robustness check · Football suggestion');
    expect([...panel.querySelectorAll('.checks li')].map((li) => li.className)).toEqual(['ok', 'bad', 'none']);
    expect([...panel.querySelectorAll('.stress tbody th')].map((t) => t.textContent)).toEqual(['Your settings', 'Checked, as recorded', 'Orders 2× slower']);
    const step = panel.querySelector('.steps tbody tr')!;
    expect([...step.querySelectorAll('th, td')].map((c) => c.textContent!.replace(/\s+/g, ' ').trim()))
      .toEqual(['Edge ¢', '2', '1: −$1.00 (80)', '3: $2.50 (40)', 'fragile']);
    expect(panel.querySelector('.markets tbody tr')!.textContent).toContain('new');
  });
});
