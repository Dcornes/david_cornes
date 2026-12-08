import { GameInfo } from '../predictions-page/predictions-page';
import { byDay, dayName, groupGames, heat, heatBar, heatColor, shortCount } from './market-picker';

const game = (id: string, symbol: string, volume: number, start = '2026-12-13T18:00:00Z') =>
  ({ id, symbol, title: symbol, start, teams: [], links: {}, volume }) as GameInfo & { volume: number };

describe('the market picker', () => {
  it('groups games by league, NFL first, most traded first within each', () => {
    const groups = groupGames([
      game('KXNBAGAME-26DEC07MIAIND', 'Heat win', 500),
      game('KXNFLGAME-26DEC13TENDET', 'Titans win', 2_000),
      game('KXNFLGAME-26DEC07DALSEA', 'Cowboys win', 90_000),
    ]);
    expect(groups.map((g) => [g.label, g.games.map((x) => x.symbol)])).toEqual([
      ['NFL', ['Cowboys win', 'Titans win']],
      ['NBA', ['Heat win']],
    ]);
  });

  it('names the college leagues and lists them after the pros', () => {
    const groups = groupGames([
      game('KXNCAAMBGAME-26DEC08HOUALA', 'Houston win', 9_000),
      game('KXNCAAFGAME-26DEC12NAVYARMY', 'Navy win', 50_000),
      game('KXNBAGAME-26DEC07MIAIND', 'Heat win', 500),
    ]);
    expect(groups.map((g) => g.label)).toEqual(['NBA', 'College football', 'College basketball']);
  });

  it('colours games from cold to hot by how much they trade, on a log scale', () => {
    const all = [100, 10_000, 1_000_000];
    expect(heat(1_000_000, all)).toBe(1);
    expect(heat(100, all)).toBe(0);
    expect(heat(10_000, all)).toBeCloseTo(0.5);
    expect(heatColor(1)).toBe('#123f22');
    expect(heatColor(0)).toBe('#c6ecc0');
    expect(heatBar(0)).toBe('█░░░░');
    expect(heatBar(1)).toBe('█████');
    expect(shortCount(1_234_567)).toBe('1.2M');
    expect(shortCount(950)).toBe('950');
  });

  it('breaks games down by day, then by start time, most traded first', () => {
    const days = byDay([
      game('KXNFLGAME-26DEC13A', 'A win', 10, '2026-12-13T18:00:00Z'),
      game('KXNFLGAME-26DEC13B', 'B win', 99, '2026-12-13T18:00:00Z'),
      game('KXNFLGAME-26DEC13C', 'C win', 5, '2026-12-13T21:25:00Z'),
      game('KXNFLGAME-26DEC10D', 'D win', 1, '2026-12-10T18:15:00Z'),
    ]);
    expect(days.map((d) => d.count)).toEqual([1, 3]);
    expect(days[1].slots.map((x) => x.games.map((g) => g.symbol))).toEqual([['B win', 'A win'], ['C win']]);
    expect(days[1].first).toBe('2026-12-13T18:00:00.000Z');
    expect(days[1].last).toBe('2026-12-13T21:25:00.000Z');
  });

  it('names days as today, tomorrow, or the date', () => {
    const now = new Date('2026-12-07T15:00:00');
    expect(dayName(new Date('2026-12-07T12:00:00'), now)).toBe('Today · Mon Dec 7');
    expect(dayName(new Date('2026-12-08T12:00:00'), now)).toBe('Tomorrow · Tue Dec 8');
    expect(dayName(new Date('2026-12-13T12:00:00'), now)).toBe('Sun Dec 13');
    expect(dayName(null, now)).toBe('Later');
  });
});
