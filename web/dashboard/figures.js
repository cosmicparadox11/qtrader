// The site's infographics. Each one shows figures the server sent and works none out that it did not get.
import { direction, el, keep, money, percent, price, quiet, svg, when } from "./app.js";

const wide = (node, share) => {
  node.style.width = `${Math.max(0, Math.min(1, share)) * 100}%`;
  return node;
};
const at = (node, share) => {
  node.style.left = `${Math.max(0, Math.min(1, share)) * 100}%`;
  return node;
};

/** One whole in parts, each with its name and amount below. parts: [[name, value, colour number]]. */
export function split(parts, whole) {
  const real = parts.filter(([, value]) => value > 0);
  return el("div", { class: "split" },
    el("div", { class: "split-bar", "aria-hidden": "true" }, real.map(([name, value, colour]) =>
      wide(el("i", { "data-series": colour, title: `${name}: ${money(value)}` }), value / whole))),
    el("ul", { class: "legend" }, real.map(([name, value, colour]) =>
      el("li", {}, el("i", { "data-series": colour }), el("span", { text: name }), el("b", { text: money(value) }),
        el("span", { class: "quiet", text: `${((value / whole) * 100).toFixed(1)}%` })))));
}

/** Where a stock stands between the price it is sold at with a loss and the one it is sold at with a gain. */
export function ladder(p) {
  const [stop, bought, now, target] = [p.stop, p.average_price, p.price, p.target].map(Number);
  const low = Math.min(stop, now), high = Math.max(target, now);
  const place = (value) => (value - low) / (high - low || 1);
  const band = el("i", { class: "band", "data-way": now >= bought ? "up" : "down" });
  at(band, place(Math.min(now, bought)));
  wide(band, Math.abs(place(now) - place(bought)));
  return el("div", { class: "ladder", role: "img", "aria-label": `Stop ${price(stop)}, bought at ${price(bought)}, now ${price(now)}, target ${price(target)}` },
    el("div", { class: "rail" }, band, at(el("i", { class: "tick" }), place(bought)), at(el("i", { class: "now" }), place(now))),
    el("div", { class: "ends" },
      el("span", {}, el("b", { text: price(stop) }), el("span", { class: "quiet", text: "stop, sells here" })),
      el("span", { class: "middle" }, el("b", { "data-ticks": true, text: price(now) }), el("span", { class: "quiet", text: `now. Bought at ${price(bought)}` })),
      el("span", { class: "right" }, el("b", { text: price(target) }), el("span", { class: "quiet", text: "target, sells here" }))));
}

/** How many are left after each step. steps: [{step, stocks}]. */
export function funnel(steps) {
  const most = Math.max(1, ...steps.map((s) => s.stocks));
  return el("ol", { class: "funnel" }, steps.map((s, i) =>
    el("li", {}, el("span", { class: "step", text: s.step }), wide(el("i", { "data-step": Math.min(i, 5) }), Math.max(s.stocks / most, 0.012)), el("b", { text: s.stocks }))));
}

/** Bars to the right for gains and to the left for losses, on one line. rows: [{name, value, note, title}]. */
export function sides(rows, { unit = "%", label }) {
  const most = Math.max(0.01, ...rows.map((r) => Math.abs(r.value)));
  return el("ul", { class: "sides", "aria-label": label }, rows.map((r) => {
    const bar = el("i", { "data-way": direction(r.value) || "level" });
    bar.style.width = `${(Math.abs(r.value) / most) * 50}%`;
    bar.style[r.value < 0 ? "right" : "left"] = "50%";
    return el("li", { title: r.title }, el("span", { class: "name", text: r.name }), el("span", { class: "track" }, bar),
      el("b", { class: "number", text: `${r.value > 0 ? "+" : ""}${r.value.toFixed(2)}${unit}` }), r.note ? el("span", { class: "quiet small", text: r.note }) : el("span"));
  }));
}

/** A limit and how much of it is used. */
export function meter(name, used, limit, { unit = "", note = "", digits = 0 } = {}) {
  const share = limit ? used / limit : 0;
  const tone = share >= 1 ? "critical" : share >= 0.75 ? "warning" : null;
  const word = { critical: "at the limit", warning: "close to the limit" }[tone];
  return el("div", { class: "meter", "data-tone": tone },
    el("span", {}, el("b", { text: name }), " ", el("span", { class: "quiet small", text: [note, word].filter(Boolean).join(", ") })),
    el("span", { class: "number", text: `${used.toFixed(digits)}${unit} of ${limit}${unit}` }),
    el("div", { class: "bar-track", role: "meter", "aria-label": name, "aria-valuemin": 0, "aria-valuemax": limit, "aria-valuenow": Math.min(used, limit), "aria-valuetext": `${used} of ${limit}` }, wide(el("i"), share)));
}

/** The past prices of one stock with its stop, purchase and target drawn in. */
export function past(p) {
  const values = p.past.map((d) => Number(d.close));
  if (values.length < 2) return null;
  const marks = [["target", Number(p.target)], ["bought", Number(p.average_price)], ["stop", Number(p.stop)]];
  const all = [...values, ...marks.map(([, v]) => v)];
  const low = Math.min(...all), high = Math.max(...all);
  const [w, h] = [600, 150];
  const x = (i) => (i / (values.length - 1)) * w;
  const y = (v) => 8 + ((high - v) / (high - low || 1)) * (h - 16);
  const path = values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join("");
  return el("figure", { class: "past" },
    keep(svg("svg", { viewBox: `0 0 ${w} ${h}`, preserveAspectRatio: "none", role: "img", "aria-label": `Closing prices of ${p.symbol} from ${when(p.past[0].day)} to ${when(p.past.at(-1).day)}` },
      marks.map(([name, v]) => svg("line", { class: `mark-${name}`, x1: 0, x2: w, y1: y(v), y2: y(v) })),
      svg("path", { class: "line", d: path })), [values, marks]),
    el("figcaption", { class: "quiet small", text: `Closing prices, ${when(p.past[0].day)} to ${when(p.past.at(-1).day)}. Lines from above: target, purchase, stop.` }));
}

/** The market's day as one line, with a mark where it is now. */
export function dayLine(day, now) {
  const minutes = (text) => Number(text.slice(0, 2)) * 60 + Number(text.slice(3, 5));
  const from = Math.floor(minutes(day.sessions[0].start) / 60) * 60 - 60;
  const to = Math.ceil(minutes(day.sessions.at(-1).end) / 60) * 60 + 60;
  const place = (m) => (m - from) / (to - from);
  const present = minutes(now.slice(11, 16));
  const names = { regular: "Trading", "pre open": "Before the opening", "closing auction": "Closing auction", "post close": "After the close" };
  return el("div", { class: "day", "data-shut": !day.trading },
    el("div", { class: "day-rail" }, day.sessions.map((s) => {
      const part = el("i", { "data-session": s.name, title: `${names[s.name] ?? s.name}: ${s.start} to ${s.end}` });
      at(part, place(minutes(s.start)));
      return wide(part, place(minutes(s.end)) - place(minutes(s.start)));
    }), present > from && present < to ? at(el("i", { class: "now" }), place(present)) : null),
    el("ul", { class: "day-names small" }, day.sessions.map((s) => el("li", {}, el("i", { "data-session": s.name }), `${names[s.name] ?? s.name} ${s.start} to ${s.end}`))));
}

/** The steps something goes through, and how many are at each. steps: [[name, text, count]]. */
export const path = (steps) =>
  el("ol", { class: "path" }, steps.map(([name, text, count]) =>
    el("li", { "data-on": count > 0 }, el("b", { text: name }), count === undefined ? null : el("span", { class: "count", text: count }), el("p", { class: "quiet small", text }))));

/**
 * Every stock as a dot. The ones that stand out are in colour and drawn last, the rest are grey.
 * points: [{x, y, on, name, text, act}]
 */
export function dots(points, { across, up, label }) {
  if (points.length < 2) return quiet("There are too few stocks to compare.");
  const box = el("div", { class: "chart dots" });
  const tip = el("div", { class: "tip", hidden: true });
  const pad = { l: 56, r: 16, t: 12, b: 40 };
  /** A few far outliers would squeeze everyone else together, so they sit on the edge and say so. */
  const span = (values) => {
    const sorted = [...values].sort((a, b) => a - b);
    const cut = (share) => sorted[Math.round(share * (sorted.length - 1))];
    return sorted.length < 30 ? [sorted[0], sorted.at(-1)] : [cut(0.01), cut(0.99)];
  };
  const round = (value, digits = 0) => Number(value.toFixed(digits));
  function draw() {
    const w = Math.max(box.clientWidth, 280), h = Math.min(460, Math.max(300, w * 0.45));
    const [x0, x1] = span(points.map((p) => p.x)), [y0, y1] = span(points.map((p) => p.y));
    const inside = (v, a, b) => Math.max(a, Math.min(b, v));
    const x = (v) => pad.l + 8 + ((inside(v, x0, x1) - x0) / (x1 - x0 || 1)) * (w - pad.l - pad.r - 16);
    const y = (v) => pad.t + 8 + ((y1 - inside(v, y0, y1)) / (y1 - y0 || 1)) * (h - pad.t - pad.b - 16);
    const picture = svg("svg", { viewBox: `0 0 ${w} ${h}`, height: h, role: "img", "aria-label": label });
    for (let i = 0; i <= 4; i += 1) {
      const vx = x0 + ((x1 - x0) * i) / 4, vy = y0 + ((y1 - y0) * i) / 4;
      picture.append(
        svg("line", { class: "grid", x1: pad.l, x2: w - pad.r, y1: y(vy), y2: y(vy) }),
        svg("text", { x: pad.l - 8, y: y(vy) + 4, "text-anchor": "end", text: `${round(vy)}%` }),
        svg("text", { x: x(vx), y: h - 22, "text-anchor": "middle", text: `${round(vx, 1)}%` }));
    }
    if (y0 < 0 && y1 > 0) picture.append(svg("line", { class: "reference", x1: pad.l, x2: w - pad.r, y1: y(0), y2: y(0) }));
    picture.append(svg("text", { x: w - pad.r, y: h - 4, "text-anchor": "end", text: across }));
    for (const p of [...points].sort((a, b) => a.on - b.on)) {
      const spot = svg("circle", { class: p.on ? "on" : "off", cx: x(p.x), cy: y(p.y), r: p.on ? 6 : 4 });
      picture.append(spot);
      if (p.on && points.filter((q) => q.on).length <= 14) {
        const left = x(p.x) > w - 110;
        picture.append(svg("text", { class: "name", x: x(p.x) + (left ? -10 : 10), y: y(p.y) + 4, "text-anchor": left ? "end" : "start", text: p.name }));
      }
    }
    const near = (event) => {
      const area = picture.getBoundingClientRect();
      const [mx, my] = [event.clientX - area.left, event.clientY - area.top];
      const far = (p) => Math.hypot(x(p.x) - mx, y(p.y) - my);
      const best = points.reduce((a, b) => (far(b) < far(a) ? b : a));
      return far(best) < 28 ? best : null;
    };
    picture.addEventListener("pointermove", (event) => {
      const p = near(event);
      tip.hidden = !p;
      picture.classList.toggle("hit", Boolean(p?.act));
      if (!p) return;
      tip.replaceChildren(el("b", { text: p.name }), ...p.text.map((t) => el("div", { text: t })));
      const left = x(p.x) + 14;
      tip.style.left = `${left + tip.offsetWidth > w ? x(p.x) - tip.offsetWidth - 14 : left}px`;
      tip.style.top = `${Math.max(0, Math.min(h - tip.offsetHeight, y(p.y) - 20))}px`;
    });
    picture.addEventListener("pointerleave", () => { tip.hidden = true; });
    picture.addEventListener("click", (event) => near(event)?.act?.());
    box.replaceChildren(el("p", { class: "axis small quiet", text: up }), picture, tip);
  }
  let last = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (box.clientWidth === last) return;
    last = box.clientWidth;
    draw();
  })).observe(box);
  return keep(box, points.map((p) => [p.name, p.x, p.y, p.on]));
}

export { at, wide, percent };
