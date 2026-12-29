(() => {
  const root = document.querySelector("[data-usb-setup]");
  const el = (id) => document.getElementById("usb-" + id);
  const steps = Array.from(el("steps")?.children || []);
  const flasher = new URL("https://tesserae.ink/flash/#tesserae-usb");
  const message = (text) => {
    el("message").textContent = text;
  };
  const guest = root.hasAttribute("data-continue");
  // Web Serial is hidden on LAN HTTP even when available on the HTTPS flasher.
  const supported = window.isSecureContext
    ? "serial" in navigator
    : /(?:Chrome|Chromium|Edg)\//.test(navigator.userAgent) &&
      !/Android|Mobile|iPhone|iPad/.test(navigator.userAgent);
  let active;
  let key, claimed;
  function showStart() {
    el("open").hidden = !supported;
    el("copy").hidden = el("switch").hidden = supported;
    el("steps").hidden = !supported;
    el("options").hidden = el("other").hidden = false;
    el("copy").querySelector("span").textContent = "Copy setup link";
  }
  function clearLink() {
    el("link").value = "";
    el("link").hidden = el("copy").hidden = el("switch").hidden = true;
    el("steps").hidden = false;
  }
  if (guest) {
    const [token, theme] = location.hash.slice(1).split(".");
    history.replaceState(null, "", location.pathname);
    if (theme === "dark") document.documentElement.dataset.theme = "dark";
    key = token;
    if (!/^[\w-]{43}$/.test(key)) message("Copy a new setup link from Tesserae.");
    else if (!supported) message("Paste the original link into desktop Chrome or Edge to use USB.");
    else el("open").hidden = false;
  } else {
    showStart();
    if (!supported) {
      const browser = /Version\/.*Safari\//.test(navigator.userAgent) ? "Safari" : "This browser";
      message(
        browser +
          " can’t connect to USB. Paste a one-time link into desktop Chrome or Edge. Keep this tab open to watch your display connect."
      );
    }
    const address = () => {
      el("address").textContent = el("server").value ? " " + el("server").value : "";
    };
    address();
    el("server").addEventListener("input", address);
    el("copy").addEventListener("click", copyLink);
  }
  function progress(index) {
    steps.forEach((step, i) => {
      step.hidden = i === 3 && !el("welcome").checked;
      step.classList.toggle("done", i < index);
      step.firstElementChild.textContent = i < index ? "✓" : String(i + 1);
      if (i === index) step.setAttribute("aria-current", "step");
      else step.removeAttribute("aria-current");
    });
  }
  el("welcome")?.addEventListener("change", () => progress(0));
  progress(0);
  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
      redirect: "error",
      signal: AbortSignal.timeout(12000),
    });
    const data = await response.json();
    if (!response.ok) {
      const error = new Error(data.error || "Could not contact Tesserae.");
      error.status = response.status;
      throw error;
    }
    return data;
  }
  function revoke(ticket) {
    if (ticket) void post(root.dataset.status, { ticket, cancel: true }).catch(() => {});
  }
  function stop(text, completed = false) {
    const session = active;
    active = null;
    clearInterval(session.watch);
    clearTimeout(session.poll);
    // Never close a flasher window from here. It may still be writing firmware.
    if (!completed) session.port?.postMessage({ type: "tesserae:usb:cancel" });
    session.port?.close();
    if (guest) {
      el("open").hidden = completed || session.issued || (!key && !claimed);
      return message(text);
    }
    clearLink();
    if (!completed) {
      showStart();
      revoke(session.ticket);
      el("board").textContent = "USB data cable required";
      el("model").textContent = "ESP32 display";
      progress(0);
    }
    el("cancel").hidden = true;

    message(text);
  }
  async function check(session) {
    if (session !== active) return;
    const ticket = session.ticket;
    try {
      const status = await post(root.dataset.status, { ticket });
      if (session !== active || session.ticket !== ticket || session.busy) return;
      if (session.handoff && status.frame !== "link") {
        clearLink();
        if (status.frame === "claimed") {
          message(
            "Link opened. Finish USB setup in Chrome or Edge. This tab will update automatically."
          );
        } else if (status.mac) {
          el("model").textContent = status.name;
          el("board").textContent = status.mac;
          session.issued ??= Date.now();
        }
      }
      if (status.frame === "conflict")
        return stop("Already registered. Open Displays to manage this board.");
      if (!status.registered && status.frame === "failed")
        return stop("Registration failed. Reconnect the board and try again.");
      if (status.registered) {
        el("cancel").hidden = true;
        if (status.connected && ["sent", "off", "failed"].includes(status.frame)) {
          progress(status.frame === "failed" ? 3 : 4);
          el("title").textContent = "Display connected";
          el("done").hidden = false;
          if (el("display")) {
            el("display").href = status.display;
            el("display").hidden = false;
          }
          if (status.preview && status.frame === "sent") {
            const result = el("result");
            result.onload = () => {
              root.querySelector(".usb-preview svg").style.display = "none";
              result.hidden = false;
            };
            result.src = status.preview;
          }
          if (status.dashboard && el("edit")) {
            el("edit").href = status.dashboard;
            el("edit").hidden = false;
          }
          return stop(
            {
              sent: root.hasAttribute("data-wizard")
                ? "Your first dashboard is ready. Continue to the Assistant step."
                : "Your first dashboard is ready. Edit it here or send another from Displays.",
              off: "Your display is paired and ready for its first dashboard.",
              failed:
                "Your display is paired. The dashboard could not be sent. You can send a dashboard from Displays.",
            }[status.frame],
            true
          );
        }
        progress(status.connected ? 3 : 2);
        message(
          status.connected
            ? "Preparing the welcome dashboard…"
            : "Registered. Waiting for the display to check in…"
        );
      } else if (session.issued && (session.handoff || session.saved || session.popup.closed)) {
        progress(2);
        message(
          Date.now() - session.issued > 60000
            ? "Still waiting. Check the Wi-Fi password and server address if the display doesn’t appear. You can retry without flashing again."
            : "Waiting for your display to join Wi-Fi and pair…"
        );
      }
    } catch (error) {
      if (session !== active || session.ticket !== ticket || session.busy) return;
      if (error.status === 410) return stop(error.message);
      message("Trying to reach Tesserae again. Check this window’s connection.");
    }
    session.poll = setTimeout(() => check(session), 1500);
  }
  async function pair(session, data) {
    const board = session.board;
    if (session.busy) return;
    if (guest && session.issued) {
      session.port.postMessage({
        type: "tesserae:usb:code",
        error: "Create a new link in Tesserae to try again.",
      });
      return;
    }
    if (
      !board ||
      board.paired !== false ||
      data.paired !== false ||
      data.kind !== board.kind ||
      data.mac !== board.mac
    ) {
      session.port.postMessage({
        type: "tesserae:usb:code",
        error: "Use an unpaired board. Reconnect over USB to try again.",
      });
      return;
    }
    session.busy = true;
    clearTimeout(session.poll);
    revoke(session.ticket);
    session.ticket = null;
    try {
      const reply = await post(root.dataset.pair, {
        kind: board.kind,
        mac: board.mac,
        ...(guest ? { action: "pair", key: claimed.grant } : { welcome: el("welcome").checked }),
      });
      if (session !== active || board !== session.board) {
        revoke(reply.ticket);
        return;
      }
      session.ticket = reply.ticket;
      session.issued = Date.now();
      el("model").textContent = reply.name;
      session.port.postMessage({ type: "tesserae:usb:code", code: reply.code });
      if (!guest) void check(session);
    } catch (error) {
      if (session !== active) return;
      const text = error.status
        ? error.message
        : "Could not contact Tesserae. Check your connection and try again.";
      message(text);
      session.port.postMessage({ type: "tesserae:usb:code", error: text });
    } finally {
      session.busy = false;
    }
  }
  window.addEventListener("message", async (event) => {
    const session = active;
    if (
      !session ||
      session.port ||
      session.claiming ||
      event.origin !== flasher.origin ||
      event.source !== session.popup ||
      event.data?.type !== "tesserae:usb:ready"
    )
      return;
    if (guest) {
      session.claiming = true;
      try {
        claimed ??= await post(root.dataset.pair, { action: "claim", key });
        key = null;
        if (session !== active) return;
        session.server = claimed.server;
      } catch (error) {
        if (session !== active) return;
        if (error.status === 410) key = null;
        return stop(error.status ? error.message : "Couldn’t reach Tesserae. Try again.");
      }
    }
    const channel = new MessageChannel();
    session.port = channel.port1;
    session.port.onmessage = ({ data }) => {
      if (session !== active) return;
      switch (data?.type) {
        case "tesserae:usb:linked":
          message(
            "Choose your display in the flasher. Keep this window open until the display connects."
          );
          break;
        case "tesserae:usb:board":
          if (session.issued) return stop("The board changed. Open the flasher again.");
          session.board = data;
          el("model").textContent = String(data.kind).replaceAll("_", " ");
          el("board").textContent = data.mac;
          progress(1);
          message(
            data.paired
              ? "This display is already paired. Manage it from Displays."
              : "Enter your Wi-Fi details in the flasher."
          );
          break;
        case "tesserae:usb:pair":
          void pair(session, data);
          break;
        case "tesserae:usb:saved":
          session.saved = true;
          if (guest)
            stop(
              "Settings saved. Return to your original Tesserae tab to see the display connect.",
              true
            );
          break;
      }
    };
    session.popup.postMessage(
      { type: "tesserae:usb:start", server: session.server },
      flasher.origin,
      [channel.port2]
    );
  });
  el("cancel")?.addEventListener("click", () =>
    stop("Pairing cancelled. Let any firmware installation finish before unplugging your display.")
  );
  function serverAddress() {
    try {
      const url = new URL(el("server").value);
      if (
        !["http:", "https:"].includes(url.protocol) ||
        url.username ||
        url.password ||
        url.pathname !== "/" ||
        url.search ||
        url.hash ||
        /^(localhost|127\..*|0\.0\.0\.0|\[::1\])$/.test(url.hostname)
      )
        throw new Error();
      return url.origin;
    } catch {
      el("advanced").open = true;
      el("server").focus();
      return message(
        "Enter the local address of this server, including http or https and the port. Leave off any path."
      );
    }
  }
  const dark = () => document.documentElement.dataset.theme === "dark";
  function begin(session) {
    active = session;
    el("open").hidden = true;
    if (guest) return;
    el("options").hidden = el("other").hidden = true;
    el("cancel").hidden = false;
  }
  async function createLink(session, server) {
    const reply = await post(root.dataset.link, { server, welcome: el("welcome").checked });
    if (active !== session) {
      revoke(reply.ticket);
      throw new Error("Cancelled");
    }
    session.ticket = reply.ticket;
    const url = new URL(reply.path, location.origin);
    url.hash = reply.token + (dark() ? ".dark" : "");
    el("link").value = url.href;
    el("copy").querySelector("span").textContent = "Copy link again";
    void check(session);
    return url.href;
  }
  async function copyLink() {
    const server = serverAddress();
    if (!server) return;
    const session = active || { handoff: true };
    begin(session);
    el("copy").disabled = true;
    // Safari requires clipboard.write during the click, before the POST resolves.
    const link = session.ticket ? Promise.resolve(el("link").value) : createLink(session, server);
    let copied = false;
    try {
      if (navigator.clipboard?.write && window.ClipboardItem) {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/plain": link.then((url) => new Blob([url], { type: "text/plain" })),
          }),
        ]);
        copied = true;
      }
    } catch {
      /* LAN HTTP and denied clipboard permissions use the field below. */
    }
    try {
      await link;
      if (active !== session || !el("link").value) return;
      if (!copied) {
        el("link").hidden = false;
        el("link").select();
        try {
          copied = document.execCommand("copy");
        } catch {
          /* manual copy */
        }
        el("link").hidden = copied;
      }
      message(
        (copied ? "Link copied. Paste it" : "Copy the selected link and paste it") +
          " into desktop Chrome or Edge within 10 minutes. Keep this tab open. Anyone with the link can pair one display."
      );
    } catch (error) {
      if (active === session)
        stop(error.status ? error.message : "Couldn’t create a setup link. Try again.");
    } finally {
      el("copy").disabled = false;
    }
  }
  el("open").addEventListener("click", () => {
    const server = guest ? null : serverAddress();
    if (!guest && !server) return;
    if (dark()) flasher.searchParams.set("theme", "dark");
    else flasher.searchParams.delete("theme");
    const popup = window.open(flasher.href, "_blank");
    if (!popup) return message("Allow pop-ups for Tesserae, then try again.");
    const session = { popup, server };
    begin(session);
    message("Opening the USB flasher…");
    const started = Date.now();
    session.watch = setInterval(() => {
      if (session.ticket) return clearInterval(session.watch);
      if (popup.closed && guest && session.issued)
        return stop("Return to your original Tesserae tab to check the connection.", true);
      if (popup.closed) return stop("The flasher closed. Open it again to finish setup.");
      if (!session.port && Date.now() - started > 15000)
        message(
          "The flasher hasn’t connected. Check your internet connection or use manual pairing in Add display."
        );
    }, 750);
  });
})();
