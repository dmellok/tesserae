// Compute grid edits without touching the scene. The drag preview and the
// committed edit use exactly the same positions, indexed by child order.
export const spanOf = (n) => (Array.isArray(n.span) && n.span.length === 2 ? n.span : [1, 1]);

const overlaps = ([x, y], [w, h], [a, b], [u, v]) =>
  x < a + u && a < x + w && y < b + v && b < y + h;

export function fitsGrid(g, at, span, skip = -1) {
  const [x, y] = at,
    [w, h] = span;
  return (
    x >= 0 &&
    y >= 0 &&
    x + w <= g.cols &&
    y + h <= g.rows &&
    !g.children.some((n, i) => i !== skip && n.at && overlaps(at, span, n.at, spanOf(n)))
  );
}

export function vacancy(g, span, skip = -1) {
  for (let r = 0; r + span[1] <= g.rows; r++)
    for (let c = 0; c + span[0] <= g.cols; c++) if (fitsGrid(g, [c, r], span, skip)) return [c, r];
  return null;
}

const area = ([w, h]) => w * h;

// Reserve the resized tile. Try to move only direct neighbours, then repack
// larger tiles first if fragmentation prevented a fit. Never shrink a tile.
export function arrangeGrid(g, pin = -1, span = null) {
  if (g.children.some((n) => !n.at)) return null;
  const items = g.children.map((n, i) => ({ i, at: n.at, span: i === pin ? span : spanOf(n) }));
  if (items.reduce((sum, n) => sum + area(n.span), 0) > g.rows * g.cols) return null;
  const fixed = items[pin];
  const others = items
    .filter((n) => n !== fixed)
    .sort((a, b) => a.at[1] - b.at[1] || a.at[0] - b.at[0]);
  function attempt(keep) {
    const board = { cols: g.cols, rows: g.rows, children: [] };
    const positions = [];
    function put(n, at) {
      positions[n.i] = at;
      board.children.push({ at, span: n.span });
    }
    if (fixed) {
      if (!fitsGrid(board, fixed.at, span)) return null;
      put(fixed, fixed.at);
    }
    const queue = [];
    for (const n of others) {
      if (keep && fitsGrid(board, n.at, n.span)) put(n, n.at);
      else queue.push(n);
    }
    if (fixed) queue.sort((a, b) => area(b.span) - area(a.span));
    for (const n of queue) {
      const at = vacancy(board, n.span);
      if (!at) return null;
      put(n, at);
    }
    return positions;
  }
  return (fixed && attempt(true)) || attempt(false);
}

// First-fit decreasing keeps wide players together and lets smaller controls
// backfill spaces left on previous pages. User-selected order breaks ties.
export function roomGrids(cols, rows, spans) {
  const pages = [];
  const tiles = spans.map((span, i) => ({ span, i })).sort((a, b) => area(b.span) - area(a.span));
  for (const tile of tiles) {
    let at;
    let page = pages.find((p) => {
      at = vacancy(p, tile.span);
      return !!at;
    });
    if (!page) {
      page = { cols, rows, children: [] };
      pages.push(page);
      at = [0, 0];
    }
    page.children.push({ ...tile, at });
  }
  return pages;
}
