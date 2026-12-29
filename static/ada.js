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
  let provider = read("provider") || "local";
  if (
    !["local", "openai", "anthropic", "ha"].includes(provider) &&
    !provider.startsWith("ai_task.")
  )
    provider = "local";
  let history = [],
    spec = null,
    busy = false,
    options,
    tasks;
  const direct = () => provider === "openai" || provider === "anthropic";
  const keyState = () => (provider === "anthropic" ? options?.anthropic : options);
  const needsSetup = () =>
    provider === "ha" || (direct() && !keyState()?.saved && !keyState()?.shared);
  const source = () => {
    if (provider === "anthropic") return "Anthropic";
    if (provider === "openai") return "OpenAI";
    return provider === "local" ? "Local commands" : "Home Assistant";
  };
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
  // Redraw the same two paths for every expression. Blink and gaze transforms
  // operate on this pair, so an expression can never sit on top of open eyes.
  const eye = (width, height, angle = 0, dy = 0) => ({ width, height, angle, dy });
  const pair = (w, h, angle, dy) => [eye(w, h, angle, dy), eye(w, h, -angle, dy)];
  const expressions = {
    neutral: pair(34, 68),
    attentive: pair(28, 78, 0, -7),
    surprised: pair(60, 60, 0, -3),
    excited: pair(49, 74, -9, 4),
    happy: ["arc", "arc"],
    laughing: ["chevron", "chevron"],
    angry: pair(52, 22, 29, -2),
    sad: pair(34, 52, 26, 12),
    scared: ["ring", "ring"],
    suspicious: [eye(36, 62, -5), eye(43, 16, -9)],
    confused: [eye(29, 65, -10, -6), eye(40, 23, 22, 7)],
    curious: [eye(40, 78, 0, -2), eye(32, 54)],
    proud: pair(46, 24, -15, -15),
    shy: pair(29, 45, 8, 16),
    unimpressed: pair(49, 15, 0, 2),
    sleepy: pair(36, 18, -7, 14),
    thinking: pair(32, 48, 0, -5),
    wink: [eye(36, 67), "arc"],
  };
  function express(svg, mood) {
    if (svg.dataset.expression === mood) return;
    svg.dataset.expression = mood;
    const eyes = expressions[mood];
    svg.toggleAttribute(
      "data-squint",
      eyes.some((e) => e === "arc" || e === "chevron" || e.height < 30)
    );
    svg.querySelectorAll(".agent-eyes path").forEach((path, i) => {
      const x = i ? 174 : 82;
      const shape = eyes[i];
      if (typeof shape === "string") {
        path.style.rotate = "0deg";
        if (shape === "ring") {
          path.setAttribute("d", `M${x} 97a25 36 0 1 0 .1 0Z M${x} 113a10 20 0 1 1 -.1 0Z`);
          return;
        }
        if (shape === "chevron") {
          const d = i ? -1 : 1;
          path.setAttribute(
            "d",
            `M${x - d * 16} 95l${d * 42} 24q${d * 12} 9 0 18l${-d * 42} 24q${-d * 19} 4 ${-d * 13} -16l${d * 30} -17l${-d * 30} -17q${-d * 6} -20 ${d * 13} -16Z`
          );
          return;
        }
        path.setAttribute(
          "d",
          `M${x - 28} 134q28 -46 56 0q3 14 -10 12q-18 -23 -36 0q-13 2 -10 -12Z`
        );
        return;
      }
      const { width, height, angle, dy } = shape;
      const r = Math.min(width, height) / 2;
      const w = width - 2 * r,
        h = height - 2 * r;
      path.style.rotate = angle + "deg";
      path.setAttribute(
        "d",
        `M${x - w / 2} ${128 + dy - height / 2}h${w}q${r} 0 ${r} ${r}v${h}q0 ${r} ${-r} ${r}` +
          `h${-w}q${-r} 0 ${-r} ${-r}v${-h}q0 ${-r} ${r} ${-r}Z`
      );
    });
  }
  const avatar = launcher.querySelector(".companion-agent");
  const portrait = panel.querySelector("header .companion-agent");
  const motion = matchMedia("(prefers-reduced-motion: no-preference)");
  let gazeFrame, restTimer, introTimer, sleepTimer;
  function napLater() {
    clearTimeout(sleepTimer);
    if (!launcher.hidden && motion.matches)
      sleepTimer = setTimeout(() => express(avatar, "sleepy"), 45000);
  }
  let pointer;
  function rest() {
    cancelAnimationFrame(gazeFrame);
    clearTimeout(restTimer);
    gazeFrame = pointer = null;
    delete launcher.dataset.tracking;
    express(avatar, "neutral");
    napLater();
  }
  function look() {
    gazeFrame = null;
    if (!pointer || launcher.hidden) return;
    clearTimeout(sleepTimer);
    const box = launcher.getBoundingClientRect();
    const dx = pointer.x - box.left - box.width / 2;
    const dy = pointer.y - box.top - box.height / 2;
    // Limit the turn near the rim while retaining fine movement up close.
    const distance = Math.hypot(dx, dy, 100);
    const near = Math.hypot(dx, dy) / box.width;
    express(avatar, near < 0.5 ? "wink" : near < 1.1 ? "surprised" : "neutral");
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
    const enabled = motion.matches;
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
  function catLook(on) {
    document.documentElement.toggleAttribute("data-tess-cat", on);
    for (const box of settings)
      box.querySelector("[data-tess-cat-toggle]").setAttribute("aria-checked", String(on));
  }
  function updateSource() {
    el("source").textContent = source();
    el("disclosure").textContent =
      provider === "local"
        ? "Local commands · Chat clears when you leave this page."
        : source() + " receives recent chat and layout details. Charges may apply.";
  }
  function clear() {
    express(portrait, "neutral");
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
      get("api").hidden = !direct();
      get("ha").hidden = mode() !== "ha";
      if (direct()) {
        const state = keyState();
        const form = get("key-form");
        form.elements.provider.value = provider;
        get("key-label").textContent = source() + " API key";
        form.elements.key.placeholder = provider === "anthropic" ? "sk-ant-…" : "sk-…";
        get("key-status").textContent = state?.saved
          ? "Using the saved " + source() + " chat key."
          : state?.shared
            ? "Using the server’s existing OpenAI key. Add a separate key below if you prefer."
            : (provider === "anthropic" ? "Claude Haiku 5.5. " : "") +
              "Other admins on this server can use the saved chat key.";
        get("remove-key").hidden = !state?.saved;
        form.hidden = !!state?.saved;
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
      if (direct()) options = await request("options");
      if (mode() === "ha") tasks = (await request("tasks")).tasks;
      reflect();
    } catch (e) {
      status.textContent = e.message;
    }
  }
  for (const box of settings) {
    const get = (k) => box.querySelector("[data-" + k + "]");
    const picker = get("expression-picker");
    for (const mood of Object.keys(expressions))
      picker.add(new Option(mood[0].toUpperCase() + mood.slice(1), mood));
    picker.onchange = () => express(box.querySelector(".companion-agent"), picker.value);
    get("tess-cat-toggle").onclick = () => {
      const on = !document.documentElement.hasAttribute("data-tess-cat");
      catLook(on);
      write("cat-look", on ? "1" : "0");
    };
    get("provider").onchange = (e) => {
      selectProvider(e.target.value);
      settings.forEach((item) => {
        item.querySelector("[data-key-form]").reset();
        item.querySelector("[data-settings-status]").textContent = "";
      });
      load(box);
    };
    get("task").onchange = (e) => {
      selectProvider(e.target.value || "ha");
      reflect();
    };
    async function saveKey(key) {
      const status = get("settings-status");
      status.textContent = key ? "Verifying key…" : "Removing key…";
      for (const item of settings) item.inert = true;
      try {
        options = await request("options", { key, provider });
        status.textContent = key ? "Key verified and saved." : "Chat key removed.";
        reflect();
      } catch (error) {
        status.textContent = error.message;
      } finally {
        for (const item of settings) item.inert = false;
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
  if (direct() && settings.every((box) => panel.contains(box)))
    load(panel.querySelector("[data-ada-settings]"));
  catLook(read("cat-look") === "1");
  animateAgent();
  updateSource();
  let opener;
  function configure(open) {
    el("config-panel").hidden = !open;
    el("conversation").hidden = open;
    el("config").setAttribute("aria-expanded", String(open));
    if (open) {
      const box = panel.querySelector("[data-ada-settings]");
      load(box);
      box.querySelector("[data-expression-picker]").focus();
    } else {
      panel.querySelector("[data-key-form]").reset();
      input.focus();
    }
  }
  function show(button) {
    opener = button;
    launcher.hidden = true;
    rest();
    if (!busy && !input.value && !log.children.length) express(portrait, "attentive");
    launcher.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    configure(needsSetup());
    fit();
  }
  function close() {
    panel.hidden = true;
    launcher.hidden = false;
    napLater();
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
    const text = input.value.trim();
    let mood = text ? "curious" : "attentive";
    if (text.endsWith("?")) mood = "confused";
    if (text.endsWith("!")) mood = "excited";
    if (/[😂🤣]$/u.test(text)) mood = "laughing";
    if (/❤️?$/u.test(text)) mood = "shy";
    express(portrait, mood);
  });
  function pending(value, status = "", mood = "thinking") {
    express(portrait, mood);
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
    if (needsSetup()) {
      configure(true);
      return;
    }
    const params = { prompt, provider, history, draft: spec?.draft };
    input.value = "";
    el("intro").hidden = true;
    line("user", prompt);
    pending(true, "Tess is thinking…");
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
      pending(false, status, status ? "sad" : "happy");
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
      pending(false, "Dashboard saved. No displays changed.", "proud");
    } catch (e) {
      pending(false, e.message, "sad");
    }
  };
})();
