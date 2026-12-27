import { board, card, chip, direction, el, empty, figures, link, many, percent, pile, price, quiet, redraw, show, sized, table, tag, when } from "./app.js";
import { bot } from "./bots.js";
import { at, dots, funnel, sides } from "./figures.js";

const VERDICT = { worked: "good", "did not work": "critical" };
const RULE = (rule) => rule.test.replaceAll("_", " ");
const KEYS = [
  ["symbol", "Stock"], ["sector", "Sector"], ["price", "Price"], ["change_1m_pct", "1 month"], ["change_3m_pct", "3 months"],
  ["change_6m_pct", "6 months"], ["below_52w_high_pct", "Below its high"], ["atr_14_pct", "Moves a day"], ["rsi_14", "RSI"], ["daily_value_crore", "Crore a day"],
];
const MOST = 40; // rows shown before "show all"

const search = { text: "", sector: "", only: false, key: "change_6m_pct", down: true, all: false };
let chosen = null;
let last = null;

/** Where the price stands against its own averages and its highest price of the year. */
function trend(s) {
  const high = s.price / (1 - s.below_52w_high_pct / 100);
  const marks = [["200-day average", s.sma_200], ["50-day average", s.sma_50], ["Price", s.price], ["Year's high", high]];
  const values = marks.map(([, v]) => v);
  const low = Math.min(...values), top = Math.max(...values);
  return el("div", { class: "trend", role: "img", "aria-label": marks.map(([n, v]) => `${n} ${price(v)}`).join(", ") },
    el("div", { class: "rail" }, marks.map(([name, v]) => at(el("i", { "data-mark": name === "Price" ? "now" : "tick", title: `${name}: ${price(v)}` }), (v - low) / (top - low || 1)))),
    el("ul", {}, marks.map(([name, v]) => el("li", {}, el("span", { class: "quiet small", text: name }), el("b", { text: price(v) })))));
}

const rules = (s) => (s.rules_that_buy_now.length
  ? el("ul", { class: "rules" }, s.rules_that_buy_now.map((r) =>
      el("li", {}, tag(r.verdict, VERDICT[r.verdict] ?? null), el("span", {}, el("b", { text: RULE(r) }), ` ${r.rule}. `,
        el("span", { class: "quiet small", text: `Held ${r.sessions} sessions, tested on ${many(r.all_years.trades, "past trade")}: ${r.earlier.trades} in the earlier years, ${r.later.trades} in the later ones.` })))))
  : quiet("No simple rule would buy it now."));

function idea(s, kept) {
  return el("section", { class: "card idea", "data-key": s.symbol, "data-kept": kept },
    el("header", {}, el("h2", {}, s.symbol, " ", el("span", { class: "quiet", text: s.name })), el("span", { class: "row" }, chip(s.sector), chip(kept ? "kept by the critic" : "struck off", kept ? "good" : "critical"))),
    figures([
      ["Price", price(s.price)],
      ["6 months", percent(s.change_6m_pct), direction(s.change_6m_pct)],
      ["1 month", percent(s.change_1m_pct), direction(s.change_1m_pct)],
      ["Moves a day", `${s.atr_14_pct}%`],
      ["Stop would be", `${s.stop_two_ranges_away_pct}% away`],
    ]),
    trend(s),
    el("div", { class: "debate" },
      el("div", { "data-side": "for" }, bot("stock-scout", "fine"), el("p", {}, el("b", { text: "For it. " }), s.why)),
      el("div", { "data-side": "against" }, bot("stock-critic", "look"), el("p", {}, el("b", { text: "Against it. " }), s.against))),
    el("p", {}, el("b", { text: "Wait for. " }), s.wait_for),
    el("details", {}, el("summary", { text: "The rules behind it" }), rules(s)),
    kept ? el("p", { class: "quiet small" }, "To have the whole desk study it: ", el("code", { text: `/cycle ${s.symbol}` })) : null);
}

function details(page) {
  const s = page.all.find((x) => x.symbol === chosen);
  if (!s) return quiet("Choose a stock in the picture or in the table to see it here.");
  const full = page.scan.stocks.find((x) => x.symbol === chosen);
  return el("div", { class: "stack" },
    el("div", { class: "row" }, el("h3", { text: `${s.symbol}, ${s.name}` }), chip(s.sector), s.stands_out ? chip("stands out", "active") : null),
    figures([
      ["Price", price(s.price)], ["1 month", percent(s.change_1m_pct), direction(s.change_1m_pct)],
      ["3 months", percent(s.change_3m_pct), direction(s.change_3m_pct)], ["6 months", percent(s.change_6m_pct), direction(s.change_6m_pct)],
    ]),
    trend(s),
    full ? rules(full) : quiet(`${many(s.rules, "simple rule")} would buy it now. It is not among those that stand out.`),
    el("p", { class: "quiet small" }, "To have the desk study it: ", el("code", { text: `/cycle ${s.symbol}` })));
}

function found(page) {
  const text = search.text.trim().toLowerCase();
  return page.all
    .filter((s) => (!text || `${s.symbol} ${s.name}`.toLowerCase().includes(text)) && (!search.sector || s.sector === search.sector) && (!search.only || s.stands_out))
    .sort((a, b) => (typeof a[search.key] === "string" ? a[search.key].localeCompare(b[search.key]) : a[search.key] - b[search.key]) * (search.down ? -1 : 1));
}

function list(page) {
  const rows = found(page);
  const seen = search.all ? rows : rows.slice(0, MOST);
  const cell = (s, key) => (key === "symbol"
    ? el("td", {}, el("button", { type: "button", class: "pick", "aria-pressed": String(s.symbol === chosen), onclick: () => pick(s.symbol), text: s.symbol }), s.stands_out ? tag("stands out", "active") : null)
    : key === "sector" ? el("td", { text: s.sector })
    : el("td", { class: `number ${key.startsWith("change") ? direction(s[key]) : ""}`, text: key.startsWith("change") ? percent(s[key]) : key === "price" ? price(s[key]) : key === "rsi_14" ? s[key].toFixed(0) : key === "daily_value_crore" ? s[key].toFixed(0) : `${s[key].toFixed(1)}%` }));
  return [
    el("p", { class: "quiet small", text: `${rows.length} of ${page.all.length} stocks` }),
    el("div", { class: "scroll tall" }, el("table", {},
      el("thead", {}, el("tr", {}, KEYS.map(([key, name]) =>
        el("th", { class: !["symbol", "sector"].includes(key) && "number", "aria-sort": search.key === key ? (search.down ? "descending" : "ascending") : null },
          el("button", { type: "button", onclick: () => { search.down = search.key === key ? !search.down : key !== "symbol" && key !== "sector"; search.key = key; again(); }, text: `${name}${search.key === key ? (search.down ? " ↓" : " ↑") : ""}` }))))),
      el("tbody", {}, seen.map((s) => el("tr", { "data-key": s.symbol, "data-on": s.symbol === chosen }, KEYS.map(([key]) => cell(s, key))))))),
    rows.length > seen.length ? el("p", {}, el("button", { class: "button", type: "button", onclick: () => { search.all = true; again(); }, text: `Show all ${rows.length}` })) : null,
  ];
}

function again() {
  if (!last) return;
  redraw(document.querySelector('[data-part="stocks"]'), list(last));
  redraw(document.querySelector('[data-part="stock"]'), details(last));
}
function pick(symbol) {
  chosen = symbol;
  again();
}

function draw(page) {
  last = page;
  if (!page.all.some((s) => s.symbol === chosen)) {
    chosen = (page.last?.options[0] ?? page.all.find((s) => s.stands_out) ?? page.all[0])?.symbol ?? null;
  }
  const round = page.last;
  const sectors = [...new Set(page.all.map((s) => s.sector))].sort();
  const state = page.scan.day ? `${page.scan.done} of ${page.scan.listed} stocks read, prices up to ${when(page.scan.day)}` : "Not scanned yet";
  return board(
    sized(4, card("From the market to an idea", state, page.scan.day ? funnel(page.funnel) : empty("stock-scout", "Not scanned yet.", "The watch does this by itself and needs a few minutes."))),
    sized(8, card("Ideas from the research team", "Nothing is bought until you ask for a cycle and every check passes",
      round
        ? el("div", { class: "round" }, bot("research-head", round.status === "done" ? "fine" : round.status === "stopped" ? "look" : "working"),
            el("div", { class: "stack" }, el("p", { class: "headline", text: round.summary ?? round.problem ?? "Under way." }),
              el("p", { class: "quiet small", text: `${round.id}, ${when(round.at)}, prices up to ${when(round.prices_until)}. ${round.caution}` })))
        : empty("research-head", "No round of ideas yet.", "Two agents choose from what stands out below: one argues for each stock, one against it. Ask for a round in the desk window.", "/research"))),
    round && el("div", { class: "ideas" }, round.options.map((s) => idea(s, true)), round.struck_off.map((s) => idea(s, false))),
    page.all.length ? sized(8, card("All stocks at a glance", "Higher has risen more. Further right moves more in a day, so its stop has to be further away",
      dots(page.all.map((s) => ({
        x: s.atr_14_pct, y: s.change_6m_pct, on: s.stands_out, name: s.symbol, act: () => pick(s.symbol),
        text: [s.name, `${percent(s.change_6m_pct)} in 6 months`, `moves ${s.atr_14_pct}% a day`],
      })), { across: "Usual move in a day", up: "Change in 6 months", label: "Change in 6 months against the usual move in a day, for every stock" }),
      el("ul", { class: "legend" }, el("li", {}, el("i", { "data-series": 1 }), "stands out"), el("li", {}, el("i", { "data-series": "rest" }), "the rest")))) : null,
    pile(4, page.all.length ? card("The chosen stock", null, el("div", { "data-part": "stock" }, details(page))) : null,
      page.sectors.length ? card("Which sectors lead", "The middle stock of each, over 6 months",
      sides(page.sectors.map((s) => ({ name: s.sector, value: s.middle_6m_pct, note: `${s.rising} of ${s.stocks} rising` })), { label: "Change of the middle stock of each sector in 6 months" })) : null),
    page.all.length ? sized(8, card("Every stock that was read", null,
      el("div", { class: "filters" },
        el("input", { type: "search", placeholder: "Find a stock", "aria-label": "Find a stock", oninput: (event) => { search.text = event.target.value; again(); } }),
        el("select", { "aria-label": "Sector", onchange: (event) => { search.sector = event.target.value; again(); } },
          el("option", { value: "", text: "All sectors" }), sectors.map((s) => el("option", { value: s, selected: s === search.sector, text: s }))),
        el("label", {}, el("input", { type: "checkbox", onchange: (event) => { search.only = event.target.checked; again(); } }), "Only those that stand out")),
      el("div", { "data-part": "stocks" }, list(page)))) : null,
    pile(4, page.rounds.length > 1 ? card("Earlier rounds", null, table(page.rounds.slice(1), [
      ["Round", (r) => r.id], ["When", (r) => when(r.at, false)], ["Kept", (r) => r.kept.join(", ") || "none", false, true]], "")) : null,
      page.scan.unusable.length ? card("Left out", "Their prices could not be used", table(page.scan.unusable, [["Stock", (s) => el("b", { text: s.symbol })], ["Why", (s) => s.problem, false, true]], "")) : null),
    el("p", { class: "quiet small wide" }, "The scan looks at prices only and says nothing about the future. What the desk decided is under ", el("a", { href: link("runs"), text: "Decisions" }), "."));
}

show("research", draw);
