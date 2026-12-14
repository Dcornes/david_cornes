import { defaultLayout, Layout, MAX_COLUMNS, movePanel, parseLayout, resizeColumns, resizePanel, toggleCollapsed } from './trading-layout';

const ids = (layout: Layout) => layout.columns.map((c) => c.panels.map((p) => p.id));

describe('the trading layout', () => {
  it('starts as drawn: charts left, books and order entry right', () => {
    expect(ids(defaultLayout())).toEqual([
      ['prices', 'spread'],
      ['ladder', 'entry'],
    ]);
  });

  it('moves a panel within its column and to another', () => {
    const down = movePanel(defaultLayout(), 'prices', 0, 2); // to the end
    expect(ids(down)[0]).toEqual(['spread', 'prices']);
    const across = movePanel(defaultLayout(), 'entry', 0, 0);
    expect(ids(across)[0][0]).toBe('entry');
    expect(ids(across)[1]).toEqual(['ladder']);
  });

  it('makes a new column, up to the most allowed, and drops empty ones', () => {
    const three = movePanel(defaultLayout(), 'entry', 2, 0);
    expect(ids(three)[2]).toEqual(['entry']);
    const back = movePanel(three, 'entry', 1, 0);
    expect(back.columns.length).toBe(2);
    let full = defaultLayout();
    for (const id of ['prices', 'entry', 'spread'] as const) {
      full = movePanel(full, id, full.columns.length, 0);
    }
    expect(full.columns.length).toBe(MAX_COLUMNS);
  });

  it("turns an older layout's two ladders into the one, where the first was", () => {
    const old = { columns: [{ width: 1, panels: [{ id: 'pk-ladder', height: 400 }, { id: 'accounts', height: 180 }, { id: 'kp-ladder', height: 470 }] }] };
    const panels = parseLayout(JSON.stringify(old)).columns[0].panels;
    expect(panels.slice(0, 1).map((p) => [p.id, p.height])).toEqual([['ladder', 820]]); // accounts are fixed now
  });

  it("turns an older layout's two spread charts into one, and drops its orders panels (they have their own tab)", () => {
    const old = { columns: [{ width: 1, panels: [
      { id: 'kp-candles', height: 300 }, { id: 'pk-candles', height: 280 }, { id: 'working', height: 200 }, { id: 'filled', height: 260 },
    ] }] };
    const panels = parseLayout(JSON.stringify(old)).columns[0].panels;
    expect(panels.slice(0, 1).map((p) => [p.id, p.height])).toEqual([['spread', 300]]);
    expect(panels.some((p) => (p.id as string) === 'orders')).toBe(false);
  });

  it("drops an older layout's outright ladder: it's the ladder's Outright view now", () => {
    const old = { columns: [{ width: 1, panels: [{ id: 'ladder', height: 600 }, { id: 'outright', height: 700 }, { id: 'entry', height: 270 }] }] };
    expect(ids(parseLayout(JSON.stringify(old)))).toEqual([['ladder', 'entry', 'prices', 'spread']]);
  });

  it('keeps heights within limits, collapses panels and shares width between columns', () => {
    const tall = resizePanel(defaultLayout(), 'prices', 5000);
    expect(tall.columns[0].panels[0].height).toBe(1600);
    expect(resizePanel(defaultLayout(), 'prices', 10).columns[0].panels[0].height).toBe(120);
    expect(toggleCollapsed(defaultLayout(), 'spread').columns[0].panels[1].collapsed).toBe(true);
    const widths = resizeColumns(defaultLayout(), 0, 600, 600).columns.map((c) => c.width);
    expect(widths).toEqual([2, 2]);
  });

  it('reads a saved layout, adding missing panels and ignoring junk', () => {
    const saved = JSON.stringify({ columns: [{ width: 2, panels: [{ id: 'entry', height: 300 }, { id: 'nope', height: 1 }, { id: 'entry', height: 1 }] }] });
    const layout = parseLayout(saved);
    expect(layout.columns[0].panels[0]).toEqual({ id: 'entry', height: 300, collapsed: false });
    expect(layout.columns[0].panels.length).toBe(4);
    expect(layout.columns[0].panels.at(-1)).toEqual({ id: 'ladder', height: 820 }); // a missing panel, at its own height
    expect(parseLayout('not json')).toEqual(defaultLayout());
    expect(parseLayout(null)).toEqual(defaultLayout());
  });
});
