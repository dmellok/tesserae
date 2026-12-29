import { withPluralForms } from "../../static/widget-i18n.js";

// tesserae_status: dashboard status strip renderer.
//
// Implements the converged design spec (design_handoff_status_widget/
// README.md, round 5): left identity (leading icon + dashboard name)
// paired with a right-hand row of ambient stat chips. Two placements
// (bar / block), three chip modes (icon-text / icon-only / text-only).
//
// Auto-contrast: the widget owns its own colour scheme, driven by the
// freeform ``panelBg`` option. Foreground (text, icons, rules) flips
// between ink (#1B1A16) and paper (#FCFBF7) based on background
// luminance; the update accent flips between two reds. This keeps the
// strip legible on any picked colour without a light/dark toggle.
//
// E-ink safe: no gradients, no CSS transitions, all rules >= 2 px
// (outer 3 px, inner + badge ring 2 px). Update signal is a positional
// badge dot on the icon or explicit accent-red text, never hue alone.
//
// Update chips (app version, panel firmware) render only when an
// update is pending. The app-version chip's update indicator fires
// after a fetch against api.tesserae.ink/version/latest (opt-in via
// ``check_for_updates``); firmware chip counts come from the app-
// level firmware_check cache (opt-in in Settings -> System).

const INK = "#1B1A16";
const PAPER = "#FCFBF7";
const RED_LIGHT_BG = "#C24F2C";
const RED_DARK_BG = "#E0663F";
const LUM_THRESHOLD = 0.42;
// Bar heights on offer (``bar_height``). app/page_routes.py sizes the
// auto-managed status bar cell from the same table; keep the two in step.
const BAR_HEIGHTS = { normal: 48, compact: 36, slim: 24 };
// Widths of the vertical bar (``bar_width``), the same table as
// STATUS_BAR_WIDTHS in app/page_routes.py.
const BAR_WIDTHS = { normal: 72, compact: 56, slim: 40 };

export default function render(shadow, ctx) {
  const t = withPluralForms(ctx?.t, ctx?.locale || "en");
  const locale = ctx?.locale || "en";
  const data = (ctx && ctx.data) || {};
  // t / locale ride on state so the update-check repaint (applyUpdateResult)
  // paints with the same strings as the first pass.
  const state = {
    bento: ctx?.cell?.style === "bento",
    latestVersion: null,
    latestUrl: null,
    updateAvailable: false,
    t,
    locale,
  };
  paint(shadow, data, state);
  wireClock(shadow, data, state);
  wireUpdateCheck(shadow, data, state);
}

function paint(shadow, data, state) {
  const customBg = normaliseHex(data.panelBg);
  const bg = customBg || INK;
  const isLight = luminance(bg) > LUM_THRESHOLD;
  const fg = isLight ? INK : PAPER;
  const red = isLight ? RED_LIGHT_BG : RED_DARK_BG;
  const mode = data.mode === "block" ? "block" : "bar";
  const chipMode = normaliseChipMode(data.chipMode);
  const barHeight = barHeightPx(data.bar_height);
  // #639: the bar as a column down one side, and the bar drawn over the
  // dashboard. Both belong to the thin bar; a block is a cell like any other.
  const vertical = mode === "bar" && String(data.orientation || "").toLowerCase() === "vertical";
  const side = String(data.bar_side || "").toLowerCase() === "right" ? "right" : "left";
  const overlay = mode === "bar" && data.overlay === true;
  const look = {
    barHeight,
    barWidth: barWidthPx(data.bar_width),
    vertical,
    side,
    overlay,
  };
  const chips = buildChips(data, state);
  const identity = identityHtml(data, chipMode, state.t);
  // The <link> pulls Phosphor bold (font-face + .ph-bold rules) into
  // the shadow root; class selectors don't pierce the shadow boundary
  // so without it every <i class="ph-bold ph-..."> would render as a
  // bare square. Matches the pattern the weather widgets use.
  shadow.innerHTML = `
    <link rel="stylesheet" href="/static/style/spectra-widgets.css">
    ${styles(bg, fg, red, look)}
    <div class="frame${state.bento ? " bento" : ""}" data-mode="${mode}" data-chipmode="${chipMode}"
         ${state.bento && customBg ? `style="--identity-bg:${bg};--identity-ink:${fg}"` : ""}
         data-orient="${vertical ? "vertical" : "horizontal"}"${vertical ? ` data-side="${side}"` : ""}${overlay ? " data-overlay" : ""}>
      ${identity}
      ${identity ? `<span class="rule" aria-hidden="true"></span>` : ""}
      <div class="chips" role="list">
        ${chips.map((c) => chipHtml(c, chipMode)).join("")}
      </div>
    </div>
  `;
  if (vertical) watchColumn(shadow, state);
}

function barWidthPx(value) {
  return BAR_WIDTHS[String(value || "normal").toLowerCase()] || BAR_WIDTHS.normal;
}

// A column has two ways to run out of room that a row does not: a value
// wider than the column, and more chips than the panel is tall. Neither
// is left half-drawn. A value that does not fit is dropped and its icon
// stands alone (the Wi-Fi and battery icons carry their level); when the
// stack is too tall the rotated title goes first, then the dashboard's
// icon, then chips from the end, so the first ones (time, temperature,
// battery) are the ones that stay. The chips are what the bar is for.
// Measured, not guessed: the widths depend on the font and the locale.
function fitColumn(shadow) {
  if (!shadow || typeof shadow.querySelector !== "function") return;
  const frame = shadow.querySelector('.frame[data-orient="vertical"]');
  if (!frame || typeof frame.querySelectorAll !== "function") return;
  const chips = frame.querySelector(".chips");
  if (!chips) return;
  const stacks = Array.from(
    frame.querySelectorAll(".chip:not(.environment-chip), .environment-metric"),
  );
  const groups = Array.from(frame.querySelectorAll(".environment-chip"));
  frame.removeAttribute("data-untitled");
  frame.removeAttribute("data-anonymous");
  for (const el of [...stacks, ...groups]) {
    el.removeAttribute("data-textless");
    el.removeAttribute("data-dropped");
  }
  for (const el of stacks) {
    const value = el.querySelector(".chip-value");
    if (!value || !el.querySelector("i")) continue;
    if (value.scrollWidth > value.clientWidth + 1) el.setAttribute("data-textless", "");
  }
  const tooTall = () => chips.scrollHeight > chips.clientHeight + 1;
  if (tooTall()) frame.setAttribute("data-untitled", "");
  if (tooTall()) frame.setAttribute("data-anonymous", "");
  for (let i = stacks.length - 1; i > 0 && tooTall(); i--) {
    stacks[i].setAttribute("data-dropped", "");
  }
  for (const group of groups) {
    if (!group.querySelector(".environment-metric:not([data-dropped])")) {
      group.setAttribute("data-dropped", "");
    }
  }
}

// Fit now, and again whenever the answer can change: the icon font or the
// text font arriving, or the cell being resized under the widget (the
// editor drags a line without re-rendering).
function watchColumn(shadow, state) {
  const fit = () => fitColumn(shadow);
  fit();
  if (state.columnObserver) state.columnObserver.disconnect();
  state.columnObserver = null;
  if (typeof shadow.querySelector !== "function") return;
  const frame = shadow.querySelector(".frame");
  const sheet = shadow.querySelector("link");
  if (sheet && typeof sheet.addEventListener === "function") sheet.addEventListener("load", fit);
  if (typeof document === "object" && document.fonts && document.fonts.ready) {
    document.fonts.ready.then(fit).catch(() => {});
  }
  if (frame && typeof ResizeObserver === "function") {
    state.columnObserver = new ResizeObserver(fit);
    state.columnObserver.observe(frame);
  }
}

function normaliseChipMode(value) {
  const v = String(value || "icon-text").toLowerCase();
  return v === "icon-only" || v === "text-only" ? v : "icon-text";
}

function barHeightPx(value) {
  return BAR_HEIGHTS[String(value || "normal").toLowerCase()] || BAR_HEIGHTS.normal;
}

// The identity follows the Style like every chip does: Icon only draws the
// icon without the title, Text only the title without the icon (#638).
// ``show_identity`` off drops both, leaving the bar to the chips (#639).
// Returns "" when nothing is left to draw, so no empty box holds a gap.
function identityHtml(data, chipMode, t) {
  if (data.show_identity === false) return "";
  const name = String(data.dashboardName || data.page_name || t("dashboard", "Dashboard")).trim();
  const iconEnabled = data.leadingIcon !== false && chipMode !== "text-only";
  const nameEnabled = chipMode !== "icon-only";
  if (!iconEnabled && !nameEnabled) return "";
  // Inherit the dashboard's page-level icon (Settings → dashboard icon
  // picker) when available. ``page_icon`` arrives without the ``ph-``
  // prefix (the page-store strips it on write), so prepend it back
  // when composing the class. Fall back to the neutral ``squares-four``
  // when the page has no icon override.
  const pageIconSlug = String(data.page_icon || "").trim();
  const iconClass = pageIconSlug ? `ph-${pageIconSlug}` : "ph-squares-four";
  const iconHtml = iconEnabled
    ? `<i class="ph-bold ${iconClass} leading-icon" aria-hidden="true"></i>`
    : "";
  const nameHtml = nameEnabled ? `<span class="name">${escapeHtml(name)}</span>` : "";
  // Without the title drawn, the icon alone still names the dashboard.
  const label = nameEnabled ? "" : ` role="img" aria-label="${escapeHtml(name)}"`;
  return `
    <div class="identity"${label}>
      ${iconHtml}
      ${nameHtml}
    </div>
  `;
}

// server.py sends the Wi-Fi strength as an English word; the lowercase
// form is the stable id, the word itself is the t() fallback. Anything
// else passes through untouched.
function wifiLabelText(label, t) {
  switch (String(label).toLowerCase()) {
    case "excellent":
      return t("wifi_excellent", "Excellent");
    case "good":
      return t("wifi_good", "Good");
    case "fair":
      return t("wifi_fair", "Fair");
    case "weak":
      return t("wifi_weak", "Weak");
    default:
      return String(label);
  }
}

function buildChips(data, state) {
  const t = state.t || ((key, fallback) => fallback ?? key);
  const chips = [];
  // Always-on ambient stats (in order): time, environment, battery,
  // wifi, broker. Temperature and humidity share one compact cluster
  // so a sensor-equipped panel does not consume two full chip gaps.
  if (data.show_time) {
    chips.push({
      key: "time",
      icon: "ph-clock",
      value: formatTime(new Date(), data.time_format || "24h", state.locale),
      live: "time",
    });
  }
  const environment = environmentMetrics(data, t);
  if (environment.length > 0) {
    chips.push({
      key: "environment",
      metrics: environment,
    });
  }
  if (data.show_battery && Number.isFinite(data.battery_pct)) {
    const pct = Math.max(0, Math.min(100, Math.round(data.battery_pct)));
    chips.push({
      key: "battery",
      icon: batteryIcon(pct),
      value: `${pct}%`,
    });
  }
  if (data.show_wifi && data.wifi_label) {
    chips.push({
      key: "wifi",
      icon: wifiIcon(data.wifi_label),
      value: wifiLabelText(data.wifi_label, t),
    });
  }
  if (data.show_broker && data.broker_available) {
    chips.push({
      key: "broker",
      icon: "ph-plugs-connected",
      value: String(data.broker_label || "HA").trim(),
    });
  }
  // Update chips: rendered ONLY when an update is available. Both chips
  // lead with what's new (server version / "Firmware") and carry a
  // ph-download-simple icon + badge dot so the reader gets one
  // consistent "there is a download to install" signal across the two.
  if (data.check_for_updates && data.version && state.updateAvailable && state.latestVersion) {
    chips.push({
      key: "version",
      icon: "ph-download-simple",
      value: `v${String(state.latestVersion).replace(/^v/, "")}`,
      updateSub: t("available", "available"),
      isUpdate: true,
    });
  }
  if (data.show_firmware_updates && Number.isFinite(data.firmware_updates) && data.firmware_updates > 0) {
    const n = data.firmware_updates;
    chips.push({
      key: "firmware",
      icon: "ph-download-simple",
      value: t("firmware", "Firmware"),
      updateSub: `${n} ${t("available", "available")}`,
      isUpdate: true,
    });
  }
  return chips;
}

function environmentMetrics(data, t) {
  const metrics = [];
  const imperial = String(data.units || "metric").toLowerCase() === "imperial";
  if (data.show_temperature && Number.isFinite(data.temperature_c)) {
    const temperature = imperial
      ? (data.temperature_c * 9) / 5 + 32
      : data.temperature_c;
    const unit = imperial ? "F" : "C";
    metrics.push({
      key: "temperature",
      icon: "ph-thermometer-simple",
      value: `${Math.round(temperature)}°${unit}`,
      label: `${t("temperature", "Temperature")} ${Math.round(temperature)} ${t("degrees", "degrees", Math.round(temperature))} ${unit}`,
    });
  }
  if (data.show_humidity && Number.isFinite(data.humidity_pct)) {
    const humidity = Math.max(0, Math.min(100, Math.round(data.humidity_pct)));
    metrics.push({
      key: "humidity",
      icon: "ph-drop",
      value: `${humidity}%`,
      textOnlyValue: `${humidity}% ${t("rh", "RH")}`,
      label: `${t("humidity", "Humidity")} ${humidity} ${t("percent", "percent")}`,
    });
  }
  return metrics;
}

function chipHtml(chip, chipMode) {
  if (Array.isArray(chip.metrics)) {
    return environmentChipHtml(chip, chipMode);
  }
  const showIcon = chipMode !== "text-only";
  const showText = chipMode !== "icon-only";
  const parts = [];
  if (showIcon) {
    const dot = chip.isUpdate ? `<span class="badge" aria-hidden="true"></span>` : "";
    parts.push(`
      <span class="chip-icon">
        <i class="ph-bold ${chip.icon}" aria-hidden="true"></i>
        ${dot}
      </span>
    `);
  }
  if (showText) {
    const sub = chip.isUpdate && chip.updateSub
      ? `<span class="chip-sub">${escapeHtml(chip.updateSub)}</span>`
      : "";
    parts.push(`
      <span class="chip-text">
        <span class="chip-value">${escapeHtml(chip.value)}</span>
        ${sub}
      </span>
    `);
  }
  const dataAttr = chip.isUpdate ? " data-update=\"true\"" : "";
  return `
    <span class="chip" role="listitem" data-kind="${chip.key}"${dataAttr}>
      ${parts.join("")}
    </span>
  `;
}

function environmentChipHtml(chip, chipMode) {
  const showIcon = chipMode !== "text-only";
  const showText = chipMode !== "icon-only";
  const metrics = chip.metrics || [];
  const label = metrics.map((metric) => metric.label).join(", ");
  const body = metrics.map((metric, index) => {
    const icon = showIcon
      ? `<i class="ph-bold ${metric.icon}" aria-hidden="true"></i>`
      : "";
    const value = showText
      ? `<span class="chip-value">${escapeHtml(
        chipMode === "text-only" && metric.textOnlyValue
          ? metric.textOnlyValue
          : metric.value,
      )}</span>`
      : "";
    const separator = chipMode === "text-only" && index > 0
      ? `<span class="environment-separator" aria-hidden="true">·</span>`
      : "";
    return `
      ${separator}
      <span class="environment-metric" data-metric="${metric.key}">
        ${icon}
        ${value}
      </span>
    `;
  }).join("");
  return `
    <span class="chip environment-chip" role="listitem" data-kind="${chip.key}"
          aria-label="${escapeHtml(label)}">
      ${body}
    </span>
  `;
}

function batteryIcon(pct) {
  if (pct <= 10) return "ph-battery-empty";
  if (pct <= 33) return "ph-battery-low";
  if (pct <= 66) return "ph-battery-medium";
  if (pct <= 90) return "ph-battery-high";
  return "ph-battery-full";
}

function wifiIcon(label) {
  switch (String(label).toLowerCase()) {
    case "excellent":
    case "strong":
      return "ph-wifi-high";
    case "good":
      return "ph-wifi-medium";
    case "fair":
      return "ph-wifi-low";
    default:
      return "ph-wifi-none";
  }
}

// The 12h / 24h choice is the user's; the digits, separator and day-period
// marker come from the locale's own data.
function formatTime(d, format, locale = "en") {
  const twelve = String(format).toLowerCase() === "12h";
  try {
    return new Intl.DateTimeFormat(locale, twelve
      ? { hour: "numeric", minute: "2-digit", hour12: true }
      : { hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).format(d);
  } catch {
    const h24 = d.getHours();
    const m = String(d.getMinutes()).padStart(2, "0");
    if (twelve) {
      const h12 = h24 % 12 === 0 ? 12 : h24 % 12;
      return `${h12}:${m}${h24 < 12 ? "am" : "pm"}`;
    }
    return `${String(h24).padStart(2, "0")}:${m}`;
  }
}

function wireClock(shadow, data, state) {
  if (typeof setInterval !== "function") return;
  const el = shadow.querySelector('[data-kind="time"] .chip-value');
  if (!el || !data.show_time) return;
  setInterval(() => {
    el.textContent = formatTime(new Date(), data.time_format || "24h", state.locale);
  }, 30 * 1000);
}

// One hour: matches other polling intervals in Tesserae and keeps the
// widget from hammering api.tesserae.ink on every push (composition
// re-render). Cached negative results (running-is-latest) are honoured
// too so we don't refetch when there is nothing new.
const UPDATE_CHECK_TTL_MS = 60 * 60 * 1000;
const UPDATE_CHECK_CACHE_PREFIX = "tesserae_status:vcheck:";

function updateCheckCacheKey(channel, current) {
  return `${UPDATE_CHECK_CACHE_PREFIX}${channel}:${current}`;
}

function readUpdateCheckCache(channel, current) {
  try {
    if (typeof localStorage !== "object" || localStorage === null) return null;
    const raw = localStorage.getItem(updateCheckCacheKey(channel, current));
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (!parsed || typeof parsed.ts !== "number") return null;
    if (Date.now() - parsed.ts > UPDATE_CHECK_TTL_MS) return null;
    return parsed;
  } catch {
    return null;
  }
}

function writeUpdateCheckCache(channel, current, latestVersion, latestUrl) {
  try {
    if (typeof localStorage !== "object" || localStorage === null) return;
    localStorage.setItem(
      updateCheckCacheKey(channel, current),
      JSON.stringify({ ts: Date.now(), latestVersion, latestUrl }),
    );
  } catch {
    // Quota exceeded / private-mode storage disabled; skip silently.
  }
}

// Best-effort semver compare on the leading numeric triplet. Returns
// > 0 when a > b, < 0 when a < b, 0 when equal. Pre-release / build
// suffixes ("-edge.123") are stripped so an edge build compares as
// its release triplet — an edge build of X.Y.Z is treated as equal
// to X.Y.Z rather than "behind" it.
function versionCompare(a, b) {
  const parts = (v) =>
    String(v || "")
      .replace(/^v/, "")
      .split(/[.\-+]/)
      .slice(0, 3)
      .map((n) => parseInt(n, 10) || 0);
  const aa = parts(a);
  const bb = parts(b);
  for (let i = 0; i < 3; i++) {
    const diff = (aa[i] || 0) - (bb[i] || 0);
    if (diff !== 0) return diff;
  }
  return 0;
}

function applyUpdateResult(shadow, data, state, latestVersion, latestUrl) {
  if (!latestVersion) return;
  const current = String(data.version).replace(/^v/, "");
  // Defensive: only surface the update chip when latest is STRICTLY
  // newer than the running build. Guards against api.tesserae.ink
  // reporting is_current: false when the caller is actually ahead of
  // the latest published release (edge / local builds, or a paused
  // release marker on the server side).
  if (versionCompare(latestVersion, current) <= 0) return;
  state.latestVersion = latestVersion;
  state.latestUrl = latestUrl || null;
  state.updateAvailable = true;
  paint(shadow, data, state);
  wireClock(shadow, data, state);
}

function wireUpdateCheck(shadow, data, state) {
  if (!data.check_for_updates || !data.version) return;
  const channel = "stable";
  const current = String(data.version).replace(/^v/, "");
  const cached = readUpdateCheckCache(channel, current);
  if (cached) {
    applyUpdateResult(shadow, data, state, cached.latestVersion, cached.latestUrl);
    return;
  }
  if (typeof fetch !== "function") return;
  const params = new URLSearchParams({ channel, current });
  if (data.install_scoped_id) params.set("install", data.install_scoped_id);
  const url = `https://api.tesserae.ink/version/latest?${params.toString()}`;
  const ctrl = typeof AbortController === "function" ? new AbortController() : null;
  const timeoutId = ctrl && typeof setTimeout === "function"
    ? setTimeout(() => ctrl.abort(), 5000)
    : null;
  fetch(url, ctrl ? { signal: ctrl.signal } : {})
    .then((r) => (r.ok ? r.json() : null))
    .then((body) => {
      if (timeoutId) clearTimeout(timeoutId);
      if (!body || !body.latest || !body.latest.version) return;
      const latestVersion = String(body.latest.version);
      const latestUrl = body.latest.url || null;
      writeUpdateCheckCache(channel, current, latestVersion, latestUrl);
      applyUpdateResult(shadow, data, state, latestVersion, latestUrl);
    })
    .catch(() => {
      if (timeoutId) clearTimeout(timeoutId);
    });
}

// -- utilities ---------------------------------------------------------

function normaliseHex(input) {
  const raw = String(input || "").trim();
  if (!raw) return null;
  const bare = raw.replace(/^#/, "");
  if (!/^([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(bare)) return null;
  if (bare.length === 3) {
    return `#${bare[0]}${bare[0]}${bare[1]}${bare[1]}${bare[2]}${bare[2]}`.toLowerCase();
  }
  return `#${bare.toLowerCase()}`;
}

function luminance(hex) {
  const h = hex.replace("#", "");
  const ch = (i) => parseInt(h.slice(i, i + 2), 16) / 255;
  const lin = (c) => (c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4));
  return 0.2126 * lin(ch(0)) + 0.7152 * lin(ch(2)) + 0.0722 * lin(ch(4));
}

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  }[c]));
}

// -- styles ------------------------------------------------------------
//
// Text and icons auto-size against the container's height (cqh units)
// so the strip stays legible whether it's a 48 px bar, a 120 px tall
// block, or the ~400 px cell the composer preview shows. The clamp()
// wrappers keep the extremes readable: never smaller than what a
// mid-DPR e-ink panel can legibly rasterise, never larger than the
// design values from the handoff.

function styles(bg, fg, red, look) {
  const { barHeight, barWidth, vertical, side, overlay } = look;
  // The rule under a short bar thins with it; never below the 2 px floor.
  const barRule = (vertical ? barWidth < 72 : barHeight < 48) ? 2 : 3;
  // The edge of a column that faces the dashboard: where its rule goes.
  const inner = side === "right" ? "left" : "right";
  const V = '.frame[data-mode="bar"][data-orient="vertical"]';
  const O = '.frame[data-mode="bar"][data-overlay]';
  return `
    <style>
      :host {
        display: block;
        width: 100%;
        height: 100%;
        color: ${fg};
        background: ${overlay ? "transparent" : bg};
        font-family: "Space Grotesk", var(--font-family, system-ui, sans-serif);
        font-weight: 600;
        letter-spacing: 0;
        container-type: size;
      }
      .frame {
        width: 100%;
        height: 100%;
        box-sizing: border-box;
        display: flex;
        align-items: center;
        color: ${fg};
      }
      /* Bar mode. Hold the chosen bar height as a minimum so it never
         collapses when a user drops it into a very short cell. */
      .frame[data-mode="bar"] {
        min-height: ${barHeight}px;
        padding: 0 clamp(14px, 4cqh, 22px);
        border-bottom: ${barRule}px solid ${fg};
        gap: clamp(10px, 4cqh, 18px);
      }
      .frame[data-mode="block"] {
        padding: clamp(10px, 6cqh, 18px);
        border: 3px solid ${fg};
        flex-direction: column;
        align-items: stretch;
        gap: clamp(8px, 4cqh, 14px);
      }
      /* Identity ---------------------------------------------------- */
      .identity {
        display: inline-flex;
        align-items: center;
        gap: clamp(6px, 2cqh, 11px);
        flex: 0 1 auto;
        min-width: 0;
      }
      .frame[data-mode="bar"] .identity {
        max-width: 40%;
      }
      .leading-icon {
        font-size: clamp(16px, 45cqh, 32px);
        line-height: 1;
      }
      .frame[data-mode="block"] .leading-icon {
        font-size: clamp(18px, 12cqh, 32px);
      }
      .name {
        font-size: clamp(13px, 34cqh, 26px);
        font-weight: 700;
        letter-spacing: 0;
        line-height: 1.1;
        min-width: 0;
        overflow: hidden;
        text-overflow: ellipsis;
        white-space: nowrap;
      }
      .frame[data-mode="block"] .name {
        font-size: clamp(14px, 9cqh, 22px);
      }
      /* Rule (block mode only) -------------------------------------- */
      .rule {
        display: none;
      }
      .frame[data-mode="block"] .rule {
        display: block;
        height: 0;
        border-top: 2px solid ${fg};
        margin: 0;
      }
      /* Chip row ---------------------------------------------------- */
      .chips {
        display: flex;
        align-items: center;
        flex: 1 1 auto;
        min-width: 0;
        overflow: hidden;
      }
      .frame[data-mode="bar"] .chips {
        justify-content: flex-end;
        gap: clamp(12px, 4.5cqh, 24px);
        flex-wrap: nowrap;
      }
      .frame[data-mode="block"] .chips {
        flex-wrap: wrap;
        gap: clamp(8px, 3cqh, 14px) clamp(12px, 4cqh, 20px);
      }
      /* Chip -------------------------------------------------------- */
      .chip {
        display: inline-flex;
        align-items: center;
        flex: 0 0 auto;
        gap: clamp(4px, 1.5cqh, 8px);
        white-space: nowrap;
        color: ${fg};
      }
      .chip-icon {
        position: relative;
        display: inline-flex;
        align-items: center;
        justify-content: center;
        line-height: 1;
      }
      .frame[data-mode="bar"] .chip-icon i,
      .frame[data-mode="bar"] .environment-metric i {
        font-size: clamp(14px, 42cqh, 28px);
      }
      .frame[data-mode="block"] .chip-icon i,
      .frame[data-mode="block"] .environment-metric i {
        font-size: clamp(15px, 10cqh, 24px);
      }
      .chip-text {
        display: inline-flex;
        align-items: baseline;
        gap: clamp(3px, 1.5cqh, 8px);
        line-height: 1.1;
      }
      .frame[data-mode="bar"] .chip-value {
        font-size: clamp(12px, 32cqh, 22px);
      }
      .frame[data-mode="block"] .chip-value {
        font-size: clamp(12px, 8cqh, 18px);
      }
      .chip-value { font-weight: 600; }
      .environment-chip {
        gap: clamp(7px, 2.5cqh, 12px);
      }
      .environment-metric {
        display: inline-flex;
        align-items: center;
        gap: clamp(3px, 1.2cqh, 6px);
        white-space: nowrap;
      }
      .environment-separator {
        font-size: clamp(12px, 28cqh, 18px);
        line-height: 1;
      }
      .chip-sub {
        font-size: clamp(11px, 25cqh, 16px);
        font-weight: 700;
        letter-spacing: 0.2px;
        color: ${red};
      }
      /* Badge dot on the icon (update signal) ----------------------- */
      .badge {
        position: absolute;
        top: -2px;
        right: -3px;
        width: clamp(6px, 2cqh, 12px);
        height: clamp(6px, 2cqh, 12px);
        border-radius: 50%;
        background: ${red};
        box-shadow: 0 0 0 2px ${bg};
      }
      /* Icon-only mode collapses the icon+text gap. */
      .frame[data-chipmode="icon-only"] .chip { gap: 0; }
      .frame[data-chipmode="icon-only"] .environment-chip {
        gap: clamp(7px, 2.5cqh, 12px);
      }
      @container (max-width: 900px) {
        .frame[data-mode="bar"] {
          padding-inline: 12px;
          gap: 8px;
        }
        .frame[data-mode="bar"] .identity { max-width: 34%; }
        .frame[data-mode="bar"] .chips { gap: 8px; }
      }
      /* Vertical bar (#639): a column down one side. Every chip is an
         icon over its value, upright, so nothing has to be read
         sideways but the title. Sizes follow the column's width (cqw)
         the way the row's follow its height. ------------------------ */
      ${V} {
        flex-direction: column;
        align-items: stretch;
        min-height: 0;
        min-width: ${barWidth}px;
        padding: clamp(5px, 10cqw, 9px) clamp(2px, 5cqw, 5px);
        border-bottom: 0;
        border-${inner}: ${barRule}px solid ${fg};
        gap: clamp(5px, 10cqw, 9px);
        overflow: hidden;
      }
      ${V} .identity {
        flex: 0 0 auto;
        flex-direction: column;
        max-width: none;
        gap: clamp(4px, 8cqw, 8px);
      }
      ${V} .leading-icon { font-size: clamp(16px, 40cqw, 30px); }
      /* The title runs down the column: rotated for Latin text, upright
         for scripts written top to bottom. */
      ${V} .name {
        writing-mode: vertical-rl;
        font-size: clamp(11px, 21cqw, 16px);
        line-height: 1.15;
        min-height: 0;
      }
      ${V}[data-untitled] .name { display: none; }
      ${V}[data-anonymous] .identity,
      ${V}[data-anonymous] .rule { display: none; }
      ${V} .rule {
        display: block;
        flex: 0 0 auto;
        height: 0;
        border-top: 2px solid ${fg};
        margin: 0 clamp(4px, 14cqw, 12px);
      }
      ${V} .chips {
        flex-direction: column;
        justify-content: flex-start;
        align-items: stretch;
        gap: clamp(6px, 13cqw, 12px);
      }
      ${V} .chip,
      ${V} .environment-metric {
        flex-direction: column;
        align-items: center;
        gap: 1px;
        min-width: 0;
      }
      ${V} .environment-chip { gap: clamp(6px, 13cqw, 12px); }
      ${V} .chip-icon i,
      ${V} .environment-metric i { font-size: clamp(14px, 36cqw, 26px); }
      ${V} .chip-text {
        flex-direction: column;
        align-items: center;
        gap: 0;
        max-width: 100%;
        min-width: 0;
      }
      ${V} .chip-value {
        display: block;
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        font-size: clamp(11px, 21cqw, 15px);
        line-height: 1.15;
      }
      /* "available" under an update chip: the badge dot on the icon says
         it in a column; only the text-only style has no dot to lean on. */
      ${V} .chip-sub { display: none; }
      ${V}[data-chipmode="text-only"] .chip-sub {
        display: block;
        max-width: 100%;
        overflow: hidden;
        text-overflow: ellipsis;
        font-size: clamp(10px, 17cqw, 12px);
      }
      ${V} .environment-separator { display: none; }
      ${V} [data-textless] .chip-text,
      ${V} .environment-metric[data-textless] .chip-value { display: none; }
      ${V} [data-dropped] { display: none; }
      /* Overlay (#639): drawn over the dashboard. The bar shrinks to a
         plate around its contents, in the corner where the chips already
         sit, and the rest of the strip is see-through. The plate is the
         solid background colour with a rule in the text colour on the
         sides that face the picture, so it parts from a dark image and a
         light one alike, and survives a 1-bit panel: no translucency,
         no gradient, nothing for the dither to chew. ------------------ */
      ${O} { background: ${bg}; }
      ${O}[data-orient="horizontal"] {
        width: fit-content;
        max-width: 100%;
        height: ${barHeight}px;
        min-height: 0;
        margin-inline-start: auto;
        border-inline-start: ${barRule}px solid ${fg};
      }
      ${O}[data-orient="horizontal"] .identity { max-width: 40cqw; }
      ${O}[data-orient="horizontal"] .chips { flex: 0 1 auto; }
      ${O}[data-orient="vertical"] {
        height: fit-content;
        max-height: 100%;
        border-bottom: ${barRule}px solid ${fg};
      }
      ${O}[data-orient="vertical"] .chips { flex: 0 1 auto; }
    </style>
  `;
}
