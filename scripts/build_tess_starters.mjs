// Rebuild from the Tesserae website's scripts/paper-scenes.mjs (2edf94c)
// and the same tn-render executable used by scripts/render-paper.mjs.
// node scripts/build_tess_starters.mjs PATH_TO_PAPER_SCENES PATH_TO_TN_RENDER
import { execFileSync } from "node:child_process";
import { mkdirSync, mkdtempSync, writeFileSync, unlinkSync, rmdirSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { pathToFileURL } from "node:url";

const { paper } = await import(pathToFileURL(process.argv[2]));
const dir = "static/tess-starters";
mkdirSync(dir, { recursive: true });
const temp = mkdtempSync(join(tmpdir(), "tess-starters-"));
const input = join(temp, "scene.json");
const layouts = {};
for (const [key, glass] of Object.entries({
  fuji: "ink6",
  peak: "ink2",
  garden: "ink6",
  solar: "ink4",
})) {
  for (const mode of [0, 1]) {
    const scene = paper(key, Boolean(mode));
    const { root, title } = scene.pages[0];
    const id = key + mode;
    const els = [];
    // Preserve hand-dithered illustrations, separate every label and graph bar.
    for (const layer of root.children) {
      layer.children = layer.children.filter((part, index) => {
        const { x, y, w, h, text, align, color, font_size: size, fill, radius } = part;
        const box = { id: layer.id + "-" + index, x, y, w, h };
        if (part.type === "text") {
          els.push({ ...box, kind: "text", text, size, color, align });
          return false;
        }
        if (
          part.type === "box" &&
          ["forecast", "outlook", "moisture", "generation"].includes(layer.id) &&
          [39, 42, 11, 16].includes(w)
        ) {
          els.push({ ...box, kind: "rect", color: fill, radius, group: layer.id + "-bars" });
          return false;
        }
        return true;
      });
    }
    layouts[id] = { title, w: root.w, h: root.h, els };
    writeFileSync(input, JSON.stringify(scene));
    execFileSync(process.argv[3], [
      input,
      join(dir, id + ".png"),
      "--size",
      root.w + "x" + root.h,
      "--glass",
      glass,
    ]);
  }
}
unlinkSync(input);
rmdirSync(temp);
writeFileSync(join(dir, "layouts.json"), JSON.stringify(layouts, null, 2) + "\n");
