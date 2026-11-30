import { featuresFor, SKI_RESORTS } from './ski-page';

const labels = (slug: string | null) => featuresFor(SKI_RESORTS.find((r) => r.slug === slug) ?? null).map((f) => f.label);

describe('featuresFor', () => {
  it('has a powder heatmap tab for all resorts', () => {
    expect(labels(null)).toEqual(['Snow report', 'Powder heatmap', 'Webcams', 'Lifts']);
  });

  it('has each resort only its own tabs', () => {
    expect(labels('big-sky')).toEqual(['Snow', 'Powder heat map', 'Webcams', 'Lifts']);
    expect(labels('palisades-tahoe')).toEqual(['Snow', 'Webcams']);
  });
});
