// Check the full card and the existing fragments without a Chart.js canvas.
import assert from "node:assert/strict";
import render from "../client.js";

const sample = {
  solar_w: 3480, house_w: 1420, battery_w: 820, grid_w: -1240,
  battery_soc: 79, solar_today_kwh: 22.4, solar_yesterday_kwh: 25.8,
  sparkline_today: [0, 3480, null], sparkline_yesterday: [0, 3600, 0],
};
function markup(options, fragment = "full", data = sample, style) {
  const shadow = { host: {}, querySelector: () => null };
  render(shadow, { data, fragment, cell: { options, style } });
  return shadow.innerHTML;
}

assert.match(markup({}), /<canvas>/);
assert.equal(markup({}), markup({ solar_first: false }));
for (const fragment of ["stats", "sankey", "trend"]) {
  assert.equal(markup({}, fragment), markup({ solar_first: true }, fragment));
  assert.equal(markup({}, fragment), markup({}, fragment, sample, "bento"));
}
const options = { solar_first: true, show_solar_yesterday: true };
const card = markup(options);
assert.match(card, /class="stat-value">3\.5 kW/);
for (const value of ["House", "1.4 kW", "Charge", "820 W", "Export", "1.2 kW",
                     "79%", "22.4 kWh today", "25.8 kWh yesterday", "stroke-dasharray"]) {
  assert.ok(card.includes(value), value);
}
assert.doesNotMatch(markup({ solar_first: true }), /25\.8 kWh/);
const night = { ...sample, solar_w: 0, battery_w: -620, grid_w: 800 };
assert.match(markup(options, "full", night), /class="stat-value">0 W/);
assert.match(markup(options, "full", { ...night, missing_power: ["solar"] }), /class="stat-value">–/);

assert.match(markup({}), /<circle /);
assert.doesNotMatch(markup({}, "full", { sparkline: [0, 1000, 0] }), /<circle /);

assert.equal(markup({}), markup({}, "full", sample, "standard"));
for (const solar_first of [false, true]) {
  const bento = markup({ ...options, solar_first }, "full", sample, "bento");
  assert.match(bento, /class="w bento"/);
  assert.equal(bento.includes("<canvas>"), !solar_first);
  for (const value of ["3.5 kW", "1.4 kW", "820 W", "1.2 kW", "79%", "25.8 kWh yesterday"]) {
    assert.ok(bento.includes(value), value);
  }
}
