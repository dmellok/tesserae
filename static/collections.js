// The server renders a usable grid and ordinary links. View preferences are
// independent of the dashboard manager's group-by-display cookie.
(() => {
  const root = document.querySelector(".cx");
  if (!root) return;
  const create = root.querySelector("#create-dashboard");
  if (create) {
    const cancel = create.querySelector("[data-create-cancel]");
    const links = [...root.querySelectorAll('a[href$="?create=1"]')];
    let opener = links[0];
    const setOpen = (open) => {
      create.hidden = !open;
      for (const link of links) {
        link.setAttribute("aria-controls", create.id);
        link.setAttribute("aria-expanded", String(open));
      }
      if (open) create.elements.namedItem("name").focus();
      else opener?.focus();
    };
    for (const link of links) {
      link.addEventListener("click", (event) => {
        if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        opener = link;
        setOpen(true);
      });
    }
    function close(event) {
      event.preventDefault();
      if (create.elements.namedItem("return_to")) {
        location.assign(cancel.href);
        return;
      }
      setOpen(false);
      const url = new URL(location.href);
      url.searchParams.delete("create");
      url.searchParams.delete("layout_kind");
      history.replaceState(history.state, "", url);
    }
    cancel.addEventListener("click", close);
    create.addEventListener("keydown", (event) => {
      if (event.key === "Escape") close(event);
    });
    setOpen(!create.hidden);
  }
  const toggle = root.querySelector(".cx-switch");
  if (toggle) {
    const key = "tesserae.view:" + location.pathname;
    function setLayout(value) {
      root.dataset.view = value === "list" ? "list" : "grid";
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

  let refilter;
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
    // A visit to device settings should not discard the fleet filter.
    // Restore it once per tab, only when coming back from those settings.
    if (root.dataset.collection === "displays") {
      const key = "tesserae.fleet:" + location.pathname;
      const settings = new URL(root.dataset.devicesUrl, location.href);
      try {
        const saved = JSON.parse(sessionStorage.getItem(key) || "null");
        sessionStorage.removeItem(key);
        if (saved && document.referrer.startsWith(settings.href)) {
          if (input) input.value = saved.search;
          for (const tab of tabs)
            tab.setAttribute("aria-pressed", String(tab.dataset.attention === saved.tab));
        }
      } catch {
        // Storage can be blocked by the host.
      }
      root.addEventListener("click", (event) => {
        const link = event.target.closest("a");
        if (!link?.href.startsWith(settings.href)) return;
        try {
          const tab = root.querySelector('[data-attention][aria-pressed="true"]')?.dataset
            .attention;
          sessionStorage.setItem(key, JSON.stringify({ search: input?.value || "", tab }));
        } catch {
          // Browser history may still restore the form.
        }
      });
    }
    refilter = filter;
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
            .querySelector(".cx-preview-link")
            .setAttribute("aria-label", display ? "Open " + name + " display" : "Edit " + name);
          gridButton?.setAttribute("aria-label", "Quick settings for " + name);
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
        if (name && refilter) {
          refilter();
          if (row.hidden) {
            const input = root.querySelector("[data-find]");
            let notice = root.querySelector("[data-save-notice]");
            if (input && !notice) {
              notice = document.createElement("p");
              notice.dataset.saveNotice = "";
              notice.setAttribute("role", "status");
              root.querySelector(".cx-tools").after(notice);
              input.addEventListener("input", () => notice.remove(), { once: true });
            }
            if (notice) {
              notice.textContent = "Saved. The new name no longer matches your search. ";
              const clear = document.createElement("button");
              clear.type = "button";
              clear.className = "cx-btn";
              clear.textContent = "Clear search";
              clear.onclick = () => {
                input.value = "";
                input.dispatchEvent(new Event("input"));
                input.focus();
              };
              notice.append(clear);
              input.focus();
            }
          }
        }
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
  const choice = root.querySelector("#cx-choice");
  if (choice) {
    const initial = choice.value;
    const sync = () => {
      const stale = choice.value !== initial;
      root.querySelector("[data-review-hint]").hidden = !stale;
      root
        .querySelectorAll("[data-review], [data-no-targets]")
        .forEach((el) => (el.hidden = stale));
    };
    choice.addEventListener("change", sync);
    window.addEventListener("pageshow", sync);
  }
  if (review) {
    const picker = root.querySelector("#cx-choice");
    const send = review.querySelector('[type="submit"]');
    function updateReview() {
      const changed = picker.value !== review.elements.page_id.value;
      const count = review.querySelectorAll("input:checked").length;
      const hold = review.querySelector("[data-review-hold]");
      if (hold) {
        hold.hidden = !review.querySelector("[data-hold-target]:checked");
        hold.querySelector("select").disabled = hold.hidden;
      }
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
