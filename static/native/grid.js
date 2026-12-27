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

// Clamp a wide tile to the nearest legal origin. A drop still has to cover
// the cell under the pointer. Reflow reserves that footprint first.
export function planSlot(g, at, span, index = -1, flow = true) {
  if (span[0] > g.cols || span[1] > g.rows) return null;
  const where = at.map((n, i) => Math.max(0, Math.min(n, (i ? g.rows : g.cols) - span[i])));
  if (fitsGrid(g, where, span, index)) return { where, span };
  if (!flow) return null;
  const children = [...g.children];
  const pin = index < 0 ? children.length : index;
  children[pin] = { at: where, span };
  const reflow = arrangeGrid({ ...g, children }, pin, span);
  if (!reflow) return null;
  if (index < 0) reflow.pop();
  return { where, span, reflow };
}

// Give extra width to controls with more information. Only expand if every
// tile still fits on its original page. Reading order breaks ties.
const priority = { climate: 5, light: 4, slider: 3, media: 3, chart: 2, weather: 2, actions: 1 };
export function panelLayouts(cols, rows, items, { compact = true } = {}) {
  const pages = roomGrids(
    cols,
    rows,
    items.map(({ span: [w, h] }) => [Math.min(w, cols), Math.min(h, rows)])
  );
  for (const page of pages) {
    const tiles = page.children;
    const used = tiles.reduce((sum, t) => sum + area(t.span), 0);
    // Small groups stay together. Keep the screen's orientation when
    // deciding which way to stack a pair of controls.
    if (compact) {
      if (tiles.length === 4 && used === 4 && cols >= 2 && rows >= 2)
        tiles.forEach((t, i) => {
          t.at = [i % 2, Math.floor(i / 2)];
        });
      if (tiles.length === 2 && used === 2 && rows > cols) tiles[1].at = [0, 1];
      page.cols = Math.max(...tiles.map((t) => t.at[0] + t.span[0]));
      page.rows = Math.max(...tiles.map((t) => t.at[1] + t.span[1]));
    }
    let free = page.cols * page.rows - used;
    if (!free || (!compact && used <= (cols * rows) / 2)) continue;
    const weight = (t) => priority[items[t.i].type] ?? 0;
    for (const tile of [...tiles].sort((a, b) => weight(b) - weight(a))) {
      if (!free || !weight(tile)) break;
      const [w, h] = tile.span;
      if (w >= page.cols || h > free || w >= (items[tile.i].type === "media" ? 3 : 2)) continue;
      const larger = [w + 1, h];
      const trial = roomGrids(
        page.cols,
        page.rows,
        tiles.map((t) => (t === tile ? larger : t.span))
      );
      if (trial.length !== 1) continue;
      for (const t of trial[0].children) {
        tiles[t.i].at = t.at;
        tiles[t.i].span = t.span;
      }
      free -= h;
    }
  }
  return pages;
}
