import { decades, logScale, ms } from './latency-view';

describe('latency view helpers', () => {
  it('formats milliseconds readably', () => {
    expect(ms(0.012)).toBe('12 µs');
    expect(ms(3.4)).toBe('3.4 ms');
    expect(ms(250)).toBe('250 ms');
    expect(ms(1500)).toBe('1.5 s');
    expect(ms(null)).toBe('–');
  });

  it('places values on a log scale and clamps them', () => {
    const x = logScale(0.01, 10_000, 600);
    expect(x(0.01)).toBe(0);
    expect(x(10_000)).toBe(600);
    expect(x(1)).toBeCloseTo(200);
    expect(x(1e9)).toBe(600);
  });

  it('ticks at the powers of ten', () => {
    expect(decades(0.01, 100)).toEqual([0.01, 0.1, 1, 10, 100]);
  });
});
