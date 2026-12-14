/**
 * The trading screen's layout: columns side by side, each a stack of panels. Panels can be dragged
 * to another place (in any column, or into a new column), made taller or shorter, and collapsed to
 * their title; columns can be made wider or narrower. Kept in the browser (localStorage).
 */

export const PANELS = {
  prices: 'Prices',
  spread: 'Kalshi − Polymarket spread',
  ladder: 'Ladder',
  entry: 'Order entry',
} as const;

export type PanelId = keyof typeof PANELS;

export interface PanelLayout {
  id: PanelId;
  height: number; // px
  collapsed?: boolean;
}

export interface ColumnLayout {
  width: number; // a share of the screen's width (flex-grow)
  panels: PanelLayout[];
}

export interface Layout {
  columns: ColumnLayout[];
}

export const MIN_HEIGHT = 120;
export const MAX_HEIGHT = 1600;
export const MAX_COLUMNS = 4;
const STORAGE_KEY = 'trading-layout';
const LADDER_HEIGHT = 820; // its 40 rows
/** Panels from older layouts: the two books' ladders are now one, where the first one was (at its
 * full height); the two spread charts are one, and so are the working and filled orders; the
 * accounts are fixed at the top of the page. */
const RENAMED: Record<string, PanelId | null> = {
  'kp-ladder': 'ladder', 'pk-ladder': null, accounts: null,
  'kp-candles': 'spread', 'pk-candles': null, working: null, filled: null,
  orders: null, // the orders have their own tab now
  outright: null, // the outright ladder is the ladder's Outright view now
};

/** As drawn: charts and orders on the left, the books and order entry on the right (the accounts are fixed above). */
export function defaultLayout(): Layout {
  return {
    columns: [
      {
        width: 2.6,
        panels: [
          { id: 'prices', height: 300 },
          { id: 'spread', height: 380 },
        ],
      },
      {
        width: 1.4,
        panels: [
          { id: 'ladder', height: 820 },
          { id: 'entry', height: 300 },
        ],
      },
    ],
  };
}

function copy(layout: Layout): Layout {
  return { columns: layout.columns.map((c) => ({ width: c.width, panels: c.panels.map((p) => ({ ...p })) })) };
}

/** Columns left empty are removed. */
function tidy(layout: Layout): Layout {
  return { columns: layout.columns.filter((c) => c.panels.length) };
}

/**
 * Move a panel to `index` in column `column` (an index before the move; the panel's own place
 * counts). A column index past the last makes a new column there, if there's room for one.
 */
export function movePanel(layout: Layout, id: PanelId, column: number, index: number): Layout {
  const next = copy(layout);
  const from = next.columns.findIndex((c) => c.panels.some((p) => p.id === id));
  if (from < 0) {
    return layout;
  }
  if (column >= next.columns.length) {
    if (next.columns.length >= MAX_COLUMNS) {
      return layout;
    }
    next.columns.push({ width: 1, panels: [] });
    column = next.columns.length - 1;
  }
  const source = next.columns[from].panels;
  const at = source.findIndex((p) => p.id === id);
  const [panel] = source.splice(at, 1);
  const target = next.columns[column].panels;
  const place = from === column && at < index ? index - 1 : index;
  target.splice(Math.max(0, Math.min(place, target.length)), 0, panel);
  return tidy(next);
}

export function resizePanel(layout: Layout, id: PanelId, height: number): Layout {
  const next = copy(layout);
  for (const column of next.columns) {
    for (const panel of column.panels) {
      if (panel.id === id) {
        panel.height = Math.round(Math.max(MIN_HEIGHT, Math.min(MAX_HEIGHT, height)));
      }
    }
  }
  return next;
}

export function toggleCollapsed(layout: Layout, id: PanelId): Layout {
  const next = copy(layout);
  for (const column of next.columns) {
    for (const panel of column.panels) {
      if (panel.id === id) {
        panel.collapsed = !panel.collapsed;
      }
    }
  }
  return next;
}

/**
 * Move the line between column `index` and the next: `left` and `right` are their new widths in
 * px (they keep their combined share of the screen).
 */
export function resizeColumns(layout: Layout, index: number, left: number, right: number): Layout {
  const next = copy(layout);
  const a = next.columns[index];
  const b = next.columns[index + 1];
  if (!a || !b || left <= 0 || right <= 0) {
    return layout;
  }
  const share = a.width + b.width;
  a.width = (share * left) / (left + right);
  b.width = share - a.width;
  return next;
}

/** A saved layout, made whole: unknown panels dropped, missing ones added to the last column. */
export function parseLayout(text: string | null): Layout {
  if (!text) {
    return defaultLayout();
  }
  try {
    const saved = JSON.parse(text) as Layout;
    const seen = new Set<PanelId>();
    const columns: ColumnLayout[] = [];
    for (const c of saved.columns ?? []) {
      const panels = (c.panels ?? [])
        .map((p) => (p && p.id in RENAMED ? (RENAMED[p.id] ? { ...p, id: RENAMED[p.id]!, height: (p.id as string) === 'kp-ladder' ? LADDER_HEIGHT : p.height } : null) : p))
        .filter((p): p is PanelLayout => !!p && p.id in PANELS && !seen.has(p.id) && !!seen.add(p.id))
        .map((p) => ({ id: p.id, height: Math.max(MIN_HEIGHT, Math.min(MAX_HEIGHT, Number(p.height) || 250)), collapsed: !!p.collapsed }));
      if (panels.length) {
        columns.push({ width: Number(c.width) > 0 ? Number(c.width) : 1, panels });
      }
    }
    if (!columns.length) {
      return defaultLayout();
    }
    const kept = columns.slice(0, MAX_COLUMNS);
    const placed = new Set(kept.flatMap((c) => c.panels.map((p) => p.id)));
    for (const id of Object.keys(PANELS) as PanelId[]) {
      if (!placed.has(id)) {
        kept[kept.length - 1].panels.push({ id, height: id === 'ladder' ? LADDER_HEIGHT : 250 });
      }
    }
    return { columns: kept };
  } catch {
    return defaultLayout();
  }
}

export function loadLayout(): Layout {
  try {
    return parseLayout(localStorage.getItem(STORAGE_KEY));
  } catch {
    return defaultLayout();
  }
}

export function saveLayout(layout: Layout | null): void {
  try {
    if (layout) {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(layout));
    } else {
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // e.g. storage turned off: the layout lasts until the page closes
  }
}
