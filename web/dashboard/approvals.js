import { board, card, el, empty, link, money, price, quiet, show, stock, sized, when } from "./app.js";
import { ladder } from "./figures.js";

const facts = (rows) => el("dl", { class: "facts" }, rows.map(([name, value]) => el("div", {}, el("dt", { text: name }), el("dd", {}, value))));

function draw(page, desk) {
  const waiting = page.trades.length + page.changes.length + page.posts.length;
  return board(
    el("section", { class: "card wide" },
      waiting
        ? el("div", { class: "row spread" },
            el("div", { class: "stack" }, el("p", { class: "headline", text: `${waiting} waiting for a yes or no` }),
              quiet(desk.controls ? "This page only shows. The buttons are on a separate page that no agent can change. If it says it is locked, use the second link your terminal printed." : "Only the owner can decide.")),
            desk.controls ? el("a", { class: "button", "data-main": true, href: desk.controls, text: "Open the controls" }) : null)
        : empty("compliance", "Nothing waits.", "A trade outside the mandate, a change to the desk's code or a post for AI-Trader would show up here.")),
    page.trades.map((t) => sized(6, el("section", { class: "card", "data-key": `t${t.ticket}` },
      el("header", {}, el("h2", {}, "Buy ", stock(t)), el("p", { text: `Ticket ${t.ticket}, simulated money` })),
      facts([["Shares", t.quantity], ["At most", price(t.entry)], ["Worth", money(t.value)], ["Waits because", t.why], ["Until", when(t.until)],
        ["From", t.cycle ? el("a", { href: link("runs", `#${t.cycle}`), text: t.cycle }) : "you, by hand"]]),
      ladder({ stop: t.stop, target: t.target, average_price: t.entry, price: t.entry })))),
    page.changes.map((c) => sized(6, el("section", { class: "card", "data-key": c.id },
      el("header", {}, el("h2", { text: `Change ${c.id}` }), el("p", { text: "Passed the tests and both reviews" })),
      el("p", {}, el("b", { text: "You asked. " }), c.request), el("p", {}, el("b", { text: "What it does. " }), c.summary),
      el("p", { class: "quiet small", text: c.files.join(", ") })))),
    page.posts.map((p) => sized(6, el("section", { class: "card", "data-key": `p${p.id}` },
      el("header", {}, el("h2", { text: `Post ${p.id}, a ${p.kind}` }), el("p", { text: "Everybody on AI-Trader could read it" })),
      el("blockquote", {}, el("p", { text: p.text }))))));
}

show("approvals", draw);
