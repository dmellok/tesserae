// weather_now, Spectra weather archetype.
//
// Renders ``.w`` → optional ``.w-title`` → ``.w-body.wx-body`` with a
// hero (icon + temp + condition) and a 4-cell metric strip pulled from
// ctx.data.metrics. Size-tiered behaviour via container queries:
//
//   xs  hero only, drop the metric strip entirely.
//   sm  hero + 2 metrics, icon-only (no labels).
//   md  hero + 4 metrics (default layout).
//   lg  hero (grows to fill), 4 metrics, sunrise/sunset arc band.
//
// Semantic weather icon names map to Phosphor bold glyphs via
// PH_BY_NAME; metric icons via METRIC_PH.

const PH_BY_NAME = {
  sun: "ph-sun",
  moon: "ph-moon",
  cloud: "ph-cloud",
  partly: "ph-cloud-sun",
  "partly-night": "ph-cloud-moon",
  drizzle: "ph-drop",
  rain: "ph-cloud-rain",
  "rain-heavy": "ph-cloud-rain",
  showers: "ph-cloud-rain",
  snow: "ph-snowflake",
  storm: "ph-cloud-lightning",
  fog: "ph-cloud-fog",
};

// Condition → accent token. Sun/UV uses ochre, rain/water uses teal,
// stable cloud/cold uses slate blue, storms get the terracotta alert
// colour. Night-time icons fall back to text-secondary so a dark icon
// on a dark theme doesn't go invisible.
const COND_ACCENT = {
  sun: "var(--accent-2)",            // ochre
  moon: "var(--text-secondary)",
  cloud: "var(--accent-5)",          // slate blue
  partly: "var(--accent-2)",
  "partly-night": "var(--text-secondary)",
  drizzle: "var(--accent-4)",        // teal
  rain: "var(--accent-4)",
  "rain-heavy": "var(--accent-4)",
  showers: "var(--accent-4)",
  snow: "var(--accent-5)",
  storm: "var(--accent-1)",          // terracotta, alert
  fog: "var(--text-muted)",
};

const METRIC_PH = {
  humidity: "ph-drop",
  wind: "ph-wind",
  rainprob: "ph-cloud-rain",
  uv: "ph-sun",
  pressure: "ph-gauge",
  dew: "ph-drop-half",
  visibility: "ph-eye",
  cloud: "ph-cloud",
};

// Metric icon accent, water-themed metrics teal, sun-themed ochre,
// neutral measurements stay text-secondary so the grid keeps a steady
// rhythm rather than every cell shouting for attention.
const METRIC_ACCENT = {
  humidity: "var(--accent-4)",
  wind: "var(--text-secondary)",
  rainprob: "var(--accent-4)",
  uv: "var(--accent-2)",
  pressure: "var(--text-secondary)",
  dew: "var(--accent-4)",
  visibility: "var(--text-secondary)",
  cloud: "var(--text-secondary)",
};

// Metric icon → strings/<locale>.json key. server.py's metrics array
// already carries an English `label` (fallback text for ctx.t()); this
// just names the translated slot for each metric so a locale can swap it.
const METRIC_LABEL_KEY = {
  humidity: "metric_humidity",
  wind: "metric_wind",
  rainprob: "metric_rain_today",
  uv: "metric_uv",
  pressure: "metric_pressure",
  dew: "metric_dew",
  visibility: "metric_visibility",
  cloud: "metric_cloud",
};

// WMO weather code → strings/<locale>.json key, mirrors server.py's
// _WMO table 1:1 so a translated condition matches the exact English
// text (``data.cond``) it replaces rather than a coarser icon-grouped
// approximation. Keep in sync if server.py's _WMO table changes.
const COND_KEY_BY_CODE = {
  0: "cond_clear",
  1: "cond_mostly_clear",
  2: "cond_partly_cloudy",
  3: "cond_overcast",
  45: "cond_fog",
  48: "cond_rime_fog",
  51: "cond_drizzle_light",
  53: "cond_drizzle",
  55: "cond_drizzle_dense",
  61: "cond_rain_light",
  63: "cond_rain",
  65: "cond_rain_heavy",
  71: "cond_snow_light",
  73: "cond_snow",
  75: "cond_snow_heavy",
  80: "cond_showers",
  81: "cond_showers",
  82: "cond_showers_violent",
  95: "cond_thunderstorm",
  96: "cond_thunderstorm",
  99: "cond_thunderstorm",
};

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtTemp(v) {
  if (v == null) return "-";
  return Math.round(Number(v)) + "°";
}

function fmtMetric(m) {
  if (m == null || m.value == null) return "-";
  const v = m.value;
  if (typeof v === "number") {
    return (v >= 100 ? Math.round(v) : v).toString();
  }
  return String(v);
}

// Sunrise / sunset arc, painted at md-tall + lg. Plots a semicircle
// from rise to set with a marker at the current wall-clock position.
// viewBox 100x60 keeps the arc a true semicircle (rx=ry=40) so it
// reads well in both the wide horizontal band below the metrics (md
// tall) and the tall narrow right-column strip (lg). Falls back to an
// empty string when the upstream payload is missing rise/set values
// so cells that don't paint it don't reserve dead space.
function sunArc(sun) {
  if (!sun || sun.riseMin == null || sun.setMin == null) return "";
  const rise = sun.riseMin;
  const set = sun.setMin;
  const now = sun.nowMin ?? rise;
  const span = Math.max(1, set - rise);
  const t = Math.max(0, Math.min(1, (now - rise) / span));
  // Semicircle centred at (50, 50), rx=ry=40. Parametric sun position:
  // x = 50 - 40*cos(pi*t), y = 50 - 40*sin(pi*t).
  const cx = (50 - 40 * Math.cos(Math.PI * t)).toFixed(1);
  const cy = (50 - 40 * Math.sin(Math.PI * t)).toFixed(1);
  const dayLengthMin = Math.max(0, set - rise);
  const dayH = Math.floor(dayLengthMin / 60);
  const dayM = dayLengthMin % 60;
  const dayLabel = `${dayH}h ${String(dayM).padStart(2, "0")}m`;
  return `
    <div class="wx-sun">
      <svg viewBox="0 0 100 60" preserveAspectRatio="xMidYMax meet" aria-hidden="true">
        <line x1="0" y1="50" x2="100" y2="50"
              stroke="var(--text-muted)" stroke-width="0.8" opacity="0.45"/>
        <path d="M 10 50 A 40 40 0 0 1 90 50"
              fill="none" stroke="var(--text-secondary)"
              stroke-width="1.4" stroke-dasharray="2 2" opacity="0.55"/>
        <circle cx="${cx}" cy="${cy}" r="3.5" fill="var(--accent-2)"/>
        <circle cx="10" cy="50" r="1.8" fill="var(--text-muted)"/>
        <circle cx="90" cy="50" r="1.8" fill="var(--text-muted)"/>
      </svg>
      <div class="wx-sun-meta">
        <span class="wx-sun-end">
          <i class="ph-bold ph-sun-horizon" style="color:var(--accent-2)"></i>
          ${escapeHtml(sun.rise || "--:--")}
        </span>
        <span class="wx-sun-day">${escapeHtml(dayLabel)}</span>
        <span class="wx-sun-end">
          <i class="ph-bold ph-moon" style="color:var(--text-secondary)"></i>
          ${escapeHtml(sun.set || "--:--")}
        </span>
      </div>
    </div>
  `;
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  if (data.error) {
    shadow.innerHTML = `
      <link rel="stylesheet" href="/static/style/spectra-widgets.css">
      <div class="w">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(t("weather", "Weather"))}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  const label = data.label || "";
  const icon = PH_BY_NAME[data.icon] || "ph-cloud";
  const heroAccent = COND_ACCENT[data.icon] || "var(--accent-4)";
  const temp = fmtTemp(data.temp);
  const condKey = COND_KEY_BY_CODE[data.code];
  const cond = condKey ? t(condKey, data.cond || "") : (data.cond || "");
  const feels = data.feels != null ? `${t("feels", "feels")} ${fmtTemp(data.feels)}` : "";
  const subParts = [cond, feels].filter(Boolean);

  const metrics = Array.isArray(data.metrics) ? data.metrics.slice(0, 4) : [];
  const cells = metrics.map((m) => {
    const ph = METRIC_PH[m.icon] || "ph-circle";
    const accent = METRIC_ACCENT[m.icon] || "var(--text-secondary)";
    const labelKey = METRIC_LABEL_KEY[m.icon];
    const mLabel = labelKey ? t(labelKey, m.label || "") : (m.label || "");
    const unit = m.unit ? `<span class="unit"> ${escapeHtml(m.unit)}</span>` : "";
    return `
      <div class="wx-cell">
        <span class="d">${escapeHtml(mLabel)}</span>
        <i class="ph-bold ${ph}" style="color:${accent}"></i>
        <span class="t">${escapeHtml(fmtMetric(m))}${unit}</span>
      </div>`;
  }).join("");

  const titleBar = label
    ? `<div class="w-title"><i class="ph-bold ph-map-pin" style="color:var(--accent-4)"></i><h3>${escapeHtml(label)}</h3></div>`
    : "";

  const arcBlock = sunArc(data.sun);

  // Fragments (issue #60): the Panels canvas can place just one part of the
  // widget. ``ctx.fragment`` selects which; "full" (default) is the whole
  // card below. Each fragment paints self-contained, filling its own box.
  const frag = ctx?.fragment || "full";
  const SHEET = '<link rel="stylesheet" href="/static/style/spectra-widgets.css">';
  if (frag === "temp") {
    shadow.innerHTML = `${SHEET}
      <style>
        .w-body { display: flex; align-items: center; justify-content: center; height: 100%; gap: var(--space-3); }
        .wx-now { display: flex; align-items: center; gap: var(--space-3); min-width: 0; }
        .wx-now .ph-bold { font-size: clamp(2.4em, 30cqmin, 8em); color: ${heroAccent}; line-height: 1; }
        .wx-lockup { display: flex; flex-direction: column; gap: var(--space-1); min-width: 0; }
        .wx-temp { font-size: clamp(2.2em, 26cqmin, 7em); line-height: var(--lh-tight); }
        .wx-cond { font-size: clamp(0.85em, 5cqmin, 1.5em); color: var(--text-secondary); }
      </style>
      <div class="w" data-widget="weather_now"><div class="w-body">
        <div class="wx-now">
          <i class="ph-bold ${icon}"></i>
          <div class="wx-lockup"><div class="wx-temp">${escapeHtml(temp)}</div>${
            cond ? `<div class="wx-cond">${escapeHtml(cond)}</div>` : ""
          }</div>
        </div>
      </div></div>`;
    return;
  }
  if (frag === "metrics") {
    shadow.innerHTML = `${SHEET}
      <style>
        .w-body { display: flex; align-items: center; height: 100%; }
        .wx-forecast { display: flex; align-items: stretch; gap: var(--space-3); width: 100%; }
        .wx-cell { flex: 1; min-width: 0; }
        .wx-cell .d { display: none; }
      </style>
      <div class="w" data-widget="weather_now"><div class="w-body">${
        cells ? `<div class="wx-forecast">${cells}</div>` : `<p class="u-muted">${escapeHtml(t("no_metrics", "No metrics"))}</p>`
      }</div></div>`;
    return;
  }
  if (frag === "sun") {
    shadow.innerHTML = `${SHEET}
      <style>
        .w-body { height: 100%; display: grid; }
        .wx-sun { display: grid; grid-template-rows: 1fr auto; gap: var(--space-2); height: 100%; min-height: 0; padding: var(--space-3); }
        .wx-sun svg { width: 100%; height: 100%; min-height: 0; display: block; align-self: end; }
        .wx-sun-meta { display: flex; justify-content: space-between; align-items: center; font-size: var(--fs-caption); font-weight: var(--fw-bold); color: var(--text-muted); letter-spacing: var(--ls-label); text-transform: var(--label-transform, uppercase); }
        .wx-sun-end { display: inline-flex; align-items: center; gap: 0.35em; }
        .wx-sun-day { color: var(--text-secondary); }
      </style>
      <div class="w" data-widget="weather_now"><div class="w-body">${
        arcBlock || `<p class="u-muted">${escapeHtml(t("no_sun_data", "No sun data"))}</p>`
      }</div></div>`;
    return;
  }

  if (ctx?.cell?.style === "bento" && frag === "full") {
    shadow.innerHTML = `
      <link rel="stylesheet" href="/static/style/spectra-widgets.css">
      <style>
        .conditions {
          flex: 1 1 0;
          min-height: 0;
          display: grid;
          grid-template-columns: ${arcBlock ? "minmax(0, 1.2fr) minmax(0, 1fr)" : "1fr"};
          gap: var(--bento-gap);
        }
        .current, .wx-sun {
          container-type: size;
          display: flex;
          flex-direction: column;
          justify-content: space-evenly;
        }
        .current { min-width: 0; padding-inline: var(--bento-gap); }
        .current .w-title { font-size: clamp(12px, 9cqmin, 42px); }
        .temperature {
          display: flex;
          align-items: center;
          font-size: min(${temp.length > 3 ? 26 : 34}cqw, 45cqh);
          font-weight: var(--fw-bold);
          line-height: 1;
          letter-spacing: -0.06em;
        }
        .temperature i { font-size: 0.7em; margin-inline-end: 0.12em; }
        .condition { font-weight: var(--fw-bold); font-size: min(12cqw, 14cqh); }
        .apparent { font-size: min(11cqw, 11cqh); color: var(--text-secondary); }
        .wx-sun {
          border-radius: var(--bento-radius);
          background: var(--accent-5);
          color: var(--on-accent);
          --text-muted: currentColor;
          --text-secondary: currentColor;
          --accent-2: currentColor;
          padding: var(--bento-gap);
          justify-content: center;
        }
        .wx-sun svg { width: 100%; height: 60%; }
        .wx-sun line, .wx-sun path { opacity: 1; }
        .wx-sun-meta {
          display: grid;
          grid-template-columns: auto auto;
          justify-content: space-between;
          align-items: center;
          font-size: min(10.5cqw, 13cqh);
          font-weight: var(--fw-bold);
        }
        .wx-sun-end { white-space: nowrap; }
        .wx-sun-day {
          grid-column: 1 / -1;
          grid-row: 2;
          text-align: center;
          margin-top: 0.45em;
          font-size: 0.85em;
        }
        .observations {
          flex: 0 0 32%;
          display: grid;
          grid-auto-flow: column;
          grid-auto-columns: minmax(0, 1fr);
          gap: var(--bento-gap);
        }
        .observations .wx-cell {
          display: grid;
          grid-template-columns: auto minmax(0, 1fr);
          grid-template-rows: auto auto;
          align-content: center;
          gap: var(--bento-gap);
          padding: var(--bento-gap);
          border-radius: var(--bento-radius);
          background: var(--surface-sunken);
        }
        .observations .ph-bold { grid-area: 1 / 1; font-size: 28cqmin; }
        .observations .d {
          color: var(--text-primary);
          font-size: min(11cqw, 14cqh);
          white-space: normal;
          text-overflow: clip;
          overflow-wrap: anywhere;
        }
        .observations .t {
          grid-column: 1 / -1;
          font-size: min(23cqw, 36cqh);
          white-space: normal;
          text-align: center;
          text-overflow: clip;
        }
        @container bento (max-width: 440px) {
          .observations .wx-cell { display: flex; justify-content: center; }
          .observations .d { display: none; }
          .observations .ph-bold { font-size: 39cqmin; }
        }
        @container bento (max-width: 280px) {
          .wx-sun-end i { display: none; }
          .wx-sun-meta { font-size: 14cqw; }
          .observations .wx-cell { display: flex; gap: 0; padding: 1px; }
          .observations .ph-bold { font-size: 54cqmin; }
          .observations .t { font-size: 24cqw; }
        }
      </style>
      <div class="w bento" data-widget="weather_now">
        <div class="conditions">
          <div class="current">
            ${titleBar}
            <div class="temperature"><i class="ph-bold ${icon}" style="color:${heroAccent}"></i>${escapeHtml(temp)}</div>
            ${cond ? `<div class="condition">${escapeHtml(cond)}</div>` : ""}
            ${feels ? `<div class="apparent">${escapeHtml(feels)}</div>` : ""}
          </div>
          ${arcBlock}
        </div>
        ${cells ? `<div class="observations">${cells}</div>` : ""}
      </div>`;
    return;
  }

  // Size-tiered layout. The base (.wx-body) is the md case: hero +
  // 4-cell metric strip. Container queries adjust either end:
  //
  //   xs (<=280px)  drop the metric strip entirely; hero claims the
  //                 whole body and stacks vertically so the icon +
  //                 temp lockup centres in the cell.
  //   sm (281-440)  show only 2 metrics, hide labels, icon + value
  //                 is enough at this size and removing labels saves
  //                 the cramped truncation we used to get ("HUMID...").
  //   lg (>=700)    grow the hero icon + temp to actually fill a
  //                 wide cell, light up the sunrise/sunset arc band
  //                 to occupy what used to be dead space.
  const layout = `
    @container (max-width: 280px) {
      .wx-body { justify-content: center; }
      .wx-forecast { display: none; }
      .wx-sun { display: none; }
      .wx-now {
        flex: 1 1 auto;
        flex-direction: column;
        align-items: center;
        justify-content: center;
        gap: var(--space-2);
        text-align: center;
      }
      .wx-now .ph-bold {
        font-size: clamp(2.6em, 30cqmin, 5em);
      }
      .wx-now .wx-lockup {
        display: flex;
        flex-direction: column;
        align-items: center;
        gap: var(--space-1);
      }
      .wx-now .wx-temp { font-size: clamp(2.4em, 22cqmin, 4em); }
      .wx-now .wx-cond { font-size: var(--fs-body); }
    }
    @container (min-width: 281px) and (max-width: 440px) {
      .wx-sun { display: none; }
      .wx-forecast .wx-cell:nth-child(n+3) { display: none; }
      .wx-cell .d { display: none; }
      .wx-forecast { gap: var(--space-3); }
      .wx-cell { gap: var(--space-1); }
    }
    /* md (441-699 wide) default: hero + 4-metric strip, no arc. */
    @container (min-width: 441px) and (max-width: 699px) {
      .wx-sun { display: none; }
    }

    /* md tight (short cells, height under 450) clips when the metric
       labels squeeze the icons + values past the cell. Drop the
       labels and stack icon + value tighter toward the top so the
       row never gets cut off at the bottom. Height-only query so the
       browser parses it independently of width, the combined
       width+height shape was silently failing in some engines. */
    @container (max-height: 449px) {
      .wx-cell .d { display: none; }
      .wx-forecast { gap: var(--space-3); }
      .wx-cell {
        gap: var(--space-2);
        justify-content: flex-start;
        padding-top: var(--space-2);
      }
    }

    /* md tall (height 600+) has spare room below the metric strip.
       Drop the sun arc band in there so the cell stops reading as
       empty at the bottom. Same 3-row hero / metrics / arc grid the
       earlier lg block had. */
    @container (min-width: 441px) and (max-width: 699px) and (min-height: 600px) {
      .wx-body {
        display: grid;
        /* Explicit 1-column track so every grid item stretches to
           the full cell width. Without this the implicit column
           sizes to its widest content (the hero) and the sun arc
           ends up shrunk into the left half of the cell. */
        grid-template-columns: 1fr;
        grid-template-rows: 5fr 3fr 4fr;
        gap: var(--space-4);
        min-height: 0;
      }
      .wx-now {
        min-height: 0;
        align-items: center;
        justify-content: center;
        gap: var(--space-4);
      }
      .wx-forecast {
        align-items: stretch;
        gap: var(--space-3);
        min-height: 0;
      }
      .wx-sun {
        display: grid;
        grid-template-rows: 1fr auto;
        gap: var(--space-2);
        padding: var(--space-3) var(--space-4);
        background: var(--surface-sunken);
        border-radius: var(--radius-0);
        min-height: 0;
      }
      .wx-sun svg {
        width: 100%;
        height: 100%;
        min-height: 0;
        display: block;
      }
      .wx-sun-meta {
        display: flex;
        justify-content: space-between;
        align-items: center;
        font-size: var(--fs-caption);
        font-weight: var(--fw-bold);
        color: var(--text-muted);
        letter-spacing: var(--ls-label);
        text-transform: var(--label-transform, uppercase);
      }
      .wx-sun-end { display: inline-flex; align-items: center; gap: 0.35em; }
      .wx-sun-end .ph-bold { font-size: 1.1em; }
      .wx-sun-day { color: var(--text-secondary); }
    }

    /* lg (700+ wide): 2-column grid. Hero + metrics stack in the left
       column, sun arc fills the right column as a tall vertical strip.
       The right column was the dead space in the first lg pass; moving
       the arc there fills it without crowding the hero or metrics. */
    @container (min-width: 700px) {
      .wx-body {
        display: grid;
        grid-template-columns: 2fr 1fr;
        grid-template-rows: 5fr 4fr;
        gap: var(--space-5);
        min-height: 0;
      }
      .wx-now {
        grid-column: 1;
        grid-row: 1;
        align-items: center;
        justify-content: center;
        min-height: 0;
        gap: var(--space-6);
      }
      .wx-now .ph-bold {
        flex: 0 1 auto;
        font-size: clamp(6em, 32cqmin, 14em);
        line-height: 1;
      }
      .wx-now .wx-lockup {
        flex: 0 1 auto;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: var(--space-1);
      }
      .wx-now .wx-temp {
        font-size: clamp(3em, 18cqmin, 7em);
        line-height: var(--lh-tight);
      }
      .wx-now .wx-cond {
        font-size: clamp(1em, 4cqmin, 1.6em);
      }
      .wx-forecast {
        grid-column: 1;
        grid-row: 2;
        align-items: stretch;
        gap: var(--space-4);
        min-height: 0;
      }
      .wx-forecast .wx-cell {
        font-size: clamp(14px, 6cqmin, 30px);
      }
      /* Sun arc as a tall right-column strip: SVG semicircle on top
         (xMidYMax keeps the horizon line glued to the arc's bottom),
         captions stack vertically below with extra weight so the
         column doesn't read as decorative chrome. */
      .wx-sun {
        grid-column: 2;
        grid-row: 1 / -1;
        display: grid;
        grid-template-rows: 1fr auto;
        gap: var(--space-4);
        padding: var(--space-4);
        background: var(--surface-sunken);
        border-radius: var(--radius-0);
        min-height: 0;
      }
      .wx-sun svg {
        width: 100%;
        height: 100%;
        min-height: 0;
        display: block;
        align-self: end;
      }
      .wx-sun-meta {
        display: grid;
        grid-template-columns: 1fr;
        gap: var(--space-3);
        align-items: center;
        justify-items: center;
        text-align: center;
        font-size: clamp(0.95em, 2.4cqmin, 1.5em);
        font-weight: var(--fw-bold);
        color: var(--text-muted);
        letter-spacing: var(--ls-label);
        text-transform: var(--label-transform, uppercase);
      }
      .wx-sun-end {
        display: inline-flex;
        align-items: center;
        gap: 0.5em;
      }
      .wx-sun-end .ph-bold { font-size: 1.3em; }
      .wx-sun-day {
        color: var(--text-secondary);
        font-size: 1.15em;
      }
    }
  `;

  shadow.innerHTML = `
    <link rel="stylesheet" href="/static/style/spectra-widgets.css">
    <style>${layout}</style>
    <div class="w" data-widget="weather_now">
      ${titleBar}
      <div class="w-body wx-body">
        <div class="wx-now">
          <i class="ph-bold ${icon}" style="color:${heroAccent}"></i>
          <div class="wx-lockup">
            <div class="wx-temp">${escapeHtml(temp)}</div>
            <div class="wx-cond">${escapeHtml(subParts.join(" · "))}</div>
          </div>
        </div>
        ${cells ? `<div class="wx-forecast">${cells}</div>` : ""}
        ${arcBlock}
      </div>
    </div>`;
}
