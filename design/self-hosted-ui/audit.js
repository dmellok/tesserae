const cases = [
  [
    "Home",
    "Know what each panel shows",
    "After setup, Send opens with an empty composer. Give the home screen to last confirmed frames, scheduled changes and health. Keep a compact list for larger fleets and let regular senders choose their starting page.",
    "1440-empty-send",
    "1440displays",
    "displays",
  ],
  [
    "Display list",
    "Check several displays at once",
    "Scan the last confirmed frame, battery and next update across the fleet. Filter to Needs attention, then switch views. The filter stays in place.",
    "1440-settings-devices",
    "1440displayslist",
    "displays/list",
  ],
  [
    "Dashboard list",
    "Find the right dashboard before editing",
    "Compare thumbnails, widgets, active displays and lineup assignments. Search for a dashboard, then switch between Grid and List without losing the results.",
    "1440-pages",
    "1440dashboardslist",
    "dashboards/list",
  ],
  [
    "Pairing",
    "Lead with the display the owner has",
    "After password setup, show detected hardware and a starter clock. Offer a code if the client asks for one. Keep broker configuration accessible and explain optional reporting separately.",
    "390-empty-onboarding-device",
    "390setup",
    "setup",
  ],
  [
    "Send",
    "Tie the preview to a selected display",
    "The captured form targets Lounge while previewing Kitchen Pi. In the prototype, select Living room and untick Kitchen. The remaining display owns the preview and the button names it.",
    "1440-mismatch",
    "1440send0",
    "send/0",
  ],
  [
    "Editor",
    "Make the first choice visible",
    "On a phone, an empty frame consumes the space where the first action should be. Offer a starter widget first and show its result immediately below the picker. Keep advanced layouts available.",
    "390-grid",
    "390editor0",
    "editor/0",
  ],
  [
    "Lineups",
    "Separate a schedule from a delivery",
    "The bottom row on the left has no display but says Live. Treat assignment as a prerequisite. Try assigning Night mode and enabling its schedule. Retain the existing timeline for complex setups.",
    "1440-decks",
    "1440lineups",
    "lineups",
  ],
  [
    "Device health",
    "Explain what needs attention",
    "The existing device page combines status, configuration and troubleshooting. Put the last frame and recovery step first. These two sample devices illustrate different states.",
    "390-settings-devices-lounge",
    "390display2",
    "display/2",
  ],
  [
    "Settings",
    "Use familiar search terms",
    "On System, the active tab falls outside the initial phone viewport. Search for “battery”, “backup” or “MQTT” in the proposed index instead.",
    "390-settings-system",
    "390settings",
    "settings",
  ],
];
const findings = [
  // Priority, area, heading, evidence, recommendation, acceptance check, capture, implementation reference, demo
  [
    1,
    "Send",
    "The preview can show a deselected display",
    "Type a note, tick Kitchen Pi (800 × 480), tick Lounge (1600 × 1200), then untick Kitchen Pi. On both widths the only checked value was lounge. The preview stayed on kitchen_pi and the button said “Push to 1 display”. This demonstrates a preview mismatch. No frame was sent.",
    "Reconcile the preview on every selection change. Allow switching among checked targets, name the sole recipient on the button and keep its preview before the action on phones. Offer a separate test preview with no targets.",
    "Test A, A+B, B, none and form validation recovery. The preview is always selected or explicitly labelled as a test. The summary lists every target once.",
    "390-mismatch2",
    "static/pages/send.js:619–648",
    "send/0",
  ],
  [
    1,
    "Lineups",
    "An unassigned schedule is labelled Live",
    "With a weekday interval inside its time window, the “Not on a display yet” section showed Live and a queued time. The device Schedule section called the same dashboard “unbound · won’t send”. Another row had a live rotation with an offline display and nothing sent yet.",
    "Resolve missing destinations before time-window state. Reserve “Displayed” for confirmed frames. Use “Scheduled”, “Waiting for wake” and “Held by condition” when supported by the server. Keep this consistent in server HTML and live redraws.",
    "An orphan has one Assign action and no delivery claim. Test orphan, removed device, paused, offline, active and held states after a live refresh.",
    "1440-decks",
    "app/lineups_view.py:3477–3489",
    "lineups",
  ],
  [
    1,
    "Accessibility",
    "The default admin shell tries to prevent zoom",
    "The viewport includes maximum-scale=1 and user-scalable=no when mobile_zoom_lock is enabled by default. The shell also cancels gesture events. Browser enforcement varies. The opt-out is inside Settings.",
    "Allow zoom by default. Keep gestures local to the interactive canvas and provide explicit zoom controls. Use readable input sizes to reduce unwanted focus zoom.",
    "Check 200% zoom, text enlargement, and pinch zoom on physical phones. The active field, focused action and validation text stay reachable above fixed bars.",
    "",
    "templates/_base.html:20–31, 123–131",
    "",
  ],
  [
    1,
    "Freeform editor",
    "Keyboard users can skip essential tools",
    "In a fresh desktop canvas, ten visible role=button elements had a negative tab index, including Simulate e-ink, Images, Preview, Settings and Share. Some commands have shortcuts. Tab alone cannot reach those elements.",
    "Use native buttons with accessible names and pressed or disabled states. Alternatively implement one focusable toolbar with arrow-key navigation. Restore focus after dialogs.",
    "Without a pointer, insert a widget, preview, undo, choose a target and return from a dialog. Inactive controls are announced correctly.",
    "1440-canvas",
    "templates/panels_editor.html:149–186",
    "",
  ],
  [
    2,
    "Navigation",
    "It takes several views to explain a stale panel",
    "The root sends returning visitors to Send. Devices sits in Settings. Lineups already has on-screen and next information, History has push attempts and the device detail has diagnostics. The default Send screen cannot answer what was last displayed.",
    "Add Displays to the main navigation. Share one status summary across the home view, device page and Lineups. Keep an optional Send landing preference and all existing links.",
    "From home locate a low battery, last update, next lineup and device settings without entering server configuration. Provide a useful state without a thumbnail.",
    "1440-empty-send",
    "app/app_factory.py:1670–1677",
    "displays",
  ],
  [
    2,
    "First run",
    "The first decision after welcome is a long opt-in",
    "The welcome summary names four steps. The progress strip has six, including Help out before timezone. Its phone document measured 1,408 px, with neither choice visible initially. The registered and unregistered states need different next actions.",
    "Keep reporting off by default. Present a short neutral explanation and equal choices after first success, with exact payload details available. Preserve an offline path, skip, timezone confirmation and setup-token instructions.",
    "A fresh user can reach a starter clock without agreeing to reporting. They can see both choices together and change the decision later.",
    "390-empty-onboarding-share",
    "templates/onboarding.html:23–37, 380–409",
    "setup",
  ],
  [
    2,
    "Pairing",
    "Guidance promises a code, then waits for discovery",
    "The REST transport step describes a six-digit code and shows an API path. The next screen waits for a panel announcement and folds code pairing away. A person following the earlier instruction must reinterpret it.",
    "Ask what the panel shows. Offer discovered device, asks for a code, or MQTT. Explain what to do if nothing appears. Keep the single-use expiry visible and show the first confirmed frame.",
    "Use the same flow from onboarding and Devices. Test discovered hardware, expired code, no hardware, existing broker and Home Assistant ingress.",
    "390-empty-onboarding-device",
    "templates/onboarding.html:64–78, 154–211",
    "setup",
  ],
  [
    2,
    "Mobile shell",
    "The same discovery competes with the current task",
    "With two new devices, the phone header and page notice repeat discovery. After scrolling Send, two discovery chips appear together. The desktop sidebar also clips device identifiers. These are conditional states.",
    "Use one count linking to a review list. Show names and addresses inside it. Move the nonurgent usage reminder away from active tasks and allow hardware names to wrap.",
    "With two discoveries and an unanswered consent choice, keep one discovery action in view. Test narrow and expanded rails with long IDs.",
    "390-mismatch2",
    "templates/_base.html:218–234, 418–448, 594–608",
    "displays",
  ],
  [
    2,
    "Dashboard grid",
    "The first required action is below an empty preview",
    "A new grid dashboard at 390 px opened on a large empty preview above Discard, disabled Done and the dock. At 1440 × 900 the sticky footer partly covered “Next: choose a layout”. The initial phone document was 2,262 px tall.",
    "Put a compact sample next to the active step. Reuse one footer for Next or Done, reserve space below the last field and explain the relationship between autosave and Discard.",
    "At 390 × 844, a new owner can start from the initial viewport and continue with a test display. At desktop height, the primary control clears the footer.",
    "390-grid",
    "templates/page_editor_v2.html",
    "editor/0",
  ],
  [
    2,
    "Dashboard library",
    "An empty library still asks for filtering and layout decisions",
    "With no pages the creation form, layout, size, search, display grouping and archive controls appear together. After registering devices the create form hides size and the grid wizard asks where to show the page. “Send now” leads to the one-off composer.",
    "Lead with starter, blank grid, freeform or import. Explain the target and size before layout. Offer Send from a saved item, preserving bindings. Keep search, bulk actions and Archive for populated lists.",
    "Without hardware, create and preview a correctly sized layout. With hardware, send an existing dashboard without re-entering its content.",
    "390-empty-pages",
    "templates/pages_list.html:29–96",
    "dashboards",
  ],
  [
    2,
    "Lineup creation",
    "Two entry points look like different setup tasks",
    "Set up a display launches a timing wizard. New lineup starts a three-step editor. Neither means hardware pairing. Pause everything is a link to global Automation settings, with a wider effect than the visible list.",
    "Use a single New lineup entry with choices to send at a time, rotate, or navigate by hand. Label the link “Global pause settings”. Retain the existing wizard and full editor under those choices.",
    "An operator can choose a daily send versus a rotation, describe the next expected change and distinguish pausing one rule from pausing all automation.",
    "390-decks",
    "templates/decks.html:31–61",
    "lineups",
  ],
  [
    2,
    "Devices",
    "Phone filters truncate their own meaning",
    "With two registered devices, the search box showed “Se” and the transport filter “All tr”. The hardware list combines model, link and status. Detail includes Display, Schedule, Controls, Power, Troubleshooting and Remove.",
    "Use a full-width search and one Filters action with a count. Separate current state from adjustments. Preserve raw identifiers, calibration, firmware, battery history, controls, logs and access-token tools under clear sections.",
    "Filter by connection and state at 320 px, clear both, then find the last check-in. Distinguish mains, unknown battery, sleeping, overdue and never seen.",
    "390-settings-devices",
    "templates/_devices_list.html",
    "display/2",
  ],
  [
    2,
    "Settings",
    "Server and System are hard to distinguish",
    "The production settings definition has 13 entries. On a phone, System opens under “Settings” with the active tab outside the visible strip. Server measured 7,515 px and System 5,206 px. Setup points password changes toward Server while the authentication controls are under System.",
    "Add a searchable index with aliases and specific page headings. Separate network, access, privacy, backups and updates. Correct password guidance and return users to the edited section.",
    "Search password, timezone, broker, update and backup. Each lands at the correct control with the section title visible. Existing URLs still work.",
    "390-settings-system",
    "templates/_settings_nav.html:14–40",
    "settings",
  ],
  [
    2,
    "Widgets",
    "The catalog and installed list serve different jobs",
    "The installed index mixes 44 plugins including fonts and services. The catalog showed 125 items. At 390 px its first screen ended in the filters and the document measured 26,760 px. The lede tells users to load selections from Restart required.",
    "Default to usable widgets and show dependencies separately. Keep search, compatibility and a compact filter action up front. For installs show review, restart pending, ready and a return to the dashboard.",
    "Find an installed widget and a compatible catalog item. Preserve filters on return. Explain restart impact and distinguish a disabled online catalog from no results.",
    "390-plugins-browse",
    "templates/plugins_browse.html",
    "widgets",
  ],
  [
    2,
    "Delivery history",
    "Push attempts, actual paints and debugging live apart",
    "History describes pushes as landed. Stats counts frames painted separately. Events lists up to 100 recent events and Logs distinguishes watching from recording. Empty History still shows source and skipped/background filters.",
    "Open with a display-specific outcome and timestamp. Link to correlated events and logs where available. Keep retention limits clear, avoid guessing event matches and keep local statistics available.",
    "Compare a skipped frame, failed render, queued push and confirmed paint. From each show an explanation and recovery action without requiring raw logs.",
    "390-history",
    "templates/history.html",
    "activity",
  ],
  [
    2,
    "Rooms & feeds",
    "A room can be saved with a blank output",
    "Rooms warns that missing Room Status produces blank rows, then shows a separate missing-calendar prompt. Calendar Feeds puts CalDAV discovery and Home Assistant before direct iCal URL entry.",
    "Use a prerequisite checklist. Let people choose URL, CalDAV or Home Assistant, then return to the room draft. Label incomplete rooms as drafts until the widget and feed work.",
    "Configure prerequisites in either order. A missing dependency remains visible and a working room preview shows its calendar source.",
    "390-settings-rooms",
    "templates/settings_rooms.html",
    "",
  ],
  [
    2,
    "Firmware & power",
    "A queued update is easy to confuse with completion",
    "Firmware explains the next-heartbeat process, offline import and the Visionect exception in text before the device list. With no check-ins, rows have no installed report. Battery history starts with a technical field name.",
    "Lead with per-device readiness, last contact and next action. Keep the manual offline option and show the actual device-specific update path. Only report a completed update after version confirmation.",
    "Test never seen, manual import, waiting, failed, USB-only and confirmed states. Keep bulk rollout separate. For battery, explain when the first estimate can appear.",
    "390-settings-firmware",
    "templates/settings_firmware.html",
    "display/2",
  ],
  [
    2,
    "Feedback",
    "Transient messages share a dismissal timer",
    "The base shell schedules dismissal of every data-flash card after about five seconds. A user reading a long form or changing tabs can miss the result. Dedicated inline errors already exist in parts of the product.",
    "Keep errors and required follow-up visible until resolved or dismissed. Announce success politely. Maintain a durable result for background jobs and preserve field values on failure.",
    "Trigger a validation failure and leave the page idle for ten seconds. A keyboard user can still find the error, reach its field and retry without retyping.",
    "",
    "templates/_base.html:770–786",
    "",
  ],
  [
    3,
    "Archive & transfer",
    "Three export scopes need clearer names",
    "Dashboard bundles, display transfers and full system migration serve different purposes. Bundle import previews JSON. Migration uses a ZIP with separate identity choices. The archive explains retained links and deletion already checks lineup dependencies.",
    "Name exports by contents, show included credentials and omissions in plain language, and preserve review before applying. Offer Archive before Delete when eligible. Keep affected lineups and backup recovery visible.",
    "Choose a transfer for one dashboard versus an entire server. Identify what will be overwritten and how to recover before confirming.",
    "390-pages-tab=archived",
    "templates/bundle_import.html",
    "",
  ],
  [
    3,
    "Appearance",
    "Admin theme, design mode and panel theme are separate",
    "“New design” switches Paper and Classic. The adjacent theme control changes admin light or dark mode. Settings → Themes changes the output of every dashboard using a preset.",
    "Name the admin choices directly and put them together. Give display themes a preview in a real dashboard and an affected-dashboard count before shared edits.",
    "Switch the admin theme without changing a display. Before saving a shared palette, identify every affected dashboard.",
    "",
    "templates/_ui_switch.html",
    "settings",
  ],
  [
    3,
    "Plugin tools",
    "Data setup does not always lead back to composition",
    "Gallery describes folder-name constraints and host paths. Todo starts with a list. GTFS Stop Finder explains copying a stop ID into a cell. Each tool asks the user to understand how its data becomes a widget.",
    "Link to the right tool from the editor and return with the created folder, list, feed or stop selected. Preserve external-folder read-only messaging and GTFS offline examples.",
    "Create a list or choose a transit stop, return to the original dashboard and preview it without copying an identifier.",
    "390-plugins-gtfs-",
    "plugins/gtfs/templates/gtfs/index.html",
    "widgets",
  ],
  [
    3,
    "Connected services",
    "Different account flows need clear boundaries",
    "Companion issues expiring phone codes. Relay registers a server. Meural sends credentials to Netgear. Generative AI offers provider keys, shared limits and widget budgets. Similar setup language covers very different results.",
    "Name the party being connected, what leaves the server, whether charges can apply and where to revoke access. Preserve masked secrets, code expiry and spending controls. Keep optional integrations out of required setup.",
    "Before submitting, identify the recipient and scope. After connecting, locate status, disconnect and any applicable spending limit.",
    "390-settings-meural-login",
    "templates/settings_genai.html",
    "settings",
  ],
  [
    3,
    "Diagnostics",
    "Technical controls need a task entry point",
    "The calibration page mixes native-palette test sends and adjustments. Touch monitor maps coloured outcomes to a legend. Logs can watch a lower level than is being recorded and explains the mismatch below the controls.",
    "Start with “Wrong colours”, “Tap did nothing” or “Missing logs”. Explain that a test pattern changes the display. Pair markers with text, keep raw data available and show log capture scope next to the watch filter.",
    "Identify the target before sending a calibration pattern. Interpret touch outcomes without colour. Explain when a log-level change expires.",
    "390-logs",
    "templates/touch_monitor.html",
    "",
  ],
];
const el = (s) => document.querySelector(s);
function choices(target, labels, callback) {
  const container = el(target);
  container.innerHTML = labels.map((x) => `<button type="button">${x}</button>`).join("");
  const items = [...container.children];
  items.forEach(
    (button, i) =>
      (button.onclick = () => {
        items.forEach((b) => b.setAttribute("aria-pressed", String(b === button)));
        callback(i);
      })
  );
  items[0].click();
}
choices(
  "#cases",
  cases.map((c) => c[0]),
  (i) => {
    const [, title, desc, old, after, path] = cases[i];
    const shot = (caption, src) =>
      `<figure><figcaption>${caption}</figcaption><a href="${src}"><img src="${src}" alt="${caption} · ${title}. Open full-size capture."></a></figure>`;
    el("#comparison").innerHTML =
      `<div class="row"><div><h2>${title}</h2><p>${desc}</p></div><a class="btn" href="index.html#${path}">Try this flow <i class="ph ph-arrow-up-right" aria-hidden="true"></i></a></div>
 <div class="shots ${old.startsWith("390") ? "phone" : ""}">${shot("Current", "before/" + old + ".jpg")}${shot("Proposed", "after/new" + after + ".jpg")}</div>`;
  }
);
const levels = ["All", "Fix first", "Next", "Refine"];
const expand = el("#expand");
choices(
  "#filters",
  levels.map((x, i) => x + " (" + findings.filter((f) => !i || f[0] === i).length + ")"),
  (filter) => {
    expand.textContent = "Expand all";
    el("#findings-list").innerHTML = findings
      .filter((f) => !filter || filter === f[0])
      .map(
        ([level, area, head, obs, fix, test, shot, ref, demo], i) => `
 <details ${i === 0 ? "open" : ""}><summary><span class="badge ${["", "urgent", "warn", ""][level]}">${levels[level]}</span><span class="area">${area}</span><b>${head}</b></summary>
 <div class="body"><p>${obs}</p><p><strong>Change</strong> &nbsp;${fix}</p><p><strong>Check</strong> &nbsp;${test}</p>
 <div class="evidence">${shot ? `<a href="before/${shot}.jpg">Current capture</a>` : ""}${demo ? `<a href="index.html#${demo}">Try mockup</a>` : ""}<code>${ref}</code></div></div></details>`
      )
      .join("");
  }
);
expand.onclick = () => {
  const open = expand.textContent === "Expand all";
  document.querySelectorAll("details").forEach((d) => (d.open = open));
  expand.textContent = open ? "Collapse all" : "Expand all";
};
