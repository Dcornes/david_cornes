import { TestBed } from '@angular/core/testing';
import { vi } from 'vitest';
import { RecorderState, RecorderView, statusText } from './recorder-view';

describe('RecorderView', () => {
  const state: RecorderState = {
    recordings: [{ id: 3, kind: 'btc', kalshi_id: 'btc_15m', polymarket_id: null, label: 'BTC 15 minute', start_at: null,
      created_at: '2026-12-13T20:00:00Z', stopped_at: null, ended_at: null, status: 'recording', rows: 1234, last_at: '2026-12-13T20:05:00Z',
      markets: ['BTC up 15m 3:15PM'] }],
    upcoming: [
      { kind: 'game', group: 'football', group_name: 'Football (NFL, college)', kalshi: 'KXNFLGAME-26DEC14CLENYG', polymarket: 'nfl-cle-nyg-2026-12-14',
        title: 'Browns at Giants', start: '2026-12-14T18:00:00Z', recording: null },
      { kind: 'btc', group: 'btc_15m', group_name: 'BTC 15 minute', kalshi: 'btc_15m', polymarket: null,
        title: 'BTC 15 minute: every market, one after another', start: null, recording: { id: 3, status: 'recording' } },
    ],
    auto: [{ group: 'football', name: 'Football (NFL, college)', on: false }, { group: 'soccer', name: 'Soccer', on: true }],
    auto_lead_minutes: 15,
  };

  afterEach(() => vi.unstubAllGlobals());

  async function render(fetchMock: ReturnType<typeof vi.fn>) {
    vi.stubGlobal('fetch', fetchMock);
    const fixture = TestBed.createComponent(RecorderView);
    await fixture.whenStable();
    await new Promise((r) => setTimeout(r));
    fixture.detectChanges();
    return fixture;
  }

  it('lists the recordings and the events by group, and records one with its ids', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    const fixture = await render(fetchMock);
    const el = fixture.nativeElement as HTMLElement;
    expect([...el.querySelectorAll('h4')].map((h) => h.textContent)).toEqual(['Football (NFL, college)', 'BTC 15 minute']);
    expect(el.textContent).toContain('1,234');
    expect(el.querySelector('td.when')!.textContent!.trim()).toMatch(/(AM|PM) \S+$/); // the game's time, with its time zone
    (el.querySelector('button[aria-label="Record Browns at Giants"]') as HTMLButtonElement).click();
    await fixture.whenStable();
    const [url, init] = fetchMock.mock.calls.at(-1)!;
    expect(url).toBe('/api/predictions/trading/recordings');
    expect(JSON.parse(init.body)).toEqual({ kind: 'game', kalshi: 'KXNFLGAME-26DEC14CLENYG', polymarket: 'nfl-cle-nyg-2026-12-14' });
  });

  it('orders the recordings by a column, and the other way on a second click', async () => {
    const make = (id: number, label: string, rows: number, last: string | null) => ({ ...state.recordings[0], id, label, rows, last_at: last,
      created_at: `2026-12-1${id}T10:00:00Z` });
    const many = { ...state, recordings: [make(3, 'b game', 50, null), make(2, 'C game', 900, '2026-12-13T20:05:00Z'), make(1, 'a game', 5, '2026-12-13T21:00:00Z')] };
    const fixture = await render(vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(many) }));
    const el = fixture.nativeElement as HTMLElement;
    const names = () => [...el.querySelectorAll('section[aria-labelledby="recordings-title"] tbody tr td:first-child')].map((td) => td.textContent!.trim());
    expect(names()).toEqual(['b game', 'C game', 'a game']); // newest added first
    const click = (label: string) => { (el.querySelector(`button[aria-label="Order by ${label}"]`) as HTMLButtonElement).click(); fixture.detectChanges(); };
    click('Rows saved');
    expect(names()).toEqual(['C game', 'b game', 'a game']); // most first
    expect(el.querySelector('th[aria-sort="descending"]')!.textContent).toContain('Rows saved');
    click('Rows saved');
    expect(names()).toEqual(['a game', 'b game', 'C game']);
    click('What');
    expect(names()).toEqual(['a game', 'b game', 'C game']); // A to Z, whatever the case
    click('Last saved');
    expect(names()).toEqual(['a game', 'C game', 'b game']); // newest first; never saved to, last
  });

  it('stops a recording from its list', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    const fixture = await render(fetchMock);
    (fixture.nativeElement.querySelector('button[aria-label="Stop recording BTC 15 minute"]') as HTMLButtonElement).click();
    await fixture.whenStable();
    expect(fetchMock.mock.calls.at(-1)![0]).toBe('/api/predictions/trading/recordings/3/stop');
  });

  it('ticks a group of games to record automatically', async () => {
    const fetchMock = vi.fn().mockResolvedValue({ ok: true, json: () => Promise.resolve(state) });
    const fixture = await render(fetchMock);
    const boxes = [...(fixture.nativeElement as HTMLElement).querySelectorAll<HTMLInputElement>('.auto input')];
    expect(boxes.map((b) => b.checked)).toEqual([false, true]);
    boxes[0].click();
    await fixture.whenStable();
    const [url, init] = fetchMock.mock.calls.at(-1)!;
    expect(url).toBe('/api/predictions/trading/recordings/auto');
    expect(JSON.parse(init.body)).toEqual({ group: 'football', on: true });
  });

  it('shows a start in local time', () => {
    expect(statusText('starts 2026-12-14T18:00:00+00:00')).toMatch(/^starts Dec 14, .+ [A-Z]{2,}/); // with its time zone
    expect(statusText('recording')).toBe('recording');
  });
});
