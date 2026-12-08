// Dashboard editor v2: live preview pane.
//
// Two parts in one file (no build step):
//
// 1. window.EV2PreviewGeom: pure layout geometry, no DOM. Cells are
//    {id, x, y, w, h} in stored panel pixels (the saved model, the same units
//    layout_editor.js and the batch_cells route use). Covered by
//    tests/test_editor_v2_preview_browser.py.
// 2. The pane itself (templates/partials/page_editor_v2_preview.html): one
//    composer iframe per display shape, a transparent overlay of cell buttons
//    and draggable lines on top, Live / "As the panel shows it", reload and
//    open-at-100%.
//
// Contract with the rest of the editor, all CustomEvents on document:
//   ev2:cell-select    {cellId}            out: a cell was clicked
//   ev2:add            {cell, side}        out: the + between two cells
//   ev2:move           {cell, target, side|null}  out: a cell dropped on another
//                                           (side null = swap the two)
//   ev2:drop-widget    {cell, side|null, widget}  out: a catalog row dropped
//   ev2:layout-changed {cells}             out: a resize was saved without
//                                           direct.js (the pane on its own)
//   ev2:selected       {cellId|null}       in:  the selected cell (direct.js)
//   ev2:cell-focus     {cellId|null}       in:  outline this cell (a row hovered)
//   ev2:snap           {on, cols, rows}    in:  snap-to-grid changed (steps.js)
//   ev2:saved          {cells?|form?}      in:  something that changes rendering was
//                                           saved; the pane reloads. With cells
//                                           the layout comes with it; without
//                                           either it re-reads the editor page.
//   ev2:cells          {cells}             in:  new boxes, no reload
//   ev2:note           {text, warn}        in:  a message for the status line
// A resize goes through window.EV2.direct.setLayout (undo history) when the
// full editor is there, else straight to batch_cells.
// window.EV2Preview = {reload(), setTab(groupKey), sync()}. groupKey is the
// group's "WxH-device" key, "WxH" (first matching size), or its index.

(function () {
  "use strict";

  const EPS = 0.5; // stored coords are integer px; anything closer is the same line
  const SNAP_FRACTIONS = [
    [1 / 4, "¼"],
    [1 / 3, "⅓"],
    [1 / 2, "½"],
    [2 / 3, "⅔"],
    [3 / 4, "¾"],
  ];

  // Python's round(): halves go to the even neighbour. Keeps fitCells
  // identical to app.panel.fit_cells_to_panel.
  function pyRound(v) {
    const f = Math.floor(v);
    const d = v - f;
    if (Math.abs(d - 0.5) < 1e-9) return f % 2 === 0 ? f : f + 1;
    return Math.round(v);
  }

  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const same = (a, b) => Math.abs(a - b) < EPS;
  // Along a line of direction `dir` ("v" = vertical line, cells side by side):
  const perp = (c, dir) => (dir === "v" ? [c.y, c.y + c.h] : [c.x, c.x + c.w]);
  const start = (c, dir) => (dir === "v" ? c.x : c.y);
  const end = (c, dir) => (dir === "v" ? c.x + c.w : c.y + c.h);

  // Every draggable line in the layout. A line is shared by the cells that end
  // on it (a) and the cells that start on it (b); a cell joins when its span
  // overlaps the run found so far, so a T-junction moves as one piece (one
  // tall cell left of two stacked cells is one line, not two). Separate runs
  // on the same coordinate stay separate (a + crossing gives four half-lines).
  function edgeGroups(cells, opts) {
    const skip = new Set((opts && opts.exclude) || []);
    const cs = cells.filter((c) => !skip.has(c.id));
    const out = [];
    const seen = new Set();
    ["v", "h"].forEach((dir) => {
      cs.forEach((first) => {
        const pos = end(first, dir);
        let [s0, s1] = perp(first, dir);
        const a = new Set([first.id]);
        const b = new Set();
        let changed = true;
        while (changed) {
          changed = false;
          cs.forEach((d) => {
            const [d0, d1] = perp(d, dir);
            if (!(d0 < s1 - EPS && d1 > s0 + EPS)) return;
            if (same(end(d, dir), pos) && !a.has(d.id)) {
              a.add(d.id);
              s0 = Math.min(s0, d0);
              s1 = Math.max(s1, d1);
              changed = true;
            }
            if (same(start(d, dir), pos) && !b.has(d.id)) {
              b.add(d.id);
              s0 = Math.min(s0, d0);
              s1 = Math.max(s1, d1);
              changed = true;
            }
          });
        }
        if (!b.size) return; // panel border or a gap: nothing on the far side
        const key = `${dir}:${pos}:${s0}:${s1}`;
        if (seen.has(key)) return;
        seen.add(key);
        const order = (set) => cs.filter((c) => set.has(c.id)).map((c) => c.id);
        out.push({ dir, pos, a: order(a), b: order(b), s0, s1, key });
      });
    });
    return out;
  }

  // How far a line may move: every cell on it keeps at least `minSize`, and a
  // cell growing past a gap stops at the next cell in its way (same rule as
  // layout_editor.js edgeLimits).
  function edgeLimits(cells, edge, minSize) {
    const dir = edge.dir;
    const byId = new Map(cells.map((c) => [c.id, c]));
    const A = edge.a.map((id) => byId.get(id)).filter(Boolean);
    const B = edge.b.map((id) => byId.get(id)).filter(Boolean);
    const moving = new Set([...edge.a, ...edge.b]);
    const others = cells.filter((c) => !moving.has(c.id));
    const overlapsPerp = (p, q) => {
      const [p0, p1] = perp(p, dir);
      const [q0, q1] = perp(q, dir);
      return p0 < q1 - EPS && q0 < p1 - EPS;
    };
    let lo = Math.max(...A.map((c) => start(c, dir))) + minSize;
    let hi = Math.min(...B.map((c) => end(c, dir))) - minSize;
    B.forEach((u) => {
      others.forEach((o) => {
        if (overlapsPerp(o, u) && end(o, dir) <= start(u, dir) + EPS)
          lo = Math.max(lo, end(o, dir));
      });
    });
    A.forEach((l) => {
      others.forEach((o) => {
        if (overlapsPerp(o, l) && start(o, dir) >= end(l, dir) - EPS)
          hi = Math.min(hi, start(o, dir));
      });
    });
    if (lo > hi) return [edge.pos, edge.pos];
    return [Math.ceil(lo), Math.floor(hi)];
  }

  // Move a line to `pos`. Returns a new cells array; untouched cells keep
  // their objects.
  function applyEdge(cells, edge, pos) {
    const A = new Set(edge.a);
    const B = new Set(edge.b);
    return cells.map((c) => {
      if (A.has(c.id)) {
        return edge.dir === "v" ? { ...c, w: pos - c.x } : { ...c, h: pos - c.y };
      }
      if (B.has(c.id)) {
        if (edge.dir === "v") return { ...c, x: pos, w: c.x + c.w - pos };
        return { ...c, y: pos, h: c.y + c.h - pos };
      }
      return c;
    });
  }

  // Snap a raw position. With a grid (n columns or rows over r0..r1) it
  // rounds to the nearest grid line; otherwise it sticks to ¼ ⅓ ½ ⅔ ¾ of
  // r0..r1 when within `threshold`. Always integer, always inside lo..hi.
  // Returns {pos, label}: label is the fraction glyph when it snapped.
  function snapPos(raw, o) {
    const r0 = o.r0;
    const len = o.r1 - o.r0;
    let p = raw;
    let label = null;
    if (o.grid && o.grid > 1 && len > 0) {
      const step = len / o.grid;
      p = r0 + Math.round((raw - r0) / step) * step;
    } else if (len > 0) {
      let best = null;
      SNAP_FRACTIONS.forEach(([f, glyph]) => {
        const t = r0 + f * len;
        const d = Math.abs(raw - t);
        if (d <= (o.threshold || 0) && (best === null || d < best.d)) best = { t, d, glyph };
      });
      if (best) {
        p = best.t;
        label = best.glyph;
      }
    }
    const pos = clamp(Math.round(p), o.lo, o.hi);
    if (label && Math.abs(pos - p) >= 1) label = null; // the clamp moved it off the fraction
    return { pos, label };
  }

  // Split a cell in two. dir "v" puts the new cell on the right, "h" below.
  // The cut is the middle, or with grid = {r0, step} the grid line nearest the
  // middle that leaves both parts at least minSize. Returns the batch_cells
  // payload, or null when the cell is too small to split.
  function splitAt(start, size, min, grid) {
    let half = Math.floor(size / 2);
    if (grid && grid.step > 0) {
      const mid = start + size / 2;
      const k = Math.round((mid - grid.r0) / grid.step);
      const lines = [k, k - 1, k + 1, k - 2, k + 2].map(
        (n) => Math.round(grid.r0 + n * grid.step) - start
      );
      const fit = lines.find((h) => h >= min && size - h >= min);
      if (fit !== undefined) half = fit;
    }
    return half >= min && size - half >= min ? half : null;
  }
  function split(cell, dir, minSize, grid) {
    const min = minSize || 1;
    if (dir === "v") {
      const half = splitAt(cell.x, cell.w, min, grid);
      if (half === null) return null;
      return {
        updates: [{ id: cell.id, x: cell.x, y: cell.y, w: half, h: cell.h }],
        creates: [{ x: cell.x + half, y: cell.y, w: cell.w - half, h: cell.h }],
      };
    }
    const half = splitAt(cell.y, cell.h, min, grid);
    if (half === null) return null;
    return {
      updates: [{ id: cell.id, x: cell.x, y: cell.y, w: cell.w, h: half }],
      creates: [{ x: cell.x, y: cell.y + half, w: cell.w, h: cell.h - half }],
    };
  }

  // Remove a cell and let neighbours take its space: one neighbour sharing a
  // full edge, or a row / column of neighbours that tile that edge exactly
  // (layout_editor.js findAbsorbers). Cells in `exclude` (the status bar)
  // never absorb. Returns the batch_cells payload or null.
  function removeMerge(cells, id, opts) {
    const skip = new Set((opts && opts.exclude) || []);
    const del = cells.find((c) => c.id === id);
    if (!del || skip.has(id)) return null;
    const others = cells.filter((c) => c.id !== id && !skip.has(c.id));
    if (!others.length) return null;
    const x0 = del.x;
    const x1 = del.x + del.w;
    const y0 = del.y;
    const y1 = del.y + del.h;
    const tiles = (cs, key, len, lo, hi) => {
      if (!cs.length) return false;
      let cursor = lo;
      for (const c of cs) {
        if (!same(c[key], cursor)) return false;
        cursor = c[key] + c[len];
      }
      return same(cursor, hi);
    };
    const tries = [
      () => {
        const cs = others
          .filter((c) => same(c.x + c.w, x0) && c.y >= y0 - EPS && c.y + c.h <= y1 + EPS)
          .sort((p, q) => p.y - q.y);
        return (
          tiles(cs, "y", "h", y0, y1) &&
          cs.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w + del.w, h: c.h }))
        );
      },
      () => {
        const cs = others
          .filter((c) => same(c.x, x1) && c.y >= y0 - EPS && c.y + c.h <= y1 + EPS)
          .sort((p, q) => p.y - q.y);
        return (
          tiles(cs, "y", "h", y0, y1) &&
          cs.map((c) => ({ id: c.id, x: x0, y: c.y, w: c.w + del.w, h: c.h }))
        );
      },
      () => {
        const cs = others
          .filter((c) => same(c.y + c.h, y0) && c.x >= x0 - EPS && c.x + c.w <= x1 + EPS)
          .sort((p, q) => p.x - q.x);
        return (
          tiles(cs, "x", "w", x0, x1) &&
          cs.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h + del.h }))
        );
      },
      () => {
        const cs = others
          .filter((c) => same(c.y, y1) && c.x >= x0 - EPS && c.x + c.w <= x1 + EPS)
          .sort((p, q) => p.x - q.x);
        return (
          tiles(cs, "x", "w", x0, x1) &&
          cs.map((c) => ({ id: c.id, x: c.x, y: y0, w: c.w, h: c.h + del.h }))
        );
      },
    ];
    for (const t of tries) {
      const updates = t();
      if (updates) return { deletes: [id], updates };
    }
    return null;
  }

  // Port of app.panel.fit_cells_to_panel: where the composer draws each cell
  // on a target display (scale to the layout's bounding box, turn 90° when
  // the orientation differs, keep the status bar strip on its own edge).
  function fitImpl(coords, tw, th) {
    let dw = Math.max(...coords.map(([x, , w]) => x + w));
    let dh = Math.max(...coords.map(([, y, , h]) => y + h));
    if (dw <= 0 || dh <= 0) return coords.slice();
    if (dw >= dh !== tw >= th) {
      coords = coords.map(([x, y, w, h]) => [dh - y - h, x, h, w]);
      [dw, dh] = [dh, dw];
    }
    const sx = tw / dw;
    const sy = th / dh;
    return coords.map(([x, y, w, h]) => {
      const nx = Math.max(0, Math.min(tw - 1, pyRound(x * sx)));
      const ny = Math.max(0, Math.min(th - 1, pyRound(y * sy)));
      const nw = Math.max(1, Math.min(tw - nx, pyRound(w * sx)));
      const nh = Math.max(1, Math.min(th - ny, pyRound(h * sy)));
      return [nx, ny, nw, nh];
    });
  }

  // The status bar strip: a row across the top, or a column down the left
  // or right edge, read from the shape of its cell (app.panel.strip_side).
  function stripSide(c) {
    if (c.w >= c.h) return "top";
    return c.x <= 0 ? "left" : "right";
  }

  function stripInfo(cells, tw, th, stripId) {
    const idx = stripId ? cells.findIndex((c) => c.id === stripId) : -1;
    if (idx < 0) return null;
    const strip = cells[idx];
    const side = stripSide(strip);
    const others = cells.filter((_, i) => i !== idx);
    const xOff = side === "left" ? Math.max(0, strip.x + strip.w) : 0;
    const yOff = side === "top" ? Math.max(0, strip.y + strip.h) : 0;
    const shifted = others.map((c) => [Math.max(0, c.x - xOff), Math.max(0, c.y - yOff), c.w, c.h]);
    let dw;
    let dh;
    if (shifted.length) {
      dw = Math.max(...shifted.map(([x, , w]) => x + w));
      dh = Math.max(...shifted.map(([, y, , h]) => y + h));
    } else {
      dw = Math.max(strip.w, 1);
      dh = Math.max(strip.h, 1);
    }
    // The strip scales with the short side of the unshifted layout, as in
    // _fit_with_strip; the band beside it uses the shifted bounds. A column
    // on the right lies outside the other cells, so it is counted in.
    const bounds = side === "top" ? others : cells;
    const rawW = bounds.length ? Math.max(...bounds.map((c) => c.x + c.w)) : Math.max(strip.w, 1);
    const rawH = bounds.length ? Math.max(...bounds.map((c) => c.y + c.h)) : Math.max(strip.h, 1);
    const designShort = Math.min(rawW, rawH);
    const targetShort = Math.min(tw, th);
    const design = side === "top" ? strip.h : strip.w;
    let stripT =
      designShort <= 0 ? design : Math.max(1, pyRound((design * targetShort) / designShort));
    stripT = Math.min(stripT, Math.max(1, (side === "top" ? th : tw) - 1));
    return { idx, side, others, shifted, xOff, yOff, stripT, stripH: stripT, dw, dh };
  }

  // The band the other cells are fitted into: beside the strip, or the whole
  // display when the strip is drawn over them (overlay).
  function stripBand(s, tw, th, overlay) {
    if (overlay) return { x: 0, y: 0, w: tw, h: th };
    if (s.side === "top") return { x: 0, y: s.stripT, w: tw, h: Math.max(1, th - s.stripT) };
    const w = Math.max(1, tw - s.stripT);
    return { x: s.side === "left" ? s.stripT : 0, y: 0, w, h: th };
  }

  function fitCells(cells, tw, th, stripId, overlay) {
    if (!cells.length) return [];
    const s = stripInfo(cells, tw, th, stripId);
    let fitted;
    if (s) {
      const band = stripBand(s, tw, th, overlay);
      const rest = s.shifted.length
        ? fitImpl(s.shifted, band.w, band.h).map(([x, y, w, h]) => [x + band.x, y + band.y, w, h])
        : [];
      fitted = rest.slice();
      const own =
        s.side === "top"
          ? [0, 0, tw, s.stripT]
          : [s.side === "left" ? 0 : tw - s.stripT, 0, s.stripT, th];
      fitted.splice(s.idx, 0, own);
    } else {
      fitted = fitImpl(
        cells.map((c) => [c.x, c.y, c.w, c.h]),
        tw,
        th
      );
    }
    return cells.map((c, i) => ({
      id: c.id,
      x: fitted[i][0],
      y: fitted[i][1],
      w: fitted[i][2],
      h: fitted[i][3],
    }));
  }

  // Linear map between stored px and a target display's px, per axis, for
  // the cells beside the status bar. rotated = the composer turns this layout
  // 90° on this display, so dragging there can't map back to stored px.
  function axisMap(cells, tw, th, stripId, overlay) {
    const s = stripInfo(cells, tw, th, stripId);
    if (s) {
      const band = stripBand(s, tw, th, overlay);
      if (!s.shifted.length)
        return {
          rotated: false,
          x: {
            s0: s.xOff,
            s1: s.xOff + (s.side === "top" ? s.dw : 1),
            f0: band.x,
            f1: band.x + band.w,
          },
          y: {
            s0: s.yOff,
            s1: s.yOff + (s.side === "top" ? 1 : s.dh),
            f0: band.y,
            f1: band.y + band.h,
          },
        };
      return {
        rotated: s.dw >= s.dh !== band.w >= band.h,
        x: { s0: s.xOff, s1: s.xOff + s.dw, f0: band.x, f1: band.x + band.w },
        y: { s0: s.yOff, s1: s.yOff + s.dh, f0: band.y, f1: band.y + band.h },
      };
    }
    const own = cells.length ? cells : [{ x: 0, y: 0, w: tw, h: th }];
    const dw = Math.max(...own.map((c) => c.x + c.w));
    const dh = Math.max(...own.map((c) => c.y + c.h));
    return {
      rotated: dw >= dh !== tw >= th,
      x: { s0: 0, s1: dw, f0: 0, f1: tw },
      y: { s0: 0, s1: dh, f0: 0, f1: th },
    };
  }
  const toFitted = (ax, v) => ax.f0 + ((v - ax.s0) * (ax.f1 - ax.f0)) / (ax.s1 - ax.s0 || 1);
  const toStored = (ax, v) => ax.s0 + ((v - ax.f0) * (ax.s1 - ax.s0)) / (ax.f1 - ax.f0 || 1);

  // Smallest cell side while dragging or splitting: 6% of the axis, at least
  // 8 px (the classic editor's step).
  const minSizeFor = (axisLen) => Math.max(8, Math.round(axisLen * 0.06));

  window.EV2PreviewGeom = {
    edgeGroups,
    edgeLimits,
    applyEdge,
    snapPos,
    split,
    removeMerge,
    fitCells,
    axisMap,
    toFitted,
    toStored,
    minSizeFor,
    pyRound,
    SNAP_FRACTIONS: SNAP_FRACTIONS.map(([f]) => f),
  };
})();

(function () {
  "use strict";
  const G = window.EV2PreviewGeom;
  const root = document.querySelector("[data-ev2-preview]");
  if (!root || !G || root.dataset.ev2pvBound) return;
  root.dataset.ev2pvBound = "1";

  const q = (sel, el) => (el || root).querySelector(sel);
  const make = (tag, cls) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    return el;
  };
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
  const emit = (name, detail) => document.dispatchEvent(new CustomEvent(name, { detail }));
  const pct = (v) => `${v}%`;

  function readData(scope) {
    const el = scope.querySelector("[data-ev2pv-data]");
    if (!el) return null;
    let out;
    try {
      out = JSON.parse(el.textContent);
    } catch {
      return null;
    }
    // Display colour mode per shape: the server's data-gamut / data-grey-levels
    // (same macro as the classic editor) win over the JSON copy.
    (out.groups || []).forEach((g) => {
      const c = scope.querySelector(`[data-ev2pv-color="${CSS.escape(String(g.key))}"]`);
      if (!c) return;
      if (c.dataset.gamut) g.gamut = c.dataset.gamut;
      const lv = Number(c.dataset.greyLevels);
      if (Number.isFinite(lv)) g.greyLevels = lv;
    });
    return out;
  }

  let data = readData(root);
  if (!data) return;

  const store = {
    get(k) {
      try {
        return sessionStorage.getItem(k);
      } catch {
        return null;
      }
    },
    set(k, v) {
      try {
        sessionStorage.setItem(k, v);
      } catch {
        /* best effort */
      }
    },
  };
  const TAB_KEY = `tesserae:ev2pv-tab:${data.pageId}`;
  const MODE_KEY = "tesserae:ev2pv-mode";

  const state = {
    group: 0,
    mode: store.get(MODE_KEY) === "panel" ? "panel" : "live",
    zoom: "1",
    snap: null, // {cols, rows}
    selected: null, // the selected cell (direct.js): handles and toolbar
    focused: null, // the cell whose row is under the pointer on the left
    drag: null,
    saving: false,
    // A new dashboard that hasn't reached the layout step: a screen-sized
    // placeholder instead of the panel-pixel render (steps.js decides).
    placeholder: Boolean(window.EV2 && window.EV2.placeholder),
  };
  const frames = []; // per group: {wrap, canvas, iframe, img, throbber, overlay, loaded, stale}

  const hintEl = q("[data-ev2pv-hint]");
  const statusEl = q("[data-ev2pv-status]");
  const tabsEl = q("[data-ev2pv-tabs]");
  const groupsEl = q("[data-ev2pv-groups]");

  const sbId = () => data.statusBarCellId || null;
  // The status bar is drawn over the cells, which take the whole display.
  const sbOver = () => Boolean(data.statusBarOverlay);
  const group = () => data.groups[state.group] || data.groups[0];
  const frame = () => frames[state.group];
  const cellIndex = (id) => data.cells.findIndex((c) => c.id === id);
  // Cell numbers match the steps list: 1..N in page order, status bar skipped.
  const cellNumber = (id) =>
    data.cells.filter((c) => c.id !== sbId()).findIndex((c) => c.id === id) + 1;
  const cellName = (c) => (c.plugin ? data.widgetNames[c.plugin] || c.plugin : "Empty");

  let statusTimer = null;
  function setStatus(text, sticky) {
    clearTimeout(statusTimer);
    statusEl.textContent = text || "";
    statusEl.classList.toggle("is-error", Boolean(sticky));
    if (text && !sticky) statusTimer = setTimeout(() => (statusEl.textContent = ""), 2500);
  }

  // ------------------------------------------------------------------ frames
  function groupSig(groups) {
    return (groups || [])
      .map((g) => [g.key, g.kind, g.gamut, g.greyLevels, (g.deviceIds || []).join(",")].join("/"))
      .join("|");
  }

  function composeUrl(g, fresh) {
    // No preview=1: that adds the classic editor's number tags and click
    // shims inside the frame; here the overlay draws those.
    const u = new URL(data.urls.compose, location.origin);
    u.searchParams.set("w", String(g.w));
    u.searchParams.set("h", String(g.h));
    if (g.deviceIds && g.deviceIds.length) u.searchParams.set("device_id", g.deviceIds[0]);
    if (data.version) u.searchParams.set("v", data.version);
    if (fresh) u.searchParams.set("fresh", "1");
    // Show-when rules (rules.js): preview ruled tiles as shown / otherwise.
    const rulesMode = window.EV2Rules ? window.EV2Rules.previewParam() : "";
    if (rulesMode) u.searchParams.set("rules", rulesMode);
    u.searchParams.set("_t", String(Date.now()));
    return u.pathname + u.search;
  }

  const ro =
    typeof ResizeObserver === "undefined"
      ? null
      : new ResizeObserver((entries) => {
          entries.forEach((e) => {
            const f = frames.find((x) => x.canvas === e.target);
            if (f) fitFrame(f);
          });
        });

  function fitFrame(f) {
    const w = f.canvas.clientWidth;
    if (!w) return;
    f.iframe.style.transform = `scale(${w / f.g.w})`;
  }

  function setPanelZoom() {
    const native = state.mode === "panel" && state.zoom !== "fit";
    root.classList.toggle("is-panel-native", native);
    root.querySelectorAll("[data-ev2pv-zoom]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.ev2pvZoom === state.zoom));
    });
    frames.forEach((f) => {
      f.canvas.style.width = native ? `${f.g.w * Number(state.zoom)}px` : "";
      f.canvas.parentElement.style.width = native ? "max-content" : "";
      fitFrame(f);
    });
  }

  function buildGroups() {
    if (ro) ro.disconnect();
    frames.forEach((f) => clearPanelPoll(f));
    frames.length = 0;
    groupsEl.replaceChildren();
    data.groups.forEach((g, i) => {
      const wrap = make("div", "ev2pv-group");
      wrap.dataset.groupKey = g.key;
      wrap.style.setProperty("--ev2pv-ar", String(g.w / g.h));
      wrap.style.setProperty("--ev2pv-pixel-w", `${g.w}px`);
      wrap.hidden = i !== state.group;
      wrap.classList.toggle("is-placeholder", state.placeholder);
      const stage = make("div", "ev2pv-stage");
      const bezel = make("div", `ev2pv-bezel ev2pv-bezel--${g.kind}`);
      const canvas = make("div", "ev2pv-canvas");
      canvas.style.aspectRatio = `${g.w} / ${g.h}`;
      if (g.gamut) canvas.dataset.gamut = g.gamut;
      if (g.greyLevels) canvas.dataset.greyLevels = String(g.greyLevels);
      const iframe = make("iframe", "ev2pv-iframe");
      iframe.title = `Preview at ${g.w} × ${g.h}`;
      iframe.setAttribute("sandbox", "allow-scripts allow-same-origin");
      iframe.setAttribute("inert", ""); // the overlay owns every click and key
      iframe.tabIndex = -1;
      iframe.style.width = `${g.w}px`;
      iframe.style.height = `${g.h}px`;
      const img = make("img", "ev2pv-panel-img");
      img.alt = `What the panel shows at ${g.w} × ${g.h}`;
      img.dataset.deviceQuantised = "";
      img.hidden = true;
      const throbber = make("div", "ev2pv-throbber");
      throbber.hidden = true;
      throbber.setAttribute("aria-hidden", "true");
      throbber.innerHTML = '<i class="ph ph-circle-notch"></i>';
      const overlay = make("div", "ev2pv-overlay");
      overlay.dataset.ev2pvOverlay = "";
      const ph = make("div", "ev2pv-ph");
      ph.textContent = "Your dashboard appears here.";
      canvas.append(iframe, img, throbber, overlay, ph);
      bezel.append(canvas);
      stage.append(bezel);
      const cap = make("p", "ev2pv-cap");
      const dims = make("b");
      dims.textContent = `${g.w} × ${g.h}`;
      const label = make("span");
      label.textContent = g.label;
      cap.append(dims, label);
      wrap.append(stage, cap);
      groupsEl.append(wrap);
      const f = {
        g,
        wrap,
        canvas,
        iframe,
        img,
        throbber,
        overlay,
        loaded: false,
        stale: true,
        panelGen: 0,
        panelTimer: null,
      };
      frames.push(f);
      if (ro) ro.observe(canvas);
      bindOverlay(f);
    });
  }
  if (!ro) window.addEventListener("resize", () => frames.forEach(fitFrame));

  // Each cell's widget data as the frame got it (data-data on .cell), for
  // editor-side status lines (status.js). Same-origin, so read it directly.
  function emitFrameData(f) {
    let doc;
    try {
      doc = f.iframe.contentDocument;
    } catch {
      return;
    }
    if (!doc) return;
    const cells = [];
    doc.querySelectorAll(".cell[data-cell-id]").forEach((el) => {
      let cellData = null;
      try {
        cellData = JSON.parse(el.dataset.data || "null");
      } catch {
        cellData = null;
      }
      cells.push({ id: el.dataset.cellId, plugin: el.dataset.plugin || "", data: cellData });
    });
    const src = new URL(f.iframe.src, location.origin);
    src.searchParams.delete("fresh");
    emit("ev2:frame-data", { cells, src: src.pathname + src.search });
  }

  function loadFrame(f, opts) {
    const fresh = Boolean(opts && opts.fresh);
    const blank = Boolean(opts && opts.blank);
    f.stale = false;
    f.throbber.hidden = false;
    if (f.loaded) f.iframe.classList.add("is-loading");
    const go = () => {
      f.iframe.addEventListener(
        "load",
        () => {
          f.loaded = true;
          f.iframe.classList.remove("is-loading");
          if (state.mode !== "panel") f.throbber.hidden = true;
          emitFrameData(f);
        },
        { once: true }
      );
      f.iframe.src = composeUrl(f.g, fresh);
    };
    if (blank && f.loaded) {
      // about:blank first so the browser drops the old document and every
      // widget timer in it before the fresh one loads.
      f.iframe.addEventListener("load", go, { once: true });
      f.iframe.src = "about:blank";
    } else {
      go();
    }
    if (state.mode === "panel") loadPanel(f);
  }

  // "As the panel shows it": the server quantises + dithers the render to the
  // panel's palette. It answers 202 while that render runs, so poll.
  function clearPanelPoll(f) {
    if (f.panelTimer) clearTimeout(f.panelTimer);
    f.panelTimer = null;
  }
  function loadPanel(f) {
    clearPanelPoll(f);
    const gen = ++f.panelGen;
    const u = new URL(data.urls.panel, location.origin);
    if (f.g.deviceIds && f.g.deviceIds.length) u.searchParams.set("device", f.g.deviceIds[0]);
    u.searchParams.set("w", String(f.g.w));
    u.searchParams.set("h", String(f.g.h));
    u.searchParams.set("_t", String(Date.now()));
    const url = u.pathname + u.search;
    f.throbber.hidden = false;
    if (!f.img.getAttribute("src")) f.img.classList.add("is-pending");
    let tries = 0;
    const live = () => state.mode === "panel" && f.panelGen === gen;
    const attempt = () => {
      if (!live()) return;
      fetch(url, { cache: "no-store", credentials: "same-origin" })
        .then((r) => {
          if (!live()) return;
          if (r.status === 200) {
            f.img.onload = () => {
              if (!live()) return;
              f.throbber.hidden = true;
              f.img.classList.remove("is-pending");
            };
            f.img.onerror = () => live() && (f.throbber.hidden = true);
            f.img.src = url;
          } else if (r.status === 202 && tries++ < 40) {
            f.panelTimer = setTimeout(attempt, 500);
          } else {
            f.throbber.hidden = true;
            setStatus("Couldn't render what the panel shows. Try Live.", true);
          }
        })
        .catch(() => {
          if (live()) f.throbber.hidden = true;
        });
    };
    attempt();
  }

  function setMode(mode) {
    state.mode = mode === "panel" ? "panel" : "live";
    store.set(MODE_KEY, state.mode);
    root.querySelectorAll("[data-ev2pv-mode]").forEach((b) => {
      b.setAttribute("aria-pressed", String(b.dataset.ev2pvMode === state.mode));
    });
    frames.forEach((f) => {
      clearPanelPoll(f);
      f.panelGen++;
      const panel = state.mode === "panel";
      f.iframe.hidden = panel;
      f.img.hidden = !panel;
      if (!panel) {
        f.img.removeAttribute("src");
        f.throbber.hidden = f.loaded || f.stale;
      }
    });
    root.classList.toggle("is-panel", state.mode === "panel");
    q("[data-ev2pv-panel-controls]").hidden = state.mode !== "panel";
    setPanelZoom();
    if (state.mode === "panel") loadPanel(frame());
  }

  let reloadTimer = null;
  function reload(opts) {
    clearTimeout(reloadTimer);
    frames.forEach((f) => (f.stale = true));
    const f = frame();
    if (f) loadFrame(f, opts);
  }
  // Coalesce bursts of ev2:saved into one reload.
  function reloadSoon() {
    clearTimeout(reloadTimer);
    reloadTimer = setTimeout(() => reload(), 120);
  }

  // Long sessions: widget timers in the composer accumulate memory (see
  // editor.js). Start the visible preview from a blank document every hour.
  setInterval(
    () => {
      if (!document.hidden && !state.drag) reload({ blank: true });
    },
    60 * 60 * 1000
  );

  // ------------------------------------------------------------------ tabs
  function renderTabs() {
    const many = data.groups.length > 1;
    tabsEl.hidden = !many;
    tabsEl.replaceChildren();
    if (!many) return;
    data.groups.forEach((g, i) => {
      const b = make("button");
      b.type = "button";
      b.dataset.ev2pvTab = g.key;
      b.setAttribute("aria-pressed", String(i === state.group));
      b.append(document.createTextNode(`${g.label} `));
      const dims = make("span", "ev2pv-tab-dims");
      dims.textContent = `${g.w}×${g.h}`;
      b.append(dims);
      tabsEl.append(b);
    });
  }

  function setTab(key) {
    let i =
      typeof key === "number"
        ? key
        : data.groups.findIndex((g) => g.key === String(key) || `${g.w}x${g.h}` === String(key));
    if (!(i >= 0 && i < data.groups.length)) i = 0;
    if (state.drag) return;
    state.group = i;
    store.set(TAB_KEY, data.groups[i].key);
    frames.forEach((f, k) => (f.wrap.hidden = k !== i));
    renderTabs();
    const f = frame();
    if (f.stale || !f.loaded) loadFrame(f);
    else if (state.mode === "panel" && !f.img.getAttribute("src")) loadPanel(f);
    fitFrame(f);
    renderOverlay();
  }

  // ------------------------------------------------------------------ overlay
  // The tiles over the render: one button per cell, the lines between them
  // (drag to resize, + to add a cell there), and for the selected cell a
  // handle on each edge and corner that can move, its size, and a small
  // toolbar.
  function axisLen(map, axis) {
    return map[axis].s1 - map[axis].s0;
  }
  const direct = () => (window.EV2 && window.EV2.direct) || null;
  const clickWord = () =>
    window.matchMedia && window.matchMedia("(hover: none)").matches ? "Tap" : "Click";

  function hint() {
    const f = frame();
    let text;
    if (state.placeholder || !data.cells.length) text = "Pick a layout to split the screen.";
    else if (f && f.map && f.map.rotated) {
      const flat = data.groups.find(
        (g) => !G.axisMap(data.cells, g.w, g.h, sbId(), sbOver()).rotated
      );
      text = flat
        ? `This display is turned the other way. Resize and move cells on the ${flat.w}×${flat.h} tab.`
        : `${clickWord()} a cell to edit its widget.`;
    } else if (state.selected)
      text = "Drag the handles to resize, or drag the cell onto another to move it. Esc lets go.";
    else
      text = `${clickWord()} a cell to select it. Drag a cell onto another to move it, or use + between two cells to add one.`;
    hintEl.textContent = text;
  }

  function focusKey(el) {
    return el && el.dataset ? el.dataset.fk || null : null;
  }

  // Grid units and display pixels of a cell, for its size label.
  function sizeText(c, r, map) {
    const fmt = (v) => String(Math.round(v * 10) / 10);
    const px = `${Math.round(r.w)} × ${Math.round(r.h)} px`;
    if (!state.snap || !map) return px;
    const cw = axisLen(map, "x") / state.snap.cols;
    const ch = axisLen(map, "y") / state.snap.rows;
    return `${fmt(c.w / cw)} × ${fmt(c.h / ch)} · ${px}`;
  }

  function place(node, r, g) {
    node.style.left = pct((r.x / g.w) * 100);
    node.style.top = pct((r.y / g.h) * 100);
    node.style.width = pct((r.w / g.w) * 100);
    node.style.height = pct((r.h / g.h) * 100);
  }

  // The lines on each side of cell ``id`` that can move: {left, right, top, bottom}.
  function sidesOf(id, edges) {
    const out = {};
    edges.forEach((e) => {
      if (e.dir === "v" && e.a.includes(id)) out.right = e;
      if (e.dir === "v" && e.b.includes(id)) out.left = e;
      if (e.dir === "h" && e.a.includes(id)) out.bottom = e;
      if (e.dir === "h" && e.b.includes(id)) out.top = e;
    });
    return out;
  }

  const SIDE_WORD = { left: "Left", right: "Right", top: "Top", bottom: "Bottom" };

  function handles(c, r, g, edges) {
    const sides = sidesOf(c.id, edges);
    const nodes = [];
    const n = cellNumber(c.id);
    const add = (key, list, focusable) => {
      if (list.some((e) => !e)) return;
      const h = make("div", `ev2pv-handle ev2pv-handle--${key}`);
      h.dataset.fk = `handle:${key}`;
      h._edges = list;
      h.style.left = pct(
        ((r.x + (key.includes("r") ? r.w : key.includes("l") ? 0 : r.w / 2)) / g.w) * 100
      );
      h.style.top = pct(
        ((r.y + (key.includes("b") ? r.h : key.includes("t") ? 0 : r.h / 2)) / g.h) * 100
      );
      if (focusable) {
        const e = list[0];
        const ax = e.dir === "v" ? frame().map.x : frame().map.y;
        h.tabIndex = 0;
        h.setAttribute("role", "separator");
        h.setAttribute("aria-orientation", e.dir === "v" ? "vertical" : "horizontal");
        h.setAttribute(
          "aria-label",
          `${SIDE_WORD[{ l: "left", r: "right", t: "top", b: "bottom" }[key]]} edge of cell ${n}. Arrow keys resize, Shift for bigger steps`
        );
        h.setAttribute("aria-valuenow", String(Math.round(G.toFitted(ax, e.pos))));
      } else {
        h.setAttribute("aria-hidden", "true");
      }
      h.title = "Drag to resize";
      nodes.push(h);
    };
    add("l", [sides.left], true);
    add("r", [sides.right], true);
    add("t", [sides.top], true);
    add("b", [sides.bottom], true);
    add("tl", [sides.left, sides.top], false);
    add("tr", [sides.right, sides.top], false);
    add("bl", [sides.left, sides.bottom], false);
    add("br", [sides.right, sides.bottom], false);
    return nodes;
  }

  function selBar(c, r, g) {
    const bar = make("div", "ev2pv-selbar");
    bar.setAttribute("role", "toolbar");
    bar.setAttribute("aria-label", `Cell ${cellNumber(c.id)}`);
    bar.style.left = pct(((r.x + r.w) / g.w) * 100);
    bar.style.top = pct((r.y / g.h) * 100);
    const btn = (act, icon, title) => {
      const b = make("button");
      b.type = "button";
      b.dataset.fk = `act:${act}`;
      b.dataset.ev2pvAct = act;
      b.innerHTML = `<i class="ph ph-${icon}" aria-hidden="true"></i>`;
      b.setAttribute("aria-label", title);
      b.title = title;
      return b;
    };
    if (c.plugin) bar.append(btn("duplicate", "copy-simple", "Duplicate (⌘D)"));
    bar.append(
      btn("remove", "trash", c.plugin ? "Remove widget (Delete)" : "Remove empty space (Delete)")
    );
    return bar;
  }

  function renderOverlay() {
    const f = frame();
    if (!f) return;
    const g = f.g;
    const sb = sbId();
    const keepFocus = f.overlay.contains(document.activeElement)
      ? focusKey(document.activeElement)
      : null;
    const cells = data.cells;
    const fitted = G.fitCells(cells, g.w, g.h, sb, sbOver());
    const map = G.axisMap(cells, g.w, g.h, sb, sbOver());
    f.map = map;
    f.fitted = fitted;
    const editable = !map.rotated;
    if (state.selected && cellIndex(state.selected) < 0) state.selected = null;
    const edges =
      editable && cells.length > 1 ? G.edgeGroups(cells, { exclude: sb ? [sb] : [] }) : [];

    const nodes = [];
    let selNodes = [];
    cells.forEach((c, i) => {
      const r = fitted[i];
      const isSb = c.id === sb;
      const b = make("button", "ev2pv-cell");
      b.type = "button";
      b.dataset.cellId = c.id;
      b.dataset.fk = `cell:${c.id}`;
      place(b, r, g);
      if (isSb) b.classList.add("is-statusbar");
      if (isSb && sbOver()) b.classList.add("is-overlay");
      if (!c.plugin) b.classList.add("is-empty");
      const selected = state.selected === c.id;
      b.classList.toggle("is-selected", selected);
      b.classList.toggle("is-focused", !selected && state.focused === c.id);
      b.setAttribute("aria-pressed", String(selected));
      const name = isSb ? "Status bar" : cellName(c);
      b.setAttribute("aria-label", isSb ? name : `Cell ${cellNumber(c.id)}, ${name}`);
      if (!isSb) {
        const badge = make("span", "ev2pv-badge");
        badge.textContent = String(cellNumber(c.id));
        badge.setAttribute("aria-hidden", "true");
        b.append(badge);
      }
      nodes.push(b);
      if (!c.plugin && !isSb) {
        const add = make("button", "ev2pv-addw");
        add.type = "button";
        add.dataset.fk = `addw:${c.id}`;
        add.dataset.ev2pvAddw = c.id;
        add.innerHTML = '<i class="ph ph-plus" aria-hidden="true"></i>';
        add.append(document.createTextNode("Add widget"));
        add.style.left = pct(((r.x + r.w / 2) / g.w) * 100);
        add.style.top = pct(((r.y + r.h / 2) / g.h) * 100);
        nodes.push(add);
      }
      if (selected && !isSb) {
        const size = make("span", "ev2pv-size");
        size.dataset.ev2pvSize = "";
        size.textContent = sizeText(c, r, map);
        size.style.left = pct((r.x / g.w) * 100);
        size.style.top = pct(((r.y + r.h) / g.h) * 100);
        selNodes.push(size);
        if (editable) selNodes = selNodes.concat(handles(c, r, g, edges), [selBar(c, r, g)]);
      }
    });

    edges.forEach((e) => nodes.push(edgeNode(e, map, g)));
    // The selection draws over the lines.
    nodes.push(...selNodes);

    f.overlay.replaceChildren(...nodes);
    f.overlay.classList.toggle("is-rotated", !editable);
    f.overlay.classList.toggle("has-selection", Boolean(state.selected));
    paintGrid(f);
    hint();
    if (keepFocus) {
      const again = f.overlay.querySelector(`[data-fk="${CSS.escape(keepFocus)}"]`);
      if (again) again.focus({ preventScroll: true });
    }
  }

  function paintGrid(f) {
    const on = Boolean(state.drag && state.snap && f.map && !f.map.rotated);
    f.overlay.classList.toggle("has-grid", on);
    if (!on) {
      f.overlay.style.removeProperty("--ev2pv-grid-x");
      f.overlay.style.removeProperty("--ev2pv-grid-y");
      f.overlay.style.removeProperty("--ev2pv-grid-top");
      f.overlay.style.removeProperty("--ev2pv-grid-left");
      f.overlay.style.removeProperty("--ev2pv-grid-right");
      return;
    }
    // The grid covers the band the cells live in: under a status bar across
    // the top, beside one down a side.
    const top = (f.map.y.f0 / f.g.h) * 100;
    const bandW = ((f.map.x.f1 - f.map.x.f0) / f.g.w) * 100;
    const bandH = ((f.map.y.f1 - f.map.y.f0) / f.g.h) * 100;
    f.overlay.style.setProperty("--ev2pv-grid-left", pct((f.map.x.f0 / f.g.w) * 100));
    f.overlay.style.setProperty("--ev2pv-grid-right", pct(100 - (f.map.x.f1 / f.g.w) * 100));
    f.overlay.style.setProperty("--ev2pv-grid-x", pct(bandW / state.snap.cols));
    f.overlay.style.setProperty("--ev2pv-grid-y", pct(bandH / state.snap.rows));
    f.overlay.style.setProperty("--ev2pv-grid-top", pct(top));
  }

  function edgeLabel(e) {
    const names = (ids) => ids.map((id) => cellNumber(id)).join(", ");
    return e.dir === "v"
      ? `Line between cells ${names(e.a)} and ${names(e.b)}. Arrow keys move it left or right`
      : `Line between cells ${names(e.a)} and ${names(e.b)}. Arrow keys move it up or down`;
  }

  function placeEdgeNode(node, e, map, g) {
    if (e.dir === "v") {
      node.style.left = pct((G.toFitted(map.x, e.pos) / g.w) * 100);
      node.style.top = pct((G.toFitted(map.y, e.s0) / g.h) * 100);
      node.style.height = pct(((G.toFitted(map.y, e.s1) - G.toFitted(map.y, e.s0)) / g.h) * 100);
    } else {
      node.style.top = pct((G.toFitted(map.y, e.pos) / g.h) * 100);
      node.style.left = pct((G.toFitted(map.x, e.s0) / g.w) * 100);
      node.style.width = pct(((G.toFitted(map.x, e.s1) - G.toFitted(map.x, e.s0)) / g.w) * 100);
    }
  }

  function readout(e, pos, map, label) {
    const ax = e.dir === "v" ? map.x : map.y;
    const px = Math.round(G.toFitted(ax, pos));
    return label ? `${px} px · ${label}` : `${px} px`;
  }

  // A + on the line between each pair of cells that face each other: it
  // splits the bigger of the two and puts the new cell against the line.
  function plusButtons(e) {
    const byId = new Map(data.cells.map((c) => [c.id, c]));
    const out = [];
    const span = e.s1 - e.s0 || 1;
    e.a.forEach((aid) => {
      e.b.forEach((bid) => {
        const a = byId.get(aid);
        const b = byId.get(bid);
        if (!a || !b) return;
        const [a0, a1] = e.dir === "v" ? [a.y, a.y + a.h] : [a.x, a.x + a.w];
        const [b0, b1] = e.dir === "v" ? [b.y, b.y + b.h] : [b.x, b.x + b.w];
        const lo = Math.max(a0, b0);
        const hi = Math.min(a1, b1);
        if (hi - lo < 1) return;
        const host = a.w * a.h >= b.w * b.h ? a : b;
        const side =
          host === a ? (e.dir === "v" ? "right" : "bottom") : e.dir === "v" ? "left" : "top";
        const size = e.dir === "v" ? host.w : host.h;
        const len = axisLen(frame().map, e.dir === "v" ? "x" : "y");
        if (size < 2 * G.minSizeFor(len)) return;
        const p = make("button", "ev2pv-plus");
        // The selected cell's middle handle sits on this spot: step aside.
        if (state.selected === aid || state.selected === bid) p.classList.add("is-aside");
        p.type = "button";
        p.dataset.fk = `plus:${aid}:${bid}`;
        p.dataset.ev2pvPlus = host.id;
        p.dataset.side = side;
        p.innerHTML = '<i class="ph-bold ph-plus" aria-hidden="true"></i>';
        p.setAttribute(
          "aria-label",
          `Add a cell between cells ${cellNumber(aid)} and ${cellNumber(bid)}`
        );
        p.title = "Add a cell here";
        const mid = (((lo + hi) / 2 - e.s0) / span) * 100;
        if (e.dir === "v") p.style.top = pct(mid);
        else p.style.left = pct(mid);
        out.push(p);
      });
    });
    return out;
  }

  function edgeNode(e, map, g) {
    const node = make("div", `ev2pv-edge ev2pv-edge--${e.dir}`);
    node.dataset.fk = `edge:${e.dir}:${e.a[0]}:${e.b[0]}`;
    node.tabIndex = 0;
    node.setAttribute("role", "separator");
    node.setAttribute("aria-orientation", e.dir === "v" ? "vertical" : "horizontal");
    node.setAttribute("aria-label", edgeLabel(e));
    const ax = e.dir === "v" ? map.x : map.y;
    node.setAttribute("aria-valuemin", String(Math.round(G.toFitted(ax, ax.s0))));
    node.setAttribute("aria-valuemax", String(Math.round(G.toFitted(ax, ax.s1))));
    node.setAttribute("aria-valuenow", String(Math.round(G.toFitted(ax, e.pos))));
    node.title = "Drag to resize";
    placeEdgeNode(node, e, map, g);
    const px = make("span", "ev2pv-px");
    px.textContent = readout(e, e.pos, map);
    node.append(px, ...plusButtons(e));
    node._edge = e;
    node._edges = [e];
    return node;
  }

  function markFocus() {
    const f = frame();
    if (!f) return;
    f.overlay.querySelectorAll(".ev2pv-cell").forEach((b) => {
      const sel = state.selected === b.dataset.cellId;
      b.classList.toggle("is-selected", sel);
      b.classList.toggle("is-focused", !sel && state.focused === b.dataset.cellId);
      b.setAttribute("aria-pressed", String(sel));
    });
  }

  // ------------------------------------------------------------------ saving
  // A new layout goes through the editor's own state (direct.js), which keeps
  // it in the undo history. The pane on its own falls back to batch_cells.
  async function saveLayout(working, previous, label) {
    const d = direct();
    state.saving = true;
    root.classList.add("is-saving");
    try {
      if (d) {
        const boxes = working.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h }));
        const ok = await d.setLayout(boxes, label);
        if (!ok) {
          data.cells = previous;
          renderOverlay();
          reload();
        }
        return ok;
      }
      const moving = working.filter((c, i) => {
        const p = previous[i];
        return !p || p.x !== c.x || p.y !== c.y || p.w !== c.w || p.h !== c.h;
      });
      const updates = moving.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h }));
      const res = await fetch(data.urls.batch, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
        body: JSON.stringify({ updates }),
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      renderOverlay();
      reload();
      setStatus("Layout saved.");
      emit("ev2:layout-changed", { cells: data.cells.map((c) => ({ ...c })) });
      return true;
    } catch (err) {
      console.error("[ev2 preview] layout save failed:", err);
      data.cells = previous;
      renderOverlay();
      setStatus("Couldn't save the layout. Try again.", true);
      return false;
    } finally {
      state.saving = false;
      root.classList.remove("is-saving");
    }
  }

  // ------------------------------------------------------------------ live resize
  // One session per drag (pointer) or per burst of arrow keys, on a line, a
  // side handle (one line) or a corner handle (two). Pointer moves only
  // record the position; one rAF per frame writes styles to the moving cells
  // and the readouts. Layout is read once, at the start.
  function beginSession(f, node) {
    const g = f.g;
    const map = f.map;
    const rect = f.overlay.getBoundingClientRect();
    const lines = (node._edges || [node._edge]).map((e) => {
      const axis = e.dir === "v" ? "x" : "y";
      const ax = map[axis];
      const screenPerFitted = e.dir === "v" ? rect.width / g.w : rect.height / g.h;
      const screenPerStored = (screenPerFitted * (ax.f1 - ax.f0)) / (ax.s1 - ax.s0 || 1);
      const [lo, hi] = G.edgeLimits(data.cells, e, G.minSizeFor(ax.s1 - ax.s0));
      return {
        e,
        axis,
        ax,
        screenPerStored,
        threshold: 8 / (screenPerStored || 1),
        lo,
        hi,
        start: e.pos,
        pos: e.pos,
        label: null,
      };
    });
    const moving = new Set();
    lines.forEach((l) => [...l.e.a, ...l.e.b].forEach((id) => moving.add(id)));
    const cellNodes = new Map();
    f.overlay.querySelectorAll(".ev2pv-cell").forEach((b) => {
      if (moving.has(b.dataset.cellId)) cellNodes.set(b.dataset.cellId, b);
    });
    return {
      f,
      node,
      g,
      map,
      rect,
      lines,
      moving,
      before: data.cells,
      working: data.cells,
      cellNodes,
      pending: null,
      raf: 0,
      changed: false,
    };
  }

  // Where a line lands: on another cell's edge or middle when it is close
  // ("lines up"), else on the grid, else on ¼ ⅓ ½ ⅔ ¾.
  function snapLine(s, l, raw, free) {
    if (free) return { pos: clamp(Math.round(raw), l.lo, l.hi), label: null };
    const onLine = new Set([...l.e.a, ...l.e.b]);
    let best = null;
    s.before.forEach((c) => {
      if (onLine.has(c.id) || c.id === sbId()) return;
      const p0 = l.e.dir === "v" ? c.x : c.y;
      const len = l.e.dir === "v" ? c.w : c.h;
      [
        [p0, "lines up"],
        [p0 + len, "lines up"],
        [p0 + len / 2, "middle"],
      ].forEach(([t, word]) => {
        const d = Math.abs(raw - t);
        if (d <= l.threshold && t >= l.lo && t <= l.hi && (!best || d < best.d))
          best = { t, d, word };
      });
    });
    if (best) return { pos: Math.round(best.t), label: best.word };
    const grid = state.snap ? (l.e.dir === "v" ? state.snap.cols : state.snap.rows) : 0;
    return G.snapPos(raw, {
      lo: l.lo,
      hi: l.hi,
      r0: l.ax.s0,
      r1: l.ax.s1,
      threshold: l.threshold,
      grid,
    });
  }

  function paintSession(s, positions) {
    let same = true;
    positions.forEach((p, i) => {
      if (p.pos !== s.lines[i].pos || p.label !== s.lines[i].label) same = false;
    });
    if (same) return;
    let working = s.before;
    positions.forEach((p, i) => {
      const l = s.lines[i];
      l.pos = p.pos;
      l.label = p.label;
      working = G.applyEdge(working, l.e, p.pos);
    });
    s.working = working;
    s.changed = s.lines.some((l) => l.pos !== l.start);
    const sb = sbId();
    const fitted = G.fitCells(working, s.g.w, s.g.h, sb, sbOver());
    const geomOut = [];
    working.forEach((c, i) => {
      const n = s.cellNodes.get(c.id);
      geomOut.push(fitted[i]);
      if (n) place(n, fitted[i], s.g);
    });
    // The line being dragged follows; a handle's selection is redrawn.
    if (s.node.classList.contains("ev2pv-edge")) {
      const l = s.lines[0];
      const fp = (G.toFitted(l.ax, l.pos) / (l.e.dir === "v" ? s.g.w : s.g.h)) * 100;
      if (l.e.dir === "v") s.node.style.left = pct(fp);
      else s.node.style.top = pct(fp);
      s.node.setAttribute("aria-valuenow", String(Math.round(G.toFitted(l.ax, l.pos))));
      const px = s.node.querySelector(".ev2pv-px");
      if (px) px.textContent = readout(l.e, l.pos, s.map, l.label);
    }
    paintSelectionDuringDrag(s, fitted);
    // Let the composer reflow the moving cells in place (composer.js
    // applyGeom); the reload after the save settles charts.
    if (state.mode === "live" && s.f.loaded) {
      try {
        s.f.iframe.contentWindow.postMessage(
          { type: "tesserae-geom", srcW: s.g.w, srcH: s.g.h, cells: geomOut },
          location.origin
        );
      } catch {
        /* best effort */
      }
    }
  }

  // While a line moves: the selected cell's handles and size label follow.
  function paintSelectionDuringDrag(s, fitted) {
    const id = state.selected;
    if (!id) return;
    const i = s.working.findIndex((c) => c.id === id);
    if (i < 0) return;
    const r = fitted[i];
    const c = s.working[i];
    const size = s.f.overlay.querySelector("[data-ev2pv-size]");
    if (size) {
      const label = s.lines.map((l) => l.label).find(Boolean);
      size.textContent = sizeText(c, r, s.map) + (label ? ` · ${label}` : "");
      size.style.left = pct((r.x / s.g.w) * 100);
      size.style.top = pct(((r.y + r.h) / s.g.h) * 100);
    }
    s.f.overlay.querySelectorAll(".ev2pv-handle").forEach((h) => {
      const key = h.dataset.fk.split(":")[1];
      h.style.left = pct(
        ((r.x + (key.includes("r") ? r.w : key.includes("l") ? 0 : r.w / 2)) / s.g.w) * 100
      );
      h.style.top = pct(
        ((r.y + (key.includes("b") ? r.h : key.includes("t") ? 0 : r.h / 2)) / s.g.h) * 100
      );
    });
  }

  function endSession(s, commit) {
    state.drag = null;
    root.classList.remove("is-dragging");
    s.f.overlay.classList.remove("is-dragging");
    s.node.classList.remove("is-active");
    paintGrid(s.f);
    if (!commit || !s.changed) {
      data.cells = s.before;
      renderOverlay();
      if (commit === false && s.changed && s.f.loaded) reload(); // undo the live reflow
      return;
    }
    data.cells = s.working;
    renderOverlay();
    saveLayout(s.working, s.before, "Resize");
  }

  function onEdgePointerDown(ev, f, node) {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    if (state.saving || state.drag) return;
    ev.preventDefault();
    ev.stopPropagation();
    const s = beginSession(f, node);
    s.pointerId = ev.pointerId;
    s.x0 = ev.clientX;
    s.y0 = ev.clientY;
    state.drag = s;
    try {
      node.setPointerCapture(ev.pointerId);
    } catch {
      /* best effort */
    }
    node.classList.add("is-active");
    f.overlay.classList.add("is-dragging");
    root.classList.add("is-dragging");
    root.dataset.dragDir = s.lines[0].e.dir;
    paintGrid(f);

    const frameTick = () => {
      s.raf = 0;
      if (s.pending == null) return;
      const { x, y, free } = s.pending;
      s.pending = null;
      paintSession(
        s,
        s.lines.map((l) => {
          const delta = (l.e.dir === "v" ? x - s.x0 : y - s.y0) / (l.screenPerStored || 1);
          return snapLine(s, l, l.start + delta, free);
        })
      );
    };
    // Pressed on the + in the line: a press that doesn't move adds a cell,
    // a drag moves the line like anywhere else on it.
    const plus = ev.target.closest && ev.target.closest("[data-ev2pv-plus]");
    let travelled = 0;
    const move = (e) => {
      if (e.pointerId !== s.pointerId) return;
      travelled = Math.max(travelled, Math.hypot(e.clientX - s.x0, e.clientY - s.y0));
      s.pending = { x: e.clientX, y: e.clientY, free: e.altKey };
      if (!s.raf) s.raf = requestAnimationFrame(frameTick);
    };
    const finish = (commit) => (e) => {
      if (e && e.pointerId !== undefined && e.pointerId !== s.pointerId) return;
      node.removeEventListener("pointermove", move);
      node.removeEventListener("pointerup", up);
      node.removeEventListener("pointercancel", cancel);
      document.removeEventListener("keydown", esc, true);
      if (s.raf) cancelAnimationFrame(s.raf);
      s.raf = 0;
      if (plus && travelled < 4) {
        endSession(s, false);
        if (commit) emit("ev2:add", { cell: plus.dataset.ev2pvPlus, side: plus.dataset.side });
        return;
      }
      if (commit && s.pending != null) frameTick();
      endSession(s, commit);
    };
    const up = finish(true);
    const cancel = finish(false);
    const esc = (e) => {
      if (e.key !== "Escape") return;
      e.preventDefault();
      e.stopPropagation();
      cancel({});
    };
    node.addEventListener("pointermove", move);
    node.addEventListener("pointerup", up);
    node.addEventListener("pointercancel", cancel);
    document.addEventListener("keydown", esc, true);
  }

  // Arrow keys on a focused line or handle: move it one step (one grid step,
  // or 1% of the axis with the grid off), Shift for ten. Saves once the keys
  // stop for a moment.
  let kbd = null;
  function onEdgeKey(ev, f, node) {
    const e = (node._edges || [node._edge])[0];
    const dirMap = e.dir === "v" ? { ArrowLeft: -1, ArrowRight: 1 } : { ArrowUp: -1, ArrowDown: 1 };
    if (ev.key === "Escape" && kbd && kbd.node === node) {
      ev.stopPropagation();
      clearTimeout(kbd.timer);
      const s = kbd;
      kbd = null;
      endSession(s, false);
      return;
    }
    if (ev.key === "Enter" && kbd && kbd.node === node) {
      ev.preventDefault();
      clearTimeout(kbd.timer);
      const s = kbd;
      kbd = null;
      endSession(s, true);
      return;
    }
    const sign = dirMap[ev.key];
    if (!sign || state.saving || (state.drag && state.drag !== kbd)) return;
    ev.preventDefault();
    if (!kbd || kbd.node !== node) {
      kbd = beginSession(f, node);
      state.drag = kbd;
      node.classList.add("is-active");
    }
    const s = kbd;
    const l = s.lines[0];
    const len = l.ax.s1 - l.ax.s0;
    const grid = state.snap ? (e.dir === "v" ? state.snap.cols : state.snap.rows) : 0;
    const step = grid ? len / grid : Math.max(1, Math.round(len / 100));
    let next = l.pos + sign * step * (ev.shiftKey ? 10 : 1);
    if (grid) next = l.ax.s0 + Math.round((next - l.ax.s0) / step) * step;
    next = clamp(Math.round(next), l.lo, l.hi);
    const glyph = G.SNAP_FRACTIONS.findIndex((fr) => Math.abs(l.ax.s0 + fr * len - next) < 1);
    paintSession(s, [{ pos: next, label: glyph >= 0 ? ["¼", "⅓", "½", "⅔", "¾"][glyph] : null }]);
    clearTimeout(s.timer);
    s.timer = setTimeout(() => {
      if (kbd !== s) return;
      kbd = null;
      endSession(s, true);
    }, 700);
  }

  // ------------------------------------------------------------------ move a cell
  // Drag a cell onto another: onto its middle to swap the two widgets, onto
  // its outer quarter to put the cell beside it (that cell splits in half).
  // The same drop zones take a widget dragged out of the catalog.
  function dropAt(f, clientX, clientY, from) {
    const rect = f.overlay.getBoundingClientRect();
    const fx = ((clientX - rect.left) / rect.width) * f.g.w;
    const fy = ((clientY - rect.top) / rect.height) * f.g.h;
    const sb = sbId();
    let hit = -1;
    data.cells.forEach((c, i) => {
      if (c.id === sb) return;
      const r = f.fitted[i];
      if (fx >= r.x && fx < r.x + r.w && fy >= r.y && fy < r.y + r.h) hit = i;
    });
    if (hit < 0) return null;
    const c = data.cells[hit];
    if (from && c.id === from) return { cell: c, r: f.fitted[hit], self: true };
    const r = f.fitted[hit];
    const rx = (fx - r.x) / r.w;
    const ry = (fy - r.y) / r.h;
    const near = [
      ["left", rx],
      ["right", 1 - rx],
      ["top", ry],
      ["bottom", 1 - ry],
    ].sort((p, q2) => p[1] - q2[1])[0];
    let side = near[1] < 0.25 ? near[0] : null;
    if (side) {
      const len = axisLen(f.map, side === "left" || side === "right" ? "x" : "y");
      const size = side === "left" || side === "right" ? c.w : c.h;
      if (size < 2 * G.minSizeFor(len)) side = null; // too small to split: swap instead
    }
    return { cell: c, r, side };
  }

  const SIDE_DROP = {
    left: "Put it on the left",
    right: "Put it on the right",
    top: "Put it on top",
    bottom: "Put it below",
  };
  function showDrop(f, d, centreWord) {
    let ind = f.overlay.querySelector(".ev2pv-drop");
    if (!d || d.self) {
      if (ind) ind.remove();
      return;
    }
    if (!ind) {
      ind = make("div", "ev2pv-drop");
      ind.setAttribute("aria-hidden", "true");
      ind.append(make("span", "ev2pv-drop-t"));
      f.overlay.append(ind);
    }
    const r = { ...d.r };
    if (d.side === "left") r.w /= 2;
    if (d.side === "right") {
      r.x += r.w / 2;
      r.w /= 2;
    }
    if (d.side === "top") r.h /= 2;
    if (d.side === "bottom") {
      r.y += r.h / 2;
      r.h /= 2;
    }
    place(ind, r, f.g);
    ind.classList.toggle("is-side", Boolean(d.side));
    ind.firstChild.textContent = d.side ? SIDE_DROP[d.side] : centreWord;
  }

  function onCellPointerDown(ev, f, cell) {
    if (ev.pointerType === "mouse" && ev.button !== 0) return;
    if (state.saving || state.drag || !f.map || f.map.rotated) return;
    const id = cell.dataset.cellId;
    if (id === sbId()) return;
    // On a touch screen a cell has to be selected first, so a swipe still scrolls.
    if (ev.pointerType === "touch" && state.selected !== id) return;
    const s = { kind: "move", id, x0: ev.clientX, y0: ev.clientY, started: false, drop: null };
    const pointerId = ev.pointerId;
    const move = (e) => {
      if (e.pointerId !== pointerId) return;
      if (!s.started) {
        if (Math.hypot(e.clientX - s.x0, e.clientY - s.y0) < 6) return;
        s.started = true;
        state.drag = s;
        try {
          f.overlay.setPointerCapture(pointerId);
        } catch {
          /* best effort */
        }
        cell.classList.add("is-moving");
        f.overlay.classList.add("is-moving");
        root.classList.add("is-dragging");
      }
      const d = dropAt(f, e.clientX, e.clientY, id);
      s.drop = d;
      showDrop(f, d, "Swap");
    };
    const done = (commit) => (e) => {
      if (e && e.pointerId !== undefined && e.pointerId !== pointerId) return;
      f.overlay.removeEventListener("pointermove", move);
      f.overlay.removeEventListener("pointerup", up);
      f.overlay.removeEventListener("pointercancel", cancel);
      document.removeEventListener("keydown", esc, true);
      if (!s.started) return;
      state.drag = null;
      suppressClick = true;
      setTimeout(() => (suppressClick = false), 0);
      cell.classList.remove("is-moving");
      f.overlay.classList.remove("is-moving");
      root.classList.remove("is-dragging");
      showDrop(f, null);
      const d = s.drop;
      if (commit && d && !d.self) {
        emit("ev2:move", { cell: id, target: d.cell.id, side: d.side || null });
      }
    };
    const up = done(true);
    const cancel = done(false);
    const esc = (e) => {
      if (e.key !== "Escape" || !s.started) return;
      e.preventDefault();
      e.stopPropagation();
      cancel({});
    };
    f.overlay.addEventListener("pointermove", move);
    f.overlay.addEventListener("pointerup", up);
    f.overlay.addEventListener("pointercancel", cancel);
    document.addEventListener("keydown", esc, true);
  }
  let suppressClick = false;

  // ------------------------------------------------------------------ overlay events
  function bindOverlay(f) {
    f.overlay.addEventListener("click", (ev) => {
      if (suppressClick) return;
      const d = direct();
      const act = ev.target.closest("[data-ev2pv-act]");
      if (act) {
        ev.preventDefault();
        if (d && state.selected) d.op({ op: act.dataset.ev2pvAct, cell: state.selected });
        return;
      }
      const plus = ev.target.closest("[data-ev2pv-plus]");
      if (plus) {
        ev.preventDefault();
        // A pointer press is handled on pointerup (it may be a drag of the
        // line); Enter or Space on the focused + arrives here with detail 0.
        if (ev.detail === 0)
          emit("ev2:add", { cell: plus.dataset.ev2pvPlus, side: plus.dataset.side });
        return;
      }
      const addw = ev.target.closest("[data-ev2pv-addw]");
      if (addw) {
        const id = addw.dataset.ev2pvAddw;
        emit("ev2:cell-select", { cellId: id });
        if (window.EV2 && window.EV2.catalog) window.EV2.catalog.open(id);
        return;
      }
      const cell = ev.target.closest(".ev2pv-cell");
      if (!cell || state.drag) return;
      emit("ev2:cell-select", { cellId: cell.dataset.cellId });
    });
    f.overlay.addEventListener("pointerdown", (ev) => {
      if (ev.target.closest(".ev2pv-selbar, .ev2pv-addw")) return;
      const node = ev.target.closest(".ev2pv-edge, .ev2pv-handle");
      if (node) {
        onEdgePointerDown(ev, f, node);
        return;
      }
      const cell = ev.target.closest(".ev2pv-cell");
      if (cell) onCellPointerDown(ev, f, cell);
    });
    f.overlay.addEventListener("keydown", (ev) => {
      const node = ev.target.closest(".ev2pv-edge, .ev2pv-handle");
      if (node && !ev.target.closest(".ev2pv-plus")) onEdgeKey(ev, f, node);
    });
    f.overlay.addEventListener("focusout", (ev) => {
      if (kbd && kbd.node === ev.target) {
        clearTimeout(kbd.timer);
        const s = kbd;
        kbd = null;
        endSession(s, true);
      }
    });
    // A widget dragged out of the catalog.
    const isWidget = (ev) =>
      ev.dataTransfer &&
      [...(ev.dataTransfer.types || [])].includes("application/x-tesserae-widget");
    f.overlay.addEventListener("dragover", (ev) => {
      if (!isWidget(ev) || !f.map || f.map.rotated) return;
      ev.preventDefault();
      ev.dataTransfer.dropEffect = "copy";
      const d = dropAt(f, ev.clientX, ev.clientY, null);
      showDrop(f, d, d && !d.cell.plugin ? "Put it here" : "Replace");
    });
    f.overlay.addEventListener("dragleave", (ev) => {
      if (!f.overlay.contains(ev.relatedTarget)) showDrop(f, null);
    });
    f.overlay.addEventListener("drop", (ev) => {
      if (!isWidget(ev)) return;
      ev.preventDefault();
      showDrop(f, null);
      const widget =
        ev.dataTransfer.getData("application/x-tesserae-widget") || window.EV2DraggedWidget;
      const d = dropAt(f, ev.clientX, ev.clientY, null);
      if (!d || !widget) return;
      emit("ev2:drop-widget", { cell: d.cell.id, side: d.side || null, widget });
    });
  }

  // ------------------------------------------------------------------ sync with the server
  // Re-read the layout and the display shapes from the editor page itself
  // (the partial's JSON), so a preset, a status bar toggle or a display change
  // made on the left is reflected here without a full page reload.
  let syncSeq = 0;
  async function sync() {
    const seq = ++syncSeq;
    let next = null;
    try {
      const res = await fetch(data.urls.edit, {
        credentials: "same-origin",
        headers: { Accept: "text/html" },
      });
      if (!res.ok) return;
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      next = readData(doc);
    } catch (err) {
      console.warn("[ev2 preview] sync failed:", err);
      return;
    }
    if (!next || seq !== syncSeq || state.drag || state.saving) return;
    adopt(next);
  }

  function adopt(next) {
    const groupsChanged = groupSig(next.groups) !== groupSig(data.groups);
    const layoutChanged =
      JSON.stringify(next.cells) !== JSON.stringify(data.cells) ||
      next.statusBarCellId !== data.statusBarCellId ||
      Boolean(next.statusBarOverlay) !== Boolean(data.statusBarOverlay);
    const prevKey = group() && group().key;
    data = next;
    if (groupsChanged) {
      const keep = data.groups.findIndex((g) => g.key === prevKey);
      state.group = keep >= 0 ? keep : 0;
      buildGroups();
      setMode(state.mode);
      renderTabs();
      loadFrame(frame());
      fitFrame(frame());
      renderOverlay();
    } else if (layoutChanged) {
      renderOverlay();
    }
  }

  let syncTimer = null;
  function syncSoon() {
    clearTimeout(syncTimer);
    syncTimer = setTimeout(sync, 250);
  }

  // ------------------------------------------------------------------ wiring
  root.addEventListener("click", (ev) => {
    const mode = ev.target.closest("[data-ev2pv-mode]");
    if (mode) {
      if (mode.dataset.ev2pvMode !== state.mode) setMode(mode.dataset.ev2pvMode);
      return;
    }
    const tab = ev.target.closest("[data-ev2pv-tab]");
    if (tab) {
      setTab(tab.dataset.ev2pvTab);
      return;
    }
    if (ev.target.closest("[data-ev2pv-reload]")) {
      reload({ fresh: true });
      setStatus("Re-rendering with fresh data…");
      return;
    }
    if (ev.target.closest("[data-ev2pv-native]")) {
      openNative();
      return;
    }
    if (ev.target.closest("[data-ev2pv-dialog-close]")) q("[data-ev2pv-dialog]").close();
  });

  root.querySelectorAll("[data-ev2pv-zoom]").forEach((b) => {
    b.addEventListener("click", () => {
      state.zoom = b.dataset.ev2pvZoom;
      setPanelZoom();
    });
  });
  q("[data-ev2pv-glass]").addEventListener("change", (ev) => {
    root.classList.toggle("is-glass", ev.target.checked);
  });

  function openNative() {
    const dialog = q("[data-ev2pv-dialog]");
    const host = q("[data-ev2pv-native-media]");
    const f = frame();
    if (!dialog || !f) return;
    const panel = state.mode === "panel";
    const source = panel ? f.img.getAttribute("src") : f.iframe.getAttribute("src");
    if (!source || source === "about:blank") return;
    const media = make(panel ? "img" : "iframe");
    media.src = source;
    media.style.width = `${f.g.w}px`;
    media.style.height = `${f.g.h}px`;
    if (panel) {
      media.alt = `What the panel shows, at ${f.g.w} × ${f.g.h}`;
      media.dataset.deviceQuantised = "";
    } else {
      media.title = `Preview at ${f.g.w} × ${f.g.h}`;
      media.setAttribute("sandbox", "allow-scripts allow-same-origin");
    }
    const holder = make("div");
    if (!panel && f.canvas.dataset.gamut) holder.dataset.gamut = f.canvas.dataset.gamut;
    if (!panel && f.canvas.dataset.greyLevels)
      holder.dataset.greyLevels = f.canvas.dataset.greyLevels;
    holder.append(media);
    host.replaceChildren(holder);
    dialog.showModal();
  }
  const dialog = q("[data-ev2pv-dialog]");
  if (dialog) {
    dialog.addEventListener("close", () => q("[data-ev2pv-native-media]").replaceChildren());
    dialog.addEventListener("click", (ev) => {
      if (ev.target === dialog) dialog.close(); // click on the backdrop
    });
  }

  document.addEventListener("ev2:cell-focus", (ev) => {
    const id = ev.detail && ev.detail.cellId ? String(ev.detail.cellId) : null;
    state.focused = id;
    markFocus();
  });

  // Snap to grid: {cols, rows} (optionally with on: false), or null for off.
  function readSnap(s) {
    return s && s.on !== false && Number(s.cols) > 1 && Number(s.rows) > 1
      ? { cols: Math.round(s.cols), rows: Math.round(s.rows) }
      : null;
  }
  document.addEventListener("ev2:placeholder", (ev) => {
    state.placeholder = Boolean(ev.detail && ev.detail.on);
    frames.forEach((f) => f.wrap.classList.toggle("is-placeholder", state.placeholder));
    renderOverlay();
  });

  document.addEventListener("ev2:snap", (ev) => {
    state.snap = readSnap(ev.detail);
    renderOverlay();
  });

  // The selected cell (direct.js): outline, handles, size, toolbar.
  document.addEventListener("ev2:selected", (ev) => {
    const id = ev.detail && ev.detail.cellId ? String(ev.detail.cellId) : null;
    if (id === state.selected) return;
    state.selected = id;
    if (!state.drag) renderOverlay();
  });

  const cellsFrom = (list) =>
    list.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h, plugin: c.plugin || null }));

  // Something that changes the render was saved. With ``cells`` the layout
  // comes with it; a cell's settings form (``form``) leaves the layout alone;
  // anything else (a display, the status bar) re-reads the editor page.
  document.addEventListener("ev2:saved", (ev) => {
    const d = ev.detail || {};
    if (Array.isArray(d.cells)) {
      if (!state.drag) {
        data.cells = cellsFrom(d.cells);
        renderOverlay();
      }
      reloadSoon();
      return;
    }
    reloadSoon();
    if (!d.form) syncSoon();
  });
  // New boxes with nothing new to render yet (the render follows).
  document.addEventListener("ev2:cells", (ev) => {
    const d = ev.detail || {};
    if (!Array.isArray(d.cells) || state.drag) return;
    data.cells = cellsFrom(d.cells);
    renderOverlay();
  });
  document.addEventListener("ev2:note", (ev) => {
    const d = ev.detail || {};
    setStatus(d.text || "", Boolean(d.warn));
  });

  root.querySelector("[data-ev2pv-add]")?.addEventListener("click", () => {
    if (window.EV2 && window.EV2.catalog) window.EV2.catalog.open(null);
  });

  // ------------------------------------------------------------------ start
  if (window.EV2 && window.EV2.snap) state.snap = readSnap(window.EV2.snap);
  const savedTab = store.get(TAB_KEY);
  const startTab = savedTab ? data.groups.findIndex((g) => g.key === savedTab) : -1;
  state.group = startTab >= 0 ? startTab : 0;
  buildGroups();
  renderTabs();
  setMode(state.mode);
  loadFrame(frame());
  fitFrame(frame());
  renderOverlay();

  window.EV2Preview = {
    reload: () => reload(),
    setTab,
    sync,
  };
})();
