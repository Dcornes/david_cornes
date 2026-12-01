import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { afterFees, oneContractFee, pointAfterFees, TakerRates, takerFee } from './fees';
import { PredictionsPage } from './predictions-page';

describe('estimated fees', () => {
  it("match the platforms' own examples", () => {
    expect(takerFee(0.055, 0.07)).toBeCloseTo(0.00363825, 10); // Kalshi's fee rounding docs
    expect(takerFee(0.3, 0.05) * 100).toBeCloseTo(1.05, 10); // Polymarket's table: 100 shares at 30¢
    expect(takerFee(0.7, 0.05)).toBeCloseTo(takerFee(0.3, 0.05), 10);
  });

  it('are both taken off a crossing', () => {
    expect(afterFees(0.78, 0.07, 0.75, 0.05)).toBeCloseTo(0.0086, 4);
    expect(afterFees(0.51, 0.07, 0.5, 0.05)).toBeCloseTo(-0.02, 3);
    expect(afterFees(0.6, 0, 0.5, 0)).toBeCloseTo(0.1, 10); // free isn't the same as unknown
  });

  it('are rounded for one contract', () => {
    const kalshi = [0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5].map((p) => oneContractFee('Kalshi', p, 0.07));
    expect(kalshi).toEqual(['0.07¢', '0.34¢', '0.63¢', '1.12¢', '1.47¢', '1.68¢', '1.75¢']); // 0.3325¢ goes up
    // Polymarket's own table, for 100 shares: $0.05, $0.24, $0.45, $0.80, $1.05, $1.20, $1.25.
    const polymarket = [0.01, 0.05, 0.1, 0.2, 0.3, 0.4, 0.5].map((p) => oneContractFee('Polymarket', p, 0.05));
    expect(polymarket).toEqual(['0.05¢', '0.24¢', '0.45¢', '0.80¢', '1.05¢', '1.20¢', '1.25¢']);
    for (const p of [0.1, 0.2, 0.3, 0.4]) {
      expect(oneContractFee('Kalshi', 1 - p, 0.07)).toBe(oneContractFee('Kalshi', p, 0.07));
    }
    expect(oneContractFee('Kalshi', 0.5, 0)).toBe('0.00¢');
  });

  it('need both rates', () => {
    expect(afterFees(0.78, null, 0.75, 0.05)).toBeNull();
    expect(afterFees(0.78, 0.07, 0.75, undefined)).toBeNull();
  });
});

describe('a chart point after fees', () => {
  const RATES = { Kalshi: 0.07, Polymarket: 0.05 };
  const after = (kalshi: [number | null, number | null], polymarket: [number | null, number | null], rates: TakerRates = RATES) =>
    pointAfterFees({ t: 1, quotes: { Kalshi: kalshi, Polymarket: polymarket } }, rates).quotes;

  it('takes off the bid platform’s fee and adds the ask platform’s', () => {
    const quotes = after([0.78, 0.79], [0.74, 0.75]);
    expect(quotes['Kalshi'][0]).toBeCloseTo(0.78 - 0.012012, 8);
    expect(quotes['Polymarket'][1]).toBeCloseTo(0.75 + 0.009375, 8);
    expect([quotes['Kalshi'][1], quotes['Polymarket'][0]]).toEqual([null, null]); // only the two trades
    // The spread is what the "after fees" text says, the other way round.
    expect(quotes['Polymarket'][1]! - quotes['Kalshi'][0]!).toBeCloseTo(-afterFees(0.78, 0.07, 0.75, 0.05)!, 10);
  });

  it('keeps a losing crossing on both platforms, above zero', () => {
    // Trading only on Polymarket would lose less here, but that isn't the crossing.
    const quotes = after([0.505, 0.515], [0.498, 0.5]);
    expect(quotes['Kalshi'][1]).toBeNull();
    expect(quotes['Polymarket'][0]).toBeNull();
    expect(quotes['Polymarket'][1]! - quotes['Kalshi'][0]!).toBeGreaterThan(0);
  });

  it('uses the lower fee when platforms tie', () => {
    const quotes = after([0.5, 0.51], [0.5, 0.51]);
    expect(Object.keys(quotes)).toEqual(['Polymarket']);
    expect(quotes['Polymarket'][0]).toBeCloseTo(0.4875, 8);
    expect(quotes['Polymarket'][1]).toBeCloseTo(0.51 + 0.05 * 0.51 * 0.49, 8);
  });

  it('copes with missing prices and rates, and doesn’t change the original', () => {
    expect(after([null, null], [null, null])).toEqual({});
    expect(after([0.78, 0.79], [0.74, 0.75], { Kalshi: null, Polymarket: 0.05 })['Kalshi'][0]).toBeNull();
    const point = { t: 1, quotes: { Kalshi: [0.5, 0.6] as [number, number] } };
    pointAfterFees(point, RATES);
    expect(point.quotes.Kalshi).toEqual([0.5, 0.6]);
  });
});

/** Stands in for the browser's EventSource so tests can push messages. */
class FakeEventSource {
  static last: FakeEventSource;
  onmessage: ((event: { data: string }) => void) | null = null;
  private readonly listeners: Record<string, (event: { data: string }) => void> = {};

  constructor() {
    FakeEventSource.last = this;
  }

  addEventListener(type: string, listener: (event: { data: string }) => void): void {
    this.listeners[type] = listener;
  }

  send(type: string, data: unknown): void {
    this.listeners[type]({ data: JSON.stringify(data) });
  }

  close(): void {}
}

describe('PredictionsPage fees', () => {
  const RATES = { Kalshi: 0.07, Polymarket: 0.05 };
  let fixture: ComponentFixture<PredictionsPage>;
  let realEventSource: typeof EventSource;

  beforeEach(async () => {
    realEventSource = globalThis.EventSource;
    globalThis.EventSource = FakeEventSource as unknown as typeof EventSource;
    await TestBed.configureTestingModule({ imports: [PredictionsPage], providers: [provideRouter([])] }).compileComponents();
    fixture = TestBed.createComponent(PredictionsPage);
    fixture.detectChanges();
  });

  afterEach(() => {
    fixture.destroy();
    globalThis.EventSource = realEventSource;
  });

  /** The page with one game: Kalshi's bid and Polymarket's ask are the best. */
  function show(bid: string, ask: string, fees?: TakerRates) {
    const snapshot: MarketSnapshot = {
      symbol: 'Panthers win',
      exchanges: [],
      best_bid: { price: bid, quantity: '1', exchange: 'Kalshi' },
      best_ask: { price: ask, quantity: '1', exchange: 'Polymarket' },
      spread: String(Number(ask) - Number(bid)),
      crossed: Number(bid) > Number(ask),
      max_cross: {
        gap: '0.07',
        bid: '0.37',
        bid_exchange: 'Polymarket',
        ask: '0.30',
        ask_exchange: 'Kalshi',
        at: '2026-12-01T02:27:42Z',
      },
    };
    const game = { id: 'g', title: 'Panthers vs. Buccaneers', start: null, symbol: 'Panthers win', teams: [], links: {}, fees };
    FakeEventSource.last.send('games', [game]);
    FakeEventSource.last.onmessage?.({ data: JSON.stringify(snapshot) });
    fixture.detectChanges();
    const text = (selector: string) =>
      (fixture.nativeElement as HTMLElement).querySelector(selector)?.textContent?.replace(/\s+/g, ' ').trim();
    return { row: text('.crossed .net'), card: text('.overview > div:last-child .muted'), peak: text('.crossed .peak') };
  }

  it('shows what a crossing leaves after fees', () => {
    const { row, card, peak } = show('0.78', '0.75', RATES);
    expect(row).toBe('· +0.9¢ after fees');
    expect(card).toBe('+0.9¢ after fees');
    expect(peak).toContain('+7¢ (+4.4¢ after fees), bid 37¢ on Polymarket'); // each side at its own platform's rate
  });

  it('shows a loss without a plus sign', () => {
    expect(show('0.51', '0.50', RATES).card).toBe('-2¢ after fees');
  });

  it('shows nothing after fees when not crossed', () => {
    const { row, card } = show('0.50', '0.51', RATES);
    expect(row).toBeUndefined();
    expect(card).toBe('');
  });

  function buttons(): HTMLButtonElement[] {
    return [...(fixture.nativeElement as HTMLElement).querySelectorAll<HTMLButtonElement>('.chart-fees button')];
  }

  function chartTitles(): (string | undefined)[] {
    return [...(fixture.nativeElement as HTMLElement).querySelectorAll('app-price-chart .title')].map((t) => t.textContent?.trim());
  }

  it('switches the charts between without and with fees', () => {
    show('0.78', '0.75', RATES);
    expect(buttons().map((b) => b.getAttribute('aria-pressed'))).toEqual(['true', 'false']);
    expect(chartTitles()).toEqual(['Past hour', 'Spread, past hour']);
    buttons()[1].click();
    fixture.detectChanges();
    expect(buttons().map((b) => b.getAttribute('aria-pressed'))).toEqual(['false', 'true']);
    expect(chartTitles()).toEqual(['Past hour, after fees', 'Spread after fees, past hour']);
    buttons()[0].click();
    fixture.detectChanges();
    expect(chartTitles()).toEqual(['Past hour', 'Spread, past hour']);
  });

  it("can't chart fees that aren't known", () => {
    show('0.78', '0.75', RATES);
    buttons()[1].click();
    show('0.78', '0.75', { Kalshi: null, Polymarket: 0.05 });
    expect(buttons()[1].disabled).toBe(true);
    expect(buttons()[1].textContent?.trim()).toBe('Fees unavailable');
    expect(buttons().map((b) => b.getAttribute('aria-pressed'))).toEqual(['true', 'false']);
    expect(chartTitles()).toEqual(['Past hour', 'Spread, past hour']);
  });

  /** The fee schedule's rows, as text. */
  function schedule(): string[][] {
    const rows = [...(fixture.nativeElement as HTMLElement).querySelectorAll('.fee-schedule tr')];
    return rows.map((row) => [...row.children].map((cell) => cell.textContent?.trim() ?? ''));
  }

  it('lists both platforms’ fees for one contract', () => {
    show('0.50', '0.51', RATES);
    const rows = schedule();
    expect(rows[0]).toEqual(['Price', 'Kalshi', 'Polymarket']);
    expect(rows[1]).toEqual(['1¢ or 99¢', '0.07¢', '0.05¢']);
    expect(rows[7]).toEqual(['50¢', '1.75¢', '1.25¢']);
    expect(rows.length).toBe(8);
  });

  it('keeps the fee schedule closed until it’s opened, then open as prices change', () => {
    show('0.50', '0.51', RATES);
    const details = (fixture.nativeElement as HTMLElement).querySelector<HTMLDetailsElement>('details.fees')!;
    expect(details.open).toBe(false);
    expect(details.querySelector('summary')?.textContent).toBe('Estimated fees for 1 contract');
    details.open = true;
    show('0.78', '0.75', RATES);
    expect((fixture.nativeElement as HTMLElement).querySelector('details.fees')).toBe(details);
    expect(details.open).toBe(true);
  });

  it('has a dash for a platform whose fee isn’t known', () => {
    show('0.50', '0.51', { Kalshi: null, Polymarket: 0.05 });
    expect(schedule()[7]).toEqual(['50¢', '–', '1.25¢']);
    expect((fixture.nativeElement as HTMLElement).querySelector('.fee-note')?.textContent).toContain("isn't available");
  });

  it("says when fees aren't known", () => {
    expect(show('0.78', '0.75', { Kalshi: null, Polymarket: 0.05 }).card).toBe('fees unavailable');
    expect(show('0.78', '0.75').card).toBe('fees unavailable');
  });
});
