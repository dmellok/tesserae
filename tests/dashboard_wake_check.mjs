// static/dashboard_wake.js in node: the warnings under a display on the
// Dashboards page, in the lineup editor's words (static/lineup_wake.js).
// Run by tests/test_dashboard_wake.py; exits non-zero on a failure.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import vm from "node:vm";

const read = (name) => readFileSync(fileURLToPath(new URL(`../static/${name}`, import.meta.url)), "utf8");
const window = {};
vm.runInNewContext(read("lineup_wake.js"), { window });
vm.runInNewContext(read("dashboard_wake.js"), { window });
const D = window.TesseraeDashboardWake;
const plain = (v) => JSON.parse(JSON.stringify(v));
const row = (feeds, wake = 60) => ({ id: "door", name: "Door", wake_minutes: wake, feeds });

// Updates faster than the display wakes: the editor's sentence, with the
// dashboard named.
assert.deepEqual(plain(D.warnings(row([{ every: 5, noun: "updates" }]), "Agenda")), [
  "Agenda updates every 5 min while shown. The Door wakes every 60 min, so only the last of every 12 updates is ever shown.",
]);
// A lineup that sends it again faster than the wakes.
assert.deepEqual(plain(D.warnings(row([{ every: 15, noun: "sends", lineup: "Morning" }]), "Agenda")), [
  "Morning sends it every 15 min. The Door wakes every 60 min, so only the last of every 4 sends is ever shown.",
]);
// A rotation that shows it for less than a wake: it can be skipped.
assert.deepEqual(plain(D.warnings(row([{ dwell: 10, lineup: "Loop" }]), "Agenda")), [
  "In Loop, shown for 10 min. The Door wakes every 60 min, so a dashboard shown for less than that can be skipped.",
]);
// Nothing to say when what feeds it is no faster than the wakes, when the
// display's interval isn't known, or when it doesn't sleep.
assert.deepEqual(plain(D.warnings(row([{ every: 60, noun: "updates" }, { dwell: 90, lineup: "Loop" }]), "A")), []);
assert.deepEqual(plain(D.warnings(row([{ every: 5, noun: "updates" }], 0), "A")), []);
assert.deepEqual(plain(D.warnings({ id: "tv", name: "TV", wake_minutes: null, feeds: [] }, "A")), []);
console.log("dashboard_wake ok");
