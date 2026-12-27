const $ = (s) => document.querySelector(s);
const icon = (n) => `<i class="ph ph-${n}" aria-hidden="true"></i>`;
const logo = '<img width="33" height="33" src="../../static/brand/icon.svg" alt="">Tesserae';
const link = (path, title, i = "", cls = "") =>
  `<a href="#${path}" class="${cls}">${i ? icon(i) : ""}${title}</a>`;
const button = (action, title, i = "", cls = "", attrs = "") =>
  `<button type="button" data-do="${action}" class="${cls}" ${/^(all|low|grid|list|kind-.+|recent|pending|type-.+)$/.test(action) ? 'aria-pressed="' + cls.includes("chosen") + '"' : ""} ${attrs}>${i ? icon(i) : ""}${title}</button>`;
const ib = (action, title, i, cls = "") =>
  button(action, "", i, "icon " + cls, `aria-label="${title}" title="${title}"`);
const options = (list, sel) =>
  list
    .map(
      (n, i) => `<option value="${i}" ${i === sel ? "selected" : ""}>${esc(n.name || n)}</option>`
    )
    .join("");
const select = (name, key, list, sel = 0) =>
  `<label>${name}<select name="${key}">${options(list, sel)}</select></label>`;
const title = (name, desc = "", actions = "") =>
  `<header class="heading"><div><h1>${esc(name)}</h1>${desc ? "<p>" + desc + "</p>" : ""}</div><div class="actions">${actions}</div></header>`;
const badge = (text, tone = "") => `<span class="badge ${tone}">${text}</span>`;
const stage = (page, i = 0) =>
  `<div class="stage bg${i % 3}"><div class="bezel">${frame(page)}</div></div>`;
const pages = [
  { type: "weather", name: "Morning weather" },
  { type: "art", name: "Lake at sunrise" },
  { type: "agenda", name: "Daily agenda" },
  { type: "clock", name: "Bedside clock" },
  { type: "tasks", name: "Shopping list" },
  { type: "note", name: "Quick note" },
];
const displays = [
  {
    name: "Kitchen",
    model: "Inky Frame 7.3″",
    power: 84,
    ago: "2 min ago",
    page: 0,
    ink: "Colour",
  },
  {
    name: "Living room",
    model: "Inky Impression 7.3″",
    power: null,
    ago: "8 min ago",
    page: 1,
    ink: "Colour",
  },
  { name: "Office", model: "TRMNL 7.5″", power: 12, ago: "21 min ago", page: 2, ink: "Monochrome" },
];
displays.forEach((d) => (d.last = { ...pages[d.page] }));
const rules = [
  { name: "Kitchen routine", display: 0, page: 4, time: "10:00", days: 0, on: true },
  { name: "Art of the day", display: 1, page: 1, time: "07:00", days: 0, on: true },
  { name: "Workday", display: 2, page: 2, time: "08:00", days: 1, on: true },
  { name: "Night mode", display: -1, page: 3, time: "21:00", days: 0, on: false },
];
const historyRows = [
  { d: 0, p: 0, state: "Displayed", time: "8:43 am", source: "Scheduled refresh" },
  { d: 1, p: 1, state: "Displayed", time: "8:37 am", source: "Quick send" },
  { d: 2, p: 2, state: "Displayed", time: "8:24 am", source: "Workday" },
  { d: 0, p: 3, state: "Skipped", time: "8:00 am", source: "No change" },
  { d: 1, p: 1, state: "Displayed", time: "7:00 am", source: "Art of the day" },
].map((x) => ({ ...x, frame: { ...pages[x.p] } }));
const days = ["Every day", "Weekdays", "Weekends"];
const nav = [
  ["displays", "Displays", "monitor"],
  ["dashboards", "Dashboards", "squares-four"],
  ["lineups", "Lineups", "stack"],
  ["send", "Send", "paper-plane-tilt"],
  ["activity", "Activity", "clock-counter-clockwise"],
  ["widgets", "Widgets", "puzzle-piece"],
  ["settings", "Settings", "gear-six"],
];
const low = (d) => d.power !== null && d.power < 20;
const power = (d) =>
  d.power === null
    ? icon("plug") + "Plugged in"
    : icon(low(d) ? "battery-low" : "battery-high") + d.power + "%";
const health = (d) => (low(d) ? badge("Low battery", "warn") : badge("Online", "ok"));
const time = (t) =>
  ((+t.slice(0, 2) + 11) % 12) + 1 + t.slice(2) + (+t.slice(0, 2) >= 12 ? " pm" : " am");
function next(i) {
  const queued = historyRows.find((x) => x.d === i && x.state === "Queued");
  if (queued) return "Queued · " + esc(queued.frame.name);
  const r = rules
    .filter((r) => r.display === i && r.on)
    .sort((a, b) => a.time.localeCompare(b.time));
  const soon = r.find((x) => x.days !== 2 && x.time > "08:45");
  if (!r.length) return "No lineup scheduled";
  if (!soon) {
    const tomorrow = r.find((rule) => rule.days !== 2);
    return tomorrow ? "Tomorrow at " + time(tomorrow.time) : "Saturday at " + time(r[0].time);
  }
  return time(soon.time) + " · " + esc(pages[soon.page].name);
}
let route,
  idx,
  attention = false,
  filter = -1,
  activityTab = 0,
  sendKind = 0,
  targets = [],
  picked = 0,
  note = "",
  upload = "",
  preview = 0,
  edit,
  beforeOpen,
  toastTimer;
const sheet = $("#sheet");
function toast(msg) {
  clearTimeout(toastTimer);
  $("#toast").textContent = msg;
  toastTimer = setTimeout(() => ($("#toast").textContent = ""), 4000);
}
function modal(title, content) {
  if (!sheet.open) beforeOpen = document.activeElement;
  sheet.innerHTML = `<header class="row"><h2 id="sheet-title">${title}</h2>${ib("close", "Close", "x")}</header>${content}`;
  if (!sheet.open) sheet.showModal();
  (
    sheet.querySelector("input:not([type=checkbox]),select") ||
    sheet.querySelector("nav a,.directory button,.primary") ||
    sheet.querySelector("button")
  )?.focus();
}
sheet.addEventListener("close", () => beforeOpen?.focus());
function go(path) {
  sheet.close();
  if (location.hash === "#" + path) render();
  else location.hash = path;
}
function activeNav() {
  return route === "display" ? "displays" : route === "editor" ? "dashboards" : route;
}
function chrome(active) {
  const item = ([path, name, i]) =>
    `<a href="#${path}" ${active === path ? 'aria-current="page"' : ""}>${icon(i)}${name}</a>`;
  $("#rail").innerHTML = `<a class="brand" href="#displays">${logo}</a>
 <nav aria-label="Workspace">${nav.slice(0, 4).map(item).join("")}<hr>${nav.slice(4).map(item).join("")}</nav>
 <footer>${button("theme", document.body.classList.contains("night") ? "Light mode" : "Dark mode", "moon")}${link("setup", "Try first run", "play-circle")}
 <a href="audit.html">${icon("notebook")}UI audit</a>
 <hr><div class="server">${icon("hard-drives")}<div><strong>Home server</strong><small>Demo · v0.515.0</small></div><span class="dot"></span></div></footer>`;
  $("#mobile").innerHTML =
    `<a class="brand" href="#displays">${logo}</a>${button("more", "Menu", "list", "plain")}`;
  $("#dock").innerHTML = nav.slice(0, 4).map(item).join("") + button("more", "More", "dots-three");
}
function activity(rows) {
  return `<div class="surface feed">${
    rows
      .map(
        (x) => `<button class="event" data-do="event-${historyRows.indexOf(x)}">
 <span class="thumb">${frame(x.frame)}</span><span><b>${esc(x.frame.name)}</b><small>${esc(x.source)}</small></span>
 <span class="dest">${icon("monitor")}${esc(displays[x.d].name)}</span><span class="outcome ${x.state === "Displayed" ? "green" : ""}">${icon(x.state === "Displayed" ? "check-circle" : x.state === "Queued" ? "clock" : "minus-circle")}${x.state}</span>
 <time>${x.time}</time>${icon("caret-right")}</button>`
      )
      .join("") || '<p class="pad">No sends match this filter.</p>'
  }</div>`;
}
// Each collection keeps its own view while the demo is open.
const layouts = { displays: "grid", dashboards: "grid" };
function viewSwitch() {
  return `<div class="switch" role="group" aria-label="View options">
    ${["grid", "list"]
      .map((mode, i) => {
        const label = i ? "List" : "Grid";
        return button(
          mode,
          `<span>${label}</span>`,
          i ? "list" : "squares-four",
          layouts[route] === mode ? "chosen" : "",
          `aria-label="${label} view" title="${label} view"`
        );
      })
      .join("")}
  </div>`;
}
function listTable(columns, rows) {
  return `<div class="surface inventory"><table aria-label="${columns[0]} list">
 <thead><tr>${columns.map((label) => `<th scope="col">${label}</th>`).join("")}</tr></thead>
 <tbody>${rows}</tbody></table></div>`;
}
function identity(path, item, picture, subtitle) {
  return `<th scope="row"><a class="identity" href="#${path}"><span class="thumb" aria-hidden="true">${frame(picture)}</span><span>${esc(item.name)}<small>${subtitle}</small></span></a></th>`;
}
function displayRow(d, i) {
  return `<tr>
 ${identity("display/" + i, d, d.last, esc(d.model))}
 <td class="state">${health(d)}<small class="power ${low(d) ? "amber" : ""}">${power(d)}</small></td>
 <td class="current"><span class="prefix">Showing </span>${esc(d.last.name)}<small>${d.ago}</small></td>
 <td class="upcoming"><span class="prefix">Next </span>${next(i)}</td>
 <td><div class="row-actions">${link("display/" + i, "Manage", "sliders-horizontal", "btn plain")}${link("send/" + i, "Send", "paper-plane-tilt", "btn")}</div></td>
 </tr>`;
}
function displayCollection() {
  const list = layouts.displays === "list";
  const rows = displays
    .map((d, i) => (attention && !low(d) ? "" : list ? displayRow(d, i) : card(d, i)))
    .join("");
  return list
    ? listTable(["Display", "Status", "Last confirmed", "Next update", "Actions"], rows)
    : `<div class="cards">${rows}</div>`;
}
function dashboardRow(p, i) {
  const showing = displays
    .map((d, j) =>
      d.page === i ? link("display/" + j, esc(d.name), "monitor", "device-link") : ""
    )
    .join("");
  const schedules = rules
    .map((r, j) => {
      if (r.page !== i) return "";
      const note =
        r.display === -1 ? "Unassigned" : !r.on ? "Paused" : days[r.days] + " · " + time(r.time);
      return button("rule-" + j, esc(r.name) + "<small>" + note + "</small>", "", "rule-link");
    })
    .join("");
  const widget = types.indexOf(p.type);
  return `<tr data-name="${esc(p.name)}">
 ${identity("editor/" + i, p, p, "800 × 480")}
 <td class="state"><span class="widget-type">${icon(icons[widget])}${names[widget]}</span></td>
 <td class="current"><span class="prefix">On display </span>${showing || '<span class="quiet">Not showing</span>'}</td>
 <td class="upcoming"><span class="prefix">Lineups </span>${schedules || '<span class="quiet">None</span>'}</td>
 <td><div class="row-actions">${link("editor/" + i, "Edit", "pencil-simple", "btn plain")}${button("use-" + i, "Send", "paper-plane-tilt")}</div></td>
 </tr>`;
}
function dashboardCollection() {
  if (layouts.dashboards === "list")
    return listTable(
      ["Dashboard", "Widget", "On display", "Lineups", "Actions"],
      pages.map(dashboardRow).join("")
    );
  return `<div class="cards">${pages.map((p, i) => `<article class="surface tile" data-name="${esc(p.name)}"><a href="#editor/${i}">${frame(p)}</a><div class="pad row"><div><h3>${link("editor/" + i, esc(p.name))}</h3><small>800 × 480 · ${p.type === "art" ? "Image" : "Grid"}</small></div>${ib("use-" + i, "Send dashboard", "paper-plane-tilt")}</div></article>`).join("")}</div>`;
}
function card(d, i) {
  const p = d.last || pages[d.page];
  return `<article class="card surface">
 <a class="inspect" aria-label="Open ${esc(d.name)} display" href="#display/${i}">${stage(p, i)}</a>
 <div class="meta"><div class="row"><h2>${link("display/" + i, esc(d.name))}</h2>${health(d)}</div>
 <div class="row info"><span>${esc(d.model)}</span><span class="${low(d) ? "amber" : ""}">${power(d)}</span></div>
 <div class="facts"><div><span>Showing</span><b>${esc(p.name)}</b></div>
 <div><span>Next</span><span>${next(i)}</span></div></div>
 <div class="row actions">${link("send/" + i, "Send", "paper-plane-tilt", "btn")}${link("display/" + i, low(d) ? "Check battery" : "Manage", low(d) ? "battery-low" : "sliders-horizontal", "btn")}</div></div></article>`;
}
function home() {
  return (
    title(
      "Displays",
      "Monday, 28 December 2026",
      button("pair", "Add display", "plus", "primary")
    ) +
    `<div class="tools"><div class="tabs">${button("all", "All displays <span>" + displays.length + "</span>", "", attention ? "" : "chosen")}${button("low", "Needs attention <span>" + displays.filter(low).length + "</span>", "", attention ? "chosen" : "")}</div>
 ${viewSwitch()}</div>
 ${displayCollection()}
 <div class="row section"><h2>Recent activity</h2>${link("activity", "View all " + icon("arrow-right"), "", "text")}</div>${activity(historyRows.slice(0, 3))}`
  );
}
function detail() {
  const d = displays[idx],
    p = d.last || pages[d.page];
  return (
    link("displays", "Displays", "arrow-left", "back") +
    title(
      d.name,
      d.model + " · 800 × 480 · " + d.ink,
      link("send/" + idx, "Send to display", "paper-plane-tilt", "btn primary")
    ) +
    `<div class="split"><div class="surface detail">${stage(p, idx)}<div class="pad"><div class="row"><h2>${esc(p.name)}</h2>${badge("Displayed", "ok")}</div>
 <p>Last confirmed ${d.ago}</p>${button("zoom", "View frame", "arrows-out", "spaced")}</div></div>
 <div class="surface pad"><div class="row"><h2>Display health</h2>${health(d)}</div>
 ${low(d) ? '<p class="callout">Connect the display to USB power. Check the battery again after its next wake.</p>' : ""}
 ${fields([
   ["Power", power(d)],
   ["Last check-in", d.ago],
   ["Connection", (d.transport || "REST") + " · Wi-Fi"],
   ["Wake interval", ["5 min", "15 min", "30 min", "1 hour"][d.wake ?? 1]],
   ["Next lineup", next(idx)],
 ])}
 <div class="actions">${link("lineups/" + idx, "Lineups", "stack", "btn")}${button("device", "Display settings", "gear-six")}</div></div></div>
 <div class="row section"><h2>Activity</h2>${link("activity/" + idx, "View all", "arrow-right", "text")}</div>${activity(historyRows.filter((x) => x.d === idx).slice(0, 3))}`
  );
}
const fields = (rows) =>
  `<dl>${rows.map(([a, b]) => `<div class="row"><dt>${a}</dt><dd>${b}</dd></div>`).join("")}</dl>`;
function library() {
  return (
    title(
      "Dashboards",
      "Saved layouts for your displays.",
      button("new", "New dashboard", "plus", "primary")
    ) +
    `<div class="tools"><label class="search">${icon("magnifying-glass")}<input type="search" aria-label="Find a dashboard" placeholder="Find a dashboard" data-search></label>${viewSwitch()}</div>
 ${dashboardCollection()}<p id="none" hidden>No matching dashboards. Try a shorter name.</p>`
  );
}
const types = ["weather", "art", "agenda", "clock", "tasks", "note"];
const names = ["Weather now", "Landscape", "Calendar", "Clock", "Checklist", "Note"];
const icons = ["cloud-sun", "mountains", "calendar-blank", "clock", "list-checks", "note"];
function editor() {
  return (
    link("dashboards", "Dashboards", "arrow-left", "back") +
    title(
      edit.name,
      "Single widget · 800 × 480",
      button("save", "Save changes", "floppy-disk") +
        button("review", "Save & review send", "paper-plane-tilt", "primary")
    ) +
    `<div class="split editing"><div class="surface pad"><label>Dashboard name<input id="name" value="${esc(edit.name)}" maxlength="36"></label>
 <h3 class="spaced">Choose a widget</h3><div class="picker">${types.map((t, i) => button("type-" + i, names[i], icons[i], edit.type === t ? "chosen" : "")).join("")}</div>
 ${edit.type === "note" ? `<label>Message<textarea maxlength="96" id="message">${esc(edit.message || "Back by noon")}</textarea></label>` : ""}
 <p>Preview changes here before saving.</p></div>
 <div class="surface pad big"><div class="row"><h2>Preview</h2>${button("mono", "Simulate monochrome", "eye", "plain")}</div><div id="editor-preview">${frame(edit)}</div>
 <p>Sample data · Actual ink colours depend on your display.</p></div></div>`
  );
}
function lineup() {
  const rows = rules.map(
    (
      r,
      i
    ) => `<div class="rule" data-device="${r.display}"><div class="thumb">${frame(pages[r.page])}</div>
 <div><h3>${esc(r.name)}</h3><small>${esc(pages[r.page].name)}</small></div><span>${r.display < 0 ? badge("No display", "warn") : esc(displays[r.display].name)}</span>
 <span>${time(r.time)}<small>${days[r.days]}</small></span>
 <span>${r.display < 0 ? "Won’t send" : r.on ? badge("Scheduled", "ok") : badge("Paused")}</span>
 ${button("rule-" + i, r.display < 0 ? "Assign" : "Edit", r.display < 0 ? "plus" : "pencil-simple")}</div>`
  );
  return (
    title(
      "Lineups",
      "Schedule when dashboards appear. Times use Melbourne time.",
      button("rule-new", "New lineup", "plus", "primary")
    ) +
    `<div class="tools">${filterSelect()}</div><div class="surface">${rows.join("")}</div><p id="none" hidden>No lineups for this display. Create one to schedule a dashboard.</p>`
  );
}
function ruleForm(n) {
  const r = rules[n] || { name: "", page: 0, time: "09:00", days: 0, on: true, display: filter };
  modal(
    r.name ? "Edit lineup" : "New lineup",
    `<form id="schedule"><label>Name<input name="name" maxlength="32" required value="${esc(r.name)}" placeholder="Morning briefing"></label>
 <label>Display<select name="display" required><option value="">Choose a display</option>${options(displays, r.display)}</select></label>
 ${select("Dashboard", "page", pages, r.page)}
 <div class="pair">${select("Repeat", "days", days, r.days)}<label>At<input type="time" required name="time" value="${r.time}"></label></div>
 <label class="check"><input type="checkbox" name="on" ${r.on ? "checked" : ""}> Enable schedule</label>
 <p class="callout" id="summary" aria-live="polite"></p><button class="primary">Save lineup</button></form>`
  );
  const f = $("#schedule");
  function summary() {
    const { display, page, days: repeat, time: at, on } = f.elements;
    $("#summary").textContent = !display.value
      ? "Choose a display before this can run."
      : !on.checked
        ? "Paused. Nothing will be sent."
        : `${displays[display.value].name} will receive ${pages[page.value].name} at ${at.value ? time(at.value) : "…"} (${days[repeat.value].toLowerCase()}) on its next wake.`;
  }
  f.oninput = summary;
  summary();
  f.onsubmit = (e) => {
    e.preventDefault();
    const data = Object.fromEntries(new FormData(f));
    rules[n === "new" ? rules.length : +n] = {
      ...data,
      display: +data.display,
      page: +data.page,
      days: +data.days,
      on: !!data.on,
    };
    sheet.close();
    if (route === "dashboards") {
      const search = $("[data-search]");
      $(".inventory").outerHTML = dashboardCollection();
      filterSearch(search.value);
    } else go("lineups");
    toast("Lineup saved in this demo");
  };
}
function filterSelect() {
  return `<select aria-label="Filter by display" id="filter"><option value="-1">All displays</option>${options(displays, filter)}</select>`;
}
function events() {
  const rows = historyRows.filter(
    (x) => (filter === -1 || x.d === filter) && (!activityTab || x.state !== "Displayed")
  );
  return (
    title("Activity", "Send history and delivery details.") +
    `<div class="tools"><div class="tabs">${button("recent", "All sends", "", "" + (activityTab ? "" : "chosen"))}${button("pending", "Queued & skipped", "", activityTab ? "chosen" : "")}</div>${filterSelect()}</div>${activity(rows)}`
  );
}
function draft() {
  if (sendKind === 0) return pages[picked];
  if (sendKind === 1) return { type: "note", name: "Note", message: note };
  return upload;
}
function send() {
  return (
    title("Send", "A one-time send leaves your lineup in place.") +
    `<div class="split send"><div class="surface pad"><h2>What to send</h2>
 <div class="picker modes">${["Dashboard", "Note", "Image"].map((s, i) => button("kind-" + i, s, ["squares-four", "note", "image"][i], sendKind === i ? "chosen" : "")).join("")}</div>
 ${sendKind === 0 ? select("Dashboard", "picked", pages, picked) : sendKind === 1 ? `<label>Message<textarea id="note" maxlength="96" placeholder="Type a note">${esc(note)}</textarea></label>` : '<label>Choose a local image<input type="file" accept="image/png,image/jpeg,image/webp" id="upload"></label>'}
 <h2 class="spaced">Send to</h2><div class="destinations">${displays.map((d, i) => `<label class="check"><input name="target" type="checkbox" value="${i}" ${targets.includes(i) ? "checked" : ""}><span><b>${esc(d.name)}</b><small>800 × 480 · ${d.ink}</small></span>${health(d)}</label>`).join("")}</div></div>
 <div class="surface pad review"><h2>Review</h2><div id="proof"></div></div></div>`
  );
}
function proof() {
  if (!targets.includes(preview)) preview = targets[0];
  const d = displays[preview],
    page = draft(),
    valid = page && (sendKind !== 1 || note.trim());
  $("#proof").innerHTML =
    `${targets.length > 1 ? `<label>Preview display<select id="preview">${targets.map((i) => `<option value="${i}" ${preview === i ? "selected" : ""}>${esc(displays[i].name)}</option>`).join("")}</select></label>` : ""}
 ${
   !d
     ? '<p class="callout">Select a display to check how your content will fit.</p>'
     : !valid
       ? '<p class="callout">Add content to preview it here.</p>'
       : `
 <div class="sample ${d.ink === "Monochrome" ? "mono" : ""}">${frame(page)}</div>
 <h3>${esc(d.name)} · 800 × 480</h3><p>${d.ink} preview. The next lineup can replace this frame.</p>
 ${targets.map((i) => `<div class="row sendto"><b>${esc(displays[i].name)}</b><span>Next · ${next(i)}</span></div>`).join("")}`
 }
 ${button("deliver", targets.length === 1 ? "Send to " + esc(d.name) : targets.length ? "Send to " + targets.length + " displays" : "Send", "paper-plane-tilt", "primary spaced", !d || !valid ? "disabled" : "")}
 <small>Simulation only. Nothing leaves this browser.</small>`;
}
function delivery() {
  const page = draft();
  for (const d of targets) {
    historyRows.unshift({
      p: sendKind === 0 ? picked : null,
      frame: { ...page, mono: displays[d].ink === "Monochrome" },
      d,
      state: "Queued",
      source: "Quick send",
      time: "Just now",
    });
  }
  modal(
    "Queued for the next wake",
    `<p>${esc(page.name)} is waiting for ${targets.map((i) => esc(displays[i].name)).join(", ")}. The last confirmed frame stays visible until delivery.</p>
 ${button("confirm", "Simulate display check-in", "check-circle", "primary")}${link("activity", "View queue", "clock", "btn spaced")}`
  );
}
function widgets() {
  return (
    title("Widgets", "Choose an installed widget to start a dashboard.") +
    `<div class="tools"><label class="search">${icon("magnifying-glass")}<input type="search" data-search placeholder="Find a widget" aria-label="Find a widget"></label></div><div class="cards">${names.map((n, i) => `<article class="surface tile" data-name="${n}"><div>${frame({ type: types[i], name: n })}</div><div class="row pad"><h3>${n}</h3>${button("make-" + i, "Use", "plus")}</div></article>`).join("")}</div><p id="none" hidden>No matching sample widgets.</p>`
  );
}
const areas = [
  [
    "Display management",
    "monitor",
    "Pairing, battery, firmware, calibration, buttons and sleep",
    "Open a display to check its last frame and power. Pair a new one from Displays.",
    "displays",
  ],
  [
    "Server & network",
    "hard-drives",
    "Address, REST, MQTT, timezone and automation",
    "Home server · Australia/Melbourne. New battery displays use REST. MQTT is available for always-on clients.",
  ],
  [
    "Connections",
    "plugs",
    "Home Assistant, calendars, rooms, cloud relay and companion app",
    "Connect a calendar and install Room Status before creating a room. A room dashboard shows bookings from its calendar feed.",
    "widgets",
  ],
  [
    "Appearance",
    "palette",
    "Admin theme, display colours and fonts",
    "Switch the admin theme here. Display themes are separate and can affect several dashboards.",
    "theme",
  ],
  [
    "Privacy & access",
    "lock-key",
    "Password, online features, API tokens and trusted networks",
    "Online features are off in this demo. No usage data is sent.",
  ],
  [
    "Updates & backups",
    "archive",
    "Server updates, backup, restore and migration",
    "Backups cover this installation. Use a dashboard bundle to transfer selected content between servers.",
  ],
  [
    "Widgets & services",
    "puzzle-piece",
    "Installed widgets, catalog, AI providers and spending limits",
    "Installed widgets appear in the widget picker. Check provider costs before enabling generated images.",
    "widgets",
  ],
  [
    "Diagnostics",
    "pulse",
    "Send history, events, logs and local stats",
    "Begin with send history. Compare a missing confirmation with the last check-in before retrying.",
    "activity",
  ],
];
function settings() {
  return (
    title("Settings", "Home server · Self-hosted") +
    `<div class="tools"><label class="search">${icon("magnifying-glass")}<input type="search" placeholder="Find a setting" aria-label="Find a setting" data-search></label></div>
 <div class="surface directory">${areas.map(([n, i, desc], j) => `<button data-name="${n} ${desc}" data-do="area-${j}">${icon(i)}<span><b>${n}</b><small>${desc}</small></span>${icon("caret-right")}</button>`).join("")}</div><p id="none" hidden>No matching settings. Try “network” or “battery”.</p>`
  );
}
function setup() {
  return `<div class="setup">${link("displays", "Exit first-run demo", "arrow-left", "back")}
 <div class="surface split"><div class="pad"><h1>Connect your first display</h1>
 <p>Turn on your display and point it at this server. You can also build a dashboard while you wait.</p>
 <p class="callout">Server time zone · Australia/Melbourne</p>
 ${button("pair", "Find a display", "broadcast", "primary spaced")}${link("dashboards", "Explore dashboards first", "squares-four", "btn spaced")}
 <details><summary>Using MQTT?</summary>Choose an existing broker or the built-in broker when you add your display.</details>
 <small>Online features stay off unless you opt in under Settings.</small></div>${stage(pages[3])}</div></div>`;
}
function pairing() {
  modal(
    "Add display",
    `<p>Choose the connection your display supports.</p><div class="directory">
 ${[
   ["Hallway", "Found on this network · REST"],
   ["Pair with a code", "For displays that ask for six digits"],
   ["MQTT", "For an existing broker"],
 ]
   .map(
     ([n, t], i) =>
       `<button data-do="pairvia-${i}">${icon(["broadcast", "numpad", "plugs"][i])}<span><b>${n}</b><small>${t}</small></span>${icon("caret-right")}</button>`
   )
   .join("")}</div><small>Sample devices only</small>`
  );
}
function register(i) {
  modal(
    "Connect display",
    `<p>${["Hallway announced itself on your local network. Confirm the name on the display before adding it.", "Sample pairing code <b>246 810</b>. Enter it on the display. Real codes expire in 10 minutes.", "Sample broker connected. Select the name shown on your MQTT display."][i]}</p>
 <form id="register"><label>Display name<input required maxlength="30" name="name" value="Hallway"></label>
 <button class="primary">Simulate pairing &amp; send clock</button></form>`
  );
  $("#register").onsubmit = (e) => {
    e.preventDefault();
    displays.push({
      name: e.target.elements.name.value,
      model: "E-paper 7.5″",
      power: 98,
      ago: "Just now",
      page: 3,
      last: { ...pages[3] },
      ink: "Monochrome",
      transport: i === 2 ? "MQTT" : "REST",
    });
    historyRows.unshift({
      frame: { ...pages[3] },
      d: displays.length - 1,
      state: "Displayed",
      time: "Just now",
      source: "Starter dashboard",
    });
    go("display/" + (displays.length - 1));
    toast("Test clock displayed");
  };
}
function render() {
  sheet.close();
  let [path, id] = location.hash.slice(1).split("/");
  if (path === "main" && route) return;
  const views = {
    displays: home,
    display: detail,
    dashboards: library,
    editor,
    lineups: lineup,
    activity: events,
    send,
    widgets,
    settings,
    setup,
  };
  route = Object.hasOwn(views, path) ? path : "displays";
  if (Object.hasOwn(layouts, route) && (id === "list" || id === "grid")) layouts[route] = id;
  idx = Number.isInteger(+id) && +id >= 0 ? +id : 0;
  if (route === "editor") {
    if (!pages[idx]) idx = 0;
    edit = { ...pages[idx] };
  }
  if (route === "display" && !displays[idx]) idx = 0;
  if (route === "send") {
    targets = id !== undefined && String(idx) === id && displays[idx] ? [idx] : [];
    const requested = Number(location.hash.split("/")[2]);
    picked = Number.isInteger(requested) && pages[requested] ? requested : 0;
    preview = targets[0];
    note = "";
    upload = null;
    sendKind = 0;
  }
  filter = id !== undefined && String(idx) === id && displays[idx] ? idx : -1;
  const active = activeNav();
  chrome(active);
  document.body.classList.toggle("first", route === "setup");
  $("#main").innerHTML = views[route]();
  if (route === "send") proof();
  if (route === "lineups") filterRules();
  document.title = $("h1").textContent + " · Tesserae demo";
  if (document.activeElement !== document.body || location.hash)
    $("#main").focus({ preventScroll: true });
  scrollTo(0, 0);
}
function filterRules() {
  const rules = document.querySelectorAll(".rule");
  for (const row of rules) row.hidden = filter !== -1 && +row.dataset.device !== filter;
  $("#none").hidden = !!$(".rule:not([hidden])");
}
function save() {
  if (edit.type === "note" && edit.message !== undefined && !edit.message.trim()) {
    toast("Enter a message");
    $("#message").focus();
    return false;
  }
  if (!edit.name.trim()) {
    toast("Give the dashboard a name");
    $("#name").focus();
    return false;
  }
  pages[idx] = { ...edit };
  toast("Dashboard saved in this demo");
  return true;
}
document.addEventListener("click", (e) => {
  if (e.target.closest(".skip")) {
    e.preventDefault();
    $("#main").focus();
    return;
  }
  const el = e.target.closest("[data-do]");
  if (!el) return;
  const [a, arg] = el.dataset.do.split("-"),
    n = +arg;
  switch (a) {
    case "close":
      sheet.close();
      break;
    case "more":
      modal("More", `<nav>${$("#rail nav").innerHTML}</nav>${$("#rail footer").innerHTML}`);
      break;
    case "theme":
      document.body.classList.toggle("night");
      sheet.close();
      chrome(activeNav());
      break;
    case "grid":
    case "list": {
      const query = $("[data-search]")?.value;
      layouts[route] = a;
      history.replaceState(null, "", "#" + route + "/" + a);
      $("#main").innerHTML = route === "displays" ? home() : library();
      if (query) {
        const input = $("[data-search]");
        input.value = query;
        filterSearch(query);
      }
      $("[data-do=" + a + "]").focus({ preventScroll: true });
      break;
    }
    case "all":
    case "low":
      attention = a === "low";
      $("#main").innerHTML = home();
      $("[data-do=" + a + "]").focus();
      break;
    case "pair":
      pairing();
      break;
    case "pairvia":
      register(n);
      break;
    case "zoom":
      modal("Last confirmed frame", frame(displays[idx].last || pages[displays[idx].page]));
      break;
    case "device": {
      const d = displays[idx];
      modal(
        "Display settings",
        `<form id="device"><label>Display name<input name="name" required maxlength="30" value="${esc(d.name)}"></label>
  ${select("Wake interval", "wake", ["5 min", "15 min", "30 min", "1 hour"], d.wake ?? 1)}<p>Shorter intervals can use more battery.</p>
  <button class="primary">Save changes</button></form>`
      );
      $("#device").onsubmit = (ev) => {
        ev.preventDefault();
        d.name = ev.target.elements.name.value;
        d.wake = +ev.target.elements.wake.value;
        render();
        toast("Display settings updated");
      };
      break;
    }
    case "new":
    case "make": {
      const t = a === "new" ? 0 : n;
      modal(
        "New dashboard",
        `<form id="create"><label>Name<input name="name" required maxlength="36" placeholder="Kitchen briefing"></label>${select("Starter widget", "widget", names, t)}
  <p>Try a one-cell grid on a test display. You can choose a real display when you send.</p><button class="primary">Create dashboard</button></form>`
      );
      $("#create").onsubmit = (ev) => {
        ev.preventDefault();
        const f = ev.target.elements;
        pages.push({ name: f.name.value, type: types[f.widget.value] });
        go("editor/" + (pages.length - 1));
      };
      break;
    }
    case "type":
      if (edit.type === types[n]) break;
      edit.type = types[n];
      delete edit.message;
      $("#main").innerHTML = editor();
      $("[data-do=type-" + n + "]").focus();
      break;
    case "mono":
      el.setAttribute("aria-pressed", $("#editor-preview").classList.toggle("mono"));
      break;
    case "save":
      save();
      break;
    case "review":
      if (save()) go("send/any/" + idx);
      break;
    case "use":
      go("send/any/" + n);
      break;
    case "rule":
      ruleForm(arg);
      break;
    case "kind":
      sendKind = n;
      $("#main").innerHTML = send();
      proof();
      $("[data-do=kind-" + n + "]").focus();
      break;
    case "deliver":
      delivery();
      break;
    case "wake":
    case "confirm":
      for (const target of a === "wake" ? [n] : targets) {
        const pending = historyRows.filter((x) => x.state === "Queued" && x.d === target);
        if (!pending.length) continue;
        const d = displays[target];
        for (const old of pending.slice(1)) old.state = "Skipped";
        pending[0].state = "Displayed";
        d.page = pending[0].p;
        d.last = { ...pending[0].frame };
        d.ago = "Just now";
      }
      attention = false;
      go("displays");
      toast("Displays checked in · Demo updated");
      break;
    case "recent":
    case "pending":
      activityTab = +(a === "pending");
      $("#main").innerHTML = events();
      $("[data-do=" + a + "]").focus();
      break;
    case "event": {
      const x = historyRows[n];
      modal(
        esc(x.frame.name),
        frame(x.frame) +
          fields([
            ["Display", esc(displays[x.d].name)],
            ["Status", x.state],
            ["Source", x.source],
            ["Time", x.time],
          ]) +
          link("display/" + x.d, "Open display", "monitor", "btn") +
          (x.state === "Queued"
            ? button("wake-" + x.d, "Simulate display check-in", "check-circle", "primary spaced")
            : "")
      );
      break;
    }
    case "area": {
      const [name, , , desc, path] = areas[n];
      modal(
        name,
        `<p>${desc}</p>` +
          (path === "theme"
            ? button("theme", "Switch theme", "moon")
            : path
              ? link(path, "Open " + path, "arrow-right", "btn")
              : "<small>Settings overview only in this prototype.</small>")
      );
      break;
    }
  }
});
function filterSearch(query) {
  for (const item of document.querySelectorAll("[data-name]"))
    item.hidden = !item.dataset.name.toLowerCase().includes(query.toLowerCase().trim());
  const visible = !!$("[data-name]:not([hidden])");
  $("#none").hidden = visible;
  if ($(".inventory")) $(".inventory").hidden = !visible;
}
document.addEventListener("input", ({ target: t }) => {
  if (t.matches("[data-search]")) filterSearch(t.value);
  if (t.id === "note") {
    note = t.value;
    proof();
  }
  if (t.id === "name") {
    edit.name = t.value;
    $("h1").textContent = edit.name || "Untitled";
  }
  if (t.id === "message") {
    edit.message = t.value;
    $("#editor-preview").innerHTML = frame(edit);
  }
});
document.addEventListener("change", ({ target: t }) => {
  if (t.name === "target") {
    targets = [...document.querySelectorAll("[name=target]:checked")].map((x) => +x.value);
    proof();
  }
  if (t.name === "picked") {
    picked = +t.value;
    proof();
  }
  if (t.id === "preview") {
    preview = +t.value;
    proof();
    $("#preview").focus();
  }
  if (t.id === "upload") {
    const file = t.files[0];
    upload =
      file && ["image/png", "image/webp", "image/jpeg"].includes(file.type)
        ? { image: URL.createObjectURL(file), name: file.name }
        : null;
    proof();
  }
  if (t.id === "filter") {
    filter = +t.value;
    if (route === "activity") {
      $("#main").innerHTML = events();
      $("#filter").focus();
    } else filterRules();
  }
});
document.addEventListener("click", (e) => {
  if (e.target.closest("dialog a")) sheet.close();
});
window.onhashchange = render;
render();
