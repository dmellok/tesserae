// Native faces keep their readings under <part id>_nw_<field>. The only
// settings written to a panel are the public values, never the form schema.
const spec = (source) => source.picture ?? source;
const options = (source) => spec(source).options ?? {};

export function placedFace(part, sources, library) {
  if (!part?.id || part.type !== "box") return;
  const prefix = part.id + "_nw_";
  const fields = Object.entries(sources).filter(([key]) => key.startsWith(prefix));
  if (!fields.length) return;
  const first = fields[0][1],
    widget = spec(first).widget;
  if (!widget || fields.some(([, s]) => spec(s).widget !== widget)) return;
  const faces = library.filter((f) => f.widget === widget);
  // Old scenes have no file marker. Match named bindings, then the original
  // drawing (including its colours) to disambiguate same-sized looks.
  const matches = faces.filter(
    (f) =>
      Object.keys(f.sources).length === fields.length &&
      fields.every(([key, s]) => {
        const candidate = f.sources["face_nw_" + key.slice(prefix.length)];
        return candidate && spec(candidate).field === spec(s).field;
      })
  );
  const face =
    faces.find((f) => f.file === first.native_face) ??
    matches.find((f) => sameDrawing(part, f.root, prefix)) ??
    (matches.length === 1 ? matches[0] : null);
  return { face, fields, values: options(first), widget };
}

function sameDrawing(node, original, prefix) {
  if (typeof original === "string")
    return node === original.replace(/^(@?)face_nw_/, (_, at) => at + prefix);
  if (original === null || typeof original !== "object") return original === node;
  return (
    !!node &&
    (!Array.isArray(original) || node.length === original.length) &&
    Object.keys(original).every((k) => k === "id" || sameDrawing(node[k], original[k], prefix))
  );
}

export function configure(face, values) {
  const sources = structuredClone(face.sources);
  for (const source of Object.values(sources)) {
    source.native_face = face.file;
    spec(source).options = { ...options(source), ...structuredClone(values) };
  }
  return { sources, data: {}, actions: {} };
}

export function writeSetting(placed, key, value) {
  for (const [, source] of placed.fields) {
    const dest = (spec(source).options ??= {});
    if (value === undefined) delete dest[key];
    else dest[key] = structuredClone(value);
    if (placed.face) source.native_face = placed.face.file;
  }
}

export function report(line, reading) {
  if (!line) return;
  line.dataset.state = reading?.state ?? "waiting";
  line.textContent =
    reading?.state === "live"
      ? "Live data"
      : reading?.reason || (reading ? "No reading available." : "Checking for a reading…");
}

function element(tag, props = {}, ...kids) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...kids);
  return node;
}

function locationField(input, value, commit) {
  const place = typeof value === "object" && value?.latitude != null ? value : null;
  const storage = element("input", { type: "hidden", value: place ? JSON.stringify(place) : "" });
  const results = element("ul", { className: "location-search-results", hidden: true });
  const row = element("div", { className: "location-search-input" }, input);
  const box = element("div", { className: "field--location-search" }, row, storage, results);
  input.type = "text";
  input.placeholder = "Search for a place or enter coordinates";
  input.autocomplete = "off";
  input.value = place ? place.name || [place.latitude, place.longitude].join(", ") : "";
  if (place) {
    const clear = element("button", {
      type: "button",
      className: "location-search-clear",
      ariaLabel: "Clear location",
      textContent: "×",
    });
    clear.dataset.locationClear = "";
    row.append(clear);
  }
  box.dataset.locationSearch =
    input.dataset.locationDisplay =
    storage.dataset.locationStorage =
    results.dataset.locationResults =
      "";
  // Typing is not a place choice. Never submit the previous coordinates
  // under the new name or send a partial search to the widget.
  input.oninput = () => {
    storage.value = "";
    input.setCustomValidity(
      input.value || input.required ? "Choose a place from the results or enter coordinates." : ""
    );
    box.querySelector("[data-location-pill]")?.remove();
  };
  input.onchange = () => {
    if (!input.value && !input.required) commit(undefined);
  };
  storage.onchange = () => {
    input.setCustomValidity("");
    if (input.reportValidity()) commit(storage.value ? JSON.parse(storage.value) : undefined);
  };
  return box;
}

// Both add and edit use the same controls and preserve typed choice values.
let formId = 0;
export function controls(face, values, looks, onLook, onSetting) {
  const box = element("div", { className: "ne-face-fields" });
  const id = ++formId;
  if (looks.length > 1) {
    const look = element(
      "select",
      { name: "look" },
      ...looks.map((f) => new Option(f.variant, f.file, false, f.file === face.file))
    );
    look.onchange = () => onLook(looks.find((f) => f.file === look.value));
    box.append(element("label", {}, "Look", look));
  }
  for (const option of face.settings) {
    const { name, type, label, required, choices = [] } = option;
    const value = values[name] ?? option.default;
    const select = type === "select" || type === "multiselect";
    const input = element(select ? "select" : type === "textarea" ? "textarea" : "input", {
      name,
      required,
      placeholder: option.placeholder ?? "",
    });
    const field = element("div", { className: "ne-face-field" });
    const caption = element(
      "label",
      { htmlFor: "face-" + id + "-" + name },
      label + (required ? " (required)" : "")
    );
    input.id = caption.htmlFor;
    const commit = (v) => onSetting(name, v);
    let read = () => input.value.trim() || undefined;
    if (type === "location_search") {
      field.append(caption, locationField(input, value, commit));
      box.append(field);
      continue;
    }
    if (select) {
      input.multiple = type === "multiselect";
      const current = Array.isArray(value) ? value : [value];
      if (!input.multiple && !choices.some((c) => c.value === value))
        input.add(new Option("Choose…", ""));
      for (const c of choices)
        input.add(new Option(c.label, String(c.value), false, current.includes(c.value)));
      read = () => {
        const selected = choices
          .filter((c) => Array.from(input.selectedOptions).some((o) => o.value === String(c.value)))
          .map((c) => c.value);
        return input.multiple ? selected : selected[0];
      };
    } else if (type === "boolean") {
      input.type = "checkbox";
      input.required = false;
      input.checked = !!value;
      read = () => input.checked;
      field.classList.add("ne-face-check");
    } else {
      if (type === "slider" || type === "number") {
        input.type = "number";
        input.step = "any";
        for (const k of ["min", "max", "step"]) if (option[k] != null) input[k] = option[k];
        read = () => (input.value === "" ? undefined : input.valueAsNumber);
      } else if (type === "color") input.type = "color";
      else if (input.tagName === "INPUT") input.type = "text";
      input.value = value ?? "";
    }
    input.oninput = () => {
      input.setCustomValidity(required && read() === undefined ? "Enter a value." : "");
    };
    input.onchange = () => {
      const v = read();
      if (required && v === undefined) input.setCustomValidity("Enter a value.");
      if (input.reportValidity()) commit(v);
    };
    field.append(caption, input);
    box.append(field);
  }
  window.tesseraeComponents.attachLocationSearch(box);
  return box;
}

// The 0.16 Overhead drawings use literals for both the scale of the radar
// and the distance labels. Change them with the data, including on old panels.
export function fitRange(part, face, radius) {
  if (face.widget !== "overhead_cluster" || !Number.isFinite(Number(radius))) return;
  function visit(node) {
    if (node.type === "each" && typeof node.place?.range === "number")
      node.place.range = Number(radius);
    if (node.type === "text")
      for (const key of ["text", "unit"]) {
        if (typeof node[key] === "string")
          node[key] = node[key].replace(/\b\d+ km\b/g, Number(radius) + " km");
      }
    for (const child of node.children ?? []) visit(child);
    if (node.empty) visit(node.empty);
  }
  visit(part);
}
