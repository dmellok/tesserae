(() => {
  const panel = document.getElementById("ada-window");
  const el = (id) =>
    document.getElementById("ada-" + id) || panel.ownerDocument.getElementById("ada-" + id);
  const root = document.getElementById("ada");
  const launcher = el("launch"),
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
  let provider = read("provider") || "";
  if (
    !["openai", "anthropic", "local_model", "ha"].includes(provider) &&
    !provider.startsWith("ai_task.")
  )
    provider = "";
  let history = [],
    spec = null,
    busy = false,
    options,
    tasks;
  let model = read("openai-model");
  let claudeModel = read("anthropic-model");
  const selectedClaude = () =>
    Object.hasOwn(options?.anthropic?.models || {}, claudeModel) ? claudeModel : "";
  const local = () => provider === "local_model";
  let localModel = read("local-model");
  const direct = () => local() || provider === "openai" || provider === "anthropic";
  const selectedModel = () =>
    local() ? localModel : provider === "openai" ? model : selectedClaude();
  const connection = () => (local() ? { connection_id: options?.local_model?.connection_id } : {});
  const toolsOn = () => direct() && options?.mcp?.provider === provider && !!options.mcp.active;
  const keyState = () => (provider === "openai" ? options : options?.[provider]);
  const needsSetup = () =>
    !provider ||
    provider === "ha" ||
    (provider === "anthropic" && !selectedClaude()) ||
    (local() && !Object.hasOwn(options?.local_model?.models || {}, localModel)) ||
    (direct() && !keyState()?.saved && !keyState()?.shared);
  const source = () => {
    if (local()) return "Your local server";
    if (provider === "anthropic") return "Anthropic";
    if (provider === "openai") return "OpenAI";
    return provider ? "Home Assistant" : "Choose a provider";
  };
  async function request(key, body) {
    const query =
      key === "options" && !body && provider === "anthropic" ? "?provider=anthropic" : "";
    const response = await fetch(root.dataset[key] + query, {
      redirect: "error",
      signal: AbortSignal.timeout(
        local() || provider === "anthropic" || (provider === "openai" && model === "gpt-6.3-astra")
          ? 105000
          : 70000
      ),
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
  // Give the visible settings sample a few natural reactions, independent
  // of the chat's state. Hidden samples and reduced motion need no timer.
  const samples = new Set();
  const poses = ["attentive", "curious", "happy", "thinking", "wink", "sleepy"];
  let sampleIndex = 0,
    sampleTimer;
  function cycleSamples() {
    clearTimeout(sampleTimer);
    const active = motion.matches && !document.hidden && samples.size;
    for (const sample of samples) express(sample, active ? poses[sampleIndex] : "neutral");
    if (active)
      sampleTimer = setTimeout(() => {
        sampleIndex = (sampleIndex + 1) % poses.length;
        cycleSamples();
      }, 3200);
  }
  if ("IntersectionObserver" in window) {
    const observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) samples.add(entry.target);
        else samples.delete(entry.target);
      }
      cycleSamples();
    });
    for (const box of settings) observer.observe(box.querySelector(".companion-agent"));
    document.addEventListener("visibilitychange", cycleSamples);
    motion.addEventListener("change", cycleSamples);
  }

  let settleTimer;
  function react(mood) {
    clearTimeout(settleTimer);
    express(portrait, mood);
    if (!busy && motion.matches && !panel.hidden) {
      settleTimer = setTimeout(() => {
        if (!panel.hidden && !busy && motion.matches) express(portrait, "neutral");
      }, 3500);
    }
  }
  let gazeFrame, restTimer, introTimer, sleepTimer;
  // A couple of short glances before settling down. Pointer movement,
  // opening chat and reduced motion all interrupt the same idle sequence.
  const idle = [
    [8100, "curious"],
    [1500, "neutral"],
    [13300, "wink"],
    [650, "neutral"],
    [17600, "unimpressed"],
    [3850, "sleepy"],
  ];
  function napLater(index = 0) {
    clearTimeout(sleepTimer);
    if (!idle[index] || launcher.hidden || !motion.matches) return;
    const [delay, mood] = idle[index];
    sleepTimer = setTimeout(() => {
      express(avatar, mood);
      napLater(index + 1);
    }, delay);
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
    const intro = enabled && !launcher.closest(".topbar");
    window.removeEventListener("pointermove", follow);
    if (enabled) window.addEventListener("pointermove", follow, { passive: true });
    launcher.querySelectorAll(".companion-agent [begin]").forEach((part) => {
      if (!intro) part.endElement?.();
      else if (!launcher.hidden) part.beginElement?.();
    });
    if (intro && !launcher.hidden) {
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
  // This permission belongs to the open conversation, never to the token,
  // provider, account or browser storage. Every write still uses its own ticket.
  let autoApprove = false;
  let decidePending;
  function setAuto(enabled) {
    autoApprove = enabled && toolsOn() && !panel.hidden;
    el("auto").setAttribute("aria-checked", String(autoApprove));
    el("auto").setAttribute("aria-expanded", "false");
    el("consent").hidden = true;
    updateSource();
  }
  el("auto").onclick = () => {
    if (autoApprove || !el("consent").hidden) {
      setAuto(false);
      return;
    }
    el("consent").hidden = false;
    el("auto").setAttribute("aria-expanded", "true");
    if (decidePending) thread.scrollTop = thread.scrollHeight;
    el("manual").focus();
  };
  el("manual").onclick = () => {
    setAuto(false);
    el("auto").focus();
  };
  el("allow").onclick = () => {
    setAuto(true);
    if (autoApprove) decidePending?.("approve");
    el("auto").focus();
  };
  window.addEventListener("pagehide", () => setAuto(false));
  const chatWindow = window.tessWindow({ panel, el, read, write });
  const design = window.tessDesign({ el, source, direct, send, busy: () => busy });
  function updateSource() {
    design.refresh();
    const label = direct() ? keyState()?.models?.[selectedModel()] : source();
    el("approval").hidden = !toolsOn();
    el("source").textContent = needsSetup()
      ? "Provider setup"
      : (label || source()) + (toolsOn() ? " · MCP" : " · Canvas drafts");
    el("return").hidden = needsSetup();
    el("config-examples").hidden = !needsSetup();
    if (toolsOn()) {
      input.placeholder = "Ask Tess to build something…";
      el("disclosure").textContent =
        "Tool results go to " +
        source() +
        (autoApprove ? ". All actions auto-approved for this chat." : ". Changes need approval.");
      el("greeting").textContent = "Hi, I’m Tess. What should we work on?";
      return;
    }
    input.placeholder = "Describe a dashboard…";
    el("greeting").textContent = "Hi, I’m Tess. What would you like on your dashboard?";
    el("disclosure").textContent =
      source() +
      " receives recent chat and layout details." +
      (local() ? "" : " Charges may apply.");
  }
  let toolPrompt = "",
    toolAnswers = [];
  function clear() {
    design.reset();
    toolAnswers = [];
    toolPrompt = "";
    el("setup-tools").hidden = true;
    setAuto(false);
    react("neutral");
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
    if (provider === "openai" && options && !Object.hasOwn(options.models, model))
      model = options.model;
    if (provider === "anthropic" && !claudeModel && options?.anthropic?.saved)
      claudeModel = options.anthropic.model;
    if (
      local() &&
      options?.local_model?.saved &&
      !Object.hasOwn(options.local_model.models, localModel)
    )
      localModel = Object.keys(options?.local_model?.models || {})[0] || "";
    if (!toolsOn() && autoApprove) setAuto(false);
    else updateSource();
    const suggestions = panel.querySelectorAll("[data-prompt]");
    const prompts = toolsOn()
      ? ["List my displays", "Show my canvas dashboards"]
      : ["Weather, clock and agenda", "Show my week and tasks"];
    prompts.forEach((prompt, index) => {
      suggestions[index].lastChild.textContent = prompt;
    });
    for (const box of settings) {
      const get = (k) => box.querySelector("[data-" + k + "]");
      get("provider").value = mode();
      get("privacy").textContent = !provider
        ? "Choose a local model, OpenAI, Anthropic or a Home Assistant AI Task."
        : local()
          ? "Your server receives messages, images and dashboard details. Use a trusted server and choose a model that runs locally. Switching providers clears this chat."
          : source() +
            " receives your messages, " +
            (direct() ? "attached images, " : "") +
            "recent replies, widget names, display size and draft. Charges may apply. Switching providers clears this chat.";
      get("api").hidden = !direct();
      get("ha").hidden = mode() !== "ha";
      const openai = provider === "openai";
      get("openai").hidden = !openai;
      if (openai && options) {
        const select = get("openai-model");
        if (!select.options.length) {
          for (const [id, label] of Object.entries(options.models))
            select.add(new Option(label, id));
        }
        select.value = model;
        get("astra-cost").hidden = model !== "gpt-6.3-astra";
      }
      get("claude").hidden = provider !== "anthropic" || !options?.anthropic?.saved;
      if (!get("claude").hidden) {
        const state = options.anthropic;
        const picker = get("claude-model");
        const models = Object.entries(state.models);
        picker.replaceChildren(new Option("Choose a Claude model", ""));
        picker.options[0].disabled = true;
        for (const [id, label] of models) picker.add(new Option(label, id));
        picker.value = selectedClaude();
        picker.disabled = !models.length;
        get("claude-help").textContent =
          state.error ||
          "Models available to your Anthropic key. Costs vary by model and tool usage.";
      }
      get("local").hidden = !local();
      if (local()) {
        const state = options?.local_model;
        get("local-form").hidden = !!state?.saved;
        get("local-saved").hidden = !state?.saved;
        get("local-host").textContent = state?.url || "";
        const picker = get("local-model");
        picker.replaceChildren(...Object.keys(state?.models || {}).map((id) => new Option(id, id)));
        picker.value = localModel;
        for (const field of ["key-form", "key-status", "test-chat", "remove-key", "separate-key"])
          get(field).hidden = true;
      }
      if (direct() && !local()) {
        const state = keyState();
        get("key-status").hidden = false;
        const form = get("key-form");
        form.elements.provider.value = provider;
        form.querySelector("button").textContent = openai
          ? "Test chat and save"
          : "Verify and save";
        get("test-chat").hidden = !openai || !(state?.saved || state?.shared);
        get("key-label").textContent = source() + " API key";
        form.elements.key.placeholder = provider === "anthropic" ? "sk-ant-…" : "sk-…";
        get("key-status").textContent = state?.saved
          ? "Using the saved " + source() + " chat key."
          : state?.shared
            ? "Using the server’s existing OpenAI key."
            : provider === "anthropic"
              ? "Verify your key to load available Claude models, including Fable where available. Other admins on this server can use the saved key."
              : "Other admins on this server can use the saved chat key.";
        get("remove-key").hidden = !state?.saved;
        const separate = get("separate-key");
        separate.hidden = !state?.shared || !!state?.saved;
        if (separate.hidden) separate.setAttribute("aria-expanded", "false");
        form.hidden =
          !!state?.saved || (!separate.hidden && separate.getAttribute("aria-expanded") !== "true");
      }
      if (direct()) {
        const state = keyState();
        const mcp = options?.mcp;
        get("tool-settings").hidden = !mcp || !(state?.saved || state?.shared);
        if (mcp) {
          const picker = get("tool-token");
          picker.replaceChildren(new Option("Off · Canvas drafts", ""));
          for (const [id, name] of Object.entries(mcp.tokens || {}))
            picker.add(new Option("Use " + name, id));
          picker.add(new Option("Create a token for Tess", "new"));
          picker.value = toolsOn() ? mcp.active : "";
          picker.disabled = !mcp.enabled;
          get("tool-help").textContent = mcp.enabled
            ? local()
              ? "Tool results and live data go to this server. Changes need approval unless you turn on auto-approve. Switching access clears the chat."
              : "Use a token to let " +
                source() +
                " build Canvas dashboards and LVGL control panels. It can read displays, dashboards, live data and previews. Changes need review unless you enable auto-approve in chat. Tool calls may increase API costs. Switching access clears this chat."
            : "Enable MCP in Settings → System to use tools.";
        }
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
  let settingsRevision = 0;
  async function load(box) {
    const revision = ++settingsRevision;
    const status = box.querySelector("[data-settings-status]");
    status.textContent = "";
    reflect();
    try {
      if (direct()) {
        const fresh = await request("options");
        if (revision !== settingsRevision) return;
        if (
          local() &&
          options &&
          fresh.local_model?.connection_id !== options.local_model?.connection_id
        )
          clear();
        options = fresh;
      }
      if (mode() === "ha") tasks = (await request("tasks")).tasks;
      reflect();
    } catch (e) {
      status.textContent = e.message;
    }
  }
  for (const box of settings) {
    const get = (k) => box.querySelector("[data-" + k + "]");
    get("tess-cat-toggle").onclick = () => {
      const on = !document.documentElement.hasAttribute("data-tess-cat");
      catLook(on);
      write("cat-look", on ? "1" : "0");
      if (motion.matches) express(box.querySelector(".companion-agent"), on ? "happy" : "wink");
    };
    get("provider").onchange = (e) => {
      selectProvider(e.target.value);
      settings.forEach((item) => {
        item.querySelector("[data-key-form]").reset();
        item.querySelector("[data-local-form]").reset();
        item.querySelector("[data-settings-status]").textContent = "";
      });
      load(box);
    };
    get("local-preset").onchange = (event) => {
      const port = event.target.value;
      get("local-key").value = "";
      get("local-url").value = port ? "http://127.0.0.1:" + port : "";
      get("local-url").focus();
    };
    async function updateLocal(action) {
      const status = get("settings-status");
      const disconnect = action === "disconnect";
      const test = action === "test";
      const payload =
        action === "connect"
          ? { url: get("local-url").value.trim(), key: get("local-key").value.trim() }
          : { [action]: true, ...connection(), ...(test ? { model: localModel } : {}) };
      settingsRevision++;
      for (const item of settings) item.inert = true;
      status.textContent = test
        ? "Testing local chat…"
        : disconnect
          ? "Disconnecting…"
          : "Checking available models…";
      try {
        const fresh = await request("options", { provider, ...payload });
        if (test) {
          status.textContent = "Tess received a structured reply from " + localModel + ".";
          return;
        }
        if (action !== "refresh" || !Object.hasOwn(fresh.local_model.models, localModel)) clear();
        options = fresh;
        if (disconnect) get("local-form").reset();
        reflect();
        status.textContent = disconnect
          ? "Local server disconnected."
          : action === "refresh"
            ? "Model list refreshed."
            : "Connected. Choose a local chat model.";
      } catch (error) {
        status.textContent = error.message;
      } finally {
        get("local-key").value = "";
        for (const item of settings) item.inert = false;
      }
    }
    get("local-form").onsubmit = (e) => {
      e.preventDefault();
      updateLocal("connect");
    };
    get("local-test").onclick = () => updateLocal("test");
    get("local-refresh").onclick = () => updateLocal("refresh");
    get("local-remove").onclick = () => updateLocal("disconnect");
    get("local-model").onchange = (event) => {
      localModel = event.target.value;
      write("local-model", localModel);
      for (const item of settings) item.querySelector("[data-settings-status]").textContent = "";
      clear();
      reflect();
    };
    get("separate-key").onclick = (event) => {
      const button = event.currentTarget;
      const expanded = button.getAttribute("aria-expanded") !== "true";
      button.setAttribute("aria-expanded", String(expanded));
      const form = get("key-form");
      form.hidden = !expanded;
      if (expanded) form.elements.key.focus();
      else form.reset();
    };
    get("tool-token").onchange = async (event) => {
      const status = get("settings-status");
      const token_id = event.target.value;
      setAuto(false);
      for (const item of settings) item.inert = true;
      try {
        settingsRevision++;
        const access = await request("access", { provider, token_id, ...connection() });
        options.mcp = access;
        // Only carry the unsent request back to this same provider. Changing
        // provider clears it. Enabling tools never submits a request.
        const retry = toolsOn() && !panel.hidden && panel.contains(box) ? toolPrompt : "";
        const refs = design.images(),
          answers = toolAnswers;
        clear();
        if (retry) {
          design.reset(refs);
          toolPrompt = retry;
          toolAnswers = answers;
          input.value = retry;
          configure(false);
        }
        status.textContent = toolsOn() ? "MCP tools enabled for this session." : "MCP tools off.";
      } catch (error) {
        status.textContent = error.message;
      } finally {
        reflect();
        for (const item of settings) item.inert = false;
      }
    };
    get("openai-model").onchange = get("claude-model").onchange = (event) => {
      setAuto(false);
      if (provider === "anthropic") claudeModel = event.target.value;
      else model = event.target.value;
      write(provider + "-model", event.target.value);
      for (const item of settings) item.querySelector("[data-settings-status]").textContent = "";
      reflect();
    };
    get("task").onchange = (e) => {
      selectProvider(e.target.value || "ha");
      reflect();
    };
    async function updateKey(key) {
      const status = get("settings-status");
      const test = provider === "openai" && key !== "";
      status.textContent = test ? "Testing OpenAI chat…" : key ? "Verifying key…" : "Removing key…";
      for (const item of settings) item.inert = true;
      try {
        settingsRevision++;
        options = await request("options", { key, provider, ...(test ? { test, model } : {}) });
        if (key !== undefined) setAuto(false);
        status.textContent = test
          ? "Tess received a reply from " + options.models[model] + "." + (key ? " Key saved." : "")
          : key
            ? "Key verified and saved."
            : "Chat key removed.";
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
      if (key) updateKey(key);
    };
    get("test-chat").onclick = () => updateKey();
    get("remove-key").onclick = () => updateKey("");
    if (!panel.contains(box)) load(box);
  }
  document
    .querySelector("[data-chat-toggle]")
    ?.addEventListener("submit", () => write("provider", ""));
  if (direct() && settings.every((box) => panel.contains(box)))
    load(panel.querySelector("[data-ada-settings]"));
  // In the Paper shell, give Tess a place in the header instead of
  // floating over card actions. Canvas and setup have their own layouts.
  const mobile = matchMedia("(max-width: 900px)");
  const surface = el("surface");
  const topbar =
    document.querySelector(".tabbar") &&
    !document.querySelector("main.first-run") &&
    document.querySelector("body > .topbar");
  if (topbar) {
    const placeLauncher = () => {
      const target = mobile.matches && !surface.open ? topbar : root;
      if (launcher.parentElement === target) return;
      if (target === topbar) topbar.append(launcher);
      else root.prepend(launcher);
    };
    placeLauncher();
    mobile.addEventListener("change", placeLauncher);
    new MutationObserver(placeLauncher).observe(surface, { attributeFilter: ["open"] });
  }

  // A software keyboard can shrink and pan the visual viewport while
  // leaving the layout viewport (and 100dvh) unchanged.
  const viewport = window.visualViewport;
  function sizeChat() {
    if (!viewport || panel.hidden || !mobile.matches || viewport.scale !== 1) {
      panel.style.removeProperty("--chat-height");
      panel.style.removeProperty("--chat-bottom");
      return;
    }
    const bottom = Math.max(0, window.innerHeight - viewport.height - viewport.offsetTop);
    panel.style.setProperty("--chat-height", viewport.height + "px");
    panel.style.setProperty("--chat-bottom", bottom + "px");
  }
  viewport?.addEventListener("resize", sizeChat);
  viewport?.addEventListener("scroll", sizeChat);
  mobile.addEventListener("change", sizeChat);
  catLook(read("cat-look") === "1");
  animateAgent();
  updateSource();
  function configure(open) {
    el("gallery").hidden = true;
    galleryRevision++;
    open = open || needsSetup();
    el("config-panel").hidden = !open;
    el("conversation").hidden = open;
    el("config").setAttribute("aria-expanded", String(open));
    if (open) {
      const box = panel.querySelector("[data-ada-settings]");
      load(box);
      box.querySelector(needsSetup() ? "[data-provider]" : "[data-tess-cat-toggle]").focus();
    } else {
      panel.querySelector("[data-key-form]").reset();
      if (mobile.matches) el("close").focus({ preventScroll: true });
      else input.focus();
    }
  }
  let opener;
  function show(button) {
    if (chatWindow.focus()) return;
    opener = button;
    launcher.hidden = true;
    rest();
    launcher.setAttribute("aria-expanded", "true");
    panel.hidden = false;
    if (!busy) react(input.value ? "curious" : "attentive");
    sizeChat();
    if (!el("gallery").hidden) return;
    configure(needsSetup());
    fit();
  }
  function close() {
    chatWindow.dock();
    setAuto(false);
    panel.hidden = true;
    clearTimeout(settleTimer);
    sizeChat();
    launcher.hidden = false;
    napLater();
    launcher.setAttribute("aria-expanded", "false");
    panel.querySelector("[data-key-form]").reset();
    (el("surface").open ? launcher : opener || launcher).focus({ preventScroll: true });
  }
  launcher.onclick = () => show(launcher);
  document.querySelectorAll("[data-ada-open]").forEach((b) => (b.onclick = () => show(b)));
  el("close").onclick = close;
  panel.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      e.preventDefault();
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
  el("setup-tools").onclick = () => {
    configure(true);
    const box = el("config-panel");
    const picker = box.querySelector("[data-tool-token]");
    if (direct() && !needsSetup() && options?.mcp) {
      picker.closest("[data-tool-settings]").scrollIntoView({ block: "nearest" });
      if (!picker.disabled) picker.focus({ preventScroll: true });
    } else box.querySelector("[data-provider]").focus();
  };
  let variant = 0,
    galleryRevision = 0;
  const picker = el("example"),
    art = el("art"),
    variants = Array.from(el("variants").children);
  function fitArt() {
    const frame = art.firstElementChild;
    if (el("gallery").hidden || !frame.width) return;
    const scale = Math.min(art.clientWidth / frame.width, art.clientHeight / frame.height);
    frame.style.transform = "translate(-50%,-50%) scale(" + scale + ")";
  }
  new ResizeObserver(fitArt).observe(art);
  async function example(index) {
    variant = index;
    const revision = ++galleryRevision;
    const option = picker.selectedOptions[0];
    variants.forEach((button, i) => {
      button.textContent = i ? option.dataset.second : option.dataset.first;
      button.setAttribute("aria-pressed", String(i === index));
    });
    const frame = art.firstElementChild;
    const status = el("gallery-status");
    el("copy").disabled = true;
    status.textContent = "Loading preview…";
    try {
      const data = await request("preview", { starter: picker.value + variant });
      if (galleryRevision !== revision) return;
      el("dimensions").textContent = data.width + " × " + data.height;
      art.style.aspectRatio = data.width + "/" + data.height;
      frame.width = data.width;
      frame.height = data.height;
      frame.srcdoc = data.html;
      fitArt();
      status.textContent = "";
      el("copy").disabled = false;
    } catch (error) {
      if (galleryRevision !== revision) return;
      frame.removeAttribute("srcdoc");
      status.textContent = error.message;
    }
  }
  el("examples").onclick = el("config-examples").onclick = () => {
    el("conversation").hidden = el("config-panel").hidden = true;
    el("config").setAttribute("aria-expanded", "false");
    el("gallery").hidden = false;
    picker.focus();
    example(variant);
  };
  picker.onchange = () => example(0);
  variants.forEach((button, index) => (button.onclick = () => example(index)));
  el("gallery-back").onclick = () => configure(false);
  el("copy").onclick = async () => {
    if (busy) return;
    const controls = [picker, ...variants, el("copy"), el("gallery-back")];
    controls.forEach((b) => (b.disabled = true));
    pending(true);
    const title = picker.selectedOptions[0].textContent;
    el("gallery-status").textContent = "Creating a copy…";
    try {
      const saved = await request("create", { starter: picker.value + variant });
      configure(false);
      el("intro").hidden = true;
      const link = document.createElement("a");
      link.dataset.editor = "";
      link.href = saved.url;
      link.textContent = "Open " + title + " in Canvas";
      log.append(link);
      pending(false, title + " saved with sample readings. No displays changed.", "proud");
      if (needsSetup()) {
        el("config-panel").hidden = true;
        el("conversation").hidden = false;
        el("config").setAttribute("aria-expanded", "false");
      }
      if (!toolsOn()) el("setup-tools").hidden = false;
      thread.scrollTop = thread.scrollHeight;
      root.dispatchEvent(new Event("tess:request"));
      root.dispatchEvent(new CustomEvent("tess:editor", { detail: saved.url }));
    } catch (error) {
      el("gallery-status").textContent = error.message;
      pending(false, "", "sad");
    } finally {
      controls.forEach((b) => (b.disabled = false));
    }
  };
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
    if (/🤨$/u.test(text)) mood = "suspicious";
    if (/😒$/u.test(text)) mood = "unimpressed";
    if (/😱$/u.test(text)) mood = "scared";
    if (/[😠😡]$/u.test(text)) mood = "angry";
    react(mood);
  });
  function pending(value, status = "", mood = "thinking") {
    busy = value;
    react(mood);
    root.toggleAttribute("data-working", busy);
    design.refresh();
    for (const item of [el("config"), el("new"), el("save")]) item.disabled = value;
    for (const box of settings) box.inert = value;
    el("status").textContent = status;
    thread.scrollTop = thread.scrollHeight;
  }
  function line(role, text) {
    const p = role === "assistant" ? window.tessReply(text) : document.createElement("p");
    p.className = "ada-" + role;
    if (role !== "assistant") p.textContent = text;
    log.append(p);
    while (log.children.length > 32) log.firstChild.remove();
  }
  const readable = (name) =>
    name.replaceAll("_", " ").replace(/^./, (first) => first.toUpperCase());
  function review(step) {
    const consequences = {
      create_canvas_page: "Create a new canvas dashboard on this server.",
      push_to_device: "Send this dashboard to the listed displays now.",
      bind_devices: "Replace the dashboard’s display assignments.",
      delete_canvas_page: "Delete this dashboard. This can also affect its lineups.",
      set_canvas: "Replace the canvas contents with the document below.",
      set_canvas_background: "Generate a new background. Image generation charges may apply.",
      add_font: "Download and store this font on the server.",
      set_native_scene: "Save the scene and update the connected display.",
      patch_native_scene: "Save these changes and update the connected display.",
      say: "Post this message to the shared Agent activity log.",
    };
    el("operation").textContent = readable(step.tool);
    el("impact").textContent =
      consequences[step.tool] || "Review the proposed action and its target.";
    el("args").textContent = JSON.stringify(step.arguments, null, 2);
    el("args").scrollTop = 0;
    el("review").hidden = false;
    el("stop").hidden = true;
    pending(true, "Tess needs your approval.", "curious");
    el("deny").focus({ preventScroll: true });
    return new Promise((resolve) => {
      const decide = (action) => {
        decidePending = null;
        if (!el("consent").hidden) setAuto(false);
        el("review").hidden = true;
        el("approve").onclick = el("deny").onclick = null;
        resolve(action);
      };
      decidePending = decide;
      el("approve").onclick = () => decide("approve");
      el("deny").onclick = () => decide("cancel");
    });
  }

  async function runTools(step) {
    let stopped = false;
    let automatic = false;
    el("stop").onclick = () => {
      stopped = true;
      setAuto(false);
      el("stop").hidden = true;
    };
    try {
      while (step.ticket) {
        let action = "next";
        if (step.completed) {
          line(
            "step",
            readable(step.completed) +
              (automatic ? " · auto-approved" : "") +
              (step.failed ? " · reported an issue" : " · done")
          );
          if (step.editor) {
            if (
              !Array.from(log.querySelectorAll("[data-editor]")).some(
                (a) => a.getAttribute("href") === step.editor
              )
            ) {
              const link = document.createElement("a");
              link.href = step.editor;
              link.dataset.editor = "";
              link.textContent = "Open in Canvas";
              log.append(link);
            }
            root.dispatchEvent(new CustomEvent("tess:editor", { detail: step.editor }));
          }
          if (step.preview) {
            const preview = new Image();
            preview.alt = "Tesserae render preview";
            preview.src = step.preview;
            preview.onload = () => {
              if (busy && preview === log.lastElementChild) thread.scrollTop = thread.scrollHeight;
            };
            log.append(preview);
          }
        } else if (step.tool && !stopped) {
          if (step.review) {
            action = autoApprove ? "approve" : await review(step);
            automatic = autoApprove && action === "approve";
          } else {
            automatic = false;
            action = "read";
          }
        }
        if (stopped) action = "cancel";
        el("stop").hidden = action === "cancel";
        pending(
          true,
          action === "cancel"
            ? "Stopping…"
            : step.tool
              ? readable(step.tool) + "…"
              : "Tess is thinking…"
        );
        step = await request("step", { ticket: step.ticket, action });
      }
      return step;
    } finally {
      el("stop").hidden = true;
      el("stop").onclick = null;
    }
  }
  async function send(prompt, { guide, answers } = {}) {
    if (busy || design.loading() || !el("brief").hidden) return;
    const images = design.images();
    if (!prompt && images.length) prompt = "Design a dashboard inspired by these references.";
    if (!prompt) return;
    const responding = answers !== undefined;
    answers ??= prompt === toolPrompt ? toolAnswers : [];
    // Start broad design requests with a short brief. Precise requests and
    // follow-ups can still go straight to the editor.
    guide ??=
      !responding &&
      !answers.length &&
      (/\bask me (?:a few |some )?questions\b/i.test(prompt) ||
        (!history.length &&
          ((images.length > 0 &&
            !/\b(?:skip questions|no questions|build directly)\b/i.test(prompt)) ||
            /^(?:please )?(?:help me |can you )?(?:build|design|create|make)(?: me)? (?:a |an )?(?:new |beautiful )?(?:dashboard|control panel)[.!?]*$/i.test(
              prompt
            ))));
    if (!el("consent").hidden) setAuto(false);
    if (needsSetup()) {
      configure(true);
      return;
    }
    root.dispatchEvent(new Event("tess:request"));
    const params = { prompt, provider, history, draft: spec?.draft, tools: toolsOn() };
    if (guide) params.guide = true;
    else if (
      responding ||
      answers.length ||
      /\b(?:skip questions|no questions|build directly)\b/i.test(prompt)
    )
      params.answers = answers;
    if (images.length) params.images = images.map((src) => src.split(",")[1]);
    if (params.tools) {
      const frame = el("canvas");
      const editor = frame ? frame.contentDocument : document;
      const id = editor?.querySelector(".ed[data-canvas-id]")?.dataset.canvasId;
      if (id) params.canvas_id = id;
    }
    if (direct()) params.model = selectedModel();
    if (local()) Object.assign(params, connection());
    input.value = "";
    el("intro").hidden = true;
    const previousRequest = toolPrompt;
    toolPrompt = "";
    el("setup-tools").hidden = true;
    const summary = answers.map((a) => a.question + " " + a.answer).join("\n");
    if (responding) {
      line("user", summary ? "" : "Choose the details for me.");
      for (const item of answers) {
        const q = document.createElement("small");
        q.textContent = item.question;
        log.lastElementChild.append(q, item.answer);
      }
    } else {
      line("user", prompt);
      const strip = document.createElement("span");
      if (images.length) log.lastElementChild.append(strip);
      for (const src of images) {
        const thumb = new Image();
        thumb.alt = "Design reference";
        thumb.src = src;
        strip.append(thumb);
      }
    }
    pending(true, guide ? "Picking design questions…" : "Tess is thinking…");
    let status = "";
    let outcome = "happy";
    try {
      const data = await runTools(await request("chat", params));
      if (data.questions) {
        outcome = "curious";
        design.ask(prompt, data.questions);
        return;
      }
      if (!data.setup_tools) {
        toolAnswers = [];
        design.reset();
      }
      if (data.cancelled) {
        outcome = "neutral";
        status = data.message;
        return;
      }
      if (data.spec) {
        const preview = await request("preview", data.spec);
        spec = data.spec;
        el("stage").firstElementChild.srcdoc = preview.html;
        draft.hidden = false;
        el("save").hidden = false;
        el("edit").hidden = true;
        fit();
      }
      if (data.setup_tools) {
        toolAnswers = answers;
        // Keep a follow-up like “build this with HTML” attached to the
        // request it clarifies. The user can edit the text before sending.
        const combined = previousRequest + "\n" + prompt;
        toolPrompt =
          previousRequest &&
          /\b(this|it|that)\b/i.test(prompt) &&
          combined.length <= input.maxLength
            ? combined
            : prompt;
        el("setup-tools").hidden = false;
        draft.hidden = true;
      } else if (data.pairing_help) {
        status = "USB setup guide";
      } else
        history = [
          ...history,
          { role: "user", text: [prompt, summary].filter(Boolean).join("\n") },
          { role: "assistant", text: data.message },
        ].slice(-8);
      line("assistant", data.message);
    } catch (error) {
      outcome = "sad";
      status = error.message;
      if (params.tools) setAuto(false);
      if ((!params.tools || guide) && !input.value) {
        input.value = prompt;
        toolPrompt = prompt;
        toolAnswers = answers;
      }
    } finally {
      pending(false, status, outcome);
      if (!el("brief").hidden) design.reveal();
      // Long answers should start at their heading, not the last line of a diagram.
      const answer = log.lastElementChild;
      if (
        answer?.classList.contains("ada-assistant") &&
        answer.offsetHeight > thread.clientHeight &&
        draft.hidden
      ) {
        thread.scrollTop +=
          answer.getBoundingClientRect().top - thread.getBoundingClientRect().top - 14;
      }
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
    .querySelectorAll("[data-prompt]")
    .forEach((b) => (b.onclick = () => send(b.textContent.trim())));
  el("save").onclick = async () => {
    if (!spec || busy) return;
    pending(true, "Saving…");
    try {
      const saved = await request("create", spec);
      el("save").hidden = true;
      el("edit").href = saved.url;
      el("edit").hidden = false;
      pending(false, "Canvas saved. No displays changed.", "proud");
      root.dispatchEvent(new Event("tess:request"));
      root.dispatchEvent(new CustomEvent("tess:editor", { detail: saved.url }));
    } catch (e) {
      pending(false, e.message, "sad");
    }
  };
})();
