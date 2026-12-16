import { TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import type { SnowForecastData } from '../snow-page/snow-forecast';
import { biggestDays, cellText, PowderOutlook, rank } from './powder-outlook';

const RESORTS = [
  { slug: 'big-sky', name: 'Big Sky' },
  { slug: 'grand-targhee', name: 'Grand Targhee' },
  { slug: 'revelstoke', name: 'Revelstoke' },
];

function forecast(resort: string, inches: number[], start = 1): SnowForecastData {
  return {
    resort,
    source: 'Open-Meteo',
    source_url: 'https://open-meteo.com/',
    elevation_ft: 8000,
    total_inches: Math.round(inches.reduce((a, b) => a + b, 0) * 10) / 10,
    days: inches.map((n, i) => ({
      date: `2026-12-0${start + i}`, inches: n, high_f: 30, low_f: 10, gust_mph: 24.6, freezing_level_ft: 7000 + 600 * i,
    })),
  };
}

describe('comparing forecasts', () => {
  it('puts the most snow first and missing forecasts last', () => {
    const rows = rank(RESORTS, [forecast('big-sky', [1, 0]), forecast('revelstoke', [0, 6.3])]);
    expect(rows.map((r) => r.resort.slug)).toEqual(['revelstoke', 'big-sky', 'grand-targhee']);
    expect(rows[2].forecast).toBeNull();
    expect(rank(RESORTS, RESORTS.map((r) => forecast(r.slug, [0]))).map((r) => r.resort.slug)).toEqual(RESORTS.map((r) => r.slug));
  });

  it('finds the snowiest day, including ties', () => {
    expect(biggestDays([forecast('big-sky', [1, 6.3]), forecast('revelstoke', [6.3, 2])])).toEqual({
      inches: 6.3,
      days: [{ resort: 'big-sky', date: '2026-12-02' }, { resort: 'revelstoke', date: '2026-12-01' }],
    });
    expect(biggestDays([forecast('big-sky', [0, 0])])).toBeNull();
    expect(biggestDays([])).toBeNull();
  });

  it('shows each number, or a dash when it’s missing', () => {
    const day = forecast('big-sky', [0.5]).days[0];
    expect([cellText(day, 'snow'), cellText(day, 'wind'), cellText(day, 'freezing')]).toEqual(['0.5', '25', '7.0k']);
    const missing = { ...day, inches: 0, gust_mph: null, freezing_level_ft: null };
    expect([cellText(missing, 'snow'), cellText(missing, 'wind'), cellText(missing, 'freezing')]).toEqual(['0', '–', '–']);
  });
});

describe('PowderOutlook', () => {
  const realFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = realFetch;
  });

  async function render(response: Response): Promise<{ page: HTMLElement; update: () => void }> {
    globalThis.fetch = (() => Promise.resolve(response)) as typeof fetch;
    await TestBed.configureTestingModule({ imports: [PowderOutlook], providers: [provideRouter([])] }).compileComponents();
    const fixture = TestBed.createComponent(PowderOutlook);
    fixture.componentRef.setInput('resorts', RESORTS);
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve));
    fixture.detectChanges();
    return { page: fixture.nativeElement as HTMLElement, update: () => fixture.detectChanges() };
  }

  const text = (element: Element | null) => element?.textContent?.replace(/\s+/g, ' ').trim();

  it('marks the snowiest day, switches what it compares and credits Open-Meteo', async () => {
    const { page, update } = await render(
      Response.json({ forecasts: [forecast('big-sky', [1, 0, 2]), forecast('revelstoke', [0, 6.3, 0])] }),
    );
    expect(text(page.querySelector('.best'))).toBe('Most snow in a day: 6.3″ at Revelstoke on Wed, Dec 2');
    expect([...page.querySelectorAll('tbody th a')].map(text)).toEqual(['Revelstoke', 'Big Sky', 'Grand Targhee']);
    expect(text(page.querySelector('tbody tr:last-child td'))).toBe('Forecast unavailable');
    expect([...page.querySelectorAll('.biggest')].map(text)).toEqual(['6.3 (most snow in a day)']);

    page.querySelectorAll<HTMLButtonElement>('.metrics button')[2].click();
    update();
    // 7,000, 7,600 and 8,200 ft: only the last is above the 8,000 ft forecast.
    expect([...page.querySelectorAll('.above')].map(text)).toEqual(Array(2).fill("8.2k* (above this resort's forecast elevation)"));
    expect(page.querySelector('.biggest')).toBeNull();

    expect(page.querySelector('app-forecast-credit a[href="https://open-meteo.com/"]')).toBeTruthy();
    expect(page.querySelector('app-forecast-credit a[href="https://creativecommons.org/licenses/by/4.0/"]')).toBeTruthy();
  });

  it('lines up days when resorts are a day apart', async () => {
    const { page } = await render(Response.json({ forecasts: [forecast('big-sky', [5, 1], 2), forecast('revelstoke', [1, 2], 1)] }));
    const rows = [...page.querySelectorAll('tbody tr')].slice(0, 2).map((row) => [...row.querySelectorAll('td')].map(text));
    expect(rows).toEqual([['–', '5.0 (most snow in a day)', '1.0', '6.0'], ['1.0', '2.0', '–', '3.0']]);
  });

  it('says when the forecasts aren’t available', async () => {
    const { page } = await render(new Response('', { status: 503 }));
    expect(page.textContent).toContain("The forecasts aren't available right now.");
  });
});
