import { board, card, direction, el, empty, figures, keep, link, many, money, nice, percent, pile, quiet, show, signed, sized, stock, table, when } from "./app.js";
import { bot } from "./bots.js";
import { lineChart } from "./charts.js";
import { concerns, mood, opened, people, report, state } from "./company.js";
import { dayLine, funnel, ladder, split } from "./figures.js";

let opening = null; // whose report is open

function curve(page) {
  if (page.curve.length < 2) return quiet("The curve starts once the watch has run for a while.");
  const start = Number(page.start);
  const points = page.curve.map((p) => ({ x: when(p.at), y: (Number(p.equity) / start - 1) * 100, value: money(p.equity) }));
  return el("div", { class: "stack" },
    keep(lineChart(points, { label: "Worth since the start, in percent", zero: `start, ${money(start)}`, height: innerWidth > 2100 ? 440 : 260 }), points),
    el("details", {}, el("summary", { text: "Show as a table" }),
      table([...page.curve].reverse(), [
        ["Time", (p) => when(p.at)],
        ["Worth", (p) => money(p.equity), true],
        ["Since the start", (p) => percent((Number(p.equity) / start - 1) * 100), true],
      ])));
}

function hero(page, desk) {
  const boss = page.briefs[desk.viewer.role] ?? page.briefs.ceo;
  const waits = boss?.concerns.filter((c) => c.level === "you").length ?? 0;
  const name = desk.viewer.role === "you" ? "ceo" : desk.viewer.role;
  const m = page.money;
  return el("section", { class: "card hero-card", "data-size": m ? 5 : 12 },
    el("div", { class: "hero-top" }, bot(name, mood(boss)),
      el("p", { class: "speech" }, el("b", { text: `${nice(name)}: ` }), `${boss?.headline ?? "I am collecting the first reports"}. `,
        waits ? `${many(waits, "thing needs", "things need")} you.` : "Nothing needs you right now.")),
    m && el("div", {}, el("p", { class: "equity-name", text: "Equity" }), el("p", { class: "hero", "data-ticks": true, text: money(m.equity) })),
    m && el("dl", { class: "hero-figures" },
      el("div", {}, el("dt", { text: "Since the start" }), el("dd", { text: `${signed(m.gain)} (${percent(m.gain_pct)})` })),
      el("div", {}, el("dt", { text: "Today" }), el("dd", { text: `${signed(m.today)} (${percent(m.today_pct)})` })),
      el("div", {}, el("dt", { text: "Asks you before each trade" }), el("dd", { text: m.asks_first ? "yes" : "only outside your mandate" }))));
}

function needs(page, desk) {
  const own = page.briefs[desk.viewer.role];
  const list = own ? own.concerns : (page.briefs.ceo?.concerns ?? []).filter((c) => c.level === "you");
  const rest = own ? 0 : (page.briefs.ceo?.concerns.length ?? 0) - list.length;
  return sized(4, card(own ? "What your team tells you" : "Needs you", own ? null : "Only what nobody else may decide",
    concerns(list) ?? empty("ceo", "Nothing.", "Whatever only you can decide shows up here by itself."),
    rest ? el("p", {}, el("button", { class: "button", type: "button", onclick: () => choose("ceo"), text: `${many(rest, "smaller thing")} the CEO is watching` })) : null,
    desk.controls && desk.waiting ? el("p", {}, el("a", { class: "button", "data-main": true, href: link("approvals"), text: `Decide on ${many(desk.waiting, "waiting thing")}` })) : null));
}

let choose = () => {};

function reports(page, desk) {
  const all = people(page.company);
  const top = all.has(desk.viewer.role) ? desk.viewer.role : "ceo";
  if (!page.briefs[opening]) opening = null;
  const shown = all.get(opening ?? top);
  choose = (role) => {
    opening = role === top ? null : role;
    window.dispatchEvent(new Event("reports"));
  };
  const trail = [];
  for (let at = shown; at; at = at.role === top ? null : all.get(at.boss)) trail.unshift(at);
  const steps = el("p", { class: "trail" }, trail.map((p, i) => [i ? " › " : null,
    el("button", { type: "button", "aria-current": p === shown && "true", onclick: () => choose(p.role), text: nice(p.role) })]));
  return el("section", { class: "card wide", "data-part": "reports" },
    el("header", {}, el("h2", { text: "Reports" }), el("p", { text: `Collected ${when(page.collected_at)}. Each manager hears only from the people directly below, and passes on what matters` })),
    steps,
    el("div", { class: "reporting" },
      el("article", { class: "speaker", "data-key": shown.role, "data-dept": shown.department },
        el("div", { class: "who" }, bot(shown.role, mood(page.briefs[shown.role])),
          el("div", {}, el("h3", { text: nice(shown.role) }), el("p", { class: "quiet small", text: shown.title }), state(page.briefs[shown.role]))),
        opened(shown, page.briefs[shown.role])),
      shown.below.length
        ? el("div", { class: "reports" }, shown.below.map((p) => report(p, page.briefs[p.role], () => choose(p.role))))
        : el("p", { class: "quiet", text: "Nobody reports to this robot." })));
}

let last = null;
addEventListener("reports", () => {
  const old = document.querySelector('[data-part="reports"]');
  if (old && last) old.replaceWith(reports(...last));
});

function wealth(m) {
  const held = m.positions.reduce((sum, p) => sum + Number(p.value), 0);
  return sized(4, card("Where the money is", m.asks_first ? "You approve every trade" : `Your mandate runs until ${when(m.mandate_until)}`,
    m.books_open ? split([["Cash", Number(m.cash), 1], ["Shares", held, 3]], Number(m.equity)) : quiet("The books open when the watch first runs.")));
}

function open(m) {
  return sized(m.positions.length > 1 ? 8 : 4, card("Open trades", m.positions.length ? "Where each stands between its stop and its target" : null,
    m.positions.length
      ? el("div", { class: "holdings" }, m.positions.map((p) =>
          el("div", { class: "holding", "data-key": `t${p.ticket}` },
            el("div", { class: "row" }, stock(p), el("span", { class: direction(p.gain), "data-ticks": true, text: `${signed(p.gain)} (${percent(p.gain_pct)})` })),
            ladder(p))))
      : empty("portfolio-manager", "No shares held.", "Ask the research team for ideas first. A trade appears here as soon as it is bought.", "/research"),
    el("p", {}, el("a", { href: link("trades"), text: "All trades" }))));
}

function draw(page, desk) {
  last = [page, desk];
  const m = page.money;
  const several = m && m.positions.length > 1;
  const from = page.funnel && sized(4, card("From the market to an idea", "Stocks left after each step of the last scan",
    page.funnel[0].stocks ? funnel(page.funnel) : empty("stock-scout", "Not scanned yet.", "The watch scans the market by itself after each close."),
    el("p", {}, el("a", { href: link("research"), text: "See the research" }))));
  const day = card("The market's day", page.day.trading ? desk.market : `Shut today: ${page.day.why_shut}`, dayLine(page.day, desk.now),
    figures([["Now", desk.session === "regular" ? "open" : desk.session], ["Next opening", when(desk.next_open)]]));
  return board(
    hero(page, desk),
    m && sized(7, card("Worth over time", "After costs. Simulated money", curve(m))),
    needs(page, desk),
    pile(4, m && wealth(m), day),
    several ? open(m) : pile(4, m && open(m), from),
    several && from,
    reports(page, desk));
}

show("overview", draw);
