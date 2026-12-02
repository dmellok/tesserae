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
  preview: root.dataset.previewUrl,
  picture: root.dataset.pictureUrl,
  tesserae: root.dataset.tesseraeUrl,
  widgetData: root.dataset.widgetDataUrl,
};
// The glass's long and short sides. Which of them is the width is the scene's
// to say ("orientation"), so W and H follow the document.
const LONG = Number(root.dataset.glassW),
  SHORT = Number(root.dataset.glassH);
let W = LONG,
  H = SHORT;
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
const flag = (prop, label, fallback) => ({ prop, label, kind: "flag", fallback });

// What a component is to the editor. `keys`: the node's value properties, each
// with the suffix of its key and the value shown until something sets it.
const TYPES = {
  value: {
    name: "Value",
    ui: "hash",
    group: "show",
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
    group: "show",
    span: [1, 1],
    node: { label: "Gauge", icon: "drop", unit: "%" },
    keys: { bind: ["", 50] },
    fields: [text("unit", "Unit"), number("min", "From", 0), number("max", "To", 100)],
  },
  state: {
    name: "State",
    ui: "tag",
    group: "show",
    span: [1, 1],
    node: { label: "State", icon: "info" },
    keys: { bind: ["", "home"] },
    fields: [],
  },
  chart: {
    name: "Chart",
    ui: "chart-line",
    group: "show",
    span: [2, 1],
    node: { label: "Chart", icon: "chart-line" },
    keys: { bind: ["", 6], history: ["_history", [3, 4, 3, 5, 6, 5, 7, 6]] },
    fields: [text("unit", "Unit")],
  },
  weather: {
    name: "Weather",
    ui: "cloud-sun",
    group: "show",
    span: [2, 1],
    node: { label: "Outside", icon: "sun-horizon", unit: "°" },
    keys: {
      bind: ["", 12],
      condition: ["_condition", "partlycloudy"],
      forecast: [
        "_forecast",
        [
          { day: "Thu", condition: "sunny", high: 14 },
          { day: "Fri", condition: "rainy", high: 11 },
          { day: "Sat", condition: "cloudy", high: 12 },
        ],
      ],
    },
    fields: [text("unit", "Unit")],
  },
  clock: {
    name: "Clock",
    ui: "clock",
    group: "show",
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
    group: "show",
    span: [2, 1],
    node: { label: "List", icon: "list-checks" },
    keys: { bind: ["", ["First thing", "Second thing"]] },
    fields: [number("max", "Rows", 4)],
  },
  image: {
    name: "Picture",
    ui: "image",
    group: "show",
    span: [2, 2],
    node: { label: "Picture", icon: "camera" },
    keys: { bind: ["", null] },
    fields: [flag("frame", "In a card", true)],
  },
  text: {
    name: "Text",
    ui: "text-t",
    group: "show",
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
      choice("align", "Sits", [
        ["left", "Left"],
        ["center", "Centre"],
        ["right", "Right"],
      ]),
    ],
  },
  toggle: {
    name: "Switch",
    ui: "toggle-right",
    group: "control",
    span: [1, 1],
    node: { label: "Switch", icon: "plug" },
    keys: { bind: ["", false] },
    fields: [text("on", "Says when on", "On"), text("off", "Says when off", "Off")],
  },
  light: {
    name: "Light",
    ui: "lightbulb",
    group: "control",
    span: [1, 1],
    node: { label: "Light", icon: "lightbulb" },
    keys: { bind: ["", true], level: ["_level", 60] },
    fields: [],
  },
  slider: {
    name: "Slider",
    ui: "sliders-horizontal",
    group: "control",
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
    group: "control",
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
    group: "control",
    span: [2, 1],
    node: { label: "Player", icon: "music-notes" },
    keys: { bind: ["", "paused"], title: ["_title", "Nothing playing"], artist: ["_artist", ""] },
    fields: [],
  },
  actions: {
    name: "Keys",
    ui: "dots-three-circle",
    group: "control",
    span: [2, 1],
    node: { label: "Blind", icon: "garage" },
    keys: { bind: ["", "closed"] },
    fields: [],
  },
  chips: {
    name: "Choices",
    ui: "list-dashes",
    group: "control",
    span: [2, 1],
    node: { label: "Mode", icon: "sliders" },
    keys: { bind: ["", "Home"], options_bind: ["_options", ["Home", "Away", "Night"]] },
    fields: [],
  },
  button: {
    name: "Button",
    ui: "hand-tap",
    group: "control",
    span: [1, 1],
    node: { label: "Button", icon: "power" },
    fields: [],
  },
};

// The kind of component an entity becomes when added from Home Assistant.
const DOMAIN_TYPE = {
  light: "light",
  fan: "light",
  humidifier: "light",
  switch: "toggle",
  input_boolean: "toggle",
  siren: "toggle",
  lock: "toggle",
  cover: "actions",
  valve: "actions",
  vacuum: "actions",
  lawn_mower: "actions",
  alarm_control_panel: "actions",
  timer: "actions",
  sensor: "value",
  counter: "value",
  binary_sensor: "state",
  person: "state",
  device_tracker: "state",
  sun: "state",
  update: "state",
  zone: "state",
  climate: "climate",
  water_heater: "climate",
  media_player: "media",
  weather: "weather",
  scene: "button",
  script: "button",
  button: "button",
  input_button: "button",
  automation: "button",
  number: "slider",
  input_number: "slider",
  select: "chips",
  input_select: "chips",
  todo: "list",
  calendar: "list",
  camera: "image",
  image: "image",
};
// A sensor that says a word is a state, not a number.
const typeFor = (e) =>
  e.domain === "sensor" && Number.isNaN(Number(e.state))
    ? "state"
    : (DOMAIN_TYPE[e.domain] ?? "state");

// The kinds of entity a component is made for: they lead the picker when it is
// opened from that component. Any entity can still be chosen.
const ACCEPTS = {
  toggle: ["switch", "input_boolean", "light", "fan", "lock", "siren", "humidifier", "automation"],
  light: ["light", "fan", "humidifier"],
  value: ["sensor", "counter", "number", "input_number"],
  chart: ["sensor", "number", "input_number"],
  gauge: ["sensor", "number", "input_number"],
  state: ["binary_sensor", "person", "device_tracker", "sun", "update", "sensor"],
  slider: ["number", "input_number", "light", "fan", "cover", "humidifier"],
  climate: ["climate", "water_heater"],
  media: ["media_player"],
  weather: ["weather"],
  button: ["scene", "script", "button", "input_button", "automation"],
  actions: ["cover", "valve", "vacuum", "lawn_mower", "alarm_control_panel", "timer"],
  chips: ["select", "input_select", "climate", "fan"],
  image: ["camera", "image", "media_player", "person"],
  list: ["todo", "calendar"],
};

// Home Assistant's kinds as the picker names and draws them.
const DOMAINS = {
  light: ["Lights", "lightbulb"],
  switch: ["Switches", "toggle-right"],
  input_boolean: ["Toggles", "toggle-left"],
  sensor: ["Sensors", "gauge"],
  binary_sensor: ["On or off sensors", "radio-button"],
  climate: ["Climate", "thermometer"],
  water_heater: ["Water heaters", "drop-half"],
  media_player: ["Players", "speaker-high"],
  weather: ["Weather", "cloud-sun"],
  cover: ["Covers", "garage"],
  valve: ["Valves", "pipe"],
  fan: ["Fans", "fan"],
  humidifier: ["Humidifiers", "drop"],
  lock: ["Locks", "lock"],
  siren: ["Sirens", "megaphone"],
  scene: ["Scenes", "palette"],
  script: ["Scripts", "scroll"],
  automation: ["Automations", "robot"],
  button: ["Buttons", "hand-tap"],
  input_button: ["Button helpers", "hand-tap"],
  person: ["People", "user"],
  device_tracker: ["Trackers", "map-pin"],
  zone: ["Zones", "map-trifold"],
  camera: ["Cameras", "camera"],
  image: ["Images", "image"],
  vacuum: ["Vacuums", "broom"],
  lawn_mower: ["Mowers", "leaf"],
  alarm_control_panel: ["Alarms", "shield-check"],
  todo: ["To-do lists", "list-checks"],
  calendar: ["Calendars", "calendar"],
  select: ["Selects", "list-dashes"],
  input_select: ["Dropdowns", "list-dashes"],
  number: ["Numbers", "sliders-horizontal"],
  input_number: ["Number helpers", "sliders-horizontal"],
  counter: ["Counters", "plus-circle"],
  timer: ["Timers", "timer"],
  sun: ["Sun", "sun"],
  update: ["Updates", "package"],
};
const domainName = (d) =>
  DOMAINS[d]?.[0] ?? d.replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());
const domainIcon = (d) => DOMAINS[d]?.[1] ?? "circle-dashed";

// The keys a card of keys gets for a kind of entity: an icon and the service it calls.
const KEYSETS = {
  cover: [
    "garage",
    ["arrow-up", "open_cover"],
    ["pause", "stop_cover"],
    ["arrow-down", "close_cover"],
  ],
  valve: ["drop", ["arrow-up", "open_valve"], ["arrow-down", "close_valve"]],
  vacuum: ["robot", ["play", "start"], ["pause", "pause"], ["house", "return_to_base"]],
  lawn_mower: ["leaf", ["play", "start_mowing"], ["pause", "pause"], ["house", "dock"]],
  alarm_control_panel: [
    "shield-check",
    ["shield-check", "alarm_arm_away"],
    ["house", "alarm_arm_home"],
    ["lock-open", "alarm_disarm"],
  ],
  timer: ["timer", ["play", "start"], ["pause", "pause"], ["x", "cancel"]],
};
// The icon a reading or a state gets from what Home Assistant says it is of.
const CLASS_ICON = {
  temperature: "thermometer",
  humidity: "drop",
  moisture: "drop",
  battery: "battery-full",
  power: "lightning",
  energy: "lightning",
  illuminance: "sun",
  carbon_dioxide: "leaf",
  door: "door",
  window: "door",
  garage_door: "garage",
  lock: "lock",
  motion: "user",
  occupancy: "users",
  presence: "users",
  smoke: "fire",
  plug: "plug",
  connectivity: "wifi-high",
  wind_speed: "wind",
};
const DOMAIN_ICON = { person: "user", device_tracker: "map-pin", sun: "sun", update: "package" };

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
// A node anywhere on the page, by its path of child indexes from the page's
// root ([2, 0]: the root's third child's first). `sel` stays the index of a
// component on a grid page; `deep` is for everything else: what is inside a
// card, and anything on a page that is drawn freely.
let deep = null,
  freeDrag = null;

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
  [W, H] = doc?.orientation === "portrait" ? [SHORT, LONG] : [LONG, SHORT];
  canvas.width = W;
  canvas.height = H;
  $("glassbox").dataset.upright = W < H ? "1" : "0";
  pictures.clear();
  const fresh = await createTn();
  if (!fresh._tnw_create(W, H, kind)) throw new Error("the preview could not start");
  tn = fresh;
  image = ctx.createImageData(W, H);
  canvas.dataset.paper = kind === 0 ? "0" : "1";
  $("theme-wrap").hidden = kind !== 0;
  $("accent-wrap").hidden = kind !== 0 || !doc?.theme_id;
}

// A picture the renderer asks for: fetched in the glass's own pixels, of the
// source the document gives its key, saved or not. Kept a short while, since
// every change to the document builds the page again and asks again.
const pictures = new Map();
const INKS = [0, 4, 2];
async function loadPicture(glass, key, w, h) {
  const source = doc.sources?.[key];
  if (!source?.picture) return;
  const name = JSON.stringify([source, w, h, kind]);
  let got = pictures.get(name);
  if (!got || Date.now() - got.at > 20000) {
    got = {
      at: Date.now(),
      bytes: fetch(urls.picture, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ source, w, h, inks: INKS[kind] }),
      })
        .then((r) => (r.ok ? r.arrayBuffer() : null))
        .catch(() => null),
    };
    pictures.set(name, got);
  }
  const buffer = await got.bytes;
  if (!buffer) return pictures.delete(name);
  const bytes = new Uint8Array(buffer);
  if (glass !== tn || bytes.length !== w * h * tn._tnw_image_bpp()) return;
  const p = tn._malloc(bytes.length);
  tn.HEAPU8.set(bytes, p);
  withString(key, (k) => tn._tnw_set_image(k, w, h, p));
  tn._free(p);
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
  for (const prop of [
    "action",
    "action_next",
    "action_previous",
    "action_level",
    "entity",
    "art",
    "widget",
  ])
    delete node[prop];
  const eid = entity?.entity_id,
    d = entity?.domain;
  const act = (name, spec) => {
    doc.actions[`${id}.${name}`] = spec;
    return `${id}.${name}`;
  };
  const src = (suffix, spec) => {
    doc.sources[id + suffix] = { ha: eid, ...spec };
  };
  // How much, for the kinds that have a level: the attribute it is read from,
  // the service that sets it and under which name, and what full is.
  const LEVELS = {
    light: ["brightness", "light.turn_on", "brightness_pct", 255],
    fan: ["percentage", "fan.set_percentage", "percentage", 0],
    cover: ["current_position", "cover.set_cover_position", "position", 0],
    humidifier: ["humidity", "humidifier.set_humidity", "humidity", 0],
  };
  const levelSource = (suffix, level) =>
    src(suffix, { attribute: level[0], ...(level[3] ? { percent_of: level[3] } : {}) });
  if (entity) {
    node.entity = eid;
    if (T.node.label === node.label || !node.label) node.label = entity.name;
    const icon = CLASS_ICON[entity.device_class] ?? DOMAIN_ICON[d];
    if (icon && node.icon === T.node.icon && ["value", "state", "gauge"].includes(node.type))
      node.icon = icon;
  }
  switch (node.type) {
    case "value":
    case "gauge":
      if (entity) {
        src("", {});
        if (entity.unit) node.unit = entity.unit;
      }
      break;
    case "state":
      if (entity) src("", {});
      break;
    case "chart":
      if (entity) {
        src("", {});
        doc.sources[id + "_history"] = { history: eid, hours: 24, points: 48 };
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
    case "light": {
      if (!entity) {
        node.action = act("tap", { set: id });
        node.action_level = act("level", { set: id + "_level" });
        break;
      }
      const level = LEVELS[d];
      src("", {});
      node.action = act("tap", {
        ha: `${d}.toggle`,
        on: `${d}.turn_on`,
        off: `${d}.turn_off`,
        entity_id: eid,
      });
      if (d === "fan") node.icon = "fan";
      if (d === "humidifier") node.icon = "drop";
      if (level) {
        levelSource("_level", level);
        node.action_level = act("level", { ha: level[1], entity_id: eid, value_key: level[2] });
      } else {
        // Nothing to say how much of: a switch that fills, without the bar.
        delete node.level;
        delete doc.data[id + "_level"];
      }
      break;
    }
    case "slider": {
      const level = LEVELS[d];
      if (!entity) node.action = act("set", { set: id });
      else if (level) {
        levelSource("", level);
        node.max = 100;
        node.unit = "%";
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
        ha: `${d === "water_heater" ? d : "climate"}.set_temperature`,
        entity_id: eid,
        value_key: "temperature",
      });
      break;
    case "media":
      if (!entity) break;
      src("", {});
      src("_title", { attribute: "media_title" });
      src("_artist", { attribute: "media_artist" });
      // The cover is a picture: its word changes with the track.
      node.art = id + "_art";
      doc.sources[id + "_art"] = { picture: { ha: eid } };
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
        doc.sources[id + "_forecast"] = { forecast: eid };
      }
      break;
    case "actions": {
      const set = KEYSETS[d];
      if (entity) src("", {});
      if (set) {
        node.icon = set[0];
        node.keys = set.slice(1).map(([icon, service], i) => ({
          icon,
          action: act("k" + i, { ha: `${d}.${service}`, entity_id: eid }),
        }));
      } else if (entity) {
        node.keys = [
          { icon: "power", action: act("k0", { ha: "homeassistant.toggle", entity_id: eid }) },
        ];
      } else {
        node.keys = [
          ["arrow-up", "open"],
          ["pause", "stopped"],
          ["arrow-down", "closed"],
        ].map(([icon, to], i) => ({ icon, action: act("k" + i, { set: id, to }) }));
      }
      break;
    }
    case "chips": {
      if (!entity) {
        node.action = act("pick", { set: id });
        break;
      }
      const [options, service, name, attribute] =
        d === "climate"
          ? ["hvac_modes", "climate.set_hvac_mode", "hvac_mode"]
          : d === "fan"
            ? ["preset_modes", "fan.set_preset_mode", "preset_mode", "preset_mode"]
            : ["options", `${d}.select_option`, "option"];
      src("", attribute ? { attribute } : {});
      src("_options", { attribute: options });
      node.action = act("pick", { ha: service, entity_id: eid, value_key: name });
      break;
    }
    case "list":
      if (!entity) break;
      if (d === "todo") {
        doc.sources[id] = { todo: eid };
        node.action = act("tick", { todo: eid });
        node.icon = "list-checks";
      } else if (d === "calendar") {
        doc.sources[id] = { calendar: eid, days: 2 };
        node.icon = "calendar";
      } else src("", {});
      break;
    case "image":
      if (entity)
        doc.sources[id] =
          d === "camera" ? { picture: { ha: eid }, every: 30 } : { picture: { ha: eid } };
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

function addNode(type, at, entity = null, tweak = null) {
  const T = TYPES[type],
    g = grid();
  if (!g) {
    // On a page drawn freely a component goes into the box picked, or the page's own.
    const into = deep && isFree(nodeAt(deep)) ? deep : [];
    const box = nodeAt(into);
    if (!isFree(box)) return status("Pick a box to put it in.");
    return change(() => {
      const node = { type, id: newId(), x: 24, y: 24, w: 240, h: 170, ...structuredClone(T.node) };
      wire(node, entity);
      tweak?.(node);
      box.children ??= [];
      box.children.push(node);
      sel = -1;
      deep = [...into, box.children.length - 1];
    });
  }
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
    tweak?.(node);
    g.children.push(node);
    sel = g.children.length - 1;
  });
}

function removeSelected() {
  if (deep) {
    const path = deep;
    return change(() => {
      const [gone] = nodeAt(path.slice(0, -1)).children.splice(path[path.length - 1], 1);
      if (gone?.id) forget(gone.id);
      sel = -1;
      deep = null;
    });
  }
  if (sel < 0) return;
  change(() => {
    const [gone] = kids().splice(sel, 1);
    if (gone.id) forget(gone.id);
    sel = -1;
    deep = null;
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
  deep = null;
  reshape();
}

// Draw the document again, on a glass turned the way it now says.
async function reshape() {
  if (LONG !== SHORT && (doc.orientation === "portrait") !== W < H) {
    await makeGlass();
    refresh();
    return refreshValues();
  }
  refresh();
}

// Turn every grid page for the other orientation: columns and rows change
// places, and the components are laid out again in reading order at the sizes
// they had, on as many rows as that takes.
function turnPages() {
  const was = page;
  doc.pages.forEach((p, i) => {
    const g = p.root;
    if (g?.type !== "grid") return;
    page = i;
    [g.cols, g.rows] = [g.rows, g.cols];
    const order = [...(g.children ?? [])].sort(
      (a, b) => (a.at?.[1] ?? 99) - (b.at?.[1] ?? 99) || (a.at?.[0] ?? 99) - (b.at?.[0] ?? 99)
    );
    for (const n of order) delete n.at;
    for (const n of order) {
      const span = [Math.min(spanOf(n)[0], g.cols), spanOf(n)[1]];
      let at = firstFree(span[0], Math.min(span[1], g.rows));
      while (!at && g.rows < 12) {
        g.rows++;
        at = firstFree(span[0], Math.min(span[1], g.rows));
      }
      n.span = [span[0], Math.min(span[1], g.rows)];
      if (at) n.at = at;
    }
  });
  page = was;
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
  {
    // A cadence the list does not have (an agent's, say) is shown as it is.
    const wake = $("wake");
    const asked = Number(doc.wake_every) > 0 ? String(Math.round(Number(doc.wake_every))) : "";
    wake.querySelector("[data-own]")?.remove();
    if (asked && ![...wake.options].some((o) => o.value === asked)) {
      const own = new Option(`Every ${asked} s`, asked);
      own.dataset.own = "";
      wake.add(own);
    }
    wake.value = asked;
  }
  $("orient").value = doc.orientation === "portrait" ? "portrait" : "landscape";
  $("theme").value = doc.theme_id ?? (doc.theme === "light" ? "=light" : "=dark");
  if (!$("theme").value) $("theme").value = "=dark";
  $("accent").value = String(doc.theme_accent ?? 1);
  $("accent-wrap").hidden = kind !== 0 || !doc.theme_id;
  drawPages();
  drawSteppers();
  drawOverlay();
  drawInspector();
  drawTree();
}

function drawPages() {
  $("pages").replaceChildren(
    ...doc.pages.map((p, i) => {
      const tab = el("button", {
        type: "button",
        textContent: (p.detail ? "↳ " : "") + (p.title || `Page ${i + 1}`),
        role: "tab",
        onclick: () => {
          page = i;
          sel = -1;
          deep = null;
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
            deep = null;
          }),
      },
      phIcon("plus")
    ),
    el(
      "button",
      {
        type: "button",
        title: "Add a page to draw on freely",
        onclick: () =>
          change(() => {
            doc.pages.push({ id: "page" + newId(), root: { type: "box", children: [] } });
            page = doc.pages.length - 1;
            sel = -1;
          }),
      },
      phIcon("pencil-simple")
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
      ? "Drag a component to move it, drag its corner to size it. Click it again to pick what is inside it."
      : isFree(rootNode())
        ? "Click anything to pick it, drag to move it, drag its corner to size it. Shift snaps, arrows nudge."
        : "Click to pick a part of this page. Its layout is edited under Scene JSON.";
  if (!g || !geo) return drawPick();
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
  drawPick();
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

// ---- any node, wherever it is -------------------------------------------------

const rootNode = () => doc.pages[page]?.root;
const nodeAt = (path) => path.reduce((n, i) => n?.children?.[i], rootNode());
const isFree = (n) => n?.type === "box" && (!n.layout || n.layout === "free");
const designPx = (glassPx) => Math.round((glassPx * 100) / tn._tnw_scale_pct());

function rectAt(path) {
  const p = withString(path.join("/"), (text) => tn._tnw_node_rect(text));
  if (!p) return null;
  const [x, y, w, h] = tn.HEAP32.subarray(p >> 2, (p >> 2) + 4);
  return { x, y, w, h };
}

// The innermost node under a point of the overlay.
function hitPath(e) {
  const [x, y] = local(e),
    s = W / overlay.clientWidth;
  const p = tn._tnw_node_at(Math.round(x * s), Math.round(y * s));
  if (!p) return null;
  const text = tn.UTF8ToString(p);
  return text === "" ? [] : text.split("/").map(Number);
}

function pickDeep(path) {
  queueMicrotask(drawTree);
  sel = -1;
  deep = path && path.length ? path : null;
  if (deep && deep.length === 1 && grid()) {
    sel = deep[0];
    deep = null;
  }
  drawOverlay();
  drawInspector();
}

// The frame round the node picked, with a corner to size it by when it stands
// in a box that places its children freely.
function drawPick() {
  if (!deep || tryIt) return;
  const r = rectAt(deep);
  if (!r) return;
  const s = overlay.clientWidth / W;
  const pick = el("div", { className: "ne-pick" });
  place(pick, { left: r.x * s, top: r.y * s, width: r.w * s, height: r.h * s });
  if (isFree(nodeAt(deep.slice(0, -1)))) {
    pick.dataset.free = "1";
    pick.append(el("div", { className: "ne-handle" }));
  }
  overlay.append(pick);
}

// Where a node stands in its box, in design pixels, whatever it is anchored to.
function placeOf(path) {
  const r = rectAt(path),
    pr = rectAt(path.slice(0, -1)),
    parent = nodeAt(path.slice(0, -1));
  if (!r || !pr) return null;
  const pad = Number(parent.pad) || 0;
  return {
    x: designPx(r.x - pr.x) - pad,
    y: designPx(r.y - pr.y) - pad,
    w: designPx(r.w),
    h: designPx(r.h),
  };
}

function startFreeDrag(e, sizing) {
  const at = placeOf(deep);
  if (!at) return;
  freeDrag = { sizing, from: local(e), at, now: { ...at }, moved: false };
  try {
    overlay.setPointerCapture(e.pointerId);
  } catch {
    /* a pointer that is already gone */
  }
  e.preventDefault();
}

function moveFreeDrag(e) {
  const d = freeDrag,
    [x, y] = local(e),
    s = W / overlay.clientWidth;
  const dx = designPx((x - d.from[0]) * s),
    dy = designPx((y - d.from[1]) * s);
  // Shift holds it to steps of eight, the grid most pages are drawn on.
  const snap = (v) => (e.shiftKey ? Math.round(v / 8) * 8 : v);
  d.now = d.sizing
    ? { ...d.at, w: Math.max(8, snap(d.at.w + dx)), h: Math.max(8, snap(d.at.h + dy)) }
    : { ...d.at, x: snap(d.at.x + dx), y: snap(d.at.y + dy) };
  d.moved = dx !== 0 || dy !== 0;
  const r = rectAt(deep),
    k = overlay.clientWidth / W,
    px = (v) => (v * tn._tnw_scale_pct()) / 100;
  if (r)
    showGhost(
      {
        left: (r.x + px(d.now.x - d.at.x)) * k,
        top: (r.y + px(d.now.y - d.at.y)) * k,
        width: px(d.now.w) * k,
        height: px(d.now.h) * k,
      },
      false
    );
}

function endFreeDrag() {
  const d = freeDrag;
  freeDrag = null;
  dropGhost();
  if (!d?.moved) return;
  change(() => {
    const node = nodeAt(deep);
    if (d.sizing) {
      node.w = d.now.w;
      node.h = d.now.h;
    } else {
      // Its place is now said from the box's top left corner, in pixels.
      delete node.anchor;
      node.x = d.now.x;
      node.y = d.now.y;
    }
  });
}

// A thin outline of whatever is under the pointer, so it can be seen what a
// click would pick before it is made.
let hover = null;
function showHover(e) {
  if (tryIt || drag || freeDrag) return;
  const path = hitPath(e);
  const r = path && path.length ? rectAt(path) : null;
  if (!r) {
    hover?.remove();
    hover = null;
    return;
  }
  if (!hover?.isConnected) hover = overlay.appendChild(el("div", { className: "ne-hover" }));
  const s = overlay.clientWidth / W;
  place(hover, { left: r.x * s, top: r.y * s, width: r.w * s, height: r.h * s });
}
overlay.addEventListener("pointerleave", () => {
  hover?.remove();
  hover = null;
});

const LAYOUT_NAMES = { card: "Card", row: "Row", col: "Column", grid: "Grid", space: "Space" };
const describe = (n) =>
  (FREE_PARTS[n.type]?.[0] ?? TYPES[n.type]?.name ?? LAYOUT_NAMES[n.type] ?? n.type) +
  (n.label || n.text || n.icon ? " · " + String(n.label || n.text || n.icon).slice(0, 18) : "");

// Every element of the page as a list, each a click away.
function drawTree() {
  let tree = root.querySelector(".ne-tree");
  if (!tree) {
    tree = el("div", { className: "ne-tree" });
    $("palette").parentElement.append(el("h2", { textContent: "On this page" }), tree);
  }
  const rows = [];
  const walk = (node, path) => {
    (node.children ?? []).forEach((child, i) => {
      const at = [...path, i];
      const picked = deep ? deep.join() === at.join() : at.length === 1 && grid() && sel === i;
      const row = el("button", {
        type: "button",
        textContent: describe(child),
        onclick: () => pickDeep(at),
      });
      row.style.paddingLeft = 6 + (at.length - 1) * 12 + "px";
      if (picked) row.setAttribute("aria-current", "true");
      rows.push(row);
      walk(child, at);
    });
  };
  if (rootNode()) walk(rootNode(), []);
  tree.replaceChildren(
    ...(rows.length ? rows : [el("p", { className: "ne-hint", textContent: "Nothing yet." })])
  );
}

// A grid page becomes one drawn freely: every component stays where it is, now
// placed by its own pixels, so it can be dragged and sized without the cells.
function freeThePage() {
  const g = grid(),
    pr = rectAt([]);
  if (!g || !pr) return;
  const placed = g.children.map((_, i) => rectAt([i]));
  change(() => {
    const here = doc.pages[page];
    here.root = {
      type: "box",
      children: g.children.map((child, i) => {
        const r = placed[i];
        const next = { ...child };
        delete next.at;
        delete next.span;
        return r
          ? {
              ...next,
              x: designPx(r.x - pr.x),
              y: designPx(r.y - pr.y),
              w: designPx(r.w),
              h: designPx(r.h),
            }
          : next;
      }),
    };
    sel = -1;
  });
}

// What can be put in a box that is drawn freely, and what each starts as.
const FREE_PARTS = {
  box: ["Box", "square", { w: 160, h: 100, radius: 12, border: "#000000", border_width: 2 }],
  text: ["Text", "text-t", { text: "Text", font: "semibold", font_size: 24 }],
  icon: ["Icon", "star", { icon: "star", size: 32 }],
  key: ["Key", "hand-tap", { icon: "power", size: 64 }],
  bar: ["Bar", "minus", { w: 200, bind: "", size: 12 }],
  arc: ["Ring", "circle-notch", { w: 90, h: 90, start: 135, end: 45, width: 8 }],
  graph: ["Graph", "chart-line", { w: 260, h: 120, history: "" }],
  stepper: ["Stepper", "plus-minus", { w: 240, bind: "", min: 0, max: 100, step: 1 }],
  segments: ["Segments", "rows", { w: 300, options: ["One", "Two", "Three"], bind: "" }],
  line: [
    "Line",
    "line-segment",
    {
      points: [
        [0, 0],
        [120, 0],
      ],
      width: 3,
    },
  ],
};

function addFree(type, into) {
  const box = nodeAt(into);
  if (!isFree(box)) return;
  change(() => {
    box.children ??= [];
    box.children.push({ type, x: 24, y: 24, ...structuredClone(FREE_PARTS[type][2]) });
    sel = -1;
    deep = [...into, box.children.length - 1];
  });
}

const freeAdders = (into) => [
  el("h2", { textContent: "Add here" }),
  el(
    "div",
    { className: "ne-adders" },
    ...Object.entries(FREE_PARTS).map(([type, [name, ui]]) =>
      el(
        "button",
        { type: "button", title: name, onclick: () => addFree(type, into) },
        phIcon(ui),
        name
      )
    )
  ),
];

// The fields a part is edited by. "color" is a colour of the scene: a hex, or a
// name from the theme (text, card, accent ...).
const colour = (prop, label) => ({ prop, label, kind: "color" });
const FONTS = ["regular", "semibold", "display", "outfit", "pixel", "pixel-bold", "dot"].map(
  (f) => [f, f]
);
const LOOK = [
  colour("fill", "Fill"),
  colour("border", "Border"),
  number("border_width", "Border width", 2),
  text("radius", "Radius", "0, or full"),
  colour("color", "Text colour"),
];
const PART_FIELDS = {
  text: [
    text("text", "Text"),
    text("bind", "Shows value"),
    choice("font", "Face", [["", "As the page"], ...FONTS]),
    number("font_size", "Size"),
    colour("color", "Colour"),
    choice("align", "Sits", [
      ["left", "Left"],
      ["center", "Centre"],
      ["right", "Right"],
    ]),
    text("unit", "Unit after a number"),
  ],
  icon: [text("icon", "Icon"), number("size", "Size", 24), colour("color", "Colour")],
  key: [
    text("icon", "Icon"),
    text("label", "Word under it"),
    number("size", "Size", 44),
    text("action", "Action"),
    flag("hold", "Needs a long press", false),
  ],
  box: [
    ...LOOK,
    text("action", "Action"),
    text("bind", "Follows value"),
    flag("toggle", "Is a switch", false),
    flag("hold", "Needs a long press", false),
    choice("layout", "Lays out", [
      ["", "Freely"],
      ["row", "In a row"],
      ["col", "In a column"],
    ]),
  ],
  bar: [
    text("bind", "Shows value"),
    number("min", "From", 0),
    number("max", "To", 100),
    number("size", "Thickness", 8),
    text("action", "Action when dragged"),
  ],
  arc: [
    text("bind", "Fills to value"),
    number("start", "From angle", 0),
    number("end", "To angle", 360),
    number("width", "Thickness", 4),
    colour("color", "Colour"),
    colour("track", "Track"),
  ],
  graph: [
    text("history", "History value"),
    text("history2", "Second history"),
    choice("kind", "Drawn as", [
      ["line", "A line"],
      ["bars", "Bars"],
    ]),
    flag("range", "Show its range", false),
    text("unit", "Unit"),
  ],
  stepper: [
    text("bind", "Value"),
    text("action", "Action"),
    number("min", "From", 0),
    number("max", "To", 100),
    number("step", "Step", 1),
    text("unit", "Unit"),
    number("size", "Key size", 64),
  ],
  segments: [text("bind", "Value"), text("action", "Action"), number("size", "Height", 56)],
  line: [number("width", "Thickness", 2), colour("color", "Colour")],
};

function drawDeep() {
  const box = $("inspector"),
    path = deep,
    node = nodeAt(path);
  if (!node) {
    deep = null;
    return drawInspector();
  }
  const parent = nodeAt(path.slice(0, -1)),
    free = isFree(parent);
  const set = (prop, value) =>
    change(() => {
      if (value === "" || value === undefined || Number.isNaN(value)) delete node[prop];
      else node[prop] = value;
    });
  const nameOf = (n) =>
    FREE_PARTS[n.type]?.[0] ?? TYPES[n.type]?.name ?? LAYOUT_NAMES[n.type] ?? n.type;
  // The way back out: the page, and every box this one is in.
  const crumbs = el("div", { className: "ne-crumbs" });
  crumbs.append(
    el("button", { type: "button", textContent: "Page", onclick: () => pickDeep(null) })
  );
  path.forEach((_, i) => {
    const upTo = path.slice(0, i + 1);
    crumbs.append(
      " › ",
      el("button", {
        type: "button",
        textContent: nameOf(nodeAt(upTo)),
        disabled: i === path.length - 1,
        onclick: () => pickDeep(upTo),
      })
    );
  });
  const parts = [crumbs, el("h2", { textContent: nameOf(node) })];
  const numberInput = (prop, fallback) =>
    el("input", {
      type: "number",
      step: "any",
      value: typeof node[prop] === "number" ? node[prop] : "",
      placeholder: node[prop] ?? fallback ?? "",
      onchange: (e) => set(prop, e.target.value === "" ? "" : Number(e.target.value)),
    });
  if (free) {
    const at = placeOf(path) ?? {};
    const row = (a, b) =>
      el(
        "div",
        { className: "ne-field-row" },
        field(a.toUpperCase(), numberInput(a, at[a])),
        field(b.toUpperCase(), numberInput(b, at[b]))
      );
    parts.push(row("x", "y"), row("w", "h"));
  }
  for (const f of PART_FIELDS[node.type] ?? []) {
    let control;
    if (f.kind === "flag") {
      parts.push(
        el(
          "label",
          { className: "ne-check" },
          el("input", {
            type: "checkbox",
            checked: node[f.prop] ?? f.fallback,
            onchange: (e) => set(f.prop, e.target.checked === f.fallback ? "" : e.target.checked),
          }),
          " " + f.label
        )
      );
      continue;
    }
    if (f.kind === "choice") {
      control = el(
        "select",
        { onchange: (e) => set(f.prop, e.target.value) },
        ...f.options.map(([value, label]) => el("option", { value, textContent: label }))
      );
      control.value = node[f.prop] ?? f.options[0][0];
    } else if (f.kind === "number") control = numberInput(f.prop, f.fallback);
    else if (f.kind === "color") {
      const hex = /^#[0-9a-f]{6}$/i.test(node[f.prop] ?? "") ? node[f.prop] : "#000000";
      control = el(
        "span",
        { className: "ne-colour" },
        el("input", { type: "color", value: hex, onchange: (e) => set(f.prop, e.target.value) }),
        el("input", {
          type: "text",
          value: node[f.prop] ?? "",
          placeholder: "none",
          onchange: (e) => set(f.prop, e.target.value.trim()),
        })
      );
    } else {
      const raw = node[f.prop];
      control = el("input", {
        type: "text",
        value: raw ?? "",
        placeholder: f.placeholder ?? "",
        onchange: (e) => {
          const v = e.target.value;
          set(f.prop, f.prop === "radius" && v !== "" && !Number.isNaN(Number(v)) ? Number(v) : v);
        },
      });
    }
    parts.push(field(f.label, control));
  }
  // Everything else a node can say, as it is written.
  const own = Object.fromEntries(Object.entries(node).filter(([k]) => k !== "children"));
  const raw = el("textarea", {
    className: "ne-raw",
    spellcheck: false,
    value: JSON.stringify(own, null, 1),
  });
  raw.onchange = () => {
    let parsed;
    try {
      parsed = JSON.parse(raw.value);
    } catch (err) {
      return status("Not JSON: " + err.message);
    }
    status("");
    change(() => {
      for (const k of Object.keys(node)) if (k !== "children") delete node[k];
      Object.assign(node, parsed);
    });
  };
  parts.push(
    el("details", { className: "ne-rawbox" }, el("summary", { textContent: "As JSON" }), raw)
  );
  if (isFree(node)) parts.push(el("hr"), ...freeAdders(path));
  const siblings = parent.children,
    index = path[path.length - 1];
  const shift = (by) => () =>
    change(() => {
      const to = index + by;
      if (to < 0 || to >= siblings.length) return;
      siblings.splice(to, 0, siblings.splice(index, 1)[0]);
      deep = [...path.slice(0, -1), to];
    });
  parts.push(
    el("hr"),
    el(
      "div",
      { className: "ne-field-row" },
      el("button", { type: "button", className: "btn", onclick: shift(1) }, "Forward"),
      el("button", { type: "button", className: "btn", onclick: shift(-1) }, "Back")
    ),
    el(
      "button",
      {
        type: "button",
        className: "btn",
        onclick: () =>
          change(() => {
            const copy = structuredClone(node);
            if (typeof copy.x === "number") copy.x += 16;
            if (typeof copy.y === "number") copy.y += 16;
            delete copy.id;
            siblings.splice(index + 1, 0, copy);
            deep = [...path.slice(0, -1), index + 1];
          }),
      },
      "Duplicate"
    ),
    el(
      "button",
      { type: "button", className: "btn ne-remove", onclick: removeSelected },
      phIcon("trash"),
      " Remove"
    )
  );
  box.replaceChildren(...parts);
}

// ---- moving and sizing --------------------------------------------------------

const local = (e) => {
  const r = overlay.getBoundingClientRect();
  return [e.clientX - r.left, e.clientY - r.top];
};

overlay.addEventListener("pointerdown", (e) => {
  if (e.target.closest(".ne-pick") && deep) {
    // The node already picked: drag it, or size it by its corner, in a free box.
    if (isFree(nodeAt(deep.slice(0, -1))))
      startFreeDrag(e, e.target.classList.contains("ne-handle"));
    return;
  }
  if (!grid()) {
    // A page drawn freely: a click picks what is under it, and can drag it at once.
    const path = hitPath(e);
    pickDeep(path);
    if (deep && isFree(nodeAt(deep.slice(0, -1)))) startFreeDrag(e, false);
    return;
  }
  const target = e.target.closest(".ne-node");
  if (!target) {
    if (sel !== -1) {
      sel = -1;
      deep = null;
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
    again: sel === index,
    path: hitPath(e),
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
  if (freeDrag) return moveFreeDrag(e);
  if (!drag) return showHover(e);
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
  if (freeDrag) return endFreeDrag();
  const d = drag;
  drag = null;
  if (d?.moved && d.ok)
    change(() => {
      const n = kids()[d.index];
      n.at = d.at;
      n.span = d.span;
    });
  else if (d) dropGhost();
  // A click on a component that was already picked picks what is under it.
  if (d && !d.moved && d.again && d.path && d.path.length > 1) pickDeep(d.path);
}
overlay.addEventListener("pointerup", endDrag);
overlay.addEventListener("dblclick", (e) => {
  if (!grid()) return;
  const path = hitPath(e);
  if (path && path.length > 1) pickDeep(path);
});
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
  const button = ([type, T]) => {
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
  };
  const group = (name, title) => [
    el("h3", { className: "ne-palette-head", textContent: title }),
    ...Object.entries(TYPES)
      .filter(([, T]) => T.group === name)
      .map(button),
  ];
  $("palette").replaceChildren(...group("show", "Show"), ...group("control", "Control"));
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

// Home Assistant's entities: kinds down the side, a search over all of them,
// and each row with what the entity says right now. `prefer` names the kinds
// the asking component is made for; they come first.
const LIT = new Set(["on", "open", "playing", "home", "unlocked", "heat", "cool", "cleaning"]);
function pickEntity(prefer = null, title = "Home Assistant") {
  if (!ha.configured) {
    status("Home Assistant is not set up on this server (Settings, Widgets, Home Assistant Core).");
    return Promise.resolve(null);
  }
  const dialog = $("ha"),
    rail = $("ha-rail"),
    list = $("ha-list"),
    search = $("ha-search");
  $("ha-title").textContent = title;
  search.value = "";
  let domain = "";
  const rank = (d) => (prefer?.includes(d) ? 0 : d in DOMAIN_TYPE ? 1 : 2);
  return new Promise((resolve) => {
    const done = (value) => {
      resolve(value);
      dialog.close();
    };
    const row = (e) => {
      const said = e.state == null ? "" : String(e.state).replace(/_/g, " ");
      const state = el("span", {
        className: "ne-ha-state",
        textContent: said + (e.unit ? " " + e.unit : ""),
      });
      state.dataset.lit = LIT.has(e.state) ? "1" : "0";
      return el(
        "button",
        { type: "button", className: "ne-ha-row", title: e.entity_id, onclick: () => done(e) },
        el("span", { className: "ne-ha-ico" }, phIcon(domainIcon(e.domain))),
        el("span", { className: "ne-ha-name" }, e.name, el("small", { textContent: e.entity_id })),
        state
      );
    };
    const draw = () => {
      const q = search.value.trim().toLowerCase();
      const found = ha.entities.filter(
        (e) => !q || `${e.name} ${e.entity_id}`.toLowerCase().includes(q)
      );
      const counts = new Map();
      for (const e of found) counts.set(e.domain, (counts.get(e.domain) ?? 0) + 1);
      const kinds = [...counts.keys()].sort(
        (a, b) => rank(a) - rank(b) || domainName(a).localeCompare(domainName(b))
      );
      if (domain && !counts.has(domain)) domain = "";
      const tab = (d, label, count, icon) => {
        const b = el(
          "button",
          {
            type: "button",
            onclick: () => {
              domain = d;
              draw();
              list.scrollTop = 0;
            },
          },
          phIcon(icon),
          el("span", { textContent: label }),
          el("small", { textContent: count })
        );
        if (d === domain) b.setAttribute("aria-current", "true");
        if (d && prefer?.includes(d)) b.dataset.suits = "1";
        return b;
      };
      rail.replaceChildren(
        tab("", "Everything", found.length, "squares-four"),
        ...kinds.map((d) => tab(d, domainName(d), counts.get(d), domainIcon(d)))
      );
      const parts = [];
      let shown = 0;
      for (const d of domain ? [domain] : kinds) {
        if (shown >= 400) break;
        const rows = found.filter((e) => e.domain === d).slice(0, 400 - shown);
        shown += rows.length;
        const as = prefer ? "" : TYPES[typeFor(rows[0])]?.name;
        parts.push(
          el(
            "h3",
            {},
            domainName(d),
            el("small", { textContent: as ? `added as ${as.toLowerCase()}` : "" })
          ),
          ...rows.map(row)
        );
      }
      if (!parts.length)
        parts.push(
          el("div", {
            className: "ne-empty",
            textContent: ha.entities.length
              ? "Nothing matches."
              : "Home Assistant has nothing to show.",
          })
        );
      list.replaceChildren(...parts);
    };
    search.oninput = draw;
    // Enter takes the first row: the form would otherwise close on it.
    search.onkeydown = (e) => {
      if (e.key !== "Enter") return;
      e.preventDefault();
      list.querySelector(".ne-ha-row")?.click();
    };
    dialog.onclose = () => resolve(null);
    draw();
    dialog.showModal();
    search.focus();
  });
}

// What Tesserae renders itself and a native screen shows as a picture: a
// dashboard, or one widget.
let tesserae = null;
async function pickTesserae(title = "A dashboard or widget") {
  try {
    tesserae ??= await (await fetch(urls.tesserae, { credentials: "same-origin" })).json();
  } catch {
    status("Could not list the dashboards and widgets.");
    return null;
  }
  const items = [
    ...(tesserae.pages ?? []).map((p) => ({
      value: { of: { page: p.id }, name: p.name },
      label: p.name,
      sub: "Dashboard",
      icon: "squares-four",
      search: `${p.name} dashboard`.toLowerCase(),
    })),
    ...(tesserae.widgets ?? []).map((w) => {
      const label = [w.family, w.item].filter(Boolean).join(" · ");
      return {
        value: { of: { widget: w.id }, name: w.item || w.family },
        label,
        sub: w.desc || "Widget",
        icon: String(w.icon ?? "").replace(/^ph-/, "") || "squares-four",
        search: `${label} ${w.desc ?? ""}`.toLowerCase(),
      };
    }),
  ];
  return pick(title, items);
}
// A widget's own data, as a value: choose the widget, then one of the paths
// into what it fetches. Returns { widget, name, field, type, sub } or null.
async function pickWidgetField() {
  try {
    tesserae ??= await (await fetch(urls.tesserae, { credentials: "same-origin" })).json();
  } catch {
    status("Could not list the widgets.");
    return null;
  }
  const widget = await pick(
    "A widget's data",
    (tesserae.widgets ?? []).map((w) => {
      const label = [w.family, w.item].filter(Boolean).join(" · ");
      return {
        value: { id: w.id, name: w.item || w.family },
        label,
        sub: w.desc || "Widget",
        icon: String(w.icon ?? "").replace(/^ph-/, "") || "squares-four",
        search: `${label} ${w.desc ?? ""}`.toLowerCase(),
      };
    })
  );
  if (!widget) return null;
  status("Asking the widget for its data…");
  let got;
  try {
    got = await (
      await fetch(urls.widgetData, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ widget: widget.id }),
      })
    ).json();
  } catch {
    got = null;
  }
  if (!got?.ok || !got.fields?.length) {
    status(
      got?.reason ? `The widget has no data: ${got.reason}` : "The widget has no data to offer."
    );
    return null;
  }
  status(
    got.data_source === "sample"
      ? "This widget is not set up, so these are its sample values."
      : got.data_source === "error"
        ? `The widget reports a problem: ${got.reason ?? ""}`
        : ""
  );
  // A list of things is offered once, as a list; its items' own fields say what a row shows.
  const lists = got.fields.filter((f) => f.type === "object[]").map((f) => f.path);
  const fields = got.fields.filter((f) => !lists.some((l) => f.path.startsWith(l + "[]")));
  const icons = {
    int: "hash",
    float: "hash",
    str: "text-t",
    bool: "toggle-right",
    array: "chart-line",
  };
  const field = await pick(
    `${widget.name}: which value`,
    fields.map((f) => ({
      value: f,
      label: f.path,
      sub:
        f.type === "object[]"
          ? `a list of ${f.len}`
          : f.type === "array"
            ? `${f.len} values: ${JSON.stringify(f.sample ?? []).slice(0, 40)}`
            : `${f.type} · ${String(f.sample ?? "").slice(0, 44)}`,
      icon: f.type === "object[]" ? "list-bullets" : (icons[f.type] ?? "circle-dashed"),
      search: f.path.toLowerCase(),
    }))
  );
  if (!field) return null;
  const sub = got.fields
    .filter((f) => f.path.startsWith(field.path + "[]."))
    .map((f) => ({ ...f, name: f.path.slice(field.path.length + 3) }));
  return { widget: widget.id, name: widget.name, field: field.path, type: field.type, sub };
}

// The component a value of that kind is best shown as.
const typeForField = (chosen) =>
  chosen.type === "object[]"
    ? "list"
    : chosen.type === "array"
      ? "chart"
      : ["int", "float"].includes(chosen.type)
        ? "value"
        : "state";

// Have a component show a widget's value.
function showWidget(node, chosen) {
  wire(node, null);
  const source = { widget: chosen.widget, field: chosen.field, every: 300 };
  const words = chosen.field.split(/[.[\]]+/).filter(Boolean);
  if (!node.label || node.label === TYPES[node.type]?.node.label)
    node.label = `${chosen.name} ${words[words.length - 1] ?? ""}`.trim();
  if (node.type === "list") {
    // The row's text is the item's most title-like field, its detail the next.
    const strings = chosen.sub.filter((f) => f.type === "str"),
      rank = (f) => {
        const at = ["title", "text", "name", "summary", "headline"].indexOf(f.name);
        return at < 0 ? 9 : at;
      };
    const text = [...strings].sort((a, b) => rank(a) - rank(b))[0] ?? chosen.sub[0];
    const detail = chosen.sub.find((f) => f !== text && !/url|id|thumb|image/.test(f.name));
    if (text) source.rows = { text: text.name, ...(detail ? { detail: detail.name } : {}) };
    doc.sources[node.bind] = source;
  } else if (node.type === "chart") {
    // A row of numbers is the line itself; there is no single figure over it.
    doc.sources[node.history] = source;
    delete doc.data[node.bind];
    delete node.bind;
  } else doc.sources[node.bind] = source;
  node.widget = chosen.widget;
}

const pictureName = (of) =>
  !of
    ? null
    : of.page
      ? (tesserae?.pages?.find((p) => p.id === of.page)?.name ?? "A dashboard")
      : of.widget
        ? (tesserae?.widgets?.find((w) => w.id === of.widget)?.item ?? of.widget)
        : null;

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
  if (deep) return drawDeep();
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
    ];
    // Behind the cards: a dashboard or a widget, drawn by Tesserae as a picture.
    const backKey = "bg_" + here.id,
      back = doc.sources[here.background]?.picture;
    parts.push(
      field(
        "Behind the cards",
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickTesserae("Behind the cards");
              if (chosen)
                change(() => {
                  here.background = backKey;
                  doc.sources[backKey] = { picture: chosen.of, every: 300 };
                });
            },
          },
          phIcon("image"),
          el(
            "span",
            {},
            back ? pictureName(back) : "Nothing",
            el("small", {
              textContent: back ? "drawn by Tesserae" : "choose a dashboard or a widget",
            })
          )
        )
      )
    );
    if (here.background)
      parts.push(
        el("button", {
          type: "button",
          className: "btn",
          textContent: "Nothing behind the cards",
          onclick: () =>
            change(() => {
              delete doc.sources[here.background];
              delete here.background;
            }),
        })
      );
    if (page > 0 || here.detail)
      parts.push(
        el(
          "label",
          {
            className: "ne-check",
            title:
              "Not among the pages a swipe turns to: a card opens it, and it has a way back at the top.",
          },
          el("input", {
            type: "checkbox",
            checked: Boolean(here.detail),
            onchange: (e) =>
              change(() => {
                if (e.target.checked) here.detail = true;
                else {
                  delete here.detail;
                  for (const p of doc.pages)
                    for (const n of p.root?.children ?? []) if (n.opens === here.id) delete n.opens;
                }
              }),
          }),
          " Opened from a card"
        )
      );
    parts.push(
      el("p", {
        className: "ne-empty",
        textContent: "Select a component to change it, or add one from the left.",
      })
    );
    if (doc.pages.length > 1)
      parts.push(
        el("hr"),
        el("button", {
          type: "button",
          className: "btn ne-remove",
          textContent: "Delete this page",
          onclick: () =>
            change(() => {
              for (const p of doc.pages.splice(page, 1)) {
                for (const n of p.root?.children ?? []) if (n.id) forget(n.id);
                delete doc.sources["bg_" + p.id];
                for (const q of doc.pages)
                  for (const n of q.root?.children ?? []) if (n.opens === p.id) delete n.opens;
              }
              page = Math.max(0, page - 1);
            }),
        })
      );
    if (grid())
      parts.push(
        el(
          "button",
          {
            type: "button",
            className: "btn",
            title:
              "Every component keeps its place, and can then be dragged and sized freely, by the pixel. The columns and rows no longer apply to this page.",
            onclick: freeThePage,
          },
          phIcon("arrows-out-cardinal"),
          " Arrange this page freely"
        )
      );
    if (isFree(rootNode())) parts.push(el("hr"), ...freeAdders([]));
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
    } else if (f.kind === "flag") {
      const box = el("input", {
        type: "checkbox",
        checked: node[f.prop] ?? f.fallback,
        onchange: (e) => set(f.prop, e.target.checked === f.fallback ? "" : e.target.checked),
      });
      parts.push(el("label", { className: "ne-check" }, box, " " + f.label));
      continue;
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
            const chosen = await pickEntity(ACCEPTS[node.type], `${T.name}: shows`);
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
    if (["value", "gauge", "state", "list", "chart"].includes(node.type)) {
      const from = doc.sources[node.bind ?? node.history] ?? doc.sources[node.history];
      parts.push(
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickWidgetField();
              if (!chosen) return;
              if (
                typeForField(chosen) !== node.type &&
                !(node.type === "gauge" && typeForField(chosen) === "value")
              )
                status(
                  `That value suits a ${TYPES[typeForField(chosen)].name.toLowerCase()} better; it is shown here as it can be.`
                );
              change(() => showWidget(node, chosen));
            },
          },
          phIcon("plugs-connected"),
          el(
            "span",
            {},
            from?.widget ? `${from.widget} · ${from.field ?? ""}` : "A widget's data",
            el("small", {
              textContent: from?.widget
                ? "read from the widget every few minutes"
                : "any Tesserae widget's own values",
            })
          )
        )
      );
    }
    if (node.type === "image") {
      const of = node.entity ? null : doc.sources[node.bind]?.picture;
      parts.push(
        el(
          "button",
          {
            type: "button",
            className: "ne-entity",
            onclick: async () => {
              const chosen = await pickTesserae();
              if (chosen) change(() => showTesserae(node, chosen));
            },
          },
          phIcon("squares-four"),
          el(
            "span",
            {},
            of ? pictureName(of) : "A dashboard or widget",
            el("small", {
              textContent: of ? "drawn by Tesserae" : "drawn by Tesserae, shown as a picture",
            })
          )
        )
      );
    }
  }
  // A tap can open a page made for it.
  const details = doc.pages.filter((p) => p.detail);
  if (details.length) {
    const opens = el(
      "select",
      { onchange: (e) => set("opens", e.target.value) },
      el("option", { value: "", textContent: "Nothing more" }),
      ...details.map((p) => el("option", { value: p.id, textContent: p.title || p.id }))
    );
    opens.value = node.opens ?? "";
    parts.push(field("A tap opens", opens));
  }
  if (!node.entity) {
    const names = {
      bind: "Value",
      level: "Level",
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

// A picture node shows something of Tesserae's.
function showTesserae(node, chosen) {
  wire(node, null);
  doc.sources[node.bind] = { picture: chosen.of, every: 300 };
  if (!node.label || node.label === TYPES.image.node.label) node.label = chosen.name;
  if (node.icon === TYPES.image.node.icon) node.icon = "gauge";
}

// ---- values, saving, the rest -------------------------------------------------------

// The page as it was last loaded or saved here, and the server's mark of the
// saved one. When the mark moves and nothing here is unsaved, somebody else
// saved the page (an agent, over MCP): the editor takes it, so the page is
// seen coming together. With unsaved changes it only says so.
let savedText = null,
  savedMark = null;
async function followSaved(got) {
  if (typeof got.enabled === "boolean" && document.activeElement !== $("enabled"))
    $("enabled").checked = got.enabled;
  if (got.scene_mark == null) return false;
  if (savedMark === null) {
    savedMark = got.scene_mark;
    return false;
  }
  if (got.scene_mark === savedMark) return false;
  savedMark = got.scene_mark;
  if (JSON.stringify(doc) !== savedText) {
    status("This page was saved from somewhere else. Reload to see it; saving here replaces it.");
    return false;
  }
  doc = await (await fetch(urls.scene, { credentials: "same-origin" })).json();
  normalise();
  savedText = JSON.stringify(doc);
  page = Math.min(page, doc.pages.length - 1);
  sel = -1;
  deep = null;
  history.length = 0;
  await reshape();
  status("Updated: the page was saved from somewhere else.");
  return true;
}

async function refreshValues() {
  try {
    // Asked with the document's own sources, so a component shows what it is
    // bound to before the page is saved.
    const got = await (
      await fetch(urls.preview, {
        method: "POST",
        credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ sources: doc.sources ?? {} }),
      })
    ).json();
    if (await followSaved(got)) return refreshValues();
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
  if (resp.ok) {
    savedText = JSON.stringify(doc);
    if (got.scene_mark != null) savedMark = got.scene_mark;
  }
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
  for (let asked; (asked = tn._tnw_take_image_request());) {
    const [key, w, h] = tn.UTF8ToString(asked).split("\n");
    loadPicture(tn, key, Number(w), Number(h));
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
  deep = null;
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
$("wake").addEventListener("change", (e) =>
  change(() => {
    if (e.target.value) doc.wake_every = Number(e.target.value);
    else delete doc.wake_every;
  })
);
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
  if (entity) addNode(typeFor(entity), null, entity);
});
$("widget-add").addEventListener("click", async () => {
  const chosen = await pickWidgetField();
  if (chosen) addNode(typeForField(chosen), null, null, (node) => showWidget(node, chosen));
});
$("tess-add").addEventListener("click", async () => {
  const chosen = await pickTesserae();
  if (chosen)
    addNode("image", null, null, (node) => {
      showTesserae(node, chosen);
      node.frame = false; // it brings its own look
    });
});
$("orient").addEventListener("change", (e) => {
  history.push(JSON.stringify(doc));
  if (e.target.value === "portrait") doc.orientation = "portrait";
  else delete doc.orientation;
  turnPages();
  sel = -1;
  deep = null;
  reshape();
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
    deep = null;
    reshape();
  }, 400);
});

document.addEventListener("keydown", (e) => {
  const typing = e.target.closest?.("input, textarea, select, dialog");
  if ((e.metaKey || e.ctrlKey) && e.key === "z" && !typing) {
    e.preventDefault();
    undo();
  }
  if ((e.key === "Delete" || e.key === "Backspace") && !typing && (sel >= 0 || deep)) {
    e.preventDefault();
    removeSelected();
  }
  const nudge = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[
    e.key
  ];
  if (nudge && deep && !typing && isFree(nodeAt(deep.slice(0, -1)))) {
    e.preventDefault();
    const at = placeOf(deep),
      by = e.shiftKey ? 8 : 1;
    if (at)
      change(() => {
        const node = nodeAt(deep);
        delete node.anchor;
        node.x = at.x + nudge[0] * by;
        node.y = at.y + nudge[1] * by;
      });
  }
  if (e.key === "Escape" && deep && !typing) pickDeep(deep.slice(0, -1));
});
new ResizeObserver(() => {
  if (doc && tn && !drag) drawOverlay();
}).observe(overlay);

$("glass").value = String(kind);
doc = await (await fetch(urls.scene, { credentials: "same-origin" })).json();
await makeGlass();
normalise();
savedText = JSON.stringify(doc);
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
