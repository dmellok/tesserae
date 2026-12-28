// ha_energy, Spectra status archetype with a Chart.js Sankey as
// the centrepiece. Source rails on the left (Solar / Battery
// discharge / Grid import) carry proportional flow ribbons across
// to sink rails on the right (House / Battery charge / Grid export).
// The chartjs-chart-sankey plugin handles layout + colouring; we
// just feed it {from, to, flow} triples plus a colour table keyed
// by rail name so each band picks up its source's accent.
//
// Title bar tracks the time-of-day phase glyph; chips below carry
// battery SoC + today's solar kWh; a comparison sparkline at the
// bottom shows today's series in the flow accent with yesterday's
// as a thin dashed ghost.

import { sankey, tokens } from "../../static/spectra-chart.js";

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function fmtW(v) {
  if (v == null) return "-";
  const n = Number(v);
  if (Number.isNaN(n)) return "-";
  if (Math.abs(n) >= 1000) return `${(n / 1000).toFixed(1)} kW`;
  return `${Math.round(n)} W`;
}

// SVG dual-line sparkline below the Sankey. Both series are calendar
// days in the panel's timezone binned by clock time, 48 half-hour slots
// from midnight to midnight, so the two lines share an x-axis. Today's
// series is null after the current slot, so its line stops at now and
// the "now" pip rides its last point. Yesterday's series renders as a
// thin dashed ghost; today's as a thick filled line in the flow accent.
function comparisonSparklineSvg({ today, yesterday, accent, showNow }) {
  const w = 320;
  const h = 56;
  const padX = 6;
  const padY = 6;
  const innerW = w - padX * 2;
  const innerH = h - padY * 2;

  const isNum = (v) => typeof v === "number" && Number.isFinite(v);
  const todaySeries = Array.isArray(today) ? today : [];
  const yesterdaySeries = Array.isArray(yesterday) ? yesterday : [];
  if (todaySeries.filter(isNum).length < 2) return "";

  const allPoints = [...todaySeries, ...yesterdaySeries].filter(isNum);
  const min = Math.min(...allPoints);
  const max = Math.max(...allPoints);
  const range = max - min < 1 ? 1 : max - min;

  // Every series spans the whole day, so a slot's x depends on its
  // index and the series length only, whatever is null.
  const xFor = (i, len) => padX + i * (innerW / Math.max(1, len - 1));
  const yFor = (v) => padY + innerH - ((v - min) / range) * innerH;

  // A gap (null) breaks the line; the next number starts a new segment.
  function pathFor(series) {
    let d = "";
    let open = false;
    series.forEach((v, i) => {
      if (!isNum(v)) { open = false; return; }
      d += `${open ? " L" : (d ? " M" : "M")} ${xFor(i, series.length).toFixed(2)} ${yFor(v).toFixed(2)}`;
      open = true;
    });
    return d;
  }

  const todayPath = pathFor(todaySeries);
  const yesterdayPath = yesterdaySeries.filter(isNum).length >= 2 ? pathFor(yesterdaySeries) : "";

  let lastIdx = -1;
  todaySeries.forEach((v, i) => { if (isNum(v)) lastIdx = i; });
  const firstIdx = todaySeries.findIndex(isNum);
  const lastX = xFor(lastIdx, todaySeries.length);
  const firstX = xFor(firstIdx, todaySeries.length);
  const todayFillPath = `${todayPath} L ${lastX.toFixed(2)} ${(padY + innerH).toFixed(2)} L ${firstX.toFixed(2)} ${(padY + innerH).toFixed(2)} Z`;

  // Legacy full-day curves have no current-time bin.
  const nowPip = showNow ? `
      <circle cx="${lastX.toFixed(2)}" cy="${yFor(todaySeries[lastIdx]).toFixed(2)}" r="3.5"
              fill="${accent}" stroke="var(--surface)" stroke-width="1.5"/>` : "";

  return `
    <svg viewBox="0 0 ${w} ${h}" preserveAspectRatio="none"
         width="100%" height="100%" aria-hidden="true">
      ${yesterdayPath ? `
        <path d="${yesterdayPath}" fill="none"
              stroke="var(--text-muted)" stroke-width="1.5"
              stroke-dasharray="3 3" opacity="0.55"/>` : ""}
      <path d="${todayFillPath}" fill="${accent}" opacity="0.16"/>
      <path d="${todayPath}" fill="none" stroke="${accent}"
            stroke-width="2.4" stroke-linejoin="round" stroke-linecap="round"/>
      ${nowPip}
    </svg>`;
}

// Phase-of-day glyph for the title bar, same vocabulary as the
// clock_world widget so the family stays consistent.
function sunGlyph(hour) {
  if (!Number.isFinite(hour)) return { icon: "ph-sun", color: "var(--accent-2)" };
  if (hour < 5) return { icon: "ph-moon", color: "var(--accent-5)" };
  if (hour < 7) return { icon: "ph-sun-horizon", color: "var(--accent-2)" };
  if (hour < 17) return { icon: "ph-sun", color: "var(--accent-2)" };
  if (hour < 20) return { icon: "ph-sun-horizon", color: "var(--accent-1)" };
  return { icon: "ph-moon-stars", color: "var(--accent-5)" };
}

// Decompose live power readings into Sankey flows. Sign conventions:
//   solar > 0          , production
//   grid  > 0 import,  < 0 export
//   battery > 0 charge, < 0 discharge
//
// Returns:
//   flows  : list of {from, to, flow} for the Sankey
//   labels : list of source/sink IDs that actually have a band, used
//            for showing per-rail watt totals beside the chart.
function decomposeFlows({ solar, grid, battery, house }) {
  const flows = [];

  // Energy INTO the house. Drawn first; sources contribute up to
  // the house number (rest spills to export/charge below).
  const houseDraw = Math.max(0, house);
  let remaining = houseDraw;
  const solarToHouse = Math.min(remaining, Math.max(0, solar));
  remaining -= solarToHouse;
  const batteryToHouse = battery < 0 ? Math.min(remaining, -battery) : 0;
  remaining -= batteryToHouse;
  const gridToHouse = grid > 0 ? Math.min(remaining, grid) : 0;
  remaining -= gridToHouse;
  if (solarToHouse > 0)
    flows.push({ from: "Solar", to: "House", flow: solarToHouse });
  if (batteryToHouse > 0)
    flows.push({ from: "Battery", to: "House", flow: batteryToHouse });
  if (gridToHouse > 0)
    flows.push({ from: "Grid", to: "House", flow: gridToHouse });

  // Surplus solar → battery charge + grid export.
  const solarSurplus = Math.max(0, solar - solarToHouse);
  let surplusLeft = solarSurplus;
  const batteryCharge = battery > 0 ? Math.min(surplusLeft, battery) : 0;
  surplusLeft -= batteryCharge;
  const gridExport = grid < 0 ? Math.min(surplusLeft, -grid) : 0;
  if (batteryCharge > 0)
    flows.push({ from: "Solar", to: "Charge", flow: batteryCharge });
  if (gridExport > 0)
    flows.push({ from: "Solar", to: "Export", flow: gridExport });

  return flows;
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_energy">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(t("energy", "Energy"))}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  // server.py fills "Home" in when the place label option is blank, so
  // the stock label is the one case that goes through t(); anything else
  // was typed by the user and stays as-is.
  const rawPlace = data.place || data.label || "";
  const place = rawPlace === "Home" ? t("home", "Home") : (rawPlace || t("energy", "Energy"));

  // Sankey rail ids stay English (they key the colour + icon tables and
  // the flow triples); this map is only what gets painted for each rail.
  const RAIL_LABELS = {
    Solar: t("solar", "Solar"),
    Battery: t("battery", "Battery"),
    Grid: t("grid", "Grid"),
    House: t("house", "House"),
    Charge: t("charge", "Charge"),
    Export: t("export", "Export"),
  };
  const options = ctx?.cell?.options ?? {};
  const frag = ctx?.fragment || "full";
  const bento = frag === "full" && ctx?.cell?.style === "bento";
  const solarFirst = frag === "full" && options.solar_first === true;
  const flow = data.flow || "mixed";
  const sunPhase = sunGlyph(data.hour);

  const values = {
    solar: Number.isFinite(data.solar_w) ? data.solar_w : 0,
    grid: Number.isFinite(data.grid_w) ? data.grid_w : 0,
    battery: Number.isFinite(data.battery_w) ? data.battery_w : 0,
    house: Number.isFinite(data.house_w) ? data.house_w : 0,
  };
  const soc = data.battery_soc;

  const flows = decomposeFlows(values);
  const accent = solarFirst || bento ? "var(--text-primary)"
              : flow === "solar" ? "var(--accent-2)"
              : flow === "grid" ? "var(--accent-5)"
              : flow === "battery" ? "var(--accent-3)"
              : "var(--accent-4)";
  const compSparkline = comparisonSparklineSvg({
    today: data.sparkline_today || data.sparkline || [],
    showNow: Array.isArray(data.sparkline_today),
    yesterday: data.sparkline_yesterday || [],
    accent,
  });

  // Per-rail labels, what watts are flowing through each named rail.
  // Used for the chip strip beside the chart.
  const railTotals = (() => {
    const sum = {};
    for (const f of flows) {
      sum[f.from] = (sum[f.from] || 0) + f.flow;
      sum[f.to] = (sum[f.to] || 0) + f.flow;
    }
    return sum;
  })();

  const layout = `
    .energy-chips {
      display: flex;
      gap: var(--space-2);
      flex-wrap: wrap;
      align-items: center;
    }
    .energy-soc, .energy-today-chip, .energy-yesterday-chip {
      display: inline-flex;
      align-items: center;
      gap: var(--space-1);
      padding: 1px var(--space-2);
      border-radius: 999px;
      font-weight: var(--fw-bold);
      font-variant-numeric: tabular-nums;
      font-size: var(--fs-caption);
    }
    .energy-soc {
      background: color-mix(in oklab, var(--accent-3) 12%, var(--surface));
      color: var(--accent-3);
    }
    .energy-today-chip {
      background: color-mix(in oklab, var(--accent-2) 12%, var(--surface));
      color: var(--accent-2);
    }
    .energy-yesterday-chip {
      background: color-mix(in oklab, var(--text-muted) 10%, var(--surface));
      color: var(--text-secondary);
    }
    /* Sankey container, taller still so the 120px nodePadding has
       room to push the three sink rails apart while still leaving
       the bands a sensible thickness. clamp(11em, 38cqh, 20em) gives
       a tall channel that scales with cell size. */
    .energy-sankey {
      position: relative;
      flex: 0 0 auto;
      width: 100%;
      height: clamp(11em, 38cqh, 20em);
    }
    .energy-sankey canvas {
      width: 100% !important;
      height: 100% !important;
    }
    .energy-rail-legend {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(120px, 1fr));
      gap: var(--space-2);
      font-size: var(--fs-caption);
    }
    .energy-rail-key {
      display: flex;
      flex-direction: column;
      gap: 1px;
      padding: var(--space-1) var(--space-2);
      border-radius: var(--radius-1);
      background: color-mix(in oklab, var(--text-primary) 3%, transparent);
    }
    .energy-rail-key-name {
      font-weight: var(--fw-black);
      letter-spacing: var(--ls-label);
      text-transform: uppercase;
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }
    .energy-rail-key-value {
      font-weight: var(--fw-bold);
      font-variant-numeric: tabular-nums;
      color: var(--text-secondary);
    }
    .energy-spark-wrap {
      flex: 0 0 auto;
      height: 5em;
      width: 100%;
      display: flex;
    }
    .energy-spark-legend {
      display: flex;
      gap: var(--space-3);
      font-size: var(--fs-caption);
      color: var(--text-muted);
      font-weight: var(--fw-bold);
      letter-spacing: var(--ls-label);
      text-transform: uppercase;
    }
    .energy-spark-key {
      display: inline-flex;
      align-items: center;
      gap: 4px;
    }
    .energy-spark-key .key-line {
      display: inline-block;
      width: 14px;
      height: 3px;
      border-radius: 2px;
    }
    .energy-spark-key.is-ghost .key-line {
      background: transparent;
      border-radius: 0;
      width: 12px;
      height: 0;
      border-top: 2px dashed var(--text-muted);
      opacity: 0.7;
    }
    @container (max-width: 320px) {
      .energy-spark-legend, .energy-rail-legend { display: none; }
      .energy-sankey { height: 7em; }
    }
  `;

  const readoutLayout = `
    .w.energy-solar { gap: var(--space-2); }
    .energy-solar .w-title-meta,
    .energy-readout .energy-spark-legend,
    .energy-readout .energy-chips > span { color: var(--text-primary); }
    .energy-readout {
      gap: var(--space-2);
      justify-content: space-evenly;
      font-variant-numeric: tabular-nums;
    }
    .energy-power {
      display: grid;
      grid-template-columns: 1.1fr 1fr;
      align-items: center;
      gap: var(--space-2);
    }
    .energy-power .stat-value {
      font-size: min(var(--fs-display), 10cqw);
      white-space: nowrap;
    }
    .energy-loads {
      display: grid;
      gap: var(--space-1);
      line-height: var(--lh-snug);
    }
    .energy-loads strong { font-weight: var(--fw-bold); white-space: nowrap; }
    .energy-loads i { font-size: var(--icon-sm); }
    .energy-readout .energy-chips > span { background: var(--surface-sunken); }
    .energy-readout .energy-spark-legend {
      display: flex;
      text-transform: var(--label-transform, uppercase);
    }
    .energy-readout .energy-spark-wrap {
      flex: 1 1 0;
      min-height: 1.5em;
      max-height: 36cqh;
    }
    .energy-readout .is-ghost .key-line { opacity: 1; border-color: var(--text-secondary); }
    .energy-readout path[stroke] { vector-effect: non-scaling-stroke; stroke-width: var(--stroke-2); }
    .energy-readout path[stroke-dasharray] {
      opacity: 1;
      stroke: var(--text-secondary);
      stroke-width: var(--stroke-1);
      stroke-dasharray: 6 4;
    }
    @container (max-height: 420px) {
      .w.energy-solar { padding: var(--space-3); gap: var(--space-1); }
      .energy-readout { gap: var(--space-1); }
      .energy-readout .energy-chips { gap: var(--space-1); }
      .energy-loads { font-size: var(--fs-label); }
    }
    @container (max-width: 360px) and (min-height: 360px) {
      .energy-power { grid-template-columns: 1fr; }
      .energy-power .stat-value { font-size: min(var(--fs-display), 16cqw); }
    }
  `;

  const bentoLayout = `
    .energy-head, .energy-power, .energy-rail-legend, .energy-loads {
      display: flex;
      gap: var(--bento-gap);
      min-height: 0;
    }
    .energy-head { align-items: center; flex: none; flex-wrap: wrap; }
    .energy-head .w-title { flex: 1 1 auto; min-width: 0; max-width: 100%; }
    .energy-head .energy-chips { gap: var(--bento-gap); }
    .energy-head .energy-chips > span {
      color: var(--text-primary);
      font-size: 1em;
      background: var(--surface);
      padding: 0;
    }
    .energy-soc i { color: var(--accent-3); }
    .energy-today-chip i { color: var(--accent-2); }
    .energy-power { flex: 1 1 0; }
    .energy-power .feature {
      flex: 0 0 44%;
      container-type: size;
      display: flex;
      flex-direction: column;
      justify-content: space-between;
      padding: var(--bento-inset);
      background: var(--text-primary);
      color: var(--surface);
      font-weight: var(--fw-bold);
    }
    .feature .stat-caption { color: inherit; font-size: min(13cqw, 28cqh); }
    .feature .stat-value {
      color: inherit;
      font-size: min(26cqw, 52cqh);
      letter-spacing: -0.045em;
      line-height: 1;
      white-space: nowrap;
    }
    .energy-power .energy-sankey {
      flex: 1 1 0;
      min-width: 0;
      height: 100%;
    }
    .energy-spark-key:only-child .key-line { display: none; }
    .energy-loads { flex: 1 1 0; flex-direction: column; justify-content: space-evenly; }
    .energy-loads strong { font-size: 1.45em; white-space: nowrap; }
    .energy-rail-legend { flex: none; font-size: 1em; }
    .energy-rail-legend .energy-rail-key {
      flex: 1 1 0;
      border-radius: var(--bento-radius);
      padding: var(--bento-gap);
      background: var(--surface-sunken);
    }
    .energy-rail-key .energy-rail-key-name { text-transform: none; }
    .energy-rail-key .energy-rail-key-name span { color: var(--text-primary); }
    .energy-rail-key .energy-rail-key-value { font-size: 1.5em; color: var(--text-primary); }
    .energy-spark-legend {
      display: flex;
      text-transform: none;
      font-size: 1em;
      color: var(--text-primary);
    }
    .energy-spark-wrap { height: 18%; }
    .energy-spark-wrap path[opacity]:not([stroke]) { display: none; }
    .energy-spark-wrap path[stroke-dasharray] { opacity: 1; stroke: var(--text-secondary); }
    @container bento (max-width: 290px) {
      .energy-head, .energy-rail-legend, .energy-loads, .energy-spark-legend { font-size: 10px; }
      .energy-head .energy-chips i, .energy-rail-key-name i { display: none; }
      .energy-power .feature { flex-basis: 38%; padding: 3px; justify-content: space-evenly; }
      .feature .stat-caption { font-size: 10px; }
      .energy-rail-key .energy-rail-key-value, .energy-loads strong { font-size: 1.15em; }
      .energy-spark-wrap { height: 13%; }
    }
  `;

  const chips = [];
  const showYesterday = options.show_solar_yesterday === true;
  if (soc != null) {
    chips.push(`<span class="energy-soc"><i class="ph-bold ph-battery-charging"></i>${Math.round(Number(soc))}%</span>`);
  }
  if (data.solar_today_kwh != null) {
    chips.push(`<span class="energy-today-chip"><i class="ph-bold ph-sun"></i>${escapeHtml(t("kwh_today", "{n} kWh today").replace("{n}", Number(data.solar_today_kwh).toFixed(1)))}</span>`);
  }
  if (showYesterday && data.solar_yesterday_kwh != null) {
    chips.push(`<span class="energy-yesterday-chip"><i class="ph-bold ph-sun"></i>${escapeHtml(t("kwh_yesterday", "{n} kWh yesterday").replace("{n}", Number(data.solar_yesterday_kwh).toFixed(1)))}</span>`);
  }

  // Build the per-rail legend below the Sankey so users can read the
  // exact watts even when a small band is hard to compare visually.
  const RAIL_META = {
    Solar:   { icon: "ph-sun",                color: "var(--accent-2)" },
    Battery: { icon: "ph-battery-charging",   color: "var(--accent-3)" },
    Grid:    { icon: "ph-lightning",          color: "var(--accent-5)" },
    House:   { icon: "ph-house",              color: "var(--text-primary)" },
    Charge:  { icon: "ph-battery-plus",       color: "var(--accent-3)" },
    Export:  { icon: "ph-arrow-up-right",     color: "var(--accent-5)" },
  };
  const railOrder = ["Solar", "Battery", "Grid", "House", "Charge", "Export"];
  // The diagram reports allocated watts. Pull the leading source out
  // of its legend, retaining the same total even with partial sensors.
  const lead = bento && !solarFirst ? flows[0]?.from : null;
  const railLegend = railOrder
    .filter((k) => railTotals[k] > 0 && k !== lead)
    .map((k) => {
      const meta = RAIL_META[k];
      const label = escapeHtml(RAIL_LABELS[k] || k);
      return `
        <div class="energy-rail-key" style="border-left:3px solid ${meta.color}">
          <span class="energy-rail-key-name" style="color:${meta.color}"><i class="ph-bold ${meta.icon}"></i>${bento ? `<span>${label}</span>` : label}</span>
          <span class="energy-rail-key-value">${escapeHtml(fmtW(railTotals[k]))}</span>
        </div>`;
    }).join("");

  const hasYesterday = Array.isArray(data.sparkline_yesterday)
    && data.sparkline_yesterday.filter(Number.isFinite).length >= 2;
  const sparkBlock = compSparkline ? `
    <div class="energy-spark-legend">
      <span class="energy-spark-key"><span class="key-line" style="background:${accent}"></span>${escapeHtml(t("today", "Today"))}</span>
      ${(!solarFirst && !bento) || hasYesterday ? `<span class="energy-spark-key is-ghost"><span class="key-line"></span>${escapeHtml(t("yesterday", "Yesterday"))}</span>` : ""}
    </div>
    <div class="energy-spark-wrap">${compSparkline}</div>` : "";

  // Fragments (issue #60): the Panels canvas can place just one part of the
  // widget. ``ctx.fragment`` selects which; "full" (default) is the whole
  // card. sankey / trend / stats each fill their own box. The sankey init
  // below is guarded on the canvas being present, so trend / stats skip it.
  const heading = `
      <div class="w-title">
        <i class="ph-bold ${sunPhase.icon}" style="color:${sunPhase.color}"></i>
        <h3>${escapeHtml(place)}</h3>
        <span class="w-title-meta">${escapeHtml(data.time || "")}</span>
      </div>`;
  const head = bento ? `<div class="energy-head">${heading}
    ${chips.length ? `<div class="energy-chips">${chips.join("")}</div>` : ""}
  </div>` : heading;
  const feature = (rail, value) => `
    <div class="tile feature">
      <span class="stat-caption"><i class="ph-bold ${RAIL_META[rail].icon}"></i> ${escapeHtml(RAIL_LABELS[rail])}</span>
      <div class="stat-value">${escapeHtml(value)}</div>
    </div>`;
  let inner;
  if (frag === "sankey") {
    inner = `<div class="w-body"><div class="energy-sankey" style="flex:1 1 auto;height:100%"><canvas></canvas></div></div>`;
  } else if (frag === "trend") {
    inner = `<div class="w-body">${sparkBlock || `<p class="u-muted">${escapeHtml(t("no_history", "No history."))}</p>`}</div>`;
  } else if (frag === "stats") {
    inner = `<div class="w-body" style="justify-content:center;align-items:center">${
      chips.length ? `<div class="energy-chips">${chips.join("")}</div>` : `<p class="u-muted">${escapeHtml(t("no_stats", "No stats."))}</p>`
    }</div>`;
  } else if (solarFirst) {
    // Read the sensors directly. A rail total is only the portion of a
    // reading that could be allocated to the other configured sensors.
    const reading = (role) => {
      const watts = data[`${role}_w`];
      if (data.missing_power?.includes(role) || !Number.isFinite(watts)) return "–";
      return fmtW(role === "grid" || role === "battery" ? Math.abs(watts) : watts);
    };
    const rows = [
      ["house", "House", "ph-house"],
      values.battery > 0
        ? ["battery", "Charge", "ph-battery-plus"]
        : ["battery", "Battery", values.battery < 0 ? "ph-arrow-down-left" : "ph-minus"],
      values.grid < 0
        ? ["grid", "Export", "ph-arrow-up-right"]
        : ["grid", "Grid", values.grid > 0 ? "ph-arrow-down-left" : "ph-lightning"],
    ].map(([role, rail, icon]) => `
      <div class="u-spread">
        <span><i class="ph-bold ${icon}"></i> ${escapeHtml(RAIL_LABELS[rail])}</span>
        <strong>${reading(role)}</strong>
      </div>`).join("");
    inner = bento ? `${head}
      <div class="energy-power">
        ${feature("Solar", reading("solar"))}
        <div class="energy-loads">${rows}</div>
      </div>
      ${sparkBlock}` : `${heading}
      <div class="w-body status-body energy-readout">
        <div class="energy-power">
          <div class="lockup">
            <span class="stat-caption">${escapeHtml(RAIL_LABELS.Solar)}</span>
            <div class="stat-value">${reading("solar")}</div>
          </div>
          <div class="energy-loads">${rows}</div>
        </div>
        ${chips.length ? `<div class="energy-chips">${chips.join("")}</div>` : ""}
        ${sparkBlock}
      </div>`;
  } else if (bento) {
    inner = `${head}
      <div class="energy-power">
        ${lead ? feature(lead, fmtW(railTotals[lead])) : ""}
        <div class="energy-sankey"><canvas></canvas></div>
      </div>
      ${railLegend ? `<div class="energy-rail-legend">${railLegend}</div>` : ""}
      ${sparkBlock}`;
  } else {
    inner = `${heading}
      <div class="w-body" style="gap:var(--space-2)">
        ${chips.length ? `<div class="energy-chips">${chips.join("")}</div>` : ""}
        <div class="energy-sankey"><canvas></canvas></div>
        ${railLegend ? `<div class="energy-rail-legend">${railLegend}</div>` : ""}
        ${sparkBlock}
      </div>`;
  }

  shadow.innerHTML = `
    ${css}
    <style>${layout}
      ${bento ? bentoLayout : solarFirst ? readoutLayout : ""}
      ${frag === "trend" ? ".energy-spark-wrap{height:100%;flex:1 1 auto}" : ""}
    </style>
    <div class="w${bento ? " bento" : solarFirst ? " energy-solar" : ""}" data-widget="ha_energy">${inner}</div>`;

  const sankeyCanvas = shadow.querySelector(".energy-sankey canvas");
  const tok = tokens(shadow.host);

  // Map rail names → resolved hex/rgb colours for the chart. Chart.js
  // can't read CSS vars from the canvas, so we resolve via the token
  // probe.
  const colors = {
    Solar: tok.accent2,
    Battery: tok.accent3,
    Grid: tok.accent5,
    House: tok.textSecondary,
    Charge: tok.accent3,
    Export: tok.accent5,
  };

  if (!sankeyCanvas) {
    // trend / stats fragments have no chart, nothing to paint.
  } else if (flows.length > 0) {
    // Generous nodePadding pushes the sibling sink rails (House /
    // Charge / Export) apart so the gaps between ribbons become the
    // visual story. The library carves `canvas_height - nodePadding
    // * (nodes - 1)` out for the bands themselves; with 120px pad
    // and a ~280px canvas the three right-side ribbons share ~40px
    // of band height between them, sitting in airy negative space.
    // The chart places end-aligned sink labels a fixed 4px from the
    // rail. Add a half-em of breathing room as the type scales up.
    const labels = { ...RAIL_LABELS };
    if (bento) {
      for (const key of ["House", "Charge", "Export"]) labels[key] += "\u2002";
      // An empty string would fall back to the raw node key.
      if (lead) labels[lead] = " ";
    }
    sankey(sankeyCanvas, {
      tokens: tok,
      flows,
      colors,
      labels,
      colorMode: bento ? "to" : "gradient",
      nodePadding: bento ? Math.round(sankeyCanvas.offsetHeight * 0.08) : 120,
      labelSize: bento ? Math.min(30, Math.max(10, sankeyCanvas.offsetWidth / 20)) : 12,
    });
  } else {
    // No active flows, paint a muted message in the chart area
    // so the cell doesn't look broken.
    const ctx2d = sankeyCanvas.getContext("2d");
    sankeyCanvas.width = sankeyCanvas.offsetWidth;
    sankeyCanvas.height = sankeyCanvas.offsetHeight;
    ctx2d.fillStyle = tok.textMuted;
    ctx2d.font = `700 14px ${tok.fontFamily}`;
    ctx2d.textAlign = "center";
    ctx2d.textBaseline = "middle";
    ctx2d.fillText(t("no_flow", "NO FLOW"), sankeyCanvas.width / 2, sankeyCanvas.height / 2);
  }
}
