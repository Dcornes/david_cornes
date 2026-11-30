import { last24Hours } from './ski-page';

const report = (value: string) => [
  { label: 'Snow depth', value: '40″', detail: null },
  { label: 'Last 24 hours', value, detail: null },
];

describe('last24Hours', () => {
  it('reads the snow report "Last 24 hours" figure', () => {
    expect(last24Hours(report('2″'))).toBe(2);
    expect(last24Hours(report('0″'))).toBe(0);
  });

  it('takes the top of a range across stations', () => {
    expect(last24Hours(report('0–1″'))).toBe(1);
    expect(last24Hours(report('1.5–3″'))).toBe(3);
  });

  it('converts centimetres', () => {
    expect(last24Hours(report('10 cm'))).toBe(3.9);
  });

  it('is null when not reported', () => {
    expect(last24Hours(report('–'))).toBeNull();
    expect(last24Hours([])).toBeNull();
  });
});
