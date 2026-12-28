// ha_entities, Spectra list archetype. Generic entity list with a
// Phosphor icon per row (server picks domain / device_class →
// glyph), the current value/state on the right, and a "just changed"
// chip on rows whose last_changed timestamp sits within the past
// 10 minutes. Recently-changed rows also pick up a soft accent-4
// background tint via contrast alone (no animation, e-ink safe).

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

// State vocabulary → accent:
//   on / open / playing / home → live teal (accent-4)
//   missing / unavailable      → terracotta (accent-1)
//   anything else (numeric / named) → text-secondary
function statusAccent(status) {
  if (!status) return "var(--text-secondary)";
  const s = String(status).toLowerCase();
  if (["on", "open", "playing", "home"].includes(s)) return "var(--accent-4)";
  if (["missing", "unavailable", "unknown"].includes(s)) return "var(--accent-1)";
  return "var(--text-secondary)";
}

// Compact "Nm ago" for the change badge, only used when the change
// is within the 10-minute window, so it's always sub-hour.
function changeAgo(iso, t) {
  if (!iso) return null;
  const ts = Date.parse(iso);
  if (!Number.isFinite(ts)) return null;
  const secs = Math.max(0, (Date.now() - ts) / 1000);
  if (secs > 600) return null; // outside 10-minute window → no badge
  if (secs < 60) return t("just_now", "just now");
  return `${Math.floor(secs / 60)}${t("minutes_ago_suffix", "m ago")}`;
}

// server.py title-cases the raw HA state for on/off rows ("on" → "On",
// "not_home" → "Not home") and sends "unavailable" / "not found" for
// missing ones. Those vocabularies are closed (its _ON / _OFF /
// _UNAVAILABLE sets), so the client can name a translated slot for each
// English label; anything outside the sets (numeric, named states) is
// data and passes through untouched.
function stateLabelKeys(t) {
  return {
    on: {
      On: t("state_on", "On"),
      Open: t("state_open", "Open"),
      Unlocked: t("state_unlocked", "Unlocked"),
      Home: t("state_home", "Home"),
      Playing: t("state_playing", "Playing"),
      Active: t("state_active", "Active"),
      Detected: t("state_detected", "Detected"),
    },
    off: {
      Off: t("state_off", "Off"),
      Closed: t("state_closed", "Closed"),
      Locked: t("state_locked", "Locked"),
      Away: t("state_away", "Away"),
      "Not home": t("state_not_home", "Not home"),
      Idle: t("state_idle", "Idle"),
      Standby: t("state_standby", "Standby"),
      Disarmed: t("state_disarmed", "Disarmed"),
    },
    missing: {
      unavailable: t("unavailable", "unavailable"),
      "not found": t("not_found", "not found"),
    },
  };
}

function stateLabel(it, labels) {
  const label = it.label || "-";
  const bucket = labels[it.status];
  return (bucket && bucket[label]) || label;
}

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;
  // server.py sends "Entities" verbatim when the cell has no Title
  // option, so only that exact default gets translated; anything the
  // user typed is theirs.
  const title = data.title && data.title !== "Entities" ? data.title : t("entities", "Entities");

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_entities">
        <div class="w-title"><i class="ph-bold ph-warning-circle"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  if (data.empty || !Array.isArray(data.items) || data.items.length === 0) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="ha_entities">
        <div class="w-title"><i class="ph-bold ph-list"></i><h3>${escapeHtml(title)}</h3></div>
        <div class="w-body"><p class="u-muted">${escapeHtml(t("no_entities_selected", "No entities selected."))}</p></div>
      </div>`;
    return;
  }

  const bento = ctx?.cell?.style === "bento";
  const items = data.items.slice();
  const hero = data.hero_index;
  if (bento && Number.isInteger(hero) && hero > 0 && hero < items.length) {
    items.unshift(items.splice(hero, 1)[0]);
  }
  const labels = stateLabelKeys(t);
  // Visibility toggles from the server payload; default on so cells
  // saved before the options existed keep their title / names.
  const showTitle = data.show_title !== false;
  const showNames = data.show_names !== false;
  const showLastUpdated = data.show_last_updated !== false;

  // Count recently-changed items so the title bar can carry a hint. The
  // count follows the badge toggle: hiding the per-row marker also hides
  // the title-bar count, otherwise the widget would still say "2 changed"
  // while hiding which rows.
  let recentCount = 0;
  if (showLastUpdated) {
    for (const it of items) if (changeAgo(it.last_changed, t)) recentCount++;
  }

  const rows = items.map((it, i) => {
    const accent = statusAccent(it.status);
    const row = bento ? "list-row" : `entity-row ${i % 2 ? "is-zebra" : ""}`;
    const value = stateLabel(it, labels);
    const tileStyle = bento
      ? ` style="--state-ink:${accent};--reading-length:${String(value).length || 1}"`
      : "";
    const ink = bento ? "var(--item-ink)" : accent;
    const ago = showLastUpdated ? changeAgo(it.last_changed, t) : null;
    const changedClass = ago ? " is-changed" : "";
    const changeBadge = ago
      ? `<span class="entity-change-badge" title="${escapeHtml(t("changed", "changed"))} ${escapeHtml(it.last_changed)}">
          <i class="ph-bold ph-circle-notch"></i>${escapeHtml(ago)}
        </span>`
      : "";
    return `
      <div class="${row}${changedClass}"${tileStyle}>
        <div class="list-lead entity-row-lead">
          <i class="ph-bold ph-${escapeHtml(it.icon || "circle")}" style="color:${ink}"></i>
          ${showNames ? `<span class="list-title">${escapeHtml(it.name)}</span>` : ""}
          ${changeBadge}
        </div>
        <span class="list-meta" style="color:${ink}">${escapeHtml(value)}</span>
      </div>`;
  }).join("");

  const layout = `
    .entity-row {
      display: flex;
      align-items: center;
      justify-content: space-between;
      gap: var(--space-2);
      padding: var(--space-2) var(--space-3);
      border-radius: var(--radius-1);
      min-width: 0;
    }
    .entity-row.is-zebra {
      background: color-mix(in oklab, var(--text-primary) 3%, transparent);
    }
    /* Recently-changed rows pick up a stronger accent-4 wash + an
       accent-4 left border so the change reads via contrast alone
       (no animation needed for e-ink). The wash overrides the zebra
       so a changed row never looks identical to its quiescent sibling
       just because it landed on an even index. */
    .entity-row.is-changed {
      background: color-mix(in oklab, var(--accent-4) 8%, var(--surface));
      box-shadow: inset 3px 0 0 var(--accent-4);
    }
    .entity-row-lead {
      flex: 1 1 auto;
      min-width: 0;
      gap: var(--space-2);
    }
    .entity-row-lead .list-title {
      overflow: hidden;
      text-overflow: ellipsis;
      white-space: nowrap;
    }
    .entity-row .list-meta {
      flex: 0 0 auto;
      max-width: ${showNames ? "55%" : "85%"};
      overflow: hidden;
      text-overflow: ellipsis;
      font-variant-numeric: tabular-nums;
    }
    .entity-change-badge {
      display: inline-flex;
      align-items: center;
      gap: 3px;
      padding: 1px var(--space-1);
      border-radius: 999px;
      background: var(--accent-4-soft);
      color: var(--text-primary);
      font-size: var(--fs-caption);
      font-weight: var(--fw-bold);
      letter-spacing: var(--ls-label);
      text-transform: var(--label-transform, uppercase);
      flex: 0 0 auto;
    }
    .bento .entity-change-badge { font-size: max(10px, 0.7em); }
    @container (max-width: 320px) {
      .w:not(.bento) .entity-change-badge { display: none; }
    }
    @container bento (max-width: 279px) {
      .bento .entity-change-badge { display: none; }
    }
  `;

  const meta = recentCount > 0
    ? `<span class="w-title-meta" style="color:var(--accent-4)"><i class="ph-bold ph-circle-notch" style="margin-right:.2em"></i>${recentCount}</span>`
    : `<span class="w-title-meta">${items.length}</span>`;

  const titleRow = showTitle
    ? `<div class="w-title">
        <i class="ph-bold ph-list" style="color:var(--accent-3)"></i>
        <h3>${escapeHtml(title)}</h3>
        ${meta}
      </div>`
    : "";

  shadow.innerHTML = `
    ${css}
    <style>${layout}</style>
    <div class="w${bento ? " bento" : ""}" data-widget="ha_entities">
      ${titleRow}
      <div class="w-body list-body entity-tiles">${rows}</div>
    </div>`;
}
