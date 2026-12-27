import { board, card, el, percent, show, stock, table, tag, when } from "./app.js";

const TONE = { released: "good", "waiting for you": "warning", "waiting for the market to close": "active", refused: "critical", stopped: "critical", "rolled back": "warning" };

function draw(page, desk) {
  const audit = page.audit.broken_at === null
    ? tag(`intact, ${page.audit.events} events`, "good")
    : tag(`broken from event ${page.audit.broken_at}`, "critical");
  const test = page.forward_test;
  return board([
    [
      card("Health", null, table([
        ["The watch", desk.watch_running ? tag("running", "good") : tag("not running", "critical"),
          when(page.services.find((s) => s.name === "watch")?.last_seen)],
        ["The audit trail", audit, when(page.audit.last)],
      ], [
        ["Part", (r) => r[0]],
        ["State", (r) => r[1]],
        ["Last seen", (r) => r[2]],
      ])),
      card("Prices", null, table(page.prices, [
        ["Stock", stock],
        ["Daily prices until", (p) => (p.until ? when(p.until, false) : "none")],
        ["Last live price", (p) => when(p.live_at)],
      ], "No stock is stored yet.")),
    ].map((node) => (node.setAttribute("data-size", 6), node)),
    card("Forward test", "The desk on its own, on paper, against simply holding the market. After costs", test ? el("div", {},
      el("p", { text: `${test.weeks} of ${test.weeks_needed} weeks, ${test.groups[0].trades} of ${test.closed_needed} closed trades${test.stopped_at ? ", stopped" : ""}. Result: ${test.verdict}. Models: ${test.models}.` }),
      table([
        ["The desk", test.desk_pct, test.desk_worst_fall_pct],
        [`Holding ${test.fund}`, test.fund_pct, test.fund_worst_fall_pct],
      ], [
        ["", (r) => r[0]],
        ["Gain", (r) => percent(r[1]), true],
        ["Worst fall", (r) => `${r[2]}%`, true],
      ]),
      table(test.groups, [
        ["Trades", (g) => g.name],
        ["Closed", (g) => g.trades, true],
        ["Won", (g) => g.won, true],
        ["Average result", (g) => (g.average_pct === null ? "" : percent(g.average_pct)), true],
        ["True average is likely between", (g) => (g.low_pct === null ? "" : `${g.low_pct}% and ${g.high_pct}%`), true],
      ])) : el("p", { text: "Not started. Start it in a terminal: uv run python -m qtrader scorecard --start" })),
    card("Before real money", `${page.ready.done} of ${page.ready.parts.length} points are done. The desk trades on paper, and it has no switch for real money`, table([
      ...page.ready.parts,
      ...page.ready.yours.map((p) => ({ ...p, seen: "code cannot see this", yours: true })),
    ], [
      ["Needed", (p) => p.what, false, true],
      ["So far", (p) => p.seen, false, true],
      ["State", (p) => (p.yours ? tag("yours to settle", "warning") : p.done ? tag("done", "good") : tag("not yet", "active"))],
      ["Note", (p) => p.note, false, true],
    ])),
    card("Incidents", "Times when our books and the broker's differed. Trading stops until you resume", table(page.incidents, [
      ["Number", (i) => i.id],
      ["Opened", (i) => when(i.opened_at)],
      ["What differed", (i) => i.what, false, true],
      ["Cause", (i) => (i.cause ? tag(i.cause, i.cause === "not found" ? "warning" : "active") : tag("not explained yet", "critical"))],
      ["Explanation", (i) => i.explanation ?? "", false, true],
      ["Ended", (i) => (i.ended_at ? when(i.ended_at) : tag("trading is halted", "critical"))],
    ], "None. The books have always agreed.")),
    card("Changes by the tech team", "Ask for one with /change in the desk folder", table(page.changes, [
      ["Change", (c) => c.id],
      ["You asked", (c) => c.request, false, true],
      ["State", (c) => tag(c.status, TONE[c.status] ?? "active")],
      ["What happened", (c) => c.problem ?? c.summary ?? "", false, true],
      ["Released", (c) => (c.released_at ? `${when(c.released_at)}, by ${c.released_by === "person" ? "you" : "the team"}` : "")],
    ], "None yet.")),
    card("Latest events", "From the audit trail, which can only grow", el("details", {},
      el("summary", { text: "Show" }),
      table(page.events, [
        ["Number", (e) => e.id],
        ["Time", (e) => when(e.at)],
        ["Who", (e) => e.who],
        ["What", (e) => e.what],
      ]))),
  ].map((node) => (node.classList?.add("wide"), node)));
}

show("operations", draw);
