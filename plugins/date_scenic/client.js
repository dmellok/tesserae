/* global URL, document */
// Original 800 × 480 six-ink plates from tesserae.ink's Fuji Light gallery
// (fuji03 and fuji13). The bottom 170 rows are for the live calendar.
// Render at 1:1 on the E1002 so the existing dither dots stay on the pixel grid.
export default function render(shadow, ctx) {
  const opts = ctx.cell.options;
  const print = opts.view !== "date";
  const footer = opts.view !== "print";
  const light = opts.light === "dawn" || opts.light === "dusk" ? opts.light : ctx.data?.light;
  shadow.innerHTML = `<style>
    .sheet {height:100%; background:white; color:black; display:flex; flex-direction:column;
      font-family:var(--font-family,system-ui,sans-serif);}
    .art {height:${footer ? "64.583333%" : "100%"}; position:relative; overflow:hidden;}
    .art img {width:100%; height:154.83871%; object-fit:cover; object-position:50% 37%; image-rendering:pixelated;}
    footer {container-type:size; flex:1; display:flex; min-height:0;}
    section {display:flex; flex-direction:column; justify-content:center; gap:4cqh; min-width:0;}
    .title {flex:0 0 43%; box-sizing:border-box; padding:0 3.5cqw; border-left:1cqw solid #e52315;}
    .title small {text-transform:uppercase; letter-spacing:.13em; font-weight:750; font-size:min(2cqw,10cqh);}
    strong {font-size:min(8cqw,39cqh); line-height:1; letter-spacing:-.055em; font-weight:800;}
    .caption {font-size:min(2.55cqw,12cqh); white-space:nowrap; overflow:hidden; text-overflow:ellipsis; font-weight:520;}
    .week {flex:1; padding:0 3.2cqw; margin:12cqh 0; border-left:2px solid black; gap:7cqh;}
    .date {font-size:min(3.25cqw,16cqh); letter-spacing:-.025em; font-weight:750;}
    .days {display:grid; grid-template-columns:repeat(7,1fr); margin:0 -1cqw;}
    .days div {display:grid; justify-items:center; gap:3cqh;}
    .days small {font-weight:700; font-size:min(1.85cqw,9cqh); text-transform:uppercase; letter-spacing:.03em;}
    b {width:1.52em; text-align:center; font-size:min(3.1cqw,15cqh); line-height:1.52; font-weight:650; font-variant-numeric:tabular-nums;}
    [aria-current] {background:#d21e11; color:white; border-radius:50%; font-weight:800;}
    @container (aspect-ratio < 2.6) {
      .title {display:none;}
      .week {border:0; padding:0 6cqw;}
      .date {font-size:6cqw;}
      .days small {font-size:3.5cqw;}
      b {font-size:5.5cqw;}
    }
    @container (max-width:340px) {
      .title {display:none;}
      .week {border:0; padding:0 4cqw; margin:0; gap:2cqh;}
      .date {font-size:min(6cqw,30cqh);}
      .days small {display:none;}
      b {font-size:min(5.5cqw,31cqh);}
    }
    </style>
    <div class="sheet">
      ${print ? '<div class="art"><img alt="Mount Fuji above Lake Kawaguchi"></div>' : ""}
      ${
        footer
          ? `<footer>
        <section class="title"><small>Welcome to</small><strong>Tesserae</strong><div class="caption"></div></section>
        <section class="week"><div class="date"></div><div class="days"></div></section>
      </footer>`
          : ""
      }
    </div>`;
  if (print) {
    shadow.querySelector("img").src = new URL(
      light === "dusk" ? "./static/dusk.png" : "./static/dawn.png",
      import.meta.url
    ).href;
  }
  if (!footer) return;
  const date = ctx.data?.date ? new Date(ctx.data.date + "T12:00:00") : new Date();
  const locale = ctx.locale || "en";
  const format = (day, options) => day.toLocaleDateString(locale, options);
  shadow.querySelector(".date").textContent = format(date, {
    weekday: "long",
    month: "long",
    day: "numeric",
  });
  shadow.querySelector(".caption").textContent =
    opts.label || format(date, { month: "long", year: "numeric" });
  const today = (date.getDay() + 6) % 7;
  const days = shadow.querySelector(".days");
  for (let i = 0; i < 7; i++) {
    const day = new Date(date);
    day.setDate(date.getDate() + i - today);
    const slot = document.createElement("div");
    const label = document.createElement("small");
    label.textContent = format(day, { weekday: "short" });
    const number = document.createElement("b");
    number.textContent = String(day.getDate());
    if (i === today) number.setAttribute("aria-current", "date");
    slot.append(label, number);
    days.append(slot);
  }
}
