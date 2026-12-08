import { adjustedBreakeven } from './auto-trader';

describe('adjustedBreakeven', () => {
  it('rounds breakeven out to a whole cent, as the server trades', () => {
    expect(adjustedBreakeven(0.0322)).toBe(0.04);
    expect(adjustedBreakeven(0.0175)).toBe(0.02);
    expect(adjustedBreakeven(0.03)).toBe(0.03); // already whole: stays (not 0.04 from float error)
    expect(adjustedBreakeven(0.07)).toBe(0.07);
    expect(adjustedBreakeven(0)).toBe(0);
  });
});
