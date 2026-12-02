import { Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { MarketsPage } from '../../markets-page/markets-page';
import { forgetPages, loadPages } from '../../pages';
import { PredictionsPage } from '../../predictions-page/predictions-page';
import { SIMULATED_GAMES } from '../../predictions-page/simulated-games';
import { seeded } from './simulation';

/** Real exchanges and prediction markets: none should be shown in simulated mode. */
const REAL_NAMES = /kalshi|polymarket|binance|kraken|crypto\.com|coinbase|okx|bitstamp|BTC|ETH|USDT/i;

describe('The pages in simulated mode', () => {
  let connections: string[];

  beforeEach(async () => {
    connections = [];
    vi.stubGlobal(
      'EventSource',
      class {
        constructor(url: string) {
          connections.push(url);
        }
        addEventListener() {}
        close() {}
      },
    );
    vi.stubGlobal('fetch', async () => ({ ok: true, json: async () => ({ markets: 'simulated', predictions: 'simulated' }) }));
    forgetPages();
    await loadPages();
  });

  afterEach(() => {
    TestBed.resetTestingModule(); // stops the simulations
    vi.unstubAllGlobals();
    forgetPages();
  });

  async function render(page: Type<unknown>): Promise<HTMLElement> {
    await TestBed.configureTestingModule({ imports: [page], providers: [provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(page);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    return fixture.nativeElement as HTMLElement;
  }

  const text = (element: Element | null | undefined) => element?.textContent?.replace(/\s+/g, ' ').trim() ?? '';

  for (const [name, page, venues] of [
    ['markets', MarketsPage, ['Exchange A', 'Exchange B', 'Exchange C']],
    ['prediction markets', PredictionsPage, ['Platform A', 'Platform B']],
  ] as const) {
    describe(name, () => {
      it("say they're simulated everywhere, and never connect to the server", async () => {
        const html = await render(page);
        expect(connections).toEqual([]);
        expect(text(html.querySelector('.live-badge'))).toBe('Simulated');
        expect(html.querySelector('.live-badge')?.classList).toContain('simulated');
        expect(text(html.querySelector('.simulated-notice'))).toContain("aren't from any real");
        // ...and why real data is off here (without naming anyone).
        expect(text(html.querySelector('.simulated-notice'))).toContain(
          "turned off on this site, since showing their data publicly may conflict with their terms",
        );
        expect(text(html.querySelector('#crossed-heading'))).toContain('Simulated');
        expect(text(html.querySelector('.status'))).toContain('Simulated in your browser');
        expect(text(html.querySelector('.footer'))).toMatch(/^Simulated: /);
        const charts = [...html.querySelectorAll('app-price-chart .title')].map(text);
        expect(charts.length).toBeGreaterThan(0);
        expect(charts.every((title) => title.endsWith('simulated'))).toBe(true);
        expect([...html.querySelectorAll('.feeds .name')].map(text)).toEqual([...venues]);
        expect([...html.querySelectorAll('.feeds .state')].map(text).every((s) => s === 'Simulated')).toBe(true);
      });

      it('show no real exchange or market, and link nowhere outside the site', async () => {
        const html = await render(page);
        expect(html.textContent).not.toMatch(REAL_NAMES);
        expect([...html.querySelectorAll('a[href^="http"]')]).toEqual([]);
      });
    });
  }

  it("show the made-up games, with the made-up platforms' fees", async () => {
    const html = await render(PredictionsPage);
    expect([...html.querySelectorAll('.game-title')].map(text)).toEqual(SIMULATED_GAMES.map((g) => g.title));
    expect(text(html.querySelector('.fees summary'))).toBe('Fee schedule');
    expect(text(html.querySelector('.fee-note'))).toContain(
      "In live mode, the app gets each platform's current fee rates from its API and keeps them up to date.",
    );
    expect([...html.querySelector('.fee-schedule')!.querySelectorAll('th[scope="col"]')].map(text)).toEqual(['Price', 'Platform A', 'Platform B']);
    const halfway = html.querySelector('.fee-schedule tbody tr:last-child')!;
    expect([...halfway.children].map(text)).toEqual(['50¢', '1.50¢', '1.00¢']); // 0.06 and 0.04 × 0.5 × 0.5
    const withFees = html.querySelector<HTMLButtonElement>('.chart-fees button:last-child');
    expect([text(withFees), withFees?.disabled]).toEqual(['With fees', false]);
  });

  it('explain crossings with a worked example, using the fee rates the visitor sets', async () => {
    await TestBed.configureTestingModule({ imports: [PredictionsPage], providers: [provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(PredictionsPage);
    fixture.detectChanges();
    await fixture.whenStable();
    fixture.detectChanges();
    const html = fixture.nativeElement as HTMLElement;
    // 47¢ on Platform A at 6%: 1.49¢; 50¢ on Platform B at 4%: 1.00¢; 3¢ - 2.49¢ = 0.51¢.
    expect(text(html.querySelector('.explainer'))).toContain('Platform A\'s fee at 47¢ is 1.49¢ and Platform B\'s at 50¢ is 1.00¢, so 0.51¢ a contract is left.');
    expect(text(html.querySelector('.break-even'))).toContain('more than 2.50¢'); // (6% + 4%) × 50¢ × 50¢
    expect(html.querySelector<HTMLButtonElement>('.reset')?.disabled).toBe(true);
    const halfway = () => [...html.querySelector('.fee-schedule tbody tr:last-child')!.children].map(text);

    const slider = html.querySelector<HTMLInputElement>('.rate input')!; // Platform A's
    slider.value = '10';
    slider.dispatchEvent(new Event('input'));
    fixture.detectChanges();
    expect(text(html.querySelector('.rate output'))).toBe('10%');
    expect(text(html.querySelector('.explainer'))).toContain('-0.49¢ a contract is left: a loss.'); // 2.49¢ + 1.00¢ > 3¢
    expect(text(html.querySelector('.break-even'))).toContain('more than 3.50¢');
    expect(halfway()).toEqual(['50¢', '2.50¢', '1.00¢']); // the fee tables follow

    html.querySelector<HTMLButtonElement>('.reset')!.click();
    fixture.detectChanges();
    expect(halfway()).toEqual(['50¢', '1.50¢', '1.00¢']);
    expect(html.querySelector<HTMLButtonElement>('.reset')?.disabled).toBe(true);
  });

  it('sum up and log the crossings since the page was opened', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] });
    vi.spyOn(Math, 'random').mockImplementation(seeded(5)); // the same prices every run
    try {
      await TestBed.configureTestingModule({ imports: [PredictionsPage], providers: [provideRouter([])] }).compileComponents();
      const fixture = TestBed.createComponent(PredictionsPage);
      fixture.detectChanges();
      const html = fixture.nativeElement as HTMLElement;
      for (let i = 0; i < 150; i++) {
        vi.advanceTimersByTime(1000);
        TestBed.tick();
      }
      fixture.detectChanges();
      const summary = [...html.querySelectorAll('.visit-summary tbody tr')].map((tr) => text(tr.querySelector('th')));
      expect(summary).toEqual(SIMULATED_GAMES.map((g) => g.symbol));
      const all = [...html.querySelector('.visit-summary tfoot tr')!.children].map(text);
      const heads = [...html.querySelectorAll('.visit-summary thead th')].map(text);
      expect(heads).toEqual(['Contract', 'Crossings', 'Profitable after fees', 'P/L without fees', 'P/L with fees']);
      expect(html.querySelector('.crossing-log')?.closest('.log-rows')).not.toBeNull(); // 5 rows at a time
      expect(all[0]).toBe('All');
      expect(Number(all[1])).toBeGreaterThan(0); // in 150 s, some crossings
      const log = html.querySelectorAll('.crossing-log tbody tr');
      expect(log.length).toBe(Math.min(Number(all[1]), 50));
      expect(text(log[0].querySelector('td:nth-child(4)'))).toMatch(/^\d+¢ on Platform [AB]$/);
    } finally {
      vi.useRealTimers();
      vi.restoreAllMocks();
    }
  });

  it('leave out the converted-prices option, which only real exchanges need', async () => {
    const html = await render(MarketsPage);
    expect(html.querySelector('.option')).toBeNull();
    expect(text(html.querySelector('h1'))).toContain('Markets Simulated');
    expect(text(html.querySelector('h1'))).not.toContain('Live markets');
  });
});
