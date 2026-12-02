import { Type } from '@angular/core';
import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { MarketsPage } from '../../markets-page/markets-page';
import { forgetPages, loadPages } from '../../pages';
import { PredictionsPage } from '../../predictions-page/predictions-page';
import { SIMULATED_GAMES } from '../../predictions-page/simulated-games';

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
    expect(text(html.querySelector('.fees summary'))).toBe('Estimated fees for 1 contract, with made-up rates');
    expect([...html.querySelector('.fee-schedule')!.querySelectorAll('th[scope="col"]')].map(text)).toEqual(['Price', 'Platform A', 'Platform B']);
    const halfway = html.querySelector('.fee-schedule tbody tr:last-child')!;
    expect([...halfway.children].map(text)).toEqual(['50¢', '1.50¢', '1.00¢']); // 0.06 and 0.04 × 0.5 × 0.5
    const withFees = html.querySelector<HTMLButtonElement>('.chart-fees button:last-child');
    expect([text(withFees), withFees?.disabled]).toEqual(['With fees', false]);
  });

  it('leave out the converted-prices option, which only real exchanges need', async () => {
    const html = await render(MarketsPage);
    expect(html.querySelector('.option')).toBeNull();
    expect(text(html.querySelector('h1'))).toContain('Markets Simulated');
    expect(text(html.querySelector('h1'))).not.toContain('Live markets');
  });
});
