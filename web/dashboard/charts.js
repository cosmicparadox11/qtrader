// One line over time, with a crosshair, a tooltip and arrow-key support.
import { el } from "./app.js";

const SVG = "http://www.w3.org/2000/svg";
const PAD = { top: 14, right: 16, bottom: 26, left: 62 };

function shape(tag, options) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(options)) name === "text" ? (node.textContent = value) : node.setAttribute(name, value);
  return node;
}

/** Round steps that cover the range, always with zero among them. */
function steps(low, high) {
  const rough = (high - low) / 4 || 0.01;
  const size = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 2.5, 5, 10].map((n) => n * size).find((n) => n >= rough);
  const found = [];
  for (let n = Math.floor(low / step); n <= Math.ceil(high / step); n += 1) found.push(n * step);
  return { found, digits: Math.max(0, Math.min(3, -Math.floor(Math.log10(step) + 1e-9) + (step / size === 2.5 ? 1 : 0))) };
}

/**
 * points: [{ x: label, y: number, value: text for the tooltip }], in time order.
 * The dashed line is where the desk began, at zero.
 */
export function lineChart(points, { label, unit = "%", height = 240, zero }) {
  const box = el("div", { class: "chart" });
  const tip = el("div", { class: "tip", hidden: true });
  const lows = Math.min(0, ...points.map((p) => p.y));
  const highs = Math.max(0, ...points.map((p) => p.y));
  const axis = steps(lows, highs);
  const [low, high] = [axis.found[0], axis.found.at(-1)];
  let chosen = null;

  function draw() {
    const width = Math.max(box.clientWidth, 280);
    const inner = { w: width - PAD.left - PAD.right, h: height - PAD.top - PAD.bottom };
    const x = (i) => PAD.left + (points.length > 1 ? (i / (points.length - 1)) * inner.w : inner.w / 2);
    const y = (v) => PAD.top + ((high - v) / (high - low || 1)) * inner.h;
    /** Beside the dashed line, wherever the curve is furthest away. */
    function spot() {
      const half = zero.length * 3.6;
      const places = [];
      for (let at = PAD.left + half; at <= width - PAD.right - half; at += 20) {
        const near = points.filter((_, i) => Math.abs(x(i) - at) <= half + 12).map((p) => y(p.y));
        for (const place of [y(0) - 7, y(0) + 17]) {
          const inside = place > PAD.top + 10 && place < height - PAD.bottom - 2;
          if (inside) places.push({ x: at, y: place, room: Math.min(60, ...near.map((n) => Math.abs(n - (place - 4)))) });
        }
      }
      return places.reduce((best, p) => (p.room > best.room ? p : best), { x: width / 2, y: y(0) - 7, room: -1 });
    }
    const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", tabindex: 0, "aria-label": label });
    for (const at of axis.found) {
      const text = `${at > 0 ? "+" : ""}${at.toFixed(axis.digits)}${unit}`;
      svg.append(
        shape("line", { class: "grid", x1: PAD.left, x2: width - PAD.right, y1: y(at), y2: y(at) }),
        shape("text", { x: PAD.left - 10, y: y(at) + 4, "text-anchor": "end", text }),
      );
    }
    const path = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.y).toFixed(1)}`).join("");
    svg.append(
      shape("path", { class: "wash", d: `${path}L${x(points.length - 1)},${y(0)}L${x(0)},${y(0)}Z` }),
      shape("line", { class: "reference", x1: PAD.left, x2: width - PAD.right, y1: y(0), y2: y(0) }),
      shape("text", { ...spot(), "text-anchor": "middle", text: zero }),
      shape("path", { class: "line", d: path }),
      shape("text", { x: PAD.left, y: height - 6, text: points[0].x }),
      shape("text", { x: width - PAD.right, y: height - 6, "text-anchor": "end", text: points.at(-1).x }),
    );
    const hair = shape("line", { class: "hair", y1: PAD.top, y2: height - PAD.bottom, visibility: "hidden" });
    const dot = shape("circle", { class: "dot", r: 5, cx: x(points.length - 1), cy: y(points.at(-1).y) });
    svg.append(hair, dot);

    function pick(i) {
      chosen = Math.max(0, Math.min(points.length - 1, i));
      const point = points[chosen];
      hair.setAttribute("x1", x(chosen));
      hair.setAttribute("x2", x(chosen));
      hair.setAttribute("visibility", "visible");
      dot.setAttribute("cx", x(chosen));
      dot.setAttribute("cy", y(point.y));
      tip.hidden = false;
      tip.replaceChildren(el("b", { text: point.value }), `${point.x}, ${point.y > 0 ? "+" : ""}${point.y.toFixed(2)}${unit}`);
      const left = x(chosen) + 12;
      tip.style.left = `${left + tip.offsetWidth > width ? x(chosen) - tip.offsetWidth - 12 : left}px`;
      tip.style.top = `${PAD.top}px`;
    }
    function leave() {
      chosen = null;
      tip.hidden = true;
      hair.setAttribute("visibility", "hidden");
      dot.setAttribute("cx", x(points.length - 1));
      dot.setAttribute("cy", y(points.at(-1).y));
    }
    svg.addEventListener("pointermove", (event) => {
      const at = event.clientX - svg.getBoundingClientRect().left;
      pick(Math.round(((at - PAD.left) / inner.w) * (points.length - 1)));
    });
    svg.addEventListener("pointerleave", leave);
    svg.addEventListener("blur", leave);
    svg.addEventListener("keydown", (event) => {
      const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!by) return;
      event.preventDefault();
      pick((chosen ?? points.length - 1) + by);
    });
    box.replaceChildren(svg, tip);
  }

  let last = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (box.clientWidth === last) return;
    last = box.clientWidth;
    draw();
  })).observe(box);
  return box;
}

/**
 * Up to three coloured lines, one dashed line to compare with, and a grey band for the usual range.
 * labels: one text per place. lines: [{ name, series: 1, 2, 3 or "rest", values: [number or null] }].
 * band: { name, low: [], high: [] }. Every line has one value per label, all in the same unit.
 */
export function linesChart(labels, lines, { label, unit = "%", height = 300, band } = {}) {
  const box = el("div", { class: "chart" });
  const tip = el("div", { class: "tip", hidden: true });
  const every = [0, ...lines.flatMap((l) => l.values), ...(band ? [...band.low, ...band.high] : [])].filter((v) => v !== null && v !== undefined);
  const axis = steps(Math.min(...every), Math.max(...every));
  const [low, high] = [axis.found[0], axis.found.at(-1)];
  const last = labels.length - 1;
  const text = (v) => `${v > 0 ? "+" : ""}${v.toFixed(2)}${unit}`;
  let chosen = null;

  function draw() {
    const width = Math.max(box.clientWidth, 280);
    const inner = { w: width - PAD.left - PAD.right, h: height - PAD.top - PAD.bottom };
    const x = (i) => PAD.left + (last ? (i / last) * inner.w : inner.w / 2);
    const y = (v) => PAD.top + ((high - v) / (high - low || 1)) * inner.h;
    const place = (v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`;
    const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, height, role: "img", tabindex: 0, "aria-label": label });
    if (band?.low.length > 1) {
      svg.append(shape("path", { class: "band", d: `M${band.high.map(place).join("L")}L${band.low.map((v, i) => place(v, i)).reverse().join("L")}Z` }));
    }
    for (const at of axis.found) {
      svg.append(
        shape("line", { class: Math.abs(at) < 1e-9 ? "zero" : "grid", x1: PAD.left, x2: width - PAD.right, y1: y(at), y2: y(at) }),
        shape("text", { x: PAD.left - 10, y: y(at) + 4, "text-anchor": "end", text: `${at > 0 ? "+" : ""}${at.toFixed(axis.digits)}${unit}` }),
      );
    }
    const dots = lines.map((l) => {
      let open = false;
      const d = l.values.map((v, i) => {
        if (v === null || v === undefined) { open = false; return ""; }
        const step = `${open ? "L" : "M"}${place(v, i)}`;
        open = true;
        return step;
      }).join("");
      const dot = shape("circle", { class: "dot", "data-series": l.series, r: 4.5 });
      svg.append(shape("path", { class: "line", "data-series": l.series, d }));
      return dot;
    });
    const hair = shape("line", { class: "hair", y1: PAD.top, y2: height - PAD.bottom, visibility: "hidden" });
    svg.append(
      shape("text", { x: PAD.left, y: height - 6, text: labels[0] }),
      ...(last ? [shape("text", { x: width - PAD.right, y: height - 6, "text-anchor": "end", text: labels[last] })] : []),
      hair, ...dots,
    );
    const put = (i) => dots.forEach((dot, n) => {
      const v = lines[n].values[i];
      const there = v !== null && v !== undefined;
      dot.setAttribute("visibility", there ? "visible" : "hidden");
      if (there) { dot.setAttribute("cx", x(i)); dot.setAttribute("cy", y(v)); }
    });
    function pick(i) {
      chosen = Math.max(0, Math.min(last, i));
      for (const end of ["x1", "x2"]) hair.setAttribute(end, x(chosen));
      hair.setAttribute("visibility", "visible");
      put(chosen);
      const rows = lines.filter((l) => l.values[chosen] !== null && l.values[chosen] !== undefined)
        .sort((a, b) => b.values[chosen] - a.values[chosen])
        .map((l) => el("span", { class: "of" }, el("i", { "data-series": l.series }), l.name, el("b", { text: text(l.values[chosen]) })));
      tip.hidden = false;
      tip.replaceChildren(el("b", { text: labels[chosen] }), ...rows,
        ...(band ? [el("span", { class: "of" }, `${band.name}: ${text(band.low[chosen])} to ${text(band.high[chosen])}`)] : []));
      const left = x(chosen) + 12;
      tip.style.left = `${Math.max(0, left + tip.offsetWidth > width ? x(chosen) - tip.offsetWidth - 12 : left)}px`;
      tip.style.top = `${PAD.top}px`;
    }
    function leave() {
      chosen = null;
      tip.hidden = true;
      hair.setAttribute("visibility", "hidden");
      put(last);
    }
    put(last);
    svg.addEventListener("pointermove", (event) => {
      const at = event.clientX - svg.getBoundingClientRect().left;
      pick(Math.round(((at - PAD.left) / inner.w) * last));
    });
    svg.addEventListener("pointerleave", leave);
    svg.addEventListener("blur", leave);
    svg.addEventListener("keydown", (event) => {
      const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
      if (!by) return;
      event.preventDefault();
      pick((chosen ?? last) + by);
    });
    box.replaceChildren(svg, tip);
  }

  let known = 0;
  new ResizeObserver(() => requestAnimationFrame(() => {
    if (box.clientWidth === known) return;
    known = box.clientWidth;
    draw();
  })).observe(box);
  const key = el("ul", { class: "key" },
    lines.map((l) => el("li", {}, el("i", { "data-series": l.series }), l.name)),
    band ? el("li", {}, el("i", { "data-wide": true }), band.name) : null);
  return el("div", {}, key, box);
}
