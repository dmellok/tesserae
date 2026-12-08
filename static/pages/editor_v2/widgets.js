// Dashboard editor v2: step 3, the overview of cells, and the cell settings
// forms the side panel shows (direct.js owns the panel). A row selects its
// cell; an empty row's "Add widget" opens the catalog (catalog.js). Every
// settings form autosaves through update_cell. Drag a row onto another to
// swap the two widgets.
(function () {
  "use strict";
  const EV2 = window.EV2;
  if (!EV2) return;
  const root = EV2.root;
  const list = root.querySelector("[data-ev2-cells]");
  const forms = root.querySelector("[data-ev2-insp-forms]");
  if (!list || !forms) return;

  const rows = () => [...list.querySelectorAll(".ev2-cl[data-cell-id]")];
  const rowFor = (id) => list.querySelector(`.ev2-cl[data-cell-id="${CSS.escape(id)}"]`);
  const panelFor = (id) => forms.querySelector(`[data-ev2-cp="${CSS.escape(id)}"]`);
  const formFor = (id) => panelFor(id)?.querySelector("[data-ev2-cell-form]") || null;
  const selected = () => (EV2.direct ? EV2.direct.selected() : null);

  // Wire the controls of freshly rendered settings (components.js widgets,
  // the summaries, status lines).
  function adopt(scope) {
    const components = window.tesseraeComponents;
    if (components) {
      [
        "attachSliders",
        "attachPresetNumbers",
        "attachLocationSearch",
        "attachMultiSelect",
        "attachShowIf",
      ].forEach((name) => components[name] && components[name](scope));
    }
    scope.querySelectorAll("[data-ev2-cell-form]").forEach(refreshSums);
    EV2.cellStatus?.adopt(scope);
  }

  // Fetch the cell's row and settings again (after its widget changed).
  function refreshRow(id) {
    // Wait for the saved form to be read back, so the side panel names the
    // new widget, then fetch the row and the settings.
    return EV2.direct
      ? EV2.direct.settle().then(() => EV2.direct.refresh([id]))
      : Promise.resolve();
  }

  // ------------------------------------------------------------ the rows
  function markRows() {
    const id = selected();
    rows().forEach((li) => {
      const on = li.dataset.cellId === id;
      li.classList.toggle("open", on);
      li.querySelector("[data-ev2-row]")?.setAttribute("aria-pressed", on ? "true" : "false");
    });
  }

  function openRow(id, opts) {
    if (EV2.direct) EV2.direct.select(id, opts);
  }
  function closeAll() {
    if (EV2.direct) EV2.direct.deselect({ silent: true });
  }

  // The preview outlines the cell of the row under the pointer or the
  // keyboard, else the selected one's (preview.js, ev2:cell-focus).
  let hoverId = null;
  let keyId = null;
  let shownId;
  function syncFocus() {
    const id = hoverId || keyId || selected() || null;
    if (id === shownId) return;
    shownId = id;
    EV2.emit("ev2:cell-focus", { cellId: id });
  }
  function hover(id) {
    hoverId = id || null;
    syncFocus();
  }
  EV2.on("ev2:cell-focus", (d) => {
    shownId = (d && d.cellId) || null;
  });
  EV2.on("ev2:selected", () => {
    markRows();
    syncFocus();
  });
  list.addEventListener("pointerover", (ev) => {
    if (ev.pointerType === "touch") return;
    hover(ev.target.closest(".ev2-cl[data-cell-id]")?.dataset.cellId);
  });
  list.addEventListener("pointerleave", () => hover(null));
  list.addEventListener("focusin", (ev) => {
    keyId = ev.target.closest(".ev2-cl[data-cell-id]")?.dataset.cellId || null;
    syncFocus();
  });
  list.addEventListener("focusout", (ev) => {
    if (ev.relatedTarget && list.contains(ev.relatedTarget)) return;
    keyId = null;
    syncFocus();
  });

  list.addEventListener("click", (ev) => {
    const li = ev.target.closest(".ev2-cl");
    if (!li) return;
    const id = li.dataset.cellId;
    if (ev.target.closest("[data-ev2-choose]")) {
      EV2.catalog && EV2.catalog.open(id);
      return;
    }
    if (ev.target.closest("[data-ev2-row], [data-ev2-go]")) openRow(id, { from: "row" });
  });

  // ------------------------------------------------------------ autosave
  function onEdit(ev) {
    const el = ev.target;
    const form = el.closest && el.closest("[data-ev2-cell-form]");
    if (!form || el.name === "plugin") return;
    // Controls with no name only drive a named one (padding pair, filters).
    // (the padding choice saves itself below, once the hidden controls follow it)
    // Two exceptions. A multi-select's list reports a reorder of its ticked
    // rows itself, and the order they sit in is what gets saved (#631). And an
    // entity override row's boxes write to a named textarea that only hears
    // "input", so their own "change" is the moment to save.
    const reorder = el.matches && el.matches("[data-ms-list]");
    const override =
      ev.type === "change" &&
      el.matches &&
      el.matches(
        "[data-entity-overrides] .entity-override-name, [data-entity-overrides] .entity-override-format, [data-entity-overrides] [data-icon-value]"
      );
    if (!el.name && !reorder && !override) return;
    const delay = EV2.debounceDelay(el);
    if (ev.type === "input" && delay < 0) return; // text: save on change
    if (ev.type === "change" && delay > 0 && el.type === "range") return; // input already queued it
    EV2.saveForm(form, ev.type === "change" ? 0 : delay).catch(() => {});
  }
  forms.addEventListener("input", onEdit);
  forms.addEventListener("change", onEdit);

  // Zoom readout, daily-refresh reveal, padding choice, dithering.
  forms.addEventListener("input", (ev) => {
    const z = ev.target.closest("[data-ev2-zoom]");
    if (z) {
      const out = z.parentElement.querySelector("[data-ev2-zoom-out]");
      if (out) out.textContent = Number(z.value).toFixed(2) + "×";
    }
    if (ev.target.matches('[data-ev2-pair^="pad-"]')) {
      const box = ev.target.closest("[data-ev2-pad]");
      box.querySelector("[data-ev2-pad-on]").checked = true;
      if (ev.target.type === "range") EV2.saveForm(ev.target.form, 450).catch(() => {});
    }
  });
  forms.addEventListener("change", (ev) => {
    const t = ev.target;
    if (t.dataset.ev2Reveal) {
      const target = document.getElementById(t.dataset.ev2Reveal);
      if (target) target.hidden = !t.checked;
    }
    if (t.matches("[data-ev2-pad-choice]")) {
      const box = t.closest("[data-ev2-pad]");
      const on = box.querySelector("[data-ev2-pad-on]");
      const custom = box.querySelector("[data-ev2-pad-custom]");
      const v = t.value;
      on.checked = v !== "";
      custom.hidden = v !== "custom";
      if (v !== "" && v !== "custom") {
        box.querySelectorAll("[data-ev2-pair]").forEach((i) => (i.value = v));
      }
      if (v === "custom") custom.querySelector("input[type=range]")?.focus();
      // The preset value is "" for "use the dashboard padding": the choice
      // itself is the edit, so save after the hidden controls have followed it.
      EV2.saveForm(t.form || t.closest("form"), 0).catch(() => {});
    }
    if (t.matches("[data-ev2-ov]")) EV2.look && EV2.look.refreshOverrides();
  });
  forms.addEventListener("click", (ev) => {
    const dith = ev.target.closest("[data-ev2-dither-set]");
    if (!dith) return;
    const box = dith.closest("[data-ev2-dither]");
    const v = dith.dataset.ev2DitherSet;
    box.querySelector("[data-ev2-dither-on]").checked = Boolean(v);
    if (v) box.querySelector("[data-ev2-dither-mode]").value = v;
    box
      .querySelectorAll("[data-ev2-dither-set]")
      .forEach((b) => b.setAttribute("aria-pressed", b === dith ? "true" : "false"));
    EV2.saveForm(dith.form, 0).catch(() => {});
  });

  // ------------------------------------------- "More" group summaries
  // Each group says how many of its settings differ from the default, or
  // "defaults".
  function readValue(fields) {
    const own = fields.filter((f) => f.type !== "hidden");
    const f = own[0] || fields[0];
    if (f.type === "checkbox" && own.length === 1) return f.checked;
    if (f.type === "checkbox")
      return own
        .filter((x) => x.checked)
        .map((x) => x.value)
        .sort();
    if (f.type === "radio") return (own.find((x) => x.checked) || {}).value || "";
    if (f.tagName === "SELECT" && f.multiple)
      return [...f.selectedOptions].map((o) => o.value).sort();
    return f.value;
  }
  function differs(fields, def) {
    const v = readValue(fields);
    if (typeof v === "boolean") return v !== (def === true || def === "true" || def === 1);
    if (Array.isArray(v)) {
      const d = Array.isArray(def)
        ? def
        : def === null || def === undefined || def === ""
          ? []
          : [def];
      return JSON.stringify(v) !== JSON.stringify(d.map(String).sort());
    }
    if (typeof def === "number") {
      if (v === "") return false;
      // A range snaps its value to its step grid (1 can read 1.01): within
      // half a step of the default is the default.
      const f = fields.find((x) => x.type === "range");
      const slack = f ? (Number(f.step) || 1) / 2 + 1e-9 : 1e-9;
      return Math.abs(Number(v) - def) > slack;
    }
    return String(v) !== String(def === null || def === undefined ? "" : def);
  }
  function refreshSums(form) {
    if (!form) return;
    // A half-width select may hold a longer choice than it can show (a
    // theme or font override): it ends in an ellipsis, and its title
    // carries the whole name.
    form.querySelectorAll(".ev2-oi--short select").forEach((s) => {
      s.title = s.selectedOptions[0] ? s.selectedOptions[0].text : "";
    });
    form.querySelectorAll("details[data-ev2-adv]").forEach((d) => {
      const out = d.querySelector("[data-ev2-adv-sum]");
      if (!out) return;
      let n = 0;
      const kind = d.dataset.ev2Adv;
      if (kind === "more") {
        let defs = {};
        try {
          defs = JSON.parse(d.dataset.ev2Defaults || "{}") || {};
        } catch {
          defs = {};
        }
        Object.keys(defs).forEach((name) => {
          const fields = [...d.querySelectorAll(`[name="${CSS.escape(name)}"]`)];
          if (!fields.length || fields[0].closest("[data-show-if][hidden]")) return;
          if (differs(fields, defs[name])) n += 1;
        });
      } else if (kind === "extras") {
        const on = (sel) => Boolean(d.querySelector(sel)?.checked);
        let touch = {};
        try {
          touch = JSON.parse(d.querySelector("[data-touch-input]")?.value || "{}") || {};
        } catch {
          touch = {};
        }
        n = [
          on('[name="update_on_change"]'),
          on('[name="update_schedule_enabled"]'),
          Object.values(touch).some(Boolean),
        ].filter(Boolean).length;
      }
      out.textContent = n ? `${n} changed` : "defaults";
    });
  }
  ["input", "change", "click"].forEach((name) =>
    forms.addEventListener(name, (ev) => {
      const form = ev.target.closest && ev.target.closest("[data-ev2-cell-form]");
      if (form) queueMicrotask(() => refreshSums(form));
    })
  );

  // ------------------------------------------------------- touch actions
  function wireTouch(scope) {
    if (typeof window.TouchInteraction === "undefined" || !scope) return;
    scope.querySelectorAll("[data-touch-mount]").forEach((mount) => {
      if (mount.dataset.touchBound) return;
      mount.dataset.touchBound = "1";
      const input = mount.parentElement.querySelector("[data-touch-input]");
      let value = {};
      try {
        value = JSON.parse(mount.dataset.touchValue || "{}") || {};
      } catch {
        value = {};
      }
      mount.appendChild(
        window.TouchInteraction.render({
          value,
          pagesUrl: mount.dataset.pagesUrl,
          haActionsUrl: mount.dataset.haUrl,
          defaultAxis: mount.dataset.defaultAxis === "x" ? "x" : "y",
          onChange: (v) => {
            if (!input) return;
            const out = {};
            if (v.on_tap) out.on_tap = v.on_tap;
            if (v.on_swipe) out.on_swipe = v.on_swipe;
            if (v.on_slide) out.on_slide = v.on_slide;
            input.value = JSON.stringify(out);
            refreshSums(input.form);
            EV2.saveForm(input.form, 300).catch(() => {});
          },
        })
      );
    });
  }

  // ------------------------------------------------------ drag to swap
  let dragFrom = null;
  list.addEventListener("dragstart", (ev) => {
    const grip = ev.target.closest && ev.target.closest(".ev2-grip");
    if (!grip) return;
    const li = grip.closest(".ev2-cl[data-swap-url]");
    if (!li) {
      ev.preventDefault();
      return;
    }
    dragFrom = li;
    li.classList.add("dragging");
    if (ev.dataTransfer) {
      ev.dataTransfer.effectAllowed = "move";
      ev.dataTransfer.setData("text/plain", li.dataset.cellId);
      ev.dataTransfer.setDragImage(li, 24, 20);
    }
  });
  const clearDrop = () =>
    list.querySelectorAll(".ev2-cl.drop").forEach((x) => x.classList.remove("drop"));
  list.addEventListener("dragover", (ev) => {
    const li = ev.target.closest && ev.target.closest(".ev2-cl[data-swap-url]");
    if (!dragFrom || !li || li === dragFrom) return;
    ev.preventDefault();
    if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
    clearDrop();
    li.classList.add("drop");
  });
  list.addEventListener("drop", (ev) => {
    const li = ev.target.closest && ev.target.closest(".ev2-cl[data-swap-url]");
    const from = dragFrom;
    dragFrom = null;
    clearDrop();
    if (!from || !li || li === from) return;
    ev.preventDefault();
    EV2.direct?.op({ op: "swap", cell: from.dataset.cellId, target: li.dataset.cellId });
  });
  list.addEventListener("dragend", () => {
    dragFrom = null;
    clearDrop();
    list.querySelectorAll(".ev2-cl.dragging").forEach((x) => x.classList.remove("dragging"));
  });

  // Keyboard: Alt+Up / Alt+Down on a row swaps it with its neighbour.
  const live = root.querySelector("[data-ev2-live]");
  function announce(msg) {
    if (!live) return;
    live.textContent = "";
    setTimeout(() => (live.textContent = msg), 60);
  }
  EV2.announce = announce;
  const rowName = (li) => (li.dataset.widget ? li.dataset.item || li.dataset.widget : "Empty cell");
  function moveRow(li, dir) {
    const swappable = rows().filter((r) => r.dataset.swapUrl);
    const other = swappable[swappable.indexOf(li) + (dir === "up" ? -1 : 1)];
    if (!other) {
      announce(`${rowName(li)} is already ${dir === "up" ? "first" : "last"}.`);
      return;
    }
    const msg = `Swapped cell ${li.dataset.n} and cell ${other.dataset.n}. ${rowName(li)} is now in cell ${other.dataset.n}.`;
    const target = other.dataset.cellId;
    EV2.direct
      ?.op({ op: "swap", cell: li.dataset.cellId, target }, { select: false })
      .then((ok) => {
        if (!ok) return;
        rowFor(target)?.querySelector("[data-ev2-row]")?.focus({ preventScroll: true });
        announce(msg);
      });
  }
  list.addEventListener("keydown", (ev) => {
    if (!ev.altKey || (ev.key !== "ArrowUp" && ev.key !== "ArrowDown")) return;
    const btn = ev.target.closest && ev.target.closest("[data-ev2-row]");
    const li = btn && btn.closest(".ev2-cl[data-swap-url]");
    if (!li) return;
    ev.preventDefault();
    moveRow(li, ev.key === "ArrowUp" ? "up" : "down");
  });

  function openFirstEmpty() {
    const li = rows().find((r) => r.dataset.n && !r.dataset.widget);
    if (li) EV2.catalog && EV2.catalog.open(li.dataset.cellId);
  }

  EV2.widgets = {
    openRow,
    closeAll,
    openFirstEmpty,
    openId: selected,
    rowFor,
    rows,
    panelFor,
    formFor,
    refreshSums,
    refreshRow,
    adopt,
    wireTouch,
    markRows,
  };

  EV2.ready(() => {
    forms.querySelectorAll("[data-ev2-cell-form]").forEach(refreshSums);
  });
})();
