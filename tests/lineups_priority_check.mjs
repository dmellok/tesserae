// Runs static/lineups_render.js's unsaved-edit preview on a display from the
// server and prints each day's points, for tests/test_lineups_priority_view.py.
import { readFileSync } from "node:fs";

globalThis.window = globalThis;
globalThis.document = { querySelector: () => ({ textContent: "{}" }) };
(0, eval)(readFileSync(process.argv[2], "utf8"));
const { display, weekday, minute, late } = JSON.parse(readFileSync(0, "utf8"));
const R = globalThis.TesseraeLineupsRender;
const copy = JSON.parse(JSON.stringify(display));
const week = R.rebuildWeek(copy, display, weekday, minute).week;
process.stdout.write(
  JSON.stringify({
    points: week.map((day) =>
      day.segments
        .filter((s) => s.kind !== "hold")
        .map((s) => [s.lineup_id, s.points.map((p) => [p.minute, p.step_index])])
    ),
    holds: week.map((day) =>
      day.segments
        .filter((s) => s.kind === "hold")
        .map((s) => [s.lineup_id, s.start_min, s.end_min])
    ),
    late: R.outOfTime(late.minutes, late.window, late.conditions),
  })
);
