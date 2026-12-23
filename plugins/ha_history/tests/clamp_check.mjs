// Plain-node self-check (no test framework in this repo).
// Run: node plugins/ha_history/tests/clamp_check.mjs
//
// lineChart with ``at``: points sit where their timestamps put them. They
// used to be spread evenly whatever the time between them, so a night with
// no change in a solar sensor took no room at all (#798).
import assert from "node:assert/strict";
import { lineChart } from "../../../static/spectra-chart.js";

let config;
globalThis.window = {
  Chart: class {
    constructor(_canvas, cfg) {
      config = cfg;
    }
  },
};

const MIN = 60_000;
const at = [0, 15 * MIN, 995 * MIN, 1000 * MIN];
const values = [120, 0, 40, 90];
const ticks = [
  { at: 0, label: "16:00" },
  { at: 500 * MIN, label: "00:20" },
  { at: 1000 * MIN, label: "08:40" },
];

lineChart({}, { values, labels: ["a", "b", "c", "d"], at, ticks, overlay: { values: [1, 2, 3, 4, 5] } });
const x = config.options.scales.x;
assert.equal(x.type, "linear", "timestamps get a proportional axis");
assert.deepEqual(
  config.data.datasets[0].data,
  at.map((t, i) => ({ x: t, y: values[i] })),
  "each value is plotted at its own time"
);
assert.deepEqual([x.min, x.max], [0, 1000 * MIN], "the axis covers exactly the samples");
assert.deepEqual(
  config.data.datasets[1].data.map((p) => p.x / MIN),
  [0, 250, 500, 750, 1000],
  "the overlay stays evenly spread across the window"
);

// A held value runs flat to the next point, and the last one to ``until``.
lineChart({}, { values, at, ticks, held: [1], until: 1100 * MIN, markers: [{ index: 2, label: "40", radius: 7 }] });
assert.deepEqual(
  config.data.datasets[0].data.map((p) => [p.x / MIN, p.y]),
  [[0, 120], [15, 0], [995, 0], [995, 40], [1000, 90], [1100, 90]],
  "quiet stretches are flat"
);
assert.deepEqual(config.data.datasets[0].pointRadius, [0, 0, 0, 7, 0, 0], "the pip stays on its own point");
assert.equal(config.options.scales.x.max, 1100 * MIN);

// Markers are drawn through the x scale, so they need the time as well.
const drawn = [];
lineChart({}, { values, at, ticks, markers: [{ index: 2, label: "40" }] });
const ctx = new Proxy({}, { get: (_t, k) => (k === "measureText" ? () => ({ width: 10 }) : () => {}), set: () => true });
config.plugins.find((p) => p.id === "tess_markers").afterDatasetsDraw({
  ctx,
  scales: {
    x: { getPixelForValue: (v) => (drawn.push(v), 0) },
    y: { getPixelForValue: () => 0 },
  },
});
assert.deepEqual(drawn, [995 * MIN], "a marker sits on its point");

// Labels come from ``ticks``; a narrow chart shows fewer of them.
const scale = { ticks: [], chart: { chartArea: { width: 600 } } };
config.options.scales.x.afterBuildTicks(scale);
assert.deepEqual(scale.ticks.map((t) => t.value), ticks.map((t) => t.at));
const shown = (width) =>
  ticks.map((t, i) => config.options.scales.x.ticks.callback.call({ chart: { chartArea: { width } } }, t.at, i));
assert.deepEqual(shown(600), ["16:00", "00:20", "08:40"]);
assert.deepEqual(shown(60), ["16:00", "", "08:40"]);

// Callers without timestamps, or with unusable ones, keep the even spacing.
for (const bad of [undefined, [], [0, 1], [0, 1, NaN, 3], [0, 2, 1, 3], [5, 5, 5, 5]]) {
  lineChart({}, { values, labels: ["a", "b", "c", "d"], at: bad, ticks });
  assert.equal(config.options.scales.x.type, undefined, `even spacing for ${JSON.stringify(bad)}`);
  assert.deepEqual(config.data.datasets[0].data, values);
  assert.deepEqual(config.data.labels, ["a", "b", "c", "d"]);
}

console.log("ha_history lineChart time axis: all assertions passed");
