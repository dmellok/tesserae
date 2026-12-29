(() => {
  const el = (id) => document.getElementById("ada-" + id);
  const root = document.getElementById("ada");
  const panel = el("window"),
    launcher = el("launch"),
    input = el("input"),
    thread = el("thread"),
    log = el("log"),
    draft = el("draft");
  const settings = Array.from(document.querySelectorAll("[data-ada-settings]"));
  // An ingress URL may contain a Home Assistant session. Never persist it.
  const storage =
    "tesserae-chat:" +
    (root.dataset.chat.includes("/hassio_ingress/") ? "ingress" : root.dataset.chat) +
    ":";
  const read = (key) => {
    try {
      return localStorage.getItem(storage + key);
    } catch {
      return null;
    }
  };
  const write = (key, value) => {
    try {
      localStorage.setItem(storage + key, value);
    } catch {
      /* This tab only. */
    }
  };
  let cat = ["ada", "tux"].includes(read("cat")) ? read("cat") : "agent";
  let provider = read("provider") || "local";
  if (!["local", "openai", "ha"].includes(provider) && !provider.startsWith("ai_task."))
    provider = "local";
  let history = [],
    spec = null,
    busy = false,
    options,
    tasks;
  const name = () => ({ ada: "Ada", tux: "Tux", agent: "Tess" })[cat];
  const source = () =>
    provider === "local" ? "Local commands" : provider === "openai" ? "OpenAI" : "Home Assistant";
  async function request(key, body) {
    const response = await fetch(root.dataset[key], {
      redirect: "error",
      signal: AbortSignal.timeout(70000),
      ...(body
        ? {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
          }
        : {}),
    });
    if (!response.headers.get("content-type")?.includes("application/json"))
      throw new Error("Check your connection and sign in again.");
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "Couldn’t complete that request.");
    return data;
  }
  const motion = matchMedia("(prefers-reduced-motion: no-preference)");
  let gazeFrame, restTimer, introTimer;
  let pointer;
  function rest() {
    cancelAnimationFrame(gazeFrame);
    clearTimeout(restTimer);
    gazeFrame = pointer = null;
    delete launcher.dataset.tracking;
  }
  function look() {
    gazeFrame = null;
    if (!pointer || launcher.hidden) return;
    const box = launcher.getBoundingClientRect();
    const dx = pointer.x - box.left - box.width / 2;
    const dy = pointer.y - box.top - box.height / 2;
    // Limit the turn near the rim while retaining fine movement up close.
    const distance = Math.hypot(dx, dy, 100);
    const x = dx / distance,
      y = dy / distance;
    launcher.style.setProperty("--yaw", x * 37 + "deg");
    launcher.style.setProperty("--pitch", -y * 33 + "deg");
    launcher.style.setProperty("--roll", x * y * 16 + "deg");
    launcher.style.setProperty("--foreshorten", x * 0.34);
    launcher.dataset.tracking = "";
    clearTimeout(restTimer);
    restTimer = setTimeout(rest, 2600);
  }
  function follow(event) {
    if (event.pointerType !== "mouse" || launcher.hidden) return;
    pointer = { x: event.clientX, y: event.clientY };
    if (!introTimer && !gazeFrame) gazeFrame = requestAnimationFrame(look);
  }
  function animateAgent() {
    rest();
    clearTimeout(introTimer);
    introTimer = null;
    const enabled = cat === "agent" && motion.matches;
    window.removeEventListener("pointermove", follow);
    if (enabled) window.addEventListener("pointermove", follow, { passive: true });
    launcher.querySelectorAll(".companion-agent [begin]").forEach((part) => {
      if (!enabled) part.endElement?.();
      else if (!launcher.hidden) part.beginElement?.();
    });
    if (enabled && !launcher.hidden) {
      // Keep the two tiles aligned until they finish becoming eyes.
      introTimer = setTimeout(() => {
        introTimer = null;
        look();
      }, 1000);
    }
  }
  window.addEventListener("blur", rest);
  document.documentElement.addEventListener("pointerleave", rest);
  motion.addEventListener("change", animateAgent);
  function updateCat() {
    document.documentElement.dataset.companion = cat;
    document.querySelectorAll("[data-cat-name]").forEach((t) => (t.textContent = name()));
    document
      .querySelectorAll("[data-cat]")
      .forEach((button) => button.setAttribute("aria-pressed", String(button.dataset.cat === cat)));
    launcher.setAttribute("aria-label", "Chat with " + name());
    launcher.title = "Chat with " + name();
    animateAgent();
    el("greeting").textContent =
      cat === "ada"
        ? "Hi, I’m Ada. What would you like to see on your display?"
        : cat === "tux"
          ? "Tux here. What goes on the screen?"
          : "Hi, I’m Tess. What would you like on your dashboard?";
  }
  function updateSource() {
    el("source").textContent = source();
    el("disclosure").textContent =
      provider === "local"
        ? "Local commands · Chat clears when you leave this page."
        : source() + " receives recent chat and layout details. Charges may apply.";
  }
  function clear() {
    delete root.dataset.mood;
    history = [];
    spec = null;
    log.replaceChildren();
    el("intro").hidden = false;
    draft.hidden = true;
    el("stage").firstElementChild.removeAttribute("srcdoc");
    el("status").textContent = "";
    input.value = "";
  }
  function selectProvider(next) {
    if (next !== provider) {
      // Never forward an earlier conversation to a newly selected service.
      clear();
      provider = next;
      write("provider", provider);
      updateSource();
    }
  }
  const mode = () => (provider.startsWith("ai_task.") ? "ha" : provider);
  function reflect() {
    for (const box of settings) {
      const get = (k) => box.querySelector("[data-" + k + "]");
      get("provider").value = mode();
      get("privacy").textContent =
        provider === "local"
          ? "Try “Weather and clock”, then “Add a calendar”. Local commands run on this server without an AI account."
          : source() +
            " receives your messages, recent replies, widget names, display size and draft. Charges may apply. Switching providers clears this chat.";
      get("api").hidden = provider !== "openai";
      get("ha").hidden = mode() !== "ha";
      if (options) {
        get("key-status").textContent = options.saved
          ? "Using your saved chat key."
          : options.shared
            ? "Using the server’s existing OpenAI key. Add a separate key below if you prefer."
            : "Save a key for chat on this server. Other admins can use it too. Image settings stay the same.";
        get("remove-key").hidden = !options.saved;
        get("key-form").hidden = options.saved;
      }
      if (tasks) {
        const select = get("task");
        select.replaceChildren(new Option("Choose an AI Task", ""));
        for (const [id, label] of Object.entries(tasks)) select.add(new Option(label, id));
        select.value = tasks[provider] ? provider : "";
        get("task-help").textContent = Object.keys(tasks).length
          ? ""
          : "Connect Home Assistant with a text AI Task, then reopen these settings.";
      }
    }
  }
  async function load(box) {
    const status = box.querySelector("[data-settings-status]");
    status.textContent = "";
    reflect();
    try {
      if (provider === "openai") options = await request("options");
      if (mode() === "ha") tasks = (await request("tasks")).tasks;
      reflect();
    } catch (e) {
      status.textContent = e.message;
    }
  }
  for (const box of settings) {
    const get = (k) => box.querySelector("[data-" + k + "]");
    box.querySelectorAll("[data-cat]").forEach(
      (button) =>
        (button.onclick = () => {
          cat = button.dataset.cat;
          write("cat", cat);
          updateCat();
        })
    );
    get("provider").onchange = (e) => {
      selectProvider(e.target.value);
      settings.forEach((item) => item.querySelector("[data-key-form]").reset());
      load(box);
    };
    get("task").onchange = (e) => {
      selectProvider(e.target.value || "ha");
      reflect();
    };
    async function saveKey(key) {
      const status = get("settings-status");
      status.textContent = key ? "Verifying key…" : "Removing key…";
      box.inert = true;
      try {
        options = await request("options", { key });
        status.textContent = key ? "Key verified and saved." : "Chat key removed.";
        reflect();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        box.inert = false;
        get("key-form").reset();
      }
    }
    get("key-form").onsubmit = (e) => {
      e.preventDefault();
      const key = e.target.elements.key.value.trim();
      if (key) saveKey(key);
    };
    get("remove-key").onclick = () => saveKey("");
    if (!panel.contains(box)) load(box);
  }
  document
    .querySelector("[data-chat-toggle]")
    ?.addEventListener("submit", () => write("provider", "local"));
  updateCat();
  updateSource();
  let opener;
  function configure(open) {
    el("config-panel").hidden = !open;
    el("conversation").hidden = open;
    el("config").setAttribute("aria-expanded", String(open));
    if (open) {
      const box = panel.querySelector("[data-ada-settings]");
      load(box);
      box.querySelector('[aria-pressed="true"]').focus();
    } else {
      panel.querySelector("[data-key-form]").reset();
      input.focus();
    }
  }
  function show(button) {
    opener = button;
    rest();
    launcher.hidden = true;
    launcher.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    configure(
      provider === "ha" || (provider === "openai" && options && !options.saved && !options.shared)
    );
    fit();
  }
  function close() {
    panel.hidden = true;
    launcher.hidden = false;
    launcher.setAttribute("aria-expanded", "false");
    panel.querySelector("[data-key-form]").reset();
    opener?.focus();
  }
  launcher.onclick = () => show(launcher);
  document.querySelectorAll("[data-ada-open]").forEach((b) => (b.onclick = () => show(b)));
  el("close").onclick = close;
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.stopPropagation();
      close();
    }
  });
  el("new").onclick = () => {
    clear();
    configure(false);
  };
  el("config").onclick = () => configure(el("config-panel").hidden);
  el("return").onclick = () => configure(false);
  function fit() {
    if (!spec || draft.hidden) return;
    const stage = el("stage"),
      frame = stage.firstElementChild;
    const scale = Math.min(stage.clientWidth / spec.width, stage.clientHeight / spec.height);
    frame.width = spec.width;
    frame.height = spec.height;
    frame.style.transform = "translate(-50%,-50%) scale(" + scale + ")";
  }
  new ResizeObserver(fit).observe(el("stage"));
  input.addEventListener("input", () => {
    if (busy) return;
    if (input.value.trim()) root.dataset.mood = "curious";
    else delete root.dataset.mood;
  });
  function pending(value, status = "", mood = "thinking") {
    root.dataset.mood = mood;
    busy = value;
    for (const item of [el("config"), el("new"), el("save"), el("compose").querySelector("button")])
      item.disabled = value;
    for (const box of settings) box.inert = value;
    el("status").textContent = status;
    thread.scrollTop = thread.scrollHeight;
  }
  function line(role, text) {
    const p = document.createElement("p");
    p.className = "ada-" + role;
    p.textContent = text;
    log.append(p);
    while (log.children.length > 32) log.firstChild.remove();
  }
  async function send(prompt) {
    if (!prompt || busy) return;
    if (
      provider === "ha" ||
      (provider === "openai" && options && !options.saved && !options.shared)
    ) {
      configure(true);
      return;
    }
    const params = { prompt, provider, cat, history, draft: spec?.draft };
    input.value = "";
    el("intro").hidden = true;
    line("user", prompt);
    pending(true, name() + " is thinking…");
    let status = "";
    try {
      const data = await request("chat", params);
      if (data.spec) {
        const preview = await request("preview", data.spec);
        spec = data.spec;
        el("stage").firstElementChild.srcdoc = preview.html;
        draft.hidden = false;
        el("save").hidden = false;
        el("edit").hidden = true;
        fit();
      }
      history = [
        ...history,
        { role: "user", text: prompt },
        { role: "assistant", text: data.message },
      ].slice(-8);
      line("assistant", data.message);
    } catch (error) {
      status = error.message;
      if (!input.value) input.value = prompt;
    } finally {
      pending(false, status, status ? "concerned" : "happy");
    }
  }
  el("compose").onsubmit = (e) => {
    e.preventDefault();
    send(input.value.trim());
  };
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      send(input.value.trim());
    }
  });
  root
    .querySelectorAll("[data-suggest]")
    .forEach((b) => (b.onclick = () => send(b.textContent.trim())));
  el("save").onclick = async () => {
    if (!spec || busy) return;
    pending(true, "Saving…");
    try {
      const saved = await request("create", spec);
      el("save").hidden = true;
      el("edit").href = saved.url;
      el("edit").hidden = false;
      pending(false, "Dashboard saved. No displays changed.", "happy");
    } catch (e) {
      pending(false, e.message, "concerned");
    }
  };
})();
