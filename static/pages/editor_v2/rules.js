// Dashboard editor v2: "Show when" rules for one tile (app/tile_rules.py).
//
// window.EV2Rules.mount(el, pageId, cellId) renders a sentence-style rule
// builder into ``el`` and saves through
// POST /pages/<pageId>/cells/<cellId>/rules with no page reload:
//
//   Show this tile [always | only when]
//     [all | any] of these are true:
//     [a Home Assistant entity] [Front door] [its state] [is] [open]   ×
//     [the time]   between [07:00] and [09:00]                          ×
//     [the day]    is [Mon][Tue]...[Sun]                                ×
//     [the display] is one of [x] Kitchen panel                         ×
//     + Add a rule
//   Otherwise show [nothing | <widget>]  (+ that widget's simple options)
//   Preview: [Live | Shown | Otherwise]
//
// mount() returns {el, reload(), destroy()}. Mounting the same element again
// replaces the earlier instance. After a save it emits ``ev2:saved`` (the
// preview reloads) and ``ev2:rules-changed`` {cellId, count} on document.
//
// Also here, so the builder works wherever it is mounted:
// - EV2Rules.previewParam(): "" | "show" | "otherwise", read by the
//   preview's compose URL (preview.js) to force every ruled tile's answer;
// - a small "rule" badge on ruled tiles in the editor preview (.ev2pv-cell
//   buttons); which tiles have rules comes from this script tag's
//   data-ruled JSON list of cell ids, then from each save;
// - EV2Rules.setRuled(ids): the editor (direct.js) says which cells have
//   rules after a change that moves them;
// - a "Show when" <details data-ev2-rules-hook> group, if a page has one,
//   mounted the first time it opens. The dashboard editor mounts the builder
//   in its side panel's Rules tab instead (direct.js).
// Controls carry no ``name``, so the widget row's form autosave ignores them.
(function () {
  "use strict";

  const PREFIX = window.TESSERAE_URL_PREFIX || "";
  const ENTITY_RE = /^[a-z_][a-z0-9_]*\.[a-z0-9_]+$/;
  const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d$/;
  const DAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];
  const DAY_LONG = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];
  const KINDS = [
    { value: "entity", label: "a Home Assistant entity" },
    { value: "time", label: "the time" },
    { value: "days", label: "the day" },
    { value: "device", label: "the display" },
  ];
  const OPS = [
    { value: "is", label: "is" },
    { value: "is_not", label: "is not" },
    { value: "above", label: "is above" },
    { value: "below", label: "is below" },
  ];
  const COMMON_STATES = ["on", "off", "open", "closed", "home", "not_home", "playing", "idle"];
  const SAVE_DELAY = 350;

  // ------------------------------------------------------------- helpers
  let uid = 0;
  const nextId = (p) => `ev2r-${p}-${++uid}`;

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    Object.entries(attrs || {}).forEach(([k, v]) => {
      if (v === null || v === undefined || v === false) return;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "dataset") Object.assign(el.dataset, v);
      else el.setAttribute(k, v === true ? "" : String(v));
    });
    kids.flat().forEach((kid) => {
      if (kid === null || kid === undefined || kid === false) return;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    });
    return el;
  }

  function select(options, value, attrs) {
    const sel = h("select", Object.assign({ class: "ev2-select ev2r-sel" }, attrs || {}));
    options.forEach((o) => {
      const opt = h("option", { value: o.value }, o.label);
      if (String(o.value) === String(value)) opt.selected = true;
      sel.append(opt);
    });
    return sel;
  }

  const rulesUrl = (pageId, cellId) =>
    `${PREFIX}/pages/${encodeURIComponent(pageId)}/cells/${encodeURIComponent(cellId)}/rules`;

  async function getJSON(url) {
    const resp = await fetch(url, { credentials: "same-origin" });
    if (!resp.ok) throw new Error("HTTP " + resp.status);
    return resp.json();
  }

  async function postJSON(url, body) {
    const ev2 = window.EV2;
    if (ev2 && typeof ev2.post === "function") return ev2.post(url, body, { json: true });
    const resp = await fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-Requested-With": "fetch" },
      body: JSON.stringify(body),
    });
    const out = await resp.json().catch(() => ({ ok: resp.ok }));
    if (!resp.ok || out.ok === false) {
      const err = new Error(out.message || "HTTP " + resp.status);
      err.body = out;
      throw err;
    }
    return out;
  }

  // Shared, loaded once per page.
  let choicesP = null;
  const choices = () =>
    (choicesP =
      choicesP ||
      getJSON(`${PREFIX}/pages/rules/choices.json`).catch(() => ({ devices: [], widgets: [] })));
  let entitiesP = null;
  const entities = () =>
    (entitiesP =
      entitiesP ||
      getJSON(`${PREFIX}/api/conditions/ha-entities`)
        .then((d) => (d && Array.isArray(d.entities) ? d.entities : []))
        .catch(() => []));
  let entityList = null;
  function entityDatalist(list) {
    if (entityList) return entityList.id;
    entityList = h("datalist", { id: nextId("entities") });
    list.forEach((e) =>
      entityList.append(h("option", { value: e.value, label: e.friendly || e.value }))
    );
    document.body.append(entityList);
    return entityList.id;
  }

  // ---------------------------------------------------- ruled tiles (badge)
  // Seeded from the script tag's data-ruled (the ids of tiles with rules).
  const ruled = new Set();
  try {
    const seed = document.currentScript && document.currentScript.dataset.ruled;
    JSON.parse(seed || "[]").forEach((id) => ruled.add(String(id)));
  } catch {
    /* no seed: badges appear as tiles are edited */
  }

  function paintBadges(scope) {
    (scope || document).querySelectorAll(".ev2pv-cell[data-cell-id]").forEach((b) => {
      const has = ruled.has(b.dataset.cellId);
      const badge = b.querySelector(":scope > .ev2r-pvbadge");
      if (has && !badge) {
        b.append(h("span", { class: "ev2r-pvbadge", "aria-hidden": "true" }, "rule"));
      } else if (!has && badge) {
        badge.remove();
      }
    });
  }
  function watchPreview() {
    const pane = document.querySelector(".ev2pv") || document.getElementById("ev2-preview");
    if (!pane || typeof MutationObserver === "undefined") return;
    let queued = false;
    new MutationObserver(() => {
      if (queued) return;
      queued = true;
      requestAnimationFrame(() => {
        queued = false;
        paintBadges(pane);
      });
    }).observe(pane, { childList: true, subtree: true });
    paintBadges(pane);
  }

  let previewMode = "";
  function setPreviewMode(mode) {
    previewMode = mode === "show" || mode === "otherwise" ? mode : "";
    document
      .querySelectorAll("[data-ev2r-pv]")
      .forEach((b) =>
        b.setAttribute("aria-pressed", b.dataset.ev2rPv === previewMode ? "true" : "false")
      );
    if (window.EV2Preview && typeof window.EV2Preview.reload === "function") {
      window.EV2Preview.reload();
    } else if (window.EV2 && window.EV2.emit) {
      window.EV2.emit("ev2:saved", {});
    }
  }

  // ------------------------------------------------------------ the builder
  function blankRule(kind) {
    if (kind === "time") return { kind, start: "07:00", end: "09:00" };
    if (kind === "days") return { kind, days: [0, 1, 2, 3, 4] };
    if (kind === "device") return { kind, device_ids: [] };
    return { kind: "entity", entity_id: "", attribute: null, op: "is", value: "" };
  }

  function ruleProblem(r) {
    if (r.kind === "entity") {
      if (!ENTITY_RE.test(r.entity_id || "")) return "Pick an entity.";
      if (r.attribute !== null && r.attribute !== undefined && !String(r.attribute).trim())
        return "Name the attribute.";
      if (r.op === "above" || r.op === "below") {
        if (r.value === "" || !Number.isFinite(Number(r.value))) return "Give a number.";
      } else if (String(r.value ?? "").trim() === "") return "Give a value.";
      return "";
    }
    if (r.kind === "time") {
      if (!TIME_RE.test(r.start || "") || !TIME_RE.test(r.end || "")) return "Give both times.";
      if (r.start === r.end) return "Start and end are the same.";
      return "";
    }
    if (r.kind === "days") return r.days && r.days.length ? "" : "Pick a day.";
    if (r.kind === "device")
      return r.device_ids && r.device_ids.length ? "" : "Pick at least one display.";
    return "Unknown rule.";
  }

  function cleanRule(r) {
    if (r.kind === "entity") {
      const out = { kind: "entity", entity_id: r.entity_id.trim(), op: r.op };
      if (r.attribute !== null && r.attribute !== undefined) out.attribute = r.attribute.trim();
      out.value = r.op === "above" || r.op === "below" ? Number(r.value) : String(r.value).trim();
      return out;
    }
    if (r.kind === "time") return { kind: "time", start: r.start, end: r.end };
    if (r.kind === "days") return { kind: "days", days: [...r.days].sort() };
    return { kind: "device", device_ids: [...r.device_ids] };
  }

  const instances = new WeakMap();

  function mount(el, pageId, cellId) {
    if (!el) return null;
    const prior = instances.get(el);
    if (prior) prior.destroy();

    const url = rulesUrl(pageId, cellId);
    const s = {
      on: false, // "only when" chosen (rules may still be incomplete)
      match: "all",
      rules: [],
      otherwise: null, // {plugin, options}
      now: null,
      errors: {}, // rule index -> message from the server
      statusBar: false,
      devices: [],
      widgets: [],
      entities: null,
      dead: false,
    };
    let saveTimer = null;
    let msgEl = null;

    const root = h("div", { class: "ev2r", dataset: { cellId } });
    el.replaceChildren(root);
    root.append(h("p", { class: "ev2r-help" }, "Loading rules…"));

    function say(text, bad) {
      if (!msgEl) return;
      msgEl.textContent = text || "";
      msgEl.classList.toggle("is-bad", Boolean(bad));
    }

    function adopt(data) {
      const sw = data.show_when;
      s.on = Boolean(sw && sw.rules && sw.rules.length);
      s.match = (sw && sw.match) || "all";
      s.rules = s.on ? sw.rules.map((r) => Object.assign({}, r)) : [];
      s.otherwise = data.otherwise
        ? { plugin: data.otherwise.plugin, options: Object.assign({}, data.otherwise.options) }
        : null;
      s.now = data.now || null;
      s.statusBar = Boolean(data.status_bar);
      s.errors = {};
    }

    function nowWords() {
      const n = s.now;
      if (!n || n.state === "always") return "";
      const devNote = n.device_id ? "" : " (no display bound, so display rules read false)";
      if (n.state === "shown") return "Right now the tile shows." + devNote;
      if (n.state === "otherwise") return "Right now it shows the other widget." + devNote;
      return "Right now the tile is blank." + devNote;
    }

    function queueSave(delay) {
      clearTimeout(saveTimer);
      saveTimer = setTimeout(save, delay === undefined ? SAVE_DELAY : delay);
    }

    async function save() {
      if (s.dead) return;
      const body = {};
      if (s.on) {
        const problems = s.rules.map(ruleProblem);
        const first = problems.findIndex(Boolean);
        if (first >= 0) {
          say(`Rule ${first + 1}: ${problems[first]} Not saved yet.`, false);
          paintRowProblems(problems);
          return;
        }
        body.show_when = s.rules.length ? { match: s.match, rules: s.rules.map(cleanRule) } : null;
      } else {
        body.show_when = null;
      }
      body.otherwise =
        s.otherwise && s.otherwise.plugin
          ? { plugin: s.otherwise.plugin, options: s.otherwise.options || {} }
          : null;
      say("Saving…");
      try {
        const out = await postJSON(url, body);
        if (s.dead) return;
        s.errors = {};
        s.now = out.now || null;
        const count = out.show_when ? out.show_when.rules.length : 0;
        if (count) ruled.add(cellId);
        else ruled.delete(cellId);
        paintBadges();
        paintRowProblems([]);
        say(nowWords() || "Saved.");
        paintSummary(count);
        document.dispatchEvent(new CustomEvent("ev2:rules-changed", { detail: { cellId, count } }));
        if (window.EV2 && window.EV2.emit) window.EV2.emit("ev2:saved", {});
      } catch (err) {
        if (s.dead) return;
        const b = (err && err.body) || {};
        s.errors = {};
        (b.errors || []).forEach((e) => {
          if (e.index !== null && e.index !== undefined) s.errors[e.index] = e.message;
        });
        paintRowProblems(s.rules.map((_r, i) => s.errors[i] || ""));
        say(b.message || "Couldn't save the rules.", true);
      }
    }

    function paintSummary(count) {
      document
        .querySelectorAll(
          `[data-ev2-rules-hook][data-cell-id="${CSS.escape(cellId)}"] [data-ev2r-sum]`
        )
        .forEach((sum) => {
          sum.textContent = count ? `${count} rule${count === 1 ? "" : "s"}` : "always";
        });
    }

    function paintRowProblems(problems) {
      root.querySelectorAll(".ev2r-rule").forEach((row, i) => {
        const p = row.querySelector(".ev2r-rule-err");
        const text = problems[i] || "";
        if (p) {
          p.textContent = text;
          p.hidden = !text;
        }
        row.classList.toggle("is-bad", Boolean(text));
      });
    }

    // -- one rule row ------------------------------------------------------
    function entityFields(r, i) {
      const wrap = h("span", { class: "ev2r-fields" });
      const listId = s.entities ? entityDatalist(s.entities) : null;
      const known = () => (s.entities || []).find((e) => e.value === r.entity_id);
      const ent = h("input", {
        class: "ev2-input ev2r-entity",
        type: "text",
        list: listId,
        value: r.entity_id || "",
        placeholder: "Search entities",
        "aria-label": `Rule ${i + 1}: entity`,
        autocomplete: "off",
        spellcheck: "false",
      });
      const hint = h("span", { class: "ev2r-hint" });
      const paintHint = () => {
        const e = known();
        hint.textContent = e ? `${e.friendly || e.value}: now ${e.state || "unknown"}` : "";
      };
      paintHint();
      ent.addEventListener("input", () => {
        r.entity_id = ent.value.trim();
        paintHint();
        refreshValueList();
      });
      ent.addEventListener("change", () => queueSave());

      const what = select(
        [
          { value: "state", label: "its state" },
          { value: "attr", label: "an attribute" },
        ],
        r.attribute !== null && r.attribute !== undefined ? "attr" : "state",
        { "aria-label": `Rule ${i + 1}: state or attribute` }
      );
      const attr = h("input", {
        class: "ev2-input ev2r-attr",
        type: "text",
        value: r.attribute || "",
        placeholder: "attribute, e.g. temperature",
        "aria-label": `Rule ${i + 1}: attribute name`,
        spellcheck: "false",
      });
      attr.hidden = what.value !== "attr";
      what.addEventListener("change", () => {
        r.attribute = what.value === "attr" ? attr.value.trim() : null;
        attr.hidden = what.value !== "attr";
        if (!attr.hidden) attr.focus();
        queueSave();
      });
      attr.addEventListener("input", () => (r.attribute = attr.value));
      attr.addEventListener("change", () => queueSave());

      const op = select(OPS, r.op || "is", { "aria-label": `Rule ${i + 1}: comparison` });
      const valListId = nextId("vals");
      const valList = h("datalist", { id: valListId });
      const val = h("input", {
        class: "ev2-input ev2r-val",
        type: "text",
        list: valListId,
        value: r.value === null || r.value === undefined ? "" : String(r.value),
        "aria-label": `Rule ${i + 1}: value`,
        spellcheck: "false",
      });
      function refreshValueList() {
        const numeric = r.op === "above" || r.op === "below";
        val.inputMode = numeric ? "decimal" : "text";
        val.placeholder = numeric ? "number" : "value, e.g. on";
        const e = known();
        const states = numeric
          ? []
          : [...new Set([e && e.state, ...COMMON_STATES].filter(Boolean))];
        valList.replaceChildren(...states.map((v) => h("option", { value: v })));
      }
      refreshValueList();
      op.addEventListener("change", () => {
        r.op = op.value;
        refreshValueList();
        queueSave();
      });
      val.addEventListener("input", () => (r.value = val.value));
      val.addEventListener("change", () => queueSave());

      wrap.append(ent, what, attr, op, val, valList, hint);
      if (!s.entities) {
        // Load the entity list the first time an entity rule is shown.
        entities().then((list) => {
          s.entities = list;
          if (!list.length) {
            hint.textContent =
              "Home Assistant isn't set up or can't be reached; type the entity id.";
            return;
          }
          ent.setAttribute("list", entityDatalist(list));
          paintHint();
          refreshValueList();
        });
      }
      return wrap;
    }

    function timeFields(r, i) {
      const start = h("input", {
        class: "ev2-input ev2r-time",
        type: "time",
        value: r.start || "",
        "aria-label": `Rule ${i + 1}: from`,
      });
      const end = h("input", {
        class: "ev2-input ev2r-time",
        type: "time",
        value: r.end || "",
        "aria-label": `Rule ${i + 1}: until`,
      });
      const note = h("span", { class: "ev2r-hint" });
      const paint = () => {
        note.textContent =
          TIME_RE.test(r.start) && TIME_RE.test(r.end) && r.start > r.end
            ? "runs past midnight"
            : "";
      };
      paint();
      start.addEventListener("change", () => {
        r.start = start.value;
        paint();
        queueSave();
      });
      end.addEventListener("change", () => {
        r.end = end.value;
        paint();
        queueSave();
      });
      return h("span", { class: "ev2r-fields" }, "is between", start, "and", end, note);
    }

    function dayFields(r, i) {
      const group = h("span", {
        class: "ev2-seg ev2-seg--sm ev2r-days",
        role: "group",
        "aria-label": `Rule ${i + 1}: days`,
      });
      const paint = () =>
        group
          .querySelectorAll("button[data-day]")
          .forEach((b) =>
            b.setAttribute(
              "aria-pressed",
              r.days.includes(Number(b.dataset.day)) ? "true" : "false"
            )
          );
      DAY_NAMES.forEach((name, d) =>
        group.append(
          h(
            "button",
            {
              type: "button",
              dataset: { day: String(d) },
              title: DAY_LONG[d],
              "aria-label": DAY_LONG[d],
              onclick: () => {
                r.days = r.days.includes(d) ? r.days.filter((x) => x !== d) : [...r.days, d];
                paint();
                queueSave();
              },
            },
            name
          )
        )
      );
      paint();
      const quick = (label, days) =>
        h(
          "button",
          {
            type: "button",
            class: "ev2-link ev2-link--quiet ev2r-quick",
            onclick: () => {
              r.days = days;
              paint();
              queueSave();
            },
          },
          label
        );
      return h(
        "span",
        { class: "ev2r-fields" },
        "is",
        group,
        quick("Weekdays", [0, 1, 2, 3, 4]),
        quick("Weekend", [5, 6])
      );
    }

    function deviceFields(r, i) {
      const wrap = h("span", { class: "ev2r-fields" }, "is one of");
      if (!s.devices.length) {
        wrap.append(h("span", { class: "ev2r-hint" }, "No displays yet."));
        return wrap;
      }
      const list = h("span", {
        class: "ev2r-devs",
        role: "group",
        "aria-label": `Rule ${i + 1}: displays`,
      });
      s.devices.forEach((d) => {
        const id = nextId("dev");
        const box = h("input", { type: "checkbox", id });
        box.checked = r.device_ids.includes(d.id);
        box.addEventListener("change", () => {
          r.device_ids = box.checked
            ? [...new Set([...r.device_ids, d.id])]
            : r.device_ids.filter((x) => x !== d.id);
          queueSave();
        });
        list.append(h("label", { class: "ev2r-dev", for: id }, box, d.name));
      });
      // A display this server no longer has: show it so it can be removed.
      r.device_ids
        .filter((x) => !s.devices.some((d) => d.id === x))
        .forEach((x) => list.append(h("span", { class: "ev2r-hint" }, `${x} (gone)`)));
      wrap.append(list);
      return wrap;
    }

    function ruleRow(r, i) {
      const kind = select(KINDS, r.kind, { "aria-label": `Rule ${i + 1}: what to check` });
      kind.addEventListener("change", () => {
        s.rules[i] = blankRule(kind.value);
        render();
        queueSave();
      });
      const fields =
        r.kind === "time"
          ? timeFields(r, i)
          : r.kind === "days"
            ? dayFields(r, i)
            : r.kind === "device"
              ? deviceFields(r, i)
              : entityFields(r, i);
      const remove = h(
        "button",
        {
          type: "button",
          class: "ev2-iconbtn ev2r-rm",
          "aria-label": `Remove rule ${i + 1}`,
          title: "Remove this rule",
          onclick: () => {
            s.rules.splice(i, 1);
            if (!s.rules.length) s.on = false;
            render();
            queueSave(0);
          },
        },
        h("i", { class: "ph ph-x", "aria-hidden": "true" })
      );
      const passed = s.now && Array.isArray(s.now.rules) ? s.now.rules[i] : undefined;
      const nowTag =
        passed === undefined
          ? null
          : h(
              "span",
              { class: "ev2r-now" + (passed ? " is-true" : "") },
              passed ? "true now" : "false now"
            );
      return h(
        "li",
        { class: "ev2r-rule" },
        h("span", { class: "ev2r-lead" }, i === 0 ? "when" : s.match === "any" ? "or" : "and"),
        kind,
        fields,
        nowTag,
        remove,
        h("p", { class: "ev2r-rule-err", hidden: true })
      );
    }

    // -- otherwise ----------------------------------------------------------
    function optionField(spec, values) {
      const id = nextId("opt");
      const cur = Object.prototype.hasOwnProperty.call(values, spec.name)
        ? values[spec.name]
        : spec.default;
      let ctl;
      if (spec.type === "boolean") {
        ctl = h("input", { type: "checkbox", id });
        ctl.checked = cur === true || cur === "true";
        ctl.addEventListener("change", () => {
          values[spec.name] = ctl.checked;
          queueSave();
        });
        return h("label", { class: "ev2r-opt ev2r-opt--check", for: id }, ctl, spec.label);
      }
      if (spec.type === "select") {
        ctl = select(
          (spec.choices || []).map((c) => ({ value: c.value, label: c.label })),
          cur,
          { id }
        );
      } else {
        ctl = h("input", {
          class: "ev2-input",
          id,
          type: spec.type === "number" ? "number" : "text",
          value: cur === null || cur === undefined ? "" : String(cur),
          min: spec.min,
          max: spec.max,
          step: spec.step,
          placeholder: spec.placeholder,
        });
      }
      ctl.addEventListener("change", () => {
        values[spec.name] = spec.type === "number" ? Number(ctl.value) : ctl.value;
        queueSave();
      });
      return h(
        "span",
        { class: "ev2r-opt" },
        h("label", { for: id }, spec.label + (spec.unit ? ` (${spec.unit})` : "")),
        ctl
      );
    }

    function otherwiseBlock() {
      const current = (s.otherwise && s.otherwise.plugin) || "";
      const opts = [{ value: "", label: "nothing (leave it blank)" }].concat(
        s.widgets.map((w) => ({ value: w.id, label: w.name }))
      );
      if (current && !s.widgets.some((w) => w.id === current))
        opts.push({ value: current, label: `${current} (not installed)` });
      const sel = select(opts, current, { "aria-label": "Otherwise show" });
      sel.addEventListener("change", () => {
        s.otherwise = sel.value ? { plugin: sel.value, options: {} } : null;
        render();
        queueSave(0);
      });
      const block = h(
        "div",
        { class: "ev2r-other" },
        h("div", { class: "ev2r-line" }, h("span", { class: "ev2r-lead" }, "Otherwise show"), sel)
      );
      const widget = s.widgets.find((w) => w.id === current);
      if (widget && widget.options.length) {
        const values = s.otherwise.options;
        block.append(
          h(
            "div",
            { class: "ev2r-opts" },
            widget.options.map((o) => optionField(o, values))
          ),
          h("p", { class: "ev2r-help" }, "Other settings of this widget use their defaults.")
        );
      }
      return block;
    }

    // -- the whole builder -----------------------------------------------------
    function render() {
      if (s.statusBar) {
        root.replaceChildren(h("p", { class: "ev2r-help" }, "The status bar is always shown."));
        return;
      }
      const mode = select(
        [
          { value: "always", label: "always" },
          { value: "when", label: "only when…" },
        ],
        s.on ? "when" : "always",
        { "aria-label": "Show this tile" }
      );
      mode.addEventListener("change", () => {
        s.on = mode.value === "when";
        if (s.on && !s.rules.length) s.rules = [blankRule("entity")];
        render();
        queueSave(s.on ? SAVE_DELAY : 0);
      });
      const head = h(
        "div",
        { class: "ev2r-line ev2r-head" },
        h("span", { class: "ev2r-lead" }, "Show this tile"),
        mode
      );
      const parts = [head];
      if (s.on) {
        if (s.rules.length > 1) {
          const match = select(
            [
              { value: "all", label: "all" },
              { value: "any", label: "any" },
            ],
            s.match,
            { "aria-label": "How the rules combine" }
          );
          match.addEventListener("change", () => {
            s.match = match.value;
            render();
            queueSave();
          });
          parts.push(
            h(
              "div",
              { class: "ev2r-line" },
              h("span", { class: "ev2r-lead" }, "when"),
              match,
              "of these are true:"
            )
          );
        }
        parts.push(h("ul", { class: "ev2r-rules" }, s.rules.map(ruleRow)));
        parts.push(
          h(
            "div",
            { class: "ev2r-line" },
            h(
              "button",
              {
                type: "button",
                class: "ev2-btn ev2-btn--sm ev2r-add",
                disabled: s.rules.length >= 12 ? true : null,
                onclick: () => {
                  s.rules.push(blankRule("entity"));
                  render();
                  const rows = root.querySelectorAll(".ev2r-rule");
                  rows[rows.length - 1]?.querySelector("select, input")?.focus();
                },
              },
              h("i", { class: "ph ph-plus", "aria-hidden": "true" }),
              "Add a rule"
            )
          )
        );
        parts.push(otherwiseBlock());
        const pv = (value, label) =>
          h(
            "button",
            {
              type: "button",
              dataset: { ev2rPv: value },
              "aria-pressed": previewMode === value ? "true" : "false",
              onclick: () => setPreviewMode(value),
            },
            label
          );
        parts.push(
          h(
            "div",
            { class: "ev2r-line ev2r-pv" },
            h("span", { class: "ev2r-lead" }, "Preview"),
            h(
              "span",
              { class: "ev2-seg ev2-seg--sm", role: "group", "aria-label": "Preview ruled tiles" },
              pv("", "Live"),
              pv("show", "Shown"),
              pv("otherwise", "Otherwise")
            )
          )
        );
      }
      msgEl = h("p", { class: "ev2r-msg", "aria-live": "polite" });
      parts.push(msgEl);
      root.replaceChildren(...parts);
      say(nowWords());
      paintRowProblems(s.rules.map((_r, i) => s.errors[i] || ""));
    }

    async function load() {
      try {
        const [data, ch] = await Promise.all([getJSON(url), choices()]);
        if (s.dead) return;
        s.devices = ch.devices || [];
        s.widgets = ch.widgets || [];
        adopt(data);
        render();
      } catch {
        if (s.dead) return;
        root.replaceChildren(h("p", { class: "ev2r-msg is-bad" }, "Couldn't load the rules."));
      }
    }
    load();

    const api = {
      el,
      reload: load,
      destroy() {
        s.dead = true;
        clearTimeout(saveTimer);
        instances.delete(el);
      },
    };
    instances.set(el, api);
    return api;
  }

  // ---------------------------------------- the widget row's "Show when" group
  // Mount when a [data-ev2-rules-hook] <details> first opens. ``toggle``
  // doesn't bubble, so listen in the capture phase: rows re-rendered from the
  // server (Replace, Empty) need no re-wiring.
  document.addEventListener(
    "toggle",
    (ev) => {
      const d = ev.target;
      if (!(d instanceof HTMLElement) || !d.matches("[data-ev2-rules-hook]") || !d.open) return;
      const spot = d.querySelector("[data-ev2r-mount]");
      if (!spot || instances.has(spot)) return;
      const pageId = d.dataset.pageId || (window.EV2 && window.EV2.pageId);
      mount(spot, pageId, d.dataset.cellId);
    },
    true
  );

  window.EV2Rules = {
    mount,
    previewParam: () => previewMode,
    setPreviewMode,
    hasRules: (cellId) => ruled.has(cellId),
    // The editor's cells moved (a swap, a move, undo): rules go with their
    // widget, so the badges follow the ids that have rules now.
    setRuled(ids) {
      ruled.clear();
      (ids || []).forEach((id) => ruled.add(String(id)));
      paintBadges();
    },
  };

  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", watchPreview);
  else watchPreview();
})();
