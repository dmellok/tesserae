// Lineups page: draw the view-model (app/lineups_view.py, LineupsView.to_dict())
// as markup. This mirrors templates/_lineups.html one macro to one function so
// the page looks the same before and after a redraw; tests/test_lineups_browser.py
// compares the two. Change both together.
//
// Also holds the small schedule model used to preview unsaved edits on the
// day bar (a port of the builder's blocks/holds/dayPieces): the server redraws
// everything properly once the edits are saved.
(function () {
  "use strict";

  const ICONS = JSON.parse(document.querySelector("[data-lu-icons]").textContent);

  const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const LETTER = ["M", "T", "W", "T", "F", "S", "S"];
  const DAY_MIN = 1440;
  const WEEK_MIN = 7 * DAY_MIN;

  const esc = (s) =>
    String(s === null || s === undefined ? "" : s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  const ico = (name, cls) =>
    `<svg class="lu-ico${cls ? " " + cls : ""}" viewBox="0 0 16 16" aria-hidden="true">${ICONS[name] || ""}</svg>`;
  const pad2 = (n) => String(n).padStart(2, "0");
  const hhmm = (m) => {
    m = ((m % DAY_MIN) + DAY_MIN) % DAY_MIN;
    return pad2(Math.floor(m / 60)) + ":" + pad2(m % 60);
  };
  const endHhmm = (m) => (m > 0 && m % DAY_MIN === 0 ? "24:00" : hhmm(m));
  // Labels read in the page's clock style, vm.time_cycle ("h12" / "h23", set
  // by setTimeCycle). Mirrors clock() in app/lineups_view.py; change both
  // together. hhmm/endHhmm stay the 24-hour data form (inputs, saves).
  let cycle = "h23";
  const setTimeCycle = (c) => {
    cycle = c === "h12" ? "h12" : "h23";
  };
  const clock = (m, end) => {
    if (cycle !== "h12") return end ? endHhmm(m) : hhmm(m);
    m = ((m % DAY_MIN) + DAY_MIN) % DAY_MIN;
    const h = Math.floor(m / 60);
    return `${h % 12 || 12}${m % 60 ? ":" + pad2(m % 60) : ""}\u202f${h < 12 ? "AM" : "PM"}`;
  };
  const clockRange = (s, e) => `${clock(s)}–${clock(e, true)}`;
  // A window's label; "All day" for midnight to midnight. Mirrors window_label()
  // in app/lineups_view.py.
  const rangeLabel = (s, e) => (s === 0 && e === DAY_MIN ? "All day" : clockRange(s, e));
  const pct = (m) => Math.round((m / DAY_MIN) * 100 * 10000) / 10000;

  function thumb(name, url, aspect, orientation, cls, title, priority, display, extra) {
    const ar = String(aspect || "16/10").split("/");
    const inner = url
      ? `<img src="${esc(url)}" alt="" width="${esc(ar[0])}" height="${esc(ar[1])}" loading="${priority ? "eager" : "lazy"}" decoding="async" referrerpolicy="no-referrer"${priority ? ' fetchpriority="high"' : ""}>`
      : `<span class="lu-thumb-ph" aria-hidden="true">${esc(
          String(cls || "")
            .split(" ")
            .includes("missing")
            ? "!"
            : String(name || "?").slice(0, 1)
        )}</span>`;
    return `<span class="thumb-frame lu-thumb ${orientation || "l"}${cls ? " " + cls : ""}" style="--ar:${ar[0]}/${ar[1]};--arw:${ar[0]};--arh:${ar[1]}" title="${esc(title === undefined || title === null ? name : title)}" data-gamut="${esc((display && display.gamut) || "color")}" data-grey-levels="${esc((display && display.grey_levels) || 0)}">${inner}${extra || ""}</span>`;
  }
  const im = (icon, value, title, cls) =>
    `<span class="lu-im${cls ? " " + cls : ""}" title="${esc(title)}" aria-label="${esc(title)}">${ico(icon)}<span>${esc(value)}</span></span>`;

  /* ---------------------------------------------------------------- day bar */
  // Advances are faint split lines (the next one a little stronger), thinned
  // to a readable density by lineups.js; each shows its time on hover (an
  // instant tooltip from data-tip, see lineups.js).
  // Mirrors the tick markup in templates/_lineups.html.
  function ticks(s, day) {
    const after = day.is_today && day.now_min !== null && day.now_min !== undefined;
    return (s.ticks || [])
      .filter((t) => t.next || !after || t.minute > day.now_min)
      .map((t) =>
        t.next
          ? `<i class="lu-tick next" style="left:${t.pct}%" data-tip="Next refresh ${clock(t.minute)}${t.lands ? `, lands ${esc(t.lands)}` : ""}" aria-hidden="true"></i>`
          : `<i class="lu-tick" style="left:${t.pct}%" data-tip="Refresh ${clock(t.minute)}" aria-hidden="true"></i>`
      )
      .join("");
  }

  // "Update in 5 min", the flag over the next advance. Mirrors
  // update_in_label() in app/lineups_view.py; change both together. Empty from
  // a day on, where it would only be noise.
  function updateInLabel(minutes) {
    if (minutes >= DAY_MIN) return "";
    if (minutes < 1) return "Update in under a minute";
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    return h ? `Update in ${h} h${m ? ` ${m} min` : ""}` : `Update in ${m} min`;
  }

  // A block's place on the bar; --w lets a short one keep its end when it
  // grows to the minimum width (dx-lineups.css .lu-blk). A block under
  // about 15 minutes, or a push, is thin: it draws above its neighbours.
  // One that starts where the block before it ends grows to the right
  // instead (grow-r), so it never covers that block's end.
  const blkStyle = (s) =>
    `left:${s.left_pct}%;width:${s.width_pct}%;--w:${s.width_pct}${s.lane ? `;--lane:${s.lane}` : ""}`;
  const thin = (s) => s.kind === "push" || (s.kind !== "hold" && s.width_pct < 1);
  const growsRight = (segs, k) => {
    const prev = segs[k - 1];
    return !!prev && prev.kind !== "hold" && prev.end_min >= segs[k].start_min;
  };

  // A single push's name beside it, hidden where it would run off the bar.
  function fitSide(el) {
    el.classList.remove("gone");
    const over = el.offsetLeft + el.offsetWidth > el.parentElement.clientWidth - 4;
    el.classList.toggle("gone", over);
  }

  function dayTrack(d, day, editableIds, tall, extraCls) {
    if (tall === undefined) tall = true;
    let html = "";
    let flag = null; // the next advance's flag, when the bar shows one
    (day.segments || []).forEach((s, k) => {
      const hold = s.kind === "hold";
      const push = s.kind === "push";
      const ed = tall && !hold && editableIds.includes(s.lineup_id);
      const cls = [
        "lu-blk",
        hold ? "hold" : "",
        push ? "push" : "",
        s.live ? "live" : "",
        s.lane ? "ln" : "",
        s.state && !s.live ? "st-" + s.state : "",
        s.planned && tall ? "plan" : "",
        s.pending ? "is-pending" : "",
        thin(s) ? "is-thin" : "",
        thin(s) && growsRight(day.segments, k) ? "grow-r" : "",
      ]
        .filter(Boolean)
        .join(" ");
      const edAttr = ed
        ? ` data-edit tabindex="0" role="button" aria-label="${esc(s.title)}. Drag or use arrow keys to move${push ? "" : ", Shift+arrows to resize the end, Alt+Shift+arrows the start"}. Click to open."`
        : ` role="group" aria-label="${esc(s.title)}"`;
      let inner =
        ed && !push
          ? '<i class="lu-h" data-h="l" aria-hidden="true"></i><i class="lu-h" data-h="r" aria-hidden="true"></i>'
          : "";
      if (!hold && !push) {
        inner += ticks(s, day);
        inner += `<span class="lu-blk-l">${esc(s.label)}</span>`;
        const nt = tall && (s.ticks || []).find((t) => t.next && t.in_sec != null);
        const text = nt ? updateInLabel(nt.in_min) : "";
        if (text) {
          flag = `<span class="lu-nflag" style="--bl:${s.left_pct};--bw:${s.width_pct};--tp:${nt.pct}" data-in="${nt.in_sec}">${text}</span>`;
        }
      }
      html += `<div class="${cls}" style="${blkStyle(s)}" data-lineup="${esc(s.lineup_id)}" data-display="${esc(d.id)}" title="${esc(s.title)}"${edAttr}>${inner}</div>`;
      if (push && tall)
        html += `<span class="lu-blk-side" style="left:calc(${s.left_pct}% + 9px)" title="${esc(s.title)}">${esc(s.label)}</span>`;
    });
    (day.pause || []).forEach((p) => {
      html += `<i class="lu-pz" style="left:${p.left_pct}%;width:${p.width_pct}%" title="${esc(p.title)}">${ico("moon")}</i>`;
      html += (p.over || [])
        .map(
          (o) =>
            `<i class="lu-pz-over" style="left:${o.left_pct}%;width:${o.width_pct}%" title="${esc(p.title)}"></i>`
        )
        .join("");
    });
    if (flag) html += flag;
    if (day.is_today && day.now_pct !== null && day.now_pct !== undefined) {
      html += `<i class="lu-nowm" style="left:${day.now_pct}%" title="Now ${clock(day.now_min)}"></i>`;
    }
    // Overlapping windows each get a row (server: assign_lanes): the main bar,
    // then a thin lane per extra one under it.
    const lanes = day.lanes > 1 ? day.lanes : 0;
    return `<div class="lu-trk${tall ? " tall" : ""}${lanes ? " laned" : ""}${flag ? " flagged" : ""}${extraCls ? " " + extraCls : ""}"${lanes ? ` style="--lanes:${lanes}"` : ""} role="group" aria-label="${esc(day.aria_label)}" data-day="${day.weekday}">${html}</div>`;
  }

  const scale = (hours, short) =>
    `<div class="lu-scale" aria-hidden="true">${hours.map((h) => `<span style="left:${(h / 24) * 100}%">${cycle === "h12" ? clock(h * 60) : pad2(h) + (short ? "" : ":00")}</span>`).join("")}</div>`;

  // Block start labels for a bar with more than two blocks; twin of
  // start_labels in app/lineups_view.py (same tiers, gap and order).
  const SCALE_TIERS = [36, 40, 44, 48, 52, 56, 60, 64, 68, 72, 76, 80, 84, 88, 92, 96, 108, 120];
  function startLabels(segments) {
    const blocks = (segments || []).filter((s) => s.kind !== "hold");
    if (blocks.length <= 2) return null;
    const longest = new Map();
    blocks.forEach((b) =>
      longest.set(b.start_min, Math.max(longest.get(b.start_min) || 0, b.end_min - b.start_min))
    );
    const mins = [...longest.keys()];
    const order = [...mins].sort((a, b) => longest.get(b) - longest.get(a) || a - b);
    const hide = new Map(mins.map((m) => [m, []]));
    SCALE_TIERS.forEach((w, i) => {
      const kept = [];
      order.forEach((m) => {
        const n = clock(m).length;
        const left = Math.min((m / DAY_MIN) * w, w - n);
        if (kept.every(([a, b]) => left >= b + 0.5 || left + n + 0.5 <= a))
          kept.push([left, left + n]);
        else hide.get(m).push(`h${i}`);
      });
    });
    return mins
      .sort((a, b) => a - b)
      .map((m) => ({
        minute: m,
        pct: pct(m),
        label: clock(m),
        n: clock(m).length,
        hide: hide.get(m).join(" "),
      }));
  }
  function dayScale(day) {
    const starts = startLabels(day.segments);
    if (!starts) return scale([0, 6, 12, 18, 24], true);
    return `<div class="lu-scale st" aria-hidden="true">${starts.map((t) => `<span${t.hide ? ` class="${t.hide}"` : ""} style="--x:${t.pct}%;--n:${t.n}">${esc(t.label)}</span>`).join("")}</div>`;
  }

  function dayPick(d, day, today) {
    const label = `${day.label} · ${day.relative}`;
    const back =
      day.relative !== "today"
        ? `<button type="button" class="lu-dp-label" data-day="${today}" data-display="${esc(d.id)}" title="Showing ${esc(label)}. Click to go back to today">${esc(label)}${ico("x")}</button>`
        : "";
    return `<div class="lu-dpick">${back}<button type="button" class="lu-ibtn sm lu-dp-btn" data-dpick="${esc(d.id)}" aria-haspopup="dialog" aria-expanded="false" aria-label="Pick a day; showing ${esc(label)}" title="Pick a day">${ico("cal")}</button></div>`;
  }

  function dayPop(d, selected, today) {
    const short = (i) => {
      const diff = (i - today + 7) % 7;
      return diff === 0 ? "today" : diff === 1 ? "tmrw" : diff === 6 ? "yday" : "";
    };
    const days = DAYS.map(
      (n, i) =>
        `<button type="button" class="lu-dp-day${i === today ? " is-today" : ""}" data-day="${i}" data-display="${esc(d.id)}" aria-pressed="${i === selected}"${i === selected ? " data-sel" : ""}><b>${n}</b><span>${short(i)}</span></button>`
    ).join("");
    return `<div class="lu-dp-pop" role="dialog" aria-modal="true" aria-label="Pick a day for ${esc(d.name)}"><div class="lu-dp-head"><b>Pick a day</b><button type="button" class="lu-dp-close" data-dp-close title="Close" aria-label="Close">${ico("x")}</button></div><div class="lu-dp-days" role="group">${days}</div><button type="button" class="lu-dp-today" data-day="${today}" data-display="${esc(d.id)}">Today</button></div>`;
  }

  /* ---------------------------------------------------------------- rows */
  function winButton(l) {
    if (!l.window) return "";
    const warn = l.window.overlaps_pause
      ? `<span class="lu-im warn" title="${esc(l.window.pause_title)}" aria-label="Overlaps Quiet hours">${ico("moon")}</span>`
      : "";
    return `<span class="lu-hs-win">${ico("clock")}<button type="button" class="lu-win" data-win-edit="${esc(l.id)}" title="Time window. Click to edit">${esc(l.window.label)}</button>${warn}</span>`;
  }

  function rowState(l) {
    const sep = '<span class="lu-sep-dot">·</span>';
    const w = winButton(l);
    const ws = l.window ? sep : "";
    if (l.status === "live" && l.progress) {
      const p = l.progress;
      let now = "";
      if (l.live_now) {
        const n = l.live_now;
        now = n.in_sync
          ? `${ico("play", "acc")}<span class="lu-hn live" title="On screen now">${esc(n.scheduled_name)}</span>`
          : `<span class="lu-hn q" title="Scheduled, queued: lands ${esc(n.lands || "")}">${esc(n.scheduled_name)}</span>${n.on_screen_name ? `<span class="lu-hn dim" title="Still on screen">${esc(n.on_screen_name)} on screen</span>` : ""}`;
        now = `<span class="lu-hs-now">${now}</span>`;
      }
      // An all-day block that carries on into tomorrow has no end and no bar; only an
      // interruption by quiet hours is said.
      const tail = p.always_on
        ? p.pauses_in_label
          ? `${ws}<span>pauses in <b>${esc(p.pauses_in_label)}</b></span>`
          : p.paused_until_label
            ? `${ws}<span>paused until <b>${esc(p.paused_until_label)}</b></span>`
            : ""
        : `${ws}<span>ends in <b>${esc(p.ends_in_label)}</b></span>`;
      const bar = p.always_on
        ? ""
        : `<span class="lu-hs-bar" role="progressbar" aria-label="Time through this window" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${p.window_pct}"><i style="width:${p.window_pct}%"></i></span>`;
      return `<div class="lu-hs" title="${esc(p.title)}"><span class="lu-hs-line">${w}${tail}</span>${bar}${now}</div>`;
    }
    if (l.status === "live") {
      return `<div class="lu-hs"><span class="lu-hs-line">${w}${ws}<span>${l.kind === "manual" ? "playing now" : "live"}</span></span></div>`;
    }
    // Queued and waiting say why in a few words; the server picks them
    // (app/lineups_view.py _standings), the page only draws them.
    if (l.status === "queued" || l.status === "waiting") {
      const why = l.status_reason
        ? `${ws}<span class="lu-hs-why ${l.status === "queued" ? "q" : "w"}">${esc(l.status_reason)}</span>`
        : "";
      return `<div class="lu-hs" title="${esc(l.status_title || "")}"><span class="lu-hs-line">${w}${why}</span></div>`;
    }
    if (l.status === "later_today") {
      const title = (l.progress ? l.progress.title : "") || (l.next_run ? l.next_run.note : "");
      return `<div class="lu-hs" title="${esc(title)}"><span class="lu-hs-line">${w}${ws}<span>in <b>${esc(l.progress ? l.progress.starts_in_label : "")}</b></span></span></div>`;
    }
    if (l.status === "off") {
      return `<div class="lu-hs" title="Switched off; nothing runs until it is enabled"><span class="lu-hs-line">${w}${ws}<span>off</span></span></div>`;
    }
    if (l.kind === "manual") {
      return '<div class="lu-hs" title="Runs by hand or on a tap; no schedule"><span class="lu-hs-line"><span>by hand or tap</span></span></div>';
    }
    const nr = l.next_run;
    const title = nr ? (nr.held ? nr.note : "Next run " + nr.main) : "";
    return `<div class="lu-hs" title="${esc(title)}"><span class="lu-hs-line">${w}${nr ? `${sep}<span>next ${esc(nr.day_label)}</span>` : ""}</span></div>`;
  }

  function rowChips(l) {
    const plural = (n) => `${n} dashboard${n === 1 ? "" : "s"}`;
    const missing = l.missing_count
      ? im(
          "layers",
          `+${l.missing_count} missing`,
          `${l.missing_count} deleted dashboard${l.missing_count === 1 ? "" : "s"} still in this lineup; remove ${l.missing_count === 1 ? "it" : "them"}`,
          "warn"
        )
      : "";
    if (l.kind === "daily")
      return (
        im(
          "layers",
          "1",
          `1 dashboard: ${l.steps.length ? l.steps[0].name : ""}, pushed once, then held`
        ) + missing
      );
    if (l.kind === "manual")
      return (
        im("layers", l.step_count, plural(l.step_count)) +
        missing +
        im("hand", "by hand", "Moves on a tap or by hand")
      );
    let s = im("layers", l.step_count, plural(l.step_count)) + missing;
    if (l.step_label)
      s += im(
        "timer",
        l.step_label,
        l.priority_mode
          ? `Checks its choices again every ${l.step_label}`
          : l.step_minutes
            ? `Advances every ${l.step_minutes} min`
            : `Advances every ${l.step_label}`
      );
    // A priority lineup never loops through its steps, so it has no cycle.
    if (l.kind === "cycle" && l.cycle_label && !l.priority_mode)
      s += im("span", l.cycle_label, `Full cycle ${l.cycle_label}`, "opt");
    return s;
  }

  function dayTiles(l, ui) {
    const flash = ui && ui.dayFlash ? ui.dayFlash(l.id) : null;
    const tiles = LETTER.map((c, i) => {
      const on = !!l.days[i];
      const edited = l.pending_days && l.pending_days.includes(i);
      const just = flash && flash.day === i ? ` just-${on ? "on" : "off"}` : "";
      return `<button type="button" class="lu-dt${on ? " on" : ""}${i === l.today_index ? " is-today" : ""}${edited ? " is-edited" : ""}${just}" data-toggle-day="${esc(l.id)}:${i}" aria-pressed="${on ? "true" : "false"}" title="${DAYS[i]}: ${on ? "runs. Click to remove" : "off. Click to add"}">${c}</button>`;
    }).join("");
    return `<span class="lu-days" role="group" aria-label="Days ${esc(l.name)} runs">${tiles}</span>`;
  }

  function rowActions(l, assigned) {
    const a = l.actions;
    const icon = { skip: "skip", play: "play", push: "play" }[a.primary] || "play";
    const url = !assigned
      ? ""
      : (a.primary === "push" ? a.fire_url : a.play_url) || a.fire_url || a.play_url || "";
    let menu = "";
    if (a.edit_url) menu += `<a href="${esc(a.edit_url)}">Edit</a>`;
    if (a.duplicate_url)
      menu += `<form method="post" action="${esc(a.duplicate_url)}" class="lu-inline"><button type="submit">Duplicate</button></form>`;
    if (a.export_url) menu += `<a href="${esc(a.export_url)}" download>Export</a>`;
    if (assigned && l.kind === "manual" && a.play_url)
      menu += `<form method="post" action="${esc(a.play_url)}" class="lu-inline"><input type="hidden" name="dir" value="prev"><button type="submit">Step back</button></form>`;
    if (assigned && l.kind === "cycle" && a.fire_url)
      menu += `<form method="post" action="${esc(a.fire_url)}" class="lu-inline"><button type="submit">Push now</button></form>`;
    if (a.toggle_url)
      menu += `<form method="post" action="${esc(a.toggle_url)}" class="lu-inline"><button type="submit">${l.enabled ? "Disable" : "Enable"}</button></form>`;
    if (a.delete_url)
      menu += `<form method="post" action="${esc(a.delete_url)}" class="lu-inline" data-confirm="Delete ${esc(l.name)}?"><button type="submit" class="danger">Delete</button></form>`;
    return (
      `<div class="lu-row-actions">${assigned ? `<form method="post" action="${esc(url)}" class="lu-inline"><button class="lu-ibtn${l.status === "live" ? " is-primary" : ""}" type="submit" title="${esc(a.primary_label)}" aria-label="${esc(a.primary_label)}"${url ? "" : " disabled"}>${ico(icon)}</button></form>` : a.edit_url ? `<a href="${esc(a.edit_url)}" class="lu-assign">Assign</a>` : ""}` +
      `<details class="lu-more"><summary title="More" aria-label="More actions for ${esc(l.name)}">${ico("dots")}</summary><div class="lu-more-menu">${menu}</div></details></div>`
    );
  }

  // The little zoom icon over a thumbnail's top right corner; what is "step:<lineup>:<index>"
  // or "head:<display>" (macro zoom_btn in templates/_lineups.html).
  function zoomBtn(what, label, preview = false) {
    return `<button type="button" class="lu-zoom" data-zoom="${esc(what)}"${preview ? ' data-fk="ds-zoom"' : ""} aria-haspopup="dialog" aria-label="${esc(label)}" title="${esc(label)}">${ico("zoom")}</button>`;
  }

  // The gear beside the zoom icon that opens a step's dashboard in its editor
  // (macro tile_gear in templates/_lineups.html).
  function tileGear(l, s) {
    const label = `Edit ${s.name}`;
    return `<a class="lu-tile-gear" href="${esc(dashboardUrl(s.dashboard_id))}" data-gear="step:${esc(l.id)}:${s.index}" aria-label="${esc(label)}" title="${esc(label)}">${ico("gear")}</a>`;
  }

  // ``ui.itemChoice(d, l, s)`` is the item the person picked with the arrows on this step
  // (lineups.js), or null: {key, idx, state: "loading" | "ready" | "error" | "busy", thumb_url}.
  // The lineup editor (deck_editor.js) draws its dashboards with this too and adds, all
  // optional: ``ui.stepKey(s)`` (data-step), ``ui.stepClass(s)`` and ``ui.stepAttrs(s)`` on
  // the step, ``ui.tileExtra(s)`` inside the tile, ``ui.captionExtra(s)`` in the caption,
  // ``ui.pushOverlay === false`` (Push now lives elsewhere; the arrows stay),
  // ``ui.editGear === false`` (no gear to the dashboard's editor on the tile).
  // A tile is a stack with a ×N badge when the dashboard lists more than one item, or a
  // "random" (or ×N) badge when it draws one at random.
  /* A step's conditions in words, the twin of _condition_words / _condition_chip in
     app/deck_routes.py (the lineup editor draws unsaved ones). ``names`` maps an
     entity id to Home Assistant's friendly name. */
  const entityWords = (id) => {
    const w = String(id || "")
      .replace(/^[^.]*\./, "")
      .replace(/_/g, " ")
      .trim();
    return w ? w.charAt(0).toUpperCase() + w.slice(1) : String(id || "");
  };
  const VERB = {
    "==": "is",
    "!=": "is not",
    ">": "is above",
    "<": "is below",
    ">=": "is at least",
    "<=": "is at most",
  };
  const SUN = {
    before_sunrise: "it is before sunrise",
    after_sunset: "it is after sunset",
    is_day: "it is daytime",
    is_night: "it is night",
  };
  function condWords(c, names) {
    const op = c.operator;
    if (c.source_kind === "ha_entity") {
      const name = (names && names[c.source_id]) || entityWords(c.source_id);
      if (op === "in") {
        const v = (c.value || []).map(String);
        return `${name} is ${v.length > 1 ? `${v.slice(0, -1).join(", ")} or ${v[v.length - 1]}` : v.join("")}`;
      }
      if (op === "present_within_seconds") return `${name} has changed recently`;
      return `${name} ${VERB[op] || op} ${c.value}`;
    }
    if (c.source_kind === "time_window") {
      const v = c.value || {};
      return `the time is ${v.start_local || "?"}\u2013${v.end_local || "?"}`;
    }
    if (c.source_kind === "sun") return SUN[op] || "the sun condition passes";
    return "its conditions pass";
  }
  function condChip(conds, names) {
    const words = (conds || []).map((c) => condWords(c, names));
    if (!words.length) return { label: "", title: "" };
    const more = words.length > 1 ? ` +${words.length - 1} more` : "";
    return {
      label: `Only while ${words[0]}${more}`,
      title: `Shows only while ${words.join(" and ")}.`,
    };
  }

  // Which dashboards of a priority lineup can ever show. Mirrors
  // app/lineup_reach.py (the Lineups page's view-model); change both together.
  // A dashboard always passes when it has no conditions, or only time windows
  // that cover every minute of the lineup's window on every day it runs.
  const minutesOf = (hhmm) => {
    const m = /^(\d{1,2}):(\d{2})$/.exec(String(hhmm));
    if (!m) throw new Error("bad time");
    return Number(m[1]) * 60 + Number(m[2]);
  };
  const inWindow = (m, a, b) => (a === b ? m === a : a < b ? a <= m && m <= b : m >= a || m <= b);
  function covers(c, start, end, days) {
    const v = c && c.value;
    if (!c || c.source_kind !== "time_window" || !v || typeof v !== "object") return false;
    let s, e, a, b;
    try {
      s = minutesOf(v.start_local === undefined ? "00:00" : v.start_local);
      e = minutesOf(v.end_local === undefined ? "23:59" : v.end_local);
      a = minutesOf(start || "00:00");
      b = end == null || end === "" || end === "24:00" ? DAY_MIN - 1 : minutesOf(end);
    } catch {
      return false;
    }
    const condDays = new Set(
      (v.days_of_week && v.days_of_week.length ? v.days_of_week : [0, 1, 2, 3, 4, 5, 6]).map(Number)
    );
    const stop = b > a ? b + 1 : b === a ? a + DAY_MIN : b + DAY_MIN + 1;
    const run = days && days.length ? [...new Set(days)] : [0, 1, 2, 3, 4, 5, 6];
    for (const day of run) {
      for (let t = a; t < stop; t++) {
        if (!condDays.has((day + Math.floor(t / DAY_MIN)) % 7)) return false;
        if (!inWindow(t % DAY_MIN, s, e)) return false;
      }
    }
    return true;
  }
  function alwaysPasses(conds, start, end, days) {
    return (conds || []).every((c) => covers(c, start, end, days));
  }
  // Per dashboard, the index of the earlier one that always wins first (-1: none).
  function blockers(always) {
    const first = always.indexOf(true);
    return always.map((_, i) => (first >= 0 && i > first ? first : -1));
  }
  // Per dashboard of a lineup shown in turn, whether its turn comes only after
  // the window (minutes) has ended. Mirrors out_of_time in app/lineup_reach.py:
  // one whose conditions fail gives its turn to the next that passes, so a late
  // one may still show unless one before it needs nothing the late one doesn't.
  function outOfTime(minutes, window, conditions) {
    let total = 0;
    const starts = minutes.map((m) => (total += m) - m);
    const last = Math.max(0, starts.filter((s) => s < window).length - 1);
    return starts.map(
      (s, i) =>
        s >= window &&
        conditions.slice(last, i).some((needs) => needs.every((c) => conditions[i].includes(c)))
    );
  }
  const lateTitle = (end) => `The lineup ends at ${clock(end, true)}, before its turn.`;
  const ordinalOf = (n) =>
    n + (n % 100 >= 10 && n % 100 <= 20 ? "th" : { 1: "st", 2: "nd", 3: "rd" }[n % 10] || "th");
  function neverTitle(name, index, conditional) {
    return `${name} (${ordinalOf(index + 1)}) ${conditional ? "always passes while this lineup runs" : "has no conditions"}, so it always wins first.`;
  }

  function stepHtml(d, l, s, ui) {
    const choice = (ui && ui.itemChoice && ui.itemChoice(d, l, s)) || null;
    const canPush = !!(d.id && l.actions.push_step_url && !s.missing && !s.off_display);
    const draw = !!s.draw_items;
    const canPick = canPush && (!!s.pick_items || draw) && !!l.actions.step_item_url;
    const picked = choice && choice.state === "ready" ? choice.thumb_url : "";
    const cls = s.next
      ? "is-next"
      : s.current && !s.on_screen && s.pill
        ? "is-waiting"
        : s.on_screen
          ? "is-now"
          : "";
    const pill = s.pill
      ? `<span class="lu-pill p-${esc(s.pill.kind)}" title="${esc(s.pill.title)}">${s.pill.kind === "now" ? ico("play") : ""}${esc(s.pill.label)}</span>`
      : "";
    const push =
      canPush && !(ui && ui.pushOverlay === false)
        ? `<form method="post" action="${esc(l.actions.push_step_url)}" class="lu-push-form"><input type="hidden" name="index" value="${s.index}"><input type="hidden" name="display_id" value="${esc(d.id)}"><input type="hidden" name="page_id" value="${esc(s.dashboard_id)}"><input type="hidden" name="composition_digest" value="${esc(choice ? "" : s.composition_digest || "")}">${choice ? `<input type="hidden" name="item" value="${esc(choice.key)}">` : ""}<button type="submit" class="lu-push-ov" data-push="${esc(l.id)}:${s.index}" title="${esc(s.push_title)}" aria-label="${esc(s.push_title)}"><i>${ico("send")}</i><span>Push now</span></button></form>`
        : "";
    // (The editor names them: s.item_noun "photo", s.draw_label "Draw another".)
    const noun = s.item_noun || "item";
    const prevLabel = draw ? "Previous picture" : `Previous ${noun}`;
    const nextLabel = draw ? s.draw_label || "Draw the next picture" : `Next ${noun}`;
    const items = canPick
      ? `<span class="lu-items" role="group" aria-label="${draw ? `Draw another ${esc(s.name)} picture` : `Choose which ${esc(s.name)} item to push`}"><button type="button" class="lu-it" data-item="${esc(l.id)}:${s.index}:-1"${ui?.preview ? ' data-fk="ds-prev"' : ""} aria-label="${esc(prevLabel)}" title="${esc(prevLabel)}"${draw && !choice ? " disabled" : ""}>${ico("chevl")}</button><span class="lu-it-pos" aria-hidden="true">${choice && !draw ? `${choice.idx + 1}/${choice.count || s.items.length}` : ""}</span><button type="button" class="lu-it" data-item="${esc(l.id)}:${s.index}:1"${ui?.preview ? ' data-fk="ds-next"' : ""} aria-label="${esc(nextLabel)}" title="${esc(nextLabel)}">${ico("chev")}</button></span>`
      : "";
    // A widget that draws a random photo is a collection too: it stacks, and says
    // "random" when it can't say how many it draws from.
    const drawN = draw ? Number(s.draw_count) || 0 : 0;
    const stacked = s.item_count > 1 || draw || !!s.stacked;
    const orderIcon = s.order_icon
      ? `<i class="ph ph-${esc(s.order_icon)}" aria-hidden="true"></i>`
      : "";
    const drawTitle =
      s.order_title ||
      (drawN > 1 ? `Draws one of ${drawN} at random` : "A random one each time it is sent");
    const count =
      s.item_count > 1 && !draw
        ? ui?.preview
          ? `<span class="lu-count" aria-label="${s.item_count} items">${orderIcon}×${s.item_count}</span>`
          : `<button type="button" class="lu-count" data-peek="${esc(l.id)}:${s.index}" aria-haspopup="dialog" aria-expanded="false" title="${s.order_title ? esc(s.order_title) + ". " : ""}${s.item_count} items in this step. Show them">${orderIcon}×${s.item_count}</button>`
        : draw
          ? `<span class="lu-count is-draw" title="${esc(drawTitle)}" role="img" aria-label="${esc(drawTitle)}${s.order_title && drawN > 1 ? `, ${drawN} items` : ""}">${orderIcon}${drawN > 1 ? `×${drawN}` : s.order_icon ? "" : "random"}</span>`
          : "";
    const hook = (name) => (ui && ui[name] ? ui[name](s, l, d) || "" : "");
    // The zoom icon shows when there is a picture to zoom. A surface whose tiles carry a
    // full-cover button (the lineup editor) sets ``zoomBeside``: inside the thumbnail the
    // icon shares its stacking layer and ends up under that button.
    const zoomOk = !!(s.thumb_url || picked) && !s.missing && !s.off_display;
    const gear = !s.missing && !(ui && ui.editGear === false) ? tileGear(l, s) : "";
    // A conditional step says when it shows, in words (cond_label from the
    // server, or condChip in the editor); the last step of a priority lineup with
    // none is its fallback. "ok" / "no": its conditions pass or fail right now.
    // While a priority lineup runs, a step not on screen says why instead
    // (s.reason); one an earlier step always beats says it never shows.
    const condCls = s.cond_ok === true ? " ok" : s.cond_ok === false ? " no" : "";
    const why = s.reason ? `${s.reason}. ` : "";
    const cond =
      (s.cond_label
        ? `<span class="lu-cond${condCls}" title="${esc(why + (s.cond_title || s.cond_label))}">${ico("funnel")}<span>${esc(s.reason || s.cond_label)}</span></span>`
        : s.fallback
          ? `<span class="lu-cond fb" title="${esc(why)}Shows when none of the dashboards before it can">Fallback</span>`
          : "") +
      (s.never
        ? `<span class="lu-never" title="${esc(s.never_title)}">${ico("warn")}Never shows</span>`
        : "");
    const funnel =
      s.conditional && !s.cond_label
        ? ` <span title="Shows only while its conditions pass">${ico("funnel")}</span>`
        : "";
    const off = s.off_display
      ? `<span class="lu-step-off" title="${esc(s.off_display_note)}">Not on this display</span>${
          d.id && l.actions.bind_url
            ? `<button type="button" class="lu-bind" data-bind="${esc(l.id)}:${s.index}" title="${esc(s.off_display_note)}. Bind it to ${esc(d.name)} too so it can show here.">Bind to ${esc(d.name)}</button>`
            : ""
        }`
      : "";
    const sep =
      s.separator === "arrow"
        ? `<span class="lu-sep" aria-hidden="true">${ico("chev")}</span>`
        : s.separator === "loop"
          ? `<span class="lu-sep loop" title="Loops back to ${esc(l.steps[0].name)}">${ico("loop")}</span>`
          : s.separator === "else"
            ? `<span class="lu-sep else" title="If it can't show, the next one">otherwise</span>`
            : "";
    const tile = `<span class="lu-tile${stacked ? " stacked" : ""}${canPick ? " has-items" : ""}${choice && choice.state === "loading" ? " is-loading" : ""}${choice && (choice.state === "error" || choice.state === "busy") ? " is-itemfail" : ""}">${thumb(s.name, picked || s.thumb_url, s.aspect, d.orientation || s.orientation, s.missing ? "missing" : s.off_display ? "offdisplay" : "", null, false, d, (zoomOk && !(ui && ui.zoomBeside) ? zoomBtn(`step:${l.id}:${s.index}`, `Zoom ${s.name}${ui?.preview ? " preview" : ""}`, ui?.preview) : "") + (ui?.zoomBeside ? "" : gear))}<span class="lu-scrim" aria-hidden="true"></span>${push}${items}<span class="lu-pushed-msg" aria-hidden="true"></span>${count}${zoomOk && ui && ui.zoomBeside ? zoomBtn(`step:${l.id}:${s.index}`, `Zoom ${s.name}${ui?.preview ? " preview" : ""}`, ui?.preview) : ""}${ui?.zoomBeside ? gear : ""}${hook("tileExtra")}</span>`;
    if (ui?.preview) return tile;
    return (
      `<li class="lu-step${cls ? " " + cls : ""}${s.missing ? " is-missing" : ""}${s.off_display ? " is-offdisplay" : ""}${s.never ? " is-never" : ""}${hook("stepClass") ? " " + hook("stepClass") : ""}" data-step="${esc(ui && ui.stepKey ? ui.stepKey(s) : s.index)}"${hook("stepAttrs")}${s.missing ? ' title="This dashboard was deleted; remove it from the lineup"' : s.off_display ? ` title="${esc(s.off_display_note)}"` : s.never ? ` title="${esc(s.never_title)}"` : ""}><figure><span class="lu-slot">${pill}</span>` +
      tile +
      `<figcaption><span class="lu-step-name">${esc(s.name)}</span><span class="lu-step-meta">${esc(s.position)}${s.refresh_label ? `<span class="lu-step-refresh" title="${esc(s.refresh_title)}"><i class="ph ph-arrows-clockwise" aria-hidden="true"></i>${esc(s.refresh_label)}</span>` : ""}${funnel}</span>${cond}${off}${hook("captionExtra")}</figcaption></figure>${sep}</li>`
    );
  }

  const STATE_CLS = {
    live: "is-live",
    queued: "is-queued",
    waiting: "is-off is-waiting",
    later_today: "is-later",
    not_today: "is-off",
    off: "is-off is-disabled",
  };
  const TAG_CLS = {
    live: "live",
    queued: "queued",
    waiting: "wait",
    later_today: "later",
    not_today: "off",
    off: "off",
  };

  // Dashboards whose turn never comes, with the time that fits them all. Unsaved
  // times would change that time, so the button waits for them to be saved.
  function lateHtml(l) {
    if (!l.late) return "";
    const fix =
      l.late.fit_minutes && l.actions.fit_url && !l.pending
        ? ` <button type="button" class="lu-fit" data-fit="${esc(l.id)}">${esc(l.late.fit_label)}</button>`
        : "";
    return `<span class="lu-row-late">${ico("warn")}<span>${esc(l.late.note)}${fix}</span></span>`;
  }

  // A lineup on several displays draws once per display; the first copy keeps
  // the plain id, the others add the display (ui.seen is reset per draw).
  function row(d, l, ui) {
    let uid = l.id;
    if (ui && ui.seen) {
      if (ui.seen.has(l.id)) uid = `${l.id}--${d.id}`;
      ui.seen.add(l.id);
    }
    const isNew = !!(ui && ui.isNew && ui.isNew(l));
    const folded = !isNew && (ui && ui.folded ? ui.folded(l) : l.folded);
    const rowErr = ui && ui.rowError ? ui.rowError(l) : "";
    const edot = l.pending ? '<i class="lu-edot" title="Unsaved change"></i>' : "";
    const meta = `${l.window ? dayTiles(l, ui) : ""}${rowChips(l)}`;
    return (
      `<li class="lu-row ${STATE_CLS[l.status] || "is-off"}${folded ? " is-folded" : ""}${isNew ? " is-new" : ""}" id="lu-row-${esc(uid)}" data-lineup="${esc(l.id)}" data-display="${esc(d.id)}" data-kind="${esc(l.kind)}" data-status="${esc(l.status)}">` +
      `<div class="lu-row-head"><span class="lu-row-tag"><span class="lu-tag-st ${TAG_CLS[l.status] || "off"}">${l.status === "live" ? '<i class="lu-dot pulse"></i>' : ""}${esc(l.status_label)}</span></span>` +
      `<div class="lu-row-title"><span class="lu-row-name"><button type="button" class="lu-name" data-name-edit="${esc(l.id)}" title="Rename. Click to edit">${esc(l.name)}</button>${l.actions.edit_url ? `<a class="lu-gear lu-row-gear" href="${esc(l.actions.edit_url)}" data-gear="lineup:${esc(l.id)}" aria-label="Edit ${esc(l.name)}" title="Edit ${esc(l.name)}">${ico("gear")}</a>` : ""}${edot}</span><span class="lu-row-meta" title="${esc(l.mode_label)}, ${esc(l.days_text)}">${meta}</span>${(l.warnings || []).map((w) => `<span class="lu-row-warning">${ico("info")}${esc(w)}</span>`).join("")}${l.display_removed ? `<span class="lu-row-warning">${ico("info")}Display removed</span>` : ""}${lateHtml(l)}${rowErr ? `<span class="lu-row-err" role="alert">${ico("info")}${esc(rowErr)}</span>` : ""}</div>` +
      `<div class="lu-row-state">${rowState(l)}</div>${rowActions(l, d.id)}` +
      `<button class="lu-fold" type="button" aria-expanded="${folded ? "false" : "true"}" aria-controls="lu-body-${esc(uid)}" aria-label="${esc(l.name)}: show or hide dashboards" data-fold="${esc(l.id)}">${ico("caret")}</button></div>` +
      `<div class="lu-row-body" id="lu-body-${esc(uid)}">${l.off_why ? `<span class="lu-off-why" title="${esc(l.off_why.title)}">${ico("info")}${esc(l.off_why.label)}</span>` : ""}<div class="lu-strip-scroll" tabindex="0" role="region" aria-label="Dashboards in ${esc(l.name)}; scrolls sideways"><ol class="lu-strip${l.status === "live" ? " has-now" : ""} ${d.orientation || "l"}">${l.steps.map((s) => stepHtml(d, l, s, ui)).join("")}</ol></div></div></li>`
    );
  }

  /* ---------------------------------------------------------------- display */
  // The new-lineup page, started on this display (the + beside its fold chevron).
  const newLineupUrl = (id) =>
    `${window.TESSERAE_URL_PREFIX || ""}/decks/new?display=${encodeURIComponent(id)}`;
  const dashboardUrl = (id) =>
    `${window.TESSERAE_URL_PREFIX || ""}/pages/${encodeURIComponent(id)}`;

  function header(vm, d, ui) {
    const op = d.on_screen;
    const editable =
      ui && ui.barReadOnly
        ? []
        : d.lineups
            .filter((l) => l.window && l.window.editable && !l.window.wraps && l.enabled)
            .map((l) => l.id);
    const linkIcon = { connected: "signal", sleeps: "clock" }[d.link.mode] || "info";
    const fr = op ? null : d.frame;
    const ph = d.placeholder;
    const qt = d.queued_thumb;
    const phIcon = { delivering: "send", unavailable: "info" };
    const delivering = !!ph && ph.state === "delivering";
    const zoomH = zoomBtn(`head:${d.id}`, `Zoom what ${d.name} is showing`);
    const thumbHtml =
      op && !delivering
        ? thumb(
            op.name,
            op.thumb_url,
            op.aspect,
            op.orientation,
            "",
            null,
            vm.displays[0]?.id === d.id,
            d,
            op.thumb_url ? zoomH : ""
          )
        : fr && fr.thumb_url
          ? thumb(
              fr.label,
              fr.thumb_url,
              `${d.width || 16}/${d.height || 10}`,
              d.orientation,
              "",
              fr.title,
              vm.displays[0]?.id === d.id,
              d,
              zoomH
            )
          : `<span class="thumb-frame lu-thumb ${d.orientation || "l"} empty note-${esc(ph.state)}" style="--ar:${d.width || 16}/${d.height || 10};--arw:${d.width || 16};--arh:${d.height || 10}" role="img" aria-label="${esc(ph.title)}" title="${esc(ph.title)}"><span class="lu-thumb-note">${ico(phIcon[ph.state] || "screen")}<b>${esc(ph.label)}</b>${ph.sub ? `<small>${esc(ph.sub)}</small>` : ""}</span></span>`;
    let tags = d.link.label
      ? `<span class="lu-im" title="${esc(d.link.title)}">${ico(linkIcon)}<span>${esc(d.link.label)}</span></span>`
      : "";
    if (d.size_label)
      tags += `<span class="lu-im" title="${esc(d.spec)}">${ico(d.orientation === "p" ? "portrait" : "landscape")}<span>${esc(d.size_label)}</span></span>`;
    if (d.pause)
      tags += `<span class="lu-im" title="${esc(d.pause.title)}">${ico("moon")}<span>${esc(d.pause.label)}</span></span>`;
    tags += `<span class="lu-im" title="${esc(d.refreshes_title)}">${ico("refresh")}<span>${d.refreshes_today}</span></span>`;
    const show = op
      ? `<p class="lu-show ${d.in_sync ? "sync" : "queued"}" title="${esc(d.show_title)}"><i class="lu-sdot" aria-hidden="true" title="${esc(d.status_title || d.show_title)}"></i><span class="lu-sr-only">${d.in_sync ? "Synced" : "Waiting to land"}</span><span class="k">Showing</span>${op.missing ? `<b>${esc(op.name)}</b>` : `<a href="${esc(dashboardUrl(op.dashboard_id))}">${esc(op.name)}</a>`}${d.show_lineup_url ? `<span class="k">from <a href="${esc(d.show_lineup_url)}">${esc(d.show_lineup_name)}</a></span>` : ""}${d.show_suffix ? `<span class="k">${esc(d.show_suffix)}</span>` : ""}</p>`
      : fr
        ? `<p class="lu-show frame" title="${esc(d.show_title)}"><i class="lu-sdot" aria-hidden="true"></i><span class="k">Showing</span><b>${esc(fr.label)}</b>${fr.since ? `<span class="k">since ${esc(fr.since)}</span>` : ""}</p>`
        : d.nothing_sent
          ? `<p class="lu-show unknown" title="${esc(d.show_title)}"><i class="lu-sdot" aria-hidden="true"></i><b>Nothing sent yet</b></p>`
          : `<p class="lu-show unknown" title="${esc(d.show_title)}"><i class="lu-sdot" aria-hidden="true"></i><span class="k">Showing</span><b>unknown</b>${d.show_note ? `<span class="k">${esc(d.show_note)}</span>` : ""}</p>`;
    const nl = d.next_line;
    const before = nl.before_parts?.length
      ? nl.before_parts
          .map((part) =>
            part.dashboard_id
              ? `<a href="${esc(dashboardUrl(part.dashboard_id))}">${esc(part.text)}</a>`
              : esc(part.text)
          )
          .join("")
      : esc(nl.before);
    const next = `<p class="lu-nextl" title="${esc(nl.title)}">${before}${nl.at ? ` <b>${esc(nl.at)}</b>` : ""}${nl.after ? ` ${esc(nl.after)}` : ""}</p>`;
    const collapsed = ui && ui.collapsed ? ui.collapsed(d) : false;
    const showBar = !(ui && ui.view === "timeline");
    const today = showBar
      ? `<div class="lu-today"><div class="lu-today-bar">${dayTrack(d, d.day, editable)}${dayScale(d.day)}</div>${dayPick(d, d.day, vm.now.weekday)}</div>`
      : "";
    return (
      `<header class="lu-ds-hdr"><figure class="lu-now-thumb" title="${esc(delivering ? ph.title : op ? `On screen: ${op.name}` : fr ? fr.title : ph.title)}">${qt ? `<span class="lu-now-wrap">${thumbHtml}<span class="lu-qthumb" role="group" aria-label="${esc(qt.title)}" title="${esc(qt.title)}">${thumb(qt.name, qt.thumb_url, qt.aspect, qt.orientation, "", null, false, d)}<span class="lu-qtag">${ico("clock")}<span>${esc(qt.label)}</span></span></span></span>` : thumbHtml}</figure>` +
      `<div class="lu-ds-name-row"><div class="lu-ds-title"><h2>${esc(d.name)}</h2>${d.settings_url ? `<a class="lu-gear" href="${esc(d.settings_url)}" title="${esc(d.name)} settings" aria-label="${esc(d.name)} settings">${ico("gear")}</a>` : ""}</div><span class="lu-ds-tags">${tags}</span></div>` +
      `<div class="lu-ds-state">${show}${next}</div>${today}` +
      `<span class="lu-ds-ctl"><a class="lu-ibtn lu-ds-add" href="${esc(newLineupUrl(d.id))}" aria-label="New lineup for ${esc(d.name)}" title="New lineup for ${esc(d.name)}">${ico("plus")}</a><button class="lu-fold lu-ds-fold" type="button" data-collapse="${esc(d.id)}" aria-expanded="${collapsed ? "false" : "true"}" aria-controls="lu-dsb-${esc(d.id)}" aria-label="${esc(d.name)}: collapse or expand">${ico("caret")}</button></span></header>`
    );
  }

  function display(vm, d, ui) {
    const collapsed = ui && ui.collapsed ? ui.collapsed(d) : false;
    const lineups = ui && ui.order ? ui.order(d.lineups) : d.lineups;
    let body = "";
    if (!collapsed) {
      if (ui && ui.view === "timeline") body = `<div class="lu-sched">${timeline(vm, d, ui)}</div>`;
      else if (d.lineups.length && !lineups.length && ui && ui.scopeEmpty)
        body = `<div class="lu-sched">${ui.scopeEmpty(d)}</div>`;
      else if (d.lineups.length)
        body = `<div class="lu-sched"><ol class="lu-rows">${lineups.map((l) => row(d, l, ui)).join("")}</ol></div>`;
      else
        body = '<div class="lu-sched"><p class="lu-none">No lineups on this display yet.</p></div>';
    }
    const pending = ui && ui.pendingBar ? ui.pendingBar(d) : "";
    // Under a collapsed card on a phone: how many lineups the card holds, and a
    // wide target to open it (templates/_lineups.html draws the same).
    const n = d.lineups.length;
    const more = n
      ? `<button type="button" class="lu-ds-more" data-show-display="${esc(d.id)}" aria-expanded="${collapsed ? "false" : "true"}" aria-controls="lu-dsb-${esc(d.id)}">Show ${n} lineup${n === 1 ? "" : "s"}${ico("caret")}</button>`
      : "";
    return (
      `<section class="lu-ds${collapsed ? " is-collapsed" : ""}" data-display="${esc(d.id)}" id="display-${esc(d.id)}"><div class="lu-ds-card">${header(vm, d, ui)}` +
      `<div class="lu-ds-body" id="lu-dsb-${esc(d.id)}"${collapsed ? " hidden" : ""}>${body}${pending}</div>${more}</div></section>`
    );
  }

  // Today | All with nothing left to show on a display.
  function scopeEmpty(d) {
    const day = d.day || {};
    const when = !day.relative || day.relative === "today" ? "today" : day.label || "that day";
    return `<p class="lu-none lu-scope-empty">Nothing scheduled for ${esc(when)}. <button type="button" class="lu-btn-ghost sm" data-scope="all">Show all</button></p>`;
  }

  function unassigned(vm, ui) {
    const lineups = ui && ui.order ? ui.order(vm.unassigned) : vm.unassigned;
    return [false, true]
      .map((removed) => {
        const group = lineups.filter((l) => !!l.display_removed === removed);
        if (!group.length) return "";
        const name = removed ? "Display removed" : "Not on a display yet";
        const d = { id: "", orientation: "l", name };
        return `<section class="lu-ds lu-ds--orphans" data-display=""><div class="lu-ds-card"><header class="lu-ds-hdr lu-ds-hdr--plain"><div class="lu-ds-name-row"><h2>${name}</h2><span class="lu-ds-tags"><span class="lu-im">${ico("info")}<span>Pick a display in the editor to schedule these</span></span></span></div></header><div class="lu-ds-body"><div class="lu-sched"><ol class="lu-rows">${group.map((l) => row(d, l, ui)).join("")}</ol></div></div></div></section>`;
      })
      .join("");
  }

  function pendingBar(d, count, msg, err) {
    if (!count && !msg) return "";
    const m = msg
      ? `<span class="lu-pend-msg${err ? " err" : ""}">${ico("info")}${esc(msg)}</span>`
      : "";
    const c = count
      ? `<span class="lu-pend-count"><i class="lu-edot"></i>${count} unsaved change${count > 1 ? "s" : ""}</span><button type="button" class="lu-btn-ghost sm" data-undo="${esc(d.id)}">Undo</button><button type="button" class="lu-btn-save" data-save="${esc(d.id)}">Save</button>`
      : "";
    return `<div class="lu-pending" role="status">${m}${c}</div>`;
  }

  /* ---------------------------------------------------------------- peek */
  function peek(d, l, s) {
    // A viewer: items are chosen with the arrows on the tile or in the lightbox.
    const n = s.item_count;
    const items = [];
    for (let k = 0; k < n; k++) {
      const it = (s.items || [])[k];
      const label = it && it.label ? it.label : `${s.name} ${k + 1} of ${n}`;
      // An item that can be chosen but has no picture of its own draws
      // its initial, never the step's picture standing in for it.
      const url = it && it.key ? it.thumb_url : (it && it.thumb_url) || s.thumb_url;
      items.push(
        `<li class="lu-pk-item">${thumb(s.name, url, s.aspect, d.orientation || s.orientation, s.item_fit ? "it fit thumb-frame--letterbox" : "it", label, false, d)}` +
          "</li>"
      );
    }
    return `<div class="lu-peek" role="dialog" aria-modal="true" aria-label="${esc(s.name)}: ${n} items"><div class="lu-peek-head"><b>${esc(s.name)}</b><span class="lu-mono">${n} items · one per visit</span><button type="button" class="lu-ibtn" data-peek-close title="Close" aria-label="Close">${ico("x")}</button></div><ol class="lu-peek-grid ${d.orientation || "l"}">${items.join("")}</ol></div>`;
  }

  /* ---------------------------------------------------------------- timeline */
  // The week as a grid: one row per day (Mon-Sun), each a rounded rod with
  // Quiet hours, lineup blocks and the stretches where a frame is held. A
  // row is folded to that rod; opened, every block shows its steps as
  // thumbnails at their advance times, with the now and next marks on
  // today. lineups.js places the thumbnails (fit) and toggles rows.
  // "holds Night sky · from Tue": what a held stretch keeps on the panel,
  // and the day it began when it was carried over midnight. Older
  // view-models without ``carried`` fall back to the segment's title.
  const HOLD_RE = /keeps (.+) on the panel/;
  function holdLabel(d, day, s) {
    const m = HOLD_RE.exec(s.title || "");
    const what = (s.carried && s.carried.name) || (m ? m[1] : "");
    if (!what) return "";
    let from = s.from_day_label || "";
    if (!from && s.from_prev_day === undefined && s.start_min === 0) {
      const prev = d.week[(day.weekday + 6) % 7];
      from = prev ? prev.label : "";
    }
    return `holds ${what}${from ? ` · from ${from}` : ""}`;
  }

  // A block whose refreshes all show one dashboard draws one thumbnail with
  // a "×N updates" badge instead of N identical pictures; the refresh times
  // move into the tooltip (first six, then "+N more"). A block with a single
  // refresh, or with two or more different dashboards, keeps one thumb per
  // refresh.
  const stepKey = (st) => st.dashboard_id || `${st.name}\0${st.thumb_url}`;
  const sameDashboard = (steps) =>
    steps.length > 1 && steps.every((st) => stepKey(st) === stepKey(steps[0]));
  function collapsedStep(steps, total) {
    const times = steps.slice(0, 6).map((st) => clock(st.minute));
    const more = total - times.length;
    const roles = steps.map((st) => st.role);
    const role = ["now", "waiting", "next"].find((r) => roles.includes(r)) || "";
    return {
      ...steps[0],
      role,
      title: `${steps[0].name}, updates at ${times.join(", ")}${more > 0 ? `, +${more} more` : ""}`,
    };
  }

  // Each advance in a block: the segment's ``steps`` (name, time, current,
  // next) when the view-model has them, else its lane points.
  function blockSteps(s, l) {
    const roles = Object.fromEntries((s.points || []).map((pt) => [pt.minute, pt.role || ""]));
    if (Array.isArray(s.steps)) {
      return s.steps.map((st) => {
        const role = roles[st.at_min] || (st.current ? "now" : st.next ? "next" : "");
        return {
          minute: st.at_min,
          dashboard_id: st.dashboard_id,
          name: st.name,
          thumb_url: st.thumb_url,
          aspect: st.aspect,
          role,
        };
      });
    }
    return (s.points || [])
      .map((pt) => {
        const st = l ? l.steps[pt.step_index] : null;
        return st
          ? {
              minute: pt.minute,
              name: st.name,
              thumb_url: st.thumb_url,
              aspect: st.aspect,
              role: pt.role || "",
            }
          : null;
      })
      .filter(Boolean);
  }

  // One day of the week grid. Blocks are the same draggable .lu-blk as the
  // day bar (lineups.js drives both); an opened row grows and every block
  // shows its steps as thumbnails (placed by lineups.js), today's live block
  // its next advance. Holds are a quiet arrow on the rod, labelled in open
  // rows; a single push is a dot.
  function weekRow(vm, d, day, open, sel, editableIds) {
    const i = day.weekday;
    const byId = Object.fromEntries(d.lineups.map((l) => [l.id, l]));
    const orient = d.orientation || "l";
    const nowAbs =
      day.is_today && day.now_min !== null && day.now_min !== undefined ? day.now_min : null;
    let html = "";
    day.segments.forEach((s, k) => {
      const hold = s.kind === "hold";
      const push = s.kind === "push";
      if (hold) {
        html += `<div class="lu-blk hold${s.live ? " live" : ""}" style="${blkStyle(s)}" data-lineup="${esc(s.lineup_id)}" data-display="${esc(d.id)}" title="${esc(s.title)}"></div>`;
        if (s.end_min - s.start_min >= 20) {
          const past = nowAbs !== null && nowAbs >= s.start_min;
          const acc = s.is_current || s.live;
          html += `<i class="lu-harrow${past ? "" : " dash"}${acc ? " acc" : ""}" style="left:calc(${s.left_pct}% + 2px);width:calc(${s.width_pct}% - 6px)" role="img" aria-label="${esc(s.title)}" title="${esc(s.title)}"></i>`;
          const lab = holdLabel(d, day, s);
          if (lab) {
            const c = s.carried;
            const pic = c
              ? thumb(c.name, c.thumb_url, c.aspect, c.orientation || orient, "", null, false, d)
              : "";
            html += `<span class="lu-wb-hold" data-hw="${s.width_pct}" style="left:calc(${s.left_pct}% + ${s.from_prev_day ? 24 : 8}px)">${pic}<span>${esc(lab)}</span></span>`;
          }
        }
        return;
      }
      const ed = editableIds.includes(s.lineup_id);
      const cls = [
        "lu-blk",
        push ? "push" : "",
        s.live ? "live" : "",
        s.planned ? "plan" : "",
        s.lane ? "ln" : "",
        s.state && !s.live ? "st-" + s.state : "",
        open && !push ? "open" : "",
        thin(s) ? "is-thin" : "",
        thin(s) && growsRight(day.segments, k) ? "grow-r" : "",
      ]
        .filter(Boolean)
        .join(" ");
      const edAttr = ed ? " data-edit" : "";
      const role = push
        ? ""
        : ` tabindex="0" role="button" aria-expanded="${open}" aria-label="${esc(s.title)}. Enter shows or hides this day's dashboards${ed ? "; arrow keys move it, Shift+arrows resize it" : ""}"`;
      let inner =
        ed && !push
          ? '<i class="lu-h" data-h="l" aria-hidden="true"></i><i class="lu-h" data-h="r" aria-hidden="true"></i>'
          : "";
      if (!push) {
        const l = byId[s.lineup_id];
        const steps = blockSteps(s, l);
        const span = Math.max(1, s.end_min - s.start_min);
        inner += ticks(s, day);
        const one = sameDashboard(steps);
        const total = Math.max(steps.length, s.steps_total || 0);
        const shown = one ? [collapsedStep(steps, total)] : steps;
        shown.forEach((st, j) => {
          const ttl = st.title || `${st.name} at ${clock(st.minute)}`;
          const aria = one ? ` role="img" aria-label="${esc(ttl)}"` : "";
          inner += `<span class="lu-wb-th${st.role ? " r-" + st.role : ""}" data-j="${j}" data-role="${st.role}" title="${esc(ttl)}"${aria}>${thumb(st.name, st.thumb_url, st.aspect, orient, "", ttl, false, d)}</span>`;
          if (one)
            inner += `<span class="lu-wb-rep" aria-hidden="true" title="${esc(ttl)}">\u00d7${total}<span class="lu-wb-rep-w"> updates</span></span>`;
        });
        steps.forEach((st) => {
          if (st.role === "next" && day.is_today) {
            const x = Math.round(((st.minute - s.start_min) / span) * 10000) / 100;
            inner += `<i class="lu-tnext" style="left:${x}%" aria-hidden="true"></i><span class="lu-tnext-l" style="left:calc(${x}% + 5px)"><span>next ${clock(st.minute)}</span><span class="lu-nx-d"> \u00b7 ${esc(st.name)}</span></span>`;
          }
        });
        inner += `<span class="lu-blk-l">${esc(s.label)}${s.pending ? '<i class="lu-edot" title="Unsaved change"></i>' : ""}</span>`;
      }
      html += `<div class="${cls}" style="${blkStyle(s)}" data-b="${k}" data-lineup="${esc(s.lineup_id)}" data-display="${esc(d.id)}" title="${esc(s.title)}"${edAttr}${role}>${inner}</div>`;
    });
    (day.pause || []).forEach((p) => {
      html += `<i class="lu-pz" style="left:${p.left_pct}%;width:${p.width_pct}%" title="${esc(p.title)}">${ico("moon")}</i>`;
      html += (p.over || [])
        .map(
          (o) =>
            `<i class="lu-pz-over" style="left:${o.left_pct}%;width:${o.width_pct}%" title="${esc(p.title)}"></i>`
        )
        .join("");
    });
    if (nowAbs !== null)
      html += `<i class="lu-nowm" style="left:${day.now_pct}%" title="Now ${clock(nowAbs)}"></i>`;
    const xopen = open && day.segments.some((s) => s.kind === "window");
    const lanes = day.lanes > 1 ? day.lanes : 0; // as in dayTrack
    const rid = `lu-tlr-${esc(d.id)}-${i}`;
    const notOn = d.lineups.filter((l) => l.window && !l.days[i]).map((l) => l.name);
    const labTitle = `${day.label}${day.is_today ? " (today)" : ""}${notOn.length ? ". Not running: " + notOn.join(", ") : ""}`;
    return (
      `<div class="lu-tlg-row${day.is_today ? " is-today" : ""}${open ? " is-open" : ""}${sel ? " is-sel" : ""}" data-day="${i}" data-display="${esc(d.id)}">` +
      `<button type="button" class="lu-tlg-lab" data-tl-row="${i}" data-display="${esc(d.id)}" aria-expanded="${open}" aria-controls="${rid}" title="${esc(labTitle)}">${day.label}</button>` +
      `<div class="lu-trk tl lu-tlg-trk ${orient}${xopen ? " xopen" : ""}${lanes ? " laned" : ""}"${lanes ? ` style="--lanes:${lanes}"` : ""} id="${rid}" role="group" aria-label="${esc(day.aria_label)}" data-day="${i}">${html}</div></div>`
    );
  }

  function timeline(vm, d, ui) {
    const sel = ui && ui.day ? ui.day(d) : d.selected_day;
    const isOpen = ui && ui.tlOpen ? (i) => ui.tlOpen(d, i) : () => false;
    const ro = ui && ui.barReadOnly;
    const editable = ro
      ? []
      : d.lineups
          .filter((l) => l.window && l.window.editable && !l.window.wraps && l.enabled)
          .map((l) => l.id);
    const allOpen = d.week.every((w) => isOpen(w.weekday));
    const rows = d.week
      .map((day) =>
        weekRow(
          vm,
          d,
          day,
          isOpen(day.weekday),
          day.weekday === sel && sel !== vm.now.weekday,
          editable
        )
      )
      .join("");
    return (
      `<div class="lu-tl"><div class="lu-tl-head"><p class="lu-lbl">Week</p><span class="lu-tl-hint">Click a block to see its dashboards</span>` +
      `<button type="button" class="lu-btn-ghost sm lu-tl-all" data-tl-all="${esc(d.id)}" data-mode="${allOpen ? "fold" : "unfold"}">${ico("updown")}<span aria-live="polite">${allOpen ? "Fold all" : "Unfold all"}</span></button></div>` +
      `<div class="lu-tl-scroll" data-tl-scroll="${esc(d.id)}"><div class="lu-tlg">` +
      `<div class="lu-tlg-head"><span class="lu-tlg-corner" aria-hidden="true"></span>${scale([0, 6, 12, 18, 24], false)}</div>${rows}</div></div></div>`
    );
  }

  /* ------------------------------------------------- pending-edit preview */
  // A lineup's window in day minutes: [start, end]; end === start for a push.
  function windowOf(l) {
    if (!l.window) return null;
    return [l.window.start_min, l.window.end_min];
  }

  function points(l, s, e) {
    const n = l.steps.length;
    const pts = [];
    if (l.kind === "daily") return [{ t: s, i: 0 }];
    if (l.kind === "interval") {
      const step = Math.max(1, l.step_minutes || 1);
      for (let t = s, k = 0; t < e; t += step, k++) pts.push({ t, i: k % n });
      return pts;
    }
    const dw = l.steps.map((x) => Math.max(1, x.dwell_minutes || 1));
    for (let t = s, k = 0; t < e && k < 10000; k++) {
      pts.push({ t, i: k % n });
      t += dw[k % n];
    }
    return pts;
  }

  // Twin of _apply_priority in app/lineups_view.py: what the scheduler skips
  // while a higher priority lineup runs, and all but one of those due at the
  // same minute. ``nowAbs`` is now in week minutes.
  const shifts = [-WEEK_MIN, 0, WEEK_MIN];
  const isReady = (l) => l.status !== "waiting" || l.status_label === "Scheduled";
  const isRunning = (b, nowAbs) => shifts.some((off) => b.s + off <= nowAbs && nowAbs < b.e + off);
  const tieKey = (l) => [l.priority || 0, l.kind === "cycle" ? 0 : 2, l.id];
  const beats = (a, b) => {
    const [x, y] = [tieKey(a), tieKey(b)];
    const i = x.findIndex((v, k) => v !== y[k]);
    return i >= 0 && x[i] > y[i];
  };
  function applyPriority(blocks, nowAbs) {
    const sure = (l) => l.steps.some((x) => !x.conditional);
    const counts = blocks.filter((b) => isReady(b.l) && (sure(b.l) || isRunning(b, nowAbs)));
    const owners = counts.filter((b) => !b.push && b.pts.length);
    blocks.forEach((b) => {
      const end = Math.max(b.e, b.s + 1);
      const spans = [];
      owners.forEach((o) => {
        if ((o.l.priority || 0) <= (b.l.priority || 0)) return;
        shifts.forEach((off) => {
          if (o.s + off < end && o.e + off > b.s)
            spans.push([Math.max(o.s + off, b.s), Math.min(o.e + off, end)]);
        });
      });
      spans.sort((p, q) => p[0] - q[0] || p[1] - q[1]);
      const away = [];
      spans.forEach(([s, e]) => {
        const last = away[away.length - 1];
        if (last && s <= last[1]) last[1] = Math.max(e, last[1]);
        else away.push([s, e]);
      });
      b.away = away;
    });
    blocks.forEach((b) => {
      if (!b.away.length || !b.pts.length) return;
      if (b.push) {
        b.pts = [];
        return;
      }
      const grid = b.pts;
      const within = (t) => b.away.find(([s, e]) => s <= t && t < e);
      if (b.l.kind === "interval") {
        const step = Math.max(1, b.l.step_minutes || 1);
        b.pts = [];
        for (let t = grid[0].t; t < b.e;) {
          const out = within(t);
          if (!out) b.pts.push({ t, i: 0 });
          t = out ? out[1] : t + step;
        }
        return;
      }
      b.pts = grid.filter((p) => !within(p.t));
      const due = new Set(b.pts.map((p) => p.t));
      b.away.forEach(([, e]) => {
        if (e < b.e && !due.has(e)) b.pts.push({ t: e, i: grid.filter((p) => p.t <= e).pop().i });
      });
      b.pts.sort((p, q) => p.t - q.t);
    });
    const best = new Map();
    counts.forEach((b) =>
      b.pts.forEach((p) => {
        const t = p.t % WEEK_MIN;
        if (!best.has(t) || beats(b.l, best.get(t))) best.set(t, b.l);
      })
    );
    counts.forEach((b) => (b.pts = b.pts.filter((p) => best.get(p.t % WEEK_MIN) === b.l)));
  }

  // Twin of _holds_for in app/lineups_view.py: where a run ends with nothing else
  // running, the panel keeps its last frame until the next one starts.
  function holdsOf(blocks) {
    const out = new Map();
    const last = (b) => b.pts[b.pts.length - 1];
    blocks.forEach((b) => {
      const others = blocks
        .filter((o) => o !== b || blocks.length === 1)
        .flatMap((o) => shifts.map((off) => ({ o, s: o.s + off, e: o.e + off })));
      if (others.some((x) => isReady(x.o.l) && x.s <= b.e && b.e < x.e)) return;
      const ahead = others.filter((x) => x.s > b.e || (x.s === b.e && x.s > b.s));
      if (!ahead.length) return;
      const next = ahead.reduce((x, y) => (y.s < x.s ? y : x));
      if (next.s <= b.e) return;
      const at = b.e % WEEK_MIN;
      const kept = out.get(at);
      if (kept) {
        const d = (last(b).t % WEEK_MIN) - (last(kept.after).t % WEEK_MIN);
        if (d < 0 || (d === 0 && !beats(b.l, kept.l))) return;
      }
      out.set(at, {
        l: b.l,
        s: b.e,
        e: next.s,
        hold: true,
        next: next.o,
        after: b,
        last: last(b).i,
      });
    });
    return [...out.values()];
  }

  function blocksOf(lineups, nowAbs) {
    const blocks = [];
    lineups.forEach((l) => {
      const w = windowOf(l);
      if (!w || !l.enabled || !l.steps.length) return;
      l.days.forEach((on, day) => {
        if (!on) return;
        const s = day * DAY_MIN + w[0];
        const e = day * DAY_MIN + (l.window.is_point ? w[0] : w[1]);
        blocks.push({ l, s, e, push: !!l.window.is_point, pts: points(l, s, e) });
      });
    });
    blocks.sort((a, b) => a.s - b.s);
    applyPriority(blocks, nowAbs);
    const holds = holdsOf(blocks.filter((b) => b.pts.length));
    return { blocks, holds };
  }

  // Twin of assign_lanes in app/lineups_view.py: overlapping windows on their
  // own rows, the live lineup on the main one, the rest by start, longer first.
  // Holds and pushes stay on the main row. Sets s.lane, returns the row count.
  function assignLanes(segments, first) {
    const wins = segments.filter((s) => s.kind === "window");
    wins.sort(
      (a, b) =>
        (a.lineup_id !== first) - (b.lineup_id !== first) ||
        a.start_min - b.start_min ||
        b.end_min - b.start_min - (a.end_min - a.start_min) ||
        (a.lineup_id < b.lineup_id ? -1 : a.lineup_id > b.lineup_id ? 1 : 0)
    );
    const rows = [];
    wins.forEach((s) => {
      let k = rows.findIndex((row) => row.every(([a, b]) => s.end_min <= a || s.start_min >= b));
      if (k < 0) k = rows.push([]) - 1;
      rows[k].push([s.start_min, s.end_min]);
      s.lane = k;
    });
    return Math.max(1, rows.length);
  }

  function previewDay(d, model, day, liveId, nowWeekday, nowMin) {
    const a = day * DAY_MIN;
    const z = a + DAY_MIN;
    const isToday = day === nowWeekday;
    const nowAbs = nowWeekday * DAY_MIN + nowMin;
    const pieces = [];
    [...model.blocks, ...model.holds].forEach((x) => {
      [0, WEEK_MIN, -WEEK_MIN].forEach((off) => {
        const s = x.s + off;
        const e = Math.max(x.e + off, s);
        if (x.push && s >= a && s < z) pieces.push({ x, s: s - a, e: s - a, push: true, off });
        else if (!x.push && e > a && s < z && e > s)
          pieces.push({ x, s: Math.max(s, a) - a, e: Math.min(e, z) - a, off });
      });
    });
    pieces.sort((p, q) => p.s - q.s);
    const segments = pieces.map((p) => {
      const l = p.x.l;
      const hold = !!p.x.hold;
      const kind = hold ? "hold" : p.push ? "push" : "window";
      const live =
        isToday && !hold && l.id === liveId && nowAbs >= p.x.s + p.off && nowAbs < p.x.e + p.off;
      const title = hold
        ? `${l.name}: keeps ${l.steps[p.x.last] ? l.steps[p.x.last].name : ""} on the panel until ${p.x.next ? p.x.next.l.name : ""}`
        : p.push
          ? `${l.name} at ${clock(p.s)}`
          : `${l.name} ${rangeLabel(p.s, p.e)}`;
      const ticks = [];
      const pts = [];
      if (!hold) {
        let nextDone = false;
        p.x.pts.forEach((pt) => {
          const m = pt.t + p.off - a;
          if (m < p.s || m > p.e || (m === p.e && !p.push)) return;
          pts.push({
            minute: m,
            step_index: pt.i,
            dashboard_id: l.steps[pt.i] ? l.steps[pt.i].dashboard_id : "",
            role: "",
          });
          if (!p.push && m > p.s && m < p.e) {
            const nxt = live && !nextDone && pt.t + p.off > nowAbs;
            if (nxt) nextDone = true;
            ticks.push({
              minute: m,
              pct: Math.round(((m - p.s) / (p.e - p.s)) * 1000000) / 10000,
              next: nxt,
            });
          }
        });
      }
      return {
        lineup_id: l.id,
        lineup_name: l.name,
        kind,
        start_min: p.s,
        end_min: p.e,
        left_pct: pct(p.s),
        width_pct: p.push ? 0.4 : pct(p.e - p.s),
        live,
        planned: !isToday && !hold,
        title,
        label: hold ? "" : l.name,
        ticks,
        points: pts,
        pending: !hold && !!l.pending,
      };
    });
    const names = segments
      .filter((s) => s.kind !== "hold")
      .map((s) => `${s.lineup_name} ${clock(s.start_min)}`);
    const base = d.week[day];
    // Keep each block's live / queued / waiting look from the server's bar.
    const states = Object.fromEntries(
      (base.segments || []).filter((s) => s.state).map((s) => [s.lineup_id, s.state])
    );
    segments.forEach((s) => {
      if (isToday && s.kind === "window" && states[s.lineup_id]) s.state = states[s.lineup_id];
    });
    const lanes = assignLanes(segments, isToday ? liveId : null);
    return Object.assign({}, base, {
      segments,
      lanes,
      aria_label: `${DAYS[day]}: ${names.join(", ") || "no lineups"}`,
    });
  }

  function overlapsPause(pause, s, e) {
    if (!pause) return false;
    const a = pause.start_min;
    const b = pause.end_min;
    const parts =
      a > b
        ? [
            [a, DAY_MIN],
            [0, b],
          ]
        : [[a, b]];
    const segs =
      e > DAY_MIN
        ? [
            [s, DAY_MIN],
            [0, e - DAY_MIN],
          ]
        : [[s, e]];
    return segs.some(([ss, ee]) =>
      parts.some(([x, y]) => (ss === ee ? ss >= x && ss < y : ss < y && ee > x))
    );
  }

  /**
   * A copy of display ``d`` with the unsaved edits in ``pend`` (lineup id ->
   * {start_min, end_min, days[7]}) applied: rows show the new window and
   * days, the day bars are recomputed. ``nowWeekday``/``nowMin`` from vm.now.
   */
  function withPending(d, pend, nowWeekday, nowMin) {
    if (!pend || !Object.keys(pend).some((id) => d.lineups.some((l) => l.id === id))) return d;
    const copy = JSON.parse(JSON.stringify(d));
    copy.lineups.forEach((l) => {
      const p = pend[l.id];
      if (!p || !l.window) return;
      const w = l.window;
      const orig = { s: w.start_min, e: w.end_min, days: l.days.slice() };
      w.start_min = p.start_min;
      w.end_min = w.is_point ? p.start_min : p.end_min;
      w.wraps = w.end_min > DAY_MIN;
      w.start = hhmm(w.start_min);
      w.end = w.is_point ? null : endHhmm(w.end_min);
      w.label = w.is_point
        ? `at ${clock(w.start_min)}`
        : rangeLabel(w.start_min, w.end_min) +
          (w.wraps ? (l.kind === "cycle" ? " next day" : " overnight") : "");
      w.overlaps_pause = overlapsPause(d.pause, w.start_min, w.end_min);
      if (w.overlaps_pause && d.pause)
        w.pause_title = `Part of this window falls in Quiet hours (${d.pause.label}); nothing is pushed then`;
      l.days = p.days.slice();
      l.pending_days = l.days.map((on, i) => (on !== orig.days[i] ? i : -1)).filter((i) => i >= 0);
      l.pending = orig.s !== w.start_min || orig.e !== w.end_min || l.pending_days.length > 0;
      const sel = l.days.map((on, i) => (on ? i : -1)).filter((i) => i >= 0);
      l.days_text = sel.length === 7 ? "every day" : sel.map((i) => DAYS[i]).join(", ");
    });
    return rebuildWeek(copy, d, nowWeekday, nowMin);
  }

  /**
   * ``copy``'s week and day bars recomputed from its lineups (``d`` is the
   * display it was copied from, for what is live now). Unlike withPending, it
   * also shows a lineup that was taken out or switched off as gone.
   */
  function rebuildWeek(copy, d, nowWeekday, nowMin) {
    const liveSeg = (
      d.day.is_today ? d.day : d.week.find((x) => x.is_today) || d.day
    ).segments.find((s) => s.live && s.kind !== "hold");
    const liveId = liveSeg ? liveSeg.lineup_id : null;
    const model = blocksOf(copy.lineups, nowWeekday * DAY_MIN + nowMin);
    copy.week = DAYS.map((_, i) => previewDay(copy, model, i, liveId, nowWeekday, nowMin));
    copy.day = copy.week[copy.selected_day];
    return copy;
  }

  /* ------------------------------------------------------------ editing a block on the bar */
  // Drag, resize and arrow-key a lineup's block. Shared by the Lineups page
  // (which saves from it) and the lineup editor (which stages it). The caller
  // says which block is which (find) and what a change does (commit).
  const SNAP = 15;
  const winOf = (l) => [
    l.window.start_min,
    l.window.is_point ? l.window.start_min : l.window.end_min,
  ];

  // Intervals gate each calendar day; cycles belong to the day they start.
  function windowSpans(l, s, e) {
    if (l.kind === "interval" && e > DAY_MIN)
      return [
        [s, DAY_MIN],
        [0, e - DAY_MIN + 1],
      ];
    return [[s, l.kind === "interval" && e < DAY_MIN ? e + 1 : e]];
  }
  // Other windows relative to each candidate start day, including overnight spill.
  function obstacles(ed, l, days, includeRanked = false) {
    const out = [];
    ed.lineups.forEach((o) => {
      if (o.id === l.id || !o.window || !o.enabled || l.enabled === false) return;
      if (!includeRanked && (l.priority ?? 0) !== (o.priority ?? 0)) return;
      const [s, e] = winOf(o);
      days.forEach((on, day) => {
        if (!on) return;
        o.days.forEach((runs, otherDay) => {
          if (!runs) return;
          windowSpans(o, s, e).forEach(([a, b]) => {
            [-WEEK_MIN, 0, WEEK_MIN].forEach((off) => {
              const shift = (otherDay - day) * DAY_MIN + off;
              out.push({ s: a + shift, e: b + shift, o });
            });
          });
        });
      });
    });
    return out;
  }
  function clash(ed, l, s, e, days, includeRanked = false) {
    const mine = windowSpans(l, s, e);
    return obstacles(ed, l, days, includeRanked).find((b) =>
      mine.some(([a, z]) => a < Math.max(b.e, b.s + 1) && Math.max(z, a + 1) > b.s)
    );
  }
  function room(ed, l, os, oe) {
    let lo = 0;
    let hi = DAY_MIN;
    let loBy = null;
    let hiBy = null;
    obstacles(ed, l, l.days).forEach((b) => {
      if (b.e <= os && b.e >= lo) {
        lo = b.s === b.e ? b.s + SNAP : b.e;
        loBy = b.o;
      }
      if (b.s >= oe && b.s <= hi && !(b.s === oe && b.s === b.e && os === oe)) {
        hi = b.s;
        hiBy = b.o;
      }
    });
    return { lo, hi, loBy, hiBy };
  }
  function proposal(ed, l, mode, os, oe, dm) {
    const { lo, hi, loBy, hiBy } = room(ed, l, os, oe);
    const push = !!l.window.is_point;
    const maxE = push ? Math.min(hi, DAY_MIN - SNAP) : hi;
    let s = os;
    let e = oe;
    let stop = null;
    if (mode === "move") {
      s = os + dm;
      e = oe + dm;
      if (s < lo) {
        e += lo - s;
        s = lo;
        stop = loBy;
      }
      if (e > maxE) {
        s -= e - maxE;
        e = maxE;
        stop = hiBy;
      }
    } else if (mode === "l") {
      s = Math.min(Math.max(os + dm, lo), oe - SNAP);
      if (os + dm < lo) stop = loBy;
    } else {
      e = Math.max(Math.min(oe + dm, hi), os + SNAP);
      if (oe + dm > hi) stop = hiBy;
    }
    return { s, e, stop, pause: overlapsPause(ed.pause, s, e) };
  }

  const tipText = (l, p, grid) => {
    const t = l.window.is_point ? `at ${clock(p.s)}` : rangeLabel(p.s, p.e);
    const days = l.days.map((on, i) => (on ? DAYS[i] : "")).filter(Boolean);
    const applies =
      grid && days.length > 1
        ? `<span class="lu-tip-stop">applies to ${days.join(", ")}</span>`
        : "";
    return `<b>${t}</b>${applies}${p.stop ? `<span class="lu-tip-stop">stops at ${esc(p.stop.name)}</span>` : ""}${p.pause ? `<span class="lu-tip-warn">${ico("pause")}Quiet hours</span>` : ""}`;
  };

  // cfg: host (the page's bars), readOnly() -> bool,
  // find(blk) -> {ed, l, ...} | null (ed: the display as edited, l: the lineup in it),
  // commit(ctx, start_min, end_min). Returns {active(), justDragged()}.
  function barEdit(cfg) {
    const host = cfg.host;
    let drag = null;
    let justDragged = false;
    const blkOf = (e) => e.target.closest && e.target.closest(".lu .lu-blk[data-edit]");
    function endDrag(apply) {
      const g = drag;
      drag = null;
      if (!g) return;
      if (g.tip) g.tip.remove();
      (g.ghosts || []).forEach((x) => x.remove());
      g.trk.classList.remove("dragging");
      g.blk.classList.remove("is-drag", "is-stopped");
      try {
        if (g.blk.hasPointerCapture && g.blk.hasPointerCapture(g.pid))
          g.blk.releasePointerCapture(g.pid);
      } catch {
        /* already released */
      }
      if (!g.moved) return;
      justDragged = true;
      setTimeout(() => {
        justDragged = false;
      }, 0);
      if (!apply || !g.p || (g.p.s === g.os && g.p.e === g.oe) || !g.blk.isConnected) {
        g.blk.style.left = g.left;
        g.blk.style.width = g.width;
        g.blk.style.setProperty("--w", String(parseFloat(g.width)));
        return;
      }
      const s = Math.max(0, Math.min(DAY_MIN - SNAP, g.p.s));
      const e = g.l.window.is_point ? s : Math.max(s + SNAP, Math.min(DAY_MIN, g.p.e));
      if ([s, e].every(Number.isFinite)) cfg.commit(g.ctx, s, e);
    }
    document.addEventListener("pointerdown", (e) => {
      if (drag) endDrag(false); // a lost pointerup never leaves a drag stuck
      const blk = blkOf(e);
      if (!blk || e.button !== 0) return;
      const trk = blk.closest(".lu-trk");
      if (!trk || cfg.readOnly() || trk.clientWidth <= 0) return;
      const ctx = cfg.find(blk);
      if (!ctx) return;
      const { ed, l } = ctx;
      const [os, oe] = winOf(l);
      const h = e.target.closest(".lu-h");
      const mode = h ? h.dataset.h : "move";
      trk.insertAdjacentHTML("beforeend", '<span class="lu-drag-tip" role="status"></span>');
      const tip = trk.lastElementChild;
      const grid = trk.classList.contains("tl");
      const ghosts = [];
      if (grid) {
        trk.classList.add("dragging");
        host.querySelectorAll(`.lu-tlg-trk`).forEach((other) => {
          if (other === trk || !other.closest(`.lu-ds[data-display="${CSS.escape(ctx.d.id)}"]`))
            return;
          if (!l.days[Number(other.dataset.day)]) return;
          other.insertAdjacentHTML(
            "beforeend",
            `<i class="lu-ghost" style="left:${(os / DAY_MIN) * 100}%;width:${((oe - os) / DAY_MIN) * 100}%" title="Applies here too"></i>`
          );
          ghosts.push(other.lastElementChild);
        });
      }
      drag = {
        grid,
        ghosts,
        blk,
        trk,
        ctx,
        ed,
        l,
        os,
        oe,
        mode,
        x0: e.clientX,
        W: trk.clientWidth,
        moved: false,
        left: blk.style.left,
        width: blk.style.width,
        tip,
        pid: e.pointerId,
      };
      try {
        blk.setPointerCapture(e.pointerId);
      } catch {
        /* the document listeners still drive the drag */
      }
      blk.classList.add("is-drag");
      e.preventDefault();
    });
    document.addEventListener("pointermove", (e) => {
      if (!drag) return;
      if (!drag.blk.isConnected) {
        endDrag(false);
        return;
      }
      let dm = Math.round((((e.clientX - drag.x0) / drag.W) * DAY_MIN) / SNAP) * SNAP;
      if (!Number.isFinite(dm)) dm = 0;
      if (dm) drag.moved = true;
      const p = proposal(drag.ed, drag.l, drag.mode, drag.os, drag.oe, dm);
      drag.p = p;
      const pc = (m) => (m / DAY_MIN) * 100;
      drag.blk.style.left = pc(p.s) + "%";
      if (!drag.l.window.is_point) {
        drag.blk.style.width = pc(p.e - p.s) + "%";
        drag.blk.style.setProperty("--w", String(pc(p.e - p.s)));
      }
      drag.blk.classList.toggle("is-stopped", !!p.stop);
      drag.tip.innerHTML = tipText(drag.l, p, drag.grid);
      if (drag.grid) {
        // The window belongs to the lineup: ghost the change on its other days.
        drag.ghosts.forEach((g) => {
          g.style.left = pc(p.s) + "%";
          g.style.width = drag.l.window.is_point ? "10px" : pc(p.e - p.s) + "%";
        });
      }
      const mid = ((pc(p.s) + pc(p.e)) / 2 / 100) * drag.W;
      const w = drag.tip.offsetWidth;
      drag.tip.style.left = Math.max(0, Math.min(drag.W - w, mid - w / 2)) + "px";
    });
    document.addEventListener("pointerup", () => drag && endDrag(true));
    document.addEventListener("pointercancel", () => drag && endDrag(false));
    window.addEventListener("blur", () => drag && endDrag(false));
    document.addEventListener(
      "keydown",
      (e) => {
        if (e.key === "Escape" && drag) {
          drag.moved = true;
          endDrag(false);
          e.stopPropagation();
          return;
        }
        if (!["ArrowLeft", "ArrowRight"].includes(e.key) || cfg.readOnly()) return;
        const blk = blkOf(e);
        if (!blk) return;
        e.preventDefault();
        const ctx = cfg.find(blk);
        if (!ctx) return;
        const { ed, l } = ctx;
        const [os, oe] = winOf(l);
        const dm = e.key === "ArrowLeft" ? -SNAP : SNAP;
        const mode = e.shiftKey && !l.window.is_point ? (e.altKey ? "l" : "r") : "move";
        const p = proposal(ed, l, mode, os, oe, dm);
        if (p.s === os && p.e === oe) return;
        const s = Math.max(0, Math.min(DAY_MIN - SNAP, p.s));
        const en = l.window.is_point ? s : Math.max(s + SNAP, Math.min(DAY_MIN, p.e));
        if ([s, en].every(Number.isFinite)) cfg.commit(ctx, s, en);
      },
      true
    );
    return { active: () => !!drag, justDragged: () => justDragged };
  }

  window.TesseraeLineupsRender = {
    DAYS,
    esc,
    ico,
    hhmm,
    endHhmm,
    clock,
    updateInLabel,
    clockRange,
    rangeLabel,
    setTimeCycle,
    thumb,
    dayTrack,
    fitSide,
    scale,
    startLabels,
    dayScale,
    dayPick,
    scopeEmpty,
    dayPop,
    row,
    stepHtml,
    condChip,
    alwaysPasses,
    blockers,
    neverTitle,
    outOfTime,
    lateTitle,
    header,
    display,
    unassigned,
    pendingBar,
    peek,
    timeline,
    withPending,
    rebuildWeek,
    overlapsPause,
    SNAP,
    winOf,
    room,
    clash,
    proposal,
    barEdit,
  };
})();
