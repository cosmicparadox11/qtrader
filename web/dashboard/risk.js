import { board, card, el, money, quiet, show, sized, table, tag, when } from "./app.js";
import { meter } from "./figures.js";

function draw(page) {
  return board(
    sized(8, card("Limits in use", "Code enforces these. No agent can change them", el("div", { class: "meters" },
      page.meters.map((m) => meter(m.name, Number(m.used), Number(m.limit), { unit: m.unit, note: m.note, digits: m.unit ? 2 : 0 }))))),
    sized(4, card("Other limits", "Set in config/risk.yaml and config/mandate.yaml", table(page.rules, [
      ["Rule", (r) => r.name], ["Limit", (r) => r.value ?? money(r.amount), true]]))),
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "What stands between an agent and an order" })),
      el("ol", { class: "path" }, [
        ["The agents propose", "None of them has a broker key or a tool that sends an order."],
        ["The risk officer", "Can shrink a trade or refuse it, and can never enlarge it."],
        ["Code checks", "Size, loss, sector, daily loss and price age, each against the limits above."],
        ["Your mandate", "Whatever is outside it waits for your yes or no."],
        ["The watch", "Checks everything once more, sends the order and guards the stop."],
      ].map(([name, text]) => el("li", { "data-on": true }, el("b", { text: name }), el("p", { class: "quiet small", text }))))),
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Halts" }), el("p", { text: "Every time new trades were stopped" })),
      page.halts.length ? table(page.halts, [
        ["State", (h) => (h.active ? tag("in force", "critical") : tag("ended"))],
        ["Kind", (h) => h.kind],
        ["Why", (h) => h.reason, false, true],
        ["Began", (h) => when(h.began_at)],
        ["Ends", (h) => (h.ended_at ? when(h.ended_at) : "when you end it")],
      ]) : quiet("Trading has never been halted.")));
}

show("risk", draw);
