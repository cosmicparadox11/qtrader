// The company as every page shows it: who reports to whom, and what each of them said.
import { STATES, el, link, many, money, nice, percent, tag, when } from "./app.js";
import { bot } from "./bots.js";

/** The people of the chart by role, with those below each. */
export function people(company) {
  const all = new Map(company.staff.map((s) => [s.role, { ...s, below: [] }]));
  for (const one of all.values()) all.get(one.boss)?.below.push(one);
  return all;
}

export const mood = (brief) => brief?.state ?? "idle";
export const state = (brief) => (brief ? tag(...STATES[brief.state]) : tag("no report yet"));

export function value(f) {
  if (f.kind === "money") return money(f.value);
  if (f.kind === "percent") return f.name.includes("used") ? `${f.value}%` : percent(f.value);
  return String(f.value);
}

const facts = (brief) =>
  brief.figures.length
    ? el("dl", { class: "facts" }, brief.figures.map((f) => el("div", {}, el("dt", { text: f.name }), el("dd", { "data-ticks": true, text: value(f) }))))
    : null;

const TONES = { you: "critical", warning: "warning", note: null };
/** What is worth knowing, the most pressing first, and who it came from. */
export const concerns = (list, more = 0) =>
  list.length
    ? el("ul", { class: "concerns" }, list.map((c) =>
        el("li", { "data-tone": TONES[c.level] }, bot(c.from, c.level === "you" ? "needs_you" : "look"),
          el("span", {}, el("a", { href: link(c.page), text: c.text }), el("span", { class: "quiet small", text: nice(c.from) })))),
        more ? el("li", { class: "quiet small", text: `and ${more} more` }) : null)
    : null;

/** One employee's report as a card that can be pressed. */
export function report(person, brief, press, pressed) {
  return el("button", { type: "button", class: "report", "data-key": person.role, "data-dept": person.department, "aria-pressed": pressed === undefined ? null : String(pressed), onclick: press },
    el("span", { class: "head" }, bot(person.role, mood(brief)),
      el("span", {}, el("b", { text: nice(person.role) }), el("span", { class: "quiet small", text: person.title }), state(brief))),
    el("span", { class: "said", text: brief?.headline ?? "Has not reported yet" }),
    brief ? facts(brief) : null,
    person.below.length ? el("span", { class: "quiet small", text: `Speaks for ${many(brief?.team.people ?? 1, "robot")}, ${many(brief?.team.runs ?? 0, "run")} in 7 days` }) : null);
}

/** A report opened up. */
export function opened(person, brief) {
  if (!brief) return el("p", { class: "quiet", text: "No report yet. Reports are collected every few minutes while the dashboard runs." });
  const { runs, team, said } = brief;
  return el("div", { class: "stack" },
    el("p", { class: "headline", text: brief.headline }),
    facts(brief),
    concerns(brief.concerns, brief.more_concerns),
    brief.kept_below ? el("p", { class: "quiet small", text: `${many(brief.kept_below, "small thing")} stayed with a manager further down.` }) : null,
    said ? el("blockquote", {}, el("p", { text: said.text }),
      el("footer", { class: "quiet small", text: [said.about, said.answer, said.sure == null ? null : `${Math.round(said.sure * 100)}% sure`, when(said.at)].filter(Boolean).join(", ") })) : null,
    el("p", { class: "quiet small", text: `${many(runs.runs, "run")} in 7 days, ${runs.first_try} right first time, ${runs.failed} failed.${person.below.length ? ` With the team: ${team.runs}, ${team.first_try} and ${team.failed}.` : ""} Report ${brief.id}, ${when(brief.at)}.` }));
}
