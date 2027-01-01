/* Panels canvas editor (issue #60).
 *
 * A freeform canvas of REAL widget renders. Each element is a widget instance
 * rendered as one of its fragments (ctx.fragment); the editor mounts the
 * widget's own client.js into a shadow root so what you place is what the
 * panel paints. Drag a widget/fragment from the palette, select, move, resize,
 * group, align, configure per-element options, undo, autosave, and Send.
 *
 * Selection is a Set of element ids: single-click selects one, Shift-click
 * toggles, a marquee drag selects intersecting elements, grouped elements
 * select as a unit, and dragging any selected element moves the set. In-flight
 * drag/resize mutates the DOM node directly and commits on pointer-up. Mounted
 * widget shadows are cached by fingerprint so unchanged elements aren't
 * re-rendered on every repaint. Plain vanilla JS, no build step.
 */
(function () {
  "use strict";

  var GRID = 4; // snap step; e-ink quantization is cleaner on 4px bounds.
  var MIN = 14; // minimum element size, px.
  var HIST_CAP = 80;
  var HANDLES = ["tl", "tm", "tr", "rm", "br", "bm", "bl", "lm"];
  var SIZE_THRESHOLDS = [
    { size: "xs", max: 200 },
    { size: "sm", max: 400 },
    { size: "md", max: 700 },
  ];
  var DEFAULT_FONT = 'system-ui, -apple-system, "Segoe UI", Roboto, sans-serif';

  // Static decoration primitives offered in the palette.
  var DECOS = [
    { kind: "text", label: "Text", icon: "ph-text-t", w: 180, h: 44 },
    { kind: "rect", label: "Rectangle", icon: "ph-square", w: 140, h: 90 },
    { kind: "ellipse", label: "Circle", icon: "ph-circle", w: 100, h: 100 },
    { kind: "line", label: "Line", icon: "ph-minus", w: 180, h: 16 },
    { kind: "icon", label: "Icon", icon: "ph-star", w: 72, h: 72 },
    // ``short`` is the Add tile's label where the full one doesn't fit a
    // half-width tile; the full label is the tooltip and the drag ghost.
    { kind: "data", label: "Data value", short: "Data", icon: "ph-chart-line", w: 160, h: 80 },
    { kind: "html", label: "Custom HTML", short: "HTML", icon: "ph-code", w: 200, h: 120 },
    {
      kind: "code",
      label: "Code (data)",
      short: "Code",
      icon: "ph-brackets-curly",
      w: 220,
      h: 140,
    },
    { kind: "svg", label: "SVG", icon: "ph-bezier-curve", w: 120, h: 120 },
    {
      kind: "hotspot",
      label: "Touch region",
      short: "Touch area",
      icon: "ph-hand-tap",
      w: 160,
      h: 120,
    },
    // Touch-v3 primitives: the firmware draws the control on-device; the editor
    // reserves + previews it, matching primitives.json geometry.
    { kind: "button", label: "Button", icon: "ph-hand-tap", w: 180, h: 80 },
    { kind: "switch", label: "Switch", icon: "ph-toggle-left", w: 160, h: 72 },
    { kind: "slider", label: "Slider", icon: "ph-faders-horizontal", w: 300, h: 64 },
    { kind: "stepper", label: "Stepper", icon: "ph-plus-minus", w: 180, h: 72 },
  ];
  // Base colour palette: Spectra semantic tokens (follow the theme) offered
  // alongside a native colour picker.
  var INKS = [
    "var(--text-primary)",
    "var(--bg)",
    "var(--surface-sunken)",
    "var(--accent-1)",
    "var(--accent-2)",
    "var(--accent-3)",
    "var(--accent-4)",
    "var(--accent-5)",
    "var(--accent-6)",
  ];

  function $(id) {
    return document.getElementById(id);
  }
  function el(tag, cls, html) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html != null) n.innerHTML = html;
    return n;
  }
  var snapEnabled = true;
  function snap(v) {
    if (!snapEnabled) return Math.round(v);
    return Math.round(v / GRID) * GRID;
  }
  function clamp(v, lo, hi) {
    return v < lo ? lo : v > hi ? hi : v;
  }
  // Elements may sit partly off the panel (the artboard clips), but must keep at
  // least this many px on-canvas so they stay grabbable / findable.
  var MIN_ONSCREEN = 24;
  function clampX(x, w) {
    return clamp(x, MIN_ONSCREEN - w, S.doc.w - MIN_ONSCREEN);
  }
  function clampY(y, h) {
    return clamp(y, MIN_ONSCREEN - h, S.doc.h - MIN_ONSCREEN);
  }
  function uid() {
    return "el_" + Math.random().toString(36).slice(2, 8) + Date.now().toString(36).slice(-3);
  }
  function clone(v) {
    return JSON.parse(JSON.stringify(v));
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c];
    });
  }
  function resolveSize(w, h) {
    var longer = Math.max(w, h);
    for (var i = 0; i < SIZE_THRESHOLDS.length; i++) {
      if (longer <= SIZE_THRESHOLDS[i].max) return SIZE_THRESHOLDS[i].size;
    }
    return "lg";
  }

  var S = {
    cfg: null,
    doc: null,
    catalog: [],
    sel: new Set(), // selected element ids
    saveTimer: null,
    past: [],
    future: [],
    clip: null, // array of cloned elements
    sim: false,
    devices: [],
    mount: {}, // elId -> { fp, host } cached widget shadow hosts
    marks: {}, // elId -> "add" | "edit" | "stream": what an agent just did to it
    markT: {}, // elId -> timer clearing that mark
    pq: "", // palette search query (lowercased)
    data: {}, // live data keyed by "<widget>|<options-json>"
    dataPending: {}, // in-flight data fetches, same key
    appearance: { themes: [], styles: [], fonts: [] },
    zoom: null, // manual zoom multiplier; null = auto-fit
    panX: 0,
    panY: 0, // pan offset in screen px
    spaceDown: false, // space held = pan mode
  };

  var artboard, scaler;

  // ---- catalog lookups --------------------------------------------------
  function widgetFor(key) {
    return (
      S.catalog.filter(function (c) {
        return c.key === key;
      })[0] || null
    );
  }
  function fragmentsOf(key) {
    var w = widgetFor(key);
    return (w && w.fragments) || [];
  }
  function elLabel(e) {
    switch (e.kind) {
      case "text":
        return e.text ? "“" + String(e.text).slice(0, 24) + "”" : "Text";
      case "rect":
        return "Rectangle";
      case "ellipse":
        return "Circle";
      case "line":
        return "Line";
      case "icon":
        return "Icon: " + (e.icon || "star");
      case "html":
        return "Custom HTML";
      case "svg":
        return "SVG";
      case "hotspot":
        return "Touch region";
      case "button":
        return e.label ? "Button: " + e.label : "Button";
      case "switch":
        return e.label ? "Switch: " + e.label : "Switch";
      case "slider":
        return "Slider" + (e.value_key ? " · " + e.value_key : "");
      case "stepper":
        return "Stepper" + (e.value_key ? " · " + e.value_key : "");
      case "code":
        return "Code" + (e.source ? " · " + e.source : "");
      case "data":
        return e.source ? e.source + (e.field ? " · " + e.field : "") : "Data value";
    }
    // widget (or an unassigned box)
    if (!e.widget) return "Empty box";
    var w = widgetFor(e.widget);
    var base = w ? w.name : e.widget;
    if (e.fragment && e.fragment !== "full") {
      var f = fragmentsOf(e.widget).filter(function (x) {
        return x.id === e.fragment;
      })[0];
      base += " · " + (f ? f.label : e.fragment);
    }
    return base;
  }

  // The icon a layer row (and the inspector) shows for an element: the
  // palette icon for a shape or primitive, the widget's own icon otherwise.
  function elIcon(e) {
    if (!isWidget(e)) {
      var d = DECOS.filter(function (x) {
        return x.kind === e.kind;
      })[0];
      return d ? d.icon : "ph-shapes";
    }
    var w = e.widget ? widgetFor(e.widget) : null;
    return (w && w.icon) || "ph-cards-three";
  }

  // ---- selection --------------------------------------------------------
  function isSel(id) {
    return S.sel.has(id);
  }
  function selArr() {
    return Array.from(S.sel);
  }
  function selEls() {
    return S.doc.els.filter(function (e) {
      return S.sel.has(e.id);
    });
  }
  function selCount() {
    return S.sel.size;
  }

  function withGroups(ids) {
    var groups = {},
      wanted = {};
    ids.forEach(function (id) {
      wanted[id] = 1;
    });
    S.doc.els.forEach(function (e) {
      if (e.group && wanted[e.id]) groups[e.group] = 1;
    });
    var out = {};
    ids.forEach(function (id) {
      out[id] = 1;
    });
    S.doc.els.forEach(function (e) {
      if (e.group && groups[e.group]) out[e.id] = 1;
    });
    return Object.keys(out);
  }
  function setSel(ids) {
    S.sel = new Set(withGroups(ids || []));
    paint();
  }
  function toggleSel(id) {
    var grp = withGroups([id]);
    var next = selArr();
    if (S.sel.has(id))
      next = next.filter(function (x) {
        return grp.indexOf(x) < 0;
      });
    else next = next.concat(grp);
    S.sel = new Set(next);
    paint();
  }
  function pruneSel() {
    S.sel = new Set(
      selArr().filter(function (id) {
        return byId(id);
      })
    );
  }

  // ---- history ----------------------------------------------------------
  function snapshot() {
    return clone(S.doc.els);
  }
  function commitHistory(before) {
    S.past.push(before);
    if (S.past.length > HIST_CAP) S.past.shift();
    S.future = [];
  }
  function pushHistory() {
    commitHistory(snapshot());
  }
  function undo() {
    if (!S.past.length) return;
    S.future.push(snapshot());
    S.doc.els = S.past.pop();
    pruneSel();
    scheduleSave();
    paint();
  }
  function redo() {
    if (!S.future.length) return;
    S.past.push(snapshot());
    S.doc.els = S.future.pop();
    pruneSel();
    scheduleSave();
    paint();
  }
  function updateUndoButtons() {
    var u = $("panels-undo"),
      r = $("panels-redo");
    if (u) {
      u.disabled = !S.past.length;
      u.classList.toggle("is-disabled", u.disabled);
    }
    if (r) {
      r.disabled = !S.future.length;
      r.classList.toggle("is-disabled", r.disabled);
    }
  }

  // ---- element factory --------------------------------------------------
  function makeElement(widget, fragment, x, y, w, h) {
    return {
      id: uid(),
      kind: "widget",
      widget: widget || "",
      fragment: fragment || "full",
      options: {},
      update_on_change: false,
      update_schedule: null,
      x: x,
      y: y,
      w: w,
      h: h,
      opacity: 100,
      dither: true,
      visible: true,
      locked: false,
      group: null,
    };
  }
  function makeDecoration(kind, x, y, w, h) {
    var solidInk = kind === "line" || kind === "icon" || kind === "text" || kind === "data";
    return {
      id: uid(),
      kind: kind,
      widget: "",
      fragment: "full",
      options: {},
      color: solidInk ? "var(--text-primary)" : "var(--accent-1)",
      fill: true,
      stroke: kind === "line" ? 3 : 2,
      radius: kind === "rect" ? 8 : 0,
      icon: kind === "icon" ? "star" : "",
      weight: "bold",
      text: kind === "text" ? "Text" : "",
      align: "left",
      size: 0,
      opacity: 100,
      // data primitive
      source: "",
      field: "",
      display: "text",
      unit: "",
      precision: 0,
      label: kind === "button" || kind === "switch" ? "Label" : "",
      // custom html / svg / code
      html:
        kind === "html"
          ? '<div class="mini">Edit me</div>'
          : kind === "svg"
            ? '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10" fill="#1B1A16"/></svg>'
            : kind === "code"
              ? '<div id="out">…</div>'
              : "",
      css:
        kind === "html"
          ? ".mini{font:700 18px sans-serif;color:#1B1A16}"
          : kind === "code"
            ? "#out{font:700 42px system-ui;color:#1B1A16}"
            : "",
      js:
        kind === "code"
          ? "// ctx.data is a map of your sources by name, e.g. ctx.data.weather.\n" +
            "// Add sources in the inspector, then read their fields here.\n" +
            "document.getElementById('out').textContent =\n" +
            "  Object.keys(ctx.data).length ? JSON.stringify(ctx.data).slice(0, 60) : 'add a source';"
          : "",
      sources: kind === "code" ? [] : undefined,
      format: "",
      // touch-v3 primitive bindings (button/switch/slider/stepper).
      value_key: "",
      state: "",
      axis: "x",
      value_min: 0,
      value_max: 100,
      value_step: 1,
      value_now: 0,
      x: x,
      y: y,
      w: w,
      h: h,
      dither: true,
      visible: true,
      locked: false,
      group: null,
    };
  }

  // ---- touch interaction (issue #49) ------------------------------------
  function hasInteraction(e) {
    if (e.on_tap && (typeof e.on_tap === "string" || typeof e.on_tap === "object")) return true;
    if (e.on_swipe && Object.keys(e.on_swipe).length) return true;
    if (e.on_slide && e.on_slide.action) return true;
    if (e.kind === "code" && e.actions && Object.keys(e.actions).length) return true;
    return false;
  }
  // URLs the shared TouchInteraction picker needs: the dashboards list (for
  // "Go to page") and the HA services/entities feed (for the HA form). Both
  // derive from the ungated pages.json endpoint the editor is configured with.
  function tiUrls() {
    var pages = S.cfg.pagesUrl || "";
    return { pagesUrl: pages, haActionsUrl: pages.replace(/pages\.json$/, "ha-actions.json") };
  }
  // The action "Make this a slider" starts with, for a slider bound to a bare
  // light on a 0 to 100 range: set its brightness to the stroke's value. Null
  // for anything else, which starts with no action as before (#781).
  function lightSlideAction(e) {
    var m = /^ha:(light\.[a-z0-9_]+)$/.exec(e.value_key || "");
    if (e.kind !== "slider" || !m) return null;
    if (Number(e.value_min) !== 0 || Number(e.value_max) !== 100) return null;
    return {
      action: "ha",
      domain: "light",
      service: "turn_on",
      data: { brightness_pct: "{value}", entity_id: m[1] },
    };
  }
  // The per-element Interaction section: On tap + per-direction swipe +
  // slider, rendered by the shared TouchInteraction module (the same picker
  // the grid editor uses) so the two editors can't drift. The module owns the
  // control's internal state and re-renders itself; we mirror its onChange
  // value back onto the element and save. Composer stamps e.on_tap /
  // e.on_swipe / e.on_slide as data-on-* at render time (issue #49).
  function interactionSection(mount, e) {
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-hand-tap"></i>Interaction'));
    if (e.kind === "hotspot") {
      mount.appendChild(
        el(
          "div",
          "note",
          "An invisible touch region: position it over anything (including a code element's " +
            "rendered output) to make that area tappable on touch displays."
        )
      );
    }
    if (isPrimitive(e.kind)) primitiveBindingSection(mount, e);
    // A switch's action is the bound entity's toggle: no tap/swipe/slide picker.
    if (e.kind === "switch") return;
    if (typeof TouchInteraction === "undefined") return;
    mount.appendChild(
      TouchInteraction.render({
        value: { on_tap: e.on_tap, on_swipe: e.on_swipe, on_slide: e.on_slide },
        pagesUrl: tiUrls().pagesUrl,
        haActionsUrl: tiUrls().haActionsUrl,
        defaultAxis: e.w >= e.h ? "x" : "y",
        defaultSlideAction: function () {
          return lightSlideAction(e);
        },
        onChange: function (v) {
          pushHistory();
          e.on_tap = v.on_tap;
          e.on_swipe = v.on_swipe;
          e.on_slide = v.on_slide;
          scheduleSave();
          paint();
        },
      })
    );
  }
  // Touch-v3 primitive bindings: the entity a switch/slider/stepper reflects +
  // acts on, plus the slider/stepper numeric range and slider axis. Kept lenient
  // (an unbound primitive is allowed; the server drops it from the wire spec).
  function primitiveBindingSection(mount, e) {
    function row(labelText, input) {
      var r = el("div", "prow");
      r.style.cssText = "display:flex;align-items:center;gap:8px;margin-bottom:6px";
      var lab = el("label");
      lab.textContent = labelText;
      lab.style.cssText = "flex:0 0 92px;font-size:12px;color:var(--t-muted, #6b6b6b)";
      input.style.flex = "1";
      input.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      r.appendChild(lab);
      r.appendChild(input);
      mount.appendChild(r);
    }
    function textField(val, ph, set) {
      var i = el("input", "dinput");
      i.type = "text";
      i.value = val || "";
      i.placeholder = ph || "";
      i.addEventListener("change", function () {
        pushHistory();
        set(i.value.trim());
        scheduleSave();
        paint();
      });
      return i;
    }
    function numField(val, set) {
      var i = el("input", "dinput");
      i.type = "number";
      i.value = val == null ? 0 : val;
      i.addEventListener("change", function () {
        pushHistory();
        set(Number(i.value));
        scheduleSave();
        paint();
      });
      return i;
    }
    function selectField(val, opts, set) {
      var s = el("select", "dinput");
      opts.forEach(function (o) {
        var opt = document.createElement("option");
        opt.value = o[0];
        opt.textContent = o[1];
        if ((val || "") === o[0]) opt.selected = true;
        s.appendChild(opt);
      });
      s.addEventListener("change", function () {
        pushHistory();
        set(s.value);
        scheduleSave();
        paint();
      });
      return s;
    }

    row(
      "Entity",
      textField(
        e.value_key,
        e.kind === "button" ? "optional: ha:light.desk" : "ha:light.desk",
        function (v) {
          e.value_key = v;
        }
      )
    );
    if (e.kind === "button") {
      var hint = el("div");
      hint.textContent =
        "A bound button is drawn filled while the entity is on. Tap still fires the action.";
      hint.style.cssText = "font-size:11px;color:var(--t-muted, #6b6b6b);margin:-2px 0 6px 100px";
      mount.appendChild(hint);
    }
    if (e.kind === "slider") {
      var shint = el("div");
      shint.textContent =
        "ha:light.desk reads the light's brightness, scaled to Min and Max (Min while it is off). " +
        "A fan reads its percentage, a cover its position and a media player its volume the " +
        "same way. For anything else, name the number to read: " +
        "ha:climate.den:attributes.temperature.";
      shint.style.cssText = "font-size:11px;color:var(--t-muted, #6b6b6b);margin:-2px 0 6px 100px";
      mount.appendChild(shint);
    }
    if (e.kind === "slider" || e.kind === "stepper") {
      row(
        "Min",
        numField(e.value_min, function (v) {
          e.value_min = v;
        })
      );
      row(
        "Max",
        numField(e.value_max, function (v) {
          e.value_max = v;
        })
      );
      row(
        "Step",
        numField(e.value_step, function (v) {
          e.value_step = v;
        })
      );
    }
    if (e.kind === "slider") {
      row(
        "Axis",
        selectField(
          e.axis,
          [
            ["x", "Horizontal"],
            ["y", "Vertical"],
          ],
          function (v) {
            e.axis = v;
          }
        )
      );
    }
    if (e.kind === "switch" || (e.kind === "button" && e.value_key)) {
      row(
        "Preview state",
        selectField(
          e.state,
          [
            ["", "—"],
            ["off", "Off"],
            ["on", "On"],
          ],
          function (v) {
            e.state = v;
          }
        )
      );
    }
  }

  // Named actions for a code element (mirrors the Sources card: sources
  // are data in, actions are touches out). Markup references them as
  // data-on-tap="@name"; structured actions stay in validated config.
  function actionsCard(mount, e) {
    if (!e.actions) e.actions = {};
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-hand-tap"></i>Actions'));
    mount.appendChild(
      el(
        "div",
        "note",
        'Named touch actions your markup can reference: data-on-tap="@name" (works in html and ' +
          "JS-built DOM). Regions come from the annotated nodes' rendered boxes."
      )
    );
    Object.keys(e.actions).forEach(function (name) {
      var box = el("div", "prow");
      box.style.cssText =
        "display:block;border:1px solid var(--t-border);border-radius:8px;padding:8px;margin-bottom:6px";
      var top = el("div");
      top.style.cssText = "display:flex;gap:6px;align-items:center;margin-bottom:6px";
      var nm = el("input", "dinput");
      nm.value = name;
      nm.style.cssText = "flex:1;text-align:left;font:12px var(--t-font-mono)";
      nm.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      nm.addEventListener("change", function () {
        var next = nm.value.trim().replace(/^@/, "");
        if (!next || next === name) {
          nm.value = name;
          return;
        }
        pushHistory();
        e.actions[next] = e.actions[name];
        delete e.actions[name];
        scheduleSave();
        renderProps();
      });
      var rm = el("button", "minibtn", '<i class="ph-bold ph-trash"></i>');
      rm.title = "Remove action";
      rm.addEventListener("click", function () {
        pushHistory();
        delete e.actions[name];
        scheduleSave();
        paint();
        renderProps();
      });
      top.appendChild(nm);
      top.appendChild(rm);
      box.appendChild(top);
      var current = e.actions[name];
      if (typeof TouchInteraction !== "undefined") {
        box.appendChild(
          TouchInteraction.actionControl(current || "", tiUrls(), function (spec) {
            pushHistory();
            e.actions[name] = spec;
            scheduleSave();
            paint();
          })
        );
      }
      var hint = el("div", "note");
      hint.style.marginTop = "6px";
      hint.innerHTML = 'Use: <code>data-on-tap="@' + esc(name) + '"</code>';
      box.appendChild(hint);
      mount.appendChild(box);
    });
    var addb = el("button", "minibtn", '<i class="ph-bold ph-plus"></i> Add action');
    addb.style.cssText = "width:100%;margin-bottom:8px";
    addb.addEventListener("click", function () {
      pushHistory();
      var base = "action",
        i = 1,
        name = base;
      while (name in e.actions) {
        i += 1;
        name = base + i;
      }
      e.actions[name] = "";
      scheduleSave();
      renderProps();
    });
    mount.appendChild(addb);
  }

  // ---- live widget mount (cached) --------------------------------------
  function fpOf(e) {
    return (
      e.widget +
      "|" +
      (e.fragment || "full") +
      "|" +
      e.w +
      "x" +
      e.h +
      "|" +
      JSON.stringify(e.options || {})
    );
  }
  // Every data source an element pulls from, as {key, options, name}. A widget
  // or data primitive has one; a code element has any number (its "sources",
  // plus a legacy bare "source"). Empty for pure decorations.
  function elSources(e) {
    if (e.kind === "code") {
      var out = (e.sources || [])
        .filter(function (s) {
          return s && (s.key || s.url);
        })
        .map(function (s) {
          return s.url
            ? { url: s.url, headers: s.headers || {}, options: {}, name: s.name || "data" }
            : { key: s.key, options: s.options || {}, name: s.name || s.key };
        });
      if (
        e.source &&
        !out.some(function (s) {
          return s.key === e.source;
        })
      ) {
        out.unshift({ key: e.source, options: e.options || {}, name: e.source });
      }
      return out;
    }
    var src = e.kind === "data" ? e.source : e.widget;
    return src ? [{ key: src, options: e.options || {}, name: src }] : [];
  }
  // The primary source widget id (widget id, or a data primitive's source).
  function sourceOf(e) {
    return e.kind === "data" || e.kind === "code" ? e.source : e.widget;
  }
  // Live data is fetched per (source, options); fragment/size don't change it.
  // URL sources key on their url + headers instead of a widget key.
  function srcKey(s) {
    if (s.url) return "url:" + s.url + "|" + JSON.stringify(s.headers || {});
    return s.key + "|" + JSON.stringify(s.options || {});
  }
  function dataForSrc(s) {
    var k = srcKey(s);
    if (k in S.data) return S.data[k]; // fetched live value (may be null)
    if (s.url) return null; // URL sources have no sample; wait for the live fetch
    var w = widgetFor(s.key);
    return (w && w.sample) || null; // instant placeholder until live arrives
  }
  // A code element gets a MAP { name: data } across all its sources; a widget /
  // data primitive gets its single source's data object.
  function dataFor(e) {
    if (e.kind === "code") {
      var m = {};
      elSources(e).forEach(function (s) {
        m[s.name] = dataForSrc(s);
      });
      return m;
    }
    var one = elSources(e)[0];
    return one ? dataForSrc(one) : null;
  }
  function ctxFor(e) {
    // Locales contract (docs/widgets.md#locales-strings): the catalog
    // entry (fetched once at load, see the S.locale assignment above)
    // already carries this widget's strings resolved for S.locale; {}
    // for a widget that hasn't declared any, same as a real render.
    var w = widgetFor(e.widget);
    var strings = (w && w.strings) || {};
    return {
      cell: {
        w: e.w,
        h: e.h,
        size: resolveSize(e.w, e.h),
        style: S.doc.style || "bento",
        plugin: e.widget,
        plugin_id: e.widget,
        options: e.options || {},
        fragment: e.fragment || "full",
      },
      panel: { w: S.doc.w, h: S.doc.h, portrait: S.doc.h > S.doc.w },
      font: { family: fontFamily(S.doc.font), weight: 400 },
      data: dataFor(e),
      fragment: e.fragment || "full",
      locale: S.locale || "en",
      strings: strings,
      t: function (key, fallback) {
        return strings[key] != null ? strings[key] : fallback != null ? fallback : key;
      },
      preview: false,
    };
  }

  // Fetch real data for every placed widget instance not already cached or
  // in-flight; when it lands, re-mount the affected elements so the editor
  // shows the live render (the same data a Send would use).
  function ensureData() {
    if (!S.cfg.dataUrl) return;
    var want = {};
    S.doc.els.forEach(function (e) {
      elSources(e).forEach(function (s) {
        var k = srcKey(s);
        if (k in S.data || S.dataPending[k]) return;
        want[k] = s.url
          ? { url: s.url, headers: s.headers || {} }
          : { widget: s.key, options: s.options, w: e.w, h: e.h };
      });
    });
    Object.keys(want).forEach(function (k) {
      var req = want[k];
      S.dataPending[k] = true;
      pullSource(k, req, false);
    });
  }
  // Fetch one source into S.data and repaint what draws from it. A widget
  // whose data carries live_refresh_s (2 to 120) is waiting on something in
  // the background: ask again after that long, and repaint only if the data
  // changed, until the field is gone or the source leaves the page.
  function pullSource(k, req, again) {
    fetch(S.cfg.dataUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(req),
    })
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function (j) {
        return j && "data" in j ? j.data : null;
      })
      .catch(function () {
        return again ? S.data[k] : null;
      })
      .then(function (data) {
        delete S.dataPending[k];
        var same = again && JSON.stringify(data) === JSON.stringify(S.data[k]);
        S.data[k] = data;
        if (!same) {
          // Invalidate cached mounts for any element pulling from this source so
          // it re-renders with the live data.
          var hit = false;
          S.doc.els.forEach(function (e) {
            if (
              !elSources(e).some(function (s) {
                return srcKey(s) === k;
              })
            )
              return;
            // data primitives + code elements repaint from S.data.
            if (e.kind === "data" || e.kind === "code") {
              hit = true;
              return;
            }
            if (S.mount[e.id]) {
              delete S.mount[e.id];
              hit = true;
            }
          });
          if (hit) paint();
        }
        var wait = Number(data && data.live_refresh_s);
        if (wait >= 2 && wait <= 120) {
          setTimeout(function again() {
            var onPage = S.doc.els.some(function (e) {
              return elSources(e).some(function (s) {
                return srcKey(s) === k;
              });
            });
            if (!onPage) return;
            if (document.hidden) {
              setTimeout(again, wait * 1000);
              return;
            }
            pullSource(k, req, true);
          }, wait * 1000);
        }
      });
  }
  // Mount the real widget into a fresh shadow-rooted host. Async import is
  // cached by the browser, so this is cheap after the first mount of a widget.
  function mountWidget(e, host) {
    var shadow = host.attachShadow({ mode: "open" });
    if (!e.widget) return;
    var off = (window.__TESSERAE_DISABLED_WIDGETS || {})[e.widget];
    if (off) {
      shadow.innerHTML =
        '<div role="note" style="box-sizing:border-box;width:100%;height:100%;display:flex;' +
        "flex-direction:column;align-items:center;justify-content:center;gap:2px;padding:8px;" +
        "text-align:center;font:600 12px/1.3 system-ui;color:#6b6b6b;border:1px dashed currentColor;" +
        'border-radius:6px;overflow:hidden"><span>Widget ' +
        esc(off) +
        " is disabled</span>" +
        '<span style="font-weight:400;font-size:11px;opacity:.8">Enable it on the Widgets page</span></div>';
      return;
    }
    var prefix = window.TESSERAE_URL_PREFIX || "";
    import(prefix + "/plugins/" + e.widget + "/client.js")
      .then(function (mod) {
        if (typeof mod.default !== "function") throw new Error("no default export");
        return mod.default(shadow, ctxFor(e));
      })
      .then(function () {
        applyParts(e, shadow);
        if (!prefix) return;

        // Widget assets are root-relative; rebase them after render inserts the shadow DOM.
        shadow.querySelectorAll("[href], [src]").forEach(function (node) {
          ["href", "src"].forEach(function (attr) {
            var value = node.getAttribute(attr);
            if (
              value &&
              value.startsWith("/") &&
              !value.startsWith("//") &&
              !value.startsWith(prefix)
            ) {
              node.setAttribute(attr, prefix + value);
            }
          });
        });
      })
      .catch(function (err) {
        shadow.innerHTML =
          '<div style="font:11px/1.3 system-ui;color:#a3402a;padding:6px">' +
          esc(e.widget) +
          ": " +
          esc(err && err.message ? err.message : err) +
          "</div>";
      });
  }

  // ---- fragment parts (zoom individual icons / text) --------------------
  // The widget's root element. Scaling this zooms the whole render inside a
  // fixed box; the "Scale" slider writes it as an ordinary part.
  var ROOT_SEL = ".w";
  // One CSS rule that scales a piece (icons, text runs); icons (inline <i>) get
  // inline-block so the transform applies. The widget root is handled by
  // ``rootRule`` instead. Shared shape with composer.js so editor + Send agree.
  function partRule(sel, scale) {
    var r = sel + "{transform:scale(" + Number(scale) / 100 + ");transform-origin:center center;";
    if (/\.ph-/.test(sel)) r += "display:inline-block;";
    return r + "}";
  }
  // The widget root (``.w``): the "Scale" content density and the crop compose
  // into one transform. Scale counter-sizes so the layout reflows to FILL the
  // box (denser, not a shrunken copy ringed by whitespace, discussion #131);
  // crop keeps a sub-rectangle and scales it to fill (drop a title, reclaim
  // space). Shared shape with composer.js so editor + Send agree.
  // The widget-root content scale. Counter-sizes so the layout reflows to FILL
  // the box (denser, not a shrunken copy ringed by whitespace, discussion #131).
  // Always returns a rule (identity fill at 100%) so a scaled widget stays
  // filled continuously through 100% rather than snapping natural<->filled; the
  // caller only calls it once a widget has been scaled. Crop is handled by
  // layout (the footprint), not here. Shared shape with composer.js.
  function rootRule(scalePct) {
    var f = Number(scalePct == null ? 100 : scalePct) / 100;
    return (
      ".w{transform-origin:0 0;width:calc(100% / " +
      f +
      ");height:calc(100% / " +
      f +
      ");transform:scale(" +
      f +
      ")}"
    );
  }
  // Inject a <style> into a widget's shadow root scaling each saved part.
  // ``overrideSel`` / ``overrideScale`` let a live slider drag preview a piece
  // that may not be saved yet, without mutating the model.
  function applyParts(e, shadow, overrideSel, overrideScale) {
    if (!shadow) return;
    var ex = shadow.querySelector("style#panels-parts");
    if (ex) ex.remove();
    var map = {};
    (Array.isArray(e.parts) ? e.parts : []).forEach(function (p) {
      if (p.sel) map[p.sel] = p.scale;
    });
    if (overrideSel != null) map[overrideSel] = overrideScale;
    var out = [];
    // Root fill: engaged once the widget has been scaled (a ``.w`` part, kept
    // even at 100), so untouched widgets render exactly as before.
    if (Object.prototype.hasOwnProperty.call(map, ROOT_SEL)) {
      out.push(rootRule(map[ROOT_SEL] != null ? map[ROOT_SEL] : 100));
    }
    Object.keys(map).forEach(function (sel) {
      if (sel === ROOT_SEL) return;
      var sc = map[sel];
      if (sc == null || Number(sc) === 100) return;
      out.push(partRule(sel, sc));
    });
    if (!out.length) return;
    var st = el("style");
    st.id = "panels-parts";
    st.textContent = out.join("\n");
    shadow.appendChild(st);
  }

  // Phosphor weight + layout-scaffold classes are noise, never a piece.
  var PART_SKIP = {
    w: 1,
    "w-body": 1,
    "w-title": 1,
    "w-title-meta": 1,
    ph: 1,
    "ph-bold": 1,
    "ph-thin": 1,
    "ph-light": 1,
    "ph-regular": 1,
    "ph-fill": 1,
    "ph-duotone": 1,
  };
  function humanGlyph(cls) {
    return cls
      .replace(/^ph-/, "")
      .replace(/-/g, " ")
      .replace(/^./, function (c) {
        return c.toUpperCase();
      });
  }
  // Turn a selector into a friendly piece name: ".wx-temp" -> "Temp",
  // ".ph-cloud-sun" -> "Cloud sun icon".
  function humanizeSel(sel) {
    var s = sel.replace(/^[.#]/, "");
    if (/^ph-/.test(s)) return humanGlyph(s) + " icon";
    s = s
      .replace(/^(wx|st|sq|snp|saa|img|sensor|zone|climate|energy|hist|list)-/, "")
      .replace(/[-_]/g, " ")
      .trim();
    return s ? s.charAt(0).toUpperCase() + s.slice(1) : sel;
  }
  // The scalable "pieces" of a mounted widget: its icons and its text leaves,
  // each with a friendly label + a stable selector. This is what the picker
  // lists so the user zooms "Temperature" or "Weather icon", not a selector.
  function discoverPieces(e) {
    var m = S.mount[e.id];
    var root = m && m.host && m.host.shadowRoot;
    if (!root) return [];
    var out = [],
      seen = {};
    function push(sel, label) {
      if (sel && !seen[sel]) {
        seen[sel] = 1;
        out.push({ sel: sel, label: label });
      }
    }
    root.querySelectorAll('i[class*="ph-"]').forEach(function (node) {
      var glyph = null,
        cl = node.classList;
      for (var i = 0; i < cl.length; i++) {
        if (/^ph-/.test(cl[i]) && !PART_SKIP[cl[i]]) glyph = cl[i];
      }
      if (glyph) push("." + glyph, humanGlyph(glyph) + " icon");
    });
    root.querySelectorAll("span,div,h1,h2,h3,h4,p,small,strong,li").forEach(function (node) {
      var txt = (node.textContent || "").trim();
      if (!txt || txt.length > 48) return;
      for (var i = 0; i < node.children.length; i++) {
        if ((node.children[i].textContent || "").trim()) return; // not a text leaf
      }
      var sel = null;
      if (node.id) sel = "#" + node.id;
      else {
        var cls = null,
          cl = node.classList;
        for (var j = 0; j < cl.length; j++) {
          if (!PART_SKIP[cl[j]] && !/^ph-/.test(cl[j])) cls = cl[j];
        }
        if (cls) sel = "." + cls;
      }
      if (!sel) return;
      var label = humanizeSel(sel);
      if (label.length <= 2) label = txt.length > 18 ? txt.slice(0, 18) + "…" : txt;
      push(sel, label);
    });
    return out.slice(0, 16);
  }

  // ---- artboard ---------------------------------------------------------
  // ---- contrast / legibility -------------------------------------------
  // Resolve any CSS colour (incl. Spectra tokens like var(--accent-1)) to
  // [r,g,b] by measuring it inside the themed artboard.
  var _probe = null;
  function resolveRGB(color) {
    if (!_probe) {
      _probe = el("span");
      _probe.style.cssText = "position:absolute;left:-9999px;width:0;height:0";
    }
    if (_probe.parentNode !== artboard) artboard.appendChild(_probe);
    _probe.style.color = "";
    _probe.style.color = color;
    var m = getComputedStyle(_probe).color.match(/(\d+),\s*(\d+),\s*(\d+)/);
    return m ? [Number(m[1]), Number(m[2]), Number(m[3])] : null;
  }
  function _lum(rgb) {
    var a = rgb.map(function (v) {
      v /= 255;
      return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4);
    });
    return 0.2126 * a[0] + 0.7152 * a[1] + 0.0722 * a[2];
  }
  function contrastRatio(a, b) {
    var l1 = _lum(a),
      l2 = _lum(b),
      hi = Math.max(l1, l2),
      lo = Math.min(l1, l2);
    return (hi + 0.05) / (lo + 0.05);
  }
  function effectiveBgRGB() {
    if (S.doc.bg_image) return null; // image background: can't judge contrast
    var c = S.doc.bg && /^#/.test(S.doc.bg) ? S.doc.bg : "var(--bg)";
    return resolveRGB(c);
  }
  // A text/icon decoration is flagged when it contrasts poorly (WCAG < 3:1)
  // with the canvas background, since low contrast dithers into mush on e-ink.
  function lowContrast(e) {
    if (isWidget(e) || (e.kind !== "text" && e.kind !== "icon")) return false;
    var bg = effectiveBgRGB();
    if (!bg) return false;
    var fg = resolveRGB(e.color || "var(--text-primary)");
    return !!fg && contrastRatio(fg, bg) < 3.0;
  }

  function isWidget(e) {
    return !e.kind || e.kind === "widget";
  }

  // Crop separates a widget's RENDER box (e.x/y/w/h, where the widget lays out)
  // from its painted FOOTPRINT (the kept rectangle after trimming the crop
  // insets). The widget still renders at full size; the footprint clips it, so
  // cropping the top drops a fixed title and the freed space is reclaimed, all
  // undistorted. Only widgets crop.
  function cropFrac(e) {
    var c = (isWidget(e) && e.crop) || {};
    var l = Math.max(0, Math.min(90, +c.left || 0)) / 100;
    var r = Math.max(0, Math.min(90, +c.right || 0)) / 100;
    var t = Math.max(0, Math.min(90, +c.top || 0)) / 100;
    var b = Math.max(0, Math.min(90, +c.bottom || 0)) / 100;
    return { l: l, r: r, t: t, b: b, sw: Math.max(0.05, 1 - l - r), sh: Math.max(0.05, 1 - t - b) };
  }
  function cropOn(e) {
    var c = cropFrac(e);
    return c.l || c.r || c.t || c.b;
  }
  // The painted / interaction box: render box reduced to the kept rectangle.
  function footprint(e) {
    var c = cropFrac(e);
    return {
      x: e.x + c.l * e.w,
      y: e.y + c.t * e.h,
      w: e.w * c.sw,
      h: e.h * c.sh,
      ix: -c.l * e.w,
      iy: -c.t * e.h, // inner (render box) offset within footprint
    };
  }
  // Re-position/-size an already-painted widget node to match the element's
  // footprint, creating or removing the crop inner-wrapper as needed, so a live
  // crop drag updates without a full repaint (which would rebuild the inspector
  // and steal focus from the crop field).
  function relayoutNode(e) {
    var node = artboard.querySelector('[data-id="' + e.id + '"]');
    if (!node) return;
    var fp = footprint(e),
      on = cropOn(e);
    node.style.left = fp.x + "px";
    node.style.top = fp.y + "px";
    node.style.width = fp.w + "px";
    node.style.height = fp.h + "px";
    node.style.overflow = on ? "hidden" : "";
    var m = S.mount[e.id],
      host = m && m.host;
    if (!host) return;
    var inner = node.querySelector(".el-cropinner");
    if (on) {
      if (!inner) {
        inner = el("div", "el-cropinner");
        inner.style.position = "absolute";
        node.insertBefore(inner, node.firstChild);
        inner.appendChild(host);
      }
      inner.style.left = fp.ix + "px";
      inner.style.top = fp.iy + "px";
      inner.style.width = e.w + "px";
      inner.style.height = e.h + "px";
    } else if (inner) {
      node.insertBefore(host, inner);
      inner.remove();
    }
  }

  function isPrimitive(k) {
    return k === "button" || k === "switch" || k === "slider" || k === "stepper";
  }

  var MARK_CLASS = { add: "is-arriving", edit: "is-edited", stream: "is-streaming" };

  function elNode(e) {
    var node = el(
      "div",
      "el" +
        (isSel(e.id) ? " psel" : "") +
        (isWidget(e) && !e.widget ? " el-empty" : "") +
        (MARK_CLASS[S.marks[e.id]] ? " " + MARK_CLASS[S.marks[e.id]] : "")
    );
    node.dataset.id = e.id;
    var op = e.visible === false ? 0.4 : e.opacity == null ? 1 : e.opacity / 100;
    // Node geometry is the footprint: identical to the render box when not
    // cropped, the kept rectangle (clipped) when cropped.
    var fpBox = footprint(e);
    node.style.cssText =
      "position:absolute;left:" +
      fpBox.x +
      "px;top:" +
      fpBox.y +
      "px;width:" +
      fpBox.w +
      "px;height:" +
      fpBox.h +
      "px;opacity:" +
      op +
      ";" +
      (cropOn(e) ? "overflow:hidden;" : "") +
      (e.rotate ? "transform:rotate(" + e.rotate + "deg);" : "");

    if (!isWidget(e)) {
      // Static decoration / data primitive / custom HTML: render fresh (cheap),
      // pointer-transparent so clicks hit the element wrapper. Data primitives
      // get the live source data so the field resolves.
      var deco = window.PanelsDecorate
        ? PanelsDecorate.render(e, e.kind === "data" || e.kind === "code" ? dataFor(e) : null)
        : el("div");
      deco.style.pointerEvents = "none";
      node.appendChild(deco);
      if (e.kind === "hotspot") {
        // Editor-only affordance: the hotspot paints nothing in the real
        // render, so show a dashed outline + hand glyph here.
        node.appendChild(el("div", "el-hotspot", '<i class="ph-bold ph-hand-tap"></i>'));
      }
      // Touch-v3 primitives need nothing extra: decorate.js draws their chrome,
      // and the editor never sets __TESSERAE_DEVICE_DRAWS_TOUCH, so the preview
      // shows the control even when the target panel's firmware will draw it.
    } else {
      // Reuse the cached widget host when nothing that affects the render
      // changed; otherwise mount fresh. The host is pointer-transparent so
      // drag/select hit the element wrapper, not the widget preview.
      var fp = fpOf(e);
      var cached = S.mount[e.id];
      var host;
      if (cached && cached.fp === fp && cached.host) {
        host = cached.host;
      } else {
        host = el("div", "elhost");
        host.style.cssText =
          "width:100%;height:100%;container-type:size;overflow:hidden;pointer-events:none";
        // Widget backgrounds are transparent so the canvas background shows
        // through and elements read as one composed surface, not a card grid.
        // The card fill is var(--surface-gradient, var(--surface)), so both
        // are cleared (plus --bg for widgets that use it).
        host.style.setProperty("--bg", "transparent");
        host.style.setProperty("--surface", "transparent");
        host.style.setProperty("--surface-gradient", "transparent");
        S.mount[e.id] = { fp: fp, host: host };
        mountWidget(e, host);
      }
      if (cropOn(e)) {
        // Render the widget at full size in an inner box offset so the kept
        // rectangle aligns with the (clipped) footprint node. Undistorted.
        var inner = el("div", "el-cropinner");
        inner.style.cssText =
          "position:absolute;left:" +
          fpBox.ix +
          "px;top:" +
          fpBox.iy +
          "px;width:" +
          e.w +
          "px;height:" +
          e.h +
          "px";
        inner.appendChild(host);
        node.appendChild(inner);
      } else {
        node.appendChild(host);
      }
      if (!e.widget)
        node.appendChild(el("div", "elplace", '<i class="ph-bold ph-cards-three"></i>'));
    }

    if (S.sim && lowContrast(e)) {
      node.appendChild(el("div", "el-warn", '<i class="ph-bold ph-warning"></i>Low contrast'));
    }

    if (e.kind !== "hotspot" && hasInteraction(e)) {
      var tb = el("div", "el-touch", '<i class="ph-bold ph-hand-tap"></i>');
      tb.title = "Has touch actions";
      node.appendChild(tb);
    }

    if (isSel(e.id)) {
      node.appendChild(el("div", "ring" + (selCount() > 1 ? " multi" : "")));
      if (selCount() === 1) {
        // "Name  W×H" tag above the selection, counter-scaled by the zoom.
        var tag = el("div", "sel-label");
        tag.textContent = elLabel(e) + "  " + Math.round(fpBox.w) + "×" + Math.round(fpBox.h);
        node.appendChild(tag);
      }
      if (!e.locked && selCount() === 1) {
        HANDLES.forEach(function (h) {
          var hd = el("div", "hd " + h);
          hd.dataset.h = h;
          hd.addEventListener("pointerdown", function (ev) {
            onHandleDown(ev, h);
          });
          node.appendChild(hd);
        });
      }
    }
    node.addEventListener("pointerdown", onElDown);
    return node;
  }

  function paint() {
    // Drop cached mounts for elements that no longer exist.
    var live = {};
    S.doc.els.forEach(function (e) {
      live[e.id] = 1;
    });
    Object.keys(S.mount).forEach(function (id) {
      if (!live[id]) delete S.mount[id];
    });

    artboard.style.width = S.doc.w + "px";
    artboard.style.height = S.doc.h + "px";
    artboard.textContent = "";
    if (S.doc.bg_image) {
      var bgimg = el("img", "canvas-bg");
      bgimg.src = S.doc.bg_image;
      var fit = S.doc.bg_fit || "cover";
      bgimg.style.cssText =
        "position:absolute;left:0;top:0;width:100%;height:100%;pointer-events:none;" +
        "z-index:0;object-fit:" +
        (fit === "stretch" ? "fill" : fit);
      artboard.appendChild(bgimg);
    }
    S.doc.els.forEach(function (e) {
      artboard.appendChild(elNode(e));
    });
    S.gV = el("div", "ov-guide v");
    S.gH = el("div", "ov-guide h");
    S.badge = el("div", "ov-badge");
    [S.gV, S.gH, S.badge].forEach(function (o) {
      o.style.display = "none";
      artboard.appendChild(o);
    });
    if (S.touchOn) artboard.appendChild(touchOverlayNode());
    var dims = $("panels-dims");
    if (dims) dims.innerHTML = '<span class="ed-kind">canvas · </span>' + S.doc.w + "×" + S.doc.h;
    fitZoom();
    renderLayers();
    renderProps();
    updateUndoButtons();
    ensureData();
  }

  function fitZoom() {
    var vp = scaler.parentElement;
    var z;
    if (S.zoom) {
      z = S.zoom;
    } else {
      // The scroll area's padding is the margin round a fitted canvas (CSS
      // sets it: wider on desktop, wider still under a floating agent strip).
      var cs = window.getComputedStyle(vp);
      var aw = vp.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight);
      var ah = vp.clientHeight - parseFloat(cs.paddingTop) - parseFloat(cs.paddingBottom);
      z = Math.min(aw / S.doc.w, ah / S.doc.h, 1);
      z = Math.max(z, isPhone() ? 0.15 : 0.3);
      S.panX = 0;
      S.panY = 0; // auto-fit recentres
    }
    applyTransform(z);
    scaler.dataset.zoom = z;
    var lab = $("panels-zoom-label");
    if (lab) lab.textContent = Math.round(z * 100) + "%";
    var fitb = $("panels-zoom-fit");
    if (fitb) {
      fitb.classList.toggle("on", !S.zoom);
      if (fitb.parentNode) fitb.parentNode.classList.toggle("is-zoomed", !!S.zoom);
    }
  }
  // The scaler's layout box is the canvas at this zoom (so the scroll area
  // centres and scrolls on its real on-screen size); the artboard inside is
  // scaled from its top-left corner, and a pan translates the scaler.
  function applyTransform(z) {
    if (S.doc) {
      scaler.style.width = S.doc.w * z + "px";
      scaler.style.height = S.doc.h * z + "px";
    }
    scaler.style.transform =
      S.panX || S.panY ? "translate(" + (S.panX || 0) + "px," + (S.panY || 0) + "px)" : "";
    artboard.style.transform = "scale(" + z + ")";
    // Selection chrome (outline, handles, label) divides by this so it keeps
    // its on-screen size at any zoom.
    scaler.style.setProperty("--z", String(z));
  }
  function setZoom(z) {
    S.zoom = z ? clamp(z, 0.2, 4) : null;
    fitZoom();
  }
  function currentZoom() {
    return Number(scaler.dataset.zoom || 1);
  }

  // ---- snapping + alignment guides -------------------------------------
  var SNAP_THRESHOLD = 6;
  function nearestTarget(anchors, targets) {
    var best = null;
    anchors.forEach(function (a) {
      targets.forEach(function (t) {
        var d = Math.abs(a.p - t);
        if (d <= SNAP_THRESHOLD && (!best || d < best.d)) best = { d: d, pos: t - a.off, guide: t };
      });
    });
    return best;
  }
  function computeSnap(e, nx, ny, skip) {
    if (!snapEnabled) return { x: snap(nx), y: snap(ny), gx: null, gy: null };
    var xt = [0, S.doc.w / 2, S.doc.w];
    var yt = [0, S.doc.h / 2, S.doc.h];
    S.doc.els.forEach(function (o) {
      if (o.id === e.id || (skip && skip.has(o.id))) return;
      xt.push(o.x, o.x + o.w / 2, o.x + o.w);
      yt.push(o.y, o.y + o.h / 2, o.y + o.h);
    });
    var mx = nearestTarget(
      [
        { p: nx, off: 0 },
        { p: nx + e.w / 2, off: e.w / 2 },
        { p: nx + e.w, off: e.w },
      ],
      xt
    );
    var my = nearestTarget(
      [
        { p: ny, off: 0 },
        { p: ny + e.h / 2, off: e.h / 2 },
        { p: ny + e.h, off: e.h },
      ],
      yt
    );
    return {
      x: mx ? mx.pos : snap(nx),
      y: my ? my.pos : snap(ny),
      gx: mx ? mx.guide : null,
      gy: my ? my.guide : null,
    };
  }
  function showGuides(gx, gy, e) {
    if (gx != null) {
      S.gV.style.left = gx + "px";
      S.gV.style.display = "block";
    } else S.gV.style.display = "none";
    if (gy != null) {
      S.gH.style.top = gy + "px";
      S.gH.style.display = "block";
    } else S.gH.style.display = "none";
    S.badge.textContent = Math.round(e.x) + " · " + Math.round(e.y);
    S.badge.style.left = e.x + "px";
    S.badge.style.top = Math.max(0, e.y - 22) + "px";
    S.badge.style.display = "block";
  }
  function hideGuides() {
    if (S.gV) S.gV.style.display = "none";
    if (S.gH) S.gH.style.display = "none";
    if (S.badge) S.badge.style.display = "none";
  }

  // ---- clipboard + z-order + nudge -------------------------------------
  function idxOf(id) {
    for (var i = 0; i < S.doc.els.length; i++) if (S.doc.els[i].id === id) return i;
    return -1;
  }
  function copySel() {
    var els = selEls();
    if (els.length) S.clip = els.map(clone);
  }
  function placeCopies(list) {
    if (!list || !list.length) return;
    pushHistory();
    var gmap = {},
      ids = [];
    list.forEach(function (src) {
      var d = clone(src);
      d.id = uid();
      d.x = clampX(d.x + 14, d.w);
      d.y = clampY(d.y + 14, d.h);
      if (d.group) {
        if (!gmap[d.group]) gmap[d.group] = "g_" + uid();
        d.group = gmap[d.group];
      }
      S.doc.els.push(d);
      ids.push(d.id);
    });
    S.sel = new Set(ids);
    scheduleSave();
    paint();
  }
  function paste() {
    placeCopies(S.clip);
  }
  function duplicate() {
    placeCopies(selEls());
  }
  function toFront() {
    if (!S.sel.size) return;
    pushHistory();
    var keep = S.doc.els.filter(function (e) {
      return !S.sel.has(e.id);
    });
    var moved = S.doc.els.filter(function (e) {
      return S.sel.has(e.id);
    });
    S.doc.els = keep.concat(moved);
    scheduleSave();
    paint();
  }
  function toBack() {
    if (!S.sel.size) return;
    pushHistory();
    var keep = S.doc.els.filter(function (e) {
      return !S.sel.has(e.id);
    });
    var moved = S.doc.els.filter(function (e) {
      return S.sel.has(e.id);
    });
    S.doc.els = moved.concat(keep);
    scheduleSave();
    paint();
  }
  function shift(dir) {
    if (S.sel.size !== 1) return;
    var i = idxOf(selArr()[0]);
    var j = i + dir;
    if (i < 0 || j < 0 || j >= S.doc.els.length) return;
    pushHistory();
    var tmp = S.doc.els[i];
    S.doc.els[i] = S.doc.els[j];
    S.doc.els[j] = tmp;
    scheduleSave();
    paint();
  }
  function clampGroupDelta(items, dx, dy) {
    var minX = Infinity,
      maxX = -Infinity,
      minY = Infinity,
      maxY = -Infinity;
    items.forEach(function (m) {
      minX = Math.min(minX, m.ox);
      maxX = Math.max(maxX, m.ox + m.e.w);
      minY = Math.min(minY, m.oy);
      maxY = Math.max(maxY, m.oy + m.e.h);
    });
    return {
      dx: clamp(dx, MIN_ONSCREEN - maxX, S.doc.w - MIN_ONSCREEN - minX),
      dy: clamp(dy, MIN_ONSCREEN - maxY, S.doc.h - MIN_ONSCREEN - minY),
    };
  }
  function nudge(dx, dy) {
    var els = selEls().filter(function (e) {
      return !e.locked;
    });
    if (!els.length) return;
    pushHistory();
    var items = els.map(function (e) {
      return { e: e, ox: e.x, oy: e.y };
    });
    var c = clampGroupDelta(items, dx, dy);
    items.forEach(function (m) {
      m.e.x = m.ox + c.dx;
      m.e.y = m.oy + c.dy;
    });
    scheduleSave();
    paint();
  }
  function intersects(e, x1, y1, x2, y2) {
    return e.x < x2 && e.x + e.w > x1 && e.y < y2 && e.y + e.h > y1;
  }

  // ---- move + resize ----------------------------------------------------
  function select(id) {
    setSel(id ? [id] : []);
  }

  function onElDown(ev) {
    ev.stopPropagation();
    var id = ev.currentTarget.dataset.id;
    var e = byId(id);
    if (!e) return;
    if (ev.shiftKey) {
      toggleSel(id);
      return;
    }
    var wasSel = isSel(id);
    if (!wasSel) select(id);
    if (e.locked) return;

    var items = selEls()
      .filter(function (x) {
        return !x.locked;
      })
      .map(function (x) {
        return { e: x, ox: x.x, oy: x.y, node: artboard.querySelector('[data-id="' + x.id + '"]') };
      });
    var clicked = artboard.querySelector('[data-id="' + id + '"]');
    if (!clicked) return;
    if (!wasSel && isPhone() && phoneTab() === "add") setPhoneTab("element");
    var z = currentZoom(),
      sx = ev.clientX,
      sy = ev.clientY,
      ox = e.x,
      oy = e.y;
    var before = snapshot(),
      moved = false,
      dead = false;
    clicked.setPointerCapture(ev.pointerId);
    function move(m) {
      // A second finger turned this into a pinch: leave the element be.
      if (S.pinching) dead = true;
      if (dead) return;
      var dx = (m.clientX - sx) / z,
        dy = (m.clientY - sy) / z;
      if (!moved && Math.abs(dx) + Math.abs(dy) < 2) return;
      moved = true;
      var rx = ox + dx,
        ry = oy + dy,
        nx,
        ny,
        gx = null,
        gy = null;
      if (m.altKey) {
        nx = Math.round(rx);
        ny = Math.round(ry);
      } else {
        var s = computeSnap(e, rx, ry, S.sel);
        nx = s.x;
        ny = s.y;
        gx = s.gx;
        gy = s.gy;
      }
      var c = clampGroupDelta(items, nx - ox, ny - oy);
      items.forEach(function (mi) {
        mi.e.x = mi.ox + c.dx;
        mi.e.y = mi.oy + c.dy;
        if (mi.node) {
          var mf = footprint(mi.e);
          mi.node.style.left = mf.x + "px";
          mi.node.style.top = mf.y + "px";
        }
      });
      if (m.altKey) hideGuides();
      else showGuides(gx, gy, e);
    }
    function up() {
      clicked.releasePointerCapture(ev.pointerId);
      clicked.removeEventListener("pointermove", move);
      clicked.removeEventListener("pointerup", up);
      hideGuides();
      if (moved) {
        commitHistory(before);
        scheduleSave();
        renderProps();
        updateUndoButtons();
      } else if (wasSel && selCount() > 1) {
        select(id);
      }
    }
    clicked.addEventListener("pointermove", move);
    clicked.addEventListener("pointerup", up);
  }

  function onHandleDown(ev, dir) {
    ev.stopPropagation();
    var e = byId(selArr()[0]);
    if (!e || e.locked) return;
    var node = ev.currentTarget.parentElement;
    var z = currentZoom(),
      sx = ev.clientX,
      sy = ev.clientY;
    // Resize the footprint (what the user grabs); the render box is derived so
    // the crop percentages stay fixed as the visible box changes.
    var cf = cropFrac(e),
      o = footprint(e);
    var before = snapshot(),
      changed = false;
    ev.currentTarget.setPointerCapture(ev.pointerId);
    function move(m) {
      if (S.pinching) return;
      var dx = (m.clientX - sx) / z,
        dy = (m.clientY - sy) / z;
      // Rotate the drag delta into the element's local axes so a handle drag
      // resizes along the rotated edges rather than the screen axes.
      if (e.rotate) {
        var a = (-e.rotate * Math.PI) / 180,
          c = Math.cos(a),
          sn = Math.sin(a);
        var ldx = dx * c - dy * sn,
          ldy = dx * sn + dy * c;
        dx = ldx;
        dy = ldy;
      }
      changed = true;
      var nw = o.w,
        nh = o.h;
      if (dir.indexOf("l") >= 0) nw = Math.max(MIN, o.w - dx);
      if (dir.indexOf("r") >= 0) nw = Math.max(MIN, o.w + dx);
      if (dir.indexOf("t") >= 0) nh = Math.max(MIN, o.h - dy);
      if (dir.indexOf("b") >= 0) nh = Math.max(MIN, o.h + dy);
      // Shift on a corner handle (dir length 2: tl/tr/bl/br) locks the aspect
      // ratio: drive the smaller change from the larger so o.w/o.h holds.
      if (m.shiftKey && dir.length === 2 && o.h) {
        var ar = o.w / o.h;
        if (Math.abs(nw - o.w) >= Math.abs(nh - o.h)) nh = Math.max(MIN, Math.round(nw / ar));
        else nw = Math.max(MIN, Math.round(nh * ar));
      }
      nw = Math.max(MIN, snap(nw));
      nh = Math.max(MIN, snap(nh));
      // Left / top handles anchor the far edge; no [0, canvas] clamp so an
      // element can be resized partly off the panel (the artboard clips).
      var nx = o.x,
        ny = o.y;
      if (dir.indexOf("l") >= 0) nx = o.x + o.w - nw;
      if (dir.indexOf("t") >= 0) ny = o.y + o.h - nh;
      var fx = snap(nx),
        fy = snap(ny);
      // Footprint -> render box: divide by the kept fractions, then offset the
      // render origin back out by the crop so the footprint lands at fx/fy.
      e.w = nw / cf.sw;
      e.h = nh / cf.sh;
      e.x = fx - cf.l * e.w;
      e.y = fy - cf.t * e.h;
      node.style.left = fx + "px";
      node.style.top = fy + "px";
      node.style.width = nw + "px";
      node.style.height = nh + "px";
    }
    function up() {
      ev.currentTarget.releasePointerCapture(ev.pointerId);
      ev.currentTarget.removeEventListener("pointermove", move);
      ev.currentTarget.removeEventListener("pointerup", up);
      if (changed) {
        commitHistory(before);
        scheduleSave();
      }
      paint(); // re-mounts the widget at the new size
    }
    ev.currentTarget.addEventListener("pointermove", move);
    ev.currentTarget.addEventListener("pointerup", up);
  }

  // ---- marquee multi-select --------------------------------------------
  function onArtboardDown(ev) {
    if (S.spaceDown) return; // space-drag pans instead of marquee-selecting
    if (ev.target !== artboard) return;
    if (ev.pointerType === "touch") return; // a finger pans (initTouchCanvas)
    var r = artboard.getBoundingClientRect(),
      z = currentZoom();
    var sx = (ev.clientX - r.left) / z,
      sy = (ev.clientY - r.top) / z;
    var additive = ev.shiftKey;
    var base = additive ? selArr() : [];
    var box = el("div", "ov-marquee");
    artboard.appendChild(box);
    var moved = false,
      hit = [];
    artboard.setPointerCapture(ev.pointerId);
    function preview(ids) {
      var want = {};
      ids.forEach(function (id) {
        want[id] = 1;
      });
      S.doc.els.forEach(function (e) {
        var node = artboard.querySelector('[data-id="' + e.id + '"]');
        if (node) node.style.outline = want[e.id] ? "1.5px solid var(--t-accent)" : "";
      });
    }
    function move(m) {
      var cx = clamp((m.clientX - r.left) / z, 0, S.doc.w);
      var cy = clamp((m.clientY - r.top) / z, 0, S.doc.h);
      if (!moved && Math.abs(cx - sx) + Math.abs(cy - sy) < 3) return;
      moved = true;
      var x1 = Math.min(sx, cx),
        y1 = Math.min(sy, cy),
        x2 = Math.max(sx, cx),
        y2 = Math.max(sy, cy);
      box.style.left = x1 + "px";
      box.style.top = y1 + "px";
      box.style.width = x2 - x1 + "px";
      box.style.height = y2 - y1 + "px";
      box.style.display = "block";
      hit = S.doc.els
        .filter(function (e) {
          return e.visible !== false && intersects(e, x1, y1, x2, y2);
        })
        .map(function (e) {
          return e.id;
        });
      preview(withGroups(base.concat(hit)));
    }
    function up() {
      artboard.releasePointerCapture(ev.pointerId);
      artboard.removeEventListener("pointermove", move);
      artboard.removeEventListener("pointerup", up);
      box.remove();
      if (!moved) {
        if (!additive) select(null);
        return;
      }
      setSel(base.concat(hit));
    }
    artboard.addEventListener("pointermove", move);
    artboard.addEventListener("pointerup", up);
  }

  // ---- Add pane: shapes, text, data, code and touch primitives ----------
  // A tile drags onto the canvas like a widget does; a tap (no drag) drops it
  // in the middle of the canvas, which is the way in on a phone.
  function renderElements(mount) {
    mount.textContent = "";
    DECOS.forEach(function (d) {
      var tile = el("div", "pi ed-addtile");
      tile.title = d.label;
      tile.setAttribute("role", "button");
      tile.tabIndex = 0;
      tile.innerHTML =
        '<span class="ico"><i class="ph-bold ' + d.icon + '"></i></span><span class="lab"></span>';
      tile.querySelector(".lab").textContent = d.short || d.label;
      var item = { kind: d.kind, w: d.w, h: d.h, label: d.label };
      tile.addEventListener("pointerdown", function (ev) {
        onPaletteDown(ev, item);
      });
      tile.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          addAtCentre(item);
        }
      });
      mount.appendChild(tile);
    });
  }

  // ---- palette (widgets -> fragments) ----------------------------------
  function renderPalette(mount) {
    mount.textContent = "";
    if (!S.catalog.length) {
      var none = el("div", "note");
      none.style.padding = "14px";
      none.textContent = "No widgets available.";
      mount.appendChild(none);
      return;
    }
    var q = S.pq || "";
    var shown = 0;

    S.catalog.forEach(function (w) {
      var wname = (w.name || w.key).toLowerCase();
      // Match the widget by name/id (show all its parts) or a fragment by its
      // label (show just the matching parts).
      var wMatch = !q || wname.indexOf(q) >= 0 || w.key.toLowerCase().indexOf(q) >= 0;
      var frags = (w.fragments || []).filter(function (f) {
        return wMatch || (f.label || f.id).toLowerCase().indexOf(q) >= 0;
      });
      if (!frags.length) return;
      shown++;
      // A widget with more than the implicit "full" fragment is decomposed;
      // tint its header so composable widgets stand out in the palette.
      var hasParts = (w.fragments || []).length > 1;
      var group = el("div", "pwg");
      // A widget with parts gets a heading over its tiles; a single-part
      // widget is just its tile.
      if (hasParts) {
        var head = el("div", "pwgh frag");
        head.innerHTML = '<i class="ph-bold ' + (w.icon || "ph-puzzle-piece") + '"></i>';
        head.appendChild(document.createTextNode(w.name || w.key));
        group.appendChild(head);
      }
      frags.forEach(function (f) {
        var tile = el("div", "pi");
        tile.title = (w.name || w.key) + " · " + (f.label || f.id);
        tile.innerHTML =
          '<span class="ico"><i class="ph-bold ' +
          (f.icon || w.icon || "ph-puzzle-piece") +
          '"></i></span><span class="lab"></span>';
        tile.querySelector(".lab").textContent =
          f.id === "full" ? w.name || w.key : f.label || f.id;
        tile.addEventListener("pointerdown", function (ev) {
          onPaletteDown(ev, {
            key: w.key,
            fragment: f.id,
            w: f.w || 160,
            h: f.h || 120,
            label: tile.title,
          });
        });
        group.appendChild(tile);
      });
      mount.appendChild(group);
    });
    if (!shown) {
      var no = el("div", "note");
      no.style.padding = "14px";
      no.textContent = "No widgets match “" + q + "”.";
      mount.appendChild(no);
    }
  }

  // Place a palette item in the middle of the canvas (a tap, or Enter on a
  // focused tile), select it, and on a phone show its inspector.
  function addAtCentre(item) {
    var x = clampX(snap((S.doc.w - item.w) / 2), item.w);
    var y = clampY(snap((S.doc.h - item.h) / 2), item.h);
    placeNew(item, x, y);
    if (isPhone()) setPhoneTab("element");
  }
  function placeNew(item, x, y) {
    pushHistory();
    var e = item.kind
      ? makeDecoration(item.kind, x, y, item.w, item.h)
      : makeElement(item.key, item.fragment, x, y, item.w, item.h);
    S.doc.els.push(e);
    S.sel = new Set([e.id]);
    scheduleSave();
    paint();
  }

  // Drag a palette tile onto the canvas. The ghost and drop footprint only
  // appear once the pointer has moved, so a plain click or tap adds the item
  // in the middle instead. Touch never drags: the palette scrolls under a
  // finger, and a tap is the touch way in.
  function onPaletteDown(ev, item) {
    if (ev.button) return;
    var touch = ev.pointerType === "touch";
    if (!touch) ev.preventDefault();
    var sx = ev.clientX,
      sy = ev.clientY,
      dragging = false;
    var ghost = null,
      preview = null;

    function startDrag() {
      dragging = true;
      // Label pill following the cursor.
      ghost = el("div", "ghost", "");
      ghost.textContent = item.label;
      document.body.appendChild(ghost);
      // Drop-footprint preview drawn on the artboard so you see exactly where
      // and how big the element will land.
      preview = el("div", "drop-preview");
      preview.style.display = "none";
      artboard.appendChild(preview);
      document.body.classList.add("dragging-palette");
    }
    // The snapped drop box for a given pointer position, or null when the
    // cursor is off the artboard.
    function dropBox(m) {
      var r = artboard.getBoundingClientRect(),
        z = currentZoom();
      var cx = (m.clientX - r.left) / z,
        cy = (m.clientY - r.top) / z;
      if (cx < 0 || cy < 0 || cx > S.doc.w || cy > S.doc.h) return null;
      return {
        x: clampX(snap(cx - item.w / 2), item.w),
        y: clampY(snap(cy - item.h / 2), item.h),
      };
    }
    function move(m) {
      if (!dragging) {
        if (touch || Math.abs(m.clientX - sx) + Math.abs(m.clientY - sy) < 5) return;
        startDrag();
      }
      ghost.style.transform = "translate(" + (m.clientX + 8) + "px," + (m.clientY + 8) + "px)";
      var box = dropBox(m);
      if (box) {
        preview.style.left = box.x + "px";
        preview.style.top = box.y + "px";
        preview.style.width = item.w + "px";
        preview.style.height = item.h + "px";
        preview.style.display = "block";
        ghost.style.opacity = "0.55"; // pill recedes once the footprint shows
        artboard.classList.add("drop-active");
      } else {
        preview.style.display = "none";
        ghost.style.opacity = "1";
        artboard.classList.remove("drop-active");
      }
    }
    function cleanup() {
      document.removeEventListener("pointermove", move);
      document.removeEventListener("pointerup", up);
      document.removeEventListener("pointercancel", cleanup);
      if (ghost) ghost.remove();
      if (preview) preview.remove();
      document.body.classList.remove("dragging-palette");
      artboard.classList.remove("drop-active");
    }
    function up(m) {
      cleanup();
      if (!dragging) {
        if (Math.abs(m.clientX - sx) + Math.abs(m.clientY - sy) < 10) addAtCentre(item);
        return;
      }
      var box = dropBox(m);
      if (box) placeNew(item, box.x, box.y);
    }
    document.addEventListener("pointermove", move);
    document.addEventListener("pointerup", up);
    document.addEventListener("pointercancel", cleanup);
  }

  // ---- appearance (theme / style / font / background) ------------------
  function fontFamily(id) {
    if (id) {
      var f = (S.appearance.fonts || []).filter(function (x) {
        return x.id === id;
      })[0];
      if (f) return '"' + f.name + '", ' + DEFAULT_FONT;
    }
    return DEFAULT_FONT;
  }
  function applyAppearance() {
    if (!artboard || !S.doc) return;
    artboard.setAttribute("data-theme", S.doc.theme || "light");
    artboard.setAttribute("data-style", S.doc.style || "bento");
    var fam = fontFamily(S.doc.font);
    artboard.style.setProperty("--font-family", fam);
    artboard.style.fontFamily = fam;
    // Same fallback the compose render uses (panels_compose.html) so an empty bg
    // previews as the theme's paper colour, not the transparent-collapses-to-black
    // the editor showed before when --bg was undefined.
    artboard.style.background = S.doc.bg || "var(--bg, #F7F5F0)";
  }
  // theme/style/font change re-mounts widgets (some bake tokens/fonts at
  // render time); background only repaints the artboard.
  function appearanceChanged(remount) {
    scheduleSave();
    applyAppearance();
    if (remount) {
      S.mount = {};
      paint();
    }
  }
  function apSelect(field, options, valKey, labKey, cb) {
    var sel = el("select", "psel");
    sel.innerHTML = options
      .map(function (o) {
        return '<option value="' + esc(o[valKey]) + '">' + esc(o[labKey]) + "</option>";
      })
      .join("");
    sel.value = S.doc[field] || "";
    sel.addEventListener("change", function () {
      cb(sel.value);
    });
    return sel;
  }
  function apRow(label, control) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">' + label + "</span>";
    row.appendChild(control);
    return row;
  }
  function renderAppearance() {
    var mount = $("panels-appearance");
    if (!S.doc) return;
    // The page fields live in the inspector while nothing is selected; a
    // handler that wants them redrawn gets the whole inspector redrawn.
    if (!mount) {
      if (!selCount()) renderProps();
      return;
    }
    mount.textContent = "";
    var ap = S.appearance || {};
    mount.appendChild(el("div", "psec", "Page theme"));
    mount.appendChild(
      apRow(
        "Theme",
        apSelect("theme", ap.themes || [], "value", "label", function (v) {
          S.doc.theme = v;
          appearanceChanged(true);
        })
      )
    );
    mount.appendChild(
      apRow(
        "Style",
        apSelect("style", ap.styles || [], "id", "label", function (v) {
          S.doc.style = v;
          appearanceChanged(true);
        })
      )
    );
    var fontOpts = [{ id: "", name: "Default" }].concat(ap.fonts || []);
    mount.appendChild(
      apRow(
        "Font",
        apSelect("font", fontOpts, "id", "name", function (v) {
          S.doc.font = v;
          appearanceChanged(true);
        })
      )
    );

    // Canvas size (setPanelSize handles history + clamping elements inside).
    mount.appendChild(el("div", "psec", "Page size"));
    mount.appendChild(
      geomRow(
        "W · H",
        numField("Canvas width", S.doc.w, 1, function (v) {
          setPanelSize(Math.max(1, v), S.doc.h);
        }),
        numField("Canvas height", S.doc.h, 1, function (v) {
          setPanelSize(S.doc.w, Math.max(1, v));
        })
      )
    );

    mount.appendChild(el("div", "psec", "Page background"));
    var br = el("div", "prow");
    br.innerHTML = '<span class="plab">Colour</span>';
    var wrap = el("span");
    wrap.style.cssText = "display:flex;gap:6px;align-items:center";
    var color = el("input");
    color.type = "color";
    color.value = /^#[0-9a-fA-F]{6}$/.test(S.doc.bg || "") ? S.doc.bg : "#f7f5f0";
    color.style.cssText =
      "width:30px;height:26px;padding:0;border:1px solid var(--t-border);border-radius:6px;cursor:pointer;background:none";
    color.addEventListener("input", function () {
      S.doc.bg = color.value;
      appearanceChanged(false);
    });
    var clr = el("button", "minibtn", "Theme");
    clr.title = "Use the theme background";
    clr.addEventListener("click", function () {
      S.doc.bg = "";
      appearanceChanged(false);
      renderAppearance();
    });
    wrap.appendChild(color);
    wrap.appendChild(clr);
    br.appendChild(wrap);
    mount.appendChild(br);

    // Background image (URL) + fit mode.
    var bir = el("div", "prow");
    bir.innerHTML = '<span class="plab">Image</span>';
    var bi = el("input", "dinput ed-wide");
    bi.value = S.doc.bg_image || "";
    bi.placeholder = "Image URL";
    bi.addEventListener("change", function () {
      pushHistory();
      S.doc.bg_image = bi.value.trim();
      scheduleSave();
      paint();
      renderAppearance();
    });
    bi.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
    });
    bir.appendChild(bi);
    mount.appendChild(bir);
    if (S.doc.bg_image) {
      var fr = el("div", "prow");
      fr.innerHTML = '<span class="plab">Fit</span>';
      var fs = el("select", "psel");
      fs.innerHTML = ["cover", "contain", "stretch"]
        .map(function (x) {
          return '<option value="' + x + '">' + x + "</option>";
        })
        .join("");
      fs.value = S.doc.bg_fit || "cover";
      fs.addEventListener("change", function () {
        pushHistory();
        S.doc.bg_fit = fs.value;
        scheduleSave();
        paint();
      });
      fr.appendChild(fs);
      mount.appendChild(fr);
    }

    // Generative background (fal.ai, Approach A). Generates an image from a
    // prompt and sets it as bg_image; the data elements composite on top, so
    // data never passes through the image model. Prompt/model/style live in
    // S.bg (editor-only, not part of the saved doc).
    if (S.cfg.bgUrl) {
      S.bg = S.bg || { prompt: "", model: "fal-ai/flux/schnell", style: "none" };
      var gr = el("div", "prow");
      gr.style.display = "block";
      var gtog = el("button", "minibtn", "Generate background (AI)");
      gtog.style.cssText = "width:100%;margin-top:2px";
      gr.appendChild(gtog);
      mount.appendChild(gr);

      var gpanel = el("div");
      gpanel.style.cssText =
        "display:" +
        (S.bg.open ? "flex" : "none") +
        ";flex-direction:column;gap:6px;margin-top:6px";
      var gprompt = el("textarea", "dinput");
      gprompt.placeholder = "Describe the background…";
      gprompt.rows = 3;
      gprompt.style.cssText = "width:100%;resize:vertical";
      gprompt.value = S.bg.prompt || "";
      gprompt.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      gprompt.addEventListener("input", function () {
        S.bg.prompt = gprompt.value;
      });

      var models = [
        ["fal-ai/flux/schnell", "Flux Schnell (fast, ~$0.003)"],
        ["fal-ai/recraft-v3", "Recraft V3 (crisp, ~$0.04)"],
        ["fal-ai/flux-pro/v1.1", "Flux Pro 1.1 (~$0.04)"],
        ["fal-ai/nano-banana", "Nano Banana / Gemini (~$0.039)"],
      ];
      var styles = [
        "none",
        "oil_painting",
        "watercolor",
        "pencil_sketch",
        "bauhaus",
        "risograph",
        "line_art",
        "ukiyo_e",
        "art_deco",
        "botanical",
        "cyberpunk",
        "pixel_art",
      ];
      var gm = el("select", "psel");
      gm.innerHTML = models
        .map(function (m) {
          return '<option value="' + m[0] + '">' + m[1] + "</option>";
        })
        .join("");
      gm.value = S.bg.model;
      gm.addEventListener("change", function () {
        S.bg.model = gm.value;
      });
      var gs = el("select", "psel");
      gs.innerHTML = styles
        .map(function (x) {
          return '<option value="' + x + '">' + x.replace(/_/g, " ") + "</option>";
        })
        .join("");
      gs.value = S.bg.style;
      gs.addEventListener("change", function () {
        S.bg.style = gs.value;
      });

      var ggo = el("button", "minibtn", "Generate");
      var gstat = el("span");
      gstat.style.cssText = "font-size:11px;color:var(--t-muted)";
      ggo.addEventListener("click", function () {
        var p = (gprompt.value || "").trim();
        if (!p) {
          gstat.textContent = "Enter a prompt first.";
          return;
        }
        ggo.disabled = true;
        gstat.textContent = "Generating… (this can take a few seconds)";
        fetch(S.cfg.bgUrl, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            prompt: p,
            model: gm.value,
            style: gs.value,
            fit: S.doc.bg_fit || "cover",
          }),
        })
          .then(function (r) {
            return r.json().then(function (j) {
              return { ok: r.ok, j: j };
            });
          })
          .then(function (res) {
            ggo.disabled = false;
            if (!res.ok) {
              gstat.textContent = (res.j && res.j.error) || "Generation failed.";
              return;
            }
            pushHistory();
            S.doc.bg_image = res.j.bg_image;
            if (res.j.bg_fit) S.doc.bg_fit = res.j.bg_fit;
            S.bg.open = true;
            scheduleSave();
            paint();
            renderAppearance();
          })
          .catch(function () {
            ggo.disabled = false;
            gstat.textContent = "Generation failed.";
          });
      });
      gtog.addEventListener("click", function () {
        S.bg.open = gpanel.style.display === "none";
        gpanel.style.display = S.bg.open ? "flex" : "none";
      });
      gpanel.appendChild(gprompt);
      gpanel.appendChild(apRow("Model", gm));
      gpanel.appendChild(apRow("Style", gs));
      var gbar = el("div");
      gbar.style.cssText = "display:flex;gap:8px;align-items:center";
      gbar.appendChild(ggo);
      gbar.appendChild(gstat);
      gpanel.appendChild(gbar);
      mount.appendChild(gpanel);
    }
  }

  // ---- layers -----------------------------------------------------------
  function renderLayers() {
    var mount = $("panels-layers");
    if (!mount) return;
    mount.textContent = "";
    var count = $("panels-layer-count");
    if (count) count.textContent = S.doc.els.length ? String(S.doc.els.length) : "";
    if (!S.doc.els.length) {
      var empty = el("div", "note");
      empty.style.padding = "14px";
      empty.textContent = "Drag a widget from the palette onto the canvas.";
      mount.appendChild(empty);
      return;
    }
    S.doc.els
      .slice()
      .reverse()
      .forEach(function (e) {
        var row = el(
          "div",
          "lrow" + (isSel(e.id) ? " psel" : "") + (e.visible === false ? " hidden" : "")
        );
        row.dataset.id = e.id;
        row.innerHTML =
          '<i class="ph-bold ph-dots-six-vertical grip" title="Drag to reorder"></i>' +
          '<i class="ph-bold ' +
          (e.group ? "ph-link" : elIcon(e)) +
          ' ic"></i>' +
          '<span class="nm"></span>' +
          (hasInteraction(e)
            ? '<i class="ph-bold ph-hand-tap lt" title="Has touch actions"></i>'
            : "") +
          '<span class="act">' +
          '<i class="ph-bold ' +
          (e.visible !== false ? "ph-eye" : "ph-eye-slash") +
          ' li" data-act="vis" title="Show / hide"></i>' +
          '<i class="ph-bold ' +
          (e.locked ? "ph-lock-simple" : "ph-lock-simple-open") +
          ' li" data-act="lock" title="Lock"></i>' +
          "</span>";
        row.querySelector(".nm").textContent = elLabel(e);
        (function (elem) {
          var grip = row.querySelector(".grip");
          grip.addEventListener("pointerdown", function (ev) {
            ev.stopPropagation();
            startLayerDrag(ev, elem.id, grip);
          });
        })(e);
        row.addEventListener("pointerdown", function (ev) {
          var act = ev.target && ev.target.dataset ? ev.target.dataset.act : null;
          if (act === "vis") {
            ev.stopPropagation();
            pushHistory();
            e.visible = e.visible === false;
            scheduleSave();
            paint();
            return;
          }
          if (act === "lock") {
            ev.stopPropagation();
            pushHistory();
            e.locked = !e.locked;
            scheduleSave();
            paint();
            return;
          }
          if (ev.shiftKey) toggleSel(e.id);
          else select(e.id);
        });
        mount.appendChild(row);
      });
  }

  // Reorder z (paint order) by dragging a layer row's grip. The layers list is
  // reversed (top row = front = last in S.doc.els), so we reorder the reversed
  // view and flip it back.
  function startLayerDrag(ev, id, handle) {
    ev.preventDefault();
    var mount = $("panels-layers");
    handle.setPointerCapture(ev.pointerId);
    var targetIdx = null;
    function rows() {
      return Array.prototype.slice.call(mount.querySelectorAll(".lrow"));
    }
    function move(m) {
      var rs = rows(),
        y = m.clientY;
      targetIdx = rs.length;
      for (var i = 0; i < rs.length; i++) {
        var b = rs[i].getBoundingClientRect();
        if (y < b.top + b.height / 2) {
          targetIdx = i;
          break;
        }
      }
      rs.forEach(function (r, i) {
        r.classList.toggle("drop-before", i === targetIdx);
      });
    }
    function up() {
      handle.releasePointerCapture(ev.pointerId);
      handle.removeEventListener("pointermove", move);
      handle.removeEventListener("pointerup", up);
      rows().forEach(function (r) {
        r.classList.remove("drop-before");
      });
      if (targetIdx == null) return;
      var visual = S.doc.els.slice().reverse();
      var from = -1;
      for (var i = 0; i < visual.length; i++)
        if (visual[i].id === id) {
          from = i;
          break;
        }
      if (from < 0) return;
      var moved = visual.splice(from, 1)[0];
      var to = clamp(targetIdx > from ? targetIdx - 1 : targetIdx, 0, visual.length);
      visual.splice(to, 0, moved);
      pushHistory();
      S.doc.els = visual.reverse();
      scheduleSave();
      paint();
    }
    handle.addEventListener("pointermove", move);
    handle.addEventListener("pointerup", up);
  }

  // ---- grouping + alignment --------------------------------------------
  function groupSel() {
    var els = selEls();
    if (els.length < 2) return;
    pushHistory();
    var gid = "g_" + uid();
    els.forEach(function (e) {
      e.group = gid;
    });
    scheduleSave();
    paint();
  }
  function ungroupSel() {
    var els = selEls();
    if (
      !els.some(function (e) {
        return e.group;
      })
    )
      return;
    pushHistory();
    els.forEach(function (e) {
      e.group = null;
    });
    scheduleSave();
    paint();
  }
  // Align the selection to the canvas edges/centre ("canvas") or to the
  // selection's own bounding box ("selection", 2+ elements).
  function alignSel(kind, target) {
    var els = selEls().filter(function (e) {
      return !e.locked;
    });
    if (!els.length) return;
    var minX, maxX, minY, maxY;
    if (target === "canvas") {
      minX = 0;
      minY = 0;
      maxX = S.doc.w;
      maxY = S.doc.h;
    } else {
      if (els.length < 2) return;
      minX = Infinity;
      maxX = -Infinity;
      minY = Infinity;
      maxY = -Infinity;
      els.forEach(function (e) {
        minX = Math.min(minX, e.x);
        maxX = Math.max(maxX, e.x + e.w);
        minY = Math.min(minY, e.y);
        maxY = Math.max(maxY, e.y + e.h);
      });
    }
    var cx = (minX + maxX) / 2,
      cy = (minY + maxY) / 2;
    pushHistory();
    els.forEach(function (e) {
      if (kind === "left") e.x = minX;
      else if (kind === "right") e.x = maxX - e.w;
      else if (kind === "hcenter") e.x = Math.round(cx - e.w / 2);
      else if (kind === "top") e.y = minY;
      else if (kind === "bottom") e.y = maxY - e.h;
      else if (kind === "vcenter") e.y = Math.round(cy - e.h / 2);
      e.x = clampX(e.x, e.w);
      e.y = clampY(e.y, e.h);
    });
    scheduleSave();
    paint();
  }
  // Distribute selected elements so the gaps between them are equal, keeping
  // the outermost two in place. Needs 3+ elements.
  function distribute(axis) {
    var els = selEls().filter(function (e) {
      return !e.locked;
    });
    if (els.length < 3) return;
    var pos = axis === "h" ? "x" : "y",
      dim = axis === "h" ? "w" : "h";
    els = els.slice().sort(function (a, b) {
      return a[pos] - b[pos];
    });
    var first = els[0],
      last = els[els.length - 1];
    var span = last[pos] + last[dim] - first[pos];
    var used = els.reduce(function (s, e) {
      return s + e[dim];
    }, 0);
    var gap = (span - used) / (els.length - 1);
    pushHistory();
    var cursor = first[pos];
    els.forEach(function (e) {
      e[pos] = Math.round(cursor);
      cursor += e[dim] + gap;
    });
    scheduleSave();
    paint();
  }
  // Set every selected element's width or height to the primary (first) one.
  function matchSize(dim) {
    var els = selEls().filter(function (e) {
      return !e.locked;
    });
    if (els.length < 2) return;
    var ref = byId(selArr()[0]) || els[0];
    var v = ref[dim];
    pushHistory();
    els.forEach(function (e) {
      e[dim] = v;
      e.w = clamp(e.w, MIN, S.doc.w);
      e.h = clamp(e.h, MIN, S.doc.h);
      e.x = clampX(e.x, e.w);
      e.y = clampY(e.y, e.h);
    });
    scheduleSave();
    paint();
  }
  // A row of six align buttons for the given target.
  function alignButtons(target) {
    var row = el("div", "prow");
    row.style.cssText = "display:flex;gap:5px;flex-wrap:wrap";
    [
      ["left", "ph-align-left"],
      ["hcenter", "ph-align-center-horizontal"],
      ["right", "ph-align-right"],
      ["top", "ph-align-top"],
      ["vcenter", "ph-align-center-vertical"],
      ["bottom", "ph-align-bottom"],
    ].forEach(function (a) {
      var b = el("button", "minibtn", '<i class="ph-bold ' + a[1] + '"></i>');
      b.title = a[0];
      b.addEventListener("click", function () {
        alignSel(a[0], target);
      });
      row.appendChild(b);
    });
    return row;
  }
  // Rotation control shared by widget + decoration props. Live-previews on the
  // node during drag; commits on release.
  function rotationRow(e) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">Rotate</span>';
    var wrap = el("span");
    wrap.style.cssText = "display:flex;align-items:center;gap:8px";
    var r = el("input");
    r.type = "range";
    r.min = 0;
    r.max = 359;
    r.value = e.rotate || 0;
    r.style.width = "86px";
    var val = el("span", "mono");
    val.textContent = (e.rotate || 0) + "°";
    r.addEventListener("input", function () {
      val.textContent = r.value + "°";
      var n = artboard.querySelector('[data-id="' + e.id + '"]');
      if (n) n.style.transform = r.value === "0" ? "" : "rotate(" + r.value + "deg)";
    });
    r.addEventListener("change", function () {
      pushHistory();
      e.rotate = Number(r.value);
      scheduleSave();
    });
    wrap.appendChild(r);
    wrap.appendChild(val);
    row.appendChild(wrap);
    return row;
  }
  function opacityRow(e) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">Opacity</span>';
    var wrap = el("span");
    wrap.style.cssText = "display:flex;align-items:center;gap:8px";
    var cur = e.opacity == null ? 100 : e.opacity;
    var r = el("input");
    r.type = "range";
    r.min = 0;
    r.max = 100;
    r.value = cur;
    r.style.width = "86px";
    var val = el("span", "mono");
    val.textContent = cur + "%";
    r.addEventListener("input", function () {
      val.textContent = r.value + "%";
      var n = artboard.querySelector('[data-id="' + e.id + '"]');
      if (n) n.style.opacity = Number(r.value) / 100;
    });
    r.addEventListener("change", function () {
      pushHistory();
      e.opacity = Number(r.value);
      scheduleSave();
    });
    wrap.appendChild(r);
    wrap.appendChild(val);
    row.appendChild(wrap);
    return row;
  }
  // Content density slider: scales the whole render by writing the widget root
  // (``.w``) as a part. The box keeps its dimensions (drag the handles or the
  // Size fields for that); the content reflows to FILL the box at the chosen
  // scale, so scaling down packs in denser content rather than leaving a
  // shrunken copy ringed by whitespace (discussion #131). Double-click to
  // reset. Commits on release.
  function scaleRow(e) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">Scale</span>';
    var wrap = el("span");
    wrap.style.cssText = "display:flex;align-items:center;gap:8px";
    var cur = pieceScale(e, ROOT_SEL);
    var r = el("input");
    r.type = "range";
    r.min = 25;
    r.max = 300;
    r.step = 1;
    r.value = cur;
    r.style.width = "86px";
    var val = el("span", "mono");
    val.textContent = cur + "%";
    function preview(v) {
      var m = S.mount[e.id];
      if (m && m.host) applyParts(e, m.host.shadowRoot, ROOT_SEL, v);
    }
    r.addEventListener("input", function () {
      val.textContent = r.value + "%";
      preview(Number(r.value));
    });
    r.addEventListener("change", function () {
      pushHistory();
      setPieceScale(e, ROOT_SEL, Number(r.value));
      scheduleSave();
    });
    r.addEventListener("dblclick", function () {
      r.value = 100;
      val.textContent = "100%";
      pushHistory();
      clearRootScale(e);
      scheduleSave();
      var m = S.mount[e.id];
      if (m && m.host) applyParts(e, m.host.shadowRoot);
    });
    r.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
    });
    wrap.appendChild(r);
    wrap.appendChild(val);
    row.appendChild(wrap);
    return row;
  }
  // Crop insets (T/R/B/L, percent of the box). Trims the widget's render at
  // each edge and lets the kept region fill the box, so cropping the top drops
  // a fixed title and cropping the bottom reclaims space. Previews live without
  // committing until you release the field. Composes with Scale on ``.w``.
  function cropRow(e) {
    var row = el("div", "prow");
    row.style.display = "block";
    row.innerHTML = '<span class="plab">Crop %</span>';
    var wrap = el("span", "ed-crop-row");
    ["top", "right", "bottom", "left"].forEach(function (side) {
      var g = el("span");
      var lb = el("span");
      lb.textContent = side.charAt(0).toUpperCase();
      var inp = el("input", "dinput ed-crop");
      inp.type = "number";
      inp.min = 0;
      inp.max = 90;
      inp.title = "Crop " + side;
      inp.setAttribute("aria-label", "Crop " + side);
      inp.value = (e.crop && e.crop[side]) || 0;
      var opened = false; // one history entry per field interaction
      inp.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      inp.addEventListener("input", function () {
        if (!opened) {
          pushHistory();
          opened = true;
        }
        if (!e.crop) e.crop = { top: 0, right: 0, bottom: 0, left: 0 };
        e.crop[side] = Math.max(0, Math.min(90, Number(inp.value) || 0));
        relayoutNode(e); // live footprint update without rebuilding the inspector
      });
      inp.addEventListener("change", function () {
        opened = false;
        scheduleSave();
      });
      g.appendChild(lb);
      g.appendChild(inp);
      wrap.appendChild(g);
    });
    row.appendChild(wrap);
    return row;
  }
  // Current saved zoom for a piece (100 = untouched).
  function pieceScale(e, sel) {
    var p = (e.parts || []).filter(function (x) {
      return x.sel === sel;
    })[0];
    return p ? (p.scale == null ? 100 : p.scale) : 100;
  }
  // Upsert a piece's zoom. For a normal piece, 100 removes it so ``parts``
  // stays tidy. The root (``.w``) is kept even at 100 once engaged, so the fill
  // stays continuous across 100 instead of snapping back to natural; the Scale
  // slider's double-click resets it explicitly.
  function setPieceScale(e, sel, scale) {
    if (!Array.isArray(e.parts)) e.parts = [];
    if (Number(scale) === 100 && sel !== ROOT_SEL) {
      e.parts = e.parts.filter(function (x) {
        return x.sel !== sel;
      });
      return;
    }
    var p = e.parts.filter(function (x) {
      return x.sel === sel;
    })[0];
    if (p) p.scale = Number(scale);
    else e.parts.push({ sel: sel, scale: Number(scale) });
  }
  // Remove the root scale entirely (back to the widget's natural render).
  function clearRootScale(e) {
    e.parts = (e.parts || []).filter(function (x) {
      return x.sel !== ROOT_SEL;
    });
  }
  // One friendly piece row: label + zoom slider.
  function pieceRow(e, pc) {
    var row = el("div", "prow");
    var lab = el("span", "plab");
    lab.textContent = pc.label;
    lab.title = pc.sel;
    lab.style.cssText = "overflow:hidden;text-overflow:ellipsis;white-space:nowrap;max-width:104px";
    row.appendChild(lab);
    var wrap = el("span");
    wrap.style.cssText = "display:flex;align-items:center;gap:8px";
    var cur = pieceScale(e, pc.sel);
    var r = el("input");
    r.type = "range";
    r.min = 50;
    r.max = 300;
    r.step = 1;
    r.value = cur;
    r.style.width = "76px";
    var val = el("span", "mono");
    val.textContent = cur + "%";
    r.addEventListener("input", function () {
      val.textContent = r.value + "%";
      var m = S.mount[e.id];
      if (m && m.host) applyParts(e, m.host.shadowRoot, pc.sel, Number(r.value));
    });
    r.addEventListener("change", function () {
      pushHistory();
      setPieceScale(e, pc.sel, Number(r.value));
      scheduleSave();
    });
    r.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
    });
    r.addEventListener("dblclick", function () {
      r.value = 100;
      val.textContent = "100%";
      pushHistory();
      setPieceScale(e, pc.sel, 100);
      scheduleSave();
      var m = S.mount[e.id];
      if (m && m.host) applyParts(e, m.host.shadowRoot);
    });
    wrap.appendChild(r);
    wrap.appendChild(val);
    row.appendChild(wrap);
    return row;
  }
  // "Zoom parts": a plain list of the widget's icons + text, each with its own
  // zoom slider, so the user enlarges an individual piece without touching CSS.
  // Double-click a slider to reset it to 100%.
  function partsSection(mount, e) {
    mount.appendChild(
      el("div", "psec", '<i class="ph-bold ph-magnifying-glass-plus"></i>Zoom parts')
    );
    var pieces = discoverPieces(e);
    var known = {};
    pieces.forEach(function (p) {
      known[p.sel] = 1;
    });
    // Keep any saved piece whose selector isn't currently discovered so it can
    // still be seen and reset (e.g. after a fragment change). The widget root
    // is owned by the "Scale" slider, so it never shows up here.
    (e.parts || []).forEach(function (p) {
      if (p.sel && p.sel !== ROOT_SEL && !known[p.sel]) {
        pieces.push({ sel: p.sel, label: humanizeSel(p.sel) });
        known[p.sel] = 1;
      }
    });
    if (!pieces.length) {
      var hint = el("div", "note");
      hint.style.cssText = "padding:2px 2px 8px;font-size:10.5px";
      hint.textContent = "Loads once the widget renders.";
      mount.appendChild(hint);
      return;
    }
    pieces.forEach(function (pc) {
      mount.appendChild(pieceRow(e, pc));
    });
  }
  // Editable position/size/rotation/opacity, shared by widget + decoration.
  function numField(label, value, min, cb) {
    var inp = el("input", "dinput");
    inp.type = "number";
    if (min != null) inp.min = min;
    inp.value = value;
    inp.className = "dinput ed-num";
    inp.setAttribute("aria-label", label + " in pixels");
    inp.addEventListener("change", function () {
      var v = Math.round(Number(inp.value));
      if (isFinite(v)) cb(v);
    });
    inp.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
    });
    return inp;
  }
  function geomRow(label, a, b) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">' + label + "</span>";
    var wrap = el("span");
    wrap.style.cssText = "display:flex;gap:6px";
    wrap.appendChild(a);
    wrap.appendChild(b);
    row.appendChild(wrap);
    return row;
  }
  function commitGeom(e, patch) {
    pushHistory();
    for (var k in patch) e[k] = patch[k];
    e.w = clamp(e.w, MIN, S.doc.w);
    e.h = clamp(e.h, MIN, S.doc.h);
    e.x = clampX(e.x, e.w);
    e.y = clampY(e.y, e.h);
    scheduleSave();
    paint();
  }
  // The same flag as the padlock in the Layers list. A locked element can still
  // be selected, but not moved or resized.
  function lockRow(e) {
    var row = el("label", "prow ed-lock");
    row.innerHTML =
      '<span class="plab"><i class="ph-bold ' +
      (e.locked ? "ph-lock-simple" : "ph-lock-simple-open") +
      '" aria-hidden="true"></i> Lock</span>';
    row.title = "Keep this element from being moved or resized";
    var cb = el("input");
    cb.type = "checkbox";
    cb.checked = !!e.locked;
    cb.addEventListener("change", function () {
      pushHistory();
      e.locked = cb.checked;
      scheduleSave();
      paint();
    });
    row.appendChild(cb);
    return row;
  }
  // Every other control in "Position and size" is off while the element is locked.
  function disableLockedGeom(mount) {
    mount
      .querySelectorAll(
        '[data-sec="position"] .prow:not(.ed-lock) input, [data-sec="position"] .prow button'
      )
      .forEach(function (c) {
        c.disabled = true;
      });
  }
  function arrangeGeom(mount, e) {
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-ruler"></i>Arrange'));
    mount.appendChild(lockRow(e));
    mount.appendChild(
      geomRow(
        "X · Y",
        numField("Element x position", e.x, 0, function (v) {
          commitGeom(e, { x: v });
        }),
        numField("Element y position", e.y, 0, function (v) {
          commitGeom(e, { y: v });
        })
      )
    );
    mount.appendChild(
      geomRow(
        "W · H",
        numField("Element width", e.w, MIN, function (v) {
          commitGeom(e, { w: v });
        }),
        numField("Element height", e.h, MIN, function (v) {
          commitGeom(e, { h: v });
        })
      )
    );
    // Crop only applies to a widget's rendered output (the ``.w`` shadow root).
    if (!e.kind || e.kind === "widget") mount.appendChild(cropRow(e));
    mount.appendChild(rotationRow(e));
    // Content scale and opacity are how it looks, not where it sits: the
    // inspector files them (and a widget's Dither, which follows) under Style.
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-paint-brush"></i>Render'));
    mount.appendChild(scaleRow(e));
    mount.appendChild(opacityRow(e));
  }

  // ---- properties -------------------------------------------------------
  // Front / Back / Duplicate / Delete. Rendered as rows like everything else;
  // the inspector moves them into its "…" menu (sectionize).
  function propRowBtns(mount, e) {
    var zr = el("div", "prow ed-act-row");
    zr.style.cssText = "display:flex;gap:6px;flex-wrap:wrap";
    var front = el("button", "minibtn", '<i class="ph-bold ph-arrow-line-up"></i> Front');
    var back = el("button", "minibtn", '<i class="ph-bold ph-arrow-line-down"></i> Back');
    var dup = el("button", "minibtn", '<i class="ph-bold ph-copy"></i> Duplicate');
    front.addEventListener("click", toFront);
    back.addEventListener("click", toBack);
    dup.addEventListener("click", duplicate);
    zr.appendChild(front);
    zr.appendChild(back);
    zr.appendChild(dup);
    mount.appendChild(zr);
    var del = el("div", "prow ed-act-row");
    var btn = el("button", "minibtn ed-danger", '<i class="ph-bold ph-trash"></i> Delete');
    btn.addEventListener(
      "click",
      e
        ? function () {
            deleteEl(e.id);
          }
        : deleteSel
    );
    del.appendChild(btn);
    mount.appendChild(del);
  }

  function renderGroupProps(mount) {
    mount.textContent = "";
    mount.appendChild(
      el("div", "psec", '<i class="ph-bold ph-align-center-horizontal"></i>Align in selection')
    );
    mount.appendChild(alignButtons("selection"));
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));

    mount.appendChild(
      el(
        "div",
        "psec",
        '<i class="ph-bold ph-arrows-out-line-horizontal"></i>Distribute &amp; size'
      )
    );
    var drow = el("div", "prow");
    drow.style.cssText = "display:flex;gap:6px;flex-wrap:wrap";
    [
      [
        "ph-arrows-horizontal",
        "Space H",
        function () {
          distribute("h");
        },
      ],
      [
        "ph-arrows-vertical",
        "Space V",
        function () {
          distribute("v");
        },
      ],
      [
        "ph-arrows-out-line-horizontal",
        "Width",
        function () {
          matchSize("w");
        },
      ],
      [
        "ph-arrows-out-line-vertical",
        "Height",
        function () {
          matchSize("h");
        },
      ],
    ].forEach(function (a) {
      var b = el("button", "minibtn", '<i class="ph-bold ' + a[0] + '"></i> ' + a[1]);
      b.addEventListener("click", a[2]);
      drow.appendChild(b);
    });
    mount.appendChild(drow);

    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-stack"></i>Group'));
    var grow = el("div", "prow");
    grow.style.cssText = "display:flex;gap:6px;flex-wrap:wrap";
    var grp = el("button", "minibtn", '<i class="ph-bold ph-link"></i> Group');
    var ungrp = el("button", "minibtn", '<i class="ph-bold ph-link-break"></i> Ungroup');
    grp.addEventListener("click", groupSel);
    ungrp.addEventListener("click", ungroupSel);
    grow.appendChild(grp);
    grow.appendChild(ungrp);
    mount.appendChild(grow);
    propRowBtns(mount, null);
  }

  // ---- decoration properties -------------------------------------------
  // Re-render just this element's decoration node with patched props (live
  // slider/colour preview without committing to state or full repaint).
  function previewDeco(e, patch) {
    var node = artboard.querySelector('[data-id="' + e.id + '"]');
    if (!node || !window.PanelsDecorate) return;
    var temp = {};
    for (var k in e) temp[k] = e[k];
    for (var p in patch) temp[p] = patch[p];
    var deco = PanelsDecorate.render(temp);
    deco.style.pointerEvents = "none";
    if (node.firstChild) node.replaceChild(deco, node.firstChild);
    else node.appendChild(deco);
  }
  function colorControl(e) {
    var row = el("div", "prow");
    row.style.cssText = "display:flex;flex-wrap:wrap;gap:6px";
    // data-theme so the Spectra token swatches resolve to the canvas theme.
    row.setAttribute("data-theme", S.doc.theme || "light");
    function pick(c) {
      pushHistory();
      e.color = c;
      scheduleSave();
      paint();
    }
    INKS.forEach(function (ink) {
      var s = el("span");
      var on = ink === e.color;
      s.style.cssText =
        "width:22px;height:22px;border-radius:6px;cursor:pointer;background:" +
        ink +
        (on
          ? ";outline:2px solid var(--t-accent);outline-offset:2px"
          : ";border:1px solid var(--t-border)");
      s.addEventListener("click", function () {
        pick(ink);
      });
      row.appendChild(s);
    });
    var native = el("input");
    native.type = "color";
    native.value = /^#[0-9a-fA-F]{6}$/.test(e.color || "") ? e.color : "#000000";
    native.style.cssText =
      "width:22px;height:22px;padding:0;border:1px solid var(--t-border);border-radius:6px;cursor:pointer;background:none";
    native.addEventListener("input", function () {
      previewDeco(e, { color: native.value });
    });
    native.addEventListener("change", function () {
      pick(native.value);
    });
    row.appendChild(native);
    return row;
  }
  function decoSlider(e, label, prop, min, max) {
    var row = el("div", "prow");
    row.innerHTML = '<span class="plab">' + label + "</span>";
    var wrap = el("span");
    wrap.style.cssText = "display:flex;align-items:center;gap:8px";
    var r = el("input");
    r.type = "range";
    r.min = min;
    r.max = max;
    r.value = e[prop];
    r.style.width = "96px";
    var val = el("span", "mono");
    val.textContent = e[prop];
    r.addEventListener("input", function () {
      var patch = {};
      patch[prop] = Number(r.value);
      val.textContent = r.value;
      previewDeco(e, patch);
    });
    r.addEventListener("change", function () {
      pushHistory();
      e[prop] = Number(r.value);
      scheduleSave();
      paint();
    });
    wrap.appendChild(r);
    wrap.appendChild(val);
    row.appendChild(wrap);
    return row;
  }
  // Flatten a data object into selectable dotted paths, tagging scalars vs
  // number-arrays so the field picker can hint what's chartable.
  function leafPaths(obj, prefix, out, depth) {
    out = out || [];
    depth = depth || 0;
    if (obj == null || depth > 4 || out.length > 200) return out;
    if (Array.isArray(obj)) {
      if (
        obj.some(function (v) {
          return typeof v === "number";
        })
      )
        out.push({ path: prefix, kind: "array" });
      if (obj.length && obj[0] && typeof obj[0] === "object")
        leafPaths(obj[0], prefix + ".0", out, depth + 1);
      return out;
    }
    if (typeof obj === "object") {
      Object.keys(obj).forEach(function (k) {
        leafPaths(obj[k], prefix ? prefix + "." + k : k, out, depth + 1);
      });
      return out;
    }
    if (prefix) out.push({ path: prefix, kind: typeof obj === "number" ? "number" : "scalar" });
    return out;
  }

  function renderHtmlProps(mount, e) {
    var svg = e.kind === "svg";
    mount.appendChild(
      el(
        "div",
        "psec",
        '<i class="ph-bold ' +
          (svg ? "ph-bezier-curve" : "ph-code") +
          '"></i>' +
          (svg ? "SVG" : "Custom HTML")
      )
    );
    mount.appendChild(
      el("div", "note", "Renders in a sandboxed iframe: markup + CSS only, no scripts or network.")
    );
    var fields = svg
      ? [
          ["SVG markup", "html", 8],
          ["CSS", "css", 4],
        ]
      : [
          ["HTML", "html", 6],
          ["CSS", "css", 5],
        ];
    fields.forEach(function (f) {
      var row = el("div", "prow");
      row.style.display = "block";
      row.innerHTML =
        '<span class="plab" style="display:block;margin-bottom:4px">' + f[0] + "</span>";
      var ta = el("textarea", "dinput");
      ta.rows = f[2];
      ta.value = e[f[1]] || "";
      ta.style.cssText = "width:100%;font-family:var(--t-font-mono);font-size:12px;resize:vertical";
      ta.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      ta.addEventListener("change", function () {
        pushHistory();
        e[f[1]] = ta.value;
        scheduleSave();
        paint();
      });
      row.appendChild(ta);
      mount.appendChild(row);
    });
    interactionSection(mount, e);
    arrangeGeom(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));
    propRowBtns(mount, e);
  }

  function renderDataProps(mount, e) {
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-database"></i>Data source'));
    var srow = el("div", "prow");
    srow.innerHTML = '<span class="plab">Widget</span>';
    var ssel = el("select", "psel");
    ssel.innerHTML =
      '<option value="">Choose…</option>' +
      (S.catalog || [])
        .map(function (w) {
          return '<option value="' + esc(w.key) + '">' + esc(w.name || w.key) + "</option>";
        })
        .join("");
    ssel.value = e.source || "";
    ssel.addEventListener("change", function () {
      pushHistory();
      e.source = ssel.value;
      e.options = {};
      e.field = "";
      scheduleSave();
      paint();
      renderProps();
    });
    srow.appendChild(ssel);
    mount.appendChild(srow);

    if (e.source) {
      var crow = el("div", "prow");
      crow.innerHTML = '<span class="plab">Options</span>';
      var cbtn = el("button", "minibtn", '<i class="ph-bold ph-sliders-horizontal"></i> Configure');
      cbtn.addEventListener("click", function () {
        openConfig(e.id);
      });
      crow.appendChild(cbtn);
      mount.appendChild(crow);

      var paths = leafPaths(dataFor(e), "", [], 0);
      var frow = el("div", "prow");
      frow.innerHTML = '<span class="plab">Field</span>';
      var fsel = el("select", "psel");
      var opts =
        '<option value="">Choose…</option>' +
        paths
          .slice(0, 120)
          .map(function (p) {
            return (
              '<option value="' +
              esc(p.path) +
              '">' +
              esc(p.path) +
              (p.kind === "array" ? " []" : "") +
              "</option>"
            );
          })
          .join("");
      if (
        e.field &&
        paths.every(function (p) {
          return p.path !== e.field;
        })
      ) {
        opts += '<option value="' + esc(e.field) + '">' + esc(e.field) + "</option>";
      }
      fsel.innerHTML = opts;
      fsel.value = e.field || "";
      fsel.addEventListener("change", function () {
        pushHistory();
        e.field = fsel.value;
        scheduleSave();
        paint();
      });
      frow.appendChild(fsel);
      mount.appendChild(frow);
    }

    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-chart-line"></i>Display'));
    var drow = el("div", "prow");
    drow.innerHTML = '<span class="plab">As</span>';
    var dsel = el("select", "psel");
    dsel.innerHTML = ["text", "number", "line", "bar", "sparkline"]
      .map(function (x) {
        return '<option value="' + x + '">' + x + "</option>";
      })
      .join("");
    dsel.value = e.display || "text";
    dsel.addEventListener("change", function () {
      pushHistory();
      e.display = dsel.value;
      scheduleSave();
      paint();
      renderProps();
    });
    drow.appendChild(dsel);
    mount.appendChild(drow);

    var isChart = e.display === "line" || e.display === "bar" || e.display === "sparkline";
    if (!isChart) {
      var textInput = function (label, prop) {
        var row = el("div", "prow");
        row.innerHTML = '<span class="plab">' + label + "</span>";
        var inp = el("input", "dinput");
        inp.value = e[prop] || "";
        inp.style.width = "100%";
        inp.addEventListener("pointerdown", function (ev) {
          ev.stopPropagation();
        });
        inp.addEventListener("change", function () {
          pushHistory();
          e[prop] = inp.value;
          scheduleSave();
          paint();
        });
        row.appendChild(inp);
        mount.appendChild(row);
      };
      textInput("Unit", "unit");
      if (e.display === "number") mount.appendChild(decoSlider(e, "Decimals", "precision", 0, 4));
      textInput("Label", "label");
      var fr = el("div", "prow");
      fr.innerHTML = '<span class="plab">Format</span>';
      var fin = el("input", "dinput");
      fin.value = e.format || "";
      fin.style.width = "100%";
      fin.placeholder = "HH:mm · MMM d · relative · 0.0";
      fin.title =
        "Optional: a date pattern (HH:mm, MMM d, ddd), 'relative', or a number pattern (0.0)";
      fin.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      fin.addEventListener("change", function () {
        pushHistory();
        e.format = fin.value.trim();
        scheduleSave();
        paint();
      });
      fr.appendChild(fin);
      mount.appendChild(fr);
      mount.appendChild(decoSlider(e, "Font size", "size", 0, 200));
      var arow = el("div", "prow");
      arow.innerHTML = '<span class="plab">Align</span>';
      var asel = el("select", "psel");
      asel.innerHTML = ["left", "center", "right"]
        .map(function (x) {
          return '<option value="' + x + '">' + x + "</option>";
        })
        .join("");
      asel.value = e.align || "left";
      asel.addEventListener("change", function () {
        pushHistory();
        e.align = asel.value;
        scheduleSave();
        paint();
      });
      arow.appendChild(asel);
      mount.appendChild(arow);
    }

    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-palette"></i>Colour'));
    mount.appendChild(colorControl(e));
    interactionSection(mount, e);
    arrangeGeom(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));
    propRowBtns(mount, e);
  }

  // Code sources switched to "API URL" in this session. Such a source has no
  // address yet, and the saved document cannot tell that apart from a source
  // with nothing chosen, so the choice is held here until an address is typed.
  var urlPicked = new WeakSet();

  function renderCodeProps(mount, e) {
    if (!e.sources) e.sources = [];
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-database"></i>Data sources'));
    mount.appendChild(
      el(
        "div",
        "note",
        "Add any number of widgets, or a raw API URL. Each lands at ctx.data.<name> for your JS."
      )
    );

    var URL_SRC = "__url__";
    var wOpts =
      '<option value="">Choose widget…</option>' +
      '<option value="' +
      URL_SRC +
      '">🔗 API URL (no widget)</option>' +
      (S.catalog || [])
        .map(function (w) {
          return '<option value="' + esc(w.key) + '">' + esc(w.name || w.key) + "</option>";
        })
        .join("");

    e.sources.forEach(function (s, idx) {
      var box = el("div", "prow");
      box.style.cssText =
        "display:block;border:1px solid var(--t-border);border-radius:8px;padding:8px;margin-bottom:6px";
      // name + remove
      var top = el("div");
      top.style.cssText = "display:flex;gap:6px;align-items:center;margin-bottom:6px";
      var nm = el("input", "dinput");
      nm.value = s.name || "";
      nm.placeholder = s.key || "name";
      nm.style.cssText = "flex:1;text-align:left;font:12px var(--t-font-mono)";
      nm.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      nm.addEventListener("change", function () {
        pushHistory();
        s.name = nm.value.trim();
        scheduleSave();
        paint();
        renderProps();
      });
      var rm = el("button", "minibtn", '<i class="ph-bold ph-trash"></i>');
      rm.title = "Remove source";
      rm.addEventListener("click", function () {
        pushHistory();
        e.sources.splice(idx, 1);
        scheduleSave();
        paint();
        renderProps();
      });
      top.appendChild(nm);
      top.appendChild(rm);
      box.appendChild(top);
      // source select: a widget/service key, or a raw API URL
      var isUrl = !!s.url || (!s.key && urlPicked.has(s));
      var wsel = el("select", "psel");
      wsel.innerHTML = wOpts;
      wsel.value = isUrl ? URL_SRC : s.key || "";
      wsel.addEventListener("change", function () {
        pushHistory();
        if (wsel.value === URL_SRC) {
          urlPicked.add(s);
          s.key = "";
          s.options = {};
          if (s.url == null) s.url = "";
          if (!s.name) s.name = "data";
        } else {
          urlPicked.delete(s);
          s.key = wsel.value;
          s.options = {};
          s.url = "";
          s.headers = {};
          if (!s.name) s.name = s.key;
        }
        scheduleSave();
        paint();
        renderProps();
      });
      box.appendChild(wsel);
      if (isUrl) {
        var uin = el("input", "dinput");
        uin.type = "url";
        uin.placeholder = "https://api.example.com/…";
        uin.value = s.url || "";
        uin.style.cssText =
          "width:100%;margin-top:6px;text-align:left;font:12px var(--t-font-mono)";
        uin.addEventListener("pointerdown", function (ev) {
          ev.stopPropagation();
        });
        uin.addEventListener("change", function () {
          pushHistory();
          s.url = uin.value.trim();
          scheduleSave();
          paint();
          renderProps();
        });
        box.appendChild(uin);
        var hin = el("textarea", "dinput");
        hin.placeholder = 'Headers JSON, optional: {"Authorization":"Bearer …"}';
        hin.value = s.headers && Object.keys(s.headers).length ? JSON.stringify(s.headers) : "";
        hin.rows = 2;
        hin.style.cssText =
          "width:100%;margin-top:6px;text-align:left;font:11px var(--t-font-mono)";
        hin.addEventListener("pointerdown", function (ev) {
          ev.stopPropagation();
        });
        hin.addEventListener("change", function () {
          var v = hin.value.trim();
          var parsed = {};
          if (v) {
            try {
              var o = JSON.parse(v);
              if (o && typeof o === "object") parsed = o;
            } catch {
              hin.value = "";
            }
          }
          pushHistory();
          s.headers = parsed;
          scheduleSave();
        });
        box.appendChild(hin);
        box.appendChild(
          el(
            "div",
            "note",
            "Fetched server-side (https, no loopback/private hosts). Arrives at ctx.data." +
              (s.name || "data") +
              "."
          )
        );
      } else if (s.key) {
        var cfg = el("button", "minibtn", '<i class="ph-bold ph-sliders-horizontal"></i> Options');
        cfg.style.marginTop = "6px";
        cfg.addEventListener("click", function () {
          openConfig(e.id, idx);
        });
        box.appendChild(cfg);
        var paths = leafPaths(dataForSrc({ key: s.key, options: s.options }), "", [], 0);
        if (paths.length) {
          var pre = el("pre");
          var nmv = s.name || s.key;
          pre.textContent = paths
            .slice(0, 16)
            .map(function (p) {
              return "ctx.data." + nmv + "." + p.path;
            })
            .join("\n");
          pre.style.cssText =
            "max-height:110px;overflow:auto;font:11px/1.4 var(--t-font-mono);" +
            "background:var(--t-surface-soft);padding:6px;border-radius:6px;margin:6px 0 0;white-space:pre";
          box.appendChild(pre);
        }
      }
      mount.appendChild(box);
    });

    var addb = el("button", "minibtn", '<i class="ph-bold ph-plus"></i> Add source');
    addb.style.cssText = "width:100%;margin-bottom:8px";
    addb.addEventListener("click", function () {
      pushHistory();
      e.sources.push({ key: "", options: {}, name: "" });
      scheduleSave();
      renderProps();
    });
    mount.appendChild(addb);

    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-brackets-curly"></i>Code'));
    mount.appendChild(
      el(
        "div",
        "note",
        "Sandboxed iframe: scripts on, remote images OK (&lt;img src=https://…&gt;), no script-fetch. " +
          "Sources arrive as ctx.data.<name> " +
          "(plus ctx.options, ctx.w, ctx.h). Runs once at render. Available when referenced: " +
          "Chart.js + datalabels, canvas-gauges, dayjs, qrcode, marked, chroma, SVG.js, and " +
          'Phosphor icons (<i class="ph-bold ph-heart">).'
      )
    );
    var edit = el(
      "button",
      "minibtn",
      '<i class="ph-bold ph-code"></i> Edit code (HTML / CSS / JS)'
    );
    edit.style.cssText = "width:100%";
    edit.addEventListener("click", function () {
      openCodeEditor(e.id);
    });
    mount.appendChild(edit);
    var sizes =
      "HTML " +
      (e.html || "").length +
      " · CSS " +
      (e.css || "").length +
      " · JS " +
      (e.js || "").length +
      " chars";
    mount.appendChild(el("div", "note", sizes));

    actionsCard(mount, e);
    interactionSection(mount, e);
    arrangeGeom(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));
    propRowBtns(mount, e);
  }

  // Inspector for a touch-v3 primitive: name, label (button/switch), and the
  // interaction section (entity binding + range + action picker). No color/fill
  // controls: the firmware draws the control, not the render. The one state
  // cue is a bound button (Entity set), drawn filled while the entity is on.
  function renderPrimitiveProps(mount, e) {
    var name =
      { button: "Button", switch: "Switch", slider: "Slider", stepper: "Stepper" }[e.kind] ||
      "Control";
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-hand-tap"></i>' + name));
    if (e.kind === "button" || e.kind === "switch") {
      var lrow = el("div", "prow");
      lrow.style.cssText = "display:flex;align-items:center;gap:8px;margin-bottom:6px";
      var lab = el("label");
      lab.textContent = "Label";
      lab.style.cssText = "flex:0 0 92px;font-size:12px;color:var(--t-muted, #6b6b6b)";
      var lin = el("input", "dinput");
      lin.value = e.label || "";
      lin.style.flex = "1";
      lin.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      lin.addEventListener("change", function () {
        pushHistory();
        e.label = lin.value;
        scheduleSave();
        paint();
      });
      lrow.appendChild(lab);
      lrow.appendChild(lin);
      mount.appendChild(lrow);
    }
    if (e.kind === "button") {
      mount.appendChild(decoSlider(e, "Label px", "size", 0, 200));
      var labelHint = el("div", "muted");
      labelHint.style.cssText = "font-size:11px;margin:0 0 8px";
      labelHint.textContent =
        "0 uses the default. A custom size draws the button on the server. State changes appear on refresh.";
      mount.appendChild(labelHint);
      var irow = el("div", "prow");
      irow.innerHTML = '<span class="plab">Icon</span>';
      var ibtn = el(
        "button",
        "minibtn",
        e.icon
          ? '<i class="ph-bold ph-' + esc(e.icon) + '"></i> ' + esc(e.icon)
          : '<i class="ph-bold ph-plus"></i> Add icon'
      );
      ibtn.addEventListener("click", function () {
        openIconPicker(e);
      });
      irow.appendChild(ibtn);
      mount.appendChild(irow);
    }
    interactionSection(mount, e);
    arrangeGeom(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));
    propRowBtns(mount, e);
  }

  function renderDecoProps(mount, e) {
    mount.textContent = "";
    if (e.kind === "hotspot") {
      interactionSection(mount, e);
      arrangeGeom(mount, e);
      mount.appendChild(
        el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas')
      );
      mount.appendChild(alignButtons("canvas"));
      propRowBtns(mount, e);
      return;
    }
    if (isPrimitive(e.kind)) {
      renderPrimitiveProps(mount, e);
      return;
    }
    if (e.kind === "html" || e.kind === "svg") {
      renderHtmlProps(mount, e);
      return;
    }
    if (e.kind === "code") {
      renderCodeProps(mount, e);
      return;
    }
    if (e.kind === "data") {
      renderDataProps(mount, e);
      return;
    }
    var name =
      { text: "Text", rect: "Rectangle", ellipse: "Circle", line: "Line", icon: "Icon" }[e.kind] ||
      "Shape";
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-shapes"></i>' + name));

    if (e.kind === "text") {
      var trow = el("div", "prow");
      trow.innerHTML = '<span class="plab">Text</span>';
      var tin = el("input", "dinput ed-wide");
      tin.value = e.text || "";
      tin.addEventListener("input", function () {
        previewDeco(e, { text: tin.value });
      });
      tin.addEventListener("change", function () {
        pushHistory();
        e.text = tin.value;
        scheduleSave();
      });
      tin.addEventListener("pointerdown", function (ev) {
        ev.stopPropagation();
      });
      trow.appendChild(tin);
      mount.appendChild(trow);
      mount.appendChild(decoSlider(e, "Font size", "size", 0, 200)); // 0 = auto from box
      var alrow = el("div", "prow");
      alrow.innerHTML = '<span class="plab">Align</span>';
      var alsel = el("select", "psel");
      alsel.innerHTML = ["left", "center", "right"]
        .map(function (x) {
          return '<option value="' + x + '">' + x + "</option>";
        })
        .join("");
      alsel.value = e.align || "left";
      alsel.addEventListener("change", function () {
        pushHistory();
        e.align = alsel.value;
        scheduleSave();
        paint();
      });
      alrow.appendChild(alsel);
      mount.appendChild(alrow);
      var twrow = el("div", "prow");
      twrow.innerHTML = '<span class="plab">Weight</span>';
      var twsel = el("select", "psel");
      twsel.innerHTML = ["regular", "bold"]
        .map(function (x) {
          return '<option value="' + x + '">' + x + "</option>";
        })
        .join("");
      twsel.value = e.weight === "regular" ? "regular" : "bold";
      twsel.addEventListener("change", function () {
        pushHistory();
        e.weight = twsel.value;
        scheduleSave();
        paint();
      });
      twrow.appendChild(twsel);
      mount.appendChild(twrow);
    }

    if (e.kind === "icon") {
      var irow = el("div", "prow");
      irow.innerHTML = '<span class="plab">Icon</span>';
      var ibtn = el(
        "button",
        "minibtn",
        '<i class="ph-bold ph-' + (e.icon || "star") + '"></i> ' + esc(e.icon || "star")
      );
      ibtn.addEventListener("click", function () {
        openIconPicker(e);
      });
      irow.appendChild(ibtn);
      mount.appendChild(irow);
    }

    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-palette"></i>Colour'));
    mount.appendChild(colorControl(e));

    if (e.kind === "rect" || e.kind === "ellipse") {
      var frow = el("div", "prow");
      frow.innerHTML = '<span class="plab">Style</span>';
      var fbtn = el(
        "button",
        "minibtn",
        e.fill
          ? '<i class="ph-bold ph-square"></i> Filled'
          : '<i class="ph-bold ph-bounding-box"></i> Outlined'
      );
      fbtn.addEventListener("click", function () {
        pushHistory();
        e.fill = !e.fill;
        scheduleSave();
        renderProps();
        paint();
      });
      frow.appendChild(fbtn);
      mount.appendChild(frow);
      if (!e.fill) mount.appendChild(decoSlider(e, "Thickness", "stroke", 1, 20));
      if (e.kind === "rect") mount.appendChild(decoSlider(e, "Radius", "radius", 0, 80));
    } else if (e.kind === "line") {
      mount.appendChild(decoSlider(e, "Thickness", "stroke", 1, 40));
    } else if (e.kind === "icon") {
      var wrow = el("div", "prow");
      wrow.innerHTML = '<span class="plab">Weight</span>';
      var wsel = el("select", "psel");
      wsel.innerHTML = ["thin", "light", "regular", "bold", "fill", "duotone"]
        .map(function (x) {
          return '<option value="' + x + '">' + x + "</option>";
        })
        .join("");
      wsel.value = e.weight || "bold";
      wsel.addEventListener("change", function () {
        pushHistory();
        e.weight = wsel.value;
        scheduleSave();
        paint();
      });
      wrow.appendChild(wsel);
      mount.appendChild(wrow);
    }

    interactionSection(mount, e);
    arrangeGeom(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));
    propRowBtns(mount, e);
  }

  // ---- icon picker (reuses the drawer) ---------------------------------
  var iconNames = null;
  function loadIconNames(cb) {
    if (iconNames) {
      cb(iconNames);
      return;
    }
    if (!S.cfg.iconCssUrl) {
      cb([]);
      return;
    }
    fetch(S.cfg.iconCssUrl)
      .then(function (r) {
        return r.text();
      })
      .then(function (css) {
        var seen = {},
          out = [],
          re = /\.ph-bold\.ph-([a-z0-9-]+):before/g,
          m;
        while ((m = re.exec(css))) {
          if (!seen[m[1]]) {
            seen[m[1]] = 1;
            out.push(m[1]);
          }
        }
        iconNames = out;
        cb(out);
      })
      .catch(function () {
        cb([]);
      });
  }
  function openIconPicker(e) {
    var overlay = $("panels-drawer"),
      body = $("panels-drawer-body"),
      title = $("panels-drawer-title");
    if (!overlay || !body) return;
    title.textContent = "Pick an icon";
    body.dataset.eid = ""; // Save just closes; selection is immediate
    body.dataset.mode = "";
    setDrawerSaveLabel("Save source");
    setDrawerSaveHidden(false);
    body.innerHTML =
      '<input class="dinput wide" id="panels-icon-search" placeholder="Search icons…" style="width:100%;margin-bottom:8px" autocomplete="off">' +
      '<div class="icon-grid" id="panels-icon-grid"><div class="note" style="padding:10px">Loading…</div></div>';
    overlay.classList.add("open");
    loadIconNames(function (names) {
      var grid = $("panels-icon-grid"),
        search = $("panels-icon-search");
      if (!grid) return;
      function draw(q) {
        grid.textContent = "";
        var list = q
          ? names.filter(function (n) {
              return n.indexOf(q) >= 0;
            })
          : names;
        list.slice(0, 400).forEach(function (n) {
          var t = el("button", "icon-tile" + (n === e.icon ? " on" : ""));
          t.title = n;
          t.innerHTML = '<i class="ph-bold ph-' + n + '"></i>';
          t.addEventListener("click", function () {
            pushHistory();
            e.icon = n;
            scheduleSave();
            closeConfig();
            paint();
          });
          grid.appendChild(t);
        });
        if (!list.length) {
          var no = el("div", "note");
          no.style.padding = "10px";
          no.textContent = "No icons match.";
          grid.appendChild(no);
        }
      }
      if (search)
        search.addEventListener("input", function () {
          draw(search.value.trim().toLowerCase());
        });
      draw("");
    });
  }

  // ---- dashboard image assets (reuses the drawer) -----------------------
  // Per-dashboard image catalog: cache a remote image or upload one, and it's
  // stored in the dashboard's own folder and referenced by a stable local URL
  // (deleted with the dashboard). Beats hotlinking: no broken image when the
  // upstream is down, no third-party request on every render.
  function assetUrl(action) {
    return compUrl(S.cfg.canvasId, action);
  }
  function copyText(txt) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(txt).then(
        function () {
          setStatus("Copied image URL");
        },
        function () {
          setStatus(txt);
        }
      );
    } else {
      setStatus(txt);
    }
  }
  function setStatus(msg) {
    var s = $("panels-status");
    if (s) s.textContent = msg;
  }
  function prefixed(url) {
    return (window.TESSERAE_URL_PREFIX || "") + url;
  }
  // Drop an <img> for this asset into the selected code element (if one is), so
  // the user doesn't have to hand-type the tag. Otherwise just copy the URL.
  function insertAssetIntoCode(url) {
    var sel = selEls().filter(function (e) {
      return e.kind === "code";
    });
    if (!sel.length) {
      copyText(url);
      setStatus("No code element selected — URL copied");
      return;
    }
    var e = sel[0];
    pushHistory();
    var tag = '<img src="' + prefixed(url) + '" style="max-width:100%">';
    e.html = (e.html ? e.html + "\n" : "") + tag;
    scheduleSave();
    paint();
    renderProps();
    setStatus("Inserted image into code element");
  }
  function renderAssetList(listEl) {
    listEl.textContent = "Loading…";
    fetch(assetUrl("assets.json"))
      .then(function (r) {
        return r.json();
      })
      .then(function (j) {
        var items = (j && j.assets) || [];
        listEl.textContent = "";
        if (!items.length) {
          var note = el("div", "note");
          note.style.padding = "8px 2px";
          note.textContent = "No images yet. Cache a remote image by URL or upload one.";
          listEl.appendChild(note);
          return;
        }
        items.forEach(function (a) {
          var row = el("div", "prow");
          row.style.cssText =
            "display:flex;align-items:center;gap:8px;padding:6px;border:1px solid var(--t-border);border-radius:8px;margin-bottom:6px";
          var img = el("img");
          img.src = prefixed(a.url);
          img.style.cssText =
            "width:44px;height:44px;object-fit:contain;background:var(--t-surface-soft);border-radius:6px;flex:none";
          var meta = el("div");
          meta.style.cssText = "flex:1;min-width:0";
          var nm = el("div");
          nm.textContent = a.name;
          nm.style.cssText =
            "font:11px var(--t-font-mono);overflow:hidden;text-overflow:ellipsis;white-space:nowrap";
          var sz = el("div", "note");
          sz.textContent = Math.max(1, Math.round(a.bytes / 1024)) + " KB";
          meta.appendChild(nm);
          meta.appendChild(sz);
          var ins = el("button", "minibtn", '<i class="ph-bold ph-arrow-square-in"></i>');
          ins.title = "Insert into selected code element (or copy URL)";
          ins.addEventListener("click", function () {
            insertAssetIntoCode(a.url);
          });
          var cp = el("button", "minibtn", '<i class="ph-bold ph-copy"></i>');
          cp.title = "Copy local URL";
          cp.addEventListener("click", function () {
            copyText(prefixed(a.url));
          });
          var rm = el("button", "minibtn", '<i class="ph-bold ph-trash"></i>');
          rm.title = "Delete image";
          rm.addEventListener("click", function () {
            fetch(assetUrl("assets/" + encodeURIComponent(a.name) + "/delete"), {
              method: "POST",
            }).then(function () {
              renderAssetList(listEl);
            });
          });
          row.appendChild(img);
          row.appendChild(meta);
          row.appendChild(ins);
          row.appendChild(cp);
          row.appendChild(rm);
          listEl.appendChild(row);
        });
      })
      .catch(function () {
        listEl.textContent = "";
        var n = el("div", "note");
        n.textContent = "Couldn't load images.";
        listEl.appendChild(n);
      });
  }
  function openAssetsDrawer() {
    var overlay = $("panels-drawer"),
      body = $("panels-drawer-body"),
      title = $("panels-drawer-title");
    if (!overlay || !body) return;
    title.textContent = "Dashboard images";
    body.dataset.eid = "";
    body.dataset.mode = "";
    setDrawerSaveLabel("Save source");
    setDrawerSaveHidden(false);
    body.innerHTML =
      '<div class="note" style="margin-bottom:8px;line-height:1.5">Images cached here live in this dashboard\'s own folder and are referenced by a local URL, so they don\'t break if the source goes away and aren\'t re-fetched every render. Deleted with the dashboard.</div>' +
      '<div style="display:flex;gap:6px;margin-bottom:6px">' +
      '<input class="dinput" id="panels-asset-url" placeholder="https://…/image.png" style="flex:1;text-align:left" autocomplete="off">' +
      '<button class="minibtn" id="panels-asset-add">Cache</button></div>' +
      '<div style="margin-bottom:10px"><label class="minibtn" style="display:inline-block;cursor:pointer">' +
      '<i class="ph-bold ph-upload-simple"></i> Upload…<input type="file" id="panels-asset-file" accept="image/*" hidden></label>' +
      '<span class="note" id="panels-asset-msg" style="margin-left:8px"></span></div>' +
      '<div id="panels-asset-list"></div>';
    overlay.classList.add("open");
    var listEl = $("panels-asset-list");
    renderAssetList(listEl);
    var msg = $("panels-asset-msg");
    function addByUrl() {
      var inp = $("panels-asset-url");
      var url = (inp.value || "").trim();
      if (!url) return;
      msg.textContent = "Caching…";
      fetch(assetUrl("assets"), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: url }),
      })
        .then(function (r) {
          return r.json().then(function (j) {
            return { ok: r.ok, j: j };
          });
        })
        .then(function (res) {
          if (!res.ok) {
            msg.textContent = (res.j && res.j.error) || "Failed";
            return;
          }
          msg.textContent = "";
          inp.value = "";
          renderAssetList(listEl);
        })
        .catch(function () {
          msg.textContent = "Failed";
        });
    }
    $("panels-asset-add").addEventListener("click", addByUrl);
    $("panels-asset-url").addEventListener("keydown", function (ev) {
      if (ev.key === "Enter") addByUrl();
    });
    $("panels-asset-file").addEventListener("change", function () {
      var f = this.files && this.files[0];
      if (!f) return;
      msg.textContent = "Uploading…";
      var fd = new FormData();
      fd.append("file", f);
      fetch(assetUrl("assets"), { method: "POST", body: fd })
        .then(function (r) {
          return r.json().then(function (j) {
            return { ok: r.ok, j: j };
          });
        })
        .then(function (res) {
          msg.textContent = res.ok ? "" : (res.j && res.j.error) || "Failed";
          if (res.ok) renderAssetList(listEl);
        })
        .catch(function () {
          msg.textContent = "Failed";
        });
    });
  }

  // Nothing selected: the inspector shows the page itself (theme, size,
  // background), which used to be the left sidebar's Appearance card.
  function renderEmptyProps(mount) {
    mount.textContent = "";
    var note = el("div", "note ed-insp-hint");
    note.textContent = isPhone()
      ? "Tap something on the canvas to edit it, or set up the page here."
      : "Select something on the canvas to edit it, or set up the page here.";
    mount.appendChild(note);
    var ap = el("div");
    ap.id = "panels-appearance";
    mount.appendChild(ap);
    renderAppearance();
    // Lift the appearance rows (and their section headers) up a level so the
    // sectionizer sees one flat list.
    while (ap.firstChild) mount.insertBefore(ap.firstChild, ap);
    ap.remove();
  }

  // ---- inspector: grouped, folding sections ----------------------------
  // The per-kind renderers below write one flat list of rows with .psec
  // sub-headings. sectionize() then files those rows into folding sections
  // (Content / Position and size / Style / Data / Touch, or for the page
  // Theme / Size / Background) by heading, and moves the Front / Back /
  // Duplicate / Delete rows into the "…" menu. The renderers stay as they
  // were, so every field keeps its handler.
  var SECTIONS = {
    el: [
      ["content", "Content"],
      ["position", "Position and size"],
      ["style", "Style"],
      ["data", "Data"],
      ["touch", "Touch"],
    ],
    page: [
      ["page-theme", "Theme"],
      ["page-size", "Size"],
      ["page-bg", "Background"],
    ],
  };
  var SEC_OPEN_DEFAULT = {
    content: true,
    position: true,
    style: false,
    data: false,
    touch: false,
    "page-theme": true,
    "page-size": true,
    "page-bg": false,
  };
  // Heading text -> [section, keep the heading as a sub-label?]
  var SEC_OF = {
    Widget: ["content", 0],
    Display: ["content", 1],
    Code: ["content", 1],
    "Custom HTML": ["content", 0],
    SVG: ["content", 0],
    Text: ["content", 0],
    Rectangle: ["content", 0],
    Circle: ["content", 0],
    Line: ["content", 0],
    Icon: ["content", 0],
    Shape: ["content", 0],
    Button: ["content", 0],
    Switch: ["content", 0],
    Slider: ["content", 0],
    Stepper: ["content", 0],
    Control: ["content", 0],
    Group: ["content", 1],
    Arrange: ["position", 0],
    "Align to canvas": ["position", 1],
    "Align in selection": ["position", 1],
    "Distribute & size": ["position", 1],
    Render: ["style", 0],
    Colour: ["style", 1],
    "Zoom parts": ["style", 1],
    "Data source": ["data", 0],
    "Data sources": ["data", 0],
    Updates: ["data", 1],
    Interaction: ["touch", 0],
    Actions: ["touch", 1],
    "Page theme": ["page-theme", 0],
    "Page size": ["page-size", 0],
    "Page background": ["page-bg", 0],
  };
  function secOpenMap() {
    if (!S.secOpen) {
      try {
        S.secOpen = JSON.parse(localStorage.getItem("tesserae.panels.sections")) || {};
      } catch {
        S.secOpen = {};
      }
    }
    return S.secOpen;
  }
  function secIsOpen(key) {
    var m = secOpenMap();
    return key in m ? !!m[key] : !!SEC_OPEN_DEFAULT[key];
  }
  function setSecOpen(key, on) {
    secOpenMap()[key] = !!on;
    try {
      localStorage.setItem("tesserae.panels.sections", JSON.stringify(S.secOpen));
    } catch {
      /* private mode */
    }
  }
  function sectionize(mount, set) {
    var order = SECTIONS[set];
    var buckets = {},
      actions = [],
      cur = order[0][0];
    order.forEach(function (o) {
      buckets[o[0]] = [];
    });
    var lead = [];
    Array.prototype.slice.call(mount.childNodes).forEach(function (n) {
      if (n.nodeType !== 1) return;
      if (n.classList.contains("ed-act-row")) {
        actions.push(n);
        return;
      }
      if (n.classList.contains("ed-insp-hint")) {
        lead.push(n);
        return;
      }
      if (n.classList.contains("psec")) {
        var hit = SEC_OF[(n.textContent || "").trim()];
        if (hit && buckets[hit[0]]) {
          cur = hit[0];
          if (!hit[1]) return; // the section title says it already
        }
        n.classList.add("psub");
      }
      buckets[cur].push(n);
    });
    mount.textContent = "";
    lead.forEach(function (n) {
      mount.appendChild(n);
    });
    order.forEach(function (o) {
      var rows = buckets[o[0]];
      if (!rows.length) return;
      var open = secIsOpen(o[0]);
      var sec = el("div", "isec" + (open ? " is-open" : ""));
      sec.dataset.sec = o[0];
      var h = el("button", "isec-h");
      h.type = "button";
      h.setAttribute("aria-expanded", open ? "true" : "false");
      h.innerHTML =
        '<i class="ph-bold ph-caret-right isec-car" aria-hidden="true"></i><span></span>';
      h.querySelector("span").textContent = o[1];
      var body = el("div", "isec-b");
      body.hidden = !open;
      rows.forEach(function (n) {
        body.appendChild(n);
      });
      h.addEventListener("click", function () {
        var on = body.hidden;
        body.hidden = !on;
        sec.classList.toggle("is-open", on);
        h.setAttribute("aria-expanded", on ? "true" : "false");
        setSecOpen(o[0], on);
      });
      sec.appendChild(h);
      sec.appendChild(body);
      mount.appendChild(sec);
    });
    inspectorMenu(actions);
  }
  // The inspector head's "…" menu: the element's action rows, flattened to
  // one button per line.
  function inspectorMenu(rows) {
    var btn = $("panels-insp-more"),
      menu = $("panels-insp-menu");
    if (!btn || !menu) return;
    menu.textContent = "";
    menu.hidden = true;
    btn.setAttribute("aria-expanded", "false");
    var items = [];
    rows.forEach(function (r) {
      r.querySelectorAll("button").forEach(function (b) {
        items.push(b);
      });
    });
    btn.hidden = !items.length;
    items.forEach(function (b) {
      b.className = "ed-menu-i" + (b.classList.contains("ed-danger") ? " ed-danger" : "");
      b.setAttribute("role", "menuitem");
      b.addEventListener("click", function () {
        closeInspectorMenu();
      });
      menu.appendChild(b);
    });
  }
  function closeInspectorMenu() {
    var btn = $("panels-insp-more"),
      menu = $("panels-insp-menu");
    if (menu) menu.hidden = true;
    if (btn) btn.setAttribute("aria-expanded", "false");
  }
  // Title + size readout in the inspector head.
  function inspectorHead() {
    var t = $("panels-insp-title"),
      m = $("panels-insp-meta");
    if (!t) return;
    var n = selCount();
    var e = n === 1 ? byId(selArr()[0]) : null;
    if (n > 1) {
      t.textContent = n + " selected";
      if (m) m.textContent = "";
    } else if (e) {
      t.textContent = elLabel(e);
      if (m) m.textContent = Math.round(e.w) + "×" + Math.round(e.h);
    } else {
      t.textContent = "Page";
      if (m) m.textContent = S.doc.w + "×" + S.doc.h;
    }
  }

  function renderProps() {
    var mount = $("panels-data");
    if (!mount) return;
    inspectorHead();
    var e = selCount() === 1 ? byId(selArr()[0]) : null;
    if (selCount() > 1) renderGroupProps(mount);
    else if (!e) renderEmptyProps(mount);
    else if (!isWidget(e)) renderDecoProps(mount, e);
    else renderWidgetProps(mount, e);
    sectionize(mount, !e && selCount() <= 1 ? "page" : "el");
    if (e && e.locked) disableLockedGeom(mount);
  }

  function renderWidgetProps(mount, e) {
    mount.textContent = "";
    // Widget picker.
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-puzzle-piece"></i>Widget'));
    var wrow = el("div", "prow");
    wrow.innerHTML = '<span class="plab">Widget</span>';
    var wsel = el("select", "psel");
    var wopts = ['<option value="">— choose widget —</option>'];
    S.catalog.forEach(function (w) {
      wopts.push('<option value="' + esc(w.key) + '">' + esc(w.name || w.key) + "</option>");
    });
    wsel.innerHTML = wopts.join("");
    wsel.value = e.widget || "";
    wsel.addEventListener("change", function () {
      pushHistory();
      e.widget = wsel.value;
      var frs = fragmentsOf(e.widget);
      e.fragment = frs.length ? frs[0].id : "full";
      e.options = {};
      e.update_on_change = false;
      e.update_schedule = null;
      scheduleSave();
      paint();
    });
    wrow.appendChild(wsel);
    mount.appendChild(wrow);

    // Fragment picker (only when the widget declares more than the full one).
    var frags = fragmentsOf(e.widget);
    if (frags.length > 1) {
      var frow = el("div", "prow");
      frow.innerHTML = '<span class="plab">Shows</span>';
      var fsel = el("select", "psel");
      fsel.innerHTML = frags
        .map(function (f) {
          return '<option value="' + esc(f.id) + '">' + esc(f.label || f.id) + "</option>";
        })
        .join("");
      fsel.value = e.fragment || "full";
      fsel.addEventListener("change", function () {
        pushHistory();
        e.fragment = fsel.value;
        scheduleSave();
        paint();
      });
      frow.appendChild(fsel);
      mount.appendChild(frow);
    }

    // Configure (per-instance options drawer).
    if (e.widget) {
      var cfgrow = el("div", "prow");
      var cfg = el("button", "minibtn", '<i class="ph-bold ph-sliders"></i> Configure');
      cfg.style.width = "100%";
      cfg.style.justifyContent = "center";
      cfg.addEventListener("click", function () {
        openConfig(e.id);
      });
      cfgrow.appendChild(cfg);
      mount.appendChild(cfgrow);
    }

    // Host-owned placement update policies. Widgets declare which triggers
    // they support; each element opts in independently and defaults off.
    var selectedWidget = widgetFor(e.widget);
    var scheduledSpecs =
      selectedWidget && Array.isArray(selectedWidget.updates_on_schedule)
        ? selectedWidget.updates_on_schedule
        : [];
    if (selectedWidget && (selectedWidget.updates_on_change || scheduledSpecs.length)) {
      mount.appendChild(el("div", "psec", '<i class="ph-bold ph-arrows-clockwise"></i>Updates'));
    }
    if (selectedWidget && selectedWidget.updates_on_change) {
      var urow = el("div", "prow");
      urow.innerHTML = '<span class="plab">Data changes</span>';
      var ubtn = el(
        "button",
        "minibtn",
        e.update_on_change
          ? '<i class="ph-bold ph-check-square"></i> Refresh'
          : '<i class="ph-bold ph-square"></i> Off'
      );
      ubtn.addEventListener("click", function () {
        pushHistory();
        e.update_on_change = !e.update_on_change;
        scheduleSave();
        paint();
      });
      urow.appendChild(ubtn);
      mount.appendChild(urow);
      mount.appendChild(
        el(
          "div",
          "note",
          "Refreshes only displays already showing this dashboard. It never selects or advances a page."
        )
      );
    }
    if (
      scheduledSpecs.some(function (spec) {
        return spec && spec.kind === "daily";
      })
    ) {
      var scheduleSpec =
        scheduledSpecs.find(function (spec) {
          return spec && spec.kind === "daily";
        }) || {};
      var srow = el("div", "prow");
      srow.innerHTML = '<span class="plab">Daily</span>';
      var sbtn = el(
        "button",
        "minibtn",
        e.update_schedule
          ? '<i class="ph-bold ph-check-square"></i> Refresh'
          : '<i class="ph-bold ph-square"></i> Off'
      );
      sbtn.addEventListener("click", function () {
        pushHistory();
        e.update_schedule = e.update_schedule ? null : { kind: "daily" };
        scheduleSave();
        paint();
      });
      srow.appendChild(sbtn);
      mount.appendChild(srow);
      mount.appendChild(
        el(
          "div",
          "note",
          "Uses the local day boundary by default. It refreshes or warms this dashboard without selecting it."
        )
      );

      if (e.update_schedule) {
        var timeDetails = el("details", "pdetails");
        if (e.update_schedule.at) timeDetails.open = true;
        timeDetails.appendChild(el("summary", "", "Custom time"));
        var timeRow = el("div", "prow");
        timeRow.innerHTML = '<span class="plab">Time</span>';
        var timeInput = el("input", "psel");
        timeInput.type = "time";
        timeInput.value = e.update_schedule.at || scheduleSpec.suggested_at || "07:00";
        timeRow.appendChild(timeInput);
        timeDetails.appendChild(timeRow);
        var timeActions = el("div", "prow");
        var useTime = el("button", "minibtn", "Use this time");
        useTime.type = "button";
        useTime.addEventListener("click", function () {
          if (!e.update_schedule) return;
          if (!timeInput.value || timeInput.value === e.update_schedule.at) return;
          pushHistory();
          e.update_schedule = { kind: "daily", at: timeInput.value };
          scheduleSave();
          paint();
        });
        timeActions.appendChild(useTime);
        if (e.update_schedule.at) {
          var useBoundary = el("button", "minibtn", "Use day boundary");
          useBoundary.type = "button";
          useBoundary.addEventListener("click", function () {
            if (!e.update_schedule) return;
            pushHistory();
            e.update_schedule = { kind: "daily" };
            scheduleSave();
            paint();
          });
          timeActions.appendChild(useBoundary);
        }
        timeDetails.appendChild(timeActions);
        timeDetails.appendChild(
          el("div", "note", "The suggested time is only a prefill; click Use this time to save it.")
        );
        mount.appendChild(timeDetails);
      }
    }

    // Fragment parts (scale individual pieces of the render).
    if (e.widget) partsSection(mount, e);

    // Arrange.
    arrangeGeom(mount, e);
    var drow = el("div", "prow");
    drow.innerHTML = '<span class="plab">Dither</span>';
    var dbtn = el(
      "button",
      "minibtn",
      e.dither
        ? '<i class="ph-bold ph-check-square"></i> On'
        : '<i class="ph-bold ph-square"></i> Flat'
    );
    dbtn.addEventListener("click", function () {
      pushHistory();
      e.dither = !e.dither;
      scheduleSave();
      renderProps();
    });
    drow.appendChild(dbtn);
    mount.appendChild(drow);
    interactionSection(mount, e);
    mount.appendChild(el("div", "psec", '<i class="ph-bold ph-frame-corners"></i>Align to canvas'));
    mount.appendChild(alignButtons("canvas"));

    propRowBtns(mount, e);
  }

  // ---- helpers ----------------------------------------------------------
  function byId(id) {
    return (
      S.doc.els.filter(function (e) {
        return e.id === id;
      })[0] || null
    );
  }
  function deleteEl(id) {
    pushHistory();
    S.doc.els = S.doc.els.filter(function (e) {
      return e.id !== id;
    });
    S.sel.delete(id);
    scheduleSave();
    paint();
  }
  function deleteSel() {
    if (!S.sel.size) return;
    pushHistory();
    S.doc.els = S.doc.els.filter(function (e) {
      return !S.sel.has(e.id);
    });
    S.sel = new Set();
    scheduleSave();
    paint();
  }

  function scheduleSave() {
    S.dirty = true; // local edits not yet persisted — used by live-sync to avoid clobbering
    var status = $("panels-status");
    if (status) status.textContent = "saving…";
    clearTimeout(S.saveTimer);
    S.saveTimer = setTimeout(save, 400);
  }
  // Flush any pending debounce and write immediately (Save button, Cmd/Ctrl+S).
  function saveNow() {
    clearTimeout(S.saveTimer);
    var status = $("panels-status");
    if (status) status.textContent = "saving…";
    save();
  }
  function save() {
    S.saving = true;
    fetch(S.cfg.saveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(S.doc),
    })
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function (resp) {
        S.dirty = false;
        if (resp && resp.rev) S.rev = resp.rev; // so live-sync recognises our own write
        var s = $("panels-status");
        if (s) s.textContent = "saved";
      })
      .catch(function () {
        var s = $("panels-status");
        if (s) s.textContent = "save failed";
      })
      .then(function () {
        S.saving = false;
        // A change event that arrived while this write was in flight may be
        // this write's own echo; now that S.rev is known, look again.
        var held = S.heldExt;
        S.heldExt = null;
        if (held) onExternalChange(held);
      });
  }

  // ---- live sync: reflect external edits (e.g. the MCP agent) -----------
  // An agent builds one call at a time, so a wholesale repaint throws away the
  // one thing worth seeing: WHICH element just arrived. hydrateDoc diffs the
  // incoming doc against the current one and marks each element add / edit /
  // stream; elNode stamps the mark on the wrapper and the CSS draws it landing.

  // Changing any of these rebakes every mounted widget's tokens, so the diff is
  // pointless: everything remounts and nothing is singled out.
  var APPEARANCE_KEYS = ["theme", "style", "font", "bg", "bg_image", "bg_fit", "w", "h"];
  // How long an add / edit mark lingers. Long enough for the animation to play,
  // short enough that an unrelated repaint doesn't replay it.
  var MARK_MS = 900;
  // A code element streaming in changes on every append_code chunk. Hold it in
  // one continuous "streaming" state until the chunks stop, rather than
  // flashing "edited" a dozen times. Long enough to bridge an agent's think
  // time between chunks, so the underline doesn't blink out mid-build.
  var STREAM_IDLE_MS = 9000;

  function elFp(e) {
    try {
      return JSON.stringify(e);
    } catch {
      return String(e && e.id);
    }
  }

  function diffEls(prev, next) {
    var was = {};
    (prev || []).forEach(function (e) {
      if (e && e.id) was[e.id] = elFp(e);
    });
    var marks = {};
    (next || []).forEach(function (e) {
      if (!e || !e.id) return;
      var before = was[e.id];
      if (before === undefined) marks[e.id] = "add";
      else if (before !== elFp(e)) marks[e.id] = e.kind === "code" ? "stream" : "edit";
    });
    return marks;
  }

  // Marks expire on their own so they don't outlive the burst that set them.
  // A streaming element's timer is pushed back by every chunk; when it finally
  // fires the class comes off the live node without a repaint.
  function armMark(id, kind) {
    clearTimeout(S.markT[id]);
    S.markT[id] = setTimeout(
      function () {
        delete S.marks[id];
        delete S.markT[id];
        var node = artboard && artboard.querySelector('[data-id="' + id + '"]');
        if (node) node.classList.remove("is-arriving", "is-edited", "is-streaming");
      },
      kind === "stream" ? STREAM_IDLE_MS : MARK_MS
    );
  }

  // Rebuild the editor from a fresh doc without a page reload. ``opts.live``
  // means this is an external edit landing mid-session (agent), not a first
  // load or a discard-and-reload, so it earns the arrival treatment.
  function hydrateDoc(doc, opts) {
    var prev = S.doc || {};
    var live = !!(opts && opts.live);
    doc = doc || {};
    if (!doc.els) doc.els = [];
    var reskin = APPEARANCE_KEYS.some(function (k) {
      return prev[k] !== doc[k];
    });
    S.marks = live && !reskin ? diffEls(prev.els, doc.els) : {};
    Object.keys(S.marks).forEach(function (id) {
      armMark(id, S.marks[id]);
    });

    S.doc = doc;
    S.rev = S.doc.rev || null;
    S.dirty = false;
    S.past = [];
    S.future = []; // history is relative to the old doc; drop it
    // Only a reskin needs the wholesale remount (token-baking widgets have to
    // repaint); otherwise fpOf already remounts just the elements that changed,
    // so untouched widgets keep their live host and don't flicker.
    if (reskin || !live) S.mount = {};
    // Keep the operator's selection across an agent edit when the element is
    // still there; a build that appends elsewhere shouldn't clear the inspector.
    var keep =
      live && !reskin
        ? Array.from(S.sel).filter(function (id) {
            return doc.els.some(function (e) {
              return e.id === id;
            });
          })
        : [];
    setSel(keep);
    renderAppearance();
    applyAppearance();
    var title = $("panels-title");
    if (title) title.textContent = S.doc.name || "Untitled Panel";
    var st = $("panels-status");
    if (st && st.textContent === "loading…") st.textContent = "saved";
    syncDeviceSelection();
    paint();
  }

  function initLiveSync() {
    // Tess may finish a write between the initial GET and the stream opening.
    document.addEventListener("tess:refresh", function () {
      onExternalChange();
    });
    document.addEventListener("tess:leave", function (event) {
      if (S.dirty || S.saving) event.preventDefault();
    });
    if (!S.cfg.streamUrl || typeof EventSource === "undefined") return;
    var es;
    try {
      es = new EventSource(S.cfg.streamUrl);
    } catch {
      return;
    }
    es.addEventListener("changed", function (ev) {
      onExternalChange(ev.data);
    });
  }

  // A save landed on the server. Ignore our own writes (same rev); otherwise
  // pull the new doc and repaint — unless we have unsaved local edits, in which
  // case offer a non-destructive reload so the agent can't clobber the user.
  function onExternalChange(rev) {
    if (rev && rev === S.rev) return;
    if (S.saving) {
      S.heldExt = rev || "?";
      return;
    }
    if (S.dirty) {
      showExternalBanner();
      return;
    }
    fetch(S.cfg.docUrl)
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function (doc) {
        if (doc.rev && doc.rev === S.rev) return;
        if (S.dirty) {
          showExternalBanner();
          return;
        } // a local edit raced in
        closeConfig();
        hideExternalBanner();
        hydrateDoc(doc, { live: true });
        flashLiveBadge();
      })
      .catch(function () {
        /* transient; the next event will retry */
      });
  }

  // ---- agent pipeline rail ---------------------------------------------
  // The rail (static/panels/agent-rail.js) narrates the MCP agent's calls. It
  // only exists when the MCP feature is on, so everything here is optional.
  function initAgentRail() {
    if (!window.PanelsAgentRail || !S.cfg.agentStreamUrl) return;
    PanelsAgentRail.init(
      { streamUrl: S.cfg.agentStreamUrl, canvasId: S.cfg.canvasId, noteUrl: S.cfg.agentNoteUrl },
      { onMoved: offerFollow }
    );
  }

  // The agent started working on a DIFFERENT dashboard. Following is on by
  // default (shared preference with the admin shell's toast), but never while
  // there are unsaved local edits: the operator's work outranks the agent's.
  var FOLLOW_KEY = "tesserae-agent-follow";
  var FOLLOW_DELAY_MS = 4000;
  function followEnabled() {
    try {
      return localStorage.getItem(FOLLOW_KEY) !== "off";
    } catch {
      return true;
    }
  }
  function canvasHref(id) {
    return (S.cfg.canvasUrlTpl || "").replace("__ID__", id);
  }
  function offerFollow(pageId, pageName) {
    if (!pageId || !canvasHref(pageId)) return;
    if (document.querySelector("#ada[data-working], #ada-surface[open]")) return;
    var auto = followEnabled() && !S.dirty;
    var name = pageName || "another dashboard";
    var b = $("panels-agent-move");
    if (!b) {
      b = el("div", "ag-move");
      b.id = "panels-agent-move";
      document.body.appendChild(b);
    }
    var left = auto ? Math.round(FOLLOW_DELAY_MS / 1000) : 0;
    function draw() {
      b.innerHTML =
        '<span class="ag-move-t">The agent moved to <b></b></span>' +
        '<button type="button" class="ag-move-b" data-stay>Stay here</button>' +
        '<button type="button" class="ag-move-b accent" data-go>' +
        (left > 0 ? "Follow in " + left + "…" : "Open it") +
        "</button>";
      b.querySelector("b").textContent = name;
      b.querySelector("[data-go]").addEventListener("click", function () {
        window.location.href = canvasHref(pageId);
      });
      b.querySelector("[data-stay]").addEventListener("click", function () {
        clearInterval(S.followT);
        S.followT = null;
        b.classList.remove("show");
      });
      b.classList.add("show");
    }
    draw();
    clearInterval(S.followT);
    if (!auto) return;
    S.followT = setInterval(function () {
      left -= 1;
      if (left <= 0) {
        clearInterval(S.followT);
        S.followT = null;
        // A local edit that raced in cancels the jump.
        if (S.dirty || document.querySelector("#ada[data-working], #ada-surface[open]")) {
          draw();
          return;
        }
        window.location.href = canvasHref(pageId);
        return;
      }
      draw();
    }, 1000);
  }

  function flashLiveBadge() {
    var s = $("panels-status");
    if (!s) return;
    s.textContent = "updated by agent";
    s.classList.add("live-flash");
    clearTimeout(S.liveFlashT);
    S.liveFlashT = setTimeout(function () {
      s.classList.remove("live-flash");
      s.textContent = "saved";
    }, 1600);
  }

  function showExternalBanner() {
    var b = $("panels-extbanner");
    if (b) {
      b.classList.add("show");
      return;
    }
    b = el("div", "ext-banner show");
    b.id = "panels-extbanner";
    b.innerHTML =
      '<i class="ph-bold ph-arrows-clockwise"></i>' +
      "<span>This dashboard changed externally.</span>" +
      '<button type="button" class="ext-reload">Discard my changes &amp; reload</button>';
    b.querySelector(".ext-reload").addEventListener("click", function () {
      fetch(S.cfg.docUrl)
        .then(function (r) {
          return r.json();
        })
        .then(function (doc) {
          closeConfig();
          hideExternalBanner();
          hydrateDoc(doc);
          flashLiveBadge();
        });
    });
    document.body.appendChild(b);
  }

  function hideExternalBanner() {
    var b = $("panels-extbanner");
    if (b) b.classList.remove("show");
  }

  // ---- per-element config drawer ---------------------------------------
  function openConfig(eid, srcIdx) {
    var e = byId(eid);
    if (!e) return;
    var hasSidx = typeof srcIdx === "number" && srcIdx >= 0 && e.sources && e.sources[srcIdx];
    var key = hasSidx ? e.sources[srcIdx].key : sourceOf(e);
    var opts = hasSidx ? e.sources[srcIdx].options || {} : e.options || {};
    if (!key) return;
    var w = widgetFor(key);
    var overlay = $("panels-drawer"),
      body = $("panels-drawer-body"),
      title = $("panels-drawer-title");
    if (!overlay || !body || !S.cfg.sourceFormUrl) return;
    title.textContent = (w ? w.name : key) + " · configure";
    body.innerHTML = '<div class="note" style="padding:12px">Loading…</div>';
    body.dataset.eid = eid;
    body.dataset.mode = "source";
    setDrawerSaveLabel("Save source");
    setDrawerSaveHidden(false);
    body.dataset.sidx = hasSidx ? String(srcIdx) : "";
    overlay.classList.add("open");
    fetch(S.cfg.sourceFormUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        key: key,
        sid: e.id,
        options: opts,
        cell_w: Math.round(e.w),
        cell_h: Math.round(e.h),
      }),
    })
      .then(function (r) {
        return r.ok ? r.text() : Promise.reject(r.status);
      })
      .then(function (html) {
        if (body.dataset.eid !== eid) return;
        body.innerHTML = html;
        var tc = window.tesseraeComponents;
        if (tc) {
          if (tc.attachLocationSearch) tc.attachLocationSearch(body);
          if (tc.attachSliders) tc.attachSliders(body);
          if (tc.attachPresetNumbers) tc.attachPresetNumbers(body);
          // HA entity picker filter box (#130): dead without this in the
          // drawer since the form is injected after page load.
          if (tc.attachMultiSelect) tc.attachMultiSelect(body);
          // Options that only apply in some modes (show_if).
          if (tc.attachShowIf) tc.attachShowIf(body);
        }
        // Icon picker + per-entity label/icon/format overrides (#130). Both
        // bindAll passes are idempotent and only touch the freshly-injected
        // drawer nodes; entity-overrides renders one icon picker per ticked
        // entity, so bind it before the icon picker.
        if (window.tesseraeEntityOverridesBindAll) window.tesseraeEntityOverridesBindAll();
        if (window.tesseraeIconPickerBindAll) window.tesseraeIconPickerBindAll();
      })
      .catch(function () {
        body.innerHTML = '<div class="note" style="padding:12px">Failed to load options.</div>';
      });
  }
  function closeConfig() {
    var overlay = $("panels-drawer");
    if (overlay) overlay.classList.remove("open");
  }

  // ---- dashboard settings drawer ---------------------------------------
  //
  // The values this dashboard asks whoever sets it up (#237), in the same
  // slide-out the source config uses. The fields come from the server as the
  // fragment the standalone settings page includes, so the two surfaces can't
  // drift; the drawer only supplies the save.

  function formValues(root) {
    var form = new FormData();
    root.querySelectorAll("input,select,textarea").forEach(function (node) {
      if (!node.name) return;
      if (node.type === "checkbox" || node.type === "radio") {
        if (node.checked) form.append(node.name, node.value || "on");
      } else if (node.tagName === "SELECT" && node.multiple) {
        Array.prototype.forEach.call(node.selectedOptions, function (o) {
          form.append(node.name, o.value);
        });
      } else {
        form.append(node.name, node.value);
      }
    });
    return form;
  }

  function openPageSettings() {
    var overlay = $("panels-drawer"),
      body = $("panels-drawer-body"),
      title = $("panels-drawer-title");
    if (!overlay || !body || !S.cfg.configureFormUrl) return;
    // Settings writes rewrite element options server-side, and we re-hydrate
    // from the response. Flush any pending local edit first so that re-hydrate
    // can't drop something the user just did on the canvas.
    if (S.dirty) saveNow();
    title.textContent = "Dashboard settings";
    body.dataset.eid = "";
    body.dataset.sidx = "";
    body.dataset.mode = "settings";
    body.innerHTML = '<div class="note" style="padding:12px">Loading…</div>';
    setDrawerSaveLabel("Save settings");
    overlay.classList.add("open");
    fetch(S.cfg.configureFormUrl)
      .then(function (r) {
        return r.ok ? r.text() : Promise.reject(r.status);
      })
      .then(function (html) {
        if (body.dataset.mode !== "settings") return; // drawer moved on
        body.innerHTML = html;
        var tc = window.tesseraeComponents;
        if (tc) {
          if (tc.attachLocationSearch) tc.attachLocationSearch(body);
          if (tc.attachSliders) tc.attachSliders(body);
          if (tc.attachPresetNumbers) tc.attachPresetNumbers(body);
          if (tc.attachMultiSelect) tc.attachMultiSelect(body);
        }
        var suggest = body.querySelector("[data-cfg-suggest]");
        if (suggest)
          suggest.addEventListener("click", function (ev) {
            ev.preventDefault();
            suggestPageSettings(suggest.getAttribute("formaction"));
          });
        // Nothing to save until something is declared.
        setDrawerSaveHidden(!body.querySelector("input,select,textarea"));
      })
      .catch(function () {
        body.innerHTML = '<div class="note" style="padding:12px">Failed to load settings.</div>';
      });
  }

  function suggestPageSettings(url) {
    if (!url) return;
    fetch(url, { method: "POST", headers: { Accept: "application/json" } })
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function () {
        openPageSettings();
      })
      .catch(function () {
        var s = $("panels-status");
        if (s) s.textContent = "suggest failed";
      });
  }

  function savePageSettings() {
    var body = $("panels-drawer-body");
    if (!body || !S.cfg.configureUrl) return;
    fetch(S.cfg.configureUrl, {
      method: "POST",
      headers: { Accept: "application/json" },
      body: formValues(body),
    })
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function () {
        // The write rewrote element options underneath us, so take the server's
        // document rather than trusting the one in memory. This also refreshes
        // S.rev, so the live-sync event our own write raises is a no-op instead
        // of an "changed externally" banner.
        closeConfig();
        return fetch(S.cfg.docUrl)
          .then(function (r) {
            return r.ok ? r.json() : Promise.reject(r.status);
          })
          .then(function (doc) {
            hydrateDoc(doc);
            var s = $("panels-status");
            if (s) s.textContent = "saved";
          });
      })
      .catch(function () {
        var s = $("panels-status");
        if (s) s.textContent = "settings save failed";
      });
  }

  function setDrawerSaveLabel(text) {
    var btn = $("panels-drawer-save");
    if (btn) btn.textContent = text;
  }
  function setDrawerSaveHidden(hidden) {
    var btn = $("panels-drawer-save");
    if (btn) btn.style.display = hidden ? "none" : "";
  }

  function saveConfig() {
    var body = $("panels-drawer-body");
    if (!body) return;
    if (body.dataset.mode === "settings") {
      savePageSettings();
      return;
    }
    var e = byId(body.dataset.eid);
    if (!e) {
      closeConfig();
      return;
    }
    var form = new FormData();
    body.querySelectorAll("input,select,textarea").forEach(function (node) {
      if (!node.name) return;
      if (node.type === "checkbox" || node.type === "radio") {
        if (node.checked) form.append(node.name, node.value || "on");
      } else if (node.tagName === "SELECT" && node.multiple) {
        Array.prototype.forEach.call(node.selectedOptions, function (o) {
          form.append(node.name, o.value);
        });
      } else {
        form.append(node.name, node.value);
      }
    });
    var sidx = body.dataset.sidx;
    var srcSel = sidx !== "" && e.sources && e.sources[+sidx] ? e.sources[+sidx] : null;
    form.append("key", srcSel ? srcSel.key : sourceOf(e));
    fetch(S.cfg.sourceOptionsUrl, { method: "POST", body: form })
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function (j) {
        pushHistory();
        if (srcSel) srcSel.options = j.options || {};
        else e.options = j.options || {};
        scheduleSave();
        closeConfig();
        paint();
        renderProps();
      })
      .catch(function () {
        var s = $("panels-status");
        if (s) s.textContent = "config save failed";
      });
  }

  // ---- collapsible + resizable sidebars --------------------------------
  var LW_MIN = 200,
    LW_MAX = 560,
    RW_MIN = 260,
    RW_MAX = 620;
  // Default column widths, narrower on smaller desktops so the canvas keeps
  // room; a width dragged by hand wins.
  function lwDef() {
    return window.innerWidth <= 1180 ? 232 : 272;
  }
  function rwDef() {
    return window.innerWidth <= 1180 ? 296 : 340;
  }
  function saveUi() {
    try {
      localStorage.setItem("tesserae.panels.ui", JSON.stringify(S.ui || {}));
    } catch {
      /* ignore */
    }
  }
  // Column widths go to CSS variables rather than an inline grid template, so
  // the phone layout (one column and a bottom sheet) can ignore them.
  function applyGridCols() {
    var root = $("panels-main");
    if (!root) return;
    var ui = S.ui || {};
    var lw = (ui.leftW || lwDef()) + "px",
      rw = (ui.rightW || rwDef()) + "px";
    root.style.setProperty("--ed-lw", ui.lcol ? "0px" : lw);
    root.style.setProperty("--ed-rw", ui.rcol ? "0px" : rw);
    root.classList.toggle("is-lcol", !!ui.lcol);
    root.classList.toggle("is-rcol", !!ui.rcol);
    var lb = $("panels-toggle-left"),
      rb = $("panels-toggle-right");
    if (lb) lb.classList.toggle("on", !ui.lcol);
    if (rb) rb.classList.toggle("on", !ui.rcol);
    var lh = $("panels-resize-left"),
      rh = $("panels-resize-right");
    if (lh) lh.style.display = ui.lcol ? "none" : "";
    if (rh) rh.style.display = ui.rcol ? "none" : "";
  }
  function wireSidebarToggle(btnId, flag) {
    var b = $(btnId);
    if (!b) return;
    b.addEventListener("click", function () {
      S.ui = S.ui || {};
      S.ui[flag] = !S.ui[flag];
      saveUi();
      applyGridCols();
    });
  }
  // Drag a thin handle to resize a sidebar. ``side`` is "left" | "right".
  function wireSidebarResize(handleId, side) {
    var h = $(handleId);
    if (!h) return;
    h.addEventListener("pointerdown", function (ev) {
      ev.preventDefault();
      S.ui = S.ui || {};
      var startX = ev.clientX;
      var startW = side === "left" ? S.ui.leftW || lwDef() : S.ui.rightW || rwDef();
      h.setPointerCapture(ev.pointerId);
      document.body.style.cursor = "col-resize";
      function move(m) {
        var dx = m.clientX - startX;
        var w = side === "left" ? startW + dx : startW - dx;
        if (side === "left") S.ui.leftW = Math.max(LW_MIN, Math.min(LW_MAX, w));
        else S.ui.rightW = Math.max(RW_MIN, Math.min(RW_MAX, w));
        applyGridCols();
      }
      function up() {
        h.releasePointerCapture(ev.pointerId);
        document.body.style.cursor = "";
        h.removeEventListener("pointermove", move);
        h.removeEventListener("pointerup", up);
        saveUi();
      }
      h.addEventListener("pointermove", move);
      h.addEventListener("pointerup", up);
    });
  }

  // ---- rich code editor (CodeMirror) for `code` elements ---------------
  var _cm = { html: null, css: null, js: null };
  var _codeEid = "";
  var _codePaintT = null;
  function scheduleCodePaint() {
    clearTimeout(_codePaintT);
    _codePaintT = setTimeout(paint, 250);
  }
  // Beautify one pane's source (js-beautify). Handles minified / one-line code
  // (e.g. what an MCP agent writes) into readable, indented text. No-op if the
  // beautifier isn't loaded or the source is empty.
  function beautify(field, src) {
    src = src || "";
    var b = window.beautifier; // js-beautify UMD exposes {js, css, html}
    if (!src.trim() || !b) return src;
    try {
      var opts = { indent_size: 2, wrap_line_length: 100, end_with_newline: false };
      if (field === "js" && b.js) return b.js(src, opts);
      if (field === "css" && b.css) return b.css(src, opts);
      if (field === "html" && b.html) return b.html(src, opts);
    } catch {
      /* leave as-is on any parse hiccup */
    }
    return src;
  }
  function formatCode() {
    ["html", "css", "js"].forEach(function (f) {
      var cm = _cm[f];
      if (!cm) return;
      var formatted = beautify(f, cm.getValue());
      if (formatted !== cm.getValue()) cm.setValue(formatted); // fires change -> saves
    });
    var st = $("panels-code-status");
    if (st) st.textContent = "Formatted";
  }
  function openCodeEditor(eid) {
    var e = byId(eid);
    var overlay = $("panels-code");
    if (!e || e.kind !== "code" || !overlay || typeof CodeMirror === "undefined") return;
    pushHistory(); // one undo reverts the whole edit session
    _codeEid = eid;
    overlay.classList.add("open");
    var modes = { html: "htmlmixed", css: "css", js: "javascript" };
    ["html", "css", "js"].forEach(function (f) {
      var host = $("panels-cm-" + f);
      if (!host) return;
      host.innerHTML = "";
      var cm = CodeMirror(host, {
        // Auto-format on open so one-line / minified code is readable.
        value: beautify(f, e[f] || ""),
        mode: modes[f],
        lineNumbers: true,
        lineWrapping: true,
        matchBrackets: true,
        autoCloseBrackets: true,
        tabSize: 2,
        indentUnit: 2,
        viewportMargin: Infinity,
      });
      cm.on("change", function () {
        var el = byId(_codeEid);
        if (!el) return;
        var v = cm.getValue();
        if (el[f] === v) return;
        el[f] = v;
        scheduleSave();
        scheduleCodePaint();
        var st = $("panels-code-status");
        if (st) st.textContent = "Saving…";
      });
      _cm[f] = cm;
      setTimeout(function () {
        cm.refresh();
      }, 0);
    });
  }
  function closeCodeEditor() {
    var overlay = $("panels-code");
    if (overlay) overlay.classList.remove("open");
    renderProps(); // refresh the char-count summary in the inspector
  }

  // ---- accurate preview (server render) --------------------------------
  // Saves the doc, then shows the real headless render at panel resolution in
  // the drawer, the same pipeline a Send screenshots.
  function openPreview() {
    var overlay = $("panels-drawer"),
      body = $("panels-drawer-body"),
      title = $("panels-drawer-title");
    if (!overlay || !body || !S.cfg.previewUrl) return;
    title.textContent = "Panel preview";
    body.dataset.eid = "";
    body.dataset.mode = "";
    setDrawerSaveLabel("Save source");
    setDrawerSaveHidden(false);
    body.innerHTML = '<div class="note" style="padding:12px">Rendering at panel resolution…</div>';
    overlay.classList.add("open");
    fetch(S.cfg.saveUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(S.doc),
    })
      .then(function () {
        return fetch(S.cfg.previewUrl + "?t=" + Date.now());
      })
      .then(function (r) {
        if (!r.ok) return Promise.reject(r.status);
        return r.blob();
      })
      .then(function (blob) {
        var url = URL.createObjectURL(blob);
        body.textContent = "";
        var img = el("img");
        img.src = url;
        img.style.cssText =
          "width:100%;height:auto;display:block;border:1px solid var(--t-border);border-radius:8px";
        body.appendChild(img);
        var note = el("div", "note");
        note.style.padding = "8px 2px";
        note.textContent = "Rendered at the panel resolution via the same pipeline a Send uses.";
        body.appendChild(note);
      })
      .catch(function () {
        body.innerHTML =
          '<div class="note" style="padding:12px">Preview failed (the headless renderer may be unavailable).</div>';
      });
  }

  // ---- canvas switcher --------------------------------------------------
  function editorUrl(id) {
    return S.cfg.compBase + "/c/" + id;
  }
  function compUrl(id, action) {
    return S.cfg.compBase + "/c/" + id + "/" + action;
  }
  function canvasMenuEsc(ev) {
    if (ev.key === "Escape") closeCanvasMenu();
  }

  function closeCanvasMenu() {
    var m = document.querySelector(".canvas-menu:not([data-morph-leaving])");
    if (m) {
      if (window.TesseraeMorph) window.TesseraeMorph.remove(m);
      else m.remove();
    }
    document.removeEventListener("pointerdown", closeCanvasMenu);
    document.removeEventListener("keydown", canvasMenuEsc);
  }

  function toggleCanvasMenu(anchor) {
    if (document.querySelector(".canvas-menu:not([data-morph-leaving])")) {
      closeCanvasMenu();
      return;
    }
    var menu = el("div", "canvas-menu");
    menu.innerHTML =
      '<div class="cm-head"><span>Canvases</span><button class="cm-new"><i class="ph-bold ph-plus"></i>New</button></div>' +
      '<div class="cm-list"><div class="note" style="padding:10px 12px">Loading…</div></div>';
    document.body.appendChild(menu);
    var r = anchor.getBoundingClientRect();
    menu.style.left = Math.round(Math.max(8, Math.min(r.left, window.innerWidth - 296))) + "px";
    menu.style.top = Math.round(r.bottom + 6) + "px";
    menu.addEventListener("pointerdown", function (ev) {
      ev.stopPropagation();
    });
    menu.querySelector(".cm-new").addEventListener("click", createCanvas);
    setTimeout(function () {
      document.addEventListener("pointerdown", closeCanvasMenu);
    }, 0);
    document.addEventListener("keydown", canvasMenuEsc);
    loadCanvasList(menu.querySelector(".cm-list"));
  }

  function iconBtn(icon, title, fn) {
    var b = el("button", "cm-act", '<i class="ph-bold ' + icon + '"></i>');
    b.title = title;
    b.addEventListener("click", function (ev) {
      ev.stopPropagation();
      fn();
    });
    return b;
  }

  function navigateCanvas(href) {
    if (window.frameElement && window.frameElement.id === "ada-canvas") {
      document.dispatchEvent(new CustomEvent("tess:switch", { detail: href }));
    } else location.href = href;
  }

  function loadCanvasList(list) {
    fetch(S.cfg.compBase + "/canvases.json")
      .then(function (r) {
        return r.json();
      })
      .then(function (p) {
        var items = (p && p.canvases) || [];
        list.textContent = "";
        if (!items.length) {
          list.innerHTML = '<div class="note" style="padding:10px 12px">No canvases yet.</div>';
          return;
        }
        items.forEach(function (c) {
          var row = el("div", "cm-row" + (c.id === S.cfg.canvasId ? " on" : ""));
          var open = el(
            "button",
            "cm-open",
            '<span class="cm-name"></span><span class="cm-meta">' +
              c.w +
              "×" +
              c.h +
              " · " +
              c.elements +
              " el</span>"
          );
          open.querySelector(".cm-name").textContent = c.name;
          open.addEventListener("click", function () {
            if (c.id === S.cfg.canvasId) closeCanvasMenu();
            else navigateCanvas(editorUrl(c.id));
          });
          var acts = el("div", "cm-acts");
          acts.appendChild(
            iconBtn("ph-pencil-simple", "Rename", function () {
              renameCanvas(c);
            })
          );
          acts.appendChild(
            iconBtn("ph-copy", "Duplicate", function () {
              duplicateCanvas(c);
            })
          );
          acts.appendChild(
            iconBtn("ph-trash", "Delete", function () {
              deleteCanvas(c);
            })
          );
          row.appendChild(open);
          row.appendChild(acts);
          list.appendChild(row);
        });
      })
      .catch(function () {
        list.innerHTML = '<div class="note" style="padding:10px 12px">Failed to load.</div>';
      });
  }

  function createCanvas() {
    fetch(S.cfg.compBase + "/new", { method: "POST" })
      .then(function (r) {
        navigateCanvas(r.url);
      })
      .catch(function () {});
  }

  function renameCanvas(c) {
    var name = window.prompt("Rename canvas", c.name);
    if (name === null) return;
    name = name.trim();
    if (!name) return;
    fetch(compUrl(c.id, "rename"), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name }),
    }).then(function () {
      if (c.id === S.cfg.canvasId) {
        if (S.doc) S.doc.name = name;
        var t = $("panels-title");
        if (t) t.textContent = name;
      }
      var m = document.querySelector(".canvas-menu");
      if (m) loadCanvasList(m.querySelector(".cm-list"));
    });
  }

  function duplicateCanvas(c) {
    fetch(compUrl(c.id, "duplicate"), { method: "POST" })
      .then(function (r) {
        return r.json();
      })
      .then(function (p) {
        if (p && p.id) navigateCanvas(editorUrl(p.id));
      });
  }

  function deleteCanvas(c) {
    if (!window.confirm('Delete "' + c.name + '"? This cannot be undone.')) return;
    function done() {
      if (c.id === S.cfg.canvasId) {
        if (window.frameElement && window.frameElement.id === "ada-canvas") {
          window.parent.location.assign(S.cfg.compBase + "/");
        } else location.href = S.cfg.compBase + "/";
        return;
      }
      var m = document.querySelector(".canvas-menu");
      if (m) loadCanvasList(m.querySelector(".cm-list"));
    }
    function post(consent) {
      var url = compUrl(c.id, "delete") + (consent ? "?remove_from_lineups=1" : "");
      return fetch(url, { method: "POST", headers: { Accept: "application/json" } });
    }
    post(false).then(function (r) {
      if (r.status !== 409) {
        done();
        return;
      }
      // In a lineup: the server refuses until it is told to take it out too.
      return r
        .json()
        .catch(function () {
          return {};
        })
        .then(function (body) {
          var names = (body && body.lineups) || [];
          var gone = (body && body.would_delete_lineups) || [];
          var msg =
            '"' +
            c.name +
            '" is in the lineup' +
            (names.length === 1 ? " " : "s ") +
            names.join(", ") +
            ". Delete it and remove it from " +
            (names.length === 1 ? "it" : "them") +
            "?";
          if (gone.length) {
            msg +=
              " " +
              (gone.length === 1 ? "Lineup " : "Lineups ") +
              gone.join(", ") +
              (gone.length === 1 ? " has" : " have") +
              " no other dashboard and will be deleted too.";
          }
          if (!window.confirm(msg)) return;
          return post(true).then(function (r2) {
            if (r2.ok || r2.redirected) done();
            else window.alert('Could not delete "' + c.name + '".');
          });
        });
    });
  }

  // ---- devices + send ---------------------------------------------------
  // Multi-device: a canvas binds to any number of panels. Binding is a
  // checkbox popover (S.doc.device_ids is the list); Send fans out the one
  // render to every bound panel, each fitted/quantised to its own dims by the
  // server. Matching the artboard to a panel's resolution is a SEPARATE,
  // explicit per-device action (the ⤢ button), decoupled from binding so a
  // mixed-size fleet doesn't fight over one artboard.
  function initDevices() {
    var btn = $("panels-devices-btn");
    var pop = $("panels-devices-pop");
    var sendBtn = $("panels-send");
    if (btn && S.cfg.devicesUrl) {
      fetch(S.cfg.devicesUrl)
        .then(function (r) {
          return r.json();
        })
        .then(function (p) {
          S.devices = p.devices || [];
          buildDeviceList();
          syncDeviceSelection();
          if (location.hash === "#panels-devices-btn" && btn.offsetWidth) btn.click();
        })
        .catch(function () {
          /* no devices endpoint */
        });
      btn.addEventListener("click", function (e) {
        e.stopPropagation();
        toggleDevicePop();
      });
      btn.addEventListener("keydown", function (e) {
        if (e.key === "Enter" || e.key === " ") {
          e.preventDefault();
          toggleDevicePop();
        }
      });
      document.addEventListener("click", function (e) {
        if (pop && !pop.hidden && !pop.contains(e.target) && !btn.contains(e.target))
          hideDevicePop();
      });
      document.addEventListener("keydown", function (e) {
        if (e.key === "Escape") hideDevicePop();
      });
    }
    if (sendBtn) sendBtn.addEventListener("click", sendCanvas);
  }
  function toggleDevicePop() {
    var p = $("panels-devices-pop");
    if (p) {
      p.hidden ? showDevicePop() : hideDevicePop();
    }
  }
  function showDevicePop() {
    var p = $("panels-devices-pop");
    if (p) p.hidden = false;
  }
  function hideDevicePop() {
    var p = $("panels-devices-pop");
    if (p) p.hidden = true;
  }
  function buildDeviceList() {
    var list = $("panels-devices-list");
    var empty = $("panels-devices-empty");
    if (!list) return;
    list.innerHTML = "";
    if (empty) empty.hidden = !!S.devices.length;
    S.devices.forEach(function (d) {
      var row = document.createElement("label");
      row.className = "ed-devrow";
      var cb = document.createElement("input");
      cb.type = "checkbox";
      cb.value = d.id;
      cb.className = "panels-device-cb";
      cb.addEventListener("change", onDeviceToggle);
      var name = document.createElement("span");
      name.textContent = (d.name || d.id) + (d.w && d.h ? "  ·  " + d.w + "×" + d.h : "");
      row.appendChild(cb);
      row.appendChild(name);
      if (d.w && d.h) {
        var fit = document.createElement("button");
        fit.type = "button";
        fit.title = "Set the artboard to this panel's size (" + d.w + "×" + d.h + ")";
        fit.innerHTML = '<i class="ph-bold ph-arrows-out"></i>';
        fit.className = "ed-devfit";
        fit.addEventListener("click", function (e) {
          e.preventDefault();
          e.stopPropagation();
          if (d.w !== S.doc.w || d.h !== S.doc.h) setPanelSize(d.w, d.h);
          hideDevicePop();
        });
        row.appendChild(fit);
      }
      list.appendChild(row);
    });
  }
  function onDeviceToggle() {
    var ids = [];
    document.querySelectorAll(".panels-device-cb").forEach(function (cb) {
      if (cb.checked) ids.push(cb.value);
    });
    S.doc.device_ids = ids;
    updateDevicesLabel();
    scheduleSave();
  }
  function syncDeviceSelection() {
    var ids = (S.doc && S.doc.device_ids) || [];
    document.querySelectorAll(".panels-device-cb").forEach(function (cb) {
      cb.checked = ids.indexOf(cb.value) !== -1;
    });
    updateDevicesLabel();
  }
  function updateDevicesLabel() {
    var label = $("panels-devices-label");
    if (!label) return;
    var ids = (S.doc && S.doc.device_ids) || [];
    if (!ids.length) {
      label.textContent = "Choose devices…";
      return;
    }
    if (ids.length === 1) {
      var d = S.devices.filter(function (x) {
        return x.id === ids[0];
      })[0];
      label.textContent = d ? d.name || d.id : ids[0];
      return;
    }
    label.textContent = ids.length + " devices";
  }
  function sendCanvas() {
    var status = $("panels-status");
    var ids = (S.doc && S.doc.device_ids) || [];
    if (!ids.length) {
      if (status) status.textContent = "pick at least one device";
      // After this click finishes bubbling, or the outside-click handlers
      // would close what this opens.
      setTimeout(function () {
        if (isPhone()) openMore(true);
        showDevicePop();
      }, 0);
      return;
    }
    if (status) status.textContent = "sending…";
    fetch(S.cfg.sendUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ device_ids: ids }),
    })
      .then(function (r) {
        return r.json().then(function (j) {
          return { ok: r.ok, j: j };
        });
      })
      .then(function (res) {
        if (!status) return;
        var n = res.ok && res.j.sent ? res.j.sent.length : 0;
        // A sleeping frame only fetches it at its next check-in: say so.
        var waiting = ((res.ok && res.j.delivery) || []).filter(function (d) {
          return d.mode !== "live";
        });
        var sent = n
          ? "sent to " + n + " panel" + (n > 1 ? "s" : "")
          : (res.j && res.j.error) || "send failed";
        if (waiting.length === 1) sent = waiting[0].short + " (" + waiting[0].name + ")";
        else if (waiting.length)
          sent += " · " + waiting.length + " asleep, they pick it up at their next check-in";
        status.textContent = sent;
        status.title = waiting
          .map(function (d) {
            return d.text;
          })
          .join("\n");
      })
      .catch(function () {
        if (status) status.textContent = "send failed";
      });
  }

  // ---- panel size + simulate -------------------------------------------
  function setPanelSize(w, h) {
    pushHistory();
    S.doc.w = w;
    S.doc.h = h;
    S.doc.els.forEach(function (e) {
      e.w = Math.min(e.w, w);
      e.h = Math.min(e.h, h);
      e.x = clamp(e.x, MIN_ONSCREEN - e.w, w - MIN_ONSCREEN);
      e.y = clamp(e.y, MIN_ONSCREEN - e.h, h - MIN_ONSCREEN);
    });
    scheduleSave();
    paint();
  }
  function toggleSim() {
    S.sim = !S.sim;
    artboard.classList.toggle("sim", S.sim);
    var btn = $("panels-sim");
    if (btn) btn.classList.toggle("on", S.sim);
    paint(); // show/hide low-contrast warnings
  }

  // ---- touch-target overlay (issue #49) ---------------------------------
  // Fetches the region map a real render of this canvas would produce
  // (server-side extraction, so code-element markup and @name refs are
  // included) and draws each box over the artboard. Boxes are in canvas
  // pixels, 1:1 with the artboard.
  function regionSummary(r) {
    var bits = [];
    if (r.tap) bits.push("tap: " + r.tap);
    if (r.swipe) {
      Object.keys(r.swipe).forEach(function (d) {
        bits.push(d + ": " + r.swipe[d]);
      });
    }
    if (r.slide) bits.push("slide");
    (r.dangling || []).forEach(function (n) {
      bits.push("@" + n + " ?");
    });
    return bits.join(" · ");
  }
  function touchOverlayNode() {
    var ov = el("div", "touch-ov");
    (S.touchRegions || []).forEach(function (r) {
      var box = el("div", "touch-ov-box" + ((r.dangling || []).length ? " dangling" : ""));
      box.style.cssText =
        "left:" + r.x + "px;top:" + r.y + "px;width:" + r.w + "px;height:" + r.h + "px";
      var lab = el("div", "touch-ov-label");
      lab.textContent = regionSummary(r);
      box.appendChild(lab);
      ov.appendChild(box);
    });
    if (S.touchDangling && S.touchDangling.length) {
      var warn = el(
        "div",
        "touch-ov-warn",
        '<i class="ph-bold ph-warning"></i> Unresolved: ' +
          S.touchDangling
            .map(function (n) {
              return "@" + esc(n);
            })
            .join(", ")
      );
      ov.appendChild(warn);
    } else if (!(S.touchRegions || []).length) {
      ov.appendChild(el("div", "touch-ov-warn", "No touch regions in the last render."));
    }
    return ov;
  }
  function toggleTouchTargets() {
    var btn = $("panels-touch");
    if (S.touchOn) {
      S.touchOn = false;
      if (btn) btn.classList.remove("on");
      paint();
      return;
    }
    if (!S.cfg.touchRegionsUrl) return;
    if (btn) btn.classList.add("on");
    var status = $("panels-status");
    if (status) status.textContent = "extracting touch targets…";
    fetch(S.cfg.touchRegionsUrl)
      .then(function (r) {
        return r.ok ? r.json() : Promise.reject(r.status);
      })
      .then(function (j) {
        S.touchOn = true;
        S.touchRegions = (j && j.regions) || [];
        S.touchDangling = (j && j.dangling) || [];
        if (status) status.textContent = "saved";
        paint();
      })
      .catch(function () {
        if (btn) btn.classList.remove("on");
        if (status) status.textContent = "touch-target extraction failed";
      });
  }

  // ---- layout: left tabs, More menu, inspector menu, phone sheet --------
  var PHONE_MQ = window.matchMedia ? window.matchMedia("(max-width: 900px)") : null;
  function isPhone() {
    return !!(PHONE_MQ && PHONE_MQ.matches);
  }
  function edRoot() {
    return document.querySelector(".ed");
  }

  // Layers | Add | Widgets, one sheet on the left. The choice is remembered.
  function initLeftTabs() {
    var sheet = $("panels-lefttabs");
    if (!sheet) return;
    var tabs = Array.prototype.slice.call(sheet.querySelectorAll("[data-ltab]"));
    function set(t, focus) {
      sheet.dataset.ltab = t;
      tabs.forEach(function (b) {
        var on = b.dataset.ltab === t;
        b.setAttribute("aria-selected", on ? "true" : "false");
        b.tabIndex = on ? 0 : -1;
        if (on && focus) b.focus();
      });
      S.ui = S.ui || {};
      if (S.ui.ltab !== t) {
        S.ui.ltab = t;
        saveUi();
      }
    }
    tabs.forEach(function (b, i) {
      b.addEventListener("click", function () {
        set(b.dataset.ltab);
      });
      b.addEventListener("keydown", function (ev) {
        var d = ev.key === "ArrowRight" ? 1 : ev.key === "ArrowLeft" ? -1 : 0;
        if (!d) return;
        ev.preventDefault();
        set(tabs[(i + d + tabs.length) % tabs.length].dataset.ltab, true);
      });
    });
    var want = (S.ui && S.ui.ltab) || "layers";
    set(
      tabs.some(function (b) {
        return b.dataset.ltab === want;
      })
        ? want
        : "layers"
    );
    var elements = $("panels-elements");
    if (elements) renderElements(elements);
  }

  // The less-used tools fold behind "More" on narrower screens (CSS decides
  // when); on a phone Save, the canvas switcher and the device picker join
  // them, moved there and back so their handlers stay attached.
  function openMore(on) {
    var tbar = $("panels-tbar"),
      btn = $("panels-more");
    if (!tbar) return;
    tbar.classList.toggle("is-more", !!on);
    if (btn) btn.setAttribute("aria-expanded", on ? "true" : "false");
    if (!on) hideDevicePop();
  }
  function initMore() {
    var tbar = $("panels-tbar"),
      btn = $("panels-more"),
      tools = $("panels-tools");
    if (!tbar || !btn || !tools) return;
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      openMore(!tbar.classList.contains("is-more"));
    });
    // A tool used from the menu closes it (the device picker excepted: it
    // opens its own list inside the menu).
    tools.addEventListener("click", function (ev) {
      if (!tbar.classList.contains("is-more")) return;
      var t = ev.target.closest ? ev.target.closest(".tbtn, #panels-save-btn") : null;
      if (t)
        setTimeout(function () {
          openMore(false);
        }, 0);
    });
    document.addEventListener("click", function (ev) {
      if (!tbar.classList.contains("is-more")) return;
      if (tools.contains(ev.target) || btn.contains(ev.target)) return;
      openMore(false);
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && tbar.classList.contains("is-more")) openMore(false);
    });
    // Placeholders remember where each phone-more item lives on desktop.
    var moved = Array.prototype.slice.call(document.querySelectorAll("[data-phone-more]"));
    moved.forEach(function (n) {
      var mark = document.createComment("phone-more");
      n.parentNode.insertBefore(mark, n);
      n._edHome = mark;
    });
    function relocate() {
      var phone = isPhone();
      moved.forEach(function (n) {
        if (phone && n.parentNode !== tools) tools.appendChild(n);
        else if (!phone && n._edHome && n.previousSibling !== n._edHome) {
          n._edHome.parentNode.insertBefore(n, n._edHome.nextSibling);
        }
      });
      openMore(false);
    }
    relocate();
    if (PHONE_MQ) {
      if (PHONE_MQ.addEventListener) PHONE_MQ.addEventListener("change", relocate);
      else if (PHONE_MQ.addListener) PHONE_MQ.addListener(relocate);
    }
  }

  function initInspectorMenu() {
    var btn = $("panels-insp-more"),
      menu = $("panels-insp-menu");
    if (!btn || !menu) return;
    btn.addEventListener("click", function (ev) {
      ev.stopPropagation();
      var on = menu.hidden;
      menu.hidden = !on;
      btn.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) {
        var first = menu.querySelector("button");
        if (first) first.focus();
      }
    });
    document.addEventListener("click", function (ev) {
      if (!menu.hidden && !menu.contains(ev.target)) closeInspectorMenu();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape" && !menu.hidden) {
        closeInspectorMenu();
        btn.focus();
      }
    });
  }

  // Phone: one bottom sheet, tabs Add | Layers | Element | Agent. The sheet
  // is either collapsed (tabs only) or half open; tap the active tab or the
  // handle to switch, or drag the handle.
  function phoneTab() {
    var r = edRoot();
    return r ? r.dataset.ptab : "";
  }
  function setSheet(state) {
    var r = edRoot();
    if (r) r.dataset.psheet = state;
  }
  function setPhoneTab(t) {
    var r = edRoot();
    if (!r) return;
    r.dataset.ptab = t;
    r.querySelectorAll(".ed-ptab").forEach(function (b) {
      b.setAttribute("aria-selected", b.dataset.ptab === t ? "true" : "false");
    });
    setSheet("half");
    var rail = window.PanelsAgentRail;
    if (t === "agent" && rail && rail.expand) rail.expand(true);
  }
  function initPhone() {
    var r = edRoot();
    if (!r) return;
    r.querySelectorAll(".ed-ptab").forEach(function (b) {
      b.addEventListener("click", function () {
        if (r.dataset.ptab === b.dataset.ptab && r.dataset.psheet === "half") setSheet("collapsed");
        else setPhoneTab(b.dataset.ptab);
      });
    });
    var h = $("panels-phandle");
    if (h) {
      h.addEventListener("pointerdown", function (ev) {
        var sy = ev.clientY,
          dy = 0;
        h.setPointerCapture(ev.pointerId);
        function mv(m) {
          dy = m.clientY - sy;
        }
        function up() {
          h.removeEventListener("pointermove", mv);
          h.removeEventListener("pointerup", up);
          h.removeEventListener("pointercancel", up);
          if (Math.abs(dy) < 8) setSheet(r.dataset.psheet === "half" ? "collapsed" : "half");
          else setSheet(dy < 0 ? "half" : "collapsed");
        }
        h.addEventListener("pointermove", mv);
        h.addEventListener("pointerup", up);
        h.addEventListener("pointercancel", up);
      });
      h.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") {
          ev.preventDefault();
          setSheet(r.dataset.psheet === "half" ? "collapsed" : "half");
        }
      });
    }
    // The toolbar's agent pill (or the floating strip's chevron) asks to see
    // the agent: on a phone that is the Agent tab.
    document.addEventListener("panels:agent-reveal", function () {
      if (isPhone()) setPhoneTab("agent");
    });
  }

  // Touch on the canvas: one finger on an element selects and drags it (the
  // element's own handler); one finger elsewhere pans, and a tap there clears
  // the selection; two fingers pinch to zoom and pan.
  function initTouchCanvas(vp) {
    var pts = {},
      pinch = null;
    function dist(a, b) {
      return Math.hypot(a.x - b.x, a.y - b.y) || 1;
    }
    function two() {
      var k = Object.keys(pts);
      return k.length >= 2 ? [pts[k[0]], pts[k[1]]] : null;
    }
    vp.addEventListener(
      "pointerdown",
      function (ev) {
        if (ev.pointerType !== "touch") return;
        pts[ev.pointerId] = { x: ev.clientX, y: ev.clientY };
        var p = two();
        if (p && !pinch) {
          pinch = {
            d: dist(p[0], p[1]),
            z: currentZoom(),
            mx: (p[0].x + p[1].x) / 2,
            my: (p[0].y + p[1].y) / 2,
            px: S.panX || 0,
            py: S.panY || 0,
          };
          S.pinching = true;
          ev.stopPropagation();
        }
      },
      true
    );
    vp.addEventListener(
      "pointermove",
      function (ev) {
        if (!(ev.pointerId in pts)) return;
        pts[ev.pointerId] = { x: ev.clientX, y: ev.clientY };
        var p = pinch && two();
        if (!p) return;
        var z = clamp((pinch.z * dist(p[0], p[1])) / pinch.d, 0.15, 4);
        S.zoom = z;
        S.panX = pinch.px + ((p[0].x + p[1].x) / 2 - pinch.mx);
        S.panY = pinch.py + ((p[0].y + p[1].y) / 2 - pinch.my);
        fitZoom();
      },
      true
    );
    function end(ev) {
      delete pts[ev.pointerId];
      if (pinch && Object.keys(pts).length < 2) {
        pinch = null;
        // Cleared after this event so the gesture's other handlers still
        // see it and ignore the rest of their drag.
        setTimeout(function () {
          S.pinching = false;
        }, 0);
      }
    }
    vp.addEventListener("pointerup", end, true);
    vp.addEventListener("pointercancel", end, true);

    // One finger off any element: pan, or a tap clears the selection.
    vp.addEventListener("pointerdown", function (ev) {
      if (ev.pointerType !== "touch" || S.pinching) return;
      if (ev.target.closest && ev.target.closest(".el, .zoombar, .sidebar-resize")) return;
      var sx = ev.clientX,
        sy = ev.clientY,
        ox = S.panX || 0,
        oy = S.panY || 0,
        moved = false,
        dead = false;
      vp.setPointerCapture(ev.pointerId);
      function mv(m) {
        if (S.pinching) dead = true;
        if (dead) return;
        var dx = m.clientX - sx,
          dy = m.clientY - sy;
        if (!moved && Math.abs(dx) + Math.abs(dy) < 6) return;
        moved = true;
        if (!S.zoom) S.zoom = currentZoom(); // pin the zoom so a repaint keeps the pan
        S.panX = ox + dx;
        S.panY = oy + dy;
        applyTransform(currentZoom());
      }
      function up() {
        vp.removeEventListener("pointermove", mv);
        vp.removeEventListener("pointerup", up);
        vp.removeEventListener("pointercancel", up);
        if (!moved && !dead && S.sel.size) select(null);
      }
      vp.addEventListener("pointermove", mv);
      vp.addEventListener("pointerup", up);
      vp.addEventListener("pointercancel", up);
    });
  }

  // A mouse click on the desk around the canvas clears the selection, which
  // brings back the Page inspector even when elements cover the whole canvas.
  // (Touch has its own tap handling in initTouchCanvas.)
  function initDeskDeselect(vp) {
    vp.addEventListener("pointerdown", function (ev) {
      if (ev.pointerType === "touch" || ev.button !== 0) return;
      if (ev.shiftKey || S.spaceDown) return;
      if (ev.target !== vp && ev.target !== scaler) return;
      // The scrollbars belong to vp too: using one is not a click on the desk.
      var r = vp.getBoundingClientRect();
      if (ev.clientX - r.left >= vp.clientWidth || ev.clientY - r.top >= vp.clientHeight) return;
      // Wait for the release: by then a sidebar field being edited has lost
      // focus and committed, before the repaint removes it.
      function done(up) {
        if (up.pointerId !== ev.pointerId) return;
        window.removeEventListener("pointerup", done);
        window.removeEventListener("pointercancel", done);
        if (up.type === "pointerup" && S.sel.size) select(null);
      }
      window.addEventListener("pointerup", done);
      window.addEventListener("pointercancel", done);
    });
  }

  // ---- boot -------------------------------------------------------------
  function init() {
    var root = document.querySelector(".ed");
    if (!root) return;
    S.cfg = {
      docUrl: root.dataset.docUrl,
      saveUrl: root.dataset.saveUrl,
      catalogUrl: root.dataset.catalogUrl,
      dataUrl: root.dataset.dataUrl,
      iconCssUrl: root.dataset.iconCssUrl,
      devicesUrl: root.dataset.devicesUrl,
      sendUrl: root.dataset.sendUrl,
      previewUrl: root.dataset.previewUrl,
      bgUrl: root.dataset.bgUrl,
      sourceFormUrl: root.dataset.sourceFormUrl,
      sourceOptionsUrl: root.dataset.sourceOptionsUrl,
      streamUrl: root.dataset.streamUrl,
      canvasId: root.dataset.canvasId,
      pagesUrl: root.dataset.pagesUrl,
      touchRegionsUrl: root.dataset.touchRegionsUrl,
      configureFormUrl: root.dataset.configureFormUrl,
      configureUrl: root.dataset.configureUrl,
      agentStreamUrl: root.dataset.agentStreamUrl,
      agentNoteUrl: root.dataset.agentNoteUrl,
      canvasUrlTpl: root.dataset.canvasUrl, // "…/c/__ID__", for following the agent
    };
    // Canvas-management URLs derive from this editor's own path
    // (…/c/<id>), so they carry any ingress prefix for free.
    S.cfg.compBase = location.pathname.replace(/\/c\/[^/]+$/, "");
    artboard = $("panels-artboard");
    scaler = $("panels-scaler");

    // Zoom controls + wheel-zoom + space-drag pan.
    // ``vp`` is the scrolling area (holds the scaler); the zoombar mounts on
    // its non-scrolling parent (.cv-viewport) so it stays pinned to the view
    // instead of scrolling away with a large canvas (issue #133).
    var vp = scaler.parentElement;
    var frame = (vp && vp.parentElement) || vp;
    if (vp) {
      var zc = el("div", "zoombar");
      zc.innerHTML =
        '<button type="button" class="zb" data-z="out" title="Zoom out" aria-label="Zoom out"><i class="ph-bold ph-minus"></i></button>' +
        '<span id="panels-zoom-label" class="zlab" aria-live="polite">100%</span>' +
        '<button type="button" class="zb" data-z="in" title="Zoom in" aria-label="Zoom in"><i class="ph-bold ph-plus"></i></button>' +
        '<span class="zsep" aria-hidden="true"></span>' +
        '<button type="button" class="zb zfit" id="panels-zoom-fit" data-z="fit" title="Fit to view">Fit</button>';
      zc.addEventListener("click", function (ev) {
        var t = ev.target.closest ? ev.target.closest("[data-z]") : null;
        if (!t) return;
        if (t.dataset.z === "fit") setZoom(null);
        else {
          var cur = currentZoom();
          setZoom(t.dataset.z === "in" ? cur * 1.25 : cur / 1.25);
        }
      });
      frame.appendChild(zc);
      vp.addEventListener(
        "wheel",
        function (ev) {
          if (!(ev.ctrlKey || ev.metaKey)) return;
          ev.preventDefault();
          setZoom(currentZoom() * (ev.deltaY < 0 ? 1.1 : 0.9));
        },
        { passive: false }
      );
      vp.addEventListener(
        "pointerdown",
        function (ev) {
          if (!S.spaceDown) return;
          ev.stopPropagation();
          ev.preventDefault();
          var sx = ev.clientX,
            sy = ev.clientY,
            ox = S.panX || 0,
            oy = S.panY || 0;
          vp.setPointerCapture(ev.pointerId);
          function pm(m) {
            S.panX = ox + (m.clientX - sx);
            S.panY = oy + (m.clientY - sy);
            applyTransform(currentZoom());
          }
          function pu() {
            vp.removeEventListener("pointermove", pm);
            vp.removeEventListener("pointerup", pu);
          }
          vp.addEventListener("pointermove", pm);
          vp.addEventListener("pointerup", pu);
        },
        true
      );
    }
    document.addEventListener("keyup", function (ev) {
      if (ev.code === "Space") {
        S.spaceDown = false;
        document.body.classList.remove("space-pan");
      }
    });
    if (vp) initTouchCanvas(vp);
    if (vp) initDeskDeselect(vp);
    // Refit whenever the canvas area changes size: a sidebar collapsing or
    // being dragged, the phone sheet opening or closing.
    if (vp && typeof ResizeObserver !== "undefined") {
      var ro = new ResizeObserver(function () {
        if (S.doc) fitZoom();
      });
      ro.observe(frame);
      ro.observe(vp);
    }

    var drawerSave = $("panels-drawer-save");
    if (drawerSave) drawerSave.addEventListener("click", saveConfig);
    ["panels-drawer-cancel", "panels-drawer-close", "panels-drawer-scrim"].forEach(function (id) {
      var node = $(id);
      if (node) node.addEventListener("click", closeConfig);
    });

    // Collapsible sidebars (persisted) + rich code-editor drawer.
    try {
      S.ui = JSON.parse(localStorage.getItem("tesserae.panels.ui")) || {};
    } catch {
      S.ui = {};
    }
    wireSidebarToggle("panels-toggle-left", "lcol");
    wireSidebarToggle("panels-toggle-right", "rcol");
    wireSidebarResize("panels-resize-left", "left");
    wireSidebarResize("panels-resize-right", "right");
    applyGridCols();
    initLeftTabs();
    initMore();
    initInspectorMenu();
    initPhone();
    ["panels-code-close", "panels-code-scrim", "panels-code-done"].forEach(function (id) {
      var node = $(id);
      if (node) node.addEventListener("click", closeCodeEditor);
    });
    var fmtBtn = $("panels-code-format");
    if (fmtBtn) fmtBtn.addEventListener("click", formatCode);

    artboard.addEventListener("pointerdown", onArtboardDown);
    var magnet = $("panels-snap");
    if (magnet)
      magnet.addEventListener("click", function () {
        snapEnabled = !snapEnabled;
        magnet.classList.toggle("on", snapEnabled);
        magnet.setAttribute("aria-pressed", String(snapEnabled));
      });
    var undoBtn = $("panels-undo"),
      redoBtn = $("panels-redo");
    if (undoBtn) undoBtn.addEventListener("click", undo);
    if (redoBtn) redoBtn.addEventListener("click", redo);
    var simBtn = $("panels-sim");
    if (simBtn) simBtn.addEventListener("click", toggleSim);
    var touchBtn = $("panels-touch");
    if (touchBtn) touchBtn.addEventListener("click", toggleTouchTargets);
    var previewBtn = $("panels-preview");
    if (previewBtn) previewBtn.addEventListener("click", openPreview);
    var assetsBtn = $("panels-assets");
    if (assetsBtn) assetsBtn.addEventListener("click", openAssetsDrawer);
    var settingsBtn = $("panels-settings");
    if (settingsBtn) settingsBtn.addEventListener("click", openPageSettings);
    var saveBtn = $("panels-save-btn");
    if (saveBtn) saveBtn.addEventListener("click", saveNow);
    var canvasBtn = $("panels-canvas-menu");
    if (canvasBtn)
      canvasBtn.addEventListener("click", function (ev) {
        ev.stopPropagation();
        toggleCanvasMenu(canvasBtn);
      });
    // The title renames this dashboard. Rename also lives behind the pencil in
    // the switcher menu, but that's where you look to open ANOTHER dashboard,
    // so the name on screen is the thing people try first.
    var titleEl = $("panels-title");
    if (titleEl)
      titleEl.addEventListener("click", function (ev) {
        ev.stopPropagation();
        renameCanvas({ id: S.cfg.canvasId, name: (S.doc && S.doc.name) || "" });
      });
    var psearch = $("panels-palette-search");
    if (psearch)
      psearch.addEventListener("input", function () {
        S.pq = psearch.value.trim().toLowerCase();
        var m = $("panels-palette");
        if (m) renderPalette(m);
      });
    initDevices();

    document.addEventListener("keydown", function (ev) {
      if (ev.target.closest && ev.target.closest("#ada, #ada-surface")) return;
      var t = document.activeElement;
      var typing =
        t && (t.tagName === "INPUT" || t.tagName === "SELECT" || t.tagName === "TEXTAREA");
      var mod = ev.metaKey || ev.ctrlKey;
      // Let native buttons handle activation. The custom title, send and
      // save controls need keyboard clicks before the canvas consumes Space.
      if (!mod && t && (ev.key === "Enter" || ev.key === " ")) {
        if (t.matches("button, a[href], #panels-devices-btn")) return;
        if (t.matches("#panels-title, #panels-send, #panels-save-btn")) {
          ev.preventDefault();
          if (!ev.repeat) t.click();
          return;
        }
      }
      if (ev.code === "Space" && !typing && !mod) {
        if (!S.spaceDown) {
          S.spaceDown = true;
          document.body.classList.add("space-pan");
        }
        ev.preventDefault();
        return;
      }
      if (mod && (ev.key === "s" || ev.key === "S")) {
        ev.preventDefault();
        saveNow();
        return;
      }
      if (mod && (ev.key === "z" || ev.key === "Z")) {
        ev.preventDefault();
        if (ev.shiftKey) redo();
        else undo();
        return;
      }
      if (mod && (ev.key === "y" || ev.key === "Y")) {
        ev.preventDefault();
        redo();
        return;
      }
      if (typing) return;
      if (ev.key === "Escape") {
        select(null);
        return;
      }
      if (mod && (ev.key === "a" || ev.key === "A")) {
        ev.preventDefault();
        setSel(
          S.doc.els.map(function (e) {
            return e.id;
          })
        );
        return;
      }
      if (mod && (ev.key === "g" || ev.key === "G")) {
        ev.preventDefault();
        if (ev.shiftKey) ungroupSel();
        else groupSel();
        return;
      }
      if (mod && (ev.key === "c" || ev.key === "C")) {
        ev.preventDefault();
        copySel();
        return;
      }
      if (mod && (ev.key === "v" || ev.key === "V")) {
        ev.preventDefault();
        paste();
        return;
      }
      if (mod && (ev.key === "d" || ev.key === "D")) {
        ev.preventDefault();
        duplicate();
        return;
      }
      if (!S.sel.size) return;
      if (ev.key === "Delete" || ev.key === "Backspace") {
        ev.preventDefault();
        deleteSel();
        return;
      }
      if (ev.key === "[") {
        ev.preventDefault();
        shift(-1);
        return;
      }
      if (ev.key === "]") {
        ev.preventDefault();
        shift(1);
        return;
      }
      var step = ev.shiftKey ? 10 : 1;
      if (ev.key === "ArrowLeft") {
        ev.preventDefault();
        nudge(-step, 0);
      } else if (ev.key === "ArrowRight") {
        ev.preventDefault();
        nudge(step, 0);
      } else if (ev.key === "ArrowUp") {
        ev.preventDefault();
        nudge(0, -step);
      } else if (ev.key === "ArrowDown") {
        ev.preventDefault();
        nudge(0, step);
      }
    });
    window.addEventListener("resize", function () {
      applyGridCols();
      if (S.doc) fitZoom();
    });

    Promise.all([
      fetch(S.cfg.catalogUrl).then(function (r) {
        return r.json();
      }),
      fetch(S.cfg.docUrl).then(function (r) {
        return r.json();
      }),
    ])
      .then(function (res) {
        S.catalog = (res[0] && res[0].widgets) || [];
        S.appearance = (res[0] && res[0].appearance) || { themes: [], styles: [], fonts: [] };
        // Locales contract (docs/widgets.md#locales-strings): the app-wide
        // default locale, resolved server-side since the editor's preview
        // isn't rendering for any particular device. Each catalog entry
        // already carries its own widget's resolved `strings` for it.
        S.locale = (res[0] && res[0].locale) || "en";
        var palette = $("panels-palette");
        if (palette) renderPalette(palette);
        hydrateDoc(res[1]);
        var requested = new URLSearchParams(location.search).get("widget");
        var widget = requested && byId(requested);
        if (widget && widget.kind === "widget") select(requested);
        initLiveSync();
        initAgentRail();
        root.dataset.ready = "true";
        document.dispatchEvent(new Event("panels:ready"));
      })
      .catch(function () {
        var s = $("panels-status");
        if (s) s.textContent = "load failed";
        root.dataset.ready = "false";
        document.dispatchEvent(new Event("panels:ready"));
      });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
