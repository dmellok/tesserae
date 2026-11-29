// Live mode (experimental, the ``live`` feature switch). Loaded only when a
// dashboard is opened with ``?live=1``: a browser that stays on the page, on a
// display driven by a computer (an e-ink monitor, a kiosk tablet) instead of
// one that is sent a rendered frame.
//
// Three jobs, and nothing else:
//   1. Fit the composition to the window. It is laid out at the panel's own
//      size, exactly as a push renders it, then scaled and centred.
//   2. Poll ``?live=data`` and apply fresh data in place: a widget re-renders
//      through composer.js, a code element is handed the data (ctx.onData) so
//      an animation keeps running, anything else is redrawn by decorate.js.
//   3. Reload when the dashboard itself was edited (its revision changed).
(function () {
  "use strict";
  var cfg = window.__TESSERAE_LIVE;
  if (!cfg) return;
  var board = document.getElementById("panels-board") || document.querySelector(".panel");
  if (!board) return;

  // -- 1. fit ---------------------------------------------------------------
  var root = document.documentElement;
  root.style.height = "100%";
  root.style.overflow = "hidden";
  document.body.style.height = "100%";
  document.body.style.overflow = "hidden";
  document.body.style.cursor = "none";
  // Letterbox in the board's own colour so the bars read as more of the page.
  var boardBg = getComputedStyle(board).backgroundColor;
  if (boardBg && boardBg !== "rgba(0, 0, 0, 0)") root.style.background = boardBg;
  board.style.transformOrigin = "0 0";

  function fit() {
    var bw = board.offsetWidth || 1;
    var bh = board.offsetHeight || 1;
    var s = Math.min(window.innerWidth / bw, window.innerHeight / bh);
    var ox = Math.round((window.innerWidth - bw * s) / 2);
    var oy = Math.round((window.innerHeight - bh * s) / 2);
    board.style.transform = "translate(" + ox + "px," + oy + "px) scale(" + s + ")";
  }
  fit();
  window.addEventListener("resize", fit);

  // Keep the screen awake where the browser allows it; a refusal is fine.
  function wake() {
    try {
      if (navigator.wakeLock && document.visibilityState === "visible") {
        navigator.wakeLock.request("screen").catch(function () {});
      }
    } catch {
      /* unsupported */
    }
  }
  wake();
  document.addEventListener("visibilitychange", wake);

  // -- 2. data --------------------------------------------------------------
  function decoNode(id) {
    return document.querySelector('.deco[data-el-id="' + CSS.escape(String(id)) + '"]');
  }
  // Last record applied per non-widget element, as canonical JSON. Seeded from
  // what the template printed, so the first poll only touches what changed.
  var applied = {};
  function seed(node, id) {
    if (applied[id] === undefined) {
      try {
        applied[id] = JSON.stringify(JSON.parse(node.dataset.el));
      } catch {
        applied[id] = "";
      }
    }
    return applied[id];
  }
  function withoutData(json) {
    try {
      var o = JSON.parse(json);
      delete o.data;
      delete o.data_source;
      return JSON.stringify(o);
    } catch {
      return null;
    }
  }
  function redraw(node, el) {
    try {
      node.dataset.dataSource = el.data_source || "";
      node.replaceChildren(window.PanelsDecorate.render(el, el.data));
    } catch (e) {
      console.error("[live] redraw failed for " + el.id, e);
    }
  }

  function applyEl(item) {
    var node = decoNode(item.id);
    if (!node || !item.el) return;
    var prev = seed(node, item.id);
    var next = JSON.stringify(item.el);
    if (prev === next) return;
    applied[item.id] = next;
    var frame = item.kind === "code" ? node.querySelector("iframe") : null;
    // Only the data moved on a code element: hand it over and let the script
    // update what it drew. A script with no ctx.onData handler answers with
    // ``tesserae-live-rebuild`` and is rebuilt from the same record instead.
    if (frame && frame.contentWindow && withoutData(prev) === withoutData(next)) {
      frame.contentWindow.postMessage({ type: "tesserae-data", data: item.el.data }, "*");
      return;
    }
    redraw(node, item.el);
  }

  window.addEventListener("message", function (ev) {
    if (!ev.data || ev.data.type !== "tesserae-live-rebuild") return;
    var frames = document.querySelectorAll(".deco iframe");
    for (var i = 0; i < frames.length; i++) {
      if (frames[i].contentWindow !== ev.source) continue;
      var node = frames[i].closest(".deco");
      var json = node && applied[node.dataset.elId];
      if (json) redraw(node, JSON.parse(json));
      return;
    }
  });

  function apply(payload) {
    if (!payload || !Array.isArray(payload.els)) return;
    // -- 3. the dashboard was edited: take the new layout whole.
    if (payload.rev && payload.rev !== cfg.rev) {
      location.reload();
      return;
    }
    var cells = [];
    payload.els.forEach(function (item) {
      if (!item) return;
      if (item.kind === "widget") cells.push({ id: item.id, data: item.data });
      else applyEl(item);
    });
    if (cells.length) {
      window.postMessage({ type: "tesserae-live-data", cells: cells }, location.origin);
    }
  }

  var url = new URL(location.href);
  url.searchParams.set("live", "data");
  var intervalMs = Math.max(1, Number(cfg.interval) || 30) * 1000;
  var state = (window.__tesseraeLive = { polls: 0, failures: 0, lastOk: 0 });

  function poll() {
    fetch(url.toString(), { cache: "no-store", credentials: "same-origin" })
      .then(function (r) {
        if (!r.ok) throw new Error("HTTP " + r.status);
        return r.json();
      })
      .then(function (payload) {
        state.polls += 1;
        state.lastOk = Date.now();
        apply(payload);
      })
      .catch(function () {
        // Server away or mid-restart: keep what is on screen and try again.
        state.failures += 1;
      })
      .then(function () {
        setTimeout(poll, intervalMs);
      });
  }
  setTimeout(poll, intervalMs);
})();
