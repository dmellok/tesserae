// The opener owns chat state and the Canvas surface. Move the same panel
// between documents so drafts, event handlers and pending reviews survive.
window.tessWindow = function ({ panel, el, read, write }) {
  const pop = el("pop"),
    resize = el("resize"),
    host = panel.parentElement;
  let child, observer, drag;
  const mobile = matchMedia("(max-width: 900px)");
  const size = (width, height) => {
    const w = Math.max(330, Math.min(innerWidth - 44, width));
    const h = Math.max(420, Math.min(innerHeight - 44, height));
    panel.style.setProperty("--tess-width", w + "px");
    panel.style.setProperty("--tess-height", h + "px");
    panel.toggleAttribute("data-sized", true);
    return [w, h];
  };
  const saved = (read("window-size") || "").split(",").map(Number);
  if (saved.length === 2 && saved.every(Number.isFinite)) size(...saved);
  function reset() {
    panel.removeAttribute("data-sized");
    write("window-size", "");
  }
  resize.ondblclick = reset;
  resize.onpointerdown = (e) => {
    if (e.button || !e.isPrimary) return;
    const { width, height } = panel.getBoundingClientRect();
    drag = [width + e.clientX, height + e.clientY];
    resize.setPointerCapture(e.pointerId);
    e.preventDefault();
  };
  resize.onpointermove = (e) => {
    if (drag && e.isPrimary) size(drag[0] - e.clientX, drag[1] - e.clientY);
  };
  resize.onlostpointercapture = () => {
    if (drag) write("window-size", [panel.offsetWidth, panel.offsetHeight].join(","));
    drag = null;
  };
  resize.onkeydown = (e) => {
    const [x, y] =
      { ArrowLeft: [1, 0], ArrowRight: [-1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1] }[e.key] || [];
    if (x === undefined) {
      if (e.key === "Enter" || e.key === " ") reset();
      return;
    }
    e.preventDefault();
    write("window-size", size(panel.offsetWidth + x * 32, panel.offsetHeight + y * 32).join(","));
  };

  function label() {
    const docked = !child;
    const text = docked ? "Pop out Tess" : "Return Tess to the editor";
    pop.title = text;
    pop.setAttribute("aria-label", text);
    pop.firstElementChild.className = "ph ph-arrow-square-" + (docked ? "out" : "in");
  }
  function dock() {
    if (!child) return;
    const previous = child;
    child = null;
    observer.disconnect();
    host.append(panel);
    label();
    if (!previous.closed) previous.close();
    if (!panel.hidden) pop.focus({ preventScroll: true });
  }
  pop.onclick = () => {
    if (child) return dock();
    if (mobile.matches) return;
    const popup = window.open("", "_blank", "popup,width=520,height=740,resizable=yes");
    if (!popup) {
      el("status").textContent =
        "Allow pop-ups for Tesserae or drag the top left corner to resize.";
      el("thread").scrollTop = el("thread").scrollHeight;
      return;
    }
    child = popup;
    const doc = child.document;
    doc.title = "Tess · Tesserae";
    doc.documentElement.lang = document.documentElement.lang;
    for (const style of document.head.querySelectorAll('link[rel="stylesheet"],style')) {
      const copy = doc.importNode(style, true);
      if (style.href) copy.href = style.href;
      doc.head.append(copy);
    }
    const wrapper = doc.createElement("div");
    wrapper.id = "ada";
    doc.body.append(wrapper);
    doc.body.className = "tess-detached";
    function sync() {
      for (const key of ["data-theme", "data-ui", "data-tess-cat"]) {
        const value = document.documentElement.getAttribute(key);
        if (value === null) doc.documentElement.removeAttribute(key);
        else doc.documentElement.setAttribute(key, value);
      }
      wrapper.toggleAttribute("data-working", host.hasAttribute("data-working"));
    }
    observer = new MutationObserver(sync);
    observer.observe(document.documentElement, { attributes: true });
    observer.observe(host, { attributes: true });
    sync();
    wrapper.append(panel);
    label();
    popup.addEventListener(
      "pagehide",
      () => {
        if (child === popup) dock();
      },
      { once: true }
    );
    popup.focus();
  };
  window.addEventListener("pagehide", dock);
  return {
    focus() {
      if (!child) return false;
      child.focus();
      return true;
    },
    dock,
  };
};
