// The public page. It shows what is in record.json and nothing else.
import { lineChart } from "./charts.js";

/** Make an element. Text always goes in as text, never as HTML. */
export function el(tag, options = {}, ...children) {
  const { text, ...rest } = options;
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(rest)) {
    if (value !== null && value !== undefined && value !== false) node.setAttribute(name, value === true ? "" : value);
  }
  if (text !== undefined && text !== null) node.textContent = text;
  node.append(...children.flat().filter((child) => child !== null && child !== undefined));
  return node;
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const day = (text) => `${Number(text.slice(8, 10))} ${MONTHS[Number(text.slice(5, 7)) - 1]} ${text.slice(0, 4)}`;
const percent = (value) => `${Number(value) > 0 ? "+" : ""}${Number(value).toFixed(2)}%`;
const direction = (value) => (Number(value) > 0 ? "up" : Number(value) < 0 ? "down" : null);
const part = (id) => document.getElementById(id);

const figure = (name, value, tone) =>
  el("div", { class: "figure" }, el("dt", { text: name }), el("dd", { class: tone, text: value }));

function heading(title, note) {
  return el("header", {}, el("h2", { text: title }), note ? el("p", { text: note }) : null);
}

function table(rows, columns) {
  const head = el("tr", {}, columns.map(([name, , number]) => el("th", { class: number && "number", text: name })));
  const body = rows.map((row) =>
    el("tr", {}, columns.map(([, cell, number]) => {
      const box = el("td", { class: number && "number" });
      box.append(cell(row));
      return box;
    })));
  return el("div", { class: "scroll" }, el("table", {}, el("thead", {}, head), el("tbody", {}, body)));
}

function record(data) {
  const points = data.curve.map((p) => ({ x: day(p.day), y: Number(p.pct), value: percent(p.pct) }));
  const days = data.curve.toReversed();
  return [
    heading("Record", data.since ? `Since ${day(data.since)}. As of ${day(data.as_of)}` : null),
    el("dl", { class: "lead figures" },
      figure("Gain since the start", percent(data.gain_pct), direction(data.gain_pct)),
      figure("Worst fall from a high", `${data.worst_fall_pct}%`),
      figure("Closed trades", String(data.closed)),
      figure("Won and lost", `${data.won} and ${data.lost}`),
      figure("Open now", String(data.open))),
    points.length > 1
      ? lineChart(points, { label: "Gain since the start, in percent, by day", zero: "Start" })
      : el("p", { class: "quiet", text: "The curve starts after two days of trading." }),
    points.length > 1
      ? el("details", {}, el("summary", { text: "The same as a table" }),
          table(days, [["Day", (p) => day(p.day)], ["Gain since the start", (p) => percent(p.pct), true]]))
      : null,
  ].filter(Boolean);
}

function trades(data) {
  const all = data.closed
    ? table(data.trades, [
        ["Stock", (t) => el("span", {}, el("b", { text: t.symbol }),
          t.made_up ? el("span", { class: "made-up", text: "made up" }) : null)],
        ["Market", (t) => t.market],
        ["Bought", (t) => day(t.bought)],
        ["Sold", (t) => day(t.sold)],
        ["Why it was sold", (t) => t.why_sold],
        ["Result after costs", (t) => el("span", { class: direction(t.result_pct), text: percent(t.result_pct) }), true],
      ])
    : el("p", { class: "quiet", text: "No trade has closed yet." });
  return [heading("Every closed trade", "Winners and losers, newest first"), all];
}

function rules(data) {
  return [
    figure("Most lost if a stop is hit", `${data.rules.most_lost_at_a_stop_pct}% of the money`),
    figure("Most in one stock", `${data.rules.most_in_one_stock_pct}%`),
    figure("Most in one sector", `${data.rules.most_in_one_sector_pct}%`),
    figure("Longest a stock is held", `${data.rules.longest_days_held} trading days`),
  ];
}

async function start() {
  try {
    const reply = await fetch("record.json");
    if (!reply.ok) throw new Error(`the record could not be read (${reply.status})`);
    const data = await reply.json();
    part("record").replaceChildren(...record(data));
    part("trades").replaceChildren(...trades(data));
    part("rules").replaceChildren(...rules(data));
    if (data.made_up) {
      part("paper").textContent = "No real money was used, and stocks marked as made up do not exist. They only test the software.";
    }
  } catch (error) {
    console.error(error);
    part("record").replaceChildren(el("p", { class: "quiet", text: "The record could not be loaded." }));
    part("record").setAttribute("data-old", "");
  }
}
start();
