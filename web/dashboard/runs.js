import { board, card, el, empty, many, nice, read, redraw, show, sized, tag, took, when } from "./app.js";
import { bot } from "./bots.js";

let chosen = null;
const known = new Map();
const TONE = { ready: "good", passed: "good", blocked: "critical", stopped: "warning", needs_decision: "warning", running: "active" };
/** The stages of a cycle, and who works in each. Anything new lands in the last one. */
const STAGES = [
  ["Opening", ["macro", "ceo", "opening", "watchlist"]],
  ["Studying", ["technicals", "fundamentals", "news", "quant", "study", "data"]],
  ["Debate", ["bull", "bear", "research-head"]],
  ["Plan", ["portfolio-manager", "screen"]],
  ["Risk", ["risk", "cro", "compliance", "review", "cio", "approve"]],
  ["Order", ["execution-trader", "place", "trade-ops"]],
];
const ended = (cycle) =>
  cycle.status === "running" ? "running now" : cycle.outcomes.map((o) => `${o.symbol}: ${o.result}`).join(", ") || "no stock was picked";

const about = (s) => [s.confidence === null ? null : `${Math.round(s.confidence * 100)}% sure`, took(s.seconds), s.tries > 1 ? `${s.tries} tries` : null].filter(Boolean).join(", ");

function map(steps) {
  const lanes = STAGES.map(([name, who]) => [name, steps.filter((s) => who.includes(s.name))]);
  const rest = steps.filter((s) => !STAGES.some(([, who]) => who.includes(s.name)));
  if (rest.length) lanes.push(["Other", rest]);
  return el("ol", { class: "lanes" }, lanes.filter(([, all]) => all.length).map(([name, all]) =>
    el("li", {}, el("h3", { text: name }), all.map((s) =>
      el("div", { class: "stop", "data-kind": s.kind, "data-tone": TONE[s.status], title: s.text },
        s.kind === "agent" ? bot(s.name, s.status === "running" ? "working" : s.status === "blocked" ? "look" : "fine") : el("i", { class: "check" }),
        el("span", {}, el("b", { text: s.kind === "agent" ? nice(s.name) : `Check: ${s.name}` }), el("span", { class: "small quiet", text: s.answer ?? s.status.replaceAll("_", " ") })))))));
}

const story = (steps) => el("ol", { class: "steps" }, steps.map((s) =>
  el("li", { "data-kind": s.kind },
    el("div", { class: "head" },
      el("b", { text: s.kind === "code" ? `Check: ${s.name}` : nice(s.name) }),
      s.symbol && s.symbol !== "DESK" ? el("span", { class: "quiet", text: s.symbol }) : null,
      tag(s.answer ?? s.status.replaceAll("_", " "), TONE[s.status]),
      el("span", { class: "quiet small", text: about(s) })),
    el("p", { class: "quiet", text: s.text }))));

function opened(id) {
  const run = known.get(id);
  if (!run) return [el("p", { class: "quiet", text: "Reading the steps." })];
  return [
    card(`How ${id} went`, "Robots answered, square marks are checks by code. Code has the last word", map(run.steps)),
    card("Step by step", many(run.steps.length, "step"), story(run.steps)),
  ];
}

async function fetchRun(id) {
  try {
    known.set(id, (await read(`runs/${encodeURIComponent(id)}`)).page);
  } catch (error) {
    console.error(error);
    return;
  }
  const place = document.querySelector('[data-part="run"]');
  if (place && chosen === id) redraw(place, opened(id));
}

function draw(page) {
  if (!page.cycles.length) {
    return board(el("section", { class: "card wide" }, empty("ceo", "No trading cycle has run yet.", "In a cycle the whole desk studies one stock, argues about it and decides. Choose a stock under Research, or let the CEO choose.", "/cycle")));
  }
  const wanted = decodeURIComponent(location.hash.slice(1));
  if (page.cycles.some((c) => c.id === wanted)) chosen = wanted;
  if (!page.cycles.some((c) => c.id === chosen)) chosen = page.cycles[0].id;
  fetchRun(chosen);
  const list = page.cycles.map((c) =>
    el("button", { class: "cycle", type: "button", "data-key": c.id, "aria-pressed": String(c.id === chosen), onclick: () => {
      history.replaceState(null, "", `${location.pathname}${location.search}#${c.id}`);
      for (const other of document.querySelectorAll(".cycle")) other.setAttribute("aria-pressed", String(other.dataset.key === c.id));
      chosen = c.id;
      redraw(document.querySelector('[data-part="run"]'), opened(c.id));
      fetchRun(c.id);
    } },
      el("span", { class: "row spread" }, el("b", { text: c.id }), el("span", { class: "quiet small", text: when(c.started_at) })),
      el("span", { text: ended(c) }), c.reason ? el("span", { class: "quiet small", text: c.reason }) : null));
  return board(
    sized(3, card("Trading cycles", `${page.cycles.length} latest`, el("div", { class: "cycles" }, list))),
    sized(9, el("div", { class: "stack loose", "data-part": "run", "data-key": "run" }, opened(chosen)), { "data-plain": true }));
}

show("runs", draw);
