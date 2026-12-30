// Delegation also covers option forms injected by the canvas editor.
(() => {
  const make = (tag, className, text) => {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text != null) node.textContent = text;
    return node;
  };
  function httpsUrl(value) {
    try {
      const url = new URL(value);
      return url.protocol === "https:" && !url.username && !url.password ? url.href : "";
    } catch {
      return "";
    }
  }
  document.addEventListener("click", (event) => {
    const trigger = event.target.closest("[data-query-preview]");
    if (!trigger) return;
    event.preventDefault();
    event.stopPropagation();
    const scope = trigger.closest("[data-opt-scope]") || trigger.closest("form");
    if (!scope) return;
    const endpoint = new URL(trigger.dataset.queryPreview, location.href);
    if (endpoint.origin !== location.origin) return;
    const params = new URLSearchParams();
    scope.querySelectorAll("[name^='opt_']").forEach((field) => {
      if (["checkbox", "radio"].includes(field.type) && !field.checked) return;
      if (field.multiple)
        Array.from(field.selectedOptions).forEach((option) =>
          params.append(field.name, option.value)
        );
      else params.append(field.name, field.value);
    });
    params.set("cell_w", trigger.dataset.cellW);
    params.set("cell_h", trigger.dataset.cellH);
    params.set("cell_id", trigger.dataset.cellId || "");
    const pageMatch = location.pathname.match(/\/pages\/(?:canvas\/c\/)?([a-zA-Z0-9_-]+)(?:\/|$)/);
    if (pageMatch) params.set("page_id", pageMatch[1]);

    const dialog = make("dialog", "query-preview");
    dialog.setAttribute("aria-label", "Query preview");
    const header = make("header", "query-preview-head");
    const heading = make("div");
    const title = make("h2", "", "Query preview");
    const context = make(
      "p",
      "query-preview-context",
      `${trigger.dataset.cellW} x ${trigger.dataset.cellH} cell / current filters`
    );
    heading.append(title);
    heading.append(context);
    const tagField = make("div", "field--switch query-preview-tag-toggle");
    const tagLabel = make("label", "switch");
    const showTags = make("input");
    showTags.type = "checkbox";
    showTags.setAttribute("role", "switch");
    showTags.checked = true;
    const track = make("span", "switch-track");
    track.setAttribute("aria-hidden", "true");
    track.append(make("span", "switch-thumb"));
    tagLabel.append(showTags, track, make("span", "switch-label", "Show tags"));
    tagField.append(tagLabel);
    heading.append(tagField);
    showTags.addEventListener("change", () => {
      dialog.classList.toggle("query-preview-hide-tags", !showTags.checked);
    });
    const close = make("button", "btn query-preview-close");
    close.type = "button";
    close.autofocus = true;
    close.setAttribute("aria-label", "Close query preview");
    close.innerHTML =
      '<svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="m6 6 12 12M18 6 6 18"/></svg>';
    header.append(heading, close);
    const controls = make("div", "query-preview-controls");
    controls.hidden = true;
    const frameField = make("label", "query-preview-frame-field");
    const frame = make("select", "query-preview-frame");
    frame.setAttribute("aria-label", "Frame");
    frameField.append(make("span", "", "Frame"), frame);
    const reload = make("button", "btn", "Load new batch");
    reload.type = "button";
    controls.append(frameField, reload);
    const progress = make("div", "query-preview-progress");
    progress.hidden = true;
    const progressText = make("p");
    progressText.setAttribute("role", "status");
    const bar = make("progress");
    bar.setAttribute("aria-label", "New batch progress");
    bar.max = 50;
    bar.value = 0;
    progress.append(progressText, bar);
    const cooldown = make("p", "query-preview-cooldown");
    cooldown.hidden = true;
    const status = make("p", "query-preview-status", "Finding matching images...");
    status.setAttribute("role", "status");
    const notice = make("p", "query-preview-notice");
    notice.hidden = true;
    const grid = make("div", "query-preview-grid");
    const foot = make("footer", "query-preview-foot");
    const footnote = make(
      "p",
      "",
      "From the cached collection. Preview does not advance rotation."
    );
    foot.append(footnote);
    const retry = make("button", "btn", "Try again");
    retry.type = "button";
    retry.hidden = true;
    foot.append(retry);
    dialog.append(header, controls, progress, cooldown, status, notice, grid, foot);
    document.body.append(dialog);
    let controller;
    let pollTimer;
    let cooldownTimer;
    let batchEndpoint;
    let cooldownUntil = 0;
    let working = false;
    let requestId = 0;
    let targetSignature = "";
    let batchInfo;
    const updateCooldown = () => {
      const remaining = Math.max(0, Math.ceil((cooldownUntil - Date.now()) / 1000));
      reload.disabled = working || remaining > 0;
      reload.textContent = working ? "Loading batch..." : "Load new batch";
      frame.disabled = working;
      cooldown.hidden = !remaining;
      cooldown.textContent = remaining
        ? `Reload available in ${Math.floor(remaining / 60)}:${String(remaining % 60).padStart(2, "0")}.`
        : "";
    };
    function updateBatch(batch) {
      if (!batch || typeof batch !== "object") return;
      batch = { ...batchInfo, ...batch };
      if (!batch.endpoint) return;
      // Batch requests include the current widget options. Keep them on the
      // same widget blueprint, including any ingress prefix.
      const scope = new URL(".", endpoint);
      const url = new URL(batch.endpoint, location.href);
      if (url.origin !== scope.origin || !url.pathname.startsWith(scope.pathname)) return;
      batchInfo = batch;
      batchEndpoint = url;
      title.textContent = "Loaded artwork";
      footnote.textContent = "Current daily pool. Preview does not advance rotation.";
      controls.hidden = false;
      const targets = Array.isArray(batch.targets) ? batch.targets : [];
      const signature = JSON.stringify(targets);
      if (signature !== targetSignature) {
        targetSignature = signature;
        frame.replaceChildren();
        const editor = make("option", "", "Editor cell");
        editor.value = "";
        frame.append(editor);
        targets.forEach((target) => {
          const option = make("option", "", target.name);
          option.value = target.id;
          frame.append(option);
        });
      }
      frame.value = batch.frame_id || "";
      params.set("frame_id", frame.value);
      const selected = targets.find((target) => target.id === frame.value);
      const shape =
        Number(batch.width) > Number(batch.height)
          ? "Landscape"
          : Number(batch.width) < Number(batch.height)
            ? "Portrait"
            : "Square";
      context.textContent = `${selected?.name || "Editor cell"} / ${shape} / ${batch.width} x ${batch.height}`;
      const width = Number(batch.width);
      const height = Number(batch.height);
      if (Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0)
        dialog.style.setProperty("--query-preview-aspect", `${width} / ${height}`);
      const job = batch.job || {};
      working = job.status === "loading";
      cooldownUntil = Date.now() + Math.max(0, Number(job.retry_after) || 0) * 1000;
      bar.max = Math.max(1, Number(batch.target) || 50);
      bar.value = Math.min(bar.max, Math.max(0, Number(job.found) || 0));
      progress.hidden = !working;
      progressText.textContent = `${bar.value} of ${bar.max} new images found / ${Number(job.pages) || 0} pages searched`;
      if (
        Number(job.width) > 0 &&
        Number(job.height) > 0 &&
        (Number(job.width) !== width || Number(job.height) !== height)
      )
        progressText.textContent = `${job.width} x ${job.height} batch: ${progressText.textContent}`;
      updateCooldown();
      clearInterval(cooldownTimer);
      cooldownTimer = setInterval(updateCooldown, 1000);
      clearTimeout(pollTimer);
      if (working && dialog.open) pollTimer = setTimeout(() => load("status", true), 1000);
    }
    close.addEventListener("click", () => dialog.close());
    dialog.addEventListener("click", (event) => {
      if (event.target === dialog) {
        const rect = dialog.getBoundingClientRect();
        if (
          event.clientX < rect.left ||
          event.clientX > rect.right ||
          event.clientY < rect.top ||
          event.clientY > rect.bottom
        )
          dialog.close();
      }
    });
    dialog.addEventListener(
      "close",
      () => {
        controller?.abort();
        clearTimeout(pollTimer);
        clearInterval(cooldownTimer);
        requestId += 1;
        dialog.remove();
        if (trigger.isConnected) trigger.focus();
      },
      { once: true }
    );
    async function load(action = "", background = false) {
      clearTimeout(pollTimer);
      controller?.abort();
      controller = new AbortController();
      const currentController = controller;
      const signal = currentController.signal;
      const version = ++requestId;
      const timer = setTimeout(() => currentController.abort(), 15000);
      retry.hidden = true;
      notice.hidden = true;
      if (!background) {
        status.textContent = "Loading artwork...";
        grid.replaceChildren();
      }
      grid.setAttribute("aria-busy", "true");
      for (let i = 0; !background && i < 8; i++) {
        const skeleton = make("div", "query-preview-skeleton");
        skeleton.setAttribute("aria-hidden", "true");
        grid.append(skeleton);
      }
      try {
        const body = new URLSearchParams(params);
        if (action) body.set("action", action);
        const response = await fetch(action ? batchEndpoint : endpoint, {
          method: "POST",
          redirect: "error",
          body,
          signal,
          headers: { Accept: "application/json" },
        });
        const data = await response.json();
        if (signal.aborted || !dialog.open || version !== requestId) return;
        if (data.batch) updateBatch(data.batch);
        if (!response.ok)
          throw new Error(data.error || "Preview could not be loaded. Try again shortly.");
        if (action === "start" && data.batch?.job?.status !== "loading")
          pollTimer = setTimeout(() => load("status", true), 1000);
        const job = data.batch?.job;
        const otherFrame =
          Number(job?.width) > 0 &&
          Number(job?.height) > 0 &&
          (Number(job.width) !== Number(data.batch.width) ||
            Number(job.height) !== Number(data.batch.height));
        const jobMessage =
          otherFrame && job?.message
            ? `${job.width} x ${job.height} batch: ${job.message}`
            : job?.message;
        if (background && data.batch?.job?.status === "loading") return;
        const images = (
          Array.isArray(data.batch_images)
            ? data.batch_images
            : Array.isArray(data.images)
              ? data.images
              : []
        )
          .filter((item) => item && httpsUrl(item.url))
          .slice(0, data.batch ? 50 : 20);
        grid.replaceChildren();
        const total = Number.isInteger(data.total)
          ? Math.max(images.length, data.total)
          : images.length;
        status.textContent = data.batch
          ? `${images.length} of ${Number(data.batch.target) || 50} images loaded`
          : images.length
            ? `${images.length} of ${total} eligible images`
            : "No matching images";
        const messages = [
          data.error,
          data.warning,
          jobMessage,
          data.stale
            ? "Showing cached matches while the service is unavailable or refreshing."
            : "",
        ].filter((value) => typeof value === "string" && value);
        if (!images.length && !messages.length)
          messages.push("Try fewer filters, a different search, or allowing smaller images.");
        if (messages.length) {
          notice.textContent = messages.join(" ");
          notice.hidden = false;
        }
        retry.hidden = !data.error && images.length > 0;
        images.forEach((item) => {
          const figure = make("figure", "query-preview-item");
          const media = make("div", "query-preview-media");
          const img = make("img");
          img.src = httpsUrl(item.thumbnail) || httpsUrl(item.url);
          img.alt =
            item.prompt || (item.username ? `Artwork by ${item.username}` : "Matching artwork");
          img.loading = "lazy";
          img.decoding = "async";
          img.referrerPolicy = "no-referrer";
          img.addEventListener(
            "error",
            () => {
              img.replaceWith(make("p", "query-preview-image-error", "Image unavailable"));
            },
            { once: true }
          );
          const badges = make("div", "query-preview-badges");
          const matches =
            Array.isArray(item.matches) && item.matches.length ? item.matches : ["Matching result"];
          matches
            .slice(0, 10)
            .forEach((match) => badges.append(make("span", "query-preview-badge", match)));
          media.append(img, badges);
          const link = httpsUrl(item.permalink);
          if (link) {
            const anchor = make("a");
            anchor.href = link;
            anchor.target = "_blank";
            anchor.rel = "noopener noreferrer";
            anchor.setAttribute(
              "aria-label",
              item.username ? `Open artwork by ${item.username}` : "Open original artwork"
            );
            anchor.append(media);
            figure.append(anchor);
          } else figure.append(media);
          const dimensions =
            Number(item.width) > 0 && Number(item.height) > 0
              ? `${item.width} x ${item.height}`
              : "";
          const caption = [item.provider === "lexica" ? "Lexica" : item.username, dimensions]
            .filter(Boolean)
            .join(" / ");
          figure.append(make("figcaption", "", caption));
          grid.append(figure);
        });
      } catch (error) {
        if (!dialog.open || version !== requestId) return;
        if (!background) {
          grid.replaceChildren();
          status.textContent = "Preview unavailable";
        }
        if (action === "start") {
          working = false;
          updateCooldown();
        }
        notice.textContent = signal.aborted
          ? "The preview took too long. Try again shortly."
          : error.message;
        notice.hidden = false;
        retry.hidden = false;
      } finally {
        clearTimeout(timer);
        if (version === requestId) grid.setAttribute("aria-busy", "false");
      }
    }
    retry.addEventListener("click", () => load());
    frame.addEventListener("change", () => {
      params.set("frame_id", frame.value);
      load("preview");
    });
    reload.addEventListener("click", () => {
      if (reload.disabled || !batchEndpoint) return;
      working = true;
      bar.value = 0;
      progress.hidden = false;
      progressText.textContent = "Starting a new batch...";
      updateCooldown();
      load("start", true);
    });
    dialog.showModal();
    load();
  });
})();
