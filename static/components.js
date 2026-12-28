// Global glue for the form-control component macros in templates/_components.html.
// Loaded by every admin page via _base.html. Lazy-attaches handlers to any
// elements that get added later by the editor's auto-save (which re-renders
// cards on plugin change).

(function () {
  function attachSliders(root) {
    root.querySelectorAll('input[type="range"]:not([data-bound])').forEach((slider) => {
      const number = root.querySelector(`input[data-slider-number-for="${slider.id}"]`);
      // Paint the filled portion of the track in the accent colour
      // (WebKit can't draw progress natively; Firefox uses
      // ::-moz-range-progress for the same effect.)
      const paintFill = () => {
        const min = parseFloat(slider.min || "0");
        const max = parseFloat(slider.max || "100");
        const val = parseFloat(slider.value || "0");
        const span = max - min;
        const pct = span > 0 ? ((val - min) / span) * 100 : 0;
        slider.style.setProperty("--slider-fill", pct + "%");
      };
      const syncFromSlider = () => {
        if (number) number.value = slider.value;
        paintFill();
      };
      // Setting ``slider.value`` from script fires no event, and the
      // number box carries no ``form`` association of its own, so a
      // typed value would never reach the dirty-form tracker (which
      // matches on ``ev.target.form``). Re-emit on the range input so
      // typing into the box behaves exactly like dragging the thumb.
      const syncFromNumber = () => {
        if (!number || number.value === "") return;
        slider.value = number.value;
        paintFill();
        slider.dispatchEvent(new Event("input", { bubbles: true }));
      };
      // The range input is the one that carries the field's name, and it
      // silently clamps anything outside min/max. Typing 9 into a 0.7-1.5
      // box would leave 9 on screen while 1.5 got submitted, so on commit
      // the box is rewritten with the value that will actually be saved.
      const clampNumber = () => {
        if (!number || number.value === "") return;
        syncFromNumber();
        number.value = slider.value;
        slider.dispatchEvent(new Event("change", { bubbles: true }));
      };
      slider.addEventListener("input", syncFromSlider);
      slider.addEventListener("change", syncFromSlider);
      if (number) {
        number.addEventListener("input", syncFromNumber);
        number.addEventListener("change", clampNumber);
        number.addEventListener("blur", clampNumber);
      }
      syncFromSlider();
      slider.dataset.bound = "1";
    });
  }

  // Fluid preview frames: the iframe / image inside is sized to the
  // panel's native pixel dims (so the composer renders unscaled).
  // We watch each frame's container width and apply a matching CSS
  // transform so the preview always fits without overflowing.
  function fitPreview(frame) {
    const panelW = parseInt(frame.dataset.panelW || "0", 10);
    if (!panelW) return;
    const rect = frame.getBoundingClientRect();
    if (!rect.width) return;
    const scale = rect.width / panelW;
    // Iframes are sized at the panel's native CSS pixels so the
    // composer renders unscaled, they need a transform to fit. Raster
    // images use object-fit (no transform) so they letterbox cleanly
    // regardless of the source's aspect ratio.
    frame.querySelectorAll("iframe").forEach((el) => {
      el.style.transform = `scale(${scale})`;
    });
  }

  function attachPreviewFit(root) {
    const frames = root.querySelectorAll("[data-fit-preview]:not([data-fit-bound])");
    if (!frames.length) return;
    if (typeof ResizeObserver === "undefined") {
      frames.forEach((f) => {
        f.dataset.fitBound = "1";
        fitPreview(f);
      });
      window.addEventListener("resize", () => frames.forEach(fitPreview));
      return;
    }
    const ro = new ResizeObserver((entries) => {
      entries.forEach((e) => fitPreview(e.target));
    });
    frames.forEach((f) => {
      f.dataset.fitBound = "1";
      ro.observe(f);
      fitPreview(f);
    });
  }

  // Send-page live preview: reflect the chosen "Image fit" mode on the
  // raster preview so it matches what the renderer pushes. fit/fill/stretch/
  // blur are ratio-based, so object-fit handles them at any preview scale;
  // center is pixel-based, so we scale the <img> to the panel's pixel ratio
  // and clip. blur additionally paints a blurred cover copy behind the
  // contained image (the .preview-bg layer).
  const _SEND_OBJECT_FIT = { fit: "contain", fill: "cover", stretch: "fill", blur: "contain" };

  function attachSendFitPreview(root) {
    root.querySelectorAll(".send-pair").forEach((pair) => {
      if (pair.dataset.fitSync) return;
      const select = pair.querySelector('select[name="fit"]');
      const frame = pair.querySelector("[data-fit-preview]");
      const fg = frame && frame.querySelector("img.preview-image");
      if (!select || !frame || !fg) return; // webpage tab previews an iframe
      pair.dataset.fitSync = "1";
      const bg = frame.querySelector("img.preview-bg");

      function apply() {
        const mode = select.value;
        const ready = !!fg.src && !fg.hidden;
        if (mode === "center") {
          // "No scaling": render at the source's native pixels, but scaled
          // by the preview's panel-px ratio so it reads true to the panel.
          const panelW = parseInt(frame.dataset.panelW || "0", 10);
          const scale = panelW ? frame.clientWidth / panelW : 1;
          fg.style.objectFit = "fill";
          fg.style.inset = "auto";
          fg.style.left = "50%";
          fg.style.top = "50%";
          fg.style.transform = "translate(-50%, -50%)";
          fg.style.width = fg.naturalWidth * scale + "px";
          fg.style.height = fg.naturalHeight * scale + "px";
        } else {
          fg.style.objectFit = _SEND_OBJECT_FIT[mode] || "contain";
          fg.style.inset = "";
          fg.style.left = "";
          fg.style.top = "";
          fg.style.transform = "";
          fg.style.width = "";
          fg.style.height = "";
        }
        // In blur mode the contained image must not paint over the blurred
        // backdrop in its letterbox margins.
        fg.style.background = mode === "blur" ? "transparent" : "";
        if (bg) {
          const show = mode === "blur" && ready;
          if (show && bg.getAttribute("src") !== fg.getAttribute("src")) {
            bg.src = fg.src;
          }
          bg.hidden = !show;
        }
      }

      select.addEventListener("change", apply);
      fg.addEventListener("load", apply); // pixels ready: center needs naturalWidth
      // The File / URL tabs swap the preview's src + hidden as the user picks
      // a source; resync the backdrop + sizing on those mutations.
      if (typeof MutationObserver !== "undefined") {
        new MutationObserver(apply).observe(fg, {
          attributes: true,
          attributeFilter: ["src", "hidden"],
        });
      }
      if (typeof ResizeObserver !== "undefined") {
        new ResizeObserver(apply).observe(frame);
      }
      apply();
    });
  }

  // Numeric field paired with a preset dropdown + "Custom…" option that
  // reveals the underlying number input. The number input always carries
  // the field's name, submission picks up whichever value the user
  // last touched.
  function attachPresetNumbers(root) {
    root.querySelectorAll("[data-preset-field]:not([data-preset-bound])").forEach((field) => {
      const select = field.querySelector("[data-preset-select]");
      const custom = field.querySelector("[data-preset-custom]");
      if (!select || !custom) return;
      // ``notify`` marks a user-driven change. Assigning ``.value`` in
      // script fires no input event, and the preset <select> carries no
      // name (it isn't submitted) so it has no form association of its
      // own once the card's inputs belong to the form by ``form=""``
      // rather than by nesting. Between the two, picking a preset used
      // to change the value with nothing in the page hearing about it,
      // so the save bar never appeared and the edit looked ignored until
      // some other field was touched (#260). Dispatch on the input that
      // IS associated, and only for real interaction: doing it during
      // the initial sync would mark every form on the page dirty on
      // load.
      const sync = (focusCustom, notify) => {
        if (select.value === "__custom__") {
          custom.hidden = false;
          if (focusCustom) custom.focus();
        } else {
          custom.value = select.value;
          custom.hidden = true;
        }
        if (notify) custom.dispatchEvent(new Event("input", { bubbles: true }));
      };
      select.addEventListener("change", () => sync(true, true));
      sync(false, false);
      field.dataset.presetBound = "1";
    });
  }

  // A textarea with an Examples dropdown above it (``presets`` on a textarea
  // option): picking one fills the textarea with the preset's text and
  // leaves it to be edited; the dropdown goes back to "Examples…" so the
  // same one can be picked again after an edit. The textarea carries the
  // name, so the input event there is what the save bar hears.
  function attachTextareaPresets(root) {
    root.querySelectorAll("[data-textarea-presets]:not([data-preset-bound])").forEach((field) => {
      const select = field.querySelector("[data-textarea-preset-select]");
      const area = field.querySelector("textarea");
      if (!select || !area) return;
      select.addEventListener("change", () => {
        if (!select.value) return;
        area.value = select.value;
        select.value = "";
        area.dispatchEvent(new Event("input", { bubbles: true }));
        area.dispatchEvent(new Event("change", { bubbles: true }));
        area.focus();
      });
      field.dataset.presetBound = "1";
    });
  }

  // Widget options that only apply in some modes declare ``show_if``
  // (app/option_conditions.py has the grammar and the server-side first
  // render). auto_field wraps such a field in ``[data-show-if]``; this keeps
  // it in step as the controlling options change. Fields are hidden, never
  // disabled, so their values are still submitted and survive a save. The
  // scope is the nearest ``[data-opt-scope]``: one cell's options in the
  // grid editor, the config drawer in the canvas editor.
  function showIfText(value) {
    if (value === null || value === undefined) return "";
    return String(value);
  }

  function showIfMatches(actual, expected) {
    if (expected && typeof expected === "object" && !Array.isArray(expected) && "not" in expected) {
      return !showIfMatches(actual, expected.not);
    }
    const wanted = (Array.isArray(expected) ? expected : [expected]).map(showIfText);
    if (Array.isArray(actual)) return actual.some((v) => wanted.includes(showIfText(v)));
    return wanted.includes(showIfText(actual));
  }

  // Widget options are submitted as ``opt_<name>``; a device kind's config
  // fields (``data-show-if-plain`` on the wrap) under their own name.
  function showIfInputName(name, plain) {
    return plain ? name : `opt_${name}`;
  }

  // Current value of option ``name`` in ``scope``, or undefined when the
  // scope has no such field. Switches read as true/false, a multiselect
  // as the list of ticked values.
  function showIfValue(scope, name, plain) {
    const inputs = Array.from(
      scope.querySelectorAll(`[name="${CSS.escape(showIfInputName(name, plain))}"]`)
    );
    if (!inputs.length) return undefined;
    const boxes = inputs.filter((el) => el.type === "checkbox");
    if (boxes.length && boxes.length === inputs.length) {
      if (boxes.length === 1 && !boxes[0].closest("[data-multiselect]")) return boxes[0].checked;
      return boxes.filter((el) => el.checked).map((el) => el.value);
    }
    if (["number", "range"].includes(inputs[0].type) && Number.isFinite(inputs[0].valueAsNumber)) {
      return inputs[0].valueAsNumber;
    }
    return inputs[0].value;
  }

  function applyShowIf(scope) {
    const wraps = Array.from(scope.querySelectorAll("[data-show-if]"));
    const fieldOf = (name, plain) =>
      scope
        .querySelector(`[name="${CSS.escape(showIfInputName(name, plain))}"]`)
        ?.closest("[data-show-if]") || null;
    // Settle chains: a field whose controller is hidden hides too, so a few
    // passes let a change ripple down (bounded, a cycle just stays hidden).
    for (let pass = 0; pass < 8; pass++) {
      let changed = false;
      wraps.forEach((wrap) => {
        let cond;
        try {
          cond = JSON.parse(wrap.dataset.showIf);
        } catch {
          return;
        }
        const plain = "showIfPlain" in wrap.dataset;
        let show = true;
        for (const [name, expected] of Object.entries(cond || {})) {
          const actual = showIfValue(scope, name, plain);
          if (actual === undefined) continue;
          const controller = fieldOf(name, plain);
          if ((controller && controller.hidden) || !showIfMatches(actual, expected)) {
            show = false;
            break;
          }
        }
        if (wrap.hidden === show) {
          wrap.hidden = !show;
          changed = true;
        }
      });
      if (!changed) break;
    }
    // The "More options" disclosure shows while any field in it would:
    // one with no show_if always does, a conditional one when its wrap is
    // not hidden. Hiding it leaves its fields in the form, still submitted.
    scope.querySelectorAll("[data-opt-more]").forEach((more) => {
      const body = more.querySelector(".opt-more-body") || more;
      const visible = Array.from(body.querySelectorAll("input, select, textarea")).some((el) => {
        const wrap = el.closest("[data-show-if]");
        return !wrap || !more.contains(wrap) || !wrap.hidden;
      });
      more.hidden = !visible;
      // A count in its summary (the v2 editor) says how many show now.
      const count = more.querySelector("[data-opt-more-count]");
      const list = more.querySelector("[data-opt-more-list]");
      if (count && list)
        count.textContent = String(
          Array.from(list.children).filter((el) => !el.hidden && el.type !== "hidden").length
        );
    });
  }

  // "More options" (options marked ``advanced``): closed by default, left
  // open or closed as the person last had it (this browser), and opened
  // when a field inside fails validation or the URL's hash names one, so a
  // problem or a link never lands on something folded away.
  const OPT_MORE_KEY = "tesserae.optionsMore.open";

  function optMoreStored() {
    try {
      return window.localStorage.getItem(OPT_MORE_KEY) === "1";
    } catch {
      return false;
    }
  }

  function optMoreStore(open) {
    try {
      window.localStorage.setItem(OPT_MORE_KEY, open ? "1" : "0");
    } catch {
      /* storage blocked: the disclosure just starts closed next time */
    }
  }

  function openOptMore(more) {
    if (!more || more.open) return;
    more.dataset.optMoreAuto = "1";
    more.open = true;
  }

  function optMoreFromHash(root) {
    let id = "";
    try {
      id = decodeURIComponent((window.location.hash || "").slice(1));
    } catch {
      return;
    }
    if (!id) return;
    const target = document.getElementById(id);
    const more = target && target.closest("[data-opt-more]");
    if (!more || !root.contains(more)) return;
    openOptMore(more);
    target.scrollIntoView({ block: "center" });
  }

  function attachOptMore(root) {
    root.querySelectorAll("[data-opt-more]").forEach((more) => {
      if (more.dataset.optMoreBound) return;
      more.dataset.optMoreBound = "1";
      if (optMoreStored()) more.open = true;
      more.addEventListener("toggle", () => {
        // Opened for a validation error or a link: not the person's choice.
        if (more.dataset.optMoreAuto) {
          delete more.dataset.optMoreAuto;
          return;
        }
        optMoreStore(more.open);
      });
      // ``invalid`` does not bubble; capture it so the browser can focus and
      // flag the field once the disclosure around it is open.
      more.addEventListener("invalid", () => openOptMore(more), true);
    });
    optMoreFromHash(root);
    if (!document.documentElement.dataset.optMoreHash) {
      document.documentElement.dataset.optMoreHash = "1";
      window.addEventListener("hashchange", () => optMoreFromHash(document));
    }
  }

  function attachShowIf(root) {
    const scopes = new Set();
    root.querySelectorAll("[data-show-if], [data-opt-more]").forEach((wrap) => {
      scopes.add(wrap.closest("[data-opt-scope]") || wrap.parentElement);
    });
    attachOptMore(root);
    scopes.forEach((scope) => {
      if (!scope) return;
      applyShowIf(scope);
      if (scope.dataset.showIfBound) return;
      scope.dataset.showIfBound = "1";
      const update = () => applyShowIf(scope);
      scope.addEventListener("change", update);
      scope.addEventListener("input", update);
    });
  }

  // Multi-select checklists (e.g. the HA entity pickers): a client-side
  // filter box narrows the list, and a count shows how many are ticked.
  // The filter input has no name (never submitted) and stops its own
  // events from bubbling to the form so typing doesn't fire a preview.
  // Shared so both the grid editor (forms present at load) and the canvas
  // editor (forms injected into the config drawer after load) wire it the
  // same way (#130).
  function attachMultiSelect(root) {
    root.querySelectorAll("[data-multiselect]").forEach((ms) => {
      if (ms.dataset.msBound) return;
      ms.dataset.msBound = "1";
      const filter = ms.querySelector("[data-ms-filter]");
      const opts = Array.from(ms.querySelectorAll(".multiselect-opt"));
      const list = ms.querySelector("[data-ms-list]");
      const emptyEl = ms.querySelector("[data-ms-empty]");
      const countEl = ms.querySelector("[data-ms-count]");
      const orderStatus = ms.querySelector("[data-ms-order-status]");
      let dragged = null;
      let dragStartOrder = [];
      let pointerDrag = null;

      const inputFor = (row) => row && row.querySelector('input[type="checkbox"]');
      const rows = () => (list ? Array.from(list.querySelectorAll(".multiselect-opt")) : []);
      const selectedRows = () => rows().filter((row) => inputFor(row)?.checked);
      const selectedValues = () => selectedRows().map((row) => inputFor(row).value);
      const sameOrder = (a, b) => a.length === b.length && a.every((v, i) => v === b[i]);

      function firstUnchecked() {
        return rows().find((row) => !inputFor(row)?.checked) || emptyEl || null;
      }

      function announce(row) {
        if (!orderStatus || !row) return;
        const selected = selectedRows();
        const position = selected.indexOf(row) + 1;
        const label = row.querySelector(".multiselect-label")?.textContent.trim() || "Item";
        orderStatus.textContent = `${label}, priority ${position} of ${selected.length}`;
      }

      function emitOrderChange(row) {
        if (list) list.dispatchEvent(new Event("input", { bubbles: true }));
        announce(row);
      }

      // ``insertBefore`` on a row already in the list removes and re-inserts
      // it, which blurs whatever was focused inside it. (That's the whole
      // reason the DOM grew ``moveBefore``.) Without restoring focus an arrow
      // key steps an entry exactly once before focus falls through to the
      // page, and ticking a checkbox drops focus mid-list. Prefer the native
      // move where it exists, and put focus back where it isn't.
      const canMoveBefore = typeof Element.prototype.moveBefore === "function";
      function place(row, before) {
        if (!list || before === row) return;
        if (canMoveBefore) {
          try {
            list.moveBefore(row, before);
            return;
          } catch {
            // moveBefore throws if the node isn't already in this document;
            // insertBefore below handles it.
          }
        }
        const focused = document.activeElement;
        const restore = focused && row.contains(focused) ? focused : null;
        list.insertBefore(row, before);
        if (restore && restore.isConnected) restore.focus();
      }

      function partitionSelection() {
        if (!list) return;
        const ordered = rows();
        const checked = ordered.filter((row) => inputFor(row)?.checked);
        const unchecked = ordered.filter((row) => !inputFor(row)?.checked);
        [...checked, ...unchecked].forEach((row) => place(row, emptyEl || null));
      }

      function beginDrag(row) {
        if (!row || !inputFor(row)?.checked || (filter && filter.value.trim())) return false;
        dragged = row;
        dragStartOrder = selectedValues();
        row.classList.add("is-dragging");
        return true;
      }

      function reorderAt(clientY) {
        if (!dragged || !list) return;
        const peers = selectedRows().filter((row) => row !== dragged);
        const before = peers.find((row) => {
          const rect = row.getBoundingClientRect();
          return clientY < rect.top + rect.height / 2;
        });
        place(dragged, before || firstUnchecked());
      }

      function finishDrag() {
        if (!dragged) return;
        const row = dragged;
        row.classList.remove("is-dragging");
        dragged = null;
        if (!sameOrder(dragStartOrder, selectedValues())) emitOrderChange(row);
        dragStartOrder = [];
      }

      function moveWithKeyboard(row, key) {
        const selected = selectedRows();
        const current = selected.indexOf(row);
        if (current < 0 || selected.length < 2) return;
        let target = current;
        if (key === "ArrowUp") target -= 1;
        else if (key === "ArrowDown") target += 1;
        else if (key === "Home") target = 0;
        else if (key === "End") target = selected.length - 1;
        target = Math.max(0, Math.min(selected.length - 1, target));
        if (target === current) return;
        const reordered = selected.filter((item) => item !== row);
        reordered.splice(target, 0, row);
        reordered.forEach((item) => place(item, firstUnchecked()));
        emitOrderChange(row);
      }

      function updateSelection() {
        let count = 0;
        opts.forEach((row) => {
          const checked = inputFor(row).checked;
          // Chromium can leave :has(input:checked) stale when moveBefore moves the row.
          row.classList.toggle("is-selected", checked);
          if (checked) count += 1;
        });
        if (countEl) countEl.textContent = count ? `${count} selected` : "";
        // One pick has no order to change, so its handle stays out of the way.
        ms.classList.toggle("has-order", count > 1);
      }
      function applyFilter() {
        const q = (filter ? filter.value : "").trim().toLowerCase();
        let shown = 0;
        opts.forEach((o) => {
          const match = !q || (o.dataset.msText || "").indexOf(q) !== -1;
          o.hidden = !match;
          if (match) shown += 1;
        });
        ms.classList.toggle("is-filtering", Boolean(q));
        if (emptyEl) emptyEl.hidden = shown > 0;
      }

      // A long list is compact: closed, it shows only the picks; the search
      // box, its caret button or ArrowDown opens the whole list, and focus
      // leaving the picker (or Escape) closes it again.
      const compact = ms.hasAttribute("data-ms-compact");
      const toggle = ms.querySelector("[data-ms-toggle]");
      const visibleInputs = () =>
        rows()
          .filter((row) => row.offsetParent !== null)
          .map(inputFor)
          .filter(Boolean);
      function setOpen(open) {
        if (!compact || ms.classList.contains("is-open") === open) return;
        ms.classList.toggle("is-open", open);
        [filter, toggle].forEach((el) => el?.setAttribute("aria-expanded", String(open)));
        if (!open && filter && filter.value) {
          filter.value = "";
          applyFilter();
        }
        if (open && list) list.scrollTop = 0;
      }
      // Enter in the search box ticks the best match and clears the box for
      // the next one, as in a tag input.
      function pickFirstMatch() {
        const q = filter.value.trim().toLowerCase();
        const matches = opts.filter((row) => !row.hidden);
        const row =
          matches.find((r) => (r.dataset.msText || "") === q && !inputFor(r).checked) ||
          matches.find((r) => !inputFor(r).checked);
        if (!row) return;
        const box = inputFor(row);
        box.checked = true;
        box.dispatchEvent(new Event("input", { bubbles: true }));
        box.dispatchEvent(new Event("change", { bubbles: true }));
        filter.value = "";
        applyFilter();
      }
      if (filter) {
        // Keep filter keystrokes local, don't dirty the form or trigger
        // a preview POST (the filter isn't part of the saved value).
        ["input", "change", "keyup", "keydown"].forEach((evt) =>
          filter.addEventListener(evt, (e) => e.stopPropagation())
        );
        filter.addEventListener("input", () => {
          setOpen(true);
          applyFilter();
        });
        filter.addEventListener("focus", () => setOpen(true));
        filter.addEventListener("click", () => setOpen(true));
        filter.addEventListener("keydown", (ev) => {
          if (ev.key === "ArrowDown") {
            ev.preventDefault();
            setOpen(true);
            visibleInputs()[0]?.focus();
          } else if (ev.key === "Enter") {
            // Never submit the cell form from the search box.
            ev.preventDefault();
            if (filter.value.trim()) pickFirstMatch();
            else setOpen(!ms.classList.contains("is-open"));
          } else if (ev.key === "Escape" && (filter.value || ms.classList.contains("is-open"))) {
            ev.preventDefault();
            if (filter.value) {
              filter.value = "";
              applyFilter();
            } else {
              setOpen(false);
            }
          }
        });
      }
      if (compact) {
        if (toggle) {
          // Keep focus in the search box, so a click doesn't close the list
          // on its way to opening it.
          toggle.addEventListener("pointerdown", (ev) => ev.preventDefault());
          toggle.addEventListener("click", () => {
            const open = !ms.classList.contains("is-open");
            setOpen(open);
            if (open) filter?.focus();
          });
        }
        // Ticking a row with the pointer keeps focus where it was (the
        // search box, say), so Safari, which doesn't focus a clicked
        // checkbox, doesn't see focus leave and close the list under it.
        // The drag handle keeps its own pointer handling.
        list?.addEventListener("pointerdown", (ev) => {
          if (ms.classList.contains("is-open") && !ev.target.closest("[data-ms-drag]")) {
            ev.preventDefault();
          }
        });
        // Checked after the event: re-sorting the rows on a tick blurs the
        // row and puts focus back in the same task where moveBefore is
        // missing, and that mustn't count as leaving.
        ms.addEventListener("focusout", () => {
          setTimeout(() => {
            if (!ms.contains(document.activeElement)) setOpen(false);
          }, 0);
        });
        ms.addEventListener("keydown", (ev) => {
          const box = ev.target;
          if (!box.matches?.('.multiselect-opt input[type="checkbox"]')) return;
          if (ev.key === "Escape") {
            ev.preventDefault();
            filter?.focus();
            setOpen(false);
            return;
          }
          if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
          ev.preventDefault();
          const boxes = visibleInputs();
          const next = boxes.indexOf(box) + (ev.key === "ArrowDown" ? 1 : -1);
          if (next < 0) filter?.focus();
          else boxes[Math.min(next, boxes.length - 1)]?.focus();
        });
      }
      if (list) {
        list.addEventListener("dragover", (ev) => {
          if (!dragged) return;
          ev.preventDefault();
          if (ev.dataTransfer) ev.dataTransfer.dropEffect = "move";
          reorderAt(ev.clientY);
        });
        list.addEventListener("drop", (ev) => {
          if (!dragged) return;
          ev.preventDefault();
          reorderAt(ev.clientY);
          finishDrag();
        });

        opts.forEach((row) => {
          const handle = row.querySelector("[data-ms-drag]");
          if (!handle) return;
          handle.addEventListener("click", (ev) => {
            ev.preventDefault();
            ev.stopPropagation();
          });
          handle.addEventListener("dragstart", (ev) => {
            if (pointerDrag || !beginDrag(row)) {
              ev.preventDefault();
              return;
            }
            if (ev.dataTransfer) {
              ev.dataTransfer.effectAllowed = "move";
              ev.dataTransfer.setData("text/plain", inputFor(row).value);
            }
          });
          handle.addEventListener("dragend", finishDrag);
          handle.addEventListener("keydown", (ev) => {
            if (!["ArrowUp", "ArrowDown", "Home", "End"].includes(ev.key)) return;
            ev.preventDefault();
            moveWithKeyboard(row, ev.key);
          });

          // Native HTML drag handles mouse input. Pointer events cover touch
          // and pen input, where HTML drag-and-drop is not consistently
          // available across mobile browsers.
          handle.addEventListener("pointerdown", (ev) => {
            if (ev.pointerType === "mouse" || !inputFor(row)?.checked) return;
            if (filter && filter.value.trim()) return;
            pointerDrag = { id: ev.pointerId, row, startY: ev.clientY, moved: false };
            handle.setPointerCapture?.(ev.pointerId);
          });
          handle.addEventListener("pointermove", (ev) => {
            if (!pointerDrag || pointerDrag.id !== ev.pointerId) return;
            if (!pointerDrag.moved && Math.abs(ev.clientY - pointerDrag.startY) < 5) return;
            if (!pointerDrag.moved) {
              pointerDrag.moved = beginDrag(pointerDrag.row);
              if (!pointerDrag.moved) return;
            }
            ev.preventDefault();
            reorderAt(ev.clientY);
          });
          const endPointerDrag = (ev) => {
            if (!pointerDrag || pointerDrag.id !== ev.pointerId) return;
            if (pointerDrag.moved) finishDrag();
            handle.releasePointerCapture?.(ev.pointerId);
            pointerDrag = null;
          };
          handle.addEventListener("pointerup", endPointerDrag);
          handle.addEventListener("pointercancel", endPointerDrag);
        });
      }

      ms.addEventListener("change", (ev) => {
        if (!ev.target.matches?.('input[type="checkbox"]')) return;
        partitionSelection();
        updateSelection();
      });
      updateSelection();
    });
  }

  // Page scroll lock for overlays. Counted, so nested or re-opened overlays
  // never leave the page stuck; the scrollbar's width is added back as
  // padding so the layout does not shift. Every lock() needs one unlock().
  const scrollLock = { count: 0, padding: "" };
  function lockScroll() {
    const root = document.documentElement;
    if (scrollLock.count++ > 0) return;
    const bar = window.innerWidth - root.clientWidth;
    scrollLock.padding = root.style.paddingRight;
    if (bar > 0) {
      const base = parseFloat(getComputedStyle(root).paddingRight) || 0;
      root.style.paddingRight = base + bar + "px";
    }
    root.classList.add("scroll-locked");
  }
  function unlockScroll() {
    if (scrollLock.count === 0 || --scrollLock.count > 0) return;
    const root = document.documentElement;
    root.classList.remove("scroll-locked");
    root.style.paddingRight = scrollLock.padding;
  }
  window.TesseraeScrollLock = { lock: lockScroll, unlock: unlockScroll };

  // Lightbox, delegated click handler that intercepts any
  // `<a data-lightbox href="...">` and shows the image in an in-page
  // overlay instead of a new tab. The image opens fit to the screen;
  // clicking it toggles a full-size view that pans inside the overlay.
  // ESC or (in the fit view) a backdrop click closes.
  function attachLightbox() {
    if (document.body.dataset.lightboxBound) return;
    document.body.dataset.lightboxBound = "1";

    let current = null;

    function close() {
      const overlay = current;
      if (!overlay) return;
      current = null;
      if (window.TesseraeMorph) window.TesseraeMorph.remove(overlay);
      else overlay.remove();
      unlockScroll();
    }

    function open(src, label, source) {
      close();
      const overlay = document.createElement("div");
      overlay.className = "lightbox";
      overlay.setAttribute("role", "dialog");
      overlay.setAttribute("aria-modal", "true");
      if (label) overlay.setAttribute("aria-label", label);
      overlay.innerHTML =
        '<button type="button" class="lightbox-close" aria-label="Close">' +
        '<i class="ph ph-x" aria-hidden="true"></i></button>' +
        '<img class="lightbox-img" alt="" tabindex="0" role="button" />';
      const img = overlay.querySelector(".lightbox-img");
      img.src = src;
      if (label) img.alt = label;
      // Only an image that fit-to-screen shrinks has a larger view to show.
      const fitsNaturally = () =>
        img.naturalWidth <= img.clientWidth + 1 && img.naturalHeight <= img.clientHeight + 1;
      const markZoomable = () => {
        if (overlay.classList.contains("is-large")) return;
        overlay.classList.toggle("is-zoomable", !fitsNaturally());
      };
      const toggle = () => {
        if (overlay.classList.contains("is-large")) {
          overlay.classList.remove("is-large");
          overlay.scrollTo(0, 0);
          markZoomable();
        } else if (!fitsNaturally()) {
          overlay.classList.add("is-large");
        }
      };
      img.addEventListener("load", markZoomable);
      img.addEventListener("click", toggle);
      img.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter" && ev.key !== " ") return;
        ev.preventDefault();
        toggle();
      });
      overlay.addEventListener("click", (ev) => {
        // Backdrop click closes in the fit view only; the image toggles.
        const backdrop = ev.target === overlay && !overlay.classList.contains("is-large");
        if (backdrop || ev.target.closest(".lightbox-close")) close();
      });
      const color = source && source.closest("[data-gamut]");
      if (color) {
        img.dataset.gamut = color.dataset.gamut;
        img.dataset.greyLevels = color.dataset.greyLevels;
      }
      document.body.appendChild(overlay);
      current = overlay;
      lockScroll();
      img.focus({ preventScroll: true });
    }

    document.addEventListener("click", (ev) => {
      const a = ev.target.closest && ev.target.closest("a[data-lightbox]");
      if (!a) return;
      ev.preventDefault();
      const src = a.getAttribute("href");
      if (!src) return;
      const img = a.querySelector("img");
      open(src, (img && img.alt) || a.getAttribute("aria-label") || "", a);
    });

    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") close();
    });
  }

  // ----- Location search ---------------------------------------------
  //
  // Wires up the ``location_search`` cell option type: a text input with
  // debounced autocomplete against Open-Meteo's free geocoding endpoint
  // (no API key, CC-BY licensed, same provider as Tesserae's weather
  // data). On select, the chosen result writes JSON into a hidden input
  // so the form-submit flow demuxes it like any other field.
  //
  // The Open-Meteo response shape:
  //   { results: [
  //       { id, name, latitude, longitude, country, admin1, admin2, ... }
  //   ]}
  // We keep only ``{name, country, admin1, latitude, longitude}`` plus
  // an optional IANA ``timezone`` server side, see ``_coerce_cell_option`` in app/page_routes.py.
  function attachLocationSearch(root) {
    const fields = root.querySelectorAll("[data-location-search]:not([data-location-bound])");
    fields.forEach((field) => {
      field.dataset.locationBound = "1";
      const display = field.querySelector("[data-location-display]");
      const storage = field.querySelector("[data-location-storage]");
      const results = field.querySelector("[data-location-results]");
      const clearBtn = field.querySelector("[data-location-clear]");
      if (!display || !storage || !results) return;

      let timer = null;
      let lastQuery = "";

      function hideResults() {
        results.hidden = true;
        results.innerHTML = "";
      }

      function fireChange() {
        // editor.js wires both ``input`` and ``change`` listeners on the
        // form; the input listener gates immediate preview updates while
        // ``change`` is the autosave commit point. Dispatching both
        // covers either pathway, important because the storage element
        // is a hidden input (which doesn't have a natural blur event)
        // so the ``change`` listener path is the only "settled" signal
        // the editor sees from us. Both events bubble so the form-level
        // listener catches them.
        storage.dispatchEvent(new Event("input", { bubbles: true }));
        storage.dispatchEvent(new Event("change", { bubbles: true }));
      }

      function renderPill(loc) {
        // Remove any existing pill so we don't end up with two.
        const existing = field.querySelector("[data-location-pill]");
        if (existing) existing.remove();
        if (!loc) return;
        const pill = document.createElement("div");
        pill.className = "location-search-pill";
        pill.dataset.locationPill = "1";
        const parts = [loc.name];
        if (loc.admin1 && loc.admin1 !== loc.name) parts.push(loc.admin1);
        if (loc.country) parts.push(loc.country);
        let coords =
          typeof loc.latitude === "number" && typeof loc.longitude === "number"
            ? loc.latitude.toFixed(4) + ", " + loc.longitude.toFixed(4)
            : "";
        // A coordinate pick (issue #302) names itself after its coords;
        // showing them twice in the pill reads as a glitch.
        if (coords === loc.name) coords = "";
        pill.innerHTML =
          '<i class="ph-bold ph-map-pin location-search-pill-icon" aria-hidden="true"></i>' +
          '<div class="location-search-pill-body">' +
          '<span class="location-search-pill-name">' +
          _escapeHtml(parts.join(", ")) +
          "</span>" +
          (coords
            ? '<span class="location-search-pill-coords">' + _escapeHtml(coords) + "</span>"
            : "") +
          "</div>";
        field.appendChild(pill);
      }

      function setInputState(isSet) {
        const inputBox = field.querySelector(".location-search-input");
        if (!inputBox) return;
        inputBox.classList.toggle("is-set", isSet);
        // Show/hide the clear button to match the state. Created on
        // demand if it doesn't exist yet (fresh cells render without
        // it since there's nothing to clear).
        let clr = inputBox.querySelector("[data-location-clear]");
        if (isSet && !clr) {
          clr = document.createElement("button");
          clr.type = "button";
          clr.className = "location-search-clear";
          clr.dataset.locationClear = "1";
          clr.title = "Clear";
          clr.setAttribute("aria-label", "Clear location");
          clr.innerHTML = '<i class="ph ph-x" aria-hidden="true"></i>';
          clr.addEventListener("click", clearLocation);
          inputBox.appendChild(clr);
        } else if (!isSet && clr) {
          clr.remove();
        }
      }

      function selectResult(loc) {
        storage.value = JSON.stringify(loc);
        display.value = loc.name || "";
        // Auto-fill the sibling Label input in the same form with the
        // picked city's name. The user can then edit it for a custom
        // display ("Home" instead of "Berlin"); on a subsequent
        // location pick we'll overwrite again, which is the simpler-
        // to-explain shape than tracking a per-input "user has
        // edited" flag.
        const form = field.closest("form");
        const labelInput = form ? form.querySelector('[name="opt_label"]') : null;
        if (labelInput && "value" in labelInput) {
          labelInput.value = loc.name || "";
        }
        renderPill(loc);
        setInputState(true);
        hideResults();
        // ``tesseraeForcePreview`` bypasses the patch-path fingerprint
        // cache that was eating the location-pick re-render
        // (re-fetching weather with the same units produced
        // byte-identical ``data``, so even though ``options`` changed
        // the iframe's per-cell fingerprint check decided to skip
        // the render). Force a full iframe reload instead, which is
        // exactly what the user observed when they nudged units to
        // C/F manually.
        if (typeof window.tesseraeForcePreview === "function") {
          window.tesseraeForcePreview();
        } else if (typeof window.tesseraeSchedulePreview === "function") {
          window.tesseraeSchedulePreview();
        } else {
          fireChange();
        }
      }

      function clearLocation() {
        storage.value = "";
        display.value = "";
        renderPill(null);
        setInputState(false);
        hideResults();
        lastQuery = "";
        if (typeof window.tesseraeForcePreview === "function") {
          window.tesseraeForcePreview();
        } else if (typeof window.tesseraeSchedulePreview === "function") {
          window.tesseraeSchedulePreview();
        } else {
          fireChange();
        }
      }

      async function search(query) {
        if (!query || query.length < 2) {
          hideResults();
          return;
        }
        if (query === lastQuery) return;
        lastQuery = query;
        // A pasted "lat, lon" pair (issue #302) never matches the name
        // search, so offer it straight as a pick, no network round trip.
        // Mirrors ``_parse_lat_lon`` in app/composer.py, which accepts
        // the same shape for string locations set over MCP.
        const coords = _coordsResult(query);
        if (coords) {
          renderResults([coords]);
          return;
        }
        try {
          const url = new URL("https://geocoding-api.open-meteo.com/v1/search");
          url.searchParams.set("name", query);
          url.searchParams.set("count", "5");
          url.searchParams.set("language", "en");
          url.searchParams.set("format", "json");
          const resp = await fetch(url, { credentials: "omit" });
          if (!resp.ok) {
            hideResults();
            return;
          }
          const data = await resp.json();
          renderResults((data && data.results) || []);
        } catch (err) {
          // Network-level fail: silently hide rather than show a
          // confusing error. The user just keeps typing.
          console.warn("[location_search] geocoding fetch failed:", err);
          hideResults();
        }
      }

      // Paint a batch of results (Open-Meteo rows, or the single
      // synthetic coordinate row). Each row may carry ``_label`` /
      // ``_icon`` presentation overrides, which selection strips.
      function renderResults(list) {
        if (!list.length) {
          results.innerHTML = '<li class="location-search-empty">No matches.</li>';
          results.hidden = false;
          return;
        }
        results.innerHTML = list
          .map((r, i) => {
            // Use index-based id so we can read the chosen result back
            // out of ``list`` on click without re-parsing.
            const parts = [r.name];
            if (r.admin1 && r.admin1 !== r.name) parts.push(r.admin1);
            if (r.country) parts.push(r.country);
            const label = r._label || parts.join(", ");
            const icon = r._icon || "ph-map-pin";
            return (
              '<li class="location-search-result" tabindex="0" data-idx="' +
              i +
              '">' +
              '<i class="ph ' +
              icon +
              '" aria-hidden="true"></i>' +
              '<span class="location-search-result-label">' +
              _escapeHtml(label) +
              "</span>" +
              "</li>"
            );
          })
          .join("");
        results.hidden = false;
        // Pre-bind click handlers, scoped to this batch of results so
        // a stale list doesn't fire selectResult against the wrong list.
        results.querySelectorAll("[data-idx]").forEach((row) => {
          row.addEventListener("click", () => {
            const i = parseInt(row.dataset.idx || "0", 10);
            const r = list[i];
            if (!r) return;
            const picked = {
              name: r.name,
              country: r.country || "",
              admin1: r.admin1 || "",
              latitude: r.latitude,
              longitude: r.longitude,
            };
            // The geocoder's IANA zone for the place, so widgets can
            // show the location's own time (#351). Pasted coordinates
            // have none and leave it absent.
            if (typeof r.timezone === "string" && r.timezone) {
              picked.timezone = r.timezone;
            }
            selectResult(picked);
          });
          row.addEventListener("keydown", (ev) => {
            if (ev.key === "Enter") {
              ev.preventDefault();
              row.click();
            }
          });
        });
      }

      display.addEventListener("input", () => {
        clearTimeout(timer);
        const q = display.value.trim();
        timer = setTimeout(() => search(q), 300);
      });

      display.addEventListener("keydown", (ev) => {
        if (ev.key !== "Enter") return;
        // Paste-then-Enter inside the debounce window: pick the pair
        // straight away rather than submitting the form around it.
        const coords = _coordsResult(display.value.trim());
        if (coords) {
          ev.preventDefault();
          clearTimeout(timer);
          selectResult({
            name: coords.name,
            country: "",
            admin1: "",
            latitude: coords.latitude,
            longitude: coords.longitude,
          });
          return;
        }
        // Otherwise Enter takes the top visible suggestion.
        const first = results.hidden ? null : results.querySelector("[data-idx]");
        if (first) {
          ev.preventDefault();
          first.click();
        }
      });

      display.addEventListener("blur", () => {
        // Delay so a click on a result row registers before the dropdown
        // hides. 200ms matches the typical click latency.
        setTimeout(hideResults, 200);
      });

      display.addEventListener("focus", () => {
        if (results.innerHTML) results.hidden = false;
      });

      if (clearBtn) {
        clearBtn.addEventListener("click", clearLocation);
      }
    });
  }

  // ``"-37.85, 144.94"`` (comma or whitespace separated, in range) as a
  // synthetic search result named after its own coordinates; null for
  // anything else so the caller falls through to the name search.
  function _coordsResult(text) {
    const m = /^\s*([+-]?\d+(?:\.\d+)?)\s*(?:,|\s)\s*([+-]?\d+(?:\.\d+)?)\s*$/.exec(text || "");
    if (!m) return null;
    const lat = parseFloat(m[1]);
    const lon = parseFloat(m[2]);
    if (!(lat >= -90 && lat <= 90 && lon >= -180 && lon <= 180)) return null;
    const name = lat.toFixed(4) + ", " + lon.toFixed(4);
    return {
      name: name,
      latitude: lat,
      longitude: lon,
      _label: "Use coordinates " + name,
      _icon: "ph-crosshair",
    };
  }

  function _escapeHtml(s) {
    return String(s)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  // Initial attach on DOMContentLoaded; re-attach when the editor reloads
  // its preview iframe (a side-effect of a save).
  function init() {
    attachSliders(document);
    attachPreviewFit(document);
    attachSendFitPreview(document);
    attachPresetNumbers(document);
    attachTextareaPresets(document);
    attachLocationSearch(document);
    attachMultiSelect(document);
    attachShowIf(document);
    attachLightbox();
    publishTopbarHeight();
  }

  // The topbar is sticky at top: 0, and its nav wraps onto a second row
  // between roughly 900px and 1100px wide, so anything that has to clear
  // it -- a sticky sub-nav, the scroll-margin an anchored section lands
  // on -- can't use a fixed number (#326). Publish the measured height as
  // --t-topbar-h and keep it current as the bar reflows.
  function publishTopbarHeight() {
    const bar = document.querySelector(".topbar");
    if (!bar) return;
    const publish = () => {
      // In the Paper design the bar is a fixed left sidebar on desktop:
      // nothing sits under it at the top, so there is no height to clear.
      const sidebar = getComputedStyle(bar).position === "fixed";
      document.documentElement.style.setProperty(
        "--t-topbar-h",
        sidebar ? "0px" : Math.round(bar.getBoundingClientRect().height) + "px"
      );
    };
    publish();
    if (window.ResizeObserver) {
      new ResizeObserver(publish).observe(bar);
    } else {
      window.addEventListener("resize", publish);
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }

  // The picture picker (a select whose choices carry an ``image``, drawn by
  // select_field): a row with the chosen picture that opens a grid. Bound
  // once on the document, so a form the editor injects later works with no
  // attach call. The hidden native select holds the value; choosing sets it
  // and fires change and input on it, as a person picking from it would.
  (function bindPicturePicker() {
    const fieldOf = (el) => el && el.closest("[data-pic-select]");
    const native = (f) => f.querySelector("[data-pic-native]");
    const pop = (f) => f.querySelector("[data-pic-pop]");
    const trigger = (f) => f.querySelector("[data-pic-trigger]");
    const boxOf = (o) => o.closest(".pic-cell") || o;
    const visibleOpts = (f) =>
      Array.from(f.querySelectorAll(".pic-opt")).filter((o) => !boxOf(o).hidden);
    // a choice the widget marked disabled is shown, with its reason, never chosen
    const isOff = (o) => o.getAttribute("aria-disabled") === "true";

    function sync(f) {
      const sel = native(f);
      if (!sel) return;
      let chosen = null;
      f.querySelectorAll(".pic-opt").forEach((o) => {
        const on = o.dataset.picValue === sel.value;
        o.setAttribute("aria-selected", on ? "true" : "false");
        if (on) chosen = o;
      });
      const opt = sel.options[sel.selectedIndex];
      const label = f.querySelector("[data-pic-current-label]");
      if (label) label.textContent = opt ? opt.textContent : "";
      const trig = trigger(f);
      if (trig) trig.classList.toggle("is-unavailable", !!(chosen && isOff(chosen)));
      const thumb = f.querySelector("[data-pic-current-thumb]");
      if (thumb) {
        const src = chosen && chosen.dataset.picImage;
        thumb.classList.toggle("is-blank", !src);
        thumb.innerHTML = src ? `<img src="${_escapeHtml(src)}" alt="" decoding="async">` : "";
      }
    }
    function open(f) {
      document.querySelectorAll("[data-pic-select].is-open").forEach((o) => o !== f && close(o));
      const p = pop(f);
      if (!p) return;
      sync(f);
      p.hidden = false;
      f.classList.add("is-open");
      trigger(f).setAttribute("aria-expanded", "true");
      const on = f.querySelector('.pic-opt[aria-selected="true"]') || visibleOpts(f)[0];
      if (on) {
        on.scrollIntoView({ block: "nearest" });
        on.focus({ preventScroll: true });
      }
    }
    function close(f, refocus) {
      const p = pop(f);
      if (!p || p.hidden) return;
      p.hidden = true;
      f.classList.remove("is-open");
      trigger(f).setAttribute("aria-expanded", "false");
      const q = f.querySelector("[data-pic-filter]");
      if (q && q.value) {
        q.value = "";
        filter(f, "");
      }
      if (refocus) trigger(f).focus();
    }
    function choose(f, o) {
      const sel = native(f);
      if (!sel || isOff(o)) return;
      if (sel.value !== o.dataset.picValue) {
        sel.value = o.dataset.picValue;
        sel.dispatchEvent(new Event("input", { bubbles: true }));
        sel.dispatchEvent(new Event("change", { bubbles: true }));
      }
      sync(f);
      close(f, true);
    }
    function filter(f, text) {
      const q = text.trim().toLowerCase();
      let shown = 0;
      f.querySelectorAll(".pic-opt").forEach((o) => {
        const hit = !q || o.textContent.toLowerCase().includes(q);
        boxOf(o).hidden = !hit;
        if (hit) shown += 1;
      });
      // a group heading shows while one of its pictures does
      f.querySelectorAll("[data-pic-group]").forEach((g) => {
        let n = g.nextElementSibling;
        let any = false;
        while (n && !n.hasAttribute("data-pic-group")) {
          if (!n.hidden) any = true;
          n = n.nextElementSibling;
        }
        g.hidden = !any;
      });
      const empty = f.querySelector("[data-pic-empty]");
      if (empty) empty.hidden = shown > 0;
    }

    // The enlarged view: one picture big, with its name, the ones before and
    // after it (the pictured choices the filter leaves), and a button that
    // chooses it. It sits over everything, the editor's drawer included.
    let view = null;
    function closeView() {
      if (!view) return;
      const back = view.back;
      view.el.remove();
      view = null;
      if (back && back.isConnected) back.focus();
    }
    function showView(f, o, back) {
      const pics = visibleOpts(f).filter((x) => x.dataset.picLarge);
      if (!pics.length) return;
      if (!view) {
        const el = document.createElement("div");
        el.className = "pic-view";
        el.setAttribute("role", "dialog");
        el.setAttribute("aria-modal", "true");
        el.innerHTML =
          '<div class="pic-view-box">' +
          '<button type="button" class="pic-view-close" data-pv-close aria-label="Close"><i class="ph ph-x" aria-hidden="true"></i></button>' +
          '<figure class="pic-view-fig"><img alt="" data-pv-img><figcaption><b data-pv-name></b><span data-pv-pos></span></figcaption></figure>' +
          '<div class="pic-view-bar">' +
          '<button type="button" class="pic-view-step" data-pv-step="-1" aria-label="Previous"><i class="ph ph-caret-left" aria-hidden="true"></i></button>' +
          '<button type="button" class="primary pic-view-use" data-pv-use>Choose</button>' +
          '<button type="button" class="pic-view-step" data-pv-step="1" aria-label="Next"><i class="ph ph-caret-right" aria-hidden="true"></i></button>' +
          "</div></div>";
        document.body.appendChild(el);
        view = { el, f, back, at: 0, pics };
      }
      view.f = f;
      view.pics = pics;
      view.at = Math.max(0, pics.indexOf(o));
      if (back) view.back = back;
      paintView();
      view.el.querySelector("[data-pv-use]").focus();
    }
    function paintView() {
      const o = view.pics[view.at];
      const name = o.querySelector("span") ? o.querySelector("span").textContent : "";
      const img = view.el.querySelector("[data-pv-img]");
      img.src = o.dataset.picLarge;
      img.alt = name;
      view.el.setAttribute("aria-label", name);
      view.el.querySelector("[data-pv-name]").textContent = name;
      const use = view.el.querySelector("[data-pv-use]");
      const chosen = o.getAttribute("aria-selected") === "true";
      const off = isOff(o);
      use.textContent = chosen ? "Chosen" : off ? "Not available" : "Choose";
      use.disabled = chosen || off;
      const why = o.dataset.picWhy || (off ? "Not available here" : "");
      view.el.querySelector("[data-pv-pos]").textContent =
        `${view.at + 1} of ${view.pics.length}` + (why ? ` · ${why}` : "");
      // the one after is fetched ahead, so stepping is instant
      const next = view.pics[(view.at + 1) % view.pics.length];
      if (next && next !== o) new Image().src = next.dataset.picLarge;
    }
    function stepView(d) {
      view.at = (view.at + d + view.pics.length) % view.pics.length;
      paintView();
    }

    document.addEventListener("click", (ev) => {
      const t = ev.target;
      if (view && t.closest) {
        if (t.closest("[data-pv-close]") || t === view.el) return closeView();
        const st = t.closest("[data-pv-step]");
        if (st) return stepView(Number(st.dataset.pvStep));
        if (t.closest("[data-pv-use]")) {
          const f = view.f;
          const o = view.pics[view.at];
          view.back = null;
          closeView();
          return choose(f, o);
        }
        if (view.el.contains(t)) return;
      }
      const zoom = t.closest && t.closest("[data-pic-zoom]");
      if (zoom) {
        const cell = zoom.closest(".pic-cell");
        showView(fieldOf(zoom), cell.querySelector(".pic-opt"), zoom);
        return;
      }
      const trig = t.closest && t.closest("[data-pic-trigger]");
      if (trig) {
        const f = fieldOf(trig);
        if (f.classList.contains("is-open")) close(f);
        else open(f);
        return;
      }
      const o = t.closest && t.closest("[data-pic-select] .pic-opt");
      if (o) {
        choose(fieldOf(o), o);
        return;
      }
      document.querySelectorAll("[data-pic-select].is-open").forEach((f) => {
        if (!f.contains(t)) close(f);
      });
    });
    document.addEventListener("input", (ev) => {
      if (ev.target.matches && ev.target.matches("[data-pic-filter]"))
        filter(fieldOf(ev.target), ev.target.value);
    });
    // a value set from elsewhere (a reset, a preset) shows on the row
    document.addEventListener("change", (ev) => {
      if (ev.target.matches && ev.target.matches("[data-pic-native]")) sync(fieldOf(ev.target));
    });
    document.addEventListener("keydown", (ev) => {
      if (view) {
        if (ev.key === "Escape") {
          ev.preventDefault();
          ev.stopPropagation();
          closeView();
        } else if (ev.key === "ArrowLeft" || ev.key === "ArrowRight") {
          ev.preventDefault();
          stepView(ev.key === "ArrowLeft" ? -1 : 1);
        } else if (ev.key === "Tab") {
          // keep the focus inside the view while it is open
          const items = Array.from(view.el.querySelectorAll("button:not([disabled])"));
          const i = items.indexOf(document.activeElement);
          const j = ev.shiftKey
            ? i <= 0
              ? items.length - 1
              : i - 1
            : i === items.length - 1
              ? 0
              : i + 1;
          ev.preventDefault();
          items[j].focus();
        }
        return;
      }
      const f = fieldOf(ev.target);
      if (!f || !f.classList.contains("is-open")) return;
      if (ev.key === "Escape") {
        ev.preventDefault();
        close(f, true);
        return;
      }
      const opts = visibleOpts(f);
      const at = opts.indexOf(ev.target);
      if (ev.key === "Enter" && ev.target.matches("[data-pic-filter]") && opts.length) {
        ev.preventDefault();
        const first = opts.find((o) => !isOff(o));
        if (first) choose(f, first);
        return;
      }
      const grid = f.querySelector(".pic-grid");
      const cols = grid ? getComputedStyle(grid).gridTemplateColumns.split(" ").length : 1;
      const step = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: cols, ArrowUp: -cols }[ev.key];
      if (step && at >= 0) {
        ev.preventDefault();
        const next = opts[Math.max(0, Math.min(opts.length - 1, at + step))];
        if (next) next.focus();
      } else if (ev.key === "ArrowDown" && ev.target.matches("[data-pic-filter]") && opts.length) {
        ev.preventDefault();
        opts[0].focus();
      }
    });
  })();

  // A select whose saved value is a disabled choice keeps it (selected and
  // submitted) with a warning under the field. Once something else is picked
  // the warning goes and the disabled choice can't be picked back.
  document.addEventListener("change", (ev) => {
    const sel = ev.target;
    if (!(sel instanceof HTMLSelectElement)) return;
    const field = sel.closest(".field");
    const warn = field && field.querySelector("[data-choice-warn]");
    if (!warn) return;
    const opt = sel.options[sel.selectedIndex];
    const off = !!(opt && opt.hasAttribute("data-choice-disabled"));
    warn.hidden = !off;
    if (!off) {
      sel.querySelectorAll("option[data-choice-disabled]").forEach((o) => {
        o.disabled = true;
      });
    }
  });

  // A clock time in the app's style (window.TESSERAE_TIME_CYCLE, from the
  // locale): "3:48 PM" / "15:48"; whole hours drop ":00" in 12-hour ("11 PM"),
  // a narrow no-break space before AM/PM. Mirrors clock_of() in
  // app/clock_text.py (and clock() in app/lineups_view.py); change them
  // together. Display only: inputs and saved values stay 24-hour.
  const MONTHS = [
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
  ];
  function clockTime(value, opts) {
    const d =
      value instanceof Date
        ? value
        : new Date(typeof value === "number" && value < 1e12 ? value * 1000 : value);
    if (Number.isNaN(d.getTime())) return "";
    const o = opts || {};
    const pad = (n) => String(n).padStart(2, "0");
    const h = d.getHours();
    const m = d.getMinutes();
    let label;
    if (window.TESSERAE_TIME_CYCLE === "h12") {
      const hm = o.seconds || m ? `${h % 12 || 12}:${pad(m)}` : String(h % 12 || 12);
      label = `${o.seconds ? `${hm}:${pad(d.getSeconds())}` : hm}\u202f${h < 12 ? "AM" : "PM"}`;
    } else {
      label = `${pad(h)}:${pad(m)}${o.seconds ? ":" + pad(d.getSeconds()) : ""}`;
    }
    return o.date ? `${MONTHS[d.getMonth()]} ${d.getDate()} ${label}` : label;
  }

  // Observe future additions (the page editor swaps cell forms in/out on
  // plugin change). Skipping mutation observer for now since editor.js
  // currently full-reloads on plugin change, re-init isn't needed mid-page.
  window.tesseraeComponents = {
    attachSliders,
    attachPreviewFit,
    attachSendFitPreview,
    attachPresetNumbers,
    attachLocationSearch,
    attachMultiSelect,
    attachShowIf,
    fitPreview,
    clockTime,
  };
})();

// The canvas drawer and dashboard editor both replace form fragments live.
// A connected element picks up new fields without rebinding the whole page.
if (window.customElements && !customElements.get("tesserae-map")) {
  customElements.define(
    "tesserae-map",
    class extends HTMLElement {
      connectedCallback() {
        if (this.bound) return;
        const storage = this.querySelector("input[type=hidden]");
        if (!storage) return;
        this.bound = true;
        const pairs = this.querySelector("[data-pairs]");
        const add = this.querySelector("[data-add-pair]");
        const warning = this.querySelector('[role="alert"]');
        const choices = JSON.parse(this.dataset.choices).filter((c) => c.value);
        const sync = () => {
          const map = Object.create(null);
          let problem = "";
          for (const row of pairs.children) {
            const [key, value] = row.children;
            const k = key.value.trim();
            const error = !k ? "Enter a key." : k in map ? "Each key must be unique." : "";
            key.setCustomValidity(error);
            key.setAttribute("aria-invalid", String(!!error));
            problem = problem || error;
            map[k] = value.value;
          }
          warning.textContent = problem;
          if (problem) return;
          const encoded = JSON.stringify(map);
          if (encoded === storage.value) return;
          storage.value = encoded;
          storage.dispatchEvent(new Event("change", { bubbles: true }));
        };

        const insert = (k, v) => {
          const row = document.createElement("div");
          const key = document.createElement(choices.length ? "select" : "input");
          key.setAttribute("aria-label", "Key");
          if (choices.length) {
            key.add(new Option("Choose a key", ""));
            for (const choice of choices) {
              const option = new Option(choice.label, choice.value);
              option.disabled = !!choice.disabled;
              key.add(option);
            }
            if (k && !choices.some((c) => c.value === k)) key.add(new Option(k, k));
          } else {
            key.type = "text";
            key.placeholder = "Key";
          }
          key.value = k;
          const value = document.createElement("input");
          value.type = "text";
          value.placeholder = "Value";
          value.setAttribute("aria-label", "Value");
          value.value = v;
          const remove = document.createElement("button");
          remove.type = "button";
          remove.className = "btn-ghost";
          remove.textContent = "Remove";
          remove.addEventListener("click", () => {
            row.remove();
            sync();
            add.focus();
          });
          row.append(key, value, remove);
          pairs.appendChild(row);
          return key;
        };
        pairs.replaceChildren();
        for (const [key, value] of Object.entries(JSON.parse(storage.value))) insert(key, value);
        pairs.addEventListener("change", sync);
        add.addEventListener("click", () => insert("", "").focus());
      }
    }
  );
}
