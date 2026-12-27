import { STATES, board, card, el, nice, quiet, read, redraw, show, sized, table, tag, took, when } from "./app.js";
import { bot } from "./bots.js";
import { mood, opened, people, state } from "./company.js";
import { meter } from "./figures.js";

const WHERE = { plan: "your Claude plan", local: "a local model", api: "the API" };
const job = (a) => a.job.replace(/ Needs a task id.*$/, "");

let chosen = null;
let last = null;
const earlier = new Map();

function robot(person, page) {
  const brief = page.briefs[person.role];
  return el("button", {
    type: "button", class: "robot", "data-key": person.role, "data-dept": person.department, "aria-pressed": String(person.role === chosen),
    "data-closed": !person.readable, onclick: () => choose(person.role),
  }, bot(person.role, person.readable ? mood(brief) : "fine"),
    el("b", { text: nice(person.role) }), el("span", { class: "quiet small", text: person.title }), person.readable ? state(brief) : null);
}

function side(page) {
  const person = people(page.company).get(chosen);
  if (!person) return [quiet("Choose a robot.")];
  const boss = person.boss === "you" ? "you" : nice(person.boss);
  const head = el("div", { class: "who", "data-dept": person.department }, bot(chosen, person.readable ? mood(page.briefs[chosen]) : "fine"),
    el("div", {}, el("h2", { text: nice(chosen) }), el("p", { class: "quiet small", text: `${person.title}. Rank ${person.rank}, reports to ${boss}` }), person.readable ? state(page.briefs[chosen]) : null));
  if (!person.readable) return [head, quiet("Their report is above your rank.")];
  const agent = page.agents.find((a) => a.role === chosen);
  const before = (earlier.get(chosen) ?? []).slice(1);
  return [
    head, agent ? quiet(job(agent)) : null, opened(person, page.briefs[chosen]),
    before.length ? el("details", {}, el("summary", { text: "Earlier reports" }), el("ul", { class: "earlier" }, before.map((b) =>
      el("li", {}, el("span", { class: "quiet small", text: when(b.at) }), el("span", { text: b.headline }), tag(...STATES[b.state]))))) : null,
  ];
}

function choose(role) {
  chosen = role;
  for (const button of document.querySelectorAll(".robot")) button.setAttribute("aria-pressed", String(button.dataset.key === role));
  redraw(document.querySelector('[data-part="side"]'), side(last));
  const panel = document.querySelector('[data-part="side"]');
  if (panel.getBoundingClientRect().top > innerHeight - 120) panel.scrollIntoView({ block: "nearest", behavior: "smooth" });
  recall(role);
}
async function recall(role) {
  if (!last.briefs[role]) return;
  try {
    earlier.set(role, (await read(`agents/${role}`)).page.earlier);
  } catch (error) {
    if (error.status !== 404) console.error(error);
    return;
  }
  const place = document.querySelector('[data-part="side"]');
  if (place && chosen === role) redraw(place, side(last));
}

function draw(page, desk) {
  last = page;
  const all = people(page.company);
  if (!chosen) chosen = all.has(desk.viewer.role) ? desk.viewer.role : "ceo";
  const ceo = all.get("ceo");
  /** A lead with a team gets a row of their own. */
  const team = (person) => el("div", { class: "team", "data-dept": person.department },
    robot(person, page),
    person.below.length ? el("div", { class: "crew" }, person.below.map((p) => (p.below.length ? team(p) : robot(p, page)))) : null);
  const worked = page.agents.filter((a) => a.runs);
  return board(
    sized(8, card("Your company", "Colour is the department. A face shows how things are", el("div", { class: "company" },
      el("div", { class: "topmost" }, el("div", { class: "owner" }, el("b", { text: "You" }), el("span", { class: "quiet small", text: "The owner, rank 1" })), robot(ceo, page)),
      el("div", { class: "floors" }, ceo.below.map((head) =>
        el("section", { class: "floor", "data-dept": head.department, "data-big": people(page.company).get(head.role).below.some((p) => p.below.length) },
          el("h3", { text: page.company.departments[head.department] }), team(head))))))),
    sized(4, el("section", { class: "card stack sticky", "data-part": "side", "data-key": "side", "aria-live": "polite" }, side(page))),
    sized(4, card("Agent runs today", `On ${WHERE[page.run_on]}`,
      meter("Used", page.runs_today, page.runs_limit, { note: `${Math.max(page.runs_limit - page.runs_today, 0)} left` }),
      quiet(`${worked.length} of ${page.agents.length} have worked in the last 30 days. Reports are written by code and use no run.`))),
    sized(8, card("How well each one works", "The last 30 days. \"Right first time\" means code accepted the first answer", table(page.agents, [
      ["Agent", (a) => el("span", { class: "row" }, bot(a.role, "fine"), el("b", { text: nice(a.role) }))],
      ["Runs", (a) => a.runs, true],
      ["Right first time", (a) => (a.runs ? `${Math.round((a.first_try / a.runs) * 100)}%` : ""), true],
      ["Failed", (a) => a.blocked || "", true],
      ["Usual time", (a) => took(a.seconds), true],
      ["Last used", (a) => (a.last ? when(a.last) : "never")],
    ]))),
    el("section", { class: "card wide" }, el("header", {}, el("h2", { text: "Lessons" }), el("p", { text: "Worded by the performance coach. Code switches one on after 5 closed trades support it" })),
      table(page.lessons, [
        ["Lesson", (l) => l.text, false, true],
        ["For", (l) => l.roles.map(nice).join(", "), false, true],
        ["Trades for", (l) => l.supports, true],
        ["Trades against", (l) => l.contradicts || "", true],
        ["State", (l) => tag(l.status, l.status === "active" ? "good" : "active")],
      ], "None yet. The coach looks at every trade after it closes.")));
}

show("agents", draw);
