// Keep the live conversation (and its single-use tool tickets) in this page.
// Only the editor loads underneath it. History holds the editor URL, never chat.
(() => {
  const root = document.getElementById("ada");
  const surface = document.getElementById("ada-surface");
  const chat = document.getElementById("ada-window");
  const status = document.getElementById("ada-status");
  const homeTitle = document.title;
  const homeEditor = document.querySelector(".ed[data-canvas-id]");
  const base = root.dataset.canvasUrl.split("__ID__")[0];
  let frame, current, timer;
  let dismissed = false;

  function markCurrent(path) {
    for (const link of root.querySelectorAll("#ada-edit, [data-editor]")) {
      if (link.pathname === path) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    }
  }

  function canLeave() {
    return (
      !frame?.contentDocument ||
      frame.contentDocument.dispatchEvent(new Event("tess:leave", { cancelable: true }))
    );
  }

  function removeEditor() {
    clearTimeout(timer);
    frame?.remove();
    frame = current = null;
    if (!surface.open) return;
    surface.after(root);
    surface.close();
    markCurrent(location.pathname);
    document.title = homeTitle;
    if (!chat.hidden && chat.ownerDocument === document)
      chat.querySelector("textarea").focus({ preventScroll: true });
  }

  function back() {
    if (!canLeave()) {
      status.textContent = "Wait for Canvas to save your edits before leaving.";
      return;
    }
    dismissed = true;
    history.back();
  }

  function openEditor(href, fromHistory = false) {
    const url = new URL(href, location.href);
    if (
      url.origin !== location.origin ||
      !url.pathname.startsWith(base) ||
      !/^[\w-]+$/.test(url.pathname.slice(base.length))
    )
      return;
    const path = url.pathname;
    if (current === path) {
      markCurrent(path);
      frame.contentDocument?.dispatchEvent(new Event("tess:refresh"));
      return;
    }
    if (homeEditor?.dataset.canvasId === path.slice(base.length)) {
      if (surface.open) back();
      else markCurrent(path);
      homeEditor.ownerDocument.dispatchEvent(new Event("tess:refresh"));
      return;
    }
    if (!canLeave()) return;
    clearTimeout(timer);
    frame?.remove();
    const editor = document.createElement("iframe");
    editor.id = "ada-canvas";
    editor.title = "Canvas editor";
    current = path;
    frame = editor;
    const fail = () => {
      if (frame !== editor) return;
      status.textContent = "Canvas couldn’t load here. Use Open in Canvas to retry.";
      back();
    };
    editor.onload = () => {
      const doc = editor.contentDocument;
      const board = doc?.querySelector(".ed[data-canvas-id]");
      if (!board || board.dataset.canvasId !== path.slice(base.length)) return fail();
      const ready = () => {
        if (editor !== frame) return;
        if (board.dataset.ready !== "true") return fail();
        clearTimeout(timer);
        editor.classList.add("is-ready");
        markCurrent(path);
        doc.addEventListener("tess:switch", (event) => openEditor(event.detail));
        document.title = doc.title;
        const button = doc.getElementById("panels-back");
        button.title = "Return to previous page";
        button.setAttribute("aria-label", button.title);
        button.onclick = (e) => {
          e.preventDefault();
          back();
        };
        // A fast chain of writes can land while Canvas is booting.
        doc.dispatchEvent(new Event("tess:refresh"));
      };
      if (board.dataset.ready) ready();
      else doc.addEventListener("panels:ready", ready, { once: true });
    };
    timer = setTimeout(fail, 30000);
    if (!fromHistory) {
      if (surface.open) history.replaceState({ tessCanvas: path }, "", path);
      else history.pushState({ tessCanvas: path }, "", path);
    }
    // The first frame navigation is not a second browser history entry.
    editor.src = path + "?tess=1";
    if (!surface.open) {
      const focus = document.activeElement;
      surface.append(root);
      surface.showModal();
      if (root.contains(focus)) focus.focus({ preventScroll: true });
    }
    surface.prepend(editor);
  }

  surface.addEventListener("cancel", (event) => {
    event.preventDefault();
    if (!chat.hidden && chat.ownerDocument === document)
      document.getElementById("ada-close").click();
    else back();
  });
  window.addEventListener("popstate", (event) => {
    if (event.state?.tessCanvas === location.pathname) {
      openEditor(location.pathname, true);
    } else if (surface.open) {
      if (!canLeave()) {
        history.pushState({ tessCanvas: current }, "", current);
        status.textContent = "Wait for Canvas to save your edits before leaving.";
        return;
      }
      dismissed = true;
      removeEditor();
    }
  });
  chat.addEventListener("click", (e) => {
    const link = e.target.closest("#ada-edit, [data-editor]");
    if (!link || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey || e.button) return;
    e.preventDefault();
    dismissed = false;
    openEditor(link.href);
  });
  root.addEventListener("tess:request", () => {
    dismissed = false;
  });
  root.addEventListener("tess:editor", (e) => {
    if (dismissed || chat.hidden) return;
    try {
      if (localStorage.getItem("tesserae-agent-follow") === "off") return;
    } catch {
      /* Storage is optional. */
    }
    openEditor(e.detail);
  });
})();
