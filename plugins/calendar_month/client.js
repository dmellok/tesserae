// calendar_month, Spectra month-grid. Each day cell carries:
//
//   - A heat tint on the cell background scaled by event count, so a
//     glance over the grid reveals which days are stacked vs quiet.
//   - Up to 4 feed-colour micro-strips at the bottom of the cell -
//     one per unique feed that has events that day, so it reads
//     "this day has work + personal + bills" without spelling it out.
//   - A +N chip when the day's event count exceeds what the visible
//     strips / text rows could show.
//
// Today's cell keeps the filled accent-1 block behind the day number;
// out-of-month days fade via the existing is-out class.
//
// Same per-text-type sizing/spacing/label controls as the other
// calendar_* widgets: dashboard title scale, day header (mc-num)
// scale, event title scale, event block spacing, a show_location
// toggle (appends location in text-display mode; absent from the
// bundled widget), and date_label_style (short/minimal weekday
// abbreviations). No hourly timeline here, so there's no day start/end
// hour option — every other widget's configurability that applies to a
// grid-of-days layout is carried over.

function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, (c) => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

const MONTH_FULL = [
  "January", "February", "March", "April", "May", "June",
  "July", "August", "September", "October", "November", "December",
];
const WEEKDAY_FULL = [
  "Monday", "Tuesday", "Wednesday", "Thursday",
  "Friday", "Saturday", "Sunday",
];

// date_label_style cell option: "short" (default, current 3-letter
// behaviour), "minimal" (1-2 chars, just enough to stay unambiguous), or
// "full" (the whole word). Base label is always the *full* localised
// name, short/minimal are derived from it. Labels keep their natural
// casing here; display casing belongs to CSS (--label-transform), so
// sentence-case styles like Editorial stay sentence-case.
const DOW_MINIMAL = { Monday: "M", Tuesday: "Tu", Wednesday: "W", Thursday: "Th", Friday: "F", Saturday: "Sa", Sunday: "Su" };
const MONTH_MINIMAL = { January: "Ja", February: "F", March: "Mr", April: "Ap", May: "My", June: "Jn", July: "Jl", August: "Au", September: "S", October: "O", November: "N", December: "D" };

export function styleLabel(full, style, minimalMap) {
  if (style === "minimal") return minimalMap[full] || full.slice(0, 2);
  if (style === "short") return full.slice(0, 3);
  return full;
}

// locales contract (docs/widgets.md#locales-strings): English keeps the
// hardcoded arrays above (so styleLabel's minimal map, keyed by the
// English full name, still resolves); any other locale asks Intl for
// the real localised name instead of a hand-rolled weekday/month table.
export function localizedFull(date, unit, locale) {
  const lang = (locale || "en").split("-")[0];
  if (lang === "en") {
    return unit === "weekday" ? WEEKDAY_FULL[(date.getDay() + 6) % 7] : MONTH_FULL[date.getMonth()];
  }
  return new Intl.DateTimeFormat(locale, { [unit]: "long" }).format(date);
}

export function minimalMapFor(unit, locale) {
  const lang = (locale || "en").split("-")[0];
  if (lang !== "en") return {};
  return unit === "weekday" ? DOW_MINIMAL : MONTH_MINIMAL;
}

// Clamps a cell-option slider value, defaulting on missing/non-numeric
// input. Same shape as the other calendar_* widgets' clampScale.
export function clampScale(raw, def, lo, hi) {
  const v = raw === null || raw === undefined || raw === "" ? def : Number(raw);
  return Number.isFinite(v) ? Math.max(lo, Math.min(hi, v)) : def;
}

// Dedupe feed colours preserving first-seen order. The cell shows
// one strip per unique colour rather than one per event, so a day
// with three "work" meetings doesn't paint three identical blue
// strips, it paints one wide blue strip alongside whatever other
// feeds the day touches.
function uniqueColours(events) {
  const seen = new Set();
  const out = [];
  for (const ev of events) {
    const c = ev.colour || "var(--accent-4)";
    if (!seen.has(c)) {
      seen.add(c);
      out.push(c);
    }
  }
  return out;
}

// Heat-tint background, scales the cell's background from surface
// (0 events) up to a `color-mix` overlay of accent-4 (teal) at
// increasing alpha. Capped at 5+ events so a single day with 20
// meetings doesn't drown out the rest of the grid's distinctions.
function heatBackground(count) {
  if (count <= 0) return "";
  const intensity = Math.min(1, count / 5);
  const alpha = 6 + 18 * intensity;
  return `background: color-mix(in oklab, var(--accent-4) ${alpha.toFixed(0)}%, var(--surface));`;
}

const WEEK_ANCHOR_DAYS = [5, 6, 7, 8, 9, 10, 11]; // Mon..Sun

export default function render(shadow, ctx) {
  const data = ctx?.data ?? {};
  const opts = ctx?.cell?.options || {};
  const locale = ctx?.locale || "en";
  const t = ctx?.t || ((key, fallback) => fallback ?? key);
  const display = opts.event_display === "text" ? "text" : "bars";
  const maxPerDay = Math.max(1, Number(opts.max_events_per_day) || 3);
  // Heat-tint on by default; cell option flips it off for users who
  // want the month-grid to read as a uniform field of cells instead
  // of "busy days darker".
  const heatmap = opts.heatmap !== false;
  const showLocations = opts.show_location === true;
  const labelStyle = ["short", "minimal", "full"].includes(opts.date_label_style) ? opts.date_label_style : "short";
  const titleScale = clampScale(opts.title_scale, 1.0, 0.01, 10.0);
  const headerScale = clampScale(opts.header_scale, 1.0, 0.01, 10.0);
  const eventScale = clampScale(opts.event_title_scale, 1.0, 0.01, 10.0);
  const rowPad = clampScale(opts.event_row_padding_em, 0.0, 0.0, 3.0);
  const titleLines = Math.round(clampScale(opts.event_title_lines, 1, 1, 4));
  const styleAttr = `--mc-title-lines:${titleLines};--mc-dash-title-scale:${titleScale};--mc-header-scale:${headerScale};--mc-event-scale:${eventScale};--mc-row-pad:${rowPad}em;`;
  const css = `<link rel="stylesheet" href="/static/style/spectra-widgets.css">`;

  if (data.error) {
    shadow.innerHTML = `
      ${css}
      <div class="w" data-widget="calendar_month">
        <div class="w-body"><p class="u-muted">${escapeHtml(data.error)}</p></div>
      </div>`;
    return;
  }

  const bento = ctx?.cell?.style === "bento";
  const days = Array.isArray(data.days) ? data.days : [];
  const weekdayDates = WEEK_ANCHOR_DAYS.map((day) => new Date(2026, 0, day)); // Mon..Sun
  const orderedDates = (data.week_start === "sunday")
    ? [weekdayDates[6], ...weekdayDates.slice(0, 6)]
    : weekdayDates;
  const monthDate = new Date(data.year || 2026, (data.month || 1) - 1, 1);
  const monthName = localizedFull(monthDate, "month", locale).toUpperCase();
  const year = data.year || "";
  // Off by default (#283): the weekday column headers already say which day
  // the week starts on, so the label restated it and cost a line of header on
  // a panel where space is the scarce thing. Kept as an option rather than
  // deleted, because a minimal or single-letter weekday style makes it much
  // less obvious at a glance.
  const showWeekStart = opts.show_week_start === true;
  const weekStartLabel = (data.week_start === "sunday")
    ? t("week_start_sunday", "Week starts Sun")
    : t("week_start_monday", "Week starts Mon");

  const dowMinimalMap = minimalMapFor("weekday", locale);
  const dowHeader = orderedDates
    .map((d) => {
      const full = localizedFull(d, "weekday", locale);
      return `<span>${escapeHtml(styleLabel(full, labelStyle, dowMinimalMap))}</span>`;
    })
    .join("");

  const cells = days.map((d) => {
    const classes = ["mc-cell"];
    if (!d.in_month) classes.push("is-out");
    if (d.is_today) classes.push("is-today");

    const events = Array.isArray(d.events) ? d.events : [];
    const count = events.length;
    const heatStyle = (heatmap && d.in_month) ? heatBackground(count) : "";

    let body = "";
    if (display === "text") {
      // Original "title text with feed colour bar" rendering kept
      // intact so existing dashboards with that cell option stay
      // visually consistent.
      const visible = events.slice(0, maxPerDay);
      const remainder = Math.max(0, count - maxPerDay);
      body = `
        <div class="mc-evs">${visible.map((ev) => {
          const colour = ev.colour || "var(--accent-4)";
          const location = showLocations && ev.location ? ev.location : "";
          const text = location ? `${ev.summary || ""} · ${location}` : (ev.summary || "");
          // A multi-day event occupies every cell it runs through. A month
          // grid has far less room per cell than a week column, so repeating
          // the full title in each is mostly noise: mark the pass-through
          // days with a leading arrow. The untouched title stays in the
          // tooltip, so the cell is still identifiable.
          const label = ev.continued ? `↳ ${text}` : text;
          const cls = ev.continued ? "mc-text is-continued" : "mc-text";
          return `<span class="${cls}" style="border-left-color:${colour}" title="${escapeHtml(text)}">${escapeHtml(label)}</span>`;
        }).join("")}</div>
        ${remainder > 0 ? `<span class="mc-more">+${remainder}</span>` : ""}`;
    } else {
      // bars mode (default), strips per unique feed-colour. Cap at
      // 4 strips so a day with 7 distinct feeds doesn't paint a
      // rainbow stack that pushes the day number out of frame; the
      // rest are summarised by the +N chip.
      const colours = uniqueColours(events);
      const visibleColours = colours.slice(0, 4);
      const overflow = colours.length - visibleColours.length;
      const stripsRow = visibleColours.length
        ? `<div class="mc-strips">
            ${visibleColours.map((c) => `<span class="mc-strip" style="background:${c}"></span>`).join("")}
          </div>`
        : "";
      const moreChip = (count > visibleColours.length || overflow > 0)
        ? `<span class="mc-more">${count}</span>`
        : "";
      body = `${stripsRow}${moreChip}`;
    }

    // A rolling grid crosses month boundaries with nothing else to mark
    // them, so the 1st carries its month ("1 Nov"). English keeps the
    // widget's short label; other locales ask Intl for day + month so the
    // order is theirs ("1. Nov.", "11月1日"). The year is irrelevant.
    let numText = String(d.day);
    if (data.rolling && d.day === 1) {
      const first = new Date(2026, d.month - 1, 1);
      if ((locale || "en").split("-")[0] === "en") {
        const mon = styleLabel(localizedFull(first, "month", locale), "short", minimalMapFor("month", locale));
        numText = `${d.day} ${mon}`;
      } else {
        numText = new Intl.DateTimeFormat(locale, { day: "numeric", month: "short" }).format(first);
      }
    }

    return `
      <div class="${classes.join(" ")}" style="${heatStyle}">
        <span class="mc-num${bento && data.rolling && d.day === 1 ? " is-boundary" : ""}">${escapeHtml(numText)}</span>
        <div class="mc-dots">${body}</div>
      </div>`;
  }).join("");

  // Inline layout for the visual-pass additions (heat tints handled
  // via inline style above; strips + chip styling below). Strip
  // height bumps at LG so the row reads cleanly on a wide cell.
  const layout = `
    .mc-strips {
      display: flex;
      gap: var(--stroke-1);
      width: 100%;
      height: var(--stroke-3);
    }
    .mc-strip {
      flex: 1 1 0;
      display: block;
    }
    .mc-cell .mc-dots {
      display: flex;
      flex-direction: column;
      gap: 0.15em;
      flex: 1 1 auto;
      min-height: 0;
    }
    /* Events shrink and clip inside the cell (wrapped titles can be taller
       than it); the +N chip is a sibling, so it is never the part cut. */
    .mc-evs {
      display: flex;
      flex-direction: column;
      gap: 0.15em;
      min-height: 0;
      overflow: hidden;
    }
    .mc-more {
      flex: none;
      align-self: flex-end;
      font-size: calc(var(--fs-caption) * var(--mc-event-scale, 1));
      font-weight: var(--fw-black);
      letter-spacing: var(--ls-label);
      color: var(--text-muted);
      font-variant-numeric: tabular-nums;
      line-height: 1;
    }
    @container (min-width: 700px) {
      .mc-strips { height: calc(var(--stroke-3) * 1.4); }
    }

    /* header_scale: the day-number badge in each cell.
       event_title_scale: event text in text-display mode.
       event_row_padding_em: extra padding inside each cell, on top of
       the shared spectra-widgets.css default (0 = default).
       title_scale: the "MONTH YYYY" dashboard title. */
    .mc-num { font-size: calc(var(--fs-body) * var(--mc-header-scale, 1)); }
    .mc-text { font-size: calc(var(--fs-caption) * var(--mc-event-scale, 1)); }
    /* Pass-through day of a multi-day event: present, but visually
       subordinate to the cell where it actually starts. Opacity rather
       than a lighter colour so it survives the 1-bit and greyscale
       panels the same way the rest of the grid does. */
    .mc-text.is-continued { opacity: 0.72; }
    /* event_title_lines > 1 (#367): wrap to N lines, then cut. 1 keeps the
       shared single-line ellipsis. */
    ${titleLines > 1 ? `
    .mc-text {
      display: -webkit-box;
      -webkit-line-clamp: var(--mc-title-lines);
      line-clamp: var(--mc-title-lines);
      -webkit-box-orient: vertical;
      white-space: normal;
      overflow-wrap: anywhere;
    }` : ""}
    .mc-cell { padding: calc(var(--space-1) + var(--mc-row-pad, 0em)) var(--space-2); }
    .cal-head-title { font-size: calc(1em * var(--mc-dash-title-scale, 1)); }
    .cal-head-meta { font-size: calc(1em * var(--mc-dash-title-scale, 1)); }
  `;

  if (bento) {
    // Read the highlighted date from the grid, including its configured
    // week start. The browser's local date may be on a different day.
    const index = days.findIndex((d) => d.is_today);
    const today = days[index];
    const weekday = today ? localizedFull(orderedDates[index % 7], "weekday", locale) : "";
    // Fill spare agenda lines with the next dates in this grid, always
    // identifying future events and respecting each day's configured cap.
    const shortDate = new Intl.DateTimeFormat(locale, {day: "numeric", month: "short"});
    const agenda = days.slice(Math.max(0, index)).flatMap((day) => {
      const when = new Date(day.date + "T12:00:00");
      const date = day.is_today ? "" : Number.isNaN(when.getTime()) ? day.day : shortDate.format(when);
      return (day.events || []).slice(0, maxPerDay).map((ev) =>
        `<span>${date ? `<b>${escapeHtml(date)}</b> ` : ""}${escapeHtml(ev.summary)}${showLocations && ev.location ? ` · ${escapeHtml(ev.location)}` : ""}</span>`
      );
    }).slice(0, 5).join("");
    shadow.innerHTML = `
      ${css}
      <style>
        ${layout}
        .month-sheet, .mc-body {
          display: flex;
          flex-direction: column;
          min-height: 0;
          min-width: 0;
          gap: var(--bento-gap);
          flex: 1 1 0;
        }
        .month-sheet .almanac {
          display: flex;
          align-items: center;
          gap: var(--bento-gap);
          color: var(--text-primary);
          background: var(--surface);
          font-weight: var(--fw-bold);
        }
        .month-label { font-size: calc(1.2em * var(--mc-dash-title-scale)); }
        .month-label span { font-weight: var(--fw-medium); }
        .date-focus, .agenda { display: none; }
        .week-start { margin-inline-start: auto; font-size: calc(0.92em * var(--mc-dash-title-scale)); }
        .mc-dow, .mc-grid { grid-template-columns: repeat(7, minmax(0, 1fr)); gap: 0.5cqmin; }
        .mc-dow { font-size: 1em; color: var(--text-secondary); }
        .mc-dow span { overflow: hidden; text-overflow: ellipsis; }
        .mc-grid { background: var(--surface); grid-auto-rows: minmax(0, 1fr); min-height: 0; }
        .mc-grid .mc-cell {
          padding: var(--mc-row-pad) 0.4cqmin;
          gap: 0;
          overflow: hidden;
          border-radius: calc(var(--bento-radius) * 0.65);
        }
        .mc-grid .is-out { background: var(--surface); opacity: 1; }
        .is-out .mc-num { font-weight: var(--fw-medium); color: var(--text-secondary); }
        .mc-grid .mc-num { font-size: calc(1em * var(--mc-header-scale)); }
        .mc-grid .mc-cell .mc-dots { margin: 0; gap: 0.1em; }
        .mc-grid .mc-text, .mc-grid .mc-more {
          font-size: calc(max(10px, 0.7em) * var(--mc-event-scale));
          color: var(--text-primary);
        }
        .bars .mc-cell { justify-content: center; }
        .bars .mc-num {
          align-self: center;
          font-size: calc(5.7cqmin * var(--mc-header-scale));
          padding: 0.08em 0.24em;
          border-radius: 0.28em;
        }
        .bars .mc-num.is-boundary { font-size: calc(4cqmin * var(--mc-header-scale)); }
        .bars .mc-cell .mc-dots {
          flex: 0 0 2.6cqmin;
          flex-direction: row;
          align-items: center;
          justify-content: center;
        }
        .bars .mc-strips { width: 64%; height: max(2px, 0.8cqmin); gap: max(2px, 0.5cqmin); }
        .bars .mc-strip { border-radius: 1em; }
        .bars .mc-more { align-self: center; }
        @container bento (min-width: 510px) and (min-aspect-ratio: 6/5) {
          .month-sheet.bars { flex-direction: row; }
          .bars .almanac {
            flex: 0 0 28%;
            background: var(--accent-1);
            color: var(--on-accent);
            flex-direction: column;
            align-items: flex-start;
            justify-content: space-between;
            padding: var(--bento-inset);
          }
          .bars .month-label { font-size: calc(4.9cqmin * var(--mc-dash-title-scale)); }
          .bars .month-label span { display: block; }
          .bars .date-focus { display: block; font-size: 4.7cqmin; }
          .date-focus strong { display: block; font-size: 18cqmin; letter-spacing: -0.06em; }
          .bars .week-start { margin: 0; }
          .bars .agenda { display: grid; gap: 0.35em; max-width: 100%; font-size: calc(0.78em * var(--mc-event-scale)); }
          .agenda span { overflow-wrap: anywhere; }
          .agenda b { font-size: 0.78em; font-weight: var(--fw-medium); white-space: nowrap; }
        }
        @container bento (max-width: 280px) {
          .mc-dow { font-size: 0.85em; }
          .month-sheet .almanac { font-size: 0.85em; }
        }
      </style>
      <div class="w bento" data-widget="calendar_month" style="${styleAttr}">
        <div class="month-sheet ${display}">
          <div class="almanac tile">
            <div class="month-label">${escapeHtml(localizedFull(monthDate, "month", locale))} <span>${escapeHtml(year)}</span></div>
            ${today ? `<div class="date-focus"><strong>${escapeHtml(today.day)}</strong>${escapeHtml(weekday)}</div>` : ""}
            ${agenda ? `<div class="agenda">${agenda}</div>` : ""}
            ${showWeekStart ? `<span class="week-start">${escapeHtml(weekStartLabel)}</span>` : ""}
          </div>
          <div class="mc-body">
            <div class="mc-dow">${dowHeader}</div>
            <div class="mc-grid">${cells}</div>
          </div>
        </div>
      </div>`;
    return;
  }

  shadow.innerHTML = `
    ${css}
    <style>${layout}</style>
    <div class="w" data-widget="calendar_month" style="${styleAttr}">
      <div class="w-body" style="gap:var(--space-3)">
        <div class="cal-head">
          <div class="cal-head-row">
            <span class="cal-head-title">${escapeHtml(monthName)} <span class="num">${escapeHtml(String(year))}</span></span>
            ${showWeekStart ? `<span class="cal-head-meta">${escapeHtml(weekStartLabel)}</span>` : ""}
          </div>
          <div class="cal-head-rule"></div>
        </div>
        <div class="mc-body" style="flex:1 1 auto;min-height:0;display:flex;flex-direction:column;gap:var(--space-2)">
          <div class="mc-dow">${dowHeader}</div>
          <div class="mc-grid">${cells}</div>
        </div>
      </div>
    </div>`;
}
