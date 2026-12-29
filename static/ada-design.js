// References stay in this tab until a request is sent. Never store them in
// preferences, the text history, or a Canvas document.
window.tessDesign = function ({ el, source, direct, send, busy }) {
  const file = el("file"),
    tray = el("refs"),
    input = el("input"),
    form = el("brief"),
    custom = el("custom"),
    choices = el("choices"),
    compose = el("compose");
  let refs = [],
    loading = false,
    revision = 0;
  function refresh() {
    el("attach").hidden = !direct() || refs.length >= 3;
    file.disabled = busy() || loading;
    el("send").disabled = busy() || loading;
    el("guide").disabled = busy() || loading;
    tray.hidden = !refs.length;
    tray.replaceChildren();
    refs.forEach((src, i) => {
      const button = document.createElement("button");
      button.type = "button";
      button.title = "Remove reference " + (i + 1);
      button.setAttribute("aria-label", button.title);
      button.disabled = loading || busy();
      const img = new Image();
      img.src = src;
      img.alt = "";
      button.append(img);
      button.onclick = () => {
        refs.splice(i, 1);
        refresh();
        (tray.querySelector("button") || file).focus();
      };
      tray.append(button);
    });
    if (refs.length) {
      const note = document.createElement("small");
      note.textContent = "Sent to " + source() + " with this request";
      tray.append(note);
    }
  }

  async function resize(item) {
    if (
      !["image/jpeg", "image/png", "image/webp"].includes(item.type) ||
      item.size > 12 * 1024 ** 2
    )
      throw new Error("Choose a PNG, JPEG or WebP image up to 12 MB.");
    const url = URL.createObjectURL(item);
    try {
      const image = new Image();
      image.src = url;
      await image.decode();
      const ratio = Math.min(1, 1280 / Math.max(image.naturalWidth, image.naturalHeight));
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.round(image.naturalWidth * ratio));
      canvas.height = Math.max(1, Math.round(image.naturalHeight * ratio));
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "white";
      ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.drawImage(image, 0, 0, canvas.width, canvas.height);
      const jpeg = canvas.toDataURL("image/jpeg", 0.88);
      if (!jpeg.startsWith("data:image/jpeg;base64,") || jpeg.length > 1400000) throw new Error();
      return jpeg;
    } catch {
      throw new Error("Couldn’t read that image. Try a smaller PNG, JPEG or WebP.");
    } finally {
      URL.revokeObjectURL(url);
    }
  }

  async function add(files) {
    if (loading || busy() || !files.length || !form.hidden) return;
    const version = revision;
    loading = true;
    refresh();
    const status = el("status");
    status.textContent = "Preparing references…";
    try {
      if (!direct())
        throw new Error(
          "Choose a local vision model, OpenAI or Anthropic to use reference images."
        );
      if (refs.length + files.length > 3) throw new Error("Attach up to three reference images.");
      const batch = [];
      for (const item of files) {
        batch.push(await resize(item));
        if (revision !== version) return;
      }
      refs.push(...batch);
      status.textContent = "";
    } catch (error) {
      if (revision === version) status.textContent = error.message;
    } finally {
      if (revision === version) {
        loading = false;
        refresh();
        if (status.textContent) el("thread").scrollTop = el("thread").scrollHeight;
      }
    }
  }
  file.onchange = () => {
    const files = Array.from(file.files);
    file.value = "";
    add(files);
  };
  input.addEventListener("paste", (event) => {
    if (!event.clipboardData?.files.length) return;
    event.preventDefault();
    add(Array.from(event.clipboardData.files));
  });
  for (const type of ["dragover", "drop"]) {
    el("conversation").addEventListener(type, (event) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      if (type === "drop") add(Array.from(event.dataTransfer.files));
    });
  }

  function hide() {
    form.hidden = el("brief-actions").hidden = true;
    compose.hidden = false;
    form.onsubmit = el("back").onclick = custom.oninput = null;
    custom.value = "";
    choices.replaceChildren();
    el("question").textContent = "";
  }
  function reset(images = []) {
    revision++;
    loading = false;
    refs = images;
    hide();
    refresh();
  }
  function reveal() {
    if (form.hidden || custom === form.ownerDocument.activeElement) return;
    const thread = el("thread");
    thread.scrollTop += form.getBoundingClientRect().top - thread.getBoundingClientRect().top - 12;
  }
  new ResizeObserver(reveal).observe(el("thread"));
  function ask(prompt, questions) {
    const answers = questions.map(({ question }) => ({ question, answer: "" }));
    let index = 0;
    compose.hidden = true;
    form.hidden = el("brief-actions").hidden = false;
    function render() {
      const current = answers[index];
      const { question, choices: options } = questions[index];
      el("progress").firstElementChild.textContent =
        "Question " + (index + 1) + " of " + questions.length;
      el("progress").lastElementChild.style.setProperty(
        "--answered",
        (100 * (index + 1)) / questions.length + "%"
      );
      el("question").textContent = question;
      el("back").textContent = index ? "Back" : "Edit request";
      const last = index === questions.length - 1;
      function select(answer) {
        current.answer = answer;
        for (const b of choices.children)
          b.setAttribute("aria-pressed", String(b.textContent === answer));
        el("next").textContent = last
          ? answers.some((a) => a.answer)
            ? "Send answers"
            : "Let Tess choose"
          : answer
            ? "Next"
            : "Skip";
      }
      choices.replaceChildren();
      for (const option of options) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = option;
        button.onclick = () => {
          custom.value = "";
          select(current.answer === option ? "" : option);
        };
        choices.append(button);
      }
      custom.value = options.includes(current.answer) ? "" : current.answer;
      custom.oninput = () => select(custom.value.trim());
      select(current.answer);
      el("question").focus({ preventScroll: true });
      reveal();
    }
    el("back").onclick = () => {
      if (index) {
        index--;
        render();
      } else {
        hide();
        input.value = prompt;
        input.focus();
      }
    };
    form.onsubmit = (event) => {
      event.preventDefault();
      if (++index < questions.length) render();
      else {
        hide();
        send(prompt, { answers: answers.filter((a) => a.answer) });
      }
    };
    render();
  }
  el("guide").onclick = () =>
    send(input.value.trim() || "Help me design a dashboard.", { guide: true });
  return { refresh, reset, ask, reveal, images: () => refs.slice(), loading: () => loading };
};
