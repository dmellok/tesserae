// The native screen editor. The picture is the device's own renderer (tn.js,
// tesserae-native compiled to WebAssembly); this file is everything around it:
// a palette, handles drawn over the picture to move and size a component on
// the page's grid, and a panel for what the selected component shows.
//
// The scene document is the model. A component the editor makes gets an id and
// owns the keys that start with it: its values ("<id>", "<id>_target"), their
// sources, and its actions ("<id>.tap"). A scene written by hand keeps its own
// keys; the editor moves and edits such nodes without renaming anything.
// The renderer is asked for with this script's own version, so a new build of it
// is not answered from the browser's cache of the old one.
const version = new URL(import.meta.url).search;
const { default: createTnModule } = await import("./tn.js" + version);
const createTn = () =>
  createTnModule({ locateFile: (file) => new URL(file + version, import.meta.url).href });

const root = document.querySelector("[data-ne]");
const $ = (name) => root.querySelector(`[data-ne-${name}]`);
const urls = {
  scene: root.dataset.sceneUrl,
  values: root.dataset.valuesUrl,
  entities: root.dataset.entitiesUrl,
  enabled: root.dataset.enabledUrl,
};
const W = Number(root.dataset.glassW),
  H = Number(root.dataset.glassH);
const canvas = $("canvas"),
  ctx = canvas.getContext("2d"),
  overlay = $("overlay");

// The icons the renderer carries (tesserae-native/assets/fonts/build_icons.py).
const ICONS =
  `alarm arrow-down arrow-left arrow-right arrow-up battery-charging battery-full battery-low battery-medium
bell bicycle calendar camera car caret-left caret-right chart-line chat-circle check clock cloud cloud-lightning
cloud-rain cloud-snow cloud-sun door drop envelope fan fire garage gauge gear heart house info key leaf lightbulb
lightbulb-filament lightning list-checks lock lock-open map-pin minus moon music-notes package pause play plug plus
power robot shield-check skip-back skip-forward sliders snowflake speaker-high speaker-none star sun sun-horizon
television thermometer thermometer-cold thermometer-hot thermometer-simple timer train user users warning
washing-machine wifi-high wifi-slash wind x`.split(/\s+/);

const text = (prop, label, placeholder = "") => ({ prop, label, kind: "text", placeholder });
const number = (prop, label, fallback) => ({ prop, label, kind: "number", fallback });
const choice = (prop, label, options) => ({ prop, label, kind: "choice", options });

// What a component is to the editor. `keys`: the node's value properties, each
// with the suffix of its key and the value shown until something sets it.
const TYPES = {
  value: {
    name: "Value",
    ui: "hash",
    span: [1, 1],
    node: { label: "Value", icon: "gauge" },
    keys: { bind: ["", 21.5] },
    fields: [
      text("unit", "Unit"),
      number("precision", "Decimals"),
      text("caption", "Line under it"),
    ],
  },
  gauge: {
    name: "Gauge",
    ui: "gauge",
    span: [1, 1],
    node: { label: "Gauge", icon: "drop", unit: "%" },
    keys: { bind: ["", 50] },
    fields: [text("unit", "Unit"), number("min", "From", 0), number("max", "To", 100)],
  },
  toggle: {
    name: "Switch",
    ui: "toggle-right",
    span: [1, 1],
    node: { label: "Switch", icon: "lightbulb" },
    keys: { bind: ["", false] },
    fields: [text("on", "Says when on", "On"), text("off", "Says when off", "Off")],
  },
  slider: {
    name: "Slider",
    ui: "sliders-horizontal",
    span: [1, 1],
    node: { label: "Level", icon: "sliders", unit: "%" },
    keys: { bind: ["", 50] },
    fields: [
      text("unit", "Unit"),
      number("min", "From", 0),
      number("max", "To", 100),
      number("step", "Step", 1),
    ],
  },
  climate: {
    name: "Heating",
    ui: "thermometer",
    span: [1, 1],
    node: { label: "Heating", icon: "fire", unit: "°" },
    keys: { bind: ["", 20.5], target: ["_target", 21] },
    fields: [
      text("unit", "Unit"),
      number("step", "Step", 0.5),
      number("min", "Lowest", 5),
      number("max", "Highest", 35),
    ],
  },
  media: {
    name: "Player",
    ui: "play-circle",
    span: [2, 1],
    node: { label: "Player", icon: "music-notes" },
    keys: { bind: ["", "paused"], title: ["_title", "Nothing playing"], artist: ["_artist", ""] },
    fields: [],
  },
  weather: {
    name: "Weather",
    ui: "cloud-sun",
    span: [2, 1],
    node: { label: "Outside", icon: "sun-horizon", unit: "°" },
    keys: { bind: ["", 12], condition: ["_condition", "partlycloudy"] },
    fields: [text("unit", "Unit")],
  },
  clock: {
    name: "Clock",
    ui: "clock",
    span: [2, 1],
    node: { label: "Home", icon: "house" },
    entity: false,
    fields: [
      choice("hours", "Hours", [
        ["24", "24 hours"],
        ["12", "12 hours"],
      ]),
    ],
  },
  list: {
    name: "List",
    ui: "list-bullets",
    span: [2, 1],
    node: { label: "List", icon: "list-checks" },
    entity: false,
    keys: { bind: ["", ["First thing", "Second thing"]] },
    fields: [number("max", "Rows", 4)],
  },
  chart: {
    name: "Chart",
    ui: "chart-line",
    span: [2, 1],
    node: { label: "Chart", icon: "chart-line" },
    entity: false,
    keys: { bind: ["", 6], history: ["_history", [3, 4, 3, 5, 6, 5, 7, 6]] },
    fields: [text("unit", "Unit")],
  },
  button: {
    name: "Button",
    ui: "hand-tap",
    span: [1, 1],
    node: { label: "Button", icon: "power" },
    fields: [],
  },
  text: {
    name: "Text",
    ui: "text-t",
    span: [1, 1],
    node: { text: "Text", style: "title" },
    entity: false,
    plain: true,
    fields: [
      text("text", "Text"),
      choice("style", "Size", [
        ["caption", "Small"],
        ["body", "Normal"],
        ["strong", "Strong"],
        ["title", "Title"],
        ["number", "Large"],
        ["hero", "Largest"],
      ]),
    ],
  },
};

// The kind of component an entity becomes when added from Home Assistant.
const DOMAIN_TYPE = {
  light: "toggle",
  switch: "toggle",
  input_boolean: "toggle",
  fan: "toggle",
  lock: "toggle",
  cover: "toggle",
  sensor: "value",
  binary_sensor: "value",
  climate: "climate",
  media_player: "media",
  weather: "weather",
  scene: "button",
  script: "button",
  button: "button",
  input_button: "button",
  automation: "button",
  number: "slider",
  input_number: "slider",
};

let tn = null,
  image = null,
  kind = Number(root.dataset.glassKind);
let doc = null,
  page = 0,
  sel = -1,
  tryIt = false,
  drag = null,
  ghost = null;
let ha = { configured: false, entities: [] };
const history = [];

// ---- the renderer ----------------------------------------------------------

const withString = (s, fn) => {
  const p = tn.stringToNewUTF8(s);
  try {
    return fn(p);
  } finally {
    tn._free(p);
  }
};
const setPreview = (key, value) =>
  withString(key, (k) => withString(JSON.stringify(value), (v) => tn._tnw_set(k, v)));

async function makeGlass() {
  const fresh = await createTn();
  if (!fresh._tnw_create(W, H, kind)) throw new Error("the preview could not start");
  tn = fresh;
  image = ctx.createImageData(W, H);
  canvas.dataset.paper = kind === 0 ? "0" : "1";
  $("theme-wrap").hidden = kind !== 0;
  $("accent-wrap").hidden = kind !== 0 || !doc?.theme_id;
}

function rect(index) {
  const p = tn._tnw_rect(index);
  if (!p) return null;
  const [x, y, w, h] = tn.HEAP32.subarray(p >> 2, (p >> 2) + 4);
  return { x, y, w, h };
}

// ---- the model -------------------------------------------------------------

const grid = () => {
  const r = doc.pages[page]?.root;
  return r && r.type === "grid" ? r : null;
};
const kids = () => grid()?.children ?? [];
const newId = () => "n" + Math.random().toString(36).slice(2, 7);
const spanOf = (n) => (Array.isArray(n.span) && n.span.length === 2 ? n.span : [1, 1]);

function fits(c, r, cs, rs, skip = -1) {
  const g = grid();
  if (c < 0 || r < 0 || c + cs > g.cols || r + rs > g.rows) return false;
  return !kids().some((n, i) => {
    if (i === skip || !n.at) return false;
    const [nc, nr] = n.at,
      [ncs, nrs] = spanOf(n);
    return c < nc + ncs && nc < c + cs && r < nr + nrs && nr < r + rs;
  });
}

function firstFree(cs, rs, skip = -1) {
  const g = grid();
  for (let r = 0; r + rs <= g.rows; r++)
    for (let c = 0; c + cs <= g.cols; c++) if (fits(c, r, cs, rs, skip)) return [c, r];
  return null;
}

const blankPage = () => ({
  id: "page" + newId(),
  root: { type: "grid", cols: W >= H ? 4 : 2, rows: W >= H ? 2 : 4, children: [] },
});

// Every node of a grid page gets the cells the renderer would give it, written down.
function normalise() {
  doc.scene ??= 0;
  doc.data ??= {};
  doc.sources ??= {};
  doc.actions ??= {};
  if (!Array.isArray(doc.pages) || !doc.pages.length) doc.pages = [blankPage()];
  const was = page;
  doc.pages.forEach((p, i) => {
    if (p.root?.type !== "grid") return;
    page = i;
    p.root.cols = Math.max(1, Math.min(12, p.root.cols || 2));
    p.root.rows = Math.max(1, Math.min(12, p.root.rows || 2));
    p.root.children ??= [];
    p.root.children.forEach((n, index) => {
      if (n.at) return;
      const [cs, rs] = spanOf(n);
      const at = firstFree(Math.min(cs, p.root.cols), Math.min(rs, p.root.rows), index);
      if (at) n.at = at;
    });
  });
  page = Math.min(was, doc.pages.length - 1);
}

const owns = (id, key) => key === id || key.startsWith(id + "_") || key.startsWith(id + ".");
function forget(id, parts = ["data", "sources", "actions"]) {
  for (const part of parts)
    for (const k of Object.keys(doc[part])) if (owns(id, k)) delete doc[part][k];
}

// Give a node its keys, and say where its values come from and what a tap does:
// a Home Assistant entity, or values the server holds itself.
function wire(node, entity) {
  const T = TYPES[node.type],
    id = node.id;
  forget(id, ["sources", "actions"]);
  for (const [prop, [suffix, held]] of Object.entries(T.keys ?? {})) {
    node[prop] = id + suffix;
    if (!(node[prop] in doc.data)) doc.data[node[prop]] = held;
  }
  for (const prop of ["action", "action_next", "action_previous", "entity"]) delete node[prop];
  const eid = entity?.entity_id,
    d = entity?.domain;
  const act = (name, spec) => {
    doc.actions[`${id}.${name}`] = spec;
    return `${id}.${name}`;
  };
  const src = (suffix, spec) => {
    doc.sources[id + suffix] = { ha: eid, ...spec };
  };
  if (entity) {
    node.entity = eid;
    if (T.node.label === node.label || !node.label) node.label = entity.name;
  }
  switch (node.type) {
    case "value":
    case "gauge":
      if (entity) {
        src("", {});
        if (entity.unit) node.unit = entity.unit;
      }
      break;
    case "toggle":
      if (!entity) {
        node.action = act("tap", { set: id });
        break;
      }
      if (d === "lock") {
        src("", { on_state: "locked" });
        node.on = "Locked";
        node.off = "Unlocked";
        node.icon = "lock";
        node.action = act("tap", {
          ha: "lock.lock",
          on: "lock.lock",
          off: "lock.unlock",
          entity_id: eid,
        });
      } else if (d === "cover") {
        src("", { on_state: "open" });
        node.on = "Open";
        node.off = "Closed";
        node.action = act("tap", {
          ha: "cover.toggle",
          on: "cover.open_cover",
          off: "cover.close_cover",
          entity_id: eid,
        });
      } else {
        src("", {});
        node.action = act("tap", {
          ha: `${d}.toggle`,
          on: `${d}.turn_on`,
          off: `${d}.turn_off`,
          entity_id: eid,
        });
      }
      break;
    case "slider": {
      const level = {
        light: ["brightness", "light.turn_on", "brightness", 255, ""],
        fan: ["percentage", "fan.set_percentage", "percentage", 100, "%"],
        cover: ["current_position", "cover.set_cover_position", "position", 100, "%"],
      }[d];
      if (!entity) node.action = act("set", { set: id });
      else if (level) {
        src("", { attribute: level[0] });
        node.max = level[3];
        node.unit = level[4];
        node.action = act("set", { ha: level[1], entity_id: eid, value_key: level[2] });
      } else {
        src("", {});
        if (entity.unit) node.unit = entity.unit;
        node.action = act("set", { ha: `${d}.set_value`, entity_id: eid, value_key: "value" });
      }
      break;
    }
    case "climate":
      if (!entity) {
        node.action = act("set", { set: id + "_target" });
        break;
      }
      src("", { attribute: "current_temperature" });
      src("_target", { attribute: "temperature" });
      node.action = act("set", {
        ha: "climate.set_temperature",
        entity_id: eid,
        value_key: "temperature",
      });
      break;
    case "media":
      if (!entity) break;
      src("", {});
      src("_title", { attribute: "media_title" });
      src("_artist", { attribute: "media_artist" });
      node.action = act("tap", { ha: "media_player.media_play_pause", entity_id: eid });
      node.action_next = act("next", { ha: "media_player.media_next_track", entity_id: eid });
      node.action_previous = act("previous", {
        ha: "media_player.media_previous_track",
        entity_id: eid,
      });
      break;
    case "weather":
      if (entity) {
        src("", { attribute: "temperature" });
        src("_condition", {});
      }
      break;
    case "button": {
      const service =
        {
          scene: "scene.turn_on",
          script: "script.turn_on",
          button: "button.press",
          input_button: "input_button.press",
          automation: "automation.trigger",
        }[d] ?? "homeassistant.toggle";
      node.action = act("tap", entity ? { ha: service, entity_id: eid } : { set: id });
      break;
    }
  }
}

function addNode(type, at, entity = null) {
  const T = TYPES[type],
    g = grid();
  if (!g) return status("This page was written by hand: edit it under Scene JSON.");
  let span = [Math.min(T.span[0], g.cols), Math.min(T.span[1], g.rows)];
  let where = at && fits(at[0], at[1], span[0], span[1]) ? at : null;
  if (at && !where && fits(at[0], at[1], 1, 1)) {
    span = [1, 1];
    where = at;
  }
  where ??= firstFree(span[0], span[1]);
  if (!where) {
    span = [1, 1];
    where = firstFree(1, 1);
  }
  if (!where) return status("No room on this page. Add a row or a column, or another page.");
  status("");
  change(() => {
    const node = { type, id: newId(), at: where, span, ...structuredClone(T.node) };
    wire(node, entity);
    g.children.push(node);
    sel = g.children.length - 1;
  });
}

function removeSelected() {
  if (sel < 0) return;
  change(() => {
    const [gone] = kids().splice(sel, 1);
    if (gone.id) forget(gone.id);
    sel = -1;
  });
}

function change(fn) {
  history.push(JSON.stringify(doc));
  if (history.length > 100) history.shift();
  fn();
  refresh();
}

function undo() {
  const last = history.pop();
  if (!last) return;
  doc = JSON.parse(last);
  page = Math.min(page, doc.pages.length - 1);
  sel = -1;
  refresh();
}

// ---- drawing the editor ------------------------------------------------------

const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const phIcon = (name) => el("i", { className: `ph-bold ph-${name}` });
function status(message) {
  $("status").textContent = message;
}

function refresh() {
  const ok = withString(JSON.stringify(doc), (p) => tn._tnw_load(p));
  $("error").textContent = ok ? "" : tn.UTF8ToString(tn._tnw_error());
  if (ok && tn._tnw_page() !== page) tn._tnw_show_page(page);
  if (document.activeElement !== $("json")) $("json").value = JSON.stringify(doc, null, 2);
  $("look").value = doc.look === "os7" ? "os7" : "soft";
  $("theme").value = doc.theme_id ?? (doc.theme === "light" ? "=light" : "=dark");
  if (!$("theme").value) $("theme").value = "=dark";
  $("accent").value = String(doc.theme_accent ?? 1);
  $("accent-wrap").hidden = kind !== 0 || !doc.theme_id;
  drawPages();
  drawSteppers();
  drawOverlay();
  drawInspector();
}

function drawPages() {
  $("pages").replaceChildren(
    ...doc.pages.map((p, i) => {
      const tab = el("button", {
        type: "button",
        textContent: p.title || `Page ${i + 1}`,
        role: "tab",
        onclick: () => {
          page = i;
          sel = -1;
          refresh();
        },
      });
      tab.setAttribute("aria-selected", String(i === page));
      return tab;
    }),
    el(
      "button",
      {
        type: "button",
        title: "Add a page",
        onclick: () =>
          change(() => {
            doc.pages.push(blankPage());
            page = doc.pages.length - 1;
            sel = -1;
          }),
      },
      phIcon("plus")
    )
  );
}

function drawSteppers() {
  for (const box of root.querySelectorAll("[data-ne-step]")) {
    const prop = box.dataset.neStep,
      g = grid(),
      axis = prop === "cols" ? 0 : 1;
    if (!g) {
      box.replaceChildren(el("output", { textContent: "–" }));
      continue;
    }
    const step = (by) => () => {
      const next = g[prop] + by;
      if (next < 1 || next > 6) return;
      if (kids().some((n) => n.at && n.at[axis] + spanOf(n)[axis] > next))
        return status("A component is in the way. Move or shrink it first.");
      status("");
      change(() => {
        g[prop] = next;
      });
    };
    const less = el("button", { type: "button", textContent: "−", onclick: step(-1) });
    const more = el("button", { type: "button", textContent: "+", onclick: step(1) });
    less.setAttribute("aria-label", "Fewer");
    more.setAttribute("aria-label", "More");
    box.replaceChildren(less, el("output", { textContent: g[prop] }), more);
  }
}

// The page's cells in CSS pixels of the overlay, from the renderer's own rectangle of the grid.
function cells() {
  const g = grid(),
    r = rect(-1);
  if (!g || !r) return null;
  const s = overlay.clientWidth / W,
    gap = Math.round(((g.gap ?? 14) * tn._tnw_scale_pct()) / 100);
  const cw = (r.w - gap * (g.cols - 1)) / g.cols,
    ch = (r.h - gap * (g.rows - 1)) / g.rows;
  return {
    box: (c, row, cs = 1, rs = 1) => ({
      left: (r.x + c * (cw + gap)) * s,
      top: (r.y + row * (ch + gap)) * s,
      width: (cs * cw + (cs - 1) * gap) * s,
      height: (rs * ch + (rs - 1) * gap) * s,
    }),
    at: (x, y) => [
      Math.max(0, Math.min(g.cols - 1, Math.floor((x / s - r.x + gap / 2) / (cw + gap)))),
      Math.max(0, Math.min(g.rows - 1, Math.floor((y / s - r.y + gap / 2) / (ch + gap)))),
    ],
  };
}

const place = (node, box) =>
  Object.assign(node.style, {
    left: box.left + "px",
    top: box.top + "px",
    width: box.width + "px",
    height: box.height + "px",
  });

function drawOverlay() {
  overlay.hidden = tryIt;
  overlay.replaceChildren();
  ghost = null;
  const g = grid(),
    geo = cells();
  $("stage-hint").textContent = tryIt
    ? "Taps go to the preview. Untick Try it to arrange."
    : g
      ? "Drag a component to move it, drag its corner to size it. Delete removes it."
      : "This page was written by hand: edit it under Scene JSON.";
  if (!g || !geo) return;
  for (let r = 0; r < g.rows; r++)
    for (let c = 0; c < g.cols; c++)
      if (fits(c, r, 1, 1)) {
        const cell = el("div", { className: "ne-cell" });
        place(cell, geo.box(c, r));
        overlay.append(cell);
      }
  kids().forEach((n, i) => {
    if (!n.at) return;
    const node = el("div", { className: "ne-node" });
    node.dataset.index = i;
    node.dataset.sel = i === sel ? "1" : "0";
    place(node, geo.box(n.at[0], n.at[1], ...spanOf(n)));
    if (i === sel) node.append(el("div", { className: "ne-handle" }));
    overlay.append(node);
  });
}

function showGhost(box, bad) {
  ghost ??= overlay.appendChild(el("div", { className: "ne-ghost" }));
  place(ghost, box);
  ghost.dataset.bad = bad ? "1" : "0";
}
const dropGhost = () => {
  ghost?.remove();
  ghost = null;
};

// ---- moving and sizing --------------------------------------------------------

const local = (e) => {
  const r = overlay.getBoundingClientRect();
  return [e.clientX - r.left, e.clientY - r.top];
};

overlay.addEventListener("pointerdown", (e) => {
  const target = e.target.closest(".ne-node");
  if (!target) {
    if (sel !== -1) {
      sel = -1;
      drawOverlay();
      drawInspector();
    }
    return;
  }
  const index = Number(target.dataset.index),
    geo = cells(),
    n = kids()[index];
  const [c, r] = geo.at(...local(e));
  drag = {
    kind: e.target.classList.contains("ne-handle") ? "size" : "move",
    index,
    grab: [c - n.at[0], r - n.at[1]],
    at: n.at,
    span: spanOf(n),
    ok: false,
    moved: false,
  };
  if (sel !== index) {
    sel = index;
    drawOverlay();
    drawInspector();
  }
  try {
    overlay.setPointerCapture(e.pointerId);
  } catch {
    /* a pointer that is already gone */
  }
  e.preventDefault();
});

overlay.addEventListener("pointermove", (e) => {
  if (!drag) return;
  const geo = cells(),
    g = grid(),
    n = kids()[drag.index],
    [c, r] = geo.at(...local(e));
  let at = n.at,
    span = spanOf(n);
  if (drag.kind === "move")
    at = [
      Math.max(0, Math.min(g.cols - span[0], c - drag.grab[0])),
      Math.max(0, Math.min(g.rows - span[1], r - drag.grab[1])),
    ];
  else span = [Math.max(1, c - at[0] + 1), Math.max(1, r - at[1] + 1)];
  drag.at = at;
  drag.span = span;
  drag.ok = fits(at[0], at[1], span[0], span[1], drag.index);
  drag.moved =
    at[0] !== n.at[0] || at[1] !== n.at[1] || span[0] !== spanOf(n)[0] || span[1] !== spanOf(n)[1];
  if (drag.moved) showGhost(geo.box(at[0], at[1], span[0], span[1]), !drag.ok);
  else dropGhost();
});

function endDrag() {
  const d = drag;
  drag = null;
  if (d?.moved && d.ok)
    change(() => {
      const n = kids()[d.index];
      n.at = d.at;
      n.span = d.span;
    });
  else if (d) dropGhost();
}
overlay.addEventListener("pointerup", endDrag);
overlay.addEventListener("pointercancel", endDrag);

// From the palette: a click adds at the first free cells, a drag at the cell it is dropped on.
let dragType = null;
overlay.addEventListener("dragover", (e) => {
  if (!dragType || !grid()) return;
  e.preventDefault();
  const geo = cells(),
    [c, r] = geo.at(...local(e)),
    g = grid();
  const span = [
    Math.min(TYPES[dragType].span[0], g.cols),
    Math.min(TYPES[dragType].span[1], g.rows),
  ];
  const whole = fits(c, r, span[0], span[1]);
  showGhost(geo.box(c, r, ...(whole ? span : [1, 1])), !whole && !fits(c, r, 1, 1));
});
overlay.addEventListener("dragleave", dropGhost);
overlay.addEventListener("drop", (e) => {
  if (!dragType) return;
  e.preventDefault();
  const type = dragType;
  dragType = null;
  addNode(type, cells().at(...local(e)));
});

function drawPalette() {
  $("palette").replaceChildren(
    ...Object.entries(TYPES).map(([type, T]) => {
      const b = el(
        "button",
        { type: "button", draggable: true, onclick: () => addNode(type) },
        phIcon(T.ui),
        T.name
      );
      b.addEventListener("dragstart", (e) => {
        dragType = type;
        e.dataTransfer.setData("text/plain", type);
        e.dataTransfer.effectAllowed = "copy";
      });
      b.addEventListener("dragend", () => {
        dragType = null;
        dropGhost();
      });
      return b;
    })
  );
}

// ---- pickers -----------------------------------------------------------------

function pick(title, items, kindOfList = "rows") {
  const dialog = $("dialog"),
    list = $("dialog-list"),
    search = $("dialog-search");
  $("dialog-title").textContent = title;
  list.dataset.kind = kindOfList;
  search.value = "";
  return new Promise((resolve) => {
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      const shown = items.filter((it) => !q || it.search.includes(q)).slice(0, 300);
      list.replaceChildren(
        ...(shown.length
          ? shown.map((it) => {
              const b = el("button", {
                type: "button",
                title: it.label,
                onclick: () => {
                  resolve(it.value);
                  dialog.close();
                },
              });
              if (it.icon) b.append(phIcon(it.icon));
              if (kindOfList === "rows")
                b.append(el("span", {}, it.label, el("small", { textContent: it.sub ?? "" })));
              return b;
            })
          : [
              el("div", {
                className: "ne-empty",
                textContent: items.length ? "Nothing matches." : "Nothing to choose from.",
              }),
            ])
      );
    };
    search.oninput = draw;
    dialog.onclose = () => resolve(null);
    draw();
    dialog.showModal();
    search.focus();
  });
}

const pickIcon = () =>
  pick(
    "Icon",
    ICONS.map((name) => ({ value: name, label: name, icon: name, search: name })),
    "icons"
  );

async function pickEntity() {
  if (!ha.configured) {
    status("Home Assistant is not set up on this server (Settings, Widgets, Home Assistant Core).");
    return null;
  }
  return pick(
    "Home Assistant",
    ha.entities.map((e) => ({
      value: e,
      label: e.name,
      sub: `${e.entity_id} · ${e.state ?? ""}${e.unit ? " " + e.unit : ""}`,
      search: `${e.name} ${e.entity_id}`.toLowerCase(),
    }))
  );
}

// ---- the panel ------------------------------------------------------------------

const field = (label, control) => el("label", { className: "ne-field" }, label, control);

async function pushHeld(key, value) {
  doc.data[key] = value;
  setPreview(key, value);
  if (document.activeElement !== $("json")) $("json").value = JSON.stringify(doc, null, 2);
  await fetch(urls.values, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ [key]: value }),
  });
}

function heldInput(key) {
  const value = doc.data[key];
  if (typeof value === "boolean")
    return el("input", {
      type: "checkbox",
      checked: value,
      onchange: (e) => pushHeld(key, e.target.checked),
    });
  if (typeof value === "number")
    return el("input", {
      type: "number",
      step: "any",
      value,
      onchange: (e) => pushHeld(key, Number(e.target.value)),
    });
  if (typeof value === "string")
    return el("input", { type: "text", value, onchange: (e) => pushHeld(key, e.target.value) });
  return null; // a list or a history: under Scene JSON
}

function drawInspector() {
  const box = $("inspector"),
    node = kids()[sel];
  if (!node) {
    const here = doc.pages[page];
    const parts = [
      el("h2", { textContent: "Page" }),
      field(
        "Name",
        el("input", {
          type: "text",
          value: here.title ?? "",
          placeholder: `Page ${page + 1}`,
          onchange: (e) =>
            change(() => {
              if (e.target.value) here.title = e.target.value;
              else delete here.title;
            }),
        })
      ),
      el("p", {
        className: "ne-empty",
        textContent: "Select a component to change it, or add one from the left.",
      }),
    ];
    if (doc.pages.length > 1)
      parts.push(
        el("hr"),
        el("button", {
          type: "button",
          className: "btn ne-remove",
          textContent: "Delete this page",
          onclick: () =>
            change(() => {
              for (const p of doc.pages.splice(page, 1))
                for (const n of p.root?.children ?? []) if (n.id) forget(n.id);
              page = Math.max(0, page - 1);
            }),
        })
      );
    box.replaceChildren(...parts);
    return;
  }
  const T = TYPES[node.type] ?? { name: node.type, fields: [], entity: false };
  const set = (prop, value) =>
    change(() => {
      if (value === "" || value === undefined || Number.isNaN(value)) delete node[prop];
      else node[prop] = value;
    });
  const parts = [el("h2", { textContent: T.name })];
  if (!T.plain) {
    parts.push(
      field(
        "Name",
        el("input", {
          type: "text",
          value: node.label ?? "",
          onchange: (e) => set("label", e.target.value),
        })
      )
    );
    parts.push(
      field(
        "Icon",
        el(
          "button",
          {
            type: "button",
            className: "ne-iconbtn",
            onclick: async () => {
              const name = await pickIcon();
              if (name) set("icon", name);
            },
          },
          phIcon(node.icon ?? "circle-dashed"),
          node.icon ?? "None"
        )
      )
    );
  }
  for (const f of T.fields ?? []) {
    let control;
    if (f.kind === "choice") {
      control = el(
        "select",
        { onchange: (e) => set(f.prop, e.target.value) },
        ...f.options.map(([value, label]) => el("option", { value, textContent: label }))
      );
      control.value = node[f.prop] ?? f.options[0][0];
    } else if (f.kind === "number") {
      control = el("input", {
        type: "number",
        step: "any",
        value: node[f.prop] ?? "",
        placeholder: f.fallback ?? "",
        onchange: (e) => set(f.prop, e.target.value === "" ? "" : Number(e.target.value)),
      });
    } else {
      control = el("input", {
        type: "text",
        value: node[f.prop] ?? "",
        placeholder: f.placeholder ?? "",
        onchange: (e) => set(f.prop, e.target.value),
      });
    }
    parts.push(field(f.label, control));
  }
  if (T.entity !== false && node.id) {
    const entity = ha.entities.find((e) => e.entity_id === node.entity);
    parts.push(el("hr"), el("h2", { textContent: "Shows" }));
    parts.push(
      el(
        "button",
        {
          type: "button",
          className: "ne-entity",
          onclick: async () => {
            const chosen = await pickEntity();
            if (chosen) change(() => wire(node, chosen));
          },
        },
        phIcon("house-line"),
        el(
          "span",
          {},
          node.entity ? (entity?.name ?? node.entity) : "Choose from Home Assistant",
          el("small", { textContent: node.entity ?? "or use the values below" })
        )
      )
    );
    if (node.entity)
      parts.push(
        el("button", {
          type: "button",
          className: "btn",
          textContent: "Stop using Home Assistant",
          onclick: () => change(() => wire(node, null)),
        })
      );
  }
  if (!node.entity) {
    const names = {
      bind: "Value",
      target: "Set to",
      title: "Title",
      artist: "Artist",
      condition: "Condition",
    };
    const inputs = Object.keys(T.keys ?? {})
      .map((prop) => [prop, node[prop]])
      .filter(([, key]) => key && key in doc.data && !doc.sources[key])
      .map(([prop, key]) => [prop, heldInput(key)])
      .filter(([, input]) => input);
    if (inputs.length && T.entity === false)
      parts.push(el("hr"), el("h2", { textContent: "Shows" }));
    parts.push(...inputs.map(([prop, input]) => field(names[prop] ?? prop, input)));
  }
  parts.push(
    el("hr"),
    el(
      "button",
      { type: "button", className: "btn ne-remove", onclick: removeSelected },
      phIcon("trash"),
      " Remove"
    )
  );
  box.replaceChildren(...parts);
}

// ---- values, saving, the rest -------------------------------------------------------

async function refreshValues() {
  try {
    const got = await (await fetch(urls.values, { credentials: "same-origin" })).json();
    for (const [key, value] of Object.entries(got.values ?? {})) setPreview(key, value);
    const device = $("device");
    device.dataset.on = got.connected ? "1" : "0";
    device.textContent = got.connected ? "● screen connected" : "○ screen not connected";
    // What the screen's firmware said of itself on its last check-in.
    const fw = got.firmware,
      notice = $("notice");
    const message = !fw
      ? ""
      : !fw.native
        ? "This screen's firmware cannot draw a native screen. It keeps showing dashboards until it has firmware with the native screen built in."
        : fw.store === false
          ? "This screen cannot keep its page: it got this firmware over the air, and the space for a page is only made when it is flashed over USB. It still works, but it asks the server for its page on every wake, which shows as two full refreshes, and it has nothing to show while the server is away. Flash it once over USB to fix that."
          : "";
    notice.hidden = !message;
    notice.textContent = message;
  } catch {
    /* the next round tries again */
  }
}

async function save() {
  status("Saving…");
  const resp = await fetch(urls.scene, {
    method: "PUT",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(doc),
  });
  const got = await resp.json().catch(() => ({}));
  status(
    !resp.ok
      ? (got.error ?? "Could not save.")
      : !$("enabled").checked
        ? 'Saved. Tick "Use on this screen" to show it.'
        : got.connected
          ? "Saved and sent to the screen."
          : "Saved. The screen takes it when it connects."
  );
  refreshValues();
}

let last = 0;
function frame(now) {
  if (tn._tnw_step(Math.round(last ? Math.min(now - last, 250) : 16))) {
    const p = tn._tnw_pixels();
    image.data.set(tn.HEAPU8.subarray(p, p + image.data.length));
    ctx.putImageData(image, 0, 0);
  }
  while (tn._tnw_take_action()) {
    /* a tap in the preview only shows; the screen's own taps act */
  }
  last = now;
  requestAnimationFrame(frame);
}

function point(e, down) {
  if (!tryIt) return;
  const r = canvas.getBoundingClientRect();
  tn._tnw_pointer(
    Math.round(((e.clientX - r.left) * W) / r.width),
    Math.round(((e.clientY - r.top) * H) / r.height),
    down ? 1 : 0
  );
}
canvas.addEventListener("pointerdown", (e) => {
  canvas.setPointerCapture(e.pointerId);
  point(e, true);
});
canvas.addEventListener("pointermove", (e) => {
  if (e.buttons) point(e, true);
});
canvas.addEventListener("pointerup", (e) => point(e, false));
canvas.addEventListener("pointercancel", (e) => point(e, false));

$("try").addEventListener("change", (e) => {
  tryIt = e.target.checked;
  sel = -1;
  drawOverlay();
  drawInspector();
});
$("save").addEventListener("click", save);
$("enabled").addEventListener("change", async (e) => {
  const resp = await fetch(urls.enabled, {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ enabled: e.target.checked }),
  });
  status(
    !resp.ok
      ? "Could not change that."
      : e.target.checked
        ? "On. The screen changes over at its next check-in."
        : "Off. The screen goes back to dashboards at its next check-in."
  );
});
$("undo").addEventListener("click", undo);
// A Tesserae theme reaches the screen as a palette: its colours, read off a probe
// element that carries the theme, as the themes page does.
function paletteOf(themeId, accent) {
  const probe = document.body.appendChild(el("div", { hidden: true }));
  probe.dataset.theme = themeId;
  const style = getComputedStyle(probe),
    pen = document.createElement("canvas").getContext("2d");
  const hex = (name) => {
    const raw = style.getPropertyValue(name).trim();
    if (!raw) return null;
    pen.fillStyle = "#000";
    pen.fillStyle = raw;
    return /^#[0-9a-f]{6}$/i.test(pen.fillStyle) ? pen.fillStyle : null;
  };
  const palette = {
    page: hex("--bg"),
    card: hex("--surface"),
    card_down: hex("--surface-sunken"),
    text: hex("--text-primary"),
    muted: hex("--text-muted"),
    line: hex("--edge"),
    accent: hex(`--accent-${accent}`),
    on_accent: hex("--on-accent"),
  };
  probe.remove();
  for (const key of Object.keys(palette)) if (!palette[key]) delete palette[key];
  return palette.page && palette.text ? palette : null;
}

function applyTheme(value, accent) {
  change(() => {
    delete doc.palette;
    delete doc.theme_id;
    delete doc.theme_accent;
    if (value.startsWith("=")) {
      doc.theme = value.slice(1);
      return;
    }
    const palette = paletteOf(value, accent);
    if (!palette) return status("That theme has no colours this page can read.");
    delete doc.theme;
    doc.theme_id = value;
    doc.theme_accent = accent;
    doc.palette = palette;
  });
}
$("theme").addEventListener("change", (e) =>
  applyTheme(e.target.value, Number($("accent").value) || 1)
);
$("accent").addEventListener("change", (e) => {
  if (doc.theme_id) applyTheme(doc.theme_id, Number(e.target.value));
});
$("look").addEventListener("change", (e) =>
  change(() => {
    if (e.target.value === "soft") delete doc.look;
    else doc.look = e.target.value;
  })
);
$("glass").addEventListener("change", async (e) => {
  kind = Number(e.target.value);
  await makeGlass();
  refresh();
  refreshValues();
});
$("ha-add").addEventListener("click", async () => {
  const entity = await pickEntity();
  if (entity) addNode(DOMAIN_TYPE[entity.domain] ?? "value", null, entity);
});

let jsonTimer = 0;
$("json").addEventListener("input", () => {
  clearTimeout(jsonTimer);
  jsonTimer = setTimeout(() => {
    let parsed;
    try {
      parsed = JSON.parse($("json").value);
    } catch (err) {
      $("error").textContent = "Not JSON: " + err.message;
      return;
    }
    history.push(JSON.stringify(doc));
    doc = parsed;
    normalise();
    sel = -1;
    refresh();
  }, 400);
});

document.addEventListener("keydown", (e) => {
  const typing = e.target.closest?.("input, textarea, select, dialog");
  if ((e.metaKey || e.ctrlKey) && e.key === "z" && !typing) {
    e.preventDefault();
    undo();
  }
  if ((e.key === "Delete" || e.key === "Backspace") && !typing && sel >= 0) {
    e.preventDefault();
    removeSelected();
  }
});
new ResizeObserver(() => {
  if (doc && !drag) drawOverlay();
}).observe(overlay);

$("glass").value = String(kind);
await makeGlass();
doc = await (await fetch(urls.scene, { credentials: "same-origin" })).json();
normalise();
drawPalette();
refresh();
fetch(urls.entities, { credentials: "same-origin" })
  .then((r) => r.json())
  .then((got) => {
    ha = got;
    drawInspector();
  })
  .catch(() => {});
await refreshValues();
setInterval(refreshValues, 3000);
requestAnimationFrame(frame);
