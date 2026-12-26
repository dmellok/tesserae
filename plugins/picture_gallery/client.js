// picture_gallery, Spectra full-bleed image. Pulls a random file
// from a local folder under data/plugins/picture_gallery/. No
// overlay, local photos rarely need captioning.
//
// The Scale option maps onto object-fit (issue #296). The shared
// .is-bleed rule defaults the <img> to cover, which is "Fill"; every
// other mode is set inline here so the dropdown actually does something.
// "Fit with blurred background" paints a blurred, cover-scaled copy of
// the same image behind the contained one.

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const OBJECT_FIT = {
  fit: "contain",
  fill: "cover",
  stretch: "fill",
  center: "none",
  blurred: "contain",
};

export default function render(shadow, ctx) {
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const data = ctx?.data ?? {};
  const opts = ctx?.cell?.options || {};
  const showFilename = opts.show_filename === true; // default false
  const scale = OBJECT_FIT[String(opts.scale || "fit")] ? String(opts.scale || "fit") : "fit";
  const objectFit = OBJECT_FIT[scale];
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="picture_gallery">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${t("gallery", "Gallery")}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  if (!data.url) {
    shadow.innerHTML = `
      ${css}
      <div class="w is-bleed" data-widget="picture_gallery">
        <div class="bleed-empty">${t("no_images", "No images.")}</div>
      </div>`;
    return;
  }

  const paired = ["row", "column"].includes(data.pair_layout)
    && data.pair_primary_url && data.pair_mate_url;
  const row = data.pair_layout === "row";
  const gap = Math.min(100, Math.max(0, Number(data.pair_gap ?? opts.pair_gap ?? 2) || 0));
  const divider = opts.pair_divider === "black" ? "#000"
    : opts.pair_divider === "white" ? "#fff" : "var(--surface-sunken)";
  const photo = (url, filename) => {
    const src = escapeHtml(url);
    const alt = escapeHtml(filename);
    return `<div class="pg-photo">
      ${scale === "blurred" ? `<img src="${src}" alt="" aria-hidden="true" class="pg-blur">` : ""}
      <img class="pg-image" src="${src}" alt="${alt}" style="object-fit:${objectFit};">
      ${showFilename && filename ? `<div class="img-overlay"><span class="sub">${alt}</span></div>` : ""}
    </div>`;
  };
  shadow.innerHTML = `
    ${css}
    <style>
      .pg-photos {
        position: absolute;
        inset: 0;
        display: flex;
        flex-direction: ${row ? "row" : "column"};
      }
      .pg-photos.paired {
        --pair-gap: min(calc(${gap}px / var(--c-zoom, 1)), 50%);
        gap: var(--pair-gap);
      }
      .pg-photos.paired::after {
        content: "";
        position: absolute;
        inset: 0;
        margin: auto;
        width: ${row ? "var(--pair-gap)" : "100%"};
        height: ${row ? "100%" : "var(--pair-gap)"};
        background: ${divider};
        pointer-events: none;
      }
      .pg-photo { position: relative; overflow: hidden; flex: 1; min-width: 0; min-height: 0; }
      .pg-photo img { position: relative; width: 100%; height: 100%; display: block; }
      .pg-photo .pg-blur {
        position: absolute;
        inset: 0;
        object-fit: cover;
        filter: blur(18px);
        transform: scale(1.1);
      }
    </style>
    <div class="w is-bleed" data-widget="picture_gallery" data-scale="${scale}" style="overflow:hidden;">
      <div class="pg-photos${paired ? " paired" : ""}">
        ${photo(paired ? data.pair_primary_url : data.url, data.filename)}
        ${paired ? photo(data.pair_mate_url, data.pair_filename) : ""}
      </div>
    </div>`;

  if (paired) {
    const panes = shadow.querySelector(".pg-photos");
    const primary = panes.firstElementChild;
    // The composer waits for render, then checks only images in the DOM.
    // Include a survivor's off-screen upgrade in that wait, with a limit.
    const showPair = async () => {
      // Changing a pane's source during decode rejects that decode, so let
      // both settle before upgrading either photo to the full cell.
      await Promise.all([...panes.children].map(async (tile) => {
        try {
          await tile.querySelector(".pg-image").decode();
        } catch {
          tile.remove();
        }
      }));
      if (!shadow.contains(panes) || panes.childElementCount === 2) return;
      panes.classList.remove("paired");
      const survivor = panes.firstElementChild;
      if (!survivor) {
        panes.className = "bleed-empty";
        panes.textContent = t("no_images", "No images.");
        return;
      }
      // Keep the pane rendition if the full-size request fails.
      const url = survivor === primary ? data.url : data.pair_mate_full_url;
      if (!url) return;
      const full = new Image();
      full.src = url;
      try {
        await full.decode();
      } catch {
        return;
      }
      if (!shadow.contains(survivor)) return;
      for (const img of survivor.querySelectorAll("img")) img.src = url;
    };
    return Promise.race([
      showPair(),
      new Promise((resolve) => setTimeout(resolve, 5000)),
    ]);
  }
}
