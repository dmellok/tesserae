// The "what's new" dialog (templates/partials/_whats_new.html).
//
// Steps through the entries, and when the dialog is closed tells the server
// it has been seen, with whether to show it again after the next update.
(function () {
  "use strict";

  const dialog = document.querySelector("[data-whats-new]");
  if (!dialog) return;

  const tabs = Array.from(dialog.querySelectorAll("[data-whats-new-tab]"));
  const panels = Array.from(dialog.querySelectorAll("[data-whats-new-panel]"));
  const form = dialog.querySelector("[data-whats-new-form]");
  const next = dialog.querySelector("[data-whats-new-next]");
  const back = dialog.querySelector("[data-whats-new-back]");
  const count = dialog.querySelector("[data-whats-new-count]");
  const again = dialog.querySelector("[data-whats-new-again]");
  const last = panels.length - 1;
  const cameFrom = document.activeElement;
  let at = 0;
  let closed = false;

  // The illustration is a local example. No chat session or provider is needed.
  const demo = dialog.querySelector("template[data-tess-demo]");
  if (demo) {
    const scene = demo.content.firstElementChild;
    const toggle = scene.querySelector(".wn-motion");
    toggle.addEventListener("click", () => {
      const paused = scene.toggleAttribute("data-paused");
      toggle.setAttribute("aria-label", paused ? "Play animation" : "Pause animation");
      toggle.querySelector("i").className = paused ? "ph ph-play" : "ph ph-pause";
    });
    demo.previousElementSibling.replaceWith(scene);
    demo.remove();
  }

  function show(index) {
    at = Math.max(0, Math.min(last, index));
    tabs.forEach((tab, i) => {
      tab.classList.toggle("is-on", i === at);
      tab.setAttribute("aria-selected", i === at ? "true" : "false");
      tab.tabIndex = i === at ? 0 : -1;
    });
    // A page that is not showing keeps its room (the stage is as tall as the
    // tallest page, so the dialog never changes size) and is only put out of
    // sight; see whats-new.css.
    panels.forEach((panel, i) => {
      panel.hidden = false;
      panel.classList.toggle("is-off", i !== at);
      panel.setAttribute("aria-hidden", i !== at ? "true" : "false");
    });
    const list = dialog.querySelector(".whats-new-list");
    list.scrollLeft = tabs[at].offsetLeft - tabs[0].offsetLeft;
    dialog.querySelector(".whats-new-body").scrollTop = 0;
    if (count) count.textContent = at + 1 + " of " + panels.length;
    if (back) back.disabled = at === 0;
    if (next) next.textContent = at === last ? "Done" : "Next";
  }

  // Tell the server, then take the dialog away. ``keepalive`` lets the
  // request finish when closing is followed straight away by leaving the
  // page (an entry's own link).
  function close() {
    if (closed) return;
    closed = true;
    const body = new URLSearchParams();
    body.set("again", again && !again.checked ? "0" : "1");
    try {
      fetch(dialog.dataset.seenUrl, { method: "POST", body: body, keepalive: true }).catch(
        () => {}
      );
    } catch {
      // Nothing to do: it shows again on the next page and can be closed then.
    }
    dialog.remove();
    document.body.classList.remove("modal-open");
    // ``?whats-new=1`` asked for it; a reload should not ask again.
    const url = new URL(window.location.href);
    if (url.searchParams.has("whats-new")) {
      url.searchParams.delete("whats-new");
      window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    }
    if (cameFrom && typeof cameFrom.focus === "function") cameFrom.focus();
  }

  tabs.forEach((tab, i) => {
    tab.addEventListener("click", () => show(i));
    tab.addEventListener("keydown", (ev) => {
      if (ev.key !== "ArrowDown" && ev.key !== "ArrowUp") return;
      ev.preventDefault();
      show(at + (ev.key === "ArrowDown" ? 1 : -1));
      tabs[at].focus();
    });
  });

  if (form) {
    form.addEventListener("submit", (ev) => {
      ev.preventDefault();
      if (at < last) show(at + 1);
      else close();
    });
  }
  if (back) back.addEventListener("click", () => show(at - 1));

  dialog.addEventListener("click", (ev) => {
    if (ev.target === dialog || ev.target.closest("[data-whats-new-close]")) close();
    // An entry's own button goes somewhere: that counts as having read it.
    else if (ev.target.closest("[data-whats-new-go]")) close();
  });

  document.addEventListener("keydown", (ev) => {
    if (closed) return;
    if (ev.key === "Escape") {
      close();
      return;
    }
    if (ev.key !== "Tab") return;
    // Keep the keyboard inside the dialog while it is open.
    const stops = Array.from(
      dialog.querySelectorAll('button:not([hidden]), a[href], input:not([type="hidden"])')
    ).filter(
      (el) =>
        el.tabIndex !== -1 &&
        !el.disabled &&
        el.offsetParent !== null &&
        // Pages that are not showing keep their room but are not visible.
        window.getComputedStyle(el).visibility !== "hidden"
    );
    if (!stops.length) return;
    const first = stops[0];
    const end = stops[stops.length - 1];
    if (!dialog.contains(document.activeElement)) {
      ev.preventDefault();
      first.focus();
    } else if (ev.shiftKey && document.activeElement === first) {
      ev.preventDefault();
      end.focus();
    } else if (!ev.shiftKey && document.activeElement === end) {
      ev.preventDefault();
      first.focus();
    }
  });

  document.body.classList.add("modal-open");
  show(0);
  if (next) next.focus();
})();
