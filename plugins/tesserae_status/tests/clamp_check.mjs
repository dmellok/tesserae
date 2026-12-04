// Plain-node self-check of what the status bar draws (no test framework in
// this repo). Run: node tests/clamp_check.mjs. tests/test_widget_clamp_checks.py
// picks the file up by its name and runs it under pytest.
import assert from "node:assert/strict";
import render from "../client.js";

function html(data = {}) {
  const shadow = { innerHTML: "", querySelector: () => null, querySelectorAll: () => [] };
  render(shadow, {
    data: { page_name: "Kitchen", page_icon: "house", show_battery: true, battery_pct: 82, ...data },
    locale: "en",
    t: (key, fallback) => fallback ?? key,
  });
  // Everything after the stylesheet: the markup the widget drew.
  return { all: shadow.innerHTML, body: shadow.innerHTML.split("</style>")[1] };
}

const NAME = '<span class="name">Kitchen</span>';
const ICON = "ph-house leading-icon";

// Icon + text: icon and title, as before.
let out = html({ chipMode: "icon-text" }).body;
assert.ok(out.includes(NAME) && out.includes(ICON), "icon-text draws the icon and the title");
assert.ok(out.includes('<span class="chip-value">82%</span>'), "icon-text draws chip text");

// #638: Icon only applies to the title too, not just the chips.
out = html({ chipMode: "icon-only" }).body;
assert.ok(!out.includes('class="name"'), "icon-only draws no title text");
assert.ok(!out.includes(">Kitchen<"), "icon-only leaves the dashboard name out of the text");
assert.ok(out.includes(ICON), "icon-only keeps the dashboard icon");
assert.ok(out.includes('aria-label="Kitchen"'), "the lone icon is still named");
assert.ok(!out.includes('class="chip-value"'), "icon-only draws no chip text");
// A custom title is title text all the same.
out = html({ chipMode: "icon-only", dashboardName: "Küche" }).body;
assert.ok(!out.includes('class="name"') && !out.includes(">Küche<"), "icon-only hides a custom title");
// Icon only with the icon switched off leaves nothing, so no empty box.
out = html({ chipMode: "icon-only", leadingIcon: false }).body;
assert.ok(!out.includes('class="identity"'), "icon-only without the icon draws no identity");

// Text only: the title without the icon, as before.
out = html({ chipMode: "text-only" }).body;
assert.ok(out.includes(NAME) && !out.includes("leading-icon"), "text-only draws the title alone");

// #639: the icon and title can be left out in every style.
for (const chipMode of ["icon-text", "icon-only", "text-only"]) {
  for (const mode of ["bar", "block"]) {
    out = html({ chipMode, mode, show_identity: false }).body;
    assert.ok(!out.includes('class="identity"'), `${chipMode}/${mode}: no identity`);
    assert.ok(!out.includes("leading-icon") && !out.includes('class="name"'), `${chipMode}/${mode}: no icon or title`);
    assert.ok(!out.includes('class="rule"'), `${chipMode}/${mode}: no rule under a missing identity`);
    assert.ok(out.includes('data-kind="battery"'), `${chipMode}/${mode}: chips still drawn`);
  }
}
// A payload from before the option existed keeps the identity.
assert.ok(html({}).body.includes(NAME), "show_identity defaults to on");

// #639: the bar height. app/page_routes.py STATUS_BAR_HEIGHTS holds the same
// table (tests/test_status_bar_options.py checks the two agree).
const heights = { normal: 48, compact: 36, slim: 24 };
for (const [name, px] of Object.entries(heights)) {
  assert.ok(html({ bar_height: name }).all.includes(`min-height: ${px}px;`), `${name} bar is ${px} px`);
}
for (const odd of [undefined, "", "huge", 12]) {
  assert.ok(html({ bar_height: odd }).all.includes("min-height: 48px;"), `${odd} falls back to 48 px`);
}

// #639: the vertical bar. A column holds its width the way the row holds its
// height (app/page_routes.py STATUS_BAR_WIDTHS is the same table), and its
// rule runs down the edge that faces the dashboard.
const frameOf = (data) => html(data).body.match(/<div class="frame"[^>]*>/)[0];
const widths = { normal: 72, compact: 56, slim: 40 };
for (const [name, px] of Object.entries(widths)) {
  const drawn = html({ orientation: "vertical", bar_width: name });
  assert.ok(drawn.all.includes(`min-width: ${px}px;`), `${name} column is ${px} px`);
  assert.ok(frameOf({ orientation: "vertical", bar_width: name }).includes('data-orient="vertical"'), `${name}: a column`);
}
assert.ok(html({ orientation: "vertical", bar_width: "huge" }).all.includes("min-width: 72px;"), "an unknown width is 72 px");
assert.ok(html({ orientation: "vertical" }).all.includes("border-right: 3px solid"), "a column on the left is ruled on its right");
assert.ok(
  html({ orientation: "vertical", bar_side: "right", bar_width: "slim" }).all.includes("border-left: 2px solid"),
  "a slim column on the right is ruled on its left",
);
assert.ok(frameOf({ orientation: "vertical", bar_side: "right" }).includes('data-side="right"'), "the side is on the frame");
// The row is what every payload from before the option draws, and a block
// is never a column.
for (const data of [{}, { orientation: "horizontal" }, { orientation: "sideways" }, { orientation: "vertical", mode: "block" }]) {
  assert.ok(frameOf(data).includes('data-orient="horizontal"'), `${JSON.stringify(data)} draws the row`);
}
// The column keeps the chips and the identity; the title is in the markup
// (drawn down the column) and the fit pass decides if there is room for it.
out = html({ orientation: "vertical" }).body;
assert.ok(out.includes(NAME) && out.includes(ICON), "a column carries the icon and the title");
assert.ok(out.includes('data-kind="battery"'), "a column carries the chips");
assert.ok(!html({ orientation: "vertical", show_identity: false }).body.includes('class="identity"'), "a column without the identity");

// #639: the overlay. The cell goes see-through and the bar is a solid plate
// in the background colour; without it the cell is filled as before.
const hostBg = (data) => html(data).all.match(/:host \{[^}]*background: ([^;]+);/)[1];
assert.equal(hostBg({}), "#1B1A16", "a bar fills its cell");
assert.equal(hostBg({ overlay: true }), "transparent", "an overlaid bar leaves its cell see-through");
assert.equal(hostBg({ overlay: true, mode: "block" }), "#1B1A16", "a block is never an overlay");
assert.equal(hostBg({ overlay: "yes" }), "#1B1A16", "only a real true overlays");
assert.ok(frameOf({ overlay: true }).includes(" data-overlay"), "the overlaid row is marked");
assert.ok(frameOf({ overlay: true, orientation: "vertical" }).includes(" data-overlay"), "the overlaid column is marked");
assert.ok(!frameOf({}).includes("data-overlay"), "a plain bar is not");
assert.ok(
  html({ overlay: true, panelBg: "#FCFBF7" }).all.includes('.frame[data-mode="bar"][data-overlay] { background: #fcfbf7; }'),
  "the plate is the solid background colour",
);
