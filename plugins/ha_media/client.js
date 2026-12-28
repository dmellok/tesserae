// Album art with an optional blurred backdrop. Show progress only
// when the player reports both a position and a duration.

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const STATE_ICON = {
  playing: "ph-play",
  paused: "ph-pause",
  idle: "ph-circle",
  off: "ph-power",
  unavailable: "ph-warning-circle",
};

const STATE_ACCENT = {
  playing: "var(--accent-3)",
  paused: "var(--accent-2)",
  idle: "var(--text-muted)",
  off: "var(--text-muted)",
  unavailable: "var(--accent-1)",
};

function stateIcon(s) {
  return STATE_ICON[(s || "").toLowerCase()] || "ph-music-notes";
}

function stateAccent(s) {
  return STATE_ACCENT[(s || "").toLowerCase()] || "var(--text-secondary)";
}

// server.py collapses the player's state to a closed vocabulary
// (playing / paused / idle / off / unavailable), so each id names a
// translated slot; anything else passes through as data.
function stateLabel(s, t) {
  switch ((s || "").toLowerCase()) {
    case "playing": return t("state_playing", "playing");
    case "paused": return t("state_paused", "paused");
    case "idle": return t("state_idle", "idle");
    case "off": return t("state_off", "off");
    case "unavailable": return t("state_unavailable", "unavailable");
    default: return s || "";
  }
}

function fmtMmSs(seconds) {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds < 0) return "";
  const total = Math.floor(seconds);
  return `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const opts = ctx?.cell?.options || {};
  const showProgress = opts.show_progress !== false;
  const showBleed = opts.show_art_bleed !== false;
  const bento = ctx?.cell?.style === "bento";
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_media">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(t("media", "Media"))}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  const name = data.name || t("media", "Media");
  const state = data.state || "";
  const stateText = stateLabel(state, t);
  const title = data.title || "";
  const artist = data.artist || "";
  const album = data.album || "";
  const source = data.source || "";
  const art = data.art_url || "";

  const accent = stateAccent(state);
  const ph = stateIcon(state);
  const isPlaying = ["playing", "paused"].includes((state || "").toLowerCase());
  const metaTitle = isPlaying && title ? title : name;
  const metaSubBits = isPlaying
    ? [artist, album].filter(Boolean)
    : [source || stateText || t("state_idle", "idle")];
  const metaSub = metaSubBits.join(" · ");

  const heroBody = art
    ? `<img src="${escapeHtml(art)}" alt="">`
    : `<i class="ph-bold ph-music-notes"></i>`;

  // Album-art bleed, a stretched, blurred copy of the same image
  // sitting behind the body content. Adds atmospheric warmth to the
  // tile so the album palette informs the whole cell, not just the
  // small hero square. Skipped when there's no art or the user has
  // turned it off.
  const bleedLayer = (!bento && showBleed && art)
    ? `<div class="media-bleed" aria-hidden="true">
        <img src="${escapeHtml(art)}" alt="">
      </div>`
    : "";

  const hasProgress = Number.isFinite(data.position_pct)
    && Number.isFinite(data.media_position)
    && Number.isFinite(data.media_duration)
    && data.media_duration > 0;
  const positionPct = hasProgress ? Math.max(0, Math.min(100, data.position_pct)) : 0;

  let progressBar = "";
  if (showProgress && hasProgress) {
    progressBar = `
      <div class="img-progress">
        <div class="img-progress-track">
          <div class="img-progress-fill" style="width:${positionPct.toFixed(1)}%;background:${accent}"></div>
        </div>
        <div class="img-progress-times">
          <span>${escapeHtml(fmtMmSs(data.media_position))}</span>
          <span>${escapeHtml(fmtMmSs(data.media_duration))}</span>
        </div>
      </div>`;
  }

  const layout = `
    .w[data-widget="ha_media"] {
      position: relative;
      overflow: hidden;
    }
    /* Album-art bleed. Stretched + blurred + dimmed copy of the
       album art behind everything. Sits at z-index 0; .w-body
       sits at z-index 1 so its content shows on top. The blur
       softens the source so the tile keeps its bauhaus calm and
       the art's palette tints the whole cell. */
    .media-bleed {
      position: absolute;
      inset: 0;
      z-index: 0;
      overflow: hidden;
      pointer-events: none;
    }
    .media-bleed img {
      width: 110%;
      height: 110%;
      position: absolute;
      top: -5%;
      left: -5%;
      object-fit: cover;
      filter: blur(28px) saturate(1.1);
      opacity: 0.45;
    }
    /* Soft surface-tinted overlay so text contrast stays legible
       on top of the blurred art (otherwise white-on-bright-art
       fails). */
    .media-bleed::after {
      content: "";
      position: absolute;
      inset: 0;
      background: color-mix(in oklab, var(--surface) 55%, transparent);
    }
    .w[data-widget="ha_media"] .w-title,
    .w[data-widget="ha_media"] .w-body {
      position: relative;
      z-index: 1;
    }
  `;

  shadow.innerHTML = `
    ${css}
    <style>${layout}</style>
    <div class="w${bento ? " bento" : ""}${bento && showBleed && art ? " art-edge" : ""}" data-widget="ha_media">
      ${bleedLayer}
      <div class="w-title">
        <i class="ph-bold ${ph}" style="color:${accent}"></i>
        <h3>${escapeHtml(name)}</h3>
        ${state ? `<span class="w-title-meta" style="color:${accent}">${escapeHtml(stateText)}</span>` : ""}
      </div>
      <div class="w-body img-body">
        <div class="img-hero">${heroBody}</div>
        <div class="img-meta">
          <span class="title">${escapeHtml(metaTitle)}</span>
          <span class="sub">${escapeHtml(metaSub)}</span>
          ${progressBar}
        </div>
      </div>
    </div>`;
}
