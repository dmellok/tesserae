// ha_history, single sensor → full Chart.js line chart with axes
// (current value + trend arrow + min/max in the chart legend strip).
// Multiple sensors → compact list with each row's current value.

import { lineChart, tokens } from "../../static/spectra-chart.js";

const TREND_ICON = {
  up: "ph-arrow-up-right",
  down: "ph-arrow-down-right",
  flat: "ph-arrow-right",
};

const TREND_ACCENT = {
  up: "var(--accent-3)",
  down: "var(--accent-1)",
  flat: "var(--text-secondary)",
};

const TREND_ACCENT_TOKEN = {
  up: "accent3",
  down: "accent1",
  flat: "textSecondary",
};

function escapeHtml(s) {
  return String(s ?? "").replace(
    /[&<>"']/g,
    (c) =>
      ({
        "&": "&amp;",
        "<": "&lt;",
        ">": "&gt;",
        '"': "&quot;",
        "'": "&#39;",
      })[c]
  );
}

// ``title`` is the cell's own Title option; the server falls it back to
// the entity's friendly name when the user left it blank, so this heading
// honours a custom title instead of always printing the entity name.
// ``valueStyle`` picks where the current reading goes: "legend" keeps it
// in the strip under the chart; "headline" draws it large above the chart
// with the trend arrow and low / high beside it, for the weather-style
// "value at a glance, history for context" card (issue #282).
function renderSingle(item, hours, title, valueStyle, t) {
  const trendAccent = TREND_ACCENT[item.trend] || TREND_ACCENT.flat;
  const trendPh = TREND_ICON[item.trend] || TREND_ICON.flat;
  const headline = valueStyle === "headline";
  const chart = `
      <div style="flex:1 1 auto;min-height:0;position:relative">
        ${
          Array.isArray(item.values) && item.values.length
            ? "<canvas></canvas>"
            : `<p class="u-muted">${escapeHtml(t("no_samples_in_window", "No samples in the window."))}</p>`
        }
      </div>`;
  const lowHigh = `
        <span class="chart-key"><span class="u-label">${escapeHtml(t("low", "Low"))}</span> ${escapeHtml(item.min || "-")}</span>
        <span class="chart-key"><span class="u-label">${escapeHtml(t("high", "High"))}</span> ${escapeHtml(item.max || "-")}</span>`;
  const body = headline
    ? `
      <div class="hist-headline">
        <span class="hist-headline-v">${escapeHtml(item.current)}${item.unit ? `<small> ${escapeHtml(item.unit)}</small>` : ""}
          <i class="ph-bold ${trendPh}" style="color:${trendAccent}"></i></span>
        <span class="hist-headline-lohi">${lowHigh}</span>
      </div>
      ${chart}`
    : `
      ${chart}
      <div class="chart-legend">
        <span class="chart-key u-spread" style="gap:var(--space-3)">
          <span style="font-weight:var(--fw-black);font-size:var(--fs-lead);color:var(--text-primary)">
            ${escapeHtml(item.current)}${item.unit ? `<small style="font-size:var(--fs-label);color:var(--text-secondary);font-weight:var(--fw-bold)"> ${escapeHtml(item.unit)}</small>` : ""}
          </span>
          <i class="ph-bold ${trendPh}" style="color:${trendAccent};font-size:1em"></i>
        </span>
        ${lowHigh}
      </div>`;
  return `
    <style>
      .chart-key .u-label { font-size: inherit; color: var(--text-secondary); }
      .hist-headline { display: flex; align-items: baseline; justify-content: space-between; gap: var(--space-3); flex: 0 0 auto; }
      .hist-headline-v { font-size: var(--fs-display); font-weight: var(--fw-black); line-height: var(--lh-tight); color: var(--text-primary); font-variant-numeric: tabular-nums; white-space: nowrap; }
      .hist-headline-v small { font-size: .45em; color: var(--text-secondary); font-weight: var(--fw-bold); }
      .hist-headline-v i { font-size: .5em; vertical-align: .3em; }
      .hist-headline-lohi { display: flex; flex-direction: column; align-items: flex-end; gap: var(--space-1); }
    </style>
    <div class="w-title">
      <i class="ph-bold ph-chart-line-up" style="color:${trendAccent}"></i>
      <h3>${escapeHtml(title || item.name)}</h3>
      <span class="w-title-meta">${hours}${escapeHtml(t("hours_abbr", "H"))}</span>
    </div>
    <div class="w-body" style="gap:var(--space-2)">${body}
    </div>`;
}

function renderMulti(items, title, hours, t) {
  const rows = items
    .map((it, i) => {
      const accent = TREND_ACCENT[it.trend] || TREND_ACCENT.flat;
      const ph = TREND_ICON[it.trend] || TREND_ICON.flat;
      const unit = it.unit
        ? `<small style="font-size:var(--fs-label);color:var(--text-secondary);font-weight:var(--fw-semi)"> ${escapeHtml(it.unit)}</small>`
        : "";
      return `
      <div class="list-row ${i % 2 ? "is-zebra" : ""}">
        <div class="list-lead">
          <i class="ph-bold ${ph}" style="color:${accent}"></i>
          <span class="list-title">${escapeHtml(it.name)}</span>
        </div>
        <span class="list-meta">${escapeHtml(it.current)}${unit}</span>
      </div>`;
    })
    .join("");
  return `
    <div class="w-title">
      <i class="ph-bold ph-chart-line-up" style="color:var(--accent-3)"></i>
      <h3>${escapeHtml(title)}</h3>
      <span class="w-title-meta">${hours}${escapeHtml(t("hours_abbr", "H"))}</span>
    </div>
    <div class="w-body list-body">${rows}</div>`;
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;
  // server.py sends "History" verbatim for a multi-sensor cell with no
  // Title option (and the entity's friendly name for a single one), so
  // only that exact default gets translated; a typed title is the user's.
  const title = data.title && data.title !== "History" ? data.title : t("history", "History");

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_history">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  const items = Array.isArray(data.items) ? data.items : [];
  const hours = data.hours || 24;

  if (data.empty || items.length === 0) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_history">
        <div class="w-title"><i class="ph-bold ph-chart-line-up"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(t("no_sensors_selected", "No sensors selected."))}</p></div>
      </div>`;
    return;
  }

  // Fragments (issue #60): the Panels canvas can place just one part of the
  // widget. ``ctx.fragment`` selects which; "full" (default) is the whole
  // card. "chart" drops the title + legend; "value" is the current reading.
  const frag = ctx?.fragment || "full";
  const single = items.length === 1;

  if (frag === "value") {
    const it = items[0];
    const accent = TREND_ACCENT[it.trend] || TREND_ACCENT.flat;
    const ph = TREND_ICON[it.trend] || TREND_ICON.flat;
    shadow.innerHTML = `
      ${css}
      <style>
        .hist-frag-value { display: flex; flex-direction: column; align-items: center; justify-content: center; height: 100%; gap: var(--space-1); }
        .hist-frag-value .v { font-size: clamp(1.8em, 26cqmin, 6em); font-weight: var(--fw-black); line-height: 1; color: ${accent}; font-variant-numeric: tabular-nums; }
        .hist-frag-value .v small { font-size: .38em; color: var(--text-secondary); font-weight: var(--fw-bold); }
        .hist-frag-value .lo-hi { display: flex; gap: var(--space-3); font-size: var(--fs-caption); font-weight: var(--fw-bold); color: var(--text-secondary); text-transform: var(--label-transform, uppercase); letter-spacing: var(--ls-label); }
      </style>
      <div class="w" data-widget="ha_history"><div class="w-body hist-frag-value">
        <span class="v">${escapeHtml(it.current)}${it.unit ? `<small> ${escapeHtml(it.unit)}</small>` : ""} <i class="ph-bold ${ph}" style="color:${accent};font-size:.42em;vertical-align:.35em"></i></span>
        <span class="lo-hi"><span>${escapeHtml(t("low", "Low"))} ${escapeHtml(it.min || "-")}</span><span>${escapeHtml(t("high", "High"))} ${escapeHtml(it.max || "-")}</span></span>
      </div></div>`;
    return;
  }

  let body;
  if (frag === "chart") {
    body =
      single && Array.isArray(items[0].values) && items[0].values.length
        ? '<div class="w-body"><div style="flex:1 1 auto;min-height:0;position:relative"><canvas></canvas></div></div>'
        : `<div class="w-body"><p class="u-muted">${escapeHtml(t("no_chart_for_selection", "No chart for this selection."))}</p></div>`;
  } else {
    body = single
      ? renderSingle(items[0], hours, title, data.value_style, t)
      : renderMulti(items, title, hours, t);
  }
  shadow.innerHTML = `
    ${css}
    <div class="w${ctx?.cell?.style === "bento" ? " bento readings" : ""}" data-widget="ha_history">${body}</div>`;

  if (items.length === 1) {
    const item = items[0];
    const canvas = shadow.querySelector("canvas");
    if (canvas && Array.isArray(item.values) && item.values.length >= 2) {
      const tok = tokens(shadow.host);
      const accent = tok[TREND_ACCENT_TOKEN[item.trend] || "accent3"];

      // Min/max point markers, only on if the user hasn't disabled
      // them via cell options. Min pip in slate, max in ochre, so
      // they read as cool/warm extremes at a glance.
      const markers = [];
      if (data.show_min_max !== false && Number.isFinite(item.min_idx)) {
        markers.push({
          index: item.min_idx,
          color: tok.accent5,
          label: item.min,
          position: "below",
          radius: 5,
        });
      }
      if (
        data.show_min_max !== false &&
        Number.isFinite(item.max_idx) &&
        item.max_idx !== item.min_idx
      ) {
        markers.push({
          index: item.max_idx,
          color: tok.accent2,
          label: item.max,
          position: "above",
          radius: 5,
        });
      }

      // Hourly-profile overlay, server already filters this to long
      // windows. Stretch the 24-point profile to match the main
      // series length so it tracks across the chart's x-axis rather
      // than bunching up at the start.
      let overlay = null;
      if (
        data.show_profile !== false &&
        Array.isArray(item.hourly_profile) &&
        item.hourly_profile.some((v) => v != null)
      ) {
        const stretched = stretchProfile(item.hourly_profile, item.values.length);
        if (stretched) {
          overlay = { values: stretched, color: tok.textMuted };
        }
      }

      const threshold = Number.isFinite(data.threshold)
        ? {
            value: data.threshold,
            label: `${formatThresholdLabel(data.threshold)}${item.unit ? " " + item.unit : ""}`,
            color: tok.accent1,
          }
        : null;

      // Clock times / dates from the server (one per plotted point, in the
      // app's timezone). Sample ordinals are the fallback for history with
      // no usable timestamps; they say nothing about when, so they're the
      // last resort rather than the default.
      const axis =
        Array.isArray(item.times) && item.times.length === item.values.length
          ? item.times
          : item.values.map((_, i) => `${i + 1}`);

      lineChart(canvas, {
        tokens: tok,
        labels: axis,
        values: item.values,
        // Sample times, so a stretch with no change keeps its real width.
        at: item.at,
        until: item.until,
        held: item.held,
        ticks: item.ticks,
        color: accent,
        markers,
        overlay,
        threshold,
        // Optional fixed value-axis bounds from the cell options; the
        // helper ignores anything that isn't a finite number.
        yMin: data.y_min,
        yMax: data.y_max,
      });
    }
  }
}

// Stretch a 24-bin hourly profile to N samples so it aligns with the
// main series's x-axis. Linear interpolation between bins; nulls fall
// back to the nearest neighbour so a sparse profile doesn't tear the
// line. Returns null when the profile has too few non-null bins to
// be meaningful.
function stretchProfile(profile, n) {
  const nonNull = profile.filter((v) => v != null);
  if (nonNull.length < 6) return null;
  // Fill in nulls with the nearest neighbour so interpolation works.
  const filled = profile.slice();
  for (let i = 0; i < 24; i++) {
    if (filled[i] != null) continue;
    let lo = i - 1;
    while (lo >= 0 && filled[lo] == null) lo--;
    let hi = i + 1;
    while (hi < 24 && filled[hi] == null) hi++;
    if (lo >= 0 && hi < 24) filled[i] = (filled[lo] + filled[hi]) / 2;
    else if (lo >= 0) filled[i] = filled[lo];
    else if (hi < 24) filled[i] = filled[hi];
  }
  const out = [];
  for (let i = 0; i < n; i++) {
    const t = (i / Math.max(1, n - 1)) * 23;
    const lo = Math.floor(t);
    const hi = Math.min(23, lo + 1);
    const f = t - lo;
    out.push(filled[lo] * (1 - f) + filled[hi] * f);
  }
  return out;
}

function formatThresholdLabel(v) {
  const n = Number(v);
  if (!Number.isFinite(n)) return String(v);
  return n.toFixed(2).replace(/\.?0+$/, "");
}
