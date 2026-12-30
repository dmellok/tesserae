// Lineups page (/decks): progressive enhancement over the server-rendered
// markup in templates/_lineups.html.
//
// One state, one draw: the view-model (embedded as JSON, refreshed from
// /decks/view.json) plus what the user changed here (folds, collapsed
// displays, the day each bar shows, filters, the view, unsaved edits) is drawn
// by lineups_render.js into [data-lu-displays]. Unsaved edits (bar drags,
// keyboard nudges, day tiles, typed windows) stay local until Save, which
// sends them as one batch; Undo drops them. Storage is guarded (private mode,
// blocked site data, junk) and falls back to memory.
(function () {
  "use strict";
  const root = document.querySelector("[data-lu]");
  const host = root && root.querySelector("[data-lu-displays]");
  const vmEl = root && root.querySelector("[data-lu-vm]");
  const R = window.TesseraeLineupsRender;
  const API = window.TesseraeLineupsAPI;
  if (!root || !host || !vmEl || !R || !API) return;

  let vm;
  try {
    vm = JSON.parse(vmEl.textContent);
  } catch {
    return; // keep the server's markup as is
  }
  if (!vm || !Array.isArray(vm.displays)) return;
  R.setTimeCycle(vm.time_cycle);

  const SNAP = R.SNAP;
  const DAY_MIN = 1440;
  const reduceMotion = () =>
    window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  // ?hl=<id> (after the wizard or an action) opens that row and marks it
  // once; #udeck-<id> is the old anchor for the same thing.
  const params = new URLSearchParams(location.search);
  let newId =
    params.get("hl") ||
    (location.hash.startsWith("#udeck-") ? decodeURIComponent(location.hash.slice(7)) : null);

  /* ------------------------------------------------------------ storage */
  const store = (() => {
    const mem = {};
    return {
      get(k) {
        try {
          const v = window.localStorage.getItem(k);
          return v === null && k in mem ? mem[k] : v;
        } catch {
          return k in mem ? mem[k] : null;
        }
      },
      set(k, v) {
        mem[k] = v;
        try {
          window.localStorage.setItem(k, v);
        } catch {
          /* memory only */
        }
      },
    };
  })();
  const readJSON = (k, fallback, ok) => {
    try {
      const v = JSON.parse(store.get(k) || "null");
      return ok(v) ? v : fallback;
    } catch {
      return fallback;
    }
  };
  // The fold choice per lineup keeps the previous page's key and meaning: a
  // remembered choice wins over the server's default.
  const FOLD_KEY = "tesserae.lineups.fold";
  const COLLAPSE_KEY = "tesserae.lineups.collapsed";
  const VIEW_KEY = "tesserae.lineups.view";
  const SCOPE_KEY = "tesserae.lineups.scope";
  const isObj = (v) => v && typeof v === "object" && !Array.isArray(v);
  const foldChoice = readJSON(FOLD_KEY, {}, isObj);
  const collapsed = new Set(
    readJSON(COLLAPSE_KEY, [], Array.isArray).filter((x) => typeof x === "string")
  );
  const saveFolds = () => store.set(FOLD_KEY, JSON.stringify(foldChoice));
  // Open week-grid rows per display (Timeline view): {display id: [weekday]}.
  const TL_KEY = "tesserae.lineups.timeline-open";
  const tlStored = readJSON(TL_KEY, {}, isObj);
  const saveTl = () =>
    store.set(
      TL_KEY,
      JSON.stringify(Object.fromEntries(Object.entries(st.tlOpen).map(([k, v]) => [k, [...v]])))
    );
  // Phones start with every display collapsed (the header only: what it shows and
  // its day bar); the displays opened on a phone are remembered under their own
  // key, so a desktop's collapsed list keeps its meaning. decks.html applies the
  // same default before first paint.
  const PHONE_OPEN_KEY = "tesserae.lineups.phone-open";
  const phoneOpen = new Set(
    readJSON(PHONE_OPEN_KEY, [], Array.isArray).filter((x) => typeof x === "string")
  );
  const narrowMQ = window.matchMedia("(max-width: 600px)");
  const isCollapsed = (id) => (narrowMQ.matches ? !phoneOpen.has(id) : collapsed.has(id));
  const setCollapsed = (id, shut) => {
    if (narrowMQ.matches) {
      if (shut) phoneOpen.delete(id);
      else phoneOpen.add(id);
    } else if (shut) collapsed.add(id);
    else collapsed.delete(id);
  };
  const saveCollapsed = () => {
    store.set(COLLAPSE_KEY, JSON.stringify([...collapsed]));
    store.set(PHONE_OPEN_KEY, JSON.stringify([...phoneOpen]));
  };

  /* ------------------------------------------------------------ state */
  const st = {
    view: store.get(VIEW_KEY) === "timeline" ? "timeline" : "cards",
    scope: store.get(SCOPE_KEY) === "today" ? "today" : "all", // rows: only the day shown, or all
    q: "",
    fDisplay: "",
    fKind: "",
    fState: "",
    sort: "next",
    day: {}, // display id -> weekday shown on its bar
    pending: {}, // display id -> {lineup id -> {start_min, end_min, days[7]}}
    flash: {}, // display id -> {msg, err}
    saving: {},
    rowErr: {}, // lineup id -> the server's reason an edit was refused
    dayFlash: {}, // lineup id -> {day, timer}: the day tile just clicked shows its new state
    // display id -> Set of weekdays opened in the Timeline view (default: none)
    tlOpen: Object.fromEntries(
      Object.entries(tlStored).map(([k, v]) => [
        k,
        new Set(Array.isArray(v) ? v.filter((x) => Number.isInteger(x) && x >= 0 && x < 7) : []),
      ])
    ),
  };
  const displayById = (id) => vm.displays.find((d) => d.id === id);
  const lineupOf = (id, did) => {
    for (const d of vm.displays) {
      if (did !== undefined && d.id !== did) continue;
      const l = d.lineups.find((x) => x.id === id);
      if (l) return { d, l };
    }
    const l = (vm.unassigned || []).find((x) => x.id === id);
    return l ? { d: null, l } : null;
  };
  const displayOf = (el) => el.closest("[data-display]")?.dataset.display;
  const dayOf = (d) => (d.id in st.day ? st.day[d.id] : d.selected_day);
  const isFolded = (l) => (typeof foldChoice[l.id] === "boolean" ? foldChoice[l.id] : !!l.folded);

  /* ------------------------------------------------------------ filters */
  const KIND = { cycle: "cycle", daily: "send", interval: "send", manual: "nav" };
  const stateOf = (l) =>
    l.status === "off" ? "off" : l.status === "live" || l.holding ? "live" : "wait";
  function matches(l, d) {
    if (st.q) {
      const text = [l.name, l.badge, d ? d.name : "", ...l.steps.map((s) => s.name)]
        .join(" ")
        .toLowerCase();
      if (!text.includes(st.q.toLowerCase())) return false;
    }
    if (st.fDisplay && (!d || d.id !== st.fDisplay)) return false;
    if (st.fKind && KIND[l.kind] !== st.fKind) return false;
    if (st.fState && stateOf(l) !== st.fState) return false;
    return true;
  }
  const filtering = () => !!(st.q || st.fDisplay || st.fKind || st.fState);
  /* Today | All: "today" keeps what is still going to happen on the day the
     display's bar shows (today unless the day picker moved it). On the real
     current day that is a lineup live or holding now, or with a run later
     today; a run that already finished ("next Tue") or a lineup that does not
     run today (or is switched off) drops out, so the list is what is left of
     the day. On another day, past or future, it is every lineup that runs on
     that day. By-hand lineups have no days or runs, so they always stay. */
  const runsOn = (l, day) =>
    l.kind === "manual" ||
    (day === vm.now.weekday
      ? ["live", "queued", "waiting", "later_today"].includes(l.status) || !!l.holding
      : !!(l.days && l.days[day]));
  // The row this page was opened to show (?hl=, say a lineup just duplicated, which
  // starts off) stays in the Today list for as long as the page is open.
  const shownId = newId;
  const inScope = (l, d) =>
    st.scope !== "today" ||
    st.view === "timeline" ||
    l.id === shownId ||
    runsOn(l, d ? dayOf(d) : vm.now.weekday);
  function ordered(ls, d) {
    const a = ls.filter((l) => matches(l, d) && inScope(l, d));
    if (st.sort === "name") a.sort((x, y) => x.name.localeCompare(y.name));
    else if (st.sort === "kind")
      a.sort((x, y) => x.badge.localeCompare(y.badge) || x.sort_minutes - y.sort_minutes);
    else if (st.sort === "screens") a.sort((x, y) => y.step_count - x.step_count);
    return a; // "next": the server's order (live first, then by next run)
  }

  /* ------------------------------------------------------------ edits */
  const origOf = (l) => ({
    start_min: l.window.start_min,
    end_min: l.window.end_min,
    days: l.days.slice(),
  });
  function effective(d) {
    let x = R.withPending(d, st.pending[d.id], vm.now.weekday, vm.now.minute);
    const day = dayOf(d);
    if (x.day.weekday !== day && x.week && x.week[day]) {
      if (x === d) x = Object.assign({}, d);
      x.day = x.week[day];
      x.selected_day = day;
    }
    return x;
  }
  const effLineup = (d, id) => effective(d).lineups.find((l) => l.id === id);
  const winOf = R.winOf;
  const sameDays = (a, b) => a.every((v, i) => !!v === !!b[i]);

  function setPending(d, l, change) {
    const base = (st.pending[d.id] && st.pending[d.id][l.id]) || origOf(l);
    const next = Object.assign({}, base, change);
    const o = origOf(l);
    // Windows and weekdays belong to the lineup, so every display copy
    // previews the same edit. Actions such as Push now still use their display.
    vm.displays
      .filter((x) => x.lineups.some((v) => v.id === l.id))
      .forEach((x) => {
        st.pending[x.id] = st.pending[x.id] || {};
        if (
          next.start_min === o.start_min &&
          (l.window.is_point || next.end_min === o.end_min) &&
          sameDays(next.days, o.days) &&
          !Object.values(st.saving).some(Boolean)
        )
          delete st.pending[x.id][l.id];
        else st.pending[x.id][l.id] = next;
        if (!Object.keys(st.pending[x.id]).length) delete st.pending[x.id];
      });
  }

  function applyEdit(d, l, change) {
    delete st.rowErr[l.id];
    const before = JSON.parse(JSON.stringify(st.pending));
    try {
      setPending(d, l, change);
      render();
    } catch (err) {
      // An edit can never blank the page: put the last good state back.
      console.warn("[lineups] edit undone:", err && err.message);
      st.pending = before;
      st.flash[d.id] = { msg: "That change could not be applied and was undone.", err: true };
      render();
    }
  }
  const pendingCount = (d) => Object.keys(st.pending[d.id] || {}).length;

  // The bar's edit rules are shared with the lineup editor (lineups_render.js).
  const { room, clash } = R;
  // ``overnight`` is the time inputs' case: an end typed before the start
  // arrives as an end past midnight. A drag on the bar never wraps.
  function commit(d, id, s, e, overnight) {
    const ed = effective(d);
    const l = ed.lineups.find((x) => x.id === id);
    if (!l || ![s, e].every(Number.isFinite)) return;
    s = Math.max(0, Math.min(DAY_MIN - SNAP, s));
    const latest = overnight ? s + DAY_MIN - 1 : DAY_MIN;
    e = l.window.is_point ? s : Math.max(s + SNAP, Math.min(latest, e));
    const orig = d.lineups.find((x) => x.id === id);
    applyEdit(d, orig, { start_min: s, end_min: e, days: l.days.slice() });
  }

  /* ------------------------------------------------------------ render */
  const DS = window.TesseraeDashboardSidebar;
  const sidebar = DS.mount(root, () => closeSidebar());
  let dashboard = null;
  let sidebarWrites = Promise.resolve();
  let sidebarPending = 0;

  function sidebarTile(key) {
    return host.querySelector(`[data-ds-open="${CSS.escape(key)}"]`);
  }
  function closeSidebar() {
    const current = dashboard;
    if (!current) return;
    flushSidebarConditions(current);
    dashboard = null;
    sidebar.render(null);
    const tile = sidebarTile(current.key);
    tile?.setAttribute("aria-expanded", "false");
    (tile || host.querySelector(`[data-fold="${CSS.escape(current.lid)}"]`))?.focus();
  }
  function sidebarTarget(current) {
    const found = lineupOf(current.lid, current.did);
    if (!found) return null;
    // A live refresh can reorder the strip while it is open.
    const exact = found.l.steps[current.index];
    const s =
      exact?.dashboard_id === current.id
        ? exact
        : found.l.steps.find((step) => step.dashboard_id === current.id);
    return s ? { ...found, s } : null;
  }
  function showSidebar(did, lid, index) {
    const at = stepOf(did, lid, index);
    if (!at) return;
    did = at.d?.id || "";
    const key = pickKey(did, lid, index);
    if (dashboard?.key === key) return closeSidebar();
    if (dashboard) {
      flushSidebarConditions(dashboard);
      sidebarTile(dashboard.key)?.setAttribute("aria-expanded", "false");
    }
    const current = { key, did, lid, index, id: at.s.dashboard_id, status: "Loading settings…" };
    dashboard = current;
    const tile = sidebarTile(key);
    tile?.setAttribute("aria-expanded", "true");
    drawSidebar();
    tile?.closest(".lu-step")?.scrollIntoView({ block: "nearest", inline: "nearest" });
    sidebar.focus();
    sidebarWrites
      .then(() => API.sidebar(lid, current.id, did, index))
      .then(
        (meta) => {
          if (dashboard !== current) return;
          current.meta = meta;
          current.status = "Saved";
          current.raw = meta.step.conditions.length
            ? JSON.stringify(meta.step.conditions, null, 2)
            : "";
          drawSidebar();
          if (meta.page.items?.mode === "pick") {
            API.dashboardItems(current.id, did, 0, DS.STRIP, "").then(
              (data) => {
                current.strip = { data };
                if (dashboard === current) drawSidebar();
              },
              (err) => {
                current.strip = { err: err.message };
                if (dashboard === current) drawSidebar();
              }
            );
          }
        },
        (err) => {
          if (dashboard === current) setSidebarStatus(current, err.message);
        }
      );
  }

  function setSidebarStatus(current, status) {
    current.status = status;
    if (dashboard === current) {
      const live = sidebar.panel.querySelector(".ds-saved");
      if (live) {
        live.replaceChildren(status);
        if (status === "Saved") live.insertAdjacentHTML("afterbegin", R.ico("check"));
      }
    }
  }

  function drawSidebar() {
    const current = dashboard;
    if (!current) return;
    const at = sidebarTarget(current);
    if (!at) return closeSidebar();
    const { l, s } = at;
    const d = at.d || { id: "" };
    const meta = current.meta;
    const p = { ...meta?.page, id: s.dashboard_id, name: s.name, shared: true };
    const choice = d.id && choiceFor(d, l, s);
    const canPush = !!(d.id && l.actions.push_step_url && !s.missing && !s.off_display);
    const home = meta?.can_home && meta.home === p.id;
    const blocked = current.action ? " disabled" : "";
    const links = meta
      ? `<button type="button" class="ds-link ds-remove" data-ds-field="remove" data-fk="ds-remove"${l.steps.length < 2 || blocked ? " disabled" : ""}${l.steps.length < 2 ? ' title="A lineup needs at least one dashboard"' : ""}>Remove</button>` +
        (meta.can_home && !home
          ? `<button type="button" class="ds-link" data-ds-field="home" data-fk="ds-home"${blocked}>${R.ico("star")} Make home</button>`
          : "")
      : "";
    const owner = picks.get(pickKey(d.id, l.id, s.index));
    const busy = owner?.hist?.some((x) => x.state === "loading");
    const draw =
      canPush && s.draw_items
        ? `<button type="button" class="lu-btn-ghost lu-btn-line" data-ds-draw data-fk="ds-draw"${busy ? " disabled" : ""}>${R.ico("refresh")}Draw another</button>`
        : "";
    const push = canPush
      ? `<button type="button" class="lu-btn-primary" data-ds-push data-fk="ds-push"${current.pushing || (choice && choice.state !== "ready") ? " disabled" : ""}>${R.ico("send")}Push now</button>`
      : "";
    const picked = choice && (choice.item || s.items?.[choice.idx]);
    sidebar.render(current.key, {
      p,
      d,
      l,
      s,
      choice,
      home,
      edit: meta?.edit_url,
      duplicate: meta?.duplicate_url
        ? DS.duplicateControl(p.id, p.name, !!current.action, true)
        : "",
      status: current.status,
      previewLabel:
        choice?.mode === "draw"
          ? `Draw ${choice.pos + 1} of ${choice.of}`
          : picked
            ? `${choice.idx + 1} of ${p.items?.count || s.item_count} · ${picked.label}`
            : "",
      previewNotice:
        current.notice ||
        (choice?.state === "loading" ? "Drawing preview…" : choice?.error || owner?.note),
      photos:
        meta &&
        DS.photos(p, {
          pinned: p.items?.pinned,
          strip: current.strip,
          grid: current.grid,
          current: choice?.idx,
          choice:
            owner?.mode === "draw"
              ? {
                  ...owner,
                  hist: owner.hist.map((e) => ({
                    ...e,
                    thumb: e.thumb_url,
                    n: e.key.split(":").at(-1),
                    note: e.error,
                  })),
                }
              : null,
          canDraw: canPush,
          onScreen: s.on_screen,
          shape: ` style="--dxe-arw:${Number(d.width) || 16};--dxe-arh:${Number(d.height) || 10}"`,
        }),
      timing: meta && !p.missing && DS.timing(meta.step, meta.timing),
      conditions: {
        summary: s.reason || s.cond_label || "Shows whenever the lineup runs",
        body: meta
          ? DS.conditionBody(
              p.id,
              p.name,
              current.raw,
              current.editConditions || !!current.raw,
              s.cond_ok,
              s.reason,
              s.reason_kind
            )
          : "",
      },
      actions: { links, buttons: draw + push },
    });
  }

  function saveSidebar(current, field, value) {
    if (!current.meta) return Promise.resolve(false);
    sidebarPending++;
    setSidebarStatus(current, "Saving…");
    const save = async () => {
      try {
        const { revision } = await API.sidebar(
          current.lid,
          current.id,
          current.did,
          current.index,
          {
            revision: current.meta.revision,
            field,
            value,
          }
        );
        current.meta.revision = revision;
        const step = current.meta.step;
        const p = current.meta.page;
        if (field === "updates") p.refresh = step.refresh = value;
        if (field === "pin") {
          p.items.pinned = value;
          dropPick(current.key);
        }
        if (field === "home") current.meta.home = current.id;
        if (field === "dwell" || field === "override") step[field] = value;
        if (field === "conditions") step.conditions = value;
        generation++;
        setSidebarStatus(current, "Saved");
        return true;
      } catch (err) {
        setSidebarStatus(current, err.message);
        say(err.message);
        return false;
      } finally {
        sidebarPending--;
      }
    };
    const result = (sidebarWrites = sidebarWrites.then(save));
    return result;
  }

  async function updateSidebar(current, field, value, item) {
    if (await saveSidebar(current, field, value)) {
      if (dashboard === current) {
        const at = sidebarTarget(current);
        if (field === "pin" && item && at?.d && !at.s.off_display)
          stepItem(current.did, current.lid, at.s.index, 0, item);
        else drawSidebar();
      }
      scheduleRefresh(0);
    }
  }

  async function loadSidebarGrid(current) {
    const g = current.grid;
    const token = (g.token || 0) + 1;
    g.token = token;
    g.busy = true;
    try {
      const data = await API.dashboardItems(current.id, current.did, g.offset, DS.GRID_PAGE, g.q);
      if (g.token === token) g.data = data;
    } catch (err) {
      if (g.token === token) {
        g.data = { matched: 0, items: [] };
        say(err.message);
      }
    }
    if (g.token !== token) return;
    g.busy = false;
    if (dashboard === current) drawSidebar();
  }

  async function sidebarAction(current, field) {
    if (!current.meta || current.action) return;
    current.action = field;
    drawSidebar();
    let copy;
    try {
      if (field === "duplicate") copy = await DS.duplicatePage(current.meta.duplicate_url);
      if (!(await saveSidebar(current, field, copy?.id))) {
        if (copy) say(`${copy.name} was created but could not be added to the lineup.`);
        return;
      }
      if (field === "remove" || field === "duplicate") {
        const next = await API.view(params.get("day"));
        vm = next;
        if (dashboard === current) closeSidebar();
        render();
        const open = sidebarTile(
          pickKey(
            current.did,
            current.lid,
            field === "duplicate" ? current.index + 1 : current.index
          )
        );
        if (field === "duplicate" && dashboard === null && open)
          showSidebar(current.did, current.lid, current.index + 1);
        else if (dashboard === null) open?.focus();
      } else {
        scheduleRefresh(0);
      }
    } catch (err) {
      setSidebarStatus(current, err.message);
      say(err.message);
      scheduleRefresh(0);
    } finally {
      current.action = null;
      if (dashboard === current) drawSidebar();
    }
  }

  async function pushSidebar(current) {
    const at = sidebarTarget(current);
    if (!at?.d || current.pushing) return;
    current.pushing = true;
    drawSidebar();
    try {
      const result = await doPush(at.d, at.l, at.s, choiceFor(at.d, at.l, at.s));
      current.notice = result.msg;
      say(result.say);
      scheduleRefresh(2500);
    } catch (err) {
      current.notice = `Could not push: ${err.message}`;
      say(current.notice);
    } finally {
      current.pushing = false;
      if (dashboard === current) drawSidebar();
    }
  }

  sidebar.panel.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    const current = dashboard;
    if (!button || !current || button.disabled) return;
    const ds = button.dataset;
    const at = sidebarTarget(current);
    if (!at) return;
    if (ds.reachFix) {
      const [from, to] = ds.reachFix.split(":").map(Number);
      return moveAbove(current, from, to);
    }
    if (ds.dsPush !== undefined) pushSidebar(current);
    else if (ds.dsDraw !== undefined) drawStep(current.did, current.lid, at.s.index, 1, true);
    else if (ds.dsField) sidebarAction(current, ds.dsField);
    else if (ds.duplicate) sidebarAction(current, "duplicate");
    else if (ds.addCond) {
      current.editConditions = true;
      drawSidebar();
      queueMicrotask(() => sidebar.panel.querySelector("[data-condition-picker] button")?.focus());
    } else if (ds.grid) {
      const g = (current.grid ||= { q: "", offset: 0 });
      g.open = !g.open;
      drawSidebar();
      if (g.open) {
        sidebar.panel.querySelector("[data-grid-q]")?.focus();
        loadSidebarGrid(current);
      }
    } else if (ds.gpage) {
      current.grid.offset = (Number(ds.gpage) - 1) * DS.GRID_PAGE;
      loadSidebarGrid(current);
    } else if (ds.pinMode || ds.pinItem) {
      const pinned = current.meta.page.items.pinned;
      const preview = at.d && choiceFor(at.d, at.l, at.s);
      const item = ds.pinItem
        ? { key: ds.key, index: Number(ds.index), label: ds.label }
        : preview?.item || at.s.items?.[preview?.idx] || current.strip?.data?.items[0];
      const pin =
        ds.mode === "walk" || (ds.pinItem && item.key === pinned)
          ? ""
          : ds.pinItem
            ? item.key
            : pinned || item?.key;
      if (pin !== undefined && pin !== pinned)
        updateSidebar(current, "pin", pin, pin ? item : null);
    } else if (ds.previewItem && at.d) {
      stepItem(current.did, current.lid, at.s.index, 0, {
        key: ds.key,
        index: Number(ds.index),
        label: ds.label,
      });
    } else if (ds.drawPos && at.d) {
      const owner = picks.get(pickKey(current.did, current.lid, at.s.index));
      if (owner?.mode === "draw") {
        owner.pos = Number(ds.pos);
        pickChanged();
      }
    }
  });

  // "Move above …": the reorder a drag saves, then the sidebar again on the
  // dashboard in its new place.
  async function moveAbove(current, from, to) {
    const { did, lid, id } = current;
    closeSidebar();
    await moveStep(lid, did, from, to, false);
    const at = stepOf(did, lid, to);
    if (!dashboard && at && at.s.dashboard_id === id) showSidebar(did, lid, to);
  }

  function flushSidebarConditions(current) {
    if (current.condTimer) editSidebarConditions(current, current.raw, false);
  }

  function editSidebarConditions(current, raw, delayed) {
    current.raw = raw;
    clearTimeout(current.condTimer);
    const commit = () => {
      current.condTimer = null;
      try {
        const rows = DS.readConditions(raw);
        if (JSON.stringify(rows) !== JSON.stringify(current.meta.step.conditions))
          updateSidebar(current, "conditions", rows);
      } catch (err) {
        setSidebarStatus(current, err.message);
      }
    };
    if (delayed) current.condTimer = setTimeout(commit, 400);
    else commit();
  }

  sidebar.panel.addEventListener("input", (event) => {
    const current = dashboard;
    const { dataset, value } = event.target;
    if (dataset.cond) editSidebarConditions(current, value, true);
    if (dataset.gridQ !== undefined) {
      const g = current.grid;
      g.q = value;
      g.offset = 0;
      g.token = (g.token || 0) + 1;
      clearTimeout(g.timer);
      g.timer = setTimeout(() => loadSidebarGrid(current), 220);
    }
  });
  sidebar.panel.addEventListener("change", (event) => {
    const current = dashboard;
    const { dataset, value } = event.target;
    if (dataset.cond) editSidebarConditions(current, value, false);
    for (const field of ["dwell", "updates", "override"]) {
      if (!dataset[field]) continue;
      // "request" is Ready for button presses' "when requested", not minutes.
      const onRequest = field === "override" && value === "request";
      updateSidebar(current, field, value === "" ? null : onRequest ? value : Number(value));
    }
  });

  const ui = {
    get view() {
      return st.view;
    },
    get barReadOnly() {
      return barReadOnly();
    },
    folded: isFolded,
    rowError: (l) => st.rowErr[l.id] || "",
    dayFlash: (id) => st.dayFlash[id] || null,
    tlOpen: (d, i) => !!(st.tlOpen[d.id] && st.tlOpen[d.id].has(i)),
    isNew: (l) => l.id === newId,
    collapsed: (d) => isCollapsed(d.id),
    day: dayOf,
    order: (ls) => ordered(ls, null),
    itemChoice: (d, l, s) => choiceFor(d, l, s),
    zoomBeside: true,
    tileExtra: (s, l, d) => {
      const key = pickKey(d.id || "", l.id, s.index);
      const selected = dashboard?.key === key && dashboard.id === s.dashboard_id;
      return `<button type="button" class="ds-tile-open" data-ds-open="${R.esc(key)}" aria-controls="${DS.ID}" aria-expanded="${selected}" aria-label="Dashboard details for ${R.esc(s.name)}"></button>`;
    },
    pendingBar: (d) => {
      const f = st.flash[d.id];
      delete st.flash[d.id];
      return R.pendingBar(d, pendingCount(d), f && f.msg, f && f.err);
    },
  };

  function localFocusKey(el) {
    if (!el || !host.contains(el)) return null;
    for (const a of [
      "data-ds-open",
      "data-fold",
      "data-collapse",
      "data-toggle-day",
      "data-dpick",
      "data-push",
      "data-peek",
      "data-zoom",
      "data-gear",
      "data-item",
      "data-win-edit",
      "data-name-edit",
      "data-undo",
      "data-save",
    ]) {
      const v = el.getAttribute(a);
      if (v !== null) return `[${a}="${CSS.escape(v)}"]`;
    }
    if (el.matches("[data-tl-row]"))
      return `[data-tl-row="${el.dataset.tlRow}"][data-display="${CSS.escape(el.dataset.display)}"]`;
    if (el.matches(".lu-blk[data-edit]"))
      return `.lu-blk[data-edit][data-lineup="${CSS.escape(el.dataset.lineup)}"]`;
    if (el.matches(".lu-strip-scroll")) {
      const r = el.closest(".lu-row");
      return r ? `#${CSS.escape(r.id)} .lu-strip-scroll` : null;
    }
    return null;
  }

  function focusKey(el) {
    const key = localFocusKey(el);
    if (!key) return null;
    const did = displayOf(el);
    const day = el.closest(".lu-trk[data-day], .lu-tlg-row[data-day]")?.dataset.day;
    return (
      (did === undefined ? "" : `.lu-ds[data-display="${CSS.escape(did)}"] `) +
      (day === undefined ? "" : `[data-day="${day}"] `) +
      key
    );
  }
  // Keep the actual decoded image elements when a poll rebuilds the cards.
  // Parse off-DOM: assigning src to connected replacement images can start
  // needless loads before we have a chance to reuse the original elements.
  function replaceCards(html) {
    const images = new Map();
    const key = (img) =>
      ["src", "loading", "fetchpriority"].map((a) => img.getAttribute(a) || "").join("|");
    host.querySelectorAll(".lu-thumb img").forEach((img) => {
      const k = key(img);
      if (!images.has(k)) images.set(k, []);
      images.get(k).push(img);
    });
    const template = document.createElement("template");
    template.innerHTML = html;
    template.content.querySelectorAll(".lu-thumb img").forEach((fresh) => {
      const previous = images.get(key(fresh))?.shift();
      if (!previous) return;
      // Copy current markup attributes (including display-gamut attributes)
      // without resetting src or discarding the browser's decoded pixels.
      for (const attr of [...previous.attributes]) {
        if (!fresh.hasAttribute(attr.name)) previous.removeAttribute(attr.name);
      }
      for (const attr of fresh.attributes) {
        if (previous.getAttribute(attr.name) !== attr.value)
          previous.setAttribute(attr.name, attr.value);
      }
      fresh.replaceWith(previous);
    });
    host.replaceChildren(template.content);
  }

  let thumbFollowups = 0;
  let thumbTimer = null;
  function followColdThumbs() {
    if (!host.querySelector(".lu-thumb:not(.empty) .lu-thumb-ph")) {
      clearTimeout(thumbTimer);
      thumbTimer = null;
      thumbFollowups = 0;
    } else if (thumbTimer === null && thumbFollowups < 5) {
      thumbTimer = setTimeout(
        () => {
          thumbTimer = null;
          thumbFollowups++;
          refresh();
        },
        3000 * 2 ** thumbFollowups
      );
    }
  }

  /* --------------------------------------------------- keep the view still */
  // Folding a row, collapsing a display, Fold all and the auto-refresh keep one
  // header where it was on screen. Safari jumps when the cards are redrawn
  // (the auto-refresh, a display opening), and any browser jumps when a
  // collapse near the end leaves the page too short to stay where it was: a
  // spacer under the cards (.lu-hold) takes up that slack and shrinks back as
  // the person scrolls up. Search, the filters and the view switch redraw too,
  // but they change what is listed: the page keeps its own scroll there.
  let pinned = null; // the header to keep still through the next redraw
  const hold = document.createElement("div");
  hold.className = "lu-hold";
  hold.setAttribute("aria-hidden", "true");
  hold.hidden = true;
  host.after(hold);
  let holdPx = 0;
  function setHold(px) {
    // Safari scrolls the page up if the spacer shrinks in the same layout as the
    // cards change: lay out what has changed so far first.
    void document.documentElement.scrollHeight;
    holdPx = Math.max(0, Math.round(px));
    hold.style.height = `${holdPx}px`;
    hold.hidden = !holdPx;
  }
  const slackBelow = () =>
    document.documentElement.scrollHeight - window.innerHeight - window.scrollY;
  let heldUntil = 0;
  let heldT = null;
  // Room for the page to lose ``px`` of height without the browser scrolling it
  // up. A page at its top cannot jump: no spacer there, where it would only
  // leave a gap above the footer.
  function roomToLose(px) {
    if (window.scrollY <= 0) return;
    const short = px - slackBelow();
    if (short > 0) setHold(holdPx + short);
    // The room is spoken for until the slide has shut: a scroll event that was
    // already on its way must not hand it back first.
    heldUntil = performance.now() + 400;
    clearTimeout(heldT);
    heldT = setTimeout(trimHold, 420);
  }
  // Room to scroll ``px`` further down. Twice: a page shorter than the window
  // reports the window's height, so the first measure can fall short.
  function roomToScroll(px) {
    for (let i = 0; i < 2; i++) {
      const short = px - slackBelow();
      if (short > 0) setHold(holdPx + short);
    }
  }
  // Give back whatever of the spacer is no longer holding the page up: all of
  // it once the page is back at its top.
  function trimHold() {
    if (!holdPx || performance.now() < heldUntil) return;
    if (window.scrollY <= 0) return setHold(0);
    const slack = slackBelow();
    if (slack > 0) setHold(holdPx - slack);
  }
  window.addEventListener("scroll", trimHold, { passive: true });
  // A selector that finds the same header after a redraw.
  function anchorSel(el) {
    if (!host.contains(el)) return null;
    const row = el.closest(".lu-row");
    if (row && row.id) return `#${CSS.escape(row.id)} > .lu-row-head`;
    const ds = el.closest(".lu-ds");
    if (ds) return `.lu-ds[data-display="${CSS.escape(ds.dataset.display || "")}"] .lu-ds-hdr`;
    return null;
  }
  // The first row or display header in view.
  function viewAnchor() {
    for (const el of host.querySelectorAll(".lu-row-head, .lu-ds-hdr")) {
      if (!el.getClientRects().length) continue;
      const r = el.getBoundingClientRect();
      if (r.bottom > 0 && r.top < window.innerHeight) return el;
    }
    return null;
  }
  // Run ``change`` and scroll back by however far ``el`` (or its redrawn self) moved.
  function keepStill(el, change) {
    if (!el || !el.isConnected) return change();
    const sel = anchorSel(el);
    const top = el.getBoundingClientRect().top;
    // A page that gets too short mid-change is scrolled up by the browser, and
    // the engines differ on when that shows (Chromium takes it back if the page
    // grows again within the same task). So it never gets too short: spare
    // room for losing every card goes under them first, and what was not
    // needed comes straight back out.
    const spare = window.scrollY > 0 ? Math.ceil(host.getBoundingClientRect().height) : 0;
    if (spare) setHold(holdPx + spare);
    const out = change();
    const now = (sel && host.querySelector(sel)) || (el.isConnected ? el : null);
    if (now && now.getClientRects().length) {
      const d = now.getBoundingClientRect().top - top;
      if (d >= 1) roomToScroll(d);
      if (Math.abs(d) >= 1) window.scrollBy({ top: d, behavior: "instant" });
    }
    if (spare) setHold(holdPx - Math.min(spare, Math.max(0, slackBelow())));
    return out;
  }

  // Opening or closing a body: its height and opacity, about 200ms, ease-out;
  // nothing under reduced motion. ``done`` runs when it has finished (at once
  // without motion); a newer slide on the same body cancels this one.
  function slide(el, open, done) {
    if (!el) {
      if (done) done();
      return;
    }
    el.getAnimations().forEach((a) => a.cancel());
    if (reduceMotion() || typeof el.animate !== "function") {
      if (done) done();
      return;
    }
    // Shutting ends, and opening starts, with the page shorter by all that this
    // body adds to it: room for that first, so the browser never scrolls it up.
    // (Measured with spare room under the cards, or measuring it would itself
    // make the page too short.)
    const full = host.getBoundingClientRect().height;
    const spare = window.scrollY > 0 ? Math.ceil(full) : 0;
    if (spare) setHold(holdPx + spare);
    el.style.display = "none";
    const without = host.getBoundingClientRect().height;
    el.style.display = "";
    if (spare) setHold(holdPx - spare);
    roomToLose(full - without);
    const cs = getComputedStyle(el);
    const shown = {
      height: `${el.getBoundingClientRect().height}px`,
      paddingTop: cs.paddingTop,
      paddingBottom: cs.paddingBottom,
      opacity: 1,
    };
    const gone = { height: "0px", paddingTop: "0px", paddingBottom: "0px", opacity: 0 };
    el.style.overflow = "hidden";
    el.style.boxSizing = "border-box";
    const a = el.animate(open ? [gone, shown] : [shown, gone], {
      duration: open ? 200 : 170,
      easing: "cubic-bezier(0.22, 1, 0.36, 1)",
    });
    const tidy = () => {
      el.style.overflow = "";
      el.style.boxSizing = "";
    };
    a.onfinish = () => {
      tidy();
      if (done) done();
    };
    a.oncancel = tidy;
  }

  let hasRendered = false;

  let lastRO = null;
  function render() {
    const scrolls = {};
    if (hasRendered)
      host.querySelectorAll(".lu-row").forEach((r) => {
        const sc = r.querySelector(".lu-strip-scroll");
        if (sc) scrolls[r.id] = sc.scrollLeft;
      });
    hasRendered = true;
    const lanes = {};
    host.querySelectorAll("[data-tl-scroll]").forEach((x) => {
      lanes[x.dataset.tlScroll] = x.scrollLeft;
    });
    const fk = focusKey(document.activeElement);
    closeDayPop();
    closePeek();
    hideTip();

    ui.seen = new Set();
    let html = "";
    const shownIds = new Set();
    const allIds = new Set();
    const screens = new Set();
    let matched = 0; // what the search and filters keep, before Today | All
    vm.displays.forEach((d) => {
      for (const l of d.lineups) {
        allIds.add(l.id);
        if (matches(l, d) && inScope(l, d)) {
          shownIds.add(l.id);
          screens.add(d.id);
        }
      }
      const n = d.lineups.filter((l) => matches(l, d)).length;
      matched += n;
      if (filtering() && !n) return;
      try {
        const ed = effective(d);
        const uiD = Object.assign({}, ui, { order: (ls) => ordered(ls, d), seen: ui.seen });
        uiD.scopeEmpty = st.scope === "today" ? R.scopeEmpty : null;
        html += R.display(vm, ed, uiD);
      } catch (err) {
        console.error("[lineups] could not draw", d.id, err);
        html += `<div class="lu-render-error" role="alert"><b>Could not draw ${R.esc(d.name)}.</b> ${R.esc(err && err.message ? err.message : err)}</div>`;
      }
    });
    const orphans = vm.unassigned || [];
    for (const l of orphans) {
      allIds.add(l.id);
      if (matches(l, null) && inScope(l, null)) shownIds.add(l.id);
    }
    const total = allIds.size;
    const shown = shownIds.size;
    const on = orphans.filter((l) => matches(l, null)).length;
    matched += on;
    const onScoped = orphans.filter((l) => matches(l, null) && inScope(l, null)).length;
    if (orphans.length && onScoped) html += R.unassigned(vm, ui);
    if (!vm.displays.length && !orphans.length) {
      html = host.innerHTML; // the server's empty state
    }
    // Keep the header a toggle or the auto-refresh pinned where it was.
    const anchor = pinned;
    pinned = null;
    keepStill(anchor, () => replaceCards(html));
    markSteps();
    followColdThumbs();
    lastRO = barReadOnly();
    root.classList.toggle("bar-ro", lastRO);
    const nm = root.querySelector("[data-lu-nomatch]");
    if (nm) nm.hidden = !(filtering() && matched === 0);
    const count = root.querySelector("[data-lu-count]");
    if (count)
      count.textContent =
        shown === total
          ? `${total} lineup${total === 1 ? "" : "s"}`
          : `${shown} of ${total} lineups`;
    if (count && shown === 1 && screens.size > 1)
      count.textContent += " on " + screens.size + " displays";
    root
      .querySelectorAll("[data-view]")
      .forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.view === st.view)));
    syncFoldAll();
    syncScope();

    host.querySelectorAll(".lu-row").forEach((r) => {
      const sc = r.querySelector(".lu-strip-scroll");
      if (sc && r.id in scrolls) sc.scrollLeft = scrolls[r.id];
    });
    host.querySelectorAll("[data-tl-scroll]").forEach((x) => {
      if (x.dataset.tlScroll in lanes) x.scrollLeft = lanes[x.dataset.tlScroll];
    });
    if (fk) {
      const el = host.querySelector(fk);
      if (el) el.focus({ preventScroll: true });
    }
    drawSidebar();
    syncZoom(); // a lightbox open over the page follows the redraw
    requestAnimationFrame(() => {
      fit();
      host.querySelectorAll(".lu-row:not(.is-folded) .lu-strip-scroll").forEach((sc) => {
        const r = sc.closest(".lu-row");
        if (!(r.id in scrolls)) scrollToNow(sc);
        stripFades(sc);
      });
      // A week grid wider than its card opens scrolled to now.
      host.querySelectorAll("[data-tl-scroll]").forEach((sc) => {
        if (sc.dataset.tlScroll in lanes || sc.scrollWidth <= sc.clientWidth) return;
        const trk = sc.querySelector(".lu-tlg-trk");
        if (!trk) return;
        const x = trk.offsetLeft + (vm.now.minute / DAY_MIN) * trk.clientWidth;
        sc.scrollLeft = Math.max(0, x - sc.clientWidth * 0.55);
      });
    });
  }

  function scrollToNow(sc) {
    const now = sc.querySelector(".lu-step.is-now, .lu-step.is-waiting");
    if (now && sc.scrollWidth > sc.clientWidth) sc.scrollLeft = Math.max(0, now.offsetLeft - 24);
  }
  function stripFades(sc) {
    const max = sc.scrollWidth - sc.clientWidth;
    sc.classList.toggle("fade-l", max > 1 && sc.scrollLeft > 2);
    sc.classList.toggle("fade-r", max > 1 && sc.scrollLeft < max - 2);
  }
  document.addEventListener(
    "scroll",
    (e) => {
      if (e.target.classList && e.target.classList.contains("lu-strip-scroll"))
        stripFades(e.target);
    },
    true
  );

  // Today | All: the toggle's pressed state, plus the container attribute that
  // the server's first-paint rule hands over to (drawing is done in render).
  function syncScope() {
    root.removeAttribute("data-lu-boot-scope");
    root.removeAttribute("data-lu-boot-collapse");
    root.querySelectorAll("style[data-lu-boot-open]").forEach((el) => el.remove());
    root.dataset.luScope = st.scope;
    // The Timeline always shows the whole week, so the toggle waits for Cards.
    root.querySelectorAll("[data-lu-scope-seg]").forEach((g) => {
      g.hidden = st.view === "timeline";
    });
    root
      .querySelectorAll("[data-lu-scope-seg] [data-scope]")
      .forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.scope === st.scope)));
  }

  function syncFoldAll() {
    const fa = root.querySelector("[data-fold-all]");
    if (!fa) return;
    const anyOpen = vm.displays.some(
      (d) => !isCollapsed(d.id) && (st.view !== "cards" || d.lineups.some((l) => !isFolded(l)))
    );
    fa.querySelector("span").textContent = anyOpen ? "Fold all" : "Unfold all";
    fa.dataset.mode = anyOpen ? "fold" : "unfold";
  }

  /* Layout passes that need pixels: hide labels that do not fit, place lane
     thumbnails without overlap (now/next/waiting first), keep edge labels
     inside their track. */
  function fit() {
    try {
      host.querySelectorAll(".lu-strip-scroll").forEach(stripFades);
      host.querySelectorAll(".lu-blk-l").forEach((el) => {
        el.classList.remove("gone");
        if (el.parentElement.clientWidth < 40) el.classList.add("gone");
      });
      host
        .querySelectorAll(".lu-pz")
        .forEach((el) => el.classList.toggle("noicon", el.clientWidth < 24));
      host.querySelectorAll(".lu-blk-side").forEach(R.fitSide);
      host.querySelectorAll(".lu-tlg-trk").forEach(fitWeekRow);
      host.querySelectorAll(".lu-blk").forEach(thinTicks);
      updateFlags();
    } catch (err) {
      console.error("[lineups] layout pass failed", err);
    }
  }

  /* Later advances are hairlines; a fast rotation would turn them into a
     smear, so keep one per TICK_GAP pixels and none under the label (never
     hiding the next one). */
  const TICK_GAP = 6;
  function thinTicks(blk) {
    const ts = blk.querySelectorAll(".lu-tick");
    if (!ts.length) return;
    const w = blk.clientWidth;
    const nx = blk.querySelector(".lu-tick.next");
    const nextX = nx ? (parseFloat(nx.style.left) / 100) * w : null;
    const lab = blk.querySelector(".lu-blk-l:not(.gone)");
    let last = lab && lab.offsetWidth ? lab.offsetLeft + lab.offsetWidth : -Infinity;
    ts.forEach((t) => {
      if (t === nx) return;
      const x = (parseFloat(t.style.left) / 100) * w;
      const thin =
        x - last < TICK_GAP ||
        x < TICK_GAP / 2 ||
        x > w - TICK_GAP / 2 ||
        (nextX !== null && Math.abs(x - nextX) < TICK_GAP);
      t.classList.toggle("thin", thin);
      if (!thin) last = x;
    });
  }

  /* The flag over the next advance ("Update in 5 min", a .lu-nflag child of
     the bar). Its arrow points at the line; the body is centred on it, kept
     inside the bar, moved to the right of the line when the now marker would
     sit under it, and lifted over the marker's knob when that is too close. The text counts down every 30 s (and on every
     redraw) from data-in, the seconds left when the view-model was built;
     once that is past, it hides until the next re-read redraws the bar. */
  function placeFlag(f) {
    const trk = f.parentElement;
    const w = trk.clientWidth;
    const v = (k) => parseFloat(f.style.getPropertyValue(k));
    const x = ((v("--bl") + (v("--tp") * v("--bw")) / 100) / 100) * w;
    const fw = f.offsetWidth;
    f.classList.toggle("gone", fw + 8 > w);
    let left = x - fw / 2;
    const now = trk.querySelector(".lu-nowm");
    const nowX = now ? (parseFloat(now.style.left) / 100) * w : null;
    if (nowX !== null && nowX > left - 6 && nowX < left + fw + 6) left = x - 8;
    left = Math.max(0, Math.min(left, w - fw));
    // Still over the now marker's knob: ride above it.
    f.classList.toggle("lift", nowX !== null && nowX > left - 5 && nowX < left + fw + 5);
    f.style.left = left + "px";
    f.style.setProperty("--ax", Math.max(8, Math.min(x - left, fw - 8)) + "px");
    f.classList.add("placed");
  }
  function updateFlags() {
    const t = Date.now();
    host.querySelectorAll(".lu-nflag").forEach((f) => {
      if (!f.dataset.due) f.dataset.due = String(t + Number(f.dataset.in) * 1000);
      const left = Number(f.dataset.due) - t;
      f.hidden = left < 0;
      if (f.hidden) return;
      const text = R.updateInLabel(Math.floor(left / 60000));
      if (text && f.textContent !== text) f.textContent = text;
      placeFlag(f);
    });
  }
  setInterval(updateFlags, 30000);

  /* Instant tooltip for the advance ticks (data-tip). The native title takes
     about a second; this one sits in <body>, outside every clipping bar, above
     the line (above the flag, for the next one), kept inside the bar and the
     screen, and below the bar when there is no room above. */
  const tip = document.createElement("div");
  tip.className = "lu-tip";
  tip.setAttribute("role", "tooltip");
  tip.hidden = true;
  document.body.appendChild(tip);
  const hideTip = () => {
    tip.hidden = true;
  };
  function showTip(tick) {
    const trk = tick.closest(".lu-trk");
    if (!trk) return;
    tip.textContent = tick.dataset.tip;
    tip.hidden = false;
    const flag = tick.classList.contains("next")
      ? trk.querySelector(".lu-nflag:not([hidden])")
      : null;
    const tr = tick.getBoundingClientRect();
    const br = trk.getBoundingClientRect();
    const above = (flag ? flag.getBoundingClientRect().top : br.top) - 6;
    const w = tip.offsetWidth;
    const h = tip.offsetHeight;
    const lo = Math.max(4, br.left);
    const hi = Math.min(window.innerWidth - 4, br.right);
    const x = Math.max(lo, Math.min(tr.left + tr.width / 2 - w / 2, hi - w));
    tip.style.left = x + "px";
    tip.style.top = (above - h < 4 ? br.bottom + 6 : above - h) + "px";
  }
  host.addEventListener("pointerover", (e) => {
    const tick = e.target.closest && e.target.closest(".lu-tick[data-tip]");
    if (tick && e.pointerType !== "touch") showTip(tick);
  });
  host.addEventListener("pointerout", (e) => {
    const tick = e.target.closest && e.target.closest(".lu-tick");
    if (tick && !tick.contains(e.relatedTarget)) hideTip();
  });
  host.addEventListener("pointerdown", hideTip);
  window.addEventListener("scroll", hideTip, { capture: true, passive: true });
  document.addEventListener("keydown", (e) => e.key === "Escape" && hideTip());

  /* Timeline: an open block's steps sit left-aligned inside it with 10px
     padding and one fixed gap (--lu-wb-gap); when they do not all fit, as many
     as fit show (from NOW on the live block) and a "+N" chip lists them all.
     The next pill flips or shortens to stay inside; hold labels hide when
     their stretch is too short. */
  function placeBlockThumbs(blk) {
    const ts = [...blk.querySelectorAll(".lu-wb-th")];
    blk.querySelectorAll(".lu-wb-more").forEach((x) => x.remove());
    const rep = blk.querySelector(".lu-wb-rep");
    if (!ts.length) return;
    const PAD = 10;
    const GAP = parseFloat(getComputedStyle(blk).getPropertyValue("--lu-wb-gap")) || 6;
    const bw = blk.clientWidth;
    const n = ts.length;
    ts.forEach((t) => {
      t.hidden = false;
    });
    const room = bw - 2 * PAD;
    const ws = ts.map((t) => t.getBoundingClientRect().width);
    const fits = n === 1 || ws.reduce((a, w) => a + w, 0) + (n - 1) * GAP <= room;
    const start = fits
      ? 0
      : Math.max(
          0,
          ts.findIndex((t) => t.dataset.role === "now" || t.dataset.role === "waiting")
        );
    const order = ts.slice(start).concat(ts.slice(0, start));
    const CHIP = 30;
    let x = PAD;
    let m = 0;
    order.forEach((t, j) => {
      const w = ws[ts.indexOf(t)];
      if (fits || (j === m && x + w + CHIP <= PAD + room)) {
        t.style.left = x + "px";
        x += w + GAP;
        m++;
      } else t.hidden = true;
    });
    if (m < n) {
      const chip = document.createElement("span");
      chip.className = "lu-wb-more";
      chip.textContent = `+${n - m}`;
      chip.title = "All steps: " + ts.map((t) => t.title).join(", ");
      chip.style.left = x + "px";
      blk.appendChild(chip);
    }
    if (rep) {
      // "×N updates" follows the one thumb at the same gap; it shortens to
      // "×N", then hides, when the block is too narrow (the thumb's tooltip
      // still lists every refresh).
      rep.hidden = false;
      rep.classList.remove("short");
      rep.style.left = x + "px";
      if (x + rep.offsetWidth > bw - PAD) rep.classList.add("short");
      if (x + rep.offsetWidth > bw - PAD) rep.hidden = true;
    }
    const lab = blk.querySelector(".lu-blk-l");
    const pill = blk.querySelector(".lu-tnext-l");
    if (lab) lab.classList.remove("gone");
    if (pill) {
      const nd = pill.querySelector(".lu-nx-d");
      pill.style.visibility = "";
      pill.style.transform = "";
      if (nd) nd.style.display = "";
      const fits = () => pill.offsetLeft + pill.offsetWidth <= bw - 4;
      if (!fits() && nd) nd.style.display = "none";
      if (!fits()) {
        pill.style.transform = "translateX(calc(-100% - 10px))";
        if (pill.offsetLeft - pill.offsetWidth - 10 < 4) pill.style.visibility = "hidden";
      }
      const pl = pill.style.transform ? pill.offsetLeft - pill.offsetWidth - 10 : pill.offsetLeft;
      if (
        lab &&
        pill.style.visibility !== "hidden" &&
        lab.offsetLeft + lab.offsetWidth > pl - 4 &&
        lab.offsetLeft < pl + pill.offsetWidth
      )
        lab.classList.add("gone");
    }
  }
  function fitWeekRow(trk) {
    trk.querySelectorAll(".lu-blk.open").forEach(placeBlockThumbs);
    trk.querySelectorAll(".lu-wb-hold").forEach((el) => {
      el.classList.remove("gone");
      const room = (Number(el.dataset.hw) / 100) * trk.clientWidth - 16;
      if (trk.classList.contains("xopen") && el.offsetWidth > room) el.classList.add("gone");
    });
  }

  function toggleWeekRow(did, day, open, batch) {
    const set = (st.tlOpen[did] = st.tlOpen[did] || new Set());
    if (open === undefined) open = !set.has(day);
    if (open) set.add(day);
    else set.delete(day);
    const row = host.querySelector(
      `.lu-tlg-row[data-display="${CSS.escape(did)}"][data-day="${day}"]`
    );
    if (row) {
      row.classList.toggle("is-open", open);
      row.querySelector(".lu-tlg-lab").setAttribute("aria-expanded", String(open));
      const trk = row.querySelector(".lu-tlg-trk");
      trk.classList.toggle("xopen", open && !!trk.querySelector(".lu-blk:not(.hold):not(.push)"));
      trk.querySelectorAll(".lu-blk:not(.hold):not(.push)").forEach((b) => {
        b.classList.toggle("open", open);
        b.setAttribute("aria-expanded", String(open));
      });
      if (open) fitWeekRow(trk);
    }
    if (!batch) {
      saveTl();
      syncTlAll(did);
    }
  }
  function syncTlAll(did) {
    const b = host.querySelector(`[data-tl-all="${CSS.escape(did)}"]`);
    if (!b) return;
    const all = (st.tlOpen[did] || new Set()).size === 7;
    b.dataset.mode = all ? "fold" : "unfold";
    b.querySelector("span").textContent = all ? "Fold all" : "Unfold all";
  }

  /* ------------------------------------------------------------ accent */
  // The accent is the app's (server colour or design default). Text on it
  // must reach 4.5:1: nudge it a step at a time toward black under light
  // text, toward white under dark text. A warm accent (red, orange, amber)
  // flags .acc-warm so Quiet hours and queued dots never read as the accent.
  const probe = document.createElement("i");
  probe.style.cssText = "position:absolute;width:0;height:0;overflow:hidden";
  function rgbOf(cssColor) {
    probe.style.color = "";
    probe.style.color = cssColor;
    root.appendChild(probe);
    const c = getComputedStyle(probe).color;
    probe.remove();
    let m = c.match(/rgba?\(\s*([\d.]+)[ ,]+([\d.]+)[ ,]+([\d.]+)/);
    if (m) return [+m[1] / 255, +m[2] / 255, +m[3] / 255];
    m = c.match(/color\(srgb\s+([\d.]+)\s+([\d.]+)\s+([\d.]+)/);
    if (m) return [+m[1], +m[2], +m[3]];
    return null;
  }
  const lin = (c) => (c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  const lum = (rgb) => 0.2126 * lin(rgb[0]) + 0.7152 * lin(rgb[1]) + 0.0722 * lin(rgb[2]);
  const contrast = (a, b) => {
    const x = lum(a);
    const y = lum(b);
    return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
  };
  const hex = (rgb) =>
    "#" +
    rgb
      .map((c) =>
        Math.round(Math.min(1, Math.max(0, c)) * 255)
          .toString(16)
          .padStart(2, "0")
      )
      .join("");
  function hueOf(rgb) {
    const [r, g, b] = rgb;
    const mx = Math.max(r, g, b);
    const mn = Math.min(r, g, b);
    const dl = mx - mn;
    if (dl < 0.08) return -1; // grey / black / white: no hue
    const hu = mx === r ? ((g - b) / dl) % 6 : mx === g ? (b - r) / dl + 2 : (r - g) / dl + 4;
    return (hu * 60 + 360) % 360;
  }
  function applyAccent() {
    root.style.removeProperty("--lu-acc");
    const acc = rgbOf("var(--lu-acc)");
    const fg = rgbOf("var(--lu-acc-fg)");
    if (!acc || !fg) return;
    let c = acc;
    const target = lum(fg) > 0.5 ? 0 : 1;
    for (let i = 0; i < 30 && contrast(c, fg) < 4.5; i++) c = c.map((x) => x + (target - x) * 0.04);
    if (c !== acc) root.style.setProperty("--lu-acc", hex(c));
    const hu = hueOf(c);
    root.classList.toggle("acc-warm", hu >= 0 && (hu < 65 || hu > 340));
  }

  /* ------------------------------------------------------------ sheets */
  // On phones the day picker and the items popover open as bottom sheets
  // (CSS): a scrim closes them on tap and the page behind stops scrolling.
  const sheetMQ = window.matchMedia(
    "(max-width: 600px), (pointer: coarse) and (max-height: 500px)"
  );
  let lockedScroll = null;
  let modal = null;
  function activateModal(pop, opener) {
    const inert = [];
    for (let node = pop; node && node !== document.body; node = node.parentElement) {
      [...node.parentElement.children].forEach((sibling) => {
        if (sibling === node || sibling.hasAttribute("data-sheet-scrim")) return;
        inert.push([sibling, sibling.inert]);
        sibling.inert = true;
      });
    }
    modal = { pop, opener, inert };
  }
  document.addEventListener(
    "keydown",
    (e) => {
      if (!modal || e.key !== "Tab") return;
      const items = [
        ...modal.pop.querySelectorAll("button:not(:disabled), a[href], input, [tabindex='0']"),
      ].filter((el) => el.getClientRects().length);
      if (!items.length) return;
      const first = items[0],
        last = items[items.length - 1];
      if (e.shiftKey && document.activeElement === first) {
        e.preventDefault();
        last.focus();
      } else if (!e.shiftKey && document.activeElement === last) {
        e.preventDefault();
        first.focus();
      }
    },
    true
  );
  function releaseModal() {
    if (!modal || modal.pop.isConnected) return;
    const { opener, inert } = modal;
    modal = null;
    inert.forEach(([el, was]) => {
      el.inert = was;
    });
    if (opener.isConnected) opener.focus({ preventScroll: true });
  }
  function openSheet() {
    if (!sheetMQ.matches) return;
    if (!root.querySelector("[data-sheet-scrim]"))
      root.insertAdjacentHTML(
        "beforeend",
        '<div class="lu-sheet-scrim" data-sheet-scrim aria-hidden="true"></div>'
      );
    if (lockedScroll === null) {
      lockedScroll = [document.documentElement.style.overflow, document.body.style.overflow];
      document.documentElement.style.overflow = "hidden";
      document.body.style.overflow = "hidden";
    }
  }
  function unlockScroll() {
    if (lockedScroll !== null) {
      document.documentElement.style.overflow = lockedScroll[0];
      document.body.style.overflow = lockedScroll[1];
      lockedScroll = null;
    }
  }
  function closeSheet() {
    releaseModal();
    if (root.querySelector(".lu-dp-pop, .lu-peek")) return;
    root.querySelectorAll("[data-sheet-scrim]").forEach((x) => x.remove());
    // A redraw closes the popovers (and so lands here) while the lightbox keeps the page still.
    if (window.TesseraeLineupsLightbox && window.TesseraeLineupsLightbox.isOpen()) return;
    unlockScroll();
  }

  /* ------------------------------------------------------------ day picker */
  function closeDayPop() {
    root.querySelectorAll(".lu-dp-pop").forEach((p) => p.remove());
    root
      .querySelectorAll('.lu-dp-btn[aria-expanded="true"]')
      .forEach((b) => b.setAttribute("aria-expanded", "false"));
    closeSheet();
  }
  function openDayPop(btn) {
    const was = btn.getAttribute("aria-expanded") === "true";
    closeDayPop();
    closePeek();
    if (was) return;
    const d = displayById(btn.dataset.dpick);
    if (!d) return;
    const where = btn.closest(".lu-dpick");
    where.insertAdjacentHTML("beforeend", R.dayPop(d, dayOf(d), vm.now.weekday));
    const pop = where.lastElementChild;
    const card = btn.closest(".lu-ds-card").getBoundingClientRect();
    const r = pop.getBoundingClientRect();
    if (r.left < card.left + 6) pop.style.transform = `translateX(${card.left + 6 - r.left}px)`;
    btn.setAttribute("aria-expanded", "true");
    openSheet();
    activateModal(pop, btn);
    (pop.querySelector("[data-sel]") || pop.querySelector(".lu-dp-day")).focus();
    pop.addEventListener("keydown", (e) => {
      const days = [...pop.querySelectorAll(".lu-dp-day")];
      const i = days.indexOf(document.activeElement);
      if (e.key === "ArrowRight" || e.key === "ArrowLeft") {
        e.preventDefault();
        days[(Math.max(i, 0) + (e.key === "ArrowRight" ? 1 : 6)) % 7].focus();
      } else if (e.key === "Home" || e.key === "End") {
        e.preventDefault();
        days[e.key === "Home" ? 0 : 6].focus();
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        closeDayPop();
        btn.focus();
      }
    });
  }

  /* ------------------------------------------------------------ peek */
  function closePeek() {
    root.querySelectorAll(".lu-peek").forEach((p) => p.remove());
    root
      .querySelectorAll('[data-peek][aria-expanded="true"]')
      .forEach((b) => b.setAttribute("aria-expanded", "false"));
    closeSheet();
  }
  function openPeek(btn) {
    const was = btn.getAttribute("aria-expanded") === "true";
    closePeek();
    closeDayPop();
    if (was) return;
    const [lid, i] = btn.dataset.peek.split(":");
    const found = lineupOf(lid, displayOf(btn));
    if (!found) return;
    const s = found.l.steps[Number(i)];
    const d = found.d || { id: "", name: "", orientation: "l" };
    const body = btn.closest(".lu-row-body");
    body.insertAdjacentHTML("beforeend", R.peek(d, found.l, s));
    const pop = body.lastElementChild;
    const br = body.getBoundingClientRect();
    const tr = btn.closest(".lu-tile").getBoundingClientRect();
    pop.style.left = Math.max(0, Math.min(tr.left - br.left, br.width - pop.offsetWidth)) + "px";
    pop.style.top = tr.bottom - br.top + 8 + "px";
    btn.setAttribute("aria-expanded", "true");
    openSheet();
    activateModal(pop, btn);
    pop.querySelector("[data-peek-close]").focus({ preventScroll: true });
  }

  /* ------------------------------------------------------------ items */
  // What a person chose with the arrows on a step (tile or lightbox), per display, lineup
  // and step. Ours, not the server's: it survives every redraw and is dropped when the step
  // no longer offers it. Two kinds:
  //  - pick (a gallery, or any widget that lists its items): {key, idx, ...}, an item named in the step's list.
  //    Previews are asked for once the arrows have rested (ITEM_DEBOUNCE), so clicking
  //    through a folder asks for the item you stopped on, not every one passed.
  //  - draw (a widget that cannot name its items but differs per render): {mode: "draw",
  //    hist: [entry], pos}. Next draws the dashboard once more (one at a time) and shows it;
  //    previous walks back through what was already drawn here without drawing again. An
  //    entry is {key: "draw:<nonce>:<n>", state: "loading" | "ready" | "error", thumb_url,
  //    large_url, sig}.
  // choiceFor() gives the renderers one shape for both.
  const ITEM_DEBOUNCE = 280;
  const ITEM_POLL = 1500;
  const ITEM_POLLS = 40;
  const DRAW_KEEP = 8; // pictures kept per step to go back through
  const picks = new Map();
  let pickSeq = 0;
  const pickKey = (did, lid, i) => `${did}|${lid}|${i}`;
  function stopPick(p) {
    clearTimeout(p.timer);
    (p.hist || []).forEach((e) => clearTimeout(e.timer));
  }
  function dropPick(k) {
    const p = picks.get(k);
    if (p) stopPick(p);
    picks.delete(k);
  }
  function choiceFor(d, l, s) {
    const k = pickKey(d.id, l.id, s.index);
    const p = picks.get(k);
    if (!p) return null;
    const landed = p.pushed && (s.composition_digest || "") !== p.digest;
    if (p.mode === "draw") {
      if (p.dash !== s.dashboard_id || !s.draw_items || landed) {
        dropPick(k);
        return null;
      }
      const e = p.pos >= 0 ? p.hist[p.pos] : null;
      return e
        ? {
            mode: "draw",
            owner: p,
            key: e.key,
            state: e.state,
            thumb_url: e.thumb_url,
            large_url: e.large_url,
            error: e.error,
            pos: p.pos,
            of: p.hist.length,
            note: p.note,
          }
        : null;
    }
    const it = p.item || (s.pick_items && s.items ? s.items[p.idx] : null);
    // Gone: another dashboard now, the item left the list, or what was pushed has landed.
    if (p.dash !== s.dashboard_id || (p.key && it?.key !== p.key) || landed) {
      dropPick(k);
      return null;
    }
    return p;
  }
  const largeUrl = (u) => (u ? u + (u.includes("?") ? "&" : "?") + "lg=1" : "");
  function stepOf(did, lid, i) {
    const found = lineupOf(lid, did);
    const s = found && found.l.steps[Number(i)];
    return s ? { d: found.d, l: found.l, s } : null;
  }
  // Ask for ``e``'s picture until it is drawn. ``owner`` is the pick it belongs to (itself,
  // for a named item); the chain stops when either is gone.
  function pollEntry(k, owner, e, n) {
    const alive = () => picks.get(k) === owner && (owner === e || owner.hist.includes(e));
    if (!alive()) return;
    const [did, lid, i] = k.split("|");
    const at = stepOf(did, lid, i);
    if (!at) return;
    const tok = e.token;
    const fail = (msg) => {
      e.state = "error";
      e.error = msg;
      pickChanged();
    };
    API.stepItem(at.l, at.s, did, e.key).then(
      (r) => {
        if (!alive() || e.token !== tok) return;
        if (r && r.state === "ready") {
          e.state = "ready";
          e.thumb_url = r.thumb_url;
          e.large_url = r.large_url;
          e.sig = r.sig || "";
          const twin = owner.hist && e.sig && owner.hist.find((x) => x !== e && x.sig === e.sig);
          if (twin) {
            // The widget drew what it already drew: not a new picture, so it is not kept.
            owner.hist.splice(owner.hist.indexOf(e), 1);
            owner.pos = Math.min(owner.pos, owner.hist.length - 1);
            owner.note =
              "That came out the same as one already drawn. Try again, or this may be all there is.";
            say(owner.note);
          }
          pickChanged();
        } else if (n >= ITEM_POLLS) {
          fail("It took too long to draw.");
        } else {
          e.timer = setTimeout(() => pollEntry(k, owner, e, n + 1), ITEM_POLL);
        }
      },
      (err) => {
        if (!alive() || e.token !== tok) return;
        if (err && err.status === 503 && n < 8) {
          // Other previews are being drawn; wait our turn instead of piling on.
          e.timer = setTimeout(() => pollEntry(k, owner, e, n + 1), 5000);
          return;
        }
        fail(
          err && err.status === 503
            ? "Too many previews are being drawn; try again in a moment."
            : (err && err.message) || "It could not be drawn."
        );
      }
    );
  }
  const newNonce = () => {
    const a = new Uint8Array(6);
    if (window.crypto && crypto.getRandomValues) crypto.getRandomValues(a);
    else a.forEach((_, j) => (a[j] = Math.floor(Math.random() * 256)));
    return [...a].map((b) => b.toString(16).padStart(2, "0")).join("");
  };
  // Draw next: the next picture already drawn here, else one more drawing (one at a time).
  // Draw previous: back through what was drawn, then to the step as last sent.
  function drawStep(did, lid, i, delta, fresh = false) {
    const at = stepOf(did, lid, i);
    if (!at || !at.s.draw_items) return;
    const k = pickKey(did, lid, i);
    let p = picks.get(k);
    if (!p || p.mode !== "draw" || p.dash !== at.s.dashboard_id) {
      if (p) stopPick(p);
      p = {
        mode: "draw",
        dash: at.s.dashboard_id,
        hist: [],
        pos: -1,
        count: 0,
        pushed: false,
        digest: at.s.composition_digest || "",
        note: "",
        timer: null,
      };
      picks.set(k, p);
    }
    p.note = "";
    if (delta < 0) {
      if (p.pos < 0) return;
      p.pos--;
    } else if (!fresh && p.pos < p.hist.length - 1) {
      p.pos++;
    } else {
      if (p.hist.some((e) => e.state === "loading")) return;
      const e = {
        key: `draw:${newNonce()}:${++p.count}`,
        state: "loading",
        thumb_url: "",
        large_url: "",
        error: "",
        sig: "",
        token: ++pickSeq,
        timer: null,
      };
      p.hist.push(e);
      if (p.hist.length > DRAW_KEEP) clearTimeout(p.hist.shift().timer);
      p.pos = p.hist.length - 1;
      e.timer = setTimeout(() => pollEntry(k, p, e, 0), 0);
      say(`${at.s.name}: drawing another picture.`);
    }
    pickChanged();
  }
  // Move the chosen item by ``delta`` (wrapping); nothing chosen yet starts at the first
  // (next) or the last (previous).
  function stepItem(did, lid, i, delta, item) {
    const at = stepOf(did, lid, i);
    if (!at) return;
    if (at.s.draw_items) return drawStep(did, lid, i, delta);
    if (!item && (!at.s.pick_items || !at.s.items.length)) return;
    const k = pickKey(did, lid, i);
    const cur = picks.get(k);
    const list = dashboard?.key === k && dashboard.strip?.data;
    // A count taken from the sidebar's list outlives the sidebar; one taken from the
    // step's own items is read again, so a refresh that adds an item is counted.
    const listed = list?.matched || cur?.listed || 0;
    const n = listed || at.s.items.length;
    const idx =
      item?.index ??
      (cur && cur.mode !== "draw" ? (cur.idx + delta + n) % n : delta > 0 ? 0 : n - 1);
    if (cur) stopPick(cur);
    const it = item || at.s.items[idx];
    const p = {
      item,
      count: n,
      listed,
      key: it?.key || "",
      idx,
      dash: at.s.dashboard_id,
      state: "loading",
      thumb_url: "",
      large_url: "",
      error: "",
      pushed: false,
      digest: at.s.composition_digest || "",
      token: ++pickSeq,
      timer: null,
    };
    p.timer = setTimeout(async () => {
      let chosen = it;
      try {
        if (!chosen) {
          const found = await API.dashboardItems(at.s.dashboard_id, did, idx, 1, "");
          if (picks.get(k) !== p) return;
          chosen = found.items[0];
          if (!chosen) throw new Error("That item is gone.");
          p.item = chosen;
          p.key = chosen.key;
        }
        say(`${at.s.name}: ${chosen.label}, ${idx + 1} of ${n}. Drawing it.`);
        pollEntry(k, p, p, 0);
      } catch (err) {
        if (picks.get(k) !== p) return;
        p.state = "error";
        p.error = err.message;
        pickChanged();
      }
    }, ITEM_DEBOUNCE);
    picks.set(k, p);
    pickChanged();
  }
  function pickChanged() {
    // A draw finishes on its own time, so a step's peek the user opened
    // meanwhile must survive the redraw (render() closes every popover).
    const peekKey = root.querySelector('[data-peek][aria-expanded="true"]')?.dataset.peek;
    render(); // draws the tile from the choice, then brings an open lightbox up to date
    if (peekKey) {
      const btn = root.querySelector(`[data-peek="${CSS.escape(peekKey)}"]`);
      if (btn) openPeek(btn);
    }
  }

  /* ------------------------------------------------------------ zoom (lightbox) */
  const LB = window.TesseraeLineupsLightbox;
  let zoom = null; // {kind: "step" | "head", did, lid, i, dash, pushing, msg, last}
  let zoomFromSidebar = false;
  let zoomFocus = null; // selector of the control to return to
  function lockPage(el) {
    const inert = [];
    for (let node = el; node && node !== document.body; node = node.parentElement) {
      [...node.parentElement.children].forEach((sibling) => {
        if (sibling === node) return;
        inert.push([sibling, sibling.inert]);
        sibling.inert = true;
      });
    }
    if (lockedScroll === null) {
      lockedScroll = [document.documentElement.style.overflow, document.body.style.overflow];
      document.documentElement.style.overflow = "hidden";
      document.body.style.overflow = "hidden";
    }
    return () => {
      inert.forEach(([x, was]) => {
        x.inert = was;
      });
      unlockScroll();
    };
  }
  function zoomModel() {
    if (!zoom) return null;
    const hooks = {
      onStep: (delta) =>
        zoom && zoom.kind === "step" && stepItem(zoom.did, zoom.lid, zoom.i, delta),
      onPush: () => lightboxPush(),
      onClose: () => closeZoom(),
    };
    if (zoom.kind === "head") {
      const d = displayById(zoom.did);
      if (!d) return gone();
      const op =
        d.on_screen && !(d.placeholder && d.placeholder.state === "delivering")
          ? d.on_screen
          : null;
      const fr = !d.on_screen ? d.frame : null;
      const url = op ? op.thumb_url : fr ? fr.thumb_url : "";
      if (!url) return gone();
      return (zoom.last = {
        ...hooks,
        title: op ? op.name : fr.label,
        sub: `${d.name} · showing now`,
        img: { src: largeUrl(url), alt: `What ${d.name} is showing: ${op ? op.name : fr.label}` },
        aspect: op ? op.aspect : `${d.width || 16}/${d.height || 10}`,
        orientation: (op && op.orientation) || d.orientation,
        gamut: d.gamut,
        greyLevels: d.grey_levels,
      });
    }
    const at = stepOf(zoom.did, zoom.lid, zoom.i);
    if (!at || at.s.dashboard_id !== zoom.dash || at.s.missing || at.s.off_display) return gone();
    const { d, l, s } = at;
    const p = choiceFor(d, l, s);
    const canPush = !!(d.id && l.actions.push_step_url);
    const n = s.items ? s.items.length : 0;
    const url = p && p.state === "ready" ? p.large_url : largeUrl(s.thumb_url);
    const drawn = !!p && p.mode === "draw";
    const it = p && !drawn ? p.item || s.items[p.idx] : null;
    let notice = "";
    if (p && p.state === "error") notice = `Could not draw this one: ${p.error}`;
    const own = picks.get(pickKey(d.id, l.id, s.index));
    if (!notice && own && own.mode === "draw" && own.note) notice = own.note;
    const canNav = canPush && !!l.actions.step_item_url;
    let nav = null;
    if (canNav && s.draw_items) {
      const last = p && p.pos === p.of - 1;
      nav = {
        text: p ? `Drawn here: ${p.pos + 1} of ${p.of}` : "As last sent",
        label: `Draw another ${s.name} picture`,
        prev: "Previous picture",
        next: "Draw the next picture",
        hasPrev: !!p,
        hasNext: !(last && p.state === "loading"),
      };
    } else if (canNav && s.pick_items && n > 1) {
      nav = {
        text: it
          ? `${p.idx + 1} of ${n}${s.item_count > n ? ` (first ${n} of ${s.item_count})` : ""} · ${it.label}`
          : `As last sent · ${s.item_count} items`,
        label: `Choose which ${s.name} item to push`,
        hasPrev: true,
        hasNext: true,
      };
    }
    return (zoom.last = {
      ...hooks,
      title: s.name,
      sub: `${d.name} · step ${s.position}${s.conditional ? " · shows only while its conditions pass" : ""}`,
      img: url
        ? {
            src: url,
            alt: it
              ? `${s.name}: ${it.label}`
              : drawn
                ? `${s.name}, picture ${p.pos + 1}`
                : `${s.name}, as last sent`,
          }
        : null,
      loading: !!p && p.state === "loading",
      notice,
      aspect: s.aspect,
      orientation: d.orientation || s.orientation,
      gamut: d.gamut,
      greyLevels: d.grey_levels,
      nav,
      // The tile's gear, here too: on touch the lightbox is the way to it.
      edit: {
        href: `${window.TESSERAE_URL_PREFIX || ""}/pages/${encodeURIComponent(s.dashboard_id)}`,
        label: `Edit ${s.name}`,
      },
      // Push sends the picture shown: not while it is still drawing or failed to.
      push: canPush
        ? {
            label: "Push now",
            title: p && p.state !== "ready" ? "Wait for this picture to finish" : s.push_title,
            busy: !!zoom.pushing,
            disabled: !!p && p.state !== "ready",
          }
        : null,
      msg: zoom.msg || null,
    });
  }
  // The step left the lineup (or its picture went) while the lightbox was open: keep the
  // picture, take the controls away and say so.
  function gone() {
    const last = zoom && zoom.last;
    if (!last) return null;
    return {
      ...last,
      nav: null,
      push: null,
      edit: null,
      loading: false,
      msg: null,
      notice: "This is no longer on the page, so it can no longer be pushed from here.",
    };
  }
  function syncZoom() {
    if (!zoom || !LB || !LB.isOpen()) return;
    const m = zoomModel();
    if (m) LB.update(m);
  }
  function openZoom(btn) {
    const [kind, a, b] = String(btn.dataset.zoom || "").split(":");
    const did = displayOf(btn);
    if (kind === "step" && did !== undefined) {
      const at = stepOf(did, a, b);
      if (!at) return;
      zoom = {
        kind: "step",
        did,
        lid: a,
        i: Number(b),
        dash: at.s.dashboard_id,
        pushing: false,
        msg: null,
        last: null,
      };
    } else if (kind === "head" && did !== undefined) {
      zoom = { kind: "head", did, pushing: false, msg: null, last: null };
    } else return;
    zoomFromSidebar = sidebar.panel.contains(btn);
    zoomFocus = focusKey(btn);
    closePeek();
    closeDayPop();
    const m = zoomModel();
    if (!m || !LB) {
      zoom = null;
      return;
    }
    LB.open(root, m, lockPage);
  }
  function closeZoom() {
    zoom = null;
    // The opener may have been redrawn while the lightbox was open: find it again.
    const el = zoomFromSidebar
      ? sidebar.panel.querySelector("[data-zoom]")
      : zoomFocus
        ? host.querySelector(zoomFocus)
        : null;
    zoomFocus = null;
    if (el) el.focus({ preventScroll: true });
  }
  async function lightboxPush() {
    if (!zoom || zoom.kind !== "step" || zoom.pushing) return;
    const at = stepOf(zoom.did, zoom.lid, zoom.i);
    if (!at) return;
    const p = choiceFor(at.d, at.l, at.s);
    zoom.pushing = true;
    zoom.msg = null;
    syncZoom();
    try {
      const r = await doPush(at.d, at.l, at.s, p);
      if (!zoom) return;
      zoom.msg = { text: r.msg, kind: r.queued ? "queued" : "ok" };
      say(r.say);
      scheduleRefresh(2500);
    } catch (err) {
      if (!zoom) return;
      zoom.msg = { text: `Could not push: ${err.message}`, kind: "err" };
      say(`Could not push ${at.s.name}: ${err.message}`);
    } finally {
      if (zoom) {
        zoom.pushing = false;
        syncZoom();
      }
    }
  }

  /* ------------------------------------------------------------ push now */
  let lastPointer = "mouse";
  let pressX = 0;
  let pressY = 0;
  document.addEventListener(
    "pointerdown",
    (e) => {
      lastPointer = e.pointerType || "mouse";
      pressX = e.clientX;
      pressY = e.clientY;
    },
    true
  );
  const travelled = (e) =>
    e.detail > 0 && (Math.abs(e.clientX - pressX) > 4 || Math.abs(e.clientY - pressY) > 4);
  const say = (msg) => {
    const live = root.querySelector("[data-lu-live]");
    if (live) live.textContent = msg;
  };
  // One push, from the tile or the lightbox: the same route, the same "lands ..." wording.
  // ``pick`` is the item chosen with the arrows (null: the step as it is).
  async function doPush(d, l, step, pick) {
    // Push sends the picture shown, so never one still drawing or that failed to draw.
    if (pick && pick.state !== "ready") throw new Error("this picture isn't ready yet");
    const res = await API.pushStep(l, step, d ? d.id : "", pick ? pick.key : "");
    if (pick) {
      const own = pick.owner || pick;
      own.pushed = true;
      own.digest = step.composition_digest || "";
    }
    const lands = (res && res.lands) || (d ? d.push_lands : "");
    // A sleeping frame only fetches it at its next check-in: the tile says
    // "Queued · picks up ~3:48 PM", the live region the whole sentence.
    const waits = ((res && res.delivery) || []).filter((n) => n.mode !== "live");
    const mine = waits.find((n) => d && n.device_id === d.id) || waits[0];
    const msg = mine ? mine.short : (res && res.message) || `Pushed${lands ? " · " + lands : ""}`;
    const fresh = res && res.fresh && step.composition_digest ? res.message : "";
    return {
      msg,
      queued: !!mine,
      say: mine ? [fresh, ...waits.map((n) => n.text)].filter(Boolean).join(" ") : msg,
    };
  }
  async function pushNow(btn) {
    const tile = btn.closest(".lu-tile, .lu-pk-item");
    // Touch: the first tap only reveals the button.
    if (
      lastPointer === "touch" &&
      tile &&
      tile.classList.contains("lu-tile") &&
      !tile.classList.contains("reveal")
    ) {
      root.querySelectorAll(".lu-tile.reveal").forEach((x) => x.classList.remove("reveal"));
      tile.classList.add("reveal");
      return;
    }
    const [lid, i] = btn.dataset.push.split(":");
    const found = lineupOf(lid, displayOf(btn));
    if (!found || !tile) return;
    const step = found.l.steps[Number(i)];
    const msgEl = tile.querySelector(".lu-pushed-msg");
    btn.disabled = true;
    try {
      const r = await doPush(
        found.d,
        found.l,
        step,
        found.d ? choiceFor(found.d, found.l, step) : null
      );
      tile.classList.remove("push-failed");
      tile.classList.toggle("push-queued", r.queued);
      tile.classList.add("pushed");
      if (msgEl) msgEl.textContent = r.msg;
      say(r.say);
      scheduleRefresh(2500);
    } catch (err) {
      tile.classList.remove("push-queued");
      tile.classList.add("pushed", "push-failed");
      if (msgEl) msgEl.textContent = "Could not push";
      say(`Could not push ${step.name}: ${err.message}`);
    } finally {
      btn.disabled = false;
      clearTimeout(tile._luPushT);
      // A queued note stays up longer: it carries a time to read.
      tile._luPushT = setTimeout(
        () => tile.classList.remove("pushed", "push-failed", "push-queued", "reveal"),
        tile.classList.contains("push-queued") ? 6000 : 2400
      );
    }
  }

  // A step whose dashboard is bound to another display can never show here.
  // The button is the consent: it adds this display to the dashboard's
  // bindings (its other display keeps working) and the page redraws.
  async function bindStep(btn) {
    const [lid, i] = btn.dataset.bind.split(":");
    const found = lineupOf(lid, displayOf(btn));
    if (!found || !found.d) return;
    const step = found.l.steps[Number(i)];
    btn.disabled = true;
    try {
      await API.bindPages(found.l, [step.dashboard_id], found.d.id);
      say(`${step.name} is now bound to ${found.d.name}`);
      scheduleRefresh(0);
    } catch (err) {
      btn.disabled = false;
      say(`Could not bind ${step.name}: ${err.message}`);
    }
  }

  // Every dashboard gets the time that lets all of them show before the lineup ends.
  async function fitLineup(btn) {
    const found = lineupOf(btn.dataset.fit, displayOf(btn));
    if (!found || !found.d || !found.l.late) return;
    const { d, l } = found;
    btn.disabled = true;
    try {
      const res = await API.fitWindow(l, l.late.fit_minutes);
      generation++;
      const fresh = adoptFresh(res);
      delete st.rowErr[l.id];
      const done = `${l.name}: ${l.late.fit_label.replace("Show each", "each dashboard now shows")}.`;
      st.flash[d.id] = { msg: done };
      say(done);
      if (!fresh) scheduleRefresh(0);
    } catch (err) {
      st.rowErr[l.id] = err.message;
      say(err.message);
    }
    render();
  }

  /* ------------------------------------------------------------ day tiles */
  function toggleDay(btn) {
    const [lid, i] = btn.dataset.toggleDay.split(":");
    const day = Number(i);
    const found = lineupOf(lid, displayOf(btn));
    if (!found || !found.d) return;
    const d = found.d;
    const ed = effective(d);
    const l = ed.lineups.find((x) => x.id === lid);
    const days = l.days.slice();
    if (days[day]) {
      if (days.filter(Boolean).length === 1) {
        st.flash[d.id] = { msg: `${l.name} needs at least one day.` };
        render();
        return;
      }
      days[day] = false;
    } else {
      const [s, e] = winOf(l);
      const one = [0, 0, 0, 0, 0, 0, 0].map((_, j) => j === day);
      const c = clash(ed, l, s, e, one);
      if (c) {
        st.flash[d.id] = { msg: `${R.DAYS[day]} clashes with ${c.o.name} (${c.o.window.label}).` };
        render();
        return;
      }
      days[day] = true;
    }
    const p = (st.pending[d.id] && st.pending[d.id][lid]) || origOf(found.l);
    flashDay(lid, day, days[day]);
    applyEdit(d, found.l, { start_min: p.start_min, end_min: p.end_min, days });
    say(`${R.DAYS[day]} ${days[day] ? "on" : "off"} for ${l.name}.`);
  }
  // The tile just clicked shows a check (now on) or an x (now off) in place of its
  // letter for a moment; it survives a redraw and clears itself.
  const DAY_FLASH_MS = 1400;
  function flashDay(lid, day, on) {
    const old = st.dayFlash[lid];
    if (old) clearTimeout(old.timer);
    st.dayFlash[lid] = {
      day,
      on,
      timer: setTimeout(() => {
        delete st.dayFlash[lid];
        host
          .querySelectorAll(`[data-toggle-day^="${CSS.escape(lid)}:"]`)
          .forEach((b) => b.classList.remove("just-on", "just-off"));
      }, DAY_FLASH_MS),
    };
  }

  /* ------------------------------------------------------------ window editor */
  const T = (v) => {
    const m = /^(\d{1,2}):(\d{2})/.exec(v || "");
    return m ? Number(m[1]) * 60 + Number(m[2]) : NaN;
  };
  // What an end time is in the model: a daily push has none (it fires once and the frame is
  // held), so "Add end time" turns it into a start-end window: one dashboard shown again
  // through it, or several taken in turn (a rotation). Removing the end turns either back
  // into a push at its start. Those change the lineup's kind, which an unsaved edit cannot
  // preview, so they save at once.
  const canToggleEnd = (l) =>
    l.window.is_point || l.kind === "cycle" || (l.kind === "interval" && l.step_count === 1);
  async function saveEndChange(d, l, s, e, ui) {
    const edit = { id: l.id, start: R.hhmm(s) };
    if (e === null) edit.push = true;
    else edit.end = R.endHhmm(e);
    const pend = st.pending[d.id] && st.pending[d.id][l.id];
    if (pend) edit.days = pend.days.map((on, i) => (on ? i : -1)).filter((i) => i >= 0);
    ui.busy(true);
    try {
      const res = await API.saveEdits([edit]);
      generation++;
      const fresh = adoptFresh(res);
      Object.keys(st.pending).forEach((did) => {
        delete st.pending[did][l.id];
        if (!Object.keys(st.pending[did]).length) delete st.pending[did];
      });
      delete st.rowErr[l.id];
      const notes = ["Saved."];
      if (res && Array.isArray(res.warnings)) notes.push(...res.warnings);
      st.flash[d.id] = { msg: notes.join(" ") };
      say(
        e === null
          ? `${l.name} is now a single push at ${R.clock(s)}.`
          : `${l.name} now runs ${R.clockRange(s, e)}.`
      );
      if (!fresh) scheduleRefresh(0);
      render();
    } catch (err) {
      ui.busy(false);
      ui.error(err.message);
    }
  }
  function openWinEdit(btn) {
    const found = lineupOf(btn.dataset.winEdit, displayOf(btn));
    if (!found || !found.d) return;
    const d = found.d;
    const l = effLineup(d, found.l.id);
    const point = l.window.is_point;
    const toggle = canToggleEnd(l);
    const wrap = document.createElement("span");
    wrap.className = "lu-win-edit";
    const endVal = l.window.end === "24:00" ? "23:59" : l.window.end;
    const endHtml = (v) =>
      `<span class="lu-win-endwrap"><span>–</span><input type="time" step="900" value="${v}" aria-label="End"></span>`;
    wrap.innerHTML =
      `<input type="time" step="900" value="${l.window.start}" aria-label="Start">` +
      (point ? "" : endHtml(endVal)) +
      (toggle ? `<button type="button" class="lu-win-end" data-win-end></button>` : "") +
      `<button type="button" class="lu-ibtn sm" data-win-ok title="Apply (Enter)" aria-label="Apply">${R.ico("check")}</button><span class="lu-win-err" role="alert"></span>`;
    btn.replaceWith(wrap);
    wrap.querySelector("input").focus();
    const endBtn = wrap.querySelector("[data-win-end]");
    const err = wrap.querySelector(".lu-win-err");
    const startIn = wrap.querySelector("input");
    // The end field exists only while the editor says the lineup has an end, so a
    // push's editor is the one start field it always was.
    const endIn = () => wrap.querySelector(".lu-win-endwrap input");
    let ended = !point;
    // Without an end it offers one ("+ End time"); with one, a small x beside the end field
    // takes it off. Its name says what it does next (a toggle's name would stay put).
    const drawEndBtn = () => {
      if (!endBtn) return;
      const what = ended ? "Remove end time" : "Add end time";
      endBtn.classList.toggle("is-rm", ended);
      endBtn.innerHTML = ended ? R.ico("x") : `${R.ico("plus")}<span>End time</span>`;
      endBtn.setAttribute("aria-label", what);
      endBtn.title = what;
    };
    drawEndBtn();
    // The end first offered: the one the push remembers, else an hour on, and never
    // past the next lineup on the display when that leaves room.
    const firstEnd = (s) => {
      if (!Number.isFinite(s)) return "17:00";
      const hint = T(l.window.end_hint);
      let e = Number.isFinite(hint) && hint > s ? hint : s + 60;
      const { hi } = room(effective(d), l, s, s);
      if (hi - s >= SNAP) e = Math.min(e, hi);
      return e >= DAY_MIN ? "23:59" : R.hhmm(e);
    };
    if (endBtn)
      endBtn.addEventListener("click", () => {
        ended = !ended;
        err.textContent = "";
        drawEndBtn();
        if (ended) {
          startIn.insertAdjacentHTML("afterend", endHtml(firstEnd(T(startIn.value))));
          endIn().focus();
        } else {
          wrap.querySelector(".lu-win-endwrap").remove();
          startIn.focus();
        }
      });
    const apply = () => {
      const s = T(startIn.value);
      let e = ended ? T(endIn().value) : s;
      if (ended && endIn().value === "23:59") e = DAY_MIN;
      if (!Number.isFinite(s) || !Number.isFinite(e)) {
        err.textContent = "Enter a time";
        return;
      }
      if (ended && e === s) {
        err.textContent = "Start and end must differ";
        return;
      }
      if (ended && e < s) e += DAY_MIN;
      if (ended && e - s < SNAP) {
        err.textContent = `End must be at least ${SNAP} minutes after start`;
        return;
      }
      const c = clash(effective(d), l, s, e, l.days);
      if (c) {
        err.textContent = `Overlaps ${c.o.name}`;
        return;
      }
      if (ended === point && toggle) {
        // The end was added to a push, or taken off a window.
        saveEndChange(d, l, s, ended ? e : null, {
          busy: (on) => wrap.querySelectorAll("input, button").forEach((x) => (x.disabled = on)),
          error: (m) => {
            err.textContent = m;
          },
        });
        return;
      }
      commit(d, l.id, s, e, true);
    };
    wrap.addEventListener("keydown", (e) => {
      if (e.key === "Enter" && !e.target.closest("[data-win-end]")) {
        e.preventDefault();
        apply();
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        render();
      }
    });
    wrap.querySelector("[data-win-ok]").addEventListener("click", apply);
  }

  /* ------------------------------------------------------------ name editor */
  const NAME_MAX = 80;
  // Swap in the server's fresh copy of the displays an edit touched (the page's own edits
  // are drawn over them by render). Returns how many it replaced.
  function adoptFresh(res) {
    const fresh = res && Array.isArray(res.displays) ? res.displays : [];
    vm.displays = vm.displays.map((x) => {
      const updated = fresh.find((f) => f.id === x.id);
      if (!updated) return x;
      const copy = JSON.parse(JSON.stringify(updated));
      copy.lineups.forEach((l) => {
        delete l.pending;
        delete l.pending_days;
      });
      return copy;
    });
    return fresh.length;
  }
  // The renamed lineup, drawn at once everywhere its name shows (rows, day bar, timeline):
  // the server's fresh copy of the touched displays when it sent one, else the name patched
  // in, and a refresh to pick up the rest.
  function applyRenamed(id, name, res) {
    const n = adoptFresh(res);
    if (!n) {
      vm.displays.forEach((x) =>
        x.lineups.forEach((l) => {
          if (l.id === id) l.name = name;
        })
      );
    }
    (vm.unassigned || []).forEach((l) => {
      if (l.id === id) l.name = name;
    });
    delete st.rowErr[id];
    scheduleRefresh(n ? 800 : 0);
  }
  function openNameEdit(btn) {
    const found = lineupOf(btn.dataset.nameEdit, displayOf(btn));
    if (!found) return;
    const l = found.l;
    const old = l.name;
    const wrap = document.createElement("span");
    wrap.className = "lu-name-edit";
    wrap.innerHTML =
      `<input type="text" maxlength="${NAME_MAX}" autocomplete="off" spellcheck="false" aria-label="Name of this lineup. Enter saves, Escape cancels">` +
      '<span class="lu-name-err" role="alert"></span>';
    const input = wrap.querySelector("input");
    const err = wrap.querySelector(".lu-name-err");
    err.id = `lu-name-err-${l.id}`;
    input.setAttribute("aria-describedby", err.id);
    const showErr = (m) => {
      err.textContent = m;
      if (m) input.setAttribute("aria-invalid", "true");
      else input.removeAttribute("aria-invalid");
    };
    input.value = old;
    btn.replaceWith(wrap);
    input.focus();
    input.select();
    let finished = false;
    const focusName = () => {
      const b = host.querySelector(`[data-name-edit="${CSS.escape(l.id)}"]`);
      if (b) b.focus({ preventScroll: true });
    };
    const stop = (refocus) => {
      finished = true;
      render();
      if (refocus) focusName();
    };
    const submit = async (fromBlur) => {
      if (finished) return;
      const name = input.value.replace(/\s+/g, " ").trim();
      if (!name) {
        if (fromBlur) {
          stop();
          say(`Name not changed: a lineup needs a name.`);
        } else {
          showErr("Enter a name");
        }
        return;
      }
      if (name === old) {
        stop(!fromBlur);
        return;
      }
      finished = true;
      input.disabled = true;
      try {
        const res = await API.setName(l, name);
        applyRenamed(l.id, name, res);
        generation++;
        say(`Renamed ${old} to ${name}.`);
        render();
        if (!fromBlur) focusName();
      } catch (e) {
        if (fromBlur) {
          st.rowErr[l.id] = `Not renamed: ${e.message}`;
          render();
        } else {
          finished = false;
          input.disabled = false;
          showErr(e.message);
          input.focus();
        }
        say(`Not renamed: ${e.message}`);
      }
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        submit(false);
      } else if (e.key === "Escape") {
        e.preventDefault();
        e.stopPropagation();
        stop(true);
        say("Name not changed.");
      }
    });
    input.addEventListener("input", () => showErr(""));
    input.addEventListener("blur", () => submit(true));
  }

  /* ------------------------------------------------------------ step order */
  // A lineup's dashboards drag left and right to reorder (HTML5 drag and drop, as the deck
  // editor's rail does), or move with Alt+Left / Alt+Right on any control in the step. The
  // drop saves at once; the server's copy of the lineup then redraws the n/N labels, the
  // NOW and NEXT markers and the timeline. A drag ends without a click, so it neither
  // zooms the picture nor folds the row.
  let sdrag = null; // {lid, did, ol, scroll, li, from, to}
  let moving = false;
  const stepsOf = (ol) => [...ol.children].filter((x) => x.matches(".lu-step"));
  const rowKey = (row) => ({ lid: row.dataset.lineup, did: row.dataset.display || undefined });
  function markSteps() {
    host.querySelectorAll(".lu-strip").forEach((ol) => {
      const row = ol.closest(".lu-row");
      const steps = stepsOf(ol);
      const { lid, did } = row ? rowKey(row) : {};
      const found = row ? lineupOf(lid, did) : null;
      const sortable = !!found && steps.length > 1 && steps.length === found.l.steps.length;
      ol.classList.toggle("is-sortable", sortable);
      steps.forEach((li) => {
        // The shortcut is said where focus lands: the step's own buttons.
        const keyed = [li, ...li.querySelectorAll("[data-zoom], .lu-push-ov")];
        if (sortable) {
          li.draggable = true;
          keyed.forEach((x) => x.setAttribute("aria-keyshortcuts", "Alt+ArrowLeft Alt+ArrowRight"));
          const cap = li.querySelector("figcaption");
          if (cap) cap.title = "Drag to reorder, or Alt+Left and Alt+Right";
        } else {
          li.removeAttribute("draggable");
          keyed.forEach((x) => x.removeAttribute("aria-keyshortcuts"));
        }
      });
    });
  }
  function clearDrop() {
    host
      .querySelectorAll(".lu-step.drop-before, .lu-step.drop-after")
      .forEach((x) => x.classList.remove("drop-before", "drop-after"));
  }
  function endStepDrag() {
    if (sdrag) {
      sdrag.li.classList.remove("is-dragging");
      sdrag.ol.classList.remove("is-reordering");
    }
    clearDrop();
    sdrag = null;
  }
  // Where a step moved to ends up, drawn once the server has answered.
  async function moveStep(lid, did, from, to, keyboard) {
    const found = lineupOf(lid, did);
    if (!found || moving || from === to) return;
    const l = found.l;
    const n = l.steps.length;
    if (!(to >= 0 && to < n)) return;
    const name = l.steps[from].name;
    const ids = l.steps.map((s) => s.dashboard_id);
    const rowSel = `.lu-row[data-lineup="${CSS.escape(lid)}"]${did ? `[data-display="${CSS.escape(did)}"]` : ""}`;
    const focusSel = keyboard
      ? (document.activeElement &&
          document.activeElement.matches("[data-zoom]") &&
          "[data-zoom]") ||
        ".lu-push-ov, .lu-zoom, button"
      : "";
    moving = true;
    // The step sits in its new place at once; the redraw below makes it exact.
    const row = host.querySelector(rowSel);
    const ol = row && row.querySelector(".lu-strip");
    if (ol) {
      const steps = stepsOf(ol);
      const li = steps[from];
      const rest = steps.filter((x) => x !== li);
      if (li) ol.insertBefore(li, rest[to] || null);
      row.setAttribute("aria-busy", "true");
    }
    delete st.rowErr[lid];
    try {
      const res = await API.moveStep(l, from, to, ids);
      generation++;
      const fresh = adoptFresh(res);
      if (!fresh) {
        // Without the server's copy, order our own and ask for the rest.
        vm.displays.forEach((x) =>
          x.lineups.forEach((v) => {
            if (v.id === lid) v.steps.splice(to, 0, v.steps.splice(from, 1)[0]);
          })
        );
        scheduleRefresh(0);
      }
      moving = false;
      render();
      say(`Moved ${name} to position ${to + 1} of ${n}.`);
      const moved = host.querySelector(`${rowSel} .lu-step[data-step="${to}"]`);
      if (moved) {
        moved.classList.add("just-moved");
        setTimeout(() => moved.classList.remove("just-moved"), 1000);
        moved.scrollIntoView({ block: "nearest", inline: "nearest" });
        if (focusSel) {
          const f = moved.querySelector(focusSel);
          if (f) f.focus({ preventScroll: true });
        }
      }
    } catch (err) {
      moving = false;
      st.rowErr[lid] = `Not reordered: ${err.message}`;
      say(`Not reordered: ${err.message}`);
      render();
      // Back where it was, and so is the keyboard.
      const back = focusSel && host.querySelector(`${rowSel} .lu-step[data-step="${from}"]`);
      const f = back && back.querySelector(focusSel);
      if (f) f.focus({ preventScroll: true });
      if (err.status === 409) scheduleRefresh(0);
    }
  }

  host.addEventListener("dragstart", (e) => {
    const li = e.target.closest && e.target.closest(".lu-step[draggable='true']");
    if (!li || moving) return;
    const ol = li.parentElement;
    const row = ol.closest(".lu-row");
    if (!row || !ol.classList.contains("is-sortable")) return;
    closePeek();
    hideTip();
    const { lid, did } = rowKey(row);
    sdrag = {
      lid,
      did,
      ol,
      scroll: ol.closest(".lu-strip-scroll"),
      li,
      from: stepsOf(ol).indexOf(li),
      to: null,
    };
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", li.querySelector(".lu-step-name")?.textContent || "");
    // The row stays as it is while a gesture is in flight (see busy()).
    li.classList.add("is-dragging");
    ol.classList.add("is-reordering");
  });
  host.addEventListener("dragover", (e) => {
    if (!sdrag) return;
    const sc = e.target.closest && e.target.closest(".lu-strip-scroll");
    if (sc !== sdrag.scroll) {
      sdrag.to = null;
      clearDrop();
      return;
    }
    e.preventDefault();
    e.dataTransfer.dropEffect = "move";
    const steps = stepsOf(sdrag.ol);
    let slot = steps.length;
    for (let i = 0; i < steps.length; i++) {
      const r = steps[i].getBoundingClientRect();
      if (e.clientX < r.left + r.width / 2) {
        slot = i;
        break;
      }
    }
    // Dropping before the step itself or right after it leaves it where it is.
    const to = slot > sdrag.from ? slot - 1 : slot;
    clearDrop();
    sdrag.to = to === sdrag.from ? null : to;
    if (sdrag.to !== null) {
      if (slot < steps.length) steps[slot].classList.add("drop-before");
      else steps[steps.length - 1].classList.add("drop-after");
    }
    // Near either edge the strip scrolls so a far slot can be reached.
    const sr = sc.getBoundingClientRect();
    if (e.clientX < sr.left + 56) sc.scrollLeft -= 18;
    else if (e.clientX > sr.right - 56) sc.scrollLeft += 18;
  });
  host.addEventListener("drop", (e) => {
    if (!sdrag) return;
    e.preventDefault();
    const { lid, did, from, to } = sdrag;
    endStepDrag();
    if (to !== null) moveStep(lid, did, from, to, false);
  });
  host.addEventListener("dragend", endStepDrag);
  host.addEventListener("keydown", (e) => {
    if (!e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.key !== "ArrowLeft" && e.key !== "ArrowRight") return;
    const li = e.target.closest && e.target.closest(".lu-step[draggable='true']");
    if (!li) return;
    const ol = li.parentElement;
    const row = ol.closest(".lu-row");
    if (!row || !ol.classList.contains("is-sortable")) return;
    e.preventDefault();
    const steps = stepsOf(ol);
    const from = steps.indexOf(li);
    const to = Math.max(0, Math.min(steps.length - 1, from + (e.key === "ArrowLeft" ? -1 : 1)));
    const { lid, did } = rowKey(row);
    if (to === from) {
      say(to === 0 ? "Already the first dashboard." : "Already the last dashboard.");
      return;
    }
    moveStep(lid, did, from, to, true);
  });

  /* ------------------------------------------------------------ bar drag */
  // Phones and narrow cards get a read-only bar (as in the mockup); edits go
  // through the time inputs and day tiles. Tablets drag with any pointer.
  const phoneMQ = window.matchMedia(
    "(pointer: coarse) and (max-width: 600px), (pointer: coarse) and (max-height: 500px)"
  );
  const barReadOnly = () => phoneMQ.matches || host.clientWidth <= 602;
  const edit = R.barEdit({
    host,
    readOnly: barReadOnly,
    find: (blk) => {
      const d = displayById(blk.dataset.display);
      const ed = d && effective(d);
      const l = ed && ed.lineups.find((x) => x.id === blk.dataset.lineup);
      return l && l.window ? { d, ed, l } : null;
    },
    commit: (ctx, s, e) => commit(ctx.d, ctx.l.id, s, e),
  });
  document.addEventListener(
    "keydown",
    (e) => {
      const gridBlk = e.target.closest && e.target.closest(".lu .lu-tlg-trk .lu-blk[tabindex]");
      if (gridBlk && (e.key === "Enter" || e.key === " ")) {
        e.preventDefault();
        const row = gridBlk.closest(".lu-tlg-row");
        toggleWeekRow(row.dataset.display, Number(row.dataset.day));
        return;
      }
      const blk = e.target.closest && e.target.closest(".lu .lu-blk[data-edit]");
      if (!blk) return;
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openRow(blk.dataset.lineup, blk.dataset.display);
      }
    },
    true
  );

  /* ------------------------------------------------------------ open a row */
  function openRow(id, did) {
    const found = lineupOf(id, did);
    if (!found) return;
    st.view = "cards";
    foldChoice[id] = false;
    saveFolds();
    if (found.d) setCollapsed(found.d.id, false);
    saveCollapsed();
    render();
    requestAnimationFrame(() => {
      const r = host.querySelector(
        `.lu-row[data-lineup="${CSS.escape(id)}"][data-display="${CSS.escape(found.d?.id || "")}"]`
      );
      if (!r) return;
      r.scrollIntoView({ block: "center", behavior: reduceMotion() ? "auto" : "smooth" });
      r.querySelector(".lu-fold").focus({ preventScroll: true });
    });
  }

  /* ------------------------------------------------------------ clicks */
  // A row's header stays put while its dashboards slide open or shut.
  function toggleRow(btn) {
    const id = btn.dataset.fold;
    const row = btn.closest(".lu-row");
    const head = row.querySelector(".lu-row-head");
    const body = row.querySelector(".lu-row-body");
    const fold = !row.classList.contains("is-folded");
    foldChoice[id] = fold;
    saveFolds();
    btn.setAttribute("aria-expanded", String(!fold));
    if (fold) {
      // Shown until it has slid shut; room under the page so nothing scrolls up meanwhile.
      // A folded header can be a different height: settle that first.
      keepStill(head, () => row.classList.add("is-folded", "is-closing"));
      slide(body, false, () => keepStill(head, () => row.classList.remove("is-closing")));
    } else {
      keepStill(head, () => row.classList.remove("is-folded", "is-closing"));
      slide(body, true, trimHold);
      const sc = row.querySelector(".lu-strip-scroll");
      if (sc) {
        scrollToNow(sc);
        stripFades(sc);
      }
    }
    syncFoldAll();
  }

  host.addEventListener("submit", (e) => {
    const form = e.target;
    if (form.matches(".lu-push-form")) {
      e.preventDefault();
      const b = form.querySelector("[data-push]");
      if (b) pushNow(b);
      return;
    }
    const q = form.getAttribute("data-confirm");
    if (q && !window.confirm(q)) e.preventDefault();
  });

  document.addEventListener("click", (e) => {
    if (!root.contains(e.target)) {
      closePeek();
      closeDayPop();
      return;
    }
    if (e.target.closest(".lu-lb")) return; // the lightbox handles its own clicks
    // The zoom icon, or the thumbnail itself (anywhere but Push now, the arrows and x N).
    const zb = e.target.closest(".lu-zoom");
    if (zb) {
      openZoom(zb);
      return;
    }
    const opener = e.target.closest("[data-ds-open]");
    const step = e.target.closest(".lu-step[data-step]");
    if ((opener || (step && !e.target.closest("button, a"))) && !travelled(e)) {
      const row = (opener || step).closest(".lu-row");
      if (row) {
        showSidebar(row.dataset.display, row.dataset.lineup, Number(step.dataset.step));
        return;
      }
    }
    const hit = e.target.closest(".lu-now-thumb .lu-thumb");
    if (hit && !e.target.closest("button, a") && !travelled(e)) {
      const z = hit.querySelector(".lu-zoom");
      if (z) {
        openZoom(z);
        return;
      }
    }
    const ib = e.target.closest(".lu-it");
    if (ib) {
      const [lid, i, dir] = ib.dataset.item.split(":");
      stepItem(displayOf(ib), lid, i, Number(dir));
      return;
    }
    const t = e.target.closest("button, a, summary");
    if (!e.target.closest(".lu-peek, [data-peek]")) closePeek();
    if (!e.target.closest(".lu-dpick")) closeDayPop();
    root.querySelectorAll("details.lu-more[open]").forEach((m) => {
      if (!m.contains(e.target)) m.open = false;
    });
    if (!e.target.closest(".lu-tile"))
      root.querySelectorAll(".lu-tile.reveal").forEach((x) => x.classList.remove("reveal"));

    // Timeline: a day's label, a block, or anywhere in its row opens or
    // folds the whole row; never at the end of a drag or a press that
    // travelled (a slipped click on Firefox).
    const wr = e.target.closest(".lu-tlg-row");
    if (wr && !e.target.closest(".lu-wb-more")) {
      if (!edit.justDragged() && !travelled(e))
        toggleWeekRow(wr.dataset.display, Number(wr.dataset.day));
      return;
    }
    // A block on the day bar opens its lineup.
    const blk = e.target.closest(".lu-blk:not(.hold)");
    if (blk && !edit.justDragged()) {
      openRow(blk.dataset.lineup, blk.dataset.display);
      return;
    }

    if (!t) {
      // The whole row header / display header folds, except its own
      // controls. Ignore text selections and the end of a drag.
      if (edit.justDragged() || String(window.getSelection ? window.getSelection() : "") !== "")
        return;
      if (
        e.target.closest(
          "input, select, textarea, label, .lu-win-edit, .lu-name-edit, .lu-days, .lu-more, .lu-peek, .lu-today, .lu-row-actions"
        )
      )
        return;
      const rh = e.target.closest(".lu-row-head");
      const dh = e.target.closest(".lu-ds-hdr");
      const btn = rh
        ? rh.querySelector("[data-fold]")
        : dh
          ? dh.querySelector("[data-collapse]")
          : null;
      if (btn) btn.click();
      return;
    }
    const ds = t.dataset;
    if (ds.bind) {
      bindStep(t);
      return;
    }
    if (ds.fit) {
      fitLineup(t);
      return;
    }
    if (ds.view) {
      st.view = ds.view === "timeline" ? "timeline" : "cards";
      store.set(VIEW_KEY, st.view);
      render();
    } else if (ds.scope && t.matches("[data-scope]")) {
      st.scope = ds.scope === "today" ? "today" : "all";
      store.set(SCOPE_KEY, st.scope);
      const fromEmpty = !!t.closest(".lu-scope-empty");
      render();
      say(
        st.scope === "today"
          ? "Showing only the lineups that run on the day shown."
          : "Showing all lineups."
      );
      if (fromEmpty) {
        const b = root.querySelector('[data-lu-scope-seg] [data-scope="all"]');
        if (b) b.focus({ preventScroll: true });
      }
    } else if (ds.tlAll !== undefined && t.matches("[data-tl-all]")) {
      const open = ds.mode !== "fold";
      for (let i = 0; i < 7; i++) toggleWeekRow(ds.tlAll, i, open, true);
      saveTl();
      syncTlAll(ds.tlAll);
    } else if (ds.fold) {
      toggleRow(t);
    } else if (t.matches("[data-fold-all]")) {
      const fold = ds.mode === "fold";
      pinned = t;
      vm.displays.forEach((d) => {
        setCollapsed(d.id, fold);
        d.lineups.forEach((l) => {
          foldChoice[l.id] = fold;
        });
      });
      (vm.unassigned || []).forEach((l) => {
        foldChoice[l.id] = fold;
      });
      saveFolds();
      saveCollapsed();
      render();
    } else if (
      (ds.collapse !== undefined && t.matches("[data-collapse]")) ||
      (ds.showDisplay !== undefined && t.matches("[data-show-display]"))
    ) {
      const id = ds.collapse !== undefined ? ds.collapse : ds.showDisplay;
      const shut = !isCollapsed(id);
      setCollapsed(id, shut);
      saveCollapsed();
      const q = `.lu-ds[data-display="${CSS.escape(id)}"]`;
      const sec = host.querySelector(q);
      const bodyOf = (x) => x && x.querySelector(":scope > .lu-ds-card > .lu-ds-body");
      // The header stays put: closing slides the lineups shut, then redraws;
      // opening redraws, then slides them open.
      const done = () => {
        pinned = sec && sec.querySelector(".lu-ds-hdr");
        render();
        if (!shut) slide(bodyOf(host.querySelector(q)), true, trimHold);
        const b = host.querySelector(`[data-collapse="${CSS.escape(id)}"]`);
        if (b) b.focus({ preventScroll: true });
      };
      const body = bodyOf(sec);
      if (shut && body && !body.hidden) {
        // Shut at once for anyone asking (class, chevrons); the redraw follows the slide.
        keepStill(sec.querySelector(".lu-ds-hdr"), () => {
          sec.classList.add("is-collapsed");
          sec
            .querySelectorAll("[data-collapse], [data-show-display]")
            .forEach((b) => b.setAttribute("aria-expanded", "false"));
        });
        // The cards may be redrawn before the slide ends (a second press that
        // opens it again, Fold all, the auto-refresh): that drew this display as
        // it now is, and a late redraw here would cut that slide short and take
        // the focus back.
        slide(body, false, () => sec.isConnected && done());
      } else done();
    } else if (ds.dpClose !== undefined && t.matches("[data-dp-close]")) {
      const b = root.querySelector('.lu-dp-btn[aria-expanded="true"]');
      closeDayPop();
      if (b) b.focus();
    } else if (ds.dpick) {
      openDayPop(t);
    } else if (
      ds.day !== undefined &&
      ds.display !== undefined &&
      t.matches("[data-day][data-display]")
    ) {
      const did = ds.display;
      const fromPick = !!t.closest(".lu-dpick");
      st.day[did] = Number(ds.day);
      // In the Timeline the picked day opens in the week grid.
      if (st.view === "timeline")
        (st.tlOpen[did] = st.tlOpen[did] || new Set()).add(Number(ds.day));
      render();
      if (fromPick) {
        const g = host.querySelector(`.lu-ds[data-display="${CSS.escape(did)}"] .lu-dp-btn`);
        if (g) g.focus({ preventScroll: true });
      }
    } else if (ds.push && t.matches(".lu-push-mini")) {
      pushNow(t);
    } else if (ds.toggleDay) {
      toggleDay(t);
    } else if (ds.winEdit) {
      openWinEdit(t);
    } else if (ds.nameEdit) {
      openNameEdit(t);
    } else if (ds.undo !== undefined && t.matches("[data-undo]")) {
      const ids = Object.keys(st.pending[ds.undo] || {});
      Object.keys(st.pending).forEach((did) => {
        ids.forEach((id) => delete st.pending[did][id]);
        if (!Object.keys(st.pending[did]).length) delete st.pending[did];
      });
      st.flash[ds.undo] = { msg: "Changes undone." };
      render();
    } else if (ds.save !== undefined && t.matches("[data-save]")) {
      save(ds.save, t);
    } else if (ds.peek) {
      openPeek(t);
    } else if (ds.peekClose !== undefined) {
      const b = root.querySelector('[data-peek][aria-expanded="true"]');
      closePeek();
      if (b) b.focus();
    }
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    const openRowEl =
      document.activeElement &&
      document.activeElement.closest &&
      document.activeElement.closest(".lu-tlg-row.is-open");
    if (openRowEl && !edit.active()) {
      toggleWeekRow(openRowEl.dataset.display, Number(openRowEl.dataset.day), false);
      const lab = openRowEl.querySelector(".lu-tlg-lab");
      if (lab) lab.focus();
    }
    if (root.querySelector(".lu-dp-pop")) {
      const b = root.querySelector('.lu-dp-btn[aria-expanded="true"]');
      closeDayPop();
      if (b) b.focus();
    }
    if (root.querySelector(".lu-peek")) {
      const b = root.querySelector('[data-peek][aria-expanded="true"]');
      closePeek();
      if (b) b.focus();
    }
    root.querySelectorAll("details.lu-more[open]").forEach((m) => {
      m.open = false;
      m.querySelector("summary").focus();
    });
  });

  /* Hover links a lineup across its bar block, week grid and row. */
  let linked = [];
  host.addEventListener("mouseover", (e) => {
    const h = e.target.closest("[data-lineup][data-display]");
    linked.forEach((el) => el.classList.remove("is-linked"));
    linked = [];
    if (!h) return;
    linked = [
      ...host.querySelectorAll(
        `[data-display="${CSS.escape(h.dataset.display)}"][data-lineup="${CSS.escape(h.dataset.lineup)}"]`
      ),
    ].filter((el) => el.matches(".lu-row, .lu-blk:not(.hold), .lu-wb:not(.hold)"));
    linked.forEach((el) => el.classList.add("is-linked"));
  });

  /* ------------------------------------------------------------ toolbar */
  const tb = root.querySelector("[data-lu-toolbar]");
  if (tb) {
    tb.hidden = false;
    const q = tb.querySelector("[data-lu-q]");
    if (q)
      q.addEventListener("input", () => {
        st.q = q.value.trim();
        render();
      });
    const keys = { display: "fDisplay", kind: "fKind", state: "fState", sort: "sort" };
    const ftog = tb.querySelector("[data-lu-filters]");
    const fcount = tb.querySelector("[data-lu-fcount]");
    // How many selects differ from their default, shown on the phone's Filters button.
    const syncFilterCount = () => {
      if (!fcount) return;
      const n = [st.fDisplay, st.fKind, st.fState].filter(Boolean).length + (st.sort !== "next");
      fcount.textContent = String(n);
      fcount.hidden = !n;
      ftog.setAttribute("aria-label", n ? `Filters, ${n} on` : "Filters");
    };
    if (ftog)
      ftog.addEventListener("click", () => {
        const open = ftog.getAttribute("aria-expanded") !== "true";
        ftog.setAttribute("aria-expanded", String(open));
        tb.classList.toggle("filters-open", open);
      });
    tb.querySelectorAll("[data-lu-filter]").forEach((sel) => {
      sel.addEventListener("change", () => {
        st[keys[sel.dataset.luFilter]] = sel.value;
        syncFilterCount();
        render();
      });
    });
  }

  /* ------------------------------------------------------------ save */
  async function save(did, btn) {
    const d = displayById(did);
    const pend = st.pending[did];
    if (!d || !pend || Object.values(st.saving).some(Boolean)) return;
    const sent = JSON.parse(JSON.stringify(pend));
    generation++;
    const edits = Object.entries(sent).map(([id, p]) => {
      const l = d.lineups.find((x) => x.id === id);
      return {
        id,
        start: R.hhmm(p.start_min),
        end: l && l.window && l.window.is_point ? null : R.endHhmm(p.end_min),
        days: p.days.map((on, i) => (on ? i : -1)).filter((i) => i >= 0),
      };
    });
    st.saving[did] = true;
    btn.setAttribute("aria-busy", "true");
    btn.textContent = "Saving…";
    try {
      const res = await API.saveEdits(edits);
      // The saved state, drawn now: the server's fresh copy of the touched
      // displays when it sent one, else our own preview of the edits.
      const fresh = res && Array.isArray(res.displays) ? res.displays : [];
      vm.displays = vm.displays.map((x) => {
        const updated = fresh.find((f) => f.id === x.id);
        const preview = JSON.parse(
          JSON.stringify(updated || R.withPending(x, sent, vm.now.weekday, vm.now.minute))
        );
        preview.lineups.forEach((l) => {
          delete l.pending;
          delete l.pending_days;
        });
        preview.week.forEach((w) => w.segments.forEach((sg) => delete sg.pending));
        return preview;
      });
      // Keep edits made while the request was in flight, including edits on
      // another display copy of a shared lineup.
      Object.keys(st.pending).forEach((key) => {
        Object.keys(sent).forEach((id) => {
          if (JSON.stringify(st.pending[key][id]) === JSON.stringify(sent[id]))
            delete st.pending[key][id];
        });
        if (!Object.keys(st.pending[key]).length) delete st.pending[key];
      });
      Object.keys(st.rowErr).forEach((id) => pend[id] && delete st.rowErr[id]);
      const notes = [edits.length > 1 ? `${edits.length} changes saved.` : "Saved."];
      if (res && Array.isArray(res.warnings)) notes.push(...res.warnings);
      if (res && res.warning) notes.push(res.warning);
      st.flash[did] = { msg: notes.join(" "), err: !!(res && res.warning) };
      say(`Saved ${edits.length} change${edits.length > 1 ? "s" : ""} to ${d.name}.`);
      if (!fresh.length) scheduleRefresh(300);
    } catch (err) {
      const id = err.data && err.data.id;
      if (id) st.rowErr[id] = err.message;
      st.flash[did] = { msg: `Not saved: ${err.message}`, err: true };
      say(`Not saved: ${err.message}`);
    } finally {
      st.saving[did] = false;
      render();
    }
  }

  /* ------------------------------------------------------------ refresh */
  // Re-read the view-model when the scheduler fires something (SSE, debounced)
  // and on a slow poll. Folds, scroll, the day shown and unsaved edits are
  // ours, not the server's, so they survive the redraw. Skipped while the
  // user is mid-gesture so nothing closes under the pointer.
  let generation = 0;
  let refreshDirty = false;
  let refreshing = false;
  let refreshT = null;
  const busy = () => {
    const wizard = document.getElementById("timed-wizard");
    return (
      document.hidden ||
      edit.active() ||
      !!sdrag ||
      moving ||
      sidebarPending > 0 ||
      (wizard && wizard.open) ||
      // A tile's "Queued · picks up ~3:48 PM" note is read before a redraw drops it.
      !!root.querySelector(
        ".lu-peek, .lu-dp-pop, details.lu-more[open], .lu-win-edit, .lu-name-edit, .lu-tile.push-queued"
      ) ||
      Object.values(st.saving).some(Boolean)
    );
  };
  async function refresh() {
    if (document.hidden) {
      // Nothing to show; the visibilitychange listener refreshes on return.
      refreshDirty = true;
      return;
    }
    if (refreshing || busy()) {
      refreshDirty = true;
      scheduleRefresh(250);
      return;
    }
    refreshDirty = false;
    const started = generation;
    refreshing = true;
    try {
      const next = await API.view(params.has("day") ? params.get("day") : undefined);
      if (started !== generation || busy()) {
        refreshDirty = true;
      } else if (next && Array.isArray(next.displays)) {
        vm = next;
        pinned = viewAnchor(); // the first header in view stays where it is
        R.setTimeCycle(vm.time_cycle);
        // Drop edits for lineups that no longer exist.
        Object.keys(st.pending).forEach((did) => {
          const d = displayById(did);
          if (!d) delete st.pending[did];
          else
            Object.keys(st.pending[did]).forEach(
              (id) => d.lineups.some((l) => l.id === id) || delete st.pending[did][id]
            );
        });
        render();
      }
    } catch {
      /* offline or the endpoint is missing: keep what is drawn */
    } finally {
      refreshing = false;
      if (refreshDirty) scheduleRefresh(250);
    }
  }
  function scheduleRefresh(ms) {
    clearTimeout(refreshT);
    refreshT = setTimeout(refresh, ms);
  }
  setInterval(refresh, 60000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) scheduleRefresh(0);
  });
  const eventsUrl = root.getAttribute("data-events-url");
  if (eventsUrl && typeof EventSource === "function") {
    try {
      const es = new EventSource(eventsUrl);
      es.addEventListener("log", () => scheduleRefresh(1500));
    } catch {
      /* no live events; the poll still runs */
    }
  }

  // Cold dashboards have no img at all. An evicted artifact may disappear
  // between view generation and loading; keep the same cheap initial then.
  root.addEventListener(
    "error",
    (e) => {
      const img = e.target;
      if (!(img instanceof HTMLImageElement) || !img.closest(".lu-thumb")) return;
      const placeholder = document.createElement("span");
      placeholder.className = "lu-thumb-ph";
      placeholder.setAttribute("aria-hidden", "true");
      placeholder.textContent = (img.parentElement.title || "?").slice(0, 1);
      img.replaceWith(placeholder);
      followColdThumbs();
    },
    true
  );

  /* ------------------------------------------------------------ keyboard */
  // While the on-screen keyboard is up, the sticky Save bar steps back into
  // the card so it never sits over the field being typed in.
  const vv = window.visualViewport;
  if (vv) {
    const onVV = () =>
      root.classList.toggle(
        "kb-open",
        document.activeElement?.matches("input, textarea, [contenteditable=true]") &&
          window.innerHeight - vv.height > 150
      );
    root.addEventListener("focusin", onVV);
    root.addEventListener("focusout", () => requestAnimationFrame(onVV));
    vv.addEventListener("resize", onVV);
  }
  root.addEventListener("focusin", (e) => {
    if (e.target.matches && e.target.matches(".lu-win-edit input") && phoneMQ.matches) {
      setTimeout(() => e.target.scrollIntoView({ block: "center", behavior: "auto" }), 250);
    }
  });

  /* ------------------------------------------------------------ start */
  window.addEventListener("error", (e) => {
    if (!e.filename || !/lineups(_render|_api)?\.js/.test(e.filename)) return;
    if (host.querySelector(".lu-render-error")) return;
    host.insertAdjacentHTML(
      "afterbegin",
      '<div class="lu-render-error" role="alert"><b>Something on this page failed.</b> <span></span></div>'
    );
    host.querySelector(".lu-render-error span").textContent =
      `${e.message || "Script error"} Reload to try again.`;
  });
  applyAccent();
  new MutationObserver(() => applyAccent()).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme", "data-ui", "data-server-colour"],
  });
  render();
  // Crossing the phone width swaps which remembered set applies.
  if (narrowMQ.addEventListener) narrowMQ.addEventListener("change", () => !busy() && render());
  if ("ResizeObserver" in window) {
    new ResizeObserver(() =>
      requestAnimationFrame(() => {
        if (barReadOnly() !== lastRO && !edit.active() && !busy()) render();
        else fit();
      })
    ).observe(host);
  }
  if (document.fonts && document.fonts.ready)
    document.fonts.ready.then(() => requestAnimationFrame(fit));
  root.classList.add("is-enhanced");
  if (newId) {
    const id = newId;
    foldChoice[id] = false;
    saveFolds();
    const r = document.getElementById("lu-row-" + id);
    if (r) {
      const found = lineupOf(id);
      if (found && found.d && isCollapsed(found.d.id)) {
        setCollapsed(found.d.id, false);
        render();
      }
      requestAnimationFrame(() => {
        const row = document.getElementById("lu-row-" + id);
        if (row)
          row.scrollIntoView({ block: "center", behavior: reduceMotion() ? "auto" : "smooth" });
      });
    }
    setTimeout(() => {
      newId = null;
    }, 3000);
  }
  window.TesseraeLineups = {
    refresh,
    render,
    state: st,
    get vm() {
      return vm;
    },
  };
})();
