// Original, offline sample frames. Shared by previews, the editor and activity history.
const esc = (value) =>
  String(value)
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
const repeat = (n, fn) => Array.from({ length: n }, (_, i) => fn(i)).join("");
const label = (x, y, size, str, bold = 600, extra = "") =>
  `<text x="${x}" y="${y}" font-size="${size}" font-weight="${bold}" ${extra}>${esc(str)}</text>`;
function weatherIcon(x, y, s, cloud) {
  return `<g transform="translate(${x} ${y}) scale(${s})" stroke="currentColor" stroke-linecap="round" stroke-width="8" fill="none"><circle r="31"/>${repeat(12, (i) => `<path transform="rotate(${i * 30})" d="M0 -48v-16"/>`)}
  ${cloud ? '<path fill="#f8f8f2" d="M-10 67a20 20 0 0 1 0-40 35 35 0 0 1 68-4 22 22 0 1 1 7 44Z"/>' : ""}</g>`;
}
function weather() {
  return (
    label(36, 59, 34, "Melbourne") +
    label(764, 59, 27, "Mon 28 Dec", 500, 'text-anchor="end"') +
    '<path d="M36 85H764M36 320H764" stroke="currentColor" stroke-width="3"/>' +
    label(25, 268, 184, "22°", 700, 'letter-spacing="-10"') +
    weatherIcon(407, 188, 1.14, true) +
    label(547, 195, 33, "Partly cloudy") +
    label(547, 250, 31, "↑ 26°    ↓ 14°", 400) +
    repeat(
      4,
      (i) =>
        `<g transform="translate(${i * 187 + 36} 0)">${i ? '<path d="M-10 343v110" stroke="currentColor" stroke-width="2"/>' : ""}${label(84, 375, 27, ["Tue", "Wed", "Thu", "Fri"][i], 500, 'text-anchor="middle"')}${weatherIcon(44, 421, 0.37, i % 2)}${label(92, 435, 35, [24, 21, 25, 27][i] + "°")}</g>`
    )
  );
}
function calendar() {
  return (
    '<path d="M353 35V445M391 96H763M391 208H763M391 327H763" stroke="currentColor" stroke-width="3"/>' +
    label(38, 66, 35, "Monday") +
    label(24, 247, 204, "28", 700, 'letter-spacing="-10"') +
    label(40, 301, 34, "December") +
    repeat(7, (i) => label(47 + i * 39, 368, 22, "MTWTFSS"[i], 500)) +
    '<circle cx="56" cy="410" r="24"/>' +
    repeat(7, (i) =>
      label(
        55 + i * 39,
        418,
        22,
        [28, 29, 30, 31, 1, 2, 3][i],
        700,
        `text-anchor="middle" fill="${i ? "currentColor" : "white"}"`
      )
    ) +
    label(391, 68, 36, "Today") +
    repeat(
      3,
      (i) =>
        label(391, 145 + 115 * i, 27, ["9:30 am", "12:00 pm", "4:15 pm"][i], 400) +
        label(391, 186 + 115 * i, 32, ["Team check-in", "Lunch with Alex", "Pick up groceries"][i])
    )
  );
}
function landscape() {
  // Irregular coastlines, reflections and individually seeded firs for a screen-print effect.
  let seed = 91;
  const rand = () => (seed = (seed * 16807) % 2147483647) / 2147483647;
  const line = (d, fill) => `<path d="${d}" fill="${fill}"/>`;
  const ridge = (y, a, p, col) =>
    line(
      "M0 480" +
        repeat(
          201,
          (i) =>
            `L${i * 4} ${Math.round(y + a * Math.sin(i / 31 + p) + 10 * Math.sin(i / 9 + p) + 6 * rand())}`
        ) +
        "V480Z",
      col
    );
  const pine = (x, y, h, c) =>
    `<g transform="translate(${x} ${y}) scale(${h / 100})" fill="${c}"><path d="M0 -100L-2 0H2Z"/>${repeat(15, (i) => `<path d="M0 ${-100 + i * 5}l${-3 - i * 0.98 - rand() * 4} ${10 + i * 0.2} 7 -2 -3 4 10 -3 2 2 6 -2 9 1 -4 -4 6 2Z"/>`)}</g>`;
  return (
    '<rect width="800" height="480" fill="#f5e1b4"/><circle cx="554" cy="146" r="104" fill="#dc5033"/>' +
    repeat(22, (i) =>
      line(
        `M${Math.round(rand() * 800)} ${Math.round(42 + rand() * 167)}h${Math.round(rand() * 200 + 50)}l-55 -4Z`,
        "#fff1cd"
      )
    ) +
    line(
      "M0 280L168 221 234 196 300 163 380 104 422 106 453 137 497 168 563 205 800 276V380H0Z",
      "#416373"
    ) +
    line(
      "M250 189L300 163 380 104 422 106 453 137 497 168 543 193 461 160 479 181 417 135 433 164 407 141 391 194 394 144 360 180 370 149 305 204 338 159Z",
      "#fff4d8"
    ) +
    line("M0 253L120 198 181 213 207 210 279 253 500 303H0Z", "#7c948b") +
    ridge(244, 30, 2, "#79968a") +
    ridge(275, 34, 5, "#396670") +
    ridge(307, 33, 1, "#164755") +
    '<rect y="333" width="800" height="147" fill="#9cb7ac"/>' +
    repeat(88, (i) =>
      line(
        `M${Math.floor(rand() * 800)} ${Math.floor(335 + rand() * 145)}h${Math.floor(rand() * 110)}l-50 3Z`,
        i % 3 ? "#d8d6ab" : "#406c72"
      )
    ) +
    line("M800 272L607 342 482 362 800 361Z", "#12353d") +
    repeat(17, (i) => pine(610 + i * 13, 341 - i * 2, 22 + i * rand() * 5, "#12353d")) +
    line("M0 303L240 412 506 480H0Z", "#102d33") +
    repeat(21, (i) => pine(i * 15, 365 + i * 4, (24 - i) * (4 + rand() * 5), "#102d33")) +
    '<path d="M105 105q15 0 25 11 6-16 21-19-12 8-20 30Zm64-30q10 0 16 7 6-10 15-10-10 6-15 16Zm-93 6q10 0 16 7 4-9 16-12-9 6-16 18Z"/>'
  );
}
const art = landscape();
function frame(page) {
  let print = {
    weather: weather(),
    agenda: calendar(),
    art,
    clock:
      label(400, 272, 206, "08:45", 700, 'text-anchor="middle" letter-spacing="-14"') +
      label(400, 375, 39, "Monday, 28 December", 500, 'text-anchor="middle"'),
    tasks:
      label(42, 83, 52, "Shopping list") +
      repeat(
        4,
        (i) =>
          `<rect x="44" y="${130 + i * 82}" width="40" height="40" fill="none" stroke="currentColor" stroke-width="5" rx="6"/>` +
          label(119, 166 + i * 82, 42, ["Coffee beans", "Sourdough", "Peaches", "Oat milk"][i], 500)
      ),
    note: label(400, 243, 46, "Back by noon", 600, 'text-anchor="middle"'),
  }[page.type];
  if (page.message) {
    const lines =
      page.message
        .trim()
        .replace(/\s+/g, " ")
        .match(/.{1,22}(?:\s+|$)|.{1,22}/g) || [];
    print = lines
      .map((str, i) =>
        label(
          400,
          256 + (i - (lines.length - 1) / 2) * 62,
          Math.min(49, Math.floor(730 / str.length)),
          str,
          600,
          'text-anchor="middle"'
        )
      )
      .join("");
  }
  if (page.image)
    return `<img class="art ${page.mono ? "mono-frame" : ""}" src="${page.image}" alt="Sample upload">`;
  return `<svg class="art ${page.mono ? "mono-frame" : ""}" role="img" aria-label="${esc(page.name)} preview" viewBox="0 0 800 480" fill="currentColor">${print}</svg>`;
}
