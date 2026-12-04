/* The Dashboards page's "Display sleep interval" rows (#629).
 *
 * Each row is a display the dashboard is bound to and how often it wakes,
 * drawn by the server (app/dashboard_wake.py). This adds the warning under a
 * row when the dashboard is sent or redrawn there more often than the display
 * wakes, in the lineup editor's own words: static/lineup_wake.js, which must
 * load first.
 *
 * warnings() is a pure function of a row, so tests/dashboard_wake_check.mjs
 * runs it in node. A classic script: window.TesseraeDashboardWake.
 */
(function (root) {
  "use strict";

  // The warnings for one display row: {id, name, wake_minutes, feeds}, where
  // a feed is {every, noun, lineup?} (sent or redrawn every N minutes) or
  // {dwell, lineup} (shown for N minutes in a rotation). `page` is the
  // dashboard's name.
  function warnings(row, page) {
    const W = root.TesseraeLineupWake;
    const wake = Number(row && row.wake_minutes) || 0;
    if (!W || !wake) return [];
    const out = [];
    for (const feed of row.feeds || []) {
      let text = "";
      if (feed.dwell) {
        const skip = W.skipWarning({ name: row.name, wake, dwells: [feed.dwell] });
        if (skip) text = `In ${feed.lineup}, shown for ${W.mins(feed.dwell)}. ${skip.text}`;
      } else {
        const warn = W.cadenceWarning({
          name: row.name,
          wake,
          every: feed.every,
          noun: feed.noun || "sends",
        });
        if (warn)
          text =
            feed.noun === "updates"
              ? `${page} updates every ${W.mins(feed.every)} while shown. ${warn.text}`
              : `${feed.lineup} sends it every ${W.mins(feed.every)}. ${warn.text}`;
      }
      if (text && !out.includes(text)) out.push(text);
    }
    return out;
  }

  function init(scope) {
    (scope || document).querySelectorAll("[data-wake-display]").forEach((el) => {
      const slot = el.querySelector("[data-wake-warn]");
      if (!slot) return;
      let row;
      try {
        row = JSON.parse(el.getAttribute("data-wake-display"));
      } catch {
        return;
      }
      const found = warnings(row, el.getAttribute("data-wake-page") || "This dashboard");
      slot.textContent = "";
      found.forEach((text) => {
        const line = document.createElement("span");
        line.className = "dx-wake-warn-line";
        line.textContent = text;
        slot.appendChild(line);
      });
      slot.hidden = !found.length;
      el.classList.toggle("has-warning", !!found.length);
    });
  }

  root.TesseraeDashboardWake = { warnings, init };
  if (root.document) {
    if (document.readyState === "loading")
      document.addEventListener("DOMContentLoaded", () => init());
    else init();
  }
})(typeof window !== "undefined" ? window : globalThis);
