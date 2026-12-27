import { board, card, chip, direction, el, empty, figures, link, many, money, percent, pile, price, show, signed, sized, stock, table, tag, when } from "./app.js";
import { ladder, past, path, sides } from "./figures.js";

const SOLD = { stop: "its stop", target: "its target", time: "the time limit", person: "your request" };
const WHY = { entry: "to buy", stop: "its stop", target: "its target", time: "the time limit", person: "your request" };
const TONE = { filled: "good", open: "active", ready: "active", sending: "active", refused: "critical", cancelled: null, expired: null };
const by = (who) => (who === "person" ? "you" : who === "mandate" ? "your mandate" : "nobody yet");
const cycle = (id) => (id ? el("a", { href: link("runs", `#${id}`), text: id }) : "you, by hand");

/** What changed since the purchase, and what the last second look says. It is advice, so it has no button. */
function secondLook(p) {
  const look = p.second_look;
  if (!look) return null;
  const { advice, changed } = look;
  if (look.problem) return el("p", { class: "quiet small", text: `It could not be checked for changes: ${look.problem}` });
  if (!changed.length && !advice) return el("p", { class: "quiet small", text: "Nothing has changed since it was bought." });
  return el("div", { class: "look" },
    changed.length ? el("div", {}, el("b", { text: "What changed since it was bought" }), el("ul", {}, ...changed.map((text) => el("li", { text })))) : null,
    advice ? el("p", {}, tag(advice.decision === "sell" ? "second look: sell" : "second look: keep", advice.decision === "sell" ? "warning" : "good"), ` ${advice.why} Wrong if: ${advice.wrong_if} `, el("span", { class: "quiet small", text: `Said ${when(advice.at)}. Only you can sell early.` })) : null,
    look.not_looked_at.length ? el("p", { class: "quiet small", text: "Nobody has looked at this yet. Type /review in the desk window." }) : null);
}

function holding(p) {
  return sized(6, el("section", { class: "card trade", "data-key": `t${p.ticket}` },
    el("header", {}, el("h2", {}, stock(p), " ", el("span", { class: "quiet", text: p.name })), chip(p.sector)),
    figures([
      ["Gain now", signed(p.gain), direction(p.gain), percent(p.gain_pct)],
      ["Worth", money(p.value), null, many(p.held, "share")],
      ["If it hits the stop", signed(p.at_stop), direction(p.at_stop), "before costs"],
      ["If it hits the target", signed(p.at_target), direction(p.at_target), "before costs"],
    ]),
    ladder(p), past(p), secondLook(p),
    el("p", { class: "quiet small" }, "Planned in ", cycle(p.cycle), `, approved by ${by(p.approved_by)}, bought ${when(p.bought_at)}. Sold after ${p.most_sessions} sessions at the latest.`)));
}

function results(closed) {
  const won = closed.filter((c) => Number(c.result) > 0);
  const sum = closed.reduce((total, c) => total + Number(c.result), 0);
  const all = closed.map((c) => Number(c.result_pct));
  return figures([
    ["Closed trades", closed.length],
    ["Won", won.length, null, `${Math.round((won.length / closed.length) * 100)}% of them`],
    ["Earned in all", signed(sum), direction(sum), "after costs"],
    ["Each on average", percent(all.reduce((a, b) => a + b, 0) / all.length)],
    ["Best", percent(Math.max(...all)), direction(Math.max(...all))],
    ["Worst", percent(Math.min(...all)), direction(Math.min(...all))],
  ]);
}

function draw(page) {
  const n = (name) => page.plans[name] ?? 0;
  const { closed } = page;
  return board(
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "The life of a trade" }), el("p", { text: "How many are at each step now" })),
      path([
        ["Planned", "The portfolio manager fixes the price, the stop and the target. The risk officer can shrink it or say no."],
        ["Waiting for you", "Only when it is outside your mandate, or when you want to be asked each time.", n("waiting person")],
        ["Approved", "Signed. The watch checks every limit once more and sends the order.", n("approved")],
        ["Open", "The watch guards the stop every few seconds while the market is open.", n("open")],
        ["Closed", "Sold at its stop, its target or the time limit. The coach learns from it.", n("closed")],
      ]),
      el("p", { class: "quiet small", text: `${n("refused")} refused, ${n("expired")} expired and ${n("cancelled")} cancelled before they were bought. Costs so far: ${money(page.costs)}.` })),
    page.positions.map(holding),
    !page.positions.length && el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Open trades" })),
      empty("execution-trader", "No shares held.", "The desk buys only after research, a debate, a risk review and every check by code. Start with ideas, then choose one.", "/research")),
    closed.length ? pile(6, card("What closed trades earned", "The whole record, losses included", results(closed)), card("Each closed trade", "In percent of what it cost, newest first",
      sides(closed.slice(0, 14).map((c) => ({ name: c.symbol, value: Number(c.result_pct), note: `sold ${when(c.closed_at, false)} at ${SOLD[c.sold_because] ?? "an unknown reason"}` })), { label: "Result of each closed trade" }))) : null,
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Closed trades" }), el("p", { text: "Result after all costs" })),
      table(closed, [
        ["Stock", stock],
        ["Planned in", (c) => cycle(c.cycle)],
        ["Approved by", (c) => by(c.approved_by)],
        ["Bought", (c) => when(c.bought_at)],
        ["Sold", (c) => when(c.closed_at)],
        ["Sold because of", (c) => SOLD[c.sold_because] ?? ""],
        ["Result", (c) => el("span", { class: direction(c.result), text: signed(c.result) }), true],
        ["In percent", (c) => el("span", { class: direction(c.result), text: percent(c.result_pct) }), true],
      ], "None yet.")),
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Orders" }), el("p", { text: "Sent by the watch, never by an agent. Filled by the paper broker" })),
      table(page.orders, [
        ["Order", (o) => o.id],
        ["Stock", stock],
        ["What", (o) => `${o.side} ${o.quantity}`],
        ["Because of", (o) => WHY[o.purpose]],
        ["Limit", (o) => price(o.limit), true],
        ["Filled at", (o) => (o.price ? price(o.price) : ""), true],
        ["Costs", (o) => (o.charges ? price(o.charges) : ""), true],
        ["State", (o) => tag(o.status, TONE[o.status])],
        ["When", (o) => when(o.at)],
        ["Problem", (o) => o.problem ?? "", false, true],
      ], "None yet.")));
}

show("trades", draw);
