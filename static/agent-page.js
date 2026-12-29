// The Agent page and the setup wizard's connect steps
// (templates/agent.html, templates/partials/_agent_connect.html).
//
// Small jobs: show one agent's instructions at a time, copy a block of text,
// ask before a token is revoked, and reload the page when what it was drawn
// from has changed (the first connection, a run starting, a new dashboard).
(function () {
  "use strict";

  const STORE_KEY = "tesserae.agent.client";
  const POLL_MS = 3000;

  function remembered() {
    try {
      return window.localStorage.getItem(STORE_KEY) || "";
    } catch {
      return "";
    }
  }

  function remember(key) {
    try {
      window.localStorage.setItem(STORE_KEY, key);
    } catch {
      // Private browsing: the choice lasts for this page only.
    }
  }

  // The numbers: seven days or thirty, one set of tiles at a time.
  function wirePeriods(root) {
    const tabs = Array.from(root.querySelectorAll("[data-agent-period]"));
    tabs.forEach((tab) => {
      tab.addEventListener("click", () => {
        tabs.forEach((other) => {
          const on = other === tab;
          other.classList.toggle("is-on", on);
          other.setAttribute("aria-selected", on ? "true" : "false");
        });
        root.querySelectorAll("[data-agent-period-panel]").forEach((panel) => {
          panel.hidden = panel.dataset.agentPeriodPanel !== tab.dataset.agentPeriod;
        });
      });
    });
  }

  function wireTabs(root) {
    const tabs = Array.from(root.querySelectorAll("[data-agent-tab]"));
    const panels = Array.from(root.querySelectorAll("[data-agent-panel]"));
    if (!tabs.length) return;

    function show(key) {
      tabs.forEach((tab) => {
        const on = tab.dataset.agentTab === key;
        tab.classList.toggle("is-on", on);
        tab.setAttribute("aria-selected", on ? "true" : "false");
      });
      panels.forEach((panel) => {
        panel.hidden = panel.dataset.agentPanel !== key;
      });
      // The "where does it run" links reload the page: carry the choice.
      root.querySelectorAll("[data-agent-where]").forEach((link) => {
        const url = new URL(link.href);
        url.searchParams.set("agent", key);
        link.href = url.pathname + url.search;
      });
    }

    tabs.forEach((tab) => {
      tab.addEventListener("click", (ev) => {
        ev.preventDefault();
        show(tab.dataset.agentTab);
        remember(tab.dataset.agentTab);
      });
    });

    // An agent named in the address wins; otherwise the one picked last time.
    const asked = new URLSearchParams(window.location.search).get("agent");
    const last = remembered();
    if (!asked && last && tabs.some((tab) => tab.dataset.agentTab === last)) show(last);
  }

  async function copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // No clipboard API on plain http: fall back to a selection.
      const area = document.createElement("textarea");
      area.value = text;
      area.setAttribute("readonly", "");
      area.style.position = "fixed";
      area.style.opacity = "0";
      document.body.appendChild(area);
      area.select();
      let ok = false;
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
      area.remove();
      return ok;
    }
  }

  function wireCopy(scope) {
    scope.querySelectorAll("[data-copy]").forEach((button) => {
      button.addEventListener("click", async () => {
        const holder = button.parentElement;
        const source = holder && holder.querySelector("[data-copy-source]");
        if (!source) return;
        const label = button.querySelector("span");
        const ok = await copyText(source.textContent);
        if (!label) return;
        const before = label.textContent;
        label.textContent = ok ? "Copied" : "Copy failed";
        window.setTimeout(() => {
          label.textContent = before;
        }, 1600);
      });
    });
  }

  // A form that takes something away asks first, in words that name it.
  function wireConfirm(scope) {
    scope.querySelectorAll("form[data-agent-confirm]").forEach((form) => {
      form.addEventListener("submit", (ev) => {
        if (!window.confirm(form.dataset.agentConfirm)) ev.preventDefault();
      });
    });
  }

  function wirePoll(root) {
    const url = root.dataset.statusUrl;
    if (!url) return;
    const drawnFrom = root.dataset.state || "";
    const wasSeen = root.dataset.seen === "1";
    let stopped = false;

    async function tick() {
      if (stopped || document.hidden) return;
      // Preserve a draft or a provider key being typed during MCP setup.
      if (document.querySelector("#ada-window:not([hidden]), [data-ada-settings] input:focus"))
        return;
      let doc;
      try {
        const resp = await fetch(url, { headers: { Accept: "application/json" } });
        if (!resp.ok) return;
        doc = await resp.json();
      } catch {
        return;
      }
      if (doc.state === drawnFrom) return;
      // A token is on screen for one load. Reloading would lose it, so the
      // page stays put unless this is the connection it was made for.
      const tokenShown = document.querySelector("[data-agent-token-shown]");
      if (tokenShown && wasSeen) return;
      stopped = true;
      window.location.reload();
    }

    window.setInterval(tick, POLL_MS);
    document.addEventListener("visibilitychange", tick);
  }

  document.querySelectorAll("[data-agent-connect]").forEach(wireTabs);
  wireCopy(document);
  wireConfirm(document);
  wirePeriods(document);
  document.querySelectorAll("[data-agent-poll]").forEach(wirePoll);
})();
