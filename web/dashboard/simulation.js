import { board, card, chip, direction, el, empty, figures, keep, many, money, percent, price, quiet, show, signed, sized, table, tag, when } from "./app.js";
import { linesChart } from "./charts.js";
import { path } from "./figures.js";

const NAMES = {
  agents: ["The agents", "sim-trader chooses, sim-checker strikes off"],
  tabicl: ["TabICLv2", "a transformer for tables"], blend: ["Blend of five", "three kinds of trees and two of neural networks"],
  wide: ["Blend on 1,000 companies", "the same five models, choosing from a wider list"],
  lightgbm: ["LightGBM", "a prediction model"], logistic: ["Logistic regression", "a prediction model"],
  rule: ["Plain rule", "buys what rose most in half a year"], fund: ["Index fund", "bought once and held"],
  luck: ["Pure luck", "the middle one of many random accounts"], log_har: ["Log-HAR", ""], garch: ["GARCH", ""],
};
const SERIES = { agents: 1, lightgbm: 2, logistic: 3, fund: "rest", garch: 4, blend: 5, log_har: 6, tabicl: 7, wide: 6 };
const BUYERS = ["blend", "tabicl", "lightgbm", "logistic"];
const WHY = { stop: "fell to its stop", time: "time was up", chosen: "the agents sold it" };
const name = (id) => NAMES[id]?.[0] ?? id;
const day = (iso) => new Date(`${iso}T12:00:00Z`).toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
const month = (text) => new Date(`${text}-15T12:00:00Z`).toLocaleDateString("en-GB", { month: "short", year: "numeric" });
const coloured = (value, digits = 2) => (value === null || value === undefined ? "" : el("span", { class: direction(value), text: percent(value, digits) }));

function race(leg, run, title, note, size) {
  const { days, lines, accounts } = leg;
  const drawn = ["agents", "blend", "tabicl", "lightgbm", "fund"].filter((id) => lines[id]);
  // Logistic regression is in the table only: with a sixth line, two could not be told apart by everybody.
  const chart = days.length > 1
    ? keep(linesChart(days.map(day), drawn.map((id) => ({ name: name(id), series: SERIES[id], values: lines[id] })), {
      label: `${title}: the gain of each account in percent, day by day`,
      band: { name: "8 of 10 random accounts", low: lines.luck_low, high: lines.luck_high },
    }), [days.at(-1), lines, size])
    : null;
  return sized(size, card(title, note, chart,
    table(accounts, [
      ["Who chooses", (a) => el("span", {}, el("b", { text: name(a.account) }), el("small", { class: "quiet", text: ` ${NAMES[a.account]?.[1] ?? ""}` }))],
      ["Worth", (a) => money(a.worth), true],
      ["Gain", (a) => coloured(a.gain_pct), true],
      ["Beats luck", (a) => (a.beats_pct === null ? "" : `${Math.round(a.beats_pct)}%`), true],
      ["Worst fall", (a) => (a.worst_fall_pct === null ? "" : `${a.worst_fall_pct}%`), true],
      ["Trades", (a) => (a.trades ? `${a.won} of ${a.trades} won` : ""), true],
      ["Charges", (a) => (Number(a.charges) ? money(a.charges) : ""), true],
    ], "Nothing yet."),
    quiet(`"Beats luck" is the share of ${run.luck_runs} accounts choosing at random, by the same rules, that ended lower. Around 50% means no better than chance.`)), { "data-race": true });
}

/** In a chart of its own, because the other one is full. */
function widerList(page) {
  const { wider, live, run } = page;
  if (!wider) return null;
  const { days, lines } = live;
  const drawn = ["wide", "blend", "fund"].filter((id) => lines[id]);
  return sized(12, card("Does a wider list help?", `The same model with the same money. One account chooses from ${run.stocks} large companies, the other from the ${wider.companies.toLocaleString("en-IN")} most traded of ${wider.of.toLocaleString("en-IN")}`,
    days.length > 1 && lines.wide
      ? keep(linesChart(days.map(day), drawn.map((id) => ({ name: name(id), series: SERIES[id], values: lines[id] })), {
        label: "The gain of the blend on the wider list, of the blend on the usual list and of the index fund in percent, day by day",
      }), [days.at(-1), lines, "wider"])
      : empty("ml-engineer", "Nothing to compare yet.", "The line appears after two trading days."),
    quiet(`It has no result for the past two years and is not compared with luck, because the random accounts choose from the usual list. The model last put the companies in order on ${day(wider.asked_on)}, and does so every ${wider.ask_every} trading days. In a test on 2018 to 2024 this account made hardly more than the index fund.`)));
}

function overTime(page) {
  // The wider list has another average stock, so its picks do not belong in the same chart.
  page = { ...page, months: page.months.filter((m) => m.model !== "wide") };
  const buying = page.months.filter((m) => m.pick_pct !== null || page.models.some((r) => r.model === m.model && r.picks));
  const moving = page.months.filter((m) => !buying.includes(m));
  const far = (m) => page.run.looks_ahead?.[m.model] > 20;
  /** One value a month. A month the replay and the live part share is taken from the later part. */
  const chart = (rows, field, label, extra) => {
    const months = [...new Set(rows.map((r) => r.month))];
    if (months.length < 2) return null;
    const found = [...new Set(rows.map((r) => r.model))];
    const values = (model, key) => months.map((m) => rows.filter((r) => r.month === m && r.model === model).at(-1)?.[key] ?? null);
    const lines = found.map((model) => ({ name: name(model), series: SERIES[model], values: values(model, field) }));
    if (extra) lines.push({ name: extra[1], series: "rest", values: values(found[0], extra[0]) });
    return keep(linesChart(months.map(month), lines, { label, height: 250 }), [label, rows]);
  };
  return [
    sized(6, card("Do the stocks a model picks earn more?", "What the average pick made in 20 trading days, after costs, by the month it was picked. The dashed line is the average of all stocks",
      chart(buying.filter((m) => !far(m)), "pick_pct", "Average result of each model's picks by month", ["any_pct", "Any stock"]) ?? empty("ml-engineer", "Nothing to show yet.", "The first months appear once the replay is done."))),
    buying.some(far) ? sized(12, card("And the picks of those that look further ahead?", "The same over 60 trading days, for the best fifth of the stocks on each day",
      chart(buying.filter(far), "pick_pct", "Average result over 60 trading days of each model's picks by month", ["any_pct", "Any stock"]) ?? empty("ml-engineer", "Nothing to show yet.", "The first months appear once the replay is done."))) : null,
    sized(6, card("Do they foresee how much prices will move?", "How much smaller the error is than that of a simple guess, by month. Below zero, the guess was better",
      chart(moving, "better_pct", "How much better than a simple guess each model was by month") ?? empty("quant", "Nothing to show yet.", "The first months appear once the replay is done."))),
  ];
}

const record = (page) => sized(12, card("How good are the forecasts?", "Every forecast is compared with a simple guess made on the same day. A model has to beat both the guess and the average stock. For those that look 60 days ahead, the guess is that half of the picks end among the better half of all stocks",
  table(page.models, [
    ["Model", (m) => el("b", { text: name(m.model) })],
    ["When", (m) => tag(m.leg === "live" ? "since the start" : "past two years", m.leg === "live" ? "active" : null)],
    ["Looks ahead", (m) => (page.run.looks_ahead ? many(page.run.looks_ahead[m.model], "day") : ""), true],
    ["Days", (m) => m.days, true],
    ["Forecasts", (m) => m.forecasts.toLocaleString("en-IN"), true],
    ["Better than a guess", (m) => coloured(m.better_than_the_baseline_pct), true],
    ["Picks that made money", (m) => (m.picks ? `${m.picks_that_made_money_pct}%` : "does not pick"), true],
    ["Average pick", (m) => coloured(m.average_pick_net_pct), true],
    ["Average stock", (m) => coloured(m.average_stock_net_pct), true],
  ], "No forecast has been scored yet.")));

function choosing(page) {
  const mine = page.live.accounts.find((a) => a.account === "agents");
  const last = page.agents;
  const until = page.agents_may_choose_until;
  return sized(4, card("The agents' turn", until ? `They may choose on the last close until ${when(until)}` : "They choose in the evening, once the day's prices are in",
    last?.status === "done" ? el("div", {}, el("p", { text: last.summary }), quiet(`Chosen on the prices of ${day(last.prices_until)}.`)) : null,
    last?.status === "done" && last.buys.length ? el("ul", { class: "plain" }, last.buys.map((b) => el("li", {}, chip("buy", "good"), " ", el("b", { text: b.symbol }), ` ${b.why} `, el("span", { class: "quiet", text: `Against it: ${b.against}` })))) : null,
    last?.status === "done" && last.struck_off_by_the_checker.length ? el("ul", { class: "plain" }, last.struck_off_by_the_checker.map((b) => el("li", {}, chip("struck off"), " ", el("b", { text: b.symbol }), ` ${b.against}`))) : null,
    last?.status === "done" && last.sells.length ? el("ul", { class: "plain" }, last.sells.map((b) => el("li", {}, chip("sell", "warning"), " ", el("b", { text: b.symbol }), ` ${b.why}`))) : null,
    last?.status === "stopped" ? quiet(`The last round ended early: ${last.problem}`) : null,
    until || !last ? empty("sim-trader", mine.holds.length ? "Ready for the next choice." : "The agents hold nothing yet.", "Have them choose in the desk's Claude Code window.", "/simulate") : null));
}

const holdings = (page) => sized(8, card("What each account holds now", "Bought at real opening prices since the start",
  table(page.live.accounts.flatMap((a) => a.holds.map((h) => ({ ...h, account: a.account }))), [
    ["Account", (h) => name(h.account)], ["Stock", (h) => el("b", { text: h.symbol })],
    ["Shares", (h) => h.quantity, true], ["Paid", (h) => price(h.paid), true], ["Price", (h) => price(h.price), true],
    ["Gain", (h) => coloured(h.gain_pct), true], ["Stop", (h) => price(h.stop), true],
    ["Days", (h) => `${h.days} of ${page.run.sessions}`, true],
  ], "Nobody holds anything yet. The first purchases are made at the next opening."),
  page.live.accounts.some((a) => a.buys_next.length) ? el("div", {}, el("h3", { text: "To be bought at the next opening" }),
    table(page.live.accounts.flatMap((a) => a.buys_next.map((o) => ({ ...o, account: a.account }))), [
      ["Account", (o) => name(o.account)], ["Stock", (o) => el("b", { text: o.symbol })],
      ["Shares", (o) => o.quantity, true], ["Not above", (o) => price(o.limit), true],
    ], "")) : null));

const trades = (page, leg, title) => {
  const rows = page.trades.filter((t) => t.leg === leg);
  return rows.length ? sized(12, card(title, `The last ${many(rows.length, "sale")}`, table(rows, [
    ["Account", (t) => name(t.account)], ["Stock", (t) => el("b", { text: t.symbol })], ["Shares", (t) => t.quantity, true],
    ["Bought", (t) => day(t.bought_on)], ["Paid", (t) => price(t.paid), true], ["Sold", (t) => day(t.sold_on)], ["For", (t) => price(t.sold), true],
    ["After charges", (t) => el("span", { class: direction(t.net), text: signed(t.net) }), true], ["Because", (t) => WHY[t.because]],
  ], ""))) : null;
};

function draw(page) {
  const { run } = page;
  const how = (now) => sized(12, card("How it works", "Everybody gets the same money and the same rules. Only who chooses the stocks is different", path([
    ["Real prices", "The daily prices of the 200 large Indian stocks on the desk's list.", run ? run.stocks : 200],
    ["The past", "The models trade the last two years day by day, knowing only what was known then.", now > 0 ? "done" : "first"],
    ["From today", "All begin again. The agents join in, because nobody can know what comes next.", now > 1 ? `since ${day(run.live_after)}` : "then"],
    ["The verdict", "Better than the index fund and better than luck, for months: only that would mean something.", "over time"],
  ])));
  if (!run) {
    return board(how(0), sized(12, card("Start one", "It uses pretend money, and never touches the desk's books",
      empty("sim-trader", "No simulation yet.", "Choose any amount. Run this in a terminal in the QTrader folder. It takes about a quarter of an hour.", "uv run python -m qtrader simulate --amount 10000"))));
  }
  if (!page.live) {
    return board(sized(12, card("Being prepared", `Pretend money: ${money(run.amount)} for each account`,
      run.status === "stopped" ? quiet("It was ended before it was ready.")
        : empty("ml-engineer", run.doing ?? "It was cut off.", "This page fills by itself when it is ready. If nothing happens for half an hour, run this again.", "uv run python -m qtrader simulate"))), how(0));
  }
  const of = (leg, id) => page[leg].accounts.find((a) => a.account === id);
  const best = page.replay.accounts.filter((a) => BUYERS.includes(a.account)).sort((a, b) => b.gain_pct - a.gain_pct)[0];
  const seen = page.live.days.length;
  return board(
    sized(12, card(run.status === "stopped" ? "This simulation has ended" : "Pretend money, real prices", `${money(run.amount)} for each account. Prices up to ${day(run.through)}`, figures([
      ["The agents since the start", seen ? coloured(of("live", "agents").gain_pct) : "starts next session", null, seen ? many(seen, "trading day") : "no new prices yet"],
      ["Index fund since the start", seen ? coloured(of("live", "fund").gain_pct) : "starts next session"],
      best && ["Best model, past two years", coloured(best.gain_pct), null, name(best.account)],
      ["Index fund, past two years", coloured(of("replay", "fund").gain_pct)],
      ["Middle of the random accounts", coloured(of("replay", "luck").gain_pct), null, "past two years"],
    ]))),
    choosing(page), holdings(page),
    seen ? race(page.live, run, "Since the start", "Nobody knew these prices when they chose", 12) : null,
    widerList(page),
    race(page.replay, run, "The past two years", `From ${day(run.replay_from)}, played day by day. The agents take no part, because they may remember how it went`, 12),
    ...overTime(page), record(page),
    trades(page, "live", "Sales since the start"), trades(page, "replay", "Sales in the replay"),
    how(2),
    sized(12, card("What this cannot tell you", "Read it before you believe a good result", el("ul", { class: "plain" }, [
      "The stocks are those on the list today. Companies that did badly and dropped out are missing, so every account in the replay looks better than it could have been. Compare with luck and with the fund.",
      "Dividends are left out, and today's charges are used for the past as well.",
      "The models have not passed the desk's exam. Nothing here reaches the desk's trades.",
      "A good result in a simulation is no promise. It is not advice.",
      ...run.notes.map((n) => `${n[0].toUpperCase()}${n.slice(1)}.`),
    ].map((t) => el("li", { text: t }))))),
  );
}

show("simulation", draw);
