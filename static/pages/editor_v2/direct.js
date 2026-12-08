// Dashboard editor v2: direct editing. Owns the page's cells as client state,
// the selected cell and its side panel (Content / Look / Rules), undo and
// redo, duplicate, copy and paste. Changes go to the server as JSON
// (pages.cells_json, set_cells, cell_op) and only what changed is drawn
// again: the side panel, the overview rows (pages.cell_fragments) and the
// preview's tiles. Nothing here reloads the page.
//
// Events (CustomEvents on document):
//   ev2:selected   {cellId|null}      out: the selection changed
//   ev2:saved      {cells}            out: the cells changed; the preview redraws
//   ev2:cells      {cells}            out: new boxes, no new render needed
//   ev2:note       {text, warn}       out: a short message for the preview
//   ev2:cell-select {cellId}          in:  a tile was clicked (preview.js)
//   ev2:add        {cell, side}       in:  the + between two cells
//   ev2:move       {cell, target, side|null}  in: a tile dropped on another
//   ev2:drop-widget {cell, side|null, widget} in: a catalog row dropped
// window.EV2.direct = {select, deselect, selected, cells, op, setLayout,
//   refresh, settle, undo, redo, canUndo, canRedo, reloadCells, addWidget}
(function () {
  "use strict";
  const EV2 = window.EV2;
  if (!EV2) return;
  const root = EV2.root;
  const cfg = EV2.cfg;
  const insp = root.querySelector("[data-ev2-insp]");
  const stepsEl = root.querySelector("#ev2-steps");
  const formsEl = root.querySelector("[data-ev2-insp-forms]");
  if (!insp || !stepsEl || !formsEl || !cfg.cellsUrl) return;

  const q = (sel, el) => (el || insp).querySelector(sel);
  const undoBtn = root.querySelector("[data-ev2-undo]");
  const redoBtn = root.querySelector("[data-ev2-redo]");
  const noteEl = q("[data-ev2-insp-note]");

  const CLIP_KEY = "tesserae:ev2-clipboard";
  const CONTENT = [
    "plugin",
    "options",
    "theme",
    "style",
    "font",
    "zoom",
    "padding_override",
    "dither",
    "on_tap",
    "on_swipe",
    "on_slide",
    "update_on_change",
    "update_schedule",
    "show_when",
    "otherwise",
  ];

  const S = {
    cells: [],
    bar: null,
    panel: null,
    min: null,
    selected: null,
    tab: "content",
    hist: [],
    at: -1,
    busy: false,
    loaded: false,
  };

  const cellFor = (id) => S.cells.find((c) => c.id === id) || null;
  const contentKey = (c) => JSON.stringify(CONTENT.map((k) => (c[k] === undefined ? null : c[k])));
  const boxKey = (c) => [c.x, c.y, c.w, c.h].join(",");
  const geom = (cells) =>
    cells.map((c) => ({ id: c.id, x: c.x, y: c.y, w: c.w, h: c.h, plugin: c.plugin || null }));

  // ---------------------------------------------------------------- server
  async function getJSON(url) {
    const r = await fetch(url, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  }
  function adoptBody(body) {
    S.cells = body.cells || [];
    S.bar = body.status_bar_cell_id || null;
    S.panel = body.panel || S.panel;
    S.min = body.min || S.min;
    // "Show when" rules travel with a widget (move, swap, undo): keep the
    // preview's "rule" badges on the cells that have them now.
    const rules = window.EV2Rules;
    if (rules && typeof rules.setRuled === "function")
      rules.setRuled(S.cells.filter((c) => ruleCount(c) > 0).map((c) => c.id));
  }
  const ruleCount = (c) =>
    c && c.show_when && Array.isArray(c.show_when.rules) ? c.show_when.rules.length : 0;
  const refused = (err) => Boolean(err && (err.status === 409 || err.status === 404));

  // Let pending autosaves land first, and the cells catch up with them.
  async function settle() {
    // EV2.flush() sends debounced edits itself, without the ev2:saved that a
    // finished saveForm() raises, so read the cells back whenever anything
    // was waiting.
    const waiting = EV2.pending();
    await EV2.flush();
    if (syncTimer || waiting) {
      clearTimeout(syncTimer);
      syncTimer = null;
      await syncNow();
    }
    if (syncing) await syncing;
  }

  // ---------------------------------------------------------------- notes
  let noteTimer = null;
  function say(text, warn) {
    if (noteEl) {
      clearTimeout(noteTimer);
      noteEl.textContent = text || "";
      noteEl.classList.toggle("is-warn", Boolean(warn));
      if (text && !warn) noteTimer = setTimeout(() => (noteEl.textContent = ""), 3000);
    }
    if (text) {
      EV2.emit("ev2:note", { text, warn: Boolean(warn) });
      EV2.announce && EV2.announce(text);
    }
  }

  // ---------------------------------------------------------------- history
  // Each entry is the whole cell set after a change; undo applies the one
  // before through set_cells. Edits to one cell's settings within a few
  // seconds of each other are one entry.
  function record(label, key) {
    const snap = JSON.parse(JSON.stringify(S.cells));
    const now = Date.now();
    const top = S.hist[S.at];
    if (
      key &&
      top &&
      top.key === key &&
      S.at > 0 &&
      S.at === S.hist.length - 1 &&
      now - top.t < 2500
    ) {
      top.cells = snap;
      top.t = now;
    } else {
      S.hist = S.hist.slice(0, S.at + 1);
      S.hist.push({ cells: snap, label, key: key || null, t: now });
      if (S.hist.length > 100) S.hist.shift();
      S.at = S.hist.length - 1;
    }
    paintHistory();
  }
  function paintHistory() {
    const can = [S.at > 0, S.at < S.hist.length - 1];
    if (undoBtn) {
      undoBtn.disabled = !can[0];
      undoBtn.title = can[0] ? `Undo ${S.hist[S.at].label.toLowerCase()} (⌘Z)` : "Nothing to undo";
    }
    if (redoBtn) {
      redoBtn.disabled = !can[1];
      redoBtn.title = can[1]
        ? `Redo ${S.hist[S.at + 1].label.toLowerCase()} (⇧⌘Z)`
        : "Nothing to redo";
    }
  }
  // ``step`` is -1 (undo) or +1 (redo), counted after any pending edit
  // has been saved and recorded, so undo takes back that edit first.
  async function travel(step) {
    if (S.busy) return false;
    const back = step < 0;
    S.busy = true;
    try {
      await settle();
      const to = S.at + step;
      if (to < 0 || to >= S.hist.length) return false;
      const label = (back ? S.hist[S.at] : S.hist[to]).label.toLowerCase();
      const out = await EV2.post(
        cfg.cellsSetUrl,
        { cells: S.hist[to].cells },
        { json: true, quiet: refused }
      );
      S.at = to;
      await applyCells(out, {});
      paintHistory();
      if (S.selected && !cellFor(S.selected)) deselect({ silent: true });
      say(`${back ? "Undone" : "Redone"}: ${label}.`);
      return true;
    } catch (err) {
      if (refused(err)) say(`Couldn't ${back ? "undo" : "redo"} that: ${err.message}`, true);
      return false;
    } finally {
      S.busy = false;
    }
  }
  const undo = () => travel(-1);
  const redo = () => travel(1);
  undoBtn?.addEventListener("click", () => undo());
  redoBtn?.addEventListener("click", () => redo());

  // ---------------------------------------------------------------- apply
  // New cells from the server: tell the preview and the steps, and fetch the
  // rows and the settings of every cell whose widget changed.
  async function applyCells(body, opts) {
    const o = opts || {};
    const before = S.cells;
    adoptBody(body);
    const old = new Map(before.map((c) => [c.id, c]));
    const changed = S.cells
      .filter((c) => !old.has(c.id) || contentKey(old.get(c.id)) !== contentKey(c))
      .map((c) => c.id);
    const moved =
      before.length !== S.cells.length ||
      S.cells.some((c) => !old.has(c.id) || boxKey(old.get(c.id)) !== boxKey(c));
    if (o.record) record(o.record, o.key);
    // The selected cell's rules changed under the Rules tab (undo, a swap):
    // build it again from the saved rules.
    const rulesEl = document.getElementById("ev2-rules");
    if (rulesEl && changed.includes(S.selected)) rulesEl.__ev2Mounted = null;
    EV2.emit("ev2:saved", { cells: geom(S.cells) });
    if (moved) EV2.emit("ev2:layout-changed", { cells: geom(S.cells) });
    try {
      await refresh(changed);
    } catch (err) {
      console.error("[ev2] couldn't refresh the cells:", err);
    }
  }

  // Fetch the overview rows and the given cells' settings, and swap them in.
  async function refresh(ids) {
    const url = new URL(cfg.cellsFragUrl, location.origin);
    url.searchParams.set("ids", (ids || []).join(","));
    const r = await fetch(url.pathname + url.search, { credentials: "same-origin" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const doc = new DOMParser().parseFromString(await r.text(), "text/html");
    const frag = (k) => doc.querySelector(`template[data-ev2-frag="${k}"]`);
    const take = (t) =>
      t ? document.importNode(t.content, true) : document.createDocumentFragment();
    const list = root.querySelector("[data-ev2-cells]");
    if (list && frag("rows")) list.replaceChildren(take(frag("rows")));
    const sum = root.querySelector('[data-ev2-sum="widgets"]');
    if (sum && frag("sum")) {
      sum.textContent = frag("sum").content.textContent.trim();
      const content = S.cells.filter((c) => c.id !== S.bar);
      sum.classList.toggle(
        "warn",
        content.some((c) => !c.plugin)
      );
    }
    // "… 4 cells, 3 with widgets." under the name.
    const sub = root.querySelector("[data-ev2-sub]");
    if (sub && !EV2.isNew) {
      const content = S.cells.filter((c) => c.id !== S.bar);
      const n = content.length;
      const filled = content.filter((c) => c.plugin).length;
      sub.textContent = sub.textContent.replace(
        /\d+ cells?, \d+ with widgets\./,
        `${n} cell${n === 1 ? "" : "s"}, ${filled} with widgets.`
      );
    }
    const vis = root.querySelector('[data-ev2-vis="widgets"]');
    if (vis && frag("vis")) vis.replaceChildren(take(frag("vis")));
    doc.querySelectorAll('template[data-ev2-frag="panel"]').forEach((t) => {
      const node = take(t).firstElementChild;
      if (!node) return;
      const old = formsEl.querySelector(`[data-ev2-cp="${CSS.escape(t.dataset.cellId)}"]`);
      if (old) old.replaceWith(node);
      else formsEl.append(node);
      EV2.widgets && EV2.widgets.adopt(node);
    });
    const live = new Set(S.cells.map((c) => c.id));
    formsEl.querySelectorAll("[data-ev2-cp]").forEach((p) => {
      if (!live.has(p.dataset.ev2Cp)) p.remove();
    });
    EV2.widgets && EV2.widgets.markRows();
    if (S.selected && !cellFor(S.selected)) deselect({ silent: true });
    else if (S.selected) paintPanel();
    EV2.look && EV2.look.refreshOverrides();
    EV2.steps && EV2.steps.render();
  }

  // A settings form saved: read the cells back (a status bar's height can
  // move the others) and keep the edit in the history.
  let syncTimer = null;
  let syncing = null;
  const syncKeys = new Set();
  function scheduleSync(key) {
    syncKeys.add(key);
    clearTimeout(syncTimer);
    syncTimer = setTimeout(() => {
      syncTimer = null;
      syncNow();
    }, 250);
  }
  function syncNow() {
    const keys = [...syncKeys];
    syncKeys.clear();
    syncing = (async () => {
      try {
        const body = await getJSON(cfg.cellsUrl);
        const before = S.cells;
        adoptBody(body);
        const old = new Map(before.map((c) => [c.id, c]));
        const moved = S.cells.some((c) => !old.has(c.id) || boxKey(old.get(c.id)) !== boxKey(c));
        const changed = S.cells.some(
          (c) => !old.has(c.id) || contentKey(old.get(c.id)) !== contentKey(c)
        );
        if (changed || moved)
          record(
            keys.length === 1 && keys[0].includes(":plugin:")
              ? "Widget change"
              : keys.length === 1 && keys[0].startsWith("rules:")
                ? "Rules change"
                : "Settings change",
            // (rules saves are debounced already: each one is a step)
            keys.length === 1 && !keys[0].startsWith("rules:") ? keys[0] : null
          );
        if (moved) EV2.emit("ev2:cells", { cells: geom(S.cells) });
        // The row's summary line follows the options; the open form stays.
        await refresh([]);
      } catch (err) {
        console.error("[ev2] couldn't read the cells back:", err);
      } finally {
        syncing = null;
      }
    })();
    return syncing;
  }
  // The Rules tab saves through its own route (rules.js): read the cells
  // back so the next layout change carries the rules, and keep each save
  // in the history.
  document.addEventListener("ev2:rules-changed", (ev) => {
    const id = ev.detail && ev.detail.cellId;
    if (id) scheduleSync(`rules:${id}`);
  });
  EV2.on("ev2:saved", (d) => {
    const form = d && d.form;
    if (!form || !form.matches || !form.matches("[data-ev2-cell-form]")) return;
    const plugin = form.querySelector("[data-ev2-plugin]")?.value || "";
    scheduleSync(`form:${form.dataset.cellId}:plugin:${plugin}`);
  });

  // ---------------------------------------------------------------- changes
  const LABELS = {
    split: "Add cell",
    move: "Move",
    swap: "Swap",
    remove: "Remove",
    duplicate: "Duplicate",
    paste: "Paste",
  };
  async function op(body, opts) {
    const o = opts || {};
    if (S.busy) return false;
    S.busy = true;
    let out;
    try {
      await settle();
      out = await EV2.post(cfg.cellsOpUrl, body, { json: true, quiet: refused });
    } catch (err) {
      S.busy = false;
      if (refused(err)) say(err.message, true);
      return false;
    }
    try {
      const label = body.op === "split" && body.plugin ? "Add widget" : LABELS[body.op] || "Change";
      await applyCells(out, { record: label });
    } finally {
      S.busy = false;
    }
    if (o.select !== false) {
      if (out.focus && cellFor(out.focus)) select(out.focus, { keepTab: true });
      else deselect({ silent: true });
    }
    say(out.message);
    return out;
  }

  // A new layout from the preview (a resize): boxes only, the rest is ours.
  async function setLayout(boxes, label) {
    if (S.busy) return false;
    const byId = new Map(boxes.map((b) => [b.id, b]));
    S.busy = true;
    try {
      // Pending settings first: the cells are read back after they save, so
      // the new boxes go out with the latest settings, not older ones.
      await settle();
      const cells = S.cells.map((c) => {
        const b = byId.get(c.id);
        return b ? { ...c, x: b.x, y: b.y, w: b.w, h: b.h } : c;
      });
      const out = await EV2.post(cfg.cellsSetUrl, { cells }, { json: true, quiet: refused });
      await applyCells(out, { record: label || "Resize" });
      if (S.selected) paintPanel();
      return true;
    } catch (err) {
      if (refused(err)) say(err.message, true);
      EV2.emit("ev2:saved", { cells: geom(S.cells) }); // put the tiles back
      return false;
    } finally {
      S.busy = false;
    }
  }

  // Everything changed on the server (a layout preset, stretch to fit):
  // read it all back and keep it in the history.
  async function reloadCells(label) {
    const body = await getJSON(cfg.cellsUrl);
    await applyCells(body, { record: label || "Layout" });
    await refresh(S.cells.map((c) => c.id));
    if (S.selected && !cellFor(S.selected)) deselect({ silent: true });
  }

  // ---------------------------------------------------------------- selection

  function select(id, opts) {
    const o = opts || {};
    const c = cellFor(id);
    if (!c) return;
    const changed = S.selected !== id;
    S.selected = id;
    if (changed && !o.keepTab) S.tab = "content";
    insp.hidden = false;
    stepsEl.hidden = true;
    root.classList.add("is-insp");
    paintPanel();
    if (changed) noteEl && (noteEl.textContent = "");
    EV2.ui.cell = id;
    EV2.emit("ev2:selected", { cellId: id });
    // (Stacked on a phone the panel sits under the preview. A tap on the
    // preview doesn't scroll down to it: the next touch may be a drag of
    // the cell just picked.)
    if (o.from === "row") q("[data-ev2-insp-close]")?.focus({ preventScroll: true });
  }

  function deselect(opts) {
    if (!S.selected && insp.hidden) return;
    const was = S.selected;
    S.selected = null;
    insp.hidden = true;
    stepsEl.hidden = false;
    root.classList.remove("is-insp");
    EV2.ui.cell = null;
    EV2.emit("ev2:selected", { cellId: null });
    if (!(opts && opts.silent) && was) {
      const row = EV2.widgets && EV2.widgets.rowFor(was);
      if (row && EV2.steps && EV2.steps.current() === "widgets")
        row.querySelector("[data-ev2-row]")?.focus({ preventScroll: true });
    }
  }

  function rowInfo(id) {
    const li = EV2.widgets && EV2.widgets.rowFor(id);
    return li ? li.dataset : {};
  }

  function paintPanel() {
    const id = S.selected;
    const c = cellFor(id);
    if (!c) return;
    const isBar = id === S.bar;
    const info = rowInfo(id);
    const filled = Boolean(c.plugin);
    q("[data-ev2-insp-name]").textContent = isBar
      ? "Status bar"
      : filled
        ? info.item || c.plugin
        : "Empty space";
    const icon = q("[data-ev2-insp-icon]");
    icon.className =
      "ph " +
      String(
        isBar ? "ph-bell" : filled ? info.icon || "ph-squares-four" : "ph-plus-square"
      ).replace(/[^a-z0-9 -]/gi, "");
    q("[data-ev2-insp-where]").textContent = isBar
      ? ""
      : `Cell ${info.n || "?"} · ${c.w} × ${c.h} px`;
    formsEl.querySelectorAll("[data-ev2-cp]").forEach((p) => {
      p.hidden = p.dataset.ev2Cp !== id;
    });
    q("[data-ev2-insp-empty]").hidden = filled;
    const replace = q("[data-ev2-insp-replace]");
    replace.hidden = isBar || !filled;
    // Tabs: Look for a widget, Rules when rules.js is loaded.
    const hasLook = filled && !isBar;
    const hasRules =
      Boolean(window.EV2Rules && typeof window.EV2Rules.mount === "function") && filled && !isBar;
    const n = ruleCount(c);
    q("[data-ev2-tab-rules-n]").textContent = n ? String(n) : "";
    q('[data-ev2-tab="look"]').hidden = !hasLook;
    q('[data-ev2-tab="rules"]').hidden = !hasRules;
    q("[data-ev2-rules-soon]").hidden = true;
    q("[data-ev2-insp-tabs]").hidden = !filled;
    if ((S.tab === "look" && !hasLook) || (S.tab === "rules" && !hasRules)) S.tab = "content";
    setTab(S.tab);
    // The actions under the panel.
    const clip = readClip();
    const act = (k) => q(`[data-ev2-act="${k}"]`);
    act("duplicate").disabled = !filled || isBar;
    act("copy").disabled = !filled || isBar;
    act("paste").disabled = !clip || isBar;
    act("paste").title = clip ? `Paste ${clip.name} (⌘V)` : "Copy a widget first (⌘C)";
    act("remove").hidden = isBar;
    q("[data-ev2-remove-label]").textContent = filled ? "Remove widget" : "Remove empty space";
    const panel = EV2.widgets && EV2.widgets.panelFor(id);
    if (panel) EV2.widgets.wireTouch(panel);
  }

  function setTab(tab) {
    S.tab = tab;
    insp.querySelectorAll("[data-ev2-tab]").forEach((b) => {
      b.setAttribute("aria-selected", b.dataset.ev2Tab === tab ? "true" : "false");
      b.tabIndex = b.dataset.ev2Tab === tab ? 0 : -1;
    });
    const body = q("[data-ev2-insp-body]");
    body.hidden = tab === "rules";
    body.setAttribute("aria-labelledby", "ev2-tab-" + (tab === "rules" ? "content" : tab));
    const panel = S.selected && EV2.widgets && EV2.widgets.panelFor(S.selected);
    if (panel) {
      panel.querySelectorAll("[data-ev2-pane]").forEach((p) => {
        p.hidden = p.dataset.ev2Pane !== tab;
      });
    }
    q("[data-ev2-insp-rules]").hidden = tab !== "rules";
    if (tab === "rules") mountRules();
  }

  function mountRules() {
    const el = document.getElementById("ev2-rules");
    if (!el || !S.selected) return;
    el.dataset.cellId = S.selected;
    const api = window.EV2Rules;
    if (!api || typeof api.mount !== "function") {
      q("[data-ev2-rules-soon]").hidden = true;
      return;
    }
    if (el.__ev2Mounted === S.selected) return;
    el.replaceChildren();
    el.__ev2Mounted = S.selected;
    try {
      api.mount(el, cfg.pageId, S.selected);
    } catch (err) {
      console.error("[ev2] rules failed to mount:", err);
    }
  }

  insp.addEventListener("click", (ev) => {
    const tab = ev.target.closest("[data-ev2-tab]");
    if (tab) {
      setTab(tab.dataset.ev2Tab);
      return;
    }
    if (ev.target.closest("[data-ev2-insp-close]")) {
      deselect();
      return;
    }
    if (ev.target.closest("[data-ev2-insp-replace]")) {
      EV2.catalog && EV2.catalog.open(S.selected, { replace: true });
      return;
    }
    if (ev.target.closest("[data-ev2-insp-add]")) {
      EV2.catalog && EV2.catalog.open(S.selected);
      return;
    }
    if (ev.target.closest("[data-ev2-dashboard-look] a, [data-ev2-dashboard-look-link]")) {
      ev.preventDefault();
      deselect({ silent: true });
      EV2.steps && EV2.steps.open("look", { scroll: true, block: "start", focus: true });
      return;
    }
    const act = ev.target.closest("[data-ev2-act]");
    if (act && !act.disabled) action(act.dataset.ev2Act);
  });
  // Arrow keys move along the tabs.
  q("[data-ev2-insp-tabs]").addEventListener("keydown", (ev) => {
    if (ev.key !== "ArrowLeft" && ev.key !== "ArrowRight") return;
    const tabs = [...insp.querySelectorAll("[data-ev2-tab]")].filter((b) => !b.hidden);
    const i = tabs.findIndex((b) => b.dataset.ev2Tab === S.tab);
    const next = tabs[(i + (ev.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
    if (!next) return;
    ev.preventDefault();
    setTab(next.dataset.ev2Tab);
    next.focus();
  });

  // ---------------------------------------------------------------- actions
  function readClip() {
    try {
      const v = JSON.parse(localStorage.getItem(CLIP_KEY) || "null");
      return v && v.content && v.content.plugin ? v : null;
    } catch {
      return null;
    }
  }
  async function copy() {
    const c = cellFor(S.selected);
    if (!c || !c.plugin || c.id === S.bar) return;
    await settle();
    const fresh = cellFor(S.selected) || c;
    const content = {};
    CONTENT.forEach((k) => (content[k] = fresh[k] === undefined ? null : fresh[k]));
    const name = rowInfo(fresh.id).item || fresh.plugin;
    try {
      localStorage.setItem(
        CLIP_KEY,
        JSON.stringify({ content, name, from: EV2.pageId, t: Date.now() })
      );
    } catch {
      say("Couldn't copy: this browser keeps no storage here.", true);
      return;
    }
    if (S.selected) paintPanel();
    say(`${name} copied. Select a cell and paste (⌘V), here or on another dashboard.`);
  }
  function paste() {
    const clip = readClip();
    if (!clip) {
      say("Nothing copied yet. Select a widget and copy it (⌘C).", true);
      return;
    }
    let target = S.selected && S.selected !== S.bar ? S.selected : null;
    if (!target) {
      const empty = S.cells.find((c) => c.id !== S.bar && !c.plugin);
      target = empty ? empty.id : null;
    }
    if (!target) {
      say("Select the cell to paste into.", true);
      return;
    }
    op({ op: "paste", cell: target, content: clip.content });
  }
  function action(kind) {
    const id = S.selected;
    if (kind === "copy") return copy();
    if (kind === "paste") return paste();
    if (!id) return;
    if (kind === "duplicate") return op({ op: "duplicate", cell: id });
    if (kind === "remove") return op({ op: "remove", cell: id });
  }

  // Add a widget from the catalog with no cell picked: the first empty
  // space, else beside the selected (or the biggest) cell.
  async function addWidget(key) {
    const empty = S.cells.find((c) => c.id !== S.bar && !c.plugin);
    if (empty) {
      select(empty.id);
      return EV2.catalog.assign(empty.id, key);
    }
    const pool = S.cells.filter((c) => c.id !== S.bar);
    const host =
      cellFor(S.selected && S.selected !== S.bar ? S.selected : null) ||
      pool.slice().sort((a, b) => b.w * b.h - a.w * a.h)[0];
    if (!host) return false;
    const side = host.w >= host.h ? "right" : "bottom";
    return op({ op: "split", cell: host.id, side, plugin: key });
  }

  // ---------------------------------------------------------------- preview
  EV2.on("ev2:cell-select", (d) => {
    if (!d.cellId) return;
    if (EV2.steps && EV2.isNew) EV2.steps.setProgress(3);
    select(d.cellId, { from: "preview" });
  });
  EV2.on("ev2:add", async (d) => {
    const out = await op({ op: "split", cell: d.cell, side: d.side });
    if (out && out.focus) EV2.catalog && EV2.catalog.open(out.focus);
  });
  EV2.on("ev2:move", (d) => {
    if (!d.cell || !d.target) return;
    if (d.side) op({ op: "move", cell: d.cell, target: d.target, side: d.side });
    else op({ op: "swap", cell: d.cell, target: d.target });
  });
  EV2.on("ev2:drop-widget", async (d) => {
    if (!d.widget || !d.cell) return;
    EV2.catalog && EV2.catalog.close();
    if (d.side) {
      await op({ op: "split", cell: d.cell, side: d.side, plugin: d.widget });
      return;
    }
    select(d.cell);
    EV2.catalog && EV2.catalog.assign(d.cell, d.widget);
  });

  // ---------------------------------------------------------------- keys
  function typing(t) {
    return Boolean(
      t &&
      t.closest &&
      t.closest("input, textarea, select, [contenteditable=''], [contenteditable='true']")
    );
  }
  document.addEventListener("keydown", (ev) => {
    if (ev.defaultPrevented || ev.altKey) return;
    if (EV2.catalog && EV2.catalog.isOpen()) return;
    if (document.querySelector("dialog[open]")) return;
    const mod = ev.metaKey || ev.ctrlKey;
    const k = (ev.key || "").toLowerCase();
    const inField = typing(ev.target);
    if (mod && k === "z" && !inField) {
      ev.preventDefault();
      if (ev.shiftKey) redo();
      else undo();
      return;
    }
    if (mod && k === "y" && !inField && !ev.metaKey) {
      ev.preventDefault();
      redo();
      return;
    }
    if (inField) return;
    if (mod && k === "d" && S.selected) {
      ev.preventDefault();
      action("duplicate");
      return;
    }
    if (mod && k === "c" && S.selected) {
      if (String(window.getSelection && window.getSelection()).trim()) return; // copying text
      ev.preventDefault();
      copy();
      return;
    }
    if (mod && k === "v") {
      ev.preventDefault();
      paste();
      return;
    }
    if (!mod && (ev.key === "Delete" || ev.key === "Backspace") && S.selected) {
      const t = ev.target;
      if (t && t.closest && !t.closest("[data-ev2-preview], [data-ev2-insp], body > *")) return;
      ev.preventDefault();
      action("remove");
    }
  });
  // Escape: the catalog first (it registered first), then the selection.
  EV2.onEscape(() => {
    if (!S.selected) return false;
    const was = S.selected;
    deselect({ silent: true });
    const tile = document.querySelector(`.ev2pv-cell[data-cell-id="${CSS.escape(was)}"]`);
    if (tile && tile.offsetParent !== null) tile.focus({ preventScroll: true });
    return true;
  });
  window.addEventListener("storage", (ev) => {
    if (ev.key === CLIP_KEY && S.selected) paintPanel();
  });

  // ---------------------------------------------------------------- start
  EV2.direct = {
    select,
    deselect,
    tab: (t) => S.selected && setTab(t),
    selected: () => S.selected,
    cells: () => S.cells,
    statusBar: () => S.bar,
    op,
    setLayout,
    refresh,
    settle,
    reloadCells,
    addWidget,
    undo,
    redo,
    busy: () => S.busy,
    canUndo: () => S.at > 0,
    canRedo: () => S.at < S.hist.length - 1,
    history: () => S.hist.map((h) => h.label),
    ready: null,
  };

  EV2.direct.ready = getJSON(cfg.cellsUrl)
    .then((body) => {
      adoptBody(body);
      S.loaded = true;
      record("Start");
      // ?widget=<cell id> opens that cell's settings.
      const requested = new URLSearchParams(location.search).get("widget");
      if (requested && cellFor(requested)) select(requested);
    })
    .catch((err) => console.error("[ev2] couldn't read the cells:", err));
})();
