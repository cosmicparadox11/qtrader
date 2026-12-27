import { board, card, el, empty, figures, many, quiet, show, table, tag, when } from "./app.js";
import { path } from "./figures.js";

const KINDS = { log_har: "Log-HAR", garch: "GARCH", average: "Log-HAR and GARCH", logistic: "Logistic regression", lightgbm: "LightGBM" };
const TONES = { "in use": "good", "on trial": "active" };
const madeUp = (row) => (row.made_up ? el("span", { class: "made-up", text: "made up" }) : null);
const percent = (value) => (value === null || value === undefined ? "" : `${value > 0 ? "+" : ""}${value.toFixed(1)}%`);

/** Counts only: Upstox does not allow showing the figures themselves to others. */
const collected = (r) => card("Company results", "Collected once a day for later models. Each is kept with the day it was first seen here. No model uses them yet",
  r.companies ? figures([
    ["Companies with results", `${r.companies} of ${r.listed}`, null, r.refused ? `the feed has none for ${r.refused}` : null],
    ["Came out since the start", many(r.dated, "result"), null, "only these can teach a model"],
    ["Quarters with new results", r.quarters, null, "a model needs at least four"],
    ["There on the first look", many(r.undated, "result"), null, "nobody knows since when"],
    ["Figures corrected later", r.corrected, null, "the first figure is kept too"],
    ["Collecting since", when(r.since), null, `last answer ${when(r.last)}`],
  ]) : quiet("Nothing yet. It needs your read-only Upstox token in .env. Then restart the watch."));

function draw(page) {
  const inUse = page.models.filter((m) => m.status === "in use").length;
  const passed = page.experiments.filter((e) => e.passed).length;
  const wide = (node) => (node.classList.add("wide"), node);
  return board(
    wide(card("How a model gets in", "They can inform a trade. They can never open one", path([
      ["Attempt", "The team builds a model from past prices.", page.experiments.length],
      ["Exam", "On years it has never seen it must beat a simple guess.", passed],
      ["Live trial", `It forecasts ${page.trial_days} days ahead of time, and nobody may use it yet.`, page.models.filter((m) => m.status === "on trial").length],
      ["In use", "The desk may read it. It is taken out as soon as it stops helping.", inUse],
    ]), page.experiments.length ? null : empty("ml-engineer", "No model has been tried yet.", "Finding none that passes is a normal result.", "/study"))),
    wide(card("Models", `A new model forecasts for ${page.trial_days} days before the desk may read it. "Better" is its smaller error against a simple baseline, on live forecasts`,
      table(page.models, [
        ["Model", (m) => el("span", {}, el("b", { text: `${m.id}. ${KINDS[m.kind]}` }), madeUp(m))],
        ["Predicts", (m) => m.asks, false, true],
        ["State", (m) => tag(m.status, TONES[m.status])],
        ["Since", (m) => when(m.since)],
        ["Days checked", (m) => m.days || "", true],
        ["Better", (m) => percent(m.skill_pct), true],
        ["Why it ended", (m) => m.why ?? "", false, true],
      ], "None yet."))),
    wide(card("Every attempt", "Each one makes the exam harder for the next, because luck becomes likelier",
      table(page.experiments, [
        ["Attempt", (e) => el("span", {}, el("b", { text: `${e.experiment}. ${KINDS[e.model]}` }), madeUp(e))],
        ["Predicts", (e) => e.asks, false, true],
        ["When", (e) => when(e.at)],
        ["Better", (e) => percent(e.skill_pct), true],
        ["Exam", (e) => tag(e.passed ? "passed" : "failed", e.passed ? "good" : null)],
        ["What failed", (e) => e.failed.join(". "), false, true],
      ], "None yet."))),
    wide(collected(page.results)),
  );
}

show("models", draw);
