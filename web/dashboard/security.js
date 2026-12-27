import { board, card, chip, el, empty, figures, many, nice, quiet, show, sized, table, tag, when } from "./app.js";
import { bot } from "./bots.js";

const PASSED = new Map([[true, ["passed", "good"]], [false, ["needs a look", "critical"]], [null, ["not checked", "warning"]]]);
const SEVERITY = { high: "critical", medium: "warning", low: "active" };
const AT_THE_DOOR = { "signed in": "good", "wrong key": "critical", "above rank": "warning", "pass made": "active", "pass ended": null };
const LABEL = { overview: "Home", agents: "Company", runs: "Decisions", operations: "Systems" };
const label = (name) => LABEL[name] ?? nice(name);

function audit(a) {
  if (!a) return empty("security-auditor", "No audit yet.", "Code checks the desk first, then two agents look for weak spots and try to prove each other wrong.", "/security");
  const count = (what) => a.checks.filter((c) => c.passed === what).length;
  return el("div", { class: "stack loose" },
    figures([["Checks passed", count(true), null, `of ${a.checks.length}`], ["Need a look", count(false), count(false) ? "down" : null], ["Not checked", count(null)], ["Weak spots", a.findings.length, a.findings.length ? "down" : null]]),
    el("p", { text: `${a.id}, ${when(a.at)}. ${a.summary}` }),
    el("ul", { class: "checks" }, a.checks.map((c) => el("li", {}, tag(...PASSED.get(c.passed)), el("span", {}, el("b", { text: c.check }), el("span", { class: "quiet small", text: c.seen }))))),
    quiet(a.limits));
}

function draw(page, desk) {
  const names = [...new Set(page.ranks.flatMap((r) => r.pages))];
  const turned = page.door.filter((e) => ["wrong key", "above rank"].includes(e.what)).length;
  return board(
    sized(8, card("The last audit", "By the security team. It attacks nothing", audit(page.audit))),
    sized(4, card("The door", "Everybody who came to this website, from the audit trail",
      el("div", { class: "round" }, bot("security-engineer", turned ? "look" : "fine"),
        el("p", { class: "headline", text: turned ? `${many(turned, "visitor")} turned away among the last ${page.door.length}` : "Nobody was turned away lately" })),
      table(page.door.slice(0, 14), [
        ["When", (e) => when(e.at)],
        ["What", (e) => tag(e.what, AT_THE_DOOR[e.what])],
        ["Rank", (e) => (e.role ? (e.role === "you" ? "you" : nice(e.role)) : "unknown")],
      ], "Nobody yet."))),
    page.audit?.findings.length ? el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Weak spots that were found" })),
      table(page.audit.findings, [
        ["Found", (f) => f.title, false, true],
        ["How bad", (f) => tag(f.severity, SEVERITY[f.severity])],
        ["Where", (f) => f.file, false, true],
        ["What could happen", (f) => f.abuse, false, true],
        ["What to change", (f) => f.fix, false, true],
      ])) : null,
    page.passes && sized(8, card("Passes you gave", "A pass lets somebody look with the rank of one employee, on this computer. It can press no button",
      table(page.passes, [
        ["Pass", (p) => p.id], ["Given to", (p) => p.given_to], ["Rank of", (p) => nice(p.role)], ["Until", (p) => when(p.expires_at)],
        ["State", (p) => (p.works ? tag("works", "good") : tag("ended"))],
      ], "None. Nobody but you can come in."),
      el("p", { class: "quiet small" }, "Make one in a terminal: ", el("code", { text: 'uv run python -m qtrader pass ceo "their name" --days 7' }), ". End it: ", el("code", { text: "uv run python -m qtrader passes --end 1" }))), { "data-key": "passes" }),
    sized(4, card("The audit trail", "It can only grow, and each line seals the one before",
      figures([["Events", page.trail.events], ["Last", when(page.trail.last)]]),
      page.trail.broken_at === null ? tag("unbroken", "good") : tag(`broken from event ${page.trail.broken_at}`, "critical"),
      page.audits.length ? table(page.audits, [["Audit", (a) => a.id], ["When", (a) => when(a.at, false)], ["Found", (a) => a.found, true], ["State", (a) => a.status]], "") : null)),
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Who may see what" }), el("p", { text: "From config/company.yaml, which only you edit. The server and the database both enforce it" })),
      el("div", { class: "scroll" }, el("table", { class: "matrix" },
        el("thead", {}, el("tr", {}, el("th", { text: "Rank" }), el("th", { text: "Who" }), names.map((n) => el("th", { text: label(n) })))),
        el("tbody", {}, page.ranks.map((r) => el("tr", {}, el("td", {}, chip(String(r.rank))), el("td", {}, el("b", { text: r.role === "you" ? "You" : nice(r.role) })),
          names.map((n) => el("td", { class: "mark" }, r.pages.includes(n) ? el("i", { class: "yes", title: "may open it" }, "✓") : el("span", { class: "quiet", text: "–" }))))))))),
    desk.viewer.role === "you" ? null : quiet("You see the ranks up to your own."));
}

show("security", draw);
