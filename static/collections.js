// The server renders a usable grid and ordinary links. View preferences are
// independent of the dashboard manager's group-by-display cookie.
(() => {
  const root = document.querySelector(".cx");
  if (!root) return;
  const toggle = root.querySelector(".cx-switch");
  if (toggle) {
    const key = "tesserae.view:" + location.pathname;
    function setLayout(value) {
      root.dataset.view = value === "list" ? "list" : "grid";
      // Keep the name in the row's click target. The thumbnail and the
      // explicit Edit / Manage actions still open the full editor.
      for (const link of root.querySelectorAll(".cx-name h2 a")) {
        // The thumbnail may open a preview while the title opens the editor.
        link.dataset.gridHref ??= link.getAttribute("href");
        if (root.dataset.view === "list") link.removeAttribute("href");
        else link.setAttribute("href", link.dataset.gridHref);
      }
      for (const btn of toggle.querySelectorAll("[data-layout]")) {
        btn.setAttribute("aria-pressed", String(btn.dataset.layout === root.dataset.view));
      }
    }
    let saved;
    try {
      saved = localStorage.getItem(key);
    } catch {
      // Storage can be blocked in an embedded browser.
    }
    setLayout(new URLSearchParams(location.search).get("layout") || saved);
    toggle.hidden = false;
    toggle.addEventListener("click", (event) => {
      const btn = event.target.closest("[data-layout]");
      if (!btn) return;
      setLayout(btn.dataset.layout);
      try {
        localStorage.setItem(key, root.dataset.view);
      } catch {
        // Keep the selection for this page.
      }
    });
  }

  const items = root.querySelector(".cx-directory, .cx-items");
  if (items && root.dataset.collection) {
    const input = root.querySelector("[data-find]");
    const tabs = root.querySelectorAll("[data-attention]");
    const empty = root.querySelector(".cx-no-results");
    function filter() {
      const words = (input?.value || "").toLocaleLowerCase().trim().split(/\s+/);
      const issues = root.querySelector('[data-attention="issues"][aria-pressed="true"]');
      let visible = 0;
      let count = 0;
      for (const row of items.querySelectorAll("[data-find-text]")) {
        const name = row.querySelector(".cx-name h2")?.textContent || "";
        const text = (name + " " + row.dataset.findText).toLocaleLowerCase();
        const issue = !!row.querySelector('[data-issue="1"]');
        if (issue) count++;
        row.hidden = (issues && !issue) || !words.every((word) => text.includes(word));
        if (!row.hidden) visible++;
      }
      const counter = root.querySelector('[data-attention="issues"] span');
      if (counter) counter.textContent = String(count);
      empty.hidden = visible > 0;
      items.hidden = !visible;
    }
    input?.addEventListener("input", filter);
    for (const button of tabs) {
      button.addEventListener("click", () => {
        for (const tab of tabs) tab.setAttribute("aria-pressed", String(tab === button));
        filter();
      });
    }
    filter();
    // Live status updates replace individual fields, leaving pending edits intact.
    if (tabs.length)
      new MutationObserver(filter).observe(items, { childList: true, subtree: true });
  }

  for (const form of root.querySelectorAll(".cx-quick")) {
    const row = form.closest(".cx-item");
    const button = row.querySelector(".cx-disclose");
    const gridButton = row.querySelector("[data-quick-toggle]");
    function expand(open) {
      button.setAttribute("aria-expanded", String(open));
      gridButton?.setAttribute("aria-expanded", String(open));
      form.hidden = !open;
    }
    expand(!form.hidden);
    gridButton?.addEventListener("click", () => expand(form.hidden));
    row.addEventListener("click", (event) => {
      if (root.dataset.view !== "list" || event.defaultPrevented) return;
      if (event.target.closest(".cx-quick, form, a[href], button:not(.cx-disclose)")) return;
      if (!button.contains(event.target) && !window.getSelection()?.isCollapsed) return;
      expand(form.hidden);
    });
    row.addEventListener("keydown", (event) => {
      if (event.key !== "Escape" || form.hidden) return;
      expand(false);
      (root.dataset.view === "list" ? button : gridButton)?.focus();
    });
    // A control panel has several independent native forms in one disclosure.
    if (!form.matches("form")) continue;
    const status = form.querySelector('[role="status"]');
    const clear = () => {
      status.textContent = "";
      status.classList.remove("cx-low");
    };
    form.addEventListener("input", clear);
    form.addEventListener("reset", clear);
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const fields = [...form.querySelectorAll("input")];
      const changed = fields.filter((field) => field.value !== field.defaultValue);
      if (!changed.length) {
        status.textContent = "No changes";
        return;
      }
      // Only send edited fields. A refresh change must never rebind a dashboard.
      const data = new FormData();
      for (const field of changed) data.set(field.name, field.value.trim());
      clear();
      status.textContent = "Saving…";
      const controls = form.querySelectorAll("button, input");
      controls.forEach((control) => (control.disabled = true));
      try {
        const response = await fetch(form.action, {
          method: "POST",
          headers: { "X-Requested-With": "fetch" },
          body: data,
        });
        const result = await response.json();
        if (!response.ok || !result.ok) {
          status.classList.add("cx-low");
          status.textContent = result.message || "Could not save changes. Try again.";
          return;
        }
        for (const field of changed) {
          field.value = field.defaultValue = data.get(field.name);
        }
        const name = result.name || data.get("name");
        if (name) {
          row.querySelector(".cx-name a").textContent = name;
          button.setAttribute("aria-label", "Quick settings for " + name);
          const display = root.dataset.collection === "displays";
          row
            .querySelector(".cx-stage")
            .setAttribute("aria-label", display ? "Open " + name + " display" : "Edit " + name);
          const manage = row.querySelector(".cx-icon");
          if (manage) {
            manage.title = "Manage " + name;
            manage.setAttribute("aria-label", manage.title);
          }
        }
        // Recompute the same interval warnings as the full dashboard manager.
        for (const el of form.querySelectorAll("[data-wake-display]")) {
          const display = JSON.parse(el.dataset.wakeDisplay);
          if (data.has("refresh_minutes")) {
            display.feeds = display.feeds.filter((feed) => feed.noun !== "updates");
            const every = Number(data.get("refresh_minutes"));
            if (every) display.feeds.push({ every, noun: "updates" });
            el.dataset.wakeDisplay = JSON.stringify(display);
          }
          if (name) el.dataset.wakePage = name;
        }
        window.TesseraeDashboardWake?.init(form);
        status.textContent = "Saved";
      } catch {
        status.classList.add("cx-low");
        status.textContent = "Could not confirm the save. Check your connection and try again.";
      } finally {
        controls.forEach((control) => (control.disabled = false));
      }
    });
  }

  // The composition server returns 202 while the first render is in flight.
  for (const img of root.querySelectorAll("[data-cx-preview]")) {
    let attempts = 0;
    const src = img.src;
    const placeholder = img.previousElementSibling;
    function loaded() {
      img.classList.add("is-ready");
      placeholder.hidden = true;
    }
    function retry() {
      if (++attempts > 6) {
        placeholder.querySelector("span").textContent = "Preview unavailable";
        return;
      }
      setTimeout(
        () => {
          if (img.isConnected) img.src = src;
        },
        Math.min(5000, 500 * 2 ** attempts)
      );
    }
    img.addEventListener("load", loaded);
    img.addEventListener("error", retry);
    if (img.complete) {
      if (img.naturalWidth) loaded();
      else retry();
    }
  }

  for (const img of root.querySelectorAll("[data-cx-history]")) {
    // History can outlive the cached PNG.
    const show = () => {
      img.previousElementSibling.hidden = true;
    };
    if (img.naturalWidth) show();
    else img.addEventListener("load", show);
  }

  const review = root.querySelector("[data-review]");
  if (review) {
    const picker = root.querySelector("#cx-choice");
    const send = review.querySelector('[type="submit"]');
    function updateReview() {
      const changed = picker.value !== review.elements.page_id.value;
      const count = review.querySelectorAll("input:checked").length;
      send.disabled = changed || !count;
      send.querySelector("span").textContent = changed
        ? "Review changes first"
        : count
          ? "Send to " + count + (count === 1 ? " display" : " displays")
          : "Select displays";
    }
    picker.addEventListener("change", updateReview);
    review.addEventListener("change", updateReview);
    window.addEventListener("pageshow", updateReview);
    updateReview();
  }
})();
