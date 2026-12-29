(() => {
  const dialog = document.querySelector("#sketch");
  if (!dialog) return;
  const el = (selector) => dialog.querySelector(selector);
  const field = (key) => el("#sk-" + key);
  const frame = el("iframe");
  const status = el(".sk-note");
  const save = el("[data-save]");
  const undo = el("[data-undo]");
  const mode = field("mode");
  const input = field("input");
  const stack = [];
  let options,
    state,
    home,
    pending = false;
  const labels = ["layout", "style", "theme"];

  async function request(key, body) {
    const response = await fetch(
      dialog.dataset[key],
      body
        ? {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          }
        : {}
    );
    if (!response.headers.get("content-type")?.includes("application/json"))
      throw new Error("Sketch couldn’t reach Tesserae. Check your connection and sign-in.");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Try again.");
    return data;
  }

  function fit() {
    if (!state || !dialog.open) return;
    const stage = frame.parentElement;
    const scale = Math.min(
      (stage.clientWidth - 22) / state.width,
      (stage.clientHeight - 22) / state.height
    );
    frame.width = state.width;
    frame.height = state.height;
    frame.style.transform = "translate(-50%, -50%) scale(" + scale + ")";
  }
  new ResizeObserver(fit).observe(frame.parentElement);

  function button(label, text, click) {
    const b = document.createElement("button");
    b.type = "button";
    b.textContent = text;
    b.title = label;
    b.setAttribute("aria-label", label);
    b.onclick = click;
    return b;
  }

  function entities() {
    if (!home) return;
    const selected = state?.entities || [];
    const term = el("[type=search]").value.toLowerCase();
    const list = field("entities");
    list.replaceChildren();
    const matches = Object.keys(home.entities).filter(
      (k) => !selected.includes(k) && (k + " " + home.entities[k]).toLowerCase().includes(term)
    );
    for (const id of [...selected, ...matches.slice(0, 40)]) {
      const label = document.createElement("label");
      label.title = id;
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = selected.includes(id);
      box.disabled = !box.checked && selected.length >= 8;
      box.onchange = () => {
        const ids = box.checked ? [...selected, id] : selected.filter((k) => k !== id);
        const widgets = Array.from(new Set([...state.draft.widgets, "ha_entities"]));
        preview({ ...state, entities: ids, draft: { ...state.draft, widgets } });
      };
      label.append(box, home.entities[id]);
      list.append(label);
    }
    if (matches.length > 40) list.append("Search to narrow the list.");
  }

  function controls() {
    save.disabled = !state;
    undo.disabled = !stack.length;
    if (!state) {
      el(".sk-work").inert = true;
      return;
    }
    const { draft, width, height, live } = state;
    for (const key of labels) field(key).value = draft[key];
    field("size").value = width + "x" + height;
    field("live").checked = live;
    field("source").textContent = live ? "Using widget settings" : "Showing samples";
    const items = field("widgets");
    items.replaceChildren();
    const change = (widgets) => preview({ ...state, draft: { ...draft, widgets } });
    for (const [index, key] of draft.widgets.entries()) {
      const name = options.widgets[key];
      const others = draft.widgets.filter((k) => k !== key);
      const pair = document.createElement("span");
      const lead = button("Feature " + name, name, () =>
        preview({ ...state, draft: { ...draft, layout: "focus", widgets: [key, ...others] } })
      );
      lead.setAttribute("aria-pressed", String(index === 0 && draft.layout === "focus"));
      pair.append(lead);
      if (others.length) pair.append(button("Remove " + name, "×", () => change(others)));
      items.append(pair);
    }
    const add = field("add");
    add.replaceChildren(new Option("+ Add widget", ""));
    for (const [id, name] of Object.entries(options.widgets)) {
      if (!draft.widgets.includes(id)) add.add(new Option(name, id));
    }
    add.hidden = draft.widgets.length >= 6 || add.length === 1;
    add.onchange = () => {
      if (add.value) change([...draft.widgets, add.value]);
    };
    entities();
    fit();
  }

  function busy(active, message = "") {
    pending = active;
    dialog.setAttribute("aria-busy", String(active));
    el(".sk-work").inert = active;
    el("footer").inert = active;
    status.textContent = message;
  }

  async function preview(next, prompt = "", back = false) {
    if (pending) return;
    if (next?.draft?.widgets.length > 6) {
      status.textContent = "Remove a widget to make room for Home status.";
      controls();
      return;
    }
    busy(true, prompt && mode.value ? "Asking Home Assistant…" : "Drawing preview…");
    let message = "";
    try {
      const data = await request("preview", { ...next, prompt, task: prompt ? mode.value : "" });
      if (back) stack.pop();
      else if (state) {
        stack.push(state);
        if (stack.length > 20) stack.shift();
      }
      state = { ...next, draft: data.draft };
      if (!state.draft.widgets.includes("ha_entities")) state.entities = [];
      frame.srcdoc = data.html;
      field("name").placeholder = data.name;
      if (prompt) {
        input.value = "";
        input.placeholder = "Try “add sunrise” or “make clock larger”";
      }
    } catch (e) {
      message = e.message;
    } finally {
      busy(false, message);
      controls();
      if (message) status.scrollIntoView({ block: "nearest" });
      else if (prompt && dialog.open) el(".sk-stage").scrollIntoView({ block: "nearest" });
    }
  }

  function privacy() {
    field("privacy").textContent = mode.value
      ? "Your AI provider receives the prompt, display size, widget list and layout. Charges may apply. Entity selections stay here."
      : "Match widget names locally. Try “add news” or “remove clock”.";
  }
  mode.onchange = privacy;
  el("[type=search]").oninput = entities;
  async function loadHome() {
    try {
      home = await request("home");
      for (const [key, name] of Object.entries(home.tasks))
        mode.add(new Option("AI · " + name, key));
      field("setup").hidden = mode.options.length > 1;
      field("home").hidden = !options.widgets.ha_entities || !Object.keys(home.entities).length;
      entities();
    } catch (e) {
      field("privacy").textContent = e.message;
    }
  }

  document.querySelector("[data-open-sketch]").onclick = async () => {
    dialog.showModal();
    if (state || pending) {
      fit();
      return;
    }
    busy(true, "Loading widgets…");
    try {
      options = await request("options");
      for (const key of ["theme", "style"]) {
        field(key).replaceChildren();
        for (const value of options[key + "s"])
          field(key).add(new Option(value[0].toUpperCase() + value.slice(1), value));
      }
      const editor = document.querySelector("#ev2");
      const dims = [Number(editor?.dataset.panelW), Number(editor?.dataset.panelH)];
      const [width, height] = dims.every((n) => n >= 100 && n <= 4000) ? dims : [800, 480];
      const sizes = new Set([width + "x" + height, ...options.sizes.map((s) => s.w + "x" + s.h)]);
      field("size").replaceChildren();
      for (const size of sizes) field("size").add(new Option(size.replace("x", " × "), size));
      const available = Object.keys(options.widgets);
      const widgets = ["weather_now", "clock_analog", "calendar_day"].filter((k) =>
        available.includes(k)
      );
      for (const example of dialog.querySelectorAll("[data-example]")) {
        example.hidden = !example.dataset.example
          .split(/, | and /)
          .every((word) =>
            Object.values(options.widgets).some((name) => name.toLowerCase() === word.toLowerCase())
          );
      }
      if (!available.length)
        throw new Error("Enable a supported widget in Settings to start a sketch.");
      privacy();
      if (!home) loadHome();
      busy(false);
      await preview({
        width,
        height,
        live: false,
        entities: [],
        draft: { widgets: widgets.length ? widgets : available.slice(0, 3) },
      });
      input.focus();
    } catch (e) {
      busy(false, e.message);
      el(".sk-work").inert = true;
    }
  };
  el(".sk-prompt").onsubmit = (e) => {
    e.preventDefault();
    if (input.value.trim()) preview(state, input.value.trim());
  };
  input.onkeydown = (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      input.form.requestSubmit();
    }
  };
  for (const sample of dialog.querySelectorAll("[data-example]"))
    sample.onclick = () => {
      if (mode.value) {
        input.value = sample.dataset.example;
        input.focus();
      } else {
        preview(state, sample.dataset.example);
      }
    };
  for (const key of labels)
    field(key).onchange = () =>
      preview({ ...state, draft: { ...state.draft, [key]: field(key).value } });
  field("size").onchange = () => {
    const [width, height] = field("size").value.split("x").map(Number);
    preview({ ...state, width, height });
  };
  field("live").onchange = () => preview({ ...state, live: field("live").checked });
  undo.onclick = () => preview(stack.at(-1), "", true);
  el("[data-close]").onclick = () => dialog.close();
  dialog.onkeydown = (e) => e.stopPropagation();
  save.onclick = async () => {
    if (!state || pending) return;
    busy(true, "Creating dashboard…");
    save.disabled = true;
    try {
      if (window.tesseraeEditor && !(await window.tesseraeEditor.saveAll()))
        throw new Error("Finish saving the open dashboard first.");
      const data = await request("create", { ...state, name: field("name").value });
      location.assign(data.url);
    } catch (e) {
      busy(false, e.message);
      save.disabled = false;
    }
  };
})();
