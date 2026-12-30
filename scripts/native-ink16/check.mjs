// Exercise the exact browser artifact shipped by the server.
import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";
import createTn from "../../static/native/tn.js";

const [scene, out] = process.argv.slice(2);
const tn = await createTn();
const str = (s) => tn.stringToNewUTF8(s);
const pixels = () => tn.HEAPU8.subarray(tn._tnw_pixels(), tn._tnw_pixels() + 1872 * 1404 * 4);
const at = (x, y) => pixels()[4 * (1872 * y + x)];
const load = (json) => {
  assert(tn._tnw_load(str(json)), tn.UTF8ToString(tn._tnw_error()));
  for (let i = 0; i < 25; ++i) tn._tnw_step(8);
};
assert(tn._tnw_create(1872, 1404, 4));
assert.equal(tn._tnw_image_bpp(), 1);
load(readFileSync(scene, "utf8"));
writeFileSync(out, pixels());
const tap = (x, y) => {
  for (const down of [1, 0]) {
    tn._tnw_pointer(x, y, down);
    tn._tnw_step(96);
  }
  const p = tn._tnw_take_action();
  return p ? tn.UTF8ToString(p) : null;
};
assert.equal(tap(1579, 1228), null); // disabled
assert.equal(tap(790, 936), "lamp.set\nfalse");
assert.match(tap(1521, 989), /^speed\.set\n\d+/);
const swatch = (x, fill, props = {}) => ({ type: "box", x, w: 80, h: 80, fill, ...props });
load(
  JSON.stringify({
    scene: 0,
    pad: 0,
    palette: { card: "#444", page: "#999" },
    data: { tone: "#111111" },
    pages: [
      {
        id: "test",
        root: {
          type: "box",
          fill: "page",
          children: [
            swatch(0, "card"),
            swatch(80, "#ff0000"),
            swatch(160, "@tone"),
            swatch(240, "#080808"),
            swatch(320, "#090909"),
            swatch(400, "#080808", { children: [swatch(0, "#181818", { fill_opa: 25 })] }),
            swatch(480, "#333", { type: "ellipse", h: 40, border: "#FFF", border_width: 2 }),
          ],
        },
      },
    ],
  })
);
// Mixed L8 8 and 24 becomes ~12. Rounding them before mixing would give black.
assert.deepEqual(
  [50, 300, 500, 750, 1000, 1250, 1500, 1800].map((x) => at(x, 50)),
  [68, 68, 17, 0, 17, 17, 51, 153]
);
assert.equal(at(1405, 58), 255);
assert(tn._tnw_set(str("tone"), str('"#DDDDDD"')));
tn._tnw_step(96);
assert.equal(at(500, 50), 221);

// The same value stream that carries HA updates can lock and release a touch region.
load(
  JSON.stringify({
    scene: 0,
    pad: 0,
    data: { locked: true },
    pages: [
      {
        id: "test",
        root: {
          type: "box",
          children: [
            swatch(0, "#222", {
              action: "test.set",
              value: 1,
              disabled_bind: "locked",
              disabled_style: { fill: "#AAA" },
            }),
          ],
        },
      },
    ],
  })
);
assert.equal(at(100, 100), 170);
assert.equal(tap(100, 100), null);
assert(tn._tnw_set(str("locked"), str("false")));
tn._tnw_step(96);
assert.equal(at(100, 100), 34);
assert.equal(tap(100, 100), "test.set\n1");
