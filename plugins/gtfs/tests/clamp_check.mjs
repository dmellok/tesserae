// Exercise board selection and time labels without a DOM or a feed.
import assert from "node:assert/strict";
import { compactBoard, rowTiming } from "../client.js";

const t = (_, fallback) => fallback;
const trip = { time: "00:02", minutes: 8 };
const cancelled = { canceled: true };
const first = [cancelled, cancelled, cancelled];
assert.deepEqual(compactBoard([...first, trip]), [cancelled, cancelled, trip]);
assert.deepEqual(compactBoard(first), first);
assert.deepEqual(compactBoard([trip]), [trip]);
assert.deepEqual(compactBoard([trip, ...first]), [trip, cancelled, cancelled]);

const compact = { compact: true, walk: 5 };
assert.deepEqual(rowTiming(trip, compact, t), {
  value: "3", unit: "min to leave", scheduled: "arrives 00:02", slot: 2,
});
assert.deepEqual(rowTiming(trip, { ...compact, clock: true, departure: true }, t), {
  value: "23:57", unit: "leave by", scheduled: "departs 00:02",
});
assert.equal(rowTiming({ ...trip, walk_minutes: 0 }, compact, t).value, "8");
assert.equal(rowTiming({ ...trip, minutes: 5 }, compact, t).value, "leave now");

// Existing lists use service time even when a walk time is configured.
assert.deepEqual(rowTiming(trip, { walk: 5 }, t), {
  value: "8", unit: "min", scheduled: "00:02", slot: 3,
});
assert.deepEqual(rowTiming(trip, { walk: 5, clock: true }, t), {
  value: "00:02", unit: "", scheduled: "",
});
