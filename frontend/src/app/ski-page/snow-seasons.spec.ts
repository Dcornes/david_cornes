import { TestBed } from '@angular/core/testing';
import { dayOf, monthColumns, peaks, SnowSeason, SnowSeasons, SnowSeasonsData, weeklyAverages } from './snow-seasons';

function season(year: number, depths: (number | null)[], station = 'Lone Mountain'): SnowSeason {
  return {
    season: year, label: `${year}–${String(year + 1).slice(2)}`, station, elevation_ft: 8820,
    station_url: 'https://wcc.sc.egov.usda.gov/nwcc/site?sitenum=590', depths,
  };
}

const DATA: SnowSeasonsData = {
  resort: 'big-sky',
  season_start: '10-01',
  seasons: [season(2024, [0, 2, 4, null, 6, 8, 10, 20, 30, null, null, null, null, null, 30]), season(2025, [null, 5, 5])],
};

describe('season snow depth', () => {
  it('averages each week and leaves weeks without readings empty', () => {
    expect(weeklyAverages(DATA.seasons)).toEqual([[5, 25, 30], [5]]);
    expect(weeklyAverages([season(2024, [null, null])])).toEqual([[null]]);
  });

  it('finds each season\'s first deepest day', () => {
    expect(peaks(DATA).map((p) => [p.season.label, p.inches, p.date])).toEqual([
      ['2024–25', 30, '2024-10-09'],
      ['2025–26', 5, '2025-10-02'],
    ]);
    expect(peaks({ ...DATA, seasons: [season(2024, [null])] })).toEqual([]);
  });

  it('puts the months where they start', () => {
    expect(dayOf(DATA.seasons[0], '10-01', 92)).toBe('2025-01-01');
    const months = monthColumns(2024, '10-01');
    expect(months[0]).toEqual({ index: 0, label: 'Oct' });
    expect(months.find((m) => m.label === 'Jan')).toEqual({ index: 13, label: 'Jan' });
  });

  it('shows the peaks table and credits each station once', async () => {
    const data = { ...DATA, seasons: [...DATA.seasons, season(2023, [12], 'Other')] };
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response(JSON.stringify(data)));
    const fixture = TestBed.createComponent(SnowSeasons);
    fixture.componentRef.setInput('resort', 'big-sky');
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve));
    fixture.detectChanges();

    const page: HTMLElement = fixture.nativeElement;
    expect(fetch).toHaveBeenCalledWith('/api/snow/seasons?resort=big-sky');
    expect([...page.querySelectorAll('tbody th')].map((th) => th.textContent)).toEqual(['2024–25', '2025–26', '2023–24']);
    expect(page.querySelectorAll('.credit a').length).toBe(2);
  });

  it('shows nothing for a resort without a station', async () => {
    vi.spyOn(globalThis, 'fetch').mockResolvedValue(new Response('{}', { status: 404 }));
    const fixture = TestBed.createComponent(SnowSeasons);
    fixture.componentRef.setInput('resort', 'revelstoke');
    fixture.detectChanges();
    await new Promise((resolve) => setTimeout(resolve));
    fixture.detectChanges();
    expect(fixture.nativeElement.textContent.trim()).toBe('');
  });
});
