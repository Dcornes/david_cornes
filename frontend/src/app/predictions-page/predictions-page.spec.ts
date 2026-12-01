import { ComponentFixture, TestBed } from '@angular/core/testing';
import { provideRouter } from '@angular/router';
import { MarketSnapshot } from '../shared/markets/market-stream';
import { afterFees, crossProfit, oneContractFee, pointAfterFees, TakerRates, takerFee } from './fees';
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

describe('a crossing’s profit or loss', () => {
  const RATES = { Kalshi: 0.07, Polymarket: 0.05 };
  const side = (exchange: string, price: string, quantity: string) => ({ exchange, price, quantity });

  it('is for the smaller of the two sizes', () => {
    const profit = crossProfit(side('Kalshi', '0.78', '100'), side('Polymarket', '0.75', '200'), RATES)!;
    expect(profit.amount).toBe(100);
    expect(profit.withoutFees).toBeCloseTo(3, 10); // 100 x 3¢
    expect(profit.withFees).toBeCloseTo(0.8613, 4); // 100 x (3¢ - 1.2012¢ - 0.9375¢)
    expect(crossProfit(side('Kalshi', '0.78', '50959'), side('Polymarket', '0.75', '574'), RATES)!.amount).toBe(574);
  });

  it('can be a profit without fees and a loss with them', () => {
    const profit = crossProfit(side('Polymarket', '0.51', '300'), side('Kalshi', '0.50', '200'), RATES)!;
    expect(profit.withoutFees).toBeCloseTo(2, 10);
    expect(profit.withFees).toBeCloseTo(-3.999, 3); // each side at its own platform's rate
  });

  it('needs both sizes, and both rates for fees', () => {
    const [bid, ask] = [side('Kalshi', '0.78', '100'), side('Polymarket', '0.75', '200')];
    expect(crossProfit({ ...bid, quantity: null as unknown as string }, ask, RATES)).toBeNull();
    const noRate = crossProfit(bid, ask, { Kalshi: null, Polymarket: 0.05 })!;
    expect(noRate.withoutFees).toBeCloseTo(3, 10);
    expect(noRate.withFees).toBeNull();
    expect(crossProfit(bid, ask)!.withFees).toBeNull();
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
  function show(bid: string, ask: string, fees?: TakerRates, bidSize = '1', askSize = '1') {
    const snapshot: MarketSnapshot = {
      symbol: 'Panthers win',
      exchanges: [
        // The table's own sizes, which can be out of date.
        { exchange: 'Kalshi', bid, bid_quantity: '900', ask: '0.99', ask_quantity: '901', timestamp: '2026-12-01T02:37:58Z' },
        { exchange: 'Polymarket', bid: '0.01', bid_quantity: '902', ask, ask_quantity: '903', timestamp: '2026-12-01T02:37:58Z' },
      ],
      best_bid: { price: bid, quantity: bidSize, exchange: 'Kalshi' },
      best_ask: { price: ask, quantity: askSize, exchange: 'Polymarket' },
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
    return { row: text('.crossed .net'), card: text('.overview > div:nth-child(3) .muted'), peak: text('.crossed .peak') };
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

  /** The crossed list's tradeable amount, and its profit or loss without and with fees (text and class). */
  function totals(): string[][] {
    return ['.tradeable', '.pl-without', '.pl-with'].map((item) => {
      const value = (fixture.nativeElement as HTMLElement).querySelector(`.crossed .totals ${item} dd`)!;
      return [value.textContent!.trim(), value.className];
    });
  }

  /** The sizes in the prices table: Kalshi's bid and ask, then Polymarket's. */
  function tableSizes(): (string | undefined)[] {
    const cells = (fixture.nativeElement as HTMLElement).querySelectorAll('.table-wrap tbody .size');
    return [...cells].map((cell) => cell.textContent?.trim());
  }

  it('works out profit and loss on the tradeable amount while crossed', () => {
    show('0.78', '0.75', RATES, '50959', '574');
    expect((fixture.nativeElement as HTMLElement).querySelector('section.market .tradeable')).toBeNull(); // not on the card
    expect(totals()).toEqual([['574', ''], ['+$17.22', 'profit'], ['+$4.94', 'profit']]);
    show('0.51', '0.50', RATES, '100000', '200000');
    expect(totals()).toEqual([['100,000', ''], ['+$1,000.00', 'profit'], ['-$1,999.30', 'loss']]);
    show('0.50', '0.51', RATES, '100', '200');
    expect(totals()).toEqual([['–', ''], ['–', ''], ['–', '']]);
  });

  it('still shows profit and loss without fees when a rate isn’t known', () => {
    show('0.78', '0.75', { Kalshi: null, Polymarket: 0.05 }, '100', '200');
    expect(totals()).toEqual([['100', ''], ['+$3.00', 'profit'], ['Unavailable', '']]);
  });

  it('shows the sizes it used in the table while crossed', () => {
    show('0.78', '0.75', RATES, '100', '200');
    expect(tableSizes()).toEqual(['100', '901', '902', '200']);
    show('0.50', '0.51', RATES, '100', '200');
    expect(tableSizes()).toEqual(['900', '901', '902', '903']);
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
