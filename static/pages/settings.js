/* Settings page controller (2026-06 handoff redesign, 2026-09 devices
   redesign). Drives the Devices table (row toggle, search, transport
   filter, discovered banner), the per-device page (sub-nav, dirty
   tracking + sticky save bar, dependent dimming, orientation swap) and
   the server-settings section cards. No framework, no build. */

(function () {
  "use strict";

  // ---- Dirty tracking + sticky save bar ----------------------------------
  // v0.69.9: reverts the v0.69.6 always-visible-muted variant now
  // that the device card's nested-form regression is fixed (fields
  // and the save bar are correctly associated with the outer form via
  // the HTML5 ``form=""`` attribute). Bar hides until the first input
  // event, then shows; Discard / Save re-hide.
  //
  // Because the save bar and many of its associated inputs may sit
  // OUTSIDE the outer form in the DOM (form="..." attribute
  // association, not descendant), we resolve the bar by lookup:
  //   1. Descendant of ``form`` (the legacy shape when nothing's nested).
  //   2. ``[data-save-bar-for="<form.id>"]`` on any element in the
  //      document (opt-in for out-of-tree bars).
  // Input events also use ``target.form === form`` filtering on the
  // document rather than form-scoped bubbling, since form="..."
  // associations don't bubble events to the form element.
  function initDirtyForm(form) {
    let bar = form.querySelector("[data-save-bar]");
    if (!bar && form.id) {
      bar = document.querySelector('[data-save-bar-for="' + form.id + '"]');
    }
    // Bar is optional (v0.69.10): the ``data-dirty`` attribute on
    // the form is enough for CSS-based dirty-state styling on any
    // in-form button (e.g. the palette-tone Save row's "Unsaved tone
    // changes" flag). Forms without a bar still track dirty state.
    let dirty = false;

    function markDirty() {
      if (dirty) return;
      dirty = true;
      form.setAttribute("data-dirty", "1");
      if (bar) bar.hidden = false;
    }
    function clearDirty() {
      dirty = false;
      form.removeAttribute("data-dirty");
      if (bar) bar.hidden = true;
    }

    // Device page: remember which section the edit happened in so the
    // save redirect lands back on it (``_section`` hidden field).
    const sectionField = form.id
      ? document.querySelector('[data-section-field][form="' + form.id + '"]')
      : null;
    function noteSection(target) {
      if (!sectionField || !target || !target.closest) return;
      // The sub-group (#timing, #rendering, ...) when there is one, so the
      // save lands on the part that was edited, not the top of its section.
      const sec = target.closest("[data-devsub], [data-collapsible]");
      if (sec && sec.id) sectionField.value = sec.id;
    }
    document.addEventListener("input", function (ev) {
      if (ev.target && ev.target.form === form) {
        markDirty();
        noteSection(ev.target);
      }
    });
    document.addEventListener("change", function (ev) {
      if (ev.target && ev.target.form === form) {
        markDirty();
        noteSection(ev.target);
      }
    });
    form.addEventListener("reset", function () {
      // Reset is synchronous but the inputs aren't updated until after
      // the event fires; wait a tick before clearing dirty so a stale
      // ``input`` event from the reset doesn't re-mark us dirty.
      setTimeout(clearDirty, 0);
    });
    // Once Save fires we'll be redirected by the server. Hide
    // optimistically so the bar doesn't linger after the click.
    form.addEventListener("submit", clearDirty);
  }

  // ---- Save bar stacking (v0.69.12) ---------------------------------
  // Multiple sticky save bars can be visible at once: the outer
  // combined-form bar + the tone-form bar on a single device card,
  // or the combined bars of multiple device cards on the Devices tab.
  // Without offset, they overlap at the same sticky ``bottom: 20px``.
  // Assign each visible bar a cumulative offset (via CSS custom
  // property) so they stack above one another instead. Recomputes
  // whenever a bar's ``hidden`` attribute changes.
  const SAVE_BAR_GAP = 8;
  function recomputeSaveBarStack() {
    const visibleBars = Array.from(document.querySelectorAll("[data-save-bar]:not([hidden])"));
    let cumulative = 0;
    visibleBars.forEach(function (bar) {
      bar.style.setProperty("--dx-save-bar-offset", cumulative + "px");
      // Force reflow so offsetHeight reads the current layout.
      cumulative += bar.offsetHeight + SAVE_BAR_GAP;
    });
  }

  function initSaveBarStackObserver() {
    const bars = document.querySelectorAll("[data-save-bar]");
    if (!bars.length) return;
    // MutationObserver on hidden attribute is cheap and only fires
    // when initDirtyForm toggles a bar's visibility.
    const obs = new MutationObserver(recomputeSaveBarStack);
    bars.forEach(function (bar) {
      obs.observe(bar, { attributes: true, attributeFilter: ["hidden"] });
    });
    // Also recompute on window resize since bar height can change if
    // the layout reflows (viewport width change wrapping the message
    // to two lines).
    window.addEventListener("resize", recomputeSaveBarStack);
    recomputeSaveBarStack();
  }

  // ---- Dependent dim -----------------------------------------------------
  // Groups marked ``data-dep-group`` carry a master switch (the first
  // checkbox or [role=switch] inside) and one or more ``data-dep-target``
  // blocks that dim + disable when the master is off.
  function initDepGroup(group) {
    // ``[data-master]`` is the explicit marker (server-tab section
    // headers use it); fall back to a name match or the first checkbox
    // so the device-card quiet-hours block keeps working unchanged.
    const master =
      group.querySelector("[data-master]") ||
      group.querySelector('input[type="checkbox"][name*="enabled"]') ||
      group.querySelector('input[type="checkbox"]');
    if (!master) return;
    const targets = group.querySelectorAll("[data-dep-target]");

    // ``data-dep-hide`` (the device page's quiet hours): the dependent
    // fields are hidden while the master is off, not just dimmed, and a
    // ``data-dep-off-note`` says what applies instead.
    const hide = group.hasAttribute("data-dep-hide");
    const note = group.querySelector("[data-dep-off-note]");
    function sync() {
      const off = !master.checked;
      group.toggleAttribute("data-dep-off", off);
      targets.forEach(function (t) {
        t.querySelectorAll("input, select, textarea, button").forEach(function (el) {
          if (el === master) return;
          el.disabled = off;
        });
        if (hide) t.hidden = off;
      });
      if (note) note.hidden = !off;
    }
    master.addEventListener("change", sync);
    sync();
  }

  // ---- Devices table (Settings › Devices) ------------------------------
  // Each row toggles the quick panel under it; only one is open at a
  // time. ``?opened=<id>`` in the URL mirrors the open row so a POST +
  // 302 (register, add) lands with the same panel open.
  function initDevicesTable(table) {
    const rows = Array.from(table.querySelectorAll("[data-devrow]"));
    function panelFor(row) {
      const id = row.getAttribute("aria-controls");
      return id ? document.getElementById(id) : null;
    }
    function setOpen(row, open) {
      const panel = panelFor(row);
      row.classList.toggle("is-open", open);
      row.setAttribute("aria-expanded", open ? "true" : "false");
      if (panel) panel.hidden = !open;
    }
    function toggle(row) {
      const opening = !row.classList.contains("is-open");
      rows.forEach(function (r) {
        if (r !== row) setOpen(r, false);
      });
      setOpen(row, opening);
      const url = new URL(window.location.href);
      if (opening) url.searchParams.set("opened", row.getAttribute("data-device-id") || "");
      else url.searchParams.delete("opened");
      history.replaceState(null, "", url.pathname + url.search);
    }
    rows.forEach(function (row) {
      row.addEventListener("click", function (ev) {
        // Links / buttons inside the row (none today) should not toggle.
        if (ev.target.closest("a, button, input, select, form")) return;
        toggle(row);
      });
      row.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          toggle(row);
        }
      });
    });

    // Search, filters and sorting come from the shared list helper
    // (static/list-filter.js, data-lf on the area); an open row that
    // filters out closes so its panel doesn't linger.
    const area = table.closest("[data-lf]");
    if (area) {
      area.addEventListener("lf:change", function () {
        rows.forEach(function (row) {
          if (row.hasAttribute("data-lf-out") && row.classList.contains("is-open"))
            setOpen(row, false);
        });
      });
    }
  }

  // Add device: the toolbar button reveals the (hidden by default) card.
  function initAddDeviceToggle() {
    const panel = document.querySelector("[data-add-panel]");
    if (!panel) return;
    document.querySelectorAll("[data-add-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const open = panel.hidden;
        panel.hidden = !open;
        document.querySelectorAll("[data-add-toggle]").forEach(function (b) {
          b.setAttribute("aria-expanded", open ? "true" : "false");
        });
        if (open) {
          panel.scrollIntoView({ behavior: "smooth", block: "start" });
          const first = panel.querySelector('input[type="text"], input:not([type="hidden"])');
          if (first) first.focus({ preventScroll: true });
        }
      });
    });
  }

  // Export form (#541): every display starts ticked; Select all / Clear
  // all make picking one or two out of many a single click.
  function initExportPicks() {
    document.querySelectorAll("[data-export-picks]").forEach(function (set) {
      set.querySelectorAll("[data-export-pick]").forEach(function (btn) {
        btn.addEventListener("click", function () {
          const on = btn.dataset.exportPick === "all";
          set.querySelectorAll('input[type="checkbox"][name="device"]').forEach(function (box) {
            box.checked = on;
          });
        });
      });
    });
  }

  // Discovered banner: "Register <id>" (and the id chips) reveal that
  // device's register row; the toolbar's "N discovered" reveals all of
  // them; "Dismiss all" posts every dismiss form then reloads.
  function initDiscoveredBanner() {
    const banner = document.querySelector("[data-disc-banner]");
    if (!banner) return;
    const rows = Array.from(banner.querySelectorAll("[data-disc-row]"));
    function reveal(id) {
      rows.forEach(function (r) {
        if (!id || r.getAttribute("data-disc-row") === id) r.hidden = false;
      });
      const target = id
        ? banner.querySelector('[data-disc-row="' + id.replace(/"/g, '\\"') + '"]')
        : rows[0];
      if (target) {
        const input = target.querySelector('input[name="name"]');
        if (input) input.focus({ preventScroll: true });
        target.scrollIntoView({ behavior: "smooth", block: "nearest" });
      }
    }
    banner.querySelectorAll("[data-disc-reveal]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        reveal(btn.getAttribute("data-disc-reveal"));
      });
    });
    document.querySelectorAll("[data-disc-toggle]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const anyHidden = rows.some(function (r) {
          return r.hidden;
        });
        if (anyHidden) {
          reveal("");
          banner.scrollIntoView({ behavior: "smooth", block: "nearest" });
        } else {
          rows.forEach(function (r) {
            r.hidden = true;
          });
        }
      });
    });
    // Arriving from the topbar "New devices" chip: open every register
    // row and bring the banner into view.
    if (new URLSearchParams(location.search).get("discovered")) {
      reveal("");
      banner.scrollIntoView({ behavior: "smooth", block: "center" });
    }
    const dismissAll = banner.querySelector("[data-disc-dismiss-all]");
    if (dismissAll) {
      dismissAll.addEventListener("click", async function () {
        const forms = Array.from(banner.querySelectorAll("[data-disc-dismiss-form]"));
        if (!forms.length) return;
        if (
          !window.confirm(
            "Dismiss " +
              (forms.length === 1 ? "this device" : "all " + forms.length + " devices") +
              "? They come back if they announce again."
          )
        )
          return;
        dismissAll.disabled = true;
        for (const f of forms) {
          try {
            await fetch(f.getAttribute("action"), {
              method: "POST",
              credentials: "same-origin",
              redirect: "manual",
              headers: { "X-Requested-With": "fetch" },
            });
          } catch {
            /* keep going, the reload shows what stuck */
          }
        }
        window.location.reload();
      });
    }
  }

  // ---- Device page collapsible sections -----------------------------
  // The sections use the shared collapsible component (static/collapsible.js,
  // ``data-collapsible``): chevron and bare header space toggle, the choice
  // is remembered, and a #hash, a sub-nav click or an invalid field opens the
  // section that holds its target. This opens one from here.
  function expandSectionFor(el) {
    const c = window.tesseraeCollapsible;
    return !!(c && el && c.expandFor(el, true));
  }

  // ---- Device page sub-nav ------------------------------------------
  // Highlights the section nearest the top of the viewport and smooth-
  // scrolls on click. Pure convenience: the links are plain anchors.
  function initSubnav(nav) {
    const links = Array.from(nav.querySelectorAll("[data-subnav-link]"));
    const sections = links
      .map(function (l) {
        return document.getElementById(l.getAttribute("data-subnav-link"));
      })
      .filter(Boolean);
    if (!sections.length) return;
    function setActive(id) {
      links.forEach(function (l) {
        l.classList.toggle("is-active", l.getAttribute("data-subnav-link") === id);
      });
    }
    let ticking = false;
    function onScroll() {
      if (ticking) return;
      ticking = true;
      window.requestAnimationFrame(function () {
        ticking = false;
        // The probe has to sit at or below where a clicked section comes
        // to rest, which is just under the sticky topbar. A short viewport
        // (or a topbar whose nav has wrapped to two rows) puts a quarter
        // of the viewport height ABOVE that line, and the section you just
        // jumped to then fails its own test and the pill above it lights
        // up instead (#326).
        // The Paper sidebar is a fixed .topbar that clears nothing; the
        // published --t-topbar-h says what actually sits over the page.
        // A sticky section strip (this nav) adds its own height.
        const bar = document.querySelector(".topbar");
        let barH = bar ? bar.getBoundingClientRect().height : 0;
        if (bar && getComputedStyle(bar).position === "fixed") barH = 0;
        if (
          getComputedStyle(nav).position === "sticky" &&
          getComputedStyle(nav).flexDirection === "row"
        ) {
          barH += nav.getBoundingClientRect().height;
        }
        const probe = Math.max(barH + 24, window.innerHeight * 0.25);
        let current = sections[0].id;
        sections.forEach(function (s) {
          if (s.getBoundingClientRect().top <= probe) current = s.id;
        });
        setActive(current);
      });
    }
    links.forEach(function (l) {
      l.addEventListener("click", function (ev) {
        const target = document.getElementById(l.getAttribute("data-subnav-link"));
        if (!target) return;
        ev.preventDefault();
        expandSectionFor(target);
        target.scrollIntoView({ behavior: "smooth", block: "start" });
        history.replaceState(null, "", "#" + target.id);
        setActive(target.id);
        // On the phone strip, keep the active pill in view -- but only
        // ever by scrolling the nav's OWN scrollport. ``scrollIntoView``
        // here walks up to the document instead, and a second scroll
        // request against the document cancels the smooth scroll started
        // just above, so on Firefox the click appeared to do nothing
        // (#326). Desktop lays the nav out as a sticky column that never
        // overflows, so this is a no-op there.
        if (nav.scrollWidth > nav.clientWidth) {
          const navBox = nav.getBoundingClientRect();
          const pill = l.getBoundingClientRect();
          const left =
            nav.scrollLeft + (pill.left - navBox.left) - (nav.clientWidth - pill.width) / 2;
          nav.scrollTo({ left: Math.max(0, left), behavior: "smooth" });
        }
      });
    });
    window.addEventListener("scroll", onScroll, { passive: true });
    if (window.location.hash) {
      const id = window.location.hash.slice(1);
      if (document.getElementById(id)) setActive(id);
    } else {
      onScroll();
    }
  }

  // ---- Orientation swap (device page Display section) ---------------
  // Changing the ASPECT (landscape<->portrait) swaps width / height so
  // the form stays WYSIWYG; flipping within the same aspect must not.
  // Scoped by a wrapper because the inputs associate to the combined
  // form via ``form=""`` rather than nesting inside it.
  function initOrientSwap(root) {
    const orient = root.querySelector('select[name="panel_orientation"]');
    const w = root.querySelector('input[name="panel_w"]');
    const h = root.querySelector('input[name="panel_h"]');
    if (!orient || !w || !h) return;
    const isPortrait = function (v) {
      return v.indexOf("portrait") === 0;
    };
    let last = orient.value;
    function swap() {
      const tmp = w.value;
      w.value = h.value;
      h.value = tmp;
      w.dispatchEvent(new Event("input", { bubbles: true }));
    }
    orient.addEventListener("change", function () {
      if (isPortrait(orient.value) !== isPortrait(last)) swap();
      last = orient.value;
    });
    // The swap button beside the size: the same swap, by hand.
    root.querySelectorAll("[data-size-swap]").forEach(function (btn) {
      btn.addEventListener("click", swap);
    });
  }

  // ---- Device page: the small behaviours of the redesign ----------------
  function toggleList(btn, show) {
    btn.setAttribute("aria-expanded", show ? "true" : "false");
    const label = btn.querySelector("span");
    if (label)
      label.textContent =
        btn.getAttribute(show ? "data-less-label" : "data-more-label") || label.textContent;
    const icon = btn.querySelector(".ph");
    if (icon) icon.className = "ph " + (show ? "ph-caret-up" : "ph-caret-down");
  }
  function initDevicePage(page) {
    // Stay awake: its poll interval appears beside the switch only when on.
    page.querySelectorAll("[data-awake-toggle]").forEach(function (sw) {
      const poll =
        sw.closest(".dx-f-ctl") && sw.closest(".dx-f-ctl").querySelector("[data-awake-poll]");
      if (!poll) return;
      sw.addEventListener("change", function () {
        poll.hidden = !sw.checked;
      });
    });
    // Synchronized wake: the mode picks which of Anchor / Times shows.
    page.querySelectorAll("[data-wake-align]").forEach(function (box) {
      const mode = box.querySelector("[data-wa-mode]");
      if (!mode) return;
      const sync = function () {
        box.querySelectorAll("[data-wa]").forEach(function (f) {
          f.hidden = f.getAttribute("data-wa") !== mode.value;
        });
      };
      mode.addEventListener("change", sync);
      sync();
    });
    // More menu: closes on a click elsewhere and on Escape.
    const menus = Array.from(page.querySelectorAll("[data-more-menu]"));
    document.addEventListener("click", function (ev) {
      menus.forEach(function (m) {
        if (m.open && !m.contains(ev.target)) m.open = false;
      });
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key !== "Escape") return;
      menus.forEach(function (m) {
        if (!m.open) return;
        m.open = false;
        const s = m.querySelector("summary");
        if (s) s.focus();
      });
    });
    // Remove: Delete opens the confirmation form under it.
    page.querySelectorAll("[data-del-open]").forEach(function (btn) {
      const form = document.getElementById(btn.getAttribute("aria-controls"));
      if (!form) return;
      btn.addEventListener("click", function () {
        form.hidden = !form.hidden;
        btn.setAttribute("aria-expanded", form.hidden ? "false" : "true");
        if (!form.hidden) {
          const first = form.querySelector("input, button");
          if (first) first.focus({ preventScroll: true });
        }
      });
    });
    // Logs: the newest three, then the rest on request.
    page.querySelectorAll("[data-log-more]").forEach(function (btn) {
      // Each button expands its own list: the OTA logs sit in their own box
      // after the routine uploads, inside the same Logs group.
      const box = btn.closest(".dx-ota-logs, .dx-grp") || page;
      const list = box.querySelector("[data-log-list]");
      if (!list) return;
      btn.addEventListener("click", function () {
        const show = btn.getAttribute("aria-expanded") !== "true";
        list.querySelectorAll("[data-log-extra]").forEach(function (li) {
          li.hidden = !show;
        });
        toggleList(btn, show);
      });
    });
    // Frame log: the last 8 lines, or all of them.
    page.querySelectorAll("[data-flog-more]").forEach(function (btn) {
      const box = btn.parentElement;
      const short = box.querySelector("[data-flog-short]");
      const all = box.querySelector("[data-flog-all]");
      if (!short || !all) return;
      btn.addEventListener("click", function () {
        const show = btn.getAttribute("aria-expanded") !== "true";
        short.hidden = show;
        all.hidden = !show;
        if (show) all.scrollTop = all.scrollHeight;
        toggleList(btn, show);
      });
    });
    // Copy buttons (a log, the frame log, the raw manifest).
    page.querySelectorAll("[data-copy-target]").forEach(function (btn) {
      btn.addEventListener("click", function () {
        const src = document.querySelector(btn.getAttribute("data-copy-target"));
        if (!src || !navigator.clipboard) return;
        navigator.clipboard
          .writeText(src.textContent || "")
          .then(function () {
            const label = btn.querySelector("span");
            if (!label) return;
            const was = label.textContent;
            label.textContent = "Copied";
            setTimeout(function () {
              label.textContent = was;
            }, 1500);
          })
          .catch(function () {
            /* nothing to undo */
          });
      });
    });
    // The rail's name and icon follow the Identity fields as they are edited.
    const nameIn = page.querySelector("[data-device-name-input]");
    const nameOut = page.querySelector("[data-device-head-name]");
    if (nameIn && nameOut) {
      nameIn.addEventListener("input", function () {
        nameOut.textContent = nameIn.value || page.getAttribute("data-device-id");
      });
    }
    const iconIn =
      page.querySelector("input[data-icon-value]") ||
      document.querySelector("input[data-icon-value]");
    const iconOut = page.querySelector("[data-device-head-icon]");
    if (iconIn && iconOut) {
      iconIn.addEventListener("change", function () {
        iconOut.className = "ph ph-" + (iconIn.value || "device-mobile");
      });
    }
  }

  // ---- Boot --------------------------------------------------------------
  function ready(fn) {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", fn);
    } else {
      fn();
    }
  }

  // ---- Transport segmented control (Add device card, issue #16) -------
  // Buttons inside [data-segmented-group]; clicking flips the active
  // button + swaps [hidden] on [data-transport-branch="rest|mqtt|
  // opendisplay|visionect|samsung_frame|fraimic|meural"]. Branches stay in the DOM, so typed values in the
  // inactive branch are preserved across flips.
  function initSegmented(group) {
    const card = group.closest("[data-add-device-card]") || group;
    const buttons = group.querySelectorAll("[data-segmented-btn]");
    if (buttons.length === 0) return;
    const branches = card.querySelectorAll("[data-transport-branch]");
    const helps = {
      rest: card.querySelector("[data-segmented-help-rest]"),
      mqtt: card.querySelector("[data-segmented-help-mqtt]"),
      opendisplay: card.querySelector("[data-segmented-help-opendisplay]"),
      visionect: card.querySelector("[data-segmented-help-visionect]"),
      samsung_frame: card.querySelector("[data-segmented-help-samsung_frame]"),
      fraimic: card.querySelector("[data-segmented-help-fraimic]"),
      meural: card.querySelector("[data-segmented-help-meural]"),
    };
    buttons.forEach(function (btn) {
      btn.addEventListener("click", function () {
        const target = btn.getAttribute("data-segmented-btn");
        buttons.forEach(function (b) {
          const on = b === btn;
          b.classList.toggle("is-active", on);
          b.setAttribute("aria-selected", on ? "true" : "false");
        });
        branches.forEach(function (br) {
          const on = br.getAttribute("data-transport-branch") === target;
          br.hidden = !on;
        });
        Object.keys(helps).forEach(function (k) {
          if (helps[k]) helps[k].hidden = k !== target;
        });
        card.setAttribute("data-transport", target);
      });
    });
  }

  // ---- Test-pattern form (Calibration tab) ----------------------------
  // Live preview: rebuild the preview <img> src whenever the pattern
  // radio or colour <select> changes, so what the user sees below the
  // picker is exactly what "Send to panel" will push. Also toggles the
  // colour picker's visibility based on the current radio's
  // data-needs-color attribute.
  //
  // v0.69.15: the picker's current selection persists in localStorage,
  // keyed by device id. Every calibration-side save (tone, palette
  // colours, custom-image upload, ...) hits the server and comes back
  // as a 302; without persistence the template re-checks the first
  // radio option and the user loses whatever pattern they were tuning.
  function _readLocal(key) {
    if (!key) return null;
    try {
      return window.localStorage.getItem(key);
    } catch {
      return null;
    }
  }
  function _writeLocal(key, value) {
    if (!key) return;
    try {
      window.localStorage.setItem(key, value);
    } catch {
      /* private mode / disabled storage: no-op */
    }
  }

  function initTestPatternForm(form) {
    const preview = form.querySelector("[data-preview-img]");
    if (!preview) return;
    const base = preview.getAttribute("data-preview-base");
    if (!base) return;
    const colorGroup = form.querySelector("[data-color-picker]");
    const colorSelect = form.querySelector("[data-color-select]");
    const colorChip = form.querySelector("[data-color-chip]");
    const card = form.closest("[data-device-card]");
    const deviceId = card && card.getAttribute("data-device-id");
    const patternKey = deviceId ? "tesserae:cal:pattern:" + deviceId : null;
    const colorKey = deviceId ? "tesserae:cal:color:" + deviceId : null;

    // Restore the last-selected pattern + colour before wiring change
    // handlers so ``update()`` below paints the preview against the
    // restored state, not the template's default first-radio.
    const savedPattern = _readLocal(patternKey);
    if (savedPattern) {
      const target = form.querySelector(
        'input[name="pattern"][value="' + savedPattern.replace(/"/g, '\\"') + '"]'
      );
      if (target) target.checked = true;
    }
    const savedColor = _readLocal(colorKey);
    if (savedColor && colorSelect) {
      const opt = colorSelect.querySelector(
        'option[value="' + savedColor.replace(/"/g, '\\"') + '"]'
      );
      if (opt) colorSelect.value = savedColor;
    }

    function update() {
      const checked = form.querySelector('input[name="pattern"]:checked');
      if (!checked) return;
      const pattern = checked.value;
      const needsColor = checked.getAttribute("data-needs-color") === "1";
      if (colorGroup) colorGroup.hidden = !needsColor;
      let src = base + "?pattern=" + encodeURIComponent(pattern);
      if (needsColor && colorSelect) {
        src += "&color_index=" + encodeURIComponent(colorSelect.value);
        if (colorChip) {
          const opt = colorSelect.options[colorSelect.selectedIndex];
          const hex = opt && opt.getAttribute("data-hex");
          if (hex) colorChip.style.background = hex;
        }
      }
      // v0.69.14: carry the palette-profile picker's currently-selected
      // slug so switching patterns doesn't drop the candidate-profile
      // preview back to the saved slug. Empty is meaningful (built-in
      // default), so we always attach the slug when the picker exists.
      const slugSelect = card && card.querySelector("[data-palette-slug]");
      if (slugSelect) src += "&slug=" + encodeURIComponent(slugSelect.value);
      // Cache-bust so a subsequent send-with-same-params still refetches
      // when the user tabs back. no-store on the response also helps.
      src += "&_t=" + Date.now();
      preview.src = src;
    }

    form.querySelectorAll('input[name="pattern"]').forEach(function (radio) {
      radio.addEventListener("change", function () {
        _writeLocal(patternKey, radio.value);
        update();
      });
    });
    if (colorSelect) {
      colorSelect.addEventListener("change", function () {
        _writeLocal(colorKey, colorSelect.value);
        update();
      });
    }
    update();
  }

  function initPicpakDisplay(card) {
    const form = card.querySelector("form");
    const mode = form.elements.mode;
    const savedMode = mode.value;
    const preview = card.querySelector("#picpak-preview");
    const send = card.querySelector("#picpak-send");
    const image = card.querySelector("#picpak-image");
    const status = card.querySelector("#picpak-status");
    const reset = card.querySelector("#picpak-reset-adjustments");
    const sliders = Array.from(card.querySelectorAll('input[type="range"][data-default]'));
    let revision = 0;

    function update() {
      revision++;
      if (image.src) URL.revokeObjectURL(image.src);
      image.removeAttribute("src");
      image.hidden = true;
      status.textContent = "";
      const photo = mode.value === "photo";
      card.toggleAttribute("data-photo", photo);
      card.querySelector("#picpak-photo").hidden = !photo;
      card.querySelector("#picpak-swatch-help").hidden = form.elements.source.value !== "swatches";
      card.querySelector("#picpak-apply").hidden = !photo && savedMode === mode.value;
      card.querySelectorAll("[data-picpak-profile]").forEach(function (group) {
        group.hidden = group.dataset.picpakProfile !== form.elements.panel.value;
      });
      sliders.forEach(function (input) {
        input.parentElement.querySelector("output").value = input.value;
      });
      reset.disabled = sliders.every((input) => input.value === input.dataset.default);
    }
    reset.addEventListener("click", function () {
      sliders.forEach(function (input) {
        input.value = input.dataset.default;
      });
      update();
    });
    form.addEventListener("input", update);
    update();
    async function runTest(action) {
      const current = revision;
      const body = new FormData(form);
      body.set(action, "1");
      preview.disabled = send.disabled = true;
      status.textContent = action === "send" ? "Sending…" : "Rendering…";
      try {
        const response = await fetch(form.action, { method: "POST", body });
        if (action === "send") {
          status.textContent =
            response.ok && response.headers.get("content-type")?.startsWith("text/plain")
              ? await response.text()
              : "Send failed. Check the source and saved display mode.";
          return;
        }
        if (!response.ok || response.headers.get("content-type") !== "image/png") {
          if (current === revision)
            status.textContent =
              response.status === 404
                ? "Send an image first or choose Palette swatches."
                : "Preview unavailable. Check the server configuration.";
          return;
        }
        const blob = await response.blob();
        if (current !== revision) return;
        if (image.src) URL.revokeObjectURL(image.src);
        image.src = URL.createObjectURL(blob);
        image.hidden = false;
        status.textContent = "";
      } catch {
        if (current === revision)
          status.textContent = action === "send" ? "Send failed." : "Preview unavailable.";
      } finally {
        preview.disabled = false;
        send.disabled = savedMode !== "photo";
      }
    }
    preview.addEventListener("click", () => runTest("preview"));
    send.addEventListener("click", () => runTest("send"));
  }

  // ---- Palette apply form (Calibration tab) ---------------------------
  // The picker's attribution + notes lines are baked into the initial
  // render for the currently-active slug. When the user picks a different
  // profile in the dropdown, refresh the attribution / notes so the
  // labels update before they've clicked Apply.
  function initPaletteApplyForm(form) {
    const select = form.querySelector("[data-palette-slug]");
    if (!select) return;
    const card = form.closest(".dx-calib-section");
    if (!card) return;
    const attrEl = card.querySelector("[data-palette-attribution]");
    const notesEl = card.querySelector("[data-palette-notes]");
    function apply() {
      const opt = select.options[select.selectedIndex];
      if (!opt) return;
      const attribution = opt.getAttribute("data-attribution") || "";
      const notes = opt.getAttribute("data-notes") || "";
      if (attrEl) {
        if (attribution) {
          attrEl.innerHTML =
            'via <a href="' +
            attribution +
            '" target="_blank" rel="noopener">' +
            attribution +
            "</a>";
          attrEl.hidden = false;
        } else {
          attrEl.hidden = true;
        }
      }
      if (notesEl) {
        notesEl.textContent = notes;
        notesEl.hidden = !notes;
      }
    }
    select.addEventListener("change", apply);
  }

  // ---- Kind defaults rows (issue #22) ---------------------------------
  // Whole-row click toggles the inline form. Reset button swaps the
  // actions row for an inline confirm bar; Cancel reverts.
  function initKindRow(row) {
    const toggle = row.querySelector("[data-kind-toggle]");
    const body = row.querySelector("[data-kind-body]");
    const actions = row.querySelector("[data-kind-actions]");
    const confirm = row.querySelector("[data-kind-confirm]");
    const resetBtn = row.querySelector("[data-kind-reset]");
    const cancelBtn = row.querySelector("[data-kind-confirm-cancel]");

    if (toggle && body) {
      toggle.addEventListener("click", function () {
        const open = body.hidden;
        body.hidden = !open;
        row.classList.toggle("is-open", open);
        toggle.setAttribute("aria-expanded", open ? "true" : "false");
      });
    }
    if (resetBtn && actions && confirm) {
      resetBtn.addEventListener("click", function () {
        actions.hidden = true;
        confirm.hidden = false;
      });
    }
    if (cancelBtn && actions && confirm) {
      cancelBtn.addEventListener("click", function () {
        confirm.hidden = true;
        actions.hidden = false;
      });
    }
  }

  // ---- HA device picker (OpenDisplay-via-HA config) -------------------
  // A convenience <select> populated from HA's device registry. Picking a
  // device fills the real text input (the submitted value) with its id and,
  // when the model carries a resolution, the card's panel width/height.
  // Degrades to plain manual entry when HA is unreachable.
  function initHaDevicePicker(root) {
    const integration = root.getAttribute("data-ha-integration") || "";
    const select = root.querySelector("[data-ha-picker-select]");
    const value = root.querySelector("[data-ha-picker-value]");
    const hint = root.querySelector("[data-ha-picker-hint]");
    if (!integration || !select || !value) return;

    function showHint(text) {
      if (!hint) return;
      hint.textContent = text;
      hint.hidden = !text;
    }

    // Works from both the device card (config field) and the Add-device
    // card (OpenDisplay branch), whichever holds this picker + panel inputs.
    const card = root.closest(
      "[data-device-body], [data-device-card], [data-device-page], [data-add-device-card]"
    );
    const inAddCard = !!root.closest("[data-add-device-card]");

    function fillPanel(dev) {
      if (!dev || !card) return;
      const w = card.querySelector('input[name="panel_w"]');
      const h = card.querySelector('input[name="panel_h"]');
      if (dev.w && dev.h && w && h) {
        w.value = dev.w;
        h.value = dev.h;
        w.dispatchEvent(new Event("change", { bubbles: true }));
        h.dispatchEvent(new Event("change", { bubbles: true }));
      }
      // The add form also takes the palette and a name / id to start from.
      // An existing device's palette is its own setting, so it is left alone.
      if (!inAddCard) return;
      const gamut = card.querySelector('select[name="panel_gamut"]');
      if (dev.gamut && gamut) setSelect(gamut, dev.gamut);
      const orient = card.querySelector('select[name="panel_orientation"]');
      if (dev.w && dev.h && orient) setSelect(orient, dev.h > dev.w ? "portrait" : "landscape");
      const form = root.closest("form");
      const name = form && form.querySelector('input[name="name"]');
      const id = form && form.querySelector('input[name="id"]');
      if (name && !name.value && dev.name) name.value = dev.name;
      if (id && !id.value && dev.suggested_id) id.value = dev.suggested_id;
    }

    function setSelect(select, value) {
      const has = Array.prototype.some.call(select.options, function (o) {
        return o.value === value;
      });
      if (!has) return;
      select.value = value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    // "Found in Home Assistant": one row per tag no device drives yet. Each
    // Add is a plain form post to the add-device route, carrying what the
    // tag reports, so it needs nothing the manual form does not.
    function listFound(devices) {
      const box = card && card.querySelector("[data-od-found]");
      const list = box && box.querySelector("[data-od-found-list]");
      if (!inAddCard || !box || !list) return;
      const fresh = devices.filter(function (d) {
        return !d.registered && d.suggested_id;
      });
      list.textContent = "";
      fresh.forEach(function (dev) {
        const tall = dev.w && dev.h && dev.h > dev.w;
        const li = document.createElement("li");
        const name = document.createElement("span");
        name.className = "dx-od-found-name";
        name.textContent = dev.name;
        const facts = document.createElement("span");
        facts.className = "dx-od-found-facts";
        facts.textContent = [
          dev.model,
          dev.w && dev.h ? dev.w + " × " + dev.h : "",
          dev.palette || "",
        ]
          .filter(Boolean)
          .join(" · ");
        const form = document.createElement("form");
        form.method = "post";
        form.action = box.getAttribute("data-add-url") || "";
        const fields = {
          kind: "opendisplay_ha",
          ha_device_id: dev.device_id,
          id: dev.suggested_id,
          name: dev.name,
          panel_w: dev.w || 800,
          panel_h: dev.h || 480,
          panel_orientation: tall ? "portrait" : "landscape",
        };
        if (dev.gamut) fields.panel_gamut = dev.gamut;
        Object.keys(fields).forEach(function (key) {
          const input = document.createElement("input");
          input.type = "hidden";
          input.name = key;
          input.value = fields[key];
          form.appendChild(input);
        });
        const button = document.createElement("button");
        button.type = "submit";
        button.className = "dx-btn-primary";
        button.textContent = "Add";
        button.setAttribute("aria-label", "Add " + dev.name);
        form.appendChild(button);
        li.appendChild(name);
        li.appendChild(facts);
        li.appendChild(form);
        list.appendChild(li);
      });
      box.hidden = !fresh.length;
    }

    // Model choice (add form): fills size and palette for named hardware.
    const model = card && inAddCard ? card.querySelector("[data-od-model]") : null;
    if (model) {
      model.addEventListener("change", function () {
        const opt = model.options[model.selectedIndex];
        if (!opt || !opt.value) return;
        fillPanel({
          w: Number(opt.getAttribute("data-w")),
          h: Number(opt.getAttribute("data-h")),
          gamut: opt.getAttribute("data-gamut") || "",
        });
      });
    }

    // Keep the <select> visible (so the field always reads as a picker)
    // but disabled with a status option when there's nothing to pick.
    function disabledWith(text) {
      select.textContent = "";
      const opt = document.createElement("option");
      opt.value = "";
      opt.textContent = text;
      select.appendChild(opt);
      select.disabled = true;
    }

    fetch(
      (window.TESSERAE_URL_PREFIX || "") +
        "/settings/devices/ha-devices.json?integration=" +
        encodeURIComponent(integration)
    )
      .then(function (r) {
        return r.json();
      })
      .then(function (data) {
        const devices = (data && data.devices) || [];
        if (!devices.length) {
          disabledWith(data && data.error ? "Home Assistant unavailable" : "No devices found");
          showHint(
            data && data.error
              ? "Home Assistant unavailable (" + data.error + "); enter the device id manually."
              : "No Home Assistant devices found; enter the device id manually."
          );
          return;
        }
        listFound(devices);
        // Rebuild options: prompt, one per device, then a manual escape.
        select.textContent = "";
        const byId = {};
        const prompt = document.createElement("option");
        prompt.value = "";
        prompt.textContent = "— Pick a device —";
        select.appendChild(prompt);
        devices.forEach(function (dev) {
          byId[dev.device_id] = dev;
          const opt = document.createElement("option");
          opt.value = dev.device_id;
          opt.textContent = dev.model ? dev.name + " — " + dev.model : dev.name;
          if (dev.device_id === value.value) opt.selected = true;
          select.appendChild(opt);
        });
        const manual = document.createElement("option");
        manual.value = "__manual__";
        manual.textContent = "Enter manually…";
        select.appendChild(manual);
        select.disabled = false;
        // Reflect the current stored value's model as a hint if it matches.
        if (byId[value.value] && byId[value.value].model) {
          showHint("Home Assistant: " + byId[value.value].model);
        }
        select.addEventListener("change", function () {
          if (select.value === "__manual__") {
            value.focus();
            select.value = value.value && byId[value.value] ? value.value : "";
            return;
          }
          if (!select.value) return;
          value.value = select.value;
          value.dispatchEvent(new Event("change", { bubbles: true }));
          const dev = byId[select.value];
          fillPanel(dev);
          showHint(dev && dev.model ? "Home Assistant: " + dev.model : "");
        });
      })
      .catch(function () {
        disabledWith("Could not reach Home Assistant");
        showHint("Could not reach Home Assistant; enter the device id manually.");
      });
  }

  ready(function () {
    document.querySelectorAll("[data-devtable]").forEach(initDevicesTable);
    initAddDeviceToggle();
    initExportPicks();
    initDiscoveredBanner();
    document.querySelectorAll("[data-device-page]").forEach(initDevicePage);
    document.querySelectorAll("[data-subnav]").forEach(initSubnav);
    document.querySelectorAll("[data-orient-swap]").forEach(initOrientSwap);
    document.querySelectorAll("[data-ha-device-picker]").forEach(initHaDevicePicker);
    document.querySelectorAll("[data-dirty-form]").forEach(initDirtyForm);
    initSaveBarStackObserver();
    document.querySelectorAll("[data-dep-group]").forEach(initDepGroup);
    document.querySelectorAll("[data-segmented-group]").forEach(initSegmented);
    document.querySelectorAll("[data-kind-row]").forEach(initKindRow);
    document.querySelectorAll("[data-test-pattern-form]").forEach(initTestPatternForm);
    document.querySelectorAll("[data-photo-tone]").forEach((button) => {
      button.addEventListener("click", () => {
        const section = button.closest("[data-devsec]");
        for (const key of ["saturation", "contrast"]) {
          const name = button.dataset.photoTone + ":" + key;
          const field = section.querySelector(
            'input[type="range"][name="' + CSS.escape(name) + '"]'
          );
          if (!field) continue;
          field.value = button.dataset[key];
          field.dispatchEvent(new Event("input", { bubbles: true }));
          field.dispatchEvent(new Event("change", { bubbles: true }));
        }
      });
    });
    document.querySelectorAll("#picpak-display").forEach(initPicpakDisplay);
    document.querySelectorAll("[data-palette-apply-form]").forEach(initPaletteApplyForm);
    // Delete-details cancel (v0.69.2): the Cancel button inside the
    // expanded delete confirmation closes the <details> without
    // reloading the page. Purely UX; the submit button posts as normal.
    document.querySelectorAll("[data-delete-cancel]").forEach(function (btn) {
      const details = btn.closest("[data-delete-details]");
      if (!details) return;
      btn.addEventListener("click", function () {
        details.removeAttribute("open");
        // The device page's Remove: a Delete button opens the form.
        const form = details.querySelector("[data-del-form]");
        const open = details.querySelector("[data-del-open]");
        if (form) form.hidden = true;
        if (open) {
          open.setAttribute("aria-expanded", "false");
          open.focus();
        }
      });
    });
    // Live label for each tone slider so the user sees the exact
    // numeric value they're dragging to. Cheap DOM: one <output> per
    // slider, updated on input. Also rebuilds the test-pattern
    // preview URL with the current slider values so the preview
    // reflects tone changes before the user hits Save. Query params
    // override the applied profile's stored defaults on the server
    // side (see devices_test_pattern_preview).
    function refreshTonePreview(card) {
      const preview = card.querySelector("[data-preview-img]");
      if (!preview) return;
      const base = preview.getAttribute("data-preview-base");
      if (!base) return;
      const checked = card.querySelector('input[name="pattern"]:checked');
      const pattern = checked ? checked.value : "palette_swatches";
      const params = new URLSearchParams();
      params.set("pattern", pattern);
      if (checked && checked.getAttribute("data-needs-color") === "1") {
        const cs = card.querySelector("[data-color-select]");
        if (cs) params.set("color_index", cs.value);
      }
      // Profile slug (v0.69.14): the palette-profile picker is a
      // preview-before-apply dropdown. Piping the currently-selected
      // slug through as ``?slug=`` lets the user see a candidate
      // profile's palette + tone before hitting Apply. Empty string
      // is meaningful (built-in default); missing param would fall
      // back to the saved slug on the server.
      const slugSelect = card.querySelector("[data-palette-slug]");
      if (slugSelect) params.set("slug", slugSelect.value);
      const toneForm = card.querySelector(".dx-palette-tone-form");
      if (toneForm) {
        ["exposure", "s_curve", "lab_compress_min", "lab_compress_max", "smoothing_radius"].forEach(
          function (name) {
            const el = toneForm.querySelector('[name="' + name + '"]');
            if (el && el.value !== "") params.set(name, el.value);
          }
        );
      }
      // Live palette preview (v0.68): read the six / seven colour
      // swatches and pipe them through as ``#rrggbb`` query params so
      // the preview repaints with the currently-picked colours. Orange
      // is optional (only ACeP / 7-colour Inky profiles render it).
      const paletteForm = card.querySelector(".dx-palette-colors-form");
      if (paletteForm) {
        ["black", "white", "yellow", "red", "blue", "green", "orange"].forEach(function (name) {
          const el = paletteForm.querySelector('[name="' + name + '"]');
          if (el && el.value) params.set(name, el.value);
        });
      }
      params.set("_t", Date.now());
      preview.src = base + "?" + params.toString();
    }

    document.querySelectorAll("[data-device-card]").forEach(function (card) {
      const inputs = card.querySelectorAll("[data-tone-input]");
      inputs.forEach(function (input) {
        const label = input.parentElement.querySelector("[data-tone-value]");
        if (label) {
          input.addEventListener("input", function () {
            label.textContent = input.value;
          });
        }
        input.addEventListener("input", function () {
          refreshTonePreview(card);
        });
      });
    });
    // Palette editor: live hex readout below each colour input so the
    // user sees the exact ``#rrggbb`` they're picking. Native colour
    // pickers already show hex in their popovers but the readout stays
    // visible on-card without requiring the popover to be open.
    // Also refreshes the tone preview so the swatch change paints
    // into the preview on the same tick.
    document.querySelectorAll("[data-palette-color-input]").forEach(function (input) {
      const readout = input.parentElement.querySelector("[data-palette-color-hex]");
      if (readout) {
        input.addEventListener("input", function () {
          readout.textContent = input.value;
        });
      }
      const card = input.closest("[data-device-card]");
      if (card) {
        input.addEventListener("input", function () {
          refreshTonePreview(card);
        });
      }
    });
    // Palette profile picker (v0.69.14): refresh the preview when the
    // user picks a different profile in the dropdown. The change
    // handler on initPaletteApplyForm above already updates the
    // attribution + notes strings; this second listener repaints the
    // preview so the palette + tone of the candidate profile shows up
    // before the user hits Apply.
    document.querySelectorAll("[data-palette-slug]").forEach(function (select) {
      const card = select.closest("[data-device-card]");
      if (!card) return;
      select.addEventListener("change", function () {
        refreshTonePreview(card);
      });
    });
  });
})();

// Settings → System on Docker / bare installs: the GitHub release check
// runs on the server in the background, so the Updates card polls for
// the result instead of the page waiting on GitHub. The server renders
// the finished block; this only swaps it in.
(function () {
  "use strict";
  const box = document.querySelector("[data-release-check]");
  if (!box || !box.hasAttribute("data-release-check-pending")) return;
  const url = box.getAttribute("data-release-check");
  let tries = 0;
  function poll() {
    tries += 1;
    fetch(url, { headers: { Accept: "application/json" }, credentials: "same-origin" })
      .then(function (r) {
        return r.ok ? r.json() : null;
      })
      .then(function (data) {
        if (!data || typeof data.html !== "string") return;
        box.innerHTML = data.html;
        if (data.pending && tries < 15) setTimeout(poll, 1500);
      })
      .catch(function () {
        /* keep the placeholder; the next visit asks again */
      });
  }
  setTimeout(poll, 1000);
})();
